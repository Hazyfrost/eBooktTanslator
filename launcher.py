"""电子书翻译台 · 轻量启动器

设计要点（为了保留后续修改空间）：
    本程序**不包含任何业务代码**。app/ 目录、run.py、.venv 与所有静态资源
    都留在磁盘上，由本启动器调用同一台机器上的 Python 解释器运行。
    因此改完 app/*.py 或 app/static/* 后，只需重启翻译台即可生效，
    **不需要重新打包 exe**。重新打包只在修改本启动器本身时才需要。

界面用纯 Win32 API（ctypes 标准库）实现系统托盘，不依赖 tkinter/Tcl，
因为本机 Python 是精简版、不带 tkinter。托盘提供：打开翻译台 / 重启服务 /
查看日志 / 查看服务日志 / 退出并停止服务。若托盘创建超时或失败，
会自动降级为后台常驻，服务仍可用（可用托盘重新打开应用窗口）。

日志分成两个文件，避免启动器与服务共用同一个文件句柄互相覆盖：
    data/launcher.log   启动器事件（启动、复用、停止、托盘、错误）
    data/server.log     uvicorn 服务的 stdout/stderr

用法：
    电子书翻译台.exe                 启动服务、打开应用窗口、显示托盘图标
    电子书翻译台.exe --self-test     自检：完整启动 → 等待就绪 → 关闭，结果写
                                     data/launcher_selftest.json，退出码 0/1
    电子书翻译台.exe --no-browser    启动但不自动打开应用窗口

环境变量（可选）：
    ET_PYTHON        指定 Python 解释器绝对路径
    ET_HOST          绑定地址，默认 127.0.0.1
    ET_PORT          端口，默认 8765
    ET_PROJECT_DIR   指定项目根目录（含 run.py 与 app/main.py）
    ET_LAUNCHER_UI   设为 0 时不显示托盘（脚本调用用）
"""
from __future__ import annotations

import atexit
import argparse
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

APP_TITLE = "电子书翻译台"
APPDATA_DIRNAME = "ebook-translator"
STATE_FILE = "launcher.json"
LOG_NAME = "launcher.log"
SERVER_LOG_NAME = "server.log"
SELFTEST_NAME = "launcher_selftest.json"
TRAY_TIMEOUT = 10.0

# Python bootstrap: what to fetch when the machine has no Python at all.
PYTHON_VERSION = "3.13.6"
PYTHON_INSTALL_DIR_TAG = "Python" + "".join(PYTHON_VERSION.split(".")[:2])
MIN_INSTALLER_BYTES = 5_000_000

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _appdata() -> Path:
    base = os.getenv("APPDATA") or os.getenv("LOCALAPPDATA") or str(Path.home())
    p = Path(base) / APPDATA_DIRNAME
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return p


def _is_project(p: Path) -> bool:
    try:
        return (p / "run.py").is_file() and (p / "app" / "main.py").is_file()
    except OSError:
        return False


def _remembered_root() -> Path | None:
    try:
        data = json.loads((_appdata() / STATE_FILE).read_text(encoding="utf-8"))
        p = Path(str(data.get("project_dir", "")))
        return p if _is_project(p) else None
    except Exception:
        return None


def _save_root(p: Path) -> None:
    try:
        (_appdata() / STATE_FILE).write_text(
            json.dumps({"project_dir": str(p)}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass


def find_root() -> Path | None:
    """从 exe 所在位置向上找项目根；找不到时用上次记住的路径。"""
    env = os.getenv("ET_PROJECT_DIR", "").strip()
    if env:
        p = Path(env).expanduser()
        return p if _is_project(p) else None

    starts: list[Path] = []
    if getattr(sys, "frozen", False):
        starts.append(Path(sys.executable).resolve().parent)
    starts.append(Path(__file__).resolve().parent)

    for start in starts:
        cur = start
        for _ in range(5):
            if _is_project(cur):
                _save_root(cur)
                return cur
            sub = cur / "ebook-translator"
            if _is_project(sub):
                _save_root(sub)
                return sub
            parent = cur.parent
            if parent == cur:
                break
            cur = parent
    return _remembered_root()


def message_box(text: str, error: bool = False) -> None:
    """Win32 消息框，不依赖 tkinter。"""
    if os.name != "nt":
        return
    try:
        import ctypes

        u = ctypes.WinDLL("user32", use_last_error=True)
        u.MessageBoxW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                  ctypes.c_wchar_p, ctypes.c_uint]
        u.MessageBoxW.restype = ctypes.c_int
        u.MessageBoxW(None, text, APP_TITLE, 0x10 if error else 0x40)
    except Exception:
        pass


_MUTEX_HANDLE = None


def claim_single_instance() -> bool:
    """Only one launcher/tray per Windows session; a second launch focuses the app."""
    global _MUTEX_HANDLE
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.restype = ctypes.c_void_p
        handle = kernel.CreateMutexW(None, False, "Local\\EbookTranslatorLauncher")
        if handle and ctypes.get_last_error() == 183:
            return False
        _MUTEX_HANDLE = handle
        return True
    except Exception:
        return True


def _app_window_handles(title: str = APP_TITLE) -> list[int]:
    """Visible Chromium app windows belonging to this launcher."""
    if os.name != "nt":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        handles: list[int] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        def callback(hwnd, _lparam):
            length = user32.GetWindowTextLengthW(hwnd)
            if not length:
                return True
            text = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, text, length + 1)
            if text.value != title:
                return True
            cls = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls, 128)
            native_host = cls.value.startswith("WindowsForms10")
            if not user32.IsWindowVisible(hwnd) and not native_host:
                return True
            if cls.value.startswith("Chrome_WidgetWin") or native_host:
                handles.append(int(hwnd))
            return True

        user32.EnumWindows(callback, 0)
        return handles
    except Exception:
        return []


