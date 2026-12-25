"""Reusable translation templates, requirement history and per-book bindings.

Three layers, matching the user's request:

1. Every distinct set of "本次翻译要求" the user typed is kept as a history
   record, so a one-off instruction is never lost and can later be promoted.
2. A template fixes those requirements for reuse. Templates form a parent ->
   child hierarchy: a discipline-level card (历史学 / 物理学) can be refined
   into an author/school-level card (黑格尔 / 海德格尔). Only explicitly set
   fields travel down the chain; a child clears an inherited field with ``""``.
3. A book binds to one template plus optional reference Chinese translations.
   The bound template supplies prompt rules and optional glossary rows.

Nothing in this module is written into an exported book, a Markdown preview or
a report attachment. Template text only ever reaches the system prompt.
"""
from __future__ import annotations

import functools
import hashlib
import json
import re
import threading
from datetime import datetime
from typing import Any

from . import config, store, template_learner
from .manuscript import save_json
from .schemas import GlossaryEntry, TranslationSettings

MAX_REQUIREMENTS = 60
MAX_DEPTH = 8
MAX_TEXT = 4000

# Fields a template may fix. Anything else in a payload is ignored, so an
# uploaded/old config can never smuggle in model names, keys or budgets.
FIELD_KEYS = (
    "style", "syntax_mode", "rhetoric", "annotation_per_paragraph",
    "annotate_person_names", "custom_instructions", "points_per_chapter",
    "key_sentence_ratio", "recall_sensitivity", "glossary",
    "learned_profile", "source_lang", "target_lang",
)
BOOL_KEYS = ("annotation_per_paragraph", "annotate_person_names")
STYLE_KEYS = ("", "literal", "balanced", "popular", "popular_science")
# ``""`` = universal (any language pair). ``target_idiomatic`` / ``source_faithful``
# are the language-agnostic names; ``chinese`` / ``source`` stay as legacy aliases.
SYNTAX_KEYS = ("", "target_idiomatic", "source_faithful", "chinese", "source")
RHETORIC_KEYS = ("", "aware", "conservative", "off")
KIND_LABELS = {
    "general": "通用", "discipline": "学科", "author": "人物",
    "school": "流派/学派", "custom": "自定义",
}

BUILTINS: tuple[dict[str, Any], ...] = (
    {
        "id": "tpl-academic", "name": "通用学术直译模板", "kind": "general",
        "parent": "", "tags": ["通用"], "notes": "默认起点：严格直译、术语稳定、括注克制。",
        "fields": {
            "style": "literal",
            "annotation_per_paragraph": True,
            "annotate_person_names": True,
            "custom_instructions": "保持论证的原有顺序与否定／条件关系；不补写解释，不把概念改写成通俗说法。",
        },
    },
    {
        "id": "tpl-history", "name": "历史学翻译模板", "kind": "discipline",
        "parent": "tpl-academic", "tags": ["历史学", "史料", "年代"],
        "notes": "适用于史学著作：纪年、地名、机构名与史料引文的处理。可再细分为人物或流派模板。",
        "fields": {
            "custom_instructions": (
                "纪年、日期、朝代、地名与档案编号一律照原文直译或按原文数字保留，不做换算；"
                "史料引文与作者转述必须可区分，不得把引文改写成间接叙述；"
                "机构名、条约名、档案名采用通行译名并在全书保持一致。"
            ),
            "recall_sensitivity": "medium",
        },
    },
    {
        "id": "tpl-physics", "name": "物理学翻译模板", "kind": "discipline",
        "parent": "tpl-academic", "tags": ["物理学", "公式", "量纲"],
        "notes": "适用于物理学著作：符号、量纲、公式编号与单位的处理。",
        "fields": {
            "custom_instructions": (
                "物理量符号、公式编号、单位、矢量与下标保持原样；"
                "定律名、效应名、粒子名采用该学科通行译名，全书一致；"
                "不得把定性描述改写成定量结论，也不得替原文补足推导步骤。"
            ),
            "glossary": [
                {"source": "mass", "target": "质量", "forbidden": []},
                {"source": "energy", "target": "能量", "forbidden": []},
            ],
        },
    },
    {
        "id": "tpl-popular", "name": "通俗读物翻译模板", "kind": "discipline",
        "parent": "tpl-academic", "tags": ["通俗", "大众读者", "可读性"],
        "notes": "面向普通读者的通俗著作：句式可拆分合并，但例子、比喻与作者语气一律保留。",
        "fields": {
            "style": "popular",
            "rhetoric": "aware",
            "custom_instructions": (
                "比喻、谚语与幽默先判断修辞功能再翻译，目标语没有现成说法时保留原意象，不硬套目标语成语；"
                "不加入网络用语或本土典故，不替作者补充解释。"
            ),
        },
    },
    {
        "id": "tpl-popsci", "name": "科普著作翻译模板", "kind": "discipline",
        "parent": "tpl-academic", "tags": ["科普", "科学写作", "类比"],
        "notes": "科普著作：定义与限定条件不丢，类比与幽默照译，语言平实清楚。",
        "fields": {
            "style": "popular_science",
            "rhetoric": "aware",
            "custom_instructions": (
                "定义、限定条件、数量与因果链逐项保留；长句可拆分但不得改变逻辑关系；"
                "专业术语全书一致，类比与幽默保留原有意象，不补充原文没有的科学解释。"
            ),
        },
    },
)

