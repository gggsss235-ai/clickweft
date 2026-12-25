"""Flowchart layout and the export formats.

PNG flowchart, draw.io (diagrams.net) XML, Markdown, PDF guide and an interactive
single-file HTML guide. Every ``export_*`` function takes
``(steps, path, columns=..., title=...)`` so the editor can run any of them the same way.
"""

from __future__ import annotations

import base64
import html
import io
import json
import math
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from PIL import Image, ImageDraw, ImageFont, features

import glass
import keys
from recorder import Step

# Card geometry in logical units, shared by the editor and both exporters.
CARD_W, IMAGE_H, HEADER_H, PADDING = 560, 340, 96, 20
IMAGE_W = CARD_W - 2 * PADDING
CARD_H = HEADER_H + IMAGE_H + PADDING
GAP_X, GAP_Y, MARGIN, TITLE_H = 100, 100, 60, 80
MAX_PIXELS = 120_000_000  # keeps very long journeys within memory limits

BACKGROUND, TEXT, MUTED = glass.BASE, glass.TEXT, glass.MUTED
ACCENT, CLICK, THREAD = glass.ACCENT, glass.CLICK, glass.THREAD


# Layout -----------------------------------------------------------------------

def layout(count: int, columns: int) -> list[tuple[int, int]]:
    """Top-left corner of each card, in a snake pattern so arrows stay short."""
    columns = max(1, columns)
    positions = []
    for index in range(count):
        row, column = divmod(index, columns)
        if row % 2:
            column = columns - 1 - column
        positions.append((MARGIN + column * (CARD_W + GAP_X),
                          MARGIN + TITLE_H + row * (CARD_H + GAP_Y)))
    return positions


def canvas_size(count: int, columns: int) -> tuple[int, int]:
    columns = max(1, columns)
    used = max(1, min(count, columns))
    rows = max(1, math.ceil(count / columns))
    return (2 * MARGIN + used * CARD_W + (used - 1) * GAP_X,
            2 * MARGIN + TITLE_H + rows * CARD_H + (rows - 1) * GAP_Y)


def connector(start: tuple[int, int], end: tuple[int, int]):
    """Arrow between two neighbouring cards: (from_point, to_point, direction)."""
    (ax, ay), (bx, by) = start, end
    if ay == by:
        middle = ay + CARD_H // 2
        if bx > ax:
            return (ax + CARD_W, middle), (bx, middle), "right"
        return (ax, middle), (bx + CARD_W, middle), "left"
    return (ax + CARD_W // 2, ay + CARD_H), (bx + CARD_W // 2, by), "down"


def fit(width: int, height: int, box_w: float, box_h: float) -> tuple[float, int, int]:
    """Scale an image into a box without enlarging it."""
    scale = min(box_w / width, box_h / height, 1.0)
    return scale, max(1, round(width * scale)), max(1, round(height * scale))


# Drawing helpers ----------------------------------------------------------------

def draw_marker(image: Image.Image, x: float, y: float, radius: float) -> Image.Image:
    """Return a copy of the image with a translucent click circle at x, y."""
    factor = 4  # draw large, then shrink, for smooth edges
    size = int(radius * 2 + 8)
    patch = Image.new("RGBA", (size * factor, size * factor))
    draw = ImageDraw.Draw(patch)
    centre, r = size * factor / 2, radius * factor
    draw.ellipse((centre - r, centre - r, centre + r, centre + r),
                 fill=(255, 92, 122, 65), outline=(255, 92, 122, 255),
                 width=max(factor, int(r * 0.14)))
    dot = r * 0.2
    draw.ellipse((centre - dot, centre - dot, centre + dot, centre + dot),
                 fill=(255, 92, 122, 255), outline=(255, 255, 255, 255), width=factor)
    patch = patch.resize((size, size), Image.LANCZOS)
    layer = Image.new("RGBA", image.size)
    layer.paste(patch, (round(x - size / 2), round(y - size / 2)))
    return Image.alpha_composite(image.convert("RGBA"), layer).convert("RGB")


def draw_keys(image: Image.Image, label: str, height: float) -> Image.Image:
    """Return a copy of the image with keycaps for a shortcut near the bottom edge."""
    factor = 3  # draw large, then shrink, for smooth edges
    pieces = keys.parts(label)
    if not pieces:
        return image
    probe = ImageDraw.Draw(Image.new("L", (1, 1)))

    def measure(h: float):
        font, plus = load_font(round(h * 0.5 * factor), True), load_font(round(h * 0.42 * factor), True)
        pad, gap = h * 0.42 * factor, h * 0.16 * factor
        caps = [max(h * factor, probe.textlength(piece, font=font) + 2 * pad) for piece in pieces]
        joint = probe.textlength("+", font=plus)
        return font, plus, caps, joint, gap, sum(caps) + (len(caps) - 1) * (joint + 2 * gap)

    h = max(14.0, height)
    for _ in range(2):  # shrink to fit narrow images; a second pass corrects the rounding
        font, plus, caps, joint, gap, total = measure(h)
        limit = image.width * 0.94 * factor
        if total > limit:
            h = max(8.0, h * limit / total)
    font, plus, caps, joint, gap, total = measure(h)
    cap_h, lift = round(h * factor), round(h * 0.09 * factor)
    patch = Image.new("RGBA", (round(total) + 2, cap_h + lift + 2))
    draw = ImageDraw.Draw(patch)
    cursor = 1.0
    for index, (piece, width) in enumerate(zip(pieces, caps)):
        box = (cursor, 1, cursor + width, 1 + cap_h)
        radius = cap_h * 0.24
        draw.rounded_rectangle((box[0], box[1] + lift, box[2], box[3] + lift), radius,
                               fill=(0, 0, 0, 110))  # the key's edge, seen from above
        draw.rounded_rectangle(box, radius, fill=(248, 249, 252, 255), outline=(172, 182, 200, 255),
                               width=max(factor, round(cap_h * 0.03)))
        draw.text(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), piece, font=font,
                  fill=(28, 34, 50, 255), anchor="mm")
        cursor += width
        if index < len(pieces) - 1:
            draw.text((cursor + gap + joint / 2, (box[1] + box[3]) / 2), "+", font=plus,
                      fill=(255, 255, 255, 235), anchor="mm", stroke_width=factor,
                      stroke_fill=(20, 24, 38, 200))
            cursor += joint + 2 * gap
    size = (max(1, round(patch.width / factor)), max(1, round(patch.height / factor)))
    patch = patch.resize(size, Image.LANCZOS)
    layer = Image.new("RGBA", image.size)
    layer.paste(patch, (round((image.width - size[0]) / 2),
                        round(image.height - size[1] - max(6, image.height * 0.045))))
    return Image.alpha_composite(image.convert("RGBA"), layer).convert("RGB")


