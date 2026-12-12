"""Cross-template skill recall (L1, zero-token local routing).

Builds a local index of reusable "skill" rules from other enabled templates and
recalls the most relevant 1-2 rules + 1 exemplar for a given source text using
pure word-boundary / stem / substring matching. No model calls, no token cost.

Contract: cross_template_recall_plan_v1.md
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from . import languages

DEFAULT_BUILTIN_IDS = {"tpl-academic", "tpl-history", "tpl-physics", "tpl-popular", "tpl-popsci"}

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "your", "you",
    "are", "was", "were", "has", "have", "had", "not", "but", "all", "any",
    "can", "may", "will", "shall", "should", "would", "could", "its", "their",
    "them", "they", "these", "those", "such", "than", "then", "when", "where",
    "which", "while", "who", "whom", "whose", "what", "how", "why", "also",
    "use", "used", "using", "make", "made", "get", "got", "one", "two", "new",
    "old", "more", "most", "less", "least", "very", "just", "only", "own",
    "same", "other", "each", "every", "some", "many", "much", "few", "both",
    "der", "die", "das", "und", "oder", "ist", "sind", "ein", "eine", "einen",
    "einer", "eines", "dem", "den", "des", "mit", "von", "zu", "zum", "zur",
    "auf", "aus", "bei", "nach", "vor", "für", "ueber", "über", "nicht",
    "les", "des", "une", "un", "et", "ou", "est", "sont", "dans", "pour",
    "par", "sur", "avec", "sans", "aux", "du", "de", "la", "le", "ce", "cette",
    "ces", "son", "sa", "ses", "que", "qui", "quoi", "dont", "où", "ne", "pas",
    "的", "了", "和", "与", "及", "或", "是", "在", "有", "对", "为", "以",
    "把", "被", "让", "使", "而", "则", "其", "之", "此", "该", "这", "那",
    "一个", "一种", "一些", "进行", "通过", "以及", "并且", "但是", "因为",
    "所以", "如果", "虽然", "可以", "能够", "需要", "应该", "我们", "他们",
}

_CJK_RE = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-zÀ-ÿ][A-Za-zÀ-ÿ\-]{2,}")
_MAX_TERMS_PER_SKILL = 24


@dataclass
class _Matcher:
    kind: str  # "regex" | "substr"
    pattern: Any
    weight: float
    term: str


@dataclass
class _Skill:
    template_id: str
    template_name: str
    dimension: str
    trigger: str
    handling: str
    avoid: str
    pair_ref: str
    matchers: list[_Matcher] = field(default_factory=list)


@dataclass
class _Exemplar:
    template_id: str
    dimension: str
    pair_ref: str
    source: str
    literal: str
    reference: str
    note: str


@dataclass
class SkillIndex:
    skills: list[_Skill] = field(default_factory=list)
    exemplars: list[_Exemplar] = field(default_factory=list)


def is_recall_enabled(tpl: dict) -> bool:
    if not tpl.get("enabled", True):
        return False
    if "allow_cross_recall" in tpl:
        return bool(tpl["allow_cross_recall"])
    return tpl.get("id", "") not in DEFAULT_BUILTIN_IDS


def _is_cjk(term: str) -> bool:
    return bool(_CJK_RE.search(term))


def _clean_terms(raw: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple, set)):
        return out
    for item in raw:
        if not isinstance(item, str):
            continue
        term = item.strip()
        if not term:
            continue
        low = term.lower()
        if low in _STOPWORDS:
            continue
        if _is_cjk(term):
            if len(term) < 2:
                continue
        else:
            if len(term) < 3 or not _LATIN_WORD_RE.search(term):
                continue
        if low in seen:
            continue
        seen.add(low)
        out.append(term)
    return out


def _extract_offline_terms(*sources: Any) -> list[str]:
    terms: list[str] = []
    for src in sources:
        if isinstance(src, str):
            terms.extend(_LATIN_WORD_RE.findall(src))
            terms.extend(_CJK_RE.findall(src))
        elif isinstance(src, (list, tuple, set)):
            for item in src:
                if isinstance(item, str):
                    terms.append(item)
                elif isinstance(item, dict):
                    for v in item.values():
                        if isinstance(v, str):
                            terms.append(v)
        elif isinstance(src, dict):
            for v in src.values():
                if isinstance(v, str):
                    terms.append(v)
                elif isinstance(v, (list, tuple)):
                    terms.extend(x for x in v if isinstance(x, str))
    return _clean_terms(terms)


def _glossary_terms(glossary: Any) -> list[str]:
    """Extract source+target terms from a glossary.

    Supports dict {src: tgt}, list of dicts (with source/target/term keys), and
    list of plain strings.
    """
    terms: list[str] = []
    if isinstance(glossary, dict):
        for k, v in glossary.items():
            if isinstance(k, str):
                terms.append(k)
            if isinstance(v, str):
                terms.append(v)
            elif isinstance(v, (list, tuple)):
                terms.extend(x for x in v if isinstance(x, str))
    elif isinstance(glossary, (list, tuple, set)):
        for item in glossary:
            if isinstance(item, str):
                terms.append(item)
            elif isinstance(item, dict):
                for key in ("source", "src", "term", "original", "target", "tgt", "translation"):
                    v = item.get(key)
                    if isinstance(v, str):
                        terms.append(v)
                # also sweep any remaining string values
                for v in item.values():
                    if isinstance(v, str):
                        terms.append(v)
    return _clean_terms(terms)


def _make_matcher(term: str) -> _Matcher | None:
    if _is_cjk(term):
        if len(term) < 2:
            return None
        weight = 2.0 if len(term) >= 4 else 1.5
        return _Matcher("substr", term, weight, term)
    words = [w for w in re.split(r"[\s\-_]+", term) if w]
    if not words:
        return None
    if len(words) > 1:
        weight = 2.0
    elif len(term) >= 6:
        weight = 1.5
    else:
        weight = 1.0
    body = r"[\s\-_]+".join(re.escape(w) for w in words)
    try:
        pattern = re.compile(rf"(?<![A-Za-zÀ-ÿ]){body}\w{{0,4}}", re.IGNORECASE)
    except re.error:
        return None
    return _Matcher("regex", pattern, weight, term)


def _build_matchers(terms: list[str]) -> list[_Matcher]:
    matchers: list[_Matcher] = []
    seen: set[str] = set()
    for term in terms:
        low = term.lower()
        if low in seen:
            continue
        seen.add(low)
        m = _make_matcher(term)
        if m is not None:
            matchers.append(m)
        if len(matchers) >= _MAX_TERMS_PER_SKILL:
            break
    return matchers


def _rule_text(rule: dict, *keys: str) -> str:
    for k in keys:
        v = rule.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _merged(tpl: dict) -> dict:
    """Return a view where tpl["fields"] entries are overlaid on top-level keys.

    Real templates.py stores learned_profile / custom_instructions / glossary
    under tpl["fields"]; test fixtures put them at top level. Support both.
    """
    fields = tpl.get("fields")
    if not isinstance(fields, dict):
        return tpl
    merged = dict(tpl)
    for k, v in fields.items():
        if k not in merged or merged.get(k) in (None, "", [], {}):
            merged[k] = v
    return merged


def _template_target_lang(tpl: dict) -> str:
    """Resolve a template's declared target language (top-level or nested)."""
    for key in ("target_lang", "target_language"):
        v = tpl.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    for container in ("profile", "meta"):
        sub = tpl.get(container)
        if isinstance(sub, dict):
            for key in ("target_lang", "target_language"):
                v = sub.get(key)
                if isinstance(v, str) and v.strip():
                    return v.strip()
    return ""


