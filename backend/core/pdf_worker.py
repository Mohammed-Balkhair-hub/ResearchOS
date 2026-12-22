"""Parse one PDF to Markdown, in a process of its own.

The PDF library holds Python's global lock while it works. Parsed inside the server process, a
slow PDF stops the window and the server from doing anything until it is done, and a
pathological one (hundreds of large embedded images) freezes the app for good. So the server
starts this module as a child process for each PDF and kills it when it takes too long:

    python -m core.pdf_worker <pdf> <out.md> <parser>
    ResearchOS --parse-pdf <pdf> <out.md> <parser>        (the bundled app)

`parser` is "pymupdf4llm", "marker", or "plain": the text layer as it is, with no layout
analysis, which is what a PDF gets when the full parse ran out of time.

Only the standard library is imported at module level, so the child starts quickly.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

MAX_PAGES = 60
# Above this many pixels of embedded images, the images are blanked before parsing. The parser
# re-encodes every image it meets although only the text is kept, and on a figure-heavy paper
# that is where all the time goes (one 31-page paper with 377 images: over seven minutes with
# them, one minute without, same text).
HEAVY_IMAGE_PIXELS = 30_000_000


def marker_available() -> bool:
    try:
        return importlib.util.find_spec("marker") is not None
    except (ImportError, ValueError):
        return False


def _pymupdf():
    try:
        import pymupdf
    except ImportError:  # PyMuPDF before 1.24.3 is importable only under its historical name
        import fitz as pymupdf
    try:
        pymupdf.set_messages(path=os.devnull)  # the parser is chatty on stdout
    except Exception:
        pass
    return pymupdf


def blank_heavy_images(doc, pages: list[int], limit: int = HEAVY_IMAGE_PIXELS) -> int:
    """Replace the document's embedded images with empty ones, in memory, when together they are
    larger than `limit` pixels. Each image keeps its place on the page, so the layout the parser
    sees is unchanged. Returns how many were blanked."""
    found: dict[int, int] = {}
    owner: dict[int, int] = {}
    for number in pages:
        try:
            for image in doc[number].get_images(full=True):
                found[image[0]] = int(image[2]) * int(image[3])
                owner.setdefault(image[0], number)
        except Exception:
            continue
    if sum(found.values()) <= limit:
        return 0
    blanked = 0
    for xref, number in owner.items():
        try:
            doc[number].delete_image(xref)
            blanked += 1
        except Exception:
            continue  # an image that cannot be replaced is parsed as it is
    return blanked


def to_markdown(pdf_path: Path, parser: str) -> str:
    if parser == "marker" and marker_available():
        try:
            from marker.converters.pdf import PdfConverter
            from marker.models import create_model_dict
            from marker.output import text_from_rendered

            rendered = PdfConverter(artifact_dict=create_model_dict())(str(pdf_path))
            text, _, _ = text_from_rendered(rendered)
            if text and text.strip():
                return text
        except Exception:
            pass  # fall back to the default parser
    pymupdf = _pymupdf()
    with pymupdf.open(str(pdf_path)) as doc:
        pages = list(range(min(doc.page_count, MAX_PAGES)))
        if parser == "plain":
            return "\n\n".join(doc[number].get_text("text", flags=pymupdf.TEXTFLAGS_TEXT) for number in pages)
        import pymupdf4llm

        blank_heavy_images(doc, pages)
        # OCR is off: research PDFs carry a text layer, and OCR is slow and needs extra binaries.
        # Older parser versions do not know every keyword, so fall back progressively.
        for kwargs in ({"show_progress": False, "use_ocr": False}, {"show_progress": False}, {}):
            try:
                return pymupdf4llm.to_markdown(doc, pages=pages, **kwargs)
            except TypeError:
                continue
    return ""


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        return 2
    pdf_path, out_path, parser = argv
    try:
        os.nice(10)  # the window and the server go first
    except (AttributeError, OSError):
        pass
    try:
        text = to_markdown(Path(pdf_path), parser)
    except Exception:
        return 1
    Path(out_path).write_text(text or "", "utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
