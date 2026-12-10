"""Thread-safe JSON persistence for netWAR user accounts and statistics."""

from __future__ import annotations

import json
import os
import struct
import threading
from typing import Any

from protocol import fixed_str


class UserStore:
    """Stores netWAR accounts, 0x86-byte client profiles, and scoreboard stats."""

    def __init__(self, path: str, open_auth: bool = True) -> None:
        self.path = path
        self.open_auth = open_auth
        self._lock = threading.Lock()
        self._users: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if os.path.exists(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    self._users = data
            except (OSError, json.JSONDecodeError):
                self._users = {}

        if not self._users:
            # Seed default AI rivals for Top Scores
            for idx, (uid, kills, deaths, games, pts) in enumerate([
                ("Vanguard", 42, 18, 12, 1850),
                ("Spectre", 35, 22, 10, 1420),
                ("Cobalt", 28, 19, 9, 1180),
            ], start=1):
                self._users[uid] = self._default_record(uid, "bot", kills, deaths, games, pts, idx)
            self._save()

    def _save(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._users, f, indent=2)
        os.replace(tmp, self.path)

    @staticmethod
    def _default_record(
        uid: str,
        pw: str,
        kills: int = 0,
        deaths: int = 0,
        games: int = 0,
        points: int = 0,
        rank: int = 1,
    ) -> dict[str, Any]:
        return {
            "uid": uid,
            "pw": pw,
            "rank": rank,
            "points": points,
            "kills": kills,
            "deaths": deaths,
            "games": games,
            "wins": max(0, games // 2),
            "flags": kills // 4,
            "profile_hex": "",
        }

    def authenticate_or_create(self, uid: str, pw: str) -> tuple[bool, bytes]:
        """Verify credentials (or auto-create on first login) and return 0x86 profile bytes."""
        uid = uid.strip()
        if not uid or not pw:
            return False, b"\x00" * 0x86
        with self._lock:
            rec = self._users.get(uid)
            if rec is None:
                rec = self._default_record(uid, pw)
                self._users[uid] = rec
                self._save()
            elif not self.open_auth and rec.get("pw") != pw:
                return False, b"\x00" * 0x86

            prof = bytearray(0x86)
            if rec.get("profile_hex"):
                saved = bytes.fromhex(rec["profile_hex"])
                prof[: min(len(saved), 0x86)] = saved[:0x86]
            else:
                prof[0 : len(fixed_str(uid, 20))] = fixed_str(uid, 20)
            return True, bytes(prof)

    def update_profile(self, profile: bytes) -> None:
        """Persist updated 0x86-byte user profile sent after a match (opcode 0x12D)."""
        if len(profile) < 0x86:
            return
        uid = profile[:20].split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
        if not uid:
            return
        with self._lock:
            rec = self._users.setdefault(uid, self._default_record(uid, "netwar"))
            rec["profile_hex"] = profile[:0x86].hex()
            # Accumulate totals from NetWarApp 0x4074e9 offsets in DAT_00436430
            mayhem_kills = struct.unpack_from("<I", profile, 0x51)[0]
            mayhem_deaths = struct.unpack_from("<I", profile, 0x55)[0]
            dm_kills = struct.unpack_from("<I", profile, 0x6D)[0]
            dm_deaths = struct.unpack_from("<I", profile, 0x71)[0]
            team_kills = struct.unpack_from("<I", profile, 0x61)[0]
            team_deaths = struct.unpack_from("<I", profile, 0x69)[0]
            rec["kills"] = max(rec.get("kills", 0), mayhem_kills + dm_kills + team_kills)
            rec["deaths"] = max(rec.get("deaths", 0), mayhem_deaths + dm_deaths + team_deaths)
            rec["points"] = max(rec.get("points", 0), rec["kills"] * 100)
            self._save()

    def build_stats_record(self, uid: str, with_leading_id: bool = True) -> bytes:
        """Build a 0x108-byte stats record matching NetWarApp 0x4093d0."""
        with self._lock:
            rec = self._users.get(uid) or self._default_record(uid, "")
        buf = bytearray(0x108)
        base = 4 if with_leading_id else 0
        if with_leading_id:
            struct.pack_into("<I", buf, 0, rec.get("rank", 1))
        buf[base : base + 20] = fixed_str(rec["uid"], 20)
        pts = int(rec.get("points", 0))
        kills = int(rec.get("kills", 0))
        deaths = int(rec.get("deaths", 0))
        games = int(rec.get("games", 0))
        wins = int(rec.get("wins", 0))
        flags = int(rec.get("flags", 0))

        struct.pack_into("<IIII", buf, base + 0x14, pts, kills, wins, wins)
        buf[base + 0x28 : base + 0x3C] = fixed_str("Soldier", 20)
        struct.pack_into("<IIIIII", buf, base + 0x64, games, games, kills, kills, kills, deaths)
        struct.pack_into("<II", buf, base + 0x7C, deaths, deaths)
        buf[base + 0x84 : base + 0x93] = fixed_str("Active", 15)
        buf[base + 0x93 : base + 0xA2] = fixed_str("Active", 15)
        buf[base + 0xA2 : base + 0xB1] = fixed_str("Active", 15)
        buf[base + 0xB1 : base + 0xC0] = fixed_str("Active", 15)
        struct.pack_into("<II", buf, base + 0xC4, flags, flags)
        return bytes(buf)

    def get_top_scores(self, start_rank: int, count: int) -> tuple[int, bytes]:
        """Return (record_count, 20 x 0x108-byte records) for opcode 0x12F."""
        with self._lock:
            ordered = sorted(
                self._users.values(),
                key=lambda r: (r.get("points", 0), r.get("kills", 0)),
                reverse=True,
            )
        out = bytearray(20 * 0x108)
        slice_recs = ordered[max(0, start_rank - 1) : max(0, start_rank - 1) + count]
        for idx, rec in enumerate(slice_recs):
            row = self.build_stats_record(rec["uid"], with_leading_id=True)
            out[idx * 0x108 : (idx + 1) * 0x108] = row
        return len(slice_recs), bytes(out)
