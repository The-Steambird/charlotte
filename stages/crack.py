"""Recovers a USM decryption key from the file's own video stream.

We search for video_mask1, the 32-byte mask that USM.build_mask makes from 7 bytes of the key. In
the running XOR of the encrypted blocks, each even block is its plaintext XOR video_mask2, which is
video_mask1 with all bits flipped (see USM.decrypt_video). Compressed VP9 has many 00 00 and FF FF
byte pairs, and in the even blocks they show up as two neighboring bytes of one of the masks. We
count these to rank the candidates. A beam search fixes two of the 7 key bytes in its first stage
and one in each stage after that.

The IVF frame lengths are not masked, so the decrypted stream parses under any key. To confirm a
key, we solve two halves of a sample of the video that have no payload in common, and both have to
give the same 56 bits.
"""

from contextlib import closing
from typing import NamedTuple
lazy from collections.abc import Callable
lazy from pathlib import Path

lazy import numpy as np

from resources.keys import DecryptionKey
from stages.usm import BLOCK, CIPHER_START, is_masked, read_chunks, video_nonce
from utils.logger import SENT_AS_EVENT, log
from utils.strings import translate
lazy from utils.reporter import Reporter


# Covers both halves of the sample together.
SAMPLE_BYTES = 10_000_000
MIN_SAMPLE_BYTES = 100_000
BEAM = 50
# The first stage tries two key bytes at once. Its three byte pairs can't rank the 65,536 candidates
# reliably, so we keep more candidates than in the later stages.
WIDE_BEAM = 300
BIGRAM_WEIGHT = 25
BIGRAM_MIN_HITS = 100
# Limits the ratio of 00 00 to FF FF pairs to keep some weight on both kinds when a file has very
# few of one.
BIGRAM_RATIO = (1.0, 5.0)
BIGRAM_FALLBACK = (10, 4)


# These fill in the mask with the same formulas as `USM.build_mask`, but for many candidates at
# once. Each column of `m` is one candidate's mask, and `value` holds the mask byte that each
# candidate tries, or two of them in `expand_1_2`. A change to `build_mask` has to be made here too.
def expand_0(m: np.ndarray, value: np.ndarray) -> None:
    m[0x00] = value
    m[0x07] = m[0x00] ^ 0xFF
    m[0x09] = (m[0x01] - m[0x07]) & 0xFF
    m[0x0C] = (m[0x0B] + m[0x09]) & 0xFF
    m[0x11] = m[0x10] ^ m[0x07]


def expand_1_2(m: np.ndarray, value: np.ndarray) -> None:
    m[0x01] = value >> 8
    m[0x02] = value & 0xFF
    m[0x08] = (m[0x02] + m[0x01]) & 0xFF
    m[0x0A] = m[0x02] ^ 0xFF
    m[0x0B] = m[0x01] ^ 0xFF
    m[0x0F] = (m[0x0A] - m[0x0B]) & 0xFF
    m[0x10] = (m[0x08] - m[0x0F]) & 0xFF
    m[0x12] = m[0x0F] ^ 0xFF


def expand_3(m: np.ndarray, value: np.ndarray) -> None:
    m[0x03] = value
    m[0x0D] = (m[0x08] - m[0x03]) & 0xFF
    m[0x0E] = m[0x0D] ^ 0xFF
    m[0x13] = m[0x03] ^ 0x10
    m[0x17] = (m[0x13] - m[0x0F]) & 0xFF
    m[0x19] = (0x21 - m[0x13]) & 0xFF
    m[0x1C] = (m[0x17] + 0x44) & 0xFF


def expand_4(m: np.ndarray, value: np.ndarray) -> None:
    m[0x04] = value
    m[0x14] = (m[0x04] - 0x32) & 0xFF
    m[0x1A] = m[0x14] ^ m[0x17]
    m[0x1D] = (m[0x03] + m[0x04]) & 0xFF
    m[0x1F] = m[0x1D] ^ m[0x13]


def expand_5(m: np.ndarray, value: np.ndarray) -> None:
    m[0x05] = value
    m[0x15] = (m[0x05] + 0xED) & 0xFF
    m[0x18] = (m[0x15] + m[0x07]) & 0xFF
    m[0x1E] = (m[0x05] - m[0x16]) & 0xFF


def expand_6(m: np.ndarray, value: np.ndarray) -> None:
    m[0x06] = value
    m[0x16] = m[0x06] ^ 0xF3
    m[0x1B] = (m[0x16] + m[0x16]) & 0xFF


