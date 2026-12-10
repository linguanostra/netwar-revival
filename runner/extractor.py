"""Pure-Python netWAR (1997) Wise Installer & ISO-9660 Extractor.

Supports extracting a user-supplied copy of netWAR from:
  1. An ISO-9660 CD image (`netWAR.iso`)
  2. A mounted CD folder containing `netWAR/netWAR_ret.EXE` or `netWARSW.EXE`
  3. A standalone Wise installer (`netWAR_ret.EXE` or `netWARSW.EXE`)
  4. An already-installed netWAR directory containing `NetWarApp.exe` + `Netwar.dll`
"""

from __future__ import annotations

import os
import re
import shutil
import struct
import zlib
from dataclasses import dataclass
from typing import Callable

SECTOR_SIZE = 2048
RETAIL_INSTALLER_NAMES = ("netWAR_ret.EXE", "NETWAR_RET.EXE", "netWAR1.EXE")
SHAREWARE_INSTALLER_NAMES = ("netWARSW.EXE", "NETWARSW.EXE")
REQUIRED_GAME_FILES = ("NetWarApp.exe", "Netwar.dll")


class ExtractionError(RuntimeError):
    """Raised when the user-supplied source cannot be parsed or verified."""


@dataclass
class ExtractedSummary:
    source_kind: str
    edition: str
    dest_dir: str
    files_extracted: int
    total_bytes: int


