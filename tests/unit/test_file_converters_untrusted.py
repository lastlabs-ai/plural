"""Conversion treats every file as hostile: bombs, entities, and crashes refuse cleanly."""

from __future__ import annotations

import base64
import codecs
import re
import sys
import time
from typing import Any

import pytest

from plural import files
from plural.files import (
    MAX_ARCHIVE_ENTRIES,
    ConversionFailed,
    FileRefused,
    convert,
    fit_files,
)
from plural.testing import (
    _DOCX_TYPES,
    _R_NS,
    _S_NS,
    _W_NS,
    _XLSX_TYPES,
    _content_types,
    _rels,
    _zip,
    sample_files,
)
from plural.types import ChatRequest, FileContent, Message, TextContent

SAMPLES = sample_files()


def request(part: FileContent) -> ChatRequest:
    content: list[Any] = [TextContent(text="Summarize this."), part]
    return ChatRequest(model="x/y", messages=[Message(role="user", content=content)])


def part(name: str, data: bytes, media_type: str | None = None) -> FileContent:
    return FileContent(name=name, media_type=media_type, data=base64.b64encode(data).decode())


def refusal(file: FileContent, native: frozenset[str] = frozenset()) -> FileRefused:
    with pytest.raises(FileRefused) as caught:
        fit_files(request(file), native)
    return caught.value


def docx(document: str | bytes, extra: dict[str, str | bytes] | None = None) -> bytes:
    import io
    import zipfile

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", _content_types("/word/document.xml", _DOCX_TYPES))
        archive.writestr("word/document.xml", document)
        for name, body in (extra or {}).items():
            archive.writestr(name, body)
    return out.getvalue()


def document(body: str, prolog: str = "") -> str:
    return (
        f'<?xml version="1.0"?>{prolog}<w:document xmlns:w="{_W_NS}"><w:body>'
        f"{body}</w:body></w:document>"
    )


def text(body: str) -> str:
    return f"<w:p><w:r><w:t>{body}</w:t></w:r></w:p>"


# --- Archives ----------------------------------------------------------------


def test_a_zip_bomb_is_refused_before_any_member_is_parsed() -> None:
    bomb = docx(document(text("x" * (20 * 1024 * 1024))))
    assert len(bomb) < 100_000

    refused = refusal(part("bomb.docx", bomb))

    assert refused.status_code == 413
    assert "expands" in refused.message


def test_an_archive_with_too_many_entries_is_refused() -> None:
    crowded = _zip(
        {
            "word/document.xml": document(text("hi")),
            **{f"word/media/{n}.xml": "" for n in range(MAX_ARCHIVE_ENTRIES)},
        }
    )

    refused = refusal(part("crowded.docx", crowded))

    assert refused.status_code == 413
    assert "entries" in refused.message


def test_an_archive_that_expands_past_the_size_cap_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(files, "MAX_UNZIPPED_BYTES", 256)
    name, media, data = SAMPLES["docx"]

    with pytest.raises(FileRefused) as caught:
        convert("docx", data, part(name, data, media))

    assert caught.value.status_code == 413
    assert "MiB cap" in caught.value.message


# --- XML ---------------------------------------------------------------------


@pytest.fixture
def secret_file(tmp_path: Any) -> Any:
    path = tmp_path / "secret.txt"
    path.write_text("TOPSECRET-VALUE")
    return path


@pytest.mark.parametrize(
    "prolog",
    [
        pytest.param('<!DOCTYPE d [<!ENTITY x SYSTEM "file://{secret}">]>', id="xxe-file"),
        pytest.param('<!DOCTYPE d SYSTEM "http://127.0.0.1:9/evil.dtd">', id="external-dtd"),
        pytest.param(
            '<!DOCTYPE d [<!ENTITY % p SYSTEM "file://{secret}"> %p;]>', id="parameter-entity"
        ),
        pytest.param(
            "<!DOCTYPE d ["
            '<!ENTITY a "aaaaaaaaaa">'
            '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
            '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">'
            "]>",
            id="billion-laughs",
        ),
    ],
)
def test_xml_with_a_dtd_or_entity_is_refused_before_it_is_parsed(
    prolog: str, secret_file: Any
) -> None:
    body = text("&x;" if "ENTITY x" in prolog else "&c;" if "ENTITY c" in prolog else "hi")
    hostile = docx(document(body, prolog.format(secret=secret_file)))

    refused = refusal(part("hostile.docx", hostile))

    assert refused.status_code == 415
    assert "DTD" in refused.message
    assert "TOPSECRET" not in refused.message


