import json
import os
import tempfile
import unittest
from pathlib import Path

import helpers  # noqa: F401  (puts the project on sys.path)
import prefs


class Prefs(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.old = os.environ.get("CLICKWEFT_CONFIG_DIR")
        os.environ["CLICKWEFT_CONFIG_DIR"] = str(self.tmp / "cfg")

    def tearDown(self):
        if self.old is None:
            os.environ.pop("CLICKWEFT_CONFIG_DIR", None)
        else:
            os.environ["CLICKWEFT_CONFIG_DIR"] = self.old

    def test_folder_override_and_default_when_nothing_saved(self):
        self.assertEqual(prefs.folder(), self.tmp / "cfg")
        self.assertEqual(prefs.load(), {})
        self.assertEqual(prefs.number("side_fraction", 0.5, 0.2, 0.8), 0.5)

    def test_round_trip_creates_the_folder_and_merges(self):
        prefs.update(side_fraction=0.7)
        prefs.update(other=1)
        self.assertEqual(json.loads((self.tmp / "cfg" / prefs.FILE_NAME).read_text()),
                         {"side_fraction": 0.7, "other": 1})
        self.assertEqual(prefs.number("side_fraction", 0.5, 0.2, 0.8), 0.7)
        self.assertFalse((self.tmp / "cfg" / (prefs.FILE_NAME + ".tmp")).exists())

    def test_damaged_files_fall_back_to_defaults(self):
        target = self.tmp / "cfg"
        target.mkdir()
        for text in ("{not json", "[1, 2]", '"text"', ""):
            (target / prefs.FILE_NAME).write_text(text)
            self.assertEqual(prefs.load(), {})
            self.assertEqual(prefs.number("side_fraction", 0.5, 0.2, 0.8), 0.5)

    def test_out_of_range_and_wrong_types_are_ignored(self):
        for bad in (0.05, 0.95, "0.5", True, None, [0.5]):
            prefs.update(side_fraction=bad)
            self.assertEqual(prefs.number("side_fraction", 0.5, 0.2, 0.8), 0.5, bad)

    def test_unwritable_location_is_not_an_error(self):
        blocker = self.tmp / "file"
        blocker.write_text("x")
        os.environ["CLICKWEFT_CONFIG_DIR"] = str(blocker / "inside")  # a folder cannot be made here
        prefs.update(side_fraction=0.6)
        self.assertEqual(prefs.number("side_fraction", 0.5, 0.2, 0.8), 0.5)


if __name__ == "__main__":
    unittest.main()
