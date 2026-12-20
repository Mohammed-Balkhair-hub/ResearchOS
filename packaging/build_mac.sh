#!/usr/bin/env bash
# Build ResearchOS.app and ResearchOS.dmg.
#
#   packaging/build_mac.sh                 # native architecture of this Mac
#   packaging/build_mac.sh --arch x86_64   # Intel build (needs an x86_64 Python, e.g. under Rosetta)
#   packaging/build_mac.sh --arch universal2
#
# universal2 builds the app once per architecture and merges the two bundles with lipo, because
# several native dependencies (PyMuPDF, onnxruntime) publish per-architecture wheels only.
# It needs both an arm64 and an x86_64 Python 3.11+; point PYTHON_ARM64 / PYTHON_X86_64 at them.
#
# Output: dist/ResearchOS.app, dist/ResearchOS.dmg
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

ARCH="$(uname -m)"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --arch) ARCH="$2"; shift 2 ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

PYTHON_ARM64="${PYTHON_ARM64:-${PYTHON:-python3}}"
PYTHON_X86_64="${PYTHON_X86_64:-/usr/local/bin/python3}"

if [[ "${SKIP_FRONTEND:-0}" == "1" && -f frontend/dist/index.html ]]; then
  echo "==> Using the existing frontend build (SKIP_FRONTEND=1)"
else
  echo "==> Building the frontend"
  (cd frontend && npm ci --no-audit --no-fund && npm run build)
fi

# Run a command under the requested architecture (Rosetta when building x86_64 on Apple Silicon).
as_arch() {  # as_arch <arch> <command...>
  local arch="$1"; shift
  if [[ "$arch" == "x86_64" && "$(uname -m)" == "arm64" ]]; then
    arch -x86_64 "$@"
  else
    "$@"
  fi
}

build_one() {  # build_one <arch> <python> <dist dir>
  local arch="$1" python="$2" out="$3" venv="$ROOT/build/venv-$1"
  echo "==> Python environment for $arch"
  as_arch "$arch" "$python" -m venv "$venv"
  as_arch "$arch" "$venv/bin/python" -m pip install --quiet --upgrade pip
  as_arch "$arch" "$venv/bin/python" -m pip install --quiet -r backend/requirements.txt pyinstaller pywebview
  local built
  built="$(as_arch "$arch" "$venv/bin/python" -c 'import platform; print(platform.machine())')"
  if [[ "$built" != "$arch" ]]; then
    echo "Python at $python runs as $built, not $arch." >&2
    exit 1
  fi
  [[ -f packaging/assets/ResearchOS.icns ]] || as_arch "$arch" "$venv/bin/python" packaging/make_icons.py
  echo "==> PyInstaller ($arch)"
  RESEARCHOS_TARGET_ARCH="$arch" as_arch "$arch" "$venv/bin/python" -m PyInstaller --noconfirm --clean \
    --distpath "$out" --workpath "$ROOT/build/work-$arch" packaging/researchos.spec
}

rm -rf dist/ResearchOS.app dist/ResearchOS.dmg
mkdir -p dist build

case "$ARCH" in
  arm64)  build_one arm64 "$PYTHON_ARM64" "$ROOT/dist" ;;
  x86_64) build_one x86_64 "$([[ "$(uname -m)" == "x86_64" ]] && echo "${PYTHON:-python3}" || echo "$PYTHON_X86_64")" "$ROOT/dist" ;;
  universal2)
    build_one arm64 "$PYTHON_ARM64" "$ROOT/build/dist-arm64"
    build_one x86_64 "$PYTHON_X86_64" "$ROOT/build/dist-x86_64"
    echo "==> Merging into a universal2 bundle"
    "$ROOT/build/venv-arm64/bin/python" packaging/merge_universal.py \
      build/dist-arm64/ResearchOS.app build/dist-x86_64/ResearchOS.app dist/ResearchOS.app
    ;;
  *) echo "Unsupported --arch: $ARCH (use arm64, x86_64 or universal2)" >&2; exit 2 ;;
esac

rm -rf dist/ResearchOS  # PyInstaller's intermediate onedir folder; the .app contains everything

echo "==> Ad-hoc code signature"
# Replace "-" with a Developer ID identity (and notarise) to distribute outside your own machines.
codesign --force --deep --sign "${CODESIGN_IDENTITY:--}" dist/ResearchOS.app

echo "==> Disk image"
STAGE="$(mktemp -d)"
cp -R dist/ResearchOS.app "$STAGE/"
ln -s /Applications "$STAGE/Applications"
hdiutil create -quiet -volname ResearchOS -srcfolder "$STAGE" -ov -format UDZO dist/ResearchOS.dmg
rm -rf "$STAGE"

echo
echo "Built dist/ResearchOS.app ($(lipo -archs dist/ResearchOS.app/Contents/MacOS/ResearchOS)) and dist/ResearchOS.dmg"
