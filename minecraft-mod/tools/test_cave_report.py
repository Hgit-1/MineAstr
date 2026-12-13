import json
from pathlib import Path
import tempfile
import unittest

import cave_report


class CaveReportTests(unittest.TestCase):
    def test_breaks_not_pickups_and_no_success_with_an_incomplete_recording(self):
        uid = 'surv-run-action'
        task = {'task_id': uid, 'task_type': 'dig_block', 'state': 'completed', 'break_actor': 'bot',
                'break_dimension': 'minecraft:overworld', 'block_before': 'minecraft:iron_ore',
                'block_after': 'minecraft:air', 'mining_tool': 'minecraft:stone_pickaxe',
                'mine_gallery': True, 'under_rock_roof': True, 'goal': {'x': 11, 'y': 43, 'z': 25}}
        report = {'bot_uuid': 'bot', 'scheduler_iron': {'run_id': 'run', 'task_receipts': {uid: task},
                  'evidence': {'inventory': {}}, 'run_error': 'connection lost', 'cleanup_error': 'record_stop failed'},
                  'world_settings': {'day_time': 0, 'game_rules': {'doDaylightCycle': 'true'}},
                  'accepted_random_iron': True}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'result.json'
            path.write_text(json.dumps(report))
            summary = cave_report.summarize(path)
        self.assertTrue(summary['visited_gallery'])
        self.assertEqual(summary['verified_cave_ore_positions'], [(11, 43, 25)])
        self.assertEqual(summary['inventory'], {})
        self.assertEqual(summary['run_error'], 'connection lost')
        self.assertFalse(summary['accepted'])
        self.assertIsNone(summary['recording']['complete'])
        self.assertEqual(summary['start_day_tick'], 0)
        self.assertEqual(summary['game_rules']['doDaylightCycle'], 'true')
