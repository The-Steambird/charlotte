use std::sync::Arc;

use num_traits::{AsPrimitive, Float};
use numpy::{PyArray2, PyReadonlyArray1, PyReadonlyArray3};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

#[derive(Clone, Copy, PartialEq)]
enum Wrap {
    Repeat,
    Clamp,
    Mirror,
}

impl Wrap {
    fn from_name(name: &str) -> PyResult<Self> {
        match name {
            "repeat" => Ok(Self::Repeat),
            "clamp" => Ok(Self::Clamp),
            "mirror" => Ok(Self::Mirror),
            _ => Err(PyValueError::new_err(format!("unknown wrap mode {name}"))),
        }
    }

    /// Brings a texture coordinate into the range from 0 to 1. A mirrored texture is read backwards
    /// for coordinates from 1 to 2.
    #[inline(always)]
    fn apply<F: Float>(self, position: F) -> F {
        let (zero, one) = (F::zero(), F::one());
        match self {
            Self::Repeat => position - position.floor(),
            Self::Clamp => position.max(zero).min(one),
            Self::Mirror => {
                let two = one + one;
                let rest = position - two * (position / two).floor();
                one - (rest - one).abs()
            }
        }
    }

    /// The two pixels on either side of a position along an axis, and the share of the second. As
    /// on a GPU, a mirrored texture repeats its edge pixel like a clamped one.
    #[inline(always)]
    fn neighbors<F: Float + AsPrimitive<f32> + AsPrimitive<i32>>(
        self,
        position: F,
        size: usize,
    ) -> (usize, usize, f32) {
        let low = position.floor();
        let share: f32 = (position - low).as_();
        let low: i32 = low.as_();
        let last = size as i32 - 1;
        // `apply` leaves a position at most half a pixel past the first or the last pixel, so
        // wrapping or clamping by one pixel is enough.
        let (first, second) = if self == Self::Repeat {
            let first = if low < 0 { last } else { low };
            let second = if low < last { low + 1 } else { 0 };
            (first, second)
        } else {
            (low.max(0), (low + 1).min(last))
        };
        (first as usize, second as usize, share)
    }
}

/// The four pixels around a place in a texture, and the shares of the right and the lower ones.
#[derive(Clone, Copy)]
pub struct Spot {
    corners: [usize; 4],
    across: f32,
    down: f32,
}

pub struct Image {
    pixels: Vec<[u8; 4]>,
    width: usize,
    height: usize,
    wraps: [Wrap; 2],
    /// What each byte stands for in a color channel and in alpha.
    color: [f32; 256],
    alpha: [f32; 256],
}

impl Image {
    /// Finds the pixels around texture coordinates that have v up.
    #[inline(always)]
    pub fn spot<F>(&self, u: F, v: F) -> Spot
    where
        F: Float + AsPrimitive<f32> + AsPrimitive<i32>,
        f32: AsPrimitive<F>,
    {
        let half: F = 0.5f32.as_();
        let width: F = (self.width as f32).as_();
        let height: F = (self.height as f32).as_();
        let x = self.wraps[0].apply(u) * width - half;
        let y = (F::one() - self.wraps[1].apply(v)) * height - half;
        let (left, right, across) = self.wraps[0].neighbors(x, self.width);
        let (top, bottom, down) = self.wraps[1].neighbors(y, self.height);
        let upper = top * self.width;
        let lower = bottom * self.width;
        Spot {
            corners: [upper + left, upper + right, lower + left, lower + right],
            across,
            down,
        }
    }

    #[inline(always)]
    pub fn read(&self, at: Spot, channel: usize) -> f32 {
        let levels = if channel == 3 {
            &self.alpha
        } else {
            &self.color
        };
        let [upper_left, upper_right, lower_left, lower_right] = at
            .corners
            .map(|corner| levels[self.pixels[corner][channel] as usize]);
        let upper = upper_left * (1.0 - at.across) + upper_right * at.across;
        let lower = lower_left * (1.0 - at.across) + lower_right * at.across;
        upper * (1.0 - at.down) + lower * at.down
    }

    #[inline(always)]
    pub fn read_rgb(&self, at: Spot) -> [f32; 3] {
        [self.read(at, 0), self.read(at, 1), self.read(at, 2)]
    }
}

/// One mip level of a texture. Its color is decoded from sRGB unless the texture is `linear`.
#[pyclass(frozen)]
pub struct Texture {
    pub image: Arc<Image>,
}

fn decoded(value: f32) -> f32 {
    if value <= 0.04045 {
        value / 12.92
    } else {
        ((value + 0.055) / 1.055).powf(2.4)
    }
}

#[pymethods]
impl Texture {
    #[new]
    fn new(pixels: PyReadonlyArray3<u8>, wraps: [String; 2], linear: bool) -> PyResult<Self> {
        // numpy stores some one-pixel-wide levels column by column. `as_slice` mixes up their
        // channels, so we read by index.
        let pixels = pixels.as_array();
        let (height, width, channels) = pixels.dim();
        if channels != 4 {
            return Err(PyValueError::new_err("a texture has to be RGBA"));
        }
        let alpha: [f32; 256] = std::array::from_fn(|byte| byte as f32 / 255.0);
        let color = if linear { alpha } else { alpha.map(decoded) };
        let image = Image {
            pixels: pixels
                .rows()
                .into_iter()
                .map(|pixel| std::array::from_fn(|channel| pixel[channel]))
                .collect(),
            width,
            height,
            wraps: [Wrap::from_name(&wraps[0])?, Wrap::from_name(&wraps[1])?],
            color,
            alpha,
        };
        Ok(Self {
            image: Arc::new(image),
        })
    }

    /// Reads all four channels at texture coordinates with v up.
    fn sample<'py>(
        &self,
        py: Python<'py>,
        u: PyReadonlyArray1<f32>,
        v: PyReadonlyArray1<f32>,
    ) -> PyResult<Bound<'py, PyArray2<f32>>> {
        let texels: Vec<[f32; 4]> = u
            .as_slice()?
            .iter()
            .zip(v.as_slice()?)
            .map(|(&u, &v)| {
                let at = self.image.spot(u, v);
                std::array::from_fn(|channel| self.image.read(at, channel))
            })
            .collect();
        crate::to_array(py, texels)
    }
}
