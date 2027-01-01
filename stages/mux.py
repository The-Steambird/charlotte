import unicodedata

lazy from collections.abc import Sequence
lazy from pathlib import Path

lazy import uharfbuzz as hb

from utils.ffmpeg import run_ffmpeg
from utils.languages import AUDIO_LANGUAGES, SUBTITLES_LANGUAGES
from utils.logger import log
from utils.strings import translate


def track_code(path: Path) -> str:
    """Returns the channel number or subtitle language at the end of a track's file name."""
    return path.stem.rpartition("_")[2]


def subset_fonts(fonts: Sequence[Path], subtitle_files: list[Path], folder: Path) -> list[Path]:
    text = "".join(path.read_text(encoding="utf-8") for path in subtitle_files)
    text += unicodedata.normalize("NFKD", text)
    subset_input = hb.SubsetInput()
    subset_input.unicode_set.update(map(ord, text))
    subsets = []
    for font in fonts:
        subset = folder / font.name
        face = hb.Face(hb.Blob.from_file_path(font))
        subset.write_bytes(hb.subset(face, subset_input).blob.data)
        subsets.append(subset)
    return subsets


def mux_args(
    output_file: Path,
    codec_args: list[str],
    audio_files: list[Path],
    subtitle_files: list[Path],
    *,
    fonts: Sequence[Path],
    default_audio: str,
    default_subtitle: str,
) -> list[str]:
    """Returns the ffmpeg arguments after the video input, which the caller adds in front. Fonts are
    only attached with subtitle tracks. The format is set with `-f` since ffmpeg can't tell it from
    the `.part` name."""
    if len(audio_files) == 1:
        # Only the Video_Reunion files have a single track, which is music. zxx is the code for
        # audio without a language.
        audio = [(audio_files[0], "zxx")]
    else:
        audio = [(path, AUDIO_LANGUAGES.get(track_code(path), "und")) for path in audio_files]
    subtitles = [(path, track_code(path)) for path in subtitle_files]
    audio.sort(key=lambda track: (track[1] != default_audio, track[0].name))
    subtitles.sort(key=lambda track: (track[1] != default_subtitle, track[0].name))

    args = []
    for path, _ in audio + subtitles:
        args.extend(["-i", str(path)])
    for i in range(len(audio) + len(subtitles) + 1):
        args.extend(["-map", str(i)])

    args.extend(codec_args)

    for i, (_, lang) in enumerate(audio):
        disposition = "default" if i == 0 else "0"
        args.extend([f"-metadata:s:a:{i}", f"language={lang}"])
        args.extend([f"-disposition:a:{i}", disposition])

    for i, (_, code) in enumerate(subtitles):
        tag, _ = SUBTITLES_LANGUAGES[code]
        disposition = "default" if code == default_subtitle else "0"
        args.extend([f"-metadata:s:s:{i}", f"language={tag}"])
        args.extend([f"-disposition:s:{i}", disposition])

    attached = fonts if subtitles else []
    for i, font in enumerate(attached):
        args.extend(
            [
                "-attach",
                str(font),
                f"-metadata:s:t:{i}",
                "mimetype=application/x-truetype-font",
                f"-metadata:s:t:{i}",
                f"filename={font.name}",
            ]
        )

    # Sets the file's clock to 1 ms (1,000,000 ns). With the finer one that ffmpeg picks by default,
    # it logs a cluster warning several times per second of video.
    args.extend(["-timestamp_scale", "1000000"])
    args.extend(["-f", "matroska", str(output_file)])
    return args


def mux(
    video: Path,
    output_file: Path,
    audio_files: list[Path],
    subtitle_files: list[Path],
    *,
    fonts: Sequence[Path],
    default_audio: str,
    default_subtitle: str,
) -> None:
    output_args = mux_args(
        output_file,
        ["-c", "copy"],
        audio_files,
        subtitle_files,
        fonts=fonts,
        default_audio=default_audio,
        default_subtitle=default_subtitle,
    )

    log.info(translate("MUXING", stem=video.stem))
    run_ffmpeg(["-i", str(video), *output_args], translate("MUX_FAILED"))
