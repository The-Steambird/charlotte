from itertools import pairwise
from pathlib import Path

import uharfbuzz as hb

from conftest import flag_value, input_files
from stages.mux import mux, mux_args, subset_fonts


TRACKS = {"fonts": [], "default_audio": "ja", "default_subtitle": "EN"}


def make_tracks(tmp_path):
    video = tmp_path / "Cs_Test.ivf"
    video.write_bytes(b"")
    audio = [tmp_path / f"Cs_Test_{channel}.flac" for channel in ("0", "1", "2")]
    subtitles = [tmp_path / "subs" / f"Cs_Test_{lang}.ass" for lang in ("EN", "JP")]
    return video, audio, subtitles


def test_default_audio_sorted_first_and_flagged(ffmpeg, tmp_path):
    video, audio, subs = make_tracks(tmp_path)  # channels: 0=zh, 1=en, 2=ja
    mux(video, tmp_path / "o.mkv.part", audio, subs, **TRACKS)

    inputs = input_files(ffmpeg.cmd)
    assert inputs[0].endswith("Cs_Test.ivf")
    assert inputs[1].endswith("Cs_Test_2.flac")
    assert [Path(path).name for path in inputs[2:4]] == ["Cs_Test_0.flac", "Cs_Test_1.flac"]
    assert flag_value(ffmpeg.cmd, "-metadata:s:a:0") == "language=ja"
    assert flag_value(ffmpeg.cmd, "-disposition:a:0") == "default"
    assert flag_value(ffmpeg.cmd, "-disposition:a:1") == "0"
    assert flag_value(ffmpeg.cmd, "-disposition:a:2") == "0"


def test_lone_audio_track_is_music_and_default(ffmpeg, tmp_path):
    video, audio, subs = make_tracks(tmp_path)
    mux(video, tmp_path / "o.mkv.part", audio[:1], subs, **TRACKS)

    assert flag_value(ffmpeg.cmd, "-metadata:s:a:0") == "language=zxx"
    assert flag_value(ffmpeg.cmd, "-disposition:a:0") == "default"


def test_default_subtitle_sorted_first_and_flagged(ffmpeg, tmp_path):
    video, audio, subs = make_tracks(tmp_path)
    mux(video, tmp_path / "o.mkv.part", audio, subs, **TRACKS | {"default_subtitle": "JP"})

    subtitle_inputs = [path for path in input_files(ffmpeg.cmd) if path.endswith(".ass")]
    assert subtitle_inputs[0].endswith("Cs_Test_JP.ass")
    assert flag_value(ffmpeg.cmd, "-metadata:s:s:0") == "language=ja"
    assert flag_value(ffmpeg.cmd, "-metadata:s:s:1") == "language=en"
    assert flag_value(ffmpeg.cmd, "-disposition:s:0") == "default"
    assert flag_value(ffmpeg.cmd, "-disposition:s:1") == "0"


def test_encode_tail_puts_codec_args_between_maps_and_metadata(tmp_path):
    """These arguments come after the encode's video input, so they start with the audio and
    subtitle files. ffmpeg applies options to the file after them, which is why the codec options
    follow the last -i. The format is given because ffmpeg can't tell it from the .part name."""
    _, audio, subs = make_tracks(tmp_path)
    output = tmp_path / "Cs_Test.mkv.part"
    args = mux_args(output, ["-c:v", "libx265", "-c:a", "copy"], audio, subs, **TRACKS)

    codec = args.index("-c:v")
    last_input = max(index for index, arg in enumerate(args) if arg == "-i")
    assert args[0] == "-i"
    assert last_input < codec
    assert args.index("-map") < codec < args.index("-metadata:s:a:0")
    assert args[-3:] == ["-f", "matroska", str(output)]


def test_fonts_only_ride_with_subtitle_tracks(tmp_path):
    """The fonts are only needed for the .ass tracks. A hard-subbed video and a cutscene without
    subtitles have none, so no fonts are attached."""
    fonts = [tmp_path / "ja-jp.ttf", tmp_path / "zh-cn.ttf"]
    _, audio, subs = make_tracks(tmp_path)
    tracks = TRACKS | {"fonts": fonts}
    assert "-attach" in mux_args(tmp_path / "o.mkv", [], audio, subs, **tracks)
    assert "-attach" not in mux_args(tmp_path / "o.mkv", [], audio, [], **tracks)


def test_font_subset_keeps_what_harfbuzz_splits_thai_into(tmp_path):
    """The game fonts have no shaping tables for Thai, so HarfBuzz splits ำ into ํ and า. The subset
    has to contain all three. The test uses Tahoma because it ships with Windows and has them."""
    subtitle = tmp_path / "Cs_Test_TH.ass"
    subtitle.write_text("ำ", encoding="utf-8")
    folder = tmp_path / "subs"
    folder.mkdir()

    [subset] = subset_fonts([Path("C:/Windows/Fonts/tahoma.ttf")], [subtitle], folder)

    assert set(hb.Face(subset.read_bytes()).unicodes) == {ord("ำ"), ord("ํ"), ord("า")}


def test_all_streams_mapped(ffmpeg, tmp_path):
    video, audio, subs = make_tracks(tmp_path)  # 1 video + 3 audio + 2 subtitles
    mux(video, tmp_path / "o.mkv.part", audio, subs, **TRACKS)
    maps = [value for flag, value in pairwise(ffmpeg.cmd) if flag == "-map"]
    assert maps == ["0", "1", "2", "3", "4", "5"]


def test_nostdin_ahead_of_the_first_input(ffmpeg, tmp_path):
    """With --json, ffmpeg inherits the pipe that the GUI sends its commands through. -nostdin stops
    ffmpeg from reading them as keyboard input."""
    video, audio, subs = make_tracks(tmp_path)
    mux(video, tmp_path / "o.mkv.part", audio, subs, **TRACKS)
    assert ffmpeg.cmd.index("-nostdin") < ffmpeg.cmd.index("-i")
