import json
import re
import tempfile
import unittest
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import helpers

helpers.import_recorder()
import exporter  # noqa: E402
import project  # noqa: E402


class Exporters(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.steps = helpers.make_steps(cls.tmp / "steps")

    def test_png_flowchart(self):
        out = exporter.export_png(self.steps, self.tmp / "flow.png", columns=2, title="Flow")
        self.assertTrue(out.exists() and out.stat().st_size > 1000)

    def test_markdown_links_are_relative_and_images_exist(self):
        out = Path(exporter.export_markdown(self.steps, self.tmp / "guide.md", title="Guide"))
        text = out.read_text(encoding="utf-8")
        links = re.findall(r"\]\(([^)]+\.png)\)", text)
        self.assertEqual(len(links), len(self.steps))
        for link in links:
            self.assertFalse(link.startswith(("/", "http")), link)
            self.assertTrue((out.parent / Path(link.replace("%20", " "))).exists(), link)
        self.assertIn("Ctrl+S", text)

    def test_pdf_is_a_well_formed_a4_document(self):
        out = Path(exporter.export_pdf(self.steps, self.tmp / "guide.pdf", title="Guide"))
        data = out.read_bytes()
        self.assertTrue(data.startswith(b"%PDF-") and data.rstrip().endswith(b"%%EOF"))
        self.assertGreaterEqual(data.count(b"/Type /Page\n") + data.count(b"/Type /Page "), 1)

    def test_html_is_self_contained_and_escapes_markup(self):
        out = Path(exporter.export_html(self.steps, self.tmp / "guide.html", title="</script><b>x</b>"))
        text = out.read_text(encoding="utf-8")
        self.assertNotRegex(text, r"""(src|href)=["']https?://""")  # nothing is fetched
        self.assertNotIn("</script><b>", text)
        data = json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>', text, re.S).group(1))
        steps = data["steps"] if isinstance(data, dict) else data
        self.assertEqual(steps[-1]["keys"], ["Ctrl", "S"])
        self.assertEqual(steps[0]["keys"], [])

    def test_drawio_is_valid_xml_with_embedded_images_and_linked_arrows(self):
        out = Path(exporter.export_drawio(self.steps, self.tmp / "flow.drawio", title="Flow"))
        root = ET.parse(out).getroot()
        cells = list(root.iter("mxCell"))
        edges = [c for c in cells if c.get("edge") == "1"]
        self.assertEqual(len(edges), len(self.steps) - 1)
        self.assertTrue(all(c.get("source") and c.get("target") for c in edges))
        self.assertIn("data:image/png", out.read_text(encoding="utf-8"))

    def test_docx_is_a_valid_package(self):
        out = Path(exporter.export_docx(self.steps, self.tmp / "guide.docx", title="Guide <&>"))
        with zipfile.ZipFile(out) as package:
            self.assertIsNone(package.testzip())
            names = package.namelist()
            self.assertEqual(names[0], "[Content_Types].xml")
            for name in names:
                if name.endswith((".xml", ".rels")):
                    ET.fromstring(package.read(name))  # every part is well-formed
            document = package.read("word/document.xml").decode("utf-8")
            relations = package.read("word/_rels/document.xml.rels").decode("utf-8")
        self.assertEqual(document.count("<wp:inline"), len(self.steps))
        self.assertEqual(sum(1 for n in names if n.startswith("word/media/")), len(self.steps))
        self.assertIn("Guide &lt;&amp;&gt;", document)  # markup in the title cannot break the file
        self.assertEqual(document.count("<w:bidi/>"), 1)  # only the Arabic caption is right to left
        for number in range(1, len(self.steps) + 1):
            self.assertIn(f"step-{number}.png", relations)
        self.assertFalse(list(self.tmp.glob("*.tmp")))

    def test_every_exporter_refuses_an_empty_journey(self):
        for name in ("export_png", "export_markdown", "export_pdf", "export_html", "export_drawio",
                     "export_docx"):
            with self.assertRaises(ValueError, msg=name):
                getattr(exporter, name)([], self.tmp / "empty.out")

    def test_keyboard_steps_show_no_click_marker(self):
        self.assertFalse(exporter.shows_click(self.steps[3]))
        self.assertTrue(exporter.shows_click(self.steps[0]))


class ProjectFiles(unittest.TestCase):
    def test_round_trip_keeps_captions_keys_and_originals(self):
        tmp = Path(tempfile.mkdtemp())
        steps = helpers.make_steps(tmp / "steps")
        original = tmp / "full.png"
        helpers.Image.new("RGB", (3840, 2160), "navy").save(original)
        steps[0].original_path, steps[0].original_x, steps[0].original_y = original, 1900, 1000
        steps[0].width, steps[0].height = 1920, 1080
        target = tmp / "journey.clickweft"
        project.save(steps, target, 2, "My journey")
        folder = tmp / "loaded"
        folder.mkdir()
        loaded, title, columns = project.load(target, folder)
        self.assertEqual((title, columns), ("My journey", 2))
        self.assertEqual([s.caption for s in loaded], [s.caption for s in steps])
        self.assertEqual([s.keys for s in loaded], ["", "", "", "Ctrl+S"])
        self.assertEqual(helpers.Image.open(loaded[0].original_path).size, (3840, 2160))
        self.assertEqual((loaded[0].original_x, loaded[0].original_y), (1900, 1000))

    def test_files_from_before_1_4_still_open(self):
        tmp = Path(tempfile.mkdtemp())
        steps = helpers.make_steps(tmp / "steps", count=1)
        target = tmp / "old.clickweft"
        project.save(steps, target, 3, "Old")
        with zipfile.ZipFile(target) as package:  # strip the fields added in 1.3 and 1.4
            files = {name: package.read(name) for name in package.namelist()}
        journey = json.loads(files["journey.json"])
        for record in journey["steps"]:
            for field in ("keys", "original", "original_x", "original_y"):
                record.pop(field, None)
        files["journey.json"] = json.dumps(journey).encode()
        with zipfile.ZipFile(target, "w") as package:
            for name, data in files.items():
                package.writestr(name, data)
        folder = tmp / "loaded"
        folder.mkdir()
        loaded, title, _ = project.load(target, folder)
        self.assertEqual((title, loaded[0].keys, loaded[0].original_path), ("Old", "", None))


if __name__ == "__main__":
    unittest.main()
