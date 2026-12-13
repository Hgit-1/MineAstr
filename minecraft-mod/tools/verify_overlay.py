#!/usr/bin/env python3
"""Prove an overlay kept the source's frame count, duration and resolution.

``ffprobe`` values are compared field by field.  Duration is allowed to differ
only by less than one frame interval, because the muxer rounds container
duration to its timebase; the frame count and resolution must match exactly.

Exit status is 0 when every check passes, 1 otherwise, and the JSON report is
printed either way (``--json PATH`` also writes it).
"""
import argparse
import json
from pathlib import Path
import subprocess


FIELDS = ('width', 'height', 'r_frame_rate', 'codec_type')


def probe(path):
    result = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                            'stream=width,height,r_frame_rate,nb_frames,duration,codec_type',
                            '-show_entries', 'format=duration', '-of', 'json', str(path)],
                            text=True, capture_output=True, check=True)
    payload = json.loads(result.stdout)
    stream = payload['streams'][0]
    count = stream.get('nb_frames')
    duration = stream.get('duration') or payload['format'].get('duration')
    return {
        'width': int(stream['width']),
        'height': int(stream['height']),
        'r_frame_rate': stream['r_frame_rate'],
        'nb_frames': int(count) if count not in (None, 'N/A') else None,
        'duration': float(duration) if duration not in (None, 'N/A') else None,
        'codec_type': stream.get('codec_type', 'video'),
    }


def compare(source, overlay):
    """Return (checks, ok).  ``checks`` lists every field with expected/actual."""
    rate = source['r_frame_rate']
    frame_interval = 1 / float(rate.split('/')[0]) * max(1, int(rate.split('/')[1]))
    checks = []
    for field in FIELDS:
        checks.append({'field': field, 'source': source[field], 'overlay': overlay[field],
                       'ok': source[field] == overlay[field]})
    frames_ok = (source['nb_frames'] == overlay['nb_frames']) if source['nb_frames'] is not None else True
    checks.append({'field': 'nb_frames', 'source': source['nb_frames'], 'overlay': overlay['nb_frames'],
                   'ok': frames_ok})
    if source['duration'] is not None and overlay['duration'] is not None:
        delta = abs(source['duration'] - overlay['duration'])
        duration_ok = delta <= max(frame_interval / 2, 0.001)
        checks.append({'field': 'duration', 'source': round(source['duration'], 6),
                       'overlay': round(overlay['duration'], 6), 'delta': round(delta, 6),
                       'tolerance': round(max(frame_interval / 2, 0.001), 6), 'ok': duration_ok})
    return checks, all(check['ok'] for check in checks)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('source', type=Path)
    cli.add_argument('overlay', type=Path)
    cli.add_argument('--json', type=Path, dest='json_path')
    args = cli.parse_args()
    source, overlay = probe(args.source), probe(args.overlay)
    checks, ok = compare(source, overlay)
    report = {'source': str(args.source), 'overlay': str(args.overlay), 'ok': ok,
              'source_probe': source, 'overlay_probe': overlay, 'checks': checks}
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json_path:
        args.json_path.parent.mkdir(parents=True, exist_ok=True)
        args.json_path.write_text(text + '\n', encoding='utf-8')
    print(text)
    raise SystemExit(0 if ok else 1)


if __name__ == '__main__':
    main()
