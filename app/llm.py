"""Model adapter: OpenAI-compatible chat completions, vision input, offline stub.

The adapter only knows about text / image in and structured JSON out. Translation
rules, glossary, context, connection settings and accounting live outside it, so
a new gateway only changes app/connections.py, never the manuscript pipeline.
"""
from __future__ import annotations

import base64
import json
import random
import re
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from . import connections, languages
from .integrity import (
    LLMError,
    ContentPolicyError,
    LengthTruncatedError,
    TransientAPIError,
    EmptyOutputError,
    IntegrityViolationError,
    extract_finish_reasons,
    is_content_policy_http_error,
    classify_completion_outcome,
    strip_thinking,
    StreamFrameBuffer,
)


class LLMCapacityError(LLMError):
    """Capacity failure: context length / prompt too long / token budget.

    Callers treat this as a capacity signal (bisect + shrink the batch) rather
    than a transient error. Still caught by ``except LLMError``.
    """

    pass


class LLMTimeoutError(LLMError):
    """Request timed out (single-shot; not retried inline)."""

    pass


class LLMNetworkError(LLMError):
    """Transport-level network failure (connection reset, DNS, etc.)."""

    pass


class LLMQuotaError(LLMError):
    """Quota exhausted or rate limiting persisted long enough to stop the run.

    The already translated units are kept, so the task can simply be resumed.
    """

    def __init__(self, message: str, kind: str = "quota"):
        super().__init__(message)
        self.kind = kind  # "quota" | "rate_limit"


class LLMCancelled(LLMError):
    """Cooperative cancellation requested while waiting / retrying."""

    pass


@dataclass
class LLMResult:
    payload: dict[str, Any]
    raw: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    cached_tokens: int = 0
    model: str = ""
    purpose: str = ""
    payload_extra: dict[str, Any] = field(default_factory=dict)
    # Speed diagnostics: one row per HTTP round-trip, including retries.
    elapsed_sec: float = 0.0
    attempts: int = 1
    retry_wait_sec: float = 0.0
    rate_limited: bool = False
    network_error: bool = False
    timed_out: bool = False
    http_status: int = 0
    # "stop" | "length" | "content_filter" | "" -- callers reject "length".
    finish_reason: str = ""
    native_finish_reason: str = ""


class Adapter(Protocol):
    name: str

    def complete(self, system: str, user: str, purpose: str,
                 timeout: float | None = None,
                 max_tokens: int | None = None) -> LLMResult: ...

    def complete_vision(self, system: str, user: str, image: bytes,
                        mime: str, purpose: str) -> LLMResult: ...


def _parse_json(raw: str) -> dict[str, Any]:
    try:
        value = json.loads(raw)
        if isinstance(value, dict):
            return value
    except (json.JSONDecodeError, TypeError):
        pass
    m = re.search(r"\{.*\}", raw or "", re.S)
    if m:
        try:
            value = json.loads(m.group(0))
            if isinstance(value, dict):
                return value
        except json.JSONDecodeError:
            pass
    raise LLMError(f"模型没有返回 JSON 对象：{(raw or '')[:200]!r}")


def _friendly(status: int, text: str, model: str) -> str:
    snippet = (text or "")[:240]
    hints = {
        400: "请求被拒绝（模型名、参数或该网关不支持 response_format 等字段）。",
        401: "API key 无效或没有权限。",
        402: "账户余额或额度不足，请充值或更换模型后继续。",
        403: "该模型/端点对当前账户不可用。",
        404: "端点或模型不存在：请检查 base_url 与模型名（OpenRouter 需形如 openai/gpt-4o-mini）。",
        408: "请求超时。",
        429: "请求被限流或配额不足，稍后会自动重试。",
    }
    prefix = hints.get(status, "服务端错误。")
    if "model" in snippet.lower() and ("not found" in snippet.lower() or "does not exist" in snippet.lower()):
        prefix = f"模型 {model} 不存在或当前账户不可用，请在「连接与模型」里重新选择。"
    return f"HTTP {status}：{prefix} 原始信息：{snippet}"


# Capacity-failure markers in a 400 body: context length / prompt too long.
_CAPACITY_MARKERS = (
    "context_length",
    "maximum context length",
    "prompt is too long",
    "too many tokens",
    "reduce the length of the messages",
)

# Vague-400 downgrade order: strip these optional params one at a time.
_DEGRADE_ORDER = ("thinking", "reasoning", "max_tokens", "response_format")


