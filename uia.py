"""Names the control under a click through Windows UI Automation.

Everything stays on the machine: the lookup talks to the ``UIAutomationCore``
COM server that ships with Windows. Only ``ctypes`` is used. The handful of COM
methods that are needed are called straight through their vtables, so no type
library has to be generated at run time (slow, and fragile inside a PyInstaller
build) and no extra package has to be installed.

Threading
---------
The mouse hook must never wait for UI Automation, which can take tens of
milliseconds and sometimes seconds when the target application is busy.
``Probe.submit`` only queues the coordinates and returns at once. A dedicated
daemon thread owns the COM objects (COM objects must not hop between threads)
and the recorder's writer thread collects the answer later, with a timeout.

The query is started at the beginning of the hook, so it runs in parallel with
the screen capture, while the clicked interface is still unchanged.
"""

from __future__ import annotations

import ctypes
import queue
import sys
import threading
import time
import uuid

IS_WINDOWS = sys.platform == "win32"

WAIT = 0.8  # seconds the writer thread waits for one answer
STALE_AFTER = 2.0  # a request older than this is dropped unanswered
MAX_CLIMB = 3  # how many parents to inspect when the click hit a label or icon
MAX_NAME = 60

# UIA_*ControlTypeId -> (verb, noun). A noun turns "Click 'Save'" into
# "Click the 'Save' link". Types that are missing here never produce a caption.
KINDS: dict[int, tuple[str, str]] = {
    50000: ("Click", ""),  # Button
    50002: ("Toggle", ""),  # CheckBox
    50003: ("Click", "dropdown"),  # ComboBox
    50004: ("Click", "field"),  # Edit
    50005: ("Click", "link"),  # Hyperlink
    50006: ("Click", "image"),  # Image
    50007: ("Select", ""),  # ListItem
    50011: ("Select", ""),  # MenuItem
    50013: ("Select", ""),  # RadioButton
    50019: ("Select", "tab"),  # TabItem
    50020: ("Click", "text"),  # Text
    50024: ("Select", ""),  # TreeItem
    50029: ("Select", ""),  # DataItem
    50031: ("Click", ""),  # SplitButton
    50035: ("Click", "column header"),  # HeaderItem
}
LABELS = {50006, 50020}  # only used when no real control is found around them
INTERACTIVE = set(KINDS) - LABELS
TRANSPARENT = {50006, 50020, 50025, 50026, 50027, 50033}  # Image, Text, Custom, Group, Thumb, Pane
BUTTON_VERBS = {"right": "Right-click", "middle": "Middle-click", "double": "Double-click"}


def clean(name: str) -> str:
    """One short line: no tabs (menu accelerators), line breaks or runaway text."""
    name = " ".join(name.split("\t")[0].split())
    return name if len(name) <= MAX_NAME else name[: MAX_NAME - 1].rstrip() + "…"


def caption(button: str, type_id: int, name: str) -> str:
    """The step caption for a control, or an empty string when there is nothing useful."""
    kind, name = KINDS.get(type_id), clean(name or "")
    if not kind or not name:
        return ""
    verb, noun = kind
    verb = BUTTON_VERBS.get(button, verb)
    return f"{verb} the '{name}' {noun}" if noun else f"{verb} '{name}'"


def resolve(session, x: int, y: int) -> tuple[int, str] | None:
    """Find the control a click at x, y landed on.

    ``session`` needs ``element_at``, ``describe``, ``parent`` and ``release``;
    keeping it abstract lets the selection logic run without Windows.
    """
    element = session.element_at(x, y)
    if not element:
        return None
    owned, best, current = [element], None, element
    try:
        for _ in range(MAX_CLIMB + 1):
            type_id, name = session.describe(current)
            name = clean(name)
            if name and type_id in INTERACTIVE:
                return type_id, name
            if best is None and name and type_id in LABELS:
                best = (type_id, name)
            if type_id not in TRANSPARENT:
                break
            parent = session.parent(current)
            if not parent:
                break
            owned.append(parent)
            current = parent
        return best
    finally:
        for item in owned:
            session.release(item)


class Lookup:
    """The pending answer for one click."""

    __slots__ = ("done", "answer")

    def __init__(self) -> None:
        self.done = threading.Event()
        self.answer: tuple[int, str] | None = None

    def result(self, timeout: float) -> tuple[int, str] | None:
        """``(control type id, name)``, or None when unknown or not ready in time."""
        return self.answer if self.done.wait(timeout) else None


# COM through ctypes (Windows only) --------------------------------------------

