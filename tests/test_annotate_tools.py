"""Magnifier and numbered-pin painting: pure Pillow code, no window needed."""

import math
import unittest

import helpers

helpers.import_recorder()
try:
    import annotate as an
except ImportError as error:  # no tkinter / customtkinter in this environment
    raise unittest.SkipTest(f"annotate needs tkinter: {error}")

from PIL import Image, ImageChops, ImageDraw  # noqa: E402


def pattern(size=(400, 300)) -> Image.Image:
    """A picture with fine detail (a one-pixel grid and a coloured block) to see magnification in."""
    img = Image.new("RGB", size, (40, 50, 70))
    draw = ImageDraw.Draw(img)
    for x in range(0, size[0], 10):
        draw.line((x, 0, x, size[1]), fill=(90, 100, 120))
    for y in range(0, size[1], 10):
        draw.line((0, y, size[0], y), fill=(90, 100, 120))
    draw.rectangle((190, 140, 210, 160), fill=(250, 200, 20))
    return img


def changed_box(a: Image.Image, b: Image.Image):
    return ImageChops.difference(a, b).getbbox()


class Loupe(unittest.TestCase):
    def op(self, centre=(200, 150), radius=60.0, color="#7C8CFF", width=4.0):
        return an.Op("loupe", [centre, (centre[0] + radius, centre[1])], color, width)

    def test_lens_shows_the_centre_magnified(self):
        base = pattern()
        out = base.copy()
        an.paint(out, self.op())
        # the 20 px block at the centre becomes 40 px wide inside the lens
        row = [out.getpixel((x, 150)) for x in range(150, 251)]
        block = [x for x, pixel in zip(range(150, 251), row) if pixel[0] > 200 and pixel[2] < 80]
        self.assertAlmostEqual(max(block) - min(block) + 1, 2 * 21, delta=3)
        self.assertEqual(base.getpixel((200, 150)), (250, 200, 20))

    def test_only_the_circle_and_its_shadow_change(self):
        base = pattern()
        out = base.copy()
        an.paint(out, self.op(radius=50.0, width=4.0))
        left, top, right, bottom = changed_box(base, out)
        self.assertGreaterEqual(left, 200 - 50 - 4 - 14)
        self.assertLessEqual(right, 200 + 50 + 4 + 14)
        self.assertGreaterEqual(top, 150 - 50 - 4 - 14)
        self.assertLessEqual(bottom, 150 + 50 + 4 + 18)
        self.assertEqual(out.getpixel((10, 10)), base.getpixel((10, 10)))

    def test_border_uses_the_chosen_colour(self):
        out = pattern()
        an.paint(out, self.op(radius=50.0, width=6.0, color="#FF5C7A"))
        pixel = out.getpixel((200 + 50 + 3, 150))  # in the middle of the ring
        self.assertEqual(pixel, (0xFF, 0x5C, 0x7A))

    def test_edges_are_antialiased_and_round(self):
        base = Image.new("RGB", (300, 300), (0, 0, 0))
        out = base.copy()
        an.paint(out, an.Op("loupe", [(150, 150), (200, 150)], "#FF0000", 3.0))
        levels = set()
        for x in range(90, 211):
            for y in range(90, 211):
                if 52.0 <= math.hypot(x + 0.5 - 150, y + 0.5 - 150) <= 54.0:  # the outer edge of the ring
                    levels.add(out.getpixel((x, y))[0])
        self.assertGreater(len(levels), 8)  # many coverage levels, not a jagged two-colour edge
        a, b = out.getpixel((150 + 54, 150)), out.getpixel((150 - 55, 150))
        self.assertLess(abs(a[0] - b[0]), 60)  # round: the same on both sides

    def test_near_the_edge_is_clipped_without_black_bands(self):
        base = pattern()
        out = base.copy()
        an.paint(out, self.op(centre=(5, 5), radius=60.0))
        self.assertEqual(out.size, base.size)
        for point in ((20, 5), (5, 20), (30, 30)):  # inside the lens, beyond the picture's own edge
            self.assertNotEqual(out.getpixel(point), (0, 0, 0))
        an.paint(out, self.op(centre=(-300, -300), radius=20.0))  # entirely outside: nothing happens
        an.paint(out, an.Op("loupe", [(100, 100), (100, 100)], "#FF0000", 4.0))  # zero radius: ignored

    def test_a_blur_added_later_also_blurs_the_lens(self):
        base = pattern()
        loupe = self.op(radius=60.0)
        hide = an.Op("hide", [(150, 100), (250, 200)], width=12.0)
        before, after = an.render(base, [loupe, hide]), an.render(base, [hide, loupe])
        self.assertEqual(before.tobytes(), after.tobytes())  # order of the edit list is irrelevant
        sharp = an.render(base, [loupe])
        self.assertNotEqual(sharp.tobytes(), before.tobytes())
        # the lens shows the mosaic, so the yellow block is no longer a crisp 42 px band
        row = [before.getpixel((x, 150)) for x in range(150, 251)]
        edges = sum(1 for a, b in zip(row, row[1:]) if abs(a[0] - b[0]) > 80)
        self.assertLessEqual(edges, 4)

    def test_scaled_keeps_the_zoom(self):
        op = self.op(radius=40.0, width=3.0)
        half = an.scaled(op, 0.5)
        self.assertEqual(half.points[1], (half.points[0][0] + 20.0, half.points[0][1]))
        base = pattern((800, 600))
        small, big = base.resize((400, 300), Image.LANCZOS), base.copy()
        an.paint(big, an.Op("loupe", [(400, 300), (480, 300)], "#7C8CFF", 6.0))
        an.paint(small, an.scaled(an.Op("loupe", [(400, 300), (480, 300)], "#7C8CFF", 6.0), 0.5))
        reduced = big.resize((400, 300), Image.LANCZOS)
        diff = ImageChops.difference(reduced, small).convert("L")
        self.assertLess(sum(diff.tobytes()) / (400 * 300), 6)


