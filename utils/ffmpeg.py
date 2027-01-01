import re
import subprocess

lazy from pathlib import Path

from utils.errors import CharlotteError
from utils.logger import log
from utils.paths import bundle_root
from utils.power import leave_efficiency_mode
from utils.strings import translate


def ffmpeg_path() -> Path:
    return bundle_root() / "ffmpeg.exe"


def filter_escape(value: str) -> str:
    r"""Escapes a path for an option value inside `-vf`. ffmpeg unescapes the value twice, first as
    part of the filter graph and then as an option of the filter, so the escaping is done in the
    opposite order.

        C:\out\a'b.ass               path
        C\:\\out\\a\'b.ass           after the first re.sub, for the option parser
        C\\:\\\\out\\\\a\\\'b.ass    after the second, for the graph parser
    """
    value = re.sub(r"([\\:'])", r"\\\1", value)
    return re.sub(r"([\\'\[\],;])", r"\\\1", value)


def run_ffmpeg(args: list[str], error: str, input: bytes | None = None) -> None:
    cmd = [str(ffmpeg_path()), "-y", "-v", "error", "-nostdin", *args]
    stdin = None if input is None else subprocess.PIPE
    try:
        process = subprocess.Popen(
            cmd,
            stdin=stdin,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError:
        raise CharlotteError(translate("FFMPEG_MISSING")) from None

    leave_efficiency_mode(process)
    _, stderr = process.communicate(input)

    if process.returncode != 0:
        if stderr:
            log.error(stderr.decode("utf-8", errors="replace"))
        raise CharlotteError(translate("FFMPEG_FAILED", error=error, code=process.returncode))
