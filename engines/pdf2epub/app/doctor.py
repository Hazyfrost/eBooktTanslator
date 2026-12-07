"""Environment self-check for Intelligent PDF to EPUB.

`doctor` answers one question before any conversion runs: can this machine do
the work, and if not, exactly which component is missing? It only reads the
environment — it never installs or changes anything.
"""

from __future__ import annotations

import ctypes
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from .config import Config

OK, WARN, FAIL = "ok", "warn", "fail"

_PADDLE_PROBE = r"""
import json, sys
info = {}
try:
    import paddle
    info["paddle"] = paddle.__version__
    info["cuda_build"] = bool(paddle.device.is_compiled_with_cuda())
    info["device"] = str(paddle.device.get_device())
except Exception as exc:
    info["paddle_error"] = f"{type(exc).__name__}: {exc}"
try:
    import paddleocr
    info["paddleocr"] = paddleocr.__version__
except Exception as exc:
    info["paddleocr_error"] = f"{type(exc).__name__}: {exc}"
print("@@PADDLE@@" + json.dumps(info, ensure_ascii=False))
"""


@dataclass
class Check:
    id: str
    label: str
    status: str
    detail: str
    fix: str = ""
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status != FAIL


@dataclass
class DoctorReport:
    checks: list[Check]
    config_warnings: list[str] = field(default_factory=list)

    @property
    def failures(self) -> list[Check]:
        return [check for check in self.checks if check.status == FAIL]

    @property
    def warnings(self) -> list[Check]:
        return [check for check in self.checks if check.status == WARN]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": not self.failures,
            "summary": {
                "ok": sum(1 for c in self.checks if c.status == OK),
                "warn": len(self.warnings),
                "fail": len(self.failures),
            },
            "checks": [
                {"id": c.id, "label": c.label, "status": c.status,
                 "detail": c.detail, "fix": c.fix, "data": c.data}
                for c in self.checks
            ],
            "config_warnings": self.config_warnings,
        }


class Probe:
    """Thin, replaceable wrapper so tests never touch the real machine."""

    def __init__(self, *, system: str | None = None,
                 python_version: tuple[int, ...] | None = None,
                 env: dict[str, str] | None = None) -> None:
        self.system = system or platform.system()
        self.python_version = python_version or tuple(sys.version_info[:3])
        self.env = env if env is not None else dict(os.environ)

    def which(self, command: str) -> str | None:
        return shutil.which(command)

    def run(self, args: Sequence[str], timeout: float = 20.0) -> tuple[int, str, str]:
        try:
            proc = subprocess.run(
                list(args), capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=timeout, check=False,
            )
            return proc.returncode, proc.stdout or "", proc.stderr or ""
        except (OSError, subprocess.TimeoutExpired) as exc:
            return 127, "", f"{type(exc).__name__}: {exc}"

    def memory_gb(self) -> float | None:
        # ``ctypes.windll`` only exists on Windows; guard on sys.platform so this
        # probe never touches it on Linux/macOS (where it would raise AttributeError).
        if sys.platform == "win32":
            class _MemoryStatus(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            status = _MemoryStatus()
            status.dwLength = ctypes.sizeof(_MemoryStatus)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return round(status.ullTotalPhys / 1024 ** 3, 1)
        try:
            return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 3, 1)
        except (AttributeError, ValueError, OSError):
            return None


def run_doctor(config: Config | None = None, probe: Probe | None = None) -> DoctorReport:
    cfg = config or Config.load()
    probe = probe or Probe()
    checks: list[Check] = []

    checks.append(_check_platform(probe))
    checks.append(_check_python(probe))
    checks.append(_check_memory(probe))
    checks.append(_check_disk(cfg))
    checks.append(_check_gpu(probe))
    checks.append(_check_paddle(cfg, probe))
    checks.append(_check_mineru(cfg, probe))
    checks.append(_check_pdf_repair(cfg, probe))
    checks.append(_check_epubcheck(cfg, probe))
    checks.append(_check_writable(cfg))
    return DoctorReport(checks=checks, config_warnings=_safe_warnings(cfg))


def _check_platform(probe: Probe) -> Check:
    if probe.system == "Windows":
        return Check("platform", "操作系统", OK, f"Windows ({platform.release()})")
    return Check("platform", "操作系统", WARN,
                 f"当前 {probe.system}；软件面向 Windows，其他平台仅开发调试可用",
                 fix="在 Windows 11 上运行，或使用 WSL2（性能与路径行为会不同）")


