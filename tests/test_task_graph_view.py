"""The task-graph view must keep the plan chain readable from its data alone.

These tests import the real ES module with Node's ``--input-type=module`` so
the pure layout/selection helpers are exercised without a browser or a DOM.
The DOM-dependent ``drawFlow`` is checked structurally (it must tag the
current node and its upstream), which is enough to catch a regression where
the "why am I doing this" hint silently disappears.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
FLOW = ROOT / 'views' / 'task-graph' / 'flow.js'
NODE = shutil.which('node')


@unittest.skipIf(NODE is None, 'node is required for the view tests')
class FlowModuleTest(unittest.TestCase):
    def run_esm(self, script: str):
        result = subprocess.run(
            [NODE, '--input-type=module', '--no-warnings', '-e', script],
            cwd=ROOT, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_upstream_chain_is_transitive_and_ordered(self):
        module = FLOW.as_uri()
        output = self.run_esm(f"""
            import {{upstreamChain, focusNode}} from '{module}';
            const nodes = [
              {{id: 'a', title: 'A', state: 'verified', depends_on: []}},
              {{id: 'b', title: 'B', state: 'verified', depends_on: ['a']}},
              {{id: 'c', title: 'C', state: 'active', depends_on: ['b']}},
              {{id: 'd', title: 'D', state: 'pending', depends_on: ['c']}},
            ];
            console.log(JSON.stringify({{
              chain: upstreamChain(nodes, 'c').map(node => node.id),
              leaf: upstreamChain(nodes, 'a').map(node => node.id),
              missing: upstreamChain(nodes, 'zzz'),
              focus: focusNode(nodes, true).id,
              done: focusNode(nodes.filter(node => node.state !== 'active'), false).id,
              nothing: focusNode([], true),
            }}));
        """)
        self.assertEqual(output['chain'], ['a', 'b'])
        self.assertEqual(output['leaf'], [])
        self.assertEqual(output['missing'], [])
        self.assertEqual(output['focus'], 'c')
        self.assertEqual(output['done'], 'b')
        self.assertIsNone(output['nothing'])

    def test_layout_puts_dependencies_in_earlier_columns(self):
        module = FLOW.as_uri()
        output = self.run_esm(f"""
            import {{layoutFlow}} from '{module}';
            const {{points, edges, width, height}} = layoutFlow([
              {{id: 'a', title: 'A', state: 'verified', depends_on: []}},
              {{id: 'b', title: 'B', state: 'active', depends_on: ['a']}},
              {{id: 'c', title: 'C', state: 'pending', depends_on: ['a']}},
            ]);
            console.log(JSON.stringify({{
              columns: [...points.values()].map(entry => [entry.node.id, entry.x]),
              edges: edges.map(edge => [edge.from.node.id, edge.to.node.id]),
              width, height,
            }}));
        """)
        columns = dict(output['columns'])
        self.assertLess(columns['a'], columns['b'])
        self.assertEqual(columns['b'], columns['c'])
        self.assertIn(['a', 'b'], output['edges'])
        self.assertIn(['a', 'c'], output['edges'])

    def test_draw_flow_tags_the_current_node_and_its_upstream(self):
        source = FLOW.read_text(encoding='utf-8')
        self.assertIn("'data-trace': focus?.id === node.id ? 'focus'", source)
        self.assertIn("'data-trace': onPath ? 'why' : 'other'", source)
        style = (ROOT / 'views' / 'task-graph' / 'style.css').read_text(encoding='utf-8')
        self.assertIn('[data-trace=focus]', style)
        self.assertIn('[data-trace=why]', style)

    def test_every_milestone_node_kind_has_a_label(self):
        """A new milestone must be readable without touching the graph renderer.

        The renderer prints ``node.title`` verbatim, so a node title never needs
        a whitelist entry. What *does* need one is the action label for any op
        the new milestones introduce: an unlabelled op shows its raw id in the
        "current step" line, which is what made `hunt` look like a bug.
        """
        source = (ROOT / 'views' / 'task-graph' / 'app.js').read_text(encoding='utf-8')
        for op in ('hunt', 'furnace_process', 'craft', 'collect_items', 'dig_block', 'place_block'):
            with self.subTest(op=op):
                self.assertIn(f"{op}:", source, f"动作 {op} 缺少中文标签")
        # The labels object is keyed by op id, so a quoted key would not match
        # the renderer's lookup and would silently fall back to the raw id.
        for op in ('hunt', 'furnace_process'):
            self.assertNotIn(f"'{op}':", source.split('const actionLabels = {', 1)[1].split('};', 1)[0])

    def test_milestone_titles_reach_the_graph_without_a_whitelist(self):
        """Node titles flow straight from the plan into the SVG and the list."""
        source = FLOW.read_text(encoding='utf-8')
        self.assertIn('Array.from(node.title)', source)
        self.assertIn('svg(\'title\', {}, `${node.title} · ${status}`)', source)
        app = (ROOT / 'views' / 'task-graph' / 'app.js').read_text(encoding='utf-8')
        self.assertIn("item.append(el('h4', node.title)", app)

    def test_the_page_renders_the_remaining_milestones(self):
        app = (ROOT / 'views' / 'task-graph' / 'app.js').read_text(encoding='utf-8')
        self.assertIn('run.milestones_remaining', app)
        self.assertIn('run.goals_remaining', app)
        style = (ROOT / 'views' / 'task-graph' / 'style.css').read_text(encoding='utf-8')
        self.assertIn('.milestones-remaining', style)
        self.assertIn('.goals-remaining', style)


if __name__ == '__main__':
    unittest.main()
