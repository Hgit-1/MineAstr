#!/usr/bin/env python3
"""Build the dev-client command line, once, for every launcher in ``tools/``.

Read ModDev's generated launch script as data. This avoids starting a
throwaway client. Validate the JVM files before reusing a cached command.

``--quickPlaySingleplayer`` cannot be passed through ``./gradlew runClient
--args`` on this setup (moddev puts the value where the main class belongs), so
the program-argument file is copied and the quick-play pair appended.  Each
owner gets its own copy (``quickPlayArgs-<owner>.txt``) so two launches cannot
overwrite each other's world name.

Usage::

    import client_command
    argv = client_command.command_for('Round 085', base_argv() or capture(), owner='main')
    spec = client_command.spec_for('main', argv, display=':85', world='Round 085',
                                   cwd=ROOT / 'run-main', log=Path('/tmp/client.log'))
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODDEV = ROOT / 'build' / 'moddev'
CACHE = MODDEV / 'clientCommand.json'


def generated_argv() -> list[str] | None:
    script = (MODDEV / 'runClient.sh').read_text(encoding='utf-8').strip()
    if '; exec ' not in script or not script.endswith(')'):
        return None
    argv = shlex.split(script.split('; exec ', 1)[1][:-1])
    if len(argv) != 6 or not Path(argv[0]).is_file() or argv[4] != 'net.neoforged.devlaunch.Main':
        return None
    files = ('clientRunClasspath.txt', 'clientRunVmArgs.txt', 'clientRunProgramArgs.txt')
    for index, name in zip((1, 2, 5), files):
        if argv[index] != f'@{MODDEV / name}':
            return None
    folders = argv[3].removeprefix('-Dfml.modFolders=').split(os.pathsep)
    if (not argv[3].startswith('-Dfml.modFolders=') or
            f'mineastr%%{ROOT}/build/classes/java/main' not in folders or
            not (ROOT / 'build/classes/java/main/com/mineastr/MineAstr.class').is_file()):
        return None
    if any(not part.startswith(f'mineastr%%{ROOT}/build/') for part in folders):
        return None
    for name in (*files, 'clientLegacyClasspath.txt'):
        path_file = MODDEV / name
        if not path_file.resolve().is_relative_to(MODDEV.resolve()):
            return None
        contents = path_file.read_text(encoding='utf-8')
        for line in contents.splitlines():
            for path in line.split(os.pathsep):
                if '/build/' in path and not path.split('=', 1)[-1].strip('"').startswith(f'{ROOT}/build/'):
                    return None
    return argv


def base_argv() -> list[str] | None:
    """A cache copied from a different checkout is never usable."""
    try:
        argv = json.loads(CACHE.read_text(encoding='utf-8'))
        return argv if argv == generated_argv() else None
    except (OSError, ValueError):
        return None


def capture(timeout: float = 300.0) -> list[str]:
    MODDEV.mkdir(parents=True, exist_ok=True)
    log = MODDEV / 'client-command.log'
    with log.open('w') as stream:
        try:
            subprocess.run(['bash', './gradlew', '--offline', 'classes', 'createClientLaunchScript'],
                           cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT, check=True, timeout=timeout)
        except (subprocess.SubprocessError, OSError) as error:
            raise SystemExit(f'生成客户端命令失败（未启动游戏），见 {log}: {error}') from error
    argv = generated_argv()
    if not argv:
        raise SystemExit(f'客户端参数缺失或引用其他工作区，拒绝启动，见 {log}')
    CACHE.write_text(json.dumps(argv, ensure_ascii=False), encoding='utf-8')
    return argv


def prepare_options(game: Path) -> None:
    """Skip the first-run accessibility screen only for unattended quick play."""
    path = game / 'options.txt'
    lines = path.read_text(encoding='utf-8').splitlines() if path.exists() else []
    lines = [line for line in lines if not line.startswith('onboardAccessibility:')]
    path.write_text('\n'.join([*lines, 'onboardAccessibility:false', '']), encoding='utf-8')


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
        if Path(owner).name != owner or any(ch in world for ch in '\t\r\n"\\/'):
            raise ValueError('无效的客户端标识或存档名')
        base = Path(argv[args_index][1:])
        quick = MODDEV / f'quickPlayArgs-{owner}.txt'
        # Java @argfiles split on whitespace, so a level folder with spaces
        # ("New World (88)") arrives as three arguments unless quoted.
        quoted = f'"{world}"'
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
