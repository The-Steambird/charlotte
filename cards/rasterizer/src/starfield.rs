use std::sync::Arc;

use crate::material::Material;
use crate::picture::SCREEN;
use crate::texture::Image;

use pyo3::prelude::*;
use pyo3::types::PyDict;

/// A square is worked out directly, because `powf` can miss it by the last bit.
fn power_of(value: f32, power: f32) -> f32 {
    if power == 2.0 {
        value * value
    } else {
        value.powf(power)
    }
}

/// The light of miHoYo/UI/Particle/Freasnal_Screen_Cube's first pass, which draws the starfield on
/// the moon Dottore's card.
///
/// The material scales the world normal by 0, so the shader's fake lighting always gives its dark
/// color. The shader's mask is left out, because the one channel that multiplies the color is
/// almost white everywhere. The alpha comes from the regions' cover in `Card.bands`.
pub struct Starfield {
    screen: Arc<Image>,
    aspect: f64,
    tiling: [f64; 2],
    scroll: [f64; 2],
    /// The grays that stand in for the material's empty cube map and shine texture.
    cube: f32,
    shine: f32,
    /// How far the camera stands in front of the screen's middle, in pixels of the 1440p screen.
    camera: f64,
    lerp: f32,
    brightness: f32,
    color: [f32; 3],
    shine_power: f32,
    shine_brightness: f32,
    fresnel_scale: f64,
    fresnel_power: f64,
    edge: [f64; 3],
    dark: [f64; 3],
}

impl Starfield {
    pub fn new(material: &Material, unset: &Bound<PyDict>, camera: f64) -> PyResult<Self> {
        let gray = |name: &str| unset.as_any().get_item(name)?.extract::<f32>();
        let edge_brightness = material.single("_FresnalColorBrightness")?;
        Ok(Self {
            screen: material.required_texture("_ScreenTex")?,
            aspect: (SCREEN[0] / SCREEN[1] - 1.0) * material.number("_UseScreenAspect")? + 1.0,
            tiling: [
                material.number("_ScreenTex_UTiling")?,
                material.number("_ScreenTex_VTiling")?,
            ],
            scroll: [
                material.time * material.number("_ScreenTex_USpeed")?,
                material.time * material.number("_ScreenTex_VSpeed")?,
            ],
            cube: gray("_CubeMap")?,
            shine: gray("_ShineTex")?,
            camera,
            lerp: material.single("_CubeScreenLerp")?,
            brightness: material.single("_ColorBrightness")?,
            color: material.color,
            shine_power: material.single("_ShinePower")?,
            shine_brightness: material.single("_ShineBrightness")?,
            fresnel_scale: material.number("_Fresnal_Scale")?,
            fresnel_power: material.number("_Fresnal_Power")?,
            edge: material
                .rgb("_Fresnal_Color")?
                .map(|value| (value * edge_brightness) as f64),
            dark: material.rgb("_FakeDarkColor")?.map(f64::from),
        })
    }

    /// Returns the light at a pixel. `x` and `y` are its place on the screen, from 0 to 1 with y
    /// up. The light is limited to 1 because the game's 8-bit target cannot store more.
    pub fn light(&self, x: f64, y: f64) -> [f32; 3] {
        let across = x * self.aspect * self.tiling[0] + self.scroll[0];
        let along = y * self.tiling[1] + self.scroll[1];
        let screen = self.screen.read_rgb(self.screen.spot(across, along));

        let right = (x - 0.5) * SCREEN[0];
        let up = (y - 0.5) * SCREEN[1];
        let distance = (self.camera * self.camera + right * right + up * up).sqrt();
        let facing = self.camera / distance;
        let fresnel = (self.fresnel_scale * (1.0 - facing))
            .max(1e-4)
            .powf(self.fresnel_power);
        std::array::from_fn(|channel| {
            let light = self.cube + self.lerp * (screen[channel] - self.cube);
            let light = light * self.brightness * self.color[channel];
            let shone = power_of(light.max(1e-4), self.shine_power) * self.shine_brightness;
            let light = (light + self.shine * (shone - light)) as f64;
            // The game's shader applies the fresnel twice, to the edge color and to the lerp toward
            // that color.
            let light = light + fresnel * (self.edge[channel] * fresnel - light);
            (light * self.dark[channel]).min(1.0) as f32
        })
    }
}
