import struct

from contextlib import ExitStack, closing
from typing import NamedTuple
lazy from collections.abc import Generator
lazy from io import BufferedWriter
lazy from pathlib import Path

lazy import numpy as np

lazy from Crypto.Cipher import AES

from utils.errors import CharlotteError
from utils.logger import log
from utils.strings import translate
lazy from resources.keys import DecryptionKey
lazy from utils.reporter import Reporter


# data_offset counts from byte 8 of the chunk, so it has to be at least 0x18 (32 - 8) for the
# payload to start after the 32-byte header.
HEADER_SIZE = 32
MIN_DATA_OFFSET = 0x18

# A video payload under the old mask from before 7.1:
#
#   0x00       0x40        0x140                       end
#    |  clear   |   head    |   chained body ...         |
BLOCK = 0x20
MASK_START = 0x40
CIPHER_START = 0x140
MIN_MASKED = 0x200


def is_masked(payload_size: int) -> bool:
    return payload_size - MASK_START >= MIN_MASKED


class ChunkHeader(NamedTuple):
    signature: bytes
    data_size: int
    data_offset: int
    padding_size: int
    channel_no: int
    data_type: int
    frame_time: int

    @classmethod
    def from_bytes(cls, raw: bytes) -> ChunkHeader:
        return cls._make(struct.unpack(">4s I x B H B 2x B I 12x", raw))

    @property
    def size(self) -> int:
        return 8 + self.data_size

    @property
    def is_data(self) -> bool:
        return self.data_type == 0


def read_chunks(file_path: Path) -> Generator[tuple[ChunkHeader, bytes]]:
    file_size = file_path.stat().st_size
    with open(file_path, "rb") as fp:
        while True:
            raw = fp.read(HEADER_SIZE)
            if len(raw) < HEADER_SIZE:
                return

            header = ChunkHeader.from_bytes(raw)
            payload_size = header.data_size - header.data_offset - header.padding_size
            # A data_offset below 0x18 points into the chunk's own header, so the chunk is corrupt.
            if payload_size < 0 or header.data_offset < MIN_DATA_OFFSET:
                raise CharlotteError(translate("USM_CHUNK_CORRUPT"))

            fp.seek(header.data_offset - MIN_DATA_OFFSET, 1)
            # Stops when a payload runs past the end of the file, so that a truncated .ivf isn't
            # taken for a whole one. The check comes before the read because read() allocates the
            # declared size up front, which can be 4 GB in a corrupt file.
            if payload_size > file_size - fp.tell():
                raise CharlotteError(translate("USM_CHUNK_TRUNCATED"))

            payload = fp.read(payload_size)
            fp.seek(header.padding_size, 1)
            yield header, payload


# Strings (0xA) and data (0xB) stay raw bytes because nothing reads them.
UTF_TYPES = {
    0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i",
    6: "Q", 7: "q", 8: "f", 9: "d", 0xA: "4s", 0xB: "8s",
}  # fmt: skip
UTF_ZERO, UTF_CONSTANT, UTF_PER_ROW = 0x10, 0x30, 0x50


def read_utf(payload: bytes) -> dict:
    """Returns the first row of an @UTF table, which is the only row a stream header has."""
    table_size = struct.unpack_from(">I", payload, 4)[0]
    table = payload[8 : 8 + table_size]
    row_at, strings_at, _, _, columns = struct.unpack_from(">HIIIH", table, 2)

    row = {}
    at = 24
    for _ in range(columns):
        flags, name_at = struct.unpack_from(">BI", table, at)
        at += 5
        form = ">" + UTF_TYPES[flags & 0x0F]
        storage = flags & 0xF0
        value = None
        if storage == UTF_ZERO:
            value = 0
        elif storage == UTF_CONSTANT:
            value = struct.unpack_from(form, table, at)[0]
            at += struct.calcsize(form)
        elif storage == UTF_PER_ROW:
            value = struct.unpack_from(form, table, row_at)[0]
            row_at += struct.calcsize(form)
        name_at += strings_at
        name_end = table.index(b"\x00", name_at)
        row[table[name_at:name_end].decode()] = value
    return row


def video_nonce(file_path: Path) -> int | None:
    """Returns the nonce of an AES-encrypted video, or None when the file uses the old mask from
    before 7.1 or has no video."""
    with closing(read_chunks(file_path)) as chunks:
        video_payloads = (payload for header, payload in chunks if header.signature == b"@SFV")
        video_header = next(video_payloads, None)
    if video_header is None:
        return None
    try:
        return read_utf(video_header).get("nonce")
    except (struct.error, KeyError, ValueError) as e:
        raise CharlotteError(translate("VIDEO_HEADER_CORRUPT")) from e


def decrypt_stream(data: bytearray, aes_key: bytes, nonce: int, frame_time: int) -> None:
    iv = struct.pack(">QI4x", nonce, frame_time)
    cipher = AES.new(aes_key, AES.MODE_CTR, nonce=b"", initial_value=iv)
    body = memoryview(data)[MASK_START:]
    cipher.decrypt(body, output=body)


