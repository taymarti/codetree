//! Lowers a relq plan (JSON) to a Polars `LazyFrame` and collects it.
//! Tables cross the Python boundary as Arrow IPC, so this crate does not have to
//! share an arrow or pyo3 version with anything else.
use polars::prelude::*;
use pyo3::{exceptions::PyRuntimeError, prelude::*, types::PyBytes};
use serde::Deserialize;
use std::{collections::HashMap, io::Cursor};

#[derive(Deserialize)]
struct X { op: String, ty: String, #[serde(default)] args: Vec<X>, val: Option<String> }

#[derive(Deserialize)]
struct Agg { out: String, f: String, col: Option<String> }

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
enum Node {
    Source { name: String },
    Filter { input: usize, pred: X },
    Select { input: usize, cols: Vec<(String, X)> },
    Agg { input: usize, keys: Vec<String>, aggs: Vec<Agg> },
    Join { left: usize, right: usize, on: Vec<(String, String)>, how: String },
    Asof { left: usize, right: usize, by: Vec<(String, String)>, on: (String, String) },
    Union { inputs: Vec<usize> },
}
#[derive(Deserialize)]
struct PNode { #[serde(flatten)] node: Node, schema: Vec<(String, String)> }
#[derive(Deserialize)]
struct Plan { nodes: Vec<PNode> }

fn dt(ty: &str) -> DataType {
    match ty { "i64" => DataType::Int64, "f64" => DataType::Float64, "bool" => DataType::Boolean, _ => DataType::String }
}

/// IR rule: NaN never escapes a float operation; it becomes null.
fn denan(e: Expr) -> Expr {
    when(e.clone().is_nan()).then(lit(NULL).cast(DataType::Float64)).otherwise(e)
}

fn expr(x: &X) -> Expr {
    let a = |i: usize| expr(&x.args[i]);
    let v = || x.val.as_deref().unwrap();
    let fl = |e: Expr| if x.ty == "f64" { denan(e) } else { e };
    match x.op.as_str() {
        "col" => col(v()),
        "lit" => match (x.val.as_deref(), x.ty.as_str()) {
            (None, t) => lit(NULL).cast(dt(t)),
            // `lit` would give a dynamically typed literal, which Polars narrows to i32.
            (Some(s), "i64") => Expr::Literal(LiteralValue::Scalar(s.parse::<i64>().unwrap().into())),
            (Some(s), "f64") => Expr::Literal(LiteralValue::Scalar(s.parse::<f64>().unwrap().into())),
            (Some(s), "bool") => lit(s == "true"),
            (Some(s), _) => lit(s.to_string()),
        },
        "f64" => a(0).cast(DataType::Float64),
        "add" => fl(a(0) + a(1)), "sub" => fl(a(0) - a(1)), "mul" => fl(a(0) * a(1)), "div" => fl(a(0) / a(1)),
        "bucket" => a(0) - a(0) % a(1), // % takes the sign of the divisor
        "eq" => a(0).eq(a(1)), "ne" => a(0).neq(a(1)),
        "lt" => a(0).lt(a(1)), "le" => a(0).lt_eq(a(1)), "gt" => a(0).gt(a(1)), "ge" => a(0).gt_eq(a(1)),
        "and" => a(0).and(a(1)), "or" => a(0).or(a(1)), "not" => a(0).not(),
        "in" => {
            let s: Series = if x.args[0].ty == "str" { Series::new("v".into(), serde_json::from_str::<Vec<String>>(v()).unwrap()) }
                else { Series::new("v".into(), serde_json::from_str::<Vec<i64>>(v()).unwrap()) };
            a(0).is_in(lit(s).implode(true), false)
        }
        "is_null" => a(0).is_null(),
        "if" => when(a(0)).then(a(1)).otherwise(a(2)),
        o => panic!("unknown scalar op {o}"),
    }
}

fn project(lf: LazyFrame, cols: Vec<Expr>) -> LazyFrame {
    // with_columns broadcasts literals; `select` of only literals would yield one row.
    let names: Vec<String> = (0..cols.len()).map(|i| format!("__p{i}")).collect();
    let tmp: Vec<Expr> = cols.into_iter().zip(&names).map(|(e, n)| e.alias(n.as_str())).collect();
    lf.with_columns(tmp).select(names.iter().map(|n| col(n.as_str())).collect::<Vec<_>>())
}

fn lower(plan: &Plan, src: &HashMap<String, DataFrame>) -> PolarsResult<LazyFrame> {
    let mut out: Vec<LazyFrame> = vec![];
    for n in &plan.nodes {
        let final_cols = |lf: LazyFrame| lf.select(n.schema.iter().map(|(c, _)| col(c.as_str())).collect::<Vec<_>>());
        let schema_of = |i: usize| &plan.nodes[i].schema;
        let lf = match &n.node {
            Node::Source { name } => src[name].clone().lazy(),
            Node::Filter { input, pred } => out[*input].clone().filter(expr(pred)),
            Node::Select { input, cols } => {
                let lf = project(out[*input].clone(), cols.iter().map(|(_, x)| expr(x)).collect());
                lf.select(cols.iter().enumerate().map(|(i, (c, _))| col(format!("__p{i}")).alias(c.as_str())).collect::<Vec<_>>())
            }
            Node::Agg { input, keys, aggs } => {
                let ex: Vec<Expr> = aggs.iter().map(|g| {
                    let c = || col(g.col.as_deref().unwrap());
                    let e = match g.f.as_str() {
                        "n" => len().cast(DataType::Int64),
                        // Polars sums an all-null group to 0; the IR says null.
                        "sum" => {
                            let s = when(c().count().gt(lit(0))).then(c().sum()).otherwise(lit(NULL));
                            if n.schema.iter().any(|(k, t)| *k == g.out && t == "f64") { denan(s) } else { s }
                        }
                        "min" => c().min(), "max" => c().max(),
                        o => panic!("unknown aggregate {o}"),
                    };
                    e.alias(g.out.as_str())
                }).collect();
                let lf = out[*input].clone();
                if keys.is_empty() {
                    final_cols(lf.with_columns([lit(0i64).alias("__k")]).group_by([col("__k")]).agg(ex))
                } else {
                    final_cols(lf.group_by(keys.iter().map(|k| col(k.as_str())).collect::<Vec<_>>()).agg(ex))
                }
            }
            Node::Join { left, right, on, how } => {
                let (lt, rt) = keyed(out[*left].clone(), prefix(out[*right].clone(), schema_of(*right)), on);
                let k: Vec<Expr> = (0..on.len()).map(|i| col(format!("__k{i}"))).collect();
                let ty = if how == "left" { JoinType::Left } else { JoinType::Inner };
                let j = lt.join(rt, k.clone(), k, JoinArgs::new(ty));
                unprefix(j, schema_of(*left), &n.schema)
            }
            Node::Asof { left, right, by, on } => {
                // merge order requires sorted, non-null times. A null left time becomes i64::MIN,
                // which no legal right time precedes, so it stays unmatched.
                let (lt, mut rt) = keyed(out[*left].clone(), prefix(out[*right].clone(), schema_of(*right)), by);
                let l = lt.with_columns([col(on.0.as_str()).fill_null(lit(i64::MIN)).alias("__t")])
                    .sort(["__t"], Default::default());
                let rtime = format!("__r_{}", on.1);
                rt = rt.filter(col(rtime.as_str()).is_not_null());
                let ks = || Some((0..by.len()).map(|i| format!("__k{i}").into()).collect());
                for (_, b) in by { rt = rt.filter(col(format!("__r_{b}")).is_not_null()); }
                let rt = rt.with_columns([col(rtime.as_str()).alias("__t")]).sort(["__t"], Default::default());
                let opt = AsOfOptions {
                    strategy: AsofStrategy::Backward,
                    left_by: if by.is_empty() { None } else { ks() },
                    right_by: if by.is_empty() { None } else { ks() },
                    allow_eq: true, check_sortedness: false, ..Default::default()
                };
                let j = l.join(rt, [col("__t")], [col("__t")], JoinArgs::new(JoinType::AsOf(Box::new(opt))));
                unprefix(j, schema_of(*left), &n.schema)
            }
            Node::Union { inputs } => concat(inputs.iter().map(|i| out[*i].clone()).collect::<Vec<_>>(), UnionArgs::default())?,
        };
        out.push(lf);
    }
    Ok(out.pop().unwrap())
}

/// Copy join keys to `__k0..` on both sides: Polars rejects a key column that is used twice.
fn keyed(l: LazyFrame, r: LazyFrame, on: &[(String, String)]) -> (LazyFrame, LazyFrame) {
    let k = |i: usize| format!("__k{i}");
    (l.with_columns(on.iter().enumerate().map(|(i, (a, _))| col(a.as_str()).alias(k(i))).collect::<Vec<_>>()),
     r.with_columns(on.iter().enumerate().map(|(i, (_, b))| col(format!("__r_{b}")).alias(k(i))).collect::<Vec<_>>()))
}

fn prefix(lf: LazyFrame, schema: &[(String, String)]) -> LazyFrame {
    lf.select(schema.iter().map(|(c, _)| col(c.as_str()).alias(format!("__r_{c}"))).collect::<Vec<_>>())
}
fn unprefix(lf: LazyFrame, left: &[(String, String)], schema: &[(String, String)]) -> LazyFrame {
    lf.select(schema.iter().enumerate().map(|(i, (c, _))| {
        if i < left.len() { col(c.as_str()) } else { col(format!("__r_{c}")).alias(c.as_str()) }
    }).collect::<Vec<_>>())
}

fn err<E: std::fmt::Display>(e: E) -> PyErr { PyRuntimeError::new_err(e.to_string()) }

fn build(plan: &str, tables: Vec<(String, Vec<u8>)>) -> PyResult<LazyFrame> {
    let plan: Plan = serde_json::from_str(plan).map_err(err)?;
    let mut src = HashMap::new();
    for (k, b) in tables { src.insert(k, IpcReader::new(Cursor::new(b)).finish().map_err(err)?); }
    lower(&plan, &src).map_err(err)
}

/// Run `plan` over Arrow IPC *file* payloads; returns an IPC file payload.
#[pyfunction]
fn execute<'py>(py: Python<'py>, plan: &str, tables: Vec<(String, Vec<u8>)>) -> PyResult<Bound<'py, PyBytes>> {
    let buf = py.detach(|| -> PyResult<Vec<u8>> {
        let mut df = build(plan, tables)?.collect().map_err(err)?;
        let mut buf = vec![];
        IpcWriter::new(&mut buf).with_compat_level(CompatLevel::oldest()).finish(&mut df).map_err(err)?;
        Ok(buf)
    })?;
    Ok(PyBytes::new(py, &buf))
}

/// The optimized Polars plan, for inspection.
#[pyfunction]
fn explain(plan: &str, tables: Vec<(String, Vec<u8>)>) -> PyResult<String> {
    build(plan, tables)?.explain(true).map_err(err)
}

#[pymodule]
fn relq_polars(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(execute, m)?)?;
    m.add_function(wrap_pyfunction!(explain, m)?)
}
