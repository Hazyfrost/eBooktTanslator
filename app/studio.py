"""Standalone template studio.

Two ways to build a reusable template without opening a book:

* upload an existing Chinese edition (and, optionally, the original book) and
  let the workbench pair them paragraph by paragraph;
* keep the learned details -- method lines, terminology, notes -- as editable
  text, so a human can delete or rewrite anything the model inferred.

Version differences are first-class here. A Chinese edition may omit a
paragraph, add a preface, or merge two paragraphs; those are *edition*
differences, not translation choices. Alignment reports them separately and
never turns them into learning samples.
"""
from __future__ import annotations

import math
import re
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from . import (alignment_cache, config, core_terms, formats, languages, local_review,
               model_cache, parallel, references, sampling, store, template_learner,
               templates, usage, voice)
from .manuscript import save_json

SESSIONS_DIR = config.DATA_DIR / "template_sessions"
MAX_PAIRS = 400
MAX_DEEP_PAIRS = 1600
MAX_LEARNING_SAMPLES = 320
MAX_PICK_SAMPLES = 32
DEEP_CHUNK = 40
LEARNING_LEVELS = {
    "quick": {"samples": 12, "label": "快速抽样"},
    "standard": {"samples": 36, "label": "标准抽样"},
    "deep": {"samples": None, "label": "深度整本"},
}
MAX_DEEP_SAMPLES = 240
V3_CRAFT_KEYS = ("genre", "genre_craft", "universal_craft", "exemplars",
                 "quality_warning")
_CANCEL_PROBE: Any = lambda: False


def cancel_requested() -> bool:
    try:
        return bool(_CANCEL_PROBE())
    except Exception:
        return False


def set_cancel_probe(probe: Any) -> None:
    global _CANCEL_PROBE
    _CANCEL_PROBE = probe or (lambda: False)
MAX_SAMPLES = 12
MAX_METHOD = 10
MAX_NOTES = 4000
METHOD_CHARS = 180

