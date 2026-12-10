#!/usr/bin/env python3
"""Generate an original tactical radar + NW monogram macOS AppIcon.icns."""

from __future__ import annotations

import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path


def _encode_png(width: int, height: int, rgba: bytearray) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    rows = bytearray()
    stride = width * 4
    for y in range(height):
        rows.append(0)  # filter type 0
        rows.extend(rgba[y * stride : (y + 1) * stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(rows), 6))
        + chunk(b"IEND", b"")
    )


def _rounded_rect_alpha(x: float, y: float, size: float, radius: float) -> float:
    dx = max(abs(x - size * 0.5) - (size * 0.5 - radius), 0.0)
    dy = max(abs(y - size * 0.5) - (size * 0.5 - radius), 0.0)
    dist = math.hypot(dx, dy) - radius
    return max(0.0, min(1.0, 0.5 - dist))


def _dist_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    vx, vy = bx - ax, by - ay
    wx, wy = px - ax, py - ay
    denom = vx * vx + vy * vy
    t = 0.0 if denom == 0 else max(0.0, min(1.0, (wx * vx + wy * vy) / denom))
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy))


def render_icon_rgba(size: int) -> bytearray:
    buf = bytearray(size * size * 4)
    cx = cy = size * 0.5
    pad = size * 0.075
    box = size - 2 * pad
    radius = box * 0.22
    radar_r = box * 0.39

    # Bold geometric "NW" strokes normalized in [-1, 1] space
    nw_segments = [
        # N
        ((-0.52, 0.28), (-0.52, -0.28)),
        ((-0.52, -0.28), (-0.16, 0.28)),
        ((-0.16, 0.28), (-0.16, -0.28)),
        # W
        ((0.02, -0.28), (0.14, 0.28)),
        ((0.14, 0.28), (0.28, -0.08)),
        ((0.28, -0.08), (0.42, 0.28)),
        ((0.42, 0.28), (0.54, -0.28)),
    ]
    stroke_w = size * 0.040

    for y in range(size):
        ny = (y - cy) / (size * 0.5)
        for x in range(size):
            nx = (x - cx) / (size * 0.5)
            alpha_box = _rounded_rect_alpha(x - pad, y - pad, box, radius)
            if alpha_box <= 0.0:
                continue

            # Dark tactical background gradient
            r = 16.0 + max(0.0, 1.0 - math.hypot(nx, ny)) * 18.0
            g = 22.0 + max(0.0, 1.0 - math.hypot(nx, ny)) * 28.0
            b = 20.0 + max(0.0, 1.0 - math.hypot(nx, ny)) * 22.0

            # Subtle border highlight
            edge_dist = min(
                abs(x - pad), abs(x - (size - pad)), abs(y - pad), abs(y - (size - pad))
            )
            if edge_dist < size * 0.025:
                r += 18.0
                g += 24.0
                b += 20.0

            # Radar rings and crosshairs
            rad = math.hypot(x - cx, y - cy)
            ring_hit = False
            for frac in (0.45, 0.72, 1.0):
                if abs(rad - radar_r * frac) < size * 0.008:
                    ring_hit = True
                    break
            if ring_hit:
                r, g, b = 38.0, 130.0, 72.0
            elif rad < radar_r and (abs(x - cx) < size * 0.004 or abs(y - cy) < size * 0.004):
                r, g, b = 30.0, 96.0, 56.0
            elif rad < radar_r:
                # Subtle radar sweep sector
                ang = (math.atan2(y - cy, x - cx) + math.pi * 0.35) % (2.0 * math.pi)
                if ang < 0.75:
                    fade = 1.0 - ang / 0.75
                    g += fade * 48.0
                    r += fade * 12.0

            # Tactical orange-gold "NW" monogram with dark shadow
            min_d = 1e9
            shadow_d = 1e9
            for (ax, ay), (bx, by) in nw_segments:
                x0, y0 = cx + ax * size * 0.42, cy + ay * size * 0.42
                x1, y1 = cx + bx * size * 0.42, cy + by * size * 0.42
                d = _dist_segment(x, y, x0, y0, x1, y1)
                if d < min_d:
                    min_d = d
                sd = _dist_segment(x - size * 0.012, y - size * 0.016, x0, y0, x1, y1)
                if sd < shadow_d:
                    shadow_d = sd

            if shadow_d < stroke_w * 1.15 and min_d >= stroke_w:
                r, g, b = 10.0, 12.0, 10.0
            if min_d < stroke_w:
                # Metallic orange-gold gradient top-to-bottom
                t = max(0.0, min(1.0, (ny + 0.3) / 0.6))
                r = 250.0 - t * 30.0
                g = 175.0 - t * 75.0
                b = 35.0 - t * 20.0

            idx = (y * size + x) * 4
            buf[idx] = max(0, min(255, int(r)))
            buf[idx + 1] = max(0, min(255, int(g)))
            buf[idx + 2] = max(0, min(255, int(b)))
            buf[idx + 3] = max(0, min(255, int(alpha_box * 255.0)))
    return buf


def build_icns(out_icns: Path) -> None:
    out_icns.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "AppIcon.iconset"
        iconset.mkdir()
        specs = [
            ("icon_16x16.png", 16),
            ("icon_16x16@2x.png", 32),
            ("icon_32x32.png", 32),
            ("icon_32x32@2x.png", 64),
            ("icon_128x128.png", 128),
            ("icon_128x128@2x.png", 256),
            ("icon_256x256.png", 256),
            ("icon_256x256@2x.png", 512),
            ("icon_512x512.png", 512),
            ("icon_512x512@2x.png", 1024),
        ]
        # Render at 256 / 512 / 1024 and reuse downscaled/native sizes cleanly
        cache: dict[int, bytes] = {}
        for name, sz in specs:
            if sz not in cache:
                cache[sz] = _encode_png(sz, sz, render_icon_rgba(sz))
            (iconset / name).write_bytes(cache[sz])

        subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(out_icns)],
            check=True,
        )


def build_ico(out_ico: Path) -> None:
    """Write a multi-resolution Vista+ PNG-in-ICO file for Windows."""
    out_ico.parent.mkdir(parents=True, exist_ok=True)
    sizes = (16, 32, 48, 64, 128, 256)
    frames = [(sz, _encode_png(sz, sz, render_icon_rgba(sz))) for sz in sizes]

    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    entries = bytearray()
    payload = bytearray()

    for sz, png_bytes in frames:
        dim = 0 if sz == 256 else sz
        entries.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png_bytes), offset))
        payload.extend(png_bytes)
        offset += len(png_bytes)

    out_ico.write_bytes(header + bytes(entries) + bytes(payload))


if __name__ == "__main__":
    dest = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("AppIcon.icns")
    if dest.suffix.lower() == ".ico":
        build_ico(dest)
    else:
        build_icns(dest)
    print(f"Generated {dest} ({dest.stat().st_size} bytes)")
