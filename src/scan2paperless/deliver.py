"""Work directory checks, PDF building and atomic delivery to the consume folder."""

import os
import shutil
import time
from collections.abc import Sequence
from pathlib import Path

from scan2paperless.config import Config

RAM_FILESYSTEMS = ("tmpfs", "ramfs")
MOUNTINFO = Path("/proc/self/mountinfo")


class DeliveryError(Exception):
    pass


def _unescape(field: str) -> str:
    # mountinfo escapes space, tab, newline and backslash as \ooo
    return field.encode().decode("unicode_escape")


def filesystem_of(path: Path, mountinfo: str | None = None) -> str:
    """Filesystem type of the mount that holds path."""
    if mountinfo is None:
        mountinfo = MOUNTINFO.read_text()
    target = str(path.resolve())
    best, fstype = "", ""
    for line in mountinfo.splitlines():
        fields = line.split()
        if "-" not in fields:
            continue
        mountpoint = _unescape(fields[4])
        sep = fields.index("-")
        inside = target == mountpoint or target.startswith(mountpoint.rstrip("/") + "/")
        if inside and len(mountpoint) >= len(best):
            best, fstype = mountpoint, fields[sep + 1]
    return fstype


def check_work_root(root: Path, mountinfo: str | None = None) -> None:
    """Scanned pages must never reach persistent storage."""
    fstype = filesystem_of(root, mountinfo)
    if fstype not in RAM_FILESYSTEMS:
        raise DeliveryError(f"work directory {root} is on {fstype or 'unknown'}, not tmpfs")


def check_destination(cfg: Config, dest: Path, mountinfo: str | None = None) -> None:
    """The consume share must be mounted (not the empty mountpoint) and dest must exist."""
    try:
        os.stat(cfg.consume)  # triggers an automount
    except OSError as err:
        raise DeliveryError(f"{cfg.consume}: {err.strerror}") from err
    if cfg.require_mount:
        fstype = filesystem_of(cfg.consume, mountinfo)
        if not os.path.ismount(cfg.consume) or fstype in ("", "autofs"):
            raise DeliveryError(f"{cfg.consume} is not mounted")
    if not dest.is_dir():
        raise DeliveryError(f"{dest} does not exist")


def build_pdf(images: Sequence[Path], dpi: int) -> bytes:
    import img2pdf  # imported here so the rest works, and tests run, without it

    layout = img2pdf.get_fixed_dpi_layout_fun((dpi, dpi))
    return img2pdf.convert([str(p) for p in images], layout_fun=layout)


def file_names(count: int, now: float | None = None) -> list[str]:
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    return [f"scan-{stamp}-{i:02d}.pdf" for i in range(1, count + 1)]


def keep_copies(sides, dest: Path, now: float | None = None) -> list[Path]:
    """Copy each side's image to dest, readable by the owner only, for tuning.
    These are the scans themselves: as sensitive as the paper."""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
    copies = []
    for s in sides:
        side = "back" if s.back else "front"
        target = dest / f"scan-{stamp}-{s.sheet:02d}-{side}{s.path.suffix}"
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with open(s.path, "rb") as src, os.fdopen(fd, "wb") as dst:
            shutil.copyfileobj(src, dst)
        copies.append(target)
    return copies


def review_dir(path: Path) -> Path:
    """Create the folder for suspect receipts on first use. Like the share,
    2770: files inherit its group, and paperless removes them through it."""
    if not path.is_dir():
        path.mkdir(exist_ok=True)
        os.chmod(path, 0o2770)  # not reduced by the umask
    return path


def write_atomic(dest: Path, name: str, data: bytes, mode: int) -> Path:
    """Write <name>.part, then rename: paperless ignores the .part extension."""
    final = dest / name
    if final.exists():
        raise DeliveryError(f"{final} already exists")
    part = dest / f"{name}.part"
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        os.fchmod(fd, mode)  # not reduced by the umask
        with os.fdopen(fd, "wb", closefd=False) as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
    except BaseException:
        os.close(fd)
        part.unlink(missing_ok=True)
        raise
    os.close(fd)
    os.rename(part, final)
    return final
