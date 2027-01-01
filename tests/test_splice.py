import subprocess

lazy from pathlib import Path

import numpy as np
import pytest
import vapoursynth as vs

from cards.bake import CardJob
from conftest import require_encoders
from stages import splice
from stages.splice import Packet, card_section, splice_card
from utils.ffmpeg import ffmpeg_path


KEYFRAME = Packet(0, b"\x82")
INTER = Packet(0, b"\x86")
REPEATED = Packet(0, b"\x88")


def run_on_grays(grays: list[int], args: list[str]) -> None:
    frames = b"".join(b"FRAME\n" + bytes([gray]) * (64 * 64 * 3 // 2) for gray in grays)
    subprocess.run(
        [str(ffmpeg_path()), "-y", "-v", "error", "-f", "yuv4mpegpipe", "-i", "pipe:0", *args],
        input=b"YUV4MPEG2 W64 H64 F30:1 Ip A1:1 C420mpeg2\n" + frames,
        check=True,
    )


def shown_grays(video: Path) -> list[int]:
    clip = vs.core.bs.VideoSource(str(video), showprogress=False, cachemode=0)
    return [round(float(np.asarray(frame[0]).mean())) for frame in clip.frames(close=True)]


@pytest.mark.parametrize(
    "card_frames, expected",
    [
        (range(5, 7), range(4, 8)),
        (range(4, 8), range(4, 8)),
        (range(3, 5), range(8)),
        (range(9, 11), range(8, 12)),
    ],
    ids=["inside", "on-the-keyframes", "over-a-keyframe", "to-the-end"],
)
def test_section_runs_between_the_keyframes_around_the_card(card_frames, expected):
    packets = [KEYFRAME, INTER, REPEATED, INTER] * 3
    assert card_section(packets, card_frames) == expected


def test_only_the_section_is_replaced(tmp_path, reporter, monkeypatch):
    """The spliced video has to decode across both joins, and the frames outside the section have to
    stay the same."""
    require_encoders("libvpx-vp9")
    video = tmp_path / "Cs_A.ivf"
    before = [60 + index // 2 for index in range(180)]
    run_on_grays(before, ["-c:v", "libvpx-vp9", "-crf", "16", "-g", "60", "-f", "ivf", str(video)])

    def encode(source, reporter, ffmpeg_args, *, section=None, **kwargs):
        """When there is a section, this stores a gray frame for each of its frames as the drawn
        card. The calls without one are the two VP9 passes, which run on those frames."""
        if section:
            run_on_grays([200] * len(section), ffmpeg_args)
        else:
            command = [str(ffmpeg_path()), "-y", "-v", "error", "-i", str(source), *ffmpeg_args]
            subprocess.run(command, check=True)
        return True

    monkeypatch.setattr(splice, "encode", encode)
    card = CardJob("Cs_A", "EN", tmp_path, tmp_path, frames=range(70, 80))
    created = []

    spliced = splice_card(video, card, reporter, created)

    original = shown_grays(video)
    assert original == pytest.approx(before, abs=2)
    shown = shown_grays(spliced)
    assert shown[:60] == original[:60]
    assert shown[60:120] == pytest.approx([200] * 60, abs=2)
    assert shown[120:] == original[120:]
    assert set(tmp_path.iterdir()) <= {video, *created}
