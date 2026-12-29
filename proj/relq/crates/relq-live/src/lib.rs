//! Python bindings. Tables cross the boundary as Arrow IPC streams.
mod column;
mod dh;
mod engine;
mod plan;
mod wait;

use arrow::{
    array::*, datatypes::{DataType, Field, Schema}, ipc::{reader::StreamReader, writer::StreamWriter},
};
use column::{Column, Data, Interner, Slot, V};
use engine::{Change, Engine};
use plan::Ty;
use pyo3::{exceptions::PyRuntimeError, prelude::*, types::{PyBool, PyBytes, PyFloat, PyInt, PyString, PyTuple}};
use rustc_hash::FxHashMap;
use std::{panic::{catch_unwind, AssertUnwindSafe}, sync::Arc};

pub(crate) fn err<E: std::fmt::Display>(e: E) -> PyErr { PyRuntimeError::new_err(e.to_string()) }

fn decode(buf: &[u8], tys: &[Ty], sy: &mut Interner) -> Result<Vec<Column>, String> {
    let mut out: Vec<Column> = tys.iter().map(|t| Column::new(*t, 0)).collect();
    for b in StreamReader::try_new(buf, None).map_err(|e| e.to_string())? {
        let b = b.map_err(|e| e.to_string())?;
        if b.num_columns() != tys.len() { return Err("column count does not match the source".into()); }
        for (c, a) in out.iter_mut().zip(b.columns()) {
            let any = a.as_any();
            c.ok.extend((0..a.len()).map(|i| a.is_valid(i)));
            let bad = || format!("unexpected arrow type {}", a.data_type());
            match &mut c.data {
                Data::I(v) => v.extend_from_slice(any.downcast_ref::<Int64Array>().ok_or_else(bad)?.values()),
                Data::F(v) => v.extend_from_slice(any.downcast_ref::<Float64Array>().ok_or_else(bad)?.values()),
                Data::B(v) => { let x = any.downcast_ref::<BooleanArray>().ok_or_else(bad)?; v.extend((0..x.len()).map(|i| x.value(i))) }
                Data::S(v) => { let x = any.downcast_ref::<StringArray>().ok_or_else(bad)?; v.extend(x.iter().map(|s| s.map_or(0, |s| sy.id(s)))) }
            }
        }
    }
    Ok(out)
}

pub(crate) fn encode(e: &Engine, o: usize, slots: &[Slot], weight: Option<usize>) -> Result<Vec<u8>, String> {
    let mut fields = vec![];
    let mut arrays: Vec<ArrayRef> = vec![];
    for (c, (name, _)) in e.read(o, slots).into_iter().zip(&e.schemas[o]) {
        let opt = |i: usize| c.ok[i];
        let n = c.ok.len();
        let a: ArrayRef = match &c.data {
            Data::I(v) => Arc::new((0..n).map(|i| opt(i).then(|| v[i])).collect::<Int64Array>()),
            Data::F(v) => Arc::new((0..n).map(|i| opt(i).then(|| v[i])).collect::<Float64Array>()),
            Data::B(v) => Arc::new((0..n).map(|i| opt(i).then(|| v[i])).collect::<BooleanArray>()),
            Data::S(v) => Arc::new((0..n).map(|i| opt(i).then(|| &*e.syms.strs[v[i] as usize])).collect::<StringArray>()),
        };
        fields.push(Field::new(name, a.data_type().clone(), true));
        arrays.push(a);
    }
    if let Some(removed) = weight {
        fields.push(Field::new("__weight", DataType::Int64, false));
        arrays.push(Arc::new((0..slots.len()).map(|i| Some(if i < removed { -1i64 } else { 1 })).collect::<Int64Array>()));
    }
    let schema = Arc::new(Schema::new(fields));
    let batch = RecordBatch::try_new(schema.clone(), arrays).map_err(|e| e.to_string())?;
    let mut w = StreamWriter::try_new(vec![], &schema).map_err(|e| e.to_string())?;
    w.write(&batch).map_err(|e| e.to_string())?;
    w.into_inner().map_err(|e| e.to_string())
}

#[pyclass]
struct Live { e: Engine, text: Vec<Option<Py<PyString>>> }

