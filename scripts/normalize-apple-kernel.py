#!/usr/bin/env python3
"""Normalize an Ubuntu ARM64 EFI-wrapped Image for VZLinuxBootLoader."""

from __future__ import annotations

import struct
import sys
from pathlib import Path
from typing import NoReturn

ARM64_MAGIC = 0x644D5241
PE_MACHINE_ARM64 = 0xAA64
PE32_PLUS = 0x20B


def fail(message: str) -> NoReturn:
    raise SystemExit(f"normalize-apple-kernel: {message}")


def normalize(source: Path, destination: Path) -> None:
    data = source.read_bytes()
    if len(data) < 64:
        fail(f"kernel is too small: {source}")
    if struct.unpack_from("<I", data, 56)[0] != ARM64_MAGIC:
        fail(f"kernel has no ARM64 Image header: {source}")

    if data[:2] != b"MZ":
        destination.write_bytes(data)
        return
    if data[2:6] == b"zimg":
        fail("EFI zboot payloads are not supported; provide an uncompressed Image")

    pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_offset + 4 > len(data) or data[pe_offset : pe_offset + 4] != b"PE\0\0":
        fail(f"kernel is an unsupported EFI/PE image: {source}")

    coff = pe_offset + 4
    if coff + 20 > len(data):
        fail(f"kernel has a truncated PE header: {source}")
    machine, section_count, _timestamp, _symbol_table, _symbols, optional_size, _chars = struct.unpack_from(
        "<HHIIIHH", data, coff
    )
    if machine != PE_MACHINE_ARM64:
        fail(f"kernel PE machine is not ARM64: 0x{machine:x}")

    optional = coff + 20
    if optional + optional_size > len(data):
        fail(f"kernel has a truncated PE optional header: {source}")
    if struct.unpack_from("<H", data, optional)[0] != PE32_PLUS:
        fail(f"kernel PE optional header is not PE32+: {source}")
    image_size = struct.unpack_from("<I", data, optional + 56)[0]
    if image_size < 64 or image_size > 1024 * 1024 * 1024:
        fail(f"kernel PE image size is invalid: {image_size}")

    sections = optional + optional_size
    if sections + section_count * 40 > len(data):
        fail(f"kernel has a truncated PE section table: {source}")
    image = bytearray(image_size)
    for index in range(section_count):
        section = sections + index * 40
        _virtual_size, virtual_address, raw_size, raw_offset = struct.unpack_from(
            "<IIII", data, section + 8
        )
        if raw_offset + raw_size > len(data):
            fail(f"kernel section {index} exceeds the input: {source}")
        if virtual_address + raw_size > image_size:
            fail(f"kernel section {index} exceeds the PE image: {source}")
        image[virtual_address : virtual_address + raw_size] = data[
            raw_offset : raw_offset + raw_size
        ]

    # The EFI signature instruction is also the first instruction of the
    # Linux header. Replace it with the ordinary non-EFI NOP while retaining
    # the kernel's primary_entry branch and boot flags.
    text_offset = struct.unpack_from("<Q", data, 8)[0]
    declared_size = struct.unpack_from("<Q", data, 16)[0] or image_size
    flags = struct.unpack_from("<Q", data, 24)[0]
    code1 = struct.unpack_from("<I", data, 4)[0]
    struct.pack_into(
        "<IIQQQQQQII",
        image,
        0,
        0xD503201F,
        code1,
        text_offset,
        declared_size,
        flags,
        0,
        0,
        0,
        ARM64_MAGIC,
        0,
    )
    destination.write_bytes(image)


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(f"usage: {argv[0]} INPUT OUTPUT", file=sys.stderr)
        return 2
    normalize(Path(argv[1]), Path(argv[2]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
