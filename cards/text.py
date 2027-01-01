"""Builds the text of a cutscene's name card as ASS events for libass to burn.

The numbers of each line come with the export. A line is ten events for each span of frames it looks
the same in, because Unity draws a shadow and an outline as offset copies of the text.
"""

import math

from itertools import groupby
from typing import NamedTuple

lazy import numpy as np


FPS = 30
# libass reads \blur in pixels of the layout size in BURN_HEADER.
BLUR_PER_SCRIPT = 1080 / 288
# libass views an event's \frx and \fry from 20000/64 of those pixels in front of \org.
CAMERA = 20000 / 64 / BLUR_PER_SCRIPT

# Without the matrix line ffmpeg's libass would squeeze the colors of the RGB burns to TV range.
# Kerning is off because Unity's legacy Text applies none. Without the layout size libass would
# take the size of the video for it, and an upscaled one would get too little blur and the wrong
# perspective.
BURN_HEADER = (
    "[Script Info]\nScriptType: v4.00+\nScaledBorderAndShadow: yes\nWrapStyle: 2\nKerning: no\n"
    "YCbCr Matrix: None\nLayoutResX: 1920\nLayoutResY: 1080\nPlayResX: 512\nPlayResY: 288\n\n"
    "[V4+ Styles]\n"
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
    "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
    "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
    "Style: Card,{font},20,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,"
    "0,0,0,1\n\n"
    "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
)


def evaluate(keys: list, t: float) -> float:
    """A Unity animation curve at clip time t. A key is its time, value, in slope and out slope."""
    if t <= keys[0][0]:
        return keys[0][1]
    if t >= keys[-1][0]:
        return keys[-1][1]
    right = 1
    while keys[right][0] < t:
        right += 1
    t0, v0, _, m0 = keys[right - 1]
    t1, v1, m1, _ = keys[right]
    # A null slope is infinite, and Unity holds the left value across such a segment.
    if m0 is None or m1 is None:
        return v0
    dt = t1 - t0
    s = (t - t0) / dt
    s2, s3 = s * s, s * s * s
    return (
        (2 * s3 - 3 * s2 + 1) * v0
        + (s3 - 2 * s2 + s) * dt * m0
        + (-2 * s3 + 3 * s2) * v1
        + (s3 - s2) * dt * m1
    )


def rotation(degrees: float) -> np.ndarray:
    """A turn counter-clockwise on screen, where y points down."""
    c, s = np.cos(np.radians(degrees)), np.sin(np.radians(degrees))
    return np.array([[c, s], [-s, c]])


def decompose(matrix: np.ndarray) -> tuple[float, float, float, float]:
    """The \\frz, x scale, y scale and \\fax that make up a 2x2 map. libass shears, then scales,
    then turns."""
    angle = np.degrees(np.arctan2(-matrix[1, 0], matrix[0, 0]))
    upper = rotation(-angle) @ matrix
    return angle, upper[0, 0], upper[1, 1], upper[0, 1] / upper[0, 0]


def text_shape(line: dict, flat: np.ndarray) -> tuple[float, float, float, float]:
    shear = line["slant"]
    if line["italic"]:
        # Unity slants a font that has no italic face by FreeType's 0.2126. libass's \i1 leans 0.34.
        shear += 0.2126
    return decompose(flat @ np.array([[1.0, -shear], [0.0, 1.0]]))


def text_tags(line: dict, across: float, down: float, lean: float, blur: float) -> str:
    """namecards measures each line through these same tags."""
    # \fs sizes a font by its ascent plus descent, and in both game fonts the em is 1000/1217 of it.
    size = line["size"] * line["scale"] / (1000 / 1217) * down
    stretch = ""
    if abs(across / down - 1) > 5e-6:
        stretch = rf"\fscx{100 * across / down:.3f}"
    blur_tag = rf"\blur{blur * BLUR_PER_SCRIPT:.3f}"
    return rf"\fs{size:.3f}{stretch}\fax{lean:.4f}\bord0\shad0{blur_tag}"


def spaced(text: str, gaps: list, per_unit: float) -> str:
    """The text with the gap after each character, in card units, written as \\fsp. The game leaves
    these gaps because it rounds each letter's advance to a whole pixel."""
    out = []
    current = 0.0
    for char, gap in zip(text, [*gaps, 0.0], strict=True):
        if gap != current:
            out.append(rf"{{\fsp{gap * per_unit:.4f}}}")
            current = gap
        out.append(char)
    return "".join(out)


