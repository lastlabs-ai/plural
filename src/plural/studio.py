"""Hosted Plural API: projects, resource revisions, packages, Jobs, and reviews."""

# Public method names map directly to HTTP operations; class-level API
# documentation carries the contract.
# ruff: noqa: D101, D102, DOC201

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import ExitStack
from pathlib import Path
from typing import TYPE_CHECKING, Any, Generic, TypeVar, cast
from urllib.parse import quote

import httpx
from pydantic import BaseModel

from plural.agents import Agent
from plural.blobs import blob_digest
from plural.environments.definition import EnvironmentDefinition
from plural.errors import (
    AuthenticationError,
    ConfigurationError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    PluralError,
)
from plural.harness.models import Harness, HarnessDefinition
from plural.jobs import JobSpec
from plural.tasks import Benchmark, Task
from plural.tracing.schema import Trace
from plural.verifiers import DeterministicVerifier, HumanVerifier

if TYPE_CHECKING:
    from plural.client import Client

JsonObject = dict[str, Any]
JsonList = list[JsonObject]
T = TypeVar("T", bound=BaseModel)

# How a project push names a dependency saved earlier in the same push.
PUSH_REFERENCE_PREFIX = "batch:"

# Artifact and TITO uploads can be gigabytes, and the server validates and
# stores the whole body before it answers.
UPLOAD_TIMEOUT = httpx.Timeout(60.0, write=600.0, read=3600.0)


