#!/usr/bin/env python3
"""The only entry point for Minecraft client ownership on this machine.

Why this exists
---------------
Several workstreams share one ``run/`` tree and used to start their own dev
client. One of them (the build loop's ``launch_client.py``) re-captured the
Gradle command line by enumerating **every** ``net.neoforged.devlaunch.Main``
process and sending SIGTERM. That killed the survival round's client mid-run
(five times in round 81), swapped the saved world's id, invalidated the run's
authorization, and made a long round impossible.

The rules this module enforces
------------------------------
1. A client is owned, not shared by accident. ``acquire(owner)`` is an
   ``fcntl.flock`` on ``/tmp/mineastr-client.lock``; a second owner blocks (and
   logs how long, and who it is waiting for) instead of taking the lock.
2. Only the process this broker started is ever stopped. Every launch writes
   ``runtime-state/client/<owner>.json`` with ``spawn_pid``, and the stop path
   sends SIGTERM to *that* pid and nothing else. There is no process-name
   enumeration anywhere in this file.
3. ``ensure_running(owner)`` is idempotent: while the lock is held by that
   owner and ``/proc/<pid>`` plus ``xwininfo`` still see the client, the
   existing client is reused; otherwise a new one is started and waited for
   (at most ``window_timeout`` seconds, default 120).
4. ``display_of(owner)`` answers "which X display does *my* client use" from
   the state file this broker wrote - never by reading another process's
   ``environ``.

Usage (shell)
-------------
    python3 tools/client_broker.py status
    python3 tools/client_broker.py acquire main --timeout 900
    python3 tools/client_broker.py release main
    python3 tools/client_broker.py stop main

Usage (Python)
--------------
    import client_broker
    with client_broker.acquire('main', timeout=900):
        payload = client_broker.ensure_running('main', spec)
        print(client_broker.display_of('main'))
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
PLUGIN = ROOT.parent / 'astrbot-plugin'
LOCK_PATH = Path('/tmp/mineastr-client.lock')
WINDOW = re.compile(r'^\s*(0x[0-9a-f]+)\s+"([^"\n]*)"(?::\s*\(([^)\n]*)\))?\s+'
                    r'(\d+)x(\d+)[+-]\d+[+-]\d+', re.MULTILINE | re.IGNORECASE)
GAME_TITLE = re.compile(r'^Minecraft\b', re.IGNORECASE)
GAME_CLASS = re.compile(r'minecraft|glfw', re.IGNORECASE)
LAUNCHER = re.compile(r'launcher|\bhmcl\b|启动器|啟動器', re.IGNORECASE)
VERSIONED_GAME_TITLE = re.compile(r'^Minecraft(?:\s+(?:NeoForge|Forge|Fabric|Quilt))?\*?\s+\d+\.\d+(?:\.\d+)?'
                                  r'(?: - (?:Singleplayer|Multiplayer(?: \([^)]+\))?|Realms|单人游戏|多人游戏))?$',
                                  re.IGNORECASE)
_STATE_KEYS = ('owner', 'spawn_pid', 'spawn_starttime', 'launch_id', 'display', 'xauthority', 'world', 'game_dir',
               'log', 'window_id', 'window', 'spawned_at', 'last_seen', 'status', 'lease', 'notes')


# --------------------------------------------------------------------------
# Where state lives
# --------------------------------------------------------------------------
def state_dir() -> Path:
    """``runtime-state/client`` inside the plugin worktree, overridable for tests."""
    raw = os.environ.get('MINEASTR_CLIENT_STATE_DIR')
    if raw:
        return Path(raw).expanduser()
    return PLUGIN / 'runtime-state' / 'client'


def lock_path() -> Path:
    raw = os.environ.get('MINEASTR_CLIENT_LOCK')
    return Path(raw).expanduser() if raw else LOCK_PATH


def state_path(owner: str) -> Path:
    return state_dir() / f'{owner}.json'


def validate_owner(owner: str) -> str:
    if not owner or not re.fullmatch(r'[A-Za-z0-9_.-]{1,32}', owner):
        raise ValueError(f'owner 名称不合法：{owner!r}（只允许字母数字和 _.-，最长 32）')
    return owner


# --------------------------------------------------------------------------
# Small process helpers
# --------------------------------------------------------------------------
def process_starttime(pid) -> int | None:
    """Return Linux process start ticks, or None when the process is gone."""
    if type(pid) is not int or pid <= 1:
        return None
    try:
        stat = (Path('/proc') / str(pid) / 'stat').read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    tail = stat.rsplit(')', 1)[-1].split()
    # After the closing comm parenthesis, field 22 is tail index 19:
    # state is field 3, and starttime is field 22.
    if not tail or tail[0] in {'Z', 'X', 'x'} or len(tail) <= 19:
        return None
    try:
        return int(tail[19])
    except ValueError:
        return None


def alive(pid, expected_starttime=None) -> bool:
    """True only for a live process with the recorded identity."""
    actual = process_starttime(pid)
    return actual is not None and (expected_starttime is None or actual == expected_starttime)


def process_matches(pid, expected_starttime) -> bool:
    """Require a recorded start time when deciding ownership of a PID."""
    return alive(pid, expected_starttime)


# Titles a *starting* client shows before it has a world. The splash window is
# also called "Minecraft", so accepting any match made `ensure_running` report
# success 2 s after spawn while the game was still loading - a driver that then
# connects to the bridge waits for the world anyway, but a recording started on
# this window would capture a splash screen.
NOT_READY = re.compile(r'loading|mojang|preparing', re.IGNORECASE)


def port_listening(port: int, host: str = '127.0.0.1', timeout: float = 0.5) -> bool:
    """True when something already accepts TCP on ``port``.

    The bridge port is the only channel a driver has into a world, and it is
    keyed by nothing but the port. Round 85 had a client from an earlier round
    still holding 8775, so the round's own client never got to own the channel;
    the driver talked to the stale world and every evidence call was correctly
    rejected (运行授权失效) while the round it had started sat untouched.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(timeout)
        return probe.connect_ex((host, port)) == 0


