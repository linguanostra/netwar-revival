# netWAR (1997) Complete Network Protocol Specification

All multi-byte integers are **little-endian** unless explicitly noted (`htons`/`htonl` for socket addresses).

---

## 1. Master RPC Protocol (`mw.oln.headland-media.com`, TCP Port `7000`)

Implemented by `UAclient` in both `netwar.exe` and `NetWarApp.exe` (via Rogue Wave `RWSocket`).

### 1.1 Connection & Framing (`NetWarApp 0x40d0d2`, `0x40e2f0`)
1. Client opens TCP connection to `mw.oln.headland-media.com:7000`.
2. **Server Greeting Banner**: Server immediately sends **25 bytes** (`0x19` bytes).
   - Client inspects `banner[3]` (`local_51`):
     - If `banner[3] == '_'` (and request opcode != `0x65`), client enables **XOR obfuscation** for both request and response using `key` received in opcode `0x65` (`key_byte = sum((key_byte * 2 + key[i]) & 0xFF)`).
     - If `banner[3] != '_'` (e.g. `"NETWAR-MASTER-SERVER-v1\r\n"`), **plaintext mode** is used for all RPCs.
3. **RPC Frame Header (12 bytes)**:
   - `+0x00` `uint32_t session_id` (0)
   - `+0x04` `uint32_t opcode`
   - `+0x08` `uint32_t status` (0 on request; result code on response)
4. Every request sends a fixed-size struct, and the server replies with a fixed-size struct for that opcode.

### 1.2 Master RPC Opcodes

| Req Opcode | Req Size | Resp Opcode | Resp Size | Function (`NetWarApp`) | Description |
|---|---:|---|---:|---|---|
| `0x65` | `0x08` | `0x65` | `0x26` | `0x40cb3b` | Handshake / version check (`status == 0x1918d`, `key[22]` at `+0x10`? actually `param_1+0x27d` = `+0x14`) |
| `0x133` | `0x0c` | `0x197` | `0xd5` | `0x40b941` | Get client version & news (`+0x0c..+0xd4`: `0xc9` bytes, version string at `+0x43` = payload `+0x37`, e.g. `"release\0"`) |
| `0x131` | `0x38` | `0x195` | `0x853` | `0x40c0b9` | Login (`uid[20]` at `+0x0c`, `pw[20]` at `+0x20`, `uint32 flag` at `+0x34`). Resp: `status=1` ok (`0` fail), `info[0xc9]` at `+0x0c`, `user_profile[0x86]` at `+0xd5`, `warzones[0x6f8]` at `+0x15b` |
| `0x132` | `0x0c` | `0x196` | `0x844` | `0x40c340` | Get War Zone chat channel table (`+0x0c`: `count` `uint32` + `50 * 0x2a` entries) |
| `0x12c` | `0x8e` | — | `0x0c` | `0x40bc23` | Update user stats (`user_profile[0x86]` at `+0x0c`) |
| `0x12d` | `0x8e` | — | `0x0c` | `0x40bc23` | Same opcode `0x12d` in `NetWarApp`: Update user profile/stats (`0x86` bytes at `+0x0c`) |
| `0x12e` | `0x1c` | — | `0x114` | `0x40bd30` | Get single user stats (`uid[20]` at `+0x0c`). Resp: `0x108`-byte `UserStats` at `+0x0c` |
| `0x12f` | `0x14` | — | `0x14b0` | `0x40be53` | Get top scores (`mode` at `+0x08`, `start` at `+0x0c`, `count` at `+0x10`, max 20). Resp: `20 * 0x108` `UserStats` at `+0x0c` |
| `0x130` | `0x20` | — | `0x46c` | `0x40bf67` | Get patch file list (`ver[20]` at `+0x0c`). Resp: `uint32 file_count` at `+0x10`? (`*local_60`), followed by `0x70`-byte `FileEntry` records |