def slugify(name: str, *, fallback: str = "item") -> str:
    """Return a project-safe resource slug."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:80] or fallback


def studio_base_url(gateway_base: str) -> str:
    """Map a model gateway URL to the hosted API root."""
    root = gateway_base.rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]
    return f"{root.rstrip('/')}/api/v1"


def _problem(problem: Any) -> str:
    if not isinstance(problem, Mapping):
        return str(problem)
    loc = [str(part) for part in problem.get("loc") or () if part != "body"]
    text = str(problem.get("msg") or "").removeprefix("Value error, ")
    return f"{'.'.join(loc)}: {text}" if loc else text


def _raise_http(response: httpx.Response) -> None:
    body: Any = None
    try:
        body = response.json()
        detail = body.get("detail") or body.get("message") or ""
        detail = (
            "\n".join(_problem(item) for item in detail)
            if isinstance(detail, list)
            else str(detail)
        )
    except Exception:
        detail = response.text.strip()
    message = detail or response.reason_phrase or "request failed"
    error_type = {
        400: InvalidRequestError,
        401: AuthenticationError,
        403: AuthenticationError,
        404: NotFoundError,
        409: ConflictError,
        422: InvalidRequestError,
    }.get(response.status_code, PluralError)
    raise error_type(message, status_code=response.status_code, body=body)


def _items(response: Any) -> JsonList:
    if isinstance(response, dict):
        return cast(JsonList, response.get("items", []))
    return cast(JsonList, response)


def _dump(value: Any, *, exclude: set[str] | dict[str, Any] | None = None) -> JsonObject:
    if not isinstance(value, BaseModel):
        raise InvalidRequestError("canonical SDK object must be a Pydantic model")
    return value.model_dump(mode="json", exclude_none=True, exclude=exclude or set())


class RevisionResourceAPI(Generic[T]):
    """Parents addressed by slug, each with immutable revisions.

    A pushed revision is usable as soon as it is saved. The service numbers
    revisions and matches them by content hash: pushing content it already
    holds returns that revision. A version is an optional release label.
    """

    collection: str
    kind: str
    model_type: type[Any]

    def __init__(self, studio: Studio) -> None:
        self._studio = studio

    def list(self, **params: Any) -> JsonList:
        response = self._studio.request("GET", f"/{self.collection}", params=params)
        return _items(response)

    def get(self, resource_id: str) -> JsonObject:
        return cast(
            JsonObject, self._studio.request("GET", f"/{self.collection}/{quote(resource_id)}")
        )

    def find(self, slug: str) -> JsonObject | None:
        try:
            return self.get(slug)
        except NotFoundError:
            return None

    def create(self, *, name: str, slug: str | None = None, description: str = "") -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request(
                "POST",
                f"/{self.collection}",
                json={"name": name, "slug": slug, "description": description},
            ),
        )

    def update(self, resource_id: str, **fields: Any) -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request("PATCH", f"/{self.collection}/{quote(resource_id)}", json=fields),
        )

    def delete(self, resource_id: str) -> None:
        self._studio.request("DELETE", f"/{self.collection}/{quote(resource_id)}")

    def revisions(self, resource_id: str) -> JsonList:
        return cast(
            JsonList,
            self._studio.request("GET", f"/{self.collection}/{quote(resource_id)}/revisions"),
        )

    def revision(self, resource_id: str, revision_id: str) -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request(
                "GET", f"/{self.collection}/{quote(resource_id)}/revisions/{quote(revision_id)}"
            ),
        )

    def release(self, resource_id: str, revision_id: str, version: str) -> JsonObject:
        """Label a revision with a release version. A version names one revision forever."""
        return cast(
            JsonObject,
            self._studio.request(
                "POST",
                (f"/{self.collection}/{quote(resource_id)}/revisions/{quote(revision_id)}/release"),
                json={"version": version},
            ),
        )

    def lineage(self, resource_id: str, revision_id: str) -> JsonObject:
        """The revisions this one was edited, forked, or derived from, and those derived from it."""
        return cast(
            JsonObject,
            self._studio.request(
                "GET",
                (f"/{self.collection}/{quote(resource_id)}/revisions/{quote(revision_id)}/lineage"),
            ),
        )

    def parent(self, name: str, *, slug: str | None = None, description: str = "") -> JsonObject:
        """Return the parent with this slug, creating it if needed.

        The slug defaults to one derived from ``name``.
        """
        slug = slug or slugify(name, fallback=self.collection.rstrip("s"))
        return self.find(slug) or self.create(name=name, slug=slug, description=description)

    @staticmethod
    def _name(value: Any) -> str:
        name = (
            getattr(value, "title", None)
            or getattr(value, "name", None)
            or getattr(value, "task_id", None)
        )
        if not isinstance(name, str) or not name:
            raise InvalidRequestError("revision object has no parent name")
        return name

    def _revision_payload(self, value: Any, **references: Any) -> JsonObject:
        del references
        return _dump(value, exclude={"name", "description"})

    def _check_type(self, value: Any) -> None:
        if not isinstance(value, self.model_type):
            raise InvalidRequestError(f"{self.collection} push requires {self.model_type.__name__}")

    def revision_body(
        self,
        value: T,
        *,
        version: str | None = None,
        parent_revision_id: str | None = None,
        lineage: Sequence[Mapping[str, str]] = (),
        **references: Any,
    ) -> JsonObject:
        """The JSON body that adds ``value`` as a revision."""
        payload = self._revision_payload(value, **references)
        payload["version"] = version
        payload["parent_revision_id"] = parent_revision_id
        payload["lineage"] = [dict(item) for item in lineage]
        return payload

    def batch_item(
        self,
        value: T,
        *,
        ref: str,
        slug: str,
        package_digest: str | None = None,
        version: str | None = None,
        parent_revision_id: str | None = None,
        content_hash: str | None = None,
        current: bool = True,
        **references: Any,
    ) -> JsonObject:
        """One :meth:`Studio.push_batch` item; the parent is created when missing.

        With ``content_hash``, a server that hashes the item differently saves
        nothing from the push. With ``current`` false, the revision is saved
        without becoming the resource's current one.
        """
        self._check_type(value)
        item: JsonObject = {
            "ref": ref,
            "kind": self.kind,
            "slug": slug,
            "name": self._name(value),
            "description": str(getattr(value, "description", "") or ""),
            "package_digest": package_digest,
            "revision": self.revision_body(
                value, version=version, parent_revision_id=parent_revision_id, **references
            ),
        }
        if not current:
            item["revision"]["current"] = False
        if content_hash is not None:
            item["content_hash"] = content_hash
        return item

    def push(
        self,
        value: T,
        *,
        package_digest: str | None = None,
        slug: str | None = None,
        resource_id: str | None = None,
        version: str | None = None,
        parent_revision_id: str | None = None,
        lineage: Sequence[Mapping[str, str]] = (),
        force: bool = False,
        omit: Collection[str] = (),
        current: bool = True,
        **references: Any,
    ) -> JsonObject:
        """Add a revision, or return the existing one holding the same content.

        Args:
            value: The resource.
            package_digest: Uploaded source package.
            slug: Parent slug; derived from the name when omitted.
            resource_id: The parent's id when the caller already has it,
                which saves looking it up by slug.
            version: Release label for a new revision, if still free.
            parent_revision_id: The revision this edit started from. The
                service rejects the push when the current revision moved
                past it, unless ``force`` is set.
            lineage: Extra ``{"relation", "revision_id"}`` links, where
                ``relation`` is ``forked_from`` or ``derived_from``.
            force: Add the revision even though the current one moved.
            omit: Revision fields to leave out, for a server too old to accept them.
            current: Make the revision the resource's current one. False saves it
                without moving the current revision or renaming the resource.
            **references: Revision ids of dependencies.

        Returns:
            The revision.

        Raises:
            InvalidRequestError: When ``value`` is not this collection's type.
        """
        self._check_type(value)
        if resource_id is None:
            resource_id = str(
                self.parent(
                    self._name(value),
                    slug=slug,
                    description=str(getattr(value, "description", "") or ""),
                )["id"]
            )
        payload = self.revision_body(
            value,
            version=version,
            parent_revision_id=parent_revision_id,
            lineage=lineage,
            **references,
        )
        for name in omit:
            payload.pop(name, None)
        if not current:
            payload["current"] = False
        params: dict[str, Any] = {}
        if package_digest:
            params["package_digest"] = package_digest
        if force:
            params["force"] = "true"
        return cast(
            JsonObject,
            self._studio.request(
                "POST",
                f"/{self.collection}/{quote(resource_id)}/revisions",
                json=payload,
                params=params or None,
            ),
        )


class EnvironmentsAPI(RevisionResourceAPI[EnvironmentDefinition]):
    collection = "environments"
    kind = "environment"
    model_type = EnvironmentDefinition

    def _revision_payload(self, value: EnvironmentDefinition, **references: Any) -> JsonObject:
        del references
        # The description is part of an Environment's content hash.
        return _dump(value, exclude={"name"})

    def stamp_harness(
        self,
        *,
        environment_id: str,
        revision_id: str,
        harness_revision_id: str,
        compatible: bool = True,
        evidence: dict[str, Any] | None = None,
    ) -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request(
                "POST",
                (
                    f"/environments/{quote(environment_id)}/revisions/"
                    f"{quote(revision_id)}/harness-evidence"
                ),
                json={
                    "harness_revision_id": harness_revision_id,
                    "compatible": compatible,
                    "evidence": evidence or {},
                },
            ),
        )


class TasksAPI(RevisionResourceAPI[Task]):
    collection = "tasks"
    kind = "task"
    model_type = Task

    def _revision_payload(self, value: Task, **references: Any) -> JsonObject:
        environment_revision_id = references.get("environment_revision_id")
        verifier_revision_ids = references.get("verifier_revision_ids")
        if not isinstance(environment_revision_id, str) or not environment_revision_id:
            raise InvalidRequestError("Task push requires environment_revision_id")
        if not isinstance(verifier_revision_ids, Sequence) or isinstance(
            verifier_revision_ids, (str, bytes)
        ):
            raise InvalidRequestError("Task push requires verifier_revision_ids")
        ids = [str(item) for item in verifier_revision_ids]
        if len(ids) != len(value.verifiers):
            raise InvalidRequestError("verifier_revision_ids must align with Task verifiers")
        payload = _dump(
            value,
            exclude={"name", "environment", "verifiers"},
        )
        payload["name"] = value.name
        payload["environment_revision_id"] = environment_revision_id
        payload["verifier_revision_ids"] = ids
        return payload

    def record_check(self, task_id: str, revision_id: str, check: Mapping[str, Any]) -> JsonObject:
        """Store ``plural task validate`` on the pushed revision it checked.

        The server refuses a check whose ``content_hash`` is not the revision's.
        """
        return cast(
            JsonObject,
            self._studio.request(
                "PUT",
                f"/tasks/{quote(task_id)}/revisions/{quote(revision_id)}/check",
                json=dict(check),
            ),
        )


class VerifiersAPI(RevisionResourceAPI[Any]):
    collection = "verifiers"
    kind = "verifier"
    model_type = BaseModel

    def push(
        self, value: Any, *, package_digest: str | None = None, **references: Any
    ) -> JsonObject:
        if getattr(value, "kind", None) not in {"deterministic", "agent", "human"}:
            raise InvalidRequestError("Verifier push requires a Verifier")
        return super().push(value, package_digest=package_digest, **references)

    def _revision_payload(self, value: Any, **references: Any) -> JsonObject:
        del references
        return _dump(value, exclude={"name"})


class AgentsAPI(RevisionResourceAPI[Agent]):
    collection = "agents"
    kind = "agent"
    model_type = Agent

    def _revision_payload(self, value: Agent, **references: Any) -> JsonObject:
        harness_revision_id = references.get("harness_revision_id")
        builtin = value.harness if isinstance(value.harness, str) else None
        if value.harness is not None and builtin is None and not harness_revision_id:
            raise InvalidRequestError("An Agent with a custom Harness needs harness_revision_id")
        payload = _dump(value, exclude={"harness": True, "external": {"ca_bundle": True}})
        payload["harness"] = builtin
        payload["harness_revision_id"] = harness_revision_id
        return payload


class HarnessesAPI(RevisionResourceAPI[HarnessDefinition]):
    collection = "harnesses"
    kind = "harness"
    model_type = HarnessDefinition

    def _revision_payload(self, value: HarnessDefinition, **references: Any) -> JsonObject:
        del references
        return _dump(value)


class BenchmarksAPI(RevisionResourceAPI[Benchmark]):
    collection = "benchmarks"
    kind = "benchmark"
    model_type = Benchmark

    def _revision_payload(self, value: Benchmark, **references: Any) -> JsonObject:
        task_revision_ids = references.get("task_revision_ids")
        if not isinstance(task_revision_ids, Sequence) or isinstance(
            task_revision_ids, (str, bytes)
        ):
            raise InvalidRequestError("Benchmark push requires task_revision_ids")
        ids = [str(item) for item in task_revision_ids]
        if len(ids) != len(value.tasks):
            raise InvalidRequestError("task_revision_ids must align with Benchmark tasks")
        payload = _dump(value, exclude={"tasks"})
        if not payload.get("heldout"):
            payload.pop("heldout", None)
        payload["task_revision_ids"] = ids
        return payload


class ProjectsAPI:
    """Projects visible to the credential within the selected account."""

    def __init__(self, studio: Studio) -> None:
        self._studio = studio

    def list(self) -> JsonList:
        return cast(JsonList, self._studio.request("GET", "/projects", project=False))

    def get(self, project_id: str) -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request("GET", f"/projects/{quote(project_id)}", project=False),
        )

    def find(self, name: str) -> JsonObject | None:
        """Match a project by id, slug, or exact name."""
        for item in self.list():
            if name in {item.get("id"), item.get("slug"), item.get("name")}:
                return item
        return None

    def create(self, *, name: str, description: str = "") -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request(
                "POST",
                "/projects",
                json={"name": name, "description": description},
                project=False,
            ),
        )


class AccountsAPI:
    """Personal and organization accounts the signed-in user may act for."""

    def __init__(self, studio: Studio) -> None:
        self._studio = studio

    def list(self) -> JsonList:
        return cast(JsonList, self._studio.request("GET", "/accounts", project=False))


class PackagesAPI:
    """Content-addressed resource packages within the selected project.

    A package is the exact source tree of one resource revision. Its digest is
    the SHA-256 of the archive bytes, so an upload is idempotent and a download
    is verified before use.
    """

    def __init__(self, studio: Studio) -> None:
        self._studio = studio

    def exists(self, digest: str) -> bool:
        try:
            self._studio.request("HEAD", f"/packages/{quote(digest)}")
        except NotFoundError:
            return False
        return True

    def upload(self, digest: str, data: bytes) -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request(
                "PUT",
                f"/packages/{quote(digest)}",
                content=data,
                content_type="application/gzip",
            ),
        )

    def download(self, digest: str) -> bytes:
        return self._studio.request_bytes("GET", f"/packages/{quote(digest)}")


class BlobsAPI:
    """Content-addressed files that Tasks hand to an Agent, within the selected project.

    A blob's digest is the SHA-256 of its bytes, so an upload is idempotent and
    a download is verified before use.
    """

    def __init__(self, studio: Studio) -> None:
        self._studio = studio

    def exists(self, digest: str) -> bool:
        try:
            self._studio.request("HEAD", f"/blobs/{quote(digest)}")
        except NotFoundError:
            return False
        return True

    def upload(
        self, digest: str, data: bytes, *, content_type: str = "application/octet-stream"
    ) -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request(
                "PUT", f"/blobs/{quote(digest)}", content=data, content_type=content_type
            ),
        )

    def download(self, digest: str) -> bytes:
        data = self._studio.request_bytes("GET", f"/blobs/{quote(digest)}")
        if blob_digest(data) != digest:
            raise InvalidRequestError(f"File {digest} failed verification after download")
        return data


MODEL_SCOPE_HEADER = "X-Plural-Model-Scope"


class ModelListing(BaseModel):
    """A model list and which list the hosted service chose.

    ``scope`` is ``account`` for an account outside an organization (the whole
    catalog), ``organization`` for the models an organization configured,
    ``catalog`` for an organization that configured none (the whole catalog),
    and ``all`` when every model was requested. It is ``None`` from a service
    too old to report it.
    """

    scope: str | None = None
    models: JsonList


class ModelsAPI:
    """Models the selected account may use, after organization policy."""

    def __init__(self, studio: Studio) -> None:
        self._studio = studio

    def list(self, *, provider: str | None = None, include_all: bool = False) -> JsonList:
        return self.listing(provider=provider, include_all=include_all).models

    def listing(self, *, provider: str | None = None, include_all: bool = False) -> ModelListing:
        """List models along with the scope the service applied.

        Args:
            provider: Only models this provider makes or hosts.
            include_all: Every catalog model rather than only the organization's.
                Models the organization's allowlist blocks come back with
                ``permitted: false``.

        Returns:
            The models and the scope header's value.
        """
        params: JsonObject = {}
        if provider:
            params["provider"] = provider
        if include_all:
            params["all"] = "true"
        response = self._studio._send("GET", "/models", params=params or None)
        return ModelListing(
            scope=response.headers.get(MODEL_SCOPE_HEADER),
            models=_items(response.json() if response.content else []),
        )


class RuntimesAPI:
    """Runtime providers, account templates and policy, and project Runtimes.

    Templates and policy belong to the selected account; Runtimes belong to the
    selected project. Credentials are write-only except through
    :meth:`credentials`, which the service grants only when the Runtime's
    owner allows local runs to use them.
    """

    def __init__(self, studio: Studio) -> None:
        self._studio = studio

    def providers(self) -> JsonList:
        return cast(JsonList, self._studio.request("GET", "/runtime-providers", project=False))

    def record_conformance(self, report: Mapping[str, Any]) -> JsonObject:
        """Store a conformance report so the web app can show it beside the provider."""
        return cast(
            JsonObject,
            self._studio.request("POST", "/runtime-conformance", json=dict(report), project=False),
        )

    def conformance(self) -> JsonList:
        """The latest conformance report for each provider version this account ran."""
        return cast(JsonList, self._studio.request("GET", "/runtime-conformance", project=False))

    def policy(self) -> JsonObject:
        return cast(JsonObject, self._studio.request("GET", "/runtime-policy", project=False))

    def set_policy(self, *, mode: str, allowed_providers: list[str] | None) -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request(
                "PUT",
                "/runtime-policy",
                json={"mode": mode, "allowed_providers": allowed_providers},
                project=False,
            ),
        )

    def templates(self) -> JsonList:
        return cast(JsonList, self._studio.request("GET", "/runtime-templates", project=False))

    def template(self, ref: str) -> JsonObject:
        """One template by id or slug."""
        return cast(
            JsonObject,
            self._studio.request("GET", f"/runtime-templates/{quote(ref)}", project=False),
        )

    def create_template(self, payload: JsonObject) -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request("POST", "/runtime-templates", json=payload, project=False),
        )

    def update_template(self, ref: str, payload: JsonObject) -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request(
                "PATCH", f"/runtime-templates/{quote(ref)}", json=payload, project=False
            ),
        )

    def delete_template(self, ref: str) -> None:
        self._studio.request("DELETE", f"/runtime-templates/{quote(ref)}", project=False)

    def list(self) -> JsonList:
        return cast(JsonList, self._studio.request("GET", "/runtimes"))

    def get(self, ref: str) -> JsonObject:
        """One project Runtime by id or slug."""
        return cast(JsonObject, self._studio.request("GET", f"/runtimes/{quote(ref)}"))

    def create(self, payload: JsonObject) -> JsonObject:
        return cast(JsonObject, self._studio.request("POST", "/runtimes", json=payload))

    def update(self, ref: str, payload: JsonObject) -> JsonObject:
        return cast(
            JsonObject, self._studio.request("PATCH", f"/runtimes/{quote(ref)}", json=payload)
        )

    def delete(self, ref: str) -> None:
        self._studio.request("DELETE", f"/runtimes/{quote(ref)}")

    def credentials(self, ref: str) -> JsonObject:
        """Provider credentials for a local run, as environment variables."""
        return cast(
            JsonObject,
            self._studio.request("POST", f"/runtimes/{quote(ref)}/credentials", json={}),
        )


class TracesAPI:
    """Canonical Trace ingest, TITO upload, and reads."""

    def __init__(self, studio: Studio) -> None:
        self._studio = studio

    def list(self, **params: Any) -> JsonList:
        response = self._studio.request("GET", "/traces", params=params)
        return _items(response)

    def get(self, trace_id: str) -> JsonObject:
        return cast(JsonObject, self._studio.request("GET", f"/traces/{trace_id}"))

    def create(self, trace: Trace | JsonObject, **links: Any) -> JsonObject:
        payload = trace.model_dump(mode="json") if isinstance(trace, Trace) else trace
        return cast(
            JsonObject,
            self._studio.request(
                "POST",
                "/traces",
                json={"trace": payload, **{k: v for k, v in links.items() if v is not None}},
            ),
        )

    def upload_tito(
        self,
        trace_id: str,
        data: bytes | Path,
        *,
        content_type: str = "application/x-ndjson; profile=tito-v1",
    ) -> JsonObject:
        """Upload immutable, server-validated TITO NDJSON for a hosted Trace.

        Pass a ``Path`` to stream a large file instead of holding it in memory.
        """
        return cast(
            JsonObject,
            self._studio.request(
                "POST",
                f"/traces/{quote(trace_id, safe='')}/artifacts/tito",
                content=data,
                content_type=content_type,
                timeout=UPLOAD_TIMEOUT,
            ),
        )


class JobsAPI:
    """Hosted Job records, transitions, and live events."""

    def __init__(self, studio: Studio) -> None:
        self._studio = studio

    def submit(
        self,
        spec: JobSpec,
        *,
        source_revision_id: str,
        agent_revision_ids: Sequence[str],
        idempotency_key: str,
        client_job_id: str,
        name: str = "Job",
        description: str = "",
        evaluation_track: str | None = None,
        opponent_revision_ids: Sequence[str] = (),
        forked_from_job_id: str | None = None,
    ) -> JsonObject:
        """Record, from pushed revisions, a Job this client runs and reports.

        This is what ``plural run --record`` does. Plural never runs the Job
        itself. ``client_job_id`` names the client's own record of it, and
        ``evaluation_track`` the Benchmark evaluation track its results publish on.
        ``opponent_revision_ids`` are a Benchmark's fixed opponents, which follow
        the ranked Agents in ``spec.agents``. ``forked_from_job_id`` is, for a
        fork Job, the hosted Job whose Trial it continues.
        """
        if len(agent_revision_ids) + len(opponent_revision_ids) != len(spec.agents):
            raise InvalidRequestError("agent_revision_ids must align with Job agents")
        extra: dict[str, Any] = {"executor": "client", "client_job_id": client_job_id}
        if evaluation_track is not None:
            extra["track"] = evaluation_track
        if getattr(spec.source, "include_heldout", False):
            extra["heldout"] = True
        if spec.purpose != "eval":
            extra["purpose"] = spec.purpose
        if opponent_revision_ids:
            extra["opponent_revision_ids"] = list(opponent_revision_ids)
        if forked_from_job_id is not None:
            extra["forked_from_job_id"] = forked_from_job_id
        revisions = dict(
            zip(
                (item.agent_id for item in spec.agents),
                [*agent_revision_ids, *opponent_revision_ids],
                strict=True,
            )
        )
        fewer = {revisions[key]: value for key, value in spec.agent_attempts.items()}
        if fewer:
            extra["agent_attempts"] = fewer
        return cast(
            JsonObject,
            self._studio.request(
                "POST",
                "/jobs",
                json={
                    "name": name,
                    "description": description,
                    "source": {
                        "type": spec.source.kind,
                        "revision_id": source_revision_id,
                    },
                    "agent_revision_ids": list(agent_revision_ids),
                    "attempts": spec.max_attempt,
                    "concurrency": spec.concurrency,
                    "per_runtime_concurrency": spec.per_runtime_concurrency,
                    "priority": spec.priority,
                    "retry": spec.retry.model_dump(mode="json"),
                    "mode": spec.mode.value,
                    "idempotency_key": idempotency_key,
                    **extra,
                },
            ),
        )

    def list(self, **params: Any) -> JsonList:
        response = self._studio.request("GET", "/jobs", params=params)
        return _items(response)

    def get(self, job_id: str) -> JsonObject:
        return cast(JsonObject, self._studio.request("GET", f"/jobs/{quote(job_id)}"))

    def trials(self, job_id: str) -> JsonList:
        return cast(JsonList, self._studio.request("GET", f"/jobs/{quote(job_id)}/trials"))

    def transition(self, job_id: str, status: str, **fields: Any) -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request(
                "POST", f"/jobs/{quote(job_id)}/transition", json={"status": status, **fields}
            ),
        )

    def cancel(self, job_id: str) -> JsonObject:
        return self.transition(job_id, "cancelled")

    def watch(self, job_id: str, *, cursor: int = 0) -> Iterator[JsonObject]:
        return self._studio.watch(f"/jobs/{quote(job_id)}/events", cursor=cursor)

    def put_inspection(self, job_id: str, inspection: Mapping[str, Any]) -> JsonObject:
        """Replace the Job's inspection: its Findings and the breakdown by cause."""
        return cast(
            JsonObject,
            self._studio.request("PUT", f"/jobs/{quote(job_id)}/inspection", json=dict(inspection)),
        )

    def inspection(self, job_id: str) -> JsonObject:
        return cast(JsonObject, self._studio.request("GET", f"/jobs/{quote(job_id)}/inspection"))

    def put_report(self, job_id: str, report: Mapping[str, Any]) -> JsonObject:
        """Replace the Job's report."""
        return cast(
            JsonObject,
            self._studio.request("PUT", f"/jobs/{quote(job_id)}/report", json=dict(report)),
        )

    def report(self, job_id: str) -> JsonObject:
        return cast(JsonObject, self._studio.request("GET", f"/jobs/{quote(job_id)}/report"))

    def inspection_key(self, job_id: str, *, ttl_seconds: int = 3600) -> JsonObject:
        """Mint the gateway key one inspection's forks of a Job call models with.

        ``job_id`` is the hosted Job, or the local Job id when it was never
        recorded. The key calls chat completions only.
        """
        return cast(
            JsonObject,
            self._studio.request(
                "POST", "/inspection-keys", json={"job_id": job_id, "ttl_seconds": ttl_seconds}
            ),
        )

    def end_inspection_key(self, job_id: str) -> None:
        """Revoke the inspection's key, when it finishes or stops."""
        self._studio.request("DELETE", f"/inspection-keys/{quote(job_id)}")

    def runner_key(self, job_id: str, *, ttl_seconds: int) -> JsonObject:
        """Mint the gateway key a detached run of a Job calls models with.

        ``job_id`` is the local Job's id, fixed before it starts. The key calls
        chat completions only, and expires within two days.
        """
        return cast(
            JsonObject,
            self._studio.request(
                "POST", "/runner-keys", json={"job_id": job_id, "ttl_seconds": ttl_seconds}
            ),
        )

    def end_runner_key(self, job_id: str) -> None:
        """Revoke a detached run's key, once the run has finished."""
        self._studio.request("DELETE", f"/runner-keys/{quote(job_id)}")


