"""Visual flow preview and step editor, shown when a recording stops."""

from __future__ import annotations

import math
import queue
import threading
import tkinter as tk
import uuid
from dataclasses import replace
from tkinter import filedialog, messagebox
from typing import Callable

import customtkinter as ctk
from PIL import Image, ImageTk

import annotate
import clipboard
import exporter as ex
import glass
import prefs
import project
from controls import GlassButton, GlassMenu, font, sample_color
from recorder import IS_WINDOWS, Step, smart_crop_box

ZOOM_MIN, ZOOM_MAX = 0.12, 1.0  # zoom of the flowchart cards
# Window geometry in logical units.
EDGE, TOOLBAR_H, PANE_TOP = 14, 60, 88
SIDE_MIN, FLOW_MIN = 340, 260  # narrowest the inspector and the flowchart pane may become
PREVIEW_MIN_H = 160
PRESETS = {"Small": 0.31, "Medium": 0.5, "Large": 0.74}  # inspector width as a share of the window
FOCUS = "Focus"  # a fourth choice: the preview takes the whole window
DEFAULT_PRESET = "Medium"
PREVIEW_FIT_MAX = 2.0  # a small picture is enlarged to fit, but not beyond this
PREVIEW_ZOOM_MAX = 8.0
HINT = "Drag cards to reorder · Enter: next caption\nWheel: zoom preview · F: focus on the preview"
CLIPBOARD_SCALE, CLIPBOARD_MAX_PIXELS = 1.5, 40_000_000  # keeps the copied flowchart a sane size


def side_units(width: float, fraction: float) -> float:
    """Width of the inspector (the preview side) for a window of ``width`` units."""
    return max(SIDE_MIN, min(fraction * width, width - 3 * EDGE - FLOW_MIN))


def fit_scale(image: tuple[int, int], box: tuple[float, float]) -> float:
    """Scale that makes the whole picture fit the preview box (small pictures grow, up to a limit)."""
    return min(box[0] / image[0], box[1] / image[1], PREVIEW_FIT_MAX)


def clamp_origin(origin: tuple[float, float], image: tuple[int, int], view: tuple[float, float]):
    """Keep the visible rectangle (top-left ``origin``, size ``view``) inside the picture."""
    return (max(0.0, min(origin[0], image[0] - view[0])), max(0.0, min(origin[1], image[1] - view[1])))


def zoom_about(point: tuple[float, float], old: float, new: float,
               origin: tuple[float, float], image: tuple[int, int], box: tuple[float, float]):
    """New top-left origin after zooming from ``old`` to ``new`` so that the picture point under the
    cursor stays where it is. ``point`` is the cursor relative to the preview box centre."""
    old_w, old_h = min(image[0] * old, box[0]), min(image[1] * old, box[1])
    new_w, new_h = min(image[0] * new, box[0]), min(image[1] * new, box[1])
    px = origin[0] + (point[0] + old_w / 2) / old  # picture coordinates under the cursor
    py = origin[1] + (point[1] + old_h / 2) / old
    view = (new_w / new, new_h / new)
    return clamp_origin((px - (point[0] + new_w / 2) / new, py - (point[1] + new_h / 2) / new), image, view)


