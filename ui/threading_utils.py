"""UI-thread marshaller (`ui_call`), background worker helper (`run_bg`), and Tk stall watchdog.

Cross-thread calls NEVER invoke `root.after()` or touch Tcl/Tk from worker threads; instead,
they enqueue callbacks into a pure-Python `queue.Queue` drained on the UI thread, avoiding
`Tcl_AsyncDelete` / cross-thread interpreter panics in CPython/Tk.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any, Callable

log = logging.getLogger("ui.threading")

_state_lock = threading.Lock()
_ui_thread_ids: set[int] = set()
_alive_roots: dict[int, Any] = {}
_root_queues: dict[int, queue.SimpleQueue] = {}
_pump_ids: dict[int, Any] = {}


def _resolve_root(widget: Any) -> Any:
    if widget is None:
        return None
    try:
        return widget.winfo_toplevel() if hasattr(widget, "winfo_toplevel") else widget
    except Exception:
        return widget


def register_ui_root(root: Any) -> None:
    """Marks `root` (or its toplevel) alive, records the UI thread ID, and starts the queue pump."""
    top = _resolve_root(root)
    if top is None:
        return
    tid = threading.get_ident()
    rid = id(top)
    already = False
    with _state_lock:
        _ui_thread_ids.add(tid)
        already = rid in _alive_roots
        _alive_roots[rid] = top
        if rid not in _root_queues:
            _root_queues[rid] = queue.SimpleQueue()
    if already:
        return

    def _pump() -> None:
        with _state_lock:
            alive_top = _alive_roots.get(rid)
            q = _root_queues.get(rid)
        if alive_top is None or q is None:
            return
        try:
            if hasattr(alive_top, "winfo_exists") and not alive_top.winfo_exists():
                unregister_ui_root(alive_top)
                return
        except Exception:
            unregister_ui_root(alive_top)
            return

        # Drain all pending cross-thread UI callbacks
        while True:
            try:
                target_w, fn, delay_ms = q.get_nowait()
            except queue.Empty:
                break
            try:
                if hasattr(target_w, "winfo_exists") and not target_w.winfo_exists():
                    continue
                if delay_ms > 0:
                    target_w.after(delay_ms, lambda f=fn, tw=target_w: (not hasattr(tw, "winfo_exists") or tw.winfo_exists()) and f())
                else:
                    fn()
            except Exception:
                log.exception("Unhandled error in marshalled ui_call callback")

        try:
            aid = alive_top.after(15, _pump)
            with _state_lock:
                _pump_ids[rid] = aid
        except Exception:
            unregister_ui_root(alive_top)

    def _on_destroy(event=None):
        if event is not None and getattr(event, "widget", None) is not top:
            return
        unregister_ui_root(top)

    try:
        top.bind("<Destroy>", _on_destroy, add="+")
        aid = top.after(15, _pump)
        with _state_lock:
            _pump_ids[rid] = aid
    except Exception:
        pass


def unregister_ui_root(root: Any) -> None:
    top = _resolve_root(root)
    if top is None:
        return
    rid = id(top)
    with _state_lock:
        _alive_roots.pop(rid, None)
        _root_queues.pop(rid, None)
        aid = _pump_ids.pop(rid, None)
    if aid is not None:
        try:
            top.after_cancel(aid)
        except Exception:
            pass


def is_ui_thread() -> bool:
    """True when executing on a registered Tk UI thread (or before any root is registered)."""
    with _state_lock:
        if not _ui_thread_ids:
            return True
        return threading.get_ident() in _ui_thread_ids


def assert_ui_thread(op: str = "Tk widget access") -> None:
    if not is_ui_thread():
        raise RuntimeError(f"Illegal off-thread {op} on worker thread {threading.current_thread().name!r}")


def ui_call(widget: Any, fn: Callable[[], Any], *, delay_ms: int = 0) -> bool:
    """Marshals `fn()` safely onto `widget`'s Tk event loop without calling Tcl from worker threads."""
    if widget is None or fn is None:
        return False

    if is_ui_thread():
        try:
            if hasattr(widget, "winfo_exists") and not widget.winfo_exists():
                return False
            if delay_ms <= 0:
                widget.after(0, lambda: (not hasattr(widget, "winfo_exists") or widget.winfo_exists()) and fn())
            else:
                widget.after(int(delay_ms), lambda: (not hasattr(widget, "winfo_exists") or widget.winfo_exists()) and fn())
            return True
        except Exception:
            return False

    # Worker thread path: pure-Python queue ONLY (never touches Tcl/Tk objects!).
    with _state_lock:
        wid = id(widget)
        # Prefer explicit top-level queue if registered, otherwise check single active root queue
        q = _root_queues.get(wid)
        if q is None:
            parent_top = getattr(widget, "_ui_root_id", None)
            if parent_top is not None:
                q = _root_queues.get(parent_top)
        if q is None and len(_root_queues) == 1:
            q = next(iter(_root_queues.values()))
        if q is None:
            return False
        q.put((widget, fn, max(0, int(delay_ms))))
        return True


