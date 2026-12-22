"""Automated multi-DPI, multi-size, dark/light UI layout validator and PNG snapshot generator."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import tkinter as tk
from typing import Any

PC_AGENT_DIR = Path(__file__).resolve().parent.parent
if str(PC_AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(PC_AGENT_DIR))

from pairing import DEFAULT_UI_PREFS  # noqa: E402
from ui.app_shell import AppShell  # noqa: E402
from ui.components import ConfirmDialog  # noqa: E402
from ui.pages.assistant_parts import build_confirmation_dialog  # noqa: E402
from ui.quick_command_bar import QuickCommandBar  # noqa: E402
from ui.theme import px, sync_tk_scaling, theme_mgr  # noqa: E402
from ui.window_manager import get_monitor_work_area  # noqa: E402

ALL_PAGES = (
    "dashboard",
    "assistant",
    "phone",
    "messages",
    "calls",
    "photos",
    "devices",
    "activity",
    "pairing",
    "settings",
)

ALL_SCALES = (1.0, 1.25, 1.5, 2.0)
ALL_SIZES = ("min", "default")
ALL_THEMES = ("dark", "light")


class SnapshotController:
    """Deterministic fake controller providing rich non-network data for every page and dialog."""

    def __init__(self, theme: str = "dark") -> None:
        self._ui_prefs = dict(DEFAULT_UI_PREFS)
        self._ui_prefs["theme"] = theme
        self._ai_enabled = True
        self._ai_rem = 875

    def is_paired(self) -> bool:
        return True

    def is_connected(self) -> bool:
        return True

    def get_connected_names(self) -> list[str]:
        return ["Pixel 8 Pro"]

    def get_connection_details(self) -> dict[str, Any]:
        return {
            "connected": True,
            "ip": "192.168.1.44",
            "via": "LAN (TLS)",
            "connected_at": "11:20:00",
            "name": "Pixel 8 Pro",
            "battery": 84,
        }

    def get_transfer_stats(self) -> dict[str, int]:
        return {"active": 1, "total": 14}

    def get_ui_prefs(self) -> dict[str, Any]:
        return dict(self._ui_prefs)

    def update_ui_prefs(self, patch: dict[str, Any] | None = None, **kw) -> dict[str, Any]:
        if patch:
            self._ui_prefs.update(patch)
        self._ui_prefs.update(kw)
        return dict(self._ui_prefs)

    def reset_ui_prefs(self) -> dict[str, Any]:
        self._ui_prefs = dict(DEFAULT_UI_PREFS)
        return dict(self._ui_prefs)

    def get_pairing_info(self) -> dict[str, Any]:
        return {
            "pin": "492817",
            "pairing_left": 0,
            "pc_name": "WORKSTATION-WIN11",
            "pc_id": "pc-snapshot-01",
            "ips": ["192.168.1.50"],
            "port": 8765,
            "tls_enabled": True,
            "cert_fp": "ab" * 32,
            "relay_url": "",
            "relay_state": "Disabled",
            "e2e_key": "",
        }

    def open_pairing_window(self) -> int:
        return 120

    def get_devices(self) -> list[dict[str, Any]]:
        return [
            {
                "id": "dev-pixel8",
                "name": "Pixel 8 Pro (Personal)",
                "preset": "Standard",
                "last_seen": "just now",
                "expires_label": "Never",
                "permissions": {
                    "ai_control": False,
                    "remote_input": True,
                    "clipboard": True,
                    "file_transfer": True,
                    "notifications": True,
                },
            }
        ]

    def grant_ai_control(self, _dev_id: str | None = None) -> bool:
        return True

    def set_device_perms(self, _dev_id: str, _perms: dict[str, Any]) -> None:
        pass

    def get_security(self) -> dict[str, Any]:
        return {
            "require_approval": True,
            "default_preset": "standard",
            "default_expiry_days": 0,
            "file_read_only": False,
            "allowed_folders": [r"C:\Users\amanr\Documents", r"C:\Users\amanr\Downloads"],
        }

    def get_activity(self, limit: int = 80) -> list[dict[str, Any]]:
        rows = [
            {"ts": "2026-12-21T11:18:02", "kind": "agent_start", "detail": "PC Agent v3 ready on 192.168.1.50:8765"},
            {"ts": "2026-12-21T11:20:00", "kind": "client_connect", "detail": "Pixel 8 Pro connected via LAN TLS"},
            {"ts": "2026-12-21T11:21:14", "kind": "file_recv", "detail": "Received report_q4.pdf (1.4 MB)"},
        ]
        return rows[:limit]

    def get_hosting_enabled(self) -> bool:
        return True

    def get_keep_awake(self) -> bool:
        return False

    def get_classic_menu(self) -> bool:
        return False

    def get_downloads_dir(self) -> Path:
        return Path(".")

    def get_assistant_snapshot(self) -> dict[str, Any]:
        return {
            "master_switch": {"enabled": self._ai_enabled, "remaining_s": self._ai_rem},
            "budget": {"requests": 7, "daily_request_budget": 500, "total_tokens": 2340},
            "voice": {
                "listening": True,
                "muted": False,
                "state": "listening",
                "wake_phrase": "hey onyx",
                "wake_unavailable": False,
            },
            "targets": ["pc", "phone"],
            "latest_task": {
                "state": "done",
                "prompt": "Check CPU and RAM usage",
                "summary": "CPU is 14% across 8 cores; RAM is 9.2 / 32 GB (29%).",
                "steps": [
                    "1. [R0] pc.system_info -> CPU 14%, RAM 29%",
                    "2. Verified no high-load background tasks.",
                ],
            },
            "audit": [
                {
                    "ts": "2026-12-21T11:22:01",
                    "event": "task_done",
                    "decision": "allow",
                    "risk": "R0",
                    "summary": "Checked CPU and RAM usage on PC",
                }
            ],
        }

    def get_voice_state(self) -> dict[str, Any]:
        return self.get_assistant_snapshot()["voice"]

    def get_wake_settings(self) -> dict[str, Any]:
        return {"wake_phrase": "hey onyx", "wake_sensitivity": 0.6, "input_device": ""}

    def get_wake_training_count(self) -> int:
        return 3

    def list_audio_inputs(self) -> list[dict[str, Any]]:
        return [{"index": 0, "name": "Default Microphone Array"}, {"index": 1, "name": "USB Headset Mic"}]

    def probe_mic_level(self, *_a, **_kw) -> float:
        return 0.42

    def train_wake_sample(self, *_a, **_kw) -> dict[str, Any]:
        return {"ok": True, "count": 3}

    def set_assistant_enabled(self, enabled: bool, minutes: int | None = None) -> None:
        self._ai_enabled = bool(enabled)
        self._ai_rem = (minutes * 60) if (enabled and minutes) else None

    def set_voice_listening(self, listening: bool) -> dict[str, Any]:
        return {"ok": True, "listening": bool(listening)}

    def set_voice_muted(self, _muted: bool) -> None:
        pass

    def stop_assistant(self) -> None:
        self._ai_enabled = False

    def trigger_push_to_talk(self) -> dict[str, Any]:
        return {"ok": True}

    def run_assistant_task(self, *_a, **_kw) -> dict[str, Any]:
        return {"ok": True}

    def run_assistant_doctor(self, *, pick: bool = False) -> str:
        return f"Doctor OK (pick={pick}): ONNX wake model ready for 'hey onyx'."

    def get_assistant_audit(self, limit: int = 40) -> list[dict[str, Any]]:
        return self.get_assistant_snapshot()["audit"][:limit]

    def set_relay_url(self, _u: str) -> None:
        pass

    def update_security(self, **_kw) -> None:
        pass

    def revoke_device(self, _d: str) -> None:
        pass

    def revoke_all(self) -> None:
        pass

    def deduplicate_devices(self) -> int:
        return 0

    def disconnect_clients(self) -> None:
        pass

    def toggle_hosting(self) -> None:
        pass

    def toggle_keep_awake(self) -> bool:
        return False

    def toggle_classic_menu(self) -> None:
        pass

    def pick_and_send_files(self) -> None:
        pass

    def open_mobile_viewer(self) -> None:
        pass

    def test_notification(self) -> None:
        pass

    def restart_agent(self) -> None:
        pass

    def quit_agent(self) -> None:
        pass


def _is_scroll_interior(widget: tk.Misc) -> bool:
    parent = getattr(widget, "master", None)
    return isinstance(parent, tk.Canvas)


def validate_widget_bounds(root_container: tk.Misc, context_label: str) -> list[str]:
    """Walk mapped descendants and fail on child overflow outside parent or clipped non-wrapped text."""
    issues: list[str] = []
    tol = 2

    def _walk(node: tk.Misc, allow_v_scroll: bool = False) -> None:
        try:
            if not node.winfo_exists() or not node.winfo_ismapped():
                return
        except Exception:
            return
        pw = node.winfo_width()
        ph = node.winfo_height()
        node_is_scroll_inner = _is_scroll_interior(node)
        try:
            children = list(node.winfo_children())
        except Exception:
            children = []
        for child in children:
            try:
                if not child.winfo_exists() or not child.winfo_ismapped():
                    continue
            except Exception:
                continue
            cx = child.winfo_x()
            cy = child.winfo_y()
            cw = child.winfo_width()
            ch = child.winfo_height()
            cname = f"{context_label} -> {child.winfo_class()}({child.winfo_name()})"
            if pw > 1 and (cx < -tol or cx + cw > pw + tol):
                issues.append(f"X-OVERFLOW {cname}: child [{cx}..{cx + cw}] outside parent width {pw}")
            if ph > 1 and not node_is_scroll_inner and not _is_scroll_interior(child) and not allow_v_scroll:
                if cy < -tol or cy + ch > ph + tol:
                    issues.append(f"Y-OVERFLOW {cname}: child [{cy}..{cy + ch}] outside parent height {ph}")

            if isinstance(child, (tk.Label, tk.Button)):
                try:
                    txt = str(child.cget("text") or "").strip()
                except Exception:
                    txt = ""
                if txt and not txt.endswith("…") and not isinstance(child, tk.Button):
                    try:
                        wrap = int(float(child.cget("wraplength") or 0))
                    except Exception:
                        wrap = 0
                    req_w = child.winfo_reqwidth()
                    req_h = child.winfo_reqheight()
                    if wrap <= 0 and cw > 4 and req_w > cw + 6:
                        issues.append(f"TEXT-CLIP-X {cname} ({txt[:28]!r}): req_w={req_w} > w={cw}")
                    elif wrap > 0 and ch > 4 and req_h > ch + 6:
                        issues.append(f"TEXT-CLIP-Y {cname} ({txt[:28]!r}): req_h={req_h} > h={ch}")
            _walk(child, allow_v_scroll=allow_v_scroll or node_is_scroll_inner)

    _walk(root_container, allow_v_scroll=False)
    return issues


def _capture_png(win: tk.Misc, dest_path: Path) -> bool:
    try:
        from PIL import ImageGrab

        win.update()
        x = win.winfo_rootx()
        y = win.winfo_rooty()
        w = win.winfo_width()
        h = win.winfo_height()
        if w < 10 or h < 10:
            return False
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        img = ImageGrab.grab(bbox=(x, y, x + w, y + h))
        img.save(dest_path)
        return True
    except Exception:
        return False


def run_snapshot_matrix(
    *,
    scales: tuple[float, ...] = ALL_SCALES,
    sizes: tuple[str, ...] = ALL_SIZES,
    themes: tuple[str, ...] = ALL_THEMES,
    pages: tuple[str, ...] = ALL_PAGES,
    out_dir: Path | None = None,
) -> dict[str, Any]:
    """Render pages & dialogs across DPI scales, window sizes, and dark/light themes."""
    orig_theme = (theme_mgr.theme_name, theme_mgr.accent_name, theme_mgr.density)
    try:
        return _run_snapshot_matrix_impl(
            scales=scales, sizes=sizes, themes=themes, pages=pages, out_dir=out_dir
        )
    finally:
        theme_mgr.set_theme(*orig_theme)


def _run_snapshot_matrix_impl(
    *,
    scales: tuple[float, ...],
    sizes: tuple[str, ...],
    themes: tuple[str, ...],
    pages: tuple[str, ...],
    out_dir: Path | None,
) -> dict[str, Any]:
    all_issues: list[str] = []
    checks = 0
    saved_files: list[str] = []

    for theme in themes:
        theme_mgr.set_theme(theme, "blue", "comfortable")
        for scale in scales:
            for size_mode in sizes:
                ctrl = SnapshotController(theme=theme)
                shell = AppShell(ctrl, initial_view="dashboard", start_hidden=(out_dir is None))
                try:
                    root = shell.root
                    root._ui_dpi_scale = scale  # type: ignore[attr-defined]
                    sync_tk_scaling(root, dpi=int(round(96 * scale)))

                    wl, wt, wr, wb = get_monitor_work_area(root)
                    work_w = max(480, (wr - wl) - 24)
                    work_h = max(380, (wb - wt) - 24)
                    base_w, base_h = (720, 520) if size_mode == "min" else (1140, 740)
                    win_w = min(px(base_w, root, scale=scale), work_w)
                    win_h = min(px(base_h, root, scale=scale), work_h)
                    shell._on_dpi_changed(scale)
                    if out_dir is not None:
                        root.deiconify()
                        root.geometry(f"{win_w}x{win_h}+40+40")
                    else:
                        root.geometry(f"{win_w}x{win_h}+4000+4000")
                        root.deiconify()
                    root.update()

                    for page_key in pages:
                        shell.switch_view(page_key)
                        root.update()
                        root.update_idletasks()
                        ctx = f"{theme}/scale={scale:.2f}/size={size_mode}/page={page_key}"
                        checks += 1
                        all_issues.extend(validate_widget_bounds(root, ctx))
                        if out_dir is not None and size_mode in ("min", "default"):
                            png = out_dir / f"{theme}_s{int(scale * 100)}_{size_mode}_{page_key}.png"
                            if _capture_png(root, png):
                                saved_files.append(str(png))

                    # Dialogs at default size for each theme & scale
                    if size_mode == "default":
                        # 1. ConfirmAction dialog
                        cfm_dlg, _cnt = build_confirmation_dialog(
                            root,
                            risk="R2",
                            node="pc",
                            summary="Open Notepad and paste summary?",
                            deadline_s=30,
                            on_answer=lambda _ok: None,
                        )
                        cfm_dlg.update()
                        checks += 1
                        all_issues.extend(validate_widget_bounds(cfm_dlg, f"{theme}/scale={scale:.2f}/dlg=ConfirmAction"))
                        if out_dir is not None and scale in (1.0, 1.5):
                            png = out_dir / f"{theme}_s{int(scale * 100)}_dlg_confirm.png"
                            if _capture_png(cfm_dlg, png):
                                saved_files.append(str(png))
                        cfm_dlg.destroy()

                        # 2. Hands-Free Wake Onboarding dialog
                        shell.switch_view("assistant")
                        root.update()
                        shell.assistant_page._open_train_wake()
                        root.update()
                        for child in root.winfo_children():
                            if isinstance(child, tk.Toplevel) and "Voice Setup" in child.title():
                                child.update()
                                checks += 1
                                all_issues.extend(validate_widget_bounds(child, f"{theme}/scale={scale:.2f}/dlg=WakeSetup"))
                                if out_dir is not None and scale in (1.0, 1.5):
                                    png = out_dir / f"{theme}_s{int(scale * 100)}_dlg_wake_setup.png"
                                    if _capture_png(child, png):
                                        saved_files.append(str(png))
                                child.destroy()

                        # 3. QuickCommandBar
                        qbar = QuickCommandBar(root, ctrl, on_toast=lambda *_: None, on_open_full=lambda *_: None)
                        qbar.open_bar(trigger_voice=False)
                        root.update()
                        if qbar.win is not None:
                            checks += 1
                            all_issues.extend(validate_widget_bounds(qbar.win, f"{theme}/scale={scale:.2f}/dlg=QuickBar"))
                            if out_dir is not None and scale in (1.0, 1.5):
                                png = out_dir / f"{theme}_s{int(scale * 100)}_dlg_quick_bar.png"
                                if _capture_png(qbar.win, png):
                                    saved_files.append(str(png))
                            qbar.close()

                        # 4. Notifications Popover
                        shell._toggle_notif_popover()
                        root.update()
                        pop = getattr(shell, "_notif_pop", None)
                        if pop is not None and pop.winfo_exists():
                            checks += 1
                            all_issues.extend(validate_widget_bounds(pop, f"{theme}/scale={scale:.2f}/dlg=NotifPopover"))
                            pop.destroy()
                            shell._notif_pop = None

                        # 5. Allowed Folders Dialog
                        shell.switch_view("devices")
                        root.update()
                        shell.devices_page._open_folders_dialog()
                        root.update()
                        for child in root.winfo_children():
                            if isinstance(child, tk.Toplevel) and "Folder" in child.title():
                                child.update()
                                checks += 1
                                all_issues.extend(validate_widget_bounds(child, f"{theme}/scale={scale:.2f}/dlg=Folders"))
                                child.destroy()

                        # 6. ConfirmDialog modal helper (Esc with destroy fallback prevents headless hangs)
                        def _dismiss_confirm_modal():
                            for c in list(root.winfo_children()):
                                if isinstance(c, tk.Toplevel):
                                    try:
                                        c.event_generate("<Escape>")
                                        if c.winfo_exists():
                                            c.destroy()
                                    except Exception:
                                        pass

                        root.after(40, _dismiss_confirm_modal)
                        ConfirmDialog.ask(root, "Confirm Action", "Verify scaled modal dialog layout.")
                finally:
                    try:
                        shell.stall_watchdog.stop()
                    except Exception:
                        pass
                    try:
                        shell.root.destroy()
                    except Exception:
                        pass

    return {"checks": checks, "issues": all_issues, "saved_files": saved_files}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate PC UI layouts and optionally capture PNG snapshots.")
    parser.add_argument("--out-dir", type=str, default="", help="Optional folder to save PNG snapshots.")
    parser.add_argument("--scales", type=str, default="1.0,1.25,1.5,2.0", help="Comma-separated DPI scales.")
    parser.add_argument("--themes", type=str, default="dark,light", help="Comma-separated themes.")
    args = parser.parse_args(argv)

    scales = tuple(float(s.strip()) for s in args.scales.split(",") if s.strip())
    themes = tuple(t.strip() for t in args.themes.split(",") if t.strip())
    out_path = Path(args.out_dir) if args.out_dir else None

    res = run_snapshot_matrix(scales=scales, themes=themes, out_dir=out_path)
    print(f"UI Snapshot checks: {res['checks']}, issues: {len(res['issues'])}, PNGs saved: {len(res['saved_files'])}")
    for iss in res["issues"][:40]:
        print("  ISSUE:", iss)
    return 1 if res["issues"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
