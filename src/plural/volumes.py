"""An Agent's Volume: a persistent ``/memory`` folder, versioned.

A Volume is stored as content-addressed blobs plus one manifest per version,
not as a git repository. Each version is immutable and names its parent, so
the versions form a history with diffs. A version's id is the SHA-256 of its
manifest (:func:`manifest_version`), so the same files always make the same
version.

The trusted side of a run, never the Agent's OS user, holds a
:class:`VolumeSnapshotter`: :meth:`~VolumeSnapshotter.start` downloads a
version into the folder before the Harness starts, and
:meth:`~VolumeSnapshotter.end` saves the folder as the next version after it
stops. Where the versions live is a :class:`VolumeStore`:
:class:`HostedVolumeStore` for the hosted project, :class:`LocalVolumeStore`
for a local folder.

A Trial that used no Volume has ``None`` in each Volume slot, and a ``None``
slot changes no hash, so records written before and after Volumes are
identical.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import stat
import tarfile
import tempfile
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast, runtime_checkable
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from plural.hosted.client import Client

MEMORY_MOUNT = "/memory"
"""Where a Volume is mounted for the Agent. Reserved: nothing else may use it."""

VOLUME_PROVIDER = "plural"
"""The memory provider that names a Plural Volume's versions."""

DEFAULT_SIZE_CAP_BYTES = 1 << 30
"""The most a Volume's files may total, by default: 1 GiB."""

MAX_FILE_BYTES = 16 * 1024 * 1024
"""The largest one file may be. A larger file is left out of the version."""

VolumeSource = Literal["segment_end", "harness_changed"]
"""Why a version was saved: a segment ended, or the Agent's Harness changed."""

_MANIFEST_SCHEMA = "plural-volume-v1"
_HEX = frozenset("0123456789abcdef")


class VolumeVersion(BaseModel):
    """One immutable version of one Volume, as a memory provider names it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str = Field(min_length=1, description="The memory provider, such as plural.")
    volume_id: str = Field(min_length=1, description="The Volume, as the provider names it.")
    version: str = Field(min_length=1, description="The version, as the provider names it.")


@dataclass(frozen=True)
class ManifestEntry:
    """One file of a Volume version."""

    sha256: str
    """The SHA-256 of the file's bytes, as 64 lowercase hex digits."""
    size: int
    mode: int
    """``0o755`` for an executable file, else ``0o644``."""

    def to_json(self) -> dict[str, Any]:
        """The entry as JSON.

        Returns:
            ``sha256``, ``size`` and ``mode``.
        """
        return {"sha256": self.sha256, "size": self.size, "mode": self.mode}

    @classmethod
    def from_json(cls, value: Mapping[str, Any]) -> ManifestEntry:
        """An entry from JSON, checked.

        Returns:
            The entry.
        """
        entry = cls(sha256=str(value["sha256"]), size=int(value["size"]), mode=int(value["mode"]))
        _check_entry(entry)
        return entry


@dataclass(frozen=True)
class VolumeSave:
    """What :meth:`VolumeSnapshotter.end` saved."""

    version: VolumeVersion | None
    """The current version after the call; ``None`` only while the Volume has none."""
    parent: str | None
    """The version the folder started from."""
    changed: bool
    """Whether a new version was saved; ``False`` when nothing changed or the save was refused."""
    skipped: list[tuple[str, str]] = field(default_factory=list)
    """Each file left out, with why, such as a file the secret scan flagged."""
    refused: str | None = None
    """Why the whole save was refused, such as the size cap; the previous version stays current."""
    diff_summary: dict[str, list[str]] = field(
        default_factory=lambda: {"added": [], "removed": [], "changed": []}
    )
    """The paths added, removed, and changed since ``parent``."""


