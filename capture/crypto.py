"""Decrypts the game's network traffic, in which each message is XORed with a 4096-byte key.

A login starts with a fixed dispatch key from gi.json, and after that both sides use a session key
made from a seed in two halves. The server sends its half in the login reply, encrypted with RSA,
and the private keys for it are in secrets/. The client's half can't be read from the traffic. The
client makes it with C#'s random number generator, seeded with its clock in ms, and we find it by
trying every ms near the timestamp of the server's reply.
"""

import base64
import struct

import orjson
lazy import numpy as np

lazy from Crypto.Cipher import PKCS1_v1_5
lazy from Crypto.PublicKey import RSA

from capture.proto import fields
from utils.paths import bundle_root


SECRETS = bundle_root() / "capture" / "secrets"
# A message longer than the key reuses it from the start.
KEY_SIZE = 4096
# Every game message starts and ends with these bytes.
MAGIC_START = b"\x45\x67"
MAGIC_END = b"\x89\xab"
# The number of bytes in a message besides its header and body, which is also the smallest size a
# message can have.
FRAMING_SIZE = 12
# The search tries this many clock values at a time.
CHUNK_MS = 3000
# Each clock value is tried with this many draws of C#'s Random. All four logins recorded by
# 2026-10-29 used the first draw, and the rest are a margin.
CLIENT_DRAWS = 5
# The standard N and M of MT19937-64, the generator that turns a session seed into its key.
MT_N = 312
MT_M = 156


def load_dispatch_keys() -> dict[int, bytes]:
    data = orjson.loads((SECRETS / "gi.json").read_bytes())
    return {int(key_id): base64.b64decode(key) for key_id, key in data.items()}


def load_rsa_keys() -> list:
    paths = sorted(SECRETS.glob("private_key_*.pem"))
    return [RSA.import_key(path.read_bytes()) for path in paths]


def xor(data: bytes, key: bytes) -> bytes:
    """XORs `data` with `key` repeated to its length, which both encrypts and decrypts."""
    stream = np.resize(np.frombuffer(key, np.uint8), len(data))
    return (np.frombuffer(data, np.uint8) ^ stream).tobytes()


def parse(plain: bytes) -> tuple[int, bytes, bytes] | None:
    """Returns the command id, header and body of a decrypted message, or None when the key was
    wrong or the message lost a part. A message has this byte format:

        magic | command id | header size | body size | header | body | magic
          2   |     2      |      2      |     4     |  ...   | ...  |   2
    """
    if len(plain) < FRAMING_SIZE or plain[:2] != MAGIC_START or plain[-2:] != MAGIC_END:
        return None
    command, header_size, body_size = struct.unpack_from(">HHI", plain, 2)
    if FRAMING_SIZE + header_size + body_size != len(plain):
        return None
    header_end = 10 + header_size
    return command, plain[10:header_end], plain[header_end:-2]


def server_seeds(body: bytes, rsa_keys: list) -> list[int]:
    """Returns every number that can be the server's half of the session seed. Each comes from a
    string in the login reply's body that one of the RSA keys decrypts to 8 bytes. The strings are
    decoded from base64 first, because the server encodes the number after encrypting it."""
    seeds = []
    for value in fields(body).strings:
        try:
            blob = base64.b64decode(value, validate=True)
        except ValueError:
            continue
        for key in rsa_keys:
            try:
                seed = PKCS1_v1_5.new(key).decrypt(blob, None)
            except ValueError:
                continue
            if seed is not None and len(seed) == 8:
                seeds.append(int.from_bytes(seed))
    return seeds


def dotnet_random(seeds: np.ndarray, count: int) -> np.ndarray:
    """Returns the first `count` numbers that .NET's `new Random(seed)` draws, with a row for each
    draw and a column for each seed. The numbers are converted like in the client, with
    `(ulong)(NextDouble() * ulong.MaxValue)`. The generator's internal `table` is int32 because C#
    lets its values overflow and the numbers depend on that."""
    big = 2**31 - 1

    def positive(values: np.ndarray) -> np.ndarray:
        return np.where(values < 0, values + big, values)

    seeds = seeds.astype(np.int32)
    subtraction = np.where(seeds == -(2**31), big, np.abs(seeds))
    table = np.zeros((56, len(seeds)), np.int32)
    mj = 161803398 - subtraction
    table[55] = mj
    mk = np.ones(len(seeds), np.int32)
    for i in range(1, 55):
        ii = 21 * i % 55
        table[ii] = mk
        mk = positive(mj - mk)
        mj = table[ii]
    for _ in range(4):
        for i in range(1, 56):
            table[i] = positive(table[i] - table[1 + (i + 30) % 55])

    samples = np.empty((count, len(seeds)), np.int32)
    for n in range(count):
        inext = n % 55 + 1
        inextp = (n + 21) % 55 + 1
        sample = positive(table[inext] - table[inextp])
        sample[sample == big] -= 1
        table[inext] = sample
        samples[n] = sample

    doubles = samples * (1.0 / big)
    return (doubles * float(2**64 - 1)).astype(np.uint64)


