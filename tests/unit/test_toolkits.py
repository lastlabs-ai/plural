"""The pdf_viewer tool kit, files: attach, loop: Harnesses, and the model x Harness grid."""

from __future__ import annotations

import base64
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import pytest

from plural.apps.daemon import claude_hook_fields
from plural.harness import vendor_adapter
from plural.harness.attach import attachments, unreadable
from plural.harness.builtins import FileOptions, LoopHarness, file_options
from plural.project.checks import unattached_task_files
from plural.project.layout import Project, ProjectError, ResourceRef
from plural.project.resources import Workspace
from plural.project.runs import RunRequest, plan_run
from plural.toolkits import pdf_viewer, toolkit_payload, toolkit_tools
from plural.toolkits.pdf_viewer import Viewer, ViewerError

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "drawings"
SHEET = EXAMPLE / "tasks/door-schedule/resources/A-201.pdf"


@pytest.fixture
def viewer(tmp_path: Path) -> Viewer:
    shutil.copy(SHEET, tmp_path / "A-201.pdf")
    work = tmp_path / "environment"
    work.mkdir()
    return Viewer(tmp_path, work)


def _shot(viewer: Viewer) -> bytes:
    (part,) = viewer.call("screenshot", {})["parts"]
    data = base64.b64decode(part["data"])
    assert part["sha256"] == hashlib.sha256(data).hexdigest()
    return bytes(data)


def test_the_viewer_finds_zooms_and_shows_the_same_pixels_every_time(viewer: Viewer) -> None:
    assert "page 1 of 1, zoom 1" in viewer.call("open", {"path": "../A-201.pdf"})["text"]
    whole = _shot(viewer)
    assert whole.startswith(b"\x89PNG\r\n\x1a\n")
    found = viewer.call("search", {"text": "D203"})["text"]
    (hit,) = json.loads(found.split(": ", 1)[1])
    assert hit["page"] == 1 and hit["text"] == "D203"
    assert 0 < hit["x"] < 1 and 0 < hit["y"] < 1 and 0 < hit["width"] < 0.05
    viewer.call("zoom", {"level": 12, "x": hit["x"], "y": hit["y"]})
    close = _shot(viewer)
    assert close != whole
    # Rendering is pinned, so the same view is the same image, in a new viewer too.
    again = Viewer(viewer.root, viewer.cwd)
    again.call("open", {"path": "../A-201.pdf"})
    again.call("zoom", {"level": 12, "x": hit["x"], "y": hit["y"]})
    assert _shot(again) == close


@pytest.mark.skipif(
    sys.platform != "linux",
    reason="PDFium anti-aliases small text differently on macOS; Runtimes are Linux",
)
def test_a_screenshot_is_the_same_bytes_on_every_linux_runtime(viewer: Viewer) -> None:
    viewer.call("open", {"path": "../A-201.pdf"})
    # The same on amd64 and arm64, with pypdfium2 5.15.2.
    assert hashlib.sha256(_shot(viewer)).hexdigest() == (
        "a9f01913bd51763e85866b9b92b0394be9bc4a2b002d08bc0951518198249d70"
    )


def test_the_viewer_keeps_to_the_page_and_the_workspace(viewer: Viewer) -> None:
    with pytest.raises(ViewerError, match="Open a PDF first"):
        viewer.call("zoom", {"level": 2})
    with pytest.raises(ViewerError, match="outside the workspace"):
        viewer.call("open", {"path": "../../etc/passwd"})
    viewer.call("open", {"path": "../A-201.pdf"})
    with pytest.raises(ViewerError, match="no page 2"):
        viewer.call("go_to_page", {"page": 2})
    with pytest.raises(ViewerError, match="from 1 to 16"):
        viewer.call("zoom", {"level": 40})
    viewer.call("zoom", {"level": 4})
    viewer.call("pan", {"dx": 10, "dy": -10})
    # Panning stops at the page's edge: the view's centre stays a half-view in.
    width, height = viewer._visible()
    assert (viewer.view.x, viewer.view.y) == pytest.approx((1 - width / 2, height / 2))


def test_the_viewer_refuses_another_renderer(monkeypatch: pytest.MonkeyPatch) -> None:
    import pypdfium2.version

    monkeypatch.setattr(pypdfium2.version, "PYPDFIUM_INFO", "4.0.0")
    with pytest.raises(ViewerError, match=f"renders with pypdfium2 {pdf_viewer.RENDERER}"):
        pdf_viewer.renderer()


def test_the_command_line_keeps_the_view_between_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(pdf_viewer.ROOT_VARIABLE, raising=False)
    shutil.copy(SHEET, tmp_path / "A-201.pdf")
    state = tmp_path / "state" / "pdf_viewer.json"
    opened = pdf_viewer.call("open", {"path": "A-201.pdf"}, state)
    assert "page 1 of 1" in opened["text"]
    assert pdf_viewer.call("zoom", {"level": 2}, state)["text"].count("zoom 2") == 1
    assert pdf_viewer.call("go_to_page", {"page": 9}, state) == {
        "error": "There is no page 9; the PDF has 1."
    }


