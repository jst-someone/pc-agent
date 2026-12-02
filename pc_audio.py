import asyncio
import ctypes
from ctypes import wintypes
import logging
import sys
import threading

import numpy as np

log = logging.getLogger("pc_audio")

AUDIO_MAGIC = b"RPCA"


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _WAVEFORMATEX(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


def _guid_from_str(ole32, text: str) -> _GUID:
    g = _GUID()
    hr = ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(g))
    if hr != 0:
        raise OSError(f"CLSIDFromString failed: {hr:#x}")
    return g


def _vt(ptr, idx: int, restype, *argtypes):
    vt = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vt[idx])


class WasapiLoopbackStream:
    """
    Captures live Windows system playback audio via WASAPI loopback in a background
    thread and pushes stereo 16-bit PCM chunks (at device mix sample rate) to an asyncio queue.
    """

    def __init__(self):
        self.sample_rate = 48000
        self.channels = 2
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue):
        if sys.platform != "win32":
            raise RuntimeError("PC audio streaming is Windows-only")
        ready = threading.Event()
        err_holder: list[Exception] = []

        def _worker():
            ole32 = ctypes.windll.ole32
            ole32.CoInitializeEx(None, 0x0)
            p_enum = ctypes.c_void_p()
            p_dev = ctypes.c_void_p()
            p_ac = ctypes.c_void_p()
            p_cap = ctypes.c_void_p()
            p_fmt = ctypes.POINTER(_WAVEFORMATEX)()
            started_ac = False
            try:
                clsid_enum = _guid_from_str(ole32, "{BCDE0395-E52F-467C-8E3D-C4579291692E}")
                iid_enum = _guid_from_str(ole32, "{A95664D2-9614-4F35-A746-DE8DB63617E6}")
                iid_ac = _guid_from_str(ole32, "{1CB9AD4C-DBFA-4c32-B178-C2F568A703B2}")
                iid_cap = _guid_from_str(ole32, "{C8ADBD64-E71E-48a0-A4DE-185C395CD317}")

                hr = ole32.CoCreateInstance(
                    ctypes.byref(clsid_enum), None, 23, ctypes.byref(iid_enum), ctypes.byref(p_enum)
                )
                if hr != 0:
                    raise OSError(f"CoCreateInstance failed {hr:#x}")
                hr = _vt(p_enum, 4, ctypes.c_long, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(
                    p_enum, 0, 0, ctypes.byref(p_dev)
                )
                if hr != 0:
                    raise OSError(f"GetDefaultAudioEndpoint failed {hr:#x}")
                hr = _vt(
                    p_dev, 3, ctypes.c_long, ctypes.POINTER(_GUID), wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
                )(p_dev, ctypes.byref(iid_ac), 23, None, ctypes.byref(p_ac))
                if hr != 0:
                    raise OSError(f"Activate IAudioClient failed {hr:#x}")
                hr = _vt(p_ac, 8, ctypes.c_long, ctypes.POINTER(ctypes.POINTER(_WAVEFORMATEX)))(
                    p_ac, ctypes.byref(p_fmt)
                )
                if hr != 0:
                    raise OSError(f"GetMixFormat failed {hr:#x}")

                fmt = p_fmt.contents
                self.sample_rate = int(fmt.nSamplesPerSec)
                src_channels = max(1, int(fmt.nChannels))
                src_bits = int(fmt.wBitsPerSample)
                src_tag = int(fmt.wFormatTag)
                self.channels = 2 if src_channels >= 2 else 1

                # AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
                hr = _vt(
                    p_ac, 3, ctypes.c_long, ctypes.c_int, wintypes.DWORD, ctypes.c_longlong, ctypes.c_longlong, ctypes.c_void_p, ctypes.c_void_p
                )(p_ac, 0, 0x00020000, 10000000, 0, p_fmt, None)
                if hr != 0:
                    raise OSError(f"IAudioClient.Initialize loopback failed {hr:#x}")
                hr = _vt(p_ac, 14, ctypes.c_long, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(
                    p_ac, ctypes.byref(iid_cap), ctypes.byref(p_cap)
                )
                if hr != 0:
                    raise OSError(f"GetService IAudioCaptureClient failed {hr:#x}")
                hr = _vt(p_ac, 10, ctypes.c_long)(p_ac)
                if hr != 0:
                    raise OSError(f"IAudioClient.Start failed {hr:#x}")
                started_ac = True
                ready.set()

                get_next_pkt = _vt(p_cap, 5, ctypes.c_long, ctypes.POINTER(wintypes.UINT))
                get_buf = _vt(
                    p_cap,
                    3,
                    ctypes.c_long,
                    ctypes.POINTER(ctypes.c_void_p),
                    ctypes.POINTER(wintypes.UINT),
                    ctypes.POINTER(wintypes.DWORD),
                    ctypes.c_void_p,
                    ctypes.c_void_p,
                )
                rel_buf = _vt(p_cap, 4, ctypes.c_long, wintypes.UINT)

                block_align = int(fmt.nBlockAlign)
                is_float = src_bits == 32 and src_tag in (3, 65534)

                while not self._stop.is_set():
                    pkt_frames = wintypes.UINT(0)
                    hr = get_next_pkt(p_cap, ctypes.byref(pkt_frames))
                    if hr != 0:
                        break
                    if pkt_frames.value == 0:
                        self._stop.wait(0.015)
                        continue
                    data_ptr = ctypes.c_void_p()
                    num_frames = wintypes.UINT(0)
                    flags = wintypes.DWORD(0)
                    hr = get_buf(
                        p_cap,
                        ctypes.byref(data_ptr),
                        ctypes.byref(num_frames),
                        ctypes.byref(flags),
                        None,
                        None,
                    )
                    if hr != 0:
                        break
                    try:
                        n = int(num_frames.value)
                        # AUDCLNT_BUFFERFLAGS_SILENT = 0x2
                        if n > 0 and (flags.value & 0x2) == 0 and data_ptr.value:
                            raw = ctypes.string_at(data_ptr.value, n * block_align)
                            if is_float:
                                arr = np.frombuffer(raw, dtype=np.float32).reshape(-1, src_channels)
                                if src_channels > 2:
                                    arr = arr[:, :2]
                                pcm = np.clip(arr * 32767.0, -32768.0, 32767.0).astype("<i2").tobytes()
                            elif src_bits == 16:
                                arr = np.frombuffer(raw, dtype="<i2").reshape(-1, src_channels)
                                if src_channels > 2:
                                    arr = arr[:, :2]
                                pcm = arr.tobytes()
                            else:
                                pcm = b""
                            if pcm:
                                def _push(chunk=AUDIO_MAGIC + pcm):
                                    if queue.qsize() > 8:
                                        try:
                                            queue.get_nowait()
                                        except asyncio.QueueEmpty:
                                            pass
                                    try:
                                        queue.put_nowait(chunk)
                                    except asyncio.QueueFull:
                                        pass
                                loop.call_soon_threadsafe(_push)
                    finally:
                        rel_buf(p_cap, num_frames)
            except Exception as e:
                err_holder.append(e)
                ready.set()
            finally:
                if started_ac and p_ac.value:
                    try:
                        _vt(p_ac, 11, ctypes.c_long)(p_ac)
                    except Exception:
                        pass
                if p_fmt:
                    ole32.CoTaskMemFree(p_fmt)
                for ptr in (p_cap, p_ac, p_dev, p_enum):
                    if ptr.value:
                        try:
                            _vt(ptr, 2, ctypes.c_ulong)(ptr)
                        except Exception:
                            pass
                ole32.CoUninitialize()

        self._thread = threading.Thread(target=_worker, daemon=True, name="wasapi-loopback")
        self._thread.start()
        ready.wait(timeout=3.0)
        if err_holder:
            raise err_holder[0]

    def stop(self):
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
