"""Load, validate, and order the resources in one project.

A :class:`Workspace` loads a resource by name into the same SDK object a Python
author would build (an ``Environment``, ``Task``, ``Verifier``, ``Harness``,
``Agent``, or ``Benchmark``). Loading is validation: every problem found in a
resource is collected into one :class:`ProjectError`, so a person sees the full
list at once rather than fixing one error per run.

Dependencies are declared by name in manifests. They are resolved only against
this project's directories; a dependency that is not present locally is an
unresolved reference, never a silent lookup elsewhere.
"""

from __future__ import annotations

import importlib.util
import inspect
import mimetypes
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from pydantic import TypeAdapter, ValidationError

from plural.agents import Agent
from plural.apps import App
from plural.blobs import (
    MAX_BLOB_BYTES,
    MAX_INLINE_CHARACTERS,
    MAX_TASK_FILE_BYTES,
    content_type_for,
    store_blob,
)
from plural.catalog import ModelCatalog
from plural.environments import Environment
from plural.environments.definition import (
    EnvironmentResource,
    EnvironmentRuntime,
    RuntimeVariable,
    network_fields,
)
from plural.harness.builtins import LoopHarness
from plural.harness.models import Harness
from plural.harness.retrieval import source_digest
from plural.project.layout import (
    AGENT,
    BENCHMARK,
    ENVIRONMENT,
    HARNESS,
    TASK,
    VERIFIER,
    Project,
    ProjectError,
    ResourceRef,
    resource_kind,
)
from plural.project.manifests import (
    AppManifest,
    BenchmarkManifest,
    EnvironmentManifest,
    HarnessManifest,
    TaskManifest,
    read_yaml_mapping,
    validation_problems,
)
from plural.sandbox.catalog import RuntimeSettingsError, runtime_from_settings, runtime_provider
from plural.tasks import RELEASE_FIELDS, Benchmark, Task
from plural.verifiers import CodeVerifier, Verifier, VerifierDefinition

SCAFFOLD_MARKER = "PLURAL-TODO"
_VERIFIER_ADAPTER: TypeAdapter[VerifierDefinition] = TypeAdapter(VerifierDefinition)
_IGNORED_PARTS = frozenset({".git", ".plural", "__pycache__", ".venv", "node_modules"})
_TEXT_SUFFIXES = frozenset({".py", ".md", ".yaml", ".yml", ".txt", ".json", ".toml"})


@dataclass(frozen=True)
class LocalResource:
    """One validated local resource and the SDK object it defines."""

    ref: ResourceRef
    directory: Path
    value: Any
    dependencies: tuple[ResourceRef, ...]

    @property
    def version(self) -> str:
        """Declared semantic version."""
        return str(self.value.version)

    @property
    def content_hash(self) -> str:
        """Canonical digest of the definition, including dependency digests."""
        return str(self.value.content_hash)