def run_bg(
    widget: Any,
    work_fn: Callable[[], Any],
    *,
    on_done: Callable[[Any], None] | None = None,
    on_error: Callable[[Exception], None] | None = None,
    name: str = "ui-worker",
) -> threading.Thread:
    """Executes `work_fn()` on a daemon thread and marshals `on_done`/`on_error` back via `ui_call`."""
    if is_ui_thread() and widget is not None:
        register_ui_root(widget)
        try:
            widget._ui_root_id = id(_resolve_root(widget))
        except Exception:
            pass

    def _worker() -> None:
        try:
            res = work_fn()
        except Exception as exc:
            if on_error is not None:
                ui_call(widget, lambda e=exc: on_error(e))
            else:
                log.debug("Background UI worker %s failed: %s", name, exc)
            return
        if on_done is not None:
            ui_call(widget, lambda r=res: on_done(r))

    t = threading.Thread(target=_worker, daemon=True, name=name)
    t.start()
    return t


class UiStallWatchdog:
    """Measures Tk event-loop responsiveness and logs any stall exceeding `threshold_ms` (default 500 ms)."""

    def __init__(
        self,
        root: Any,
        *,
        interval_ms: int = 100,
        threshold_ms: float = 500.0,
        clock: Callable[[], float] | None = None,
        on_stall: Callable[[float], None] | None = None,
    ) -> None:
        self.root = root
        self.interval_ms = max(20, int(interval_ms))
        self.threshold_ms = float(threshold_ms)
        self._clock = clock or time.monotonic
        self._on_stall = on_stall
        self._running = False
        self._after_id = None
        self._expected_ts = 0.0
        self.max_stall_ms: float = 0.0
        self.stalls: list[dict[str, float]] = []

    def start(self) -> None:
        if self._running or self.root is None:
            return
        self._running = True
        self._schedule_next()

    def stop(self) -> None:
        self._running = False
        aid = self._after_id
        self._after_id = None
        if aid is not None and self.root is not None:
            try:
                self.root.after_cancel(aid)
            except Exception:
                pass

    def _schedule_next(self) -> None:
        if not self._running:
            return
        self._expected_ts = float(self._clock()) + (self.interval_ms / 1000.0)
        try:
            self._after_id = self.root.after(self.interval_ms, self._tick)
        except Exception:
            self._running = False
            self._after_id = None

    def _tick(self) -> None:
        self._after_id = None
        if not self._running:
            return
        now = float(self._clock())
        stall_ms = max(0.0, (now - self._expected_ts) * 1000.0)
        if stall_ms > self.max_stall_ms:
            self.max_stall_ms = stall_ms
        if stall_ms > self.threshold_ms:
            self.stalls.append({"ts": now, "stall_ms": round(stall_ms, 1)})
            log.warning("UI thread stall detected: %.1f ms (threshold %.0f ms)", stall_ms, self.threshold_ms)
            if self._on_stall is not None:
                try:
                    self._on_stall(stall_ms)
                except Exception:
                    pass
        self._schedule_next()
