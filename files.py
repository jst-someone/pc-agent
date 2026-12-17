import os
import re
import shutil
import string
from pathlib import Path

DOWNLOAD_MAGIC = b"RPCF"
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def normalize_allowed_roots(allowed_roots: list[str] | None) -> list[Path]:
    if not allowed_roots:
        return []
    roots: list[Path] = []
    for raw in allowed_roots:
        s = (str(raw) if raw is not None else "").strip()
        if not s:
            continue
        try:
            p = Path(s).resolve()
            if p.exists() and p.is_dir() and p not in roots:
                roots.append(p)
        except OSError:
            continue
    return roots


def is_path_allowed(target: Path, allowed_roots: list[str] | None) -> bool:
    roots = normalize_allowed_roots(allowed_roots)
    if not roots:
        return True
    try:
        resolved = target.resolve()
    except OSError:
        return False
    return any(resolved == r or r in resolved.parents for r in roots)


def resolve_upload_directory(default_dir: Path, allowed_roots: list[str] | None) -> Path:
    roots = normalize_allowed_roots(allowed_roots)
    if not roots:
        return default_dir
    if is_path_allowed(default_dir, allowed_roots):
        return default_dir
    return roots[0]


def list_directory(
    raw_path: str | None = None,
    max_entries: int = 400,
    allowed_roots: list[str] | None = None,
) -> dict:
    """
    Lists directory contents for the PC -> Phone file browser.
    Empty/None path defaults to the user's home directory (or allowed roots when set);
    '__DRIVES__' lists available Windows drive roots (or allowed roots when restricted).
    """
    roots = normalize_allowed_roots(allowed_roots)
    req = (raw_path or "").strip()
    if roots and (req == "__DRIVES__" or not req):
        entries = [
            {"name": (r.name or str(r)), "path": str(r), "is_dir": True, "size": 0}
            for r in roots
        ]
        return {"type": "dir_list", "path": "__DRIVES__", "parent": None, "entries": entries, "truncated": False}

    if req == "__DRIVES__":
        entries = []
        if os.name == "nt":
            for letter in string.ascii_uppercase:
                root = f"{letter}:\\"
                if os.path.exists(root):
                    entries.append({"name": root, "path": root, "is_dir": True, "size": 0})
        else:
            entries.append({"name": "/", "path": "/", "is_dir": True, "size": 0})
        return {"type": "dir_list", "path": "__DRIVES__", "parent": None, "entries": entries, "truncated": False}

    target = Path(req) if req else Path.home()
    try:
        target = target.resolve()
    except OSError:
        target = roots[0] if roots else Path.home()

    if roots and not any(target == r or r in target.parents for r in roots):
        return {"type": "dir_list_error", "reason": "Access restricted to allowed folders configured on PC"}

    if not target.is_dir():
        return {"type": "dir_list_error", "reason": f"Not a directory: {target}"}

    if roots and target in roots:
        parent = "__DRIVES__"
    else:
        parent_path = str(target.parent)
        parent = "__DRIVES__" if parent_path == str(target) else parent_path

    dirs = []
    files = []
    try:
        with os.scandir(target) as it:
            for entry in it:
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    size = 0 if is_dir else entry.stat(follow_symlinks=False).st_size
                    item = {
                        "name": entry.name,
                        "path": entry.path,
                        "is_dir": is_dir,
                        "size": int(size),
                    }
                    if is_dir:
                        dirs.append(item)
                    else:
                        files.append(item)
                except OSError:
                    continue
    except OSError as e:
        return {"type": "dir_list_error", "reason": str(e)}

    dirs.sort(key=lambda x: x["name"].lower())
    files.sort(key=lambda x: x["name"].lower())
    total = len(dirs) + len(files)
    entries = (dirs + files)[:max_entries]
    return {
        "type": "dir_list",
        "path": str(target),
        "parent": parent,
        "entries": entries,
        "truncated": total > max_entries,
    }


def safe_name(raw) -> str:
    name = Path(str(raw).replace("\\", "/")).name
    name = _BAD_CHARS.sub("_", name).strip(" .")
    if not name:
        name = "received_file"
    if name.split(".")[0].upper() in _RESERVED:
        name = "_" + name
    return name[:150]