class TrialsAPI:
    """Hosted Trial and TrialExecution operations."""

    def __init__(self, studio: Studio) -> None:
        self._studio = studio

    def get(self, trial_id: str) -> JsonObject:
        return cast(JsonObject, self._studio.request("GET", f"/trials/{quote(trial_id)}"))

    def transition(self, trial_id: str, status: str, **fields: Any) -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request(
                "POST", f"/trials/{quote(trial_id)}/transition", json={"status": status, **fields}
            ),
        )

    def cancel(self, trial_id: str) -> JsonObject:
        return self.transition(trial_id, "cancelled")

    def create_execution(
        self,
        trial_id: str,
        *,
        idempotency_key: str,
        worker_id: str | None = None,
    ) -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request(
                "POST",
                f"/trials/{quote(trial_id)}/executions",
                json={"idempotency_key": idempotency_key, "worker_id": worker_id},
            ),
        )

    def gateway_key(self, execution_id: str, *, ttl_seconds: int = 7200) -> str:
        """A key that calls models for this execution only, revoked when it finishes."""
        response = self._studio.request(
            "POST",
            f"/trial-executions/{quote(execution_id)}/gateway-key",
            json={"ttl_seconds": ttl_seconds},
        )
        return str(cast(JsonObject, response)["key"])

    def gateway_calls(self, execution_id: str) -> int:
        """Model calls the gateway saw on this execution's own key."""
        response = self._studio.request(
            "GET", f"/trial-executions/{quote(execution_id)}/gateway-calls"
        )
        return int(cast(JsonObject, response)["calls"])

    def gateway_usage(self, execution_id: str) -> JsonObject:
        """What the gateway metered on this execution's own key.

        Returns:
            ``calls``, ``prompt_tokens``, ``completion_tokens``, ``cached_tokens``
            and ``cost_usd``.
        """
        return cast(
            JsonObject,
            self._studio.request("GET", f"/trial-executions/{quote(execution_id)}/gateway-calls"),
        )

    def watch(self, trial_id: str, *, cursor: int = 0) -> Iterator[JsonObject]:
        return self._studio.watch(f"/trials/{quote(trial_id)}/events", cursor=cursor)

    def rewards(self, trial_id: str) -> JsonObject:
        """The Trial's reward ledger and each verifier's total."""
        return cast(JsonObject, self._studio.request("GET", f"/trials/{quote(trial_id)}/rewards"))

    def metrics(self, trial_id: str) -> JsonObject:
        """The Trial's metric values, its gates, and whether it passed them."""
        return cast(JsonObject, self._studio.request("GET", f"/trials/{quote(trial_id)}/metrics"))

    def artifacts(self, trial_id: str) -> JsonObject:
        """The Trial's files: ``outputs``, ``records``, and ``inputs``, each a list."""
        return cast(JsonObject, self._studio.request("GET", f"/trials/{quote(trial_id)}/artifacts"))

    def artifact(self, artifact_id: str) -> bytes:
        """One Trial file's bytes."""
        return self._studio.request_bytes("GET", f"/trial-artifacts/{quote(artifact_id)}/content")

    def add_rewards(
        self,
        trial_id: str,
        records: Sequence[JsonObject],
        *,
        execution_id: str | None = None,
    ) -> JsonObject:
        """Append records to the Trial's ledger. Records it already has are ignored.

        ``execution_id`` names the execution whose trajectory the targets refer to.
        """
        return cast(
            JsonObject,
            self._studio.request(
                "POST",
                f"/trials/{quote(trial_id)}/rewards",
                json={"records": list(records), "execution_id": execution_id},
            ),
        )

    def add_metric_points(
        self,
        trial_id: str,
        points: Sequence[JsonObject],
        *,
        verifier: str,
        version: str,
        execution_id: str | None = None,
    ) -> JsonObject:
        """Store one Verifier version's running metric points on the Trial.

        They replace that Verifier's series in the Trial's metrics. A version
        the Trial already has is kept as it is.
        """
        return cast(
            JsonObject,
            self._studio.request(
                "POST",
                f"/trials/{quote(trial_id)}/metric-points",
                json={
                    "verifier": verifier,
                    "version": version,
                    "points": list(points),
                    "execution_id": execution_id,
                },
            ),
        )


