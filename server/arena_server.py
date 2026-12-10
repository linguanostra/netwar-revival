"""netWAR Arena Server (TCP 1332 + UDP 1331) with multi-arena matchmaking & AI bots."""

from __future__ import annotations

import logging
import math
import socket
import struct
import threading
import time
from dataclasses import dataclass, field

from protocol import (
    ARENA_OP_ARENA_LIST,
    ARENA_OP_AUTH_REQ,
    ARENA_OP_CHAT,
    ARENA_OP_CLIENT_KEEPALIVE,
    ARENA_OP_ENTITY_BATCH,
    ARENA_OP_ENTITY_SYNC,
    ARENA_OP_HEARTBEAT,
    ARENA_OP_LEAVE_GAME,
    ARENA_OP_LIST_DONE,
    ARENA_OP_NAMES,
    ARENA_OP_PING,
    ARENA_OP_PLAYER_ENTRY,
    ARENA_OP_PLAYER_INFO,
    ARENA_OP_PLAYER_JOIN,
    ARENA_OP_PLAYER_LEFT,
    ARENA_OP_PLAYER_LIST,
    ARENA_OP_START_GAME,
    ARENA_TCP_PORT,
    ARENA_UDP_PORT,
    CLIENT_MAGIC,
    MODE_DEATHMATCH,
    MODE_MAYHEM,
    MODE_TEAMBATTLE,
    MODE_TRAINING,
    cstr,
    pack_arena_auth_resp,
    pack_arena_room_entry,
    pack_chat_packet,
    pack_entity_batch,
    pack_kill_counts,
    pack_names_list,
    pack_ping_reply,
    pack_player_roster,
    pack_rankings,
    pack_start_game,
    pack_team_array,
)

from mapdata import NavGrid, TileMap, discover_tiles_dir, find_map_file
from bots import TICK_HZ, ArenaBots, pack_frag_event
from tracing import PacketTracer, decode_player_state, parse_sub_events

log = logging.getLogger("netwar.arena")

# Fallback frame sizes (including 4-byte 0x55555555 magic) if pkt[8] == 0
CLIENT_OPCODE_LENS = {
    ARENA_OP_ENTITY_SYNC: 0x10,
    ARENA_OP_CLIENT_KEEPALIVE: 0x10,
    ARENA_OP_AUTH_REQ: 0x3B,
    ARENA_OP_ARENA_LIST: 0x32,
    ARENA_OP_PLAYER_LIST: 0x0E,
    ARENA_OP_START_GAME: 0x3E,
    ARENA_OP_LEAVE_GAME: 0x32,
    ARENA_OP_PLAYER_INFO: 0x22,
    ARENA_OP_PLAYER_JOIN: 0x22,
    ARENA_OP_CHAT: 0x3A,
}

MAX_BOTS = 8
# (slot, name, team, unit_type, base_x, base_y) in 0x6B wire units. Slots 60..67 stay clear of
# human session ids (1..59). Positions are the legacy roaming centres (Phase 1 replaces them).
BOT_PROFILES = [
    (60, "Vanguard", 1, 1, 1800, 1800),
    (61, "Spectre", 2, 2, 2200, 1600),
    (62, "Cobalt", 1, 3, 1500, 2200),
    (63, "Raven", 2, 1, 2000, 2400),
    (64, "Havoc", 1, 2, 2400, 2000),
    (65, "Nomad", 2, 3, 1700, 1500),
    (66, "Striker", 1, 1, 2300, 2300),
    (67, "Echo", 2, 2, 1400, 1900),
]


@dataclass
class ArenaRoom:
    arena_id: int
    name: str
    mode: int
    tileset: int
    icon_id: int
    map_name: str
    game_id: int
    players: set[int] = field(default_factory=set)


@dataclass
class ClientSession:
    session_id: int
    conn: socket.socket
    addr: tuple[str, int]
    uid: str = "Player"
    team: int = 1
    arena_id: int | None = None
    in_game: bool = False
    udp_addr: tuple[str, int] | None = None
    kills: int = 0
    deaths: int = 0
    tracer: PacketTracer | None = None
    state: dict | None = None  # last decoded type-1 player_state sub-event from this client
    state_time: float = 0.0
    _send_lock: threading.Lock = field(default_factory=threading.Lock)

    def send_tcp(self, data: bytes) -> None:
        with self._send_lock:
            try:
                self.conn.sendall(data)
            except OSError:
                pass
        if self.tracer is not None:
            self.tracer.write("tx", "tcp", self.session_id, data)