class USM:
    def __init__(self, file_path: Path, key: DecryptionKey, nonce: int | None):
        self.file_path = file_path
        self.video_mask1 = self.build_mask(key.combined)
        self.video_mask2 = bytes(b ^ 0xFF for b in self.video_mask1)
        self.aes_key = key.aes_key
        self.nonce = nonce

    @staticmethod
    def build_mask(key: int) -> bytes:
        k = key.to_bytes(8, "little")
        m = bytearray(0x20)

        m[0x00] = k[0]
        m[0x01] = k[1]
        m[0x02] = k[2]
        m[0x03] = (k[3] - 0x34) & 0xFF
        m[0x04] = (k[4] + 0xF9) & 0xFF
        m[0x05] = k[5] ^ 0x13
        m[0x06] = (k[6] + 0x61) & 0xFF
        m[0x07] = m[0x00] ^ 0xFF
        m[0x08] = (m[0x02] + m[0x01]) & 0xFF
        m[0x09] = (m[0x01] - m[0x07]) & 0xFF
        m[0x0A] = m[0x02] ^ 0xFF
        m[0x0B] = m[0x01] ^ 0xFF
        m[0x0C] = (m[0x0B] + m[0x09]) & 0xFF
        m[0x0D] = (m[0x08] - m[0x03]) & 0xFF
        m[0x0E] = m[0x0D] ^ 0xFF
        m[0x0F] = (m[0x0A] - m[0x0B]) & 0xFF
        m[0x10] = (m[0x08] - m[0x0F]) & 0xFF
        m[0x11] = m[0x10] ^ m[0x07]
        m[0x12] = m[0x0F] ^ 0xFF
        m[0x13] = m[0x03] ^ 0x10
        m[0x14] = (m[0x04] - 0x32) & 0xFF
        m[0x15] = (m[0x05] + 0xED) & 0xFF
        m[0x16] = m[0x06] ^ 0xF3
        m[0x17] = (m[0x13] - m[0x0F]) & 0xFF
        m[0x18] = (m[0x15] + m[0x07]) & 0xFF
        m[0x19] = (0x21 - m[0x13]) & 0xFF
        m[0x1A] = m[0x14] ^ m[0x17]
        m[0x1B] = (m[0x16] + m[0x16]) & 0xFF
        m[0x1C] = (m[0x17] + 0x44) & 0xFF
        m[0x1D] = (m[0x03] + m[0x04]) & 0xFF
        m[0x1E] = (m[0x05] - m[0x16]) & 0xFF
        m[0x1F] = m[0x1D] ^ m[0x13]

        return bytes(m)

    def decrypt_video(self, data: bytearray) -> None:
        """Decrypts a video payload in place. After every block, the mask changes to that block's
        plaintext ^ video_mask2. With the running XOR of the encrypted blocks, this whole chain
        comes down to two cases, which stages/crack.py relies on too:

            even block:  plaintext = running ^ video_mask2
            odd block:   plaintext = running
        """
        if not is_masked(len(data)):
            return

        # Reads the blocks as uint64 words so that numpy has 1/8 of the elements to go through. XOR
        # gives the same result at any word size.
        mask1 = np.frombuffer(self.video_mask1, dtype=np.uint64)
        mask2 = np.frombuffer(self.video_mask2, dtype=np.uint64)
        buf = np.frombuffer(data, dtype=np.uint8)
        rows = (len(data) - CIPHER_START) // BLOCK
        tail = CIPHER_START + rows * BLOCK

        body = buf[CIPHER_START:tail].reshape(rows, BLOCK).view(np.uint64)
        running = np.bitwise_xor.accumulate(body, axis=0)
        running[0::2] ^= mask2
        body[:] = running

        # A partial last block takes the next mask in the chain, which is the last full block's
        # plaintext ^ video_mask2.
        if tail < len(data):
            tail_mask = (running[-1] ^ mask2).view(np.uint8)
            buf[tail:] ^= tail_mask[: len(data) - tail]

        # The head goes last because its mask is built from the decrypted body blocks after it.
        head = buf[MASK_START:CIPHER_START].reshape(-1, BLOCK).view(np.uint64)
        later = body[: len(head)]
        head ^= mask1 ^ np.bitwise_xor.accumulate(later, axis=0)

    def demux(
        self, output_path: Path, reporter: Reporter, created: list[Path]
    ) -> tuple[Path, list[Path]]:
        """Returns the .ivf and .hca files, and adds each to `created` as soon as it opens."""
        base_name = self.file_path.stem
        # Streams are keyed by file name to save time. Building and hashing a Path for every chunk
        # takes longer than decrypting the video.
        streams: dict[str, BufferedWriter] = {}
        known = {b"CRID", b"@SFV", b"@SFA", b"@CUE", b"@ALP"}
        file_size = self.file_path.stat().st_size

        with (
            reporter.task("demux", total=file_size, unit="B") as task,
            ExitStack() as open_streams,
        ):

            def write_to(name: str, payload: bytes) -> None:
                if name not in streams:
                    path = output_path / name
                    streams[name] = open_streams.enter_context(open(path, "wb"))
                    created.append(path)
                streams[name].write(payload)

            for count, (header, data) in enumerate(read_chunks(self.file_path), start=1):
                if header.signature == b"@SFV" and header.is_data:
                    buffer = bytearray(data)
                    if self.nonce is None:
                        self.decrypt_video(buffer)
                    else:
                        decrypt_stream(buffer, self.aes_key, self.nonce, header.frame_time)
                    write_to(f"{base_name}.ivf", buffer)
                elif header.signature == b"@SFA" and header.is_data:
                    write_to(f"{base_name}_{header.channel_no}.hca", data)
                elif header.signature not in known:
                    known.add(header.signature)  # warn once per signature
                    signature = repr(header.signature)
                    log.warning(translate("USM_UNKNOWN_SIGNATURE", signature=signature))

                task.advance(header.size)
                if count % 100 == 0:
                    reporter.checkpoint()

            task.set_completed(file_size)

        audio = [output_path / name for name in streams if name.endswith(".hca")]
        return output_path / f"{base_name}.ivf", audio
