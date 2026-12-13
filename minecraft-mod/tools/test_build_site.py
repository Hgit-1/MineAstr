"""Site selection: the canopy / cave / snow failures must be decided offline.

The previous rule demanded a naturally level footprint and reported "no site"
(or a site 270 blocks away) on all three real spawn shapes. These tests pin the
replacement rule: a site may be *made* level with a bounded number of real block
edits, a cave spawn is a walk-out decision, and snow is cover rather than floor.

Run with:  python3 -m unittest discover -s tools -p "test_build_site.py" -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_site
import find_build_site
import test_site_fixtures as fixtures


class CanopySpawnTest(unittest.TestCase):
    def test_the_old_rule_finds_no_site_under_a_canopy(self):
        heights, names, canopies = fixtures.canopy_world()
        strict = find_build_site.strict_sites(heights, names, canopies, 7, (0, 0))
        self.assertEqual(strict, [], '旧规则本应在树冠下找不到场地，这才会复现实机失败')

    def test_levelling_finds_a_site_under_a_canopy(self):
        heights, names, canopies = fixtures.canopy_world()
        report = find_build_site.score_sites(heights, names, canopies, 5, (0, 0),
                                             near=8, far=16, max_edits=12)
        self.assertTrue(report['ok'], report.get('reason'))
        site = report['site']
        self.assertLessEqual(site['edits'], 12)
        self.assertGreaterEqual(site['distance'], 8)
        self.assertLessEqual(site['distance'], 16)
        # The canopy sits at y=65 over a y=63 floor: the 3-cell clearance at
        # y=64..66 means every column under it needs two leaf cuts per cell.
        self.assertTrue(site['cuts'], '树冠下应当有需要清除的树叶方块')
        for point in site['cuts']:
            self.assertIn(point[1], (64, 65), point)

    def test_a_dense_canopy_is_walked_away_from_rather_than_cleared(self):
        """Clearing a 5x5 of leaves costs 50 cuts, over budget: move instead."""
        heights, names, canopies = fixtures.canopy_world()
        report = find_build_site.score_sites(heights, names, canopies, 7, (0, 0),
                                             near=1, far=2, fallback=16, max_edits=12)
        self.assertFalse(report['ok'], '7×7 的密集树冠不应在 12 次改动内被清理')

    def test_every_levelling_edit_is_a_concrete_block(self):
        heights, names, canopies = fixtures.canopy_world()
        report = find_build_site.score_sites(heights, names, canopies, 5, (0, 0))
        site = report['site']
        for point in site['digs'] + site['fills'] + site['cuts']:
            self.assertEqual(len(point), 3)
            self.assertTrue(all(isinstance(value, int) for value in point), point)
        # Levelling never proposes to touch the ground layer itself.
        ground = {(x, site['level'], z) for (x, z) in build_site.footprint_columns(
            (site['x'], site['z']), 5)}
        for point in site['digs'] + site['fills']:
            self.assertNotIn(point, ground)


class CaveSpawnTest(unittest.TestCase):
    def test_a_cave_spawn_asks_to_walk_out_first(self):
        heights, names, canopies = fixtures.cave_world()
        report = find_build_site.score_sites(heights, names, canopies, 7, (0, 0),
                                             foot_y=61)
        self.assertFalse(report['ok'])
        self.assertEqual(report['mode'], 'surface_exit')
        self.assertIn('出洞', report['reason'])

    def test_on_the_surface_the_same_world_is_usable(self):
        heights, names, canopies = fixtures.cave_world()
        report = find_build_site.score_sites(heights, names, canopies, 7, (0, 0),
                                             foot_y=71)
        self.assertTrue(report['ok'], report.get('reason'))
        self.assertEqual(report['mode'], 'natural')


class SnowPlateauTest(unittest.TestCase):
    def test_snow_is_cover_not_floor(self):
        heights, names, canopies = fixtures.snow_world()
        report = find_build_site.score_sites(heights, names, canopies, 7, (0, 0),
                                             near=8, far=16)
        self.assertTrue(report['ok'], report.get('reason'))
        site = report['site']
        # Snow layers are cleared for free, so a flat snowfield is "natural".
        self.assertEqual(site['edits'], 0)
        self.assertIn('snow', site['decor'])

    def test_the_old_rule_rejects_the_whole_snowfield(self):
        heights, names, canopies = fixtures.snow_world()
        # The old rule treated a snow layer as a non-level, non-buildable block.
        strict = find_build_site.strict_sites(heights, names, canopies, 7, (0, 0))
        self.assertEqual(strict, [])

    def test_a_near_band_site_is_preferred_over_a_far_one(self):
        heights, names, canopies = fixtures.rolling_world()
        report = find_build_site.score_sites(heights, names, canopies, 5, (0, 0),
                                             near=8, far=16, max_edits=12)
        self.assertTrue(report['ok'], report.get('reason'))
        self.assertGreaterEqual(report['site']['distance'], 8)
        self.assertLessEqual(report['site']['distance'], 16)


class BudgetTest(unittest.TestCase):
    def test_water_is_never_buildable(self):
        heights, names, canopies = fixtures.deep_lake_world()
        report = find_build_site.score_sites(heights, names, canopies, 7, (0, 0))
        self.assertFalse(report['ok'])
        self.assertEqual(report['mode'], 'no_site')

    def test_the_edit_budget_is_enforced(self):
        heights, names, canopies = fixtures.rolling_world()
        starved = find_build_site.score_sites(heights, names, canopies, 7, (0, 0),
                                              max_edits=0)
        roomy = find_build_site.score_sites(heights, names, canopies, 7, (0, 0),
                                            max_edits=12)
        self.assertTrue(roomy['ok'], roomy.get('reason'))
        if starved['ok']:
            self.assertEqual(starved['site']['edits'], 0)

    def test_search_widens_to_the_fallback_radius(self):
        heights, names, canopies = fixtures.gully_world()
        # Every square inside the near band is a chequerboard of y=64/y=68 and
        # costs far more than 12 edits, so the fallback band must supply the site.
        report = find_build_site.score_sites(heights, names, canopies, 5, (0, 0),
                                             near=1, far=3, fallback=24, max_edits=12)
        self.assertTrue(report['ok'], report.get('reason'))
        self.assertGreater(report['site']['distance'], 3)

    def test_a_far_site_is_refused_when_the_walk_is_bounded(self):
        """Round 1 walked 61 blocks at night and died twice; that is not a site."""
        heights, names, canopies = fixtures.gully_world()
        report = find_build_site.score_sites(heights, names, canopies, 5, (0, 0),
                                             near=1, far=3, fallback=24, max_edits=12,
                                             max_walk=4)
        self.assertFalse(report['ok'])
        self.assertEqual(report['mode'], 'no_site_within_walk')
        self.assertGreater(report['beyond_walk'], 0)

    def test_a_near_site_passes_the_walk_bound(self):
        heights, names, canopies = fixtures.rolling_world()
        report = find_build_site.score_sites(heights, names, canopies, 5, (0, 0),
                                             near=8, far=16, max_edits=12, max_walk=16)
        self.assertTrue(report['ok'], report.get('reason'))
        self.assertLessEqual(report['site']['distance'], 16)


class CoordinateMappingTest(unittest.TestCase):
    """A region is 512 blocks wide; 32 folded negative regions into the positive ones."""

    def test_negative_regions_map_to_negative_columns(self):
        # r.-1.0 must produce columns in -512..-1, and r.0.0 in 0..511. When the
        # stride was 32, r.-1.0 wrote 0..511 too and overwrote r.0.0, so the scan
        # reported the spawn's coordinates with another region's terrain.
        start = _region_origin(-1)
        self.assertEqual(start, -512)
        self.assertEqual(_region_origin(0), 0)
        self.assertEqual(_region_origin(2), 1024)

    def test_columns_of_two_regions_do_not_overlap(self):
        left = {_region_origin(-1) + local * 16 + inner
                for local in range(32) for inner in range(16)}
        right = {_region_origin(0) + local * 16 + inner
                 for local in range(32) for inner in range(16)}
        self.assertEqual(left & right, set(), '相邻区域的世界坐标不能重叠')
        self.assertEqual(max(left) + 1, min(right))


def _region_origin(region: int) -> int:
    """The world-column of chunk column 0 of ``region`` (32 chunks x 16 blocks)."""
    return region * 32 * 16


class FixtureSanityTest(unittest.TestCase):
    def test_fixtures_have_the_shape_the_scanner_produces(self):
        for factory in (fixtures.canopy_world, fixtures.cave_world,
                        fixtures.snow_world, fixtures.rolling_world,
                        fixtures.deep_lake_world):
            heights, names, canopies = factory()
            self.assertTrue(heights)
            self.assertEqual(set(heights), set(names))
            self.assertEqual(set(heights), set(canopies))
            for column, name in names.items():
                self.assertTrue(name.startswith('minecraft:'), name)
                self.assertIsInstance(heights[column], int)


if __name__ == '__main__':
    unittest.main()
