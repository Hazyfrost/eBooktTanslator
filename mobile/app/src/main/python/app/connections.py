"""Runtime connection settings for OpenAI-compatible services.

The key point of this module: connection state is editable at runtime from the
local UI, not frozen in environment variables at process start. It also owns
network checks, live model discovery and the header/proxy rules of each
provider, so the translation pipeline never has to know which gateway it uses.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from . import config

PROVIDERS: dict[str, dict[str, Any]] = {
    "openai": {
        "label": "OpenAI 官方",
        "base_url": "https://api.openai.com/v1",
        "note": "书稿发送至 api.openai.com；需要 OpenAI API key。",
        "models": ["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini", "gpt-4.1", "o4-mini"],
        "group": "国际官方",
    },
    "anthropic": {
        "label": "Anthropic Claude",
        "base_url": "https://api.anthropic.com/v1",
        "note": ("使用 Anthropic 的 OpenAI 兼容接口；书稿发送至 api.anthropic.com。"
                 "若模型列表不可用，可直接填写 claude- 开头的模型 ID。"),
        "models": ["claude-sonnet-4-5", "claude-opus-4-1", "claude-haiku-4-5",
                   "claude-3-7-sonnet-latest", "claude-3-5-haiku-latest"],
        "group": "国际官方",
    },
    "gemini": {
        "label": "Google Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "note": ("使用 Gemini 的 OpenAI 兼容接口；书稿发送至 Google。"
                 "模型名以 gemini- 开头；图片输入需选择支持视觉的模型。"),
        "models": ["gemini-2.5-pro", "gemini-2.5-flash", "gemini-2.0-flash",
                   "gemini-2.0-flash-lite"],
        "group": "国际官方",
    },
    "xai": {
        "label": "xAI Grok",
        "base_url": "https://api.x.ai/v1",
        "note": "xAI 的 OpenAI 兼容接口；模型名以 grok- 开头。",
        "models": ["grok-4", "grok-3", "grok-3-mini", "grok-2-vision-1212"],
        "group": "国际官方",
    },
    "mistral": {
        "label": "Mistral AI",
        "base_url": "https://api.mistral.ai/v1",
        "note": "Mistral 官方 OpenAI 兼容接口；视觉模型可选择 pixtral。",
        "models": ["mistral-large-latest", "mistral-medium-latest",
                   "mistral-small-latest", "pixtral-large-latest",
                   "codestral-latest"],
        "group": "国际官方",
    },
    "openrouter": {
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "note": "书稿发送至 openrouter.ai，由其转发到所选模型厂商；必须明确指定模型名（形如 openai/gpt-4o-mini）。",
        "models": ["openai/gpt-4o-mini", "openai/gpt-4o", "openai/gpt-4.1-mini",
                   "anthropic/claude-3.7-sonnet", "google/gemini-2.0-flash-001",
                   "deepseek/deepseek-chat", "qwen/qwen-2.5-72b-instruct"],
        "group": "聚合网关",
    },
    "together": {
        "label": "Together AI",
        "base_url": "https://api.together.xyz/v1",
        "note": "Together 的 OpenAI 兼容接口；模型名通常带厂商前缀（如 meta-llama/...、Qwen/...）。",
        "models": ["meta-llama/Llama-3.3-70B-Instruct-Turbo",
                   "Qwen/Qwen2.5-72B-Instruct-Turbo",
                   "deepseek-ai/DeepSeek-V3",
                   "mistralai/Mixtral-8x7B-Instruct-v0.1"],
        "group": "聚合网关",
    },
    "fireworks": {
        "label": "Fireworks AI",
        "base_url": "https://api.fireworks.ai/inference/v1",
        "note": "Fireworks 的 OpenAI 兼容接口；模型名通常以 accounts/fireworks/models/ 开头。",
        "models": ["accounts/fireworks/models/llama-v3p3-70b-instruct",
                   "accounts/fireworks/models/deepseek-v3",
                   "accounts/fireworks/models/qwen2p5-72b-instruct"],
        "group": "聚合网关",
    },
    "deepseek": {
        "label": "DeepSeek 官方",
        "base_url": "https://api.deepseek.com/v1",
        "note": "书稿发送至 api.deepseek.com；当前官方模型不支持图片输入。",
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "group": "国内官方",
    },
    "moonshot": {
        "label": "Moonshot / Kimi",
        "base_url": "https://api.moonshot.cn/v1",
        "note": "月之暗面官方 OpenAI 兼容接口；模型名以 moonshot- 或 kimi- 开头。",
        "models": ["kimi-k2-0711-preview", "moonshot-v1-128k",
                   "moonshot-v1-32k", "moonshot-v1-8k"],
        "group": "国内官方",
    },
    "zhipu": {
        "label": "智谱 GLM",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "note": "智谱 AI 的 OpenAI 兼容接口；模型名以 glm- 开头。",
        "models": ["glm-4-plus", "glm-4-flash", "glm-4-long", "glm-4v-plus"],
        "group": "国内官方",
    },
    "qwen": {
        "label": "阿里云百炼 / Qwen",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "note": "阿里云百炼 OpenAI 兼容模式；模型名以 qwen- 或 qwen2.5- 开头，视觉模型选 qwen-vl。",
        "models": ["qwen-max", "qwen-plus", "qwen-turbo", "qwen-vl-max",
                   "qwen2.5-72b-instruct"],
        "group": "国内官方",
    },
    "siliconflow": {
        "label": "硅基流动 SiliconFlow",
        "base_url": "https://api.siliconflow.cn/v1",
        "note": "硅基流动 OpenAI 兼容接口；模型名通常带厂商前缀（如 deepseek-ai/...、Qwen/...）。",
        "models": ["deepseek-ai/DeepSeek-V3", "Qwen/Qwen2.5-72B-Instruct",
                   "Qwen/Qwen2.5-VL-72B-Instruct",
                   "meta-llama/Llama-3.3-70B-Instruct"],
        "group": "国内聚合",
    },
    "groq": {
        "label": "Groq",
        "base_url": "https://api.groq.com/openai/v1",
        "note": "Groq 的 OpenAI 兼容接口，主打低延迟推理。",
        "models": ["llama-3.3-70b-versatile", "llama-3.1-8b-instant",
                   "openai/gpt-oss-120b", "deepseek-r1-distill-llama-70b"],
        "group": "高速推理",
    },
    "cerebras": {
        "label": "Cerebras",
        "base_url": "https://api.cerebras.ai/v1",
        "note": "Cerebras 的 OpenAI 兼容接口，适合低延迟推理。",
        "models": ["llama-3.3-70b", "llama3.1-8b", "qwen-3-32b"],
        "group": "高速推理",
    },
    "github": {
        "label": "GitHub Models",
        "base_url": "https://models.inference.ai.azure.com",
        "note": "GitHub Models 的 OpenAI 兼容接口；使用 GitHub token 作为 API key。",
        "models": ["gpt-4o", "gpt-4o-mini", "o3-mini", "Llama-3.3-70B-Instruct"],
        "group": "其他",
    },
    "local": {
        "label": "本地部署（Ollama / LM Studio / vLLM）",
        "base_url": "http://127.0.0.1:11434/v1",
        "note": ("本机或局域网内运行的 OpenAI 兼容服务，不需要 API key；书稿只发往本机/局域网端点。"
                 "常见地址：Ollama 11434、LM Studio 1234、vLLM 8000、llama.cpp/LocalAI 8080。"),
        "models": [],
        "group": "本机/局域网",
        "hidden": True,
    },
    "custom": {
        "label": "自定义 OpenAI 兼容端点",
        "base_url": "",
        "note": "填写完整的 /v1 地址与模型名；适用于本地网关、代理或兼容 OpenAI 接口的其他服务。",
        "models": [],
        "group": "其他",
    },
}

VISION_HINTS = ("gpt-4o", "gpt-4.1", "claude", "gemini", "qwen-vl", "qvq",
                "llama-3.2-11b", "pixtral", "grok-4", "grok-2-vision",
                "glm-4v", "internvl")
NO_VISION_HINTS = ("deepseek", "reasoner", "o1", "o3", "o4", "r1", "qwen-2.5-72b")

# OpenRouter lists cheap ":batch" variants (e.g. openai/gpt-6-sol:batch) that
# only accept the asynchronous Batch API. A synchronous chat/completions call
# returns HTTP 404 with "cannot be used with the chat/completions endpoint".
# This workbench is strictly request/response, so such models must be flagged
# before any book text is sent, not discovered mid-translation.
BATCH_MODEL_SUFFIX = ":batch"
BATCH_MODEL_HINT = (
    "当前模型是批量（Batch）变体，只支持异步 Batch API，不能用于本工作台的同步翻译调用"
    "（OpenRouter 会返回 404）。请去掉 :batch 后缀，改用同名的实时模型，例如 "
    "openai/gpt-6-sol。"
)


def batch_only_model(model_id: str) -> bool:
    return str(model_id or "").strip().lower().endswith(BATCH_MODEL_SUFFIX)


def model_warning(model_id: str) -> str:
    return BATCH_MODEL_HINT if batch_only_model(model_id) else ""


REASONING_HINTS = ("reasoner", "r1", "o1-", "o3-", "o4-", "thinking",
                   "reasoning", "-thinking-", "deepseek-v4.1-flash")


def normalize_base_url(url: str) -> str:
    """Accept a pasted endpoint as well as a bare base URL."""
    raw = str(url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if raw.casefold().endswith(suffix):
            raw = raw[: -len(suffix)].rstrip("/")
    return raw


def key_warning(key: str, model: str = "") -> str:
    """A cheap sanity check: the key field is a common place to paste the model."""
    key = str(key or "").strip()
    model = str(model or "").strip()
    if not key:
        return ""
    if model and key == model:
        return "API key 与模型名完全相同，看起来是把模型名填进了密钥栏。"
    if model and key.casefold().startswith(model.casefold()):
        return "API key 以模型名开头，可能填错了字段。"
    if len(key) < 12:
        return "API key 太短，可能没有复制完整。"
    if any(ch.isspace() for ch in key):
        return "API key 含有空白字符，可能混入了换行或空格。"
    return ""


def provider_model_hint(provider: str, model: str) -> str:
    """Warn when the model id and the selected provider do not match."""
    model = str(model or "").strip()
    low = model.casefold()
    if not model:
        return ""
    if provider == "deepseek":
        if "/" in model:
            return (f"DeepSeek 官方接口的模型名不带厂商前缀；`{model}` 是 OpenRouter 的写法。"
                    "请把服务商切换为 OpenRouter，或改用 deepseek-chat / deepseek-reasoner。")
        official = {"deepseek-chat", "deepseek-reasoner"}
        if low.startswith("deepseek") and low not in official:
            return (f"`{model}` 不是 DeepSeek 官方模型名（当前官方目录为 "
                    "deepseek-chat / deepseek-reasoner）。"
                    f"若它来自 OpenRouter，请切换服务商并把模型写成 deepseek/{low}。")
    if provider == "openrouter" and "/" not in model:
        return (f"OpenRouter 的模型名需要厂商前缀，例如 deepseek/{low} 或 openai/{low}。")
    expected = {
        "anthropic": (("claude",), "Anthropic Claude"),
        "gemini": (("gemini",), "Google Gemini"),
        "xai": (("grok",), "xAI Grok"),
        "mistral": (("mistral", "codestral", "pixtral", "ministral", "open-mistral"), "Mistral"),
        "moonshot": (("moonshot", "kimi"), "Moonshot / Kimi"),
        "zhipu": (("glm", "charglm"), "智谱 GLM"),
        "qwen": (("qwen", "qwq"), "阿里云百炼 / Qwen"),
    }
    spec = expected.get(provider)
    if spec and not any(low.startswith(prefix) for prefix in spec[0]):
        return (f"`{model}` 看起来不是 {spec[1]} 的模型名。"
                "如果这是其他服务商的模型，请切换对应的服务商预设；"
                "若该端点确实提供此模型，可以保留并手动确认。")
    return ""


def _payload_rows(data: Any) -> list[Any]:
    """Model lists come in several shapes (OpenAI, Ollama, gateways)."""
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("data", "models", "items"):
            value = data.get(key)
            if isinstance(value, list):
                return value
            if isinstance(value, dict):
                for inner in ("data", "models", "items"):
                    if isinstance(value.get(inner), list):
                        return value[inner]
        result = data.get("result")
        if isinstance(result, list):
            return result
        if isinstance(result, dict) and isinstance(result.get("data"), list):
            return result["data"]
    return []


LOCAL_CANDIDATES = [
    (11434, "Ollama"),
    (1234, "LM Studio"),
    (8000, "vLLM"),
    (8080, "llama.cpp / LocalAI"),
    (9997, "Xinference"),
]


def is_local_url(url: str) -> bool:
    """True for loopback/private/LAN endpoints where a key is optional."""
    host = (urlparse(str(url or "")).hostname or "").strip().lower()
    if not host:
        return False
    if host in ("localhost", "::1") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_unspecified


def keyless_local(provider: str, base_url: str) -> bool:
    return provider == "local" or is_local_url(base_url)


def scan_local(timeout: float = 1.5) -> dict[str, Any]:
    """Probe common OpenAI-compatible local ports; only GET /models, no book text."""
    found: list[dict[str, Any]] = []
    for port, label in LOCAL_CANDIDATES:
        base = f"http://127.0.0.1:{port}/v1"
        models = []
        try:
            with httpx.Client(timeout=timeout, trust_env=False) as client:
                r = client.get(f"{base}/models", headers={"Content-Type": "application/json"})
                if r.status_code == 200:
                    models = _models_from_payload(r.json())
                if not models and port == 11434:
                    # Older Ollama builds only expose the native tags endpoint.
                    tags = client.get(f"http://127.0.0.1:{port}/api/tags")
                    if tags.status_code == 200:
                        rows = (tags.json() or {}).get("models") or []
                        models = _models_from_payload({"models": rows})
        except Exception:
            continue
        if models:
            found.append({"base_url": base, "label": label, "port": port,
                          "count": len(models), "models": models})
    return {"ok": True, "found": found,
            "candidates": [{"port": p, "label": label, "base_url": f"http://127.0.0.1:{p}/v1"}
                           for p, label in LOCAL_CANDIDATES]}


def p_connection() -> Path:
    return config.DATA_DIR / "connection.json"


def p_models_cache() -> Path:
    return config.DATA_DIR / "models_cache.json"


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def _write_json(path: Path, data: Any) -> None:
    from .manuscript import save_json  # retry-safe on Windows
    save_json(path, data)


def _saved() -> dict[str, Any]:
    data = _read_json(p_connection(), {})
    return data if isinstance(data, dict) else {}


def mask_key(key: str) -> str:
    if not key:
        return ""
    if len(key) <= 10:
        return key[:2] + "…" + key[-2:]
    return f"{key[:6]}…{key[-4:]}"


def key_id(key: str) -> str:
    return hashlib.sha256(str(key or "").encode("utf-8")).hexdigest()[:12]


def _clean_models(value: Any) -> list[str]:
    """Normalise a model list: accept str/list, strip, drop blanks, de-dupe (order kept)."""
    if value is None:
        return []
    if isinstance(value, str):
        raw = [value]
    elif isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            item = str(item or "")
        mid = item.strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        out.append(mid)
    return out


def _ref(value: Any) -> dict[str, str]:
    """Normalise a ``{provider_id, model}`` model reference."""
    if not isinstance(value, dict):
        return {"provider_id": MAIN_PROVIDER_ID, "model": ""}
    return {"provider_id": str(value.get("provider_id") or MAIN_PROVIDER_ID).strip(),
            "model": str(value.get("model") or "").strip()}


def tiered(saved: dict[str, Any] | None = None) -> dict[str, Any]:
    """Strong/light routing switch and the two model references.

    ``strong`` with an empty model means "the main connection's main model".
    Legacy configs only had ``light_model`` on the main connection.
    """
    data = saved if isinstance(saved, dict) else _saved()
    light = _ref(data.get("light_ref"))
    if not light["model"] and data.get("light_model"):
        light = {"provider_id": MAIN_PROVIDER_ID,
                 "model": str(data.get("light_model") or "").strip()}
    return {"enabled": bool(data.get("tiered_enabled", False)),
            "strong": _ref(data.get("strong_ref")),
            "light": light,
            # kept for older callers
            "light_model": light["model"]}


def save_tiered(payload: dict[str, Any]) -> dict[str, Any]:
    data = _saved()
    if "enabled" in payload:
        data["tiered_enabled"] = bool(payload.get("enabled"))
    for key in ("strong", "light"):
        if key in payload:
            ref = _ref(payload.get(key))
            if ref["provider_id"] != MAIN_PROVIDER_ID and not _profile_row(data, ref["provider_id"]):
                raise FileNotFoundError("供应商不存在：" + ref["provider_id"])
            data[f"{key}_ref"] = ref
    data.pop("light_model", None)
    _write_json(p_connection(), data)
    return tiered(data)


# ---------- extra provider profiles + favourite models ----------

MAIN_PROVIDER_ID = "main"


def _profile_rows(saved: dict[str, Any]) -> list[dict[str, Any]]:
    rows = saved.get("providers")
    return [r for r in rows if isinstance(r, dict) and r.get("id")] if isinstance(rows, list) else []


def _profile_row(saved: dict[str, Any], pid: str) -> dict[str, Any] | None:
    return next((r for r in _profile_rows(saved) if r["id"] == pid), None)


def profiles_public(saved: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Every provider the user can pick models from; keys are masked."""
    data = saved if isinstance(saved, dict) else _saved()
    e = effective()
    out = [{"id": MAIN_PROVIDER_ID, "label": "主连接 · " + e["label"],
            "provider": e["provider"], "base_url": e["base_url"],
            "masked_key": mask_key(e["api_key"]), "has_key": bool(e["api_key"]),
            "main": True}]
    for r in _profile_rows(data):
        out.append({"id": r["id"], "label": r.get("label") or r["id"],
                    "provider": r.get("provider") or "custom",
                    "base_url": r.get("base_url") or "",
                    "masked_key": mask_key(r.get("api_key") or ""),
                    "has_key": bool(r.get("api_key")), "proxy": r.get("proxy") or "",
                    "main": False})
    return out


