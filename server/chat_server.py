"""Chat Server (TCP port 6667) supporting both MS Chatsock MIC binary mode and RFC 1459 IRC."""

from __future__ import annotations

import logging
import socket
import struct
import threading

from protocol import CHAT_PORT

log = logging.getLogger("netwar.chat")

SERVER_NAME = "chat.net-wars.com"
ADMIN_NICK = "WarAdmin"


def pack_mic_login_ok(member_id: int) -> bytes:
    """MIC opcode 0x18 (20 bytes): login accepted (+0x08=caps, +0x0C=member_id, +0x10=flags)."""
    buf = bytearray(0x14)
    buf[0] = 0x18
    buf[1] = 0x01  # ASCII strings
    struct.pack_into("<HIIII", buf, 2, 0x14, 0, 0, member_id, 0)
    return bytes(buf)


def pack_mic_channel(channel_id: int, name: str, topic: str = "netWAR", password: str = "") -> bytes:
    """MIC opcode 0x19: channel created/joined."""
    nb = name.encode("ascii", errors="replace")[:250]
    tb = topic.encode("ascii", errors="replace")[:250]
    pb = password.encode("ascii", errors="replace")[:250]
    total = 0x1F + len(nb) + len(tb) + len(pb)
    buf = bytearray(total)
    buf[0] = 0x19
    buf[1] = 0x01  # ASCII strings
    struct.pack_into("<HIIIIII", buf, 2, total, channel_id, 0x10, 64, 0, 0, 0)
    buf[0x1C] = len(nb)
    buf[0x1D] = len(tb)
    buf[0x1E] = len(pb)
    pos = 0x1F
    buf[pos : pos + len(nb)] = nb
    pos += len(nb)
    buf[pos : pos + len(tb)] = tb
    pos += len(tb)
    buf[pos : pos + len(pb)] = pb
    return bytes(buf)


def pack_mic_member_join(channel_id: int, member_id: int, nick: str, flags: int = 1) -> bytes:
    """MIC opcode 0x1A: member joined channel."""
    nb = nick.encode("ascii", errors="replace")[:250]
    total = 0x11 + len(nb)
    buf = bytearray(total)
    buf[0] = 0x1A
    buf[1] = 0x01  # ASCII strings
    struct.pack_into("<HIII", buf, 2, total, channel_id, member_id, flags)
    buf[0x10] = len(nb)
    buf[0x11 : 0x11 + len(nb)] = nb
    return bytes(buf)


def pack_mic_member_part(channel_id: int, member_id: int, reason: str = "") -> bytes:
    """MIC opcode 0x1F: member left/parted channel."""
    rb = reason.encode("ascii", errors="replace")[:250]
    total = 0x0C + len(rb)
    buf = bytearray(total)
    buf[0] = 0x1F
    buf[1] = 0x01
    struct.pack_into("<HII", buf, 2, total, member_id, channel_id)
    if rb:
        buf[0x0C : 0x0C + len(rb)] = rb
    return bytes(buf)


def pack_mic_text_msg(sender_mid: int, target_id: int, text: str, is_private: bool = False) -> bytes:
    """MIC opcode 0x22 ('\"'): channel or private text message."""
    tb = text.encode("ascii", errors="replace")[:500]
    total = 0x0C + len(tb)
    buf = bytearray(total)
    buf[0] = 0x22
    buf[1] = 0x03 if is_private else 0x01  # bit0=ASCII, bit1=private/whisper
    struct.pack_into("<HII", buf, 2, total, sender_mid, target_id)
    buf[0x0C : 0x0C + len(tb)] = tb
    return bytes(buf)


def pack_mic_cmd_result(status: int = 0, cmd_tag: int = 0) -> bytes:
    """MIC opcode 0x14 (11 bytes): command status/ack."""
    buf = bytearray(0x0B)
    buf[0] = 0x14
    buf[1] = 0x01
    struct.pack_into("<HIHB", buf, 2, 0x0B, 0, status, cmd_tag & 0xFF)
    return bytes(buf)