PAIR_STYLE_SYSTEM = """你是翻译模板分析助手。输入是「同一本书」的原文段落与一份已出版中译本的对应段落（成对给出），
以及程序检测到的版本差异统计。只输出严格 JSON 对象，不要输出 JSON 以外的任何内容。

任务：从这些成对样本中归纳这本中译本的**翻译方法与处理习惯**，供同一本书的后续翻译直接使用。

规则：
- 不要写“忠实原文、语言流畅、注意术语、保持风格”这类空话。每条 method 必须对应一个可检查的操作，
  并优先引用输入中给出的统计信号（字数比、句数比、平均句长、标点频次、括注比例等）。
- 按维度组织，每条以【断句】【句长】【句法】【标点】【专名/括注】【语气/修辞】之一开头。
- 只描述可观察的方法：句长与断句、语序、直译／意译程度、抽象名词与被动式的处理、术语与专名、
  括注与译名习惯、标点与段落节奏、语气与修辞处理。
- 每对样本里的原文和译文是**同一段文字**；若两者内容明显不一致（删改、增补、合并），
  那属于版本差异，不得当作译法归纳，也不得写进 method。
- 不得把具体事实、人物、情节当作译法；统计数字允许引用。不得整句摘抄原文或译文；
  需要举例时，原文和译文片段各自不超过 12 字。
- 不得提出与原始书稿内容冲突的要求，不得臆造译本信息。
- method 最多 10 条，每条 40–160 字；avoid 最多 4 条（这本译本不采用的做法或注意事项）。
- terms 只列在这份译本里反复出现、且能在配对样本中同时看到原文词与中文译法的术语（最多 20 条）。

输出格式：{"method": ["……"], "avoid": ["……"],
        "terms": [{"source": "原文词", "target": "中文译法"}]}"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _new_id() -> str:
    return "st-" + datetime.now().strftime("%Y%m%d%H%M%S%f")


def _path(sid: str) -> Path:
    return SESSIONS_DIR / f"{re.sub(r'[^A-Za-z0-9_-]', '', sid)}.json"


def _blank() -> dict[str, Any]:
    return {
        "id": "", "name": "", "created_at": "", "updated_at": "",
        "origin": {}, "stats": {}, "differences": [], "samples": [],
        "method": [], "avoid": [], "notes": "", "glossary": [],
        "pairs_total": 0, "learned_by": "", "kind": "book",
        "voice_stats": {}, "excluded": [], "books": [], "signals": {},
        "local_review": {}, "genre": "", "genre_craft": [],
        "universal_craft": [], "exemplars": [], "quality_warning": "",
    }


def save(data: dict[str, Any]) -> None:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    if isinstance(data, dict) and data.get("method") and not data.get("learned_profile"):
        data["learned_profile"] = structured_profile(data)
    save_json(_path(str(data.get("id", ""))), data)


def load(sid: str) -> dict[str, Any]:
    data = store.read_json(_path(sid), {})
    if not isinstance(data, dict) or not data.get("id"):
        raise ValueError("模板学习会话不存在")
    out = {**_blank(), **data}
    for key in ("method", "avoid", "glossary", "samples", "differences",
                "genre_craft", "universal_craft", "exemplars"):
        if not isinstance(out.get(key), list):
            out[key] = []
    return out


def public(session: dict[str, Any]) -> dict[str, Any]:
    out = dict(session)
    if not out.get("learned_profile"):
        out["learned_profile"] = structured_profile(out)
    out["stats"] = session.get("stats") or {}
    out["differences"] = (session.get("differences") or [])[:40]
    out["samples"] = (session.get("samples") or [])[:MAX_SAMPLES]
    out["excluded"] = (session.get("excluded") or [])[:40]
    out["books"] = (session.get("books") or [])[:20]
    return out


def list_sessions() -> dict[str, Any]:
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    rows = _session_snapshot()["rows"]
    return {"items": [dict(row) for row in rows[:50]], "total": len(rows)}


def delete_session(sid: str) -> dict[str, Any]:
    path = _path(sid)
    if not path.is_file():
        raise ValueError("模板学习会话不存在")
    path.unlink()
    return {"ok": True, "deleted": sid}


# ---------- learning ----------

def _chars(text: Any) -> int:
    return len(re.sub(r"\s+", "", str(text or "")))


def _sentence_end_re(target_lang: str = "zh-Hans") -> str:
    """Sentence terminator pattern for the target language (Contract v4 §4.4)."""
    try:
        pattern = str(languages.target_profile(target_lang or "zh-Hans")
                      .get("sentence_end_re") or "")
    except Exception:
        pattern = ""
    return pattern or r"[。！？；…]+"


def _sentences(text: Any, target_lang: str = "zh-Hans") -> int:
    raw = str(text or "").strip()
    if not raw:
        return 0
    pattern = _sentence_end_re(target_lang)
    count = len(re.findall(pattern, raw))
    if not re.search(pattern + r"\s*$", raw):
        count += 1
    return max(1, count)


def _sample_signals(samples: list[dict[str, Any]],
                    target_lang: str = "zh-Hans") -> dict[str, Any]:
    """Measurable stylometric signals used both by the prompt and the fallback.

    Contract v4 §4.4: punctuation probes cover both CJK and non-CJK targets, and
    ``latin_pairs`` is only meaningful when the target script is not Latin.
    """
    n = len(samples)
    if not n:
        return {}
    src_chars = sum(_chars(s.get("source")) for s in samples)
    tgt_chars = sum(_chars(s.get("target")) for s in samples)
    src_sent = sum(_sentences(s.get("source")) for s in samples)
    tgt_sent = sum(_sentences(s.get("target"), target_lang) for s in samples)
    target = "".join(str(s.get("target") or "") for s in samples)
    try:
        script_class = str(languages.target_profile(target_lang or "zh-Hans")
                           .get("script_class") or "")
    except Exception:
        script_class = ""
    count_latin = script_class != "latin"
    dash_pairs = sum(1 for s in samples
                     if re.search(r"—|——|--", str(s.get("target") or "")))
    paren_pairs = sum(1 for s in samples if re.search(r"[（(]", str(s.get("target") or "")))
    latin_pairs = (sum(1 for s in samples
                       if re.search(r"[A-Za-z]{2,}", str(s.get("target") or "")))
                   if count_latin else 0)
    quote_pairs = sum(1 for s in samples
                      if re.search(r"[“”「」『』\"']", str(s.get("target") or "")))
    def per100(ch: str) -> float:
        return round(target.count(ch) / max(1, tgt_chars) * 100, 2)
    return {
        "pairs": n,
        "source_chars": src_chars, "target_chars": tgt_chars,
        "length_ratio": round(tgt_chars / max(1, src_chars), 2),
        "source_sentences": src_sent, "target_sentences": tgt_sent,
        "sentence_ratio": round(tgt_sent / max(1, src_sent), 2),
        "avg_source_paragraph_chars": round(src_chars / n, 1),
        "avg_target_paragraph_chars": round(tgt_chars / n, 1),
        "avg_target_paragraph_sentences": round(tgt_sent / n, 1),
        "avg_target_sentence_chars": round(tgt_chars / max(1, tgt_sent), 1),
        "comma_per_100": round(per100("，") + per100(","), 2),
        "semicolon_per_100": round(per100("；") + per100("：") + per100(";") + per100(":"), 2),
        "dash_per_100": round(per100("—") + per100("--"), 2),
        "semicolon_pairs": sum(1 for s in samples
                               if re.search(r"[；：;:]", str(s.get("target") or ""))),
        "dash_pairs": dash_pairs, "paren_pairs": paren_pairs,
        "latin_pairs": latin_pairs, "quote_pairs": quote_pairs,
    }


def _signal_lines(signals: dict[str, Any]) -> list[str]:
    if not signals:
        return []
    n = signals["pairs"]
    return [
        f"样本数：{n} 组；原文平均每段 {signals['avg_source_paragraph_chars']} 字符，"
        f"译文平均每段 {signals['avg_target_paragraph_chars']} 字。",
        f"译文/原文字数比：{signals['length_ratio']}；句数比：{signals['sentence_ratio']}"
        f"（原 {signals['source_sentences']} 句 → 译 {signals['target_sentences']} 句）。",
        f"译文平均每段 {signals['avg_target_paragraph_sentences']} 句，"
        f"平均句长 {signals['avg_target_sentence_chars']} 字。",
        f"每百字标点：逗号 {signals['comma_per_100']}、分号/冒号 {signals['semicolon_per_100']}、"
        f"破折号 {signals['dash_per_100']}；含分号/冒号 {signals['semicolon_pairs']}/{n} 组、"
        f"破折号 {signals['dash_pairs']}/{n} 组、括号 {signals['paren_pairs']}/{n} 组。",
        f"含拉丁原词 {signals['latin_pairs']}/{n} 组；含中文引号 {signals['quote_pairs']}/{n} 组。",
    ]


def _local_profile(samples: list[dict[str, Any]],
                   pairs_total: int, differences: list[dict[str, Any]]) -> dict[str, Any]:
    """Concrete offline profile based on measurable pair statistics."""
    if not samples:
        return {"method": [], "avoid": [], "signals": {}}
    sig = _sample_signals(samples)
    n = sig["pairs"]
    method = [
        f"【断句】{n} 组样本中，译文平均每段 {sig['avg_target_paragraph_chars']} 字、"
        f"{sig['avg_target_paragraph_sentences']} 句，平均句长 {sig['avg_target_sentence_chars']} 字；"
        f"译文/原文句数比 {sig['sentence_ratio']}。长句优先在分号、转折和并列处拆开。",
        f"【句长】译文每段约为原文长度的 {sig['length_ratio']} 倍；"
        f"单句明显超过 {max(1, round(sig['avg_target_sentence_chars'] * 1.35))} 字时，"
        "检查是否应拆成两句，避免逐词硬译。",
        f"【标点】每百字约逗号 {sig['comma_per_100']} 个、分号/冒号 {sig['semicolon_per_100']} 个、"
        f"破折号 {sig['dash_per_100']} 个；{sig['paren_pairs']}/{n} 组使用括号，"
        f"{sig['dash_pairs']}/{n} 组使用破折号。",
        f"【专名与括注】{sig['latin_pairs']}/{n} 组译文保留拉丁原词，"
        f"{sig['paren_pairs']}/{n} 组使用括号括注；专名首次出现时优先沿用这一密度，"
        "不额外堆叠原文。",
        f"【版本差异】本次检测到 {len(differences)} 处删改／增补／长度异常，"
        "这些位置不计入译法，也不因中译本缺失而补写原文。",
    ]
    return {"method": method, "signals": sig,
            "avoid": [
                f"不把原文长句逐词照搬；译文平均句长为 {sig['avg_target_sentence_chars']} 字，"
                "明显超长时按语义拆句。",
                "不把版本差异当成译法；删节处不补译，增补处不当作原文。",
            ]}


def _sanitize_profile(payload: Any, samples: list[dict[str, Any]]) -> dict[str, Any]:
    data = payload if isinstance(payload, dict) else {}
    body = "".join(s.get("target", "") for s in samples)

    def clean(items: Any, cap: int) -> list[str]:
        out: list[str] = []
        for raw in items if isinstance(items, list) else []:
            text = re.sub(r"\s+", " ", str(raw)).strip()[:METHOD_CHARS]
            if not text or text in out:
                continue
            core = re.sub(r"[，。；：、（）()\s]", "", text)
            if len(core) >= 12 and core in re.sub(r"[，。；：、（）()\s]", "", body):
                continue
            out.append(text)
            if len(out) >= cap:
                break
        return out

    terms: list[dict[str, str]] = []
    seen: set[str] = set()
    for row in data.get("terms") if isinstance(data.get("terms"), list) else []:
        if not isinstance(row, dict):
            continue
        source = str(row.get("source", "")).strip()
        target = str(row.get("target", "")).strip()
        key = source.lower()
        if not source or not target or key in seen:
            continue
        hits = sum(1 for s in samples
                   if source.lower() in s["source"].lower() and target in s["target"])
        if hits < 1:
            continue
        seen.add(key)
        terms.append({"source": source[:120], "target": target[:120]})
        if len(terms) >= 20:
            break
    return {"method": clean(data.get("method"), MAX_METHOD),
            "avoid": clean(data.get("avoid"), 4), "terms": terms}


def _pair_terms(pairs: list[dict[str, Any]], source_lang: str = "en",
                target_lang: str = "zh-Hans") -> list[dict[str, str]]:
    """Conservative common terms from aligned pairs when the model gives none.

    Only terms already in the core bilingual list are proposed, and each must
    occur in the source and the corresponding Chinese rendering of at least
    one (for tiny samples) or two retained pairs. This avoids inventing terms
    while still giving every learned template a useful starter glossary.
    """
    if not pairs:
        return []
    try:
        builtin = core_terms.terms_for_pair(source_lang or "en", target_lang or "zh-Hans")
    except Exception:
        builtin = {}
    if not builtin:
        return []

    need = 1 if len(pairs) <= 4 else 2
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for source, target in builtin.items():
        key = str(source).strip().lower()
        if not key or key in seen:
            continue
        hits = 0
        for pair in pairs:
            src = str(pair.get("source") or "").lower()
            dst = str(pair.get("target") or "")
            if key in src and target in dst:
                hits += 1
                if hits >= need:
                    break
        if hits >= need:
            seen.add(key)
            out.append({"source": str(source)[:120], "target": str(target)[:120],
                        "forbidden": []})
        if len(out) >= 40:
            break
    return out


def _learn_prompt(samples: list[dict[str, Any]],
                  differences: list[dict[str, Any]], local_context: str = "") -> str:
    signals = _sample_signals(samples)
    lines = ["【程序统计信号（方法条目必须引用这些数字或由此得出的范围）】"]
    lines += _signal_lines(signals)
    lines.append("")
    lines.append("【版本差异统计（这些差异不得当作译法）】")
    if differences:
        for diff in differences[:8]:
            target = ("原版有、中译本没有" if diff.get("kind") == "source_only"
                      else "中译本多出" if diff.get("kind") == "target_only"
                      else "长度差异异常")
            lines.append(f"- {target}：{diff.get('count', 1)} 段。原文摘录："
                         f"{(diff.get('excerpt') or '')[:90]}")
    else:
        lines.append("- 未检测到明显版本差异。")
    if local_context:
        lines.append("")
        lines.append(local_context)
    lines.append("")
    lines.append("【成对样本（同一段原文 → 该中译本的译法）】")
    for i, sample in enumerate(samples, 1):
        ref = str(sample.get("local_ref") or i)
        lines.append(f"<PAIR {ref}>")
        lines.append("原文：" + str(sample.get("source", ""))[:420])
        lines.append("参考译文：" + str(sample.get("target", ""))[:420])
        lines.append(f"</PAIR {ref}>")
    return "\n".join(lines)


def _learn_once(samples: list[dict[str, Any]], differences: list[dict[str, Any]],
                adapter: Any = None, local_context: str = "") -> dict[str, Any]:
    """One model call (or local fallback) over a bounded sample set."""
    local = _local_profile(samples, len(samples), differences)
    signals = _sample_signals(samples)
    if adapter is None or not samples:
        local["signals"] = signals
        return {"profile": local, "learned_by": "local"}
    cache_key = model_cache.key({
        "version": "pair-style-v4",
        "model": str(getattr(adapter, "name", "") or ""),
        "samples": [(x.get("unit_id"), x.get("source"), x.get("target"),
                     x.get("confidence")) for x in samples],
        "differences": [(x.get("kind"), x.get("count")) for x in differences[:40]],
        "local_context": local_context,
    })
    cached = model_cache.get(cache_key)
    if cached and cached.get("profile"):
        prof = dict(cached["profile"])
        prof["signals"] = signals
        return {"profile": prof, "learned_by": "model-cache"}
    try:
        result = adapter.complete(PAIR_STYLE_SYSTEM,
                                  _learn_prompt(samples, differences, local_context),
                                  "pair_style")
        usage.record(int(getattr(result, "tokens_in", 0) or 0),
                     int(getattr(result, "tokens_out", 0) or 0),
                     model=str(getattr(result, "model", "") or getattr(adapter, "model", "")),
                     purpose="template")
        parsed = _sanitize_profile(result.payload, samples)
        parsed["signals"] = signals
        if parsed["method"]:
            if differences:
                parsed["method"] = (parsed["method"][:MAX_METHOD - 1]
                                    + [f"版本差异：检测到 {len(differences)} 处删改／增补，"
                                       "不作为译法参考。"])
            # Keep measurable signals even when the model's prose is too generic.
            concrete = [str(x).strip() for x in local.get("method", [])[:3] if str(x).strip()]
            merged: list[str] = []
            for line in concrete + parsed["method"]:
                if line and line not in merged:
                    merged.append(line)
            parsed["method"] = merged[:MAX_METHOD]
            model_cache.put(cache_key, {"profile": parsed})
            return {"profile": parsed, "learned_by": "model"}
    except Exception:
        pass
    local["signals"] = signals
    return {"profile": local, "learned_by": "local"}


def _normalize_level(level: str) -> str:
    key = str(level or "standard").strip().lower()
    return key if key in LEARNING_LEVELS else "standard"


def _reference_template_context(template_id: str) -> str:
    """A human-chosen existing template, used as a comparison point while learning."""
    tid = str(template_id or "").strip()
    if not tid:
        return ""
    try:
        tpl = templates.effective(tid)
    except Exception:
        tpl = None
    if not tpl:
        return ""
    fields = tpl.get("fields") or {}
    labels = {
        "style": "文风", "syntax_mode": "句法", "rhetoric": "修辞",
        "custom_instructions": "固定要求", "recall_sensitivity": "回译灵敏度",
        "annotation_per_paragraph": "段末括注", "annotate_person_names": "人名括注",
    }
    lines = [f"【参考模板：{tpl.get('name') or tid}】",
             "这是一个已有模板，只作为对照，不是要照抄。请比较它关注了哪些翻译维度、"
             "哪些要求具有跨文本的普遍性，再结合本次样本提炼可复用的方法；"
             "不要把它特有的措辞、个别术语或单本书的结论当作普遍规律。"]
    for key, label in labels.items():
        value = fields.get(key)
        if value is None or value == "":
            continue
        if isinstance(value, bool):
            value = "是" if value else "否"
        text = str(value).strip()
        if text:
            lines.append(f"- {label}：{text[:1200]}")
    learned = fields.get("learned_profile") or {}
    rules = [str(x.get("instruction") or "").strip()
             for x in (learned.get("rules") or []) if isinstance(x, dict)]
    avoid = [str(x).strip() for x in (learned.get("avoid") or []) if str(x).strip()]
    if rules:
        lines.append("- 参考模板已总结的规则：" + "；".join(x for x in rules[:12] if x))
    if avoid:
        lines.append("- 参考模板明确避免：" + "；".join(avoid[:8]))
    glossary = [f"{x.get('source')}→{x.get('target')}"
                for x in (fields.get("glossary") or []) if isinstance(x, dict)
                and x.get("source") and x.get("target")]
    if glossary:
        lines.append("- 参考术语（仅作对照）：" + "；".join(glossary[:20]))
    return "\n".join(lines)[:6000]


def _craft_method_lines(profile: dict[str, Any]) -> list[str]:
    """Readable one-line summaries derived from v3 craft rules (display only)."""
    lines: list[str] = []
    for row in (profile.get("genre_craft") or [])[:8]:
        if not isinstance(row, dict):
            continue
        text = (f"【{str(row.get('dimension') or '体裁技法')[:12]}】"
                f"{str(row.get('trigger') or '')[:60]} → {str(row.get('operation') or '')[:120]}")
        pitfall = str(row.get("literal_pitfall") or "").strip()
        if pitfall:
            text += f"；避开直译：{pitfall[:60]}"
        text = re.sub(r"\s+", " ", text).strip()[:METHOD_CHARS]
        if text and text not in lines:
            lines.append(text)
    for row in (profile.get("universal_craft") or [])[:4]:
        if not isinstance(row, dict):
            continue
        text = (f"【通用·{str(row.get('dimension') or '技法')[:12]}】"
                f"{str(row.get('trigger') or '')[:60]} → {str(row.get('operation') or '')[:120]}")
        text = re.sub(r"\s+", " ", text).strip()[:METHOD_CHARS]
        if text and text not in lines:
            lines.append(text)
    return lines[:MAX_METHOD]


def _pair_languages(samples: list[dict[str, Any]], source_lang: str = "",
                    target_lang: str = "") -> tuple[str, str]:
    """Resolve the (source, target) pair, auto-detecting empty sides."""
    src = str(source_lang or "").strip()
    tgt = str(target_lang or "").strip()
    if not src:
        probe = "\n".join(str(s.get("source") or "") for s in samples or [])[:20000]
        try:
            src = str(languages.detect(probe).get("suggested") or "") if probe.strip() else ""
        except Exception:
            src = ""
        src = src or "en"
    if not tgt:
        probe = "\n".join(str(s.get("target") or "") for s in samples or [])[:20000]
        try:
            tgt = str(languages.detect(probe).get("suggested") or "") if probe.strip() else ""
        except Exception:
            tgt = ""
        tgt = tgt or "zh-Hans"
    try:
        src = languages.normalize_code(src)
    except Exception:
        pass
    try:
        tgt = languages.normalize_code(tgt)
    except Exception:
        pass
    return src, tgt


def learn(samples: list[dict[str, Any]], differences: list[dict[str, Any]],
          adapter: Any = None, level: str = "standard",
          local_context: Any = "", instruction: str = "",
          reference_template_id: str = "",
          source_lang: str = "", target_lang: str = "") -> dict[str, Any]:
    """Learn a ``learned-template/v3`` profile at quick / standard / deep depth.

    All extraction, chunking, cross-chunk synthesis, evidence grounding and
    platitude pruning live in :mod:`app.template_learner`; this wrapper only
    adapts studio's inputs (focus instruction, reference template, local review
    context) and derives readable ``method`` lines for the legacy UI list.
    """
    level = _normalize_level(level)
    source_lang, target_lang = _pair_languages(samples, source_lang, target_lang)
    base_context = (local_review.context(local_context)
                    if isinstance(local_context, dict)
                    else str(local_context or ""))
    focus = str(instruction or "").strip()[:1600]
    reference = _reference_template_context(reference_template_id)
    signals = _sample_signals(samples, target_lang)
    got = template_learner.learn_v3(
        samples, differences, adapter, level=level, signals=signals,
        focus=focus, reference=reference, local_context=base_context,
        cancel_probe=cancel_requested, cache_mod=model_cache,
        source_lang=source_lang, target_lang=target_lang)
    profile = got.get("profile") if isinstance(got.get("profile"), dict) else {}
    profile = template_learner.clean_v3_profile(profile) or {
        "schema": "learned-template/v3", "genre": "", "scope": focus[:200],
        "signals": signals, "genre_craft": [], "universal_craft": [],
        "exemplars": [], "avoid": [], "terms": [],
        "quality_warning": "未能提炼出可用的体裁技法；请补充更多双语对照样本。",
        "provenance": {"level": level, "samples": len(samples)},
    }
    profile["signals"] = signals
    profile["source_lang"] = source_lang
    profile["target_lang"] = target_lang
    profile["scope"] = profile.get("scope") or focus[:200]
    profile["method"] = _craft_method_lines(profile)
    return {"profile": profile,
            "learned_by": str(got.get("learned_by") or "template_learner.learn_v3")}


# ---------- analysis ----------

def _pick_samples(pairs: list[dict[str, Any]],
                  level: str = "standard") -> list[dict[str, Any]]:
    """Craft-stratified sample pick; the depth controls the sample cap."""
    cap = LEARNING_LEVELS[_normalize_level(level)]["samples"] or MAX_DEEP_SAMPLES
    picked = template_learner.pick_craft_samples(list(pairs or []), cap)
    out: list[dict[str, Any]] = []
    for row in picked:
        out.append({"unit_id": row.get("unit_id", ""),
                    "source": row.get("source") or row.get("src") or "",
                    "target": row.get("target") or row.get("tgt") or "",
                    "confidence": row.get("confidence", ""),
                    "craft_tags": list(row.get("craft_tags") or []),
                    "local_ref": row.get("local_ref", "")})
    return out


def _glossary_from_pairs(pairs: list[dict[str, Any]],
                         proposed: list[dict[str, str]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    need = 1 if len(pairs) <= 4 else 2
    for row in proposed:
        source = str(row.get("source", "")).strip()
        target = str(row.get("target", "")).strip()
        key = source.lower()
        if not source or not target or key in seen:
            continue
        hits = sum(1 for p in pairs
                   if source.lower() in str(p.get("source", "")).lower()
                   and target in str(p.get("target", "")))
        if hits >= need:
            seen.add(key)
            out.append({"source": source[:120], "target": target[:120],
                        "forbidden": []})
        if len(out) >= 40:
            break
    return out


def _run_one(reference_path: Path, original_path: Path | None = None,
             book_id: str = "", adapter: Any = None, name: str = "",
             reference_id: str = "", level: str = "standard",
             instruction: str = "", reference_template_id: str = "",
             source_lang: str = "", target_lang: str = "") -> dict[str, Any]:
    """One Chinese edition + one original -> a session-shaped result."""
    if cancel_requested():
        raise parallel.CancelledError("用户取消了学习")
    level = _normalize_level(level)
    all_paras = parallel.extract_paragraphs(reference_path)
    if not all_paras:
        raise ValueError("没有从这份中译本里提取到中文正文段落")
    sample = sampling.select_paragraphs(all_paras, max_count=MAX_LEARNING_SAMPLES)
    paras = all_paras if level == "deep" else sample["paragraphs"]
    title = ""
    terms: dict[str, str] = {}
    if original_path is not None:
        ms, _report = formats.parse(original_path)
        title = getattr(ms, "title", "") or original_path.stem
    elif book_id:
        ms = store.load_manuscript(book_id)
        title = getattr(ms, "title", "") or book_id
    else:
        raise ValueError("请同时上传原版书，或选择一个已导入的项目作为对照")
    if book_id:
        terms = parallel.term_dictionary(book_id, ms)
    source_text = "\n".join(u.source_plain() for u in ms.all_units())
    source_lang = str(source_lang or getattr(ms, "source_language", "") or "").strip()
    target_lang = str(target_lang or "").strip()
    if not source_lang or not target_lang:
        detected_src, detected_tgt = _pair_languages(
            [{"source": source_text[:20000], "target": "\n".join(paras)[:20000]}],
            source_lang, target_lang)
        source_lang = source_lang or detected_src
        target_lang = target_lang or detected_tgt
    pair_limit = MAX_DEEP_PAIRS if level == "deep" else MAX_PAIRS
    cache_key = alignment_cache.key("\n".join(paras), source_text, terms, pair_limit,
                                    source_lang, target_lang)
    cached = alignment_cache.get(cache_key)
    if cached is not None:
        result = cached
        cache_state = "hit"
    else:
        result = parallel.align(ms, paras, scope="all", terms=terms,
                                limit=pair_limit, cancel=cancel_requested)
        alignment_cache.put(cache_key, result)
        cache_state = "miss"

    # Whose voice is each side? Translator prefaces and publisher matter must
    # never teach the author's style.
    unit_voice = voice.classify_units(ms.all_units(), source_lang or "en")
    voice.refine(adapter, list(unit_voice.values()), source_lang or "en")
    voice_lang = ("zh" if languages.is_chinese_variant(target_lang)
                  else languages.normalize_code(target_lang))
    para_voice = voice.classify_paragraphs(paras, voice_lang)
    voice.refine(adapter, para_voice, voice_lang)
    kept: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    for pair in result["pairs"]:
        sv = unit_voice.get(pair["unit_id"], {"voice": voice.UNKNOWN, "reason": ""})
        index = int(pair.get("paragraph_index", -1))
        pv = para_voice[index] if 0 <= index < len(para_voice) else {"voice": voice.UNKNOWN, "reason": ""}
        if voice.allowed(sv["voice"]) and voice.allowed(pv["voice"]) and not pair.get("note"):
            pair["source_voice"] = sv["voice"]
            pair["reference_voice"] = pv["voice"]
            kept.append(pair)
        elif len(excluded) < 40:
            source_bad = not voice.allowed(sv["voice"])
            excluded.append({
                "side": "source" if source_bad else "reference",
                "voice": sv["voice"] if source_bad else pv["voice"],
                "reason": (sv.get("reason") if source_bad else pv.get("reason")) or "",
                "unit_id": pair["unit_id"],
                "excerpt": (pair["source"] if source_bad else pair["target"])[:160],
            })
    # Non-author blocks that were never paired (a translator's preface usually
    # has no source counterpart) still belong in the exclusion report.
    seen = {(x["side"], str(x.get("excerpt", ""))[:60]) for x in excluded}
    for row in para_voice:
        if voice.allowed(row["voice"]) or len(excluded) >= 40:
            continue
        key = ("reference", str(row["excerpt"])[:60])
        if key in seen:
            continue
        seen.add(key)
        excluded.append({"side": "reference", "voice": row["voice"],
                         "reason": row.get("reason", ""),
                         "unit_id": f"paragraph-{row.get('index', 0)}",
                         "excerpt": row["excerpt"][:160]})
    for unit_id, row in unit_voice.items():
        if voice.allowed(row["voice"]) or len(excluded) >= 40:
            continue
        key = ("source", str(row["excerpt"])[:60])
        if key in seen:
            continue
        seen.add(key)
        excluded.append({"side": "source", "voice": row["voice"],
                         "reason": row.get("reason", ""),
                         "unit_id": unit_id,
                         "excerpt": row["excerpt"][:160]})

    samples = [dict(row) for row in _pick_samples(kept, level=level)]
    for i, row in enumerate(samples, 1):
        row["local_ref"] = str(row.get("local_ref") or f"L{i}")
    if cancel_requested():
        raise parallel.CancelledError("用户取消了学习")
    if local_review.auto_enabled():
        try:
            local_report = local_review.audit(samples)
        except Exception as exc:
            local_report = {"enabled": False, "pairs": 0, "flags": [], "terms": [],
                            "names": [], "dimensions": {}, "errors": [str(exc)[:180]],
                            "elapsed": 0.0}
    else:
        local_report = {"enabled": False, "pairs": 0, "flags": [], "terms": [],
                        "names": [], "dimensions": {}, "errors": [], "elapsed": 0.0,
                        "skipped": "未开启自动本地预检；可手动点「本地复核」。"}
    learned = learn(samples, result["differences"], adapter, level=level,
                    local_context=local_report, instruction=instruction,
                    reference_template_id=reference_template_id,
                    source_lang=source_lang, target_lang=target_lang)
    profile = learned["profile"]
    if local_report.get("enabled"):
        if float(local_report.get("elapsed") or 0) > 25:
            local_report["postcheck"] = {
                "enabled": False, "issues": [], "errors": [],
                "skipped": "本地预检耗时较长，跳过本地复核，避免拖慢总时间。",
            }
        else:
            local_report["postcheck"] = local_review.postcheck(
                profile, samples,
                profile.get("signals") or _sample_signals(samples, target_lang))
    proposed_terms = list(profile.get("terms") or [])
    seen_local_terms = {str(x.get("source", "")).strip().lower() for x in proposed_terms
                        if isinstance(x, dict)}
    for row in local_report.get("terms") or []:
        key = str(row.get("source", "")).strip().lower()
        if key and key not in seen_local_terms:
            proposed_terms.append(row)
            seen_local_terms.add(key)
    if not proposed_terms:
        proposed_terms = [
            {"source": source, "target": target} for source, target in terms.items()]
    glossary = _glossary_from_pairs(
        kept, proposed_terms or _pair_terms(kept, source_lang, target_lang))
    counts: dict[str, int] = {}
    for row in list(unit_voice.values()) + para_voice:
        counts[row["voice"]] = counts.get(row["voice"], 0) + 1
    stats = {**result["stats"], "kept_pairs": len(kept),
             "excluded_pairs": len(excluded),
             "source_paragraphs": len(all_paras),
             "sampled_paragraphs": len(paras),
             "sampling": ({"all_paragraphs": len(paras)} if level == "deep"
                          else sample["reasons"]),
             "alignment_cache": cache_state,
             "learning_level": level,
             "author_pairs": sum(1 for p in kept if p.get("source_voice") == voice.AUTHOR)}
    if cancel_requested():
        raise parallel.CancelledError("用户取消了学习")
    return {
        **_blank(),
        "id": _new_id(),
        "name": (name or "").strip()[:60] or (title[:50] + "·参考译本模板"),
        "created_at": _now(), "updated_at": _now(),
        "origin": {"reference_name": reference_path.name,
                   "reference_id": reference_id,
                   "original_title": title,
                   "book_id": book_id,
                   "units": result["stats"].get("units", 0),
                   "paragraphs": len(all_paras),
                   "sampled_paragraphs": len(paras)},
        "stats": stats,
        "signals": profile.get("signals") or _sample_signals(samples, target_lang),
        "source_lang": source_lang,
        "target_lang": target_lang,
        "differences": result["differences"],
        "samples": samples,
        "pairs_total": int(result.get("total_pairs", len(kept))),
        "method": profile.get("method") or [],
        "avoid": profile.get("avoid") or [],
        "glossary": glossary,
        "genre": str(profile.get("genre") or "")[:40],
        "genre_craft": list(profile.get("genre_craft") or []),
        "universal_craft": list(profile.get("universal_craft") or []),
        "exemplars": list(profile.get("exemplars") or []),
        "quality_warning": str(profile.get("quality_warning") or "")[:240],
        "notes": "",
        "learned_by": learned["learned_by"],
        "voice_stats": counts,
        "excluded": excluded,
        "local_review": local_report,
    }


def analyze(reference_path: Path, original_path: Path | None = None,
            book_id: str = "", adapter: Any = None, name: str = "",
            reference_id: str = "", level: str = "standard") -> dict[str, Any]:
    """Pair a Chinese edition with the original and learn an editable template."""
    session = _run_one(reference_path, original_path, book_id=book_id,
                       adapter=adapter, name=name, reference_id=reference_id,
                       level=level)
    save(session)
    return public(session)


def _merge_avoid(books: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for book in books:
        for line in book.get("avoid") or []:
            text = str(line).strip()
            if text and text not in out:
                out.append(text)
            if len(out) >= 4:
                return out
    return out


def _merge_methods(books: list[dict[str, Any]], adapter: Any = None) -> list[str]:
    usable = [b for b in books if b.get("method")]
    if not usable:
        return []
    if adapter is not None:
        lines = ["【各书归纳出的方法要点】"]
        for book in usable:
            lines.append(f"《{book.get('name', '')}》：")
            lines += ["- " + str(x) for x in (book.get("method") or [])[:8]]
        system = (
            "你要为一类书籍建立通用翻译模板。输入是多本书各自的翻译方法要点，"
            "请合并去重，输出最多 10 条适用于这一类书的可执行要求。只输出严格 JSON。\n"
            "规则：保留各书要点中具体的句长、断句、标点、括注比例和操作；"
            "不得把内容改写成“忠实原文、语言流畅、注意术语”这类空话。"
            "同类规则合并时保留最有信息量的数字或范围；不得臆造输入中没有的做法；"
            "每条不超过 160 字。\n"
            '输出：{"method": ["……"], "avoid": ["……"]}'
        )
        try:
            result = adapter.complete(system, "\n".join(lines), "category_style")
            payload = result.payload if isinstance(result.payload, dict) else {}
            cleaned: list[str] = []
            for raw in payload.get("method") or []:
                text = re.sub(r"\s+", " ", str(raw)).strip()[:METHOD_CHARS]
                if text and text not in cleaned:
                    cleaned.append(text)
            if cleaned and any(re.search(r"\d|【", x) for x in cleaned):
                return cleaned[:MAX_METHOD]
        except Exception:
            pass
    counter: dict[str, tuple[int, str]] = {}
    for book in usable:
        for line in book.get("method") or []:
            key = re.sub(r"[\s，。；：、（）()]", "", str(line))
            if not key:
                continue
            count, example = counter.get(key, (0, str(line)))
            counter[key] = (count + 1, example)
    ordered = [example for _count, example in
               sorted(counter.values(), key=lambda x: x[0], reverse=True)]
    return ordered[:MAX_METHOD]


def _merge_glossary(books: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    targets: dict[str, dict[str, set[str]]] = {}
    for book in books:
        for row in book.get("glossary") or []:
            source = str(row.get("source", "")).strip()
            target = str(row.get("target", "")).strip()
            if source and target:
                targets.setdefault(source.lower(), {}).setdefault(target, set()).add(
                    str(book.get("name", "")))
    need = 1 if len([b for b in books if not b.get("error")]) <= 1 else 2
    rows: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    for source, mapping in targets.items():
        for target, names in mapping.items():
            if len(names) >= need:
                rows.append({"source": source, "target": target,
                             "forbidden": [], "books": len(names)})
        if len(mapping) > 1:
            conflicts.append({"source": source,
                              "targets": sorted(mapping.keys())[:6]})
    rows.sort(key=lambda r: r.get("books", 0), reverse=True)
    return rows[:40], conflicts[:20]


def _merge_genre(books: list[dict[str, Any]]) -> str:
    """Most frequent non-empty genre across the merged books."""
    counts: dict[str, int] = {}
    for book in books:
        genre = str(book.get("genre") or "").strip()[:40]
        if genre:
            counts[genre] = counts.get(genre, 0) + 1
    if not counts:
        return ""
    return sorted(counts.items(), key=lambda x: x[1], reverse=True)[0][0]


def _merge_craft(books: list[dict[str, Any]], key: str, cap: int) -> list[dict[str, Any]]:
    """Dedupe craft rules by (dimension, trigger), summing support_count."""
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for book in books:
        for row in book.get(key) or []:
            if not isinstance(row, dict):
                continue
            trigger = str(row.get("trigger") or "")
            if not trigger:
                continue
            k = (str(row.get("dimension") or ""), trigger)
            if k in merged:
                merged[k]["support_count"] = int(merged[k].get("support_count", 1) or 1) + 1
            else:
                merged[k] = dict(row)
    rows = sorted(merged.values(),
                  key=lambda r: int(r.get("support_count", 1) or 1), reverse=True)
    return rows[:cap]


def _merge_exemplars(books: list[dict[str, Any]], cap: int) -> list[dict[str, Any]]:
    """Keep the first distinct exemplars (by source text) across books."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for book in books:
        for row in book.get("exemplars") or []:
            if not isinstance(row, dict):
                continue
            key = str(row.get("source") or "").strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            out.append(dict(row))
            if len(out) >= cap:
                return out
    return out


