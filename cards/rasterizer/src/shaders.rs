//! The game's UI and particle shaders.
//!
//! Each port is one shader pass, worked out for one pixel at a time. Its `new` reads the material,
//! and its `pixel` gives the light times its alpha and the alpha the blend takes. A port's comment
//! names the options it leaves out. namecards refuses to export a material that turns one of them
//! on, apart from the soft particles of `SceneOneChannelParticle` and the alpha clip of `UiUvMove`.

use std::sync::Arc;

use crate::material::Material;
use crate::texture::{Image, Spot};

use pyo3::exceptions::PyKeyError;
use pyo3::prelude::*;

pub struct Pixel {
    pub u: f32,
    pub v: f32,
    /// The alpha of the particle or Image there.
    pub alpha: f32,
    /// The place on the screen, from 0 to 1 with y up.
    pub screen: [f32; 2],
}

pub trait Port: Send + Sync {
    fn pixel(&self, at: &Pixel) -> [f32; 4];

    fn run(&self, pixels: &[Pixel], drawn: &mut Vec<[f32; 4]>) {
        drawn.extend(pixels.iter().map(|at| self.pixel(at)));
    }
}

pub fn build_port(name: &str, material: &Material) -> PyResult<Box<dyn Port>> {
    Ok(match name {
        "dissolve_particle" => Box::new(DissolveParticle::new(material)?),
        "dissolve_4texs" => Box::new(Dissolve4Texs::new(material)?),
        "dissolve_4texs_remap" => Box::new(Dissolve4TexsRemap::new(material)?),
        "uv_move_2mask_particle" => Box::new(UvMove2MaskParticle::new(material)?),
        "uv_move_new_particle" => Box::new(UvMoveNewParticle::new(material)?),
        "uv_move_two_color_particle" => Box::new(UvMoveTwoColorParticle::new(material)?),
        "one_channel_particle" => Box::new(OneChannelParticle::new(material)?),
        "scene_one_channel_particle" => Box::new(SceneOneChannelParticle::new(material)?),
        "ui_base" => Box::new(UiBase::new(material)?),
        "ui_default" => Box::new(UiDefault::new(material)?),
        "ui_uv_move" => Box::new(UiUvMove::new(material)?),
        "random_distortion" => Box::new(RandomDistortion::new(material)?),
        _ => return Err(PyKeyError::new_err(name.to_owned())),
    })
}

fn build_if<T>(on: bool, build: impl FnOnce() -> PyResult<T>) -> PyResult<Option<T>> {
    if on { build().map(Some) } else { Ok(None) }
}

fn per_channel(channel: impl Fn(usize) -> f32) -> [f32; 3] {
    std::array::from_fn(channel)
}

fn clip(value: f32) -> f32 {
    value.clamp(0.0, 1.0)
}

/// The color a share of the way from `dark` to `light`.
fn lerp(dark: [f32; 3], light: [f32; 3], share: f32) -> [f32; 3] {
    per_channel(|c| dark[c] + share * (light[c] - dark[c]))
}

/// What a UI shader puts on the screen. The blend's alpha is 0 for an additive material.
///
/// The light is held to 1 before the alpha multiplies it, because the game draws its UI into an
/// 8-bit target through the passes without `HDR` in their names.
struct Output {
    additive: bool,
}

impl Output {
    fn new(material: &Material) -> PyResult<Self> {
        let blend = (
            material.number("_SrcBlendMode")?,
            material.number("_DstBlendMode")?,
        );
        Ok(Self {
            additive: blend == (5.0, 1.0),
        })
    }

    fn finish(&self, light: [f32; 3], opacity: f32) -> [f32; 4] {
        let [red, green, blue] = light.map(|value| value.min(1.0) * opacity);
        let alpha = if self.additive { 0.0 } else { opacity };
        [red, green, blue, alpha]
    }
}

/// The color that multiplies a particle shader's light.
fn tint(material: &Material) -> PyResult<[f32; 3]> {
    let brightness = material.single("_ColorBrightness")?;
    let (main, day) = (material.rgb("_MainColor")?, material.rgb("_DayColor")?);
    Ok(per_channel(|c| {
        brightness * material.color[c] * main[c] * day[c]
    }))
}

/// What a particle shader's alpha is multiplied by.
struct Gain {
    brightness: f32,
    main: f32,
}

impl Gain {
    fn new(material: &Material) -> PyResult<Self> {
        let brightness = material.alpha("_DayColor")? * material.number("_AlphaBrightness")?;
        Ok(Self {
            brightness: brightness as f32,
            main: material.alpha("_MainColor")? as f32,
        })
    }

    fn apply(&self, alpha: f32) -> f32 {
        self.brightness * alpha * self.main
    }
}

/// How two masks join, by a toggle that adds them instead of multiplying.
struct Join {
    adds: bool,
}

impl Join {
    fn new(material: &Material, toggle: &str) -> PyResult<Self> {
        Ok(Self {
            adds: material.number(toggle)? == 1.0,
        })
    }

    fn apply(&self, shown: f32, mask: f32) -> f32 {
        if self.adds {
            shown + mask
        } else {
            shown * mask
        }
    }
}

/// The opacity and the color that two switches pick from a texture. The first one counts alpha
/// first and then red, green and blue. The second one counts RGB first and then each channel as a
/// gray.
struct Picks {
    alpha: usize,
    gray: Option<usize>,
}

impl Picks {
    /// The names of the two switches end in `kind`, which is Switch or Toggle.
    fn new(material: &Material, kind: &str) -> PyResult<Self> {
        let alpha = material.switch(&format!("_BaseTexAlphaChannel{kind}"))?;
        let color = material.switch(&format!("_BaseTexColorChannel{kind}"))?;
        Ok(Self {
            alpha: [3, 0, 1, 2][alpha],
            gray: color.checked_sub(1),
        })
    }

    fn pick(&self, texel: &Texel) -> (f32, [f32; 3]) {
        let opacity = texel.read(self.alpha);
        let color = match self.gray {
            Some(gray) => [texel.read(gray); 3],
            None => texel.read_rgb(),
        };
        (opacity, color)
    }
}

/// A place in a texture, or Unity's white where the material leaves the texture empty.
struct Texel<'a>(Option<(&'a Image, Spot)>);

impl Texel<'_> {
    fn read(&self, channel: usize) -> f32 {
        self.0.map_or(1.0, |(image, at)| image.read(at, channel))
    }

    fn read_rgb(&self) -> [f32; 3] {
        self.0.map_or([1.0; 3], |(image, at)| image.read_rgb(at))
    }
}

/// A texture's scale and offset.
struct Tiling {
    scale: [f32; 2],
    offset: [f32; 2],
}