class SecretsAPI:
    """Values for the secrets the project's Apps and Verifiers declare.

    Values are write-only except through :meth:`resolve`, which the service
    grants to project contributors starting a run.
    """

    def __init__(self, studio: Studio) -> None:
        self._studio = studio

    def list(self) -> JsonList:
        """Each secret set in the project, by name and hint, never its value."""
        return cast(JsonList, self._studio.request("GET", "/secrets"))

    def set(self, name: str, value: str) -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request("PUT", f"/secrets/{quote(name)}", json={"value": value}),
        )

    def delete(self, name: str) -> None:
        self._studio.request("DELETE", f"/secrets/{quote(name)}")

    def resolve(self, names: Sequence[str]) -> JsonObject:
        """``environ`` with the values set for ``names``, and the ``missing`` ones."""
        return cast(
            JsonObject,
            self._studio.request("POST", "/secrets/resolve", json={"names": list(names)}),
        )


class CredentialsAPI:
    """Your credentials: the values you supply to the Agents you run.

    They belong to you, not to a project, so a coworker running the same Agent
    supplies their own. The service returns values only to you, and only to a
    browser session or your own ``plural auth login``.
    """

    def __init__(self, studio: Studio) -> None:
        self._studio = studio

    def list(self) -> JsonList:
        """Each credential you saved, by name and hint, never its value."""
        return cast(JsonList, self._studio.request("GET", "/account/credentials"))

    def set(self, name: str, value: str) -> JsonObject:
        """Save a credential's value, replacing any it had."""
        return cast(
            JsonObject,
            self._studio.request(
                "PUT", f"/account/credentials/{quote(name)}", json={"value": value}
            ),
        )

    def delete(self, name: str) -> None:
        self._studio.request("DELETE", f"/account/credentials/{quote(name)}")

    def resolve(self, names: Sequence[str]) -> JsonObject:
        """``credentials`` (name to ``{value, updated_at}``) and the ``missing`` names."""
        return cast(
            JsonObject,
            self._studio.request(
                "POST", "/account/credentials/resolve", json={"names": list(names)}
            ),
        )


