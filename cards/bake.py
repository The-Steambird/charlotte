import subprocess
import sys
import threading

from dataclasses import dataclass
lazy from pathlib import Path

lazy import numpy as np
lazy import vapoursynth as vs

from cards.effect import CardSound, find_effect
from cards.text import FPS
from utils.errors import CharlotteError
from utils.ffmpeg import ffmpeg_path, filter_escape
from utils.strings import translate


@dataclass(frozen=True)
class CardJob:
    """The burned script goes into `scripts`, a folder the pipeline's cleanup removes. The sound is
    not the worker's, and the pipeline mixes it into the dubs before the encode."""

    stem: str
    language: str
    fonts: Path
    scripts: Path
    sound: CardSound | None = None


class Burns:
    """The card's text burned over black and over white, by an ffmpeg process each.

    The burns arrive in frame order but `bake` asks for them out of order. A frame read ahead waits
    as bytes rather than floats which takes 4x more memory.
    """

    def __init__(self, job: CardJob, script: str, first: int, count: int, size: tuple):
        self.height, self.width = size
        self.count = count
        job.scripts.mkdir(parents=True, exist_ok=True)
        path = job.scripts / f"{job.stem}_card.ass"
        path.write_text(script, encoding="utf-8")
        self.processes = [self.start(path, job.fonts, first, gray) for gray in (0, 255)]
        self.read = 0
        self.waiting = {}
        self.lock = threading.Lock()

    def start(self, script: Path, fonts: Path, first: int, gray: int) -> subprocess.Popen:
        graph = (
            "scale=in_range=full:in_color_matrix=bt601,format=rgb24,"
            f"ass=filename={filter_escape(str(script))}:fontsdir={filter_escape(str(fonts))}"
        )
        command = [
            str(ffmpeg_path()), "-v", "error",
            # The events are timed in the video's own times.
            "-itsoffset", f"{first / FPS:.6f}",
            "-f", "yuv4mpegpipe", "-i", "pipe:0",
            "-vf", graph,
            # Without it ffmpeg fills the time before the offset with copies of the first frame.
            "-fps_mode", "passthrough",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
        ]  # fmt: skip
        process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        threading.Thread(target=self.feed, args=(process, gray), daemon=True).start()
        return process

    def feed(self, process: subprocess.Popen, gray: int) -> None:
        # A full range gray Y4M of solid 0 or 255 comes out as exact RGB black or white.
        header = f"YUV4MPEG2 W{self.width} H{self.height} F{FPS}:1 Ip A1:1 Cmono XCOLORRANGE=FULL\n"
        frame = b"FRAME\n" + bytes([gray]) * (self.width * self.height)
        try:
            with process.stdin as stdin:
                stdin.write(header.encode())
                for _ in range(self.count):
                    stdin.write(frame)
        except OSError:
            # The process ended early, and the reader reports why.
            pass

    def next_burn(self, process: subprocess.Popen):
        size = self.width * self.height * 3
        raw = process.stdout.read(size)
        if len(raw) < size:
            process.wait()
            error = process.stderr.read().decode("utf-8", errors="replace").strip()
            raise CharlotteError(translate("EFFECT_BURN_FAILED", error=error))
        return np.frombuffer(raw, np.uint8).reshape(self.height, self.width, 3)

    def frame(self, index: int) -> tuple:
        """The text over black and over white. Each frame can be asked for only once."""
        with self.lock:
            while index not in self.waiting:
                self.waiting[self.read] = [self.next_burn(process) for process in self.processes]
                self.read += 1
            black, white = self.waiting.pop(index)
        return black.astype(np.float32) / 255, white.astype(np.float32) / 255


def keep_few(clip: vs.VideoNode) -> vs.VideoNode:
    """Limits the clip's cache to one frame per thread. VapourSynth's default of 20 takes about 1 GB
    more over the ten clips of a card."""
    vs.core.std.SetVideoCache(clip, mode=1, fixedsize=1, maxsize=vs.core.num_threads)
    return clip


def to_video(rgb: vs.VideoNode, target: vs.VideoFormat) -> vs.VideoNode:
    """Converts the RGB clip back to the video's format, which stores color at half size.

    Shrinking the color once blurs fine red art such as Rerir's thorn line. Each round scales the
    small color up again like a player would, and corrects it by what is missing. After eight rounds
    the color outside the card is back to what it was.
    """
    core = vs.core
    full = keep_few(core.resize.Bicubic(rgb, format=vs.YUV444PS, matrix_s="170m"))
    halved = core.resize.Bicubic(full, format=vs.YUV420PS)
    color = [1, 2]
    for _ in range(8):
        halved = keep_few(halved)
        shown = core.resize.Bicubic(halved, format=vs.YUV444PS)
        lost = core.std.MakeDiff(full, shown, planes=color)
        lost = core.resize.Bicubic(lost, format=vs.YUV420PS)
        halved = core.std.MergeDiff(halved, lost, planes=color)
    return core.resize.Bicubic(halved, format=target.id, range_s="limited")


def bake(clip: vs.VideoNode, job: CardJob) -> vs.VideoNode:
    """Draws the card into the filter's 10-bit clip to avoid banding."""
    card = find_effect(job.stem)
    first, last = card.first, card.first + len(card.frames)
    size = (clip.height, clip.width)
    burns = Burns(job, card.script(job.language), first, last - first, size)
    rgb = vs.core.resize.Bicubic(
        clip[first:last], format=vs.RGBS, matrix_in_s="170m", range_in_s="limited"
    )
    keep_few(rgb)

    def draw(n: int, f: vs.VideoFrame) -> vs.VideoFrame:
        picture = np.stack([np.asarray(f[plane]) for plane in range(3)], axis=-1)
        drawn = card.draw(n, picture, burns.frame(n), job.language)
        out = f.copy()
        for plane in range(3):
            np.copyto(np.asarray(out[plane]), drawn[..., plane])
        return out

    # The drawing threads hand Python's lock to each other after every short numpy call. At the
    # default of 5 ms they wait on it for about a tenth of the drawing time.
    sys.setswitchinterval(0.0001)
    # A single ModifyFrame draws 1 frame at a time and leaves most of the processor idle.
    drawers = [vs.core.std.ModifyFrame(rgb, rgb, draw) for _ in range(vs.core.num_threads)]
    for drawer in drawers:
        # VapourSynth would cache these frames even though FrameEval asks for each only once.
        vs.core.std.SetVideoCache(drawer, mode=0)
    drawn = vs.core.std.FrameEval(rgb, lambda n: drawers[n % len(drawers)])
    return clip[:first] + to_video(drawn, clip.format) + clip[last:]