impl Tiling {
    fn new(material: &Material, texture: &str) -> PyResult<Self> {
        let numbers = material.numbers::<4>(&format!("{texture}_ST"))?;
        let [scale_u, scale_v, offset_u, offset_v] = numbers.map(|value| value as f32);
        Ok(Self {
            scale: [scale_u, scale_v],
            offset: [offset_u, offset_v],
        })
    }

    fn apply(&self, u: f32, v: f32) -> (f32, f32) {
        (
            u * self.scale[0] + self.offset[0],
            v * self.scale[1] + self.offset[1],
        )
    }
}

/// The flips, the swap and the clamps a material sets on one of its textures.
struct Flips {
    u: bool,
    v: bool,
    swap: bool,
    clamp_u: Option<[f32; 2]>,
    clamp_v: Option<[f32; 2]>,
}

impl Flips {
    fn new(material: &Material, texture: &str) -> PyResult<Self> {
        let is_on = |option: &str| material.is_on(&format!("{texture}_{option}"));
        let [texel_u, texel_v] = material.numbers::<2>(&format!("{texture}_TexelSize"))?;
        let edges = |texel: f64| [(texel / 2.0) as f32, (1.0 - texel / 2.0) as f32];
        Ok(Self {
            u: is_on("FlipU")?,
            v: is_on("FlipV")?,
            swap: is_on("SwapUV")?,
            clamp_u: is_on("ClampU")?.then(|| edges(texel_u)),
            clamp_v: is_on("ClampV")?.then(|| edges(texel_v)),
        })
    }

    fn apply(&self, (across, along): (f32, f32)) -> (f32, f32) {
        let mut across = if self.u { 1.0 - across } else { across };
        let mut along = if self.v { 1.0 - along } else { along };
        if self.swap {
            (across, along) = (along, across);
        }
        if let Some([low, high]) = self.clamp_u {
            across = across.max(low).min(high);
        }
        if let Some([low, high]) = self.clamp_v {
            along = along.max(low).min(high);
        }
        (across, along)
    }
}

/// A texture moved by its scroll and `jitter` times the particle's random offset. The noise can
/// shift it further. A material that leaves the texture empty may lack its options as well.
struct Moved(Option<Movement>);

struct Movement {
    image: Arc<Image>,
    tiling: Tiling,
    flips: Flips,
    /// The whole step without a shift.
    still: [f32; 2],
    mirror: [f32; 2],
    scroll: [f32; 2],
    jitter: [f32; 2],
}

impl Moved {
    fn new(material: &Material, texture: &str, jitter: [f64; 2]) -> PyResult<Self> {
        Self::with_scroll(material, texture, material.scroll(texture)?, jitter)
    }

    fn with_scroll(
        material: &Material,
        texture: &str,
        scroll: [f64; 2],
        jitter: [f64; 2],
    ) -> PyResult<Self> {
        let Some(image) = material.texture(texture)? else {
            return Ok(Self(None));
        };
        let mirror = material.numbers::<2>(&format!("{texture}_MirrorAdapt"))?;
        let still = [0, 1].map(|axis| (mirror[axis] * (scroll[axis] + jitter[axis])) as f32);
        Ok(Self(Some(Movement {
            image,
            tiling: Tiling::new(material, texture)?,
            flips: Flips::new(material, texture)?,
            still,
            mirror: mirror.map(|value| value as f32),
            scroll: scroll.map(|value| value as f32),
            jitter: jitter.map(|value| value as f32),
        })))
    }

    fn at(&self, u: f32, v: f32, shift: Option<f32>) -> Texel<'_> {
        let Some(moved) = &self.0 else {
            return Texel(None);
        };
        let [step_u, step_v] = match shift {
            Some(shift) => [0, 1]
                .map(|axis| moved.mirror[axis] * (moved.scroll[axis] + shift + moved.jitter[axis])),
            None => moved.still,
        };
        let (across, along) = moved.tiling.apply(u, v);
        let (across, along) = moved.flips.apply((across + step_u, along + step_v));
        Texel(Some((&moved.image, moved.image.spot(across, along))))
    }
}

/// One of UI_Dissolve_Common_Particle's textures. MirrorAdapt scales only the scroll here, and not
/// the random offset or the noise's shift.
struct ParticleTexture(Option<ParticlePlacement>);

struct ParticlePlacement {
    image: Arc<Image>,
    by_screen: bool,
    tiling: Tiling,
    flips: Flips,
    scroll: [f32; 2],
    random: [f32; 2],
}

impl ParticleTexture {
    fn new(material: &Material, texture: &str) -> PyResult<Self> {
        let Some(image) = material.texture(texture)? else {
            return Ok(Self(None));
        };
        let random = match material.streams {
            Some(_) => material.stream("texcoord0_zw")?,
            None => [0.0; 2],
        };
        let jitter = material.number_or_zero(&format!("{texture}UVRandomToggle"))?;
        let mirror = material.numbers::<2>(&format!("{texture}_MirrorAdapt"))?;
        let scroll = material.scroll(texture)?;
        Ok(Self(Some(ParticlePlacement {
            image,
            by_screen: material.number_or_zero(&format!("{texture}UVSwitch"))? != 0.0,
            tiling: Tiling::new(material, texture)?,
            flips: Flips::new(material, texture)?,
            scroll: [0, 1].map(|axis| (scroll[axis].rem_euclid(1.0) * mirror[axis]) as f32),
            random: random.map(|value| (value * jitter) as f32),
        })))
    }

    fn at(&self, pixel: &Pixel, shift: f32) -> Texel<'_> {
        let Some(placed) = &self.0 else {
            return Texel(None);
        };
        let [u, v] = if placed.by_screen {
            pixel.screen
        } else {
            [pixel.u, pixel.v]
        };
        let (across, along) = placed.tiling.apply(u, v);
        let across = across + placed.scroll[0] + placed.random[0] + shift;
        let along = along + placed.scroll[1] + placed.random[1] + shift;
        let (across, along) = placed.flips.apply((across, along));
        Texel(Some((&placed.image, placed.image.spot(across, along))))
    }
}

/// One channel of a `ParticleTexture`, turned into a mask.
struct ParticleMask {
    texture: ParticleTexture,
    channel: usize,
    inverted: bool,
    offset: f32,
    softness: f32,
}

impl ParticleMask {
    fn new(material: &Material, texture: &str) -> PyResult<Self> {
        Ok(Self {
            texture: ParticleTexture::new(material, texture)?,
            channel: material.switch(&format!("{texture}ChannelSwitch"))?,
            inverted: material.is_on(&format!("{texture}InvertToggle"))?,
            offset: material.single(&format!("{texture}GradientOffset"))?,
            softness: material.single(&format!("{texture}GradientSoftness"))?,
        })
    }

