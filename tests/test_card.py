import hashlib
import shutil

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import numpy as np
import pytest
import rasterizer
import vapoursynth as vs

from cards import bake, geometry, textures
from cards.card import data_folder, find_card
from cards.text import BURN_HEADER
from conftest import require_filters
from utils.languages import SUBTITLES_LANGUAGES


STEM = "Cs_NodKrai_AQ60161701_BSKT_Boy"
RERIR = "Cs_NodKrai_AQ60101101_DPFS_Boy"
DOTTORE = "Cs_Sumeru_AQ30161501_DT_Boy"
SHOUKI = "Cs_Sumeru_AQ_30280701_MS_Boy"
RHINEDOTTIR = "Cs_ZD_AQ70171401_UR_Boy"
METATRON = "Cs_ZD_AQ703703_BCM_Boy"


@pytest.fixture(scope="module")
def card():
    return find_card(STEM)


@pytest.fixture(scope="module")
def metatron():
    return find_card(METATRON)


@pytest.mark.parametrize(
    "x, mode, expected",
    [
        (1.0, "repeat", 20.0),
        (1.25, "repeat", 22.5),
        (-0.5, "repeat", 20.0),
        (2.5, "repeat", 20.0),
        (-0.5, "clamp", 10.0),
        (4.0, "clamp", 30.0),
        (0.75, "mirror", 17.5),
        (3.25, "mirror", 27.5),
        (-1.75, "mirror", 17.5),
    ],
)
def test_a_texture_is_read_between_pixel_centers_and_past_its_edges(x, mode, expected):
    pixels = np.zeros((1, 3, 4), np.uint8)
    pixels[..., 3] = [10, 20, 30]
    texture = rasterizer.Texture(pixels, (mode, "clamp"), True)
    read = texture.sample(np.array([(x + 0.5) / 3], np.float32), np.array([0.5], np.float32))
    assert read[0, 3] * 255 == pytest.approx(expected, abs=1e-3)


def test_a_texture_stored_column_by_column_keeps_its_channels():
    """The smallest levels of some exported textures are stored this way."""
    pixels = np.array([[[10, 20, 30, 40]], [[50, 60, 70, 80]]], np.uint8, order="F")
    texture = rasterizer.Texture(pixels, ("clamp", "clamp"), True)
    read = texture.sample(np.array([0.5, 0.5], np.float32), np.array([0.75, 0.25], np.float32))
    assert read * 255 == pytest.approx(pixels[:, 0], abs=1e-3)


def test_fill_covers_the_area_inside_the_rings():
    """The outer square reaches from 0.25 to 4.25 on both axes, and the hole is pixel (2, 2)."""
    outer = [0.25, 0.25, 4.25, 0.25, 4.25, 4.25, 0.25, 4.25]
    hole = [2, 2, 3, 2, 3, 3, 2, 3]
    cover = geometry.fill_rings([outer, hole], 6, 6, 1.0)
    assert cover[2, :] == pytest.approx([0.75, 1, 0, 1, 0.25, 0])
    assert cover[0, 0] == pytest.approx(0.75 * 0.75)
    assert cover[5].sum() == 0


def test_a_quad_in_perspective_reads_the_center_where_its_diagonals_cross():
    """The diagonals of this trapezoid cross at the center of pixel (8, 8). A projective map turns
    the texture's diagonals into the trapezoid's, so that pixel reads the middle of the texture. An
    affine map through the first three corners reads (1/3, 2/3) there."""
    corners = [[0.5, 0.5], [16.5, 0.5], [4.5, 12.5], [12.5, 12.5]]
    [layer] = geometry.quad(corners, 1.0).layers(20, 20)
    (top, _, left, _), inside, u, v, _ = layer
    read = np.full((*inside.shape, 2), np.nan)
    read[inside] = np.column_stack([u, v])
    assert read[8 - top, 8 - left] == pytest.approx([0.5, 0.5], abs=1e-6)


