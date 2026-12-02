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
PAIRING_WINDOW_SECONDS = 120  # pairing PIN stays valid for 2 minutes when opened
DEFAULT_PERMISSIONS = {
    "view_screen": True,
    "input": True,
    "files": True,
    "clipboard": True,
    "power": True,
    "system_info": True,
    "audio": True,
    "terminal": False,
}

PERMISSION_PRESETS = {
    "view_only": {
        "view_screen": True,
        "input": False,
        "files": False,
        "clipboard": False,
        "power": False,
        "system_info": True,
        "audio": False,
        "terminal": False,
    },
    "standard": dict(DEFAULT_PERMISSIONS),
    "full": {k: True for k in DEFAULT_PERMISSIONS},
}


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
        self._load()
        self._fails = int(self.data.get("failed_pins", 0) or 0)
        self._locked_until = float(self.data.get("locked_until", 0.0) or 0.0)
        self.current_pin = self._new_pin()
        self._pairing_open_until = time.time() + PAIRING_WINDOW_SECONDS
        self._last_seen_write: dict[str, float] = {}

    def open_pairing_window(self, seconds: int = PAIRING_WINDOW_SECONDS) -> int:
        self.current_pin = self._new_pin()
        self._pairing_open_until = time.time() + max(30, int(seconds))
        return int(max(30, int(seconds)))

    def pairing_seconds_left(self) -> int:
        return max(0, int(self._pairing_open_until - time.time()))

    def is_pairing_open(self) -> bool:
        return time.time() < self._pairing_open_until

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
        if not isinstance(self.data.get("relay_client_key"), str) or not self.data["relay_client_key"]:
            self.data["relay_client_key"] = secrets.token_hex(16)
            changed = True
        if not isinstance(self.data.get("e2e_key"), str) or len(self.data["e2e_key"]) != 64:
            self.data["e2e_key"] = secrets.token_hex(32)
            changed = True
        if "require_approval" not in self.data:
            self.data["require_approval"] = True
            changed = True
        if self.data.get("default_preset") not in PERMISSION_PRESETS:
            self.data["default_preset"] = "standard"
            changed = True
        if "default_expiry_days" not in self.data:
            self.data["default_expiry_days"] = 0
            changed = True
        if "file_read_only" not in self.data:
            self.data["file_read_only"] = False
            changed = True
        if not isinstance(self.data.get("allowed_folders"), list):
            self.data["allowed_folders"] = []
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
    def relay_client_key(self) -> str:
        return self.data["relay_client_key"]

    @property
    def e2e_key(self) -> str:
        return self.data["e2e_key"]

    @property
    def require_approval(self) -> bool:
        return bool(self.data.get("require_approval", True))

    def set_require_approval(self, enabled: bool):
        self.data["require_approval"] = bool(enabled)
        self._save()

    @property
    def default_preset(self) -> str:
        p = str(self.data.get("default_preset", "standard"))
        return p if p in PERMISSION_PRESETS else "standard"

    def set_default_preset(self, preset: str):
        if preset in PERMISSION_PRESETS:
            self.data["default_preset"] = preset
            self._save()

    @property
    def default_expiry_days(self) -> int:
        try:
            return max(0, int(self.data.get("default_expiry_days", 0) or 0))
        except (TypeError, ValueError):
            return 0

    def set_default_expiry_days(self, days: int):
        self.data["default_expiry_days"] = max(0, int(days))
        self._save()

    @property
    def file_read_only(self) -> bool:
        return bool(self.data.get("file_read_only", False))

    def set_file_read_only(self, read_only: bool):
        self.data["file_read_only"] = bool(read_only)
        self._save()

    @property
    def allowed_folders(self) -> list[str]:
        raw = self.data.get("allowed_folders")
        if not isinstance(raw, list):
            return []
        return [str(x).strip() for x in raw if isinstance(x, str) and x.strip()]

    def set_allowed_folders(self, folders: list[str]):
        cleaned: list[str] = []
        for f in folders or []:
            s = str(f).strip()
            if s and s not in cleaned:
                cleaned.append(s)
        self.data["allowed_folders"] = cleaned
        self._save()

    @property
    def relay_secret_hash(self) -> str:
        return hmac.new(b"relay", self.relay_secret.encode(), hashlib.sha256).hexdigest()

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

    def verify_pin_only(self, pin) -> str | None:
        """Verifies PIN + pairing window + lockout without issuing a token yet. Returns None on match or error reason."""
        now = time.time()
        if now < self._locked_until:
            return "locked"
        if not self.is_pairing_open():
            return "pairing_closed"
        if isinstance(pin, str) and hmac.compare_digest(pin.encode(), self.current_pin.encode()):
            self._fails = 0
            self._locked_until = 0.0
            self.data["failed_pins"] = 0
            self.data["locked_until"] = 0.0
            self._save()
            return None
        self._fails += 1
        self.data["failed_pins"] = self._fails
        if self._fails >= MAX_FAILS:
            self._fails = 0
            self._locked_until = now + LOCKOUT_SECONDS
            self.data["failed_pins"] = 0
            self.data["locked_until"] = self._locked_until
            self._save()
            self.current_pin = self._new_pin()
            log.warning("Too many wrong PINs: pairing locked for %ss, PIN changed", LOCKOUT_SECONDS)
            return "locked"
        self._save()
        return "bad_pin"

    def issue_device_token(
        self,
        device_name=None,
        expires_days: int | None = None,
        preset: str | None = None,
        permissions_override: dict | None = None,
    ) -> str:
        now = time.time()
        token = secrets.token_hex(32)
        days = self.default_expiry_days if expires_days is None else max(0, int(expires_days))
        expires_at = (now + days * 86400) if days > 0 else None
        chosen_preset = preset if preset in PERMISSION_PRESETS else self.default_preset
        perms = dict(PERMISSION_PRESETS[chosen_preset])
        if isinstance(permissions_override, dict):
            for k in DEFAULT_PERMISSIONS:
                if k in permissions_override:
                    perms[k] = bool(permissions_override[k])
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        self.data.setdefault("devices", []).append({
            "id": secrets.token_hex(4),
            "name": self._clean_device_name(device_name),
            "hash": _hash(token),
            "paired_at": stamp,
            "last_seen": stamp,
            "expires_at": expires_at,
            "permissions": perms,
        })
        self._save()
        self.current_pin = self._new_pin()
        return token

    def try_pin(self, pin, device_name=None, expires_days: int | None = None, preset: str | None = None):
        """Returns (token, None) on success, or (None, 'bad_pin' | 'locked' | 'pairing_closed')."""
        err = self.verify_pin_only(pin)
        if err is not None:
            return None, err
        token = self.issue_device_token(device_name=device_name, expires_days=expires_days, preset=preset)
        return token, None

    def mark_seen(self, device_id: str | None):
        if not device_id:
            return
        now = time.time()
        last_w = self._last_seen_write.get(device_id, 0.0)
        if now - last_w < 60.0:
            return
        for dev in self.data.get("devices", []):
            if isinstance(dev, dict) and dev.get("id") == device_id:
                dev["last_seen"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                self._last_seen_write[device_id] = now
                try:
                    self._save()
                except OSError:
                    pass
                break

    def rotate_token(self, device_id: str) -> str | None:
        for dev in self.data.get("devices", []):
            if isinstance(dev, dict) and dev.get("id") == device_id:
                new_token = secrets.token_hex(32)
                dev["hash"] = _hash(new_token)
                dev["last_seen"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                self._save()
                return new_token
        return None

    def apply_preset(self, device_id: str, preset: str) -> dict[str, bool] | None:
        if preset not in PERMISSION_PRESETS:
            return None
        return self.set_device_permissions(device_id, PERMISSION_PRESETS[preset])

    @staticmethod
    def detect_preset(perms: dict) -> str:
        if perms.get("terminal"):
            return "Full"
        if perms.get("input", True) or perms.get("power", True) or perms.get("files", True):
            return "Standard"
        return "View only"

    def verify_token_device(self, token) -> str | None:
        """Returns matching device_id if token is valid and unexpired, else None."""
        if not isinstance(token, str) or not token:
            return None
        now = time.time()
        h = _hash(token)
        matched_id = None
        for dev in self.data.get("devices", []):
            if not isinstance(dev, dict):
                continue
            stored = dev.get("hash", "")
            exp = dev.get("expires_at")
            if exp is not None and float(exp) < now:
                continue
            if stored and hmac.compare_digest(h, stored):
                matched_id = dev.get("id")
        return matched_id

    def verify_token(self, token) -> bool:
        return self.verify_token_device(token) is not None

    def get_device_permissions(self, device_id: str | None) -> dict[str, bool]:
        perms = dict(DEFAULT_PERMISSIONS)
        if not device_id:
            return perms
        for dev in self.data.get("devices", []):
            if isinstance(dev, dict) and dev.get("id") == device_id:
                stored = dev.get("permissions")
                if isinstance(stored, dict):
                    for k in DEFAULT_PERMISSIONS:
                        if k in stored:
                            perms[k] = bool(stored[k])
                break
        return perms

    def set_device_permissions(self, device_id: str, updates: dict) -> dict[str, bool] | None:
        for dev in self.data.get("devices", []):
            if isinstance(dev, dict) and dev.get("id") == device_id:
                perms = self.get_device_permissions(device_id)
                for k in DEFAULT_PERMISSIONS:
                    if k in updates:
                        perms[k] = bool(updates[k])
                dev["permissions"] = perms
                self._save()
                return perms
        return None

    def list_devices(self) -> list[dict]:
        out = []
        now = time.time()
        for d in self.data.get("devices", []):
            if not isinstance(d, dict) or not d.get("id"):
                continue
            perms = self.get_device_permissions(d.get("id"))
            exp = d.get("expires_at")
            if exp is None:
                exp_label = "Never"
            elif float(exp) < now:
                exp_label = "Expired"
            else:
                exp_label = datetime.fromtimestamp(float(exp)).strftime("%Y-%m-%d")
            out.append({
                "id": d.get("id", ""),
                "name": d.get("name", "Phone"),
                "paired_at": d.get("paired_at", ""),
                "last_seen": d.get("last_seen", d.get("paired_at", "")),
                "expires_at": exp,
                "expires_label": exp_label,
                "preset": self.detect_preset(perms),
                "permissions": perms,
            })
        return out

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
