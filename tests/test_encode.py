import io
import os
import subprocess

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import vapoursynth as vs

import stages.encode

from conftest import flag_value, require_filters
from stages.ass import ASS
from stages.encode import (
    DEFAULT_CRF,
    DEFAULT_PRESET,
    X265_COLOR_TAGS,
    encode,
    encode_args,
    parse_ffmpeg_stderr,
    subtitle_filter,
)
from utils.ffmpeg import ffmpeg_path, filter_escape
from vs.upscale import upscale


# --- upscale ---


@pytest.mark.parametrize(
    "source, color", [(vs.YUV420P8, [120, 90, 200]), (vs.YUV420P10, [480, 360, 800])]
)
def test_upscale_keeps_the_colors(source, color):
    """The source is 8-bit without the filter and 10-bit with it. A wrong range or matrix on the
    way through the model would shift all of the video."""
    clip = vs.core.std.BlankClip(format=source, width=64, height=32, length=1, color=color)
    try:
        upscaled = upscale(clip, 48)
    except vs.Error as e:
        if "ExecutionProvider_DML" in str(e):
            pytest.skip("no GPU with DirectX 12")
        raise
    frame = upscaled.get_frame(0)
    assert (frame.width, frame.height, frame.format.id) == (96, 48, vs.YUV420P10)
    middles = [np.asarray(frame[plane])[12, 24] for plane in range(3)]
    assert middles == pytest.approx([480, 360, 800], abs=1)


# --- encode_args ---


@pytest.mark.parametrize(
    "preset, slow", [("ultrafast", False), ("medium", False), ("slow", True), ("placebo", True)]
)
def test_effort_knobs_ride_only_with_the_slow_presets(preset, slow):
    effort = {"bframes=8", "rd=4", "b-intra=1"}
    expected = effort if slow else set()
    cmd = encode_args(DEFAULT_CRF, preset)
    params = set(flag_value(cmd, "-x265-params").split(":"))
    assert "psy-rd=2.0" in params
    assert params & effort == expected


@pytest.mark.parametrize(
    "given, expected",
    [("rd=6", f"rd=6:{X265_COLOR_TAGS}"), ("", X265_COLOR_TAGS)],
    ids=["replaces-the-tuning", "empty-means-the-bare-preset"],
)
def test_given_params_replace_the_tuning_ahead_of_color_tags(given, expected):
    cmd = encode_args(DEFAULT_CRF, DEFAULT_PRESET, given)
    assert flag_value(cmd, "-x265-params") == expected


def test_color_tags_go_through_x265_only():
    """-colorspace on an untagged Y4M input makes ffmpeg convert, not tag."""
    cmd = encode_args(DEFAULT_CRF, DEFAULT_PRESET)
    assert flag_value(cmd, "-x265-params").endswith(X265_COLOR_TAGS)
    assert {"-colorspace", "-color_primaries", "-color_trc"}.isdisjoint(cmd)


# --- ffmpeg output ---


def test_frame_count_moves_the_bar_and_other_lines_keep_their_level(reporter):
    stderr = (
        b"frame=12\n"
        b"fps=30.0\n"
        b"progress=continue\n"
        b"\n"
        b"x265 [warning]: frame size limited\n"
        b"x265 [error]: out of memory\n"
        b"[libx265 @ 000001] [warning] Unknown option: bogus.\n"
        b"[info] Stream mapping:\n"
        b"[matroska @ 000001] Starting new cluster\n"
    )
    process = SimpleNamespace(stderr=io.BytesIO(stderr))

    with reporter.task("ffmpeg", 100, unit="frames") as task:
        parse_ffmpeg_stderr(process, task, reporter)

    assert reporter.progress == [("ffmpeg", 12)]
    assert reporter.logs == [
        ("warning", "x265 [warning]: frame size limited"),
        ("error", "x265 [error]: out of memory"),
        ("warning", "[libx265 @ 000001] Unknown option: bogus."),
        ("info", "Stream mapping:"),
        ("info", "[matroska @ 000001] Starting new cluster"),
    ]


# --- the worker's result ---


def crash_after_the_encode(source, filtered, upscale, ffmpeg_args, queue, *args):
    queue.put(("result", True))
    queue.close()
    queue.join_thread()
    os._exit(3)


def crash_during_the_encode(*args):
    os._exit(3)


@pytest.mark.parametrize(
    "worker, encoded, logs",
    [
        (crash_after_the_encode, True, []),
        (crash_during_the_encode, False, [("error", "VapourSynth worker exited with code 3")]),
    ],
)
def test_only_a_crash_before_the_result_fails_the_encode(
    reporter, monkeypatch, worker, encoded, logs
):
    """The video is finished once the worker reports it, and a GPU driver that crashes while the
    process exits must not cost hours of encoding."""
    monkeypatch.setattr(stages.encode, "worker", worker)
    source = Path("Cs_A.ivf")
    assert encode(source, reporter, [], filtered=False, upscale=None, card=None) is encoded
    assert reporter.logs == logs


# --- hard-sub ---


def test_subtitle_filter_names_the_font_directory_only_when_fonts_exist():
    font = Path("C:/font/ja-jp.ttf")
    graph = subtitle_filter(Path("C:/subs/Cs_A_EN.ass"), [font])
    assert graph.startswith("ass=filename=")
    assert graph.endswith(f":fontsdir={filter_escape(str(font.parent))}")
    assert "fontsdir" not in subtitle_filter(Path("C:/subs/Cs_A_EN.ass"), [])


def test_filter_escape_doubles_backslashes_twice():
    assert filter_escape(r"C:\out\Cs_A'1\subs.ass") == r"C\\:\\\\out\\\\Cs_A\\\'1\\\\subs.ass"
    assert filter_escape("a,b;c[d]") == r"a\,b\;c\[d\]"


def test_subtitle_rendered_at_frame_size_only_during_its_cue(tmp_path):
    """libass has to scale the .ass PlayRes 512x288 to the frame, and an unscaled render on
    1080p would be about 7 px tall near row 271. The subtitle sits under a directory named
    with every character `filter_escape` has to protect, because only ffmpeg's own parser
    can prove the escaping right."""
    require_filters("ass")

    sub_dir = tmp_path / "a' , [b];c"
    sub_dir.mkdir()
    srt = sub_dir / "Cs_A_EN.srt"
    srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
    ass = ASS(srt, "EN")
    ass.parse_srt()
    subtitle = ass.convert_to_ass(sub_dir)

    width, height, frames = 1920, 1080, 4
    frame = bytes(width * height * 3 // 2)
    y4m = b"YUV4MPEG2 W1920 H1080 F1:1 Ip A1:1 C420mpeg2\n" + (b"FRAME\n" + frame) * frames
    raw = tmp_path / "out.yuv"
    result = subprocess.run(
        [
            str(ffmpeg_path()),
            "-hide_banner", "-v", "error",
            "-f", "yuv4mpegpipe", "-i", "pipe:0",
            "-vf", subtitle_filter(subtitle, []),
            "-pix_fmt", "yuv420p", "-f", "rawvideo", str(raw),
        ],
        input=y4m,
        capture_output=True,
        check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr.decode(errors="replace")

    planes = np.fromfile(raw, dtype=np.uint8).reshape(frames, height * 3 // 2, width)
    luma = planes[1, :height]
    lit_rows = np.flatnonzero(luma.max(axis=1) > 128)
    assert lit_rows.min() > 900
    assert lit_rows.max() - lit_rows.min() > 20
    assert planes[3, :height].max() == 0
