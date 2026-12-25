"""Install the Python packages ClickWeft needs.

Run it from anywhere, with the Python you want to use::

    python install/install_requirement.py            # install into the current Python
    python install/install_requirement.py --venv     # or into a private .venv folder

It is a plain Python script on purpose: it works even when Windows refuses to run PowerShell
scripts (``.ps1``) and needs no virtual environment to be activated. Installing packages needs
an internet connection once; ClickWeft itself never uses the network.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import sysconfig
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQUIREMENTS = ROOT / "requirements.txt"
MIN_PYTHON = (3, 10)


def venv_python(folder: Path) -> Path:
    return folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def run(command: list[str]) -> int:
    print("$", " ".join(command), flush=True)
    return subprocess.call(command, cwd=ROOT)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install ClickWeft's requirements.")
    parser.add_argument("--venv", nargs="?", const=".venv", metavar="FOLDER",
                        help="create (if needed) and use a virtual environment; default folder: .venv")
    parser.add_argument("--upgrade-pip", action="store_true", help="update pip first")
    args = parser.parse_args(argv)

    if sys.version_info < MIN_PYTHON:
        print(f"ClickWeft needs Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer; this is {sys.version.split()[0]}.")
        return 1
    if not REQUIREMENTS.exists():
        print(f"Cannot find {REQUIREMENTS}. Run this script from a full copy of the project.")
        return 1

    python = Path(sys.executable)
    managed = Path(sysconfig.get_path("stdlib")) / "EXTERNALLY-MANAGED"
    if not args.venv and sys.prefix == sys.base_prefix and managed.exists():
        print("This Python refuses direct package installs (PEP 668), so a private .venv folder is used instead.")
        args.venv = ".venv"
    if args.venv:
        folder = (ROOT / args.venv).resolve()
        if not venv_python(folder).exists():
            print(f"Creating the virtual environment in {folder} ...", flush=True)
            venv.EnvBuilder(with_pip=True).create(folder)
        python = venv_python(folder)

    if args.upgrade_pip and run([str(python), "-m", "pip", "install", "--upgrade", "pip"]) != 0:
        return 1
    code = run([str(python), "-m", "pip", "install", "-r", str(REQUIREMENTS)])
    if code != 0:
        print("\nThe installation failed. Check your internet connection and read the message above.")
        return code

    checks = ["customtkinter", "mss", "pynput", "PIL", "PyInstaller"]
    check = run([str(python), "-c", "import " + ", ".join(checks)])
    if check != 0:
        print("\nThe packages were installed, but importing them failed (see the error above). "
              "If it mentions tkinter, reinstall Python with Tcl/Tk; on Linux a graphical session is needed.")
        return 1
    if os.name == "nt":  # optional: offline text recognition for Smart blur and Auto-redact
        ocr = subprocess.call([str(python), "-c", "import winrt.windows.media.ocr"], cwd=ROOT,
                              stderr=subprocess.DEVNULL)
        print("\nOffline text recognition packages:", "installed" if ocr == 0 else
              "missing (Smart blur and Auto-redact will only work as a plain drag blur)")

    shown = f'"{python}"' if " " in str(python) else str(python)
    print(f"\nAll set. Start the program:   {shown} main.py")
    print(f"Build the .exe:               {shown} install/install_exe.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
