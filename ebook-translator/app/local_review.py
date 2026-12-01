"""Optional local-model pre/post checks for template learning.

The local model is deliberately kept away from final template authorship.  It
audits aligned pairs, proposes terminology/name candidates, tags evidence, and
checks the cloud model's result for unsupported claims.  The cloud model remains
the authority for the final method/avoid/glossary profile.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

from . import connections, llm

AUDIT_BATCH = 12
MAX_AUDIT_PAIRS = 48
MAX_AUDIT_TERMS = 20
MAX_AUDIT_FLAGS = 60
MAX_REVIEW_ISSUES = 10
AUDIT_SYSTEM = """你是翻译模板学习的本地预检器。只检查程序已对齐的原文/译文配对，不翻译全文。
输入包含带编号的配对、程序统计信号。只输出严格 JSON 对象，不要输出任何其他内容。

检查并输出：
- pair_flags：明显配对错误、非作者内容、语言不匹配、重复、长度异常或残缺；
- terms：配对中反复出现、能同时看到原文词与中文译法的术语候选；
- names：人名、地名、机构名候选；
- dimensions：样本可支持的维度，只能使用
  【断句】【句长】【句法】【标点】【专名/括注】【语气/修辞】之一。

输出格式：
{"pair_flags":[{"ref":"L1","issue":"alignment|non_author|language|duplicate|length|other",
  "severity":"high|medium|low","reason":"不超过40字"}],
 "terms":[{"source":"原文词","target":"中文译法"}],
 "names":[{"source":"原文名","target":"中文译名"}],
 "dimensions":{"断句":["L1","L2"],"句长":["L1"]}}

不要编造配对里没有的内容；不确定就留空。"""
REVIEW_SYSTEM = """你是翻译模板的本地复核器。输入是联网模型生成的模板方法、术语和程序统计信号。
只检查这些方法是否有样本依据、是否互相矛盾、是否有明显遗漏或过度推断。
不要改写模板，不要输出新方法。只输出严格 JSON：
{"issues":[{"method":1,"severity":"high|medium|low","issue":"不超过50字",
  "evidence":"L3"}]}