    fn at(&self, pixel: &Pixel, shift: f32) -> f32 {
        let shade = self.texture.at(pixel, shift).read(self.channel);
        let shade = if self.inverted { 1.0 - shade } else { shade };
        clip((shade + self.offset) / self.softness)
    }
}

/// miHoYo/UI/UI_Dissolve_Common_Particle's DEFAULT pass.
///
/// `_MainTex` is an Image's sprite and reads white where there is none. Left out are the mip biases,
/// the edge and dissolve mask textures, the base's blend modes and gamma toggle, and the mode of the
/// direction dissolve.
struct DissolveParticle {
    noise: Option<ParticleNoise>,
    main: Option<Arc<Image>>,
    base: Option<ParticleBase>,
    dissolve: Option<ParticleDissolve>,
    mask: Option<(ParticleMask, f32)>,
    color_brightness: f32,
    main_color: [f32; 3],
    vertex_color: Option<[f32; 3]>,
    takes_alpha: bool,
    alpha_brightness: f32,
    output: Output,
}

struct ParticleNoise {
    texture: ParticleTexture,
    channel: usize,
    brightness: f32,
    offset: f32,
    mask: Option<ParticleMask>,
}

struct ParticleBase {
    texture: ParticleTexture,
    noise: f32,
    alpha_channel: usize,
    lerped: Option<LerpedBase>,
    color: [f32; 3],
    alpha_brightness: f32,
}

/// A base whose color is lerped between two by one channel.
struct LerpedBase {
    channel: usize,
    offset: f32,
    softness: f32,
    dark: [f32; 3],
    light: [f32; 3],
}

struct ParticleDissolve {
    texture: ParticleTexture,
    channel: usize,
    noise: f32,
    inverted: bool,
    /// The direction the dissolve runs in, and the texture's weight beside it.
    direction: Option<([f32; 2], f32)>,
    threshold: Threshold,
    fade: f32,
    edge_width: f32,
    edge_fade: f32,
    edge: [f32; 3],
}

/// Where a dissolve stands. The threshold runs past both ends to show no edge at progress of 0 or 1.
enum Threshold {
    Fixed(f32),
    ByAlpha { span: f32, reach: f32 },
}

impl DissolveParticle {
    fn new(material: &Material) -> PyResult<Self> {
        let noise = material.has("ENABLE_NOISE_TEX_ON")?;
        let base = material.has("ENABLE_BASE_TEX_ON")?;
        let dissolve = material.has("ENABLE_DISSOLVE_ON")?;
        let mask = build_if(material.has("ENABLE_MASK_TEX_ON")?, || {
            Ok((
                ParticleMask::new(material, "_MaskTex")?,
                material.single("_NoiseIntensityOnMask")?,
            ))
        })?;
        Ok(Self {
            noise: build_if(noise, || ParticleNoise::new(material))?,
            main: material.texture("_MainTex")?,
            base: build_if(base, || ParticleBase::new(material))?,
            dissolve: build_if(dissolve, || ParticleDissolve::new(material))?,
            mask,
            color_brightness: material.single("_ColorBrightness")?,
            main_color: material.rgb("_MainColor")?,
            vertex_color: material
                .is_on("_VertexColorRGBToggle")?
                .then_some(material.color),
            takes_alpha: material.is_on("_VertexColorAToggle")?,
            alpha_brightness: material.single("_AlphaBrightness")?,
            output: Output::new(material)?,
        })
    }
}

impl ParticleNoise {
    fn new(material: &Material) -> PyResult<Self> {
        let masked = material.is_on("_NoiseMaskTexToggle")?;
        Ok(Self {
            texture: ParticleTexture::new(material, "_NoiseTex")?,
            channel: material.switch("_NoiseTexChannelSwitch")?,
            brightness: material.single("_Noise_Brightness")?,
            offset: material.single("_Noise_Offset")?,
            mask: build_if(masked, || ParticleMask::new(material, "_NoiseMaskTex"))?,
        })
    }

    fn at(&self, pixel: &Pixel) -> f32 {
        let shade = self.texture.at(pixel, 0.0).read(self.channel);
        let noise = self.brightness * (shade + self.offset);
        match &self.mask {
            Some(mask) => noise * mask.at(pixel, 0.0),
            None => noise,
        }
    }
}

impl ParticleBase {
    fn new(material: &Material) -> PyResult<Self> {
        let channel = material.switch("_BaseTexColorChannelSwitch")?;
        let lerped = build_if(channel != 4, || {
            Ok(LerpedBase {
                channel,
                offset: material.single("_BaseTexGradientOffset")?,
                softness: material.single("_BaseTexGradientSoftness")?,
                dark: material.rgb("_BaseTexLerpColorDark")?,
                light: material.rgb("_BaseTexLerpColorLight")?,
            })
        })?;
        Ok(Self {
            texture: ParticleTexture::new(material, "_BaseTex")?,
            noise: material.single("_NoiseIntensityOnBaseTex")?,
            alpha_channel: material.switch("_BaseTexAlphaChannelSwitch")?,
            lerped,
            color: material.rgb("_BaseColor")?,
            alpha_brightness: material.single("_BaseTexAlphaBrightness")?,
        })
    }

    fn at(&self, pixel: &Pixel, noise: f32, light: [f32; 3], opacity: f32) -> ([f32; 3], f32) {
        let texel = self.texture.at(pixel, noise * self.noise);
        let base = match &self.lerped {
            None => texel.read_rgb(),
            Some(lerped) => {
                let shade = texel.read(lerped.channel);
                let share = clip((shade + lerped.offset) / lerped.softness);
                lerp(lerped.dark, lerped.light, share)
            }
        };
        let light = per_channel(|c| base[c] * self.color[c] * light[c]);
        (
            light,
            texel.read(self.alpha_channel) * self.alpha_brightness * opacity,
        )
    }
}

impl ParticleDissolve {
    fn new(material: &Material) -> PyResult<Self> {
        let directed = material.is_on("_DirectionDissolveToggle")?;
        let (by_alpha, fixed) = if directed {
            ("_VertColADirectionDissolve", "_DirectionDissolveValue")
        } else {
            ("_VertColADissolve", "_DissolveVal")
        };
        let direction = build_if(directed, || {
            let [x, y, z] = material.rgb("_DirectionDissolveDir")?;
            let length = (x * x + y * y + z * z).sqrt();
            let weight = material.single("_DirectionDissolveTexWeight")?;
            Ok(([x / length, y / length], weight))
        })?;
        let fade = material.number("_DissolveEdgeFade")?;
        let width = material.number("_DissolveEdgeColorWidth")?;
        let reach = fade.max(width);
        let span = 2.0 * reach + 1.0;
        let threshold = if material.is_on(by_alpha)? {
            Threshold::ByAlpha {
                span: span as f32,
                reach: reach as f32,
            }
        } else {
            Threshold::Fixed((material.number(fixed)? * span - reach) as f32)
        };
        Ok(Self {
            texture: ParticleTexture::new(material, "_DissolveTex")?,
            channel: material.switch("_DissolveTexChannelSwitch")?,
            noise: material.single("_NoiseIntensityOnDissolve")?,
            inverted: material.is_on("_DissolveTexInvertToggle")?,
            direction,
            threshold,
            fade: fade as f32,
            edge_width: width as f32,
            edge_fade: material.single("_DissolveEdgeColorFade")?,
            edge: material.rgb("_DissolveEdgeColor")?,
        })
    }