def _check_python(probe: Probe) -> Check:
    version = ".".join(str(part) for part in probe.python_version)
    major, minor = probe.python_version[:2]
    if (major, minor) < (3, 11):
        return Check("python", "Python", FAIL, f"{version} 过低",
                     fix="安装 Python 3.11–3.13（推荐 3.13，已用 PaddleOCR 3.7 验证）")
    if (major, minor) >= (3, 14):
        return Check("python", "Python", WARN, f"{version} 未验证",
                     fix="使用 3.13.x；3.14 尚无 PaddlePaddle 兼容轮子")
    return Check("python", "Python", OK, version)


def _check_memory(probe: Probe) -> Check:
    gb = probe.memory_gb()
    if gb is None:
        return Check("memory", "内存", WARN, "无法读取物理内存")
    if gb < 8:
        return Check("memory", "内存", WARN, f"{gb} GB",
                     fix="建议 ≥16 GB；整本 500 页扫描件会同时驻留页面图与 OCR 结果")
    return Check("memory", "内存", OK, f"{gb} GB")


def _check_disk(cfg: Config) -> Check:
    try:
        usage = shutil.disk_usage(cfg.resolve(cfg.app.data_dir).anchor or Path.cwd())
    except OSError as exc:
        return Check("disk", "磁盘", WARN, f"无法读取磁盘信息: {exc}")
    free = usage.free / 1024 ** 3
    if free < 10:
        return Check("disk", "磁盘空间", FAIL, f"仅剩 {free:.1f} GB",
                     fix="清理磁盘；整本扫描项目（含中间图）可达数 GB")
    if free < 30:
        return Check("disk", "磁盘空间", WARN, f"剩余 {free:.1f} GB",
                     fix="建议 ≥30 GB，尤其是 500–1000 页扫描书")
    return Check("disk", "磁盘空间", OK, f"剩余 {free:.1f} GB")


