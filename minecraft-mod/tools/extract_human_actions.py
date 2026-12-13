#!/usr/bin/env python3
"""
Extract quantitatively reproducible human actions from Minecraft NeoForge recording.
Focus: autonomous survival behaviors (mining, inventory, movement, tool use).
"""

import json
import sys
from pathlib import Path
from dataclasses import dataclass, asdict
from typing import List, Dict, Tuple, Optional
from collections import defaultdict

@dataclass
class PlayerSnapshot:
    """Minimal player state at a tick."""
    tick: int
    t_ms: int
    pos: Tuple[float, float, float]
    yaw: float
    pitch: float
    on_ground: bool
    health: float
    held_main: str
    held_slot: int

@dataclass
class Movement:
    """Quantified movement segment."""
    start_tick: int
    end_tick: int
    start_pos: Tuple[float, float, float]
    end_pos: Tuple[float, float, float]
    distance: float
    duration_ms: int
    avg_speed: float
    head_turns: int  # yaw/pitch changes

@dataclass
class BlockAction:
    """Quantified block interaction."""
    action_type: str  # break/place
    tick: int
    block_type: str
    pos: Tuple[int, int, int]
    player_pos: Tuple[float, float, float]
    distance_to_block: float
    tool_id: Optional[str]
    duration_ticks: Optional[int]  # for dig_start → dig_complete

@dataclass
class InventoryDelta:
    """Quantified inventory change."""
    tick: int
    t_ms: int
    slot: int
    item_id: str
    count_before: int
    count_after: int
    cause: str

class SessionAnalyzer:
    def __init__(self, jsonl_path: str):
        self.jsonl_path = Path(jsonl_path)
        self.events: List[dict] = []
        self.snapshots: Dict[int, PlayerSnapshot] = {}
        self.movements: List[Movement] = []
        self.block_actions: List[BlockAction] = []
        self.inventory_deltas: List[InventoryDelta] = []
        self.dig_starts: Dict[Tuple[int, int, int], int] = {}  # pos -> tick
        
    def load(self):
        """Load all JSONL lines."""
        with open(self.jsonl_path) as f:
            for line in f:
                if line.strip():
                    self.events.append(json.loads(line))
        return len(self.events)
    
    def build_snapshots(self):
        """Extract player state snapshots."""
        for evt in self.events:
            if evt.get('kind') == 'player_state':
                tick = evt['tick']
                pos = (evt['pos']['x'], evt['pos']['y'], evt['pos']['z'])
                self.snapshots[tick] = PlayerSnapshot(
                    tick=tick,
                    t_ms=evt['t_ms'],
                    pos=pos,
                    yaw=evt['yaw'],
                    pitch=evt['pitch'],
                    on_ground=evt['on_ground'],
                    health=evt['health'],
                    held_main=evt.get('main_hand', {}).get('id', ''),
                    held_slot=evt.get('selected_slot', 0)
                )
    
    def analyze_movements(self):
        """Identify movement segments with velocity quantification."""
        sorted_ticks = sorted(self.snapshots.keys())
        if not sorted_ticks:
            return
        
        current_segment_start = sorted_ticks[0]
        prev_pos = self.snapshots[sorted_ticks[0]].pos
        prev_yaw = self.snapshots[sorted_ticks[0]].yaw
        head_turn_count = 0
        
        for i, tick in enumerate(sorted_ticks[1:], 1):
            snap = self.snapshots[tick]
            prev_snap = self.snapshots[sorted_ticks[i-1]]
            
            # Detect significant head turn (>5 degrees)
            yaw_delta = abs(snap.yaw - prev_snap.yaw)
            if yaw_delta > 180:
                yaw_delta = 360 - yaw_delta
            if yaw_delta > 5:
                head_turn_count += 1
            
            # Detect movement pause (stationary for 3+ ticks)
            if snap.pos == prev_pos and i > 2:
                # End segment if exists
                if tick - current_segment_start > 1:
                    dist = ((snap.pos[0] - prev_pos[0])**2 + 
                            (snap.pos[1] - prev_pos[1])**2 + 
                            (snap.pos[2] - prev_pos[2])**2)**0.5
                    if dist > 0.1:
                        duration_ms = snap.t_ms - self.snapshots[current_segment_start].t_ms
                        self.movements.append(Movement(
                            start_tick=current_segment_start,
                            end_tick=tick,
                            start_pos=self.snapshots[current_segment_start].pos,
                            end_pos=prev_pos,
                            distance=dist,
                            duration_ms=max(1, duration_ms),
                            avg_speed=dist / max(1, duration_ms) * 1000,  # blocks/sec
                            head_turns=head_turn_count
                        ))
                current_segment_start = tick
                head_turn_count = 0
            
            prev_pos = snap.pos
            prev_yaw = snap.yaw
    
    def analyze_block_actions(self):
        """Extract block breaks and placements."""
        for evt in self.events:
            if evt.get('kind') == 'block_break':
                pos = (evt['pos']['x'], evt['pos']['y'], evt['pos']['z'])
                self.block_actions.append(BlockAction(
                    action_type='break',
                    tick=evt['tick'],
                    block_type=evt['previous'],
                    pos=pos,
                    player_pos=tuple(evt['player_pos'].values()),
                    distance_to_block=((pos[0] - evt['player_pos']['x'])**2 +
                                      (pos[1] - evt['player_pos']['y'])**2 +
                                      (pos[2] - evt['player_pos']['z'])**2)**0.5,
                    tool_id=evt.get('tool', {}).get('id'),
                    duration_ticks=None
                ))
            elif evt.get('kind') == 'block_place':
                pos = (evt['pos']['x'], evt['pos']['y'], evt['pos']['z'])
                self.block_actions.append(BlockAction(
                    action_type='place',
                    tick=evt['tick'],
                    block_type=evt['current'],
                    pos=pos,
                    player_pos=tuple(evt['player_pos'].values()),
                    distance_to_block=((pos[0] - evt['player_pos']['x'])**2 +
                                      (pos[1] - evt['player_pos']['y'])**2 +
                                      (pos[2] - evt['player_pos']['z'])**2)**0.5,
                    tool_id=None,
                    duration_ticks=None
                ))
            elif evt.get('kind') == 'dig_start':
                pos = (evt['dig']['target']['x'], evt['dig']['target']['y'], evt['dig']['target']['z'])
                self.dig_starts[pos] = evt['tick']
            elif evt.get('kind') == 'dig_complete':
                pos = (evt['dig']['target']['x'], evt['dig']['target']['y'], evt['dig']['target']['z'])
                if pos in self.dig_starts:
                    duration = evt['tick'] - self.dig_starts[pos]
                    # Update matching break event
                    for action in self.block_actions:
                        if action.pos == pos and action.action_type == 'break':
                            action.duration_ticks = duration
    
    def analyze_inventory(self):
        """Extract recorded slot changes, falling back to snapshot differences."""
        self.inventory_deltas.clear()

        def append(evt, slot, item_id, before, after):
            if item_id and before != after:
                self.inventory_deltas.append(InventoryDelta(
                    tick=evt['tick'], t_ms=evt['t_ms'], slot=slot,
                    item_id=item_id, count_before=before, count_after=after,
                    cause=evt.get('cause', 'unknown'),
                ))

        # The recorder emits a snapshot and slot deltas together at full
        # detail. Prefer the deltas so each change is counted only once.
        recorded = [evt for evt in self.events if evt.get('kind') == 'inventory_delta'
                    and isinstance(evt.get('deltas'), list)]
        if recorded:
            for evt in recorded:
                for change in evt['deltas']:
                    before = change.get('before') or {}
                    after = change.get('after') or {}
                    before_id, after_id = before.get('id'), after.get('id')
                    slot = change['slot']
                    if before_id == after_id:
                        append(evt, slot, before_id, before.get('count', 0), after.get('count', 0))
                    else:
                        append(evt, slot, before_id, before.get('count', 0), 0)
                        append(evt, slot, after_id, 0, after.get('count', 0))
            return

        last_inv = {}
        for evt in self.events:
            if evt.get('kind') != 'inventory_snapshot':
                continue
            current_inv = {(entry['slot'], entry['id']): entry['count']
                           for entry in evt.get('slots', []) if entry.get('id')}
            for slot, item_id in sorted(last_inv.keys() | current_inv.keys()):
                key = (slot, item_id)
                append(evt, slot, item_id, last_inv.get(key, 0), current_inv.get(key, 0))
            last_inv = current_inv

