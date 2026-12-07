"""Gabe: an agentic chief-of-staff harness."""

try:  # written by the build scripts (gabe/updater.py write_build_stamp); not in git
    from gabe._build import VERSION as __version__
except ImportError:
    __version__ = ""
__version__ = __version__ or "0.1.0"
