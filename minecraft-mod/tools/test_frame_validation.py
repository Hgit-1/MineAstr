"""Offline regression tests for the real unattended window-capture publication path."""
import asyncio
from contextlib import ExitStack
from dataclasses import replace
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

import capture_proof
import client_broker
import demo_driver


class FrameValidationTest(unittest.TestCase):
    epoch = 1_800_000_000_000

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.game = self.root / 'round-private-game'
        self.env = {'DISPLAY': ':79', 'MINEASTR_GAME_DIR': str(self.game),
                    'MINEASTR_CAPTURE_LAUNCH_ID': 'a' * 32, 'MINEASTR_CAPTURE_CLIENT_PID': '12345',
                    'MINEASTR_CAPTURE_WINDOW_ID': '0x200008', 'MINEASTR_CAPTURE_WORLD': 'Round 85'}
        self.run = 'b' * 32
        self.session = dict(world_id='0d3642ad-49ab-4413-b68d-c5834edde617', world_name='Round 85')
        self.evidence = dict(run_id=self.run, world_id=self.session['world_id'],
                             bot_uuid='ab316fb5-517b-49e3-8ec7-5eb8e43b4f40')
        self.window = ('0x200008', 'Minecraft', 640, 480)
        self.camera = self.match()
        self.assertIsNotNone(self.camera)
        self.camera.journal.parent.mkdir(parents=True)

    def match(self, **overrides):
        args = dict(env=self.env, window=self.window, display=':79', game_dir=self.game,
                    session=self.session, run_id=self.run, evidence=self.evidence)
        return capture_proof.CaptureIdentity.match(**{**args, **overrides})

    def frames(self):
        c = self.camera
        return [dict(timestamp_ms=self.epoch+t, seq=i+300, launch_id=c.launch_id,
                     client_pid=c.client_pid, display=c.display, window_id=c.window_id,
                     game_dir=str(c.game_dir), world_id=c.world_id, world_name=c.world_name,
                     run_id=c.run_id, camera_uuid=c.bot_uuid, subject=True, first_person=True,
                     in_game=True, private_world=True)
                for i, t in enumerate(range(-50, 1100, 50))]

    def write(self, rows):
        self.camera.journal.write_text(''.join(json.dumps(row)+'\n' for row in rows), encoding='utf-8')

    def check(self):
        capture_proof.require_full_interval(self.camera, self.epoch, self.epoch+1000)

    def test_broker_window_and_server_identity_are_all_required(self):
        for key in self.env:
            with self.subTest(missing=key):
                self.assertIsNone(self.match(env={k: v for k, v in self.env.items() if k != key}))
        for changes in [dict(window=None), dict(window=('0x200020', 'Minecraft', 640, 480)),
                        dict(game_dir=self.root / 'other'), dict(display=':0'),
                        dict(session={**self.session, 'world_name': 'other'}),
                        dict(run_id='e'*32), dict(evidence={**self.evidence, 'world_id': 'wrong'}),
                        dict(evidence={**self.evidence, 'bot_uuid': ''}),
                        dict(env={**self.env, 'MINEASTR_CAPTURE_LAUNCH_ID': '../logs'})]:
            with self.subTest(changes=changes):
                self.assertIsNone(self.match(**changes))

    def test_every_frame_must_match_and_both_ends_are_bracketed(self):
        self.write(self.frames())
        self.check()
        for field, wrong in [('client_pid', 555), ('window_id', 444), ('display', ':0'),
                             ('game_dir', '/other'), ('launch_id', 'e'*32), ('world_id', 'other'),
                             ('run_id', 'e'*32), ('world_name', 'other'), ('camera_uuid', 'Dev'),
                             ('first_person', False), ('subject', False), ('in_game', False),
                             ('private_world', False), ('first_person', 'true')]:
            for index in (0, 5, -1):
                with self.subTest(field=field, index=index):
                    rows = self.frames(); rows[index][field] = wrong
                    self.write(rows)
                    with self.assertRaises(ValueError):
                        self.check()

    def test_one_good_frame_missing_sequence_stall_or_missing_tail_is_not_proof(self):
        rows = self.frames()
        stalled = [dict(r, seq=i) for i, r in enumerate(rows[:3] + rows[9:])]
        rollback = [dict(r) for r in rows]; rollback[2]['timestamp_ms'] -= 200
        for case in ([], rows[2:3], rows[1:], rows[:-1], rows[:3]+rows[4:], rows[:3]+rows[2:], stalled, rollback):
            self.write(case)
            with self.assertRaises(ValueError):
                self.check()
        self.write(rows[:-1])
        with self.camera.journal.open('ab') as f:
            f.write(json.dumps(rows[-1]).encode())  # no newline: still being written
        with self.assertRaises(ValueError):
            self.check()

    def test_does_not_read_another_game_or_launch_even_with_identical_timestamps(self):
        self.write(self.frames())
        for other in (replace(self.camera, launch_id='f'*32), replace(self.camera, game_dir=self.root / 'run-main')):
            with self.assertRaises(FileNotFoundError):
                capture_proof.require_full_interval(other, self.epoch, self.epoch+1000)

    def test_window_ownership_is_independent_of_whether_the_clip_is_publishable(self):
        row = self.frames()[5]; row['subject'] = False
        self.write([row])
        with self.camera.journal.open('ab') as f:
            f.write(b'{"seq":')
        with patch('capture_proof.time.time_ns', return_value=row['timestamp_ms']*1_000_000):
            self.assertTrue(asyncio.run(capture_proof.wait_for_window(self.camera)))
        self.assertFalse(self.camera.is_pov(row))

    def test_ffmpeg_must_stop_before_the_closing_render_witness(self):
        proc = Mock(); proc.poll.return_value = None; proc.wait.return_value = 255
        with patch('demo_driver.wait_for_window', new_callable=AsyncMock, return_value=True) as witness:
            end_ms, clean = asyncio.run(demo_driver.stop_window_capture(proc, self.camera))
            witness.assert_awaited_once_with(self.camera, after_ms=end_ms)
            self.assertTrue(clean)
            proc.send_signal.assert_called_once()
        proc.poll.return_value = 1
        self.assertFalse(asyncio.run(demo_driver.stop_window_capture(proc, self.camera))[1])

    def test_broker_propagates_the_same_nonce_and_spawn_pid_to_client_and_driver(self):
        jvm = Mock(pid=4127); driver = Mock(); driver.wait.return_value = 0
        with patch.dict(os.environ, {'MINEASTR_CLIENT_STATE_DIR': str(self.root / 'state')}), \
                patch('client_broker.acquire', return_value=Mock()), patch('client_broker.stop'), \
                patch('client_broker.port_listening', return_value=False), \
                patch('client_broker.window_of', return_value=self.window), \
                patch('client_command.base_argv', return_value=['test-client']), \
                patch('client_command.command_for', return_value=['test-client']), \
                patch('round_client.prepare_game_dir'), \
                patch('client_broker.subprocess.Popen', side_effect=[jvm, driver]) as spawn, \
                patch('builtins.print'):
            code = client_broker.run_owned('round-test', ['test-driver'], display=':79', world='Round 85',
                                          game_dir=str(self.game), trace=str(self.root/'trace'), log=str(self.root/'log'))
            self.assertEqual(code, 0)
            first, second = [c.kwargs['env'] for c in spawn.call_args_list]
            self.assertRegex(first['MINEASTR_CAPTURE_LAUNCH_ID'], '^[a-f0-9]{32}$')
            self.assertEqual(first['MINEASTR_CAPTURE_LAUNCH_ID'], second['MINEASTR_CAPTURE_LAUNCH_ID'])
            self.assertEqual(second['MINEASTR_CAPTURE_CLIENT_PID'], str(jvm.pid))
            self.assertIsNotNone(self.match(env=second))
            with patch('client_broker.alive', return_value=True):
                reuse = client_broker.ensure_running('round-test', timeout=0, leased=True)
            self.assertEqual(reuse['launch_id'], first['MINEASTR_CAPTURE_LAUNCH_ID'])

    def test_round_main_gates_ffmpeg_publication_and_keeps_telemetry(self):
        from types import SimpleNamespace
        args = SimpleNamespace(round=1, ready_seconds=1, world='Round 85', display=':79', port=1,
                               require_backend='baritone', dry_run=False, video=True, rrd=True, fps=30, video_gamma=1.5,
                               goal='raw_iron', goal_cn='铁', goal_count=1, max_seconds=30, poll=0,
                               graph_interval=0, blocked_grace=0)
        recording = self.game / 'mineastr' / 'recordings' / 'fixture'
        recording.mkdir(parents=True)
        sample = {**self.evidence, 'tick': 1, 'inventory': {'minecraft:raw_iron': 1}}
        status = {'execution_backend': 'baritone', 'agent': {'backend': 'baritone', 'state': 'online'}}
        for case in ('valid', 'Dev-frame', 'ambiguous-window'):
            with self.subTest(case=case), ExitStack() as stack:
                root = self.root / case
                self.write(self.frames()[:1])  # fresh native window witness before x11grab starts
                run = {'version': 1, 'run_id': self.run, 'state': 'running', 'nodes': []}
                worker = Mock(runs={self.run: run}, tokens={}, close=AsyncMock(),
                              _public=lambda r: r)
                async def control(command, _owner):
                    if command['action'] == 'stop':
                        run['state'] = 'stopped'
                    return {'run_id': self.run}
                evidence_reads = []
                async def query(_adapter, _run, op):
                    if op == 'evidence':
                        evidence_reads.append(run['state'])
                        if run['state'] == 'stopped':
                            raise RuntimeError('expired lease')
                        if len(evidence_reads) == 1:
                            return {**sample, 'tick': 0, 'inventory': {}}
                    return {'start': {'authorization': 'test'}, 'evidence': sample,
                            'record_start': {'started': True, 'dir': str(recording)},
                            'record_stop': {'complete': True}}[op]
                worker.control, worker._query = control, query
                def popen(argv, **kwargs):
                    self.assertEqual(argv[argv.index('-window_id')+1], str(self.camera.window_id))
                    self.assertEqual(argv[argv.index('-i')+1], self.camera.display)
                    self.assertEqual(argv[argv.index('-vf')+1], 'eq=gamma=1.5')
                    raw = Path(argv[-1]); self.assertEqual(raw.parent.name, 'diagnostics')
                    raw.write_bytes(b'x11grab test fixture')
                    return Mock()
                async def stop(_recorder, identity):
                    self.assertEqual(identity, self.camera)
                    rows = self.frames()
                    if case == 'Dev-frame':
                        rows[5]['camera_uuid'] = 'Dev'
                    self.write(rows)
                    return self.epoch+1000, True
                env = {**self.env, 'MINEASTR_RUNTIME_DIR': str(root), 'DEMO_OUTPUT': str(root / 'out'),
                       'DEMO_GRAPH_SNAPSHOT': str(root / 'graph'), 'DEMO_TRACE': str(root / 'trace'),
                       'MINEASTR_RECORD_NAV_TRACE': ''}
                stack.enter_context(patch.dict(os.environ, env))
                def stub(name, **kwargs):
                    return stack.enter_context(patch(name, **kwargs))
                stub('demo_driver.web.AppRunner', return_value=Mock(setup=AsyncMock(), cleanup=AsyncMock()))
                stub('demo_driver.web.TCPSite', return_value=Mock(start=AsyncMock()))
                stub('demo_driver.wait_ready', new=AsyncMock(return_value=('bridge', self.session, status)))
                stub('demo_driver.runner_module.SurvivalRunner', return_value=worker)
                stub('demo_driver.find_window', return_value=None if case=='ambiguous-window' else self.window)
                spawn = stub('demo_driver.subprocess.Popen', side_effect=popen)
                stub('demo_driver.stop_window_capture', new=stop)
                stub('demo_driver.ffprobe', return_value={'width': 32, 'height': 32, 'duration': 1, 'nb_frames': 30})
                stub('demo_driver.time.time', return_value=self.epoch/1000)
                stub('capture_proof.time.time_ns', return_value=self.epoch*1_000_000)
                full = stub('record_round_to_rerun.export', return_value=dict(video_frames=30, telemetry_samples=1, telemetry_warnings=[]))
                only = stub('record_round_to_rerun.export_telemetry_only', return_value=dict(telemetry_samples=1, telemetry_warnings=[]))
                stub('builtins.print')
                self.assertEqual(asyncio.run(demo_driver.round_main(args)), 0)
                self.assertEqual(spawn.called, case != 'ambiguous-window')
                self.assertEqual(full.called, case == 'valid')
                self.assertEqual(only.called, case != 'valid')
                exporter = full if full.called else only
                self.assertIn(root / 'out' / 'round-001.rrd', exporter.call_args.args)
                journal = json.loads((root / 'progress.log').read_text().splitlines()[-1])
                self.assertEqual(evidence_reads, ['running', 'running'])
                self.assertEqual(journal['initial_inventory'], {})
                self.assertEqual(journal['final_inventory'], {'minecraft:raw_iron': 1})
                self.assertEqual(journal['final_tick'], 1)
                self.assertEqual(bool(journal['video']), case == 'valid')
                self.assertEqual((root / 'out' / 'round-001-original.mp4').exists(), case == 'valid')
                if case == 'Dev-frame':
                    self.assertEqual(Path(journal['diagnostic_video']).read_bytes(), b'x11grab test fixture')

    @unittest.skipUnless(importlib.util.find_spec('rerun') and all(map(shutil.which, ('ffmpeg', 'ffprobe', 'rerun'))),
                         'requires offline Rerun and FFmpeg')
    def test_real_rrd_contains_video_only_for_an_attested_clip(self):
        # Synthetic pixels test export wiring only; these are never represented as a game session.
        video = self.root / 'fixture.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=32x32:r=10:d=1',
                        '-c:v', 'libx264', '-threads', '1', str(video)], check=True, timeout=30)
        probe = demo_driver.ffprobe(video); raw = video.read_bytes()
        self.write(self.frames())
        def verify(clean=True):
            return capture_proof.verify_clip(video, self.camera, start_ms=self.epoch, end_ms=self.epoch+1000,
                                             probe=probe, clean_stop=clean)
        clip = verify()
        with self.assertRaises(ValueError):
            verify(False)
        telemetry = self.root / 'telemetry'; telemetry.mkdir()
        row = dict(v=1, session='test', kind='player_state', t_ms=self.epoch+40, pos=[1, 64, 2])
        (telemetry / '0001.jsonl').write_text(json.dumps(row), encoding='utf-8')
        log = self.root / 'round.log'
        log.write_text("GRAPH 0.05 ('running', '', [('cave', 'active', None, [])])\n", encoding='utf-8')
        for name, proof, epoch, expected in [('complete', clip, self.epoch, True),
                                            ('diagnostic', video, self.epoch, False),
                                            ('missing', None, self.epoch, False),
                                            ('wrong-clock', clip, self.epoch+1, False)]:
            with self.subTest(name=name):
                if name == 'diagnostic':
                    rows = self.frames()
                    rows[4]['camera_uuid'] = 'Dev'
                    self.write(rows)
                    with self.assertRaises(ValueError):
                        verify()
                output = self.root / f'{name}.rrd'
                demo_driver.export_round_replay(proof, log, output, '测试', telemetry, epoch, lambda *_: None)
                subprocess.run(['rerun', 'rrd', 'verify', str(output)], check=True, capture_output=True, timeout=30)
                contents = subprocess.check_output(['rerun', 'rrd', 'print', '-vvv', str(output)], text=True, timeout=30)
                self.assertIn('/bot/position', contents)
                self.assertEqual('/gameplay' in contents, expected)
                self.assertEqual('/plan' in contents, expected)
        self.assertEqual(video.read_bytes(), raw)
        video.write_bytes(raw+b'x')
        self.assertFalse(clip.unchanged())


if __name__ == '__main__':
    unittest.main()
