"""File parts in chat requests: what each host reads natively, and text for the rest.

A :class:`~plural.types.FileContent` part reaches a host in one of three ways.
A host that reads the file's kind natively gets the bytes as sent. A kind
this module converts (Word, Excel, CSV and TSV, PowerPoint, text and code, and
PDF for hosts without native PDF) is replaced by a text part holding a
deterministic conversion. Anything else is refused with a 4xx before any host
is called.

Every file is recorded as a :class:`~plural.types.FileRecord`: the original's
SHA-256, and for a conversion the converted text's SHA-256 and the converter's
version, so the exact text a model saw can be reproduced from the original.

Files are untrusted. PDF and Office files are parsed in a separate process
(:mod:`plural._file_worker`) under a timeout and a memory and CPU cap, with no
secrets in its environment, so a parser that hangs, crashes, or runs out of
memory refuses that one file. Office archives are checked for entry count,
total size, and expansion ratio before any member is read; XML that declares a
DTD or an entity is refused before it is parsed; relationships that point
outside the archive are never followed; macros and embedded objects are never
read; and spreadsheet formulas are read as their cached values, never
evaluated.

Examples:
    >>> kind_of("application/pdf", "report.pdf")
    'pdf'
    >>> kind_of(None, "notes.py")
    'text'
"""

from __future__ import annotations

import base64
import binascii
import codecs
import csv
import hashlib
import io
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import zipfile
import zlib
from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import Any, NoReturn
from xml.etree import ElementTree
from xml.parsers import expat

from plural.errors import ConfigurationError, InvalidRequestError, PluralError
from plural.types import (
    ChatRequest,
    FileContent,
    FileRecord,
    ImageContent,
    Message,
    TextContent,
)

CONVERTER_VERSION = "plural.files/1"

MiB = 1024 * 1024

#: Largest original accepted per kind, in bytes.
MAX_BYTES: dict[str, int] = {
    "image": 20 * MiB,
    "pdf": 32 * MiB,
    "audio": 20 * MiB,
    "video": 20 * MiB,
    "docx": 16 * MiB,
    "xlsx": 16 * MiB,
    "pptx": 16 * MiB,
    "csv": 8 * MiB,
    "tsv": 8 * MiB,
    "text": 8 * MiB,
}
MAX_PDF_PAGES = 100
MAX_SHEETS = 20
MAX_SLIDES = 200
#: Largest converted text, in characters, sent in place of one file.
MAX_CONVERTED_CHARS = 1_000_000
#: Most bytes an Office file's archive may expand to, against zip bombs.
MAX_UNZIPPED_BYTES = 128 * MiB
#: Most entries an Office file's archive may hold.
MAX_ARCHIVE_ENTRIES = 2_000
#: Largest ratio of an archive's uncompressed size to the file's own size.
MAX_EXPANSION_RATIO = 100
#: Archives that expand to less than this are not held to the ratio.
RATIO_FLOOR_BYTES = 1 * MiB
#: Seconds one conversion may run before its process is killed.
CONVERT_TIMEOUT_S = 30.0
#: Address space one conversion's process may use, where the OS enforces it.
CONVERT_MEMORY_BYTES = 1024 * MiB
#: Conversions run at once in one process; more wait for a slot.
MAX_CONCURRENT_CONVERSIONS = 4

#: The kinds parsed in a separate process; text is only decoded.
ISOLATED = frozenset({"pdf", "docx", "xlsx", "pptx"})

#: The kinds converted to text when the host does not read them natively.
CONVERTIBLE = frozenset({"pdf", "docx", "xlsx", "pptx", "csv", "tsv", "text"})
#: Every kind a file part may carry.
KINDS = frozenset(MAX_BYTES)

