import ctypes
import logging
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

log = logging.getLogger("win_helpers")

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TOKEN_ADJUST_PRIVILEGES = 0x0020
SE_PRIVILEGE_ENABLED = 0x00000002
TokenElevation = 20
ERROR_ACCESS_DENIED = 5

if sys.platform == "win32":
    from ctypes import wintypes

    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
    _advapi32 = ctypes.windll.advapi32
    _powrprof = ctypes.windll.powrprof

    class _LUID(ctypes.Structure):
        _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]

    class _LUID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Luid", _LUID), ("Attributes", wintypes.DWORD)]

    class _TOKEN_PRIVILEGES(ctypes.Structure):
        _fields_ = [("PrivilegeCount", wintypes.DWORD), ("Privileges", _LUID_AND_ATTRIBUTES * 1)]

    _kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
    _kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalLock.restype = ctypes.c_void_p
    _kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalUnlock.restype = wintypes.BOOL
    _kernel32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalFree.restype = wintypes.HGLOBAL
    _kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _user32.OpenInputDesktop.restype = wintypes.HDESK
    _user32.CloseDesktop.argtypes = [wintypes.HDESK]
    _user32.CloseDesktop.restype = wintypes.BOOL
    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _user32.OpenClipboard.restype = wintypes.BOOL
    _user32.CloseClipboard.restype = wintypes.BOOL
    _user32.EmptyClipboard.restype = wintypes.BOOL
    _user32.GetClipboardData.argtypes = [wintypes.UINT]
    _user32.GetClipboardData.restype = wintypes.HANDLE
    _user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    _user32.SetClipboardData.restype = wintypes.HANDLE
    _user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    _user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
    _user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.LockWorkStation.restype = wintypes.BOOL

    _advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    _advapi32.OpenProcessToken.restype = wintypes.BOOL
    _advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _advapi32.GetTokenInformation.restype = wintypes.BOOL
    _advapi32.LookupPrivilegeValueW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.POINTER(_LUID)]
    _advapi32.LookupPrivilegeValueW.restype = wintypes.BOOL
    _advapi32.AdjustTokenPrivileges.argtypes = [
        wintypes.HANDLE,
        wintypes.BOOL,
        ctypes.POINTER(_TOKEN_PRIVILEGES),
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    _advapi32.AdjustTokenPrivileges.restype = wintypes.BOOL
    _powrprof.SetSuspendState.argtypes = [wintypes.BOOLEAN, wintypes.BOOLEAN, wintypes.BOOLEAN]
    _powrprof.SetSuspendState.restype = wintypes.BOOLEAN


def _is_process_elevated(proc_handle) -> bool | None:
    token = wintypes.HANDLE()
    if not _advapi32.OpenProcessToken(proc_handle, TOKEN_QUERY, ctypes.byref(token)):
        return None
    try:
        elevated = wintypes.DWORD(0)
        ret_len = wintypes.DWORD(0)
        ok = _advapi32.GetTokenInformation(
            token,
            TokenElevation,
            ctypes.byref(elevated),
            ctypes.sizeof(elevated),
            ctypes.byref(ret_len),
        )
        if not ok:
            return None
        return bool(elevated.value)
    finally:
        _kernel32.CloseHandle(token)


def get_uac_or_elevated_status() -> tuple[bool, str]:
    """
    Returns (active, reason) where active=True if the user is on a secure desktop
    (UAC prompt / lock screen) or the foreground window is elevated while the
    agent itself is running unelevated.
    """
    if sys.platform != "win32":
        return False, ""

    # If the agent itself is elevated, Windows allows injecting into elevated UI.
    self_elevated = _is_process_elevated(_kernel32.GetCurrentProcess())
    if self_elevated:
        return False, ""

    hdesk = _user32.OpenInputDesktop(0, False, 0)
    if not hdesk:
        return True, "secure_desktop"
    _user32.CloseDesktop(hdesk)

    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return False, ""
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return False, ""

    proc = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not proc:
        if ctypes.GetLastError() == ERROR_ACCESS_DENIED:
            return True, "elevated_window"
        return False, ""
    try:
        elevated = _is_process_elevated(proc)
        if elevated:
            return True, "elevated_window"
        return False, ""
    finally:
        _kernel32.CloseHandle(proc)


def get_clipboard_seq() -> int:
    if sys.platform != "win32":
        return 0
    return int(_user32.GetClipboardSequenceNumber())


def get_clipboard_text(max_chars: int = 32768) -> str | None:
    if sys.platform != "win32":
        return None
    if not _user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return None
    if not _user32.OpenClipboard(None):
        return None
    try:
        handle = _user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            text = ctypes.wstring_at(ptr)
            if not text:
                return None
            return text[:max_chars]
        finally:
            _kernel32.GlobalUnlock(handle)
    except Exception:
        return None
    finally:
        _user32.CloseClipboard()


def set_clipboard_text(text: str) -> bool:
    if sys.platform != "win32" or not isinstance(text, str):
        return False
    encoded = (text + "\0").encode("utf-16-le")
    hmem = _kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
    if not hmem:
        return False
    ptr = _kernel32.GlobalLock(hmem)
    if not ptr:
        _kernel32.GlobalFree(hmem)
        return False
    try:
        ctypes.memmove(ptr, encoded, len(encoded))
    finally:
        _kernel32.GlobalUnlock(hmem)

    if not _user32.OpenClipboard(None):
        _kernel32.GlobalFree(hmem)
        return False
    try:
        _user32.EmptyClipboard()
        if not _user32.SetClipboardData(CF_UNICODETEXT, hmem):
            _kernel32.GlobalFree(hmem)
            return False
        return True
    finally:
        _user32.CloseClipboard()


def _enable_shutdown_privilege() -> bool:
    if sys.platform != "win32":
        return False
    luid = _LUID()
    if not _advapi32.LookupPrivilegeValueW(None, "SeShutdownPrivilege", ctypes.byref(luid)):
        return False
    token = wintypes.HANDLE()
    if not _advapi32.OpenProcessToken(
        _kernel32.GetCurrentProcess(), TOKEN_ADJUST_PRIVILEGES | TOKEN_QUERY, ctypes.byref(token)
    ):
        return False
    try:
        tp = _TOKEN_PRIVILEGES()
        tp.PrivilegeCount = 1
        tp.Privileges[0].Luid = luid
        tp.Privileges[0].Attributes = SE_PRIVILEGE_ENABLED
        _advapi32.AdjustTokenPrivileges(token, False, ctypes.byref(tp), 0, None, None)
        return ctypes.GetLastError() == 0
    finally:
        _kernel32.CloseHandle(token)


def sleep_pc() -> bool:
    """
    Put Windows into Sleep (Standby, bHibernate=False) via SetSuspendState.
    Never uses rundll32 SetSuspendState because rundll32 passes an HWND as the
    first argument (bHibernate != 0), which hibernates/powers off the PC instead.
    """
    if sys.platform != "win32":
        return False
    _enable_shutdown_privilege()
    ok = bool(_powrprof.SetSuspendState(False, False, False))
    if not ok:
        log.warning("SetSuspendState failed (GetLastError=%s)", ctypes.GetLastError())
    return ok


def lock_pc() -> bool:
    """Lock the current Windows workstation (Winlogon secure desktop)."""
    if sys.platform != "win32":
        return False
    ok = bool(_user32.LockWorkStation())
    if not ok:
        log.warning("LockWorkStation failed (GetLastError=%s)", ctypes.GetLastError())
    return ok


# --- Windows Master Volume & Mute via CoreAudio COM (IAudioEndpointVolume) ---
class _COMGUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


def _with_endpoint_volume(fn):
    if sys.platform != "win32":
        return {"supported": False, "percent": 0, "muted": False}
    ole32 = ctypes.windll.ole32
    ole32.CoInitialize(None)
    p_enum = ctypes.c_void_p()
    p_dev = ctypes.c_void_p()
    p_vol = ctypes.c_void_p()

    def _release(ptr):
        if ptr and ptr.value:
            try:
                vt = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
                ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vt[2])(ptr)
            except Exception:
                pass

    try:
        clsid_enum, iid_enum, iid_vol = _COMGUID(), _COMGUID(), _COMGUID()
        ole32.IIDFromString("{BCDE0395-E52F-467C-8E3D-C4579291692E}", ctypes.byref(clsid_enum))
        ole32.IIDFromString("{A95664D2-9614-4F35-A746-DE8DB63617E6}", ctypes.byref(iid_enum))
        ole32.IIDFromString("{5CDF2C82-841E-4546-9722-0CF74078229A}", ctypes.byref(iid_vol))
        if ole32.CoCreateInstance(ctypes.byref(clsid_enum), None, 23, ctypes.byref(iid_enum), ctypes.byref(p_enum)) != 0:
            return {"supported": False, "percent": 0, "muted": False}
        vt_enum = ctypes.cast(p_enum, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        get_def = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))(vt_enum[4])
        if get_def(p_enum, 0, 1, ctypes.byref(p_dev)) != 0:
            return {"supported": False, "percent": 0, "muted": False}
        vt_dev = ctypes.cast(p_dev, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        activate = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_COMGUID), ctypes.c_uint, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vt_dev[3])
        if activate(p_dev, ctypes.byref(iid_vol), 23, None, ctypes.byref(p_vol)) != 0:
            return {"supported": False, "percent": 0, "muted": False}
        vt_vol = ctypes.cast(p_vol, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return fn(p_vol, vt_vol)
    except Exception as e:
        log.warning("CoreAudio volume error: %s", e)
        return {"supported": False, "percent": 0, "muted": False}
    finally:
        _release(p_vol)
        _release(p_dev)
        _release(p_enum)
        try:
            ole32.CoUninitialize()
        except Exception:
            pass


def _read_vol_tuple(p_vol, vt_vol) -> dict:
    get_scalar = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float))(vt_vol[9])
    get_mute = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(wintypes.BOOL))(vt_vol[15])
    level = ctypes.c_float(0.0)
    muted = wintypes.BOOL(False)
    get_scalar(p_vol, ctypes.byref(level))
    get_mute(p_vol, ctypes.byref(muted))
    return {"supported": True, "percent": max(0, min(100, int(round(level.value * 100.0)))), "muted": bool(muted.value)}


