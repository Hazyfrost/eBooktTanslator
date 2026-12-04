from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if getattr(sys, "frozen", False):
    exe_dir = Path(sys.executable).resolve().parent
    candidate = exe_dir / "data"
    if not candidate.exists() and (exe_dir.parent / "data").exists():
        candidate = exe_dir.parent / "data"
    os.environ.setdefault("ET_DATA_DIR", str(candidate))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from native_qt.window import run


if __name__ == "__main__":
    raise SystemExit(run())
