"""The game's UI and particle shaders in numpy.

Each port is one shader pass, worked out for the pixels a quad or a mesh covers. The ports in PORTS
all take the same arguments.

    sample      reads a texture by name at u and v, one channel or all four
    u, v        the texture coordinates of the pixels
    time        the material's clock
    color       the particle's or Image's color
    alpha       its alpha, one number or one for each pixel
    material    the shader's keywords, textures and values as the game's material stores them
    streams     what the particle renderer puts in TEXCOORD0's z and w and in TEXCOORD1 to 3

A port that can read its textures by the pixels' place on the screen also takes `screen`, the x and
y of that place from 0 to 1 with y up.

They return four columns for each pixel, the light times its alpha and the alpha the blend takes. A
docstring names the options a port leaves out, and namecards refuses to export a material that turns
one of them on.
"""

from functools import partial

lazy import numpy as np


# The screen the display list places everything on.
SCREEN = (2560, 1440)


def rgb(source: dict, name: str):
    return np.asarray(source[name][:3], np.float32)


def opacity_and_color(read, values: dict, alpha_switch: str, color_switch: str):
    """The opacity and the color that two switches pick from a texture. The first one counts alpha
    first and then red, green and blue. The second one counts RGB first and then each channel as a
    gray, which comes back as a single column.

    `read` gives the one `channel` it is called with, or all four.
    """
    alpha = (3, 0, 1, 2)[int(values[alpha_switch])]
    gray = int(values[color_switch]) - 1
    if gray < 0:
        texels = read()
        return texels[..., alpha], texels[..., :3]
    opacity = read(channel=alpha)
    color = opacity if gray == alpha else read(channel=gray)
    return opacity, color[..., None]


def joined(shown, mask, values: dict, toggle: str):
    return shown + mask if values[toggle] == 1 else shown * mask


def tint(values: dict, color):
    tinted = values["_ColorBrightness"] * color * rgb(values, "_MainColor")
    return tinted * rgb(values, "_DayColor")


def gain(values: dict, alpha):
    return values["_DayColor"][3] * values["_AlphaBrightness"] * alpha * values["_MainColor"][3]


def ui_output(values: dict, light, opacity):
    """What a UI shader puts on the screen. The blend's alpha is 0 for an additive material.

    The light is held to 1 before the alpha multiplies it, because the game draws its UI into an
    8-bit target through the passes without `HDR` in their names.
    """
    additive = values["_SrcBlendMode"] == 5 and values["_DstBlendMode"] == 1
    blend = np.zeros(len(opacity), np.float32) if additive else opacity
    return np.c_[np.minimum(light, 1) * opacity[..., None], blend]


def flipped(values: dict, texture: str, across, along):
    if values[f"{texture}_FlipU"]:
        across = 1 - across
    if values[f"{texture}_FlipV"]:
        along = 1 - along
    if values[f"{texture}_SwapUV"]:
        across, along = along, across
    texel_u, texel_v = values[f"{texture}_TexelSize"][:2]
    if values[f"{texture}_ClampU"]:
        across = np.clip(across, texel_u / 2, 1 - texel_u / 2)
    if values[f"{texture}_ClampV"]:
        along = np.clip(along, texel_v / 2, 1 - texel_v / 2)
    return across, along


def scroll(values: dict, texture: str, time: float, shift=0.0):
    return values[f"{texture}_Uspeed"] * time + shift, values[f"{texture}_Vspeed"] * time + shift


def moved_texture(
    sample,
    material: dict,
    texture: str,
    u,
    v,
    step_u,
    step_v,
    switch: str | None = None,
    channel: int | None = None,
):
    """A texture moved by a step, or Unity's white where the material leaves it empty. `channel` is
    the one channel to read, and `switch` names the value that picks it."""
    values, names = material["values"], material["textures"]
    if switch:
        channel = int(values[switch])
    if texture not in names:
        shape = (len(u), 4) if channel is None else len(u)
        return np.ones(shape, np.float32)
    scale_u, scale_v, offset_u, offset_v = values[f"{texture}_ST"]
    mirror = values[f"{texture}_MirrorAdapt"]
    across = u * scale_u + offset_u + mirror[0] * step_u
    along = v * scale_v + offset_v + mirror[1] * step_v
    return sample(names[texture], *flipped(values, texture, across, along), channel)