# Added after the first release. Existing installations already have
# ``seeded=True``; this set lets the two reader-friendly templates appear
# once without resurrecting any template the user deliberately deleted.
NEWER_BUILTIN_IDS = frozenset({"tpl-popular", "tpl-popsci"})


# Every read-modify-write of templates.json holds this lock. Sync endpoints run
# on FastAPI's threadpool, so a drag-reorder racing a studio merge used to drop
# one side's change silently. Re-entrant: writers call load()/save_template().
LOCK = threading.RLock()


def locked(fn: Any) -> Any:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        with LOCK:
            return fn(*args, **kwargs)
    return wrapper


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _new_id(prefix: str) -> str:
    return prefix + datetime.now().strftime("%Y%m%d%H%M%S%f") + \
        hashlib.sha256(str(datetime.now().timestamp()).encode()).hexdigest()[:4]


def _blank() -> dict[str, Any]:
    return {"version": 1, "seeded": False, "seed_version": 2,
            "requirements": [], "templates": [], "bindings": {}}


@locked
def load() -> dict[str, Any]:
    data = store.read_json(config.TEMPLATES_FILE, {})
    if not isinstance(data, dict):
        data = {}
    for key, default in _blank().items():
        if key == "version":
            data.setdefault(key, 1)
        elif key == "seeded":
            data.setdefault(key, False)
        elif key == "seed_version":
            data.setdefault(key, 1)
        elif isinstance(default, dict):
            if not isinstance(data.get(key), dict):
                data[key] = {}
        elif isinstance(default, list):
            if not isinstance(data.get(key), list):
                data[key] = []
    if not data["seeded"]:
        seed_builtins(data)
        data["seed_version"] = 2
        save(data)
    elif int(data.get("seed_version", 1) or 1) < 2:
        seed_builtins(data, only=NEWER_BUILTIN_IDS)
        data["seed_version"] = 2
        save(data)
    return data


def save(data: dict[str, Any]) -> None:
    data["version"] = 1
    save_json(config.TEMPLATES_FILE, data)


def seed_builtins(data: dict[str, Any], only: set[str] | frozenset[str] | None = None) -> None:
    """Seed once; a user deletion is never resurrected on the next read.

    ``only`` is used for builtins added in a later release: those are seeded
    once via ``seed_version`` and never re-added after the user deletes them.
    """
    known = {str(t.get("id", "")) for t in data["templates"]}
    for tpl in BUILTINS:
        if only is not None and tpl["id"] not in only:
            continue
        if tpl["id"] in known:
            continue
        data["templates"].append({
            **tpl, "enabled": True, "reference_ids": [], "version": 1,
            "created_at": _now(), "updated_at": _now(), "history": [],
            "builtin": True, "allow_cross_recall": False,
            "fields": normalize_fields(tpl.get("fields") or {}),
        })
    data["seeded"] = True


# ---------- field validation ----------

def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _is_builtin_id(template_id: Any) -> bool:
    """Builtin base templates (``tpl-*``) never lend their craft to other books."""
    return str(template_id or "").strip().startswith("tpl-")


def default_allow_cross_recall(template_id: Any, builtin: bool = False) -> bool:
    """Cross-template recall default: off for builtin ``tpl-*``, on for custom/learned."""
    if builtin or _is_builtin_id(template_id):
        return False
    return True


def _allow_cross_recall(t: dict[str, Any]) -> bool:
    """Resolve the stored flag, falling back to the id/builtin default."""
    raw = t.get("allow_cross_recall")
    if isinstance(raw, bool):
        return raw
    if raw is not None and str(raw).strip() != "":
        return _as_bool(raw)
    return default_allow_cross_recall(t.get("id"), bool(t.get("builtin")))


def _clean_learned_profile(raw: Any) -> dict[str, Any] | None:
    """Canonical ``learned-template/v3`` only; ``v2`` cards are dropped."""
    return template_learner.clean_v3_profile(raw)