def window_of(display: str | None, timeout: float = 0.0,
              ready_only: bool = True, *, xauthority: str | None = None,
              require_unique: bool = False) -> tuple[str, str, int, int] | None:
    """Find the Minecraft window on ``display``: (id, title, w, h) or None.

    With ``ready_only`` (the default) a splash/loading window does not count;
    callers that only want the process's window (e.g. to name it) can pass
    False. Recording callers can require exactly one plausible game surface;
    readiness checks alone do not need to disambiguate multiple game windows.
    """
    if not display:
        return None
    env = {**os.environ, 'DISPLAY': display}
    if xauthority:
        env['XAUTHORITY'] = xauthority
    else:
        env.pop('XAUTHORITY', None)
    deadline = time.time() + max(0.0, timeout)
    while True:
        try:
            tree = subprocess.run(['xwininfo', '-root', '-tree'], env=env, text=True,
                                  capture_output=True, timeout=10).stdout
        except (OSError, subprocess.SubprocessError):
            tree = ''
        candidates = []
        for match in WINDOW.finditer(tree):
            ident, title, wm_class, width, height = match.groups()
            wm_class = (wm_class or '').strip(' \t"')  # xwininfo can report ("" "").
            if int(ident, 16) <= 1 or min(int(width), int(height)) <= 1:
                continue
            if LAUNCHER.search(title) or (wm_class and LAUNCHER.search(wm_class)):
                continue
            splash = bool(NOT_READY.search(title)) and 'minecraft' in title.lower()
            if (ready_only and splash) or not (GAME_TITLE.match(title) or splash):
                continue
            # A browser tab can also be titled Minecraft. Prefer an identified
            # game surface over an unclassified window-manager frame. On Xvfb
            # where WM_CLASS is absent, allow a versioned Minecraft title.
            if wm_class and not GAME_CLASS.search(wm_class):
                continue
            if not wm_class and not VERSIONED_GAME_TITLE.fullmatch(title):
                continue
            candidates.append((bool(wm_class), (ident, title, int(width), int(height))))
        identified = [window for has_class, window in candidates if has_class]
        plausible = identified or [window for _, window in candidates]
        if plausible and (not require_unique or len(plausible) == 1):
            # The broker only needs evidence of a live client; a recording must
            # never guess which game surface belongs to the round.
            return max(plausible, key=lambda window: window[2] * window[3])
        if time.time() >= deadline:
            return None
        time.sleep(1)


