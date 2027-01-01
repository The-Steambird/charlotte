import sys

from pathlib import Path


def bundle_root() -> Path:
    """Root of the read-only resources that ship with the engine (ffmpeg.exe, vs/ scripts). This is
    the bin/ folder beside the built .exe, or the repo root when running from source."""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).parent.parent


def app_root() -> Path:
    """Directory of user-facing files that persist across runs (keys.json, Subtitle/, font/). This
    is the folder of the built .exe, or the repo root when running from source."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).parent.parent
