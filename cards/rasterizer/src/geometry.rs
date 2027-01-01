use numpy::{
    PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2, PyReadonlyArray3,
};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// A part of the frame, or of a grid finer than the frame. Its edges are in pixels, and the row at
/// `bottom` and the column at `right` lie just outside it.
#[derive(Clone, Copy)]
pub struct Area {
    pub top: usize,
    pub bottom: usize,
    pub left: usize,
    pub right: usize,
}

impl Area {
    pub fn width(&self) -> usize {
        self.right - self.left
    }

    fn pixel_count(&self) -> usize {
        (self.bottom - self.top) * self.width()
    }

    /// The box of whole pixels around the points, cut off at the edges of this area.
    fn spanned(&self, points: &[[f64; 2]]) -> Option<Self> {
        let span = |axis: usize, first: usize, last: usize| {
            let places = points.iter().map(|point| point[axis]);
            let low = places.clone().fold(f64::INFINITY, f64::min).floor();
            let high = places.fold(f64::NEG_INFINITY, f64::max).ceil();
            (
                low.max(first as f64) as usize,
                high.min(last as f64).max(0.0) as usize,
            )
        };
        let (left, right) = span(0, self.left, self.right);
        let (top, bottom) = span(1, self.top, self.bottom);
        (left < right && top < bottom).then_some(Self {
            top,
            bottom,
            left,
            right,
        })
    }
}

/// One layer of a shape, with the pixels of `area` that it covers and the u, v and alpha of each.
pub struct Layer {
    pub area: Area,
    pub covered: Vec<bool>,
    pub reads: Vec<[f32; 3]>,
}

impl Layer {
    fn empty(area: Area) -> Self {
        let pixels = area.pixel_count();
        Self {
            area,
            covered: vec![false; pixels],
            reads: vec![[0.0; 3]; pixels],
        }
    }
}

/// Turns a point of the frame into its coordinates between three corners, which stand for (0, 0),
/// (1, 0) and (0, 1).
#[derive(Clone, Copy)]
pub struct CornerMap {
    pub origin: [f64; 2],
    pub inverse: [[f64; 2]; 2],
}

impl CornerMap {
    #[inline(always)]
    pub fn at(&self, x: f64, y: f64) -> (f64, f64) {
        let (x, y) = (x - self.origin[0], y - self.origin[1]);
        let [across, up] = self.inverse;
        (across[0] * x + across[1] * y, up[0] * x + up[1] * y)
    }
}

struct Quad {
    outline: Vec<[f64; 2]>,
    place: QuadPlace,
}

enum QuadPlace {
    Flat(CornerMap),
    /// The projective map from the frame to the quad's coordinates.
    Perspective([[f64; 3]; 3]),
}

impl Quad {
    fn layer(&self, area: Area) -> Layer {
        let mut layer = Layer::empty(area);
        let mut pixel = 0;
        for row in area.top..area.bottom {
            let y = row as f64 + 0.5;
            for column in area.left..area.right {
                let x = column as f64 + 0.5;
                let (u, v) = match &self.place {
                    QuadPlace::Flat(corner_map) => corner_map.at(x, y),
                    QuadPlace::Perspective(rows) => {
                        let [u, v, depth] = rows.map(|row| row[0] * x + row[1] * y + row[2]);
                        (u / depth, v / depth)
                    }
                };
                if (0.0..=1.0).contains(&u) && (0.0..=1.0).contains(&v) {
                    layer.covered[pixel] = true;
                    layer.reads[pixel] = [u as f32, v as f32, 1.0];
                }
                pixel += 1;
            }
        }
        layer
    }
}

struct Triangle {
    corners: [[f64; 2]; 3],
    /// Which way round the corners go on the frame, 1 for clockwise and -1 for counterclockwise.
    turn: f64,
    corner_map: CornerMap,
    /// The u, v and alpha of each corner.
    reads: [[f64; 3]; 3],
}

