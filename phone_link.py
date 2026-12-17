"""
Phone Link hub (PC side): the Link to Windows style features for a paired Android phone.

The phone pushes status, incoming texts and call state over the normal authenticated agent
session, and answers the `link_*` requests this hub sends back down the same connection.
This module only keeps state and routes messages; it has no UI and no network code of its own,
so it can be tested without Windows. The window lives in phone_link_ui.py.

Protocol (JSON over the existing session):
  PC -> phone : link_get_status, link_find_phone{on}, link_set_dnd{on},
                link_sms_threads{limit}, link_sms_thread{address,limit}, link_sms_send{to,body,req},
                link_calls_recent{limit}, link_call_action{action,number},
                link_photos_recent{limit}, link_photo_thumb{id}, link_photo_send{id}
  phone -> PC : link_status, link_sms_threads, link_sms_thread, link_sms_result, link_sms_incoming,
                link_calls, link_call_state, link_call_result, link_photos, link_photo_thumb,
                link_action_result, link_error
"""
from __future__ import annotations

import base64
import binascii
import re
import threading
import time
from typing import Callable

_OTP_CTX_RE = re.compile(
    r"\b(?:otp|one[\s-]*time|verification|verify|code|passcode|pin|2fa|auth|login)\b",
    re.IGNORECASE,
)
_OTP_DIGITS_RE = re.compile(r"\b\d{4,8}\b|\b\d{3}[\s-]\d{3}\b")


def mask_otp_codes(text: str) -> str:
    """Masks 4-8 digit OTP/verification codes in chat previews & notifications."""
    raw = str(text or "")
    if not raw or not _OTP_CTX_RE.search(raw):
        return raw
    return _OTP_DIGITS_RE.sub(lambda m: "•" * len(m.group(0)), raw)

MAX_THUMBS = 200
CALL_ACTIONS = {"answer", "reject", "end", "dial"}


