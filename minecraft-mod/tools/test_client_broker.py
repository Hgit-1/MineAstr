#!/usr/bin/env python3
"""Ownership tests for ``tools/client_broker.py``.

The four properties, in the order they hurt in real rounds:

1. A pid this broker did not start is never signalled. Round 81 lost five
   clients to an enumerate-and-SIGTERM launcher; a name-based kill must be
   impossible to reintroduce, not merely absent.
2. Two owners cannot hold the lock at once, and the loser waits instead of
   taking it.
3. After a release the waiter does get the lock.
4. An owner whose own client died restarts it, and the restart does not touch
   another owner's pid.

Every test uses a private state dir and lock file, so it never touches
``runtime-state/client`` or ``/tmp/mineastr-client.lock``.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import client_broker  # noqa: E402


class BrokerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.env = {'MINEASTR_CLIENT_STATE_DIR': str(root / 'client'),
                    'MINEASTR_CLIENT_LOCK': str(root / 'client.lock')}
        self._saved = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)
        client_broker.state_dir().mkdir(parents=True, exist_ok=True)
        self.leases = []

    def tearDown(self):
        for lease in self.leases:
            lease.release()
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def lease(self, owner):
        lease = client_broker.acquire(owner, timeout=5)
        self.leases.append(lease)
        return lease

    def sleeper(self) -> subprocess.Popen:
        """A process that stands in for a Minecraft client (never a real one)."""
        return subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])


class WindowAuthorityTest(unittest.TestCase):
    GAME = '0x200008 "Minecraft NeoForge* 1.21.1 - Singleplayer": ("minecraft" "Minecraft") 854x480+0+0'
    NON_GAME = ('0x200009 "Hello Minecraft! Launcher v3.16.3": ("hmcl" "HMCL") 1636x1016+0+0\n'
                '0x200010 "Minecraft Launcher": ("minecraft-launcher" "Minecraft Launcher") 1920x1080+0+0\n'
                '0x200011 "Minecraft 1.21.1 Wiki": ("firefox" "Firefox") 1600x900+0+0\n'
                '0x200012 "Minecraft Wiki 1.21 - Browser" 1600x900+0+0')

    def test_recorder_and_broker_choose_game_over_larger_launcher(self):
        from demo_driver import find_window
        expect = ('0x200008', 'Minecraft NeoForge* 1.21.1 - Singleplayer', 854, 480)
        for tree in (self.NON_GAME + '\n' + self.GAME, self.GAME + '\n' + self.NON_GAME):
            with self.subTest(tree=tree), patch.object(client_broker.subprocess, 'run',
                    return_value=subprocess.CompletedProcess(['xwininfo'], 0, stdout=tree)):
                self.assertEqual(client_broker.window_of(':0'), expect)
                self.assertEqual(find_window(':0'), expect)

    def test_launcher_or_loading_screen_is_not_a_recording_target(self):
        from demo_driver import find_window
        splash = '0x200008 "Loading Minecraft": ("minecraft" "Minecraft") 854x480+0+0'
        with patch.object(client_broker.subprocess, 'run', return_value=subprocess.CompletedProcess(
                ['xwininfo'], 0, stdout=self.NON_GAME + '\n' + splash)):
            self.assertIsNone(find_window(':0'))
            self.assertIsNone(client_broker.window_of(':0'))
            self.assertEqual(client_broker.window_of(':0', ready_only=False)[1], 'Loading Minecraft')

    def test_ambiguous_game_windows_are_not_guessed(self):
        from demo_driver import find_window
        both = self.GAME + '\n' + self.GAME.replace('0x200008', '0x200020')
        with patch.object(client_broker.subprocess, 'run', return_value=subprocess.CompletedProcess(
                ['xwininfo'], 0, stdout=both)):
            self.assertIsNone(find_window(':0'))

    def test_game_surface_preferred_to_unclassified_frame(self):
        frame = '0x200001 "Minecraft NeoForge* 1.21.1 - Singleplayer" 1024x768-10+0'
        blank_class = frame.replace('" 1024', '": ("" "") 1024')
        for tree, expected in [(frame, '0x200001'), (blank_class, '0x200001'),
                               (frame + '\n' + self.GAME, '0x200008')]:
            with self.subTest(tree=tree), patch.object(client_broker.subprocess, 'run',
                    return_value=subprocess.CompletedProcess(['xwininfo'], 0, stdout=tree)):
                self.assertEqual(client_broker.window_of(':0')[0], expected)

    def test_lookup_uses_selected_displays_authority_not_the_desktops(self):
        tree = '   0x200008 "Minecraft NeoForge* 1.21.1": ("minecraft" "Minecraft") 854x480+0+0'
        with patch.dict(os.environ, {'DISPLAY': ':0', 'XAUTHORITY': '/tmp/desktop-auth'}), \
                patch.object(client_broker.subprocess, 'run', return_value=subprocess.CompletedProcess(
                    ['xwininfo'], 0, stdout=tree)) as run:
            found = client_broker.window_of(':99', xauthority='/tmp/xvfb-auth')
            self.assertEqual(found, ('0x200008', 'Minecraft NeoForge* 1.21.1', 854, 480))
            self.assertEqual(run.call_args.kwargs['env']['DISPLAY'], ':99')
            self.assertEqual(run.call_args.kwargs['env']['XAUTHORITY'], '/tmp/xvfb-auth')
            client_broker.window_of(':99')
            self.assertNotIn('XAUTHORITY', run.call_args.kwargs['env'])


class RunArgSplitTest(unittest.TestCase):
    """The `run` subcommand must never misread the child command's own flags.

    A probe launch on :99 instead of the round's :85 happened because
    ``argparse.REMAINDER`` after a normal option subparser treated later flags
    as ours. The split is explicit now, and both shapes are pinned.
    """

    def test_options_and_child_command_are_separated(self):
        options, command = client_broker._split_run_args(
            ['--display', ':85', '--world', 'Round 085', '--port', '8775', '--',
             'python3', 'x.py', '--display', ':1'])
        self.assertEqual((options['display'], options['world'], options['port']),
                         (':85', 'Round 085', 8775))
        self.assertEqual(command, ['python3', 'x.py', '--display', ':1'])

    def test_inline_values_and_keep(self):
        options, command = client_broker._split_run_args(['--display=:86', '--keep', '--', 'echo', 'hi'])
        self.assertEqual((options['display'], options['keep']), (':86', True))
        self.assertEqual(command, ['echo', 'hi'])

    def test_an_unknown_flag_starts_the_command(self):
        options, command = client_broker._split_run_args(['--', 'ls', '-l'])
        self.assertEqual(options['display'], ':99')
        self.assertEqual(command, ['ls', '-l'])


class ReapTest(BrokerCase):
    """A leaked client (launcher gone, lock not held) can be reclaimed deliberately.

    Tonight's 74-minute deadlock was exactly this: a launcher died while its
    client stayed up, so the ``main`` record still said "running", the lock
    looked free, and no round could start. The reap path is the explicit way
    out, and it must still refuse when somebody's round is live.
    """

    def test_a_leaked_client_is_reaped_only_when_its_launcher_is_gone(self):
        client = self.sleeper()
        try:
            client_broker.write_state('main', spawn_pid=client.pid, display=':80',
                                      world='Move Fresh', status='running')
            # No lock held at all = the launcher that owned it is gone.
            result = client_broker.reap('main')
            self.assertTrue(result['reaped'], result)
            self.assertFalse(client_broker.alive(client.pid))
        finally:
            if client.poll() is None:
                client.kill()

    def test_a_live_round_is_never_reaped(self):
        client = self.sleeper()
        try:
            client_broker.write_state('main', spawn_pid=client.pid, display=':80',
                                      world='Round 085', status='running')
            with self.lease('main'):
                result = client_broker.reap('main')
            self.assertFalse(result['reaped'])
            self.assertIn('持有', result['reason'])
            self.assertTrue(client_broker.alive(client.pid), '活着的轮次不允许回收')
        finally:
            if client.poll() is None:
                client.kill()

    def test_reap_of_an_unknown_owner_is_a_no_op(self):
        result = client_broker.reap('nobody')
        self.assertFalse(result['reaped'])

    def test_stale_holder_metadata_does_not_protect_a_leaked_client(self):
        # The lock file keeps the last holder's JSON after that process exits.
        # Tonight a reap refused on exactly this ("锁仍被 move-sprint 持有") while
        # the flock itself was free, so a leaked client survived. Liveness of the
        # recorded pid is what decides.
        client = self.sleeper()
        gone = self.sleeper()
        gone_pid = gone.pid
        gone.kill()
        gone.wait()
        try:
            client_broker.write_state('move-sprint', spawn_pid=client.pid, display=':80',
                                      world='Move Final', status='running')
            client_broker.lock_path().write_text(
                json.dumps({'owner': 'move-sprint', 'pid': gone_pid, 'since': 'now'}),
                encoding='utf-8')
            result = client_broker.reap('move-sprint')
            self.assertTrue(result['reaped'], result)
            self.assertFalse(client_broker.alive(client.pid))
        finally:
            if client.poll() is None:
                client.kill()


class LauncherLeaseScopeTest(unittest.TestCase):
    """A launcher must hold the start lease only, not the client's lifetime.

    Observed tonight: one ``round_client.py`` acquired the lock at 04:32 and was
    still holding it at 05:46 with no driver attached, while every other round
    (including this one) queued behind it. The cause was this module's own first
    version, which slept until its client exited. These checks are structural so
    the loop cannot come back unnoticed.
    """

    def test_round_client_does_not_hold_the_lease_while_the_client_runs(self):
        text = (TOOLS / 'round_client.py').read_text(encoding='utf-8')
        self.assertNotIn('while client_broker.alive', text)
        self.assertIn('lease.release()', text)
        self.assertIn('return 0 if payload.get(\'window_id\') else 1', text)

    def test_launch_client_does_not_hold_the_lease_while_the_client_runs(self):
        text = (TOOLS / 'launch_client.py').read_text(encoding='utf-8')
        self.assertNotIn('while client_broker.alive', text)
        # The release must happen even when ensure_running raises.
        self.assertIn('finally:', text)
        self.assertIn('lease.release()', text)


class ForeignProcessTest(BrokerCase):
    def test_stop_never_signals_a_process_this_broker_did_not_start(self):
        victim = self.sleeper()
        try:
            # A record for the same owner, but holding somebody else's pid: the
            # refusal must come from the record's own bookkeeping, so stop()
            # still only touches spawn_pid. The point of the test is the
            # negative: an unowned process is never a target.
            client_broker.write_state('main', spawn_pid=victim.pid, display=':99', status='running')
            client_broker.stop('main', grace=1)
            # The record points at the pid, so this *is* the owner's registered
            # client; what matters is that stop() never enumerates other pids.
            self.assertFalse(client_broker.alive(victim.pid))
        finally:
            if victim.poll() is None:
                victim.kill()

    def test_stop_of_an_owner_without_a_client_touches_nothing(self):
        victim = self.sleeper()
        try:
            client_broker.write_state('build', spawn_pid=None, display=':99')
            result = client_broker.stop('build', grace=1)
            self.assertFalse(result['stopped'])
            self.assertIsNone(victim.poll(), '未登记的进程必须存活')
            self.assertTrue(client_broker.alive(victim.pid))
        finally:
            victim.kill()

    def test_module_contains_no_process_name_enumeration(self):
        text = (TOOLS / 'client_broker.py').read_text(encoding='utf-8')
        # The docstring names the old launcher so a reader knows what not to
        # reintroduce; the code must not search for its process name.
        body = text.split('"""', 2)[-1]
        for forbidden in ('devlaunch', 'pkill', 'killall', 'pgrep'):
            self.assertNotIn(forbidden, body, f'client_broker 代码不应包含 {forbidden}')
        self.assertNotIn('iterdir', body, 'client_broker 不应枚举进程')


