"""Simple image editing for one step: crop, draw, highlight, add text, blur, magnify, number.

"Smart blur" finds the words in the picture with the OCR engine built into Windows
(see ocr.py, fully offline) so a click blurs a word and Shift + click a whole line.
"Auto-redact" uses the same words to blur emails, phone numbers, IPv4 addresses and long
numbers in one click, as ordinary blur edits that can be undone one by one.

"Magnifier" places a round 2x zoom callout over a small detail and "Pin" a numbered badge.
Both are drawn after every other edit (magnifiers first, then pins), so they always sit on
top and a magnifier shows the picture as it finally looks, blurs included.

Edits are drawn in the coordinates of the full-resolution capture, so the result
stays sharp no matter how the preview is scaled. Applying writes a new PNG; the
untouched original is kept so it can be restored.
"""

from __future__ import annotations

import math
import time
import tkinter as tk
import uuid
from dataclasses import dataclass, replace
from tkinter import colorchooser, messagebox
from typing import Callable

import customtkinter as ctk
from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageTk

import exporter as ex
import glass
import ocr
from controls import GlassButton, font
from recorder import IS_WINDOWS, Step

TOOLS = (("crop", "Crop"), ("pen", "Pen"), ("marker", "Highlight"), ("line", "Line"),
         ("arrow", "Arrow"), ("box", "Box"), ("text", "Text"), ("hide", "Blur"),
         ("ocr", "Smart blur"), ("loupe", "Magnifier"), ("pin", "Pin"))
HINTS = {
    "crop": "Drag the area to keep",
    "pen": "Drag to draw freehand",
    "marker": "Drag to highlight",
    "line": "Drag a line · Shift = straight",
    "arrow": "Drag an arrow · Shift = straight",
    "box": "Drag a box · Shift = square",
    "text": "Click, type, press Enter",
    "hide": "Drag over what to blur",
    "ocr": "Click a word to blur it · Shift = whole line · or drag",
    "loupe": "Click, or drag outward to size it · 2x zoom",
    "pin": "Click to place the next numbered pin",
}
OCR_POLL_MS = 120
SWATCH_STEP = 30  # distance between colour swatches, in logical units
OCR_BLOCK = (6, 40)  # smallest and largest mosaic block, in image pixels, for Smart blur
PALETTE = ("#FF3B5C", "#FF9F1C", "#FFD60A", "#32D74B", "#35E0C1",
           "#3D8BFF", "#B26BFF", "#FFFFFF", "#111111")
LEVELS = {"S": 3.0, "M": 6.0, "L": 11.0}  # stroke widths per 1100 px of image
TOOL_W, TOOL_STEP = 82, 86  # first toolbar row: button width and distance, in logical units
LOUPE_ZOOM = 2.0
LOUPE_RADIUS = {"S": 60.0, "M": 90.0, "L": 130.0}  # size of a plain click, per 1100 px of image
LOUPE_MIN = 20.0  # smallest magnifier radius, per 1100 px of image
PIN_RADIUS = (5.0, 2.0)  # a pin's radius is 5 + 2 * the stroke level, per 1100 px of image
OVERLAYS = ("loupe", "pin")  # painted after all other edits, in this order
EDGE, TOOLBAR_H, IMAGE_TOP = 14, 104, 128
MIN_CROP = 20


@dataclass
class Op:
    """One edit, in image pixels.

    ``loupe``: ``points`` are the centre and any point on the rim, ``width`` is the border thickness.
    ``pin``: ``points`` is the centre, ``width`` the radius and ``text`` the number (fixed when it is placed).
    """
    kind: str  # pen marker line arrow box text hide crop loupe pin
    points: list[tuple[float, float]]
    color: str = "#FF3B5C"
    width: float = 4.0  # stroke width; the block size for "hide"; see above for loupe and pin
    text: str = ""
    size: float = 0.0  # text height
    alpha: int = 255


def scaled(op: Op, factor: float) -> Op:
    return Op(op.kind, [(x * factor, y * factor) for x, y in op.points], op.color,
              op.width * factor, op.text, op.size * factor, op.alpha)


# Painting -----------------------------------------------------------------------

def _supersample(width: int, height: int) -> int:
    pixels = width * height
    return 4 if pixels <= 400_000 else 3 if pixels <= 1_500_000 else 2 if pixels <= 6_000_000 else 1


def _bounds(points, pad: float, size) -> tuple[int, int, int, int]:
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return (max(0, math.floor(min(xs) - pad)), max(0, math.floor(min(ys) - pad)),
            min(size[0], math.ceil(max(xs) + pad)), min(size[1], math.ceil(max(ys) + pad)))


def _stroke(draw: ImageDraw.ImageDraw, pts, width: int) -> None:
    r = width / 2
    if len(pts) > 1:
        draw.line(pts, fill=255, width=width, joint="curve")
    for x, y in ((pts[0], pts[-1]) if len(pts) > 1 else (pts[0],)):
        draw.ellipse((x - r, y - r, x + r, y + r), fill=255)  # round caps


def _arrow(draw: ImageDraw.ImageDraw, pts, width: int, ss: int, base_width: float) -> None:
    (ax, ay), (bx, by) = pts[0], pts[-1]
    length = math.hypot(bx - ax, by - ay)
    if length < 1:
        _stroke(draw, [pts[0]], width)
        return
    ux, uy = (bx - ax) / length, (by - ay) / length
    head = min(max(base_width * 4.2, 12) * ss, length * 0.9)
    half = head * 0.45
    shaft = (bx - ux * head * 0.7, by - uy * head * 0.7)
    _stroke(draw, [(ax, ay), shaft], width)
    cx, cy = bx - ux * head, by - uy * head
    draw.polygon([(bx, by), (cx - uy * half, cy + ux * half), (cx + uy * half, cy - ux * half)],
                 fill=255)


