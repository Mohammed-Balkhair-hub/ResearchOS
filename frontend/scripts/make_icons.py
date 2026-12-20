"""Render the PWA / iOS icons from public/icon.svg using PyMuPDF.

    ../.venv/bin/python scripts/make_icons.py
"""
from pathlib import Path

import pymupdf

PUBLIC = Path(__file__).resolve().parent.parent / "public"
SVG = (PUBLIC / "icon.svg").read_text(encoding="utf-8")

# Maskable icons must keep the artwork inside the centre 80% "safe zone" and bleed the
# background to the edges, so the rounded tile is replaced by a full-bleed square and the
# artwork is scaled down around the centre.
MASKABLE = (
    SVG.replace('<rect width="512" height="512" rx="112" fill="#194F6B"/>',
                '<rect width="512" height="512" fill="#194F6B"/><g transform="translate(51.2 51.2) scale(0.8)">')
    .replace("</svg>", "</g></svg>")
)
# iOS applies its own corner mask and renders transparency as black: use a square tile.
SQUARE = SVG.replace('rx="112" ', "")


def render(svg: str, size: int, name: str, alpha: bool) -> None:
    doc = pymupdf.open(stream=svg.encode("utf-8"), filetype="svg")
    page = doc[0]
    zoom = size / page.rect.width
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=alpha)
    pix.save(PUBLIC / name)
    print(f"{name}: {pix.width}x{pix.height}")


if __name__ == "__main__":
    render(SVG, 192, "pwa-192.png", alpha=True)
    render(SVG, 512, "pwa-512.png", alpha=True)
    render(MASKABLE, 512, "pwa-maskable-512.png", alpha=False)
    render(SQUARE, 180, "apple-touch-icon.png", alpha=False)
    render(SVG, 64, "favicon.png", alpha=True)
