"""Friends end to end: a relay and several printgui servers, each with its own fake printer."""
import json
import os
import subprocess
import sys
import time
import urllib.request

import pytest

pytest.importorskip("cryptography")

from conftest import ROOT, Server, free_port  # noqa: E402
from escpos import decode  # noqa: E402
from fakeprinter import FakePrinter  # noqa: E402

import friends as fmod  # noqa: E402

HELLO = {"blocks": [{"type": "heading", "text": "Привет, Борис!"}, {"type": "text", "text": "secret words 42"}]}


class Relay:
    def __init__(self, state_dir):
        self.port = free_port()
        os.makedirs(state_dir, exist_ok=True)
        self.dir = state_dir
        self.proc = subprocess.Popen([sys.executable, str(ROOT / "relay" / "relay.py")],
                                     env=dict(os.environ, STATE_DIRECTORY=str(state_dir), RELAY_PORT=str(self.port)),
                                     stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        self.url = f"http://127.0.0.1:{self.port}"
        for _ in range(100):
            try:
                urllib.request.urlopen(self.url + "/v1/health", timeout=1)
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("relay did not start")

    def stop(self):
        self.proc.terminate()
        self.proc.wait(5)

    def raw_db(self):
        out = b""
        for name in ("relay.sqlite3", "relay.sqlite3-wal"):
            p = os.path.join(self.dir, name)
            if os.path.exists(p):
                out += open(p, "rb").read()
        return out


@pytest.fixture
def net(tmp_path):
    """relay + a function that starts a printgui (with its own fake printer) on it."""
    relay = Relay(tmp_path / "relay")
    started = []

    def node(name, **env):
        p = FakePrinter()
        s = Server(p.port, tmp_path / name, **{"RELAY_URL": relay.url, "FRIEND_NAME": name, "FRIENDS_QUIET": "",
                                               "FRIENDS_POLL_WAIT": 5, **env})
        started.append((s, p))
        return s, p

    yield relay, node
    for s, p in started:
        s.stop()
        p.close()
    relay.stop()


def wait_until(fn, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.1)
    raise AssertionError("timed out")


def friends_of(s):
    return {f["name"]: f for f in s.get("/api/v1/friends")[1]["friends"]}


def messages(s):
    return s.get("/api/v1/messages")[1]["messages"]


def pair(a, b):
    code = a.post("/api/v1/friends/invite")[1]["code"]
    status, res = b.post("/api/v1/friends/accept", {"code": code})
    assert status == 200, res
    wait_until(lambda: friends_of(b).get(a.get("/api/v1/friends")[1]["name"], {}).get("confirmed"))
    return code


def test_pair_send_and_print(net):
    relay, node = net
    (a, pa), (b, pb) = node("Anna"), node("Boris")
    pair(a, b)
    assert set(friends_of(a)) == {"Boris"} and set(friends_of(b)) == {"Anna"}
    # both printers print a small connection card
    pa.wait(1), pb.wait(1)

    status, res = a.post("/api/v1/friends/Boris/send", HELLO)
    assert status == 200 and res["message"]["status"] == "sent"
    data, _ = pb.wait(2)[1]
    img, info = decode(data)
    assert info["cuts"] == 1 and img.height > 100
    # the sender learns that it was printed
    wait_until(lambda: messages(a)[0]["status"] == "printed")
    got = messages(b)[0]
    assert got["dir"] == "in" and got["name"] == "Anna" and got["status"] == "printed"
    assert b.request("GET", f"/api/v1/messages/{got['id']}.png")[0] == 200

    # and back
    assert b.post("/api/v1/friends/Anna/send", {"blocks": [{"type": "text", "text": "thanks"}]})[0] == 200
    pa.wait(2)

    # the relay never saw names or text, and keeps nothing once delivered
    raw = relay.raw_db()
    for word in ("Anna", "Boris", "Привет".encode().decode(), "secret words"):
        assert word.encode() not in raw


def test_strangers_and_reused_invitations_are_ignored(net, tmp_path):
    relay, node = net
    (a, pa), (b, pb) = node("Anna"), node("Boris")
    code = pair(a, b)
    pa.wait(1)

    class NoPrinter:
        dpm = 8

        def png(self, bw):
            return b""

    mallory = fmod.Friends(str(tmp_path / "mallory"), relay.url, "Mallory", NoPrinter(), log=lambda m: None)
    inv = fmod.Friends.parse_invite(code)
    # a message from someone who is not a friend
    mallory._post(inv["a"], fmod.unb64u(inv["b"]), inv["r"], {"type": "message", "name": "Mallory", "sent": 0,
                                                               "png": fmod.b64u(b"x"), "mm": 1})
    # the same invitation used a second time
    mallory._post(inv["a"], fmod.unb64u(inv["b"]), inv["r"], {"type": "hello", "invite": inv["s"], "name": "Mallory",
                                                               "relay": relay.url, "sent": 0})
    time.sleep(2)
    assert set(friends_of(a)) == {"Boris"}
    assert [m for m in a.get("/api/v1/messages")[1]["messages"] if m["dir"] == "in"] == []
    assert len(pa.jobs) == 1  # only the connection card


def test_quiet_hours_hold_until_printed_by_hand(net):
    relay, node = net
    (a, pa), (b, pb) = node("Anna"), node("Boris", FRIENDS_QUIET="0-0", FRIENDS_PRINT_CONNECT=0)
    pair(a, b)
    a.post("/api/v1/friends/Boris/send", HELLO)
    held = wait_until(lambda: [m for m in messages(b) if m["dir"] == "in"])
    assert held[0]["status"] == "held_quiet" and pb.jobs == []
    assert b.get("/api/v1/status")[1]["friends"]["held"] == 1
    status, res = b.post(f"/api/v1/messages/{held[0]['id']}/print")
    assert status == 200 and res["message"]["status"] == "printed"
    pb.wait(1)


def test_daily_paper_limit_per_friend(net):
    relay, node = net
    (a, pa), (b, pb) = node("Anna"), node("Boris", FRIENDS_MM_PER_DAY=10, FRIENDS_PRINT_CONNECT=0)
    pair(a, b)
    a.post("/api/v1/friends/Boris/send", HELLO)
    msg = wait_until(lambda: [m for m in messages(b) if m["dir"] == "in"])[0]
    assert msg["status"] == "held_limit" and pb.jobs == []


def test_remove_friend_stops_printing(net):
    relay, node = net
    (a, pa), (b, pb) = node("Anna", FRIENDS_PRINT_CONNECT=0), node("Boris", FRIENDS_PRINT_CONNECT=0)
    pair(a, b)
    assert b.post("/api/v1/friends/Anna/remove")[0] == 200
    wait_until(lambda: "Boris" not in friends_of(a))  # Anna's side hears "bye"
    status, err = a.post("/api/v1/friends/Boris/send", HELLO)
    assert status == 404 and "no friend called" in err["error"]


def test_errors_say_what_to_do(net):
    relay, node = net
    (a, _), = [node("Anna")]
    own = a.post("/api/v1/friends/invite")[1]["code"]
    assert "your own invitation" in a.post("/api/v1/friends/accept", {"code": own})[1]["error"]
    assert "damaged" in a.post("/api/v1/friends/accept", {"code": own[:-10]})[1]["error"]
    assert "not a printgui invitation" in a.post("/api/v1/friends/accept", {"code": "hello"})[1]["error"]
    assert a.post("/api/v1/friends/Nobody/send", HELLO)[0] == 404


def test_mcp_send_to_friend(net):
    relay, node = net
    (a, pa), (b, pb) = node("Anna", FRIENDS_PRINT_CONNECT=0), node("Boris", FRIENDS_PRINT_CONNECT=0)
    pair(a, b)

    def call(name, args):
        return a.post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": name, "arguments": args}})[1]["result"]

    listed = json.loads(call("list_friends", {})["content"][0]["text"])
    assert [f["name"] for f in listed["friends"]] == ["Boris"]
    res = call("send_to_friend", {"friend": "boris", **HELLO})
    assert not res["isError"] and json.loads(res["content"][0]["text"])["status"] == "sent"
    pb.wait(1)
    bad = call("send_to_friend", {"friend": "Zed", **HELLO})
    assert bad["isError"] and "no friend called" in bad["content"][0]["text"]


def test_friends_off_without_relay(server):
    status, body = server.get("/api/v1/friends")
    assert status == 200 and body["enabled"] is False and "RELAY_URL" in body["reason"]
    assert server.post("/api/v1/friends/invite")[0] == 409


def test_envelopes_are_sealed_and_signed(tmp_path):
    class P:
        dpm = 8
    a = fmod.Friends(str(tmp_path / "a"), "http://x", "A", P(), log=lambda m: None)
    b = fmod.Friends(str(tmp_path / "b"), "http://x", "B", P(), log=lambda m: None)
    env = a._seal(b.address, b.box, "ab12cd34", {"type": "message", "text": "hi"})
    assert b._open(env) == {"type": "message", "text": "hi"}
    for field in ("ct", "from", "id"):
        bad = dict(env, **{field: env[field][:-2] + ("aa" if env[field][-2:] != "aa" else "bb")})
        with pytest.raises(Exception):
            b._open(bad)
    with pytest.raises(ValueError):
        a._open(env)  # not addressed to A


@pytest.mark.parametrize("spec, hour, quiet", [("22-7", 23, True), ("22-7", 6, True), ("22-7", 7, False),
                                               ("22-7", 12, False), ("1-5", 3, True), ("1-5", 5, False),
                                               ("", 3, False), ("0-0", 12, True)])
def test_quiet_hours(spec, hour, quiet):
    t = time.mktime(time.struct_time((2026, 12, 12, hour, 30, 0, 0, 0, -1)))
    assert fmod.quiet_now(spec, t) is quiet
