# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec shared by build_mac.sh and build_win.ps1.
#
#   pyinstaller --noconfirm packaging/researchos.spec
#
# Environment:
#   RESEARCHOS_TARGET_ARCH   macOS only: arm64 | x86_64 (default: the running interpreter's arch)

import os
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - SPECPATH is injected by PyInstaller
DIST = ROOT / "frontend" / "dist"
if not (DIST / "index.html").exists():
    raise SystemExit("frontend/dist is missing. Run `npm ci && npm run build` in frontend/ first.")

datas = [(str(DIST), "frontend_dist")]
binaries = []
hiddenimports = ["main", "webview"] + collect_submodules("uvicorn") + collect_submodules("core", filter=lambda name: True)

# Packages that ship data files / native libraries PyInstaller's static analysis cannot see.
for package in ("pymupdf", "pymupdf4llm", "pymupdf_layout", "onnxruntime", "google.genai", "anthropic", "openai", "webview", "certifi"):
    try:
        d, b, h = collect_all(package)
    except Exception:
        continue
    datas += d
    binaries += b
    hiddenimports += h

icon_dir = ROOT / "packaging" / "assets"
icon = str(icon_dir / ("ResearchOS.icns" if sys.platform == "darwin" else "ResearchOS.ico"))
icon = icon if os.path.exists(icon) else None

a = Analysis(  # noqa: F821
    [str(ROOT / "packaging" / "launcher.py")],
    pathex=[str(ROOT / "backend")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest", "ruff", "marker"],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ResearchOS",
    console=False,
    icon=icon,
    target_arch=os.environ.get("RESEARCHOS_TARGET_ARCH") or None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="ResearchOS")  # noqa: F821

if sys.platform == "darwin":
    app = BUNDLE(  # noqa: F821
        coll,
        name="ResearchOS.app",
        icon=icon,
        bundle_identifier="app.researchos.desktop",
        info_plist={
            "CFBundleDisplayName": "ResearchOS",
            "CFBundleShortVersionString": "0.2.3",
            "NSHighResolutionCapable": True,
            "LSMinimumSystemVersion": "11.0",
            # The window loads http://127.0.0.1:<port>; allow plain HTTP to loopback / the LAN only.
            "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
            "NSLocalNetworkUsageDescription": "ResearchOS can serve its interface to your iPad on the local network.",
        },
    )
