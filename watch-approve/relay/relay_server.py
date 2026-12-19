#!/usr/bin/env python3
"""Watch Approve relay server.

Standard-library-only HTTP server that holds Claude Code permission requests
until the watch app approves or denies them.

Endpoints (JSON):
  POST /requests                    -> 201 {"id": "..."}
  GET  /requests/pending            -> 200 {"requests": [...]}
  POST /requests/<id>/decision      -> 200 {"ok": true}
  GET  /requests/<id>               -> 200 {"id": "...", "status": "..."}
  GET  /health                      -> 200 {"ok": true}   (no token required)

Every endpoint except GET /health and CORS OPTIONS preflight requires the
X-Token header to match "token" in config.json.
"""

import hmac
import json
import os
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(PROJECT_ROOT, "config.json")

MAX_BODY_BYTES = 64 * 1024
PENDING_TTL_SECONDS = 120
RETAIN_SECONDS = 10 * 60
SWEEP_INTERVAL_SECONDS = 1.0
VALID_DECISIONS = ("allow", "deny")
PLACEHOLDER_TOKEN = "CHANGE-ME-long-random-string"


def log_stderr(message):
    """Write a diagnostic line to stderr only."""
    print("watch_relay: %s" % message, file=sys.stderr, flush=True)


def load_config(path=CONFIG_PATH):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            config = json.load(handle)
    except (OSError, ValueError) as exc:
        raise ValueError("cannot read %s: %s" % (path, exc))

    if not isinstance(config, dict):
        raise ValueError("%s must contain a JSON object" % path)

    token = config.get("token")
    if not isinstance(token, str) or not token:
        raise ValueError("%s: 'token' must be a non-empty string" % path)

    host = config.get("bind_host", "0.0.0.0")
    if not isinstance(host, str) or not host:
        raise ValueError("%s: 'bind_host' must be a non-empty string" % path)

    port = config.get("bind_port", 8787)
    if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
        raise ValueError("%s: 'bind_port' must be an integer from 1 to 65535" % path)

    return {
        "relay_url": config.get("relay_url", "http://127.0.0.1:8787"),
        "token": token,
        "hook_wait_seconds": config.get("hook_wait_seconds", 75),
        "bind_host": host,
        "bind_port": port,
    }


class RequestStore:
    """Thread-safe in-memory request store."""

    def __init__(self, ttl=PENDING_TTL_SECONDS, retain=RETAIN_SECONDS, clock=time.time):
        self._lock = threading.Lock()
        self._requests = {}
        self._ttl = ttl
        self._retain = retain
        self._clock = clock
        self._next_seq = 1

    def _purge_locked(self, now):
        # Expire pending requests that have waited too long.
        for item in self._requests.values():
            if item["status"] == "pending" and (now - item["created_at"]) > self._ttl:
                item["status"] = "expired"

        # Delete everything (decided or not) older than the retention window.
        stale_ids = [
            request_id
            for request_id, item in self._requests.items()
            if (now - item["created_at"]) > self._retain
        ]
        for request_id in stale_ids:
            del self._requests[request_id]

    def sweep(self):
        now = self._clock()
        with self._lock:
            self._purge_locked(now)

    def create(self, tool_name, summary, cwd, session_id):
        now = self._clock()
        request_id = str(uuid.uuid4())
        with self._lock:
            self._purge_locked(now)
            self._requests[request_id] = {
                "id": request_id,
                "tool_name": tool_name,
                "summary": summary,
                "cwd": cwd,
                "session_id": session_id,
                "status": "pending",
                "created_at": now,
                "_seq": self._next_seq,
            }
            self._next_seq += 1
        return request_id

    def pending(self):
        now = self._clock()
        with self._lock:
            self._purge_locked(now)
            items = [
                item
                for item in self._requests.values()
                if item["status"] == "pending"
                and (now - item["created_at"]) < self._ttl
            ]
            items.sort(key=lambda item: (item["created_at"], item["_seq"]))
            return [
                {
                    "id": item["id"],
                    "tool_name": item["tool_name"],
                    "summary": item["summary"],
                    "cwd": item["cwd"],
                    "created_at": item["created_at"],
                }
                for item in items
            ]

    def status(self, request_id):
        now = self._clock()
        with self._lock:
            self._purge_locked(now)
            item = self._requests.get(request_id)
            if item is None:
                return None
            return {"id": item["id"], "status": item["status"]}

    def decide(self, request_id, decision):
        if decision not in VALID_DECISIONS:
            return "invalid"
        now = self._clock()
        with self._lock:
            self._purge_locked(now)
            item = self._requests.get(request_id)
            if item is None:
                return "not_found"
            if item["status"] != "pending":
                return "conflict"
            item["status"] = decision
            item["decided_at"] = now
            return "ok"


class RelayHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, server_address, handler_class, store, token):
        ThreadingHTTPServer.__init__(self, server_address, handler_class)
        self.store = store
        self.auth_token = token


class RelayHandler(BaseHTTPRequestHandler):
    server_version = "WatchApproveRelay/1.0"
    protocol_version = "HTTP/1.1"
    timeout = 20

    # ---------------------------------------------------------------- logging

    def log_message(self, fmt, *args):
        # Silence BaseHTTPRequestHandler's default stderr access log. We emit
        # exactly one request line to stdout from _log_request().
        return

    def _log_request(self, method, status):
        timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            path = urlsplit(self.path).path or "/"
        except Exception:
            path = "/"
        # Intentionally never logs headers, query strings, bodies, or tokens.
        print("%s %s %s %d" % (timestamp, method, path, status), flush=True)

    # --------------------------------------------------------------- responses

    def _write_response(self, status, payload=None, empty=False):
        if empty:
            body = b""
        else:
            if payload is None:
                payload = {}
            body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

        self.send_response(status)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        if self.headers.get("Access-Control-Request-Private-Network", "").lower() == "true":
            # Lets newer desktop browsers test the watch UI from file:// or a
            # localhost page. Harmless for the Tizen browser, which ignores it.
            self.send_header("Access-Control-Allow-Private-Network", "true")

        if status != 204:
            if not empty:
                self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()

        if not empty and self.command != "HEAD" and body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
        return status

    def _json(self, status, payload):
        return self._write_response(status, payload=payload)

    def _empty(self, status):
        return self._write_response(status, empty=True)

    # ------------------------------------------------------------ entry points

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_OPTIONS(self):
        self._dispatch("OPTIONS")

    def do_HEAD(self):
        self._dispatch("HEAD")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def _dispatch(self, method):
        status = 500
        try:
            status = self._route(method)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception as exc:
            log_stderr("internal error handling %s %s: %r" % (method, self.path, exc))
            try:
                status = self._json(500, {"error": "internal server error"})
            except Exception:
                self.close_connection = True
                status = 500
        finally:
            self._log_request(method, status)

    def _token_valid(self):
        supplied = self.headers.get("X-Token")
        if supplied is None:
            return False
        try:
            return hmac.compare_digest(
                supplied.encode("utf-8"), self.server.auth_token.encode("utf-8")
            )
        except Exception:
            return False

    def _route(self, method):
        try:
            path = urlsplit(self.path).path
        except Exception:
            return self._json(400, {"error": "bad request path"})

        # CORS preflight never requires a token.
        if method == "OPTIONS":
            return self._empty(204)

        # Liveness check is the only GET that never requires a token.
        if method == "GET" and path == "/health":
            return self._json(200, {"ok": True})

        # Every other request must present the shared token.
        if not self._token_valid():
            return self._json(401, {"error": "unauthorized"})

        if method == "POST" and path == "/requests":
            return self._create_request()
        if method == "GET" and path == "/requests/pending":
            return self._json(200, {"requests": self.server.store.pending()})
        if method == "GET" and path.startswith("/requests/"):
            parts = path.split("/")
            if len(parts) == 3 and parts[2]:
                result = self.server.store.status(parts[2])
                if result is None:
                    return self._json(404, {"error": "request not found"})
                return self._json(200, result)
            return self._json(404, {"error": "not found"})
        if method == "POST" and path.startswith("/requests/"):
            parts = path.split("/")
            if len(parts) == 4 and parts[2] and parts[3] == "decision":
                return self._decide_request(parts[2])
            return self._json(404, {"error": "not found"})

        return self._json(404, {"error": "not found"})

    # ------------------------------------------------------------------ bodies

    def _read_json_body(self):
        """Return (status, data_or_error). status is None on success."""
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            self.close_connection = True
            return 411, "content length required"
        try:
            length = int(raw_length)
        except (TypeError, ValueError):
            self.close_connection = True
            return 400, "invalid content length"
        if length < 0:
            self.close_connection = True
            return 400, "invalid content length"
        if length > MAX_BODY_BYTES:
            # Do not read an oversized body; close the connection instead.
            self.close_connection = True
            return 413, "request body too large"
        if length == 0:
            return 400, "request body required"

        try:
            raw = self.rfile.read(length)
        except Exception:
            self.close_connection = True
            return 400, "could not read request body"
        if len(raw) != length:
            self.close_connection = True
            return 400, "incomplete request body"

        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return 400, "invalid JSON body"
        if not isinstance(data, dict):
            return 400, "JSON body must be an object"
        return None, data

    def _create_request(self):
        status, data = self._read_json_body()
        if status is not None:
            return self._json(status, {"error": data})

        for field in ("tool_name", "summary", "cwd", "session_id"):
            if field not in data or not isinstance(data[field], str):
                return self._json(400, {"error": "field '%s' must be a string" % field})
        if not data["tool_name"].strip():
            return self._json(400, {"error": "field 'tool_name' must not be empty"})

        request_id = self.server.store.create(
            tool_name=data["tool_name"],
            summary=data["summary"],
            cwd=data["cwd"],
            session_id=data["session_id"],
        )
        return self._json(201, {"id": request_id})

    def _decide_request(self, request_id):
        status, data = self._read_json_body()
        if status is not None:
            return self._json(status, {"error": data})

        decision = data.get("decision")
        if decision not in VALID_DECISIONS:
            return self._json(400, {"error": "decision must be 'allow' or 'deny'"})

        result = self.server.store.decide(request_id, decision)
        if result == "not_found":
            return self._json(404, {"error": "request not found"})
        if result == "conflict":
            return self._json(409, {"error": "request already decided or expired"})
        if result != "ok":
            return self._json(400, {"error": "invalid decision"})
        return self._json(200, {"ok": True})


