"""Open folders/files with the desktop shell, including restricted DSH paths."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


def open_folder(path: str | Path, select: bool = False) -> None:
    """Open a folder (or select a file) in the system file manager.

    ``os.startfile`` can raise WinError 5 on directories carrying a Low
    mandatory-integrity label from a sandboxed workspace. Explorer's own
    command line is not subject to that shell-association check, so use it as
    a fallback instead of failing the UI action.
    """
    target = Path(os.path.expandvars(os.path.expanduser(str(path)))).resolve()
    folder = target.parent if target.is_file() else target
    if sys.platform == "win32":
        try:
            os.startfile(str(target if target.is_dir() else folder))
            return
        except OSError as first:
            try:
                if select and target.is_file():
                    subprocess.Popen(["explorer.exe", "/select," + str(target)],
                                     close_fds=True)
                else:
                    subprocess.Popen(["explorer.exe", str(folder)], close_fds=True)
                return
            except OSError:
                raise first
    if sys.platform.startswith("linux"):
        if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
            raise OSError("当前为无图形桌面环境（DISPLAY/WAYLAND_DISPLAY 未设置）")
        if select and target.is_file() and shutil.which("dbus-send"):
            try:
                subprocess.run(
                    [
                        "dbus-send", "--session",
                        "--dest=org.freedesktop.FileManager1",
                        "--type=method_call",
                        "/org/freedesktop/FileManager1",
                        "org.freedesktop.FileManager1.ShowItems",
                        f"array:string:{target.as_uri()}",
                        "string:",
                    ],
                    timeout=2,
                    check=True,
                )
                return
            except (OSError, subprocess.SubprocessError):
                pass
        xdg = shutil.which("xdg-open")
        if xdg:
            subprocess.Popen([xdg, str(target if target.is_dir() else folder)], close_fds=True)
            return
    import webbrowser
    webbrowser.open(folder.as_uri())
