"""Phase 0 tests: map decoding/pathing, tracing, 0x6B parsing, per-arena bots."""

from __future__ import annotations

import json
import os
import struct
import tempfile
import unittest

import math
import random

from arena_server import BOT_PROFILES, MAX_BOTS, ArenaServer, ClientSession
from bots import ArenaBots, heading_octant, pack_player_state
from mapdata import NavGrid, TileMap, discover_tiles_dir, find_map_file, wire_to_tile
from protocol import pack_entity_batch
from tracing import PacketTracer, decode_player_state, parse_sub_events


def synthetic_map(path: str, blocked_col: int | None = 10) -> None:
    """128x128 map: terrain 4 (walkable) everywhere, a wall of terrain 7 at column blocked_col with a gap."""
    cells = bytearray()
    for y in range(128):
        for x in range(128):
            attr = 0x44
            if blocked_col is not None and x == blocked_col and y != 100:
                attr = 0x77
            cells += struct.pack("<HH", 1, attr)
    with open(path, "wb") as f:
        f.write(struct.pack("<ii", 128, 128) + bytes(cells))


class MapTests(unittest.TestCase):
    def test_load_and_path_around_wall(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "Synth.map")
            synthetic_map(p)
            self.assertEqual(find_map_file(d, "synth"), p)
            grid = NavGrid.build(TileMap.load(p), "ground")
            self.assertFalse(grid.is_walkable(10, 5))
            self.assertTrue(grid.is_walkable(10, 100))
            path = grid.find_path((5, 5), (20, 5))
            self.assertIsNotNone(path)
            self.assertTrue(all(grid.is_walkable(*t) for t in path))
            self.assertTrue(any(t == (10, 100) for t in path), "must route through the gap")

    def test_unreachable(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "Walled.map")
            synthetic_map(p)
            # close the gap
            with open(p, "rb") as f:
                data = bytearray(f.read())
            off = 8 + (100 * 128 + 10) * 4 + 2
            data[off : off + 2] = struct.pack("<H", 0x77)
            with open(p, "wb") as f:
                f.write(data)
            grid = NavGrid.build(TileMap.load(p), "ground")
            self.assertIsNone(grid.find_path((5, 5), (20, 5)))

    def test_bad_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.map")
            with open(p, "wb") as f:
                f.write(b"\x01\x00\x00\x00")
            with self.assertRaises((ValueError, struct.error)):
                TileMap.load(p)

    @unittest.skipUnless(discover_tiles_dir(), "game files not installed")
    def test_real_arena_maps_have_playable_area(self):
        """Phase 0 gate: every arena's map decodes and has a large connected ground region."""
        td = discover_tiles_dir()
        for name in ("city_v1", "city_dc", "city_v2", "city_v3", "city_tnc"):
            grid = NavGrid.build(TileMap.load(find_map_file(td, name)), "ground")
            self.assertGreater(len(grid.main_component_tiles()), 1000, name)


class TraceTests(unittest.TestCase):
    def test_tracer_roundtrip_and_subevents(self):
        ev = struct.pack("<BBBBHHHBBBBBBB", 1, 3, 100, 0, 777, 1800, 1900, 8, 9, 10, 11, 12, 13, 0x81)[:16]
        batch = pack_entity_batch([ev, ev])
        client_frame = b"\x55\x55\x55\x55" + batch[0:0] + batch  # 4-byte magic + body
        self.assertEqual(len(parse_sub_events(batch, 0)), 2)
        st = decode_player_state(ev)
        self.assertEqual((st["slot"], st["x"], st["y"], st["tick16"]), (3, 1800, 1900, 777))
        self.assertEqual(wire_to_tile(st["x"], st["y"]), (7, 7))
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "t.jsonl")
            t = PacketTracer(path)
            t.write("rx", "udp", 3, client_frame)
            t.close()
            with open(path) as f:
                rec = json.loads(f.read())
            self.assertEqual(bytes.fromhex(rec["hex"]), client_frame)
            self.assertEqual((rec["dir"], rec["proto"], rec["sid"]), ("rx", "udp", 3))


