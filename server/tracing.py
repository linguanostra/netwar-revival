"""Packet tracing for protocol capture (JSON lines) and 0x6B sub-event decoding helpers."""

from __future__ import annotations

import json
import struct
import threading
import time

SUBEVENT_NAMES = {
    0x01: "player_state",
    0x04: "spawn_projectile",
    0x05: "destroy_projectile",
    0x06: "force_exit",
    0x07: "game_event",
}


class PacketTracer:
    """Thread-safe JSONL tracer. One line per packet: t, dir (rx/tx), proto, sid, op, len, hex."""

    def __init__(self, path: str) -> None:
        self._f = open(path, "a", encoding="utf-8", buffering=1)
        self._lock = threading.Lock()
        self._t0 = time.monotonic()
        self.path = path

    def write(self, direction: str, proto: str, sid: int | None, data: bytes) -> None:
        rec = {
            "t": round(time.monotonic() - self._t0, 3),
            "dir": direction,
            "proto": proto,
            "sid": sid,
            "op": (data[0] if direction == "tx" else data[4] if len(data) > 4 else None) if data else None,
            "len": len(data),
            "hex": data.hex(),
        }
        with self._lock:
            self._f.write(json.dumps(rec) + "\n")

    def close(self) -> None:
        with self._lock:
            self._f.close()


def parse_sub_events(payload: bytes, header: int) -> list[bytes]:
    """Split a 0x6B body into 16-byte sub-events.

    ``header`` is the offset of the sub-event count byte's frame start (4 for client
    frames with the 0x55555555 magic, 0 for server frames); count lives at header+5.
    """
    if len(payload) < header + 6:
        return []
    count = payload[header + 5]
    start = header + 6
    out = []
    for i in range(count):
        ev = payload[start + i * 16 : start + (i + 1) * 16]
        if len(ev) < 16:
            break
        out.append(bytes(ev))
    return out


def decode_player_state(ev: bytes) -> dict:
    """Decode a type-1 sub-event (layout verified from captures, see docs/PROTOCOL.md)."""
    return {
        "slot": ev[1],
        "health": ev[2],
        "tick16": struct.unpack_from("<H", ev, 4)[0],
        "x": struct.unpack_from("<H", ev, 6)[0],
        "y": struct.unpack_from("<H", ev, 8)[0],
        "input": ev[11],      # 1 left, 2 up, 4 down, 8 right, 0x10 fire, 0x20 alt fire
        "heading": ev[12],    # 0 east, 0x40 south, 0x80 west, 0xC0 north
        "state": ev[13],      # 0x11 normal, 0x14 seen
        "extra": ev[14],
        "flags": ev[15],
    }