_MEDIA_KINDS: dict[str, str] = {
    "application/pdf": "pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
    "text/csv": "csv",
    "text/tab-separated-values": "tsv",
    "application/json": "text",
    "application/jsonl": "text",
    "application/x-ndjson": "text",
    "application/xml": "text",
    "application/yaml": "text",
    "application/x-yaml": "text",
    "application/toml": "text",
    "application/javascript": "text",
    "application/typescript": "text",
    "application/x-sh": "text",
    "application/sql": "text",
}
_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
_AUDIO_TYPES = frozenset(
    {
        "audio/mpeg",
        "audio/mp3",
        "audio/wav",
        "audio/x-wav",
        "audio/ogg",
        "audio/flac",
        "audio/aac",
        "audio/webm",
    }
)
_VIDEO_TYPES = frozenset(
    {"video/mp4", "video/mpeg", "video/webm", "video/quicktime", "video/x-msvideo"}
)
_SUFFIX_TYPES: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
}
_TEXT_SUFFIXES = frozenset(
    {
        ".txt", ".md", ".rst", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".xml",
        ".html", ".htm", ".css", ".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs",
        ".java", ".kt", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".rb", ".php",
        ".swift", ".sh", ".sql", ".r", ".scala", ".lua", ".ini", ".cfg", ".log",
    }
)  # fmt: skip


class FileRefused(InvalidRequestError):
    """A file part no host may receive: an unknown kind, or over a cap.

    ``status_code`` is 413 for a file over a size, page, sheet, or slide cap,
    415 for a kind neither the host nor :mod:`plural.files` can read, and 400
    for a malformed part.
    """


class ConversionFailed(PluralError):
    """The converter itself failed on a file: it crashed, or raised unexpectedly.

    This is an infrastructure failure, not a refusal of the file and not the
    caller's mistake. ``status_code`` is 500; the hosted gateway answers with a
    5xx, which a Trial records as an infrastructure error. A conversion that
    times out is a :class:`FileRefused` (422), and one over a size or memory
    limit is a :class:`FileRefused` (413).
    """


def kind_of(media_type: str | None, name: str | None = None) -> str | None:
    """The kind a file is read as, from its media type, else its name.

    Args:
        media_type: The declared MIME type, if any.
        name: The file name, if any.

    Returns:
        One of :data:`KINDS`, or ``None`` for a file nothing here reads.
    """
    media = (media_type or "").split(";", 1)[0].strip().lower()
    if not media or media == "application/octet-stream":
        suffix = PurePosixPath(name or "").suffix.lower()
        if suffix in _TEXT_SUFFIXES:
            return "text"
        media = _SUFFIX_TYPES.get(suffix, "")
    if media in _MEDIA_KINDS:
        return _MEDIA_KINDS[media]
    if media in _IMAGE_TYPES:
        return "image"
    if media in _AUDIO_TYPES:
        return "audio"
    if media in _VIDEO_TYPES:
        return "video"
    if media.startswith("text/"):
        return "text"
    return None


def media_type_of(part: FileContent) -> str:
    """The part's media type, inferred from its name when it declares none.

    Args:
        part: A file part.

    Returns:
        A MIME type; ``application/octet-stream`` when nothing implies one.
    """
    if part.media_type and part.media_type != "application/octet-stream":
        return part.media_type
    suffix = PurePosixPath(part.name or "").suffix.lower()
    if suffix in _TEXT_SUFFIXES:
        return "text/plain"
    return _SUFFIX_TYPES.get(suffix, part.media_type or "application/octet-stream")


def _label(part: FileContent) -> str:
    return f"file '{part.name}'" if part.name else "a file part"


def _refuse(message: str, status: int, part: FileContent) -> FileRefused:
    return FileRefused(f"{_label(part)}: {message}", status_code=status)


def _failed(detail: str, part: FileContent) -> ConversionFailed:
    return ConversionFailed(
        f"{_label(part)}: the converter failed ({detail}). This is an infrastructure "
        "error in Plural, not a fault in the file, the request, or the Agent.",
        status_code=500,
    )


