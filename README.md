# netWAR Revival

An open-source revival server, zero-sudo WinSock hostname redirector, pure-Python CD/ISO installer extractor, and cross-platform launcher (with Apple-notarized macOS `.app`/`.dmg` and standalone Windows `.exe`/`.zip` builders) compatible with **netWAR (1997)**.

> **Legal Notice:** This repository contains **zero** copyrighted game binaries, installers, artwork, maps, or assets from *netWAR* (1997). Users must supply their own legally obtained copy of the game (retail CD, `netWAR.iso`, standalone `netWAR_ret.EXE` / `netWARSW.EXE`, or an already-installed `netWAR` folder). *netWAR* is a trademark of its respective owners; this project is an unofficial interoperability revival effort and is not affiliated with Headland Digital Media, Semi Logic Entertainment, or Red Storm Entertainment.

---

## Features

1. **Revival Server Suite (`server/`):**
   - Standard-library Python 3 server replacing all three original backend services:
     - **Master RPC (`TCP 7000`):** Handshake, version check, open/auto-create login, War Zone table, chat channel list, user stats persistence (`users.json`), and Top Scores.
     - **Chat (`TCP 6667`):** Supports Microsoft `Chatsock.dll` MIC binary mode (`MODE ISMIC` -> `YESMIC`) as well as standard RFC 1459 IRC fallback.
     - **Arena (`TCP 1332` + `UDP 1331`):** 5 arenas (Mayhem, Deathmatch, Team Battle, Basic Training), lobby matchmaking, in-game chat routing (`0x69`), real-time UDP `0x6B` entity relay, `0x4A` clock sync, and optional AI bots (0–8, per-arena, navmap-aware, shoot, take damage, drop and collect health packs, mode-aware: free-for-all in Mayhem/Deathmatch, balanced teams with allies that stay near you in Team Battle, passive targets in Training; `--bot-skill mixed|rookie|regular|veteran`).
2. **Zero-Sudo WinSock Redirect Shim (`shim/`):**
   - 32-bit `wsock32.dll` proxy compiled via MinGW-w64 that preserves all WinSock 1.1 ordinal exports and redirects `mw.oln.headland-media.com` and `chat.net-wars.com` to `NETWAR_SERVER_IP` (default `127.0.0.1`) without modifying `/etc/hosts` or requiring admin privileges.
3. **Pure-Python Wise Installer Extractor (`runner/extractor.py`):**
   - Extracts `netWAR` directly from `netWAR.iso`, a mounted CD folder, standalone `netWAR_ret.EXE` / `netWARSW.EXE` (bypassing 16-bit Windows setup), or validates an existing installation folder.
4. **Launcher & Packaging (`runner/launcher.py`, `scripts/`):**
   - Tkinter GUI + CLI launcher with Solo/Local Host mode (embedded server) and Remote Server mode.
   - macOS builder (`scripts/build_macos_app.sh` + `scripts/notarize_macos_app.sh`) bundles Wine WoW64 and `cnc-ddraw` into a self-contained, Developer ID-signed and Apple-notarized `netWAR.app` / `.dmg`.
   - Windows builder (`scripts/build_windows_app.ps1`) bundles Python, Tkinter, `wsock32.dll`, and `cnc-ddraw` into a standalone portable `netWAR.exe` `.zip`.

---

## Quick Start

### Option A: Download Prebuilt App (Recommended)
Grab the latest release from **[GitHub Releases](https://github.com/linguanostra/netwar-revival/releases/latest)**:

- **macOS (12+, Apple-Notarized):**
  1. Download `netWAR-*-macos.dmg`, open it, and drag **netWAR** into **Applications**.
  2. Launch **netWAR**, select your `netWAR.iso` (or CD / installer / game folder) in the first-run setup, and click **Launch netWAR**.
- **Windows (10 / 11, Standalone Portable ZIP):**
  1. Download `netWAR-*-windows.zip` and extract it (no Python installation required).
  2. Run `netWAR\netWAR.exe` (if Windows SmartScreen prompts *"Windows protected your PC"*, click **More info → Run anyway**), select your `netWAR.iso` / CD / installer / game folder, and click **Launch netWAR**.

### Option B: Run via CLI (macOS / Linux / Windows)
```bash
# Extract your own copy of the game
python3 runner/launcher.py --extract /path/to/netWAR.iso

# Launch with the saved settings (defaults: 5 bots, mixed skill); flags override them
python3 runner/launcher.py --bots 6 --bot-skill veteran
```

### Protocol capture (for AI-bot work)
```bash
python3 runner/launcher.py --trace        # embedded server writes <data-dir>/trace.jsonl
python3 server/netwar_server.py --trace trace.jsonl   # standalone server
python3 server/decode_trace.py trace.jsonl --map city_v1
```

### Option C: Run Standalone Revival Server
```bash
python3 server/netwar_server.py --bind 0.0.0.0 --advertise-ip <YOUR_LAN_OR_PUBLIC_IP> --bots 3
```

### Option D: Build from Source (macOS & Windows)

#### macOS `.app` / Notarized `.dmg`
1. Compile the WinSock shim (requires `i686-w64-mingw32-gcc`, e.g. `brew install mingw-w64`):
   ```bash
   make -C shim
   ```
2. Build the self-contained macOS bundle (downloads Wine WoW64 + `cnc-ddraw` into `build/cache/`):
   ```bash
   ./scripts/build_macos_app.sh
   ```
3. *(Optional)* Sign, Apple-notarize, staple, and package `dist/netWAR-<version>-macos.dmg`:
   ```bash
   NOTARY_PROFILE=notarytool-profile ./scripts/notarize_macos_app.sh
   ```

#### Windows Portable `.exe`
Requires Python 3.12+ with PyInstaller (`pip install pyinstaller`) and 32-bit MinGW-w64 (`i686-w64-mingw32-gcc` or MSYS2 MINGW32 `gcc`) to build `shim\wsock32.dll`:
```powershell
pwsh -File scripts/build_windows_app.ps1 -Version 1.0.0
```

---

## Bot settings
In the launcher window (Solo / Local Server mode) choose **AI Bots** (0–8, default 5) and **Bot skill**
(`mixed` default, `rookie`, `regular`, `veteran`). The choice is saved in `launcher_config.json`; the
native-dialog fallback (`--no-tk`) has the same options under *Settings...*. Command-line flags
(`--bots`, `--bot-skill`) override the saved values, and the standalone server takes the same flags.

## Simulated playtests (no game needed)
`server/sim_client.py` is a scripted headless netWAR client built from captured packet layouts, and
`server/test_e2e.py` uses it against a real `ArenaServer`: it logs in, joins, aims at a bot, kills it, and checks the frag, drop, scoreboard and respawn.
```bash
python3 server/test_e2e.py
```

## Documentation & Tests
- Wire protocol specification: [`docs/PROTOCOL.md`](docs/PROTOCOL.md) and [`docs/netwar_protocol.h`](docs/netwar_protocol.h)
- Run server protocol & state tests:
  ```bash
  python3 server/test_protocol.py
  python3 server/test_phase0.py
  ```
- Run Wise extractor & launcher tests:
  ```bash
  python3 runner/test_extractor.py
  python3 runner/test_launcher_config.py
  ```
