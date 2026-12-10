#!/usr/bin/env python3
"""Summarise a netWAR packet trace (JSONL from --trace) and sanity-check coordinates.

Usage: decode_trace.py trace.jsonl [--maps TILES_DIR --map city_v1]
"""

from __future__ import annotations

import argparse
import collections
import json

from mapdata import NavGrid, TileMap, discover_tiles_dir, find_map_file, wire_to_tile
from tracing import SUBEVENT_NAMES, decode_player_state, parse_sub_events


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("trace")
    ap.add_argument("--maps", default=None)
    ap.add_argument("--map", default=None, help="map name to check positions against, e.g. city_v1")
    ap.add_argument("--dump", type=int, default=15, help="sub-events to print per type")
    a = ap.parse_args()

    ops = collections.Counter()
    sub_types = collections.Counter()
    shown = collections.Counter()
    states = []
    for line in open(a.trace, encoding="utf-8"):
        r = json.loads(line)
        data = bytes.fromhex(r["hex"])
        ops[(r["dir"], r["proto"], r["op"])] += 1
        if r["proto"] == "udp" and r["op"] == 0x6B and r["dir"] == "rx":
            for ev in parse_sub_events(data, 4):
                sub_types[ev[0]] += 1
                if shown[ev[0]] < a.dump:
                    shown[ev[0]] += 1
                    print(f"t={r['t']:8.3f} sid={r['sid']} {SUBEVENT_NAMES.get(ev[0], hex(ev[0]))}: {ev.hex(' ')}")
                if ev[0] == 1:
                    states.append(decode_player_state(ev))

    print("\npacket counts (dir, proto, opcode):")
    for k, v in sorted(ops.items(), key=lambda kv: -kv[1]):
        print(f"  {k[0]} {k[1]} op={k[2] if k[2] is None else hex(k[2])}: {v}")
    print("sub-event types:", {SUBEVENT_NAMES.get(k, hex(k)): v for k, v in sub_types.items()})

    if states:
        xs = [s["x"] for s in states]
        ys = [s["y"] for s in states]
        print(f"player_state x range {min(xs)}..{max(xs)}, y range {min(ys)}..{max(ys)} (wire units)")
        if a.map:
            td = discover_tiles_dir(a.maps)
            tm = TileMap.load(find_map_file(td, a.map))
            for cls in ("ground", "amphibious", "hover"):
                g = NavGrid.build(tm, cls)
                ok = sum(g.is_walkable(*wire_to_tile(s["x"], s["y"])) for s in states)
                print(f"  tile=256 wire: {ok}/{len(states)} samples walkable for {cls}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
