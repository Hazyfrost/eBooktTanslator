"""Typed configuration for Intelligent PDF to EPUB.

Priority (low to high): built-in defaults < YAML file < environment variables.

Environment variables use ``IP2E_<SECTION>__<FIELD>`` with a double underscore,
e.g. ``IP2E_OCR__MODEL=PP-OCRv6_small`` or ``IP2E_AI__BASE_URL=...``. Values are
parsed as YAML scalars, so ``true``/``4``/``[a, b]`` work as expected.

API keys are never stored in YAML or logs: only the *name* of an environment
variable is configured (``ai.api_key_env``).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

ENV_PREFIX = "IP2E_"
CONFIG_ENV = "IP2E_CONFIG"

_SECRET_HINTS = ("key", "secret", "token", "password")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class AppSection(_Model):
    data_dir: Path = Path("projects")
    log_dir: Path = Path("logs")
    output_dir: Path = Path("output")
    cache_dir: Path = Path("cache")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    # Keep intermediate artifacts so a failed stage can resume without redoing
    # OCR/MinerU work (see PLAN §7.2).
    keep_intermediates: bool = True


class OcrSection(_Model):
    engine: Literal["paddle_v6"] = "paddle_v6"
    model: Literal["PP-OCRv6_medium", "PP-OCRv6_small", "PP-OCRv6_tiny"] = "PP-OCRv6_medium"
    lang: str = "ch"
    device: Literal["cpu", "gpu"] = "cpu"
    # Dedicated interpreter: PaddlePaddle/PaddleOCR live in their own venv so the
    # desktop app's dependency tree stays clean.
    python: Path = Field(
        default_factory=lambda: Path(
            "ocr-venv/Scripts/python.exe" if os.name == "nt" else "ocr-venv/bin/python"
        )
    )
    batch_size: int = Field(default=4, ge=1, le=64)
    min_confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    retry_confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    reocr_max_lines: int = Field(default=25, ge=1, le=200)
    max_side: int = Field(default=4000, ge=800)


class ParserSection(_Model):
    engine: Literal["mineru"] = "mineru"
    cli: Path = Field(
        default_factory=lambda: Path(
            "mineru-venv/Scripts/mineru-kit.exe" if os.name == "nt" else "mineru-venv/bin/mineru-kit"
        )
    )
    # 自包含模型目录；存在时以 MINERU_HOME 传给子进程，避免写用户目录。
    home: Path = Path("models/mineru_home")
    tier: Literal["flash", "basic", "standard", "advanced"] = "basic"
    ocr_mode: Literal["auto", "txt", "ocr"] = "auto"
    timeout_sec: int = Field(default=1800, ge=60)
    # 无输出且无文件进度超过该秒数即判定卡死并终止（15–600s）。
    idle_timeout_sec: int = Field(default=90, ge=15, le=600)
    # MinerU's bundled OCR is PP-OCRv6 small/tiny without confidence; it is used
    # for layout only unless this is enabled for a fallback cross-check.
    use_bundled_ocr_as_text: bool = False


class ImageSection(_Model):
    enabled: bool = True
    dpi: int = Field(default=250, ge=150, le=600)
    profile: Literal["light", "old_book", "aggressive"] = "old_book"
    deskew: bool = True
    denoise: bool = True
    shadow_removal: bool = True
    dewarp: bool = False  # expensive; enabled per-page only when quality analysis asks
    sauvola: bool = False
    preserve_original: bool = True


class SpreadSection(_Model):
    enabled: bool = True
    threshold: float = Field(default=0.45, ge=0.0, le=1.0)
    min_aspect: float = Field(default=1.1, ge=0.8, le=2.0)
    skip_first_page: bool = True  # 首页通常是封面，默认不分割
    deskew: bool = True
    seam_margin_ratio: float = Field(default=0.002, ge=0.0, le=0.02)


class AiSection(_Model):
    provider: Literal["openai_compatible"] = "openai_compatible"
    base_url: str = "https://api.openai.com/v1"
    model: str = ""
    vision_model: str = ""
    api_key_env: str = "IP2E_API_KEY"
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=4096, ge=256)
    timeout_sec: int = Field(default=120, ge=10)
    max_retries: int = Field(default=3, ge=0, le=10)
    context_chars: int = Field(default=6000, ge=1000)
    concurrency: int = Field(default=2, ge=1, le=16)
    budget_usd: float = Field(default=0.0, ge=0.0)  # 0 = unlimited
    auto_threshold: float = Field(default=0.85, ge=0.0, le=1.0)
    review_threshold: float = Field(default=0.65, ge=0.0, le=1.0)
    max_change_ratio: float = Field(default=0.25, ge=0.0, le=1.0)
    price_in_per_1k: float = Field(default=0.0, ge=0.0)
    price_out_per_1k: float = Field(default=0.0, ge=0.0)
    # Round 4 (image re-check) is optional because not every provider is multimodal.
    enable_vision_review: bool = True
    # GUI 一键流水线是否在结构后自动运行 AI 校对（默认关闭，避免意外费用）。
    auto_oneclick: bool = False


class EpubSection(_Model):
    language: str = "zh"
    stylesheet: Literal["classic", "modern"] = "classic"
    preserve_pdf_layout: bool = False
    run_epubcheck: bool = True
    java: Path = Path("")  # 留空则用 PATH，或自动找 tools/jre/*/bin/java.exe
    epubcheck: Path = Path("tools/epubcheck/epubcheck.jar")


class QualitySection(_Model):
    min_page_char_ratio: float = Field(default=0.35, ge=0.0, le=1.0)
    max_duplicate_ratio: float = Field(default=0.05, ge=0.0, le=1.0)
    footnote_link_required: bool = True
    fail_on_epubcheck_error: bool = True


class Config(_Model):
    app: AppSection = Field(default_factory=AppSection)
    ocr: OcrSection = Field(default_factory=OcrSection)
    parser: ParserSection = Field(default_factory=ParserSection)
    image: ImageSection = Field(default_factory=ImageSection)
    ai: AiSection = Field(default_factory=AiSection)
    spread: SpreadSection = Field(default_factory=SpreadSection)
    epub: EpubSection = Field(default_factory=EpubSection)
    quality: QualitySection = Field(default_factory=QualitySection)

    base_dir: Path = Field(default_factory=Path.cwd, exclude=True)

    # ------------------------------------------------------------------ load
    @classmethod
    def load(cls, path: str | Path | None = None) -> "Config":
        config_path = _resolve_config_path(path)
        data: dict[str, Any] = {}
        if config_path is not None:
            raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
            if not isinstance(raw, dict):
                raise ValueError(f"配置文件顶层必须是映射: {config_path}")
            data = raw
            base = config_path.parent
        else:
            base = Path.cwd()
        data = _apply_env(data)
        try:
            cfg = cls.model_validate(data)
        except ValidationError as exc:  # keep the location of the bad key
            raise ValueError(f"配置无效:\n{exc}") from exc
        cfg.base_dir = base
        return cfg

    # ------------------------------------------------------------- helpers
    def resolve(self, path: Path) -> Path:
        """Resolve a configured path relative to the config file's directory."""
        return path if path.is_absolute() else (self.base_dir / path)

    def ensure_dirs(self) -> None:
        for section in (self.app.data_dir, self.app.log_dir, self.app.output_dir,
                        self.app.cache_dir):
            self.resolve(section).mkdir(parents=True, exist_ok=True)

    def to_dict(self, *, redact: bool = True) -> dict[str, Any]:
        data = self.model_dump(mode="json", exclude={"base_dir"})
        return _redact(data) if redact else data

    def api_key(self) -> str | None:
        env = self.ai.api_key_env.strip()
        return os.environ.get(env) if env else None

    def warnings(self) -> list[str]:
        issues: list[str] = []
        if self.ai.model and not self.api_key():
            issues.append(
                f"AI 已配置模型 {self.ai.model}，但环境变量 {self.ai.api_key_env} 未设置；"
                "需要 AI 校对的阶段会失败。")
        for label, path in (("OCR 解释器", self.ocr.python), ("MinerU CLI", self.parser.cli)):
            if not self.resolve(path).exists():
                issues.append(f"{label}不存在: {self.resolve(path)}")
        return issues


