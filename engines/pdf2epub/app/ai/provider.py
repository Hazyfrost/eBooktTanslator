"""统一 AI Provider（OpenAI 兼容接口 + Mock）。

- 只通过环境变量读取密钥；
- 记录 tokens / 成本 / 延迟；
- 对 429/5xx/超时做有限重试，其余错误立即抛出；
- Mock 用于无网络的端到端测试。
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

import httpx


class AIError(RuntimeError):
    pass


@dataclass
class AIResponse:
    text: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    latency_sec: float = 0.0
    raw: dict[str, Any] = field(default_factory=dict)
    requested_model: str = ""
    base_url: str = ""
    call_status: str = "ok"

    def to_dict(self) -> dict:
        return {"text": self.text, "model": self.model,
                "tokens_in": self.tokens_in, "tokens_out": self.tokens_out,
                "cost_usd": round(self.cost_usd, 6),
                "latency_sec": round(self.latency_sec, 3),
                "requested_model": self.requested_model or self.model,
                "base_url": self.base_url, "call_status": self.call_status}


def _mock_identity(system: str, user: str) -> str:
    """Return the paragraph unchanged, as a plain-text answer."""
    marker = "原文：\n"
    if marker in user:
        return user.split(marker, 1)[1]
    return user


class AIProvider(Protocol):
    name: str
    model: str

    def complete(self, system: str, user: str, *, model: str | None = None,
                 json_mode: bool = False) -> AIResponse: ...

    def close(self) -> None: ...


class MockProvider:
    """Deterministic provider for tests; default is identity (no changes)."""

    name = "mock"

    def __init__(self, responder: Callable[[str, str], str] | None = None,
                 model: str = "mock-model",
                 vision_responder: Callable[[str, str, str], str] | None = None) -> None:
        self.model = model
        self.responder = responder or _mock_identity
        self.vision_responder = vision_responder or (lambda system, user, image: user)
        self.calls: list[dict[str, str]] = []

    def complete(self, system: str, user: str, *, model: str | None = None,
                 json_mode: bool = False) -> AIResponse:
        self.calls.append({"system": system, "user": user})
        text = self.responder(system, user)
        return AIResponse(text=text, model=self.model,
                          tokens_in=len(user), tokens_out=len(text),
                          latency_sec=0.0, requested_model=self.model,
                          base_url="mock")

    def complete_vision(self, system: str, user: str, image_path: str, *,
                        model: str | None = None) -> AIResponse:
        self.calls.append({"system": system, "user": user, "image": image_path})
        text = self.vision_responder(system, user, image_path)
        return AIResponse(text=text, model=self.model,
                          tokens_in=len(user), tokens_out=len(text),
                          latency_sec=0.0, requested_model=self.model,
                          base_url="mock")

    def close(self) -> None:
        pass


class OpenAICompatibleProvider:
    name = "openai_compatible"

    def __init__(self, base_url: str, api_key: str | None, model: str, *,
                 timeout_sec: float = 120.0, max_retries: int = 3,
                 price_in_per_1k: float = 0.0, price_out_per_1k: float = 0.0,
                 max_tokens: int = 4096, temperature: float = 0.0,
                 client: httpx.Client | None = None) -> None:
        # 本地 OpenAI 兼容服务（Ollama/LM Studio/vLLM）通常允许无密钥。
        if not model:
            raise AIError("未配置 ai.model")
        self.base_url = base_url.rstrip("/")
        self._api_key = (api_key or "").strip()
        self.model = model
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries
        self.price_in_per_1k = price_in_per_1k
        self.price_out_per_1k = price_out_per_1k
        self.max_tokens = max_tokens
        self.temperature = temperature
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(timeout_sec, connect=min(15.0, timeout_sec)))
        self.calls = 0
        self.tokens_in = 0
        self.tokens_out = 0
        self.cost_usd = 0.0

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def complete(self, system: str, user: str, *, model: str | None = None,
                 json_mode: bool = False) -> AIResponse:
        payload: dict[str, Any] = {
            "model": model or self.model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        last_error = ""
        for attempt in range(self.max_retries + 1):
            started = time.monotonic()
            try:
                response = self._client.post(
                    f"{self.base_url}/chat/completions", headers=self._headers(),
                    json=payload)
            except httpx.HTTPError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                self._sleep(attempt)
                continue
            if response.status_code == 429 or response.status_code >= 500:
                last_error = f"HTTP {response.status_code}: {response.text[:200]}"
                self._sleep(attempt)
                continue
            if response.status_code >= 400:
                raise AIError(f"AI 接口错误 HTTP {response.status_code}: "
                              f"{response.text[:300]}")
            try:
                data = response.json()
                text = data["choices"][0]["message"]["content"] or ""
            except (KeyError, IndexError, ValueError) as exc:
                raise AIError(f"AI 响应格式异常: {exc}") from exc
            usage = data.get("usage") or {}
            tokens_in = int(usage.get("prompt_tokens", 0) or 0)
            tokens_out = int(usage.get("completion_tokens", 0) or 0)
            cost = (tokens_in / 1000 * self.price_in_per_1k
                    + tokens_out / 1000 * self.price_out_per_1k)
            self.calls += 1
            self.tokens_in += tokens_in
            self.tokens_out += tokens_out
            self.cost_usd += cost
            return AIResponse(text=text, model=str(data.get("model", self.model)),
                              tokens_in=tokens_in, tokens_out=tokens_out,
                              cost_usd=cost,
                              latency_sec=time.monotonic() - started,
                              requested_model=self.model,
                              base_url=self.base_url)
        raise AIError(f"AI 请求重试 {self.max_retries} 次仍失败: {last_error}")

    def complete_vision(self, system: str, user: str, image_path: str, *,
                        model: str | None = None) -> AIResponse:
        """Multimodal call: image + prompt (OpenAI content array)."""
        import base64
        import mimetypes

        data = Path(image_path).read_bytes()
        mime = mimetypes.guess_type(str(image_path))[0] or "image/png"
        payload = {
            "model": model or self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": [
                    {"type": "text", "text": user},
                    {"type": "image_url", "image_url": {
                        "url": f"data:{mime};base64,{base64.b64encode(data).decode()}"}},
                ]},
            ],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
        }
        started = time.monotonic()
        response = self._client.post(f"{self.base_url}/chat/completions",
                                     headers=self._headers(), json=payload)
        if response.status_code >= 400:
            raise AIError(f"视觉接口错误 HTTP {response.status_code}: "
                          f"{response.text[:300]}")
        data = response.json()
        text = data["choices"][0]["message"]["content"] or ""
        usage = data.get("usage") or {}
        tokens_in = int(usage.get("prompt_tokens", 0) or 0)
        tokens_out = int(usage.get("completion_tokens", 0) or 0)
        cost = (tokens_in / 1000 * self.price_in_per_1k
                + tokens_out / 1000 * self.price_out_per_1k)
        self.calls += 1
        self.tokens_in += tokens_in
        self.tokens_out += tokens_out
        self.cost_usd += cost
        return AIResponse(text=text, model=str(data.get("model", self.model)),
                          tokens_in=tokens_in, tokens_out=tokens_out,
                          cost_usd=cost, latency_sec=time.monotonic() - started,
                          requested_model=self.model, base_url=self.base_url)

    def _sleep(self, attempt: int) -> None:
        time.sleep(min(8.0, 0.5 * (2 ** attempt)))

    def close(self) -> None:
        self._client.close()


def provider_from_config(cfg: Any, *, mock: bool = False,
                         mock_responder: Callable[[str, str], str] | None = None) -> AIProvider:
    if mock:
        return MockProvider(mock_responder)
    api_key = os.environ.get(cfg.ai.api_key_env) if cfg.ai.api_key_env else None
    return OpenAICompatibleProvider(
        cfg.ai.base_url, api_key, cfg.ai.model,
        timeout_sec=cfg.ai.timeout_sec, max_retries=cfg.ai.max_retries,
        max_tokens=cfg.ai.max_tokens, temperature=cfg.ai.temperature,
        price_in_per_1k=getattr(cfg.ai, "price_in_per_1k", 0.0),
        price_out_per_1k=getattr(cfg.ai, "price_out_per_1k", 0.0),
    )
