#!/usr/bin/env python3
"""Prepare a fresh default world for an acceptance round, offline.

Acceptance requires a *new* world every round with:

* default terrain, blank seed (so the generator picks it),
* no commands, no bonus chest,
* survival difficulty + a fixed daytime,
* an empty backpack.

Clicking "Create New World" needs GUI automation, and a world created by a
human click is not reproducible.  Vanilla's own world persistence makes this
scriptable instead: copy a pristine template world, delete the generated
chunks so the generator re-runs from the new seed, and patch only the keys the
acceptance description names.  Nothing about terrain, ore or structures is
touched.

Only ``level.dat`` and the seed-derived directories are rewritten; the
``DataPacks``/``Version``/``GameRules`` blocks are copied from the template.

Usage:
    python3 tools/prepare_world.py --template "New World (88)" --name "New World (89)" \
        --difficulty easy --time 1000
    python3 tools/prepare_world.py --inspect "New World (89)"
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import random
import shutil
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAVES = ROOT / 'run' / 'saves'

# Tags we must not copy from a used world.
SEED_DERIVED = ('region', 'entities', 'poi', 'DIM-1', 'DIM1', 'playerdata',
                'advancements', 'stats', 'icon.png', 'level.dat_old', 'data')
DIFFICULTY = {'peaceful': 0, 'easy': 1, 'normal': 2, 'hard': 3}


# --------------------------------------------------------------------------
# Minimal NBT reader/writer (big-endian, gzip-wrapped level.dat layout).
# --------------------------------------------------------------------------
class Tag:
    __slots__ = ('kind', 'value')

    def __init__(self, kind: int, value):
        self.kind, self.value = kind, value

    def __repr__(self):
        return f'Tag({self.kind}, {self.value!r})'


def _read_payload(stream, kind: int):
    if kind == 1:
        return struct.unpack('>b', stream.read(1))[0]
    if kind == 2:
        return struct.unpack('>h', stream.read(2))[0]
    if kind == 3:
        return struct.unpack('>i', stream.read(4))[0]
    if kind == 4:
        return struct.unpack('>q', stream.read(8))[0]
    if kind == 5:
        return struct.unpack('>f', stream.read(4))[0]
    if kind == 6:
        return struct.unpack('>d', stream.read(8))[0]
    if kind == 7:
        size = struct.unpack('>i', stream.read(4))[0]
        return stream.read(size)
    if kind == 8:
        size = struct.unpack('>H', stream.read(2))[0]
        return stream.read(size).decode('utf-8', 'replace')
    if kind == 9:
        inner = stream.read(1)[0]
        size = struct.unpack('>i', stream.read(4))[0]
        return (inner, [_read_payload(stream, inner) for _ in range(size)])
    if kind == 10:
        return _read_compound(stream)
    if kind == 11:
        size = struct.unpack('>i', stream.read(4))[0]
        return [struct.unpack('>i', stream.read(4))[0] for _ in range(size)]
    if kind == 12:
        size = struct.unpack('>i', stream.read(4))[0]
        return [struct.unpack('>q', stream.read(8))[0] for _ in range(size)]
    raise ValueError(f'unsupported NBT tag {kind}')


def _read_compound(stream):
    entries = {}
    while True:
        head = stream.read(1)
        if not head:
            return entries
        kind = head[0]
        if kind == 0:
            return entries
        size = struct.unpack('>H', stream.read(2))[0]
        name = stream.read(size).decode('utf-8', 'replace')
        entries[name] = Tag(kind, _read_payload(stream, kind))


def _write_payload(stream, tag: Tag):
    kind, value = tag.kind, tag.value
    if kind == 1:
        stream.write(struct.pack('>b', value))
    elif kind == 2:
        stream.write(struct.pack('>h', value))
    elif kind == 3:
        stream.write(struct.pack('>i', value))
    elif kind == 4:
        stream.write(struct.pack('>q', value))
    elif kind == 5:
        stream.write(struct.pack('>f', value))
    elif kind == 6:
        stream.write(struct.pack('>d', value))
    elif kind == 7:
        stream.write(struct.pack('>i', len(value)))
        stream.write(value)
    elif kind == 8:
        raw = value.encode('utf-8')
        stream.write(struct.pack('>H', len(raw)))
        stream.write(raw)
    elif kind == 9:
        inner, items = value
        stream.write(struct.pack('>b', inner))
        stream.write(struct.pack('>i', len(items)))
        for item in items:
            _write_payload(stream, Tag(inner, item))
    elif kind == 10:
        _write_compound(stream, value)
    elif kind == 11:
        stream.write(struct.pack('>i', len(value)))
        for item in value:
            stream.write(struct.pack('>i', item))
    elif kind == 12:
        stream.write(struct.pack('>i', len(value)))
        for item in value:
            stream.write(struct.pack('>q', item))
    else:
        raise ValueError(f'unsupported NBT tag {kind}')


def _write_compound(stream, entries):
    for name, tag in entries.items():
        stream.write(struct.pack('>b', tag.kind))
        raw = name.encode('utf-8')
        stream.write(struct.pack('>H', len(raw)))
        stream.write(raw)
        _write_payload(stream, tag)
    stream.write(b'\x00')


def load_level(path: Path) -> dict:
    with gzip.open(path, 'rb') as stream:
        kind = stream.read(1)[0]
        if kind != 10:
            raise ValueError('level.dat root is not a compound')
        size = struct.unpack('>H', stream.read(2))[0]
        stream.read(size)
        return _read_compound(stream)


def save_level(path: Path, data: dict) -> None:
    temporary = path.with_suffix('.dat.tmp')
    with gzip.open(temporary, 'wb') as stream:
        stream.write(struct.pack('>b', 10))
        stream.write(struct.pack('>H', 0))
        _write_compound(stream, data)
    temporary.replace(path)


def root_data(root: dict) -> dict:
    """The world keys live under ``Data``; ``fml`` sits beside it at the root."""
    if 'Data' in root and isinstance(root['Data'].value, dict):
        return root['Data'].value
    return root


def inspect(name: str, saves: Path | None = None) -> dict:
    path = (saves or SAVES) / name / 'level.dat'
    data = root_data(load_level(path))
    rules = {key: tag.value for key, tag in (data.get('GameRules') or Tag(10, {})).value.items()}
    world = data.get('WorldGenSettings')
    seed = None
    if world and 'seed' in world.value:
        seed = world.value['seed'].value
    return {
        'name': name,
        'path': str(path),
        'difficulty': data.get('Difficulty', Tag(0, None)).value,
        'allow_commands': data.get('allowCommands', Tag(0, None)).value,
        'game_type': data.get('GameType', Tag(0, None)).value,
        'hardcore': data.get('hardcore', Tag(0, None)).value,
        'seed': seed,
        'day_time': data.get('DayTime', Tag(0, None)).value,
        'time': data.get('Time', Tag(0, None)).value,
        'game_rules': rules,
        'initialized': data.get('initialized', Tag(0, None)).value,
        'level_name': data.get('LevelName', Tag(8, '')).value,
    }


def prepare(template: str, name: str, difficulty: str | None, day_time: int | None,
            seed: int | None, saves: Path | None = None, *, natural_cycles: bool = False) -> dict:
    """Copy ``template`` into a fresh world called ``name`` inside ``saves``.

    ``saves`` defaults to the shared ``run/saves``; a private game directory
    passes its own so the round cannot pick up a world another client is using.
    """
    root = saves or SAVES
    root.mkdir(parents=True, exist_ok=True)
    source, target = SAVES / template, root / name
    if not (source / 'level.dat').is_file():
        raise SystemExit(f'template world not found: {source}')
    if target.exists():
        raise SystemExit(f'{target} already exists; refusing to overwrite a world')
    target.mkdir(parents=True)
    for entry in source.iterdir():
        if entry.name in SEED_DERIVED:
            continue
        if entry.is_dir():
            shutil.copytree(entry, target / entry.name)
        else:
            shutil.copy2(entry, target / entry.name)
    root = load_level(source / 'level.dat')
    data = root_data(root)
    data['LevelName'] = Tag(8, name)
    data['LastPlayed'] = Tag(4, 0)
    data['DayTime'] = Tag(4, day_time if day_time is not None else 1000)
    data['Time'] = Tag(4, 0)
    data['initialized'] = Tag(1, 0)
    data['allowCommands'] = Tag(1, 0)
    data['GameType'] = Tag(3, 0)
    data['hardcore'] = Tag(1, 0)
    data['DifficultyLocked'] = Tag(1, 0)
    if difficulty:
        data['Difficulty'] = Tag(1, DIFFICULTY[difficulty])
    world = data['WorldGenSettings'].value
    if seed is None:
        seed = random.SystemRandom().randrange(-2 ** 63, 2 ** 63)
    world['seed'] = Tag(4, seed)
    world['bonus_chest'] = Tag(1, 0)
    world['generate_features'] = Tag(1, 1)
    # The old replay fixtures use fixed daytime. Fresh cave trials use normal clocks.
    rules = data.setdefault('GameRules', Tag(10, {})).value
    cycle = 'true' if natural_cycles else 'false'
    for key, value in (('doDaylightCycle', cycle), ('doWeatherCycle', cycle),
                       ('doFireTick', 'true'), ('keepInventory', 'false')):
        rules[key] = Tag(8, value)
    data.pop('Player', None)  # no inherited player state
    save_level(target / 'level.dat', root)
    result = inspect(name, target.parent)
    result['template'] = template
    result['chunks_removed'] = [entry for entry in SEED_DERIVED if (source / entry).exists()]
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--template', help='a world known to load cleanly')
    cli.add_argument('--name', required=True)
    cli.add_argument('--difficulty', default='easy', choices=sorted(DIFFICULTY))
    cli.add_argument('--time', type=int, default=1000, help='fixed DayTime tick')
    cli.add_argument('--seed', type=int, help='only for reproducing a known world')
    cli.add_argument('--saves', type=Path, help='saves root (default: run/saves)')
    cli.add_argument('--inspect', action='store_true', help='print parsed level.dat and exit')
    cli.add_argument('--json', action='store_true')
    args = cli.parse_args()
    if args.inspect:
        payload = inspect(args.name, args.saves)
    else:
        if not args.template:
            cli.error('--template is required unless --inspect is used')
        payload = prepare(args.template, args.name, args.difficulty, args.time, args.seed,
                          args.saves.resolve() if args.saves else None)
    print(json.dumps(payload, ensure_ascii=False, indent=1) if args.json
          else json.dumps(payload, ensure_ascii=False))


if __name__ == '__main__':
    sys.exit(main())
