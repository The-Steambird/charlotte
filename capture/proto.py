import re

from typing import NamedTuple


def varint(data: bytes, pos: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, pos
        shift += 7
        if shift > 63:
            raise ValueError


class Fields(NamedTuple):
    varints: list[tuple[int, int]]
    strings: list[bytes]


def fields(data: bytes) -> Fields:
    """Returns the varint and length-delimited fields of a protobuf message, or two empty lists if
    the bytes aren't a message. Fixed-width fields are skipped since they don't contain keys or
    seeds."""
    varints = []
    strings = []
    pos = 0
    try:
        while pos < len(data):
            tag, pos = varint(data, pos)
            number, wire = tag >> 3, tag & 7
            if number == 0:
                raise ValueError
            match wire:
                case 0:
                    value, pos = varint(data, pos)
                    varints.append((number, value))
                case 1:
                    pos += 8
                case 2:
                    size, pos = varint(data, pos)
                    strings.append(data[pos : pos + size])
                    pos += size
                case 5:
                    pos += 4
                case _:
                    raise ValueError
        if pos != len(data):
            raise ValueError
    except IndexError, ValueError:
        return Fields([], [])
    return Fields(varints, strings)


def parent_quest(record: Fields, nested: list[bytes]) -> int | None:
    """Returns the id of the parent quest that a key record belongs to. A child quest's id is its
    parent's id times 100 plus a counter. We divide the ids of the listed child quests by 100 and
    look for the results among the record's numbers. Returns None unless exactly one is there."""
    numbers = {value for _, value in record.varints}
    children = []
    for data in nested:
        children += [value for _, value in fields(data).varints]
    parents = {child // 100 for child in children} & numbers
    return parents.pop() if len(parents) == 1 else None


class FoundKey(NamedTuple):
    """`number` is the audio key when `aes_key` is set, and the old videoKey when it is None."""

    number: int
    aes_key: str | None
    parent_quest: int | None


def find_keys(data: bytes) -> list[FoundKey]:
    """Returns the keys in a message and in the messages nested inside it. Keys are recognized by
    their shape, since we only know the field numbers from a single 7.1 login and they may change. A
    7.1+ key is a message with one 32-character hex string and one decimal string. A key from before
    7.1 is a decimal string on its own. It has to be in a parent quest record because other messages
    have numbers as strings too."""
    found = []
    # Skips messages without 8 digits in a row, which can't contain a key. The keys in keys.json
    # have 16 digits, and the limit of 8 leaves room for shorter ones.
    if not re.search(rb"[0-9]{8}", data):
        return found
    parsed = fields(data)
    hexes = []
    decimals = []
    nested = []
    for value in parsed.strings:
        if re.fullmatch(rb"[0-9a-fA-F]{32}", value):
            hexes.append(value)
        elif re.fullmatch(rb"[0-9]{1,20}", value):
            decimals.append(value)
        else:
            nested.append(value)
    numbers = [number for number in map(int, decimals) if number < 2**64]
    if len(numbers) == 1 and numbers[0] >= 10**7 and len(hexes) <= 1:
        aes_key = hexes[0].decode().lower() if hexes else None
        quest = parent_quest(parsed, nested)
        if aes_key is not None or quest is not None:
            found.append(FoundKey(numbers[0], aes_key, quest))
    for value in nested:
        found += find_keys(value)
    return found
