# Map format (`Tiles/*.map`) — decoded from Netwar.dll

```
int32 width, int32 height                 (128 x 128 in every shipped map)
width*height cells, uint32 little-endian:
    low 16 bits   tile graphic index
    high 16 bits  attributes
        bits 0-3  terrain type A
        bits 4-7  terrain type B
        bits 8-10 split shape (0 = whole tile is A; 1..7 = half/diagonal splits between A and B)
```

`FUN_00425dd0` (terrain lookup) maps a world pixel to a terrain type 0..15. Movement code
(`FUN_00425994`, `FUN_00425bb0`, `FUN_00425c54`) then reads a 16-entry `int` table per unit class
(pointer stored at entity `+0x124`); a negative entry means the terrain is **blocked**.
World coordinates are pixel × 256; `0x6B` wire x/y are world >> 6.

| Unit class (`mapdata.TERRAIN_BLOCKED`) | DLL table VA | Blocked terrain |
|---|---|---|
| `ground` (default, most land units) | `0x4826b0` | 0, 1, 7, 8 |
| `amphibious` | `0x4826d0` | 0, 8, 9 |
| `hover` | `0x482690` | 0, 1, 6–9, 15 |
| `air_low` | `0x4826f0` | 0, 1, 8–12, 15 |
| `slow` | `0x482710` | 0–4, 7–9, 15 |

## Verified by capture
- 256 wire units per tile: all 120 sampled player positions on `city_dc` land on walkable ground tiles (0/120 at 128 units, 62/120 at 512).

## Still unverified
- Playable bounds (`DAT_0067dd10` etc.): the outer ring is terrain 6, which is walkable for `ground`.
- Which table each unit type uses (only the default set was mapped).

Validate with `python3 server/decode_trace.py trace.jsonl --map city_v1` after a capture.
