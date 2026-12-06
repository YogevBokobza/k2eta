"""Generate the CFS calibration model: a small tower that changes filament every band.

Writes one STL per colour to calibration/. Load them together in the slicer as one object
with multiple parts and give each part its own filament. Every band boundary is one filament
change, so one short print yields many timed changes while the logger is running.

Usage: py -3.12 tools/calibration_model.py [colours=2] [changes=20]

The colour order covers every change from one colour to another equally often, so each slot
is loaded after each other slot and every purge volume in the flush table gets used.
"""
import struct
import sys
from pathlib import Path

SIZE = 25.0  # mm, square footprint: small enough that the print is almost only filament changes
BAND = 0.4   # mm, two 0.2 mm layers per band so a band survives a different first-layer height

# Two triangles per box face, as corner indices into the 8 corners (bit 0 = x, 1 = y, 2 = z).
FACES = [(0, 2, 3), (0, 3, 1), (4, 5, 7), (4, 7, 6), (0, 1, 5), (0, 5, 4),
         (2, 6, 7), (2, 7, 3), (0, 4, 6), (0, 6, 2), (1, 3, 7), (1, 7, 5)]


def box(z0, z1):
    corners = [((i & 1) * SIZE, (i >> 1 & 1) * SIZE, z1 if i & 4 else z0) for i in range(8)]
    return [tuple(corners[i] for i in face) for face in FACES]


def write_stl(path, triangles):
    with open(path, "wb") as f:
        f.write(b"k2eta calibration".ljust(80, b"\0") + struct.pack("<I", len(triangles)))
        for a, b, c in triangles:
            u, v = [b[i] - a[i] for i in range(3)], [c[i] - a[i] for i in range(3)]
            n = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
            length = sum(x * x for x in n) ** 0.5
            # Real unit normals, not zeros: slicers built on admesh call a file ASCII when its first
            # bytes are all below 128, which zero normals and round coordinates like 60.0 produce.
            f.write(struct.pack("<12fH", *(x / length for x in n), *a, *b, *c, 0))


def circuit(colours):
    """Colour order that makes every change from one colour to another exactly once, ending where it began."""
    unused = {a: [b for b in range(colours) if b != a] for a in range(colours)}
    stack, order = [0], []
    while stack:  # Hierholzer's algorithm on the complete directed graph
        if unused[stack[-1]]:
            stack.append(unused[stack[-1]].pop(0))
        else:
            order.append(stack.pop())
    return order[::-1]


def main(colours=2, changes=20):
    out = Path(__file__).resolve().parent.parent / "calibration"
    out.mkdir(exist_ok=True)
    one = circuit(colours)
    assert len(set(zip(one, one[1:]))) == colours * (colours - 1)  # every ordered pair, once
    sequence = one[:1] + one[1:] * -(-changes // (len(one) - 1))  # whole circuits, at least `changes`
    parts = [[] for _ in range(colours)]
    for band, colour in enumerate(sequence):
        parts[colour] += box(round(band * BAND, 3), round((band + 1) * BAND, 3))
    for i, triangles in enumerate(parts, 1):
        write_stl(out / f"calibration_{colours}c_filament_{i}.stl", triangles)
    print(f"{colours} parts, {len(sequence) - 1} filament changes, "
          f"{SIZE:g} x {SIZE:g} x {len(sequence) * BAND:g} mm in {out}")
    print("filament order, bottom to top:", " ".join(str(c + 1) for c in sequence))


if __name__ == "__main__":
    main(*map(int, sys.argv[1:]))