def _norm_lang(lang: str) -> str:
    if not lang:
        return ""
    try:
        return languages.normalize_code(lang)
    except Exception:
        return lang


def _target_lang_matches(tpl: dict, target_lang: str) -> bool:
    """HARD TARGET-LANGUAGE GATE.

    A template with a non-empty target_lang is eligible only when it matches the
    requested target_lang. Universal templates (empty target_lang) always pass.
    """
    tpl_target = _template_target_lang(tpl)
    if not tpl_target:
        return True
    return _norm_lang(tpl_target) == _norm_lang(target_lang)


def _index_learned(tpl: dict, index: SkillIndex) -> None:
    tid = tpl.get("id", "")
    tname = tpl.get("name") or tid
    profile = tpl.get("learned_profile") or {}
    if not isinstance(profile, dict):
        profile = {}
    # A template may carry a v3 learned profile, a flat rule/exemplar list, or
    # both; index whatever is present instead of bailing out on the schema tag.
    topic_tags = _clean_terms(profile.get("topic_tags"))
    if not topic_tags:
        topic_tags = _clean_terms(tpl.get("topic_tags"))
    tags = _clean_terms(tpl.get("tags"))
    trigger_keywords = _clean_terms(tpl.get("trigger_keywords"))
    if not trigger_keywords:
        trigger_keywords = _clean_terms(profile.get("trigger_keywords"))
    glossary_terms = _glossary_terms(tpl.get("glossary"))
    if not glossary_terms:
        glossary_terms = _glossary_terms(profile.get("glossary"))
    name_terms = _extract_offline_terms(tname)
    rules: list[dict] = []
    for group in ("genre_craft", "universal_craft"):
        group_rules = profile.get(group)
        if isinstance(group_rules, list):
            rules.extend(r for r in group_rules if isinstance(r, dict))
    for key in ("rules", "craft_rules", "skills"):
        flat = tpl.get(key)
        if isinstance(flat, list):
            rules.extend(r for r in flat if isinstance(r, dict))
    for rule in rules:
        trigger = _rule_text(rule, "trigger", "name", "title")
        handling = _rule_text(rule, "handling", "treatment", "approach", "strategy")
        avoid = _rule_text(rule, "avoid", "avoid_literal", "pitfall")
        dimension = _rule_text(rule, "dimension", "category") or "craft"
        pair_ref = _rule_text(rule, "pair_ref", "exemplar_ref", "id")
        terms = _clean_terms(rule.get("trigger_keywords"))
        terms += trigger_keywords
        terms += topic_tags
        terms += tags
        terms += glossary_terms
        terms += name_terms
        terms += _extract_offline_terms(
            rule.get("evidence"), rule.get("terms"), rule.get("glossary"),
            trigger, handling,
        )
        matchers = _build_matchers(terms)
        if not matchers:
            continue
        index.skills.append(_Skill(
            template_id=tid, template_name=tname, dimension=dimension,
            trigger=trigger, handling=handling, avoid=avoid,
            pair_ref=pair_ref, matchers=matchers,
        ))
    exemplars: list[dict] = []
    for key in ("exemplars", "pairs", "samples"):
        flat = profile.get(key) if key in profile else tpl.get(key)
        if isinstance(flat, list):
            exemplars.extend(e for e in flat if isinstance(e, dict))
    for ex in exemplars:
        index.exemplars.append(_Exemplar(
            template_id=tid,
            dimension=_rule_text(ex, "dimension", "category"),
            pair_ref=_rule_text(ex, "pair_ref", "ref", "id"),
            source=_rule_text(ex, "source", "original", "src"),
            literal=_rule_text(ex, "literal", "bad", "literal_translation"),
            reference=_rule_text(ex, "reference", "good", "target"),
            note=_rule_text(ex, "note", "point", "tip"),
        ))


