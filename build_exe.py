"""Rebuild the launcher exe.

Only launcher.py is frozen into the exe. The actual workbench (app/, run.py,
app/static/, .venv/) stays on disk, so editing business code never requires
a rebuild. Re-run this script only when launcher.py itself changes.

Usage:
    .venv/Scripts/python.exe build_exe.py
or double-click build_exe.bat (which installs PyInstaller if missing).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
PY = VENV_PY if VENV_PY.is_file() else Path(sys.executable)
NAME = "EbookTranslator"
DELIVERABLE = ROOT / "电子书翻译台.exe"
ICON = ROOT / "assets" / "app.ico"

# Business dependencies must stay OUTSIDE the exe; they live in .venv.
EXCLUDES = (
    "numpy", "scipy", "pandas", "matplotlib", "PIL",
    "lxml", "fitz", "fastapi", "uvicorn", "httpx", "pydantic",
    "pymupdf", "openpyxl", "docx", "sqlalchemy",
    # The launcher uses a pure-ctypes Win32 tray; tkinter is not needed
    # and this Python build does not ship it.
    "tkinter", "_tkinter", "tkinter.ttk",
)
HIDDEN: tuple[str, ...] = ()


def main() -> int:
    check = subprocess.run(
        [str(PY), "-m", "PyInstaller", "--version"],
        cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    if check.returncode != 0:
        print("PyInstaller missing. Run build_exe.bat once, or:")
        print(f"  {PY} -m pip install \"pyinstaller>=6,<7\"")
        return 1
    print("PyInstaller", (check.stdout or "").strip())

    if not (ROOT / "launcher.py").is_file():
        print("launcher.py not found")
        return 1

    if not ICON.is_file():
        icon_script = ROOT / "scripts" / "make_launcher_icon.py"
        if icon_script.is_file():
            print("generating icon ...")
            subprocess.run([str(PY), str(icon_script)], cwd=str(ROOT), check=False)

    cmd: list[str] = [
        str(PY), "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--noconsole",
        "--name", NAME,
        "--distpath", str(ROOT / "dist"),
        "--workpath", str(ROOT / "build" / "work"),
        "--specpath", str(ROOT / "build"),
    ]
    for mod in EXCLUDES:
        cmd += ["--exclude-module", mod]
    for mod in HIDDEN:
        cmd += ["--hidden-import", mod]
    if ICON.is_file():
        cmd += ["--icon", str(ICON)]
    cmd.append(str(ROOT / "launcher.py"))

    print("building ...")
    r = subprocess.run(cmd, cwd=str(ROOT))
    if r.returncode != 0:
        print("PyInstaller failed with code", r.returncode)
        return r.returncode

    src = ROOT / "dist" / (NAME + ".exe")
    if not src.is_file():
        print("expected output missing:", src)
        return 1
    if DELIVERABLE.exists():
        # DSH-created files can carry a Low integrity label; rewriting such a
        # file may otherwise fail with PermissionError. Restore Medium first.
        if os.name == "nt":
            try:
                subprocess.run(["icacls", str(DELIVERABLE),
                                "/setintegritylevel", "Medium"],
                               check=False, timeout=20)
            except (OSError, subprocess.SubprocessError):
                pass
        try:
            DELIVERABLE.unlink()
        except OSError:
            backup = DELIVERABLE.with_name(DELIVERABLE.stem + ".old.exe")
            try:
                if backup.exists():
                    backup.unlink()
                DELIVERABLE.rename(backup)
            except OSError:
                pass
    shutil.copy2(src, DELIVERABLE)
    # A workspace created by a sandboxed agent can mark copied files with a Low
    # integrity label; a PyInstaller one-file exe marked Low starts and exits
    # silently (no window, no log). Restore the normal level so double-click
    # works. Best effort: the exe still builds if icacls is unavailable.
    if os.name == "nt":
        try:
            subprocess.run(["icacls", str(DELIVERABLE), "/setintegritylevel", "Medium"],
                           check=False, timeout=20)
        except (OSError, subprocess.SubprocessError):
            pass
    print()
    print("OK:", DELIVERABLE)
    print("size: %.1f MB" % (DELIVERABLE.stat().st_size / 1024 / 1024))
    print("source kept on disk:", ROOT / "app")
    print("edit app/*.py any time - no rebuild needed, just restart the workbench")
    return 0


if __name__ == "__main__":
    sys.exit(main())