def read_state(owner: str) -> dict:
    path = state_path(owner)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_state(owner: str, **fields) -> dict:
    data = read_state(owner)
    data.update({key: value for key, value in fields.items() if key in _STATE_KEYS})
    if 'spawn_pid' in fields:
        data['spawn_starttime'] = process_starttime(fields.get('spawn_pid'))
    data['owner'] = owner
    path = state_path(owner)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
    temporary.replace(path)
    return data


def log_event(text: str) -> None:
    """Append one line to ``runtime-state/client/broker.log`` and stderr."""
    line = f'{time.strftime("%Y-%m-%dT%H:%M:%S%z")} {text}'
    print(line, file=sys.stderr, flush=True)
    try:
        path = state_dir() / 'broker.log'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as stream:
            stream.write(line + '\n')
    except OSError:
        pass


# --------------------------------------------------------------------------
# The lease
# --------------------------------------------------------------------------
class Lease:
    """An flock held by one owner for the lifetime of a round."""

    def __init__(self, owner: str, descriptor: int):
        self.owner = owner
        self.descriptor = descriptor
        self.acquired_at = time.time()
        self.waited = 0.0
        self.released = False

    def release(self) -> None:
        if self.released:
            return
        self.released = True
        try:
            import fcntl
            fcntl.flock(self.descriptor, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(self.descriptor)
        except OSError:
            pass
        write_state(self.owner, lease='released', last_seen=time.strftime('%Y-%m-%dT%H:%M:%S%z'))
        log_event(f'release owner={self.owner} held={time.time() - self.acquired_at:.1f}s')

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()
        return False


def holder() -> dict:
    """Who holds the lock right now, as far as the lock file itself says."""
    path = lock_path()
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding='utf-8', errors='replace').strip()
    except OSError:
        return {}
    if not text:
        return {}
    try:
        value = json.loads(text)
    except ValueError:
        return {'owner': text[:64]}
    return value if isinstance(value, dict) else {}


def _record_holder(owner: str) -> None:
    path = lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'owner': owner, 'pid': os.getpid(),
                                'starttime': process_starttime(os.getpid()),
                                'since': time.strftime('%Y-%m-%dT%H:%M:%S%z')},
                               ensure_ascii=False), encoding='utf-8')


def acquire(owner: str, timeout: float = 1800.0, poll: float = 1.0) -> Lease:
    """Block until this owner holds the client lock, or raise TimeoutError.

    Waiting is never silent: every 15 s the reason is written to the broker log
    (which owner holds it and how long we have waited). The lock is *not*
    stolen, not even when the holder looks stuck - a human decides that.
    """
    import fcntl
    validate_owner(owner)
    path = lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    started = time.time()
    deadline = started + max(0.0, timeout)
    announced = -1.0  # log the first block at once, then every 15 s
    while True:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            waited = time.time() - started
            if time.time() >= deadline:
                os.close(descriptor)
                who = holder()
                log_event(f'timeout owner={owner} waited={waited:.0f}s '
                          f'holder={who.get("owner") or "未知"}')
                raise TimeoutError(
                    f'客户端锁被 {who.get("owner") or "未知 owner"}（pid {who.get("pid") or "?"}）持有；'
                    f'{owner} 已等待 {waited:.0f}s，不抢占')
            if announced < 0 or waited - announced >= 15:
                announced = waited
                who = holder()
                log_event(f'waiting owner={owner} waited={waited:.0f}s '
                          f'holder={who.get("owner") or "未知"} pid={who.get("pid") or "?"}')
            time.sleep(poll)
    waited = time.time() - started
    _record_holder(owner)
    lease = Lease(owner, descriptor)
    lease.waited = waited
    write_state(owner, lease='held', last_seen=time.strftime('%Y-%m-%dT%H:%M:%S%z'))
    log_event(f'acquire owner={owner} waited={waited:.1f}s')
    return lease