def test_a_kit_is_offered_to_the_native_loop_by_name_and_command() -> None:
    names = [tool.name for tool in toolkit_tools(["pdf_viewer"])]
    assert names == [f"pdf_viewer_{tool['name']}" for tool in pdf_viewer.TOOLS]
    (first, *_) = toolkit_payload(["pdf_viewer"])
    assert first["command"] == ["python", "-m", "plural.toolkits.pdf_viewer", "call", "open"]


def test_attach_sends_pages_as_images_and_leaves_out_what_no_model_reads() -> None:
    files = {"A-201.pdf": SHEET.read_bytes(), "notes.txt": b"Level 2", "A-201.dwg": b"\x00AC"}
    parts, skipped = attachments(files, FileOptions(files="attach", pdf_as="images", dpi=36))
    assert [part["name"] for part in parts] == ["A-201.pdf page 1 of 1.png", "notes.txt"]
    assert parts[0]["media_type"] == "image/png" and skipped == ["A-201.dwg"]
    raw, _ = attachments(files, FileOptions(files="attach"))
    assert raw[0]["media_type"] == "application/pdf"
    assert unreadable(files) == ["A-201.dwg"]


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"pdf_as": "images"}, "files: attach"),
        ({"files": "attach", "dpi": 600}, "dpi"),
        ({"toolkits": ["spreadsheet"]}, "toolkits"),
    ],
)
def test_file_options_are_checked(config: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        file_options(config)


@pytest.fixture
def drawings(tmp_path: Path) -> Workspace:
    project = tmp_path / "drawings"
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns(".plural", "__pycache__"))
    return Workspace(Project.at(project))


def test_a_loop_harness_folds_into_each_agent_that_names_it(drawings: Workspace) -> None:
    viewer = drawings.load(ResourceRef("harness", "viewer")).value
    assert isinstance(viewer, LoopHarness)
    assert viewer.agent_fields({"files": "attach"}) == {
        "harness": None,
        "harness_config": {"toolkits": ["pdf_viewer"], "files": "attach"},
    }
    agent = drawings.project.root / "agents/reader/agent.yaml"
    agent.parent.mkdir(parents=True)
    agent.write_text("name: reader\nversion: 1.0.0\nmodel: openai/gpt-5.6-luna\nharness: viewer\n")
    loaded = drawings.load(ResourceRef("agent", "reader")).value
    assert (loaded.harness, loaded.harness_config) == (None, {"toolkits": ["pdf_viewer"]})
    # Nothing to push: it is part of the Agent, not a dependency.
    assert drawings.dependency_order([ResourceRef("agent", "reader")]) == [
        ResourceRef("agent", "reader")
    ]


def test_a_vendor_loop_takes_tool_kits_but_not_attachments(drawings: Workspace) -> None:
    path = drawings.project.root / "harnesses/viewer/harness.yaml"
    path.write_text(path.read_text().replace("loop: native", "loop: claude-code"))
    assert drawings.load(ResourceRef("harness", "viewer")).value.loop == "claude-code"
    path.write_text(path.read_text() + "files: attach\n")
    with pytest.raises(ProjectError, match="apply to the native loop"):
        Workspace(drawings.project).load(ResourceRef("harness", "viewer"))


def test_a_grid_is_one_agent_per_model_and_harness(drawings: Workspace) -> None:
    models = ("openai/gpt-5.6-luna", "anthropic/claude-haiku-4-5")
    plan = plan_run(
        drawings,
        RunRequest(benchmark="drawings", models=models, harnesses=("pages", "viewer")),
    )
    assert [agent.name for agent in plan.agents] == [
        "gpt-5.6-luna-pages",
        "gpt-5.6-luna-viewer",
        "claude-haiku-4-5-pages",
        "claude-haiku-4-5-viewer",
    ]
    assert plan.agents[1].metadata == {"grid": {"model": models[0], "harness": "viewer"}}
    assert plan.agents[1].harness_config == {"toolkits": ["pdf_viewer"]}
    assert len(plan.job.plan.trials) == 4 and plan.harness == "pages, viewer"
    # A loop: Harness names its Agent in a run of one pair too: the same Agent as in the grid.
    (single,) = plan_run(
        drawings, RunRequest(benchmark="drawings", models=models[:1], harnesses=("viewer",))
    ).agents
    assert (single.name, single.content_hash) == (plan.agents[1].name, plan.agents[1].content_hash)
    (plain,) = plan_run(drawings, RunRequest(benchmark="drawings", models=models[:1])).agents
    assert (plain.name, plain.metadata) == ("gpt-5.6-luna", {})


def _grid(workspace: Workspace) -> Any:
    return plan_run(
        workspace,
        RunRequest(
            benchmark="drawings",
            models=("openai/gpt-5.6-luna", "anthropic/claude-haiku-4-5"),
            harnesses=("pages", "viewer"),
            run_id="fixed",
        ),
        environ={},
    )


