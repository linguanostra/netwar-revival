#!/usr/bin/env python3
"""End-to-end automated protocol tests for Master, Chat, and Arena servers."""

from __future__ import annotations

import os
import socket
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from arena_server import ArenaServer
from chat_server import ChatServer
from master_server import MasterServer
from protocol import (
    ARENA_OP_ARENA_LIST,
    ARENA_OP_AUTH_REQ,
    ARENA_OP_AUTH_RESP,
    ARENA_OP_CHAT,
    ARENA_OP_ENTITY_BATCH,
    ARENA_OP_ENTITY_SYNC,
    ARENA_OP_LEAVE_GAME,
    ARENA_OP_LIST_DONE,
    ARENA_OP_PING,
    ARENA_OP_PLAYER_LIST,
    ARENA_OP_START_GAME,
    CLIENT_MAGIC,
    MODE_MAYHEM,
    UA_OP_GET_CHANNELS,
    UA_OP_GET_FILE_LIST,
    UA_OP_GET_TOP_SCORES,
    UA_OP_GET_USER_STATS,
    UA_OP_GET_VERSION_INFO,
    UA_OP_HANDSHAKE,
    UA_OP_LOGIN,
    UA_OP_UPDATE_STATS,
    UA_VERSION_OK,
    cstr,
    fixed_str,
)
from storage import UserStore


def recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("unexpected EOF")
        buf.extend(chunk)
    return bytes(buf)


