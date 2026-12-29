//! The JSON plan emitted by `relq.ir.Plan.json`.
use serde::Deserialize;

#[derive(Deserialize, Clone, Copy, PartialEq, Debug)]
#[serde(rename_all = "snake_case")]
pub enum Ty { I64, F64, Bool, Str }

#[derive(Deserialize, Clone, Copy, PartialEq, Debug)]
#[serde(rename_all = "snake_case")]
pub enum Op {
    Col, Lit, F64, Add, Sub, Mul, Div, Eq, Ne, Lt, Le, Gt, Ge, And, Or, Not, IsNull, If, Bucket, In,
}

#[derive(Deserialize, Debug)]
pub struct X {
    pub op: Op,
    pub ty: Ty,
    #[serde(default)]
    pub args: Vec<X>,
    pub val: Option<String>,
}

#[derive(Deserialize, Clone, Copy, PartialEq, Debug)]
#[serde(rename_all = "snake_case")]
pub enum F { N, Sum, Min, Max }

#[derive(Deserialize)]
pub struct Agg { pub f: F, pub col: Option<String> }

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case")]
pub enum Node {
    Source { name: String, key: Option<Vec<String>> },
    Filter { input: usize, pred: X },
    Select { input: usize, cols: Vec<(String, X)> },
    Agg { input: usize, keys: Vec<String>, aggs: Vec<Agg> },
    Join { left: usize, right: usize, on: Vec<(String, String)>, how: String },
    Asof { left: usize, right: usize, by: Vec<(String, String)>, on: (String, String) },
    Union { inputs: Vec<usize> },
    /// Holds each row back until every wait is over, then lets it through for good.
    Release { input: usize, waits: Vec<Wait> },
}

/// (source, column, k): over once the clock of the source is past column + k, or if the column is null.
pub type Wait = (String, String, i64);

#[derive(Deserialize)]
pub struct PNode {
    #[serde(flatten)]
    pub node: Node,
    pub schema: Vec<(String, Ty)>,
    /// When a row of this node can no longer be taken back. None: it always can.
    #[serde(default)]
    pub settle: Option<Vec<Wait>>,
    /// Joins: when nothing on the other side can touch a left / right row any more.
    #[serde(default)]
    pub until: Option<(Option<Vec<Wait>>, Option<Vec<Wait>>)>,
    /// As-of joins: future left rows have time + k >= clock for one of these (source, k).
    #[serde(default)]
    pub floor: Option<Vec<(String, i64)>>,
}

#[derive(Deserialize)]
pub struct Plan {
    pub nodes: Vec<PNode>,
    /// Sources with a clock. Empty: nothing is ever forgotten.
    #[serde(default)]
    pub clocks: Vec<String>,
    #[serde(default)]
    pub forget: bool,
    /// Whether output rows stay readable, or are only reported once in the delta.
    #[serde(default = "yes")]
    pub keep: bool,
    /// The nodes whose rows are wanted. By default the last one.
    #[serde(default)]
    pub outs: Vec<usize>,
}
fn yes() -> bool { true }
