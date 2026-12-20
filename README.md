# scan2paperless

Press the scan button on a Fujitsu ScanSnap iX500 and the stack arrives in
[paperless-ngx](https://docs.paperless-ngx.com/) as PDFs, with no other action.

> **Status:** pre-release. Unit-tested; button and scanning not yet tested end
> to end.

## How it works

1. udev starts `scan2paperless.service` when the iX500 appears on USB.
2. The service reads the scanner's sensors about once a second
   (`scanimage -A`). A press of the scan button is a one-shot event: the
   scanner clears it once it's read, and after a few seconds if nobody reads
   it. Holding the button doesn't repeat it.
3. On a press with paper in the feeder, it scans the whole stack on both sides
   (SANE `fujitsu` backend: automatic page length and crop) into a work
   directory in RAM. The ultrasonic double-feed sensor stops the scan when two
   sheets overlap, instead of scanning them as one long page.
4. Sides with almost no ink are dropped as blank, then the pages are grouped:
   - **receipts** mode (default): one PDF per sheet, into `consume/receipts/`
     (paperless tags them `receipts`);
   - **documents** mode: one PDF for the whole stack, into `consume/`. By
     default it lasts one stack, then the mode returns to receipts;
   - **checks** mode (bank checks): one PDF per sheet, into
     `consume/bank/checks/`, which must exist. It also lasts one stack by
     default. The bad-scan and orientation checks below are for receipts only.

   A receipt that looks like a bad scan goes to `consume/receipts/check/`
   instead, so paperless tags it `check` for review: one that's faint (a
   sliver of paper), wider than tall (fed sideways) or under 40 mm long.

   A straightened copy of each receipt side is read with tesseract as
   scanned and turned 180°, and the side is turned when it reads clearly
   better upside down (`orientation`, on by default; skipped without
   tesseract). paperless's own rotation check (tesseract OSD) can't tell
   upside-down thermal receipts from upright ones.
5. Each PDF is written as `<name>.pdf.part` and renamed, so paperless never
   reads a partial file. paperless does the OCR.
6. The watcher exits when the scanner goes away.

Nothing is delivered unless the consume folder is a mounted share. Scanned
images never touch disk: the work directory must be tmpfs, and the service may
not swap.

When a scan stops part way (a jam or a double feed), the journal shows
scanimage's full output. In receipts and checks modes the complete sheets
before the stop are delivered, and the log names the sheet to rescan from;
checks mode stays for the rescan. In documents mode
nothing is delivered and the mode stays, so rescan the whole stack.

### Feeding

Receipts of mixed widths and lengths feed unevenly and tend to clump. Small
stacks of similar receipts work; otherwise feed one receipt per press. Each
press scans whatever is in the feeder, so that needs no special mode.

## Requirements

- Linux with systemd and udev
- `sane-backends` with the `fujitsu` backend (`scanimage`)
- Python 3.11+, `img2pdf` and `Pillow`
- optional: `tesseract` (with English data), to turn upside-down receipts
- paperless-ngx's consume folder mounted locally, typically over NFS, writable
  by the service

## Install

Gentoo: `app-misc/scan2paperless` in the
[pdemon overlay](https://github.com/pdemonaco/overlay). Elsewhere, install the
Python package and copy from `contrib/`:

| File | To |
|---|---|
| `scan2paperless.service` | `/usr/lib/systemd/system/` |
| `70-scan2paperless.rules` | `/usr/lib/udev/rules.d/` |
| `scan2paperless.conf` | `/etc/` |

The service runs as user `scan2paperless` (group `scan2paperless`, plus
`scanner`). If the consume folder is writable through a group, add it in a
drop-in:

```ini
# /etc/systemd/system/scan2paperless.service.d/group.conf
[Service]
SupplementaryGroups=paperless
```

## Usage

```sh
scan2paperless mode               # show the mode
scan2paperless mode documents     # next stack: one document
scan2paperless mode checks        # next stack: bank checks, one document each
scan2paperless scan               # scan the feeder now, without the button
scan2paperless scan --dry-run     # scan, report each side's ink, deliver nothing
scan2paperless scan --dry-run --keep DIR  # also copy each side's image to DIR
journalctl -u scan2paperless -f   # what the button watcher does
```

Members of group `scan2paperless` may switch the mode.

## Configuration

`/etc/scan2paperless.conf` (INI). Every setting is optional; the shipped file
lists them all with their defaults. The ones most likely to change:

| Setting | Default | |
|---|---|---|
| `[paperless] consume` | `/mnt/paperless/consume` | paperless's consume folder |
| `[paperless] receipts_dir` | `receipts` | Subfolder for receipts mode; it becomes a tag |
| `[paperless] bank_checks_dir` | `bank/checks` | Subfolder for checks mode |
| `[state] checks_once` | `yes` | Checks mode lasts one stack; `no`: until changed |
| `[pages] blank_threshold` | `0.0005` | Share of dark pixels below which a side is blank |
| `[pages] suspect_ink` | `0.002` | A receipt fainter than this goes to `check_dir` |
| `[pages] suspect_length_mm` | `40` | So does one shorter than this |
| `[pages] orientation` | `yes` | Turn upside-down receipts upright (tesseract) |
| `[pages] orientation_ratio` | `2` | How many times better the turned reading must score |
| `[paperless] check_dir` | `check` | Folder under `receipts_dir` for suspect receipts; empty: only log them |
| `[scanner] color` | `Color` | `Color`, `Gray` or `Lineart` |
| `[scanner] double_feed` | `yes` | Stop on overlapping sheets (ultrasonic sensor) |
| `[scanner] deskew` | `no` | The backend's deskew; it turns creased receipts askew |

### Tuning blank detection

Thermal receipts often carry faint print or ads on the back. Load a few
typical sheets and run `scan2paperless scan --dry-run`: it logs each side's
ink share and whether it counts as blank. Set `blank_threshold` between the
highest blank back and the lowest real page.

### Tuning orientation

`scan --dry-run` logs the skew and both orientation scores of each receipt
side, for example
`sheet 3 front: upside down (skew +20.0°, score 0° 230.0, 180° 6067.0)`. The
check reads a copy straightened by the skew (tesseract reads text tilted past
about 10° as junk either way up) and counts only words it is confident of.
Feed a mix of upright and upside-down receipts and set `orientation_ratio`
(180° score over 0° score) below the lowest ratio of a really upside-down side
and above the highest of an upright one; closer calls stay as scanned. On the
first 14 test sides, upright ones scored 0.05–0.13 and upside-down ones 5.3
and up, tilted up to 24°. `--keep DIR` copies every side's image to
DIR (created mode 0700, files 0600) to check them or rerun tesseract by hand.
**The images are the receipts themselves:** keep DIR in RAM or on encrypted
storage, and delete them when done. scan2paperless only warns when DIR isn't
in RAM.

Each side runs two single-threaded tesseract processes, as many in parallel
as there are CPUs, so a press takes about a second longer. The delivered page
is only turned, not straightened.

## Development

Conventions and commands: [`CLAUDE.md`](CLAUDE.md).

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests
ruff check . && ruff format --check .
```

Releases: bump `version` in `pyproject.toml` in a PR; merging it into `master`
tags the version and regenerates [`CHANGELOG.md`](CHANGELOG.md).
