"""Where a card's quads, meshes and masks lie on the frame.

Points come in pixels of the 1440p screen, and `scale` takes them to the frame.
"""

import math

lazy import numpy as np
lazy import rasterizer


# The screen the display list places everything on.
SCREEN = (2560, 1440)

# A region is filled at this many times the frame's size and averaged down to smooth its edge.
SUPER = 4


def corner_map(corners):
    """The first of three corners that stand for (0, 0), (1, 0) and (0, 1), and the matrix that maps
    a point's offset from it to where the point lies between them."""
    origin, across, up = corners
    return origin.tolist(), np.linalg.inv(np.column_stack([across - origin, up - origin]))


def square_to_quad(points):
    """The projective map from (0, 0), (1, 0), (0, 1) and (1, 1) to the four points."""
    rows = []
    targets = []
    for (u, v), (x, y) in zip([(0, 0), (1, 0), (0, 1), (1, 1)], points, strict=True):
        rows.append([u, v, 1, 0, 0, 0, -u * x, -v * x])
        rows.append([0, 0, 0, u, v, 1, -u * y, -v * y])
        targets += [x, y]
    entries = np.linalg.solve(rows, targets)
    return np.append(entries, 1).reshape(3, 3)


def quad(corners: list, scale: float) -> rasterizer.Shape:
    """A quad from the screen points of the coordinates (0, 0), (1, 0) and (0, 1), and of (1, 1) as
    well for one in perspective, which is interpolated as a GPU does."""
    points = np.asarray(corners, np.float64) * scale
    if len(points) == 4:
        return rasterizer.Shape.quad(points, [0, 0], np.linalg.inv(square_to_quad(points)))
    outline = np.vstack([points, points[1] + points[2] - points[0]])
    return rasterizer.Shape.quad(outline, *corner_map(points))


def part_of_quad(corners: list, part: list) -> list:
    """The corners of a part of a quad, given as its left, bottom, width and height."""
    origin, right, up = np.array(corners)
    across, along = right - origin, up - origin
    left, bottom, width, height = part
    start = origin + left * across + bottom * along
    return [start, start + width * across, start + height * along]


class Mesh:
    """A flat mesh as the display list has it, with its triangles' texture coordinates and vertex
    alphas gathered once for all of its draws. A mesh that a Spine skeleton moves has no points of
    its own."""

    def __init__(self, mesh: dict):
        self.points = np.asarray(mesh.get("points", []), np.float64)
        self.faces = np.asarray(mesh["faces"])
        coords = np.asarray(mesh["coords"], np.float64)[np.asarray(mesh["face_coords"])]
        alphas = np.ones(self.faces.shape)
        if "alphas" in mesh:
            alphas = np.asarray(mesh["alphas"], np.float64)[self.faces]
        self.reads = np.concatenate([coords, alphas[..., None]], axis=2)

    def shape(self, matrix: list, scale: float, points: list | None = None) -> rasterizer.Shape:
        """The mesh on the frame. `matrix` maps its units onto the 1440p screen, and `points` take
        the place of its own."""
        matrix = np.asarray(matrix, np.float64) * scale
        points = self.points if points is None else np.asarray(points, np.float64)
        placed = points @ matrix[:, :2].T + matrix[:, 2]
        corners = placed[self.faces]
        edges = corners[:, 1:] - corners[:, :1]
        areas = np.linalg.det(edges)
        # A Spine bone scaled to nothing leaves triangles of no area, and a GPU skips them.
        solid = np.abs(areas) >= 1e-12
        return rasterizer.Shape.mesh(
            placed,
            corners[solid],
            np.sign(areas[solid]),
            np.linalg.inv(edges[solid].swapaxes(1, 2)),
            self.reads[solid],
        )


def first_center(positions, size: int):
    """The first pixel of an axis whose center lies at or past each position."""
    return np.clip(np.ceil(positions - 0.5), 0, size).astype(np.int64)


def fill_rings(rings: list, width: int, height: int, scale: float):
    """How much of each pixel the rings cover, filled even-odd. A ring is a flat list of x and y."""
    edges = []
    for ring in rings:
        points = np.reshape(ring, (-1, 2)) * scale * SUPER
        edges.append(np.concatenate([points, np.roll(points, -1, axis=0)], axis=1))
    edges = np.concatenate(edges)
    edges = edges[edges[:, 1] != edges[:, 3]]
    # An edge crosses the rows whose centers lie at or past its smaller y and before its larger y.
    tall, wide = height * SUPER, width * SUPER
    first = first_center(np.minimum(edges[:, 1], edges[:, 3]), tall)
    last = first_center(np.maximum(edges[:, 1], edges[:, 3]), tall)
    counts = last - first
    crossed = np.repeat(np.arange(len(edges)), counts)
    starts = np.cumsum(counts) - counts
    rows = first[crossed] + np.arange(len(crossed)) - starts[crossed]
    x0, y0, x1, y1 = edges[crossed].T
    x = x0 + (rows + 0.5 - y0) * (x1 - x0) / (y1 - y0)
    # A crossing toggles every pixel whose center lies right of it.
    columns = first_center(x, wide)

    # Only the box round the crossings is filled, widened to whole pixels of the frame.
    top = rows.min() // SUPER
    bottom = rows.max() // SUPER + 1
    left = columns.min() // SUPER
    right = math.ceil(columns.max() / SUPER)
    toggles = np.zeros(((bottom - top) * SUPER, (right - left) * SUPER + 1), np.uint8)
    np.add.at(toggles, (rows - top * SUPER, columns - left * SUPER), 1)
    inside = np.bitwise_xor.accumulate(toggles[:, :-1] & 1, axis=1)
    blocks = inside.reshape(bottom - top, SUPER, right - left, SUPER)
    out = np.zeros((height, width), np.float32)
    out[top:bottom, left:right] = blocks.sum(axis=(1, 3), dtype=np.uint8) / SUPER**2
    return out