def particle_texture(
    sample,
    material: dict,
    texture: str,
    u,
    v,
    time: float,
    random,
    screen,
    shift=0.0,
    switch: str | None = None,
):
    """One of UI_Dissolve_Common_Particle's textures. MirrorAdapt scales only the scroll here, and
    not the random offset or the noise's shift. One the material leaves empty reads white."""
    values = material["values"]
    if texture not in material["textures"]:
        return np.ones(len(u) if switch else (len(u), 4), np.float32)
    if values.get(f"{texture}UVSwitch"):
        u, v = screen
    only = int(values[switch]) if switch else None
    scale_u, scale_v, offset_u, offset_v = values[f"{texture}_ST"]
    mirror = values[f"{texture}_MirrorAdapt"]
    jitter = values.get(f"{texture}UVRandomToggle", 0.0)
    step_u, step_v = scroll(values, texture, time)
    across = u * scale_u + offset_u + step_u % 1 * mirror[0] + random[0] * jitter + shift
    along = v * scale_v + offset_v + step_v % 1 * mirror[1] + random[1] * jitter + shift
    return sample(material["textures"][texture], *flipped(values, texture, across, along), only)


def particle_mask(values: dict, texture: str, shade):
    if values[f"{texture}InvertToggle"]:
        shade = 1 - shade
    offset, softness = values[f"{texture}GradientOffset"], values[f"{texture}GradientSoftness"]
    return np.clip((shade + offset) / softness, 0, 1)


def dissolve_particle(
    sample,
    u,
    v,
    time: float,
    color,
    alpha,
    material: dict,
    streams: dict | None = None,
    screen=None,
):
    """miHoYo/UI/UI_Dissolve_Common_Particle's DEFAULT pass.

    `_MainTex` is an Image's sprite and reads white where there is none. Left out are mip biases and
    the edge and dissolve mask textures, among others.
    """
    keywords, values = material["keywords"], material["values"]
    random = streams["texcoord0_zw"] if streams else (0.0, 0.0)
    texture = partial(
        particle_texture, sample, material, u=u, v=v, time=time, random=random, screen=screen
    )

    noise = 0.0
    if "ENABLE_NOISE_TEX_ON" in keywords:
        shade = texture("_NoiseTex", switch="_NoiseTexChannelSwitch")
        noise = values["_Noise_Brightness"] * (shade + values["_Noise_Offset"])
        if values["_NoiseMaskTexToggle"]:
            shade = texture("_NoiseMaskTex", switch="_NoiseMaskTexChannelSwitch")
            noise = noise * particle_mask(values, "_NoiseMaskTex", shade)

    main = np.ones((len(u), 4), np.float32)
    if "_MainTex" in material["textures"]:
        main = sample(material["textures"]["_MainTex"], u + noise, v + noise)
    light, opacity = main[..., :3], main[..., 3]

    if "ENABLE_BASE_TEX_ON" in keywords:
        shift = noise * values["_NoiseIntensityOnBaseTex"]
        if values["_BaseTexColorChannelSwitch"] == 4:
            base = texture("_BaseTex", shift=shift)
            base_light = base[..., :3]
            base_alpha = base[..., int(values["_BaseTexAlphaChannelSwitch"])]
        else:
            base_alpha = texture("_BaseTex", shift=shift, switch="_BaseTexAlphaChannelSwitch")
            shade = texture("_BaseTex", shift=shift, switch="_BaseTexColorChannelSwitch")
            offset, softness = values["_BaseTexGradientOffset"], values["_BaseTexGradientSoftness"]
            share = np.clip((shade + offset) / softness, 0, 1)[..., None]
            dark = rgb(values, "_BaseTexLerpColorDark")
            base_light = dark + share * (rgb(values, "_BaseTexLerpColorLight") - dark)
        light = base_light * rgb(values, "_BaseColor") * light
        opacity = base_alpha * values["_BaseTexAlphaBrightness"] * opacity

    if "ENABLE_DISSOLVE_ON" in keywords:
        shift = noise * values["_NoiseIntensityOnDissolve"]
        dissolved = texture("_DissolveTex", shift=shift, switch="_DissolveTexChannelSwitch")
        if values["_DissolveTexInvertToggle"]:
            dissolved = 1 - dissolved
        by_alpha, fixed = "_VertColADissolve", "_DissolveVal"
        if values["_DirectionDissolveToggle"]:
            by_alpha, fixed = "_VertColADirectionDissolve", "_DirectionDissolveValue"
            direction = rgb(values, "_DirectionDissolveDir")
            direction = direction / np.linalg.norm(direction)
            along = u * direction[0] + v * direction[1]
            dissolved = along + values["_DirectionDissolveTexWeight"] * (dissolved - along)
        progress = 1 - alpha if values[by_alpha] else values[fixed]

        fade, width = values["_DissolveEdgeFade"], values["_DissolveEdgeColorWidth"]
        edge_fade = values["_DissolveEdgeColorFade"]
        # The threshold runs past both ends to show no edge at progress of 0 or 1.
        reach = max(fade, width)
        threshold = progress * (2 * reach + 1) - reach
        unburnt = np.clip((dissolved - threshold - width + edge_fade) / edge_fade, 0, 1)[..., None]
        edge = rgb(values, "_DissolveEdgeColor")
        light = edge + unburnt * (light - edge)
        opacity = opacity * np.clip((dissolved - threshold) / fade, 0, 1)

    if "ENABLE_MASK_TEX_ON" in keywords:
        shift = noise * values["_NoiseIntensityOnMask"]
        shade = texture("_MaskTex", shift=shift, switch="_MaskTexChannelSwitch")
        opacity = opacity * particle_mask(values, "_MaskTex", shade)

    light = light * values["_ColorBrightness"] * rgb(values, "_MainColor")
    if values["_VertexColorRGBToggle"]:
        light = light * color
    if values["_VertexColorAToggle"]:
        opacity = opacity * alpha
    return ui_output(values, light, np.clip(opacity * values["_AlphaBrightness"], 0, 1))


