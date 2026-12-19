import logging
import socket
import threading

import pystray
from PIL import Image, ImageDraw

log = logging.getLogger("tray")


def _make_icon(color):
    from pathlib import Path
    import sys

    s = 128
    base_dir = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    logo_path = base_dir / "app_logo.png"
    img = None
    if logo_path.is_file():
        try:
            img = Image.open(logo_path).convert("RGBA").resize((s, s), Image.Resampling.LANCZOS)
        except Exception:
            img = None
    if img is None:
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        d0 = ImageDraw.Draw(img)
        ring0 = "#86EFAC" if color == "green" else "#94A3B8"
        d0.rounded_rectangle((8, 8, s - 8, s - 8), radius=30, fill="#0F172A", outline=ring0, width=6)
        d0.rounded_rectangle((38, 24, s - 38, s - 24), radius=12, fill="#1E293B", outline="#F8FAFC", width=4)

    d = ImageDraw.Draw(img)
    dot_fill = "#22C55E" if color == "green" else "#94A3B8"
    d.ellipse((s - 46, s - 46, s - 4, s - 4), fill="#0B1120", outline="#FFFFFF", width=4)
    d.ellipse((s - 39, s - 39, s - 11, s - 11), fill=dot_fill)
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
    Windows system tray controller with live status, quick navigation, pairing PIN popup, and notifications.
    """

    def __init__(
        self,
        on_quit,
        on_open_app=None,
        get_pin=None,
        on_show_pin=None,
        on_toggle_ai=None,
        get_ai_state=None,
        on_stop_ai=None,
        on_toggle_voice=None,
        get_voice_state=None,
        on_push_to_talk=None,
        get_ai_mismatch=None,
        **_legacy,
    ):
        self._idle_icon = _make_icon("gray")
        self._active_icon = _make_icon("green")
        self._on_quit = on_quit
        self._on_open_app = on_open_app
        self._get_pin = get_pin
        self._on_show_pin = on_show_pin
        self._on_toggle_ai = on_toggle_ai
        self._get_ai_state = get_ai_state
        self._on_stop_ai = on_stop_ai
        self._on_toggle_voice = on_toggle_voice
        self._get_voice_state = get_voice_state
        self._on_push_to_talk = on_push_to_talk
        self._get_ai_mismatch = get_ai_mismatch
        self._connected = False
        self._device_name = ""
        self._relay_state = "Disabled"
        self._last_notify_view = "dashboard"
        self.icon = pystray.Icon(
            "RemotePCAgent",
            self._idle_icon,
            self._build_title(),
            menu=pystray.Menu(
                pystray.MenuItem("PC Agent", None, enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(self._status_line, None, enabled=False),
                pystray.MenuItem(self._device_line, None, enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Open Dashboard", lambda i, it: self._open_app("dashboard"), default=True),
                pystray.MenuItem("Open Assistant", lambda i, it: self._open_app("assistant")),
                pystray.MenuItem("Open Phone Link", lambda i, it: self._open_app("phone")),
                pystray.MenuItem("Open Messages", lambda i, it: self._open_app("messages")),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem(
                    self._ai_line,
                    pystray.Menu(
                        pystray.MenuItem("Toggle On/Off (1 hour)", lambda i, it: self._toggle_ai(None)),
                        pystray.MenuItem("Turn On · 15 min", lambda i, it: self._toggle_ai(15)),
                        pystray.MenuItem("Turn On · 1 hour", lambda i, it: self._toggle_ai(60)),
                        pystray.MenuItem("Turn On · Until off", lambda i, it: self._toggle_ai(0)),
                        pystray.MenuItem("Turn Off", lambda i, it: self._toggle_ai(-1)),
                    ),
                ),
                pystray.MenuItem(self._ai_mismatch_line, lambda i, it: self._open_app("devices")),
                pystray.MenuItem(self._voice_line, self._toggle_voice),
                pystray.MenuItem("Talk Now (Push-to-Talk)", self._push_to_talk),
                pystray.MenuItem("Stop Assistant", self._stop_ai),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Connection Details", lambda i, it: self._open_app("pairing")),
                pystray.MenuItem(self._pin_line, self._show_pin),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Settings", lambda i, it: self._open_app("settings")),
                pystray.MenuItem("Quit", self._quit),
            ),
        )
        self._install_win32_notify_hook()

    def _install_win32_notify_hook(self):
        """Route Windows toast/balloon clicks (NIN_BALLOONUSERCLICK) and tray double/key clicks to app restore."""
        orig = getattr(self.icon, "_on_notify", None)
        if not callable(orig):
            return

        def _wrapped_on_notify(wparam, lparam):
            msg = int(lparam) & 0xFFFF
            if msg == 0x0405:  # NIN_BALLOONUSERCLICK
                self._open_app(self._last_notify_view or "dashboard")
                return
            if msg in (0x0400, 0x0401, 0x0203):  # NIN_SELECT, NIN_KEYSELECT, WM_LBUTTONDBLCLK
                self._open_app("dashboard")
                return
            return orig(wparam, lparam)

        self.icon._on_notify = _wrapped_on_notify
        handlers = getattr(self.icon, "_message_handlers", None)
        if isinstance(handlers, dict):
            try:
                from pystray import _util
                wm_notify = getattr(getattr(_util, "win32", None), "WM_NOTIFY", None)
                if wm_notify is not None and wm_notify in handlers:
                    handlers[wm_notify] = _wrapped_on_notify
                for k, v in list(handlers.items()):
                    if v == orig:
                        handlers[k] = _wrapped_on_notify
            except Exception:
                for k, v in list(handlers.items()):
                    if v == orig:
                        handlers[k] = _wrapped_on_notify

    def _status_line(self, _item=None) -> str:
        return "● Connected" if self._connected else "○ Disconnected"

    def _device_line(self, _item=None) -> str:
        if self._connected and self._device_name:
            return f"Device: {self._device_name}"
        return f"Relay: {self._relay_state}" if self._relay_state and self._relay_state != "Disabled" else "Device: None"

    def _pin_line(self, _item=None) -> str:
        # Never expose the pairing PIN in the tray menu label (visible over lock/screen-share).
        return "Show pairing PIN…"

    def _mismatch_summary(self) -> dict | None:
        if self._get_ai_mismatch is None:
            return None
        try:
            res = self._get_ai_mismatch()
            if isinstance(res, dict) and res.get("mismatch"):
                return res
        except Exception:
            pass
        return None

    def _ai_mismatch_line(self, _item=None) -> str:
        mm = self._mismatch_summary()
        if mm:
            names = [str(d.get("name") or "Phone") for d in (mm.get("devices") or [])]
            who = ", ".join(names[:2]) or "Phone"
            return f"⚠ AI Control OFF for {who} — Open Devices"
        return "✓ Phone AI Control OK"

    def _build_title(self) -> str:
        if self._connected and self._device_name:
            base = f"PC Agent — Connected ({self._device_name[:24]})"
        elif self._connected:
            base = "PC Agent — Connected"
        else:
            base = "PC Agent — Disconnected (Idle)"
        mm = self._mismatch_summary()
        if mm:
            return f"{base} · {self._ai_line()} · ⚠ Phone AI Control OFF"
        return f"{base} · {self._ai_line()}"

    def update_menu(self):
        try:
            self.icon.title = self._build_title()
            self.icon.update_menu()
        except Exception:
            pass

    def set_connected(self, connected: bool, device_name: str = ""):
        self._connected = bool(connected)
        self._device_name = str(device_name or "") if connected else ""
        try:
            self.icon.icon = self._active_icon if connected else self._idle_icon
            self.icon.title = self._build_title()
            self.icon.update_menu()
        except Exception:
            log.exception("tray update failed")

    def set_relay_status(self, state: str):
        self._relay_state = state
        self.update_menu()

    def notify(self, title: str, message: str, view: str | None = None):
        if view:
            self._last_notify_view = str(view)
        try:
            from assistant.otp import mask_otp_text

            safe_title = mask_otp_text(title or "PC Agent")[:80]
            safe_msg = mask_otp_text(message or "")[:200]
            self.icon.notify(safe_msg, safe_title)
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

    def _open_app(self, view: str | None = None, *_args):
        if self._on_open_app is not None:
            try:
                if view is None:
                    self._on_open_app()
                else:
                    try:
                        self._on_open_app(view)
                    except TypeError:
                        self._on_open_app()
            except Exception:
                log.exception("cannot open PC Agent window")

    def _show_pin(self, icon=None, item=None):
        if self._on_show_pin is not None:
            try:
                self._on_show_pin()
                return
            except Exception:
                log.exception("show pin failed")
        self._open_app("pairing")

    def _ai_line(self, _item=None) -> str:
        if self._get_ai_state is not None:
            try:
                st = self._get_ai_state() or {}
                if st.get("enabled"):
                    rem = st.get("remaining_s")
                    return (
                        f"AI Control: ON ({max(1, (int(rem) + 59) // 60)}m left)"
                        if rem is not None
                        else "AI Control: ON (Until turned off)"
                    )
            except Exception:
                pass
        return "AI Control: OFF"

    def _toggle_ai(self, minutes: int | None = None):
        if self._on_toggle_ai is not None:
            try:
                self._on_toggle_ai(minutes)
                self.update_menu()
            except Exception:
                log.exception("toggle AI failed")

    def _stop_ai(self, icon=None, item=None):
        if self._on_stop_ai is not None:
            try:
                self._on_stop_ai()
            except Exception:
                log.exception("stop AI failed")

    def _voice_line(self, _item=None) -> str:
        if self._get_voice_state is not None:
            try:
                st = self._get_voice_state() or {}
                if st.get("muted"):
                    return "Voice Wake: Muted"
                if st.get("listening"):
                    st_name = str(st.get("state") or "").strip()
                    label = "Listening" if st_name in ("", "idle") else st_name.title()
                    return f"Voice Wake: {label}"
            except Exception:
                pass
        return "Voice Wake: Off"

    def _toggle_voice(self, icon=None, item=None):
        if self._on_toggle_voice is not None:
            try:
                self._on_toggle_voice()
                self.update_menu()
            except Exception:
                log.exception("toggle voice failed")

    def _push_to_talk(self, icon=None, item=None):
        if self._on_push_to_talk is not None:
            try:
                self._on_push_to_talk()
                self.update_menu()
            except Exception:
                log.exception("push-to-talk failed")

    def _quit(self, icon=None, item=None):
        self._on_quit()
