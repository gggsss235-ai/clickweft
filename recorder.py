"""Global mouse listener and screen capture engine.

Threading model
---------------
* Hook threads (pynput): on mouse-down, and on a keyboard shortcut, they grab raw
  pixels *synchronously*. On Windows the low-level hooks hold back the click or
  the key until the callback returns, so the frame shows the interface before it
  reacts. Only shortcuts are reported (see ``keys.py``), never typed text.
* Writer thread: turns raw frames into PNG files (the slow part), applies Smart
  Crop and collects the control names that ``uia.Probe`` looked up meanwhile.
* UI thread: never called directly. It only reads ``Recorder.events``.
"""

from __future__ import annotations

import ctypes
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path

import mss
from PIL import Image
from pynput import keyboard, mouse

import keys
import uia

IS_WINDOWS = sys.platform == "win32"
HIDE_TIMEOUT = 0.3  # seconds; must stay well below the Windows hook timeout
CROP_FRACTION = 0.5  # Smart Crop keeps this share of the width and of the height ...
CROP_MIN = (640, 400)  # ... but never less than this many pixels ...
CROP_SKIP = 0.8  # ... and leaves the frame alone when the crop would keep this much of it
SLOW_LOOKUP = 0.05  # writer-thread patience once UI Automation stopped answering in time
# Function keys avoid clashes with AltGr and behave the same on every keyboard layout.
HOTKEYS = {"<ctrl>+<shift>+<f9>": "toggle", "<ctrl>+<shift>+<f10>": "stop"}


class CaptureMode(str, Enum):
    SCREEN = "Screen"  # the monitor that was clicked
    WINDOW = "Window"  # the window that was clicked


@dataclass
class Step:
    image_path: Path
    x: int  # click position inside the image
    y: int
    screen_x: int  # click position on the virtual desktop
    screen_y: int
    width: int
    height: int
    button: str
    caption: str
    window_title: str = ""
    taken_at: str = ""
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)
    marker: bool = True  # draw the click circle on this step
    original_path: Path | None = None  # untouched capture, set once the image was edited
    original_x: int = 0
    original_y: int = 0
    keys: str = ""  # the shortcut for a keyboard step, such as "Ctrl+S"; empty for a click


# Events delivered to the UI thread --------------------------------------------

@dataclass
class StepAdded:
    count: int


@dataclass
class HideOverlay:
    done: threading.Event  # the UI sets this once the overlay is off screen


@dataclass
class ShowOverlay:
    pass


@dataclass
class Finished:
    steps: list[Step]


@dataclass
class Failed:
    message: str


@dataclass
class Hotkey:
    action: str  # "toggle" or "stop"


