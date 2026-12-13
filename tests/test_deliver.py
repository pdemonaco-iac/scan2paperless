import os
import tempfile
import unittest
from pathlib import Path

from scan2paperless import deliver
from scan2paperless.config import Config

MOUNTINFO = """\
22 1 0:21 / / rw,relatime shared:1 - zfs sys-pl/ROOT/gentoo rw
40 22 0:35 / /run rw,nosuid shared:5 - tmpfs tmpfs rw,mode=755
41 40 0:36 / /run/user/1000 rw,nosuid shared:6 - tmpfs tmpfs rw,mode=700
50 22 0:40 / /mnt/paperless/consume rw shared:9 - autofs systemd-1 rw
51 50 0:41 / /mnt/paperless/consume rw shared:10 - nfs4 nas:/paperless/consume rw
60 22 0:45 / /media/with\\040space rw shared:11 - vfat /dev/mapper/v rw
"""


class FilesystemTest(unittest.TestCase):
    def fs(self, path):
        return deliver.filesystem_of(Path(path), MOUNTINFO)

    def test_longest_mount_wins(self):
        self.assertEqual(self.fs("/run/user/1000/scan-x"), "tmpfs")
        self.assertEqual(self.fs("/home/phil"), "zfs")
        self.assertEqual(
            self.fs("/mnt/paperless/consume/receipts"), "nfs4"
        )  # nfs over the autofs trigger
        self.assertEqual(self.fs("/media/with space/x"), "vfat")

    def test_prefix_is_not_a_parent(self):
        self.assertEqual(self.fs("/runner"), "zfs")

    def test_work_root_must_be_ram(self):
        deliver.check_work_root(Path("/run/user/1000"), MOUNTINFO)
        with self.assertRaisesRegex(deliver.DeliveryError, "zfs, not tmpfs"):
            deliver.check_work_root(Path("/home/phil"), MOUNTINFO)


class WriteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_atomic_write(self):
        path = deliver.write_atomic(self.dir, "scan.pdf", b"%PDF", 0o640)
        self.assertEqual(path.read_bytes(), b"%PDF")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o640)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["scan.pdf"])

    def test_never_overwrites(self):
        deliver.write_atomic(self.dir, "scan.pdf", b"one", 0o640)
        with self.assertRaises(deliver.DeliveryError):
            deliver.write_atomic(self.dir, "scan.pdf", b"two", 0o640)
        self.assertEqual((self.dir / "scan.pdf").read_bytes(), b"one")

    def test_names(self):
        self.assertEqual(deliver.file_names(2, now=0)[1][-7:], "-02.pdf")

    def test_unmounted_consume_is_refused(self):
        cfg = Config(consume=self.dir)  # a plain directory, not a mount
        with self.assertRaisesRegex(deliver.DeliveryError, "not mounted"):
            deliver.check_destination(cfg, self.dir)
        deliver.check_destination(Config(consume=self.dir, require_mount=False), self.dir)

    def test_missing_destination(self):
        cfg = Config(consume=self.dir, require_mount=False)
        with self.assertRaisesRegex(deliver.DeliveryError, "does not exist"):
            deliver.check_destination(cfg, self.dir / "receipts")


@unittest.skipUnless(__import__("importlib").util.find_spec("img2pdf"), "img2pdf not installed")
class PdfTest(unittest.TestCase):
    def test_pages_at_scan_resolution(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            img = Path(tmp) / "p.jpg"
            Image.new("RGB", (900, 1500), "white").save(img)  # 3 x 5 inches at 300 dpi
            pdf = deliver.build_pdf([img, img], 300)
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertIn(b"/MediaBox [ 0 0 216 360 ]", pdf.replace(b"  ", b" "))
        self.assertEqual(pdf.count(b"/Type /Page\n") + pdf.count(b"/Type /Page "), 2)


if __name__ == "__main__":
    unittest.main()
