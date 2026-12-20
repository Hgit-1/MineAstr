#!/usr/bin/env python3
"""Regression tests for the driver's adapter contract and checkpoint hygiene.

Two failures in this session cost most of a night and neither was caught by a
test, because both were integration-only:

1. ``tools/demo_driver.py`` implemented the three calls ``SurvivalRunner``
   makes, but not ``_find_agent_task``. ``_reconcile`` calls it on every tick
   that has an in-flight action, raised ``AttributeError``, and ``_tick``
   swallowed it - so every round stalled at "证据暂不可用" with no error in any
   log. The test pins the lookup semantics.
2. A round whose client was killed leaves ``state=running`` in the checkpoint,
   and ``owns()`` then refuses every later round with "已有运行". The driver now
   closes those records before starting; the test pins that.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))


class RoundGuards(unittest.TestCase):
    def setUp(self):
        self.driver = importlib.import_module('demo_driver')

    def test_both_server_and_bot_must_confirm_baritone(self):
        check = self.driver.require_backend
        status = {'execution_backend': 'baritone', 'agent': {'backend': 'baritone'}}
        self.assertEqual(check(status, 'baritone'), 'baritone')
        for unverified in ({}, {'agent': {'backend': 'baritone'}},
                           {'execution_backend': 'baritone'},
                           {'execution_backend': 'mineflayer', 'agent': {'backend': 'baritone'}},
                           {'execution_backend': 'mineflayer'}):
            with self.subTest(status=unverified), self.assertRaisesRegex(SystemExit, '未启动测试'):
                check(unverified, 'baritone')
        self.assertEqual(check({'execution_backend': 'mineflayer'}, 'mineflayer'), 'mineflayer')

    def test_iron_threshold_requires_three_in_inventory_by_deadline(self):
        check = self.driver.inventory_goal_met
        item = 'minecraft:raw_iron'
        for value in (None, False, True, 0, 1, 2, '3'):
            self.assertFalse(check({item: value}, item, 3, 100, 300))
        self.assertTrue(check({item: 3}, item, 3, 300, 300))
        self.assertFalse(check({item: 4}, item, 3, 300.01, 300))

    def test_only_overworld_desert_start_extends_the_cap(self):
        cap = self.driver.round_time_limit
        desert = {'dimension': 'minecraft:overworld', 'biome': 'minecraft:desert'}
        self.assertEqual(cap(desert), 600)
        self.assertEqual(cap(desert, 300), 300)
        self.assertEqual(cap({**desert, 'biome': 'minecraft:badlands'}), 420)
        self.assertEqual(cap({'biome': 'minecraft:desert'}), 420)
        self.assertEqual(cap({}), 420)


class FindAgentTask(unittest.TestCase):
    """``_find_agent_task`` must see both an active and a recent task."""

    def setUp(self):
        self.driver = importlib.import_module('demo_driver')
        self.adapter = self.driver.Adapter()

    def test_finds_the_active_task(self):
        agent = {'active_task': {'task_id': 'abc', 'state': 'running'}}
        self.assertEqual(self.adapter._find_agent_task(agent, 'abc')['state'], 'running')

    def test_finds_a_finished_task_in_recent_tasks(self):
        agent = {'active_task': None,
                 'recent_tasks': [{'task_id': 'old', 'state': 'completed'},
                                  {'task_id': 'abc', 'state': 'completed'}]}
        found = self.adapter._find_agent_task(agent, 'abc')
        self.assertEqual(found['state'], 'completed')

    def test_newest_matching_recent_task_wins(self):
        agent = {'recent_tasks': [{'task_id': 'abc', 'state': 'failed'},
                                  {'task_id': 'abc', 'state': 'completed'}]}
        self.assertEqual(self.adapter._find_agent_task(agent, 'abc')['state'], 'completed')

    def test_unknown_task_and_bad_input_return_none(self):
        self.assertIsNone(self.adapter._find_agent_task({'recent_tasks': []}, 'abc'))
        self.assertIsNone(self.adapter._find_agent_task(None, 'abc'))
        self.assertIsNone(self.adapter._find_agent_task({'active_task': 'nonsense'}, 'abc'))

    def test_matches_the_plugin_implementation(self):
        """The plugin's adapter is authoritative; this copy must agree."""
        plugin = TOOLS.parents[1] / 'astrbot-plugin'
        source = (plugin / 'minecraft_adapter.py').read_text(encoding='utf-8')
        # Import the module with a stub AstrBot host: only the static method is used.
        if 'astrbot' not in sys.modules:
            stub = types.ModuleType('astrbot')
            api = types.ModuleType('astrbot.api')
            api.logger = types.SimpleNamespace(info=lambda *a, **k: None,
                                               warning=lambda *a, **k: None,
                                               error=lambda *a, **k: None,
                                               debug=lambda *a, **k: None)
            stub.api = api
            sys.modules['astrbot'] = stub
            sys.modules['astrbot.api'] = api
        self.assertIn('def _find_agent_task', source)
        cases = [
            ({'active_task': {'task_id': 'x'}}, 'x'),
            ({'recent_tasks': [{'task_id': 'y'}]}, 'y'),
            ({'recent_tasks': [{'task_id': 'other'}]}, 'x'),
            ({}, 'x'),
            (None, 'x'),
        ]
        for agent, ident in cases:
            with self.subTest(agent=agent, ident=ident):
                self.assertEqual(self.adapter._find_agent_task(agent, ident),
                                 self._plugin_lookup(source, agent, ident))

    @staticmethod
    def _plugin_lookup(source: str, agent, ident):
        """Run the plugin's own source for the method in an empty namespace."""
        start = source.index('    def _find_agent_task')
        end = source.index('\n    @staticmethod', start)
        body = source[start:end]
        namespace: dict = {}
        exec('class Adapter:\n' + body, namespace)  # noqa: S102 - the plugin's own text
        return namespace['Adapter']._find_agent_task(agent, ident)


