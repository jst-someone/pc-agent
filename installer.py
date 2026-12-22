"""
Windows Software Installer for PC Helper (creates Start Menu & Desktop shortcuts,
Windows Installed Apps entry, optional auto-start on login, and uninstaller).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import winreg
from pathlib import Path

APP_NAME = "PC Helper"
APP_VERSION = "1.1.0"
PUBLISHER = "PC Helper"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\PCHelper"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "PCHelper"
LEGACY_STARTUP_TASKS = ("RemotePCAgent", "PCHelperStartup")
DEFAULT_INSTALL_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "Programs" / APP_NAME


def _remove_or_disable_scheduled_task(task_name: str, flags: int) -> str:
    """Deletes a scheduled task, falling back to disabling it if deletion is denied."""
    del_res = subprocess.run(
        ["schtasks", "/Delete", "/TN", task_name, "/F"],
        capture_output=True,
        creationflags=flags,
    )
    if del_res.returncode == 0:
        return "deleted"
    dis_res = subprocess.run(
        ["schtasks", "/Change", "/TN", task_name, "/DISABLE"],
        capture_output=True,
        creationflags=flags,
    )
    if dis_res.returncode == 0:
        return "disabled"
    return "absent_or_unchanged"


def configure_autostart(dst_exe: Path, auto_startup: bool) -> dict[str, object]:
    """Configures a single canonical Windows logon autostart entry (HKCU Run) and removes/disables duplicate tasks."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    startup_cmd = f'"{dst_exe}" --tray --no-replace'
    if auto_startup:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as rk:
            winreg.SetValueEx(rk, RUN_VALUE_NAME, 0, winreg.REG_SZ, startup_cmd)
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as rk:
                winreg.DeleteValue(rk, RUN_VALUE_NAME)
        except OSError:
            pass
    # Always remove or disable legacy Scheduled Tasks so HKCU Run and Scheduled Task never run together.
    task_actions = {t: _remove_or_disable_scheduled_task(t, flags) for t in LEGACY_STARTUP_TASKS}
    return {"method": "hkcu_run" if auto_startup else "none", "command": startup_cmd if auto_startup else "", "tasks": task_actions}


def _resource_dir() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def _create_shortcut(lnk_path: Path, target_exe: Path, icon_path: Path, work_dir: Path, desc: str):
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut('{str(lnk_path).replace(chr(39), chr(39)*2)}'); "
        f"$s.TargetPath = '{str(target_exe).replace(chr(39), chr(39)*2)}'; "
        f"$s.WorkingDirectory = '{str(work_dir).replace(chr(39), chr(39)*2)}'; "
        f"$s.IconLocation = '{str(icon_path).replace(chr(39), chr(39)*2)}'; "
        f"$s.Description = '{desc.replace(chr(39), chr(39)*2)}'; "
        "$s.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
        check=True,
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _write_uninstaller(install_dir: Path, start_lnk: Path, desktop_lnk: Path):
    uninstall_ps1 = install_dir / "uninstall.ps1"
    script = f"""$ErrorActionPreference = "SilentlyContinue"
Get-Process -Name "RemotePCAgent" | Stop-Process -Force
schtasks /End /TN "RemotePCAgent" | Out-Null
schtasks /Delete /TN "RemotePCAgent" /F | Out-Null
schtasks /Delete /TN "PCHelperStartup" /F | Out-Null
Remove-ItemProperty -Path "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run" -Name "PCHelper" -ErrorAction SilentlyContinue
Remove-Item -LiteralPath "{start_lnk}" -Force
Remove-Item -LiteralPath "{desktop_lnk}" -Force
Remove-Item -Path "HKCU:\\{UNINSTALL_KEY}" -Force
$dir = "{install_dir}"
Start-Process cmd.exe -WindowStyle Hidden -ArgumentList "/c ping 127.0.0.1 -n 3 > nul & rmdir /s /q `"$dir`""
"""
    uninstall_ps1.write_text(script, encoding="utf-8")
    return uninstall_ps1


