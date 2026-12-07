"""AI 连接设置：预设、模型列表探测。

只处理 OpenAI 兼容接口；本地 Ollama/LM Studio/vLLM 通常也暴露 /v1。
"""

from __future__ import annotations

from dataclasses import dataclass

import httpx


@dataclass(frozen=True)
class Preset:
    label: str
    base_url: str
    model: str
    local: bool = False


PRESETS: tuple[Preset, ...] = (
    Preset("OpenAI", "https://api.openai.com/v1", "gpt-4o-mini"),
    Preset("DeepSeek", "https://api.deepseek.com/v1", "deepseek-chat"),
    Preset("Ollama（本地）", "http://127.0.0.1:11434/v1", "qwen2.5:7b", True),
    Preset("LM Studio（本地）", "http://127.0.0.1:1234/v1", "", True),
    Preset("自定义 / 本地 OpenAI 兼容", "", "", True),
)


def list_models(base_url: str, api_key: str | None = None, *,
                timeout: float = 10.0,
                client: httpx.Client | None = None) -> list[str]:
    """GET {base_url}/models；不产生推理费用，适合“测试连接”。"""
    if not base_url.strip():
        raise ValueError("未填写 Base URL")
    headers = {"Content-Type": "application/json"}
    if api_key and api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"
    url = base_url.rstrip("/") + "/models"
    own_client = client is None
    http = client or httpx.Client(timeout=httpx.Timeout(timeout, connect=5.0))
    try:
        response = http.get(url, headers=headers)
    except httpx.HTTPError as exc:
        raise RuntimeError(f"连接失败: {exc}") from exc
    finally:
        if own_client:
            http.close()
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code}: {response.text[:300]}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError("返回不是 JSON") from exc
    items = payload.get("data") if isinstance(payload, dict) else payload
    models: list[str] = []
    for item in items or []:
        if isinstance(item, str):
            models.append(item)
        elif isinstance(item, dict):
            name = item.get("id") or item.get("name") or item.get("model")
            if name:
                models.append(str(name))
    return models