def get_volume_state() -> dict:
    return _with_endpoint_volume(_read_vol_tuple)


def set_volume_percent(percent: int) -> dict:
    clamped = max(0, min(100, int(percent)))

    def _op(p_vol, vt_vol):
        set_scalar = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_float, ctypes.c_void_p)(vt_vol[7])
        set_scalar(p_vol, ctypes.c_float(clamped / 100.0), None)
        return _read_vol_tuple(p_vol, vt_vol)

    return _with_endpoint_volume(_op)


def set_volume_mute(muted: bool | None = None) -> dict:
    def _op(p_vol, vt_vol):
        cur = _read_vol_tuple(p_vol, vt_vol)
        target = (not cur["muted"]) if muted is None else bool(muted)
        set_mute = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, wintypes.BOOL, ctypes.c_void_p)(vt_vol[14])
        set_mute(p_vol, wintypes.BOOL(1 if target else 0), None)
        return _read_vol_tuple(p_vol, vt_vol)

    return _with_endpoint_volume(_op)


class LaserOverlay:
    """Click-through topmost red laser dot shown on the Windows desktop during Presentation Mode."""

    def __init__(self):
        self._lock = threading.Lock()
        self._pos = None  # (abs_x, abs_y) or None
        self._last_ts = 0.0
        self._started = False

    def _ensure_started(self):
        if self._started or sys.platform != "win32":
            return
        self._started = True
        threading.Thread(target=self._ui_loop, daemon=True).start()

    def move(self, nx: float, ny: float, screen_w: int, screen_h: int, offset_x: int = 0, offset_y: int = 0):
        self._ensure_started()
        ax = int(offset_x + max(0.0, min(1.0, nx)) * max(1, screen_w))
        ay = int(offset_y + max(0.0, min(1.0, ny)) * max(1, screen_h))
        with self._lock:
            self._pos = (ax, ay)
            self._last_ts = time.monotonic()

    def hide(self):
        with self._lock:
            self._pos = None

    def _ui_loop(self):
        try:
            import tkinter as tk

            root = tk.Tk()
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            bg_key = "#010203"
            root.configure(bg=bg_key)
            try:
                root.attributes("-transparentcolor", bg_key)
            except Exception:
                pass
            size = 28
            canvas = tk.Canvas(root, width=size, height=size, bg=bg_key, highlightthickness=0)
            canvas.pack()
            canvas.create_oval(2, 2, size - 2, size - 2, fill="#EF4444", outline="#FCA5A5", width=2)
            root.withdraw()

            try:
                hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
                ex = ctypes.windll.user32.GetWindowLongW(hwnd, -20)  # GWL_EXSTYLE
                ctypes.windll.user32.SetWindowLongW(hwnd, -20, ex | 0x80000 | 0x20 | 0x80)  # LAYERED | TRANSPARENT | TOOLWINDOW
            except Exception:
                pass

            visible = False

            def _tick():
                nonlocal visible
                with self._lock:
                    pos = self._pos
                    age = time.monotonic() - self._last_ts
                if pos is not None and age < 1.6:
                    x, y = pos[0] - size // 2, pos[1] - size // 2
                    root.geometry(f"{size}x{size}+{x}+{y}")
                    if not visible:
                        root.deiconify()
                        visible = True
                elif visible:
                    root.withdraw()
                    visible = False
                root.after(20, _tick)

            root.after(20, _tick)
            root.mainloop()
        except Exception as e:
            log.debug("LaserOverlay unavailable: %s", e)