impl Triangle {
    fn edges(&self) -> [Edge; 3] {
        std::array::from_fn(|index| {
            let (corner, following) = (self.corners[index], self.corners[(index + 1) % 3]);
            // Both triangles that share an edge start it from the same end, so that rounding gives
            // them the same edge.
            if following < corner {
                Edge::new(following, corner, -self.turn)
            } else {
                Edge::new(corner, following, self.turn)
            }
        })
    }
}

/// A triangle's edge. Like on a GPU, a pixel centered on the edge belongs to the triangle if this
/// is a top or left edge. Pixels on an edge that two triangles share are therefore drawn once.
struct Edge {
    start: [f64; 2],
    across: f64,
    down: f64,
    top_or_left: bool,
}

impl Edge {
    fn new(start: [f64; 2], end: [f64; 2], way: f64) -> Self {
        let (across, down) = (way * (end[0] - start[0]), way * (end[1] - start[1]));
        Self {
            start,
            across,
            down,
            top_or_left: down < 0.0 || (down == 0.0 && across > 0.0),
        }
    }

    #[inline(always)]
    fn holds(&self, x: f64, y: f64) -> bool {
        let side = self.across * (y - self.start[1]) - self.down * (x - self.start[0]);
        side > 0.0 || (side == 0.0 && self.top_or_left)
    }
}

struct Mesh {
    points: Vec<[f64; 2]>,
    triangles: Vec<Triangle>,
}

impl Mesh {
    /// Splits the mesh into layers that are blended one after another, which lays each triangle
    /// over the ones before it like on a GPU. At each pixel, the first triangle goes into the first
    /// layer, the second one into the second layer, and so on.
    fn layers(&self, area: Area) -> Vec<Layer> {
        let mut layers: Vec<Layer> = Vec::new();
        for triangle in &self.triangles {
            let Some(span) = area.spanned(&triangle.corners) else {
                continue;
            };
            let edges = triangle.edges();
            let [origin, across, up] = triangle.reads;
            for row in span.top..span.bottom {
                let y = row as f64 + 0.5;
                for column in span.left..span.right {
                    let x = column as f64 + 0.5;
                    if !edges.iter().all(|edge| edge.holds(x, y)) {
                        continue;
                    }
                    let pixel = (row - area.top) * area.width() + column - area.left;
                    let free = layers.iter().position(|layer| !layer.covered[pixel]);
                    let depth = free.unwrap_or(layers.len());
                    if depth == layers.len() {
                        layers.push(Layer::empty(area));
                    }
                    let layer = &mut layers[depth];
                    let (first, second) = triangle.corner_map.at(x, y);
                    layer.covered[pixel] = true;
                    layer.reads[pixel] = std::array::from_fn(|index| {
                        let start = origin[index];
                        let value =
                            start + first * (across[index] - start) + second * (up[index] - start);
                        value as f32
                    });
                }
            }
        }
        layers
    }
}

enum Kind {
    Quad(Quad),
    Mesh(Mesh),
}

/// A quad or a flat mesh in pixels of the frame, or of a grid finer than it.
#[pyclass(frozen)]
pub struct Shape {
    kind: Kind,
}

impl Shape {
    /// Hands over the shape's layers `fine` rows at a time, because that many are averaged into one
    /// row of the frame.
    pub fn each_layer(
        &self,
        height: usize,
        width: usize,
        fine: usize,
        mut blend: impl FnMut(Layer),
    ) {
        for top in (0..height).step_by(fine) {
            let strip = Area {
                top,
                bottom: top + fine,
                left: 0,
                right: width,
            };
            for layer in self.area_layers(strip) {
                blend(layer);
            }
        }
    }

    fn area_layers(&self, within: Area) -> Vec<Layer> {
        let points = match &self.kind {
            Kind::Quad(quad) => &quad.outline,
            Kind::Mesh(mesh) => &mesh.points,
        };
        let Some(area) = within.spanned(points) else {
            return Vec::new();
        };
        match &self.kind {
            Kind::Quad(quad) => vec![quad.layer(area)],
            Kind::Mesh(mesh) => mesh.layers(area),
        }
    }
}

