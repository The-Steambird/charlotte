"""Draws a cutscene's name card from the display list namecards exports to cards/effects/.

A step of a frame draws quads and meshes through the game's shaders (`shade`), a starfield inside
regions (`bands`) or the card's text (`ass`).
"""

from dataclasses import dataclass
lazy from pathlib import Path

import orjson
lazy import numpy as np

from cards.geometry import (
    averaged,
    fill,
    mesh_coordinates,
    part_of_quad,
    quad_coordinates,
    screen_places,
    smooth_mask,
    strips,
)
from cards.shaders import PORTS, SCREEN, freasnal_screen_cube
from cards.text import BURN_HEADER, CardText
from cards.textures import Textures, area_weights, shrink
from stages.ass import game_font
from utils.paths import bundle_root


# How many pixels a port works out at once.
BLOCK = 65536


def folder() -> Path:
    return bundle_root() / "cards" / "effects"


def over(back, black, white):
    """A layer laid over a back, from the layer's burns over black and over white."""
    return back * (white - black) + black


def run_port(
    port, sample, u, v, time: float, color, alpha, material: dict, streams: dict | None, screen=None
):
    """Runs a port BLOCK pixels at a time, because Rhinedottir's full-screen parts took 6 GB more in
    one piece at 4K. Only a port that reads `screen` is given it."""
    out = np.empty((len(u), 4), np.float32)
    for start in range(0, len(u), BLOCK):
        part = slice(start, start + BLOCK)
        extra = {} if screen is None else {"screen": screen[:, part]}
        out[part] = port(
            sample, u[part], v[part], time, color, alpha[part], material, streams, **extra
        )
    return out


@dataclass(frozen=True)
class CardSound:
    """The sound the game plays with a card, from `start` seconds into the cutscene."""

    path: Path
    start: float
    gain: float