class EditorWindow(ctk.CTkToplevel):
    def __init__(self, master, steps: list[Step], icon_path, on_close: Callable[[], None],
                 title: str = "User Journey", columns: int = 3, saved: bool = False):
        super().__init__(master, fg_color=glass.BASE)
        self.steps = list(steps)
        self.on_close = on_close
        self._icon_path = icon_path
        self._annotating = False
        self.selected = 0
        self.columns = columns
        self.zoom = 0.55
        self.dirty = not saved  # True while there is work that is not on disk
        self._deleted: list[tuple[int, Step]] = []
        self._photos: dict[tuple[str, bool, int], ImageTk.PhotoImage] = {}
        self._cards: dict[tuple[int, int, bool], ImageTk.PhotoImage] = {}
        self._caption_items: dict[str, int] = {}
        self._drag: tuple[int, int, int] | None = None  # (card index, x, y)
        self._thumb: tuple[str, int, float] | None = None  # scrollbar drag
        self._panning = False
        self._loading = False
        self._exporting = False
        self._copying = False
        self._results: queue.Queue = queue.Queue()
        self._copy_results: queue.Queue = queue.Queue()
        self._laid_out: tuple | None = None  # (width, height, scale)
        self._wall_image: Image.Image | None = None  # the painted glass wall, to tint menu corners
        self._pending_layout: str | None = None
        self._flow_size = (1, 1)
        self._backdrop = 0  # canvas item behind the cards, 0 until first drawn
        self.side_fraction = prefs.number("side_fraction", PRESETS[DEFAULT_PRESET], 0.2, 0.8)
        self._pv_box: tuple[int, int, int, int] | None = None  # preview picture area, canvas pixels
        self._pv_zoom: float | None = None  # None: the whole picture fits; else screen pixels per picture pixel
        self._pv_origin: tuple[float, float] | None = None  # top-left of the visible part, picture pixels
        self._pv_token: tuple | None = None  # which step and image the preview shows
        self._pv_drag: tuple[float, float, tuple[float, float]] | None = None
        self._pv_state = (1.0, 1.0)  # (current scale, fit scale)
        self._pv_cache: dict[tuple, Image.Image] = {}
        self._pv_cursor = ""
        self._divider: int | None = None  # x of the drag handle while it is being moved
        self._grip_zone: tuple[int, int, int, int] | None = None
        self._side = 0.0
        self._ghost = 0
        self.focus_mode = False  # the preview takes the whole window
        self._fit_pending = False  # refit the flowchart after the panes were resized

        self.title("ClickWeft – Flow Editor")
        self.geometry("1240x720")
        self.minsize(1100, 680)
        if IS_WINDOWS and icon_path.exists():
            self.iconbitmap(str(icon_path))
        self.protocol("WM_DELETE_WINDOW", self.close)
        self._build(title)
        self.bind("<Control-s>", lambda e: self.save_project())
        self.after(250, self._bring_to_front)

    # Construction ---------------------------------------------------------

    def _build(self, title: str) -> None:
        self.stage = tk.Canvas(self, bg=glass.BASE, highlightthickness=0, bd=0)
        self.stage.pack(fill="both", expand=True)
        self._wall_item = self.stage.create_image(0, 0, anchor="nw")
        self.flow = tk.Canvas(self.stage, bg=glass.BASE, highlightthickness=0, bd=0)
        self._flow_window = self.stage.create_window(0, 0, anchor="nw", window=self.flow)

        def text(**options) -> int:
            return self.stage.create_text(0, 0, **{"anchor": "w", "fill": glass.TEXT, **options})

        self._heading = text()
        self._columns_text = text(anchor="center")
        self._step_text = text()
        self._details_text = text(anchor="nw", fill=glass.MUTED)
        self._caption_label = text(text="Caption", fill=glass.MUTED)
        self._zoom_text = text(anchor="e", fill=glass.MUTED)
        self._status_text = text(anchor="nw", fill=glass.MUTED, text=HINT)
        self._preview_item = self.stage.create_image(0, 0)
        self._grip = self.stage.create_line(0, 0, 0, 0, fill="#6F7AB8", capstyle="round")

        self.title_var = tk.StringVar(self, value=title)
        self.caption = tk.StringVar(self)
        self.title_entry, self._title_window = self._entry(self.title_var)
        self.caption_entry, self._caption_window = self._entry(self.caption)
        self.title_var.trace_add("write", lambda *_: setattr(self, "dirty", True))
        self.caption.trace_add("write", self._caption_changed)

        def button(label, command, style="glass") -> GlassButton:
            return GlassButton(self.stage, label, command, style)

        self.fewer = button("−", lambda: self._set_columns(self.columns - 1))
        self.more = button("+", lambda: self._set_columns(self.columns + 1))
        self.new_button = button("New recording", self.close)
        self.save_button = button("Save project", self.save_project)
        self.export_button = button("Export  ▾", lambda: self._toggle_menu(self.export_menu), "accent")
        self.copy_button = button("Copy  ▾", lambda: self._toggle_menu(self.copy_menu))
        self.edit_button = button("Edit image", self.edit_image, "accent")
        self.crop_button = button("Smart crop", self.smart_crop)
        self.earlier = button("◀  Move earlier", lambda: self.move_step(-1))
        self.later = button("Move later  ▶", lambda: self.move_step(1))
        self.delete = button("Delete step", self.delete_step, "danger")
        self.undo = button("Undo delete", self.undo_delete)
        self.sizes = {name: button(label, lambda n=name: self.set_preview_size(n), "ghost")
                      for name, label in {"Small": "S", "Medium": "M", "Large": "L", "Focus": "Focus"}.items()}
        self.zoom_out = button("−", lambda: self._preview_zoom(1 / 1.5))
        self.zoom_in = button("+", lambda: self._preview_zoom(1.5))
        self.fit_button = button("Fit", self.preview_fit)
        self.actual_button = button("100%", self.preview_actual)

        # Created last, so the menus float above every other control.
        self.export_menu = GlassMenu(self.stage, self.export_button, [
            ("PNG flowchart", self.export_png), ("draw.io diagram", self.export_drawio),
            ("Markdown guide (.md)", self.export_markdown), ("PDF guide (.pdf)", self.export_pdf),
            ("Word document (.docx)", self.export_docx), ("Interactive HTML (.html)", self.export_html)])
        self.copy_menu = GlassMenu(self.stage, self.copy_button, [
            ("Selected step image", self.copy_step_image), ("Full flowchart image", self.copy_flowchart)])
        self._bind_flow()
        self._bind_stage()
        self.caption_entry.bind("<Return>", lambda e: self._caption_step(1))
        self.caption_entry.bind("<Shift-Return>", lambda e: self._caption_step(-1))
        self.caption_entry.bind("<Down>", lambda e: self._caption_step(1))
        self.caption_entry.bind("<Up>", lambda e: self._caption_step(-1))
        self.stage.bind("<Configure>", self._schedule_layout)

    def _entry(self, variable: tk.StringVar) -> tuple[tk.Entry, int]:
        entry = tk.Entry(self.stage, textvariable=variable, relief="flat", bd=0,
                         highlightthickness=0, fg=glass.TEXT, insertbackground=glass.TEXT,
                         selectbackground=glass.ACCENT, disabledforeground=glass.MUTED)
        return entry, self.stage.create_window(0, 0, anchor="w", window=entry)

    def _bind_flow(self) -> None:
        def wheel(event, axis: str) -> None:
            view = self.flow.yview_scroll if axis == "y" else self.flow.xview_scroll
            view(-1 if event.delta > 0 else 1, "units")
            self._sync_view()

        bindings = {
            "<ButtonPress-1>": self._press,
            "<B1-Motion>": self._motion,
            "<ButtonRelease-1>": self._release,
            "<Double-Button-1>": self._double_click,
            "<MouseWheel>": lambda e: wheel(e, "y"),
            "<Shift-MouseWheel>": lambda e: wheel(e, "x"),
            "<Control-MouseWheel>": lambda e: self._set_zoom(self.zoom + (0.05 if e.delta > 0 else -0.05)),
        }
        for sequence, handler in bindings.items():
            self.flow.bind(sequence, handler)
        keys = {  # keyboard shortcuts: on the flowchart, and on the stage while the flowchart is hidden
            "<Delete>": lambda e: self.delete_step(),
            "<Control-c>": lambda e: self.copy_step_image(),
            "<Control-z>": lambda e: self.undo_delete(),
            "<Left>": lambda e: self.select(self.selected - 1),
            "<Right>": lambda e: self.select(self.selected + 1),
            "<Control-Left>": lambda e: self.move_step(-1),
            "<Control-Right>": lambda e: self.move_step(1),
            "<plus>": lambda e: self._preview_zoom(1.5), "<equal>": lambda e: self._preview_zoom(1.5),
            "<minus>": lambda e: self._preview_zoom(1 / 1.5), "<Key-0>": lambda e: self.preview_fit(),
            "<Key-1>": lambda e: self.preview_actual(),
            "<Key-f>": lambda e: self.set_preview_size(FOCUS),
            "<Key-F>": lambda e: self.set_preview_size(FOCUS),
        }
        for widget in (self.flow, self.stage):
            for sequence, handler in keys.items():
                widget.bind(sequence, handler)
        for number, name in enumerate(self.sizes, start=1):  # Ctrl+1 to Ctrl+4 anywhere in the window
            self.bind(f"<Control-Key-{number}>", lambda e, n=name: self.set_preview_size(n))
        self.bind("<Escape>", lambda e: self.set_preview_size(FOCUS) if self.focus_mode else None)
        # The canvas gets its real size only once Tk is idle: redraw the scrollbars then.
        self.flow.bind("<Configure>", lambda e: self._sync_view() if self._backdrop else None)

    def _bring_to_front(self) -> None:
        self.lift()
        self.focus_force()
        self._keys_focus()

    # Window layout --------------------------------------------------------

    @property
    def scaling(self) -> float:
        return ctk.ScalingTracker.get_window_scaling(self)

    @property
    def unit(self) -> float:
        """Canvas pixels per layout unit (includes Windows display scaling)."""
        return self.zoom * self.scaling

    def _schedule_layout(self, _event=None) -> None:
        if self._pending_layout:
            self.after_cancel(self._pending_layout)
        self._pending_layout = self.after(60, self._layout)

    def _layout(self) -> None:
        """Repaint the glass panes and move everything after a size change."""
        self._pending_layout = None
        stage, s = self.stage, self.scaling
        width, height = stage.winfo_width(), stage.winfo_height()
        if width < 100 or height < 100:
            return
        w, h = width / s, height / s
        focus = self.focus_mode
        # Focus mode: the inspector takes the whole window and the flowchart is hidden.
        side_w = w - 2 * EDGE if focus else side_units(w, self.side_fraction)
        if self._laid_out == (width, height, s, side_w, focus):
            return
        first, self._laid_out = self._laid_out is None, (width, height, s, side_w, focus)
        side = self._side = w - EDGE - side_w  # left edge of the inspector pane
        x, y = side + 18, PANE_TOP
        field_w = side_w - 36
        pane_h = h - EDGE - PANE_TOP
        preview_top = y + 44
        chips_w = 34 * 3 + 58 + 4 * 3  # the S, M, L and Focus chips

        if focus:
            # One row of zoom tools and details, then the caption and every button in one row.
            bar = 30 + 8 + 34
            preview_h = max(PREVIEW_MIN_H, pane_h - 44 - bar - 22)
            tools_y = preview_top + preview_h + 8
            entry_top = tools_y + 38
            buttons_w = (field_w - 12) * 0.55 / 6 - 8 * 5 / 6
            buttons_w = max(84, min(112, buttons_w))
        else:
            # The preview takes whatever height the controls below it leave free.
            columns = 3 if field_w >= 560 else 2
            rows = math.ceil(6 / columns)
            buttons_h = rows * 34 + (rows - 1) * 8
            below = 30 + 10 + 54 + 8 + 18 + 4 + 34 + 12 + buttons_h + 8 + 34 + 14
            preview_h = max(PREVIEW_MIN_H, pane_h - 44 - below)
            tools_y = preview_top + preview_h + 8
            details_y = tools_y + 40
            label_y = details_y + 62
            entry_top = label_y + 22
            buttons_y = entry_top + 34 + 12
            status_y = buttons_y + buttons_h + 8

        def box(left, top, right, bottom):
            return round(left * s), round(top * s), round(right * s), round(bottom * s)

        wall = glass.aurora(width, height)
        panes = [((EDGE, EDGE, w - EDGE, EDGE + TOOLBAR_H), 20), ((side, PANE_TOP, w - EDGE, h - EDGE), 22)]
        if not focus:
            panes.insert(1, ((EDGE, PANE_TOP, side - EDGE, h - EDGE), 22))
        for area, radius in panes:
            glass.pane(wall, box(*area), round(radius * s))

        def well(area, radius):
            left, top, right, bottom = box(*area)
            slab = glass.sheet(right - left, bottom - top, round(radius * s), (6, 8, 22, 120),
                               border=70, sheen=0)
            wall.paste(slab, (left, top), slab)

        caption_right = x + field_w - (6 * buttons_w + 5 * 8 + 12 if focus else 0)
        title_area = (150, 27, 380, 61)
        caption_area = (x, entry_top, caption_right, entry_top + 34)
        preview_area = (x, preview_top, x + field_w, preview_top + preview_h)
        well(title_area, 11)
        well(caption_area, 11)
        well(preview_area, 14)
        self._wall = ImageTk.PhotoImage(wall, master=self)
        stage.itemconfigure(self._wall_item, image=self._wall)

        for entry, window, area in ((self.title_entry, self._title_window, title_area),
                                    (self.caption_entry, self._caption_window, caption_area)):
            left, top, right, bottom = box(*area)
            inset = round(11 * s)
            color = sample_color(wall, (left + inset, top + inset // 2, right - inset, bottom - inset // 2))
            entry.configure(bg=color, disabledbackground=color, font=font(13 * s))
            stage.coords(window, left + inset, (top + bottom) / 2)
            stage.itemconfigure(window, width=right - left - 2 * inset, height=bottom - top - round(8 * s))

        if not focus:
            flow_box = box(EDGE + 8, PANE_TOP + 8, side - EDGE - 8, h - EDGE - 8)
            self._flow_size = (flow_box[2] - flow_box[0], flow_box[3] - flow_box[1])
            self._flow_wall = ImageTk.PhotoImage(wall.crop(flow_box), master=self)
            stage.coords(self._flow_window, flow_box[0], flow_box[1])
            stage.itemconfigure(self._flow_window, width=self._flow_size[0], height=self._flow_size[1])
        stage.itemconfigure(self._flow_window, state="hidden" if focus else "normal")

        def text(item, left, top, size, bold=False, **options):
            stage.coords(item, round(left * s), round(top * s))
            stage.itemconfigure(item, font=font(size * s, bold), **options)

        text(self._heading, 34, 44, 17, True)
        text(self._columns_text, 468, 44, 13)
        text(self._step_text, x, y + 22, 15, True)
        if focus:
            text(self._status_text, x + 150, y + 8, 12, anchor="nw",
                 width=round(max(120, field_w - 150 - chips_w - 16) * s))
            text(self._details_text, x + field_w, tools_y + 15, 12, anchor="e", width=0)
            stage.itemconfigure(self._caption_label, state="hidden")
            text(self._zoom_text, x + 30 + 44 + 54 + 30 + 3 * 6 + 12, tools_y + 15, 12, anchor="w")
        else:
            text(self._details_text, x, details_y, 13, anchor="nw")
            text(self._caption_label, x, label_y + 9, 12, state="normal")
            text(self._status_text, x, status_y, 12, anchor="nw", width=round(field_w * s))
            text(self._zoom_text, x + field_w, tools_y + 15, 12, anchor="e")

        # The picture area of the preview, and the invisible zone of the drag handle.
        inset = round(8 * s)
        left, top, right, bottom = box(*preview_area)
        self._pv_box = (left + inset, top + inset, right - inset, bottom - inset)
        stage.coords(self._preview_item, (left + right) // 2, (top + bottom) // 2)
        self._grip_zone = None if focus else box(side - EDGE - 6, PANE_TOP, side + 6, h - EDGE)
        stage.itemconfigure(self._grip, state="hidden" if focus else "normal")
        self._draw_grip(False)

        self.fewer.place(396, 29, 30, 30, s)
        self.more.place(510, 29, 30, 30, s)
        right_edge = w - 28
        for button, size in ((self.export_button, 104), (self.copy_button, 92),
                             (self.save_button, 108), (self.new_button, 118)):
            right_edge -= size
            button.place(right_edge, 27, size, 34, s, radius=12)
            right_edge -= 8
        chips = x + field_w
        for name in reversed(list(self.sizes)):  # S, M, L, Focus from left to right
            size = 58 if name == "Focus" else 34
            chips -= size
            self.sizes[name].place(chips, y + 8, size, 28, s, radius=10)
            chips -= 4
        tools = x
        for button, size in ((self.zoom_out, 30), (self.fit_button, 44), (self.actual_button, 54),
                             (self.zoom_in, 30)):
            button.place(tools, tools_y, size, 30, s, radius=10)
            tools += size + 6
        order = (self.earlier, self.later, self.edit_button, self.crop_button, self.delete, self.undo)
        if focus:
            left_edge = caption_right + 12
            for button in order:
                button.place(left_edge, entry_top, buttons_w, 34, s, radius=12)
                left_edge += buttons_w + 8
        else:
            gap = 8
            each = (field_w - gap * (columns - 1)) / columns
            for index, button in enumerate(order):
                row, column = divmod(index, columns)
                button.place(x + column * (each + gap), buttons_y + row * 42, each, 34, s, radius=12)

        for menu in (self.export_menu, self.copy_menu):
            menu.hide()  # it was placed for the old size
        self._wall_image = wall
        self._photos.clear()
        self._cards.clear()
        self._pv_token = None  # the preview box changed: show the picture afresh
        self.refresh()
        if not focus and (first or self._fit_pending):
            self._fit_pending = False
            self.fit_width()

    # Rendering ------------------------------------------------------------

    def refresh(self) -> None:
        count = len(self.steps)
        self.selected = max(0, min(self.selected, count - 1))
        if self._laid_out is None:
            return
        self.stage.itemconfigure(self._heading, text=f"{count} step{'s' if count != 1 else ''}")
        self.stage.itemconfigure(self._columns_text,
                                 text=f"{self.columns} column{'s' if self.columns != 1 else ''}")
        self._draw_flow()
        self._reveal(self.selected)
        self._load_inspector()

    def _draw_flow(self) -> None:
        canvas, k = self.flow, self.unit
        if self._laid_out is None:
            return
        canvas.delete("all")
        self._caption_items.clear()
        self._backdrop = canvas.create_image(0, 0, anchor="nw", image=self._flow_wall)
        width, height = ex.canvas_size(len(self.steps), self.columns)
        height -= ex.TITLE_H
        view_w, view_h = self._flow_size
        canvas.configure(scrollregion=(0, 0, max(view_w, width * k), max(view_h, height * k)),
                         xscrollincrement=30, yscrollincrement=30)
        if not self.steps:
            canvas.create_text(30, 30, anchor="nw", fill=glass.MUTED, font=font(14 * self.scaling),
                               text="No steps left. Undo a delete or start a new recording.")
        positions = [(x, y - ex.TITLE_H) for x, y in ex.layout(len(self.steps), self.columns)]
        for start, end in zip(positions, positions[1:]):
            (x1, y1), (x2, y2), _ = ex.connector(start, end)
            canvas.create_line(x1 * k, y1 * k, x2 * k, y2 * k, fill=glass.THREAD,
                               width=max(2, 5 * k), arrow=tk.LAST,
                               arrowshape=(22 * k, 24 * k, 10 * k))
        caption_font, detail_font = font(21 * k, True), font(15 * k)
        for index, (step, (x, y)) in enumerate(zip(self.steps, positions)):
            canvas.create_image(x * k, y * k, anchor="nw",
                                image=self._card(k, index == self.selected))
            canvas.create_oval((x + 20) * k, (y + 18) * k, (x + 64) * k, (y + 62) * k,
                               fill=glass.ACCENT, outline="")
            canvas.create_text((x + 42) * k, (y + 40) * k, text=str(index + 1), fill="white",
                               font=caption_font)
            self._caption_items[step.uid] = canvas.create_text(
                (x + 80) * k, (y + 14) * k, anchor="nw", fill=glass.TEXT, font=caption_font,
                text=self._short_caption(step))
            canvas.create_text((x + 80) * k, (y + 70) * k, anchor="nw", fill=glass.MUTED,
                               font=detail_font, text=ex.step_details(step))
            canvas.create_image((x + ex.CARD_W / 2) * k, (y + ex.HEADER_H + ex.IMAGE_H / 2) * k,
                                image=self._photo(step, k))
        self._sync_view()

    def _card(self, k: float, selected: bool) -> ImageTk.PhotoImage:
        key = (round(ex.CARD_W * k), round(ex.CARD_H * k), selected)
        if key not in self._cards:
            tint = glass.rgba(glass.ACCENT, 80) if selected else (255, 255, 255, 24)
            slab = glass.sheet(key[0], key[1], round(24 * k), tint, border=230 if selected else 110,
                               sheen=22, edge=2 if selected else 1)
            self._cards[key] = ImageTk.PhotoImage(slab, master=self)
        return self._cards[key]

    @staticmethod
    def _rounded(image: Image.Image, radius: float) -> Image.Image:
        image = image.convert("RGBA")
        image.putalpha(glass.rounded_mask(image.width, image.height, round(radius)))
        return image

    def _photo(self, step: Step, k: float) -> ImageTk.PhotoImage:
        key = (str(step.image_path), step.marker, step.keys, round(k * 1000))
        if key not in self._photos:
            image = ex.thumbnail(step, ex.IMAGE_W * k, ex.IMAGE_H * k)
            self._photos[key] = ImageTk.PhotoImage(self._rounded(image, 10 * k), master=self)
        return self._photos[key]

    def _sync_view(self) -> None:
        """Keep the glass backdrop still while cards scroll, and draw the scrollbars."""
        canvas, s = self.flow, self.scaling
        view_w, view_h = self._flow_size
        left, top = canvas.canvasx(0), canvas.canvasy(0)
        canvas.coords(self._backdrop, left, top)
        canvas.delete("scroll")
        style = {"fill": "#8E99D6", "width": max(4, round(6 * s)), "capstyle": tk.ROUND}
        first, last = canvas.yview()
        if last - first < 0.999:
            x = left + view_w - 6 * s
            canvas.create_line(x, top + first * view_h + 5 * s, x, top + last * view_h - 5 * s,
                               tags=("scroll", "vbar"), **style)
        first, last = canvas.xview()
        if last - first < 0.999:
            y = top + view_h - 6 * s
            canvas.create_line(left + first * view_w + 5 * s, y, left + last * view_w - 5 * s, y,
                               tags=("scroll", "hbar"), **style)

    @staticmethod
    def _short_caption(step: Step) -> str:
        # Measured with the PNG exporter's font so the preview wraps the same way.
        return "\n".join(ex.wrap_text(step.caption, ex.load_font(21, True), ex.CARD_W - 120, 2))

    def _load_inspector(self) -> None:
        has_step = bool(self.steps)
        self._loading = True
        stage = self.stage
        self.caption_entry.configure(state="normal")
        if has_step:
            step = self.steps[self.selected]
            self._render_preview()
            stage.itemconfigure(self._step_text, text=f"Step {self.selected + 1} of {len(self.steps)}")
            stage.itemconfigure(
                self._details_text,
                text=("   ·   " if self.focus_mode else "\n").join(
                    (f"Shortcut: {step.keys}",
                     f"Mouse pointer on desktop: X {step.screen_x}, Y {step.screen_y}",
                     f"Keyboard   ·   {step.taken_at}") if step.keys else
                    (f"Click in image: X {step.x}, Y {step.y}",
                     f"Click on desktop: X {step.screen_x}, Y {step.screen_y}",
                     f"Button: {step.button}   ·   {step.taken_at}")))
            self.caption.set(step.caption)
        else:
            self._render_preview()
            stage.itemconfigure(self._step_text, text="No step selected")
            stage.itemconfigure(self._details_text, text="")
            self.caption.set("")
        self._loading = False
        self.caption_entry.configure(state="normal" if has_step else "disabled")
        self.edit_button.configure(enabled=has_step and not self._exporting)
        self.crop_button.configure(enabled=has_step and not self._exporting and not self._annotating
                                   and not (has_step and self.steps[self.selected].keys))
        self.delete.configure(enabled=has_step)
        self.earlier.configure(enabled=self.selected > 0)
        self.later.configure(enabled=self.selected < len(self.steps) - 1)
        self.undo.configure(enabled=bool(self._deleted))
        for control in (self.zoom_out, self.zoom_in, self.fit_button, self.actual_button):
            control.configure(enabled=has_step)
        self._sync_sizes()
        self.fewer.configure(enabled=self.columns > 1)
        self.more.configure(enabled=self.columns < 5)
        for button in (self.save_button, self.export_button):
            button.configure(enabled=has_step and not self._exporting)
        self.copy_button.configure(enabled=has_step and not self._copying)

    def _status(self, message: str = "", color: str = glass.THREAD) -> None:
        """Show a message; with none, show the reminder of what the mouse and keys can do."""
        self.stage.itemconfigure(self._status_text, text=message or HINT,
                                 fill=color if message else glass.MUTED)

    # Preview ---------------------------------------------------------------

    def _preview_source(self, step: Step) -> Image.Image | None:
        """The step as it will be exported (click circle or keycaps drawn), at full resolution."""
        key = (str(step.image_path), step.marker, step.keys, step.x, step.y)
        if key not in self._pv_cache:
            try:
                image = ex.render_step(step).convert("RGB")
            except (OSError, ValueError):
                return None
            if len(self._pv_cache) >= 3:  # a few pictures only: they can be 4K
                self._pv_cache.pop(next(iter(self._pv_cache)))
            self._pv_cache[key] = image
        return self._pv_cache[key]

    def _render_preview(self, fast: bool = False) -> None:
        """Draw the visible part of the selected picture into the preview well."""
        stage = self.stage
        source = self._preview_source(self.steps[self.selected]) if self.steps and self._pv_box else None
        if source is None:
            stage.itemconfigure(self._preview_item, image="")
            stage.itemconfigure(self._zoom_text, text="")
            return
        step = self.steps[self.selected]
        left, top, right, bottom = self._pv_box
        box = (right - left, bottom - top)
        size = source.size
        fit = fit_scale(size, box)
        zoom = fit if self._pv_zoom is None else max(fit, min(self._pv_zoom, PREVIEW_ZOOM_MAX))
        view = (min(size[0], box[0] / zoom), min(size[1], box[1] / zoom))
        token = (step.uid, str(step.image_path))
        if token != self._pv_token or self._pv_origin is None:
            # A new picture: when zoomed in, start on the click, which is what the reviewer checks.
            self._pv_token = token
            centre = (step.x, step.y) if ex.shows_click(step) else (size[0] / 2, size[1] / 2)
            self._pv_origin = (centre[0] - view[0] / 2, centre[1] - view[1] / 2)
        origin = self._pv_origin = clamp_origin(self._pv_origin, size, view)
        out = (max(1, round(view[0] * zoom)), max(1, round(view[1] * zoom)))
        method = Image.BILINEAR if fast else Image.NEAREST if zoom >= 4 else \
            Image.LANCZOS if zoom < 1 else Image.BICUBIC
        image = source.resize(out, method, box=(origin[0], origin[1], origin[0] + view[0],
                                                origin[1] + view[1]))
        self._preview = ImageTk.PhotoImage(self._rounded(image, 8 * self.scaling), master=self)
        stage.itemconfigure(self._preview_item, image=self._preview)
        stage.coords(self._preview_item, (left + right) // 2, (top + bottom) // 2)
        self._pv_state = (zoom, fit)
        stage.itemconfigure(self._zoom_text, text=(f"Fit · {zoom * 100:.0f}%" if self._pv_zoom is None
                                                   else f"{zoom * 100:.0f}%"))

    def _preview_zoom(self, factor: float, point: tuple[float, float] = (0.0, 0.0)) -> None:
        """Zoom the preview by ``factor`` around ``point`` (pixels from the preview centre)."""
        if not self.steps or self._pv_box is None or self._pv_origin is None:
            return
        source = self._preview_source(self.steps[self.selected])
        if source is None:
            return
        zoom, fit = self._pv_state
        new = max(fit, min(zoom * factor, PREVIEW_ZOOM_MAX))
        if abs(new - zoom) < 1e-6:
            return
        left, top, right, bottom = self._pv_box
        self._pv_origin = zoom_about(point, zoom, new, self._pv_origin, source.size,
                                     (right - left, bottom - top))
        self._pv_zoom = None if new <= fit * 1.001 else new
        self._render_preview()

    def preview_fit(self) -> None:
        self._pv_zoom = None
        self._render_preview()

    def preview_actual(self) -> None:
        """Show the picture pixel for pixel, centred on the click."""
        if not self.steps:
            return
        self._pv_zoom = 1.0 if self._pv_state[1] < 1.0 else None
        self._pv_token = None  # centre on the click again
        self._render_preview()

    def set_preview_size(self, name: str) -> None:
        """Give the preview side a preset share of the window (Small, Medium, Large), or choose
        Focus, which hides the flowchart so the preview fills the window. Focus toggles."""
        if name == FOCUS:
            self.focus_mode = not self.focus_mode
            self._enter_mode()
        elif self.focus_mode:
            self.focus_mode = False
            self.side_fraction = PRESETS[name]
            prefs.update(side_fraction=self.side_fraction)
            self._enter_mode()
        else:
            self._resize_side(PRESETS[name])

    def _enter_mode(self) -> None:
        self._fit_pending = True
        self._keys_focus()
        self._layout()

    def _keys_focus(self) -> None:
        """Keyboard shortcuts live on the flowchart, or on the stage while the flowchart is hidden."""
        (self.stage if self.focus_mode else self.flow).focus_set()

    def _resize_side(self, fraction: float) -> None:
        width = self.stage.winfo_width() / self.scaling
        self.side_fraction = round(side_units(width, fraction) / width, 3) if width > 1 else fraction
        prefs.update(side_fraction=self.side_fraction)
        self._fit_pending = True  # the flowchart pane changed size: refit its cards
        self._layout()

    def _sync_sizes(self) -> None:
        width = self.stage.winfo_width() / self.scaling
        current = side_units(width, self.side_fraction)
        for name, fraction in PRESETS.items():
            active = not self.focus_mode and abs(side_units(width, fraction) - current) < 6
            self.sizes[name].configure(style="accent" if active else "ghost")
        self.sizes[FOCUS].configure(style="accent" if self.focus_mode else "ghost")

    # Mouse on the stage: preview and the drag handle -----------------------------

    def _bind_stage(self) -> None:
        stage = self.stage
        stage.bind("<Motion>", self._stage_motion)
        stage.bind("<ButtonPress-1>", self._stage_press, add="+")
        stage.bind("<B1-Motion>", self._stage_drag, add="+")
        stage.bind("<ButtonRelease-1>", self._stage_release, add="+")
        stage.bind("<Double-Button-1>", self._stage_double, add="+")
        stage.bind("<MouseWheel>", lambda e: self._stage_wheel(e, 1 if e.delta > 0 else -1))
        if not IS_WINDOWS:  # X11 reports the wheel as buttons 4 and 5
            stage.bind("<Button-4>", lambda e: self._stage_wheel(e, 1))
            stage.bind("<Button-5>", lambda e: self._stage_wheel(e, -1))

    @staticmethod
    def _inside(zone: tuple[int, int, int, int] | None, event) -> bool:
        return bool(zone) and zone[0] <= event.x <= zone[2] and zone[1] <= event.y <= zone[3]

    def _preview_point(self, event) -> tuple[float, float]:
        left, top, right, bottom = self._pv_box
        return event.x - (left + right) / 2, event.y - (top + bottom) / 2

    def _draw_grip(self, active: bool) -> None:
        if self._laid_out is None:
            return
        s = self.scaling
        x, middle, half = (self._side - EDGE / 2) * s, self._laid_out[1] / 2 + 36 * s, 24 * s
        self.stage.coords(self._grip, x, middle - half, x, middle + half)
        self.stage.itemconfigure(self._grip, width=max(3, round(4 * s)),
                                 fill="#C5CCFF" if active else "#6F7AB8")

    def _stage_motion(self, event) -> None:
        if self._divider is not None or self._pv_drag:
            return
        on_grip = self._inside(self._grip_zone, event)
        zoomed = self._pv_zoom is not None and self._inside(self._pv_box, event)
        cursor = "sb_h_double_arrow" if on_grip else "fleur" if zoomed else ""
        if cursor != self._pv_cursor:
            self._pv_cursor = cursor
            self.stage.configure(cursor=cursor)
            self._draw_grip(on_grip)

    def _stage_press(self, event) -> None:
        if self._inside(self._grip_zone, event):
            self._divider = event.x
            self._ghost = self.stage.create_line(event.x, self._grip_zone[1], event.x, self._grip_zone[3],
                                                 fill=glass.ACCENT, width=max(2, round(3 * self.scaling)),
                                                 dash=(8, 5))
            self._draw_grip(True)
        elif self._inside(self._pv_box, event):
            self._keys_focus()  # so the arrow keys keep stepping through the journey
            if self._pv_zoom is not None and self._pv_origin is not None:
                self._pv_drag = (event.x, event.y, self._pv_origin)

    def _stage_drag(self, event) -> None:
        if self._divider is not None:
            s = self.scaling
            low = (self._laid_out[0] / s - EDGE - side_units(self._laid_out[0] / s, 0.99)) + EDGE / 2
            high = (self._laid_out[0] / s - EDGE - SIDE_MIN) + EDGE / 2
            x = max(low, min(event.x / s, high)) * s
            self.stage.coords(self._ghost, x, self._grip_zone[1], x, self._grip_zone[3])
            self._divider = x
        elif self._pv_drag and self._pv_box:
            x0, y0, origin = self._pv_drag
            zoom = self._pv_state[0]
            self._pv_origin = (origin[0] - (event.x - x0) / zoom, origin[1] - (event.y - y0) / zoom)
            self._render_preview(fast=True)

    def _stage_release(self, event) -> None:
        if self._divider is not None:
            x, self._divider = self._divider / self.scaling, None
            self.stage.delete(self._ghost)
            width = self._laid_out[0] / self.scaling
            self._resize_side((width - EDGE - (x + EDGE / 2)) / width)
        elif self._pv_drag:
            self._pv_drag = None
            self._render_preview()

    def _stage_double(self, event) -> None:
        if self._inside(self._grip_zone, event):
            self.set_preview_size(DEFAULT_PRESET)
        elif self._inside(self._pv_box, event) and self.steps and self._pv_box:
            zoom, fit = self._pv_state
            target = fit if self._pv_zoom is not None else max(1.0, fit * 2)
            self._preview_zoom(target / zoom, self._preview_point(event))

    def _stage_wheel(self, event, direction: int) -> None:
        if self._inside(self._pv_box, event) and self._pv_box:
            self._preview_zoom(1.25 if direction > 0 else 1 / 1.25, self._preview_point(event))

    # Moving through the steps ------------------------------------------------------

    def _caption_step(self, delta: int) -> str:
        """Enter in the caption box: go to the next step and select its caption, ready to retype."""
        target = self.selected + delta
        if 0 <= target < len(self.steps):
            self.select(target)
            self.caption_entry.focus_set()
            self.caption_entry.select_range(0, "end")
            self.caption_entry.icursor("end")
        return "break"

    def _reveal(self, index: int) -> None:
        """Scroll the flowchart just enough to show card ``index``."""
        if not self.steps or self._laid_out is None:
            return
        canvas, k, margin = self.flow, self.unit, 12 * self.scaling
        x, y = ex.layout(len(self.steps), self.columns)[index]
        card = (x * k, (y - ex.TITLE_H) * k, (x + ex.CARD_W) * k, (y - ex.TITLE_H + ex.CARD_H) * k)
        region = [float(value) for value in str(canvas.cget("scrollregion")).split()]
        if len(region) != 4:
            return
        total = (region[2] - region[0], region[3] - region[1])
        view = self._flow_size
        current = (canvas.canvasx(0), canvas.canvasy(0))

        def position(start: float, low: float, high: float, size: float) -> float:
            if low < start + margin:
                return low - margin
            if high > start + size - margin:
                return min(low - margin, high - size + margin)
            return start

        target = (position(current[0], card[0], card[2], view[0]),
                  position(current[1], card[1], card[3], view[1]))
        if target != current:
            canvas.xview_moveto(max(0.0, target[0]) / total[0])
            canvas.yview_moveto(max(0.0, target[1]) / total[1])
            self._sync_view()

    # Editing --------------------------------------------------------------

    def select(self, index: int) -> None:
        if 0 <= index < len(self.steps):
            self.selected = index
            self.refresh()

    def edit_image(self) -> None:
        if not self.steps or self._exporting or self._annotating:
            return
        self._annotating = True
        step = self.steps[self.selected]

        def done(changed: bool) -> None:
            self._annotating = False
            if changed:
                self.dirty = True
                self._status("Image updated.")
            self.refresh()
            self._keys_focus()

        annotate.AnnotateWindow(self, step, self._icon_path, done)

    def smart_crop(self) -> None:
        """Crop the selected step around its click; "Restore original" in the image editor undoes it."""
        if not self.steps or self._exporting or self._annotating:
            return
        step = self.steps[self.selected]
        box = smart_crop_box(step.width, step.height, step.x, step.y)
        if box is None:
            self._status("This image is already small: nothing to crop.", glass.MUTED)
            return
        try:
            with Image.open(step.image_path) as source:
                cropped = source.convert("RGB").crop(box)
            path = step.image_path.parent / f"edit-{uuid.uuid4().hex[:8]}.png"
            cropped.save(path, compress_level=3)
        except OSError as error:
            messagebox.showerror("Smart crop failed", str(error), parent=self)
            return
        if step.original_path is None:  # keep the full frame for "Restore original"
            step.original_path, step.original_x, step.original_y = step.image_path, step.x, step.y
        step.image_path, step.x, step.y = path, step.x - box[0], step.y - box[1]
        step.width, step.height = cropped.size
        self.dirty = True
        self._status("Cropped around the click. Restore the full image from Edit image.")
        self.refresh()
        self._keys_focus()

    def _double_click(self, event) -> None:
        if self._card_at(event) is not None:
            self.edit_image()

    def _caption_changed(self, *_) -> None:
        if self._loading or not self.steps:
            return
        step = self.steps[self.selected]
        step.caption = self.caption.get()
        self.dirty = True
        if item := self._caption_items.get(step.uid):
            self.flow.itemconfigure(item, text=self._short_caption(step))

    def _reorder(self, source: int, target: int) -> None:
        if source != target and 0 <= source < len(self.steps) and 0 <= target < len(self.steps):
            self.steps.insert(target, self.steps.pop(source))
            self.selected, self.dirty = target, True
        self.refresh()

    def move_step(self, offset: int) -> None:
        self._reorder(self.selected, self.selected + offset)

    def delete_step(self) -> None:
        if self.steps:
            self._deleted.append((self.selected, self.steps.pop(self.selected)))
            self.dirty = True
            self.refresh()

    def undo_delete(self) -> None:
        if self._deleted:
            index, step = self._deleted.pop()
            index = min(index, len(self.steps))
            self.steps.insert(index, step)
            self.selected, self.dirty = index, True
            self.refresh()

    def _set_columns(self, value: int) -> None:
        self.columns, self.dirty = max(1, min(5, value)), True
        self.refresh()
        self.fit_width()

    def fit_width(self) -> None:
        """Choose the zoom level that shows every column."""
        width = ex.canvas_size(len(self.steps), self.columns)[0]
        self._set_zoom(self._flow_size[0] / (width * self.scaling))

    def _set_zoom(self, zoom: float) -> None:
        self.zoom = max(ZOOM_MIN, min(ZOOM_MAX, zoom))
        if len(self._photos) > 400:
            self._photos.clear()
        self._draw_flow()

    # Mouse on the flow ----------------------------------------------------

    def _card_at(self, event) -> int | None:
        x = self.flow.canvasx(event.x) / self.unit
        y = self.flow.canvasy(event.y) / self.unit
        for index, (left, top) in enumerate(ex.layout(len(self.steps), self.columns)):
            top -= ex.TITLE_H
            if left <= x <= left + ex.CARD_W and top <= y <= top + ex.CARD_H:
                return index
        return None

    def _press(self, event) -> None:
        self._keys_focus()
        tags = self.flow.gettags("current")
        if "vbar" in tags:
            self._thumb = ("y", event.y, self.flow.yview()[0])
        elif "hbar" in tags:
            self._thumb = ("x", event.x, self.flow.xview()[0])
        elif (index := self._card_at(event)) is not None:
            self.select(index)
            self._drag = (index, event.x, event.y)
        else:
            self._panning = True
            self.flow.scan_mark(event.x, event.y)

    def _motion(self, event) -> None:
        if self._thumb:
            axis, origin, start = self._thumb
            if axis == "y":
                self.flow.yview_moveto(start + (event.y - origin) / self._flow_size[1])
            else:
                self.flow.xview_moveto(start + (event.x - origin) / self._flow_size[0])
            self._sync_view()
        elif self._panning:
            self.flow.scan_dragto(event.x, event.y, gain=1)
            self._sync_view()
        elif self._drag and abs(event.x - self._drag[1]) + abs(event.y - self._drag[2]) > 10:
            self.flow.configure(cursor="fleur")

    def _release(self, event) -> None:
        drag, self._drag = self._drag, None
        self._thumb, self._panning = None, False
        self.flow.configure(cursor="")
        target = self._card_at(event)
        if drag and target is not None and target != drag[0]:
            self._reorder(drag[0], target)

    # Saving and export ----------------------------------------------------

    def save_project(self) -> None:
        self._write(project.save, project.EXTENSION, "ClickWeft journey")

    def export_png(self) -> None:
        self._write(ex.export_png, ".png", "PNG image")

    def export_drawio(self) -> None:
        self._write(ex.export_drawio, ".drawio", "draw.io diagram")

    def export_markdown(self) -> None:
        self._write(ex.export_markdown, ".md", "Markdown guide")

    def export_pdf(self) -> None:
        self._write(ex.export_pdf, ".pdf", "PDF guide")

    def export_docx(self) -> None:
        self._write(ex.export_docx, ".docx", "Word document")

    def export_html(self) -> None:
        self._write(ex.export_html, ".html", "Interactive HTML guide")

    def _toggle_menu(self, menu: GlassMenu) -> None:
        for other in (self.export_menu, self.copy_menu):
            if other is not menu:
                other.hide()
        menu.toggle(self.scaling, self._wall_image)

    # Clipboard ------------------------------------------------------------

    def copy_step_image(self) -> None:
        """Copy the selected step, click circle and edits included."""
        if not self.steps or self._copying:
            return
        step, number = replace(self.steps[self.selected]), self.selected + 1
        self._copy(lambda: ex.render_step(step), f"Step {number} image copied to the clipboard.")

    def copy_flowchart(self) -> None:
        """Copy the whole stitched flowchart (at a size that pastes comfortably)."""
        if not self.steps or self._copying:
            return
        steps = [replace(step) for step in self.steps]
        columns, title = self.columns, self.title_var.get().strip() or "User Journey"
        self._copy(lambda: ex.render_flowchart(steps, columns, CLIPBOARD_SCALE, title,
                                               CLIPBOARD_MAX_PIXELS),
                   "Flowchart copied to the clipboard.")

    def _copy(self, render: Callable[[], Image.Image], done: str) -> None:
        if not clipboard.available():
            self._status("Copying to the clipboard is only available on Windows.", glass.CLICK)
            return
        self._copying = True
        self._status("Copying…")
        self._load_inspector()

        def work() -> None:  # the slow rendering and encoding stay off the interface thread
            try:
                self._copy_results.put((True, clipboard.prepare(render()), done))
            except Exception as error:
                self._copy_results.put((False, str(error), ""))

        threading.Thread(target=work, daemon=True).start()
        self.after(50, self._check_copy)

    def _check_copy(self) -> None:
        try:
            success, payload, message = self._copy_results.get_nowait()
        except queue.Empty:
            self.after(50, self._check_copy)
            return
        try:
            if not success:
                raise OSError(payload)
            clipboard.put(payload, self.winfo_id())  # the clipboard belongs to this thread's window
            self._status(message)
        except Exception as error:
            self._status(f"Copy failed: {error}", glass.CLICK)
        finally:
            self._copying = False
            self._load_inspector()

    def _write(self, function, extension: str, kind: str) -> None:
        if self._exporting or not self.steps:
            return
        path = filedialog.asksaveasfilename(parent=self, defaultextension=extension,
                                            filetypes=[(kind, f"*{extension}")],
                                            initialfile=f"user-journey{extension}")
        if not path:
            return
        steps = [replace(step) for step in self.steps]  # snapshot for the worker
        columns, title = self.columns, self.title_var.get().strip() or "User Journey"
        self._exporting, self.dirty = True, False
        self._status("Saving…")
        self._load_inspector()

        def work() -> None:
            try:
                function(steps, path, columns=columns, title=title)
                self._results.put((True, path))
            except Exception as error:
                self._results.put((False, str(error)))

        threading.Thread(target=work, daemon=True).start()
        self.after(100, self._check_write)

    def _check_write(self) -> None:
        try:
            success, message = self._results.get_nowait()
        except queue.Empty:
            self.after(100, self._check_write)
            return
        self._exporting = False
        if success:
            self._status(f"Saved: {message}")
        else:
            self.dirty = True
            self._status("Saving failed.", glass.CLICK)
            messagebox.showerror("Saving failed", message, parent=self)
        self._load_inspector()

    def close(self) -> None:
        if self._annotating:
            return
        if self._exporting or self._copying:
            messagebox.showinfo("Please wait", "A file is still being written or copied.", parent=self)
            return
        if self.dirty and self.steps and not messagebox.askyesno(
                "Discard changes?", "This journey has changes that were not saved or exported. "
                                    "Discard them?", parent=self):
            return
        self.destroy()
        self.on_close()
