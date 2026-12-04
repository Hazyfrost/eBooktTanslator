"""Local token-usage ledger and cost/time series.

Every model request appends one small JSONL event with its token counts and the
prices active at that moment. The ledger feeds the status bar, the usage chart
and the cost cards without changing the manuscript usage totals.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import config, store

LEDGER = config.DATA_DIR / "usage_events.jsonl"
SEED_MARKER = config.DATA_DIR / "usage_seeded.json"
_LOCK = threading.RLock()
_CACHE: list[dict[str, Any]] = []
_CACHE_STAMP: tuple[int, int] = (-1, -1)


def _now() -> datetime:
    return datetime.now().astimezone()


def _stamp() -> tuple[int, int]:
    try:
        st = LEDGER.stat()
        return st.st_mtime_ns, st.st_size
    except OSError:
        return -1, -1


def _events() -> list[dict[str, Any]]:
    global _CACHE, _CACHE_STAMP
    stamp = _stamp()
    with _LOCK:
        if stamp != _CACHE_STAMP:
            rows: list[dict[str, Any]] = []
            try:
                with LEDGER.open("r", encoding="utf-8") as fh:
                    for line in fh:
                        try:
                            row = json.loads(line)
                        except ValueError:
                            continue
                        if isinstance(row, dict) and row.get("ts"):
                            rows.append(row)
            except OSError:
                rows = []
            _CACHE, _CACHE_STAMP = rows, stamp
        return list(_CACHE)


def ensure_seed() -> None:
    """One-time baseline from existing project usage totals.

    Without this the status bar/chart would start at zero even though old
    projects already spent tokens. The baseline event keeps its manuscript
    mtime so it is included in totals but not in recent rate windows.
    """
    if SEED_MARKER.exists():
        return
    with _LOCK:
        if SEED_MARKER.exists():
            return
        try:
            if LEDGER.exists() and LEDGER.stat().st_size > 0:
                store.save_json(SEED_MARKER, {"seeded": False, "reason": "ledger exists"})
                return
            projects = config.DATA_DIR / "projects"
            for path in sorted(projects.glob("*/manuscript.json")):
                data = store.read_json(path, {})
                u = data.get("usage") if isinstance(data, dict) else {}
                if not isinstance(u, dict):
                    continue
                tin = int(u.get("tokens_in", 0) or 0)
                tout = int(u.get("tokens_out", 0) or 0)
                if tin + tout <= 0:
                    continue
                settings = store.read_json(path.parent / "settings.json", {})
                model = str((settings or {}).get("model") or "既往用量")
                try:
                    ts = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
                except OSError:
                    ts = _now()
                row = {"ts": ts.isoformat(timespec="seconds"), "model": model,
                       "purpose": "legacy", "book_id": path.parent.name,
                       "tokens_in": tin, "tokens_out": tout,
                       "tokens_total": tin + tout,
                       "cost_usd": float(u.get("cost_usd", 0) or 0),
                       "legacy": True}
                with LEDGER.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            store.save_json(SEED_MARKER, {"seeded": True, "at": _now().isoformat()})
        except OSError:
            return
        global _CACHE_STAMP
        _CACHE_STAMP = (-1, -1)


def _prices() -> tuple[float, float]:
    from . import connections
    try:
        e = connections.effective()
        return float(e["price_in"]), float(e["price_out"])
    except Exception:
        return float(config.PRICE_IN_PER_1K), float(config.PRICE_OUT_PER_1K)


def record(tokens_in: int, tokens_out: int, model: str = "",
           purpose: str = "translate", book_id: str = "") -> dict[str, Any] | None:
    ensure_seed()
    if str(model or "").lower() == "mock":
        return None
    tin, tout = int(tokens_in or 0), int(tokens_out or 0)
    if tin <= 0 and tout <= 0:
        return None
    pin, pout = _prices()
    cost = (tin / 1000.0) * pin + (tout / 1000.0) * pout
    row = {"ts": _now().isoformat(timespec="seconds"),
           "model": str(model or "未标注模型"),
           "purpose": str(purpose or ""), "book_id": str(book_id or ""),
           "tokens_in": tin, "tokens_out": tout,
           "tokens_total": tin + tout, "cost_usd": round(cost, 8),
           "price_in": pin, "price_out": pout}
    with _LOCK:
        try:
            LEDGER.parent.mkdir(parents=True, exist_ok=True)
            with LEDGER.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError:
            return row
        global _CACHE_STAMP
        _CACHE_STAMP = (-1, -1)
    return row


def _parse_ts(raw: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(raw))
    except (TypeError, ValueError):
        return None


def summary() -> dict[str, Any]:
    ensure_seed()
    events = _events()
    now = _now()
    windows = {
        "hour": now - timedelta(hours=1),
        "day": now - timedelta(days=1),
        "month": now - timedelta(days=30),
    }
    totals = {key: {"tokens": 0, "cost_usd": 0.0, "requests": 0} for key in windows}
    total_tokens = 0
    total_cost = 0.0
    by_model: dict[str, dict[str, Any]] = {}
    for row in events:
        ts = _parse_ts(row.get("ts"))
        if ts is None:
            continue
        tokens = int(row.get("tokens_total", 0) or 0)
        cost = float(row.get("cost_usd", 0) or 0)
        model = str(row.get("model") or "未标注模型")
        total_tokens += tokens
        total_cost += cost
        item = by_model.setdefault(model, {"tokens": 0, "cost_usd": 0.0, "requests": 0})
        item["tokens"] += tokens
        item["cost_usd"] += cost
        item["requests"] += 1
        for key, start in windows.items():
            if ts >= start:
                totals[key]["tokens"] += tokens
                totals[key]["cost_usd"] += cost
                totals[key]["requests"] += 1
    rate = 0
    five_min = now - timedelta(minutes=5)
    recent = [int(r.get("tokens_total", 0) or 0) for r in events
              if (_parse_ts(r.get("ts")) or now) >= five_min]
    if recent:
        rate = round(sum(recent) / 5.0, 1)
    for key in totals:
        totals[key]["cost_usd"] = round(totals[key]["cost_usd"], 6)
    return {"total_tokens": total_tokens, "total_cost_usd": round(total_cost, 6),
            "rate_tokens_per_min": rate,
            "windows": totals,
            "by_model": by_model,
            "events": len(events), "updated_at": now.isoformat(timespec="seconds")}


def series(interval: str = "hour", metric: str = "tokens") -> dict[str, Any]:
    ensure_seed()
    events = _events()
    now = _now()
    metric = metric if metric in ("tokens", "rate", "cost") else "tokens"
    interval = "day" if interval == "day" else "hour"
    count = 24 if interval == "hour" else 30
    step = timedelta(hours=1) if interval == "hour" else timedelta(days=1)
    if interval == "hour":
        end = now.replace(minute=0, second=0, microsecond=0)
        starts = [end - step * (count - 1 - i) for i in range(count)]
        labels = [x.strftime("%H:00") for x in starts]
        unit = "tok/分" if metric == "rate" else ("USD" if metric == "cost" else "tok")
        divisor = 60.0
    else:
        end = now.replace(hour=0, minute=0, second=0, microsecond=0)
        starts = [end - step * (count - 1 - i) for i in range(count)]
        labels = [x.strftime("%m-%d") for x in starts]
        unit = "tok/时" if metric == "rate" else ("USD" if metric == "cost" else "tok")
        divisor = 24.0
    buckets = [{ "tokens": 0, "cost_usd": 0.0 } for _ in starts]
    for row in events:
        ts = _parse_ts(row.get("ts"))
        if ts is None:
            continue
        for i, start in enumerate(starts):
            if start <= ts < start + step:
                buckets[i]["tokens"] += int(row.get("tokens_total", 0) or 0)
                buckets[i]["cost_usd"] += float(row.get("cost_usd", 0) or 0)
                break
    values: list[float] = []
    for b in buckets:
        if metric == "cost":
            values.append(round(b["cost_usd"], 6))
        elif metric == "rate":
            values.append(round(b["tokens"] / divisor, 2))
        else:
            values.append(b["tokens"])
    return {"interval": interval, "metric": metric, "labels": labels,
            "values": values, "unit": unit, "max": max(values or [0]),
            "summary": summary()}