    fn at(&self, pixel: &Pixel, noise: f32, light: [f32; 3], opacity: f32) -> ([f32; 3], f32) {
        let mut dissolved = self
            .texture
            .at(pixel, noise * self.noise)
            .read(self.channel);
        if self.inverted {
            dissolved = 1.0 - dissolved;
        }
        if let Some(([across, up], weight)) = self.direction {
            let along = pixel.u * across + pixel.v * up;
            dissolved = along + weight * (dissolved - along);
        }
        let threshold = match self.threshold {
            Threshold::Fixed(threshold) => threshold,
            Threshold::ByAlpha { span, reach } => (1.0 - pixel.alpha) * span - reach,
        };
        let past = dissolved - threshold;
        let unburned = clip((past - self.edge_width + self.edge_fade) / self.edge_fade);
        (
            lerp(self.edge, light, unburned),
            opacity * clip(past / self.fade),
        )
    }
}

impl Port for DissolveParticle {
    fn pixel(&self, at: &Pixel) -> [f32; 4] {
        let noise = self.noise.as_ref().map_or(0.0, |noise| noise.at(at));
        let (mut light, mut opacity) = ([1.0; 3], 1.0);
        if let Some(main) = &self.main {
            let spot = main.spot(at.u + noise, at.v + noise);
            (light, opacity) = (main.read_rgb(spot), main.read(spot, 3));
        }
        if let Some(base) = &self.base {
            (light, opacity) = base.at(at, noise, light, opacity);
        }
        if let Some(dissolve) = &self.dissolve {
            (light, opacity) = dissolve.at(at, noise, light, opacity);
        }
        if let Some((mask, intensity)) = &self.mask {
            opacity *= mask.at(at, noise * intensity);
        }
        light = per_channel(|c| light[c] * self.color_brightness * self.main_color[c]);
        if let Some(color) = self.vertex_color {
            light = per_channel(|c| light[c] * color[c]);
        }
        if self.takes_alpha {
            opacity *= at.alpha;
        }
        self.output
            .finish(light, clip(opacity * self.alpha_brightness))
    }
}

/// One of the Dissolve_4Texs shaders' textures, moved by its scroll, the noise's shift and `jitter`
/// times the particle's random offset.
fn four_texs_texture(material: &Material, texture: &str, jitter: f64) -> PyResult<Moved> {
    let random = material.stream::<2>("texcoord0_zw")?;
    let jitter = random.map(|value| jitter * value);
    Moved::new(material, texture, jitter)
}

/// The Dissolve_4Texs shaders' color, lerped between the material's or the particle's two.
struct FourTexsLerp {
    scaler: f32,
    dark: [f32; 3],
    light: [f32; 3],
}

impl FourTexsLerp {
    fn new(material: &Material) -> PyResult<Self> {
        let (dark, light) = if material.number("_UseCustom2ColorToggle")? == 1.0 {
            (
                material.stream_rgb("texcoord1")?,
                material.stream_rgb("texcoord2")?,
            )
        } else {
            (
                material.rgb("_LerpColorDark")?,
                material.rgb("_LerpColorLight")?,
            )
        };
        Ok(Self {
            scaler: material.single("_LerpAlphaScaler")?,
            dark,
            light,
        })
    }

    fn at(&self, shade: f32) -> [f32; 3] {
        lerp(self.dark, self.light, clip(shade * self.scaler))
    }
}

/// miHoYo/UI/Particle/Dissolve_4Texs's MAIN pass.
struct Dissolve4Texs {
    noise: Option<FourTexsNoise>,
    noise_on_base: bool,
    dissolve: Moved,
    dissolve_channel: usize,
    base: Moved,
    base_alpha: Option<usize>,
    /// The channel the color is lerped by, or None for the base's own color.
    lerped: Option<(usize, FourTexsLerp)>,
    main_alpha: f32,
    edge_fade: f32,
    alpha_brightness: f32,
    day_alpha: f32,
    mask: Option<FourTexsMask>,
    tint: [f32; 3],
    output: Output,
}

struct FourTexsNoise {
    texture: Moved,
    channel: usize,
    offset: f32,
    brightness: f32,
}

struct FourTexsMask {
    image: Arc<Image>,
    tiling: Tiling,
    flips: Flips,
    channel: usize,
}

impl FourTexsMask {
    fn new(material: &Material) -> PyResult<Self> {
        Ok(Self {
            image: material.required_texture("_MaskTex")?,
            tiling: Tiling::new(material, "_MaskTex")?,
            flips: Flips::new(material, "_MaskTex")?,
            channel: material.switch("_MaskTexChannelSwitch")?,
        })
    }

    fn at(&self, pixel: &Pixel) -> f32 {
        let (across, along) = self.flips.apply(self.tiling.apply(pixel.u, pixel.v));
        self.image
            .read(self.image.spot(across, along), self.channel)
    }
}

impl Dissolve4Texs {
    fn new(material: &Material) -> PyResult<Self> {
        let noise = build_if(material.has("_NOISETEXTOGGLE_ON")?, || {
            let jitter = material.number("_NoiseTexUVRandomToggle")?;
            Ok(FourTexsNoise {
                texture: four_texs_texture(material, "_NoiseTex", jitter)?,
                channel: material.switch("_NoiseTexChannelSwitch")?,
                offset: material.single("_Noise_Offset")?,
                brightness: material.single("_Noise_Brightness")?,
            })
        })?;
        let jitter = material.number("_DissolveTexUVRandomToggle")?;
        let base_alpha = material.switch("_BaseTexAlphaChannelSwitch")?;
        let base_color = material.switch("_BaseTexColorChannelSwitch")?;
        let masked = material.has("_MASKTEXTOGGLE_ON")?;
        Ok(Self {
            noise,
            noise_on_base: material.has("_NOISETEXTOGGLEONBASETEX_ON")?,
            dissolve: four_texs_texture(material, "_DissolveTex", jitter)?,
            dissolve_channel: material.switch("_DissolveTexChannelSwitch")?,
            base: four_texs_texture(material, "_BaseTex", 0.0)?,
            base_alpha: (base_alpha != 4).then_some(base_alpha),
            lerped: build_if(base_color != 4, || {
                Ok((base_color, FourTexsLerp::new(material)?))
            })?,
            main_alpha: material.alpha("_MainColor")? as f32,
            edge_fade: material.single("_AlphaEdgeFade")?,
            alpha_brightness: material.single("_AlphaBrightness")?,
            day_alpha: material.alpha("_DayColor")? as f32,
            mask: build_if(masked, || FourTexsMask::new(material))?,
            tint: tint(material)?,
            output: Output::new(material)?,
        })
    }
}

