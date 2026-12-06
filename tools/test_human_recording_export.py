import importlib.util
import json
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import record_to_rerun as exporter


class HumanRecordingExportTest(unittest.TestCase):
    def make_session(self, root):
        rows = [
            ('session_start', 0, {}),
            ('player_state', 50, {'pos': {'x': 1, 'y': 64, 'z': 2}, 'health': 20, 'food': 18,
                                  'on_ground': True, 'block_pos': {'x': 1, 'y': 64, 'z': 2},
                                  'feet_block': 'minecraft:grass_block'}),
            ('inventory_snapshot', 50, {'slots': [], 'armor': [], 'off_hand': []}),
            ('input_movement', 100, {'pos': {'x': 2, 'y': 64, 'z': 2}, 'forward': 1, 'yaw': 15}),
            ('block_break', 150, {'pos': {'x': 3, 'y': 64, 'z': 2}, 'previous': 'minecraft:oak_log',
                                  'player_pos': {'x': 2.25, 'y': 64, 'z': 2}}),
            ('block_place', 175, {'pos': {'x': 4, 'y': 64, 'z': 2}, 'current': 'minecraft:crafting_table'}),
            ('craft', 200, {'item': 'minecraft:oak_planks', 'count': 4}),
            ('inventory_snapshot', 250, {'slots': [{'id': 'minecraft:oak_planks', 'count': 4}]}),
            ('record_marker', 500, {'label': 'start furnace'}),
            ('input_movement', 12_000, {'pos': {'x': 8, 'y': 64, 'z': 2}}),
            ('smelt', 12_100, {'item': 'minecraft:iron_ingot', 'count': 1}),
            ('session_stop', 12_300, {}),
        ]
        for index, group in enumerate((rows[:4], rows[4:]), 1):
            with (root / f'{index:04d}.jsonl').open('w') as stream:
                for kind, ms, data in group:
                    stream.write(json.dumps({'v': 1, 'session': 'fixture', 'kind': kind,
                                             't_ms': 1_790_000_000_000 + ms, **data}) + '\n')
        (root / 'ignored.jsonl').write_text('not a segment')

    def test_reads_java_envelope_across_segments(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            self.make_session(path)
            session = exporter.parse_mod_jsonl(path)
            self.assertEqual([0.05, 0.1, 0.25, 12.0], [row.t for row in session.samples])
            self.assertEqual(session.samples[0].values['health'], 20)
            self.assertEqual(session.samples[0].text['inventory'], '(空)')
            self.assertEqual(json.loads(session.samples[1].text['input'])['forward'], 1)
            self.assertEqual(session.samples[2].text['inventory'], 'oak_planks×4')
            self.assertEqual([event.kind for event in session.events],
                             ['block_break', 'block_place', 'craft', 'record_marker', 'smelt'])
            self.assertEqual(session.events[0].position, (3, 64, 2))
            self.assertEqual(session.events[0].player_position, (2.25, 64, 2))
            self.assertEqual(session.events[2].count, 4)
            self.assertEqual(session.events[3].label, 'start furnace')
            self.assertEqual(session.ground[(None, (1, 63, 2))], 'minecraft:grass_block')
            self.assertEqual([len(section) for section in exporter._trail_sections(session)], [2, 1])

    def test_player_video_uses_the_session_clock_even_when_decimated(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            self.make_session(path)
            frames = path / 'player-video'
            frames.mkdir()
            for name in ('1789999999999.jpg', '1790000000100.jpg', '1790000000275.jpg',
                         '1790000012301.jpg', 'unrelated.jpg', 'frame.partial'):
                (frames / name).touch()
            session = exporter.parse_mod_jsonl(path, every=2)
            self.assertEqual([.1, .275], [t for t, _ in session.player_frames])
            self.assertEqual([], exporter.parse_mod_jsonl(path, want_player_video=False).player_frames)

    @unittest.skipUnless(importlib.util.find_spec('rerun') and shutil.which('rerun') and shutil.which('ffmpeg'),
                         'requires Rerun SDK/CLI and FFmpeg to make the fixture JPEG')
    def test_exports_player_video_and_actions_on_the_same_rrd_timeline(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            self.make_session(path)
            frames = path / 'player-video'
            frames.mkdir()
            jpeg = frames / '1790000000150.jpg'
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:s=32x32',
                            '-frames:v', '1', '-threads', '1', str(jpeg)], check=True, timeout=10)
            (frames / '1790000000250.jpg').write_bytes(jpeg.read_bytes())
            output = path / 'session.rrd'
            result = subprocess.run([sys.executable, exporter.__file__, '--source', 'mod', str(path),
                                     '--out', str(output), '--json'], check=True, capture_output=True,
                                    text=True, timeout=30)
            self.assertEqual(2, json.loads(result.stdout)['video_frames'])
            subprocess.run(['rerun', 'rrd', 'verify', str(output)], check=True, capture_output=True, timeout=30)
            contents = subprocess.check_output(['rerun', 'rrd', 'print', '-vvv', str(output)], text=True, timeout=30)
            for fragment in ('/camera/video', 'image/jpeg', 'Player video', 'round_time', '/timeline/actions'):
                self.assertIn(fragment, contents)

    @unittest.skipUnless(importlib.util.find_spec('rerun'), 'requires rerun-sdk')
    def test_exports_real_rrd(self):
        cli = shutil.which('rerun')
        if cli is None:
            self.skipTest('requires the Rerun CLI to verify the archive')
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            self.make_session(path)
            output = path / 'session.rrd'
            result = subprocess.run([sys.executable, '-E', '-P', exporter.__file__, '--source', 'mod',
                                     str(path), '--out', str(output), '--json'],
                                    check=True, capture_output=True, text=True, timeout=30)
            self.assertEqual(json.loads(result.stdout)['frames'], 4)
            self.assertGreater(output.stat().st_size, 0)
            subprocess.run([cli, 'rrd', 'verify', str(output)], check=True, capture_output=True, timeout=30)
            contents = subprocess.check_output([cli, 'rrd', 'print', '-vv', str(output)], text=True, timeout=30)
            for fragment in ('round_time', '/text/input', '/bot/recent_trail', '/world/sampled_ground',
                             '/world/affected_block', '/plots/speed', '/plots/y', '/timeline/actions',
                             'VisibleTimeRanges:ranges', 'BlueprintActivationCommand'):
                self.assertIn(fragment, contents)
            detailed = subprocess.check_output([cli, 'rrd', 'print', '-vvv', str(output)], text=True, timeout=30)
            for fragment in ('Duration(ns)', '3D - Full trail', '3D - Last 10 seconds', 'Actions - click a timestamp',
                             'Dig: minecraft:oak_log | block 3, 64, 2 | player 2.25, 64.00, 2.00',
                             'Craft: minecraft:oak_planks x4', 'Note: start furnace', 'Smelt: minecraft:iron_ingot x1'):
                self.assertIn(fragment, detailed)
            root = subprocess.check_output([cli, 'rrd', 'print', '--entity', '/', '-vvv', str(output)],
                                           text=True, timeout=30)
            self.assertIn('ViewCoordinates:xyz', root)
            # Rerun ViewDir codes: Right=3, Up=1, Back=6. Y is up at the scene root.
            self.assertRegex(root, r'\[\[3,\s*1,\s*6\]\]')


if __name__ == '__main__':
    unittest.main()