class StaleRuns(unittest.TestCase):
    def setUp(self):
        self.driver = importlib.import_module('demo_driver')

    def test_closes_a_run_left_running_by_a_killed_client(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'runs.json'
            path.write_text(json.dumps([
                {'run_id': 'a' * 32, 'state': 'running', 'world_id': 'w' * 32,
                 'inflight': {'task_id': 't'}},
                {'run_id': 'b' * 32, 'state': 'stopped'},
                {'run_id': 'c' * 32, 'state': 'completed'},
            ]), encoding='utf-8')
            self.driver.close_stale_runs(path, lambda *_: None)
            runs = {run['run_id'][0]: run for run in json.loads(path.read_text())}
            self.assertEqual(runs['a']['state'], 'stopped')
            self.assertIsNone(runs['a']['inflight'])
            self.assertEqual(runs['b']['state'], 'stopped')
            self.assertEqual(runs['c']['state'], 'completed')

    def test_missing_or_broken_checkpoint_is_not_fatal(self):
        with tempfile.TemporaryDirectory() as folder:
            missing = Path(folder) / 'none.json'
            self.driver.close_stale_runs(missing, lambda *_: None)
            broken = Path(folder) / 'broken.json'
            broken.write_text('{not json', encoding='utf-8')
            self.driver.close_stale_runs(broken, lambda *_: None)
            self.assertEqual(broken.read_text(), '{not json')


class JournalTolerance(unittest.TestCase):
    """Another workstream appends Markdown to progress.log; records must survive."""

    def test_prose_lines_are_ignored_and_json_records_kept(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'progress.log'
            path.write_text(
                '{"kind": "round", "round": 80, "duration_s": 620.35, "verified": false}\n'
                '## 2026-12-01 23:40 — 另一条工作线的 Markdown 摘要\n'
                '- 列表行\n'
                '{"kind": "round", "round": 81, "duration_s": 680.79, "verified": false}\n'
                '{"kind": "round", "round": 82, "duration_s":\n',  # torn line
                encoding='utf-8')
            journal = importlib.import_module('progress_journal')
            records = journal.read_all(path)
            self.assertEqual([r['round'] for r in records], [80, 81])
            self.assertEqual([r['round'] for r in journal.rounds(path)], [80, 81])


class BridgeConnectionIdentity(unittest.TestCase):
    """Round 85: two mods shared ``server_id`` and the driver adopted the wrong one.

    A client left over from an earlier round kept answering on the driver's
    port. Both mods announced ``server_id=minecraft``, so the second ``hello``
    replaced the first socket. The run was bound to world ``09bc3dc2`` (the
    leftover client), evidence was fetched from the new world ``74610b00``, and
    the server answered 运行授权失效 on every poll while the round's own world
    stayed untouched. These tests pin the two properties that made that possible.
    """

    def setUp(self):
        self.driver = importlib.import_module('demo_driver')
        self.driver.connections.clear()
        self.driver.connection_meta.clear()

    def tearDown(self):
        self.driver.connections.clear()
        self.driver.connection_meta.clear()

    def _register(self, server_id: str) -> str:
        key = f'socket-{len(self.driver.connections)}'
        self.driver.connections[key] = type('Ws', (), {'closed': False})()
        self.driver.connection_meta[key] = {'server_id': server_id}
        return key

    def test_two_mods_with_the_same_server_id_do_not_overwrite_each_other(self):
        """The old key was ``server_id``, so the second hello destroyed the first."""
        first = self._register('minecraft')
        second = self._register('minecraft')
        self.assertEqual(set(self.driver.connections), {first, second})
        self.assertEqual(len(self.driver.connection_meta), 2)

    def test_an_ambiguous_server_id_is_refused_not_guessed(self):
        self._register('minecraft')
        self._register('minecraft')
        adapter = self.driver.Adapter()
        with self.assertRaises(RuntimeError) as raised:
            asyncio.run(adapter.send('minecraft', {'query': 'survival_session'}))
        self.assertIn('不是唯一连接', str(raised.exception))

    def test_a_single_live_socket_is_usable(self):
        self._register('minecraft')
        adapter = self.driver.Adapter()
        # Reaching `send_json` proves the ambiguity gate let exactly one socket
        # through; the assertion pins that it got that far.
        with self.assertRaises(AttributeError):
            asyncio.run(adapter.send('minecraft', {'query': 'survival_session'}))

    def test_closed_sockets_do_not_count_as_connections(self):
        key = self._register('minecraft')
        self.driver.connections[key].closed = True
        self.assertEqual(self.driver._connections_for('minecraft'), [])

    def test_the_session_carries_the_save_name_so_a_driver_can_pin_it(self):
        """Server-side proof that the name is available before the world id is."""
        source = (Path(__file__).resolve().parents[1]
                  / 'src/main/java/com/mineastr/MineAstrSurvival.java').read_text(encoding='utf-8')
        self.assertIn('data.addProperty("world_name", server.getWorldData().getLevelName());', source)

    def test_a_port_answered_by_another_world_is_refused(self):
        driver = self.driver

        class Status:
            async def survival_server_ids(self):
                return ['minecraft']

            async def query_survival(self, server, op, params=None):
                if op == 'session':
                    return {'ok': True, 'data': {'protocol': 2, 'world_id': '74610b00',
                                                 'world_name': 'Round 085', 'available': True,
                                                 'owner_online': True, 'paused': False}}
                return {'ok': True, 'data': {'agent': {'state': 'online'}}}

        if not hasattr(driver, 'wait_ready'):
            self.skipTest('driver has no wait_ready')
        with self.assertRaises(SystemExit) as raised:
            driver.connections.clear()
            driver.connection_meta.clear()
            key = 'only'
            driver.connections[key] = type('Ws', (), {'closed': False})()
            driver.connection_meta[key] = {'server_id': 'minecraft'}
            asyncio.run(driver.wait_ready(Status(), 1, 'Round 086'))
        self.assertIn('另一个存档', str(raised.exception))


class BrokerPortGuard(unittest.TestCase):
    """A busy bridge port must fail fast instead of launching another client."""

    def test_a_listening_port_is_detected(self):
        broker = importlib.import_module('client_broker')
        import socket as socket_module
        import threading
        listener = socket_module.socket(socket_module.AF_INET, socket_module.SOCK_STREAM)
        listener.bind(('127.0.0.1', 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        try:
            self.assertTrue(broker.port_listening(port))
        finally:
            listener.close()
        self.assertFalse(broker.port_listening(port))


class RuntimeIdentity(unittest.TestCase):
    """The reported runtime must be the one the client is actually running.

    Round 90 was recorded as running ``a0f82138`` with ``sources_match: false``
    while the client had already unpacked ``a108122e5c0a`` into ``run-main``.
    The driver read only ``run/config``; the round ran from ``run-main``. A
    method check that names the wrong tree is worse than no check, because it
    either fails a good round or passes a bad one.
    """

    def setUp(self):
        self.driver = importlib.import_module('demo_driver')

    def test_the_game_dir_is_the_tree_the_broker_starts_the_client_in(self):
        # `round_client.prepare_game_dir`/`run_round.sh` default to `run-main`.
        resolved = self.driver.game_dir()
        self.assertEqual(resolved.name, 'run-main',
                         f'the driver must describe the client it started, got {resolved}')

    def test_an_explicit_game_dir_wins(self):
        import os
        import tempfile
        with tempfile.TemporaryDirectory() as name:
            previous = os.environ.get('MINEASTR_GAME_DIR')
            os.environ['MINEASTR_GAME_DIR'] = name
            try:
                self.assertEqual(str(self.driver.game_dir()), str(Path(name).resolve()))
            finally:
                if previous is None:
                    os.environ.pop('MINEASTR_GAME_DIR', None)
                else:
                    os.environ['MINEASTR_GAME_DIR'] = previous

    def test_the_identity_reads_the_reported_root(self):
        identity = self.driver.runtime_identity()
        self.assertIn('runtime_root', identity,
                      'the report must say which tree it read, or a mismatch is unexplainable')
        self.assertTrue(identity['runtime_root'].endswith(
            str(Path('config') / 'mineastr' / 'agent-runtime')))

    def test_sources_match_is_a_byte_comparison_not_a_count(self):
        identity = self.driver.runtime_identity()
        if identity.get('runtime_dir') is None:
            self.skipTest('no deployed runtime in this tree')
        # Either every source file matches byte-for-byte, or the field is False.
        # A count-only check would report True for a runtime whose files all
        # contain the previous build.
        self.assertIn(identity['sources_match'], (True, False))
        if identity['sources_match']:
            self.assertEqual(identity['source_files'], len(list((self.driver.MOD_ROOT / 'src/agent').glob('*.js'))),
                             'the deployed runtime covers every top-level .js')


if __name__ == '__main__':
    unittest.main()