def focus_app_window() -> bool:
    """Reuse the existing app window instead of opening duplicates."""
    if os.name != "nt":
        return False
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        for hwnd in _app_window_handles():
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
            return True
    except Exception:
        pass
    return False


def find_app_browser() -> str | None:
    """Chrome/Edge for a chromeless ``--app`` window (no tabs or address bar)."""
    env = os.getenv("ET_APP_BROWSER", "").strip().strip('"')
    if env and Path(env).is_file():
        return env
    pf = os.getenv("ProgramFiles", r"C:\Program Files")
    pf86 = os.getenv("ProgramFiles(x86)", r"C:\Program Files (x86)")
    candidates = [
        Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(pf86) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(pf86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


def ensure_medium_integrity(path: Path | str) -> None:
    """Keep the interpreter at Medium integrity.

    A Low-integrity python.exe (common when a workspace was materialised by a
    sandboxed tool) cannot ShellExecute Explorer, so "open folder" fails with
    WinError 5 even though the folder itself is readable. The launcher is a
    normal Medium process and can relabel the interpreter before spawning it.
    """
    if os.name != "nt":
        return
    try:
        subprocess.run(["icacls", str(path), "/setintegritylevel", "Medium"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=_NO_WINDOW, timeout=8, check=False)
    except Exception:
        pass


def python_candidates(root: Path) -> list[str]:
    """Every interpreter worth probing: local venvs, python.org per-user
    installs, the ``py`` launcher, and ``python``/``python3`` on PATH."""
    out: list[str] = []
    env = os.getenv("ET_PYTHON", "").strip().strip('"')
    if env:
        out.append(env)
    out.append(str(root / ".venv" / "Scripts" / "python.exe"))
    out.append(str(root / "venv" / "Scripts" / "python.exe"))
    local = os.getenv("LOCALAPPDATA", "")
    if local:
        base = Path(local) / "Programs" / "Python"
        for sub in ("Python313", "Python312", "Python311"):
            out.append(str(base / sub / "python.exe"))
    for name in ("py", "python", "python3"):
        which = shutil.which(name)
        if which:
            out.append(which)
    seen: set[str] = set()
    uniq: list[str] = []
    for p in out:
        if p and p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def find_python(root: Path) -> str:
    """选一个真正装了 fastapi/uvicorn 的解释器，避免系统 Python 缺依赖。"""
    probe = "import fastapi, uvicorn, lxml, httpx, pydantic; print('ok')"
    for cand in python_candidates(root):
        if not Path(cand).is_file():
            continue
        try:
            r = subprocess.run(
                [cand, "-c", probe],
                cwd=str(root),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=20,
                text=True,
                creationflags=_NO_WINDOW,
            )
            if r.returncode == 0 and "ok" in (r.stdout or ""):
                return cand
        except Exception:
            continue
    return ""


def find_bare_python(root: Path) -> str:
    """First interpreter that can run Python itself (deps not required).

    Used to tell apart "Python is not installed" from "Python exists but the
    workbench dependencies are missing".
    """
    probe = "import sys; print(sys.version.split()[0])"
    for cand in python_candidates(root):
        if not Path(cand).is_file():
            continue
        try:
            r = subprocess.run(
                [cand, "-c", probe],
                cwd=str(root),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=15,
                text=True,
                creationflags=_NO_WINDOW,
            )
            if r.returncode == 0 and (r.stdout or "").strip():
                return cand
        except Exception:
            continue
    return ""


def ask_yes_no(text: str, title: str = APP_TITLE) -> bool:
    """Win32 Yes/No message box; returns True on Yes (False anywhere else)."""
    if os.name != "nt":
        return False
    try:
        import ctypes

        u = ctypes.WinDLL("user32", use_last_error=True)
        u.MessageBoxW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                  ctypes.c_wchar_p, ctypes.c_uint]
        u.MessageBoxW.restype = ctypes.c_int
        MB_YESNO = 0x4
        MB_ICONWARNING = 0x30
        IDYES = 6
        return u.MessageBoxW(None, text, title, MB_YESNO | MB_ICONWARNING) == IDYES
    except Exception:
        return False


def _installer_arch() -> str:
    mach = (os.environ.get("PROCESSOR_ARCHITECTURE", "") or platform.machine()).upper()
    return "arm64" if mach in ("ARM64", "AARCH64") else "amd64"


def _download_python_installer() -> Path | None:
    """Download the official python.org installer to %TEMP%; None on failure."""
    arch = _installer_arch()
    basename = f"python-{PYTHON_VERSION}-{arch}.exe"
    url = f"https://www.python.org/ftp/python/{PYTHON_VERSION}/{basename}"
    dest = Path(os.environ.get("TEMP", ".")) / basename
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        with urllib.request.urlopen(url, timeout=120) as r:
            got = 0
            with tmp.open("wb") as f:
                while True:
                    chunk = r.read(1 << 16)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
        if got < MIN_INSTALLER_BYTES:
            tmp.unlink(missing_ok=True)
            return None
        if dest.exists():
            dest.unlink(missing_ok=True)
        tmp.rename(dest)
        return dest
    except Exception:
        return None


def _newly_installed_python() -> str:
    """Locate the python.exe written by the silent per-user install."""
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        p = Path(local) / "Programs" / "Python" / PYTHON_INSTALL_DIR_TAG / "python.exe"
        if p.is_file():
            return str(p)
    for name in ("py", "python", "python3"):
        w = shutil.which(name)
        if w and Path(w).is_file():
            return w
    return ""


def _install_python(installer: Path) -> str:
    """Silently install the downloaded Python; return the new interpreter or ''."""
    try:
        subprocess.run(
            [str(installer), "/quiet", "InstallAllUsers=0", "PrependPath=1",
             "Include_launcher=1", "Include_pip=1", "Include_test=0",
             "Include_doc=0", "Shortcuts=0"],
            check=False, timeout=900, creationflags=_NO_WINDOW)
    except Exception:
        pass
    try:
        installer.unlink(missing_ok=True)
    except OSError:
        pass
    return _newly_installed_python()


def _bootstrap_venv(root: Path, python: str) -> bool:
    """Create .venv and install requirements.txt (the 首次安装依赖.bat job)."""
    venv_py = root / ".venv" / "Scripts" / "python.exe"
    if not venv_py.is_file():
        r = subprocess.run(
            [python, "-m", "venv", str(root / ".venv")],
            cwd=str(root), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=300, creationflags=_NO_WINDOW)
        if r.returncode != 0 or not venv_py.is_file():
            return False
    req = root / "requirements.txt"
    if not req.is_file():
        return False
    r = subprocess.run(
        [str(venv_py), "-m", "pip", "install", "--disable-pip-version-check",
         "-r", str(req)],
        cwd=str(root), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        timeout=1800, creationflags=_NO_WINDOW)
    return r.returncode == 0


def ensure_python(root: Path, interactive: bool) -> str:
    """Return a deps-ready interpreter; auto-install Python + deps if approved.

    When ``interactive`` is False this only reports the existing interpreter
    (or ''); the caller handles the explanation.
    """
    existing = find_python(root)
    if existing:
        return existing
    if not interactive:
        return ""

    if find_bare_python(root):
        message_box(
            "检测到 Python，但缺少翻译台依赖（fastapi / uvicorn 等）。\n\n"
            "请先运行项目目录中的「首次安装依赖.bat」，\n"
            "或手动执行：python -m pip install -r requirements.txt",
            error=True)
        return ""

    if not ask_yes_no(
            "未检测到 Python 环境。\n\n"
            f"是否自动下载并安装 Python {PYTHON_VERSION}（约 25 MB）？\n"
            "安装完成后会自动配置依赖并启动翻译台。"):
        message_box(
            "已取消。\n\n"
            "请手动安装 Python 3.13（勾选 “Add python.exe to PATH”），\n"
            "然后运行项目目录中的「首次安装依赖.bat」。",
            error=True)
        return ""

    message_box(f"开始下载并安装 Python {PYTHON_VERSION}，请稍候……")
    installer = _download_python_installer()
    if installer is None:
        message_box(
            "下载 Python 安装包失败（可能无网络）。\n\n"
            "请到 python.org 手动安装 Python 3.13，\n"
            "然后运行项目目录中的「首次安装依赖.bat」。",
            error=True)
        return ""
    new_py = _install_python(installer)
    if not new_py:
        message_box(
            "Python 安装未完成。\n\n"
            "请到 python.org 手动安装 Python 3.13，\n"
            "然后运行项目目录中的「首次安装依赖.bat」。",
            error=True)
        return ""

    message_box(
        "Python 安装完成。\n\n"
        "正在创建虚拟环境并安装依赖，可能需要几分钟，请耐心等待……")
    if not _bootstrap_venv(root, new_py):
        message_box(
            "依赖安装未完成。\n\n"
            "请手动运行项目目录中的「首次安装依赖.bat」完成安装。",
            error=True)
        return ""

    python = find_python(root)
    if not python:
        message_box(
            "环境配置完成，但启动检查未通过。\n\n"
            "请运行项目目录中的「首次安装依赖.bat」后重试。",
            error=True)
        return ""
    message_box("环境配置完成，即将启动翻译台。")
    return python


class Workbench:
    """管理一个本地服务进程；若服务已存在则只复用、绝不误杀别人的进程。"""

    def __init__(self, root: Path, python: str, host: str, port: int):
        self.root = root
        self.python = python
        self.host = host
        self.port = port
        self.url = f"http://{host}:{port}"
        self.log_path = root / "data" / LOG_NAME
        self.server_log_path = root / "data" / SERVER_LOG_NAME
        self.proc: subprocess.Popen | None = None
        self.window_proc: subprocess.Popen | None = None
        self.handle = None
        self.owned = False
        self.message = ""
        self.mode = "stopped"

    def note(self, text: str) -> None:
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with self.log_path.open("a", encoding="utf-8", errors="replace") as f:
                f.write(f"[{_now()}] {text}\n")
        except OSError:
            pass

    def status(self) -> dict | None:
        try:
            with _OPENER.open(self.url + "/api/status", timeout=1.2) as r:
                if r.status != 200:
                    return None
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception:
            return None

    def port_busy(self) -> bool:
        try:
            with socket.create_connection((self.host, self.port), timeout=0.35):
                return True
        except OSError:
            return False

    def start(self) -> bool:
        """返回是否可用；self.mode = reused | started；失败时 self.message 有原因。"""
        existing = self.status()
        if isinstance(existing, dict) and "llm" in existing:
            self.owned = False
            self.mode = "reused"
            self.message = "已连接正在运行的翻译台；本程序退出不会关闭该服务。"
            self.note(f"复用已有服务 {self.url}（不持有进程）")
            return True

        if self.port_busy():
            self.mode = "error"
            self.message = (
                f"端口 {self.port} 已被其它程序占用，且不是本翻译台。\n"
                "请设置环境变量 ET_PORT 换一个端口后重试。"
            )
            self.note(self.message)
            return False

        if not self.python:
            self.mode = "error"
            self.message = (
                "没有找到装好依赖的 Python 解释器。\n"
                "请先运行项目目录中的「首次安装依赖.bat」安装依赖，\n"
                "或用 ET_PYTHON 指定已装好依赖的解释器路径。"
            )
            self.note(self.message)
            return False

        env = os.environ.copy()
        env["ET_HOST"] = self.host
        env["ET_PORT"] = str(self.port)
        env["ET_NO_BROWSER"] = "1"  # 由启动器在确认就绪后再打开应用窗口
        env["PYTHONUNBUFFERED"] = "1"
        env.setdefault("PYTHONIOENCODING", "utf-8")

        try:
            ensure_medium_integrity(self.python)
            self.server_log_path.parent.mkdir(parents=True, exist_ok=True)
            self.handle = self.server_log_path.open("a", encoding="utf-8", errors="replace")
            self.handle.write(f"\n===== {_now()} 启动 {self.url} =====\n")
            self.handle.flush()
            self.proc = subprocess.Popen(
                [self.python, "run.py"],
                cwd=str(self.root),
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=self.handle,
                stderr=subprocess.STDOUT,
                creationflags=_NO_WINDOW | _NEW_GROUP,
            )
        except Exception as exc:
            self.mode = "error"
            self.message = f"启动服务失败：{exc}"
            self.note(self.message)
            self._close_handle()
            return False

        self.owned = True
        self.note(f"已拉起服务进程 PID={self.proc.pid}，解释器={self.python}")
        ok, why = self.wait_ready(90)
        if not ok:
            self.stop()
            self.mode = "error"
            self.message = why
            self.note(why)
            return False

        self.mode = "started"
        self.message = "翻译台已就绪。"
        self.note(f"服务已就绪 /api/status 返回 200；服务日志：{self.server_log_path}")
        return True

    def wait_ready(self, timeout: float) -> tuple[bool, str]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                return False, self._failure_text("服务进程提前退出")
            st = self.status()
            if isinstance(st, dict) and "llm" in st:
                return True, ""
            time.sleep(0.4)
        return False, self._failure_text("等待服务就绪超过 90 秒")

    def _failure_text(self, headline: str) -> str:
        tail = ""
        try:
            lines = self.server_log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            tail = "\n".join(lines[-14:])
        except OSError:
            pass
        return (f"{headline}。请查看：{self.log_path} 与 {self.server_log_path}"
                + (f"\n\n服务日志末尾：\n{tail}" if tail else ""))

    def wait_port_free(self, timeout: float = 6.0) -> None:
        """重启前等监听端口真正释放，避免误判成『复用已有服务』。"""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and self.port_busy():
            time.sleep(0.2)

    def open_app_window(self) -> bool:
        """Open a standalone Chromium app window (no tabs/address bar)."""
        if focus_app_window():
            self.note("已聚焦现有应用窗口")
            return True
        host = self.root / "native_window" / "EbookTranslatorWindow.exe"
        if host.is_file():
            try:
                self.window_proc = subprocess.Popen([str(host), self.url + "/"], close_fds=True)
                self.note(f"已打开原生应用窗口：{host}")
                return True
            except OSError as exc:
                self.note(f"原生窗口启动失败，回退 Chromium：{exc}")
        exe = find_app_browser()
        if not exe:
            return False
        profile = _appdata() / "window-profile"
        args = [
            exe,
            f"--app={self.url}/",
            f"--user-data-dir={profile}",
            "--window-size=1440,900",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=TranslateUI",
        ]
        try:
            self.window_proc = subprocess.Popen(args, close_fds=True)
            self.note(f"已打开应用窗口：{exe}（profile={profile}）")
            return True
        except OSError as exc:
            self.note(f"打开应用窗口失败：{exc}")
            return False

    def open_browser(self) -> None:
        """Backward-compatible name used by the tray/menu."""
        if self.open_app_window():
            return
        try:
            webbrowser.open(self.url + "/")
        except Exception as exc:
            self.note(f"打开浏览器失败：{exc}")

    def open_log(self) -> None:
        self._open_file(self.log_path)

    def open_server_log(self) -> None:
        self._open_file(self.server_log_path)

    def _open_file(self, path: Path) -> None:
        try:
            self.note(f"用户打开日志 {path.name}")
            os.startfile(str(path))  # noqa: S606 - 本地文件，非网络输入
        except Exception:
            pass

    def stop(self) -> None:
        """只终止本启动器亲自拉起的进程；复用模式下不做任何事。"""
        if self.window_proc is not None and self.window_proc.poll() is None:
            try:
                self.window_proc.terminate()
            except Exception:
                pass
            self.window_proc = None
        if not self.owned or self.proc is None:
            self._close_handle()
            return
        p = self.proc
        if p.poll() is None:
            sig = getattr(signal, "CTRL_BREAK_EVENT", None)
            if os.name == "nt" and sig is not None:
                try:
                    p.send_signal(sig)
                    p.wait(timeout=4)
                except Exception:
                    pass
            if p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=4)
                except Exception:
                    pass
            if p.poll() is None and os.name == "nt":
                try:
                    subprocess.run(
                        ["taskkill", "/PID", str(p.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=10,
                        creationflags=_NO_WINDOW,
                    )
                except Exception:
                    pass
        self.note(f"已停止服务进程 PID={p.pid}")
        self.owned = False
        self.proc = None
        self.mode = "stopped"
        self.message = "服务已停止。"
        self._close_handle()

    def _close_handle(self) -> None:
        if self.handle is not None:
            try:
                self.handle.close()
            except Exception:
                pass
            self.handle = None

    def alive(self) -> bool:
        if self.mode == "reused":
            return self.status() is not None
        return self.proc is not None and self.proc.poll() is None


def _write_selftest(root: Path, payload: dict) -> None:
    try:
        (root / "data" / SELFTEST_NAME).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:
        pass


def self_test(wb: Workbench) -> int:
    steps: list[str] = []
    ok = wb.start()
    steps.append(f"start: {'ok' if ok else 'failed'} ({wb.mode})")
    if not ok:
        _write_selftest(
            wb.root,
            {"ok": False, "at": _now(), "url": wb.url, "steps": steps,
             "message": wb.message},
        )
        wb.note("自检失败：" + wb.message)
        return 1

    st = wb.status()
    steps.append(f"status: {'ok' if st else 'failed'}")
    try:
        with _OPENER.open(wb.url + "/", timeout=3) as r:
            home_ok = r.status == 200
    except Exception:
        home_ok = False
    steps.append(f"homepage: {'ok' if home_ok else 'failed'}")
    lang = ""
    try:
        lang = ",".join(x["code"] for x in (st or {}).get("source_languages", []))
    except Exception:
        pass
    steps.append(f"source_languages: {lang or 'n/a'}")

    wb.stop()
    steps.append("stop: ok")
    ok = ok and bool(st) and home_ok
    _write_selftest(
        wb.root,
        {"ok": ok, "at": _now(), "url": wb.url, "mode": wb.mode,
         "python": wb.python, "steps": steps, "message": wb.message},
    )
    wb.note("自检" + ("通过" if ok else "未通过") + "：" + "; ".join(steps))
    return 0 if ok else 1


def _headless(wb: Workbench) -> None:
    """托盘不可用时的兜底：服务继续跑，进程常驻直到服务退出。"""
    wb.note("进入后台常驻模式（无托盘）")
    while True:
        if not wb.alive():
            wb.note("服务已退出，后台常驻结束")
            return
        time.sleep(2)


def _tray_loop(wb: Workbench, ready: threading.Event) -> None:
    """纯 ctypes 的 Win32 系统托盘；不依赖 tkinter / Tcl / Tk。"""
    if os.name != "nt":
        raise RuntimeError("tray is Windows-only")
    import ctypes
    from ctypes import wintypes

    U = ctypes.WinDLL("user32", use_last_error=True)
    S = ctypes.WinDLL("shell32", use_last_error=True)
    K = ctypes.WinDLL("kernel32", use_last_error=True)

    HANDLE = ctypes.c_void_p
    UINT = wintypes.UINT
    DWORD = wintypes.DWORD
    WCHAR = ctypes.c_wchar
    LRESULT = ctypes.c_ssize_t

    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class MSG(ctypes.Structure):
        _fields_ = [("hwnd", HANDLE), ("message", UINT),
                    ("wParam", ctypes.c_size_t), ("lParam", ctypes.c_ssize_t),
                    ("time", DWORD), ("pt", POINT), ("lPrivate", DWORD)]

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", DWORD), ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", DWORD), ("hWnd", HANDLE), ("uID", UINT),
            ("uFlags", UINT), ("uCallbackMessage", UINT), ("hIcon", HANDLE),
            ("szTip", WCHAR * 128), ("dwState", DWORD), ("dwStateMask", DWORD),
            ("szInfo", WCHAR * 256), ("uVersion", UINT),
            ("szInfoTitle", WCHAR * 64), ("dwInfoFlags", DWORD),
            ("guidItem", GUID), ("hBalloonIcon", HANDLE),
        ]

    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, HANDLE, UINT,
                                 ctypes.c_size_t, ctypes.c_ssize_t)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", UINT), ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                    ("hInstance", HANDLE), ("hIcon", HANDLE), ("hCursor", HANDLE),
                    ("hbrBackground", HANDLE), ("lpszMenuName", ctypes.c_wchar_p),
                    ("lpszClassName", ctypes.c_wchar_p)]

    U.DefWindowProcW.argtypes = [HANDLE, UINT, ctypes.c_size_t, ctypes.c_ssize_t]
    U.DefWindowProcW.restype = LRESULT
    U.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    U.RegisterClassW.restype = ctypes.c_ushort
    U.CreateWindowExW.argtypes = [DWORD, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                  DWORD, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_int, HANDLE,
                                  HANDLE, HANDLE, ctypes.c_void_p]
    U.CreateWindowExW.restype = HANDLE
    U.GetMessageW.argtypes = [ctypes.POINTER(MSG), HANDLE, UINT, UINT]
    U.GetMessageW.restype = ctypes.c_int
    U.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    U.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    U.DispatchMessageW.restype = LRESULT
    U.PostQuitMessage.argtypes = [ctypes.c_int]
    U.DestroyWindow.argtypes = [HANDLE]
    U.UnregisterClassW.argtypes = [ctypes.c_wchar_p, HANDLE]
    U.CreatePopupMenu.restype = HANDLE
    U.DestroyMenu.argtypes = [HANDLE]
    U.AppendMenuW.argtypes = [HANDLE, UINT, ctypes.c_size_t, ctypes.c_wchar_p]
    U.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    U.SetForegroundWindow.argtypes = [HANDLE]
    U.TrackPopupMenu.argtypes = [HANDLE, UINT, ctypes.c_int, ctypes.c_int,
                                 ctypes.c_int, HANDLE, ctypes.c_void_p]
    U.TrackPopupMenu.restype = ctypes.c_int
    U.SetTimer.argtypes = [HANDLE, ctypes.c_size_t, UINT, ctypes.c_void_p]
    U.SetTimer.restype = ctypes.c_size_t
    U.KillTimer.argtypes = [HANDLE, ctypes.c_size_t]
    U.LoadIconW.argtypes = [HANDLE, ctypes.c_void_p]
    U.LoadIconW.restype = HANDLE
    K.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    K.GetModuleHandleW.restype = HANDLE
    S.Shell_NotifyIconW.argtypes = [DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    S.Shell_NotifyIconW.restype = wintypes.BOOL
    S.ExtractIconW.argtypes = [HANDLE, ctypes.c_wchar_p, UINT]
    S.ExtractIconW.restype = HANDLE

    CLASS_NAME = "ETLauncherTrayWindow"
    TRAY_MSG = 0x0400 + 20
    CMD_OPEN, CMD_RESTART, CMD_LOG = 1001, 1002, 1003
    CMD_SERVER_LOG, CMD_EXIT = 1005, 1004
    WM_TIMER, WM_QUERYENDSESSION = 0x0113, 0x0011
    NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
    NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
    MF_GRAYED, MF_SEPARATOR = 0x1, 0x800

    h_inst = K.GetModuleHandleW(None)
    icon = 0
    try:
        icon = S.ExtractIconW(None, sys.executable, 0)
    except Exception:
        icon = 0
    if not icon or icon <= 1:
        icon = U.LoadIconW(None, 32512)  # IDI_APPLICATION

    state: dict = {"nid": None, "menu": None, "hwnd": None}

    def update_tip() -> None:
        tip = APP_TITLE + " · " + wb.url
        if wb.mode == "error":
            tip = APP_TITLE + " · 启动失败"
        elif not wb.alive():
            tip = APP_TITLE + " · 服务已停止"
        try:
            state["nid"].szTip = tip[:127]
            S.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(state["nid"]))
        except Exception:
            pass

    def handle(cmd: int) -> None:
        if cmd == CMD_OPEN:
            wb.open_browser()
        elif cmd == CMD_RESTART:
            was_owned = wb.owned
            wb.stop()
            if was_owned:
                wb.wait_port_free()
            wb.start()
            if wb.mode == "error":
                message_box(wb.message, error=True)
            else:
                wb.open_browser()
            update_tip()
        elif cmd == CMD_LOG:
            wb.open_log()
        elif cmd == CMD_SERVER_LOG:
            wb.open_server_log()
        elif cmd == CMD_EXIT:
            wb.stop()
            U.PostQuitMessage(0)

    def show_menu(hwnd) -> None:
        pt = POINT()
        U.GetCursorPos(ctypes.byref(pt))
        U.SetForegroundWindow(hwnd)
        cmd = U.TrackPopupMenu(state["menu"], 0x0180, pt.x, pt.y, 0, hwnd, None)
        if cmd:
            handle(int(cmd))

    def wndproc(hwnd, msg, wparam, lparam):
        if msg == TRAY_MSG:
            event = int(lparam) & 0xFFFF
            if event == 0x0203:  # WM_LBUTTONDBLCLK
                wb.open_browser()
            elif event in (0x0205, 0x0202):  # WM_RBUTTONUP / WM_LBUTTONUP
                show_menu(hwnd)
            return 0
        if msg == WM_TIMER:
            update_tip()
            return 0
        if msg == WM_QUERYENDSESSION:
            wb.stop()
            return 1
        return U.DefWindowProcW(hwnd, msg, wparam, lparam)

    cb = WNDPROC(wndproc)
    wc = WNDCLASSW()
    wc.lpfnWndProc = cb
    wc.hInstance = h_inst
    wc.lpszClassName = CLASS_NAME
    if not U.RegisterClassW(ctypes.byref(wc)):
        raise ctypes.WinError(ctypes.get_last_error())

    hwnd = U.CreateWindowExW(0, CLASS_NAME, APP_TITLE, 0, 0, 0, 0, 0,
                             None, None, h_inst, None)
    if not hwnd:
        raise ctypes.WinError(ctypes.get_last_error())
    state["hwnd"] = hwnd

    nid = NOTIFYICONDATAW()
    nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
    nid.hWnd = hwnd
    nid.uID = 1
    nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
    nid.uCallbackMessage = TRAY_MSG
    nid.hIcon = icon
    nid.szTip = (APP_TITLE + " · " + wb.url)[:127]
    state["nid"] = nid
    if not S.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
        raise RuntimeError("Shell_NotifyIconW(NIM_ADD) failed")

    menu = U.CreatePopupMenu()
    state["menu"] = menu
    U.AppendMenuW(menu, MF_GRAYED, 1000, wb.url + "/")
    U.AppendMenuW(menu, MF_SEPARATOR, 0, None)
    U.AppendMenuW(menu, 0, CMD_OPEN, "打开翻译台")
    U.AppendMenuW(menu, 0, CMD_RESTART, "重启服务")
    U.AppendMenuW(menu, 0, CMD_LOG, "查看启动日志")
    U.AppendMenuW(menu, 0, CMD_SERVER_LOG, "查看服务日志")
    U.AppendMenuW(menu, MF_SEPARATOR, 0, None)
    U.AppendMenuW(menu, 0, CMD_EXIT, "退出并停止服务")

    U.SetTimer(hwnd, 1, 2000, None)
    wb.note("系统托盘已就绪（Win32 / ctypes）")
    ready.set()

    msg = MSG()
    try:
        while True:
            r = U.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if r <= 0:
                break
            U.TranslateMessage(ctypes.byref(msg))
            U.DispatchMessageW(ctypes.byref(msg))
    finally:
        try:
            U.KillTimer(hwnd, 1)
            S.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            U.DestroyMenu(menu)
            U.DestroyWindow(hwnd)
            U.UnregisterClassW(CLASS_NAME, h_inst)
        except Exception:
            pass
    _ = (cb, wc)  # 保持回调与窗口类引用，避免被 GC 回收


