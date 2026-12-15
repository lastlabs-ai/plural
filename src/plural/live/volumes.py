"""A live run's Volume per Agent: start a version at each segment, save one at its end.

Stand-in: Volumes (L5) are not merged yet. This module codes against the
agreed interface, ``plural.volumes.VolumeSnapshotter`` and ``LocalVolumeStore``,
and uses them when they exist. Until then a small local implementation with
the same methods stands in: it versions a folder on the runner's side by
content hash, leaves out files that hold a credential's value, and is enough
for the offline driver and its tests. It does not mount anything in the sandbox.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import shutil
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Protocol

from plural.volumes import VolumeVersion

VersionSource = Literal["segment_end", "harness_changed"]


class Snapshotter(Protocol):
    """What the runner calls around each segment (``plural.volumes.VolumeSnapshotter``)."""

    def start(self, version: str | None) -> VolumeVersion | None:
        """Put ``version``, or the latest, in the Volume's folder before a segment."""
        ...

    def end(self, *, execution_id: str | None, source: VersionSource) -> Any:
        """Save the folder as a new version after a segment."""
        ...


@dataclass(frozen=True)
class StandInSave:
    """What a save returns: the same fields as ``plural.volumes.VolumeSave``."""

    version: VolumeVersion | None
    parent: str | None
    changed: bool
    skipped: list[tuple[str, str]] = field(default_factory=list)
    refused: str | None = None
    diff_summary: dict[str, list[str]] = field(default_factory=dict)


class StandInVolumeStore:
    """Versions kept in a local folder: ``<root>/<volume_id>/<version>/`` holds the files."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def latest(self, volume_id: str) -> str | None:
        """The Volume's newest version.

        Returns:
            The version, or ``None`` before the first save.
        """
        head = self.root / volume_id / "HEAD"
        if not head.is_file():
            return None
        return head.read_text(encoding="utf-8").strip() or None

    def folder(self, volume_id: str, version: str) -> Path:
        """Where a version's files are kept.

        Returns:
            The folder.
        """
        return self.root / volume_id / version


def _manifest(root: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    if not root.is_dir():
        return found
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        found[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


class StandInSnapshotter:
    """Versions ``root`` in a :class:`StandInVolumeStore` with the snapshotter's two calls."""

    def __init__(
        self,
        store: StandInVolumeStore,
        *,
        volume_id: str,
        root: Path,
        secret_values: Iterable[str] = (),
    ) -> None:
        self.store = store
        self.volume_id = volume_id
        self.root = Path(root)
        self._secrets = [item.encode() for item in secret_values if len(item) >= 8]
        self.current: str | None = None

    def start(self, version: str | None) -> VolumeVersion | None:
        """Fill the folder with ``version``, or the latest; empty before the first save.

        Returns:
            The version started from, or ``None``.
        """
        wanted = version or self.store.latest(self.volume_id)
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, exist_ok=True)
        self.current = wanted
        if wanted is None:
            return None
        shutil.copytree(self.store.folder(self.volume_id, wanted), self.root, dirs_exist_ok=True)
        return VolumeVersion(provider="plural", volume_id=self.volume_id, version=wanted)

    def end(self, *, execution_id: str | None, source: VersionSource) -> StandInSave:
        """Save the folder as a version, leaving out any file that holds a credential value.

        Returns:
            The save; its ``version`` is ``None`` when nothing changed.
        """
        del execution_id, source
        parent = self.current
        before = _manifest(self.store.folder(self.volume_id, parent)) if parent is not None else {}
        skipped: list[tuple[str, str]] = []
        kept: dict[str, str] = {}
        for path, digest in _manifest(self.root).items():
            data = (self.root / path).read_bytes()
            if any(secret in data for secret in self._secrets):
                skipped.append((path, "secret: credential"))
                continue
            kept[path] = digest
        version = hashlib.sha256(
            json.dumps({"files": kept}, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        diff = {
            "added": sorted(set(kept) - set(before)),
            "removed": sorted(set(before) - set(kept)),
            "changed": sorted(
                path for path in kept if path in before and before[path] != kept[path]
            ),
        }
        if version == parent or (parent is None and not kept):
            current = (
                VolumeVersion(provider="plural", volume_id=self.volume_id, version=parent)
                if parent
                else None
            )
            return StandInSave(current, parent, False, skipped, None, diff)
        target = self.store.folder(self.volume_id, version)
        if not target.exists():
            target.mkdir(parents=True)
            for path in kept:
                destination = target / path
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(self.root / path, destination)
        (self.store.root / self.volume_id / "HEAD").write_text(version, encoding="utf-8")
        self.current = version
        return StandInSave(
            VolumeVersion(provider="plural", volume_id=self.volume_id, version=version),
            parent,
            True,
            skipped,
            None,
            diff,
        )


def local_snapshotter(
    root: Path, *, volume_id: str, folder: Path, secret_values: Iterable[str] = ()
) -> Snapshotter:
    """A snapshotter over a local store at ``root`` for the folder ``folder``.

    Returns:
        L5's ``VolumeSnapshotter`` with a ``LocalVolumeStore`` when Volumes are
        installed, else the stand-in.
    """
    module: Any
    try:
        module = importlib.import_module("plural.volumes")
        snapshotter = module.VolumeSnapshotter
        store_type = module.LocalVolumeStore
    except (ImportError, AttributeError):
        return StandInSnapshotter(
            StandInVolumeStore(root),
            volume_id=volume_id,
            root=folder,
            secret_values=secret_values,
        )
    store = store_type(root)
    with_name = getattr(store, "create_volume", None)
    if callable(with_name) and not (Path(root) / volume_id).exists():
        volume_id = str(with_name(volume_id, volume_id=volume_id))
    snapshot: Snapshotter = snapshotter(
        store, volume_id=volume_id, root=folder, secret_values=tuple(secret_values)
    )
    return snapshot


def version_payload(
    save: Any, *, agent_id: str, source: VersionSource, at: datetime | None = None
) -> tuple[dict[str, Any], str] | None:
    """The L2 ``version`` event for a save that made a new version, and its ingest key.

    Returns:
        ``(payload, ingest_key)``, or ``None`` when nothing changed.
    """
    version = getattr(save, "version", None)
    if not getattr(save, "changed", False) or version is None:
        return None
    diff = dict(getattr(save, "diff_summary", None) or {})
    paths = [*diff.get("added", ()), *diff.get("removed", ()), *diff.get("changed", ())]
    payload = {
        "agent_id": agent_id,
        "volume_id": version.volume_id,
        "version": version.version,
        "parent": getattr(save, "parent", None),
        "source": source,
        "harness_changed": any(str(path).startswith("harness/") for path in paths),
        "diff_summary": {
            "added": list(diff.get("added", ())),
            "removed": list(diff.get("removed", ())),
            "changed": list(diff.get("changed", ())),
        },
        "at": (at or datetime.now(timezone.utc)).isoformat(),
    }
    return payload, f"{version.volume_id}:version:{version.version}"


__all__ = [
    "Snapshotter",
    "StandInSave",
    "StandInSnapshotter",
    "StandInVolumeStore",
    "local_snapshotter",
    "version_payload",
]
