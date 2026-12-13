"""Scan button on a Fujitsu ScanSnap iX500 to a paperless-ngx consume folder."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("scan2paperless")
except PackageNotFoundError:  # running from a checkout
    __version__ = "0+unknown"
