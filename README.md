# Remote PC Agent (Windows)

## Setup

1. Install Python 3.10+.
2. In PowerShell, in this folder:
   ```
   pip install -r requirements.txt
   python agent.py
   ```
3. Windows Firewall prompts the first time — **Allow access** (private networks is enough).
   This opens TCP 8765 (control) and UDP 54545 (auto-discovery).
4. Open **Pairing** in the app window or click tray icon → **Show pairing PIN…** to open the 2-minute pairing reveal window (needed when running without opening the dashboard).

## Connecting from your phone

1. Phone and PC must reach each other: same Wi-Fi, the PC's Mobile Hotspot, or any
   hotspot both are on.
2. Android app → **Scan for PC** (or type the PC's IPv4 from `ipconfig`).
3. Enter the PIN → **Pair**. The phone saves a token and reconnects automatically after that.

## Security notes (personal-use design)

- Only a hash of each paired token is stored, in `%USERPROFILE%\.remote_pc_agent.json`.
- 5 wrong PINs in a row → pairing locks for 5 minutes and the PIN changes.
- Traffic is plain `ws://` — fine on your own home network/hotspot, **don't use on public Wi-Fi**.
- Tray icon: gray = idle, green = phone connected (a notification pops up on connect).
  Tray menu: **Revoke all paired phones** (also kicks any live session), **Quit** (really stops the agent).
- Log: `%USERPROFILE%\.remote_pc_agent.log` (useful when running without a console).
- Windows limitation: UAC prompts, the lock screen, and elevated windows can't be seen or
  controlled unless the agent itself runs as Administrator.

## Running on startup (after reboot / login)

Run `install_startup.ps1` in PowerShell to register the `RemotePCAgent` Windows Task Scheduler task:

```powershell
powershell -ExecutionPolicy Bypass -File .\install_startup.ps1
```

- Starts automatically whenever you **log into Windows** (`-AtLogOn`, even on laptop battery, with auto-restart on failure). Note that after a fresh reboot, the agent is not reachable until a user logs in (unless `install_system_service.ps1` handles Lock Screen / `Winlogon`).
- To enable **Lock Screen (`Win+L`) capture and remote Windows PIN unlock**, run `install_system_service.ps1` once as Administrator (`NT AUTHORITY\SYSTEM` `-AtStartup` task installed to `%ProgramData%\RemotePC`).
- Run `uninstall_startup.ps1` (or `uninstall_system_service.ps1`) to remove them.
- Note: Software cannot run while the laptop is completely powered off; to power on/wake the laptop remotely, enable **Wake-on-LAN** in BIOS/NIC settings and use **Wake PC (WoL)** in the Android app (works reliably from Sleep, and from Shutdown on Ethernet when BIOS WoL is enabled and Windows Fast Startup is off).

## Connecting over the Internet

Two options (both work with automatic LAN-first, Internet-fallback switching in the Android app):

1. **Cloud / Self-hosted Relay (`relay_server.py`)** — works behind any router/NAT without port forwarding:
   - Host `relay_server.py` on any VPS or PaaS (e.g. Render, Railway, Fly.io; listens on `PORT` env var, default `8766`, supports `wss://` behind TLS).
   - **Recommended hardening after registering your PC:**
     - Persist registered PC hashes with `RELAY_SECRETS_FILE` (defaults to `relay_secrets.json` when writable) or seed them via `RELAY_SEED_SECRETS=<pc_id>=<relay_seed_hash>` (printed by `agent.py` at startup) on stateless hosts such as Render free tier.
     - Set `RELAY_ALLOW_NEW_IDS=0` once your PC(s) are registered so strangers cannot claim new `pc_id`s after a restart.
     - Set `RELAY_KEY` on both the relay and PC (`$env:RELAY_KEY=...`) to block unauthorized hosts from registering.
     - Paired clients automatically prove authorization on `relay_connect` with a nonced HMAC (`relay_client_key`) shared during pairing; unauthenticated `relay_connect` is only allowed while the host's 2-minute **Pairing Mode** window is open.
   - On the PC: tray icon → **Configure Internet Relay...** → enter `wss://your-relay-host` (or set `REMOTE_PC_RELAY_URL`).
    - Pair once on LAN (or via Relay while **Pairing Mode** is open, using the **PC ID** shown on the **Pairing** page / tray → **Connection Details**).
2. **Direct Tunnel / VPN (`wss://` or `ws://`)**:
   - Run Tailscale, a Cloudflare Tunnel (`cloudflared tunnel ...`), or a WireGuard VPN, and enter the `wss://` / `ws://` URL in the Android app's **Internet Setup**.

## Features

- Live screen view (JPEG with quality/resolution presets; unchanged screens aren't re-sent) + live cursor tracking & multi-monitor switching
- Mouse & Keyboard input (Touch/Trackpad, pinch-to-zoom, drag toggle, non-English text, sticky Ctrl/Alt/Shift modifiers, shortcuts)
- Bidirectional file transfer:
  - Phone → PC uploads to `%USERPROFILE%\Documents\Remote PC` (arrives as `.part`, renamed on completion, up to 2 GB)
  - PC → Phone file browser & downloads, folder creation, rename, and soft delete to Windows Recycle Bin
- PC monitoring & quick tools: CPU/RAM/GPU/disk/battery/temp stats, running process Task Manager (with confirmation & critical-process protection), installed app launcher, startup inspection, Keep-Awake toggle, quick power actions, and assistant queries
- WASAPI PC audio streaming (PC → Phone playback)
- Android Notification Mirroring (via Android Notification Listener while app is active)
- Bidirectional clipboard synchronization
- Mobile Control (`mobile_viewer.py` / `start_mobile_viewer.bat`): control a paired Android phone from Windows (via Accessibility/Screen-Share over LAN/Relay or USB/Wireless ADB)
- Auto-discovery on LAN/hotspot
- **Phone Link** (tray icon -> **Open Phone Link...**), Link to Windows style, over the same paired connection:
  - **Phone**: battery, network, sound mode, Do Not Disturb; **Ring my phone** (plays at full volume for up to 60 s).
  - **Messages**: conversation list, read, send texts from the PC, desktop toast for incoming texts.
  - **Calls**: call log, live incoming-call banner and toast, answer / reject / dial from the PC.
  - **Photos**: recent photo thumbnails; send any photo to `Documents\Remote PC`.
  - Each feature is switched on in the phone app (**Settings > Phone Link**), which also asks for the Android permission it needs. Needs `tkinter` (included with the standard python.org installer).
  - Protocol and state live in `phone_link.py` (tested in `tests/test_phone_link.py`); the window is `phone_link_ui.py`.
- **AI Voice & Screen Assistant (`assistant/`)**:
  - Opt-in Master Switch (default OFF; timed sessions never persist `enabled=True`), per-device `ai_control` and `Drive Mode` permissions (default OFF with mismatch surfacing across Assistant, Quick Command Bar, Tray, and Phone), `dry-run` / `guide` / `background` / `drive` modes, safety gate (`R0`–`R3`), Esc×2 & human-takeover kill switch, Win32 click-through overlay (`WindowsOverlay`), and offline local wake (`WindowsSpeechWakeEngine` / `OpenWakeWordEngine`).
  - Shared protocol schema and fixtures live in `protocol/assistant-protocol.v1.json` and `protocol/fixtures/`. See `docs/ARCHITECTURE.md`, `docs/VERIFIED_FACTS.md`, and `docs/BASELINE.md`.

## Mobile Host & `WRITE_SECURE_SETTINGS`

`WRITE_SECURE_SETTINGS` in the Android manifest is used exclusively by `MobileHostRuntime.ensureWirelessAdbOnWifi()` to keep `adb_wifi_enabled=1` turned on when your phone connects to trusted Wi-Fi (so continuous Wireless ADB survives disconnects without manually toggling Developer Options).
- It is **completely optional** — normal PC control and non-ADB Phone Host control work without it.
- Android never prompts for this permission in UI; if you want continuous Wireless ADB re-enablement, grant it once via ADB:
  ```powershell
  adb shell pm grant com.example.remotepc android.permission.WRITE_SECURE_SETTINGS
  ```
  (`MobileViewer` → **ADB Mode** can run this grant automatically once connected.)

## Not included

Bluetooth fallback, hardware H.264/WebRTC video encoding.