class ChatClientSession:
    def __init__(self, conn: socket.socket, addr: tuple[str, int], server: "ChatServer") -> None:
        self.conn = conn
        self.addr = addr
        self.server = server
        self.nick = ""
        self.user = ""
        self.member_id = 0
        self.registered = False
        self.mic_mode = False
        self.channels: set[str] = set()
        self.mic_channels: set[int] = set()
        self._lock = threading.Lock()

    def send_raw(self, data: bytes) -> None:
        with self._lock:
            try:
                self.conn.sendall(data)
            except OSError:
                pass

    def send_line(self, line: str) -> None:
        self.send_raw((line.rstrip("\r\n") + "\r\n").encode("ascii", errors="replace"))


class ChatServer:
    """Chat server supporting MS Chatsock.dll MIC binary mode and IRC fallback."""

    def __init__(self, bind_ip: str = "0.0.0.0", port: int = CHAT_PORT) -> None:
        self.bind_ip = bind_ip
        self.port = port
        self._sock: socket.socket | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._next_member_id = 100
        self._next_channel_id = 0x10004
        self._clients: dict[str, ChatClientSession] = {}
        self._mic_channel_ids: dict[str, int] = {
            "NETWARMAIN": 0x10001,
            "NETWARDC": 0x10002,
            "NETWARNORTH": 0x10003,
            "NETWARTRAIN": 0x10004,
        }
        self._mic_sessions: dict[int, ChatClientSession] = {}
        self._mic_channel_members: dict[int, set[int]] = {
            0x10001: set(),
            0x10002: set(),
            0x10003: set(),
            0x10004: set(),
        }
        self._channels: dict[str, set[str]] = {
            "#NETWARMAIN": {ADMIN_NICK},
            "#NETWARDC": {ADMIN_NICK},
            "#NETWARNORTH": {ADMIN_NICK},
            "#NETWARTRAIN": {ADMIN_NICK},
        }

    def start(self) -> None:
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((self.bind_ip, self.port))
        self._sock.listen(32)
        self._sock.settimeout(0.5)
        log.info("Chat MIC/IRC listening on %s:%d", self.bind_ip, self.port)
        threading.Thread(target=self._accept_loop, name="chat-accept", daemon=True).start()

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
            sess = ChatClientSession(conn, addr, self)
            with self._lock:
                sess.member_id = self._next_member_id
                self._next_member_id += 1
            threading.Thread(target=self._client_loop, args=(sess,), daemon=True).start()

    def _client_loop(self, sess: ChatClientSession) -> None:
        buf = bytearray()
        with sess.conn:
            sess.conn.settimeout(1.0)
            while not self._stop.is_set():
                try:
                    data = sess.conn.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not data:
                    break
                buf.extend(data)

                if not sess.mic_mode:
                    while b"\n" in buf:
                        nl = buf.index(b"\n")
                        raw_line = bytes(buf[:nl])
                        del buf[: nl + 1]
                        line = raw_line.decode("ascii", errors="replace").strip("\r")
                        if line:
                            self._handle_line(sess, line)
                        if sess.mic_mode:
                            break

                if sess.mic_mode:
                    while len(buf) >= 4:
                        pkt_len = struct.unpack_from("<H", buf, 2)[0]
                        if pkt_len < 4:
                            del buf[:4]
                            continue
                        if len(buf) < pkt_len:
                            break
                        frame = bytes(buf[:pkt_len])
                        del buf[:pkt_len]
                        self._handle_mic_frame(sess, frame)
        self._cleanup(sess)

    def _cleanup(self, sess: ChatClientSession) -> None:
        part_notices: list[tuple[int, list[ChatClientSession]]] = []
        with self._lock:
            if sess.nick and self._clients.get(sess.nick) is sess:
                del self._clients[sess.nick]
            self._mic_sessions.pop(sess.member_id, None)
            for ch in list(sess.channels):
                members = self._channels.get(ch)
                if members and sess.nick in members:
                    members.discard(sess.nick)
            for cid in list(sess.mic_channels):
                mids = self._mic_channel_members.get(cid)
                if mids:
                    mids.discard(sess.member_id)
                    targets = [self._mic_sessions[m] for m in mids if m in self._mic_sessions]
                    if targets:
                        part_notices.append((cid, targets))
                sess.mic_channels.discard(cid)
        for cid, targets in part_notices:
            pkt = pack_mic_member_part(cid, sess.member_id)
            for t in targets:
                t.send_raw(pkt)
        log.info("Chat disconnect nick=%r mid=%d", sess.nick, sess.member_id)

    def _handle_mic_frame(self, sess: ChatClientSession, frame: bytes) -> None:
        op = frame[0]
        flags = frame[1]
        log.debug("MIC [mid=%d] <- op=0x%02x flags=0x%02x len=%d", sess.member_id, op, flags, len(frame))

        if op in (0x01, 0x02):  # Login (0x01 auth / 0x02 anon)
            nick = "Player"
            if len(frame) >= 0x0F:
                l0, l1, l2 = frame[0x0C], frame[0x0D], frame[0x0E]
                step = 1 if (flags & 1) else 2
                pos = 0x0F
                s0 = frame[pos : pos + l0 * step]
                pos += l0 * step
                s1 = frame[pos : pos + l1 * step]
                pos += l1 * step
                s2 = frame[pos : pos + l2 * step]
                raw_nick = s0 or s2 or s1
                if raw_nick:
                    nick = raw_nick.decode("ascii" if (flags & 1) else "utf-16-le", errors="replace").strip("\x00")
            sess.nick = nick.lstrip("`") or f"Player{sess.member_id}"
            with self._lock:
                self._clients[sess.nick] = sess
                self._mic_sessions[sess.member_id] = sess
            log.info("MIC Login (op=0x%02x) nick=%r mid=%d", op, sess.nick, sess.member_id)
            sess.send_raw(pack_mic_login_ok(sess.member_id))
            return

        if op == 0x03:  # Channel or private text message (Chatsock 0x5dda3abd)
            if len(frame) < 10:
                return
            target_id = struct.unpack_from("<I", frame, 4)[0]
            l0, l1 = frame[8], frame[9]
            step = 1 if (flags & 1) else 2
            enc = "ascii" if (flags & 1) else "utf-16-le"
            raw_text = frame[10 + l0 * step : 10 + (l0 + l1) * step]
            text = raw_text.decode(enc, errors="replace").rstrip("\x00")
            with self._lock:
                if target_id in self._mic_channel_members:
                    mids = self._mic_channel_members[target_id]
                    targets = [
                        self._mic_sessions[m]
                        for m in mids
                        if m in self._mic_sessions and m != sess.member_id
                    ]
                    is_priv = False
                elif target_id in self._mic_sessions:
                    targets = [self._mic_sessions[target_id]]
                    is_priv = True
                else:
                    targets = []
                    is_priv = False
            if targets and text:
                pkt = pack_mic_text_msg(sess.member_id, target_id, text, is_private=is_priv)
                for t in targets:
                    t.send_raw(pkt)
            return

        if op in (0x04, 0x05):  # 0x04=CreateChannel, 0x05=JoinChannel
            chan_name = "NETWARMAIN"
            step = 1 if (flags & 1) else 2
            if op == 0x04 and len(frame) >= 0x1E:
                l_name = frame[0x16]
                raw_ch = frame[0x1E : 0x1E + l_name * step]
            elif op == 0x05 and len(frame) >= 0x0C:
                l_name = frame[0x0A]
                raw_ch = frame[0x0C : 0x0C + l_name * step]
            else:
                raw_ch = b""
            if raw_ch:
                chan_name = raw_ch.decode("ascii" if (flags & 1) else "utf-16-le", errors="replace").strip("\x00")
            with self._lock:
                if chan_name not in self._mic_channel_ids:
                    self._next_channel_id += 1
                    self._mic_channel_ids[chan_name] = self._next_channel_id
                cid = self._mic_channel_ids[chan_name]
                members = self._mic_channel_members.setdefault(cid, set())
                existing = [self._mic_sessions[m] for m in members if m in self._mic_sessions and m != sess.member_id]
                members.add(sess.member_id)
                sess.mic_channels.add(cid)
            log.info("MIC Join/Create (op=0x%02x) channel=%r cid=%d nick=%r", op, chan_name, cid, sess.nick)
            sess.send_raw(pack_mic_channel(cid, chan_name))
            admin_mid = 0x20000 + (cid & 0xFFFF)
            sess.send_raw(pack_mic_member_join(cid, admin_mid, ADMIN_NICK, flags=1))
            for peer in existing:
                sess.send_raw(pack_mic_member_join(cid, peer.member_id, peer.nick or "Player", flags=0))
                peer.send_raw(pack_mic_member_join(cid, sess.member_id, sess.nick or "Player", flags=0))
            sess.send_raw(pack_mic_member_join(cid, sess.member_id, sess.nick or "Player", flags=0))
            return

        if op == 0x06:  # Quit / disconnect (Chatsock 0x5ddac1b9)
            log.debug("MIC Quit (op=0x06) nick=%r mid=%d", sess.nick, sess.member_id)
            return

        if op == 0x07 and len(frame) >= 8:  # Leave channel (Chatsock 0x5dda321a)
            cid = struct.unpack_from("<I", frame, 4)[0]
            with self._lock:
                members = self._mic_channel_members.get(cid)
                if members:
                    members.discard(sess.member_id)
                    peers = [self._mic_sessions[m] for m in members if m in self._mic_sessions]
                else:
                    peers = []
                sess.mic_channels.discard(cid)
            pkt = pack_mic_member_part(cid, sess.member_id)
            for p in peers:
                p.send_raw(pkt)
            return

        if op in (0x0E, 0x0F, 0x10):  # Property/channel queries
            log.debug("MIC Query/Prop (op=0x%02x) mid=%d", op, sess.member_id)
            sess.send_raw(pack_mic_cmd_result(status=0, cmd_tag=op))
            return

        log.debug("Unhandled MIC op=0x%02x mid=%d len=%d", op, sess.member_id, len(frame))

    def _maybe_register(self, sess: ChatClientSession) -> None:
        if sess.registered or not sess.nick or not sess.user:
            return
        sess.registered = True
        with self._lock:
            self._clients[sess.nick] = sess
        n = sess.nick
        sess.send_line(f":{SERVER_NAME} 001 {n} :Welcome to netWAR Chat {n}")
        sess.send_line(f":{SERVER_NAME} 002 {n} :Your host is {SERVER_NAME}")
        sess.send_line(f":{SERVER_NAME} 003 {n} :This server was created 1997")
        sess.send_line(f":{SERVER_NAME} 004 {n} {SERVER_NAME} 1.0 o o")
        sess.send_line(f":{SERVER_NAME} 375 {n} :- {SERVER_NAME} Message of the Day -")
        sess.send_line(f":{SERVER_NAME} 372 {n} :- Welcome back to netWAR!")
        sess.send_line(f":{SERVER_NAME} 376 {n} :End of /MOTD command.")

    def _handle_line(self, sess: ChatClientSession, line: str) -> None:
        log.debug("IRC [%s] <- %s", sess.nick or sess.addr[0], line)
        trailing = ""
        if " :" in line:
            head, trailing = line.split(" :", 1)
        else:
            head = line
        parts = head.split()
        if not parts:
            return
        cmd = parts[0].upper()
        args = parts[1:]

        # Chatsock.dll sends "MODE ISMIC\r\n" right after connect;
        # replying "YESMIC\r\n" switches Chatsock into MIC binary mode required by NetWarApp.
        if cmd == "MODE" and args and args[0].upper() == "ISMIC":
            sess.mic_mode = True
            sess.send_line("YESMIC")
            log.info("Chat client %s switched to MIC binary mode", sess.addr)
            return

        if cmd == "NICK" and args:
            sess.nick = args[0].lstrip(":")
            self._maybe_register(sess)
            return

        if cmd == "USER":
            sess.user = args[0] if args else (sess.nick or "player")
            self._maybe_register(sess)
            return

        if cmd == "PASS":
            return

        if cmd == "PING":
            token = trailing or (args[0] if args else SERVER_NAME)
            sess.send_line(f":{SERVER_NAME} PONG {SERVER_NAME} :{token}")
            return

        if cmd == "QUIT":
            sess.send_line("ERROR :Closing Link")
            return

        if cmd == "JOIN" and args:
            raw_ch = args[0].split(",", 1)[0]
            ch = raw_ch if raw_ch.startswith("#") else "#" + raw_ch
            with self._lock:
                members = self._channels.setdefault(ch, {ADMIN_NICK})
                members.add(ADMIN_NICK)
                members.add(sess.nick)
                sess.channels.add(ch)
                names_list = " ".join(f"@{m}" if m == ADMIN_NICK else m for m in sorted(members))
                targets = [self._clients[m] for m in members if m in self._clients]
            join_msg = f":{sess.nick}!{sess.nick}@netwar.local JOIN :{ch}"
            for t in targets:
                t.send_line(join_msg)
            sess.send_line(f":{SERVER_NAME} 332 {sess.nick} {ch} :netWAR Lobby Channel")
            sess.send_line(f":{SERVER_NAME} 353 {sess.nick} = {ch} :{names_list}")
            sess.send_line(f":{SERVER_NAME} 366 {sess.nick} {ch} :End of /NAMES list.")
            return

        if cmd == "PART" and args:
            raw_ch = args[0]
            ch = raw_ch if raw_ch.startswith("#") else "#" + raw_ch
            with self._lock:
                members = self._channels.get(ch, set())
                targets = [self._clients[m] for m in members if m in self._clients]
                members.discard(sess.nick)
                sess.channels.discard(ch)
            part_msg = f":{sess.nick}!{sess.nick}@netwar.local PART {ch}"
            for t in targets:
                t.send_line(part_msg)
            return

        if cmd == "NAMES" and args:
            ch = args[0] if args[0].startswith("#") else "#" + args[0]
            with self._lock:
                members = self._channels.get(ch, {ADMIN_NICK})
                names_list = " ".join(f"@{m}" if m == ADMIN_NICK else m for m in sorted(members))
            sess.send_line(f":{SERVER_NAME} 353 {sess.nick} = {ch} :{names_list}")
            sess.send_line(f":{SERVER_NAME} 366 {sess.nick} {ch} :End of /NAMES list.")
            return

        if cmd == "WHO" and args:
            target = args[0]
            with self._lock:
                if target.startswith("#"):
                    members = sorted(self._channels.get(target, {ADMIN_NICK}))
                else:
                    members = [target] if target in self._clients or target == ADMIN_NICK else []
            for m in members:
                ch = target if target.startswith("#") else "*"
                sess.send_line(
                    f":{SERVER_NAME} 352 {sess.nick} {ch} {m} netwar.local {SERVER_NAME} {m} H@ :0 {m}"
                )
            sess.send_line(f":{SERVER_NAME} 315 {sess.nick} {target} :End of /WHO list.")
            return

        if cmd == "LIST":
            sess.send_line(f":{SERVER_NAME} 321 {sess.nick} Channel :Users Name")
            with self._lock:
                for ch, members in sorted(self._channels.items()):
                    sess.send_line(f":{SERVER_NAME} 322 {sess.nick} {ch} {len(members)} :netWAR Channel")
            sess.send_line(f":{SERVER_NAME} 323 {sess.nick} :End of /LIST")
            return

        if cmd in ("PRIVMSG", "NOTICE") and args:
            target = args[0]
            msg_line = f":{sess.nick}!{sess.nick}@netwar.local {cmd} {target} :{trailing}"
            with self._lock:
                if target.startswith("#"):
                    members = self._channels.get(target, set())
                    dests = [self._clients[m] for m in members if m in self._clients and m != sess.nick]
                else:
                    dests = [self._clients[target]] if target in self._clients else []
            for d in dests:
                d.send_line(msg_line)
            return

        sess.send_line(f":{SERVER_NAME} 421 {sess.nick or '*'} {cmd} :Unknown command")