def four_texs_texture(
    sample,
    material: dict,
    streams: dict,
    texture: str,
    u,
    v,
    time: float,
    shift=0.0,
    jitter=0.0,
    switch: str | None = None,
):
    """One of the Dissolve_4Texs shaders' textures, moved by its scroll, the noise's shift and
    `jitter` times the particle's random offset."""
    random_u, random_v = streams["texcoord0_zw"]
    step_u, step_v = scroll(material["values"], texture, time, shift)
    step_u, step_v = step_u + jitter * random_u, step_v + jitter * random_v
    return moved_texture(sample, material, texture, u, v, step_u, step_v, switch)


def four_texs_lerp(values: dict, streams: dict, shade):
    """The Dissolve_4Texs shaders' color, lerped between the material's or the particle's two."""
    share = shade * values["_LerpAlphaScaler"]
    if values["_UseCustom2ColorToggle"] == 1:
        dark, light = rgb(streams, "texcoord1"), rgb(streams, "texcoord2")
    else:
        dark, light = rgb(values, "_LerpColorDark"), rgb(values, "_LerpColorLight")
    return dark + np.clip(share, 0, 1)[..., None] * (light - dark)


def dissolve_4texs(sample, u, v, time: float, color, alpha, material: dict, streams: dict):
    """miHoYo/UI/Particle/Dissolve_4Texs's MAIN pass."""
    keywords, values = material["keywords"], material["values"]
    texture = partial(four_texs_texture, sample, material, streams, u=u, v=v, time=time)

    noise = 0.0
    if "_NOISETEXTOGGLE_ON" in keywords:
        jitter = values["_NoiseTexUVRandomToggle"]
        shade = texture("_NoiseTex", jitter=jitter, switch="_NoiseTexChannelSwitch")
        noise = (shade - values["_Noise_Offset"]) * values["_Noise_Brightness"]
    dissolved = texture(
        "_DissolveTex",
        shift=noise,
        jitter=values["_DissolveTexUVRandomToggle"],
        switch="_DissolveTexChannelSwitch",
    )
    base_shift = noise if "_NOISETEXTOGGLEONBASETEX_ON" in keywords else 0.0
    base = partial(texture, "_BaseTex", shift=base_shift)

    if values["_BaseTexAlphaChannelSwitch"] != 4:
        dissolved = base(switch="_BaseTexAlphaChannelSwitch") * dissolved
    left = 1 - alpha * values["_MainColor"][3]
    opacity = np.clip((dissolved - left) * values["_AlphaEdgeFade"], 0, 1)
    opacity = np.clip(opacity * values["_AlphaBrightness"], 0, 1) * values["_DayColor"][3]
    if "_MASKTEXTOGGLE_ON" in keywords:
        scale_u, scale_v, offset_u, offset_v = values["_MaskTex_ST"]
        across, along = u * scale_u + offset_u, v * scale_v + offset_v
        coordinates = flipped(values, "_MaskTex", across, along)
        only = int(values["_MaskTexChannelSwitch"])
        opacity = opacity * sample(material["textures"]["_MaskTex"], *coordinates, only)

    if values["_BaseTexColorChannelSwitch"] == 4:
        light = base()[..., :3]
    else:
        light = four_texs_lerp(values, streams, base(switch="_BaseTexColorChannelSwitch"))
    return ui_output(values, light * tint(values, color), opacity)


