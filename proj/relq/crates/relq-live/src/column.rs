//! Slot-addressed columns, row spaces, and scalar evaluation.
use crate::plan::{Op, Ty, X};
use rustc_hash::{FxHashMap, FxHashSet};
use smallvec::SmallVec;
use std::sync::Arc;

pub type Slot = u32;
pub const NONE: Slot = Slot::MAX;

#[derive(Default)]
pub struct Interner { ids: FxHashMap<Arc<str>, u32>, pub strs: Vec<Arc<str>> }

impl Interner {
    pub fn id(&mut self, s: &str) -> u32 {
        if let Some(&i) = self.ids.get(s) { return i; }
        let (i, a): (u32, Arc<str>) = (self.strs.len() as u32, s.into());
        self.strs.push(a.clone());
        self.ids.insert(a, i);
        i
    }
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum V { Null, I(i64), F(f64), B(bool), S(u32) }

#[derive(Clone, Debug)]
pub enum Data { I(Vec<i64>), F(Vec<f64>), B(Vec<bool>), S(Vec<u32>) }

#[derive(Clone, Debug)]
pub struct Column { pub data: Data, pub ok: Vec<bool> }

macro_rules! each { ($d:expr, $v:ident => $e:expr) => { match $d {
    Data::I($v) => $e, Data::F($v) => $e, Data::B($v) => $e, Data::S($v) => $e } } }

impl Column {
    pub fn new(ty: Ty, n: usize) -> Self {
        let data = match ty {
            Ty::I64 => Data::I(vec![0; n]), Ty::F64 => Data::F(vec![0.0; n]),
            Ty::Bool => Data::B(vec![false; n]), Ty::Str => Data::S(vec![0; n]),
        };
        Column { data, ok: vec![false; n] }
    }
    pub fn grow(&mut self, n: usize) {
        if self.ok.len() < n {
            let n = n.next_power_of_two();
            self.ok.resize(n, false);
            each!(&mut self.data, v => v.resize(n, Default::default()));
        }
    }
    #[inline]
    pub fn get(&self, s: Slot) -> V {
        let s = s as usize;
        if !self.ok[s] { return V::Null; }
        match &self.data { Data::I(v) => V::I(v[s]), Data::F(v) => V::F(v[s]), Data::B(v) => V::B(v[s]), Data::S(v) => V::S(v[s]) }
    }
    #[inline]
    pub fn set(&mut self, s: Slot, x: V) {
        self.grow(s as usize + 1);
        let s = s as usize;
        self.ok[s] = x != V::Null;
        match (&mut self.data, x) {
            (Data::I(v), V::I(x)) => v[s] = x, (Data::F(v), V::F(x)) => v[s] = x,
            (Data::B(v), V::B(x)) => v[s] = x, (Data::S(v), V::S(x)) => v[s] = x,
            (_, V::Null) => {}
            (d, x) => unreachable!("type mismatch {d:?} {x:?}"),
        }
    }
    pub fn gather(&self, at: &[Slot]) -> Column {
        fn g<T: Copy>(v: &[T], at: &[Slot]) -> Vec<T> { at.iter().map(|&s| v[s as usize]).collect() }
        let data = match &self.data {
            Data::I(v) => Data::I(g(v, at)), Data::F(v) => Data::F(g(v, at)),
            Data::B(v) => Data::B(g(v, at)), Data::S(v) => Data::S(g(v, at)),
        };
        Column { data, ok: g(&self.ok, at) }
    }
    /// Write a dense column to the given slots.
    pub fn scatter(&mut self, at: &[Slot], src: &Column) {
        let Some(&m) = at.iter().max() else { return };
        self.grow(m as usize + 1);
        for (i, &s) in at.iter().enumerate() { self.ok[s as usize] = src.ok[i]; }
        fn w<T: Copy>(d: &mut [T], at: &[Slot], s: &[T]) { for (i, &k) in at.iter().enumerate() { d[k as usize] = s[i]; } }
        match (&mut self.data, &src.data) {
            (Data::I(d), Data::I(s)) => w(d, at, s), (Data::F(d), Data::F(s)) => w(d, at, s),
            (Data::B(d), Data::B(s)) => w(d, at, s), (Data::S(d), Data::S(s)) => w(d, at, s),
            _ => unreachable!("type mismatch"),
        }
    }
}

/// Encoded key: one word per column, then a null mask.
pub type Key = SmallVec<[u64; 3]>;

#[inline]
pub fn key(cols: &[Column], ix: &[usize], s: Slot) -> Key {
    let (mut k, mut nulls) = (Key::new(), 0u64);
    for (i, &c) in ix.iter().enumerate() {
        k.push(match cols[c].get(s) {
            V::Null => { nulls |= 1 << i; 0 }
            V::I(x) => x as u64, V::B(x) => x as u64, V::S(x) => x as u64, V::F(_) => unreachable!("f64 key"),
        });
    }
    k.push(nulls);
    k
}
pub fn has_null(k: &Key) -> bool { *k.last().unwrap() != 0 }

/// Row changes for one cycle. A modified row is a removed slot plus an added slot, and slots are
/// not reused until the cycle ends, so old and new values are both readable while it runs.
#[derive(Default, Clone)]
pub struct Delta { pub removed: Vec<Slot>, pub added: Vec<Slot> }

impl Delta { pub fn is_empty(&self) -> bool { self.removed.is_empty() && self.added.is_empty() } }

/// Allocates slots and tracks which are live. Nodes that create rows own one; Select shares its parent's.
#[derive(Default)]
pub struct Space {
    pub live: Vec<bool>, born: Vec<u32>, free: Vec<Slot>, pending: Vec<Slot>, cycle: u32, delta: Delta,
    /// How many steps look rows up again later, and per row how many of them still might.
    pub readers: u16, pub need: Vec<u16>,
    /// The row will never be taken back.
    pub settled: Vec<bool>,
}

impl Space {
    pub fn add(&mut self) -> Slot {
        let s = self.free.pop().unwrap_or_else(|| {
            assert!(self.live.len() < NONE as usize, "row space exhausted");
            self.live.push(false);
            self.born.push(0);
            self.need.push(0);
            self.settled.push(false);
            self.live.len() as Slot - 1
        });
        self.live[s as usize] = true;
        self.born[s as usize] = self.cycle + 1;
        self.need[s as usize] = self.readers;
        self.settled[s as usize] = false;
        self.delta.added.push(s);
        s
    }
    pub fn remove(&mut self, s: Slot) {
        assert!(self.live[s as usize] && !self.settled[s as usize], "a row that was final has been taken back");
        self.live[s as usize] = false;
        self.pending.push(s);
        // Added and removed within one cycle: downstream never sees it.
        if self.born[s as usize] != self.cycle + 1 { self.delta.removed.push(s); }
    }
    pub fn take_delta(&mut self) -> Delta {
        let mut d = std::mem::take(&mut self.delta);
        d.added.retain(|&s| self.live[s as usize]);
        d
    }
    /// Free a row that nothing will look at again. Later steps are not told.
    pub fn forget(&mut self, s: Slot) {
        assert!(std::mem::take(&mut self.live[s as usize]), "forgot a row twice");
        self.pending.push(s);
    }
    pub fn end_cycle(&mut self) {
        self.cycle += 1;
        self.free.append(&mut self.pending);
    }
}

pub fn live_slots(live: &[bool]) -> Vec<Slot> {
    live.iter().enumerate().filter(|(_, &l)| l).map(|(i, _)| i as Slot).collect()
}

/// `X` with column names resolved to arena ids and literals parsed.
pub enum Ex { In(Box<Ex>, FxHashSet<i64>, FxHashSet<u32>), Col(usize), Lit(V, Ty), Un(Op, Box<Ex>), Bin(Op, Box<Ex>, Box<Ex>), If(Box<[Ex; 3]>) }

pub fn resolve(x: &X, schema: &[(String, Ty)], cols: &[usize], sy: &mut Interner) -> Result<Ex, String> {
    let mut a = x.args.iter().map(|e| resolve(e, schema, cols, sy)).collect::<Result<Vec<_>, _>>()?;
    Ok(match x.op {
        Op::Col => {
            let name = x.val.as_deref().unwrap_or("");
            Ex::Col(cols[schema.iter().position(|(c, _)| c == name).ok_or_else(|| format!("no column {name}"))?])
        }
        Op::Lit => Ex::Lit(match (&x.val, x.ty) {
            (None, _) => V::Null,
            (Some(s), Ty::I64) => V::I(s.parse().map_err(|e| format!("{s}: {e}"))?),
            (Some(s), Ty::F64) => V::F(s.parse().map_err(|e| format!("{s}: {e}"))?),
            (Some(s), Ty::Bool) => V::B(s == "true"),
            (Some(s), Ty::Str) => V::S(sy.id(s)),
        }, x.ty),
        Op::In => {
            let text = x.val.as_deref().unwrap_or("[]");
            let bad = |e: serde_json::Error| format!("{text}: {e}");
            let (mut ints, mut strs) = (FxHashSet::default(), FxHashSet::default());
            if x.args[0].ty == Ty::Str { for s in serde_json::from_str::<Vec<String>>(text).map_err(bad)? { strs.insert(sy.id(&s)); } }
            else { ints.extend(serde_json::from_str::<Vec<i64>>(text).map_err(bad)?); }
            Ex::In(Box::new(a.remove(0)), ints, strs)
        }
        Op::F64 | Op::Not | Op::IsNull => Ex::Un(x.op, Box::new(a.remove(0))),
        Op::If => Ex::If(Box::new(a.try_into().map_err(|_| "if takes 3 arguments")?)),
        _ => { let r = a.pop().ok_or("missing argument")?; Ex::Bin(x.op, Box::new(a.pop().ok_or("missing argument")?), Box::new(r)) }
    })
}

/// Evaluate column-at-a-time over the given slots; the result is dense and aligned with `at`.
pub fn eval(e: &Ex, cols: &[Column], at: &[Slot]) -> Column {
    let n = at.len();
    match e {
        Ex::Col(c) => cols[*c].gather(at),
        Ex::Lit(v, ty) => {
            let mut c = Column::new(*ty, n);
            c.ok = vec![*v != V::Null; n];
            match (&mut c.data, *v) {
                (Data::I(d), V::I(x)) => d.fill(x), (Data::F(d), V::F(x)) => d.fill(x),
                (Data::B(d), V::B(x)) => d.fill(x), (Data::S(d), V::S(x)) => d.fill(x), _ => {}
            }
            c
        }
        Ex::In(a, ints, strs) => {
            let a = eval(a, cols, at);
            let v = match &a.data {
                Data::I(v) => v.iter().map(|x| ints.contains(x)).collect(), Data::S(v) => v.iter().map(|x| strs.contains(x)).collect(),
                _ => unreachable!("bad in"),
            };
            Column { data: Data::B(v), ok: a.ok }
        }
        Ex::Un(op, a) => {
            let a = eval(a, cols, at);
            match (op, a.data) {
                (Op::IsNull, _) => Column { data: Data::B(a.ok.iter().map(|o| !o).collect()), ok: vec![true; n] },
                (Op::Not, Data::B(v)) => Column { data: Data::B(v.iter().map(|x| !x).collect()), ok: a.ok },
                (Op::F64, Data::I(v)) => Column { data: Data::F(v.iter().map(|&x| x as f64).collect()), ok: a.ok },
                _ => unreachable!("bad unary"),
            }
        }
        Ex::If(b) => {
            let [c, t, f] = &**b;
            let (c, t, f) = (eval(c, cols, at), eval(t, cols, at), eval(f, cols, at));
            let Data::B(cv) = &c.data else { unreachable!("bad if") };
            let pick: Vec<bool> = cv.iter().zip(&c.ok).map(|(&v, &o)| v && o).collect();
            fn sel<T: Copy>(p: &[bool], t: &[T], f: &[T]) -> Vec<T> { (0..p.len()).map(|i| if p[i] { t[i] } else { f[i] }).collect() }
            let data = match (&t.data, &f.data) {
                (Data::I(a), Data::I(b)) => Data::I(sel(&pick, a, b)), (Data::F(a), Data::F(b)) => Data::F(sel(&pick, a, b)),
                (Data::B(a), Data::B(b)) => Data::B(sel(&pick, a, b)), (Data::S(a), Data::S(b)) => Data::S(sel(&pick, a, b)),
                _ => unreachable!("bad if"),
            };
            Column { data, ok: sel(&pick, &t.ok, &f.ok) }
        }
        Ex::Bin(op, a, b) => {
            let (a, b) = (eval(a, cols, at), eval(b, cols, at));
            if let (Op::And | Op::Or, Data::B(x), Data::B(y)) = (op, &a.data, &b.data) {
                // Kleene: the absorbing value (false for and, true for or) wins over null.
                let absorb = *op == Op::Or;
                let (mut v, mut ok) = (vec![false; n], vec![false; n]);
                for i in 0..n {
                    let hit = (a.ok[i] && x[i] == absorb) || (b.ok[i] && y[i] == absorb);
                    v[i] = if hit { absorb } else { !absorb };
                    ok[i] = hit || (a.ok[i] && b.ok[i]);
                }
                return Column { data: Data::B(v), ok };
            }
            let mut ok: Vec<bool> = a.ok.iter().zip(&b.ok).map(|(x, y)| *x && *y).collect();
            fn z<T: Copy, U>(a: &[T], b: &[T], f: impl Fn(T, T) -> U) -> Vec<U> { a.iter().zip(b).map(|(&x, &y)| f(x, y)).collect() }
            fn cmp<T: Copy + PartialOrd>(op: Op, a: &[T], b: &[T]) -> Data {
                Data::B(match op {
                    Op::Eq => z(a, b, |x, y| x == y), Op::Ne => z(a, b, |x, y| x != y),
                    Op::Lt => z(a, b, |x, y| x < y), Op::Le => z(a, b, |x, y| x <= y),
                    Op::Gt => z(a, b, |x, y| x > y), Op::Ge => z(a, b, |x, y| x >= y),
                    _ => unreachable!("bad comparison"),
                })
            }
            let data = match (op, &a.data, &b.data) {
                (Op::Add, Data::I(x), Data::I(y)) => Data::I(z(x, y, i64::wrapping_add)),
                (Op::Sub, Data::I(x), Data::I(y)) => Data::I(z(x, y, i64::wrapping_sub)),
                (Op::Mul, Data::I(x), Data::I(y)) => Data::I(z(x, y, i64::wrapping_mul)),
                (Op::Bucket, Data::I(x), Data::I(y)) => Data::I(z(x, y, |a, w| a.wrapping_sub(a.rem_euclid(w)))),
                (Op::Add | Op::Sub | Op::Mul | Op::Div, Data::F(x), Data::F(y)) => {
                    let v = match op { Op::Add => z(x, y, |a, b| a + b), Op::Sub => z(x, y, |a, b| a - b), Op::Mul => z(x, y, |a, b| a * b), _ => z(x, y, |a, b| a / b) };
                    for (o, f) in ok.iter_mut().zip(&v) { *o &= !f.is_nan(); }
                    Data::F(v)
                }
                (op, Data::I(x), Data::I(y)) => cmp(*op, x, y), (op, Data::F(x), Data::F(y)) => cmp(*op, x, y),
                (op, Data::B(x), Data::B(y)) => cmp(*op, x, y), (op, Data::S(x), Data::S(y)) => cmp(*op, x, y),
                _ => unreachable!("bad binary"),
            };
            Column { data, ok }
        }
    }
}
