import math

lazy from pathlib import Path

lazy import numpy as np


def neighbors(position, size: int, border: str):
    """The two pixels either side of each position along one axis, and the share of the second."""
    low = np.floor(position)
    share = (position - low).astype(np.float32)
    low = low.astype(np.int64)
    high = low + 1
    if border == "wrap":
        return low % size, high % size, share
    return np.clip(low, 0, size - 1), np.clip(high, 0, size - 1), share


def blended(values, corners: list, fx, fy):
    upper_left, upper_right, lower_left, lower_right = (values.take(corner) for corner in corners)
    upper = upper_left * (1 - fx) + upper_right * fx
    lower = lower_left * (1 - fx) + lower_right * fx
    return upper * (1 - fy) + lower * fy


def bilinear(image, x, y, border: str, border_y: str | None = None):
    """An image read at pixel coordinates that have pixel centers on whole numbers, as in OpenCV.
    `border_y` gives the y axis a border of its own."""
    height, width = image.shape[:2]
    left, right, fx = neighbors(x, width, border)
    top, bottom, fy = neighbors(y, height, border_y or border)
    top, bottom = top * width, bottom * width
    corners = [top + left, top + right, bottom + left, bottom + right]
    flat = image.reshape(-1)
    if image.ndim == 2:
        return blended(flat, corners, fx, fy)
    # numpy is much faster one channel at a time than with all of a pixel's channels at once.
    channels = image.shape[2]
    corners = [corner * channels for corner in corners]
    out = np.empty((*corners[0].shape, channels), np.float32)
    for channel in range(channels):
        out[..., channel] = blended(flat, [corner + channel for corner in corners], fx, fy)
    return out


def area_weights(source: int, target: int, start: int, stop: int):
    """How target pixels `start` to `stop` average an axis of `source` pixels down to `target`, as
    OpenCV's INTER_AREA does. It returns the first source pixel read, and the source pixels each
    target pixel averages, counted from that first one, with their shares."""
    scale = source / target
    origin = math.floor(start * scale)
    out = np.arange(start, stop)
    low, high = out * scale, (out + 1) * scale
    taps = np.arange(math.ceil(scale) + 1)[:, None]
    pixels = np.floor(low).astype(np.int64) + taps
    shares = np.minimum(high, pixels + 1) - np.maximum(low, pixels)
    read = (pixels < source) & (shares > 0)
    index = np.where(read, pixels - origin, 0)
    weight = np.where(read, shares / scale, 0).astype(np.float32)
    return origin, index, weight


def shrink(image, rows: tuple, columns: tuple):
    """An image averaged down by the `area_weights` of each axis."""
    _, row_index, row_weight = rows
    tall = sum(
        weight[:, None, None] * image[index]
        for index, weight in zip(row_index, row_weight, strict=True)
    )
    _, column_index, column_weight = columns
    return sum(
        weight[None, :, None] * tall[:, index]
        for index, weight in zip(column_index, column_weight, strict=True)
    )


def wrapped(position, mode: str):
    """A texture coordinate brought into the texture by a wrap mode, and the border for `bilinear`.
    A mirror reads backwards from 1 to 2 and holds its edge texel, as a GPU does."""
    if mode == "clamp":
        return np.clip(position, 0, 1), "clamp"
    if mode == "mirror":
        return 1 - np.abs(position % 2 - 1), "clamp"
    # This gives the same bits as `position % 1` in a fraction of the time.
    return position - np.floor(position), "wrap"


def decoded(value):
    """sRGB values as linear ones."""
    return np.where(value <= 0.04045, value / 12.92, ((value + 0.055) / 1.055) ** 2.4)


class Textures:
    """The card's textures, read on first use. Color is sRGB except in the `linear` textures.

    A texture repeats unless `clamped` names it or `wraps` gives its u and v axes a `repeat`,
    `clamp` or `mirror` each.
    """

    def __init__(
        self, folder: Path, clamped: list[str], linear: list[str], wraps: dict | None = None
    ):
        self.folder = folder
        self.wraps = dict.fromkeys(clamped, ("clamp", "clamp")) | (wraps or {})
        self.linear_textures = set(linear)
        self.stored = {}
        self.planes = {}

    def raw(self, name: str, level: int):
        """A texture at one of its stored mip levels. A level past the last one gives the last, as
        on a GPU."""
        if name not in self.stored:
            with np.load(self.folder / f"{name}.npz") as stored:
                lower = [stored[f"level{index}"] for index in range(1, len(stored.files))]
                self.stored[name] = [stored["pixels"], *lower]
        levels = self.stored[name]
        return levels[min(level, len(levels) - 1)].astype(np.float32) / 255

    def linear(self, name: str, channel: int | None, level: int):
        """A texture's channel, or all four, with the color decoded."""
        if (name, channel, level) not in self.planes:
            image = self.raw(name, level)
            if name not in self.linear_textures:
                image[..., :3] = decoded(image[..., :3])
            if channel is not None:
                image = np.ascontiguousarray(image[..., channel])
            self.planes[name, channel, level] = image
        return self.planes[name, channel, level]

    def sample(self, name: str, u, v, channel: int | None = None, level: int = 0):
        """A texture's channel, or all four, at texture coordinates with v up."""
        image = self.linear(name, channel, level)
        height, width = image.shape[:2]
        mode_u, mode_v = self.wraps.get(name, ("repeat", "repeat"))
        u, border_x = wrapped(u, mode_u)
        v, border_y = wrapped(v, mode_v)
        return bilinear(image, u * width - 0.5, (1 - v) * height - 0.5, border_x, border_y)