def _resolve_config_path(path: str | Path | None) -> Path | None:
    if path:
        candidate = Path(path).expanduser()
        if not candidate.is_file():
            raise FileNotFoundError(f"配置文件不存在: {candidate}")
        return candidate
    env = os.environ.get(CONFIG_ENV)
    if env:
        candidate = Path(env).expanduser()
        if candidate.is_file():
            return candidate
    default = Path.cwd() / "config.yaml"
    return default if default.is_file() else None


def _apply_env(data: dict[str, Any]) -> dict[str, Any]:
    """Merge ``IP2E_SECTION__FIELD`` variables into the YAML dict."""
    result = {key: (value.copy() if isinstance(value, dict) else value)
              for key, value in data.items()}
    for name, raw in os.environ.items():
        if not name.startswith(ENV_PREFIX) or name == CONFIG_ENV:
            continue
        parts = name[len(ENV_PREFIX):].lower().split("__")
        if len(parts) != 2 or not all(parts):
            continue
        section, field = parts
        try:
            value = yaml.safe_load(raw)
        except yaml.YAMLError:
            value = raw
        bucket = result.setdefault(section, {})
        if not isinstance(bucket, dict):
            raise ValueError(f"环境变量 {name} 无法覆盖非映射配置节 {section}")
        bucket[field] = value
    return result


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, val in value.items():
            lowered = str(key).lower()
            # ``api_key_env`` names an environment variable; it is not a secret.
            is_secret = (any(h in lowered for h in _SECRET_HINTS)
                         and not lowered.endswith("_env"))
            result[key] = "***" if (is_secret and val) else _redact(val)
        return result
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value
