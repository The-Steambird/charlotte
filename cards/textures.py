import math

lazy from pathlib import Path

lazy import numpy as np
lazy import rasterizer


def area_weights(source: int, target: int, start: int, stop: int):
    """Returns how to average `source` pixels of an axis down to `target` pixels, like OpenCV's
    INTER_AREA. Only the target pixels from `start` up to `stop` are included. The first value is
    the first source pixel that is read. The other two are the source pixels that each target pixel
    averages, counted from that first one, and the share of each."""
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

    A texture repeats on both axes by default. The ones in `clamped` are clamped on both, and
    `wraps` sets the u and the v axis of a texture separately to `repeat`, `clamp` or `mirror`.
    """

    def __init__(
        self, folder: Path, clamped: list[str], linear: list[str], wraps: dict | None = None
    ):
        self.folder = folder
        self.wraps = dict.fromkeys(clamped, ("clamp", "clamp")) | (wraps or {})
        self.linear = set(linear)
        self.loaded = {}

    def get(self, name: str, level: int = 0) -> rasterizer.Texture:
        """Returns a texture at the given mip level, or at its last stored level if it has fewer,
        like on a GPU."""
        if (name, level) not in self.loaded:
            with np.load(self.folder / f"{name}.npz") as stored:
                last = min(level, len(stored.files) - 1)
                key = f"level{last}" if last else "pixels"
                pixels = stored[key]
            wraps = self.wraps.get(name, ("repeat", "repeat"))
            self.loaded[name, level] = rasterizer.Texture(pixels, wraps, name in self.linear)
        return self.loaded[name, level]
