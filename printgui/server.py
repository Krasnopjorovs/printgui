#!/usr/bin/env python3
"""printgui: web GUI, HTTP API and MCP server for a network ESC/POS thermal printer.

  python3 printgui/server.py --printer 192.168.1.50      (or set PRINTER_HOST; see --help)

  GUI      GET  /                      drop photos, write text, live 1-bit preview
  API v1   POST /api/v1/print          JSON document of blocks (or a raw image / text body)
           POST /api/v1/preview        same body, returns the PNG that would be printed
           GET  /api/v1/status         printer, queue, paper limits, capabilities
           GET  /api/v1/jobs[/<id>]    job history (survives restarts via jobs.jsonl)
           POST /api/v1/cut | /api/v1/test
           GET  /api/v1/openapi.json   OpenAPI 3.1 spec;  GET /api/v1/guide (= /llms.txt) for agents
  MCP      POST /mcp                   Streamable HTTP, tools: print_receipt, preview_receipt,
                                       printer_status, cut_paper, list_jobs

Every print goes through one queue, so the GUI and any number of agents never interleave.
Rendering is server-side (Pillow): what /preview returns is dot for dot what gets printed.
Data goes out as raw ESC/POS raster strips (stream or steady PRINT_SPEED); the job ends only
after the printer has acknowledged every byte and has had time to run the cut.
Config: environment variables below (the systemd unit sets them).
"""
import base64
import fcntl
import hmac
import io
import json
import os
import queue
import select
import socket
import struct
import sys
import termios
import threading
import time
import urllib.request
import uuid
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps, ImageStat

VERSION = "1.2.0"


def env(name, default, cast=str):
    return cast(os.environ.get(name, default))


PRINTER_HOST = env("PRINTER_HOST", "")          # required: --printer or PRINTER_HOST
PRINTER_PORT = env("PRINTER_PORT", 9100, int)
LISTEN_ADDR = env("LISTEN_ADDR", "0.0.0.0")
LISTEN_PORT = env("LISTEN_PORT", 8077, int)
DOTS = env("PAPER_DOTS", 576, int)              # 80 mm paper: 72 mm head @ 203 dpi
DOTS_PER_MM = env("DOTS_PER_MM", 8, float)
MODE = env("PRINT_MODE", "raster")              # raster = GS v 0, column = ESC * 33
STRIP = env("STRIP_LINES", 96, int)             # lines per raster command (multiple of 24)
SPEED = env("PRINT_SPEED", 0, float)            # mm/s fed to the printer: 0 = as fast as it takes
                                                # data (no bands, hot head blurs dots); >0 = steady
MIN_SPEED = env("MIN_PRINT_SPEED", 40, float)   # mm/s, pessimistic engine speed for the tail nudge
NUDGE_SECONDS = env("NUDGE_SECONDS", 2.5, float)  # extra nudging after the expected end of a job
MAX_MM = env("MAX_MM", 3000, int)               # longest single job
PAPER_MM_PER_HOUR = env("PAPER_MM_PER_HOUR", 5000, int)  # all jobs together, 0 = no limit
MAX_BLOCKS = env("MAX_BLOCKS", 100, int)
MAX_UPLOAD = env("MAX_UPLOAD_MB", 40, int) * 1024 * 1024
MAX_FETCH = env("MAX_FETCH_MB", 25, int) * 1024 * 1024
API_TOKEN = env("API_TOKEN", "")               # optional: require "Authorization: Bearer <token>"
HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
STATE_DIR = os.environ.get("STATE_DIRECTORY") or HERE
JOB_LOG = env("JOB_LOG", os.path.join(STATE_DIR, "jobs.jsonl"))
RELAY_URL = env("RELAY_URL", "")                 # turns on friends: https://relay.example.com
FRIEND_NAME = env("FRIEND_NAME", "")            # how friends see you (default: host name)
FRIENDS_QUIET = env("FRIENDS_QUIET", "22-7")    # hold friends' messages between these hours
FRIENDS_MM_PER_DAY = env("FRIENDS_MM_PER_DAY", 1000, int)  # paper per friend per 24 h, 0 = no limit
FRIENDS_MAX_MM = env("FRIENDS_MAX_MM", 600, int)          # longer messages wait for you
FRIENDS_PRINT_CONNECT = env("FRIENDS_PRINT_CONNECT", "1") not in ("0", "false", "no", "off")
FRIENDS_POLL_WAIT = env("FRIENDS_POLL_WAIT", 25, int)
FONT_DIRS = [d for d in env("FONT_DIRS", "/usr/share/fonts/truetype/dejavu:/usr/share/fonts/dejavu:"
                                          "/usr/share/fonts/TTF").split(":") if d]

FONT_FILES = {
    "sans": "DejaVuSans.ttf", "sans-bold": "DejaVuSans-Bold.ttf",
    "serif": "DejaVuSerif.ttf", "serif-bold": "DejaVuSerif-Bold.ttf",
    "mono": "DejaVuSansMono.ttf", "mono-bold": "DejaVuSansMono-Bold.ttf",
}
FAMILIES = ("sans", "serif", "mono")
ALIGNS = ("left", "center", "right")

# Pillow-version-proof constants (old apt Pillow has no enums, new one has both)
LANCZOS = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
NO_DITHER = getattr(getattr(Image, "Dither", Image), "NONE")
TRANSPOSE = getattr(getattr(Image, "Transpose", Image), "TRANSPOSE")
Image.MAX_IMAGE_PIXELS = 120_000_000

PRINT_LOCK = threading.Lock()   # held while bytes go to the printer


class BadRequest(Exception):
    """A problem with what the caller sent; the message says exactly what to fix."""


def font_path(key):
    name = FONT_FILES.get(key)
    for d in FONT_DIRS if name else ():
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return None


def load_font(family, bold, size):
    p = font_path(family + ("-bold" if bold else "")) or font_path(family) or font_path("sans")
    return ImageFont.truetype(p, size) if p else ImageFont.load_default()


def qr_available():
    try:
        import qrcode  # noqa: F401
        return True
    except ImportError:
        return False


def truthy(v, default=False):
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def clamp_int(v, lo, hi, default):
    try:
        return max(lo, min(hi, int(float(v))))
    except (TypeError, ValueError):
        return default


def blank(h):
    return Image.new("1", (DOTS, max(1, int(h))), 1)


def to_bw(gray, thr=128):
    return gray.point(lambda v: 255 if v >= thr else 0).convert("1", dither=NO_DITHER)