def normalize_fields(raw: Any) -> dict[str, Any]:
    """Whitelist + coerce. ``""`` is a meaningful value: it clears inheritance."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for key in FIELD_KEYS:
        if key not in raw:
            continue
        value = raw[key]
        if value is None:
            continue
        if key in BOOL_KEYS:
            if str(value).strip() == "":
                continue
            out[key] = _as_bool(value)
        elif key == "style":
            if str(value) in STYLE_KEYS:
                if value != "":
                    out[key] = str(value)
        elif key == "rhetoric":
            if str(value) in RHETORIC_KEYS:
                if value != "":
                    out[key] = str(value)
        elif key == "syntax_mode":
            if str(value) in SYNTAX_KEYS:
                if value != "":
                    out[key] = str(value)
        elif key == "learned_profile":
            cleaned = _clean_learned_profile(value)
            if cleaned:
                out[key] = cleaned
        elif key == "recall_sensitivity":
            if str(value) in {"", "low", "medium", "high"}:
                if value != "":
                    out[key] = str(value)
        elif key == "points_per_chapter":
            if str(value).strip() == "":
                continue
            try:
                out[key] = max(3, min(8, int(value)))
            except (TypeError, ValueError):
                continue
        elif key == "key_sentence_ratio":
            if str(value).strip() == "":
                continue
            try:
                out[key] = min(0.30, max(0.01, float(value)))
            except (TypeError, ValueError):
                continue
        elif key == "glossary":
            rows = []
            for row in value if isinstance(value, list) else []:
                if not isinstance(row, dict):
                    continue
                src, dst = str(row.get("source", "")).strip(), str(row.get("target", "")).strip()
                if not src or not dst:
                    continue
                rows.append({"source": src[:120], "target": dst[:120],
                             "forbidden": [str(x).strip() for x in
                                           (row.get("forbidden") or []) if str(x).strip()][:8]})
            out[key] = rows[:100]
        else:
            out[key] = str(value)[:MAX_TEXT]
    return out


def glossary_entries(fields: dict[str, Any]) -> list[GlossaryEntry]:
    """Template rows and learned_profile terms join per-unit matching."""
    out: list[GlossaryEntry] = []
    seen: set[str] = set()
    for row in fields.get("glossary") or []:
        if isinstance(row, dict) and row.get("source") and row.get("target"):
            src = str(row["source"]).strip()
            key = src.lower()
            if key and key not in seen:
                seen.add(key)
                out.append(GlossaryEntry(source=src, target=str(row["target"]).strip(),
                                         forbidden=row.get("forbidden") or [],
                                         status="suggested"))
    profile = fields.get("learned_profile")
    if isinstance(profile, dict):
        for row in profile.get("terms") or []:
            if isinstance(row, dict) and row.get("source") and row.get("target"):
                src = str(row["source"]).strip()
                key = src.lower()
                if key and key not in seen:
                    seen.add(key)
                    out.append(GlossaryEntry(source=src, target=str(row["target"]).strip(),
                                             forbidden=[], status="suggested"))
    return out


def apply_fields(settings: TranslationSettings, fields: dict[str, Any]) -> TranslationSettings:
    """Explicit user action: copy a template's effective fields into a book."""
    for key, value in fields.items():
        if key == "glossary" or value == "" or value is None:
            continue
        if key in {"style", "syntax_mode", "rhetoric",
                   "annotation_per_paragraph", "annotate_person_names",
                   "custom_instructions", "points_per_chapter", "key_sentence_ratio",
                   "recall_sensitivity"}:
            setattr(settings, key, value)
    return settings


# ---------- template hierarchy ----------

def _by_id(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(t.get("id", "")): t for t in data["templates"]
            if isinstance(t, dict) and t.get("id")}


def chain(template_id: str, data: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Root -> leaf. A broken/cyclic chain is cut rather than looping forever."""
    data = data or load()
    index = _by_id(data)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    cur = str(template_id or "")
    while cur and cur in index and cur not in seen and len(out) < MAX_DEPTH:
        seen.add(cur)
        node = index[cur]
        out.append(node)
        cur = str(node.get("parent", "") or "")
    out.reverse()
    return out


def would_cycle(template_id: str, parent: str, data: dict[str, Any]) -> bool:
    if not parent or not template_id:
        return False
    if parent == template_id:
        return True
    return any(str(n.get("id", "")) == template_id for n in chain(parent, data))


def effective(template_id: str, data: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Resolve inherited fields. Empty strings clear the inherited value."""
    data = data or load()
    nodes = chain(template_id, data)
    if not nodes:
        return None
    fields: dict[str, Any] = {}
    refs: list[str] = []
    for node in nodes:
        for key, value in (node.get("fields") or {}).items():
            if key not in FIELD_KEYS:
                continue
            if value == "" or value is None or value == []:
                fields.pop(key, None)
            else:
                fields[key] = value
        for rid in node.get("reference_ids") or []:
            if rid not in refs:
                refs.append(rid)
    leaf = nodes[-1]
    enabled = all(n.get("enabled", True) for n in nodes)
    return {
        "id": str(leaf.get("id", "")), "name": str(leaf.get("name", "")),
        "kind": str(leaf.get("kind", "custom")),
        "parent": str(leaf.get("parent", "") or ""),
        "chain": [str(n.get("name", "")) for n in nodes],
        "chain_ids": [str(n.get("id", "")) for n in nodes],
        "depth": len(nodes) - 1,
        "tags": [str(x) for x in (leaf.get("tags") or [])][:12],
        "notes": str(leaf.get("notes", "") or ""),
        "enabled": enabled, "fields": fields, "reference_ids": refs,
        "allow_cross_recall": _allow_cross_recall(leaf),
        "version": int(leaf.get("version", 1) or 1),
        "updated_at": str(leaf.get("updated_at", "") or ""),
    }


@locked
def backfill_requirements() -> int:
    """One-time: rescue requirements already typed into existing projects.

    The template library is new, but books imported earlier may already carry
    a custom_instructions value in their settings.json. Harvest them once so
    the user does not lose requirements they "proposed before".
    """
    data = load()
    if data.get("backfilled"):
        return 0
    added = 0
    try:
        projects = sorted(config.PROJECTS_DIR.glob("*"))
    except OSError:
        projects = []
    for d in projects:
        if not d.is_dir() or not store.p_settings(d.name).exists():
            continue
        raw = store.read_json(store.p_settings(d.name), {})
        if not isinstance(raw, dict):
            continue
        text = str(raw.get("custom_instructions", "") or "").strip()
        if not text:
            continue
        result = record_requirement(text, d.name, "既有项目的要求", raw)
        if result.get("ok") and not result.get("duplicate"):
            added += 1
    data = load()
    data["backfilled"] = True
    save(data)
    return added


def _normalize_learned_books(raw: Any) -> list[dict[str, str]]:
    """Books whose paired editions were used to learn this template."""
    out: list[dict[str, str]] = []
    for row in raw if isinstance(raw, list) else []:
        if isinstance(row, str):
            row = {"name": row}
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or row.get("original_title") or "").strip()
        if not name:
            continue
        out.append({
            "name": name[:120],
            "original": str(row.get("original") or row.get("original_title") or "")[:120],
            "book_id": str(row.get("book_id") or "")[:80],
            "reference_id": str(row.get("reference_id") or "")[:80],
            "learned_by": str(row.get("learned_by") or "")[:20],
        })
    return out[:50]