def main():
    if len(sys.argv) < 2:
        print("Usage: python extract_human_actions.py <path_to_0001.jsonl>")
        sys.exit(1)
    
    jsonl_file = sys.argv[1]
    analyzer = SessionAnalyzer(jsonl_file)
    
    print(f"[*] Loading {jsonl_file}...", file=sys.stderr)
    count = analyzer.load()
    print(f"[+] Loaded {count} events", file=sys.stderr)
    
    print(f"[*] Building snapshots...", file=sys.stderr)
    analyzer.build_snapshots()
    print(f"[+] Extracted {len(analyzer.snapshots)} player state snapshots", file=sys.stderr)
    
    print(f"[*] Analyzing movements...", file=sys.stderr)
    analyzer.analyze_movements()
    print(f"[+] Identified {len(analyzer.movements)} movement segments", file=sys.stderr)
    
    print(f"[*] Analyzing block actions...", file=sys.stderr)
    analyzer.analyze_block_actions()
    print(f"[+] Extracted {len(analyzer.block_actions)} block interactions", file=sys.stderr)
    
    print(f"[*] Analyzing inventory...", file=sys.stderr)
    analyzer.analyze_inventory()
    print(f"[+] Extracted {len(analyzer.inventory_deltas)} inventory changes", file=sys.stderr)
    
    # Output JSON results
    results = {
        "session_stats": {
            "total_events": count,
            "player_snapshots": len(analyzer.snapshots),
            "movements": len(analyzer.movements),
            "block_actions": len(analyzer.block_actions),
            "inventory_deltas": len(analyzer.inventory_deltas)
        },
        "movements": [asdict(m) for m in analyzer.movements],
        "block_actions": [asdict(a) for a in analyzer.block_actions],
        "inventory": [asdict(d) for d in analyzer.inventory_deltas]
    }
    
    print(json.dumps(results, indent=2))

if __name__ == '__main__':
    main()
