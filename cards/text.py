"""Builds the text of a cutscene's name card as ASS events for libass to burn.

The size, place and timing of each line come from the card's JSON, which namecards exports. Unity
draws a line as up to ten copies, which are the text itself, four offset copies for its outline and
five for its shadow. Each copy is an event of its own, and the line gets new events whenever it
fades or slides.
"""

import math

from itertools import groupby
from typing import NamedTuple

lazy import numpy as np


FPS = 30
# Converts script pixels to layout pixels, which libass uses for \blur. Both heights are set in
# BURN_HEADER.
BLUR_PER_SCRIPT = 1080 / 288
# The distance of libass's camera from the text for \frx and \fry, in script pixels. It is 20000/64
# layout pixels, straight in front of \org.
CAMERA = 20000 / 64 / BLUR_PER_SCRIPT

# The matrix line keeps ffmpeg's libass from squeezing the colors of the RGB burns to TV range.
# Kerning is off like in Unity's legacy Text. libass measures the blur and the perspective in layout
# pixels, so the fixed layout size keeps both the same in an upscaled video.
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
    """Returns the value of a Unity animation curve at clip time t. A key is its time, value, in
    slope and out slope."""
    if t <= keys[0][0]:
        return keys[0][1]
    if t >= keys[-1][0]:
        return keys[-1][1]
    right = 1
    while keys[right][0] < t:
        right += 1
    t0, v0, _, m0 = keys[right - 1]
    t1, v1, m1, _ = keys[right]
    # A slope of None stands for an infinite one. Unity keeps the left value until the next key.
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
    """Splits a 2x2 matrix into the \\frz, x scale, y scale and \\fax that recreate it in libass,
    which shears the text first, then scales it and then turns it."""
    angle = np.degrees(np.arctan2(-matrix[1, 0], matrix[0, 0]))
    upper = rotation(-angle) @ matrix
    return angle, upper[0, 0], upper[1, 1], upper[0, 1] / upper[0, 0]


def text_shape(line: dict, flat: np.ndarray) -> tuple[float, float, float, float]:
    shear = line["slant"]
    if line["italic"]:
        # Unity slants a font without an italic face by FreeType's 0.2126. This goes into \fax
        # because \i1 has a fixed slant of 0.34.
        shear += 0.2126
    return decompose(flat @ np.array([[1.0, -shear], [0.0, 1.0]]))


def text_tags(line: dict, across: float, down: float, lean: float, blur: float) -> str:
    """The tags for a line's size, slant and blur. namecards also calls this to measure where libass
    puts a line's ink."""
    # The game applies the size to the font's em (1000), and \fs applies it to the ascent plus
    # descent (916 + 301 = 1217). Both game fonts have these sizes.
    size = line["size"] * line["scale"] / (1000 / 1217) * down
    stretch = ""
    if abs(across / down - 1) > 5e-6:
        stretch = rf"\fscx{100 * across / down:.3f}"
    blur_tag = rf"\blur{blur * BLUR_PER_SCRIPT:.3f}"
    return rf"\fs{size:.3f}{stretch}\fax{lean:.4f}\bord0\shad0{blur_tag}"


def spaced(text: str, gaps: list, per_unit: float) -> str:
    """Adds the gap after each character to the text as \\fsp. The game rounds each letter's advance
    to a whole pixel, which leaves these gaps. `gaps` is in card units, and `per_unit` is the \\fsp
    value of one unit."""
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
    """Returns when an event has to start or end for the change to show on the given frame. This is
    the middle of the frame before, which leaves room for rounding. Event times are rounded to a
    hundredth of a second, and ffmpeg truncates frame times to a millisecond."""
    return round((frame - 0.5) / FPS * 100)


def timestamp(frame: int) -> str:
    minutes, centiseconds = divmod(boundary_centiseconds(frame), 6000)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{centiseconds // 100:02}.{centiseconds % 100:02}"


def event(layer: int, start: int, end: int, text: str) -> str:
    return f"Dialogue: {layer},{timestamp(start)},{timestamp(end)},Card,,0,0,0,,{text}"


class TextCopy(NamedTuple):
    """One of the copies of a text that Unity draws. The Outline's alpha applies to the ones marked
    `outlined`, which are the Outline's copies and the Shadow's copies of those."""

    x: float
    y: float
    color: str
    alpha: float
    layer: int
    outlined: bool


def text_copies(effects: dict) -> list[TextCopy]:
    """Returns the copies in the order Unity draws them. First come the Shadow's five, which are its
    copies of the Outline's four copies and of the text. The Outline's four and the text itself
    follow."""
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
    """Maps card points to the screen and finds how the card is tilted at each of them.

    ASS turns an event around its \\org and views it from straight in front of that point, so each
    event gets its own \\org, \\frx and \\fry. The rest of the placement goes into its scale, \\fax
    and \\frz.
    """

    def __init__(self, matrix: list):
        # Scales the matrix from the 1440p screen to the 288 lines of the script, and flips the
        # card's y axis, which points up while the script's points down.
        to_script = np.diag([288 / 1440, 288 / 1440, 1.0])
        self.matrix = to_script @ np.array(matrix) @ np.diag([1.0, -1.0, 1.0])

    def frame(self, x: float, y: float) -> tuple:
        """Returns a card point in script pixels, the \\frx and \\fry of the card at that point, and
        the 2x2 matrix from card units to script units. The matrix is applied before the tilt."""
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
        # The card appears and disappears `lead` seconds before its cue times. The 1e-6 keeps a time
        # that falls on a frame from being rounded up to the next one.
        show, hide, lead = data["show"] / 1000, data["hide"] / 1000, data["lead"]
        self.first = math.ceil((show - lead) * FPS - 1e-6)
        end = math.ceil((hide - lead) * FPS - 1e-6)
        self.times = [frame / FPS - show + lead for frame in range(self.first, end)]

    def spans(self, line: dict) -> list[tuple]:
        """Splits the card's frames into runs where the line looks the same. Each run has its first
        frame, the frame after its last, the text's alpha, how far the line has slid and the
        Outline's alpha."""
        curves = self.data["curves"]
        fade, slide = curves["alpha"][line["element"]], curves["x"][line["mover"]]
        # Only the moon Dottore's clip fades the Outline on its own. The others have a constant
        # alpha for it. line_events multiplies the Outline's alpha by the text's, like Unity does.
        at_rest = [[0.0, self.effects[line["effects"]]["outline"]["alpha"], 0.0, 0.0]]
        outline_fade = curves.get("outline", {}).get(line["element"], at_rest)
        # Measures the slide from the clip time `fit_at`, which the line's place was fitted at.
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
        """Builds the tags and text for one copy of a line, with the middle of its ink on the card
        point (x, y). `rest` is the line's `text_shape` at its resting place."""
        _, rest_across, rest_down, rest_lean = rest
        (org_x, org_y), frx, fry, flat = self.placement.frame(x, y)
        turned, across, down, lean = text_shape(line, flat)
        # \pos places the middle of the line's box, so we shift it to put the middle of the ink on
        # the card point. `ink` is how far the ink is from the middle of the box at rest, and
        # `ink_per_shear` is how far a unit of \fax moves the ink.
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
            # One card unit is `across` script pixels wide. This is divided by the x scale from
            # text_tags because libass multiplies \fsp by that scale.
            #
            #   across / (across * widen / down) = down / widen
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
                # When a line has no Shadow or no Outline, the data has an alpha of 0 for it.
                # Rhinedottir's lines have no Shadow, and Metatron's have neither.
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
