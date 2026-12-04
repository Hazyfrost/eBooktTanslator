"""Sync shared backend Python modules from app/ into mobile-offline/.

Keeps mobile-offline/app/src/main/python/app/ aligned with app/ while
preserving mobile-specific static frontend files (app/static/*).

Usage:
    python scripts/sync_android.py          # copy changed/missing files
    python scripts/sync_android.py --check  # exit 1 if out of sync
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT / "app"
DST_DIR = ROOT / "mobile-offline" / "app" / "src" / "main" / "python" / "app"

# Frontend files under app/static/ have diverged for mobile layout/bridge
# and must NOT be overwritten wholesale.
EXCLUDED_PREFIXES = ("static/",)
EXCLUDED_NAMES = {"__pycache__"}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _iter_shared_files() -> list[Path]:
    files: list[Path] = []
    for p in sorted(SRC_DIR.rglob("*")):
        if not p.is_file():
            continue
        if any(part in EXCLUDED_NAMES for part in p.parts):
            continue
        if p.suffix == ".pyc":
            continue
        rel = p.relative_to(SRC_DIR).as_posix()
        if any(rel.startswith(prefix) for prefix in EXCLUDED_PREFIXES):
            continue
        files.append(p)
    return files


def find_drift() -> tuple[list[Path], list[Path]]:
    """Return (missing_in_android, differing_files) relative to SRC_DIR."""
    missing: list[Path] = []
    differing: list[Path] = []
    for src in _iter_shared_files():
        rel = src.relative_to(SRC_DIR)
        dst = DST_DIR / rel
        if not dst.exists():
            missing.append(rel)
        elif _sha256(src) != _sha256(dst):
            differing.append(rel)
    return missing, differing


def sync_files() -> int:
    missing, differing = find_drift()
    to_copy = missing + differing
    if not to_copy:
        print("Android Python copy is already in sync with app/.")
        return 0
    for rel in to_copy:
        src = SRC_DIR / rel
        dst = DST_DIR / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        tag = "ADD" if rel in missing else "SYNC"
        print(f"[{tag}] {rel.as_posix()}")
    print(f"Synced {len(to_copy)} file(s) to {DST_DIR.relative_to(ROOT)}.")
    return 0


def smoke_test() -> int:
    """Verify the Android Python copy compiles and imports cleanly."""
    android_py_root = ROOT / "mobile-offline" / "app" / "src" / "main" / "python"
    code = (
        "import importlib, pkgutil, typing, app; "
        "mods = [m.name for m in pkgutil.walk_packages(app.__path__, 'app.') "
        "if not m.name.endswith('.__main__') and not m.name.startswith('app.vendor.')]; "
        "[importlib.import_module(m) for m in mods]; "
        "import app.main; "
        "[typing.get_type_hints(r.endpoint) for r in app.main.app.routes if getattr(r, 'endpoint', None)]; "
        "print(f'Android smoke test OK: {len(mods)} modules imported, all route type hints resolved')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(android_py_root),
        capture_output=True,
        text=True,
    )
    if proc.stdout:
        print(proc.stdout.strip())
    if proc.returncode != 0:
        if proc.stderr:
            print(proc.stderr.strip(), file=sys.stderr)
        return proc.returncode
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync app/ Python code to mobile-offline.")
    parser.add_argument("--check", action="store_true",
                        help="Check for drift without modifying files (exit 1 if out of sync).")
    parser.add_argument("--no-smoke", action="store_true",
                        help="Skip import smoke test after sync.")
    args = parser.parse_args()

    if args.check:
        missing, differing = find_drift()
        if not missing and not differing:
            print("OK: Android Python copy is in sync with app/.")
            return 0
        for rel in missing:
            print(f"MISSING_IN_ANDROID: {rel.as_posix()}")
        for rel in differing:
            print(f"DIFF: {rel.as_posix()}")
        return 1

    rc = sync_files()
    if rc != 0:
        return rc
    if not args.no_smoke:
        return smoke_test()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