def shows_click(step: Step) -> bool:
    """False when the marker is switched off or was cropped out of the image."""
    return step.marker and not step.keys and 0 <= step.x < step.width and 0 <= step.y < step.height


def thumbnail(step: Step, box_w: float, box_h: float, marker: bool = True) -> Image.Image:
    with Image.open(step.image_path) as source:
        scale, width, height = fit(source.width, source.height, box_w, box_h)
        image = source.convert("RGB").resize((width, height), Image.LANCZOS)
    if marker and shows_click(step):
        image = draw_marker(image, step.x * scale, step.y * scale, max(8, box_w * 0.032))
    if marker and step.keys:
        image = draw_keys(image, step.keys, max(14, image.width * 0.06))
    return image


@lru_cache(maxsize=32)
def load_font(size: int, bold: bool = False):
    names = (("segoeuib.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf") if bold
             else ("segoeui.ttf", "arial.ttf", "DejaVuSans.ttf"))
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def wrap_text(text: str, font, width: float, max_lines: int) -> list[str]:
    """Greedy word wrap; overflowing text ends with an ellipsis."""
    lines, current = [], ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if font.getlength(candidate) <= width:
            current = candidate
            continue
        if current:
            lines.append(current)
        current = word
        while font.getlength(current) > width and len(current) > 1:
            cut = len(current) - 1
            while cut > 1 and font.getlength(current[:cut]) > width:
                cut -= 1
            lines.append(current[:cut])
            current = current[cut:]
    if current:
        lines.append(current)
    if len(lines) > max_lines:
        last = lines[max_lines - 1]
        while last and font.getlength(last + "…") > width:
            last = last[:-1]
        lines = lines[:max_lines - 1] + [last + "…"]
    return lines


def step_details(step: Step) -> str:
    where = "Keyboard" if step.keys else f"X {step.x}, Y {step.y}"
    return f"{where}  ·  {step.width}×{step.height}  ·  {step.taken_at}"


# PNG export ---------------------------------------------------------------------

def render_flowchart(steps: list[Step], columns: int = 3, scale: float = 2.0,
                     title: str = "User Journey", max_pixels: int = MAX_PIXELS) -> Image.Image:
    """The stitched glass flowchart as an image (used by the PNG export and the clipboard)."""
    if not steps:
        raise ValueError("There are no steps to export.")
    width, height = canvas_size(len(steps), columns)
    scale = min(scale, math.sqrt(max_pixels / (width * height)))

    def s(value: float) -> int:
        return round(value * scale)

    sheet = glass.aurora(s(width), s(height))
    draw = ImageDraw.Draw(sheet)
    draw.text((s(MARGIN), s(MARGIN - 10)), title, font=load_font(s(34), True), fill=TEXT)
    positions = layout(len(steps), columns)

    for start, end in zip(positions, positions[1:]):
        (x1, y1), (x2, y2), direction = connector(start, end)
        dx, dy = {"right": (1, 0), "left": (-1, 0), "down": (0, 1)}[direction]
        base_x, base_y = x2 - dx * 22, y2 - dy * 22
        draw.line((s(x1), s(y1), s(base_x), s(base_y)), fill=THREAD, width=max(2, s(5)))
        draw.polygon([(s(x2), s(y2)),
                      (s(base_x - dy * 13), s(base_y + dx * 13)),
                      (s(base_x + dy * 13), s(base_y - dx * 13))], fill=THREAD)

    card = glass.sheet(s(CARD_W), s(CARD_H), s(24), (255, 255, 255, 24), border=120,
                       sheen=20, edge=max(1, s(1.5)))
    caption_font, detail_font, badge_font = load_font(s(21), True), load_font(s(15)), load_font(s(20), True)
    for number, (step, (x, y)) in enumerate(zip(steps, positions), start=1):
        sheet.paste(card, (s(x), s(y)), card)
        draw.ellipse((s(x + 20), s(y + 18), s(x + 64), s(y + 62)), fill=ACCENT)
        draw.text((s(x + 42), s(y + 40)), str(number), font=badge_font, fill="white", anchor="mm")
        lines = wrap_text(step.caption, caption_font, s(CARD_W - 100), 2)
        for line_number, line in enumerate(lines):
            draw.text((s(x + 80), s(y + 14 + line_number * 28)), line, font=caption_font, fill=TEXT)
        draw.text((s(x + 80), s(y + 72)), step_details(step), font=detail_font, fill=MUTED)
        image = thumbnail(step, s(IMAGE_W), s(IMAGE_H))
        sheet.paste(image, (s(x + PADDING) + (s(IMAGE_W) - image.width) // 2,
                            s(y + HEADER_H) + (s(IMAGE_H) - image.height) // 2),
                    glass.rounded_mask(image.width, image.height, s(10)))
    return sheet


def export_png(steps: list[Step], path: str | Path, columns: int = 3,
               scale: float = 2.0, title: str = "User Journey") -> Path:
    path = Path(path)
    render_flowchart(steps, columns, scale, title).save(path, "PNG", compress_level=6)
    return path


def render_step(step: Step, marker: bool = True, max_side: int | None = None) -> Image.Image:
    """One step's picture at full resolution with its click circle drawn in."""
    with Image.open(step.image_path) as source:
        image = source.convert("RGB")
    scale = min(1.0, max_side / max(image.size)) if max_side else 1.0
    x, y = step.x * scale, step.y * scale
    if scale < 1.0:
        image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))),
                             Image.LANCZOS)
    if marker and shows_click(step):
        image = draw_marker(image, x, y, max(10, image.width * 0.03))
    if marker and step.keys:
        image = draw_keys(image, step.keys, max(20, image.width * 0.04))
    return image


def _today() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _details(step: Step) -> str:
    """Window title and time, for the guides (the flowchart shows coordinates instead)."""
    return "  ·  ".join(part for part in (_one_line(step.window_title)[:80], step.taken_at) if part)


# Markdown export ----------------------------------------------------------------

def _md(text: str) -> str:
    return re.sub(r"([\\`*_\[\]<>])", r"\\\1", _one_line(text))


