import struct

from typing import NamedTuple
lazy from pathlib import Path

from stages.encode import encode
lazy from cards.bake import CardJob
lazy from utils.reporter import Reporter


IVF_HEADER_SIZE = 32
PACKET_HEADER = struct.Struct("<IQ")


class Packet(NamedTuple):
    time: int
    data: memoryview

    @property
    def is_keyframe(self) -> bool:
        # A VP9 frame starts with 4 bits of marker and profile, and we check the two bits after
        # those. The first is set when the frame only repeats an earlier one, and the second when it
        # isn't a keyframe.
        return self.data[0] & 0b1100 == 0


def read_ivf(path: Path) -> tuple[memoryview, list[Packet]]:
    # Slicing a memoryview doesn't copy the packets.
    raw = memoryview(path.read_bytes())
    packets = []
    at = IVF_HEADER_SIZE
    while at < len(raw):
        size, time = PACKET_HEADER.unpack_from(raw, at)
        at += PACKET_HEADER.size
        packets.append(Packet(time, raw[at : at + size]))
        at += size
    return raw[:IVF_HEADER_SIZE], packets


def write_ivf(path: Path, header: memoryview, packets: list[Packet]) -> None:
    with open(path, "wb") as out:
        out.write(header)
        for packet in packets:
            out.write(PACKET_HEADER.pack(len(packet.data), packet.time))
            out.write(packet.data)


def card_section(packets: list[Packet], card_frames: range) -> range:
    """Returns the range of frames to re-encode for the card. Decoding can only start at a keyframe,
    so the range starts at the last one at or before the card's start. It ends right before the next
    keyframe after the card, or at the end of the video if there is none."""
    keyframes = [index for index, packet in enumerate(packets) if packet.is_keyframe]
    start = max(index for index in keyframes if index <= card_frames.start)
    after = (index for index in keyframes if index >= card_frames.stop)
    stop = next(after, len(packets))
    return range(start, stop)


def vp9_args(number: int, pass_log: Path) -> list[str]:
    return [
        # Hides the warning about an empty output, since the first pass writes no video.
        "-v", "level+error",
        # The color tags are set with setparams, because -colorspace would convert the Y4M input.
        "-vf", "setparams=colorspace=smpte170m:range=tv",
        "-c:v", "libvpx-vp9",
        "-crf", "16",
        "-b:v", "0",
        "-g", "60",
        "-deadline", "good",
        "-cpu-used", "1",
        "-row-mt", "1",
        "-tile-columns", "2",
        "-threads", "16",
        "-pass", str(number),
        "-passlogfile", str(pass_log),
    ]  # fmt: skip


def splice_card(video: Path, card: CardJob, reporter: Reporter, created: list[Path]) -> Path | None:
    """Returns a copy of the .ivf with the card in it, or None when the encode failed."""
    header, packets = read_ivf(video)
    section = card_section(packets, card.frames)
    cut_file = video.with_name(f"{video.stem}_cut.ivf")
    pass_log = video.with_name(f"{video.stem}_section")
    drawn_file = video.with_name(f"{video.stem}_section.y4m")
    section_file = video.with_name(f"{video.stem}_section.ivf")
    spliced_file = video.with_name(f"{video.stem}_card.ivf")
    # ffmpeg adds the number of the stream to the log's name.
    log_file = video.with_name(f"{pass_log.name}-0.log")
    created += [cut_file, log_file, drawn_file, section_file, spliced_file]

    # Cuts the section out of the video to save several seconds, because BestSource decodes a whole
    # file before it returns the first frame.
    write_ivf(cut_file, header, packets[section.start : section.stop])

    # Drawing the card is slow, so the drawn frames are stored for both passes to read.
    store = ["-c:v", "rawvideo", "-f", "yuv4mpegpipe", str(drawn_file)]
    if not encode(
        cut_file, reporter, store, filtered=False, upscale=None, card=card, section=section
    ):
        return None

    outputs = (["-f", "null", "-"], ["-f", "ivf", str(section_file)])
    for number, output in enumerate(outputs, start=1):
        args = [*vp9_args(number, pass_log), *output]
        if not encode(drawn_file, reporter, args, filtered=False, upscale=None, card=None):
            return None

    drawn_file.unlink()

    _, drawn = read_ivf(section_file)
    for index, packet in zip(section, drawn, strict=True):
        packets[index] = Packet(packets[index].time, packet.data)
    write_ivf(spliced_file, header, packets)
    return spliced_file