class BotMovementTests(unittest.TestCase):
    def test_octants_match_captured_input_bits(self):
        # captured: heading byte 0x40(south)->input 4, 0x80(west)->1, 0xC0(north)->2, 0x00(east)->8
        from bots import _OCTANT_INPUT
        self.assertEqual(_OCTANT_INPUT[heading_octant(0, 1)], 4)
        self.assertEqual(_OCTANT_INPUT[heading_octant(-1, 0)], 1)
        self.assertEqual(_OCTANT_INPUT[heading_octant(0, -1)], 2)
        self.assertEqual(_OCTANT_INPUT[heading_octant(1, 0)], 8)
        self.assertEqual(heading_octant(0, 1) * 32, 0x40)

    def test_state_roundtrip_matches_real_layout(self):
        ev = pack_player_state(60, 100, 4242, 11280, 21132, 4, 0x40)
        self.assertEqual(len(ev), 16)
        st = decode_player_state(ev)
        self.assertEqual((st["x"], st["y"], st["tick16"]), (11280, 21132, 4242))
        self.assertEqual((ev[11], ev[12], ev[13], ev[15]), (4, 0x40, 0x11, 0x14))

    def test_bots_walk_only_on_walkable_tiles(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "S.map")
            synthetic_map(p)
            nav = NavGrid.build(TileMap.load(p), "ground")
            world = ArenaBots(BOT_PROFILES[:4], nav, (64 * 256, 64 * 256), random.Random(3))
            moved = False
            for _ in range(600):
                world.step(0.1)
                for b in world.bots:
                    self.assertTrue(nav.is_walkable(*wire_to_tile(int(b.x), int(b.y))))
                moved = moved or any(b.input_bits for b in world.bots)
            self.assertTrue(moved)


class FakeClock:
    def __init__(self): self.t = 100.0
    def __call__(self): return self.t


def open_world(n=1, skill="veteran"):
    clk = FakeClock()
    world = ArenaBots(BOT_PROFILES[:n], None, (10000, 10000), random.Random(5), skill=skill, clock=clk)
    return world, clk


class CombatTests(unittest.TestCase):
    def test_human_fire_along_heading_damages_bot(self):
        world, clk = open_world()
        b = world.bots[0]
        b.x, b.y = 10000.0 + 800, 10000.0          # 800 units east of the human
        world.update_human(1, 10000, 10000, 100, 0x00, 0x10)   # heading east, primary fire
        self.assertEqual(b.health, 100 - 12)

    def test_miss_when_not_aligned_or_out_of_range(self):
        world, clk = open_world()
        b = world.bots[0]
        b.x, b.y = 10000.0 + 800, 10000.0 + 600     # off the firing line
        world.update_human(1, 10000, 10000, 100, 0x00, 0x10)
        self.assertEqual(b.health, 100)
        b.x, b.y = 10000.0 + 5000, 10000.0          # too far
        clk.t += 1
        world.update_human(1, 10000, 10000, 100, 0x00, 0x10)
        self.assertEqual(b.health, 100)

    def test_fire_rate_limited(self):
        world, clk = open_world()
        b = world.bots[0]
        b.x, b.y = 10800.0, 10000.0
        for _ in range(5):
            world.update_human(1, 10000, 10000, 100, 0x00, 0x10)   # same instant: one shot only
        self.assertEqual(b.health, 88)

    def test_held_fire_scales_with_elapsed_time(self):
        world, clk = open_world()
        b = world.bots[0]
        b.x, b.y = 10800.0, 10000.0
        world.update_human(1, 10000, 10000, 100, 0x00, 0x10)       # press: 1 shot (12)
        clk.t += 0.5
        world.update_human(1, 10000, 10000, 100, 0x00, 0x10)       # held 0.5 s at 4/s: 2 more shots
        self.assertEqual(b.health, 100 - 36)

    def test_death_frag_and_respawn(self):
        world, clk = open_world()
        b = world.bots[0]
        b.x, b.y = 10800.0, 10000.0
        for _ in range(20):
            clk.t += 0.3
            world.update_human(1, 10000, 10000, 100, 0x00, 0x10)
            if not b.alive:
                break
        self.assertFalse(b.alive)
        frags = world.take_frag_events()
        self.assertEqual(len(frags), 1)
        self.assertEqual((frags[0][0], frags[0][1], frags[0][10], frags[0][11]), (7, b.slot, 1, 1))
        self.assertEqual(struct.unpack_from("<HH", frags[0], 6), (int(b.x), int(b.y)))
        self.assertEqual(b.deaths, 1)
        # corpse state still sent briefly (health 0), then it disappears, then respawns at full health
        corpse = world.sub_events(0)[0]
        self.assertEqual((corpse[2], corpse[13], corpse[15]), (0, 1, 0x94))  # health 0, dead state
        clk.t += 2.0
        self.assertEqual(world.sub_events(0), [])
        clk.t += 3.0
        world.step(0.1)
        self.assertTrue(b.alive)
        self.assertEqual(b.health, 100)

    def test_bot_lines_up_and_shoots_human(self):
        world, clk = open_world(skill="veteran")
        b = world.bots[0]
        b.x, b.y = 10000.0 + 1200, 10000.0 + 300
        fired = 0
        for _ in range(100):
            clk.t += 0.1
            world.update_human(1, 10000, 10000, 100, 0, 0)
            world.step(0.1)
            if b.input_bits & 0x10:
                fired += 1
                # when firing, the bot must actually be aimed at the human along its heading
                ang = b.heading * 2 * math.pi / 256
                dx, dy = 10000 - b.x, 10000 - b.y
                perp = abs(dx * math.sin(ang) - dy * math.cos(ang))
                self.assertLess(perp, 100)
        self.assertGreater(fired, 3)

    def test_wounded_bot_retreats_instead_of_firing(self):
        world, clk = open_world(skill="veteran")
        b = world.bots[0]
        b.x, b.y, b.health = 10000.0 + 1000, 10000.0, 20
        clk.t += 5
        world.update_human(1, 10000, 10000, 100, 0, 0)
        b.react_until = 0
        b.target = 1
        world.step(0.1)
        self.assertEqual(b.mode, "retreat")
        self.assertFalse(b.input_bits & 0x10)

    def test_dead_human_is_ignored(self):
        world, clk = open_world()
        b = world.bots[0]
        b.x, b.y = 10400.0, 10000.0
        world.update_human(1, 10000, 10000, 0, 0, 0)
        world.step(0.1)
        self.assertEqual(b.mode, "roam")