def export_markdown(steps: list[Step], path: str | Path, columns: int = 3,
                    title: str = "User Journey") -> Path:
    """Numbered steps in ``<name>.md``; the screenshots go to ``<name>_images/`` next to it."""
    if not steps:
        raise ValueError("There are no steps to export.")
    path = Path(path)
    folder = path.with_name(f"{path.stem}_images")
    folder.mkdir(exist_ok=True)
    for stale in folder.glob("step-*.png"):  # an earlier export with more steps
        stale.unlink()
    digits = max(2, len(str(len(steps))))
    count = f"{len(steps)} step{'s' if len(steps) != 1 else ''}"
    lines = [f"# {_md(title)}", "", f"*{count} · created with ClickWeft on {_today()}*", ""]
    for number, step in enumerate(steps, start=1):
        name = f"step-{number:0{digits}d}.png"
        render_step(step).save(folder / name, compress_level=6)
        caption = _md(step.caption) or f"Step {number}"
        link = f"{quote(folder.name)}/{name}"
        lines += [f"## {number}. {caption}", "", f"![Step {number}: {caption}]({link})", ""]
    path.write_text("\n".join(lines), encoding="utf-8", newline="\n")
    return path


# draw.io export -----------------------------------------------------------------

def _xml_safe(text: str) -> str:
    return re.sub(r"[^\x09\x0A\x0D\x20-퟿-�\U00010000-\U0010FFFF]", "", text)


def _label(text: str) -> str:
    return html.escape(_xml_safe(text))  # draw.io renders labels as HTML


def _embedded_image(step: Step, max_side: int) -> str:
    with Image.open(step.image_path) as source:
        image = source.convert("RGB")
    image.thumbnail((max_side, max_side), Image.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, "PNG", optimize=True)
    # draw.io style strings are ";" separated, so ";base64" is deliberately omitted.
    return "data:image/png," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _vertex(root, cell_id, parent, style, x, y, width, height, value=""):
    cell = ET.SubElement(root, "mxCell", id=cell_id, value=value, style=style,
                         vertex="1", parent=parent)
    ET.SubElement(cell, "mxGeometry", {"x": f"{x:g}", "y": f"{y:g}", "width": f"{width:g}",
                                       "height": f"{height:g}", "as": "geometry"})


def export_drawio(steps: list[Step], path: str | Path, columns: int = 3,
                  title: str = "User Journey", image_max_side: int = 1600) -> Path:
    """Each step is a movable group: card, badge, caption, screenshot and marker."""
    if not steps:
        raise ValueError("There are no steps to export.")
    width, height = canvas_size(len(steps), columns)
    mxfile = ET.Element("mxfile", host="ClickWeft", type="device")
    diagram = ET.SubElement(mxfile, "diagram", id="journey", name=_xml_safe(title))
    model = ET.SubElement(diagram, "mxGraphModel", grid="1", gridSize="10", guides="1",
                          connect="1", arrows="1", page="0", pageWidth=str(width),
                          pageHeight=str(height), background=BACKGROUND)
    root = ET.SubElement(model, "root")
    ET.SubElement(root, "mxCell", id="0")
    ET.SubElement(root, "mxCell", id="1", parent="0")

    text_style = "text;html=1;whiteSpace=wrap;overflow=hidden;align=left;verticalAlign=top;"
    _vertex(root, "title", "1", f"{text_style}fontSize=30;fontStyle=1;fontColor={TEXT};",
            MARGIN, MARGIN - 14, max(CARD_W, width - 2 * MARGIN), 50, _label(title))
    positions = layout(len(steps), columns)

    for number, (step, (x, y)) in enumerate(zip(steps, positions), start=1):
        card = f"step{number}"
        _vertex(root, card, "1",
                "rounded=1;arcSize=6;html=1;fillColor=#FFFFFF;fillOpacity=9;strokeColor=#FFFFFF;"
                "strokeOpacity=35;strokeWidth=2;shadow=1;container=1;collapsible=0;recursiveResize=0;",
                x, y, CARD_W, CARD_H)
        _vertex(root, f"{card}-badge", card,
                f"ellipse;html=1;fillColor={ACCENT};strokeColor=none;fontColor=#FFFFFF;"
                "fontSize=18;fontStyle=1;", 20, 18, 44, 44, str(number))
        _vertex(root, f"{card}-caption", card,
                f"{text_style}fontSize=18;fontStyle=1;fontColor={TEXT};",
                76, 14, CARD_W - 92, 56, _label(step.caption))
        _vertex(root, f"{card}-details", card, f"{text_style}fontSize=13;fontColor={MUTED};",
                76, 70, CARD_W - 92, 22, _label(step_details(step)))
        scale, image_w, image_h = fit(step.width, step.height, IMAGE_W, IMAGE_H)
        left = PADDING + (IMAGE_W - image_w) / 2
        top = HEADER_H + (IMAGE_H - image_h) / 2
        _vertex(root, f"{card}-image", card,
                "shape=image;html=1;imageAspect=0;aspect=fixed;"
                f"image={_embedded_image(step, image_max_side)};",
                left, top, image_w, image_h)
        if step.keys:  # a plain shape, so the shortcut stays editable in diagrams.net
            badge_w = min(image_w * 0.9, 28 + 11 * len(step.keys))
            _vertex(root, f"{card}-keys", card,
                    "rounded=1;arcSize=28;html=1;fillColor=#F8F9FC;strokeColor=#ACB6C8;"
                    "strokeWidth=2;fontColor=#1C2232;fontStyle=1;fontSize=15;",
                    left + (image_w - badge_w) / 2, top + image_h - 44, badge_w, 32,
                    _label(step.keys))
        radius = 18
        if shows_click(step):
            _vertex(root, f"{card}-click", card,
                    f"ellipse;html=1;fillColor={CLICK};fillOpacity=25;strokeColor={CLICK};strokeWidth=3;",
                    left + step.x * scale - radius, top + step.y * scale - radius,
                    2 * radius, 2 * radius)

    anchors = {"right": ((1, 0.5), (0, 0.5)), "left": ((0, 0.5), (1, 0.5)),
               "down": ((0.5, 1), (0.5, 0))}
    for number, (start, end) in enumerate(zip(positions, positions[1:]), start=1):
        (exit_x, exit_y), (entry_x, entry_y) = anchors[connector(start, end)[2]]
        edge = ET.SubElement(
            root, "mxCell", id=f"link{number}", parent="1", edge="1",
            source=f"step{number}", target=f"step{number + 1}",
            style=("edgeStyle=orthogonalEdgeStyle;rounded=1;html=1;endArrow=block;endFill=1;"
                   f"strokeWidth=4;strokeColor={THREAD};exitX={exit_x};exitY={exit_y};"
                   f"entryX={entry_x};entryY={entry_y};"))
        ET.SubElement(edge, "mxGeometry", {"relative": "1", "as": "geometry"})

    path = Path(path)
    ET.indent(mxfile)
    ET.ElementTree(mxfile).write(path, encoding="utf-8", xml_declaration=True)
    return path


