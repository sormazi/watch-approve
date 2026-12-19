#!/usr/bin/env python3
"""Generate watch/icon.png: a 117x117 RGBA PNG with a solid green circle.

Uses only the Python standard library (struct + zlib), so there is no image
library or pip install required. Run this once before packaging the watch app:

    python3 scripts/make_icon.py
"""

import os
import struct
import zlib

SIZE = 117
CENTER = (SIZE - 1) / 2.0
RADIUS = 55.0
CIRCLE_COLOR = (34, 197, 94, 255)  # Approve green, opaque
TRANSPARENT = (0, 0, 0, 0)

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_PATH = os.path.join(PROJECT_ROOT, "watch", "icon.png")


def png_chunk(chunk_type, data):
    """Build one PNG chunk: length, type, data, CRC32(type + data)."""
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return (
        struct.pack(">I", len(data))
        + chunk_type
        + data
        + struct.pack(">I", crc)
    )


def make_circle_png(size, radius, color):
    """Return the bytes of an RGBA PNG containing a solid filled circle."""
    rows = []
    for y in range(size):
        # Filter type 0 (None) followed by RGBA pixels for this scanline.
        row = bytearray([0])
        dy = y - CENTER
        for x in range(size):
            dx = x - CENTER
            if (dx * dx + dy * dy) <= (radius * radius):
                row.extend(color)
            else:
                row.extend(TRANSPARENT)
        rows.append(bytes(row))

    raw_image = b"".join(rows)

    # 8-bit depth, color type 6 (RGBA), no interlace, standard filters/compression.
    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    idat = zlib.compress(raw_image, 9)

    signature = b"\x89PNG\r\n\x1a\n"
    return (
        signature
        + png_chunk(b"IHDR", ihdr)
        + png_chunk(b"IDAT", idat)
        + png_chunk(b"IEND", b"")
    )


def main():
    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    png_bytes = make_circle_png(SIZE, RADIUS, CIRCLE_COLOR)
    with open(OUTPUT_PATH, "wb") as handle:
        handle.write(png_bytes)
    print("Wrote %s (%dx%d PNG, %d bytes)" % (OUTPUT_PATH, SIZE, SIZE, len(png_bytes)))


if __name__ == "__main__":
    main()
