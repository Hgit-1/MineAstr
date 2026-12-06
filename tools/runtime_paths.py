#!/usr/bin/env python3
"""Single source of truth for persistent run state.

Every previous unattended session wrote its state to ``/tmp`` (progress log,
nightly summary, flow snapshot, per-round route traces, loop logs).  ``/tmp``
is tmpfs on this machine, so a reboot erased the only copy of the audit trail
twice.  This module moves that state into the plugin worktree:

    auto-survival-plugin/runtime-state/
        progress.log              one line per round / milestone
        nightly.md                rolling cross-night summary
        flow-state.json           latest plan-graph snapshot (port 8938)
        logs/round-NNN.log        per-round driver log (GRAPH lines live here)
        rounds/round-NNN-route.jsonl   per-round navigation trace
        build-report.md           in-game build results
        survival-runs.json        plugin scheduler checkpoint

The directory is listed in the plugin worktree's ``.gitignore``: it is a
workspace artefact, not a tracked file.

Overrides (all optional, absolute or relative to the mod worktree):

    MINEASTR_RUNTIME_DIR      root directory
    DEMO_OUTPUT               directory holding per-round recordings
    DEMO_GRAPH_SNAPSHOT       flow-state.json path
    DEMO_TRACE                navigation trace path for one round

Nothing here creates a directory as a side effect of being imported; call
:func:`ensure` (or any ``*_for`` helper) when running for real.
"""
from __future__ import annotations

import os
from pathlib import Path

MOD_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ROOT = MOD_ROOT.parent / 'auto-survival-plugin'


def runtime_dir() -> Path:
    raw = os.environ.get('MINEASTR_RUNTIME_DIR')
    return Path(raw).expanduser() if raw else PLUGIN_ROOT / 'runtime-state'


def _under(value: str | None, fallback: Path) -> Path:
    if not value:
        return fallback
    path = Path(value).expanduser()
    return path if path.is_absolute() else (MOD_ROOT / path)


def output_dir() -> Path:
    """Where per-round raw recordings are written (``DEMO_OUTPUT``)."""
    return _under(os.environ.get('DEMO_OUTPUT'), runtime_dir() / 'recordings')


def flow_state_path() -> Path:
    """Live plan snapshot served by ``tools/task_graph_server.py`` (8938)."""
    return _under(os.environ.get('DEMO_GRAPH_SNAPSHOT'), runtime_dir() / 'flow-state.json')


def trace_path(round_number: int | None = None) -> Path:
    """Navigation trace (JSONL). One file per round when a number is given."""
    if round_number is None:
        return _under(os.environ.get('DEMO_TRACE'), runtime_dir() / 'rounds' / 'route.jsonl')
    name = f'round-{round_number:03d}-route.jsonl'
    return _under(os.environ.get('DEMO_TRACE'), runtime_dir() / 'rounds' / name)


def round_log(round_number: int) -> Path:
    return _under(None, runtime_dir() / 'logs' / f'round-{round_number:03d}.log')


def progress_log() -> Path:
    return _under(None, runtime_dir() / 'progress.log')


def nightly_summary() -> Path:
    return _under(None, runtime_dir() / 'nightly.md')


def build_report() -> Path:
    return _under(None, runtime_dir() / 'build-report.md')


def runs_checkpoint() -> Path:
    """Plugin scheduler checkpoint, kept next to the logs it belongs to."""
    return _under(None, runtime_dir() / 'survival-runs.json')


def ensure() -> Path:
    """Create the directory tree; returns the runtime root."""
    root = runtime_dir()
    for path in (root, output_dir(), root / 'logs', root / 'rounds'):
        path.mkdir(parents=True, exist_ok=True)
    return root


def describe() -> dict:
    """Current effective paths, for logging at the top of a round."""
    return {
        'runtime_dir': str(runtime_dir()),
        'output_dir': str(output_dir()),
        'flow_state': str(flow_state_path()),
        'trace': str(trace_path()),
        'progress_log': str(progress_log()),
        'nightly_summary': str(nightly_summary()),
        'build_report': str(build_report()),
    }