def _resolve_send_command(agent_dir: Path | None = None) -> tuple[str, str, str, str]:
    """Returns (command_line_with_%1, target_exe, base_args, icon_spec)."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return f'"{exe}" --send "%1"', str(exe), "--send", f'"{exe}",0'
    base = (agent_dir or Path(__file__).resolve().parent)
    sibling_exe = base / "RemotePCAgent.exe"
    if sibling_exe.is_file():
        return f'"{sibling_exe}" --send "%1"', str(sibling_exe), "--send", f'"{sibling_exe}",0'
    py_exe = Path(sys.executable).resolve()
    pyw = py_exe.with_name("pythonw.exe")
    runner = pyw if pyw.is_file() else py_exe
    agent_py = base / "agent.py"
    ico = base / "app_logo.ico"
    icon_spec = f'"{ico}",0' if ico.is_file() else "shell32.dll,-16763"
    return f'"{runner}" "{agent_py}" --send "%1"', str(runner), f'"{agent_py}" --send', icon_spec


_WIN11_CLASSIC_CLSID = r"Software\Classes\CLSID\{86ca1aa0-34aa-4e8b-a509-50c905bae2a2}\InprocServer32"


def is_win11_classic_context_menu_enabled() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _WIN11_CLASSIC_CLSID, 0, winreg.KEY_READ):
            return True
    except OSError:
        return False


def set_win11_classic_context_menu(enabled: bool, restart_explorer: bool = True) -> bool:
    """Enables/disables the classic Explorer right-click menu on Windows 11 so 'Send to' shows at top level."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        if enabled:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _WIN11_CLASSIC_CLSID) as k:
                winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "")
        else:
            parent = r"Software\Classes\CLSID\{86ca1aa0-34aa-4e8b-a509-50c905bae2a2}"
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, _WIN11_CLASSIC_CLSID)
            except OSError:
                pass
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, parent)
            except OSError:
                pass
        try:
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
        except Exception:
            pass
        if restart_explorer:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.run(["taskkill", "/F", "/IM", "explorer.exe"], capture_output=True, timeout=5, creationflags=flags)
            subprocess.Popen(["explorer.exe"], creationflags=flags)
        return True
    except Exception as e:
        log.debug("Failed toggling Win11 classic context menu: %s", e)
        return False


