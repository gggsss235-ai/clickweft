import unittest

import helpers

helpers.import_recorder()
try:
    import editor
except ImportError as error:  # no tkinter / customtkinter in this environment
    raise unittest.SkipTest(f"editor needs tkinter: {error}")


class Helpers(unittest.TestCase):
    def test_side_units_respects_both_minimums(self):
        for width in (1100, 1366, 1920, 3840):
            for fraction in (0.0, 0.2, 0.5, 0.74, 0.99, 1.5):
                side = editor.side_units(width, fraction)
                self.assertGreaterEqual(side, editor.SIDE_MIN)
                self.assertGreaterEqual(width - side - 3 * editor.EDGE, editor.FLOW_MIN - 1e-6)
        self.assertAlmostEqual(editor.side_units(1366, 0.5), 683)

    def test_presets_are_ordered(self):
        sizes = [editor.side_units(1366, f) for f in editor.PRESETS.values()]
        self.assertEqual(sizes, sorted(sizes))
        self.assertLess(len(set(round(s) for s in sizes)), len(sizes) + 1)

    def test_fit_scale(self):
        self.assertAlmostEqual(editor.fit_scale((1366, 720), (631, 304)), 304 / 720)
        self.assertAlmostEqual(editor.fit_scale((1000, 1000), (500, 800)), 0.5)
        self.assertEqual(editor.fit_scale((100, 50), (5000, 5000)), editor.PREVIEW_FIT_MAX)

    def test_clamp_origin_keeps_the_view_inside(self):
        image, view = (2000, 1000), (600, 300)
        self.assertEqual(editor.clamp_origin((-50, -9), image, view), (0.0, 0.0))
        self.assertEqual(editor.clamp_origin((5000, 5000), image, view), (1400, 700))
        self.assertEqual(editor.clamp_origin((10, 20), image, view), (10, 20))
        self.assertEqual(editor.clamp_origin((5, 5), (300, 200), (600, 300)), (0.0, 0.0))  # smaller than view

    def test_zoom_keeps_the_point_under_the_cursor(self):
        image, box = (2000, 1000), (600.0, 300.0)
        old, new = 0.3, 1.0
        point = (100.0, -50.0)
        origin = editor.zoom_about(point, old, new, (0.0, 0.0), image, box)
        under_before = ((point[0] + 300) / old, (point[1] + 150) / old)
        under_after = (origin[0] + point[0] + 300, origin[1] + point[1] + 150)
        self.assertAlmostEqual(under_before[0], under_after[0])
        self.assertAlmostEqual(under_before[1], under_after[1])

    def test_zoom_in_then_out_returns_to_the_same_origin(self):
        image, box = (2000, 1000), (600.0, 300.0)
        point = (-120.0, 40.0)
        zoomed = editor.zoom_about(point, 0.3, 1.2, (0.0, 0.0), image, box)
        back = editor.zoom_about(point, 1.2, 0.3, zoomed, image, box)
        self.assertEqual(back, (0.0, 0.0))  # fully zoomed out: the whole picture shows again

    def test_zoom_at_the_corner_never_leaves_the_picture(self):
        image, box = (1366, 720), (631.0, 304.0)
        for point in ((-315, -152), (315, 152), (0, 0)):
            for new in (0.8, 2.0, editor.PREVIEW_ZOOM_MAX):
                x, y = editor.zoom_about(point, 0.42, new, (0.0, 0.0), image, box)
                w, h = min(image[0] * new, box[0]) / new, min(image[1] * new, box[1]) / new
                self.assertTrue(0 <= x <= image[0] - w + 1e-6 and 0 <= y <= image[1] - h + 1e-6, (point, new))


if __name__ == "__main__":
    unittest.main()
