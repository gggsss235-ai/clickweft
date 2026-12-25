"""Shared helpers for the tests. Everything here runs headless and offline."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw  # noqa: E402


def import_recorder():
    """``recorder`` imports pynput, which needs a display on Linux (use ``xvfb-run``)."""
    try:
        import recorder
    except ImportError as error:
        raise unittest.SkipTest(f"pynput needs a display here: {error}")
    return recorder


def make_steps(folder: Path, count: int = 4):
    """Synthetic steps with real PNG files: some clicks, one keyboard step, one Arabic caption."""
    recorder = import_recorder()
    folder.mkdir(parents=True, exist_ok=True)
    specs = [
        ((1920, 1080), (960, 540), "Click 'Save'", "Notepad"),
        ((1280, 720), (1270, 10), "Select 'File' & <b>bold</b> *star*", "Browser"),
        ((960, 540), (480, 270), "انقر على زر الحفظ", "Arabic"),
        ((640, 400), (100, 100), "Press Ctrl+S", "Explorer"),
    ][:count]
    steps = []
    for number, ((width, height), (x, y), caption, title) in enumerate(specs, start=1):
        image = Image.new("RGB", (width, height), (30 + number * 20, 60, 120))
        ImageDraw.Draw(image).rectangle((width // 10, height // 10, width * 9 // 10, height * 9 // 10),
                                        outline="white", width=4)
        path = folder / f"step-{number:04d}.png"
        image.save(path)
        steps.append(recorder.Step(image_path=path, x=x, y=y, screen_x=x, screen_y=y, width=width,
                                   height=height, button="left", caption=caption,
                                   window_title=title, taken_at=f"10:0{number}:00"))
    if count >= 4:
        steps[3].button, steps[3].marker, steps[3].keys = "key", False, "Ctrl+S"
    return steps