impl Port for Dissolve4Texs {
    fn pixel(&self, at: &Pixel) -> [f32; 4] {
        let noise = self.noise.as_ref().map(|noise| {
            let shade = noise.texture.at(at.u, at.v, None).read(noise.channel);
            (shade - noise.offset) * noise.brightness
        });
        let mut dissolved = self
            .dissolve
            .at(at.u, at.v, noise)
            .read(self.dissolve_channel);
        let base_noise = if self.noise_on_base { noise } else { None };
        let base = self.base.at(at.u, at.v, base_noise);
        if let Some(channel) = self.base_alpha {
            dissolved *= base.read(channel);
        }
        let left = 1.0 - at.alpha * self.main_alpha;
        let opacity = clip((dissolved - left) * self.edge_fade);
        let mut opacity = clip(opacity * self.alpha_brightness) * self.day_alpha;
        if let Some(mask) = &self.mask {
            opacity *= mask.at(at);
        }
        let light = match &self.lerped {
            Some((channel, colors)) => colors.at(base.read(*channel)),
            None => base.read_rgb(),
        };
        self.output
            .finish(per_channel(|c| light[c] * self.tint[c]), opacity)
    }
}

/// miHoYo/UI/Particle/Dissolve_4Texs_Remap's first pass, its plain one.
///
/// It is `Dissolve4Texs` with the particle's alpha remapped. The noise and the mask are left out.
struct Dissolve4TexsRemap {
    dissolve: Moved,
    dissolve_channel: usize,
    base: Moved,
    base_alpha: usize,
    base_color: usize,
    colors: FourTexsLerp,
    main_alpha: f32,
    edge_fade: f32,
    alpha_brightness: f32,
    day_alpha: f32,
    tint: [f32; 3],
    output: Output,
}

impl Dissolve4TexsRemap {
    fn new(material: &Material) -> PyResult<Self> {
        let jitter = material.number("_DissolveTexUVRandomToggle")?;
        Ok(Self {
            dissolve: four_texs_texture(material, "_DissolveTex", jitter)?,
            dissolve_channel: material.switch("_DissolveTexChannelSwitch")?,
            base: four_texs_texture(material, "_BaseTex", 0.0)?,
            base_alpha: material.switch("_BaseTexAlphaChannelSwitch")?,
            base_color: material.switch("_BaseTexColorChannelSwitch")?,
            colors: FourTexsLerp::new(material)?,
            main_alpha: material.alpha("_MainColor")? as f32,
            edge_fade: material.single("_AlphaEdgeFade")?,
            alpha_brightness: material.single("_AlphaBrightness")?,
            day_alpha: material.alpha("_DayColor")? as f32,
            tint: tint(material)?,
            output: Output::new(material)?,
        })
    }
}

impl Port for Dissolve4TexsRemap {
    fn pixel(&self, at: &Pixel) -> [f32; 4] {
        let dissolved = self
            .dissolve
            .at(at.u, at.v, None)
            .read(self.dissolve_channel);
        let base = self.base.at(at.u, at.v, None);
        let remapped = 1.0 - 2.0 * at.alpha * self.main_alpha;
        let opacity = clip((dissolved - remapped) * self.edge_fade) * base.read(self.base_alpha);
        let opacity = clip(opacity * self.alpha_brightness) * self.day_alpha;
        let light = self.colors.at(base.read(self.base_color));
        self.output
            .finish(per_channel(|c| light[c] * self.tint[c]), opacity)
    }
}

/// miHoYo/UI/Particle/UVmove_2Mask's MAIN pass. TEXCOORD1's x and y are the particle's random
/// offset.
///
/// The alpha clip is left out, and so is the depth glow, because a `_DepthBrightnessThrshold` of 0
/// makes it 0 in the game too.
struct UvMove2MaskParticle {
    noise: Option<UvMoveNoise>,
    masks: [UvMoveMask; 2],
    join_masks: Join,
    base: Moved,
    picks: Picks,
    base_scaler: f32,
    join: Join,
    gain: Gain,
    background: f32,
    tint: [f32; 3],
    output: Output,
}

struct UvMoveNoise {
    texture: Moved,
    channel: usize,
    offset: f32,
    brightness: f32,
}

struct UvMoveMask {
    texture: Moved,
    channel: usize,
    noise: f32,
    scaler: f32,
}

impl UvMoveMask {
    /// `texture` is the name of the mask's texture. Its other options go by `option`.
    fn new(material: &Material, texture: &str, option: &str, noise: &str) -> PyResult<Self> {
        Ok(Self {
            texture: Moved::with_scroll(material, texture, material.scroll(option)?, [0.0; 2])?,
            channel: material.switch(&format!("{option}ChannelToggle"))?,
            noise: material.single(noise)?,
            scaler: material.single(&format!("{option}Scaler"))?,
        })
    }

    fn at(&self, pixel: &Pixel, noise: Option<f32>) -> f32 {
        let shift = noise.map(|noise| noise * self.noise);
        self.texture.at(pixel.u, pixel.v, shift).read(self.channel) * self.scaler
    }
}

impl UvMove2MaskParticle {
    fn new(material: &Material) -> PyResult<Self> {
        let [random_u, random_v] = material.stream::<2>("texcoord1")?;
        let noise = build_if(material.has("_NOISETEXTOGGLE_ON")?, || {
            let toggle = material.number("_NoiseTex01UVmoveRandomToggle")?;
            let jitter = [toggle * random_u, toggle * random_v];
            Ok(UvMoveNoise {
                texture: Moved::new(material, "_NoiseTex01", jitter)?,
                channel: material.switch("_NoiseTex01ChannelToggle")?,
                offset: material.single("_Noise_Offset")?,
                brightness: material.single("_Noise_Brightness")?,
            })
        })?;
        let jitter = [
            material.number("_UmoveRandomToggle")? * random_u,
            material.number("_VmoveRandomToggle")? * random_v,
        ];
        Ok(Self {
            noise,
            masks: [
                UvMoveMask::new(
                    material,
                    "_MaskTexture",
                    "_MaskTex",
                    "_NoiseIntensityOnMask",
                )?,
                UvMoveMask::new(
                    material,
                    "_MaskTexture02",
                    "_MaskTex02",
                    "_NoiseIntensityOnMask02",
                )?,
            ],
            join_masks: Join::new(material, "_2MaskTexBlendModeToggle")?,
            base: Moved::new(material, "_BaseTex", jitter)?,
            picks: Picks::new(material, "Toggle")?,
            base_scaler: material.single("_BaseTexAlphaScaler")?,
            join: Join::new(material, "_MaskTexBlendModeToggle")?,
            gain: Gain::new(material)?,
            background: material.single("_Alpha_BG")?,
            tint: tint(material)?,
            output: Output::new(material)?,
        })
    }
}