def _unique(directory: Path, name: str) -> Path:
    p = directory / name
    if not p.exists():
        return p
    stem, suffix = os.path.splitext(name)
    for i in range(1, 1000):
        cand = directory / f"{stem} ({i}){suffix}"
        if not cand.exists():
            return cand
    raise FileExistsError(name)


class FileReceiver:
    """
    Receives one file at a time for ONE connection: a file_meta message, then
    binary chunks. Data goes to '<name>.part' and is renamed when complete, so a
    dropped connection never leaves something that looks like a finished file.
    start() / write() return a dict to send back to the phone (or None).
    """

    def __init__(self, directory: Path, max_bytes: int):
        self.directory = directory
        self.max_bytes = max_bytes
        self._handle = None
        self._part = None
        self._final = None
        self._remaining = 0

    @property
    def is_active(self) -> bool:
        return self._handle is not None

    def start(self, meta: dict) -> dict:
        self.abort()
        try:
            size = int(meta.get("size"))
        except (TypeError, ValueError):
            return {"type": "file_error", "reason": "bad size"}
        if size < 0 or size > self.max_bytes:
            return {"type": "file_error", "reason": "file too large"}
        resume = bool(meta.get("resume", False))
        cleaned = safe_name(meta.get("name"))
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            cand_final = self.directory / cleaned
            cand_part = cand_final.with_name(cand_final.name + ".part")
            if resume and cand_part.is_file() and cand_part.stat().st_size < size:
                offset = cand_part.stat().st_size
                self._final = cand_final if not cand_final.exists() else _unique(self.directory, cleaned)
                self._part = cand_part
                self._handle = open(self._part, "ab")
                self._remaining = size - offset
                return {"type": "file_ready", "offset": offset}
            self._final = _unique(self.directory, cleaned)
            self._part = self._final.with_name(self._final.name + ".part")
            self._handle = open(self._part, "wb")
        except OSError as e:
            self.abort()
            return {"type": "file_error", "reason": str(e)}
        self._remaining = size
        if size == 0:
            return self._finish()
        return {"type": "file_ready", "offset": 0}

    def write(self, chunk: bytes):
        if self._handle is None:
            return None
        try:
            part = chunk[: self._remaining]
            self._handle.write(part)
            self._remaining -= len(part)
        except OSError as e:
            self.abort()
            return {"type": "file_error", "reason": str(e)}
        if self._remaining <= 0:
            return self._finish()
        return None

    def _finish(self) -> dict:
        try:
            self._handle.close()
            os.replace(self._part, self._final)
            name = self._final.name
        except OSError as e:
            self.abort()
            return {"type": "file_error", "reason": str(e)}
        self._handle = self._part = self._final = None
        return {"type": "file_done", "name": name}

    def abort(self):
        if self._handle is not None:
            try:
                self._handle.close()
            except OSError:
                pass
        if self._part is not None:
            try:
                os.unlink(self._part)
            except OSError:
                pass
        self._handle = self._part = self._final = None
        self._remaining = 0


def _is_protected_path(target: Path) -> bool:
    """Prevents deleting or renaming drive roots and core OS/user profile folders."""
    try:
        resolved = target.resolve()
    except OSError:
        return True
    if resolved == resolved.parent or resolved == Path.home().resolve():
        return True
    parts = [p.lower() for p in resolved.parts]
    if os.name == "nt" and len(parts) <= 2 and parts[-1] in {"windows", "program files", "program files (x86)", "users", "programdata"}:
        return True
    return False


def _windows_recycle_bin(target: Path) -> tuple[bool, str]:
    """Moves file/folder to the Windows Recycle Bin using SHFileOperationW (no send2trash needed)."""
    import ctypes
    from ctypes import wintypes

    class _SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_ushort),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 3
    FOF_SILENT = 0x0004
    FOF_NOCONFIRMATION = 0x0010
    FOF_ALLOWUNDO = 0x0040
    FOF_NOERRORUI = 0x0400

    op = _SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = str(target) + "\0\0"
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc == 0 and not op.fAnyOperationsAborted:
        return True, f"Moved {target.name} to Recycle Bin"
    return False, f"Recycle Bin move failed (code {rc})"


