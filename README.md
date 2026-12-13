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
   (SANE `fujitsu` backend: automatic page length, crop, deskew) into a work
   directory in RAM. The ultrasonic double-feed sensor stops the scan when two
   sheets overlap, instead of scanning them as one long page.
4. Sides with almost no ink are dropped as blank, then the pages are grouped:
   - **receipts** mode (default): one PDF per sheet, into `consume/receipts/`
     (paperless tags them `receipts`);
   - **documents** mode: one PDF for the whole stack, into `consume/`. By
     default it lasts one stack, then the mode returns to receipts.

   A receipt that looks like a bad scan goes to `consume/receipts/check/`
   instead, so paperless tags it `check` for review: one that's faint (a
   sliver of paper), wider than tall (fed sideways) or under 40 mm long.
5. Each PDF is written as `<name>.pdf.part` and renamed, so paperless never
   reads a partial file. paperless does the OCR.
6. The watcher exits when the scanner goes away.

Nothing is delivered unless the consume folder is a mounted share. Scanned
images never touch disk: the work directory must be tmpfs, and the service may
not swap.

When a scan stops part way (a jam or a double feed), the journal shows
scanimage's full output. In receipts mode the complete sheets before the stop
are delivered, and the log names the sheet to rescan from. In documents mode
nothing is delivered and the mode stays, so rescan the whole stack.

### Feeding

Receipts of mixed widths and lengths feed unevenly and tend to clump. Small
stacks of similar receipts work; otherwise feed one receipt per press. Each
press scans whatever is in the feeder, so that needs no special mode.

## Requirements

- Linux with systemd and udev
- `sane-backends` with the `fujitsu` backend (`scanimage`)
- Python 3.11+, `img2pdf` and `Pillow`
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
scan2paperless scan               # scan the feeder now, without the button
scan2paperless scan --dry-run     # scan, report each side's ink, deliver nothing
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
| `[pages] blank_threshold` | `0.0005` | Share of dark pixels below which a side is blank |
| `[pages] suspect_ink` | `0.002` | A receipt fainter than this goes to `check_dir` |
| `[pages] suspect_length_mm` | `40` | So does one shorter than this |
| `[paperless] check_dir` | `check` | Folder under `receipts_dir` for suspect receipts; empty: only log them |
| `[scanner] color` | `Color` | `Color`, `Gray` or `Lineart` |
| `[scanner] double_feed` | `yes` | Stop on overlapping sheets (ultrasonic sensor) |

### Tuning blank detection

Thermal receipts often carry faint print or ads on the back. Load a few
typical sheets and run `scan2paperless scan --dry-run`: it logs each side's
ink share and whether it counts as blank. Set `blank_threshold` between the
highest blank back and the lowest real page.

## Development

Conventions and commands: [`CLAUDE.md`](CLAUDE.md).

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests
ruff check . && ruff format --check .
```

Releases: bump `version` in `pyproject.toml` in a PR; merging it into `master`
tags the version and regenerates [`CHANGELOG.md`](CHANGELOG.md).