class Workspace:
    """Resolve resources by name inside one project, caching each load."""

    def __init__(self, project: Project, *, catalog: ModelCatalog | None = None) -> None:
        self.project = project
        self.catalog = catalog or ModelCatalog()
        self._loaded: dict[ResourceRef, LocalResource] = {}
        self._loading: list[ResourceRef] = []

    def load(self, ref: ResourceRef) -> LocalResource:
        """Load and fully validate one resource and its dependencies.

        Returns:
            The validated resource.

        Raises:
            ProjectError: Listing every problem found.
        """
        if ref in self._loaded:
            return self._loaded[ref]
        if ref in self._loading:
            cycle = " -> ".join(str(item) for item in [*self._loading, ref])
            raise ProjectError(f"Dependency cycle: {cycle}")
        directory = self.project.resource_dir(ref)
        manifest = directory / ref.info.manifest
        if not manifest.is_file():
            raise ProjectError(_missing_message(self.project, ref))
        self._loading.append(ref)
        try:
            resource = _LOADERS[ref.kind](self, ref, directory)
        finally:
            self._loading.pop()
        self._loaded[ref] = resource
        return resource

    def get(self, kind: str, name: str) -> Any:
        """Load a resource by kind and name, the way the CLI addresses it.

        ``kind`` is a kind name or its CLI noun, so ``workspace.get("env",
        "support-queue")`` is the object ``plural env show support-queue``
        describes.

        Args:
            kind: ``environment``/``env``, ``task``, ``verifier``, ``harness``,
                ``agent``, or ``benchmark``.
            name: The resource's directory name.

        Returns:
            The validated SDK object, such as a ``Task`` or ``Benchmark``.

        Raises:
            ProjectError: When the resource is missing or invalid.

        Examples:
            >>> from plural.project import Project, Workspace
            >>> workspace = Workspace(Project.find())  # doctest: +SKIP
            >>> benchmark = workspace.get("benchmark", "support-triage")  # doctest: +SKIP
        """
        try:
            info = resource_kind(kind)
        except ValueError as exc:
            raise ProjectError(str(exc)) from None
        return self.load(ResourceRef(info.name, name)).value

    def unfinished(self, roots: Iterable[ResourceRef]) -> list[str]:
        """Every ``PLURAL-TODO`` marker left in ``roots`` and what they depend on.

        A resource with markers still loads and runs locally; it cannot be
        pushed, released, or recorded until they are gone.

        Returns:
            One ``path:line: note`` entry per marker, dependencies first.
        """
        return [
            problem
            for ref in self.dependency_order(roots)
            for problem in scaffold_problems(self.project.resource_dir(ref), self.project.root)
        ]

    def dependencies(self, ref: ResourceRef) -> tuple[ResourceRef, ...]:
        """Direct dependencies declared in a manifest, without loading code.

        Returns:
            The declared dependencies.

        Raises:
            ProjectError: When the manifest cannot be read.
        """
        path = self.project.manifest_path(ref)
        if not path.is_file():
            raise ProjectError(_missing_message(self.project, ref))
        try:
            payload = read_yaml_mapping(path)
        except ValueError as exc:
            raise ProjectError(str(exc)) from None
        return tuple(
            item for item in declared_dependencies(ref.kind, payload) if not self.folded(item)
        )

    def folded(self, ref: ResourceRef) -> bool:
        """Whether a resource is a ``loop:`` Harness, folded into each Agent that names it.

        Such a Harness is never pushed and is no Agent's dependency.

        Returns:
            True for a ``loop:`` Harness.
        """
        if ref.kind != HARNESS.name:
            return False
        path = self.project.manifest_path(ref)
        try:
            return path.is_file() and read_yaml_mapping(path).get("loop") is not None
        except ValueError:
            return False

    def dependency_order(self, roots: Iterable[ResourceRef]) -> list[ResourceRef]:
        """Return ``roots`` and everything they depend on, dependencies first.

        Unresolved references and cycles are reported before any code is
        imported or anything is uploaded.

        Raises:
            ProjectError: Listing unresolved references or the first cycle.
        """
        ordered: list[ResourceRef] = []
        done: set[ResourceRef] = set()
        missing: list[str] = []

        def visit(
            ref: ResourceRef, path: tuple[ResourceRef, ...], parent: ResourceRef | None
        ) -> None:
            if ref in done:
                return
            if ref in path:
                cycle = " -> ".join(str(item) for item in (*path[path.index(ref) :], ref))
                raise ProjectError(f"Dependency cycle: {cycle}")
            if not self.project.manifest_path(ref).is_file():
                where = f"{parent} references " if parent else ""
                missing.append(f"{where}{ref}, which is not in {ref.info.directory}/")
                done.add(ref)
                return
            for dependency in self.dependencies(ref):
                visit(dependency, (*path, ref), ref)
            done.add(ref)
            if not self.folded(ref):
                ordered.append(ref)

        for root in roots:
            visit(root, (), None)
        if missing:
            raise ProjectError(
                "Some dependencies are not in this project. Create them with "
                "`plural <kind> init <name>` or restore them with `plural <kind> pull <name>`.",
                missing,
            )
        return ordered


def declared_dependencies(kind: str, payload: Mapping[str, Any]) -> tuple[ResourceRef, ...]:
    """Resource references named by one raw manifest.

    Returns:
        Direct dependencies in manifest order.
    """
    refs: list[ResourceRef] = []
    if kind == TASK.name:
        if isinstance(payload.get("environment"), str):
            refs.append(ResourceRef(ENVIRONMENT.name, payload["environment"]))
        refs.extend(
            ResourceRef(VERIFIER.name, name)
            for name in payload.get("verifiers") or ()
            if isinstance(name, str)
        )
    elif kind == AGENT.name:
        harness = payload.get("harness")
        if isinstance(harness, str) and not _is_builtin_harness(harness):
            refs.append(ResourceRef(HARNESS.name, harness))
    elif kind == BENCHMARK.name:
        refs.extend(
            ResourceRef(TASK.name, name)
            for name in payload.get("tasks") or ()
            if isinstance(name, str)
        )
        refs.extend(
            ResourceRef(VERIFIER.name, name)
            for name in payload.get("verifiers") or ()
            if isinstance(name, str)
        )
        refs.extend(
            ResourceRef(AGENT.name, str(item).partition("@")[0])
            for item in payload.get("opponents") or ()
            if isinstance(item, str) and item
        )
    return tuple(dict.fromkeys(refs))