class DropTests(unittest.TestCase):
    def test_drop_matches_captured_layout(self):
        from bots import pack_drop_event, pack_frag_event
        real = bytes.fromhex("04010000000065300c4b1e840164010000"[:32])
        self.assertEqual(pack_drop_event(1, 0x3065, 0x4B0C, 0x84), real)
        self.assertEqual(pack_frag_event(1, 0x3c, 0x3065, 0x4B0C),
                         bytes.fromhex("07010000000065300c4b013c00000000"))

    def test_bot_death_emits_frag_then_unique_drops_at_death_spot(self):
        world, clk = open_world(n=2)
        seen = set()
        for b in world.bots:
            b.x, b.y = 10800.0, 10000.0
            world.damage_bot(b, 999, 1)
            clk.t += 1
        evs = world.take_death_events()
        self.assertEqual([e[0] for e in evs], [7, 4, 7, 4])
        for frag, drop in ((evs[0], evs[1]), (evs[2], evs[3])):
            self.assertEqual(drop[1], frag[1])                         # owned by the dead bot
            self.assertEqual(struct.unpack_from("<HH", drop, 6), (10800, 10000))
            self.assertEqual((drop[10], drop[12], drop[13]), (30, 1, 100))
            seen.add(drop[11])
        self.assertEqual(len(seen), 2)                                 # distinct ids
        self.assertEqual(world.take_death_events(), [])


def mode_world(mode, n=2, skill="veteran"):
    clk = FakeClock()
    w = ArenaBots(BOT_PROFILES[:n], None, (10000, 10000), random.Random(5), skill=skill, clock=clk, mode=mode)
    return w, clk


