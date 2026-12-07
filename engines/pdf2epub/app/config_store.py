"""GUI 的配置持久化：只改 AI 段，保留其他 YAML 段。"""

from __future__ import annotations

import os
from pathlib import Path

import yaml

from .config import Config


def config_path(cfg: Config) -> Path:
    """与 Config.load() 一致的 config.yaml 位置；不存在时放在 base_dir。"""
    override = os.environ.get("IP2E_CONFIG", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (cfg.base_dir / "config.yaml").resolve()


def save_ai(cfg: Config, path: str | Path | None = None) -> Path:
    target = Path(path) if path else config_path(cfg)
    raw: dict = {}
    if target.is_file():
        loaded = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
        if isinstance(loaded, dict):
            raw = loaded
    ai = raw.setdefault("ai", {})
    ai.update({
        "base_url": cfg.ai.base_url,
        "model": cfg.ai.model,
        "vision_model": cfg.ai.vision_model,
        "api_key_env": cfg.ai.api_key_env,
        "temperature": cfg.ai.temperature,
        "max_tokens": cfg.ai.max_tokens,
        "enable_vision_review": cfg.ai.enable_vision_review,
        "auto_oneclick": cfg.ai.auto_oneclick,
    })
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False),
                      encoding="utf-8")
    return target
