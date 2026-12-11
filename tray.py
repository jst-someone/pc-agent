import logging
import socket
import threading

import pystray
from PIL import Image, ImageDraw

log = logging.getLogger("tray")


def _make_icon(color):
    s = 128
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    fill = "#22C55E" if color == "green" else "#475569"
    ring = "#86EFAC" if color == "green" else "#94A3B8"
    d.rounded_rectangle((8, 8, s - 8, s - 8), radius=30, fill="#0F172A", outline=ring, width=6)
    d.rounded_rectangle((38, 24, s - 38, s - 24), radius=12, fill="#1E293B", outline="#F8FAFC", width=4)
    d.ellipse((s // 2 - 14, s // 2 - 14, s // 2 + 14, s // 2 + 14), fill=fill)
    return img.resize((64, 64), Image.Resampling.LANCZOS)


def _local_ips() -> list[str]:
    ips = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            primary = s.getsockname()[0]
            if primary and not primary.startswith("127."):
                ips.append(primary)
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


class TrayIcon:
    """
    Minimal status tray indicator (Idle vs Session on).
    Pressing/clicking the tray icon opens the PC Helper Windows app.
    """

    def __init__(self, on_quit, on_open_app=None, **_legacy):
        self._idle_icon = _make_icon("gray")
        self._active_icon = _make_icon("green")
        self._on_quit = on_quit
        self._on_open_app = on_open_app
        self._connected = False
        self._relay_state = "Disabled"
        self.icon = pystray.Icon(
            "RemotePCAgent",
            self._idle_icon,
            "PC Helper (Idle)",
            menu=pystray.Menu(
                pystray.MenuItem(
                    lambda item: "Status: Session on" if self._connected else "Status: Idle",
                    None,
                    enabled=False,
                ),
                pystray.MenuItem("Open PC Helper", self._open_app, default=True),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Quit", self._quit),
            ),
        )

    def update_menu(self):
        try:
            self.icon.update_menu()
        except Exception:
            pass

    def set_connected(self, connected: bool):
        self._connected = bool(connected)
        try:
            self.icon.icon = self._active_icon if connected else self._idle_icon
            self.icon.title = "PC Helper (Session on)" if connected else "PC Helper (Idle)"
            self.icon.update_menu()
        except Exception:
            log.exception("tray update failed")

    def set_relay_status(self, state: str):
        self._relay_state = state

    def notify(self, title: str, message: str):
        try:
            self.icon.notify((message or "")[:200], (title or "Mobile Notification")[:80])
        except Exception:
            log.debug("tray notify failed", exc_info=True)

    def start_in_thread(self):
        def run():
            try:
                self.icon.run()
            except Exception:
                log.exception("tray crashed")
        threading.Thread(target=run, daemon=True).start()

    def stop(self):
        try:
            self.icon.stop()
        except Exception:
            pass

    def _open_app(self, icon=None, item=None):
        if self._on_open_app is not None:
            try:
                self._on_open_app()
            except Exception:
                log.exception("cannot open PC Helper app")

    def _quit(self, icon=None, item=None):
        self._on_quit()
