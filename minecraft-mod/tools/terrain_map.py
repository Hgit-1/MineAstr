#!/usr/bin/env python3
"""Render a top-down PNG from a Minecraft Java save's region files.

MCTopoSuit (https://github.com/Hgit-1/MCTopoSuit) reads the same ``.mca``
files but is a Tkinter desktop application for full-save cartography: contour
lines, hillshade, biome maps, ridge lines, a GUI with pan/zoom and 9 styles.
It needs Python + numpy + Pillow and a whole save directory, and it renders a
radius around a chosen centre.

This module keeps only what a bot needs at decision time: it reads the chunks
that already exist on disk, colours each column by surface block and shades it
by height, and writes a small PNG.  There is no GUI, no contour analysis and no
biome layer.  Provenance note: the idea (and the four "what does the loaded
chunk look like from above" questions) came from MCTopoSuit; the code here is
independent and much smaller, and it never invents columns for chunks that are
not on disk (those stay transparent).
"""
from __future__ import annotations

import argparse
import gzip
import json
import struct
import sys
import time
import zlib
from pathlib import Path

import numpy as np

TAG = {0: "end", 1: "byte", 2: "short", 3: "int", 4: "long", 5: "float", 6: "double",
       7: "byte_array", 8: "string", 9: "list", 10: "compound", 11: "int_array", 12: "long_array"}

# Surface block -> RGB.  Only vanilla names are listed; unknown blocks get a
# height-derived grey so a modded world still renders without a lookup table.
COLORS = {
    "grass_block": (110, 168, 74), "dirt": (134, 96, 67), "coarse_dirt": (124, 88, 61),
    "podzol": (92, 63, 24), "mud": (60, 57, 60), "clay": (160, 166, 179),
    "sand": (219, 207, 163), "red_sand": (190, 102, 33), "gravel": (136, 126, 126),
    "stone": (125, 125, 125), "cobblestone": (110, 110, 110), "deepslate": (80, 80, 84),
    "andesite": (136, 136, 137), "diorite": (189, 188, 188), "granite": (149, 103, 85),
    "tuff": (108, 109, 102), "calcite": (223, 224, 220), "dripstone_block": (134, 107, 92),
    "water": (63, 118, 228), "ice": (160, 190, 240), "snow": (250, 250, 252),
    "snow_block": (249, 254, 254), "powder_snow": (248, 253, 253),
    "oak_leaves": (60, 114, 40), "spruce_leaves": (41, 90, 60), "birch_leaves": (110, 140, 60),
    "jungle_leaves": (48, 110, 26), "acacia_leaves": (110, 118, 40), "dark_oak_leaves": (40, 80, 30),
    "oak_log": (102, 81, 50), "spruce_log": (58, 42, 22), "birch_log": (216, 215, 210),
    "lava": (207, 92, 20), "magma_block": (142, 66, 30), "netherrack": (97, 38, 38),
    "bedrock": (37, 37, 37), "moss_block": (90, 130, 50), "mycelium": (111, 100, 105),
    "sandstone": (216, 203, 155), "terracotta": (152, 94, 67), "obsidian": (21, 18, 30),
    "tall_grass": (110, 168, 74), "short_grass": (110, 168, 74), "fern": (110, 168, 74),
    "air": (0, 0, 0),
}


CANOPY = {"oak_leaves", "spruce_leaves", "birch_leaves", "jungle_leaves", "acacia_leaves",
          "dark_oak_leaves", "mangrove_leaves", "cherry_leaves", "azalea_leaves",
          "flowering_azalea_leaves", "oak_log", "spruce_log", "birch_log", "jungle_log",
          "acacia_log", "dark_oak_log", "mangrove_log", "cherry_log", "vine",
          "tall_grass", "short_grass", "fern", "large_fern", "brown_mushroom_block",
          "red_mushroom_block", "mushroom_stem", "sugar_cane", "bamboo"}
