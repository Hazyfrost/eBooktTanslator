"""Language profiles: Russian, Japanese, Italian, Spanish + FR/DE refinements."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("ET_LLM_MOCK", "1")
os.environ.setdefault("ET_DATA_DIR", str(Path(tempfile.mkdtemp(prefix="et-lang-"))))

from app import languages, rules  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402

FAILURES: list[str] = []


def check(ok: bool, label: str) -> None:
    print(("PASS  " if ok else "FAIL  ") + label)
    if not ok:
        FAILURES.append(label)


def main() -> int:
    print("---------- 1. 语言清单 ----------")
    check(languages.LEGACY_SOURCE_SUPPORTED == ("en", "fr", "de", "ru", "ja", "it", "es")
          and set(languages.LEGACY_SOURCE_SUPPORTED).issubset(languages.SUPPORTED)
          and len(languages.SUPPORTED) == 12,
          f"旧七种源语言保留且并入 12 种内置语言：{languages.SUPPORTED}")
    for code, label in (("ru", "俄语"), ("ja", "日语"), ("it", "意大利语"), ("es", "西班牙语")):
        p = languages.profile(code)
        check(p["label"] == label and p["instructions"] and p["demo_terms"]
              and p["stopwords"] and p["number_note"] and p["glossary_morph"],
              f"{label} 配置完整（指令/术语/停用词/数字格式/形态说明）")
        check(bool(languages.recall_patterns(code)), f"{label} 有分级回查触发器")
        check(languages.system_block(code).startswith("【源语言】" + label),
              f"{label} 提示词使用正确语言标签")

    print("---------- 2. 检测 ----------")
    cases = [
        ("Это русский текст о капитале и стоимости.", "ru"),
        ("これは日本語のテストです。", "ja"),
        ("Questo è un testo italiano sul capitale.", "it"),
        ("Este es un texto español sobre el capital.", "es"),
        ("Ceci est un texte français sur le capital.", "fr"),
        ("Das ist ein deutscher Text über das Kapital.", "de"),
    ]
    for text, expected in cases:
        got = languages.detect(text)
        check(got["suggested"] == expected, f"检测 {expected}（得到 {got['suggested']}）")

    print("---------- 3. 术语形态与字符范围 ----------")
    check(languages.term_pattern("стоимость", "ru").search("стоимости") is not None,
          "俄语格词尾可匹配")
    check(languages.term_pattern("価値", "ja").search("価値形態") is not None,
          "日语术语按原文子串匹配")
    check(languages.term_pattern("travailleur", "fr").search("travailleurs") is not None,
          "法语复数可匹配")
    check(languages.term_pattern("Kapital", "de").search("Kapitals") is not None,
          "德语变格词尾可匹配")

    print("---------- 4. 非拉丁残留检查 ----------")
    ru = "Это очень длинный русский абзац, который остался без перевода и содержит много слов."
    check(bool(rules.untranslated_spans(ru, ru, lang="ru")),
          "俄语长段残留会被报告")
    ja = "これは日本語の長い段落で、翻訳されずにそのまま残ってしまった文章です。"
    check(bool(rules.untranslated_spans(ja, ja, lang="ja")),
          "日语假名残留会被报告")

    print("---------- 5. 设置与界面 ----------")
    for code in ("ru", "ja", "it", "es"):
        cfg = TranslationSettings(source_language=code)
        check(cfg.source_language == code, f"设置接受源语言 {code}")
    html = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
    for code in ("ru", "ja", "it", "es"):
        check(f'<option value="{code}"' in html, f"界面提供 {code} 选项")
    js = (ROOT / "app/static/app.js").read_text(encoding="utf-8")
    check('ru: "俄语"' in js and 'ja: "日语"' in js, "前端语言标签已更新")

    print("result:", json.dumps({"ok": not FAILURES, "failures": FAILURES,
                                 "checks": "seven languages / detection / morphology / residue / ui"},
                                ensure_ascii=False))
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