class Pin(unittest.TestCase):
    def op(self, number="1", centre=(200.0, 150.0), radius=17.0, color="#FF3B5C"):
        return an.Op("pin", [centre], color, radius, text=number)

    def test_disc_ring_and_number(self):
        base = pattern()
        out = base.copy()
        an.paint(out, self.op())
        self.assertEqual(out.getpixel((200 + 11, 150 + 7)), (0xFF, 0x3B, 0x5C))  # fill, off the digit
        ring = out.getpixel((200 + 16, 150))  # inside the light ring
        self.assertGreater(min(ring), 180)
        self.assertEqual(out.getpixel((200 + 17 + 10, 150)), base.getpixel((200 + 17 + 10, 150)))  # far away: untouched
        # the digit is light and sits in the middle
        centre = [out.getpixel((x, y)) for x in range(194, 207) for y in range(142, 159)]
        self.assertTrue(any(min(p) > 200 for p in centre))

    def test_number_is_centred(self):
        out = Image.new("RGB", (120, 120), (0, 0, 0))
        an.paint(out, self.op("8", (60.0, 60.0), 30.0, "#222222"))
        light = [(x, y) for x in range(40, 81) for y in range(40, 81) if min(out.getpixel((x, y))) > 150]
        xs, ys = [p[0] for p in light], [p[1] for p in light]
        self.assertAlmostEqual((min(xs) + max(xs)) / 2, 60, delta=2.5)
        self.assertAlmostEqual((min(ys) + max(ys)) / 2, 60, delta=2.5)

    def test_long_numbers_stay_inside_the_disc(self):
        with_text = Image.new("RGB", (200, 120), (0, 0, 0))
        without = with_text.copy()
        an.paint(with_text, self.op("128", (100.0, 60.0), 20.0, "#444444"))
        an.paint(without, self.op("", (100.0, 60.0), 20.0, "#444444"))
        left, top, right, bottom = changed_box(with_text, without)  # exactly the digits
        inner = 20.0 - 20.0 * 0.14  # radius of the coloured disc
        for x, y in ((left, top), (right, top), (left, bottom), (right, bottom)):
            self.assertLess(math.hypot(x - 100, y - 60), inner)

    def test_light_fill_gets_dark_text(self):
        out = Image.new("RGB", (100, 100), (0, 0, 0))
        an.paint(out, self.op("5", (50.0, 50.0), 28.0, "#FFD60A"))
        dark = [p for x in range(40, 61) for y in range(38, 63) if max(p := out.getpixel((x, y))) < 90]
        self.assertTrue(dark)

    def test_size_follows_the_radius(self):
        base = pattern()
        areas = []
        for radius in (11.0, 17.0, 27.0):
            out = base.copy()
            an.paint(out, self.op(radius=radius))
            left, top, right, bottom = changed_box(base, out)
            areas.append(right - left)
        self.assertEqual(areas, sorted(areas))
        self.assertGreater(areas[2], areas[0] * 1.8)

    def test_edge_pin_is_clipped(self):
        out = pattern()
        an.paint(out, self.op(centre=(1.0, 1.0)))
        an.paint(out, self.op(centre=(399.0, 299.0)))
        an.paint(out, self.op(centre=(-200.0, 50.0)))
        self.assertEqual(out.size, (400, 300))


class Order(unittest.TestCase):
    def test_overlays_go_last_loupes_before_pins(self):
        base = pattern()
        ops = [an.Op("pin", [(200.0, 150.0)], "#FF3B5C", 17.0, text="1"),
               an.Op("box", [(120, 90), (280, 210)], "#33FF99", 4.0),
               an.Op("loupe", [(200, 150), (260, 150)], "#7C8CFF", 4.0)]
        a = an.render(base, ops)
        b = an.render(base, [ops[1], ops[2], ops[0]])
        self.assertEqual(a.tobytes(), b.tobytes())
        self.assertEqual(a.getpixel((200 + 11, 150 + 7)), (0xFF, 0x3B, 0x5C))  # the pin is above the lens

    def test_render_does_not_touch_its_input(self):
        base = pattern()
        copy = base.copy()
        an.render(base, [an.Op("loupe", [(200, 150), (260, 150)], "#7C8CFF", 4.0)])
        self.assertEqual(base.tobytes(), copy.tobytes())

    def test_tools_are_registered(self):
        ids = [tool for tool, _ in an.TOOLS]
        for tool in ("loupe", "pin"):
            self.assertIn(tool, ids)
            self.assertIn(tool, an.HINTS)
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(an.OVERLAYS, ("loupe", "pin"))


class CropHelper(unittest.TestCase):
    def test_crop_clamped_matches_crop_inside_and_repeats_edges_outside(self):
        img = pattern()
        self.assertEqual(an._crop_clamped(img, (10, 10, 50, 40)).tobytes(),
                         img.crop((10, 10, 50, 40)).tobytes())
        out = an._crop_clamped(img, (-5, -5, 20, 20))
        self.assertEqual(out.size, (25, 25))
        self.assertEqual(out.getpixel((0, 0)), img.getpixel((0, 0)))
        self.assertEqual(out.getpixel((0, 10)), img.getpixel((0, 5)))
        out = an._crop_clamped(img, (390, 290, 420, 330))
        self.assertEqual(out.getpixel((29, 39)), img.getpixel((399, 299)))


if __name__ == "__main__":
    unittest.main()
