"""Replay plan changes and align server recordings with the gameplay capture clock."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

from record_round_to_rerun import export, plan_records
from record_to_rerun import parse_mod_jsonl


class ReplayPlanTest(unittest.TestCase):
    def test_plan_and_milestones_share_the_capture_clock(self):
        with TemporaryDirectory() as root:
            log = Path(root) / 'round.log'
            log.write_text(
                'GRAPH 0.52 ' + repr(('running', '', [('wood', 'active', None, [])])) + '\n'
                'GRAPH 1.00 ' + repr(('running', '', [('wood', 'active', None, [])])) + '\n'
                'GRAPH 5.00 ' + repr(('running', '', [('wood', 'verified', None, []),
                                                       ('cave', 'active', None, [])])) + '\n'
                'PLAN_META 5.00 {"wood":{"title":"原木"},"cave":{"title":"进洞","depends_on":["wood"]}}\n'
                'GRAPH 6.00 ' + repr(('running', '[cave:no_mouth] no mouth',
                                      [('cave', 'blocked', "can't enter", [])])) + '\n'
                '01:00:03 EVIDENCE MILESTONE minecraft:stone_pickaxe count=1 tick=103 t=3.25s\n'
                '01:00:10 INFO SUMMARY verified=False duration=7.00s\n', encoding='utf-8')
            plan, events, count = plan_records(log, '获得铁镐')

        self.assertEqual(count, 4)
        self.assertEqual([time for time, _ in plan], [0.0, 0.52, 5.0, 6.0])
        self.assertNotIn('进洞', plan[1][1])
        self.assertNotIn('原木', plan[1][1])
        self.assertIn('依赖：原木', plan[2][1])
        self.assertIn('已核验　原木', plan[3][1])
        self.assertIn(r'\[cave:no\_mouth\]', plan[3][1])
        self.assertIn((6.0, 'WARN', "进洞 · 阻塞：can't enter"), events)
        self.assertEqual([time for time, _, text in events if 'minecraft:stone_pickaxe' in text], [3.25])
        self.assertEqual(events[-1], (7.0, 'WARN', '本轮结束：目标未核验'))

    def test_telemetry_keeps_the_video_offset_and_excludes_out_of_range_rows(self):
        epoch = 1_800_000_000_000
        envelope = {'v': 1, 'session': 'agent-run'}
        with TemporaryDirectory() as root:
            path = Path(root)
            rows = [
                dict(envelope, t_ms=epoch - 20, type='player_state', pos=[0, 64, 0]),
                dict(envelope, t_ms=epoch + 400, type='player_state', pos=[2, 65, 3]),
                dict(envelope, t_ms=epoch + 650, type='block_break', pos=[3, 66, 3],
                     player_pos=[2, 65, 3], previous='minecraft:oak_log'),
                dict(envelope, t_ms=epoch + 1050, type='craft', item='minecraft:oak_planks'),
                {'t': 0.5, 'entity': 'plots/health', 'kind': 'scalar', 'payload': 20},
            ]
            (path / '000001.jsonl').write_text('\n'.join(map(json.dumps, rows)), encoding='utf-8')
            recording = parse_mod_jsonl(path, capture_start_ms=epoch, capture_duration=1)

        self.assertEqual(recording.trail(), [(0.4, (2.0, 65.0, 3.0))])
        self.assertEqual([(e.t, e.kind, e.label, e.player_position) for e in recording.events],
                         [(0.65, 'block_break', 'minecraft:oak_log', (2.0, 65.0, 3.0))])

    @unittest.skipUnless(importlib.util.find_spec('rerun') and shutil.which('rerun'), 'requires rerun-sdk and CLI')
    def test_no_video_or_empty_plan_exports_only_observed_server_data(self):
        from demo_driver import export_round_replay
        epoch = 1_800_000_000_000
        with TemporaryDirectory() as root:
            path = Path(root)
            log = path / 'round.log'
            log.write_text("GRAPH 0.09 ('blocked', 'not ready', [])\n", encoding='utf-8')
            row = dict(v=1, session='test', kind='player_state', t_ms=epoch + 40, pos=[97.47, 97, -78.5])
            (path / '0001.jsonl').write_text(json.dumps(row), encoding='utf-8')
            messages = []
            for label, video in [('no-window', None), ('empty-plan', path / 'unusable.mp4')]:
                with self.subTest(label=label):
                    output = path / f'{label}.rrd'
                    export_round_replay(video, log, output, '获得铁镐', path, epoch,
                                        lambda message, *_: messages.append(message))
                    self.assertFalse((path / f'{label}-telemetry.rrd').exists())
                    telemetry = output  # the primary artifact itself must not contain any gameplay
                    self.assertTrue(telemetry.is_file())
                    subprocess.run(['rerun', 'rrd', 'verify', str(telemetry)], check=True, capture_output=True, timeout=30)
                    contents = subprocess.check_output(['rerun', 'rrd', 'print', '-vvv', str(telemetry)],
                                                       text=True, timeout=30)
                    self.assertIn('/bot/position', contents)
                    self.assertNotIn('/gameplay', contents)
                    self.assertNotIn('/plan', contents)
            self.assertTrue(any('仅服务器遥测' in message for message in messages))

    @unittest.skipUnless(importlib.util.find_spec('rerun'), 'requires rerun-sdk')
    def test_no_server_pose_does_not_create_a_replay(self):
        from demo_driver import export_round_replay
        with TemporaryDirectory() as root:
            path = Path(root)
            (path / '0001.jsonl').write_text('{}\n', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'no recorded .* positions'):
                export_round_replay(None, path / 'round.log', path / 'round.rrd', '获得铁镐', path,
                                    1_800_000_000_000, lambda *_: None)
            self.assertEqual(list(path.glob('*.rrd')), [])

    @unittest.skipUnless(importlib.util.find_spec('rerun') and shutil.which('rerun') and shutil.which('ffmpeg'),
                         'requires rerun-sdk, Rerun CLI and FFmpeg')
    def test_exports_video_plan_and_telemetry_in_one_recording(self):
        with TemporaryDirectory() as root:
            path = Path(root)
            video = path / 'capture.mp4'
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=s=32x32:r=10:d=1',
                            '-c:v', 'libx264', '-threads', '1', str(video)], check=True, timeout=30)
            log = path / 'capture.log'
            log.write_text("GRAPH 0.25 ('running', '', [('wood', 'active', None, [])])\n", encoding='utf-8')
            epoch = 1_800_000_000_000
            rows = [
                {'t_ms': epoch + 150, 'kind': 'player_state', 'pos': [2, 65, 3]},
                {'t_ms': epoch + 400, 'kind': 'player_state', 'pos': [3, 65, 3]},
                {'t_ms': epoch + 550, 'kind': 'craft', 'item': 'minecraft:oak_planks', 'count': 4},
            ]
            (path / '0001.jsonl').write_text('\n'.join(json.dumps(dict(row, v=1, session='test'))
                                                       for row in rows), encoding='utf-8')
            output = path / 'capture.rrd'
            result = export(video, log, output, telemetry_path=path, capture_start_ms=epoch)
            self.assertEqual(result['video_frames'], 10)
            self.assertEqual(result['telemetry_samples'], 2)
            self.assertEqual(result['telemetry_events'], 1)
            subprocess.run(['rerun', 'rrd', 'verify', str(output)], check=True, capture_output=True, timeout=30)
            contents = subprocess.check_output(['rerun', 'rrd', 'print', '-vvv', str(output)], text=True, timeout=30)
            for fragment in ('replay_time', '/gameplay', '/plan', '/events', '/bot/recent_trail', '/plots/speed',
                             '/plots/y', '/timeline/actions', 'Craft: minecraft:oak_planks x4'):
                self.assertIn(fragment, contents)