# Word document ------------------------------------------------------------------

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_NAMESPACES = (
    f'xmlns:w="{_W}" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"'
)
_XML_HEADER = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_INVALID_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
EMU_PER_PIXEL = 9525  # Word places pictures at 96 dpi
DOCX_IMAGE_MAX = (5_940_000, 3_780_000)  # 16.5 x 10.5 cm; two steps share a page
DOCX_IMAGE_SIDE = 1600  # pixels; plenty for a printed page, keeps the file small


def _xml(text: str) -> str:
    """Escape text for an XML element or attribute (and drop characters XML cannot hold)."""
    return (_INVALID_XML.sub("", text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _is_rtl(text: str) -> bool:
    """True when the first letter of the text is written right to left (Arabic, Hebrew...)."""
    for character in text:
        kind = unicodedata.bidirectional(character)
        if kind in ("R", "AL"):
            return True
        if kind == "L":
            return False
    return False


def _paragraph(text: str, style: str, keep_next: bool = False) -> str:
    rtl = _is_rtl(text)
    properties = (f'<w:pStyle w:val="{style}"/>' + ("<w:keepNext/>" if keep_next else "")
                  + ("<w:bidi/>" if rtl else ""))
    run_properties = "<w:rPr><w:rtl/></w:rPr>" if rtl else ""
    return (f"<w:p><w:pPr>{properties}</w:pPr><w:r>{run_properties}"
            f'<w:t xml:space="preserve">{_xml(text)}</w:t></w:r></w:p>')


def _picture(number: int, relation: str, width: int, height: int, description: str) -> str:
    return (
        '<w:p><w:pPr><w:pStyle w:val="StepImage"/></w:pPr><w:r><w:drawing>'
        '<wp:inline distT="0" distB="0" distL="0" distR="0">'
        f'<wp:extent cx="{width}" cy="{height}"/>'
        f'<wp:docPr id="{number}" name="Step {number}" descr="{_xml(description)}"/>'
        '<wp:cNvGraphicFramePr><a:graphicFrameLocks noChangeAspect="1"/></wp:cNvGraphicFramePr>'
        '<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture">'
        f'<pic:pic><pic:nvPicPr><pic:cNvPr id="{number}" name="step-{number}.png"/><pic:cNvPicPr/>'
        f'</pic:nvPicPr><pic:blipFill><a:blip r:embed="{relation}"/><a:stretch><a:fillRect/>'
        '</a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/>'
        f'<a:ext cx="{width}" cy="{height}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/>'
        '</a:prstGeom><a:ln w="9525"><a:solidFill><a:srgbClr val="B8C0D0"/></a:solidFill></a:ln>'
        '</pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>')


_DOCX_STYLES = _XML_HEADER + f"""<w:styles xmlns:w="{_W}">
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Calibri" w:cs="Arial"/>
<w:sz w:val="22"/><w:szCs w:val="22"/><w:lang w:val="en-US" w:eastAsia="en-US" w:bidi="ar-SA"/></w:rPr></w:rPrDefault>
<w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="264" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/><w:qFormat/></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:next w:val="Subtitle"/><w:qFormat/>
<w:pPr><w:keepNext/><w:spacing w:before="0" w:after="60" w:line="240" w:lineRule="auto"/></w:pPr>
<w:rPr><w:b/><w:bCs/><w:color w:val="1E2440"/><w:sz w:val="56"/><w:szCs w:val="56"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Subtitle"><w:name w:val="Subtitle"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
<w:pPr><w:pBdr><w:bottom w:val="single" w:sz="8" w:space="8" w:color="4B53E8"/></w:pBdr><w:spacing w:after="360"/></w:pPr>
<w:rPr><w:color w:val="5A6480"/><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:next w:val="StepDetails"/><w:qFormat/>
<w:pPr><w:keepNext/><w:keepLines/><w:spacing w:before="320" w:after="40" w:line="240" w:lineRule="auto"/><w:outlineLvl w:val="0"/></w:pPr>
<w:rPr><w:b/><w:bCs/><w:color w:val="2B3A8F"/><w:sz w:val="30"/><w:szCs w:val="30"/></w:rPr></w:style>
<w:style w:type="paragraph" w:customStyle="1" w:styleId="StepDetails"><w:name w:val="Step details"/><w:basedOn w:val="Normal"/><w:next w:val="StepImage"/><w:qFormat/>
<w:pPr><w:keepNext/><w:spacing w:after="120"/></w:pPr><w:rPr><w:color w:val="5A6480"/><w:sz w:val="18"/><w:szCs w:val="18"/></w:rPr></w:style>
<w:style w:type="paragraph" w:customStyle="1" w:styleId="StepImage"><w:name w:val="Step image"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:qFormat/>
<w:pPr><w:keepLines/><w:spacing w:before="0" w:after="200" w:line="240" w:lineRule="auto"/></w:pPr></w:style>
<w:style w:type="paragraph" w:styleId="Footer"><w:name w:val="footer"/><w:basedOn w:val="Normal"/>
<w:pPr><w:jc w:val="center"/></w:pPr><w:rPr><w:color w:val="8A93AD"/><w:sz w:val="18"/><w:szCs w:val="18"/></w:rPr></w:style>
</w:styles>"""

_DOCX_FOOTER = _XML_HEADER + f"""<w:ftr xmlns:w="{_W}"><w:p><w:pPr><w:pStyle w:val="Footer"/></w:pPr>
<w:r><w:t xml:space="preserve">Made with ClickWeft  ·  page </w:t></w:r><w:r><w:fldChar w:fldCharType="begin"/></w:r>
<w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r><w:r><w:fldChar w:fldCharType="separate"/></w:r>
<w:r><w:t>1</w:t></w:r><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p></w:ftr>"""

_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_DOCX_TYPES = _XML_HEADER + """<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
<Override PartName="/word/footer1.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>
<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
</Types>"""
_DOCX_ROOT_RELS = _XML_HEADER + f"""<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="{_REL}/officeDocument" Target="word/document.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
</Relationships>"""


def export_docx(steps: list[Step], path: str | Path, columns: int = 3,
                title: str = "User Journey") -> Path:
    """A Word guide: title, then for each step a heading, the window and time, and its screenshot.

    Written by hand as Office Open XML, so no library is needed and nothing leaves the computer.
    Headings use Word's own "Heading 1" style, which fills the navigation pane.
    """
    if not steps:
        raise ValueError("There are no steps to export.")
    path = Path(path)
    count = f"{len(steps)} step{'s' if len(steps) != 1 else ''}"
    heading = _one_line(title) or "User Journey"
    body = [_paragraph(heading, "Title"),
            _paragraph(f"{count}  ·  created with ClickWeft on {_today()}", "Subtitle")]
    relations, pictures = [], []
    for number, step in enumerate(steps, start=1):
        image = render_step(step, max_side=DOCX_IMAGE_SIDE)
        buffer = io.BytesIO()
        image.save(buffer, "PNG", optimize=True)
        pictures.append((f"word/media/step-{number}.png", buffer.getvalue()))
        relations.append(f'<Relationship Id="rId{number + 2}" Type="{_REL}/image" '
                         f'Target="media/step-{number}.png"/>')
        scale = min(DOCX_IMAGE_MAX[0] / (image.width * EMU_PER_PIXEL),
                    DOCX_IMAGE_MAX[1] / (image.height * EMU_PER_PIXEL), 1.0)
        width, height = (max(1, round(side * EMU_PER_PIXEL * scale)) for side in image.size)
        caption = _one_line(step.caption) or f"Step {number}"
        details = _details(step)
        body.append(_paragraph(f"{number}. {caption}", "Heading1"))
        if details:
            body.append(_paragraph(details, "StepDetails"))
        body.append(_picture(number, f"rId{number + 2}", width, height,
                             f"Step {number}: {caption}"))
    section = ('<w:sectPr><w:footerReference w:type="default" r:id="rId1"/>'
               '<w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" '
               'w:bottom="1134" w:left="1134" w:header="567" w:footer="567" w:gutter="0"/></w:sectPr>')
    document = (_XML_HEADER + f"<w:document {_NAMESPACES}><w:body>" + "".join(body) + section
                + "</w:body></w:document>")
    document_rels = (_XML_HEADER + '<Relationships xmlns="http://schemas.openxmlformats.org/'
                     'package/2006/relationships">'
                     f'<Relationship Id="rId1" Type="{_REL}/footer" Target="footer1.xml"/>'
                     f'<Relationship Id="rId2" Type="{_REL}/styles" Target="styles.xml"/>'
                     + "".join(relations) + "</Relationships>")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    properties = (_XML_HEADER + '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/'
                  'package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" '
                  'xmlns:dcterms="http://purl.org/dc/terms/" '
                  'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
                  f"<dc:title>{_xml(heading)}</dc:title><dc:creator>ClickWeft</dc:creator>"
                  f'<dcterms:created xsi:type="dcterms:W3CDTF">{stamp}</dcterms:created>'
                  f'<dcterms:modified xsi:type="dcterms:W3CDTF">{stamp}</dcterms:modified>'
                  "</cp:coreProperties>")
    partial = path.with_name(path.name + ".tmp")
    try:
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as package:
            package.writestr("[Content_Types].xml", _DOCX_TYPES)  # Word expects it first
            package.writestr("_rels/.rels", _DOCX_ROOT_RELS)
            package.writestr("word/document.xml", document)
            package.writestr("word/_rels/document.xml.rels", document_rels)
            package.writestr("word/styles.xml", _DOCX_STYLES)
            package.writestr("word/footer1.xml", _DOCX_FOOTER)
            package.writestr("docProps/core.xml", properties)
            for name, data in pictures:
                package.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), data,
                                 zipfile.ZIP_STORED)  # PNG is already compressed
        partial.replace(path)  # never leave a half-written file behind
    finally:
        partial.unlink(missing_ok=True)
    return path