def test_a_sprite_keeps_its_place_in_a_turned_quad():
    """The quad's right side is at the top of the screen."""
    quad = [[0, 10], [0, 0], [10, 10]]
    part = geometry.part_of_quad(quad, [0.25, 0.5, 0.5, 0.25])
    assert np.array(part).tolist() == [[5, 7.5], [5, 2.5], [7.5, 7.5]]


def test_a_mesh_interpolates_its_vertex_alpha_by_points_not_coordinates():
    """The texture coordinates are listed in a different order than the points, which can happen in
    an .obj."""
    mesh = {
        "points": [[0.0, 0.0], [16.0, 0.0], [0.0, 16.0]],
        "coords": [[0.0, 1.0], [0.0, 0.0], [1.0, 0.0]],
        "faces": [[0, 1, 2]],
        "face_coords": [[1, 2, 0]],
        "alphas": [0.0, 1.0, 0.0],
    }
    shape = geometry.Mesh(mesh).shape([[1, 0, 0], [0, 1, 0]], 1.0)
    [layer] = shape.layers(20, 20)
    (top, _, left, _), inside, _, _, vertex_alpha = layer
    read = np.full(inside.shape, np.nan)
    read[inside] = vertex_alpha
    assert read[0 - top, 14 - left] == pytest.approx(14.5 / 16)
    assert read[14 - top, 0 - left] == pytest.approx(0.5 / 16)


def test_a_mesh_lies_over_itself_in_layers():
    """The first two triangles make a square, and each pixel centered on the edge they share must be
    drawn by only one of them. The third covers a corner of the square again."""
    mesh = {
        "points": [[0.0, 0.0], [8.0, 0.0], [8.0, 8.0], [0.0, 8.0], [4.0, 0.0], [0.0, 4.0]],
        "coords": [[0.0, 0.0]] * 6,
        "faces": [[0, 1, 2], [0, 2, 3], [0, 4, 5]],
        "face_coords": [[0, 1, 2], [0, 2, 3], [0, 4, 5]],
    }
    under, over = geometry.Mesh(mesh).shape([[1, 0, 0], [0, 1, 0]], 1.0).layers(8, 8)
    assert under[1].all()
    rows, columns = np.indices((8, 8))
    # The pixels centered on the third triangle's long edge are left out, since a triangle only gets
    # the ones on its top and left edges.
    assert np.array_equal(over[1], rows + columns < 3)


def test_the_videos_own_color_survives_the_way_to_rgb_and_back():
    """The color alternates from one pixel of the half-size color planes to the next. `to_video` has
    to keep this pattern, which a plain downscale blurs by over 20 levels."""
    core = vs.core
    gray = core.std.BlankClip(format=vs.YUV420P10, width=2, height=64, length=1, color=[500] * 3)
    red = core.std.BlankClip(gray, color=[500, 480, 600])
    source = core.std.StackHorizontal([gray, red] * 16)
    rgb = core.resize.Bicubic(source, format=vs.RGBS, matrix_in_s="170m", range_in_s="limited")
    back = bake.to_video(rgb, source.format)
    for plane in (1, 2):
        difference = np.subtract(back.get_frame(0)[plane], source.get_frame(0)[plane], dtype=int)
        assert np.abs(difference).max() <= 3


def test_shrink_averages_by_the_area_each_pixel_covers():
    """Shrinks four pixels to three by averaging them with the same shares as OpenCV's
    INTER_AREA."""
    image = np.array([[[0.0], [4.0], [8.0], [12.0]]], np.float32)
    rows = textures.area_weights(1, 1, 0, 1)
    columns = textures.area_weights(4, 3, 0, 3)
    assert textures.shrink(image, rows, columns)[0, :, 0] == pytest.approx([1.0, 6.0, 11.0])


