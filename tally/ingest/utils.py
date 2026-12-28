"""Shared ingestion utilities."""

import datetime as dt
import hashlib
import os
import re
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

DSBOT_TEMP_MARKERS = (
    "dsb-cc-",
    "dsb-probe-",
    "dsb-real-",
    "dsb-rec-",
    "dsb-macframe.",
    ".dsh-test-",
    "/T/dsb-",
    "/tmp/dsb-",
)

ROLLOUT_TS_RE = re.compile(r"rollout-(\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2})")
_WIN_DRIVE_URI_RE = re.compile(r"^/([A-Za-z]:[/\\])")

_VSCODE_EDITORS = (
    "Code",
    "Code - Insiders",
    "VSCodium",
    "Cursor",
    "Windsurf",
    "Trae",
    "Positron",
    "Antigravity",
)


def iso_ms(value):
    if not value:
        return 0
    if isinstance(value, (int, float)):
        return int(value if value > 10**11 else value * 1000)
    try:
        return int(dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return 0


def read_new_lines(path, offset):
    """Complete lines appended to `path` after byte `offset`: (lines, new_offset, was_reset).

    An unfinished last line stays unread until its newline arrives, and a file that
    shrank is read again from the start with `was_reset=True`.
    """
    size = path.stat().st_size
    reset = size < offset
    if reset:
        offset = 0
    if size == offset:
        return [], offset, reset
    with open(path, "rb") as handle:
        handle.seek(offset)
        chunk = handle.read()
    end = chunk.rfind(b"\n")
    if end < 0:
        return [], offset, reset
    return chunk[: end + 1].splitlines(), offset + end + 1, reset


class LineScan:
    """Stream the complete lines appended to `path` since `state`, one at a time.

    Same rules as read_new_lines, but a log of any size never sits in memory. A file replaced by another one is read
    from the start as well: `state` holds a digest of the last bytes read. Save `mark` with the state afterwards.
    """

    TAIL = 128

    def __init__(self, path, state):
        self.path = path
        st = path.stat()
        self.offset = state["offset"]
        self.mtime = st.st_mtime_ns
        self.tail = state.get("tail")
        self.reset = st.st_size < self.offset or (self.mtime != state.get("mtime") and not self._same_file())
        if self.reset:
            self.offset, self.tail = 0, None
        self.changed = self.reset or st.st_size > self.offset

    def _same_file(self):
        if not self.offset or not self.tail:
            return True
        size, digest = self.tail
        with open(self.path, "rb") as handle:
            handle.seek(self.offset - size)
            return self._digest(handle.read(size)) == digest

    @staticmethod
    def _digest(raw):
        return hashlib.blake2b(raw, digest_size=8).hexdigest()

    @property
    def mark(self):
        return {"offset": self.offset, "tail": self.tail, "mtime": self.mtime}

    def __iter__(self):
        if not self.changed:
            return
        last = b""
        try:
            with open(self.path, "rb") as handle:
                handle.seek(self.offset)
                for raw in handle:
                    if not raw.endswith(b"\n"):
                        return
                    self.offset += len(raw)
                    last = raw
                    yield raw
        finally:
            if last:
                last = last[-self.TAIL:]
                self.tail = [len(last), self._digest(last)]


def parse_file_uri(uri):
    """Convert a `file:///...` URI (POSIX or Windows) or plain path to a clean local path."""
    raw = (uri or "").strip()
    if not raw:
        return ""
    if raw.startswith("file://"):
        parsed = urlparse(raw)
        path = unquote(parsed.path or "")
        if _WIN_DRIVE_URI_RE.match(path):
            path = path[1:]
        elif parsed.netloc and parsed.netloc not in ("localhost", "127.0.0.1"):
            path = "//" + parsed.netloc + path
        return path.rstrip("/\\") or "/"
    cleaned = raw.rstrip("/\\")
    if len(cleaned) == 2 and cleaned[1] == ":":
        return cleaned + "/"
    return cleaned or "/"


def is_dsbot_temp_dir(path_str):
    """Return True for DS Bot automated sub-runs / test harnesses, NEVER normal DS Bot dev dirs."""
    if not path_str:
        return False
    s = str(path_str).replace("\\", "/")
    for marker in DSBOT_TEMP_MARKERS:
        if marker in s:
            return True
    return False


def dedupe_paths(paths):
    """Deduplicate Path-like items by resolved realpath while preserving order."""
    out = []
    seen = set()
    for item in paths:
        if not item:
            continue
        p = Path(item).expanduser()
        try:
            key = str(p.resolve()) if p.exists() else os.path.abspath(str(p))
        except OSError:
            key = os.path.abspath(str(p))
        if sys.platform == "win32":
            key = key.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


def env_paths(var_name, split_comma=False):
    """Parse an environment variable containing one or more filesystem paths."""
    raw = (os.environ.get(var_name) or "").strip()
    if not raw:
        return []
    parts = [raw]
    if os.pathsep in raw:
        parts = [p for chunk in parts for p in chunk.split(os.pathsep)]
    if split_comma:
        parts = [p for chunk in parts for p in chunk.split(",")]
    return dedupe_paths(p.strip() for p in parts if p.strip())


def t3_userdata_dirs(home):
    """T3 Code's own data folders on this machine."""
    dirs = env_paths("T3_USERDATA_DIR") + [Path(home) / ".t3/userdata"]
    appdata = (os.environ.get("APPDATA") or "").strip()
    if appdata:
        dirs.append(Path(appdata).expanduser() / "t3/userdata")
    return dedupe_paths(dirs)


def openbot_account_paths(home, pattern):
    """Matches of `pattern` inside every login account's own folder that OpenBot keeps. Accounts come and go."""
    bases = [xdg_config_home(home) / "OpenBot", Path(home) / "Library/Application Support/OpenBot"]
    return dedupe_paths(p for base in bases for p in sorted(base.glob("provider-accounts/*/" + pattern)))


def xdg_data_home(home=None):
    base = Path(home) if home else Path.home()
    env = (os.environ.get("XDG_DATA_HOME") or "").strip()
    return Path(env).expanduser() if env else (base / ".local/share")


def xdg_config_home(home=None):
    base = Path(home) if home else Path.home()
    env = (os.environ.get("XDG_CONFIG_HOME") or "").strip()
    return Path(env).expanduser() if env else (base / ".config")


def platform_data_candidates(rel_path, home=None):
    """Return cross-platform candidate paths for an app data file/dir (XDG, POSIX, Windows)."""
    base = Path(home) if home else Path.home()
    candidates = [
        xdg_data_home(base) / rel_path,
        base / ".local/share" / rel_path,
    ]
    for win_var in ("LOCALAPPDATA", "APPDATA"):
        val = (os.environ.get(win_var) or "").strip()
        if val:
            candidates.append(Path(val).expanduser() / rel_path)
    if sys.platform == "darwin":
        candidates.append(base / "Library/Application Support" / rel_path)
    return dedupe_paths(candidates)


def vscode_global_storage_dirs(home=None):
    """Discover VS Code & fork `User/globalStorage` directories on macOS, Linux, and Windows."""
    base = Path(home) if home else Path.home()
    candidates = []
    # macOS desktop editors
    mac_root = base / "Library/Application Support"
    for app in _VSCODE_EDITORS:
        candidates.append(mac_root / app / "User/globalStorage")
    # Linux / XDG desktop editors
    for cfg_root in dedupe_paths([xdg_config_home(base), base / ".config"]):
        for app in _VSCODE_EDITORS:
            candidates.append(cfg_root / app / "User/globalStorage")
    # Remote SSH / WSL server globalStorage
    for srv in (".vscode-server", ".vscode-server-insiders", ".cursor-server", ".windsurf-server"):
        candidates.append(base / srv / "data/User/globalStorage")
    # Windows %APPDATA%
    appdata = (os.environ.get("APPDATA") or "").strip()
    if appdata:
        ap = Path(appdata).expanduser()
        for app in _VSCODE_EDITORS:
            candidates.append(ap / app / "User/globalStorage")
    return dedupe_paths(candidates)


def file_signature(path):
    """Return [mtime_ns, size] for a path (plus -wal if SQLite WAL exists)."""
    p = Path(path)
    st = p.stat()
    sig = [int(st.st_mtime_ns), int(st.st_size)]
    wal = p.with_name(p.name + "-wal")
    if wal.exists():
        try:
            wst = wal.stat()
            sig.extend([int(wst.st_mtime_ns), int(wst.st_size)])
        except OSError:
            pass
    return sig


def rollout_sort_key(path):
    """Sort Codex rollout files chronologically by embedded timestamp, not directory path."""
    name = Path(path).name
    m = ROLLOUT_TS_RE.search(name)
    ts = m.group(1) if m else ""
    return (ts, name, str(path))
