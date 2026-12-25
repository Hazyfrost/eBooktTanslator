#!/usr/bin/env python3
"""Contract v5 verification: multilingual status, settings round-trip, static UI.

Hermetic: uses a temp ET_DATA_DIR and ET_LLM_MOCK=1 so no real network / data
is touched. Run with:  python scripts/verify_multilang_stage5.py
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="et_stage5_"))
os.environ["ET_DATA_DIR"] = str(_TMP)
os.environ["ET_LLM_MOCK"] = "1"
os.environ.setdefault("ET_DISABLE_SCHEDULER", "1")

BUILTIN_LANGS = [
    "zh-Hans", "zh-Hant", "zh-TW", "zh-HK", "en", "ja",
    "ko", "fr", "de", "es", "it", "ru",
]

FAILS: list[str] = []


def check(cond: bool, msg: str) -> None:
    if not cond:
        FAILS.append(msg)
        print(f"  FAIL {msg}")


def _read(rel: str) -> str:
    p = ROOT / rel
    if not p.exists():
        FAILS.append(f"missing file {rel}")
        return ""
    return p.read_text(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------------------
# 1. /api/status
# ---------------------------------------------------------------------------
def test_status() -> None:
    print("[1] /api/status")
    from app import main  # noqa: WPS433

    payload = None
    try:
        from fastapi.testclient import TestClient  # noqa: WPS433

        client = TestClient(main.app, base_url="http://127.0.0.1")
        resp = client.get("/api/status")
        check(resp.status_code == 200, f"/api/status -> {resp.status_code}")
        payload = resp.json()
    except Exception as exc:  # pragma: no cover - fallback path
        print(f"  (TestClient unavailable: {exc}; calling main.status() directly)")
        payload = main.status()

    if hasattr(payload, "__await__"):
        import asyncio

        payload = asyncio.get_event_loop().run_until_complete(payload)
    check(isinstance(payload, dict), f"status payload is {type(payload)}")
    if not isinstance(payload, dict):
        return

    for key in ("languages", "source_languages", "target_languages"):
        val = payload.get(key)
        check(isinstance(val, list), f"status.{key} is not a list")
        check(len(val or []) == 12, f"status.{key} has {len(val or [])} entries, want 12")

    modes = payload.get("syntax_modes") or []
    modes = list(modes)
    check("target_idiomatic" in modes, "syntax_modes missing target_idiomatic")
    check("source_faithful" in modes, "syntax_modes missing source_faithful")

    scope = payload.get("scope")
    scope_text = scope if isinstance(scope, str) else repr(scope)
    check(
        "英语／法语／德语译简体中文" not in scope_text,
        "scope still contains legacy '英语／法语／德语译简体中文'",
    )


# ---------------------------------------------------------------------------
# 2. Settings round-trip
# ---------------------------------------------------------------------------
def test_settings_roundtrip() -> None:
    print("[2] settings round-trip")
    from app import store  # noqa: WPS433
    from app.schemas import TranslationSettings  # noqa: WPS433

    cases = [
        {
            "source_language": "zh-TW",
            "target_language": "zh-Hans",
            "script_convert_mode": "auto",
            "preserve_source_terms": True,
        },
        {"source_language": "zh-Hans", "target_language": "en"},
    ]
    book_id = "verify-s5-settings"
    store.project_dir(book_id).mkdir(parents=True, exist_ok=True)
    for case in cases:
        settings = TranslationSettings(**case)
        store.save_settings(book_id, settings)
        loaded = store.load_settings(book_id)
        if not isinstance(loaded, dict):
            loaded = getattr(loaded, "model_dump", lambda: {})() or {}

        for key, want in case.items():
            got = loaded.get(key)
            check(got == want, f"settings round-trip {key}: got {got!r}, want {want!r}")


# ---------------------------------------------------------------------------
# 3. Static UI
# ---------------------------------------------------------------------------
def test_index_html() -> None:
    print("[3] app/static/index.html")
    html = _read("app/static/index.html")
    if not html:
        return
    for ident in (
        "sourceLanguage", "targetLanguage", "sourceLanguageCustom",
        "targetLanguageCustom", "btnSwapLanguages", "scriptConvertBar",
        "scriptConvertMode", "preserveSourceTerms", "scriptConvertHint",
        "refSourceLang", "refTargetLang", "tplTargetFilter",
    ):
        check(f'id="{ident}"' in html, f"index.html missing id={ident}")
    for lang in BUILTIN_LANGS:
        check(
            f'<option value="{lang}"' in html,
            f'index.html missing built-in option value="{lang}"',
        )
    check(
        "目前只支持翻译为中文" not in html,
        "index.html still contains '目前只支持翻译为中文'",
    )


def test_app_js() -> None:
    print("[4] app/static/app.js")
    js = _read("app/static/app.js")
    if not js:
        return
    for token in (
        "isChineseVariant", "isChineseScriptPair", "langLabel",
        "resolveSelectedLang", "fillLangSelect", "updateLanguagePairUI",
        "bindLanguagePairEvents", "tpl-lang-badge", "tplTargetFilter",
        "refSourceLang", "refTargetLang", 'ru: "俄语"', 'ja: "日语"',
    ):
        check(token in js, f"app.js missing {token!r}")

    node = shutil.which("node")
    if node:
        proc = subprocess.run(
            [node, "--check", str(ROOT / "app/static/app.js")],
            capture_output=True, text=True,
        )
        check(proc.returncode == 0, f"node --check failed: {proc.stderr.strip()[:400]}")
    else:
        print("  (node not installed; skipping node --check)")


def test_style_css() -> None:
    print("[5] app/static/style.css")
    css = _read("app/static/style.css")
    if not css:
        return
    for sel in (".lang-pair-bar", ".lang-swap-btn", ".script-convert-bar", ".tpl-lang-badge"):
        check(sel in css, f"style.css missing {sel}")


def main() -> int:
    try:
        test_status()
        test_settings_roundtrip()
        test_index_html()
        test_app_js()
        test_style_css()
    finally:
        shutil.rmtree(_TMP, ignore_errors=True)

    if FAILS:
        print(f"\nFAILED ({len(FAILS)} issue(s)):")
        for f in FAILS:
            print(f" - {f}")
        return 1
    print("\nOK: contract v5 verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