没有把握就返回空数组。"""


def enabled() -> bool:
    if connections.is_mock():
        return False
    try:
        e = connections.local_effective()
    except Exception:
        return False
    return bool(e.get("enabled") and e.get("model"))


def auto_enabled() -> bool:
    try:
        return enabled() and bool(connections.local_effective().get("auto_review"))
    except Exception:
        return False


def _adapter(adapter: Any = None) -> Any:
    if adapter is not None:
        return adapter
    if not enabled():
        return None
    e = connections.local_effective()
    conn = {
        "provider": "local", "base_url": e["base_url"], "api_key": e["api_key"],
        "model": e["model"], "vision_model": e["model"],
        "timeout": float(e.get("timeout") or 60),
        "proxy": "", "site_url": "", "site_title": "",
    }
    try:
        # Two attempts: one normal request plus one compatibility retry when a
        # local server rejects response_format. Network retries stay disabled.
        return llm.OpenAIAdapter(model=e["model"], conn=conn, max_attempts=2)
    except Exception:
        return None


def _text(value: Any, limit: int = 160) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _refs(samples: list[dict[str, Any]]) -> list[str]:
    return [str(s.get("local_ref") or f"L{i + 1}") for i, s in enumerate(samples)]


def _audit_prompt(batch: list[dict[str, Any]]) -> str:
    lines = ["【待检查配对（编号不可更改）】"]
    for row in batch:
        ref = str(row.get("local_ref") or "")
        lines.append(f"<PAIR {ref}>")
        lines.append("原文：" + _text(row.get("source"), 360))
        lines.append("参考译文：" + _text(row.get("target"), 360))
        lines.append(f"</PAIR {ref}>")
    lines.append("")
    lines.append("只返回 JSON。")
    return "\n".join(lines)


def _clean_audit(payload: Any, valid_refs: set[str],
                 out: dict[str, Any]) -> None:
    if not isinstance(payload, dict):
        return
    flags = payload.get("pair_flags") or []
    if isinstance(flags, list):
        for row in flags[:30]:
            if not isinstance(row, dict):
                continue
            ref = str(row.get("ref") or "")
            if ref not in valid_refs:
                continue
            issue = _text(row.get("issue"), 40) or "other"
            severity = str(row.get("severity") or "medium").lower()
            if severity not in ("high", "medium", "low"):
                severity = "medium"
            reason = _text(row.get("reason"), 100)
            key = (ref, issue, reason)
            if key in out["_seen_flags"]:
                continue
            out["_seen_flags"].add(key)
            out["flags"].append({"ref": ref, "issue": issue,
                                 "severity": severity, "reason": reason})
    for kind, key in (("terms", "terms"), ("names", "names")):
        rows = payload.get(kind) or []
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            source = _text(row.get("source"), 120)
            target = _text(row.get("target"), 120)
            if not source or not target:
                continue
            if any(x["source"].lower() == source.lower() for x in out[key]):
                continue
            if len(out[key]) < MAX_AUDIT_TERMS:
                out[key].append({"source": source, "target": target})
    dims = payload.get("dimensions") or {}
    if isinstance(dims, dict):
        for dim, refs in dims.items():
            dim = _text(dim, 20)
            if dim not in ("断句", "句长", "句法", "标点", "专名/括注", "语气/修辞"):
                continue
            if not isinstance(refs, list):
                continue
            bucket = out["dimensions"].setdefault(dim, [])
            for ref in refs:
                ref = str(ref)
                if ref in valid_refs and ref not in bucket:
                    bucket.append(ref)


def audit(samples: list[dict[str, Any]], adapter: Any = None) -> dict[str, Any]:
    """Audit at most MAX_AUDIT_PAIRS sampled pairs with the local model."""
    ad = _adapter(adapter)
    if not ad or not samples:
        return {"enabled": False, "pairs": 0, "flags": [], "terms": [], "names": [],
                "dimensions": {}, "errors": [], "elapsed": 0.0}
    selected = samples[:MAX_AUDIT_PAIRS]
    state: dict[str, Any] = {
        "enabled": True, "pairs": 0, "flags": [], "terms": [], "names": [],
        "dimensions": {}, "errors": [], "elapsed": 0.0, "_seen_flags": set(),
    }
    started = time.monotonic()
    timeout = min(60.0, max(10.0, float(getattr(getattr(ad, "e", {}), "get", lambda *_: 60)("timeout", 60))))
    for offset in range(0, len(selected), AUDIT_BATCH):
        batch = selected[offset:offset + AUDIT_BATCH]
        valid = set(_refs(batch))
        try:
            result = ad.complete(AUDIT_SYSTEM, _audit_prompt(batch),
                                 "template-local-audit", timeout=timeout)
            _clean_audit(getattr(result, "payload", None), valid, state)
            state["pairs"] += len(batch)
        except Exception as exc:
            state["errors"].append(_text(exc, 180))
            break
    state["flags"] = state["flags"][:MAX_AUDIT_FLAGS]
    state.pop("_seen_flags", None)
    state["elapsed"] = round(time.monotonic() - started, 1)
    return state


def context(report: dict[str, Any], refs: list[str] | None = None) -> str:
    """Compact evidence block for the cloud prompt; never treat as final."""
    if not report or not report.get("enabled"):
        return ""
    allowed = set(refs or [])
    flags = [x for x in report.get("flags") or []
             if not allowed or x.get("ref") in allowed]
    terms = report.get("terms") or []
    dims = report.get("dimensions") or {}
    if not (flags or terms or dims):
        return ""
    lines = ["【本地模型预检（只作参考，可能出错，必须用下方配对核实）】"]
    for row in flags[:12]:
        lines.append(f"- 配对 {row.get('ref')}：{row.get('issue')}（{row.get('severity')}）"
                     + (f"，{row.get('reason')}" if row.get("reason") else ""))
    if terms:
        lines.append("- 术语候选：" + "；".join(
            f"{_text(x.get('source'), 80)} => {_text(x.get('target'), 80)}"
            for x in terms[:12]))
    if dims:
        lines.append("- 维度标记：" + "；".join(
            f"{dim}={','.join(refs[:8])}" for dim, refs in list(dims.items())[:6]))
    lines.append("- 本地预检不能替代联网模型的判断；不要引用没有配对支持的结论。")
    return "\n".join(lines)[:2500]


def postcheck(profile: dict[str, Any], samples: list[dict[str, Any]],
              signals: dict[str, Any], adapter: Any = None,
              timeout: float | None = None) -> dict[str, Any]:
    """Ask the local model to flag unsupported/contradictory cloud methods."""
    ad = _adapter(adapter)
    methods = [str(x) for x in (profile.get("method") or []) if str(x).strip()][:10]
    if not ad or not methods:
        return {"enabled": False, "issues": [], "errors": []}
    lines = ["【联网模型生成的方法】"]
    for i, text in enumerate(methods, 1):
        lines.append(f"M{i}. {_text(text, 220)}")
    lines.append("")
    keys = ("pairs", "sentence_ratio", "length_ratio", "avg_target_sentence_chars",
            "avg_target_paragraph_sentences", "comma_per_100", "semicolon_per_100",
            "dash_per_100", "paren_pairs", "latin_pairs")
    compact = {k: signals.get(k) for k in keys if signals.get(k) is not None}
    lines.append("【统计信号】" + json.dumps(compact, ensure_ascii=False)[:500])
    lines.append("【样本证据】")
    for row in samples[:4]:
        lines.append(f"{row.get('local_ref')}: 原文={_text(row.get('source'), 100)}"
                     f" / 译文={_text(row.get('target'), 100)}")
    lines.append("只检查方法依据，不改写方法。只返回 JSON。")
    started = time.monotonic()
    try:
        result = ad.complete(REVIEW_SYSTEM, "\n".join(lines),
                             "template-local-review",
                             timeout=min(float(timeout or 15.0),
                                         max(5.0, float((getattr(ad, "e", {}) or {}).get("timeout") or 15))))
        payload = getattr(result, "payload", {}) if isinstance(getattr(result, "payload", {}), dict) else {}
        issues: list[dict[str, Any]] = []
        for row in (payload.get("issues") or [])[:MAX_REVIEW_ISSUES]:
            if not isinstance(row, dict):
                continue
            try:
                method_index = int(row.get("method") or 0)
            except (TypeError, ValueError):
                method_index = 0
            if method_index < 1 or method_index > len(methods):
                continue
            severity = str(row.get("severity") or "medium").lower()
            if severity not in ("high", "medium", "low"):
                severity = "medium"
            issues.append({"method": method_index,
                           "severity": severity,
                           "issue": _text(row.get("issue"), 160),
                           "evidence": _text(row.get("evidence"), 40)})
        return {"enabled": True, "issues": issues, "errors": [],
                "elapsed": round(time.monotonic() - started, 1)}
    except Exception as exc:
        return {"enabled": True, "issues": [], "errors": [_text(exc, 180)],
                "elapsed": round(time.monotonic() - started, 1)}
