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
VERSION = "0.3.0"
OUT = ROOT / "release"
NAME = f"ebook-translator-{VERSION}"
DEST = OUT / NAME

SKIP_NAMES = {"__pycache__", ".pytest_cache", ".mypy_cache", "node_modules"}
SKIP_SUFFIX = {".pyc", ".pyo", ".log"}
BUILD_ONLY = {
    "pip", "setuptools", "pkg_resources", "PyInstaller", "pyinstaller",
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


def copy_tree(src: Path, dst: Path, ignore_all: bool = True) -> None:
    shutil.copytree(src, dst, dirs_exist_ok=True,
                    ignore=ignore if ignore_all else None)


def prune_venv(path: Path) -> None:
    sp = path / "Lib" / "site-packages"
    if not sp.is_dir():
        return
    for child in list(sp.iterdir()):
        if child.name in BUILD_ONLY:
            shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(missing_ok=True)
        elif any(child.name.startswith(b + "-") or child.name.startswith(b + ".")
                 for b in BUILD_ONLY):
            shutil.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(missing_ok=True)
    scripts = path / "Scripts"
    if scripts.is_dir():
        for child in list(scripts.iterdir()):
            if child.name.lower().startswith(("pip", "pyinstaller")):
                child.unlink(missing_ok=True)


def portable_project(src: Path, dst: Path) -> None:
    copy_tree(src, dst)
    # Derived caches and rollback history are not needed in a release.
    for name in ("history", "report.json", "task.json", "outline.json",
                 "outline_history.json", "term_hints.json"):
        target = dst / name
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        else:
            target.unlink(missing_ok=True)
    manuscript = dst / "manuscript.json"
    if manuscript.is_file():
        try:
            data = json.loads(manuscript.read_text(encoding="utf-8"))
            if data.get("source_epub"):
                data["source_epub"] = "original.epub"
            layout = data.get("layout")
            if isinstance(layout, dict):
                original = str(layout.get("original_container", "") or "")
                if original:
                    layout["original_container"] = Path(original).name
            manuscript.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass


def sanitize_connection(src: Path, dst: Path) -> None:
    data = {}
    try:
        data = json.loads(src.read_text(encoding="utf-8"))
    except Exception:
        pass
    data.update({
        "provider": data.get("provider") or "openrouter",
        "base_url": "",
        "model": data.get("model") or "openai/gpt-4o-mini",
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
    })
    dst.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def write_readme(path: Path) -> None:
    path.write_text(
        "电子书翻译台 0.3.0 — 发布版\n"
        "==============================\n\n"
        "启动：双击「电子书翻译台.exe」。\n\n"
        "已包含：\n"
        "- 本地项目：Communist Manifesto（已译 701 段）；\n"
        "- 已训练好的模板；\n"
        "- 除文件路径、API Key、API 地址外的默认翻译设置。\n\n"
        "首次联网翻译前，请在「连接与模型」中填写自己的 API Key。\n"
        "导入/导出路径、Calibre 路径等本机相关设置不会随发布版携带。\n"
        "运行依赖已包含在 .venv 中；请勿删除该目录。\n",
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
    copy_tree(ROOT / "native_window", DEST / "native_window")
    for name in ("data", "lib", "build_host.py", "EbookTranslatorWindow.cs", "README.md"):
        target = DEST / "native_window" / name
        if target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
        else:
            target.unlink(missing_ok=True)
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

    copy_tree(ROOT / ".venv", DEST / ".venv")
    prune_venv(DEST / ".venv")

    # Curated user data
    data_dst = DEST / "data"
    data_dst.mkdir(parents=True, exist_ok=True)
    projects_dst = data_dst / "projects"
    projects_dst.mkdir(parents=True, exist_ok=True)
    keep_projects = {"Communist_Manifesto__Marx__Engels___z-li-f48bfc5763"}
    for src in (ROOT / "data" / "projects").iterdir():
        if src.is_dir() and src.name in keep_projects:
            portable_project(src, projects_dst / src.name)
    src = ROOT / "data" / "templates.json"
    if src.is_file():
        shutil.copy2(src, data_dst / "templates.json")
    for name in ("references",):
        src = ROOT / "data" / name
        if src.is_dir():
            copy_tree(src, data_dst / name)
    defaults = ROOT / "data" / "default_settings.json"
    if defaults.is_file():
        shutil.copy2(defaults, data_dst / "default_settings.json")
    sanitize_connection(ROOT / "data" / "connection.json", data_dst / "connection.json")
    (data_dst / "projects").mkdir(exist_ok=True)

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