def load_harness_directory(root: Path, *, name: str | None = None) -> Harness:
    """Load a Harness package directory that holds ``harness.yaml``.

    Returns:
        The configured Harness instance, bound to its source directory.

    Raises:
        ProjectError: When the package is invalid.
    """
    problems: list[str] = []
    harness = _build_harness(root, problems, expected_name=name)
    if isinstance(harness, LoopHarness):
        problems.append("a Harness package holds code; loop: is for a project's harnesses/")
    if not isinstance(harness, Harness) or problems:
        raise ProjectError(f"Harness package {root} is not valid", problems)
    return harness


def scaffold_problems(directory: Path, project_root: Path) -> list[str]:
    """Report every unfinished ``PLURAL-TODO`` marker left by a template.

    Returns:
        One ``path:line: note`` entry per marker.
    """
    problems = []
    for path in sorted(_package_files(directory)):
        if path.suffix not in _TEXT_SUFFIXES:
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for number, line in enumerate(lines, start=1):
            if SCAFFOLD_MARKER in line:
                note = line.split(SCAFFOLD_MARKER, 1)[1].lstrip(":- ").strip(" #->")
                location = f"{_display(path, project_root)}:{number}"
                problems.append(f"{location}: {note or 'replace this'}")
    return problems


def _load_environment(workspace: Workspace, ref: ResourceRef, directory: Path) -> LocalResource:
    problems, payload = _begin(workspace, ref, directory)
    manifest = _parse(EnvironmentManifest, payload, problems)
    environment: Environment | None = None
    if manifest is not None:
        _check_identity(manifest.name, ref, problems)
        environment = _build_environment(manifest, directory, workspace.project.root, problems)
    return _finish(workspace, ref, directory, environment, (), problems)


def _build_environment(
    manifest: EnvironmentManifest, directory: Path, project_root: Path, problems: list[str]
) -> Environment | None:
    readme = ""
    if manifest.readme:
        readme_path = _inside(directory, manifest.readme, "readme", problems)
        if readme_path is not None and readme_path.is_file():
            readme = readme_path.read_text(encoding="utf-8")
        elif readme_path is not None:
            problems.append(f"readme: {manifest.readme} does not exist")
    resources: list[EnvironmentResource] = []
    for index, item in enumerate(manifest.resources):
        resource = EnvironmentResource(item) if isinstance(item, str) else item
        if resource.path and resource.delivery == "source":
            target = _inside(directory, resource.path, f"resources.{index}", problems)
            if target is not None and not target.exists():
                problems.append(f"resources.{index}: {resource.path} does not exist")
        resources.append(resource)
    try:
        runtime = runtime_from_manifest(manifest.runtime)
    except (TypeError, ValueError) as exc:
        problems.append(f"runtime: {_first_line(exc)}")
        return None
    environment_cls: type[Environment] = Environment
    apps: list[App[Any]] = []
    if manifest.python:
        target = _import_reference(directory, manifest.python, "python", problems)
        if target is None:
            return None
        if inspect.isclass(target) and issubclass(target, App):
            try:
                apps.append(target())
            except (TypeError, ValueError) as exc:
                problems.append(f"python: {manifest.python}: {_first_line(exc)}")
                return None
        elif inspect.isclass(target) and issubclass(target, Environment):
            environment_cls = target
        else:
            problems.append(
                f"python: {manifest.python} is not an App or Environment subclass. Point it "
                "at an App class, or at an Environment subclass and list its apps."
            )
            return None
    for index, spec in enumerate(manifest.apps):
        app = _build_app(spec, directory, f"apps.{index}", problems)
        if app is not None:
            apps.append(app)
    if problems:
        return None
    environment: Environment | None = None
    try:
        environment = environment_cls(
            apps=apps,
            name=manifest.name,
            version=manifest.version,
            description=manifest.description,
            overview=manifest.overview,
            readme=readme,
            resources=resources,
            runtime=runtime,
            guardrails=manifest.guardrails,
            harness_policy=manifest.harness_policy,
            limits=manifest.limits,
            party=manifest.party,
            clock=manifest.clock,
            wake=manifest.wake,
            horizon=manifest.horizon,
            autonomous=manifest.autonomous,
            allow_finish=manifest.allow_finish,
            checkpoint_every=manifest.checkpoint_every,
            metadata=manifest.metadata,
            source=directory,
        )
        definition = environment.definition()
        if apps and not definition.actions:
            problems.append(
                f"{_display(directory / 'environment.yaml', project_root)}: the Environment's "
                "Apps offer no actions. Add an @action method, or connect a system with tools."
            )
    except (TypeError, ValueError, RuntimeError) as exc:
        problems.append(f"{_display(directory, project_root)}: {_first_line(exc)}")
        return None
    finally:
        if environment is not None:
            environment.close()
    return environment