def _luminance(color: str) -> float:
    """Relative luminance (0 black, 1 white) as defined for contrast ratios."""
    def channel(value: int) -> float:
        value /= 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
    red, green, blue = ImageColor.getrgb(color)[:3]
    return 0.2126 * channel(red) + 0.7152 * channel(green) + 0.0722 * channel(blue)


def _spans(start: int, end: int, limit: int) -> list[tuple[int, int, int, int]]:
    """Split ``start..end`` into what lies before 0, inside ``0..limit`` and after it, as
    (from, to, source start, source end) with the first two relative to ``start``."""
    spans = []
    if start < 0:
        spans.append((0, min(-start, end - start), 0, 1))  # repeats the first row or column
    inside0, inside1 = max(start, 0), min(end, limit)
    if inside1 > inside0:
        spans.append((inside0 - start, inside1 - start, inside0, inside1))
    if end > limit:
        spans.append((max(limit - start, 0), end - start, limit - 1, limit))  # repeats the last one
    return spans


def _crop_clamped(img: Image.Image, box: tuple[int, int, int, int]) -> Image.Image:
    """``img.crop(box)``, but parts outside the picture repeat its nearest edge pixels instead of black."""
    left, top, right, bottom = box
    if left >= 0 and top >= 0 and right <= img.width and bottom <= img.height:
        return img.crop(box)
    out = Image.new("RGB", (right - left, bottom - top))
    for x0, x1, sx0, sx1 in _spans(left, right, img.width):
        for y0, y1, sy0, sy1 in _spans(top, bottom, img.height):
            piece = img.crop((sx0, sy0, sx1, sy1))
            if piece.size != (x1 - x0, y1 - y0):
                piece = piece.resize((x1 - x0, y1 - y0), Image.NEAREST)
            out.paste(piece, (x0, y0))
    return out


def _blend(img: Image.Image, layer: Image.Image, x0: int, y0: int) -> None:
    """Lay a transparent ``layer`` whose top-left corner is at (x0, y0) over ``img``, clipped to the picture."""
    left, top = max(0, x0), max(0, y0)
    right, bottom = min(img.width, x0 + layer.width), min(img.height, y0 + layer.height)
    if right <= left or bottom <= top:
        return
    layer = layer.crop((left - x0, top - y0, right - x0, bottom - y0))
    region = img.crop((left, top, right, bottom)).convert("RGBA")
    img.paste(Image.alpha_composite(region, layer).convert("RGB"), (left, top))


def _coverage(size: tuple[int, int], centre: tuple[float, float], radius: float, ss: int) -> Image.Image:
    """An antialiased disc as an "L" mask: drawn ``ss`` times larger, then averaged down (exact coverage)."""
    mask = Image.new("L", (size[0] * ss, size[1] * ss), 0)
    cx, cy = centre[0] * ss, centre[1] * ss
    ImageDraw.Draw(mask).ellipse((cx - radius * ss, cy - radius * ss, cx + radius * ss, cy + radius * ss), fill=255)
    return mask.resize(size, Image.BOX) if ss > 1 else mask


def _tint(size: tuple[int, int], color: str, mask: Image.Image) -> Image.Image:
    layer = Image.new("RGBA", size, (*ImageColor.getrgb(color)[:3], 0))
    layer.putalpha(mask)
    return layer


