import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from scan2paperless import orient

HEADER = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\t" + (
    "left\ttop\twidth\theight\tconf\ttext"
)


def tsv(*words):
    """TSV with one word row per (conf, text)."""
    rows = [f"5\t1\t1\t1\t1\t{i}\t0\t0\t10\t10\t{c}\t{t}" for i, (c, t) in enumerate(words)]
    return "\n".join([HEADER, "4\t1\t1\t1\t1\t0\t0\t0\t10\t10\t-1\t", *rows]) + "\n"


def lines(size=(900, 1400)):
    """Rows of black text-like bars, as on a receipt."""
    img = Image.new("L", size, 255)
    draw = ImageDraw.Draw(img)
    for y in range(150, size[1] - 150, 50):
        for x in range(100, size[0] - 100, 70):
            draw.rectangle((x, y, x + 50, y + 18), fill=0)
    return img


def marked(path, top):
    """A portrait image with a black bar at the top or the bottom."""
    img = Image.new("RGB", (300, 600), "white")
    y = 20 if top else 540
    ImageDraw.Draw(img).rectangle((20, y, 280, y + 40), fill="black")
    img.save(path, "JPEG", dpi=(300, 300))
    return path


def fake_tesseract(png):
    """Reads well when the bar is at the top."""
    with Image.open(io.BytesIO(png)) as img:
        top = img.getpixel((150, 40)) < 128
    return tsv((95, "TOTAL"), (90, "12.50")) if top else tsv((30, "T0"), (20, "Il"))


class ScoreTest(unittest.TestCase):
    def test_counts_words_of_three_letters_or_digits(self):
        self.assertEqual(orient.score(tsv((90, "TOTAL"), (80, "1.5"), (70, "ab"))), 90)
        self.assertEqual(orient.score(tsv((50, "--:-"), (-1, "VISA"))), 0)

    def test_unsure_words_are_junk(self):
        self.assertEqual(orient.score(tsv((69, "Yny"), (40, "Mig"), (85, "Visa"))), 85)

    def test_empty(self):
        self.assertEqual(orient.score(""), 0)

    def test_ratio(self):
        # scores from theseus, 2026-12-13
        self.assertTrue(orient.Reading(973.9, 3544.0).turn(2))  # upside down
        self.assertTrue(orient.Reading(2464.3, 6378.2).turn(2))  # upside down
        self.assertFalse(orient.Reading(4656.0, 1363.9).turn(2))  # upright
        self.assertFalse(orient.Reading(1148.7, 1372.3).turn(2))  # upright, tilted: close
        self.assertFalse(orient.Reading(0, 90).turn(2))  # one word is too little
        self.assertFalse(orient.Reading(0, 0).turn(1))


class SkewTest(unittest.TestCase):
    def test_level_lines(self):
        self.assertEqual(orient.skew(lines()), 0)

    def test_tilted_lines(self):
        for tilt in (-20, -8, 12, 24):
            with self.subTest(tilt=tilt):
                tilted = lines().rotate(tilt, expand=True, fillcolor=255)
                self.assertAlmostEqual(orient.skew(tilted), -tilt, delta=1)


class ReadTurnTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_picks_the_higher_scoring_orientation(self):
        up, down = marked(self.dir / "u.jpg", True), marked(self.dir / "d.jpg", False)
        readings = orient.read([up, down], run=fake_tesseract)
        self.assertEqual([r.turn(2) for r in readings], [False, True])
        self.assertEqual(readings[0], orient.Reading(185, 0))

    def test_turn_keeps_size_dpi_and_format(self):
        path = marked(self.dir / "d.jpg", False)
        orient.turn(path)
        with Image.open(path) as img:
            self.assertEqual((img.format, img.size), ("JPEG", (300, 600)))
            self.assertEqual(tuple(round(v) for v in img.info["dpi"]), (300, 300))
            self.assertLess(img.convert("L").getpixel((150, 40)), 128)  # bar now on top
        self.assertEqual([p.name for p in self.dir.iterdir()], ["d.jpg"])

    def test_tesseract_failure(self):
        def broken(png):
            raise orient.OrientationError("tesseract failed")

        with self.assertRaises(orient.OrientationError):
            orient.read([marked(self.dir / "u.jpg", True)], run=broken)


@unittest.skipUnless(orient.available(), "tesseract not installed")
class RealTesseractTest(unittest.TestCase):
    def test_upside_down_text_is_turned_back(self):
        for tilt in (0, 18):  # 18°: unreadable to tesseract unless straightened
            with self.subTest(tilt=tilt):
                self.check(tilt)

    def check(self, tilt):
        with tempfile.TemporaryDirectory() as tmp:
            img = Image.new("RGB", (900, 1200), "white")
            draw = ImageDraw.Draw(img)
            font = ImageFont.load_default(size=28)
            lines = ["GROCERY MARKET 1234 MAIN STREET", "MILK 2% GALLON 3.49"]
            lines += ["BREAD WHOLE WHEAT 2.99", "TOTAL 6.48", "THANK YOU FOR SHOPPING"]
            for i, text in enumerate(lines):
                draw.text((60, 120 + i * 60), text, fill="black", font=font)
            path = Path(tmp) / "r.jpg"
            img = img.rotate(180 + tilt, expand=True, fillcolor="white")
            img.save(path, "JPEG", dpi=(300, 300))
            (reading,) = orient.read([path])
            self.assertTrue(reading.turn(2), reading)
            orient.turn(path)
            (reading,) = orient.read([path])
            self.assertFalse(reading.turn(1), reading)


if __name__ == "__main__":
    unittest.main()
