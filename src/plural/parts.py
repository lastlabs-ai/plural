"""Image and file parts in what an action or a Harness tool returns.

An observation carries them under ``parts``, each as ``{"type": "file",
"name", "media_type", "sha256", "data"}``. The Agent's view has the base64
``data``; every stored record (steps, the episode, traces and Checkpoints)
keeps only the ``sha256`` and writes the bytes once, to ``blobs/<sha256>``
beside it.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Iterable, Mapping
from typing import Any

from plural.blobs import MAX_BLOB_BYTES, has_blob, read_blob, store_blob
from plural.types import FileContent, ImageContent, TextContent

MAX_PARTS = 16
"""The most image and file parts one observation may carry."""

BLOBS = "blobs"
"""The folder, beside a stored record, that holds its parts' bytes by hash."""


def wire_part(part: FileContent | ImageContent) -> dict[str, Any]:
    """One part as an observation carries it.

    Returns:
        ``{"type": "file", "name", "media_type", "sha256", "data"}``.

    Raises:
        ValueError: The part isn't inline bytes, or is over the blob cap.
    """
    inline = part.inline()
    if inline is None:
        raise ValueError("an observation's file part must carry its bytes inline")
    media_type, data = inline
    raw = base64.b64decode(data)
    if len(raw) > MAX_BLOB_BYTES:
        raise ValueError(f"an observation's file part is over {MAX_BLOB_BYTES} bytes")
    name = part.name if isinstance(part, FileContent) else None
    return {
        "type": "file",
        "name": name,
        "media_type": media_type,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "data": data,
    }


def split(value: Iterable[Any]) -> tuple[str, list[dict[str, Any]]]:
    """Split a returned list into its text and its parts.

    Returns:
        The text items joined by blank lines, and the parts in wire form.

    Raises:
        ValueError: An item is neither text nor a part, or there are too many.
    """
    texts: list[str] = []
    parts: list[dict[str, Any]] = []
    for item in value:
        if isinstance(item, str):
            texts.append(item)
        elif isinstance(item, TextContent):
            texts.append(item.text)
        elif isinstance(item, (FileContent, ImageContent)):
            parts.append(wire_part(item))
        else:
            raise ValueError("a returned list may hold only text and file parts")
    if len(parts) > MAX_PARTS:
        raise ValueError(f"an observation may carry at most {MAX_PARTS} file parts")
    return "\n\n".join(texts), parts


def is_parts(value: Any) -> bool:
    """Whether an action's result is a part, or a list holding one.

    Returns:
        ``True`` when it carries a part.
    """
    if isinstance(value, (FileContent, ImageContent)):
        return True
    return isinstance(value, (list, tuple)) and any(
        isinstance(item, (FileContent, ImageContent)) for item in value
    )


def reported_parts(output: Any) -> list[dict[str, Any]] | None:
    """The parts a Harness reported with a tool's output, rehashed from their bytes.

    Returns:
        The parts in wire form, or ``None`` when the output carries none.

    Raises:
        ValueError: A part isn't inline bytes, or there are too many.
    """
    if not isinstance(output, Mapping) or not isinstance(output.get("parts"), list):
        return None
    parts = []
    for item in output["parts"]:
        if not isinstance(item, Mapping) or not isinstance(item.get("data"), str):
            raise ValueError("a reported file part must carry its bytes inline")
        part = FileContent(
            name=item.get("name"),
            media_type=item.get("media_type") or "application/octet-stream",
            data=item["data"],
        )
        parts.append(wire_part(part))
    if len(parts) > MAX_PARTS:
        raise ValueError(f"an observation may carry at most {MAX_PARTS} file parts")
    return parts


def parts_of(observation: Any) -> list[dict[str, Any]]:
    """The parts an observation carries, in wire form.

    Returns:
        The parts, possibly without their ``data``.
    """
    if not isinstance(observation, Mapping):
        return []
    raw = observation.get("parts")
    if not isinstance(raw, list):
        return []
    return [dict(item) for item in raw if isinstance(item, Mapping) and item.get("sha256")]


def stored(observation: Any) -> tuple[Any, dict[str, bytes]]:
    """An observation as a record keeps it: each part by hash, without its bytes.

    Returns:
        The observation with ``data`` dropped from every part, and the bytes
        it dropped, by hash.
    """
    parts = parts_of(observation)
    if not parts:
        return observation, {}
    found: dict[str, bytes] = {}
    kept = []
    for part in parts:
        data = part.get("data")
        if isinstance(data, str):
            found[str(part["sha256"])] = base64.b64decode(data)
        kept.append({key: value for key, value in part.items() if key != "data"})
    return {**observation, "parts": kept}, found


