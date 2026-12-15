"""Volumes: a persistent /memory folder, saved as versions between segments."""

from __future__ import annotations

import asyncio
import io
import os
import tarfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from plural import Agent
from plural.execution.engine.trial import TrialRunner
from plural.harness import native_runner
from plural.secret_scan import find_secrets
from plural.snapshots import Snapshotter
from plural.volumes import (
    LocalVolumeStore,
    ManifestEntry,
    VolumeSnapshotter,
    VolumeStore,
    check_path,
    diff_manifests,
    emit_version,
    manifest_version,
    version_event,
)

MODEL = "openai/gpt-5.6"


def _fake_key() -> str:
    # Built from parts so no credential-shaped string sits in the source.
    return "gh" + "p_" + "Q" * 20 + "7" * 20


def _volume(tmp_path: Path, name: str = "agent") -> tuple[LocalVolumeStore, str]:
    store = LocalVolumeStore(tmp_path / "store")
    return store, store.create_volume(name)


def _files(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_the_snapshotter_and_stores_meet_their_interfaces(tmp_path: Path) -> None:
    store, volume = _volume(tmp_path)
    assert isinstance(store, VolumeStore)
    assert isinstance(VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "m"), Snapshotter)


def test_files_written_in_one_segment_are_there_in_the_next(tmp_path: Path) -> None:
    store, volume = _volume(tmp_path)
    first = VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "one")
    assert first.start(None) is None
    assert first.available
    (tmp_path / "one/notes.md").write_text("Bought 10 AAPL at open.\n")
    (tmp_path / "one/harness").mkdir()
    (tmp_path / "one/harness/run.sh").write_text("#!/bin/sh\necho hi\n")
    (tmp_path / "one/harness/run.sh").chmod(0o755)
    saved = first.end(execution_id="exec-1", source="segment_end")
    assert saved.changed and saved.parent is None and saved.refused is None
    assert saved.version is not None and saved.version.provider == "plural"
    assert saved.diff_summary == {
        "added": ["harness/run.sh", "notes.md"],
        "removed": [],
        "changed": [],
    }

    # A restart: a new snapshotter and an empty folder, over the same store.
    second = VolumeSnapshotter(
        store, volume_id=volume, root=tmp_path / "two", cache_dir=tmp_path / "cache"
    )
    mounted = second.start(None)
    assert mounted == saved.version
    assert _files(tmp_path / "two") == _files(tmp_path / "one")
    assert os.stat(tmp_path / "two/harness/run.sh").st_mode & 0o777 == 0o755
    assert os.stat(tmp_path / "two/notes.md").st_mode & 0o777 == 0o644

    (tmp_path / "two/notes.md").write_text("Sold AAPL.\n")
    (tmp_path / "two/harness/run.sh").unlink()
    (tmp_path / "two/plan.txt").write_text("Hold cash.\n")
    again = second.end(execution_id="exec-2", source="segment_end")
    assert again.changed and again.parent == saved.version.version
    assert again.diff_summary == {
        "added": ["plan.txt"],
        "removed": ["harness/run.sh"],
        "changed": ["notes.md"],
    }
    assert again.version is not None
    history = store.versions(volume)
    assert [item["version"] for item in history] == [
        again.version.version,
        saved.version.version,
    ]
    assert history[0]["parent"] == saved.version.version
    assert history[0]["written_by_execution_id"] == "exec-2"
    assert store.latest(volume) == again.version.version

    # An older version can be pinned.
    third = VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "three")
    third.start(saved.version.version)
    assert _files(tmp_path / "three") == _files(tmp_path / "one")


def test_an_unchanged_folder_saves_no_new_version(tmp_path: Path) -> None:
    store, volume = _volume(tmp_path)
    snapshotter = VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "m")
    snapshotter.start(None)
    assert snapshotter.end(execution_id=None, source="segment_end").version is None
    (tmp_path / "m/a.txt").write_text("a")
    first = snapshotter.end(execution_id=None, source="segment_end")
    unchanged = snapshotter.end(execution_id=None, source="segment_end")
    assert unchanged.changed is False and unchanged.version == first.version
    assert len(store.versions(volume)) == 1


