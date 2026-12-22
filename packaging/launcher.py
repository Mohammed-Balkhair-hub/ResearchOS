"""Desktop entry point (bundled by PyInstaller into ResearchOS.app / ResearchOS.exe).

Starts the FastAPI backend on a free local port in a background thread and shows it in a native
window (WKWebView on macOS, WebView2 on Windows) through pywebview. If no webview is available
the default browser is opened instead and the process keeps serving until it is quit.

    --headless    serve without opening a window (also RESEARCHOS_HEADLESS=1)
    --selfcheck   print the bundled component versions and exit
    --parse-pdf <pdf> <out.md> <parser>
                  parse one PDF and exit; the server runs this as a child process for each PDF
"""

from __future__ import annotations

import multiprocessing
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
for candidate in (ROOT / "backend", ROOT):
    if (candidate / "core").is_dir() and str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))


def _redirect_output() -> None:
    """Windowed apps have no console (sys.stdout is None on Windows); log to the data directory."""
    from core import config

    log = open(config.data_dir() / "researchos.log", "a", buffering=1, encoding="utf-8", errors="replace")
    if sys.stdout is None or not getattr(sys.stdout, "isatty", lambda: False)():
        sys.stdout = log
    if sys.stderr is None or not getattr(sys.stderr, "isatty", lambda: False)():
        sys.stderr = log


def _pick_port(preferred: int) -> int:
    """Keep the well-known port when it is free (so the iPad URL stays stable), else any free one."""
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            # Without this the well-known port looks busy for a while after the app was just quit,
            # and a quick relaunch would move to a random port (breaking a bookmarked iPad address).
            if os.name == "posix":
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    return preferred


def _selfcheck() -> int:
    """Print what the bundle contains and exit; used to verify a build without opening a window."""
    import importlib
    import json

    import main as backend

    report: dict[str, object] = {"frozen": bool(getattr(sys, "frozen", False)), "frontend": str(backend.frontend_dir() or "")}
    for name in ("webview", "pymupdf", "pymupdf4llm", "networkx", "segno", "anthropic", "openai", "google.genai", "uvicorn"):
        try:
            module = importlib.import_module(name)
            report[name] = getattr(module, "__version__", "ok")
        except Exception as exc:  # report, do not crash: the point is to see what is missing
            report[name] = f"MISSING ({type(exc).__name__}: {exc})"
    print(json.dumps(report, indent=2), file=sys.__stdout__ or sys.stdout)
    return 0 if report["frontend"] and not any(str(v).startswith("MISSING") for v in report.values()) else 1


def run() -> None:
    multiprocessing.freeze_support()
    if "--parse-pdf" in sys.argv:  # before anything heavy is imported: this runs once per PDF
        from core import pdf_worker

        at = sys.argv.index("--parse-pdf")
        sys.exit(pdf_worker.main(sys.argv[at + 1 : at + 4]))
    if "--selfcheck" in sys.argv:
        sys.exit(_selfcheck())
    headless = "--headless" in sys.argv or os.environ.get("RESEARCHOS_HEADLESS") == "1"
    _redirect_output()
    from core import config

    import main as backend

    port = int(os.environ.get("RESEARCHOS_PORT") or _pick_port(config.DEFAULT_PORT))
    ready = threading.Event()
    url_holder: dict[str, str] = {}

    def on_ready(url: str) -> None:
        url_holder["url"] = url
        ready.set()

    server = threading.Thread(target=backend.serve, kwargs={"port": port, "on_ready": on_ready}, daemon=True, name="researchos-server")
    server.start()
    if not ready.wait(timeout=60):
        sys.exit("ResearchOS: the local server did not start within 60 seconds. See researchos.log in the data directory.")
    url = url_holder["url"]

    try:
        import webview  # pywebview
    except ImportError:
        webview = None

    if headless:
        # Server only (for example to keep serving an iPad with no window open). Stop with Ctrl+C or by quitting.
        print(f"ResearchOS is serving at {url} (headless).", file=sys.__stdout__ or sys.stdout, flush=True)
        try:
            while server.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
        return
    if webview is not None and os.environ.get("RESEARCHOS_BROWSER") != "1":
        webview.create_window("ResearchOS", url, width=1440, height=920, min_size=(900, 600), text_select=True)
        webview.start()  # blocks until the window is closed
        return
    webbrowser.open(url)
    try:
        while server.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    run()