class Stage(NamedTuple):
    # The argument types are left out because a NamedTuple evaluates its annotations, and
    # np.ndarray here would load numpy on every start.
    expand: Callable[..., None]
    span: int
    beam: int
    entries: tuple[int, ...]
    pairs: tuple[int, ...]


def plan_stages() -> list[Stage]:
    """Orders the expansions so that each one only reads mask bytes that are already known. For
    example, `expand_6` comes before `expand_5` because it fills in m[0x16], which `expand_5`
    reads. Each pair of neighboring bytes is scored in the first stage where both are known."""
    order = [
        (expand_1_2, 0x10000, WIDE_BEAM, (0x01, 0x02, 0x08, 0x0A, 0x0B, 0x0F, 0x10, 0x12)),
        (expand_0, 0x100, BEAM, (0x00, 0x07, 0x09, 0x0C, 0x11)),
        (expand_3, 0x100, BEAM, (0x03, 0x0D, 0x0E, 0x13, 0x17, 0x19, 0x1C)),
        (expand_4, 0x100, BEAM, (0x04, 0x14, 0x1A, 0x1D, 0x1F)),
        (expand_6, 0x100, BEAM, (0x06, 0x16, 0x1B)),
        (expand_5, 0x100, BEAM, (0x05, 0x15, 0x18, 0x1E)),
    ]

    known: set[int] = set()
    scored: set[int] = set()
    stages = []
    for expand, span, beam, entries in order:
        known.update(entries)
        scorable = [j for j in range(BLOCK - 1) if j in known and j + 1 in known]
        pairs = tuple(j for j in scorable if j not in scored)
        scored.update(pairs)
        stages.append(Stage(expand, span, beam, entries, pairs))
    return stages


STAGES = plan_stages()


class Stats:
    def __init__(self):
        self.evens: list[np.ndarray] = []
        self.zero_pairs = 0
        self.ff_pairs = 0
        self.blocks = 0

    def add(self, payload: bytes) -> int:
        rows = (len(payload) - CIPHER_START) // BLOCK
        body = np.frombuffer(payload, dtype=np.uint8, count=rows * BLOCK, offset=CIPHER_START)
        running = np.bitwise_xor.accumulate(body.reshape(rows, BLOCK), axis=0)
        # Stores the even blocks so that tables() can count them all at once. Each bincount first
        # zeroes a table with 65,536 entries, which takes most of the time for a single payload.
        self.evens.append(running[0::2])

        # The odd blocks of the running XOR are already plaintext. Their 00 00 and FF FF pairs are
        # counted to weight the pair scores in tables().
        odd = running[1::2]
        left, right = odd[:, :-1], odd[:, 1:]
        self.zero_pairs += int(np.count_nonzero((left == 0) & (right == 0)))
        self.ff_pairs += int(np.count_nonzero((left == 0xFF) & (right == 0xFF)))

        self.blocks += rows
        return rows * BLOCK

    def tables(self) -> tuple[np.ndarray, np.ndarray]:
        """Returns two score tables for video_mask1, one for the values of each byte and one for the
        values of each pair of neighboring bytes. In the even blocks of the running XOR, a plaintext
        FF shows up as the mask byte itself and a plaintext 00 as its complement, so we add up the
        counts of a value and its complement. For the pairs, the two counts are weighted by the
        ratio of 00 00 to FF FF pairs in the odd blocks."""
        even = np.concatenate(self.evens)
        pairs = (even[:, :-1].astype(np.int32) << 8) | even[:, 1:]
        unigram = np.stack([np.bincount(even[:, j], minlength=256) for j in range(BLOCK)])
        bigram = np.stack([np.bincount(pairs[:, j], minlength=65536) for j in range(BLOCK - 1)])

        byte_flip = np.arange(256) ^ 0xFF
        pair_flip = np.arange(65536) ^ 0xFFFF
        unigram = unigram + unigram[:, byte_flip]

        if self.zero_pairs + self.ff_pairs < BIGRAM_MIN_HITS:
            zero_weight, ff_weight = BIGRAM_FALLBACK
        else:
            low, high = BIGRAM_RATIO
            ratio = self.zero_pairs / max(self.ff_pairs, 1)
            ratio = min(max(ratio, low), high)
            zero_weight = round(BIGRAM_WEIGHT * ratio / (1.0 + ratio))
            ff_weight = BIGRAM_WEIGHT - zero_weight

        bigram = ff_weight * bigram + zero_weight * bigram[:, pair_flip]
        return unigram, bigram