# PDF guide ----------------------------------------------------------------------
#
# Pages are drawn with Pillow (so any caption the PNG export can show works here too),
# JPEG-encoded one at a time and written into a minimal hand-made PDF. That keeps
# memory flat for long guides and needs no PDF library.

PDF_DPI = 200
PDF_W, PDF_H = round(8.268 * PDF_DPI), round(11.693 * PDF_DPI)  # A4
PDF_MARGIN, PDF_FOOTER, PDF_IMAGE_MAX_H, PDF_GAP = 140, 80, 1000, 64
PDF_INK, PDF_MUTED, PDF_RULE, PDF_ACCENT = "#12162B", "#5B6482", "#D5DAEA", "#4B53E8"


def _pdf_blocks(steps: list[Step]):
    """Split the steps into pages: a list of pages, each a list of (step, y, caption lines, image height)."""
    caption_font = load_font(34, True)
    inner = PDF_W - 2 * PDF_MARGIN
    pages, page, y = [], [], PDF_MARGIN + 190  # the title block takes the top of page one
    limit = PDF_H - PDF_MARGIN - PDF_FOOTER
    for step in steps:
        lines = wrap_text(_one_line(step.caption) or "Step", caption_font, inner - 100, 3)
        header = max(64, len(lines) * 44 + (36 if _details(step) else 0))
        with Image.open(step.image_path) as source:
            _, _, image_h = fit(source.width, source.height, inner, PDF_IMAGE_MAX_H)
        height = header + 24 + image_h
        if page and y + height > limit:
            pages.append(page)
            page, y = [], PDF_MARGIN
        page.append((step, y, lines, image_h))
        y += height + PDF_GAP
    if page:
        pages.append(page)
    return pages


def _pdf_page(number: int, total: int, blocks, first_index: int, title: str, steps_count: int) -> Image.Image:
    sheet = Image.new("RGB", (PDF_W, PDF_H), "white")
    draw = ImageDraw.Draw(sheet)
    inner = PDF_W - 2 * PDF_MARGIN
    if number == 1:
        heading = wrap_text(_one_line(title), load_font(64, True), inner, 1)
        draw.text((PDF_MARGIN, PDF_MARGIN), heading[0] if heading else "",
                  font=load_font(64, True), fill=PDF_INK)
        count = f"{steps_count} step{'s' if steps_count != 1 else ''}"
        draw.text((PDF_MARGIN, PDF_MARGIN + 92), f"{count}  ·  created with ClickWeft on {_today()}",
                  font=load_font(28), fill=PDF_MUTED)
        draw.line((PDF_MARGIN, PDF_MARGIN + 150, PDF_W - PDF_MARGIN, PDF_MARGIN + 150),
                  fill=PDF_RULE, width=3)
    caption_font, detail_font, badge_font = load_font(34, True), load_font(25), load_font(32, True)
    for offset, (step, y, lines, image_h) in enumerate(blocks):
        index = first_index + offset + 1
        draw.ellipse((PDF_MARGIN, y, PDF_MARGIN + 64, y + 64), fill=PDF_ACCENT)
        draw.text((PDF_MARGIN + 32, y + 33), str(index), font=badge_font, fill="white", anchor="mm")
        text_x, text_y = PDF_MARGIN + 92, y + 4
        for line_number, line in enumerate(lines):
            draw.text((text_x, text_y + line_number * 44), line, font=caption_font, fill=PDF_INK)
        details = _details(step)
        if details:
            draw.text((text_x, text_y + len(lines) * 44 + 2), details, font=detail_font, fill=PDF_MUTED)
        header = max(64, len(lines) * 44 + (36 if details else 0))
        image = thumbnail(step, inner, PDF_IMAGE_MAX_H)
        top = y + header + 24
        sheet.paste(image, (PDF_MARGIN, top))
        draw.rectangle((PDF_MARGIN - 1, top - 1, PDF_MARGIN + image.width, top + image.height),
                       outline=PDF_RULE, width=2)
    foot = PDF_H - PDF_MARGIN
    draw.line((PDF_MARGIN, foot - 36, PDF_W - PDF_MARGIN, foot - 36), fill=PDF_RULE, width=2)
    footer_font = load_font(24)
    draw.text((PDF_MARGIN, foot), wrap_text(_one_line(title), footer_font, inner - 300, 1)[0],
              font=footer_font, fill=PDF_MUTED, anchor="ls")
    draw.text((PDF_W - PDF_MARGIN, foot), f"Page {number} of {total}", font=footer_font,
              fill=PDF_MUTED, anchor="rs")
    return sheet


