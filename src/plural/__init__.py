"""Plural: build Environments, write Tasks, and evaluate and train Agents on them.

The names here are the ones a project needs. Everything else lives in its
submodule, such as :mod:`plural.harness` for the Harness protocol and
:mod:`plural.sandbox` for Runtime providers.
"""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

from plural._renamed import module_getattr
from plural.agents import Agent
from plural.apps import App
from plural.environments import Environment, Runtime, State, action, initial
from plural.harness import (
    Harness,
    HarnessAgent,
    HarnessEnvironment,
    HarnessResult,
    HarnessTask,
)
from plural.hosted import Client
from plural.jobs import Job, JobResult, TrialResult
from plural.tasks import Benchmark, Task
from plural.types import Message, Tool
from plural.verifiers import (
    AgentVerifier,
    DeterministicVerifier,
    Episode,
    HumanVerifier,
    Verifier,
    VerifierOutput,
)

_HOMES: dict[str, tuple[str, ...]] = {
    "plural.apps": ("AppDefinition",),
    "plural.benchmarks": ("BenchmarkCategory", "BenchmarkScoring", "EvaluationTrack"),
    "plural.catalog": ("CatalogContext", "ModelCatalog", "ModelSpec", "estimate_cost"),
    "plural.common": (
        "ErrorCode",
        "ExecutionTarget",
        "HarnessCapability",
        "content_hash",
        "stable_id",
    ),
    "plural.environments": (
        "ActionCall",
        "ExecutionLimits",
        "HarnessPolicy",
        "Observation",
        "Party",
        "Resource",
        "RuntimePackages",
        "RuntimeVariable",
        "Secret",
        "TraceDataset",
        "TraceFilter",
    ),
    "plural.errors": (
        "AuthenticationError",
        "BudgetExceededError",
        "ConfigurationError",
        "ConflictError",
        "ContentFilterError",
        "ContextLengthError",
        "InvalidRequestError",
        "NotFoundError",
        "PluralError",
        "PluralTimeoutError",
        "ProviderUnavailable",
        "RateLimitError",
        "is_retryable",
    ),
    "plural.execution": ("JobStore",),
    "plural.harness": ("HarnessCompletion", "HarnessDefinition", "HarnessStep", "SeatTurn"),
    "plural.jobs": (
        "AgentAggregate",
        "ArtifactManifest",
        "ArtifactManifestEntry",
        "ArtifactReference",
        "ExecutionStatus",
        "JobMode",
        "JobPlan",
        "ProgressEvent",
        "RetryPolicy",
        "TITORecord",
        "TrialExecution",
        "TrialReceipt",
        "TrialSpec",
        "TrialStatus",
        "VerifierResult",
    ),
    "plural.project": ("Project", "ProjectError", "ResourceRef", "Workspace"),
    "plural.rewards": ("Credit", "HindsightTrial", "RewardRecord", "RewardTarget"),
    "plural.sandbox": (
        "DaytonaProvider",
        "DeclarativeImage",
        "DockerProvider",
        "LocalProvider",
        "NetworkMode",
        "ProviderRegistry",
        "SandboxCapability",
        "SandboxProvider",
        "SandboxRequirements",
    ),
    "plural.tasks": ("BenchmarkDiff", "TaskPin"),
    "plural.tracing": (
        "JSONLSink",
        "Redactor",
        "SQLiteSink",
        "Sampler",
        "Trace",
        "TraceContext",
        "TraceKind",
        "TraceOutcome",
        "TraceWriter",
    ),
    "plural.trajectory": ("Trajectory", "TrajectoryEvent", "normalize_trajectory"),
    "plural.types": ("ChatRequest", "ChatResponse", "Usage"),
    "plural.verifiers": (
        "STOP_REASONS",
        "EpisodeOutcome",
        "EpisodeUsage",
        "RubricCriterion",
        "Step",
        "VerifierRuntime",
    ),
}

_RENAMED: dict[str, str] = {
    "Capability": "plural.sandbox.SandboxCapability",
    "Outcome": "plural.tracing.TraceOutcome",
    "Plural": "plural.Client",
    "Studio": "plural.Client",
    "TimeoutError": "plural.errors.PluralTimeoutError",
    "Trial": "plural.execution.engine.TrialRunner",
    "total_reward": "a Verifier's own check; rewards never become a score",
}

__getattr__ = module_getattr(
    "plural",
    {
        **{name: f"{home}.{name}" for home, names in _HOMES.items() for name in names},
        **_RENAMED,
    },
)

try:
    __version__ = version("plural")
except PackageNotFoundError:
    __version__ = "0.0.0"

__all__ = [
    "Agent",
    "AgentVerifier",
    "App",
    "Benchmark",
    "Client",
    "DeterministicVerifier",
    "Environment",
    "Episode",
    "Harness",
    "HarnessAgent",
    "HarnessEnvironment",
    "HarnessResult",
    "HarnessTask",
    "HumanVerifier",
    "Job",
    "JobResult",
    "Message",
    "Runtime",
    "State",
    "Task",
    "Tool",
    "TrialResult",
    "Verifier",
    "VerifierOutput",
    "__version__",
    "action",
    "initial",
]