type LayerArrays<'py> = (
    (usize, usize, usize, usize),
    Bound<'py, PyArray2<bool>>,
    Bound<'py, PyArray1<f32>>,
    Bound<'py, PyArray1<f32>>,
    Bound<'py, PyArray1<f32>>,
);

#[pymethods]
impl Shape {
    /// A quad from its four corners. A flat quad takes the `origin` and the 2x2 `inverse` of its
    /// `CornerMap`, while a quad in perspective takes a 3x3 `inverse` and ignores `origin`.
    #[staticmethod]
    fn quad(
        outline: PyReadonlyArray2<f64>,
        origin: [f64; 2],
        inverse: PyReadonlyArray2<f64>,
    ) -> PyResult<Self> {
        let place = match *inverse.as_slice()? {
            [a, b, c, d] => QuadPlace::Flat(CornerMap {
                origin,
                inverse: [[a, b], [c, d]],
            }),
            [a, b, c, d, e, f, g, h, i] => {
                QuadPlace::Perspective([[a, b, c], [d, e, f], [g, h, i]])
            }
            _ => return Err(PyValueError::new_err("a quad's map has to be 2x2 or 3x3")),
        };
        let outline = outline.as_slice()?.as_chunks().0.to_vec();
        Ok(Self {
            kind: Kind::Quad(Quad { outline, place }),
        })
    }

    /// A mesh from all of its points and its triangles. Each triangle has its corners, the
    /// direction they go round in (1 for clockwise and -1 for counterclockwise), the 2x2 matrix of
    /// its `CornerMap`, and the u, v and alpha of each corner.
    #[staticmethod]
    fn mesh(
        points: PyReadonlyArray2<f64>,
        corners: PyReadonlyArray3<f64>,
        turns: PyReadonlyArray1<f64>,
        inverses: PyReadonlyArray3<f64>,
        reads: PyReadonlyArray3<f64>,
    ) -> PyResult<Self> {
        let corners = corners.as_slice()?.as_chunks().0.as_chunks::<3>().0;
        let inverses = inverses.as_slice()?.as_chunks().0.as_chunks::<2>().0;
        let reads = reads.as_slice()?.as_chunks().0.as_chunks::<3>().0;
        let turns = turns.as_slice()?;
        let triangles = (0..corners.len())
            .map(|index| Triangle {
                corners: corners[index],
                turn: turns[index],
                corner_map: CornerMap {
                    origin: corners[index][0],
                    inverse: inverses[index],
                },
                reads: reads[index],
            })
            .collect();
        let points = points.as_slice()?.as_chunks().0.to_vec();
        Ok(Self {
            kind: Kind::Mesh(Mesh { points, triangles }),
        })
    }

    /// The layers in a whole frame, each with its box, a mask of the pixels it covers there and
    /// their u, v and alpha.
    fn layers<'py>(
        &self,
        py: Python<'py>,
        height: usize,
        width: usize,
    ) -> PyResult<Vec<LayerArrays<'py>>> {
        let frame = Area {
            top: 0,
            bottom: height,
            left: 0,
            right: width,
        };
        let mut arrays = Vec::new();
        for layer in self.area_layers(frame) {
            let Area {
                top,
                bottom,
                left,
                right,
            } = layer.area;
            let values = |index: usize| {
                let pixels = layer.reads.iter().zip(&layer.covered);
                let covered = pixels.filter(|&(_, &covered)| covered);
                PyArray1::from_iter(py, covered.map(|(reads, _)| reads[index]))
            };
            let (u, v, alpha) = (values(0), values(1), values(2));
            let mask =
                PyArray1::from_vec(py, layer.covered).reshape([bottom - top, right - left])?;
            arrays.push(((top, bottom, left, right), mask, u, v, alpha));
        }
        Ok(arrays)
    }
}
