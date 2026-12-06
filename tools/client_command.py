#!/usr/bin/env python3
"""Build the dev-client command line, once, for every launcher in ``tools/``.

The classpath has ~90 bootstrap jars resolved by moddev, so the command line is
captured once from a Gradle-launched client and cached in
``build/moddev/clientCommand.json``.  Later launches reuse the cache, which is
what keeps a per-round launch down to a few seconds of JVM start.

Capture used to enumerate every ``net.neoforged.devlaunch.Main`` process and
SIGTERM it, which killed other workstreams' clients.  It now starts Gradle in
its own session and stops only that session's process tree - the processes this
call created - and never searches by process name.

``--quickPlaySingleplayer`` cannot be passed through ``./gradlew runClient
--args`` on this setup (moddev puts the value where the main class belongs), so
the program-argument file is copied and the quick-play pair appended.  Each
owner gets its own copy (``quickPlayArgs-<owner>.txt``) so two launches cannot
overwrite each other's world name.

Usage::

    import client_command
    argv = client_command.command_for('Round 085', owner='main')
    spec = client_command.spec_for('main', argv, display=':85', world='Round 085',
                                   cwd=ROOT / 'run-main', log=Path('/tmp/client.log'))
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODDEV = ROOT / 'build' / 'moddev'
CACHE = MODDEV / 'clientCommand.json'


def base_argv() -> list[str] | None:
    """The cached JVM command line, or None when it was never captured."""
    if not CACHE.is_file():
        return None
    try:
        argv = json.loads(CACHE.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return argv if isinstance(argv, list) and argv else None


def capture(timeout: float = 300.0) -> list[str]:
    """Start Gradle's client once, read its argv, then stop only our own tree.

    ``start_new_session=True`` makes this call's Gradle process the leader of a
    new session, so ``killpg`` affects exactly the JVMs it spawned.  No other
    workstream's client can be inside that group, which is the whole difference
    from the old enumerate-and-SIGTERM version.
    """
    print('capturing the runClient command line from Gradle…', file=sys.stderr, flush=True)
    # A reused Gradle daemon launches the JVM outside our process tree.
    process = subprocess.Popen(['bash', './gradlew', '--offline', '--no-daemon', 'runClient'], cwd=ROOT,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=True)
    argv = None
    deadline = time.time() + timeout
    try:
        while time.time() < deadline:
            argv = _own_tree_client_argv(process.pid)
            if argv:
                break
            if process.poll() is not None:
                break
            time.sleep(2)
    finally:
        _stop_own_tree(process)
    if not argv:
        raise SystemExit('Gradle 没有启动客户端 JVM；请先手动运行一次 ./gradlew runClient')
    MODDEV.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(argv, ensure_ascii=False), encoding='utf-8')
    return argv


def _own_tree_client_argv(root_pid: int) -> list[str] | None:
    """A devlaunch JVM inside ``root_pid``'s process tree (and nowhere else)."""
    for pid in _descendants(root_pid) | {root_pid}:
        try:
            raw = (Path('/proc') / str(pid) / 'cmdline').read_bytes().split(b'\0')
        except OSError:
            continue
        argv = [part.decode('utf-8', 'replace') for part in raw if part]
        if len(argv) > 2 and any('devlaunch.Main' in part for part in argv):
            return argv
    return None


def _descendants(root_pid: int) -> set[int]:
    """Every pid whose parent chain reaches ``root_pid``, read from /proc stat."""
    children: dict[int, list[int]] = {}
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / 'stat').read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        # Fields after the comm field: state, ppid, ...
        tail = stat.rsplit(')', 1)[-1].split()
        if len(tail) < 2:
            continue
        try:
            children.setdefault(int(tail[1]), []).append(int(entry.name))
        except ValueError:
            continue
    found: set[int] = set()
    stack = [root_pid]
    while stack:
        for child in children.get(stack.pop(), []):
            if child not in found:
                found.add(child)
                stack.append(child)
    return found


def _stop_own_tree(process: subprocess.Popen, grace: float = 30.0) -> None:
    """Stop exactly the process group this call started."""
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except OSError:
        try:
            process.terminate()
        except OSError:
            return
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            process.kill()


def command_for(world: str | None, argv: list[str], owner: str = 'main') -> list[str]:
    """Swap the program-argument file for one carrying quick-play.

    The captured line has two ``@`` files: the JVM one right after the
    mod-folder property, and the program one after the main class.  Only the
    last is the program arguments; replacing the first put
    ``--quickPlaySingleplayer`` where the JVM read it as an unknown option.
    """
    indexes = [i for i, part in enumerate(argv) if part.startswith('@')]
    if not indexes:
        raise SystemExit('捕获的命令行里没有 @program-args 文件')
    args_index = indexes[-1]
    command = list(argv)
    if world:
        base = Path(argv[args_index][1:])
        quick = MODDEV / f'quickPlayArgs-{owner}.txt'
        # Java @argfiles split on whitespace, so a level folder with spaces
        # ("New World (88)") arrives as three arguments unless quoted.
        quoted = f'"{world}"' if (' ' in world or '(' in world) else world
        quick.write_text(base.read_text(encoding='utf-8')
                         + f'\n--quickPlaySingleplayer\n{quoted}\n', encoding='utf-8')
        command[args_index] = f'@{quick}'
    return command


def client_env(display: str, trace: Path | None = None) -> dict:
    """The environment every unattended launch uses.

    The broker passes a display-specific XAUTHORITY separately when the X server
    requires one. The mod's recording camera stays on (it never moves the
    player), and audio/GL default to software for headless runs.
    """
    env = {'DISPLAY': display,
           'MINEASTR_LOCAL_RECORDING_CAMERA': os.environ.get('MINEASTR_LOCAL_RECORDING_CAMERA', 'AstrBot'),
           'ALSOFT_DRIVERS': 'null', 'LIBGL_ALWAYS_SOFTWARE': '1'}
    if trace is not None:
        env['MINEASTR_RECORD_NAV_TRACE'] = str(trace)
    return env