def solve(unigram: np.ndarray, bigram: np.ndarray) -> list[int]:
    masks = np.zeros((BLOCK, 1), dtype=np.int32)
    scores = np.zeros(1, dtype=np.int64)

    for stage in STAGES:
        candidates = np.repeat(masks, stage.span, axis=1)
        values = np.tile(np.arange(stage.span, dtype=np.int32), masks.shape[1])
        stage.expand(candidates, values)

        total = np.repeat(scores, stage.span)
        for j in stage.entries:
            total += unigram[j][candidates[j]]
        for j in stage.pairs:
            total += bigram[j][(candidates[j] << 8) | candidates[j + 1]]

        width = min(stage.beam, total.size)
        keep = np.argpartition(-total, width - 1)[:width]
        masks, scores = candidates[:, keep], total[keep]

    return masks[:, int(np.argmax(scores))].tolist()


def key_from_mask(mask: list[int]) -> DecryptionKey:
    """Inverts `USM.build_mask` to get the 7 key bytes that the mask is made from. A real key has no
    more than these 56 bits (see `KEY_MASK`)."""
    key_bytes = [
        mask[0x00],
        mask[0x01],
        mask[0x02],
        (mask[0x03] + 0x34) & 0xFF,
        (mask[0x04] - 0xF9) & 0xFF,
        mask[0x05] ^ 0x13,
        (mask[0x06] - 0x61) & 0xFF,
    ]
    return DecryptionKey(int.from_bytes(bytes(key_bytes), "little"))


class Sample(NamedTuple):
    left: Stats
    right: Stats
    ivf: bool
    used: int


class Recovery(NamedTuple):
    key: DecryptionKey | None
    reason: str


def decline(usm_file: Path, reason: str) -> Recovery:
    log.warning(translate("CRACK_DECLINED", name=usm_file.name, reason=reason), extra=SENT_AS_EVENT)
    return Recovery(None, reason)


def collect(usm_file: Path, reporter: Reporter) -> Sample:
    pools = (Stats(), Stats())
    seen: set[int] = set()  # payload digests, used to add a repeated frame only once
    ivf: bool | None = None
    pool = 0
    used = 0
    file_size = usm_file.stat().st_size

    # closing() closes the file when the loop ends before reading all of it.
    with (
        reporter.task("crack", total=file_size, unit="B") as task,
        closing(read_chunks(usm_file)) as chunks,
    ):
        for count, (header, payload) in enumerate(chunks, start=1):
            task.advance(header.size)
            if count % 100 == 0:
                reporter.checkpoint()

            if header.signature != b"@SFV" or not header.is_data:
                continue
            if ivf is None:
                ivf = payload.startswith(b"DKIF")
            if not is_masked(len(payload)):
                continue
            digest = hash(payload)
            if digest in seen:
                continue
            seen.add(digest)
            used += pools[pool].add(payload)
            pool ^= 1
            if used >= SAMPLE_BYTES:
                break

        task.set_completed(file_size)

    return Sample(pools[0], pools[1], bool(ivf), used)


def evaluate(sample: Sample) -> tuple[list[int] | None, str]:
    if not sample.right.blocks:
        # When a video only repeats one frame, such as a placeholder, collect() adds that frame
        # once, to the first pool, which leaves nothing in the second to confirm the key against.
        return None, translate("CRACK_ONE_PAYLOAD")

    left = solve(*sample.left.tables())
    right = solve(*sample.right.tables())
    if left != right:
        return None, translate("CRACK_HALVES_DISAGREE", size=sample.used)
    return left, ""


def crack_key(usm_file: Path, reporter: Reporter) -> Recovery:
    if video_nonce(usm_file) is not None:
        return decline(usm_file, translate("CRACK_STREAM_CIPHER"))

    log.info(translate("CRACK_STARTED", name=usm_file.name))
    sample = collect(usm_file, reporter)
    if not sample.ivf:
        return decline(usm_file, translate("CRACK_NO_VIDEO"))
    if sample.used < MIN_SAMPLE_BYTES:
        return decline(usm_file, translate("CRACK_TOO_LITTLE_VIDEO", size=sample.used))

    mask, reason = evaluate(sample)
    if mask is None:
        return decline(usm_file, reason)

    blocks = sample.left.blocks + sample.right.blocks
    log.info(translate("CRACK_RECOVERED", blocks=blocks))
    return Recovery(key_from_mask(mask), "")