def release(owner: str) -> None:
    """Release the lock without touching any process (CLI helper)."""
    # flock is per open file description, so a second process cannot unlock the
    # holder's description; this only clears the metadata for an owner that has
    # already gone away.
    path = lock_path()
    holder_now = holder()
    if holder_now.get('owner') == owner:
        try:
            path.write_text('', encoding='utf-8')
        except OSError:
            pass
    write_state(owner, lease='released', last_seen=time.strftime('%Y-%m-%dT%H:%M:%S%z'))


# --------------------------------------------------------------------------
# One client start description
# --------------------------------------------------------------------------
@dataclass
class ClientSpec:
    """Everything needed to start one client, and nothing process-global."""

    argv: list[str]
    cwd: Path
    env: dict = field(default_factory=dict)
    display: str = ':99'
    xauthority: str | None = None
    world: str = ''
    game_dir: str = ''
    log: Path = Path('/tmp/mineastr-client.log')
    title: str = 'minecraft'
    prepare: Callable[[], None] | None = None


def _child_env(spec: ClientSpec) -> dict:
    env = {**os.environ, **spec.env, 'DISPLAY': spec.display}
    if spec.xauthority:
        env['XAUTHORITY'] = spec.xauthority
    else:
        env.pop('XAUTHORITY', None)
    return env