def test_an_entity_in_a_workbooks_shared_strings_is_refused(secret_file: Any) -> None:
    workbook = (
        f'<?xml version="1.0"?><workbook xmlns="{_S_NS}" xmlns:r="{_R_NS}"><sheets>'
        '<sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    shared = (
        f'<?xml version="1.0"?><!DOCTYPE sst [<!ENTITY x SYSTEM "file://{secret_file}">]>'
        f'<sst xmlns="{_S_NS}"><si><t>&x;</t></si></sst>'
    )
    sheet = (
        f'<?xml version="1.0"?><worksheet xmlns="{_S_NS}"><sheetData>'
        '<row r="1"><c r="A1" t="s"><v>0</v></c></row></sheetData></worksheet>'
    )
    hostile = _zip(
        {
            "[Content_Types].xml": _content_types("/xl/workbook.xml", _XLSX_TYPES),
            "xl/workbook.xml": workbook,
            "xl/_rels/workbook.xml.rels": _rels({"rId1": "worksheets/sheet1.xml"}),
            "xl/sharedStrings.xml": shared,
            "xl/worksheets/sheet1.xml": sheet,
        }
    )

    refused = refusal(part("hostile.xlsx", hostile))

    assert refused.status_code == 415
    assert "TOPSECRET" not in refused.message


# --- Malformed files -----------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "data"),
    [
        pytest.param("garbage.docx", b"not a zip at all", id="docx-garbage"),
        pytest.param("garbage.xlsx", b"PK\x03\x04truncated", id="xlsx-truncated-header"),
        pytest.param("garbage.pptx", b"\x00" * 64, id="pptx-zeros"),
        pytest.param("garbage.pdf", b"%PDF-1.4\nnot really", id="pdf-garbage"),
        pytest.param(
            "half.docx", SAMPLES["docx"][2][: len(SAMPLES["docx"][2]) // 2], id="docx-cut"
        ),
        pytest.param("empty.docx", _zip({"other.xml": "<a/>"}), id="docx-no-document"),
        pytest.param("broken.docx", docx("<w:document><unclosed>"), id="docx-bad-xml"),
        pytest.param(
            "orphan.xlsx",
            _zip(
                {
                    "xl/workbook.xml": (
                        f'<workbook xmlns="{_S_NS}" xmlns:r="{_R_NS}"><sheets>'
                        '<sheet name="S" sheetId="1" r:id="rId9"/></sheets></workbook>'
                    ),
                    "xl/_rels/workbook.xml.rels": _rels({}),
                }
            ),
            id="xlsx-missing-sheet",
        ),
    ],
)
def test_a_malformed_file_is_refused_cleanly(name: str, data: bytes) -> None:
    refused = refusal(part(name, data))

    assert 400 <= refused.status_code < 500
    assert name in refused.message


def test_a_malformed_pdf_passed_through_natively_is_refused_cleanly() -> None:
    refused = refusal(part("garbage.pdf", b"%PDF-1.4\nnot really"), frozenset({"pdf"}))

    assert refused.status_code == 400


# --- Isolation -------------------------------------------------------------------