# The expected values come from a prototype that sampled the textures with OpenCV, which the
# renderer was matched to.
@pytest.mark.parametrize(
    "material, time, alpha, u, v, expected",
    [
        (
            "Eff_UI_MoonBossFight_Boshi_Aura02",
            80.3,
            0.8,
            0.209322,
            0.428947,
            [0.120852, 0.21149, 0.302129],
        ),
        (
            "Eff_UI_MoonBossFight_Boshi_Aura02",
            80.3,
            0.8,
            0.807288,
            0.381579,
            [0.046994, 0.082239, 0.117484],
        ),
        (
            "Eff_UI_MoonBossFight_Boshi_Aura03",
            78.9,
            0.55,
            0.325593,
            0.476316,
            [0.036191, 0.054858, 0.052831],
        ),
        (
            "Eff_UI_MoonBossFight_Boshi_Aura03",
            78.9,
            0.55,
            0.923559,
            0.571053,
            [0.012557, 0.027274, 0.0482],
        ),
    ],
)
def test_ring_ports_match_the_prototype(card, material, time, alpha, u, v, expected):
    draw = {"material": material, "time": time, "color": [0.4, 0.7, 1.0]}
    if material.endswith("Aura02"):
        draw |= {"port": "uv_move_2mask_particle", "streams": {"texcoord1": [0.0] * 4}}
    else:
        draw |= {"port": "dissolve_particle"}
    shader = card.shader(draw)
    light = shader.run(np.array([u], np.float32), np.array([v], np.float32), alpha)
    assert light[0, :3] == pytest.approx(expected, abs=1e-4)


# Values from the game's own Freasnal_Screen_Cube program, which namecards' dxbc.py ran with the
# card's camera and its grays for the two empty texture slots. The pixel at x 608 is on one of the
# brightest stars in row 300.
@pytest.mark.parametrize(
    "box, expected",
    [
        ((300, 301, 700, 702), [[0.069365, 0.155983, 0.269820], [0.068630, 0.151655, 0.255443]]),
        ((300, 301, 608, 609), [[0.121703, 0.343115, 0.756126]]),
    ],
)
def test_starfield_matches_the_game_program(card, box, expected):
    bands = next(step["bands"] for step in card.frames[45] if "bands" in step)
    shader = bands["starfield"] | {"clock": 78.05}
    field = card.starfield(shader, (1440, 2560), box)
    assert field[0] == pytest.approx(np.array(expected), abs=2e-4)


# Pixels of the moon Dottore's card with their colors from 0 to 255, drawn over a gray of 0.25 with
# the text left out. The first frame shows the flash at its peak, the second shows it fading, and
# the third shows the settled card. The pins sit on the flash, the corners, the ring around the
# screen, the circuits, the symbol, the halo, the starfield, one of 00_Dot's dots and one of
# 01_Cube's squares.
PINNED = {
    17: [
        (808, 315, (91.18, 166.7, 255.0)),
        (143, 353, (138.49, 255.0, 255.0)),
        (22, 909, (56.64, 70.16, 97.63)),
    ],
    24: [
        (305, 302, (30.04, 85.94, 203.53)),
        (558, 529, (42.25, 68.61, 122.0)),
        (720, 233, (49.94, 77.46, 129.16)),
        (149, 197, (67.87, 255.0, 255.0)),
        (274, 441, (54.14, 139.45, 255.0)),
    ],
    45: [
        (182, 1070, (61.34, 86.46, 133.42)),
        (472, 543, (73.8, 137.49, 175.88)),
        (728, 443, (47.43, 84.64, 132.07)),
        (401, 387, (17.55, 36.39, 76.99)),
    ],
}


