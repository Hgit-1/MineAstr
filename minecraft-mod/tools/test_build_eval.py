"""Offline build-capability checks: task legality, evidence rules, image metrics."""
from __future__ import annotations

import math
from pathlib import Path
import sys
import unittest

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_metrics
import build_tasks
import preview_build


class TaskTableTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.blocks, cls.items = build_tasks.registry()
        cls.tasks = build_tasks.load_tasks()

    def test_every_task_uses_only_whitelisted_actions(self):
        for task in self.tasks:
            for node in task['nodes']:
                for step in node['actions']:
                    self.assertIn(step['op'], {'goto', 'place_block', 'dig_block'},
                                  f'{task["name"]}/{node["id"]}')

    def test_every_block_exists_in_the_1211_registry(self):
        for task in self.tasks:
            for key, block in task['cells'].items():
                self.assertIn(block.replace('minecraft:', ''), self.blocks,
                              f'{task["name"]} 引用了不存在的方块 {block}')
                self.assertIn(block.replace('minecraft:', ''), self.items,
                              f'{task["name"]} 的 {block} 不是可持有物品')

    def test_sequences_validate_against_real_block_data(self):
        for task in self.tasks:
            self.assertEqual(build_tasks.validate_task(task, self.blocks, self.items), [],
                             task['name'])

    def test_material_budget_matches_the_place_actions(self):
        for task in self.tasks:
            needed = {}
            for node in task['nodes']:
                for step in node['actions']:
                    if step['op'] == 'place_block':
                        needed[step['item']] = needed.get(step['item'], 0) + 1
            for item, count in needed.items():
                self.assertGreaterEqual(task['inventory'].get(item, 0), count, task['name'])

    def test_unknown_block_is_rejected(self):
        task = build_tasks.build_3x3_shelter()
        task['nodes'][1]['actions'][0]['item'] = 'minecraft:unobtainium'
        problems = build_tasks.validate_task(task, self.blocks, self.items)
        self.assertTrue(any('unobtainium' in problem for problem in problems))

    def test_walk_budget_is_enforced(self):
        task = build_tasks.build_3x3_shelter()
        task['nodes'][1]['actions'].append({'op': 'goto', 'target': '400,64,400'})
        problems = build_tasks.validate_task(task, self.blocks, self.items)
        self.assertTrue(any('步行' in problem for problem in problems))


class EvidenceRuleTest(unittest.TestCase):
    """The completion rule must reject a build that is missing any single node."""

    @classmethod
    def setUpClass(cls):
        cls.blocks, _ = build_tasks.registry()

    def test_complete_tasks_pass_their_own_rule(self):
        for task in build_tasks.load_tasks():
            self.assertEqual(build_tasks.structural_report(task, self.blocks)['problems'], [],
                             task['name'])

    def test_dropping_any_placing_node_is_caught(self):
        missed = []
        for template in build_tasks.load_tasks():
            for node in template['nodes']:
                removed = {step['target'] for step in node['actions'] if step['op'] == 'place_block'}
                if not removed:
                    continue
                task = next(item for item in build_tasks.load_tasks()
                            if item['name'] == template['name'])
                task['cells'] = {key: value for key, value in task['cells'].items()
                                 if key not in removed}
                report = build_tasks.structural_report(task, self.blocks)
                if not report['problems']:
                    missed.append(f'{template["name"]}-{node["id"]}')
        self.assertEqual(missed, [])

    def test_a_single_missing_wall_block_is_named(self):
        task = build_tasks.build_3x3_shelter()
        task['cells'].pop('2,64,2')
        problems = build_tasks.structural_report(task, self.blocks)['problems']
        self.assertTrue(any('周围缺' in problem for problem in problems))

    def test_shelter_roof_layer_is_checked_explicitly(self):
        task = build_tasks.build_3x3_shelter()
        task['cells'] = {key: value for key, value in task['cells'].items()
                         if key.split(',')[1] != '65'}
        problems = build_tasks.structural_report(task, self.blocks)['problems']
        self.assertTrue(any('上方没有顶' in problem for problem in problems))

    def test_removing_a_rail_column_is_named(self):
        task = build_tasks.build_bridge()
        task['cells'].pop('3,67,-1')
        problems = build_tasks.structural_report(task, self.blocks)['problems']
        self.assertTrue(any('护栏缺口' in problem for problem in problems))


