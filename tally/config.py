"""Configuration, timezone handling, model normalization, and hot-reloadable pricing."""

import bisect
import datetime as dt
import functools
import json
import math
import os
import re
import sys
import threading
import time
from pathlib import Path

try:
    import zoneinfo
except ImportError:  # Python < 3.9
    zoneinfo = None

VERSION = "2.9.2"

_PKG_DIR = Path(__file__).resolve().parent
_ASSETS = _PKG_DIR / "_assets"
ROOT = _PKG_DIR.parent
_IN_CHECKOUT = (ROOT / "web").is_dir()
WEB = (ROOT / "web") if _IN_CHECKOUT else (_ASSETS / "web")
PRICES_PATH = (ROOT / "prices.json") if (ROOT / "prices.json").is_file() else (_ASSETS / "prices.json")
SUBSCRIPTIONS_PATH = (
    (ROOT / "subscriptions.json") if (ROOT / "subscriptions.json").is_file() else (_ASSETS / "subscriptions.json")
)
CONFIG_PATH = ROOT / "config.json"
HOME = Path.home()


def _default_data_dir():
    env_dir = os.environ.get("TALLY_DATA_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    if _IN_CHECKOUT:
        return ROOT / "data"
    xdg = os.environ.get("XDG_DATA_HOME")
    return (Path(xdg).expanduser() if xdg else HOME / ".local/share") / "tally"


DATA = _default_data_dir()
DB_PATH = DATA / "tally.db"
USER_CONFIG_PATH = DATA / "config.json"
USER_PRICES_PATH = DATA / "prices.local.json"
USER_SUBSCRIPTIONS_PATH = DATA / "subscriptions.local.json"

# How one hub and its machines are set up. A hub.json beside this folder changes any of it.
HUB = {
    "origin": "",  # the address the hub's page is opened at, https://…
    "timezone": "UTC",
    "lang": "",  # what the page starts in, one of LANGS in web/js/i18n.js, or the browser's own
    # `stale_hours`: how long a machine may be silent before the page says so
    "devices": [
        {"id": "laptop", "label": "笔记本", "label_en": "Laptop", "stale_hours": 48},
        {"id": "desktop", "label": "台式机", "label_en": "Desktop", "stale_hours": 6},
        {"id": "server", "label": "服务器", "label_en": "Server", "stale_hours": 3},
    ],
    "own": "server",  # the one the hub itself runs on
    "daily": {},  # sums per day that other programs on the hub write, by source: {"bot": "My bot"}
}


def read_hub(path):
    """HUB with what the file says. A mistake in it stops the program: rows must never be filed under a wrong machine."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(found, dict):
            raise ValueError("not an object")
        hub = {**HUB, **found}
        devices = []
        for item in hub["devices"]:
            label = item.get("label_en") or item.get("label") or item["id"]
            devices.append({"label": label, "label_en": label, "stale_hours": 24, **item})
        hub["devices"] = devices
        ids = [item["id"] for item in devices]
        if not all(isinstance(i, str) and re.fullmatch(r"[a-z0-9-]{1,32}", i) for i in ids) or len(set(ids)) != len(ids):
            raise ValueError("every device needs its own id of a-z, 0-9 and -")
        if "account" in ids:
            raise ValueError("no device can be called account")
        if hub["own"] not in ids:
            raise ValueError("own must be the id of one of the devices")
        if not all(isinstance(hub[key], str) for key in ("origin", "timezone", "lang")) or not isinstance(hub["daily"], dict):
            raise ValueError("origin, timezone and lang are texts, daily is an object")
        return hub
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise SystemExit("Mistake in %s: %s" % (path.name, exc if isinstance(exc, ValueError) else type(exc).__name__)) from None


_hub_path = Path(os.environ.get("TALLY_HUB_CONFIG") or ROOT / "hub.json")
if _hub_path.is_file():
    HUB = read_hub(_hub_path)

# Cursor reports the whole account, the same rows on every machine: not any one machine's usage.
DEVICES = (*HUB["devices"], {"id": "account", "label": "Cursor 账号", "label_en": "Cursor account", "stale_hours": None})
SENDERS = tuple(item["id"] for item in HUB["devices"] if item["id"] != HUB["own"])
DEVICE_BY_ID = {item["id"]: item for item in DEVICES}
ACCOUNT_SOURCES = ("cursor", "grokbot")

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}

ZONE_CHOICES = [
    {"id": "system", "label": "系统时区", "label_en": "System"},
    {"id": "UTC", "label": "UTC", "label_en": "UTC"},
    {"id": "Asia/Shanghai", "label": "北京时间", "label_en": "Beijing"},
    {"id": "Asia/Hong_Kong", "label": "香港", "label_en": "Hong Kong"},
    {"id": "Asia/Taipei", "label": "台北", "label_en": "Taipei"},
    {"id": "Asia/Tokyo", "label": "东京", "label_en": "Tokyo"},
    {"id": "Asia/Seoul", "label": "首尔", "label_en": "Seoul"},
    {"id": "Asia/Singapore", "label": "新加坡", "label_en": "Singapore"},
    {"id": "Asia/Kolkata", "label": "印度 (加尔各答)", "label_en": "Kolkata"},
    {"id": "Asia/Dubai", "label": "迪拜", "label_en": "Dubai"},
    {"id": "Europe/London", "label": "伦敦", "label_en": "London"},
    {"id": "Europe/Paris", "label": "巴黎", "label_en": "Paris"},
    {"id": "Europe/Berlin", "label": "柏林", "label_en": "Berlin"},
    {"id": "America/New_York", "label": "纽约", "label_en": "New York"},
    {"id": "America/Chicago", "label": "芝加哥", "label_en": "Chicago"},
    {"id": "America/Denver", "label": "丹佛", "label_en": "Denver"},
    {"id": "America/Los_Angeles", "label": "洛杉矶", "label_en": "Los Angeles"},
    {"id": "America/Sao_Paulo", "label": "圣保罗", "label_en": "São Paulo"},
    {"id": "Australia/Sydney", "label": "悉尼", "label_en": "Sydney"},
    {"id": "Pacific/Auckland", "label": "奥克兰", "label_en": "Auckland"},
]

_FIXED_OFFSET_RE = re.compile(r"^(?:utc|gmt)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?$", re.IGNORECASE)
_ALL_ZONES_CACHE = None
_ALL_ZONES_LOWER = None

MODEL_LABELS = {
    "gemini-4-neon": "Gemini 4 Neon",
    "gemini-4-helium": "Gemini 4 Helium",
    "gemini-4-hydrogen": "Gemini 4 Hydrogen",
    "gemini-4-argon": "Gemini 4 Argon",
    "gemini-4-carbon": "Gemini 4 Carbon",
    "gemini-3.8-flash": "Gemini 3.8 Flash",
    "gemini-flash-worker": "Gemini Flash Worker",
    "gemini-pro-orchestrator": "Orchestrator (Carbon)",
    "gemini-pro-orchestrator-neon": "Orchestrator (Neon)",
    "gemini-pro-orchestrator-argon": "Orchestrator (Argon)",
    "gemini-2.5-flash": "Gemini 2.5 Flash",
    "gemini-3.1-pro": "Gemini 3.1 Pro",
    "gpt-6.1-sol": "GPT-6.1 Sol",
    "gpt-6.1-terra": "GPT-6.1 Terra",
    "gpt-6.2-sol": "GPT-6.2 Sol",
    "gpt-6.2-astra": "GPT-6.2 Astra",
    "gpt-5.6-luna": "GPT-5.6 Luna",
    "codex-auto-review": "Codex Auto Review",
    "claude-opus-5-6": "Claude Opus 5.6",
    "claude-sonnet-5-6": "Claude Sonnet 5.6",
    "claude-opus-5-5": "Claude Opus 5.5",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-haiku-5-5": "Claude Haiku 5.5",
    "claude-fable-5-2": "Claude Fable 5.2",
    "claude-fable-5-1": "Claude Fable 5.1",
    "claude-opus-5": "Claude Opus 5",
    "claude-opus-4-8": "Claude Opus 4.8",
    "claude-sonnet-4-5": "Claude Sonnet 4.5",
    "swe-2.1": "SWE-2.1",
    "swe-2.1-ultrafast": "SWE-2.1 Ultrafast",
    "swe-2-high": "SWE-2 High",
    "swe-2-max": "SWE-2 Max",
    "swe-2-flash-max": "SWE-2 Flash Max",
    "swe-2-flash-medium": "SWE-2 Flash Medium",
    "compactor-luna": "Compactor (Luna)",
    "summarizer": "Summarizer",
    "big-pickle": "OpenCode Free",
    "beam-free": "OpenCode Beam Free",
    "grok-bot-automation": "GrokBot Automation",
    "grok-bot-default": "GrokBot Default",
    "grok-bot-cua": "GrokBot CUA",
    "grok-bot-knowledge-work": "GrokBot Knowledge",
    "grok-4.7": "Grok 4.7",
    "grok-4.6": "Grok 4.6",
    "grok-4.5": "Grok 4.5",
    "composer-2.5": "Cursor Composer 2.5",
    "deepseek-v4.1-flash": "DeepSeek V4.1 Flash",
    "deepseek-v4-pro": "DeepSeek V4 Pro",
    "k3.1-pro": "Kimi K3.1 Pro",
    "glm-5.3": "GLM-5.3",
    "minimax-m3.1-flash": "MiniMax M3.1 Flash",
    "MiniMax-M4": "MiniMax M4",
    "step-5": "Step 5",
    "muse-ember-1.1": "Muse Ember 1.1",
    "muse-ember-1.1-free": "Muse Ember 1.1 Free",
    "pudding": "Pudding (Devin)",
}

CONFIG_LOCK = threading.Lock()
PRICES_LOCK = threading.RLock()
SUBS_LOCK = threading.Lock()

_PRICES_SIG = None
_PRICE_SECTIONS = ("providers", "models", "aliases", "fx", "peak")
_PRICES_DATA = {key: {} for key in _PRICE_SECTIONS}
_HUB_PRICES = None
_PRICE_CACHE = {}
_WHOLE = {}  # of each price file, what it last said when nothing was wrong with it
_REFUSED = {}  # and of one that is not used, which writing of it was said to be so

_SUBS_SIG = None
_SUBS_LIST = []
_SUB_BY_SOURCE = {}
_SUB_BY_ID = {}


# --------------------------------------------------------------------------
# Timezone & config.json
# --------------------------------------------------------------------------

def load_config():
    data = {}
    for candidate in (USER_CONFIG_PATH, CONFIG_PATH):
        try:
            loaded = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(loaded, dict):
            data = loaded
            break
    try:
        refresh = checked_refresh(data.get("refresh"))
    except ValueError:
        refresh = None
    return {"timezone": str(data.get("timezone") or "system"), "refresh": refresh}


REFRESH_LEAST, REFRESH_MOST = 30, 3600


def checked_refresh(seconds):
    """Every how many seconds the numbers are to be new: a whole number in bounds, or None, which picks nothing."""
    if seconds is None:
        return None
    if type(seconds) is not int or not REFRESH_LEAST <= seconds <= REFRESH_MOST:
        raise ValueError("refresh: %d to %d seconds" % (REFRESH_LEAST, REFRESH_MOST))
    return seconds


def refresh_payload():
    """`seconds` is what counts: how often the collectors send to a hub, or a server of its own reads the logs. `page` and
    `bar` say how often an open page and a menu bar ask for that. In front of a hub they ask at least as often as they
    did before this could be picked: it costs little, and what a collector sent would only be seen later."""
    picked, collected = CONFIG.get("refresh"), CONFIG.get("collected")
    usual = 600 if collected else 60
    return {
        "seconds": picked or usual, "usual": usual, "least": REFRESH_LEAST, "most": REFRESH_MOST,
        "page": min(picked or 60, 60) if collected else picked or 60,
        "bar": min(picked or 300, 300) if collected else picked or 300,
    }


def set_data_dir(path):
    """Redirect runtime SQLite cache and local config/pricing overrides to `path`."""
    global DATA, DB_PATH, USER_CONFIG_PATH, USER_PRICES_PATH, USER_SUBSCRIPTIONS_PATH
    global _PRICES_SIG, _SUBS_SIG, _HUB_PRICES
    target = Path(path).expanduser()
    DATA = target
    DB_PATH = target / "tally.db"
    USER_CONFIG_PATH = target / "config.json"
    USER_PRICES_PATH = target / "prices.local.json"
    USER_SUBSCRIPTIONS_PATH = target / "subscriptions.local.json"
    with CONFIG_LOCK:
        CONFIG.clear()
        CONFIG.update(load_config())
    with PRICES_LOCK:
        _HUB_PRICES = None
        _PRICES_SIG = None
        _PRICE_CACHE.clear()
    with SUBS_LOCK:
        _SUBS_SIG = None
    get_prices()
    get_subscriptions()
    return DATA


CONFIG = load_config()


def parse_fixed_offset(name):
    """Parse a fixed UTC offset string like 'UTC+8', '+05:30', 'GMT-4' -> (canonical_id, tzinfo) or None."""
    raw = (name or "").strip()
    if not raw:
        return None
    if raw.upper() in ("UTC", "GMT", "Z"):
        return "UTC", dt.timezone.utc
    m = _FIXED_OFFSET_RE.match(raw)
    if not m:
        return None
    sign, h_str, m_str = m.group(1), m.group(2), m.group(3)
    hours = int(h_str)
    minutes = int(m_str) if m_str is not None else 0
    if hours > 14 or minutes >= 60 or (hours == 14 and minutes > 0):
        return None
    if hours == 0 and minutes == 0:
        return "UTC", dt.timezone.utc
    total = (hours * 60 + minutes) * (1 if sign == "+" else -1)
    canon = "UTC%s%02d:%02d" % (sign, hours, minutes)
    return canon, dt.timezone(dt.timedelta(minutes=total))


def _ensure_zone_index():
    global _ALL_ZONES_CACHE, _ALL_ZONES_LOWER
    if _ALL_ZONES_CACHE is not None:
        return _ALL_ZONES_CACHE, _ALL_ZONES_LOWER
    raw_zones = set()
    if zoneinfo is not None:
        try:
            raw_zones = set(zoneinfo.available_timezones())
        except Exception:
            raw_zones = set()
    filtered = sorted(
        z for z in raw_zones
        if "/" in z and not z.startswith(("Etc/", "posix/", "right/", "SystemV/"))
    )
    _ALL_ZONES_CACHE = ["UTC"] + [z for z in filtered if z != "UTC"]
    _ALL_ZONES_LOWER = {z.lower(): z for z in raw_zones}
    return _ALL_ZONES_CACHE, _ALL_ZONES_LOWER


def all_timezones():
    """Return sorted list of canonical IANA timezones available in this Python runtime."""
    zones, _ = _ensure_zone_index()
    return zones


def format_utc_offset(seconds):
    if seconds is None:
        return ""
    total_min = int(round(seconds / 60.0))
    if total_min == 0:
        return "UTC+00:00"
    sign = "+" if total_min > 0 else "-"
    total_min = abs(total_min)
    return "UTC%s%02d:%02d" % (sign, total_min // 60, total_min % 60)


def zone():
    """The tzinfo (ZoneInfo or fixed UTC offset) buckets use, or None for local system time zone."""
    name = (CONFIG.get("timezone") or "system").strip()
    if name.lower() in ("", "system", "local"):
        return None
    fixed = parse_fixed_offset(name)
    if fixed is not None:
        return fixed[1]
    if zoneinfo is None:
        return None
    try:
        return zoneinfo.ZoneInfo(name)
    except Exception:
        return None


def zone_id():
    return CONFIG.get("timezone") or "system"


def zone_name():
    """The IANA name of the zone that is counted in, "" when there is none to give."""
    name = zone_id()
    if name.lower() in ("system", "local"):
        name = os.environ.get("TZ")
        if name is None:
            name = os.path.realpath("/etc/localtime")
        name = name.lstrip(":").split("zoneinfo/")[-1]
    return _ensure_zone_index()[1].get(name.lower(), "")


def zone_label(lang="zh"):
    zid = zone_id()
    key = "label_en" if lang == "en" else "label"
    found = next((item.get(key) or item["label"] for item in ZONE_CHOICES if item["id"] == zid), None)
    if found:
        return found
    fixed = parse_fixed_offset(zid)
    if fixed is not None:
        return fixed[0]
    return zid.replace("_", " ").rsplit("/", 1)[-1]


def zone_now():
    """Wall-clock time in the configured zone, as a naive datetime."""
    found = zone()
    if found is None:
        return dt.datetime.now()
    return dt.datetime.now(found).replace(tzinfo=None)


def zone_ms(naive):
    """Naive wall-clock datetime in the configured zone -> epoch milliseconds."""
    found = zone()
    if found is None:
        return int(naive.timestamp() * 1000)
    return int(naive.replace(tzinfo=found).timestamp() * 1000)


def zone_offset(ms):
    """Seconds east of UTC at that instant in the configured zone."""
    found = zone()
    if found is None:
        return None
    return int(dt.datetime.fromtimestamp(ms / 1000.0, found).utcoffset().total_seconds())


def zone_clock_dt(ms):
    """Epoch milliseconds -> naive datetime on the configured zone's clock."""
    found = zone()
    if found is None:
        return dt.datetime.fromtimestamp(ms / 1000.0)
    return dt.datetime.fromtimestamp(ms / 1000.0, found).replace(tzinfo=None)


def config_payload():
    now_local = dt.datetime.now().astimezone()
    active_tz = zone()
    active_offset = (
        dt.datetime.now(active_tz).utcoffset()
        if active_tz is not None
        else now_local.utcoffset()
    )
    offset_sec = int(active_offset.total_seconds()) if active_offset is not None else 0
    return {
        "timezone": zone_id(),
        "zone": zone_name(),
        "lang": HUB["lang"],
        "label": zone_label("zh"),
        "label_en": zone_label("en"),
        "offset": format_utc_offset(offset_sec),
        "zones": ZONE_CHOICES,
        "all_zones": all_timezones(),
        "refresh": refresh_payload(),
        "now": zone_now().strftime("%Y-%m-%d %H:%M"),
        "system_now": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
    }


def save_timezone(name, persist=None):
    """Validate and persist an IANA timezone, fixed UTC offset (e.g. UTC+08:00), or 'system'."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("timezone required")
    raw = name.strip()
    if raw.lower() in ("system", "local"):
        canon = "system"
    else:
        fixed = parse_fixed_offset(raw)
        if fixed is not None:
            canon = fixed[0]
        elif zoneinfo is None:
            raise ValueError("zoneinfo unavailable (use 'system' or fixed offset like UTC+08:00)")
        else:
            _, lower_map = _ensure_zone_index()
            matched = lower_map.get(raw.lower())
            if not matched:
                raise ValueError("unknown timezone: " + raw)
            canon = matched
    return _save_setting("timezone", canon, persist)


def _save_setting(key, value, persist):
    with CONFIG_LOCK:
        if persist:
            persist(key, value)
        else:
            USER_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = USER_CONFIG_PATH.with_name(USER_CONFIG_PATH.name + ".tmp")
            kept = {k: v for k, v in dict(CONFIG, **{key: value}).items() if k in ("timezone", "refresh") and v is not None}
            tmp.write_text(json.dumps(kept, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, USER_CONFIG_PATH)
        CONFIG[key] = value
    return config_payload()


def save_config(body, persist=None):
    """One setting at a time: {"timezone": name} or {"refresh": seconds}, where null picks nothing."""
    if "refresh" in body:
        return _save_setting("refresh", checked_refresh(body["refresh"]), persist)
    return save_timezone(body.get("timezone"), persist)


# --------------------------------------------------------------------------
# Hot-reloadable prices.json & subscriptions.json
# --------------------------------------------------------------------------

def _file_sig(path):
    try:
        st = path.stat()
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _still_ours(entry):
    """Whether an entry with `mine` still says the numbers that were written beside it. A version before this one takes
    the entry as it is and writes over the numbers: then all of it is what the user last said."""
    return isinstance(entry.get("mine"), dict) and entry.get("wrote") == {key: entry.get(key) for key in RATE_KEYS}


def _as_saved_before(entry):
    return {key: value for key, value in entry.items() if key not in ("mine", "of", "under", "wrote")}


def _over(listed, mine):
    """The list's price with the user's numbers over it."""
    merged = dict(listed, mine=mine)
    if mine:  # it is the user's price now
        for key in ("source", "read", "note", "assumed"):
            merged.pop(key, None)
    return merged


def _with_own_prices(entry, base):
    """A price saved on the page over the list's: `mine` are the numbers that were typed, and only they are the user's.
    Each says when it was typed and which changes of the list's price were known then. The rest of the entry is for a
    version that does not know this: it takes it as it is."""
    if "mine" not in entry:
        return entry
    under = entry.get("under") or base.get(entry.get("of"))
    if not under or not _still_ours(entry):  # or the model has left the list: the numbers as they were written stand
        return _as_saved_before(entry)
    merged = _over(under, entry["mine"])
    for key in ("label", "assumed"):
        if entry.get(key):
            merged[key] = entry[key]
    return merged


def _merge_prices(base, override):
    merged = {section: dict(base.get(section) or {}) for section in _PRICE_SECTIONS}
    if isinstance(override, dict):
        for section in _PRICE_SECTIONS:
            extra = override.get(section)
            if isinstance(extra, dict):
                if section == "models":
                    extra = {name: _with_own_prices(entry, base.get("models") or {}) for name, entry in extra.items()}
                merged[section].update(extra)
    return merged


# What a rate of a day may be, in units for a dollar: one outside is read wrong.
_RATES_WITHIN = {"CNY": (5, 9)}


def _number(value, within=(0, math.inf)):
    if type(value) not in (int, float) or not within[0] <= value < within[1]:
        raise ValueError("not a number that can be: %r" % (value,))


def _check_part(part):
    """A price, a long prompt's step of it, or a change on a day."""
    for key in (*RATE_KEYS, "explicit_read", "fast", "ultrafast", "flex", "offpeak"):
        if key in part:
            _number(part[key])
    for step in long_steps_of(part):
        _number(step["over"])
        _check_part(step)


def _check_prices(data, whole_list):
    """Raises unless all of this can be taken as a price file: one wrong or half-written place must not take prices away
    or put wrong ones in their place."""
    if not isinstance(data, dict):
        raise ValueError("not an object")
    for section in _PRICE_SECTIONS:
        if not isinstance(data.get(section, {}), dict):
            raise ValueError("%s is not an object" % section)
    models, currencies = data.get("models", {}), {"USD", "CNY", *data.get("fx", {})}
    if whole_list and not models:
        raise ValueError("no models")
    for name, entry in models.items():
        try:
            for key in ("input", "output"):  # a free model says 0, one without a price is not in the list
                _number(entry[key])
            _check_part(entry)
            for change in entry.get("changes", []):
                moment(change["from"])
                _check_part(change)
            for own in entry.get("mine", {}).values():
                _number(own["price"]), _number(own["at"]), list(own["known"])
            if entry.get("currency", "USD") not in currencies:
                raise ValueError("unknown currency")
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise ValueError("%s: %s %s" % (name, type(exc).__name__, exc)) from None
    try:
        for currency, rate in data.get("fx", {}).items():
            within = _RATES_WITHIN.get(currency, (1e-9, math.inf))
            if "days" not in rate:
                _number(rate["per_usd"], within)
            for month, days in rate.get("days", {}).items():
                for day, value in days.items():
                    dt.date(int(month[:4]), int(month[5:]), int(day))
                    _number(value, within)
        peak = data.get("peak", {})
        for first, end in peak.get("hours_utc", []):
            range(first, end)
        for first, last in peak.get("holidays", []):
            dt.date.fromisoformat(first), dt.date.fromisoformat(last)
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise ValueError("rates or peak times: %s %s" % (type(exc).__name__, exc)) from None


def _price_file(path, whole_list=False):
    """What a price file says, or what it said when nothing was wrong with it; None for a file that is not there."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        _check_prices(data, whole_list)
    except FileNotFoundError:  # taken away on purpose
        _WHOLE.pop(path, None)
        return None
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        written = _file_sig(path)
        if _REFUSED.get(path) != written:
            _REFUSED[path] = written
            print("%s is not used%s: %s" % (path.name, ", the last whole one stays" if path in _WHOLE else "", exc), file=sys.stderr)
        return _WHOLE.get(path)
    _WHOLE[path] = data
    return data


def price_overrides():
    if _HUB_PRICES is not None:
        return _HUB_PRICES
    return _price_file(USER_PRICES_PATH)


def use_hub_prices(override):
    global _PRICES_SIG, _HUB_PRICES
    with PRICES_LOCK:
        _HUB_PRICES = override
        _PRICES_SIG = None
        get_prices()


def get_prices():
    """Return latest merged prices dict (defaults + user overrides), auto-reloading on change."""
    global _PRICES_SIG, _PRICES_DATA
    if _HUB_PRICES is not None and _PRICES_SIG is not None:
        return _PRICES_DATA  # a release never changes its own files: no look at the disk for each of thousands of rows
    sig = (_file_sig(PRICES_PATH), _file_sig(USER_PRICES_PATH))
    if sig != (None, None) and sig == _PRICES_SIG:
        return _PRICES_DATA
    with PRICES_LOCK:
        sig = (_file_sig(PRICES_PATH), _file_sig(USER_PRICES_PATH))
        if sig != (None, None) and sig == _PRICES_SIG:
            return _PRICES_DATA
        base = _price_file(PRICES_PATH, whole_list=True)
        override = price_overrides()
        if base is not None or override is not None:
            _PRICES_DATA = _merge_prices(base or {}, override or {})
            _PRICES_SIG = sig
            _PRICE_CACHE.clear()
        return _PRICES_DATA


def get_subscriptions():
    """Return latest subscriptions list (local override if present, else defaults)."""
    global _SUBS_SIG, _SUBS_LIST, _SUB_BY_SOURCE, _SUB_BY_ID
    if _HUB_PRICES is not None and _SUBS_SIG is not None:
        return _SUBS_LIST
    sig = (_file_sig(SUBSCRIPTIONS_PATH), _file_sig(USER_SUBSCRIPTIONS_PATH))
    if sig != (None, None) and sig == _SUBS_SIG:
        return _SUBS_LIST
    with SUBS_LOCK:
        sig = (_file_sig(SUBSCRIPTIONS_PATH), _file_sig(USER_SUBSCRIPTIONS_PATH))
        if sig != (None, None) and sig == _SUBS_SIG:
            return _SUBS_LIST
        source_path = USER_SUBSCRIPTIONS_PATH if USER_SUBSCRIPTIONS_PATH.exists() else SUBSCRIPTIONS_PATH
        try:
            loaded = json.loads(source_path.read_text(encoding="utf-8")).get("subscriptions", [])
            if isinstance(loaded, list):
                by_src = {}
                by_id = {}
                for sub in loaded:
                    if not isinstance(sub, dict) or not sub.get("id"):
                        continue
                    by_id[sub["id"]] = sub
                    for src in sub.get("sources", []):
                        by_src[src] = sub
                _SUBS_LIST = loaded
                _SUB_BY_SOURCE = by_src
                _SUB_BY_ID = by_id
                _SUBS_SIG = sig
        except (OSError, ValueError):
            pass
        return _SUBS_LIST


def subscription_of(source):
    """The subscription a data source bills to; unlisted sources get a stand-in."""
    get_subscriptions()
    found = _SUB_BY_SOURCE.get(source)
    if found:
        return found
    return {
        "id": source, "label": HUB["daily"].get(source, source), "vendor": "", "plan": "",
        "sources": [source], "monthly": None,
    }


def subscription_by_id(sub_id):
    get_subscriptions()
    return _SUB_BY_ID.get(sub_id) or subscription_of(sub_id)


# --------------------------------------------------------------------------
# Model normalization, provider inference & pricing
# --------------------------------------------------------------------------

_CLAUDE_RE = re.compile(r"(?:claude[- ])?(opus|sonnet|haiku|fable|mythos)[ -](\d{1,2})(?!\d)(?:[.-](\d{1,2})(?!\d))?")
_GPT_RE = re.compile(r"gpt[ -](\d+)(?:[.-](\d+))?[ -](sol|astra|terra|luna)")
_GROK_RE = re.compile(r"(?:cursor[- ])?grok[- ]4[.-]([567])(?:[- ](?:build|fast|latest|thinking|low|medium|high|xhigh|max|\d{6,}))*(?: ?\([a-z]+\))?")
# A version is the whole number: 3.1 is not 3.10.
_GEMINI_RE = re.compile(r"gemini[- ](\d)[.-](\d)(?!\d)[- ](flash[- ]lite|flash|pro)")
_GEMINI_CODE_RE = re.compile(r"gemini[- ](?:4[- ])?(neon|helium|hydrogen|argon|carbon)(?![a-z0-9])")
# Names that are one model each. Only a date, an effort or a mode may follow: a longer name is another model.
_OWN_NAMES = {name: name for name in ("composer-2.5-fast", "composer-2.5", "deepseek-v4.1-flash", "deepseek-v4-pro",
                                      "k3.1-pro", "glm-5.3", "minimax-m3.1-flash", "big-pickle", "beam-free")}
_OWN_NAMES.update({"kimi-k3.1-pro": "k3.1-pro", "deepseek-flash": "deepseek-v4.1-flash"})


def _only_mode(tail):
    """True when what follows a model's name says only how or when it ran: "-mini" or "-pro" is another model."""
    tail = re.sub(r"-v\d+(:\d+)?|20\d\d-\d\d-\d\d|\d\d-20\d\d|(?<=preview)-\d\d-\d\d|(?<=exp)-\d\d-\d\d", "", tail)
    words = _WORDS | EFFORTS | {"1m", "exp", "agy"}  # "agy": run by the Antigravity CLI
    return all(t in words or re.fullmatch(r"\d{3,}|\d{1,3}k", t) for t in re.split(r"[-_ ()\[\]@:]+", tail) if t)


# What may stand before a model's name: who serves it, and from which region. Anything else is another model.
_SERVED_BY = re.compile(r"^(?:(?:us|eu|apac|au|jp|global)\.)?(?:(?:anthropic|amazon|meta|mistral|deepseek|qwen|google|openai)\.)?")


def _own_names():
    """The names the user set a price of their own for: they stay as written."""
    return _listed(("own",), lambda _: frozenset((price_overrides() or {}).get("models") or ()))


def canonical_model(raw):
    """Map raw model display names and versioned/effort-suffixed IDs to canonical IDs. Only the decorations tools put
    around a name are taken off: a name that says anything else stays as it is, and so finds no price."""
    s = _SPEED_MARK.sub("", (raw or "").strip()).strip()  # "[fast]" is how it ran, speed_of reads it from raw_model
    if not s:
        return "unknown"
    if s in _own_names():
        return s
    low = s.lower()
    bare = _SERVED_BY.sub("", low.rsplit("/", 1)[-1])

    found = _tier_ending(bare)  # "gpt-5.4-fast" is gpt-5.4; speed_of reads the tier from raw_model
    if found:
        return found[0]

    # Anthropic Claude family: "claude-opus-5-6", "Claude Opus 5.6 (High)", "us.anthropic.claude-opus-5-20260801-v1:0"
    m = _CLAUDE_RE.match(bare)
    if m and _only_mode(bare[m.end():]):
        return "-".join(["claude"] + [part for part in m.groups() if part])
    m = re.match(r"(?:claude[- ])?(?:3[.-]([57])[- ]sonnet|sonnet[- ]3[.-]([57])(?!\d))", bare)
    if m and _only_mode(bare[m.end():]):
        return "claude-3-%s-sonnet" % (m[1] or m[2])

    # Google Gemini / Antigravity family, and Antigravity's own names
    m = re.match(r"gemini[- ]pro[- ]orchestrator(?:[- ](neon|argon|carbon))?|orchestrator \((neon|argon|carbon)\)", bare)
    if m and _only_mode(bare[m.end():]):
        which = m[1] or m[2]
        return "gemini-pro-orchestrator" + ("-" + which if which in ("neon", "argon") else "")
    m = re.match(r"(?:gemini-)?flash-worker", bare)
    if m and _only_mode(bare[m.end():]):
        return "gemini-flash-worker"
    m = _GEMINI_CODE_RE.match(bare)
    if m and _only_mode(bare[m.end():].replace("-trial", "")):
        return "gemini-4-" + m[1]
    m = _GEMINI_RE.match(bare)
    if m and _only_mode(bare[m.end():]):
        name = "gemini-%s.%s-%s" % (m[1], m[2], m[3].replace(" ", "-"))
        if name in ("gemini-3.8-flash", "gemini-3.1-pro", "gemini-2.5-pro", "gemini-2.5-flash",
                    "gemini-2.5-flash-lite", "gemini-2.0-flash"):
            return name

    # Devin / Cognition models (SWE-2.1, its Ultrafast and SWE-2 Flash are apart from SWE-2)
    m = re.match(r"swe[- ]2([.-]1)?(?![a-z0-9]|[.-]\d)", bare)
    if m:
        tail = bare[m.end():]
        flash = bool(re.match(r"[- ]flash\b", tail))
        if _only_mode(re.sub(r"^[- ]flash\b", "", tail)):
            if m[1]:
                return "swe-2.1-ultrafast" if re.search("ultrafast|lightning", tail) else "swe-2.1"
            if flash:
                return "swe-2-flash-max" if "max" in tail else "swe-2-flash-medium"
            return "swe-2-max" if "max" in tail else "swe-2-high"
    m = re.match(r"compactor(?:-luna| \(luna\))?", bare)
    if m and _only_mode(bare[m.end():]):
        return "compactor-luna"
    m = re.match(r"summarizer", bare)
    if m and _only_mode(bare[m.end():]):
        return "summarizer"

    # OpenAI / Codex models (handles both 6.2 and 6-2 hyphenated IDs from Devin)
    m = _GPT_RE.match(bare)
    if m:
        major, minor, tier = m.groups()
        # Only an effort, a mode or a date may follow: "gpt-6-astra-mini" is another model.
        name = "gpt-%s%s-%s" % (major, "." + minor if minor else "", tier)
        rest = re.sub(r" ?\((?:%s)\)" % "|".join(EFFORTS), "", bare[m.end():])
        if _same_model(name, name + rest):
            return name
    m = re.match(r"(?:codex-)?auto-review", bare)
    if m and _only_mode(bare[m.end():]):
        return "codex-auto-review"

    # xAI / GrokBot / Cursor Grok models
    if low.startswith("grok-bot-"):
        return low
    m = _GROK_RE.fullmatch(bare)
    if m:
        return "grok-4." + m[1]

    # Cursor Composer / DeepSeek / Kimi / OpenCode / GLM / MiniMax
    for name, model in _OWN_NAMES.items():
        if bare.startswith(name) and _same_model(name, bare, _GUESS_WORDS):
            return model

    return s


_EFFORT_OR_MODE_TOKENS = {
    "low", "medium", "med", "high", "xhigh", "max", "minimal", "min",
    "fast", "thinking", "think", "tiered", "standard", "default",
    "lightning", "ultrafast", "agy", "cursor",
}


def is_variant_fingerprint(canonical_id, fingerprint):
    """Return True when a backend fingerprint carries a notable variant/canary/snapshot
    identifier beyond simple effort/mode/vendor-prefix wrappers of `canonical_id`."""
    fp = (fingerprint or "").strip()
    canon = (canonical_id or "").strip()
    if not fp or not canon or canon == "unknown":
        return False
    low_fp = fp.lower()
    low_canon = canon.lower()
    if low_fp == low_canon:
        return False
    # Human display names like "Gemini 4 Neon (XHigh)" or "gpt-6.2-sol (xhigh)" are UI/effort wrappers
    if " " in fp or "(" in fp:
        return False
    # Strip router prefixes like "devin/", "claude/", "router/devin/"
    short = low_fp.rsplit("/", 1)[-1]
    if short == low_canon:
        return False
    norm_short = short.replace(".", "-")
    norm_canon = low_canon.replace(".", "-")
    if norm_short == norm_canon:
        return False
    c_toks = {t for t in re.split(r"[-_]", norm_canon) if t}
    s_toks = [t for t in re.split(r"[-_]", norm_short) if t]
    # Ignore shortened aliases whose tokens are all subsets of canonical (e.g. "deepseek-flash")
    if set(s_toks) <= c_toks:
        return False
    extra = [t for t in s_toks if t not in c_toks and t not in _EFFORT_OR_MODE_TOKENS]
    return bool(extra)


_TRIAL_TOKENS = {"trial", "preview", "beta", "alpha", "exp", "experimental", "canary", "rc", "test", "eap", "nightly"}
EFFORTS = {"none", "minimal", "min", "low", "medium", "med", "high", "xhigh", "max", "ultra", "persistent"}


def exact_name(model, answered):
    """(name, kind): the name the provider answered with. kind: "" as published, "dated" a fixed version of it, "trial"
    says so itself, "variant" has something else added. Effort and router prefixes are no part of a name."""
    known = set(re.split(r"[-_.]", model.lower()))
    name = answered.strip().rsplit("/", 1)[-1]
    while (last := re.search(r"[-_]([a-z]+)$", name.lower())) and last[1] in EFFORTS - known:
        name = name[:last.start()]
    if not is_variant_fingerprint(model, name):
        return model, "trial" if known & _TRIAL_TOKENS else ""
    extra = {t for t in re.split(r"[-_.]", name.lower()) if t} - known - _EFFORT_OR_MODE_TOKENS
    return name, "trial" if extra & _TRIAL_TOKENS else "dated" if all(t.isdigit() for t in extra) else "variant"


def effort_of(model, raw):
    """How hard the model was asked to think, in the word of the tool. "" when the log does not say."""
    text = (raw or "").lower()
    inside = re.search(r"\(([a-z]+)\)", text)
    last = re.split(r"[-_]", text)[-1]
    word = inside.group(1) if inside else last if last not in re.split(r"[-_.]", (model or "").lower()) else ""
    return word if word in EFFORTS else ""


# Who made a model, by the start of its name. A tool that talks to many of them says its own maker for all.
_MAKERS = tuple((maker, re.compile(start)) for maker, start in (
    ("anthropic", "claude-"), ("google", "gemini-"), ("openai", r"gpt-|codex-|o[134](?:-|$)"), ("xai", ".*grok"),
    ("deepseek", "deepseek"), ("moonshot", r"kimi|moonshot|k[23](?:[.-]|$)"), ("zhipu", "glm-"), ("minimax", "minimax"),
    ("stepfun", "step-"), ("qwen", "qwen"), ("bytedance", "doubao|dola-|seed-|豆包"), ("tencent", r"hy\d|hy-|hunyuan|混元"),
    ("xiaomi", "mimo"), ("meituan", "longcat"), ("baidu", "ernie"), ("01ai", "yi-"), ("iflytek", "spark-"),
    ("sensetime", "sensenova"), ("mistral", "mistral|devstral|codestral|magistral|ministral|mixtral|pixtral"),
    ("meta", "muse-|llama"), ("cohere", "command-"), ("amazon", r"(?:amazon\.)?nova-"), ("microsoft", "mai-|phi-"),
    ("nvidia", "nemotron"), ("inception", "mercury"), ("sakana", "fugu"), ("reka", "reka-"),
    ("devin", "swe-2|compactor-luna$|summarizer$"), ("opencode", "big-pickle$|beam-free$"),
    ("cursor", "composer-|default$|github_bugbot$"),
))


def infer_provider(model, fallback="unknown"):
    """Deterministically infer the underlying model vendor from canonical model ID."""
    low = (model or "").strip().lower().rsplit("/", 1)[-1]
    if not low or low == "unknown":
        return fallback or "unknown"
    return next((maker for maker, start in _MAKERS if start.match(low)), fallback or "unknown")


# What may follow a name of the price list without making it another model's. The speed is not among them for a price:
# "-fast" is often another price, and speed_of says when it is the same model's.
_WORDS = _EFFORT_OR_MODE_TOKENS | {"preview", "latest"}
_GUESS_WORDS = _WORDS - {"fast", "ultrafast", "lightning"} | {"1m"}


def _same_model(known, name, words=_WORDS):
    """True when `name` is `known` plus only a date, an effort or a mode: never a different version."""
    head, found, tail = name.partition(known)
    if not found or (head and head[-1].isalnum()):
        return False
    tail = re.sub(r"^-20\d\d-\d\d-\d\d(?!\d)", "", tail)
    tokens = [t for t in re.split(r"[-_ ()\[\]@:]+", tail) if t]
    return (not tail or not tail[0].isalnum()) and all(t in words or (t.isdigit() and len(t) >= 6) for t in tokens)


RATE_KEYS = ("input", "output", "cache_read", "cache_write", "cache_write_1h")
FOUR = RATE_KEYS[:4]
_HOUR_MS, _DAY_MS = 3_600_000, 86_400_000
BEIJING_MS = 8 * _HOUR_MS  # no summer time there
_EPOCH_DAY = 719163  # date(1970, 1, 1).toordinal()


@functools.lru_cache(maxsize=None)
def moment(text):
    """ "2027-01-01T00:00:00-08:00" in epoch milliseconds."""
    return int(dt.datetime.fromisoformat(text).timestamp() * 1000)


def long_steps_of(part):
    """The higher prices of long prompts in a price or in a change of it, shortest first. One may stand alone."""
    long = part.get("long")
    return long if isinstance(long, list) else [long] if long else []


def _listed(key, make):
    """Something that is made of the whole price list, until the list changes."""
    with PRICES_LOCK:
        prices = get_prices()
        found = _PRICE_CACHE.get(key)
        if found is None:
            found = _PRICE_CACHE[key] = make(prices)
        return found


def _parts(prices):
    return [part for price in prices.get("models", {}).values() for part in (price, *price.get("changes", []))]


def price_names():
    """Every name the list has a price for, as it is written there, with that price."""
    def make(prices):
        models = prices.get("models", {})
        found = {name: models[key] for name, key in prices.get("aliases", {}).items() if key in models}
        return dict(found, **models)

    return _listed(("exact",), make)


def listed_price(model):
    """The entry of the price list a model is charged by, or None."""
    return _base_price(model)


def steps_of(price):
    """The prompt sizes over which this model ever costs more."""
    return tuple(sorted({s["over"] for part in (price, *price.get("changes", [])) for s in long_steps_of(part)}))


def two_caches(price):
    """Whether a cached token of this model has one price or another by whether the cache was asked for by name."""
    return any("explicit_read" in part for part in (price, *long_steps_of(price)))


def long_steps():
    """Every prompt size over which some model costs more: rows are grouped by the last of them that they pass."""
    return _listed(("steps",), lambda prices: tuple(sorted({s["over"] for part in _parts(prices) for s in long_steps_of(part)})))


def change_moments():
    """Every moment from which some price differs."""
    return _listed(("moments",), lambda prices: tuple(sorted({moment(p["from"]) for p in _parts(prices) if "from" in p})))


def peak_times():
    """(UTC hours, days since 1970 that are holidays) of the makers who charge less outside of them."""
    def make(prices):
        peak = prices.get("peak") or {}
        hours = tuple(h for first, end in peak.get("hours_utc", []) for h in range(first, end))
        days = set()
        for first, last in peak.get("holidays", []):
            start, stop = (dt.date.fromisoformat(d).toordinal() - _EPOCH_DAY for d in (first, last))
            days.update(range(start, stop + 1))
        return hours, tuple(sorted(days))

    return _listed(("peak",), make)


def off_peak(ms):
    """Not Monday to Friday in the peak hours of UTC, or a holiday."""
    hours, holidays = peak_times()
    day = ms // _DAY_MS
    return bool(hours) and not (1 <= (day + 4) % 7 <= 5 and ms // _HOUR_MS % 24 in hours and day not in holidays)


_SPEED_MARK = re.compile(r"\[(fast|ultrafast|flex)\]$", re.I)
_SPEED_NAME = re.compile(r"[- ](fast|ultrafast|flex|priority)$", re.I)


def _tier_ending(name):
    """(model, price) when `name` is an OpenAI model on the list and, as a plain ending, a tier the list sells for it.
    A name the list has itself is that model."""
    m = _SPEED_NAME.search(name)
    if not m or name.lower().replace(".", "-") in _listed(("names",), _names):
        return None
    price = _base_price(name[:m.start()])
    tier = m[1].lower()
    if not price or ("fast" if tier == "priority" else tier) not in price:
        return None
    key = next(k for k, v in get_prices()["models"].items() if v is price)
    return (key, price) if key.startswith("gpt-") else None


def speed_of(model, raw):
    """"fast", "ultrafast" or "flex" when the call ran so: marked "[fast]" by the reader, or, for Claude and GPT, part
    of the name asked for. SPEED_SQL in analytics says the same."""
    found = _SPEED_MARK.search(raw or "")
    if not found and model.startswith(("claude-", "gpt-")):
        found = _SPEED_NAME.search(raw or "")
    tier = found[1].lower() if found else ""
    if tier in ("flex", "priority") and not found[0].startswith("["):  # only OpenAI sells these by that name
        tier = ("fast" if tier == "priority" else tier) if model.startswith("gpt-") else ""
    return tier


def _days_of(currency):
    """(days since 1970, units of `currency` for a dollar) of the days a rate was announced for, in order. Empty for a
    currency with one rate for all time."""
    def make(prices):
        months = (prices.get("fx", {}).get(currency) or {}).get("days") or {}
        found = sorted((dt.date(int(month[:4]), int(month[5:]), int(day)).toordinal() - _EPOCH_DAY, rate)
                       for month, days in months.items() for day, rate in days.items())
        return tuple(day for day, _ in found), tuple(rate for _, rate in found)

    return _listed(("days", currency), make)


def rate_of(currency):
    """A function of a moment (epoch milliseconds, None: now) that gives (units of `currency` for a dollar, the day
    that was announced, whether the moment is older than every day known). It is the rate of the day in Beijing, or of
    the last one before it: none is announced on a weekend or a holiday, or yet for today."""
    days, rates = _days_of(currency)
    if not days:
        fixed = get_prices()["fx"][currency]
        return lambda ms: (fixed["per_usd"], fixed.get("date"), False)

    def at(ms):
        day = (int(time.time() * 1000 if ms is None else ms) + BEIJING_MS) // _DAY_MS
        found = bisect.bisect_right(days, day) - 1
        return rates[max(found, 0)], dt.date.fromordinal(days[max(found, 0)] + _EPOCH_DAY).isoformat(), found < 0

    return at


def currencies_of(price):
    """The other currencies than dollars in which this is priced at some time."""
    return {part.get("currency", "USD") for part in (price, *price.get("changes", []))} - {"USD"}


def by_the_day(price):
    """Whether a call of this model costs something else from one day to the next by the rate alone."""
    return any(_days_of(currency)[0] for currency in currencies_of(price)) and not set(price.get("mine", ())) >= set(FOUR)


def known_model(name):
    """The model on the price list with exactly this name, or None. price_for also takes what only looks like one."""
    prices = get_prices()
    models = prices.get("models", {})
    key = name if name in models else prices.get("aliases", {}).get(name, name)
    return key if key in models else None


def _in_time(price, at):
    """The price as it was at `at` (epoch milliseconds), or as it is now."""
    changes = price.get("changes")
    if changes:
        at = time.time() * 1000 if at is None else at
        price = dict(price)
        for change in changes:  # in the order of their days
            if at >= moment(change["from"]):
                price.update(change)
    return price


def _step(held, prompt):
    step = held
    for longer in long_steps_of(held):
        if prompt > longer["over"]:
            step = longer
    return step


def _listed_rates(step, wrote, one_cache):
    """The numbers of a step in its own currency. No price of its own for the cache: the makers bill those tokens as
    ordinary input. A write says the cache was asked for by name. Without one nobody knows which cache was read: the one
    that needs nothing set is taken."""
    inp = step.get("input", 0)
    either = "explicit_read" in step and not one_cache
    write = step.get("cache_write", inp)
    return {
        "input": inp, "output": step.get("output", 0),
        "cache_read": step["explicit_read"] if either and wrote else step.get("cache_read", inp),
        "cache_write": write, "cache_write_1h": step.get("cache_write_1h", write),
    }, either


def _own_over(price, prompt, at, listed, rates, wrote):
    """Puts the user's numbers over the list's. One was typed for the price of the moment: a long prompt's or another
    day's is in the same proportion to it as in the list, and no rate of a currency goes into it. A change that the list
    learned of later does not move it: who was first to type a new price must not get it twice. Gives the kinds of tokens
    whose rate is in dollars by that."""
    mine = price["mine"]
    one_cache = "cache_read" in mine

    def scaled(of, key):
        own = mine[of]
        seen = dict(price, changes=[change for change in price.get("changes", []) if change["from"] in own["known"]])
        then = _listed_rates(_step(_in_time(seen, own["at"]), 0), False, one_cache)[0]
        now = _listed_rates(_step(_in_time(seen, at), prompt), wrote, one_cache)[0]
        return own["price"] * now[key] / then[of] if then[of] else own["price"]

    step = _step(_in_time(price, at), prompt)
    either = "explicit_read" in step and not one_cache
    for key in mine:
        rates[key] = scaled(key, key)
    usd = set(mine)
    for key in ("cache_read", "cache_write"):  # what the list has no price of its own for goes on following input
        if "input" in mine and key not in mine and key not in step and not (key == "cache_read" and either and wrote):
            rates[key] = rates["input"]
            usd.add(key)
    if "cache_write_1h" not in mine:
        if "cache_write_1h" not in step:
            rates["cache_write_1h"] = rates["cache_write"]
            usd |= {"cache_write_1h"} if "cache_write" in usd else set()
        elif "cache_write" in mine and listed["cache_write"]:  # the hour of writing has no field of its own on the page
            rates["cache_write_1h"] = scaled("cache_write", "cache_write") * listed["cache_write_1h"] / listed["cache_write"]
            usd.add("cache_write_1h")
    return usd


def _rates(price, prompt, at, speed, off, wrote=False, read=True, per=None):
    """What a million tokens of each kind cost, in dollars. `wrote` and `read`: the call wrote to the cache, read from
    it. "assumed" says that what this call is charged rests on an assumption. With `per`, another currency is taken at
    that rate, and "usd" names the kinds that are in dollars all the same."""
    held = _in_time(price, at)
    step = _step(held, prompt)
    factor = step.get(speed, held.get(speed, 1)) if speed else 1
    if off:
        factor *= held.get("offpeak", 1)
    mine = price.get("mine") or {}
    currency = held.get("currency", "USD")
    listed, either = _listed_rates(step, wrote, "cache_read" in mine)
    one, guessed = 1, False
    if currency != "USD":
        one = per
        if one is None:
            one, _, guessed = rate_of(currency)(at)
    rates = {key: value / one for key, value in listed.items()} if one != 1 else dict(listed)
    usd = _own_over(price, prompt, at, listed, rates, wrote) if mine else set()
    if factor != 1:
        rates = {key: value * factor for key, value in rates.items()}
    if mine:
        assumed = bool(price.get("assumed"))
    else:
        assumed = bool(held.get("assumed") or step.get("assumed"))
    doubt = read and "cache_read" not in mine and ("cache_read" in held.get("doubt", ()) or (either and not wrote))
    rates.update(label=price.get("label"), assumed=bool(assumed or doubt or (guessed and not usd >= set(FOUR))))
    if per is not None:
        rates["usd"] = usd if currency != "USD" else set(rates) - {"label", "assumed"}
    return rates


def price_for(model, prompt=0, at=None, speed="", off=False, wrote=False, read=True, per=None):
    """The rates of one call: its prompt size, its time (None: now), its speed, whether it was off the peak, and whether
    it wrote to the cache and read from it."""
    price = _base_price(model)
    return _rates(price, prompt, at, speed, off, wrote, read, per) if price else None


def _names(prices):
    """Every name of the price list, written one way."""
    names = {}
    for name, key in [*prices.get("aliases", {}).items(), *((key, key) for key in prices.get("models", {}))]:
        if key in prices.get("models", {}):
            names[name.lower().replace(".", "-")] = key
    return names


_MAKER_HEAD = re.compile(r"(?:(?:us|eu|apac|global|anthropic|amazon|meta|mistral|deepseek|qwen|google|openai)-)*")


def _base_price(model):
    with PRICES_LOCK:
        prices = get_prices()
        cached = _PRICE_CACHE.get(model, _PRICE_CACHE)
        if cached is not _PRICE_CACHE:
            return cached
        models = prices.get("models", {})
        name = _SPEED_MARK.sub("", model).strip()
        key = name if name in models else prices.get("aliases", {}).get(name, name)
        if key not in models:
            names = _listed(("names",), _names)
            short = name.rsplit("/", 1)[-1].lower().replace(".", "-")
            key = names.get(name.lower().replace(".", "-")) or names.get(short)
            if key is None:
                near = [n for n in names if _same_model(n, short, _GUESS_WORDS) and _MAKER_HEAD.fullmatch(short.partition(n)[0])]
                key = names[max(near, key=len)] if near else None
        price = models.get(key)
        if price is None:
            price = (_tier_ending(short) or (None, None))[1]
        _PRICE_CACHE[model] = price
        return price


def model_label(model):
    price = _base_price(model)
    if price and price.get("label"):
        return price["label"]
    return MODEL_LABELS.get(model, model)


def model_rates(model_id):
    price = price_for(model_id)
    if not price:
        return None
    price.pop("label")
    entry = _base_price(model_id)
    currency = _in_time(entry, None).get("currency", "USD")
    if currency != "USD" and not set(entry.get("mine", ())) >= set(FOUR):
        per, day, _ = rate_of(currency)(None)
        price["fx"] = {"currency": currency, "per_usd": per, "date": day, "source": get_prices()["fx"][currency].get("source")}
    return price


def _parse_rate(value, field):
    if isinstance(value, bool):
        raise ValueError("%s must be a number" % field)
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ValueError("%s must be a number" % field)
    if not math.isfinite(num) or num < 0:
        raise ValueError("%s must be >= 0" % field)
    return num


def _written_before(price):
    """A price of one's own as a version before this one wrote it: every number in dollars, for long prompts and other
    days too, so that it counts the same after going back. A price in yuan is taken at today's rate, as then."""
    today = {currency: rate_of(currency)(None)[0] for currency in currencies_of(price)}

    def part(at):
        held = _in_time(price, at)
        per = today.get(held.get("currency"), 1)

        def numbers(prompt):
            step = _step(held, prompt)
            found = _rates(price, prompt, at, "", False, per=per)
            kept = {key: found[key] for key in RATE_KEYS}
            if "explicit_read" in step and "cache_read" not in price["mine"]:
                kept["explicit_read"] = _rates(price, prompt, at, "", False, wrote=True, per=per)["cache_read"]
            kept.update({key: step[key] for key in ("fast", "ultrafast", "flex", "offpeak") if key in step})
            return kept

        result = numbers(0)
        if "cache_read" not in price["mine"] and "doubt" in held:
            result["doubt"] = held["doubt"]
        if "long" in held:  # an empty one too: from that day on there is no step any more
            result["long"] = [dict(numbers(step["over"] + 1), over=step["over"]) for step in long_steps_of(held)]
        return result

    entry = part(0)  # before every change
    if price.get("changes"):
        entry["changes"] = [dict(part(moment(change["from"])), **{"from": change["from"]}) for change in price["changes"]]
    return entry


def _new_entry(model_id, found, given, merged, own):
    """What is saved for a model that has a price: the numbers typed now and before, and which price of the list they
    are over. The rest is for a version before this one, which takes the entry as it is."""
    typed = {"at": int(time.time() * 1000), "known": [change["from"] for change in found.get("changes", [])]}
    mine = dict(found.get("mine", {}), **{key: dict(typed, price=value) for key, value in given.items()})
    entry = _written_before(_over(found, mine))
    entry.update({key: found[key] for key in ("label", "assumed") if key in found})
    entry["mine"] = mine
    name = next((name for name, price in merged.items() if price is found), model_id)
    before = own.get(name)
    if before is None:
        entry["of"] = name
    elif _still_ours(before):
        entry.update({key: before[key] for key in ("of", "under") if key in before})
    else:  # saved whole by an earlier version
        entry["under"] = _as_saved_before(before)
    entry["wrote"] = {key: entry[key] for key in RATE_KEYS}
    return entry


def save_model_price(body, persist=None):
    """Persist a model's rate override and reload atomically. A field that is left out or empty, or named in `kept`
    because nobody typed it, stays as it was, and so does one that says what it said: only a number that was changed is
    the user's."""
    global _PRICES_SIG
    if not isinstance(body, dict):
        raise ValueError("JSON object required")
    raw_model = body.get("model")
    if not isinstance(raw_model, str) or not raw_model.strip():
        raise ValueError("model required")
    model_id = raw_model.strip()
    if len(model_id) > 200 or not model_id.isprintable():  # it is written into queries, see analytics.by_model
        raise ValueError("model name too long or not printable")

    kept = body.get("kept")
    kept = [key for key in kept if isinstance(key, str)] if isinstance(kept, list) else []
    given = {key: _parse_rate(body[key], key) for key in RATE_KEYS if key not in kept and body.get(key) not in (None, "")}
    raw_label = body.get("label")
    label = raw_label.strip() if isinstance(raw_label, str) else ""
    assumed = body.get("assumed") is True

    with PRICES_LOCK:
        merged = get_prices().get("models") or {}
        current = price_overrides()
        if current is None and persist is None and USER_PRICES_PATH.exists():
            raise ValueError("%s cannot be read: it is left as it is" % USER_PRICES_PATH.name)
        override = dict(current or {})
        models = override["models"] = dict(override.get("models") or {})
        found = merged.get(model_id) or _base_price(model_id)
        if found:
            old = _rates(found, 0, None, "", False)
            changed = {key: value for key, value in given.items() if not math.isclose(value, old[key], rel_tol=1e-9)}
            for key in ("cache_read", "cache_write"):  # as new input, where the list has no price of its own: follows it
                if key in changed and key not in found and changed[key] == changed.get("input"):
                    del changed[key]
            if not changed and (not label or label == found.get("label")) and not (assumed and not found.get("assumed")):
                return _saved(model_id)  # saved as it was: nothing is written
            entry = _new_entry(model_id, found, changed, merged, models)
        else:
            for key in ("input", "output"):
                if key not in given:
                    raise ValueError("%s rate required" % key)
            entry = dict(given)
        if label or not entry.get("label"):
            entry["label"] = label or MODEL_LABELS.get(model_id, model_id)
        entry.pop("assumed", None)
        if assumed:
            entry["assumed"] = True

        models[model_id] = entry
        if persist:
            persist("prices", override)
            use_hub_prices(override)
        else:
            USER_PRICES_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = USER_PRICES_PATH.with_name(USER_PRICES_PATH.name + ".tmp")
            tmp_path.write_text(json.dumps(override, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp_path, USER_PRICES_PATH)
            _PRICES_SIG = None
            _PRICE_CACHE.clear()
            get_prices()
        return _saved(model_id)


def _saved(model_id):
    price = price_for(model_id)
    return {"ok": True, "model": model_id, "label": model_label(model_id),
            "rates": {key: price[key] for key in (*RATE_KEYS, "assumed")}}


def cost_of(price, input_tokens, cache_read, cache_write, cache_write_1h, output, reported_cost=None):
    """Return (input_cost, cache_write_cost, cache_read_cost, output_cost) in USD.

    When `reported_cost` is provided (authoritative provider-billed cost such as from
    Cursor/GrokBot account telemetry), the returned parts sum exactly to `reported_cost`.
    """
    if reported_cost is not None:
        actual = max(0.0, float(reported_cost))
        if price:
            short_write = max(0, cache_write - cache_write_1h)
            long_rate = price.get("cache_write_1h", price["cache_write"])
            est_parts = (
                input_tokens * price["input"] / 1_000_000.0,
                (short_write * price["cache_write"] + cache_write_1h * long_rate) / 1_000_000.0,
                cache_read * price["cache_read"] / 1_000_000.0,
                output * price["output"] / 1_000_000.0,
            )
            est_sum = sum(est_parts)
            if est_sum > 0:
                scale = actual / est_sum
                return tuple(v * scale for v in est_parts)
        # No unit price table: apportion reported_cost by standard relative weights
        # (1.0 input, 1.25 cache_write, 0.1 cache_read, 4.0 output).
        weights = (
            input_tokens * 1.0,
            cache_write * 1.25,
            cache_read * 0.1,
            output * 4.0,
        )
        w_sum = sum(weights)
        if w_sum > 0:
            return tuple(actual * w / w_sum for w in weights)
        return (actual, 0.0, 0.0, 0.0)

    if not price:
        return (0.0, 0.0, 0.0, 0.0)
    short_write = max(0, cache_write - cache_write_1h)
    long_rate = price.get("cache_write_1h", price["cache_write"])
    return (
        input_tokens * price["input"] / 1_000_000.0,
        (short_write * price["cache_write"] + cache_write_1h * long_rate) / 1_000_000.0,
        cache_read * price["cache_read"] / 1_000_000.0,
        output * price["output"] / 1_000_000.0,
    )


# Warm initial caches
get_prices()
get_subscriptions()