def save_profile(payload: dict[str, Any]) -> dict[str, Any]:
    """Add or update one extra provider. Blank api_key keeps the saved key."""
    data = _saved()
    rows = _profile_rows(data)
    provider = str(payload.get("provider") or "custom")
    if provider not in PROVIDERS:
        provider = "custom"
    pid = str(payload.get("id") or "").strip()
    if pid == MAIN_PROVIDER_ID:
        raise ValueError("主连接请在上方「连接」区修改")
    row = next((r for r in rows if r["id"] == pid), None) if pid else None
    if row is None:
        row = {"id": "p-" + hashlib.sha1(f"{time.time()}|{provider}".encode()).hexdigest()[:8]}
        rows.append(row)
    base = str(payload.get("base_url") or "").strip() or PROVIDERS[provider]["base_url"]
    if not base:
        raise ValueError("自定义端点必须填写 base_url")
    row.update({
        "label": str(payload.get("label") or "").strip() or PROVIDERS[provider]["label"],
        "provider": provider,
        "base_url": normalize_base_url(base),
        "proxy": str(payload.get("proxy") or row.get("proxy") or "").strip(),
    })
    key = str(payload.get("api_key") or "").strip()
    if key:
        row["api_key"] = key
    row.setdefault("api_key", "")
    data["providers"] = rows
    _write_json(p_connection(), data)
    return row


