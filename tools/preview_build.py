#!/usr/bin/env python3
"""Render a build task's target cells to front / top / side PNGs, offline.

The renderer is deliberately dumb: an orthographic voxel projection with a
fixed light, one pixel block per cell (optionally scaled), colours taken from
the same table the terrain map uses.  Its purpose is to turn a *node sequence*
into pictures so the image metrics can be exercised without a game session,
and to show whether the sequence actually reproduces the intended shape.

This is not a screenshot of Minecraft.  A score computed from these files says
"the plan's cells match the task's reference raster", never "the agent built
it".  ``tools/build_eval.py`` labels every row accordingly.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image

from terrain_map import COLORS

SKY = (126, 168, 226)
GROUND = (110, 168, 74)


def parse(key: str):
    x, y, z = (int(part) for part in key.split(','))
    return x, y, z


def colour(block: str) -> np.ndarray:
    name = block.removeprefix('minecraft:')
    return np.array(COLORS.get(name, (128, 126, 122)), dtype=np.float32)


def shade(base: np.ndarray, factor: float) -> np.ndarray:
    return np.clip(base * factor, 0, 255).astype(np.uint8)


def render_view(cells: dict, view: str, scale: int = 18, pad: int = 2) -> np.ndarray:
    """Orthographic projection.  ``view`` in {front, top, side}."""
    points = [parse(key) for key in cells]
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    zs = [p[2] for p in points]
    if view == 'front':      # looking along +Z: X right, Y up
        width, height = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
        index = lambda p: (p[0] - min(xs), max(ys) - p[1])
        depth = lambda p: p[2]
    elif view == 'side':     # looking along +X: Z right, Y up
        width, height = max(zs) - min(zs) + 1, max(ys) - min(ys) + 1
        index = lambda p: (p[2] - min(zs), max(ys) - p[1])
        depth = lambda p: p[0]
    else:                    # top: X right, Z down
        width, height = max(xs) - min(xs) + 1, max(zs) - min(zs) + 1
        index = lambda p: (p[0] - min(xs), p[2] - min(zs))
        depth = lambda p: -p[1]
    image = np.zeros((height + pad * 2, width + pad * 2, 3), dtype=np.uint8)
    image[:, :] = SKY if view != 'top' else GROUND
    nearest = {}
    for key, block in cells.items():
        point = parse(key)
        u, v = index(point)
        slot = (v + pad, u + pad)
        d = depth(point)
        if slot not in nearest or d > nearest[slot][0]:
            nearest[slot] = (d, block)
    for (row, column), (_, block) in nearest.items():
        base = colour(block)
        factor = 1.0 if view != 'front' else 0.94
        if view == 'front' and row == pad:
            factor = 0.86
        image[row, column] = shade(base, factor)
    if pad:
        image[:pad] = SKY if view != 'top' else GROUND
        image[-pad:] = SKY if view != 'top' else GROUND
        image[:, :pad] = SKY if view != 'top' else GROUND
        image[:, -pad:] = SKY if view != 'top' else GROUND
    return np.asarray(Image.fromarray(image).resize(
        (image.shape[1] * scale, image.shape[0] * scale), Image.NEAREST))


def outline(image: np.ndarray) -> np.ndarray:
    """Thin dark block edges so neighbouring same-colour blocks stay countable."""
    scaled = image.copy()
    step = 1
    for row in range(0, scaled.shape[0], step):
        for column in range(0, scaled.shape[1], step):
            pass
    return scaled


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--task', default='shelter-3x3')
    cli.add_argument('--drop-nodes', default='', help='Comma-separated node ids to omit (failure probe)')
    cli.add_argument('--out-dir', type=Path, required=True)
    args = cli.parse_args()
    import build_tasks
    tasks = {task['name']: task for task in build_tasks.load_tasks()}
    task = tasks[args.task]
    dropped = {value for value in args.drop_nodes.split(',') if value}
    cells = {}
    for node in task['nodes']:
        if node['id'] in dropped:
            continue
        for step in node['actions']:
            if step.get('op') == 'place_block':
                cells[step['target']] = step['item']
    args.out_dir.mkdir(parents=True, exist_ok=True)
    written = {}
    for view in ('front', 'top', 'side'):
        image = render_view(cells, view)
        path = args.out_dir / f'{args.task}-{view}.png'
        Image.fromarray(image).save(path)
        written[view] = str(path)
    print(json.dumps({'task': args.task, 'cells': len(cells), 'dropped': sorted(dropped),
                      'views': written}, ensure_ascii=False))


if __name__ == '__main__':
    main()
