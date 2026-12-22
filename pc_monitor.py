from collections import deque
import base64
import ctypes
from ctypes import wintypes
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.request

if sys.platform == "win32":
    import winreg

log = logging.getLogger("pc_monitor")

ACTIVITY_LOG_PATH = Path.home() / ".remote_pc_activity.jsonl"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", wintypes.DWORD),
        ("BatteryFullLifeTime", wintypes.DWORD),
    ]


def _ft_to_int(ft: _FILETIME) -> int:
    return (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)


def _run_ps_json(ps_cmd: str, timeout: float = 4.0):
    """Runs a short hidden PowerShell snippet returning JSON (or None on error)."""
    if sys.platform != "win32":
        return None
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_cmd],
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=_NO_WINDOW,
        )
        out = res.stdout.strip()
        if res.returncode == 0 and out:
            return json.loads(out)
    except Exception:
        pass
    return None


class ActivityRecorder:
    """Thread-safe local ring buffer + JSONL audit log for PC activity events."""

    def __init__(self, path: Path = ACTIVITY_LOG_PATH, max_mem: int = 250):
        self.path = path
        self._lock = threading.Lock()
        self._items: deque[dict] = deque(maxlen=max_mem)
        self._load_existing()

    def _load_existing(self):
        if not self.path.exists():
            return
        try:
            lines = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
            for ln in lines[-self._items.maxlen :]:
                try:
                    item = json.loads(ln)
                    if isinstance(item, dict):
                        self._items.append(item)
                except ValueError:
                    continue
        except OSError:
            pass

    def record(self, kind: str, detail: str, device: str = ""):
        from assistant.otp import mask_otp_text

        safe_detail = mask_otp_text(detail, context_required=False)
        entry = {
            "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "kind": kind,
            "detail": safe_detail[:240],
            "device": device[:48] if device else "",
        }
        with self._lock:
            self._items.append(entry)
            try:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry) + "\n")
                # Trim file cleanly if it grows large
                if self.path.stat().st_size > 512 * 1024:
                    kept = list(self._items)
                    self.path.write_text(
                        "".join(json.dumps(x) + "\n" for x in kept),
                        encoding="utf-8",
                    )
            except OSError:
                pass

    def recent(self, limit: int = 80) -> list[dict]:
        with self._lock:
            items = list(self._items)
        return list(reversed(items[-max(1, min(250, int(limit))) :]))