class OpenAIAdapter:
    """Chat Completions endpoint; works with OpenAI, OpenRouter and compatible gateways."""

    name = "openai-compatible"

    # Set by the orchestration layer for the duration of a task. Both adapters
    # expose these attributes so the pipeline never needs to branch on type.
    notice: Any = None      # Callable[[dict], None] | None
    cancel: Any = None      # Callable[[], bool] | None

    def __init__(self, model: str = "", vision_model: str = "", conn: dict[str, Any] | None = None,
                 max_attempts: int = 5):
        self.e = conn or connections.effective()
        self.max_attempts = max(1, int(max_attempts or 3))
        self.model = model or self.e["model"]
        self.vision_model = vision_model or self.e["vision_model"] or self.model
        if (not self.e["api_key"]
                and not (self.e.get("provider") == "local"
                         or connections.is_local_url(self.e.get("base_url", "")))):
            raise LLMError("尚未配置 API key，请在「连接与模型」中填写，或开启离线模拟。")
        if not self.model:
            raise LLMError("尚未指定模型名。OpenRouter 等网关必须明确指定模型（例如 openai/gpt-4o-mini）。")
        # One keep-alive client per adapter (i.e. per translation run). Creating
        # a fresh client per paragraph meant a new TCP+TLS handshake every time.
        self._http: httpx.Client | None = None
        self._http_lock = threading.Lock()
        # Set by abort(): breaks an in-flight request from another thread so a
        # pause/cancel request does not wait for the model's full response.
        self._aborted = False
        # Per-request timing metadata must not be shared across concurrent
        # fetches, or one thread's retry/429 counters land in another's report.
        self._local = threading.local()
        # Adaptive concurrency reads this between batches. Every 429 -- even a
        # transient one that later succeeded -- counts as pressure.
        self._rate_limit_events = 0
        self._rate_lock = threading.Lock()
        self._cooldown_until = 0.0
        self._cooldown_lock = threading.Lock()
        # Adaptive 400 downgrade state: remembered for the whole run so that
        # every subsequent request skips parameters this model rejects.
        self._param_lock = threading.Lock()
        self._disabled_params: set[str] = set()
        self._prefer_max_completion_tokens: bool = False
        self._max_tokens_cap: int | None = None

    def _client(self) -> httpx.Client:
        """Thread-safe lazy client: httpx.Client is safe to share across calls."""
        if self._aborted:
            raise LLMCancelled("任务已取消")
        if self._http is None:
            with self._http_lock:
                if self._http is None:
                    self._http = httpx.Client(**connections.client_kwargs(self.e))
        return self._http

    def abort(self) -> None:
        """Interrupt an in-flight request now.

        Closing the shared client makes the blocked ``client.post`` in worker
        threads raise immediately; ``_post_inner`` turns that into
        LLMCancelled so the pipeline unwinds instead of waiting for the model
        to answer (which used to make 暂停/取消 appear stuck for tens of
        seconds).
        """
        self._aborted = True
        client = self._http
        self._http = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def reset(self) -> None:
        """Allow reuse after abort (a trial run reuses the cached Pipeline)."""
        self._aborted = False
        client = self._http
        self._http = None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _wait_cooldown(self) -> None:
        """One 429 parks all in-flight workers briefly, avoiding a retry storm."""
        while True:
            with self._cooldown_lock:
                wait = self._cooldown_until - time.monotonic()
            if wait <= 0:
                return
            self._sleep(min(wait, 5.0), "rate_limit")

    def _set_cooldown(self, seconds: float) -> None:
        with self._cooldown_lock:
            self._cooldown_until = max(
                self._cooldown_until, time.monotonic() + max(0.5, seconds * 0.8))

    def rate_limit_count(self) -> int:
        """Thread-safe count of HTTP 429 responses observed by this run."""
        with self._rate_lock:
            return self._rate_limit_events

    def _signal(self, kind: str, message: str, retry_in: float = 0) -> None:
        cb = getattr(self, "notice", None)
        if callable(cb):
            try:
                cb({"kind": kind, "message": message, "retry_in": retry_in})
            except Exception:
                pass  # a UI hint must never break a translation request

    @staticmethod
    def _quota_text(text: str) -> bool:
        low = (text or "").lower()
        return any(k in low for k in (
            "insufficient_quota", "insufficient quota", "insufficient credits",
            "out of credits", "quota exceeded", "billing", "payment required",
            "credit balance", "not enough credits", "balance is too low",
        ))

    def _sleep(self, seconds: float, label: str) -> None:
        """Interruptible wait: cancellation takes effect within ~0.1 s."""
        cb = getattr(self, "cancel", None)
        steps = max(1, int(seconds / 0.1))
        for _ in range(steps):
            if self._aborted:
                raise LLMCancelled("任务已取消")
            if callable(cb) and cb():
                raise LLMCancelled("任务已取消")
            time.sleep(min(0.1, seconds / steps))

    def _post(self, body: dict[str, Any], timeout: float | None = None) -> dict[str, Any]:
        """Time-boxed wrapper: record one row per request for speed diagnostics."""
        meta: dict[str, Any] = {
            "elapsed_sec": 0.0, "attempts": 1, "retry_wait_sec": 0.0,
            "rate_limited": False, "network_error": False,
            "timed_out": False, "http_status": 0,
        }
        self._local.last_meta = meta
        started = time.monotonic()
        try:
            return self._post_inner(body, meta, timeout)
        finally:
            meta["elapsed_sec"] = round(time.monotonic() - started, 3)
            self._local.last_meta = meta

    def _post_inner(self, body: dict[str, Any], meta: dict[str, Any],
                    timeout: float | None = None) -> dict[str, Any]:
        url = f"{self.e['base_url']}/chat/completions"
        headers = connections.extra_headers(self.e)
        last: Exception | None = None
        transient = (408, 429, 500, 502, 503, 504)
        stream = bool(body.get("stream"))
        # nullcontext keeps the original block structure while reusing one
        # pooled client, so retries and concurrency both share the connection.
        with nullcontext(self._client()) as client:
            # Bounded loop: transient retries consume ``max_attempts``; parameter
            # downgrades get an extra ``+4`` headroom so they never eat the
            # transient retry budget prematurely. Never loops infinitely.
            max_iter = self.max_attempts + 4
            attempt = 0
            while attempt < max_iter:
                meta["attempts"] = attempt + 1
                cb = getattr(self, "cancel", None)
                if self._aborted or (callable(cb) and cb()):
                    raise LLMCancelled("任务已取消")
                self._wait_cooldown()
                try:
                    kwargs: dict[str, Any] = {"headers": headers, "json": body}
                    if timeout:
                        kwargs["timeout"] = timeout
                    if stream:
                        return self._stream_request(client, url, kwargs, meta)
                    resp = client.post(url, **kwargs)
                except (httpx.HTTPError, RuntimeError) as exc:
                    # abort() closes the client under our feet; that is a
                    # cancellation, not a network failure worth reporting.
                    if self._aborted or (callable(cb) and cb()):
                        raise LLMCancelled("任务已取消") from exc
                    last = exc
                    meta["network_error"] = True
                    timed_out = (isinstance(exc, httpx.TimeoutException)
                                 or "timeout" in str(exc).lower())
                    if timed_out:
                        meta["timed_out"] = True
                    # Fire once and move on. A delayed response may still
                    # arrive; retrying here only risks duplicate billing and
                    # a retry storm on unstable mobile networks.
                    if timed_out:
                        raise LLMTimeoutError(
                            f"请求超时（只发送一次，不立即重试）：{exc}。"
                            "该段已跳过，稍后可继续未完成单元。") from exc
                    raise LLMNetworkError(
                        f"网络请求失败（只发送一次，不立即重试）：{exc}。"
                        "该段已跳过，稍后可继续未完成单元。") from exc
                status = resp.status_code
                meta["http_status"] = status
                if status == 429:
                    meta["rate_limited"] = True
                    with self._rate_lock:
                        self._rate_limit_events += 1
                if status == 408 or isinstance(last, httpx.TimeoutException):
                    meta["timed_out"] = True
                text = resp.text or ""
                low = text.lower()

                # --- Content-policy HTTP block (BEFORE any downgrade) ------
                if status in (400, 403, 451) and is_content_policy_http_error(status, text):
                    raise ContentPolicyError(
                        _friendly(status, text, body.get("model", "")),
                        http_status=status,
                        model=body.get("model", "") or self.model,
                        raw_detail=text,
                    )

                # --- HTTP 400 adaptive downgrade ---------------------------
                if status == 400:
                    # 1) Capacity failure: context length / prompt too long.
                    if any(m in low for m in _CAPACITY_MARKERS):
                        raise LLMCapacityError(
                            _friendly(status, text, body.get("model", "")))

                    # 2) max_tokens ceiling: clamp to the reported cap, retry.
                    if "max_tokens" in low or "max_completion_tokens" in low:
                        cap = None
                        m = re.search(r"\[\s*1\s*,\s*(\d+)\s*\]", text)
                        if not m:
                            m = re.search(r"<=\s*(\d+)", text)
                        if m:
                            try:
                                cap = int(m.group(1))
                            except (TypeError, ValueError):
                                cap = None
                        if cap is not None:
                            with self._param_lock:
                                self._max_tokens_cap = cap
                            key = ("max_completion_tokens"
                                   if "max_completion_tokens" in body
                                   else "max_tokens")
                            if key in body and int(body[key]) > cap:
                                body[key] = cap
                                continue
                        # 3) max_completion_tokens required: move value over.
                        if "max_completion_tokens" in low and "max_tokens" in body:
                            with self._param_lock:
                                self._prefer_max_completion_tokens = True
                            body["max_completion_tokens"] = body.pop("max_tokens")
                            attempt += 1
                            continue
                        # 4) max_tokens unsupported: strip and remember.
                        if "max_tokens" in body or "max_completion_tokens" in body:
                            with self._param_lock:
                                self._disabled_params.add("max_tokens")
                            body.pop("max_tokens", None)
                            body.pop("max_completion_tokens", None)
                            attempt += 1
                            continue

                    # 5) Targeted optional-param rejection (checked FIRST).
                    stripped = False
                    if "thinking" in low and "thinking" in body:
                        with self._param_lock:
                            self._disabled_params.add("thinking")
                        body.pop("thinking", None)
                        stripped = True
                    elif "reasoning" in low and "reasoning" in body:
                        with self._param_lock:
                            self._disabled_params.add("reasoning")
                        body.pop("reasoning", None)
                        stripped = True
                    elif (("response_format" in low
                           or "json_object" in low
                           or "structured" in low)
                          and "response_format" in body):
                        with self._param_lock:
                            self._disabled_params.add("response_format")
                        body.pop("response_format", None)
                        stripped = True
                    if stripped:
                        attempt += 1
                        continue

                    # 6) Vague 400: degrade in fixed order, one param per try.
                    degraded = False
                    for name in _DEGRADE_ORDER:
                        if name in body:
                            with self._param_lock:
                                self._disabled_params.add(name)
                            body.pop(name, None)
                            degraded = True
                            break
                    if degraded:
                        attempt += 1
                        continue

                # Hard quota / credit problems: do not burn retries, stop cleanly.
                if status == 402 or (status in (400, 403, 429) and self._quota_text(text)):
                    self._signal("quota", "账户额度或余额不足，任务已安全暂停；已完成的译文已保留，充值后可点「继续」。")
                    raise LLMQuotaError(
                        f"账户额度不足（HTTP {status}）：{text[:180] or '请检查余额/配额'}。"
                        "任务已安全暂停，已翻译内容不会丢失，处理后点「继续未完成的单元」即可。",
                        kind="quota")
                if status in transient and attempt + 1 < self.max_attempts:
                    # 429/5xx are transient: retried via backoff below.
                    if status == 429:
                        retry_after = 0.0
                        try:
                            retry_after = float(resp.headers.get("retry-after") or 0)
                        except (TypeError, ValueError):
                            pass
                        wait = max(1.5 * (2 ** min(attempt, 4)), retry_after)
                        wait += random.uniform(0.15, 0.85)
                        self._set_cooldown(wait)
                    else:
                        wait = 1.5 * (attempt + 1)
                    meta["retry_wait_sec"] += wait
                    kind = "rate_limit" if status == 429 else "server"
                    label = "请求被限流" if status == 429 else "服务端临时错误"
                    self._signal(kind, f"{label}（HTTP {status}），{wait:.1f} 秒后自动重试（{attempt + 1}/{self.max_attempts - 1}）…", wait)
                    self._sleep(wait, kind)
                    attempt += 1
                    continue
                if status == 429:
                    self._signal("rate_limit", "持续被限流，任务已安全暂停；稍后点「继续」即可接着翻译。")
                    raise LLMQuotaError(
                        "持续被限流（HTTP 429）：任务已安全暂停，已翻译内容不会丢失。"
                        "稍后点「继续未完成的单元」，或降低并发/更换模型。", kind="rate_limit")
                if status >= 400:
                    raise LLMError(_friendly(status, text, body.get("model", "")))
                try:
                    return resp.json()
                except ValueError as exc:
                    raise LLMError(f"端点返回的不是 JSON：{text[:200]}") from exc
        raise LLMError(f"网络请求失败：{last}")

    def _stream_request(self, client: httpx.Client, url: str,
                        kwargs: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
        """Consume an SSE stream via StreamFrameBuffer; return a synthetic
        response dict shaped like a non-streamed completion."""
        buf = StreamFrameBuffer()
        tokens_out = 0
        model_name = ""
        with client.stream("POST", url, **kwargs) as resp:
            status = resp.status_code
            meta["http_status"] = status
            if status >= 400:
                text = resp.read().decode("utf-8", "replace")
                if status in (400, 403, 451) and is_content_policy_http_error(status, text):
                    raise ContentPolicyError(
                        _friendly(status, text, ""),
                        http_status=status,
                        model=self.model,
                        raw_detail=text,
                    )
                if status == 402 or self._quota_text(text):
                    raise LLMQuotaError(
                        f"账户额度不足（HTTP {status}）：{text[:180]}", kind="quota")
                if status == 429:
                    meta["rate_limited"] = True
                    with self._rate_lock:
                        self._rate_limit_events += 1
                    raise TransientAPIError(
                        f"HTTP 429 during stream: {text[:180]}", http_status=status)
                if status in (408, 500, 502, 503, 504):
                    raise TransientAPIError(
                        f"HTTP {status} during stream: {text[:180]}", http_status=status)
                raise LLMError(_friendly(status, text, self.model))
            for line in resp.iter_lines():
                if not line:
                    continue
                if line.startswith("data:"):
                    line = line[5:].strip()
                if not line or line == "[DONE]":
                    continue
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    continue
                model_name = chunk.get("model") or model_name
                usage = chunk.get("usage") or {}
                if usage.get("completion_tokens"):
                    tokens_out = int(usage["completion_tokens"])
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    piece = delta.get("content")
                    if isinstance(piece, list):
                        piece = "".join(str(p.get("text", "")) for p in piece
                                        if isinstance(p, dict))
                    fr = choice.get("finish_reason") or ""
                    nfr = choice.get("native_finish_reason") or ""
                    buf.feed(str(piece or ""), fr, nfr)
        text = buf.finalize(model=self.model, tokens_out=tokens_out)
        return {
            "model": model_name or self.model,
            "choices": [{
                "message": {"content": text},
                "finish_reason": "stop",
                "native_finish_reason": "",
            }],
            "usage": {"completion_tokens": tokens_out},
        }

    @staticmethod
    def _content(data: dict[str, Any]) -> str:
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError(f"响应缺少 choices[0].message.content：{str(data)[:200]}") from exc
        if isinstance(content, list):  # some gateways return content parts
            content = "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        # Never substitute reasoning_content for visible content: doing so
        # would leak hidden chain-of-thought into the translation.
        return str(content or "")

    @staticmethod
    def _needs_reasoning_retry(data: dict[str, Any]) -> bool:
        """True when a reasoning model spent the whole budget thinking.

        Some models return an empty visible content with ``reasoning_tokens``
        (or ``finish_reason == "length"``). Translating that as an empty unit
        would fail marker validation, so retry once with more room.
        """
        try:
            choice = (data.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            content = message.get("content")
            if isinstance(content, list):
                content = "".join(str(x.get("text", "")) for x in content
                                  if isinstance(x, dict))
            text = str(content or "").strip()
            usage = data.get("usage") or {}
            reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
            hidden = bool(message.get("reasoning")) or int(reasoning or 0) > 0
            return not text and (hidden or choice.get("finish_reason") == "length")
        except (AttributeError, TypeError, ValueError):
            return False

    def _reasoning_retry_body(self, body: dict[str, Any]) -> dict[str, Any]:
        retry = dict(body)
        current = int(retry.get("max_tokens") or 0)
        retry["max_tokens"] = max(4096, current * 2 if current else 0)
        if self.e.get("provider") == "openrouter":
            # OpenRouter exposes a reasoning effort knob; low keeps the hidden
            # reasoning short enough for a short translation unit.
            retry["reasoning"] = {"effort": "low"}
        return retry

    def _call(self, body: dict[str, Any], purpose: str,
              timeout: float | None = None,
              raw_response: bool = False) -> LLMResult:
        thinking_disabled = "thinking" in body
        attempt = 0
        while True:
            attempt += 1
            try:
                data = self._post(body, timeout=timeout)
            except TransientAPIError:
                if attempt >= self.max_attempts:
                    raise
                wait = 1.5 * attempt + random.uniform(0.15, 0.85)
                self._sleep(wait, "server")
                continue
            if (not thinking_disabled) and self._needs_reasoning_retry(data):
                retry = self._reasoning_retry_body(body)
                try:
                    second = self._post(retry, timeout=timeout)
                except LLMError:
                    second = None
                if second is not None and not self._needs_reasoning_retry(second):
                    data = second
            try:
                return self._result(data, purpose, raw_response=raw_response)
            except TransientAPIError:
                if attempt >= self.max_attempts:
                    raise
                wait = 1.5 * attempt + random.uniform(0.15, 0.85)
                self._sleep(wait, "server")
                continue

    def _result(self, data: dict[str, Any], purpose: str,
                raw_response: bool = False) -> LLMResult:
        raw = self._content(data)
        usage = data.get("usage", {}) or {}
        meta = getattr(self._local, "last_meta", {}) or {}
        details = usage.get("prompt_tokens_details") or {}
        cached = (details.get("cached_tokens") if isinstance(details, dict) else None)
        if cached is None:
            cached = (usage.get("cached_tokens") or usage.get("prompt_cache_hit_tokens") or 0)
        finish_reason, native_finish_reason = extract_finish_reasons(data)
        tokens_out = int(usage.get("completion_tokens", 0) or usage.get("output_tokens", 0) or 0)
        # Classify: raises ContentPolicyError / LengthTruncatedError /
        # TransientAPIError / EmptyOutputError as appropriate; returns
        # thinking-stripped content otherwise.
        cleaned = classify_completion_outcome(
            raw, finish_reason, native_finish_reason,
            model=data.get("model", self.model) or self.model,
            tokens_out=tokens_out,
        )
        raw = cleaned
        if raw_response:
            # Parse-bypass: never raise on invalid/truncated JSON; callers
            # inspect ``raw`` and ``finish_reason`` themselves.
            try:
                payload = _parse_json(raw)
            except LLMError:
                payload = {}
        else:
            payload = _parse_json(raw)
        return LLMResult(
            payload=payload, raw=raw,
            tokens_in=int(usage.get("prompt_tokens", 0) or usage.get("input_tokens", 0) or 0),
            tokens_out=tokens_out,
            cached_tokens=int(cached or 0),
            model=data.get("model", self.model), purpose=purpose,
            elapsed_sec=float(meta.get("elapsed_sec", 0) or 0),
            attempts=int(meta.get("attempts", 1) or 1),
            retry_wait_sec=float(meta.get("retry_wait_sec", 0) or 0),
            rate_limited=bool(meta.get("rate_limited", False)),
            network_error=bool(meta.get("network_error", False)),
            timed_out=bool(meta.get("timed_out", False)),
            http_status=int(meta.get("http_status", 0) or 0),
            finish_reason=finish_reason,
            native_finish_reason=native_finish_reason,
        )

    def complete(self, system: str, user: str, purpose: str = "translate",
                 timeout: float | None = None,
                 max_tokens: int | None = None,
                 use_json_object: bool = True,
                 disable_thinking: bool = True,
                 raw_response: bool = False,
                 stream: bool = False) -> LLMResult:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": 0.2,
        }
        if stream:
            body["stream"] = True
        with self._param_lock:
            if use_json_object and "response_format" not in self._disabled_params:
                body["response_format"] = {"type": "json_object"}
            if disable_thinking and "thinking" not in self._disabled_params:
                body["thinking"] = {"type": "disabled"}
            prefer_mct = self._prefer_max_completion_tokens
            cap = self._max_tokens_cap
        if max_tokens:
            value = max(64, int(max_tokens))
            if cap:
                value = min(value, cap)
            if prefer_mct:
                body["max_completion_tokens"] = value
            else:
                body["max_tokens"] = value
        return self._call(body, purpose, timeout=timeout, raw_response=raw_response)

    def complete_vision(self, system: str, user: str, image: bytes,
                        mime: str, purpose: str = "image") -> LLMResult:
        b64 = base64.b64encode(image).decode("ascii")
        body: dict[str, Any] = {
            "model": self.vision_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": [
                    {"type": "text", "text": user},
                    {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}},
                ]},
            ],
            "temperature": 0.1,
        }
        return self._call(body, purpose)

    def clone_with_model(self, model: str) -> "OpenAIAdapter":
        """Build a sibling adapter for a single fallback model.

        Reuses the same connection settings and retry budget so a per-unit
        fallback does not pay a fresh handshake or lose the retry policy.
        """
        clone = OpenAIAdapter(
            model=model,
            vision_model=self.vision_model,
            conn=self.e,
            max_attempts=self.max_attempts,
        )
        clone.notice = self.notice
        clone.cancel = self.cancel
        return clone


