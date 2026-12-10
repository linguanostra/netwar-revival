"""Bot movement (Phase 1 'lite'): navmap-aware roaming using the packet layout seen in real traces.

Real client type-1 player_state sub-event (verified from a captured match, 16 bytes):
    +0 0x01  +1 slot  +2 health  +3 0  +4..5 tick16 (~62.5/s frame counter)
    +6..7 x  +8..9 y  (wire units, 256 per tile)
    +10 0    +11 input bitmask (1=left 2=up 4=down 8=right, 0x10 = other)
    +12 heading byte (0=east, 0x40=south, 0x80=west, 0xC0=north; 8-way in practice)
    +13 unit type / state (0x11 normal, 0x14 seen)  +14 0 (4 with secondary fire)  +15 0x14
    input bit 0x10 = primary fire, 0x20 = secondary fire (human captures).
"""

from __future__ import annotations

import math
import random
import struct
import time
from dataclasses import dataclass, field

from mapdata import NavGrid, WIRE_UNITS_PER_TILE, tile_to_wire_center, wire_to_tile

SPEED_WIRE_PER_SEC = 300.0   # human median ~340, max ~530 in the first capture
TICK_HZ = 62.5               # client tick16 rate
DEFAULT_UNIT_TYPE = 0x11
STATE_FLAGS = 0x14

# heading octant (0 = east, clockwise, y down) -> input bitmask
_OCTANT_INPUT = [0x8, 0xC, 0x4, 0x5, 0x1, 0x3, 0x2, 0xA]


def heading_octant(dx: float, dy: float) -> int:
    ang = math.atan2(dy, dx)  # y down, so positive = clockwise from east
    return int(round(ang / (math.pi / 4))) % 8


STATE_DEAD = 0x01        # +13 value a client sends while dead (captured: health 0, state 1)
FLAGS_DEAD = 0x94        # +15 captured on death and while recently hit (0x80 = damaged/special)


def pack_player_state(slot: int, health: int, tick16: int, x: int, y: int,
                      input_bits: int, heading: int, unit_type: int = DEFAULT_UNIT_TYPE,
                      flags: int = STATE_FLAGS) -> bytes:
    return struct.pack(
        "<BBBBHHHBBBBBBB",
        1, slot, health, 0, tick16 & 0xFFFF, x & 0xFFFF, y & 0xFFFF,
        0, input_bits & 0xFF, heading & 0xFF, unit_type & 0xFF, 0, flags & 0xFF, 0,
    )[:16]


# ---- combat tuning (estimates: the original weapon tables are not fully decoded yet) ----
FIRE_PRIMARY, FIRE_SECONDARY = 0x10, 0x20
GUN_RANGE = 1800          # wire units (~7 tiles)
HIT_RADIUS = 200          # wire units (~0.8 tile) around a bot centre
DAMAGE_PRIMARY = 12  # matches the 12-point steps seen when bot bullets hit a human
DAMAGE_SECONDARY = 25
# Human clients only report state ~2-4 times a second, so a held fire button is converted into
# shots using the time since the previous packet (a fresh press counts as exactly one shot).
FIRE_RATE = {FIRE_PRIMARY: 4.0, FIRE_SECONDARY: 1.5}   # shots/second while held (estimate)
HOLD_GAP = 0.8                                         # packets further apart than this = new press
VIEW_RANGE_TILES = 14
RESPAWN_DELAY = 5.0
CORPSE_TIME = 1.2

SKILLS = {
    #            react  align_tol(wire) burst_on burst_off speed_mul
    "rookie":  (0.80, 230, 0.30, 0.90, 0.80),
    "regular": (0.45, 150, 0.50, 0.50, 0.95),
    "veteran": (0.25, 90, 0.80, 0.25, 1.10),
    "dummy":   (99.0, 0, 0.0, 99.0, 0.50),   # Training: slow moving target that never shoots
}
SKILL_ORDER = ["rookie", "regular", "veteran", "regular"]

_OCT_VEC = [(math.cos(k * math.pi / 4), math.sin(k * math.pi / 4)) for k in range(8)]


@dataclass
class Drop:
    owner: int
    drop_id: int
    x: float
    y: float
    kind: int
    expires: float


@dataclass
class HumanView:
    slot: int
    x: float
    y: float
    health: int = 100
    heading: int = 0
    last_seen: float = 0.0
    team: int = 0