# Rerir's pixels are drawn the same way. The emblem dissolves in during the first frame, the
# background opens in the second, and the card has settled in the third. The pins sit on the emblem,
# its shadow, the flash, the panels, the auras, Img6, a ray, the smoke, the line, 00_Wave's streaks,
# the shock ring 01_Wave, one of 00_Dot's dots, one of 02_Dot's and the red ring Eff_UI_Img3. Two
# pins of the settled frame are on a part of Img6 where the light adds up past white. They check
# that each draw is limited to white.
RERIR_PINNED = {
    15: [
        (554, 168, (80.32, 66.03, 71.17)),
        (556, 450, (127.03, 31.34, 72.91)),
        (551, 220, (131.35, 2.83, 33.6)),
    ],
    30: [
        (550, 151, (91.8, 2.32, 30.87)),
        (543, 609, (242.78, 21.17, 99.96)),
        (376, 688, (126.0, 0.0, 16.28)),
        (614, 621, (151.34, 16.68, 58.16)),
        (479, 341, (184.08, 15.19, 67.99)),
        (714, 167, (222.74, 5.28, 87.49)),
        (497, 360, (218.3, 19.86, 81.76)),
        (654, 273, (103.87, 4.68, 26.38)),
        (496, 218, (138.87, 59.67, 81.9)),
        (492, 686, (119.01, 5.15, 38.83)),
    ],
    60: [
        (615, 282, (97.11, 29.1, 51.69)),
        (555, 153, (67.15, 0.54, 23.83)),
        (846, 529, (71.21, 45.75, 53.76)),
        (512, 558, (247.79, 12.46, 106.06)),
        (536, 332, (250.39, 13.87, 117.29)),
        (195, 504, (96.0, 4.0, 54.0)),
        (565, 551, (143.73, 15.28, 50.98)),
        (563, 375, (173.39, 22.84, 67.25)),
        (560, 538, (165.85, 22.74, 65.59)),
    ],
}


# Three of the four dialog cards are flat, and Dottore's stands in for them here. Shouki's is in
# perspective. The pins sit on the emblem as it grows in, lands and settles. Frame 9 of both cards
# and frame 18 of Shouki's also have a pin on the first streak of light.
DIALOG_PINNED = {
    DOTTORE: {
        9: [(672, 495, (252.63, 9.29, 8.79)), (629, 590, (174.68, 46.89, 44.62))],
        18: [(571, 562, (118.5, 50.65, 45.5))],
        45: [(633, 449, (118.96, 50.47, 45.25)), (327, 446, (44.49, 39.5, 39.5))],
    },
    SHOUKI: {
        9: [(1537, 662, (252.08, 8.61, 8.56)), (1156, 524, (137.78, 53.84, 60.55))],
        18: [(1477, 528, (118.55, 50.46, 45.27)), (633, 470, (89.82, 61.45, 64.28))],
        45: [(1515, 559, (118.93, 50.48, 45.26))],
    },
}

# Only Rhinedottir's card has a Spine mesh and the port scene_one_channel_particle. This frame also
# has the port uv_move_new_particle, which Metatron's card uses too.
RHINEDOTTIR_PINNED = {
    60: [
        (796, 486, (214.64, 217.52, 250.57)),
        (69, 825, (214.88, 213.37, 209.88)),
        (443, 848, (80.01, 75.72, 69.04)),
    ],
}

# Metatron's pins are taken at three moments. During the title's glitch they are on its black copies
# and a star. In the burst they are on the glitter, a shockwave, a ray and the title's flash. On the
# settled card they are on the noise behind the title, an aura, the line, a star chain, the title
# and a white corner.
METATRON_PINNED = {
    8: [(43, 773, (62.18, 46.57, 253.18)), (462, 761, (188.15, 170.24, 188.15))],
    26: [
        (33, 224, (188.83, 123.03, 97.5)),
        (1846, 788, (201.62, 220.69, 253.43)),
        (41, 1011, (175.94, 120.39, 93.52)),
        (1068, 589, (252.49, 182.28, 219.49)),
    ],
    90: [
        (792, 717, (92.14, 120.03, 228.95)),
        (13, 9, (103.97, 112.0, 116.54)),
        (516, 775, (173.08, 167.08, 203.54)),
        (1898, 978, (75.5, 73.45, 84.13)),
        (1740, 565, (240.68, 245.7, 241.21)),
        (0, 0, (90.11, 114.84, 165.14)),
    ],
}

CARD_PINS = {
    STEM: PINNED,
    RERIR: RERIR_PINNED,
    RHINEDOTTIR: RHINEDOTTIR_PINNED,
    METATRON: METATRON_PINNED,
    **DIALOG_PINNED,
}