# Ground decorations: they sit on the real surface but would paint the map with
# flower dots, so the column colour comes from the block underneath them.
DECOR = {"dandelion", "poppy", "blue_orchid", "allium", "azure_bluet", "red_tulip",
         "orange_tulip", "white_tulip", "pink_tulip", "oxeye_daisy", "cornflower",
         "lily_of_the_valley", "wither_rose", "torchflower", "sunflower", "lilac",
         "rose_bush", "peony", "short_grass", "tall_grass", "fern", "large_fern",
         "dead_bush", "seagrass", "tall_seagrass", "snow", "glow_lichen", "cocoa",
         "sweet_berry_bush", "brown_mushroom", "red_mushroom", "kelp", "kelp_plant",
         "pointed_dripstone", "rail", "torch", "wall_torch", "ladder", "vine"}


class Reader:
    """Minimal big-endian NBT reader; only what chunk parsing needs."""

    def __init__(self, data: bytes):
        self.data = data
        self.at = 0

    def take(self, count: int) -> bytes:
        chunk = self.data[self.at:self.at + count]
        if len(chunk) != count:
            raise EOFError("truncated NBT")
        self.at += count
        return chunk

    def number(self, kind: str):
        size, fmt = {"byte": (1, ">b"), "short": (2, ">h"), "int": (4, ">i"),
                     "long": (8, ">q"), "float": (4, ">f"), "double": (8, ">d")}[kind]
        return struct.unpack(fmt, self.take(size))[0]

    def string(self) -> str:
        return self.take(struct.unpack(">H", self.take(2))[0]).decode("utf-8", "replace")

    def payload(self, kind: int):
        if kind == 1:
            return self.number("byte")
        if kind == 2:
            return self.number("short")
        if kind == 3:
            return self.number("int")
        if kind == 4:
            return self.number("long")
        if kind == 5:
            return self.number("float")
        if kind == 6:
            return self.number("double")
        if kind == 7:
            return self.take(struct.unpack(">i", self.take(4))[0])
        if kind == 8:
            return self.string()
        if kind == 9:
            element = self.take(1)[0]
            count = struct.unpack(">i", self.take(4))[0]
            return [self.payload(element) for _ in range(max(count, 0))]
        if kind == 10:
            out = {}
            while True:
                child = self.take(1)[0]
                if child == 0:
                    return out
                name = self.string()
                out[name] = self.payload(child)
        if kind == 11:
            count = struct.unpack(">i", self.take(4))[0]
            return np.frombuffer(self.take(4 * count), dtype=">i4")
        if kind == 12:
            count = struct.unpack(">i", self.take(4))[0]
            return np.frombuffer(self.take(8 * count), dtype=">i8")
        raise ValueError(f"unknown NBT tag {kind}")

    def root(self):
        if self.take(1)[0] != 10:
            raise ValueError("root must be a compound")
        self.string()
        return self.payload(10)


def read_region(path: Path):
    """Yield ``(chunk_x, chunk_z, nbt)`` for every present chunk in a region file."""
    raw = path.read_bytes()
    if len(raw) < 8192:
        return
    locations = struct.unpack(">1024I", raw[:4096])
    for index, entry in enumerate(locations):
        if not entry:
            continue
        offset, count = entry >> 8, entry & 0xFF
        start = offset * 4096
        if start + 5 > len(raw):
            continue
        length, compression = struct.unpack(">IB", raw[start:start + 5])
        body = raw[start + 5:start + 5 + length - 1]
        try:
            if compression == 2:
                body = zlib.decompress(body)
            elif compression == 1:
                body = gzip.decompress(body)
            else:
                continue
            nbt = Reader(body).root()
        except (zlib.error, EOFError, ValueError, struct.error):
            continue
        yield index % 32, index // 32, nbt


def sections(nbt: dict):
    for section in nbt.get("sections") or []:
        states = section.get("block_states") or (section.get("Palette") and
                                                 {"palette": section["Palette"], "data": section["Data"]})
        if not states:
            continue
        palette = [str(entry.get("Name", "air")) for entry in states.get("palette") or []]
        if not palette:
            continue
        yield int(section.get("Y", 0)), palette, states.get("data")


