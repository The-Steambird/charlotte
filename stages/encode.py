import importlib
import multiprocessing
import re
import signal
import subprocess
import sys
import threading

from concurrent.futures import ThreadPoolExecutor
lazy from multiprocessing.synchronize import Event
lazy from pathlib import Path

lazy import vapoursynth as vs

from utils.ffmpeg import ffmpeg_path, filter_escape
from utils.paths import bundle_root
from utils.power import leave_efficiency_mode
from utils.reporter import QueueReporter, Reporter, relay_worker
from utils.strings import translate
lazy from cards.bake import CardJob, bake


DEFAULT_CRF = 13.0
DEFAULT_PRESET = "slow"
X265_PRESETS = [
    "ultrafast",
    "superfast",
    "veryfast",
    "faster",
    "fast",
    "medium",
    "slow",
    "slower",
    "veryslow",
    "placebo",
]
X265_COLOR_TAGS = "colorprim=bt709:transfer=bt709:colormatrix=smpte170m"


def subtitle_filter(subtitle: Path, fonts: list[Path]) -> str:
    """Returns the ffmpeg filter that burns the subtitle into the video. libass loads fonts from a
    folder, so the filter gets the one they are in. No color matrix is set because the filter uses
    BT.601 like the source."""
    graph = f"ass=filename={filter_escape(str(subtitle))}"
    if fonts:
        graph += f":fontsdir={filter_escape(str(fonts[0].parent))}"
    return graph


def encode_args(
    crf: float, preset: str, x265_params: str | None = None, video_filter: str | None = None
) -> list[str]:
    if x265_params is None:
        tuning = [
            "keyint=300",
            "min-keyint=30",
            "no-open-gop=1",
            "aq-mode=3",
            "aq-strength=1.0",
            "qcomp=0.6",
            "cbqpoffs=-2",
            "crqpoffs=-2",
            "no-cutree=1",
            "psy-rd=2.0",
            "psy-rdoq=1.7",
            "no-strong-intra-smoothing=1",
            "deblock=-2,-2",
            "no-sao=1",
        ]
        if preset in ("slow", "slower", "veryslow", "placebo"):
            tuning += [
                "ctu=32",
                "ref=5",
                "bframes=8",
                "b-pyramid=1",
                "no-mcstf=1",
                "lookahead-slices=0",
                "rd=4",
                "max-merge=5",
                "rskip=0",
                "b-intra=1",
                "subme=4",
                "no-limit-modes=1",
                "tu-intra-depth=2",
                "tu-inter-depth=2",
            ]
        x265_params = ":".join(tuning)

    params = f"{x265_params}:{X265_COLOR_TAGS}" if x265_params else X265_COLOR_TAGS
    args = ["-vf", video_filter] if video_filter else []
    args += [
        "-c:v", "libx265",
        "-pix_fmt", "yuv420p10le",
        "-profile:v", "main10",
        "-preset", preset,
        "-crf", str(crf),
        "-color_range", "tv",
        "-x265-params", params,
        # Audio and subtitles are muxed in this same run. The bundled ffmpeg has no HEVC decoder, so
        # a later mux would get the B-frame timestamps wrong and the video would stutter.
        "-c:a", "copy",
        "-c:s", "copy",
    ]  # fmt: skip
    return args


def parse_ffmpeg_stderr(process: subprocess.Popen, task, reporter: Reporter) -> None:
    progress_keys = {
        "frame",
        "fps",
        "stream_0_0_q",
        "bitrate",
        "total_size",
        "out_time_us",
        "out_time_ms",
        "out_time",
        "dup_frames",
        "drop_frames",
        "speed",
        "progress",
    }
    ffmpeg_levels = {
        "panic": "error",
        "fatal": "error",
        "error": "error",
        "warning": "warning",
        "info": "info",
        "verbose": "debug",
        "debug": "debug",
        "trace": "debug",
    }
    level_tag = re.compile(r"\[(panic|fatal|error|warning|info|verbose|debug|trace)]")

    for raw in process.stderr:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue

        key, _, value = line.partition("=")
        if key == "frame" and value.isdigit():
            task.set_completed(int(value))
        elif key not in progress_keys:
            match = level_tag.search(line)
            level = "info"
            if match:
                level = ffmpeg_levels[match.group(1)]
                line = line.replace(f"{match.group()} ", "", 1)
            reporter.log(level, line)


