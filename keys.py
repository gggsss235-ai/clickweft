"""Turns key presses into shortcut labels such as ``Ctrl+S``.

Privacy first: only *shortcuts* are ever reported, meaning a key pressed together with
Ctrl, Alt or the Windows key, or a function key. Typing a password, a message or any
other text produces nothing, and the tracker keeps no history of what was pressed.

The module is plain Python with no ``pynput`` import. It reads the ``name`` of special
keys (``Key.ctrl_l.name == "ctrl_l"``) and the ``char`` and ``vk`` of the others, so
it can be tested anywhere and does not depend on the keyboard backend.
"""

from __future__ import annotations

import re
from typing import Callable

# Order used when several modifiers are held, so a label never depends on press order.
MODIFIER_ORDER = ("Ctrl", "Alt", "Shift", "Win")
# Modifiers that turn an ordinary key into a shortcut. Shift alone only types capitals.
SHORTCUT_MODIFIERS = frozenset({"Ctrl", "Alt", "Win"})

_MODIFIER_NAMES = {
    "ctrl": "Ctrl", "ctrl_l": "Ctrl", "ctrl_r": "Ctrl",
    "alt": "Alt", "alt_l": "Alt", "alt_r": "Alt",
    "cmd": "Win", "cmd_l": "Win", "cmd_r": "Win",
    "shift": "Shift", "shift_l": "Shift", "shift_r": "Shift",
}

_NAMED_KEYS = {
    "enter": "Enter", "esc": "Esc", "space": "Space", "tab": "Tab",
    "backspace": "Backspace", "delete": "Delete", "insert": "Insert",
    "home": "Home", "end": "End", "page_up": "Page Up", "page_down": "Page Down",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "print_screen": "PrtSc", "pause": "Pause", "menu": "Menu",
    "caps_lock": "Caps Lock", "num_lock": "Num Lock", "scroll_lock": "Scroll Lock",
}

# Windows virtual-key codes for punctuation keys, which have no usable ``char`` while
# Ctrl is held. They name the key by the symbol it types on the current layout.
_PUNCTUATION_VK = {
    0xBA: ";", 0xBB: "+", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/", 0xC0: "`",
    0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'",
}

_FUNCTION_KEY = re.compile(r"f([1-9]|1[0-9]|2[0-4])")

# The app's own global shortcuts (see recorder.HOTKEYS) must never become steps.
RESERVED = ((frozenset({"Ctrl", "Shift"}), "F9"), (frozenset({"Ctrl", "Shift"}), "F10"))


def modifier_of(key) -> str | None:
    """Ctrl, Alt, Shift or Win when ``key`` is that modifier (left or right), else None."""
    return _MODIFIER_NAMES.get(getattr(key, "name", None))


def parts(label: str) -> list[str]:
    """Split ``"Ctrl+Shift+S"`` into ``["Ctrl", "Shift", "S"]``; the ``+`` key itself survives."""
    if not label:
        return []
    if label.endswith("+"):  # "Ctrl++" is Ctrl and the plus key
        return [part for part in label[:-1].split("+") if part] + ["+"]
    return label.split("+")


def _is_special(key) -> bool:
    return isinstance(getattr(key, "name", None), str)


def _printable(character) -> bool:
    return bool(character) and len(character) == 1 and character.isprintable() \
        and not character.isspace()


def key_name(key) -> str | None:
    """Readable name of a non-modifier key, or None when it should not be recorded."""
    name = getattr(key, "name", None)
    if isinstance(name, str):  # a special key such as Key.f5 or Key.enter
        if _FUNCTION_KEY.fullmatch(name):
            return name.upper()
        return _NAMED_KEYS.get(name)  # media keys and the like are left out

    character, code = getattr(key, "char", None), getattr(key, "vk", None)
    if _printable(character):
        return character.upper() if character.isalpha() else character
    if isinstance(code, int):  # Ctrl turns the character into a control code: use the key code
        if 0x41 <= code <= 0x5A or 0x61 <= code <= 0x7A:
            return chr(code).upper()
        if 0x30 <= code <= 0x39:
            return chr(code)
        if 0x60 <= code <= 0x69:
            return f"Num {code - 0x60}"
        return _PUNCTUATION_VK.get(code)
    return None


def _identity(key):
    """What makes two events the same physical key (auto-repeat detection)."""
    code = getattr(key, "vk", None)
    if code is None and hasattr(key, "value"):
        code = getattr(key.value, "vk", None)
    return code if code is not None else (getattr(key, "name", None) or getattr(key, "char", None))


class Tracker:
    """Follows modifier keys and names the shortcut each key press forms.

    ``press`` returns a label such as ``"Ctrl+Shift+S"`` for a shortcut and ``None`` for
    everything else, including auto-repeat of a key that is still held down.

    ``physical`` is an optional ``callable(modifier) -> bool`` asking the system whether a
    modifier is really down. Windows swallows the release of some keys (Win+L locks the
    screen first), and without this check one lost release would make every later key
    look like a shortcut.
    """

    def __init__(self, physical: Callable[[str], bool] | None = None) -> None:
        self.physical = physical
        self._held: set[str] = set()  # names of the modifier keys that are down
        self._down: set = set()  # identities of the other keys that are down

    def press(self, key) -> str | None:
        modifier = modifier_of(key)
        if modifier:
            self._held.add(key.name)
            return None
        identity = _identity(key)
        if identity in self._down:
            return None  # auto-repeat
        self._down.add(identity)

        held = self._modifiers()
        name = key_name(key)
        if name is None:
            return None
        is_function = _is_special(key) and _FUNCTION_KEY.fullmatch(key.name) is not None
        if not (held & SHORTCUT_MODIFIERS) and not is_function:
            return None  # ordinary typing
        # AltGr reaches us as Ctrl+Alt. If that produced a character, the user is typing
        # it (an "@" or a "€"), not using a shortcut.
        if {"Ctrl", "Alt"} <= held and _printable(getattr(key, "char", None)):
            return None
        if any(held == modifiers and name == reserved for modifiers, reserved in RESERVED):
            return None
        return "+".join([m for m in MODIFIER_ORDER if m in held] + [name])

    def release(self, key) -> None:
        if modifier_of(key):
            self._held.discard(key.name)
        else:
            self._down.discard(_identity(key))

    def reset(self) -> None:
        self._held.clear()
        self._down.clear()

    def _modifiers(self) -> frozenset[str]:
        held = {_MODIFIER_NAMES[name] for name in self._held}
        if self.physical:
            for modifier in list(held):
                if not self.physical(modifier):  # its release was never reported
                    held.discard(modifier)
                    self._held = {name for name in self._held
                                  if _MODIFIER_NAMES[name] != modifier}
        return frozenset(held)