def _build_app(
    spec: AppManifest, directory: Path, field: str, problems: list[str]
) -> App[Any] | None:
    try:
        if spec.python:
            target = _import_reference(directory, spec.python, f"{field}.python", problems)
            if target is None:
                return None
            if not (inspect.isclass(target) and issubclass(target, App)):
                problems.append(f"{field}.python: {spec.python} is not an App subclass")
                return None
            settings = dict(spec.config)
            if spec.name:
                settings["name"] = spec.name
            return target(**settings)
        factory = getattr(App, spec.kind)
        settings = dict(getattr(spec, spec.kind) or {})
        return cast(App[Any], factory(spec.name, **settings))
    except (TypeError, ValueError, RuntimeError) as exc:
        problems.append(f"{field}: {_first_line(exc)}")
        return None


def runtime_from_manifest(spec: Mapping[str, Any] | str) -> EnvironmentRuntime:
    """Build a Runtime from its preset keyword arguments.

    ``provider`` selects ``Runtime.docker()``, ``Runtime.local()``, or
    ``Runtime.daytona()``, so a manifest states only what differs from the
    preset. Another catalog provider, such as ``modal``, takes its catalog
    settings as flat keys (``gpu: A10G``). Other providers take the full
    ``EnvironmentRuntime`` fields.

    A bare string, or a mapping with only ``ref``, names a project Runtime
    without copying its settings; run `plural runtime use` to copy them.

    Returns:
        The validated Runtime.

    Raises:
        ValueError: When the settings are invalid for the provider.
    """
    if isinstance(spec, str):
        spec = {"ref": spec}
    payload = network_fields(dict(spec))
    if "provider" not in payload and set(payload) <= {"ref", "variables"} and payload.get("ref"):
        raise ValueError(
            f"runtime names project Runtime {payload['ref']!r} but not its settings. "
            f"Run `plural runtime use {payload['ref']}` to copy them into environment.yaml."
        )
    provider = str(payload.pop("provider", "docker"))
    catalog = runtime_provider(provider)
    if (
        catalog is not None
        and set(payload)
        <= {"ref", "variables", "placement", *(item.key for item in catalog.fields)}
        and None not in payload.values()
    ):
        ref = payload.pop("ref", None)
        variables = tuple(
            RuntimeVariable.model_validate(item) for item in payload.pop("variables", ()) or ()
        )
        placement = payload.pop("placement", None) or {}
        try:
            return runtime_from_settings(
                provider, {**placement, **payload}, ref=ref, variables=variables
            )
        except RuntimeSettingsError as exc:
            raise ValueError(f"runtime: {exc}") from exc
    presets: dict[str, Callable[..., EnvironmentRuntime]] = {
        "docker": EnvironmentRuntime.docker,
        "local": EnvironmentRuntime.local,
        "daytona": EnvironmentRuntime.daytona,
    }
    if provider in presets and "targets" not in payload:
        return presets[provider](**payload)
    return EnvironmentRuntime.model_validate({"provider": provider, **payload})


def _load_verifier(workspace: Workspace, ref: ResourceRef, directory: Path) -> LocalResource:
    problems, payload = _begin(workspace, ref, directory)
    verifier = None
    if payload:
        _check_identity(str(payload.get("name") or ""), ref, problems)
        verifier = _build_verifier(payload, directory, workspace.catalog, problems)
    return _finish(workspace, ref, directory, verifier, (), problems)


def _build_verifier(
    payload: dict[str, Any], directory: Path, catalog: ModelCatalog, problems: list[str]
) -> Verifier | None:
    prepared = dict(payload)
    if "type" not in prepared and "kind" not in prepared:
        problems.append("type: is required: code (a program grades), judge (a model), or human")
        return None
    run = prepared.get("run")
    if isinstance(run, str) and run.endswith(".py") and " " not in run and ":" not in run:
        prepared["run"] = f"{run}:check"
    bound = False
    measure = prepared.get("measure")
    if isinstance(measure, dict) and isinstance(measure.get("python"), str):
        if "every" in measure:
            if prepared.get("measure_every") is not None:
                problems.append("measure: give its period once, as measure.every or measure_every")
                return None
            prepared["measure_every"] = measure["every"]
        prepared["measure"] = measure["python"]
    for hook in ("run", "reward", "hindsight", "measure"):
        reference = prepared.get(hook)
        if not (isinstance(reference, str) and _looks_like_reference(reference)):
            continue
        function = _import_reference(directory, reference, hook, problems)
        if function is None:
            return None
        if not callable(function):
            problems.append(f"{hook}: {reference} is not a function")
            return None
        prepared[hook] = function
        bound = True
    try:
        verifier = _VERIFIER_ADAPTER.validate_python(prepared, context={"catalog": catalog})
    except ValidationError as exc:
        problems.extend(validation_problems(exc))
        return None
    if bound and isinstance(verifier, CodeVerifier):
        verifier.bind_source(source_digest(directory), directory)
    return verifier


