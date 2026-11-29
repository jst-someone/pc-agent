import os
import re
import string
from pathlib import Path

DOWNLOAD_MAGIC = b"RPCF"
_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def list_directory(raw_path: str | None = None, max_entries: int = 400) -> dict:
    """
    Lists directory contents for the PC -> Phone file browser.
    Empty/None path defaults to the user's home directory; '__DRIVES__' lists
    available Windows drive roots (or '/' on POSIX).
    """
    req = (raw_path or "").strip()
    if req == "__DRIVES__":
        entries = []
        if os.name == "nt":
            for letter in string.ascii_uppercase:
                root = f"{letter}:\\"
                if os.path.exists(root):
                    entries.append({"name": root, "path": root, "is_dir": True, "size": 0})
        else:
            entries.append({"name": "/", "path": "/", "is_dir": True, "size": 0})
        return {"type": "dir_list", "path": "__DRIVES__", "parent": None, "entries": entries}

    target = Path(req) if req else Path.home()
    try:
        target = target.resolve()
    except OSError:
        target = Path.home()

    if not target.is_dir():
        return {"type": "dir_list_error", "reason": f"Not a directory: {target}"}

    parent_path = str(target.parent)
    if parent_path == str(target):
        parent = "__DRIVES__"
    else:
        parent = parent_path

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
    entries = (dirs + files)[:max_entries]
    return {
        "type": "dir_list",
        "path": str(target),
        "parent": parent,
        "entries": entries,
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

    def start(self, meta: dict) -> dict:
        self.abort()
        try:
            size = int(meta.get("size"))
        except (TypeError, ValueError):
            return {"type": "file_error", "reason": "bad size"}
        if size < 0 or size > self.max_bytes:
            return {"type": "file_error", "reason": "file too large"}
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            self._final = _unique(self.directory, safe_name(meta.get("name")))
            self._part = self._final.with_name(self._final.name + ".part")
            self._handle = open(self._part, "wb")
        except OSError as e:
            self.abort()
            return {"type": "file_error", "reason": str(e)}
        self._remaining = size
        if size == 0:
            return self._finish()
        return {"type": "file_ready"}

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