class PhoneLinkHub:
    def __init__(self):
        self._lock = threading.RLock()
        self._sender: Callable[[dict], bool] | None = None
        self._notifier: Callable[[str, str], None] | None = None
        self._listeners: list[Callable[[str], None]] = []
        self.connected = False
        self.device_id: str | None = None
        self.status: dict = {}
        self.threads: list[dict] = []
        self.messages: dict[str, list[dict]] = {}   # address -> messages (oldest first)
        self.calls: list[dict] = []
        self.call_state: dict = {"state": "idle", "number": "", "name": ""}
        self.photos: list[dict] = []
        self.thumbs: dict[int, bytes] = {}           # photo id -> JPEG bytes
        self.last_error: dict[str, str] = {}         # feature -> reason ("disabled" / "permission" / text)
        self.last_result: dict = {}                  # last link_action_result / sms / call result
        self.unread_incoming = 0

    # ------------------------------------------------------------------ wiring

    def set_sender(self, fn: Callable[[dict], bool] | None):
        """fn(message) -> True when handed to a connected phone. Must be thread-safe."""
        self._sender = fn

    def set_notifier(self, fn: Callable[[str, str], None] | None):
        """fn(title, body) shows a desktop toast."""
        self._notifier = fn

    def add_listener(self, cb: Callable[[str], None]):
        with self._lock:
            if cb not in self._listeners:
                self._listeners.append(cb)

    def remove_listener(self, cb: Callable[[str], None]):
        with self._lock:
            if cb in self._listeners:
                self._listeners.remove(cb)

    def _emit(self, event: str):
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(event)
            except Exception:
                pass

    def _toast(self, title: str, body: str):
        fn = self._notifier
        if fn is not None:
            try:
                fn(title[:80], body[:200])
            except Exception:
                pass

    # ------------------------------------------------------------------ connection state

    def on_connect(self, device_id: str | None):
        with self._lock:
            self.connected = True
            self.device_id = device_id
            self.last_error.clear()
        self._emit("connection")
        self.request({"type": "link_get_status"})

    def on_disconnect(self):
        with self._lock:
            self.connected = False
            self.call_state = {"state": "idle", "number": "", "name": ""}
            self.status = dict(self.status, finding=False)
        self._emit("connection")

    # ------------------------------------------------------------------ requests (PC -> phone)

    def request(self, msg: dict) -> bool:
        fn = self._sender
        if fn is None or not self.connected:
            return False
        try:
            return bool(fn(msg))
        except Exception:
            return False

    def refresh_status(self) -> bool:
        return self.request({"type": "link_get_status"})

    def find_phone(self, on: bool = True) -> bool:
        return self.request({"type": "link_find_phone", "on": bool(on)})

    def set_dnd(self, on: bool) -> bool:
        return self.request({"type": "link_set_dnd", "on": bool(on)})

    def load_sms_threads(self, limit: int = 40) -> bool:
        return self.request({"type": "link_sms_threads", "limit": int(limit)})

    def load_sms_thread(self, address: str, limit: int = 60) -> bool:
        return self.request({"type": "link_sms_thread", "address": str(address), "limit": int(limit)})

    def send_sms(self, to: str, body: str) -> bool:
        to = (to or "").strip()
        body = (body or "").strip()
        if not to or not body:
            return False
        req = f"{int(time.time() * 1000)}"
        ok = self.request({"type": "link_sms_send", "to": to, "body": body, "req": req})
        if ok:
            # Local echo: Android does not store texts sent by non-default SMS apps in its inbox.
            with self._lock:
                self.messages.setdefault(to, []).append(
                    {"id": -int(req) % 10**9, "body": body, "date": int(time.time() * 1000), "out": True, "pending": True}
                )
            self._emit("sms_thread")
        return ok

    def load_calls(self, limit: int = 40) -> bool:
        return self.request({"type": "link_calls_recent", "limit": int(limit)})

    def call_action(self, action: str, number: str = "") -> bool:
        if action not in CALL_ACTIONS:
            return False
        if action == "dial" and not number.strip():
            return False
        return self.request({"type": "link_call_action", "action": action, "number": number.strip()})

    def load_photos(self, limit: int = 30) -> bool:
        return self.request({"type": "link_photos_recent", "limit": int(limit)})

    def request_thumb(self, photo_id: int) -> bool:
        if photo_id in self.thumbs:
            return True
        return self.request({"type": "link_photo_thumb", "id": int(photo_id)})

    def send_photo_to_pc(self, photo_id: int) -> bool:
        return self.request({"type": "link_photo_send", "id": int(photo_id)})

    # ------------------------------------------------------------------ messages (phone -> PC)

    def handle_message(self, data: dict) -> bool:
        """Processes one message from the phone. Returns True when it was a link_* message."""
        t = data.get("type")
        if not isinstance(t, str) or not t.startswith("link_"):
            return False
        handler = getattr(self, "_on_" + t[len("link_"):], None)
        if handler is not None:
            handler(data)
        return True

    def _on_status(self, d: dict):
        keys = ("model", "android", "battery", "charging", "network", "ringer", "dnd", "dnd_access", "finding", "features")
        with self._lock:
            self.status = {k: d[k] for k in keys if k in d}
        self._emit("status")

    def _on_sms_threads(self, d: dict):
        threads = [t for t in d.get("threads", []) if isinstance(t, dict) and t.get("address")]
        with self._lock:
            self.threads = threads
            self.last_error.pop("sms", None)
        self._emit("sms_threads")

    def _on_sms_thread(self, d: dict):
        addr = str(d.get("address", ""))
        msgs = [m for m in d.get("messages", []) if isinstance(m, dict)]
        if not addr:
            return
        with self._lock:
            self.messages[addr] = msgs
        self._emit("sms_thread")

    def _on_sms_incoming(self, d: dict):
        addr = str(d.get("address", "Unknown"))
        name = str(d.get("name", "")) or addr
        body = str(d.get("body", ""))
        msg = {"id": 0, "body": body, "date": int(d.get("date") or time.time() * 1000), "out": False}
        with self._lock:
            self.messages.setdefault(addr, []).append(msg)
            self.unread_incoming += 1
            for t in self.threads:
                if t.get("address") == addr:
                    t["snippet"], t["date"], t["unread"] = body[:120], msg["date"], int(t.get("unread", 0)) + 1
                    break
            else:
                self.threads.insert(0, {"address": addr, "name": str(d.get("name", "")), "snippet": body[:120],
                                        "date": msg["date"], "unread": 1, "out": False})
        self._toast(f"Message from {name}", mask_otp_codes(body))
        self._emit("sms_thread")
        self._emit("sms_threads")

    def _on_sms_result(self, d: dict):
        with self._lock:
            self.last_result = {"kind": "sms", "ok": bool(d.get("ok")), "error": str(d.get("error", ""))}
            if not d.get("ok"):
                to = str(d.get("to", ""))
                for m in self.messages.get(to, []):
                    if m.get("pending"):
                        m["failed"] = True
            for msgs in self.messages.values():
                for m in msgs:
                    m.pop("pending", None)
        self._emit("result")
        self._emit("sms_thread")

    def _on_calls(self, d: dict):
        with self._lock:
            self.calls = [c for c in d.get("calls", []) if isinstance(c, dict)]
            self.last_error.pop("calls", None)
        self._emit("calls")

    def _on_call_state(self, d: dict):
        state = str(d.get("state", "idle"))
        number = str(d.get("number", ""))
        name = str(d.get("name", ""))
        with self._lock:
            prev = self.call_state.get("state")
            # Keep the number/name we learned while ringing when the state moves to offhook/idle.
            if state != "ringing" and not number:
                number, name = self.call_state.get("number", ""), self.call_state.get("name", "")
            self.call_state = {"state": state, "number": number, "name": name}
        if state == "ringing" and prev != "ringing":
            self._toast("Incoming call", name or number or "Unknown caller")
        self._emit("call_state")
        if state == "idle" and prev in ("ringing", "offhook"):
            self.load_calls()

    def _on_call_result(self, d: dict):
        with self._lock:
            self.last_result = {"kind": "call", "ok": bool(d.get("ok")), "error": str(d.get("error", "")),
                                "action": str(d.get("action", ""))}
        self._emit("result")

    def _on_photos(self, d: dict):
        photos = [p for p in d.get("photos", []) if isinstance(p, dict) and isinstance(p.get("id"), int)]
        with self._lock:
            self.photos = photos
            self.last_error.pop("photos", None)
        self._emit("photos")

    def _on_photo_thumb(self, d: dict):
        pid = d.get("id")
        try:
            raw = base64.b64decode(str(d.get("data", "")), validate=True)
        except (binascii.Error, ValueError):
            return
        if not isinstance(pid, int) or not raw:
            return
        with self._lock:
            if len(self.thumbs) >= MAX_THUMBS:
                self.thumbs.pop(next(iter(self.thumbs)))
            self.thumbs[pid] = raw
        self._emit("thumb")

    def _on_action_result(self, d: dict):
        with self._lock:
            self.last_result = {"kind": str(d.get("action", "")), "ok": bool(d.get("ok")),
                                "error": str(d.get("error", "")), "on": d.get("on"), "name": d.get("name", "")}
            if d.get("action") == "find_phone" and d.get("ok"):
                self.status["finding"] = bool(d.get("on"))
            if d.get("action") == "dnd" and d.get("ok"):
                self.status["dnd"] = bool(d.get("on"))
        self._emit("result")
        self._emit("status")

    def _on_error(self, d: dict):
        feature = str(d.get("feature", "status"))
        with self._lock:
            self.last_error[feature] = str(d.get("error", "failed"))
        self._emit("error")


hub = PhoneLinkHub()
