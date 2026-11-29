from datetime import datetime
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import socket
import time
from pathlib import Path

log = logging.getLogger("pairing")

CONFIG_PATH = Path.home() / ".remote_pc_agent.json"
MAX_FAILS = 5          # wrong PINs in a row before lockout
LOCKOUT_SECONDS = 300  # lockout length; the PIN is also replaced


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _default_pc_id() -> str:
    slug = re.sub(r"[^a-zA-Z0-9-]+", "-", socket.gethostname()).strip("-").lower()[:24] or "pc"
    return f"{slug}-{secrets.token_hex(3)}"


class PairingManager:
    """
    One-time pairing: the phone enters the PIN shown on the PC, gets a long-lived
    random token, and saves it. Only SHA-256 hashes of tokens are stored here.
    Also stores the stable pc_id, relay_secret, and optional relay_url for
    internet connectivity.
    """

    def __init__(self):
        self._fails = 0
        self._locked_until = 0.0
        self._load()
        self.current_pin = self._new_pin()

    @staticmethod
    def _new_pin() -> str:
        return f"{secrets.randbelow(10 ** 6):06d}"

    def _load(self):
        self.data = {"devices": []}
        if CONFIG_PATH.exists():
            try:
                loaded = json.loads(CONFIG_PATH.read_text())
                if isinstance(loaded, dict):
                    self.data = loaded
            except (ValueError, OSError):
                log.warning("Could not read %s; starting with no paired devices", CONFIG_PATH)

        changed = False
        devices = self.data.get("devices")
        if not isinstance(devices, list):
            devices = []
            self.data["devices"] = devices
            changed = True

        # Migrate legacy token_hashes list (no token expiry)
        legacy_hashes = self.data.pop("token_hashes", None)
        if isinstance(legacy_hashes, list) and legacy_hashes:
            existing_hashes = {d.get("hash") for d in devices if isinstance(d, dict)}
            for h in legacy_hashes:
                if isinstance(h, str) and h and h not in existing_hashes:
                    devices.append({
                        "id": h[:8],
                        "name": "Paired Phone",
                        "hash": h,
                        "paired_at": "Saved",
                    })
                    existing_hashes.add(h)
            changed = True

        if not isinstance(self.data.get("pc_id"), str) or not self.data["pc_id"]:
            self.data["pc_id"] = _default_pc_id()
            changed = True
        if not isinstance(self.data.get("relay_secret"), str) or not self.data["relay_secret"]:
            self.data["relay_secret"] = secrets.token_hex(16)
            changed = True
        if "relay_url" not in self.data:
            self.data["relay_url"] = ""
            changed = True
        if changed:
            try:
                self._save()
            except OSError:
                pass

    @property
    def pc_id(self) -> str:
        return self.data["pc_id"]

    @property
    def relay_secret(self) -> str:
        return self.data["relay_secret"]

    @property
    def relay_url(self) -> str:
        env_url = os.environ.get("REMOTE_PC_RELAY_URL", "").strip()
        if env_url:
            return env_url
        return str(self.data.get("relay_url") or "").strip()

    def set_relay_url(self, url: str):
        cleaned = (url or "").strip().rstrip("/")
        if cleaned and not (cleaned.startswith("ws://") or cleaned.startswith("wss://")):
            if cleaned.startswith("https://"):
                cleaned = "wss://" + cleaned[len("https://"):]
            elif cleaned.startswith("http://"):
                cleaned = "ws://" + cleaned[len("http://"):]
            else:
                cleaned = "wss://" + cleaned
        self.data["relay_url"] = cleaned
        self._save()

    @staticmethod
    def _clean_device_name(name) -> str:
        if not isinstance(name, str):
            return "Phone"
        cleaned = re.sub(r"[\r\n\t]+", " ", name).strip()[:40]
        return cleaned or "Phone"

    def try_pin(self, pin, device_name=None):
        """Returns (token, None) on success, or (None, 'bad_pin' | 'locked')."""
        now = time.monotonic()
        if now < self._locked_until:
            return None, "locked"
        if isinstance(pin, str) and hmac.compare_digest(pin.encode(), self.current_pin.encode()):
            self._fails = 0
            token = secrets.token_hex(32)
            self.data.setdefault("devices", []).append({
                "id": secrets.token_hex(4),
                "name": self._clean_device_name(device_name),
                "hash": _hash(token),
                "paired_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            })
            self._save()
            self.current_pin = self._new_pin()
            return token, None
        self._fails += 1
        if self._fails >= MAX_FAILS:
            self._fails = 0
            self._locked_until = now + LOCKOUT_SECONDS
            self.current_pin = self._new_pin()
            log.warning("Too many wrong PINs: pairing locked for %ss, PIN changed", LOCKOUT_SECONDS)
            return None, "locked"
        return None, "bad_pin"

    def verify_token_device(self, token) -> str | None:
        """Returns matching device_id if token is valid (never expires), else None."""
        if not isinstance(token, str) or not token:
            return None
        h = _hash(token)
        matched_id = None
        for dev in self.data.get("devices", []):
            stored = dev.get("hash", "") if isinstance(dev, dict) else ""
            if stored and hmac.compare_digest(h, stored):
                matched_id = dev.get("id")
        return matched_id

    def verify_token(self, token) -> bool:
        return self.verify_token_device(token) is not None

    def list_devices(self) -> list[dict]:
        return [
            {
                "id": d.get("id", ""),
                "name": d.get("name", "Phone"),
                "paired_at": d.get("paired_at", ""),
            }
            for d in self.data.get("devices", [])
            if isinstance(d, dict) and d.get("id")
        ]

    def revoke_device(self, device_id: str) -> bool:
        devices = self.data.get("devices", [])
        kept = [d for d in devices if not (isinstance(d, dict) and d.get("id") == device_id)]
        if len(kept) == len(devices):
            return False
        self.data["devices"] = kept
        self._save()
        return True

    def revoke_all(self):
        self.data["devices"] = []
        self._save()

    def _save(self):
        tmp = CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2))
        tmp.replace(CONFIG_PATH)