def delete_profile(pid: str) -> None:
    data = _saved()
    rows = _profile_rows(data)
    if not any(r["id"] == pid for r in rows):
        raise FileNotFoundError("供应商不存在")
    data["providers"] = [r for r in rows if r["id"] != pid]
    data["favorites"] = [f for f in favorites(data) if f["provider_id"] != pid]
    for key in ("strong_ref", "light_ref"):
        if _ref(data.get(key))["provider_id"] == pid:
            data.pop(key, None)
    _write_json(p_connection(), data)


def profile_effective(pid: str) -> dict[str, Any]:
    """An ``effective()``-shaped connection dict for any provider id."""
    e = effective()
    if not pid or pid == MAIN_PROVIDER_ID:
        return e
    row = _profile_row(_saved(), pid)
    if row is None:
        raise FileNotFoundError("供应商不存在：" + pid)
    provider = row.get("provider") if row.get("provider") in PROVIDERS else "custom"
    preset = PROVIDERS[provider]
    return {**e, "provider": provider, "label": row.get("label") or preset["label"],
            "base_url": normalize_base_url(row.get("base_url") or preset["base_url"]),
            "api_key": row.get("api_key") or "",
            "key_source": "已保存在本机" if row.get("api_key") else "无",
            "model": preset["models"][0] if preset["models"] else "",
            "vision_model": "", "fallback_models": [],
            "proxy": row.get("proxy") or e["proxy"],
            "site_url": "", "site_title": "", "note": preset["note"]}