def _merge_quality_warning(books: list[dict[str, Any]]) -> str:
    """Surface the first real warning; never invent one."""
    for book in books:
        text = str(book.get("quality_warning") or "").strip()
        if text:
            return text[:240]
    return ""


def analyze_many(items: list[dict[str, Any]], adapter: Any = None,
                 name: str = "", level: str = "standard",
                 instruction: str = "",
                 reference_template_id: str = "",
                 source_lang: str = "", target_lang: str = "") -> dict[str, Any]:
    """Batch: several (original, Chinese edition) pairs -> one category template."""
    books: list[dict[str, Any]] = []
    voice_totals: dict[str, int] = {}
    excluded_all: list[dict[str, Any]] = []
    for item in items:
        if cancel_requested():
            raise parallel.CancelledError("用户取消了学习")
        try:
            one = _run_one(item["reference_path"], item.get("original_path"),
                           book_id=item.get("book_id", ""),
                           adapter=adapter, name=item.get("name", ""),
                           level=level, instruction=instruction,
                           reference_template_id=reference_template_id,
                           source_lang=source_lang, target_lang=target_lang)
        except (ValueError, OSError) as exc:
            books.append({"name": item.get("name", ""), "error": str(exc)[:200]})
            continue
        books.append({
            "name": one.get("name", "") or item.get("name", ""),
            "original_title": (one.get("origin") or {}).get("original_title", ""),
            "stats": one.get("stats") or {},
            "method": one.get("method") or [],
            "avoid": one.get("avoid") or [],
            "glossary": one.get("glossary") or [],
            "genre": one.get("genre") or "",
            "genre_craft": one.get("genre_craft") or [],
            "universal_craft": one.get("universal_craft") or [],
            "exemplars": one.get("exemplars") or [],
            "quality_warning": one.get("quality_warning") or "",
            "voice_stats": one.get("voice_stats") or {},
            "excluded_count": len(one.get("excluded") or []),
            "differences": one.get("differences") or [],
            "samples": (one.get("samples") or [])[:4],
            "reference_id": (one.get("origin") or {}).get("reference_id", ""),
            "source_books": item.get("source_books") or [],
            "learned_by": one.get("learned_by", ""),
            "source_lang": one.get("source_lang", ""),
            "target_lang": one.get("target_lang", ""),
        })
        for key, value in (one.get("voice_stats") or {}).items():
            voice_totals[key] = voice_totals.get(key, 0) + int(value)
        for row in (one.get("excluded") or [])[:20]:
            if len(excluded_all) < 40:
                excluded_all.append({**row, "book": one.get("name", "")})
    if cancel_requested():
        raise parallel.CancelledError("用户取消了学习")
    ok = [b for b in books if not b.get("error")]
    if not ok:
        raise ValueError("这批文件都没有成功配对：" +
                         "；".join(f"{b['name']}: {b['error']}" for b in books[:3]))
    method = _merge_methods(ok, adapter)
    glossary, conflicts = _merge_glossary(ok)

    diff_counter: dict[str, int] = {}
    for book in ok:
        for diff in book.get("differences") or []:
            diff_counter[diff.get("kind", "")] = diff_counter.get(diff.get("kind", ""), 0) + int(diff.get("count", 1))
    differences = []
    if diff_counter:
        labels = {"source_only": "原版有、中译本没有", "target_only": "中译本多出",
                  "length_outlier": "长度差异异常"}
        for kind, count in diff_counter.items():
            differences.append({"kind": kind, "count": count,
                                "excerpt": f"整批共 {count} 段（{labels.get(kind, kind)}），不计入译法"})
    total_pairs = sum(int((b.get("stats") or {}).get("pairs", 0)) for b in ok)
    source_paragraphs = sum(int((b.get("stats") or {}).get("source_paragraphs", 0)) for b in ok)
    sampled_paragraphs = sum(int((b.get("stats") or {}).get("sampled_paragraphs", 0)) for b in ok)
    sampling_counts: dict[str, int] = {}
    for b in ok:
        for key, value in ((b.get("stats") or {}).get("sampling") or {}).items():
            sampling_counts[key] = sampling_counts.get(key, 0) + int(value)
    session = {
        **_blank(),
        "id": _new_id(), "kind": "category",
        "name": (name or "").strip()[:60] or f"{len(ok)} 本书的通用模板",
        "created_at": _now(), "updated_at": _now(),
        "origin": {"reference_name": f"{len(ok)} 本中译本",
                   "original_title": f"{len(ok)} 本原版书",
                   "book_id": "", "units": sum(int((b.get("stats") or {}).get("units", 0)) for b in ok),
                   "paragraphs": sum(int((b.get("stats") or {}).get("paragraphs", 0)) for b in ok)},
        "stats": {"books": len(ok), "failed": len(books) - len(ok),
                  "learning_level": _normalize_level(level),
                  "pairs": total_pairs, "high": sum(int((b.get("stats") or {}).get("high", 0)) for b in ok),
                  "medium": sum(int((b.get("stats") or {}).get("medium", 0)) for b in ok),
                  "low": sum(int((b.get("stats") or {}).get("low", 0)) for b in ok),
                  "source_paragraphs": source_paragraphs,
                  "sampled_paragraphs": sampled_paragraphs,
                  "sampling": sampling_counts,
                  "differences": sum(int(d.get("count", 0)) for d in differences)},
        "differences": differences,
        "books": books,
        "method": method,
        "avoid": _merge_avoid(ok),
        "glossary": glossary,
        "genre": _merge_genre(ok),
        "genre_craft": _merge_craft(ok, "genre_craft", 8),
        "universal_craft": _merge_craft(ok, "universal_craft", 4),
        "exemplars": _merge_exemplars(ok, 6),
        "quality_warning": _merge_quality_warning(ok),
        "conflicts": conflicts,
        "samples": [],
        "pairs_total": total_pairs,
        "notes": "",
        "learned_by": ("model" if adapter is not None else "local") + "·batch",
        "voice_stats": voice_totals,
        "excluded": excluded_all,
        "source_lang": next((b.get("source_lang") for b in ok if b.get("source_lang")), ""),
        "target_lang": next((b.get("target_lang") for b in ok if b.get("target_lang")), ""),
    }
    save(session)
    return public(session)