def _worker(monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    monkeypatch.setattr(files, "_WORKER", [sys.executable, "-c", code])


def test_a_conversion_that_hangs_is_stopped_and_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _worker(monkeypatch, "import time; time.sleep(60)")
    monkeypatch.setattr(files, "CONVERT_TIMEOUT_S", 1.0)
    name, media, data = SAMPLES["docx"]

    started = time.monotonic()
    refused = refusal(part(name, data, media))

    assert time.monotonic() - started < 10
    assert refused.status_code == 422
    assert "longer than 1 seconds" in refused.message


def crashed(file: FileContent) -> ConversionFailed:
    with pytest.raises(ConversionFailed) as caught:
        fit_files(request(file), frozenset())
    assert not isinstance(caught.value, FileRefused)
    return caught.value


def test_a_converter_that_crashes_is_an_infrastructure_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _worker(monkeypatch, "import os; os.abort()")
    name, media, data = SAMPLES["xlsx"]

    failed = crashed(part(name, data, media))

    assert failed.status_code == 500
    assert "infrastructure error" in failed.message


def test_an_unexpected_error_in_the_converter_is_an_infrastructure_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _worker(
        monkeypatch,
        "import plural.files as f; f.convert = lambda *a: 1 / 0; "
        "from plural._file_worker import main; main()",
    )
    name, media, data = SAMPLES["docx"]

    failed = crashed(part(name, data, media))

    assert failed.status_code == 500
    assert "ZeroDivisionError" in failed.message


def test_a_converter_that_cannot_start_is_an_infrastructure_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(files, "_WORKER", ["/nonexistent/python"])
    name, media, data = SAMPLES["docx"]

    assert crashed(part(name, data, media)).status_code == 500


@pytest.mark.skipif(sys.platform != "linux", reason="RLIMIT_AS is enforced on Linux")
def test_a_conversion_over_the_memory_cap_is_refused_with_413(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _worker(
        monkeypatch,
        "import plural.files as f; f.convert = lambda *a: bytearray(2**33); "
        "from plural._file_worker import main; main()",
    )
    name, media, data = SAMPLES["pptx"]

    refused = refusal(part(name, data, media))

    assert refused.status_code == 413
    assert "more than 1024 MiB" in refused.message


def test_a_client_call_with_a_crashed_conversion_raises_it_and_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    from plural.providers.openai_compatible import FireworksProvider
    from plural.routing.router import Router

    _worker(monkeypatch, "import os; os.abort()")
    seen: list[httpx.Request] = []
    provider = FireworksProvider("key")
    provider._client = httpx.Client(
        base_url=provider.config.base_url,
        transport=httpx.MockTransport(lambda req: seen.append(req) or httpx.Response(500)),
    )
    router = Router({"fireworks": provider}, retry_backoff_s=0)
    name, media, data = SAMPLES["docx"]
    sent = request(part(name, data, media)).model_copy(
        update={"model": "deepseek/deepseek-v4-flash"}
    )

    with pytest.raises(ConversionFailed) as caught:
        router.chat(sent)

    assert caught.value.status_code == 500
    assert seen == []


def test_the_converter_never_sees_the_callers_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLURAL_API_KEY", "sekrit-key")
    monkeypatch.setenv("OPENAI_API_KEY", "sekrit-key")
    _worker(
        monkeypatch,
        "import json, os, sys; sys.stdin.buffer.read(); "
        "seen = [k for k, v in os.environ.items() if 'sekrit' in v]; "
        "print(json.dumps({'text': repr(seen), 'pages': None, 'converter': 'probe'}))",
    )
    name, media, data = SAMPLES["docx"]

    fitted, (record,) = fit_files(request(part(name, data, media)), frozenset())

    sent = fitted.messages[0].content[1]
    assert isinstance(sent, TextContent)
    assert "[]" in sent.text
    assert record.converter == "probe"


# --- No execution ------------------------------------------------------------------


def test_macros_embedded_objects_and_external_links_are_never_followed() -> None:
    rels = (
        '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/'
        'package/2006/relationships">'
        '<Relationship Id="rId1" Type="x" Target="vbaProject.bin"/>'
        '<Relationship Id="rId2" Type="x" Target="embeddings/oleObject1.bin"/>'
        '<Relationship Id="rId3" Type="x" Target="http://127.0.0.1:9/x" TargetMode="External"/>'
        "</Relationships>"
    )
    hostile = docx(
        document(text("Only this text.")),
        {
            "word/vbaProject.bin": b'Sub AutoOpen(): Shell "calc": End Sub',
            "word/embeddings/oleObject1.bin": b"\xd0\xcf\x11\xe0 OLE payload",
            "word/_rels/document.xml.rels": rels,
        },
    )

    fitted, (record,) = fit_files(request(part("macro.docx", hostile)), frozenset())

    sent = fitted.messages[0].content[1]
    assert isinstance(sent, TextContent)
    assert "Only this text." in sent.text
    assert "AutoOpen" not in sent.text and "OLE" not in sent.text
    assert record.handling == "converted"


def test_formulas_are_read_as_cached_values_never_evaluated() -> None:
    workbook = (
        f'<?xml version="1.0"?><workbook xmlns="{_S_NS}" xmlns:r="{_R_NS}"><sheets>'
        '<sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    sheet = (
        f'<?xml version="1.0"?><worksheet xmlns="{_S_NS}"><sheetData><row r="1">'
        '<c r="A1" t="str"><f>WEBSERVICE("http://127.0.0.1:9/")</f><v>cached</v></c>'
        '<c r="B1"><f>1+1</f></c>'
        '<c r="C1"><f>2*21</f><v>42</v></c>'
        "</row></sheetData></worksheet>"
    )
    book = _zip(
        {
            "xl/workbook.xml": workbook,
            "xl/_rels/workbook.xml.rels": _rels({"rId1": "worksheets/sheet1.xml"}),
            "xl/worksheets/sheet1.xml": sheet,
        }
    )

    fitted, _ = fit_files(request(part("formulas.xlsx", book)), frozenset())

    sent = fitted.messages[0].content[1]
    assert isinstance(sent, TextContent)
    assert "cached,,42" in sent.text
    assert "WEBSERVICE" not in sent.text and "1+1" not in sent.text


def test_a_sheet_that_points_outside_the_archive_is_refused() -> None:
    workbook = (
        f'<?xml version="1.0"?><workbook xmlns="{_S_NS}" xmlns:r="{_R_NS}"><sheets>'
        '<sheet name="S" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    rels = (
        '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/'
        'package/2006/relationships"><Relationship Id="rId1" Type="x" '
        'Target="http://127.0.0.1:9/sheet.xml" TargetMode="External"/></Relationships>'
    )
    book = _zip({"xl/workbook.xml": workbook, "xl/_rels/workbook.xml.rels": rels})

    refused = refusal(part("external.xlsx", book))

    assert refused.status_code == 400


# --- XML in every encoding the parser accepts -----------------------------------

ENCODINGS = {
    "utf-8-bom": ("utf-8", codecs.BOM_UTF8),
    "utf-16-le-bom": ("utf-16-le", codecs.BOM_UTF16_LE),
    "utf-16-be-bom": ("utf-16-be", codecs.BOM_UTF16_BE),
    "utf-16-le": ("utf-16-le", b""),
    "utf-16-be": ("utf-16-be", b""),
    "utf-32-le-bom": ("utf-32-le", codecs.BOM_UTF32_LE),
    "utf-32-be-bom": ("utf-32-be", codecs.BOM_UTF32_BE),
    "utf-32-le": ("utf-32-le", b""),
    "utf-32-be": ("utf-32-be", b""),
}
XXE = '<!DOCTYPE d [<!ENTITY x SYSTEM "file://{secret}">]>'
LAUGHS = (
    "<!DOCTYPE d ["
    '<!ENTITY a "aaaaaaaaaa">'
    '<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
    '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">'
    "]>"
)


def encoded(name: str, prolog: str, body: str) -> bytes:
    codec, bom = ENCODINGS[name]
    label = codec.removesuffix("-le").removesuffix("-be").upper()
    xml = f'<?xml version="1.0" encoding="{label}"?>{prolog}' + document(body).split("?>", 1)[1]
    return bom + xml.encode(codec)


def _parser_must_not_run(monkeypatch: pytest.MonkeyPatch) -> None:
    def parser_ran(text: str) -> Any:
        raise AssertionError("the parser ran on a document the guard should have refused")

    monkeypatch.setattr(files, "_build_tree", parser_ran)


def _without_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "_DECLARATION_TEXT", re.compile(r"(?!)"))


@pytest.mark.parametrize("encoding", list(ENCODINGS))
def test_an_xml_part_in_any_unicode_encoding_still_converts(encoding: str) -> None:
    fitted, _ = fit_files(
        request(part("unicode.docx", docx(encoded(encoding, "", text("Grüße, 世界"))))),
        frozenset(),
    )

    sent = fitted.messages[0].content[1]
    assert isinstance(sent, TextContent)
    assert "Grüße, 世界" in sent.text


@pytest.mark.parametrize("encoding", list(ENCODINGS))
@pytest.mark.parametrize(("attack", "body"), [(XXE, "&x;"), (LAUGHS, "&c;")], ids=["xxe", "laughs"])
def test_a_declaration_in_any_unicode_encoding_is_refused_before_the_parser_runs(
    monkeypatch: pytest.MonkeyPatch, secret_file: Any, encoding: str, attack: str, body: str
) -> None:
    hostile = docx(encoded(encoding, attack.format(secret=secret_file), text(body)))
    _parser_must_not_run(monkeypatch)

    with pytest.raises(FileRefused) as caught:
        convert("docx", hostile, part("hostile.docx", hostile))

    assert caught.value.status_code == 415
    assert "DTD" in caught.value.message
    assert "TOPSECRET" not in caught.value.message


@pytest.mark.parametrize("encoding", list(ENCODINGS))
@pytest.mark.parametrize(("attack", "body"), [(XXE, "&x;"), (LAUGHS, "&c;")], ids=["xxe", "laughs"])
def test_the_parser_refuses_a_declaration_the_guard_missed(
    monkeypatch: pytest.MonkeyPatch, secret_file: Any, encoding: str, attack: str, body: str
) -> None:
    hostile = docx(encoded(encoding, attack.format(secret=secret_file), text(body)))
    _without_guard(monkeypatch)

    with pytest.raises(FileRefused) as caught:
        convert("docx", hostile, part("hostile.docx", hostile))

    assert caught.value.status_code == 415
    assert "TOPSECRET" not in caught.value.message
    assert "aaaaaaaaaa" not in caught.value.message


@pytest.mark.parametrize("attack", ["xxe", "laughs"])
def test_a_utf16_attack_is_refused_through_the_isolated_converter(
    secret_file: Any, attack: str
) -> None:
    prolog, body = (XXE, "&x;") if attack == "xxe" else (LAUGHS, "&c;")
    hostile = docx(encoded("utf-16-le-bom", prolog.format(secret=secret_file), text(body)))

    refused = refusal(part("hostile.docx", hostile))

    assert refused.status_code == 415
    assert "TOPSECRET" not in refused.message


@pytest.mark.parametrize("codec", ["iso-8859-1", "windows-1252", "iso-8859-15"])
def test_an_xxe_in_a_part_that_declares_a_single_byte_encoding_is_refused(
    monkeypatch: pytest.MonkeyPatch, secret_file: Any, codec: str
) -> None:
    xml = (
        f'<?xml version="1.0" encoding="{codec}"?>{XXE.format(secret=secret_file)}'
        + document(text("caf\u00e9 &x;")).split("?>", 1)[1]
    )
    hostile = docx(xml.encode(codec))

    _parser_must_not_run(monkeypatch)
    with pytest.raises(FileRefused) as guarded:
        convert("docx", hostile, part("latin.docx", hostile))
    monkeypatch.undo()
    _without_guard(monkeypatch)
    with pytest.raises(FileRefused) as parsed:
        convert("docx", hostile, part("latin.docx", hostile))

    for caught in (guarded, parsed):
        assert caught.value.status_code == 415
        assert "TOPSECRET" not in caught.value.message
    assert refusal(part("latin.docx", hostile)).status_code == 415


def test_a_declaration_hidden_in_utf7_is_refused_by_its_encoding(secret_file: Any) -> None:
    xml = (
        f'<?xml version="1.0" encoding="UTF-7"?>{XXE.format(secret=secret_file)}'
        + (document(text("&x;")).split("?>", 1)[1])
    )
    hostile = docx(xml.encode("utf-7"))

    refused = refusal(part("utf7.docx", hostile))

    assert refused.status_code == 415
    assert "UTF-7" in refused.message


def test_a_single_byte_part_without_an_attack_still_converts() -> None:
    xml = (
        '<?xml version="1.0" encoding="windows-1252"?>'
        + document(text("caf\u00e9 \u20ac5")).split("?>", 1)[1]
    )

    fitted, _ = fit_files(request(part("latin.docx", docx(xml.encode("cp1252")))), frozenset())

    sent = fitted.messages[0].content[1]
    assert isinstance(sent, TextContent)
    assert "caf\u00e9 \u20ac5" in sent.text
