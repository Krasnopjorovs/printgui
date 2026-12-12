"""printgui friends: send a receipt to a friend's printer, end-to-end encrypted, through a relay.

Identity. Every printgui has two keys, made on first start and kept in friends.json:
  - Ed25519: its address (base32 of the public key) and the key that signs everything;
  - X25519: the key that envelopes are encrypted to.

Relay. A small mailbox server (relay/relay.py). Each printgui long-polls its own mailbox on its
own relay; a sender posts to the recipient's relay. The relay sees only sealed envelopes.

Envelope. Ephemeral X25519 + the recipient's X25519 key -> HKDF-SHA256 -> ChaCha20-Poly1305.
The sender signs the whole envelope with its Ed25519 key, so the recipient knows who sent it.

Pairing (both sides agree). A creates an invitation code: relay, address, encryption key, name
and a one-time secret, valid 7 days. B pastes the code: B adds A and sends A a sealed "hello"
carrying the secret. A accepts a hello only for a valid, unused invitation, adds B and answers
"welcome". Anything from an address that is not a friend is dropped without a trace.
The invitation also comes as a link to A's relay (https://relay/#pg1:...): opened on a phone it
starts the relay's phone page, which joins as a friend without a printer ("device": "phone").

Receiving. A message from a friend prints at once with a small header (who, when), unless it
is quiet time (held until the quiet hours end), the friend's paper for the last 24 h is used
up, or the message is longer than the limit (held until you print it by hand).
"""
import base64
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from urllib.parse import unquote, urlparse

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

PROTO = "printgui/1"
INVITE_PREFIX = "pg1:"
MAX_PNG = 1_200_000
KEEP_MESSAGES = 300


class FriendError(Exception):
    """A problem the user can act on; the message says what to do. status: HTTP code to answer with."""

    def __init__(self, msg, status=400):
        super().__init__(msg)
        self.status = status