def _load_harness(workspace: Workspace, ref: ResourceRef, directory: Path) -> LocalResource:
    problems, payload = _begin(workspace, ref, directory)
    harness = None
    if _is_builtin_harness(ref.name):
        problems.append(
            f"{ref.name!r} is a built-in Harness. Use `harness: {ref.name}` in an agent.yaml "
            "directly, or give this Harness another name."
        )
    elif payload:
        harness = _build_harness(directory, problems, expected_name=ref.name, payload=payload)
    return _finish(workspace, ref, directory, harness, (), problems)


def _loop_harness(manifest: HarnessManifest, problems: list[str]) -> LoopHarness | None:
    """A ``loop:`` Harness, its options checked as an Agent would check them.

    Returns:
        The Harness, or ``None`` with its problems added.
    """
    assert manifest.loop is not None
    harness = LoopHarness(
        name=manifest.name,
        version=manifest.version,
        description=manifest.description,
        loop=manifest.loop,
        options=manifest.loop_options(),
    )
    try:
        harness.check()
    except ValueError as exc:
        problems.append(str(exc))
        return None
    return harness


def _build_harness(
    directory: Path,
    problems: list[str],
    *,
    expected_name: str | None,
    payload: dict[str, Any] | None = None,
) -> Harness | LoopHarness | None:
    if payload is None:
        try:
            payload = read_yaml_mapping(directory / HARNESS.manifest)
        except (OSError, ValueError) as exc:
            problems.append(str(exc))
            return None
    manifest = _parse(HarnessManifest, payload, problems)
    if manifest is None:
        return None
    if expected_name is not None and manifest.name != expected_name:
        problems.append(f"name: {manifest.name!r} must match its directory name {expected_name!r}")
    if manifest.loop is not None:
        return _loop_harness(manifest, problems)
    assert manifest.python is not None
    cls = _import_reference(directory, manifest.python, "python", problems)
    if cls is None:
        return None
    if not (inspect.isclass(cls) and issubclass(cls, Harness)) or cls is Harness:
        problems.append(f"python: {manifest.python} is not a Harness subclass")
        return None
    readme = ""
    if manifest.readme:
        readme_path = _inside(directory, manifest.readme, "readme", problems)
        if readme_path is None:
            return None
        if readme_path.is_file():
            readme = readme_path.read_text(encoding="utf-8")
        elif "readme" in manifest.model_fields_set:
            problems.append(f"readme: {manifest.readme} does not exist")
            return None
    source, object_path = _split_reference(directory, manifest.python)
    # Each load imports a fresh module, so identity set here belongs to this load only.
    cls.name = manifest.name
    cls.version = manifest.version
    cls.description = manifest.description
    if readme:
        cls.readme = readme
    if manifest.tools:
        declared = tuple(manifest.tools)
        cls.tools = classmethod(lambda _cls: declared)  # type: ignore[method-assign,assignment]
    if manifest.supports_resume:
        cls.supports_resume = True
    if manifest.context_strategies is not None:
        strategies = tuple(manifest.context_strategies)
        cls.context_strategies = classmethod(lambda _cls: strategies)  # type: ignore[method-assign,assignment]
    cls._bound_python_source = source
    cls._bound_python_object = object_path
    try:
        harness = cls(config=manifest.config)
        harness._bind_source(directory)
        harness._package()
    except (TypeError, ValueError) as exc:
        problems.append(f"python: {_first_line(exc)}")
        return None
    return harness