def perform_install(
    install_dir: Path = DEFAULT_INSTALL_DIR,
    desktop_shortcut: bool = True,
    start_menu_shortcut: bool = True,
    auto_startup: bool = True,
    launch_after: bool = True,
    progress_cb=None,
) -> Path:
    def step(pct: int, msg: str):
        if progress_cb:
            progress_cb(pct, msg)

    res_dir = _resource_dir()
    src_exe = res_dir / "RemotePCAgent.exe"
    src_ico = res_dir / "app_logo.ico"
    src_png = res_dir / "app_logo.png"
    if not src_exe.is_file():
        raise FileNotFoundError(f"Bundled executable not found: {src_exe}")

    step(15, "Stopping any running PC Helper background service...")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.run(["schtasks", "/End", "/TN", "RemotePCAgent"], capture_output=True, creationflags=flags)
    subprocess.run(
        ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", "Get-Process -Name 'RemotePCAgent' -ErrorAction SilentlyContinue | Stop-Process -Force"],
        capture_output=True,
        creationflags=flags,
    )

    step(35, f"Installing files to {install_dir}...")
    install_dir.mkdir(parents=True, exist_ok=True)
    dst_exe = install_dir / "RemotePCAgent.exe"
    shutil.copy2(src_exe, dst_exe)
    dst_ico = install_dir / "app_logo.ico"
    if src_ico.is_file():
        shutil.copy2(src_ico, dst_ico)
    if src_png.is_file():
        shutil.copy2(src_png, install_dir / "app_logo.png")

    start_dir = Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    start_lnk = start_dir / f"{APP_NAME}.lnk"
    desktop_lnk = Path.home() / "Desktop" / f"{APP_NAME}.lnk"

    step(60, "Creating Windows shortcuts...")
    icon_target = dst_ico if dst_ico.is_file() else dst_exe
    if start_menu_shortcut:
        _create_shortcut(start_lnk, dst_exe, icon_target, install_dir, "PC Helper — Control PC & Link Android Phone")
    if desktop_shortcut:
        _create_shortcut(desktop_lnk, dst_exe, icon_target, install_dir, "PC Helper — Control PC & Link Android Phone")

    step(75, "Registering Windows Installed Apps entry...")
    uninstall_ps1 = _write_uninstaller(install_dir, start_lnk, desktop_lnk)
    size_kb = max(1024, dst_exe.stat().st_size // 1024)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
        winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
        winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, APP_VERSION)
        winreg.SetValueEx(k, "Publisher", 0, winreg.REG_SZ, PUBLISHER)
        winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, str(install_dir))
        winreg.SetValueEx(k, "DisplayIcon", 0, winreg.REG_SZ, str(icon_target))
        winreg.SetValueEx(k, "EstimatedSize", 0, winreg.REG_DWORD, size_kb)
        winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(
            k,
            "UninstallString",
            0,
            winreg.REG_SZ,
            f'powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{uninstall_ps1}"',
        )

    step(88, "Configuring startup option...")
    configure_autostart(dst_exe, auto_startup)

    if launch_after:
        step(95, "Launching PC Helper...")
        subprocess.Popen(
            [str(dst_exe)],
            cwd=str(install_dir),
            close_fds=True,
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
        )

    step(100, "Installation complete!")
    return dst_exe