class ReviewsAPI:
    """Human review assignments and submissions."""

    def __init__(self, studio: Studio) -> None:
        self._studio = studio

    def list(self, *, status: str | None = "awaiting_review") -> JsonList:
        return cast(
            JsonList,
            self._studio.request("GET", "/reviews", params={"status": status}),
        )

    def get(self, assignment_id: str) -> JsonObject:
        return cast(JsonObject, self._studio.request("GET", f"/reviews/{assignment_id}"))

    def claim(self, assignment_id: str) -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request("POST", f"/reviews/{assignment_id}/claim", json={}),
        )

    def assign(self, assignment_id: str, user_id: str) -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request(
                "POST",
                f"/reviews/{assignment_id}/assign",
                json={"assigned_to_user_id": user_id},
            ),
        )

    def submit(
        self,
        assignment_id: str,
        *,
        scores: dict[str, float],
        idempotency_key: str,
        feedback: str = "",
        payload: JsonObject | None = None,
    ) -> JsonObject:
        return cast(
            JsonObject,
            self._studio.request(
                "POST",
                f"/reviews/{assignment_id}/submissions",
                json={
                    "scores": scores,
                    "idempotency_key": idempotency_key,
                    "feedback": feedback,
                    "payload": payload or {},
                },
            ),
        )