def test_a_loop_harness_s_options_are_its_agents_version(drawings: Workspace) -> None:
    before = {agent.name: agent.content_hash for agent in _grid(drawings).agents}
    path = drawings.project.root / "harnesses/pages/harness.yaml"
    path.write_text(path.read_text().replace("dpi: 100", "dpi: 150"))
    after = {agent.name: agent.content_hash for agent in _grid(Workspace(drawings.project)).agents}
    changed = sorted(name for name in before if before[name] != after[name])
    assert changed == ["claude-haiku-4-5-pages", "gpt-5.6-luna-pages"]


def test_a_detached_grid_plans_the_same_job_from_its_package(
    drawings: Workspace, tmp_path: Path
) -> None:
    import io
    import tarfile

    from plural.project.detach import project_archive
    from plural.project.runs import planned_job_id

    there = tmp_path / "sandbox" / "plural-project"
    there.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(project_archive(drawings.project.root))) as archive:
        archive.extractall(there, filter="data")
    assert (there / "harnesses/viewer/harness.yaml").is_file()
    unpacked = Workspace(Project.at(there))
    here, away = _grid(drawings), _grid(unpacked)
    assert [a.content_hash for a in here.agents] == [a.content_hash for a in away.agents]
    assert planned_job_id(drawings, here) == planned_job_id(unpacked, away)


def test_a_hosted_job_records_every_agent_of_a_grid_as_it_ran(drawings: Workspace) -> None:
    from plural.project.runs import _submit
    from plural.project.sync import HostedRevision

    plan = _grid(drawings)
    pushed: list[Any] = []

    class Agents:
        def push(self, agent: Any, **_: Any) -> dict[str, str]:
            pushed.append(agent)
            return {"id": f"rev_{len(pushed)}"}

    class Jobs:
        def submit(self, spec: Any, **fields: Any) -> dict[str, Any]:
            self.fields = fields
            return {"id": "job_hosted"}

    client: Any = type("Client", (), {"agents": Agents(), "jobs": Jobs()})()
    source = ResourceRef("benchmark", "drawings")
    revision = HostedRevision("res_1", "rev_src", "1.0.0", "sha256:x", None)
    job = _submit(
        drawings,
        client,
        plan.spec,
        source=source,
        agent_ref=None,
        harness_ref=None,
        resolved={source: revision},
        idempotency_key="local:x",
        client_job_id="x",
    )
    names = [agent.name for agent in plan.agents]
    assert [agent.name for agent in pushed] == names
    assert client.jobs.fields["agent_revision_ids"] == ["rev_1", "rev_2", "rev_3", "rev_4"]
    for binding, agent in zip(plan.spec.agents, pushed, strict=True):
        assert agent.content_hash == binding.agent.content_hash
        assert job.agents[binding.content_hash] == (binding.name, binding.agent.content_hash)
    assert pushed[1].harness_config == {"toolkits": ["pdf_viewer"]}


def test_task_validate_warns_about_files_attach_would_leave_out(drawings: Workspace) -> None:
    task = ResourceRef("task", "door-schedule")
    assert unattached_task_files(drawings, task) == []
    folder = drawings.project.root / "tasks/door-schedule"
    (folder / "resources/A-201.dwg").write_bytes(b"AC1018\x00\x01")
    manifest = folder / "task.yaml"
    manifest.write_text(
        manifest.read_text().replace(
            "  - resources/A-201.pdf\n", "  - resources/A-201.pdf\n  - resources/A-201.dwg\n"
        )
    )
    space = Workspace(drawings.project)
    assert unattached_task_files(space, task) == [
        "Task door-schedule: resources/A-201.dwg is a kind no model reads, so harness/pages "
        "won't send it"
    ]
    # Nobody attaches the Task's files, so nothing is left out.
    shutil.rmtree(drawings.project.root / "harnesses/pages")
    assert unattached_task_files(Workspace(drawings.project), task) == []


def test_vendor_harnesses_get_each_kit_as_an_mcp_server_that_reports_its_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("PLURAL_SANDBOX_ROOT", raising=False)
    environment = {"workspace": "/workspace/environment", "tool_command": ["host"]}
    vendor_adapter._write_environment(environment, ("pdf_viewer",))
    servers = json.loads((tmp_path / ".plural/mcp.json").read_text())["mcpServers"]
    kit = servers["pdf_viewer"]
    assert kit["args"] == ["-m", "plural.toolkits.pdf_viewer", "mcp"]
    assert kit["env"]["PLURAL_APPS_WORKSPACE"] == "/workspace/environment"
    assert kit["env"]["PLURAL_TOOLKIT_ROOT"] == "/workspace"
    # The kit's server reports its calls, so Claude Code's hook leaves them out.
    hook = {"tool_name": "mcp__pdf_viewer__zoom", "tool_input": {"level": 2}}
    assert claude_hook_fields(hook) is None
