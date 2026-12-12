"""The phone page's protocol code (relay/static/core.js, run in Node) against the Python printgui and relay."""
import json
import shutil
import subprocess
import urllib.request

import pytest

pytest.importorskip("cryptography")
from PIL import Image  # noqa: E402

from conftest import ROOT  # noqa: E402
from test_friends import Relay, friends_of, messages, net, wait_until  # noqa: E402,F401

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(not NODE, reason="needs Node.js to run the phone page code")

SAY_HI = {"blocks": [{"type": "heading", "text": "Hi from Dad"}, {"type": "text", "text": "dinner at 7"}]}


class Phone:
    def __init__(self, tmp_path, relay_url):
        self.state, self.relay = str(tmp_path / "phone.json"), relay_url

    def run(self, *args):
        r = subprocess.run([NODE, str(ROOT / "tests" / "pocket_client.mjs"), self.state, self.relay, *map(str, args)],
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout.strip().splitlines()[-1])


def receipt_png(tmp_path, h=240):
    """A 1-bit receipt as the page makes it: 576 dots wide, black and white only."""
    im = Image.new("1", (576, h), 1)
    for y in range(20, h - 20, 4):
        for x in range(40, 536, 3):
            im.putpixel((x, y), 0)
    path = tmp_path / "receipt.png"
    im.save(path)
    return path


def test_phone_joins_sends_and_gets_replies(net, tmp_path):
    relay, node = net
    dad, printer = node("Dad")
    phone = Phone(tmp_path, relay.url)

    inv = dad.post("/api/v1/friends/invite")[1]
    assert inv["link"] == f"{relay.url}/#{inv['code']}"
    # the phone opens the link, not just the bare code
    joined = phone.run("accept", inv["link"], "Mia")
    assert joined.get("name") == "Dad" and joined["confirmed"] is False, joined
    mia = wait_until(lambda: friends_of(dad).get("Mia"))
    assert mia["device"] == "phone" and mia["confirmed"]
    printer.wait(1)                                       # the "✉ Mia ⇄ Dad" card

    st = wait_until(lambda: (lambda s: s if s["friends"][0]["confirmed"] else None)(phone.run("poll", 0)))
    assert st["friends"][0]["device"] == "printer"

    # phone -> printer
    sent = phone.run("send", "Dad", receipt_png(tmp_path))
    assert sent["status"] == "sent" and sent["mm"] == 30, sent
    printer.wait(2)
    got = messages(dad)[0]
    assert got["dir"] == "in" and got["name"] == "Mia" and got["status"] == "printed"
    st = wait_until(lambda: (lambda s: s if s["messages"][0]["status"] == "printed" else None)(phone.run("poll", 0)))

    # printer -> phone: shown on the page, and Dad learns it was seen
    assert dad.post("/api/v1/friends/Mia/send", SAY_HI)[0] == 200
    st = wait_until(lambda: (lambda s: s if len(s["messages"]) == 2 else None)(phone.run("poll", 0)))
    reply = st["messages"][1]
    assert reply["dir"] == "in" and reply["name"] == "Dad" and reply["status"] == "new" and reply["mm"] > 5
    phone.run("png", reply["id"], tmp_path / "reply.png")
    im = Image.open(tmp_path / "reply.png")
    assert im.width == 576 and im.height > 40
    phone.run("seen")
    wait_until(lambda: messages(dad)[0]["status"] == "seen")

    # leaving: the phone says bye, Dad's list forgets it
    phone.run("remove", "Dad")
    wait_until(lambda: "Mia" not in friends_of(dad))


def test_phone_page_rejects_strangers_and_bad_invites(net, tmp_path):
    relay, node = net
    dad, printer = node("Dad")
    phone = Phone(tmp_path, relay.url)
    code = dad.post("/api/v1/friends/invite")[1]["code"]
    assert phone.run("accept", "hello there", "Mia")["error"] == "not_invite"
    assert phone.run("accept", code[:-12], "Mia")["error"] == "damaged_invite"
    assert phone.run("accept", code, " ")["error"] == "name_empty"
    assert "error" not in phone.run("accept", code, "Mia")
    wait_until(lambda: friends_of(dad).get("Mia"))
    # a used invitation does not let a second phone in
    other = Phone(tmp_path / "x", relay.url)
    (tmp_path / "x").mkdir()
    other.run("accept", code, "Eve")
    printer.wait(1)
    assert set(friends_of(dad)) == {"Mia"}


def test_printgui_accepts_an_invitation_link(net):
    relay, node = net
    (a, _), (b, _) = node("Anna"), node("Boris")
    link = a.post("/api/v1/friends/invite")[1]["link"]
    status, res = b.post("/api/v1/friends/accept", {"code": "Open this: " + link.replace(":", "%3A", 2)})
    assert status == 200, res
    wait_until(lambda: friends_of(a).get("Boris"))


def test_relay_serves_the_page_with_cors_on_the_api(net):
    relay, _ = net
    r = urllib.request.urlopen(relay.url + "/")
    page = r.read().decode()
    assert r.headers["Content-Type"].startswith("text/html") and "script-src 'self'" in r.headers["Content-Security-Policy"]
    assert 'src="app.js"' in page
    for name in ("app.js", "core.js", "crypto.js", "app.css", "manifest.webmanifest"):
        assert urllib.request.urlopen(f"{relay.url}/{name}").status == 200
    etag = urllib.request.urlopen(relay.url + "/core.js").headers["ETag"]
    req = urllib.request.Request(relay.url + "/core.js", headers={"If-None-Match": etag})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 304
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(relay.url + "/../relay.py")
    assert e.value.code == 404
    h = urllib.request.urlopen(relay.url + "/v1/health").headers
    assert h["Access-Control-Allow-Origin"] == "*"
    pre = urllib.request.urlopen(urllib.request.Request(relay.url + "/v1/send", method="OPTIONS"))
    assert pre.status == 204 and "X-PG-Sig" in pre.headers["Access-Control-Allow-Headers"]