def public() -> dict[str, Any]:
    backfill_requirements()
    data = load()
    learned_map: dict[str, list[dict[str, Any]]] = {}
    try:
        from . import studio as studio_mod
        learned_map = studio_mod.learned_books_map()
    except Exception:
        learned_map = {}
    items = []
    for t in data["templates"]:
        if not isinstance(t, dict) or not t.get("id"):
            continue
        eff = effective(str(t["id"]), data) or {}
        inherited = {k: v for k, v in (eff.get("fields") or {}).items()
                     if k not in (t.get("fields") or {})}
        items.append({
            "id": t["id"], "name": t.get("name", ""), "kind": t.get("kind", "custom"),
            "parent": t.get("parent", "") or "", "tags": t.get("tags") or [],
            "notes": t.get("notes", ""), "enabled": t.get("enabled", True),
            "version": t.get("version", 1), "fields": t.get("fields") or {},
            "inherited": inherited, "effective": eff.get("fields") or {},
            "reference_ids": t.get("reference_ids") or [],
            "learned_books": t.get("learned_books") or learned_map.get(t["id"], []),
            "chain": eff.get("chain") or [], "depth": eff.get("depth", 0),
            "builtin": bool(t.get("builtin")),
            "allow_cross_recall": _allow_cross_recall(t),
            "children": [str(x.get("id", "")) for x in data["templates"]
                         if isinstance(x, dict) and x.get("parent") == t["id"]],
            "created_at": t.get("created_at", ""), "updated_at": t.get("updated_at", ""),
            "history": (t.get("history") or [])[-8:],
        })
    return {
        "templates": items,
        "kinds": [{"id": k, "label": v} for k, v in KIND_LABELS.items()],
        "requirements": requirements(),
        "stats": {"total": len(items), "enabled": sum(1 for x in items if x["enabled"]),
                  "children": sum(1 for x in items if x["parent"]),
                  "requirements": len(data["requirements"])},
    }


def _snapshot(t: dict[str, Any]) -> dict[str, Any]:
    """Everything needed to undo one saved template modification."""
    return {
        "version": int(t.get("version", 1) or 1), "at": _now(),
        "name": t.get("name", ""), "kind": t.get("kind", "custom"),
        "parent": t.get("parent", "") or "", "tags": t.get("tags") or [],
        "notes": t.get("notes", ""), "fields": t.get("fields") or {},
        "reference_ids": t.get("reference_ids") or [],
        "enabled": bool(t.get("enabled", True)),
        "allow_cross_recall": _allow_cross_recall(t),
        "learned_books": t.get("learned_books") or [],
    }


@locked
def save_template(payload: dict[str, Any]) -> dict[str, Any]:
    data = load()
    tpl_id = str(payload.get("id", "") or "").strip()
    name = str(payload.get("name", "") or "").strip()[:60]
    if not name:
        raise ValueError("模板名称不能为空")
    parent = str(payload.get("parent", "") or "").strip()
    kind = str(payload.get("kind", "custom") or "custom")
    if kind not in KIND_LABELS:
        kind = "custom"
    fields = normalize_fields(payload.get("fields") or {})
    refs = [str(x) for x in (payload.get("reference_ids") or []) if str(x).strip()][:20]
    tags = [str(x).strip()[:24] for x in (payload.get("tags") or []) if str(x).strip()][:12]
    if isinstance(payload.get("tags"), str):
        tags = [x.strip()[:24] for x in re.split(r"[,，;；\s]+", payload["tags"]) if x.strip()][:12]
    notes = str(payload.get("notes", "") or "")[:1000]
    learned_payload = payload.get("learned_books")
    raw_allow = payload.get("allow_cross_recall")
    allow_cross_recall = (None if raw_allow is None or str(raw_allow).strip() == ""
                          else _as_bool(raw_allow))

    index = _by_id(data)
    if tpl_id and tpl_id in index:
        if parent and would_cycle(tpl_id, parent, data):
            raise ValueError("母模板不能是自己或其后代，否则会形成继承环")
        if parent and parent not in index:
            raise ValueError("母模板不存在")
        if parent and len(chain(parent, data)) >= MAX_DEPTH:
            raise ValueError(f"模板继承层数不得超过 {MAX_DEPTH} 层")
        t = index[tpl_id]
        if allow_cross_recall is None:
            allow_cross_recall = _allow_cross_recall(t)
        # Autosave fires on every debounce. Only a real content change creates
        # a new version / history entry, otherwise a single typed sentence
        # would produce dozens of identical versions.
        changed = any(t.get(k) != v for k, v in {
            "name": name, "kind": kind, "parent": parent, "tags": tags,
            "notes": notes, "fields": fields, "reference_ids": refs,
            "enabled": bool(payload.get("enabled", True)),
            "allow_cross_recall": allow_cross_recall,
        }.items())
        if changed:
            t["history"] = ((t.get("history") or []) + [_snapshot(t)])[-12:]
            t["version"] = int(t.get("version", 1) or 1) + 1
        t.update({"name": name, "kind": kind, "parent": parent, "tags": tags,
                  "notes": notes, "fields": fields, "reference_ids": refs,
                  "learned_books": (_normalize_learned_books(learned_payload)
                                    if learned_payload is not None
                                    else _normalize_learned_books(t.get("learned_books") or [])),
                  "enabled": bool(payload.get("enabled", True)),
                  "allow_cross_recall": allow_cross_recall,
                  "updated_at": _now()})
        created = False
    else:
        if not tpl_id:
            tpl_id = _new_id("tpl-")
        if parent and parent not in index:
            raise ValueError("母模板不存在")
        if parent and len(chain(parent, data)) >= MAX_DEPTH:
            raise ValueError(f"模板继承层数不得超过 {MAX_DEPTH} 层")
        if allow_cross_recall is None:
            allow_cross_recall = default_allow_cross_recall(tpl_id, False)
        t = {"id": tpl_id, "name": name, "kind": kind, "parent": parent,
             "tags": tags, "notes": notes, "fields": fields, "reference_ids": refs,
             "learned_books": _normalize_learned_books(learned_payload or []),
             "enabled": bool(payload.get("enabled", True)), "builtin": False,
             "allow_cross_recall": allow_cross_recall,
             "version": 1, "history": [], "created_at": _now(), "updated_at": _now()}
        data["templates"].append(t)
        created = True
    save(data)
    return {"ok": True, "created": created, "id": tpl_id,
            "template": effective(tpl_id)}


