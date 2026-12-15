"""A live run's Volume per Agent: one folder, shared by every Trial the Agent runs.

An Agent in a live run has one file system, whatever Tasks it plays. Its
Trials run at the same time, each in a segment of its own, so they share one
mounted folder and one line of versions: the first segment to start mounts
the Volume, a segment that starts while another runs joins it as it stands,
and each save is taken under a lock, parented on the last. Mounting again
would wipe a folder another segment is still writing; serializing the
segments would leave a Task idle all day.
"""

from __future__ import annotations

import os
import shutil
import threading
from collections.abc import Iterable
from pathlib import Path

from plural.volumes import (
    LocalVolumeStore,
    VolumeSave,
    VolumeSnapshotter,
    VolumeSource,
    VolumeStore,
    VolumeVersion,
)


class SharedVolume(VolumeSnapshotter):
    """One Agent's Volume, mounted once for every segment that uses it at the time.

    :meth:`start` mounts only when no segment holds the folder; otherwise it
    returns the version the folder holds. :meth:`end` with ``segment_end``
    saves and lets go; ``harness_changed`` saves and keeps it. Calls are
    serialized, so two segments never mount or save at once.

    Args:
        store: Where the Volume's versions live.
        volume_id: The Volume.
        root: The folder mounted for the Agent.
        owner_uid: The Agent's OS user, who owns the folder, at mode 0700.
        **options: As for :class:`~plural.volumes.VolumeSnapshotter`.
    """

    def __init__(
        self,
        store: VolumeStore,
        *,
        volume_id: str,
        root: Path,
        owner_uid: int | None = None,
        secret_values: Iterable[str] = (),
        cache_dir: Path | None = None,
    ) -> None:
        super().__init__(
            store,
            volume_id=volume_id,
            root=root,
            owner_uid=owner_uid,
            secret_values=tuple(secret_values),
            cache_dir=cache_dir,
        )
        self._lock = threading.Lock()
        self.users = 0
        """Segments that hold the folder now."""

    def start(self, version: str | None) -> VolumeVersion | None:
        """Mount ``version`` (the latest when ``None``) unless a segment holds the folder.

        Returns:
            The version the folder holds.
        """
        with self._lock:
            if self.users == 0:
                mounted = super().start(version)
                if self.owner_uid is not None:
                    os.chmod(self.root, 0o700)
            else:
                mounted = self.current
            self.users += 1
            return mounted

    def end(self, *, execution_id: str | None, source: VolumeSource) -> VolumeSave:
        """Save the folder as the next version; a segment's end also lets go of it.

        Returns:
            What was saved.
        """
        with self._lock:
            try:
                return super().end(execution_id=execution_id, source=source)
            finally:
                if source == "segment_end" and self.users > 0:
                    self.users -= 1


SEED_FOLDER = "memory"
"""A project's folder that each Agent's Volume starts from in a live run."""


def seed_volume(volume: VolumeSnapshotter, folder: Path) -> VolumeVersion | None:
    """Save ``folder`` as the Volume's first version, when it has none yet.

    Returns:
        The version saved, or ``None`` when the Volume already had one or
        there is no such folder.
    """
    if not Path(folder).is_dir() or volume.store.latest(volume.volume_id) is not None:
        return None
    volume.start(None)
    shutil.copytree(folder, volume.root, dirs_exist_ok=True)
    return volume.end(execution_id=None, source="segment_end").version


def local_volume(
    root: Path,
    *,
    volume_id: str,
    folder: Path,
    owner_uid: int | None = None,
    secret_values: Iterable[str] = (),
) -> SharedVolume:
    """An Agent's Volume kept in a local store at ``root``, mounted at ``folder``.

    Returns:
        The Volume, created in the store the first time.
    """
    store = LocalVolumeStore(root)
    if not (Path(root) / volume_id).exists():
        volume_id = store.create_volume(volume_id, volume_id=volume_id)
    return SharedVolume(
        store,
        volume_id=volume_id,
        root=folder,
        owner_uid=owner_uid,
        secret_values=secret_values,
    )


__all__ = ["SEED_FOLDER", "SharedVolume", "local_volume", "seed_volume"]