def dissolve_4texs_remap(sample, u, v, time: float, color, alpha, material: dict, streams: dict):
    """miHoYo/UI/Particle/Dissolve_4Texs_Remap's first pass, its plain one.

    It is `dissolve_4texs` with the particle's alpha remapped. The noise and the mask are left out.
    """
    values = material["values"]
    texture = partial(four_texs_texture, sample, material, streams, u=u, v=v, time=time)
    jitter = values["_DissolveTexUVRandomToggle"]
    dissolved = texture("_DissolveTex", jitter=jitter, switch="_DissolveTexChannelSwitch")

    remapped = 1 - 2 * alpha * values["_MainColor"][3]
    opacity = np.clip((dissolved - remapped) * values["_AlphaEdgeFade"], 0, 1)
    opacity = opacity * texture("_BaseTex", switch="_BaseTexAlphaChannelSwitch")
    opacity = np.clip(opacity * values["_AlphaBrightness"], 0, 1) * values["_DayColor"][3]
    shade = texture("_BaseTex", switch="_BaseTexColorChannelSwitch")
    light = four_texs_lerp(values, streams, shade) * tint(values, color)
    return ui_output(values, light, opacity)


def uv_move_2mask_particle(sample, u, v, time: float, color, alpha, material: dict, streams: dict):
    """miHoYo/UI/Particle/UVmove_2Mask's MAIN pass. TEXCOORD1's x and y are the particle's random
    offset.

    The alpha clip is left out, and so is the depth glow, because a `_DepthBrightnessThrshold` of 0
    makes it 0 in the game too.
    """
    values = material["values"]
    random_u, random_v = streams["texcoord1"][:2]

    noise = 0.0
    if "_NOISETEXTOGGLE_ON" in material["keywords"]:
        jitter = values["_NoiseTex01UVmoveRandomToggle"]
        step_u, step_v = scroll(values, "_NoiseTex01", time)
        step = step_u + jitter * random_u, step_v + jitter * random_v
        switch = "_NoiseTex01ChannelToggle"
        shade = moved_texture(sample, material, "_NoiseTex01", u, v, *step, switch)
        noise = (shade + values["_Noise_Offset"]) * values["_Noise_Brightness"]

    # The masks' speeds go by other names than their textures.
    step = scroll(values, "_MaskTex", time, noise * values["_NoiseIntensityOnMask"])
    first = moved_texture(sample, material, "_MaskTexture", u, v, *step, "_MaskTexChannelToggle")
    first = first * values["_MaskTexScaler"]
    step = scroll(values, "_MaskTex02", time, noise * values["_NoiseIntensityOnMask02"])
    switch = "_MaskTex02ChannelToggle"
    second = moved_texture(sample, material, "_MaskTexture02", u, v, *step, switch)
    second = second * values["_MaskTex02Scaler"]
    masks = joined(first, second, values, "_2MaskTexBlendModeToggle")

    step_u, step_v = scroll(values, "_BaseTex", time, noise)
    step_u = step_u + values["_UmoveRandomToggle"] * random_u
    step_v = step_v + values["_VmoveRandomToggle"] * random_v
    base = partial(moved_texture, sample, material, "_BaseTex", u, v, step_u, step_v)
    switches = "_BaseTexAlphaChannelToggle", "_BaseTexColorChannelToggle"
    shown, light = opacity_and_color(base, values, *switches)
    shown = joined(shown * values["_BaseTexAlphaScaler"], masks, values, "_MaskTexBlendModeToggle")
    opacity = np.clip(np.clip(shown * gain(values, alpha), 0, 1) + values["_Alpha_BG"], 0, 1)
    return ui_output(values, light * tint(values, color), opacity)