def test_start_replaces_whatever_the_folder_held(tmp_path: Path) -> None:
    store, volume = _volume(tmp_path)
    (tmp_path / "m/stale").mkdir(parents=True)
    (tmp_path / "m/stale/old.txt").write_text("old")
    VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "m").start(None)
    assert list((tmp_path / "m").iterdir()) == []


def test_a_file_holding_a_secret_is_left_out_with_a_warning(tmp_path: Path) -> None:
    store, volume = _volume(tmp_path)
    credential = "alpaca-" + "x1" * 12
    snapshotter = VolumeSnapshotter(
        store, volume_id=volume, root=tmp_path / "m", secret_values=[credential]
    )
    snapshotter.start(None)
    (tmp_path / "m/notes.md").write_text("Momentum works on Mondays.\n")
    (tmp_path / "m/keys.txt").write_text(f"token = {_fake_key()}\n")
    (tmp_path / "m/env.sh").write_text(f"export BROKER={credential}\n")
    saved = snapshotter.end(execution_id=None, source="segment_end")
    assert saved.changed
    assert saved.diff_summary["added"] == ["notes.md"]
    reasons = dict(saved.skipped)
    assert set(reasons) == {"keys.txt", "env.sh"}
    assert "GitHub token" in reasons["keys.txt"]
    assert "credential" in reasons["env.sh"]
    assert all(
        credential not in reason and _fake_key() not in reason for reason in reasons.values()
    )
    assert saved.version is not None
    assert set(store.get_manifest(volume, saved.version.version)) == {"notes.md"}


def test_the_secret_scan_names_kinds_never_values() -> None:
    aws = "AK" + "IA" + "Z" * 16
    private = "-----BEGIN " + "RSA PRIVATE KEY-----"
    assert find_secrets(b"nothing to see") == []
    assert find_secrets(f"id={aws}".encode()) == ["an AWS access key"]
    assert find_secrets(private.encode()) == ["a private key"]
    assert find_secrets(b"short", known=["short"]) == []
    assert find_secrets(b"a long-enough-value here", known=["long-enough-value"]) == [
        "a credential or secret value of this run"
    ]


def test_a_folder_over_the_size_cap_is_refused_and_the_previous_version_stays(
    tmp_path: Path,
) -> None:
    store, volume = _volume(tmp_path)
    snapshotter = VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "m", size_cap_bytes=10)
    snapshotter.start(None)
    (tmp_path / "m/a.txt").write_text("12345")
    first = snapshotter.end(execution_id=None, source="segment_end")
    assert first.changed and first.version is not None
    (tmp_path / "m/b.txt").write_text("123456")
    refused = snapshotter.end(execution_id=None, source="segment_end")
    assert refused.changed is False
    assert refused.refused is not None and "over its cap of 10 bytes" in refused.refused
    assert refused.version == first.version
    assert store.latest(volume) == first.version.version


def test_links_are_never_followed_out_of_the_folder(tmp_path: Path) -> None:
    store, volume = _volume(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("host file")
    snapshotter = VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "m")
    snapshotter.start(None)
    (tmp_path / "m/kept.txt").write_text("kept")
    (tmp_path / "m/link.txt").symlink_to(outside / "secret.txt")
    (tmp_path / "m/folder").symlink_to(outside, target_is_directory=True)
    saved = snapshotter.end(execution_id=None, source="segment_end")
    assert saved.diff_summary["added"] == ["kept.txt"]
    assert {path for path, _ in saved.skipped} == {"link.txt", "folder"}


def test_a_blob_that_does_not_match_its_hash_is_refused(tmp_path: Path) -> None:
    store, volume = _volume(tmp_path)
    with pytest.raises(ValueError, match="hash to"):
        store.put_blob(volume, "0" * 64, b"not zeros")
    entry = ManifestEntry(sha256="1" * 64, size=1, mode=0o644)
    with pytest.raises(ValueError, match="has not been uploaded"):
        store.post_version(volume, parent=None, manifest={"a": entry}, execution_id=None)


