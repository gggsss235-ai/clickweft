"""Tests for the pure text rules of Auto-redact (no Windows, no display, no OCR engine needed)."""
import unittest

import helpers  # noqa: F401  (puts the project on sys.path)
import ocr


def line(*texts, y=10, h=12, number=0, x=10, gap=4, width=7):
    """Words laid out left to right on one text line, like OCR output."""
    words = []
    for text in texts:
        right = x + len(text) * width
        words.append(ocr.Word(text, (x, y, right, y + h), number))
        x = right + gap
    return words


def sensitive(*texts, **kwargs):
    return ocr.find_sensitive_boxes(line(*texts, **kwargs))


class Detected(unittest.TestCase):
    def test_email(self):
        for text in ("name@domain.com", "NAME.Last+tag@Mail.Example.co.uk", "a_b-c@x.io"):
            self.assertEqual(len(sensitive("write", "to", text, "now")), 1, text)

    def test_email_box_covers_only_the_address(self):
        (left, top, right, bottom), = sensitive("write", "to", "name@domain.com", "now")
        # "write" 10..45, "to" 49..63, address 67..172, "now" 176..197
        self.assertEqual((left, right), (67 - 4, 172 + 4))

    def test_email_split_by_the_recogniser(self):
        for pieces in (("name", "@", "domain.com"), ("name@", "domain.com"), ("name", "@domain.com"),
                       ("name@domain", ".com")):
            boxes = sensitive("mail", *pieces)
            self.assertEqual(len(boxes), 1, pieces)
            self.assertEqual(boxes[0][0], 10 + 4 * 7 + 4 - 4, pieces)  # starts at "name", not at "mail"

    def test_phone_numbers(self):
        cases = (("+33", "6", "12", "34", "56", "78"), ("+213", "555", "12", "34", "56"), ("+1-555-123-4567",),
                 ("(555)", "123-4567"), ("555-123-4567",), ("555", "123", "4567"), ("0555", "12", "34", "56"),
                 ("0555123456",), ("06.12.34.56.78",), ("020", "7946", "0958"), ("0555-12-34-56",))
        for pieces in cases:
            boxes = sensitive("Tel", *pieces)
            self.assertEqual(len(boxes), 1, pieces)
            self.assertGreaterEqual(boxes[0][0], 10 + 3 * 7, pieces)  # the "Tel" label is not inside the box

    def test_ipv4(self):
        for text in ("192.168.1.1", "10.0.0.255", "8.8.8.8:53", "192.168.100.254"):
            self.assertEqual(len(sensitive("Server", text)), 1, text)

    def test_long_numbers(self):
        cases = (("4111", "1111", "1111", "1111"), ("4111-1111-1111-1111",), ("123456789012",),
                 ("123456789012345678",), ("1234", "567890", "12345"), ("12345678901234567890",))
        for pieces in cases:
            self.assertEqual(len(sensitive("Card", *pieces)), 1, pieces)

    def test_several_items_on_one_line(self):
        boxes = sensitive("a@b.com", "from", "192.168.1.1", "and", "0555123456")
        self.assertEqual(len(boxes), 3)
        self.assertEqual(boxes, sorted(boxes, key=lambda b: (b[1], b[0])))

    def test_one_box_when_two_rules_match_the_same_text(self):
        self.assertEqual(len(sensitive("0555123456789")), 1)  # phone-like and long
        self.assertEqual(len(sensitive("4111", "1111", "1111", "1111")), 1)

    def test_items_on_different_lines(self):
        words = line("a@b.com", y=10, number=0) + line("192.168.1.1", y=40, number=1)
        boxes = ocr.find_sensitive_boxes(words)
        self.assertEqual(len(boxes), 2)
        self.assertLess(boxes[0][1], boxes[1][1])

    def test_a_date_next_to_a_phone_number_does_not_hide_the_phone(self):
        self.assertEqual(len(sensitive("Called", "24.12.2026", "0555", "12", "34", "56")), 1)


