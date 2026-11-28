"""HANZIVA DataKit local processing workbench."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("hanziva-datakit")
except PackageNotFoundError:
    __version__ = "0+unknown"

__all__ = ["__version__"]