def _first_ordinal(text: str) -> int | None:
    """Volume/part/chapter number from a heading, Chinese or Latin."""
    cn = {"零": 0, "〇": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
          "六": 6, "七": 7, "八": 8, "九": 9}
    def cn_num(raw: str) -> int | None:
        if raw.isdigit():
            return int(raw)
        total = 0
        current = 0
        for ch in raw:
            if ch in cn:
                current = cn[ch]
            elif ch == "十":
                total += (current or 1) * 10
                current = 0
            elif ch == "百":
                total += (current or 1) * 100
                current = 0
        return total + current if (total or current) else None

    def roman(raw: str) -> int | None:
        vals = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}
        total = 0
        prev = 0
        for ch in reversed(raw.upper()):
            value = vals.get(ch)
            if value is None:
                return None
            total += -value if value < prev else value
            prev = max(prev, value)
        return total or None

    m = re.search(r"第\s*([一二三四五六七八九十百零〇0-9]+)\s*[部篇卷章册集]", text or "")
    if m:
        return cn_num(m.group(1))
    m = re.search(r"\b(?:volume|book|part|chapter)\s+([ivxlcdm]+|\d+)\b",
                  text or "", re.I)
    if m:
        raw = m.group(1)
        return int(raw) if raw.isdigit() else roman(raw)
    m = re.search(r"\b(?:vol|v)\.?\s*([ivxlcdm]+|\d+)\b", text or "", re.I)
    if m:
        raw = m.group(1)
        return int(raw) if raw.isdigit() else roman(raw)
    return None


