import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scan2paperless import cli, config, deliver, scanner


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

    def test_overrides(self):
        cfg = config.load(
            self.write(
                "[scanner]\ndouble_feed = no\n"
                "[paperless]\nconsume = /x\nfile_mode = 0644\n[state]\ndocuments_once = no\n"
            )
        )
        self.assertFalse(cfg.double_feed)
        self.assertEqual(cfg.destination("receipts"), Path("/x/receipts"))
        self.assertEqual(cfg.destination("documents"), Path("/x"))
        self.assertEqual(cfg.file_mode, 0o644)
        self.assertFalse(cfg.documents_once)

    def test_rejects(self):
        for text in (
            "[scanner]\ncolor = Sepia\n",
            "[paperless]\nreceipts_dir = ../x\n",
            "[paperless]\ncheck_dir = /x\n",
            "[pages]\nsuspect_ink = -1\n",
            "[pages]\nblank_threshold = 2\n",
        ):
            with self.subTest(text=text), self.assertRaises(config.ConfigError):
                config.load(self.write(text))

    def test_work_root_from_systemd(self):
        with mock.patch.dict(os.environ, {"RUNTIME_DIRECTORY": "/run/scan2paperless:/run/x"}):
            self.assertEqual(config.Config().work_root(), Path("/run/scan2paperless"))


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

    def test_mode_default_and_garbage(self):
        self.assertEqual(cli.read_mode(self.cfg), "receipts")
        self.cfg.mode_file.write_text("sideways\n")
        self.assertEqual(cli.read_mode(self.cfg), "receipts")


if __name__ == "__main__":
    unittest.main()