def _index_manual(tpl: dict, index: SkillIndex) -> None:
    instructions = tpl.get("custom_instructions")
    if not isinstance(instructions, str) or not instructions.strip():
        return
    tags = _clean_terms(tpl.get("tags"))
    glossary_terms = _glossary_terms(tpl.get("glossary"))
    name_terms = _extract_offline_terms(tpl.get("name") or "")
    terms = tags + glossary_terms + name_terms
    matchers = _build_matchers(terms)
    if not matchers:
        return
    tid = tpl.get("id", "")
    index.skills.append(_Skill(
        template_id=tid,
        template_name=tpl.get("name") or tid,
        dimension="custom",
        trigger=", ".join(tags[:4]) if tags else "custom",
        handling=instructions.strip()[:200],
        avoid="",
        pair_ref="",
        matchers=matchers,
    ))


def build_skill_index(
    all_templates: list[dict],
    exclude_ids: set[str] | None = None,
    *,
    target_lang: str = "zh-Hans",
) -> SkillIndex:
    excluded = set(exclude_ids or ())
    index = SkillIndex()
    for tpl in all_templates or []:
        if not isinstance(tpl, dict):
            continue
        if tpl.get("id", "") in excluded:
            continue
        if not is_recall_enabled(tpl):
            continue
        view = _merged(tpl)
        # HARD TARGET-LANGUAGE GATE: skip templates bound to a different target.
        if not _target_lang_matches(view, target_lang):
            continue
        has_learned = isinstance(view.get("learned_profile"), dict) or any(
            view.get(k) for k in (
                "genre_craft", "universal_craft", "rules", "exemplars",
                "topic_tags", "trigger_keywords",
            )
        )
        if has_learned:
            before = len(index.skills)
            _index_learned(view, index)
            if len(index.skills) == before or view.get("custom_instructions"):
                _index_manual(view, index)
        else:
            _index_manual(view, index)
    return index


def _score_skill(skill: _Skill, text: str) -> tuple[float, list[str]]:
    score = 0.0
    matched: list[str] = []
    for m in skill.matchers:
        if m.kind == "regex":
            hit = m.pattern.search(text) is not None
        else:
            hit = m.pattern in text
        if hit:
            score += m.weight
            matched.append(m.term)
    return score, matched


def _find_exemplar(index: SkillIndex, skill: _Skill) -> _Exemplar | None:
    same_tpl = [ex for ex in index.exemplars if ex.template_id == skill.template_id]
    if not same_tpl:
        return None
    # 1) exact pair_ref match
    if skill.pair_ref:
        for ex in same_tpl:
            if ex.pair_ref and ex.pair_ref == skill.pair_ref:
                return ex
    # 2) dimension match
    if skill.dimension:
        for ex in same_tpl:
            if ex.dimension and ex.dimension == skill.dimension:
                return ex
    # 3) fallback: first exemplar of the same template
    return same_tpl[0]