def smart_crop_box(width: int, height: int, x: int, y: int) -> tuple[int, int, int, int] | None:
    """Crop rectangle (left, top, right, bottom) centred on a click, or None to keep the frame.

    The box is shifted, never shrunk, to stay inside the image, so a click near
    an edge ends up off-centre but the crop keeps its size.
    """
    box_w = min(width, max(CROP_MIN[0], round(width * CROP_FRACTION)))
    box_h = min(height, max(CROP_MIN[1], round(height * CROP_FRACTION)))
    if box_w * box_h >= CROP_SKIP * width * height:
        return None
    left = min(max(x - box_w // 2, 0), width - box_w)
    top = min(max(y - box_h // 2, 0), height - box_h)
    return left, top, left + box_w, top + box_h


def default_caption(button: str, title: str, screen_x: int, screen_y: int) -> str:
    """Caption used when UI Automation could not name the control."""
    verb = "Double-click" if button == "double" else f"{button.capitalize()} click"
    place = f"in “{title[:60]}”" if title else f"at ({screen_x}, {screen_y})"
    return f"{verb} {place}"


# Windows helpers --------------------------------------------------------------

if IS_WINDOWS:
    from ctypes import wintypes

    # Private DLL handles, so our argtypes never clash with pynput's.
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _dwmapi = ctypes.WinDLL("dwmapi")
    _user32.WindowFromPoint.argtypes = [wintypes.POINT]
    _user32.WindowFromPoint.restype = wintypes.HWND
    _user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    _user32.GetAncestor.restype = wintypes.HWND
    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = ctypes.c_short
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    _dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

GA_ROOT, GA_ROOTOWNER = 2, 3
DWMWA_EXTENDED_FRAME_BOUNDS = 9
SHELL_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


def set_dpi_awareness() -> None:
    """Make mouse, window and capture coordinates all use physical pixels."""
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # per-monitor aware
    except (AttributeError, OSError):
        ctypes.windll.user32.SetProcessDPIAware()


def _window_text(hwnd) -> str:
    buffer = ctypes.create_unicode_buffer(512)
    _user32.GetWindowTextW(hwnd, buffer, len(buffer))
    return buffer.value.strip()


def _window_rect(hwnd) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    # The DWM bounds exclude the invisible resize borders of Windows 10/11.
    failed = _dwmapi.DwmGetWindowAttribute(
        hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)
    )
    if failed:
        _user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def _describe_window(hwnd) -> tuple[tuple[int, int, int, int] | None, str, bool]:
    """(rectangle, title, belongs_to_this_app) of the top-level window that owns ``hwnd``."""
    if not hwnd:
        return None, "", False
    root = _user32.GetAncestor(hwnd, GA_ROOT) or hwnd
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(root, ctypes.byref(pid))
    if pid.value == os.getpid():
        return None, "", True
    class_name = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(root, class_name, len(class_name))
    if class_name.value in SHELL_CLASSES:
        return None, "", False
    rect, title = _window_rect(root), _window_text(root)
    owner = _user32.GetAncestor(root, GA_ROOTOWNER)
    if owner and owner != root:  # menus and dialogs: keep their parent visible
        other = _window_rect(owner)
        rect = (min(rect[0], other[0]), min(rect[1], other[1]),
                max(rect[2], other[2]), max(rect[3], other[3]))
        title = _window_text(owner) or title
    return rect, title, False


def window_under(x: int, y: int) -> tuple[tuple[int, int, int, int] | None, str, bool]:
    """Return (rectangle, title, belongs_to_this_app) for the window at x, y.

    The rectangle is None for the desktop and taskbar, and on other systems.
    """
    if not IS_WINDOWS:
        return None, "", False
    return _describe_window(_user32.WindowFromPoint(wintypes.POINT(x, y)))


def foreground_window() -> tuple[tuple[int, int, int, int] | None, str, bool]:
    """Like ``window_under`` for the window that has the keyboard focus."""
    if not IS_WINDOWS:
        return None, "", False
    return _describe_window(_user32.GetForegroundWindow())


def modifier_is_down(name: str) -> bool:
    """Whether Ctrl, Alt, Shift or Win is physically held right now (Windows only)."""
    codes = {"Ctrl": (0x11,), "Alt": (0x12,), "Shift": (0x10,), "Win": (0x5B, 0x5C)}[name]
    return any(_user32.GetAsyncKeyState(code) & 0x8000 for code in codes)


SRCCOPY = 0x00CC0020

if IS_WINDOWS:
    class _BitmapInfo(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("width", wintypes.LONG), ("height", wintypes.LONG),
                    ("planes", wintypes.WORD), ("bits", wintypes.WORD),
                    ("compression", wintypes.DWORD), ("image_size", wintypes.DWORD),
                    ("x_ppm", wintypes.LONG), ("y_ppm", wintypes.LONG),
                    ("used", wintypes.DWORD), ("important", wintypes.DWORD),
                    ("colors", wintypes.DWORD * 3)]

    _gdi32 = ctypes.WinDLL("gdi32")
    _user32.GetDC.argtypes, _user32.GetDC.restype = [wintypes.HWND], wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _gdi32.CreateCompatibleDC.argtypes, _gdi32.CreateCompatibleDC.restype = [wintypes.HDC], wintypes.HDC
    _gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
    _gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ
    _gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
    _gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
                                 ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteDC.argtypes = [wintypes.HDC]


def grab_region(left: int, top: int, width: int, height: int) -> Image.Image:
    """Cheap repeated capture of a small area, used for the live glass backdrop.

    Unlike a normal screenshot it omits CAPTUREBLT, which makes the mouse
    cursor flicker when a screen is sampled several times per second.
    """
    if not IS_WINDOWS:
        with mss.MSS() as screen:
            shot = screen.grab({"left": left, "top": top, "width": width, "height": height})
            return Image.frombytes("RGB", tuple(shot.size), bytes(shot.bgra), "raw", "BGRX")
    screen_dc = _user32.GetDC(None)
    memory = _gdi32.CreateCompatibleDC(screen_dc)
    bitmap = _gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    try:
        previous = _gdi32.SelectObject(memory, bitmap)
        copied = _gdi32.BitBlt(memory, 0, 0, width, height, screen_dc, left, top, SRCCOPY)
        _gdi32.SelectObject(memory, previous)  # GetDIBits needs it deselected
        info = _BitmapInfo(size=40, width=width, height=-height, planes=1, bits=32)
        pixels = ctypes.create_string_buffer(width * height * 4)
        if not copied or _gdi32.GetDIBits(memory, bitmap, 0, height, pixels,
                                          ctypes.byref(info), 0) != height:
            raise OSError("Could not sample the screen")
        return Image.frombytes("RGB", (width, height), pixels.raw, "raw", "BGRX")
    finally:
        _gdi32.DeleteObject(bitmap)
        _gdi32.DeleteDC(memory)
        _user32.ReleaseDC(None, screen_dc)


def _double_click_seconds() -> float:
    return ctypes.windll.user32.GetDoubleClickTime() / 1000 if IS_WINDOWS else 0.4


# Capture ----------------------------------------------------------------------

def _monitor_at(monitors: list[dict], x: int, y: int) -> dict:
    for monitor in monitors[1:]:  # monitors[0] is the whole virtual desktop
        if (monitor["left"] <= x < monitor["left"] + monitor["width"]
                and monitor["top"] <= y < monitor["top"] + monitor["height"]):
            return monitor
    return monitors[1]


def _capture_region(monitors, x, y, mode, window_rect, pointer_inside=True) -> dict:
    """The area to grab. A keyboard step passes ``pointer_inside=False``: the focused
    window is what matters there, wherever the mouse pointer happens to be."""
    if mode == CaptureMode.WINDOW and window_rect:
        desktop = monitors[0]
        left = max(window_rect[0], desktop["left"])
        top = max(window_rect[1], desktop["top"])
        right = min(window_rect[2], desktop["left"] + desktop["width"])
        bottom = min(window_rect[3], desktop["top"] + desktop["height"])
        inside = left <= x < right and top <= y < bottom
        if right - left >= 50 and bottom - top >= 50 and (inside or not pointer_inside):
            return {"left": left, "top": top, "width": right - left, "height": bottom - top}
    return _monitor_at(monitors, x, y)


class Recorder:
    """Records one session at a time. Public methods are called by the UI thread."""

    def __init__(self) -> None:
        self.events: queue.Queue = queue.Queue()
        self.mode = CaptureMode.SCREEN
        self.hide_overlay = True  # False when the overlay is excluded from capture
        self.smart_crop = False  # crop new captures around the click (read on the hook thread)
        self.record_keys = True  # also record keyboard shortcuts (read on the hook thread)
        self._probe = uia.Probe()  # names the clicked control without blocking the hook
        self.exclude_rect: tuple[int, int, int, int] | None = None  # overlay bounds
        self._active = False
        self._paused = False
        self._listener: mouse.Listener | None = None
        self._key_listener: keyboard.Listener | None = None
        self._pointer: mouse.Controller | None = None
        self._tracker = keys.Tracker(modifier_is_down if IS_WINDOWS else None)
        self._jobs: queue.Queue = queue.Queue()
        self._folders: list[Path] = []
        self._last_click = (0.0, 0, 0, "")
        self._hotkeys: keyboard.GlobalHotKeys | None = None

    def start_hotkeys(self) -> None:
        """Report the global shortcuts as ``Hotkey`` events. Other keys are ignored."""
        self._hotkeys = keyboard.GlobalHotKeys({
            combo: (lambda name=action: self.events.put(Hotkey(name)))
            for combo, action in HOTKEYS.items()
        })
        self._hotkeys.start()

    def stop_hotkeys(self) -> None:
        if self._hotkeys:
            self._hotkeys.stop()
            self._hotkeys = None

    def new_folder(self) -> Path:
        """A temporary folder that ``cleanup`` will delete."""
        folder = Path(tempfile.mkdtemp(prefix="clickweft-"))
        self._folders.append(folder)
        return folder

    def start(self) -> None:
        if self._active:
            return
        folder = self.new_folder()
        self._jobs = queue.Queue()
        self._last_click = (0.0, 0, 0, "")
        self._probe.warm_up()
        self._tracker.reset()
        listener = mouse.Listener(on_click=self._on_click)
        key_listener = keyboard.Listener(on_press=self._on_key_press,
                                         on_release=self._on_key_release)
        try:
            self._pointer = self._pointer or mouse.Controller()
            listener.start()
            key_listener.start()
        except Exception:  # do not leave a half-started recording behind
            listener.stop()
            key_listener.stop()
            raise
        self._listener, self._key_listener = listener, key_listener
        self._active, self._paused = True, False
        threading.Thread(target=self._write_loop, args=(self._jobs, folder), daemon=True).start()

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False

    def stop(self) -> None:
        """Stop listening. A ``Finished`` event follows once all frames are saved."""
        if not self._active:
            return
        self._active = False
        listener, jobs, self._listener = self._listener, self._jobs, None
        key_listener, self._key_listener = self._key_listener, None

        def finalize() -> None:
            hooks = [hook for hook in (listener, key_listener) if hook]
            for hook in hooks:
                hook.stop()
            deadline = time.monotonic() + 2  # one shared wait, so an in-flight capture can finish
            for hook in hooks:
                hook.join(max(0.0, deadline - time.monotonic()))
            jobs.put(None)

        threading.Thread(target=finalize, daemon=True).start()

    def cleanup(self) -> None:
        """Delete the temporary captures of every session."""
        for folder in self._folders:
            shutil.rmtree(folder, ignore_errors=True)
        self._folders.clear()

    # Hook thread ----------------------------------------------------------

    def _on_click(self, x, y, button, pressed) -> None:
        if not (pressed and self._active and not self._paused):
            return
        try:
            self._handle_press(int(x), int(y), button.name)
        except Exception as error:  # an exception here would kill the listener
            self.events.put(Failed(f"Capture failed: {error}"))

    def _handle_press(self, x: int, y: int, button: str) -> None:
        if button not in ("left", "right", "middle"):
            return
        bounds = self.exclude_rect
        if bounds and bounds[0] <= x < bounds[2] and bounds[1] <= y < bounds[3]:
            return
        window_rect, title, own_window = window_under(x, y)
        if own_window:
            return

        now = time.monotonic()
        last_time, last_x, last_y, last_button = self._last_click
        if (button == last_button == "left" and now - last_time <= _double_click_seconds()
                and abs(x - last_x) <= 4 and abs(y - last_y) <= 4):
            self._last_click = (0.0, 0, 0, "")
            self._jobs.put("double")  # relabel the previous step, no new frame
            return
        self._last_click = (now, x, y, button)

        # Starts the control lookup now so it runs while the screen is being captured.
        lookup = self._probe.submit(x, y)
        self._capture(x, y, button, title, window_rect, lookup, self.smart_crop)

    def _on_key_press(self, key) -> None:
        try:
            label = self._tracker.press(key)  # always, so held modifiers stay in sync
            if label and self._active and not self._paused and self.record_keys:
                self._handle_shortcut(label)
        except Exception as error:  # an exception here would kill the listener
            self.events.put(Failed(f"Shortcut capture failed: {error}"))

    def _on_key_release(self, key) -> None:
        try:
            self._tracker.release(key)
        except Exception:  # losing a release is repaired by the physical-state check
            pass

    def _handle_shortcut(self, label: str) -> None:
        window_rect, title, own_window = foreground_window()
        if own_window:
            return
        self._last_click = (0.0, 0, 0, "")  # a click, a key, a click is not a double-click
        x, y = self._cursor()
        self._capture(x, y, "key", title, window_rect, None, False, label, pointer_inside=False)

    def _cursor(self) -> tuple[int, int]:
        x, y = (self._pointer or mouse.Controller()).position
        return int(x), int(y)

    def _capture(self, x, y, button, title, window_rect, lookup, smart,
                 shortcut="", pointer_inside=True) -> None:
        """Grab the screen now and hand the pixels to the writer thread. Hook thread only."""
        jobs, mode, hide = self._jobs, self.mode, self.hide_overlay
        if hide:
            done = threading.Event()
            self.events.put(HideOverlay(done))
            done.wait(HIDE_TIMEOUT)
        try:
            with mss.MSS() as screen:
                region = _capture_region(screen.monitors, x, y, mode, window_rect, pointer_inside)
                shot = screen.grab(region)
                size, pixels = tuple(shot.size), bytes(shot.bgra)
        finally:
            if hide:
                self.events.put(ShowOverlay())
        jobs.put((size, pixels, x - region["left"], y - region["top"], x, y, button, title,
                  lookup, smart, shortcut))

    # Writer thread --------------------------------------------------------

    def _write_loop(self, jobs: queue.Queue, folder: Path) -> None:
        steps: list[Step] = []
        controls: list[tuple[int, str]] = []  # what UI Automation found, per step
        patience = uia.WAIT
        while (job := jobs.get()) is not None:
            if job == "double":
                if steps:
                    last = steps[-1]
                    last.button = "double"
                    last.caption = uia.caption("double", *controls[-1]) or default_caption(
                        "double", last.window_title, last.screen_x, last.screen_y)
                continue
            try:
                size, pixels, x, y, screen_x, screen_y, button, title, lookup, smart, shortcut = job
                number = len(steps) + 1
                image = Image.frombytes("RGB", size, pixels, "raw", "BGRX")
                original, original_x, original_y = None, 0, 0
                box = smart_crop_box(size[0], size[1], x, y) if smart else None
                if box:  # keep the full frame so "Restore original" can bring it back
                    original = folder / f"original-{number:04d}.png"
                    image.save(original, compress_level=3)
                    original_x, original_y = x, y
                    image, x, y = image.crop(box), x - box[0], y - box[1]
                path = folder / f"step-{number:04d}.png"
                image.save(path, compress_level=3)

                found = (lookup.result(patience) if lookup else None) or (0, "")
                # One missed deadline means UI Automation is stuck: stop waiting for it.
                if lookup:
                    patience = SLOW_LOOKUP if not lookup.done.is_set() else uia.WAIT
                caption = f"Press {shortcut}" if shortcut else (
                    uia.caption(button, *found)
                    or default_caption(button, title, screen_x, screen_y))
                steps.append(Step(
                    image_path=path, x=x, y=y, screen_x=screen_x, screen_y=screen_y,
                    width=image.width, height=image.height, button=button,
                    caption=caption, window_title=title,
                    taken_at=datetime.now().strftime("%H:%M:%S"),
                    original_path=original, original_x=original_x, original_y=original_y,
                    marker=not shortcut, keys=shortcut,
                ))
                controls.append(found)
                self.events.put(StepAdded(len(steps)))
            except Exception as error:
                self.events.put(Failed(f"Could not save a capture: {error}"))
        self.events.put(Finished(steps))
