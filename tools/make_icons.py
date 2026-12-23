"""Draws the app icon (a loaded barbell) as PNG files in static/. Run: /usr/bin/python3 tools/make_icons.py"""
import os
import struct
import zlib

STATIC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")
BLUE, WHITE, YELLOW, STEEL = (23, 70, 199), (255, 255, 255), (255, 194, 26), (174, 194, 245)
# x, y, width, height, corner radius, colour on a 100 x 100 canvas; no transparency, iOS rounds the corners itself.
SHAPES = [(9, 46.5, 82, 7, 3.5, STEEL),
          (16, 34, 8.5, 32, 3, YELLOW), (75.5, 34, 8.5, 32, 3, YELLOW),
          (27, 24, 12, 52, 3.5, WHITE), (61, 24, 12, 52, 3.5, WHITE)]


def cover(px, py, shape, scale):
    """How much of the pixel the rounded rectangle covers, 0-1."""
    x, y, w, h, r, _ = shape
    dx, dy = abs(px - x - w / 2) - w / 2 + r, abs(py - y - h / 2) - h / 2 + r
    dist = (max(dx, 0) ** 2 + max(dy, 0) ** 2) ** .5 + min(max(dx, dy), 0) - r
    return max(0, min(1, .5 - dist * scale))


def draw(size, path):
    scale, rows = size / 100, []
    for j in range(size):
        row = bytearray(b"\0")
        for i in range(size):
            c = BLUE
            for s in SHAPES:
                a = cover((i + .5) / scale, (j + .5) / scale, s, scale)
                if a:
                    c = tuple(o + (n - o) * a for o, n in zip(c, s[5]))
            row += bytes(round(v) for v in c)
        rows.append(bytes(row))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


for name, size in (("apple-touch-icon", 180), ("icon-192", 192), ("icon-512", 512)):
    draw(size, os.path.join(STATIC, name + ".png"))