@locked
def undo_template(template_id: str) -> dict[str, Any]:
    """Restore the snapshot saved immediately before the latest modification."""
    data = load()
    index = _by_id(data)
    if template_id not in index:
        raise ValueError("模板不存在")
    t = index[template_id]
    history = list(t.get("history") or [])
    if not history:
        raise ValueError("该模板没有可撤销的保存")
    snap = history.pop()
    for key in ("name", "kind", "parent", "tags", "notes", "fields",
                "reference_ids", "enabled", "learned_books"):
        if key in snap:
            t[key] = snap[key]
    t["version"] = int(snap.get("version", max(1, int(t.get("version", 1) or 1) - 1)))
    t["history"] = history
    t["updated_at"] = _now()
    save(data)
    return {"ok": True, "template": effective(template_id, data)}


def _merge_v3_profiles(source: dict[str, Any], target: dict[str, Any],
                       source_id: str = "") -> dict[str, Any] | None:
    """Union two ``learned-template/v3`` cards; ``v2`` cards are dropped."""
    source = template_learner.clean_v3_profile(source) or {}
    target = template_learner.clean_v3_profile(target) or {}
    if not source and not target:
        return None

    def _union(key: str, cap: int) -> list[dict[str, Any]]:
        rows: dict[tuple[str, str], dict[str, Any]] = {}
        for src in (target, source):
            for row in src.get(key) or []:
                if not isinstance(row, dict):
                    continue
                trigger = str(row.get("trigger") or "")
                if not trigger:
                    continue
                k = (str(row.get("dimension") or ""), trigger)
                if k in rows:
                    rows[k]["support_count"] = (int(rows[k].get("support_count", 1) or 1)
                                                + int(row.get("support_count", 1) or 1))
                else:
                    rows[k] = dict(row)
        return sorted(rows.values(),
                      key=lambda r: int(r.get("support_count", 1) or 1),
                      reverse=True)[:cap]

    exemplars: list[dict[str, Any]] = []
    seen_ex: set[str] = set()
    for src in (target, source):
        for row in src.get("exemplars") or []:
            if not isinstance(row, dict):
                continue
            key = str(row.get("source") or "").strip().lower()
            if not key or key in seen_ex:
                continue
            seen_ex.add(key)
            exemplars.append(dict(row))
            if len(exemplars) >= 6:
                break

    terms: list[dict[str, str]] = []
    seen_terms: set[str] = set()
    for src in (target, source):
        for row in src.get("terms") or []:
            if not isinstance(row, dict) or not row.get("source") or not row.get("target"):
                continue
            key = str(row["source"]).strip().lower()
            if key and key not in seen_terms:
                seen_terms.add(key)
                terms.append({"source": str(row["source"])[:120],
                              "target": str(row["target"])[:120]})

    provenance = dict(source.get("provenance") or {})
    provenance.update(target.get("provenance") or {})
    provenance["merged_from"] = str(source_id or "")
    profile = {
        "schema": "learned-template/v3",
        "genre": str(target.get("genre") or source.get("genre") or "")[:40],
        "scope": str(target.get("scope") or source.get("scope") or "")[:200],
        "signals": dict(source.get("signals") or {}) | dict(target.get("signals") or {}),
        "genre_craft": _union("genre_craft", 8),
        "universal_craft": _union("universal_craft", 4),
        "exemplars": exemplars[:6],
        "avoid": list(dict.fromkeys(
            [str(x) for x in list(target.get("avoid") or []) + list(source.get("avoid") or [])]))[:6],
        "terms": terms[:40],
        "quality_warning": str(target.get("quality_warning")
                               or source.get("quality_warning") or "")[:240],
        "provenance": provenance,
    }
    return template_learner.clean_v3_profile(profile) or profile


def _is_chinese_variant(lang: str) -> bool:
    """``zh`` / ``zh-Hans`` / ``zh-Hant`` / ``zh_CN`` ... all count as Chinese."""
    return str(lang or "").strip().lower().replace("_", "-").split("-")[0] == "zh"


