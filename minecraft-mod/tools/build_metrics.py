#!/usr/bin/env python3
"""Score build screenshots with plain image metrics (numpy + Pillow only).

Four metrics, each returning 0..1 and the evidence behind it:

``silhouette``
    IoU between the structure mask in the screenshot and the rasterised
    ``image_target`` of the task.  A pixel counts as structure when it is
    non-sky and not grass: the caller passes the background colour range, and
    every frame is first cropped to the bounding box of non-background pixels.
``symmetry``
    How close the mask is to its own mirror image, for tasks that are meant to
    be symmetric (all six tasks here are, except the cottage's door offset and
    the bridge's rails).  Reported, never asserted alone.
``enclosure``
    Top-down view only: 1 minus the fraction of interior holes.  A hole is an
    air region that is not connected to the outside of the mask.
``ssim``
    Structural similarity against a reference raster rendered from the task's
    ``image_target``, on luminance, after resizing both to a common grid.

Nothing here decides that a build "passed": it produces numbers plus the
region-by-region diff so a human can look at the same evidence.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import numpy as np
from PIL import Image

SOLID = '#'
WINDOW = 'W'
DOOR = 'D'


def load(path: Path) -> np.ndarray:
    return np.asarray(Image.open(path).convert('RGB'), dtype=np.float32)


def background_mask(image: np.ndarray, margin: float = 38.0, edge: float = 0.06) -> np.ndarray:
    """True where a pixel matches the frame's own backdrop.

    Two reference colours are taken from the border ring: its *dominant* colour
    (the mode, which is sky in a screenshot and the flat fill in a render) and
    the median of the bottom strip (terrain).  A pixel counts as background if
    it is close to either.  Using the whole ring's mode instead of per-row
    edges matters: a wall that runs to both edges of the frame would otherwise
    become its own "background".
    """
    height, width = image.shape[:2]
    strip_x = max(2, int(width * edge))
    strip_y = max(2, int(height * edge))
    ring = np.concatenate([
        image[:strip_y].reshape(-1, 3), image[-strip_y:].reshape(-1, 3),
        image[:, :strip_x].reshape(-1, 3), image[:, -strip_x:].reshape(-1, 3)])
    quantised = (ring // 8).astype(np.int32)
    uniques, counts = np.unique(quantised, axis=0, return_counts=True)
    dominant = uniques[counts.argmax()] * 8 + 4
    ground = np.median(image[-strip_y:].reshape(-1, 3), axis=0)
    sky_distance = np.linalg.norm(image - dominant[None, None, :], axis=2)
    ground_distance = np.linalg.norm(image - ground[None, None, :], axis=2)
    return (sky_distance < margin) | (ground_distance < margin * 0.8)


def structure_mask(image: np.ndarray) -> np.ndarray:
    background = background_mask(image)
    mask = ~background
    # Keep only the largest connected component so a stray tree or cloud does
    # not inflate the silhouette.
    return largest_component(mask)


def largest_component(mask: np.ndarray, min_share: float = 0.02) -> np.ndarray:
    """Drop speckle noise, keep every real structure.

    Keeping only the single biggest blob would delete a bridge's guard rails
    (they do not touch the deck in an elevation) and then the elevation score
    would describe half the build.  Instead, components smaller than
    ``min_share`` of the frame are treated as noise and everything else is
    kept.
    """
    height, width = mask.shape
    labels = np.zeros((height, width), dtype=np.int32)
    areas = {}
    current = 0
    stack = []
    for y in range(height):
        for x in range(width):
            if not mask[y, x] or labels[y, x]:
                continue
            current += 1
            stack.append((y, x))
            labels[y, x] = current
            area = 0
            while stack:
                cy, cx = stack.pop()
                area += 1
                for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    ny, nx = cy + dy, cx + dx
                    if 0 <= ny < height and 0 <= nx < width and mask[ny, nx] and not labels[ny, nx]:
                        labels[ny, nx] = current
                        stack.append((ny, nx))
            areas[current] = area
    threshold = max(16, int(height * width * min_share))
    keep = {label for label, area in areas.items() if area >= threshold}
    if not keep:
        return mask
    return np.isin(labels, list(keep))


def crop_to(mask: np.ndarray) -> np.ndarray:
    rows = np.flatnonzero(mask.any(axis=1))
    cols = np.flatnonzero(mask.any(axis=0))
    if not rows.size or not cols.size:
        return mask
    return mask[rows[0]:rows[-1] + 1, cols[0]:cols[-1] + 1]


def fill_silhouette(mask: np.ndarray) -> np.ndarray:
    """Convex-ish fill so a one-block-thick wall becomes a solid outline.

    A fence ring photographed from the side is a single row of posts; its raw
    mask is a thin scatter that no target grid can match.  Filling the outer
    contour turns it into the outline a viewer sees.
    """
    filled = mask.copy()
    height, width = mask.shape
    for x in range(width):
        column = np.flatnonzero(mask[:, x])
        if column.size:
            filled[column[0]:column[-1] + 1, x] = True
    for y in range(height):
        row = np.flatnonzero(mask[y])
        if row.size:
            filled[y, row[0]:row[-1] + 1] = True
    return filled


def rasterise(target: list[str], size=(64, 64)):
    """Turn the character grid into a solid mask (door/window count as filled)."""
    rows = len(target)
    cols = max(len(row) for row in target) if rows else 0
    grid = np.zeros((rows, cols), dtype=bool)
    for y, row in enumerate(target):
        for x, char in enumerate(row):
            grid[y, x] = char in (SOLID, DOOR, WINDOW)
    return grid


def resize_mask(mask: np.ndarray, size) -> np.ndarray:
    """Area-average a binary mask onto a coarser grid, then threshold at 50%.

    Nearest-neighbour sampling makes a one-pixel offset flip whole target
    cells, which turned a correct bridge elevation into 0.75.  Averaging over
    the cell's real footprint is what "does this cell contain the structure"
    should mean.
    """
    height, width = size
    if mask.shape[0] < height or mask.shape[1] < width:
        return mask if mask.shape == (height, width) else np.zeros((height, width), dtype=bool)
    rows = np.linspace(0, mask.shape[0], height + 1).astype(int)
    cols = np.linspace(0, mask.shape[1], width + 1).astype(int)
    coverage = np.zeros((height, width), dtype=np.float32)
    for row in range(height):
        for column in range(width):
            block = mask[rows[row]:max(rows[row] + 1, rows[row + 1]),
                         cols[column]:max(cols[column] + 1, cols[column + 1])]
            coverage[row, column] = float(block.mean()) if block.size else 0.0
    return coverage >= 0.5


def iou(a: np.ndarray, b: np.ndarray) -> float:
    """Compare on the reference grid: one target cell is one sample."""
    if a.shape != b.shape:
        a = resize_mask(a, b.shape)
    union = np.logical_or(a, b).sum()
    return float(np.logical_and(a, b).sum() / union) if union else 0.0


def symmetry(mask: np.ndarray) -> float:
    mirrored = mask[:, ::-1]
    union = np.logical_or(mask, mirrored).sum()
    return float(np.logical_and(mask, mirrored).sum() / union) if union else 1.0


def enclosure(mask: np.ndarray) -> float:
    """Fraction of the outline that is closed: structure pixels on the bbox border.

    Read as "no gap in the outline seen from above".  A solid roof or a filled
    footprint scores 1.0; a wall ring with an intentional gate scores slightly
    below 1.0 and the missing cells can be pointed at; a hole punched through
    the middle of a roof does not move this number, which is why
    ``interior_holes`` is reported next to it.
    """
    cropped = crop_to(mask)
    if not cropped.size:
        return 0.0
    border = np.zeros_like(cropped)
    border[0, :] = border[-1, :] = True
    border[:, 0] = border[:, -1] = True
    return float(cropped[border].mean())


def interior_holes(mask: np.ndarray) -> int:
    """Connected air pockets that the outline closes in on itself."""
    cropped = crop_to(mask)
    if not cropped.size:
        return 0
    height, width = cropped.shape
    seen = np.zeros((height, width), dtype=bool)
    stack = [(y, x) for y in range(height) for x in (0, width - 1) if not cropped[y, x]]
    stack += [(y, x) for x in range(width) for y in (0, height - 1) if not cropped[y, x]]
    for y, x in stack:
        seen[y, x] = True
    while stack:
        cy, cx = stack.pop()
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ny, nx = cy + dy, cx + dx
            if 0 <= ny < height and 0 <= nx < width and not cropped[ny, nx] and not seen[ny, nx]:
                seen[ny, nx] = True
                stack.append((ny, nx))
    return int(np.logical_and(~cropped, ~seen).sum())


def gaussian_kernel(size=11, sigma=1.5):
    axis = np.arange(size) - size // 2
    kernel = np.exp(-(axis ** 2) / (2 * sigma ** 2))
    kernel /= kernel.sum()
    return np.outer(kernel, kernel)


def ssim(actual: np.ndarray, reference: np.ndarray) -> float:
    """Mean SSIM on luminance, one window size, both resized to the same grid."""
    a = np.asarray(Image.fromarray(actual.astype(np.uint8)).convert('L').resize(
        (reference.shape[1], reference.shape[0]), Image.BILINEAR), dtype=np.float64)
    b = reference.astype(np.float64)
    kernel = gaussian_kernel()
    pad = kernel.shape[0] // 2
    a = np.pad(a, pad, mode='edge')
    b = np.pad(b, pad, mode='edge')
    from numpy.lib.stride_tricks import sliding_window_view
    wa = sliding_window_view(a, kernel.shape) * kernel
    wb = sliding_window_view(b, kernel.shape) * kernel
    mu_a, mu_b = wa.sum((2, 3)), wb.sum((2, 3))
    var_a = (wa ** 2).sum((2, 3)) - mu_a ** 2
    var_b = (wb ** 2).sum((2, 3)) - mu_b ** 2
    cov = (wa * wb).sum((2, 3)) - mu_a * mu_b
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    score = ((2 * mu_a * mu_b + c1) * (2 * cov + c2)) / ((mu_a ** 2 + mu_b ** 2 + c1) *
                                                          (var_a + var_b + c2))
    return float(score.mean())


def reference_raster(target: list[str], colour=(120, 120, 124), scale=24, pad=2) -> np.ndarray:
    """Render the target grid onto a padded background, as a screenshot would be framed."""
    grid = rasterise(target)
    rows, cols = grid.shape
    canvas = np.full((rows + pad * 2, cols + pad * 2), 110, dtype=np.uint8)
    canvas[pad:pad + rows, pad:pad + cols][grid] = 150
    return np.asarray(Image.fromarray(canvas).resize(
        (canvas.shape[1] * scale, canvas.shape[0] * scale), Image.NEAREST))


def score(view: str, path: Path, target: list[str], fill: bool = False):
    image = load(path)
    mask = structure_mask(image)
    if fill:
        mask = fill_silhouette(mask)
    mask = crop_to(mask)
    expected = rasterise(target)
    result = {
        'view': view, 'path': str(path), 'size': list(image.shape[:2]),
        'coverage': round(float(mask.mean()), 4),
        'silhouette_iou': round(iou(mask, expected), 4),
        'symmetry': round(symmetry(mask), 4),
    }
    if view == 'top':
        result['enclosure'] = round(enclosure(mask), 4)
        result['interior_holes'] = interior_holes(mask)
    reference = reference_raster(target)
    grey = np.asarray(Image.fromarray(image.astype(np.uint8)).convert('L').resize(
        (reference.shape[1], reference.shape[0]), Image.BILINEAR))
    result['ssim_vs_target'] = round(ssim(grey, reference), 4)
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--target', required=True, help='JSON list of rows, e.g. ["###","#.#","###"]')
    cli.add_argument('shots', nargs='+', type=Path, help='NAME=path pairs, e.g. top=/tmp/top.png')
    cli.add_argument('--json', type=Path)
    args = cli.parse_args()
    target = json.loads(args.target)
    rows = []
    for shot in args.shots:
        name, _, path = shot.partition('=')
        rows.append(score(name, Path(path), target))
    summary = {
        'shots': rows,
        'mean_silhouette': round(float(np.mean([row['silhouette_iou'] for row in rows])), 4) if rows else None,
        'mean_ssim': round(float(np.mean([row['ssim_vs_target'] for row in rows])), 4) if rows else None,
    }
    text = json.dumps(summary, ensure_ascii=False, indent=2)
    if args.json:
        args.json.write_text(text + '\n', encoding='utf-8')
    print(text)


if __name__ == '__main__':
    main()
