"""Where a card's quads, meshes and masks lie on the frame.

Points are in pixels of the 1440p screen. A mesh's points have their own units, and its matrix maps
them onto the screen. `scale` converts from the screen to the frame, or to a finer grid than the
frame.
"""

import math

lazy import numpy as np
lazy import rasterizer


# The screen the display list places everything on.
SCREEN = (2560, 1440)

# A region is filled at this many times the frame's size and averaged down to smooth its edge.
SUPER = 4


def corner_map(corners):
    """Returns how to get a point's coordinates between three corners, which stand for (0, 0),
    (1, 0) and (0, 1). The first value is the first corner, which is subtracted from the point. The
    second is the matrix that turns the result into the coordinates."""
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
    """A quad on the frame. `corners` are the points on the screen where the quad's coordinates are
    (0, 0), (1, 0) and (0, 1). A quad in perspective also has the point for (1, 1), and its
    coordinates are interpolated like on a GPU."""
    points = np.asarray(corners, np.float64) * scale
    if len(points) == 4:
        return rasterizer.Shape.quad(points, [0, 0], np.linalg.inv(square_to_quad(points)))
    outline = np.vstack([points, points[1] + points[2] - points[0]])
    return rasterizer.Shape.quad(outline, *corner_map(points))


def part_of_quad(corners: list, part: list) -> list:
    """The corners of a part of a quad. `part` has the left, bottom, width and height of that part
    as shares of the quad."""
    origin, right, up = np.array(corners)
    across, along = right - origin, up - origin
    left, bottom, width, height = part
    start = origin + left * across + bottom * along
    return [start, start + width * across, start + height * along]


class Mesh:
    """A flat mesh from the display list. The texture coordinates and vertex alphas of its triangles
    are collected once and shared by all of its draws. A mesh that a Spine skeleton moves has no
    points of its own, because each draw passes them in."""

    def __init__(self, mesh: dict):
        self.points = np.asarray(mesh.get("points", []), np.float64)
        self.faces = np.asarray(mesh["faces"])
        coords = np.asarray(mesh["coords"], np.float64)[np.asarray(mesh["face_coords"])]
        alphas = np.ones(self.faces.shape)
        if "alphas" in mesh:
            alphas = np.asarray(mesh["alphas"], np.float64)[self.faces]
        self.reads = np.concatenate([coords, alphas[..., None]], axis=2)

    def shape(self, matrix: list, scale: float, points: list | None = None) -> rasterizer.Shape:
        """The mesh on the frame. `matrix` maps the mesh's units onto the 1440p screen, and `points`
        replace the mesh's own points if given."""
        matrix = np.asarray(matrix, np.float64) * scale
        points = self.points if points is None else np.asarray(points, np.float64)
        placed = points @ matrix[:, :2].T + matrix[:, 2]
        corners = placed[self.faces]
        edges = corners[:, 1:] - corners[:, :1]
        areas = np.linalg.det(edges)
        # Leaves out triangles with almost no area, like a GPU does. Metatron's dots have such
        # triangles at first, while they are still scaled to almost nothing.
        solid = np.abs(areas) >= 1e-12
        return rasterizer.Shape.mesh(
            placed,
            corners[solid],
            np.sign(areas[solid]),
            np.linalg.inv(edges[solid].swapaxes(1, 2)),
            self.reads[solid],
        )


def first_center(positions, size: int):
    """Returns the first pixel whose center is at or past each position on an axis."""
    return np.clip(np.ceil(positions - 0.5), 0, size).astype(np.int64)


def fill_rings(rings: list, width: int, height: int, scale: float):
    """How much of each pixel the rings cover, filled even-odd. A ring is a flat list of x and y."""
    edges = []
    for ring in rings:
        points = np.reshape(ring, (-1, 2)) * scale * SUPER
        edges.append(np.concatenate([points, np.roll(points, -1, axis=0)], axis=1))
    edges = np.concatenate(edges)
    edges = edges[edges[:, 1] != edges[:, 3]]
    # Finds the rows that each edge crosses. A row counts if its center is between the edge's two y
    # values or right on the smaller one.
    tall, wide = height * SUPER, width * SUPER
    first = first_center(np.minimum(edges[:, 1], edges[:, 3]), tall)
    last = first_center(np.maximum(edges[:, 1], edges[:, 3]), tall)
    counts = last - first
    crossed = np.repeat(np.arange(len(edges)), counts)
    starts = np.cumsum(counts) - counts
    rows = first[crossed] + np.arange(len(crossed)) - starts[crossed]
    x0, y0, x1, y1 = edges[crossed].T
    x = x0 + (rows + 0.5 - y0) * (x1 - x0) / (y1 - y0)
    # Each crossing switches the fill between outside and inside, starting at the first pixel whose
    # center is at the crossing or to the right of it.
    columns = first_center(x, wide)

    # Only the box around the crossings is filled, widened to whole pixels of the frame.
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
