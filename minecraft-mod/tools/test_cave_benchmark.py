import unittest
from copy import deepcopy

import cave_benchmark as bench


class CaveBenchmarkTest(unittest.TestCase):
    def setUp(self):
        self.bot = 'player-1'
        ev = dict(bot_uuid=self.bot, run_id='run1', world_id='world1', deaths=0, inventory={})
        self.s = dict(run_id='run1', goal='iron_pickaxe', clock_origin='server_login', initial=ev,
                      evidence={**ev, 'inventory': {'minecraft:iron_pickaxe': 1}},
                      milestones=dict(first_log=12, wooden_pickaxe=32, stone_pickaxe=77, three_raw_iron=203,
                                      three_iron_ingots=241, iron_pickaxe=245),
                      task_receipts={}, recording=dict(session='rec1', started=True),
                      recording_end=dict(session='rec1', complete=True, records=70, dropped=0))
        for x in range(3):
            uid = f'surv-run1-{x}'
            self.s['task_receipts'][uid] = dict(task_id=uid, task_type='dig_block', state='completed',
                block_before='minecraft:iron_ore', block_after='minecraft:air', break_actor=self.bot,
                break_dimension='minecraft:overworld', goal=dict(x=x, y=28, z=8), mine_gallery=True,
                under_rock_roof=True, mining_tool='minecraft:stone_pickaxe')
        self.report = dict(world_settings=dict(random_seed=True, game_type=0, difficulty=1, allow_commands=0,
                           game_rules={'doDaylightCycle': 'true', 'doWeatherCycle': 'true'}),
                           scheduler_iron=self.s, runtime_sources_match=True)

    def passes(self):
        return all(bench.verdict(self.report, self.bot).values())

    def test_visible_iron_keeps_gallery_score_separate(self):
        for task in self.s['task_receipts'].values():
            task.update(mine_gallery=False, under_rock_roof=False, visible_iron=True)
        self.assertFalse(self.passes())
        self.assertTrue(all(bench.mining_verdict(self.report, self.bot).values()))
        for field, value in [('break_actor', 'someone_else'), ('visible_iron', False), ('state', 'failed'),
                             ('goal', dict(x=1, y=28, z=8)), ('mining_tool', 'minecraft:wooden_pickaxe')]:
            with self.subTest(field=field):
                report = deepcopy(self.report)
                report['scheduler_iron']['task_receipts']['surv-run1-2'][field] = value
                self.assertFalse(all(bench.mining_verdict(report,self.bot).values()))

    def test_looted_iron_may_skip_mining_but_not_inventory_or_deadline(self):
        self.s.update(milestones={'iron_pickaxe': 1000}, time_limit_seconds=1000, task_receipts={})
        self.assertTrue(all(bench.pickaxe_verdict(self.report, self.bot).values()))
        self.assertFalse(all(bench.mining_verdict(self.report, self.bot).values()))
        self.assertFalse(self.passes())
        self.s['milestones']['iron_pickaxe'] = 1000.01
        self.assertFalse(all(bench.pickaxe_verdict(self.report, self.bot).values()))
        self.s['milestones']['iron_pickaxe'] = 985
        self.s['evidence']['inventory'] = {}
        self.assertFalse(all(bench.pickaxe_verdict(self.report, self.bot).values()))

    def test_happy_path_and_limit(self):
        self.assertTrue(self.passes())
        self.s['milestones']['iron_pickaxe'] = 600
        self.assertTrue(self.passes())
        self.s['milestones']['iron_pickaxe'] = 600.001
        self.assertFalse(self.passes())

    def test_forged_partial_and_surface_digs_do_not_count(self):
        third = self.s['task_receipts']['surv-run1-2']
        for k, value in [('mine_gallery', False), ('under_rock_roof', False), ('goal', dict(x=0,y=28,z=8)),
                         ('break_actor', 'other'), ('task_id', 'surv-another-id'), ('state', 'failed'),
                         ('mining_tool', 'minecraft:wooden_pickaxe'), ('block_before', 'minecraft:stone')]:
            with self.subTest(k=k):
                original = third[k]
                third[k] = value
                self.assertFalse(self.passes())
                third[k] = original

    def test_covered_extension_requires_a_verified_plausible_gallery_route(self):
        r = self.s['task_receipts']['surv-run1-0']
        r.update(mine_gallery=False, gallery_entry=dict(x=4,y=30,z=8), mining_stance=dict(x=1,y=28,z=8),
                 treads_from_gallery=3)
        self.assertTrue(self.passes())
        r['treads_from_gallery'] = 1
        self.assertFalse(self.passes())
        r.update(treads_from_gallery=4, under_rock_roof=False)
        self.assertFalse(self.passes())

    def test_replay_partial_world_recorder_and_source_changes(self):
        for section, changes in [('world_settings', {'random_seed': False}), ('world_settings', {'game_type': 1}),
                                 ('scheduler_iron', {'initial': {**self.s['initial'], 'inventory': {'minecraft:stick': 1}}}),
                                 ('scheduler_iron', {'run_error': 'connection lost'}), ('scheduler_iron', {'cleanup_error': 'record_stop failed'}),
                                 ('scheduler_iron', {'evidence': {**self.s['evidence'], 'deaths': 1}}),
                                 ('scheduler_iron', {'recording_end': {**self.s['recording_end'], 'session': 'other'}}),
                                 ('scheduler_iron', {'recording_end': {**self.s['recording_end'], 'dropped': 1}}),
                                 ('scheduler_iron', {'milestones': {'iron_pickaxe': 20}})]:
            with self.subTest(changes=changes):
                report = deepcopy(self.report)
                report[section].update(changes)
                self.assertFalse(all(bench.verdict(report, self.bot).values()))
        self.report['runtime_sources_match'] = False
        self.assertFalse(self.passes())
        self.assertFalse(all(bench.verdict({}, self.bot).values()))