def b64u(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def unb64u(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def raw_public(key):
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def raw_private(key):
    return key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                             serialization.NoEncryption())


def address_of(pub):
    return base64.b32encode(pub).decode().lower().rstrip("=")


def pub_of(address):
    b = base64.b32decode(address.upper() + "=" * (-len(address) % 8))
    if len(b) != 32:
        raise ValueError("bad address")
    return b


def sha256hex(b):
    return hashlib.sha256(b).hexdigest()


def quiet_now(spec, now=None):
    """spec "22-7": quiet from 22:00 to 07:00 local time. Empty: never quiet."""
    if not spec:
        return False
    try:
        start, end = (int(x) % 24 for x in spec.split("-"))
    except ValueError:
        return False
    h = time.localtime(now).tm_hour
    return start <= h < end if start < end else (h >= start or h < end)


class Friends:
    def __init__(self, state_dir, relay, default_name, printer, *, quiet="", mm_per_day=1000, max_mm=600,
                 print_connect=True, poll_wait=25, version="", log=print):
        self.dir, self.relay, self.p, self.log = state_dir, relay.rstrip("/"), printer, log
        self.default_name, self.quiet, self.version = default_name, quiet, version
        self.mm_per_day, self.max_mm, self.print_connect, self.poll_wait = mm_per_day, max_mm, print_connect, poll_wait
        self.msg_dir = os.path.join(state_dir, "messages")
        os.makedirs(self.msg_dir, exist_ok=True)
        self.path = os.path.join(state_dir, "friends.json")
        self.lock = threading.RLock()
        self.data = self._load()
        ident = self.data.setdefault("identity", {})
        if "ed" not in ident:
            ident["ed"] = b64u(raw_private(Ed25519PrivateKey.generate()))
            ident["x"] = b64u(raw_private(X25519PrivateKey.generate()))
            self._save()
        self.ed = Ed25519PrivateKey.from_private_bytes(unb64u(ident["ed"]))
        self.x = X25519PrivateKey.from_private_bytes(unb64u(ident["x"]))
        self.address, self.box = address_of(raw_public(self.ed)), raw_public(self.x)
        self.relay_ok, self.relay_error = None, None

    # ------------------------------------------------------------ storage
    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        for k, v in (("friends", {}), ("invites", {}), ("messages", []), ("seen", [])):
            d.setdefault(k, v)
        return d

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    @property
    def name(self):
        return self.data.get("name") or self.default_name

    def set_name(self, name):
        name = " ".join(str(name).split())[:40]
        if not name:
            raise FriendError("the name cannot be empty")
        with self.lock:
            self.data["name"] = name
            self._save()
        return name

    # ------------------------------------------------------------ relay calls
    def _call(self, base, method, path, payload=None, timeout=20):
        body = json.dumps(payload, separators=(",", ":")).encode() if payload is not None else b""
        ts = str(int(time.time()))
        signed_path = urlparse(base).path.rstrip("/") + path
        sig = self.ed.sign(f"{method}\n{signed_path}\n{ts}\n{sha256hex(body)}".encode())
        req = urllib.request.Request(base.rstrip("/") + path, data=body if method == "POST" else None, method=method,
                                     headers={"X-PG-Key": self.address, "X-PG-Time": ts, "X-PG-Sig": b64u(sig),
                                              "Content-Type": "application/json",
                                              "User-Agent": f"printgui/{self.version}"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read()).get("error")
            except ValueError:
                msg = None
            raise FriendError(f"relay {base} answered {e.code}: {msg or e.reason}", 502)
        except (urllib.error.URLError, OSError) as e:
            raise FriendError(f"relay {base} is not reachable ({getattr(e, 'reason', e)})", 502)

    # ------------------------------------------------------------ envelopes
    @staticmethod
    def _signed_part(env):
        return "\n".join([PROTO] + [env[k] for k in ("from", "to", "id", "box", "eph", "nonce", "ct")]).encode()

    @staticmethod
    def _key(shared, eph, box_to, mid):
        return HKDF(hashes.SHA256(), 32, salt=eph + box_to, info=f"{PROTO} {mid}".encode()).derive(shared)

    def _seal(self, to, to_box, mid, payload):
        eph = X25519PrivateKey.generate()
        eph_pub = raw_public(eph)
        key = self._key(eph.exchange(X25519PublicKey.from_public_bytes(to_box)), eph_pub, to_box, mid)
        nonce = os.urandom(12)
        aad = f"{self.address}|{to}|{mid}".encode()
        ct = ChaCha20Poly1305(key).encrypt(nonce, json.dumps(payload, ensure_ascii=False).encode(), aad)
        env = {"v": 1, "from": self.address, "to": to, "id": mid, "box": b64u(self.box), "eph": b64u(eph_pub),
               "nonce": b64u(nonce), "ct": b64u(ct)}
        env["sig"] = b64u(self.ed.sign(self._signed_part(env)))
        return env

    def _open(self, env):
        if env.get("v") != 1 or env.get("to") != self.address:
            raise ValueError("not for me")
        Ed25519PublicKey.from_public_bytes(pub_of(env["from"])).verify(unb64u(env["sig"]), self._signed_part(env))
        eph = unb64u(env["eph"])
        key = self._key(self.x.exchange(X25519PublicKey.from_public_bytes(eph)), eph, self.box, env["id"])
        aad = f"{env['from']}|{env['to']}|{env['id']}".encode()
        return json.loads(ChaCha20Poly1305(key).decrypt(unb64u(env["nonce"]), unb64u(env["ct"]), aad))

    def _post(self, to, to_box, relay, payload):
        mid = uuid.uuid4().hex
        env = self._seal(to, to_box, mid, payload)
        self._call(relay, "POST", "/v1/send", {"to": to, "id": mid, "data": json.dumps(env, separators=(",", ":"))})
        return mid

    # ------------------------------------------------------------ friends and invitations
    def public_friend(self, addr, f):
        return {"id": addr, "name": f["name"], "since": f["since"], "confirmed": f.get("confirmed", False),
                "relay": f["relay"], "last": f.get("last"), "device": f.get("device", "printer")}

    def friends(self):
        with self.lock:
            return [self.public_friend(a, f) for a, f in sorted(self.data["friends"].items(), key=lambda x: x[1]["name"].lower())]

    def summary(self):
        with self.lock:
            held = sum(1 for m in self.data["messages"] if m["dir"] == "in" and m["status"].startswith("held"))
            return {"enabled": True, "name": self.name, "address": self.address, "relay": self.relay,
                    "relay_ok": self.relay_ok, "relay_error": self.relay_error,
                    "friends": len(self.data["friends"]), "held": held, "quiet": self.quiet,
                    "mm_per_day": self.mm_per_day, "max_mm": self.max_mm}

    def resolve(self, who):
        """A friend by address or by name (case-insensitive, must be unique)."""
        with self.lock:
            fr = self.data["friends"]
            if who in fr:
                return who
            hits = [a for a, f in fr.items() if f["name"].lower() == str(who).strip().lower()]
        if len(hits) == 1:
            return hits[0]
        raise FriendError(f"no friend called {who!r}" if not hits else f"more than one friend is called {who!r}; use the id",
                          404 if not hits else 400)

    def create_invite(self, days=7):
        secret = os.urandom(16)
        expires = int(time.time() + days * 86400)
        with self.lock:
            now = time.time()
            self.data["invites"] = {h: i for h, i in self.data["invites"].items() if i["expires"] > now and not i.get("used")}
            self.data["invites"][sha256hex(secret)] = {"expires": expires, "created": int(now)}
            self._save()
        body = {"r": self.relay, "a": self.address, "b": b64u(self.box), "n": self.name, "s": b64u(secret), "e": expires}
        code = INVITE_PREFIX + b64u(json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode())
        return {"code": code, "link": f"{self.relay}/#{code}", "expires": expires}

    @staticmethod
    def parse_invite(code):
        code = unquote("".join(str(code).split()))
        at = code.find(INVITE_PREFIX)
        if at < 0:
            raise FriendError("this is not a printgui invitation (the code starts with pg1:)")
        code = code[at:]
        try:
            inv = json.loads(unb64u(code[len(INVITE_PREFIX):]))
            pub_of(inv["a"])
            assert len(unb64u(inv["b"])) == 32 and len(unb64u(inv["s"])) == 16
            assert inv["r"].startswith(("http://", "https://")) and isinstance(inv["n"], str)
            int(inv["e"])
        except Exception:  # noqa: BLE001 - any damage means the code was cut or changed
            raise FriendError("the invitation code is damaged; copy it again, in full")
        return inv

    def accept_invite(self, code):
        inv = self.parse_invite(code)
        if inv["a"] == self.address:
            raise FriendError("this is your own invitation: send it to a friend")
        if inv["e"] < time.time():
            raise FriendError("this invitation has expired: ask your friend for a new one")
        name = " ".join(inv["n"].split())[:40] or "friend"
        self._post(inv["a"], unb64u(inv["b"]), inv["r"],
                   {"type": "hello", "invite": inv["s"], "name": self.name, "relay": self.relay, "device": "printer",
                    "sent": int(time.time())})
        with self.lock:
            f = {"name": name, "box": inv["b"], "relay": inv["r"], "since": int(time.time()), "confirmed": False}
            self.data["friends"][inv["a"]] = f
            self._save()
        self.log(f"friends: asked {name} to connect")
        return self.public_friend(inv["a"], f)

    def remove(self, who):
        addr = self.resolve(who)
        with self.lock:
            f = self.data["friends"].pop(addr)
            self._save()
        try:
            self._post(addr, unb64u(f["box"]), f["relay"], {"type": "bye", "sent": int(time.time())})
        except FriendError:
            pass
        return {"id": addr, "name": f["name"]}

    # ------------------------------------------------------------ messages
    def messages(self, limit=50):
        with self.lock:
            return [dict(m) for m in reversed(self.data["messages"][-limit:])]

    def message_png(self, mid):
        if not all(c in "0123456789abcdef" for c in mid):
            return None
        p = os.path.join(self.msg_dir, mid + ".png")
        return open(p, "rb").read() if os.path.isfile(p) else None

    def _record(self, rec, png=None):
        with self.lock:
            if png is not None:
                with open(os.path.join(self.msg_dir, rec["id"] + ".png"), "wb") as f:
                    f.write(png)
            self.data["messages"].append(rec)
            for old in self.data["messages"][:-KEEP_MESSAGES]:
                try:
                    os.remove(os.path.join(self.msg_dir, old["id"] + ".png"))
                except OSError:
                    pass
            self.data["messages"] = self.data["messages"][-KEEP_MESSAGES:]
            self._save()

    def _update(self, mid, **kw):
        with self.lock:
            for m in self.data["messages"]:
                if m["id"] == mid:
                    m.update(kw)
                    self._save()
                    return m
        return None

    def send(self, who, bw):
        addr = self.resolve(who)
        with self.lock:
            f = dict(self.data["friends"][addr])
        png = self.p.png(bw)
        if len(png) > MAX_PNG:
            raise FriendError("this receipt is too big to send; make the photo smaller or shorter")
        mm = round(bw.height / self.p.dpm)
        now = int(time.time())
        mid = self._post(addr, unb64u(f["box"]), f["relay"],
                         {"type": "message", "name": self.name, "sent": now, "png": b64u(png), "mm": mm})
        rec = {"id": mid, "dir": "out", "friend": addr, "name": f["name"], "time": now, "mm": mm, "status": "sent"}
        self._record(rec, png)
        self.log(f"friends: sent {mm} mm to {f['name']}")
        return dict(rec)

    def print_message(self, mid):
        """Print a received message now (held ones, or again)."""
        with self.lock:
            rec = next((dict(m) for m in self.data["messages"] if m["id"] == mid and m["dir"] == "in"), None)
        png = self.message_png(mid) if rec else None
        if not png:
            raise FriendError("no such received message")
        return self._print(rec, self.p.bw_from_png(png))

    def _print(self, rec, bw):
        when = time.strftime("%d.%m.%Y %H:%M", time.localtime(rec.get("sent") or rec["time"]))
        job = self.p.print([self.p.card(f"✉ {rec['name']}", when), bw], f"friend {rec['name']}")
        status = "printed" if job.get("status") == "done" else "error"
        rec = self._update(rec["id"], status=status, job=job.get("id"), error=job.get("error"))
        if status == "printed":
            with self.lock:
                f = self.data["friends"].get(rec["friend"])
            if f:
                try:
                    self._post(rec["friend"], unb64u(f["box"]), f["relay"], {"type": "printed", "ref": rec["id"]})
                except FriendError:
                    pass
        return rec

    # ------------------------------------------------------------ the mailman
    def start(self):
        threading.Thread(target=self._run, name="friends-mailman", daemon=True).start()

    def _run(self):
        backoff, wait = 1, 0   # the first call returns at once, so the relay status is known right away
        while True:
            try:
                # the nonce keeps two polls in the same second from looking like a replayed request
                got = self._call(self.relay, "GET", f"/v1/inbox?wait={wait}&n={os.urandom(4).hex()}",
                                 timeout=wait + 20)
                wait = self.poll_wait
                self.relay_ok, self.relay_error, backoff = True, None, 1
                ids = []
                for m in got.get("messages", []):
                    try:
                        self._handle(m)
                    except Exception as e:  # noqa: BLE001 - one bad envelope must not stop the mailman
                        self.log(f"friends: dropped an envelope ({type(e).__name__}: {e})")
                    ids.append(m["id"])
                if ids:
                    self._call(self.relay, "POST", "/v1/ack", {"ids": ids})
                self._release_held()
            except Exception as e:  # noqa: BLE001
                self.relay_ok, self.relay_error = False, str(e)
                time.sleep(backoff)
                backoff = min(60, backoff * 2)

    def _seen(self, mid):
        with self.lock:
            if mid in self.data["seen"]:
                return True
            self.data["seen"] = (self.data["seen"] + [mid])[-1000:]
            return False

    def _handle(self, m):
        env = json.loads(m["data"])
        try:
            payload = self._open(env)
        except (InvalidSignature, InvalidTag, ValueError, KeyError) as e:
            raise ValueError(f"cannot open: {e}")
        if self._seen(env["id"]):
            return
        sender, kind = env["from"], payload.get("type")
        if kind == "hello":
            return self._on_hello(sender, env, payload)
        with self.lock:
            f = self.data["friends"].get(sender)
            if not f or f["box"] != env["box"]:
                self.log("friends: ignored a message from someone who is not a friend")
                return
            f["last"] = int(time.time())
            if kind == "welcome":
                f["confirmed"] = True
                f["name"] = " ".join(str(payload.get("name", f["name"])).split())[:40] or f["name"]
                f["device"] = "phone" if payload.get("device") == "phone" else "printer"
            self._save()
            name = f["name"]
        if kind == "welcome":
            self.log(f"friends: {name} confirmed")
            if self.print_connect:
                self._connect_card(name)
        elif kind == "message":
            self._on_message(sender, name, env["id"], payload)
        elif kind in ("printed", "seen"):   # "seen": a phone friend has looked at it
            self._receipt(sender, str(payload.get("ref", "")), kind)
        elif kind == "bye":
            with self.lock:
                self.data["friends"].pop(sender, None)
                self._save()
            self.log(f"friends: {name} removed you")

    def _receipt(self, sender, ref, status):
        """A friend reports on a message we sent them; only ever touches our own outgoing messages to them."""
        with self.lock:
            for m in self.data["messages"]:
                if m["id"] == ref and m["dir"] == "out" and m["friend"] == sender:
                    if not (status == "seen" and m["status"] == "printed"):
                        m["status"] = status
                        self._save()
                    return

    def _on_hello(self, sender, env, payload):
        secret = unb64u(payload.get("invite", ""))
        with self.lock:
            inv = self.data["invites"].get(sha256hex(secret))
            if not inv or inv.get("used") or inv["expires"] < time.time():
                self.log("friends: ignored a hello with an unknown, used or expired invitation")
                return
            relay = str(payload.get("relay", ""))
            if not relay.startswith(("http://", "https://")):
                return
            inv["used"] = sender
            name = " ".join(str(payload.get("name", "")).split())[:40] or "friend"
            self.data["friends"][sender] = {"name": name, "box": env["box"], "relay": relay, "since": int(time.time()),
                                            "confirmed": True,
                                            "device": "phone" if payload.get("device") == "phone" else "printer"}
            self._save()
        self._post(sender, unb64u(env["box"]), relay,
                   {"type": "welcome", "name": self.name, "device": "printer", "sent": int(time.time())})
        self.log(f"friends: {name} accepted the invitation")
        if self.print_connect:
            self._connect_card(name)

    def _connect_card(self, name):
        try:
            self.p.print([self.p.card(f"✉ {name} ⇄ {self.name}", time.strftime("%d.%m.%Y %H:%M"))], f"friend {name}")
        except Exception as e:  # noqa: BLE001 - a missing printer must not break pairing
            self.log(f"friends: could not print the connection card ({e})")

    def _on_message(self, sender, name, mid, payload):
        png = unb64u(payload.get("png", ""))
        if not png or len(png) > MAX_PNG:
            raise ValueError("message without a usable picture")
        bw = self.p.bw_from_png(png)
        mm = round(bw.height / self.p.dpm)
        now = int(time.time())
        with self.lock:
            used = sum(m["mm"] for m in self.data["messages"]
                       if m["dir"] == "in" and m["friend"] == sender and m["time"] > now - 86400
                       and m["status"] == "printed")
        if mm > self.max_mm:
            status = "held_long"
        elif self.mm_per_day and used + mm > self.mm_per_day:
            status = "held_limit"
        elif quiet_now(self.quiet):
            status = "held_quiet"
        else:
            status = "printing"
        rec = {"id": mid, "dir": "in", "friend": sender, "name": name, "time": now,
               "sent": int(payload.get("sent") or now), "mm": mm, "status": status}
        self._record(rec, png)
        self.log(f"friends: {mm} mm from {name}: {status}")
        if status == "printing":
            self._print(rec, bw)

    def _release_held(self):
        if quiet_now(self.quiet):
            return
        with self.lock:
            held = [m["id"] for m in self.data["messages"] if m["dir"] == "in" and m["status"] == "held_quiet"]
        for mid in held:
            try:
                self.print_message(mid)
            except Exception as e:  # noqa: BLE001
                self.log(f"friends: could not print held message {mid} ({e})")