def file_bytes(part: FileContent) -> bytes:
    """Decode a part's inline bytes.

    Args:
        part: A file part whose bytes travel inline.

    Returns:
        The decoded bytes.

    Raises:
        FileRefused: For a blob reference not yet resolved, or bad base64.
    """
    inline = part.inline()
    if inline is None:
        raise _refuse(
            "a plural-blob reference is resolved by the hosted gateway; send the "
            "bytes inline to call a host directly",
            400,
            part,
        )
    try:
        return base64.b64decode(inline[1], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise _refuse("its data is not valid base64", 400, part) from exc


def check(part: FileContent, data: bytes) -> str:
    """Refuse a file nothing reads or one over its kind's size cap.

    Args:
        part: The file part.
        data: Its decoded bytes.

    Returns:
        The file's kind.

    Raises:
        FileRefused: 415 for an unreadable kind, 413 over the size cap.
    """
    media = media_type_of(part)
    kind = kind_of(media, part.name)
    if kind is None:
        raise _refuse(
            f"'{media}' files are not accepted; send PDF, Word, Excel, PowerPoint, "
            "CSV, TSV, text or code, an image, or audio or video",
            415,
            part,
        )
    cap = MAX_BYTES[kind]
    if len(data) > cap:
        raise _refuse(
            f"{len(data)} bytes is over the {cap // MiB} MiB cap for {kind} files",
            413,
            part,
        )
    return kind


def preflight(messages: Iterable[Message]) -> None:
    """Check every inline file part of a request before any host is called.

    Refuses unknown kinds and files over their size cap. Page, sheet, and slide
    caps are checked when the file is converted or passed through.

    Args:
        messages: The request's messages.

    Raises:
        FileRefused: For the first file part that cannot be sent.
    """
    for message in messages:
        if not isinstance(message.content, list):
            continue
        for part in message.content:
            if isinstance(part, FileContent) and part.inline() is not None:
                check(part, file_bytes(part))


def native_file(part: FileContent, kinds: frozenset[str], provider: str) -> tuple[str, str, str]:
    """A file part an adapter is about to send as is, checked against its kinds.

    Args:
        part: The file part.
        kinds: The file kinds the adapter reads natively.
        provider: The adapter's name, for the error.

    Returns:
        ``(kind, media_type, base64_data)``.

    Raises:
        FileRefused: 415 when the part is not inline or not one of ``kinds``,
            which happens only when an adapter is called without a router.
    """
    inline = part.inline()
    media = media_type_of(part)
    kind = kind_of(media, part.name)
    if inline is None or kind not in kinds:
        raise FileRefused(
            f"{provider} does not read this file natively; send it through a "
            "Client so it is converted",
            status_code=415,
            provider=provider,
        )
    return kind, media, inline[1]


#: Every kind some host reads natively; a file refused even so reaches no model.
_SOME_HOST = frozenset({"pdf", "audio", "video"})


def refusal(name: str, data: bytes, media_type: str | None = None) -> FileRefused | None:
    """Why the gateway refuses a file of a kind a model reads, for every model.

    It applies the gateway's own caps to a PDF, Office, CSV or TSV, text,
    image, audio or video file: its kind's size cap, the page, sheet and slide
    caps, and the converted text's length. A file of a kind no model reads,
    such as a database or an archive, is data for code and refused here for
    nothing; nor is a file that is not over a cap, such as one that cannot be
    read, or whose converter crashes or needs an optional dependency.

    Args:
        name: The file's name, which implies its type when ``media_type`` does not.
        data: The file's bytes.
        media_type: Its declared MIME type, if any.

    Returns:
        The refusal, with its status and reason, or ``None``.
    """
    if kind_of(media_type, name) is None:
        return None
    part = FileContent(
        name=name, media_type=media_type, data=base64.b64encode(data).decode("ascii")
    )
    try:
        _fit_part(part, _SOME_HOST)
    except FileRefused as exc:
        return exc if exc.status_code == 413 else None
    except (ConversionFailed, ConfigurationError):
        return None
    return None


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fit_files(request: ChatRequest, native: frozenset[str]) -> tuple[ChatRequest, list[FileRecord]]:
    """Fit a request's file parts to a host that reads ``native`` kinds itself.

    Images become image parts, which every adapter sends. A kind in ``native``
    is passed through as a file part, after its page cap is checked. A
    convertible kind becomes a text part. Audio and video the host does not
    read are refused.

    Args:
        request: The request, possibly holding file parts.
        native: The file kinds the host reads natively.

    Returns:
        The request to send, and one record per file part. A request without
        file parts is returned as is.

    Raises:
        FileRefused: For a file this host cannot receive.
        ConversionFailed: When the converter crashes on a file.
    """
    if not any(
        isinstance(part, FileContent)
        for message in request.messages
        if isinstance(message.content, list)
        for part in message.content
    ):
        return request, []
    records: list[FileRecord] = []
    messages: list[Message] = []
    for message in request.messages:
        if not isinstance(message.content, list):
            messages.append(message)
            continue
        content: list[Any] = []
        for part in message.content:
            if not isinstance(part, FileContent):
                content.append(part)
                continue
            fitted, record = _fit_part(part, native)
            content.append(fitted)
            records.append(record)
        messages.append(message.model_copy(update={"content": content}))
    return request.model_copy(update={"messages": messages}), records


def _fit_part(part: FileContent, native: frozenset[str]) -> tuple[Any, FileRecord]:
    data = file_bytes(part)
    kind = check(part, data)
    media = media_type_of(part)
    record = FileRecord(
        name=part.name,
        media_type=media,
        kind=kind,
        handling="native",
        sha256=_sha256(data),
        bytes=len(data),
    )
    if kind == "image":
        encoded = base64.b64encode(data).decode("ascii")
        image = ImageContent(url=f"data:{media};base64,{encoded}")
        return image, record
    if kind in native:
        pages = _isolated("pages", kind, data, part)["pages"] if kind == "pdf" else None
        sent = part.model_copy(
            update={
                "media_type": media,
                "data": base64.b64encode(data).decode("ascii"),
                "url": None,
            }
        )
        return sent, record.model_copy(update={"pages": pages})
    if kind not in CONVERTIBLE:
        raise _refuse(
            f"this host does not read {kind} files, and they cannot be converted to text",
            415,
            part,
        )
    if kind in ISOLATED:
        done = _isolated("convert", kind, data, part)
        body, pages, converter = done["text"], done["pages"], done["converter"]
    else:
        body, pages, converter = convert(kind, data, part)
    label = f' name="{part.name}"' if part.name else ""
    text = f'<file{label} media_type="{media}">\n{body}\n</file>'
    if len(text) > MAX_CONVERTED_CHARS:
        raise _refuse(
            f"its converted text is {len(text)} characters, over the {MAX_CONVERTED_CHARS} cap",
            413,
            part,
        )
    return TextContent(text=text), record.model_copy(
        update={
            "handling": "converted",
            "converted_sha256": _sha256(text.encode("utf-8")),
            "converter": converter,
            "pages": pages,
        }
    )


_WORKER = [sys.executable, "-m", "plural._file_worker"]
_WORKER_ENV = ("PATH", "PYTHONPATH", "SYSTEMROOT", "LANG", "LC_ALL", "TMPDIR", "TEMP", "TMP")
_SLOTS = threading.BoundedSemaphore(MAX_CONCURRENT_CONVERSIONS)


def _isolated(op: str, kind: str, data: bytes, part: FileContent) -> dict[str, Any]:
    """Run one parse of an untrusted file in its own process.

    Args:
        op: ``"convert"`` for text, or ``"pages"`` for a PDF's page count.
        kind: The file's kind.
        data: The file's bytes.
        part: The part, for its name in errors.

    Returns:
        The worker's result: ``text``, ``pages``, and ``converter``, or ``pages``.

    Raises:
        FileRefused: When the file is refused, or its parse times out (422) or
            runs out of memory (413).
        ConversionFailed: When the converter crashes, cannot start, or raises
            unexpectedly.
        ConfigurationError: When the parse needs an optional dependency.
    """
    header = {
        "op": op,
        "kind": kind,
        "name": part.name,
        "memory": CONVERT_MEMORY_BYTES,
        "cpu_s": int(CONVERT_TIMEOUT_S) + 5,
    }
    env = {key: os.environ[key] for key in _WORKER_ENV if key in os.environ}
    with _SLOTS, tempfile.TemporaryDirectory(prefix="plural-convert-") as cwd:
        try:
            done = subprocess.run(
                _WORKER,
                input=json.dumps(header).encode() + b"\n" + data,
                capture_output=True,
                timeout=CONVERT_TIMEOUT_S,
                env=env,
                cwd=cwd,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise _refuse(
                f"converting it took longer than {CONVERT_TIMEOUT_S:g} seconds", 422, part
            ) from exc
        except OSError as exc:
            raise _failed(f"it could not start: {exc}", part) from exc
    cpu_limit = getattr(signal, "SIGXCPU", None)
    if cpu_limit is not None and done.returncode == -cpu_limit:
        raise _refuse(f"converting it used more than {header['cpu_s']} seconds of CPU", 422, part)
    try:
        result: dict[str, Any] = json.loads(done.stdout)
    except ValueError:
        result = {}
    if done.returncode != 0 or not result:
        how = f"signal {-done.returncode}" if done.returncode < 0 else f"exit {done.returncode}"
        raise _failed(f"it stopped with {how}", part)
    if "configuration" in result:
        raise ConfigurationError(str(result["configuration"]))
    if "crash" in result:
        raise _failed(f"it raised {result['crash']}", part)
    if "status" in result:
        raise FileRefused(str(result["message"]), status_code=int(result["status"]))
    return result


def convert(kind: str, data: bytes, part: FileContent) -> tuple[str, int | None, str]:
    """Convert a file to text, the same way every time.

    This parses ``data`` in the calling process. :func:`fit_files` runs it in a
    separate process for :data:`ISOLATED` kinds; call it directly only on
    trusted input or from inside such a process.

    Args:
        kind: One of :data:`CONVERTIBLE`.
        data: The file's bytes.
        part: The part, for its name in errors.

    Returns:
        ``(text, pages, converter)``: the text, the pages, sheets, or slides
        read when the format has them, and the converter and its version.

    Raises:
        FileRefused: For an unreadable file or one over a page cap.
    """
    try:
        if kind == "pdf":
            return _pdf_text(data, part)
        if kind == "docx":
            return _docx_text(data), None, CONVERTER_VERSION
        if kind == "xlsx":
            text, sheets = _xlsx_text(data, part)
            return text, sheets, CONVERTER_VERSION
        if kind == "pptx":
            text, slides = _pptx_text(data, part)
            return text, slides, CONVERTER_VERSION
        return _plain_text(data, part), None, CONVERTER_VERSION
    except FileRefused:
        raise
    except _ArchiveRefused as exc:
        raise _refuse(str(exc), 413, part) from exc
    except _XmlRefused as exc:
        raise _refuse(str(exc), 415, part) from exc
    except (
        zipfile.BadZipFile,
        zlib.error,
        KeyError,
        IndexError,
        ElementTree.ParseError,
        expat.ExpatError,
        EOFError,
        NotImplementedError,
        RuntimeError,
        ValueError,
    ) as exc:
        raise _refuse(f"it could not be read as {kind}: {exc}", 400, part) from exc


def _plain_text(data: bytes, part: FileContent) -> str:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise _refuse("it is not UTF-8 text", 415, part) from exc
    return text.replace("\r\n", "\n").replace("\r", "\n")


# --- PDF ---------------------------------------------------------------------

_PDF_PAGE = re.compile(rb"/Type\s*/Page(?![a-zA-Z])")


def pdf_pages(data: bytes, part: FileContent) -> int:
    """Count a PDF's pages and refuse one over :data:`MAX_PDF_PAGES`.

    Args:
        data: The PDF's bytes.
        part: The part, for its name in errors.

    Returns:
        The page count.

    Raises:
        FileRefused: 413 over the page cap.
    """
    try:
        import pypdf

        pages = len(pypdf.PdfReader(io.BytesIO(data)).pages)
    except ImportError:
        pages = len(_PDF_PAGE.findall(data))
    except Exception as exc:
        raise _refuse(f"it could not be read as a PDF: {exc}", 400, part) from exc
    if pages > MAX_PDF_PAGES:
        raise _refuse(f"{pages} pages is over the {MAX_PDF_PAGES}-page cap", 413, part)
    return pages


def _pdf_text(data: bytes, part: FileContent) -> tuple[str, int, str]:
    try:
        import pypdf
    except ImportError as exc:
        raise ConfigurationError(
            "converting a PDF to text needs pypdf: pip install 'plural[files]'"
        ) from exc
    try:
        reader = pypdf.PdfReader(io.BytesIO(data))
        pages = len(reader.pages)
        if pages > MAX_PDF_PAGES:
            raise _refuse(f"{pages} pages is over the {MAX_PDF_PAGES}-page cap", 413, part)
        texts = [
            f"## Page {number}\n\n{(page.extract_text() or '').strip()}"
            for number, page in enumerate(reader.pages, start=1)
        ]
    except FileRefused:
        raise
    except Exception as exc:
        raise _refuse(f"it could not be read as a PDF: {exc}", 400, part) from exc
    return "\n\n".join(texts), pages, f"{CONVERTER_VERSION} pypdf/{pypdf.__version__}"


# --- Office Open XML -----------------------------------------------------------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}"


class _ArchiveRefused(Exception):
    """An Office archive refused before any member is read, as a likely zip bomb."""


class _XmlRefused(Exception):
    """XML that declares a DTD or an entity, or uses an encoding Office files never do."""


_DECLARATION = "it declares a DTD or an XML entity, which Office files never do"


def _refuse_declaration(*_args: Any) -> NoReturn:
    raise _XmlRefused(_DECLARATION)


#: Encodings an XML part may be read in: the Unicode forms, ASCII, and the
#: ISO-8859 and Windows single-byte code pages. Anything else is refused.
_XML_ENCODINGS = frozenset(
    codecs.lookup(name).name
    for name in (
        "utf-8", "utf-16", "utf-16-le", "utf-16-be", "utf-32", "utf-32-le", "utf-32-be",
        "ascii", *(f"iso8859-{n}" for n in (*range(1, 12), *range(13, 17))),
        *(f"cp{n}" for n in range(1250, 1259)),
    )
)  # fmt: skip
_BOMS = (
    (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
)
_SNIFFED = (
    (b"\x00\x00\x00<", "utf-32-be"),
    (b"<\x00\x00\x00", "utf-32-le"),
    (b"\x00<", "utf-16-be"),
    (b"<\x00", "utf-16-le"),
)
_ENCODING_DECLARATION = re.compile(
    rb"""^\s*<\?xml[^>]*?\bencoding\s*=\s*["']([A-Za-z0-9._:-]+)["']"""
)
_DECLARATION_TEXT = re.compile(r"<!\s*(?:DOCTYPE|ENTITY|ATTLIST|ELEMENT|NOTATION)", re.IGNORECASE)
_DECLARATION_HANDLERS = (
    "StartDoctypeDeclHandler",
    "EntityDeclHandler",
    "UnparsedEntityDeclHandler",
    "NotationDeclHandler",
    "ElementDeclHandler",
    "AttlistDeclHandler",
    "ExternalEntityRefHandler",
    "SkippedEntityHandler",
)


def _decode_xml(raw: bytes) -> str:
    """One XML part's text, decoded as its byte order mark, bytes, or declaration say.

    Returns:
        The decoded text, without a byte order mark.

    Raises:
        _XmlRefused: For an encoding outside :data:`_XML_ENCODINGS`.
    """
    for bom, codec in _BOMS:
        if raw.startswith(bom):
            return raw[len(bom) :].decode(codec)
    for prefix, codec in _SNIFFED:
        if raw.startswith(prefix):
            return raw.decode(codec)
    match = _ENCODING_DECLARATION.match(raw[:1024])
    declared = match.group(1).decode("ascii") if match else "utf-8"
    try:
        codec = codecs.lookup(declared).name
    except LookupError as exc:
        raise _XmlRefused(f"its XML declares an unknown encoding, {declared!r}") from exc
    if codec not in _XML_ENCODINGS:
        raise _XmlRefused(f"its XML declares the {declared} encoding, which Office files never use")
    return raw.decode(codec)


def _qualified(name: str) -> str:
    uri, separator, local = name.rpartition("}")
    return f"{{{uri}}}{local}" if separator else name


def _build_tree(text: str) -> ElementTree.Element:
    """Parse XML text with a parser that cannot resolve an entity or load a DTD.

    The parser is expat, configured here rather than through
    :func:`xml.etree.ElementTree.fromstring`: parameter entities are never
    parsed, every DTD, entity, and notation declaration stops the parse, an
    external entity reference is refused rather than fetched, and an undefined
    entity is an error. Nothing it does reaches the file system or the network.
    It reads ``text`` as UTF-8 whatever the document declares, so it parses
    exactly the text :func:`_parse_xml` checked.

    Returns:
        The root element.
    """
    builder = ElementTree.TreeBuilder()
    parser = expat.ParserCreate("utf-8", namespace_separator="}")
    parser.buffer_text = True
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    for handler in _DECLARATION_HANDLERS:
        setattr(parser, handler, _refuse_declaration)

    def start(name: str, attributes: dict[str, str]) -> None:
        builder.start(
            _qualified(name), {_qualified(key): value for key, value in attributes.items()}
        )

    def end(name: str) -> None:
        builder.end(_qualified(name))

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = builder.data
    parser.Parse(text.encode("utf-8"), True)
    return builder.close()


def _parse_xml(raw: bytes) -> ElementTree.Element:
    """Parse one archive member in two layers, either of which refuses a declaration.

    The member is decoded first, in whichever encoding its bytes or declaration
    name, and the text is refused if it declares a DTD or an entity. The text
    is then parsed by :func:`_build_tree`, which refuses the same declarations
    on its own, so neither layer depends on the other.

    Returns:
        The member's root element.
    """
    text = _decode_xml(raw)
    if _DECLARATION_TEXT.search(text):
        raise _XmlRefused(_DECLARATION)
    return _build_tree(text)


class _Archive:
    """An Office file's archive, checked against zip bombs before it is read."""

    def __init__(self, data: bytes) -> None:
        self._zip = zipfile.ZipFile(io.BytesIO(data))
        entries = self._zip.infolist()
        if len(entries) > MAX_ARCHIVE_ENTRIES:
            raise _ArchiveRefused(
                f"its archive holds {len(entries)} entries, over the "
                f"{MAX_ARCHIVE_ENTRIES}-entry cap"
            )
        total = sum(entry.file_size for entry in entries)
        if total > MAX_UNZIPPED_BYTES:
            raise _ArchiveRefused(
                f"its archive expands to {total} bytes, over the "
                f"{MAX_UNZIPPED_BYTES // MiB} MiB cap"
            )
        if total > RATIO_FLOOR_BYTES and total > MAX_EXPANSION_RATIO * len(data):
            raise _ArchiveRefused(
                f"its archive expands {total // max(len(data), 1)}x, over the "
                f"{MAX_EXPANSION_RATIO}x cap"
            )
        self._budget = MAX_UNZIPPED_BYTES

    def names(self) -> set[str]:
        return set(self._zip.namelist())

    def xml(self, name: str) -> ElementTree.Element:
        info = self._zip.getinfo(name)
        if info.file_size > self._budget:
            raise ValueError("the archive expands past the size the converter reads")
        self._budget -= info.file_size
        with self._zip.open(info) as handle:
            raw = handle.read(info.file_size + 1)
        if len(raw) > info.file_size:
            raise ValueError("an archive member is larger than it declares")
        return _parse_xml(raw)

    def targets(self, part: str) -> dict[str, str]:
        """Relationship ids of the part at ``part``.

        Returns:
            Each relationship id mapped to the archive path it targets.
        """
        folder, _, filename = part.rpartition("/")
        rels = f"{folder}/_rels/{filename}.rels"
        if rels not in self.names():
            return {}
        out: dict[str, str] = {}
        for rel in self.xml(rels).iter(f"{_REL}Relationship"):
            if rel.get("TargetMode", "").lower() == "external":
                continue
            target = rel.get("Target", "")
            path = target.lstrip("/") if target.startswith("/") else f"{folder}/{target}"
            out[rel.get("Id", "")] = _normalize(path)
        return out


def _normalize(path: str) -> str:
    parts: list[str] = []
    for piece in path.split("/"):
        if piece == "..":
            if parts:
                parts.pop()
        elif piece and piece != ".":
            parts.append(piece)
    return "/".join(parts)


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def _docx_paragraph(paragraph: ElementTree.Element) -> str:
    pieces: list[str] = []
    for node in paragraph.iter():
        if node.tag == f"{_W}t":
            pieces.append(node.text or "")
        elif node.tag == f"{_W}tab":
            pieces.append("\t")
        elif node.tag in (f"{_W}br", f"{_W}cr"):
            pieces.append("\n")
    text = "".join(pieces)
    style = paragraph.find(f"{_W}pPr/{_W}pStyle")
    level = (style.get(f"{_W}val") or "") if style is not None else ""
    match = re.fullmatch(r"(?i)heading\s*([1-6])", level)
    if match and text.strip():
        return f"{'#' * int(match.group(1))} {text.strip()}"
    return text


def _docx_table(table: ElementTree.Element) -> str:
    rows: list[list[str]] = []
    for row in table.iter(f"{_W}tr"):
        cells = [
            _cell(" ".join(_docx_paragraph(p) for p in cell.iter(f"{_W}p")))
            for cell in row.findall(f"{_W}tc")
        ]
        rows.append(cells)
    if not rows:
        return ""
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    lines = [
        "| " + " | ".join(rows[0]) + " |",
        "| " + " | ".join("---" for _ in range(width)) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows[1:])
    return "\n".join(lines)


def _docx_text(data: bytes) -> str:
    body = _Archive(data).xml("word/document.xml").find(f"{_W}body")
    if body is None:
        return ""
    blocks: list[str] = []
    for child in body:
        if child.tag == f"{_W}p":
            blocks.append(_docx_paragraph(child))
        elif child.tag == f"{_W}tbl":
            blocks.append(_docx_table(child))
    return "\n\n".join(block for block in blocks if block.strip())


def _column(ref: str) -> int:
    letters = re.match(r"[A-Z]+", ref.upper())
    index = 0
    for letter in letters.group(0) if letters else "A":
        index = index * 26 + (ord(letter) - 64)
    return index - 1


def _xlsx_text(data: bytes, part: FileContent) -> tuple[str, int]:
    archive = _Archive(data)
    shared: list[str] = []
    if "xl/sharedStrings.xml" in archive.names():
        for item in archive.xml("xl/sharedStrings.xml").findall(f"{_S}si"):
            shared.append("".join(t.text or "" for t in item.iter(f"{_S}t")))
    workbook = archive.xml("xl/workbook.xml")
    targets = archive.targets("xl/workbook.xml")
    sheets = workbook.findall(f"{_S}sheets/{_S}sheet")
    if len(sheets) > MAX_SHEETS:
        raise _refuse(f"{len(sheets)} sheets is over the {MAX_SHEETS}-sheet cap", 413, part)
    blocks: list[str] = []
    for sheet in sheets:
        path = targets[sheet.get(f"{_R}id", "")]
        rows: list[list[str]] = []
        for row in archive.xml(path).iter(f"{_S}row"):
            values: dict[int, str] = {}
            for cell in row.findall(f"{_S}c"):
                kind = cell.get("t")
                value = cell.find(f"{_S}v")
                raw = value.text if value is not None and value.text else ""
                if kind == "s" and raw:
                    text = shared[int(raw)]
                elif kind == "inlineStr":
                    text = "".join(t.text or "" for t in cell.iter(f"{_S}t"))
                elif kind == "b":
                    text = "TRUE" if raw == "1" else "FALSE"
                else:
                    text = raw
                values[_column(cell.get("r", "A"))] = text
            if values:
                rows.append([values.get(i, "") for i in range(max(values) + 1)])
        out = io.StringIO()
        csv.writer(out, lineterminator="\n").writerows(rows)
        blocks.append(f"## Sheet: {sheet.get('name', '')}\n\n{out.getvalue().rstrip()}")
    return "\n\n".join(blocks), len(sheets)


def _pptx_text(data: bytes, part: FileContent) -> tuple[str, int]:
    archive = _Archive(data)
    presentation = archive.xml("ppt/presentation.xml")
    targets = archive.targets("ppt/presentation.xml")
    slides = presentation.findall(f"{_P}sldIdLst/{_P}sldId")
    if len(slides) > MAX_SLIDES:
        raise _refuse(f"{len(slides)} slides is over the {MAX_SLIDES}-slide cap", 413, part)
    blocks: list[str] = []
    for number, slide in enumerate(slides, start=1):
        root = archive.xml(targets[slide.get(f"{_R}id", "")])
        lines = [
            "".join(t.text or "" for t in paragraph.iter(f"{_A}t"))
            for paragraph in root.iter(f"{_A}p")
        ]
        text = "\n".join(line for line in lines if line.strip())
        blocks.append(f"## Slide {number}\n\n{text}".rstrip())
    return "\n\n".join(blocks), len(slides)


__all__ = [
    "CONVERTER_VERSION",
    "CONVERTIBLE",
    "CONVERT_MEMORY_BYTES",
    "CONVERT_TIMEOUT_S",
    "ConversionFailed",
    "ISOLATED",
    "KINDS",
    "MAX_ARCHIVE_ENTRIES",
    "MAX_BYTES",
    "MAX_EXPANSION_RATIO",
    "MAX_CONVERTED_CHARS",
    "MAX_PDF_PAGES",
    "MAX_SHEETS",
    "MAX_SLIDES",
    "FileRefused",
    "check",
    "convert",
    "file_bytes",
    "fit_files",
    "kind_of",
    "media_type_of",
    "refusal",
    "native_file",
    "pdf_pages",
    "preflight",
]
