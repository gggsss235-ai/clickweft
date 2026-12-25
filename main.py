"""ClickWeft: every click, woven into a flow.

Entry point and floating glass control bar. Run with ``python main.py``. Pass
``--always-hide`` to hide the bar during every capture, even on Windows builds
that can exclude it from screenshots without hiding it.
"""

from __future__ import annotations

import ctypes
import queue
import sys
import time
import tkinter as tk
from contextlib import contextmanager
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
from PIL import Image, ImageTk

import glass
import project
import recorder as rec
from controls import GlassButton, font
from editor import EditorWindow

APP_NAME = "ClickWeft"
VERSION = "1.7.0"
BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
ICON_ICO = BASE_DIR / "assets" / "app_icon.ico"
ICON_PNG = BASE_DIR / "assets" / "app_icon.png"
BAR_W, BAR_H = 980, 64
BACKDROP_MS = 200  # how often the live glass re-samples the screen behind it

SW_HIDE = 0
WDA_EXCLUDEFROMCAPTURE = 0x11  # Windows 10 version 2004 (build 19041) and later
DWMWA_TRANSITIONS_FORCEDISABLED = 3
HWND_TOPMOST = -1
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x2, 0x10, 0x40


class FloatingBar(ctk.CTk):
    """Always-on-top glass pill that controls the recorder."""

    def __init__(self, always_hide: bool = False):
        super().__init__(fg_color=glass.BASE)
        self.always_hide = always_hide
        self.recorder = rec.Recorder()
        self.state_name = "idle"  # idle | recording | paused | saving
        self.editor: EditorWindow | None = None
        self.live_glass = False  # True once the bar is invisible to screen capture
        self._count = 0
        self._busy_dialog = False
        self._reporting = False
        self._drag_offset = (0, 0)
        self._region_size = (0, 0)
        self._scale_used = 0.0
        self._backdrop_key: object = None
        self._backdrop_time = 0.0

        self.title(APP_NAME)
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        x = max(0, (self.winfo_screenwidth() - round(BAR_W * self.scaling)) // 2)
        self.geometry(f"{BAR_W}x{BAR_H}+{x}+24")
        if rec.IS_WINDOWS and ICON_ICO.exists():
            self.iconbitmap(str(ICON_ICO))
        self._build()
        self._layout()
        self._set_state("idle")
        try:
            self.recorder.start_hotkeys()
        except Exception as error:  # the buttons still work without shortcuts
            print(f"Global shortcuts unavailable: {error}", file=sys.stderr)
        self.after(250, self._apply_window_style)
        self.after(15, self._poll)
        self.after(BACKDROP_MS, self._tick_backdrop)

    @property
    def scaling(self) -> float:
        return ctk.ScalingTracker.get_window_scaling(self)

    # Construction ---------------------------------------------------------

    def _build(self) -> None:
        canvas = self.canvas = tk.Canvas(self, bg=glass.BASE, highlightthickness=0, bd=0)
        canvas.pack(fill="both", expand=True)
        self._backdrop = canvas.create_image(0, 0, anchor="nw", tags="drag")
        self._logo = canvas.create_image(0, 0, tags="drag")
        self._name = canvas.create_text(0, 0, text=APP_NAME, anchor="w", fill=glass.TEXT, tags="drag")
        self._status = canvas.create_text(0, 0, anchor="w", tags="drag")
        self._hint = canvas.create_text(0, 0, anchor="w", fill=glass.MUTED, tags="drag")
        self._track = canvas.create_image(0, 0, anchor="nw")
        canvas.tag_bind("drag", "<ButtonPress-1>", self._drag_start)
        canvas.tag_bind("drag", "<B1-Motion>", self._drag_move)

        self.mode_buttons = {
            mode: GlassButton(canvas, mode.value, lambda m=mode: self._set_mode(m), "ghost")
            for mode in rec.CaptureMode
        }
        self.crop_button = GlassButton(canvas, "Smart crop", self._toggle_crop, "ghost")
        self.keys_button = GlassButton(canvas, "Shortcuts", self._toggle_keys, "ghost")
        self.record_button = GlassButton(canvas, "", self.toggle_record, "record")
        self.stop_button = GlassButton(canvas, "■ Stop", self.stop)
        self.open_button = GlassButton(canvas, "Open", self.open_project)
        self.close_button = GlassButton(canvas, "✕", self.quit_app)
        self._set_mode(self.recorder.mode)
        self._sync_crop()
        self._sync_keys()

    def _layout(self) -> None:
        canvas, s = self.canvas, self.scaling
        self._scale_used = s

        def at(item, x, y, **options):
            canvas.coords(item, round(x * s), round(y * s))
            if options:
                canvas.itemconfigure(item, **options)

        if ICON_PNG.exists():
            with Image.open(ICON_PNG) as icon:
                logo = icon.convert("RGBA").resize((round(34 * s),) * 2, Image.LANCZOS)
            self._logo_photo = ImageTk.PhotoImage(logo, master=self)
            canvas.itemconfigure(self._logo, image=self._logo_photo)
        at(self._logo, 34, BAR_H / 2)
        at(self._name, 60, BAR_H / 2, font=font(15 * s, True))
        at(self._status, 150, 24, font=font(13 * s, True))
        at(self._hint, 150, 43, font=font(10.5 * s))
        track = glass.sheet(round(158 * s), round(38 * s), round(19 * s), (4, 6, 18, 90),
                            border=55, sheen=0)
        self._track_photo = ImageTk.PhotoImage(track, master=self)
        at(self._track, 272, 13, image=self._track_photo)
        for index, button in enumerate(self.mode_buttons.values()):
            button.place(275 + index * 76, 16, 76, 32, s)
        self.crop_button.place(438, 14, 100, 36, s)
        self.keys_button.place(546, 14, 100, 36, s)
        self.record_button.place(654, 14, 110, 36, s)
        self.stop_button.place(772, 14, 78, 36, s)
        self.open_button.place(858, 14, 64, 36, s)
        self.close_button.place(930, 14, 36, 36, s)
        self._backdrop_key = None
        self._render_backdrop()

    # Glass backdrop -------------------------------------------------------

    def _render_backdrop(self) -> None:
        width, height = round(BAR_W * self._scale_used), round(BAR_H * self._scale_used)
        behind = None
        if self.live_glass and self.winfo_viewable():
            try:
                behind = rec.grab_region(self.winfo_rootx(), self.winfo_rooty(), width, height)
            except Exception:  # e.g. locked desktop: keep the still version from now on
                self.live_glass = False
        key = behind.tobytes() if behind else (width, height)
        if key == self._backdrop_key:
            return
        self._backdrop_key = key
        image = (glass.frost(behind, height // 2) if behind
                 else glass.still_frost(width, height, height // 2))
        self._backdrop_photo = ImageTk.PhotoImage(image, master=self)
        self.canvas.itemconfigure(self._backdrop, image=self._backdrop_photo)

    def _tick_backdrop(self) -> None:
        started = time.perf_counter()
        try:
            if self.live_glass and self.editor is None:
                self._render_backdrop()
        finally:
            cost = (time.perf_counter() - started) * 1000
            # Back off on slow machines: sampling never takes more than ~8% of the UI thread.
            self.after(max(BACKDROP_MS, int(cost * 12)), self._tick_backdrop)

    # Native window styling ------------------------------------------------

    def _hwnd(self) -> int:
        return rec._user32.GetAncestor(self.winfo_id(), rec.GA_ROOT)

    def _apply_window_style(self) -> None:
        """Pill shape, no fade animation, and invisibility to screen capture."""
        if not rec.IS_WINDOWS:
            self.recorder.hide_overlay = True
            return
        # Private handles: argument types set here cannot affect other libraries.
        user32, gdi32, dwmapi = (ctypes.WinDLL(name) for name in ("user32", "gdi32", "dwmapi"))
        hwnd = ctypes.c_void_p(self._hwnd())
        self.update_idletasks()
        width, height = self.winfo_width(), self.winfo_height()
        gdi32.CreateRoundRectRgn.restype = ctypes.c_void_p
        user32.SetWindowRgn.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int]
        region = gdi32.CreateRoundRectRgn(0, 0, width + 1, height + 1, height, height)
        user32.SetWindowRgn(hwnd, region, True)  # Windows now owns the region
        self._region_size = (width, height)
        disabled = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(hwnd, DWMWA_TRANSITIONS_FORCEDISABLED,
                                     ctypes.byref(disabled), ctypes.sizeof(disabled))
        excluded = False
        if not self.always_hide and sys.getwindowsversion().build >= 19041:
            excluded = bool(user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
        self.recorder.hide_overlay = not excluded
        # Sampling behind the bar only works if the sample cannot contain the bar.
        self.live_glass = excluded
        self._backdrop_key = None
        self._render_backdrop()

    def _hide_for_capture(self) -> None:
        if rec.IS_WINDOWS:
            ctypes.windll.user32.ShowWindow(ctypes.c_void_p(self._hwnd()), SW_HIDE)
            ctypes.windll.dwmapi.DwmFlush()  # wait until the desktop is recomposed
        else:
            self.withdraw()
            self.update()

    def _show_after_capture(self) -> None:
        if rec.IS_WINDOWS:
            # Show again without stealing focus, and put it back above other windows.
            ctypes.windll.user32.SetWindowPos(
                ctypes.c_void_p(self._hwnd()), ctypes.c_void_p(HWND_TOPMOST), 0, 0, 0, 0,
                SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE | SWP_SHOWWINDOW)
        else:
            self.deiconify()
            self.attributes("-topmost", True)

    # Dragging -------------------------------------------------------------

    def _drag_start(self, event) -> None:
        self._drag_offset = (event.x_root - self.winfo_x(), event.y_root - self.winfo_y())

    def _drag_move(self, event) -> None:
        self.geometry(f"+{event.x_root - self._drag_offset[0]}+{event.y_root - self._drag_offset[1]}")
        if self.live_glass and time.monotonic() - self._backdrop_time > 0.04:
            self._backdrop_time = time.monotonic()
            self.update_idletasks()
            self._render_backdrop()

    # Recording controls ---------------------------------------------------

    def _set_mode(self, mode: rec.CaptureMode) -> None:
        self.recorder.mode = mode
        for value, button in self.mode_buttons.items():
            button.configure(style="accent" if value == mode else "ghost")

    def _toggle_crop(self) -> None:
        self.recorder.smart_crop = not self.recorder.smart_crop  # read by the hook per click
        self._sync_crop()

    def _sync_crop(self) -> None:
        on = self.recorder.smart_crop
        self.crop_button.configure(text="✓ Smart crop" if on else "Smart crop",
                                   style="accent" if on else "ghost")

    def _toggle_keys(self) -> None:
        self.recorder.record_keys = not self.recorder.record_keys  # read by the hook per key
        self._sync_keys()

    def _sync_keys(self) -> None:
        on = self.recorder.record_keys
        self.keys_button.configure(text="✓ Shortcuts" if on else "Shortcuts",
                                   style="accent" if on else "ghost")

    def _set_state(self, name: str, count: int | None = None) -> None:
        self.state_name = name
        if count is not None:
            self._count = count
        elif name == "idle":
            self._count = 0
        steps = f"{self._count} step{'s' if self._count != 1 else ''}"
        status, color, hint, label, style = {
            "idle": ("Ready", glass.TEXT, "Ctrl+Shift+F9", "● Record", "record"),
            "recording": (f"● {steps}", "#FF8DA2", "Ctrl+Shift+F10 stop", "❚❚ Pause", "accent"),
            "paused": (f"❚❚ {steps}", glass.WARN, "Ctrl+Shift+F9 resume", "▶ Resume", "accent"),
            "saving": ("Saving…", glass.THREAD, "", "…", "glass"),
        }[name]
        self.canvas.itemconfigure(self._status, text=status, fill=color)
        self.canvas.itemconfigure(self._hint, text=hint)
        self.record_button.configure(text=label, style=style, enabled=name != "saving")
        self.stop_button.configure(enabled=name in ("recording", "paused"))
        self.open_button.configure(enabled=name == "idle")

    def toggle_record(self) -> None:
        if self.state_name == "idle":
            self._publish_bounds()
            try:
                self.recorder.start()
            except Exception as error:
                self._error(f"Could not start recording:\n{error}")
                return
            self._set_state("recording", 0)
        elif self.state_name == "recording":
            self.recorder.pause()
            self._set_state("paused")
        elif self.state_name == "paused":
            self.recorder.resume()
            self._set_state("recording")

    def stop(self) -> None:
        if self.state_name in ("recording", "paused"):
            self._set_state("saving")
            self.recorder.stop()

    @contextmanager
    def _dialog(self):
        """Ignore global shortcuts while one of our dialogs is open."""
        previous, self._busy_dialog = self._busy_dialog, True
        try:
            yield
        finally:
            self._busy_dialog = previous

    def _error(self, message: str) -> None:
        with self._dialog():
            messagebox.showerror(APP_NAME, message, parent=self)

    def open_project(self) -> None:
        if self.state_name != "idle":
            return
        with self._dialog():
            path = filedialog.askopenfilename(
                parent=self, filetypes=[("ClickWeft journey", f"*{project.EXTENSION}")])
        if not path:
            return
        try:
            steps, title, columns = project.load(path, self.recorder.new_folder())
        except ValueError as error:
            self.recorder.cleanup()
            self._error(str(error))
            return
        self._open_editor(steps, title=title, columns=columns, saved=True)

    # Event pump: the only bridge between worker threads and Tk ------------

    def _publish_bounds(self) -> None:
        """Tell the recorder where the bar is, so clicks on it are ignored."""
        if self.state() == "withdrawn":
            return
        left, top = self.winfo_rootx(), self.winfo_rooty()
        self.recorder.exclude_rect = (left, top, left + self.winfo_width(), top + self.winfo_height())

    def _poll(self) -> None:
        try:
            while True:
                self._handle(self.recorder.events.get_nowait())
        except queue.Empty:
            if self.editor is None:
                self._publish_bounds()
                if self.scaling != self._scale_used:
                    self._layout()  # moved to a display with another scale
                if rec.IS_WINDOWS and self._region_size not in ((0, 0), (self.winfo_width(), self.winfo_height())):
                    self._apply_window_style()
        finally:
            self.after(10, self._poll)

    def _handle(self, event) -> None:
        if isinstance(event, rec.HideOverlay):
            if not event.done.is_set():
                try:
                    self._hide_for_capture()
                finally:
                    event.done.set()
        elif isinstance(event, rec.ShowOverlay):
            self._show_after_capture()
        elif isinstance(event, rec.StepAdded):
            if self.state_name in ("recording", "paused"):
                self._set_state(self.state_name, event.count)
        elif isinstance(event, rec.Hotkey):
            if self.editor is None and not self._busy_dialog:
                if event.action == "toggle":
                    self.toggle_record()
                else:
                    self.stop()
        elif isinstance(event, rec.Failed):
            if self.state_name == "recording":
                self.toggle_record()  # pause, so clicks on the dialog are not recorded
            self._error(event.message)
        elif isinstance(event, rec.Finished):
            self._open_editor(event.steps)

    def _open_editor(self, steps: list[rec.Step], **options) -> None:
        self._set_state("idle")
        if not steps:
            self.recorder.cleanup()
            with self._dialog():
                messagebox.showinfo(APP_NAME, "There are no steps to show.", parent=self)
            return
        self.withdraw()
        self.editor = EditorWindow(self, steps, ICON_ICO, self._editor_closed, **options)

    def _editor_closed(self) -> None:
        self.editor = None
        self.recorder.cleanup()
        self.deiconify()
        self.attributes("-topmost", True)
        self.after(100, self._apply_window_style)

    def quit_app(self) -> None:
        if self.state_name != "idle":
            if self.state_name == "recording":
                self.toggle_record()
            with self._dialog():
                if not messagebox.askyesno(APP_NAME, "Quit and discard the current recording?",
                                           parent=self):
                    return
            self.recorder.stop()
        self.recorder.stop_hotkeys()
        self.recorder.cleanup()
        self.destroy()

    def report_callback_exception(self, exc_type, value, trace) -> None:
        # A windowed .exe has no console, so surface unexpected errors (one dialog at a time).
        if self._reporting:
            return
        self._reporting = True
        try:
            self._error(f"Unexpected error: {exc_type.__name__}: {value}")
        finally:
            self._reporting = False


def main() -> None:
    rec.set_dpi_awareness()  # must run before the first window is created
    if rec.IS_WINDOWS:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"{APP_NAME}.App.{VERSION}")
    ctk.set_appearance_mode("dark")
    FloatingBar(always_hide="--always-hide" in sys.argv).mainloop()


if __name__ == "__main__":
    main()
