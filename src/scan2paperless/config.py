"""Configuration: an INI file where every setting has a default."""

import configparser
import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PATH = Path("/etc/scan2paperless.conf")
MODES = ("receipts", "documents", "checks")
COLOR_MODES = ("Color", "Gray", "Lineart")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    # [scanner]
    device: str = ""  # empty: the first fujitsu device scanimage lists
    resolution: int = 300
    color: str = "Color"
    page_height_mm: float = 876.0  # the iX500's maximum; with ald, long receipts fit
    poll_interval: float = 1.0
    double_feed: bool = True  # stop on overlapping sheets (ultrasonic)
    deskew: bool = False  # the backend's deskew misjudges creased receipts
    # [pages]
    blank_threshold: float = 0.0005  # share of dark pixels below which a side is blank
    suspect_ink: float = 0.002  # a receipt fainter than this goes to check_dir
    suspect_length_mm: float = 40.0  # so does one shorter than this
    orientation: bool = True  # turn upside-down receipts upright (tesseract)
    orientation_ratio: float = 2.0  # turned score / upright score needed to turn a side
    # [paperless]
    consume: Path = Path("/mnt/paperless/consume")
    receipts_dir: str = "receipts"
    documents_dir: str = ""  # the consume folder itself: paperless's inbox
    bank_checks_dir: str = "bank/checks"  # checks mode; not check_dir, the review folder
    check_dir: str = "check"  # under receipts_dir: suspect receipts, tagged for review
    require_mount: bool = True
    file_mode: int = 0o640
    # [state]
    mode_file: Path = Path("/var/lib/scan2paperless/mode")
    default_mode: str = "receipts"
    documents_once: bool = True  # documents mode lasts one stack
    checks_once: bool = True  # so does checks mode
    work_dir: Path | None = None  # default: $RUNTIME_DIRECTORY, then $XDG_RUNTIME_DIR

    def destination(self, mode: str) -> Path:
        sub = {
            "receipts": self.receipts_dir,
            "documents": self.documents_dir,
            "checks": self.bank_checks_dir,
        }[mode]
        return self.consume / sub if sub else self.consume

    def work_root(self) -> Path:
        if self.work_dir:
            return self.work_dir
        for var in ("RUNTIME_DIRECTORY", "XDG_RUNTIME_DIR"):
            value = os.environ.get(var)
            if value:
                # systemd may pass several directories, separated by ':'
                return Path(value.split(":")[0])
        raise ConfigError("no work directory: set [state] work_dir or run under systemd")


def load(path: Path | None = None) -> Config:
    """Read the config file; a missing default file means all defaults."""
    if path is None:
        env = os.environ.get("SCAN2PAPERLESS_CONFIG")
        path = Path(env) if env else DEFAULT_PATH
        if not env and not path.exists():
            return Config()
    parser = configparser.ConfigParser(interpolation=None)
    try:
        with open(path, encoding="utf-8") as fh:
            parser.read_file(fh)
    except OSError as err:
        raise ConfigError(f"{path}: {err.strerror}") from err

    d = Config()
    try:
        sc = parser["scanner"] if parser.has_section("scanner") else {}
        pg = parser["pages"] if parser.has_section("pages") else {}
        pl = parser["paperless"] if parser.has_section("paperless") else {}
        st = parser["state"] if parser.has_section("state") else {}
        cfg = Config(
            device=sc.get("device", d.device).strip(),
            resolution=int(sc.get("resolution", d.resolution)),
            color=sc.get("color", d.color).strip(),
            page_height_mm=float(sc.get("page_height_mm", d.page_height_mm)),
            poll_interval=float(sc.get("poll_interval", d.poll_interval)),
            double_feed=_bool(sc.get("double_feed"), d.double_feed),
            deskew=_bool(sc.get("deskew"), d.deskew),
            blank_threshold=float(pg.get("blank_threshold", d.blank_threshold)),
            suspect_ink=float(pg.get("suspect_ink", d.suspect_ink)),
            suspect_length_mm=float(pg.get("suspect_length_mm", d.suspect_length_mm)),
            orientation=_bool(pg.get("orientation"), d.orientation),
            orientation_ratio=float(pg.get("orientation_ratio", d.orientation_ratio)),
            consume=Path(pl.get("consume", str(d.consume))),
            receipts_dir=pl.get("receipts_dir", d.receipts_dir).strip(),
            documents_dir=pl.get("documents_dir", d.documents_dir).strip(),
            bank_checks_dir=pl.get("bank_checks_dir", d.bank_checks_dir).strip(),
            check_dir=pl.get("check_dir", d.check_dir).strip(),
            require_mount=_bool(pl.get("require_mount"), d.require_mount),
            file_mode=int(pl.get("file_mode", oct(d.file_mode)), 8),
            mode_file=Path(st.get("mode_file", str(d.mode_file))),
            default_mode=st.get("default_mode", d.default_mode).strip(),
            documents_once=_bool(st.get("documents_once"), d.documents_once),
            checks_once=_bool(st.get("checks_once"), d.checks_once),
            work_dir=Path(st["work_dir"]) if st.get("work_dir", "").strip() else None,
        )
    except ValueError as err:
        raise ConfigError(f"{path}: {err}") from err
    _validate(cfg, path)
    return cfg


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    v = value.strip().lower()
    if v in ("1", "yes", "true", "on"):
        return True
    if v in ("0", "no", "false", "off"):
        return False
    raise ValueError(f"not a boolean: {value!r}")


def _validate(cfg: Config, path: Path) -> None:
    if cfg.color not in COLOR_MODES:
        raise ConfigError(f"{path}: color must be one of {', '.join(COLOR_MODES)}")
    if cfg.default_mode not in MODES:
        raise ConfigError(f"{path}: default_mode must be one of {', '.join(MODES)}")
    if not 0 < cfg.blank_threshold < 1:
        raise ConfigError(f"{path}: blank_threshold must be between 0 and 1")
    if not 0 <= cfg.suspect_ink < 1 or cfg.suspect_length_mm < 0:
        raise ConfigError(f"{path}: suspect_ink must be in [0, 1), suspect_length_mm >= 0")
    if cfg.orientation_ratio < 1:
        raise ConfigError(f"{path}: orientation_ratio must be >= 1")
    if cfg.poll_interval <= 0:
        raise ConfigError(f"{path}: poll_interval must be positive")
    for name in ("receipts_dir", "documents_dir", "bank_checks_dir", "check_dir"):
        sub = getattr(cfg, name)
        if sub and (Path(sub).is_absolute() or ".." in Path(sub).parts):
            raise ConfigError(f"{path}: {name} must be relative to consume")
