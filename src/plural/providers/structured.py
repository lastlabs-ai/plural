"""Structured output support for hosts with no native ``response_format``.

OpenAI-compatible hosts take ``response_format`` directly. Anthropic and
Bedrock have no equivalent field, but both can force a named tool call whose
input schema *is* the requested schema. That constrains decoding the same way
and hands back a validated object, so the adapters force a tool and then unwrap
its input into message content. Callers asking for JSON get JSON and never
learn a tool was involved.

Gemini does have a native field, but it takes an OpenAPI 3.0 subset rather than
full JSON Schema, so its schema needs pruning first.

Examples:
    >>> from plural.providers.structured import STRUCTURED_TOOL_NAME
    >>> STRUCTURED_TOOL_NAME
    'json_response'
"""

from __future__ import annotations

from typing import Any

from plural.types import ChatRequest

STRUCTURED_TOOL_NAME = "json_response"
STRUCTURED_TOOL_DESCRIPTION = "Return the answer as a JSON object matching the schema."
JSON_ONLY_INSTRUCTION = (
    "Respond with a single JSON object and no other text, prose, or code fences."
)

# Gemini's responseSchema is an OpenAPI 3.0 subset and 400s on JSON Schema
# bookkeeping keys, so they are pruned rather than forwarded.
_GEMINI_KEYS = frozenset(
    {
        "type",
        "format",
        "title",
        "description",
        "nullable",
        "enum",
        "default",
        "example",
        "items",
        "minItems",
        "maxItems",
        "properties",
        "required",
        "minProperties",
        "maxProperties",
        "minLength",
        "maxLength",
        "pattern",
        "minimum",
        "maximum",
        "anyOf",
        "propertyOrdering",
    }
)
"""The JSON Schema keys Gemini's OpenAPI-subset Schema accepts; it refuses any other."""


def structured_schema(request: ChatRequest) -> dict[str, Any] | None:
    """Extract the JSON Schema a request wants the model to satisfy.

    Accepts both OpenAI's wrapper (``{"name": ..., "schema": {...}}``) and a
    bare schema, since callers supply both in practice.

    Args:
        request: Normalized chat request.

    Returns:
        The schema object, or ``None`` when the request did not ask for one.

    Examples:
        >>> from plural.types import Message, ResponseFormat
        >>> req = ChatRequest(
        ...     model="anthropic/claude-sonnet-4",
        ...     messages=[Message(role="user", content="hi")],
        ...     response_format=ResponseFormat(
        ...         type="json_schema",
        ...         json_schema={"name": "out", "schema": {"type": "object"}},
        ...     ),
        ... )
        >>> structured_schema(req)
        {'type': 'object'}
    """
    fmt = request.response_format
    if fmt is None or fmt.type != "json_schema":
        return None
    payload = fmt.json_schema or {}
    if not isinstance(payload, dict):
        return None
    schema = payload.get("schema", payload)
    if not isinstance(schema, dict) or not schema:
        return None
    return schema


def wants_json_object(request: ChatRequest) -> bool:
    """Whether the request asked for free-form JSON with no schema.

    Args:
        request: Normalized chat request.

    Returns:
        ``True`` for ``response_format={"type": "json_object"}``.
    """
    fmt = request.response_format
    return fmt is not None and fmt.type == "json_object"


def schema_tool_name(request: ChatRequest) -> str | None:
    """Name of the synthetic tool used to emulate structured output.

    Args:
        request: Normalized chat request.

    Returns:
        The tool name when emulation applies, otherwise ``None``. Emulation is
        skipped when the caller supplied real tools, because forcing ours would
        make theirs unreachable.
    """
    if structured_schema(request) is None:
        return None
    if request.tools:
        return None
    return STRUCTURED_TOOL_NAME


def gemini_schema(schema: dict[str, Any], defs: dict[str, Any] | None = None) -> dict[str, Any]:
    """Reduce a JSON Schema to the subset Gemini accepts, for tools and ``responseSchema``.

    Gemini refuses a request with any key outside its OpenAPI subset, such as
    ``additionalProperties`` or ``exclusiveMinimum``. References are inlined,
    exclusive bounds become inclusive ones, ``const`` becomes a one-value
    ``enum``, ``oneOf`` becomes ``anyOf``, and a lone ``allOf`` is merged in;
    anything else Gemini doesn't know is dropped.

    Args:
        schema: A JSON Schema object.
        defs: The root schema's ``$defs``, for resolving references.

    Returns:
        A copy Gemini accepts.

    Examples:
        >>> gemini_schema({"type": "object", "additionalProperties": False})
        {'type': 'object'}
        >>> gemini_schema({"type": "number", "exclusiveMinimum": 0})
        {'type': 'number', 'minimum': 0}
    """
    defs = {**(defs or {}), **dict(schema.get("$defs") or schema.get("definitions") or {})}
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.rsplit("/", 1)[-1] in defs:
        target = defs[ref.rsplit("/", 1)[-1]]
        merged = {**target, **{k: v for k, v in schema.items() if k != "$ref"}}
        return gemini_schema(merged, defs)
    source = dict(schema)
    parts = source.pop("allOf", None)
    if isinstance(parts, list) and len(parts) == 1 and isinstance(parts[0], dict):
        source = {**parts[0], **source}
    if "oneOf" in source and "anyOf" not in source:
        source["anyOf"] = source.pop("oneOf")
    if "const" in source and "enum" not in source:
        source["enum"] = [source["const"]]
    for exclusive, inclusive in (("exclusiveMinimum", "minimum"), ("exclusiveMaximum", "maximum")):
        bound = source.get(exclusive)
        if isinstance(bound, int | float) and not isinstance(bound, bool):
            source.setdefault(inclusive, bound)
    cleaned: dict[str, Any] = {}
    for key, value in source.items():
        if key not in _GEMINI_KEYS:
            continue
        if key == "properties" and isinstance(value, dict):
            cleaned[key] = {
                name: gemini_schema(sub, defs) if isinstance(sub, dict) else sub
                for name, sub in value.items()
            }
        elif key == "items" and isinstance(value, dict):
            cleaned[key] = gemini_schema(value, defs)
        elif key == "anyOf" and isinstance(value, list):
            cleaned[key] = [
                gemini_schema(sub, defs) if isinstance(sub, dict) else sub for sub in value
            ]
        else:
            cleaned[key] = value
    return cleaned