### 1.3 `WarZoneTable` (`0x6f8` bytes inside `0x131` response)
- `+0x00` `int32_t zone_count` (copied to `NetWarAppDlg + 0x1b4`)
- `+0x04` `WarZoneRecord zones[20]` (`0x59` = 89 bytes each):
  - `+0x00` `int32_t zone_id`
  - `+0x04` `char name[51]` (null-terminated War Zone display name)
  - `+0x37` `char host[18]` (dotted-decimal IPv4 string e.g. `"10.0.2.2"`, copied to `this+0x194`)
  - `+0x49` `uint32_t tcp_port` (Arena TCP port e.g. `1332`, stored at `this+0x198`)
  - `+0x4D` `uint8_t pad[8]`
  - `+0x55` `uint32_t udp_port` (Arena UDP port e.g. `1331`, stored at `this+0x19c`)

### 1.4 `ChatChannelTable` (`0x838` bytes inside `0x132` response)
- `+0x00` `uint32_t count` (copied to `this + 0x8ac`)
- `+0x04` `ChatChannelEntry entries[50]` (`0x2a` = 42 bytes each, starting at `this + 0x8b0`):
  - `+0x00` `char channel_name[21]` — **MUST contain a space `' '` after the name** (e.g. `"NETWARMAIN          \0"`) because `0x4080aa` scans with `while (*p != ' ') p++; *p = '\0';`!
  - `+0x15` `char admin_nick[21]` — **MUST contain a space `' '` after the nick** (e.g. `"WarAdmin            \0"`) for the same reason!

---

## 2. Chat Server (`chat.net-wars.com`, TCP Port `6667`)

Implemented via Microsoft `Chatsock.dll` (`_HrCreateChatSocketFactory@8`).
1. On TCP connect, `Chatsock.dll` sends `"MODE ISMIC\r\n"`.
2. If the server responds with anything **other than** `"YESMIC..."` (for example standard IRC `":chat.net-wars.com 421 * MODE :Unknown command\r\n"`), `Chatsock.dll` switches to **standard RFC 1459 IRC mode** (`0x5dda532c`).
3. Client sends `NICK <user>\r\n` and `USER <user> ...`. Server replies with `001` (`RPL_WELCOME`) + `376`/`422` (`RPL_ENDOFMOTD`).
4. `AdminSock` (`0x4015c7`) creates/joins `#<channel_name>` (`JOIN #<name>\r\n`) and checks channel members for `<admin_nick>` (`WarAdmin`). Returning `JOIN`, `353` (`RPL_NAMREPLY`, including `@WarAdmin`), `366` (`RPL_ENDOFNAMES`), and `352`/`315` (`WHO`) lets `AdminSock` succeed immediately.

---

## 3. Arena Lobby & Real-Time Gameplay (`TCP:1332` + `UDP:1331`)

