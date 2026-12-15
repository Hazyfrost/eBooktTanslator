"""Contract v3 §1 — safety gates, name whitelist, grouping and batched light revision.

This module is deliberately dependency-light: it only needs ``app.languages``
(script detection), ``app.manuscript`` (``MARKER_RE``) and ``app.rules``
(``marker_indices``). It must import cleanly under both Pydantic v1 (Android
Chaquopy) and Pydantic v2 (Desktop Python 3.13) — it uses no Pydantic at all.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

from app.languages import detect_script_match
from app.manuscript import MARKER_RE
from app.rules import marker_indices

# ---------------------------------------------------------------------------
# §1.1 — constants
# ---------------------------------------------------------------------------

AUTO_SAFE_TYPES: frozenset[str] = frozenset({"typo", "omission", "term"})
MANUAL_ONLY_TYPES: frozenset[str] = frozenset(
    {"logic", "contradiction", "reference", "negation", "other"}
)

#: Phrases that explicitly ask to restore / keep an original Latin proper name.
_LEGAL_NAME_HINT_RE = re.compile(
    r"保留原文|保留原名|还原.*原名|恢复.*原名|误音译|擅自音译|误译为中文"
    r"|与.*保留原文.*一致|保留拉丁"
    r"|人名误译|姓氏被音译|被音译为|被译成中文|被误译为|与同批|体例"
    r"|字母索引|原样保留|保留原文名"
)

#: Latin letters (incl. accented) — used to confirm a replacement is a name.
_LATIN_LETTER_RE = re.compile(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]")

#: Target-script (Han) probe — a replacement with no Han chars is "name-like".
_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")

#: Parenthetical foreign gloss, e.g. "（Étienne）" / "(majorat)".
_PAREN_GLOSS_RE = re.compile(r"[（(][^）)]{0,16}[A-Za-z\u00c0-\u00ff]{3,}[^）)]*[）)]")

#: Deduplication / hallucination-removal intent.
_DEDUP_HINT_RE = re.compile(r"重复|多余|混入|删去重复|多译|幻觉")
_BRACKET_HINT_RE = re.compile(r"括号|括注")

#: Number / date / year fixing intent.
_NUMBER_FIX_HINT_RE = re.compile(r"数字|年份|日期|编号|页码|序号")

#: Two-or-more digit numbers.
_DIGITS_RE = re.compile(r"\d{2,}")

#: Quoted Latin / French / English name or term inside problem/quote.
_QUOTED_LATIN_RE = re.compile(
    r"[“\"「『'‘]([A-Za-z\u00c0-\u024f\u1e00-\u1eff][A-Za-z\u00c0-\u024f\u1e00-\u1eff0-9'’.\- ]{0,60}?)"
    r"[”\"」』'’]"
)
#: Bare Latin proper-name token (capitalised word, optional accents).
_BARE_LATIN_NAME_RE = re.compile(
    r"\b([A-Z\u00c0-\u00dd][A-Za-z\u00c0-\u024f\u1e00-\u1eff'’\-]{1,40})\b"
)
#: Quoted Chinese term (for ``type == "term"``).
_QUOTED_ZH_RE = re.compile(r"[“\"「『]([\u4e00-\u9fff]{2,20})[”\"」』]")


def _text(value: Any) -> str:
    return "" if value is None else str(value)


def _issue_text(issue: dict[str, Any]) -> str:
    """Concatenated ``problem`` + ``suggestion`` for intent detection."""
    return f"{_text(issue.get('problem'))} {_text(issue.get('suggestion'))}"


def _net(text: str) -> str:
    return re.sub(r"\s+", "", _text(text))


# ---------------------------------------------------------------------------
# §1.2 — legal original-name whitelist
# ---------------------------------------------------------------------------

_MARKER_STRIP_RE = re.compile(r"⟦\s*\d+\s*⟧")
_CLEAN_NAME_RE = re.compile(r"[\s\[\]()（）【】「」『』“”\"'`.,;:!?、，。；：！？\-—_/\\|]+")


def _clean_name_text(value: Any) -> str:
    """Strip slot markers, brackets, punctuation and whitespace."""
    text = _MARKER_STRIP_RE.sub("", _text(value))
    return _CLEAN_NAME_RE.sub("", text)


def is_legal_original_name_fix(
    issue: dict[str, Any],
    source: str,
    current_tr: str,
    replacement: str,
    target_lang: str,
) -> bool:
    """True when a replacement legitimately keeps an original Latin name.

    A replacement is legal when it contains no target-script (Han) characters
    *and* either:

    (a) ``current_tr`` itself already has no target-script characters (pure
        French/Latin name heading or cross-reference entry), or
    (b) ``problem`` + ``suggestion`` explicitly asks to restore/keep an
        original Latin proper name, and the replacement contains Latin letters.
    """
    repl = _text(replacement).strip()
    if not repl:
        return False
    # A replacement that still carries target-script characters is a normal
    # translation, not a name-restoration fix.
    if _HAN_RE.search(repl):
        return False
    # First guard: a replacement that already matches the target script is
    # target-script prose, never a pure-Latin original-name/index restoration.
    if detect_script_match(repl, target_lang):
        return False
    # (a) current translation is non-empty and already script-free
    #     (name heading / xref). An empty current_tr must never match.
    cur = _text(current_tr)
    if bool(cur) and not detect_script_match(cur, target_lang):
        return True
    # (b) explicit restore/keep-original intent + Latin letters present.
    if _LEGAL_NAME_HINT_RE.search(_issue_text(issue)) and _LATIN_LETTER_RE.search(repl):
        return True
    # (c) structural proper-name / index-letter check: the replacement is
    #     essentially the source text (a bare name, heading, or index letter).
    src_clean = _clean_name_text(source)
    repl_clean = _clean_name_text(repl)
    if src_clean and len(src_clean) <= 80 and _LATIN_LETTER_RE.search(src_clean):
        if repl_clean.lower() == src_clean.lower():
            return True
        if (len(repl_clean) <= 3 and repl_clean.isalpha()
                and repl_clean.lower() == src_clean.lower()):
            return True
    return False


# ---------------------------------------------------------------------------
# §1.3 — replacement safety gates
# ---------------------------------------------------------------------------

def check_replacement_safety(
    issue: dict[str, Any],
    source: str,
    current_tr: str,
    replacement: str,
    target_lang: str = "zh-Hans",
    expected_slot_indices: set[int] | None = None,
    locked_keep_names: set[str] | None = None,
) -> tuple[bool, str]:
    """Validate a proposed replacement against six safety gates.

    Returns ``(True, "")`` when safe, else ``(False, short_chinese_reason)``.
    """
    repl = _text(replacement)
    repl_stripped = repl.strip()
    cur = _text(current_tr)
    src = _text(source)
    issue_text = _issue_text(issue)
    issue_type = _text(issue.get("type")).lower()

    # --- Gate 1: non-empty --------------------------------------------------
    if not repl_stripped:
        return False, "缺少完整替换译文"

    # --- Gate 2: slot marker integrity -------------------------------------
    if expected_slot_indices is not None and len(expected_slot_indices) > 1:
        if MARKER_RE.search(cur) or MARKER_RE.search(repl):
            repl_markers = set(marker_indices(repl))
            if repl_markers and repl_markers != set(expected_slot_indices):
                return False, "槽位标记不完整或错乱"

    # --- Gate 3: target language / legal original-name whitelist -----------
    legal_name = is_legal_original_name_fix(
        issue, src, cur, repl_stripped, target_lang
    )
    if not legal_name:
        if not detect_script_match(repl_stripped, target_lang):
            return False, "替换译文与目标语言不符"
        if src.strip() and repl_stripped == src.strip() and len(repl_stripped) > 20:
            return False, "替换译文与原文相同"

    # --- Gate 4: net length & parenthetical note anti-truncation -----------
    orig_net = _net(cur)
    repl_net = _net(repl)
    dedup_intent = bool(_DEDUP_HINT_RE.search(issue_text))
    if issue_type != "omission" and not dedup_intent:
        # Parenthetical foreign gloss check runs FIRST so a dropped gloss
        # always reports the specific reason, even if the sentence also
        # shrinks by more than 25%.
        if _PAREN_GLOSS_RE.search(cur):
            cur_glosses = _PAREN_GLOSS_RE.findall(cur)
            repl_glosses = _PAREN_GLOSS_RE.findall(repl)
            if cur_glosses and not repl_glosses:
                return False, "替换译文疑似删除括号外文注"
        # Guard: never strip brackets when the issue explicitly talks
        # about brackets / parenthetical notes.
        if not _BRACKET_HINT_RE.search(issue_text):
            if ("（" in cur or "(" in cur) and not (
                "（" in repl or "(" in repl
            ):
                return False, "替换译文疑似删除括号外文注"
        if len(orig_net) >= 24 and len(repl_net) < len(orig_net) * 0.75:
            return False, "替换译文疑似大幅删减"

    # --- Gate 5: digit / year preservation ---------------------------------
    if not _NUMBER_FIX_HINT_RE.search(issue_text):
        cur_numbers = set(_DIGITS_RE.findall(cur))
        if cur_numbers:
            repl_numbers = set(_DIGITS_RE.findall(repl))
            if cur_numbers - repl_numbers:
                return False, "替换译文丢失数字或年份"

    # --- Gate 6: keep-original name & Bonaparte/Napoléon guard -------------
    if (
        "波拿巴" in issue_text
        and "拿破仑" in issue_text
        and "Bonaparte" in src
        and "Napol" not in src
    ):
        return False, "原文称谓区分（波拿巴/拿破仑），请人工确认"

    if locked_keep_names:
        for name in locked_keep_names:
            locked = _text(name).strip()
            if not locked:
                continue
            if locked in cur and locked not in repl and not legal_name:
                return False, "疑似擅自音译已锁定保留人名"

    return True, ""


# ---------------------------------------------------------------------------
# §1.4 — auto-accept evaluation
# ---------------------------------------------------------------------------

def evaluate_auto_accept(
    issue: dict[str, Any],
    source: str = "",
    current_tr: str = "",
    target_lang: str = "zh-Hans",
    expected_slot_indices: set[int] | None = None,
    locked_keep_names: set[str] | None = None,
) -> tuple[bool, str]:
    """Decide whether an issue may be auto-accepted without human review."""
    confidence = _text(issue.get("confidence")).lower()
    if confidence != "high":
        return False, "非高置信建议"

    issue_type = _text(issue.get("type")).lower()
    replacement = _text(issue.get("replacement")).strip()
    if issue_type not in AUTO_SAFE_TYPES:
        # Narrow escape hatch: high-confidence "other"/"reference" issues that
        # are really structural (slot markers) or legal original-name fixes may
        # proceed to the full safety gate. Everything else stays manual.
        allowed = False
        if issue_type in ("other", "reference") and replacement:
            if "槽位标记" in _issue_text(issue):
                allowed = True
            elif is_legal_original_name_fix(
                    issue, source, current_tr, replacement, target_lang):
                allowed = True
        if not allowed:
            return False, "语义/结构类建议需人工确认"

    if not replacement:
        return False, "缺少完整替换译文"

    return check_replacement_safety(
        issue,
        source,
        current_tr,
        replacement,
        target_lang=target_lang,
        expected_slot_indices=expected_slot_indices,
        locked_keep_names=locked_keep_names,
    )


# ---------------------------------------------------------------------------
# §1.5 — grouping of unresolved term / name issues
# ---------------------------------------------------------------------------

def extract_group_key(issue: dict[str, Any]) -> tuple[str, str]:
    """Extract a clean ``(group_key, display_label)`` for clustering.

    Priority 1: quoted Latin/French/English name or term in ``problem``/``quote``.
    Priority 2: quoted Chinese term when ``type == "term"``.
    Fallback: ``("", "")`` (ungrouped).
    """
    problem = _text(issue.get("problem"))
    quote = _text(issue.get("quote"))
    issue_type = _text(issue.get("type")).lower()

    # Priority 1: quoted Latin name/term.
    for haystack in (problem, quote):
        if not haystack:
            continue
        m = _QUOTED_LATIN_RE.search(haystack)
        if m:
            label = m.group(1).strip()
            if label:
                return label.lower(), label

    # Priority 1b: bare capitalised Latin proper-name token.
    for haystack in (problem, quote):
        if not haystack:
            continue
        m = _BARE_LATIN_NAME_RE.search(haystack)
        if m:
            label = m.group(1).strip()
            if label and len(label) >= 2:
                return label.lower(), label

    # Priority 2: quoted Chinese term for ``term`` issues.
    if issue_type == "term":
        m = _QUOTED_ZH_RE.search(problem)
        if m:
            label = m.group(1).strip()
            if label:
                return label, label

    return "", ""


def group_unresolved_issues(issues: list[dict[str, Any]]) -> dict[str, Any]:
    """Cluster unresolved issues by extracted key.

    Returns ``{"groups": [...], "total_grouped_issues": int, "ungrouped_count": int}``
    where groups have ``count >= 2`` and are sorted by
    ``(count desc, high_count desc, label asc)``.
    """
    buckets: dict[str, dict[str, Any]] = {}
    ungrouped = 0

    for issue in issues or []:
        if not isinstance(issue, dict):
            continue
        key, label = extract_group_key(issue)
        if not key:
            ungrouped += 1
            continue
        bucket = buckets.get(key)
        if bucket is None:
            bucket = {
                "key": key,
                "label": label,
                "count": 0,
                "high_count": 0,
                "auto_count": 0,
                "types": [],
                "sample_problem": "",
                "issue_ids": [],
            }
            buckets[key] = bucket
        bucket["count"] += 1
        if _text(issue.get("confidence")).lower() == "high":
            bucket["high_count"] += 1
        if issue.get("auto_acceptable") is True or issue.get("reliable") is True:
            bucket["auto_count"] += 1
        itype = _text(issue.get("type")).lower()
        if itype and itype not in bucket["types"]:
            bucket["types"].append(itype)
        if not bucket["sample_problem"]:
            bucket["sample_problem"] = _text(issue.get("problem"))
        iid = _text(issue.get("id") or issue.get("issue_id"))
        if iid:
            bucket["issue_ids"].append(iid)

    groups = [g for g in buckets.values() if g["count"] >= 2]
    groups.sort(
        key=lambda g: (-g["count"], -g["high_count"], g["label"].lower())
    )
    total_grouped = sum(g["count"] for g in groups)
    return {
        "groups": groups,
        "total_grouped_issues": total_grouped,
        "ungrouped_count": ungrouped,
    }


# ---------------------------------------------------------------------------
# §1.6 — batched light revision
# ---------------------------------------------------------------------------

_REVISION_SYSTEM = (
    "你是一名严谨的译文校对助手。只输出严格 JSON 对象，不要输出 JSON 以外的任何内容。\n"
    "任务：对每条待修订条目做最小限度的局部修改，使译文符合 suggestion 的要求。\n"
    "规则：\n"
    "- 只做 suggestion 要求的最小改动，其余文字保持原样，不得重写整句。\n"
    "- 必须原样保留所有 ⟦n⟧ 槽位标记及其顺序，不得增删或改动编号。\n"
    "- 不得删除数字、年份、括号外文注或已锁定保留的人名。\n"
    "- 若某条无需改动，replacement 直接返回原译文。\n"
    '输出格式：{"revisions": [{"issue_id": "…", "replacement": "…"}]}'
)


def _build_revision_user_prompt(
    items: list[dict[str, Any]], target_lang: str
) -> str:
    payload = []
    for item in items:
        payload.append({
            "issue_id": _text(item.get("issue_id") or item.get("id")),
            "source": _text(item.get("source")),
            "current_translation": _text(
                item.get("current_translation") or item.get("current_tr")
            ),
            "problem": _text(item.get("problem")),
            "suggestion": _text(item.get("suggestion")),
        })
    return (
        f"目标语言：{target_lang}\n"
        "待修订条目（JSON 数组）：\n"
        f"{json.dumps(payload, ensure_ascii=False)}\n"
        "请按上述格式返回全部条目的修订结果。"
    )


def _call_adapter(adapter: Any, system: str, user: str) -> str:
    """Call the LLM adapter through whichever method it exposes."""
    if adapter is None:
        return ""
    chat = getattr(adapter, "chat", None)
    if callable(chat):
        try:
            result = chat(system, user)
        except TypeError:
            result = chat(system_prompt=system, user_prompt=user)
        return _coerce_text(result)
    complete = getattr(adapter, "complete", None)
    if callable(complete):
        try:
            result = complete(system, user)
        except TypeError:
            result = complete(system_prompt=system, user_prompt=user)
        return _coerce_text(result)
    return ""


def _coerce_text(result: Any) -> str:
    if result is None:
        return ""
    if isinstance(result, str):
        return result
    if isinstance(result, dict):
        for key in ("text", "content", "output", "message"):
            if key in result and isinstance(result[key], str):
                return result[key]
        return json.dumps(result, ensure_ascii=False)
    return str(result)


def _parse_revisions(raw: str) -> dict[str, str]:
    """Safely parse ``{"revisions": [...]}`` from possibly noisy LLM output."""
    text = _text(raw).strip()
    if not text:
        return {}
    # Strip markdown fences if present.
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    data: Any = None
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        m = re.search(r"\{.*\}", text, re.S)
        if m:
            try:
                data = json.loads(m.group(0))
            except (ValueError, TypeError):
                data = None
    if not isinstance(data, dict):
        return {}
    revisions = data.get("revisions")
    if not isinstance(revisions, list):
        return {}
    out: dict[str, str] = {}
    for entry in revisions:
        if not isinstance(entry, dict):
            continue
        iid = _text(entry.get("issue_id") or entry.get("id")).strip()
        repl = entry.get("replacement")
        if iid and isinstance(repl, str) and repl.strip():
            out[iid] = repl
    return out


def batch_revise_missing(
    adapter: Any,
    items: list[dict[str, Any]],
    target_lang: str = "zh-Hans",
    batch_size: int = 10,
) -> dict[str, str]:
    """Lightweight batched JSON local revision.

    Sends batches of ``batch_size`` items to the LLM adapter and returns a
    mapping ``{issue_id: replacement}``. Items the model fails to return are
    simply absent from the result so the caller can fall back cleanly.
    """
    results: dict[str, str] = {}
    if not items:
        return results
    size = max(1, int(batch_size or 10))
    for start in range(0, len(items), size):
        batch = items[start:start + size]
        user = _build_revision_user_prompt(batch, target_lang)
        try:
            raw = _call_adapter(adapter, _REVISION_SYSTEM, user)
        except Exception:
            continue
        parsed = _parse_revisions(raw)
        if not parsed:
            continue
        for item in batch:
            iid = _text(item.get("issue_id") or item.get("id")).strip()
            if iid and iid in parsed:
                results[iid] = parsed[iid]
    return results