def temper(word: np.ndarray) -> np.ndarray:
    """Scrambles a word of the generator into the number that the generator hands out."""
    x = word ^ ((word >> 29) & 0x5555555555555555)
    x ^= (x << 17) & 0x71D67FFFEDA60000
    x ^= (x << 37) & 0xFFF7EEE000000000
    return x ^ (x >> 43)


def mersenne(seeds: np.ndarray, outputs: list[int]) -> np.ndarray:
    """Returns the numbers at the given positions of MT19937-64, with a row for each position and a
    column for each seed.

    The reference code keeps 312 words and refills them all at once. Here they form one growing
    list, so that we only have to make the words that the given positions depend on. The first 312
    words come from the seed, and each later one comes from three earlier words. The number at
    position i is word 312 + i after temper."""
    needed = set()
    pending = [MT_N + position for position in outputs]
    while pending:
        j = pending.pop()
        if j not in needed:
            needed.add(j)
            if j >= MT_N:
                pending += [j - MT_N, j - MT_N + 1, j - MT_M]

    words = {}
    word = seeds
    last_seeded = max(j for j in needed if j < MT_N)
    for i in range(last_seeded + 1):
        if i:
            word = 6364136223846793005 * (word ^ (word >> 62)) + i
        if i in needed:
            words[i] = word
    generated = sorted(j for j in needed if j >= MT_N)
    for j in generated:
        y = (words[j - MT_N] & 0xFFFFFFFF80000000) | (words[j - MT_N + 1] & 0x7FFFFFFF)
        words[j] = words[j - MT_M] ^ (y >> 1) ^ ((y & 1) * 0xB5026F5AA96619E9)
    return np.stack([temper(words[MT_N + position]) for position in outputs])


def session_words(seeds: np.ndarray, words: list[int]) -> np.ndarray:
    """Returns the given 8-byte words of each seed's session key. The game seeds one generator with
    the session seed and uses its first number to seed a second one. The key consists of the second
    generator's numbers, with its first number left out."""
    second_seeds = mersenne(seeds, [0])[0]
    return mersenne(second_seeds, [word + 1 for word in words])


def session_key(seed: int) -> bytes:
    words = session_words(np.array([seed], np.uint64), list(range(KEY_SIZE // 8)))
    return words[:, 0].astype(">u8").tobytes()


def matching_seeds(message: bytes, candidates: np.ndarray) -> np.ndarray:
    """Returns the candidate seeds whose key turns the first two and last two bytes of `message`
    into the magic bytes. Only the key words under those four bytes are made, to save the time that
    whole keys would take. A wrong seed can still pass, so find_session_key checks each one in
    full."""
    ends = [0, 1, len(message) - 2, len(message) - 1]
    words = sorted({end % KEY_SIZE // 8 for end in ends})
    key_words = dict(zip(words, session_words(candidates, words), strict=True))

    match = np.ones(len(candidates), bool)
    for end, magic in zip(ends, MAGIC_START + MAGIC_END, strict=True):
        position = end % KEY_SIZE
        # A word's first byte sits in its top 8 bits, because the words are big-endian.
        shift = 8 * (7 - position % 8)
        key_byte = (key_words[position // 8] >> shift) & 0xFF
        match &= key_byte == (message[end] ^ magic)
    return candidates[match]


def find_session_key(
    message: bytes, seeds: list[int], sent_ms: int, window_ms: int
) -> bytes | None:
    """Returns the session key that decrypts `message`, or None when the search finds none. `seeds`
    are the server's halves and `sent_ms` is the timestamp, both from the login reply. The search
    tries every clock value within `window_ms` of `sent_ms`, nearest first."""
    offsets = np.arange(1 - window_ms, window_ms)
    offsets = offsets[np.argsort(np.abs(offsets), stable=True)]
    for start in range(0, len(offsets), CHUNK_MS):
        times = sent_ms + offsets[start : start + CHUNK_MS]
        # Cuts the clock to its low 32 bits, like C# does.
        clients = dotnet_random(times.astype(np.int32), CLIENT_DRAWS).ravel()
        # The session seed is the client's half XORed with the server's half.
        candidates = np.concatenate([clients ^ server for server in seeds])
        for seed in matching_seeds(message, candidates):
            key = session_key(int(seed))
            if parse(xor(message, key)):
                return key
    return None
