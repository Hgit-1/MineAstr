"""Reproducible site-selection samples: canopy spawn, cave spawn, snow plateau.

Each fixture is a tiny **fake block grid** in exactly the shape
``tools/find_build_site.py`` works with — ``heights[(x, z)] -> y``,
``names[(x, z)] -> "minecraft:block"``, ``canopies[(x, z)] -> y`` — so the test
suite can assert site selection without a save, a client or a region file.

The three shapes are the real failures from the build report, reduced to their
minimum:

``canopy``
    Every column under an acacia canopy. The old rule needs a footprint with no
    canopy at or above the ground and finds nothing; the levelling rule finds
    several sites and pays a handful of leaf cuts for one.

``cave``
    The Bot is at y=61 and the scan reports the surface at y=70. No surface
    column is a local site; the answer must be ``surface_exit``.

``snow``
    A plateau of snow layers with the nearest *naturally* level grass ~270
    blocks away. The snow is cover, not floor, so the level under it is usable
    and clearing the layers is free.
"""
from __future__ import annotations


def _grid(span, height, block):
    heights, names = {}, {}
    for x in range(-span, span + 1):
        for z in range(-span, span + 1):
            heights[(x, z)] = height
            names[(x, z)] = f'minecraft:{block}'
    return heights, names


def canopy_world(span: int = 20):
    """Grass at y=63 with a low acacia canopy (leaves at y=64–65) over the Bot.

    This is the real shape of save ``New World (88)``: the trunk column reports
    the log as its surface, and the leaves sit right in the three cells a plan
    wants above the floor. A few columns further out are open, which is what a
    Bot should walk to when clearing the near ones would cost too many cuts.
    """
    heights, names = _grid(span, 63, 'grass_block')
    canopies = {column: -32768 for column in heights}
    # A low, dense canopy over a wide square around the Bot: this is why the old
    # "no canopy above the ground" rule found nothing at all here.
    for x in range(-15, 16):
        for z in range(-15, 16):
            canopies[(x, z)] = 65
    for (x, z) in [(0, 0), (3, 2), (-2, 3), (9, -7), (-11, 6)]:
        names[(x, z)] = 'minecraft:acacia_log'
        heights[(x, z)] = 65
        canopies[(x, z)] = 65
    return heights, names, canopies


def cave_world(span: int = 20):
    """The scanned surface is the plateau at y=70; the Bot stands at y=61."""
    heights, names = _grid(span, 70, 'stone')
    canopies = {column: -32768 for column in heights}
    return heights, names, canopies


def snow_world(span: int = 20, plateau_height: int = 126):
    """A snow-covered plateau; the level beneath the snow layer is flat grass."""
    heights, names = _grid(span, plateau_height, 'snow')
    canopies = {column: -32768 for column in heights}
    return heights, names, canopies


def rolling_world(span: int = 20):
    """Gentle 1-block steps around the Bot: the near band has no level square,
    but levelling makes one for a small cost."""
    heights, names = {}, {}
    for x in range(-span, span + 1):
        for z in range(-span, span + 1):
            heights[(x, z)] = 64 + (1 if x > 4 else 0) + (1 if z < -6 else 0)
            names[(x, z)] = 'minecraft:grass_block'
    canopies = {column: -32768 for column in heights}
    return heights, names, canopies


def deep_lake_world(span: int = 20):
    """Flat water everywhere: no site is possible without draining it."""
    heights, names = _grid(span, 62, 'water')
    canopies = {column: -32768 for column in heights}
    return heights, names, canopies


def gully_world(span: int = 20):
    """Rough, alternating ground out to radius 8; open flat grass beyond.

    This is the "the only affordable site is away from here" shape: every square
    within the near band costs far more than 12 edits, so the fallback band has
    to supply the site. It is the same decision as the snow plateau's long walk,
    reduced to a distance a test can assert on.
    """
    heights, names = _grid(span, 63, 'grass_block')
    canopies = {column: -32768 for column in heights}
    for x in range(-8, 9):
        for z in range(-8, 9):
            heights[(x, z)] = 64 if (x + z) % 2 == 0 else 68
            names[(x, z)] = 'minecraft:stone'
    return heights, names, canopies
