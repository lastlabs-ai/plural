"""The runner's folders in a detached or live sandbox are closed to every other user."""

from __future__ import annotations

import stat
import subprocess
from pathlib import Path

import pytest

from plural.project import detach


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_the_lock_closes_home_the_runner_folder_and_its_config(tmp_path: Path) -> None:
    home = tmp_path / "home"
    remote = tmp_path / "workspace" / "detached"
    for folder in (home, remote):
        folder.mkdir(parents=True)
        folder.chmod(0o755)
    (remote / "run.log").write_text("log")
    script = detach.LOCK.format(remote=remote)
    subprocess.run(
        ["sh", "-c", script], check=True, env={"HOME": str(home), "PATH": "/bin:/usr/bin"}
    )
    for folder in (home, remote, remote / "config"):
        assert _mode(folder) == 0o700, folder


def test_every_sandbox_script_locks_before_it_unpacks_anything() -> None:
    for script in (detach._SETUP, detach._LIVE_START):
        lock = detach.LOCK.format(remote=detach.REMOTE)
        assert detach.LOCK in script or lock in script
        assert script.index("chmod 700") < script.index("tar xzf")
    assert "PLURAL_CONFIG_HOME={remote}/config" in detach._LIVE_START


def test_each_roster_agent_has_its_own_user_and_keeps_it_across_restarts() -> None:
    from plural.live.users import roster_users

    users = roster_users(["luna", "coach", "rival"])
    assert users == {"luna": "live-0", "coach": "live-1", "rival": "live-2"}
    assert roster_users(["luna", "coach", "rival"]) == users
    with pytest.raises(ValueError, match="once"):
        roster_users(["luna", "luna"])
