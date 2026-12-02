"""Test helpers for Environment authors.

``assert_restorable`` checks the App restore contract that forks and
checkpoints rely on::

    from plural.testing import assert_restorable


    def test_shop_restores():
        assert_restorable(shop, task, [{"name": "set_price", "price": 4}, ...])
"""

from __future__ import annotations

import json
import tempfile
from collections.abc import Mapping, Sequence
from typing import Any

from plural.environments.env import Environment, normalize_initial_state


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _action(item: Any) -> tuple[str, dict[str, Any]]:
    if isinstance(item, Mapping):
        payload = dict(item)
        name = payload.pop("name", None) or payload.pop("action", None)
        arguments = payload.pop("arguments", None)
        return str(name), dict(arguments) if isinstance(arguments, Mapping) else payload
    if isinstance(item, Sequence) and not isinstance(item, str) and len(item) == 2:
        return str(item[0]), dict(item[1] or {})
    return str(item), {}


def assert_restorable(
    environment: Environment,
    task: Any = None,
    actions: Sequence[Any] = (),
    *,
    seed: int | None = None,
) -> None:
    """Restore at every step and check that replaying gives the same episode.

    Runs ``actions`` once from a reset. Then, for each step *k*, starts a new
    App host from the State and random number generators recorded after step
    *k* (as a fork does, without a reset), replays the remaining actions, and
    checks that every observation and every App's final State are identical,
    byte for byte, to the original run's.

    Args:
        environment: The Environment under test.
        task: A :class:`~plural.Task`, or ``None`` for an empty initial state.
            Its seed is the one a Job's first attempt uses.
        actions: Each action as ``{"name": ..., **arguments}``, a
            ``(name, arguments)`` pair, or a bare name.
        seed: The episode seed, overriding the Task's.

    Raises:
        AssertionError: When an App can't be restored, or a replay differs.
    """
    from plural.apps.host import AppHost
    from plural.execution.apps import trial_seed
    from plural.verifiers import StepTask

    info = getattr(task, "info", None)
    raw_state = getattr(task, "initial_state", None) or {}
    if seed is None and task is not None and hasattr(task, "content_hash"):
        seed = trial_seed(task.content_hash, 1)
    initial_state = normalize_initial_state(environment.definition(), raw_state)
    steps = [_action(item) for item in actions]
    problem = environment.definition().fork_problem
    if problem:
        raise AssertionError(f"The Environment is not forkable: {problem}")

    scratch = tempfile.TemporaryDirectory(prefix="plural-restorable-")

    def fresh() -> AppHost:
        return AppHost(
            environment, workspace=scratch.name, task=StepTask(info=info), private_state=True
        )

    with scratch:
        _check(fresh, steps, initial_state=initial_state, info=info, seed=seed)


def _check(
    fresh: Any,
    steps: Sequence[tuple[str, dict[str, Any]]],
    *,
    initial_state: Mapping[str, Any],
    info: Any,
    seed: int | None,
) -> None:
    from plural.checkpoints import opening_of, world_at

    original = fresh()
    try:
        original.reset(initial_state=initial_state, info=info, seed=seed)
        observations: list[str] = []
        turns: list[int] = [0]
        for name, arguments in steps:
            observations.append(_canonical(original.agent_view(original.step(name, arguments))))
            turns.append(original.turns)
        final = _canonical({name: original._snapshot(app) for name, app in original.apps.items()})
        lines = json.loads(_canonical(original._states))
    finally:
        original.close()
    opening, rendered = opening_of(lines)
    for k in range(len(steps) + 1):
        states, generators, initial = world_at(lines, k)
        restored = fresh()
        try:
            restored.restore(
                states=states,
                rng=generators,
                initial=initial,
                step=k,
                turns=turns[k],
                observation=opening if k == 0 else None,
                rendered=rendered if k == 0 else "",
                info=info,
                seed=seed,
            )
            for index in range(k, len(steps)):
                name, arguments = steps[index]
                seen = _canonical(restored.agent_view(restored.step(name, arguments)))
                if seen != observations[index]:
                    raise AssertionError(
                        f"Restored at step {k}, step {index + 1} ({name}) observed "
                        f"{seen[:300]}, not {observations[index][:300]}."
                    )
            replayed = _canonical(
                {name: restored._snapshot(app) for name, app in restored.apps.items()}
            )
        finally:
            restored.close()
        if replayed != final:
            raise AssertionError(
                f"Restored at step {k}, the final State differs:\n"
                f"  original {final[:400]}\n  replayed {replayed[:400]}"
            )