def ensure_running(owner: str, spec: ClientSpec | None = None, timeout: float = 120.0,
                   *, leased: bool = False, restarts: int = 0) -> dict:
    """Reuse this owner's live client, or start a new one and wait for its window.

    ``leased=True`` means the caller already holds ``acquire(owner)`` in *this*
    process (the usual case: a round driver acquired it, then asked the broker
    to start the client). Otherwise the lock must already be recorded as held
    by this owner, because spawning without the lease is exactly the bug this
    module exists to prevent.
    """
    validate_owner(owner)
    who = holder()
    if not leased and who.get('owner') != owner:
        raise RuntimeError(f'{owner} 未持有客户端锁（当前持有者：{who.get("owner") or "无"}）；不启动客户端')
    state = read_state(owner)
    pid = state.get('spawn_pid')
    display = (spec.display if spec else state.get('display')) or ':0'
    if alive(pid, state.get('spawn_starttime')):
        display = state.get('display') or display
        xauthority = state.get('xauthority')
    else:
        xauthority = None
    # A recorded client is only reusable for the *same* world and game dir. Two
    # workstreams that both call themselves `main` (easy to do by accident) would
    # otherwise adopt each other's client and drive the wrong save. The mismatch
    # is reported, never resolved by stopping: another task's running client is
    # not ours to kill, and the caller can pick a distinct owner name.
    if spec is not None and alive(pid, state.get('spawn_starttime')):
        for key, value in (('world', spec.world), ('game_dir', spec.game_dir)):
            recorded = state.get(key) or None
            if recorded != (value or None):
                log_event(f'refuse owner={owner} pid={pid} {key}={recorded!r} != {value!r}')
                return {'pid': pid, 'owner': owner, 'display': state.get('display'),
                        'error': f'{owner} 名下的客户端正在跑 {key}={recorded!r}，'
                                 f'与本次请求 {value!r} 不符；请换一个 owner 名，'
                                 f'不要抢别的任务的客户端'}
    if alive(pid, state.get('spawn_starttime')):
        found = window_of(display, timeout=3, xauthority=xauthority)
        if found:
            write_state(owner, status='running', last_seen=time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                        window_id=found[0], window=found[1])
            return {'pid': pid, 'launch_id': state.get('launch_id'), 'reused': True,
                    'display': display, 'window_id': found[0],
                    'window': found[1], 'world': state.get('world') or '', 'log': state.get('log')}
        # Alive but no window: it is still loading, or its window died. Give it
        # a short grace window before declaring the client unusable.
        found = window_of(display, timeout=min(30.0, timeout), xauthority=xauthority)
        if found:
            write_state(owner, status='running', window_id=found[0], window=found[1])
            return {'pid': pid, 'launch_id': state.get('launch_id'), 'reused': True,
                    'display': display, 'window_id': found[0],
                    'window': found[1], 'world': state.get('world') or '', 'log': state.get('log')}
        log_event(f'client pid={pid} alive without a window on {display}; restarting owner={owner}')
        stop(owner, why='窗口丢失')
    elif pid:
        log_event(f'client pid={pid} is gone; restarting owner={owner}')

    if spec is None:
        return {'error': '客户端不存在且没有提供启动参数'}
    if restarts > 3:
        return {'error': f'客户端连续重启超过 {restarts} 次，停止重试'}

    # One Minecraft per machine, even though the *start* lease itself is short.
    # A launcher releases the lock as soon as its window appears (the round
    # driver, not the launcher, owns the round), so without this registry two
    # owners could each start a client beside the other - round 81's failure in
    # a different shape. A live client that belongs to someone else is never
    # killed; the caller waits or picks a different time.
    for record in status().get('owners', []):
        other = record.get('owner')
        if other == owner or not record.get('alive') or not record.get('spawn_pid'):
            continue
        return {'error': f'机器上已有存活的客户端：owner={other} pid={record.get("spawn_pid")} '
                         f'world={record.get("world")!r}；等它结束不抢占',
                'blocked_by': other, 'pid': record.get('spawn_pid')}

    # Never rewrite config for an already-running/rejected client.
    if spec.prepare:
        spec.prepare()
    spec.log.parent.mkdir(parents=True, exist_ok=True)
    spec.cwd.mkdir(parents=True, exist_ok=True)
    if spec.world and any(arg.startswith('@') for arg in spec.argv):
        from client_command import prepare_options
        prepare_options(spec.cwd)
    stream = spec.log.open('ab')
    launch_id = uuid.uuid4().hex
    try:
        process = subprocess.Popen(spec.argv, cwd=spec.cwd,
                                   env={**_child_env(spec), 'MINEASTR_CAPTURE_LAUNCH_ID': launch_id},
                                   stdout=stream, stderr=subprocess.STDOUT,
                                   start_new_session=True)
    except OSError as error:
        write_state(owner, status='failed', notes=str(error))
        return {'error': f'无法启动客户端：{error}', 'stage': 'launch', 'log': str(spec.log)}
    finally:
        stream.close()
    write_state(owner, spawn_pid=process.pid, launch_id=launch_id, display=spec.display, xauthority=spec.xauthority,
                world=spec.world, game_dir=spec.game_dir, log=str(spec.log),
                spawned_at=time.strftime('%Y-%m-%dT%H:%M:%S%z'), status='starting', notes='')
    log_event(f'spawn owner={owner} pid={process.pid} display={spec.display} world={spec.world!r}')
    deadline = time.monotonic() + timeout
    found = None
    while time.monotonic() < deadline:
        if isinstance(process.poll(), int):
            write_state(owner, status='failed')
            return {'error': f'客户端启动失败，退出码 {process.returncode}',
                    'stage': 'launch', 'log': str(spec.log)}
        found = window_of(spec.display, timeout=min(2, deadline - time.monotonic()), xauthority=spec.xauthority)
        if found:
            break
    if not found:
        # A client without a window never becomes usable: stop the one we just
        # started (only that pid) and report the failure.
        stop(owner, why='等待窗口超时')
        return {'pid': process.pid, 'display': spec.display, 'error': '等待客户端窗口超时（尚未确认游戏启动）', 'stage': 'window',
                'log': str(spec.log), 'world': spec.world}
    write_state(owner, status='running', window_id=found[0], window=found[1],
                last_seen=time.strftime('%Y-%m-%dT%H:%M:%S%z'))
    return {'pid': process.pid, 'launch_id': launch_id, 'display': spec.display, 'world': spec.world,
            'game_dir': spec.game_dir, 'log': str(spec.log),
            'window_id': found[0], 'window': found[1], 'reused': False}