def uv_move_new_particle(sample, u, v, time: float, color, alpha, material: dict, streams: dict):
    """miHoYo/UI/Particle_UVmove_New's MAIN pass. TEXCOORD1's x and y are the particle's random
    offset.

    The soft edge, the fade by distance and soft particles are left out.
    """
    keywords, values = material["keywords"], material["values"]
    random_u, random_v = streams["texcoord1"][:2]

    noise = 0.0
    if "_NOISETEXTOGGLE_ON" in keywords:
        # The noise scrolls without MirrorAdapt and is never flipped.
        scale_u, scale_v, offset_u, offset_v = values["_NoiseTex_ST"]
        jitter = values["_NoiseTexUVRandomToggle"]
        step_u, step_v = scroll(values, "_NoiseTex", time)
        across = u * scale_u + offset_u + step_u + jitter * random_u
        along = v * scale_v + offset_v + step_v + jitter * random_v
        only = int(values["_NoiseTexChannelSwitch"])
        shade = sample(material["textures"]["_NoiseTex"], across, along, only)
        noise = (shade + values["_Noise_Offset"]) * values["_Noise_Brightness"]

    step_u, step_v = scroll(values, "_BaseTex", time, noise)
    step_u = step_u + values["_BaseTexURandomToggle"] * random_u
    step_v = step_v + values["_BaseTexVRandomToggle"] * random_v
    base = partial(moved_texture, sample, material, "_BaseTex", u, v, step_u, step_v)
    switches = "_BaseTexAlphaChannelSwitch", "_BaseTexColorChannelSwitch"
    shown, light = opacity_and_color(base, values, *switches)
    shown = shown * values["_BaseTexAlphaBrightness"]
    if "_MASKTEXTOGGLE_ON" in keywords:
        step = scroll(values, "_MaskTex", time, noise * values["_NoiseIntensityOnMask"])
        mask = moved_texture(sample, material, "_MaskTex", u, v, *step, "_MaskTexChannelSwitch")
        mask = mask * values["_MaskTexBrightness"]
        shown = joined(shown, mask, values, "_MaskTexBlendModeToggle")
    opacity = np.clip(shown * gain(values, alpha), 0, 1)
    return ui_output(values, light * tint(values, color), opacity)


def uv_move_two_color_particle(
    sample, u, v, time: float, color, alpha, material: dict, streams: dict
):
    """miHoYo/UI/Particle/UVmove_TwoColor's MAIN pass. It never flips its base.

    The noise, the mask, the soft edge, the fade by distance and the random offsets are left out.
    """
    values = material["values"]
    scale_u, scale_v, offset_u, offset_v = values["_BaseTex_ST"]
    mirror = values["_BaseTex_MirrorAdapt"]
    step_u, step_v = scroll(values, "_BaseTex", time)
    across = u * scale_u + offset_u + step_u * mirror[0]
    along = v * scale_v + offset_v + step_v * mirror[1]
    base = partial(sample, material["textures"]["_BaseTex"], across, along)
    switches = "_BaseTexAlphaChannelSwitch", "_BaseTexColorChannelSwitch"
    shown, light = opacity_and_color(base, values, *switches)

    if values["_UseCustom2ColorToggle"] == 1:
        # A switch of 0 lerps by the red channel, as 1 does.
        share = light[..., :1]
        dark, bright = rgb(streams, "texcoord3"), rgb(streams, "texcoord2")
        light = dark + share * (bright - dark)
    opacity = np.clip(shown * values["_BaseTexAlphaBrightness"] * gain(values, alpha), 0, 1)
    return ui_output(values, light * tint(values, color), opacity)


def one_channel_particle(sample, u, v, time: float, color, alpha, material: dict, streams: dict):
    """miHoYo/UI/Particle/OneChannel_New's MAIN pass. It doubles both the color and the alpha."""
    values = material["values"]
    scale_u, scale_v, offset_u, offset_v = values["_BaseTex_ST"]
    across, along = u * scale_u + offset_u, v * scale_v + offset_v
    coordinates = flipped(values, "_BaseTex", across, along)

    def base(switch: str):
        only = int(values[switch])
        if only == 4:
            return np.ones(len(u), np.float32)
        return sample(material["textures"]["_BaseTex"], *coordinates, only)

    light = rgb(values, "_MainColor")
    if values["_UseCustom2ColorToggle"] == 1:
        share = base("_BaseTexColorChannelSwitch")[..., None]
        first, second = rgb(streams, "texcoord1"), rgb(streams, "texcoord2")
        light = first + share * (second - first)
    light = 2 * light * values["_ColorBrightness"] * color * rgb(values, "_DayColor")
    shown = base("_BaseTexAlphaChannelSwitch") * alpha * values["_MainColor"][3]
    opacity = np.clip(2 * shown * values["_AlphaBrightness"], 0, 1) * values["_DayColor"][3]
    return ui_output(values, np.broadcast_to(light, (len(u), 3)), opacity)