def _iso_iter_dir(
    fh, extent_lba: int, data_len: int, joliet: bool = False
) -> list[tuple[str, bool, int, int]]:
    """Read ISO-9660 (or Joliet UTF-16BE) directory entries from an extent."""
    fh.seek(extent_lba * SECTOR_SIZE)
    raw = fh.read(data_len)
    entries: list[tuple[str, bool, int, int]] = []
    pos = 0
    while pos < len(raw):
        rec_len = raw[pos]
        if rec_len == 0:
            # Pad to next 2048-byte sector boundary
            next_sector = ((pos // SECTOR_SIZE) + 1) * SECTOR_SIZE
            if next_sector >= len(raw):
                break
            pos = next_sector
            continue
        rec = raw[pos : pos + rec_len]
        pos += rec_len
        if len(rec) < 34:
            continue
        lba = struct.unpack_from("<I", rec, 2)[0]
        size = struct.unpack_from("<I", rec, 10)[0]
        flags = rec[25]
        name_len = rec[32]
        raw_name = rec[33 : 33 + name_len]
        if raw_name in (b"\x00", b"\x01"):
            continue
        if joliet:
            name = raw_name.decode("utf-16-be", errors="replace").split(";", 1)[0]
        else:
            name = raw_name.decode("ascii", errors="replace").split(";", 1)[0]
        is_dir = bool(flags & 0x02)
        entries.append((name, is_dir, lba, size))
    return entries


def read_installer_from_iso(iso_path: str) -> tuple[str, bytes]:
    """Locate and read netWAR_ret.EXE (preferred) or netWARSW.EXE from an ISO-9660 image."""
    with open(iso_path, "rb") as fh:
        # Scan volume descriptors from sector 16: prefer Joliet SVD (type 2), fallback to PVD (type 1)
        pvd_root = None
        joliet_root = None
        for sec in range(16, 48):
            fh.seek(sec * SECTOR_SIZE)
            vd = fh.read(SECTOR_SIZE)
            if len(vd) < SECTOR_SIZE or vd[1:6] != b"CD001":
                break
            vtype = vd[0]
            if vtype == 1 and pvd_root is None:
                pvd_root = (
                    struct.unpack_from("<I", vd, 156 + 2)[0],
                    struct.unpack_from("<I", vd, 156 + 10)[0],
                )
            elif vtype == 2 and vd[88:91] in (b"%/@", b"%/C", b"%/E"):
                joliet_root = (
                    struct.unpack_from("<I", vd, 156 + 2)[0],
                    struct.unpack_from("<I", vd, 156 + 10)[0],
                )
            elif vtype == 255:
                break

        use_joliet = joliet_root is not None
        root_pair = joliet_root or pvd_root
        if root_pair is None:
            raise ExtractionError(f"Not a valid ISO-9660 image: {iso_path}")
        root_lba, root_size = root_pair

        def walk(lba: int, size: int, prefix: str = "") -> dict[str, tuple[int, int]]:
            found: dict[str, tuple[int, int]] = {}
            for name, is_dir, child_lba, child_size in _iso_iter_dir(fh, lba, size, joliet=use_joliet):
                rel = f"{prefix}/{name}" if prefix else name
                if is_dir:
                    found.update(walk(child_lba, child_size, rel))
                else:
                    found[rel.lower()] = (child_lba, child_size)
            return found

        index = walk(root_lba, root_size)
        for cand_list, edition in (
            (["netwar/netwar_ret.exe", "netwar/netwarre.exe", "netwar_ret.exe", "netwarre.exe", "netwar/netwar1.exe", "netwar1.exe"], "Full Version"),
            (["netwar/netwarsw.exe", "netwarsw.exe"], "Shareware"),
        ):
            for key in cand_list:
                if key in index:
                    lba, size = index[key]
                    fh.seek(lba * SECTOR_SIZE)
                    return edition, fh.read(size)

    raise ExtractionError(f"Could not find netWAR_ret.EXE or netWARSW.EXE inside {iso_path}")


def _find_ne_overlay_start(data: bytes) -> int:
    """Compute the end of the 16-bit NE executable stub where Wise deflate streams begin."""
    if data[:2] != b"MZ":
        raise ExtractionError("Installer does not start with MZ header")
    ne_off = struct.unpack_from("<I", data, 0x3C)[0]
    if ne_off + 0x40 > len(data) or data[ne_off : ne_off + 2] != b"NE":
        raise ExtractionError("Unsupported installer format (expected 16-bit NE Wise stub)")

    seg_cnt = struct.unpack_from("<H", data, ne_off + 0x1C)[0]
    seg_off = ne_off + struct.unpack_from("<H", data, ne_off + 0x22)[0]
    res_off = ne_off + struct.unpack_from("<H", data, ne_off + 0x24)[0]
    align = 1 << struct.unpack_from("<H", data, ne_off + 0x32)[0]

    max_end = 0
    for i in range(seg_cnt):
        sec, length = struct.unpack_from("<HH", data, seg_off + i * 8)
        if sec:
            max_end = max(max_end, sec * align + (length or 65536))

    nr_off, nr_len = struct.unpack_from("<IH", data, ne_off + 0x2C)
    max_end = max(max_end, nr_off + nr_len)

    r_align = 1 << struct.unpack_from("<H", data, res_off)[0]
    p = res_off + 2
    while p + 8 <= len(data):
        rtype = struct.unpack_from("<H", data, p)[0]
        if rtype == 0:
            break
        rcnt = struct.unpack_from("<H", data, p + 2)[0]
        p += 8
        for _ in range(rcnt):
            roff, rlen = struct.unpack_from("<HH", data, p)[:2]
            max_end = max(max_end, (roff + rlen) * r_align)
            p += 12

    # Locate the first raw-deflate stream (Wise script) immediately after NE end
    for probe in range(max_end, min(len(data), max_end + 0x200)):
        try:
            d = zlib.decompressobj(-15)
            out = d.decompress(data[probe : probe + 0x40000])
            if d.eof and len(out) > 1000 and b"%MAINDIR%" in out:
                return probe
        except zlib.error:
            pass

    raise ExtractionError("Could not locate Wise compressed stream overlay")


def _parse_wise_streams(data: bytes, start_off: int) -> tuple[bytes, dict[int, tuple[int, int, int]]]:
    """Scan all sequential raw-deflate streams and return (script_bytes, {abs_off: (comp_len, dec_len, crc32)})."""
    streams: dict[int, tuple[int, int, int]] = {}
    script = b""
    p = start_off
    idx = 0

    while p < len(data):
        d = zlib.decompressobj(-15)
        chunk = data[p : p + 0x400000]
        try:
            out = d.decompress(chunk)
        except zlib.error:
            break
        if not d.eof:
            break
        consumed = len(chunk) - len(d.unused_data)
        crc = zlib.crc32(out) & 0xFFFFFFFF
        nxt_crc = struct.unpack_from("<I", data, p + consumed)[0] if p + consumed + 4 <= len(data) else None
        has_crc = nxt_crc == crc
        if idx == 0:
            script = out
        streams[p] = (consumed, len(out), crc if has_crc else -1)
        p += consumed + (4 if has_crc else 0)
        idx += 1

    if not script:
        raise ExtractionError("Failed to decompress Wise installation script")
    return script, streams


def extract_wise_installer_bytes(
    data: bytes,
    dest_dir: str,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> tuple[int, int]:
    """Extract all %MAINDIR%\\... files from a Wise NE self-extracting installer."""
    start_off = _find_ne_overlay_start(data)
    script, streams = _parse_wise_streams(data, start_off)

    entries: list[tuple[str, int, int, int]] = []
    for m in re.finditer(rb"%MAINDIR%\\([A-Za-z0-9_.\-\\]+)\x00", script):
        pos = m.start()
        if pos < 42 or script[pos - 20 : pos - 4] != b"\x00" * 16:
            continue
        fstart, fend, _, fsize = struct.unpack_from("<IIII", script, pos - 40)
        if fend > fstart and fsize > 0:
            rel_path = m.group(1).decode("ascii", errors="replace").replace("\\", "/")
            entries.append((rel_path, fstart, fend, fsize))

    if not entries:
        raise ExtractionError("No %MAINDIR% file records found in Wise script")

    # Resolve base offset of the file data region in the Wise archive
    base_abs: int | None = None
    for _, fstart, fend, fsize in entries:
        cands = [
            abs_off
            for abs_off, (comp, dec, _) in streams.items()
            if dec == fsize and comp + 4 == (fend - fstart)
        ]
        if len(cands) == 1:
            base_abs = cands[0] - fstart
            break

    if base_abs is None:
        ordered = sorted(streams.keys())
        if len(ordered) > 5:
            base_abs = ordered[5]
        else:
            raise ExtractionError("Could not determine Wise data section base offset")

    os.makedirs(dest_dir, exist_ok=True)
    dest_real = os.path.realpath(dest_dir)
    total_files = len(entries)
    total_bytes = 0

    for idx, (rel_path, fstart, fend, fsize) in enumerate(entries, start=1):
        abs_off = fstart + base_abs
        if abs_off not in streams:
            raise ExtractionError(f"Missing stream at {abs_off:#x} for {rel_path}")
        comp_len, dec_len, expected_crc = streams[abs_off]
        if dec_len != fsize:
            raise ExtractionError(
                f"Size mismatch for {rel_path}: expected {fsize}, got {dec_len}"
            )

        out = zlib.decompress(data[abs_off : abs_off + comp_len], -15)
        if len(out) != fsize:
            raise ExtractionError(f"Decompressed size mismatch for {rel_path}")
        if expected_crc != -1 and (zlib.crc32(out) & 0xFFFFFFFF) != expected_crc:
            raise ExtractionError(f"CRC32 verification failed for {rel_path}")

        target_path = os.path.realpath(os.path.join(dest_real, rel_path))
        if not target_path.startswith(dest_real + os.sep):
            raise ExtractionError(f"Unsafe path in archive: {rel_path}")

        os.makedirs(os.path.dirname(target_path), exist_ok=True)
        with open(target_path, "wb") as out_f:
            out_f.write(out)
        total_bytes += len(out)
        if progress_cb:
            progress_cb(idx, total_files, rel_path)

    return total_files, total_bytes


def _find_installer_in_dir(folder: str) -> tuple[str, str] | None:
    """Search a CD or extracted folder for netWAR_ret.EXE (preferred) or netWARSW.EXE."""
    candidates: list[tuple[str, str]] = []
    for root, _, files in os.walk(folder):
        for fname in files:
            low = fname.lower()
            if low in ("netwar_ret.exe", "netwar1.exe"):
                candidates.insert(0, ("Full Version", os.path.join(root, fname)))
            elif low == "netwarsw.exe":
                candidates.append(("Shareware", os.path.join(root, fname)))
    return candidates[0] if candidates else None


def is_valid_game_dir(folder: str) -> bool:
    """Return True if folder contains the core 32-bit netWAR game binaries."""
    if not os.path.isdir(folder):
        return False
    names = {n.lower(): n for n in os.listdir(folder)}
    return all(req.lower() in names for req in REQUIRED_GAME_FILES)


def extract_game(
    source_path: str,
    dest_dir: str,
    progress_cb: Callable[[int, int, str], None] | None = None,
) -> ExtractedSummary:
    """Extract or import netWAR from an ISO, CD folder, Wise EXE, or installed folder."""
    src = os.path.abspath(source_path)
    if not os.path.exists(src):
        raise ExtractionError(f"Source path does not exist: {src}")

    if os.path.isfile(src):
        low = src.lower()
        if low.endswith(".iso"):
            edition, raw_exe = read_installer_from_iso(src)
            count, nbytes = extract_wise_installer_bytes(raw_exe, dest_dir, progress_cb)
            return ExtractedSummary("ISO", edition, dest_dir, count, nbytes)
        if low.endswith(".exe"):
            edition = "Shareware" if "sw" in os.path.basename(low) else "Full Version"
            with open(src, "rb") as fh:
                raw_exe = fh.read()
            count, nbytes = extract_wise_installer_bytes(raw_exe, dest_dir, progress_cb)
            return ExtractedSummary("Wise Installer", edition, dest_dir, count, nbytes)
        raise ExtractionError(f"Unsupported file type: {src}")

    if is_valid_game_dir(src):
        os.makedirs(dest_dir, exist_ok=True)
        if os.path.realpath(src) != os.path.realpath(dest_dir):
            shutil.copytree(src, dest_dir, dirs_exist_ok=True)
        files = sum(len(fs) for _, _, fs in os.walk(dest_dir))
        nbytes = sum(
            os.path.getsize(os.path.join(r, f))
            for r, _, fs in os.walk(dest_dir)
            for f in fs
        )
        return ExtractedSummary("Installed Folder", "Existing Install", dest_dir, files, nbytes)

    found = _find_installer_in_dir(src)
    if found:
        edition, exe_path = found
        with open(exe_path, "rb") as fh:
            raw_exe = fh.read()
        count, nbytes = extract_wise_installer_bytes(raw_exe, dest_dir, progress_cb)
        return ExtractedSummary("CD Folder", edition, dest_dir, count, nbytes)

    raise ExtractionError(
        f"No netWAR installation or Wise installer found in: {src}"
    )