@runtime_checkable
class VolumeStore(Protocol):
    """Where a Volume's blobs and versions live."""

    def has_blobs(self, volume_id: str, hashes: list[str]) -> set[str]:
        """Which of ``hashes`` the store already holds for this Volume."""
        ...

    def put_blob(self, volume_id: str, sha256: str, data: bytes) -> None:
        """Store one file's bytes; refused when they don't hash to ``sha256``."""
        ...

    def get_blob(self, volume_id: str, sha256: str) -> bytes:
        """One file's bytes, verified against ``sha256``."""
        ...

    def post_version(
        self,
        volume_id: str,
        *,
        parent: str | None,
        manifest: dict[str, ManifestEntry],
        execution_id: str | None,
    ) -> str:
        """Save a version whose blobs are all stored.

        Returns:
            The version: the content hash of the manifest.
        """
        ...

    def get_manifest(self, volume_id: str, version: str) -> dict[str, ManifestEntry]:
        """Every file of one version, by path."""
        ...

    def latest(self, volume_id: str) -> str | None:
        """The current version, or ``None`` before the first."""
        ...


def manifest_version(manifest: Mapping[str, ManifestEntry]) -> str:
    """A version's id: the SHA-256 of its canonical manifest.

    The hosted service computes the same digest and refuses a version whose
    id doesn't match.

    Returns:
        64 lowercase hex digits.
    """
    body = {
        "schema": _MANIFEST_SCHEMA,
        "files": {path: manifest[path].to_json() for path in sorted(manifest)},
    }
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def diff_manifests(
    old: Mapping[str, ManifestEntry], new: Mapping[str, ManifestEntry]
) -> dict[str, list[str]]:
    """The paths added, removed, and changed from ``old`` to ``new``.

    A file whose bytes are the same but whose mode changed counts as changed.

    Returns:
        ``{"added": [...], "removed": [...], "changed": [...]}``, each sorted.
    """
    return {
        "added": sorted(set(new) - set(old)),
        "removed": sorted(set(old) - set(new)),
        "changed": sorted(path for path in set(old) & set(new) if old[path] != new[path]),
    }


def check_path(path: str) -> str:
    """A manifest path, checked: relative, POSIX, and inside the Volume.

    Returns:
        The path unchanged.

    Raises:
        ValueError: When the path is absolute, empty, or leaves the Volume.
    """
    if not path or len(path) > 1024:
        raise ValueError(f"Volume path {path[:64]!r} must be 1 to 1024 characters")
    if path.startswith("/") or "\\" in path or any(ord(char) < 32 for char in path):
        raise ValueError(f"Volume path {path!r} must be relative, with no control characters")
    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"Volume path {path!r} must not have empty, '.' or '..' parts")
    return path


def _check_entry(entry: ManifestEntry) -> None:
    if len(entry.sha256) != 64 or not set(entry.sha256) <= _HEX:
        raise ValueError("a manifest entry's sha256 must be 64 lowercase hex digits")
    if entry.size < 0 or entry.mode not in (0o644, 0o755):
        raise ValueError("a manifest entry needs a size of at least 0 and mode 0o644 or 0o755")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _manifest_json(manifest: Mapping[str, ManifestEntry]) -> dict[str, dict[str, Any]]:
    return {path: manifest[path].to_json() for path in sorted(manifest)}


def _manifest_from(value: Mapping[str, Any]) -> dict[str, ManifestEntry]:
    return {check_path(str(path)): ManifestEntry.from_json(entry) for path, entry in value.items()}


