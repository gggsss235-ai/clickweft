"""Offline text recognition with the OCR engine that is part of Windows 10 and 11.

``Windows.Media.Ocr`` runs entirely on the machine: no cloud service, no network
access and no separate OCR program. It is reached through the small ``winrt``
packages (see requirements.txt). The recognition languages are the ones installed
in Windows (Settings > Time & language > Language & region); a language needs its
"Optical character recognition" feature, which Windows adds with most language packs.

Everything that touches WinRT runs on one dedicated worker thread, so the editor
stays responsive and the COM apartment is set up exactly once. The pure helpers
(``word_at``, ``line_box``, ``padded``, ``find_sensitive_boxes``) have no dependency on Windows.

Self-test on a real PC::

    python ocr.py screenshot.png [annotated-output.png]

The output image shows every word in red and what Auto-redact would blur in blue.
"""

from __future__ import annotations

import asyncio
import math
import re
import sys
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass

from PIL import Image, ImageDraw

IS_WINDOWS = sys.platform == "win32"
UPSCALE = 2.0  # small interface text is read far better when enlarged first
UPSCALE_MAX_PIXELS = 12_000_000  # never enlarge beyond this many pixels
FALLBACK_LANGUAGE = "en-US"


class Unavailable(RuntimeError):
    """Text recognition cannot run here; the message says why, in words for the user."""


@dataclass(frozen=True)
class Word:
    text: str
    box: tuple[float, float, float, float]  # left, top, right, bottom, in image pixels
    line: int  # index of the text line the word belongs to


# Pure helpers ---------------------------------------------------------------

def word_at(words: list[Word], x: float, y: float, slack: float = 3.0) -> Word | None:
    """The word under a point. When boxes overlap, the smallest one wins."""
    best, best_area = None, float("inf")
    for word in words:
        left, top, right, bottom = word.box
        if left - slack <= x <= right + slack and top - slack <= y <= bottom + slack:
            area = (right - left) * (bottom - top)
            if area < best_area:
                best, best_area = word, area
    return best


def line_box(words: list[Word], line: int) -> tuple[float, float, float, float] | None:
    """The rectangle that covers every word of one line."""
    boxes = [word.box for word in words if word.line == line]
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def padded(box: tuple[float, float, float, float], size: tuple[int, int],
           minimum: float = 2.0) -> tuple[float, float, float, float]:
    """Grow a recognised box a little, so descenders and glyph edges are covered, within the image."""
    left, top, right, bottom = box
    pad = max(minimum, (bottom - top) * 0.12)
    return (max(0.0, left - pad), max(0.0, top - pad),
            min(float(size[0]), right + pad), min(float(size[1]), bottom + pad))


# Sensitive data -------------------------------------------------------------
# Pure text rules, used by "Auto-redact". They only look at ``Word`` objects, never at WinRT.

MIN_PHONE_DIGITS, MAX_PHONE_DIGITS = 8, 15
MIN_LONG_DIGITS, MAX_LONG_DIGITS = 12, 32  # card numbers, national ids, bank account numbers
GAP_BREAK = 1.2  # a gap wider than this many text heights separates columns: words never join across it
_UNBOUNDED = (10 ** 9, 10 ** 9)

_EMAIL = re.compile(r"(?<![\w.%+\-])[\w.%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}(?!\w)")
_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_IPV4 = re.compile(rf"(?<![\w.])(?:{_OCTET}\.){{3}}{_OCTET}(?::\d{{1,5}})?(?!\w|\.\d)")
_LONG = re.compile(rf"(?<![\w.])\d(?:[ \-]?\d){{{MIN_LONG_DIGITS - 1},{MAX_LONG_DIGITS - 1}}}(?!\w|\.\d)")
_PHONE = re.compile(r"(?<![\w/@.\-])(\+?\(?\d[\d ().\-]{5,}\d)(?![\w/@\-]|\.\d)")


def _is_date(groups: list[str]) -> bool:
    """Three number groups with one four-digit year and a plausible day and month, in any order."""
    if len(groups) != 3:
        return False
    years = [g for g in groups if len(g) == 4]
    if len(years) != 1 or not 1900 <= int(years[0]) <= 2199:
        return False
    rest = [int(g) for g in groups if len(g) <= 2]
    return len(rest) == 2 and any(1 <= m <= 12 and 1 <= d <= 31 for m, d in (rest, rest[::-1]))


