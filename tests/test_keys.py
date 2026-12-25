import unittest
from types import SimpleNamespace as Key

import helpers  # noqa: F401  (puts the project on sys.path)
import keys


def special(name):
    return Key(name=name)


def char(character, vk=None):
    return Key(char=character, vk=vk)


class Typist:
    """Presses keys on a Tracker the way a keyboard would: modifiers down, key, all released."""

    def __init__(self, physical=None):
        self.tracker = keys.Tracker(physical)

    def chord(self, *modifiers, key):
        for name in modifiers:
            self.tracker.press(special(name))
        label = self.tracker.press(key)
        self.tracker.release(key)
        for name in reversed(modifiers):
            self.tracker.release(special(name))
        return label


class ShortcutLabels(unittest.TestCase):
    def setUp(self):
        self.typist = Typist()

    def test_ctrl_letter_uses_the_key_code_when_the_character_is_a_control_code(self):
        self.assertEqual(self.typist.chord("ctrl_l", key=char("\x13", 0x53)), "Ctrl+S")

    def test_modifier_order_does_not_depend_on_press_order(self):
        self.assertEqual(self.typist.chord("shift", "ctrl_r", key=char("\x13", 0x53)), "Ctrl+Shift+S")
        self.assertEqual(self.typist.chord("cmd", "alt_l", "ctrl_l", key=char("\x18", 0x58)),
                         "Ctrl+Alt+Win+X")

    def test_function_keys_count_without_a_modifier(self):
        self.assertEqual(self.typist.chord(key=special("f5")), "F5")
        self.assertEqual(self.typist.chord("shift", key=special("f12")), "Shift+F12")

    def test_named_keys(self):
        self.assertEqual(self.typist.chord("alt_l", key=special("tab")), "Alt+Tab")
        self.assertEqual(self.typist.chord("alt_l", key=special("left")), "Alt+Left")
        self.assertEqual(self.typist.chord("ctrl_l", key=special("page_down")), "Ctrl+Page Down")

    def test_digits_and_punctuation_from_key_codes(self):
        self.assertEqual(self.typist.chord("ctrl_l", key=char(None, 0x31)), "Ctrl+1")
        self.assertEqual(self.typist.chord("ctrl_l", key=char(None, 0xBB)), "Ctrl++")
        self.assertEqual(self.typist.chord("ctrl_l", key=char(None, 0xBD)), "Ctrl+-")

    def test_parts_keep_the_plus_key(self):
        self.assertEqual(keys.parts("Ctrl+Shift+S"), ["Ctrl", "Shift", "S"])
        self.assertEqual(keys.parts("Ctrl++"), ["Ctrl", "+"])
        self.assertEqual(keys.parts("+"), ["+"])
        self.assertEqual(keys.parts(""), [])


class NothingElseIsRecorded(unittest.TestCase):
    def setUp(self):
        self.typist = Typist()

    def test_typing_is_never_reported(self):
        for letter in "hello world 123":
            self.assertIsNone(self.typist.chord(key=char(letter, ord(letter.upper()))))

    def test_shift_alone_only_types_capitals(self):
        self.assertIsNone(self.typist.chord("shift", key=char("A", 0x41)))

    def test_plain_special_keys_are_ignored(self):
        for name in ("enter", "esc", "space", "tab", "backspace", "left"):
            self.assertIsNone(self.typist.chord(key=special(name)))

    def test_media_keys_are_ignored(self):
        self.assertIsNone(self.typist.chord("ctrl_l", key=special("media_play_pause")))

    def test_altgr_characters_are_typing_not_shortcuts(self):
        # AltGr arrives as Ctrl+Alt, and the key then produces a printable character.
        self.assertIsNone(self.typist.chord("ctrl_l", "alt_r", key=char("@", 0x51)))
        self.assertIsNone(self.typist.chord("ctrl_l", "alt_r", key=char("€", 0x45)))

    def test_a_real_ctrl_alt_shortcut_still_counts(self):
        self.assertEqual(self.typist.chord("ctrl_l", "alt_l", key=char("\x13", 0x53)), "Ctrl+Alt+S")
        self.assertEqual(self.typist.chord("ctrl_l", "alt_l", key=special("delete")), "Ctrl+Alt+Delete")

    def test_the_apps_own_hotkeys_are_not_steps(self):
        self.assertIsNone(self.typist.chord("ctrl_l", "shift", key=special("f9")))
        self.assertIsNone(self.typist.chord("ctrl_l", "shift", key=special("f10")))
        self.assertEqual(self.typist.chord("ctrl_l", key=special("f9")), "Ctrl+F9")


class HeldKeys(unittest.TestCase):
    def test_auto_repeat_is_one_step(self):
        tracker = keys.Tracker()
        tracker.press(special("ctrl_l"))
        z = char("\x1a", 0x5A)
        labels = [tracker.press(z) for _ in range(5)]
        self.assertEqual(labels, ["Ctrl+Z", None, None, None, None])
        tracker.release(z)
        self.assertEqual(tracker.press(z), "Ctrl+Z")  # pressed again after a release

    def test_a_lost_modifier_release_cannot_turn_typing_into_shortcuts(self):
        down = {"Win"}
        typist = Typist(physical=lambda name: name in down)
        typist.tracker.press(special("cmd_l"))  # Win+L: the release is swallowed by the lock screen
        down.clear()
        for letter in "abc":
            self.assertIsNone(typist.chord(key=char(letter, ord(letter.upper()))))

    def test_reset_forgets_everything(self):
        tracker = keys.Tracker()
        tracker.press(special("ctrl_l"))
        tracker.reset()
        self.assertIsNone(tracker.press(char("s", 0x53)))


if __name__ == "__main__":
    unittest.main()