class LocalVolumeStore:
    """A :class:`VolumeStore` in a local folder, for offline runs and tests.

    Blobs are shared by every Volume in the folder, so the same file is kept
    once; give each organization its own folder.

    Args:
        root: The folder. Created when missing.
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        (self.root / "blobs").mkdir(parents=True, exist_ok=True)
        (self.root / "volumes").mkdir(parents=True, exist_ok=True)

    def create_volume(self, name: str, *, volume_id: str | None = None) -> str:
        """Create a Volume.

        Returns:
            Its id.
        """
        identifier = volume_id or str(uuid.uuid4())
        folder = self._volume(identifier, create=True)
        info = {"id": identifier, "name": name, "created_at": _now()}
        (folder / "volume.json").write_text(json.dumps(info, sort_keys=True) + "\n")
        return identifier

    def has_blobs(self, volume_id: str, hashes: list[str]) -> set[str]:
        """Which of ``hashes`` the store holds.

        Returns:
            The hashes held.
        """
        self._volume(volume_id)
        return {item for item in hashes if self._blob(item).is_file()}

    def put_blob(self, volume_id: str, sha256: str, data: bytes) -> None:
        """Store one file's bytes; refused when they don't hash to ``sha256``."""
        self._volume(volume_id)
        actual = _sha256(data)
        if actual != sha256:
            raise ValueError(f"File bytes hash to {actual}, not {sha256}")
        target = self._blob(sha256)
        if target.is_file():
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        _write_atomic(target, data)

    def get_blob(self, volume_id: str, sha256: str) -> bytes:
        """One file's bytes, verified against ``sha256``.

        Returns:
            The bytes.
        """
        self._volume(volume_id)
        data = self._blob(sha256).read_bytes()
        if _sha256(data) != sha256:
            raise ValueError(f"Stored file {sha256} failed verification")
        return data

    def post_version(
        self,
        volume_id: str,
        *,
        parent: str | None,
        manifest: dict[str, ManifestEntry],
        execution_id: str | None,
    ) -> str:
        """Save a version whose blobs are all stored.

        Returns:
            The version: the content hash of the manifest.
        """
        folder = self._volume(volume_id)
        for path, entry in manifest.items():
            check_path(path)
            _check_entry(entry)
        if parent is not None and not (folder / "versions" / f"{parent}.json").is_file():
            raise ValueError(f"Parent version {parent} is not a version of Volume {volume_id}")
        missing = sorted(
            {entry.sha256 for entry in manifest.values()}
            - self.has_blobs(volume_id, [entry.sha256 for entry in manifest.values()])
        )
        if missing:
            raise ValueError(f"File {missing[0]} has not been uploaded")
        version = manifest_version(manifest)
        record = folder / "versions" / f"{version}.json"
        if not record.is_file():
            body = {
                "version": version,
                "parent": parent,
                "manifest": _manifest_json(manifest),
                "written_by_execution_id": execution_id,
                "created_at": _now(),
            }
            record.parent.mkdir(parents=True, exist_ok=True)
            _write_atomic(record, (json.dumps(body, sort_keys=True) + "\n").encode())
        with (folder / "history.jsonl").open("a", encoding="utf-8") as history:
            history.write(json.dumps({"version": version}) + "\n")
        return version

    def get_manifest(self, volume_id: str, version: str) -> dict[str, ManifestEntry]:
        """Every file of one version, by path.

        Returns:
            Each path with its entry.
        """
        return _manifest_from(self.version(volume_id, version)["manifest"])

    def latest(self, volume_id: str) -> str | None:
        """The current version.

        Returns:
            The version, or ``None`` before the first.
        """
        history = self._volume(volume_id) / "history.jsonl"
        if not history.is_file():
            return None
        lines = [line for line in history.read_text(encoding="utf-8").splitlines() if line]
        return str(json.loads(lines[-1])["version"]) if lines else None

    def version(self, volume_id: str, version: str) -> dict[str, Any]:
        """One version's record.

        Returns:
            Its ``version``, ``parent``, ``manifest``, ``written_by_execution_id``
            and ``created_at``.
        """
        if len(version) != 64 or not set(version) <= _HEX:
            raise ValueError(f"{version!r} is not a Volume version")
        record = self._volume(volume_id) / "versions" / f"{version}.json"
        if not record.is_file():
            raise KeyError(f"Version {version} is not a version of Volume {volume_id}")
        return cast("dict[str, Any]", json.loads(record.read_text(encoding="utf-8")))

    def versions(self, volume_id: str) -> list[dict[str, Any]]:
        """Every version saved.

        Returns:
            Each version's record without its manifest, newest first.
        """
        history = self._volume(volume_id) / "history.jsonl"
        if not history.is_file():
            return []
        seen: dict[str, None] = {}
        for line in history.read_text(encoding="utf-8").splitlines():
            if line:
                version = str(json.loads(line)["version"])
                seen.pop(version, None)
                seen[version] = None
        result = []
        for version in reversed(seen):
            record = self.version(volume_id, version)
            record.pop("manifest")
            result.append(record)
        return result

    def _volume(self, volume_id: str, *, create: bool = False) -> Path:
        if not volume_id or "/" in volume_id or volume_id in {".", ".."}:
            raise ValueError(f"{volume_id!r} is not a Volume id")
        folder = self.root / "volumes" / volume_id
        if create:
            folder.mkdir(parents=True, exist_ok=True)
        elif not folder.is_dir():
            raise KeyError(f"Volume {volume_id} does not exist")
        return folder

    def _blob(self, sha256: str) -> Path:
        if len(sha256) != 64 or not set(sha256) <= _HEX:
            raise ValueError(f"{sha256!r} is not a SHA-256 digest")
        return self.root / "blobs" / sha256[:2] / sha256


class HostedVolumeStore:
    """A :class:`VolumeStore` in the hosted project.

    Blobs go through the project's file store (``PUT /blobs/{digest}``),
    which refuses bytes that don't hash to their digest and keeps each file
    once per organization.

    Args:
        client: A client for the Volume's project.
    """

    _CHECK_BATCH = 1000

    def __init__(self, client: Client) -> None:
        self._client = client

    def create_volume(
        self,
        name: str,
        *,
        agent_id: str | None = None,
        live_run_id: str | None = None,
    ) -> str:
        """Create a Volume, or find the project's Volume of that name.

        Returns:
            Its id.
        """
        body: dict[str, Any] = {"name": name, "agent_id": agent_id, "live_run_id": live_run_id}
        return str(self._client.request("POST", "/volumes", json=body)["id"])

    def has_blobs(self, volume_id: str, hashes: list[str]) -> set[str]:
        """Which of ``hashes`` the store holds.

        Returns:
            The hashes held.
        """
        present: set[str] = set()
        unique = sorted(set(hashes))
        for start in range(0, len(unique), self._CHECK_BATCH):
            batch = unique[start : start + self._CHECK_BATCH]
            answer = self._client.request(
                "POST", f"{self._path(volume_id)}/blobs/check", json={"sha256": batch}
            )
            present.update(str(item) for item in answer.get("present") or ())
        return present

    def put_blob(self, volume_id: str, sha256: str, data: bytes) -> None:
        """Store one file's bytes; refused when they don't hash to ``sha256``."""
        actual = _sha256(data)
        if actual != sha256:
            raise ValueError(f"File bytes hash to {actual}, not {sha256}")
        self._client.request(
            "PUT",
            f"/blobs/{quote('sha256:' + sha256)}",
            content=data,
            content_type="application/octet-stream",
        )

    def get_blob(self, volume_id: str, sha256: str) -> bytes:
        """One file's bytes, verified against ``sha256``.

        Returns:
            The bytes.
        """
        data = self._client.request_bytes("GET", f"/blobs/{quote('sha256:' + sha256)}")
        if _sha256(data) != sha256:
            raise ValueError(f"File {sha256} failed verification after download")
        return data

    def post_version(
        self,
        volume_id: str,
        *,
        parent: str | None,
        manifest: dict[str, ManifestEntry],
        execution_id: str | None,
    ) -> str:
        """Save a version whose blobs are all stored.

        Returns:
            The version: the content hash of the manifest.
        """
        body = {
            "parent": parent,
            "manifest": _manifest_json(manifest),
            "version": manifest_version(manifest),
            "written_by_execution_id": execution_id,
        }
        answer = self._client.request("POST", f"{self._path(volume_id)}/versions", json=body)
        return str(answer["version"])

    def get_manifest(self, volume_id: str, version: str) -> dict[str, ManifestEntry]:
        """Every file of one version, by path.

        Returns:
            Each path with its entry.
        """
        answer = self._client.request("GET", f"{self._path(volume_id)}/versions/{quote(version)}")
        files = answer.get("files") or []
        return _manifest_from({str(item["path"]): item for item in files})

    def latest(self, volume_id: str) -> str | None:
        """The current version.

        Returns:
            The version, or ``None`` before the first.
        """
        answer = self._client.request("GET", self._path(volume_id))
        latest = answer.get("latest_version")
        return str(latest) if latest else None

    @staticmethod
    def _path(volume_id: str) -> str:
        return f"/volumes/{quote(volume_id, safe='')}"


@dataclass(frozen=True)
class _Found:
    entry: ManifestEntry
    new: bool
    """Whether the file is new or changed since the parent version."""


class VolumeSnapshotter:
    """Mounts one Volume's version into a folder, and saves the folder as the next.

    It runs on the trusted side, never as the Agent's OS user. It implements
    :class:`plural.snapshots.Snapshotter`, but takes a version only at
    :meth:`end`, not after every step.

    Args:
        store: Where the Volume's versions live.
        volume_id: The Volume.
        root: The folder mounted for the Agent; ``/memory`` by default.
        owner_uid: The Agent's OS user, who owns the files once mounted.
        cache_dir: Where downloaded blobs are kept by hash between segments.
        size_cap_bytes: The most the Volume's files may total; a save over it is refused.
        secret_values: Secret values this run holds, such as the Agent's
            credentials. A file containing one is left out of the version.
    """

    def __init__(
        self,
        store: VolumeStore,
        *,
        volume_id: str,
        root: Path = Path(MEMORY_MOUNT),
        owner_uid: int | None = None,
        cache_dir: Path | None = None,
        size_cap_bytes: int = DEFAULT_SIZE_CAP_BYTES,
        secret_values: Iterable[str] = (),
    ) -> None:
        if size_cap_bytes <= 0:
            raise ValueError("size_cap_bytes must be positive")
        self.store = store
        self.volume_id = volume_id
        self.root = Path(root)
        self.owner_uid = owner_uid
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.size_cap_bytes = size_cap_bytes
        self.secret_values = tuple(secret_values)
        self._started = False
        self._current: str | None = None
        self._manifest: dict[str, ManifestEntry] = {}

    @property
    def current(self) -> VolumeVersion | None:
        """The version the folder holds now: the one mounted, or the last one saved."""
        return self._version(self._current)

    def start(self, version: str | None) -> VolumeVersion | None:
        """Download ``version`` (or the store's latest; empty if none) into the folder.

        Whatever the folder held is removed first. Files belong to
        ``owner_uid`` when it is given.

        Returns:
            The version mounted, or ``None`` for an empty Volume.
        """
        pinned = version if version is not None else self.store.latest(self.volume_id)
        self._clear_root()
        manifest = self.store.get_manifest(self.volume_id, pinned) if pinned is not None else {}
        root_fd = os.open(self.root, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW)
        try:
            for path in sorted(manifest):
                entry = manifest[check_path(path)]
                _write_new(root_fd, path, self._blob(entry.sha256), entry.mode)
        finally:
            os.close(root_fd)
        self._chown()
        self._current = pinned
        self._manifest = dict(manifest)
        self._started = True
        return self._version(pinned)

    def end(self, *, execution_id: str | None, source: VolumeSource) -> VolumeSave:
        """Save the folder as the next version.

        Hashes every file, runs the secret scan on new and changed ones (a file
        that holds a secret is left out, and listed in ``skipped``), refuses a
        folder over the size cap, uploads new blobs, and posts the manifest.
        Symbolic links and anything else that isn't a regular file are left
        out and never followed.

        Args:
            execution_id: The hosted Trial execution that wrote the version, if any.
            source: Why the version is saved.

        Returns:
            What was saved.
        """
        del source
        if not self._started:
            self._current = self.store.latest(self.volume_id)
            self._manifest = (
                self.store.get_manifest(self.volume_id, self._current) if self._current else {}
            )
            self._started = True
        parent, before = self._current, self._manifest
        if not self.root.is_dir() or self.root.is_symlink():
            return VolumeSave(
                version=self._version(parent),
                parent=parent,
                changed=False,
                refused=f"{self.root} is not a folder. Nothing was saved.",
            )
        skipped: list[tuple[str, str]] = []
        candidates, total = self._listing(skipped)
        if total > self.size_cap_bytes:
            return VolumeSave(
                version=self._version(parent),
                parent=parent,
                changed=False,
                skipped=skipped,
                refused=(
                    f"The Volume's files total {total} bytes, over its cap of "
                    f"{self.size_cap_bytes} bytes. Nothing was saved; version "
                    f"{parent or '(none)'} stays current."
                ),
            )
        found = self._hashed(candidates, before, skipped)
        manifest = {path: item.entry for path, item in found.items()}
        version = manifest_version(manifest)
        if version == parent or (parent is None and not manifest):
            return VolumeSave(
                version=self._version(parent), parent=parent, changed=False, skipped=skipped
            )
        manifest = self._upload(found, skipped)
        posted = self.store.post_version(
            self.volume_id, parent=parent, manifest=manifest, execution_id=execution_id
        )
        if posted != manifest_version(manifest):
            raise ValueError(f"The store saved version {posted}, not the folder's version")
        self._current, self._manifest = posted, manifest
        return VolumeSave(
            version=self._version(posted),
            parent=parent,
            changed=posted != parent,
            skipped=skipped,
            diff_summary=diff_manifests(before, manifest),
        )

    # Snapshotter

    @property
    def available(self) -> bool:
        """Whether a version is mounted."""
        return self._started

    def snapshot(self, step: int) -> str | None:
        """A Volume takes no version per step; it saves one at :meth:`end`.

        Returns:
            Always ``None``.
        """
        del step
        return None

    def snapshot_final(self) -> str | None:
        """Save the folder as the episode left it.

        Returns:
            The current version, or ``None`` when the Volume has none.
        """
        saved = self.end(execution_id=None, source="segment_end")
        return saved.version.version if saved.version is not None else None

    def export(self, destination: Path) -> Path | None:
        """Write the current version as a tar archive at ``destination``.

        Returns:
            The archive, or ``None`` when the Volume has no version.
        """
        if self._current is None:
            return None
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(destination, "w") as archive:
            for path in sorted(self._manifest):
                entry = self._manifest[path]
                info = tarfile.TarInfo(path)
                info.size = entry.size
                info.mode = entry.mode
                archive.addfile(info, io.BytesIO(self._blob(entry.sha256)))
        return destination

    def report(self) -> dict[str, Any]:
        """What the Job keeps about the Volume.

        Returns:
            ``available``, an empty ``snapshots``, and the Volume and version.
        """
        return {
            "available": self._started,
            "snapshots": {},
            "provider": VOLUME_PROVIDER,
            "volume_id": self.volume_id,
            "version": self._current,
        }

    # Internals

    def _version(self, version: str | None) -> VolumeVersion | None:
        if version is None:
            return None
        return VolumeVersion(provider=VOLUME_PROVIDER, volume_id=self.volume_id, version=version)

    def _clear_root(self) -> None:
        if self.root.resolve() == Path(self.root.anchor):
            raise ValueError("A Volume can't be mounted at the file system root")
        if self.root.is_symlink():
            raise ValueError(f"{self.root} is a symbolic link; a Volume needs a real folder")
        self.root.mkdir(parents=True, exist_ok=True)
        for child in self.root.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()

    def _chown(self) -> None:
        if self.owner_uid is None:
            return
        os.lchown(self.root, self.owner_uid, -1)
        for folder, folders, files in os.walk(self.root):
            for name in (*folders, *files):
                os.lchown(os.path.join(folder, name), self.owner_uid, -1)

    def _blob(self, sha256: str) -> bytes:
        cached = self.cache_dir / sha256 if self.cache_dir is not None else None
        if cached is not None and cached.is_file():
            data = cached.read_bytes()
            if _sha256(data) == sha256:
                return data
        data = self.store.get_blob(self.volume_id, sha256)
        if _sha256(data) != sha256:
            raise ValueError(f"File {sha256} failed verification")
        self._cache(sha256, data)
        return data

    def _cache(self, sha256: str, data: bytes) -> None:
        if self.cache_dir is None:
            return
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        _write_atomic(self.cache_dir / sha256, data)

    def _listing(self, skipped: list[tuple[str, str]]) -> tuple[list[str], int]:
        """Every regular file under the root, never following a link.

        Returns:
            Their paths, and their total size.
        """
        candidates: list[str] = []
        total = 0
        for folder, folders, files in os.walk(self.root):
            relative = os.path.relpath(folder, self.root)
            prefix = "" if relative == "." else relative.replace(os.sep, "/") + "/"
            for name in sorted(folders):
                if os.path.islink(os.path.join(folder, name)):
                    skipped.append((prefix + name, "a symbolic link, which is never followed"))
            folders[:] = [
                name
                for name in sorted(folders)
                if not os.path.islink(os.path.join(folder, name)) and name not in REBUILT_FOLDERS
            ]
            for name in sorted(files):
                path = prefix + name
                if name.endswith(REBUILT_SUFFIXES):
                    continue
                try:
                    check_path(path)
                except ValueError:
                    skipped.append((path, "a name a Volume can't hold"))
                    continue
                info = os.lstat(os.path.join(folder, name))
                if stat.S_ISLNK(info.st_mode):
                    skipped.append((path, "a symbolic link, which is never followed"))
                elif not stat.S_ISREG(info.st_mode):
                    skipped.append((path, "not a regular file"))
                elif info.st_size > MAX_FILE_BYTES:
                    skipped.append((path, f"larger than the {MAX_FILE_BYTES} byte file limit"))
                else:
                    candidates.append(path)
                    total += info.st_size
        return candidates, total

    def _hashed(
        self,
        candidates: list[str],
        before: Mapping[str, ManifestEntry],
        skipped: list[tuple[str, str]],
    ) -> dict[str, _Found]:
        found: dict[str, _Found] = {}
        for path in candidates:
            try:
                data, mode = _read(self.root, path)
            except OSError:
                skipped.append((path, "changed or removed while saving"))
                continue
            entry = ManifestEntry(sha256=_sha256(data), size=len(data), mode=mode)
            new = before.get(path) != entry
            if new:
                kinds = _find_secrets(data, self.secret_values)
                if kinds:
                    skipped.append((path, f"left out: it appears to contain {kinds[0]}"))
                    continue
            found[path] = _Found(entry=entry, new=new)
        return found

    def _upload(
        self, found: dict[str, _Found], skipped: list[tuple[str, str]]
    ) -> dict[str, ManifestEntry]:
        """Upload every blob the store lacks; a file that changed meanwhile is left out.

        Returns:
            The manifest to post.
        """
        hashes = sorted({item.entry.sha256 for item in found.values() if item.new})
        present = self.store.has_blobs(self.volume_id, hashes) if hashes else set()
        manifest = {path: item.entry for path, item in found.items()}
        sent: set[str] = set()
        for path, item in sorted(found.items()):
            digest = item.entry.sha256
            if not item.new or digest in present or digest in sent:
                continue
            try:
                data, _ = _read(self.root, path)
            except OSError:
                data = b""
            if _sha256(data) != digest:
                skipped.append((path, "changed or removed while saving"))
                del manifest[path]
                continue
            self.store.put_blob(self.volume_id, digest, data)
            self._cache(digest, data)
            sent.add(digest)
        return manifest


def _find_secrets(data: bytes, known: Iterable[str]) -> list[str]:
    from plural.secret_scan import find_secrets

    return find_secrets(data, known)


_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)


@contextmanager
def _parent_fd(root: Path | int, parts: list[str], *, create: bool) -> Iterator[int]:
    """A descriptor for the folder holding ``parts[-1]``, reached without following a link.

    Yields:
        The descriptor, closed afterwards.
    """
    fd = (
        os.dup(root)
        if isinstance(root, int)
        else os.open(root, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW)
    )
    try:
        for part in parts[:-1]:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, 0o755, dir_fd=fd)
            child = os.open(part, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _read(root: Path, path: str) -> tuple[bytes, int]:
    """One regular file's bytes and mode, refusing a link anywhere on its path.

    Returns:
        The bytes, and ``0o755`` or ``0o644``.
    """
    parts = PurePosixPath(path).parts
    with _parent_fd(root, list(parts), create=False) as folder:
        fd = os.open(parts[-1], os.O_RDONLY | _O_NOFOLLOW, dir_fd=folder)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
                raise OSError(f"{path} is not a regular file within the size limit")
            chunks = []
            while chunk := os.read(fd, 1 << 20):
                chunks.append(chunk)
            data = b"".join(chunks)
        finally:
            os.close(fd)
    if len(data) > MAX_FILE_BYTES:
        raise OSError(f"{path} grew past the size limit")
    return data, 0o755 if info.st_mode & 0o111 else 0o644


def _write_new(root_fd: int, path: str, data: bytes, mode: int) -> None:
    parts = PurePosixPath(path).parts
    with _parent_fd(root_fd, list(parts), create=True) as folder:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW
        fd = os.open(parts[-1], flags, mode, dir_fd=folder)
        try:
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.fchmod(fd, mode)
        finally:
            os.close(fd)


def _write_atomic(target: Path, data: bytes) -> None:
    descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


EventEmitter = Callable[[str, dict[str, Any], str], None]
"""Emits one live event: ``(kind, payload, ingest_key)``."""


HARNESS_FOLDER = "harness"
"""Where an Agent with ``harness: self`` keeps its own loop, in its Volume."""
SEED_REFERENCE = "harness/seed_reference.py"
"""Plural's copy of the seed loop, rewritten each segment; never a change of the Agent's own."""


REBUILT_FOLDERS = frozenset({"__pycache__"})
"""Folders a Volume never saves: Python rebuilds them, and they would only add noise."""
REBUILT_SUFFIXES = (".pyc", ".pyo")


def harness_path(path: str) -> bool:
    """Whether a Volume path is part of the Agent's own loop.

    Returns:
        True under ``harness/``, except Plural's ``seed_reference.py``.
    """
    return (
        path.startswith(HARNESS_FOLDER + "/")
        and path != SEED_REFERENCE
        and "/__pycache__/" not in path
        and not path.endswith(REBUILT_SUFFIXES)
    )


def harness_fingerprint(root: Path) -> str:
    """A cheap fingerprint of ``root/harness/``: each file's path, size, and change time.

    Links and Plural's ``seed_reference.py`` are left out, so only the Agent's own
    changes alter it.

    Returns:
        A hex digest; the same for a missing folder and an empty one.
    """
    folder = root / HARNESS_FOLDER
    seen: list[tuple[str, int, int]] = []
    for current, folders, files in os.walk(folder):
        folders[:] = sorted(name for name in folders if name != "__pycache__")
        for name in files:
            path = Path(current) / name
            relative = path.relative_to(root).as_posix()
            with suppress(OSError):
                status = path.lstat()
                if stat.S_ISREG(status.st_mode) and harness_path(relative):
                    seen.append((relative, status.st_size, status.st_mtime_ns))
    return hashlib.sha256(json.dumps(sorted(seen)).encode()).hexdigest()


def version_event(
    save: VolumeSave, *, agent_id: str, source: VolumeSource, at: str | None = None
) -> tuple[dict[str, Any], str] | None:
    """The live stream's ``version`` event for a save, and its ingest key.

    Args:
        save: What :meth:`VolumeSnapshotter.end` returned.
        agent_id: The roster entry's Agent.
        source: Why the version was saved, as given to ``end``.
        at: When, as ISO wall time; now by default.

    Returns:
        ``(payload, ingest_key)``, or ``None`` when the save made no new version.
    """
    if save.version is None or not save.changed:
        return None
    diff = {key: list(save.diff_summary.get(key, [])) for key in ("added", "removed", "changed")}
    touched = (path for paths in diff.values() for path in paths)
    payload = {
        "agent_id": agent_id,
        "volume_id": save.version.volume_id,
        "version": save.version.version,
        "parent": save.parent,
        "source": source,
        "harness_changed": any(harness_path(path) for path in touched),
        "diff_summary": diff,
        "at": at or _now(),
    }
    return payload, f"{save.version.volume_id}:version:{save.version.version}"


def emit_version(
    save: VolumeSave,
    emit: EventEmitter,
    *,
    agent_id: str,
    source: VolumeSource,
    at: str | None = None,
) -> bool:
    """Emit the ``version`` event for a save that made a new version.

    Args:
        save: What :meth:`VolumeSnapshotter.end` returned.
        emit: Posts one event, such as a wrapper around the hosted tracker's.
        agent_id: The roster entry's Agent.
        source: Why the version was saved.
        at: When, as ISO wall time; now by default.

    Returns:
        Whether an event was emitted.
    """
    event = version_event(save, agent_id=agent_id, source=source, at=at)
    if event is None:
        return False
    emit("version", *event)
    return True


__all__ = [
    "DEFAULT_SIZE_CAP_BYTES",
    "MAX_FILE_BYTES",
    "MEMORY_MOUNT",
    "VOLUME_PROVIDER",
    "HARNESS_FOLDER",
    "SEED_REFERENCE",
    "EventEmitter",
    "HostedVolumeStore",
    "LocalVolumeStore",
    "ManifestEntry",
    "VolumeSave",
    "VolumeSnapshotter",
    "VolumeSource",
    "VolumeStore",
    "VolumeVersion",
    "check_path",
    "diff_manifests",
    "emit_version",
    "harness_fingerprint",
    "harness_path",
    "manifest_version",
    "version_event",
]
