"""Everything that runs scanimage: device lookup, sensor polling, batch scans."""

import re
import subprocess
from collections.abc import Callable
from pathlib import Path

from scan2paperless.config import Config

Runner = Callable[..., subprocess.CompletedProcess]

SANE_STATUS_NO_DOCS = 7  # scanimage's exit status when the feeder is empty
USB_IDS = {("04c5", "132b")}  # (idVendor, idProduct): the iX500, as in the udev rule
USB_DEVICES = Path("/sys/bus/usb/devices")
_BOOL_OPTION = re.compile(r"^\s*--([\w-]+)\[=\(yes\|no\)\]\s+\[(yes|no)\]")


class ScannerError(Exception):
    pass


class NoScanner(ScannerError):
    """The device is missing, or can't be opened."""


class DeviceBusy(ScannerError):
    """The scanner is attached but can't be read now: another process has it
    open, such as a manual scan."""


class ScanStopped(ScannerError):
    """scanimage stopped partway, after a jam or a double feed.

    `pages` holds both sides of every sheet that finished, in feed order;
    `detail` is scanimage's whole error output."""

    def __init__(self, reason: str, pages: list[Path], detail: str):
        super().__init__(reason)
        self.pages = pages
        self.detail = detail


def find_device(run: Runner | None = None) -> str:
    """Name of the first fujitsu device, such as 'fujitsu:ScanSnap iX500:1738633'."""
    proc = (run or subprocess.run)(
        ["scanimage", "-f", "%d%n"], capture_output=True, text=True, timeout=60
    )
    for line in proc.stdout.splitlines():
        if line.startswith("fujitsu:"):
            return line.strip()
    raise NoScanner("no fujitsu scanner found")


def parse_sensors(text: str) -> dict[str, bool]:
    """Yes/no options from `scanimage -A`, the button and paper sensors among them."""
    found = {}
    for line in text.splitlines():
        m = _BOOL_OPTION.match(line)
        if m:
            found[m.group(1)] = m.group(2) == "yes"
    return found


def on_usb(root: Path = USB_DEVICES) -> bool:
    """Whether a supported scanner is attached, by its USB IDs in sysfs."""
    try:
        entries = list(root.iterdir())
    except OSError:
        return False
    for entry in entries:
        try:
            ids = (
                (entry / "idVendor").read_text().strip(),
                (entry / "idProduct").read_text().strip(),
            )
        except OSError:
            continue  # interfaces and hubs' ports have no IDs
        if ids in USB_IDS:
            return True
    return False


def read_sensors(
    device: str, run: Runner | None = None, usb: Path = USB_DEVICES
) -> dict[str, bool]:
    """Read the sensors once. Reading clears the scan button's press.

    A failed read while the scanner is still on the USB bus means it's busy:
    the fujitsu backend reports a device another process holds as "Invalid
    argument", the same as one that is gone, so its message can't tell."""
    proc = (run or subprocess.run)(
        ["scanimage", "-d", device, "-A"], capture_output=True, text=True, timeout=30
    )
    sensors = parse_sensors(proc.stdout)
    if proc.returncode == 0 and "scan" in sensors:
        return sensors
    reason = _last_line(proc.stderr) or f"can't read {device}"
    if "Device busy" in proc.stderr or on_usb(usb):
        raise DeviceBusy(reason)
    raise NoScanner(reason)


def scan_command(device: str, cfg: Config, work: Path) -> list[str]:
    fmt, ext = ("png", "png") if cfg.color == "Lineart" else ("jpeg", "jpg")
    return [
        "scanimage",
        "--device-name",
        device,
        "--source",
        "ADF Duplex",
        "--mode",
        cfg.color,
        "--resolution",
        str(cfg.resolution),
        "--page-height",
        str(cfg.page_height_mm),
        "--ald=yes",  # automatic length detection: long receipts, short slips
        "--swcrop=yes",
        # Software deskew takes a crease for the paper's edge and turns a
        # straight receipt by tens of degrees, cutting it short or boxing it.
        *(["--swdeskew=yes"] if cfg.deskew else []),
        *(
            # Ultrasonic double-feed check: overlapping receipts stop the scan
            # instead of coming out as one long page. Not by length: receipts
            # differ in length anyway. --df-action must come first.
            ["--df-action", "Stop", "--df-thickness=yes"] if cfg.double_feed else []
        ),
        f"--format={fmt}",
        f"--batch={work}/page-%04d.{ext}",
    ]


def scan_batch(device: str, cfg: Config, work: Path, run: Runner | None = None) -> list[Path]:
    """Scan everything in the feeder, both sides. Pages in feed order:
    sheet 1 front, sheet 1 back, sheet 2 front, ..."""
    proc = (run or subprocess.run)(
        scan_command(device, cfg, work), capture_output=True, text=True, timeout=1800
    )
    # scanimage writes each page as <name>.part and renames it when complete
    pages = sorted(p for p in work.glob("page-*") if p.suffix != ".part")
    if proc.returncode == SANE_STATUS_NO_DOCS and not pages:
        raise ScannerError("the feeder is empty")
    if proc.returncode != 0:
        raise ScanStopped(
            _reason(proc.stderr) or f"scanimage failed ({proc.returncode})",
            pages[: len(pages) // 2 * 2],  # a front without its back is no sheet
            proc.stderr.strip(),
        )
    if not pages:
        raise ScannerError("scanimage returned no pages")
    if len(pages) % 2:
        raise ScannerError(f"odd number of sides ({len(pages)}) from a duplex scan")
    return pages


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _reason(text: str) -> str:
    """The error in scanimage's batch output, not its progress lines."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    errors = [line for line in lines if line.startswith("scanimage:")]
    return errors[-1] if errors else (lines[-1] if lines else "")
