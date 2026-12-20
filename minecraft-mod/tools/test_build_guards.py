from pathlib import Path
import json
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import client_broker
import client_command
import round_client
from build_loop import BuildRun, Session, connections
from shelter_probe import blueprint, build_shelter


class BuildTests(unittest.IsolatedAsyncioTestCase):
    def test_shelter_and_scaffolding_are_distinct(self):
        for dx, dz in ((1, 0), (0, 1), (-1, 0), (0, -1)):
            layers, steps = blueprint(dict(x=2, y=64, z=1), dx, dz)
            self.assertEqual([len(layer) for layer in layers], [9, 9, 8, 9])
            self.assertEqual(len(set(sum(layers, []) + steps)), 38)

    async def test_first_refusal_ends_levelling_before_fill(self):
        driver = BuildRun(None, None, {}, Path('.'), '')
        driver.edit = AsyncMock(return_value=(False, 'Bot 正在避险、进食或捕猎'))
        report = await driver.level(None, {}, {'cuts': [(1, 65, 1), (1, 66, 1)], 'fills': [(1, 63, 1)]})
        self.assertIn('避险', report['failures'][0])
        driver.edit.assert_awaited_once()
        self.assertEqual(report['fills'], 0)

    async def test_unsupported_stance_never_dispatches(self):
        adapter = AsyncMock()
        runner = AsyncMock()
        runner._query.return_value = {'stable_stance': False, 'blocks': {'cell': 'minecraft:air'}}
        driver = BuildRun(None, adapter, {}, Path('.'), '')
        ok, reason = await driver.place(runner, {'run_id': 'a'}, '0,64,0', 'minecraft:dirt')
        self.assertFalse(ok)
        self.assertIn('支撑', reason)
        adapter.submit_survival_action.assert_not_called()


    async def test_gather_skips_refused_coordinate_and_waits_for_inventory(self):
        driver = BuildRun(None, None, {}, Path('.'), '')
        dirt = 'minecraft:dirt'
        driver.inventory = AsyncMock(side_effect=[{}, {}, {}, {}, {dirt: 1}, {dirt: 1}, {dirt: 1}, {dirt: 1}])
        invalid = dict(x=1, y=63, z=2, dimension='minecraft:overworld')
        other = {**invalid, 'x': 2}
        runner = SimpleNamespace(_query=AsyncMock(return_value={'position': {'y': 64}}))
        driver.surface_dirt = AsyncMock(side_effect=[invalid, other])
        driver.edit = AsyncMock(side_effect=[(False, 'not reachable'), (True, '')])
        driver.action_receipt = AsyncMock(return_value=(True, ''))

        result = await driver.gather(runner, {'run_id': 'a'}, {dirt: 1})
        self.assertEqual(result['dug'], 1)
        self.assertEqual(result['missing_after'], {})
        self.assertEqual(result['collect_failures'], [])
        self.assertIn((1, 63, 2), driver.surface_dirt.await_args.kwargs['excluded'])
        driver.action_receipt.assert_awaited_once_with(
            runner, {'run_id': 'a'}, 'collect_items', dict(item_id=dirt, max_count=1, radius=8))

    async def test_gather_matches_actual_drop_not_a_similar_rock(self):
        observed = {'position': {'x': 4.5, 'y': 64, 'z': 0.5}, 'visible_blocks': [
            dict(name='minecraft:granite', x=1, y=63, z=0),
            dict(name='minecraft:stone', x=2, y=63, z=0),
            dict(name='minecraft:stone', x=4, y=63, z=0),  # current footing
            dict(name='minecraft:cobblestone', x=3, y=63, z=0),
        ]}
        runner = SimpleNamespace(_query=AsyncMock(return_value=observed))
        driver = BuildRun(None, None, {}, Path('.'), '')
        candidate = await driver.dig_candidate(runner, {}, 'cobblestone', excluded={(2, 63, 0)})
        self.assertEqual(candidate['x'], 3)

    async def test_surface_dirt_stays_in_one_layer_and_checks_support(self):
        driver = BuildRun(None, None, {}, Path('.'), '')
        origin = dict(x=0, y=64, z=0)
        proof = dict(position={**origin, 'y': 63}, stable_stance=True, dimension='minecraft:overworld')
        soil = dict(proof, supports=['d1', 'd2'], blocks={
            'd0': 'minecraft:dirt', 'd1': 'minecraft:sand', 'd2': 'minecraft:grass_block'})
        runner = SimpleNamespace(_query=AsyncMock(side_effect=[proof, soil]))
        target = await driver.surface_dirt(runner, {}, origin, excluded={(-1, 63, 0)})
        targets = runner._query.await_args.kwargs['targets']
        self.assertEqual(target, targets['d2'])
        self.assertLessEqual(len(targets), 48)
        for cell in targets.values():
            self.assertEqual(cell['y'], 63)
            self.assertNotIn((cell['x'], cell['z']), [(0, 0), (-1, 0)])
        for changed in (dict(position=origin), dict(stable_stance=False)):
            runner._query = AsyncMock(side_effect=[proof, {**soil, **changed}])
            self.assertIsNone(await driver.surface_dirt(runner, {}, origin, excluded=set()))

    async def test_fresh_shelter_protects_plot_and_fails_closed(self):
        start = dict(x=0, y=64, z=0)
        layers, steps = blueprint(start, 0, 1)
        for count in (37, 38):
            state = dict(stable_stance=True, inventory={}, position=start, dimension='minecraft:overworld')

            async def query(*args, targets=None):
                supports = list(targets or {})
                if state['inventory'] and supports:
                    supports.pop()  # site damaged while collecting
                return dict(state, supports=supports)

            async def gather(*args, **kwargs):
                state['inventory'] = {'minecraft:dirt': count}
                return {'missing_after': {}}

            driver = SimpleNamespace(adapter=None, gather=AsyncMock(side_effect=gather),
                                     evidence=AsyncMock(return_value=dict.fromkeys(
                                         sum(layers, []) + steps, 'minecraft:air')), place=AsyncMock())
            runner = SimpleNamespace(_query=query)
            with self.assertRaisesRegex(RuntimeError, '未进入放置' if count == 37 else '场地支撑'):
                await build_shelter(driver, runner, {}, report=lambda *_: None, gather_from_empty=True)
            protected = driver.gather.await_args.kwargs['protected']
            self.assertEqual(len(protected), 11)
            self.assertIn((0, 63, 0), protected)
            driver.place.assert_not_awaited()

    async def test_connected_wrong_save_never_gets_a_build_lease(self):
        session = Session(':96', Path('test.log'), 'Expected')
        adapter = SimpleNamespace(query_survival=AsyncMock(return_value={'data': {'world_name': 'Wrong'}}))
        with patch.dict(connections, {'bridge': None}, clear=True):
            with self.assertRaisesRegex(SystemExit, '存档不符'):
                await session.wait_ready(adapter, 1)
        self.assertIsNone(session.world_id)