#[pymethods]
impl Live {
    #[new]
    fn new(plan: &str) -> PyResult<Self> {
        Ok(Live { e: Engine::new(serde_json::from_str(plan).map_err(err)?).map_err(err)?, text: vec![] })
    }
    /// `changes`: (source, upserts, deleted keys), applied as one cycle; deletes precede upserts.
    /// `clocks`: for sources with a clock, the time before which no more rows will arrive.
    #[pyo3(signature = (changes, clocks = vec![]))]
    fn tick(&mut self, py: Python<'_>, changes: Vec<(String, Option<Vec<u8>>, Option<Vec<u8>>)>, clocks: Vec<(String, i64)>) -> PyResult<()> {
        py.detach(|| {
            let mut m = FxHashMap::default();
            for (name, up, del) in changes {
                let (ut, dt) = self.e.source_types(&name).ok_or_else(|| format!("no source {name}"))?;
                let upserts = up.map(|b| decode(&b, &ut, &mut self.e.syms)).transpose()?;
                let deletes = del.map(|b| decode(&b, &dt, &mut self.e.syms)).transpose()?;
                m.insert(name, Change { upserts, deletes });
            }
            // A panic would leave Python as something that is not an Exception.
            catch_unwind(AssertUnwindSafe(|| self.e.cycle(m, &clocks))).unwrap_or_else(|p| {
                self.e.stop();
                Err(format!("engine panicked: {}", p.downcast_ref::<String>().cloned().or(p.downcast_ref::<&str>().map(|s| s.to_string())).unwrap_or_default()))
            })
        }).map_err(PyRuntimeError::new_err::<String>)
    }
    #[pyo3(signature = (output = 0))]
    fn snapshot<'py>(&self, py: Python<'py>, output: usize) -> PyResult<Bound<'py, PyBytes>> {
        let b = py.detach(|| encode(&self.e, output, &self.e.live(output), None)).map_err(PyRuntimeError::new_err::<String>)?;
        Ok(PyBytes::new(py, &b))
    }
    /// Like `tick`, with rows as tuples, for a few rows at a time. Returns (output, removed rows, added rows)
    /// for every output that changed.
    #[pyo3(signature = (changes, clocks = vec![]))]
    #[allow(clippy::type_complexity)]
    fn tick_rows<'py>(&mut self, py: Python<'py>, changes: Vec<(String, Vec<Bound<'py, PyTuple>>, Vec<Bound<'py, PyTuple>>)>, clocks: Vec<(String, i64)>)
        -> PyResult<Vec<(usize, Vec<Bound<'py, PyTuple>>, Vec<Bound<'py, PyTuple>>)>> {
        let mut m = FxHashMap::default();
        for (name, up, del) in changes {
            let (ut, dt) = self.e.source_types(&name).ok_or_else(|| PyRuntimeError::new_err(format!("no source {name}")))?;
            let upserts = if up.is_empty() { None } else { Some(from_rows(&up, &ut, &mut self.e.syms)?) };
            let deletes = if del.is_empty() { None } else { Some(from_rows(&del, &dt, &mut self.e.syms)?) };
            m.insert(name, Change { upserts, deletes });
        }
        catch_unwind(AssertUnwindSafe(|| self.e.cycle(m, &clocks))).unwrap_or_else(|p| {
            self.e.stop();
            Err(format!("engine panicked: {}", p.downcast_ref::<String>().cloned().or(p.downcast_ref::<&str>().map(|s| s.to_string())).unwrap_or_default()))
        }).map_err(PyRuntimeError::new_err::<String>)?;
        let mut out = vec![];
        for o in 0..self.e.outs.len() {
            let d = self.e.delta(o).clone();
            if d.is_empty() { continue; }
            out.push((o, self.rows(py, o, &d.removed)?, self.rows(py, o, &d.added)?));
        }
        Ok(out)
    }
    /// How many rows are held in tables, waiting for release, and in indexes.
    fn held(&self) -> (usize, usize, usize) { self.e.held() }
    /// Rows the last cycle removed (`__weight` -1) and added (+1).
    fn delta<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        let d = self.e.delta(0);
        let slots: Vec<Slot> = d.removed.iter().chain(&d.added).copied().collect();
        let b = py.detach(|| encode(&self.e, 0, &slots, Some(d.removed.len()))).map_err(PyRuntimeError::new_err::<String>)?;
        Ok(PyBytes::new(py, &b))
    }
}

fn from_rows(rows: &[Bound<'_, PyTuple>], tys: &[Ty], sy: &mut Interner) -> PyResult<Vec<Column>> {
    let mut out: Vec<Column> = tys.iter().map(|t| Column::new(*t, 0)).collect();
    for r in rows {
        if r.len() != tys.len() { return Err(PyRuntimeError::new_err("a row has the wrong number of columns")); }
        for (c, v) in out.iter_mut().zip(r.iter()) {
            let mut ok = !v.is_none();
            match &mut c.data {
                Data::I(d) => d.push(if ok { v.extract()? } else { 0 }),
                Data::F(d) => { let x: f64 = if ok { v.extract()? } else { 0.0 }; ok &= !x.is_nan(); d.push(if ok { x } else { 0.0 }) }
                Data::B(d) => d.push(if ok { v.extract()? } else { false }),
                Data::S(d) => d.push(if ok { sy.id(v.cast::<PyString>()?.to_str()?) } else { 0 }),
            }
            c.ok.push(ok);
        }
    }
    Ok(out)
}

impl Live {
    fn rows<'py>(&mut self, py: Python<'py>, o: usize, at: &[Slot]) -> PyResult<Vec<Bound<'py, PyTuple>>> {
        let n = self.e.schemas[o].len();
        if self.text.len() < self.e.syms.strs.len() { self.text.resize_with(self.e.syms.strs.len(), || None); }
        at.iter().map(|&s| {
            let vals: Vec<Bound<'py, PyAny>> = (0..n).map(|c| match self.e.at(o, c, s) {
                V::Null => py.None().into_bound(py),
                V::I(x) => PyInt::new(py, x).into_any(),
                V::F(x) => PyFloat::new(py, x).into_any(),
                V::B(x) => PyBool::new(py, x).to_owned().into_any(),
                V::S(x) => { let i = x as usize; let strs = &self.e.syms.strs; self.text[i].get_or_insert_with(|| PyString::new(py, &strs[i]).unbind()).bind(py).clone().into_any() }
            }).collect();
            PyTuple::new(py, vals)
        }).collect()
    }
}

#[pymodule]
fn relq_live(m: &Bound<'_, PyModule>) -> PyResult<()> { m.add_class::<Live>()?; m.add_class::<dh::DhSession>() }