def recall_for_text(
    index: SkillIndex,
    source_text: str,
    *,
    max_skills: int = 2,
    max_exemplars: int = 1,
    max_chars: int = 900,
    min_score: float = 2.0,
) -> dict | None:
    if not index or not index.skills or not source_text:
        return None
    scored: list[tuple[float, _Skill, list[str]]] = []
    for skill in index.skills:
        score, matched = _score_skill(skill, source_text)
        if score >= min_score:
            scored.append((score, skill, matched))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)

    chosen: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    terms: list[str] = []
    for score, skill, matched in scored:
        key = (skill.template_id, skill.dimension, skill.trigger)
        if key in seen:
            continue
        seen.add(key)
        chosen.append({"skill": skill, "score": score, "matched": matched})
        for t in matched:
            if t not in terms:
                terms.append(t)
        if len(chosen) >= max_skills:
            break

    exemplars: list[_Exemplar] = []
    if max_exemplars > 0:
        for item in chosen:
            ex = _find_exemplar(index, item["skill"])
            if ex is not None and ex not in exemplars:
                exemplars.append(ex)
            if len(exemplars) >= max_exemplars:
                break

    hit = {
        "skills": [
            {
                "template_id": it["skill"].template_id,
                "template_name": it["skill"].template_name,
                "dimension": it["skill"].dimension,
                "trigger": it["skill"].trigger,
                "handling": it["skill"].handling,
                "avoid": it["skill"].avoid,
                "score": it["score"],
            }
            for it in chosen
        ],
        "exemplars": [
            {
                "source": ex.source, "literal": ex.literal,
                "reference": ex.reference, "note": ex.note,
            }
            for ex in exemplars
        ],
        "terms": terms,
        "max_chars": max_chars,
    }
    # Shrink progressively: first truncate exemplar fields, then drop exemplars,
    # then drop skills. Never drop the exemplar before trying to shrink it.
    if len(format_recall_block(hit)) > max_chars:
        _shrink_exemplars(hit, max_chars)
    if len(format_recall_block(hit)) > max_chars:
        hit["exemplars"] = []
        if len(format_recall_block(hit)) > max_chars:
            hit["skills"] = hit["skills"][:1]
    return hit


def _shrink_exemplars(hit: dict, max_chars: int) -> None:
    """Truncate exemplar fields (note -> literal -> reference -> source) until
    the formatted block fits, or fields are exhausted."""
    exemplars = hit.get("exemplars") or []
    if not exemplars:
        return
    # Progressive per-field limits; each pass tightens all exemplars.
    field_limits = [
        {"note": 40, "literal": 60, "reference": 60, "source": 60},
        {"note": 20, "literal": 40, "reference": 40, "source": 40},
        {"note": 0, "literal": 24, "reference": 24, "source": 24},
        {"note": 0, "literal": 12, "reference": 12, "source": 12},
        {"note": 0, "literal": 0, "reference": 0, "source": 0},
    ]
    for limits in field_limits:
        for ex in exemplars:
            for key, lim in limits.items():
                val = ex.get(key) or ""
                if lim <= 0:
                    ex[key] = ""
                elif len(val) > lim:
                    ex[key] = val[: max(0, lim - 1)].rstrip() + "…"
        if len(format_recall_block(hit)) <= max_chars:
            return


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def format_recall_block(hit: dict | None) -> str:
    if not hit:
        return ""
    max_chars = int(hit.get("max_chars", 900) or 900)
    lines = ["【本段按需借用跨模板技法（仅用于准确理解并处理下方对应概念，不得改变全书主模板风格）】"]
    for sk in hit.get("skills", []):
        head = f"- [来自：《{sk.get('template_name', '')}》｜{sk.get('dimension', '')}]"
        body = f" 触发：{sk.get('trigger', '')}"
        if sk.get("handling"):
            body += f" → 处理：{sk['handling']}"
        if sk.get("avoid"):
            body += f"｜避开直译：{sk['avoid']}"
        lines.append(_clip(head + body, 320))
    for ex in hit.get("exemplars", []):
        parts = ["- [对照范例]"]
        if ex.get("source"):
            parts.append(f"原文：{ex['source']}")
        if ex.get("literal"):
            parts.append(f"❌直译腔：{ex['literal']}")
        if ex.get("reference"):
            parts.append(f"✅参考译法：{ex['reference']}")
        if ex.get("note"):
            parts.append(f"（要点：{ex['note']}）")
        lines.append(_clip(" ".join(parts), 320))
    block = "\n".join(lines)
    if len(block) > max_chars:
        block = block[: max(0, max_chars - 1)].rstrip() + "…"
    return block
