# RULES
- CONSTRAINTS: Keep changes minimal; don’t refactor unrelated code; no new deps.
- OUTPUT: (1) files changed list (2) patch (3) short rationale.
- DON’T: explain basics, restate prompt, or list possibilities.
- Before editing code: give a plan in <=5 bullets, each <=12 words. Then implement. No extra commentary.

# Workflow
- Always perform lint checks when you are done making a series of changes
- Prefer single tests, not the entire suite, for performance
- Do not scan with the real scanner unless asked: it feeds whatever is loaded

# Code style
- Use conventional commit syntax for commit messages
- Python 3.11+, standard library only at runtime except `img2pdf` and `Pillow`
  (both Gentoo packages). No other runtime dependencies; the `tesseract`
  program is optional (orientation check skipped without it).
- Don't write bytecode into the tree: run checks with `PYTHONDONTWRITEBYTECODE=1`.

## Build & Test Commands

### Lint

```bash
ruff check . && ruff format --check .
```

CI runs ruff (`.github/workflows/20_lint-and-unit.yml`). Without ruff locally,
at least check syntax:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -c 'import ast, pathlib; [ast.parse(p.read_text(), str(p)) for p in pathlib.Path(".").rglob("*.py")]'
```

### Unit Tests

```bash
# All tests
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests

# One file
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest tests/test_pages.py
```

Tests never touch the scanner or the network: `scanimage` is replaced by fakes.

## Architecture

Design and usage: `README.md`. Read it before adding code.

### Purpose

Turn a press of a Fujitsu ScanSnap iX500's scan button into PDFs in a
paperless-ngx consume folder, with no other action. Receipts and checks
modes make one document per sheet; documents mode one document per stack.

### Module Structure

- `config.py`: INI config (`/etc/scan2paperless.conf`, `SCAN2PAPERLESS_CONFIG`
  or `--config`); every setting has a default.
- `scanner.py`: everything that runs `scanimage` (device lookup, sensor
  polling, batch scans).
- `pages.py`: blank-side detection (Pillow) and grouping pages into documents.
- `orient.py`: orientation check (tesseract at 0° and 180°), turning pages.
- `deliver.py`: work directory checks (RAM only), PDF building (img2pdf) and
  atomic delivery into the consume folder.
- `cli.py`: `watch`, `scan`, `mode` subcommands.
- `contrib/`: systemd unit, udev rule and example config, installed by the
  package (Gentoo: `app-misc/scan2paperless` in the pdemon overlay).

### Conventions

- No scan image is ever written to persistent storage: pages live in a
  work directory that must be on tmpfs (checked), and the service runs with
  `MemorySwapMax=0`. Only finished PDFs leave it, straight into the consume
  folder. `scan --keep DIR` is the only other way images leave it.
- Delivery is atomic: `<name>.pdf.part`, then rename. paperless ignores the
  `.part` extension.
- A scan is all-or-nothing: on any error nothing is delivered and the user
  rescans. Exception: a failed orientation check only leaves pages as scanned.
- The button is a one-shot event, cleared when read and expiring after a few
  seconds unread: poll about once a second.

### Releases

- The version is `project.version` in `pyproject.toml`; bump it in the PR that
  should release.
- Merging a PR into `master` with a new version tags it (`X.Y.Z`, no `v`) and
  regenerates `CHANGELOG.md` with git-cliff (`cliff.toml`),
  `.github/workflows/75_release_generate_tag_changelog.yml`.
- The overlay ebuild fetches the tag's GitHub archive.
- The repository uses the sha256 object format. libgit2-based tools such as
  git-cliff can't open it: run them on a sha1 copy made with
  `git fast-export --all | git fast-import` (see the release workflow).
  Locally: `git-cliff --repository <sha1-copy> --tag X.Y.Z`.
