"""A project's live Benchmark as a Job: every roster Agent on every Task, once."""

from __future__ import annotations

import uuid
from pathlib import Path

from plural.agents import Agent
from plural.jobs import Job, JobSpec
from plural.project.layout import AGENT, BENCHMARK, Project, ProjectError, ResourceRef
from plural.project.resources import Workspace
from plural.tasks import Benchmark


def live_job(workspace: Workspace, benchmark: str) -> tuple[Benchmark, list[Agent], Job]:
    """Load a live Benchmark and its roster.

    Returns:
        The Benchmark, the roster's Agents in roster order, and the Job.

    Raises:
        ProjectError: When the Benchmark is not live.
    """
    loaded = workspace.load(ResourceRef(BENCHMARK.name, benchmark)).value
    if not isinstance(loaded, Benchmark) or loaded.live is None:
        raise ProjectError(
            f"Benchmark {benchmark!r} is not live. A live run needs a Benchmark with a live: "
            "section naming its schedule and roster."
        )
    agents = [workspace.load(ResourceRef(AGENT.name, name)).value for name in loaded.live.roster]
    job = Job(
        loaded,
        agents=agents,
        attempts=1,
        concurrency=max(1, len(agents) * len(loaded.tasks)),
        catalog=workspace.catalog,
    )
    job.spec = job.spec.model_copy(update={"run_id": uuid.uuid4().hex})
    return loaded, agents, job


def live_spec(root: Path, benchmark: str) -> JobSpec:
    """The Job spec of the live Benchmark ``benchmark`` in the project at ``root``.

    Returns:
        The spec.
    """
    _, _, job = live_job(Workspace(Project.at(root)), benchmark)
    return job.spec


__all__ = ["live_job", "live_spec"]
