"""Byte-exact wire protocol definitions and packet builders for netWAR (1997)."""

from __future__ import annotations

import struct

MASTER_PORT = 7000
CHAT_PORT = 6667
ARENA_TCP_PORT = 1332
ARENA_UDP_PORT = 1331

CLIENT_MAGIC = b"\x55\x55\x55\x55"
UA_VERSION_OK = 0x0001918D

# Master RPC opcodes
UA_OP_HANDSHAKE = 0x0065
UA_OP_GET_USER_INFO = 0x012C
UA_OP_UPDATE_STATS = 0x012D
UA_OP_GET_USER_STATS = 0x012E
UA_OP_GET_TOP_SCORES = 0x012F
UA_OP_GET_FILE_LIST = 0x0130
UA_OP_LOGIN = 0x0131
UA_OP_GET_CHANNELS = 0x0132
UA_OP_GET_VERSION_INFO = 0x0133

UA_RESP_LOGIN = 0x0195
UA_RESP_CHANNELS = 0x0196
UA_RESP_VERSION_INFO = 0x0197

# Game modes
MODE_MAYHEM = 0x10
MODE_DEATHMATCH = 0x20
MODE_TEAMBATTLE = 0x40
MODE_TRAINING = 0x50

# Arena opcodes
ARENA_OP_ENTITY_SYNC = 0x36
ARENA_OP_CLIENT_KEEPALIVE = 0x37
ARENA_OP_NAMES = 0x38
ARENA_OP_TEAM_ARRAY = 0x48
ARENA_OP_SPECIAL_EVENT = 0x49
ARENA_OP_PING = 0x4A
ARENA_OP_AUTH_REQ = 0x4B
ARENA_OP_AUTH_RESP = 0x4C
ARENA_OP_MESSAGE = 0x4D
ARENA_OP_CHAT = 0x69
ARENA_OP_ENTITY_BATCH = 0x6B
ARENA_OP_PLAYER_JOIN = 0x6C
ARENA_OP_PLAYER_INFO = 0x6D
ARENA_OP_START_GAME = 0x6E
ARENA_OP_RANKINGS = 0x70
ARENA_OP_KILL_COUNTS = 0x71
ARENA_OP_LIST_DONE = 0x80
ARENA_OP_PLAYER_ENTRY = 0x81
ARENA_OP_ARENA_LIST = 0x82
ARENA_OP_PLAYER_LIST = 0x8C
ARENA_OP_LEAVE_GAME = 0xB4
ARENA_OP_HEARTBEAT = 0xB5
ARENA_OP_PLAYER_LEFT = 0xB6


def cstr(data: bytes) -> str:
    """Decode a NUL-terminated ASCII C string."""
    idx = data.find(b"\x00")
    if idx != -1:
        data = data[:idx]
    return data.decode("ascii", errors="replace").strip()


def fixed_str(text: str, length: int) -> bytes:
    """Encode an ASCII string into a fixed NUL-padded buffer."""
    raw = text.encode("ascii", errors="replace")[: max(0, length - 1)]
    return raw.ljust(length, b"\x00")


def space_terminated_str(text: str, length: int = 21) -> bytes:
    """Encode a space-terminated string for NetWarApp 0x4080aa (`while (*p != ' ')`)."""
    raw = text.encode("ascii", errors="replace")[: max(0, length - 2)]
    return (raw + b" ").ljust(length, b"\x00")


def make_server_packet(opcode: int, slot: int, total_len: int) -> bytearray:
    """Allocate a zeroed server->client arena packet with opcode, slot, and length byte."""
    pkt = bytearray(total_len)
    pkt[0] = opcode & 0xFF
    pkt[1] = slot & 0xFF
    pkt[4] = total_len if total_len < 0xFF else 0
    return pkt


def pack_warzone_record(zone_id: int, name: str, host: str, tcp_port: int, udp_port: int) -> bytes:
    """Pack a 0x59-byte WarZoneRecord matching NetWarApp 0x4052f8 & 0x4081ab..0x4081d4."""
    return struct.pack(
        "<i51s18sI8sI",
        zone_id,
        fixed_str(name, 51),
        fixed_str(host, 18),
        tcp_port,
        b"\x00" * 8,
        udp_port,
    )


def pack_channel_entry(channel_name: str, admin_nick: str) -> bytes:
    """Pack a 0x2A-byte ChatChannelEntry with space-terminated names."""
    return space_terminated_str(channel_name, 21) + space_terminated_str(admin_nick, 21)


def pack_arena_auth_resp(session_id: int, status: int = 0, obsolete: int = 0) -> bytes:
    """Pack a 0x3F-byte 0x4C auth clearance packet."""
    pkt = make_server_packet(ARENA_OP_AUTH_RESP, session_id & 0xFF, 0x3F)
    struct.pack_into("<II", pkt, 6, status, obsolete)
    struct.pack_into("<H", pkt, 0x3D, session_id)
    return bytes(pkt)


