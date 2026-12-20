"""Render the app icon set from frontend/public/icon.svg.

    python packaging/make_icons.py

Writes packaging/assets/ResearchOS.ico (Windows) and, on macOS, packaging/assets/ResearchOS.icns.
Uses PyMuPDF (already a backend dependency) for SVG rasterisation, so no extra tools are needed.
"""

from __future__ import annotations

import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
SVG = ROOT / "frontend" / "public" / "icon.svg"
OUT = ROOT / "packaging" / "assets"


def render(size: int) -> bytes:
    with pymupdf.open(str(SVG)) as doc:
        page = doc[0]
        zoom = size / max(page.rect.width, page.rect.height)
        return page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=True).tobytes("png")


def write_ico(path: Path, sizes: tuple[int, ...] = (16, 24, 32, 48, 64, 128, 256)) -> None:
    """ICO container with PNG-compressed entries (supported since Windows Vista)."""
    images = [(s, render(s)) for s in sizes]
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, blobs = b"", b""
    for size, png in images:
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), offset)
        blobs += png
        offset += len(png)
    path.write_bytes(header + entries + blobs)


def write_icns(path: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "ResearchOS.iconset"
        iconset.mkdir()
        for size in (16, 32, 128, 256, 512):
            (iconset / f"icon_{size}x{size}.png").write_bytes(render(size))
            (iconset / f"icon_{size}x{size}@2x.png").write_bytes(render(size * 2))
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(path)], check=True)


def main() -> None:
    if not SVG.exists():
        sys.exit(f"Missing {SVG}")
    OUT.mkdir(parents=True, exist_ok=True)
    write_ico(OUT / "ResearchOS.ico")
    print("wrote", OUT / "ResearchOS.ico")
    if sys.platform == "darwin" and shutil.which("iconutil"):
        write_icns(OUT / "ResearchOS.icns")
        print("wrote", OUT / "ResearchOS.icns")


if __name__ == "__main__":
    main()
