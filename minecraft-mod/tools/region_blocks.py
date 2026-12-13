#!/usr/bin/env python3
"""Minimal read-only Anvil region reader used to audit a recorded round.

No third-party NBT library is installed on this machine, so this parses the
subset needed for block-state questions: region header, zlib/gzip chunk payload,
and the 1.18+ `sections[].block_states` palette + packed long array.

Usage:
    python3 region_blocks.py <world>/region/r.0.-1.mca x y z [x y z ...]
"""
from __future__ import annotations

import struct
import sys
import zlib

TAG_END, TAG_BYTE, TAG_SHORT, TAG_INT, TAG_LONG, TAG_FLOAT, TAG_DOUBLE = 0, 1, 2, 3, 4, 5, 6
TAG_BYTE_ARRAY, TAG_STRING, TAG_LIST, TAG_COMPOUND, TAG_INT_ARRAY, TAG_LONG_ARRAY = 7, 8, 9, 10, 11, 12


class Reader:
    def __init__(self, data: bytes):
        self.data, self.i = data, 0

    def take(self, n):
        out = self.data[self.i:self.i + n]
        self.i += n
        return out

    def u1(self): return struct.unpack('>B', self.take(1))[0]
    def i2(self): return struct.unpack('>h', self.take(2))[0]
    def i4(self): return struct.unpack('>i', self.take(4))[0]
    def i8(self): return struct.unpack('>q', self.take(8))[0]
    def f4(self): return struct.unpack('>f', self.take(4))[0]
    def f8(self): return struct.unpack('>d', self.take(8))[0]

    def string(self):
        return self.take(self.i2()).decode('utf-8', 'replace')


def payload(r: Reader, tag: int):
    if tag == TAG_BYTE:
        value = r.u1()
        return value - 256 if value > 127 else value
    if tag == TAG_SHORT: return r.i2()
    if tag == TAG_INT: return r.i4()
    if tag == TAG_LONG: return r.i8()
    if tag == TAG_FLOAT: return r.f4()
    if tag == TAG_DOUBLE: return r.f8()
    if tag == TAG_BYTE_ARRAY: return r.take(r.i4())
    if tag == TAG_STRING: return r.string()
    if tag == TAG_LIST:
        kind, n = r.u1(), r.i4()
        return [payload(r, kind) for _ in range(n)]
    if tag == TAG_COMPOUND:
        out = {}
        while True:
            kind = r.u1()
            if kind == TAG_END:
                return out
            name = r.string()
            out[name] = payload(r, kind)
    if tag == TAG_INT_ARRAY:
        return [r.i4() for _ in range(r.i4())]
    if tag == TAG_LONG_ARRAY:
        return [r.i8() for _ in range(r.i4())]
    raise ValueError(f'unknown tag {tag}')


def read_root(r: Reader):
    kind = r.u1()
    r.string()
    return payload(r, kind)


def chunk_payload(path: str, cx: int, cz: int) -> bytes | None:
    with open(path, 'rb') as fh:
        header = fh.read(4096)
    entry = struct.unpack('>I', header[4 * ((cx & 31) + 32 * (cz & 31)):4 * ((cx & 31) + 32 * (cz & 31)) + 4])[0]
    if entry == 0:
        return None
    offset, count = entry >> 8, entry & 0xFF
    with open(path, 'rb') as fh:
        fh.seek(offset * 4096)
        raw = fh.read(count * 4096)
    length = struct.unpack('>I', raw[:4])[0]
    kind = raw[4]
    body = raw[5:4 + length]
    return zlib.decompress(body) if kind == 2 else __import__('gzip').decompress(body) if kind == 1 else body


def section_blocks(chunk: dict):
    """Yield (section_y, palette, data_long_array)."""
    for section in (chunk.get('sections') or chunk.get('Level', {}).get('Sections') or []):
        states = section.get('block_states')
        if not states:
            continue
        yield section.get('Y', section.get('y')), states.get('palette', []), states.get('data')


def bits_for(size: int) -> int:
    bits = 4
    while (1 << bits) < size:
        bits += 1
    return bits


def unpack(longs, bits, count):
    per = 64 // bits
    mask = (1 << bits) - 1
    out = []
    for index in range(0, count):
        word = longs[index // per]
        if word >= 1 << 63:
            word -= 1 << 64
        word &= (1 << 64) - 1
        out.append((word >> ((index % per) * bits)) & mask)
    return out


def main(argv):
    path = argv[1]
    points = [tuple(int(v) for v in argv[i:i + 3]) for i in range(2, len(argv), 3)]
    cache = {}
    for (x, y, z) in points:
        cx, cz = x >> 4, z >> 4
        if (cx, cz) not in cache:
            cache[(cx, cz)] = read_root(Reader(chunk_payload(path, cx, cz))) if chunk_payload(path, cx, cz) else None
        chunk = cache[(cx, cz)]
        if chunk is None:
            print(f'({x},{y},{z}) no chunk')
            continue
        idx = (y >> 4)
        name = None
        for sy, palette, data in section_blocks(chunk):
            if sy != idx:
                continue
            lx, ly, lz = x & 15, y & 15, z & 15
            order = ly * 256 + lz * 16 + lx
            if not data:
                name = palette[0]['Name'] if palette else 'minecraft:air'
                break
            bits = bits_for(len(palette))
            values = unpack(data, bits, 4096)
            name = palette[values[order]]['Name'] if values[order] < len(palette) else '?'
            break
        print(f'({x},{y},{z}) {name or "minecraft:air"}   [file {path.split("/")[-1]} chunk {cx},{cz}]')


if __name__ == '__main__':
    main(sys.argv)