def stop(owner: str, *, why: str = '', grace: float = 30.0) -> dict:
    """Stop *this owner's* client. Never another owner's, never by process name."""
    state = read_state(owner)
    pid = state.get('spawn_pid')
    if not alive(pid, state.get('spawn_starttime')):
        write_state(owner, status='stopped', last_seen=time.strftime('%Y-%m-%dT%H:%M:%S%z'))
        return {'pid': pid, 'stopped': False, 'reason': 'not running'}
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as error:
        write_state(owner, status='stopped', notes=str(error))
        return {'pid': pid, 'stopped': False, 'error': str(error)}
    deadline = time.time() + grace
    while time.time() < deadline:
        if not alive(pid, state.get('spawn_starttime')):
            break
        time.sleep(0.5)
    else:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    write_state(owner, status='stopped', last_seen=time.strftime('%Y-%m-%dT%H:%M:%S%z'),
                notes=why)
    log_event(f'stop owner={owner} pid={pid} reason={why or "release"}')
    return {'pid': pid, 'stopped': True}


def reap(owner: str) -> dict:
    """Stop a *leaked* client: a recorded pid whose owner process is gone.

    Why this is separate from ``stop``: an owner's client may only be stopped by
    that owner while the owner is alive. If the launcher died without releasing
    (a shell that was closed, a killed terminal), the recorded client keeps
    running with no driver and no bridge listener, and no later round can start
    because one Minecraft per machine is the rule. This function is the explicit
    way out, and it still only signals a pid this broker recorded:

    * the lock must NOT be held by this owner (otherwise it is a live round);
    * the owner's launcher pid must be gone;
    * a live lease holder that belongs to someone else refuses the reap.

    Every call is logged with the evidence it used.
    """
    validate_owner(owner)
    state = read_state(owner)
    pid = state.get('spawn_pid')
    if not state:
        return {'owner': owner, 'reaped': False, 'reason': '没有该 owner 的状态记录'}
    # The holder JSON in the lock file is metadata, not proof: an owner can exit
    # without clearing it, and then the file says "held" while the flock itself
    # is free. Judge by the recorded pid's liveness, and note the discrepancy.
    who = holder()
    holder_pid = who.get('pid')
    if who.get('owner') == owner:
        if alive(holder_pid, who.get('starttime')):
            return {'owner': owner, 'reaped': False,
                    'reason': f'锁仍被 {owner} 持有（pid {holder_pid}）；这是活着的轮次，不做回收'}
        log_event(f'reap owner={owner}: stale holder metadata pid={holder_pid} is gone')
    if not alive(pid, state.get('spawn_starttime')):
        write_state(owner, status='stopped', lease='stale', notes='回收：客户端已不在')
        return {'owner': owner, 'reaped': False, 'reason': '客户端已经退出', 'pid': pid}
    log_event(f'reap owner={owner} pid={pid} world={state.get("world")!r} '
              f'launcher_gone lock_holder={who.get("owner") or "无"}')
    result = stop(owner, why='回收无主客户端（启动进程已退出）')
    write_state(owner, lease='stale')
    return {'owner': owner, 'reaped': True, **result}


def display_of(owner: str) -> dict:
    """The display/authority *this owner's* client was started with.

    Read from the state file this broker wrote. A client started by hand (or by
    another owner) is deliberately not adopted: taking its display would mean
    recording someone else's window.
    """
    state = read_state(owner)
    if not state:
        return {}
    return {'display': state.get('display'), 'xauthority': state.get('xauthority'),
            'pid': state.get('spawn_pid'), 'alive': alive(state.get('spawn_pid'), state.get('spawn_starttime')),
            'window_id': state.get('window_id'), 'window': state.get('window')}


