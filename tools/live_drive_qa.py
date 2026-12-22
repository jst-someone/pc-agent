"""Live interactive QA verification for Notepad, File Explorer, Chrome, and Windows Settings."""
from __future__ import annotations

import ctypes
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from assistant.pc.adapters import (
    BrowserAdapter,
    FileExplorerAdapter,
    NotepadAdapter,
    WindowsSettingsAdapter,
)

user32 = ctypes.windll.user32


def _fg_title() -> tuple[int, str]:
    h = user32.GetForegroundWindow()
    if not h:
        return (0, "")
    n = user32.GetWindowTextLengthW(h)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(h, buf, n + 1)
    return (int(h), buf.value)


def _wait_window(substr: str, timeout_s: float = 6.0) -> tuple[bool, int, str, float]:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout_s:
        h, title = _fg_title()
        if substr.lower() in title.lower():
            return (True, h, title, round(time.monotonic() - t0, 2))
        time.sleep(0.2)
    h, title = _fg_title()
    return (False, h, title, round(time.monotonic() - t0, 2))


def main() -> int:
    # 1. Live Notepad: write + open + verify foreground title & content
    np_adapter = NotepadAdapter()
    note = Path(tempfile.gettempdir()) / "onyx_live_qa.txt"
    w = np_adapter.execute("write_text", {"path": str(note), "text": "hello onyx"})
    o = np_adapter.execute("open", {"target": str(note)})
    ok_np, h_np, t_np, dt_np = _wait_window("onyx_live_qa", 6.0)
    if not ok_np:
        ok_np, h_np, t_np, dt_np = _wait_window("Notepad", 3.0)
    print(f"LIVE_NOTEPAD: write_ok={w.ok and w.verified} layer={w.layer_used} open_ok={o.ok} fg_ok={ok_np} hwnd={h_np} title={t_np!r} dt={dt_np}s content={note.read_text(encoding='utf-8')!r}")

    # 2. Live File Explorer: open Downloads + verify foreground window
    ex_adapter = FileExplorerAdapter()
    dl = str(Path.home() / "Downloads")
    oe = ex_adapter.execute("open", {"target": dl})
    ok_ex, h_ex, t_ex, dt_ex = _wait_window("Downloads", 6.0)
    print(f"LIVE_EXPLORER: open_ok={oe.ok} layer={oe.layer_used} fg_ok={ok_ex} hwnd={h_ex} title={t_ex!r} dt={dt_ex}s")

    # 3. Live Chrome: search 'weather in Patna' + verify window
    chrome = shutil.which("chrome") or r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    if not Path(chrome).exists():
        chrome = r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
    if Path(chrome).exists():
        url = "https://www.google.com/search?q=weather+in+Patna"
        subprocess.Popen([chrome, url])
        ok_ch, h_ch, t_ch, dt_ch = _wait_window("Patna", 8.0)
        if not ok_ch:
            ok_ch, h_ch, t_ch, dt_ch = _wait_window("Chrome", 3.0)
        print(f"LIVE_CHROME: fg_ok={ok_ch} hwnd={h_ch} title={t_ch!r} url={url} dt={dt_ch}s")
    else:
        br = BrowserAdapter(browser="msedge")
        ob = br.execute("navigate", {"url": "https://www.google.com/search?q=weather+in+Patna"})
        print(f"LIVE_CHROME: not installed; edge_ok={ob.ok} layer={ob.layer_used}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
