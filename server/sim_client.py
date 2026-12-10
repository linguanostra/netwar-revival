"""Headless scripted netWAR client for end-to-end tests of the arena server and its bots.

Frames are built from the layouts captured from the real game (see docs/PROTOCOL.md), so a
scenario can drive a whole match (login, join, move, fire, die) without running the game.
"""

from __future__ import annotations

import socket
import struct
import threading
import time

from protocol import ARENA_OP_ENTITY_BATCH, CLIENT_MAGIC
from tracing import decode_player_state, parse_sub_events

# Captured client->server frames (user name field patched in where relevant).
_AUTH = bytearray.fromhex(
    "555555554b0000003b000200000001000000436f6d6d616e6465720000000000000000000000000000000000000000000000313233343500000000"
)
_START = bytearray.fromhex(
    "555555556e0100003e0000000000100000000000000000000000100000000200000000000000000000000000000000000000000000000000000000000000"
)


def pack_client_state(slot: int, health: int, tick16: int, x: int, y: int, inp: int, heading: int,
                      state: int = 0x11, flags: int = 0x14) -> bytes:
    ev = struct.pack("<BBBBHHHBBBBBBB", 1, slot, health, 0, tick16 & 0xFFFF, x, y, 0, inp, heading, state, 0, flags, 0)[:16]
    return CLIENT_MAGIC + bytes([ARENA_OP_ENTITY_BATCH, slot, 0, 0, 4 + 6 + 16, 1]) + ev


class SimClient:
    def __init__(self, host: str, tcp_port: int, udp_port: int, name: str = "SimPlayer") -> None:
        self.host, self.tcp_port, self.udp_port, self.name = host, tcp_port, udp_port, name
        self.slot = 0
        self.tcp = socket.create_connection((host, tcp_port), timeout=3)
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.udp.settimeout(0.2)
        self.tcp.settimeout(0.2)
        self._tcp_buf = bytearray()
        self.bot_states: dict[int, dict] = {}      # latest state per bot slot (from UDP)
        self.tcp_events: list[bytes] = []          # every sub-event received reliably
        self.kill_counts: dict[int, tuple[int, int]] = {}
        self.tcp_ops: list[int] = []
        self._tick = 1000
        self._stop = threading.Event()
        self._lock = threading.Lock()

    # ----- lobby -----
    def login_and_join(self, arena_id: int = 0) -> None:
        auth = bytearray(_AUTH)
        auth[0x12:0x32] = self.name.encode().ljust(0x20, b"\0")[:0x20]
        self.tcp.sendall(bytes(auth))
        resp = self._read_tcp_packet(timeout=3)
        assert resp is not None and resp[0] == 0x4C, f"bad auth response {resp!r}"
        self.slot = resp[1]
        start_req = bytearray(_START)
        struct.pack_into("<I", start_req, 30, arena_id)   # 0 = first room of the requested mode
        self.tcp.sendall(bytes(start_req))
        start = self._read_tcp_packet(timeout=3, want=0x6E)
        assert start is not None, "no START_GAME response"
        self.send_state(100, 0, 0, 0, 0)  # registers our UDP endpoint with the server
        threading.Thread(target=self._rx_loop, daemon=True).start()

    # ----- gameplay -----
    def send_state(self, health: int, x: int, y: int, inp: int, heading: int) -> None:
        self._tick += 8
        self.udp.sendto(pack_client_state(self.slot, health, self._tick, x, y, inp, heading),
                        (self.host, self.udp_port))

    def send_reliable_batch(self, events: list[bytes]) -> None:
        body = bytes([ARENA_OP_ENTITY_BATCH, self.slot, 0, 0, 4 + 6 + 16 * len(events), len(events)]) + b"".join(events)
        self.tcp.sendall(CLIENT_MAGIC + body)

    def close(self) -> None:
        self._stop.set()
        for s in (self.tcp, self.udp):
            try:
                s.close()
            except OSError:
                pass

    # ----- receive side -----
    def _read_tcp_packet(self, timeout: float, want: int | None = None) -> bytes | None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            pkt = self._pop_tcp()
            if pkt is not None and (want is None or pkt[0] == want):
                return pkt
            if pkt is not None:
                continue
            try:
                chunk = self.tcp.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                return None
            self._tcp_buf.extend(chunk)
        return None

    def _pop_tcp(self) -> bytes | None:
        b = self._tcp_buf
        if len(b) < 5:
            return None
        n = b[4] or 256
        if len(b) < n:
            return None
        pkt = bytes(b[:n])
        del b[:n]
        return pkt

    def _rx_loop(self) -> None:
        while not self._stop.is_set():
            try:
                data, _ = self.udp.recvfrom(4096)
                if data and data[0] == ARENA_OP_ENTITY_BATCH:
                    for ev in parse_sub_events(data, 0):
                        if ev[0] == 1:
                            with self._lock:
                                self.bot_states[ev[1]] = decode_player_state(ev)
            except socket.timeout:
                pass
            except OSError:
                return
            try:
                chunk = self.tcp.recv(4096)
                if chunk:
                    self._tcp_buf.extend(chunk)
            except socket.timeout:
                pass
            except OSError:
                return
            while (pkt := self._pop_tcp()) is not None:
                with self._lock:
                    self.tcp_ops.append(pkt[0])
                    if pkt[0] == ARENA_OP_ENTITY_BATCH:
                        self.tcp_events.extend(parse_sub_events(pkt, 0))
                    elif pkt[0] == 0x71:
                        self.kill_counts = {s: (pkt[6 + 2 * s], pkt[7 + 2 * s]) for s in range(64)}

    def snapshot_bots(self) -> dict[int, dict]:
        with self._lock:
            return dict(self.bot_states)

    def events_of_type(self, t: int) -> list[bytes]:
        with self._lock:
            return [e for e in self.tcp_events if e[0] == t]