def test_blobs_are_kept_once_per_store(tmp_path: Path) -> None:
    store = LocalVolumeStore(tmp_path / "org-a")
    other = LocalVolumeStore(tmp_path / "org-b")
    volumes = [store.create_volume("one"), store.create_volume("two"), other.create_volume("x")]
    stores = [store, store, other]
    for index, (owner, volume) in enumerate(zip(stores, volumes, strict=True)):
        snapshotter = VolumeSnapshotter(owner, volume_id=volume, root=tmp_path / f"m{index}")
        snapshotter.start(None)
        (tmp_path / f"m{index}/same.txt").write_text("the same bytes")
        snapshotter.end(execution_id=None, source="segment_end")
    assert len(list((tmp_path / "org-a/blobs").rglob("*/*"))) == 1
    assert len(list((tmp_path / "org-b/blobs").rglob("*/*"))) == 1


def test_a_version_exports_as_a_tar_that_round_trips(tmp_path: Path) -> None:
    store, volume = _volume(tmp_path)
    snapshotter = VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "m")
    snapshotter.start(None)
    assert snapshotter.export(tmp_path / "none.tar") is None
    (tmp_path / "m/deep/er").mkdir(parents=True)
    (tmp_path / "m/deep/er/data.bin").write_bytes(bytes(range(256)))
    (tmp_path / "m/readme.md").write_text("hello")
    snapshotter.end(execution_id=None, source="segment_end")
    archive = snapshotter.export(tmp_path / "out/volume.tar")
    assert archive is not None
    with tarfile.open(archive) as handle:
        names = handle.getnames()
        extracted = {
            name: handle.extractfile(name).read()  # type: ignore[union-attr]
            for name in names
        }
    assert extracted == _files(tmp_path / "m")
    assert snapshotter.report()["version"] == snapshotter.current.version  # type: ignore[union-attr]


def test_files_belong_to_the_owner_when_one_is_given(tmp_path: Path) -> None:
    store, volume = _volume(tmp_path)
    writer = VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "a")
    writer.start(None)
    (tmp_path / "a/x/y.txt").parent.mkdir()
    (tmp_path / "a/x/y.txt").write_text("y")
    writer.end(execution_id=None, source="segment_end")
    uid = os.getuid()
    VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "b", owner_uid=uid).start(None)
    assert {path.stat().st_uid for path in (tmp_path / "b").rglob("*")} == {uid}


def test_manifest_versions_are_the_hash_the_service_computes() -> None:
    manifest = {
        "notes.md": ManifestEntry(sha256="a" * 64, size=3, mode=0o644),
        "harness/run.sh": ManifestEntry(sha256="b" * 64, size=10, mode=0o755),
    }
    # The same vector is pinned in pluralintel's tests; both sides must agree.
    assert manifest_version(manifest) == (
        "f8ff0e6ffc6f81a4e9cf23270b1651df68948a4d29133f9ea50e76e6500a8121"
    )
    assert manifest_version(dict(reversed(list(manifest.items())))) == manifest_version(manifest)
    changed = {**manifest, "notes.md": ManifestEntry(sha256="a" * 64, size=3, mode=0o755)}
    assert diff_manifests(manifest, changed)["changed"] == ["notes.md"]


@pytest.mark.parametrize("path", ["", "/abs", "a/../b", "a//b", "./a", "a\\b", "a\nb"])
def test_manifest_paths_stay_inside_the_volume(path: str) -> None:
    with pytest.raises(ValueError):
        check_path(path)