_DOCX_TYPES = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
_XLSX_TYPES = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_PPTX_TYPES = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_S_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
_A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
_R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


def _zip(members: Mapping[str, str]) -> bytes:
    import io
    import zipfile

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in members.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, text)
    return out.getvalue()


def _content_types(part: str, content_type: str) -> str:
    return (
        '<?xml version="1.0"?><Types>'
        f'<Override PartName="{part}" ContentType="{content_type}"/></Types>'
    )


def _rels(targets: Mapping[str, str]) -> str:
    items = "".join(
        f'<Relationship Id="{rid}" Type="x" Target="{target}"/>' for rid, target in targets.items()
    )
    return f'<?xml version="1.0"?><Relationships xmlns="{_REL_NS}">{items}</Relationships>'


def _pdf(pages: Sequence[str]) -> bytes:
    objects: list[bytes] = [b"", b""]
    kids: list[int] = []
    font = 3 + 2 * len(pages)
    for index, text in enumerate(pages):
        page, stream = 3 + 2 * index, 4 + 2 * index
        kids.append(page)
        content = f"BT /F1 18 Tf 72 720 Td ({text}) Tj ET".encode()
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font} 0 R >> >> /Contents {stream} 0 R >>".encode()
        )
        objects.append(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
    objects[0] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objects[1] = (
        f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] "
        f"/Count {len(pages)} >>".encode()
    )
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    return bytes(out)


def _docx() -> bytes:
    def para(text: str, style: str | None = None) -> str:
        props = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        return f"<w:p>{props}<w:r><w:t>{text}</w:t></w:r></w:p>"

    def row(*cells: str) -> str:
        return "<w:tr>" + "".join(f"<w:tc>{para(c)}</w:tc>" for c in cells) + "</w:tr>"

    body = (
        para("Quarterly report", "Heading1")
        + para("Revenue grew in every region.")
        + "<w:tbl>"
        + row("Region", "Q1", "Q2")
        + row("North", "120", "135")
        + row("South", "90", "101")
        + "</w:tbl>"
    )
    document = (
        f'<?xml version="1.0"?><w:document xmlns:w="{_W_NS}"><w:body>{body}</w:body></w:document>'
    )
    return _zip(
        {
            "[Content_Types].xml": _content_types("/word/document.xml", _DOCX_TYPES),
            "word/document.xml": document,
        }
    )


def _xlsx() -> bytes:
    workbook = (
        f'<?xml version="1.0"?><workbook xmlns="{_S_NS}" xmlns:r="{_R_NS}"><sheets>'
        '<sheet name="Prices" sheetId="1" r:id="rId1"/>'
        '<sheet name="Notes" sheetId="2" r:id="rId2"/>'
        "</sheets></workbook>"
    )
    shared = (
        f'<?xml version="1.0"?><sst xmlns="{_S_NS}">'
        "<si><t>item</t></si><si><t>price</t></si><si><t>apple</t></si><si><t>pear</t></si>"
        "</sst>"
    )
    prices = (
        f'<?xml version="1.0"?><worksheet xmlns="{_S_NS}"><sheetData>'
        '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
        '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><v>1.25</v></c></row>'
        '<row r="3"><c r="A3" t="s"><v>3</v></c><c r="B3"><v>2.5</v></c></row>'
        "</sheetData></worksheet>"
    )
    notes = (
        f'<?xml version="1.0"?><worksheet xmlns="{_S_NS}"><sheetData>'
        '<row r="1"><c r="A1" t="inlineStr"><is><t>Prices exclude tax</t></is></c>'
        '<c r="C1" t="b"><v>1</v></c></row>'
        "</sheetData></worksheet>"
    )
    return _zip(
        {
            "[Content_Types].xml": _content_types("/xl/workbook.xml", _XLSX_TYPES),
            "xl/workbook.xml": workbook,
            "xl/_rels/workbook.xml.rels": _rels(
                {"rId1": "worksheets/sheet1.xml", "rId2": "worksheets/sheet2.xml"}
            ),
            "xl/sharedStrings.xml": shared,
            "xl/worksheets/sheet1.xml": prices,
            "xl/worksheets/sheet2.xml": notes,
        }
    )


