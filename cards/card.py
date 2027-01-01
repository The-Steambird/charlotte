"""Draws a cutscene's name card from the display list that namecards exports to cards/data/.

The list holds the steps of every frame. Each step draws quads and meshes through the game's shaders
(`shade`), a starfield inside regions (`bands`) or the card's text (`ass`).
"""

from dataclasses import dataclass
lazy from pathlib import Path

import orjson
lazy import numpy as np
lazy import rasterizer

from cards.geometry import SCREEN, Mesh, corner_map, fill_rings, part_of_quad, quad
from cards.text import BURN_HEADER, CardText
from cards.textures import Textures, area_weights, shrink
from resources.fonts import game_font
from utils.paths import bundle_root


def data_folder() -> Path:
    return bundle_root() / "cards" / "data"


def over(back, black, white):
    """Lays a layer over `back`, given how the layer looks over black and over white."""
    return back * (white - black) + black


@dataclass(frozen=True)
class CardSound:
    """The sound the game plays with a card, from `start` seconds into the cutscene."""

    path: Path
    start: float
    gain: float


class Card:
    def __init__(self, data: dict):
        self.data = data
        self.first = data["first"]
        self.frames = data["frames"]
        self.sound = None
        if "sound" in data:
            sound = data["sound"]
            path = data_folder() / "sounds" / sound["file"]
            self.sound = CardSound(path, sound["start"], sound["gain"])
        self.textures = Textures(
            data_folder() / "textures", data["clamped"], data["linear"], data.get("wraps")
        )
        self.meshes = {}
        self.text = CardText(data["card"], data["effects"])

    def script(self, language: str) -> str:
        font, _ = game_font(language)
        header = BURN_HEADER.replace("{font}", font)
        return header + "".join(line + "\n" for line in self.text.events(language))

    def draw(self, index: int, picture, burned: tuple, language: str = "EN"):
        """Draws a card frame over an RGB picture. `burned` is the frame's text from `Burns`."""
        # Limits the picture to the range of 0 to 1. Some of the video's colors are outside of it in
        # RGB, and the game's 8-bit target can't store those.
        picture = np.clip(picture, 0, 1)
        for step in self.frames[index]:
            if "ass" in step:
                picture = over(picture, *burned)
            elif "shade" in step:
                draws = [self.localized(draw, language) for draw in step["shade"]]
                picture = self.shade(picture, draws)
            else:
                picture = self.bands(picture, step["bands"])
        return picture

    def localized(self, draw: dict, language: str) -> dict:
        """Returns the draw with the sprite for the language, if its material has one for each
        language. The sprites differ in shape, and each fills its own part of the quad."""
        sprites = self.data["materials"][draw["material"]].get("sprites")
        if sprites is None:
            return draw
        name, part = sprites[language]
        return draw | {"sprite": name, "corners": part_of_quad(draw["corners"], part)}

    def shade(self, picture, draws: list):
        """Draws quads and meshes one after another through the Rust ports of the game's shaders. A
        draw holds:

        port                   a name in `build_port` in `cards/rasterizer/src/shaders.rs`
        material               a name in the card's `materials`
        time                   the material's clock
        color, alpha, streams  what the particle or Unity Image passes to the shader
        corners                a quad's place, as `quad` takes it
        mesh, matrix           a name in the card's `meshes` and the map onto the 1440p screen
        points                 the mesh's points, when they move, as in a Spine skeleton or a chain
        tile                   the left, bottom, width and height of a sprite sheet's part
        values                 animated values that replace the material's own
        sprite                 the texture that takes the place of the material's `_MainTex`
        smooth_mask            the mask it is drawn inside, as `mask` takes it
        drawn_at               the screen height to draw at before averaging down to the frame, to
                               keep lines a pixel wide from aliasing
        """
        picture = np.array(picture, np.float32, order="C")
        for draw in draws:
            fine = max(1, round(draw.get("drawn_at", 0) / picture.shape[0]))
            scale = picture.shape[1] / SCREEN[0] * fine
            tile = draw.get("tile", (0, 0, 1, 1))
            mask = self.mask(draw["smooth_mask"], scale) if "smooth_mask" in draw else None
            shader = self.shader(draw)
            shape = self.shape(draw, scale)
            rasterizer.draw(picture, shader, shape, draw["alpha"], tile, fine, mask)
        return picture

    def shape(self, draw: dict, scale: float) -> rasterizer.Shape:
        if "mesh" not in draw:
            return quad(draw["corners"], scale)
        name = draw["mesh"]
        if name not in self.meshes:
            self.meshes[name] = Mesh(self.data["meshes"][name])
        return self.meshes[name].shape(draw["matrix"], scale, draw.get("points"))

    def shader(self, draw: dict) -> rasterizer.Shader:
        """Returns a draw's port with its material. A texture is read at the mip level that the
        material's `mips` has for it, or at `mip` if it isn't listed there."""
        material = self.data["materials"][draw["material"]]
        names = material["textures"]
        if "sprite" in draw:
            names = names | {"_MainTex": draw["sprite"]}
        levels = material.get("mips", {})
        shared_level = material.get("mip", 0)
        textures = {}
        for slot, name in names.items():
            level = levels.get(name, shared_level)
            textures[slot] = self.textures.get(name, level)
        return rasterizer.Shader(
            draw["port"],
            material["keywords"],
            textures,
            material["values"] | draw.get("values", {}),
            draw["time"],
            draw["color"],
            draw.get("streams"),
        )

    def mask(self, mask: dict, scale: float) -> rasterizer.Mask:
        """Returns the SmoothMask that a draw is drawn inside. `corners` are the screen points of
        the mask rect's (0, 0), (1, 0) and (0, 1). `slice` has the borders of a 9-sliced mask, which
        is type 4 in the game's `_SmoothMaskType`. `fill` is the share of the width that is shown,
        starting from the left."""
        corners = np.asarray(mask["corners"], np.float64) * scale
        slices = None
        if "slice" in mask:
            slices = mask["slice"]["rect"], mask["slice"]["sprite"]
        texture = self.textures.get(mask["texture"])
        return rasterizer.Mask(texture, *corner_map(corners), mask.get("fill", 1), slices)

    def bands(self, picture, bands: dict):
        """Blends the starfield into each region at the region's strength."""
        height, width = picture.shape[:2]
        scale = width / SCREEN[0]
        picture = picture.copy()
        for region in bands["regions"]:
            cover = fill_rings(region["rings"], width, height, scale) * region["strength"]
            rows = np.flatnonzero(cover.any(axis=1))
            columns = np.flatnonzero(cover.any(axis=0))
            y0, y1, x0, x1 = rows[0], rows[-1] + 1, columns[0], columns[-1] + 1
            field = self.starfield(bands["starfield"], (height, width), (y0, y1, x0, x1))
            window = picture[y0:y1, x0:x1]
            inside = cover[y0:y1, x0:x1, None]
            window[...] = window * (1 - inside) + field * inside
        return picture

    def starfield(self, shader: dict, size: tuple, box: tuple):
        """Returns the light of the starfield that fills the card's dark boxes, for the part of the
        frame in `box`. The light is calculated at 1440p, or at the frame's own size if the frame is
        larger, and averaged down to the frame."""
        height, width = size
        tall_screen, wide_screen = max(SCREEN[1], height), max(SCREEN[0], width)
        y0, y1, x0, x1 = box
        rows = area_weights(tall_screen, height, y0, y1)
        columns = area_weights(wide_screen, width, x0, x1)
        left, column_index, _ = columns
        top, row_index, _ = rows
        right = left + column_index.max() + 1
        bottom = top + row_index.max() + 1
        x = (np.arange(left, right) + 0.5) / wide_screen
        y = 1 - (np.arange(top, bottom) + 0.5) / tall_screen
        material = self.data["materials"][shader["material"]]
        light = rasterizer.starfield_light(
            {slot: self.textures.get(name) for slot, name in material["textures"].items()},
            material["values"],
            shader["clock"],
            shader["color"],
            shader["unset"],
            shader["camera"],
            x,
            y,
        )
        return shrink(light, rows, columns)


def find_card(stem: str) -> Card | None:
    """Returns the cutscene's card, or None when it has none. The _Boy and _Girl videos of a
    cutscene share one card."""
    shared = stem.removesuffix("_Boy").removesuffix("_Girl")
    path = data_folder() / f"{shared}.json"
    if not path.exists():
        return None
    return Card(orjson.loads(path.read_bytes()))