class EffectCard:
    def __init__(self, data: dict):
        self.data = data
        self.first = data["first"]
        self.frames = data["frames"]
        self.sound = None
        if "sound" in data:
            sound = data["sound"]
            path = folder() / "sounds" / sound["file"]
            self.sound = CardSound(path, sound["start"], sound["gain"])
        self.textures = Textures(
            folder() / "textures", data["clamped"], data["linear"], data.get("wraps")
        )
        self.text = CardText(data["card"], data["effects"])

    def script(self, language: str) -> str:
        font, _ = game_font(language)
        header = BURN_HEADER.replace("{font}", font)
        return header + "".join(line + "\n" for line in self.text.texts(language))

    def draw(self, index: int, picture, burnt: tuple, language: str = "EN"):
        """Draws a card frame over an RGB picture. `burnt` is the frame's text from `Burns`."""
        for step in self.frames[index]:
            if "ass" in step:
                picture = over(picture, *burnt)
            elif "shade" in step:
                draws = [self.localized(draw, language) for draw in step["shade"]]
                picture = self.shade(picture, draws)
            else:
                picture = self.bands(picture, step["bands"])
        return np.clip(picture, 0, 1)

    def localized(self, draw: dict, language: str) -> dict:
        """A draw with its sprite in the card's language, if its material has one for each. The
        sprites differ in shape, and each fills its own part of the quad."""
        sprites = self.data["materials"][draw["material"]].get("sprites")
        if sprites is None:
            return draw
        name, part = sprites[language]
        return draw | {"sprite": name, "corners": part_of_quad(draw["corners"], part)}

    def shade(self, picture, draws: list):
        """Draws quads and meshes through the shaders' ports, one after another. A draw holds:

        port, material         names in `PORTS` and in the card's `materials`
        time                   the material's clock
        colour, alpha, streams what the particle or Image passes to the shader
        corners                a quad's place, as `quad_coordinates` takes it
        mesh, matrix           a name in the card's `meshes` and the map onto the 1440p screen
        points                 the mesh's points, when a Spine skeleton moves them
        tile                   the left, bottom, width and height of a sprite sheet's part
        values                 animated values that replace the material's own
        sprite                 the texture that takes the place of the material's `_MainTex`
        smooth_mask            the mask it is drawn inside, as `smooth_mask` takes it
        drawn_at               the screen height to work it out at before averaging down, for lines
                               a pixel wide that would alias on the frame's grid
        """
        picture = picture.copy()
        for draw in draws:
            fine = max(1, round(draw.get("drawn_at", 0) / picture.shape[0]))
            scale = picture.shape[1] / SCREEN[0] * fine
            size = (picture.shape[0] * fine, picture.shape[1] * fine)
            # In one piece, a mesh that fills the screen at 4K took half a gigabyte just to place.
            for rows in strips(size, fine):
                for layer in self.placed(draw, size, scale, rows):
                    self.lay(picture, draw, layer, scale, fine)
        return picture

    def placed(self, draw: dict, size: tuple, scale: float, rows: tuple) -> list[tuple]:
        """A draw's layers in a strip of the frame. Each is a box, a mask of the pixels it covers
        and their u, v and alpha."""
        if "mesh" in draw:
            mesh = self.data["meshes"][draw["mesh"]]
            if "points" in draw:
                mesh = mesh | {"points": draw["points"]}
            layers = mesh_coordinates(mesh, draw["matrix"], size, scale, rows)
        else:
            layers = []
            if found := quad_coordinates(draw["corners"], size, scale, rows):
                box, inside, u, v = found
                layers.append((box, inside, u, v, np.ones(len(u), np.float32)))
        left, bottom, width, height = draw.get("tile", (0, 0, 1, 1))
        return [
            (box, inside, left + u * width, bottom + v * height, alpha * draw["alpha"])
            for box, inside, u, v, alpha in layers
        ]

    def lay(self, picture, draw: dict, layer: tuple, scale: float, fine: int):
        """Blends one layer of a draw onto the picture in place. The layer lies on a grid `fine`
        times the picture's, and `scale` takes the 1440p screen to that grid."""
        box, inside, u, v, alpha = layer
        cover = None
        if "smooth_mask" in draw:
            # The port runs only where the mask lets something through.
            cover = smooth_mask(self.textures.sample, draw["smooth_mask"], box, inside, scale)
            shown = cover > 0
            inside[inside] = shown
            u, v, alpha, cover = u[shown], v[shown], alpha[shown], cover[shown]

        material = self.data["materials"][draw["material"]]
        if "values" in draw:
            material = material | {"values": material["values"] | draw["values"]}
        if "sprite" in draw:
            material = material | {"textures": material["textures"] | {"_MainTex": draw["sprite"]}}
        port, sample = PORTS[draw["port"]], self.reader(material)
        color = np.asarray(draw["colour"], np.float32)
        streams = draw.get("streams")
        screen = screen_places(box, inside, scale) if material.get("on_screen") else None
        out = run_port(port, sample, u, v, draw["time"], color, alpha, material, streams, screen)
        if cover is not None:
            out = out * cover[:, None]
        if fine > 1:
            box, inside, out = averaged(box, inside, out, fine)
        y0, y1, x0, x1 = box
        window = picture[y0:y1, x0:x1]
        kept = 1 - out[:, 3]
        for channel in range(3):
            plane = window[..., channel]
            # The game's 8-bit target holds no more than white between two draws.
            plane[inside] = np.minimum(plane[inside] * kept + out[:, channel], 1)

    def reader(self, material: dict):
        """What a port reads the material's textures with. `mips` has the mip level of single
        textures and `mip` that of the rest."""
        levels, shared = material.get("mips", {}), material.get("mip", 0)

        def sample(name: str, u, v, channel: int | None = None):
            return self.textures.sample(name, u, v, channel, levels.get(name, shared))

        return sample

    def bands(self, picture, bands: dict):
        """Blends the starfield into each region at the region's strength."""
        height, width = picture.shape[:2]
        scale = width / SCREEN[0]
        covers = [
            fill(region["rings"], width, height, scale) * region["strength"]
            for region in bands["regions"]
        ]
        rows = np.flatnonzero(np.any([cover.any(axis=1) for cover in covers], axis=0))
        columns = np.flatnonzero(np.any([cover.any(axis=0) for cover in covers], axis=0))
        y0, y1, x0, x1 = rows[0], rows[-1] + 1, columns[0], columns[-1] + 1
        field = self.starfield(bands["starfield"], (height, width), (y0, y1, x0, x1))
        picture = picture.copy()
        window = picture[y0:y1, x0:x1]
        for cover in covers:
            inside = cover[y0:y1, x0:x1, None]
            window[...] = window * (1 - inside) + field * inside
        return picture

    def starfield(self, shader: dict, size: tuple, box: tuple):
        """The dark boxes' light, held to 1 like the game's 8-bit target. It is worked out on the
        1440p screen and averaged down to the frame's box, or on the frame's own grid when that is
        larger."""
        height, width = size
        tall_screen, wide_screen = max(SCREEN[1], height), max(SCREEN[0], width)
        y0, y1, x0, x1 = box
        rows = area_weights(tall_screen, height, y0, y1)
        columns = area_weights(wide_screen, width, x0, x1)
        x = (np.arange(columns[0], columns[0] + columns[1].max() + 1) + 0.5) / wide_screen
        y = 1 - (np.arange(rows[0], rows[0] + rows[1].max() + 1) + 0.5) / tall_screen
        material = self.data["materials"][shader["material"]]
        color = np.asarray(shader["colour"], np.float32)
        light = np.empty((len(y), len(x), 3), np.float32)
        tall = max(BLOCK // len(x), 1)
        for top in range(0, len(y), tall):
            part = slice(top, top + tall)
            drawn = freasnal_screen_cube(
                self.textures.sample,
                *np.meshgrid(x, y[part]),
                shader["clock"],
                color,
                material,
                shader["unset"],
                shader["camera"],
            )
            light[part] = np.minimum(drawn, 1)
        return shrink(light, rows, columns)


def find_effect(stem: str) -> EffectCard | None:
    """A cutscene's _Boy and _Girl videos share one card."""
    shared = stem.removesuffix("_Boy").removesuffix("_Girl")
    path = folder() / f"{shared}.json"
    return EffectCard(orjson.loads(path.read_bytes())) if path.exists() else None
