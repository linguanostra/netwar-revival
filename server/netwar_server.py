#!/usr/bin/env python3
"""Unified launcher for the netWAR (1997) Revival Server Suite."""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from arena_server import ArenaServer
from chat_server import ChatServer
from master_server import MasterServer
from protocol import ARENA_TCP_PORT, ARENA_UDP_PORT, CHAT_PORT, MASTER_PORT
from storage import UserStore


def main() -> int:
    parser = argparse.ArgumentParser(description="netWAR (1997) Revival Server")
    parser.add_argument("--bind", default="0.0.0.0", help="Local bind IP (default: 0.0.0.0)")
    parser.add_argument(
        "--advertise-ip",
        default="10.0.2.2",
        help="Arena IPv4 advertised to clients in login response (default: 10.0.2.2 for 86Box SLiRP)",
    )
    parser.add_argument("--master-port", type=int, default=MASTER_PORT)
    parser.add_argument("--chat-port", type=int, default=CHAT_PORT)
    parser.add_argument("--arena-tcp-port", type=int, default=ARENA_TCP_PORT)
    parser.add_argument("--arena-udp-port", type=int, default=ARENA_UDP_PORT)
    parser.add_argument("--bots", type=int, default=5, help="Number of AI bots per arena (0-8)")
    parser.add_argument("--bot-skill", default="mixed", choices=["mixed", "rookie", "regular", "veteran"], help="AI bot skill tier")
    parser.add_argument("--trace", default=None, metavar="FILE", help="Write every arena TCP/UDP packet to FILE as JSON lines (see decode_trace.py)")
    parser.add_argument("--game-dir", default=None, help="Game install dir (or its Tiles dir) used to load map walkability data")
    parser.add_argument(
        "--db",
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "users.json"),
        help="Path to JSON account/stats database",
    )
    parser.add_argument("--log-file", default=None, help="Optional log file path")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    args = parser.parse_args()

    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if args.log_file:
        handlers.append(logging.FileHandler(args.log_file, encoding="utf-8"))

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        handlers=handlers,
    )

    store = UserStore(args.db, open_auth=True)
    master = MasterServer(
        bind_ip=args.bind,
        port=args.master_port,
        advertise_ip=args.advertise_ip,
        arena_tcp_port=args.arena_tcp_port,
        arena_udp_port=args.arena_udp_port,
        store=store,
    )
    chat = ChatServer(bind_ip=args.bind, port=args.chat_port)
    arena = ArenaServer(
        bind_ip=args.bind,
        tcp_port=args.arena_tcp_port,
        udp_port=args.arena_udp_port,
        bot_count=args.bots,
        trace_path=args.trace,
        game_dir=args.game_dir,
        bot_skill=args.bot_skill,
    )

    master.start()
    chat.start()
    arena.start()

    stop_requested = False

    def _on_sig(_signum: int, _frame: object) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGINT, _on_sig)
    signal.signal(signal.SIGTERM, _on_sig)

    logging.getLogger("netwar").info(
        "netWAR Revival Server ready (Master:%d Chat:%d ArenaTCP:%d ArenaUDP:%d)",
        args.master_port, args.chat_port, args.arena_tcp_port, args.arena_udp_port,
    )
    while not stop_requested:
        time.sleep(0.5)

    arena.stop()
    chat.stop()
    master.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
