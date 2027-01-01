use std::sync::Arc;

use crate::geometry::{CornerMap, Layer, Shape};
use crate::shaders::{Pixel, Port};
use crate::texture::{Image, Texture};

use numpy::PyReadonlyArray2;
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// The screen the display list places everything on.
pub const SCREEN: [f64; 2] = [2560.0, 1440.0];

/// Where a 9-sliced sprite is read along one axis. `near` and `far` are the borders as shares of
/// the mask's rect, and `sprite_near` and `sprite_far` are the same borders as shares of the
/// sprite.
struct NineSlice {
    near: f32,
    far: f32,
    sprite_near: f32,
    sprite_far: f32,
    /// `end` is where the middle piece ends in the rect. `middle` and `sprite_middle` are the
    /// piece's shares of the rect and of the sprite.
    end: f32,
    middle: f32,
    sprite_middle: f32,
}

impl NineSlice {
    fn new(near: f64, far: f64, sprite_near: f64, sprite_far: f64) -> Self {
        Self {
            near: near as f32,
            far: far as f32,
            sprite_near: sprite_near as f32,
            sprite_far: sprite_far as f32,
            end: (1.0 - far) as f32,
            middle: (1.0 - near - far) as f32,
            sprite_middle: (1.0 - sprite_near - sprite_far) as f32,
        }
    }

    fn at(&self, place: f32) -> f32 {
        if place < self.near {
            place / self.near * self.sprite_near
        } else if place > self.end {
            1.0 - (1.0 - place) / self.far * self.sprite_far
        } else {
            self.sprite_near + (place - self.near) / self.middle * self.sprite_middle
        }
    }
}

/// What a SmoothMask lets through, calculated like in the game's `UNITY_UI_SMOOTHMASK` programs for
/// a mask without a soft edge.
#[pyclass(frozen)]
pub struct Mask {
    image: Arc<Image>,
    corner_map: CornerMap,
    fill: f32,
    slices: Option<[NineSlice; 2]>,
}

#[pymethods]
impl Mask {
    /// `origin` and `inverse` are the mask rect's `CornerMap`, and `fill` is the share of the
    /// rect's width that is shown, starting from the left. `slices` has the borders of a 9-sliced
    /// mask, first as shares of the rect and then as shares of the sprite, both in Unity's order of
    /// left, bottom, right and top.
    #[new]
    fn new(
        texture: &Bound<Texture>,
        origin: [f64; 2],
        inverse: PyReadonlyArray2<f64>,
        fill: f64,
        slices: Option<([f64; 4], [f64; 4])>,
    ) -> PyResult<Self> {
        let &[a, b, c, d] = inverse.as_slice()? else {
            return Err(PyValueError::new_err("a mask's map has to be 2x2"));
        };
        let slices = slices.map(|(rect, sprite)| {
            [0, 1].map(|axis| {
                NineSlice::new(rect[axis], rect[axis + 2], sprite[axis], sprite[axis + 2])
            })
        });
        let corner_map = CornerMap {
            origin,
            inverse: [[a, b], [c, d]],
        };
        Ok(Self {
            image: texture.get().image.clone(),
            corner_map,
            fill: fill as f32,
            slices,
        })
    }
}

impl Mask {
    fn cover(&self, x: f64, y: f64) -> f32 {
        let (u, v) = self.corner_map.at(x, y);
        let (u, v) = (u as f32, v as f32);
        if !(0.0..=1.0).contains(&u) || !(0.0..=1.0).contains(&v) || u > self.fill {
            return 0.0;
        }
        let (u, v) = match &self.slices {
            Some([across, along]) => (across.at(u), along.at(v)),
            None => (u, v),
        };
        self.image.read(self.image.spot(u, v), 3)
    }
}

/// How a shape is painted onto a picture. The shape is drawn on a grid with `fine` times the
/// picture's width and height, and then averaged down to the picture. `tile` is the left, bottom,
/// width and height of a sprite sheet's part.
pub struct Paint<'a> {
    pub port: &'a dyn Port,
    pub alpha: f32,
    pub tile: [f32; 4],
    pub fine: usize,
    pub mask: Option<&'a Mask>,
}

