"""Translation speed diagnostics: where the time actually went.

The existing usage stats only show an averaged ETA. This recorder attributes
wall time to model requests, name lookups, book-level preparation and local
work, then produces a plain-language explanation plus concrete suggestions.
"""
from __future__ import annotations

import statistics
import time
from datetime import datetime
from typing import Any

from .schemas import DEFAULT_CONCURRENCY


class Recorder:
    def __init__(self) -> None:
        self.started = time.monotonic()
        self.units: list[dict[str, Any]] = []
        self.requests: list[dict[str, Any]] = []
        self.failures: list[dict[str, Any]] = []
        self.prep: dict[str, float] = {}
        self.name_stats: dict[str, Any] = {}

    def add_failure(self, purpose: str, sec: float, error: str) -> None:
        """Record a request that failed before returning a result.

        Without this, a run whose model calls all time out shows "0 requests"
        and every second looks like local processing, which is misleading —
        the phone UI reported a 457 s "local" bottleneck while it was really
        waiting on / failing model calls.
        """
        self.failures.append({
            "purpose": str(purpose or ""),
            "sec": round(max(0.0, float(sec or 0)), 3),
            "error": str(error or "")[:300],
        })

    def add_request(self, result: Any) -> None:
        self.requests.append({
            "purpose": str(getattr(result, "purpose", "") or ""),
            "sec": float(getattr(result, "elapsed_sec", 0) or 0),
            "attempts": int(getattr(result, "attempts", 1) or 1),
            "retry_wait_sec": float(getattr(result, "retry_wait_sec", 0) or 0),
            "rate_limited": bool(getattr(result, "rate_limited", False)),
            "network_error": bool(getattr(result, "network_error", False)),
            "timed_out": bool(getattr(result, "timed_out", False)),
            "http_status": int(getattr(result, "http_status", 0) or 0),
            "tokens_in": int(getattr(result, "tokens_in", 0) or 0),
            "tokens_out": int(getattr(result, "tokens_out", 0) or 0),
            "cached_tokens": int(getattr(result, "cached_tokens", 0) or 0),
            "model": str(getattr(result, "model", "") or ""),
        })

    def add_prep(self, label: str, sec: float) -> None:
        self.prep[label] = self.prep.get(label, 0.0) + max(0.0, sec)

    def add_unit(self, unit_id: str, wall: float, llm_sec: float,
                 chars: int = 0) -> None:
        self.units.append({
            "unit_id": unit_id, "sec": round(max(0.0, wall), 3),
            "llm_sec": round(max(0.0, llm_sec), 3),
            "local_sec": round(max(0.0, wall - llm_sec), 3),
            "chars": int(chars),
        })

    def diagnostics(self, elapsed: float, tokens_in: int = 0,
                    tokens_out: int = 0,
                    config: dict[str, Any] | None = None) -> dict[str, Any]:
        cfg = config or {}
        conc = max(1, int(cfg.get("concurrency", DEFAULT_CONCURRENCY) or DEFAULT_CONCURRENCY))
        llm_sec = sum(r["sec"] for r in self.requests)
        llm_units = sum(u["llm_sec"] for u in self.units)
        failed_sec = sum(f["sec"] for f in self.failures)
        failed_count = len(self.failures)
        # Book-level LLM calls (outline/terms/style) are not part of any unit.
        llm_book = max(0.0, llm_sec - llm_units)
        # With concurrency, per-unit wall times overlap; summing them would
        # over-report local work. Account local work against the whole run.
        name_sec = float(self.name_stats.get("sec", 0) or 0)
        local_units = max(0.0, elapsed - llm_sec - name_sec - failed_sec)
        book_purposes = ("analyze", "terms", "style", "outline_title",
                         "outline_extract", "outline_book")
        prep_sec = sum(r["sec"] for r in self.requests
                       if r["purpose"] in book_purposes)
        total = max(0.001, elapsed)

        breakdown = [
            {"key": "llm_units", "label": "逐段模型请求", "sec": round(llm_units, 2),
             "ratio": round(llm_units / total, 3),
             "count": sum(1 for r in self.requests if r["purpose"] in ("translate", "revise"))},
            {"key": "llm_book", "label": "书级准备的模型调用（大纲／术语表／风格）",
             "sec": round(max(0.0, llm_book), 2),
             "ratio": round(max(0.0, llm_book) / total, 3),
             "count": sum(1 for r in self.requests
                          if r["purpose"] in book_purposes)},
            {"key": "names", "label": "人名中文译名联网查询", "sec": round(name_sec, 2),
             "ratio": round(name_sec / total, 3),
             "count": int(self.name_stats.get("queried", 0) or 0)},
            {"key": "failures", "label": "失败的模型请求（网络／接口，未计入本地处理）",
             "sec": round(failed_sec, 2), "ratio": round(failed_sec / total, 3),
             "count": failed_count},
            {"key": "local", "label": "本地处理（上下文、括注、QA、写盘）",
             "sec": round(local_units, 2), "ratio": round(local_units / total, 3),
             "count": len(self.units)},
        ]

        waits = sum(r["retry_wait_sec"] for r in self.requests)
        retries = sum(max(0, r["attempts"] - 1) for r in self.requests)
        rate_limits = sum(1 for r in self.requests if r["rate_limited"])
        network_errors = sum(1 for r in self.requests if r["network_error"])
        timeouts = sum(1 for r in self.requests if r["timed_out"])
        http_429 = sum(1 for r in self.requests if r["http_status"] == 429)
        cached_tokens = sum(int(r.get("cached_tokens", 0) or 0) for r in self.requests)

        secs = [u["sec"] for u in self.units] or [0.0]
        req_secs = [r["sec"] for r in self.requests] or [0.0]
        slowest = sorted(self.units, key=lambda u: u["sec"], reverse=True)[:5]
        mock_only = bool(self.requests) and all(r["model"] == "mock" for r in self.requests)

        reasons: list[str] = []
        suggestions: list[str] = []
        if mock_only:
            reasons.append("当前为离线模拟：模型请求不联网、耗时接近 0；以下分解只反映本地处理开销，联网瓶颈需在真实调用后查看。")
        if self.requests:
            reasons.append(
                f"模型请求共 {len(self.requests)} 次，累计 {llm_sec:.1f} 秒，"
                f"平均 {statistics.mean(req_secs):.2f} 秒/次（最慢 {max(req_secs):.1f} 秒）。")
            if statistics.mean(req_secs) > 10 and conc < 8:
                suggestions.append(
                    f"单次模型请求平均 {statistics.mean(req_secs):.1f} 秒，当前并发 {conc}。"
                    "可在「速度与上下文」把并发从 " + str(conc) + " 调到 8；"
                    "遇到 429 会自动降档，通常能接近成倍缩短整书时间。")
        if retries or waits:
            reasons.append(f"发生 {retries} 次重试／退避，等待合计 {waits:.1f} 秒"
                           + (f"，其中 HTTP 429 限流 {http_429} 次" if http_429 else "") + "。")
            suggestions.append("限流或服务器重试会直接累加耗时：稍后点「继续」、换用不限流的模型，或在连接页检查代理链路。")
        if network_errors or timeouts:
            reasons.append(f"网络异常 {network_errors} 次、请求超时 {timeouts} 次。")
            suggestions.append("检查代理与 base_url 连通性；必要时在连接页调低单次超时，避免每次都等满超时时间。")
        if name_sec > 1.0:
            reasons.append(
                f"人名译名查询 {self.name_stats.get('queried', 0)} 个，耗时 {name_sec:.1f} 秒"
                f"（占 {name_sec / total * 100:.0f}%），命中 {self.name_stats.get('found', 0)} 个、"
                f"保留原文 {self.name_stats.get('keep_original', 0)} 个。")
            suggestions.append("结果已按书缓存，后续运行不会重复查；若不需要可在设置里关闭「联网查询人名中文译名」。")
        if prep_sec > 1.0:
            reasons.append(f"书级准备的模型调用耗时 {prep_sec:.1f} 秒。")
            suggestions.append("大纲与术语表只生成一次并缓存，重复运行会跳过；不必为此重译。")
        if slowest and slowest[0]["sec"] > 0:
            top = slowest[0]
            reasons.append(f"最慢单元 {top['unit_id']} 用了 {top['sec']:.1f} 秒，原文 {top['chars']} 字符。")
            if top["chars"] > 800:
                suggestions.append("超长单元会显著拉长单次请求；可考虑把该段拆成更小的翻译单元。")
        if self.units:
            reasons.append(f"共处理 {len(self.units)} 个单元，平均 {statistics.mean(secs):.2f} 秒/段，"
                           f"p95 {sorted(secs)[min(len(secs) - 1, int(len(secs) * 0.95))]:.2f} 秒/段。")
        if conc > 1:
            reasons.append(
                f"本轮并发 {conc}：同一时刻最多有 {conc} 个模型请求在进行，"
                "但译文仍严格按原书顺序提交。")
            if int(cfg.get("concurrency_drops", 0) or 0):
                reasons.append(
                    f"检测到限流，并发已自动降档 {cfg['concurrency_drops']} 次"
                    f"（本轮最终 {conc}）；降档不会丢弃已取回的译文。")
            suggestions.append("若仍频繁 429，可在「速度与上下文」里把并发调回 1，或换不限流的模型。")
        else:
            reasons.append("当前逐单元串行请求，同一时刻只有 1 个模型调用在进行；总耗时约等于各次请求之和。")
            suggestions.append("若模型本身响应慢，可换更快的模型；在设置里调高并发可让多个请求同时进行。")
        saved = int(cfg.get("pack_saved_requests", 0) or 0)
        if saved:
            reasons.append(f"短段合并打包省下 {saved} 次模型请求（{cfg.get('packed_units', 0)} 个短单元共享请求）。")
        if int(cfg.get("pack_fallbacks", 0) or 0):
            suggestions.append("有打包结果未通过标记校验而自动回退为逐段翻译；这是安全行为，不影响译文。")
        if not self.units and self.requests:
            reasons.append("本次没有逐段译文，耗时主要来自书级准备（大纲／术语表）。")
        if failed_count:
            last_error = str(self.failures[-1].get("error", ""))[:160]
            reasons.append(
                f"{failed_count} 次模型请求失败／超时，累计 {failed_sec:.1f} 秒"
                f"（这部分不是本地处理）。最近错误：{last_error}")
            suggestions.append(
                "先检查网络、代理和「连接与模型」里的 base_url／密钥；"
                "连续失败会自动暂停任务，避免空跑整本书。")
        if not self.requests and not failed_count:
            reasons.append("本次没有发出模型请求（可能是离线模拟或所有单元已锁定）。")

        # Human-readable primary cause, highest-signal first.
        if mock_only:
            bottleneck = "离线模拟（无真实网络耗时）"
        elif rate_limits or waits > 1.0:
            bottleneck = "限流／重试退避"
        elif failed_count and failed_sec / total > 0.3:
            bottleneck = "模型请求失败／超时（不是本地处理）"
        elif network_errors or timeouts:
            bottleneck = "网络异常或超时"
        elif name_sec / total > 0.25:
            bottleneck = "人名译名联网查询"
        elif prep_sec / total > 0.35 and not self.units:
            bottleneck = "书级准备（大纲／术语表）"
        elif llm_sec / total > 0.7 and statistics.mean(req_secs) > 2.0:
            bottleneck = ("模型单次响应慢（并发仍在累加）" if conc > 1
                          else "模型单次响应慢（串行累加）")
        elif self.units and max(secs) > max(1.0, statistics.mean(secs) * 4):
            bottleneck = "个别超长单元"
        elif not self.requests:
            bottleneck = ("模型请求失败（不是本地处理）" if failed_count
                          else "本地处理（无模型请求）")
        else:
            bottleneck = "单元数量多，逐段串行"

        return {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "elapsed_sec": round(elapsed, 2),
            "units": len(self.units),
            "requests": len(self.requests),
            "tokens_in": tokens_in, "tokens_out": tokens_out,
            "avg_sec_per_unit": round(elapsed / max(1, len(self.units)), 3),
            "p95_sec_per_unit": round(sorted(secs)[min(len(secs) - 1,
                                                        int(len(secs) * 0.95))], 3),
            "avg_sec_per_request": round(statistics.mean(req_secs), 3),
            "slowest_request_sec": round(max(req_secs), 3),
            "breakdown": breakdown,
            "retries": retries, "retry_wait_sec": round(waits, 2),
            "rate_limits": rate_limits, "http_429": http_429,
            "cached_tokens": cached_tokens,
            "network_errors": network_errors, "timeouts": timeouts,
            "failed_requests": failed_count, "failed_sec": round(failed_sec, 2),
            "last_failure": (self.failures[-1]["error"] if self.failures else ""),
            "name_lookup": self.name_stats,
            "slowest_units": slowest,
            "bottleneck": bottleneck,
            "reasons": reasons,
            "suggestions": suggestions[:6],
            "concurrency": conc,
            "concurrency_configured": int(cfg.get("concurrency_configured", conc) or conc),
            "concurrency_drops": int(cfg.get("concurrency_drops", 0) or 0),
            "concurrency_recoveries": int(cfg.get("concurrency_recoveries", 0) or 0),
            "packed_units": int(cfg.get("packed_units", 0) or 0),
            "pack_saved_requests": int(cfg.get("pack_saved_requests", 0) or 0),
            "pack_fallbacks": int(cfg.get("pack_fallbacks", 0) or 0),
            "preparation": cfg.get("preparation") or {},
        }