def _reference_headings(path: Path) -> list[int]:
    try:
        paras = parallel.extract_paragraphs(path)
    except Exception:
        paras = []
    out: list[int] = []
    for para in paras[:80]:
        if len(para) <= 80:
            value = _first_ordinal(para)
            if value is not None:
                out.append(value)
        if len(out) >= 8:
            break
    return out


def _original_headings(path: Path) -> list[int]:
    out: list[int] = []
    try:
        ms, _report = formats.parse(path)
    except Exception:
        ms = None
    if ms is not None:
        for doc in getattr(ms, "documents", []) or []:
            title = getattr(doc, "title", "") or ""
            value = _first_ordinal(title)
            if value is not None:
                out.append(value)
        for unit in list(getattr(ms, "all_units", lambda: [])())[:30]:
            text = unit.source_plain()
            if len(text) <= 80:
                value = _first_ordinal(text)
                if value is not None:
                    out.append(value)
    if not out:
        value = _first_ordinal(Path(str(path)).stem)
        if value is not None:
            out.append(value)
    return out


def _order_volumes(paths: list[Path], reference: bool = False) -> list[Path]:
    """Order Chinese parts or original volumes by detected part numbers."""
    if len(paths) < 2:
        return paths
    rows: list[tuple[int, int, Path]] = []
    for index, path in enumerate(paths):
        heads = (_reference_headings(path) if reference
                 else _original_headings(path))
        if heads:
            rows.append((heads[0], index, path))
    if len(rows) < 2:
        return paths
    rows.sort(key=lambda x: (x[0], x[1]))
    return [p for _, _, p in rows]


def estimate_groups(groups: list[dict[str, Any]], use_model: bool = True,
                    book_id: str = "", level: str = "standard") -> dict[str, Any]:
    """Rough time/token preview for a queued template-learning job.

    Only local extraction is used; no model request is made.  The old formula
    multiplied the whole book length by the model price and the full paragraph
    count, which badly overestimated time when only 8/32 sampled pairs were
    actually sent.  Estimate the local extraction/alignment separately from the
    bounded model sample set.
    """
    level = _normalize_level(level)
    sample_cap = (LEARNING_LEVELS[level]["samples"] or MAX_DEEP_SAMPLES)
    full_chars = orig_chars = 0
    pairs = model_pairs = model_calls = 0
    books = 0
    for group in groups or []:
        refs = [Path(p) for p in (group.get("references") or [])]
        origs = [Path(p) for p in (group.get("originals") or [])]
        raw_paras: list[str] = []
        for path in refs:
            try:
                raw_paras.extend(parallel.extract_paragraphs(path))
            except Exception:
                continue
            books += 1
        full_chars += sum(len(str(x)) for x in raw_paras)
        selected = sampling.select_paragraphs(
            raw_paras, max_count=(MAX_LEARNING_SAMPLES if level != "deep" else len(raw_paras)))
        group_paras = len(selected["paragraphs"])
        group_units = 0
        for path in origs:
            try:
                ms, _report = formats.parse(path)
                units = [u for u in ms.all_units() if u.source_plain().strip()]
            except Exception:
                units = []
            group_units += len(units)
            orig_chars += sum(len(u.source_plain()) for u in units)
            books += 1
        if not origs and book_id:
            try:
                ms = store.load_manuscript(book_id)
                group_units = len([u for u in ms.all_units() if u.source_plain().strip()])
                orig_chars += sum(len(u.source_plain()) for u in ms.all_units())
            except Exception:
                group_units = 0
        if origs or book_id:
            limit = MAX_DEEP_PAIRS if level == "deep" else MAX_PAIRS
            group_pairs = min(group_paras, group_units or group_paras, limit)
            pairs += group_pairs
            per_group_model = min(group_pairs, sample_cap)
            model_pairs += per_group_model
            model_calls += (max(1, math.ceil(per_group_model / DEEP_CHUNK))
                            if level == "deep" else 1)
    chars = full_chars + orig_chars
    # Local extraction and monotonic alignment dominate on large books, but are
    # much cheaper than one model request per paragraph.
    local_seconds = (3.0 + len(groups or []) * 0.8
                     + min(120.0, chars / 80000.0)
                     + min(90.0, pairs * 0.06))
    if use_model:
        model_seconds = model_calls * 6.0 + model_pairs * 0.20
        tokens = int(model_pairs * 600)
    else:
        model_seconds = 0.0
        tokens = 0
    return {"seconds": round(local_seconds + model_seconds, 1), "tokens": tokens,
            "chars": chars, "pairs": pairs, "model_pairs": model_pairs,
            "model_calls": model_calls, "books": books,
            "groups": len(groups or []), "use_model": bool(use_model),
            "level": level}

