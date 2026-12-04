"""Build the native WebView2 window host (C# / .NET Framework 4.8).

Requires the Microsoft.Web.WebView2 assemblies in native_window/lib (already
vendored) and the .NET Framework C# compiler shipped with Windows.

Usage:
    .venv/Scripts/python.exe native_window/build_host.py

The launcher prefers native_window/EbookTranslatorWindow.exe; if it is missing
it falls back to a chromeless Chrome/Edge --app window.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOST = ROOT / "native_window"
CSC = Path(os.getenv("WINDIR", r"C:\Windows")) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
LIB = HOST / "lib"
ICON = ROOT / "assets" / "app.ico"


def main() -> int:
    if not CSC.is_file():
        print("csc.exe not found:", CSC)
        return 1
    required = ["Microsoft.Web.WebView2.Core.dll",
                "Microsoft.Web.WebView2.WinForms.dll", "WebView2Loader.dll"]
    missing = [name for name in required if not (LIB / name).is_file()]
    if missing:
        print("missing WebView2 assemblies in native_window/lib:", ", ".join(missing))
        return 1

    build_dir = HOST
    build_dir.mkdir(parents=True, exist_ok=True)
    temp_exe = build_dir / "host_next.exe"
    try:
        temp_exe.unlink()
    except OSError:
        pass
    cmd = [str(CSC), "/nologo", "/target:winexe", "/platform:x64",
           f"/out:{temp_exe}",
           "/r:System.dll", "/r:System.Core.dll",
           "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
           "/r:" + str(CSC.parent / "WPF" / "WindowsBase.dll"),
           "/r:" + str(CSC.parent / "WPF" / "UIAutomationClient.dll"),
           "/r:" + str(CSC.parent / "WPF" / "UIAutomationTypes.dll"),
           f"/r:{LIB / 'Microsoft.Web.WebView2.Core.dll'}",
           f"/r:{LIB / 'Microsoft.Web.WebView2.WinForms.dll'}"]
    if ICON.is_file():
        cmd.append(f"/win32icon:{ICON}")
    cmd.append(str(HOST / "EbookTranslatorWindow.cs"))
    print("building native host ...")
    result = subprocess.run(cmd, cwd=str(ROOT))
    if result.returncode:
        return result.returncode
    shutil.copy2(temp_exe, HOST / "EbookTranslatorWindow.exe")
    try:
        temp_exe.unlink()
    except OSError:
        pass
    for name in required:
        shutil.copy2(LIB / name, HOST / name)
    print("OK:", HOST / "EbookTranslatorWindow.exe")
    return 0


if __name__ == "__main__":
    sys.exit(main())