class Studio:
    """Hosted API client for one credential, account, and optional project.

    Args:
        api_root: API root ending in ``/api/v1``.
        token: A Plural API key or a signed-in access token.
        project: Project id sent as ``X-Project-Id``. Project-scoped API keys
            already carry their project.
        account: Account id sent as ``X-Account-Id`` to act for an
            organization. The server still applies the user's permissions.
        refresh: Called once after a 401 to obtain a fresh access token.
        http: HTTP client, injectable for tests. Without one, the Studio opens
            its own on first use and keeps its connections alive.
    """

    def __init__(
        self,
        *,
        api_root: str,
        token: str | None,
        project: str | None = None,
        account: str | None = None,
        refresh: Callable[[], str | None] | None = None,
        http: httpx.Client | None = None,
    ) -> None:
        self.api_root = api_root.rstrip("/")
        self.token = token
        self.project = project
        self.account = account
        self._refresh = refresh
        self._http = http
        self._http_lock = threading.Lock()
        self.projects = ProjectsAPI(self)
        self.accounts = AccountsAPI(self)
        self.packages = PackagesAPI(self)
        self.blobs = BlobsAPI(self)
        self.models = ModelsAPI(self)
        self.runtimes = RuntimesAPI(self)
        self.secrets = SecretsAPI(self)
        self.credentials = CredentialsAPI(self)
        self.environments = EnvironmentsAPI(self)
        self.tasks = TasksAPI(self)
        self.verifiers = VerifiersAPI(self)
        self.agents = AgentsAPI(self)
        self.harnesses = HarnessesAPI(self)
        self.benchmarks = BenchmarksAPI(self)
        self.traces = TracesAPI(self)
        self.jobs = JobsAPI(self)
        self.trials = TrialsAPI(self)
        self.reviews = ReviewsAPI(self)

    @classmethod
    def for_client(cls, client: Client) -> Studio:
        """Hosted API for a gateway :class:`~plural.client.Client`."""
        return cls(
            api_root=studio_base_url(client.base_url),
            token=client.api_key,
            project=client.project,
        )

    def with_project(self, project: str | None) -> Studio:
        """The same credential and account, addressed to another project."""
        return Studio(
            api_root=self.api_root,
            token=self.token,
            project=project,
            account=self.account,
            refresh=self._refresh,
            http=self._http,
        )

    def _client(self) -> httpx.Client:
        with self._http_lock:
            if self._http is None:
                self._http = httpx.Client()
            return self._http

    def _headers(self, *, project: bool = True) -> dict[str, str]:
        if not self.token:
            raise ConfigurationError(
                "Hosted calls need credentials. Run `plural auth login` or set PLURAL_API_KEY."
            )
        headers = {"Authorization": f"Bearer {self.token}", "User-Agent": "plural-sdk"}
        if self.account:
            headers["X-Account-Id"] = self.account
        if project and self.project:
            headers["X-Project-Id"] = self.project
        return headers

    def _send(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: JsonObject | None = None,
        content: bytes | Path | None = None,
        content_type: str | None = None,
        project: bool = True,
        timeout: float | httpx.Timeout | None = 60,
    ) -> httpx.Response:
        if json is not None and content is not None:
            raise InvalidRequestError("hosted request cannot contain JSON and raw content")
        for attempt in range(2):
            headers = self._headers(project=project)
            if content_type:
                headers["Content-Type"] = content_type
            url = f"{self.api_root}{path}"
            with ExitStack() as stack:
                # httpx streams an open file in chunks, with its Content-Length.
                body = (
                    stack.enter_context(content.open("rb"))
                    if isinstance(content, Path)
                    else content
                )
                kwargs: dict[str, Any] = {
                    "headers": headers,
                    "json": json,
                    "params": params,
                    "content": body,
                    "timeout": timeout,
                }
                response = self._client().request(method, url, **kwargs)
            if response.status_code == 401 and attempt == 0 and self._refresh is not None:
                token = self._refresh()
                if token:
                    self.token = token
                    continue
            if response.status_code >= 400:
                _raise_http(response)
            return response
        raise AuthenticationError("hosted credentials were rejected", status_code=401)

    def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: JsonObject | None = None,
        content: bytes | Path | None = None,
        content_type: str | None = None,
        project: bool = True,
        timeout: float | httpx.Timeout | None = 60,
    ) -> Any:
        response = self._send(
            method,
            path,
            json=json,
            params=params,
            content=content,
            content_type=content_type,
            project=project,
            timeout=timeout,
        )
        if response.status_code == 204 or not response.content or method == "HEAD":
            return {}
        return response.json()

    def request_bytes(self, method: str, path: str, *, params: JsonObject | None = None) -> bytes:
        return self._send(method, path, params=params).content

    def server_version(self) -> JsonObject | None:
        """The Plural the server checks revisions with, and the fields it accepts.

        ``None`` for a server too old to say.
        """
        try:
            return cast(JsonObject, self.request("GET", "/version", project=False))
        except NotFoundError:
            return None

    def push_batch(
        self, items: Sequence[JsonObject], *, force: bool = False, dry_run: bool = False
    ) -> JsonObject:
        """Save every item's revision in order, or none of them.

        Each item is one :meth:`RevisionResourceAPI.batch_item`. A dependency
        pushed in the same batch is named ``batch:<ref>``.
        """
        return cast(
            JsonObject,
            self.request(
                "POST",
                "/push",
                json={"items": list(items), "force": force, "dry_run": dry_run},
                timeout=300,
            ),
        )

    def watch(self, path: str, *, cursor: int = 0) -> Iterator[JsonObject]:
        headers = {**self._headers(), "Accept": "text/event-stream"}
        url = f"{self.api_root}{path}"
        stream = self._client().stream(
            "GET", url, headers=headers, params={"cursor": cursor}, timeout=None
        )
        with stream as response:
            if response.status_code >= 400:
                response.read()
                _raise_http(response)
            event = ""
            for line in response.iter_lines():
                if not line:
                    event = ""
                elif line.startswith("event:"):
                    event = line.removeprefix("event:").strip()
                elif line.startswith("data:"):
                    if event == "end":
                        # The stream is complete; the server closes it next.
                        return
                    value = json.loads(line.removeprefix("data:").strip())
                    if isinstance(value, dict):
                        yield value