class ModeTests(unittest.TestCase):
    def test_team_bot_ignores_teammate_but_targets_enemy_human(self):
        w, clk = mode_world("team", n=2)            # Vanguard team 1, Spectre team 2
        van, spe = w.bots
        van.x, van.y = 10600.0, 10000.0
        spe.x, spe.y = 30000.0, 30000.0
        w.update_human(1, 10000, 10000, 100, 0, 0, team=1)   # human on Vanguard's team
        clk.t += 1; w.update_human(1, 10000, 10000, 100, 0, 0, team=1)
        self.assertIsNone(w._nearest_visible_enemy(van))
        w.update_human(1, 10000, 10000, 100, 0, 0, team=2)   # now an enemy of Vanguard
        self.assertEqual(w._nearest_visible_enemy(van).slot, 1)

    def test_team_bots_of_opposing_teams_fight_and_frag_each_other(self):
        w, clk = mode_world("team", n=2)
        van, spe = w.bots
        van.x, van.y = 10000.0, 10000.0
        spe.x, spe.y = 10800.0, 10000.0
        w.update_human(1, 90000 % 65535, 90000 % 65535, 100, 0, 0, team=1)   # far-away human
        for _ in range(400):
            clk.t += 0.1
            w.update_human(1, 20000, 20000, 100, 0, 0, team=1)
            w.step(0.1)
            if not (van.alive and spe.alive):
                break
        dead, killer = (van, spe) if not van.alive else (spe, van)
        self.assertFalse(dead.alive)
        self.assertEqual(killer.kills, 1)
        self.assertEqual(w.pending_frags[0], (dead.slot, killer.slot))

    def test_no_friendly_fire_between_bot_teammates(self):
        w, clk = mode_world("team", n=3)            # Vanguard(1), Spectre(2), Cobalt(1)
        van, spe, cob = w.bots
        van.x, van.y = 10000.0, 10000.0
        cob.x, cob.y = 10500.0, 10000.0
        w._shoot(van.slot, van.x, van.y, 0, 50, shooter_team=van.team)
        self.assertEqual(cob.health, 100)
        w._shoot(1, 9000, 10000, 0, 50)             # human friendly fire is allowed
        self.assertEqual(van.health, 50)

    def test_ffa_bots_shoot_each_other(self):
        w, clk = mode_world("ffa", n=2)
        a, b = w.bots
        a.x, a.y, b.x, b.y = 10000.0, 10000.0, 10700.0, 10000.0
        w.update_human(1, 20000, 20000, 100, 0, 0)
        for _ in range(500):
            clk.t += 0.1
            w.update_human(1, 20000, 20000, 100, 0, 0)
            w.step(0.1)
            if not (a.alive and b.alive):
                break
        self.assertFalse(a.alive and b.alive)

    def test_training_bots_are_passive_but_killable(self):
        w, clk = mode_world("training", n=2)
        b = w.bots[0]
        b.x, b.y = 10500.0, 10000.0
        for _ in range(80):
            clk.t += 0.1
            w.update_human(1, 10000, 10000, 100, 0, 0)
            w.step(0.1)
            self.assertFalse(b.input_bits & 0x10)
            self.assertEqual(b.skill, "dummy")
        w.update_human(1, 10000, 10000, 100, 0x00, 0x10)
        for _ in range(12):
            clk.t += 0.25
            w.update_human(1, 10000, 10000, 100, 0x00, 0x10)
            b.x, b.y = 10500.0, 10000.0
        self.assertFalse(b.alive)

    def test_ally_returns_to_teammate_human(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "S.map"); synthetic_map(p, blocked_col=None)
            nav = NavGrid.build(TileMap.load(p), "ground")
            clk = FakeClock()
            w = ArenaBots(BOT_PROFILES[:1], nav, (64 * 256, 64 * 256), random.Random(2), clock=clk, mode="team")
            bot = w.bots[0]
            bot.x, bot.y = 20 * 256 + 128.0, 20 * 256 + 128.0
            hx, hy = 60 * 256 + 128, 60 * 256 + 128
            for _ in range(900):
                clk.t += 0.1
                w.update_human(1, hx, hy, 100, 0, 0, team=bot.team)
                w.step(0.1)
            self.assertLess(math.hypot(bot.x - hx, bot.y - hy), 12 * 256)


class ArenaModeTests(unittest.TestCase):
    def test_world_mode_mapping_and_team_balancing(self):
        from protocol import MODE_DEATHMATCH, MODE_MAYHEM, MODE_TEAMBATTLE, MODE_TRAINING
        srv = ArenaServer(bot_count=5)          # bots: team1 x3, team2 x2
        modes = {a.mode: srv._world_mode(a) for a in srv._arenas.values()}
        self.assertEqual((modes[MODE_MAYHEM], modes[MODE_DEATHMATCH], modes[MODE_TEAMBATTLE], modes[MODE_TRAINING]),
                         ("ffa", "ffa", "team", "training"))
        room = next(a for a in srv._arenas.values() if a.mode == MODE_TEAMBATTLE)
        h = ClientSession(1, object(), ("x", 1))
        self.assertEqual(srv._balanced_team(room, h), 2)       # joins the smaller side -> 3 v 3
        srv2 = ArenaServer(bot_count=4)         # 2 v 2 -> tie goes to team 1
        self.assertEqual(srv2._balanced_team(room, h), 1)