def _plausible_phone(text: str) -> bool:
    """Does this run of digits and separators look like a telephone number rather than a date, a price,
    a year range or a version? Eight to fifteen digits are needed in every case."""
    digits = sum(c.isdigit() for c in text)
    if not MIN_PHONE_DIGITS <= digits <= MAX_PHONE_DIGITS:
        return False
    if text.startswith("+"):
        return True
    groups = re.findall(r"\d+", text)
    if _is_date(groups) or all(len(g) == 4 and 1900 <= int(g) <= 2199 for g in groups):
        return False  # 24-12-2026, 2019-2024
    separators = set(re.sub(r"\d", "", text))
    if "(" in separators:
        return True  # (555) 123-4567
    if not separators:  # one unbroken run: only a local number with a leading zero is clearly a phone
        return text.startswith("0") and not text.startswith("00")
    if separators <= {"."}:
        return bool(re.fullmatch(r"\d{2}(?:\.\d{2}){4}|\d{3}\.\d{3}\.\d{4}", text))  # 06.12.34.56.78, not 10.0.19045.3693
    if "-" in separators:
        return len(groups) >= 3 or text.startswith("0")  # 555-123-4567, not 1000-2000
    if text.startswith("0"):
        return True  # 0555 12 34 56
    if re.fullmatch(r"\d{1,3}(?: \d{3})+", text):
        return False  # 12 345 678 is a big number written with thousands groups
    return [len(g) for g in groups] == [3, 3, 4]  # 555 123 4567


def _phone_spans(text: str) -> list[tuple[int, int]]:
    spans = []
    for match in _PHONE.finditer(text):
        candidate, offset = match.group(1), match.start(1)
        tokens, at = [], 0
        for token in candidate.split(" "):
            tokens.append((token, offset + at))
            at += len(token) + 1
        run: list[tuple[str, int]] = []  # a date next to a phone number must not hide the phone number

        def flush() -> None:
            if run and _plausible_phone(" ".join(t for t, _ in run)):
                spans.append((run[0][1], run[-1][1] + len(run[-1][0])))
            run.clear()

        for token, start in tokens:
            if token and _is_date(re.findall(r"\d+", token)):
                flush()
            elif token:
                run.append((token, start))
        flush()
    return spans


def _glued(before: str, after: str) -> bool:
    """OCR sometimes splits an email around the @ or before the final ".com"."""
    return (before == "@" or after == "@" or before.endswith("@") or after.startswith("@")
            or (after.startswith(".") and len(after) > 1 and "@" in before))


def _line_text(words: list[Word]) -> tuple[str, list[tuple[int, int]]]:
    """The words of one line as a string, and where each word sits in it. Words that are far apart
    (separate columns) are joined by a line break, which none of the patterns can cross."""
    parts: list[str] = []
    spans: list[tuple[int, int]] = []
    length = 0
    previous: Word | None = None
    for word in words:
        text = " ".join(word.text.split())
        if previous is not None:
            height = max(previous.box[3] - previous.box[1], word.box[3] - word.box[1], 1.0)
            if word.box[0] - previous.box[2] > GAP_BREAK * height:
                joint = "\n"
            else:
                joint = "" if _glued(" ".join(previous.text.split()), text) else " "
            parts.append(joint)
            length += len(joint)
        spans.append((length, length + len(text)))
        parts.append(text)
        length += len(text)
        previous = word
    return "".join(parts), spans


