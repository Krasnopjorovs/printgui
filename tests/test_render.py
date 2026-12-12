"""Rendering and validation, in process (no printer, no HTTP)."""
import base64

import pytest
from PIL import Image, ImageDraw

import server
from conftest import png


def photo(w=640, h=400):
    im = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(im)
    for x in range(w):
        d.line((x, 0, x, h), fill=(x * 255 // w, 120, 255 - x * 255 // w))
    d.ellipse((w // 3, h // 4, w // 2, h // 2), fill=(250, 250, 250))
    return im


ALL_BLOCKS = [
    {"type": "heading", "text": "Disk almost full"},
    {"type": "text", "text": "Привет, принтер. Γειά σου. " * 5, "size": 24, "align": "center"},
    {"type": "text", "text": "ALERT", "inverse": True, "bold": True},
    {"type": "table", "rows": [["Server", "nas-01"], ["Used", 91], ["A very long label " * 3, "value"],
                               ["Short", "A very long value that needs the whole width of the paper"]]},
    {"type": "image", "base64": base64.b64encode(png(photo())).decode(), "width": 60, "dither": "atkinson"},
    {"type": "image", "base64": "data:image/png;base64," + base64.b64encode(png(photo(200, 100))).decode(),
     "dither": "bayer", "rotate": True, "align": "left"},
    {"type": "qr", "data": "https://example.com/alerts/42", "size_mm": 30, "caption": "alert 42"},
    {"type": "rule", "style": "dashed"},
    {"type": "rule", "style": "dotted", "thickness": 4},
    {"type": "space", "mm": 4},
]


def test_every_block_type_renders_to_full_paper_width():
    bw, opts = server.parse_document({"blocks": ALL_BLOCKS, "copies": 2, "cut": False})
    assert bw.mode == "1" and bw.width == server.DOTS and bw.height > 500
    assert opts["copies"] == 2 and opts["cut"] is False and opts["wait"] is True


@pytest.mark.parametrize("method", ["fs", "atkinson", "bayer", "threshold"])
def test_dithers_keep_size_and_mix_black_and_white(method):
    gray = Image.linear_gradient("L").resize((200, 100))
    bw = server.dither(gray, method)
    assert bw.size == (200, 100) and bw.mode == "1"
    hist = bw.convert("L").histogram()
    assert hist[0] and hist[255] and not any(hist[1:255])


def test_black_and_white_logo_is_not_dithered():
    logo = Image.new("L", (300, 100), 255)
    ImageDraw.Draw(logo).rectangle((50, 20, 250, 80), fill=0)
    bw = server.photo_to_bw(logo, server.image_options({}, "t"))
    # a crisp rectangle stays one solid block: no dither speckles around it
    assert bw.convert("L").crop((10, 0, 40, 20)).getextrema() == (255, 255)


@pytest.mark.parametrize("doc, message", [
    ({}, "blocks: expected a non-empty array"),
    ({"blocks": []}, "blocks: expected a non-empty array"),
    ({"blocks": [{"type": "txt", "text": "x"}]}, "blocks[0].type: expected one of"),
    ({"blocks": [{"type": "text", "text": ""}]}, "blocks[0].text: expected a non-empty string"),
    ({"blocks": [{"type": "text", "text": "x", "size": 300}]}, "blocks[0].size: 300 is out of range"),
    ({"blocks": [{"type": "text", "text": "x", "fontsize": 20}]}, "unknown field(s) fontsize"),
    ({"blocks": [{"type": "text", "text": "x", "bold": "yes"}]}, "blocks[0].bold: expected true or false"),
    ({"blocks": [{"type": "image"}]}, "give exactly one of 'url' or 'base64'"),
    ({"blocks": [{"type": "image", "url": "file:///etc/passwd"}]}, "only http:// and https://"),
    ({"blocks": [{"type": "image", "base64": "aGVsbG8="}]}, "not a readable image"),
    ({"blocks": [{"type": "table", "rows": [["a", "b"], "c"]}]}, "blocks[0].rows[1]"),
    ({"blocks": [{"type": "qr", "data": "x" * 5000}]}, "too long for a QR code"),
    ({"blocks": [{"type": "rule", "style": "wavy"}]}, "blocks[0].style: expected one of solid, dashed, dotted"),
    ({"blocks": [{"type": "space", "mm": 0}]}, "blocks[0].mm: 0 is out of range"),
    ({"blocks": [{"type": "space"}], "copies": 50}, "body.copies: 50 is out of range"),
    ({"blocks": [{"type": "space"}], "colour": "red"}, "body: unknown field(s) colour"),
])
def test_bad_documents_get_a_message_that_says_what_to_fix(doc, message):
    with pytest.raises(server.BadRequest, match=None) as e:
        server.parse_document(doc)
    assert message in str(e.value)


def test_qr_code_is_readable():
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    bw, _ = server.parse_document({"blocks": [{"type": "qr", "data": "https://example.com/x?y=1", "size_mm": 30}]})
    framed = Image.new("L", (bw.width + 80, bw.height + 80), 255)
    framed.paste(bw.convert("L"), (40, 40))
    value, _, _ = cv2.QRCodeDetector().detectAndDecode(np.array(framed))
    assert value == "https://example.com/x?y=1"


def test_openapi_spec_is_valid():
    validator = pytest.importorskip("openapi_spec_validator")
    validator.validate(server.openapi("localhost:8077"))


def test_test_strip_builds():
    sections = server.test_sheet()
    assert sum(s[0].height for s in sections) > 100 * server.DOTS_PER_MM
