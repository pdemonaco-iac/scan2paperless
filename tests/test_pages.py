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


def fake_sides(inks):
    paths = [Path(f"page-{i:04d}.jpg") for i in range(1, len(inks) + 1)]
    measured = dict(zip(paths, inks, strict=True))
    return pages.sides(paths, measure=measured.__getitem__)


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


if __name__ == "__main__":
    unittest.main()