if IS_WINDOWS:
    from ctypes import wintypes

    class _GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                    ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]

        @classmethod
        def of(cls, text: str) -> "_GUID":
            return cls.from_buffer_copy(uuid.UUID(text).bytes_le)

    _ole32 = ctypes.WinDLL("ole32")
    _oleaut32 = ctypes.WinDLL("oleaut32")
    _ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    _ole32.CoInitializeEx.restype = ctypes.c_long
    _ole32.CoCreateInstance.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    _ole32.CoCreateInstance.restype = ctypes.c_long
    _oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]

    CLSID_CUIAutomation = _GUID.of("ff48dba4-60ef-4201-aa87-54103eef594e")
    IID_IUIAutomation = _GUID.of("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee")
    COINIT_MULTITHREADED, CLSCTX_INPROC_SERVER = 0, 1

    # Vtable slots, counted from the interface definitions in the Windows SDK.
    _RELEASE = 2
    _AUTOMATION_ELEMENT_FROM_POINT, _AUTOMATION_CONTROL_VIEW_WALKER = 7, 14
    _ELEMENT_CONTROL_TYPE, _ELEMENT_NAME = 21, 23
    _WALKER_PARENT = 3

    def _slot(obj, index: int, *argtypes):
        """A callable for method ``index`` of COM object ``obj``; call it with ``obj`` first."""
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(table[index])

    class _Session:
        """The COM objects of one thread."""

        def __init__(self) -> None:
            _ole32.CoInitializeEx(None, COINIT_MULTITHREADED)  # S_FALSE / changed mode are fine
            self.automation = ctypes.c_void_p()
            failed = _ole32.CoCreateInstance(ctypes.byref(CLSID_CUIAutomation), None,
                                             CLSCTX_INPROC_SERVER, ctypes.byref(IID_IUIAutomation),
                                             ctypes.byref(self.automation))
            if failed or not self.automation:
                raise OSError(f"UI Automation is not available (0x{failed & 0xFFFFFFFF:08X})")
            self.walker = ctypes.c_void_p()
            failed = _slot(self.automation, _AUTOMATION_CONTROL_VIEW_WALKER,
                           ctypes.POINTER(ctypes.c_void_p))(self.automation, ctypes.byref(self.walker))
            if failed or not self.walker:
                raise OSError("UI Automation has no tree walker")

        def element_at(self, x: int, y: int):
            element = ctypes.c_void_p()
            failed = _slot(self.automation, _AUTOMATION_ELEMENT_FROM_POINT, wintypes.POINT,
                           ctypes.POINTER(ctypes.c_void_p))(self.automation, wintypes.POINT(x, y),
                                                            ctypes.byref(element))
            return element if not failed and element else None

        def describe(self, element) -> tuple[int, str]:
            type_id = ctypes.c_int()
            if _slot(element, _ELEMENT_CONTROL_TYPE, ctypes.POINTER(ctypes.c_int))(
                    element, ctypes.byref(type_id)):
                type_id.value = 0
            text = ctypes.c_void_p()
            name = ""
            if not _slot(element, _ELEMENT_NAME, ctypes.POINTER(ctypes.c_void_p))(
                    element, ctypes.byref(text)) and text:
                name = ctypes.wstring_at(text)
                _oleaut32.SysFreeString(text)
            return type_id.value, name

        def parent(self, element):
            found = ctypes.c_void_p()
            failed = _slot(self.walker, _WALKER_PARENT, ctypes.c_void_p,
                           ctypes.POINTER(ctypes.c_void_p))(self.walker, element, ctypes.byref(found))
            return found if not failed and found else None

        def release(self, element) -> None:
            _slot(element, _RELEASE)(element)

        def close(self) -> None:
            self.release(self.walker)
            self.release(self.automation)


class Probe:
    """Answers "what is at x, y?" on a background thread. Never blocks the caller."""

    def __init__(self) -> None:
        self.enabled = IS_WINDOWS
        self._requests: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def warm_up(self) -> None:
        """Start the worker early so the first click does not pay for COM start-up."""
        if not self.enabled:
            return
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="uia", daemon=True)
                self._thread.start()

    def submit(self, x: int, y: int) -> Lookup | None:
        """Queue a lookup. Returns None when UI Automation cannot be used."""
        if not self.enabled:
            return None
        self.warm_up()
        lookup = Lookup()
        self._requests.put((lookup, x, y, time.monotonic()))
        return lookup

    def _run(self) -> None:
        try:
            session = _Session()
        except Exception:  # not available here: captions fall back to the window title
            self.enabled = False
            self._drain()
            return
        while True:
            lookup, x, y, queued = self._requests.get()
            try:
                if time.monotonic() - queued <= STALE_AFTER:
                    lookup.answer = resolve(session, x, y)
            except Exception:
                lookup.answer = None
            finally:
                lookup.done.set()

    def _drain(self) -> None:
        while True:
            try:
                self._requests.get_nowait()[0].done.set()
            except queue.Empty:
                return
