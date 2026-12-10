"""netWAR Master RPC Server (TCP port 7000) emulating mw.oln.headland-media.com."""

from __future__ import annotations

import logging
import socket
import struct
import threading

from protocol import (
    ARENA_TCP_PORT,
    ARENA_UDP_PORT,
    MASTER_PORT,
    UA_OP_GET_CHANNELS,
    UA_OP_GET_FILE_LIST,
    UA_OP_GET_TOP_SCORES,
    UA_OP_GET_USER_INFO,
    UA_OP_GET_USER_STATS,
    UA_OP_GET_VERSION_INFO,
    UA_OP_HANDSHAKE,
    UA_OP_LOGIN,
    UA_OP_UPDATE_STATS,
    UA_RESP_CHANNELS,
    UA_RESP_LOGIN,
    UA_RESP_VERSION_INFO,
    UA_VERSION_OK,
    cstr,
    fixed_str,
    pack_channel_entry,
    pack_warzone_record,
)
from storage import UserStore

log = logging.getLogger("netwar.master")

# Plaintext mode banner (25 bytes; byte[3] == 'W' != '_')
BANNER = b"NETWAR-MASTER-SERVER-v1\r\n"

DEFAULT_ZONES = [
    ("Lakes War Zone", "NETWARMAIN", "WarAdmin"),
    ("Washington DC", "NETWARDC", "WarAdmin"),
    ("Northern Front", "NETWARNORTH", "WarAdmin"),
    ("Basic Training", "NETWARTRAIN", "WarAdmin"),
]


