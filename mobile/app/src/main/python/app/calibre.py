"""Optional local Calibre integration (stage 3B).

Calibre is *never* bundled with this project. The wrapper only calls the
installed ``ebook-convert`` / ``ebook-viewer`` executables through an argument
list (shell=False). Everything is opt-in:

* conversion only runs when Calibre is found and the user enabled it;
* a derived file never overwrites the primary same-format export;
* DRM-protected books are refused rather than worked around;
* the UI can also open an existing book in the Calibre viewer on demand.

The default Windows location is ``C:\\Program Files\\Calibre2``; if automatic
detection fails, the user may provide the directory (or the executable path)
manually and it is remembered in ``data/calibre.json``.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from . import config, store

DEFAULT_DIRS = (
    [Path(r"C:\Program Files\Calibre2")]
    if os.name == "nt"
    else [Path("/opt/calibre"), Path("/usr/bin"), Path("/usr/local/bin")]
)
CONVERT_EXE = "ebook-convert.exe" if os.name == "nt" else "ebook-convert"
VIEWER_EXE = "ebook-viewer.exe" if os.name == "nt" else "ebook-viewer"

TARGETS: dict[str, tuple[str, str]] = {
    # target key: (suffix, human label)
    "epub": (".epub", "EPUB"),
    "mobi": (".mobi", "MOBI"),
    "azw3": (".azw3", "AZW3"),
    "pdf": (".pdf", "PDF"),
    "docx": (".docx", "Word 文档"),
    "txt": (".txt", "纯文本"),
    "html": (".html", "HTML"),
    "md": (".md", "Markdown"),
}

# Honest degradation notes. MOBI/KF8 and reflowed formats cannot promise the
# same anchor graph / aside / appendix structure as the primary export.
DEGRADATION: dict[str, str] = {
    "mobi": "MOBI 是旧容器：目录层级、脚注返回链接、独立译者注与术语表附录可能被 Calibre 降级或合并；请以主导出文件为准。",
    "azw3": "AZW3(KF8) 对注释返回链接与自定义 aside 的支持有限；导出后请在 Calibre 阅读器里抽查正文↔注释跳转。",
    "pdf": "PDF 为重新排版后的固定版式，不是原 PDF 的原位回写；分页、目录与字体可能与原书不同。",
    "docx": "DOCX 由 Calibre 重新生成，原文件的样式与脚注结构可能变化；它不是同格式保真导出。",
    "txt": "纯文本会丢失全部标签、链接与注释跳转。",
    "html": "HTML 为单一重新生成的网页，链接与样式可能与主导出不同。",
    "md": "Markdown 由 Calibre 重新生成，表格与脚注可能简化。",
    "epub": "EPUB 由 Calibre 重新打包，结构可能与主导出略有差异。",
}


class CalibreError(RuntimeError):
    pass


def _config() -> dict[str, Any]:
    data = store.read_json(config.CALIBRE_FILE, {})
    return data if isinstance(data, dict) else {}


def public_config() -> dict[str, Any]:
    """Saved settings plus a fresh probe; never returns a secret."""
    cfg = _config()
    return {"path": str(cfg.get("path", "")),
            "manual": bool(cfg.get("manual", False)),
            "last_target": str(cfg.get("last_target", "none")),
            "status": probe()}


def save_config(path: str = "", last_target: str = "") -> dict[str, Any]:
    cfg = _config()
    raw = str(path or "").strip().strip('"')
    if raw:
        cfg["path"] = raw
        cfg["manual"] = True
    if last_target:
        cfg["last_target"] = last_target
    store.save_json(config.CALIBRE_FILE, cfg)
    return public_config()


def clear_config() -> dict[str, Any]:
    store.save_json(config.CALIBRE_FILE, {})
    return public_config()


def _exe(folder: Path, name: str) -> Path | None:
    p = folder / name
    return p if p.is_file() else None


def _candidates() -> list[tuple[Path, str]]:
    cfg = _config()
    out: list[tuple[Path, str]] = []
    saved = str(cfg.get("path", "")).strip().strip('"')
    if saved:
        p = Path(saved)
        out.append((p if p.is_dir() else p.parent, "manual"))
    for d in DEFAULT_DIRS:
        out.append((d, "default"))
    which = shutil.which("ebook-convert") or shutil.which("ebook-convert.exe")
    if which:
        out.append((Path(which).parent, "PATH"))
    return out


def probe() -> dict[str, Any]:
    """Where is Calibre, and can we actually call it?"""
    for folder, source in _candidates():
        conv = _exe(folder, CONVERT_EXE)
        viewer = _exe(folder, VIEWER_EXE)
        if conv:
            return {
                "installed": True, "source": source,
                "directory": str(folder),
                "convert": str(conv), "viewer": str(viewer) if viewer else "",
                "viewer_installed": bool(viewer),
                "targets": [{"key": k, "label": v[1], "ext": v[0]}
                            for k, v in TARGETS.items()],
                "message": f"已找到 Calibre：{folder}",
            }
    return {
        "installed": False, "source": "none", "directory": "",
        "convert": "", "viewer": "", "viewer_installed": False,
        "targets": [{"key": k, "label": v[1], "ext": v[0]}
                    for k, v in TARGETS.items()],
        "message": ("未找到 Calibre。自动转换已禁用；可在「连接与模型 → Calibre」里"
                    f"手动填写安装目录（默认 {DEFAULT_DIRS[0]}）。"),
    }


def require() -> dict[str, Any]:
    state = probe()
    if not state["installed"]:
        raise CalibreError(state["message"])
    return state


def target_suffix(target: str) -> str:
    if target not in TARGETS:
        raise CalibreError(f"不支持的转换目标：{target}")
    return TARGETS[target][0]


def looks_drm(path: str | Path) -> bool:
    """Cheap, conservative pre-check for common DRM containers.

    We refuse rather than attempt any circumvention. Calibre itself performs
    the authoritative check and its error is surfaced verbatim if we miss one.
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(4096)
    except OSError:
        return False
    low = head.lower()
    if head[:3] == b"TPZ":  # Amazon Topaz
        return True
    return any(k in low for k in (b"drm", b"adept", b"encrypted", b"protected")) and \
        any(k in low for k in (b"mobi", b"azw", b"kindle", b"epub"))


