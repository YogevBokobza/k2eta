"""Generate the long single-colour test model: three stacked sections that move differently.

Bottom: a square block (long straight lines, the printer reaches full speed).
Middle: a round block (hundreds of short segments, acceleration-limited).
Top:    a grid of small pillars (short layers full of travel and retraction).

The logger times every layer, so comparing each section against the simulation shows which
kind of motion the simulation gets wrong on long prints.

Usage: py -3.12 tools/long_test_model.py [section_height_mm=12]
"""
import math
import sys
from pathlib import Path

from calibration_model import write_stl

SIZE = 60.0   # mm, footprint of the block sections
OVERLAP = 0.1  # mm, sections sink into the one below so the slicer joins them into one solid


def prism(polygon, z0, z1):
    """Triangles of a vertical prism over a convex polygon given counter-clockwise."""
    n = len(polygon)
    bottom = [(x, y, z0) for x, y in polygon]
    top = [(x, y, z1) for x, y in polygon]
    triangles = []
    for i in range(1, n - 1):
        triangles += [(bottom[0], bottom[i + 1], bottom[i]), (top[0], top[i], top[i + 1])]
    for i in range(n):
        j = (i + 1) % n
        triangles += [(bottom[i], bottom[j], top[j]), (bottom[i], top[j], top[i])]
    return triangles


def square(cx, cy, side):
    h = side / 2
    return [(cx - h, cy - h), (cx + h, cy - h), (cx + h, cy + h), (cx - h, cy + h)]


def main(height=12.0):
    c = SIZE / 2
    triangles = prism(square(c, c, SIZE), 0, height)
    circle = [(c + c * math.cos(2 * math.pi * i / 360), c + c * math.sin(2 * math.pi * i / 360)) for i in range(360)]
    triangles += prism(circle, height - OVERLAP, 2 * height)
    for ix in range(3):
        for iy in range(3):
            triangles += prism(square(c + (ix - 1) * 16, c + (iy - 1) * 16, 8), 2 * height - OVERLAP, 3 * height)
    out = Path(__file__).resolve().parent.parent / "calibration" / "long_test.stl"
    write_stl(out, triangles)
    print(f"{len(triangles)} triangles, {SIZE:g} x {SIZE:g} x {3 * height:g} mm in {out}")


if __name__ == "__main__":
    main(*map(float, sys.argv[1:]))