def _reference_only_session(paths: list[Path], name: str,
                            adapter: Any = None, use_model: bool = False,
                            instruction: str = "",
                            reference_template_id: str = "",
                            target_lang: str = "") -> dict[str, Any]:
    """Chinese-only edition(s): learn style, not a bilingual alignment."""
    methods: list[str] = []
    avoids: list[str] = []
    samples: list[dict[str, Any]] = []
    ref_ids: list[str] = []
    genre = ""
    genre_craft: list[dict[str, Any]] = []
    universal_craft: list[dict[str, Any]] = []
    exemplars: list[dict[str, Any]] = []
    books: list[dict[str, Any]] = []
    paragraphs = 0
    for path in paths:
        try:
            uploaded = references.upload(path.name, path.read_bytes(),
                                         target_lang=target_lang or "zh-Hans")
            rid = str(uploaded.get("id") or "")
            if rid:
                references.learn(rid, adapter=adapter,
                                 use_model=bool(use_model and adapter is not None),
                                 instruction=instruction,
                                 reference_context=_reference_template_context(
                                     reference_template_id),
                                 target_lang=target_lang or "zh-Hans")
                rec = next((x for x in references.load().get("items", [])
                            if isinstance(x, dict) and x.get("id") == rid), {})
            else:
                rec = {}
        except Exception:
            continue
        ref_ids.append(rid)
        profile = rec.get("method") or {}
        for line in profile.get("method") or []:
            text = str(line).strip()
            if text and text not in methods and len(methods) < MAX_METHOD:
                methods.append(text)
        for line in profile.get("avoid") or []:
            text = str(line).strip()
            if text and text not in avoids and len(avoids) < 4:
                avoids.append(text)
        for row in rec.get("samples") or []:
            if isinstance(row, dict) and len(samples) < MAX_SAMPLES:
                samples.append(row)
        if not genre:
            genre = str(profile.get("genre") or rec.get("genre") or "").strip()[:40]
        for row in profile.get("genre_craft") or []:
            if isinstance(row, dict) and len(genre_craft) < 8:
                genre_craft.append(dict(row))
        for row in profile.get("universal_craft") or []:
            if isinstance(row, dict) and len(universal_craft) < 4:
                universal_craft.append(dict(row))
        for row in profile.get("exemplars") or []:
            if isinstance(row, dict) and len(exemplars) < 6:
                exemplars.append(dict(row))
        stats = rec.get("stats") or {}
        paragraphs += int(stats.get("paragraphs", 0) or 0)
        books.append({"name": path.stem, "original": "", "side": "reference",
                      "key": str(path), "learned_by": rec.get("learned_by", "")})
    if not samples and not methods:
        raise ValueError("没有从这些中译本里提取到可用的中文正文；请确认是文字版 EPUB/DOCX/TXT/HTML/PDF（扫描版 PDF 不做 OCR）")
    session = {
        **_blank(), "id": _new_id(), "kind": "reference",
        "name": (name or "").strip()[:60] or f"{len(paths)} 本中译本风格模板",
        "created_at": _now(), "updated_at": _now(),
        "origin": {"reference_name": "、".join(p.stem for p in paths),
                   "reference_id": ref_ids[0] if ref_ids else "",
                   "original_title": "", "book_id": "", "units": 0,
                   "paragraphs": paragraphs},
        "stats": {"books": len(paths), "paragraphs": paragraphs,
                  "source_paragraphs": paragraphs,
                  "sampled_paragraphs": len(samples),
                  "samples": len(samples), "pairs": 0,
                  "excluded_pairs": 0, "differences": 0},
        "differences": [], "samples": samples, "pairs_total": 0,
        "method": methods, "avoid": avoids, "glossary": [], "notes": "",
        "genre": genre,
        "genre_craft": genre_craft,
        "universal_craft": universal_craft,
        "exemplars": exemplars,
        "quality_warning": (
            "只有中文译本、没有原文对照：只能学到中文风格，无法做双语对照的"
            "体裁译法学习。补上原文（双语对照）才能解锁完整的对照式译法学习。"
        ),
        "learned_by": "local" if not use_model else "model",
        "voice_stats": {}, "excluded": [], "books": books,
        "reference_ids": ref_ids,
    }
    save(session)
    return public(session)


def merge_preview(sid: str, template_id: str) -> dict[str, Any]:
    """Show exactly what a merge would add before touching the target."""
    session = load(sid)
    data = templates.load()
    target = next((t for t in data.get("templates") or []
                   if isinstance(t, dict) and t.get("id") == template_id), None)
    if target is None:
        raise ValueError("目标模板不存在")
    learned = fields(session)
    old_fields = target.get("fields") or {}
    old_custom = str(old_fields.get("custom_instructions") or "")
    old_lines = {x.strip() for x in old_custom.splitlines() if x.strip()}
    method_added = [str(x) for x in (session.get("method") or [])
                    if str(x) not in old_lines]
    target_terms = {str(x.get("source", "")).strip().lower(): x
                    for x in (old_fields.get("glossary") or [])
                    if isinstance(x, dict)}
    terms_added: list[dict[str, str]] = []
    terms_conflict: list[dict[str, str]] = []
    for row in learned.get("glossary") or []:
        key = str(row.get("source", "")).strip().lower()
        if not key:
            continue
        if key not in target_terms:
            terms_added.append(row)
        elif str(target_terms[key].get("target", "")) != str(row.get("target", "")):
            terms_conflict.append({
                "source": row.get("source", ""),
                "existing": target_terms[key].get("target", ""),
                "learned": row.get("target", ""),
            })
    target_books = {str(x.get("name", "")) for x in (target.get("learned_books") or [])
                    if isinstance(x, dict)}
    books_added = [x for x in _learned_books(session)
                   if str(x.get("name", "")) not in target_books]
    target_refs = set(target.get("reference_ids") or [])
    refs_added = [x for x in (session.get("reference_ids") or [])
                  if x not in target_refs]
    return {
        "ok": True, "session_id": sid, "template_id": template_id,
        "template_name": target.get("name", ""),
        "method_added": method_added, "terms_added": terms_added,
        "terms_conflict": terms_conflict, "books_added": books_added,
        "reference_ids_added": refs_added,
        "custom_instructions_added": learned.get("custom_instructions", ""),
        "counts": {"methods": len(method_added), "terms": len(terms_added),
                   "conflicts": len(terms_conflict), "books": len(books_added),
                   "references": len(refs_added)},
    }


def _merge_v3_profiles(target: dict[str, Any], learned: dict[str, Any],
                       session: dict[str, Any]) -> dict[str, Any] | None:
    """Union two ``learned-template/v3`` profiles into one canonical v3 card.

    ``v2`` profiles are dropped outright: the archive is v3-only now.
    """
    target = template_learner.clean_v3_profile(target) or {}
    learned = template_learner.clean_v3_profile(learned) or {}
    if not target and not learned:
        return None

    def _union(key: str, cap: int) -> list[dict[str, Any]]:
        rows: dict[tuple[str, str], dict[str, Any]] = {}
        for src in (target, learned):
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
    for src in (target, learned):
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
    for src in (target, learned):
        for row in src.get("terms") or []:
            if not isinstance(row, dict) or not row.get("source") or not row.get("target"):
                continue
            key = str(row["source"]).strip().lower()
            if key and key not in seen_terms:
                seen_terms.add(key)
                terms.append({"source": str(row["source"])[:120],
                              "target": str(row["target"])[:120]})

    provenance = dict(learned.get("provenance") or {})
    provenance.update(target.get("provenance") or {})
    provenance["merged_from"] = str(session.get("id", ""))
    profile = {
        "schema": "learned-template/v3",
        "genre": str(target.get("genre") or learned.get("genre") or "")[:40],
        "scope": str(target.get("scope") or learned.get("scope") or "")[:200],
        "signals": dict(learned.get("signals") or {}) | dict(target.get("signals") or {}),
        "genre_craft": _union("genre_craft", 8),
        "universal_craft": _union("universal_craft", 4),
        "exemplars": exemplars[:6],
        "avoid": list(dict.fromkeys(
            [str(x) for x in list(target.get("avoid") or []) + list(learned.get("avoid") or [])]))[:6],
        "terms": terms[:40],
        "quality_warning": str(target.get("quality_warning")
                               or learned.get("quality_warning") or "")[:240],
        "provenance": provenance,
    }
    return template_learner.clean_v3_profile(profile) or profile


@templates.locked
def merge_into_template(sid: str, template_id: str) -> dict[str, Any]:
    """Append one learned session to an existing template without replacing it."""
    session = load(sid)
    data = templates.load()
    target = next((t for t in data.get("templates") or []
                   if isinstance(t, dict) and t.get("id") == template_id), None)
    if target is None:
        raise ValueError("目标模板不存在")
    learned = fields(session)
    old_fields = dict(target.get("fields") or {})
    old_custom = str(old_fields.get("custom_instructions") or "").strip()
    new_custom = str(learned.get("custom_instructions") or "").strip()
    old_lines = [x.strip() for x in old_custom.splitlines() if x.strip()]
    add_lines = [x.strip() for x in new_custom.splitlines() if x.strip()
                 and x.strip() not in old_lines]
    if add_lines:
        header = f"§LEARNED_FROM: 《{session.get('name', '')}》 学习补充"
        old_custom = (old_custom + "\n\n" + header + "\n" + "\n".join(add_lines)).strip()
    merged_fields = {**learned, **old_fields}
    merged_fields["custom_instructions"] = old_custom[:1800]
    lp = learned.get("learned_profile") if isinstance(learned.get("learned_profile"), dict) else {}
    tp = old_fields.get("learned_profile") if isinstance(old_fields.get("learned_profile"), dict) else {}
    if lp or tp:
        profile = _merge_v3_profiles(tp, lp, session)
        if profile:
            merged_fields["learned_profile"] = profile
    # The target template's own terminology wins on conflict; only append new
    # source terms from the learned session.
    glossary = [dict(x) for x in (old_fields.get("glossary") or [])
                if isinstance(x, dict)]
    seen = {str(x.get("source", "")).strip().lower() for x in glossary}
    for row in learned.get("glossary") or []:
        if not isinstance(row, dict):
            continue
        key = str(row.get("source", "")).strip().lower()
        if key and key not in seen:
            glossary.append(dict(row))
            seen.add(key)
    merged_fields["glossary"] = glossary[:80]
    refs = list(dict.fromkeys((target.get("reference_ids") or []) +
                              (session.get("reference_ids") or [])))[:20]
    learned_books = list(target.get("learned_books") or [])
    known = {str(x.get("key") or x.get("name")) for x in learned_books if isinstance(x, dict)}
    for row in _learned_books(session):
        key = str(row.get("_key") or row.get("name"))
        if key not in known:
            learned_books.append(row)
            known.add(key)
    result = templates.save_template({
        "id": template_id, "name": target.get("name", ""),
        "kind": target.get("kind", "custom"), "parent": target.get("parent", ""),
        "tags": target.get("tags") or [], "notes": target.get("notes", ""),
        "fields": merged_fields, "reference_ids": refs,
        "learned_books": learned_books, "enabled": bool(target.get("enabled", True)),
    })
    return {"ok": True, "template_id": template_id,
            "template": next((x for x in templates.public()["templates"]
                              if x.get("id") == template_id), result.get("template"))}