def status() -> dict:
    """Everything the troubleshooting doc tells an operator to look at."""
    dir_path = state_dir()
    owners = []
    if dir_path.is_dir():
        for path in sorted(dir_path.glob('*.json')):
            try:
                data = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                data['alive'] = alive(data.get('spawn_pid'), data.get('spawn_starttime'))
                owners.append(data)
    return {'lock': str(lock_path()), 'holder': holder(), 'state_dir': str(dir_path),
            'owners': owners}


# --------------------------------------------------------------------------
# One-shot "own the client for this command" helper
# --------------------------------------------------------------------------
def run_owned(owner: str, argv: list[str], *, display: str, world: str = '',
              game_dir: str = 'run-main', source_dir: str = 'run', port: int = 8775,
              trace: str | None = None, log: str | None = None,
              wait: float = 120.0, lease_seconds: float = 1800.0,
              keep: bool = False) -> int:
    """Acquire, ensure a client, run ``argv``, then stop the client.

    This is the shape every unattended round needs, and having it in one place
    is what stops two launchers from each doing half of it.  The command runs as
    a child of this process, so the lease is held for its whole lifetime.
    """
    import client_command  # local: keep module import cheap for unit tests
    import round_client

    root = ROOT
    game = (root / game_dir).resolve()
    trace_path = Path(trace) if trace else PLUGIN / 'runtime-state' / 'rounds' / 'live-route.jsonl'
    trace_path.parent.mkdir(parents=True, exist_ok=True)
    log_path = Path(log) if log else Path('/tmp/mineastr-client.log')
    log_path.parent.mkdir(parents=True, exist_ok=True)
    # The driver is the WebSocket *listener*; the mod dials out to it. So a port
    # that already answers means another driver is running, and whichever mod
    # connects first would be adopted by it. Stop before launching a client.
    if port_listening(port):
        log_event(f'refuse owner={owner} port={port} already in use')
        print(json.dumps({'owner': owner, 'error':
                          f'端口 {port} 已被占用（另一个驱动可能正在监听）；'
                          f'本轮不启动客户端，请先确认该端口'},
                         ensure_ascii=False), flush=True)
        return 1
    lease = acquire(owner, timeout=lease_seconds)
    try:
        # Another driver could start while we were waiting for the lease.
        if port_listening(port):
            print(json.dumps({'owner': owner, 'stage': 'preflight',
                              'error': f'端口 {port} 在等待客户端锁时被占用；本轮不启动'},
                             ensure_ascii=False), flush=True)
            return 1
        base = client_command.base_argv() or client_command.capture()
        authority = os.environ.get('XAUTHORITY') if display == os.environ.get('DISPLAY') else None
        spec = ClientSpec(argv=client_command.command_for(world, base, owner=owner), cwd=game,
                          env=client_command.client_env(display, trace_path), display=display,
                          xauthority=authority, world=world, game_dir=str(game), log=log_path,
                          prepare=lambda: round_client.prepare_game_dir(game, (root / source_dir).resolve(), port))
        payload = ensure_running(owner, spec, timeout=wait, leased=True)
        print(json.dumps({'owner': owner, 'client': payload}, ensure_ascii=False), flush=True)
        if not payload.get('window_id'):
            return 1
        # Share the identity of the JVM we actually spawned (or reused), not a title match.
        child = subprocess.Popen(argv, cwd=root, env={**_child_env(spec), 'MINEASTR_GAME_DIR': str(game),
                                 'MINEASTR_CAPTURE_LAUNCH_ID': payload.get('launch_id') or '',
                                 'MINEASTR_CAPTURE_CLIENT_PID': str(payload['pid']),
                                 'MINEASTR_CAPTURE_WINDOW_ID': payload['window_id'],
                                 'MINEASTR_CAPTURE_WORLD': world}, start_new_session=False)
        try:
            code = child.wait()
        except KeyboardInterrupt:
            child.terminate()
            code = child.wait()
        finally:
            if keep:
                log_event(f'keep owner={owner} pid={payload.get("pid")} after command')
            else:
                stop(owner, why='命令结束')
        return code
    finally:
        lease.release()


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
RUN_FLAGS = {
    '--display': ('display', str),
    '--world': ('world', str),
    '--game-dir': ('game_dir', str),
    '--source-dir': ('source_dir', str),
    '--port': ('port', int),
    '--trace': ('trace', str),
    '--log': ('log', str),
    '--wait': ('wait', float),
    '--lease-seconds': ('lease_seconds', float),
}


