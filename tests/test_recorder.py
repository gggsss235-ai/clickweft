import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path

import helpers
from PIL import Image

recorder = helpers.import_recorder()
import uia  # noqa: E402


class SmartCrop(unittest.TestCase):
    def test_crop_is_centred_on_the_click(self):
        self.assertEqual(recorder.smart_crop_box(1920, 1080, 960, 540), (480, 270, 1440, 810))

    def test_the_box_is_shifted_not_shrunk_at_the_edges(self):
        self.assertEqual(recorder.smart_crop_box(1920, 1080, 10, 10), (0, 0, 960, 540))
        self.assertEqual(recorder.smart_crop_box(1920, 1080, 1915, 1075), (960, 540, 1920, 1080))

    def test_small_or_barely_smaller_images_are_left_alone(self):
        self.assertIsNone(recorder.smart_crop_box(700, 450, 350, 200))
        self.assertIsNone(recorder.smart_crop_box(500, 300, 10, 10))

    def test_the_click_is_always_inside_the_box(self):
        for x, y in [(0, 0), (1919, 1079), (5, 1070), (1000, 3)]:
            left, top, right, bottom = recorder.smart_crop_box(1920, 1080, x, y)
            self.assertTrue(left <= x < right and top <= y < bottom, (x, y))


class Captions(unittest.TestCase):
    def test_controls_become_readable_captions(self):
        self.assertEqual(uia.caption("left", 50000, "Save"), "Click 'Save'")
        self.assertEqual(uia.caption("left", 50011, "File"), "Select 'File'")
        self.assertEqual(uia.caption("left", 50019, "View"), "Select the 'View' tab")
        self.assertEqual(uia.caption("right", 50000, "Save"), "Right-click 'Save'")
        self.assertEqual(uia.caption("double", 50007, "report.docx"), "Double-click 'report.docx'")

    def test_unusable_answers_give_no_caption(self):
        self.assertEqual(uia.caption("left", 50033, "Untitled - Notepad"), "")
        self.assertEqual(uia.caption("left", 50000, ""), "")

    def test_names_are_cleaned_and_shortened(self):
        self.assertEqual(uia.caption("left", 50011, "Save\tCtrl+S"), "Select 'Save'")
        self.assertEqual(uia.caption("left", 50000, "a\n  b"), "Click 'a b'")
        self.assertLess(len(uia.caption("left", 50000, "x" * 200)), 80)


class FakeSession:
    def __init__(self, tree, start):
        self.tree, self.start, self.released = tree, start, []

    def element_at(self, x, y):
        return self.start

    def describe(self, element):
        return self.tree[element][:2]

    def parent(self, element):
        return self.tree[element][2]

    def release(self, element):
        self.released.append(element)


class Resolve(unittest.TestCase):
    def test_a_label_inside_a_button_names_the_button(self):
        tree = {"text": (50020, "Save", "btn"), "btn": (50000, "Save as", "pane"),
                "pane": (50033, "", "win"), "win": (50032, "App", None)}
        session = FakeSession(tree, "text")
        self.assertEqual(uia.resolve(session, 1, 1), (50000, "Save as"))
        self.assertEqual(session.released, ["text", "btn"])

    def test_nothing_useful_gives_none(self):
        session = FakeSession({"pane": (50033, "", "win"), "win": (50032, "Win", None)}, "pane")
        self.assertIsNone(uia.resolve(session, 0, 0))
        self.assertEqual(set(session.released), {"pane", "win"})  # every COM object is released

    def test_off_windows_the_probe_is_disabled_and_never_blocks(self):
        if recorder.IS_WINDOWS:
            self.skipTest("this checks the non-Windows fallback")
        self.assertIsNone(uia.Probe().submit(1, 2))


class Answer:
    def __init__(self, value, ready=True):
        self.value, self.done = value, threading.Event()
        if ready:
            self.done.set()

    def result(self, timeout):
        return self.value if self.done.wait(timeout) else None


