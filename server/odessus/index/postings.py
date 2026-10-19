"""Delta + LEB128 varint encoding for sorted posting lists of blob numbers."""

from __future__ import annotations

from typing import Iterable


def encode_postings(blob_numbers: Iterable[int]) -> bytes:
    ordered = sorted(set(blob_numbers))
    if ordered and ordered[0] < 0:
        raise ValueError("blob numbers must be non-negative")
    out = bytearray()
    previous = 0
    for number in ordered:
        delta = number - previous
        previous = number
        while True:
            byte = delta & 0x7F
            delta >>= 7
            if delta:
                out.append(byte | 0x80)
            else:
                out.append(byte)
                break
    return bytes(out)


def decode_postings(data: bytes) -> list[int]:
    numbers: list[int] = []
    current = shift = value = 0
    for byte in data:
        value |= (byte & 0x7F) << shift
        if byte & 0x80:
            shift += 7
            continue
        current += value
        numbers.append(current)
        value = shift = 0
    if shift:
        raise ValueError("truncated posting list")
    return numbers