def _load_task(workspace: Workspace, ref: ResourceRef, directory: Path) -> LocalResource:
    problems, payload = _begin(workspace, ref, directory)
    manifest = _parse(TaskManifest, payload, problems, hints=_TASK_HINTS)
    dependencies = declared_dependencies(TASK.name, payload)
    task = None
    if manifest is not None:
        _check_identity(manifest.name, ref, problems)
        instructions = _read_instructions(directory, manifest.instructions, problems)
        resources = _task_resources(directory, manifest.resources, problems)
        environment = _dependency(workspace, ResourceRef(ENVIRONMENT.name, manifest.environment))
        verifiers = [
            _dependency(workspace, ResourceRef(VERIFIER.name, name)) for name in manifest.verifiers
        ]
        for item in (environment, *verifiers):
            if isinstance(item, str):
                problems.append(item)
        if len(set(manifest.verifiers)) != len(manifest.verifiers):
            problems.append("verifiers: each Verifier may be listed once")
        checkpoint: Any = None
        bundle: Path | None = None
        if manifest.from_checkpoint is not None:
            from plural.project.forks import resolve_from_checkpoint

            try:
                checkpoint, bundle = resolve_from_checkpoint(workspace, manifest.from_checkpoint)
            except ProjectError as exc:
                problems.append(f"from_checkpoint: {_first_line(exc)}")
        if instructions and not problems:
            assert isinstance(environment, LocalResource)
            try:
                task = Task.model_validate(
                    {
                        "name": manifest.name,
                        "title": manifest.title,
                        "version": manifest.version,
                        "instructions": instructions,
                        "goals": manifest.goals,
                        "info": manifest.info,
                        "metadata": manifest.metadata,
                        "environment": environment.value,
                        "verifiers": tuple(
                            item.value for item in verifiers if isinstance(item, LocalResource)
                        ),
                        "resources": resources,
                        "initial_state": manifest.initial_state,
                        "expected": manifest.expected,
                        "seat_instructions": manifest.seat_instructions,
                        "party_size": manifest.party_size,
                        "competitive": manifest.competitive,
                        "from_checkpoint": manifest.from_checkpoint,
                        "checkpoint": checkpoint,
                        "checkpoint_bundle": str(bundle) if bundle is not None else None,
                    },
                    context={"catalog": workspace.catalog},
                )
                if task.verifiers:
                    task.definition()
            except ValidationError as exc:
                problems.extend(validation_problems(exc))
            except (TypeError, ValueError) as exc:
                problems.append(_first_line(exc))
    return _finish(workspace, ref, directory, task, dependencies, problems)


_TASK_HINTS = {
    "environment": (
        "environment: is required. Name the one Environment this Task runs in, "
        "for example `environment: support-desk` (create one with `plural env init <name>`)"
    ),
}


def _read_instructions(directory: Path, reference: str, problems: list[str]) -> str:
    path = _inside(directory, reference, "instructions", problems)
    if path is None:
        return ""
    if not path.is_file():
        problems.append(f"instructions: {reference} does not exist")
        return ""
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        problems.append(f"instructions: {reference} must be UTF-8 text")
        return ""
    if not text.strip():
        problems.append(f"instructions: {reference} is empty. Write what the Agent must do.")
    return text


def _task_resources(
    directory: Path, entries: list[str], problems: list[str]
) -> list[dict[str, Any]]:
    resources: list[dict[str, Any]] = []
    total = 0
    for index, entry in enumerate(entries):
        target = _inside(directory, entry, f"resources.{index}", problems)
        if target is None:
            continue
        if not target.exists():
            if entry != "resources":
                problems.append(f"resources.{index}: {entry} does not exist")
            continue
        files = sorted(_package_files(target)) if target.is_dir() else [target]
        for source in files:
            relative = source.relative_to(directory).as_posix()
            size = source.stat().st_size
            if size > MAX_BLOB_BYTES:
                problems.append(f"resources: {relative} is larger than 16 MiB")
                continue
            total += size
            data = source.read_bytes()
            try:
                content: str | None = data.decode("utf-8")
            except UnicodeDecodeError:
                content = None
            item: dict[str, Any] = {"kind": "file", "name": relative, "path": relative}
            if content is not None and len(content) <= MAX_INLINE_CHARACTERS:
                guessed, _ = mimetypes.guess_type(source.name)
                item.update(
                    content_type=guessed or "text/plain", delivery="inline", content=content
                )
            else:
                item.update(
                    content_type=content_type_for(source.name, text=content is not None),
                    delivery="blob",
                    digest=store_blob(data),
                )
            resources.append(item)
    if total > MAX_TASK_FILE_BYTES:
        problems.append("resources: a Task's files may total at most 256 MiB")
    return resources


def _load_agent(workspace: Workspace, ref: ResourceRef, directory: Path) -> LocalResource:
    problems, payload = _begin(workspace, ref, directory)
    dependencies = declared_dependencies(AGENT.name, payload)
    agent = None
    if payload:
        _check_identity(str(payload.get("name") or ""), ref, problems)
        prepared = dict(payload)
        title = prepared.get("title")
        if title is not None and not (isinstance(title, str) and title.strip()):
            problems.append("title: must be a non-empty display name")
        harness = prepared.get("harness")
        if dependencies:
            loaded = _dependency(workspace, dependencies[0])
            if isinstance(loaded, str):
                problems.append(loaded)
            elif isinstance(loaded.value, LoopHarness):
                # Folded into the Agent, which then depends on nothing.
                prepared.update(loaded.value.agent_fields(prepared.get("harness_config")))
                dependencies = ()
            else:
                prepared["harness"] = loaded.value
        elif harness is not None and not isinstance(harness, str):
            problems.append("harness: must be a Harness name")
        if not problems:
            try:
                agent = Agent.model_validate(
                    prepared, context={"catalog": workspace.catalog, "root": directory}
                )
            except ValidationError as exc:
                problems.extend(validation_problems(exc))
    return _finish(workspace, ref, directory, agent, dependencies, problems)


