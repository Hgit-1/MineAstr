"""Plan-chain overlay: parsing, timeline replay and renderer invariants."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import plan_chain
import render_plan_overlay
import verify_overlay


GRAPH = """INITIAL {"world_id": "w", "run_id": "r"}
GRAPH 0.00 ('running', '', [('mine_log', 'active', '', []), ('smelt', 'pending', '', []), ('pick', 'pending', '', [])])
GRAPH 4.00 ('running', '', [('mine_log', 'verified', '', []), ('smelt', 'active', '', []), ('pick', 'pending', '', [])])
GRAPH 9.00 ('running', '熔炼中', [('mine_log', 'verified', '', []), ('smelt', 'active', '等待燃料', []), ('pick', 'pending', '', [])])
GRAPH 12.00 ('completed', '目标已核验', [('mine_log', 'verified', '', []), ('smelt', 'verified', '', []), ('pick', 'verified', '', [])])
"""

STATE = {
    'goal': '获得铁镐',
    'runs': [{
        'run_id': 'r', 'state': 'completed', 'goal': '获得铁镐',
        'nodes': [
            {'id': 'mine_log', 'title': '挖原木', 'state': 'verified',
             'depends_on': [], 'actions': [{'op': 'dig_block', 'target': 'tree'}]},
            {'id': 'smelt', 'title': '熔炼铁锭', 'state': 'verified',
             'depends_on': ['mine_log'],
             'actions': [{'op': 'furnace_process', 'target': 'furnace'}]},
            {'id': 'pick', 'title': '合成铁镐', 'state': 'verified',
             'depends_on': ['smelt'], 'actions': [{'op': 'craft', 'item': 'minecraft:iron_pickaxe'}]},
        ],
    }],
}


class PlanChainTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.log = self.root / 'loop.log'
        self.log.write_text(GRAPH, encoding='utf-8')
        self.state = self.root / 'flow.json'
        self.state.write_text(json.dumps(STATE), encoding='utf-8')

    def test_snapshot_supplies_titles_and_graph_replays_states(self):
        timeline = plan_chain.build_timeline(plan_chain.parse_flow_state(self.state),
                                             plan_chain.parse_graph_log(self.log))
        self.assertEqual(timeline.goal, '获得铁镐')
        self.assertEqual([node.id for node in timeline.nodes], ['mine_log', 'smelt', 'pick'])
        self.assertEqual([node.state for node in timeline.nodes], ['verified', 'verified', 'verified'])
        at_zero = {node.id: node.state for node in timeline.nodes_at(0.0)}
        self.assertEqual(at_zero, {'mine_log': 'active', 'smelt': 'pending', 'pick': 'pending'})
        at_five = {node.id: node.state for node in timeline.nodes_at(5.0)}
        self.assertEqual(at_five, {'mine_log': 'verified', 'smelt': 'active', 'pick': 'pending'})
        # The reason on the node tuple wins over the run-level reason.
        self.assertEqual([node.reason for node in timeline.nodes_at(9.5) if node.id == 'smelt'],
                         ['等待燃料'])
        self.assertEqual(timeline.run_state_at(12.5).run_state, 'completed')

    def test_verified_nodes_survive_lines_that_only_list_the_next_subgraph(self):
        """A GRAPH line lists only the current subgraph; earlier work must persist.

        Round 71's log is exactly this shape: the line at 42.84 s lists only the
        cobblestone pair, and the iron-pickaxe line at 534.63 s lists only that
        one node. Reading the latest line in isolation reverted every earlier
        node to the snapshot fallback and the panel claimed "0/26 完成" for the
        whole recording. A node's state has to come from the latest line that
        actually mentions it.
        """
        sub = self.root / 'subgraph.log'
        sub.write_text(
            "GRAPH 1.00 ('running', '', [('a', 'active', '', []), ('b', 'pending', '', [])])\n"
            "GRAPH 5.00 ('running', '', [('a', 'verified', '', []), ('b', 'active', '', [])])\n"
            "GRAPH 9.00 ('running', '', [('c', 'pending', '', [])])\n"
            "GRAPH 12.00 ('running', '', [('c', 'active', '', [])])\n"
            "GRAPH 20.00 ('completed', '目标已核验', [('d', 'verified', '', [])])\n",
            encoding='utf-8')
        state = self.root / 'chain.json'
        state.write_text(json.dumps({'goal': 'g', 'runs': [{'run_id': 'r', 'state': 'running',
            'goal': 'g', 'nodes': [{'id': ident, 'title': ident, 'state': 'pending',
                                    'depends_on': [], 'actions': []}
                                   for ident in 'abcd']}]}), encoding='utf-8')
        timeline = plan_chain.build_timeline(plan_chain.parse_flow_state(state),
                                             plan_chain.parse_graph_log(sub))
        at_six = {node.id: node.state for node in timeline.nodes_at(6.0)}
        self.assertEqual(at_six['a'], 'verified', 'an earlier verification is not undone by omission')
        self.assertEqual(at_six['b'], 'active')
        at_fifteen = {node.id: node.state for node in timeline.nodes_at(15.0)}
        self.assertEqual(at_fifteen['a'], 'verified')
        self.assertEqual(at_fifteen['b'], 'active')
        self.assertEqual(at_fifteen['c'], 'active')
        at_end = {node.id: node.state for node in timeline.nodes_at(25.0)}
        self.assertEqual(at_end['d'], 'verified')
        self.assertEqual(at_end['a'], 'verified')
        # An explicit re-plan really does reset a node; only absence is carried.
        replanned = self.root / 'replan.log'
        replanned.write_text(
            "GRAPH 1.00 ('running', '', [('a', 'verified', '', [])])\n"
            "GRAPH 8.00 ('running', '', [('a', 'pending', '', [])])\n",
            encoding='utf-8')
        timeline = plan_chain.build_timeline(plan_chain.parse_flow_state(state),
                                             plan_chain.parse_graph_log(replanned))
        self.assertEqual({n.id: n.state for n in timeline.nodes_at(9.0)}['a'], 'pending')

    def test_missing_inputs_degrade_instead_of_inventing_states(self):
        timeline = plan_chain.build_timeline(plan_chain.parse_flow_state(self.root / 'absent.json'), [])
        self.assertEqual(timeline.nodes, [])
        self.assertEqual(plan_chain.parse_graph_log(self.root / 'absent.log'), [])
        # A half-written snapshot is ignored, not fatal.
        broken = self.root / 'broken.json'
        broken.write_text('{"runs": [', encoding='utf-8')
        self.assertEqual(plan_chain.parse_flow_state(broken)['nodes'], [])

    def test_graph_lines_without_snapshot_still_replay(self):
        timeline = plan_chain.build_timeline({'goal': '', 'nodes': []}, plan_chain.parse_graph_log(self.log))
        self.assertEqual([node.id for node in timeline.nodes], ['mine_log', 'smelt', 'pick'])
        states = {node.id: node.state for node in timeline.nodes_at(1.0)}
        self.assertEqual(states['smelt'], 'pending')
        self.assertEqual(states['mine_log'], 'active')

    def test_panel_draws_states_and_upstream(self):
        timeline = plan_chain.build_timeline(plan_chain.parse_flow_state(self.state),
                                             plan_chain.parse_graph_log(self.log))
        nodes = timeline.nodes_at(5.0)
        text = ''.join(render_plan_overlay.panel_events(0, .25, timeline, nodes, 5.0, 'running'))
        self.assertIn('工作计划链', text)
        self.assertIn('挖原木', text)
        self.assertIn('1/3 完成', text)
        focus = ''.join(render_plan_overlay.focus_events(0, .25, nodes, 5.0))
        self.assertIn('当前节点', focus)
        self.assertIn('熔炼铁锭', focus)
        self.assertIn('为什么做这一步', focus)
        self.assertIn('挖原木', focus)          # upstream dependency shown
        self.assertIn('熔炼 furnace', focus)     # action label, not the raw op

    def test_renderer_keeps_source_timing_metadata(self):
        """The ASS writer must emit one event per sample, never a subset of frames."""
        timeline = plan_chain.build_timeline(plan_chain.parse_flow_state(self.state),
                                             plan_chain.parse_graph_log(self.log))
        lines = list(render_plan_overlay.render([], timeline, 0, 1.0, step=.25))
        dialogs = [line for line in lines if line.startswith('Dialogue:')]
        self.assertTrue(dialogs)
        self.assertTrue(all(line.startswith('Dialogue: ') for line in dialogs))
        # Every sampling window must be covered from 0 up to at least 3/4 s.
        stamps = [line.split(',')[1] for line in dialogs]
        self.assertEqual(sorted(set(stamps))[0], '0:00:00.00')
        self.assertIn('0:00:00.75', set(stamps))


class VerifyOverlayTest(unittest.TestCase):
    def test_mismatches_are_reported_field_by_field(self):
        source = {'width': 854, 'height': 480, 'r_frame_rate': '30/1', 'nb_frames': 100,
                  'duration': 3.333333, 'codec_type': 'video'}
        same = dict(source)
        checks, ok = verify_overlay.compare(source, same)
        self.assertTrue(ok)
        self.assertTrue(all(check['ok'] for check in checks))
        trimmed = {**source, 'nb_frames': 90}
        checks, ok = verify_overlay.compare(source, trimmed)
        self.assertFalse(ok)
        self.assertEqual([check['field'] for check in checks if not check['ok']], ['nb_frames'])
        resized = {**source, 'width': 1280}
        _, ok = verify_overlay.compare(source, resized)
        self.assertFalse(ok)

    def test_duration_tolerance_is_under_one_frame(self):
        source = {'width': 1, 'height': 1, 'r_frame_rate': '30/1', 'nb_frames': 10,
                  'duration': 1.0, 'codec_type': 'video'}
        _, ok = verify_overlay.compare(source, {**source, 'duration': 1.001})
        self.assertTrue(ok)
        _, ok = verify_overlay.compare(source, {**source, 'duration': 1.05})
        self.assertFalse(ok)


if __name__ == '__main__':
    unittest.main()
