"""Draw the SAM Daybook icon with the standard library only (math, struct, zlib).

A teal (#0D9488) rounded square holding a white page with teal text lines,
anti-aliased with signed distance fields. Each size is drawn on its own grid so
the small icons stay sharp. Writes:

    web/icons/daybook.png   256 px
    web/icons/daybook.ico   16, 32, 48, and 256 px PNG entries

Run: .venv\\Scripts\\python.exe scripts\\make_icon.py
"""
from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path
from typing import List, Sequence, Tuple

APP_DIR = Path(__file__).resolve().parent.parent
OUT_DIR = APP_DIR / "web" / "icons"
TEAL = (0x0D, 0x94, 0x88)
WHITE = (0xFF, 0xFF, 0xFF)
ICO_SIZES = (16, 32, 48, 256)

Box = Tuple[float, float, float, float, float]   # center x, center y, half width, half height, corner radius


def rounded_box(px: float, py: float, box: Box) -> float:
    """Signed distance in pixels from (px, py) to a rounded rectangle (negative inside)."""
    cx, cy, hw, hh, r = box
    qx = abs(px - cx) - hw + r
    qy = abs(py - cy) - hh + r
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - r


def coverage(distance: float) -> float:
    """How much of a pixel lies inside a shape whose edge is `distance` px from the pixel center."""
    return min(1.0, max(0.0, 0.5 - distance))


def edges(left: float, top: float, right: float, bottom: float, radius: float) -> Box:
    return ((left + right) / 2, (top + bottom) / 2, (right - left) / 2, (bottom - top) / 2, radius)


def shapes(size: int) -> Tuple[Box, Box, List[Box]]:
    """Background square, page, and text lines for one icon size.

    Edges sit on whole pixels so the 16 and 32 px icons stay sharp; only the
    rounded corners are anti-aliased.
    """
    s = size
    margin = max(1, round(s * 0.03))
    background = edges(margin, margin, s - margin, s - margin, s * 0.22)
    left, top, right, bottom = round(s * 0.28), round(s * 0.20), round(s * 0.72), round(s * 0.80)
    page = edges(left, top, right, bottom, round(s * 0.04))
    count = 4 if s >= 48 else 3
    thick = max(1, round(s * 0.05))
    step = max(thick + 1, round(s * 0.12))
    first = top + round((bottom - top - (count - 1) * step - thick) / 2)
    inset = round((right - left) * 0.18)
    x0, x1 = left + inset, right - inset
    cap = thick / 2 if thick >= 4 else 0.0
    lines: List[Box] = []
    for i in range(count):
        end = x0 + round((x1 - x0) * 0.6) if i == count - 1 else x1    # last line shorter
        y = first + i * step
        lines.append(edges(x0, y, end, y + thick, cap))
    return background, page, lines


def render(size: int) -> bytes:
    """Raw PNG scanlines (filter byte 0, then RGBA) for one size."""
    background, page, lines = shapes(size)
    out = bytearray()
    for y in range(size):
        out.append(0)
        py = y + 0.5
        for x in range(size):
            px = x + 0.5
            alpha = coverage(rounded_box(px, py, background))
            if alpha <= 0.0:
                out += b"\x00\x00\x00\x00"
                continue
            white = coverage(rounded_box(px, py, page))
            if white > 0.0:
                ink = max(coverage(rounded_box(px, py, line)) for line in lines)
                white *= 1.0 - ink
            rgb = [round(t + (w - t) * white) for t, w in zip(TEAL, WHITE)]
            out += bytes(rgb + [round(255 * alpha)])
    return bytes(out)


def png_bytes(size: int, raw: bytes) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)   # 8-bit RGBA, no interlace
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def ico_bytes(images: Sequence[Tuple[int, bytes]]) -> bytes:
    """ICO container with PNG-compressed entries (Windows Vista and later)."""
    head = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, blobs = b"", b""
    for size, png in images:
        dim = 0 if size >= 256 else size            # 0 means 256 in the directory entry
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
        blobs += png
    return head + entries + blobs


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    pngs = {size: png_bytes(size, render(size)) for size in ICO_SIZES}
    (OUT_DIR / "daybook.png").write_bytes(pngs[256])
    (OUT_DIR / "daybook.ico").write_bytes(ico_bytes([(size, pngs[size]) for size in ICO_SIZES]))
    print(f"Wrote {OUT_DIR / 'daybook.png'} and {OUT_DIR / 'daybook.ico'} ({', '.join(map(str, ICO_SIZES))} px)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
