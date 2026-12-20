"""Command line: watch the button, scan once, or show and set the mode."""

import argparse
import logging
import os
import signal
import sys
import tempfile
import time
from pathlib import Path

from scan2paperless import __version__, deliver, orient, pages, scanner
from scan2paperless.config import MODES, Config, ConfigError, load

log = logging.getLogger("scan2paperless")

GONE_AFTER = 3  # consecutive failed sensor reads before the scanner counts as gone


def read_mode(cfg: Config) -> str:
    try:
        value = cfg.mode_file.read_text().strip()
    except FileNotFoundError:
        return cfg.default_mode
    if value not in MODES:
        log.warning("%s: unknown mode %r, using %s", cfg.mode_file, value, cfg.default_mode)
        return cfg.default_mode
    return value


def write_mode(cfg: Config, mode: str) -> None:
    tmp = cfg.mode_file.with_name(f".{cfg.mode_file.name}.tmp")
    tmp.write_text(f"{mode}\n")
    os.chmod(tmp, 0o664)
    os.replace(tmp, cfg.mode_file)


def side_name(s: pages.Side) -> str:
    return f"sheet {s.sheet} {'back' if s.back else 'front'}"


def orient_receipts(cfg: Config, docs: list[list[pages.Side]], turn: bool) -> None:
    """Turn each kept side that reads better upside down; log both scores."""
    if not cfg.orientation:
        log.info("orientation check off ([pages] orientation = no)")
        return
    if not orient.available():
        log.warning("orientation check skipped: tesseract not found")
        return
    kept = [s for doc in docs for s in doc]
    try:
        readings = orient.read([s.path for s in kept])
    except orient.OrientationError as err:
        log.warning("orientation check failed, pages stay as scanned: %s", err)
        return
    for s, r in zip(kept, readings, strict=True):
        scores = f"skew {r.skew:+.1f}°, score 0° {r.upright:.1f}, 180° {r.upside_down:.1f}"
        if not r.turn(cfg.orientation_ratio):
            verdict = "unsure, as scanned" if r.upside_down > r.upright else "upright"
            log.info("%s: %s (%s)", side_name(s), verdict, scores)
            continue
        if turn:
            orient.turn(s.path)
        log.info("%s: upside down (%s)%s", side_name(s), scores, ": turned" if turn else "")


def run_scan(
    cfg: Config, device: str, mode: str, dry_run: bool = False, keep: Path | None = None
) -> int:
    """Scan the feeder and deliver one PDF per document. Returns the count.
    keep: a folder that gets a copy of every side's image, for tuning."""
    root = cfg.work_root()
    deliver.check_work_root(root)
    dest = cfg.destination(mode)
    if not dry_run:
        deliver.check_destination(cfg, dest)  # before feeding paper
    if keep:
        keep.mkdir(mode=0o700, parents=True, exist_ok=True)
        if deliver.filesystem_of(keep) not in deliver.RAM_FILESYSTEMS:
            log.warning(
                "--keep: %s is not in RAM. The images are as sensitive as the paper: "
                "keep them on encrypted storage and delete them when done",
                keep,
            )

    with tempfile.TemporaryDirectory(dir=root, prefix="scan-") as tmp:
        log.info("scanning in %s mode", mode)
        stopped = False
        try:
            scanned = scanner.scan_batch(device, cfg, Path(tmp))
        except scanner.ScanStopped as err:
            for line in err.detail.splitlines():
                log.warning("scanimage: %s", line)
            # Receipts and checks are one per sheet, so the finished ones stand
            # alone; a document missing its later pages would be filed incomplete.
            if mode == "documents" or not err.pages:
                raise
            stopped = True
            sheets = len(err.pages) // 2
            log.error(
                "scan stopped after %d complete sheet(s): %s. Delivering those; "
                "rescan from sheet %d",
                sheets,
                err,
                sheets + 1,
            )
            scanned = err.pages
        all_sides = pages.sides(scanned)
        if keep:
            copies = deliver.keep_copies(all_sides, keep)
            log.info("kept %d image(s) in %s", len(copies), keep)
        for s in all_sides:
            log.info(
                "%s: ink %.4f%s",
                side_name(s),
                s.ink,
                " (blank)" if s.blank(cfg.blank_threshold) else "",
            )
        docs = pages.documents(all_sides, mode, cfg.blank_threshold)
        # A receipt that came out as a sliver or sideways is still delivered,
        # into check_dir: paperless tags it for review.
        checks = [
            pages.suspect(doc, cfg.resolution, cfg.suspect_ink, cfg.suspect_length_mm)
            if mode == "receipts"
            else ""
            for doc in docs
        ]
        for doc, why in zip(docs, checks, strict=True):
            if why:
                log.warning("sheet %d looks like a bad scan: %s", doc[0].sheet, why)
        if mode == "receipts" and docs:
            orient_receipts(cfg, docs, turn=not dry_run)
        if dry_run:
            log.info("dry run: %d document(s) to %s, nothing delivered", len(docs), dest)
            return len(docs)
        if not docs:
            log.warning("every side was blank: nothing delivered")
            return 0
        pdfs = [deliver.build_pdf([s.path for s in doc], cfg.resolution) for doc in docs]

    for name, data, why in zip(deliver.file_names(len(pdfs)), pdfs, checks, strict=True):
        target = deliver.review_dir(dest / cfg.check_dir) if why and cfg.check_dir else dest
        path = deliver.write_atomic(target, name, data, cfg.file_mode)
        log.info("delivered %s%s", path, " for review" if why else "")
    once = {"documents": cfg.documents_once, "checks": cfg.checks_once}.get(mode, False)
    if once and stopped:
        log.info("mode stays %s for the rescan", mode)
    elif once and cfg.default_mode != mode:
        write_mode(cfg, cfg.default_mode)
        log.info("mode reset to %s", cfg.default_mode)
    return len(pdfs)


