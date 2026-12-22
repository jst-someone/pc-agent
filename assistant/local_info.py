"""Instant local PC system info (CPU / RAM / Battery) with zero Gemini tokens (< 100 ms)."""
from __future__ import annotations

import ctypes
import re
import sys

_INFO_RE = re.compile(
    r"(?i)\b(?:cpu|processor|ram|memory|battery|charging|charge)\b"
)
_EXCLUDE_ACTION_RE = re.compile(
    r"(?i)\b(?:open|close|launch|kill|delete|type|click|search|navigate|set|change|volume|brightness|"
    r"using|consuming|eating|taking|process|processes|why|heavy|slow|top)\b"
)
_REMOTE_DEVICE_RE = re.compile(r"(?i)\b(?:phone|mobile|android|redmi|samsung|iphone)\b")


def is_phone_device_query(text: str) -> bool:
    """True when the user is explicitly asking about their phone/mobile device."""
    return _REMOTE_DEVICE_RE.search(text or "") is not None


def is_local_info_query(text: str) -> bool:
    """True for pure status questions about the PC's CPU, RAM, or battery (zero LLM needed)."""
    t = (text or "").strip()
    if not t or len(t) > 90:
        return False
    if _REMOTE_DEVICE_RE.search(t):
        return False
    if _EXCLUDE_ACTION_RE.search(t):
        return False
    return _INFO_RE.search(t) is not None


def _get_memory_linux() -> tuple[float, float, int] | None:
    try:
        info: dict[str, int] = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for ln in fh:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    parts = v.strip().split()
                    if parts and parts[0].isdigit():
                        info[k.strip()] = int(parts[0])
        total_kb = info.get("MemTotal", 0)
        avail_kb = info.get("MemAvailable", info.get("MemFree", 0))
        if total_kb <= 0:
            return None
        used_kb = max(0, total_kb - avail_kb)
        return used_kb / (1024 ** 2), total_kb / (1024 ** 2), int(round((used_kb / total_kb) * 100))
    except Exception:
        return None


def _get_memory_windows() -> tuple[float, float, int] | None:
    if sys.platform != "win32":
        return _get_memory_linux()
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        stat = MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            return None
        total_gb = stat.ullTotalPhys / (1024 ** 3)
        used_gb = (stat.ullTotalPhys - stat.ullAvailPhys) / (1024 ** 3)
        return used_gb, total_gb, int(stat.dwMemoryLoad)
    except Exception:
        return None


def _get_battery_linux() -> tuple[int, bool] | None:
    try:
        from pathlib import Path

        ps_dir = Path("/sys/class/power_supply")
        if ps_dir.is_dir():
            for bat in sorted(ps_dir.glob("BAT*")):
                cap_p = bat / "capacity"
                if cap_p.is_file():
                    pct = int(cap_p.read_text(encoding="utf-8").strip())
                    st_p = bat / "status"
                    st = st_p.read_text(encoding="utf-8").strip().lower() if st_p.is_file() else ""
                    return max(0, min(100, pct)), st in ("charging", "full")
    except Exception:
        pass
    return None


def _get_battery_windows() -> tuple[int, bool] | None:
    if sys.platform != "win32":
        return _get_battery_linux()
    try:
        class SYSTEM_POWER_STATUS(ctypes.Structure):
            _fields_ = [
                ("ACLineStatus", ctypes.c_byte),
                ("BatteryFlag", ctypes.c_byte),
                ("BatteryLifePercent", ctypes.c_byte),
                ("SystemStatusFlag", ctypes.c_byte),
                ("BatteryLifeTime", ctypes.c_ulong),
                ("BatteryFullLifeTime", ctypes.c_ulong),
            ]

        sps = SYSTEM_POWER_STATUS()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(sps)):
            return None
        pct = int(sps.BatteryLifePercent)
        if pct < 0 or pct > 100:
            return None
        charging = sps.ACLineStatus == 1
        return pct, charging
    except Exception:
        return None


def _get_cpu_percent() -> float | None:
    try:
        import psutil  # type: ignore

        return float(psutil.cpu_percent(interval=0.1))
    except Exception:
        pass
    if sys.platform != "win32":
        return None
    try:
        import time

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]

        def _ft_int(ft: FILETIME) -> int:
            return (ft.dwHighDateTime << 32) | ft.dwLowDateTime

        idle1, kernel1, user1 = FILETIME(), FILETIME(), FILETIME()
        idle2, kernel2, user2 = FILETIME(), FILETIME(), FILETIME()
        if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle1), ctypes.byref(kernel1), ctypes.byref(user1)):
            return None
        time.sleep(0.15)
        if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle2), ctypes.byref(kernel2), ctypes.byref(user2)):
            return None
        idle = _ft_int(idle2) - _ft_int(idle1)
        total = (_ft_int(kernel2) - _ft_int(kernel1)) + (_ft_int(user2) - _ft_int(user1))
        if total <= 0:
            return None
        return max(0.0, min(100.0, (1.0 - (idle / total)) * 100.0))
    except Exception:
        return None


def collect_local_info_summary(text: str) -> str:
    """Collects exact CPU, RAM, and/or battery readings for instant reply."""
    low = (text or "").lower()
    want_cpu = "cpu" in low or "processor" in low
    want_ram = "ram" in low or "memory" in low
    want_bat = "battery" in low or "charging" in low or "charge" in low
    if not (want_cpu or want_ram or want_bat):
        want_cpu = want_ram = want_bat = True

    parts: list[str] = []
    if want_cpu:
        cpu = _get_cpu_percent()
        if cpu is not None:
            parts.append(f"CPU: {cpu:.1f}%")
    if want_ram:
        mem = _get_memory_windows()
        if mem is not None:
            used_gb, total_gb, pct = mem
            parts.append(f"RAM: {used_gb:.1f} / {total_gb:.1f} GB ({pct}%)")
    if want_bat:
        bat = _get_battery_windows()
        if bat is not None:
            pct, charging = bat
            state = "charging" if charging else "on battery"
            parts.append(f"Battery: {pct}% ({state})")
        elif parts or want_bat:
            parts.append("Battery: AC power (no battery)")
    return " · ".join(parts) if parts else "System metrics unavailable on this platform."
