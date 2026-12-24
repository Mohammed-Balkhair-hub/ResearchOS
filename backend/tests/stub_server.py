"""Run the real server with the stub LLM, for UI work without an API key.

    RESEARCHOS_DATA_DIR=/tmp/researchos-demo .venv/bin/python backend/tests/stub_server.py

Use a throw-away data directory: everything the stub "extracts" is synthetic placeholder text.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "tests"))

if not os.environ.get("RESEARCHOS_DATA_DIR"):
    sys.exit("Set RESEARCHOS_DATA_DIR to a scratch directory first; the stub must not write into your real library.")

import main  # noqa: E402
from fake_llm import FakeLLM  # noqa: E402

main.LLMClient = FakeLLM  # type: ignore[misc,assignment]

# Zotero is pretended too, so the sync can be tried without an account: any key but "wrong" is
# accepted. The first time a PDF arrives, the pretend reader annotates it in "Zotero".
from core import zotero  # noqa: E402
from fake_zotero import FakeZotero  # noqa: E402


class _DemoZotero(FakeZotero):
    def handle(self, request):
        self.key = request.headers.get("Zotero-API-Key") if request.headers.get("Zotero-API-Key") not in (None, "wrong") else self.key
        return super().handle(request)

    def _file(self, key, request):
        first = not self.items.get(key, {}).get("data", {}).get("md5")
        response = super()._file(key, request)
        if first and response.status_code == 204:
            self.annotate(key, "highlight", {"pageIndex": 0, "rects": [[108, 560, 300, 572], [108, 548, 260, 560]]},
                          annotationText="(a passage highlighted in Zotero)", annotationComment="Highlighted in Zotero: come back to this.", annotationColor="#a28ae5")
            self.annotate(key, "ink", {"pageIndex": 0, "width": 2, "paths": [[330, 640, 360, 655, 390, 640, 420, 655, 450, 640]]}, annotationColor="#ff6666")
            self.annotate(key, "note", {"pageIndex": 0, "rects": [[520, 700, 542, 722]]}, annotationComment="A note pinned in Zotero.")
        return response


_demo_zotero = _DemoZotero()
zotero.make_client = _demo_zotero.client

if __name__ == "__main__":
    main.serve()