def _pair_is_en_to_zh(source_lang: str, target_lang: str) -> bool:
    """True when the EN->ZH glossary of ``tpl-physics`` is actually usable.

    ``source_lang`` empty means "unknown/universal", so we fall back to the
    target side: any Chinese variant target is treated as EN->ZH.
    """
    src = str(source_lang or "").strip().lower().replace("_", "-")
    dst = str(target_lang or "").strip().lower().replace("_", "-")
    if src:
        return src.split("-")[0] == "en" and _is_chinese_variant(dst)
    return _is_chinese_variant(dst)


@locked
def merge_templates(source_id: str, target_id: str,
                    source_lang: str = "", target_lang: str = "zh-Hans") -> dict[str, Any]:
    """Merge template A's content into template B; both remain in the library.

    ``source_lang`` / ``target_lang`` describe the language pair the merge is
    for. They only gate language-specific payloads (currently the EN->ZH
    glossary baked into ``tpl-physics``) so English->Chinese physics terms
    never leak into ``zh->en`` or ``fr->de`` merges.
    """
    source_id, target_id = str(source_id or ""), str(target_id or "")
    if not source_id or not target_id:
        raise ValueError("请选择源模板和要合并到的模板")
    if source_id == target_id:
        raise ValueError("源模板和目标模板不能相同")
    data = load()
    index = _by_id(data)
    if source_id not in index or target_id not in index:
        raise ValueError("模板不存在")
    source = effective(source_id, data) or {}
    target = effective(target_id, data) or {}
    sf, tf = source.get("fields") or {}, target.get("fields") or {}
    merged = dict(sf)
    merged.update(tf)

    def text_lines(value: Any) -> list[str]:
        return [x.strip() for x in str(value or "").splitlines() if x.strip()]

    target_lines = text_lines(tf.get("custom_instructions"))
    source_lines = text_lines(sf.get("custom_instructions"))
    if source_lines:
        header = f"§MERGED_FROM: {source.get('name', '')}"
        additions = [x for x in source_lines if x not in target_lines
                     and not x.startswith("§MERGED_FROM:")]
        if additions:
            target_lines += ["", header] + additions
    merged["custom_instructions"] = ("\n".join(target_lines)).strip()[:2000]

    # Language gate: the built-in physics template ships an EN->ZH glossary.
    # Only carry it when the merge really targets EN->ZH, otherwise English
    # physics terms would leak into zh->en / fr->de templates.
    en_to_zh = _pair_is_en_to_zh(source_lang, target_lang)

    def _glossary_ok(tid: str, fields: dict[str, Any]) -> bool:
        if en_to_zh:
            return True
        if str(tid or "") == "tpl-physics":
            return False
        # Cards that declare their own pair are honoured; undeclared ones pass.
        card_src = str(fields.get("source_lang") or "").strip().lower()
        card_dst = str(fields.get("target_lang") or "").strip().lower()
        if card_src or card_dst:
            return (card_src.split("-")[0] == str(source_lang or "").strip().lower().split("-")[0]
                    and card_dst.split("-")[0] == str(target_lang or "").strip().lower().split("-")[0])
        return True

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for tid, fields in ((target_id, tf), (source_id, sf)):
        if not _glossary_ok(tid, fields):
            continue
        for row in list(fields.get("glossary") or []):
            if not isinstance(row, dict):
                continue
            key = str(row.get("source", "")).strip().lower()
            if key and key not in seen:
                seen.add(key)
                rows.append(dict(row))
    if rows:
        merged["glossary"] = rows[:60]
    elif not en_to_zh:
        merged.pop("glossary", None)

    sp = sf.get("learned_profile") if isinstance(sf.get("learned_profile"), dict) else {}
    tp = tf.get("learned_profile") if isinstance(tf.get("learned_profile"), dict) else {}
    if sp or tp:
        profile = _merge_v3_profiles(sp, tp, source_id)
        if profile:
            merged["learned_profile"] = profile

    def books(rows: Any) -> list[dict[str, Any]]:
        out = []
        for row in rows or []:
            if isinstance(row, str):
                row = {"name": row}
            if isinstance(row, dict) and row.get("name"):
                out.append(dict(row))
        return out
    # effective() only resolves fields; walk the inheritance chains so a
    # merged template also inherits the books learned by every ancestor.
    try:
        from . import studio as studio_mod
        learned_map = studio_mod.learned_books_map()
    except Exception:
        learned_map = {}

    def chain_books(tid: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for node in chain(tid, data):
            rows.extend(books(node.get("learned_books")
                              or learned_map.get(str(node.get("id", "")), [])))
        return rows
    merged_books = chain_books(target_id) + chain_books(source_id)
    dedup_books = []
    seen_books: set[str] = set()
    for row in merged_books:
        key = str(row.get("name", ""))
        if key and key not in seen_books:
            seen_books.add(key)
            dedup_books.append(row)
    refs = list(dict.fromkeys(
        list(target.get("reference_ids") or []) + list(source.get("reference_ids") or [])))
    saved = save_template({
        "id": target_id, "name": target.get("name", "") or "合并模板",
        "kind": target.get("kind", "custom"), "parent": target.get("parent", ""),
        "tags": target.get("tags") or [], "notes": target.get("notes", ""),
        "fields": merged, "reference_ids": refs,
        "learned_books": dedup_books, "enabled": target.get("enabled", True),
    })
    return {"ok": True, "source_id": source_id, "target_id": target_id,
            "template": saved.get("template") or effective(target_id, data)}


@locked
def reorder_templates(ids: list[str]) -> dict[str, Any]:
    """Persist the library order after a drag-and-drop reorder."""
    data = load()
    index = _by_id(data)
    wanted = [str(x) for x in (ids or []) if str(x) in index]
    if not wanted:
        raise ValueError("模板顺序不能为空")
    seen: set[str] = set()
    ordered = []
    for tid in wanted:
        if tid in seen:
            continue
        seen.add(tid)
        ordered.append(index[tid])
    # Keep any template that was added concurrently, just after the known ones.
    ordered.extend(t for t in data["templates"]
                   if isinstance(t, dict) and t.get("id") not in seen)
    data["templates"] = ordered
    save(data)
    return {"ok": True, "ids": [str(t.get("id", "")) for t in ordered]}


@locked
def delete_template(template_id: str) -> dict[str, Any]:
    data = load()
    index = _by_id(data)
    if template_id not in index:
        raise ValueError("模板不存在")
    children = [t["name"] for t in data["templates"]
                if isinstance(t, dict) and t.get("parent") == template_id]
    if children:
        raise ValueError("请先删除或改挂子模板：" + "、".join(children[:5]))
    data["templates"] = [t for t in data["templates"]
                         if not (isinstance(t, dict) and t.get("id") == template_id)]
    for binding in data["bindings"].values():
        if isinstance(binding, dict) and binding.get("template_id") == template_id:
            binding["template_id"] = ""
            binding["updated_at"] = _now()
    save(data)
    return {"ok": True, "deleted": template_id, "unbound_books": True}


# ---------- requirement history ----------

def requirements() -> list[dict[str, Any]]:
    data = load()
    return [r for r in data["requirements"] if isinstance(r, dict)][-MAX_REQUIREMENTS:]


@locked
def record_requirement(text: str, book_id: str = "", title: str = "",
                       settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Save a distinct set of user requirements; duplicates only get a new date."""
    body = str(text or "").strip()[:MAX_TEXT]
    if not body:
        return {"ok": False, "note": "本次附加要求为空，未写入历史"}
    data = load()
    key = hashlib.sha256(re.sub(r"\s+", "", body).encode("utf-8")).hexdigest()[:16]
    for r in reversed(data["requirements"]):
        if isinstance(r, dict) and r.get("hash") == key:
            r["last_seen_at"] = _now()
            r["uses"] = int(r.get("uses", 1) or 1) + 1
            save(data)
            return {"ok": True, "id": r["id"], "duplicate": True, "note": "该要求此前已保存，仅更新使用次数"}
    snapshot = {}
    if isinstance(settings, dict):
        for k in FIELD_KEYS:
            if k in settings and k != "glossary":
                snapshot[k] = settings[k]
    rec = {"id": _new_id("req-"), "hash": key, "text": body,
           "title": str(title or (body.splitlines()[0][:24]))[:60],
           "book_id": book_id, "settings": snapshot,
           "at": _now(), "last_seen_at": _now(), "uses": 1}
    data["requirements"] = (data["requirements"] + [rec])[-MAX_REQUIREMENTS:]
    save(data)
    return {"ok": True, "id": rec["id"], "duplicate": False, "requirement": rec}


def find_requirement(req_id: str) -> dict[str, Any] | None:
    return next((r for r in load()["requirements"]
                 if isinstance(r, dict) and r.get("id") == req_id), None)


@locked
def template_from_requirement(req_id: str, name: str = "", kind: str = "custom",
                              parent: str = "") -> dict[str, Any]:
    rec = find_requirement(req_id)
    if rec is None:
        raise ValueError("该条要求历史不存在")
    fields: dict[str, Any] = {"custom_instructions": rec["text"]}
    for k, v in (rec.get("settings") or {}).items():
        if k in FIELD_KEYS and k != "custom_instructions":
            fields[k] = v
    return save_template({"name": name or (rec["title"] + " 模板"),
                          "kind": kind, "parent": parent,
                          "fields": fields, "tags": [rec["title"][:24]],
                          "notes": "由翻译要求历史固定而来，可继续细分为人物／流派模板。"})


@locked
def delete_requirement(req_id: str) -> dict[str, Any]:
    data = load()
    before = len(data["requirements"])
    data["requirements"] = [r for r in data["requirements"]
                            if not (isinstance(r, dict) and r.get("id") == req_id)]
    save(data)
    return {"ok": True, "removed": before - len(data["requirements"])}


# ---------- per-book binding ----------

def binding(book_id: str) -> dict[str, Any]:
    b = load()["bindings"].get(book_id, {})
    if not isinstance(b, dict):
        b = {}
    return {"template_id": str(b.get("template_id", "") or ""),
            "reference_ids": [str(x) for x in (b.get("reference_ids") or [])],
            "apply_fields": bool(b.get("apply_fields", False)),
            "updated_at": str(b.get("updated_at", "") or "")}


@locked
def bind(book_id: str, template_id: str = "", reference_ids: list[str] | None = None,
         apply_fields_now: bool = False) -> dict[str, Any]:
    data = load()
    if template_id and template_id not in _by_id(data):
        raise ValueError("模板不存在")
    tpl = effective(template_id, data) if template_id else None
    if tpl is not None and not tpl["enabled"]:
        raise ValueError("该模板或其母模板已停用，请先在模板列表中启用")
    if reference_ids is None:
        reference_ids = binding(book_id)["reference_ids"]
    entry = {"template_id": template_id or "",
             "reference_ids": [str(x) for x in reference_ids][:20],
             "apply_fields": bool(apply_fields_now), "updated_at": _now()}
    data["bindings"][book_id] = entry
    save(data)
    return {"ok": True, "binding": entry, "template": tpl}


def active_for_book(book_id: str) -> dict[str, Any]:
    """Everything the translation prompt needs. Never returns exportable text.

    A book may carry a *temporary* template (``template_draft.json``) built in
    the workbench for this book only. Its fields are layered on top of the
    bound template, so the draft always wins for the fields it sets; the
    ``effective`` entry is what the translator actually receives.
    """
    b = binding(book_id)
    tpl = effective(b["template_id"]) if b["template_id"] else None
    if tpl is not None and not tpl["enabled"]:
        tpl = None
    refs = list(dict.fromkeys((tpl["reference_ids"] if tpl else []) + b["reference_ids"]))
    d = draft(book_id)
    df = d.get("fields") or {}
    eff = tpl
    if df:
        eff = {
            **(tpl or {"id": "book-draft", "name": "本书临时模板", "kind": "custom",
                       "chain": ["本书临时模板"], "version": 0, "enabled": True,
                       "reference_ids": [], "notes": ""}),
            "fields": {**((tpl or {}).get("fields") or {}), **df},
        }
        eff["chain"] = list(dict.fromkeys(list(eff.get("chain") or ["本书临时模板"])))
    return {"binding": b, "template": tpl, "draft": d, "effective": eff,
            "reference_ids": refs}


# ---------- book-local temporary template (the workbench's simplified editor) ----------

def draft(book_id: str) -> dict[str, Any]:
    data = store.read_json(store.p_template_draft(book_id), {})
    if not isinstance(data, dict):
        return {"fields": {}, "updated_at": ""}
    fields = normalize_fields(data.get("fields") or {})
    return {"fields": fields, "updated_at": str(data.get("updated_at", "") or "")}


@locked
def save_draft(book_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Store the temporary template for one book. Not a global template yet."""
    fields = normalize_fields(payload.get("fields") if isinstance(payload, dict) else payload)
    data = {"fields": fields, "updated_at": _now()}
    save_json(store.p_template_draft(book_id), data)
    return {"ok": True, "draft": draft(book_id)}


@locked
def clear_draft(book_id: str) -> dict[str, Any]:
    path = store.p_template_draft(book_id)
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
    return {"ok": True, "draft": draft(book_id)}


@locked
def pin_draft(book_id: str, name: str = "", kind: str = "custom",
              parent: str = "", bind_book: bool = True) -> dict[str, Any]:
    """Fix the book's temporary template as a reusable global template."""
    d = draft(book_id)
    fields = d.get("fields") or {}
    if not fields:
        raise ValueError("本书还没有临时模板内容，无需固定")
    title = (name or "").strip() or f"临时模板·{book_id[:12]}"
    created = save_template({"name": title, "kind": kind, "parent": parent,
                             "notes": "由工作台里的本书临时模板固定而来。",
                             "fields": fields, "enabled": True})
    if bind_book:
        bind(book_id, created["id"])
    return {"ok": True, "template": created["template"], "template_id": created["id"],
            "draft": d}


def prompt_text(tpl: dict[str, Any] | None) -> str:
    """Compact, bounded template card injected into the system prompt."""
    if not tpl or not tpl.get("enabled"):
        return ""
    lines = [f"模板：{tpl['name']}（{KIND_LABELS.get(tpl['kind'], tpl['kind'])}"
             + (f"；继承自 {' → '.join(tpl['chain'][:-1])}" if len(tpl["chain"]) > 1 else "")
             + "）"]
    f = tpl.get("fields") or {}
    profile = f.get("learned_profile")
    if isinstance(profile, dict) and profile.get("schema") == "learned-template/v3":
        card = template_learner.format_v3_prompt(profile)
        if card:
            lines.append(card)
        if f.get("custom_instructions"):
            lines.append("人工说明/补充（与上面译法卡冲突时以人工说明为准）："
                         + str(f["custom_instructions"])[:1000])
    elif f.get("custom_instructions"):
        lines.append("固定要求：" + str(f["custom_instructions"])[:1200])
    if f.get("glossary"):
        pairs = "；".join(f"{r.get('source', '')} → {r.get('target', '')}"
                         for r in f["glossary"][:20] if isinstance(r, dict))
        if pairs:
            lines.append("模板术语约定：" + pairs)
    extras = []
    if f.get("style"):
        labels = {"literal": "严格直译", "balanced": "直译兼顾可读",
                  "popular": "通俗读物", "popular_science": "科普著作"}
        extras.append("文风=" + labels.get(f["style"], str(f["style"])))
    if f.get("rhetoric"):
        labels = {"aware": "识别修辞", "conservative": "修辞保守", "off": "不做修辞改写"}
        extras.append("修辞=" + labels.get(f["rhetoric"], str(f["rhetoric"])))
    if f.get("syntax_mode"):
        labels = {"target_idiomatic": "目标语地道语序",
                  "source_faithful": "贴近原文结构",
                  "chinese": "中文句法重组", "source": "保留源语序"}
        extras.append("句法=" + labels.get(f["syntax_mode"], str(f["syntax_mode"])))
    if "annotation_per_paragraph" in f:
        extras.append("原词括注=" + ("开" if f["annotation_per_paragraph"] else "关"))
    if "annotate_person_names" in f:
        extras.append("人名原名括注=" + ("开" if f["annotate_person_names"] else "关"))
    if f.get("recall_sensitivity"):
        extras.append("回查灵敏度=" + str(f["recall_sensitivity"]))
    if extras:
        lines.append("模板字段偏好：" + "、".join(extras))
    return "\n".join(lines)[:4500]