# Digests of the text events that were scored against the in-game recordings. Take them again after
# a new export, since it changes the events.
TEXT_DIGESTS = {
    STEM: "7f4519e30f82e0f0d2dc6409d9d2ceb78a82ec6501a9e0acf21b8395436a3031",
    RERIR: "92204f0ef45486f20fa053147d21547adb474087a26715206a396a63535830bd",
    DOTTORE: "324358036b28cb7c935b1d1e5582c8d8268d25856a9c8262b3e5473821313fc2",
    SHOUKI: "9e5a36361cf7828dd0a96cb7582e12a22b3f610c8a96a99e30790e440ab09aaf",
    "Cs_Natlan_AQ50030601_HDD": "720be7ce3637c89b074c61a709df48c79194290e100f00ae231a462b08fdf026",
    "Cs_ZD_AQ70091101_ED_Boy": "ac90d69037d684d9d5c80cf7a18acf118efb3987b0d85fc84ac9d82b5e80ad5e",
    RHINEDOTTIR: "0d93b1cbe1825f372169e9e03abd32c63999d78a678c6865052b1fce7891c014",
    METATRON: "57de4523f5c0baf29208ec12dbc84650a9c1f778327c0bf3f881cc90efb0193f",
}


def drawn_over(card, frame, level):
    shape = (1080, 1920, 3)
    no_text = (np.zeros(shape, np.float32), np.ones(shape, np.float32))
    return card.draw(frame, np.full(shape, level, np.float32), no_text)


@pytest.fixture(scope="module")
def pictures(request):
    """The pinned frames of the tests in this run, drawn eight at once to save time."""
    cards = {stem: find_card(stem) for stem in CARD_PINS}
    with ThreadPoolExecutor(8) as pool:
        drawings = {}
        for test in request.session.items:
            if "pictures" in test.fixturenames:
                params = test.callspec.params
                stem, frame = params["stem"], params["frame"]
                drawings[stem, frame] = pool.submit(drawn_over, cards[stem], frame, 0.25)
        yield drawings


@pytest.mark.parametrize(
    "stem, frame", [(stem, frame) for stem, pins in CARD_PINS.items() for frame in pins]
)
def test_drawn_parts_stay_within_a_level(pictures, stem, frame):
    """Allows a difference of one level, because float results differ a little between CPUs."""
    picture = pictures[stem, frame].result() * 255
    for x, y, expected in CARD_PINS[stem][frame]:
        assert picture[y, x] == pytest.approx(expected, abs=1.0)


def test_colors_past_black_or_white_are_drawn_over_as_black_or_white():
    """Limited range video can have such colors, which the game's 8-bit target can't store."""
    card = find_card(DOTTORE)
    for past, held in ((-0.2, 0.0), (1.3, 1.0)):
        assert np.array_equal(drawn_over(card, 45, past), drawn_over(card, 45, held))


def test_metatron_title_is_a_picture_in_every_language(metatron):
    """namecards exports a texture of the title for each language. The encode fails in a language
    without one."""
    titles = [
        material["sprites"]
        for material in metatron.data["materials"].values()
        if "sprites" in material
    ]
    assert titles
    for sprites in titles:
        assert set(sprites) == set(SUBTITLES_LANGUAGES)
        for name, _ in sprites.values():
            assert (data_folder() / "textures" / f"{name}.npz").exists()


@pytest.mark.parametrize("stem, digest", TEXT_DIGESTS.items())
def test_english_text_is_the_one_scored_against_the_game(stem, digest):
    events = find_card(stem).text.events("EN")
    assert hashlib.sha256("\n".join(events).encode()).hexdigest() == digest


def test_both_travelers_get_the_card(card):
    assert find_card(STEM.replace("_Boy", "_Girl")).data == card.data


@pytest.mark.parametrize("stem", [path.stem for path in data_folder().glob("*.json")])
def test_every_language_of_a_card_builds(stem):
    """Builds all lines to check that the card's data has their fade and slide curves, since the
    encode fails without them. A card needs all subtitle languages, because --default-sub picks the
    one it is drawn in."""
    text = find_card(stem).text
    assert set(text.data["languages"]) == set(SUBTITLES_LANGUAGES)
    for language in text.data["languages"]:
        assert text.events(language)


