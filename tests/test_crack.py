import random

import numpy as np
import pytest

from conftest import chunk, video_header
from resources.keys import DecryptionKey
from stages.crack import (
    STAGES,
    Recovery,
    Sample,
    Stats,
    collect,
    crack_key,
    evaluate,
    expand_0,
    expand_1_2,
    expand_3,
    expand_4,
    expand_5,
    expand_6,
    key_from_mask,
)
from stages.usm import BLOCK, CIPHER_START, MASK_START, MIN_MASKED, USM, is_masked


KEY = 0x77665544332211


def random_keys(count: int) -> list[int]:
    rng = random.Random(0)
    return [rng.getrandbits(56) for _ in range(count)]


def video_plaintext(rng, blocks: int) -> bytes:
    """Random bytes with extra 00,00 and FF,FF pairs, like in compressed VP9. The solver finds the
    mask by these bytes."""
    data = bytearray(rng.randrange(256) for _ in range(blocks * BLOCK))
    for _ in range(len(data) // 40):
        i = rng.randrange(len(data) - 1)
        data[i] = data[i + 1] = 0x00 if rng.random() < 0.7 else 0xFF
    return bytes(data)


def encrypt(plain: bytes, key: int) -> bytes:
    """Encrypts a payload's body, which is the inverse of what USM.decrypt_video does to the blocks
    past CIPHER_START. The mask starts as video_mask2 and changes after every block to that block's
    plaintext ^ video_mask2."""
    mask2 = bytes(b ^ 0xFF for b in USM.build_mask(key))
    payload = bytearray(CIPHER_START)  # the head is masked separately and stays blank here
    m = mask2
    for i in range(0, len(plain), BLOCK):
        block = plain[i : i + BLOCK]
        payload += bytes(b ^ k for b, k in zip(block, m, strict=True))
        m = bytes(b ^ k for b, k in zip(block, mask2, strict=True))
    return bytes(payload)


def video_chunk(rng) -> bytes:
    return chunk(b"@SFV", b"DKIF" + encrypt(video_plaintext(rng, 900), KEY)[4:])


def test_stages_cover_every_mask_entry_exactly_once():
    """An entry that no stage lists is left out of the scoring."""
    covered = [*stage.entries for stage in STAGES]
    assert sorted(covered) == list(range(BLOCK))


def test_pair_schedule_covers_every_adjacent_pair_exactly_once():
    scored = [*stage.pairs for stage in STAGES]
    assert sorted(scored) == list(range(BLOCK - 1))


@pytest.mark.parametrize("key", random_keys(12))
def test_expansions_reproduce_build_mask(key):
    truth = USM.build_mask(key)
    # The value that each expansion gets from its stage, taken from the real mask.
    seeds = {
        expand_1_2: (truth[0x01] << 8) | truth[0x02],
        expand_0: truth[0x00],
        expand_3: truth[0x03],
        expand_4: truth[0x04],
        expand_5: truth[0x05],
        expand_6: truth[0x06],
    }

    mask = np.zeros((BLOCK, 1), dtype=np.int32)
    for stage in STAGES:
        stage.expand(mask, np.array([seeds[stage.expand]], dtype=np.int32))

    assert bytes(mask[:, 0].tolist()) == truth


@pytest.mark.parametrize("key", random_keys(12))
def test_key_from_mask_inverts_build_mask(key):
    assert key_from_mask(list(USM.build_mask(key))) == DecryptionKey(key)


def test_crack_key_recovers_from_a_usm(tmp_path, reporter):
    rng = random.Random(3)
    usm_file = tmp_path / "Cs_Test.usm"
    usm_file.write_bytes(video_header() + b"".join(video_chunk(rng) for _ in range(8)))

    assert crack_key(usm_file, reporter) == Recovery(DecryptionKey(KEY), "")


def test_crack_key_declines_the_stream_cipher(tmp_path, reporter):
    usm_file = tmp_path / "Cs_Test.usm"
    usm_file.write_bytes(video_header(nonce=1) + chunk(b"@SFV", b"DKIF"))

    recovery = crack_key(usm_file, reporter)

    assert recovery.key is None
    assert "cannot be cracked" in recovery.reason


def test_crack_key_declines_too_little_video(tmp_path, reporter):
    payload = b"DKIF" + bytes(MASK_START + MIN_MASKED)
    usm_file = tmp_path / "Cs_Test.usm"
    usm_file.write_bytes(video_header() + b"".join(chunk(b"@SFV", payload) for _ in range(4)))

    recovery = crack_key(usm_file, reporter)

    assert recovery.key is None
    assert "bytes of encrypted video" in recovery.reason


def test_repeated_payloads_are_dealt_once(tmp_path, reporter):
    """A repeated payload counts once toward MIN_SAMPLE_BYTES and goes into one pool. The two pools
    confirm each other's result, so they can't have payloads in common."""
    payload = b"DKIF" + bytes(CIPHER_START + 100 * BLOCK - 4)
    usm_file = tmp_path / "Cs_Test.usm"
    usm_file.write_bytes(b"".join(chunk(b"@SFV", payload) for _ in range(5)))

    sample = collect(usm_file, reporter)

    assert sample.used == 100 * BLOCK
    assert (sample.left.blocks, sample.right.blocks) == (100, 0)


def test_crack_key_declines_a_repeated_payload(tmp_path, reporter):
    """One copy of this frame is long enough to reach MIN_SAMPLE_BYTES. The file is declined because
    that copy goes into the first pool and leaves nothing in the second to confirm the key
    against."""
    payload = b"DKIF" + bytes(CIPHER_START + 3200 * BLOCK - 4)
    usm_file = tmp_path / "Cs_Test.usm"
    usm_file.write_bytes(video_header() + b"".join(chunk(b"@SFV", payload) for _ in range(4)))

    recovery = crack_key(usm_file, reporter)

    assert recovery.key is None
    assert "only one distinct frame" in recovery.reason


def test_split_half_rejects_disagreeing_noise():
    """Pure noise has no extra 00,00 and FF,FF pairs, so each half solves to a different mask and no
    key is accepted."""
    rng = random.Random(11)
    left, right = Stats(), Stats()
    for i in range(30):
        body = bytes(rng.randrange(256) for _ in range(BLOCK * 60))
        pool = left if i % 2 == 0 else right
        pool.add(bytes(CIPHER_START) + body)

    used = (left.blocks + right.blocks) * BLOCK
    mask, reason = evaluate(Sample(left, right, True, used))

    assert mask is None
    assert "two halves" in reason


def test_is_masked_matches_decrypt_video(tmp_path):
    """collect() samples the payloads that is_masked accepts, and they have to be the ones that
    decrypt_video decrypts."""
    usm = USM(tmp_path / "Cs_Test.usm", DecryptionKey(0x07060504030201), None)
    threshold = MASK_START + MIN_MASKED

    for size in (threshold - 1, threshold, threshold + BLOCK):
        data = bytearray(size)
        usm.decrypt_video(data)
        changed = any(data)
        assert changed == is_masked(size), f"size {size:#x}"