class _PdfFile:
    """Just enough PDF: numbered objects, byte streams and a cross-reference table."""

    def __init__(self, file) -> None:
        self.file, self.offsets = file, {}
        file.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")

    def object(self, number: int, body: bytes) -> None:
        self.offsets[number] = self.file.tell()
        self.file.write(f"{number} 0 obj\n".encode() + body + b"\nendobj\n")

    def stream(self, number: int, entries: str, data: bytes) -> None:
        head = f"<< {entries} /Length {len(data)} >>\nstream\n".encode()
        self.object(number, head + data + b"\nendstream")

    def finish(self, root: int, info: int) -> None:
        start = self.file.tell()
        size = max(self.offsets) + 1
        self.file.write(f"xref\n0 {size}\n".encode() + b"0000000000 65535 f \n")
        for number in range(1, size):
            self.file.write(f"{self.offsets[number]:010d} 00000 n \n".encode())
        self.file.write(f"trailer\n<< /Size {size} /Root {root} 0 R /Info {info} 0 R >>\n"
                        f"startxref\n{start}\n%%EOF\n".encode())


def _pdf_text(text: str) -> str:
    """A PDF text string: UTF-16 with a byte-order mark, as hex."""
    return "<" + ("\ufeff" + text).encode("utf-16-be").hex().upper() + ">"


def export_pdf(steps: list[Step], path: str | Path, columns: int = 3,
               title: str = "User Journey") -> Path:
    """A printable A4 guide: title, then every step with its number, caption and screenshot."""
    if not steps:
        raise ValueError("There are no steps to export.")
    pages = _pdf_blocks(steps)
    width_pt, height_pt = f"{PDF_W * 72 / PDF_DPI:.2f}", f"{PDF_H * 72 / PDF_DPI:.2f}"
    path = Path(path)
    with open(path, "wb") as file:
        pdf, first = _PdfFile(file), 0
        for number, blocks in enumerate(pages, start=1):
            page_id, content_id, image_id = 4 + 3 * (number - 1), 5 + 3 * (number - 1), 6 + 3 * (number - 1)
            picture = _pdf_page(number, len(pages), blocks, first, title, len(steps))
            first += len(blocks)
            jpeg = io.BytesIO()
            picture.save(jpeg, "JPEG", quality=90, subsampling=0)
            del picture
            pdf.stream(image_id, f"/Type /XObject /Subtype /Image /Width {PDF_W} /Height {PDF_H} "
                                 "/ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode",
                       jpeg.getvalue())
            pdf.stream(content_id, "", f"q {width_pt} 0 0 {height_pt} 0 0 cm /Im0 Do Q".encode())
            pdf.object(page_id, (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width_pt} {height_pt}] "
                                 f"/Resources << /XObject << /Im0 {image_id} 0 R >> /ProcSet [/PDF /ImageC] >> "
                                 f"/Contents {content_id} 0 R >>").encode())
        kids = " ".join(f"{4 + 3 * index} 0 R" for index in range(len(pages)))
        pdf.object(2, f"<< /Type /Pages /Count {len(pages)} /Kids [{kids}] >>".encode())
        pdf.object(1, b"<< /Type /Catalog /Pages 2 0 R >>")
        pdf.object(3, (f"<< /Title {_pdf_text(_one_line(title))} /Producer (ClickWeft) /Creator (ClickWeft) "
                       f"/CreationDate (D:{datetime.now():%Y%m%d%H%M%S}) >>").encode())
        pdf.finish(root=1, info=3)
    return path


# Interactive HTML guide ---------------------------------------------------------

def _web_image(step: Step, max_side: int) -> tuple[str, int, int]:
    """(data URI, width, height). WebP when Pillow has it, otherwise PNG."""
    with Image.open(step.image_path) as source:
        image = source.convert("RGB")
    image.thumbnail((max_side, max_side), Image.LANCZOS)
    buffer = io.BytesIO()
    if features.check("webp"):
        image.save(buffer, "WEBP", quality=90, method=4)
        mime = "image/webp"
    else:
        image.save(buffer, "PNG", optimize=True)
        mime = "image/png"
    return f"data:{mime};base64," + base64.b64encode(buffer.getvalue()).decode("ascii"), *image.size


def export_html(steps: list[Step], path: str | Path, columns: int = 3,
                title: str = "User Journey", max_side: int = 1920) -> Path:
    """One self-contained page: images are embedded, the script is plain JavaScript, nothing is fetched."""
    if not steps:
        raise ValueError("There are no steps to export.")
    entries = []
    for number, step in enumerate(steps, start=1):
        picture, width, height = _web_image(step, max_side)
        with Image.open(step.image_path) as source:
            full_w, full_h = source.size
        click = ([round(step.x / full_w * 100, 3), round(step.y / full_h * 100, 3)]
                 if shows_click(step) else None)
        entries.append({"caption": _one_line(step.caption) or f"Step {number}",
                        "details": _details(step), "image": picture,
                        "width": width, "height": height, "click": click,
                        "keys": keys.parts(step.keys)})
    data = json.dumps({"title": _one_line(title), "created": _today(), "steps": entries},
                      ensure_ascii=False, separators=(",", ":"))
    data = data.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    values = {"TITLE": html.escape(_one_line(title)), "GLASS_BASE": BACKGROUND, "TEXT": TEXT,
              "MUTED": MUTED, "ACCENT": ACCENT, "CLICK": CLICK, "THREAD": THREAD, "DATA": data}
    page = re.sub(r"__([A-Z_]+)__", lambda found: values.get(found.group(1), found.group(0)), _HTML)
    path = Path(path)
    path.write_text(page, encoding="utf-8", newline="\n")
    return path