impl Port for UvMove2MaskParticle {
    fn pixel(&self, at: &Pixel) -> [f32; 4] {
        let noise = self.noise.as_ref().map(|noise| {
            let shade = noise.texture.at(at.u, at.v, None).read(noise.channel);
            (shade + noise.offset) * noise.brightness
        });
        let [first, second] = &self.masks;
        let masks = self
            .join_masks
            .apply(first.at(at, noise), second.at(at, noise));
        let (shown, light) = self.picks.pick(&self.base.at(at.u, at.v, noise));
        let shown = self.join.apply(shown * self.base_scaler, masks);
        let opacity = clip(clip(shown * self.gain.apply(at.alpha)) + self.background);
        self.output
            .finish(per_channel(|c| light[c] * self.tint[c]), opacity)
    }
}

/// miHoYo/UI/Particle_UVmove_New's MAIN pass. TEXCOORD1's x and y are the particle's random offset.
///
/// The soft edge, the fade by distance and soft particles are left out.
struct UvMoveNewParticle {
    noise: Option<UnflippedNoise>,
    base: Moved,
    picks: Picks,
    base_brightness: f32,
    mask: Option<(UvMoveMask, Join)>,
    gain: Gain,
    tint: [f32; 3],
    output: Output,
}

/// This shader's noise. It scrolls without MirrorAdapt and is never flipped.
struct UnflippedNoise {
    image: Arc<Image>,
    tiling: Tiling,
    scroll: [f32; 2],
    random: [f32; 2],
    channel: usize,
    offset: f32,
    brightness: f32,
}

impl UnflippedNoise {
    fn new(material: &Material, random: [f64; 2]) -> PyResult<Self> {
        let jitter = material.number("_NoiseTexUVRandomToggle")?;
        Ok(Self {
            image: material.required_texture("_NoiseTex")?,
            tiling: Tiling::new(material, "_NoiseTex")?,
            scroll: material.scroll("_NoiseTex")?.map(|step| step as f32),
            random: random.map(|value| (jitter * value) as f32),
            channel: material.switch("_NoiseTexChannelSwitch")?,
            offset: material.single("_Noise_Offset")?,
            brightness: material.single("_Noise_Brightness")?,
        })
    }

    fn at(&self, pixel: &Pixel) -> f32 {
        let (across, along) = self.tiling.apply(pixel.u, pixel.v);
        let across = across + self.scroll[0] + self.random[0];
        let along = along + self.scroll[1] + self.random[1];
        let shade = self
            .image
            .read(self.image.spot(across, along), self.channel);
        (shade + self.offset) * self.brightness
    }
}

impl UvMoveNewParticle {
    fn new(material: &Material) -> PyResult<Self> {
        let random = material.stream::<2>("texcoord1")?;
        let noise = material.has("_NOISETEXTOGGLE_ON")?;
        let jitter = [
            material.number("_BaseTexURandomToggle")? * random[0],
            material.number("_BaseTexVRandomToggle")? * random[1],
        ];
        let mask = build_if(material.has("_MASKTEXTOGGLE_ON")?, || {
            let mask = UvMoveMask {
                texture: Moved::new(material, "_MaskTex", [0.0; 2])?,
                channel: material.switch("_MaskTexChannelSwitch")?,
                noise: material.single("_NoiseIntensityOnMask")?,
                scaler: material.single("_MaskTexBrightness")?,
            };
            Ok((mask, Join::new(material, "_MaskTexBlendModeToggle")?))
        })?;
        Ok(Self {
            noise: build_if(noise, || UnflippedNoise::new(material, random))?,
            base: Moved::new(material, "_BaseTex", jitter)?,
            picks: Picks::new(material, "Switch")?,
            base_brightness: material.single("_BaseTexAlphaBrightness")?,
            mask,
            gain: Gain::new(material)?,
            tint: tint(material)?,
            output: Output::new(material)?,
        })
    }
}

impl Port for UvMoveNewParticle {
    fn pixel(&self, at: &Pixel) -> [f32; 4] {
        let noise = self.noise.as_ref().map(|noise| noise.at(at));
        let (shown, light) = self.picks.pick(&self.base.at(at.u, at.v, noise));
        let mut shown = shown * self.base_brightness;
        if let Some((mask, join)) = &self.mask {
            shown = join.apply(shown, mask.at(at, noise));
        }
        let opacity = clip(shown * self.gain.apply(at.alpha));
        self.output
            .finish(per_channel(|c| light[c] * self.tint[c]), opacity)
    }
}

/// miHoYo/UI/Particle/UVmove_TwoColor's MAIN pass. It never flips its base.
///
/// The noise, the mask, the soft edge, the fade by distance and the random offsets are left out.
struct UvMoveTwoColorParticle {
    image: Arc<Image>,
    tiling: Tiling,
    step: [f32; 2],
    picks: Picks,
    colors: Option<[[f32; 3]; 2]>,
    base_brightness: f32,
    gain: Gain,
    tint: [f32; 3],
    output: Output,
}

impl UvMoveTwoColorParticle {
    fn new(material: &Material) -> PyResult<Self> {
        let scroll = material.scroll("_BaseTex")?;
        let mirror = material.numbers::<2>("_BaseTex_MirrorAdapt")?;
        let two_colors = material.number("_UseCustom2ColorToggle")? == 1.0;
        let colors = build_if(two_colors, || {
            Ok([
                material.stream_rgb("texcoord3")?,
                material.stream_rgb("texcoord2")?,
            ])
        })?;
        Ok(Self {
            image: material.required_texture("_BaseTex")?,
            tiling: Tiling::new(material, "_BaseTex")?,
            step: [0, 1].map(|axis| (scroll[axis] * mirror[axis]) as f32),
            picks: Picks::new(material, "Switch")?,
            colors,
            base_brightness: material.single("_BaseTexAlphaBrightness")?,
            gain: Gain::new(material)?,
            tint: tint(material)?,
            output: Output::new(material)?,
        })
    }
}