class ClientTests(unittest.TestCase):
    def test_fresh_directory_skips_onboarding_and_preserves_generated_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            game = Path(tmp) / 'test'
            round_client.prepare_game_dir(game, Path(tmp) / 'empty', 8765)
            config = game / 'config/mineastr-common.toml'
            before = config.read_text()
            self.assertIn('token = ', before)
            round_client.apply_config(game, 8765)
            self.assertEqual(before, config.read_text())
            client_command.prepare_options(game)
            client_command.prepare_options(game)
            self.assertEqual((game / 'options.txt').read_text(), 'onboardAccessibility:false\n')

    def test_rejects_foreign_mod_and_classpath_even_if_cache_matches_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            moddev = root / 'build/moddev'
            moddev.mkdir(parents=True)
            main = root / 'build/classes/java/main/com/mineastr/MineAstr.class'
            main.parent.mkdir(parents=True)
            main.touch()
            files = ['clientRunClasspath.txt', 'clientRunVmArgs.txt', 'clientRunProgramArgs.txt',
                     'clientLegacyClasspath.txt']
            for name in files:
                (moddev / name).write_text('')
            cache = moddev / 'clientCommand.json'
            argv = [sys.executable, '@' + str(moddev / files[0]), '@' + str(moddev / files[1]),
                    f'-Dfml.modFolders=mineastr%%{root}/build/classes/java/main',
                    'net.neoforged.devlaunch.Main', '@' + str(moddev / files[2])]

            def save():
                cache.write_text(json.dumps(argv))
                (moddev / 'runClient.sh').write_text('(cd run; exec ' + ' '.join(argv) + ')')

            with patch.multiple(client_command, ROOT=root, CACHE=cache, MODDEV=moddev):
                save()
                self.assertEqual(client_command.base_argv(), argv)
                (moddev / files[-1]).write_text('/old/worktree/build/resources/main')
                self.assertIsNone(client_command.base_argv())
                (moddev / files[-1]).write_text('')
                argv[3] = argv[3].replace(str(root), '/old/worktree')
                save()
                self.assertIsNone(client_command.base_argv())

    def test_broker_mismatch_does_not_prepare_or_overwrite_the_running_client(self):
        live = {'spawn_pid': 12, 'world': 'Original', 'game_dir': '/game', 'display': ':42'}
        prepare = Mock()
        spec = client_broker.ClientSpec(['java'], Path('/game'), world='Different',
                                        game_dir='/game', prepare=prepare)
        with patch.multiple(client_broker, read_state=Mock(return_value=live), alive=Mock(return_value=True),
                            write_state=Mock(), log_event=Mock()):
            with patch.object(client_broker, 'holder', return_value={'owner': 'test'}):
                result = client_broker.ensure_running('test', spec)
            self.assertIn('不符', result['error'])
            prepare.assert_not_called()
            client_broker.write_state.assert_not_called()
