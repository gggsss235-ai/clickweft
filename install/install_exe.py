"""Build the single-file program with PyInstaller: dist/ClickWeft.exe on Windows.

Run it from anywhere, with the Python that has the requirements installed::

    python install/install_exe.py              # normal build, no console window
    python install/install_exe.py --console    # debug build: errors show in a console window
    python install/install_exe.py --dry-run    # only print the PyInstaller command

Like install_requirement.py it is plain Python, so it does not depend on PowerShell scripts being
allowed or on ``pyinstaller`` being in PATH. A Windows .exe can only be built on Windows.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "ClickWeft"
REQUIRED = {"customtkinter": "customtkinter", "mss": "mss", "pynput": "pynput", "PIL": "Pillow",
            "PyInstaller": "pyinstaller"}


def version() -> str:
    match = re.search(r'^VERSION\s*=\s*"([^"]+)"', (ROOT / "main.py").read_text(encoding="utf-8"), re.M)
    return match.group(1) if match else "?"


def has(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def build_command(console: bool) -> list[str]:
    command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile",
               "--console" if console else "--windowed", "--name", NAME,
               "--icon", "assets/app_icon.ico", "--add-data", f"assets{os.pathsep}assets",
               "--collect-all", "customtkinter"]
    if has("winrt"):  # the offline OCR packages are optional
        command += ["--collect-submodules", "winrt"]
    if os.name == "nt":
        command += ["--hidden-import", "pynput.mouse._win32", "--hidden-import", "pynput.keyboard._win32"]
    return command + ["main.py"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"Build {NAME} with PyInstaller.")
    parser.add_argument("--console", action="store_true", help="keep a console window so errors are visible")
    parser.add_argument("--dry-run", action="store_true", help="print the command and stop")
    args = parser.parse_args(argv)

    command = build_command(args.console)
    if args.dry_run:
        print(" ".join(f'"{c}"' if " " in c else c for c in command))
        return 0

    print(f"Building {NAME} {version()} with Python {sys.version.split()[0]}")
    if os.name != "nt":
        print("Warning: this is not Windows, so the result will not be a Windows .exe.")
    missing = [package for module, package in REQUIRED.items() if not has(module)]
    if missing:
        print("Missing packages: " + ", ".join(missing))
        print("Install them first:   python install/install_requirement.py")
        return 1
    if not (ROOT / "assets" / "app_icon.ico").exists():
        print("Creating the icon files ...")
        if subprocess.call([sys.executable, str(ROOT / "assets" / "make_icon.py")], cwd=ROOT) != 0:
            return 1
    if not has("winrt") and os.name == "nt":
        print("Note: the offline text recognition packages are not installed, so Smart blur and "
              "Auto-redact will only work as a plain drag blur in this build.")

    started = time.time()
    code = subprocess.call(command, cwd=ROOT)
    if code != 0:
        print(f"\nPyInstaller failed (exit code {code}). Read the last lines above; "
              "try --console for a build that shows runtime errors.")
        return code

    program = ROOT / "dist" / (NAME + (".exe" if os.name == "nt" else ""))
    if not program.exists():
        print(f"\nPyInstaller finished but {program} is missing.")
        return 1
    digest = hashlib.sha256(program.read_bytes()).hexdigest()
    (program.parent / f"{program.name}.sha256").write_text(f"{digest} *{program.name}\n", encoding="utf-8")
    print(f"\nDone in {time.time() - started:.0f} s: {program}  ({program.stat().st_size / 1e6:.1f} MB)")
    print(f"SHA-256: {digest}")
    print("Run it once and try a recording before you publish it. Attach the file to a GitHub Release "
          "and paste the SHA-256 in the notes (it is also saved next to the program).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
