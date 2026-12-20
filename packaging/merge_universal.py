"""Merge an arm64 and an x86_64 ResearchOS.app into one universal2 bundle.

    python packaging/merge_universal.py <arm64.app> <x86_64.app> <output.app>

The arm64 bundle is copied as the base. Every Mach-O file that exists in both bundles is replaced
by a `lipo -create` of the two slices. Files that exist in only one bundle are kept as they are
and reported, since they will only work on that architecture.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

MACHO_MAGIC = {b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"}


def is_macho(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as fh:
        return fh.read(4) in MACHO_MAGIC


def archs(path: Path) -> set[str]:
    out = subprocess.run(["lipo", "-archs", str(path)], capture_output=True, text=True)
    return set(out.stdout.split()) if out.returncode == 0 else set()


def main() -> None:
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    arm, intel, out = (Path(p) for p in sys.argv[1:])
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(arm, out, symlinks=True)

    merged, single = 0, []
    for file in out.rglob("*"):
        if not is_macho(file):
            continue
        other = intel / file.relative_to(out)
        if not is_macho(other):
            single.append(str(file.relative_to(out)))
            continue
        have = archs(file)
        if {"arm64", "x86_64"} <= have:
            continue
        subprocess.run(["lipo", "-create", str(file), str(other), "-output", str(file)], check=True)
        merged += 1

    # Files only the Intel build has (rare: architecture-specific helper libraries).
    for file in intel.rglob("*"):
        target = out / file.relative_to(intel)
        if file.is_file() and not file.is_symlink() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target)
            if is_macho(file):
                single.append(str(file.relative_to(intel)))

    print(f"Merged {merged} binaries into universal2.")
    if single:
        print(f"{len(single)} single-architecture binaries were kept as-is, e.g.:")
        for name in single[:10]:
            print("  ", name)


if __name__ == "__main__":
    main()
