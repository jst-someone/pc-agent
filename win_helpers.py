import ctypes
import logging
import sys

log = logging.getLogger("win_helpers")

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TOKEN_QUERY = 0x0008
TokenElevation = 20
ERROR_ACCESS_DENIED = 5

if sys.platform == "win32":
    from ctypes import wintypes

    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
    _advapi32 = ctypes.windll.advapi32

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
