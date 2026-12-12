#!/usr/bin/env python3
"""printgui relay: the mailbox that lets printgui friends send receipts to each other.

Printers sit at home behind routers, so they cannot reach each other. Every printgui
connects out to its relay and long-polls its own mailbox. Senders drop sealed envelopes
into the recipient's mailbox on the recipient's relay.

What the relay knows: mailbox addresses (public keys), envelope sizes and times.
What it does not know: the content (end-to-end encrypted), names, or who is friends
with whom. There are no accounts: an address is an Ed25519 public key, and every request
is signed with the matching private key.

  GET  /                               the phone page (static/): send to printgui friends from a phone
  GET  /v1/health                      no auth
  POST /v1/send   {to, id, data}       signed by the sender; data is an opaque envelope
  GET  /v1/inbox?wait=25               signed by the mailbox owner; long-poll, up to 20 envelopes
  POST /v1/ack    {ids: [...]}         signed by the mailbox owner; deletes delivered envelopes

Signature: Ed25519 over "METHOD\\nPATH?QUERY\\nUNIX_TIME\\nSHA256_HEX(BODY)" in the headers
X-PG-Key (address), X-PG-Time, X-PG-Sig (base64url). Time must be within 5 minutes.
Run behind a TLS reverse proxy (Caddy) at the root of its own host name. The API answers any
origin (CORS): requests carry signatures, not cookies, so a page on one relay can talk to another.
"""
import base64
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

VERSION = "1.2.0"


def env(name, default, cast=str):
    return cast(os.environ.get(name, default))


LISTEN_ADDR = env("RELAY_LISTEN_ADDR", "127.0.0.1")
LISTEN_PORT = env("RELAY_PORT", 8078, int)
DB_PATH = env("RELAY_DB", os.path.join(os.environ.get("STATE_DIRECTORY") or ".", "relay.sqlite3"))
MAX_ENVELOPE = env("RELAY_MAX_ENVELOPE_KB", 2048, int) * 1024
MAX_MAILBOX = env("RELAY_MAX_MAILBOX_MB", 50, int) * 1024 * 1024
MAX_MAILBOX_COUNT = env("RELAY_MAX_MAILBOX_COUNT", 300, int)
SENDS_PER_HOUR = env("RELAY_SENDS_PER_HOUR", 120, int)
TTL_DAYS = env("RELAY_TTL_DAYS", 14, int)
CLOCK_SKEW = 300

STATIC_DIR = env("RELAY_STATIC", os.path.join(os.path.dirname(os.path.abspath(__file__)), "static"))
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".webmanifest": "application/manifest+json", ".svg": "image/svg+xml", ".png": "image/png", ".woff2": "font/woff2"}
PAGE_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' blob: data:; "
            "connect-src 'self' https:; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "X-PG-Key, X-PG-Time, X-PG-Sig, Content-Type", "Access-Control-Max-Age": "86400"}

ADDRESS = re.compile(r"^[a-z2-7]{52}$")
MSG_ID = re.compile(r"^[0-9a-f]{8,64}$")