def _check_gpu(probe: Probe) -> Check:
    code, out, err = probe.run(
        ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"])
    if code != 0:
        return Check("gpu", "NVIDIA GPU", WARN, "未检测到 nvidia-smi",
                     fix="CPU 可运行；若需 GPU 加速，安装驱动并确认 CUDA 版本与 Paddle 轮子匹配")
    first = (out or "").strip().splitlines()[0] if out.strip() else ""
    return Check("gpu", "NVIDIA GPU", OK, first or "已检测到", data={"raw": first})


def _check_paddle(cfg: Config, probe: Probe) -> Check:
    python = cfg.resolve(cfg.ocr.python)
    if not python.is_file():
        return Check("paddle", "PaddleOCR / PP-OCRv6", FAIL, f"OCR 解释器不存在: {python}",
                     fix="创建独立 venv 并安装 paddlepaddle==3.3.1、paddleocr==3.7.0；"
                         "在 config.yaml 把 ocr.python 指向它的 python.exe")
    code, out, err = probe.run([str(python), "-c", _PADDLE_PROBE], timeout=120)
    marker = "@@PADDLE@@"
    line = next((ln for ln in out.splitlines() if ln.startswith(marker)), "")
    if code != 0 or not line:
        return Check("paddle", "PaddleOCR / PP-OCRv6", FAIL,
                     f"无法导入 PaddleOCR: {(err or out).strip()[-300:]}",
                     fix="在该 venv 中安装/修复 paddlepaddle 与 paddleocr，然后重跑 doctor")
    info = json.loads(line[len(marker):])
    missing = [k for k in ("paddle", "paddleocr") if k not in info]
    if missing:
        return Check("paddle", "PaddleOCR / PP-OCRv6", FAIL,
                     f"缺少 {', '.join(missing)}: {info}", fix="安装对应依赖")
    device = cfg.ocr.device
    cuda = bool(info.get("cuda_build"))
    if device == "gpu" and not cuda:
        return Check("paddle", "PaddleOCR / PP-OCRv6", FAIL,
                     f"paddle {info['paddle']} 为 CPU 版，但配置要求 GPU",
                     fix="安装 GPU 版 paddlepaddle（需匹配 CUDA），或把 ocr.device 改为 cpu")
    detail = (f"paddle {info['paddle']} / paddleocr {info['paddleocr']} / "
              f"{'GPU build' if cuda else 'CPU build'} / "
              f"device {info.get('device', '?')} / model {cfg.ocr.model}")
    return Check("paddle", "PaddleOCR / PP-OCRv6", OK, detail,
                 data={"model": cfg.ocr.model, "cuda_build": cuda,
                       "device": info.get("device", "")})


def _check_mineru(cfg: Config, probe: Probe) -> Check:
    cli = cfg.resolve(cfg.parser.cli)
    # MinerU is an OPTIONAL enhancement: a pure Paddle pipeline (``parse --no-mineru``)
    # is a fully supported mode, so a missing/broken CLI is a WARN, never a FAIL.
    if not cli.is_file():
        return Check("mineru", "MinerU", WARN, f"CLI 不存在: {cli}",
                     fix="安装 MinerU 4.2.x 到独立 venv（Windows 用 onnxruntime-directml），"
                         "并把 parser.cli 指向 mineru-kit.exe")
    code, out, err = probe.run([str(cli), "version"], timeout=60)
    text = (out or err).strip()
    if code != 0:
        return Check("mineru", "MinerU", WARN, f"`mineru-kit version` 失败: {text[-300:]}",
                     fix="检查 venv 是否完整；重装 mineru 4.x")
    version = next((ln.strip() for ln in text.splitlines() if "MinerU" in ln), text[:80])
    return Check("mineru", "MinerU", OK,
                 f"{version} / tier={cfg.parser.tier} / ocr_mode={cfg.parser.ocr_mode}")


def _check_pdf_repair(cfg: Config, probe: Probe) -> Check:
    try:
        import pikepdf  # noqa: F401

        pikepdf_version = getattr(__import__("pikepdf"), "__version__", "")
        found = [f"pikepdf {pikepdf_version}".strip()]
        status = OK
    except ImportError:
        found, status = [], WARN
    qpdf = probe.which("qpdf")
    if qpdf:
        found.append(f"qpdf {qpdf}")
    if not found:
        return Check("pdf_repair", "PDF 修复工具", WARN, "未找到 pikepdf / qpdf",
                     fix="pip install pikepdf（阶段 2 必需）；qpdf 可选，用于更底层的结构修复")
    return Check("pdf_repair", "PDF 修复工具", status, " / ".join(found))


def _check_epubcheck(cfg: Config, probe: Probe) -> Check:
    jar = cfg.resolve(cfg.epub.epubcheck)
    java = probe.which("java")
    if jar.is_file() and java:
        return Check("epubcheck", "EPUBCheck", OK, f"{jar} + {java}")
    missing = []
    if not jar.is_file():
        missing.append(f"jar 不存在: {jar}")
    if not java:
        missing.append("java 不在 PATH")
    return Check("epubcheck", "EPUBCheck", WARN, "；".join(missing),
                 fix="安装 JRE 17+ 并下载 EPUBCheck，放到 tools/epubcheck/（阶段 6 必需）")


def _check_writable(cfg: Config) -> Check:
    problems: list[str] = []
    for label, path in (("项目目录", cfg.app.data_dir), ("日志目录", cfg.app.log_dir),
                        ("输出目录", cfg.app.output_dir)):
        target = cfg.resolve(path)
        try:
            target.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=target, prefix=".write-test-", delete=True):
                pass
        except OSError as exc:
            problems.append(f"{label} {target}: {exc}")
    if problems:
        return Check("writable", "目录可写", FAIL, "；".join(problems),
                     fix="检查目录权限或把路径改到当前用户可写的位置")
    return Check("writable", "目录可写", OK, "projects / logs / output 均可写")


def _safe_warnings(cfg: Config) -> list[str]:
    try:
        return cfg.warnings()
    except Exception as exc:  # a broken path must not crash the report
        return [f"配置检查失败: {exc}"]


def render_text(report: DoctorReport) -> str:
    icons = {OK: "[ OK ]", WARN: "[WARN]", FAIL: "[FAIL]"}
    lines = ["Intelligent PDF to EPUB - environment check", ""]
    for check in report.checks:
        lines.append(f"{icons.get(check.status, '[????]')} {check.label}: {check.detail}")
        if check.fix and check.status != OK:
            lines.append(f"         -> {check.fix}")
    if report.config_warnings:
        lines.append("")
        lines.append("配置警告:")
        lines.extend(f"  - {warning}" for warning in report.config_warnings)
    lines.append("")
    summary = report.to_dict()["summary"]
    lines.append(f"结果: {summary['ok']} 通过 / {summary['warn']} 警告 / {summary['fail']} 失败")
    return "\n".join(lines)
