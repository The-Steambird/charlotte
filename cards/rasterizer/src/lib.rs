//! Draws the name cards' quads, meshes and starfield for `cards/card.py`.

mod geometry;
mod material;
mod picture;
mod shaders;
mod starfield;
mod texture;

use numpy::{PyArray1, PyArray2, PyArrayMethods};
use pyo3::prelude::*;

fn to_array<const COUNT: usize>(
    py: Python<'_>,
    rows: Vec<[f32; COUNT]>,
) -> PyResult<Bound<'_, PyArray2<f32>>> {
    let count = rows.len();
    PyArray1::from_vec(py, rows.into_flattened()).reshape([count, COUNT])
}

#[pymodule]
mod rasterizer {
    use super::material::Material;
    use super::picture::{Paint, Picture};
    use super::shaders::{self, Pixel, Port};
    use super::starfield::Starfield;
    use super::to_array;

    use numpy::{
        PyArray2, PyArray3, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2, PyReadwriteArray3,
        PyUntypedArrayMethods,
    };
    use pyo3::prelude::*;
    use pyo3::types::{PyDict, PyList};

    #[pymodule_export]
    use super::geometry::Shape;
    #[pymodule_export]
    use super::picture::Mask;
    #[pymodule_export]
    use super::texture::Texture;

    /// One of the game's shaders, set up with a material and a time on the material's clock.
    #[pyclass(frozen)]
    struct Shader {
        port: Box<dyn Port>,
    }

    #[pymethods]
    impl Shader {
        /// `port` is a name in `shaders::build_port`. `textures` maps the material's texture slots,
        /// such as `_MainTex`, to `Texture` objects.
        #[new]
        fn new(
            port: &str,
            keywords: &Bound<PyList>,
            textures: &Bound<PyDict>,
            values: &Bound<PyDict>,
            time: f64,
            color: [f32; 3],
            streams: Option<&Bound<PyDict>>,
        ) -> PyResult<Self> {
            let material = Material {
                keywords,
                textures,
                values,
                streams,
                time,
                color,
            };
            Ok(Self {
                port: shaders::build_port(port, &material)?,
            })
        }

        /// Runs the shader at texture coordinates and returns four numbers for each pixel. They are
        /// the red, green and blue light, already multiplied by the opacity, and then the alpha
        /// that the blend uses, which is 0 for an additive material. `screen` has the x and y of
        /// the pixels' places on the screen, from 0 to 1 with y up.
        #[pyo3(signature = (u, v, alpha, screen=None))]
        fn run<'py>(
            &self,
            py: Python<'py>,
            u: PyReadonlyArray1<f32>,
            v: PyReadonlyArray1<f32>,
            alpha: f32,
            screen: Option<PyReadonlyArray2<f32>>,
        ) -> PyResult<Bound<'py, PyArray2<f32>>> {
            let (u, v) = (u.as_array(), v.as_array());
            let screen = screen.as_ref().map(|screen| screen.as_array());
            let pixels: Vec<Pixel> = u
                .iter()
                .zip(&v)
                .enumerate()
                .map(|(index, (&u, &v))| {
                    let screen = screen.map_or([0.0; 2], |at| [at[[0, index]], at[[1, index]]]);
                    Pixel {
                        u,
                        v,
                        alpha,
                        screen,
                    }
                })
                .collect();
            let mut drawn = Vec::with_capacity(pixels.len());
            self.port.run(&pixels, &mut drawn);
            to_array(py, drawn)
        }
    }

    /// Blends a shape onto an RGB picture in place. The shape is drawn on a grid with `fine` times
    /// the picture's width and height, and then averaged down to the picture.
    #[pyfunction]
    #[allow(clippy::too_many_arguments)]
    fn draw(
        py: Python,
        mut picture: PyReadwriteArray3<f32>,
        shader: &Shader,
        shape: &Shape,
        alpha: f32,
        tile: [f32; 4],
        fine: usize,
        mask: Option<&Mask>,
    ) -> PyResult<()> {
        let (height, width) = (picture.shape()[0], picture.shape()[1]);
        let mut target = Picture {
            pixels: picture.as_slice_mut()?.as_chunks_mut().0,
            height,
            width,
        };
        let paint = Paint {
            port: &*shader.port,
            alpha,
            tile,
            fine,
            mask,
        };
        py.detach(|| target.draw(shape, &paint));
        Ok(())
    }

    /// The starfield's light at the columns `x` and the rows `y` of the screen, from 0 to 1 with y
    /// up. `unset` has the gray that stands in for each texture the material leaves empty.
    #[pyfunction]
    #[allow(clippy::too_many_arguments)]
    fn starfield_light<'py>(
        py: Python<'py>,
        textures: &Bound<PyDict>,
        values: &Bound<PyDict>,
        time: f64,
        color: [f32; 3],
        unset: &Bound<PyDict>,
        camera: f64,
        x: PyReadonlyArray1<f64>,
        y: PyReadonlyArray1<f64>,
    ) -> PyResult<Bound<'py, PyArray3<f32>>> {
        let keywords = &PyList::empty(py);
        let material = Material {
            keywords,
            textures,
            values,
            streams: None,
            time,
            color,
        };
        let field = Starfield::new(&material, unset, camera)?;
        let (x, y) = (x.as_slice()?, y.as_slice()?);
        let mut light = Vec::with_capacity(y.len() * x.len());
        py.detach(|| {
            for &down in y {
                light.extend(x.iter().map(|&across| field.light(across, down)));
            }
        });
        to_array(py, light)?.reshape([y.len(), x.len(), 3])
    }
}