def delete_path(raw_path: str, allowed_roots: list[str] | None = None, read_only: bool = False) -> tuple[bool, str]:
    if read_only:
        return False, "Read-only file access is enabled on PC"
    req = (raw_path or "").strip()
    if not req:
        return False, "Missing path"
    try:
        target = Path(req).resolve()
    except OSError as e:
        return False, str(e)
    if not is_path_allowed(target, allowed_roots):
        return False, "Path is outside allowed folders"
    if _is_protected_path(target):
        return False, "Refused to delete protected system or root folder"
    if not target.exists():
        return False, "Path does not exist"
    try:
        from send2trash import send2trash
        send2trash(str(target))
        return True, f"Moved {target.name} to Recycle Bin"
    except ImportError:
        if os.name == "nt":
            return _windows_recycle_bin(target)
        return False, "send2trash is not installed"
    except Exception as e:
        return False, str(e)


def rename_path(raw_path: str, new_name: str, allowed_roots: list[str] | None = None, read_only: bool = False) -> tuple[bool, str]:
    if read_only:
        return False, "Read-only file access is enabled on PC"
    req = (raw_path or "").strip()
    cleaned = safe_name(new_name or "")
    if not req or not (new_name or "").strip():
        return False, "Missing path or new name"
    try:
        target = Path(req).resolve()
    except OSError as e:
        return False, str(e)
    if not is_path_allowed(target, allowed_roots):
        return False, "Path is outside allowed folders"
    if _is_protected_path(target) or not target.exists():
        return False, "Cannot rename protected or missing path"
    dest = target.with_name(cleaned)
    if dest.exists():
        return False, f"'{cleaned}' already exists"
    try:
        target.rename(dest)
        return True, f"Renamed to {cleaned}"
    except OSError as e:
        return False, str(e)


def mkdir_path(parent_path: str, folder_name: str, allowed_roots: list[str] | None = None, read_only: bool = False) -> tuple[bool, str]:
    if read_only:
        return False, "Read-only file access is enabled on PC"
    parent_req = (parent_path or "").strip()
    cleaned = safe_name(folder_name or "")
    if not (folder_name or "").strip():
        return False, "Folder name required"
    roots = normalize_allowed_roots(allowed_roots)
    base = Path(parent_req) if parent_req and parent_req != "__DRIVES__" else (roots[0] if roots else Path.home())
    try:
        base = base.resolve()
    except OSError as e:
        return False, str(e)
    if not is_path_allowed(base, allowed_roots):
        return False, "Path is outside allowed folders"
    if not base.is_dir():
        return False, "Parent is not a directory"
    dest = base / cleaned
    if dest.exists():
        return False, f"'{cleaned}' already exists"
    try:
        dest.mkdir(parents=False, exist_ok=False)
        return True, f"Created folder {cleaned}"
    except OSError as e:
        return False, str(e)


def get_path_meta(raw_path: str, allowed_roots: list[str] | None = None) -> tuple[bool, dict | str]:
    """Returns safe file/directory metadata subject to allowed_roots."""
    req = (raw_path or "").strip()
    if not req:
        return False, "Missing path"
    try:
        target = Path(req).resolve()
    except OSError as e:
        return False, str(e)
    if not is_path_allowed(target, allowed_roots):
        return False, "Path is outside allowed folders"
    if not target.exists():
        return False, "Path does not exist"
    try:
        st = target.stat()
        return True, {
            "name": target.name,
            "path": str(target),
            "is_dir": target.is_dir(),
            "is_file": target.is_file(),
            "size": 0 if target.is_dir() else int(st.st_size),
            "modified": float(st.st_mtime),
        }
    except OSError as e:
        return False, str(e)