def _merged(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def find_sensitive_boxes(words: list[Word], pad: int = 4,
                         size: tuple[int, int] | None = None) -> list[tuple[int, int, int, int]]:
    """Boxes (left, top, right, bottom) around email addresses, phone numbers, IPv4 addresses and long
    number sequences (12 or more digits, for example card or identity numbers) in recognised text.

    Words are matched line by line, so ``+33 6 12 34 56 78`` or ``4111 1111 1111 1111`` written as several
    words gives one box around all of them. Ordinary text, dates, times, prices, versions and short
    numbers are left alone. ``pad`` is the smallest margin added around a box, in pixels (``padded`` may
    add more for tall text); pass the image ``size`` to keep the boxes inside the picture.
    The result is sorted from top to bottom, then left to right.
    """
    limit = size or _UNBOUNDED
    lines: dict[int, list[Word]] = {}
    for word in words:
        if word.text.strip():
            lines.setdefault(word.line, []).append(word)
    found: set[tuple[int, int, int, int]] = set()
    for line_words in lines.values():
        line_words.sort(key=lambda w: w.box[0])
        text, positions = _line_text(line_words)
        spans = [m.span() for pattern in (_EMAIL, _IPV4, _LONG) for m in pattern.finditer(text)]
        spans += _phone_spans(text)
        for start, end in _merged(spans):
            hit = [w for w, (a, b) in zip(line_words, positions) if a < end and b > start]
            if not hit:
                continue
            box = (min(w.box[0] for w in hit), min(w.box[1] for w in hit),
                   max(w.box[2] for w in hit), max(w.box[3] for w in hit))
            left, top, right, bottom = padded(box, limit, float(pad))
            found.add((math.floor(left), math.floor(top), math.ceil(right), math.ceil(bottom)))
    return sorted(found, key=lambda b: (b[1], b[0]))


# Windows side ---------------------------------------------------------------

_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ocr")
_engine = None  # created on, and only used from, the worker thread


def available() -> bool:
    """True on Windows. Whether an OCR language is installed is only known when a run starts."""
    return IS_WINDOWS


def recognize_async(image: Image.Image) -> Future:
    """Start recognising ``image``. The future resolves to ``list[Word]`` or raises ``Unavailable``."""
    return _pool.submit(recognize, image)


def recognize(image: Image.Image) -> list[Word]:
    """Blocking recognition. Prefer ``recognize_async`` from an interface thread."""
    if not IS_WINDOWS:
        raise Unavailable("Text recognition needs Windows 10 or 11.")
    try:
        from winrt.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.storage.streams import DataWriter
    except ImportError as error:
        raise Unavailable("The offline text recognition packages are missing. "
                          "Install them with: pip install -r requirements.txt") from error
    try:
        engine = _get_engine(OcrEngine)
        limit = int(OcrEngine.max_image_dimension)
        prepared, scale = _prepare(image, limit)
        width, height = prepared.size
        red, green, blue = prepared.split()
        data = Image.merge("RGBA", (blue, green, red, Image.new("L", prepared.size, 255))).tobytes()
        writer = DataWriter()
        writer.write_bytes(data)
        bitmap = _bitmap(SoftwareBitmap, BitmapPixelFormat.BGRA8, BitmapAlphaMode.PREMULTIPLIED,
                         writer.detach_buffer(), data, width, height)
        try:
            result = asyncio.run(_recognize(engine, bitmap))
        finally:
            bitmap.close()
    except Unavailable:
        raise
    except Exception as error:  # WinRT errors are plain exceptions carrying an HRESULT
        raise Unavailable(_explain(error)) from error
    words = []
    for index, line in enumerate(result.lines):
        for word in line.words:
            rect = word.bounding_rect
            words.append(Word(str(word.text), (rect.x / scale, rect.y / scale,
                                               (rect.x + rect.width) / scale,
                                               (rect.y + rect.height) / scale), index))
    return words


async def _recognize(engine, bitmap):
    return await engine.recognize_async(bitmap)


def _explain(error: Exception) -> str:
    code = (getattr(error, "winerror", None) or 0) & 0xFFFFFFFF
    if code == 0x80040154:  # REGDB_E_CLASSNOTREG
        return "This Windows installation has no OCR component (Windows.Media.Ocr)."
    detail = f"error 0x{code:08X}" if code else (str(error) or type(error).__name__)
    return f"Windows text recognition failed ({detail})."


def _get_engine(OcrEngine):
    global _engine
    if _engine is None:
        _init_apartment()
        engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:  # none of the user's languages has OCR: try English before giving up
            from winrt.windows.globalization import Language
            engine = OcrEngine.try_create_from_language(Language(FALLBACK_LANGUAGE))
        if engine is None:
            raise Unavailable("Windows has no OCR language installed. Add one in Settings > Time & "
                              "language > Language & region (choose a language with the "
                              "'Optical character recognition' feature).")
        _engine = engine
    return _engine


def _init_apartment() -> None:
    try:
        from winrt.runtime import MTA, init_apartment
        init_apartment(MTA)
    except Exception:
        pass  # already initialised on this thread


def _prepare(image: Image.Image, limit: int) -> tuple[Image.Image, float]:
    """RGB copy of the image, enlarged when that helps and stays within the engine's limits."""
    image = image.convert("RGB")
    width, height = image.size
    scale = UPSCALE if width * height * UPSCALE ** 2 <= UPSCALE_MAX_PIXELS else 1.0
    scale = min(scale, limit / max(width, height))  # the engine refuses very large images
    if scale != 1.0:
        image = image.resize((max(1, round(width * scale)), max(1, round(height * scale))), Image.LANCZOS)
    return image, scale


def _bitmap(SoftwareBitmap, pixel_format, alpha, buffer, data, width, height):
    """Older and newer winrt packages accept different argument shapes: try them in turn."""
    for source in (buffer, data):
        for extra in ((alpha,), ()):
            try:
                return SoftwareBitmap.create_copy_from_buffer(source, pixel_format, width, height, *extra)
            except TypeError:
                continue
    raise Unavailable("This version of the winrt packages cannot create the bitmap. "
                      "Update them with: pip install -U -r requirements.txt")


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    image = Image.open(argv[1])
    started = time.perf_counter()
    try:
        words = recognize(image)
    except Unavailable as error:
        print(f"Unavailable: {error}")
        return 1
    print(f"{len(words)} words in {time.perf_counter() - started:.2f} s (offline, on this machine)")
    for word in words[:40]:
        print(f"  line {word.line:>2}  {tuple(round(v) for v in word.box)}  {word.text}")
    sensitive = find_sensitive_boxes(words, size=image.size)
    print(f"{len(sensitive)} sensitive item(s) that Auto-redact would blur: {sensitive[:10]}")
    if len(argv) > 2:
        sheet = image.convert("RGB")
        draw = ImageDraw.Draw(sheet)
        for word in words:
            draw.rectangle(word.box, outline="#FF2D55", width=2)
        for box in sensitive:
            draw.rectangle(box, outline="#3D8BFF", width=3)
        sheet.save(argv[2])
        print(f"Boxes drawn into {argv[2]}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
