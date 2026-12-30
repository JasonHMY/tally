"""Local HTTP server for Tally (zero third-party dependencies, 127.0.0.1 guarded)."""

import argparse
import hashlib
import json
import os
import signal
import socketserver
import sys
import tempfile
import threading
import time
import traceback
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import config as _cfg
from . import demo
from .analytics import arg, build_calls, build_glance, build_names, build_overview, build_progress, build_session
from .config import (
    LOCAL_HOSTS,
    VERSION,
    WEB,
    config_payload,
    refresh_payload,
    save_model_price,
    save_config,
    set_data_dir,
)
from .db import init_db, meta_get, meta_set, open_db
from .ingest import ensure_fresh, known_tools, plans, reading as reading_now, set_allow_ingest

MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json",
}


def compact(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def tag_of(body):
    return 'W/"%s"' % hashlib.sha1(body).hexdigest()[:20]


def resolve_static(url_path, web_dir=None):
    """Safely resolve a URL path to a regular file inside WEB."""
    raw = unquote(url_path or "/")
    if "\x00" in raw or "\\" in raw:
        return None
    if raw == "/":
        rel_parts = ["index.html"]
    else:
        stripped = raw.lstrip("/")
        if not stripped:
            return None
        rel_parts = stripped.split("/")
        for part in rel_parts:
            if not part or part in (".", "..") or part.startswith("."):
                return None
    web_root = (web_dir or WEB).resolve()
    try:
        candidate = (web_root.joinpath(*rel_parts)).resolve()
    except OSError:
        return None
    try:
        if os.path.commonpath([str(web_root), str(candidate)]) != str(web_root) or candidate == web_root:
            return None
    except ValueError:
        return None
    if not candidate.is_file() or candidate.suffix.lower() not in MIME:
        return None
    return candidate


class TallyHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128  # a browser asks for every file of the page at once; five waiting is the default

    def __init__(self, server_address, handler_cls, local_only=True, db_path=None, allow_ingest=True):
        self.local_only = local_only
        self.db_path = db_path
        self.allow_ingest = allow_ingest
        self.reading = None  # the thread that reads the logs after a start
        self.tied = False  # started by the Mac app, which shows how far the reading is
        super().__init__(server_address, handler_cls)

    def server_bind(self):
        # Not HTTPServer's: between bind and listen it looks up the name of this machine, which nothing here uses. On some
        # Macs that takes half a minute, and until then the port is taken and the app's window has no page to show.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


class Handler(BaseHTTPRequestHandler):
    server_version = "Tally/" + VERSION

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "SAMEORIGIN")  # contrib/film.mjs shows the page in a frame of its own
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        super().end_headers()

    def send_json(self, payload, status=200):
        body = compact(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_file(self, path):
        try:
            body = path.read_bytes()
        except OSError:
            self.send_error(404)
            return
        tag = tag_of(body)
        unchanged = self.headers.get("If-None-Match") == tag
        self.send_response(304 if unchanged else 200)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("ETag", tag)
        if unchanged:
            self.end_headers()
            return
        self.send_header("Content-Type", MIME.get(path.suffix.lower(), "application/octet-stream"))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def host_allowed(self):
        """Refuse foreign Host headers so a web page cannot reach this server via DNS rebinding."""
        if not getattr(self.server, "local_only", True):
            return True
        try:
            host = urlparse("//" + (self.headers.get("Host") or "")).hostname or ""
        except ValueError:
            return False
        return host.lower() in LOCAL_HOSTS

    def origin_allowed(self):
        """Reject cross-site browser POST requests to protect local config and price overrides."""
        if not getattr(self.server, "local_only", True):
            return True
        sec_fetch = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch and sec_fetch not in ("same-origin", "none"):
            return False
        origin = (self.headers.get("Origin") or "").strip()
        if origin:
            if origin.lower() == "null":
                return False
            try:
                parsed_origin = urlparse(origin)
                origin_host = (parsed_origin.hostname or "").lower()
                origin_port = parsed_origin.port
            except ValueError:
                return False
            if parsed_origin.scheme not in ("http", "https") or origin_host not in LOCAL_HOSTS:
                return False
            try:
                req_port = urlparse("//" + (self.headers.get("Host") or "")).port
            except ValueError:
                return False
            eff_origin_port = origin_port if origin_port is not None else (443 if parsed_origin.scheme == "https" else 80)
            eff_req_port = req_port if req_port is not None else 80
            if eff_origin_port != eff_req_port:
                return False
        return True

    def do_POST(self):
        if not self.host_allowed():
            self.send_error(403, "Forbidden host")
            return
        if not self.origin_allowed():
            self.send_error(403, "Forbidden origin")
            return
        parsed = urlparse(self.path)
        if parsed.path not in ("/api/config", "/api/prices"):
            self.send_json({"error": "not found"}, 404)
            return
        try:
            raw_len = self.headers.get("Content-Length") or "0"
            length = int(raw_len)
            if length < 0:
                raise ValueError("invalid Content-Length")
            if length > 1_048_576:
                self.send_json({"error": "payload too large"}, 413)
                return
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("JSON object required")
            if parsed.path == "/api/config":
                payload = save_config(body)
            else:
                payload = save_model_price(body)
        except (BrokenPipeError, ConnectionResetError):
            return
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400)
            return
        except Exception as exc:
            traceback.print_exc()
            self.send_json({"error": str(exc)}, 500)
            return
        try:
            self.send_json(payload)
        except (BrokenPipeError, ConnectionResetError):
            return

    def do_GET(self):
        if not self.host_allowed():
            self.send_error(403, "Forbidden host")
            return
        parsed = urlparse(self.path)
        if not parsed.path.startswith("/api/"):
            target = resolve_static(parsed.path)
            if target:
                self.send_file(target)
            else:
                self.send_error(404)
            return

        query = parse_qs(parsed.query)
        db_path = getattr(self.server, "db_path", None)
        allow_ingest = getattr(self.server, "allow_ingest", True)
        try:
            if parsed.path == "/api/health":
                payload = {"ok": True, "version": VERSION, "db": str(db_path or _cfg.DB_PATH)}
            elif parsed.path == "/api/config":
                payload = {**config_payload(), "demo": getattr(self.server, "demo", False)}
            elif parsed.path == "/api/tools":
                with closing(open_db(db_path=db_path)) as conn:
                    payload = known_tools(conn)
            elif parsed.path == "/api/progress" and getattr(self.server, "tied", False) and getattr(self.server, "local_only", False):
                reading = getattr(self.server, "reading", None)
                busy = bool(reading and reading.is_alive())  # asked first: what is counted afterwards is all of it then
                with closing(open_db(db_path=db_path)) as conn:
                    first = is_first(conn)  # after that the pages have the numbers, and nothing has to be added up here
                    payload = {"reading": busy, "first": first, **(build_progress(conn) if first else {"calls": 0, "tools": []})}
                    if first and busy and not payload["calls"]:  # then the app says what is being done
                        payload["tool"] = reading_now()
            elif parsed.path in ("/api/overview", "/api/glance", "/api/calls", "/api/names", "/api/session"):
                reading = getattr(self.server, "reading", None)
                if allow_ingest and not (reading and reading.is_alive()):  # what is kept is shown meanwhile
                    ensure_fresh(
                        # Another page can send a browser here too: it must not set this machine to work.
                        force=parsed.path == "/api/overview" and arg(query, "force", "0") == "1" and self.origin_allowed(),
                        db_path=db_path,
                    )
                conn = open_db(db_path=db_path)
                try:
                    if parsed.path in ("/api/overview", "/api/glance"):
                        payload = build_overview(conn, query) if parsed.path == "/api/overview" else build_glance(conn)
                        if parsed.path == "/api/overview":
                            payload["refresh"] = refresh_payload()  # a page that stays open hears of another choice
                        if getattr(self.server, "demo", False):
                            payload["limits"] = demo.limits()
                        elif allow_ingest:
                            payload["limits"] = plans.read(conn)
                    elif parsed.path == "/api/calls":
                        payload = build_calls(conn, query)
                    elif parsed.path == "/api/names":
                        payload = build_names(conn, query)
                    else:
                        payload = build_session(conn, query)
                finally:
                    conn.close()
            else:
                self.send_json({"error": "not found"}, 404)
                return
            self.send_json(payload)
        except (BrokenPipeError, ConnectionResetError):
            return
        except ValueError as exc:
            self.send_json({"error": str(exc)}, 400)
        except LookupError as exc:
            self.send_json({"error": str(exc)}, 404)
        except Exception as exc:
            traceback.print_exc()
            self.send_json({"error": str(exc)}, 500)


