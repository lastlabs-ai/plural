"""The Task's files as a Harness with ``files: attach`` puts them in the first message.

Every model gets the same thing: each file as a file part, which the gateway
sends natively or converts, or, with ``pdf_as: images``, each PDF page as an
image rendered at ``dpi`` with the pinned PDFium build. A file of a kind no
model reads stays in the workspace and is named instead.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Mapping
from typing import Any

from plural.blobs import content_type_for
from plural.files import kind_of
from plural.harness.builtins import FileOptions
from plural.mcp import TASK_RESOURCES


def _part(name: str, media_type: str, data: bytes) -> dict[str, Any]:
    return {
        "type": "file",
        "name": name,
        "media_type": media_type,
        "sha256": hashlib.sha256(data).hexdigest(),
        "data": base64.b64encode(data).decode("ascii"),
    }


def task_files(files: Mapping[str, bytes]) -> dict[str, bytes]:
    """The Task's own files among everything staged, by their path in its folder.

    Returns:
        The files, by path.
    """
    prefix = f"{TASK_RESOURCES}/"
    return {
        path.removeprefix(prefix): data
        for path, data in sorted(files.items())
        if path.startswith(prefix)
    }


def page_images(data: bytes, dpi: int) -> list[bytes]:
    """Each page of a PDF as a PNG.

    Returns:
        The PNGs, in page order.
    """
    from plural.toolkits.pdf_viewer import png, renderer

    document = renderer().PdfDocument(data)
    try:
        return [
            png(document[index].render(scale=dpi / 72, rev_byteorder=True))
            for index in range(len(document))
        ]
    finally:
        document.close()


def attachments(
    files: Mapping[str, bytes], options: FileOptions
) -> tuple[list[dict[str, Any]], list[str]]:
    """What the first message carries.

    Args:
        files: The Task's own files, by path.
        options: The Harness's file options.

    Returns:
        The parts, and the files left out because no model reads their kind.
    """
    parts: list[dict[str, Any]] = []
    skipped: list[str] = []
    for name, data in sorted(files.items()):
        media_type = content_type_for(name, text=_is_text(data))
        kind = kind_of(media_type, name)
        if kind is None:
            skipped.append(name)
        elif kind == "pdf" and options.pdf_as == "images":
            pages = page_images(data, options.dpi)
            parts.extend(
                _part(f"{name} page {number} of {len(pages)}.png", "image/png", page)
                for number, page in enumerate(pages, start=1)
            )
        else:
            parts.append(_part(name, media_type, data))
    return parts, skipped


def unreadable(names: Mapping[str, bytes]) -> list[str]:
    """The files no model reads, which ``files: attach`` would leave out.

    Returns:
        Their paths.
    """
    return [
        name
        for name, data in sorted(names.items())
        if kind_of(content_type_for(name, text=_is_text(data)), name) is None
    ]


def _is_text(data: bytes) -> bool:
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


__all__ = ["attachments", "page_images", "task_files", "unreadable"]
