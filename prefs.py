"""A tiny local settings file, for choices worth remembering between sessions.

It stores a few numbers such as how wide the preview pane is. Nothing here uses the network,
and the file holds no captures, captions or other content of a journey. If the file cannot be
read or written (read-only profile, damaged JSON) the app simply uses its defaults.

Location: ``%APPDATA%\\ClickWeft\\settings.json`` on Windows, ``$XDG_CONFIG_HOME/clickweft`` or
``~/.config/clickweft`` elsewhere. Set ``CLICKWEFT_CONFIG_DIR`` to use another folder.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

FILE_NAME = "settings.json"


def folder() -> Path:
    override = os.environ.get("CLICKWEFT_CONFIG_DIR")
    if override:
        return Path(override)
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "ClickWeft"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "clickweft"


def load() -> dict:
    """All saved settings, or an empty dict when there are none or the file is unreadable."""
    try:
        data = json.loads((folder() / FILE_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def number(name: str, default: float, low: float, high: float) -> float:
    """A saved number, or ``default`` when it is missing, not a number or out of range."""
    value = load().get(name)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        return default
    return float(value)


def update(**values) -> None:
    """Merge ``values`` into the settings file. Failures are ignored on purpose."""
    try:
        target = folder()
        target.mkdir(parents=True, exist_ok=True)
        data = {**load(), **values}
        partial = target / (FILE_NAME + ".tmp")
        partial.write_text(json.dumps(data, indent=2), encoding="utf-8")
        partial.replace(target / FILE_NAME)  # never leave a half-written file behind
    except OSError:
        pass
