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


def usb_tree(root, *devices):
    """A fake /sys/bus/usb/devices: a hub, an interface without IDs, and
    devices given as (idVendor, idProduct)."""
    root.mkdir()
    for name, ids in [("1-2", ("05e3", "0610")), *[(f"2-{i}", d) for i, d in enumerate(devices)]]:
        (root / name).mkdir()
        (root / name / "idVendor").write_text(f"{ids[0]}\n")
        (root / name / "idProduct").write_text(f"{ids[1]}\n")
    (root / "2-0:1.0").mkdir()
    return root


INVALID = "scanimage: open of device fujitsu failed: Invalid argument"


class SensorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.attached = usb_tree(Path(self.tmp.name) / "on", ("04c5", "132b"))
        self.detached = usb_tree(Path(self.tmp.name) / "off")

    def tearDown(self):
        self.tmp.cleanup()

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
        sensors = scanner.read_sensors(DEVICE, run=done(text), usb=self.detached)
        self.assertTrue(sensors["scan"])

    def test_missing_scanner(self):
        with self.assertRaisesRegex(scanner.NoScanner, "Invalid argument"):
            scanner.read_sensors(DEVICE, run=done("", INVALID, 1), usb=self.detached)

    def test_held_scanner_is_busy(self):
        # fujitsu reports a device another process holds as "Invalid argument"
        with self.assertRaisesRegex(scanner.DeviceBusy, "Invalid argument"):
            scanner.read_sensors(DEVICE, run=done("", INVALID, 1), usb=self.attached)

    def test_busy_message(self):
        busy = "scanimage: open of device fujitsu:x failed: Device busy"
        with self.assertRaises(scanner.DeviceBusy):
            scanner.read_sensors(DEVICE, run=done("", busy, 1), usb=self.detached)

    def test_on_usb(self):
        self.assertTrue(scanner.on_usb(self.attached))
        self.assertFalse(scanner.on_usb(self.detached))
        self.assertFalse(scanner.on_usb(Path(self.tmp.name) / "no-sysfs"))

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