def place(bw, align="center"):
    """Put a narrower 1-bit image on the full paper width."""
    if bw.width >= DOTS:
        return bw
    canvas = Image.new("1", (DOTS, bw.height), 1)
    x = {"left": 0, "right": DOTS - bw.width}.get(align, (DOTS - bw.width) // 2)
    canvas.paste(bw, (x, 0))
    return canvas


def stack(images, gap):
    images = [im for im in images if im is not None and im.height > 0]
    if not images:
        return blank(1)
    h = sum(im.height for im in images) + gap * (len(images) - 1)
    out = Image.new("1", (DOTS, h), 1)
    y = 0
    for im in images:
        out.paste(im, (0, y))
        y += im.height + gap
    return out


# ---------------------------------------------------------------- validation helpers

def _num(b, key, default, path, lo, hi, integer=False):
    v = b.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise BadRequest(f"{path}.{key}: expected a number from {lo} to {hi}, got {json.dumps(v)}")
    if not lo <= v <= hi:
        raise BadRequest(f"{path}.{key}: {v} is out of range, allowed {lo}..{hi}")
    return int(round(v)) if integer else float(v)


def _flag(b, key, default, path):
    v = b.get(key, default)
    if not isinstance(v, bool):
        raise BadRequest(f"{path}.{key}: expected true or false, got {json.dumps(v)}")
    return v


def _choice(b, key, default, path, choices):
    v = b.get(key, default)
    if v not in choices:
        raise BadRequest(f"{path}.{key}: expected one of {', '.join(map(str, choices))}, got {json.dumps(v)}")
    return v


def _text(b, key, path, required=True, default=""):
    v = b.get(key, None if required else default)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        v = str(v)
    if not isinstance(v, str) or (required and not v.strip()):
        raise BadRequest(f"{path}.{key}: expected a non-empty string")
    return v


def _known_keys(b, path, allowed):
    extra = [k for k in b if k not in allowed]
    if extra:
        raise BadRequest(f"{path}: unknown field(s) {', '.join(extra)}; allowed: {', '.join(sorted(allowed))}")


# ---------------------------------------------------------------- text

def wrap(draw, text, font, maxw):
    lines = []
    for para in text.replace("\r\n", "\n").replace("\t", "    ").split("\n"):
        line = ""
        for word in para.split(" "):
            cand = word if not line else line + " " + word
            if draw.textlength(cand, font=font) <= maxw:
                line = cand
                continue
            if line:
                lines.append(line)
            line = ""
            for ch in word:  # word longer than the paper: break by characters
                if draw.textlength(line + ch, font=font) > maxw and line:
                    lines.append(line)
                    line = ""
                line += ch
        lines.append(line)
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


PROBE = ImageDraw.Draw(Image.new("L", (8, 8)))


def render_text(text, size=28, family="sans", bold=False, align="left", inverse=False):
    font = load_font(family, bold, size)
    pad = round(size * 0.4) if inverse else 0
    lines = wrap(PROBE, text, font, DOTS - 2 * pad - 4) or [""]
    lh = round(size * 1.25)
    im = Image.new("L", (DOTS, lh * len(lines) + 2 * pad), 0 if inverse else 255)
    d = ImageDraw.Draw(im)
    ink = 255 if inverse else 0
    for i, ln in enumerate(lines):
        y = pad + i * lh + lh / 2
        if align == "center":
            d.text((DOTS / 2, y), ln, font=font, fill=ink, anchor="mm")
        elif align == "right":
            d.text((DOTS - pad - 2, y), ln, font=font, fill=ink, anchor="rm")
        else:
            d.text((pad + 2, y), ln, font=font, fill=ink, anchor="lm")
    return to_bw(im, 96 if inverse else 160)


def block_text(b, path, heading=False):
    _known_keys(b, path, {"type", "text", "size", "font", "bold", "align", "inverse"})
    return render_text(
        _text(b, "text", path),
        size=_num(b, "size", 44 if heading else 28, path, 10, 200, integer=True),
        family=_choice(b, "font", "sans", path, FAMILIES),
        bold=_flag(b, "bold", heading, path),
        align=_choice(b, "align", "center" if heading else "left", path, ALIGNS),
        inverse=_flag(b, "inverse", False, path),
    )


def block_table(b, path):
    _known_keys(b, path, {"type", "rows", "size", "font", "bold", "leader"})
    rows = b.get("rows")
    if not isinstance(rows, list) or not rows:
        raise BadRequest(f"{path}.rows: expected a non-empty array of [label, value] pairs")
    size = _num(b, "size", 26, path, 10, 120, integer=True)
    font = load_font(_choice(b, "font", "sans", path, FAMILIES), _flag(b, "bold", False, path), size)
    leader = _flag(b, "leader", True, path)
    lh = round(size * 1.25)
    im = Image.new("L", (DOTS, lh * 40 * len(rows) + 4), 255)  # cropped to the real height below
    d = ImageDraw.Draw(im)
    y = 0
    for i, row in enumerate(rows):
        if (not isinstance(row, list) or not 1 <= len(row) <= 2
                or not all(isinstance(c, (str, int, float)) and not isinstance(c, bool) for c in row)):
            raise BadRequest(f"{path}.rows[{i}]: expected [label, value] (strings or numbers)")
        left, right = str(row[0]), str(row[1]) if len(row) > 1 else ""
        rw = d.textlength(right, font=font)
        avail = DOTS - 4 - rw - 14
        own_line = right and avail < DOTS * 0.35  # long value: put it on its own line
        llines = wrap(d, left, font, DOTS - 4 if (own_line or not right) else avail) or [""]
        for j, ln in enumerate(llines):
            d.text((2, y + j * lh + lh / 2), ln, font=font, fill=0, anchor="lm")
        rlines = wrap(d, right, font, DOTS - 4) if own_line else ([right] if right else [])
        y0 = y + (len(llines) if own_line else 0) * lh
        for j, ln in enumerate(rlines):
            d.text((DOTS - 2, y0 + j * lh + lh / 2), ln, font=font, fill=0, anchor="rm")
        if right and leader and not own_line:
            x0 = 2 + d.textlength(llines[0], font=font) + 8
            x1 = DOTS - 2 - rw - 8
            by = round(y0 + lh / 2 + size * 0.3)
            for x in range(int(x0), int(x1), 6):
                d.rectangle((x, by, x + 1, by + 1), fill=0)
        y += (len(llines) + (len(rlines) if own_line else 0)) * lh
    return to_bw(im.crop((0, 0, DOTS, y)), 160)


def block_rule(b, path):
    _known_keys(b, path, {"type", "style", "thickness"})
    style = _choice(b, "style", "solid", path, ("solid", "dashed", "dotted"))
    t = _num(b, "thickness", 2, path, 1, 16, integer=True)
    im = Image.new("L", (DOTS, t), 255)
    d = ImageDraw.Draw(im)
    if style == "solid":
        d.rectangle((0, 0, DOTS - 1, t - 1), fill=0)
    else:
        on, off = (16, 10) if style == "dashed" else (t, max(4, t * 2))
        for x in range(0, DOTS, on + off):
            d.rectangle((x, 0, min(DOTS - 1, x + on - 1), t - 1), fill=0)
    return to_bw(im)


def block_space(b, path):
    _known_keys(b, path, {"type", "mm"})
    return blank(round(_num(b, "mm", 5, path, 1, 200) * DOTS_PER_MM))


def block_qr(b, path):
    _known_keys(b, path, {"type", "data", "size_mm", "error_correction", "align", "caption"})
    data = _text(b, "data", path)
    try:
        import qrcode
    except ImportError:
        raise BadRequest(f"{path}: QR codes need the python3-qrcode package on the print server")
    levels = {"L": qrcode.constants.ERROR_CORRECT_L, "M": qrcode.constants.ERROR_CORRECT_M,
              "Q": qrcode.constants.ERROR_CORRECT_Q, "H": qrcode.constants.ERROR_CORRECT_H}
    ec = _choice(b, "error_correction", "M", path, tuple(levels))
    size_mm = _num(b, "size_mm", 40, path, 10, DOTS / DOTS_PER_MM)
    align = _choice(b, "align", "center", path, ALIGNS)
    qr = qrcode.QRCode(error_correction=levels[ec], box_size=1, border=0)
    qr.add_data(data)
    try:
        qr.make(fit=True)
    except Exception:  # noqa: BLE001 - DataOverflowError and friends
        raise BadRequest(f"{path}.data: too long for a QR code ({len(data)} characters)")
    m = qr.get_matrix()
    n = len(m)
    mod = max(1, int(size_mm * DOTS_PER_MM // n))
    if mod * n > DOTS - 8:
        mod = (DOTS - 8) // n
    if mod < 2:
        raise BadRequest(f"{path}.data: too much data to print a readable QR code on {DOTS / DOTS_PER_MM:g} mm")
    im = Image.new("L", (n * mod, n * mod), 255)
    d = ImageDraw.Draw(im)
    for y, row in enumerate(m):
        for x, on in enumerate(row):
            if on:
                d.rectangle((x * mod, y * mod, x * mod + mod - 1, y * mod + mod - 1), fill=0)
    quiet = blank(2 * mod)  # vertical quiet zone; paper around it is white anyway
    parts = [quiet, place(to_bw(im), align), quiet]
    if b.get("caption"):
        parts.append(render_text(_text(b, "caption", path), size=22, align=align))
    return stack(parts, 0)


# ---------------------------------------------------------------- images

def flatten(im):
    im = ImageOps.exif_transpose(im)
    if im.mode in ("RGBA", "LA", "P", "PA"):
        im = im.convert("RGBA")
        im = Image.alpha_composite(Image.new("RGBA", im.size, (255, 255, 255, 255)), im)
    return im.convert("L")


def is_bilevel(gray):
    return sum(gray.histogram()[1:255]) == 0


def border_mean(im, frac=0.04):
    w, h = im.size
    b = max(2, int(min(w, h) * frac))
    boxes = ((0, 0, w, b), (0, h - b, w, h), (0, 0, b, h), (w - b, 0, w, h))
    return sum(ImageStat.Stat(im.crop(x)).mean[0] for x in boxes) / 4


BAYER8 = [0, 32, 8, 40, 2, 34, 10, 42, 48, 16, 56, 24, 50, 18, 58, 26, 12, 44, 4, 36, 14, 46, 6, 38,
          60, 28, 52, 20, 62, 30, 54, 22, 3, 35, 11, 43, 1, 33, 9, 41, 51, 19, 59, 27, 49, 17, 57, 25,
          15, 47, 7, 39, 13, 45, 5, 37, 63, 31, 55, 23, 61, 29, 53, 21]


def dither(gray, method):
    if method == "threshold":
        return to_bw(gray)
    if method == "fs":
        return gray.convert("1")  # Pillow's Floyd-Steinberg
    w, h = gray.size
    if method == "bayer":
        tile = Image.new("L", (8, 8))
        tile.putdata([min(255, round((v + 0.5) * 4)) for v in BAYER8])
        thr = Image.new("L", (w, h))
        for y in range(0, h, 8):
            for x in range(0, w, 8):
                thr.paste(tile, (x, y))
        # black where pixel < threshold  <=>  (thr - pixel) > 0
        return ImageChops.subtract(thr, gray).point(lambda v: 0 if v > 0 else 255).convert("1", dither=NO_DITHER)
    # atkinson: spreads 6/8 of the error -> lighter, crisper on thermal paper
    v = list(gray.tobytes())
    out = bytearray(w * h)
    for y in range(h):
        row = y * w
        for x in range(w):
            i = row + x
            old = v[i]
            if old >= 128:
                out[i] = 255
                e = (old - 255) / 8
            else:
                e = old / 8
            if e:
                if x + 1 < w:
                    v[i + 1] += e
                    if x + 2 < w:
                        v[i + 2] += e
                if y + 1 < h:
                    if x:
                        v[i + w - 1] += e
                    v[i + w] += e
                    if x + 1 < w:
                        v[i + w + 1] += e
                    if y + 2 < h:
                        v[i + 2 * w] += e
    return Image.frombytes("L", (w, h), bytes(out)).convert("1", dither=NO_DITHER)


def photo_to_bw(gray, o):
    """Same pipeline as the GUI: resize, auto-invert dark backgrounds, autocontrast,
    brightness/contrast, gamma lift + paper-white clip, unsharp mask, dither."""
    if o["rotate"] and gray.width > gray.height:
        gray = gray.rotate(90, expand=True)
    tw = max(8, round(DOTS * o["width"] / 200) * 2)
    bilevel = is_bilevel(gray)
    gray = gray.resize((tw, max(1, round(gray.height * tw / gray.width))), LANCZOS)
    if bilevel and not o["explicit_tone"]:  # logos, screenshots of text: keep them crisp
        return place(to_bw(gray), o["align"])
    inv = o["invert"] == "on" or (o["invert"] == "auto" and border_mean(gray) < 90)
    if inv:
        gray = ImageOps.invert(gray)
    gray = ImageOps.autocontrast(gray, cutoff=1)
    c = o["contrast"] * 2.55
    f = (259 * (c + 255)) / (255 * (259 - c))
    bright = o["brightness"] * 2.55
    ig = 1.0 / o["gamma"]
    lut = []
    for i in range(256):
        x = min(255.0, max(0.0, f * (i - 128) + 128 + bright))
        lut.append(255 if x >= 240 else round(255 * (x / 255) ** ig))
    gray = gray.point(lut)
    if o["sharpen"]:
        gray = gray.filter(ImageFilter.UnsharpMask(radius=1.6, percent=int(o["sharpen"]), threshold=2))
    return place(dither(gray, o["dither"]), o["align"])


TONE_KEYS = ("dither", "gamma", "brightness", "contrast", "sharpen", "invert")


def image_options(b, path):
    return {
        "width": _num(b, "width", 100, path, 10, 100),
        "align": _choice(b, "align", "center", path, ALIGNS),
        "dither": _choice(b, "dither", "fs", path, ("fs", "atkinson", "bayer", "threshold")),
        "gamma": _num(b, "gamma", 1.4, path, 0.3, 3.0),
        "brightness": _num(b, "brightness", 0, path, -100, 100),
        "contrast": _num(b, "contrast", 0, path, -100, 100),
        "sharpen": _num(b, "sharpen", 120, path, 0, 500),
        "invert": _choice(b, "invert", "auto", path, ("auto", "on", "off")),
        "rotate": _flag(b, "rotate", False, path),
        "explicit_tone": any(k in b for k in TONE_KEYS),
    }


def fetch(url, path):
    if not url.startswith(("http://", "https://")):
        raise BadRequest(f"{path}.url: only http:// and https:// URLs are supported")
    req = urllib.request.Request(url, headers={"User-Agent": f"printgui/{VERSION} (home thermal printer)"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = r.read(MAX_FETCH + 1)
    except Exception as e:  # noqa: BLE001
        raise BadRequest(f"{path}.url: could not download ({e})")
    if len(data) > MAX_FETCH:
        raise BadRequest(f"{path}.url: file is larger than {MAX_FETCH >> 20} MB")
    return data


def open_image(raw, path):
    try:
        im = Image.open(io.BytesIO(raw))
        im.load()
        return im
    except Exception as e:  # noqa: BLE001
        raise BadRequest(f"{path}: not a readable image ({e})")


def block_image(b, path):
    _known_keys(b, path, {"type", "url", "base64", *TONE_KEYS, "width", "align", "rotate"})
    if ("url" in b) == ("base64" in b):
        raise BadRequest(f"{path}: give exactly one of 'url' or 'base64'")
    if "url" in b:
        raw = fetch(_text(b, "url", path), path)
    else:
        s = _text(b, "base64", path)
        try:
            raw = base64.b64decode(s.split(",", 1)[1] if s.startswith("data:") else s, validate=False)
        except Exception:  # noqa: BLE001
            raise BadRequest(f"{path}.base64: not valid base64")
    return photo_to_bw(flatten(open_image(raw, path)), image_options(b, path))


BLOCKS = {
    "text": block_text,
    "heading": lambda b, p: block_text(b, p, heading=True),
    "image": block_image,
    "qr": block_qr,
    "table": block_table,
    "rule": block_rule,
    "space": block_space,
}
DOC_KEYS = {"blocks", "copies", "cut", "gap_mm", "idempotency_key", "source", "wait"}


def parse_document(doc):
    """JSON document -> (1-bit image, job options). Raises BadRequest with a precise message."""
    if not isinstance(doc, dict):
        raise BadRequest("body: expected a JSON object with a 'blocks' array")
    _known_keys(doc, "body", DOC_KEYS)
    blocks = doc.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        raise BadRequest("blocks: expected a non-empty array")
    if len(blocks) > MAX_BLOCKS:
        raise BadRequest(f"blocks: at most {MAX_BLOCKS} blocks per job")
    images = []
    for i, b in enumerate(blocks):
        path = f"blocks[{i}]"
        if not isinstance(b, dict):
            raise BadRequest(f"{path}: expected an object")
        t = b.get("type")
        if t not in BLOCKS:
            raise BadRequest(f"{path}.type: expected one of {', '.join(BLOCKS)}, got {json.dumps(t)}")
        images.append(BLOCKS[t](b, path))
    gap = round(_num(doc, "gap_mm", 3, "body", 0, 50) * DOTS_PER_MM)
    bw = stack(images, gap)
    key = doc.get("idempotency_key")
    if key is not None and (not isinstance(key, str) or not 1 <= len(key) <= 200):
        raise BadRequest("body.idempotency_key: expected a string of 1..200 characters")
    src = doc.get("source")
    if src is not None and not isinstance(src, str):
        raise BadRequest("body.source: expected a string")
    return bw, {
        "copies": _num(doc, "copies", 1, "body", 1, 20, integer=True),
        "cut": _flag(doc, "cut", True, "body"),
        "wait": _flag(doc, "wait", True, "body"),
        "idempotency_key": key,
        "source": src,
    }


NUM_KEYS = {"size", "gamma", "brightness", "contrast", "sharpen", "width"}
BOOL_KEYS = {"bold", "inverse", "rotate"}


def raw_to_document(body, ctype, q):
    """A raw image or text body + query parameters -> a one-block document."""
    block = {}
    for k, v in q.items():
        if k in ("copies", "cut", "wait", "idempotency_key", "source", "preview", "gap_mm"):
            continue
        if k in NUM_KEYS:
            try:
                block[k] = float(v)
            except ValueError:
                raise BadRequest(f"query.{k}: expected a number")
        elif k in BOOL_KEYS:
            block[k] = truthy(v)
        else:
            block[k] = v
    if ctype.startswith("text/"):
        block.update(type="text", text=body.decode("utf-8", "replace"))
        block.setdefault("text", " ")
        bw = block_text(block, "query")
    else:
        gray = flatten(open_image(body, "body"))
        if is_bilevel(gray) and gray.width == DOTS and not any(k in block for k in TONE_KEYS):
            bw = to_bw(gray)  # the GUI sends exactly what it previewed: print dot for dot
        else:
            block["type"] = "image"
            _known_keys(block, "query", {"type", *TONE_KEYS, "width", "align", "rotate"})
            bw = photo_to_bw(gray, image_options(block, "query"))
    return bw, {
        "copies": clamp_int(q.get("copies"), 1, 20, 1),
        "cut": truthy(q.get("cut"), True),
        "wait": truthy(q.get("wait"), True),
        "idempotency_key": q.get("idempotency_key"),
        "source": q.get("source"),
    }


# ---------------------------------------------------------------- ESC/POS transport

def chunks(bw, lines=STRIP):
    """Yield (escpos_bytes, darkness 0..1) per `lines` lines of the image."""
    w = bw.width
    xb = (w + 7) // 8
    ink = ImageOps.invert(bw.convert("L"))  # black dot -> 255 -> bit 1
    for y in range(0, bw.height, lines):
        part = ink.crop((0, y, w, min(bw.height, y + lines)))
        dark = ImageStat.Stat(part).mean[0] / 255
        h = part.height
        if MODE == "column":  # ESC * 33: 24-dot bands, 3 bytes per column, MSB on top
            data = bytearray()
            for by in range(0, h, 24):
                band = part.crop((0, by, w, by + 24))  # past the end pads with 0 = no ink
                data += b"\x1b*\x21" + bytes((w & 255, w >> 8))
                data += band.transpose(TRANSPOSE).convert("1", dither=NO_DITHER).tobytes() + b"\n"
            yield bytes(data), dark
        else:  # GS v 0: raster bit image
            bits = part.convert("1", dither=NO_DITHER).tobytes()
            yield b"\x1dv0\x00" + bytes((xb & 255, xb >> 8, h & 255, h >> 8)) + bits, dark


def unacked(s):
    """Bytes the printer has not acknowledged yet (Linux SIOCOUTQ)."""
    try:
        return struct.unpack("i", fcntl.ioctl(s.fileno(), termios.TIOCOUTQ, b"\0\0\0\0"))[0]
    except OSError:
        return 0


def drain(s):
    """Read whatever the printer sent us (status bytes). Unread input turns close() into a
    TCP reset, and a reset makes the printer drop the rest of the job, including the cut."""
    while select.select([s], [], [], 0)[0]:
        try:
            if not s.recv(4096):
                return
        except OSError:
            return


def nudge(s, until):
    """This printer's network board hands bytes to the print engine only when new data comes
    in. While the head is still busy, the end of a job (incl. the cut) stays on the board until
    the next job arrives. Keep feeding NUL bytes (ignored by ESC/POS) until the head is done."""
    while time.time() < until:
        try:
            s.sendall(b"\x00")
        except OSError:
            return
        drain(s)
        time.sleep(0.2)


def close_when_done(s, timeout):
    end = time.time() + timeout
    while unacked(s) > 0 and time.time() < end:
        drain(s)
        time.sleep(0.05)
    drain(s)
    try:
        s.shutdown(socket.SHUT_WR)
        end = time.time() + 2
        while time.time() < end and select.select([s], [], [], 0.2)[0]:
            if not s.recv(4096):
                break
    except OSError:
        pass


def feed(s, bw, speed):
    if speed <= 0:  # stream: sendall blocks while the printer's buffer is full
        for data, _ in chunks(bw):
            s.sendall(data)
            drain(s)
        return
    lines = 24 if MODE == "column" else 8
    step = lines / (DOTS_PER_MM * speed)
    due = time.monotonic()
    for data, _ in chunks(bw, lines):  # steady trickle: the head prints at ~speed and stays cooler
        s.sendall(data)
        drain(s)
        due += step
        time.sleep(max(0.0, due - time.monotonic()))


def send_sections(sections, copies=1, cut=True):
    """sections: [(bw_image, speed_mm_s, bytes_before, bytes_after)] printed as one receipt."""
    lines = sum(sec[0].height for sec in sections) * copies
    t0 = time.time()
    with socket.create_connection((PRINTER_HOST, PRINTER_PORT), timeout=10) as s:
        s.settimeout(300)
        for n in range(copies):
            s.sendall(b"\x1b@")  # reset: clears any half-parsed state
            time.sleep(0.3)
            if MODE == "column":
                s.sendall(b"\x1b3\x18")  # line spacing = 24 dots
            for bw, speed, before, after in sections:
                if before:
                    s.sendall(before)
                feed(s, bw, speed)
                if after:
                    s.sendall(after)
            if MODE == "column":
                s.sendall(b"\x1b2")
            s.sendall(b"\x1dVB\x00" if cut else b"\x1bd\x04")  # feed to cutter + cut | feed to tear bar
            if n + 1 < copies:
                time.sleep(1.0)
        nudge(s, max(time.time(), t0 + lines / (DOTS_PER_MM * MIN_SPEED)) + NUDGE_SECONDS)
        close_when_done(s, timeout=30 + lines / (DOTS_PER_MM * 15))
    return time.time() - t0


def cut_now():
    t0 = time.time()
    with socket.create_connection((PRINTER_HOST, PRINTER_PORT), timeout=10) as s:
        s.settimeout(30)
        s.sendall(b"\x1dVB\x00")
        nudge(s, time.time() + NUDGE_SECONDS)
        close_when_done(s, timeout=10)
    return time.time() - t0


def detail_patch(h=168):
    """Left: dithered gradient (bands, dot gain). Right: 1-dot lines and small type (blur)."""
    half = DOTS // 2
    im = Image.new("L", (DOTS, h), 255)
    row = bytes(255 - round(255 * x / (half - 1)) for x in range(half))
    im.paste(Image.frombytes("L", (half, h), row * h).convert("1").convert("L"), (0, 0))
    d = ImageDraw.Draw(im)
    x0 = half + 14
    for y in range(2, 62, 4):
        d.line((x0, y, x0 + 118, y), fill=0)
    for x in range(x0 + 134, DOTS - 2, 4):
        d.line((x, 2, x, 61), fill=0)
    d.text((x0, 72), "Aa Ёё 0123456789", font=load_font("sans", False, 18), fill=0)
    d.text((x0, 100), "small text, 13 dots", font=load_font("sans", False, 13), fill=0)
    d.text((x0, 124), "Bold 26", font=load_font("sans", True, 26), fill=0)
    return to_bw(im, 160)


def gray_wedge():
    """11 flat steps 0..100 % black, dithered: shows where dark tones merge on this paper."""
    steps, step_w = 11, DOTS // 11
    wedge = Image.new("L", (DOTS, 72), 255)
    d = ImageDraw.Draw(wedge)
    for k in range(steps):
        d.rectangle((k * step_w, 0, (k + 1) * step_w - 1, 71), fill=255 - round(255 * k / 10))
    nums = Image.new("L", (DOTS, 28), 255)
    d = ImageDraw.Draw(nums)
    f = load_font("sans", False, 18)
    for k in range(steps):
        d.text((k * step_w + step_w / 2, 14), str(k * 10), font=f, fill=0, anchor="mm")
    return [(wedge.convert("1"), SPEED, b"", b""), (to_bw(nums, 160), SPEED, b"", b"")]


def test_sheet():
    """Calibration strip: one detail patch per feed speed / printer command, labelled."""
    def label(text, size=24):
        return render_text(text, size=size, bold=True)

    reset = b"\x1b@" + (b"\x1b3\x18" if MODE == "column" else b"")
    variants = [  # (letter, caption, speed mm/s, bytes before, bytes after)
        ("A", "stream, full speed (PRINT_SPEED=0)", 0, b"", b""),
        ("B", "PRINT_SPEED=80", 80, b"", b""),
        ("C", "PRINT_SPEED=50", 50, b"", b""),
        ("D", "PRINT_SPEED=30", 30, b"", b""),
        ("E", "stream + Epson speed command 1", 0, b"\x1d(K\x02\x00\x32\x01", reset),
        ("F", "stream + Epson density -3", 0, b"\x1d(K\x02\x00\x31\xfd", reset),
    ]
    patch = detail_patch()
    out = [(label("printgui test strip", 30), 0, b"", b""), (blank(12), 0, b"", b"")]
    for letter, caption, speed, before, after in variants:
        out += [(label(f"{letter}. {caption}"), 0, b"", b""), (blank(6), 0, b"", b""),
                (patch, speed, before, after), (blank(20), 0, b"", b"")]
    out += [(label("Gray scale, % black"), 0, b"", b""), (blank(6), 0, b"", b"")] + gray_wedge()
    return out


# ---------------------------------------------------------------- job queue

JOBS = deque(maxlen=200)
JOB_BY_ID = {}
IDEMPOTENT = {}
JOB_QUEUE = queue.Queue()
HIST_LOCK = threading.Lock()


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(t)) if t else None


def public(job):
    out = {k: v for k, v in job.items() if not k.startswith("_")}
    out["created"], out["started"], out["finished"] = iso(job["_t"]), iso(job.get("_ts")), iso(job.get("_tf"))
    return out


def paper_last_hour():
    cutoff = time.time() - 3600
    with HIST_LOCK:
        return sum(j["mm"] * j["copies"] for j in JOBS if j["_t"] >= cutoff and j["status"] != "error")


def enqueue(kind, sections, mm, copies, cut, source, key):
    if key:
        with HIST_LOCK:
            old = IDEMPOTENT.get(key)
        if old and old["_t"] > time.time() - 86400:
            return old, True
    if PAPER_MM_PER_HOUR and kind == "print" and paper_last_hour() + mm * copies > PAPER_MM_PER_HOUR:
        raise PermissionError(f"paper limit: more than {PAPER_MM_PER_HOUR} mm in the last hour "
                              f"(PAPER_MM_PER_HOUR); try later")
    job = {"id": uuid.uuid4().hex[:12], "kind": kind, "status": "queued", "source": source, "mm": mm,
           "copies": copies, "cut": cut, "seconds": None, "error": None, "idempotency_key": key,
           "_t": time.time(), "_sections": sections, "_done": threading.Event()}
    with HIST_LOCK:
        JOBS.append(job)
        JOB_BY_ID[job["id"]] = job
        if key:
            IDEMPOTENT[key] = job
        if len(JOB_BY_ID) > 2 * JOBS.maxlen:
            keep = {j["id"] for j in JOBS}
            for k in [k for k in JOB_BY_ID if k not in keep]:
                del JOB_BY_ID[k]
            for k in [k for k, j in IDEMPOTENT.items() if j["id"] not in keep]:
                del IDEMPOTENT[k]
    JOB_QUEUE.put(job)
    return job, False


def worker():
    while True:
        job = JOB_QUEUE.get()
        job["status"], job["_ts"] = "printing", time.time()
        try:
            with PRINT_LOCK:
                if job["kind"] == "cut":
                    secs = cut_now()
                else:
                    secs = send_sections(job["_sections"], job["copies"], job["cut"])
            job["status"], job["seconds"] = "done", round(secs, 1)
        except OSError as e:
            job["status"] = "error"
            job["error"] = f"printer {PRINTER_HOST}:{PRINTER_PORT} did not respond ({e}); is it on and online?"
        except Exception as e:  # noqa: BLE001 - never let the worker die
            job["status"], job["error"] = "error", f"{type(e).__name__}: {e}"
        job["_tf"] = time.time()
        job.pop("_sections", None)
        print(f"job {job['id']} {job['kind']} {job['status']} {job['mm']} mm x{job['copies']} "
              f"from {job['source']}" + (f": {job['error']}" if job["error"] else ""), flush=True)
        try:  # history first, then wake the caller: a restart right after the answer loses nothing
            with open(JOB_LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps(public(job), ensure_ascii=False) + "\n")
        except OSError:
            pass
        job["_done"].set()


def load_history():
    try:
        with open(JOB_LOG, encoding="utf-8") as f:
            lines = f.readlines()[-JOBS.maxlen:]
    except OSError:
        return
    for ln in lines:
        try:
            j = json.loads(ln)
            ts = {k: time.mktime(time.strptime(j[k][:19], "%Y-%m-%dT%H:%M:%S")) if j.get(k) else None
                  for k in ("created", "started", "finished")}
        except (ValueError, KeyError, TypeError):
            continue
        if not ts["created"]:
            continue
        j = {k: v for k, v in j.items() if k not in ("created", "started", "finished", "duplicate", "ok")}
        j.update(_t=ts["created"], _ts=ts["started"], _tf=ts["finished"], _done=threading.Event())
        j["_done"].set()
        JOBS.append(j)
        JOB_BY_ID[j["id"]] = j
        if j.get("idempotency_key"):
            IDEMPOTENT[j["idempotency_key"]] = j


def probe_printer():
    if not PRINT_LOCK.acquire(blocking=False):
        return True, True  # printing right now
    try:
        with socket.create_connection((PRINTER_HOST, PRINTER_PORT), timeout=1.5):
            return True, False
    except OSError:
        return False, False
    finally:
        PRINT_LOCK.release()


def status():
    online, busy = probe_printer()
    return {
        "version": VERSION, "printer": f"{PRINTER_HOST}:{PRINTER_PORT}", "online": online,
        "busy": busy or not JOB_QUEUE.empty(), "queue": JOB_QUEUE.qsize(),
        "dots": DOTS, "dots_per_mm": DOTS_PER_MM, "print_width_mm": round(DOTS / DOTS_PER_MM, 1),
        "mode": MODE, "speed": SPEED, "max_mm": MAX_MM, "paper_mm_per_hour": PAPER_MM_PER_HOUR,
        "paper_used_last_hour_mm": paper_last_hour(), "fonts": [k for k in FONT_FILES if font_path(k)],
        "qr": qr_available(), "block_types": list(BLOCKS), "friends": friends_status(),
    }


def wait_for(job, wait, timeout=600):
    if wait:
        job["_done"].wait(timeout)
    return public(job)


# ---------------------------------------------------------------- friends (optional)

try:
    from friends import FriendError, Friends
except ImportError as _e:  # python3-cryptography missing: everything else still works
    Friends, _FRIENDS_IMPORT_ERROR = None, str(_e)

    class FriendError(Exception):
        status = 400

FRIENDS = None
FRIENDS_OFF_REASON = "sending to friends is off: set RELAY_URL (see docs/friends.md)"

INVITE_TEXT = {
    "en": ("Print to me", "Scan the code with your phone camera and write to me from the phone. "
                          "With a printer of your own: in printgui open Friends, Add a friend, and paste the link.",
           "For one person, valid until {date}."),
    "ru": ("Печатай мне", "Наведи камеру телефона на код и пиши мне прямо с телефона. "
                          "Если у тебя свой принтер: в printgui открой «Друзья» → «Добавить друга» и вставь ссылку.",
           "Для одного человека, действует до {date}."),
}


class PrinterBridge:
    """What the friends module needs from the printer side."""

    @property
    def dpm(self):
        return DOTS_PER_MM

    def png(self, bw):
        return png_bytes(bw)

    def bw_from_png(self, data):
        im = open_image(data, "message")
        if im.width > 4000 or im.height > 40000:
            raise BadRequest("message: the picture is too large")
        gray = flatten(im)
        if not is_bilevel(gray):
            return photo_to_bw(gray, image_options({}, "message"))
        if gray.width > DOTS:  # sent from a wider printer: shrink to fit
            gray = gray.resize((DOTS, max(1, round(gray.height * DOTS / gray.width))), LANCZOS)
        return place(to_bw(gray), "center")

    def card(self, title, subtitle):
        return stack([render_text(title, size=30, bold=True), render_text(subtitle, size=20),
                      block_rule({"type": "rule", "style": "dashed"}, "card")], 6)

    def print(self, images, source):
        bw = stack(images, 16)
        try:
            job, _ = enqueue("print", [(bw, SPEED, b"", b"")], round(bw.height / DOTS_PER_MM), 1, True, source, None)
        except PermissionError as e:
            return {"status": "error", "error": str(e)}
        return wait_for(job, True)


def invite_card(link, expires, lang):
    t = INVITE_TEXT.get(lang, INVITE_TEXT["en"])
    date = time.strftime("%d.%m.%Y", time.localtime(expires))
    qr = block_qr({"type": "qr", "data": link, "size_mm": min(50, DOTS / DOTS_PER_MM), "error_correction": "L"}, "invite")
    return stack([render_text("✉ " + t[0], size=40, bold=True, align="center"),
                  render_text(FRIENDS.name, size=28, align="center"), qr,
                  render_text(t[1], size=22, align="center"),
                  render_text(t[2].format(date=date), size=20, align="center")], 12)


def friends_status():
    return FRIENDS.summary() if FRIENDS else {"enabled": False, "reason": FRIENDS_OFF_REASON}


def start_friends():
    global FRIENDS, FRIENDS_OFF_REASON
    if not RELAY_URL:
        return
    if Friends is None:
        FRIENDS_OFF_REASON = f"sending to friends needs the python3-cryptography package ({_FRIENDS_IMPORT_ERROR})"
        print("printgui: " + FRIENDS_OFF_REASON, flush=True)
        return
    FRIENDS = Friends(STATE_DIR, RELAY_URL, FRIEND_NAME or socket.gethostname(), PrinterBridge(),
                      quiet=FRIENDS_QUIET, mm_per_day=FRIENDS_MM_PER_DAY, max_mm=FRIENDS_MAX_MM,
                      print_connect=FRIENDS_PRINT_CONNECT, poll_wait=FRIENDS_POLL_WAIT, version=VERSION,
                      log=lambda m: print(m, flush=True))
    FRIENDS.start()


# ---------------------------------------------------------------- schemas, docs

def build_schemas():
    align = {"type": "string", "enum": list(ALIGNS)}
    font = {"type": "string", "enum": list(FAMILIES), "default": "sans"}
    text_props = {
        "text": {"type": "string", "description": "UTF-8 text, Cyrillic is fine; \\n starts a new line, long lines wrap"},
        "size": {"type": "integer", "minimum": 10, "maximum": 200, "description": "font size in dots (8 dots = 1 mm)"},
        "font": font, "bold": {"type": "boolean"}, "align": align,
        "inverse": {"type": "boolean", "default": False, "description": "white text on a black bar"},
    }

    def block(name, desc, props, required):
        return {"type": "object", "title": name, "description": desc, "additionalProperties": False,
                "required": ["type", *required], "properties": {"type": {"const": name}, **props}}

    blocks = [
        block("heading", "Large bold centred text (defaults: size 44, bold, center).", text_props, ["text"]),
        block("text", "Paragraph text (defaults: size 28, sans, left).", text_props, ["text"]),
        block("table", "Receipt-style rows: label on the left, value right-aligned, dotted leader between.", {
            "rows": {"type": "array", "minItems": 1, "items": {
                "type": "array", "minItems": 1, "maxItems": 2, "items": {"type": ["string", "number"]}},
                "description": "[[label, value], ...]"},
            "size": {"type": "integer", "minimum": 10, "maximum": 120, "default": 26},
            "font": font, "bold": {"type": "boolean", "default": False},
            "leader": {"type": "boolean", "default": True}}, ["rows"]),
        block("image", "Photo or graphic, converted to 1-bit dots. Give exactly one of url or base64.", {
            "url": {"type": "string", "description": "http(s) URL the print server downloads"},
            "base64": {"type": "string", "description": "image bytes as base64 or a data: URL"},
            "width": {"type": "number", "minimum": 10, "maximum": 100, "default": 100, "description": "percent of the 72 mm print width"},
            "align": align,
            "dither": {"type": "string", "enum": ["fs", "atkinson", "bayer", "threshold"], "default": "fs",
                       "description": "fs = smooth photos, atkinson = lighter/crisper, bayer = pattern, threshold = logos/text"},
            "gamma": {"type": "number", "minimum": 0.3, "maximum": 3, "default": 1.4, "description": ">1 lightens midtones"},
            "brightness": {"type": "number", "minimum": -100, "maximum": 100, "default": 0},
            "contrast": {"type": "number", "minimum": -100, "maximum": 100, "default": 0},
            "sharpen": {"type": "number", "minimum": 0, "maximum": 500, "default": 120},
            "invert": {"type": "string", "enum": ["auto", "on", "off"], "default": "auto", "description": "auto inverts dark backgrounds"},
            "rotate": {"type": "boolean", "default": False, "description": "turn a landscape picture 90 degrees to run along the paper"},
        }, []),
        block("qr", "QR code.", {
            "data": {"type": "string", "description": "text or URL to encode"},
            "size_mm": {"type": "number", "minimum": 10, "maximum": round(DOTS / DOTS_PER_MM), "default": 40},
            "error_correction": {"type": "string", "enum": ["L", "M", "Q", "H"], "default": "M"},
            "align": align, "caption": {"type": "string", "description": "small text under the code"}}, ["data"]),
        block("rule", "Horizontal line.", {
            "style": {"type": "string", "enum": ["solid", "dashed", "dotted"], "default": "solid"},
            "thickness": {"type": "integer", "minimum": 1, "maximum": 16, "default": 2}}, []),
        block("space", "Empty paper.", {"mm": {"type": "number", "minimum": 1, "maximum": 200, "default": 5}}, []),
    ]
    document = {
        "type": "object", "additionalProperties": False, "required": ["blocks"],
        "description": (f"A receipt for the 80 mm thermal printer: blocks printed top to bottom on a "
                        f"{DOTS / DOTS_PER_MM:g} mm wide print area ({DOTS} dots, {DOTS_PER_MM:g} dots per mm)."),
        "properties": {
            "blocks": {"type": "array", "minItems": 1, "maxItems": MAX_BLOCKS, "items": {"oneOf": blocks}},
            "copies": {"type": "integer", "minimum": 1, "maximum": 20, "default": 1},
            "cut": {"type": "boolean", "default": True, "description": "cut the paper after printing"},
            "gap_mm": {"type": "number", "minimum": 0, "maximum": 50, "default": 3, "description": "space between blocks"},
            "idempotency_key": {"type": "string", "maxLength": 200,
                                "description": "repeat-safe: the same key within 24 h returns the first job instead of printing again"},
            "source": {"type": "string", "description": "who is printing, shown in the job history"},
            "wait": {"type": "boolean", "default": True, "description": "false: return 202 at once and poll /api/v1/jobs/{id}"},
        },
    }
    job = {"type": "object", "properties": {
        "id": {"type": "string"}, "kind": {"type": "string", "enum": ["print", "test", "cut"]},
        "status": {"type": "string", "enum": ["queued", "printing", "done", "error"]},
        "source": {"type": ["string", "null"]}, "mm": {"type": "integer"}, "copies": {"type": "integer"},
        "cut": {"type": "boolean"}, "seconds": {"type": ["number", "null"]}, "error": {"type": ["string", "null"]},
        "idempotency_key": {"type": ["string", "null"]}, "duplicate": {"type": "boolean"},
        "created": {"type": "string"}, "started": {"type": ["string", "null"]}, "finished": {"type": ["string", "null"]},
        "ok": {"type": "boolean"}}}
    return document, job


DOCUMENT_SCHEMA, JOB_SCHEMA = build_schemas()


def openapi(host):
    err = {"description": "error", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}}
    job_resp = {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Job"}}}}
    body = {"required": True, "content": {
        "application/json": {"schema": {"$ref": "#/components/schemas/Document"}},
        "image/*": {"schema": {"type": "string", "format": "binary",
                               "description": "raw photo; options as query parameters (same names as the image block)"}},
        "text/plain": {"schema": {"type": "string",
                                  "description": "raw text; options as query parameters (same names as the text block)"}}}}
    return {
        "openapi": "3.1.0",
        "info": {"title": "printgui thermal printer API", "version": VERSION,
                 "description": "Print receipts on the home 80 mm ESC/POS printer. Read /api/v1/guide first."},
        "servers": [{"url": f"http://{host}"}],
        "paths": {
            "/api/v1/print": {"post": {
                "operationId": "printReceipt", "summary": "Print a receipt (waits until printed unless wait=false)",
                "requestBody": body,
                "responses": {"200": {"description": "printed", **job_resp}, "202": {"description": "queued (wait=false)", **job_resp},
                              "400": err, "413": err, "429": err, "502": err}}},
            "/api/v1/preview": {"post": {
                "operationId": "previewReceipt", "summary": "Render without printing",
                "requestBody": body,
                "responses": {"200": {"description": "the exact 1-bit image that would be printed",
                                      "content": {"image/png": {"schema": {"type": "string", "format": "binary"}}}},
                              "400": err}}},
            "/api/v1/status": {"get": {"operationId": "printerStatus", "summary": "Printer, queue, limits",
                                       "responses": {"200": {"description": "status", "content": {"application/json": {
                                           "schema": {"type": "object"}}}}}}},
            "/api/v1/jobs": {"get": {"operationId": "listJobs", "summary": "Recent jobs, newest first",
                                     "parameters": [{"name": "limit", "in": "query", "schema": {"type": "integer", "default": 20}}],
                                     "responses": {"200": {"description": "jobs", "content": {"application/json": {"schema": {
                                         "type": "object", "properties": {"jobs": {"type": "array", "items": {"$ref": "#/components/schemas/Job"}}}}}}}}}},
            "/api/v1/jobs/{id}": {"get": {"operationId": "getJob", "summary": "One job",
                                          "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "string"}}],
                                          "responses": {"200": {"description": "job", **job_resp}, "404": err}}},
            "/api/v1/friends": {"get": {"operationId": "listFriends", "summary": "Printer friends you can send to",
                                        "responses": {"200": {"description": "friends", "content": {"application/json": {
                                            "schema": {"type": "object"}}}}, "409": err}}},
            "/api/v1/friends/{friend}/send": {"post": {
                "operationId": "sendToFriend", "summary": "Print a receipt on a friend's printer (end-to-end encrypted)",
                "parameters": [{"name": "friend", "in": "path", "required": True, "schema": {"type": "string"},
                                "description": "the friend's name or id"}],
                "requestBody": body,
                "responses": {"200": {"description": "sent to the friend's relay", "content": {"application/json": {
                    "schema": {"type": "object"}}}}, "400": err, "404": err, "409": err, "502": err}}},
            "/api/v1/messages": {"get": {"operationId": "listMessages", "summary": "Sent and received messages",
                                         "parameters": [{"name": "limit", "in": "query", "schema": {"type": "integer", "default": 50}}],
                                         "responses": {"200": {"description": "messages", "content": {"application/json": {
                                             "schema": {"type": "object"}}}}, "409": err}}},
            "/api/v1/cut": {"post": {"operationId": "cutPaper", "summary": "Feed and cut now",
                                     "responses": {"200": {"description": "cut", **job_resp}, "502": err}}},
            "/api/v1/test": {"post": {"operationId": "printTestStrip", "summary": "Print the calibration strip (about 19 cm)",
                                      "responses": {"200": {"description": "printed", **job_resp}, "502": err}}},
        },
        "components": {"schemas": {
            "Document": DOCUMENT_SCHEMA, "Job": JOB_SCHEMA,
            "Error": {"type": "object", "properties": {"ok": {"const": False}, "error": {"type": "string"}}}}},
    }


GUIDE = """# printgui API

A thermal receipt printer (ESC/POS). Print area: {w:g} mm = {dots} dots wide, {dpm:g} dots per mm.
Paper is real and limited: keep receipts short, preview first when the layout matters.

Base URL: http://{host}{auth}

## Print a receipt

POST /api/v1/print with a JSON document. Blocks are printed top to bottom.

```json
{{
  "source": "monitoring-agent",
  "idempotency_key": "disk-alert-nas-01-2026-12-12",
  "blocks": [
    {{"type": "heading", "text": "Disk almost full"}},
    {{"type": "table", "rows": [["Server", "nas-01"], ["Volume", "/data"], ["Used", "91 %"]]}},
    {{"type": "rule", "style": "dashed"}},
    {{"type": "text", "text": "Clean up before tonight.", "size": 24}},
    {{"type": "qr", "data": "https://example.com/alerts/42", "size_mm": 30, "caption": "alert 42"}}
  ]
}}
```

curl:  curl -H 'Content-Type: application/json' --data @receipt.json http://{host}/api/v1/print

Response (after the paper is out): {{"ok": true, "id": "...", "status": "done", "mm": 74, "seconds": 4.1, ...}}

### Blocks
| type | required | options |
|---|---|---|
| heading | text | size (44), font sans/serif/mono, bold (true), align (center), inverse |
| text | text | size (28 dots; {dpm:g} dots = 1 mm), font, bold, align left/center/right, inverse (white on black) |
| table | rows [[label, value], ...] | size (26), font, bold, leader (dotted line, true) |
| image | url or base64 | width % (100), align, dither fs/atkinson/bayer/threshold, gamma (1.4), brightness, contrast, sharpen (120), invert auto/on/off, rotate |
| qr | data | size_mm (40), error_correction L/M/Q/H, align, caption |
| rule | | style solid/dashed/dotted, thickness (2 dots) |
| space | | mm (5) |

Text can use any script the DejaVu fonts cover (Latin, Cyrillic, Greek, ...); long lines wrap.
Document options: copies (1..20), cut (true), gap_mm between blocks (3), idempotency_key, source, wait (true).
Unknown fields are rejected with a message that says what to fix.

## Other calls
- POST /api/v1/preview  same body, returns the PNG that would be printed (dot for dot). Costs no paper.
- POST /api/v1/print with a raw body also works: Content-Type image/jpeg|png (photo, options as query
  parameters, e.g. ?dither=atkinson&gamma=1.8&rotate=true) or text/plain (?size=32&align=center).
- GET  /api/v1/status   printer online/busy, queue length, paper limits, fonts, block types
- GET  /api/v1/jobs?limit=20,  GET /api/v1/jobs/<id>
- POST /api/v1/cut      feed and cut now
- wait=false (in the JSON or as ?wait=false): returns 202 with the job id at once; poll /api/v1/jobs/<id>
- GET  /api/v1/openapi.json   OpenAPI 3.1 spec for tool-calling frameworks

## MCP
Streamable HTTP endpoint: http://{host}/mcp
Tools: print_receipt, preview_receipt (returns the image), printer_status, cut_paper, list_jobs.
Claude Code:  claude mcp add --transport http printer http://{host}/mcp

## Friends: print on someone else's printer
When the server has RELAY_URL set, receipts can go to friends' printers, end-to-end encrypted.
Friendship is made in the GUI with an invitation code; agents only send.
- GET  /api/v1/friends            who you can send to (name, id)
- POST /api/v1/friends/<name or id>/send   same body as /api/v1/print (JSON document, image or text)
- GET  /api/v1/messages           sent and received messages with their status
MCP tools: list_friends, send_to_friend. The friend's printer adds a header with your name and the time,
and holds messages during their quiet hours.

## Limits and errors
- One job at most {max_mm} mm; all jobs together at most {per_hour} mm per hour (HTTP 429 above that).
- Errors are JSON: {{"ok": false, "error": "blocks[2].size: 300 is out of range, allowed 10..200"}}.
- HTTP 502: the printer did not answer (off, no paper, offline). Nothing was printed.
- Retrying after a timeout? Send the same idempotency_key and nothing prints twice.
"""


def guide(host):
    auth = ("\n\nAuthentication: send the header  Authorization: Bearer <token>  with every POST and with "
            "GET /api/v1/jobs." if API_TOKEN else "")
    return GUIDE.format(host=host, w=DOTS / DOTS_PER_MM, dots=DOTS, dpm=DOTS_PER_MM, auth=auth,
                        max_mm=MAX_MM, per_hour=PAPER_MM_PER_HOUR or "unlimited")


# ---------------------------------------------------------------- MCP (Streamable HTTP, stateless)

MCP_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
MCP_TOOLS = [
    {"name": "print_receipt", "title": "Print a receipt",
     "description": ("Print on the home 80 mm thermal printer. Build the receipt from blocks: heading, text, "
                     "table (label/value rows), image (url or base64), qr, rule, space. Paper is real: keep it "
                     "short and call preview_receipt first when the layout matters. Waits until the paper is out "
                     "and returns the job. Use idempotency_key when you might retry."),
     "inputSchema": {**DOCUMENT_SCHEMA, "properties": {k: v for k, v in DOCUMENT_SCHEMA["properties"].items() if k != "wait"}}},
    {"name": "preview_receipt", "title": "Preview a receipt",
     "description": "Render a receipt exactly as it would print (1-bit PNG) without using paper. Same input as print_receipt.",
     "inputSchema": {**DOCUMENT_SCHEMA, "properties": {k: v for k, v in DOCUMENT_SCHEMA["properties"].items()
                                                       if k in ("blocks", "gap_mm")}}},
    {"name": "printer_status", "title": "Printer status",
     "description": "Is the printer online, is it busy, queue length, paper limits, available fonts and block types.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "cut_paper", "title": "Cut paper", "description": "Feed the paper to the cutter and cut it now.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "list_jobs", "title": "Recent print jobs", "description": "Recent print jobs, newest first.",
     "inputSchema": {"type": "object", "additionalProperties": False,
                     "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 10}}}},
    {"name": "list_friends", "title": "Printer friends",
     "description": "People whose printers you can send receipts to (only when friends are turned on).",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "send_to_friend", "title": "Send a receipt to a friend's printer",
     "description": ("Print a receipt on a friend's printer, end-to-end encrypted through the relay. Same blocks as "
                     "print_receipt. 'friend' is the friend's name or id from list_friends. Their printer adds a "
                     "header with your name and the time; at night it waits until morning."),
     "inputSchema": {"type": "object", "additionalProperties": False, "required": ["friend", "blocks"],
                     "properties": {"friend": {"type": "string"},
                                    "blocks": DOCUMENT_SCHEMA["properties"]["blocks"],
                                    "gap_mm": DOCUMENT_SCHEMA["properties"]["gap_mm"]}}},
]


def png_bytes(bw):
    out = io.BytesIO()
    bw.save(out, "PNG")
    return out.getvalue()


def mcp_text(obj, error=False):
    text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}], "isError": error}


def mcp_call(name, args, source):
    if not isinstance(args, dict):
        return mcp_text("arguments must be an object", True)
    try:
        if name == "printer_status":
            return mcp_text(status())
        if name == "list_jobs":
            limit = clamp_int(args.get("limit"), 1, 200, 10)
            with HIST_LOCK:
                jobs = [public(j) for j in reversed(JOBS)][:limit]
            return mcp_text({"jobs": jobs})
        if name == "cut_paper":
            job, _ = enqueue("cut", None, 0, 1, True, source, None)
            j = wait_for(job, True)
            return mcp_text(j, j["status"] == "error")
        if name in ("list_friends", "send_to_friend"):
            if not FRIENDS:
                return mcp_text(FRIENDS_OFF_REASON, True)
            if name == "list_friends":
                return mcp_text({"me": FRIENDS.summary(), "friends": FRIENDS.friends()})
            bw, _ = parse_document({k: v for k, v in args.items() if k in ("blocks", "gap_mm")})
            if round(bw.height / DOTS_PER_MM) > MAX_MM:
                return mcp_text(f"too long, the limit is {MAX_MM} mm", True)
            return mcp_text(FRIENDS.send(str(args.get("friend", "")), bw))
        if name in ("print_receipt", "preview_receipt"):
            doc = dict(args)
            doc.pop("wait", None)
            bw, o = parse_document(doc)
            mm = round(bw.height / DOTS_PER_MM)
            if name == "preview_receipt":
                return {"content": [
                    {"type": "image", "data": base64.b64encode(png_bytes(bw)).decode(), "mimeType": "image/png"},
                    {"type": "text", "text": f"{mm} mm of paper, {DOTS} dots wide. Nothing was printed."}],
                    "isError": False}
            if mm > MAX_MM:
                return mcp_text(f"too long: {mm} mm, the limit is {MAX_MM} mm", True)
            job, dup = enqueue("print", [(bw, SPEED, b"", b"")], mm, o["copies"], o["cut"],
                               o["source"] or source, o["idempotency_key"])
            j = wait_for(job, True)
            j["duplicate"] = dup
            return mcp_text(j, j["status"] == "error")
        return mcp_text(f"unknown tool {name}", True)
    except (BadRequest, PermissionError, FriendError) as e:
        return mcp_text(str(e), True)


def mcp_handle(msg, source):
    """One JSON-RPC message -> response dict, or None for notifications."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or "method" not in msg:
        return {"jsonrpc": "2.0", "id": msg.get("id") if isinstance(msg, dict) else None,
                "error": {"code": -32600, "message": "invalid request"}}
    mid, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
    if mid is None:  # notification (initialized, cancelled, ...)
        return None
    if method == "initialize":
        asked = params.get("protocolVersion")
        result = {"protocolVersion": asked if asked in MCP_VERSIONS else MCP_VERSIONS[0],
                  "capabilities": {"tools": {"listChanged": False}},
                  "serverInfo": {"name": "printgui", "title": "Home thermal printer", "version": VERSION},
                  "instructions": ("Thermal receipt printer. Compose receipts from blocks; preview_receipt "
                                   "costs no paper, print_receipt uses real paper. Text can use any script the "
                                   "DejaVu fonts cover (Latin, Cyrillic, Greek, ...).")}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": MCP_TOOLS}
    elif method == "tools/call":
        result = mcp_call(params.get("name"), params.get("arguments") or {}, source)
    elif method in ("resources/list", "prompts/list"):
        result = {method.split("/")[0]: []}
    else:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = f"printgui/{VERSION}"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # quiet: jobs are logged by the worker
        pass

    def reply(self, code, body, ctype, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, code, obj):
        self.reply(code, json.dumps(obj, ensure_ascii=False, indent=None).encode(),
                   "application/json; charset=utf-8", {"Cache-Control": "no-store"})

    def fail(self, code, msg):
        self.json(code, {"ok": False, "error": msg})

    def host(self):
        return self.headers.get("Host") or f"{LISTEN_ADDR}:{LISTEN_PORT}"

    def authorized(self):
        if not API_TOKEN:
            return True
        h = self.headers.get("Authorization", "")
        tok = h[7:].strip() if h[:7].lower() == "bearer " else self.headers.get("X-API-Token", "")
        return hmac.compare_digest(tok.encode(), API_TOKEN.encode())

    def deny(self):
        self.close_connection = True  # body left unread
        self.reply(401, json.dumps({"ok": False, "error": "missing or wrong API token: send "
                                    "'Authorization: Bearer <token>'"}).encode(),
                   "application/json; charset=utf-8", {"WWW-Authenticate": "Bearer"})

    def source(self):
        return self.headers.get("X-Source") or f"{self.client_address[0]}"

    def body(self):
        n = clamp_int(self.headers.get("Content-Length"), 0, 1 << 40, 0)
        if n > MAX_UPLOAD:
            self.close_connection = True  # body left unread
            raise BadRequest(f"body is larger than {MAX_UPLOAD >> 20} MB")
        return self.rfile.read(n) if n else b""

    # ---- GET
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        u = urlparse(self.path)
        path = u.path.rstrip("/") or "/"
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        if path in ("/", "/index.html"):
            with open(os.path.join(STATIC, "index.html"), "rb") as f:
                return self.reply(200, f.read(), "text/html; charset=utf-8", {"Cache-Control": "no-store"})
        if path.startswith("/fonts/") and path.endswith(".ttf") and font_path(path[7:-4]):
            with open(font_path(path[7:-4]), "rb") as f:
                return self.reply(200, f.read(), "font/ttf", {"Cache-Control": "max-age=86400"})
        if path in ("/api/status", "/api/v1/status"):
            return self.json(200, status())
        if path.startswith(("/api/v1/jobs", "/api/v1/friends", "/api/v1/messages")) and not self.authorized():
            return self.deny()
        if path == "/api/v1/friends":
            return self.json(200, {**friends_status(), "friends": FRIENDS.friends() if FRIENDS else []})
        if path == "/api/v1/messages":
            if not FRIENDS:
                return self.fail(409, FRIENDS_OFF_REASON)
            return self.json(200, {"messages": FRIENDS.messages(clamp_int(q.get("limit"), 1, 300, 50))})
        if path.startswith("/api/v1/messages/") and path.endswith(".png"):
            png = FRIENDS.message_png(path.rsplit("/", 1)[1][:-4]) if FRIENDS else None
            return self.reply(200, png, "image/png", {"Cache-Control": "max-age=86400"}) if png else \
                self.fail(404, "no such message")
        if path == "/api/v1/jobs":
            limit = clamp_int(q.get("limit"), 1, 200, 20)
            with HIST_LOCK:
                jobs = [public(j) for j in reversed(JOBS)][:limit]
            return self.json(200, {"jobs": jobs})
        if path.startswith("/api/v1/jobs/"):
            with HIST_LOCK:
                job = JOB_BY_ID.get(path.rsplit("/", 1)[1])
            return self.json(200, public(job)) if job else self.fail(404, "no such job")
        if path == "/api/v1/openapi.json":
            return self.json(200, openapi(self.host()))
        if path in ("/api/v1/guide", "/llms.txt", "/api", "/api/v1"):
            return self.reply(200, guide(self.host()).encode(), "text/markdown; charset=utf-8")
        if path == "/mcp":
            return self.reply(405, b"", "text/plain", {"Allow": "POST"})
        return self.fail(404, "no such page; see /api/v1/guide")

    # ---- POST
    def do_POST(self):
        u = urlparse(self.path)
        path = u.path.rstrip("/")
        q = {k: v[-1] for k, v in parse_qs(u.query).items()}
        if not self.authorized():
            return self.deny()
        try:
            if path == "/mcp":
                return self.post_mcp()
            if path in ("/api/cut", "/api/v1/cut"):
                self.body()
                return self.run_job("cut", None, 0, 1, True, None, True)
            if path in ("/api/test", "/api/v1/test"):
                self.body()
                sections = test_sheet()
                mm = round(sum(sec[0].height for sec in sections) / DOTS_PER_MM)
                return self.run_job("test", sections, mm, 1, True, None, True)
            if path.startswith(("/api/v1/friends", "/api/v1/messages")):
                return self.post_friends(path, q)
            if path not in ("/api/print", "/api/v1/print", "/api/v1/preview"):
                return self.fail(404, "no such endpoint; see /api/v1/guide")
            bw, o = self.document(q)
            if path == "/api/v1/preview" or truthy(q.get("preview")):
                return self.reply(200, png_bytes(bw), "image/png", {"Cache-Control": "no-store",
                                                                    "X-Paper-Mm": str(round(bw.height / DOTS_PER_MM))})
            mm = round(bw.height / DOTS_PER_MM)
            if mm > MAX_MM:
                return self.fail(413, f"too long: {mm} mm, the limit is {MAX_MM} mm")
            return self.run_job("print", [(bw, SPEED, b"", b"")], mm, o["copies"], o["cut"],
                                o["idempotency_key"], o["wait"], o["source"])
        except BadRequest as e:
            return self.fail(400, str(e))

    def document(self, q):
        """The request body (JSON document, image or text) -> (1-bit image, options)."""
        body = self.body()
        if not body:
            raise BadRequest("empty body: send a JSON document, an image or text")
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype == "application/json":
            try:
                doc = json.loads(body)
            except ValueError as e:
                raise BadRequest(f"body: invalid JSON ({e})")
            return parse_document(doc)
        return raw_to_document(body, ctype, q)

    def read_json(self):
        try:
            data = json.loads(self.body() or b"{}")
        except ValueError as e:
            raise BadRequest(f"body: invalid JSON ({e})")
        if not isinstance(data, dict):
            raise BadRequest("body: expected a JSON object")
        return data

    def post_friends(self, path, q):
        if not FRIENDS:
            self.body()
            return self.fail(409, FRIENDS_OFF_REASON)
        parts = path.split("/")  # ['', 'api', 'v1', 'friends'|'messages', <id>, <action>]
        try:
            if path == "/api/v1/friends/invite":
                self.body()
                return self.json(200, {"ok": True, **FRIENDS.create_invite()})
            if path == "/api/v1/friends/invite/print":
                self.body()
                inv = FRIENDS.create_invite()
                card = invite_card(inv["link"], inv["expires"], q.get("lang", "en"))
                try:
                    job, _ = enqueue("print", [(card, SPEED, b"", b"")], round(card.height / DOTS_PER_MM), 1, True,
                                     self.source(), None)
                except PermissionError as e:
                    return self.fail(429, str(e))
                j = wait_for(job, True)
                return self.json(200 if j["status"] == "done" else 502, {"ok": j["status"] == "done", **inv, "job": j})
            if path == "/api/v1/friends/accept":
                return self.json(200, {"ok": True, "friend": FRIENDS.accept_invite(self.read_json().get("code", ""))})
            if path == "/api/v1/friends/name":
                return self.json(200, {"ok": True, "name": FRIENDS.set_name(self.read_json().get("name", ""))})
            if len(parts) == 6 and parts[3] == "friends" and parts[5] == "remove":
                self.body()
                return self.json(200, {"ok": True, "removed": FRIENDS.remove(unquote(parts[4]))})
            if len(parts) == 6 and parts[3] == "friends" and parts[5] == "send":
                bw, _ = self.document(q)
                if round(bw.height / DOTS_PER_MM) > MAX_MM:
                    return self.fail(413, f"too long, the limit is {MAX_MM} mm")
                return self.json(200, {"ok": True, "message": FRIENDS.send(unquote(parts[4]), bw)})
            if len(parts) == 6 and parts[3] == "messages" and parts[5] == "print":
                self.body()
                rec = FRIENDS.print_message(parts[4])
                return self.json(200 if rec["status"] == "printed" else 502, {"ok": rec["status"] == "printed", "message": rec})
            return self.fail(404, "no such endpoint; see /api/v1/guide")
        except FriendError as e:
            return self.fail(getattr(e, "status", 400), str(e))

    def run_job(self, kind, sections, mm, copies, cut, key, wait, source=None):
        try:
            job, dup = enqueue(kind, sections, mm, copies, cut, source or self.source(), key)
        except PermissionError as e:
            return self.fail(429, str(e))
        j = wait_for(job, wait)
        j["duplicate"] = dup
        if j["status"] == "error":
            return self.json(502, {"ok": False, **j})
        return self.json(200 if j["status"] == "done" else 202, {"ok": True, **j})

    def post_mcp(self):
        try:
            msg = json.loads(self.body() or b"null")
        except ValueError:
            return self.json(400, {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
        src = "mcp " + (self.headers.get("X-Source") or self.client_address[0])
        if isinstance(msg, list):
            out = [r for r in (mcp_handle(m, src) for m in msg) if r is not None]
        else:
            out = mcp_handle(msg, src)
        if out is None or out == []:
            return self.reply(202, b"", "text/plain")
        return self.json(200, out)


def main():
    import argparse
    global PRINTER_HOST, PRINTER_PORT, LISTEN_ADDR, LISTEN_PORT, SPEED
    ap = argparse.ArgumentParser(
        prog="printgui", description="Web GUI, HTTP API and MCP server for an ESC/POS network thermal printer. "
                                     "Every option can also be set as an environment variable (in brackets).")
    ap.add_argument("--printer", default=PRINTER_HOST, help="printer IP address or host name (PRINTER_HOST)")
    ap.add_argument("--printer-port", type=int, default=PRINTER_PORT, help="raw TCP port (PRINTER_PORT, 9100)")
    ap.add_argument("--listen", default=LISTEN_ADDR, help="address to listen on (LISTEN_ADDR, 0.0.0.0)")
    ap.add_argument("--port", type=int, default=LISTEN_PORT, help="HTTP port (LISTEN_PORT, 8077)")
    ap.add_argument("--speed", type=float, default=SPEED, help="feed speed in mm/s, 0 = full (PRINT_SPEED)")
    ap.add_argument("--version", action="version", version=f"printgui {VERSION}")
    a = ap.parse_args()
    PRINTER_HOST, PRINTER_PORT, LISTEN_ADDR, LISTEN_PORT, SPEED = a.printer, a.printer_port, a.listen, a.port, a.speed
    if not PRINTER_HOST:
        sys.exit("printgui: tell me where the printer is: --printer 192.168.1.50 (or PRINTER_HOST=...)")
    load_history()
    threading.Thread(target=worker, daemon=True).start()
    start_friends()
    srv = ThreadingHTTPServer((LISTEN_ADDR, LISTEN_PORT), Handler)
    srv.daemon_threads = True
    print(f"printgui {VERSION} on http://{LISTEN_ADDR}:{LISTEN_PORT}/ -> {PRINTER_HOST}:{PRINTER_PORT} "
          f"({DOTS} dots, {MODE}, speed {SPEED:g} mm/s, qr {'yes' if qr_available() else 'no'}, "
          f"token {'on' if API_TOKEN else 'off'}, friends {'via ' + RELAY_URL if FRIENDS else 'off'})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
