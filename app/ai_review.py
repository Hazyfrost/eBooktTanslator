"""Whole-book AI review: logic, contradictions and low-level errors.

This is deliberately a separate, opt-in task. It reads the source and the
current translation in bounded chunks, so a large book never becomes one
oversized prompt. The result is advisory: humans still decide what to change.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
import time
from datetime import datetime
from typing import Any, Callable

from . import footnotes, glossary, languages, rules, speed, store
from .manuscript import MARKER_RE

SYSTEM = """你是专业书籍的审校编辑。你会收到一本书若干段落的原文与当前译文。
请通读这批内容，只报告能够由文本证据支持的问题，重点检查：
1. 逻辑谬误、自相矛盾、因果/条件/让步关系错误；
2. 否定、范围、指代（他/她/它/这/那）错误；
3. 概念或术语前后不一致（若输入给出了【本批适用的全书锁定术语】，译文违背锁定译名时必须报告 term 问题）；
4. 漏译、误译、明显病句、错别字、标点或数字错误；
5. 低级事实性错误（只报告文本内部或常识上确定的，不要猜测）。
不要重写全文，不要提出纯风格偏好，不要虚构原文没有的内容。
输入中 `<CONTEXT_ONLY>` 区块仅为上一批末尾只读上下文，用于判断跨段指代，不要为 `<CONTEXT_ONLY>` 内的段落报告问题。
只输出 JSON，不要 Markdown：
{"issues":[{"unit_id":"...","type":"logic|contradiction|reference|negation|term|typo|omission|other","severity":"high|medium|low","confidence":"high|medium|low","quote":"原文或译文中的短引文","problem":"问题说明","suggestion":"具体修改建议","replacement":"该段修改后的完整译文"}]}
replacement 必须是该 unit 的完整译文，不是只给一��意见；若该 unit 的原文/译文带有 `⟦数字⟧` 槽位标记，replacement 必须按原顺序完整保留全部 `⟦数字⟧` 标记；如果无法给出完整译文则留空。
confidence 表示你对“这条问题和 replacement 正确”的把握：只有证据明确、可直接替换时才用 high；需要判断或可能改变作者原意时用 medium/low。
没有发现问题时输出 {"issues":[]}。每条引文必须是输入中真实出现的文字。"""

_ISSUE_TYPES = {"logic", "contradiction", "reference", "negation", "term",
                "typo", "omission", "other"}
_SEVERITIES = {"high", "medium", "low"}
_LOCK = threading.Lock()
_RUNNING: dict[str, threading.Event] = {}
_REVIEW_LOCK = threading.Lock()
_RECONCILED: set[str] = set()


def _path(book_id: str):
    return store.project_dir(book_id) / "ai_review.json"


def public(book_id: str) -> dict[str, Any]:
    data = store.read_json(_path(book_id), {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("state", "idle")
    data.setdefault("done", 0)
    data.setdefault("total", 0)
    data.setdefault("message", "")
    data.setdefault("issues", [])
    data["running"] = book_id in _RUNNING
    if data["state"] == "running" and not data["running"]:
        data["state"] = "interrupted"
        data["message"] = "上次审阅被服务重启中断；可重新开始，已有问题仍可处理。"
    # Older results did not carry issue ids or the text needed by the manual
    # editor. Backfill once so existing review cards can still be acted on.
    issues = data.get("issues") or []
    changed = False
    missing_text = any("translation" not in x or "original" not in x for x in issues)
    ms = None
    if missing_text:
        try:
            ms = store.load_manuscript(book_id)
        except Exception:
            ms = None
    for issue in issues:
        if not isinstance(issue, dict):
            continue
        if not issue.get("id"):
            issue["id"] = hashlib.sha1(
                (str(issue.get("unit_id") or "") + "|" +
                 str(issue.get("problem") or "") + "|" +
                 str(issue.get("quote") or "")).encode("utf-8")
            ).hexdigest()[:16]
            changed = True
        if "resolved" not in issue:
            issue["resolved"] = False
            changed = True
        if issue.get("confidence") not in ("high", "medium", "low"):
            issue["confidence"] = _confidence(
                str(issue.get("type") or "other"),
                str(issue.get("replacement") or "").strip())
            changed = True
        if "reliable" not in issue:
            issue["reliable"] = _reliable(
                str(issue.get("type") or "other"),
                str(issue.get("replacement") or "").strip(),
                str(issue.get("confidence") or "medium"))
            changed = True
        if "original" not in issue or "translation" not in issue:
            unit = ms.unit(str(issue.get("unit_id") or "")) if ms else None
            issue.setdefault("original", str(unit.source_plain()) if unit else "")
            issue.setdefault("translation", str(unit.translation_plain()) if unit else "")
            issue.setdefault("replacement", "")
            changed = True
        if (issue.get("type") == "omission"
                and not str(issue.get("translation") or "").strip()
                and str(issue.get("original") or "").strip()):
            q = str(issue.get("quote") or "")
            if not q or "尚未翻译" in q or "无译文" in q:
                issue["quote"] = str(issue["original"])[:1000]
                changed = True
    if changed:
        data["issues"] = issues
        with _REVIEW_LOCK:
            store.save_json(_path(book_id), data)
    # Once per process, archive issues whose paragraph has actually changed
    # since the review snapshot (manual edit/adoption made while review ran).
    if (data["state"] != "running" and issues and book_id not in _RECONCILED):
        _RECONCILED.add(book_id)
        try:
            ms2 = store.load_manuscript(book_id)
        except Exception:
            ms2 = None
        if ms2 is not None:
            touched = False
            for issue in issues:
                if issue.get("resolved") or not isinstance(issue, dict):
                    continue
                unit = ms2.unit(str(issue.get("unit_id") or ""))
                if unit is None:
                    continue
                current_text = str(unit.translation_plain() or "").strip()
                old_text = str(issue.get("translation") or "").strip()
                if current_text and current_text != old_text:
                    issue["resolved"] = True
                    issue["resolved_by"] = "manual"
                    issue["resolved_at"] = datetime.now().isoformat(timespec="seconds")
                    touched = True
            if touched:
                data["issues"] = issues
                with _REVIEW_LOCK:
                    store.save_json(_path(book_id), data)
    return data


def _chunks(units: list[Any], max_chars: int = 30000, max_units: int = 40):
    bucket: list[Any] = []
    chars = 0
    for unit in units:
        text = (unit.source_plain() + "\n" + unit.translation_plain()).strip()
        if not text:
            continue
        if bucket and (chars + len(text) > max_chars or len(bucket) >= max_units):
            yield bucket
            bucket, chars = [], 0
        bucket.append(unit)
        chars += len(text)
    if bucket:
        yield bucket


def _chunk_hash(units: list[Any], glossary_text: str = "") -> str:
    h = hashlib.sha1()
    h.update((glossary_text or "").encode("utf-8"))
    for u in units:
        h.update(f"\n{u.unit_id}\t{u.source_plain()}\t{u.translation or ''}".encode("utf-8"))
    return h.hexdigest()[:20]


def _resolve_target_lang(ms: Any = None, settings: Any = None,
                         target_lang: str | None = None) -> str:
    """Contract v2 §2.5: target language comes from the project, not a literal."""
    if target_lang:
        return languages.normalize_code(target_lang)
    for holder in (ms, settings):
        value = getattr(holder, "target_language", None) if holder is not None else None
        if value:
            return languages.normalize_code(str(value))
    return languages.DEFAULT_TARGET


def _system_prompt(target_lang: str = "zh-Hans") -> str:
    """Review system prompt with the target language injected dynamically."""
    tp = languages.target_profile(target_lang)
    head = (f"你是专业书籍的{tp['name_zh']}审校编辑。你会收到一本书若干段落的原文与当前译文。\n"
            f"Target output language: {tp['native_name']} ({tp['bcp47']})\n")
    return head + SYSTEM.split("\n", 1)[1]


def _prompt(book_id: str, units: list[Any], part: int, parts: int,
            glossary_text: str = "",
            prev_context: list[Any] | None = None,
            target_lang: str = "zh-Hans") -> str:
    tp = languages.target_profile(target_lang)
    lines = [f"以下为全书第 {part}/{parts} 批。请逐段审阅。",
             f"Target output language: {tp['native_name']} ({tp['bcp47']})"]
    if glossary_text:
        lines.append("【本批适用的全书锁定术语（只读参考；若译文未采用对应锁定译名请报告 term 问题）】\n"
                     + glossary_text)
    if prev_context:
        lines.append("<CONTEXT_ONLY>")
        for cu in prev_context[-2:]:
            lines.append(f"[上批末尾只读参考 {cu.unit_id}] 原文：{cu.source_plain()[:400]}｜译文：{cu.translation_plain()[:400]}")
        lines.append("</CONTEXT_ONLY>")
    for unit in units:
        multi_slot = sum(1 for s in getattr(unit, "slots", []) if not s.locked) > 1
        if multi_slot and getattr(unit, "translation", None):
            source = str(unit.source_marked() or "").strip()
            target = str(unit.translation or "").strip()
            lines.append(f'<UNIT id="{unit.unit_id}" markers="keep">')
        else:
            source = str(unit.source_plain() or "").strip()
            target = str(unit.translation_plain() or "").strip()
            lines.append(f'<UNIT id="{unit.unit_id}">')
        lines.append("原文：" + source)
        lines.append("译文：" + (target or "（无译文，请核对是否为漏译）"))
        lines.append("</UNIT>")
    lines.append("只输出规定的 JSON。")
    return "\n".join(lines)


_MANUAL_TYPES = {"logic", "contradiction", "reference", "negation"}


def _reliable(issue_type: str, replacement: str, confidence: str,
              target_lang: str = "zh-Hans") -> bool:
    """Clear, mechanical fixes may be auto-accepted; semantic judgement stays manual."""
    if not str(replacement or "").strip() or str(confidence or "") == "low":
        return False
    if issue_type in _MANUAL_TYPES:
        return False
    # Contract v2 §2.5: script gate follows the project's target language
    # instead of a hard-coded Han check.
    return bool(languages.detect_script_match(str(replacement), target_lang))


def _confidence(issue_type: str, replacement: str) -> str:
    if not replacement:
        return "low"
    if issue_type in ("typo", "omission", "term"):
        return "high"
    return "medium"


def _clean_issues(raw: Any, units_by_id: dict[str, Any]) -> list[dict[str, str]]:
    if isinstance(raw, dict):
        raw = raw.get("issues") or raw.get("items") or []
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for row in raw:
        if not isinstance(row, dict):
            continue
        unit_id = str(row.get("unit_id") or "").strip()
        issue_type = str(row.get("type") or "other").strip().lower()
        if issue_type not in _ISSUE_TYPES:
            issue_type = "other"
        severity = str(row.get("severity") or "medium").strip().lower()
        if severity not in _SEVERITIES:
            severity = "medium"
        confidence = str(row.get("confidence") or "").strip().lower()
        if confidence not in ("high", "medium", "low"):
            confidence = ""
        quote = str(row.get("quote") or "").strip()[:240]
        problem = str(row.get("problem") or "").strip()[:500]
        suggestion = str(row.get("suggestion") or "").strip()[:500]
        if not problem or (unit_id and unit_id not in units_by_id):
            continue
        key = (unit_id, problem, quote)
        if key in seen:
            continue
        seen.add(key)
        unit = units_by_id.get(unit_id)
        issue_id = hashlib.sha1(
            (unit_id + "|" + problem + "|" + quote).encode("utf-8")
        ).hexdigest()[:16]
        original = (str(unit.source_plain()) if unit else "")[:2000]
        translation = (str(unit.translation_plain()) if unit else "")[:4000]
        if (issue_type == "omission" and not translation
                and (not quote or "尚未翻译" in quote or "无译文" in quote)):
            quote = original[:1000]
        out.append({
            "id": issue_id,
            "unit_id": unit_id, "type": issue_type, "severity": severity,
            "quote": quote, "problem": problem, "suggestion": suggestion,
            "confidence": confidence or _confidence(
                issue_type, str(row.get("replacement") or "").strip()),
            "reliable": _reliable(
                issue_type, str(row.get("replacement") or "").strip(),
                confidence or _confidence(issue_type, str(row.get("replacement") or "").strip())),
            "replacement": str(row.get("replacement") or "").strip()[:4000],
            "original": original,
            "translation": translation,
            "resolved": False,
        })
    return out[:300]


def _save_review(book_id: str, result: dict[str, Any]) -> None:
    """Save worker progress without erasing concurrent issue resolutions."""
    with _REVIEW_LOCK:
        current = store.read_json(_path(book_id), {})
        old_issues = [x for x in (current.get("issues") or []) if isinstance(x, dict)]
        by_id = {str(x.get("id") or ""): x for x in old_issues}
        issues = result.get("issues") or []
        result_ids: set[str] = set()
        for issue in issues:
            iid = str(issue.get("id") or "")
            result_ids.add(iid)
            old = by_id.get(iid)
            if old and old.get("resolved") and not issue.get("resolved"):
                issue["resolved"] = True
                issue["resolved_by"] = old.get("resolved_by") or "manual"
                issue["resolved_at"] = old.get("resolved_at") or ""
        for old in old_issues:
            if old.get("resolved") and str(old.get("id") or "") not in result_ids:
                issues.append(old)
        store.save_json(_path(book_id), result)


def _work(book_id: str, event: threading.Event, resume: bool = False) -> None:
    started = time.monotonic()
    existing = store.read_json(_path(book_id), {})
    resumable = str(existing.get("state") or "") in (
        "paused", "interrupted", "failed", "cancelled")
    current_version = int(existing.get("chunk_version") or 0)
    if resume and (resumable or str(existing.get("state") or "") == "running"):
        result = dict(existing)
        resume_from = max(0, int(existing.get("done") or 0))
        issues = [dict(x) for x in (existing.get("issues") or []) if isinstance(x, dict)]
        result.update({"state": "running", "message": "继续审阅…"})
    else:
        result = {
            "state": "running", "done": 0, "total": 0, "message": "准备审阅…",
            "issues": [], "started_at": datetime.now().isoformat(timespec="seconds"),
            "chunk_version": 2,
            "chunk_cache": (dict(existing.get("chunk_cache"))
                            if isinstance(existing.get("chunk_cache"), dict) else {}),
        }
        resume_from = 0
        issues = []
    _save_review(book_id, result)
    try:
        from .pipeline import Pipeline

        pipe = Pipeline(book_id)
        units = [u for u in pipe.ms.visible_units()
                 if (u.source_plain() or "").strip()]
        legacy_chunks = resume and current_version != 2
        chunks = list(_chunks(
            units,
            max_chars=12000 if legacy_chunks else 30000,
            max_units=18 if legacy_chunks else 40,
        ))
        total = len(chunks)
        resume_from = min(resume_from, total)
        result["total"] = total
        result["done"] = resume_from
        result["issues"] = issues
        units_by_id = {str(u.unit_id): u for u in units}
        recorder = speed.Recorder()
        rec_lock = threading.Lock()
        chunk_cache: dict[str, list[dict[str, Any]]] = dict(
            existing.get("chunk_cache") or {}
        ) if isinstance(existing.get("chunk_cache"), dict) else {}
        result["chunk_cache"] = chunk_cache
        result["cache_hits"] = 0
        all_terms = list(getattr(pipe, "items", []) or [])
        src_lang = getattr(pipe.ms, "source_language", "en")
        _save_review(book_id, result)
        def review_one(index: int):
            chunk = chunks[index - 1]
            prev_ctx = chunks[index - 2][-2:] if index >= 2 else None
            joined_src = "\n".join(u.source_plain() for u in chunk)
            rel_terms = glossary.relevant(all_terms, joined_src, src_lang) if all_terms else []
            g_text = glossary.format_for_prompt(rel_terms) if rel_terms else ""
            chash = _chunk_hash(chunk, g_text)
            with rec_lock:
                cached = chunk_cache.get(chash)
            if isinstance(cached, list):
                with rec_lock:
                    result["cache_hits"] = int(result.get("cache_hits") or 0) + 1
                return [dict(x) for x in cached if isinstance(x, dict)]
            req_started = time.monotonic()
            try:
                target_lang = _resolve_target_lang(ms=pipe.ms, settings=pipe.settings)
                reply = pipe.adapter.complete(
                    _system_prompt(target_lang),
                    _prompt(book_id, chunk, index, total,
                            glossary_text=g_text, prev_context=prev_ctx,
                            target_lang=target_lang),
                    "review",
                    timeout=150)
                with rec_lock:
                    recorder.add_request(reply)
                cleaned = _clean_issues(getattr(reply, "payload", None), units_by_id)
                with rec_lock:
                    chunk_cache[chash] = [dict(x) for x in cleaned]
                return cleaned
            except Exception as exc:
                with rec_lock:
                    recorder.add_failure("review", time.monotonic() - req_started, str(exc))
                raise

        for group_start in range(resume_from + 1, total + 1, 3):
            if event.is_set():
                result.update({"state": "paused", "done": group_start - 1,
                               "message": f"已暂停；完成 {group_start - 1}/{total} 批"})
                break
            group_end = min(total, group_start + 2)
            result.update({"done": group_start - 1,
                           "message": f"正在并行审阅 {group_start}-{group_end}/{total} 批…"})
            _save_review(book_id, result)
            group_issues: list[dict[str, str]] = []
            failed: tuple[int, Exception] | None = None
            with ThreadPoolExecutor(max_workers=group_end - group_start + 1) as pool:
                futures = {
                    pool.submit(review_one, index): index
                    for index in range(group_start, group_end + 1)
                }
                for future in as_completed(futures):
                    index = futures[future]
                    try:
                        group_issues.extend(future.result())
                    except Exception as exc:
                        failed = (index, exc)
            if failed is not None:
                index, exc = failed
                result.setdefault("errors", []).append(
                    f"第 {index} 批：{str(exc)[:180]}")
                result.update({"state": "paused", "done": group_start - 1,
                               "message": "网络或模型调用失败，审阅已暂停；可稍后继续。"})
                result["issues"] = issues
                _save_review(book_id, result)
                break
            seen = {str(x.get("id") or "") for x in issues}
            for issue in group_issues:
                if str(issue.get("id") or "") not in seen:
                    issues.append(issue)
                    seen.add(str(issue.get("id") or ""))
            result["done"] = group_end
            result["issues"] = issues
            _save_review(book_id, result)
            if event.is_set():
                result.update({"state": "paused", "done": group_end,
                               "message": f"已暂停；完成 {group_end}/{total} 批"})
                break

        else:
            if not event.is_set():
                result["state"] = "done"
                result["message"] = f"审阅完成：发现 {len(issues)} 条待核对问题"
        if result.get("state") == "running":
            result["state"] = "paused" if event.is_set() else "done"
        result["finished_at"] = datetime.now().isoformat(timespec="seconds")
        result["elapsed_sec"] = round(time.monotonic() - started, 1)
        result["issues"] = issues
        with rec_lock:
            result["speed"] = recorder.diagnostics(
                time.monotonic() - started, config={"concurrency": 3})
        _save_review(book_id, result)
    except Exception as exc:
        result.update({"state": "failed", "message": str(exc)[:500],
                       "finished_at": datetime.now().isoformat(timespec="seconds")})
        _save_review(book_id, result)
    finally:
        with _LOCK:
            _RUNNING.pop(book_id, None)


_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def _write_plain_translation(unit: Any, text: str) -> None:
    """Write readable or marker-annotated text into the unit's marker format.

    Preserves multi-slot structure (unit.downgraded = False) whenever:
    1. ``text`` already carries valid ``⟦index⟧`` markers for the unit, OR
    2. ``unit`` has multiple unlocked slots and we proportionally distribute
       ``text`` across unlocked slots based on existing segment/source lengths.
    """
    raw = str(text or "").strip()
    if raw and rules.validate_markers(unit, raw):
        matches = list(MARKER_RE.finditer(raw))
        seg_map: dict[int, str] = {}
        for i, m in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(raw)
            seg_map[int(m.group(1))] = raw[m.end():end]
        parts_marked: list[str] = []
        for slot in unit.slots:
            body = slot.original if slot.locked else seg_map.get(slot.index, "")
            parts_marked.append(f"⟦{slot.index}⟧{body}")
        unit.translation = "".join(parts_marked)
        unit.downgraded = False
        unit.status = "translated"
        return

    clean = re.sub(r"⟦\s*\d+\s*⟧", "", raw).strip()
    if not clean:
        raise ValueError("修改内容不能为空")
    unlocked = [s for s in unit.slots if not s.locked]
    if len(unlocked) <= 1:
        parts: list[str] = []
        first = True
        for slot in unit.slots:
            if slot.locked:
                body = slot.original
            elif first:
                body = clean
                first = False
            else:
                body = ""
            parts.append(f"⟦{slot.index}⟧{body}")
        unit.translation = "".join(parts)
        unit.downgraded = False
        unit.status = "translated"
        return

    # Footnote-aware step before any proportional split: if the replacement
    # still carries the footnote labels inline, map each chunk back onto its
    # exact slot instead of guessing by character count.
    aligned, ok = footnotes.align_text_by_footnote_anchors(unit, clean)
    if ok:
        unit.translation = aligned
        unit.downgraded = False
        unit.status = "translated"
        return

    # Multi-slot unit without explicit markers in replacement: distribute
    # proportionally across unlocked slots so inline structure never collapses.
    old_segs = unit.translation_segments()
    weights = [max(1, len(str(old_segs.get(s.index) or s.original or "").strip()))
               for s in unlocked]
    total_w = sum(weights)
    allocated: dict[int, str] = {}
    cursor = 0
    n_chars = len(clean)
    cum_w = 0
    for idx, (slot, w) in enumerate(zip(unlocked, weights)):
        if idx == len(unlocked) - 1:
            allocated[slot.index] = clean[cursor:]
        else:
            cum_w += w
            target_pos = min(n_chars, max(cursor, round(n_chars * cum_w / total_w)))
            allocated[slot.index] = clean[cursor:target_pos]
            cursor = target_pos
    unit.translation = "".join(
        f"⟦{s.index}⟧{s.original if s.locked else allocated.get(s.index, '')}"
        for s in unit.slots
    )
    unit.downgraded = False
    unit.status = "translated"


def unit_text(book_id: str, unit_id: str) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise ValueError("项目不存在")
    ms = store.load_manuscript(book_id)
    unit = ms.unit(str(unit_id or ""))
    if unit is None:
        raise ValueError("找不到对应段落")
    return {
        "unit_id": unit.unit_id,
        "kind": unit.kind,
        "chapter": unit.chapter,
        "source": unit.source_plain(),
        "translation": unit.translation_plain(),
    }


def apply_issue(book_id: str, issue_id: str, text: str,
                mode: str = "manual", snapshot: bool = True) -> dict[str, Any]:
    """Apply a human-approved replacement to one reviewed unit."""
    replacement = str(text or "").strip()
    if not store.p_manuscript(book_id).exists():
        raise ValueError("项目不存在")
    data = public(book_id)
    issues = list(data.get("issues") or [])
    issue = next((x for x in issues if str(x.get("id") or "") == str(issue_id)), None)
    if issue is None:
        raise ValueError("审阅问题不存在或已过期")
    if issue.get("resolved"):
        return {"ok": True, "issue": issue, "note": "该问题已处理"}
    unit_id = str(issue.get("unit_id") or "")
    ms = None
    unit = None
    snapshotted = False
    if not replacement:
        # Old review records did not include a full replacement. Ask the same
        # model to implement its suggestion for this unit, then apply it.
        from .pipeline import Pipeline

        pipe = Pipeline(book_id)
        ms = pipe.ms
        unit = ms.unit(unit_id) if unit_id else None
        if unit is None:
            raise ValueError("找不到对应段落")
        if snapshot:
            store.snapshot(ms, f"AI review {mode}: {issue_id}")
        snapshotted = True
        instruction = (
            "请根据以下审阅问题直接重译这一段，只输出修改后的完整中文译文，"
            "不要解释，不要加引号。\n问题：" + str(issue.get("problem") or "") +
            "\n建议：" + str(issue.get("suggestion") or "")
        )
        replacement = str(pipe.translate_unit(unit, instruction) or "").strip()
        if not replacement:
            raise ValueError("AI 没有给出可用的替换译文，请使用人工修改")
        issue["replacement"] = replacement
    if mode == "adopt":
        # Contract v2 §2.5: no hard-coded Han gate. Accept any script that
        # matches the project's target language; unknown custom scripts pass.
        # Load manuscript/settings first so the real target_language is used
        # instead of silently falling back to the default ("zh-Hans").
        if ms is None:
            ms = store.load_manuscript(book_id)
        if unit is None:
            unit = ms.unit(unit_id) if unit_id else None
            if unit is None:
                raise ValueError("找不到对应段落")
        settings = None
        try:
            settings = store.load_settings(book_id)
        except Exception:
            settings = None
        _tgt = _resolve_target_lang(ms, settings)
        _src_text = str(unit.source_plain() or "").strip() if unit is not None else ""
        if not replacement:
            raise ValueError("AI 返回的替换译文为空，已拒绝写入；请重试或使用人工修改")
        if not languages.detect_script_match(replacement, _tgt):
            raise ValueError("AI 返回的替换译文与目标语言不符，已拒绝写入；请重试或使用人工修改")
        if _src_text and replacement == _src_text and len(replacement) > 20:
            raise ValueError("AI 返回的替换译文与原文相同，已拒绝写入；请重试或使用人工修改")
    if ms is None:
        ms = store.load_manuscript(book_id)
        unit = ms.unit(unit_id) if unit_id else None
        if unit is None:
            raise ValueError("找不到对应段落")
    if snapshot and not snapshotted:
        store.snapshot(ms, f"AI review {mode}: {issue_id}")
    _write_plain_translation(unit, replacement)
    store.save_manuscript(ms)
    issue.update({"resolved": True, "resolved_by": mode,
                  "resolved_at": datetime.now().isoformat(timespec="seconds")})
    data["issues"] = issues
    with _REVIEW_LOCK:
        store.save_json(_path(book_id), data)
    return {"ok": True, "issue": issue, "unit_id": unit_id,
            "translation": unit.translation_plain()}


def apply_issue_batch(book_id: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    """Apply many pre-approved replacements with a single manuscript load/save.

    The one-click "auto accept reliable suggestions" flow used to call
    :func:`apply_issue` once per issue, which re-parsed and re-serialised the
    entire manuscript every time (O(N × book size)). On mobile this cost several
    seconds per item. This variant loads the manuscript and settings once,
    applies every replacement in memory, then saves once.
    """
    if not store.p_manuscript(book_id).exists():
        raise ValueError("项目不存在")
    ms = store.load_manuscript(book_id)
    try:
        settings = store.load_settings(book_id)
    except Exception:
        settings = None
    _tgt = _resolve_target_lang(ms, settings)

    data = store.read_json(_path(book_id), {})
    if not isinstance(data, dict):
        data = {}
    issues = list(data.get("issues") or [])
    by_id = {str(x.get("id") or ""): x for x in issues if isinstance(x, dict)}

    applied: list[str] = []
    failed: list[dict[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        issue_id = str(item.get("issue_id") or "")
        issue = by_id.get(issue_id)
        if issue is None:
            failed.append({"issue_id": issue_id, "error": "审阅问题不存在或已过期"})
            continue
        if issue.get("resolved"):
            continue
        unit_id = str(issue.get("unit_id") or "")
        unit = ms.unit(unit_id) if unit_id else None
        if unit is None:
            failed.append({"issue_id": issue_id, "error": "找不到对应段落"})
            continue
        replacement = str(item.get("text") or "").strip()
        if not replacement:
            # Reliable issues always carry a replacement. Do not pay for an LLM
            # round-trip here; surface it so the caller can use manual edit.
            failed.append({"issue_id": issue_id, "error": "缺少替换译文，请使用人工修改"})
            continue
        mode = str(item.get("mode") or "adopt")
        if mode == "adopt":
            _src_text = str(unit.source_plain() or "").strip()
            if not languages.detect_script_match(replacement, _tgt):
                failed.append({"issue_id": issue_id, "error": "替换译文与目标语言不符"})
                continue
            if _src_text and replacement == _src_text and len(replacement) > 20:
                failed.append({"issue_id": issue_id, "error": "替换译文与原文相同"})
                continue
        try:
            _write_plain_translation(unit, replacement)
        except ValueError as exc:
            failed.append({"issue_id": issue_id, "error": str(exc)})
            continue
        issue["replacement"] = replacement
        issue.update({"resolved": True, "resolved_by": mode,
                      "resolved_at": datetime.now().isoformat(timespec="seconds")})
        applied.append(issue_id)

    if applied:
        store.save_manuscript(ms)
        data["issues"] = issues
        with _REVIEW_LOCK:
            store.save_json(_path(book_id), data)

    return {"ok": True, "applied": len(applied), "failed": failed,
            "applied_ids": applied}


def snapshot_batch(book_id: str) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise ValueError("项目不存在")
    ms = store.load_manuscript(book_id)
    store.snapshot(ms, "AI review batch adopt")
    return {"ok": True}


def _begin(book_id: str, resume: bool) -> dict[str, Any]:
    if not store.p_manuscript(book_id).exists():
        raise ValueError("项目不存在")
    with _LOCK:
        if book_id in _RUNNING:
            return public(book_id)
        current = public(book_id)
        if resume and str(current.get("state") or "") not in (
                "paused", "interrupted", "failed", "cancelled"):
            resume = False
        if resume:
            current.update({"state": "running", "message": "继续审阅…",
                            "running": True})
            store.save_json(_path(book_id), current)
        else:
            raw_existing = store.read_json(_path(book_id), {})
            prev_cache = (raw_existing.get("chunk_cache")
                          if isinstance(raw_existing, dict)
                          and isinstance(raw_existing.get("chunk_cache"), dict) else {})
            store.save_json(_path(book_id), {
                "state": "running", "done": 0, "total": 0, "message": "准备审阅…",
                "issues": [], "started_at": datetime.now().isoformat(timespec="seconds"),
                "chunk_version": 2,
                "chunk_cache": prev_cache,
            })
        event = threading.Event()
        _RUNNING[book_id] = event
    threading.Thread(target=_work, args=(book_id, event, resume), daemon=True,
                     name=f"ai-review-{book_id}").start()
    return public(book_id)


def start(book_id: str) -> dict[str, Any]:
    return _begin(book_id, False)


def resume(book_id: str) -> dict[str, Any]:
    return _begin(book_id, True)


def pause(book_id: str) -> dict[str, Any]:
    with _LOCK:
        event = _RUNNING.get(book_id)
        if event:
            event.set()
    return public(book_id)


def cancel(book_id: str) -> dict[str, Any]:
    # Backward-compatible alias; the UI now calls this “pause”.
    return pause(book_id)


def terminate(book_id: str) -> dict[str, Any]:
    with _LOCK:
        if book_id in _RUNNING:
            raise ValueError("审阅正在运行，请先暂停后再彻底终止")
        with _REVIEW_LOCK:
            store.save_json(_path(book_id), {
                "state": "idle", "done": 0, "total": 0, "message": "",
                "issues": [], "started_at": "", "finished_at": "",
            })
    return public(book_id)
