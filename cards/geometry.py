"""Where a card's quads, meshes and masks lie on the frame.

A `size` is always (height, width) and a `box` (top, bottom, left, right), in pixels of the frame.
Points come in pixels of the 1440p screen, and `scale` takes them to the frame.
"""

import math

lazy import numpy as np

from cards.shaders import SCREEN


# A region is filled at this many times the frame's size and averaged down to smooth its edge.
SUPER = 4

# How many pixels of a draw are worked out at once.
STRIP = 1 << 20


def strips(size: tuple, fine: int) -> list[tuple]:
    """Cuts the frame into strips of about STRIP pixels, each given as (top, bottom).

    A strip's height is a multiple of `fine`, because every `fine` rows are later averaged into one
    row of the frame.
    """
    height, width = size
    tall = max(STRIP // width // fine, 1) * fine
    return [(top, min(top + tall, height)) for top in range(0, height, tall)]


def frame_box(points, size: tuple, rows: tuple | None = None) -> tuple | None:
    """The box the points span in the frame or in its strip `rows`, or None if they lie outside."""
    height, width = size
    top, bottom = rows or (0, height)
    x0, y0 = np.maximum(np.floor(points.min(axis=0)).astype(int), (0, top))
    x1 = min(math.ceil(points[:, 0].max()), width)
    y1 = min(math.ceil(points[:, 1].max()), bottom)
    if x0 >= x1 or y0 >= y1:
        return None
    return y0, y1, x0, x1


def pixel_centers(box: tuple):
    """The x of a box's columns and the y of its rows, shaped to broadcast over the box."""
    y0, y1, x0, x1 = box
    return np.arange(x0, x1) + 0.5, (np.arange(y0, y1) + 0.5)[:, None]


def screen_places(box: tuple, inside, scale: float):
    """The x and y of a layer's pixels on the screen, from 0 to 1 with y up."""
    x, y = np.broadcast_arrays(*pixel_centers(box))
    x = x[inside] / (SCREEN[0] * scale)
    y = 1 - y[inside] / (SCREEN[1] * scale)
    return np.stack([x, y]).astype(np.float32)


def between_corners(corners, x, y):
    """Where points lie between three corners that stand for (0, 0), (1, 0) and (0, 1)."""
    origin, across, up = corners
    x, y = x - origin[0], y - origin[1]
    inverse = np.linalg.inv(np.column_stack([across - origin, up - origin]))
    return inverse[0, 0] * x + inverse[0, 1] * y, inverse[1, 0] * x + inverse[1, 1] * y


def affine_coordinates(corners, box: tuple):
    return between_corners(corners, *pixel_centers(box))


def square_to_quad(points):
    """The projective map from (0, 0), (1, 0), (0, 1) and (1, 1) to the four points."""
    rows, targets = [], []
    for (u, v), (x, y) in zip([(0, 0), (1, 0), (0, 1), (1, 1)], points, strict=True):
        rows += [[u, v, 1, 0, 0, 0, -u * x, -v * x], [0, 0, 0, u, v, 1, -u * y, -v * y]]
        targets += [x, y]
    return np.append(np.linalg.solve(rows, targets), 1).reshape(3, 3)


def perspective_coordinates(corners, box: tuple):
    """`affine_coordinates` with a fourth corner for (1, 1), interpolated as a GPU does in
    perspective."""
    x, y = pixel_centers(box)
    inverse = np.linalg.inv(square_to_quad(corners))
    u, v, depth = (row[0] * x + row[1] * y + row[2] for row in inverse)
    return u / depth, v / depth


def quad_coordinates(corners: list, size: tuple, scale: float, rows: tuple | None = None):
    """A quad's box, a mask of the pixels it covers there and their u and v, or None if it lies
    outside the frame or its strip `rows`.

    `corners` are the screen points of the coordinates (0, 0), (1, 0) and (0, 1), and of (1, 1) as
    well for a quad in perspective.
    """
    points = np.asarray(corners, np.float64) * scale
    in_perspective = len(points) == 4
    outline = points
    if not in_perspective:
        outline = np.vstack([points, points[1] + points[2] - points[0]])
    box = frame_box(outline, size, rows)
    if box is None:
        return None
    coordinates = perspective_coordinates if in_perspective else affine_coordinates
    u, v = coordinates(points, box)
    inside = (u >= 0) & (u <= 1) & (v >= 0) & (v <= 1)
    return box, inside, u[inside].astype(np.float32), v[inside].astype(np.float32)


def part_of_quad(corners: list, part: list) -> list:
    """The corners of a part of a quad, given as its left, bottom, width and height."""
    origin, right, up = np.array(corners)
    across, along = right - origin, up - origin
    left, bottom, width, height = part
    start = origin + left * across + bottom * along
    return [start, start + width * across, start + height * along]


def nine_slice(t, near: float, far: float, sprite_near: float, sprite_far: float):
    """Where a 9-sliced sprite is read along one axis, at t from 0 to 1 across its rect. The borders
    are shares of the rect and of the sprite."""
    middle = sprite_near + (t - near) / (1 - near - far) * (1 - sprite_near - sprite_far)
    start, end = t / near * sprite_near, 1 - (1 - t) / far * sprite_far
    return np.select([t < near, t > 1 - far], [start, end], middle)


def smooth_mask(sample, mask: dict, box: tuple, inside, scale: float):
    """What a SmoothMask lets through at the pixels a draw covers, as the game's
    `UNITY_UI_SMOOTHMASK` programs give it with no soft edge.

    `corners` are the screen points of the mask rect's (0, 0), (1, 0) and (0, 1). `slice` has the
    borders of a 9-sliced mask (type 4), and `fill` is the share of the width shown from the left.
    """
    u, v = affine_coordinates(np.asarray(mask["corners"], np.float64) * scale, box)
    u, v = u[inside].astype(np.float32), v[inside].astype(np.float32)
    within = (u >= 0) & (u <= 1) & (v >= 0) & (v <= 1)
    if "fill" in mask:
        within &= u <= mask["fill"]
    if "slice" in mask:
        rect, border = mask["slice"]["rect"], mask["slice"]["sprite"]
        u = nine_slice(u, rect[0], rect[2], border[0], border[2])
        v = nine_slice(v, rect[1], rect[3], border[1], border[3])
    return np.where(within, sample(mask["texture"], u, v, 3), 0).astype(np.float32)


def averaged(box: tuple, inside, out, fine: int):
    """A draw's box, mask and output, averaged down from a grid `fine` times the frame's."""
    y0, y1, x0, x1 = box
    top, left = y0 // fine, x0 // fine
    bottom, right = -(-y1 // fine), -(-x1 // fine)
    grid = np.zeros(((bottom - top) * fine, (right - left) * fine, out.shape[1]), np.float32)
    grid[y0 - top * fine : y1 - top * fine, x0 - left * fine : x1 - left * fine][inside] = out
    # Plain sums give the same bits as numpy's mean over both axes and halve the time.
    pooled = grid[::fine, ::fine].copy()
    for cell in range(1, fine * fine):
        pooled += grid[cell // fine :: fine, cell % fine :: fine]
    pooled /= fine * fine
    return (
        (top, bottom, left, right),
        np.ones(pooled.shape[:2], bool),
        pooled.reshape(-1, out.shape[1]),
    )


def triangle_cover(corners, box: tuple):
    """Which pixels of a box a triangle covers. A pixel centered on an edge counts only for a top or
    left edge, because two triangles that share the edge would otherwise both draw it."""
    y0, y1, x0, x1 = box
    x, y = pixel_centers(box)
    turn = np.sign(np.linalg.det(corners[1:] - corners[0]))
    inside = np.ones((y1 - y0, x1 - x0), bool)
    for corner, following in zip(corners, np.roll(corners, -1, axis=0), strict=True):
        start, end, way = corner, following, turn
        # Both triangles on an edge have to work it out from the same end to agree to the last bit.
        if tuple(end) < tuple(start):
            start, end, way = following, corner, -turn
        across, down = end - start
        side = way * across * (y - start[1]) - way * down * (x - start[0])
        top_or_left = way * down < 0 or (down == 0 and way * across > 0)
        inside &= side >= 0 if top_or_left else side > 0
    return inside


def stack(layers: list[tuple], pixels, values, area: int) -> None:
    """Puts each of a triangle's pixels on the first layer that has nothing there yet. A layer is a
    mask of the box's `area` pixels and their u, v and alpha."""
    depth = 0
    while len(pixels):
        if depth == len(layers):
            layers.append((np.zeros(area, bool), np.empty((3, area), np.float32)))
        covered, reads = layers[depth]
        free = ~covered[pixels]
        covered[pixels[free]] = True
        reads[:, pixels[free]] = values[:, free]
        pixels, values = pixels[~free], values[:, ~free]
        depth += 1


def mesh_coordinates(
    mesh: dict, matrix: list, size: tuple, scale: float, rows: tuple | None = None
) -> list[tuple]:
    """A flat mesh's layers, each what `quad_coordinates` gives for a quad and the pixels' alpha.

    `matrix` maps the mesh's units onto the 1440p screen. The second layer holds what covers a pixel
    for the second time and so on, because a GPU blends every triangle onto the ones before it.
    """
    matrix = np.asarray(matrix, np.float64) * scale
    points = np.asarray(mesh["points"], np.float64) @ matrix[:, :2].T + matrix[:, 2]
    box = frame_box(points, size, rows)
    if box is None:
        return []
    y0, y1, x0, x1 = box
    coords = np.asarray(mesh["coords"], np.float64)
    alphas = np.asarray(mesh.get("alphas", np.ones(len(points))), np.float64)

    faces = np.asarray(mesh["faces"])
    triangles = points[faces]
    starts = np.maximum(np.floor(triangles.min(axis=1)).astype(int), (x0, y0))
    ends = np.minimum(np.ceil(triangles.max(axis=1)).astype(int), (x1, y1))
    # A Spine bone scaled to nothing leaves triangles of no area, and a GPU skips them.
    flat = np.abs(np.linalg.det(triangles[:, 1:] - triangles[:, :1])) < 1e-12
    drawn = np.flatnonzero((starts < ends).all(axis=1) & ~flat)

    tall, wide = y1 - y0, x1 - x0
    layers = []
    for index in drawn:
        corners = triangles[index]
        (left, top), (right, bottom) = starts[index], ends[index]
        y, x = np.nonzero(triangle_cover(corners, (top, bottom, left, right)))
        y, x = y + top, x + left
        first, second = between_corners(corners, x + 0.5, y + 0.5)
        read = coords[mesh["face_coords"][index]]
        start, across, up = np.column_stack([read, alphas[faces[index]]])[..., None]
        values = start + first * (across - start) + second * (up - start)
        stack(layers, (y - y0) * wide + x - x0, values, tall * wide)

    return [(box, covered.reshape(tall, wide), *reads[:, covered]) for covered, reads in layers]


def fill(rings: list, width: int, height: int, scale: float):
    """How much of each pixel the rings cover, filled even-odd. A ring is a flat list of x and y."""
    edges = []
    for ring in rings:
        points = np.reshape(ring, (-1, 2)) * scale * SUPER
        edges.append(np.concatenate([points, np.roll(points, -1, axis=0)], axis=1))
    edges = np.concatenate(edges)
    edges = edges[edges[:, 1] != edges[:, 3]]
    # An edge crosses the rows whose centers lie at or past its smaller y and before its larger y.
    tall, wide = height * SUPER, width * SUPER
    first = np.clip(np.ceil(np.minimum(edges[:, 1], edges[:, 3]) - 0.5), 0, tall).astype(np.int64)
    last = np.clip(np.ceil(np.maximum(edges[:, 1], edges[:, 3]) - 0.5), 0, tall).astype(np.int64)
    counts = last - first
    crossed = np.repeat(np.arange(len(edges)), counts)
    rows = np.arange(counts.sum()) - np.repeat(np.cumsum(counts) - counts - first, counts)
    x0, y0, x1, y1 = edges[crossed].T
    x = x0 + (rows + 0.5 - y0) * (x1 - x0) / (y1 - y0)
    # A crossing toggles every pixel whose center lies right of it.
    columns = np.clip(np.ceil(x - 0.5), 0, wide).astype(np.int64)

    # Only the box round the crossings is filled, widened to whole pixels of the frame.
    top, left = rows.min() // SUPER * SUPER, columns.min() // SUPER * SUPER
    bottom = -(-(rows.max() + 1) // SUPER) * SUPER
    right = min(-(-columns.max() // SUPER) * SUPER, wide)
    toggles = np.zeros((bottom - top, right - left + 1), np.uint8)
    np.add.at(toggles, (rows - top, columns - left), 1)
    inside = np.bitwise_xor.accumulate(toggles[:, :-1] & 1, axis=1)
    box = inside.reshape(-1, SUPER, inside.shape[1] // SUPER, SUPER).sum(
        axis=(1, 3), dtype=np.uint8
    )
    out = np.zeros((height, width), np.float32)
    out[top // SUPER : bottom // SUPER, left // SUPER : right // SUPER] = box / SUPER**2
    return out
