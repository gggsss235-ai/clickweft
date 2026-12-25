"""Glass look rendered with Pillow: aurora wallpaper, frosted panes and highlights.

Nothing here touches Tk, so the editor, the floating bar and the PNG exporter all
share exactly the same material.
"""

from __future__ import annotations

from functools import lru_cache

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter

BASE = "#0B0E1C"
TEXT, MUTED = "#F7F8FF", "#C3CBEA"
ACCENT, CLICK, THREAD, WARN = "#7C8CFF", "#FF5C7A", "#35E0C1", "#FFC857"

# Soft light sources of the wallpaper: (x, y, radius) as fractions of one tile.
_BLOBS = (
    (0.10, 0.12, 0.34, "#4B53E8"),
    (0.92, 0.05, 0.30, "#9A3FC4"),
    (0.74, 0.92, 0.36, "#0FA98F"),
    (0.22, 0.96, 0.24, "#C2386A"),
    (0.52, 0.45, 0.22, "#2A58B8"),
)
_TILE_RATIO = 0.7  # tall sheets repeat the lights every 0.7 widths


def rgba(color: str, alpha: int) -> tuple[int, int, int, int]:
    value = color.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16), alpha


def aurora(width: int, height: int) -> Image.Image:
    """Dark wallpaper with coloured lights. Rendered tiny, then scaled up."""
    small_w = max(16, min(240, width // 4))
    small_h = max(4, round(small_w * height / width))
    tile = min(small_h, round(small_w * _TILE_RATIO)) if small_h > small_w else small_h
    image = Image.new("RGB", (small_w, small_h), BASE)
    layer = Image.new("RGB", image.size, BASE)
    draw = ImageDraw.Draw(layer)
    for top in range(0, small_h, max(1, tile)):
        for x, y, radius, color in _BLOBS:
            cx, cy, r = x * small_w, top + y * tile, radius * max(small_w, tile) * 0.8
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=color)
    layer = layer.filter(ImageFilter.GaussianBlur(small_w * 0.13))
    image = Image.blend(image, layer, 0.82)
    return image.resize((width, height), Image.BICUBIC)


@lru_cache(maxsize=64)
def rounded_mask(width: int, height: int, radius: int) -> Image.Image:
    """Anti-aliased rounded rectangle. Treat the cached result as read-only."""
    factor = 3
    mask = Image.new("L", (width * factor, height * factor), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, width * factor - 1, height * factor - 1), radius * factor, fill=255)
    return mask.resize((width, height), Image.LANCZOS)


def _fade(width: int, height: int, top: int, bottom: int) -> Image.Image:
    """Vertical alpha gradient from ``top`` to ``bottom``."""
    ramp = Image.linear_gradient("L").resize((width, height))
    return ramp.point(lambda v: round(top + (bottom - top) * v / 255))


def sheet(width: int, height: int, radius: int, fill: tuple[int, int, int, int],
          border: int = 90, sheen: int = 34, edge: int = 1) -> Image.Image:
    """A translucent RGBA slab of glass: tint, top sheen and a lit rim."""
    width, height = max(1, width), max(1, height)
    radius = max(0, min(radius, width // 2, height // 2))
    mask = rounded_mask(width, height, radius)
    slab = Image.new("RGBA", (width, height), fill[:3] + (0,))
    slab.putalpha(mask.point(lambda v: v * fill[3] // 255))

    def light(alpha: Image.Image) -> None:
        layer = Image.new("RGBA", slab.size, (255, 255, 255, 0))
        layer.putalpha(alpha)
        slab.alpha_composite(layer)

    if sheen:
        gloss = Image.new("L", slab.size, 0)
        half = max(1, height // 2)
        gloss.paste(_fade(width, half, sheen, 0), (0, 0))
        light(ImageChops.multiply(gloss, mask))
    if border and width > 2 * edge and height > 2 * edge:
        inner = Image.new("L", slab.size, 0)
        inner.paste(rounded_mask(width - 2 * edge, height - 2 * edge, max(0, radius - edge)),
                    (edge, edge))
        rim = ImageChops.subtract(mask, inner)
        # Bright on top, faint in the middle, a small bounce of light at the bottom.
        glow = Image.new("L", slab.size, 0)
        upper = max(1, height * 2 // 3)
        glow.paste(_fade(width, upper, border, border // 5), (0, 0))
        glow.paste(_fade(width, max(1, height - upper), border // 5, border // 2), (0, upper))
        light(ImageChops.multiply(rim, glow))
    return slab


def pane(base: Image.Image, box: tuple[int, int, int, int], radius: int,
         tint: tuple[int, int, int, int] = (255, 255, 255, 16), border: int = 95,
         blur: int = 14, shadow: bool = True) -> None:
    """Paint a frosted pane onto ``base`` (RGB, modified in place)."""
    left, top, right, bottom = box
    width, height = right - left, bottom - top
    if width < 4 or height < 4:
        return
    radius = max(0, min(radius, width // 2, height // 2))
    if shadow:
        pad, drop = blur * 2, max(2, blur // 2)
        area = (left - pad, top - pad + drop, right + pad, bottom + pad + drop)
        cast = Image.new("L", (width + 2 * pad, height + 2 * pad), 0)
        cast.paste(rounded_mask(width, height, radius).point(lambda v: v * 120 // 255), (pad, pad))
        cast = cast.filter(ImageFilter.GaussianBlur(blur))
        under = base.crop(area)
        under.paste((0, 0, 0), (0, 0), cast)
        base.paste(under, area[:2])
    behind = base.crop(box).filter(ImageFilter.GaussianBlur(blur))
    behind = ImageEnhance.Color(behind).enhance(1.25).convert("RGBA")
    behind.alpha_composite(sheet(width, height, radius, tint, border, sheen=22))
    base.paste(behind.convert("RGB"), (left, top), rounded_mask(width, height, radius))


def frost(behind: Image.Image, radius: int) -> Image.Image:
    """Turn a capture of what lies behind a window into frosted glass."""
    width, height = behind.size
    small = behind.convert("RGB").resize((max(1, width // 4), max(1, height // 4)), Image.BILINEAR)
    small = small.filter(ImageFilter.GaussianBlur(3.2))
    small = ImageEnhance.Color(small).enhance(1.7)
    # The dark tint keeps white text readable even over a white page.
    small = Image.blend(small, Image.new("RGB", small.size, BASE), 0.58)
    glass = small.resize((width, height), Image.BILINEAR).convert("RGBA")
    glass.alpha_composite(sheet(width, height, radius, (124, 140, 255, 14), border=140, sheen=36))
    return glass.convert("RGB")


def still_frost(width: int, height: int, radius: int) -> Image.Image:
    """Glass over the wallpaper, used when the screen behind cannot be sampled."""
    wall = aurora(width, height * 4).crop((0, height, width, height * 2))
    glass = wall.convert("RGBA")
    glass.alpha_composite(sheet(width, height, radius, (255, 255, 255, 20), border=150, sheen=40))
    return glass.convert("RGB")
