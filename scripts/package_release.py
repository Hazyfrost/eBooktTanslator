"""Build a clean, self-contained release folder for the ebook translator.

Usage: .venv/Scripts/python.exe scripts/package_release.py
The output is release/ebook-translator-<version>/ plus a zip.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION = "0.1.2"
OUT = ROOT / "release"
NAME = f"ebook-translator-{VERSION}"
DEST = OUT / NAME

BLANK_CONNECTION = {
    "provider": "openrouter",
    "base_url": "",
    "model": "openai/gpt-4o-mini",
    "fallback_models": [],
    "vision_model": "",
    "api_key": "",
    "mock": False,
    "proxy": "",
    "local_enabled": False,
    "local_base_url": "",
    "local_model": "",
    "local_api_key": "",
    "site_url": "",
    "site_title": "",
}

INSTALL_BAT = (
    "@echo off\r\n"
    'cd /d "%~dp0"\r\n'
    "python -m venv .venv\r\n"
    ".venv\\Scripts\\python.exe -m pip install -r requirements.txt\r\n"
    "pause\r\n"
)

SKIP_NAMES = {"__pycache__", ".pytest_cache", ".mypy_cache", "node_modules",
              "docs", "AGENTS.md", "HANDOFF.md", "handoff"}
SKIP_SUFFIX = {".pyc", ".pyo", ".log"}
PDF2EPUB_SKIP_NAMES = {"ocr-venv", "mineru-venv", ".venv", "venv",
                       "models", "output", "tmp", "logs"}
BUILD_ONLY = {
    "setuptools", "pkg_resources", "PyInstaller", "pyinstaller",
    "pyinstaller_hooks_contrib", "pyinstaller-hooks-contrib",
    "altgraph", "clr_loader", "pythonnet", "bottle", "wheel",
    "_pyinstaller_hooks_contrib", "pyinstaller_hooks_contrib",
}


def ignore(dirname: str, names: list[str]):
    out = set()
    for name in names:
        if name in SKIP_NAMES or name in BUILD_ONLY:
            out.add(name)
        elif name.endswith(tuple(SKIP_SUFFIX)):
            out.add(name)
    return out


def ignore_pdf2epub(dirname: str, names: list[str]):
    out = ignore(dirname, names)
    for name in names:
        if name in PDF2EPUB_SKIP_NAMES:
            out.add(name)
    return out


def copy_tree(src: Path, dst: Path, ignore_all: bool = True) -> None:
    shutil.copytree(src, dst, dirs_exist_ok=True,
                    ignore=ignore if ignore_all else None)


def write_install_bat(path: Path) -> None:
    path.write_bytes(INSTALL_BAT.encode("utf-8"))


def write_readme(path: Path) -> None:
    path.write_text(
        "电子书翻译台 0.1.2 发布说明\n"
        "==============================\n\n"
        "双击运行「电子书翻译台.exe」即可。\n\n"
        "首次使用\n"
        "1. 双击「电子书翻译台.exe」：若未安装 Python 会提示并可一键自动下载安装；\n"
        "2. 自动安装不可用时，双击「首次安装依赖.bat」创建运行环境并安装依赖；\n"
        "3. 打开程序后，在「设置 - 模型」中填写自己的 API Key 与接口地址。\n\n"
        "说明\n"
        "- 本发布包不含任何个人书目、模板或本机配置，全部为空白初始状态；\n"
        "- 不含本机虚拟环境，需按第 1 步自行安装依赖；\n"
        "- 如需 EPUB 转换，请自行安装 Calibre 并在设置中指定其路径。\n",
        encoding="utf-8")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        # New files inherit the destination's integrity label. Make the release
        # parent Medium before copying; otherwise every copied exe is Low and
        # cannot be started by double-click.
        subprocess.run(["icacls", str(OUT), "/setintegritylevel", "Medium"],
                       check=False, timeout=30)
    if DEST.exists():
        if os.name == "nt":
            subprocess.run(["icacls", str(DEST), "/setintegritylevel", "Medium",
                            "/T", "/C"], check=False, timeout=180)
        shutil.rmtree(DEST, ignore_errors=True)
    DEST.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        subprocess.run(["icacls", str(DEST), "/setintegritylevel", "Medium"],
                       check=False, timeout=30)

    # Runtime payload
    copy_tree(ROOT / "app", DEST / "app")
    copy_tree(ROOT / "assets", DEST / "assets")
    pdf2epub_src = ROOT / "engines" / "pdf2epub"
    if pdf2epub_src.is_dir():
        shutil.copytree(pdf2epub_src, DEST / "engines" / "pdf2epub",
                        dirs_exist_ok=True, ignore=ignore_pdf2epub)
    (DEST / "native_window").mkdir(parents=True, exist_ok=True)
    for name in ("EbookTranslatorWindow.exe", "WebView2Loader.dll",
                 "Microsoft.Web.WebView2.Core.dll",
                 "Microsoft.Web.WebView2.WinForms.dll"):
        src = ROOT / "native_window" / name
        if src.is_file():
            shutil.copy2(src, DEST / "native_window" / name)
    for name in ("run.py", "launcher.py", "requirements.txt", "pyproject.toml",
                 ".env.example", "电子书翻译台.exe"):
        src = ROOT / name
        if src.is_file():
            shutil.copy2(src, DEST / name)

    # NOTE: the local .venv is intentionally NOT packaged (it embeds absolute
    # machine paths and is not portable). Users create it via 首次安装依赖.bat.

    # Blank, sanitized user data (no personal projects / templates / references)
    data_dst = DEST / "data"
    data_dst.mkdir(parents=True, exist_ok=True)
    (data_dst / "projects").mkdir(parents=True, exist_ok=True)
    (data_dst / "connection.json").write_text(
        json.dumps(BLANK_CONNECTION, ensure_ascii=False, indent=2), encoding="utf-8")

    write_install_bat(DEST / "首次安装依赖.bat")
    write_readme(DEST / "发布说明.txt")
    if os.name == "nt":
        subprocess.run(["icacls", str(DEST), "/setintegritylevel", "Medium",
                        "/T", "/C"], check=False, timeout=180)
    archive = OUT / f"{NAME}.zip"
    archive.unlink(missing_ok=True)
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
        for p in DEST.rglob("*"):
            if p.is_file():
                z.write(p, p.relative_to(OUT))
    if os.name == "nt" and archive.is_file():
        subprocess.run(["icacls", str(archive), "/setintegritylevel", "Medium"],
                       check=False, timeout=30)
    print("OK", DEST)
    print("ZIP", archive, archive.stat().st_size // (1024 * 1024), "MB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
