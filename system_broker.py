import asyncio
import ctypes
from ctypes import wintypes
import hmac
import json
import logging
import os
from pathlib import Path
import sys

import websockets

BROKER_HOST = "127.0.0.1"
BROKER_PORT = 8769
PROGRAM_DATA_DIR = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "RemotePC"
KEY_PATH = PROGRAM_DATA_DIR / "broker.key"
LOG_PATH = PROGRAM_DATA_DIR / "system_broker.log"
WORKER_PATH = Path(__file__).resolve().with_name("winlogon_worker.py")

PROGRAM_DATA_DIR.mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    filename=str(LOG_PATH),
    format="%(asctime)s %(levelname)s broker: %(message)s",
)
log = logging.getLogger("broker")

_kernel32 = ctypes.windll.kernel32
_advapi32 = ctypes.windll.advapi32

TOKEN_ALL_ACCESS = 0x000F01FF
SecurityImpersonation = 2
TokenPrimary = 1
TokenSessionId = 12
CREATE_NO_WINDOW = 0x08000000
CREATE_UNICODE_ENVIRONMENT = 0x00000400


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(wintypes.BYTE)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


_kernel32.GetCurrentProcess.restype = wintypes.HANDLE
_kernel32.WTSGetActiveConsoleSessionId.restype = wintypes.DWORD
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
_kernel32.TerminateProcess.restype = wintypes.BOOL

_advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
_advapi32.OpenProcessToken.restype = wintypes.BOOL
_advapi32.DuplicateTokenEx.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    ctypes.c_void_p,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.POINTER(wintypes.HANDLE),
]
_advapi32.DuplicateTokenEx.restype = wintypes.BOOL
_advapi32.SetTokenInformation.argtypes = [
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.DWORD,
]
_advapi32.SetTokenInformation.restype = wintypes.BOOL
_advapi32.CreateProcessAsUserW.argtypes = [
    wintypes.HANDLE,
    wintypes.LPCWSTR,
    wintypes.LPWSTR,
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.BOOL,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.LPCWSTR,
    ctypes.POINTER(_STARTUPINFOW),
    ctypes.POINTER(_PROCESS_INFORMATION),
]
_advapi32.CreateProcessAsUserW.restype = wintypes.BOOL


def _load_secret() -> str:
    if not KEY_PATH.exists():
        return ""
    return KEY_PATH.read_text(encoding="utf-8").strip()


def spawn_winlogon_worker() -> int | None:
    """
    Spawns winlogon_worker.py in the active console session directly inside
    winsta0\\winlogon using a SYSTEM token with TokenSessionId set.
    """
    session_id = _kernel32.WTSGetActiveConsoleSessionId()
    if session_id == 0xFFFFFFFF:
        log.warning("No active console session")
        return None

    h_token = wintypes.HANDLE()
    if not _advapi32.OpenProcessToken(_kernel32.GetCurrentProcess(), TOKEN_ALL_ACCESS, ctypes.byref(h_token)):
        log.error("OpenProcessToken failed: %s", ctypes.GetLastError())
        return None

    h_dup = wintypes.HANDLE()
    try:
        if not _advapi32.DuplicateTokenEx(
            h_token, TOKEN_ALL_ACCESS, None, SecurityImpersonation, TokenPrimary, ctypes.byref(h_dup)
        ):
            log.error("DuplicateTokenEx failed: %s", ctypes.GetLastError())
            return None

        sid = wintypes.DWORD(session_id)
        if not _advapi32.SetTokenInformation(h_dup, TokenSessionId, ctypes.byref(sid), ctypes.sizeof(sid)):
            log.error("SetTokenInformation(TokenSessionId) failed: %s", ctypes.GetLastError())
            return None

        si = _STARTUPINFOW()
        si.cb = ctypes.sizeof(_STARTUPINFOW)
        si.lpDesktop = "winsta0\\winlogon"
        pi = _PROCESS_INFORMATION()

        py_exe = sys.executable
        cmd_line = f'"{py_exe}" "{WORKER_PATH}"'
        ok = _advapi32.CreateProcessAsUserW(
            h_dup,
            py_exe,
            cmd_line,
            None,
            None,
            False,
            CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT,
            None,
            str(WORKER_PATH.parent),
            ctypes.byref(si),
            ctypes.byref(pi),
        )
        if not ok:
            log.error("CreateProcessAsUserW failed: %s", ctypes.GetLastError())
            return None

        _kernel32.CloseHandle(pi.hThread)
        _kernel32.CloseHandle(pi.hProcess)
        log.info("Spawned winlogon_worker pid=%s in session %s", pi.dwProcessId, session_id)
        return int(pi.dwProcessId)
    finally:
        if h_dup:
            _kernel32.CloseHandle(h_dup)
        _kernel32.CloseHandle(h_token)


def send_sas():
    try:
        ctypes.windll.sas.SendSAS(False)
        log.info("Sent SAS (Ctrl+Alt+Del)")
    except Exception as e:
        log.warning("SendSAS failed: %s", e)


active_agent_ws = None
active_worker_ws = None


async def handle_conn(ws):
    global active_agent_ws, active_worker_ws
    expected = _load_secret()
    if not expected:
        await ws.close(1008, "missing key")
        return

    try:
        raw = await asyncio.wait_for(ws.recv(), timeout=5)
        hello = json.loads(raw)
    except Exception:
        await ws.close()
        return

    if not isinstance(hello, dict) or not hmac.compare_digest(str(hello.get("secret", "")), expected):
        await ws.close(1008, "unauthorized")
        return

    role = hello.get("type")
    if role == "broker_auth":
        active_agent_ws = ws
        await ws.send(json.dumps({"type": "broker_ok"}))
        try:
            async for msg in ws:
                if not isinstance(msg, str):
                    continue
                try:
                    data = json.loads(msg)
                except ValueError:
                    continue
                t = data.get("type")
                if t == "start_winlogon":
                    if active_worker_ws is None:
                        await asyncio.to_thread(spawn_winlogon_worker)
                elif t == "send_sas":
                    await asyncio.to_thread(send_sas)
                elif t == "stop_winlogon":
                    if active_worker_ws is not None:
                        try:
                            await active_worker_ws.send(json.dumps({"type": "stop"}))
                        except Exception:
                            pass
                elif active_worker_ws is not None:
                    try:
                        await active_worker_ws.send(msg)
                    except Exception:
                        pass
        except websockets.ConnectionClosed:
            pass
        finally:
            if active_agent_ws is ws:
                active_agent_ws = None
            if active_worker_ws is not None:
                try:
                    await active_worker_ws.send(json.dumps({"type": "stop"}))
                except Exception:
                    pass
    elif role == "worker_hello":
        active_worker_ws = ws
        try:
            async for msg in ws:
                if active_agent_ws is not None:
                    try:
                        await active_agent_ws.send(msg)
                    except Exception:
                        pass
        except websockets.ConnectionClosed:
            pass
        finally:
            if active_worker_ws is ws:
                active_worker_ws = None


async def main():
    log.info("Starting RemotePC System Broker on %s:%s", BROKER_HOST, BROKER_PORT)
    async with websockets.serve(handle_conn, BROKER_HOST, BROKER_PORT, max_size=4 * 1024 * 1024):
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
