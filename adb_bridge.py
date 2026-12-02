import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time

from PIL import Image

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ADB_CONFIG_PATH = Path.home() / ".remote_pc_adb.json"
APP_PACKAGE = "com.example.remotepc"


def find_adb() -> str | None:
    exe = shutil.which("adb")
    if exe:
        return exe
    local_app = os.environ.get("LOCALAPPDATA", "")
    if local_app:
        cand = Path(local_app) / "Android" / "Sdk" / "platform-tools" / "adb.exe"
        if cand.is_file():
            return str(cand)
    return None


class AdbConfig:
    """Stores last known Wireless ADB device IP, static tcpip port, and continuity preferences."""

    def __init__(self, path: Path = ADB_CONFIG_PATH):
        self.path = path
        self.data = {
            "last_ip": "",
            "last_serial": "",
            "tcpip_port": 5555,
            "continuous_tcpip": True,
        }
        self._load()

    def _load(self):
        if not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self.data.update(loaded)
        except Exception:
            pass

    def save(self):
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
        except Exception:
            pass


class AdbMobileBridge:
    """
    Continuous USB / Wireless Debugging controller via Android SDK `adb`.
    Supports mDNS auto-discovery, static `tcpip 5555` locking, `WRITE_SECURE_SETTINGS`
    one-time persistence grant, `adb forward` tunneling, and a persistent `adb shell` input pipe.
    """

    def __init__(self, serial: str | None = None):
        self.adb_exe = find_adb()
        self.serial = serial
        self.config = AdbConfig()
        self._shell_lock = threading.Lock()
        self._shell_proc: subprocess.Popen | None = None
        self._shell_serial: str | None = None

    def available(self) -> bool:
        return bool(self.adb_exe)

    def _cmd(self, *args: str, serial: str | None = None) -> list[str]:
        if not self.adb_exe:
            raise FileNotFoundError("adb.exe not found in PATH or Android SDK platform-tools")
        target = serial if serial is not None else self.serial
        base = [self.adb_exe]
        if target:
            base.extend(["-s", target])
        base.extend(args)
        return base

    def list_devices(self) -> list[dict]:
        if not self.adb_exe:
            return []
        try:
            res = subprocess.run(
                [self.adb_exe, "devices", "-l"],
                capture_output=True,
                text=True,
                timeout=4,
                creationflags=_NO_WINDOW,
            )
        except Exception:
            return []
        devices = []
        for line in res.stdout.splitlines()[1:]:
            line = line.strip()
            parts = line.split()
            if len(parts) < 2 or parts[1] != "device":
                continue
            serial = parts[0]
            model = serial
            for p in parts[2:]:
                if p.startswith("model:"):
                    model = p.split(":", 1)[1].replace("_", " ")
                    break
            is_wireless = ":" in serial or "_adb-tls-" in serial
            devices.append({
                "serial": serial,
                "name": model,
                "transport": "wireless" if is_wireless else "usb",
            })
        return devices

    def discover_mdns(self) -> list[dict]:
        """Lists Android 11+ Wireless Debugging mDNS targets (`adb mdns services`)."""
        if not self.adb_exe:
            return []
        try:
            res = subprocess.run(
                [self.adb_exe, "mdns", "services"],
                capture_output=True,
                text=True,
                timeout=4,
                creationflags=_NO_WINDOW,
            )
        except Exception:
            return []
        found = []
        seen = set()
        for line in res.stdout.splitlines():
            line = line.strip()
            if "_adb-tls-connect._tcp" not in line and "_adb._tcp" not in line:
                continue
            m = re.search(r"(\d+\.\d+\.\d+\.\d+:\d+)", line)
            if not m:
                continue
            hp = m.group(1)
            if hp in seen:
                continue
            seen.add(hp)
            svc_name = line.split()[0]
            found.append({
                "name": svc_name,
                "target": hp,
                "service": "_adb-tls-connect._tcp" if "_adb-tls-connect._tcp" in line else "_adb._tcp",
            })
        return found

    def connect_wireless(self, host_port: str) -> tuple[bool, str]:
        if not self.adb_exe:
            return False, "adb.exe not found"
        hp = host_port.strip()
        if ":" not in hp:
            hp = f"{hp}:{int(self.config.data.get('tcpip_port', 5555))}"
        try:
            res = subprocess.run(
                [self.adb_exe, "connect", hp],
                capture_output=True,
                text=True,
                timeout=6,
                creationflags=_NO_WINDOW,
            )
            out = (res.stdout + res.stderr).strip()
            ok = "connected to" in out.lower() or "already connected" in out.lower()
            if ok:
                self.config.data["last_ip"] = hp.rsplit(":", 1)[0]
                self.config.data["last_serial"] = hp
                self.config.save()
            return ok, out
        except Exception as e:
            return False, str(e)

    def pair_wireless(self, host_port: str, pair_code: str) -> tuple[bool, str]:
        if not self.adb_exe:
            return False, "adb.exe not found"
        try:
            res = subprocess.run(
                [self.adb_exe, "pair", host_port.strip(), pair_code.strip()],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=_NO_WINDOW,
            )
            out = (res.stdout + res.stderr).strip()
            return ("successfully paired" in out.lower()), out
        except Exception as e:
            return False, str(e)

    def get_device_ip(self, serial: str | None = None) -> str | None:
        if not self.adb_exe:
            return None
        try:
            res = subprocess.run(
                self._cmd("shell", "ip", "-4", "route", "get", "1", serial=serial),
                capture_output=True,
                text=True,
                timeout=4,
                creationflags=_NO_WINDOW,
            )
            m = re.search(r"\bsrc\s+(\d+\.\d+\.\d+\.\d+)", res.stdout)
            if m:
                return m.group(1)
        except Exception:
            pass
        target = serial or self.serial or ""
        m2 = re.match(r"^(\d+\.\d+\.\d+\.\d+):\d+$", target)
        return m2.group(1) if m2 else None

    def grant_secure_settings(self, package: str = APP_PACKAGE, serial: str | None = None) -> tuple[bool, str]:
        if not self.adb_exe:
            return False, "adb.exe not found"
        try:
            res = subprocess.run(
                self._cmd("shell", "pm", "grant", package, "android.permission.WRITE_SECURE_SETTINGS", serial=serial),
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=_NO_WINDOW,
            )
            out = (res.stdout + res.stderr).strip()
            return res.returncode == 0, (out or "Granted WRITE_SECURE_SETTINGS")
        except Exception as e:
            return False, str(e)

    def enable_tcpip_mode(self, port: int = 5555, serial: str | None = None) -> tuple[str | None, str]:
        """Switches device `adbd` to static port 5555 and connects wirelessly via `<ip>:5555`."""
        if not self.adb_exe:
            return None, "adb.exe not found"
        src_serial = serial or self.serial
        ip = self.get_device_ip(serial=src_serial)
        try:
            res = subprocess.run(
                self._cmd("tcpip", str(int(port)), serial=src_serial),
                capture_output=True,
                text=True,
                timeout=8,
                creationflags=_NO_WINDOW,
            )
            if res.returncode != 0:
                return None, (res.stdout + res.stderr).strip() or "tcpip failed"
        except Exception as e:
            return None, str(e)

        if not ip:
            return src_serial, f"Enabled tcpip {port} (Wi-Fi IP unknown yet)"
        time.sleep(1.2)
        target_hp = f"{ip}:{int(port)}"
        ok, msg = self.connect_wireless(target_hp)
        if ok:
            self.serial = target_hp
            self.config.data["last_ip"] = ip
            self.config.data["last_serial"] = target_hp
            self.config.data["tcpip_port"] = int(port)
            self.config.save()
            self._close_shell_pipe()
            return target_hp, f"Locked continuous ADB on {target_hp}"
        return src_serial, msg

    def setup_continuous_session(self, enable_tcpip: bool = True, serial: str | None = None) -> dict:
        """
        Prepares a persistent Wireless ADB connection: grants `WRITE_SECURE_SETTINGS`,
        records Wi-Fi IP, and optionally switches `adbd` to static port 5555.
        """
        target = serial or self.serial
        if target:
            self.serial = target
        grant_ok, grant_msg = self.grant_secure_settings(serial=target)
        tcpip_msg = ""
        new_serial = target
        if enable_tcpip:
            port = int(self.config.data.get("tcpip_port", 5555))
            # Skip redundant tcpip restart if already connected on static :5555
            if not (target and target.endswith(f":{port}")):
                cand, tcpip_msg = self.enable_tcpip_mode(port=port, serial=target)
                if cand:
                    new_serial = cand
            else:
                ip = self.get_device_ip(serial=target)
                if ip:
                    self.config.data["last_ip"] = ip
                    self.config.data["last_serial"] = target
                    self.config.save()
                tcpip_msg = f"Using static wireless ADB ({target})"
        return {
            "serial": new_serial,
            "grant_ok": grant_ok,
            "grant_msg": grant_msg,
            "tcpip_msg": tcpip_msg,
        }

    def ensure_connected(self) -> tuple[bool, str | None]:
        """Auto-reconnects dropped Wireless ADB via saved `<ip>:5555` or mDNS discovery."""
        if not self.adb_exe:
            return False, None
        live = {d["serial"] for d in self.list_devices()}
        if self.serial and self.serial in live:
            return True, self.serial

        self._close_shell_pipe()
        candidates = []
        last_serial = str(self.config.data.get("last_serial") or "").strip()
        last_ip = str(self.config.data.get("last_ip") or "").strip()
        port = int(self.config.data.get("tcpip_port", 5555))
        if last_serial and ":" in last_serial:
            candidates.append(last_serial)
        if last_ip:
            hp = f"{last_ip}:{port}"
            if hp not in candidates:
                candidates.append(hp)
        for mdns in self.discover_mdns():
            if mdns["target"] not in candidates:
                candidates.append(mdns["target"])

        for hp in candidates:
            ok, _ = self.connect_wireless(hp)
            if ok:
                self.serial = hp
                return True, hp
        return False, None

    def setup_forward(self, local_port: int = 18765, remote_port: int = 8765) -> bool:
        if not self.adb_exe or not self.serial:
            return False
        try:
            res = subprocess.run(
                self._cmd("forward", f"tcp:{int(local_port)}", f"tcp:{int(remote_port)}"),
                capture_output=True,
                text=True,
                timeout=4,
                creationflags=_NO_WINDOW,
            )
            return res.returncode == 0
        except Exception:
            return False

    def remove_forward(self, local_port: int = 18765):
        if not self.adb_exe:
            return
        try:
            subprocess.run(
                self._cmd("forward", "--remove", f"tcp:{int(local_port)}"),
                capture_output=True,
                timeout=3,
                creationflags=_NO_WINDOW,
            )
        except Exception:
            pass

    def get_screen_size(self) -> tuple[int, int]:
        res = subprocess.run(
            self._cmd("shell", "wm", "size"),
            capture_output=True,
            text=True,
            timeout=4,
            creationflags=_NO_WINDOW,
        )
        for line in reversed(res.stdout.splitlines()):
            if ":" in line and "x" in line:
                dim = line.split(":", 1)[1].strip().split("x")
                if len(dim) == 2:
                    return int(dim[0]), int(dim[1])
        return 1080, 2400

    def capture_jpeg(self, scale: float = 0.55, quality: int = 62) -> tuple[bytes, int, int] | None:
        res = subprocess.run(
            self._cmd("exec-out", "screencap", "-p"),
            capture_output=True,
            timeout=6,
            creationflags=_NO_WINDOW,
        )
        if res.returncode != 0 or not res.stdout:
            return None
        im = Image.open(io.BytesIO(res.stdout)).convert("RGB")
        orig_w, orig_h = im.size
        if scale < 0.99:
            im = im.resize(
                (max(1, int(orig_w * scale)), max(1, int(orig_h * scale))),
                Image.Resampling.BILINEAR,
            )
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=quality, subsampling=2)
        return buf.getvalue(), orig_w, orig_h

    # --- Persistent `adb shell` input pipe for low-latency touch & key injection ---
    def _ensure_shell_pipe(self) -> subprocess.Popen | None:
        if not self.adb_exe:
            return None
        if (
            self._shell_proc is not None
            and self._shell_proc.poll() is None
            and self._shell_serial == self.serial
        ):
            return self._shell_proc
        self._close_shell_pipe_unlocked()
        try:
            self._shell_proc = subprocess.Popen(
                self._cmd("shell"),
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_NO_WINDOW,
            )
            self._shell_serial = self.serial
            return self._shell_proc
        except Exception:
            self._shell_proc = None
            return None

    def _close_shell_pipe_unlocked(self):
        proc = self._shell_proc
        self._shell_proc = None
        self._shell_serial = None
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.terminate()
            except Exception:
                pass

    def _close_shell_pipe(self):
        with self._shell_lock:
            self._close_shell_pipe_unlocked()

    def _send_shell_cmd(self, line: str):
        with self._shell_lock:
            proc = self._ensure_shell_pipe()
            if proc is None or proc.stdin is None:
                return
            try:
                proc.stdin.write((line.strip() + "\n").encode("utf-8"))
                proc.stdin.flush()
            except Exception:
                self._close_shell_pipe_unlocked()

    def tap(self, x: int, y: int):
        self._send_shell_cmd(f"input tap {int(x)} {int(y)}")

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 240):
        self._send_shell_cmd(f"input swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(duration_ms)}")

    def keyevent(self, code: int):
        self._send_shell_cmd(f"input keyevent {int(code)}")

    def input_text(self, text: str):
        escaped = (
            text.replace("\\", "\\\\")
            .replace(" ", "%s")
            .replace("'", "\\'")
            .replace('"', '\\"')
            .replace("&", "\\&")
            .replace("(", "\\(")
            .replace(")", "\\)")
        )
        self._send_shell_cmd(f"input text {escaped}")

    def close(self):
        self._close_shell_pipe()
        self.remove_forward()
