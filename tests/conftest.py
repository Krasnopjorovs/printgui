import io
import json
import os
import pathlib
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "printgui"))
sys.path.insert(0, str(ROOT / "tests"))

from fakeprinter import FakePrinter  # noqa: E402


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Server:
    """printgui running as a subprocess against a fake printer."""

    def __init__(self, printer_port, state_dir, **env):
        self.port = free_port()
        e = dict(os.environ, PRINTER_HOST="127.0.0.1", PRINTER_PORT=str(printer_port), LISTEN_ADDR="127.0.0.1",
                 LISTEN_PORT=str(self.port), STATE_DIRECTORY=str(state_dir), NUDGE_SECONDS="0.3",
                 MIN_PRINT_SPEED="1000", PYTHONUNBUFFERED="1")
        e.update({k: str(v) for k, v in env.items()})
        os.makedirs(state_dir, exist_ok=True)
        self.log = open(os.path.join(state_dir, "server.log"), "w")
        self.proc = subprocess.Popen([sys.executable, str(ROOT / "printgui" / "server.py")], env=e,
                                     stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(100):
            try:
                self.get("/api/v1/status")
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("server did not start")

    def request(self, method, path, body=None, ctype=None, headers=None):
        if isinstance(body, (dict, list)):
            body, ctype = json.dumps(body).encode(), "application/json"
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=body, method=method,
                                     headers={**({"Content-Type": ctype} if ctype else {}), **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def get(self, path, **kw):
        return self.json("GET", path, **kw)

    def post(self, path, body=None, **kw):
        return self.json("POST", path, body, **kw)

    def json(self, method, path, body=None, **kw):
        status, _, data = self.request(method, path, body, **kw)
        return status, json.loads(data) if data else None

    def stop(self):
        self.proc.terminate()
        self.proc.wait(5)
        self.log.close()


@pytest.fixture
def printer():
    p = FakePrinter()
    yield p
    p.close()


@pytest.fixture
def make_server(tmp_path):
    servers = []

    def make(printer, **env):
        s = Server(printer.port, tmp_path / f"state{len(servers)}", **env)
        servers.append(s)
        return s

    yield make
    for s in servers:
        s.stop()


@pytest.fixture
def server(printer, make_server):
    return make_server(printer)


def png(im):
    out = io.BytesIO()
    im.save(out, "PNG")
    return out.getvalue()