def _pptx() -> bytes:
    def slide(*lines: str) -> str:
        paras = "".join(f"<a:p><a:r><a:t>{line}</a:t></a:r></a:p>" for line in lines)
        return (
            f'<?xml version="1.0"?><p:sld xmlns:p="{_P_NS}" xmlns:a="{_A_NS}">'
            f"<p:cSld><p:spTree><p:sp><p:txBody>{paras}</p:txBody></p:sp>"
            "</p:spTree></p:cSld></p:sld>"
        )

    presentation = (
        f'<?xml version="1.0"?><p:presentation xmlns:p="{_P_NS}" xmlns:r="{_R_NS}">'
        '<p:sldIdLst><p:sldId id="256" r:id="rId2"/><p:sldId id="257" r:id="rId3"/>'
        "</p:sldIdLst></p:presentation>"
    )
    return _zip(
        {
            "[Content_Types].xml": _content_types("/ppt/presentation.xml", _PPTX_TYPES),
            "ppt/presentation.xml": presentation,
            "ppt/_rels/presentation.xml.rels": _rels(
                {"rId2": "slides/slide1.xml", "rId3": "slides/slide2.xml"}
            ),
            "ppt/slides/slide1.xml": slide("Launch plan", "Ship in March"),
            "ppt/slides/slide2.xml": slide("Risks", "Supplier delays"),
        }
    )


def _png() -> bytes:
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    pixels = zlib.compress(b"\x00\xff\x00\x00")
    return (
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", pixels) + chunk(b"IEND", b"")
    )


def sample_files() -> dict[str, tuple[str, str, bytes]]:
    """A small file of every kind the gateway handles, built the same way each time.

    For tests of file parts: a three-page PDF, a Word document with a heading
    and a table, a two-sheet workbook, a CSV file, a two-slide deck, a PNG, a
    JPEG, and short MP4 and MP3 files. The images and recordings carry valid
    headers but are not meant to be decoded.

    Returns:
        Each sample's key mapped to ``(file_name, media_type, bytes)``.

    Examples:
        >>> sorted(sample_files())
        ['csv', 'docx', 'jpeg', 'mp3', 'mp4', 'pdf', 'png', 'pptx', 'xlsx']
    """
    return {
        "pdf": (
            "report.pdf",
            "application/pdf",
            _pdf(["First page", "Second page", "Third page"]),
        ),
        "docx": ("report.docx", _DOCX_TYPES, _docx()),
        "xlsx": ("prices.xlsx", _XLSX_TYPES, _xlsx()),
        "csv": ("orders.csv", "text/csv", b"order,qty\nA-1,3\nA-2,5\n"),
        "pptx": ("plan.pptx", _PPTX_TYPES, _pptx()),
        "png": ("pixel.png", "image/png", _png()),
        "jpeg": (
            "photo.jpg",
            "image/jpeg",
            b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9",
        ),
        "mp4": (
            "clip.mp4",
            "video/mp4",
            b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom\x00\x00\x00\x08mdat",
        ),
        "mp3": (
            "voice.mp3",
            "audio/mpeg",
            b"ID3\x04\x00\x00\x00\x00\x00\x00\xff\xfb\x90\x64" + b"\x00" * 64,
        ),
    }


__all__ = ["assert_restorable", "sample_files"]