impl Paint<'_> {
    /// The pixels of the grid's row `down` that the layer covers and the mask doesn't hide. Each
    /// comes with its column and what the mask lets through there. `scale` converts from the 1440p
    /// screen to the grid.
    fn row_pixels(
        &self,
        layer: &Layer,
        down: usize,
        scale: f64,
    ) -> impl Iterator<Item = (Pixel, usize, f32)> {
        let area = layer.area;
        let y = down as f64 + 0.5;
        let screen_y = (1.0 - y / (SCREEN[1] * scale)) as f32;
        let start = (down - area.top) * area.width();
        let [tile_left, tile_bottom, tile_width, tile_height] = self.tile;
        let covered = (0..area.width()).filter(move |across| layer.covered[start + across]);
        covered.filter_map(move |across| {
            let column = area.left + across;
            let x = column as f64 + 0.5;
            // We don't need to run the port for pixels that the mask hides.
            let cover = self.mask.map_or(1.0, |mask| mask.cover(x, y));
            if cover <= 0.0 {
                return None;
            }
            let [u, v, alpha] = layer.reads[start + across];
            let pixel = Pixel {
                u: tile_left + u * tile_width,
                v: tile_bottom + v * tile_height,
                alpha: alpha * self.alpha,
                screen: [(x / (SCREEN[0] * scale)) as f32, screen_y],
            };
            Some((pixel, column, cover))
        })
    }
}

pub struct Picture<'a> {
    pub pixels: &'a mut [[f32; 3]],
    pub height: usize,
    pub width: usize,
}

impl Picture<'_> {
    pub fn draw(&mut self, shape: &Shape, paint: &Paint) {
        let fine = paint.fine;
        shape.each_layer(self.height * fine, self.width * fine, fine, |layer| {
            self.blend_layer(&layer, paint)
        });
    }

    /// Blends a layer onto the picture. Each pixel of the picture gets the average of the `fine` by
    /// `fine` grid pixels inside it.
    fn blend_layer(&mut self, layer: &Layer, paint: &Paint) {
        let (area, fine) = (layer.area, paint.fine);
        let scale = self.width as f64 / SCREEN[0] * fine as f64;
        // The layer is in a single row of the picture, because `Shape::each_layer` hands over the
        // layers of one row at a time.
        let row = area.top / fine;
        let left = area.left / fine;
        let right = area.right.div_ceil(fine);
        let line = &mut self.pixels[row * self.width + left..];
        let mut pooled = vec![[0.0f32; 4]; right - left];
        let mut pixels = Vec::with_capacity(area.width());
        let mut covers = Vec::with_capacity(area.width());
        let mut drawn = Vec::with_capacity(area.width());

        for down in area.top..area.bottom {
            pixels.clear();
            covers.clear();
            drawn.clear();
            for (pixel, column, cover) in paint.row_pixels(layer, down, scale) {
                pixels.push(pixel);
                covers.push((column / fine - left, cover));
            }
            paint.port.run(&pixels, &mut drawn);
            for (&(column, cover), light) in covers.iter().zip(&drawn) {
                let light = light.map(|value| value * cover);
                if fine == 1 {
                    blend(&mut line[column], light);
                } else {
                    let sum = &mut pooled[column];
                    for channel in 0..4 {
                        sum[channel] += light[channel];
                    }
                }
            }
        }
        if fine > 1 {
            let cells = (fine * fine) as f32;
            for (pixel, sum) in line.iter_mut().zip(&pooled) {
                blend(pixel, sum.map(|value| value / cells));
            }
        }
    }
}

/// Blends light onto a pixel and limits the pixel to white, because the game's 8-bit target cannot
/// store more than that between two draws.
fn blend(pixel: &mut [f32; 3], light: [f32; 4]) {
    let kept = 1.0 - light[3];
    for channel in 0..3 {
        pixel[channel] = (pixel[channel] * kept + light[channel]).min(1.0);
    }
}
