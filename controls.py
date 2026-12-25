"""Glass controls drawn directly on a Tk canvas, so they stay truly translucent."""

from __future__ import annotations

import itertools
import tkinter as tk
from typing import Callable

from PIL import Image, ImageTk

import glass

# style name: (tint colour, tint alpha, rim brightness)
STYLES = {
    "glass": ("#FFFFFF", 28, 100),
    "ghost": ("#FFFFFF", 0, 0),
    "accent": (glass.ACCENT, 175, 150),
    "record": (glass.CLICK, 185, 150),
    "danger": (glass.CLICK, 85, 110),
}
_ids = itertools.count()


def font(pixels: float, bold: bool = False) -> tuple:
    """A canvas font with an exact pixel size (negative sizes mean pixels in Tk)."""
    return ("Segoe UI", -max(7, round(pixels)), "bold" if bold else "normal")


def sample_color(image: Image.Image, box: tuple[int, int, int, int]) -> str:
    """Average colour of a region, for native widgets that cannot be translucent."""
    red, green, blue = image.crop(box).resize((1, 1), Image.BOX).getpixel((0, 0))[:3]
    return f"#{red:02x}{green:02x}{blue:02x}"


class GlassButton:
    """A rounded translucent button made of two canvas items."""

    def __init__(self, canvas: tk.Canvas, text: str, command: Callable[[], None],
                 style: str = "glass"):
        self.canvas, self.command = canvas, command
        self.text, self.style, self.enabled = text, style, True
        self.tag = f"button{next(_ids)}"
        self._box = (0, 0, 1, 1)
        self._scale = 1.0
        self._radius: float | None = None
        self._hover = self._down = False
        self._cache: dict[tuple, ImageTk.PhotoImage] = {}
        self._image = canvas.create_image(0, 0, anchor="nw", tags=self.tag)
        self._label = canvas.create_text(0, 0, tags=self.tag)
        for sequence, handler in (("<Enter>", self._enter), ("<Leave>", self._leave),
                                  ("<ButtonPress-1>", self._press),
                                  ("<ButtonRelease-1>", self._release)):
            canvas.tag_bind(self.tag, sequence, handler)

    def place(self, x: float, y: float, width: float, height: float,
              scale: float, radius: float | None = None) -> None:
        """Position in logical units; ``scale`` converts them to pixels."""
        left, top = round(x * scale), round(y * scale)
        self._box = (left, top, left + round(width * scale), top + round(height * scale))
        self._scale, self._radius = scale, radius
        self._draw()

    def configure(self, text: str | None = None, style: str | None = None,
                  enabled: bool | None = None) -> None:
        self.text = self.text if text is None else text
        self.style = style or self.style
        self.enabled = self.enabled if enabled is None else enabled
        self._draw()

    def invoke(self) -> None:
        if self.enabled:
            self.command()

    def raise_(self) -> None:
        self.canvas.tag_raise(self.tag)

    def contains(self, x: float, y: float) -> bool:
        """Whether canvas coordinates fall inside the button."""
        left, top, right, bottom = self._box
        return left <= x <= right and top <= y <= bottom

    @property
    def box(self) -> tuple[int, int, int, int]:
        return self._box

    def _draw(self) -> None:
        left, top, right, bottom = self._box
        width, height = right - left, bottom - top
        if width < 4:
            return
        color, alpha, rim = STYLES[self.style]
        if not self.enabled:
            color, alpha, rim = "#FFFFFF", 12, 40
        elif self._down:
            alpha, rim = min(255, alpha + 70), 180
        elif self._hover:
            alpha, rim = min(255, alpha + 38), max(rim, 110) + 30
        radius = round((self._radius * self._scale) if self._radius is not None else height / 2)
        key = (width, height, radius, color, alpha, rim)
        if key not in self._cache:
            slab = glass.sheet(width, height, radius, glass.rgba(color, alpha), min(255, rim),
                               sheen=30 if alpha else 0, edge=max(1, round(self._scale)))
            self._cache[key] = ImageTk.PhotoImage(slab, master=self.canvas)
        self.canvas.itemconfigure(self._image, image=self._cache[key])
        self.canvas.coords(self._image, left, top)
        self.canvas.coords(self._label, (left + right) / 2, (top + bottom) / 2)
        self.canvas.itemconfigure(
            self._label, text=self.text, font=font(13 * self._scale, True),
            fill=glass.TEXT if self.enabled else "#7F87A8")

    def _enter(self, _event) -> None:
        self._hover = True
        if self.enabled:
            self.canvas.configure(cursor="hand2")
        self._draw()

    def _leave(self, _event) -> None:
        self._hover = False
        self.canvas.configure(cursor="")
        self._draw()

    def _press(self, _event) -> None:
        self._down = self.enabled
        self._draw()

    def _release(self, event) -> None:
        was_down, self._down = self._down, False
        self._draw()
        x, y = self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)
        left, top, right, bottom = self._box
        if was_down and left <= x <= right and top <= y <= bottom:
            # Run after this binding returns: the command may destroy the canvas.
            self.canvas.after(1, self.invoke)