def favorites(saved: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    data = saved if isinstance(saved, dict) else _saved()
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for f in data.get("favorites") or []:
        if not isinstance(f, dict):
            continue
        ref = _ref(f)
        k = (ref["provider_id"], ref["model"])
        if not ref["model"] or k in seen:
            continue
        seen.add(k)
        row: dict[str, Any] = dict(ref)
        for extra in ("price_in", "price_out"):
            if isinstance(f.get(extra), (int, float)):
                row[extra] = f[extra]
        out.append(row)
    return out


def save_favorites(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    data = _saved()
    known = {p["id"] for p in profiles_public(data)}
    data["favorites"] = [f for f in favorites({"favorites": items})
                         if f["provider_id"] in known]
    _write_json(p_connection(), data)
    return data["favorites"]


def fallback_models(saved: dict[str, Any] | None = None) -> list[str]:
    """Saved fallback model chain; legacy configs without the field resolve to []."""
    data = saved if isinstance(saved, dict) else _saved()
    return _clean_models(data.get("fallback_models"))


def _key_rows(saved: dict[str, Any]) -> list[dict[str, Any]]:
    """Stable masked-list metadata for saved API keys (legacy single key migrates lazily)."""
    raw = saved.get("api_keys")
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            key = str(item.get("key") or "").strip()
            if not key or key in seen:
                continue
            seen.add(key)
            rows.append({"id": key_id(key), "key": key,
                         "created_at": str(item.get("created_at") or "")})
    legacy = str(saved.get("api_key") or "").strip()
    if legacy and legacy not in seen:
        rows.append({"id": key_id(legacy), "key": legacy,
                     "created_at": str(saved.get("key_saved_at") or "")})
    return rows


def activate_key(keyid: str) -> dict[str, Any]:
    data = _saved()
    rows = _key_rows(data)
    row = next((r for r in rows if r["id"] == keyid), None)
    if row is None:
        raise FileNotFoundError("密钥不存在")
    data["api_keys"] = rows
    data["active_key_id"] = row["id"]
    data["api_key"] = row["key"]
    _write_json(p_connection(), data)
    return data


def delete_key(keyid: str) -> dict[str, Any]:
    data = _saved()
    rows = _key_rows(data)
    row = next((r for r in rows if r["id"] == keyid), None)
    if row is None:
        raise FileNotFoundError("密钥不存在")
    rows = [r for r in rows if r["id"] != keyid]
    active = str(data.get("active_key_id") or "") == keyid
    if active or str(data.get("api_key") or "") == row["key"]:
        replacement = rows[0] if rows else None
        data["api_key"] = replacement["key"] if replacement else ""
        data["active_key_id"] = replacement["id"] if replacement else ""
    data["api_keys"] = rows
    _write_json(p_connection(), data)
    return data


def save(payload: dict[str, Any]) -> dict[str, Any]:
    """Persist UI settings. Blank api_key keeps the current key unless clear_key."""
    cur = _saved()
    provider = payload.get("provider") or cur.get("provider") or "openai"
    if provider not in PROVIDERS:
        provider = "custom"
    data = {
        "provider": provider,
        "base_url": str(payload.get("base_url") or "").strip().rstrip("/"),
        "model": str(payload.get("model") or "").strip(),
        "vision_model": str(payload.get("vision_model") or "").strip(),
        "fallback_models": _clean_models(
            payload["fallback_models"] if "fallback_models" in payload
            else cur.get("fallback_models")),
        "tiered_enabled": bool(payload.get("tiered_enabled",
                                           cur.get("tiered_enabled", False))),
        "light_model": str(payload["light_model"] if "light_model" in payload
                           else cur.get("light_model", "") or "").strip(),
        "timeout": float(payload.get("timeout") or 120),
        "mock": bool(payload.get("mock", False)),
        "proxy": str(payload.get("proxy") or "").strip(),
        "site_url": str(payload.get("site_url") or "").strip(),
        "site_title": str(payload.get("site_title") or "").strip(),
        "local_enabled": bool(payload.get("local_enabled", cur.get("local_enabled", False))),
        "local_auto_review": bool(payload.get("local_auto_review",
                                             cur.get("local_auto_review", False))),
        "local_base_url": normalize_base_url(
            str(payload.get("local_base_url") or cur.get("local_base_url", "") or "")),
        "local_model": str(payload.get("local_model") or cur.get("local_model", "") or "").strip(),
        "local_api_key": cur.get("local_api_key", ""),
        "local_timeout": float(payload.get("local_timeout") or cur.get("local_timeout") or 120),
        "price_in": payload.get("price_in", None),
        "price_out": payload.get("price_out", None),
        "api_key": cur.get("api_key", ""),
        # Managed by their own endpoints; a connection save must keep them.
        "providers": cur.get("providers", []),
        "favorites": cur.get("favorites", []),
        "strong_ref": cur.get("strong_ref"),
        "light_ref": cur.get("light_ref"),
    }
    data = {k: v for k, v in data.items() if v is not None}
    rows = _key_rows(cur)
    active_id = str(cur.get("active_key_id") or "")
    current_key = str(cur.get("api_key") or "").strip()
    if current_key and not active_id:
        active_id = key_id(current_key)
    new_key = str(payload.get("api_key") or "").strip()
    if payload.get("clear_key"):
        data["api_key"] = ""
        active_id = ""
    elif new_key:
        if not any(r["key"] == new_key for r in rows):
            rows.append({"id": key_id(new_key), "key": new_key,
                         "created_at": datetime.now().isoformat(timespec="seconds")})
        data["api_key"] = new_key
        active_id = key_id(new_key)
    if payload.get("clear_local_key"):
        data["local_api_key"] = ""
    elif str(payload.get("local_api_key") or "").strip():
        data["local_api_key"] = str(payload["local_api_key"]).strip()
    data["api_keys"] = rows
    data["active_key_id"] = active_id
    if not data["base_url"]:
        data["base_url"] = PROVIDERS[provider]["base_url"]
    data["base_url"] = normalize_base_url(data["base_url"])
    _write_json(p_connection(), data)
    return data


def effective() -> dict[str, Any]:
    """Resolve saved settings against environment defaults."""
    s = _saved()
    provider = s.get("provider") or os.getenv("ET_PROVIDER", "openai")
    if provider not in PROVIDERS:
        provider = "custom"
    preset = PROVIDERS[provider]
    key_saved = s.get("api_key", "")
    key_env = os.getenv("OPENAI_API_KEY", "") or config.OPENAI_API_KEY
    key = key_saved or key_env
    key_source = "已保存在本机" if key_saved else ("环境变量" if key else "无")
    explicit_base = s.get("base_url") or os.getenv("OPENAI_BASE_URL", "")
    if explicit_base:
        base_url = normalize_base_url(explicit_base)
    elif provider in ("openai", "custom"):
        base_url = normalize_base_url(config.OPENAI_BASE_URL)
    else:
        # A preset provider must use its own default endpoint. Falling back to
        # config.OPENAI_BASE_URL here would silently send e.g. an OpenRouter
        # model id to the OpenAI endpoint.
        base_url = normalize_base_url(preset["base_url"])
    # Provider presets help gateways like OpenRouter, where a bare model id is
    # invalid: the default is a fully qualified id (openai/gpt-4o-mini).
    model = (s.get("model") or os.getenv("OPENAI_MODEL", "")
             or (preset["models"][0] if preset["models"] else ""))
    return {
        "provider": provider,
        "label": preset["label"],
        "base_url": base_url,
        "api_key": key,
        "key_source": key_source,
        "model": model,
        "vision_model": s.get("vision_model", "") or model,
        "fallback_models": _clean_models(s.get("fallback_models")),
        "tiered_enabled": bool(s.get("tiered_enabled", False)),
        "light_model": str(s.get("light_model") or "").strip(),
        "timeout": float(s.get("timeout") or os.getenv("OPENAI_TIMEOUT", config.OPENAI_TIMEOUT)),
        "mock": bool(s.get("mock", False)),
        "proxy": s.get("proxy") or os.getenv("ET_HTTP_PROXY", ""),
        "site_url": s.get("site_url", ""),
        "site_title": s.get("site_title", ""),
        "price_in": _price(s.get("price_in"), "ET_PRICE_IN", config.PRICE_IN_PER_1K),
        "price_out": _price(s.get("price_out"), "ET_PRICE_OUT", config.PRICE_OUT_PER_1K),
        "note": preset["note"],
    }


def local_effective() -> dict[str, Any]:
    """Local endpoint settings are independent from the online provider."""
    s = _saved()
    legacy = str(s.get("provider") or "") == "local"
    online_base = str(s.get("base_url") or "")
    # If the online form already points at localhost/LAN, treat it as the
    # local endpoint candidate too. This makes the old "local base URL under a
    # cloud provider" setup migrate into the new independent local section.
    candidate = online_base if is_local_url(online_base) else ""
    base = normalize_base_url(
        str(s.get("local_base_url") or (s.get("base_url") if legacy else candidate)
            or PROVIDERS["local"]["base_url"]))
    model = str(s.get("local_model")
                or (s.get("model") if legacy else (s.get("model") if candidate else ""))
                or "")
    return {
        "enabled": bool(s.get("local_enabled", False)) or legacy,
        "auto_review": bool(s.get("local_auto_review", False)),
        "base_url": base,
        "model": model,
        "api_key": str(s.get("local_api_key") or ""),
        "timeout": float(s.get("local_timeout") or 120),
        "label": "本地模型",
    }


def _price(value: Any, env_name: str, default: float) -> float:
    if value is not None and str(value) != "":
        try:
            return float(value)
        except (TypeError, ValueError):
            pass
    try:
        return float(os.getenv(env_name, default))
    except (TypeError, ValueError):
        return default


def is_mock() -> bool:
    if os.getenv("ET_LLM_MOCK", "0") == "1":
        return True
    e = effective()
    if bool(e["mock"]):
        return True
    if e["api_key"]:
        return False
    # Local/OpenAI-compatible endpoints routinely run without a key.
    return not keyless_local(e["provider"], e["base_url"])


def extra_headers(e: dict[str, Any]) -> dict[str, str]:
    headers: dict[str, str] = {"Content-Type": "application/json"}
    # A saved cloud key must never leak to a local endpoint.
    if e.get("api_key") and e.get("provider") != "local":
        headers["Authorization"] = f"Bearer {e['api_key']}"
    if e["provider"] == "openrouter":
        if e["site_url"]:
            headers["HTTP-Referer"] = e["site_url"]
        if e["site_title"]:
            headers["X-Title"] = e["site_title"]
    if e["provider"] == "anthropic":
        headers["anthropic-version"] = "2023-06-01"
    return headers


def client_kwargs(e: dict[str, Any]) -> dict[str, Any]:
    total = float(e["timeout"] or 60.0)
    # Keep the generous read timeout for long generations, but fail a dead
    # connection quickly: on mobile networks a silent connect used to eat the
    # full 120 s per attempt, which looked like the app was frozen.
    kw: dict[str, Any] = {"timeout": httpx.Timeout(total, connect=min(10.0, total))}
    # A saved or env HTTP proxy must not intercept requests to a local endpoint.
    if is_local_url(e.get("base_url", "")):
        kw["trust_env"] = False
    elif e["proxy"]:
        kw["proxy"] = e["proxy"]
    return kw


def status() -> dict[str, Any]:
    e = effective()
    mock = is_mock()
    if mock:
        reason = ("已开启离线模拟" if e["mock"] or os.getenv("ET_LLM_MOCK", "0") == "1"
                  else "尚未配置 API key")
        note = (f"{reason}：翻译不会发出任何网络请求，译本为占位文本。"
                "填写密钥并关闭离线模拟后才是真实翻译；模型列表可能查询公开端点，不涉及书稿。")
    elif keyless_local(e["provider"], e["base_url"]):
        note = (f"书稿只发送到本地/局域网端点 {e['base_url']}，模型 {e['model'] or '未指定'}；"
                "不需要 API key，也不会经过云端。")
    else:
        note = (f"书稿将发送至 {e['base_url']}（{e['label']}），模型 {e['model'] or '未指定'}。"
                "发送范围包括预分析、正文、注释及必要上下文。")
    return {
        "provider": e["provider"], "provider_label": e["label"],
        "model": e["model"], "vision_model": e["vision_model"],
        "mode": "mock" if mock else "live", "base_url": e["base_url"],
        "has_key": bool(e["api_key"]), "key_source": e["key_source"],
        "key_optional": keyless_local(e["provider"], e["base_url"]),
        "masked_key": mask_key(e["api_key"]),
        "model_warning": model_warning(e["model"]),
        "key_warning": key_warning(e["api_key"], e["model"]),
        "model_hint": provider_model_hint(e["provider"], e["model"]),
        "vision_model_warning": (model_warning(e["vision_model"])
                                 if e["vision_model"] != e["model"] else ""),
        "proxy_set": bool(e["proxy"]), "note": note,
        "presets": [{"id": k, "label": v["label"], "base_url": v["base_url"],
                     "note": v["note"], "models": v["models"],
                     "group": v.get("group", "其他")}
                    for k, v in PROVIDERS.items() if not v.get("hidden")],
        "local": {"enabled": bool(local_effective()["enabled"]),
                  "base_url": local_effective()["base_url"],
                  "model": local_effective()["model"],
                  "key_optional": True},
    }


def public_config() -> dict[str, Any]:
    e = effective()
    s = _saved()
    local = local_effective()
    provided = {
        "provider": e["provider"], "base_url": e["base_url"],
        "api_key": "", "masked_key": mask_key(e["api_key"]),
        "has_key": bool(e["api_key"]), "key_source": e["key_source"],
        "key_optional": keyless_local(e["provider"], e["base_url"]),
        "model": e["model"], "vision_model": s.get("vision_model", ""),
        "fallback_models": _clean_models(s.get("fallback_models")),
        "tiered_enabled": bool(s.get("tiered_enabled", False)),
        "light_model": str(s.get("light_model") or ""),
        "timeout": e["timeout"], "mock": bool(s.get("mock", False)),
        "proxy": e["proxy"], "site_url": e["site_url"], "site_title": e["site_title"],
        "price_in": e["price_in"], "price_out": e["price_out"],
        "local_enabled": local["enabled"], "local_auto_review": local["auto_review"],
        "local_base_url": local["base_url"],
        "local_model": local["model"], "local_timeout": local["timeout"],
        "local_has_key": bool(local["api_key"]),
    }
    active_id = key_id(s.get("api_key", "")) if s.get("api_key") else ""
    provided["keys"] = [{"id": r["id"], "masked": mask_key(r["key"]),
                         "created_at": r.get("created_at", ""),
                         "active": r["id"] == active_id}
                        for r in _key_rows(s)]
    return provided


# ---------- live network operations ----------

def _models_from_payload(data: Any) -> list[dict[str, Any]]:
    rows = _payload_rows(data)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows:
        if isinstance(row, str):
            mid = row.strip()
            name, vision, pin, pout = mid, None, None, None
            reasoning = False
        elif isinstance(row, dict):
            mid = str(row.get("id") or row.get("name") or row.get("model")
                      or row.get("slug") or "").strip()
            name = str(row.get("name") or row.get("display_name") or mid)
            arch = row.get("architecture") or {}
            modalities: list[str] = []
            if isinstance(arch, dict):
                modalities = [str(x).lower() for x in (arch.get("input_modalities") or [])]
                if not modalities and arch.get("modality"):
                    modalities = [str(arch.get("modality")).lower()]
            vision = None
            if modalities:
                vision = any("image" in x or "vision" in x for x in modalities)
            elif isinstance(row.get("vision"), bool):
                vision = row["vision"]
            elif isinstance(row.get("capabilities"), dict):
                vision = bool(row["capabilities"].get("vision"))
            pricing = row.get("pricing") or {}
            pin = pout = None
            if isinstance(pricing, dict):
                for key, target in (("prompt", "in"), ("input", "in"),
                                    ("completion", "out"), ("output", "out")):
                    if key not in pricing:
                        continue
                    try:
                        value = float(pricing[key]) * 1000
                    except (TypeError, ValueError):
                        continue
                    if target == "in":
                        pin = value
                    else:
                        pout = value
            params = [str(x).lower() for x in (row.get("supported_parameters") or [])]
            reasoning = bool(row.get("reasoning")) or "reasoning" in params \
                or "reasoning_effort" in params
        else:
            continue
        if not mid or mid in seen:
            continue
        seen.add(mid)
        if vision is None:
            vision = guess_vision(mid)
        low = mid.lower()
        out.append({"id": mid, "name": name, "vision": bool(vision),
                    "price_in": round(pin, 6) if pin is not None else None,
                    "price_out": round(pout, 6) if pout is not None else None,
                    "batch_only": batch_only_model(mid),
                    "reasoning": bool(reasoning) or any(h in low for h in REASONING_HINTS)})
    out.sort(key=lambda x: x["id"])
    return out


def guess_vision(model_id: str) -> bool:
    low = model_id.lower()
    if any(h in low for h in VISION_HINTS):
        return True
    if any(h in low for h in NO_VISION_HINTS):
        return False
    return False


def fetch_models(force: bool = False, provider_id: str = MAIN_PROVIDER_ID) -> dict[str, Any]:
    e = profile_effective(provider_id)
    provider = e["provider"]
    base = normalize_base_url(e["base_url"])
    preset = PROVIDERS[provider]["models"]
    cache = _read_json(p_models_cache(), {})
    key_tag = hashlib.sha1((e["api_key"] or "").encode("utf-8")).hexdigest()[:8]
    cache_key = f"{provider}|{base}|{key_tag}"
    cached = {}
    if isinstance(cache, dict):
        cached = cache.get(cache_key) or {}
        if not cached and not e["api_key"]:
            cached = cache.get(base) or {}
    if cached.get("models") and not force and time.time() - cached.get("ts", 0) < 1800:
        return {"models": cached["models"], "source": "cache", "error": "",
                "count": len(cached["models"])}
    fallback = [{"id": m, "name": m, "vision": guess_vision(m),
                 "price_in": None, "price_out": None, "reasoning": False,
                 "batch_only": batch_only_model(m)} for m in preset]
    key_note = key_warning(e["api_key"], e["model"])
    hint = provider_model_hint(provider, e["model"])
    forced_offline = os.getenv("ET_LLM_MOCK", "0") == "1" or bool(e["mock"])
    public_models = ((provider == "openrouter" and not e["api_key"])
                     or (not e["api_key"] and keyless_local(provider, base)))
    if forced_offline or (not e["api_key"] and not public_models):
        return {"models": fallback, "source": "presets", "error":
                "当前为离线模拟或未配置密钥，展示的是常用模型名；可手动输入任意模型 ID。",
                "key_warning": key_note, "hint": hint, "count": len(fallback)}
    try:
        headers = extra_headers(e) if e["api_key"] else {"Content-Type": "application/json"}
        timeout = min(20.0, max(5.0, float(e.get("timeout") or 120)))
        with httpx.Client(**client_kwargs(e)) as client:
            resp = client.get(f"{base}/models", headers=headers, timeout=timeout)
        status = resp.status_code
        if status in (401, 403):
            detail = (key_note + " " if key_note else "") + (hint + " " if hint else "")
            raise RuntimeError(f"密钥被拒绝（HTTP {status}）。{detail}"
                               f"服务端返回：{resp.text[:160]}")
        if status in (404, 405):
            raise RuntimeError(
                f"该服务商不提供 /models 列表（HTTP {status}）；可直接手动输入模型名。"
                + (f" 服务端返回：{resp.text[:120]}" if resp.text else ""))
        if status >= 400:
            raise RuntimeError(f"HTTP {status}：{resp.text[:200]}")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise RuntimeError(f"/models 返回的不是 JSON：{resp.text[:160]}") from exc
        models = _models_from_payload(payload)
        if not models:
            raise RuntimeError("该端点返回的模型列表为空")
        if isinstance(cache, dict):
            cache[cache_key] = {"ts": time.time(), "models": models}
            _write_json(p_models_cache(), cache)
        return {"models": models, "source": "live", "error": "",
                "count": len(models), "key_warning": key_note, "hint": hint}
    except Exception as exc:
        return {"models": fallback, "source": "presets",
                "error": f"在线拉取模型列表失败（{exc}）。已展示内置常用模型名；可直接手动输入模型 ID。",
                "key_warning": key_note, "hint": hint, "count": len(fallback)}


def fetch_local_models(force: bool = False) -> dict[str, Any]:
    """Discover models from the independent local endpoint."""
    e = local_effective()
    base = normalize_base_url(e["base_url"])
    cache = _read_json(p_models_cache(), {})
    cache_key = f"local|{base}"
    cached = cache.get(cache_key) if isinstance(cache, dict) else None
    if isinstance(cached, dict) and cached.get("models") and not force \
            and time.time() - cached.get("ts", 0) < 600:
        return {"models": cached["models"], "source": "cache", "error": "",
                "count": len(cached["models"])}
    headers = {"Content-Type": "application/json"}
    if e["api_key"]:
        headers["Authorization"] = f"Bearer {e['api_key']}"
    try:
        timeout = min(8.0, max(2.0, float(e.get("timeout") or 120)))
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            resp = client.get(f"{base}/models", headers=headers)
        if resp.status_code in (401, 403):
            raise RuntimeError(f"本地端点拒绝密钥（HTTP {resp.status_code}）")
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code}：{resp.text[:160]}")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise RuntimeError(f"/models 返回的不是 JSON：{resp.text[:120]}") from exc
        models = _models_from_payload(payload)
        if not models:
            raise RuntimeError("本地端点返回的模型列表为空")
        if isinstance(cache, dict):
            cache[cache_key] = {"ts": time.time(), "models": models}
            _write_json(p_models_cache(), cache)
        return {"models": models, "source": "live", "error": "", "count": len(models)}
    except Exception as exc:
        return {"models": [], "source": "local", "error":
                f"无法读取本地模型列表（{exc}）。请确认本地服务已启动，或直接输入模型 ID。",
                "count": 0}


def _friendly_http_error(exc: Exception, e: dict[str, Any]) -> str:
    text = str(exc)
    if "timed out" in text.lower():
        return f"连接超时：请检查网络、代理或把超时时间调大。原始信息：{text[:160]}"
    if "proxy" in text.lower() or "connect" in text.lower():
        return f"无法连接到 {e['base_url']}：请检查网络、代理设置与 base_url。原始信息：{text[:160]}"
    return text


def test_connection(with_chat: bool = False) -> dict[str, Any]:
    """Non-destructive connectivity check; with_chat sends one tiny request."""
    e = effective()
    result: dict[str, Any] = {"ok": False, "mode": "mock" if is_mock() else "live",
                              "provider": e["label"], "base_url": e["base_url"],
                              "model": e["model"], "steps": []}
    if is_mock():
        result["error"] = "当前为离线模拟模式，不会发出网络请求。请关闭「离线模拟」并填写 API key 后再测试。"
        return result
    if not e["api_key"] and not keyless_local(e["provider"], e["base_url"]):
        result["error"] = "尚未配置 API key。"
        return result
    warning = key_warning(e["api_key"], e["model"])
    hint = provider_model_hint(e["provider"], e["model"])
    if warning:
        result["key_warning"] = warning
        result["model_hint"] = hint
        result["error"] = warning + " 请先改正密钥字段，再测试连接。"
        return result
    if hint:
        result["model_hint"] = hint
    if not e["model"]:
        result["error"] = ("尚未指定模型名。OpenRouter 等网关必须明确指定模型（例如 "
                           "openai/gpt-4o-mini），否则调用会被拒绝。")
        return result
    if model_warning(e["model"]):
        result["error"] = model_warning(e["model"])
        return result
    started = time.time()
    try:
        timeout = min(20.0, max(5.0, float(e.get("timeout") or 120)))
        with httpx.Client(**client_kwargs(e)) as client:
            r = client.get(f"{e['base_url']}/models", headers=extra_headers(e),
                           timeout=timeout)
        ok = r.status_code < 400
        count = 0
        if ok:
            try:
                count = len(_models_from_payload(r.json()))
            except ValueError:
                count = 0
        detail = f"HTTP {r.status_code}"
        if ok:
            detail += f"，发现 {count} 个模型"
        else:
            detail += f"：{r.text[:160]}"
            if r.status_code in (401, 403):
                detail += "（密钥被拒绝；请检查 API key 是否填对、是否已过期）"
        result["steps"].append({"step": "GET /models", "ok": ok, "detail": detail})
        if not ok:
            result["error"] = ("模型列表接口不可用。"
                               + (warning or hint or "请检查密钥与 base_url。"))
            return result
        if with_chat:
            # A reasoning model may spend this whole budget on hidden reasoning,
            # so ask for enough room and report usage rather than an empty reply.
            body = {"model": e["model"],
                    "messages": [{"role": "user",
                                  "content": "Reply with the single word: ok"}],
                    "max_tokens": 256, "temperature": 0}
            with httpx.Client(**client_kwargs(e)) as client:
                c = client.post(f"{e['base_url']}/chat/completions",
                                headers=extra_headers(e), json=body,
                                timeout=min(60.0, max(10.0, float(e.get("timeout") or 120))))
            chat_ok = c.status_code < 400
            detail = f"HTTP {c.status_code}"
            usage: dict[str, Any] = {}
            if chat_ok:
                try:
                    data = c.json()
                    usage = data.get("usage", {}) or {}
                    message = (data.get("choices") or [{}])[0].get("message") or {}
                    content = message.get("content") or ""
                    reasoning = message.get("reasoning") or ""
                    detail += "，模型回复：" + (str(content)[:60] or "（空）")
                    if not str(content).strip() and reasoning:
                        detail += "；这是推理模型，可见回答为空，但推理已产生"
                except Exception:
                    detail += "，已收到响应"
                if usage:
                    detail += (f"；tokens in={usage.get('prompt_tokens') or usage.get('input_tokens') or 0}"
                               f" out={usage.get('completion_tokens') or usage.get('output_tokens') or 0}")
            else:
                detail += f"：{c.text[:200]}"
            result["steps"].append({"step": "POST /chat/completions（极短测试请求）",
                                    "ok": chat_ok, "detail": detail})
            result["chat_ok"] = chat_ok
            if usage:
                result["usage"] = usage
            if not chat_ok:
                result["error"] = ("模型调用失败，通常是模型名不存在、该模型不支持当前账户"
                                   "或网关参数不兼容。" + (" " + hint if hint else ""))
                return result
        result["ok"] = True
        result["elapsed_ms"] = int((time.time() - started) * 1000)
        return result
    except Exception as exc:
        result["error"] = _friendly_http_error(exc, e)
        return result
