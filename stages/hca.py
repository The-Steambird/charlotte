import struct

lazy from pathlib import Path

lazy import numpy as np

from resources.keys import KEY_MASK, DecryptionKey
from utils.errors import CharlotteError
from utils.ffmpeg import run_ffmpeg
from utils.strings import translate
lazy from cards.card import CardSound


AUDIO_CODECS = {
    "flac": (".flac", ["-sample_fmt", "s16", "-compression_level", "8"]),
    "opus": (".mka", ["-c:a", "libopus", "-b:a", "256k", "-vbr", "on", "-f", "matroska"]),
}


def crc16_table() -> tuple[int, ...]:
    crc16_poly = 0x8005
    table = []
    for i in range(256):
        crc = i << 8
        for _ in range(8):
            top_bit = crc & 0x8000
            crc = (crc << 1) & 0xFFFF
            if top_bit:
                crc ^= crc16_poly
        table.append(crc)
    return tuple(table)


CRC16_TABLE = crc16_table()


def crc16(data: bytes | bytearray) -> int:
    crc = 0
    for byte in data:
        crc = ((crc << 8) ^ CRC16_TABLE[(crc >> 8) ^ byte]) & 0xFFFF
    return crc


def create_table56(key: int) -> bytearray:
    table = bytearray(0x10)
    mul = (key & 1) << 3 | 5
    add = key & 0xE | 1
    key >>= 4

    for i in range(0x10):
        key = (key * mul + add) & 0xF
        table[i] = key

    return table


def build_cipher_table(key: int) -> bytearray:
    t1 = ((key - 1) & KEY_MASK).to_bytes(7, "little")

    t2 = bytearray(
        [
            t1[1],
            t1[1] ^ t1[6],
            t1[2] ^ t1[3],
            t1[2],
            t1[2] ^ t1[1],
            t1[3] ^ t1[4],
            t1[3],
            t1[3] ^ t1[2],
            t1[4] ^ t1[5],
            t1[4],
            t1[4] ^ t1[3],
            t1[5] ^ t1[6],
            t1[5],
            t1[5] ^ t1[4],
            t1[6] ^ t1[1],
            t1[6],
        ]
    )

    t3 = bytearray(0x100)
    t31 = create_table56(t1[0])

    for i in range(0x10):
        t32 = create_table56(t2[i])
        v = t31[i] << 4
        for j, val in enumerate(t32):
            t3[i * 0x10 + j] = v | val

    table = bytearray(0x100)
    i_table = 1
    v = 0
    for _ in range(0x100):
        v = (v + 0x11) & 0xFF
        a = t3[v]
        if a not in (0, 0xFF):
            table[i_table] = a
            i_table += 1

    table[0] = 0
    table[0xFF] = 0xFF
    return table


def sound_mix(sound: CardSound) -> str:
    """Returns the filter graph that lays a card's sound over a dub. normalize=0 keeps amix from
    turning the dub down. The sound is resampled to 48 kHz, the rate of all dubs, because amix uses
    one rate for both and might pick the sound's."""
    delay = round(sound.start * 1000)
    return (
        f"[1:a]aresample=48000,adelay={delay}:all=1[sound];"
        f"[0:a][sound]amix=duration=first:normalize=0:weights=1 {sound.gain}"
    )


class HCA:
    def __init__(self, file_path: Path, key: DecryptionKey):
        self.file_path = file_path
        self.key = key
        self.ciph_type = 0
        self.ciph_offset = 0

        blob = file_path.read_bytes()
        try:
            data_offset = struct.unpack_from(">H", blob, 6)[0]
            self.header = bytearray(blob[:data_offset])
            self.read_header()
        except struct.error as e:
            raise CharlotteError(translate("HCA_HEADER_CORRUPT", name=self.file_path.name)) from e
        self.data = bytearray(blob[data_offset : data_offset + self.block_size * self.block_count])

    def match_chunk(self, offset: int, tag: bytes) -> bool:
        sig = bytes(b & 0x7F for b in self.header[offset : offset + 4])
        if sig != tag:
            return False
        self.header[offset : offset + 4] = sig
        return True

    def read_header(self) -> None:
        if not self.match_chunk(0, b"HCA\x00"):
            raise CharlotteError(translate("HCA_HEADER_CORRUPT", name=self.file_path.name))
        offset = 8

        if not self.match_chunk(offset, b"fmt\x00"):
            raise CharlotteError(translate("HCA_FMT_MISSING", name=self.file_path.name))
        self.block_count = struct.unpack_from(">I", self.header, offset + 8)[0]
        offset += 16

        if self.match_chunk(offset, b"comp"):
            chunk_size = 16
        elif self.match_chunk(offset, b"dec\x00"):
            chunk_size = 12
        else:
            raise CharlotteError(translate("HCA_COMP_MISSING", name=self.file_path.name))
        self.block_size = struct.unpack_from(">H", self.header, offset + 4)[0]
        offset += chunk_size

        if self.block_size == 0:
            raise CharlotteError(translate("HCA_BLOCK_SIZE_ZERO", name=self.file_path.name))

        if self.match_chunk(offset, b"vbr\x00"):
            offset += 8
        if self.match_chunk(offset, b"ath\x00"):
            offset += 6
        if self.match_chunk(offset, b"loop"):
            offset += 16
        if self.match_chunk(offset, b"ciph"):
            self.ciph_type = struct.unpack_from(">H", self.header, offset + 4)[0]
            if self.ciph_type not in (0, 0x38):
                raise CharlotteError(
                    translate("HCA_CIPHER_INVALID", type=self.ciph_type, name=self.file_path.name)
                )
            self.ciph_offset = offset
            offset += 6
        if self.match_chunk(offset, b"rva\x00"):
            offset += 8
        if self.match_chunk(offset, b"comm"):
            offset += 5 + self.header[offset + 4]
        if self.match_chunk(offset, b"pad\x00"):
            offset += 4

        self.update_header_crc()

    def update_header_crc(self) -> None:
        struct.pack_into(">H", self.header, len(self.header) - 2, crc16(self.header[:-2]))

    def decrypt(self) -> None:
        if self.ciph_type == 0:
            return

        table = build_cipher_table(self.key.combined)
        self.data = self.data.translate(table)

        self.ciph_type = 0
        struct.pack_into(">H", self.header, self.ciph_offset + 4, 0)
        self.update_header_crc()

    def save(self) -> None:
        # Computes the CRCs of all blocks together, feeding in byte 0 of every block, then
        # byte 1, etc.
        count = len(self.data) // self.block_size
        blocks = np.frombuffer(self.data, dtype=np.uint8, count=count * self.block_size)
        blocks = blocks.reshape(count, self.block_size)
        table = np.array(CRC16_TABLE, dtype=np.uint16)
        crc = np.zeros(count, dtype=np.uint16)
        for column in np.ascontiguousarray(blocks[:, :-2].T):
            crc = (crc << 8) ^ table[(crc >> 8) ^ column]
        blocks[:, -2:] = crc.astype(">u2").view(np.uint8).reshape(count, 2)

        with open(self.file_path, "wb") as f:
            f.write(self.header)
            f.write(self.data)

    def convert(self, output_file: Path, codec: str, sound: CardSound | None = None) -> None:
        _, encoder_args = AUDIO_CODECS[codec]
        args = ["-f", "hca", "-i", "pipe:0"]
        if sound:
            args += ["-i", str(sound.path), "-filter_complex", sound_mix(sound)]
        args += [*encoder_args, str(output_file)]
        run_ffmpeg(args, translate("AUDIO_ENCODE_FAILED"), input=self.header + self.data)