def _load_benchmark(workspace: Workspace, ref: ResourceRef, directory: Path) -> LocalResource:
    problems, payload = _begin(workspace, ref, directory)
    manifest = _parse(BenchmarkManifest, payload, problems)
    dependencies = declared_dependencies(BENCHMARK.name, payload)
    benchmark = None
    if manifest is not None:
        _check_identity(manifest.name, ref, problems)
        # While PLURAL-TODO markers remain these are the places they point at, and
        # the markers already keep the Benchmark from being pushed or recorded.
        drafted = bool(scaffold_problems(directory, workspace.project.root))
        if not drafted and not (directory / "README.md").is_file():
            problems.append("README.md is missing. Explain what this Benchmark measures.")
        if not drafted and not manifest.purpose.strip():
            problems.append("purpose: state the motivation: what this Benchmark measures and why")
        ranks_on_score = manifest.primary_metric == "score"
        if not drafted and ranks_on_score and not manifest.scoring.description.strip():
            problems.append(
                "scoring.description: describe what a score means, for example "
                "'Share of tickets resolved according to policy'"
            )
        if not manifest.tasks:
            problems.append(
                f"tasks: this Benchmark has no Tasks yet. Add one with "
                f"`plural benchmark add <task-name> --benchmark {ref.name}`"
            )
        if len(set(manifest.tasks)) != len(manifest.tasks):
            problems.append("tasks: each Task may be listed once")
        tasks = [_dependency(workspace, ResourceRef(TASK.name, name)) for name in manifest.tasks]
        problems.extend(item for item in tasks if isinstance(item, str))
        loaded = [item for item in tasks if isinstance(item, LocalResource)]
        if len(set(manifest.verifiers)) != len(manifest.verifiers):
            problems.append("verifiers: each Verifier may be listed once")
        graders = [
            _dependency(workspace, ResourceRef(VERIFIER.name, name)) for name in manifest.verifiers
        ]
        problems.extend(f"verifiers: {item}" for item in graders if isinstance(item, str))
        for item in manifest.opponents:
            name, _, version = item.partition("@")
            opponent = _dependency(workspace, ResourceRef(AGENT.name, name))
            if isinstance(opponent, str):
                problems.append(f"opponents: {opponent}")
            elif version and opponent.value.version != version:
                problems.append(
                    f"opponents: {item} is at version {opponent.value.version} in this project"
                )
        for name in manifest.live.roster if manifest.live is not None else ():
            entry = _dependency(workspace, ResourceRef(AGENT.name, name))
            if isinstance(entry, str):
                problems.append(f"live.roster: {entry}")
        if not problems:
            try:
                benchmark = Benchmark.model_validate(
                    {
                        "name": manifest.name,
                        "title": manifest.title,
                        "version": manifest.version,
                        "description": manifest.description,
                        "metadata": manifest.metadata,
                        "primary_metric": manifest.primary_metric,
                        "heldout": tuple(manifest.heldout),
                        "tasks": tuple(item.value for item in loaded),
                        "verifiers": tuple(
                            item.value for item in graders if isinstance(item, LocalResource)
                        ),
                        **{field: getattr(manifest, field) for field in RELEASE_FIELDS},
                    }
                )
            except ValidationError as exc:
                problems.extend(validation_problems(exc))
    return _finish(workspace, ref, directory, benchmark, dependencies, problems)


def _begin(
    workspace: Workspace, ref: ResourceRef, directory: Path
) -> tuple[list[str], dict[str, Any]]:
    problems: list[str] = []
    try:
        payload = read_yaml_mapping(directory / ref.info.manifest)
    except ValueError as exc:
        problems.insert(0, str(exc))
        payload = {}
    return problems, payload


def _finish(
    workspace: Workspace,
    ref: ResourceRef,
    directory: Path,
    value: Any,
    dependencies: tuple[ResourceRef, ...],
    problems: list[str],
) -> LocalResource:
    if problems or value is None:
        manifest = _display(directory / ref.info.manifest, workspace.project.root)
        raise ProjectError(
            f"{ref.info.label} {ref.name!r} is not valid ({manifest}).",
            problems or ["the manifest is empty"],
        )
    return LocalResource(ref=ref, directory=directory, value=value, dependencies=dependencies)


def _dependency(workspace: Workspace, ref: ResourceRef) -> LocalResource | str:
    try:
        return workspace.load(ref)
    except ProjectError as exc:
        if not workspace.project.manifest_path(ref).is_file():
            return (
                f"{ref.kind} {ref.name!r} is not in {ref.info.directory}/. Create it with "
                f"`plural {ref.info.cli} init {ref.name}` or restore it with "
                f"`plural {ref.info.cli} pull {ref.name}`."
            )
        problems = exc.problems or [exc.message]
        details = "".join("\n    - " + item.replace("\n", "\n    ") for item in problems)
        return f"depends on {ref.kind} {ref.name!r}, which is not valid:{details}"