def cmd_watch(cfg: Config, args: argparse.Namespace) -> int:
    try:
        device = cfg.device or scanner.find_device()
    except scanner.NoScanner as err:
        log.info("%s: nothing to watch", err)
        return 0
    log.info("watching %s", device)
    failures = 0
    while True:
        try:
            sensors = scanner.read_sensors(device)
            failures = 0
        except scanner.DeviceBusy as err:
            # A manual scan has it: the scanner is there, so this isn't a failure
            log.debug("scanner busy: %s", err)
            failures = 0
            time.sleep(cfg.poll_interval)
            continue
        except scanner.NoScanner as err:
            failures += 1
            if failures >= GONE_AFTER:
                log.info("scanner gone (%s): stopping", err)
                return 0
            time.sleep(cfg.poll_interval)
            continue
        if sensors.get("scan"):
            if not sensors.get("page-loaded"):
                log.info("button pressed with an empty feeder: ignored")
            else:
                try:
                    run_scan(cfg, device, read_mode(cfg))
                except (scanner.ScannerError, deliver.DeliveryError, ConfigError, OSError) as err:
                    log.error("scan failed, nothing delivered: %s", err)
        time.sleep(cfg.poll_interval)


def cmd_scan(cfg: Config, args: argparse.Namespace) -> int:
    device = cfg.device or scanner.find_device()
    mode = args.mode or read_mode(cfg)
    count = run_scan(cfg, device, mode, dry_run=args.dry_run, keep=args.keep)
    return 0 if count or args.dry_run else 1


def cmd_mode(cfg: Config, args: argparse.Namespace) -> int:
    if args.mode:
        write_mode(cfg, args.mode)
    print(read_mode(cfg))
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="scan2paperless", description=__doc__)
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--config", type=Path, help="config file (default /etc/scan2paperless.conf)")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = p.add_subparsers(dest="command", required=True)

    w = sub.add_parser("watch", help="scan whenever the scan button is pressed")
    w.set_defaults(func=cmd_watch)

    s = sub.add_parser("scan", help="scan the feeder now")
    s.add_argument("--mode", choices=MODES, help="override the current mode for this scan")
    s.add_argument(
        "--dry-run",
        action="store_true",
        help="scan and report each side's ink, deliver nothing (for tuning blank_threshold)",
    )
    s.add_argument(
        "--keep",
        type=Path,
        metavar="DIR",
        help="copy each side's image to DIR (for tuning; the images are sensitive)",
    )
    s.set_defaults(func=cmd_scan)

    m = sub.add_parser("mode", help="show the mode, or set it")
    m.add_argument("mode", nargs="?", choices=MODES)
    m.set_defaults(func=cmd_mode)
    return p


def _terminate(signum, frame):
    raise SystemExit(128 + signum)  # unwinds, so the work directory is removed


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    journal = "JOURNAL_STREAM" in os.environ
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(message)s" if journal else "%(asctime)s %(levelname)s %(message)s",
    )
    signal.signal(signal.SIGTERM, _terminate)
    try:
        cfg = load(args.config)
        return args.func(cfg, args)
    except (ConfigError, scanner.ScannerError, deliver.DeliveryError, OSError) as err:
        log.error("%s", err)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