class WriterThread(unittest.TestCase):
    """Feeds the writer jobs exactly as the hook threads would and reads back the steps."""

    SIZE = (1920, 1080)

    def run_jobs(self, jobs_list):
        instance, jobs, folder = recorder.Recorder(), queue.Queue(), Path(tempfile.mkdtemp())
        for job in jobs_list:
            jobs.put(job)
        jobs.put(None)
        started = time.time()
        instance._write_loop(jobs, folder)
        events = []
        while not instance.events.empty():
            events.append(instance.events.get())
        failures = [e for e in events if isinstance(e, recorder.Failed)]
        self.assertFalse(failures, failures)
        steps = [e for e in events if isinstance(e, recorder.Finished)][0].steps
        return steps, time.time() - started

    def pixels(self):
        return bytes([30, 60, 90, 0]) * (self.SIZE[0] * self.SIZE[1])

    def test_clicks_get_captions_smart_crop_and_double_click_labels(self):
        px, size = self.pixels(), self.SIZE
        steps, took = self.run_jobs([
            (size, px, 960, 540, 960, 540, "left", "App", Answer((50000, "Save")), True, ""),
            (size, px, 100, 100, 100, 100, "right", "", None, False, ""),
            "double",
            (size, px, 5, 5, 5, 5, "left", "Win", Answer(None, ready=False), True, ""),
            "double",
        ])
        first, second, third = steps
        self.assertEqual(first.caption, "Click 'Save'")
        self.assertEqual((first.width, first.height, first.x, first.y), (960, 540, 480, 270))
        self.assertEqual(Image.open(first.original_path).size, size)  # the full capture is kept
        self.assertEqual((first.original_x, first.original_y), (960, 540))
        self.assertIsNone(second.original_path)
        self.assertEqual((second.button, second.caption), ("double", "Double-click at (100, 100)"))
        self.assertEqual(third.caption, "Double-click in “Win”")  # the lookup never answered
        self.assertLess(took, 2.5)  # a silent lookup must not stall the writer

    def test_keyboard_steps_keep_the_whole_frame_and_have_no_click_marker(self):
        px, size = self.pixels(), self.SIZE
        steps, _ = self.run_jobs([
            (size, px, 700, 400, 700, 400, "key", "Editor", None, False, "Ctrl+S"),
            (size, px, 960, 540, 960, 540, "left", "Editor", None, True, ""),
        ])
        key_step, click = steps
        self.assertEqual((key_step.caption, key_step.keys, key_step.button), ("Press Ctrl+S", "Ctrl+S", "key"))
        self.assertFalse(key_step.marker)
        self.assertEqual((key_step.width, key_step.height), size)
        self.assertIsNone(key_step.original_path)
        self.assertTrue(click.marker and click.keys == "")


class CaptureRegion(unittest.TestCase):
    MONITORS = [{"left": 0, "top": 0, "width": 3840, "height": 1080},
                {"left": 0, "top": 0, "width": 1920, "height": 1080},
                {"left": 1920, "top": 0, "width": 1920, "height": 1080}]

    def test_window_mode_crops_to_the_window_under_the_click(self):
        region = recorder._capture_region(self.MONITORS, 500, 400, recorder.CaptureMode.WINDOW,
                                          (100, 100, 900, 700))
        self.assertEqual((region["left"], region["top"], region["width"], region["height"]),
                         (100, 100, 800, 600))

    def test_a_click_outside_the_window_falls_back_to_its_monitor(self):
        region = recorder._capture_region(self.MONITORS, 2500, 400, recorder.CaptureMode.WINDOW,
                                          (100, 100, 900, 700))
        self.assertEqual((region["left"], region["width"]), (1920, 1920))

    def test_a_keyboard_step_captures_the_focused_window_wherever_the_pointer_is(self):
        region = recorder._capture_region(self.MONITORS, 2500, 400, recorder.CaptureMode.WINDOW,
                                          (100, 100, 900, 700), pointer_inside=False)
        self.assertEqual((region["left"], region["top"], region["width"], region["height"]),
                         (100, 100, 800, 600))


if __name__ == "__main__":
    unittest.main()