def unpack_indices(data, count: int, palette_size: int):
    """1.16+ packed palette indices: ``bits = max(4, ceil(log2(size)))``."""
    if not palette_size:
        return np.zeros(count, dtype=np.int32)
    bits = max(4, (palette_size - 1).bit_length())
    per_long = 64 // bits
    if data is None:
        return np.zeros(count, dtype=np.int32)
    longs = np.asarray(data, dtype=np.uint64)
    out = np.zeros(len(longs) * per_long, dtype=np.int32)
    mask = np.uint64((1 << bits) - 1)
    for slot in range(per_long):
        out[slot::per_long] = ((longs >> np.uint64(slot * bits)) & mask).astype(np.int32)
    return out[:count]


def chunk_surface(nbt: dict):
    """256-column ground height/block, plus a separate tree-canopy flag.

    Trees are peeled off the ground layer (the trick MCTopoSuit documents) so a
    forest does not hide the terrain a build site needs; the canopy is then
    drawn as a translucent green wash instead of replacing the ground colour.
    """
    height = np.full(256, -32768, dtype=np.int32)
    name = np.empty(256, dtype=object)
    name[:] = "air"
    canopy = np.full(256, -32768, dtype=np.int32)
    for y, palette, data in sections(nbt):
        if not palette or all(entry.endswith("air") for entry in palette):
            continue
        indices = unpack_indices(data, 4096, len(palette))
        blocks = np.array([entry.removeprefix("minecraft:") for entry in palette], dtype=object)[indices]
        solid = np.array([block not in ("air", "cave_air", "void_air") for block in blocks])
        winged = np.array([block in CANOPY for block in blocks])
        decorated = np.array([block in DECOR for block in blocks])
        for column in np.flatnonzero(solid):
            world_y = y * 16 + column // 256
            if winged[column]:
                canopy[column % 256] = max(canopy[column % 256], world_y)
                continue
            if decorated[column]:
                continue  # keep the ground block visible through the flower
            if world_y > height[column % 256]:
                height[column % 256] = world_y
                name[column % 256] = blocks[column]
    return height, name, canopy


def block_color(block: str, height: int, low: int, high: int):
    base = COLORS.get(block)
    if base is None:
        shade = 90 + int(90 * (height - low) / max(1, high - low))
        base = (shade, shade, shade)
    # Hillshade from the block's own height keeps relief readable in one image.
    lift = 0.78 + 0.42 * (height - low) / max(1, high - low)
    return tuple(min(255, max(0, int(channel * lift))) for channel in base)