_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="ClickWeft">
<title>__TITLE__</title>
<style>
:root{--base:__GLASS_BASE__;--text:__TEXT__;--muted:__MUTED__;--accent:__ACCENT__;--click:__CLICK__;--thread:__THREAD__;
--pane:rgba(255,255,255,.075);--edge:rgba(255,255,255,.2);color-scheme:dark}
*{box-sizing:border-box}
html,body{height:100%}
body{margin:0;background:radial-gradient(60vmax 60vmax at 8% 6%,#4B53E8aa,transparent 60%),
radial-gradient(55vmax 55vmax at 95% 4%,#9A3FC4aa,transparent 60%),radial-gradient(60vmax 60vmax at 90% 98%,#0FA98Faa,transparent 60%),
radial-gradient(45vmax 45vmax at 6% 100%,#C2386Aaa,transparent 60%),var(--base);background-attachment:fixed;color:var(--text);
font:16px/1.45 "Segoe UI",system-ui,-apple-system,"Helvetica Neue",Arial,sans-serif}
.app{min-height:100%;display:flex;flex-direction:column;gap:14px;padding:18px max(16px,3vw)}
.glass{background:var(--pane);border:1px solid var(--edge);border-radius:22px;backdrop-filter:blur(22px) saturate(150%);
-webkit-backdrop-filter:blur(22px) saturate(150%);box-shadow:0 18px 50px rgba(0,0,0,.28),inset 0 1px 0 rgba(255,255,255,.18)}
.top{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:14px 22px}
.top h1{margin:0;font-size:clamp(18px,2.4vw,26px);font-weight:650;overflow-wrap:anywhere}
#count{color:var(--muted);font-variant-numeric:tabular-nums;white-space:nowrap}
.progress{height:6px;border-radius:6px;background:rgba(255,255,255,.12);overflow:hidden}
#bar{height:100%;width:0;background:linear-gradient(90deg,var(--accent),var(--thread));transition:width .3s ease}
.layout{flex:1;display:grid;grid-template-columns:minmax(200px,280px) 1fr;gap:14px;min-height:0}
#toc{padding:10px;display:flex;flex-direction:column;gap:4px;overflow:auto;max-height:calc(100vh - 170px);position:sticky;top:18px;align-self:start}
.item{display:flex;gap:10px;align-items:flex-start;width:100%;text-align:start;color:var(--muted);background:none;border:0;border-radius:14px;padding:9px 10px;font:inherit;cursor:pointer}
.item:hover{background:rgba(255,255,255,.08);color:var(--text)}
.item[aria-current=step]{background:rgba(124,140,255,.26);color:var(--text)}
.item .n{flex:none;min-width:26px;height:26px;border-radius:13px;display:grid;place-items:center;font-size:13px;font-weight:700;background:rgba(255,255,255,.14)}
.item[aria-current=step] .n{background:var(--accent);color:var(--base)}
.item .t{overflow-wrap:anywhere;font-size:14px}
.stage{padding:20px 22px;display:flex;flex-direction:column;gap:16px;min-width:0}
.meta{display:flex;gap:14px;align-items:flex-start}
.badge{flex:none;width:42px;height:42px;border-radius:21px;display:grid;place-items:center;background:var(--accent);color:var(--base);font-weight:800;font-size:18px}
#caption{margin:0;font-size:clamp(18px,2.2vw,24px);font-weight:650;overflow-wrap:anywhere}
#details{margin:2px 0 0;color:var(--muted);font-size:14px;overflow-wrap:anywhere}
.frame{display:flex;justify-content:center;align-items:center;min-height:0}
.shot{position:relative;display:inline-block;line-height:0;border-radius:14px;overflow:hidden;border:1px solid var(--edge);box-shadow:0 14px 40px rgba(0,0,0,.4)}
.shot img{display:block;max-width:100%;max-height:calc(100vh - 330px);min-height:120px;width:auto;height:auto;background:rgba(0,0,0,.25)}
.shot.fade{animation:fade .25s ease}
.marker{position:absolute;width:6%;min-width:26px;aspect-ratio:1;border-radius:50%;transform:translate(-50%,-50%);pointer-events:none;
border:3px solid var(--click);background:rgba(255,92,122,.22);box-shadow:0 0 0 2px rgba(255,255,255,.55)}
.marker::before{content:"";position:absolute;inset:0;border-radius:50%;border:3px solid var(--click);animation:ping 1.6s ease-out infinite}
.marker::after{content:"";position:absolute;left:50%;top:50%;width:18%;height:18%;border-radius:50%;background:var(--click);transform:translate(-50%,-50%);border:2px solid #fff}
.shot.no-marker .marker,.marker[hidden]{display:none}
.keys{position:absolute;left:50%;bottom:4.5%;transform:translateX(-50%);display:flex;align-items:center;justify-content:center;gap:.3em;
max-width:94%;line-height:1;pointer-events:none;font-size:14px}
.keys[hidden]{display:none}
.keys kbd{font:700 1em/1 "Segoe UI",system-ui,sans-serif;color:#1C2232;background:#F8F9FC;border:1px solid #ACB6C8;border-radius:.3em;
padding:.42em .7em;min-width:2em;text-align:center;box-shadow:0 .14em 0 rgba(0,0,0,.45);white-space:nowrap}
.keys i{font:700 .85em/1 "Segoe UI",system-ui,sans-serif;font-style:normal;color:#fff;text-shadow:0 0 4px #000,0 0 2px #000}
.controls{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}
.btn{font:inherit;font-weight:600;color:var(--text);background:rgba(255,255,255,.1);border:1px solid var(--edge);border-radius:999px;padding:10px 20px;cursor:pointer;
backdrop-filter:blur(10px);transition:background .15s,transform .1s}
.btn:hover:not(:disabled){background:rgba(255,255,255,.18)}
.btn:active:not(:disabled){transform:translateY(1px)}
.btn:disabled{opacity:.4;cursor:default}
.btn.primary{background:var(--accent);color:var(--base);border-color:transparent}
.btn.primary:hover:not(:disabled){background:#97A4FF}
.btn[aria-pressed=false]{opacity:.7}
button:focus-visible{outline:2px solid var(--thread);outline-offset:2px}
.hint{color:var(--muted);font-size:13px;text-align:center;margin:0}
@keyframes ping{from{transform:scale(1);opacity:.9}to{transform:scale(1.9);opacity:0}}
@keyframes fade{from{opacity:.2}to{opacity:1}}
@media (max-width:860px){.layout{grid-template-columns:1fr}#toc{display:none}.shot img{max-height:60vh}}
@media (max-width:520px){.controls{flex-wrap:nowrap}.btn{padding:10px 13px;font-size:14px}.stage{padding:16px}.hint{display:none}}
@media (prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
</style>
</head>
<body>
<div class="app">
<header class="top glass"><h1 id="title" dir="auto"></h1><span id="count"></span></header>
<div class="progress" role="progressbar" aria-valuemin="1" aria-valuemax="1" aria-valuenow="1" id="progress"><div id="bar"></div></div>
<div class="layout">
<nav id="toc" class="glass" aria-label="Steps"></nav>
<main class="stage glass">
<div class="meta"><span class="badge" id="badge"></span>
<div><h2 id="caption" dir="auto" aria-live="polite"></h2><p id="details" dir="auto"></p></div></div>
<div class="frame"><div class="shot" id="shot"><img id="image" alt=""><span class="marker" id="marker"></span><div class="keys" id="keys" hidden></div></div></div>
<div class="controls">
<button class="btn" id="prev" type="button">&larr; Previous</button>
<button class="btn" id="toggle" type="button" aria-pressed="true">Click marker</button>
<button class="btn primary" id="next" type="button">Next &rarr;</button>
</div>
<p class="hint">Use the arrow keys, Home and End to move. Press M to show or hide the click marker.</p>
<noscript><p class="hint">This guide needs JavaScript to step through the screenshots.</p></noscript>
</main>
</div>
</div>
<script type="application/json" id="data">__DATA__</script>
<script>
(function () {
  "use strict";
  var data = JSON.parse(document.getElementById("data").textContent);
  var steps = data.steps, last = steps.length - 1, index = 0, marker = true;
  var $ = function (id) { return document.getElementById(id); };
  var els = {prev: $("prev"), next: $("next"), shot: $("shot"), image: $("image"), marker: $("marker"), keys: $("keys"),
    caption: $("caption"), details: $("details"), badge: $("badge"), count: $("count"), bar: $("bar"),
    progress: $("progress"), toc: $("toc"), toggle: $("toggle")};
  $("title").textContent = data.title;
  document.title = data.title;
  els.progress.setAttribute("aria-valuemax", String(steps.length));

  var items = steps.map(function (step, i) {
    var item = document.createElement("button");
    item.type = "button"; item.className = "item";
    var n = document.createElement("span"); n.className = "n"; n.textContent = String(i + 1);
    var t = document.createElement("span"); t.className = "t"; t.dir = "auto"; t.textContent = step.caption;
    item.appendChild(n); item.appendChild(t);
    item.addEventListener("click", function () { go(i); });
    els.toc.appendChild(item);
    return item;
  });

  function sizeKeys() {  // keycaps scale with the picture, like the click marker does
    els.keys.style.fontSize = Math.max(11, Math.min(30, els.image.clientWidth * 0.034)) + "px";
  }
  window.addEventListener("resize", sizeKeys);
  els.image.addEventListener("load", sizeKeys);

  function go(i) {
    index = Math.max(0, Math.min(last, i));
    var step = steps[index];
    els.image.src = step.image;
    els.image.width = step.width; els.image.height = step.height;
    els.image.alt = "Step " + (index + 1) + ": " + step.caption;
    els.caption.textContent = step.caption;
    els.details.textContent = step.details; els.details.hidden = !step.details;
    els.badge.textContent = String(index + 1);
    els.count.textContent = "Step " + (index + 1) + " of " + steps.length;
    els.bar.style.width = ((index + 1) / steps.length * 100) + "%";
    els.progress.setAttribute("aria-valuenow", String(index + 1));
    if (step.click) {
      els.marker.hidden = false;
      els.marker.style.left = step.click[0] + "%"; els.marker.style.top = step.click[1] + "%";
    } else { els.marker.hidden = true; }
    els.keys.textContent = "";
    (step.keys || []).forEach(function (part, i) {
      if (i) { var plus = document.createElement("i"); plus.textContent = "+"; els.keys.appendChild(plus); }
      var cap = document.createElement("kbd"); cap.textContent = part; els.keys.appendChild(cap);
    });
    els.keys.hidden = !(step.keys && step.keys.length);
    sizeKeys();
    els.prev.disabled = index === 0; els.next.disabled = index === last;
    items.forEach(function (item, j) {
      if (j === index) { item.setAttribute("aria-current", "step"); item.scrollIntoView({block: "nearest"}); }
      else { item.removeAttribute("aria-current"); }
    });
    els.shot.classList.remove("fade"); void els.shot.offsetWidth; els.shot.classList.add("fade");
    if (steps[index + 1]) { new Image().src = steps[index + 1].image; }
    try { history.replaceState(null, "", "#" + (index + 1)); } catch (e) { /* file:// in some browsers */ }
  }
  function setMarker(on) {
    marker = on; els.shot.classList.toggle("no-marker", !on); els.toggle.setAttribute("aria-pressed", String(on));
  }

  els.prev.addEventListener("click", function () { go(index - 1); });
  els.next.addEventListener("click", function () { go(index + 1); });
  els.toggle.addEventListener("click", function () { setMarker(!marker); });
  document.addEventListener("keydown", function (event) {
    if (event.altKey || event.ctrlKey || event.metaKey) { return; }
    var key = event.key, handled = true;
    if (key === "ArrowRight" || key === "PageDown" || key === "ArrowDown" || key === " ") { go(index + 1); }
    else if (key === "ArrowLeft" || key === "PageUp" || key === "ArrowUp") { go(index - 1); }
    else if (key === "Home") { go(0); } else if (key === "End") { go(last); }
    else if (key === "m" || key === "M") { setMarker(!marker); }
    else { handled = false; }
    if (handled) { event.preventDefault(); }
  });
  var touchX = null;
  els.shot.addEventListener("touchstart", function (e) { touchX = e.changedTouches[0].clientX; }, {passive: true});
  els.shot.addEventListener("touchend", function (e) {
    if (touchX === null) { return; }
    var dx = e.changedTouches[0].clientX - touchX; touchX = null;
    if (Math.abs(dx) > 50) { go(index + (dx < 0 ? 1 : -1)); }
  }, {passive: true});
  window.addEventListener("hashchange", function () {
    var n = parseInt(location.hash.slice(1), 10);
    if (n >= 1 && n <= steps.length && n - 1 !== index) { go(n - 1); }
  });
  var start = parseInt(location.hash.slice(1), 10);
  go(start >= 1 && start <= steps.length ? start - 1 : 0);
})();
</script>
</body>
</html>
"""