def run_tray(wb: Workbench, open_browser: bool) -> None:
    ok = wb.start()
    native = wb.root / "native_window" / "EbookTranslatorWindow.exe"
    if ok and native.is_file():
        # The native WebView2 host owns the single notification-area icon and
        # handles open/quit itself. Keep the launcher headless so there is no
        # duplicate tray icon.
        if open_browser:
            wb.open_browser()
        wb.note("原生窗口模式：启动器不创建托盘图标")
        _headless(wb)
        return
    if ok and open_browser:
        wb.open_browser()
    if not ok:
        wb.note("启动失败：" + wb.message)
        message_box(wb.message, error=True)
        return

    ready = threading.Event()
    errors: list[Exception] = []

    def worker() -> None:
        try:
            _tray_loop(wb, ready)
        except Exception as exc:
            errors.append(exc)
            ready.set()

    t = threading.Thread(target=worker, name="et-tray", daemon=True)
    t.start()
    if not ready.wait(TRAY_TIMEOUT):
        wb.note(f"托盘 {TRAY_TIMEOUT:.0f} 秒内未就绪（可能无桌面托盘环境），降级为后台常驻")
        _headless(wb)
        return
    if errors:
        wb.note(f"托盘不可用，降级为后台常驻：{errors[0]!r}")
        _headless(wb)
        return
    t.join()


