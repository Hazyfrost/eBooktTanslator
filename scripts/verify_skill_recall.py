#!/usr/bin/env python3
"""Offline verification for app.skill_recall (cross-template recall, L1 zero-token routing).

Covers:
  1. is_recall_enabled defaults / overrides / disabled templates.
  2. build_skill_index + recall_for_text + format_recall_block behavior.
  3. Integration with app.rules user_prompt / system_prompt prefix stability.

No network calls. Exits 0 on success.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import skill_recall as sr  # noqa: E402
from app import rules  # noqa: E402
from app.manuscript import Unit, Slot  # noqa: E402
from app.schemas import TranslationSettings  # noqa: E402

PASS = 0


def ok(msg: str) -> None:
    global PASS
    PASS += 1
    print(f"PASS: {msg}")


def fail(msg: str) -> None:
    print(f"FAIL: {msg}")
    sys.exit(1)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
HEGEL_TEMPLATE = {
    "id": "tpl-hegel-v3",
    "name": "精神现象学·哲学模板",
    "enabled": True,
    "allow_cross_recall": True,
    "topic_tags": ["辩证法", "扬弃", "认识论"],
    "trigger_keywords": [
        "dialectic", "aufhebung", "sublate", "negation",
        "contradiction", "antithesis",
    ],
    "rules": [
        {
            "dimension": "句法重组",
            "trigger": "dialectic / Aufhebung / sublation",
            "handling": "将否定之否定展开为辩证推进，保留扬弃的双重含义",
            "avoid": "直译为“取消/废除”而丢失“保存并提升”",
        },
    ],
    "exemplars": [
        {
            "source": "The dialectic sublates the contradiction.",
            "bad": "辩证法取消了矛盾。",
            "good": "辩证法扬弃了矛盾。",
            "note": "sublate 译为“扬弃”",
        },
    ],
}

HISTORY_TEMPLATE = {
    "id": "tpl-history",
    "name": "历史学模板",
    "enabled": True,
    "allow_cross_recall": False,
    "rules": [],
    "exemplars": [],
}

ACADEMIC_TEMPLATE = {
    "id": "tpl-academic",
    "name": "学术通用模板",
    "enabled": True,
    "rules": [],
    "exemplars": [],
}

CUSTOM_TEMPLATE = {
    "id": "tpl-custom-1",
    "name": "自定义模板",
    "enabled": True,
    "rules": [],
    "exemplars": [],
}

DISABLED_TEMPLATE = {
    "id": "tpl-disabled",
    "name": "已停用模板",
    "enabled": False,
    "allow_cross_recall": True,
    "rules": [],
    "exemplars": [],
}

# v3 template WITHOUT trigger_keywords -> offline fallback from tags/glossary
V3_NO_KEYWORDS = {
    "id": "tpl-v3-nokw",
    "name": "v3 无触发词模板",
    "enabled": True,
    "allow_cross_recall": True,
    "topic_tags": ["辩证法"],
    "rules": [
        {
            "dimension": "术语",
            "trigger": "dialectic",
            "handling": "按辩证逻辑处理",
            "avoid": "机械直译",
        },
    ],
    "exemplars": [],
}

# Manual template: tags + glossary + custom_instructions, no trigger_keywords
MANUAL_TEMPLATE = {
    "id": "tpl-manual-1",
    "name": "手工模板",
    "enabled": True,
    "allow_cross_recall": True,
    "tags": ["辩证法", "dialectic", "扬弃"],
    "glossary": {"Aufhebung": "扬弃", "sublate": "扬弃"},
    "custom_instructions": "处理辩证推进时保留扬弃的双重含义。",
    "rules": [],
    "exemplars": [],
}


# ---------------------------------------------------------------------------
# 1. is_recall_enabled
# ---------------------------------------------------------------------------
def test_is_recall_enabled() -> None:
    if sr.is_recall_enabled(ACADEMIC_TEMPLATE) is not False:
        fail("builtin tpl-academic should default to False")
    if sr.is_recall_enabled(HISTORY_TEMPLATE) is not False:
        fail("builtin tpl-history should default to False")
    ok("builtins default allow_cross_recall=False")

    if sr.is_recall_enabled(CUSTOM_TEMPLATE) is not True:
        fail("custom template should default to True")
    if sr.is_recall_enabled(HEGEL_TEMPLATE) is not True:
        fail("learned v3 template should default to True")
    ok("custom/learned templates default allow_cross_recall=True")

    override_on = dict(ACADEMIC_TEMPLATE, allow_cross_recall=True)
    override_off = dict(CUSTOM_TEMPLATE, allow_cross_recall=False)
    if sr.is_recall_enabled(override_on) is not True:
        fail("explicit allow_cross_recall=True must override builtin default")
    if sr.is_recall_enabled(override_off) is not False:
        fail("explicit allow_cross_recall=False must override custom default")
    ok("explicit allow_cross_recall overrides defaults")

    if sr.is_recall_enabled(DISABLED_TEMPLATE) is not False:
        fail("enabled=False must force is_recall_enabled False")
    ok("enabled=False -> is_recall_enabled False")


# ---------------------------------------------------------------------------
# 2. index + recall + format
# ---------------------------------------------------------------------------
def test_recall_hit() -> None:
    templates = [HEGEL_TEMPLATE, HISTORY_TEMPLATE, ACADEMIC_TEMPLATE]
    index = sr.build_skill_index(templates, exclude_ids={"tpl-history"})
    text = (
        "Hegel argues that the dialectic sublates the contradiction; "
        "this Aufhebung preserves and elevates the prior moment."
    )
    hit = sr.recall_for_text(index, text)
    if not hit:
        fail("expected recall hit for dialectic/Aufhebung text")
    skills = hit.get("skills") or []
    exemplars = hit.get("exemplars") or []
    if len(skills) > 2:
        fail(f"expected <=2 skills, got {len(skills)}")
    if len(exemplars) > 1:
        fail(f"expected <=1 exemplar, got {len(exemplars)}")
    if not any("tpl-hegel-v3" == s.get("template_id") for s in skills):
        fail("expected Hegel template in recalled skills")
    block = sr.format_recall_block(hit)
    if len(block) > 900:
        fail(f"formatted block exceeds 900 chars: {len(block)}")
    if "【本段按需借用跨模板技法" not in block:
        fail("formatted block missing header marker")
    if "❌" not in block or "✅" not in block:
        fail("formatted block missing ❌/✅ exemplar markers")
    ok("dialectic/Aufhebung recalls Hegel dialectics rule (<=2 skills, <=1 exemplar, <=900 chars)")


def test_recall_miss() -> None:
    templates = [HEGEL_TEMPLATE, HISTORY_TEMPLATE]
    index = sr.build_skill_index(templates, exclude_ids={"tpl-history"})
    hit = sr.recall_for_text(index, "In 1815 the treaty was signed in Vienna.")
    if hit is not None:
        fail(f"plain history text should not recall, got {hit}")
    ok("plain history text returns None")


def test_exclude_ids() -> None:
    templates = [HEGEL_TEMPLATE, HISTORY_TEMPLATE]
    text = "The dialectic sublates the contradiction via Aufhebung."
    index = sr.build_skill_index(templates, exclude_ids={"tpl-hegel-v3"})
    hit = sr.recall_for_text(index, text)
    if hit is not None:
        fail("exclude_ids must prevent recalling the active template")
    ok("exclude_ids prevents recalling active template")


def test_offline_fallback() -> None:
    templates = [V3_NO_KEYWORDS, MANUAL_TEMPLATE]
    index = sr.build_skill_index(templates, exclude_ids=set())
    text = "The dialectic sublates the contradiction; Aufhebung follows."
    hit = sr.recall_for_text(index, text)
    if not hit:
        fail("offline fallback should recall from v3/manual templates without trigger_keywords")
    ids = {s.get("template_id") for s in (hit.get("skills") or [])}
    if not ids:
        fail("offline fallback produced no skill entries")
    ok("offline fallback works for v3 (no trigger_keywords) and manual template")


# ---------------------------------------------------------------------------
# 3. Integration with rules
# ---------------------------------------------------------------------------
def test_rules_integration() -> None:
    unit = Unit(
        unit_id="u1",
        doc_id="doc1",
        kind="p",
        chapter="ch1",
        order=0,
        slots=[Slot(index=0, original="The dialectic sublates the contradiction.")],
    )
    bundle = {
        "source_text": "The dialectic sublates the contradiction.",
        "skill_hints": "【本段按需借用跨模板技法】\n- [来自：哲学模板] 触发：dialectic → 处理：扬弃",
    }
    settings = TranslationSettings()
    up = rules.user_prompt(unit, bundle, settings)
    if "【本段按需借用跨模板技法】" not in up:
        fail("user_prompt must include bundle['skill_hints']")
    ok("rules.user_prompt includes skill_hints")

    sp1 = rules.system_prompt(TranslationSettings(), "", template_text=HEGEL_TEMPLATE)
    sp2 = rules.system_prompt(TranslationSettings(), "", template_text=HEGEL_TEMPLATE)
    if sp1.encode("utf-8") != sp2.encode("utf-8"):
        fail("system_prompt prefix must be byte-identical across calls")
    ok("rules.system_prompt prefix byte-identical")


def main() -> int:
    test_is_recall_enabled()
    test_recall_hit()
    test_recall_miss()
    test_exclude_ids()
    test_offline_fallback()
    test_rules_integration()
    print(f"\nAll {PASS} checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
