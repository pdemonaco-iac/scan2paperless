"""Upright receipts: read each side with tesseract as scanned and turned 180°,
and keep the orientation whose text scores higher."""

import io
import os
import shutil
import subprocess
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, JpegImagePlugin

MIN_WORD = 3  # letters and digits a word needs to count: shorter ones are mostly noise
MIN_CONF = 70.0  # words tesseract is less sure of are mostly junk read from noise
MIN_SCORE = 100.0  # a turned reading below this is too little text to go by
MAX_SKEW = 30.0  # degrees either way the reading copy is straightened
SKEW_STEP = 0.5
SKEW_REDUCE = 4  # skew is measured on a copy this many times smaller
DARK = 128  # grey level below which a pixel counts as ink
TIMEOUT = 120  # seconds for one tesseract run

Runner = Callable[[bytes], str]  # PNG image -> tesseract TSV


class OrientationError(Exception):
    pass


@dataclass(frozen=True)
class Reading:
    upright: float  # score of the side as scanned
    upside_down: float  # score turned 180°
    skew: float = 0.0  # degrees the copy was turned to straighten its lines

    def turn(self, ratio: float) -> bool:
        """Turned reads at least ratio times better. A ratio, not a difference:
        scores grow with the amount of text, and a tilted receipt reads poorly
        both ways up, so its two scores stay close and it is left as scanned."""
        return self.upside_down >= MIN_SCORE and self.upside_down >= ratio * self.upright


def available() -> bool:
    return shutil.which("tesseract") is not None


def tesseract(png: bytes) -> str:
    """tesseract's TSV output for one image. Single-threaded: images run in parallel."""
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
    try:
        res = subprocess.run(
            ["tesseract", "stdin", "stdout", "tsv"],
            input=png,
            capture_output=True,
            env=env,
            timeout=TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as err:
        raise OrientationError(f"tesseract: {err}") from err
    if res.returncode:
        lines = res.stderr.decode(errors="replace").strip().splitlines()
        raise OrientationError(f"tesseract failed: {lines[-1] if lines else res.returncode}")
    return res.stdout.decode(errors="replace")


def score(tsv: str) -> float:
    """Summed confidence of the confident words with at least MIN_WORD letters
    or digits. Tilted or upside-down text still yields many words, but junk
    that tesseract is unsure of."""
    total = 0.0
    for line in tsv.splitlines()[1:]:
        fields = line.split("\t")
        if len(fields) < 12 or fields[0] != "5":  # level 5: a word
            continue
        try:
            conf = float(fields[10])
        except ValueError:
            continue
        if conf >= MIN_CONF and sum(c.isalnum() for c in fields[11]) >= MIN_WORD:
            total += conf
    return total


def skew(grey: Image.Image) -> float:
    """Degrees to turn the image (counter-clockwise) so its text lines are level.

    Of the angles tried, the one where neighbouring pixel rows differ most:
    level lines alternate sharply between ink and gap. tesseract reads text
    tilted much past 10° as junk either way up."""
    ink = grey.reduce(SKEW_REDUCE).point(lambda v: 255 if v < DARK else 0)
    steps = int(MAX_SKEW / SKEW_STEP)
    best, angle = -1, 0.0
    for i in range(-steps, steps + 1):
        a = i * SKEW_STEP
        turned = ink.rotate(a, expand=True, fillcolor=0)
        w, h = turned.size
        rows = turned.resize((1, h), Image.Resampling.BOX).tobytes()  # mean ink per row
        sharp = sum((rows[j + 1] - rows[j]) ** 2 for j in range(h - 1)) * w * w
        if sharp > best:
            best, angle = sharp, a
    return angle


def _encode(grey: Image.Image) -> bytes:
    buf = io.BytesIO()
    grey.save(buf, "PNG", compress_level=1)
    return buf.getvalue()


def _copies(path: Path) -> tuple[bytes, bytes, float]:
    """A straightened greyscale copy as scanned and turned 180°, and its skew."""
    with Image.open(path) as img:
        grey = img.convert("L")
    angle = skew(grey)
    if angle:
        grey = grey.rotate(angle, Image.Resampling.BILINEAR, expand=True, fillcolor=255)
    return _encode(grey), _encode(grey.transpose(Image.Transpose.ROTATE_180)), angle


def read(paths: Sequence[Path], run: Runner | None = None) -> list[Reading]:
    """Straighten a copy of each image and score it both ways up, one
    tesseract per CPU at a time. The images themselves are left alone."""
    run = run or tesseract
    workers = min(2 * len(paths), os.cpu_count() or 1) or 1
    with ThreadPoolExecutor(max_workers=workers) as pool:
        copies = list(pool.map(_copies, paths))
        pngs = [png for up, down, _ in copies for png in (up, down)]
        scores = list(pool.map(lambda png: score(run(png)), pngs))
    return [
        Reading(scores[2 * i], scores[2 * i + 1], angle) for i, (_, _, angle) in enumerate(copies)
    ]


def turn(path: Path) -> None:
    """Turn an image 180° in place. A JPEG keeps its quantization tables and
    subsampling, so re-encoding loses next to nothing; other formats are lossless."""
    with Image.open(path) as img:
        fmt = img.format
        opts = {"dpi": img.info["dpi"]} if "dpi" in img.info else {}
        if fmt == "JPEG":
            opts["qtables"] = img.quantization
            opts["subsampling"] = JpegImagePlugin.get_sampling(img)
        turned = img.transpose(Image.Transpose.ROTATE_180)
    tmp = path.with_name(f".{path.name}.tmp")
    turned.save(tmp, fmt, **opts)
    os.replace(tmp, path)