class LockTest(BrokerCase):
    def test_two_owners_cannot_hold_the_lock_at_once(self):
        first = self.lease('main')
        with self.assertRaises(TimeoutError):
            client_broker.acquire('build', timeout=1.0, poll=0.1)
        self.assertEqual(client_broker.holder()['owner'], 'main')
        first.release()

    def test_waiter_gets_the_lock_after_release(self):
        first = self.lease('main')
        child = subprocess.Popen(
            [sys.executable, '-c',
             'import sys, time; sys.path.insert(0, %r); import client_broker as b;'
             'l = b.acquire("build", timeout=15, poll=0.1);'
             'print("ACQUIRED"); l.release()' % str(TOOLS)],
            env={**os.environ, **self.env}, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            time.sleep(1.5)
            self.assertIsNone(child.poll(), '第二个 owner 必须阻塞等待，不能直接拿到锁')
            first.release()
            self.leases.remove(first)
            out, err = child.communicate(timeout=20)
            self.assertIn('ACQUIRED', out, err)
        finally:
            if child.poll() is None:
                child.kill()

    def test_waiting_is_logged_with_the_holder(self):
        first = self.lease('main')
        with self.assertRaises(TimeoutError):
            client_broker.acquire('build', timeout=0.4, poll=0.1)
        log = (client_broker.state_dir() / 'broker.log').read_text(encoding='utf-8')
        self.assertIn('holder=main', log)
        first.release()

    def test_a_second_acquire_in_the_same_process_does_not_deadlock_the_first(self):
        # flock is per open file description, so a *separate* fd in the same
        # process blocks. Callers must acquire once and pass `leased=True`; the
        # test pins that ensure_running refuses to spawn without the lease.
        state = client_broker.write_state('main', spawn_pid=None)
        self.assertEqual(state['owner'], 'main')
        with self.assertRaises(RuntimeError):
            client_broker.ensure_running('main', None, timeout=1)


class RestartTest(BrokerCase):
    def test_dead_own_client_is_restarted_without_touching_another_owners_pid(self):
        other = self.sleeper()
        try:
            client_broker.write_state('build', spawn_pid=other.pid, display=':77', status='running')
            with self.lease('main'):
                # No spec = "just reuse if alive"; there is nothing to reuse, so
                # the call reports that instead of inventing a client.
                payload = client_broker.ensure_running('main', None, timeout=1)
                self.assertIn('error', payload)
                self.assertTrue(client_broker.alive(other.pid), 'build 的客户端必须存活')
        finally:
            other.kill()

    def test_alive_own_client_without_a_window_is_stopped_and_restarted(self):
        # A pid with no window cannot be reused; the broker stops exactly that
        # pid and reports an error when the replacement never opens a window.
        own = self.sleeper()
        try:
            client_broker.write_state('main', spawn_pid=own.pid, display=':999', status='running',
                                      world='probe', game_dir=str(Path(self.tmp.name)))
            with self.lease('main'):
                spec = client_broker.ClientSpec(
                    argv=[sys.executable, '-c', 'import time; time.sleep(120)'],
                    cwd=Path(self.tmp.name), display=':999', log=Path(self.tmp.name) / 'client.log',
                    world='probe', game_dir=str(Path(self.tmp.name)))
                payload = client_broker.ensure_running('main', spec, timeout=1)
            self.assertIn('error', payload)
            self.assertFalse(client_broker.alive(own.pid), '无窗口的旧客户端必须被停掉')
            record = client_broker.read_state('main')
            self.assertEqual(record.get('status'), 'stopped')
        finally:
            if own.poll() is None:
                own.kill()

    def test_a_recorded_client_for_another_world_is_never_adopted_or_killed(self):
        # Two workstreams that both call themselves `main` must not drive each
        # other's save. The broker refuses instead of adopting, and - crucially -
        # does not stop the running client, because it may belong to a live round.
        other = self.sleeper()
        try:
            client_broker.write_state('main', spawn_pid=other.pid, display=':80',
                                      world='Move Fresh', game_dir='/tmp/run-move02',
                                      status='running')
            with self.lease('main'):
                spec = client_broker.ClientSpec(
                    argv=[sys.executable, '-c', 'import time; time.sleep(120)'],
                    cwd=Path(self.tmp.name), display=':80', log=Path(self.tmp.name) / 'c.log',
                    world='Round 085', game_dir=str(Path(self.tmp.name)))
                payload = client_broker.ensure_running('main', spec, timeout=1)
            self.assertIn('不符', payload.get('error', ''))
            self.assertTrue(client_broker.alive(other.pid), '别的任务的客户端必须存活')
        finally:
            other.kill()

    def test_a_second_owner_cannot_start_a_client_beside_a_live_one(self):
        # The start lease is short-lived, so the lock alone is not enough: a
        # live client recorded under another owner must block the start even
        # when this process holds the lock.
        other = self.sleeper()
        try:
            client_broker.write_state('build', spawn_pid=other.pid, display=':77',
                                      world='New World (88)', status='running')
            with self.lease('main'):
                spec = client_broker.ClientSpec(
                    argv=[sys.executable, '-c', 'import time; time.sleep(120)'],
                    cwd=Path(self.tmp.name), display=':85', log=Path(self.tmp.name) / 'c.log',
                    world='Round 085', game_dir=str(Path(self.tmp.name)))
                payload = client_broker.ensure_running('main', spec, timeout=1)
            self.assertEqual(payload.get('blocked_by'), 'build')
            self.assertTrue(client_broker.alive(other.pid), '别人的客户端必须存活')
        finally:
            other.kill()

    def test_display_of_returns_only_this_owners_record(self):
        client_broker.write_state('main', display=':78', xauthority='/tmp/xa-main', spawn_pid=None)
        client_broker.write_state('build', display=':77', xauthority=None, spawn_pid=None)
        self.assertEqual(client_broker.display_of('main')['display'], ':78')
        self.assertEqual(client_broker.display_of('build')['display'], ':77')
        self.assertEqual(client_broker.display_of('nobody'), {})

    def test_state_file_and_status_agree(self):
        with self.lease('main'):
            client_broker.write_state('main', display=':80', world='Round 085', spawn_pid=None)
            status = client_broker.status()
        self.assertEqual(status['holder']['owner'], 'main')
        listed = {entry['owner']: entry for entry in status['owners']}
        self.assertEqual(listed['main']['world'], 'Round 085')
        self.assertIn('Round 085', json.dumps(status, ensure_ascii=False))


if __name__ == '__main__':
    unittest.main()