def _run_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    import win_ui as ui

    ui.enable_dpi_awareness()
    root = tk.Tk()
    root.title(f"{APP_NAME} Setup")
    root.geometry("540x440")
    root.minsize(440, 380)
    root.resizable(True, True)
    root.configure(bg=ui.BG)
    ui.apply_window_icon(root)
    ui.style_ttk(root)

    hdr = tk.Frame(root, bg=ui.SURFACE, padx=22, pady=16)
    hdr.pack(fill="x")
    tk.Frame(root, bg=ui.BORDER, height=1).pack(fill="x")
    tk.Label(hdr, text=f"{APP_NAME} Installer", bg=ui.SURFACE, fg=ui.FG, font=("Segoe UI", 16, "bold")).pack(anchor="w")
    tk.Label(
        hdr,
        text="Install PC Helper as a Windows desktop software with system tray status & Phone Link.",
        bg=ui.SURFACE,
        fg=ui.MUTED,
        font=("Segoe UI", 9),
    ).pack(anchor="w", pady=(2, 0))

    body = tk.Frame(root, bg=ui.BG, padx=22, pady=16)
    body.pack(fill="both", expand=True)

    tk.Label(body, text="Install Folder:", bg=ui.BG, fg=ui.MUTED, font=("Segoe UI", 9, "bold")).pack(anchor="w")
    dir_row = tk.Frame(body, bg=ui.BG)
    dir_row.pack(fill="x", pady=(4, 14))
    dir_var = tk.StringVar(value=str(DEFAULT_INSTALL_DIR))
    tk.Entry(
        dir_row, textvariable=dir_var, bg=ui.CARD, fg=ui.FG, insertbackground=ui.FG, relief="flat", font=("Segoe UI", 9)
    ).pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))

    def _browse():
        chosen = filedialog.askdirectory(parent=root, initialdir=dir_var.get(), title="Choose Install Folder")
        if chosen:
            dir_var.set(str(Path(chosen) / APP_NAME))

    ui.flat_btn(dir_row, "Browse...", _browse, bg=ui.CARD, padx=12, pady=5).pack(side="right")

    opt_card = tk.Frame(body, bg=ui.SURFACE, padx=14, pady=12, highlightbackground=ui.BORDER, highlightthickness=1)
    opt_card.pack(fill="x", pady=(0, 14))
    start_var = tk.BooleanVar(value=True)
    desk_var = tk.BooleanVar(value=True)
    auto_var = tk.BooleanVar(value=True)
    launch_var = tk.BooleanVar(value=True)
    for var, text in (
        (start_var, "Create Start Menu shortcut"),
        (desk_var, "Create Desktop shortcut"),
        (auto_var, "Start quietly in system tray when Windows signs in"),
        (launch_var, "Open PC Helper immediately after installation"),
    ):
        tk.Checkbutton(
            opt_card,
            text=text,
            variable=var,
            bg=ui.SURFACE,
            fg=ui.FG,
            selectcolor=ui.CARD,
            activebackground=ui.SURFACE,
            activeforeground=ui.FG,
            font=("Segoe UI", 9),
        ).pack(anchor="w", pady=2)

    status_var = tk.StringVar(value="Ready to install.")
    tk.Label(body, textvariable=status_var, bg=ui.BG, fg=ui.MUTED, font=("Segoe UI", 9)).pack(anchor="w", pady=(0, 6))
    pb = ttk.Progressbar(body, mode="determinate", maximum=100)
    pb.pack(fill="x", pady=(0, 14))

    btn_row = tk.Frame(body, bg=ui.BG)
    btn_row.pack(fill="x", side="bottom")
    install_btn = ui.flat_btn(btn_row, "Install", lambda: _start(), bg=ui.PRIMARY, padx=22, pady=8, size=10, bold=True)
    install_btn.pack(side="right", padx=(8, 0))
    ui.flat_btn(btn_row, "Cancel", root.destroy, bg=ui.CARD, padx=16, pady=8, size=10).pack(side="right")

    def _start():
        install_btn.configure(state="disabled")
        target = Path(dir_var.get().strip() or str(DEFAULT_INSTALL_DIR))

        def worker():
            try:
                perform_install(
                    install_dir=target,
                    desktop_shortcut=desk_var.get(),
                    start_menu_shortcut=start_var.get(),
                    auto_startup=auto_var.get(),
                    launch_after=launch_var.get(),
                    progress_cb=lambda pct, msg: root.after(0, lambda p=pct, m=msg: (pb.configure(value=p), status_var.set(m))),
                )
                root.after(0, lambda: (messagebox.showinfo(f"{APP_NAME} Setup", f"{APP_NAME} installed successfully!", parent=root), root.destroy()))
            except Exception as exc:
                root.after(0, lambda e=exc: (install_btn.configure(state="normal"), status_var.set(f"Error: {e}"), messagebox.showerror("Install Failed", str(e), parent=root)))

        threading.Thread(target=worker, daemon=True).start()

    ui.center_window(root, 540, 430)
    root.mainloop()


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--silent" in args:
        no_launch = "--no-launch" in args
        perform_install(launch_after=not no_launch)
    else:
        _run_gui()
