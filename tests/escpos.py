"""Decode the ESC/POS stream printgui sends back into an image, to compare with the preview."""
from PIL import Image


def decode(d):
    """Returns (PIL image mode L, {"resets": n, "cuts": n, "feeds": n})."""
    i, rows, width, info = 0, [], None, {"resets": 0, "cuts": 0, "feeds": 0}
    while i < len(d):
        if d[i:i + 2] == b"\x1b@":
            info["resets"] += 1
            i += 2
        elif d[i:i + 4] == b"\x1dv0\x00":
            xb, h = d[i + 4] | d[i + 5] << 8, d[i + 6] | d[i + 7] << 8
            i += 8
            for _ in range(h):
                rows.append(d[i:i + xb])
                i += xb
            width = xb * 8
        elif d[i:i + 3] == b"\x1b*\x21":
            w = d[i + 3] | d[i + 4] << 8
            i += 5
            cols = d[i:i + 3 * w]
            i += 3 * w
            band = [bytearray((w + 7) // 8) for _ in range(24)]
            for x in range(w):
                for k in range(3):
                    for bit in range(8):
                        if cols[3 * x + k] & (0x80 >> bit):
                            band[k * 8 + bit][x // 8] |= 0x80 >> (x % 8)
            rows += [bytes(b) for b in band]
            width = w
            if d[i:i + 1] == b"\n":
                i += 1
        elif d[i:i + 3] == b"\x1b3\x18":
            i += 3
        elif d[i:i + 2] == b"\x1b2":
            i += 2
        elif d[i:i + 4] == b"\x1dVB\x00":
            info["cuts"] += 1
            i += 4
        elif d[i:i + 3] == b"\x1bd\x04":
            info["feeds"] += 1
            i += 3
        elif d[i] == 0:  # NUL nudges after the job
            i += 1
        else:
            raise ValueError(f"unexpected byte {d[i]:#04x} at {i}")
    im = Image.frombytes("1", (width, len(rows)), b"".join(rows))
    return Image.eval(im.convert("L"), lambda v: 255 - v), info