def make_server(host="127.0.0.1", port=8787, db_path=None, allow_ingest=True):
    return TallyHTTPServer(
        (host, port),
        Handler,
        local_only=host in LOCAL_HOSTS,
        db_path=db_path,
        allow_ingest=allow_ingest,
    )


def is_first(conn):
    """Whether the logs have never been read to their end, also when somebody ended the app on the way."""
    return meta_get(conn, "first_read") == "begun"


def stop_with_parent():
    """End when standard input closes: however the program that started this one ends, this one does not stay behind."""
    def wait():
        while os.read(sys.stdin.fileno(), 1024):
            pass
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=wait, daemon=True).start()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Tally local token usage server")
    parser.add_argument("--port", type=int, default=int(os.environ.get("TALLY_PORT", "8787")))
    parser.add_argument("--host", default=os.environ.get("TALLY_HOST", "127.0.0.1"))
    parser.add_argument("--no-ingest", action="store_true")
    parser.add_argument("--data-dir", default=None, help="Directory for tally.db and local config/price overrides")
    parser.add_argument("--db", default=None, help="Optional custom SQLite cache path")
    parser.add_argument("--demo", action="store_true", help="Serve an isolated synthetic demo dataset (no local logs read)")
    parser.add_argument("--tied", action="store_true", help="Stop when standard input closes (used by the Mac app)")
    args = parser.parse_args(argv)
    if args.tied:
        stop_with_parent()

    demo_ctx = None
    db_target = args.db
    allow_ingest = not args.no_ingest

    def read_logs():
        started = time.time()
        ensure_fresh(force=True, db_path=db_target)
        print("Tally ingest finished in %.1fs" % (time.time() - started), flush=True)

    def read_first():
        try:
            read_logs()
            with closing(open_db(db_path=db_target)) as conn:
                meta_set(conn, "first_read", "done")
                conn.commit()
        except BaseException:  # there is nothing to show without it: the app hears that this has ended, and says so
            traceback.print_exc()
            os._exit(1)

    behind = first = False  # whether the logs are still to be read once the page is there, and never were before
    try:
        if args.demo:
            signal.signal(signal.SIGTERM, lambda *_: (demo_ctx and demo_ctx.cleanup(), os._exit(0)))
            demo_ctx = tempfile.TemporaryDirectory(prefix="tally_demo_")
            set_data_dir(demo_ctx.name)
            db_target = str(Path(demo_ctx.name) / "tally.db")
            allow_ingest = False
            stats = demo.populate_demo_db(db_target)
            print(
                "Tally demo dataset ready (%d events, %d sessions)"
                % (stats["events"], stats["sessions"]),
                flush=True,
            )
        else:
            if args.data_dir:
                set_data_dir(args.data_dir)
            init_db(db_path=db_target)
            if allow_ingest:
                # A page with what was read before is worth more than none. Only the first time there is nothing to show.
                with closing(open_db(db_path=db_target)) as conn:
                    behind = conn.execute("SELECT 1 FROM events LIMIT 1").fetchone() is not None
                    if args.tied:  # the app shows how far it is, and an end on the way is no end: the next start goes on from there
                        if not behind:
                            meta_set(conn, "first_read", "begun")
                            conn.commit()
                        first = is_first(conn)
                if not behind and not first:
                    read_logs()

        set_allow_ingest(allow_ingest)
        server = make_server(
            host=args.host,
            port=args.port,
            db_path=db_target,
            allow_ingest=allow_ingest,
        )
        server.demo, server.tied = args.demo, args.tied
        if behind or first:
            server.reading = threading.Thread(target=read_first if first else read_logs, daemon=True)
            server.reading.start()
        print("Tally %s listening on http://%s:%d" % (VERSION, args.host, args.port), flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
    finally:
        if demo_ctx is not None:
            demo_ctx.cleanup()
