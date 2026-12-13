"""Blank-side detection and grouping scanned sides into documents."""

from dataclasses import dataclass
from pathlib import Path

from PIL import Image

MARGIN = 0.05  # ignore this share of each edge: shadows, crop slop
DARK = 128  # grey level below which a pixel counts as ink


@dataclass(frozen=True)
class Side:
    path: Path
    sheet: int  # 1-based
    back: bool
    ink: float  # share of dark pixels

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


def sides(pages: list[Path], measure=None) -> list[Side]:
    """Pages from a duplex scan, in feed order, as sides of sheets."""
    measure = measure or ink_share
    return [
        Side(path=p, sheet=i // 2 + 1, back=bool(i % 2), ink=measure(p))
        for i, p in enumerate(pages)
    ]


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
