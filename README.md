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
4. The console prints a 6-digit **pairing PIN**. You can also get it any time from the
   tray icon → **Show pairing PIN** (needed when running without a console).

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

## Running on startup (after reboot / shutdown)

Run `install_startup.ps1` in PowerShell to register the `RemotePCAgent` Windows Task Scheduler startup task:

```powershell
powershell -ExecutionPolicy Bypass -File .\install_startup.ps1
```

- Starts automatically on every Windows boot + login (even on laptop battery, with auto-restart on failure).
- Run `uninstall_startup.ps1` to remove it.
- Note: Software cannot run while the laptop is completely powered off; to power on/wake the laptop remotely, enable **Wake-on-LAN** in BIOS/NIC settings and use **Wake PC (WoL)** in the Android app (works reliably from Sleep, and from Shutdown on Ethernet when BIOS WoL is enabled and Windows Fast Startup is off).

## Connecting over the Internet

Two options (both work with automatic LAN-first, Internet-fallback switching in the Android app):

1. **Cloud / Self-hosted Relay (`relay_server.py`)** — works behind any router/NAT without port forwarding:
   - Host `relay_server.py` on any VPS or PaaS (e.g. Render, Railway, Fly.io; listens on `PORT` env var, default `8766`, supports `wss://` behind TLS).
   - On the PC: tray icon → **Configure Internet Relay...** → enter `wss://your-relay-host` (or set `REMOTE_PC_RELAY_URL`).
   - Pair once on LAN (or via Relay using the **PC ID** shown in tray → **Show pairing PIN & IP**).
2. **Direct Tunnel / VPN (`wss://` or `ws://`)**:
   - Run a Cloudflare Tunnel (`cloudflared tunnel ...`), Tailscale, or router port-forward, and enter the `wss://` / `ws://` URL in the Android app's **Internet Setup**.

## Features

- Live screen view (JPEG with quality/resolution presets; unchanged screens aren't re-sent)
- Live cursor tracking + multi-monitor switching
- Mouse: move, relative trackpad move, click, right-click, double-click, drag, vertical & horizontal scroll
- Keyboard: any text (including non-English characters), sticky modifiers (Ctrl/Alt/Shift), + Enter/Esc/Tab/arrows/Win and shortcuts
- Phone → PC file transfer to `%USERPROFILE%\Downloads\RemotePC_Received`
  (arrives as `.part`, renamed when complete; existing names are never overwritten; 2 GB max)
- Auto-discovery on LAN/hotspot

## Not included

Bluetooth fallback, notification mirroring, PC → phone files, hardware video (H.264).