def analyze_groups(groups: list[dict[str, Any]], adapter: Any = None,
                   name: str = "", book_id: str = "",
                   level: str = "standard", instruction: str = "",
                   reference_template_id: str = "") -> dict[str, Any]:
    """Learn one template from groups of many-to-many editions.

    Each group may contain several Chinese editions and several original
    books. Paragraphs are combined per side (in the supplied order), so a
    Chinese omnibus can be aligned against four separate English volumes, or
    four Chinese volumes against one English omnibus. Combined files are
    temporary and never enter the project library.
    """
    if not groups:
        raise ValueError("至少需要一组合集")
    if cancel_requested():
        raise parallel.CancelledError("用户取消了学习")
    has_orig = any(bool(g.get("originals")) for g in groups)
    has_ref_only = any(not bool(g.get("originals")) for g in groups)
    if has_ref_only and not has_orig and not book_id:
        refs = [Path(p) for g in groups for p in (g.get("references") or [])]
        if not refs:
            raise ValueError("至少需要一本中译本")
        return _reference_only_session(refs, name, adapter=adapter,
                                       use_model=adapter is not None,
                                       instruction=instruction,
                                       reference_template_id=reference_template_id)
    if has_ref_only and has_orig and not book_id:
        raise ValueError("同一批文件请统一提供原版；只有中译本时请把所有组都留空原版")
    tmp = Path(tempfile.mkdtemp(prefix="et-multi-"))
    try:
        items: list[dict[str, Any]] = []
        meta: list[dict[str, Any]] = []
        for index, group in enumerate(groups):
            refs = _order_volumes(
                [Path(p) for p in (group.get("references") or [])], reference=True)
            origs = _order_volumes(
                [Path(p) for p in (group.get("originals") or [])], reference=False)
            if not refs:
                raise ValueError(f"第 {index + 1} 组需要至少一本中译本")
            if not origs and not book_id:
                raise ValueError(f"第 {index + 1} 组需要至少一本原版书，或选择一个借用术语的项目")
            paras: list[str] = []
            for path in refs:
                paras.extend(parallel.extract_paragraphs(path))
            if not paras:
                probes = [parallel.probe_reference(p) for p in refs]
                detail = "；".join(
                    f"{x.get('name')}（{x.get('format') or '未知格式'}，原始块 {x.get('raw')}，"
                    f"严格清洗 {x.get('cleaned', 0)}，宽松恢复 {x.get('relaxed', 0)}）"
                    for x in probes)
                hint = ""
                if any((x.get("format") == ".pdf") for x in probes):
                    hint = "；若是扫描版 PDF，本工具不执行 OCR，请换文字版或先做 OCR"
                raise ValueError(f"第 {index + 1} 组的中译本没有提取到正文：{detail}{hint}")
            ref_file = tmp / f"reference-{index}.txt"
            ref_file.write_text("\n\n".join(paras), encoding="utf-8")

            texts: list[str] = []
            titles: list[str] = []
            orig_file: Path | None = None
            for path in origs:
                ms, _report = formats.parse(path)
                title = getattr(ms, "title", "") or path.stem
                titles.append(title)
                texts.append("\n\n".join(
                    u.source_plain() for u in ms.all_units()
                    if u.source_plain().strip()))
            if origs and not any(texts):
                raise ValueError(f"第 {index + 1} 组的原版书没有提取到正文")
            if texts:
                orig_file = tmp / f"original-{index}.txt"
                orig_file.write_text("\n\n".join(texts), encoding="utf-8")

            ref_rows = [{"name": path.stem, "original": "", "side": "reference",
                         "key": str(path)} for path in refs]
            orig_rows = [{"name": title or path.stem, "original": title,
                          "side": "original", "key": str(path)}
                         for path, title in zip(origs, titles)]
            if len(refs) == 1 and len(origs) == 1:
                source_books = [{"name": refs[0].stem, "original": titles[0],
                                 "side": "pair", "key": str(refs[0])}]
            else:
                source_books = ref_rows + orig_rows
            items.append({"reference_path": ref_file, "original_path": orig_file,
                          "book_id": book_id, "name": f"合集 {index + 1}",
                          "source_books": source_books})
            meta.append({"name": str(group.get("name") or f"合集 {index + 1}"),
                         "references": [p.stem for p in refs],
                         "originals": titles,
                         "volume_order": [p.stem for p in origs],
                         "source_books": source_books})
        session = analyze_many(items, adapter=adapter, name=name, level=level,
                               instruction=instruction,
                               reference_template_id=reference_template_id)
        data = load(session["id"])
        data["groups"] = meta
        first = meta[0] if meta else {}
        data["origin"] = {
            **(data.get("origin") or {}),
            "reference_name": "、".join(x for m in meta for x in (m.get("references") or [])),
            "original_title": "、".join(x for m in meta for x in (m.get("originals") or [])),
        }
        if not str(name or "").strip():
            data["name"] = (str(first.get("name") or "").strip()[:60]
                            or f"{len(meta)} 组合集模板")
        save(data)
        return public(data)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------- editing / saving ----------