def main() -> int:
    ap = argparse.ArgumentParser(description=APP_TITLE + " 启动器")
    ap.add_argument("--self-test", action="store_true", help="启动 → 就绪 → 关闭，写出自检结果")
    ap.add_argument("--no-browser", action="store_true", help="不自动打开应用窗口")
    try:
        args = ap.parse_args()
    except SystemExit:
        return 2

    host = os.getenv("ET_HOST", "127.0.0.1").strip() or "127.0.0.1"
    try:
        port = int(os.getenv("ET_PORT", "8765"))
    except ValueError:
        port = 8765

    if not claim_single_instance():
        if focus_app_window():
            return 0
        # A previous launcher is still serving but its window was closed or
        # crashed. Start the native host against that existing server.
        try:
            existing_root = find_root()
            existing_host = (existing_root / "native_window" /
                             "EbookTranslatorWindow.exe") if existing_root else None
            if existing_host and existing_host.is_file():
                try:
                    existing_port = int(os.getenv("ET_PORT", "8765"))
                except ValueError:
                    existing_port = 8765
                subprocess.Popen([str(existing_host),
                                  f"http://127.0.0.1:{existing_port}/"],
                                 close_fds=True)
        except OSError:
            pass
        return 0

    root = find_root()
    if root is None:
        text = (
            "未找到翻译台源码目录（需要同时有 run.py 与 app/main.py）。\n\n"
            "请把本 exe 放在 ebook-translator 文件夹里，或创建桌面快捷方式，\n"
            "也可以设置环境变量 ET_PROJECT_DIR 指向项目文件夹。"
        )
        fallback = Path(__file__).resolve().parent / "data"
        try:
            fallback.mkdir(parents=True, exist_ok=True)
            with (fallback / LOG_NAME).open("a", encoding="utf-8") as f:
                f.write(f"[{_now()}] 未找到项目根目录，启动中止。\n")
        except OSError:
            pass
        if args.self_test:
            _write_selftest(fallback.parent,
                            {"ok": False, "at": _now(), "steps": ["find_root: failed"],
                             "message": text})
        else:
            message_box(text, error=True)
        return 1

    interactive = (not args.self_test) and (os.getenv("ET_LAUNCHER_UI", "1") != "0")
    python = ensure_python(root, interactive)
    if not python and interactive:
        # ensure_python already explained the situation to the user.
        return 1

    wb = Workbench(root, python, host, port)
    atexit.register(wb.stop)
    wb.note(
        f"启动器启动 | root={root} | python={python or '未找到'} | "
        f"url={wb.url} | self_test={args.self_test} | frozen={getattr(sys, 'frozen', False)}"
    )

    if args.self_test:
        return self_test(wb)

    if os.getenv("ET_LAUNCHER_UI", "1") == "0":
        ok = wb.start()
        if ok and not args.no_browser:
            wb.open_browser()
        if not ok:
            message_box(wb.message, error=True)
            return 1
        _headless(wb)
        return 0

    run_tray(wb, open_browser=not args.no_browser)
    return 0


if __name__ == "__main__":
    sys.exit(main())