class MockAdapter:
    """Deterministic offline stub: preserves markers, never contacts the network."""

    name = "mock"
    notice: Any = None
    cancel: Any = None
    rate_limit_events = 0

    DEMO_TERMS = languages.demo_terms("en")

    def rate_limit_count(self) -> int:
        return 0

    def abort(self) -> None:
        return None

    def reset(self) -> None:
        return None

    def __init__(self, source_language: str = "en"):
        # Offline acceptance still has to exercise French/German glossaries and
        # terminology hits, so the stub's vocabulary follows the book language.
        self.source_language = languages.normalize_code(source_language)
        self.DEMO_TERMS = languages.demo_terms(self.source_language)

    def clone_with_model(self, model: str) -> "MockAdapter":
        clone = MockAdapter(self.source_language)
        clone.notice = self.notice
        clone.cancel = self.cancel
        return clone

    def _mock_translate(self, text: str) -> str:
        """Deterministic DEMO_TERMS replacement + marker suffixing."""
        out = text
        for en, zh in self.DEMO_TERMS.items():
            out = re.sub(re.escape(en), zh, out, flags=re.I)
        out = re.sub(r"(⟦\d+⟧)(?=[^\s⟦])", r"\1［模拟译文］", out)
        return out

    def _batch_json(self, user: str, purpose: str) -> LLMResult:
        """Deterministic <SOURCE_JSON> batch handling for offline acceptance."""
        matches = re.findall(r"<SOURCE_JSON>\s*(\{[\s\S]*?\})\s*</SOURCE_JSON>", user)
        out_dict: dict[str, str] = {}
        if matches:
            try:
                parsed = json.loads(matches[-1])
            except (json.JSONDecodeError, TypeError):
                parsed = None
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    text = str(v)
                    if not text:
                        out_dict[str(k)] = text
                        continue
                    if re.search(r"⟦\d+⟧", text):
                        out_dict[str(k)] = self._mock_translate(text)
                    else:
                        # No markers: still translate deterministically while
                        # preserving leading/trailing whitespace.
                        lead = text[:len(text) - len(text.lstrip())]
                        trail = text[len(text.rstrip()):]
                        core = text.strip()
                        out_dict[str(k)] = lead + self._mock_translate(core) + trail
        raw = json.dumps(out_dict, ensure_ascii=False)
        return LLMResult(
            payload=out_dict, raw=raw, finish_reason="stop",
            tokens_in=max(1, len(user) // 4),
            tokens_out=max(1, sum(len(x) for x in out_dict.values()) // 4),
            model="mock", purpose=purpose)

    def complete(self, system: str, user: str, purpose: str = "translate",
                 timeout: float | None = None, max_tokens: int | None = None,
                 use_json_object: bool = True, disable_thinking: bool = True,
                 raw_response: bool = False, stream: bool = False) -> LLMResult:
        if purpose == "batch_json" or "<SOURCE_JSON>" in user:
            return self._batch_json(user, purpose)
        source = ""
        m = re.search(r"<SOURCE_MARKED>\s*(.*?)\s*</SOURCE_MARKED>", user, re.S)
        if m:
            source = m.group(1)
        if purpose == "analyze":
            return LLMResult(payload={
                "summary": "（离线模拟）本章讨论方法、价值形式及其相关术语。",
                "concepts": list(self.DEMO_TERMS.keys()),
            }, model="mock", purpose=purpose)
        if purpose == "terms":
            # Stage-2 concordance: the caller filters these against the real
            # source text, so the offline table stays deterministic and every
            # rendering it proposes is one the mock translator actually emits.
            return LLMResult(payload={
                "terms": [{"source": k, "target": v, "note": ""}
                          for k, v in self.DEMO_TERMS.items()],
            }, model="mock", purpose=purpose,
                tokens_in=max(1, len(user) // 4), tokens_out=40)
        if purpose == "web_toc":
            # Web book index: classify links by their titles, deterministically.
            items = re.findall(r"<ITEM (\d+)>标题：(.*?)\n网址：(.*?)</ITEM \1>", user, re.S)
            out = []
            for idx, title, url in items:
                low = (title + " " + url).lower()
                if any(k in low for k in ("preface", "foreword", "introduction", "序", "前言", "导言")):
                    kind = "preface"
                elif any(k in low for k in ("appendix", "appendices", "bibliography", "附录", "后记")):
                    kind = "appendix"
                elif any(k in low for k in ("notes", "footnotes", "endnotes", "注释")):
                    kind = "notes"
                elif any(k in low for k in ("index", "索引")):
                    kind = "index"
                elif any(k in low for k in ("home", "search", "contact", "donate")):
                    kind = "other"
                else:
                    kind = "body"
                out.append({"i": int(idx), "kind": kind, "why": "离线模拟：标题关键词"})
            return LLMResult(payload={"items": out}, model="mock", purpose=purpose,
                             tokens_in=max(1, len(user) // 4), tokens_out=40)
        if purpose == "voice_filter":
            # Classify "is this the author speaking?" for front/back matter.
            # Offline stub: obvious production markers win, otherwise author.
            items = re.findall(r"<(?:BLOCK|P) (\d+)>(.*?)</(?:BLOCK|P) \1>", user, re.S)
            zh_bad = ("译者", "编者", "出版", "责任编辑", "版权", "图书在版编目", "校订")
            en_bad = ("translator", "editor", "publisher", "copyright",
                      "all rights reserved", "isbn", "edited by", "translated by")
            out = []
            for idx, text in items:
                low = text.lower()
                if any(k in text for k in zh_bad) or any(k in low for k in en_bad):
                    out.append({"i": int(idx), "voice": "translator", "why": "离线模拟：出版／译校标记"})
                else:
                    out.append({"i": int(idx), "voice": "author", "why": "离线模拟：默认作者正文"})
            return LLMResult(payload={"blocks": out}, model="mock", purpose=purpose,
                             tokens_in=max(1, len(user) // 4), tokens_out=40)
        if purpose == "category_style":
            return LLMResult(payload={
                "method": [
                    "（离线模拟）通用方法：术语统一、长句按中文逻辑拆分、注释与正文分清。",
                    "（离线模拟）保留原文的限定条件与因果，不把作者引文改写成自己的话。",
                ],
                "avoid": ["不把译者增补当作原作者风格", "不跨书照搬个别说法"],
            }, model="mock", purpose=purpose,
                tokens_in=max(1, len(user) // 4), tokens_out=40)
        if purpose == "pair_style":
            # Standalone template studio: report deterministic "learned" method
            # lines so the offline acceptance run exercises the same path.
            pairs = re.findall(r"<PAIR \d+>", user)
            return LLMResult(payload={
                "method": [
                    "（离线模拟）参考译本以短句承接原文信息，长句多按逻辑拆开。",
                    "（离线模拟）专名保留原文括注，术语中文译法前后一致。",
                    f"（离线模拟）本次比对 {len(pairs)} 对样本，删改段落不计入译法。",
                ],
                "avoid": ["不照抄参考译文的句子", "不把版本差异当作译法"],
                "terms": [],
            }, model="mock", purpose=purpose,
                tokens_in=max(1, len(user) // 4), tokens_out=60)
        if purpose == "lexicon":
            # The word-only dictionary step stays deterministic offline: only
            # a term the mock translator actually uses gets a rendering.
            word = ""
            m = re.search(r"<WORD>(.*?)</WORD>", user, re.S)
            if m:
                word = m.group(1).strip()
            target = self.DEMO_TERMS.get(word.lower(), "")
            return LLMResult(payload={"target": target,
                                      "note": "离线模拟词典结果，仅演示流程" if target else "离线模拟：未收录该词条",
                                      "confidence": "low" if target else "low"},
                             model="mock", purpose=purpose,
                             tokens_in=max(1, len(user) // 4), tokens_out=8)
        if purpose == "style":
            # Offline acceptance still exercises the reference-translation
            # learning path without pretending the stub understood the samples.
            return LLMResult(payload={
                "method": ["（离线模拟）以直译为主，保留原文的修饰链与信息顺序。",
                           "（离线模拟）术语采用稳定译法，括注克制。"],
                "avoid": ["不照抄参考译本词句"],
            }, model="mock", purpose=purpose,
                tokens_in=max(1, len(user) // 4), tokens_out=40)
        if purpose == "revise":
            return LLMResult(payload={"text": source, "terms_used": [], "note": "mock revision"},
                             model="mock", purpose=purpose, finish_reason="stop")
        text = self._mock_translate(source)
        return LLMResult(payload={"text": text, "terms_used": []},
                         raw="", tokens_in=max(1, len(user) // 4),
                         tokens_out=max(1, len(text) // 4),
                         model="mock", purpose=purpose, finish_reason="stop")

    def complete_vision(self, system: str, user: str, image: bytes,
                        mime: str, purpose: str = "image") -> LLMResult:
        context = ""
        m = re.search(r"<IMAGE_CONTEXT>\s*(.*?)\s*</IMAGE_CONTEXT>", user, re.S)
        if m:
            context = m.group(1).strip()
        original = context.splitlines()[0][:200] if context else "（离线模拟：未读取图片内容）"
        text = "【模拟译文】" + original
        for en, zh in self.DEMO_TERMS.items():
            text = re.sub(re.escape(en), zh, text, flags=re.I)
        return LLMResult(payload={
            "has_text": True, "original_text": original, "translation": text,
            "note": "离线模拟结果，不是 OCR；配置视觉模型后才会真正识别图片内文字。",
        }, raw="", tokens_in=max(1, len(user) // 4), tokens_out=max(1, len(text) // 4),
            model="mock", purpose=purpose)


def get_adapter(model: str = "", vision_model: str = "", conn: dict[str, Any] | None = None,
                source_language: str = "en") -> Adapter:
    if connections.is_mock():
        return MockAdapter(source_language)
    return OpenAIAdapter(model=model, vision_model=vision_model, conn=conn)


def cost_of(tokens_in: int, tokens_out: int) -> float:
    try:
        e = connections.effective()
        pin, pout = e["price_in"], e["price_out"]
    except Exception:
        from . import config
        pin, pout = config.PRICE_IN_PER_1K, config.PRICE_OUT_PER_1K
    return (tokens_in / 1000) * pin + (tokens_out / 1000) * pout