class ImageMetricTest(unittest.TestCase):
    def _image(self, rows, block=(140, 120, 96), sky=(126, 168, 226), ground=(110, 168, 74),
               scale=24, pad=2):
        grid = build_metrics.rasterise(rows)
        canvas = np.zeros((grid.shape[0] + pad * 2, grid.shape[1] + pad * 2, 3), dtype=np.uint8)
        canvas[:, :] = sky
        canvas[-pad:] = ground
        canvas[pad:pad + grid.shape[0], pad:pad + grid.shape[1]][grid] = block
        return Image.fromarray(np.repeat(np.repeat(canvas, scale, axis=0), scale, axis=1))

    def test_perfect_match_scores_one(self):
        target = ['###', '#.#', '###']
        image = self._image(target)
        with self.subTest():
            import tempfile
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / 'perfect.png'
                image.save(path)
                score = build_metrics.score('front', path, target)
        self.assertEqual(score['silhouette_iou'], 1.0)
        self.assertEqual(score['symmetry'], 1.0)
        self.assertGreater(score['ssim_vs_target'], 0.85)

    def test_a_missing_corner_lowers_the_scores(self):
        target = ['###', '#.#', '###']
        broken = ['.##', '#.#', '###']
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'broken.png'
            self._image(broken).save(path)
            score = build_metrics.score('front', path, target)
            reference = Path(directory) / 'reference.png'
            self._image(target).save(reference)
            perfect = build_metrics.score('front', reference, target)
        self.assertLess(score['silhouette_iou'], perfect['silhouette_iou'])
        self.assertLess(score['symmetry'], perfect['symmetry'])

    def test_enclosure_and_holes_describe_different_defects(self):
        solid = ['###', '###', '###']
        roof_hole = ['###', '#.#', '###']
        open_side = ['###', '#..', '###']
        solid_mask = build_metrics.rasterise(solid)
        hole_mask = build_metrics.rasterise(roof_hole)
        open_mask = build_metrics.rasterise(open_side)
        # A hole punched in the middle keeps the outline closed but leaves an
        # interior pocket; a missing side cell keeps no pocket but opens the outline.
        self.assertEqual(build_metrics.enclosure(hole_mask), 1.0)
        self.assertEqual(build_metrics.interior_holes(hole_mask), 1)
        self.assertLess(build_metrics.enclosure(open_mask), 1.0)
        self.assertEqual(build_metrics.interior_holes(open_mask), 0)
        self.assertEqual(build_metrics.interior_holes(solid_mask), 0)

    def test_missing_floor_is_caught_on_the_cottage(self):
        blocks, _ = build_tasks.registry()
        task = build_tasks.build_cottage()
        slab = {key for key in task['cells'] if key.endswith(',69,') or key.split(',')[1] == '69'}
        task['cells'] = {key: value for key, value in task['cells'].items()
                         if key.split(',')[1] != '69'}
        self.assertTrue(task['cells'])
        problems = build_tasks.structural_report(task, blocks)['problems']
        self.assertTrue(any('地基' in problem for problem in problems))


class PreviewRenderTest(unittest.TestCase):
    def test_rendered_views_match_their_own_projection(self):
        import tempfile
        for task in build_tasks.load_tasks():
            targets = build_tasks.projection_targets(task)
            cells = {step['target']: step['item']
                     for node in task['nodes'] for step in node['actions']
                     if step['op'] == 'place_block'}
            with tempfile.TemporaryDirectory() as directory:
                for view in ('front', 'top', 'side'):
                    path = Path(directory) / f'{view}.png'
                    Image.fromarray(preview_build.render_view(cells, view)).save(path)
                    score = build_metrics.score(view, path, targets[view])
                    self.assertEqual(score['silhouette_iou'], 1.0,
                                     f'{task["name"]}/{view} 与自身投影不一致')

    def test_top_projection_uses_coordinate_order(self):
        task = build_tasks.load_tasks()[0]
        targets = build_tasks.projection_targets(task)
        self.assertEqual(targets['top'], task['image_target']['top'])


if __name__ == '__main__':
    unittest.main()
