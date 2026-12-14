import subprocess
import tempfile
import unittest
from pathlib import Path

from scan2paperless import scanner
from scan2paperless.config import Config

DATA = Path(__file__).parent / "data"
DEVICE = "fujitsu:ScanSnap iX500:1738633"


def done(stdout="", stderr="", code=0):
    return lambda *a, **k: subprocess.CompletedProcess(a[0], code, stdout, stderr)


class SensorTest(unittest.TestCase):
    def test_parses_real_output(self):
        sensors = scanner.parse_sensors((DATA / "sensors-idle.txt").read_text())
        self.assertEqual(sensors["scan"], False)
        self.assertEqual(sensors["page-loaded"], False)
        self.assertNotIn("function", sensors)  # an int, not yes/no

    def test_reads_a_press(self):
        text = (
            (DATA / "sensors-idle.txt")
            .read_text()
            .replace("--scan[=(yes|no)] [no]", "--scan[=(yes|no)] [yes]")
        )
        sensors = scanner.read_sensors(DEVICE, run=done(text))
        self.assertTrue(sensors["scan"])

    def test_missing_scanner(self):
        run = done("", "scanimage: open of device fujitsu:x failed: Invalid argument", 1)
        with self.assertRaisesRegex(scanner.NoScanner, "Invalid argument"):
            scanner.read_sensors(DEVICE, run=run)

    def test_busy_scanner(self):
        run = done("", "scanimage: open of device fujitsu:x failed: Device busy", 1)
        with self.assertRaises(scanner.DeviceBusy):
            scanner.read_sensors(DEVICE, run=run)

    def test_find_device(self):
        run = done("v4l:/dev/video0\nfujitsu:ScanSnap iX500:1738633\n")
        self.assertEqual(scanner.find_device(run=run), DEVICE)
        with self.assertRaises(scanner.NoScanner):
            scanner.find_device(run=done("v4l:/dev/video0\n"))


class BatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def fake(self, count, code=0, stderr="", partial=False):
        def run(cmd, **kwargs):
            for i in range(1, count + 1):
                (self.work / f"page-{i:04d}.jpg").write_bytes(b"x")
            if partial:  # the page scanimage was writing when it stopped
                (self.work / f"page-{count + 1:04d}.jpg.part").write_bytes(b"x")
            return subprocess.CompletedProcess(cmd, code, "", stderr)

        return run

    def test_command(self):
        cmd = scanner.scan_command(DEVICE, Config(), self.work)
        self.assertIn("ADF Duplex", cmd)
        self.assertIn("--ald=yes", cmd)
        self.assertIn("--swcrop=yes", cmd)
        self.assertNotIn("--swdeskew=yes", cmd)  # off by default
        on = scanner.scan_command(DEVICE, Config(deskew=True), self.work)
        self.assertIn("--swdeskew=yes", on)
        self.assertIn(f"--batch={self.work}/page-%04d.jpg", cmd)
        self.assertIn(
            "--format=png", scanner.scan_command(DEVICE, Config(color="Lineart"), self.work)
        )

    def test_double_feed_check(self):
        cmd = scanner.scan_command(DEVICE, Config(), self.work)
        # --df-thickness is inactive until --df-action is set
        self.assertLess(cmd.index("--df-action"), cmd.index("--df-thickness=yes"))
        self.assertEqual(cmd[cmd.index("--df-action") + 1], "Stop")
        self.assertNotIn("--df-length=yes", cmd)
        off = scanner.scan_command(DEVICE, Config(double_feed=False), self.work)
        self.assertFalse([a for a in off if a.startswith("--df-")])

    def test_pages_in_order(self):
        pages = scanner.scan_batch(DEVICE, Config(), self.work, run=self.fake(4))
        self.assertEqual([p.name for p in pages], [f"page-000{i}.jpg" for i in range(1, 5)])

    def test_empty_feeder(self):
        with self.assertRaisesRegex(scanner.ScannerError, "empty"):
            scanner.scan_batch(
                DEVICE, Config(), self.work, run=self.fake(0, scanner.SANE_STATUS_NO_DOCS)
            )

    def test_stop_keeps_complete_sheets(self):
        stderr = (
            "Scanning page 5\n"
            "scanimage: sane_start: Document feeder jammed\n"
            "Batch terminated, 5 pages scanned\n"
        )
        with self.assertRaises(scanner.ScanStopped) as caught:
            scanner.scan_batch(
                DEVICE, Config(), self.work, run=self.fake(5, 6, stderr, partial=True)
            )
        err = caught.exception
        self.assertEqual(str(err), "scanimage: sane_start: Document feeder jammed")
        # sheet 3's front has no back, and the .part page never finished
        self.assertEqual([p.name for p in err.pages], [f"page-000{i}.jpg" for i in range(1, 5)])
        self.assertIn("Batch terminated", err.detail)

    def test_stop_reason_without_an_error_line(self):
        with self.assertRaisesRegex(scanner.ScanStopped, "Batch terminated, 6 pages"):
            scanner.scan_batch(
                DEVICE,
                Config(),
                self.work,
                run=self.fake(6, 6, "Batch terminated, 6 pages scanned"),
            )

    def test_odd_side_count(self):
        with self.assertRaisesRegex(scanner.ScannerError, "odd"):
            scanner.scan_batch(DEVICE, Config(), self.work, run=self.fake(3))


if __name__ == "__main__":
    unittest.main()
