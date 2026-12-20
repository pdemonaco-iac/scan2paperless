import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scan2paperless import cli, config, deliver, orient, scanner


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, text):
        path = self.dir / "c.conf"
        path.write_text(text)
        return path

    def test_example_config_is_all_defaults(self):
        example = Path(__file__).parent.parent / "contrib" / "scan2paperless.conf"
        self.assertEqual(config.load(example), config.Config())
        self.assertTrue(config.Config().orientation)

    def test_overrides(self):
        cfg = config.load(
            self.write(
                "[scanner]\ndouble_feed = no\n"
                "[paperless]\nconsume = /x\nfile_mode = 0644\n[state]\ndocuments_once = no\n"
            )
        )
        self.assertFalse(cfg.double_feed)
        self.assertFalse(cfg.deskew)
        self.assertEqual(cfg.destination("receipts"), Path("/x/receipts"))
        self.assertEqual(cfg.destination("documents"), Path("/x"))
        self.assertEqual(cfg.destination("checks"), Path("/x/bank/checks"))
        self.assertEqual(cfg.file_mode, 0o644)
        self.assertFalse(cfg.documents_once)

    def test_rejects(self):
        for text in (
            "[scanner]\ncolor = Sepia\n",
            "[paperless]\nreceipts_dir = ../x\n",
            "[paperless]\ncheck_dir = /x\n",
            "[paperless]\nbank_checks_dir = ../x\n",
            "[pages]\nsuspect_ink = -1\n",
            "[pages]\nblank_threshold = 2\n",
            "[pages]\norientation_ratio = 0.5\n",
            "[pages]\norientation = maybe\n",
        ):
            with self.subTest(text=text), self.assertRaises(config.ConfigError):
                config.load(self.write(text))

    def test_work_root_from_systemd(self):
        with mock.patch.dict(os.environ, {"RUNTIME_DIRECTORY": "/run/scan2paperless:/run/x"}):
            self.assertEqual(config.Config().work_root(), Path("/run/scan2paperless"))


class WatchTest(unittest.TestCase):
    """cmd_watch with fake sensor reads; sleeping is skipped."""

    def watch(self, reads):
        results = iter(reads)

        def read(device):
            result = next(results)
            if isinstance(result, Exception):
                raise result
            return result

        with (
            mock.patch.object(scanner, "read_sensors", read),
            mock.patch.object(cli.time, "sleep"),
            self.assertLogs("scan2paperless", "INFO") as logs,
        ):
            code = cli.cmd_watch(config.Config(device="fujitsu:x"), None)
        return code, "\n".join(logs.output)

    def test_busy_scanner_is_not_gone(self):
        busy = scanner.DeviceBusy("Device busy")
        gone = scanner.NoScanner("Invalid argument")
        idle = {"scan": False}
        code, text = self.watch([gone, gone, busy, busy, busy, busy, idle, gone, gone, gone])
        self.assertEqual(code, 0)
        self.assertEqual(text.count("scanner gone"), 1)
        self.assertIn("scanner gone (Invalid argument)", text)


