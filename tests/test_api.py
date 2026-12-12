"""The HTTP API end to end: server subprocess -> fake printer -> decoded ESC/POS."""
import threading

from PIL import Image, ImageChops, ImageDraw

from conftest import png
from escpos import decode
from fakeprinter import FakePrinter, LazyBoardPrinter

DOC = {"source": "test", "blocks": [
    {"type": "heading", "text": "Disk almost full"},
    {"type": "table", "rows": [["Server", "nas-01"], ["Used", "91 %"]]},
    {"type": "qr", "data": "https://example.com/alerts/42", "size_mm": 25},
]}


def same(a, b):
    return a.size == b.size and ImageChops.difference(a.convert("L"), b.convert("L")).getbbox() is None


def test_preview_is_exactly_what_gets_printed(server, printer):
    status, headers, preview = server.request("POST", "/api/v1/preview", DOC)
    assert status == 200 and headers["Content-Type"] == "image/png"
    status, job = server.post("/api/v1/print", DOC)
    assert status == 200 and job["ok"] and job["status"] == "done" and job["source"] == "test"
    data, reset = printer.wait(1)[0]
    printed, info = decode(data)
    assert not reset and info == {"resets": 1, "cuts": 1, "feeds": 0}
    assert same(printed, Image.open(__import__("io").BytesIO(preview)))


def test_gui_png_is_printed_dot_for_dot(server, printer):
    im = Image.new("L", (576, 120), 255)
    ImageDraw.Draw(im).rectangle((10, 10, 300, 100), fill=0)
    status, job = server.post("/api/print?copies=2&cut=0", png(im), ctype="image/png")
    assert status == 200 and job["copies"] == 2 and job["mm"] == 15
    printed, info = decode(printer.wait(1)[0][0])
    assert info["resets"] == 2 and info["feeds"] == 2 and info["cuts"] == 0
    assert same(printed.crop((0, 0, 576, 120)), im)


def test_raw_text_and_photo_bodies(server, printer):
    status, job = server.post("/api/v1/print?size=40&align=center", "Hello\nПривет".encode(), ctype="text/plain")
    assert status == 200 and job["mm"] > 5
    photo = Image.linear_gradient("L").resize((400, 300))
    status, job = server.post("/api/v1/print?dither=atkinson&width=50", png(photo), ctype="image/png")
    assert status == 200
    status, err = server.post("/api/v1/print?gamma=2", b"x", ctype="text/plain")
    assert status == 400 and "unknown field(s) gamma" in err["error"]


def test_bad_document_is_rejected_before_anything_prints(server, printer):
    status, err = server.post("/api/v1/print", {"blocks": [{"type": "text", "text": "x", "size": 999}]})
    assert status == 400 and err == {"ok": False, "error": "blocks[0].size: 999 is out of range, allowed 10..200"}
    assert printer.jobs == []


def test_idempotency_key_prints_once(server, printer):
    doc = {**DOC, "idempotency_key": "alert-42"}
    _, first = server.post("/api/v1/print", doc)
    _, again = server.post("/api/v1/print", doc)
    assert again["id"] == first["id"] and again["duplicate"] is True and first["duplicate"] is False
    printer.wait(1)
    assert len(printer.jobs) == 1


def test_wait_false_returns_at_once_and_job_can_be_polled(server, printer):
    status, job = server.post("/api/v1/print", {**DOC, "wait": False})
    assert status == 202 and job["status"] in ("queued", "printing")
    printer.wait(1)
    for _ in range(50):
        _, polled = server.get(f"/api/v1/jobs/{job['id']}")
        if polled["status"] == "done":
            break
        __import__("time").sleep(0.1)
    assert polled["status"] == "done" and polled["finished"]
    _, listing = server.get("/api/v1/jobs?limit=5")
    assert listing["jobs"][0]["id"] == job["id"]


def test_parallel_jobs_never_overlap(server, printer):
    results = []

    def go(k):
        results.append(server.post("/api/v1/print", {"source": f"agent{k}", "blocks": [{"type": "heading", "text": f"Job {k}"}]})[1])

    threads = [threading.Thread(target=go, args=(k,)) for k in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(printer.wait(4)) == 4 and all(r["status"] == "done" for r in results)
    spans = sorted((r["started"], r["finished"]) for r in results)
    assert all(spans[i][1] <= spans[i + 1][0] for i in range(3))


def test_history_survives_a_restart(make_server, printer, tmp_path):
    s = make_server(printer)
    _, job = s.post("/api/v1/print", {**DOC, "idempotency_key": "once"})
    s.stop()
    from conftest import Server
    s2 = Server(printer.port, tmp_path / "state0")
    try:
        _, listing = s2.get("/api/v1/jobs")
        assert listing["jobs"][0]["id"] == job["id"]
        _, again = s2.post("/api/v1/print", {**DOC, "idempotency_key": "once"})
        assert again["duplicate"] is True
    finally:
        s2.stop()


def test_paper_limit_per_hour(make_server, printer):
    s = make_server(printer, PAPER_MM_PER_HOUR=20)
    status, err = s.post("/api/v1/print", DOC)
    assert status == 429 and "paper limit" in err["error"]


def test_api_token(make_server, printer):
    s = make_server(printer, API_TOKEN="s3cret")
    assert s.post("/api/v1/print", DOC)[0] == 401
    assert s.get("/api/v1/jobs")[0] == 401
    assert s.get("/api/v1/status")[0] == 200  # the GUI needs it before it knows the token
    status, job = s.post("/api/v1/print", DOC, headers={"Authorization": "Bearer s3cret"})
    assert status == 200 and job["status"] == "done"


def test_printer_offline_gives_502(make_server, tmp_path):
    dead = FakePrinter()
    dead.close()  # nothing listens on that port any more
    s = make_server(dead)
    status, job = s.post("/api/v1/print", DOC)
    assert status == 502 and job["status"] == "error" and "did not respond" in job["error"]


def test_slow_printer_that_sends_status_still_gets_the_whole_job(make_server):
    # Closing a socket with unread input sends a TCP reset; a reset makes real printers drop
    # the rest of the job, cut included. printgui reads the status bytes and closes cleanly.
    p = FakePrinter(status=b"\x14\x00\x00\x0f", read_delay=0.02, rcvbuf=4096)
    try:
        s = make_server(p)
        status, job = s.post("/api/v1/print", {"blocks": [{"type": "space", "mm": 60}, {"type": "heading", "text": "end"}]})
        assert status == 200
        data, reset = p.wait(1)[0]
        assert not reset and decode(data)[1]["cuts"] == 1
    finally:
        p.close()


def test_cut_reaches_the_engine_before_the_job_ends(make_server):
    # The board forwards bytes only when new data arrives; without the NUL nudge the cut of
    # this job would wait for the next job.
    p = LazyBoardPrinter(engine_bytes_per_s=30000)
    try:
        s = make_server(p, NUDGE_SECONDS=1.5, MIN_PRINT_SPEED=40)
        status, _ = s.post("/api/v1/print", {"blocks": [{"type": "space", "mm": 30}, {"type": "heading", "text": "cut me"}]})
        assert status == 200
        p.wait(1)
        assert "cut" in p.events and p.events.index("cut") < p.events.index("close")
    finally:
        p.close()


def test_cut_and_test_strip_endpoints(server, printer):
    assert server.post("/api/v1/cut")[1]["status"] == "done"
    assert server.post("/api/v1/test")[1]["mm"] > 100
    printer.wait(2)
