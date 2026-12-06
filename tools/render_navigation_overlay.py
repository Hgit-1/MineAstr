#!/usr/bin/env python3
"""Render a synchronized X/Z navigation inset onto a continuous recording.

Trace points come from the opt-in Node recorder. This program never reads the
world save and cannot change playback speed or substitute missing telemetry.
"""
import argparse
from collections import deque
import json
import math
from pathlib import Path
import subprocess
import tempfile

HEADER = '''[Script Info]
ScriptType: v4.00+
PlayResX: 854
PlayResY: 480
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Map,Noto Sans CJK SC,12,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
'''


def stamp(seconds):
    ticks = round(seconds * 100)
    return f'{ticks // 360000}:{ticks // 6000 % 60:02}:{ticks // 100 % 60:02}.{ticks % 100:02}'


def dialogue(start, end, layer, text):
    return f'Dialogue: {layer},{stamp(start)},{stamp(end)},Map,,0,0,0,,{text}\n'


def drawing(color, points, alpha='00'):
    x, y = points[0]
    lines = ' '.join(f'{a} {b}' for a, b in points[1:])
    return r'{\an7\pos(0,0)\1c&H' + color + r'&\1a&H' + alpha + r'&\p1}' + f'm {x} {y} l {lines}'


def stroke(a, b, width=2):
    dx, dy = b[0] - a[0], b[1] - a[1]
    distance = math.hypot(dx, dy)
    if not distance:
        return None
    ox, oy = -dy * width / distance / 2, dx * width / distance / 2
    return [(round(x + ox * sign), round(y + oy * sign)) for (x, y), sign in
            ((a, 1), (b, 1), (b, -1), (a, -1))]


def render_trace(records, start_ms, duration):
    yield HEADER
    current = None
    route = []
    trail = deque(maxlen=64)
    changes = sorted((event for event in records if event['time_ms'] >= start_ms),
                     key=lambda event: event['time_ms'])
    route_time = -1
    index = 0
    for step in range(math.ceil(duration * 4)):
        start = step / 4
        end = min(duration, start + .25)
        clock = start_ms + start * 1000
        while index < len(changes) and changes[index]['time_ms'] <= clock:
            event = changes[index]
            index += 1
            if event['type'] == 'route':
                route = event['points']
                route_time = event['time_ms']
            elif event['type'] == 'position':
                point = tuple(event['point'])
                if current and (event['time_ms'] - current[0] > 1500 or math.dist(point, current[1]) > 8):
                    trail.clear()
                    if route_time <= current[0]:
                        route = []
                if not trail or trail[-1] != point:
                    trail.append(point)
                current = event['time_ms'], point
        if current is None or clock - current[0] > 1500:
            continue
        _, (x, y, z) = current
        def map_point(point):
            px, _, pz = point
            return (round(748 + (px - x) * 4), round(109 + (pz - z) * 4))
        yield dialogue(start, end, 0, drawing('231A12', [(649, 14), (843, 14), (843, 187), (649, 187)], '30'))
        yield dialogue(start, end, 2, r'{\an7\pos(658,20)}寻路俯视图 · X/Z')
        yield dialogue(start, end, 2, r'{\an7\pos(818,20)}N ↑')
        yield dialogue(start, end, 2, r'{\an7\pos(658,166)}{\1c&H7FEBFF&}规划路线 {\1c&H90FF9F&}实际轨迹' + f'   Y {y:.1f}')
        for coords, color in ((route, '7FEBFF'), (trail, '90FF9F')):
            points = [map_point(p) for p in coords]
            for a, b in zip(points, points[1:]):
                if not all(651 <= u <= 840 and 40 <= v <= 161 for u, v in (a, b)):
                    continue
                if polygon := stroke(a, b):
                    yield dialogue(start, end, 1, drawing(color, polygon))
        yield dialogue(start, end, 2, drawing('FFFFFF', [(748, 105), (752, 109), (748, 113), (744, 109)]))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('input', type=Path)
    cli.add_argument('trace', type=Path)
    cli.add_argument('output', type=Path)
    cli.add_argument('--start-ms', required=True, type=int, help='Wall-clock epoch milliseconds at first captured frame')
    args = cli.parse_args()
    if args.input.resolve() == args.output.resolve():
        cli.error('Use a separate output to preserve the original recording.')
    duration = float(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
        '-of', 'csv=p=0', str(args.input)], text=True))
    records = [json.loads(line) for line in args.trace.read_text().splitlines() if line.strip()]
    if not any(r['type'] == 'position' and args.start_ms <= r['time_ms'] <= args.start_ms + duration * 1000
               for r in records):
        cli.error('No recorded positions overlap this recording.')
    with tempfile.TemporaryDirectory() as directory:
        (Path(directory) / 'route.ass').write_text(''.join(render_trace(records, args.start_ms, duration)), encoding='utf-8')
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-n', '-i', str(args.input.resolve()),
            '-vf', 'ass=route.ass', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '19',
            '-c:a', 'copy', '-movflags', '+faststart', str(args.output.resolve())], cwd=directory, check=True)


if __name__ == '__main__':
    main()