class RunScanTest(unittest.TestCase):
    """run_scan with fake scanimage, a fake PDF builder and RAM checks skipped."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "work").mkdir()
        (root / "consume" / "receipts").mkdir(parents=True)
        self.cfg = config.Config(
            consume=root / "consume",
            require_mount=False,
            work_dir=root / "work",
            mode_file=root / "mode",
            orientation=False,  # the pages are fakes; tests that want it turn it on
        )
        self.inks = []
        self.sizes = {}  # page name -> pixels; default a 76 mm portrait receipt
        patches = [
            mock.patch.object(deliver, "check_work_root"),
            mock.patch.object(
                deliver,
                "build_pdf",
                lambda images, dpi: b"%PDF " + " ".join(p.name for p in images).encode(),
            ),
            mock.patch.object(cli.pages, "ink_share", lambda p: self.inks[int(p.stem[-4:]) - 1]),
            mock.patch.object(cli.pages, "page_size", lambda p: self.sizes.get(p.name, (600, 900))),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def scan(self, inks, mode, code=0, stderr=""):
        self.inks = inks

        def run(cmd, **kwargs):
            work = Path(cmd[-1].split("=", 1)[1]).parent
            for i in range(1, len(inks) + 1):
                (work / f"page-{i:04d}.jpg").write_bytes(b"x")
            return subprocess.CompletedProcess(cmd, code, "", stderr)

        with mock.patch.object(scanner.subprocess, "run", run):  # never the real scanimage
            return cli.run_scan(self.cfg, "fujitsu:x", mode)

    def test_receipts(self):
        self.assertEqual(self.scan([0.1, 0.0, 0.1, 0.1], "receipts"), 2)
        out = sorted((self.cfg.consume / "receipts").iterdir())
        self.assertEqual(
            [p.read_bytes() for p in out],
            [b"%PDF page-0001.jpg", b"%PDF page-0003.jpg page-0004.jpg"],
        )
        self.assertEqual(list((self.cfg.work_dir).iterdir()), [])  # pages gone

    def test_documents_once(self):
        cli.write_mode(self.cfg, "documents")
        self.assertEqual(self.scan([0.1, 0.0, 0.1, 0.0], "documents"), 1)
        self.assertEqual(len([p for p in self.cfg.consume.iterdir() if p.is_file()]), 1)
        self.assertEqual(cli.read_mode(self.cfg), "receipts")

    def test_checks(self):
        checks = self.cfg.consume / "bank" / "checks"
        checks.mkdir(parents=True)
        self.cfg = config.Config(**{**vars(self.cfg), "orientation": True})
        self.sizes = {"page-0001.jpg": (1800, 825)}  # wider than tall is normal
        cli.write_mode(self.cfg, "checks")
        with mock.patch.object(orient, "read") as read:
            self.assertEqual(self.scan([0.1, 0.0, 0.1, 0.1], "checks"), 2)
        read.assert_not_called()
        self.assertEqual(
            [p.read_bytes() for p in sorted(checks.iterdir())],
            [b"%PDF page-0001.jpg", b"%PDF page-0003.jpg page-0004.jpg"],
        )
        self.assertEqual(list((self.cfg.consume / "receipts").iterdir()), [])
        self.assertEqual(cli.read_mode(self.cfg), "receipts")

    def test_checks_mode_kept(self):
        checks = self.cfg.consume / "bank" / "checks"
        checks.mkdir(parents=True)
        cli.write_mode(self.cfg, "checks")
        with self.assertLogs("scan2paperless", "WARNING"):
            self.assertEqual(self.scan([0.1, 0.0, 0.1], "checks", 6, "Batch terminated"), 1)
        self.assertEqual(cli.read_mode(self.cfg), "checks")  # for the rescan
        for pdf in checks.iterdir():
            pdf.unlink()  # the next scan may get the same name in the same second
        self.cfg = config.Config(**{**vars(self.cfg), "checks_once": False})
        self.assertEqual(self.scan([0.1, 0.0], "checks"), 1)
        self.assertEqual(cli.read_mode(self.cfg), "checks")

    def test_stop_delivers_complete_sheets(self):
        # double feed on sheet 3: its front finished, its back didn't
        stderr = (
            "scanimage: sane_start: Document feeder jammed\nBatch terminated, 5 pages scanned\n"
        )
        with self.assertLogs("scan2paperless", "WARNING") as logs:
            count = self.scan([0.1, 0.0, 0.1, 0.1, 0.1], "receipts", 6, stderr)
        self.assertEqual(count, 2)
        self.assertEqual(len(list((self.cfg.consume / "receipts").iterdir())), 2)
        text = "\n".join(logs.output)
        self.assertIn("scanimage: Batch terminated, 5 pages scanned", text)  # full output
        self.assertIn("after 2 complete sheet(s)", text)
        self.assertIn("rescan from sheet 3", text)

    def test_stop_in_documents_mode_delivers_nothing(self):
        cli.write_mode(self.cfg, "documents")
        with self.assertLogs("scan2paperless", "WARNING"), self.assertRaises(scanner.ScanStopped):
            self.scan([0.1, 0.0, 0.1, 0.1, 0.1], "documents", 6, "Batch terminated")
        self.assertEqual([p for p in self.cfg.consume.iterdir() if p.is_file()], [])
        self.assertEqual(cli.read_mode(self.cfg), "documents")  # kept for the retry

    def test_stop_on_the_first_sheet_delivers_nothing(self):
        with self.assertLogs("scan2paperless", "WARNING"), self.assertRaises(scanner.ScanStopped):
            self.scan([0.1], "receipts", 6, "Batch terminated")
        self.assertEqual(list((self.cfg.consume / "receipts").iterdir()), [])

    def test_suspect_receipts_go_to_review(self):
        self.sizes = {"page-0003.jpg": (900, 600)}  # sheet 2 fed sideways
        with self.assertLogs("scan2paperless", "WARNING") as logs:
            count = self.scan([0.1, 0.0, 0.1, 0.0, 0.0006, 0.0], "receipts")  # sheet 3 a sliver
        self.assertEqual(count, 3)
        receipts = self.cfg.consume / "receipts"
        check = receipts / "check"
        self.assertEqual(len([p for p in receipts.iterdir() if p.is_file()]), 1)
        self.assertEqual(
            sorted(p.read_bytes() for p in check.iterdir()),
            [b"%PDF page-0003.jpg", b"%PDF page-0005.jpg"],
        )
        self.assertEqual(check.stat().st_mode & 0o7777, 0o2770)
        text = "\n".join(logs.output)
        self.assertIn("sheet 2 looks like a bad scan: wider than tall", text)
        self.assertIn("sheet 3 looks like a bad scan: faint", text)

    def test_documents_are_not_checked(self):
        self.sizes = {"page-0001.jpg": (900, 600)}
        self.assertEqual(self.scan([0.1, 0.0], "documents"), 1)
        self.assertFalse((self.cfg.consume / "receipts" / "check").exists())

    def test_upside_down_receipts_are_turned(self):
        self.cfg = config.Config(**{**vars(self.cfg), "orientation": True})
        turned = []
        readings = {
            "page-0001.jpg": orient.Reading(187.9, 12.4),
            "page-0003.jpg": orient.Reading(12.4, 187.9),
            "page-0004.jpg": orient.Reading(100, 150),  # too close: as scanned
        }
        with (
            mock.patch.object(orient, "available", return_value=True),
            mock.patch.object(orient, "read", lambda paths: [readings[p.name] for p in paths]),
            mock.patch.object(orient, "turn", lambda p: turned.append(p.name)),
            self.assertLogs("scan2paperless", "INFO") as logs,
        ):
            self.assertEqual(self.scan([0.1, 0.0, 0.1, 0.1], "receipts"), 2)
        self.assertEqual(turned, ["page-0003.jpg"])
        text = "\n".join(logs.output)
        self.assertIn("sheet 1 front: upright (skew +0.0°, score 0° 187.9, 180° 12.4)", text)
        self.assertIn(
            "sheet 2 front: upside down (skew +0.0°, score 0° 12.4, 180° 187.9): turned", text
        )
        self.assertIn("sheet 2 back: unsure, as scanned", text)

    def test_orientation_skipped(self):
        with (
            mock.patch.object(orient, "read") as read,
            self.assertLogs("scan2paperless", "INFO") as logs,
        ):
            self.scan([0.1, 0.0], "receipts")
            self.assertIn("orientation check off", "\n".join(logs.output))
            for pdf in (self.cfg.consume / "receipts").iterdir():
                pdf.unlink()  # the next scan may get the same name in the same second
            self.cfg = config.Config(**{**vars(self.cfg), "orientation": True})
            with mock.patch.object(orient, "available", return_value=False):
                self.assertEqual(self.scan([0.1, 0.0], "receipts"), 1)
            self.assertIn("skipped: tesseract not found", "\n".join(logs.output))
            self.assertEqual(self.scan([0.1, 0.0], "documents"), 1)  # not checked
        read.assert_not_called()

    def test_orientation_failure_delivers_as_scanned(self):
        self.cfg = config.Config(**{**vars(self.cfg), "orientation": True})
        with (
            mock.patch.object(orient, "available", return_value=True),
            mock.patch.object(orient, "read", side_effect=orient.OrientationError("boom")),
            self.assertLogs("scan2paperless", "WARNING") as logs,
        ):
            self.assertEqual(self.scan([0.1, 0.0], "receipts"), 1)
        self.assertIn("pages stay as scanned: boom", "\n".join(logs.output))

    def test_keep_copies_every_side(self):
        keep = Path(self.tmp.name) / "keep"
        self.inks = [0.1, 0.0]

        def run(cmd, **kwargs):
            work = Path(cmd[-1].split("=", 1)[1]).parent
            for i in (1, 2):
                (work / f"page-{i:04d}.jpg").write_bytes(b"x")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with (
            mock.patch.object(scanner.subprocess, "run", run),
            mock.patch.object(deliver, "filesystem_of", return_value="ext4"),
            self.assertLogs("scan2paperless", "WARNING") as logs,
        ):
            cli.run_scan(self.cfg, "fujitsu:x", "receipts", dry_run=True, keep=keep)
        kept = sorted(keep.iterdir())
        self.assertEqual([p.name.split("-", 3)[3] for p in kept], ["01-back.jpg", "01-front.jpg"])
        self.assertEqual({p.stat().st_mode & 0o777 for p in kept}, {0o600})
        self.assertEqual(keep.stat().st_mode & 0o777, 0o700)
        self.assertIn("not in RAM", "\n".join(logs.output))
        self.assertEqual(list(self.cfg.work_dir.iterdir()), [])

    def test_mode_default_and_garbage(self):
        self.assertEqual(cli.read_mode(self.cfg), "receipts")
        self.cfg.mode_file.write_text("sideways\n")
        self.assertEqual(cli.read_mode(self.cfg), "receipts")


if __name__ == "__main__":
    unittest.main()
