"""Write the drawings example's one PDF sheet, A-201, byte for byte the same each time.

A 36 x 24 inch floor plan: rooms, doors, and a tag beside each door with its fire
rating in 6 pt text, readable when zoomed in and not on a whole-page image.

    uv run python scripts/make_drawings_sheet.py
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "examples/drawings/tasks/door-schedule/resources/A-201.pdf"
WIDTH, HEIGHT = 2592, 1728

# (tag, rating, x, y): each door's tag and fire rating, at the door.
DOORS = (
    ("D201", "90 MIN", 610, 1210),
    ("D202", "60 MIN", 1010, 1210),
    ("D203", "20 MIN", 1410, 1210),
    ("D204", "NONE", 1810, 1210),
    ("D205", "45 MIN", 810, 610),
    ("D206", "90 MIN", 1610, 610),
)
ROOMS = (
    (210, 1210, 800, 360, "201 STAIR"),
    (1010, 1210, 400, 360, "202 STORAGE"),
    (1410, 1210, 400, 360, "203 OFFICE"),
    (1810, 1210, 570, 360, "204 OFFICE"),
    (210, 250, 1200, 360, "205 ELECTRICAL"),
    (1410, 250, 970, 360, "206 STAIR"),
)


def _text(x: float, y: float, size: float, text: str) -> str:
    return f"BT /F1 {size} Tf {x} {y} Td ({text}) Tj ET"


def content() -> str:
    """The page's drawing operators.

    Returns:
        The content stream.
    """
    ops = ["0.6 w", "36 36 2520 1656 re S"]
    for x, y, w, h, label in ROOMS:
        ops.append(f"{x} {y} {w} {h} re S")
        ops.append(_text(x + 20, y + h - 30, 14, label))
    ops.append("0.3 w")
    for tag, rating, x, y in DOORS:
        # The door swing, and a tag with the rating under it.
        ops.append(f"{x} {y} m {x + 36} {y} l S")
        ops.append(f"{x} {y} m {x} {y - 36} l S")
        ops.append(f"{x + 12} {y + 3} 24 22 re S")
        ops.append(_text(x + 14, y + 17, 6, tag))
        ops.append(_text(x + 14, y + 6, 6, rating))
    ops.append("2208 72 312 120 re S")
    ops.append(_text(2220, 160, 18, "A-201"))
    ops.append(_text(2220, 130, 9, "SECOND FLOOR PLAN"))
    ops.append(_text(2220, 110, 6, "DOOR TAGS SHOW THE FIRE RATING UNDER THE TAG"))
    return "\n".join(ops)


def pdf() -> bytes:
    """The whole file.

    Returns:
        The PDF bytes.
    """
    stream = content().encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {WIDTH} {HEIGHT}] "
            "/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"
        ).encode(),
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


if __name__ == "__main__":
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_bytes(pdf())
    print(TARGET.relative_to(ROOT))