def search_files(
    query: str,
    root_path: str | None = None,
    allowed_roots: list[str] | None = None,
    max_results: int = 50,
) -> tuple[bool, list[dict] | str]:
    """Searches file and directory names matching query under root_path/allowed_roots."""
    q = (query or "").strip().lower()
    if not q:
        return False, "Missing search query"
    roots = normalize_allowed_roots(allowed_roots)
    if root_path and root_path.strip():
        try:
            base = Path(root_path.strip()).resolve()
        except OSError as e:
            return False, str(e)
        if not is_path_allowed(base, allowed_roots):
            return False, "Path is outside allowed folders"
        search_roots = [base]
    else:
        search_roots = roots or [Path.home()]

    cap = max(1, min(200, int(max_results)))
    hits: list[dict] = []
    for base in search_roots:
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            for name in sorted(dirnames) + sorted(filenames):
                if q in name.lower():
                    full = Path(dirpath) / name
                    try:
                        is_dir = full.is_dir()
                        size = 0 if is_dir else int(full.stat().st_size)
                        hits.append({"name": name, "path": str(full), "is_dir": is_dir, "size": size})
                    except OSError:
                        continue
                    if len(hits) >= cap:
                        return True, hits
    return True, hits


def read_text_file(
    raw_path: str,
    allowed_roots: list[str] | None = None,
    max_chars: int = 3500,
) -> tuple[bool, str]:
    """Reads up to max_chars of a UTF-8 text file safely inside allowed_roots."""
    req = (raw_path or "").strip()
    if not req:
        return False, "Missing path"
    try:
        target = Path(req).resolve()
    except OSError as e:
        return False, str(e)
    if not is_path_allowed(target, allowed_roots):
        return False, "Path is outside allowed folders"
    if not target.is_file():
        return False, f"Not a regular file: {target}"
    cap = max(1, min(32768, int(max_chars)))
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as f:
            return True, f.read(cap)
    except OSError as e:
        return False, str(e)


def _prepare_transfer_paths(
    src_raw: str,
    dst_raw: str,
    allowed_roots: list[str] | None,
    read_only: bool,
) -> tuple[bool, tuple[Path, Path] | str]:
    if read_only:
        return False, "Read-only file access is enabled on PC"
    src_s = (src_raw or "").strip()
    dst_s = (dst_raw or "").strip()
    if not src_s or not dst_s:
        return False, "Missing source or destination path"
    try:
        src = Path(src_s).resolve()
        dst = Path(dst_s).resolve()
    except OSError as e:
        return False, str(e)
    if not is_path_allowed(src, allowed_roots) or not is_path_allowed(dst, allowed_roots):
        return False, "Path is outside allowed folders"
    if not src.exists():
        return False, f"Source does not exist: {src}"
    if dst.is_dir():
        dst = dst / src.name
    if dst.exists():
        return False, f"Destination already exists: {dst}"
    if not dst.parent.is_dir():
        return False, f"Destination parent is not a directory: {dst.parent}"
    return True, (src, dst)


def move_path(
    src_raw: str,
    dst_raw: str,
    allowed_roots: list[str] | None = None,
    read_only: bool = False,
) -> tuple[bool, str]:
    ok, res = _prepare_transfer_paths(src_raw, dst_raw, allowed_roots, read_only)
    if not ok:
        return False, str(res)
    src, dst = res  # type: ignore[misc]
    if _is_protected_path(src):
        return False, "Cannot move protected system or root folder"
    try:
        shutil.move(str(src), str(dst))
        return True, f"Moved {src.name} to {dst}"
    except OSError as e:
        return False, str(e)


def copy_path(
    src_raw: str,
    dst_raw: str,
    allowed_roots: list[str] | None = None,
    read_only: bool = False,
) -> tuple[bool, str]:
    ok, res = _prepare_transfer_paths(src_raw, dst_raw, allowed_roots, read_only)
    if not ok:
        return False, str(res)
    src, dst = res  # type: ignore[misc]
    try:
        if src.is_dir():
            shutil.copytree(str(src), str(dst))
        else:
            shutil.copy2(str(src), str(dst))
        return True, f"Copied {src.name} to {dst}"
    except OSError as e:
        return False, str(e)