def test_the_version_event_carries_the_live_streams_keys(tmp_path: Path) -> None:
    store, volume = _volume(tmp_path)
    snapshotter = VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "m")
    snapshotter.start(None)
    (tmp_path / "m/harness").mkdir()
    (tmp_path / "m/harness/harness.py").write_text("print('v1')\n")
    saved = snapshotter.end(execution_id=None, source="harness_changed")
    emitted: list[tuple[str, dict[str, Any], str]] = []
    assert emit_version(
        saved,
        lambda kind, payload, key: emitted.append((kind, payload, key)),
        agent_id="agt_1",
        source="harness_changed",
        at="2026-12-14T15:00:00Z",
    )
    kind, payload, key = emitted[0]
    assert saved.version is not None
    assert kind == "version"
    assert key == f"{volume}:version:{saved.version.version}"
    assert payload == {
        "agent_id": "agt_1",
        "volume_id": volume,
        "version": saved.version.version,
        "parent": None,
        "source": "harness_changed",
        "harness_changed": True,
        "diff_summary": {"added": ["harness/harness.py"], "removed": [], "changed": []},
        "at": "2026-12-14T15:00:00Z",
    }
    unchanged = snapshotter.end(execution_id=None, source="segment_end")
    assert version_event(unchanged, agent_id="agt_1", source="segment_end") is None


def test_volume_is_an_agent_field_that_keeps_old_hashes() -> None:
    plain = Agent(model=MODEL, name="trader")
    with_volume = Agent(model=MODEL, name="trader", volume=True)
    assert "volume" not in plain.model_dump(mode="json")
    assert with_volume.model_dump(mode="json")["volume"] is True
    assert plain.content_hash != with_volume.content_hash
    assert plain.content_hash == Agent(model=MODEL, name="trader", volume=False).content_hash
    definition = with_volume._definition()
    assert definition.volume is True
    assert "volume" not in plain._definition().model_dump(mode="json")


def _call(name: str, **arguments: Any) -> dict[str, Any]:
    import json

    return {"id": f"call_{name}", "function": {"name": name, "arguments": json.dumps(arguments)}}


def _dispatch(tools: Any, name: str, **arguments: Any) -> str:
    outcome = tools.dispatch(_call(name, **arguments), deadline=1e12, turn=1)
    return str(outcome.message["content"])


def test_native_file_tools_reach_memory_beside_the_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLURAL_SANDBOX_ROOT", str(tmp_path / "sandbox"))
    (tmp_path / "sandbox/workspace/environment").mkdir(parents=True)
    memory = tmp_path / "memory"
    memory.mkdir()
    (tmp_path / "elsewhere.txt").write_text("not yours")
    (memory / "escape").symlink_to(tmp_path / "elsewhere.txt")
    environment = {"workspace": "/workspace/environment", "memory": str(memory)}
    tools = native_runner._WorkspaceTools(environment, [])
    assert "/memory" in tools.declarations()[0]["function"]["description"]
    assert "Wrote" in _dispatch(tools, "write_file", path="/memory/notes/day1.md", content="hi")
    assert (memory / "notes/day1.md").read_text() == "hi"
    assert _dispatch(tools, "read_file", path="/memory/notes/day1.md") == "hi"
    assert "/memory/notes/day1.md" in _dispatch(tools, "list_files", path="/memory")
    assert "outside /memory" in _dispatch(tools, "read_file", path="/memory/../elsewhere.txt")
    assert "outside /memory" in _dispatch(tools, "read_file", path="/memory/escape")
    _dispatch(tools, "write_file", path="here.txt", content="workspace")
    assert (tmp_path / "sandbox/workspace/environment/here.txt").read_text() == "workspace"