impl Port for UvMoveTwoColorParticle {
    fn pixel(&self, at: &Pixel) -> [f32; 4] {
        let (across, along) = self.tiling.apply(at.u, at.v);
        let spot = self.image.spot(across + self.step[0], along + self.step[1]);
        let texel = Texel(Some((&self.image, spot)));
        let (shown, mut light) = self.picks.pick(&texel);
        if let Some([dark, bright]) = self.colors {
            // A switch of 0 lerps by the red channel, as 1 does.
            light = lerp(dark, bright, light[0]);
        }
        let opacity = clip(shown * self.base_brightness * self.gain.apply(at.alpha));
        self.output
            .finish(per_channel(|c| light[c] * self.tint[c]), opacity)
    }
}

/// miHoYo/UI/Particle/OneChannel_New's MAIN pass. It doubles both the color and the alpha.
struct OneChannelParticle {
    image: Arc<Image>,
    tiling: Tiling,
    flips: Flips,
    main_color: [f32; 3],
    colors: Option<[[f32; 3]; 2]>,
    /// The channel the two colors are lerped by.
    color_channel: Option<usize>,
    color_brightness: f32,
    color: [f32; 3],
    day_color: [f32; 3],
    alpha_channel: Option<usize>,
    main_alpha: f32,
    alpha_brightness: f32,
    day_alpha: f32,
    output: Output,
}

impl OneChannelParticle {
    fn new(material: &Material) -> PyResult<Self> {
        // A switch of 4 reads white.
        let color_channel = material.switch("_BaseTexColorChannelSwitch")?;
        let alpha_channel = material.switch("_BaseTexAlphaChannelSwitch")?;
        let two_colors = material.number("_UseCustom2ColorToggle")? == 1.0;
        let colors = build_if(two_colors, || {
            Ok([
                material.stream_rgb("texcoord1")?,
                material.stream_rgb("texcoord2")?,
            ])
        })?;
        Ok(Self {
            image: material.required_texture("_BaseTex")?,
            tiling: Tiling::new(material, "_BaseTex")?,
            flips: Flips::new(material, "_BaseTex")?,
            main_color: material.rgb("_MainColor")?,
            colors,
            color_channel: (color_channel != 4).then_some(color_channel),
            color_brightness: material.single("_ColorBrightness")?,
            color: material.color,
            day_color: material.rgb("_DayColor")?,
            alpha_channel: (alpha_channel != 4).then_some(alpha_channel),
            main_alpha: material.alpha("_MainColor")? as f32,
            alpha_brightness: material.single("_AlphaBrightness")?,
            day_alpha: material.alpha("_DayColor")? as f32,
            output: Output::new(material)?,
        })
    }
}

impl Port for OneChannelParticle {
    fn pixel(&self, at: &Pixel) -> [f32; 4] {
        let (across, along) = self.flips.apply(self.tiling.apply(at.u, at.v));
        let spot = self.image.spot(across, along);
        let base = |channel: Option<usize>| channel.map_or(1.0, |only| self.image.read(spot, only));
        let light = match self.colors {
            Some([first, second]) => lerp(first, second, base(self.color_channel)),
            None => self.main_color,
        };
        let light = per_channel(|c| {
            2.0 * light[c] * self.color_brightness * self.color[c] * self.day_color[c]
        });
        let shown = base(self.alpha_channel) * at.alpha * self.main_alpha;
        let opacity = clip(2.0 * shown * self.alpha_brightness) * self.day_alpha;
        self.output.finish(light, opacity)
    }
}

/// miHoYo/Particles/OneChannel_New's MAIN pass, the scene's version of `OneChannelParticle`.
///
/// The light probes are left out, and so is the soft particles' fade near the scene's depth.
/// Nothing shows what depth a cutscene leaves there, and the recording has to judge it.
struct SceneOneChannelParticle {
    particle: OneChannelParticle,
    alpha: f32,
}

impl SceneOneChannelParticle {
    fn new(material: &Material) -> PyResult<Self> {
        Ok(Self {
            particle: OneChannelParticle::new(material)?,
            alpha: material.single("_Alpha")?,
        })
    }
}

impl Port for SceneOneChannelParticle {
    fn pixel(&self, at: &Pixel) -> [f32; 4] {
        self.particle.pixel(at).map(|value| value * self.alpha)
    }
}

/// miHoYo/UI/Base's DEFAULT pass.
///
/// `color` is the Image's encoded back to sRGB, as the vertex program passes it on. Left out are
/// the material's `_Color`, the clip rect and `_TextureSampleAdd`, which the canvas sets only for
/// alpha-only textures.
struct UiBase {
    main: Arc<Image>,
    color: [f32; 3],
    scaler: f32,
    output: Output,
}

impl UiBase {
    fn new(material: &Material) -> PyResult<Self> {
        Ok(Self {
            main: material.required_texture("_MainTex")?,
            color: material.color,
            scaler: material.single("_ColorScaler")?,
            output: Output::new(material)?,
        })
    }
}

impl Port for UiBase {
    fn pixel(&self, at: &Pixel) -> [f32; 4] {
        let spot = self.main.spot(at.u, at.v);
        let light = self.main.read_rgb(spot);
        let light = per_channel(|c| light[c] * self.color[c] * self.scaler);
        self.output
            .finish(light, self.main.read(spot, 3) * at.alpha)
    }
}

/// Unity's built-in UI/Default shader.
///
/// It is modeled on `UiBase` and unchecked, because the probe dumps hold no built-in shader.
/// `color` is the Image's as stored, because Rerir's Shadow matched the recording only that way.
struct UiDefault {
    main: Arc<Image>,
    color: [f32; 3],
}

impl UiDefault {
    fn new(material: &Material) -> PyResult<Self> {
        Ok(Self {
            main: material.required_texture("_MainTex")?,
            color: material.color,
        })
    }
}

impl Port for UiDefault {
    fn pixel(&self, at: &Pixel) -> [f32; 4] {
        let spot = self.main.spot(at.u, at.v);
        let opacity = self.main.read(spot, 3) * at.alpha;
        let light = self.main.read_rgb(spot);
        let [red, green, blue] = per_channel(|c| light[c] * self.color[c] * opacity);
        [red, green, blue, opacity]
    }
}

/// miHoYo/UI/UI_UVMove's DEFAULT pass with both masks.
///
/// `color` is the Image's raised back by 1/2.4, as the vertex program passes it on. Only the second
/// mask scrolls by the fraction of its speed times the time. The noise, the random offsets, the
/// material's `_Color` and the clip of alphas below 0.001 are left out.
struct UiUvMove {
    base: Moved,
    picks: Picks,
    base_brightness: f32,
    masks: [(UvMoveMask, Join); 2],
    alpha: f32,
    color_brightness: f32,
    color: [f32; 3],
    main_color: [f32; 3],
    scaler: f32,
    output: Output,
}