def scene_one_channel_particle(
    sample, u, v, time: float, color, alpha, material: dict, streams: dict
):
    """miHoYo/Particles/OneChannel_New's MAIN pass, the scene's version of `one_channel_particle`.

    The light probes are left out, and so is the soft particles' fade near the scene's depth.
    Nothing shows what depth a cutscene leaves there, and the recording has to judge it.
    """
    drawn = one_channel_particle(sample, u, v, time, color, alpha, material, streams)
    return drawn * material["values"]["_Alpha"]


def ui_base(sample, u, v, time: float, color, alpha, material: dict, streams=None):
    """miHoYo/UI/Base's DEFAULT pass.

    `color` is the Image's encoded back to sRGB, as the vertex program passes it on. Left out are
    the clip rect and `_TextureSampleAdd`, which the canvas sets only for alpha-only textures.
    """
    values = material["values"]
    texels = sample(material["textures"]["_MainTex"], u, v)
    light = texels[..., :3] * color * values["_ColorScaler"]
    return ui_output(values, light, texels[..., 3] * alpha)


def ui_default(sample, u, v, time: float, color, alpha, material: dict, streams=None):
    """Unity's built-in UI/Default shader.

    It is modeled on `ui_base` and unchecked, because the probe dumps hold no built-in shader.
    `color` is the Image's as stored, because Rerir's Shadow matched the recording only that way.
    """
    texels = sample(material["textures"]["_MainTex"], u, v)
    opacity = texels[..., 3] * alpha
    return np.c_[texels[..., :3] * color * opacity[..., None], opacity]


def ui_uv_move(sample, u, v, time: float, color, alpha, material: dict, streams=None):
    """miHoYo/UI/UI_UVMove's DEFAULT pass with both masks.

    `color` is the Image's raised back by 1/2.4, as the vertex program passes it on. Only the
    second mask scrolls by the fraction of its speed times the time. The noise, the random offsets
    and the clip of alphas below 0.001 are left out.
    """
    values = material["values"]
    step = scroll(values, "_BaseTex", time)
    base = partial(moved_texture, sample, material, "_BaseTex", u, v, *step)
    switches = "_BaseTexAlphaChannelSwitch", "_BaseTexColorChannelSwitch"
    shown, light = opacity_and_color(base, values, *switches)
    step = scroll(values, "_MaskTex", time)
    first = moved_texture(sample, material, "_MaskTex", u, v, *step, "_MaskTexChannelSwitch")
    step_u, step_v = scroll(values, "_MaskTex2", time)
    step = step_u % 1, step_v % 1
    second = moved_texture(sample, material, "_MaskTex2", u, v, *step, "_MaskTex2ChannelSwitch")

    shown = shown * values["_BaseTexAlphaBrightness"]
    mask = first * values["_MaskTexBrightness"]
    shown = joined(shown, mask, values, "_MaskTexBlendModeToggle")
    mask = second * values["_MaskTex2Brightness"]
    shown = joined(shown, mask, values, "_MaskTex2BlendModeToggle")
    shown = shown * (values["_MainColor"][3] * values["_AlphaBrightness"] * alpha)

    light = light * values["_ColorBrightness"]
    light = light * color * rgb(values, "_MainColor") * values["_ColorScaler"]
    return ui_output(values, light, np.clip(shown, 0, 1))