class Ignored(unittest.TestCase):
    def test_ordinary_text(self):
        for words in (("File", "Edit", "View", "Help"), ("Save", "as…"), ("Click", "Save", "to", "continue"),
                      ("user@localhost",), ("@mention",), ("name@",), ("e-mail:", "none"), ("",)):
            self.assertEqual(sensitive(*words), [], words)

    def test_dates_and_times(self):
        for text in ("10:30", "10:30:15", "24/12/2026", "2026-12-24", "24-12-2026", "24.12.2026", "12/24/26",
                     "2026-12-24T10:30:15"):
            self.assertEqual(sensitive("Due", text), [], text)
        self.assertEqual(sensitive("24", "12", "2026"), [])

    def test_prices_and_amounts(self):
        for words in (("$1,234.56",), ("12.99",), ("€", "1.299,00"), ("1", "234", "567"), ("12", "345", "678"),
                      ("99%",), ("3", "x", "1000")):
            self.assertEqual(sensitive("Total", *words), [], words)

    def test_short_and_plain_numbers(self):
        for text in ("12345", "1234567", "123456789", "12345678901", "2019-2024", "1000-2000", "v2.4.1", "1.2.3",
                     "10.0.19045.3693", "256.1.1.1", "300.300.300.300", "1.2.3.4.5"):
            self.assertEqual(sensitive("Build", text), [], text)
        self.assertEqual(sensitive("Page", "12", "of", "340"), [])

    def test_the_thousands_grouping_of_a_big_number_is_not_a_phone(self):
        self.assertEqual(sensitive("Revenue", "12", "345", "678"), [])


class Layout(unittest.TestCase):
    def test_columns_far_apart_are_not_joined(self):
        left = line("4111", "1111", x=10)
        right = line("1111", "1111", x=600)  # a different column of the same text line
        self.assertEqual(ocr.find_sensitive_boxes(left + right), [])
        self.assertEqual(len(ocr.find_sensitive_boxes(line("4111", "1111") + line("1111", "1111", x=74))), 1)  # same words, normal spacing

    def test_a_number_split_over_two_lines_is_not_joined(self):
        words = line("4111", "1111", y=10, number=0) + line("1111", "1111", y=40, number=1)
        self.assertEqual(ocr.find_sensitive_boxes(words), [])

    def test_words_out_of_order_and_empty_input(self):
        words = line("Tel", "0555", "12", "34", "56")
        self.assertEqual(ocr.find_sensitive_boxes(list(reversed(words))), ocr.find_sensitive_boxes(words))
        self.assertEqual(ocr.find_sensitive_boxes([]), [])

    def test_the_box_covers_every_word_of_the_match(self):
        words = line("+33", "6", "12", "34", "56", "78")
        (left, top, right, bottom), = ocr.find_sensitive_boxes(words)
        self.assertLessEqual(left, words[0].box[0])
        self.assertGreaterEqual(right, words[-1].box[2])
        self.assertLessEqual(top, words[0].box[1])
        self.assertGreaterEqual(bottom, words[0].box[3])


class Padding(unittest.TestCase):
    def test_default_margin_is_four_pixels(self):
        words = [ocr.Word("a@b.com", (100, 50, 200, 62), 0)]
        self.assertEqual(ocr.find_sensitive_boxes(words), [(96, 46, 204, 66)])

    def test_margin_grows_with_tall_text_and_can_be_set(self):
        tall = [ocr.Word("a@b.com", (100, 50, 300, 150), 0)]  # 12 % of 100 px = 12 px
        self.assertEqual(ocr.find_sensitive_boxes(tall), [(88, 38, 312, 162)])
        small = [ocr.Word("a@b.com", (100, 50, 200, 62), 0)]
        self.assertEqual(ocr.find_sensitive_boxes(small, pad=10), [(90, 40, 210, 72)])

    def test_boxes_stay_inside_the_picture_when_a_size_is_given(self):
        words = [ocr.Word("a@b.com", (2, 1, 98, 13), 0)]
        self.assertEqual(ocr.find_sensitive_boxes(words, size=(100, 15)), [(0, 0, 100, 15)])
        self.assertEqual(ocr.find_sensitive_boxes(words), [(0, 0, 102, 17)])  # never negative

    def test_results_are_integers(self):
        words = [ocr.Word("a@b.com", (10.4, 20.6, 90.2, 33.3), 0)]
        for value in ocr.find_sensitive_boxes(words)[0]:
            self.assertIsInstance(value, int)

    def test_padded_default_is_unchanged_for_smart_blur(self):
        # 12 % of a 12 px line is 1.44, so the 2 px minimum applies
        self.assertEqual(ocr.padded((10, 10, 50, 22), (100, 100)), (8.0, 8.0, 52.0, 24.0))
        self.assertEqual(ocr.padded((10, 10, 50, 22), (100, 100), 5.0), (5.0, 5.0, 55.0, 27.0))


if __name__ == "__main__":
    unittest.main()