impl UiUvMove {
    fn new(material: &Material) -> PyResult<Self> {
        let first_scroll = material.scroll("_MaskTex")?;
        let second_scroll = material
            .scroll("_MaskTex2")?
            .map(|step| step.rem_euclid(1.0));
        let alpha = material.alpha("_MainColor")? * material.number("_AlphaBrightness")?;
        Ok(Self {
            base: Moved::new(material, "_BaseTex", [0.0; 2])?,
            picks: Picks::new(material, "Switch")?,
            base_brightness: material.single("_BaseTexAlphaBrightness")?,
            masks: [
                Self::mask(material, "_MaskTex", first_scroll)?,
                Self::mask(material, "_MaskTex2", second_scroll)?,
            ],
            alpha: alpha as f32,
            color_brightness: material.single("_ColorBrightness")?,
            color: material.color,
            main_color: material.rgb("_MainColor")?,
            scaler: material.single("_ColorScaler")?,
            output: Output::new(material)?,
        })
    }

    fn mask(material: &Material, texture: &str, scroll: [f64; 2]) -> PyResult<(UvMoveMask, Join)> {
        let mask = UvMoveMask {
            texture: Moved::with_scroll(material, texture, scroll, [0.0; 2])?,
            channel: material.switch(&format!("{texture}ChannelSwitch"))?,
            noise: 0.0,
            scaler: material.single(&format!("{texture}Brightness"))?,
        };
        let join = Join::new(material, &format!("{texture}BlendModeToggle"))?;
        Ok((mask, join))
    }
}

impl Port for UiUvMove {
    fn pixel(&self, at: &Pixel) -> [f32; 4] {
        let (shown, light) = self.picks.pick(&self.base.at(at.u, at.v, None));
        let mut shown = shown * self.base_brightness;
        for (mask, join) in &self.masks {
            shown = join.apply(shown, mask.at(at, None));
        }
        let opacity = clip(shown * (self.alpha * at.alpha));
        let light = per_channel(|c| {
            light[c] * self.color_brightness * self.color[c] * self.main_color[c] * self.scaler
        });
        self.output.finish(light, opacity)
    }
}

/// miHoYo/UI/RandomDistortion's DEFAULT pass, two layers of drifting noise in a sprite.
///
/// `color` is the Image's raised back by 1/2.4, as the vertex program passes it on. The material's
/// `_Color`, which that program multiplies in first, is left out.
struct RandomDistortion {
    by_screen: bool,
    noise: Arc<Image>,
    noise_channel: usize,
    distortions: [Distortion; 2],
    base: Arc<Image>,
    base_channel: usize,
    placements: [Tiling; 2],
    layers: [NoiseLayer; 2],
    main: Arc<Image>,
    color: [f32; 3],
    scaler: f32,
    alpha: f32,
    output: Output,
}

struct Distortion {
    tiling: Tiling,
    scroll: [f32; 2],
    brightness: f32,
}

struct NoiseLayer {
    scroll: [f32; 2],
    offset: f32,
    contrast: f32,
    strength: f32,
    dark: [f32; 3],
    light: [f32; 3],
}

impl Distortion {
    fn new(material: &Material, layer: &str) -> PyResult<Self> {
        let scroll = material.scroll(&format!("_NoiseTex{layer}"))?;
        Ok(Self {
            tiling: Tiling::new(material, &format!("_NoiseTex{layer}"))?,
            scroll: scroll.map(|step| step.rem_euclid(1.0) as f32),
            brightness: material.single(&format!("_Noise{layer}_Brightness"))?,
        })
    }
}

impl NoiseLayer {
    fn new(material: &Material, layer: &str) -> PyResult<Self> {
        let scroll = material.scroll(&format!("_BaseTex{layer}"))?;
        Ok(Self {
            scroll: scroll.map(|step| step.rem_euclid(1.0) as f32),
            offset: material.single(&format!("_Base{layer}Offset"))?,
            contrast: material.single(&format!("_Base{layer}Contrast"))?,
            strength: material.single(&format!("_Base{layer}Strength"))?,
            dark: material.rgb(&format!("_ColorDark{layer}"))?,
            light: material.rgb(&format!("_ColorLight{layer}"))?,
        })
    }
}

impl RandomDistortion {
    fn new(material: &Material) -> PyResult<Self> {
        Ok(Self {
            by_screen: material.number("_NoiseUVSpace")? == 1.0,
            noise: material.required_texture("_NoiseTex")?,
            noise_channel: material.switch("_SwitchNoiseTexChannel")?,
            distortions: [
                Distortion::new(material, "A")?,
                Distortion::new(material, "B")?,
            ],
            base: material.required_texture("_BaseTex")?,
            base_channel: material.switch("_SwitchBaseTexChannel")?,
            placements: [
                Tiling::new(material, "_BaseTexA")?,
                Tiling::new(material, "_BaseTexB")?,
            ],
            layers: [
                NoiseLayer::new(material, "A")?,
                NoiseLayer::new(material, "B")?,
            ],
            main: material.required_texture("_MainTex")?,
            color: material.color,
            scaler: material.single("_ColorScaler")?,
            alpha: material.single("_Alpha")?,
            output: Output::new(material)?,
        })
    }

    fn read_base(&self, (across, along): (f32, f32), step_u: f32, step_v: f32) -> f32 {
        self.base.read(
            self.base.spot(across + step_u, along + step_v),
            self.base_channel,
        )
    }
}

impl Port for RandomDistortion {
    fn pixel(&self, at: &Pixel) -> [f32; 4] {
        let [across, along] = if self.by_screen {
            at.screen
        } else {
            [at.u, at.v]
        };
        let [first_shift, second_shift] = self.distortions.each_ref().map(|distortion| {
            let (u, v) = distortion.tiling.apply(across, along);
            let spot = self
                .noise
                .spot(u + distortion.scroll[0], v + distortion.scroll[1]);
            (self.noise.read(spot, self.noise_channel) - 0.5) * distortion.brightness
        });
        let [ahead, back] = self
            .placements
            .each_ref()
            .map(|placement| placement.apply(across, along));
        let [first, second] = self.layers.each_ref().map(|layer| {
            let [step_u, step_v] = layer.scroll;
            // Both layers read both placements of the texture, and the second one drifts backwards.
            let shade = self.read_base(ahead, step_u + first_shift, step_v + first_shift)
                * self.read_base(back, second_shift - step_u, second_shift - step_v);
            let shade = (shade + layer.offset).abs().max(1e-5);
            let share = clip(shade.powf(layer.contrast) * layer.strength);
            lerp(layer.dark, layer.light, share)
        });
        let spot = self.main.spot(at.u, at.v);
        let main = self.main.read_rgb(spot);
        let light =
            per_channel(|c| clip(first[c] + second[c]) * main[c] * self.color[c] * self.scaler);
        self.output
            .finish(light, self.main.read(spot, 3) * at.alpha * self.alpha)
    }
}
