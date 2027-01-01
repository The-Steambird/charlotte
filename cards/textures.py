import math

lazy from pathlib import Path

lazy import numpy as np
lazy import rasterizer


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
        self.linear = set(linear)
        self.loaded = {}

    def get(self, name: str, level: int = 0) -> rasterizer.Texture:
        """A texture at one of its stored mip levels. A level past the last one gives the last, as
        on a GPU."""
        if (name, level) not in self.loaded:
            with np.load(self.folder / f"{name}.npz") as stored:
                last = min(level, len(stored.files) - 1)
                key = f"level{last}" if last else "pixels"
                pixels = stored[key]
            wraps = self.wraps.get(name, ("repeat", "repeat"))
            self.loaded[name, level] = rasterizer.Texture(pixels, wraps, name in self.linear)
        return self.loaded[name, level]
