#!/usr/bin/env python3
"""Minimal printgui client (standard library only).

    from client import Printer
    p = Printer("http://192.168.1.50:8077")
    p.print([{"type": "heading", "text": "Hello"}, {"type": "text", "text": "from Python"}])
"""
import json
import urllib.error
import urllib.request


class PrintError(Exception):
    pass


class Printer:
    def __init__(self, url="http://localhost:8077", token=None, source="python"):
        self.url, self.token, self.source = url.rstrip("/"), token, source

    def _post(self, path, doc):
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(self.url + path, json.dumps(doc).encode(), headers)
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            raise PrintError(json.loads(e.read()).get("error", str(e))) from None

    def print(self, blocks, **options):
        """Print and wait until the paper is out. Returns the job (id, mm, seconds, ...)."""
        return json.loads(self._post("/api/v1/print", {"blocks": blocks, "source": self.source, **options}))

    def preview(self, blocks, **options):
        """PNG bytes of exactly what would be printed. Uses no paper."""
        return self._post("/api/v1/preview", {"blocks": blocks, **options})


if __name__ == "__main__":
    import sys
    p = Printer(sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8077")
    print(p.print([{"type": "heading", "text": "Hello"}, {"type": "text", "text": "printed from client.py"}]))
