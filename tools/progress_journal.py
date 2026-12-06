#!/usr/bin/env python3
"""Append-only run journal that survives a reboot.

``/tmp/mineastr-progress.log`` was the only record of what each unattended
round did, and a tmpfs reboot deleted it.  This module writes the same facts
into ``auto-survival-plugin/runtime-state/progress.log``, one JSON object per
line, and keeps a human-readable ``nightly.md`` next to it.

Two writers exist:

* :func:`record` - one round's outcome (run id, per-milestone tick, blocking
  reason, runtime hash, timings, video path).  Called by ``tools/demo_driver.py``
  at the end of a round and by ``tools/publish_round.py`` after publishing.
* :func:`note` - a free-form line (service start, test baseline, build run).

The file is append-only and flushed on every write, so a crash mid-round loses
at most the last line.  Other workstreams in the same worktree also append
free-form Markdown to this file; :func:`read_all` keeps the JSON records and
ignores the prose instead of failing, and :func:`note` writes prose as a JSON
record so the two kinds stay separable.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from runtime_paths import nightly_summary, progress_log

FIELDS = ('kind', 'round', 'run_id', 'world_id', 'duration_s', 'verified',
          'milestones', 'blocked_reason', 'runtime_hash', 'video', 'notes')


def _append(path: Path, line: str, *, owner: str | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a', encoding='utf-8') as stream:
        stream.write(line.rstrip('\n') + '\n')
        stream.flush()
        os.fsync(stream.fileno())


def record(**fields) -> dict:
    """Append one structured round/event record and refresh ``nightly.md``."""
    entry = {'at': time.strftime('%Y-%m-%dT%H:%M:%S%z')}
    for key in FIELDS:
        if key in fields:
            entry[key] = fields[key]
    for key, value in fields.items():
        entry.setdefault(key, value)
    _append(progress_log(), json.dumps(entry, ensure_ascii=False, sort_keys=True))
    refresh_nightly()
    return entry


def note(text: str, **fields) -> dict:
    return record(kind='note', notes=text, **fields)


def read_all(path: Path | None = None) -> list[dict]:
    path = path or progress_log()
    if not path.exists():
        return []
    entries = []
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        line = line.strip()
        if not line.startswith('{'):
            continue  # prose another workstream appended; not a record
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue  # a torn line from a crash is skipped, not guessed at
        if isinstance(value, dict):
            entries.append(value)
    return entries


def rounds(path: Path | None = None) -> list[dict]:
    """Completed rounds only.

    A round writes a ``start`` record when the run begins and a ``round`` record
    when it ends. Counting both made the summary list every round twice, with
    the start line carrying no duration or outcome.
    """
    return [entry for entry in read_all(path)
            if entry.get('kind') == 'round' and entry.get('duration_s') is not None]


def refresh_nightly(path: Path | None = None) -> Path:
    """Rewrite ``nightly.md`` from the journal: a rolling, restart-proof summary."""
    target = path or nightly_summary()
    entries = read_all()
    done = [e for e in entries if e.get('kind') == 'round' and e.get('duration_s') is not None]
    notes = [e for e in entries if e.get('kind') == 'note']
    verified = [e for e in done if e.get('verified')]
    lines = ['# MineAstr 夜间运行小结', '',
             '本文件由 `tools/progress_journal.py` 从 `progress.log` 重新生成，',
             '不再依赖 `/tmp`，重启后可完整恢复。', '']
    lines.append(f'- 记录轮次：{len(done)}（已核验 {len(verified)}）')
    if done:
        last = done[-1]
        lines.append(f"- 最近一轮：round {last.get('round')} · {last.get('run_id', '?')}"
                     f" · {'已核验' if last.get('verified') else '未通过'}"
                     f"{' · ' + str(last.get('blocked_reason')) if last.get('blocked_reason') else ''}")
    lines += ['', '## 轮次', '',
              '| 轮 | run_id | 时长 s | 结果 | 阻塞原因 | 视频 |',
              '|---|---|---|---|---|---|']
    for entry in done:
        lines.append('| {round} | {run_id} | {duration} | {result} | {reason} | {video} |'.format(
            round=entry.get('round', '?'),
            run_id=str(entry.get('run_id', '?'))[:12],
            duration=entry.get('duration_s', '?'),
            result='通过' if entry.get('verified') else '未通过',
            reason=(entry.get('blocked_reason') or '')[:60],
            video=Path(str(entry.get('video'))).name if entry.get('video') else ''))
    if notes:
        lines += ['', '## 其他记录', '']
        for entry in notes[-40:]:
            lines.append(f"- {entry.get('at', '')} {entry.get('notes', '')}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return target


if __name__ == '__main__':
    import argparse

    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--refresh', action='store_true', help='rewrite nightly.md from the journal')
    cli.add_argument('--show', action='store_true', help='print the last records')
    cli.add_argument('--note', help='append a free-form note')
    args = cli.parse_args()
    if args.note:
        note(args.note)
    if args.refresh:
        print(refresh_nightly())
    if args.show:
        for entry in read_all()[-20:]:
            print(json.dumps(entry, ensure_ascii=False))
