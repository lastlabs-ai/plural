"""A push loses nothing: what the client sends rebuilds the same resource on the server.

The server rebuilds each pushed resource from the request body and hashes it, and
refuses the push when its hash differs from the client's. So a field the client leaves
out must be one the server fills back the same way: its default. In 0.44.1 the client
left out ``limits.max_seconds: null`` (no time limit), the server filled in the default,
600, and every live Environment failed to push.

These tests check that, for every resource of every example project, and again with
every field that can be null set to null where its default isn't, each value the body
leaves out equals its field's default.
"""

from __future__ import annotations

import types
import typing
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from pydantic.fields import FieldInfo

from plural import Client
from plural.project import Project, Workspace
from plural.project.sync import _api, _loop_only, _prepare, local_refs, plan_project_push

ROOT = Path(__file__).resolve().parents[2]
PROJECTS = sorted(path.parent for path in (ROOT / "examples").glob("*/project.yaml"))

# Fields a push sends outside the revision body: as the item's name and description, or
# replaced by the revision ids of the resources they name.
_SENT_ELSEWHERE = {"name", "description", "environment", "verifiers", "tasks", "harness"}


def _key(name: str, field: FieldInfo) -> str:
    return field.serialization_alias or field.alias or name


def _default(field: FieldInfo) -> Any:
    return field.get_default(call_default_factory=True)


def _same(left: Any, right: Any) -> bool:
    if isinstance(left, BaseModel) and isinstance(right, BaseModel):
        return left.model_dump(mode="json") == right.model_dump(mode="json")
    return bool(left == right)


def _losses(model: BaseModel, body: dict[str, Any], path: str, top: bool) -> list[str]:
    """Each field the body leaves out although it differs from the default."""
    problems = []
    for name, field in type(model).model_fields.items():
        if field.exclude or (top and name in _SENT_ELSEWHERE):
            continue
        key = _key(name, field)
        value = getattr(model, name)
        if key not in body:
            if not _same(value, _default(field)):
                problems.append(
                    f"{path}{key}: {value!r} is left out; the default is {_default(field)!r}"
                )
            continue
        sent = body[key]
        if isinstance(value, BaseModel) and isinstance(sent, dict):
            problems += _losses(value, sent, f"{path}{key}.", top=False)
        elif isinstance(value, (list, tuple)) and isinstance(sent, list):
            for index, (item, dumped) in enumerate(zip(value, sent, strict=False)):
                if isinstance(item, BaseModel) and isinstance(dumped, dict):
                    problems += _losses(item, dumped, f"{path}{key}[{index}].", top=False)
    return problems


def _nullable(field: FieldInfo) -> bool:
    annotation = field.annotation
    origin = typing.get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        return type(None) in typing.get_args(annotation)
    return False


def _with_meaningful_nulls(model: BaseModel) -> BaseModel:
    """``model`` with every field that may be null set to null where its default isn't."""
    update: dict[str, Any] = {}
    for name, field in type(model).model_fields.items():
        value = getattr(model, name)
        if _nullable(field) and _default(field) is not None and not field.exclude:
            update[name] = None
        elif isinstance(value, BaseModel):
            update[name] = _with_meaningful_nulls(value)
    changed = model.model_copy(update=update)
    # model_copy doesn't mark fields as set; a null is meaningful only when it was set.
    changed.__pydantic_fields_set__ |= set(update)
    return changed


def _bodies(project: Path, tmp_path: Path) -> list[tuple[str, BaseModel, Any]]:
    """Each resource's pushed value, and a function that builds its revision body."""
    space = Workspace(Project.at(project))
    client = Client(api_key="x", base_url="http://test/v1", project="p", trace_dir=tmp_path)
    found = []
    for ref in local_refs(space.project):
        if _loop_only(space, ref):
            continue
        resource = space.load(ref)
        prepared = _prepare(resource)
        ids = [f"revision-of-{dependency}" for dependency in resource.dependencies]
        api = _api(client, ref)
        references = prepared.references(ids)

        def body(value: Any, api: Any = api, references: Any = references) -> dict[str, Any]:
            return dict(api.revision_body(value, **references))

        found.append((str(ref), prepared.value, body))
    return found


@pytest.mark.parametrize("project", PROJECTS, ids=lambda path: path.name)
def test_every_pushed_resource_keeps_its_content(project: Path, tmp_path: Path) -> None:
    problems = []
    for ref, value, build in _bodies(project, tmp_path):
        body = build(value)
        problems += [f"{ref}: {item}" for item in _losses(value, body, "", top=True)]
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("project", PROJECTS, ids=lambda path: path.name)
def test_a_meaningful_null_survives_the_push(project: Path, tmp_path: Path) -> None:
    problems = []
    checked = 0
    for ref, value, build in _bodies(project, tmp_path):
        if not isinstance(value, BaseModel):
            continue
        nulled = _with_meaningful_nulls(value)
        body = build(nulled)
        problems += [f"{ref}: {item}" for item in _losses(nulled, body, "", top=True)]
        checked += 1
    assert checked
    assert not problems, "\n".join(problems)


def test_the_live_environment_that_broke_0_44_1_round_trips(tmp_path: Path) -> None:
    bodies = {
        ref: (value, build)
        for ref, value, build in _bodies(ROOT / "examples/live-trading", tmp_path)
    }
    value, build = bodies["environment/alpaca-live"]
    body = build(value)
    assert value.limits.max_seconds is None
    assert body["limits"]["max_seconds"] is None
    # The server rebuilds the Environment from the body, as pluralintel does.
    for meta in ("version", "parent_revision_id", "lineage"):
        body.pop(meta, None)
    rebuilt = type(value).model_validate(
        {**body, "name": value.name, "description": value.description, "version": value.version}
    )
    assert rebuilt.content_hash == value.content_hash


def test_a_harness_that_only_names_a_loop_is_never_pushed() -> None:
    # examples/drawings has two (loop: native); pushing one crashed in 0.44.2.
    space = Workspace(Project.at(ROOT / "examples/drawings"))
    plan = plan_project_push(space, None, None)
    pushed = {str(step.ref) for step in plan.steps}
    assert pushed and not any(ref.startswith("harness/") for ref in pushed)