def free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class NetwarProtocolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "users.json")
        self.master_port = free_tcp_port()
        self.chat_port = free_tcp_port()
        self.arena_tcp_port = free_tcp_port()
        self.arena_udp_port = free_udp_port()

        self.store = UserStore(self.db_path, open_auth=True)
        self.master = MasterServer(
            "127.0.0.1", self.master_port, "127.0.0.1",
            self.arena_tcp_port, self.arena_udp_port, self.store,
        )
        self.chat = ChatServer("127.0.0.1", self.chat_port)
        self.arena = ArenaServer("127.0.0.1", self.arena_tcp_port, self.arena_udp_port, bot_count=2)

        self.master.start()
        self.chat.start()
        self.arena.start()

    def tearDown(self) -> None:
        self.arena.stop()
        self.chat.stop()
        self.master.stop()
        self.tmp.cleanup()

    def _rpc(self, req: bytes, resp_len: int) -> bytes:
        with socket.create_connection(("127.0.0.1", self.master_port), timeout=5) as s:
            banner = recv_exact(s, 0x19)
            self.assertEqual(len(banner), 0x19)
            self.assertNotEqual(chr(banner[3]), "_")
            s.sendall(req)
            return recv_exact(s, resp_len)

    def test_master_rpc_flow(self) -> None:
        # 0x65 handshake
        r = self._rpc(struct.pack("<II", 0, UA_OP_HANDSHAKE), 0x26)
        self.assertEqual(struct.unpack_from("<I", r, 8)[0], UA_VERSION_OK)

        # 0x133 version info
        r = self._rpc(struct.pack("<III", 0, UA_OP_GET_VERSION_INFO, 0), 0xD5)
        self.assertEqual(cstr(r[0x0C + 0x37 : 0x0C + 0x45]), "release")

        # 0x131 login
        req = struct.pack("<III20s20sI", 0, UA_OP_LOGIN, 0, b"Tester", b"secret", 1)
        r = self._rpc(req, 0x853)
        self.assertEqual(struct.unpack_from("<I", r, 8)[0], 1)
        zone_count = struct.unpack_from("<i", r, 0x15B)[0]
        self.assertEqual(zone_count, 4)
        zhost = cstr(r[0x15F + 0x37 : 0x15F + 0x49])
        ztcp, _, zudp = struct.unpack_from("<I8sI", r, 0x15F + 0x49)
        self.assertEqual(zhost, "127.0.0.1")
        self.assertEqual(ztcp, self.arena_tcp_port)
        self.assertEqual(zudp, self.arena_udp_port)

        # 0x132 channels (must have space before NUL)
        r = self._rpc(struct.pack("<III", 0, UA_OP_GET_CHANNELS, 0), 0x844)
        cnt = struct.unpack_from("<I", r, 0x0C)[0]
        self.assertEqual(cnt, 4)
        self.assertIn(b" ", r[0x10 : 0x10 + 21])
        self.assertIn(b" ", r[0x10 + 21 : 0x10 + 42])

        # 0x12D update stats, 0x12E user stats, 0x12F top scores, 0x130 file list
        prof = bytearray(0x86)
        prof[:7] = b"Tester\x00"
        struct.pack_into("<II", prof, 0x51, 5, 2)
        r = self._rpc(struct.pack("<II", 0, UA_OP_UPDATE_STATS) + bytes(prof), 0x0C)
        self.assertEqual(struct.unpack_from("<I", r, 8)[0], 1)

        r = self._rpc(struct.pack("<II20s", 0, UA_OP_GET_USER_STATS, b"Tester"), 0x114)
        self.assertEqual(cstr(r[0x0C : 0x0C + 20]), "Tester")

        r = self._rpc(struct.pack("<IIIII", 0, UA_OP_GET_TOP_SCORES, 1, 9, MODE_MAYHEM), 0x14B0)
        self.assertEqual(struct.unpack_from("<I", r, 8)[0], 1)
        self.assertGreaterEqual(struct.unpack_from("<I", r, 0x0C)[0], 1)

        r = self._rpc(struct.pack("<III20s", 0, UA_OP_GET_FILE_LIST, 0, b"release"), 0x46C)
        self.assertEqual(struct.unpack_from("<I", r, 8)[0], 0)

    def test_chat_mic_flow(self) -> None:
        with socket.create_connection(("127.0.0.1", self.chat_port), timeout=5) as s:
            s.sendall(b"MODE ISMIC\r\n")
            line = s.recv(64)
            self.assertEqual(line, b"YESMIC\r\n")

            # MIC 0x01 Login
            login_pkt = bytearray(0x18)
            login_pkt[0] = 0x01
            login_pkt[1] = 0x01
            struct.pack_into("<H", login_pkt, 2, len(login_pkt))
            login_pkt[0x0C] = 6
            login_pkt[0x0F:0x15] = b"Tester"
            s.sendall(login_pkt)
            resp = recv_exact(s, 0x14)
            self.assertEqual(resp[0], 0x18)

            # MIC 0x05 JoinChannel
            ch_name = b"NETWARMAIN"
            ch_pkt = bytearray(0x0C + len(ch_name))
            ch_pkt[0] = 0x05
            ch_pkt[1] = 0x01
            struct.pack_into("<H", ch_pkt, 2, len(ch_pkt))
            ch_pkt[0x0A] = len(ch_name)
            ch_pkt[0x0C:] = ch_name
            s.sendall(ch_pkt)
            hdr4 = recv_exact(s, 4)
            self.assertEqual(hdr4[0], 0x19)
            body = recv_exact(s, struct.unpack_from("<H", hdr4, 2)[0] - 4)
            self.assertGreater(len(body), 0)
            cid = struct.unpack_from("<I", body, 0)[0]
            hdr4_m = recv_exact(s, 4)
            self.assertEqual(hdr4_m[0], 0x1A)
            body_m1 = recv_exact(s, struct.unpack_from("<H", hdr4_m, 2)[0] - 4)
            admin_mid = struct.unpack_from("<I", body_m1, 4)[0]
            hdr4_m2 = recv_exact(s, 4)
            self.assertEqual(hdr4_m2[0], 0x1A)
            body_m2 = recv_exact(s, struct.unpack_from("<H", hdr4_m2, 2)[0] - 4)
            player_mid = struct.unpack_from("<I", body_m2, 4)[0]
            self.assertEqual(len({cid, admin_mid, player_mid}), 3)

            # MIC 0x10 query -> 0x14 ack
            q_pkt = bytearray(0x18)
            q_pkt[0] = 0x10
            q_pkt[1] = 0x05
            struct.pack_into("<H", q_pkt, 2, len(q_pkt))
            s.sendall(q_pkt)
            ack = recv_exact(s, 0x0B)
            self.assertEqual(ack[0], 0x14)
            self.assertEqual(ack[0x0A], 0x10)

            # MIC 0x03 channel text relay between two MIC clients -> 0x22
            with socket.create_connection(("127.0.0.1", self.chat_port), timeout=5) as s2:
                s2.sendall(b"MODE ISMIC\r\n")
                self.assertEqual(s2.recv(64), b"YESMIC\r\n")
                login2 = bytearray(0x18)
                login2[0], login2[1] = 0x01, 0x01
                struct.pack_into("<H", login2, 2, len(login2))
                login2[0x0C] = 7
                login2[0x0F:0x16] = b"Tester2"
                s2.sendall(login2)
                self.assertEqual(recv_exact(s2, 0x14)[0], 0x18)
                s2.sendall(ch_pkt)
                # Drain s2's 0x19 + admin/peer/self 0x1A packets and s1's peer-join 0x1A
                h19 = recv_exact(s2, 4)
                recv_exact(s2, struct.unpack_from("<H", h19, 2)[0] - 4)
                for _ in range(3):
                    ha = recv_exact(s2, 4)
                    recv_exact(s2, struct.unpack_from("<H", ha, 2)[0] - 4)
                hj = recv_exact(s, 4)
                self.assertEqual(hj[0], 0x1A)
                recv_exact(s, struct.unpack_from("<H", hj, 2)[0] - 4)

                msg_bytes = b"hello mic"
                m_pkt = bytearray(10 + len(msg_bytes))
                m_pkt[0] = 0x03
                m_pkt[1] = 0x01
                struct.pack_into("<H", m_pkt, 2, len(m_pkt))
                struct.pack_into("<I", m_pkt, 4, cid)
                m_pkt[8] = 0
                m_pkt[9] = len(msg_bytes)
                m_pkt[10:] = msg_bytes
                s.sendall(m_pkt)

                mh = recv_exact(s2, 4)
                self.assertEqual(mh[0], 0x22)
                mbody = recv_exact(s2, struct.unpack_from("<H", mh, 2)[0] - 4)
                self.assertEqual(mbody[8:], msg_bytes)

            # MIC 0x06 quit
            quit_pkt = bytearray(8)
            quit_pkt[0] = 0x06
            quit_pkt[1] = 0x01
            struct.pack_into("<H", quit_pkt, 2, len(quit_pkt))
            s.sendall(quit_pkt)

    def test_arena_lobby_and_udp_gameplay(self) -> None:
        with socket.create_connection(("127.0.0.1", self.arena_tcp_port), timeout=5) as tcp1, \
             socket.create_connection(("127.0.0.1", self.arena_tcp_port), timeout=5) as tcp2, \
             socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp1, \
             socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp2:
            udp1.settimeout(3)
            udp2.settimeout(3)

            # Client 1 auth (0x4B -> 0x4C)
            auth1 = bytearray(0x3B)
            auth1[:4] = CLIENT_MAGIC
            auth1[4] = ARENA_OP_AUTH_REQ
            auth1[8] = 0x3B
            auth1[0x12:0x19] = b"Player1"
            tcp1.sendall(auth1)
            resp1 = recv_exact(tcp1, 0x3F)
            self.assertEqual(resp1[0], ARENA_OP_AUTH_RESP)
            sid1 = struct.unpack_from("<H", resp1, 0x3D)[0]
            self.assertGreaterEqual(sid1, 1)

            # Client 2 auth
            auth2 = bytearray(0x3B)
            auth2[:4] = CLIENT_MAGIC
            auth2[4] = ARENA_OP_AUTH_REQ
            auth2[8] = 0x3B
            auth2[0x12:0x19] = b"Player2"
            tcp2.sendall(auth2)
            resp2 = recv_exact(tcp2, 0x3F)
            sid2 = struct.unpack_from("<H", resp2, 0x3D)[0]

            # Arena list (0x82 -> 0x82 x2, no 0x80 sentinel)
            req_list = bytearray(0x32)
            req_list[:4] = CLIENT_MAGIC
            req_list[4] = ARENA_OP_ARENA_LIST
            req_list[8] = 0x32
            struct.pack_into("<I", req_list, 10, MODE_MAYHEM)
            tcp1.sendall(req_list)
            arena_pkt = recv_exact(tcp1, 0x2A)
            self.assertEqual(arena_pkt[0], ARENA_OP_ARENA_LIST)
            self.assertGreater(arena_pkt[5], 0)
            arena_id = struct.unpack_from("<i", arena_pkt, 6)[0]
            arena_pkt2 = recv_exact(tcp1, 0x2A)
            self.assertEqual(arena_pkt2[0], ARENA_OP_ARENA_LIST)
            self.assertGreater(arena_pkt2[5], 0)

            # Player list (0x8C -> 0x81)
            req_pl = bytearray(0x0E)
            req_pl[:4] = CLIENT_MAGIC
            req_pl[4] = ARENA_OP_PLAYER_LIST
            req_pl[8] = 0x0E
            struct.pack_into("<i", req_pl, 10, arena_id)
            tcp1.sendall(req_pl)
            pl_pkt = recv_exact(tcp1, 0x2A)
            self.assertEqual(pl_pkt[0], 0x81)
            bot1_name = cstr(pl_pkt[10:42])
            pl_pkt2 = recv_exact(tcp1, 0x2A)
            bot2_name = cstr(pl_pkt2[10:42])
            self.assertEqual([bot1_name, bot2_name], ["Vanguard", "Spectre"])

            # Both join game (0x6E)
            for sock, sid in ((tcp1, sid1), (tcp2, sid2)):
                join = bytearray(0x3E)
                join[:4] = CLIENT_MAGIC
                join[4] = ARENA_OP_START_GAME
                join[5] = sid
                join[8] = 0x3E
                struct.pack_into("<I", join, 14, MODE_MAYHEM)
                struct.pack_into("<I", join, 30, arena_id)
                sock.sendall(join)
                start_pkt = recv_exact(sock, 0x3A)
                self.assertEqual(start_pkt[0], ARENA_OP_START_GAME)
                self.assertEqual(struct.unpack_from("<I", start_pkt, 10)[0], MODE_MAYHEM)
                self.assertGreater(struct.unpack_from("<I", start_pkt, 0x26)[0], 0)

            # Drain initial match state packets on both TCP sockets before testing TCP chat/sync
            for sock in (tcp1, tcp2):
                sock.settimeout(0.5)
                try:
                    while sock.recv(4096):
                        pass
                except socket.timeout:
                    pass
                sock.settimeout(5)

            # TCP in-game chat (0x69) with 4-byte magic prefix: frame[9]=target, frame[10:58]=text
            chat_req = bytearray(0x3A)
            chat_req[:4] = CLIENT_MAGIC
            chat_req[4] = ARENA_OP_CHAT
            chat_req[5] = sid1
            chat_req[8] = 0x3A
            chat_req[9] = 0  # broadcast to all
            chat_req[10:21] = b"hello arena"
            tcp1.sendall(chat_req)
            chat_echo = recv_exact(tcp1, 0x36)
            chat_recv = recv_exact(tcp2, 0x36)
            self.assertEqual(chat_echo[0], ARENA_OP_CHAT)
            self.assertEqual(cstr(chat_recv[6:54]), "hello arena")

            # TCP entity sync (0x36) len 16 -> relayed as 12-byte server frame
            sync_req = bytearray(0x10)
            sync_req[:4] = CLIENT_MAGIC
            sync_req[4] = ARENA_OP_ENTITY_SYNC
            sync_req[5] = sid1
            sync_req[8] = 0x10
            sync_req[14] = 0x42
            tcp1.sendall(sync_req)
            sync_recv = recv_exact(tcp2, 0x0C)
            self.assertEqual(sync_recv[0], ARENA_OP_ENTITY_SYNC)
            self.assertEqual(sync_recv[10], 0x42)

            # UDP ping (0x4A) from both
            for udp, sid in ((udp1, sid1), (udp2, sid2)):
                ping = bytearray(0x16)
                ping[:4] = CLIENT_MAGIC
                ping[4] = ARENA_OP_PING
                ping[5] = sid
                ping[8] = 0x16
                struct.pack_into("<I", ping, 10, 12345)
                udp.sendto(ping, ("127.0.0.1", self.arena_udp_port))
                pong, _ = udp.recvfrom(1024)
                self.assertEqual(pong[0], ARENA_OP_PING)
                self.assertEqual(struct.unpack_from("<I", pong, 6)[0], 12345)

            # UDP 0x6B relay from Player1 -> Player2
            batch = bytearray(4 + 6 + 16)
            batch[:4] = CLIENT_MAGIC
            batch[4] = ARENA_OP_ENTITY_BATCH
            batch[5] = sid1
            batch[8] = len(batch)
            batch[9] = 1
            batch[10] = 1
            batch[11] = sid1
            batch[12] = 99
            udp1.sendto(batch, ("127.0.0.1", self.arena_udp_port))
            while True:
                relayed, _ = udp2.recvfrom(1024)
                if relayed[0] == ARENA_OP_ENTITY_BATCH and relayed[6 + 1] == sid1:
                    self.assertEqual(relayed[6 + 2], 99)
                    break

            # Leave game (0xB4)
            leave = bytearray(0x32)
            leave[:4] = CLIENT_MAGIC
            leave[4] = ARENA_OP_LEAVE_GAME
            leave[5] = sid1
            leave[8] = 0x32
            tcp1.sendall(leave)


if __name__ == "__main__":
    unittest.main(verbosity=2)
