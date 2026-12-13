import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from scan2paperless import pages


def image(path, ink_rows=0, size=(600, 900)):
    img = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(img)
    for i in range(ink_rows):
        y = 100 + i * 20
        draw.rectangle((100, y, 500, y + 8), fill="black")
    img.save(path, "JPEG")
    return path


class InkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_blank_page(self):
        self.assertLess(pages.ink_share(image(self.dir / "b.jpg")), 0.0005)

    def test_printed_page(self):
        self.assertGreater(pages.ink_share(image(self.dir / "p.jpg", ink_rows=20)), 0.05)

    def test_dark_edges_are_ignored(self):
        img = Image.new("L", (600, 900), 255)
        ImageDraw.Draw(img).rectangle((0, 0, 599, 15), fill=0)  # shadow along the top edge
        img.save(self.dir / "e.png")
        self.assertLess(pages.ink_share(self.dir / "e.png"), 0.002)


def fake_sides(inks, size=(600, 900)):
    paths = [Path(f"page-{i:04d}.jpg") for i in range(1, len(inks) + 1)]
    measured = dict(zip(paths, inks, strict=True))
    return pages.sides(paths, measure=measured.__getitem__, size=lambda p: size)


class GroupTest(unittest.TestCase):
    T = 0.002

    def test_sheets_and_sides(self):
        s = fake_sides([0.1, 0.0, 0.1, 0.1])
        self.assertEqual(
            [(x.sheet, x.back) for x in s], [(1, False), (1, True), (2, False), (2, True)]
        )

    def test_receipts_one_document_per_sheet(self):
        docs = pages.documents(
            fake_sides([0.1, 0.0, 0.1, 0.05, 0.0, 0.0, 0.0, 0.1]), "receipts", self.T
        )
        names = [[s.path.name for s in d] for d in docs]
        self.assertEqual(
            names,
            [["page-0001.jpg"], ["page-0003.jpg", "page-0004.jpg"], ["page-0008.jpg"]],
        )  # blank back dropped, empty sheet 3 dropped, upside-down sheet 4 kept

    def test_documents_one_document(self):
        docs = pages.documents(fake_sides([0.1, 0.0, 0.1, 0.1]), "documents", self.T)
        self.assertEqual(len(docs), 1)
        self.assertEqual(len(docs[0]), 3)

    def test_all_blank(self):
        self.assertEqual(pages.documents(fake_sides([0.0, 0.0]), "receipts", self.T), [])
        self.assertEqual(pages.documents(fake_sides([0.0, 0.0]), "documents", self.T), [])


class SuspectTest(unittest.TestCase):
    """At 300 dpi, 900 px is 76 mm; 400 px is 34 mm."""

    def check(self, inks, size, min_ink=0.002, min_mm=40):
        doc = fake_sides(inks, size)
        return pages.suspect(doc, 300, min_ink, min_mm)

    def test_normal_receipt(self):
        self.assertEqual(self.check([0.05, 0.0], (600, 900)), "")

    def test_faint(self):
        # the sliver from the first real run measured 0.0006
        self.assertIn("faint", self.check([0.0006], (600, 900)))

    def test_ink_on_the_back_counts(self):
        self.assertEqual(self.check([0.001, 0.03], (600, 900)), "")

    def test_sideways(self):
        self.assertIn("wider than tall", self.check([0.05], (900, 600)))

    def test_short(self):
        self.assertIn("short (34 mm)", self.check([0.05], (300, 400)))

    def test_checks_turn_off(self):
        self.assertEqual(self.check([0.0006], (300, 400), min_ink=0, min_mm=0), "")

    def test_image_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = image(Path(tmp) / "s.jpg", size=(320, 1200))
            self.assertEqual(pages.page_size(path), (320, 1200))


if __name__ == "__main__":
    unittest.main()