@dataclass
class BotUnit:
    slot: int
    name: str
    team: int
    x: float
    y: float
    skill: str = "regular"
    health: int = 100
    path: list[tuple[int, int]] = field(default_factory=list)
    heading: int = 0
    input_bits: int = 0
    pause: float = 0.0
    kills: int = 0
    deaths: int = 0
    alive: bool = True
    died_at: float = 0.0
    target: int | None = None
    fire_carry: float = 0.0
    react_until: float = 0.0
    repath_at: float = 0.0
    burst_until: float = 0.0
    rest_until: float = 0.0
    mode: str = "roam"


class ArenaBots:
    """All bots of one arena. Deterministic with a seeded RNG and injected clock (for tests)."""

    def __init__(self, profiles, nav: NavGrid | None, anchor: tuple[int, int] | None,
                 rng: random.Random | None = None, skill: str = "mixed", clock=time.monotonic,
                 mode: str = "ffa") -> None:
        """mode: "ffa" (Mayhem/Deathmatch), "team" (Team Battle) or "training" (passive targets)."""
        self.mode = mode
        self.nav = nav
        self.rng = rng or random.Random()
        self.clock = clock
        self._area: list[tuple[int, int]] = nav.main_component_tiles() if nav else []
        self.humans: dict[int, HumanView] = {}
        self._last_shot: dict[tuple[int, int], tuple[float, float]] = {}
        self.pending_frags: list[tuple[int, int]] = []  # (victim_slot, killer_slot)
        self.drops: dict[tuple[int, int], Drop] = {}    # (owner slot, id) -> pickup lying on the map
        self.pending_destroys: list[bytes] = []         # type-5 events for pickups bots collected
        ax, ay = anchor if anchor else (16384, 16384)
        self.bots: list[BotUnit] = []
        for idx, (slot, name, team, *_) in enumerate(profiles):
            x, y = self._spawn_near(ax, ay)
            sk = SKILL_ORDER[idx % len(SKILL_ORDER)] if skill == "mixed" else skill
            if mode == "training":
                sk = "dummy"
            self.bots.append(BotUnit(slot, name, team, x, y, skill=sk))

    # ---------- spawning ----------
    def _spawn_near(self, ax: int, ay: int, lo: int = 6, hi: int = 18) -> tuple[float, float]:
        if self._area:
            atx, aty = wire_to_tile(ax, ay)
            near = [t for t in self._area if lo <= max(abs(t[0] - atx), abs(t[1] - aty)) <= hi]
            tx, ty = self.rng.choice(near or self._area)
            return tuple(float(v) for v in tile_to_wire_center(tx, ty))
        return float(ax + self.rng.randint(-3000, 3000)), float(ay + self.rng.randint(-3000, 3000))

    def _respawn(self, b: BotUnit) -> None:
        hv = [h for h in self.humans.values()]
        ax, ay = (hv[0].x, hv[0].y) if hv else (b.x, b.y)
        b.x, b.y = self._spawn_near(int(ax), int(ay), 10, 26)
        b.health, b.alive, b.path, b.target, b.mode = 100, True, [], None, "roam"

    # ---------- human input -> damage ----------
    def update_human(self, slot: int, x: int, y: int, health: int, heading: int, input_bits: int,
                     team: int = 0) -> None:
        now = self.clock()
        self.humans[slot] = HumanView(slot, float(x), float(y), health, heading, now, team)
        for kind, dmg in ((FIRE_PRIMARY, DAMAGE_PRIMARY), (FIRE_SECONDARY, DAMAGE_SECONDARY)):
            key = (slot, kind)
            if not (input_bits & kind) or health <= 0:
                self._last_shot.pop(key, None)
                continue
            prev = self._last_shot.get(key)
            if prev is None or now - prev[0] > HOLD_GAP:
                shots, carry = 1.0, 0.0
            else:
                shots, carry = (now - prev[0]) * FIRE_RATE[kind] + prev[1], 0.0
            whole = int(shots)
            self._last_shot[key] = (now, shots - whole)
            if whole:
                self._shoot(slot, x, y, heading, dmg * whole)

    def _shoot(self, shooter: int, x: float, y: float, heading: int, damage: int,
               shooter_team: int | None = None) -> None:
        """Ray along the shooter's heading; hits the first living bot within HIT_RADIUS of the line.

        Bot shooters (shooter_team given) never hit themselves, nor teammates in team mode.
        Humans can hit any bot (friendly fire is on, like the original's "YOU KILLED A TEAMMATE").
        """
        ang = (heading & 0xFF) * 2 * math.pi / 256
        ux, uy = math.cos(ang), math.sin(ang)
        best, best_along = None, 1e9
        for b in self.bots:
            if not b.alive or b.slot == shooter:
                continue
            if shooter_team is not None and self.mode == "team" and b.team == shooter_team:
                continue
            dx, dy = b.x - x, b.y - y
            along = dx * ux + dy * uy
            perp = abs(dx * uy - dy * ux)
            if 0 < along <= GUN_RANGE and perp <= HIT_RADIUS and along < best_along:
                best, best_along = b, along
        if best is not None:
            self.damage_bot(best, damage, shooter)

    def damage_bot(self, b: BotUnit, amount: int, killer_slot: int) -> None:
        b.health = max(0, b.health - amount)
        if b.target is None:
            b.target = killer_slot  # retaliate against whoever hurt us
            b.react_until = self.clock() + SKILLS[b.skill][0] * 0.5
        if b.health == 0 and b.alive:
            b.alive, b.died_at, b.deaths, b.input_bits, b.path = False, self.clock(), b.deaths + 1, 0, []
            self.pending_frags.append((b.slot, killer_slot))
            for k in self.bots:
                if k.slot == killer_slot and k is not b:
                    k.kills += 1

    # ---------- perception helpers ----------
    def _los(self, ax: float, ay: float, bx: float, by: float) -> bool:
        if not self.nav:
            return True
        x0, y0 = wire_to_tile(int(ax), int(ay))
        x1, y1 = wire_to_tile(int(bx), int(by))
        n = max(abs(x1 - x0), abs(y1 - y0), 1)
        for i in range(n + 1):
            tx = round(x0 + (x1 - x0) * i / n)
            ty = round(y0 + (y1 - y0) * i / n)
            if not self.nav.is_walkable(tx, ty):
                return False
        return True

    def _is_enemy(self, b: BotUnit, team: int) -> bool:
        if self.mode == "team":
            return team == 0 or team != b.team
        return True

    def _nearest_visible_enemy(self, b: BotUnit) -> HumanView | None:
        """Closest enemy (human or other bot) in view range and line of sight."""
        if self.mode == "training":
            return None
        now = self.clock()
        cands = [h for h in self.humans.values() if h.health > 0 and now - h.last_seen <= 3.0
                 and self._is_enemy(b, h.team)]
        cands += [HumanView(o.slot, o.x, o.y, o.health, o.heading, now, o.team)
                  for o in self.bots if o is not b and o.alive and self._is_enemy(b, o.team)]
        best, bd = None, 1e18
        for h in cands:
            d = math.hypot(h.x - b.x, h.y - b.y)
            if d <= VIEW_RANGE_TILES * WIRE_UNITS_PER_TILE and d < bd and (
                    d < 3 * WIRE_UNITS_PER_TILE or self._los(b.x, b.y, h.x, h.y)):
                best, bd = h, d
        return best

    # ---------- movement ----------
    def _walkable_at(self, x: float, y: float) -> bool:
        return self.nav is None or self.nav.is_walkable(*wire_to_tile(int(x), int(y)))

    def _nudge(self, b: BotUnit, vx: float, vy: float, dist: float) -> bool:
        """Move up to dist along (vx,vy) if the destination tile is walkable (sliding on axes)."""
        for dx, dy in ((vx, vy), (vx, 0.0), (0.0, vy)):
            nx, ny = b.x + dx * dist, b.y + dy * dist
            if (dx or dy) and self._walkable_at(nx, ny):
                b.x, b.y = nx, ny
                return True
        return False

    def _new_goal(self, b: BotUnit, goal_tile: tuple[int, int] | None = None) -> None:
        if not self._area or not self.nav:
            return
        start = wire_to_tile(int(b.x), int(b.y))
        if goal_tile is not None:
            path = self.nav.find_path(start, goal_tile)
            b.path = path[1:] if path and len(path) > 1 else []
            return
        cx, cy = start
        near = [t for t in self._area if 4 <= max(abs(t[0] - cx), abs(t[1] - cy)) <= 24]
        for _ in range(5):
            path = self.nav.find_path(start, self.rng.choice(near or self._area))
            if path and len(path) > 1:
                b.path = path[1:]
                return
        b.path = []

    def _follow_path(self, b: BotUnit, dt: float) -> bool:
        speed = SPEED_WIRE_PER_SEC * SKILLS[b.skill][4]
        remaining, moved = speed * dt, False
        while remaining > 0 and b.path:
            tx, ty = tile_to_wire_center(*b.path[0])
            dx, dy = tx - b.x, ty - b.y
            dist = math.hypot(dx, dy)
            if dist < 1e-6:
                b.path.pop(0)
                continue
            octant = heading_octant(dx, dy)
            b.heading, b.input_bits = octant * 32, _OCTANT_INPUT[octant]
            moved = True
            if dist <= remaining:
                b.x, b.y = float(tx), float(ty)
                remaining -= dist
                b.path.pop(0)
            else:
                b.x += dx / dist * remaining
                b.y += dy / dist * remaining
                remaining = 0
        return moved

    # ---------- behaviour ----------
    def step(self, dt: float) -> None:
        now = self.clock()
        for key in [k for k, d in self.drops.items() if d.expires <= now]:
            del self.drops[key]
        for b in self.bots:
            if not b.alive:
                b.input_bits = 0
                if now - b.died_at >= RESPAWN_DELAY:
                    self._respawn(b)
                continue
            react, tol, burst_on, burst_off, _ = SKILLS[b.skill]
            tgt = self._nearest_visible_enemy(b)
            if tgt is not None and b.target != tgt.slot:
                b.target, b.react_until = tgt.slot, now + react
            if tgt is None:
                if b.target is not None and b.target not in self.humans and not any(
                        o.slot == b.target for o in self.bots):
                    b.target = None
                b.mode = "roam"
            elif now < b.react_until:
                b.mode = "roam"
            elif b.health < 30:
                b.mode = "retreat"
            else:
                b.mode = "engage"

            b.input_bits = 0
            pack = self._nearest_drop(b, SCAVENGE_RANGE_TILES) if b.health < 70 else None
            if pack is not None and (tgt is None or b.health < 30):
                b.mode = "scavenge"
                self._scavenge(b, pack, dt, now)
                continue
            if b.mode == "engage":
                self._engage(b, tgt, dt, now, tol, burst_on, burst_off)
            elif b.mode == "retreat" and tgt is not None:
                away_x, away_y = b.x - tgt.x, b.y - tgt.y
                n = math.hypot(away_x, away_y) or 1.0
                octant = heading_octant(away_x, away_y)
                if self._nudge(b, away_x / n, away_y / n, SPEED_WIRE_PER_SEC * dt):
                    b.heading, b.input_bits = octant * 32, _OCTANT_INPUT[octant]
            else:
                self._roam(b, dt)
            self._bot_fire_damage(b, dt)

    def _bot_fire_damage(self, b: BotUnit, dt: float) -> None:
        """Humans' clients simulate a bot's bullets themselves; bot-vs-bot hits are decided here."""
        if not (b.input_bits & FIRE_PRIMARY):
            b.fire_carry = 0.0
            return
        b.fire_carry += dt * FIRE_RATE[FIRE_PRIMARY]
        whole = int(b.fire_carry)
        if whole:
            b.fire_carry -= whole
            self._shoot(b.slot, b.x, b.y, b.heading, DAMAGE_PRIMARY * whole, shooter_team=b.team)

    def _roam(self, b: BotUnit, dt: float) -> None:
        if b.pause > 0:
            b.pause -= dt
            return
        if self.mode == "team" and self._follow_ally(b, dt):
            return
        if not b.path:
            self._new_goal(b)
            if not b.path:
                b.pause = 0.5
                return
        self._follow_path(b, dt)
        if not b.path:
            b.pause = self.rng.uniform(0.3, 2.0)  # linger like a human

    def _follow_ally(self, b: BotUnit, dt: float) -> bool:
        """Team mode: stay with the nearest teammate human instead of wandering off."""
        now = self.clock()
        allies = [h for h in self.humans.values() if h.team == b.team and h.health > 0 and now - h.last_seen <= 3.0]
        if not allies:
            return False
        a = min(allies, key=lambda h: math.hypot(h.x - b.x, h.y - b.y))
        if math.hypot(a.x - b.x, a.y - b.y) <= ALLY_LEASH_TILES * WIRE_UNITS_PER_TILE:
            return False
        if now >= b.repath_at or not b.path:
            self._new_goal(b, wire_to_tile(int(a.x), int(a.y)))
            b.repath_at = now + 1.5
        if b.path:
            self._follow_path(b, dt)
            return True
        return False

    def _engage(self, b: BotUnit, tgt: HumanView, dt: float, now: float, tol: int,
                burst_on: float, burst_off: float) -> None:
        dx, dy = tgt.x - b.x, tgt.y - b.y
        dist = math.hypot(dx, dy)
        # find the 8-way heading that best lines the target up
        best_o, best_perp, best_along = None, 1e18, 0.0
        for o, (ux, uy) in enumerate(_OCT_VEC):
            along = dx * ux + dy * uy
            perp = abs(dx * uy - dy * ux)
            if along > 0 and perp < best_perp:
                best_o, best_perp, best_along = o, perp, along
        in_range = dist <= GUN_RANGE * 0.9
        if best_o is not None and best_perp <= tol and in_range:
            # lined up: stop, face, and shoot in bursts
            b.heading = best_o * 32
            if now >= b.rest_until:
                if b.burst_until == 0.0 or now >= b.burst_until:
                    b.burst_until = now + burst_on
                if now < b.burst_until:
                    b.input_bits = FIRE_PRIMARY
                else:
                    b.burst_until = 0.0
                    b.rest_until = now + burst_off
            return
        b.burst_until = 0.0
        if in_range and best_o is not None and self._los(b.x, b.y, tgt.x, tgt.y):
            # sidestep perpendicular to the chosen firing line to line up the shot
            ux, uy = _OCT_VEC[best_o]
            cross = dx * uy - dy * ux
            sx, sy = (uy, -ux) if cross > 0 else (-uy, ux)
            if self._nudge(b, sx, sy, SPEED_WIRE_PER_SEC * dt):
                o = heading_octant(sx, sy)
                b.heading, b.input_bits = o * 32, _OCTANT_INPUT[o]
                return
        # close the distance along a navmap path
        if now >= b.repath_at or not b.path:
            self._new_goal(b, wire_to_tile(int(tgt.x), int(tgt.y)))
            b.repath_at = now + 0.8
        if b.path:
            self._follow_path(b, dt)
        elif not self.nav:
            octant = heading_octant(dx, dy)
            if self._nudge(b, dx / (dist or 1), dy / (dist or 1), SPEED_WIRE_PER_SEC * dt):
                b.heading, b.input_bits = octant * 32, _OCTANT_INPUT[octant]

    # ---------- output ----------
    def sub_events(self, tick16: int) -> list[bytes]:
        out = []
        now = self.clock()
        for b in self.bots:
            if not b.alive and now - b.died_at > CORPSE_TIME:
                continue  # fully gone until respawn
            if b.alive:
                out.append(pack_player_state(b.slot, b.health, tick16, int(b.x), int(b.y), b.input_bits, b.heading))
            else:  # dying: exactly what a human client sends when it dies
                out.append(pack_player_state(b.slot, 0, tick16, int(b.x), int(b.y), 0, b.heading,
                                             STATE_DEAD, FLAGS_DEAD))
        return out

    def take_death_events(self) -> list[bytes]:
        """Frag events plus the pickup each dead bot leaves behind, in the order a human client sends them."""
        out = []
        for v, k in self.pending_frags:
            b = self._bot(v)
            out.append(pack_frag_event(v, k, int(b.x), int(b.y)))
            if DROP_ON_DEATH:
                self._drop_seq = (getattr(self, "_drop_seq", 0) % 120) + 1
                did = 0x80 + self._drop_seq
                out.append(pack_drop_event(v, int(b.x), int(b.y), did))
                self.drops[(v, did)] = Drop(v, did, b.x, b.y, DROP_KIND, self.clock() + DROP_TTL_SEC)
        self.pending_frags.clear()
        return out

    def take_frag_events(self) -> list[bytes]:
        evs = [pack_frag_event(v, k, int(self._bot(v).x), int(self._bot(v).y)) for v, k in self.pending_frags]
        self.pending_frags.clear()
        return evs

    def remove_drop(self, owner: int, drop_id: int) -> None:
        """A client reported (type-5) that a pickup is gone (collected or shot)."""
        self.drops.pop((owner, drop_id), None)

    def take_pickup_events(self) -> list[bytes]:
        out, self.pending_destroys = self.pending_destroys, []
        return out

    def _nearest_drop(self, b: BotUnit, max_tiles: float) -> Drop | None:
        best, bd = None, max_tiles * WIRE_UNITS_PER_TILE
        for d in self.drops.values():
            dist = math.hypot(d.x - b.x, d.y - b.y)
            if dist < bd:
                best, bd = d, dist
        return best

    def _scavenge(self, b: BotUnit, d: Drop, dt: float, now: float) -> None:
        """Walk to a health pickup and collect it (+50 hull, like the client's kind-1 handler)."""
        if math.hypot(d.x - b.x, d.y - b.y) <= PICKUP_RADIUS:
            b.health = min(100, b.health + HEALTH_PACK_AMOUNT)
            self.drops.pop((d.owner, d.drop_id), None)
            self.pending_destroys.append(pack_destroy_event(d.owner, d.drop_id))
            b.path, b.mode = [], "roam"
            return
        if now >= b.repath_at or not b.path:
            self._new_goal(b, wire_to_tile(int(d.x), int(d.y)))
            b.repath_at = now + 1.0
        if b.path:
            self._follow_path(b, dt)
        elif not self._nudge(b, *self._unit(d.x - b.x, d.y - b.y), SPEED_WIRE_PER_SEC * dt):
            pass

    @staticmethod
    def _unit(dx: float, dy: float) -> tuple[float, float]:
        n = math.hypot(dx, dy) or 1.0
        return dx / n, dy / n

    def _bot(self, slot: int) -> BotUnit:
        return next(b for b in self.bots if b.slot == slot)

    def kill_counts(self) -> dict[int, tuple[int, int]]:
        return {b.slot: (b.kills, b.deaths) for b in self.bots}


