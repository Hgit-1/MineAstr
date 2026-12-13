import unittest

from cave_pickup_trace import extract


class PickupTraceTests(unittest.TestCase):
    def test_only_same_players_samples_inside_the_pickup_window_count(self):
        result = {'operation': 'collect_items', 'item_id': 'minecraft:raw_iron',
                  'picked_up': 0, 'inventory_before': 2, 'inventory_after': 2}
        task = {'task_id': 'surv-r-1', 'task_type': 'collect_items', 'state': 'failed', 'message': 'timeout',
                'goal': {'x': 1, 'y': 10, 'z': 2}, 'created_at_ms': 100, 'updated_at_ms': 200, 'terrain_result': result}
        run = {'run_id': 'r', 'end_reason': 'blocked', 'recording': {'session': 's'},
               'recording_end': {'session': 's', 'complete': True}, 'evidence': {'inventory': {'minecraft:raw_iron': 2}},
               'task_receipts': {'surv-r-1': task, 'surv-other-2': {**task, 'task_id': 'surv-other-2'}}}
        report = {'bot_uuid': 'b', 'scheduler_iron': run}
        row = {'kind': 'player_state', 'src': 'agent', 'uuid': 'b', 'session': 's', 'dimension': 'minecraft:overworld',
               'tick': 1, 't_ms': 120, 'pos': {'x': 0., 'y': 9., 'z': 2.}}
        trace = extract(report, [row, {**row, 'session': 'older'}, {**row, 'uuid': 'other'}, {**row, 't_ms': 201}])
        self.assertEqual(len(trace['pickups']), 1)
        self.assertEqual(trace['pickups'][0]['sampled_positions'], [{'tick': 1, 'pos': row['pos']}])
        self.assertEqual(trace['final_raw_iron'], 2)
        run['recording_end']['complete'] = False
        with self.assertRaises(ValueError):
            extract(report, [row])
