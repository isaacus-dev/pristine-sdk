"""The version of Pristine SDK."""

from importlib.metadata import version, PackageNotFoundError

try:
    __version__ = version("pristine-sdk")

except PackageNotFoundError:
    __version__ = "0.0.0"
