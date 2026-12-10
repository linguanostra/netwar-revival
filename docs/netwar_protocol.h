#pragma once
/**
 * netwar_protocol.h
 *
 * Byte-exact wire structures reconstructed from netWAR (1997):
 *   - netwar.exe     (Master updater/launcher)
 *   - NetWarApp.exe  (Lobby, UAclient RPC, Arena TCP/UDP bridge)
 *   - Netwar.dll     (Watcom real-time game engine)
 */

#include <cstdint>

#ifdef __cplusplus
extern "C" {
#endif

#pragma pack(push, 1)

/* ============================================================================
 * Constants & Enumerations
 * ========================================================================== */

constexpr uint16_t NETWAR_MASTER_PORT     = 7000;
constexpr uint16_t NETWAR_CHAT_PORT       = 6667;
constexpr uint16_t NETWAR_ARENA_TCP_PORT  = 1332;
constexpr uint16_t NETWAR_ARENA_UDP_PORT  = 1331;

constexpr uint32_t NETWAR_CLIENT_MAGIC    = 0x55555555u;
constexpr uint32_t UA_VERSION_OK          = 0x0001918Du;

enum GameMode : uint32_t {
    MODE_MAYHEM      = 0x10,
    MODE_DEATHMATCH  = 0x20,
    MODE_TEAMBATTLE  = 0x40,
    MODE_TRAINING    = 0x50,
};

enum MasterRpcOpcode : uint32_t {
    UA_OP_HANDSHAKE        = 0x0065,
    UA_OP_GET_USER_INFO    = 0x012C,
    UA_OP_UPDATE_STATS     = 0x012D,
    UA_OP_GET_USER_STATS   = 0x012E,
    UA_OP_GET_TOP_SCORES   = 0x012F,
    UA_OP_GET_FILE_LIST    = 0x0130,
    UA_OP_LOGIN            = 0x0131,
    UA_OP_GET_CHANNELS     = 0x0132,
    UA_OP_GET_VERSION_INFO = 0x0133,

    UA_RESP_LOGIN          = 0x0195,
    UA_RESP_CHANNELS       = 0x0196,
    UA_RESP_VERSION_INFO   = 0x0197,
};

enum ArenaOpcode : uint8_t {
    ARENA_OP_NAMES         = 0x38,
    ARENA_OP_TEAM_ARRAY    = 0x48,
    ARENA_OP_SPECIAL_EVENT = 0x49,
    ARENA_OP_PING          = 0x4A,
    ARENA_OP_AUTH_REQ      = 0x4B,
    ARENA_OP_AUTH_RESP     = 0x4C,
    ARENA_OP_MESSAGE       = 0x4D,
    ARENA_OP_CHAT          = 0x69,
    ARENA_OP_ENTITY_BATCH  = 0x6B,
    ARENA_OP_PLAYER_JOIN   = 0x6C,
    ARENA_OP_PLAYER_INFO   = 0x6D,
    ARENA_OP_START_GAME    = 0x6E,
    ARENA_OP_RANKINGS      = 0x70,
    ARENA_OP_KILL_COUNTS   = 0x71,
    ARENA_OP_LIST_DONE     = 0x80,
    ARENA_OP_PLAYER_ENTRY  = 0x81,
    ARENA_OP_ARENA_LIST    = 0x82,
    ARENA_OP_PLAYER_LIST   = 0x8C,
    ARENA_OP_LEAVE_GAME    = 0xB4,
    ARENA_OP_HEARTBEAT     = 0xB5,
    ARENA_OP_PLAYER_LEFT   = 0xB6,
};

/* ============================================================================
 * 1. Master RPC Packets (TCP 7000)
 * ========================================================================== */

struct UaRpcHeader {
    uint32_t session_id;
    uint32_t opcode;
    uint32_t status;
};
static_assert(sizeof(UaRpcHeader) == 12, "UaRpcHeader must be 12 bytes");

struct UaHandshakeReq {
    uint32_t session_id;
    uint32_t opcode;     /* 0x65 */
};
static_assert(sizeof(UaHandshakeReq) == 8, "UaHandshakeReq must be 8 bytes");

struct UaHandshakeResp {
    uint32_t session_id;
    uint32_t opcode;     /* 0x65 */
    uint32_t status;     /* 0x1918d = OK */
    char     cipher_key[26];
};
static_assert(sizeof(UaHandshakeResp) == 0x26, "UaHandshakeResp must be 0x26 bytes");

struct UaSimpleReq {
    uint32_t session_id;
    uint32_t opcode;     /* 0x132 or 0x133 */
    uint32_t status;
};
static_assert(sizeof(UaSimpleReq) == 0x0C, "UaSimpleReq must be 0x0C bytes");

struct UaVersionInfoResp {
    UaRpcHeader hdr;     /* opcode = 0x197 */
    uint8_t     info[0xC9]; /* +0x37 within info = version string e.g. "release" */
};
static_assert(sizeof(UaVersionInfoResp) == 0xD5, "UaVersionInfoResp must be 0xD5 bytes");

struct UaLoginReq {
    UaRpcHeader hdr;     /* opcode = 0x131 */
    char        uid[20];
    char        pw[20];
    uint32_t    flags;   /* 1 */
};
static_assert(sizeof(UaLoginReq) == 0x38, "UaLoginReq must be 0x38 bytes");

struct WarZoneRecord {
    int32_t  zone_id;    /* +0x00: War Zone ID */
    char     name[51];   /* +0x04: War Zone display name */
    char     host[18];   /* +0x37: IPv4 string e.g. "10.0.2.2" */
    uint32_t tcp_port;   /* +0x49: Arena TCP port (1332) */
    uint8_t  pad1[8];    /* +0x4D */
    uint32_t udp_port;   /* +0x55: Arena UDP port (1331) */
};
static_assert(sizeof(WarZoneRecord) == 0x59, "WarZoneRecord must be 0x59 bytes");

struct WarZoneTable {
    int32_t       count;
    WarZoneRecord zones[20];
};
static_assert(sizeof(WarZoneTable) == 0x6F8, "WarZoneTable must be 0x6F8 bytes");

struct UaLoginResp {
    UaRpcHeader  hdr;           /* opcode = 0x195, status = 1 (OK) / 0 (fail) */
    uint8_t      info[0xC9];    /* copied to NetWarAppDlg + 0x1ac.. */
    uint8_t      profile[0x86]; /* copied to DAT_00436430 (user stats/ranks) */
    WarZoneTable warzones;      /* copied to NetWarAppDlg + 0x1b4 */
};
static_assert(sizeof(UaLoginResp) == 0x853, "UaLoginResp must be 0x853 bytes");

struct ChatChannelEntry {
    char channel_name[21]; /* MUST have space ' ' terminator before NUL for 0x4080aa */
    char admin_nick[21];   /* MUST have space ' ' terminator before NUL for 0x4080aa */
};
static_assert(sizeof(ChatChannelEntry) == 0x2A, "ChatChannelEntry must be 0x2A bytes");

struct UaChannelListResp {
    UaRpcHeader      hdr;      /* opcode = 0x196 */
    uint32_t         count;
    ChatChannelEntry entries[50];
};
static_assert(sizeof(UaChannelListResp) == 0x844, "UaChannelListResp must be 0x844 bytes");

struct UaUpdateStatsReq {
    uint32_t session_id;
    uint32_t opcode;     /* 0x12d */
    uint8_t  profile[0x86];
};
static_assert(sizeof(UaUpdateStatsReq) == 0x8E, "UaUpdateStatsReq must be 0x8E bytes");

struct UaUserStatsReq {
    UaRpcHeader hdr;     /* opcode = 0x12e */
    char        uid[16];
};
static_assert(sizeof(UaUserStatsReq) == 0x1C, "UaUserStatsReq must be 0x1C bytes");

struct UaTopScoresReq {
    uint32_t session_id;
    uint32_t opcode;     /* 0x12f */
    uint32_t start_rank;
    uint32_t count;      /* 1..20 */
    uint32_t mode;
};
static_assert(sizeof(UaTopScoresReq) == 0x14, "UaTopScoresReq must be 0x14 bytes");

struct UaStatsRecord {
    uint8_t data[0x108];
};
static_assert(sizeof(UaStatsRecord) == 0x108, "UaStatsRecord must be 0x108 bytes");

struct UaUserStatsResp {
    UaRpcHeader   hdr;
    UaStatsRecord record;
};
static_assert(sizeof(UaUserStatsResp) == 0x114, "UaUserStatsResp must be 0x114 bytes");

struct UaTopScoresResp {
    UaRpcHeader   hdr;
    uint32_t      total_or_pad;
    UaStatsRecord records[20];
};
static_assert(sizeof(UaTopScoresResp) == 0x14B0, "UaTopScoresResp must be 0x14B0 bytes");

struct UaFileListReq {
    UaRpcHeader hdr;     /* opcode = 0x130 */
    char        version[20];
};
static_assert(sizeof(UaFileListReq) == 0x20, "UaFileListReq must be 0x20 bytes");

struct UaFileEntry {
    char filename[64];
    char subdir[48];
};
static_assert(sizeof(UaFileEntry) == 0x70, "UaFileEntry must be 0x70 bytes");

struct UaFileListResp {
    uint32_t    session_id;
    uint32_t    opcode;
    uint32_t    file_count;
    UaFileEntry files[10];
};
static_assert(sizeof(UaFileListResp) == 0x46C, "UaFileListResp must be 0x46C bytes");

/* ============================================================================
 * 2. Arena Lobby & Gameplay Packets (TCP 1332 / UDP 1331)
 * ========================================================================== */

struct ArenaServerHeader {
    uint8_t opcode;
    uint8_t slot;
    uint8_t reserved[2];
    uint8_t length;
};
static_assert(sizeof(ArenaServerHeader) == 5, "ArenaServerHeader must be 5 bytes");

struct ArenaClientHeader {
    uint32_t magic;      /* 0x55555555 */
    uint8_t  opcode;
    uint8_t  slot;
    uint16_t session_id;
    uint8_t  length;
};
static_assert(sizeof(ArenaClientHeader) == 9, "ArenaClientHeader must be 9 bytes");

struct ArenaAuthReq {
    ArenaClientHeader hdr;     /* opcode = 0x4B, length = 0x3B */
    uint8_t           pad[9];
    char              uid[32];
    char              pw[9];
};
static_assert(sizeof(ArenaAuthReq) == 0x3B, "ArenaAuthReq must be 0x3B bytes");

struct ArenaAuthResp {
    uint8_t  opcode;      /* 0x4C */
    uint8_t  pad1[5];
    uint32_t status;      /* 0 = OK */
    uint32_t obsolete;    /* 0 = current version */
    uint8_t  pad2[0x2F];
    uint16_t session_id;  /* offset 0x3D */
};
static_assert(sizeof(ArenaAuthResp) == 0x3F, "ArenaAuthResp must be 0x3F bytes");

struct ArenaRoomEntry {
    uint8_t opcode;       /* 0x82 = arena, 0x81 = player, 0xB6 = player_left */
    uint8_t icon_id;      /* tileset/map icon id (for 0x82) */
    uint8_t pad[4];
    int32_t id;           /* arena_id or player_id */
    char    name[32];     /* display name */
};
static_assert(sizeof(ArenaRoomEntry) == 0x2A, "ArenaRoomEntry must be 0x2A bytes");

struct ArenaJoinReq {
    ArenaClientHeader hdr;     /* opcode = 0x6E, length = 0x3E */
    uint8_t           pad;     /* +9 */
    uint32_t          mode;    /* +10: 0x10/0x20/0x40/0x50 */
    uint32_t          pad2;    /* +14 */
    uint32_t          mode2;   /* +18 */
    uint32_t          arena_id;/* +22 */
    uint8_t           pad3[0x24];
};
static_assert(sizeof(ArenaJoinReq) == 0x3E, "ArenaJoinReq must be 0x3E bytes");

struct StartGamePkt {
    uint8_t  opcode;       /* 0x6E */
    uint8_t  pad[5];       /* +1..+5 (pkt[4] == 0x3A) */
    uint32_t tileset;      /* +6 */
    uint32_t game_mode;    /* +10 */
    uint32_t reserved1;    /* +14 */
    uint32_t player_slot;  /* +18 */
    uint32_t reserved2;    /* +22 */
    uint32_t reserved3;    /* +26 */
    uint32_t team_mode;    /* +30 */
    uint32_t game_id;      /* +34 */
    uint32_t reserved4;    /* +38 */
    char     map1[8];      /* +42 */
    char     map2[8];      /* +50 */
};
static_assert(sizeof(StartGamePkt) == 0x3A, "StartGamePkt must be 0x3A bytes");

struct PingPkt {
    uint8_t  opcode;       /* 0x4A */
    uint8_t  slot;
    uint8_t  pad[4];       /* pkt[4] == 0x12 */
    uint32_t client_tick;  /* +6 */
    uint32_t server_tick;  /* +10 */
    uint32_t reserved;     /* +14 */
};
static_assert(sizeof(PingPkt) == 0x12, "PingPkt must be 0x12 bytes");

struct PlayerRosterPkt {
    uint8_t opcode;        /* 0x6C = join, 0x6D = info */
    uint8_t slot;          /* +1: 0..63 */
    uint8_t pad[5];        /* +2..+6 (pkt[4] == 0x1E) */
    uint8_t team;          /* +7 */
    uint8_t pad2[2];       /* +8..+9 */
    char    name[20];      /* +10..+29 */
};
static_assert(sizeof(PlayerRosterPkt) == 0x1E, "PlayerRosterPkt must be 0x1E bytes");

struct InGameChatPkt {
    uint8_t opcode;        /* 0x69 */
    uint8_t sender_slot;   /* +1 */
    uint8_t pad[3];        /* pkt[4] == 0x36 */
    uint8_t target;        /* +5: 0=broadcast, slot=whisper, team+0x80=team */
    char    text[48];      /* +6..+53 */
};
static_assert(sizeof(InGameChatPkt) == 0x36, "InGameChatPkt must be 0x36 bytes");

struct EntitySubEvent {
    uint8_t  sub_type;     /* 1=state, 4=spawn_proj, 5=hit_proj, 6=cmd, 7=event */
    uint8_t  slot;
    uint8_t  health;
    uint8_t  reserved;
    uint16_t tick16;
    uint16_t x_tile;
    uint16_t y_tile;
    uint8_t  dir;
    uint8_t  unit_type;
    uint8_t  frame;
    uint8_t  action;
    uint8_t  ammo;
    uint8_t  flags;
};
static_assert(sizeof(EntitySubEvent) == 0x10, "EntitySubEvent must be 0x10 bytes");

#pragma pack(pop)

#ifdef __cplusplus
}
#endif