class PCMonitor:
    """Windows hardware telemetry, Task Manager, App Launcher, Keep-Awake, and Assistant."""

    def __init__(self, activity: ActivityRecorder | None = None):
        self.activity = activity or ActivityRecorder()
        self._prev_cpu: tuple[int, int] | None = None
        self._sleep_prevented = False
        self._lock = threading.Lock()
        self._wifi_cache: tuple[float, dict] = (0.0, {})
        self._sensor_cache: tuple[float, dict] = (0.0, {})
        self._gpu_cache: tuple[float, float | None] = (0.0, None)
        self._apps_cache: tuple[float, list[dict]] = (0.0, [])
        self._location_cache: tuple[float, dict | None] = (0.0, None)
        self._scheduled_timer: threading.Timer | None = None
        self._scheduled_info: dict | None = None
        self._last_spike_at = 0.0
        self._sample_cpu_percent()

    # --- CPU / RAM / Battery / Disks ---
    def _sample_cpu_percent(self) -> float:
        if sys.platform != "win32":
            return 0.0
        idle, kernel, user = _FILETIME(), _FILETIME(), _FILETIME()
        if not ctypes.windll.kernel32.GetSystemTimes(
            ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
        ):
            return 0.0
        i_val = _ft_to_int(idle)
        tot_val = _ft_to_int(kernel) + _ft_to_int(user)
        with self._lock:
            prev = self._prev_cpu
            self._prev_cpu = (i_val, tot_val)
        if prev is None:
            return 0.0
        d_tot = tot_val - prev[1]
        d_idle = i_val - prev[0]
        if d_tot <= 0:
            return 0.0
        busy = max(0.0, min(100.0, (1.0 - (d_idle / d_tot)) * 100.0))
        return round(busy, 1)

    @staticmethod
    def _ram_info() -> dict:
        if sys.platform != "win32":
            return {"used_gb": 0.0, "total_gb": 0.0, "percent": 0}
        ms = _MEMORYSTATUSEX()
        ms.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
        total = ms.ullTotalPhys / (1024 ** 3)
        avail = ms.ullAvailPhys / (1024 ** 3)
        used = max(0.0, total - avail)
        return {
            "used_gb": round(used, 2),
            "total_gb": round(total, 2),
            "percent": int(ms.dwMemoryLoad),
        }

    @staticmethod
    def _battery_basic() -> dict:
        if sys.platform != "win32":
            return {}
        sps = _SYSTEM_POWER_STATUS()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(sps)):
            return {}
        pct = None if sps.BatteryLifePercent == 255 else int(sps.BatteryLifePercent)
        return {
            "present": (sps.BatteryFlag & 128) == 0,
            "percent": pct,
            "plugged": sps.ACLineStatus == 1,
            "charging": (sps.BatteryFlag & 8) != 0,
            "saver": bool(sps.SystemStatusFlag),
        }

    @staticmethod
    def _disk_list() -> list[dict]:
        disks = []
        if os.name == "nt":
            import string

            for letter in string.ascii_uppercase:
                root = f"{letter}:\\"
                if os.path.exists(root):
                    try:
                        u = shutil.disk_usage(root)
                        total_gb = round(u.total / (1024 ** 3), 1)
                        free_gb = round(u.free / (1024 ** 3), 1)
                        pct = round(((u.total - u.free) / u.total) * 100.0, 1) if u.total else 0.0
                        disks.append({"drive": root, "free_gb": free_gb, "total_gb": total_gb, "percent": pct})
                    except OSError:
                        continue
        return disks

    def _wifi_info(self) -> dict:
        now = time.monotonic()
        if now - self._wifi_cache[0] < 6.0 and self._wifi_cache[1]:
            return self._wifi_cache[1]
        info = {"ssid": "", "signal_percent": None, "rx_mbps": None, "tx_mbps": None, "ip": ""}
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))
                info["ip"] = s.getsockname()[0]
        except OSError:
            pass
        if sys.platform == "win32":
            try:
                res = subprocess.run(
                    ["netsh", "wlan", "show", "interfaces"],
                    capture_output=True,
                    text=True,
                    timeout=2.5,
                    creationflags=_NO_WINDOW,
                )
                if res.returncode == 0:
                    for line in res.stdout.splitlines():
                        if ":" not in line:
                            continue
                        k, v = [p.strip() for p in line.split(":", 1)]
                        kl = k.lower()
                        if kl == "ssid" and v:
                            info["ssid"] = v
                        elif kl == "signal" and v.endswith("%"):
                            info["signal_percent"] = int(v[:-1])
                        elif kl.startswith("receive rate"):
                            info["rx_mbps"] = v
                        elif kl.startswith("transmit rate"):
                            info["tx_mbps"] = v
            except Exception:
                pass
        self._wifi_cache = (now, info)
        return info

    def _heavy_sensors(self) -> dict:
        """Refreshes temperature + battery health + GPU usage at low frequency (every 20s)."""
        now = time.monotonic()
        if self._sensor_cache[0] > 0.0 and (now - self._sensor_cache[0]) < 20.0:
            return self._sensor_cache[1]
        ps = (
            "$res = @{ temp_c = $null; health_percent = $null; gpu_percent = $null }; "
            "try { $t = Get-CimInstance -Namespace root/wmi -ClassName MSAcpi_ThermalZoneTemperature -ErrorAction Stop | Select-Object -First 1; "
            "if ($t) { $res.temp_c = [math]::Round(($t.CurrentTemperature / 10.0) - 273.15, 1) } } catch {}; "
            "try { $s = Get-CimInstance -Namespace root/wmi -ClassName BatteryStaticData -ErrorAction Stop | Select-Object -First 1; "
            "$f = Get-CimInstance -Namespace root/wmi -ClassName BatteryFullChargedCapacity -ErrorAction Stop | Select-Object -First 1; "
            "if ($s -and $f -and $s.DesignedCapacity -gt 0) { $res.health_percent = [math]::Round(($f.FullChargedCapacity * 100.0) / $s.DesignedCapacity, 1) } } catch {}; "
            "try { $g = (Get-Counter '\\GPU Engine(*)\\Utilization Percentage' -ErrorAction Stop).CounterSamples | Measure-Object CookedValue -Sum; "
            "if ($g) { $res.gpu_percent = [math]::Min(100, [math]::Round($g.Sum, 1)) } } catch {}; "
            "$res | ConvertTo-Json -Compress"
        )
        parsed = _run_ps_json(ps, timeout=4.0) or {}
        if not isinstance(parsed, dict):
            parsed = {}
        self._sensor_cache = (now, parsed)
        return parsed

    def get_stats(self, include_sensors: bool = True) -> dict:
        cpu = self._sample_cpu_percent()
        ram = self._ram_info()
        bat = self._battery_basic()
        disks = self._disk_list()
        wifi = self._wifi_info()
        sensors = self._heavy_sensors() if include_sensors else self._sensor_cache[1]
        if isinstance(sensors, dict) and sensors.get("health_percent") is not None:
            bat["health_percent"] = sensors.get("health_percent")

        now = time.monotonic()
        if (cpu >= 88.0 or ram.get("percent", 0) >= 90) and (now - self._last_spike_at > 60.0):
            self._last_spike_at = now
            self.activity.record(
                "high_usage",
                f"Resource spike detected: CPU {cpu}%, RAM {ram.get('percent')}%",
            )

        return {
            "cpu_percent": cpu,
            "cpu_cores": os.cpu_count() or 1,
            "ram": ram,
            "battery": bat,
            "disks": disks,
            "wifi": wifi,
            "temp_c": sensors.get("temp_c") if isinstance(sensors, dict) else None,
            "gpu_percent": sensors.get("gpu_percent") if isinstance(sensors, dict) else None,
            "sleep_prevented": self._sleep_prevented,
            "scheduled_power": self._scheduled_info,
        }

    # --- Task Manager ---
    def list_processes(self, limit: int = 75) -> list[dict]:
        count = max(10, min(150, int(limit)))
        ps = (
            f"Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First {count} "
            "@{n='pid';e={$_.Id}}, @{n='name';e={$_.ProcessName}}, "
            "@{n='ram_mb';e={[math]::Round($_.WorkingSet64 / 1MB, 1)}}, "
            "@{n='cpu_s';e={if ($_.CPU) {[math]::Round($_.CPU, 1)} else {0}}} | ConvertTo-Json -Compress"
        )
        data = _run_ps_json(ps, timeout=5.0)
        if data is None:
            return []
        if isinstance(data, dict):
            data = [data]
        return [d for d in data if isinstance(d, dict)]

    def kill_process(self, pid: int, device: str = "") -> tuple[bool, str]:
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return False, "Invalid PID"
        if pid <= 4 or pid == os.getpid():
            return False, "Refused to terminate critical or self process"
        if sys.platform != "win32":
            return False, "Unsupported platform"
        try:
            res = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=_NO_WINDOW,
            )
            if res.returncode == 0:
                self.activity.record("process_kill", f"Terminated PID {pid}", device)
                return True, f"Terminated PID {pid}"
            return False, (res.stderr or res.stdout or "taskkill failed").strip()
        except Exception as e:
            return False, str(e)

    _APP_ALIASES = {
        "chrome": "google chrome",
        "google": "google chrome",
        "browser": "google chrome",
        "edge": "microsoft edge",
        "vscode": ("vs code", "visual studio code"),
        "vs code": ("vs code", "visual studio code"),
        "visual studio code": ("visual studio code", "vs code"),
        "code": ("vs code", "visual studio code"),
        "explorer": "file explorer",
        "files": "file explorer",
        "terminal": "windows terminal",
        "wt": "windows terminal",
        "cmd": "command prompt",
        "command prompt": "command prompt",
        "powershell": "powershell",
        "ps": "powershell",
        "calc": "calculator",
        "calculator": "calculator",
        "notepad": "notepad",
        "paint": "paint",
        "mspaint": "paint",
        "taskmgr": "task manager",
        "task manager": "task manager",
        "settings": "settings",
        "store": "microsoft store",
        "word": "word",
        "winword": "word",
        "excel": "excel",
        "powerpoint": "powerpoint",
        "ppt": "powerpoint",
        "7zip": "7-zip",
        "7-zip": "7-zip",
    }

    _BUILTIN_APPS = [
        ("Google Chrome", "chrome.exe"),
        ("Microsoft Edge", "msedge.exe"),
        ("VS Code", "code"),
        ("File Explorer", "explorer.exe"),
        ("Notepad", "notepad.exe"),
        ("Calculator", "calc.exe"),
        ("Task Manager", "taskmgr.exe"),
        ("Windows Terminal", "wt.exe"),
        ("Command Prompt", "cmd.exe"),
        ("PowerShell", "powershell.exe"),
        ("Paint", "mspaint.exe"),
        ("Settings", "ms-settings:"),
        ("Microsoft Store", "ms-windows-store:"),
    ]

    _DIRECT_SYSTEM_EXES = {
        "chrome.exe",
        "msedge.exe",
        "code",
        "explorer.exe",
        "notepad.exe",
        "calc.exe",
        "taskmgr.exe",
        "wt.exe",
        "cmd.exe",
        "powershell.exe",
        "mspaint.exe",
    }

    @staticmethod
    def _clean_app_query(raw: str) -> str:
        s = (raw or "").strip().strip("\"'`.,!?")
        s = re.sub(r"^(?:the)\s+", "", s, flags=re.IGNORECASE)
        s = re.sub(r"\s+(?:app|application|program)$", "", s, flags=re.IGNORECASE)
        return re.sub(r"\s+", " ", s).strip()

    @staticmethod
    def _list_registry_app_paths() -> list[tuple[str, str]]:
        found = []
        if sys.platform != "win32":
            return found
        reg_keys = [
            (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\App Paths"),
            (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\App Paths"),
        ]
        for hive, subkey in reg_keys:
            try:
                with winreg.OpenKey(hive, subkey) as root:
                    idx = 0
                    while True:
                        try:
                            exe_name = winreg.EnumKey(root, idx)
                            idx += 1
                            with winreg.OpenKey(root, exe_name) as k:
                                val, _ = winreg.QueryValueEx(k, "")
                                path = str(val or "").strip().strip('"')
                                if path and os.path.isfile(path):
                                    found.append((Path(exe_name).stem, path))
                        except OSError:
                            break
            except OSError:
                continue
        return found

    @staticmethod
    def _lookup_registry_app_path(query: str) -> str | None:
        if sys.platform != "win32":
            return None
        q = (query or "").strip()
        if not q or any(ch in q for ch in ("\\", "/", ":")):
            return None
        candidates = [q] if q.lower().endswith(".exe") else [f"{q}.exe", q]
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            for cand in candidates:
                try:
                    with winreg.OpenKey(hive, rf"Software\Microsoft\Windows\CurrentVersion\App Paths\{cand}") as k:
                        val, _ = winreg.QueryValueEx(k, "")
                        path = str(val or "").strip().strip('"')
                        if path and os.path.isfile(path):
                            return path
                except OSError:
                    continue
        return None

    @staticmethod
    def _list_start_apps_uwp() -> list[dict]:
        items = []
        if sys.platform != "win32":
            return items
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-Command", "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"],
                capture_output=True,
                text=True,
                timeout=6,
                creationflags=_NO_WINDOW,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return items
            raw = json.loads(res.stdout)
            if isinstance(raw, dict):
                raw = [raw]
            for entry in raw:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("Name") or "").strip()
                app_id = str(entry.get("AppID") or "").strip()
                if not name or not app_id:
                    continue
                low = name.lower()
                if any(skip in low for skip in ("uninstall", "readme", "help", "manual", "website", "release notes", "faq")):
                    continue
                if app_id.lower().startswith(("http://", "https://")):
                    continue
                items.append({"name": name, "target": f"shell:AppsFolder\\{app_id}"})
        except Exception:
            pass
        return items

    # --- App Launcher & Startup Manager ---
    def list_installed_apps(self, force: bool = False) -> list[dict]:
        now = time.monotonic()
        if not force and now - self._apps_cache[0] < 120.0 and self._apps_cache[1]:
            return self._apps_cache[1]
        apps: dict[str, dict] = {}
        for label, cmd in self._BUILTIN_APPS:
            apps[label.lower()] = {"name": label, "target": cmd}

        if sys.platform == "win32":
            roots = [
                Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
                Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
                Path.home() / "Desktop",
                Path(os.environ.get("PUBLIC", r"C:\Users\Public")) / "Desktop",
            ]
            for root in roots:
                if not root.is_dir():
                    continue
                for lnk in root.rglob("*.lnk"):
                    name = lnk.stem
                    low = name.lower()
                    if any(skip in low for skip in ("uninstall", "readme", "help", "manual", "website", "release notes")):
                        continue
                    if low not in apps:
                        apps[low] = {"name": name, "target": str(lnk)}

            for entry in self._list_start_apps_uwp():
                low = entry["name"].lower()
                if low not in apps:
                    apps[low] = entry

            for stem, path in self._list_registry_app_paths():
                low = stem.lower()
                if low not in apps:
                    apps[low] = {"name": stem, "target": path}

        result = sorted(apps.values(), key=lambda x: x["name"].lower())[:260]
        self._apps_cache = (now, result)
        return result

    @classmethod
    def _match_catalog_app(cls, query: str, catalog: list[dict]) -> dict | None:
        raw = (query or "").strip()
        if not raw:
            return None
        cleaned = cls._clean_app_query(raw)
        candidates = []
        low_raw = raw.lower()
        low_clean = cleaned.lower()
        candidates.append(low_raw)
        if low_clean and low_clean not in candidates:
            candidates.append(low_clean)
        alias = cls._APP_ALIASES.get(low_clean)
        if alias:
            alias_items = alias if isinstance(alias, (tuple, list)) else (alias,)
            for item in reversed(alias_items):
                if item not in candidates:
                    candidates.insert(0, item)

        for q in candidates:
            for a in catalog:
                if a["target"].lower() == q:
                    return a
        for q in candidates:
            for a in catalog:
                if a["name"].lower() == q:
                    return a
        for q in candidates:
            pref = [
                a for a in catalog
                if a["name"].lower().startswith(q)
                or Path(a["target"]).stem.lower() == q
            ]
            if pref:
                return min(pref, key=lambda x: len(x["name"]))
        for q in candidates:
            word_pat = re.compile(rf"\b{re.escape(q)}\b", re.IGNORECASE)
            word_hits = [a for a in catalog if word_pat.search(a["name"])]
            if word_hits:
                return min(word_hits, key=lambda x: len(x["name"]))
        for q in candidates:
            nq = re.sub(r"[^a-z0-9]", "", q)
            if len(nq) >= 3:
                sub_hits = [a for a in catalog if nq in re.sub(r"[^a-z0-9]", "", a["name"].lower())]
                if sub_hits:
                    return min(sub_hits, key=lambda x: len(x["name"]))
        return None

    def launch_app(self, target: str, device: str = "") -> tuple[bool, str]:
        raw = (target or "").strip()
        if not raw:
            return False, "Missing app target"
        m_folder = re.match(
            r"^(?:(?:file\s+)?explorer\s*(?:and\s+(?:go\s+to|open)|to|>|->|:|-|\s)\s*)?(downloads|documents|desktop|pictures|music|videos)(?:\s+folder)?$",
            raw,
            re.IGNORECASE,
        )
        if m_folder and sys.platform == "win32":
            folder_name = m_folder.group(1).capitalize()
            folder_path = Path.home() / folder_name
            if folder_path.is_dir():
                subprocess.Popen(["explorer.exe", str(folder_path)], creationflags=_NO_WINDOW)
                self.activity.record("app_launch", f"Opened {folder_name} folder", device)
                return True, f"Opened {folder_name} in File Explorer"
        cleaned = self._clean_app_query(raw)
        catalog = self.list_installed_apps()
        chosen = self._match_catalog_app(raw, catalog)
        if chosen is None and cleaned:
            alias_val = self._APP_ALIASES.get(cleaned.lower(), cleaned)
            alias_first = alias_val[0] if isinstance(alias_val, (tuple, list)) else alias_val
            reg_path = self._lookup_registry_app_path(alias_first) or self._lookup_registry_app_path(cleaned)
            if reg_path:
                chosen = {"name": cleaned.title(), "target": reg_path}
        exec_target = chosen["target"] if chosen else cleaned
        try:
            low_exec = exec_target.lower()
            if low_exec.startswith("shell:appsfolder\\"):
                subprocess.Popen(["explorer.exe", exec_target], creationflags=_NO_WINDOW)
            elif low_exec in ("ms-settings:", "ms-windows-store:"):
                os.startfile(exec_target)
            elif low_exec.endswith(".lnk") and os.path.isfile(exec_target):
                os.startfile(exec_target)
            elif low_exec in self._DIRECT_SYSTEM_EXES:
                if low_exec in ("cmd.exe", "powershell.exe"):
                    subprocess.Popen([exec_target], creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
                elif low_exec == "code":
                    code_exe = shutil.which("code")
                    local_code = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Microsoft VS Code" / "Code.exe"
                    if local_code.is_file():
                        os.startfile(str(local_code))
                    elif code_exe:
                        subprocess.Popen([code_exe], shell=code_exe.lower().endswith((".cmd", ".bat")), creationflags=_NO_WINDOW)
                    else:
                        return False, "VS Code executable not found"
                else:
                    reg_exe = self._lookup_registry_app_path(low_exec)
                    if reg_exe:
                        os.startfile(reg_exe)
                    else:
                        os.startfile(exec_target)
            elif os.path.isfile(exec_target):
                os.startfile(exec_target)
            else:
                # Safe single-token WindowsApps / PATH executable lookup (no arbitrary path execution)
                alias_val = self._APP_ALIASES.get(cleaned.lower(), cleaned)
                simple = alias_val[0] if isinstance(alias_val, (tuple, list)) else alias_val
                token = simple if re.fullmatch(r"[A-Za-z0-9._-]{2,48}", simple) else (
                    cleaned if re.fullmatch(r"[A-Za-z0-9._-]{2,48}", cleaned) else ""
                )
                resolved = None
                if token:
                    winapps = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / (
                        token if token.lower().endswith(".exe") else f"{token}.exe"
                    )
                    if winapps.is_file():
                        resolved = str(winapps)
                    else:
                        hit = shutil.which(token) or shutil.which(f"{token}.exe")
                        if hit and os.path.isfile(hit):
                            resolved = hit
                if resolved:
                    os.startfile(resolved)
                else:
                    return False, f"Could not find installed app matching '{raw}'"
            label = chosen["name"] if chosen else Path(exec_target).name
            self.activity.record("app_launch", f"Launched {label}", device)
            return True, f"Launched {label}"
        except Exception as e:
            return False, str(e)

    @staticmethod
    def list_startup_apps() -> list[dict]:
        items = []
        if sys.platform != "win32":
            return items
        reg_paths = [
            (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", "HKCU Run"),
            (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Run", "HKLM Run"),
        ]
        for hive, subkey, scope in reg_paths:
            try:
                with winreg.OpenKey(hive, subkey) as k:
                    idx = 0
                    while True:
                        try:
                            name, val, _ = winreg.EnumValue(k, idx)
                            items.append({"name": name, "command": str(val), "location": scope})
                            idx += 1
                        except OSError:
                            break
            except OSError:
                continue
        startup_dir = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
        if startup_dir.is_dir():
            for entry in startup_dir.iterdir():
                items.append({"name": entry.name, "command": str(entry), "location": "Startup Folder"})
        return items[:120]

    # --- Live Location (Windows Geolocation + IP fallback) ---
    @staticmethod
    def _windows_geolocation() -> dict | None:
        if sys.platform != "win32":
            return None
        ps = "\n".join([
            "try {",
            "  Add-Type -AssemblyName System.Runtime.WindowsRuntime",
            "  [Windows.Devices.Geolocation.Geolocator, Windows.Devices.Geolocation, ContentType = WindowsRuntime] | Out-Null",
            "  $asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]",
            "  $geo = New-Object Windows.Devices.Geolocation.Geolocator",
            "  $op = $geo.GetGeopositionAsync()",
            "  $m = $asTask.MakeGenericMethod([Windows.Devices.Geolocation.Geoposition])",
            "  $task = $m.Invoke($null, @($op))",
            "  if ($task.Wait(4000)) {",
            "    $c = $task.Result.Coordinate",
            "    Write-Output ('GPS:' + $c.Point.Position.Latitude + ',' + $c.Point.Position.Longitude + ',' + $c.Accuracy)",
            "  }",
            "} catch { }",
        ])
        try:
            enc = base64.b64encode(ps.encode("utf-16le")).decode("ascii")
            res = subprocess.run(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-EncodedCommand", enc],
                capture_output=True,
                text=True,
                timeout=6,
                creationflags=_NO_WINDOW,
            )
            for line in (res.stdout or "").splitlines():
                if line.startswith("GPS:"):
                    parts = line[4:].split(",")
                    if len(parts) >= 2:
                        lat = round(float(parts[0]), 6)
                        lng = round(float(parts[1]), 6)
                        acc = round(float(parts[2]), 1) if len(parts) >= 3 else 50.0
                        return {
                            "lat": lat,
                            "lng": lng,
                            "accuracy_m": acc,
                            "source": "windows_gps",
                        }
        except Exception:
            pass
        return None

    @staticmethod
    def _ip_geolocation() -> dict | None:
        try:
            with urllib.request.urlopen(
                "http://ip-api.com/json/?fields=status,country,regionName,city,lat,lon",
                timeout=3.5,
            ) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(data, dict) and data.get("status") == "success" and data.get("lat") is not None and data.get("lon") is not None:
                city = str(data.get("city") or "").strip()
                region = str(data.get("regionName") or "").strip()
                country = str(data.get("country") or "").strip()
                label = ", ".join(p for p in (city, region, country) if p)
                return {
                    "lat": round(float(data["lat"]), 6),
                    "lng": round(float(data["lon"]), 6),
                    "accuracy_m": 5000.0,
                    "source": "ip_geo",
                    "label": label or "IP Location",
                }
        except Exception:
            pass
        try:
            with urllib.request.urlopen("https://ipwho.is/", timeout=3.5) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            if isinstance(data, dict) and data.get("success") and data.get("latitude") is not None and data.get("longitude") is not None:
                label = ", ".join(
                    p for p in (
                        str(data.get("city") or "").strip(),
                        str(data.get("region") or "").strip(),
                        str(data.get("country") or "").strip(),
                    ) if p
                )
                return {
                    "lat": round(float(data["latitude"]), 6),
                    "lng": round(float(data["longitude"]), 6),
                    "accuracy_m": 5000.0,
                    "source": "ip_geo",
                    "label": label or "IP Location",
                }
        except Exception:
            pass
        return None

    def get_location(self, force: bool = False, allow_lookup: bool = True) -> dict | None:
        now = time.monotonic()
        cached_at, cached_loc = self._location_cache
        if cached_loc is not None and (not allow_lookup or (not force and now - cached_at < 30.0)):
            return cached_loc
        if not allow_lookup:
            return cached_loc
        loc = self._windows_geolocation()
        ip_info = self._ip_geolocation()
        if loc is not None:
            loc["label"] = (ip_info or {}).get("label") or f"{loc['lat']}, {loc['lng']}"
        elif ip_info is not None:
            loc = ip_info
        if loc is not None:
            loc["ts"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            self._location_cache = (now, loc)
            return loc
        return cached_loc

    # --- Keep Awake & Scheduled Power ---
    def set_keep_awake(self, enabled: bool, device: str = "") -> bool:
        self._sleep_prevented = bool(enabled)
        if sys.platform == "win32":
            # ES_CONTINUOUS = 0x80000000, ES_SYSTEM_REQUIRED = 0x00000001, ES_DISPLAY_REQUIRED = 0x00000002
            flags = 0x80000003 if self._sleep_prevented else 0x80000000
            ctypes.windll.kernel32.SetThreadExecutionState(flags)
        self.activity.record("keep_awake", f"Keep Awake = {self._sleep_prevented}", device)
        return self._sleep_prevented

    def schedule_power(self, action: str, delay_seconds: int, power_runner, device: str = "") -> tuple[bool, str]:
        self.cancel_scheduled_power()
        delay = max(5, min(86400, int(delay_seconds)))
        if action not in ("lock", "sleep", "restart", "shutdown"):
            return False, "Unsupported scheduled action"

        def _fire():
            self._scheduled_info = None
            power_runner(action)

        t = threading.Timer(delay, _fire)
        t.daemon = True
        t.start()
        self._scheduled_timer = t
        self._scheduled_info = {
            "action": action,
            "run_at": datetime.fromtimestamp(time.time() + delay).strftime("%H:%M:%S"),
        }
        self.activity.record("schedule_power", f"Scheduled {action} in {delay}s", device)
        return True, f"Scheduled {action} in {delay}s"

    def cancel_scheduled_power(self) -> bool:
        cancelled = False
        if self._scheduled_timer is not None:
            self._scheduled_timer.cancel()
            self._scheduled_timer = None
            cancelled = True
        self._scheduled_info = None
        if sys.platform == "win32":
            subprocess.run(["shutdown", "/a"], capture_output=True, creationflags=_NO_WINDOW)
        return cancelled

    # --- Quick Assistant & Approved Terminal ---
    SAVED_SNIPPETS = [
        {"name": "Restart Explorer", "shell": "cmd", "command": "taskkill /f /im explorer.exe & start explorer.exe"},
        {"name": "Clear Temp Files", "shell": "powershell", "command": "Remove-Item \"$env:TEMP\\*\" -Recurse -Force -ErrorAction SilentlyContinue; 'Temp cleaned'"},
        {"name": "Flush DNS", "shell": "cmd", "command": "ipconfig /flushdns"},
        {"name": "IP & Wi-Fi Info", "shell": "cmd", "command": "ipconfig | findstr /i \"IPv4 Adapter\""},
        {"name": "Top CPU Processes", "shell": "powershell", "command": "Get-Process | Sort-Object CPU -Descending | Select-Object -First 8 Name,Id,@{N='CPU(s)';E={[math]::Round($_.CPU,1)}} | Format-Table -Auto"},
    ]

    def open_url_on_pc(self, url: str, device: str = "") -> tuple[bool, str]:
        cleaned = (url or "").strip()
        if not re.match(r"^https?://", cleaned, re.IGNORECASE):
            return False, "Only http:// or https:// links can be opened"
        try:
            import webbrowser
            webbrowser.open(cleaned)
            self.activity.record("open_url", f"Opened URL on PC", device)
            return True, f"Opened link on PC"
        except Exception as e:
            return False, str(e)

    @staticmethod
    def build_shell_argv(command: str, shell: str = "powershell") -> list[str]:
        if (shell or "").lower() == "cmd":
            return ["cmd", "/c", command]
        return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command]

    def run_assistant_query(self, query: str, allow_shell: bool = False, device: str = "") -> str:
        q = (query or "").strip()
        ql = q.lower()
        if not q:
            return "Ask about CPU, RAM, battery, disk, processes, large files in Downloads, or 'open <app>'."

        # Check explicit app launch commands BEFORE keyword stats matching so app names
        # like "telegram" or "instagram" don't match substrings like "ram".
        launch_match = re.match(r"^(?:open|launch|start|run)\s+(.+)$", q, re.IGNORECASE)
        if launch_match:
            target = self._clean_app_query(launch_match.group(1))
            ok, msg = self.launch_app(target, device=device)
            return msg

        if re.search(r"\b(?:slow|ram|memory|cpu|process(?:es)?|lag)\b", ql):
            stats = self.get_stats(include_sensors=False)
            procs = self.list_processes(limit=5)
            top_txt = "\n".join(f"- {p.get('name')} (PID {p.get('pid')}): {p.get('ram_mb')} MB" for p in procs[:5])
            return (
                f"CPU: {stats['cpu_percent']}% | RAM: {stats['ram']['used_gb']}/{stats['ram']['total_gb']} GB "
                f"({stats['ram']['percent']}%)\nTop memory processes:\n{top_txt}"
            )
        if re.search(r"\b(?:battery|charge|charging)\b", ql):
            stats = self.get_stats(include_sensors=True)
            b = stats["battery"]
            return (
                f"Battery: {b.get('percent')}% | Plugged: {b.get('plugged')} | "
                f"Charging: {b.get('charging')} | Health: {b.get('health_percent')}%"
            )
        if re.search(r"\b(?:disk|storage|space)\b", ql):
            disks = self._disk_list()
            return "\n".join(f"{d['drive']} Free {d['free_gb']} GB / {d['total_gb']} GB ({d['percent']}% used)" for d in disks)
        if re.search(r"\blarge\b", ql) and re.search(r"\bfiles?\b", ql):
            dl = Path.home() / "Downloads"
            items = []
            if dl.is_dir():
                for p in dl.iterdir():
                    if p.is_file():
                        items.append((p.stat().st_size, p.name))
            items.sort(reverse=True)
            if not items:
                return "No files found in Downloads."
            return "Largest files in Downloads:\n" + "\n".join(
                f"- {name}: {round(sz / (1024 * 1024), 1)} MB" for sz, name in items[:8]
            )

        if allow_shell:
            if sys.platform != "win32":
                return "Remote shell is only supported on Windows."
            try:
                self.activity.record("terminal", f"cmd: {q}", device)
                res = subprocess.run(
                    ["cmd", "/c", q],
                    capture_output=True,
                    text=True,
                    timeout=8,
                    creationflags=_NO_WINDOW,
                )
                out = ((res.stdout or "") + (res.stderr or "")).strip()
                return out[:3500] if out else f"(exited with code {res.returncode})"
            except Exception as e:
                return f"Command error: {e}"

        return (
            "Try: 'why slow', 'battery', 'disk space', 'large files in Downloads', 'open chrome', "
            "or enable Remote Terminal permission to run shell commands."
        )