def push_object(studio: Studio, obj: Any, **references: Any) -> JsonObject:
    """Push one revision of a public SDK object, or ingest one Trace.

    Graph edges are explicit hosted revision ids: a Task needs
    ``environment_revision_id`` and ``verifier_revision_ids``, an Agent with a
    custom Harness needs ``harness_revision_id``, and a Benchmark needs
    ``task_revision_ids``.
    """
    if isinstance(obj, Harness):
        obj = HarnessDefinition.from_package(obj._package())
    elif hasattr(obj, "definition") and callable(obj.definition) and not isinstance(obj, Task):
        obj = obj.definition()
    if isinstance(obj, EnvironmentDefinition):
        return studio.environments.push(obj, **references)
    if isinstance(obj, Task):
        return studio.tasks.push(obj, **references)
    if (
        isinstance(obj, (DeterministicVerifier, HumanVerifier))
        or getattr(obj, "kind", None) == "agent"
    ):
        return studio.verifiers.push(obj, **references)
    if isinstance(obj, Agent):
        return studio.agents.push(obj, **references)
    if isinstance(obj, HarnessDefinition):
        return studio.harnesses.push(obj, **references)
    if isinstance(obj, Benchmark):
        return studio.benchmarks.push(obj, **references)
    if isinstance(obj, Trace):
        return studio.traces.create(obj, **references)
    raise InvalidRequestError("unsupported SDK object")


__all__ = [
    "AccountsAPI",
    "AgentsAPI",
    "BenchmarksAPI",
    "CredentialsAPI",
    "EnvironmentsAPI",
    "HarnessesAPI",
    "JobsAPI",
    "ModelsAPI",
    "PackagesAPI",
    "ProjectsAPI",
    "ReviewsAPI",
    "RuntimesAPI",
    "SecretsAPI",
    "Studio",
    "TasksAPI",
    "TracesAPI",
    "TrialsAPI",
    "VerifiersAPI",
    "push_object",
    "slugify",
    "studio_base_url",
]
