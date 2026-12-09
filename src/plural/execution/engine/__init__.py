"""Schema-v2 Task/Benchmark execution with Environment-directed scheduling.

One module per phase of a TrialExecution (``plan``, ``policy``, ``setup``, ``execute``,
``collect``, ``verify``, ``score``), run in order by :class:`TrialRunner` in ``trial``;
:class:`JobRunner` in ``job`` runs a Job's Trials.
"""

from __future__ import annotations

from typing import Any

from plural._renamed import module_getattr
from plural.execution.engine.collect import _bounded_artifact_evidence as _bounded_artifact_evidence
from plural.execution.engine.errors import ExecutionFailure as ExecutionFailure
from plural.execution.engine.errors import _classify as _classify
from plural.execution.engine.execute import STOP_GRACE_SECONDS as STOP_GRACE_SECONDS
from plural.execution.engine.execute import _credit_pause as _credit_pause
from plural.execution.engine.execute import _harness_timeout as _harness_timeout
from plural.execution.engine.execute import _stop_env as _stop_env
from plural.execution.engine.job import JobProgress as JobProgress
from plural.execution.engine.job import JobRunner as JobRunner
from plural.execution.engine.job import job_progress as job_progress
from plural.execution.engine.plan import ResumePoint as ResumePoint
from plural.execution.engine.plan import sandbox_lifetime as sandbox_lifetime
from plural.execution.engine.policy import EXTERNAL_KEY_MAX_SECONDS as EXTERNAL_KEY_MAX_SECONDS
from plural.execution.engine.policy import GATEWAY_KEY_MAX_SECONDS as GATEWAY_KEY_MAX_SECONDS
from plural.execution.engine.policy import PACKAGE_INDEX_HOSTS as PACKAGE_INDEX_HOSTS
from plural.execution.engine.policy import _harness_environment as _harness_environment
from plural.execution.engine.policy import default_allowlist as default_allowlist
from plural.execution.engine.score import _agent_aggregates as _agent_aggregates
from plural.execution.engine.score import _episode_totals as _episode_totals
from plural.execution.engine.score import _seat_aggregates as _seat_aggregates
from plural.execution.engine.score import _verdicts as _verdicts
from plural.execution.engine.setup import ISOLATION_REQUIRED as ISOLATION_REQUIRED
from plural.execution.engine.trial import TrialRunner as TrialRunner
from plural.execution.engine.verify import _JUDGE_SCRIPT as _JUDGE_SCRIPT
from plural.harness.runner import HarnessRunner as HarnessRunner
from plural.local_models import on_this_machine as on_this_machine
from plural.verifiers import VerifierOutput as VerifierOutput

__all__ = [
    "ExecutionFailure",
    "JobProgress",
    "JobRunner",
    "TrialRunner",
    "VerifierOutput",
    "job_progress",
]

_renamed = module_getattr(
    "plural.execution.engine", {"Trial": "plural.execution.engine.TrialRunner"}
)


def __getattr__(name: str) -> Any:
    return _renamed(name)
