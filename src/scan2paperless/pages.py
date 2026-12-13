"""Blank-side detection and grouping scanned sides into documents."""

from dataclasses import dataclass
from pathlib import Path

from PIL import Image

MARGIN = 0.05  # ignore this share of each edge: shadows, crop slop
DARK = 128  # grey level below which a pixel counts as ink
MM_PER_INCH = 25.4


@dataclass(frozen=True)
class Side:
    path: Path
    sheet: int  # 1-based
    back: bool
    ink: float  # share of dark pixels
    size: tuple[int, int] = (0, 0)  # pixels, width x height, after cropping

    def blank(self, threshold: float) -> bool:
        return self.ink < threshold


def ink_share(path: Path) -> float:
    """Share of dark pixels, edges excluded, on a reduced greyscale copy."""
    with Image.open(path) as img:
        grey = img.convert("L")
    w, h = grey.size
    dx, dy = int(w * MARGIN), int(h * MARGIN)
    if w - 2 * dx > 0 and h - 2 * dy > 0:
        grey = grey.crop((dx, dy, w - dx, h - dy))
    factor = max(1, min(grey.size) // 300)
    if factor > 1:
        grey = grey.reduce(factor)
    hist = grey.histogram()
    total = sum(hist)
    return sum(hist[:DARK]) / total if total else 0.0


def page_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as img:
        return img.size


def sides(pages: list[Path], measure=None, size=None) -> list[Side]:
    """Pages from a duplex scan, in feed order, as sides of sheets."""
    measure = measure or ink_share
    size = size or page_size
    return [
        Side(path=p, sheet=i // 2 + 1, back=bool(i % 2), ink=measure(p), size=size(p))
        for i, p in enumerate(pages)
    ]


def suspect(doc: list[Side], resolution: int, min_ink: float, min_length_mm: float) -> str:
    """Why a receipt looks like a bad scan (a sliver, or fed sideways), or ''.

    Receipts are portrait, so a page wider than tall was fed sideways. A zero
    min_ink or min_length_mm turns that check off."""
    reasons = []
    ink = max(s.ink for s in doc)
    if ink < min_ink:
        reasons.append(f"faint (ink {ink:.4f})")
    width, height = doc[0].size
    if width > height:
        reasons.append(f"wider than tall ({width}x{height} px)")
    length_mm = height / resolution * MM_PER_INCH
    if height and length_mm < min_length_mm:
        reasons.append(f"short ({length_mm:.0f} mm)")
    return ", ".join(reasons)


def documents(all_sides: list[Side], mode: str, threshold: float) -> list[list[Side]]:
    """Group the non-blank sides: one document per sheet in receipts mode, one
    for the whole stack in documents mode. Sheets with no ink are dropped."""
    kept = [s for s in all_sides if not s.blank(threshold)]
    if mode == "documents":
        return [kept] if kept else []
    by_sheet: dict[int, list[Side]] = {}
    for s in kept:
        by_sheet.setdefault(s.sheet, []).append(s)
    return [by_sheet[n] for n in sorted(by_sheet)]
