import random
import struct

import pytest

from Crypto.Cipher import AES

from conftest import chunk, video_header
from resources.keys import DecryptionKey
from stages.usm import MASK_START, MIN_MASKED, USM, decrypt_stream, video_nonce
from utils.errors import CharlotteError


def make_usm(tmp_path, chunks: bytes) -> USM:
    usm_file = tmp_path / "Cs_Test.usm"
    usm_file.write_bytes(chunks)
    return USM(usm_file, DecryptionKey(0), None)


def mask_video_reference(usm: USM, data: bytearray) -> None:
    """A direct port of MaskVideo from GICutscenes' USM.cs. We compare decrypt_video with the
    original since an older version of our own port could contain the same mistake."""
    offset = MASK_START
    size = len(data) - offset
    if size < MIN_MASKED:
        return

    mask = bytearray(usm.video_mask2)
    for i in range(0x100, size):
        data[i + offset] ^= mask[i & 0x1F]
        mask[i & 0x1F] = data[i + offset] ^ usm.video_mask2[i & 0x1F]

    mask = bytearray(usm.video_mask1)
    for i in range(0x100):
        mask[i & 0x1F] ^= data[0x100 + i + offset]
        data[i + offset] ^= mask[i & 0x1F]


# The sizes start at the threshold, and most leave a partial block at the end. The mask of that
# block depends on whether the number of whole blocks before it is even or odd, so there are sizes
# for both.
THRESHOLD = MASK_START + MIN_MASKED


@pytest.mark.parametrize(
    "size",
    [THRESHOLD, THRESHOLD + 1, THRESHOLD + 0x1F, THRESHOLD + 0x20, THRESHOLD + 0x21, 0x4321],
)
def test_decrypt_video_matches_the_reference_chain(tmp_path, size):
    rng = random.Random(size)
    payload = bytes(rng.randrange(256) for _ in range(size))
    usm = USM(tmp_path / "Cs_Test.usm", DecryptionKey(0x77665544332211), None)

    blocks, reference = bytearray(payload), bytearray(payload)
    usm.decrypt_video(blocks)
    mask_video_reference(usm, reference)

    assert blocks != payload  # the next line would also pass if both had changed nothing
    assert blocks == reference


def test_decrypt_stream_counts_from_the_chunk_iv():
    """The counter blocks are written out here and encrypted with AES-ECB to check the layout of the
    IV independently of decrypt_stream."""
    key = bytes(range(16))
    data = bytearray(MASK_START + 0x20)

    decrypt_stream(data, key, nonce=0x0102030405060708, frame_time=0x0A0B0C0D)

    ecb = AES.new(key, AES.MODE_ECB)
    iv = bytes.fromhex("0102030405060708 0a0b0c0d 00000000")
    assert data[:MASK_START] == bytes(MASK_START)
    assert data[MASK_START:] == ecb.encrypt(iv) + ecb.encrypt(iv[:-1] + b"\x01")


@pytest.mark.parametrize(
    "chunks, nonce",
    [
        (video_header(nonce=0x3CEFE9EAB8C72E7A) + chunk(b"@SFV", b"video"), 0x3CEFE9EAB8C72E7A),
        (video_header() + chunk(b"@SFV", b"video"), None),
    ],
)
def test_video_nonce_comes_from_the_leading_video_header(tmp_path, chunks, nonce):
    usm_file = tmp_path / "Cs_Test.usm"
    usm_file.write_bytes(chunks)
    assert video_nonce(usm_file) == nonce


def test_demux_extracts_streams(tmp_path, out_dir, reporter):
    # The video chunk is below the masking threshold and comes out untouched.
    data = (
        chunk(b"@SFV", b"video")
        + chunk(b"@SFA", b"audio0", channel=0)
        + chunk(b"@SFA", b"audio1", channel=1)
    )
    created = []
    video, audio = make_usm(tmp_path, data).demux(out_dir, reporter, created)

    assert video == out_dir / "Cs_Test.ivf"
    assert video.read_bytes() == b"video"
    assert (out_dir / "Cs_Test_0.hca").read_bytes() == b"audio0"
    assert (out_dir / "Cs_Test_1.hca").read_bytes() == b"audio1"
    assert [path.name for path in audio] == ["Cs_Test_0.hca", "Cs_Test_1.hca"]
    assert [path.name for path in created] == ["Cs_Test.ivf", "Cs_Test_0.hca", "Cs_Test_1.hca"]


def test_metadata_chunks_skipped(tmp_path, out_dir, reporter):
    data = chunk(b"@SFV", b"meta", data_type=1) + chunk(b"@SFV", b"video")
    make_usm(tmp_path, data).demux(out_dir, reporter, [])
    assert (out_dir / "Cs_Test.ivf").read_bytes() == b"video"


def test_only_unknown_signatures_warn_and_only_once(tmp_path, out_dir, reporter, caplog):
    data = (
        chunk(b"CRID", b"header")
        + chunk(b"@CUE", b"cue")
        + chunk(b"@ALP", b"alpha")
        + chunk(b"@XXX", b"a")
        + chunk(b"@XXX", b"b")
        + chunk(b"@SFV", b"video")
    )
    created = []
    _, audio = make_usm(tmp_path, data).demux(out_dir, reporter, created)

    warnings = [record for record in caplog.records if "Unknown signature" in record.message]
    assert len(warnings) == 1
    assert audio == []
    assert [path.name for path in created] == ["Cs_Test.ivf"]


def bare_header(data_size: int, data_offset: int) -> bytes:
    return struct.pack(">4sIxBHB2xB16x", b"@SFA", data_size, data_offset, 0, 0, 0)


# .claude/rules/decryption.md explains under read_chunks() why most of these chunks are rejected.
@pytest.mark.parametrize(
    "data, match",
    [
        (bare_header(4, 0x18), "Corrupt USM chunk"),
        (bare_header(0, 0), "Corrupt USM chunk"),
        (chunk(b"@SFV", b"video") + chunk(b"@SFA", b"audio")[:-2], "Truncated USM chunk"),
        (bare_header(0xFFFFFFFF, 0x18), "Truncated USM chunk"),
    ],
    ids=["size-below-offset", "offset-inside-header", "cut-off-payload", "4gb-declared"],
)
def test_broken_chunk_rejected(tmp_path, out_dir, reporter, data, match):
    with pytest.raises(CharlotteError, match=match):
        make_usm(tmp_path, data).demux(out_dir, reporter, [])