def tilt_tags(frx: float, fry: float) -> str:
    if abs(frx) > 5e-4 or abs(fry) > 5e-4:
        return rf"\frx{frx:.3f}\fry{fry:.3f}"
    return ""


def ass_alpha(alpha: float) -> str:
    return f"&H{round(255 * (1 - alpha)):02X}&"


def boundary_centiseconds(frame: int) -> int:
    """The event boundary ahead of a frame, in the middle of the frame before it. On the frame's own
    time it would come late for some frames, because ffmpeg truncates their times to a millisecond.
    """
    return round((frame - 0.5) / FPS * 100)


def timestamp(frame: int) -> str:
    minutes, centiseconds = divmod(boundary_centiseconds(frame), 6000)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{centiseconds // 100:02}.{centiseconds % 100:02}"


def event(layer: int, start: int, end: int, text: str) -> str:
    return f"Dialogue: {layer},{timestamp(start)},{timestamp(end)},Card,,0,0,0,,{text}"


class TextCopy(NamedTuple):
    """One of the copies Unity draws a text as. The Outline's alpha scales the `outlined` ones."""

    x: float
    y: float
    color: str
    alpha: float
    layer: int
    outlined: bool


def text_copies(effects: dict) -> list[TextCopy]:
    """The copies in the order Unity draws them. Its Shadow copies the text and the Outline's four
    copies, and those five come first."""
    outline, shadow = effects["outline"], effects["shadow"]
    dx, dy = outline["distance"]
    sx, sy = shadow["distance"]
    around = [(dx, dy), (dx, -dy), (-dx, dy), (-dx, -dy)]
    color, alpha = shadow["color"], shadow["alpha"]
    copies = [TextCopy(x + sx, y + sy, color, alpha, layer=0, outlined=True) for x, y in around]
    copies.append(TextCopy(sx, sy, color, alpha, layer=0, outlined=False))
    copies += [TextCopy(x, y, outline["color"], 1.0, layer=1, outlined=True) for x, y in around]
    copies.append(TextCopy(0, 0, "&HFFFFFF&", 1.0, layer=2, outlined=False))
    return copies


class Placement:
    """Card space on screen, and the tilt that draws the card's plane around any one point of it.

    ASS turns an event about its \\org and views it from straight in front of that point. Every
    event therefore gets its own \\org, \\frx and \\fry, and its scale, shear and \\frz carry the
    rest of the placement.
    """

    def __init__(self, matrix: list):
        # The matrix maps card space, with y up, to a 1440p screen. The script is 288 high with y
        # down.
        to_script = np.diag([288 / 1440, 288 / 1440, 1.0])
        self.matrix = to_script @ np.array(matrix) @ np.diag([1.0, -1.0, 1.0])

    def frame(self, x: float, y: float) -> tuple:
        """A card point in script coordinates, the \\frx and \\fry there, and the map from card
        units to script units before that tilt."""
        around = self.matrix @ np.array([[1.0, 0.0, x], [0.0, 1.0, -y], [0.0, 0.0, 1.0]])
        around /= around[2, 2]
        org = (around[0, 2], around[1, 2])
        camera = np.array([[CAMERA, 0.0, org[0]], [0.0, CAMERA, org[1]], [0.0, 0.0, 1.0]])
        # Undoing the projection leaves the card's two axes as directions in space.
        axes = CAMERA * (np.linalg.inv(camera) @ around)[:, :2]
        normal = np.cross(axes[:, 0], axes[:, 1])
        normal /= np.linalg.norm(normal)
        frx, fry = np.arcsin(normal[1]), np.arctan2(-normal[0], normal[2])
        across = [np.cos(fry), 0.0, np.sin(fry)]
        down = [np.sin(frx) * np.sin(fry), np.cos(frx), -np.sin(frx) * np.cos(fry)]
        return org, float(np.degrees(frx)), float(np.degrees(fry)), np.array([across, down]) @ axes


class CardText:
    def __init__(self, data: dict, effects: dict):
        self.data = data
        self.effects = effects
        self.placement = Placement(data["placement"])
        # The card runs ahead of the video by the lead at both ends. The 1e-6 keeps a time that
        # falls on a frame from rounding up to the next one.
        show, hide, lead = data["show"] / 1000, data["hide"] / 1000, data["lead"]
        self.first = math.ceil((show - lead) * FPS - 1e-6)
        end = math.ceil((hide - lead) * FPS - 1e-6)
        self.times = [frame / FPS - show + lead for frame in range(self.first, end)]

    def spans(self, line: dict) -> list[tuple]:
        """The runs of frames a line looks the same in. Each is its first frame, the one after its
        last, the text's alpha, how far it has slid and the Outline's alpha."""
        curves = self.data["curves"]
        fade, slide = curves["alpha"][line["element"]], curves["x"][line["mover"]]
        # The moon Dottore's clip also fades the Outline on its own, and Unity multiplies that by
        # the text's alpha.
        at_rest = [[0.0, self.effects[line["effects"]]["outline"]["alpha"], 0.0, 0.0]]
        outline_fade = curves.get("outline", {}).get(line["element"], at_rest)
        # A line's place was fitted at this clip time, and its slide counts from there.
        rest = evaluate(slide, self.data["fit_at"])
        states = []
        for t in self.times:
            alpha = round(evaluate(fade, t) * evaluate(curves["content"], t), 3)
            offset = round(evaluate(slide, t) - rest, 2)
            states.append((alpha, offset, evaluate(outline_fade, t)))
        out = []
        start = self.first
        for state, frames in groupby(states):
            end = start + len(list(frames))
            out.append((start, end, *state))
            start = end
        return out

    def body(self, line: dict, rest: tuple, x: float, y: float, color: str, alpha: float) -> str:
        """One copy of a line with the middle of its ink on a card point. `rest` is the line's
        `text_shape` where it rests."""
        _, rest_across, rest_down, rest_lean = rest
        (org_x, org_y), frx, fry, flat = self.placement.frame(x, y)
        turned, across, down, lean = text_shape(line, flat)
        # \pos places the middle of the line's box. `ink` is the offset from there to the middle of
        # its ink at rest, and a unit of \fax moves that by `ink_per_shear`.
        ink_x, ink_y = line["ink"]
        ink_x += (lean - rest_lean) * line["ink_per_shear"]
        pos_x = org_x - across / rest_across * ink_x
        pos_y = org_y - down / rest_down * ink_y
        tilt = tilt_tags(frx, fry)
        if tilt or abs(turned) > 5e-4:
            tilt = rf"\org({org_x:.3f},{org_y:.3f})\frz{turned:.3f}{tilt}"
        tags = (
            rf"\an5\pos({pos_x:.3f},{pos_y:.3f}){tilt}"
            + text_tags(line, across * line["widen"], down, lean, self.data["text_blur"])
            + rf"\1c{color}\1a{ass_alpha(alpha)}"
        )
        text = line["text"]
        # A card that namecards is still fitting has no gaps yet.
        if "spacing" in line:
            # \fsp counts script pixels times the line's x scale, which text_tags sets to
            # across * widen / down.
            text = spaced(text, line["spacing"], down / line["widen"])
        return f"{{{tags}}}{text}"

    def line_events(self, index: int, line: dict) -> list[str]:
        copies = text_copies(self.effects[line["effects"]])
        rest_x, rest_y = line["rest"]
        _, _, _, flat = self.placement.frame(rest_x, rest_y)
        rest = text_shape(line, flat)
        out = []
        for start, end, alpha, offset, outline_alpha in self.spans(line):
            if alpha <= 0:
                continue
            for copy in copies:
                strength = copy.alpha * outline_alpha if copy.outlined else copy.alpha
                # Rhinedottir's lines have no Shadow. The data gives them one with no alpha.
                if strength <= 0:
                    continue
                x = rest_x + offset + copy.x * line["scale"]
                y = rest_y + copy.y * line["scale"]
                body = self.body(line, rest, x, y, copy.color, strength * alpha)
                out.append(event(10 + 3 * index + copy.layer, start, end, body))
        return out

    def events(self, language: str) -> list[str]:
        out = []
        for index, line in enumerate(self.data["languages"][language]):
            out += self.line_events(index, line)
        return out