def build_clip(source: Path, filtered: bool, upscale: int | None, reporter: Reporter):
    if filtered:
        reporter.log("info", translate("VS_FILTER_APPLYING", script="vs/default.py"))
        clip = importlib.import_module("vs.default").filter_chain(source)
    else:
        # cachemode=0 turns off the saved index, which BestSource finds by the file's path. The
        # frames of a card section are stored under the same path on every run, and an old index
        # makes reading them fail.
        clip = vs.core.bs.VideoSource(str(source), showprogress=False, cachemode=0)

    if upscale:
        reporter.log("info", translate("UPSCALING", height=upscale))
        clip = importlib.import_module("vs.upscale").upscale(clip, upscale)
    return clip


def kill_on_stop(stop: Event, process: subprocess.Popen) -> None:
    stop.wait()
    process.kill()
    process.wait()


def worker(
    source: Path,
    filtered: bool,
    upscale: int | None,
    ffmpeg_args: list[str],
    queue: multiprocessing.Queue,
    stop: Event,
    card: CardJob | None,
    section: range | None,
) -> None:
    # Windows sends Ctrl+C to the worker as well. We ignore it here since the main process handles
    # it and stops the worker.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    leave_efficiency_mode()
    # An upscale gets fewer threads, because a name card at 4K takes about 600 MB per thread and
    # four threads still keep well ahead of x265.
    most_threads = 4 if upscale else 8
    vs.core.num_threads = min(most_threads, max(1, multiprocessing.cpu_count() // 2))

    reporter = QueueReporter(queue)

    root = bundle_root()
    for path in (root / "vs", root):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))

    try:
        clip = build_clip(source, filtered, upscale, reporter)
        if section:
            # The card is drawn by the frame numbers of the whole video, so blank frames in front
            # give the section's frames the same numbers. The one at the end is for a card that ends
            # with the section, because bake() can't cut an empty clip. All of them are cut off
            # again below.
            blank = clip.std.BlankClip(length=1)
            clip = blank * section.start + clip + blank
        if card:
            clip = bake(clip, card)
        if section:
            clip = clip[section.start : section.stop]
    except Exception as e:
        reporter.log("warning", translate("VS_CLIP_FAILED", stem=source.stem, error=e))
        queue.put(("result", False))
        return

    cmd = [
        str(ffmpeg_path()),
        "-y",
        "-hide_banner",
        "-v", "level+info",
        "-nostats",
        "-progress", "pipe:2",
        "-f", "yuv4mpegpipe",
        "-i", "pipe:0",
        *ffmpeg_args,
    ]  # fmt: skip

    process = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    leave_efficiency_mode(process)

    # Kills ffmpeg on a cancel. After its stdin closes, it still encodes all the frames it has
    # buffered.
    threading.Thread(target=kill_on_stop, args=(stop, process), daemon=True).start()

    with (
        reporter.task("ffmpeg", total=clip.num_frames, unit="frames") as ffmpeg_task,
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        # Reads stderr on its own thread while this one feeds stdin. When the stderr pipe is full,
        # ffmpeg stops reading stdin, and this thread gets stuck too.
        stderr_future = executor.submit(parse_ffmpeg_stderr, process, ffmpeg_task, reporter)
        try:
            with process.stdin as stdin:
                clip.output(stdin, y4m=True)
        except Exception as e:
            reporter.log("error", translate("VS_PROCESSING_FAILED", error=e))
            process.kill()
            queue.put(("result", False))
            return
        stderr_future.result()

    return_code = process.wait()

    if return_code != 0:
        reporter.log("error", translate("FFMPEG_EXITED", code=return_code))
        queue.put(("result", False))
        return

    queue.put(("result", True))


def encode(
    source: Path,
    reporter: Reporter,
    ffmpeg_args: list[str],
    filtered: bool,
    upscale: int | None,
    card: CardJob | None,
    section: range | None = None,
) -> bool:
    """Encodes the video and returns whether that worked. `ffmpeg_args` contains everything after
    the Y4M input. When the source is a part cut out of the video, `section` says which of the
    video's frames it has. BestSource can keep the .ivf open after the clip is no longer used, so
    the worker runs in its own process to let the cleanup delete the file."""
    queue = multiprocessing.Queue()
    stop = multiprocessing.Event()
    process = multiprocessing.Process(
        target=worker,
        args=(source, filtered, upscale, ffmpeg_args, queue, stop, card, section),
    )
    process.start()
    result = relay_worker(reporter, queue, process, stop)
    process.join()

    if result is None:
        reporter.log("error", translate("VS_WORKER_EXITED", code=process.exitcode))
    return bool(result)