def _recv_exact(conn: socket.socket, n: int) -> bytes | None:
    chunks = []
    remaining = n
    while remaining > 0:
        chunk = conn.recv(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


class MasterServer:
    """Handles UAclient RPC requests from netwar.exe and NetWarApp.exe."""

    def __init__(
        self,
        bind_ip: str = "0.0.0.0",
        port: int = MASTER_PORT,
        advertise_ip: str = "10.0.2.2",
        arena_tcp_port: int = ARENA_TCP_PORT,
        arena_udp_port: int = ARENA_UDP_PORT,
        store: UserStore | None = None,
    ) -> None:
        self.bind_ip = bind_ip
        self.port = port
        self.advertise_ip = advertise_ip
        self.arena_tcp_port = arena_tcp_port
        self.arena_udp_port = arena_udp_port
        self.store = store or UserStore("users.json")
        self._sock: socket.socket | None = None
        self._stop = threading.Event()

    def start(self) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((self.bind_ip, self.port))
        self._sock.listen(32)
        self._sock.settimeout(0.5)
        log.info("Master RPC listening on %s:%d (advertise=%s)", self.bind_ip, self.port, self.advertise_ip)
        threading.Thread(target=self._accept_loop, name="master-accept", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass

    def _accept_loop(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                conn, addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(
                target=self._handle_client,
                args=(conn, addr),
                daemon=True,
            ).start()

    def _handle_client(self, conn: socket.socket, addr: tuple[str, int]) -> None:
        with conn:
            conn.settimeout(15.0)
            try:
                conn.sendall(BANNER)
                hdr8 = _recv_exact(conn, 8)
                if not hdr8:
                    return
                session_id, opcode = struct.unpack("<II", hdr8)
                resp = self._dispatch(conn, session_id, opcode)
                if resp is not None:
                    conn.sendall(resp)
            except (OSError, struct.error) as exc:
                log.debug("Master client %s error: %s", addr, exc)

    def _dispatch(self, conn: socket.socket, session_id: int, opcode: int) -> bytes | None:
        if opcode == UA_OP_HANDSHAKE:  # 0x08B total
            log.info("RPC 0x65 handshake")
            resp = bytearray(0x26)
            struct.pack_into("<III", resp, 0, session_id, UA_OP_HANDSHAKE, UA_VERSION_OK)
            resp[0x0C : 0x0C + 7] = b"NETWAR\x00"
            return bytes(resp)

        if opcode == UA_OP_GET_VERSION_INFO:  # 0x0CB total
            _recv_exact(conn, 4)
            log.info("RPC 0x133 getVersionInfo -> release")
            resp = bytearray(0xD5)
            struct.pack_into("<III", resp, 0, session_id, UA_RESP_VERSION_INFO, 1)
            resp[0x0C + 0x37 : 0x0C + 0x37 + 8] = b"release\x00"
            return bytes(resp)

        if opcode == UA_OP_LOGIN:  # 0x38B total
            body = _recv_exact(conn, 0x38 - 8)
            if not body:
                return None
            uid = cstr(body[4:24])
            pw = cstr(body[24:44])
            ok, profile = self.store.authenticate_or_create(uid, pw)
            log.info("RPC 0x131 login uid=%r -> %s", uid, "OK" if ok else "DENIED")
            resp = bytearray(0x853)
            struct.pack_into("<III", resp, 0, session_id, UA_RESP_LOGIN, 1 if ok else 0)
            resp[0x0C + 0x37 : 0x0C + 0x37 + 8] = b"release\x00"
            resp[0xD5 : 0xD5 + 0x86] = profile
            # WarZoneTable at 0x15B (0x6F8 bytes)
            struct.pack_into("<i", resp, 0x15B, len(DEFAULT_ZONES))
            for idx, (zname, _, _) in enumerate(DEFAULT_ZONES):
                rec = pack_warzone_record(idx + 1, zname, self.advertise_ip, self.arena_tcp_port, self.arena_udp_port)
                off = 0x15F + idx * 0x59
                resp[off : off + 0x59] = rec
            return bytes(resp)

        if opcode == UA_OP_GET_CHANNELS:  # 0x0CB total
            _recv_exact(conn, 4)
            log.info("RPC 0x132 getChannels -> %d channels", len(DEFAULT_ZONES))
            resp = bytearray(0x844)
            struct.pack_into("<IIII", resp, 0, session_id, UA_RESP_CHANNELS, 1, len(DEFAULT_ZONES))
            for idx, (_, chan, admin) in enumerate(DEFAULT_ZONES):
                off = 0x10 + idx * 0x2A
                resp[off : off + 0x2A] = pack_channel_entry(chan, admin)
            return bytes(resp)

        if opcode in (UA_OP_GET_USER_INFO, UA_OP_GET_USER_STATS):  # 0x1CB total
            body = _recv_exact(conn, 0x1C - 8)
            if not body:
                return None
            uid = cstr(body[0:20])
            log.info("RPC 0x%x getUserStats uid=%r", opcode, uid)
            if opcode == UA_OP_GET_USER_INFO:
                _, prof = self.store.authenticate_or_create(uid, "netwar")
                resp = bytearray(0x92)
                struct.pack_into("<III", resp, 0, session_id, opcode, 1)
                resp[0x0C : 0x0C + 0x86] = prof
                return bytes(resp)
            resp = bytearray(0x114)
            struct.pack_into("<III", resp, 0, session_id, opcode, 1)
            resp[0x0C : 0x0C + 0x108] = self.store.build_stats_record(uid, with_leading_id=False)
            return bytes(resp)

        if opcode == UA_OP_UPDATE_STATS:  # 0x8EB total
            body = _recv_exact(conn, 0x8E - 8)
            if not body:
                return None
            self.store.update_profile(body[:0x86])
            log.info("RPC 0x12D updateUserStats")
            return struct.pack("<III", session_id, opcode, 1)

        if opcode == UA_OP_GET_TOP_SCORES:  # 0x14B total
            body = _recv_exact(conn, 0x14 - 8)
            if not body:
                return None
            start_rank, count, mode = struct.unpack("<III", body[:12])
            rec_count, records_bytes = self.store.get_top_scores(start_rank, count)
            log.info(
                "RPC 0x12F getTopScores mode=0x%x start=%d count=%d -> %d",
                mode, start_rank, count, rec_count,
            )
            resp = bytearray(0x14B0)
            struct.pack_into("<IIII", resp, 0, session_id, opcode, 1, rec_count)
            resp[0x10 : 0x10 + 20 * 0x108] = records_bytes
            return bytes(resp)

        if opcode == UA_OP_GET_FILE_LIST:  # 0x20B total
            _recv_exact(conn, 0x20 - 8)
            log.info("RPC 0x130 getFileList -> 0 files")
            resp = bytearray(0x46C)
            struct.pack_into("<III", resp, 0, session_id, opcode, 0)
            return bytes(resp)

        log.warning("Unknown Master RPC opcode 0x%x", opcode)
        return struct.pack("<III", session_id, 0x79B, 0)
