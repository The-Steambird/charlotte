use std::sync::Arc;

use crate::texture::{Image, Texture};

use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};

/// A shader's keywords, textures and values as the game's material stores them, beside what the
/// particle or Unity Image passes to the shader.
pub struct Material<'a, 'py> {
    pub keywords: &'a Bound<'py, PyList>,
    pub textures: &'a Bound<'py, PyDict>,
    pub values: &'a Bound<'py, PyDict>,
    /// What the particle renderer puts in TEXCOORD0's z and w and in TEXCOORD1 to 3.
    pub streams: Option<&'a Bound<'py, PyDict>>,
    pub time: f64,
    pub color: [f32; 3],
}

fn required<'py>(source: &Bound<'py, PyDict>, name: &str) -> PyResult<Bound<'py, PyAny>> {
    source
        .get_item(name)?
        .ok_or_else(|| PyKeyError::new_err(name.to_owned()))
}

fn first_numbers<const COUNT: usize>(source: &Bound<PyDict>, name: &str) -> PyResult<[f64; COUNT]> {
    let numbers: Vec<f64> = required(source, name)?.extract()?;
    let first = numbers.first_chunk().copied();
    first.ok_or_else(|| PyValueError::new_err(format!("{name} has only {} numbers", numbers.len())))
}

impl Material<'_, '_> {
    pub fn has(&self, keyword: &str) -> PyResult<bool> {
        self.keywords.contains(keyword)
    }

    pub fn number(&self, name: &str) -> PyResult<f64> {
        required(self.values, name)?.extract()
    }

    /// `_NoiseMaskTex` has no `UVSwitch` or `UVRandomToggle`.
    pub fn number_or_zero(&self, name: &str) -> PyResult<f64> {
        self.values
            .get_item(name)?
            .map_or(Ok(0.0), |value| value.extract())
    }

    pub fn single(&self, name: &str) -> PyResult<f32> {
        Ok(self.number(name)? as f32)
    }

    pub fn is_on(&self, name: &str) -> PyResult<bool> {
        Ok(self.number(name)? != 0.0)
    }

    pub fn switch(&self, name: &str) -> PyResult<usize> {
        Ok(self.number(name)? as usize)
    }

    /// The first `COUNT` numbers of a value.
    pub fn numbers<const COUNT: usize>(&self, name: &str) -> PyResult<[f64; COUNT]> {
        first_numbers(self.values, name)
    }

    pub fn rgb(&self, name: &str) -> PyResult<[f32; 3]> {
        Ok(self.numbers(name)?.map(|value| value as f32))
    }

    pub fn alpha(&self, name: &str) -> PyResult<f64> {
        Ok(self.numbers::<4>(name)?[3])
    }

    pub fn stream<const COUNT: usize>(&self, name: &str) -> PyResult<[f64; COUNT]> {
        match self.streams {
            Some(streams) => first_numbers(streams, name),
            None => Err(PyKeyError::new_err(name.to_owned())),
        }
    }

    pub fn stream_rgb(&self, name: &str) -> PyResult<[f32; 3]> {
        Ok(self.stream(name)?.map(|value| value as f32))
    }

    /// A texture, or None where the material leaves it empty.
    pub fn texture(&self, name: &str) -> PyResult<Option<Arc<Image>>> {
        let Some(texture) = self.textures.get_item(name)? else {
            return Ok(None);
        };
        Ok(Some(texture.cast::<Texture>()?.get().image.clone()))
    }

    pub fn required_texture(&self, name: &str) -> PyResult<Arc<Image>> {
        self.texture(name)?
            .ok_or_else(|| PyKeyError::new_err(name.to_owned()))
    }

    /// How far a texture has scrolled.
    pub fn scroll(&self, texture: &str) -> PyResult<[f64; 2]> {
        Ok([
            self.number(&format!("{texture}_Uspeed"))? * self.time,
            self.number(&format!("{texture}_Vspeed"))? * self.time,
        ])
    }
}