def random_distortion(
    sample, u, v, time: float, color, alpha, material: dict, streams=None, screen=None
):
    """miHoYo/UI/RandomDistortion's DEFAULT pass, two layers of drifting noise in a sprite.

    `color` is the Image's raised back by 1/2.4, as the vertex program passes it on. The material's
    `_Color`, which that program multiplies in first, is left out.
    """
    values, names = material["values"], material["textures"]
    across, along = screen if values["_NoiseUVSpace"] == 1 else (u, v)

    def placed(texture: str, step_u, step_v):
        scale_u, scale_v, offset_u, offset_v = values[f"{texture}_ST"]
        return across * scale_u + offset_u + step_u, along * scale_v + offset_v + step_v

    def distortion(layer: str):
        step_u, step_v = scroll(values, f"_NoiseTex{layer}", time)
        coordinates = placed(f"_NoiseTex{layer}", step_u % 1, step_v % 1)
        shade = sample(names["_NoiseTex"], *coordinates, int(values["_SwitchNoiseTexChannel"]))
        return (shade - 0.5) * values[f"_Noise{layer}_Brightness"]

    first, second = distortion("A"), distortion("B")
    only = int(values["_SwitchBaseTexChannel"])

    def noise(layer: str):
        step_u, step_v = scroll(values, f"_BaseTex{layer}", time)
        step_u, step_v = step_u % 1, step_v % 1
        # Both layers read both placements of the texture, and the second one drifts backwards.
        ahead = placed("_BaseTexA", step_u + first, step_v + first)
        back = placed("_BaseTexB", second - step_u, second - step_v)
        shade = sample(names["_BaseTex"], *ahead, only) * sample(names["_BaseTex"], *back, only)
        shade = np.maximum(np.abs(shade + values[f"_Base{layer}Offset"]), 1e-5)
        strength = shade ** values[f"_Base{layer}Contrast"] * values[f"_Base{layer}Strength"]
        dark = rgb(values, f"_ColorDark{layer}")
        lit = np.clip(strength, 0, 1)[..., None]
        return dark + lit * (rgb(values, f"_ColorLight{layer}") - dark)

    main = sample(names["_MainTex"], u, v)
    light = np.clip(noise("A") + noise("B"), 0, 1) * main[..., :3] * color * values["_ColorScaler"]
    return ui_output(values, light, main[..., 3] * alpha * values["_Alpha"])


PORTS = {
    port.__name__: port
    for port in (
        dissolve_particle,
        dissolve_4texs,
        dissolve_4texs_remap,
        uv_move_2mask_particle,
        uv_move_new_particle,
        uv_move_two_color_particle,
        one_channel_particle,
        scene_one_channel_particle,
        ui_base,
        ui_default,
        ui_uv_move,
        random_distortion,
    )
}


def freasnal_screen_cube(
    sample, x, y, time: float, color, material: dict, unset: dict, camera: float
):
    """The light of miHoYo/UI/Particle/Freasnal_Screen_Cube's plain pass. It draws BSKT's starfield.

    `x` and `y` are the pixel's place on the screen, from 0 to 1 with y up. `unset` holds the gray
    that the material's empty cube map and shine texture read. The camera stands `camera` pixels of
    the 1440p screen in front of its middle.

    The fake lighting is its dark color alone, because the material scales the world normal by 0.
    The mask is left out, because the channel its color reads is white everywhere. The alpha comes
    from the regions' cover in `bands`.
    """
    values = material["values"]
    aspect = (SCREEN[0] / SCREEN[1] - 1) * values["_UseScreenAspect"] + 1
    across = x * aspect * values["_ScreenTex_UTiling"] + time * values["_ScreenTex_USpeed"]
    along = y * values["_ScreenTex_VTiling"] + time * values["_ScreenTex_VSpeed"]
    screen = sample(material["textures"]["_ScreenTex"], across, along)[..., :3]
    cube = unset["_CubeMap"]
    light = cube + values["_CubeScreenLerp"] * (screen - cube)
    light = light * values["_ColorBrightness"] * color
    shone = np.maximum(light, 1e-4) ** values["_ShinePower"] * values["_ShineBrightness"]
    light = light + unset["_ShineTex"] * (shone - light)

    aside = np.hypot((x - 0.5) * SCREEN[0], (y - 0.5) * SCREEN[1])
    facing = camera / np.hypot(camera, aside)
    fresnel = np.maximum(values["_Fresnal_Scale"] * (1 - facing), 1e-4) ** values["_Fresnal_Power"]
    fresnel = fresnel[..., None]
    edge = rgb(values, "_Fresnal_Color") * values["_FresnalColorBrightness"]
    # The program applies the fresnel twice, to the edge color and to the lerp toward it.
    light = light + fresnel * (edge * fresnel - light)
    return light * rgb(values, "_FakeDarkColor")
