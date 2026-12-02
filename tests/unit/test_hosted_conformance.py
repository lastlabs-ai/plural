"""A Daytona Runtime on Plural's account passes conformance through Plural's relay."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from plural.sandbox.conformance import (
    CHECKS,
    CheckResult,
    ConformanceReport,
    conformance_status,
    save_report,
)
from plural.sandbox.daytona import DaytonaProvider
from plural.sandbox.hosted_daytona import HostedDaytonaAdapter
from plural.sandbox.models import SandboxRequirements
from plural.sandbox.sweep import JOB_LABEL, OWNER_LABEL, sweep


class _Relay:
    """The hosted compute API, holding the sandboxes this user started."""

    def __init__(self) -> None:
        self.sandboxes: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str, Any]] = []

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        self.calls.append((method, path, kwargs.get("params") or kwargs.get("json")))
        if (method, path) == ("POST", "/compute/sandboxes"):
            requirements = kwargs["json"]["requirements"]
            sandbox_id = f"session-{len(self.sandboxes) + 1}"
            self.sandboxes[sandbox_id] = {
                "id": sandbox_id,
                "status": "running",
                "labels": requirements["labels"],
                "stop_after_seconds": requirements["lifetime_seconds"],
                "delete_after_stop": True,
            }
            return self.sandboxes[sandbox_id]
        if (method, path) == ("GET", "/compute/sandboxes"):
            wanted = dict(item.split("=", 1) for item in kwargs["params"]["label"])
            return [
                record
                for record in self.sandboxes.values()
                if record["status"] == "running"
                and all(record["labels"].get(key) == value for key, value in wanted.items())
            ]
        if method == "POST" and path.endswith("/exec"):
            return {"exit_code": 0, "stdout": "", "stderr": ""}
        if method == "DELETE":
            self.sandboxes[path.rsplit("/", 1)[1]]["status"] = "ended"
            return {}
        raise AssertionError(f"unexpected {method} {path}")


def _provider(relay: _Relay) -> DaytonaProvider:
    return DaytonaProvider(adapter=HostedDaytonaAdapter(relay, runtime="plural-daytona"))  # type: ignore[arg-type]


async def test_the_runtimes_report_is_its_own(tmp_path: Path) -> None:
    provider = _provider(_Relay())
    assert (await provider.doctor()).healthy
    assert await provider.version() == "hosted-plural-daytona"
    environ = {"PLURAL_CONFIG_HOME": str(tmp_path)}
    assert await conformance_status(provider, environ) == ("missing", ())
    save_report(
        ConformanceReport(
            provider="daytona",
            provider_version="hosted-plural-daytona",
            checked_at=datetime.now(timezone.utc),
            checks=tuple(CheckResult(id=item, title=t, passed=True) for item, t in CHECKS.items()),
        ),
        environ,
    )
    assert await conformance_status(provider, environ) == ("passed", ())
    other = DaytonaProvider(adapter=HostedDaytonaAdapter(_Relay(), runtime="other"))  # type: ignore[arg-type]
    assert await conformance_status(other, environ) == ("missing", ())


def test_the_shared_report_is_one_the_backend_accepts(monkeypatch: Any) -> None:
    from plural.cli import runtime_commands

    sent: list[dict[str, Any]] = []
    runtimes = SimpleNamespace(record_conformance=sent.append)
    current = SimpleNamespace(token="t", studio=lambda project: SimpleNamespace(runtimes=runtimes))
    monkeypatch.setattr(runtime_commands, "session", lambda: current)
    report = ConformanceReport(
        provider="daytona",
        provider_version="hosted-plural-daytona",
        checked_at=datetime.now(timezone.utc),
        checks=tuple(CheckResult(id=item, title=t, passed=True) for item, t in CHECKS.items()),
    )
    runtime_commands._share_report(report)
    assert isinstance(sent[0], dict)
    assert ConformanceReport.model_validate(sent[0]) == report


async def test_a_sandbox_reports_the_lifetime_plural_read_back() -> None:
    provider = _provider(_Relay())
    handle = await provider.create(SandboxRequirements(lifetime_seconds=1800))
    lifetime = await provider.lifetime(handle)
    assert lifetime is not None
    assert (lifetime.stop_after_seconds, lifetime.delete_after_stop) == (1800, True)


async def test_an_orphan_is_found_by_its_labels_and_removed() -> None:
    relay = _Relay()
    provider = _provider(relay)
    labels = {OWNER_LABEL: "conformance-1", JOB_LABEL: "conformance-1"}
    orphan = await provider.create(SandboxRequirements(labels=labels))
    await provider.create(SandboxRequirements(labels={OWNER_LABEL: "someone-else"}))

    listed = await provider.list_sandboxes({OWNER_LABEL: "conformance-1"})
    assert [item.sandbox_id for item in listed] == [orphan.sandbox_id]
    assert listed[0].labels == labels and listed[0].provider == "daytona"
    assert ("GET", "/compute/sandboxes", {"label": ["plural.owner=conformance-1"]}) in relay.calls

    found = await sweep(provider, owner="conformance-1", delete=True)
    assert found.deleted == (orphan.sandbox_id,)
    assert await provider.list_sandboxes({OWNER_LABEL: "conformance-1"}) == ()
