"""Push, pull, hosted reads, and hosted runs against an in-memory hosted API."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from hosted_fake import FakeHosted, routed
from project_fixtures import hasher_for, write_project
from typer.testing import CliRunner

import plural.auth
from plural.auth import Credential, Profile, load_config, save_config
from plural.cli.main import app
from plural.harness.retrieval import tree_digest
from plural.project import Project, ProjectBinding

runner = CliRunner()


class Hosted:
    def __init__(self, project: Project, fake: FakeHosted, project_id: str) -> None:
        self.project = project
        self.fake = fake
        self.project_id = project_id

    def cli(self, *args: str) -> tuple[int, str]:
        result = runner.invoke(app, list(args))
        if result.exception is not None and not isinstance(result.exception, SystemExit):
            raise result.exception
        return result.exit_code, result.output


@pytest.fixture
def hosted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path) -> Iterator[Hosted]:
    project = write_project(tmp_path / "support-desk")
    fake = FakeHosted(hasher_for(project.root))
    record = fake.add_project("support-desk")
    plural.auth.default_credential_store().set("default", Credential(access_token="token"))
    project.write_binding(
        ProjectBinding(
            api_url="https://plural.test",
            account_id="acc_personal",
            project_id=record["id"],
            project_slug="support-desk",
        )
    )
    monkeypatch.chdir(project.root)
    with routed(monkeypatch, fake):
        yield Hosted(project, fake, record["id"])


def test_plain_push_requires_hosted_dependencies_and_uploads_nothing(hosted: Hosted) -> None:
    code, output = hosted.cli("task", "push", "refund")
    assert code == 1
    assert "nothing was uploaded" in output
    assert "environment/queue is not pushed yet" in output
    assert "--with-deps" in output
    assert hosted.fake.writes == []


def test_push_with_deps_orders_dependencies_and_repeats_without_duplicates(
    hosted: Hosted,
) -> None:
    code, output = hosted.cli("task", "push", "refund", "--with-deps", "--json")
    assert code == 0, output
    steps = json.loads(output)["steps"]
    assert [step["resource"] for step in steps] == [
        "environment/queue",
        "verifier/resolved",
        "task/refund",
    ]
    assert {step["status"] for step in steps} == {"pushed"}
    assert hosted.fake.revision_count() == 3
    assert all(parent["visibility"] == "private" for parent in hosted.fake.parents.values())
    task_revision = hosted.fake.revisions[
        hosted.fake.parents[(hosted.project_id, "tasks", "refund")]["id"]
    ][0]
    assert {item["kind"] for item in task_revision["dependencies"]} == {"environment", "verifier"}

    lock = hosted.project.read_lock()
    assert lock.project_id == hosted.project_id
    assert lock.resources["task/refund"].revision_id == task_revision["id"]
    assert lock.resources["task/refund"].dependencies == ["environment/queue", "verifier/resolved"]

    writes = len(hosted.fake.writes)
    packages = dict(hosted.fake.packages)
    code, output = hosted.cli("task", "push", "refund", "--json")
    assert code == 0, output
    assert {step["status"] for step in json.loads(output)["steps"]} == {"unchanged"}
    assert hosted.fake.revision_count() == 3
    assert hosted.fake.packages == packages
    assert len(hosted.fake.writes) == writes


def test_a_changed_resource_becomes_the_next_numbered_revision(hosted: Hosted) -> None:
    code, output = hosted.cli("task", "push", "refund", "--with-deps", "--json")
    assert code == 0, output
    first = json.loads(output)["steps"][-1]
    assert (first["number"], first["version"], first["revision"]) == (1, "0.1.0", "#1 (0.1.0)")

    instruction = hosted.project.root / "tasks/refund/instruction.md"
    instruction.write_text("Review order A-1 carefully.\n")
    code, output = hosted.cli("task", "push", "refund", "--json")
    assert code == 0, output
    step = json.loads(output)["steps"][-1]
    assert (step["status"], step["number"], step["version"]) == ("pushed", 2, None)
    assert step["note"] == "version 0.1.0 already names #1 (0.1.0)"
    assert hosted.fake.revision_count() == 4
    manifest = (hosted.project.root / "tasks/refund/task.yaml").read_text()
    assert "version: 0.1.0" in manifest
    parent = hosted.fake.parents[(hosted.project_id, "tasks", "refund")]
    newest = hosted.fake.revisions[parent["id"]][-1]
    assert newest["parent_revision_id"] == first["revision_id"]
    lock = hosted.project.read_lock().resources["task/refund"]
    assert (lock.number, lock.version) == (2, None)


def test_release_labels_the_revision_matching_the_local_files(hosted: Hosted) -> None:
    assert hosted.cli("task", "push", "refund", "--with-deps")[0] == 0
    (hosted.project.root / "tasks/refund/instruction.md").write_text("Carefully.\n")
    code, output = hosted.cli("task", "release", "refund", "1.0.0", "--json")
    assert code == 0, output
    step = json.loads(output)["steps"][-1]
    assert (step["number"], step["version"]) == (2, "1.0.0")
    assert hosted.project.read_lock().resources["task/refund"].version == "1.0.0"

    code, output = hosted.cli("task", "release", "refund", "1.0.0")
    assert code == 0, output
    code, output = hosted.cli("task", "release", "refund", "1.0.1")
    assert code == 1
    assert "already released as 1.0.0" in output
    (hosted.project.root / "tasks/refund/instruction.md").write_text("Again.\n")
    code, output = hosted.cli("task", "release", "refund", "1.0.0")
    assert code == 1
    assert "1.0.0 already names #2 (1.0.0)" in output
    code, output = hosted.cli("task", "release", "refund", "v2")
    assert code == 1
    assert "MAJOR.MINOR.PATCH" in output


def test_a_push_on_top_of_unsynced_hosted_changes_is_refused(hosted: Hosted) -> None:
    assert hosted.cli("verifier", "push", "resolved")[0] == 0
    parent = hosted.fake.parents[(hosted.project_id, "verifiers", "resolved")]
    theirs = {**hosted.fake.revisions[parent["id"]][0], "id": "rev_theirs", "number": 2}
    theirs.update(content_hash="sha256:" + "b" * 64, version=None)
    hosted.fake.revisions[parent["id"]].append(theirs)
    parent["current_revision_id"] = "rev_theirs"

    verifier = next((hosted.project.root / "verifiers/resolved").glob("*.py"))
    verifier.write_text(verifier.read_text() + "\n# local edit\n")
    code, output = hosted.cli("verifier", "push", "resolved")
    assert code == 1
    assert "hosted #2, synced #1 (0.1.0)" in output
    code, output = hosted.cli("verifier", "push", "resolved", "--force", "--json")
    assert code == 0, output
    assert json.loads(output)["steps"][-1]["number"] == 3


def test_push_refuses_credential_files(hosted: Hosted) -> None:
    (hosted.project.root / "environments/queue/.env").write_text("OPENAI_API_KEY=secret\n")
    code, output = hosted.cli("env", "push", "queue")
    assert code == 1
    assert ".env" in output
    assert hosted.fake.writes == []


def test_server_hash_disagreement_is_reported_and_the_saved_revision_recorded(
    hosted: Hosted,
) -> None:
    hosted.fake.hasher = lambda collection, slug, payload: "sha256:" + "f" * 64
    code, output = hosted.cli("verifier", "push", "resolved")
    assert code == 1
    assert "saved these revisions but hashed them differently" in output
    assert "does not report its Plural version" in output
    pinned = hosted.project.read_lock().resources["verifier/resolved"]
    assert pinned.revision_id is not None

    # The lock knows the revision, so the next push needs no --force.
    hosted.fake.hasher = hasher_for(hosted.project.root)
    code, output = hosted.cli("verifier", "push", "resolved")
    assert code == 0, output


def test_a_batch_push_the_server_hashes_differently_saves_nothing(hosted: Hosted) -> None:
    hosted.fake.server = {**BATCH_SERVER, "capabilities": ["batch_push", "push_content_hash"]}
    real = hasher_for(hosted.project.root)
    hosted.fake.hasher = lambda collection, slug, payload: (
        "sha256:" + "f" * 64 if collection == "environments" else real(collection, slug, payload)
    )

    code, output = hosted.cli("project", "push", "--yes")
    assert code == 1
    assert "The server refused the push, so nothing was saved." in output
    assert "environment/queue: the server's Plural 0.23.1 computed content hash" in output
    assert "`uv add plural==0.23.1`" in output
    assert hosted.fake.revision_count() == 0
    assert hosted.project.read_lock().resources == {}


def test_a_hash_mismatch_on_the_same_plural_does_not_suggest_upgrading() -> None:
    from plural import __version__
    from plural.project.layout import ResourceRef
    from plural.project.sync import _hash_mismatch

    text = _hash_mismatch(
        ResourceRef("environment", "queue"), None, "sha256:a", "sha256:b", None, __version__
    )
    assert "Plural bug" in text
    assert "uv add" not in text


@pytest.mark.parametrize(
    ("server", "client", "says", "never"),
    [
        # Tonight's case: the client had the bug, and the server's release had the fix.
        ("v0.44.2", "0.44.1", "Upgrade it here: `uv add plural==0.44.2`", "upgrade it to"),
        ("0.43.0", "0.44.1", "Ask its admin to upgrade it to 0.44.1", "Upgrade it here"),
        ("v0.44.0-2-gd98d6414-dirty", "0.44.1", "unreleased build", "uv add"),
        (None, "0.44.1", "does not report its Plural version", "uv add"),
        ("0.44.1", "0.44.1", "Plural bug", "uv add"),
    ],
)
def test_a_hash_mismatch_says_which_side_to_upgrade(
    server: str | None, client: str, says: str, never: str
) -> None:
    from plural.project.sync import _version_advice

    advice = _version_advice(server, client)
    assert says in advice and never not in advice
    assert "plural==v" not in advice


def test_a_hash_mismatch_names_the_fields_that_differ() -> None:
    from plural.environments.definition import EnvironmentDefinition
    from plural.project.sync import _differing_fields

    local = EnvironmentDefinition(name="queue", description="new words")
    stored = {**local.model_dump(mode="json"), "description": "old words", "version": "9.9.9"}
    assert _differing_fields(local, stored) == ["description"]


def test_an_environment_pushes_its_description(hosted: Hosted) -> None:
    from plural.environments.definition import EnvironmentDefinition

    accepted = [*EnvironmentDefinition.model_fields, "parent_revision_id", "lineage"]
    hosted.fake.server = {**BATCH_SERVER, "fields": {"environment": accepted}}
    assert hosted.cli("env", "push", "queue")[0] == 0
    revision = hosted.fake.revisions[next(iter(hosted.fake.revisions))][0]
    assert "description" in revision["payload"]


def test_an_older_server_gets_no_environment_description(hosted: Hosted) -> None:
    assert hosted.cli("env", "push", "queue")[0] == 0
    revision = hosted.fake.revisions[next(iter(hosted.fake.revisions))][0]
    assert "description" not in revision["payload"]


def test_pull_restores_files_and_protects_local_edits(hosted: Hosted) -> None:
    assert hosted.cli("task", "push", "refund", "--with-deps")[0] == 0
    root = hosted.project.root
    original = tree_digest(root / "tasks/refund")

    import shutil

    shutil.rmtree(root / "tasks/refund")
    shutil.rmtree(root / "environments/queue")
    code, output = hosted.cli("task", "pull", "refund", "--with-deps")
    assert code == 0, output
    assert tree_digest(root / "tasks/refund") == original
    assert (root / "environments/queue/environment.py").is_file()
    assert hosted.cli("task", "validate", "refund")[0] == 0

    code, output = hosted.cli("task", "pull", "refund")
    assert code == 0 and "unchanged" in output

    (root / "tasks/refund/instruction.md").write_text("local edit\n")
    code, output = hosted.cli("task", "pull", "refund")
    assert code == 1
    assert "--force" in output
    assert (root / "tasks/refund/instruction.md").read_text() == "local edit\n"

    code, output = hosted.cli("task", "pull", "refund", "--force", "--json")
    assert code == 0, output
    backup = Path(json.loads(output)[-1]["backup"])
    assert (backup / "instruction.md").read_text() == "local edit\n"
    assert tree_digest(root / "tasks/refund") == original


def _web_app_task(hosted: Hosted, slug: str) -> None:
    """A Task saved in the web app: a definition and dependency pins, no package."""
    fake = hosted.fake
    source = fake.revisions[fake.parents[(hosted.project_id, "tasks", "refund")]["id"]][0]
    parent = {"id": f"tas_{slug}", "slug": slug, "name": "Web Task", "visibility": "private"}
    fake.parents[(hosted.project_id, "tasks", slug)] = parent
    fake.revisions[parent["id"]] = [
        {
            "id": f"rev_{slug}",
            "version": "0.1.0",
            "content_hash": "sha256:" + "a" * 64,
            "package_digest": None,
            "status": "available",
            "dependencies": source["dependencies"],
            "definition": {
                "name": "Web Task",
                "version": "0.1.0",
                "instructions": "Review order C-3 and submit refunded or denied.",
                "info": {"authors": [], "keywords": []},
                "goals": [],
                "resources": [],
                "initial_state": {"order": "C-3", "refundable": True},
                "reset_options": {},
            },
        }
    ]


def test_pull_writes_a_web_app_task_and_the_dependencies_it_lacks(hosted: Hosted) -> None:
    import shutil

    assert hosted.cli("task", "push", "refund", "--with-deps")[0] == 0
    _web_app_task(hosted, "web-task")
    root = hosted.project.root
    shutil.rmtree(root / "environments/queue")

    code, output = hosted.cli("task", "pull", "web-task", "--json")
    assert code == 0, output
    steps = json.loads(output)
    assert [step["resource"] for step in steps] == ["environment/queue", "task/web-task"]
    assert [step["rebuilt"] for step in steps] == [False, True]
    manifest = (root / "tasks/web-task/task.yaml").read_text()
    assert "name: web-task" in manifest
    assert "title: Web Task" in manifest
    assert "environment: queue" in manifest
    assert "order: C-3" in manifest
    # Stored values that differ from the manifest default are kept, since they are hashed.
    assert "keywords: []" in manifest
    assert "goals" not in manifest
    assert (root / "tasks/web-task/instruction.md").read_text().startswith("Review order C-3")
    assert hosted.cli("task", "validate", "web-task")[0] == 0
    assert hosted.project.read_lock().resources["task/web-task"].revision_id == "rev_web-task"


def test_pull_writes_a_title_stored_in_its_own_field(hosted: Hosted) -> None:
    assert hosted.cli("task", "push", "refund", "--with-deps")[0] == 0
    _web_app_task(hosted, "web-task")
    parent = hosted.fake.parents[(hosted.project_id, "tasks", "web-task")]
    definition = hosted.fake.revisions[parent["id"]][0]["definition"]
    definition |= {"name": "web-task", "title": "Order review"}

    code, output = hosted.cli("task", "pull", "web-task")
    assert code == 0, output
    manifest = (hosted.project.root / "tasks/web-task/task.yaml").read_text()
    assert "name: web-task" in manifest
    assert "title: Order review" in manifest


def test_a_title_is_the_hosted_name_and_the_directory_is_the_slug(hosted: Hosted) -> None:
    manifest = hosted.project.root / "tasks/refund/task.yaml"
    text = manifest.read_text().replace("name: refund", "name: refund\ntitle: Refund A-1")
    manifest.write_text(text)
    code, output = hosted.cli("task", "push", "refund", "--with-deps")
    assert code == 0, output
    parent = hosted.fake.parents[(hosted.project_id, "tasks", "refund")]
    assert parent["name"] == "Refund A-1"
    pushed = hosted.fake.revisions[parent["id"]][0]["payload"]
    assert (pushed["name"], pushed["title"]) == ("refund", "Refund A-1")
    assert hosted.cli("task", "validate", "refund")[0] == 0

    code, output = hosted.cli("task", "push", "refund", "--json")
    assert {step["status"] for step in json.loads(output)["steps"]} == {"unchanged"}

    manifest.write_text(text.replace("Refund A-1", "Refund triage"))
    code, output = hosted.cli("task", "push", "refund", "--json")
    assert code == 0, output
    assert {step["status"] for step in json.loads(output)["steps"]} == {"unchanged"}
    assert parent["name"] == "Refund triage"
    assert parent["slug"] == "refund"
    assert len(hosted.fake.revisions[parent["id"]]) == 1


def test_a_run_pulls_a_task_that_only_the_hosted_project_has(hosted: Hosted) -> None:
    assert hosted.cli("task", "push", "refund", "--with-deps")[0] == 0
    _web_app_task(hosted, "web-task")
    code, output = hosted.cli("run", "--task", "web-task", "--agent", "baseline", "--record")
    assert code == 0, output
    assert "Pulled from the hosted project" in output
    assert "task/web-task 0.1.0" in output
    assert (hosted.project.root / "tasks/web-task/task.yaml").is_file()


def test_a_web_app_environment_without_files_still_cannot_be_pulled(hosted: Hosted) -> None:
    assert hosted.cli("env", "push", "queue")[0] == 0
    parent = hosted.fake.parents[(hosted.project_id, "environments", "queue")]
    hosted.fake.revisions[parent["id"]][0]["package_digest"] = None
    import shutil

    shutil.rmtree(hosted.project.root / "environments/queue")
    code, output = hosted.cli("env", "pull", "queue")
    assert code == 1
    assert "carries code" in output


def test_hosted_show_and_list_are_labeled(hosted: Hosted) -> None:
    assert hosted.cli("verifier", "push", "resolved")[0] == 0
    code, output = hosted.cli("verifier", "show", "resolved", "--hosted", "--json")
    assert code == 0, output
    payload = json.loads(output)
    assert payload["location"] == "hosted"
    assert payload["revisions"][0]["restorable"] is True

    code, output = hosted.cli("verifier", "list", "--json")
    assert code == 0, output
    labels = {(item["name"], item["location"]) for item in json.loads(output)}
    assert labels == {("resolved", "local"), ("resolved", "hosted")}

    code, output = hosted.cli("task", "show", "refund", "--json")
    assert json.loads(output)["location"] == "local"


def test_push_is_refused_when_the_scope_selects_another_project(hosted: Hosted, home: Path) -> None:
    other = hosted.fake.add_project("other")
    config = load_config()
    save_config(
        config.with_profile(
            "default",
            Profile(
                api_url="https://plural.test",
                account_id="acc_personal",
                project_id=other["id"],
                project_slug="other",
            ),
        )
    )
    code, output = hosted.cli("verifier", "push", "resolved")
    assert code == 1
    assert "bound to 'support-desk'" in output
    assert "plural auth scope --project support-desk" in output
    assert hosted.fake.writes == []


def test_a_hosted_run_pushes_the_revisions_it_needs_first(hosted: Hosted) -> None:
    code, output = hosted.cli("run", "--task", "refund", "--agent", "baseline", "--record")
    assert code == 0, output
    assert "Pushed to the hosted project first" in output
    assert "task/refund #1 (0.1.0)" in output
    job = hosted.fake.jobs[-1]
    task_parent = hosted.fake.parents[(hosted.project_id, "tasks", "refund")]
    agent_parent = hosted.fake.parents[(hosted.project_id, "agents", "baseline")]
    assert job["source"] == {
        "type": "task",
        "revision_id": hosted.fake.revisions[task_parent["id"]][0]["id"],
    }
    assert job["agent_revision_ids"] == [hosted.fake.revisions[agent_parent["id"]][0]["id"]]

    instruction = hosted.project.root / "tasks/refund/instruction.md"
    instruction.write_text("Review order A-1 carefully.\n")
    code, output = hosted.cli("run", "--task", "refund", "--agent", "baseline", "--record")
    assert code == 0, output
    assert "task/refund #2\n" in output
    assert "1 new revision has no version" in output
    assert "`plural task release refund 0.1.1`" in output
    assert "version: 0.1.0" in (hosted.project.root / "tasks/refund/task.yaml").read_text()
    newest = hosted.fake.revisions[task_parent["id"]][-1]
    assert (newest["number"], newest["version"]) == (2, None)
    assert hosted.fake.jobs[-1]["source"]["revision_id"] == newest["id"]

    code, output = hosted.cli("run", "--task", "refund", "--agent", "baseline", "--record")
    assert code == 0, output
    assert "Pushed to the hosted project first" not in output


def test_a_retained_version_is_callable_by_name(hosted: Hosted) -> None:
    root = hosted.project.root
    assert hosted.cli("run", "--task", "refund", "--agent", "baseline", "--record")[0] == 0
    instruction = root / "tasks/refund/instruction.md"
    instruction.write_text("Review order A-1 carefully.\n")
    assert hosted.cli("run", "--task", "refund", "--agent", "baseline", "--record")[0] == 0
    task_parent = hosted.fake.parents[(hosted.project_id, "tasks", "refund")]
    first, second = hosted.fake.revisions[task_parent["id"]]

    code, output = hosted.cli("run", "--task", "refund@1", "--agent", "baseline", "--record")
    assert code == 0, output
    assert "task/refund@1" in output
    assert "working copy is unchanged" in output
    assert hosted.fake.jobs[-1]["source"]["revision_id"] == first["id"]
    assert instruction.read_text() == "Review order A-1 carefully.\n"
    retained = root / ".plural/versions/task-refund@1/tasks/refund/instruction.md"
    assert retained.read_text() != instruction.read_text()

    for selector in ("0.1.0", first["content_hash"]):
        code, output = hosted.cli(
            "run", "--task", f"refund@{selector}", "--agent", "baseline", "--record"
        )
        assert code == 0, output
        assert hosted.fake.jobs[-1]["source"]["revision_id"] == first["id"]

    code, output = hosted.cli("run", "--task", "refund@2", "--agent", "baseline", "--record")
    assert code == 0, output
    assert "retained" not in output
    assert hosted.fake.jobs[-1]["source"]["revision_id"] == second["id"]

    code, output = hosted.cli("run", "--task", "refund@1", "--agent", "baseline", "--json")
    assert code == 0, output
    assert output.startswith("Using retained revisions")
    job_id = json.loads(output[output.index("{") :])["job_id"]
    assert (root / ".plural/jobs" / job_id).is_dir()

    code, output = hosted.cli("task", "show", "refund@#1", "--json")
    assert code == 0, output
    payload = json.loads(output)
    assert payload["location"] == "hosted"
    assert [item["number"] for item in payload["revisions"]] == [1]
    code, output = hosted.cli("task", "show", "refund@2", "--json")
    assert json.loads(output)["location"] == "local"

    code, output = hosted.cli("task", "pull", "refund@9")
    assert code == 1
    assert "has no revision 9" in output
    code, output = hosted.cli("task", "validate", "refund@1")
    assert code == 1
    assert "plural task pull refund@1" in output
    code, output = hosted.cli("run", "--task", "refund@", "--agent", "baseline")
    assert code == 1
    assert "no valid revision" in output


def test_tracked_model_run_records_an_agent_named_after_the_model(
    hosted: Hosted, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLURAL_API_KEY", "token")
    assert hosted.cli("task", "push", "refund", "--with-deps")[0] == 0
    _, output = hosted.cli("run", "-t", "refund", "-m", "openai/gpt-5.6-luna", "--record", "--json")
    assert (hosted.project_id, "agents", "openai-gpt-5-6-luna") in hosted.fake.parents, output


def test_project_push_uploads_every_resource_and_repeats_as_unchanged(hosted: Hosted) -> None:
    code, output = hosted.cli("push", "--yes", "--json")
    assert code == 0, output
    steps = json.loads(output)["steps"]
    assert steps
    assert {step["status"] for step in steps} == {"pushed"}
    assert hosted.fake.revision_count() == len(steps)

    writes = len(hosted.fake.writes)
    code, output = hosted.cli("project", "push", "--yes")
    assert code == 0, output
    assert "already pushed" in output
    assert len(hosted.fake.writes) == writes


def test_a_fresh_checkout_pushes_without_force_by_content_hash(hosted: Hosted) -> None:
    assert hosted.cli("project", "push", "--yes")[0] == 0
    revisions = hosted.fake.revision_count()
    lock = hosted.project.root / "plural.lock"

    lock.unlink()
    writes = len(hosted.fake.writes)
    code, output = hosted.cli("project", "push", "--yes", "--json")
    assert code == 0, output
    assert {step["action"] for step in json.loads(output)["steps"]} == {"unchanged"}
    assert len(hosted.fake.writes) == writes

    lock.unlink(missing_ok=True)
    (hosted.project.root / "tasks/refund/instruction.md").write_text("A newer copy.\n")
    code, output = hosted.cli("project", "push", "--yes", "--json")
    assert code == 0, output
    steps = json.loads(output)["steps"]
    assert "task/refund" in [step["resource"] for step in steps if step["status"] == "pushed"]
    assert hosted.fake.revision_count() > revisions


def test_project_push_adds_a_revision_for_a_change_without_touching_files(
    hosted: Hosted,
) -> None:
    assert hosted.cli("project", "push", "--yes")[0] == 0
    revisions = hosted.fake.revision_count()
    instruction = hosted.project.root / "tasks/refund/instruction.md"
    instruction.write_text("Review order A-1 carefully.\n")
    manifest = hosted.project.root / "tasks/refund/task.yaml"
    before = manifest.read_text()

    code, output = hosted.cli("project", "push", "--yes")
    assert code == 0, output
    assert "task/refund" in output and "new revision" in output
    assert manifest.read_text() == before

    code, output = hosted.cli("project", "push", "--yes", "--json")
    assert code == 0, output
    assert hosted.fake.revision_count() > revisions
    changed = [step for step in json.loads(output)["steps"] if step["action"] != "unchanged"]
    assert changed == []


def test_dropped_versions_are_one_line_and_bump_patch_takes_the_next_free_one(
    hosted: Hosted,
) -> None:
    assert hosted.cli("project", "push", "--yes")[0] == 0
    for name in ("refund", "deny"):
        (hosted.project.root / f"tasks/{name}/instruction.md").write_text("Edited.\n")
    code, output = hosted.cli("project", "push", "--yes")
    assert code == 0, output
    assert output.count("no version") == 1
    assert "3 new revisions have no version" in output
    assert "task/deny, task/refund, benchmark/basics" in output
    assert "`plural task release " in output and " 0.1.1`" in output

    for name in ("refund", "deny"):
        (hosted.project.root / f"tasks/{name}/instruction.md").write_text("Again.\n")
    code, output = hosted.cli("project", "push", "--yes", "--bump", "patch")
    assert code == 0, output
    assert "no version" not in output
    assert hosted.project.read_lock().resources["task/refund"].version == "0.1.1"

    code, output = hosted.cli("project", "push", "--bump", "minor")
    assert code == 1
    assert "--bump takes patch" in output


def test_project_push_asks_before_uploading_without_yes(hosted: Hosted) -> None:
    code, output = hosted.cli("project", "push")
    assert code == 1
    assert "--yes" in output
    assert hosted.fake.writes == []


def test_project_push_looks_each_resource_up_once(hosted: Hosted) -> None:
    assert hosted.cli("project", "push", "--yes")[0] == 0
    (hosted.project.root / "tasks/refund/instruction.md").write_text(
        "Review order A-1 carefully.\n"
    )
    hosted.fake.requests.clear()

    code, output = hosted.cli("project", "push", "--yes")
    assert code == 0, output
    lookups = [
        path
        for method, path in hosted.fake.requests
        if method == "GET" and path.endswith("/tasks/refund")
    ]
    assert len(lookups) == 1


def test_a_failed_push_keeps_the_revisions_pushed_alongside_it(hosted: Hosted) -> None:
    hosted.fake.failing.add("tasks/deny")

    code, _output = hosted.cli("project", "push", "--yes")
    assert code != 0
    pinned = hosted.project.read_lock().resources
    assert {"environment/queue", "verifier/resolved", "task/refund", "agent/baseline"} <= set(
        pinned
    )
    assert "task/deny" not in pinned
    assert "benchmark/basics" not in pinned
    assert not any(
        collection == "benchmarks" for _project, collection, _slug in hosted.fake.parents
    )


def test_models_list_comes_from_the_hosted_policy(hosted: Hosted) -> None:
    code, output = hosted.cli("model", "list", "--provider", "anthropic", "--json")
    assert code == 0, output
    payload = json.loads(output)
    assert payload["source"] == "hosted"
    assert [item["id"] for item in payload["models"]] == ["anthropic/claude-sonnet-5"]


def test_a_wanted_version_labels_only_when_free_and_not_a_number() -> None:
    from plural.project.sync import HostedRevision, _label

    released = HostedRevision("res", "rev-1", "1.0.0", "sha256:a", None, number=1)
    assert _label(None, [released]) == (None, None, None)
    assert _label("1.1.0", [released]) == ("1.1.0", None, None)
    assert _label("1.0.0", [released]) == (
        None,
        "version 1.0.0 already names #1 (1.0.0)",
        "1.0.1",
    )
    assert _label("1.0.0", [released], "patch") == ("1.0.1", None, None)
    version, note, _ = _label("7", [released])
    assert version is None
    assert note is not None and "#7" in note


def test_push_uploads_a_tasks_files_once_and_pull_restores_them(
    hosted: Hosted, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib

    monkeypatch.setenv("PLURAL_BLOB_CACHE", str(tmp_path / "blobs"))
    drawing = b"%PDF-1.7\n\xff\xfe\0sheet A-201"
    folder = hosted.project.root / "tasks/refund/resources"
    folder.mkdir()
    (folder / "A-201.pdf").write_bytes(drawing)
    assert hosted.cli("task", "push", "refund", "--with-deps")[0] == 0
    digest = "sha256:" + hashlib.sha256(drawing).hexdigest()
    assert hosted.fake.blobs == {digest: drawing}

    _web_app_task(hosted, "web-task")
    web = hosted.fake.revisions["tas_web-task"][0]["definition"]
    web["resources"] = [
        {
            "kind": "file",
            "name": "A-201.pdf",
            "path": "drawings/A-201.pdf",
            "content_type": "application/pdf",
            "delivery": "blob",
            "digest": digest,
        },
        {
            "kind": "file",
            "name": "notes.md",
            "path": "notes.md",
            "content_type": "text/markdown",
            "delivery": "inline",
            "content": "# Notes",
        },
    ]
    monkeypatch.setenv("PLURAL_BLOB_CACHE", str(tmp_path / "fresh"))
    code, output = hosted.cli("task", "pull", "web-task")
    assert code == 0, output
    task = hosted.project.root / "tasks/web-task"
    assert (task / "drawings/A-201.pdf").read_bytes() == drawing
    assert (task / "notes.md").read_text() == "# Notes"
    assert hosted.cli("task", "validate", "web-task")[0] == 0


BATCH_SERVER = {"plural": "0.23.1", "source": "release", "capabilities": ["batch_push"]}


def test_a_batch_push_saves_every_revision_in_one_request(hosted: Hosted) -> None:
    hosted.fake.server = dict(BATCH_SERVER)

    code, output = hosted.cli("project", "push", "--yes")
    assert code == 0, output
    assert ("POST", "/api/v1/push") in hosted.fake.requests
    assert not any(path.endswith("/revisions") for _method, path in hosted.fake.writes)
    pinned = hosted.project.read_lock().resources
    assert {"environment/queue", "task/refund", "benchmark/basics"} <= set(pinned)
    assert "Pushed:\n  environment/queue #1" in output

    writes = len(hosted.fake.writes)
    code, output = hosted.cli("project", "push", "--yes")
    assert code == 0, output
    assert len(hosted.fake.writes) == writes


def test_a_refused_batch_push_saves_nothing_and_names_the_resource(hosted: Hosted) -> None:
    hosted.fake.server = dict(BATCH_SERVER)
    hosted.fake.failing.add("tasks/deny")

    code, output = hosted.cli("project", "push", "--yes")
    assert code == 1
    assert "The server refused the push, so nothing was saved." in output
    assert "task/deny: Internal Server Error" in output
    assert hosted.fake.revision_count() == 0
    assert hosted.project.read_lock().resources == {}


def test_a_field_the_server_does_not_accept_stops_the_push_before_any_upload(
    hosted: Hosted,
) -> None:
    hosted.fake.server = {
        **BATCH_SERVER,
        "plural": "v0.22.2-8-gae31446-dirty",
        "source": "checkout",
        "dirty": True,
        "fields": {"task": ["name"]},
    }

    code, output = hosted.cli("project", "push", "--yes")
    assert code == 1
    assert "v0.22.2-8-gae31446-dirty, a checkout with uncommitted changes" in output
    assert "instructions on task/deny, task/refund" in output
    assert hosted.fake.writes == []


def test_an_older_server_is_pushed_one_resource_at_a_time_naming_failures(
    hosted: Hosted,
) -> None:
    hosted.fake.failing.add("tasks/deny")

    code, output = hosted.cli("project", "push", "--yes")
    assert code == 1
    assert "The server refused task/deny." in output
    assert "saved and recorded in plural.lock: environment/queue" in output
    assert "\n  - Internal Server Error" in output
    assert "environment/queue" in hosted.project.read_lock().resources


def test_a_field_error_from_the_server_keeps_its_location() -> None:
    import httpx

    from plural.errors import InvalidRequestError
    from plural.hosted.api import raise_http

    response = httpx.Response(
        422,
        json={"detail": [{"loc": ["body", "expected"], "msg": "Extra inputs are not permitted"}]},
    )
    with pytest.raises(InvalidRequestError) as raised:
        raise_http(response)
    assert raised.value.message == "expected: Extra inputs are not permitted"
    assert raised.value.body == response.json()


def test_hosted_resources_named_by_slug_match_their_local_folders(hosted: Hosted) -> None:
    assert hosted.cli("project", "push", "--yes")[0] == 0
    code, output = hosted.cli("project", "push", "--yes")
    assert code == 0, output
    assert "not in this checkout" not in output