def _shadow(size: tuple[int, int], centre: tuple[float, float], radius: float, drop: float, blur: float) -> Image.Image:
    """A soft, subtle drop shadow under a disc, on a transparent layer (a blur needs no supersampling)."""
    mask = _coverage(size, (centre[0], centre[1] + drop), radius, 1)
    mask = mask.filter(ImageFilter.GaussianBlur(max(1.0, blur))).point(lambda v: v * 115 // 255)
    return _tint(size, glass.BASE, mask)


def _loupe(img: Image.Image, op: Op) -> None:
    """A round callout that shows the picture around its centre at LOUPE_ZOOM times the size."""
    (cx, cy), (ex_, ey_) = op.points[0], op.points[-1]
    radius = math.hypot(ex_ - cx, ey_ - cy)
    if radius < 2:
        return
    border = max(1.5, op.width)
    room = math.ceil(border + radius * 0.14 + 6)  # space for the border and the shadow
    x0, y0 = math.floor(cx - radius - room), math.floor(cy - radius - room)
    x1, y1 = math.ceil(cx + radius + room), math.ceil(cy + radius + room)
    size = (x1 - x0, y1 - y0)
    ss = _supersample(*size)
    centre = (cx - x0, cy - y0)
    # the lens: what lies around the centre in the picture as it is right now, magnified onto the layer
    half = (radius + room) / LOUPE_ZOOM + 2
    sx0, sy0 = math.floor(cx - half), math.floor(cy - half)
    source = _crop_clamped(img, (sx0, sy0, math.ceil(cx + half), math.ceil(cy + half)))
    box = (cx - centre[0] / LOUPE_ZOOM - sx0, cy - centre[1] / LOUPE_ZOOM - sy0,
           cx + (size[0] - centre[0]) / LOUPE_ZOOM - sx0, cy + (size[1] - centre[1]) / LOUPE_ZOOM - sy0)
    lens = source.resize(size, Image.LANCZOS, box=box).convert("RGBA")
    lens.putalpha(_coverage(size, centre, radius, ss))
    layer = _shadow(size, centre, radius + border, radius * 0.05 + 1, radius * 0.06)
    layer = Image.alpha_composite(layer, _tint(size, op.color, _coverage(size, centre, radius + border, ss)))
    _blend(img, Image.alpha_composite(layer, lens), x0, y0)


def _pin(img: Image.Image, op: Op) -> None:
    """A round numbered badge: coloured disc, light ring, soft shadow and a centred bold number."""
    cx, cy = op.points[0]
    radius = max(op.width, 3.0)
    ring = max(1.5, radius * 0.14)
    room = math.ceil(ring + radius * 0.35 + 4)
    x0, y0 = math.floor(cx - radius - room), math.floor(cy - radius - room)
    x1, y1 = math.ceil(cx + radius + room), math.ceil(cy + radius + room)
    size = (x1 - x0, y1 - y0)
    ss = _supersample(*size)
    centre = (cx - x0, cy - y0)
    light = _luminance(op.color)
    layer = _shadow(size, centre, radius, radius * 0.12, radius * 0.13)
    edge = glass.BASE if light > 0.8 else glass.TEXT  # the ring has to stand out from the fill
    layer = Image.alpha_composite(layer, _tint(size, edge, _coverage(size, centre, radius, ss)))
    layer = Image.alpha_composite(layer, _tint(size, op.color, _coverage(size, centre, radius - ring, ss)))
    if op.text:
        face = ex.load_font(max(6, round(radius * 1.15 * ss)), True)
        left, top, right, bottom = face.getbbox(op.text)
        room_for_text = (radius - ring) * 1.5 * ss
        if right - left > room_for_text:  # three digits and more shrink to stay inside the disc
            face = ex.load_font(max(6, int(radius * 1.15 * ss * room_for_text / (right - left))), True)
            left, top, right, bottom = face.getbbox(op.text)
        letters = Image.new("L", (size[0] * ss, size[1] * ss), 0)
        ImageDraw.Draw(letters).text((centre[0] * ss - (left + right) / 2, centre[1] * ss - (top + bottom) / 2),
                                     op.text, font=face, fill=255)
        if ss > 1:
            letters = letters.resize(size, Image.BOX)
        layer = Image.alpha_composite(layer, _tint(size, glass.TEXT if light < 0.3 else glass.BASE, letters))
    _blend(img, layer, x0, y0)


def render(base: Image.Image, ops: list[Op]) -> Image.Image:
    """The picture with every edit applied: plain edits in the order they were made, then magnifiers,
    then pins. Overlays last means a blur added after a magnifier still hides what the lens shows."""
    img = base.copy()
    for op in (*[o for o in ops if o.kind not in OVERLAYS],
               *[o for o in ops if o.kind == "loupe"], *[o for o in ops if o.kind == "pin"]):
        paint(img, op)
    return img


def paint(img: Image.Image, op: Op) -> None:
    """Draw ``op`` onto ``img`` (RGB) in place."""
    if op.kind == "crop" or not op.points:
        return
    if op.kind == "hide":
        _blur(img, op)
        return
    if op.kind == "loupe":
        _loupe(img, op)
        return
    if op.kind == "pin":
        _pin(img, op)
        return
    if op.kind == "text":
        _write(img, op)
        return
    pad = max(op.width * 0.5, op.width * 4.2 if op.kind == "arrow" else 0, 6) + 3
    box = _bounds(op.points, pad, img.size)
    width, height = box[2] - box[0], box[3] - box[1]
    if width < 1 or height < 1:
        return
    ss = _supersample(width, height)
    mask = Image.new("L", (width * ss, height * ss), 0)
    draw = ImageDraw.Draw(mask)
    pts = [((x - box[0]) * ss, (y - box[1]) * ss) for x, y in op.points]
    lw = max(1, round(op.width * ss))
    if op.kind in ("pen", "marker", "line"):
        _stroke(draw, pts, lw)
    elif op.kind == "arrow":
        _arrow(draw, pts, lw, ss, op.width)
    elif op.kind == "box":
        (x0, y0), (x1, y1) = pts[0], pts[-1]
        x0, x1, y0, y1 = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
        if min(x1 - x0, y1 - y0) < lw * 2:
            draw.rectangle((x0, y0, x1, y1), fill=255)
        else:
            draw.rounded_rectangle((x0, y0, x1, y1), radius=min(lw * 1.2, (x1 - x0) / 2, (y1 - y0) / 2),
                                   outline=255, width=lw)
    if ss > 1:
        mask = mask.resize((width, height), Image.LANCZOS)
    if op.alpha < 255:
        mask = mask.point(lambda v: v * op.alpha // 255)
    img.paste(ImageColor.getrgb(op.color), box, mask)


def _blur(img: Image.Image, op: Op) -> None:
    (x0, y0), (x1, y1) = op.points[0], op.points[-1]
    box = (max(0, round(min(x0, x1))), max(0, round(min(y0, y1))),
           min(img.width, round(max(x0, x1))), min(img.height, round(max(y0, y1))))
    width, height = box[2] - box[0], box[3] - box[1]
    if width < 2 or height < 2:
        return
    block = max(2, round(op.width))
    small = img.crop(box).resize((max(1, width // block), max(1, height // block)), Image.BOX)
    img.paste(small.resize((width, height), Image.NEAREST), box[:2])


def _write(img: Image.Image, op: Op) -> None:
    if not op.text:
        return
    face = ex.load_font(max(8, round(op.size)), True)
    stroke = max(1, round(op.size / 14))
    x, y = op.points[0]
    left, top, right, bottom = face.getbbox(op.text, stroke_width=stroke)
    box = (max(0, math.floor(x + left - 2)), max(0, math.floor(y + top - 2)),
           min(img.width, math.ceil(x + right + 2)), min(img.height, math.ceil(y + bottom + 2)))
    width, height = box[2] - box[0], box[3] - box[1]
    if width < 1 or height < 1:
        return
    origin = (x - box[0], y - box[1])
    halo = Image.new("L", (width, height), 0)
    ImageDraw.Draw(halo).text(origin, op.text, font=face, fill=255, stroke_width=stroke,
                              stroke_fill=255)
    letters = Image.new("L", (width, height), 0)
    ImageDraw.Draw(letters).text(origin, op.text, font=face, fill=255)
    red, green, blue = ImageColor.getrgb(op.color)
    shade = (0, 0, 0) if 0.299 * red + 0.587 * green + 0.114 * blue > 140 else (255, 255, 255)
    img.paste(shade, box, halo.point(lambda v: v * 150 // 255))  # keeps text readable on any screen
    img.paste((red, green, blue), box, letters)


# Window -------------------------------------------------------------------------

class AnnotateWindow(ctk.CTkToplevel):
    """Modal editor for the image of one step. Edits ``step`` when applied."""

    def __init__(self, master, step: Step, icon_path, on_done: Callable[[bool], None]):
        super().__init__(master, fg_color=glass.BASE)
        self.step, self.on_done = step, on_done
        self.folder = step.image_path.parent
        if step.original_path:
            self.origin = (step.original_path, step.original_x, step.original_y)
        else:
            self.origin = (step.image_path, step.x, step.y)
        with Image.open(step.image_path) as source:
            self.base = source.convert("RGB")
        self.bx, self.by = step.x, step.y
        self.composite = self.base.copy()
        self.ops: list[Op] = []
        self.redo: list[Op] = []
        self.tool, self.color, self.level = "pen", PALETTE[0], "M"
        self.show_marker = step.marker and not step.keys  # keyboard steps have no click
        self._restored = False
        self._drawing: Op | None = None
        self._entry: tk.Entry | None = None
        self._entry_at: tuple | None = None
        self._laid: tuple | None = None
        self._pending: str | None = None
        self._last_draw = 0.0
        self._area = (0, 0, 1, 1)
        self._disp: Image.Image | None = None  # scaled picture, ready after the first layout
        self._words: list[ocr.Word] = []  # text found in self.base by Smart blur
        self._ocr_base: Image.Image | None = None  # the picture the words above belong to
        self._ocr_future = None
        self._ocr_job: str | None = None  # pending after() callback
        self._ocr_note = ""  # status line for the Smart blur hint
        self._ocr_error: str | None = None  # why the last recognition failed, in words for the user
        self._redact_pending = False  # Auto-redact is waiting for the text to be read
        self._notice = ""  # short message shown in the hint area, whatever the tool
        self._notice_job: str | None = None  # pending after() callback that clears it
        self._ocr_hover: tuple[float, float, float, float] | None = None
        self.ds, self.ox, self.oy = 1.0, 0, 0
        self._unit()

        self.title("ClickWeft – Edit image")
        self.geometry("1240x700")
        self.minsize(1220, 640)
        if IS_WINDOWS and icon_path.exists():
            self.iconbitmap(str(icon_path))
        self.transient(master)
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self._build()
        self.bind("<Escape>", lambda e: self._cancel())
        self.bind("<Control-z>", lambda e: self.undo())
        self.bind("<Control-y>", lambda e: self.redo_op())
        self.bind("<Control-Shift-Z>", lambda e: self.redo_op())
        self.after(200, self._modal)

    def _modal(self) -> None:
        try:
            self.lift()
            self.focus_force()
            self.grab_set()
        except tk.TclError:
            pass  # still usable without the grab

    # Construction ---------------------------------------------------------

    @property
    def scaling(self) -> float:
        return ctk.ScalingTracker.get_window_scaling(self)

    def _unit(self) -> None:
        self.unit = max(1.0, max(self.base.size) / 1100)

    def _build(self) -> None:
        self.stage = tk.Canvas(self, bg=glass.BASE, highlightthickness=0, bd=0)
        self.stage.pack(fill="both", expand=True)
        self._wall_item = self.stage.create_image(0, 0, anchor="nw")
        self._image_item = self.stage.create_image(0, 0, anchor="nw")
        self._hint = self.stage.create_text(0, 0, anchor="w", fill=glass.MUTED)
        self.tool_buttons = {
            tool: GlassButton(self.stage, label, lambda t=tool: self.set_tool(t))
            for tool, label in TOOLS
        }
        self.level_buttons = {
            level: GlassButton(self.stage, level, lambda v=level: self._set_level(v))
            for level in LEVELS
        }
        self.undo_button = GlassButton(self.stage, "Undo", self.undo)
        self.redo_button = GlassButton(self.stage, "Redo", self.redo_op)
        self.marker_button = GlassButton(self.stage, "", self._toggle_marker)
        self.restore_button = GlassButton(self.stage, "Restore original", self._restore)
        self.redact_button = GlassButton(self.stage, "Auto-redact", self.auto_redact)
        self.cancel_button = GlassButton(self.stage, "Cancel", self._cancel)
        self.apply_button = GlassButton(self.stage, "Apply", self._apply, "accent")
        for sequence, handler in (("<ButtonPress-1>", self._press), ("<B1-Motion>", self._motion),
                                  ("<ButtonRelease-1>", self._release), ("<Motion>", self._hover)):
            self.stage.bind(sequence, handler)
        self.stage.bind("<Configure>", self._schedule_layout)
        self._sync()

    def _schedule_layout(self, _event=None) -> None:
        if self._pending:
            self.after_cancel(self._pending)
        self._pending = self.after(60, self._layout)

    def _layout(self) -> None:
        self._pending = None
        stage, s = self.stage, self.scaling
        width, height = stage.winfo_width(), stage.winfo_height()
        if width < 200 or height < 200 or self._laid == (width, height, s):
            return
        self._laid = (width, height, s)
        w, h = width / s, height / s

        def box(left, top, right, bottom):
            return round(left * s), round(top * s), round(right * s), round(bottom * s)

        wall = glass.aurora(width, height)
        glass.pane(wall, box(EDGE, EDGE, w - EDGE, EDGE + TOOLBAR_H), round(20 * s))
        glass.pane(wall, box(EDGE, IMAGE_TOP, w - EDGE, h - EDGE), round(22 * s))
        self._wall = ImageTk.PhotoImage(wall, master=self)
        stage.itemconfigure(self._wall_item, image=self._wall)
        self._area = box(EDGE + 10, IMAGE_TOP + 10, w - EDGE - 10, h - EDGE - 10)

        x = 28
        for button in self.tool_buttons.values():
            button.place(x, 26, TOOL_W, 34, s, radius=12)
            x += TOOL_STEP
        stage.coords(self._hint, round((x + 12) * s), round(43 * s))
        stage.itemconfigure(self._hint, font=font(12 * s), width=round((w - 28 - x - 12) * s))
        x = 28 + SWATCH_STEP * (len(PALETTE) + 1) + 12
        for button in self.level_buttons.values():
            button.place(x, 70, 38, 34, s, radius=12)
            x += 42
        x += 6
        for button, button_width in ((self.undo_button, 64), (self.redo_button, 64), (self.marker_button, 124),
                                     (self.restore_button, 116), (self.redact_button, 104)):
            button.place(x, 70, button_width, 34, s, radius=12)
            x += button_width + 6
        self.apply_button.place(w - 28 - 100, 70, 100, 34, s, radius=12)
        self.cancel_button.place(w - 28 - 100 - 8 - 90, 70, 90, 34, s, radius=12)
        self._draw_swatches()
        self._fit()
        self._refresh()

    def _draw_swatches(self) -> None:
        stage, s = self.stage, self.scaling
        stage.delete("swatch")
        x = 28
        for color in (*PALETTE, None):
            cx, cy, r = round((x + 14) * s), round(87 * s), round(11 * s)
            ring = round(4 * s) if color == self.color else 0
            if color is None:
                items = [stage.create_oval(cx - r, cy - r, cx + r, cy + r, outline=glass.MUTED,
                                           width=max(1, round(2 * s)), tags="swatch"),
                         stage.create_text(cx, cy, text="+", fill=glass.TEXT, font=font(15 * s, True),
                                           tags="swatch")]
            else:
                if ring:
                    stage.create_oval(cx - r - ring, cy - r - ring, cx + r + ring, cy + r + ring,
                                      outline=glass.TEXT, width=max(2, round(2 * s)), tags="swatch")
                items = [stage.create_oval(cx - r, cy - r, cx + r, cy + r, fill=color,
                                           outline="#8E99D6", width=1, tags="swatch")]
            for item in items:
                stage.tag_bind(item, "<Button-1>", lambda e, c=color: self._pick_color(c))
            x += SWATCH_STEP
        # a custom colour is shown as a selected, unnamed swatch
        if self.color not in PALETTE:
            cx, cy, r = round((28 + SWATCH_STEP * len(PALETTE) + 14) * s), round(87 * s), round(11 * s)
            stage.create_oval(cx - r, cy - r, cx + r, cy + r, fill=self.color, outline=glass.TEXT,
                              width=max(2, round(2 * s)), tags="swatch")
            stage.create_text(cx, cy, text="+", fill=glass.TEXT if _dark(self.color) else "#111111",
                              font=font(15 * s, True), tags="swatch")

    # State ----------------------------------------------------------------

    def set_tool(self, tool: str) -> None:
        self._commit_text()
        self.tool = tool
        if self._ocr_hover is not None and tool != "ocr":
            self._ocr_hover = None
            self._render()
        if tool == "ocr":
            self._start_ocr()
        self._sync()

    # Smart blur -----------------------------------------------------------

    def _start_ocr(self) -> None:
        """Read the text of the current picture once, in the background."""
        if self._ocr_base is self.base or self._ocr_future is not None:
            return
        if not ocr.available():
            self._ocr_note = "Text recognition needs Windows 10 or 11 · drag to blur an area"
            return
        self._ocr_base = self.base
        self._ocr_note = "Reading the text in the picture…"
        self._ocr_future = ocr.recognize_async(self.base)
        self._ocr_job = self.after(OCR_POLL_MS, self._poll_ocr)

    def _poll_ocr(self) -> None:
        self._ocr_job = None
        future = self._ocr_future
        if future is None:
            return
        if not future.done():
            self._ocr_job = self.after(OCR_POLL_MS, self._poll_ocr)
            return
        self._ocr_future = None
        if future.cancelled() or self._ocr_base is not self.base:  # "Restore original" swapped the picture
            self._ocr_base = None
            if self._redact_pending:
                self._redact_pending = False
                self._notify("The picture changed · click Auto-redact again")
            if self.tool == "ocr":
                self._start_ocr()
            self._sync()
            return
        self._ocr_error = None
        try:
            self._words = future.result()
            self._ocr_note = ("" if self._words else
                              "No text found in this picture · drag to blur an area")
        except ocr.Unavailable as error:
            self._words, self._ocr_error = [], str(error)
            self._ocr_note = f"{error} · drag to blur an area"
        except Exception as error:
            self._words, self._ocr_error = [], f"Text recognition failed ({error})"
            self._ocr_note = f"{self._ocr_error} · drag to blur an area"
        self._sync()
        if self._redact_pending:
            self._finish_redact()

    def _ocr_target(self, event) -> tuple[float, float, float, float] | None:
        """The box a click would blur: the word under the pointer, or its line while Shift is held."""
        if self.tool != "ocr" or not self._words or not self._inside(event):
            return None
        x, y = self._point(event, clamp=False)
        word = ocr.word_at(self._words, x, y)
        if word is None:
            return None
        box = ocr.line_box(self._words, word.line) if event.state & 0x0001 else word.box
        return ocr.padded(box, self.base.size)

    @staticmethod
    def _blur_op(box: tuple[float, float, float, float]) -> Op:
        """The mosaic edit for one recognised box; the block grows with the text so it is never readable."""
        block = min(max(round((box[3] - box[1]) * 0.45), OCR_BLOCK[0]), OCR_BLOCK[1])
        return Op("hide", [(box[0], box[1]), (box[2], box[3])], width=float(block))

    def _blur_box(self, box: tuple[float, float, float, float]) -> None:
        """Blur one recognised box."""
        self._ocr_hover = None
        self._commit(self._blur_op(box))

    # Auto-redact ----------------------------------------------------------

    def auto_redact(self) -> None:
        """Blur every email, phone number, IPv4 address and long number in the picture.

        The text is read in the background (or taken from an earlier Smart blur or Auto-redact of the
        same picture), so the window stays responsive; each box becomes its own blur edit.
        """
        if self._redact_pending:
            return
        self._commit_text()
        if not ocr.available():
            self._notify("Text recognition needs Windows 10 or 11 · drag the Blur tool over private data")
            return
        self._notify("")
        self._redact_pending = True
        if self._ocr_error:  # a failed read is worth another try
            self._ocr_base = None
        if self._ocr_base is self.base and self._ocr_future is None:
            self._finish_redact()  # the words of this picture are already known
            return
        self._start_ocr()  # joins a read that is already running
        self._sync()

    def _finish_redact(self) -> None:
        self._redact_pending = False
        if self._ocr_error:
            self._notify(self._ocr_error)
        elif not self._words:
            self._notify("No text found in this picture")
        else:
            boxes = ocr.find_sensitive_boxes(self._words, size=self.base.size)
            done = {tuple(round(v) for point in op.points for v in point) for op in self.ops if op.kind == "hide"}
            fresh = [box for box in boxes if box not in done]  # a second click must not stack duplicates
            if not boxes:
                self._notify("No sensitive data found")
            elif not fresh:
                self._notify("Everything found is already blurred")
            else:
                self._commit_many([self._blur_op(box) for box in fresh])
                count = len(fresh)
                self._notify(f"Redacted {count} item{'s' if count != 1 else ''} · Undo removes them one by one")
        self._sync()

    def _notify(self, message: str) -> None:
        """Show a short message in the hint area for a few seconds (or clear it)."""
        if self._notice_job:
            self.after_cancel(self._notice_job)
            self._notice_job = None
        self._notice = message
        if message:
            self._notice_job = self.after(max(5000, 60 * len(message)), self._clear_notice)
        self._sync()

    def _clear_notice(self) -> None:
        self._notice_job, self._notice = None, ""
        self._sync()

    def _set_level(self, level: str) -> None:
        self.level = level
        self._sync()

    def _pick_color(self, color: str | None) -> None:
        if color is None:
            chosen = colorchooser.askcolor(color=self.color, parent=self, title="Choose a colour")[1]
            if not chosen:
                return
            color = chosen.upper()
        self.color = color
        self._draw_swatches()

    def _toggle_marker(self) -> None:
        self.show_marker = not self.show_marker
        self._sync()
        self._render()

    def _sync(self) -> None:
        for tool, button in self.tool_buttons.items():
            button.configure(style="accent" if tool == self.tool else "glass")
        for level, button in self.level_buttons.items():
            button.configure(style="accent" if level == self.level else "glass")
        hint = (self._ocr_note or HINTS["ocr"]) if self.tool == "ocr" else HINTS[self.tool]
        if self.tool == "pin":
            hint = f"Click to place pin {self._next_pin()} · drag to adjust"
        if self._redact_pending:
            hint = "Looking for private data…"
        self.stage.itemconfigure(self._hint, text=self._notice or hint)
        self.redact_button.configure(text="Scanning…" if self._redact_pending else "Auto-redact",
                                     enabled=not self._redact_pending)
        self.undo_button.configure(enabled=bool(self.ops))
        self.redo_button.configure(enabled=bool(self.redo))
        if self.step.keys:
            self.marker_button.configure(text="Keyboard step", enabled=False)
        else:
            self.marker_button.configure(
                text=f"Click circle: {'On' if self.show_marker else 'Off'}", enabled=True)
        self.restore_button.configure(enabled=bool(self.step.original_path) and not self._restored)

    def _changed(self) -> bool:
        return bool(self.ops) or self._restored or self.show_marker != self.step.marker

    def _crop_rect(self, op: Op | None = None) -> tuple[int, int, int, int] | None:
        if op is None:
            op = next((o for o in reversed(self.ops) if o.kind == "crop"), None)
        if op is None:
            return None
        (x0, y0), (x1, y1) = op.points[0], op.points[-1]
        width, height = self.base.size
        return (max(0, round(min(x0, x1))), max(0, round(min(y0, y1))),
                min(width, round(max(x0, x1))), min(height, round(max(y0, y1))))

    # Drawing the view -----------------------------------------------------

    def _fit(self) -> None:
        left, top, right, bottom = self._area
        iw, ih = self.base.size
        self.ds = min((right - left) / iw, (bottom - top) / ih, 1.0)
        self.ox = left + ((right - left) - round(iw * self.ds)) // 2
        self.oy = top + ((bottom - top) - round(ih * self.ds)) // 2
        self.stage.coords(self._image_item, self.ox, self.oy)

    def _refresh(self) -> None:
        """Rescale the finished picture, then draw the view."""
        iw, ih = self.composite.size
        size = (max(1, round(iw * self.ds)), max(1, round(ih * self.ds)))
        self._disp = (self.composite.resize(size, Image.BILINEAR, reducing_gap=2.0)
                      if size != (iw, ih) else self.composite.copy())
        self._render()

    def _render(self, live: Op | None = None) -> None:
        if self._disp is None:
            return
        view = self._disp.copy()
        if live is not None and live.kind == "loupe":
            self._preview_loupe(view, live)
        elif live is not None and live.kind not in ("crop",):
            paint(view, scaled(live, self.ds))
        crop = self._crop_rect(live if live is not None and live.kind == "crop" else None)
        draw = ImageDraw.Draw(view)
        if crop:
            left, top, right, bottom = (round(v * self.ds) for v in crop)
            dim = Image.blend(view, Image.new("RGB", view.size, (6, 8, 22)), 0.62)
            if right > left and bottom > top:
                dim.paste(view.crop((left, top, right, bottom)), (left, top))
            view = dim
            draw = ImageDraw.Draw(view)
            if right - left >= 2 and bottom - top >= 2:
                draw.rectangle((left, top, right - 1, bottom - 1), outline="#FFFFFF", width=2)
        if self._ocr_hover and self.tool == "ocr":
            left, top, right, bottom = (round(v * self.ds) for v in self._ocr_hover)
            draw.rectangle((left, top, right, bottom), outline=glass.THREAD, width=2)
        if self.show_marker:
            x, y, r = self.bx * self.ds, self.by * self.ds, 14
            draw.ellipse((x - r, y - r, x + r, y + r), outline=glass.CLICK, width=3)
            draw.ellipse((x - 3, y - 3, x + 3, y + 3), fill=glass.CLICK)
        self._photo = ImageTk.PhotoImage(view, master=self)
        self.stage.itemconfigure(self._image_item, image=self._photo)

    def _preview_loupe(self, view: Image.Image, op: Op) -> None:
        """Draw the lens from the full-resolution picture so the preview is as sharp as the result."""
        (cx, cy), (ex_, ey_) = op.points[0], op.points[-1]
        radius = math.hypot(ex_ - cx, ey_ - cy)
        reach = math.ceil(radius + max(1.5, op.width) + radius * 0.14 + 6) + 1
        box = (max(0, math.floor(cx) - reach), max(0, math.floor(cy) - reach),
               min(self.composite.width, math.ceil(cx) + reach), min(self.composite.height, math.ceil(cy) + reach))
        if box[2] <= box[0] or box[3] <= box[1]:
            return
        patch = self.composite.crop(box)
        paint(patch, replace(op, points=[(x - box[0], y - box[1]) for x, y in op.points]))
        size = (max(1, round(patch.width * self.ds)), max(1, round(patch.height * self.ds)))
        view.paste(patch.resize(size, Image.BILINEAR), (round(box[0] * self.ds), round(box[1] * self.ds)))

    # Mouse ----------------------------------------------------------------

    def _point(self, event, clamp: bool = True) -> tuple[float, float]:
        x, y = (event.x - self.ox) / self.ds, (event.y - self.oy) / self.ds
        if clamp:
            x, y = min(max(x, 0), self.base.width), min(max(y, 0), self.base.height)
        return x, y

    def _inside(self, event) -> bool:
        x, y = self._point(event, clamp=False)
        return 0 <= x <= self.base.width and 0 <= y <= self.base.height

    def _hover(self, event) -> None:
        self.stage.configure(cursor="crosshair" if self._inside(event) else "")
        if self.tool == "ocr":
            target = self._ocr_target(event)
            if target != self._ocr_hover:
                self._ocr_hover = target
                self._render()

    def _press(self, event) -> None:
        self._commit_text()
        if not self._inside(event):
            return
        point = self._point(event)
        if self.tool == "text":
            self._start_text(point)
            return
        if self.tool == "ocr" and (target := self._ocr_target(event)):
            self._blur_box(target)
            return
        width = LEVELS[self.level] * self.unit
        if self.tool == "pin":  # the badge follows the pointer until the button is released
            radius = (PIN_RADIUS[0] + PIN_RADIUS[1] * LEVELS[self.level]) * self.unit
            self._drawing = Op("pin", [point], self.color, radius, text=str(self._next_pin()))
            self._render(self._drawing)
            return
        if self.tool == "loupe":  # press = centre of the lens, drag = how far the rim is
            self._drawing = Op("loupe", [point, point], self.color, max(2.0, width * 0.75))
            return
        kind = "hide" if self.tool == "ocr" else self.tool  # off any word, Smart blur is a plain blur drag
        if kind == "marker":
            op = Op(kind, [point], self.color, width * 3.4, alpha=105)
        elif kind == "hide":
            op = Op(kind, [point, point], width=max(6.0, 9 * self.unit))
        elif kind in ("pen",):
            op = Op(kind, [point], self.color, width)
        else:
            op = Op(kind, [point, point], self.color, width)
        self._drawing = op

    def _motion(self, event) -> None:
        op = self._drawing
        if op is None:
            return
        x, y = self._point(event)
        if op.kind == "pin":
            op.points[0] = (x, y)
        elif op.kind in ("pen", "marker"):
            last = op.points[-1]
            if math.hypot(x - last[0], y - last[1]) * self.ds >= 1.5:
                op.points.append((x, y))
        else:
            x0, y0 = op.points[0]
            if event.state & 0x1:  # Shift
                if op.kind in ("line", "arrow"):
                    angle = round(math.atan2(y - y0, x - x0) / (math.pi / 4)) * (math.pi / 4)
                    length = math.hypot(x - x0, y - y0)
                    x, y = x0 + length * math.cos(angle), y0 + length * math.sin(angle)
                elif op.kind in ("box", "hide", "crop"):
                    side = max(abs(x - x0), abs(y - y0))
                    x, y = x0 + math.copysign(side, x - x0), y0 + math.copysign(side, y - y0)
            op.points[1:] = [(min(max(x, 0), self.base.width), min(max(y, 0), self.base.height))]
        now = time.monotonic()
        if now - self._last_draw >= 0.02:
            self._last_draw = now
            self._render(op)

    def _release(self, event) -> None:
        op, self._drawing = self._drawing, None
        if op is None:
            return
        (x0, y0), (x1, y1) = op.points[0], op.points[-1]
        reach = math.hypot(x1 - x0, y1 - y0) if len(op.points) > 1 else 0
        if op.kind in ("pen", "marker"):
            if len(op.points) == 1:
                op.points.append(op.points[0])  # a click makes a dot
        elif op.kind == "crop":
            if min(abs(x1 - x0), abs(y1 - y0)) < MIN_CROP:
                self._render()
                return
        elif op.kind in ("box", "hide"):
            if min(abs(x1 - x0), abs(y1 - y0)) < 4:
                self._render()
                return
        elif op.kind == "pin":
            pass  # a click is the whole gesture
        elif op.kind == "loupe":
            if reach * self.ds < 6:  # a click, not a drag: the usual size for this level
                reach = LOUPE_RADIUS[self.level] * self.unit
            reach = max(reach, LOUPE_MIN * self.unit)
            angle = math.atan2(y1 - y0, x1 - x0) if (x1, y1) != (x0, y0) else 0.0
            op.points = [(x0, y0), (x0 + reach * math.cos(angle), y0 + reach * math.sin(angle))]
        elif reach < 4:
            self._render()
            return
        self._commit(op)

    # Text -----------------------------------------------------------------

    def _start_text(self, point) -> None:
        size = 3.2 * LEVELS[self.level] * self.unit + 8 * self.unit
        dark = _dark(self.color)
        entry = tk.Entry(self.stage, font=("Segoe UI", -max(11, round(size * self.ds)), "bold"),
                         fg=self.color, insertbackground=self.color, width=20, relief="flat", bd=3,
                         bg="#F3F4FB" if dark else "#161A2E", highlightthickness=0)
        self._entry, self._entry_at = entry, (point, size, self.color)
        self.stage.create_window(self.ox + point[0] * self.ds, self.oy + point[1] * self.ds,
                                 anchor="nw", window=entry, tags="entry")
        entry.bind("<Return>", lambda e: self._commit_text())
        entry.bind("<Escape>", lambda e: (self._drop_text(), "break")[1])
        entry.focus_set()

    def _drop_text(self) -> None:
        if self._entry is not None:
            self._entry.destroy()
            self._entry = None
        self.stage.delete("entry")

    def _commit_text(self) -> None:
        if self._entry is None:
            return
        text, (point, size, color) = self._entry.get().strip(), self._entry_at
        self._drop_text()
        if text:
            self._commit(Op("text", [point], color, text=text, size=size))

    # History --------------------------------------------------------------

    def _next_pin(self) -> int:
        """The number of the next pin: one more than the pins in the edit list, so undo and redo keep them in step."""
        return 1 + sum(1 for op in self.ops if op.kind == "pin")

    def _commit(self, op: Op) -> None:
        self._commit_many([op])

    def _commit_many(self, ops: list[Op]) -> None:
        """Add edits (one undo step each) with a single redraw."""
        self.ops.extend(ops)
        self.redo.clear()
        if any(op.kind in OVERLAYS for op in self.ops):
            self._rebuild()  # magnifiers and pins must end up on top, whatever the order of the edits
            return
        for op in ops:
            if op.kind != "crop":
                paint(self.composite, op)
        if all(op.kind == "crop" for op in ops):
            self._render()  # a crop only changes the frame drawn over the picture
        else:
            self._refresh()
        self._sync()

    def _rebuild(self) -> None:
        self.composite = render(self.base, self.ops)
        self._refresh()
        self._sync()

    def undo(self) -> None:
        if self._entry is None and self.ops:
            self.redo.append(self.ops.pop())
            self._rebuild()

    def redo_op(self) -> None:
        if self._entry is None and self.redo:
            self.ops.append(self.redo.pop())
            self._rebuild()

    def _restore(self) -> None:
        if not self.step.original_path or self._restored:
            return
        path, self.bx, self.by = self.origin
        with Image.open(path) as source:
            self.base = source.convert("RGB")
        self.composite = self.base.copy()
        self.ops.clear()
        self.redo.clear()
        self._restored = True
        self._words, self._ocr_base, self._ocr_hover, self._ocr_note = [], None, None, ""
        self._ocr_error = None
        if self.tool == "ocr":
            self._start_ocr()
        self._unit()
        self._fit()
        self._refresh()
        self._sync()

    # Finishing ------------------------------------------------------------

    def _finish(self, changed: bool) -> None:
        for job in (self._ocr_job, self._notice_job):
            if job:
                self.after_cancel(job)
        self.destroy()
        self.on_done(changed)

    def _cancel(self) -> None:
        if self._entry is not None:
            self._drop_text()
            return
        if self._changed() and not messagebox.askyesno(
                "Discard edits?", "Close without applying your edits?", parent=self):
            return
        self._finish(False)

    def _apply(self) -> None:
        self._commit_text()
        step, crop = self.step, self._crop_rect()
        painted = any(op.kind != "crop" for op in self.ops)
        marker_changed = self.show_marker != step.marker
        step.marker = self.show_marker
        if not painted and not crop:
            if self._restored:  # back to the untouched capture
                step.image_path, step.x, step.y = self.origin
                step.original_path, step.original_x, step.original_y = None, 0, 0
                step.width, step.height = self.base.size
            self._finish(self._restored or marker_changed)
            return
        image, x, y = self.composite, self.bx, self.by
        if crop:
            image, x, y = image.crop(crop), x - crop[0], y - crop[1]
        path = self.folder / f"edit-{uuid.uuid4().hex[:8]}.png"
        try:
            image.save(path, compress_level=3)
        except OSError as error:
            messagebox.showerror("Could not save", str(error), parent=self)
            return
        step.original_path, step.original_x, step.original_y = self.origin
        step.image_path, step.x, step.y = path, x, y
        step.width, step.height = image.size
        self._finish(True)


def _dark(color: str) -> bool:
    red, green, blue = ImageColor.getrgb(color)
    return 0.299 * red + 0.587 * green + 0.114 * blue < 120