def reaper_loop(store, stop_event):
    while not stop_event.wait(SWEEP_INTERVAL_SECONDS):
        try:
            store.sweep()
        except Exception as exc:
            log_stderr("expiry sweep failed: %r" % (exc,))


def main():
    try:
        config = load_config(CONFIG_PATH)
    except ValueError as exc:
        log_stderr(str(exc))
        return 1

    token = config["token"]
    if token == PLACEHOLDER_TOKEN:
        log_stderr(
            "WARNING: config.json still uses the placeholder token. "
            "Change it and watch/js/config.js before using the relay."
        )

    store = RequestStore()
    try:
        server = RelayHTTPServer(
            (config["bind_host"], config["bind_port"]), RelayHandler, store, token
        )
    except OSError as exc:
        log_stderr(
            "cannot bind %s:%s (%s)"
            % (config["bind_host"], config["bind_port"], exc)
        )
        return 1

    stop_event = threading.Event()
    reaper = threading.Thread(
        target=reaper_loop,
        args=(store, stop_event),
        name="relay-reaper",
        daemon=True,
    )
    reaper.start()

    log_stderr(
        "listening on http://%s:%d (requests are logged to stdout)"
        % (config["bind_host"], config["bind_port"])
    )
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        log_stderr("shutting down")
    finally:
        stop_event.set()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