### 3.1 Framing
- **Client → Server (TCP `1332` and UDP `1331`)**:
  - `0x00..0x03`: Magic `0x55555555` (`"UUUU"`)
  - `0x04`: `uint8_t opcode`
  - `0x05`: `uint8_t player_slot` (`session_id`, `0` before auth)
  - `0x06..0x07`: `uint16_t` reserved/extra
  - `0x08`: `uint8_t total_len` (when `< 0xff`, else `0`; includes the 4-byte `0x55555555` prefix)
  - `0x09..`: payload
  - *(Note: `Netwar.dll` writes `session_id` at `+0x06..+0x07` as `uint16_t` in `0x4284d4`, while `NetWarApp.exe`'s callback `0x406189` overwrites `pkt[5] = player_slot` and `pkt[8] = len`, and strips the first 4 bytes (`param_2 + 4`) before checking `pkt[0]`.)*
- **Server → Client (TCP `1332` and UDP `1331`)**:
  - **No `0x55555555` prefix**!
  - `0x00`: `uint8_t opcode`
  - `0x01`: `uint8_t sub_or_slot`
  - `0x02..0x03`: `uint16_t` reserved
  - `0x04`: `uint8_t total_len` (used by TCP stream reader `0x40114e` / `0x406015` when non-zero; defaults to `0x55` = 85 bytes if `0`)
  - `0x05..`: payload

### 3.2 Lobby & Matchmaking Packets (`NetWarApp.exe` TCP `1332`)

| Dir | Opcode | Size | Description |
|---|---:|---:|---|
| C→S | `0x4b` | `0x3b` (TCP) / `0x36` (DLL) | Authenticate to arena (`uid[32]` at `+0x12`, `pw[24]` at `+0x32` in `0x4069d7`; or DLL `0x427d18`) |
| S→C | `0x4c` | `0x3f` | Auth OK: `uint16_t session_id` at `+0x3d` (`NetWarApp` stores at `this+0xa8`) |
| C→S | `0x82` | `0x32` | Request arena list for `uint32_t mode` at `+0x0a` (`0x10`=Mayhem, `0x20`=DM, `0x40`=Team, `0x50`=Training) |
| S→C | `0x82` | `0x2a` | Arena list entry: `[1]=icon_id`, `[6..9]=int32 arena_id` (`<=0` triggers "Join any game"), `[10..41]=char name[32]` |
| S→C | `0x80` | `>=1` | End of arena list (unlocks lobby UI) |
| C→S | `0x8c` | `0x0e` | Request players in selected arena (`int32 arena_id` at `+0x0a`) |
| S→C | `0x81` | `0x2a` | Player list entry: `[6..9]=int32 player_id`, `[10..41]=char name[32]` |
| C→S | `0x6e` | `0x3e` | Join / Start game (`[10..13]=mode`, `[22..25]=arena_id`, `[26..29]=avatar_or_mode`) |
| S→C | `0x6e` | `0x3a` | Start game! (`[6..9]=tileset`, `[10..13]=mode`, `[14..17]=reserved`, `[18..21]=player_slot`, `[30..33]=team_flag`, `[34..37]=game_id`, `[38..41]=reserved`, `[42..49]=map1[8]`, `[50..57]=map2[8]`) |
| C→S | `0xb4` | `0x32` | Leave game / return to lobby (`[10..13]=player_slot`) |
| S→C | `0xb5` | `0x01+` | Lobby ping trigger (`NetWarApp` sends UDP `0x4a` ping) |
| S→C | `0xb6` | `0x2a` | Remove player `[6..9]` from lobby player list |

### 3.3 Real-Time Gameplay Packets (`Netwar.dll` TCP `1332` & UDP `1331`)

Note: Inside `NetWarApp.exe` callback `0x406015`, incoming `0x6e` (`'n'`) and `0xb8` are translated to `0xb4` (`-0x4c`) if received mid-match, and `0x48` (`'H'`) checks `*(int*)(pkt+6) == game_id` when `pkt[1] == 0`.

| Dir | Proto | Opcode | Size | Handler (`Netwar.dll`) | Description |
|---|---|---:|---:|---|---|
| C↔S | UDP | `0x4a` | `0x12` / `0x16` | `0x426c34` | Clock sync / RTT ping (`+6`=client_tick, `+10`=server_tick) |
| S→C | TCP | `0x4c` | `0x3f` | `0x426eac` | Standalone auth clearance (`+6`=status 0=OK, `+10`=obsolete, `+0x3d`=session_id) |
| S→C | TCP/UDP | `0x48` | `<=0x8a` | `0x416414` | Bulk player team/status array (`+10`=start_idx, `+11`=end_idx, `+12..`=team bytes per slot; `end_idx==0xff` can end match) |
| S→C | TCP/UDP | `0x49` | `>=6` | `0x4169a4` | Special game event (`pkt[5]`: `1`=flag, `2`=special trigger) |
| S→C | TCP/UDP | `0x4d` | `>=10` | `0x416a14` | Banner / force-exit message (`+6`=exit_code, `+10..`=ASCII message) |
| S→C | TCP | `0x6e` | `0x3a` | `0x416820` | Remote map/game change (`RemoteStartNewGame`) |
| C↔S | TCP | `0x69` | `0x36` | `0x4166a0` | In-game chat (`+1`=sender_slot, `+5`=target_0_all_or_slot_or_team+0x80, `+6..`=text`) |
| C↔S | TCP | `0x6c`/`0x6d` | `0x1e` | `0x416080` | Player roster entry (`+1`=slot, `+7`=team, `+10..29`=name[20]`; `0x6c` announces join) |
| C→S | TCP | `0x6d` | `0x22` | `0x407b09` | Client roster announcement sent by `NetWarApp` |
| S→C | TCP/UDP | `0x70` | `0x46` | `0x41655c` | Player rankings array (64 bytes at `+6`) |
| S→C | TCP/UDP | `0x71` | `0x86` | `0x416594` | Kill/death counts for 64 slots (`2 bytes` per slot at `+6`: `kills`, `deaths`) |
| C↔S | UDP | `0x38` | `0x24`+ | `0x427e34` | Player names sync (`pkt[1]`=count, `+4..`=32-byte names) |
| C↔S | UDP | `0x6b` | `6 + N*16` | `0x418d2c` / `0x418c98` | Batched entity/combat updates (`pkt[5]`=count `N`, followed by `N` 16-byte sub-events): |

#### `0x6b` Sub-Event Types (`16 bytes` each)
- **Type `0x01`** — Player state (layout **verified from a captured match**):
  - `+0`: `0x01`, `+1`: `slot`, `+2`: `health (0..100)`, `+3`: `0`, `+4..5`: `uint16_t tick16` (client frame counter, ~62.5/s)
  - `+6..7`: `uint16_t x` , `+8..9`: `uint16_t y` (wire units, **256 per map tile**, 128x128 tiles)
  - `+10`: `0`, `+11`: input bitmask (`1`=left `2`=up `4`=down `8`=right, `0x10` other), `+12`: heading byte (`0`=east, `0x40`=south, `0x80`=west, `0xC0`=north; 8-way, steps of `0x20`)
  - `+13`: unit type (`0x11` seen, `0x14` occasionally), `+14`: `0`, `+15`: `0x14` (flags)
- Type `0x04` is a **static object** (mine/drop): it is created with state `0x70` and no velocity, so ordinary bullets are *not* sent over the network. Remote shots are created locally from the shooter's state packets (input bit `0x10` primary, `0x20` secondary), and hits on a player are resolved by the victim's own client. Frag (`0x07`, `+10`=1) is `victim=+1`, `killer=+11`.
- **Type `0x04`** (`0x4242c8`) — Spawn projectile/mine:
  - `+0`: `0x04`, `+1`: `owner_slot`, `+6..7`: `uint16_t x_tile`, `+8..9`: `uint16_t y_tile`, `+10`: `ttl_sec`, `+11`: `proj_id`, `+12`: `dir`, `+13`: `kind`, `+14`: `flag`
- **Type `0x05`** (`0x425758`) — Destroy projectile / hit confirmation:
  - `+0`: `0x05`, `+10`: `active`, `+11`: `proj_id`, `+12`: `kind`, `+13`: `explode_fx`, `+14`: `rn`, `+15`: `tm`
- **Type `0x06`** (`0x419270`) — Force exit (`+10`: `0`=exit)
- **Type `0x07`** (`0x419020` / `0x419150`) — Game event (`+10`: `1`=frag (`+1`=victim_slot, `+11`=killer_slot), `2`="STUFF DROP IN 2 MINUTES")


## Death sequence (captured)
When a client dies it sends one **reliable TCP `0x6B`** (not UDP) with three sub-events:
1. type `0x01` state with health `0`, state byte (`+13`) `0x01`, flags `0x94`;
2. type `0x07` frag: `07 <victim> 00 00 00 00 <x16> <y16> 01 <killer> ...`;
3. type `0x04` drop object at the death position.
The client respawns about 6 s later (health `0x64`, state `0x11`). Damage taken is visible as health steps of 12 in later state packets; flags bit `0x80` is set for a few seconds after being hit.

## Pickup kinds (from `FUN_004250c8` in Netwar.dll)
A type-`0x04` object (state `0x70`) with `+12` = kind is a pickup when kind < 0x20 or > 0x7F; kinds 0x20..0x7F are mines. Pickups are collected locally by the driving client.

| kind | effect |
|---|---|
| 1 | hull health +50 (capped at 100) — the drop left by a dead player/bot |
| 2 | shield/armor +25 |
| 4 / 5 | ammo pool +100 / +200 |
| 6, 7, 8 | other ammo pools +200 each |
| 0x12, 0x15, 0x18 | vehicle/weapon swap (contested: the client sends a claim with `rn`/`tm` at `+14/+15`) |
| 0x81 / 0x82 | timed power-up (3600 ticks, flag bit `0x04` / `0x08`) |
| 0x83 | timed power-up (2700 ticks, flag bit `0x10`) |

Collecting or shooting a pickup creates a type-`0x05` destroy: `05 .. <owner@+10> <id@+11> <state=0x70@+12> <fx@+13> <rn@+14> <tm@+15>`.
Pickup items time out by themselves (`ttl_sec` at `+10`).