def update(sid: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Human edits win: replace any of method/avoid/notes/glossary/name."""
    session = load(sid)
    if "name" in payload and payload["name"] is not None:
        session["name"] = str(payload["name"]).strip()[:60] or session["name"]

    def lines(value: Any, cap: int) -> list[str]:
        if isinstance(value, str):
            rows = value.splitlines()
        elif isinstance(value, list):
            rows = [str(x) for x in value]
        else:
            rows = []
        out: list[str] = []
        for row in rows:
            text = re.sub(r"\s+", " ", str(row)).strip()[:METHOD_CHARS]
            if text and text not in out:
                out.append(text)
            if len(out) >= cap:
                break
        return out

    def craft_rows(value: Any, cap: int) -> list[dict[str, Any]]:
        """Accept dict rows or JSON text; keep only rows with a trigger."""
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (ValueError, TypeError):
                return []
        if not isinstance(value, list):
            return []
        out: list[dict[str, Any]] = []
        for row in value:
            if not isinstance(row, dict):
                continue
            trigger = str(row.get("trigger") or "").strip()[:80]
            operation = str(row.get("operation") or "").strip()[:180]
            if not trigger or not operation:
                continue
            item = {
                "dimension": str(row.get("dimension") or "")[:24],
                "trigger": trigger,
                "operation": operation,
                "literal_pitfall": str(row.get("literal_pitfall") or "")[:120],
                "evidence": row.get("evidence") if isinstance(row.get("evidence"), dict) else {},
                "support_count": int(row.get("support_count", 1) or 1),
            }
            if row.get("why_genre_specific"):
                item["why_genre_specific"] = str(row["why_genre_specific"])[:120]
            out.append(item)
            if len(out) >= cap:
                break
        return out

    def exemplar_rows(value: Any, cap: int) -> list[dict[str, Any]]:
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except (ValueError, TypeError):
                return []
        if not isinstance(value, list):
            return []
        out: list[dict[str, Any]] = []
        for row in value:
            if not isinstance(row, dict):
                continue
            source = str(row.get("source") or "").strip()[:160]
            target = str(row.get("target") or "").strip()[:160]
            if not source or not target:
                continue
            out.append({
                "scope_tag": str(row.get("scope_tag") or "genre")[:12],
                "dimension": str(row.get("dimension") or "")[:24],
                "source": source,
                "literal_pitfall": str(row.get("literal_pitfall") or "")[:160],
                "target": target,
                "note": str(row.get("note") or "")[:100],
                "pair_ref": str(row.get("pair_ref") or "")[:24],
            })
            if len(out) >= cap:
                break
        return out

    craft_changed = False
    if "genre" in payload:
        session["genre"] = str(payload.get("genre") or "").strip()[:40]
    if "scope" in payload:
        scope = str(payload.get("scope") or "").strip()[:200]
        origin = dict(session.get("origin") or {})
        if scope:
            origin["original_title"] = scope
        session["origin"] = origin
    if "genre_craft" in payload:
        session["genre_craft"] = craft_rows(payload.get("genre_craft"), 8)
        craft_changed = True
    if "universal_craft" in payload:
        session["universal_craft"] = craft_rows(payload.get("universal_craft"), 4)
        craft_changed = True
    if "exemplars" in payload:
        session["exemplars"] = exemplar_rows(payload.get("exemplars"), 6)
    if "quality_warning" in payload:
        session["quality_warning"] = str(payload.get("quality_warning") or "").strip()[:240]
    if "method" in payload:
        session["method"] = lines(payload.get("method"), MAX_METHOD)
    elif craft_changed:
        # Craft lists are the source of truth; keep the readable list in sync.
        session["method"] = _craft_method_lines(session)
    if "avoid" in payload:
        session["avoid"] = lines(payload.get("avoid"), 4)
    if "notes" in payload:
        session["notes"] = str(payload.get("notes") or "")[:MAX_NOTES]
    if "glossary" in payload and isinstance(payload.get("glossary"), list):
        rows: list[dict[str, str]] = []
        for row in payload["glossary"]:
            if not isinstance(row, dict):
                continue
            source = str(row.get("source", "")).strip()[:120]
            target = str(row.get("target", "")).strip()[:120]
            if source and target:
                rows.append({"source": source, "target": target})
            if len(rows) >= 60:
                break
        session["glossary"] = rows
    if "learned_by" not in payload:
        session["learned_by"] = (session.get("learned_by") or "local") + "+human"
    session["updated_at"] = _now()
    save(session)
    return public(session)


def structured_profile(session: dict[str, Any]) -> dict[str, Any]:
    """Canonical ``learned-template/v3`` archive stored beside the readable text.

    The v3 card is the only machine-readable shape now: ``v2`` is gone. Craft
    rules, exemplars and the quality warning come from the session itself;
    ``provenance`` and ``signals`` are always preserved so a merged template
    can still be traced back to the books it was learned from.
    """
    origin = session.get("origin") or {}
    stats = session.get("stats") or {}
    sig = session.get("signals") or _sample_signals(session.get("samples") or [])
    scope = str(origin.get("original_title") or origin.get("reference_name") or "").strip()
    if session.get("kind") == "category":
        scope = scope or f"{len([b for b in session.get('books') or [] if not b.get('error')])} 本书合集"
    signals = {k: v for k, v in sig.items()
               if isinstance(v, (int, float, str)) and len(str(v)) < 80}
    provenance = {
        "session_id": str(session.get("id", "")),
        "learned_by": str(session.get("learned_by", "")),
        "learning_level": str(stats.get("learning_level", "")),
        "scope": scope,
        "reference": str(origin.get("reference_name", "")),
        "original": str(origin.get("original_title", "")),
        "pairs": int(stats.get("pairs", 0) or 0),
        "sampled": int(stats.get("sampled_paragraphs", 0) or 0),
        "excluded_non_author": len(session.get("excluded") or []),
        "edition_differences": len(session.get("differences") or []),
    }
    terms = [{"source": str(r.get("source", ""))[:120],
              "target": str(r.get("target", ""))[:120]}
             for r in (session.get("glossary") or [])
             if isinstance(r, dict) and r.get("source") and r.get("target")][:40]
    raw = {
        "schema": "learned-template/v3",
        "genre": str(session.get("genre") or "")[:40],
        "scope": scope[:200],
        "signals": signals,
        "genre_craft": [r for r in (session.get("genre_craft") or []) if isinstance(r, dict)],
        "universal_craft": [r for r in (session.get("universal_craft") or []) if isinstance(r, dict)],
        "exemplars": [r for r in (session.get("exemplars") or []) if isinstance(r, dict)],
        "avoid": [str(x).strip()[:METHOD_CHARS]
                  for x in (session.get("avoid") or []) if str(x).strip()][:6],
        "terms": terms,
        "quality_warning": str(session.get("quality_warning") or "")[:240],
        "provenance": provenance,
    }
    cleaned = template_learner.clean_v3_profile(raw)
    if cleaned is None:
        cleaned = {"schema": "learned-template/v3", "genre": raw["genre"],
                   "scope": raw["scope"], "signals": signals,
                   "genre_craft": [], "universal_craft": [], "exemplars": [],
                   "avoid": raw["avoid"], "terms": terms,
                   "quality_warning": raw["quality_warning"],
                   "provenance": provenance}
    # Provenance and signals are never dropped by the cleaner.
    cleaned["provenance"] = provenance
    cleaned["signals"] = signals
    cleaned["scope"] = cleaned.get("scope") or scope[:200]
    return cleaned


def review_session_local(sid: str) -> dict[str, Any]:
    """Run the local model's evidence check on the current editable profile."""
    if not local_review.enabled():
        raise ValueError("未启用本地模型，或本地模型尚未填写模型名")
    session = load(sid)
    methods = [str(x).strip() for x in session.get("method") or [] if str(x).strip()]
    if not methods:
        raise ValueError("还没有可复核的方法，请先学习或填写方法")
    profile = {"method": methods, "terms": session.get("glossary") or []}
    result = local_review.postcheck(
        profile, session.get("samples") or [],
        session.get("signals") or _sample_signals(session.get("samples") or []),
        timeout=30.0)
    report = dict(session.get("local_review") or {})
    report["enabled"] = True
    report["postcheck"] = result
    report["reviewed_at"] = _now()
    session["local_review"] = report
    session["updated_at"] = _now()
    save(session)
    return {"ok": True, "local_review": report}


def fields(session: dict[str, Any]) -> dict[str, Any]:
    """Template fields in a compact, model-friendly symbolic format.

    The model sees ``§KEY:`` markers and ``-`` list items rather than an
    unstructured paragraph of prose. This is still readable by humans, but
    every rule has a stable position and a stable prefix.
    """
    origin = session.get("origin") or {}
    stats = session.get("stats") or {}
    lines: list[str] = ["§TEMPLATE v1"]
    if session.get("notes"):
        lines.append("§NOTE: " + str(session["notes"]).strip().replace("\n", " "))
    scope = str(origin.get("original_title") or origin.get("reference_name") or "").strip()
    if session.get("kind") == "category":
        scope = scope or f"{len([b for b in session.get('books') or [] if not b.get('error')])} 本对照书"
    if scope:
        lines.append("§SCOPE: 适用范围=" + scope[:160])
    else:
        lines.append("§SCOPE: 适用范围=通用")
    lines.append("§SYNTAX: target_idiomatic")
    rules = [str(x).strip() for x in (session.get("method") or []) if str(x).strip()]
    if rules:
        lines.append(f"§METHOD: {len(rules)} 条可检验方法（含样本统计与操作规则）")
        lines.append("§RULE:")
        lines += ["- " + x[:300] for x in rules[:10]]
    avoids = [str(x).strip() for x in (session.get("avoid") or []) if str(x).strip()]
    if avoids:
        lines.append("§AVOID:")
        lines += ["- " + x[:240] for x in avoids[:4]]
    terms = [r for r in (session.get("glossary") or []) if isinstance(r, dict)
             and r.get("source") and r.get("target")]
    if terms:
        lines.append("§TERM:")
        lines += [f"- {r['source']} => {r['target']}" for r in terms[:40]]
    sampled = stats.get("sampled_paragraphs") or origin.get("sampled_paragraphs") or 0
    total = stats.get("source_paragraphs") or origin.get("paragraphs") or 0
    pairs = stats.get("pairs") or stats.get("kept_pairs") or 0
    conf = (f"high={stats.get('high', 0)};medium={stats.get('medium', 0)};"
            f"low={stats.get('low', 0)}")
    lines.append(f"§EVIDENCE: pairs={pairs}; sampled={sampled}; paragraphs={total}; {conf}")
    sig = session.get("signals") or {}
    if sig:
        lines.append(
            "§STYLE: pairs=" + str(sig.get("pairs", 0))
            + "; length_ratio=" + str(sig.get("length_ratio", ""))
            + "; sentence_ratio=" + str(sig.get("sentence_ratio", ""))
            + "; avg_sentence_chars=" + str(sig.get("avg_target_sentence_chars", ""))
            + "; comma_per_100=" + str(sig.get("comma_per_100", ""))
            + "; paren_pairs=" + str(sig.get("paren_pairs", 0)))
    reasons = stats.get("sampling") or {}
    if reasons:
        lines.append("§SAMPLE: " + ",".join(f"{k}={v}" for k, v in reasons.items() if v))
    if session.get("excluded"):
        lines.append(f"§EXCLUDE: non_author={len(session['excluded'])}; "
                     "译者序/编者按/出版信息不计入译法")
    if session.get("differences"):
        lines.append(f"§EDITION: differences={len(session['differences'])}; "
                     "版本差异不作为译法参考；删节处不补译")
    return {
        "custom_instructions": "\n".join(lines)[:1800],
        "glossary": [{"source": r.get("source", ""), "target": r.get("target", ""),
                      "forbidden": []} for r in terms][:40],
        "syntax_mode": "target_idiomatic",
        "learned_profile": structured_profile(session),
    }


def _learned_books(session: dict[str, Any]) -> list[dict[str, Any]]:
    """Books (Chinese edition + original) used to learn one session."""
    origin = session.get("origin") or {}

    def _label(raw: Any, original: Any = "") -> str:
        text = str(raw or "").strip()
        stem = Path(text).stem if text else ""
        stem = re.sub(r"^\d{9,}-", "", stem)
        if not stem or stem.lower().startswith("reference") or re.search(
                r"\.(txt|epub|docx|html?|md|pdf|mobi|azw3)$", text, re.I):
            return str(original or stem or "未命名")[:120]
        return stem[:120]

    learned: list[dict[str, Any]] = []
    def _append(name: Any, original: Any = "", book_id: Any = "",
                reference_id: Any = "", learned_by: Any = "",
                key: Any = "") -> None:
        label = _label(name, original)
        dedupe = str(key or label)
        if any(x.get("_key", x.get("name")) == dedupe for x in learned):
            return
        learned.append({
            "name": label,
            "original": str(original or ""),
            "book_id": str(book_id or ""),
            "reference_id": str(reference_id or ""),
            "learned_by": str(learned_by or ""),
            "_key": dedupe,
        })

    for book in session.get("books") or []:
        if not isinstance(book, dict):
            continue
        sources = book.get("source_books") or []
        if isinstance(sources, list) and sources:
            for row in sources:
                if isinstance(row, dict):
                    _append(row.get("name"), row.get("original"),
                            row.get("book_id"), row.get("reference_id"),
                            row.get("learned_by") or book.get("learned_by"),
                            row.get("key"))
            continue
        _append(book.get("name"), book.get("original_title"),
                book.get("book_id"), book.get("reference_id"),
                book.get("learned_by"))
    if not learned:
        original = str(origin.get("original_title") or "")
        _append(origin.get("reference_name"), original,
                origin.get("book_id"), origin.get("reference_id"),
                session.get("learned_by"))
    return learned


_SESSION_SNAPSHOT: dict[str, Any] = {"state": None, "rows": [], "learned": {}}


def _sessions_state() -> tuple[tuple[str, int, int], ...]:
    try:
        paths = sorted(SESSIONS_DIR.glob("st-*.json"))
    except OSError:
        return ()
    state = []
    for path in paths:
        try:
            st = path.stat()
        except OSError:
            continue
        state.append((path.name, st.st_mtime_ns, st.st_size))
    return tuple(state)


def _session_snapshot() -> dict[str, Any]:
    """Cache session metadata across template/session list requests.

    Deep learning sessions can be megabytes of JSON. Re-parsing every one for
    each template-page refresh made opening a result or switching views feel
    sluggish once a few sessions had accumulated. The cache is keyed by file
    name/mtime/size, so saves and deletes invalidate it automatically.
    """
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    state = _sessions_state()
    if _SESSION_SNAPSHOT.get("state") == state:
        return _SESSION_SNAPSHOT
    rows: list[dict[str, Any]] = []
    learned: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(SESSIONS_DIR.glob("st-*.json"), reverse=True):
        data = store.read_json(path, {})
        if not isinstance(data, dict):
            continue
        if data.get("id"):
            rows.append({"id": data.get("id", ""), "name": data.get("name", ""),
                         "created_at": data.get("created_at", ""),
                         "pairs": len(data.get("samples") or []),
                         "learned_by": data.get("learned_by", ""),
                         "original": (data.get("origin") or {}).get("original_title", "")})
        tid = str(data.get("saved_template_id") or "")
        if tid:
            for row in _learned_books(data):
                bucket = learned.setdefault(tid, [])
                if all(x.get("name") != row.get("name") for x in bucket):
                    bucket.append(row)
    _SESSION_SNAPSHOT.update({"state": state, "rows": rows, "learned": learned})
    return _SESSION_SNAPSHOT


def learned_books_map() -> dict[str, list[dict[str, Any]]]:
    """Backfill for templates saved before ``learned_books`` was persisted."""
    learned = _session_snapshot()["learned"]
    return {tid: [dict(row) for row in rows] for tid, rows in learned.items()}


def to_template(sid: str, name: str = "", kind: str = "custom",
                parent: str = "", reference_id: str = "") -> dict[str, Any]:
    session = load(sid)
    origin = session.get("origin") or {}
    learned_books = _learned_books(session)
    payload = {
        "name": (name or "").strip() or session.get("name") or "从中译本学习的模板",
        "kind": kind or "custom",
        "parent": parent or "",
        "notes": (f"由独立模板编辑器学习：{origin.get('reference_name', '')}"
                  f" ＋ {origin.get('original_title', '')}"),
        "fields": fields(session),
        "reference_ids": ([reference_id] if reference_id
                          else (session.get("reference_ids") or [])),
        "learned_books": learned_books[:50],
        "enabled": True,
    }
    created = templates.save_template(payload)
    session["saved_template_id"] = created["id"]
    session["updated_at"] = _now()
    save(session)
    return {"ok": True, "template": created["template"],
            "template_id": created["id"], "session": public(session)}