class GlassMenu:
    """A drop-down list of glass buttons that floats above a canvas and its child widgets.

    It lives in its own small canvas (a widget), because widgets embedded in the parent
    canvas would otherwise be drawn over anything painted on the parent itself. A click
    anywhere else, or Escape, closes it. A click on the owning button is left to the
    button, so that button can close the menu as well as open it.
    """

    WIDTH, ROW, GAP, PAD, RADIUS = 232, 36, 4, 8, 16  # logical units

    def __init__(self, parent: tk.Canvas, owner: GlassButton,
                 entries: list[tuple[str, Callable[[], None]]]):
        self.parent, self.owner = parent, owner
        self.canvas = tk.Canvas(parent, highlightthickness=0, bd=0, bg=glass.BASE)
        self._background = self.canvas.create_image(0, 0, anchor="nw")
        self._photo: ImageTk.PhotoImage | None = None
        self.buttons = [GlassButton(self.canvas, label, lambda run=run: self._pick(run), "ghost")
                        for label, run in entries]
        self.visible = False
        top = parent.winfo_toplevel()
        top.bind("<ButtonPress-1>", self._click_away, add="+")
        top.bind("<Escape>", lambda _event: self.hide(), add="+")

    def toggle(self, scale: float, wall: Image.Image | None = None) -> None:
        self.hide() if self.visible else self.show(scale, wall)

    def show(self, scale: float, wall: Image.Image | None = None) -> None:
        """Open below the owner, right-aligned with it. ``wall`` tints the rounded corners."""
        count = len(self.buttons)
        width = round(self.WIDTH * scale)
        height = round((2 * self.PAD + count * self.ROW + (count - 1) * self.GAP) * scale)
        left, _, right, bottom = self.owner.box
        x = max(0, right - width)
        y = bottom + round(6 * scale)
        behind = Image.new("RGBA", (width, height), glass.BASE)
        if wall is not None:
            region = (x, y, min(wall.width, x + width), min(wall.height, y + height))
            if region[2] > region[0] and region[3] > region[1]:
                behind = Image.new("RGBA", (width, height), sample_color(wall, region))
        slab = glass.sheet(width, height, round(self.RADIUS * scale), (14, 18, 46, 246),
                           border=150, sheen=16, edge=max(1, round(scale)))
        behind.alpha_composite(slab)
        self._photo = ImageTk.PhotoImage(behind, master=self.canvas)
        self.canvas.itemconfigure(self._background, image=self._photo)
        self.canvas.configure(width=width, height=height)
        for index, button in enumerate(self.buttons):
            button.place(self.PAD, self.PAD + index * (self.ROW + self.GAP),
                         self.WIDTH - 2 * self.PAD, self.ROW, scale, radius=10)
        self.canvas.place(x=x, y=y, width=width, height=height)
        self.canvas.tk.call("raise", str(self.canvas))  # Canvas.lift would raise items instead
        self.visible = True

    def hide(self) -> None:
        if self.visible:
            self.canvas.place_forget()
            self.visible = False

    def _pick(self, run: Callable[[], None]) -> None:
        self.hide()
        run()

    def _click_away(self, event) -> None:
        if not self.visible or event.widget is self.canvas:
            return
        if event.widget is self.owner.canvas and self.owner.contains(
                self.owner.canvas.canvasx(event.x), self.owner.canvas.canvasy(event.y)):
            return
        self.hide()
