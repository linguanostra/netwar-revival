"""End-to-end: a scripted headless client plays against a real ArenaServer with bots (no game needed)."""

from __future__ import annotations

import math
import time
import unittest

from arena_server import ArenaServer
from mapdata import discover_tiles_dir
from sim_client import SimClient

BOT_SLOTS = range(60, 68)


class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ArenaServer("127.0.0.1", 0, 0, bot_count=3, bot_skill="rookie")
        cls.srv.start()
        cls.tcp_port = cls.srv._tcp_sock.getsockname()[1]
        cls.udp_port = cls.srv._udp_sock.getsockname()[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.stop()

    def _join(self, name, arena_id=0):
        c = SimClient("127.0.0.1", self.tcp_port, self.udp_port, name)
        c.login_and_join(arena_id)
        self.addCleanup(c.close)
        return c

    def _wait_for_bots(self, c, home, timeout=8.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            c.send_state(100, home[0], home[1], 0, 0)
            time.sleep(0.1)
            if len(c.snapshot_bots()) >= 3:
                return
        self.fail("bots never appeared")

    @unittest.skipUnless(discover_tiles_dir(), "game files (maps) not installed")
    def test_player_kills_bot_and_gets_frag_drop_and_score(self):
        c = self._join("Sim")
        home = (11280, 21132)
        self._wait_for_bots(c, home)
        bots = c.snapshot_bots()
        self.assertTrue(all(s in BOT_SLOTS for s in bots), bots.keys())

        # Stand 800 units west of the nearest bot, facing east, holding fire.
        deadline = time.monotonic() + 25
        killed = None
        while time.monotonic() < deadline and killed is None:
            bots = c.snapshot_bots()
            live = {s: b for s, b in bots.items() if b["health"] > 0}
            if live:
                slot, b = min(live.items(), key=lambda kv: kv[1]["health"])
                c.send_state(100, max(0, b["x"] - 800), b["y"], 0x10, 0x00)
            else:
                c.send_state(100, *home, 0, 0)
            time.sleep(0.12)
            frags = [e for e in c.events_of_type(7) if e[10] == 1 and e[11] == c.slot]
            if frags:
                killed = frags[0]
        self.assertIsNotNone(killed, "no frag credited to the player within 25 s")
        victim = killed[1]
        self.assertIn(victim, BOT_SLOTS)
        time.sleep(0.3)
        drops = [e for e in c.events_of_type(4) if e[1] == victim]
        self.assertEqual(len(drops), 1, "the dead bot must leave one drop")
        self.assertEqual((drops[0][10], drops[0][12], drops[0][13]), (30, 1, 100))
        # the player drives over it: client reports a type-5 "collected"; the server forgets the pack
        from bots import pack_destroy_event
        c.send_reliable_batch([pack_destroy_event(victim, drops[0][11])])
        time.sleep(0.4)
        world = next(iter(self.srv._bot_worlds.values()))
        self.assertNotIn((victim, drops[0][11]), world.drops)
        # scoreboard: server pushed kill counts with our kill and the bot's death
        c.send_state(100, *home, 0, 0)
        time.sleep(0.3)
        self.assertEqual(c.kill_counts.get(c.slot, (0, 0))[0], 1)
        self.assertEqual(c.kill_counts.get(victim, (0, 0))[1], 1)
        # the bot shows as dead for a moment, then respawns healthy (state stream keeps flowing)
        end = time.monotonic() + 12
        respawned = False
        while time.monotonic() < end and not respawned:
            c.send_state(100, *home, 0, 0)
            time.sleep(0.2)
            st = c.snapshot_bots().get(victim)
            respawned = bool(st and st["health"] == 100 and st["state"] == 0x11)
        self.assertTrue(respawned, "bot never respawned")

    def test_training_bots_never_shoot(self):
        c = self._join("Rookie", arena_id=5)        # Tundra Boot Camp (training)
        home = (6000, 6000)
        self._wait_for_bots(c, home)
        end = time.monotonic() + 6
        while time.monotonic() < end:
            c.send_state(100, *home, 0, 0)
            time.sleep(0.1)
            for st in c.snapshot_bots().values():
                self.assertFalse(st["input"] & 0x10, "training bots must not fire")

    def test_team_battle_assigns_balanced_team_and_bots_play(self):
        c = self._join("Teamer", arena_id=4)        # Jungle Team Battle
        self.assertEqual(self.srv._sessions[c.slot].team, 2)     # 3 bots: 2 v 1 -> human joins the 1
        self._wait_for_bots(c, (11280, 21132))
        self.assertEqual(self.srv._bot_worlds[4].mode, "team")

    def test_human_death_is_scored_and_relayed(self):
        a = self._join("Alice")
        b = self._join("Bob")
        for c in (a, b):
            c.send_state(100, 3000, 3000, 0, 0)
        time.sleep(0.3)
        from bots import pack_drop_event, pack_frag_event
        death = [pack_frag_event(a.slot, 60, 3000, 3000), pack_drop_event(a.slot, 3000, 3000, 0x84)]
        a.send_reliable_batch(death)
        time.sleep(0.6)
        self.assertTrue(any(e[0] == 7 and e[1] == a.slot for e in b.events_of_type(7)), "peer must see the frag")
        self.assertEqual(b.kill_counts.get(a.slot, (0, 0))[1], 1)


if __name__ == "__main__":
    unittest.main()