def ensure_shell_send_menu(agent_dir: Path | None = None) -> bool:
    """Registers Windows File Explorer right-click (files + folders) & SendTo entries for sending items to connected devices."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        cmd_line, target_exe, base_args, icon_spec = _resolve_send_command(agent_dir)
        label = "Send to Mobile / Connected Device"
        for key_path in (
            r"Software\Classes\*\shell\RemotePCSendToMobile",
            r"Software\Classes\Directory\shell\RemotePCSendToMobile",
        ):
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as k:
                winreg.SetValueEx(k, "", 0, winreg.REG_SZ, label)
                winreg.SetValueEx(k, "Icon", 0, winreg.REG_SZ, icon_spec)
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path + r"\command") as ck:
                winreg.SetValueEx(ck, "", 0, winreg.REG_SZ, cmd_line)

        sendto_dir = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "SendTo"
        if sendto_dir.is_dir():
            lnk_path = sendto_dir / "Mobile or Connected Device.lnk"
            lnk_icon = icon_spec.replace('"', "")
            ps = (
                "$w = New-Object -ComObject WScript.Shell; "
                f"$s = $w.CreateShortcut('{str(lnk_path).replace(chr(39), chr(39)*2)}'); "
                f"$s.TargetPath = '{target_exe.replace(chr(39), chr(39)*2)}'; "
                f"$s.Arguments = '{base_args.replace(chr(39), chr(39)*2)}'; "
                f"$s.WorkingDirectory = '{str(Path(target_exe).parent).replace(chr(39), chr(39)*2)}'; "
                f"$s.IconLocation = '{lnk_icon.replace(chr(39), chr(39)*2)}'; "
                "$s.Save()"
            )
            subprocess.run(
                ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
                capture_output=True,
                timeout=6,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

        try:
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
        except Exception:
            pass
        return True
    except Exception as e:
        log.debug("Failed to install Explorer context menu: %s", e)
        return False