def test_with_apps_the_file_tools_reach_only_memory(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    environment = {"workspace": str(tmp_path / "ws"), "memory": str(memory)}
    tools = native_runner._WorkspaceTools(
        environment, [{"capability": "shell", "reason": "no"}], memory_only=True, reserved={"run"}
    )
    assert set(tools.offered) == {"read_file", "write_file", "list_files"}
    _dispatch(tools, "write_file", path="plan.md", content="buy low")
    assert (memory / "plan.md").read_text() == "buy low"
    assert "outside /memory" in _dispatch(tools, "read_file", path=str(tmp_path / "ws/x"))
    assert "outside /memory" in _dispatch(tools, "read_file", path="../ws/x")


class _Result:
    def __init__(self, **fields: Any) -> None:
        self.fields = fields

    def model_copy(self, *, update: dict[str, Any]) -> _Result:
        return _Result(**{**self.fields, **update})


class _Runner(TrialRunner):
    """A TrialRunner whose sandbox steps are stubs, to see the Volume wiring alone."""

    def __init__(self, volume: VolumeSnapshotter, root: Path, *, uses: bool = True) -> None:
        self.volume = volume
        self.volume_version = None
        self.volume_save = None
        self.root = root
        self.recorded: list[Any] = []
        self._agent = SimpleNamespace(name="careful", agent=SimpleNamespace(volume=uses))
        self.emit = None
        self.harness_watch_seconds = 60.0
        self.harness_source = None
        self._segment = None

    @property
    def agent(self) -> Any:
        return self._agent

    def _plan(self, retry: int, execution_id: int) -> Any:
        return None

    def _begin(self, attempt: Any) -> Any:
        return None

    async def _authorize(self, attempt: Any) -> None:
        return None

    async def _provision(self, attempt: Any) -> Any:
        return None

    async def _setup(self, attempt: Any, handle: Any) -> None:
        return None

    async def _execute(self, attempt: Any, handle: Any) -> None:
        notes = self.root / "notes.md"
        notes.write_text(notes.read_text() + "+" if notes.exists() else "+")

    async def _collect(self, attempt: Any, handle: Any) -> None:
        return None

    async def _verify(self, attempt: Any) -> None:
        return None

    async def _teardown(self, attempt: Any, handle: Any) -> None:
        return None

    async def _scored(self, attempt: Any) -> Any:
        return _Result(volume_in=None, volume_out=None)

    async def _record(self, attempt: Any, result: Any, heartbeat: Any) -> None:
        self.recorded.append(result)


def test_a_trial_execution_records_the_volume_it_read_and_wrote(tmp_path: Path) -> None:
    store, volume = _volume(tmp_path)
    first = _Runner(VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "a"), tmp_path / "a")
    one = asyncio.run(first.run(0, 1))
    assert one.fields["volume_in"] is None
    assert one.fields["volume_out"].version == store.latest(volume)
    second = _Runner(
        VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "b"), tmp_path / "b"
    )
    two = asyncio.run(second.run(0, 1))
    assert two.fields["volume_in"] == one.fields["volume_out"]
    assert (tmp_path / "b/notes.md").read_text() == "++"
    assert second.volume_save is not None and second.volume_save.diff_summary["changed"] == [
        "notes.md"
    ]
    unused = _Runner(
        VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "c"), tmp_path / "c", uses=False
    )
    (tmp_path / "c").mkdir()
    assert asyncio.run(unused.run(0, 1)).fields == {"volume_in": None, "volume_out": None}


def test_tar_entries_are_plain_files(tmp_path: Path) -> None:
    store, volume = _volume(tmp_path)
    snapshotter = VolumeSnapshotter(store, volume_id=volume, root=tmp_path / "m")
    snapshotter.start(None)
    (tmp_path / "m/a.txt").write_text("a")
    snapshotter.end(execution_id=None, source="segment_end")
    buffer = io.BytesIO((snapshotter.export(tmp_path / "v.tar") or Path()).read_bytes())
    with tarfile.open(fileobj=buffer) as handle:
        assert all(member.isfile() for member in handle.getmembers())


def test_a_volume_never_saves_python_bytecode(tmp_path: Path) -> None:
    from plural.volumes import harness_path

    store = LocalVolumeStore(tmp_path / "store")
    volume = store.create_volume("bytecode")
    root = tmp_path / "memory"
    snapshot = VolumeSnapshotter(store, volume_id=volume, root=root)
    snapshot.start(None)
    (root / "harness" / "__pycache__").mkdir(parents=True)
    (root / "harness" / "harness.py").write_text("x = 1\n")
    (root / "harness" / "__pycache__" / "harness.cpython-312.pyc").write_bytes(b"\0pyc")
    (root / "stray.pyc").write_bytes(b"\0pyc")
    saved = snapshot.end(execution_id=None, source="segment_end")
    assert saved.version is not None
    manifest = store.get_manifest(volume, saved.version.version)
    assert sorted(manifest) == ["harness/harness.py"]
    assert not harness_path("harness/__pycache__/harness.cpython-312.pyc")
