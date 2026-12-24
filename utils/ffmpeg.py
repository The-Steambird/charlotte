import re
import subprocess

lazy from pathlib import Path

from utils.errors import CharlotteError
from utils.logger import log
from utils.paths import bundle_root
from utils.strings import translate


def ffmpeg_path() -> Path:
    return bundle_root() / "ffmpeg.exe"


def filter_escape(value: str) -> str:
    r"""Escapes a path for an option value inside `-vf`, which ffmpeg unescapes once as a filter
    graph and then once more as that filter's options.

        C:\out\a'b.ass               path
        C\:\\out\\a\'b.ass           after the first re.sub for option parser
        C\\:\\\\out\\\\a\\\'b.ass    after the second for graph parser
    """
    value = re.sub(r"([\\:'])", r"\\\1", value)
    return re.sub(r"([\\'\[\],;])", r"\\\1", value)


def run_ffmpeg(args: list[str], error: str, input: bytes | None = None) -> None:
    cmd = [str(ffmpeg_path()), "-y", "-v", "error", "-nostdin", *args]
    try:
        result = subprocess.run(cmd, input=input, capture_output=True, check=False)
    except FileNotFoundError:
        raise CharlotteError(translate("FFMPEG_MISSING")) from None

    if result.returncode != 0:
        if result.stderr:
            log.error(result.stderr.decode("utf-8", errors="replace"))
        raise CharlotteError(translate("FFMPEG_FAILED", error=error, code=result.returncode))