def test_bake_draws_each_card_frame_onto_its_own_video_frame(tmp_path, monkeypatch):
    """bake deals the frames out to several clips that draw them, and splices the results back
    between the video's own frames. A mistake in either step shows a card frame at the wrong
    time."""

    class StubBurns:
        def __init__(self, *args):
            pass

        def frame(self, index):
            return index

    def draw(index, picture, burned, language):
        assert burned == index
        assert language == "JP"
        return np.full_like(picture, (index + 1) / 100)

    card = SimpleNamespace(first=5, frames=[[]] * 40, draw=draw, script=lambda language: "")
    monkeypatch.setattr(bake, "find_card", lambda stem: card)
    monkeypatch.setattr(bake, "Burns", StubBurns)
    video = vs.core.std.BlankClip(
        format=vs.YUV420P10, width=16, height=16, length=50, color=[940, 512, 512]
    )
    baked = bake.bake(video, bake.CardJob("Cs_A", "JP", tmp_path, tmp_path))
    levels = [frame[0][0, 0] for frame in baked.frames()]
    # In limited range 10-bit video, black is 64 and white is 940, which are 876 levels apart.
    shown = [round((level - 64) / 876 * 100) for level in levels]
    assert shown == [100] * 5 + list(range(1, 41)) + [100] * 5


def test_burns_show_each_event_on_its_own_video_frame(tmp_path):
    """The burns start at the card's first video frame, and -fps_mode passthrough keeps ffmpeg from
    adding extra frames for the time before that."""
    require_filters("ass")
    job = bake.CardJob("Cs_A", "EN", tmp_path, tmp_path / "subs")
    header = BURN_HEADER.replace("{font}", "SDK_SC_Web")
    event = (
        r"Dialogue: 0,0:00:06.02,0:00:06.05,Card,,0,0,0,,{\an7\pos(0,0)\1c&H0000FF&\p1}"
        "m 0 0 l 512 0 512 288 0 288"
    )
    burns = bake.Burns(job, header + event + "\n", 178, 6, (36, 64))
    red = [1.0, 0.0, 0.0]
    shown = []
    for frame in range(6):
        black, white = burns.frame(frame)
        shown.append(black[0, 0].tolist() == red and white[0, 0].tolist() == red)
    assert shown == [False, False, False, True, False, False]


def test_text_looks_the_same_in_an_upscaled_video(tmp_path):
    """libass measures blur and perspective in layout pixels, so the fixed layout size in
    BURN_HEADER keeps both the same."""
    require_filters("ass")
    header = BURN_HEADER.replace("{font}", "SDK_SC_Web")
    event = (
        r"Dialogue: 0,0:00:00.00,0:00:01.00,Card,,0,0,0,,"
        r"{\an7\pos(156,94)\org(256,144)\fry40\blur20\p1}m 0 0 l 200 0 200 100 0 100"
    )
    shown = []
    for scale in (1, 2):
        job = bake.CardJob("Cs_A", "EN", tmp_path, tmp_path / str(scale))
        burns = bake.Burns(job, header + event + "\n", 0, 1, (270 * scale, 480 * scale))
        black, _ = burns.frame(0)
        shown.append(black.reshape(270, scale, 480, scale, 3).mean(axis=(1, 3)))
    small, large = shown
    assert small.max() > 0.9
    assert np.abs(large - small).max() < 0.1


def test_running_burns_do_not_hold_their_folder(tmp_path):
    """A cancel deletes the folder right after the worker exits, while the worker's burns may still
    be shutting down. Windows refuses to delete the working directory of a running process, so the
    burns have to use another one."""
    require_filters("ass")
    job = bake.CardJob("Cs_A", "EN", tmp_path, tmp_path / "subs")
    header = BURN_HEADER.replace("{font}", "SDK_SC_Web")
    burns = bake.Burns(job, header, 0, 2000, (36, 64))
    burns.frame(0)
    try:
        assert all(process.poll() is None for process in burns.processes)
        shutil.rmtree(job.scripts)
    finally:
        for process in burns.processes:
            process.kill()