def convert(source: str | Path, target: str,
            out_path: str | Path | None = None,
            timeout: float = 300) -> dict[str, Any]:
    """Create one *derived* file. The primary export is never touched."""
    state = require()
    suffix = target_suffix(target)
    src = Path(source)
    if not src.is_file():
        raise CalibreError(f"待转换文件不存在：{src}")
    if looks_drm(src):
        raise CalibreError("该文件带有 DRM 标记。本项目不支持、也不会尝试绕过 DRM；请提供无 DRM 的文件。")
    dest = Path(out_path) if out_path else src.with_name(src.stem + "_calibre" + suffix)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.resolve() == src.resolve():
        raise CalibreError("转换产物不能覆盖主导出文件")
    cmd = [state["convert"], str(src), str(dest)]
    # PDF output needs an embedded font set to keep Simplified Chinese readable.
    if target == "pdf":
        cmd.append("--embed-all-fonts")
    # Calibre is verbose and some environments stall a child process whose
    # stdout/stderr are anonymous pipes. Write the log to a real file instead:
    # no pipe to deadlock, and the tail is still available for diagnostics.
    log = dest.with_name(dest.name + ".calibre.log")
    proc: subprocess.Popen[bytes] | None = None
    stopped_early = False
    try:
        with open(log, "wb") as fh:
            proc = subprocess.Popen(
                cmd, shell=False, stdout=fh, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                creationflags=(0x08000000 if os.name == "nt" else 0))
            deadline = time.monotonic() + max(5.0, float(timeout or 300))
            stable_sig: tuple[int, int] | None = None
            stable_since = 0.0
            while True:
                rc = proc.poll()
                if rc is not None:
                    break
                if dest.is_file() and dest.stat().st_size > 0:
                    st = dest.stat()
                    sig = (int(st.st_size), int(st.st_mtime_ns))
                    now = time.monotonic()
                    if sig != stable_sig:
                        stable_sig, stable_since = sig, now
                    elif now - stable_since >= 1.5:
                        # Some Calibre builds finish writing the output and
                        # then linger in GUI/update cleanup. The file is
                        # complete and stable; stop the background process.
                        stopped_early = True
                        proc.terminate()
                        try:
                            proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                        break
                if time.monotonic() >= deadline:
                    proc.kill()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        pass
                    raise CalibreError(
                        f"Calibre 转换超时（>{timeout:.0f} 秒），已停止；主导出文件未受影响。")
                time.sleep(0.4)
        raw = log.read_text(encoding="utf-8", errors="replace")
    except CalibreError:
        raise
    except OSError as exc:
        raise CalibreError(f"无法启动 Calibre：{exc}") from exc
    finally:
        log.unlink(missing_ok=True)
    ok = dest.is_file() and dest.stat().st_size > 0 and (
        stopped_early or (proc is not None and proc.returncode == 0))
    if "drm" in raw.lower():
        raise CalibreError("Calibre 报告该文件受 DRM 保护。本项目不支持 DRM 文件。")
    if not ok:
        raise CalibreError("Calibre 转换失败：" + (raw.strip() or "无输出")[:400])
    return {
        "ok": True, "target": target, "label": TARGETS[target][1],
        "path": str(dest), "filename": dest.name,
        "size": dest.stat().st_size, "returncode": proc.returncode,
        "stdout_tail": raw[-600:], "stderr_tail": "",
        "warning": (DEGRADATION.get(target, "") +
                    (" Calibre 写出结果后未及时退出，已安全停止其后台进程。"
                     if stopped_early else "")).strip(),
        "note": "这是额外的派生文件；同格式的正式译本仍是原导出文件，未被覆盖。",
        "source": state["source"],
    }


def open_in_viewer(path: str | Path) -> dict[str, Any]:
    """Explicit user action: open a book in the installed Calibre viewer."""
    state = require()
    if not state["viewer_installed"]:
        raise CalibreError("找到了 ebook-convert，但没有找到 ebook-viewer；请检查 Calibre 安装是否完整。")
    p = Path(path)
    if not p.is_file():
        raise CalibreError(f"文件不存在：{p}")
    # The user explicitly asked for "直接用 calibre 打开电子书"; the viewer is
    # started without waiting for it (it is an interactive desktop app).
    kwargs: dict[str, Any] = {"shell": False}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([state["viewer"], str(p)], **kwargs)
    return {"ok": True, "path": str(p), "viewer": state["viewer"],
            "note": "已请求在 Calibre 阅读器中打开；若窗口未出现，请检查系统是否允许后台启动图形程序。"}