def unb64u(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def pub_of(address):
    return base64.b32decode(address.upper() + "====")


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS envelopes (
            to_addr TEXT NOT NULL, id TEXT NOT NULL, from_addr TEXT NOT NULL,
            ts INTEGER NOT NULL, data TEXT NOT NULL, PRIMARY KEY (to_addr, id))""")
        self.lock = threading.Lock()
        self.arrived = threading.Condition(self.lock)

    def put(self, to, mid, sender, data):
        with self.lock:
            n, size = self.db.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(data)), 0) FROM envelopes WHERE to_addr=?",
                                      (to,)).fetchone()
            if n >= MAX_MAILBOX_COUNT or size + len(data) > MAX_MAILBOX:
                return False
            self.db.execute("INSERT OR IGNORE INTO envelopes VALUES (?,?,?,?,?)", (to, mid, sender, int(time.time()), data))
            self.arrived.notify_all()
            return True

    def take(self, to, wait):
        end = time.time() + wait
        with self.lock:
            while True:
                rows = self.db.execute("SELECT id, from_addr, ts, data FROM envelopes WHERE to_addr=? ORDER BY ts LIMIT 20",
                                       (to,)).fetchall()
                left = end - time.time()
                if rows or left <= 0:
                    return [{"id": r[0], "from": r[1], "ts": r[2], "data": r[3]} for r in rows]
                self.arrived.wait(min(left, 5))

    def ack(self, to, ids):
        with self.lock:
            self.db.executemany("DELETE FROM envelopes WHERE to_addr=? AND id=?", [(to, i) for i in ids])

    def expire(self):
        with self.lock:
            self.db.execute("DELETE FROM envelopes WHERE ts < ?", (int(time.time()) - TTL_DAYS * 86400,))


def load_static(folder):
    """The phone page, read once at start: {url path: (bytes, content type, etag)}."""
    files = {}
    if os.path.isdir(folder):
        for name in sorted(os.listdir(folder)):
            ext = os.path.splitext(name)[1]
            path = os.path.join(folder, name)
            if ext in TYPES and os.path.isfile(path) and re.match(r"^[A-Za-z0-9._-]+$", name):
                with open(path, "rb") as f:
                    data = f.read()
                files["/" + name] = (data, TYPES[ext], '"' + hashlib.sha256(data).hexdigest()[:16] + '"')
    if "/index.html" in files:
        files["/"] = files["/index.html"]
    return files


STORE = None
STATIC = {}
SEEN = {}            # signature -> time, against replays
SENDS = {}           # sender -> deque of send times
GUARD = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    server_version = f"printgui-relay/{VERSION}"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def reply(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in CORS.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def static(self, path):
        data, ctype, etag = STATIC[path]
        same = self.headers.get("If-None-Match") == etag
        self.send_response(304 if same else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", PAGE_CSP)
        self.send_header("Content-Length", "0" if same else str(len(data)))
        self.end_headers()
        if not same:
            self.wfile.write(data)

    def do_OPTIONS(self):
        self.send_response(204)
        for k, v in CORS.items():
            self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def fail(self, code, msg):
        self.close_connection = True
        self.reply(code, {"ok": False, "error": msg})

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_ENVELOPE + 4096:
            raise ValueError("envelope too large")
        return self.rfile.read(n) if n else b""

    def signer(self, body):
        """Return the verified address that signed this request, or None."""
        addr, ts, sig = (self.headers.get(h, "") for h in ("X-PG-Key", "X-PG-Time", "X-PG-Sig"))
        if not ADDRESS.match(addr) or not ts.isdigit() or abs(time.time() - int(ts)) > CLOCK_SKEW:
            return None
        msg = f"{self.command}\n{self.path}\n{ts}\n{hashlib.sha256(body).hexdigest()}".encode()
        try:
            Ed25519PublicKey.from_public_bytes(pub_of(addr)).verify(unb64u(sig), msg)
        except (InvalidSignature, ValueError):
            return None
        with GUARD:
            now = time.time()
            if sig in SEEN:
                return None
            SEEN[sig] = now
            if len(SEEN) > 50000:
                for k in [k for k, t in SEEN.items() if now - t > 2 * CLOCK_SKEW]:
                    del SEEN[k]
        return addr

    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/v1/health":
            return self.reply(200, {"ok": True, "service": "printgui-relay", "version": VERSION})
        if u.path in STATIC:
            return self.static(u.path)
        if u.path != "/v1/inbox":
            return self.fail(404, "not found")
        me = self.signer(b"")
        if not me:
            return self.fail(401, "bad or missing signature")
        try:
            wait = max(0, min(55, int(parse_qs(u.query).get("wait", ["0"])[0])))
        except ValueError:
            wait = 0
        self.reply(200, {"ok": True, "messages": STORE.take(me, wait)})

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            body = self.body()
        except ValueError as e:
            return self.fail(413, str(e))
        me = self.signer(body)
        if not me:
            return self.fail(401, "bad or missing signature")
        try:
            req = json.loads(body or b"{}")
        except ValueError:
            return self.fail(400, "invalid JSON")
        if path == "/v1/ack":
            ids = [i for i in req.get("ids", []) if isinstance(i, str) and MSG_ID.match(i)][:100]
            STORE.ack(me, ids)
            return self.reply(200, {"ok": True})
        if path != "/v1/send":
            return self.fail(404, "not found")
        to, mid, data = req.get("to", ""), req.get("id", ""), req.get("data", "")
        if not ADDRESS.match(to) or not MSG_ID.match(mid) or not isinstance(data, str) or not data:
            return self.fail(400, "need to (address), id (hex) and data (string)")
        if len(data) > MAX_ENVELOPE:
            return self.fail(413, f"envelope larger than {MAX_ENVELOPE >> 10} KB")
        with GUARD:
            q = SENDS.setdefault(me, deque())
            now = time.time()
            while q and now - q[0] > 3600:
                q.popleft()
            if len(q) >= SENDS_PER_HOUR:
                return self.fail(429, f"more than {SENDS_PER_HOUR} messages per hour from this sender")
            q.append(now)
        if not STORE.put(to, mid, me, data):
            return self.fail(507, "the recipient's mailbox is full")
        self.reply(202, {"ok": True})


def janitor():
    while True:
        time.sleep(600)
        STORE.expire()


def main():
    global STORE, STATIC
    STORE = Store(DB_PATH)
    STATIC = load_static(STATIC_DIR)
    STORE.expire()
    threading.Thread(target=janitor, daemon=True).start()
    srv = ThreadingHTTPServer((LISTEN_ADDR, LISTEN_PORT), Handler)
    srv.daemon_threads = True
    print(f"printgui-relay {VERSION} on http://{LISTEN_ADDR}:{LISTEN_PORT}/ (db {DB_PATH}, "
          f"{'phone page' if '/' in STATIC else 'no phone page'})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