class ArenaServer:
    """Runs TCP:1332 (lobby/reliable) and UDP:1331 (real-time state/pings) for netWAR."""

    def __init__(
        self,
        bind_ip: str = "0.0.0.0",
        tcp_port: int = ARENA_TCP_PORT,
        udp_port: int = ARENA_UDP_PORT,
        bot_count: int = 3,
        trace_path: str | None = None,
        game_dir: str | None = None,
        bot_skill: str = "mixed",
    ) -> None:
        self.bot_skill = bot_skill if bot_skill in ("mixed", "rookie", "regular", "veteran") else "mixed"
        self._bot_worlds: dict[int, ArenaBots] = {}
        self._bot_lock = threading.RLock()
        self.bind_ip = bind_ip
        self.tcp_port = tcp_port
        self.udp_port = udp_port
        self.bot_count = max(0, min(MAX_BOTS, bot_count))
        self._tracer = PacketTracer(trace_path) if trace_path else None
        self._tiles_dir = discover_tiles_dir(game_dir)
        self._navs: dict[str, NavGrid | None] = {}

        self._tcp_sock: socket.socket | None = None
        self._udp_sock: socket.socket | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._start_time = time.monotonic()

        self._sessions: dict[int, ClientSession] = {}
        self._next_session_id = 1

        self._arenas: dict[int, ArenaRoom] = {
            1: ArenaRoom(1, "City Mayhem", MODE_MAYHEM, 3, 2, "city_v1", 1001),
            2: ArenaRoom(2, "Washington DC", MODE_MAYHEM, 1, 1, "city_dc", 1002),
            3: ArenaRoom(3, "Paddies Deathmatch", MODE_DEATHMATCH, 4, 5, "city_v2", 2001),
            4: ArenaRoom(4, "Jungle Team Battle", MODE_TEAMBATTLE, 5, 6, "city_v3", 3001),
            5: ArenaRoom(5, "Tundra Boot Camp", MODE_TRAINING, 12, 0x20, "city_tnc", 4001),
        }

    def nav_for(self, map_name: str, unit_class: str = "ground") -> NavGrid | None:
        """Lazily load the walkability grid for a map (None if game files are not available)."""
        key = f"{map_name}:{unit_class}"
        if key not in self._navs:
            nav = None
            if self._tiles_dir:
                path = find_map_file(self._tiles_dir, map_name)
                if path:
                    try:
                        nav = NavGrid.build(TileMap.load(path), unit_class)
                    except (OSError, ValueError) as exc:
                        log.warning("Map %s failed to load: %s", map_name, exc)
            if nav is None:
                log.warning("No walkability data for map %r (tiles dir=%r)", map_name, self._tiles_dir)
            self._navs[key] = nav
        return self._navs[key]

    def _tick_ms(self) -> int:
        return int((time.monotonic() - self._start_time) * 1000) & 0xFFFFFFFF

    def start(self) -> None:
        self._tcp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._tcp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._tcp_sock.bind((self.bind_ip, self.tcp_port))
        self._tcp_sock.listen(32)
        self._tcp_sock.settimeout(0.5)

        self._udp_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._udp_sock.bind((self.bind_ip, self.udp_port))
        self._udp_sock.settimeout(0.5)

        log.info("Arena TCP listening on %s:%d, UDP on %s:%d (bots=%d)",
                 self.bind_ip, self.tcp_port, self.bind_ip, self.udp_port, self.bot_count)

        threading.Thread(target=self._tcp_accept_loop, name="arena-tcp-accept", daemon=True).start()
        threading.Thread(target=self._udp_recv_loop, name="arena-udp-recv", daemon=True).start()
        if self.bot_count > 0:
            threading.Thread(target=self._bot_loop, name="arena-bots", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        if self._tracer is not None:
            self._tracer.close()
        for s in (self._tcp_sock, self._udp_sock):
            if s:
                try:
                    s.close()
                except OSError:
                    pass

    def _alloc_session_id(self) -> int:
        for _ in range(59):
            sid = self._next_session_id
            self._next_session_id = 1 if self._next_session_id >= 59 else self._next_session_id + 1
            if sid not in self._sessions:
                return sid
        return 1

    def _send_udp(self, addr: tuple[str, int] | None, data: bytes, trace: bool = True) -> None:
        if not addr or not self._udp_sock:
            return
        if trace and self._tracer is not None:
            self._tracer.write("tx", "udp", None, data)
        try:
            self._udp_sock.sendto(data, addr)
        except OSError:
            pass

    def _tcp_accept_loop(self) -> None:
        assert self._tcp_sock is not None
        while not self._stop.is_set():
            try:
                conn, addr = self._tcp_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                sid = self._alloc_session_id()
                sess = ClientSession(sid, conn, addr, tracer=self._tracer)
                self._sessions[sid] = sess
            threading.Thread(target=self._tcp_client_loop, args=(sess,), daemon=True).start()

    def _tcp_client_loop(self, sess: ClientSession) -> None:
        buf = bytearray()
        with sess.conn:
            sess.conn.settimeout(1.0)
            while not self._stop.is_set():
                try:
                    chunk = sess.conn.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buf.extend(chunk)

                while len(buf) >= 9:
                    idx = buf.find(CLIENT_MAGIC)
                    if idx == -1:
                        buf.clear()
                        break
                    if idx > 0:
                        del buf[:idx]
                    if len(buf) < 9:
                        break
                    opcode = buf[4]
                    pkt_len = buf[8]
                    if pkt_len < 9:
                        pkt_len = CLIENT_OPCODE_LENS.get(opcode, len(buf))
                    if len(buf) < pkt_len:
                        break
                    frame = bytes(buf[:pkt_len])
                    del buf[:pkt_len]
                    if self._tracer is not None:
                        self._tracer.write("rx", "tcp", sess.session_id, frame)
                    self._handle_tcp_packet(sess, frame)

        self._disconnect_session(sess)

    def _disconnect_session(self, sess: ClientSession) -> None:
        with self._lock:
            self._sessions.pop(sess.session_id, None)
            if sess.arena_id and sess.arena_id in self._arenas:
                room = self._arenas[sess.arena_id]
                room.players.discard(sess.session_id)
                peers = [self._sessions[p] for p in room.players if p in self._sessions]
            else:
                peers = []
        left_pkt = pack_arena_room_entry(ARENA_OP_PLAYER_LEFT, 0, sess.session_id, sess.uid)
        for p in peers:
            p.send_tcp(left_pkt)
        log.info("Arena TCP disconnect sid=%d uid=%r", sess.session_id, sess.uid)

    def _handle_tcp_packet(self, sess: ClientSession, frame: bytes) -> None:
        opcode = frame[4]
        if opcode == ARENA_OP_AUTH_REQ:
            uid = cstr(frame[0x12:0x32]) or f"Player{sess.session_id}"
            sess.uid = uid
            sess.team = (sess.session_id % 2) + 1
            log.info("Arena AUTH sid=%d uid=%r from %s", sess.session_id, uid, sess.addr)
            sess.send_tcp(pack_arena_auth_resp(sess.session_id, status=0, obsolete=0))
            return

        if opcode == ARENA_OP_ARENA_LIST:
            mode = struct.unpack_from("<I", frame, 10)[0] if len(frame) >= 14 else MODE_MAYHEM
            log.info("Arena LIST sid=%d mode=0x%x", sess.session_id, mode)
            with self._lock:
                matches = [r for r in self._arenas.values() if r.mode == mode]
                if not matches:
                    matches = [r for r in self._arenas.values() if r.mode == MODE_MAYHEM]
            for r in matches:
                sess.send_tcp(pack_arena_room_entry(ARENA_OP_ARENA_LIST, r.icon_id, r.arena_id, r.name))
            return

        if opcode == ARENA_OP_PLAYER_LIST:
            arena_id = struct.unpack_from("<i", frame, 10)[0] if len(frame) >= 14 else 1
            log.info("Arena PLAYER_LIST sid=%d arena=%d", sess.session_id, arena_id)
            with self._lock:
                room = self._arenas.get(arena_id)
                entries: list[tuple[int, str]] = []
                if room:
                    for pid in sorted(room.players):
                        if pid in self._sessions:
                            entries.append((pid, self._sessions[pid].uid))
                for bot_slot, bname, _, _, _, _ in BOT_PROFILES[: self.bot_count]:
                    entries.append((bot_slot, bname))
            for pid, pname in entries:
                sess.send_tcp(pack_arena_room_entry(ARENA_OP_PLAYER_ENTRY, 0, pid, pname))
            return

        if opcode == ARENA_OP_START_GAME:
            req_mode = struct.unpack_from("<I", frame, 14)[0] if len(frame) >= 18 else 0
            if req_mode == 0 and len(frame) >= 14:
                req_mode = struct.unpack_from("<I", frame, 10)[0]
            if req_mode == 0:
                req_mode = MODE_MAYHEM
            req_arena = struct.unpack_from("<I", frame, 30)[0] if len(frame) >= 34 else 0
            with self._lock:
                room = self._arenas.get(req_arena)
                if room is None:
                    room = next((r for r in self._arenas.values() if r.mode == req_mode), self._arenas[1])
                sess.arena_id = room.arena_id
                sess.in_game = True
                if room.mode == MODE_TEAMBATTLE:
                    sess.team = self._balanced_team(room, sess)
                room.players.add(sess.session_id)
                peers = [self._sessions[p] for p in room.players if p in self._sessions]

            # NetWarApp 0x407245 sets expected mode (+0x9c) to 0x10 for both Mayhem (0x10) and Training (0x50)
            client_mode = MODE_MAYHEM if req_mode in (MODE_MAYHEM, MODE_TRAINING) else req_mode
            team_mode = 1 if client_mode == MODE_TEAMBATTLE else 0
            log.info(
                "Arena START_GAME sid=%d uid=%r room=%r tileset=%d mode=0x%x",
                sess.session_id, sess.uid, room.name, room.tileset, client_mode,
            )

            sess.send_tcp(
                pack_start_game(
                    tileset=room.tileset,
                    game_mode=client_mode,
                    player_slot=sess.session_id,
                    team_mode=team_mode,
                    game_id=room.game_id,
                    map1=room.map_name,
                    map2=room.map_name,
                )
            )
            self._send_initial_match_state(sess, room, peers)
            return

        if opcode in (ARENA_OP_PLAYER_JOIN, ARENA_OP_PLAYER_INFO):
            name = cstr(frame[10:30]) if len(frame) >= 30 else sess.uid
            if name:
                sess.uid = name
            team = frame[7] if len(frame) > 7 else sess.team
            sess.team = team
            roster = pack_player_roster(ARENA_OP_PLAYER_INFO, sess.session_id, sess.team, sess.uid)
            for p in self._arena_peers(sess, include_self=False):
                p.send_tcp(roster)
            return

        if opcode == ARENA_OP_CHAT:
            # Client frame has 4-byte 0x55555555 magic prefix:
            # frame[4]=0x69, frame[5]=sender_slot, frame[9]=target, frame[10:58]=text
            target = frame[9] if len(frame) > 9 else 0
            text = cstr(frame[10:58]) if len(frame) > 10 else ""
            log.info("In-game CHAT sid=%d (%s) -> target=0x%02x: %s", sess.session_id, sess.uid, target, text)
            pkt = pack_chat_packet(sess.session_id, target, text)
            peers = self._arena_peers(sess, include_self=True)
            if target == 0:
                recipients = peers
            elif target >= 0x80:
                target_team = target - 0x80
                recipients = [p for p in peers if p.team == target_team or p.session_id == sess.session_id]
            else:
                recipients = [p for p in peers if p.session_id in (target, sess.session_id)]
            for p in recipients:
                p.send_tcp(pkt)
            return

        if opcode == ARENA_OP_LEAVE_GAME:
            log.info("Arena LEAVE_GAME sid=%d uid=%r", sess.session_id, sess.uid)
            with self._lock:
                sess.in_game = False
                if sess.arena_id and sess.arena_id in self._arenas:
                    self._arenas[sess.arena_id].players.discard(sess.session_id)
                sess.arena_id = None
            return

        if opcode == ARENA_OP_ENTITY_SYNC:
            log.debug("Arena ENTITY_SYNC sid=%d len=%d", sess.session_id, len(frame))
            payload = bytearray(frame[4:])
            if len(payload) >= 5:
                payload[4] = len(payload) if len(payload) < 0xFF else 0
                for p in self._arena_peers(sess, include_self=False):
                    if p.in_game:
                        p.send_tcp(bytes(payload))
            return

        if opcode == ARENA_OP_ENTITY_BATCH:
            self._handle_reliable_batch(sess, frame)
            return

        if opcode == ARENA_OP_CLIENT_KEEPALIVE:
            log.debug("Arena CLIENT_KEEPALIVE sid=%d", sess.session_id)
            return

        log.debug("Unhandled TCP arena opcode=0x%02x len=%d sid=%d", opcode, len(frame), sess.session_id)

    def _send_initial_match_state(
        self, sess: ClientSession, room: ArenaRoom, peers: list[ClientSession]
    ) -> None:
        teams: dict[int, int] = {}
        kills_deaths: dict[int, tuple[int, int]] = {}
        join_pkt = pack_player_roster(ARENA_OP_PLAYER_JOIN, sess.session_id, sess.team, sess.uid)

        for p in peers:
            teams[p.session_id] = p.team
            kills_deaths[p.session_id] = (p.kills, p.deaths)
            sess.send_tcp(pack_player_roster(ARENA_OP_PLAYER_INFO, p.session_id, p.team, p.uid))
            if p.session_id != sess.session_id:
                p.send_tcp(join_pkt)

        for bot_slot, bname, bteam, _, _, _ in BOT_PROFILES[: self.bot_count]:
            teams[bot_slot] = bteam
            kills_deaths[bot_slot] = (0, 0)
            sess.send_tcp(pack_player_roster(ARENA_OP_PLAYER_INFO, bot_slot, bteam, bname))

        sess.send_tcp(pack_team_array(room.game_id, teams))
        sess.send_tcp(pack_rankings())
        sess.send_tcp(pack_kill_counts(kills_deaths))

    def _arena_peers(self, sess: ClientSession, include_self: bool = False) -> list[ClientSession]:
        with self._lock:
            if not sess.arena_id or sess.arena_id not in self._arenas:
                return []
            room = self._arenas[sess.arena_id]
            return [
                self._sessions[p]
                for p in room.players
                if p in self._sessions and (include_self or p != sess.session_id)
            ]

    def _udp_recv_loop(self) -> None:
        assert self._udp_sock is not None
        while not self._stop.is_set():
            try:
                data, addr = self._udp_sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if len(data) < 9 or not data.startswith(CLIENT_MAGIC):
                continue
            if self._tracer is not None:
                self._tracer.write("rx", "udp", None, data)
            self._handle_udp_packet(data, addr)

    def _handle_udp_packet(self, frame: bytes, addr: tuple[str, int]) -> None:
        opcode = frame[4]
        slot = frame[5]
        sid_word = struct.unpack_from("<H", frame, 6)[0]
        sess_key = slot if slot in self._sessions else sid_word

        with self._lock:
            sess = self._sessions.get(sess_key)
            if sess is not None:
                first_udp = sess.udp_addr != addr
                sess.udp_addr = addr
                if first_udp:
                    log.info("Arena UDP registered sid=%d addr=%s op=0x%02x", sess.session_id, addr, opcode)

        if opcode == ARENA_OP_PING:
            client_tick = struct.unpack_from("<I", frame, 10)[0] if len(frame) >= 14 else 0
            reply = pack_ping_reply(slot, client_tick, self._tick_ms())
            log.debug("Arena UDP PING sid=%d tick=%u", sess_key, client_tick)
            self._send_udp(addr, reply)
            return

        if opcode == ARENA_OP_NAMES:
            with self._lock:
                names = [s.uid for s in self._sessions.values()] + [
                    b[1] for b in BOT_PROFILES[: self.bot_count]
                ]
            self._send_udp(addr, pack_names_list(names))
            return

        if opcode == ARENA_OP_ENTITY_BATCH:
            log.debug("Arena UDP 0x6B from sid=%d len=%d", sess_key, len(frame))
            if sess is not None:
                for ev in parse_sub_events(frame, 4):
                    if ev[0] == 1:
                        sess.state = decode_player_state(ev)
                        sess.state_time = time.monotonic()
                        self._feed_bots(sess)
                    elif ev[0] == 7 and ev[10] == 1:
                        self._on_frag(ev[1], ev[11], sess)
                    elif ev[0] == 5:
                        self._on_destroy(ev, sess)
            # Relay server->client format (strip 4-byte magic) to all other active peers in the same arena
            payload = bytearray(frame[4:])
            if len(payload) >= 6:
                payload[4] = len(payload) if len(payload) < 0xFF else 0
                if sess is not None:
                    for p in self._arena_peers(sess, include_self=False):
                        if p.in_game and p.udp_addr:
                            self._send_udp(p.udp_addr, bytes(payload))
            return

        if opcode == ARENA_OP_PLAYER_INFO and sess is not None:
            roster = pack_player_roster(ARENA_OP_PLAYER_INFO, sess.session_id, sess.team, sess.uid)
            for p in self._arena_peers(sess, include_self=False):
                if p.in_game and p.udp_addr:
                    self._send_udp(p.udp_addr, roster)

    @staticmethod
    def _world_mode(room: ArenaRoom | None) -> str:
        if room is None:
            return "ffa"
        if room.mode == MODE_TEAMBATTLE:
            return "team"
        if room.mode == MODE_TRAINING:
            return "training"
        return "ffa"

    def _balanced_team(self, room: ArenaRoom, sess: ClientSession) -> int:
        """Team Battle: put a joining human on whichever side (bots included) has fewer members."""
        counts = {1: 0, 2: 0}
        for _, _, bteam, *_ in BOT_PROFILES[: self.bot_count]:
            counts[bteam] += 1
        for pid in room.players:
            p = self._sessions.get(pid)
            if p is not None and p is not sess and p.team in counts:
                counts[p.team] += 1
        return 1 if counts[1] <= counts[2] else 2

    def _feed_bots(self, sess: ClientSession) -> None:
        """Give the arena's bots the human's latest position/fire input (and apply hits to bots)."""
        with self._bot_lock:
            world = self._bot_worlds.get(sess.arena_id or -1)
            if world is not None and sess.state is not None:
                st = sess.state
                world.update_human(sess.session_id, st["x"], st["y"], st["health"], st["heading"], st["input"],
                                   sess.team)

    def _handle_reliable_batch(self, sess: ClientSession, frame: bytes) -> None:
        """TCP 0x6B: reliable events (death state + frag + drops). Parse, then relay to peers."""
        events = parse_sub_events(frame, 4)
        frag_seen = False
        for ev in events:
            if ev[0] == 1:
                sess.state = decode_player_state(ev)
                sess.state_time = time.monotonic()
            elif ev[0] == 5:
                self._on_destroy(ev, sess)
            elif ev[0] == 7 and ev[10] == 1:
                log.info("Arena frag reported by sid=%d: victim=%d killer=%d", sess.session_id, ev[1], ev[11])
                self._on_frag(ev[1], ev[11], sess)
                frag_seen = True
        payload = bytearray(frame[4:])
        if len(payload) >= 6:
            payload[4] = len(payload) if len(payload) < 0xFF else 0
            for p in self._arena_peers(sess, include_self=False):
                if p.in_game:
                    p.send_tcp(bytes(payload))
        if frag_seen and sess.arena_id is not None:
            self._refresh_counts(sess.arena_id)

    def _on_destroy(self, ev: bytes, via: ClientSession) -> None:
        """Type-5: a client collected/destroyed a pickup (owner at +10, id at +11)."""
        with self._bot_lock:
            world = self._bot_worlds.get(via.arena_id or -1)
            if world is not None:
                world.remove_drop(ev[10], ev[11])

    def _refresh_counts(self, arena_id: int) -> None:
        with self._lock:
            active = [s for s in self._sessions.values() if s.in_game and s.arena_id == arena_id]
        with self._bot_lock:
            world = self._bot_worlds.get(arena_id)
            counts = world.kill_counts() if world else {}
        for s in active:
            counts[s.session_id] = (s.kills, s.deaths)
        pkt = pack_kill_counts(counts)
        for s in active:
            s.send_tcp(pkt)

    def _on_frag(self, victim: int, killer: int, via: ClientSession) -> None:
        """A client reported a frag (type-7 event): keep score for humans and bots."""
        with self._bot_lock:
            world = self._bot_worlds.get(via.arena_id or -1)
            if world is not None:
                for b in world.bots:
                    if b.slot == killer:
                        b.kills += 1
        with self._lock:
            v, k = self._sessions.get(victim), self._sessions.get(killer)
            if v is not None:
                v.deaths += 1
            if k is not None:
                k.kills += 1

    def _broadcast_counts(self, arena_id: int, active: list[ClientSession], world: ArenaBots) -> None:
        counts = world.kill_counts()
        for s in active:
            counts[s.session_id] = (s.kills, s.deaths)
        pkt = pack_kill_counts(counts)
        for s in active:
            s.send_tcp(pkt)

    def _bot_loop(self) -> None:
        """Drives one independent bot group per arena that has in-game humans (10 Hz)."""
        interval = 0.1
        last = time.monotonic()
        while not self._stop.wait(interval):
            now = time.monotonic()
            dt, last = now - last, now
            with self._lock:
                by_arena: dict[int, list[ClientSession]] = {}
                for s in self._sessions.values():
                    if s.in_game and s.udp_addr is not None and s.arena_id is not None:
                        by_arena.setdefault(s.arena_id, []).append(s)
            with self._bot_lock:
                for arena_id in list(self._bot_worlds):
                    if arena_id not in by_arena:
                        del self._bot_worlds[arena_id]  # arena emptied: bots respawn next time
            for arena_id, active in by_arena.items():
                with self._bot_lock:
                    world = self._bot_worlds.get(arena_id)
                    if world is None:
                        ref = next((s for s in active if s.state is not None), None)
                        if ref is None:
                            continue  # wait for the first human position to spawn bots near it
                        room = self._arenas.get(arena_id)
                        nav = self.nav_for(room.map_name) if room else None
                        world = self._bot_worlds[arena_id] = ArenaBots(
                            BOT_PROFILES[: self.bot_count], nav, (ref.state["x"], ref.state["y"]),
                            skill=self.bot_skill, mode=self._world_mode(room),
                        )
                        log.info("Arena %d: spawned %d bots (nav=%s, skill=%s)", arena_id, self.bot_count,
                                 nav is not None, self.bot_skill)
                    self._tick_arena_bots(arena_id, active, world, min(dt, 0.5))

    def _tick_arena_bots(self, arena_id: int, active: list[ClientSession], world: ArenaBots, dt: float) -> None:
        world.step(dt)
        collected = world.take_pickup_events()
        if collected:
            cb = pack_entity_batch(collected)
            for s in active:
                s.send_tcp(cb)
        frags = world.take_death_events()
        if frags:
            for ev in (e for e in frags if e[0] == 7):
                log.info("Arena %d: frag victim=%d killer=%d", arena_id, ev[1], ev[11])
                killer = ev[11]
                with self._lock:
                    ks = self._sessions.get(killer)
                    if ks is not None:
                        ks.kills += 1
            self._broadcast_counts(arena_id, active, world)
            batch = pack_entity_batch(frags)  # reliable (TCP), like the frag a real client sends
            for s in active:
                s.send_tcp(batch)
        # Use a human's own 62.5 Hz frame counter as the time base so bot packets look current to it.
        ref = next((s for s in active if s.state is not None), None)
        if ref is not None:
            tick16 = (ref.state["tick16"] + int((time.monotonic() - ref.state_time) * TICK_HZ)) & 0xFFFF
        else:
            tick16 = int(self._tick_ms() * TICK_HZ / 1000) & 0xFFFF
        events = world.sub_events(tick16)
        if not events:
            return
        batch = pack_entity_batch(events)
        for s in active:
            self._send_udp(s.udp_addr, batch, trace=False)