class PickupTests(unittest.TestCase):
    def _world_with_drop(self):
        world, clk = open_world(n=2)
        victim, hurt = world.bots
        victim.x, victim.y = 10600.0, 10000.0
        world.damage_bot(victim, 999, 1)
        world.take_death_events()
        self.assertEqual(len(world.drops), 1)
        hurt.x, hurt.y, hurt.health = 10000.0, 10000.0, 40
        return world, clk, victim, hurt

    def test_wounded_bot_collects_health_pack(self):
        world, clk, victim, hurt = self._world_with_drop()
        for _ in range(60):
            clk.t += 0.1
            world.step(0.1)
            if hurt.health > 40:
                break
        self.assertEqual(hurt.health, 90)                      # +50, as the client's kind-1 handler
        self.assertEqual(world.drops, {})
        (ev,) = world.take_pickup_events()
        self.assertEqual((ev[0], ev[10], ev[11], ev[12]), (5, victim.slot, 0x81, 0x70))

    def test_healthy_bot_ignores_pack_and_pack_expires(self):
        world, clk, victim, hurt = self._world_with_drop()
        hurt.health = 100
        clk.t += 0.1
        world.step(0.1)
        self.assertEqual(len(world.drops), 1)
        clk.t += 31
        world.step(0.1)
        self.assertEqual(world.drops, {})

    def test_human_collecting_removes_drop(self):
        world, clk, victim, hurt = self._world_with_drop()
        did = next(iter(world.drops))[1]
        world.remove_drop(victim.slot, did)
        self.assertEqual(world.drops, {})


class DeathProtocolTests(unittest.TestCase):
    def test_reliable_death_batch_scores_frag_and_relays(self):
        srv = ArenaServer(bot_count=1)
        sent = []
        victim = ClientSession(1, FakeSock(), ("127.0.0.1", 1))
        peer = ClientSession(2, FakeSock(), ("127.0.0.1", 2))
        for s in (victim, peer):
            s.in_game, s.arena_id, s.udp_addr = True, 1, ("127.0.0.1", 9)
            s.send_tcp = lambda data, s=s: sent.append((s.session_id, data))
            srv._sessions[s.session_id] = s
        srv._arenas[1].players.update({1, 2})
        world = ArenaBots(BOT_PROFILES[:1], None, (1000, 1000), random.Random(1))
        srv._bot_worlds[1] = world
        # the exact 3-event packet a real client sent when killed by bot slot 60
        evs = [
            bytes.fromhex("010100006f7565300c4b0012c0019400"),
            bytes.fromhex("07010000000065300c4b013c00000000"),
        ]
        body = bytearray(pack_entity_batch(evs)); body[1] = 1
        srv._handle_tcp_packet(victim, b"\x55\x55\x55\x55" + bytes(body))
        self.assertEqual((victim.deaths, world.bots[0].kills), (1, 1))
        self.assertTrue(any(sid == 2 and d[0] == 0x6B for sid, d in sent), "relayed to peer over TCP")
        self.assertTrue(any(d[0] == 0x71 for _, d in sent), "kill counts refreshed")


class FakeSock:
    pass


class PerArenaBotTests(unittest.TestCase):
    def _session(self, sid, arena):
        s = ClientSession(sid, FakeSock(), ("127.0.0.1", 1000 + sid))
        s.in_game, s.arena_id, s.udp_addr = True, arena, ("127.0.0.1", 2000 + sid)
        return s

    def test_bots_only_sent_to_sessions_of_their_arena(self):
        srv = ArenaServer(bot_count=5)
        sent = []
        srv._send_udp = lambda addr, data, trace=True: sent.append((addr, data))
        a, b = self._session(1, 1), self._session(2, 2)
        world = ArenaBots(BOT_PROFILES[:5], None, (11000, 21000), random.Random(1))
        srv._tick_arena_bots(1, [a], world, 0.1)
        self.assertEqual([addr for addr, _ in sent], [a.udp_addr])
        self.assertEqual(sent[0][1][5], 5)  # 5 sub-events

    def test_bot_cap_is_eight(self):
        self.assertEqual(ArenaServer(bot_count=99).bot_count, MAX_BOTS)
        self.assertEqual(ArenaServer(bot_count=-2).bot_count, 0)

    def test_client_state_parsed_from_0x6b(self):
        srv = ArenaServer(bot_count=0)
        sess = self._session(1, 1)
        srv._sessions[1] = sess
        srv._send_udp = lambda *a, **k: None
        ev = struct.pack("<BBBBHHHBBBBBBBBB", 1, 1, 90, 0, 5, 1234, 4321, 6, 7, 8, 9, 0, 0, 0, 0, 0)[:16]
        body = bytearray(pack_entity_batch([ev]))
        body[1] = 1  # sender slot (= session id) as real clients put it at frame[5]
        frame = b"\x55\x55\x55\x55" + bytes(body)
        # client frames carry magic + body; the opcode sits at frame[4]
        srv._handle_udp_packet(frame, sess.udp_addr)
        self.assertIsNotNone(sess.state)
        self.assertEqual((sess.state["x"], sess.state["y"], sess.state["health"]), (1234, 4321, 90))


if __name__ == "__main__":
    unittest.main()
