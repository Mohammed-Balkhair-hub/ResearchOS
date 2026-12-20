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

if __name__ == "__main__":
    main.serve()