def pack_arena_room_entry(opcode: int, icon_id: int, item_id: int, name: str) -> bytes:
    """Pack a 0x2A-byte 0x82 (arena), 0x81 (player), or 0xB6 (player left) packet."""
    pkt = make_server_packet(opcode, icon_id, 0x2A)
    pkt[5] = icon_id & 0xFF
    struct.pack_into("<i32s", pkt, 6, item_id, fixed_str(name, 32))
    return bytes(pkt)


def pack_start_game(
    tileset: int,
    game_mode: int,
    player_slot: int,
    team_mode: int,
    game_id: int,
    map1: str = "city_v1",
    map2: str = "city_v1",
) -> bytes:
    """Pack a 0x3A-byte 0x6E StartGame packet for NetWarApp 0x4074e9 & Netwar.dll 0x416820."""
    pkt = make_server_packet(ARENA_OP_START_GAME, player_slot, 0x3A)
    struct.pack_into(
        "<IIIIIIIII8s8s",
        pkt,
        6,
        tileset,
        game_mode,
        0,
        player_slot,
        0,
        0,
        team_mode,
        0,
        game_id,
        fixed_str(map1, 8),
        fixed_str(map2, 8),
    )
    return bytes(pkt)


def pack_player_roster(opcode: int, slot: int, team: int, name: str) -> bytes:
    """Pack a 0x1E-byte 0x6C (join) or 0x6D (info) roster packet."""
    pkt = make_server_packet(opcode, slot, 0x1E)
    pkt[7] = team & 0xFF
    pkt[10:30] = fixed_str(name, 20)
    return bytes(pkt)


def pack_ping_reply(slot: int, client_tick: int, server_tick: int) -> bytes:
    """Pack a 0x12-byte 0x4A RTT ping reply."""
    pkt = make_server_packet(ARENA_OP_PING, slot, 0x12)
    struct.pack_into("<II", pkt, 6, client_tick & 0xFFFFFFFF, server_tick & 0xFFFFFFFF)
    return bytes(pkt)


def pack_team_array(game_id: int, teams: dict[int, int]) -> bytes:
    """Pack a 0x48 bulk team/status array (pkt[1]=0 so NetWarApp checks game_id at +6)."""
    total = 12 + 64
    pkt = make_server_packet(ARENA_OP_TEAM_ARRAY, 0, total)
    struct.pack_into("<I", pkt, 6, game_id)
    pkt[10] = 0
    pkt[11] = 63
    for slot, team in teams.items():
        if 0 <= slot < 64:
            pkt[12 + slot] = team & 0xFF
    return bytes(pkt)


def pack_rankings(rankings: bytes | None = None) -> bytes:
    """Pack a 0x46-byte 0x70 rankings packet."""
    pkt = make_server_packet(ARENA_OP_RANKINGS, 0, 0x46)
    if rankings:
        pkt[6 : 6 + min(64, len(rankings))] = rankings[:64]
    return bytes(pkt)


def pack_kill_counts(kills_deaths: dict[int, tuple[int, int]]) -> bytes:
    """Pack a 0x86-byte 0x71 kill/death count table (64 slots x 2 bytes)."""
    pkt = make_server_packet(ARENA_OP_KILL_COUNTS, 0, 0x86)
    for slot, (k, d) in kills_deaths.items():
        if 0 <= slot < 64:
            pkt[6 + slot * 2] = min(255, max(0, k))
            pkt[6 + slot * 2 + 1] = min(255, max(0, d))
    return bytes(pkt)


def pack_entity_batch(sub_events: list[bytes]) -> bytes:
    """Pack a 0x6B batch containing up to 15 16-byte EntitySubEvent frames."""
    count = min(15, len(sub_events))
    total = 6 + count * 16
    pkt = make_server_packet(ARENA_OP_ENTITY_BATCH, 0, total)
    pkt[5] = count
    for i in range(count):
        ev = sub_events[i]
        pkt[6 + i * 16 : 6 + (i + 1) * 16] = ev[:16].ljust(16, b"\x00")
    return bytes(pkt)


def pack_names_list(names: list[str]) -> bytes:
    """Pack a 0x38 player names list packet (Netwar.dll 0x427e34)."""
    count = min(16, len(names))
    total = 4 + max(1, count) * 32
    pkt = make_server_packet(ARENA_OP_NAMES, count, total)
    for i in range(count):
        pkt[4 + i * 32 : 4 + (i + 1) * 32] = fixed_str(names[i], 32)
    return bytes(pkt)


def pack_chat_packet(sender_slot: int, target: int, text: str) -> bytes:
    """Pack a 0x36-byte 0x69 in-game chat packet."""
    pkt = make_server_packet(ARENA_OP_CHAT, sender_slot, 0x36)
    pkt[5] = target & 0xFF
    pkt[6:54] = fixed_str(text, 48)
    return bytes(pkt)