def _parse(
    model: type[Any],
    payload: dict[str, Any],
    problems: list[str],
    *,
    hints: Mapping[str, str] | None = None,
) -> Any:
    if not payload:
        return None
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        for error, line in zip(exc.errors(), validation_problems(exc), strict=True):
            field = str(error["loc"][0]) if error.get("loc") else ""
            problems.append((hints or {}).get(field, line))
        return None


def _check_identity(name: str, ref: ResourceRef, problems: list[str]) -> None:
    if name != ref.name:
        problems.append(f"name: {name!r} must match its directory name {ref.name!r}")


def _looks_like_reference(value: str) -> bool:
    path, separator, obj = value.rpartition(":")
    return bool(separator and obj and path.endswith(".py") and " " not in path)


def _split_reference(directory: Path, reference: str) -> tuple[Path, str]:
    path, _, obj = reference.rpartition(":")
    return (directory / path).resolve(), obj


def _import_reference(directory: Path, reference: str, field: str, problems: list[str]) -> Any:
    if not _looks_like_reference(reference):
        problems.append(f"{field}: {reference!r} must look like file.py:Name")
        return None
    path, _, obj = reference.rpartition(":")
    source = _inside(directory, path, field, problems)
    if source is None:
        return None
    if not source.is_file():
        problems.append(f"{field}: {path} does not exist")
        return None
    module_name = f"_plural_resource_{uuid4().hex}"
    spec = importlib.util.spec_from_file_location(module_name, source)
    if spec is None or spec.loader is None:
        problems.append(f"{field}: cannot import {path}")
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    sys.path.insert(0, str(source.parent))
    try:
        spec.loader.exec_module(module)
        value: Any = module
        for part in obj.split("."):
            value = getattr(value, part)
    except AttributeError:
        problems.append(f"{field}: {path} does not define {obj}")
        return None
    except Exception as exc:  # noqa: BLE001 - user code may raise anything on import
        problems.append(f"{field}: importing {path} failed: {type(exc).__name__}: {exc}")
        return None
    finally:
        sys.path.remove(str(source.parent))
        sys.modules.pop(module_name, None)
    return value


def _inside(directory: Path, relative: str, field: str, problems: list[str]) -> Path | None:
    """Resolve a manifest path, which must stay inside its resource directory.

    A resource is pushed and pulled as its directory alone, so a path that
    escapes it would work locally and break everywhere else.

    Returns:
        The resolved path, or ``None`` after recording a problem.
    """
    target = (directory / relative).resolve()
    try:
        target.relative_to(directory.resolve())
    except ValueError:
        problems.append(f"{field}: {relative} must be inside {directory.name}/")
        return None
    return target


def _package_files(root: Path) -> Iterable[Path]:
    for path in root.rglob("*"):
        relative = path.relative_to(root).parts
        if (
            path.is_file()
            and not path.name.startswith(".")
            and not _IGNORED_PARTS.intersection(relative)
        ):
            yield path


def _display(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _first_line(exc: BaseException) -> str:
    text = str(exc).strip()
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return type(exc).__name__
    if lines[0].startswith("Cannot create") and len(lines) > 1:
        return " ".join(lines[1:])
    return " ".join(lines)


def _is_builtin_harness(name: str) -> bool:
    from plural.harness.builtins import BUILTIN_HARNESSES

    return name in BUILTIN_HARNESSES


def _missing_message(project: Project, ref: ResourceRef) -> str:
    local = project.names(ref.info)
    listing = f" Local {ref.info.directory}: {', '.join(local)}." if local else ""
    return (
        f"{ref.info.label} {ref.name!r} is not in {ref.info.directory}/ of project "
        f"{project.name!r}.{listing}\nCreate it with `plural {ref.info.cli} init {ref.name}`, "
        f"or restore it with `plural {ref.info.cli} pull {ref.name}`."
    )


_LOADERS: dict[str, Callable[[Workspace, ResourceRef, Path], LocalResource]] = {
    ENVIRONMENT.name: _load_environment,
    VERIFIER.name: _load_verifier,
    HARNESS.name: _load_harness,
    TASK.name: _load_task,
    AGENT.name: _load_agent,
    BENCHMARK.name: _load_benchmark,
}


__all__ = [
    "SCAFFOLD_MARKER",
    "LocalResource",
    "Workspace",
    "declared_dependencies",
    "load_harness_directory",
    "runtime_from_manifest",
    "scaffold_problems",
]
