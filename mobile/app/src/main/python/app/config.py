"""Global configuration. All values can be overridden with environment variables.

Runtime connection settings (provider / key / model / proxy) are editable from
the UI and live in app/connections.py; the values below are only startup defaults
and fallback values used when no local connection file exists.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("ET_DATA_DIR", str(BASE_DIR / "data"))).resolve()
PROJECTS_DIR = DATA_DIR / "projects"
UPLOADS_DIR = DATA_DIR / "uploads"
EXPORTS_DIR = DATA_DIR / "exports"
# Reusable translation templates, saved requirement history and per-book
# bindings all live in one global file. Reference Chinese translations are
# uploaded to their own folder. None of these are ever written into an export.
TEMPLATES_FILE = DATA_DIR / "templates.json"
REFERENCES_DIR = DATA_DIR / "references"
# Optional local Calibre installation (manual override of the auto-detected path).
CALIBRE_FILE = DATA_DIR / "calibre.json"
EXPORT_LOCATION_FILE = DATA_DIR / "export_location.json"
DEFAULT_SETTINGS_FILE = DATA_DIR / "default_settings.json"

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
OPENAI_TIMEOUT = float(os.getenv("OPENAI_TIMEOUT", "120"))

# Startup snapshot only (kept for offline verification scripts). Runtime mode is
# resolved by connections.is_mock(), so UI changes take effect without a restart.
MOCK_MODE = os.getenv("ET_LLM_MOCK", "0") == "1" or not OPENAI_API_KEY

# Rough accounting only; per-connection prices in connections.effective() win.
PRICE_IN_PER_1K = float(os.getenv("ET_PRICE_IN", "0.00015"))
PRICE_OUT_PER_1K = float(os.getenv("ET_PRICE_OUT", "0.0006"))

SOURCE_LANGUAGE = "en"
TARGET_LANGUAGE = "zh-Hans"

for d in (DATA_DIR, PROJECTS_DIR, UPLOADS_DIR, EXPORTS_DIR, REFERENCES_DIR):
    d.mkdir(parents=True, exist_ok=True)


def llm_status() -> dict[str, Any]:
    """Backward-compatible wrapper: status is now resolved dynamically."""
    from . import connections  # local import avoids a module-level cycle
    return connections.status()


def export_root() -> Path:
    """Default folder for primary exports and Calibre derivatives."""
    raw = ""
    try:
        data = json.loads(EXPORT_LOCATION_FILE.read_text(encoding="utf-8"))
        raw = str(data.get("path", "") or "").strip()
    except Exception:
        raw = ""
    path = Path(raw).expanduser() if raw else EXPORTS_DIR
    if not path.is_absolute():
        path = (DATA_DIR / path).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def save_export_root(path: str) -> Path:
    raw = str(path or "").strip().strip('"')
    target = Path(raw).expanduser() if raw else EXPORTS_DIR
    if not target.is_absolute():
        target = (DATA_DIR / target).resolve()
    target.mkdir(parents=True, exist_ok=True)
    if not target.is_dir():
        raise ValueError("导出位置不是文件夹")
    EXPORT_LOCATION_FILE.write_text(
        json.dumps({"path": str(target)}, ensure_ascii=False), encoding="utf-8")
    return target
