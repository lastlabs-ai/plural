"""``pdf_viewer``: a stateful viewer over a PDF in the workspace.

The Agent opens a file, moves between pages, zooms and pans, searches the
text layer, and takes a ``screenshot`` of what is on screen, which it sees as
an image. Pages render with exactly the PDFium build pinned in the ``files``
extra, so the same view always gives the same pixels.

The native loop runs one call at a time with ``python -m
plural.toolkits.pdf_viewer call TOOL`` (arguments on stdin, state in a file);
vendor Harnesses reach it over MCP with ``python -m plural.toolkits.pdf_viewer
mcp``. Each call answers ``{"text", "parts"}``, or ``{"error"}``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
import sys
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

RENDERER = "5.15.2"
"""The pypdfium2 release screenshots are rendered with; any other is refused."""

VIEWPORT = (1024, 768)
"""The screen, in pixels."""
MAX_ZOOM = 16.0
MAX_HITS = 50
STATE_VARIABLE = "PLURAL_TOOLKIT_STATE"
"""The folder the native loop keeps each tool kit's state in, between calls."""
ROOT_VARIABLE = "PLURAL_TOOLKIT_ROOT"
_HIDDEN = (".plural", ".apphost-")

TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "open",
        "description": "Open a PDF in the viewer, at its first page or the one given.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "page": {"type": "integer"}},
            "required": ["path"],
        },
    },
    {
        "name": "go_to_page",
        "description": "Show another page of the open PDF, zoomed out to the whole page.",
        "parameters": {
            "type": "object",
            "properties": {"page": {"type": "integer"}},
            "required": ["page"],
        },
    },
    {
        "name": "zoom",
        "description": (
            "Zoom to a level, where 1 shows the whole page and 4 shows a quarter of its "
            "width. x and y, from 0 to 1 across and down the page, centre the view."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "level": {"type": "number"},
                "x": {"type": "number"},
                "y": {"type": "number"},
            },
            "required": ["level"],
        },
    },
    {
        "name": "pan",
        "description": (
            "Move the view by a share of the screen: dx 0.5 moves half a screen right, "
            "dy -1 a whole screen up."
        ),
        "parameters": {
            "type": "object",
            "properties": {"dx": {"type": "number"}, "dy": {"type": "number"}},
        },
    },
    {
        "name": "search",
        "description": (
            "Find text in the open PDF. Each hit has its page and its box, with x, y, "
            "width and height from 0 to 1 across and down the page."
        ),
        "parameters": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
    {
        "name": "screenshot",
        "description": "See what is on screen now, as an image.",
        "parameters": {"type": "object", "properties": {}},
    },
)


class ViewerError(ValueError):
    """A call the viewer can't carry out; the Agent sees the message."""


@dataclass
class View:
    """What is on screen: the file, the page, the zoom, and the view's centre."""

    path: str = ""
    page: int = 1
    pages: int = 0
    zoom: float = 1.0
    x: float = 0.5
    y: float = 0.5


def renderer() -> Any:
    """pypdfium2, once it is the pinned release.

    Returns:
        The module.

    Raises:
        ViewerError: It is missing, or another release.
    """
    try:
        import pypdfium2
        import pypdfium2.version
    except ImportError:
        raise ViewerError(
            f"pdf_viewer needs pypdfium2 {RENDERER}: install plural[files]."
        ) from None
    found = str(pypdfium2.version.PYPDFIUM_INFO)
    if found != RENDERER:
        raise ViewerError(f"pdf_viewer renders with pypdfium2 {RENDERER}; found {found}.")
    return pypdfium2