def _split_run_args(rest: list[str]) -> tuple[dict, list[str]]:
    """Split the ``run`` subcommand's tail into our options and the command.

    Our options stop at ``--`` (or at the first token that is not a known flag),
    so the child command keeps its own ``--display``/``--round`` untouched.
    """
    options = {'display': ':99', 'world': '', 'game_dir': 'run-main', 'source_dir': 'run',
               'port': 8775, 'trace': None, 'log': None, 'wait': 120.0,
               'lease_seconds': 1800.0, 'keep': False}
    index = 0
    while index < len(rest):
        token = rest[index]
        if token == '--':
            index += 1
            break
        if token == '--keep':
            options['keep'] = True
            index += 1
            continue
        name, _, inline = token.partition('=')
        if name not in RUN_FLAGS:
            break
        if not _:
            if index + 1 >= len(rest):
                raise SystemExit(f'{name} 需要值')
            index += 1
            inline = rest[index]
        key, kind = RUN_FLAGS[name]
        options[key] = kind(inline)
        index += 1
    return options, rest[index:]


def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = cli.add_subparsers(dest='command', required=True)
    p = sub.add_parser('acquire', help='block until this owner holds the lock')
    p.add_argument('owner')
    p.add_argument('--timeout', type=float, default=1800)
    p = sub.add_parser('release', help='clear this owner metadata (does not kill a client)')
    p.add_argument('owner')
    p = sub.add_parser('stop', help='stop only the client this owner started')
    p.add_argument('owner')
    p = sub.add_parser('reap', help='stop a leaked client whose launcher process is gone')
    p.add_argument('owner')
    p = sub.add_parser('run', help='own the client while running a command (round driver, build loop)',
                       add_help=False)
    p.add_argument('owner')
    # Everything belongs to one REMAINDER list: argparse would otherwise take a
    # flag that appears after the owner (`--display :85 ...`) as *our* flag, or
    # stop at the first `--`, and a launch on :99 instead of the round's :85 is
    # exactly the wrong-client failure this module exists to prevent.
    p.add_argument('rest', nargs=argparse.REMAINDER)
    sub.add_parser('status', help='print the holder and every owner record')
    sub.add_parser('holder', help='print only the current lock holder')
    args = cli.parse_args()
    if args.command == 'acquire':
        try:
            lease = acquire(args.owner, timeout=args.timeout)
        except TimeoutError as error:
            print(json.dumps({'error': str(error)}, ensure_ascii=False))
            return 2
        print(json.dumps({'owner': lease.owner, 'waited': round(lease.waited, 2),
                          'lock': str(lock_path())}, ensure_ascii=False))
        # Hold until this process is asked to stop; the flock dies with the fd.
        try:
            while True:
                time.sleep(60)
        except KeyboardInterrupt:
            lease.release()
    elif args.command == 'release':
        release(args.owner)
        print(json.dumps({'released': args.owner}, ensure_ascii=False))
    elif args.command == 'stop':
        print(json.dumps(stop(args.owner, why='cli'), ensure_ascii=False))
    elif args.command == 'reap':
        print(json.dumps(reap(args.owner), ensure_ascii=False))
    elif args.command == 'run':
        rest = list(args.rest)
        options, command = _split_run_args(rest)
        if not command:
            cli.error('run 需要命令：client_broker.py run <owner> [选项] -- <命令…>')
        return run_owned(args.owner, command, **options)
    elif args.command == 'holder':
        print(json.dumps(holder(), ensure_ascii=False))
    else:
        print(json.dumps(status(), ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())