DROP_ON_DEATH = True
HEALTH_PACK_AMOUNT = 50   # client kind-1 pickup handler (FUN_004250c8): hull += 0x32, capped at 100
PICKUP_RADIUS = 220
SCAVENGE_RANGE_TILES = 14
ALLY_LEASH_TILES = 8
DROP_TTL_SEC = 30
DROP_KIND = 0x01     # captured death drop of a human client
DROP_VALUE = 0x64


def pack_drop_event(owner: int, x: int, y: int, drop_id: int, ttl: int = DROP_TTL_SEC,
                    kind: int = DROP_KIND, value: int = DROP_VALUE, flag: int = 1) -> bytes:
    """Type-4 pickup/object spawned at a death position (layout from a real client's death packet):
    04 <owner> 00 00 00 00 <x16> <y16> <ttl_sec> <id> <kind> <value> <flag> 00
    """
    ev = bytearray(16)
    ev[0], ev[1] = 4, owner & 0xFF
    struct.pack_into("<HH", ev, 6, x & 0xFFFF, y & 0xFFFF)
    ev[10], ev[11], ev[12], ev[13], ev[14] = ttl & 0xFF, drop_id & 0xFF, kind & 0xFF, value & 0xFF, flag & 0xFF
    return bytes(ev)


def pack_destroy_event(owner: int, drop_id: int, state: int = 0x70, fx: int = 0) -> bytes:
    """Type-5 destroy/collected: 05 .. <owner@+10> <id@+11> <state@+12> <fx@+13> <rn@+14> <tm@+15> (FUN_00425758)."""
    ev = bytearray(16)
    ev[0], ev[10], ev[11], ev[12], ev[13] = 5, owner & 0xFF, drop_id & 0xFF, state & 0xFF, fx & 0xFF
    return bytes(ev)


def pack_frag_event(victim: int, killer: int, x: int = 0, y: int = 0) -> bytes:
    """Type-7 game event, +10 == 1: frag (victim at +1, killer at +11, victim position at +6/+8).

    Layout matches the event a real client sent when a bot killed it:
    07 01 00 00 00 00 <x16> <y16> 01 <killer> 00 00 00 00
    """
    ev = bytearray(16)
    ev[0], ev[1], ev[10], ev[11] = 7, victim & 0xFF, 1, killer & 0xFF
    struct.pack_into("<HH", ev, 6, x & 0xFFFF, y & 0xFFFF)
    return bytes(ev)