class Viewer:
    """The viewer's tools over one workspace."""

    def __init__(self, root: Path, cwd: Path, view: View | None = None) -> None:
        self.root = root.resolve()
        self.cwd = cwd.resolve()
        self.view = view or View()

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Run one tool.

        Returns:
            ``{"text", "parts"}``.

        Raises:
            ViewerError: The tool is unknown or the call can't be carried out.
        """
        handler = (
            getattr(self, f"_{name}", None) if name in {item["name"] for item in TOOLS} else None
        )
        if handler is None:
            raise ViewerError(f"pdf_viewer has no tool {name!r}")
        result: dict[str, Any] = handler(arguments)
        return result

    def _file(self) -> Path:
        if not self.view.path:
            raise ViewerError("Open a PDF first.")
        return self._resolve(self.view.path)

    def _resolve(self, raw: str) -> Path:
        path = (self.cwd / raw).resolve()
        if path != self.root and not path.is_relative_to(self.root):
            raise ViewerError(f"{raw} is outside the workspace")
        if any(part.startswith(_HIDDEN) for part in path.relative_to(self.root).parts):
            raise ViewerError(f"{raw} is not readable")
        if not path.is_file():
            raise ViewerError(f"There is no file {raw}.")
        return path

    def _document(self) -> Any:
        return renderer().PdfDocument(str(self._file()))

    def _where(self) -> str:
        view = self.view
        return (
            f"{view.path}, page {view.page} of {view.pages}, zoom {view.zoom:g}, "
            f"centred at x {view.x:.2f}, y {view.y:.2f}."
        )

    def _open(self, arguments: dict[str, Any]) -> dict[str, Any]:
        raw = arguments.get("path")
        if not isinstance(raw, str) or not raw:
            raise ViewerError("path is required")
        path = self._resolve(raw)
        try:
            document = renderer().PdfDocument(str(path))
        except ViewerError:
            raise
        except Exception as exc:  # noqa: BLE001 - PDFium raises its own errors for bad files
            raise ViewerError(f"{raw} is not a readable PDF: {exc}") from None
        pages = len(document)
        document.close()
        self.view = View(path=raw, pages=pages)
        return self._go_to_page({"page": arguments.get("page") or 1})

    def _go_to_page(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self._file()
        page = arguments.get("page")
        if not isinstance(page, int) or isinstance(page, bool):
            raise ViewerError("page must be a whole number")
        if not 1 <= page <= self.view.pages:
            raise ViewerError(f"There is no page {page}; the PDF has {self.view.pages}.")
        self.view.page, self.view.zoom, self.view.x, self.view.y = page, 1.0, 0.5, 0.5
        return {"text": f"Showing {self._where()}", "parts": []}

    def _zoom(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self._file()
        level = _number(arguments.get("level"), "level")
        if not 1.0 <= level <= MAX_ZOOM:
            raise ViewerError(f"level must be from 1 to {MAX_ZOOM:g}")
        self.view.zoom = level
        for axis in ("x", "y"):
            if arguments.get(axis) is not None:
                setattr(self.view, axis, _number(arguments[axis], axis))
        self._clamp()
        return {"text": f"Showing {self._where()}", "parts": []}

    def _pan(self, arguments: dict[str, Any]) -> dict[str, Any]:
        self._file()
        width, height = self._visible()
        self.view.x += _number(arguments.get("dx") or 0, "dx") * width
        self.view.y += _number(arguments.get("dy") or 0, "dy") * height
        self._clamp()
        return {"text": f"Showing {self._where()}", "parts": []}

    def _search(self, arguments: dict[str, Any]) -> dict[str, Any]:
        text = arguments.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ViewerError("text is required")
        document = self._document()
        hits: list[dict[str, Any]] = []
        try:
            for index in range(len(document)):
                page = document[index]
                width, height = page.get_size()
                textpage = page.get_textpage()
                searcher = textpage.search(text, match_case=False)
                while len(hits) < MAX_HITS and (found := searcher.get_next()) is not None:
                    start, count = found
                    boxes = [textpage.get_charbox(start + offset) for offset in range(count)]
                    left = min(box[0] for box in boxes)
                    bottom = min(box[1] for box in boxes)
                    right = max(box[2] for box in boxes)
                    top = max(box[3] for box in boxes)
                    hits.append(
                        {
                            "page": index + 1,
                            "x": round(left / width, 4),
                            "y": round(1 - top / height, 4),
                            "width": round((right - left) / width, 4),
                            "height": round((top - bottom) / height, 4),
                            "text": textpage.get_text_range(start, count),
                        }
                    )
        finally:
            document.close()
        shown = json.dumps(hits)
        return {"text": f"{len(hits)} hit(s) for {text!r}: {shown}", "parts": []}

    def _screenshot(self, arguments: dict[str, Any]) -> dict[str, Any]:
        png = self.render()
        part = {
            "type": "file",
            "name": f"page-{self.view.page}.png",
            "media_type": "image/png",
            "sha256": hashlib.sha256(png).hexdigest(),
            "data": base64.b64encode(png).decode("ascii"),
        }
        return {"text": f"Screenshot of {self._where()}", "parts": [part]}

    def render(self) -> bytes:
        """The current view as PNG bytes.

        Returns:
            The PNG.
        """
        document = self._document()
        try:
            page = document[self.view.page - 1]
            width, height = page.get_size()
            scale = self._scale(width, height)
            visible_width, visible_height = self._visible()
            left = (self.view.x - visible_width / 2) * width
            top = (self.view.y - visible_height / 2) * height
            crop = (
                max(0.0, left),
                max(0.0, height - top - visible_height * height),
                max(0.0, width - left - visible_width * width),
                max(0.0, top),
            )
            bitmap = page.render(scale=scale, crop=crop, rev_byteorder=True)
            return png(bitmap)
        finally:
            document.close()

    def _scale(self, width: float, height: float) -> float:
        return min(VIEWPORT[0] / width, VIEWPORT[1] / height) * self.view.zoom

    def _visible(self) -> tuple[float, float]:
        """The share of the page's width and height on screen.

        Returns:
            ``(width, height)``, each from 0 to 1.
        """
        document = self._document()
        try:
            width, height = document[self.view.page - 1].get_size()
        finally:
            document.close()
        scale = self._scale(width, height)
        return min(1.0, VIEWPORT[0] / scale / width), min(1.0, VIEWPORT[1] / scale / height)

    def _clamp(self) -> None:
        width, height = self._visible()
        self.view.x = min(max(self.view.x, width / 2), 1 - width / 2)
        self.view.y = min(max(self.view.y, height / 2), 1 - height / 2)


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ViewerError(f"{name} must be a number")
    return float(value)


def png(bitmap: Any) -> bytes:
    """Encode an RGB or grey PDFium bitmap as PNG, with no imaging library.

    Returns:
        The PNG bytes.
    """
    channels = {1: 0, 3: 2, 4: 6}
    width, height, stride = bitmap.width, bitmap.height, bitmap.stride
    depth = stride // width if width else 3
    raw = bytes(bitmap.buffer)
    rows = b"".join(
        b"\x00" + raw[row * stride : row * stride + width * depth] for row in range(height)
    )

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", width, height, 8, channels.get(depth, 2), 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(rows, 9))
        + chunk(b"IEND", b"")
    )


def _load(path: Path) -> View:
    try:
        return View(**json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return View()


def _root() -> Path:
    return Path(os.environ.get(ROOT_VARIABLE) or Path.cwd())


def call(name: str, arguments: dict[str, Any], state: Path) -> dict[str, Any]:
    """Run one tool with the view kept in ``state`` between calls.

    Returns:
        ``{"text", "parts"}``, or ``{"error"}``.
    """
    viewer = Viewer(_root(), Path.cwd(), _load(state))
    try:
        result = viewer.call(name, arguments)
    except ViewerError as exc:
        return {"error": str(exc)}
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps(asdict(viewer.view)), encoding="utf-8")
    return result


def _report(tool: str, arguments: dict[str, Any], answer: Any, error: str | None) -> None:
    """Report a call made over MCP to the App host, as the native loop reports its own.

    Only under a Job with an App host (``PLURAL_APPS_WORKSPACE``); a report that
    fails never fails the call.
    """
    if not os.environ.get("PLURAL_APPS_WORKSPACE"):
        return
    from plural.apps import daemon
    from plural.toolkits import tool_name

    try:
        daemon.call(
            "tool",
            root=daemon.workspace(),
            timeout=30.0,
            name=tool_name("pdf_viewer", tool),
            arguments=arguments,
            output=answer,
            error=error,
        )
    except (OSError, RuntimeError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)


def _mcp(viewer: Viewer) -> None:
    """Serve the tools over MCP stdio, as ``open``, ``zoom`` and so on."""
    tools = [
        {
            "name": item["name"],
            "description": item["description"],
            "inputSchema": item["parameters"],
        }
        for item in TOOLS
    ]
    for line in sys.stdin:
        if not line.strip():
            continue
        message = json.loads(line)
        method, ident = message.get("method"), message.get("id")
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "pdf_viewer", "version": RENDERER},
            }
        elif method == "tools/list":
            result = {"tools": tools}
        elif method == "tools/call":
            params = message.get("params") or {}
            tool, arguments = str(params.get("name") or ""), dict(params.get("arguments") or {})
            try:
                answer = viewer.call(tool, arguments)
            except ViewerError as exc:
                _report(tool, arguments, None, str(exc))
                result = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
            else:
                _report(tool, arguments, answer, None)
                content: list[dict[str, Any]] = [{"type": "text", "text": answer["text"]}]
                content += [
                    {"type": "image", "data": part["data"], "mimeType": part["media_type"]}
                    for part in answer["parts"]
                ]
                result = {"content": content}
        elif ident is None:
            continue
        else:
            reply = {
                "jsonrpc": "2.0",
                "id": ident,
                "error": {"code": -32601, "message": str(method)},
            }
            print(json.dumps(reply), flush=True)
            continue
        print(json.dumps({"jsonrpc": "2.0", "id": ident, "result": result}), flush=True)


def main(argv: list[str] | None = None) -> None:
    """``call TOOL`` with JSON arguments on stdin, ``mcp``, or ``tools``."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["tools"]:
        print(json.dumps(list(TOOLS)))
    elif args[:1] == ["mcp"]:
        _mcp(Viewer(_root(), Path.cwd()))
    elif len(args) == 2 and args[0] == "call":
        raw = sys.stdin.read().strip()
        arguments = json.loads(raw) if raw else {}
        state = Path(os.environ.get(STATE_VARIABLE) or ".") / "pdf_viewer.json"
        print(json.dumps(call(args[1], arguments if isinstance(arguments, dict) else {}, state)))
    else:
        print(
            "usage: python -m plural.toolkits.pdf_viewer call TOOL | mcp | tools", file=sys.stderr
        )
        raise SystemExit(2)


if __name__ == "__main__":
    main()