def render(save: Path, dimension: str, radius_chunks: int, centre, scale: int, out: Path):
    region_dir = save / ("region" if dimension == "minecraft:overworld"
                         else f"dimensions/minecraft/{dimension.split(':')[-1]}/region")
    if not region_dir.exists():
        region_dir = save / {"minecraft:the_nether": "DIM-1", "minecraft:the_end": "DIM1"}.get(
            dimension, "region") / "region"
    if not region_dir.exists():
        raise SystemExit(f"no region directory for {dimension}: {region_dir}")
    centre_x, centre_z = centre if centre else (0, 0)
    span = radius_chunks * 16
    width_px = height_px = span * 2
    grid = np.full((height_px, width_px), -32768, dtype=np.int32)
    names = np.empty((height_px, width_px), dtype=object)
    names[:] = ""
    canopy = np.full((height_px, width_px), -32768, dtype=np.int32)
    layers = []
    for path in sorted(region_dir.glob("r.*.mca")):
        for chunk_x, chunk_z, nbt in read_region(path):
            origin_x = int(path.stem.split(".")[1]) * 32 + chunk_x
            origin_z = int(path.stem.split(".")[2]) * 32 + chunk_z
            if abs(origin_x * 16 + 8 - centre_x) > span or abs(origin_z * 16 + 8 - centre_z) > span:
                continue
            surface, block_names, tree = chunk_surface(nbt)
            if not (surface != -32768).any():
                continue
            layers.append((origin_x, origin_z, surface, block_names, tree))
    if not layers:
        raise SystemExit("no chunks found in the requested window")
    for origin_x, origin_z, surface, block_names, tree in layers:
        for column in np.flatnonzero(surface != -32768):
            x = origin_x * 16 + column % 16
            z = origin_z * 16 + column // 16
            px = x - (centre_x - span)
            pz = z - (centre_z - span)
            if not (0 <= px < width_px and 0 <= pz < height_px):
                continue
            grid[pz, px] = surface[column]
            names[pz, px] = str(block_names[column])
            canopy[pz, px] = tree[column]
    present = grid != -32768
    if not present.any():
        raise SystemExit("chunks found but no surface columns")
    low, high = int(grid[present].min()), int(grid[present].max())
    # Hillshade from a north-west light: slope on X/Z, the same idea a contour
    # map uses for relief.  It is what makes cliffs and caves reads distinguishable
    # in a single top-down frame.
    filled = np.where(present, grid, low)
    dy_dx = np.gradient(filled.astype(np.float32), axis=1)
    dy_dz = np.gradient(filled.astype(np.float32), axis=0)
    shade = np.clip(0.72 - 0.16 * dy_dx + 0.16 * dy_dz, 0.35, 1.35)
    image = np.zeros((height_px, width_px, 3), dtype=np.float32)
    flat = names[present]
    light = shade[present]
    for block in set(flat.tolist()):
        mask = flat == block
        base = np.array(COLORS.get(block, (128, 128, 128)), dtype=np.float32)
        image[present] = np.where(mask[:, None], base * light[:, None], image[present])
    alpha = np.where(present, 255, 0).astype(np.uint8)
    # Canopy wash: uniform tone scaled by how far above the ground the leaves
    # sit, so tall trees read darker without hiding the ground underneath.
    tall = canopy > -32768
    if tall.any():
        raised = np.clip((canopy[tall] - grid[tall]) / 24.0, 0, 1).astype(np.float32)
        wash = (0.42 + 0.3 * raised)[:, None]
        image[tall] = image[tall] * (1 - wash) + np.array([46, 116, 38], dtype=np.float32) * wash
    image = np.clip(image, 0, 255).astype(np.uint8)
    if scale != 1:
        image = np.repeat(np.repeat(image, scale, axis=0), scale, axis=1)
        alpha = np.repeat(np.repeat(alpha, scale, axis=0), scale, axis=1)
    rgba = np.dstack([image, alpha])
    write_png(out, rgba)
    return {"out": str(out), "size": [int(rgba.shape[1]), int(rgba.shape[0])],
            "chunks": len(layers), "height_range": [low, high],
            "canopy_columns": int(tall.sum()), "columns": int(present.sum())}


def write_png(path: Path, rgba: np.ndarray):
    """Write RGBA8 PNG with zlib only (no Pillow dependency)."""
    height, width = rgba.shape[:2]
    raw = b"".join(b"\x00" + rgba[row].tobytes() for row in range(height))

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (struct.pack(">I", len(payload)) + tag + payload +
                struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))

    png = (b"\x89PNG\r\n\x1a\n" +
           chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)) +
           chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))
    path.write_bytes(png)


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('save', type=Path, help='Directory holding level.dat')
    cli.add_argument('out', type=Path)
    cli.add_argument('--dimension', default='minecraft:overworld')
    cli.add_argument('--radius-chunks', type=int, default=12)
    cli.add_argument('--centre', type=int, nargs=2, metavar=('X', 'Z'))
    cli.add_argument('--scale', type=int, default=2)
    args = cli.parse_args()
    started = time.monotonic()
    report = render(args.save, args.dimension, args.radius_chunks, args.centre, args.scale, args.out)
    report['seconds'] = round(time.monotonic() - started, 3)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