def restored(observation: Any) -> Any:
    """An observation with each part's bytes read back from the blob cache.

    A part whose bytes aren't there stays as its hash.

    Returns:
        The observation, with ``data`` filled in where the bytes were found.
    """
    parts = parts_of(observation)
    if not parts:
        return observation
    filled = []
    for part in parts:
        raw = None if "data" in part else _cached(str(part["sha256"]))
        if raw is not None:
            part = {**part, "data": base64.b64encode(raw).decode("ascii")}
        filled.append(dict(part))
    return {**observation, "parts": filled}


_REFERENCE = "plural-blob:sha256:"
_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


def chat_parts(parts: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Parts as chat content: an image as an image, any other file as a file part.

    A part with its bytes travels as a ``data:`` URL; one without, by hash, for
    :func:`restored_messages` to fill in.

    Returns:
        OpenAI-style content parts.
    """
    content: list[dict[str, Any]] = []
    for part in parts:
        media_type = str(part.get("media_type") or "application/octet-stream")
        data = part.get("data")
        url = (
            f"data:{media_type};base64,{data}"
            if isinstance(data, str)
            else _REFERENCE + str(part.get("sha256"))
        )
        if media_type in _IMAGE_TYPES:
            entry: dict[str, Any] = {"type": "image_url", "image_url": {"url": url}}
        else:
            name = str(part.get("name") or "file")
            entry = {"type": "file", "file": {"filename": name, "file_data": url}}
        if not isinstance(data, str):
            entry["media_type"] = media_type
        content.append(entry)
    return content


def _message_parts(message: Mapping[str, Any]) -> list[Any] | None:
    content = message.get("content")
    return content if isinstance(content, list) else None


def _part_url(part: Mapping[str, Any]) -> tuple[str, str] | None:
    """Where a chat content part keeps its URL.

    Returns:
        ``(field, url)``, or ``None`` for a part with no URL.
    """
    if part.get("type") == "image_url" and isinstance(part.get("image_url"), Mapping):
        return "image_url", str(part["image_url"].get("url") or "")
    if part.get("type") == "file" and isinstance(part.get("file"), Mapping):
        return "file", str(part["file"].get("file_data") or "")
    return None


def stored_messages(messages: Iterable[Any]) -> tuple[list[Any], dict[str, bytes]]:
    """Chat messages as a record keeps them: each inline image or file by hash.

    A part's ``data:`` URL becomes ``plural-blob:sha256:<hex>``, with its
    ``media_type`` kept beside it.

    Returns:
        The messages, and the bytes they dropped, by hash.
    """
    found: dict[str, bytes] = {}
    result: list[Any] = []
    for message in messages:
        content = _message_parts(message) if isinstance(message, Mapping) else None
        if content is None:
            result.append(message)
            continue
        kept = []
        for part in content:
            located = _part_url(part) if isinstance(part, Mapping) else None
            inline = (
                ImageContent(url=located[1]).inline()
                if located is not None and located[1].startswith("data:")
                else None
            )
            if located is None or inline is None:
                kept.append(part)
                continue
            raw = base64.b64decode(inline[1])
            digest = hashlib.sha256(raw).hexdigest()
            found[digest] = raw
            field, _ = located
            key = "url" if field == "image_url" else "file_data"
            kept.append(
                {
                    **part,
                    field: {**part[field], key: _REFERENCE + digest},
                    "media_type": inline[0],
                }
            )
        result.append({**message, "content": kept})
    return result, found


def restored_messages(messages: Iterable[Any]) -> list[Any]:
    """Chat messages with each part's bytes read back from the blob cache.

    Returns:
        The messages, each restorable ``plural-blob:`` part inline again.
    """
    result: list[Any] = []
    for message in messages:
        content = _message_parts(message) if isinstance(message, Mapping) else None
        if content is None:
            result.append(message)
            continue
        kept = []
        for part in content:
            located = _part_url(part) if isinstance(part, Mapping) else None
            raw = (
                _cached(located[1].removeprefix(_REFERENCE))
                if located is not None and located[1].startswith(_REFERENCE)
                else None
            )
            if located is None or raw is None:
                kept.append(part)
                continue
            field, _ = located
            key = "url" if field == "image_url" else "file_data"
            media_type = str(part.get("media_type") or "application/octet-stream")
            url = f"data:{media_type};base64,{base64.b64encode(raw).decode('ascii')}"
            entry = {name: value for name, value in part.items() if name != "media_type"}
            kept.append({**entry, field: {**part[field], key: url}})
        result.append({**message, "content": kept})
    return result


def keep(found: Mapping[str, bytes]) -> None:
    """Put bytes a record dropped into the local blob cache."""
    for raw in found.values():
        store_blob(raw)


def _cached(digest: str) -> bytes | None:
    reference = f"sha256:{digest}"
    try:
        return read_blob(reference) if has_blob(reference) else None
    except (OSError, ValueError):
        return None


__all__ = [
    "BLOBS",
    "chat_parts",
    "MAX_PARTS",
    "is_parts",
    "keep",
    "parts_of",
    "reported_parts",
    "restored",
    "restored_messages",
    "split",
    "stored",
    "stored_messages",
    "wire_part",
]
