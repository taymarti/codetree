//! Incremental engine in the Deephaven style: a DAG of nodes updated in topological order, one
//! cycle at a time, each node consuming its parents' row deltas and publishing its own. Work per
//! cycle is proportional to the rows that changed (plus the join fan-out), not to table size.
//!
//! Sources may come with clocks: no row before the clock will arrive any more. After each cycle a
//! second pass, from the output back to the sources, forgets rows that this makes useless. A row can go
//! when it is settled (it will never be taken back) and no step will look it up again. Steps keep state
//! per row in joins and groups only, and drop it at the same time.
use crate::{column::*, plan::{self, Plan, Ty, F}, wait::Waiter};
use rustc_hash::FxHashMap;
use std::collections::BTreeMap;

/// Sum that survives retraction: compensated finite part, infinities counted separately.
#[derive(Default, Clone, Copy)]
struct FSum { s: f64, c: f64, n: i64, pinf: i64, ninf: i64 }

impl FSum {
    fn add(&mut self, x: f64, w: i64) {
        self.n += w;
        if x == f64::INFINITY { self.pinf += w } else if x == f64::NEG_INFINITY { self.ninf += w } else {
            let x = x * w as f64;
            let t = self.s + x;
            self.c += if self.s.abs() >= x.abs() { (self.s - t) + x } else { (x - t) + self.s };
            self.s = t;
        }
        if self.n == 0 { *self = Self::default(); } // drop rounding residue
    }
    fn get(&self) -> V {
        match (self.n, self.pinf, self.ninf) {
            (0, ..) => V::Null, (_, 0, 0) => V::F(self.s + self.c), (_, _, 0) => V::F(f64::INFINITY),
            (_, 0, _) => V::F(f64::NEG_INFINITY), _ => V::Null, // inf - inf is NaN, hence null
        }
    }
}

/// Order-preserving i64 image of a number, so one multiset serves both types.
fn rank(v: V) -> i64 {
    match v { V::I(x) => x, V::F(x) => { let b = (x + 0.0).to_bits() as i64; b ^ (((b >> 63) as u64) >> 1) as i64 } _ => unreachable!("min/max type") }
}
fn unrank(r: i64, ty: Ty) -> V {
    if ty == Ty::I64 { V::I(r) } else { V::F(f64::from_bits((r ^ (((r >> 63) as u64) >> 1) as i64) as u64)) }
}

enum Acc {
    N,
    SumI { s: i64, n: i64 },
    SumF(FSum),
    /// Append-only input: only the extreme is needed.
    Ext { best: Option<i64>, max: bool },
    /// Retractable input: full multiset per group.
    Multi { m: BTreeMap<i64, i64>, max: bool },
}

struct Group { rows: i64, accs: Vec<Acc>, slot: Slot, dirty: bool }

struct AggOp { keys: Vec<usize>, aggs: Vec<(F, usize, Ty)>, append_only: bool, ids: FxHashMap<Key, u32>, groups: Vec<Group>, free: Vec<u32> }

impl AggOp {
    fn fresh(&self) -> Vec<Acc> {
        self.aggs.iter().map(|&(f, _, ty)| match (f, ty) {
            (F::N, _) => Acc::N,
            (F::Sum, Ty::I64) => Acc::SumI { s: 0, n: 0 },
            (F::Sum, _) => Acc::SumF(FSum::default()),
            (f, _) if self.append_only => Acc::Ext { best: None, max: f == F::Max },
            (f, _) => Acc::Multi { m: BTreeMap::new(), max: f == F::Max },
        }).collect()
    }
    fn step(&mut self, d: &Delta, cols: &mut [Column], out: &[usize], sp: &mut Space) {
        let mut dirty: Vec<(Key, u32)> = vec![];
        for (slots, w) in [(&d.removed, -1i64), (&d.added, 1)] {
            for &s in slots {
                let k = key(cols, &self.keys, s);
                let g = match self.ids.get(&k) {
                    Some(&g) => g,
                    None => {
                        let grp = Group { rows: 0, accs: self.fresh(), slot: NONE, dirty: false };
                        let g = match self.free.pop() { Some(g) => { self.groups[g as usize] = grp; g } None => { self.groups.push(grp); self.groups.len() as u32 - 1 } };
                        self.ids.insert(k.clone(), g);
                        g
                    }
                };
                let grp = &mut self.groups[g as usize];
                if !grp.dirty { grp.dirty = true; dirty.push((k, g)); }
                grp.rows += w;
                for (acc, &(_, c, _)) in grp.accs.iter_mut().zip(&self.aggs) {
                    if let Acc::N = acc { continue; }
                    let v = cols[c].get(s);
                    if v == V::Null { continue; }
                    match (acc, v) {
                        (Acc::SumI { s, n }, V::I(x)) => { *s = s.wrapping_add(x.wrapping_mul(w)); *n += w; }
                        (Acc::SumF(f), V::F(x)) => f.add(x, w),
                        (Acc::Ext { best, max }, v) => {
                            let r = rank(v);
                            *best = Some(best.map_or(r, |b| if *max { b.max(r) } else { b.min(r) }));
                        }
                        (Acc::Multi { m, .. }, v) => {
                            let e = m.entry(rank(v)).or_insert(0);
                            *e += w;
                            if *e == 0 { m.remove(&rank(v)); }
                        }
                        _ => unreachable!("aggregate type"),
                    }
                }
            }
        }
        for (k, g) in dirty {
            let grp = &mut self.groups[g as usize];
            grp.dirty = false;
            if grp.rows == 0 {
                if grp.slot != NONE { sp.remove(grp.slot); }
                self.ids.remove(&k);
                self.free.push(g);
                continue;
            }
            let (kc, ac) = out.split_at(self.keys.len());
            let vals: Vec<V> = grp.accs.iter().zip(&self.aggs).map(|(a, &(_, _, ty))| match a {
                Acc::N => V::I(grp.rows),
                Acc::SumI { s, n } => if *n == 0 { V::Null } else { V::I(*s) },
                Acc::SumF(f) => f.get(),
                Acc::Ext { best, .. } => best.map_or(V::Null, |b| unrank(b, ty)),
                Acc::Multi { m, max } => (if *max { m.last_key_value() } else { m.first_key_value() }).map_or(V::Null, |(&r, _)| unrank(r, ty)),
            }).collect();
            if grp.slot != NONE {
                if ac.iter().zip(&vals).all(|(&c, v)| cols[c].get(grp.slot) == *v) { continue; } // unchanged: stop here
                sp.remove(grp.slot);
            }
            let new = sp.add();
            if grp.slot != NONE {
                for &c in kc { let v = cols[c].get(grp.slot); cols[c].set(new, v); }
            } else {
                // First emission: any contributing row carries the key; decode it instead of keeping one around.
                for (i, &c) in kc.iter().enumerate() {
                    let v = if k[k.len() - 1] >> i & 1 == 1 { V::Null } else {
                        match &cols[c].data { Data::I(_) => V::I(k[i] as i64), Data::B(_) => V::B(k[i] != 0), Data::S(_) => V::S(k[i] as u32), Data::F(_) => unreachable!("f64 key") }
                    };
                    cols[c].set(new, v);
                }
            }
            for (&c, v) in ac.iter().zip(vals) { cols[c].set(new, v); }
            grp.slot = new;
        }
    }
}

impl AggOp {
    /// The row of a group is settled, so the group has seen its last input.
    fn settled(&mut self, cols: &[Column], out: &[usize], s: Slot) {
        let ix: Vec<usize> = out[..self.keys.len()].to_vec();
        if let Some(g) = self.ids.remove(&key(cols, &ix, s)) { self.groups[g as usize].accs.clear(); self.free.push(g); }
    }
}

/// Copies left/right payloads into a new output row; `r == NONE` leaves the right side null.
struct Pairs { l: Vec<usize>, r: Vec<usize> }
impl Pairs {
    fn emit(&self, cols: &mut [Column], out: &[usize], sp: &mut Space, l: Slot, r: Slot) -> Slot {
        let s = sp.add();
        for (&c, &o) in self.l.iter().zip(out) { let v = cols[c].get(l); cols[o].set(s, v); }
        for (&c, &o) in self.r.iter().zip(&out[self.l.len()..]) { let v = if r == NONE { V::Null } else { cols[c].get(r) }; cols[o].set(s, v); }
        s
    }
}

#[derive(Default)]
struct Side { l: Vec<Slot>, r: Vec<Slot>, /** Right rows were forgotten, so the left rows here have matches all the same. */ met: bool }
impl Side { fn alone(&self) -> bool { self.r.is_empty() && !self.met } }

struct JoinOp { lk: Vec<usize>, rk: Vec<usize>, left: bool, pairs: Pairs, ix: FxHashMap<Key, Side>, out: FxHashMap<(Slot, Slot), Slot>, until: [Option<Waiter>; 2] }

fn drop_from(v: &mut Vec<Slot>, s: Slot) { let i = v.iter().position(|&x| x == s).expect("row not in join index"); v.swap_remove(i); }

impl JoinOp {
    /// Nothing will touch the matches of these rows again. Their output rows live on by themselves.
    fn forget(&mut self, cols: &[Column], side: usize, rows: &[Slot]) {
        for &s in rows {
            let k = key(cols, if side == 0 { &self.lk } else { &self.rk }, s);
            if has_null(&k) { if side == 0 { self.out.remove(&(s, NONE)); } continue; }
            let e = self.ix.get_mut(&k).expect("row not in join index");
            if side == 0 {
                drop_from(&mut e.l, s);
                for &r in &e.r { self.out.remove(&(s, r)); }
                if e.alone() { self.out.remove(&(s, NONE)); }
            } else {
                drop_from(&mut e.r, s);
                e.met = true;
                for &l in &e.l { self.out.remove(&(l, s)); }
            }
            if e.l.is_empty() && e.r.is_empty() { self.ix.remove(&k); }
        }
    }
    fn step(&mut self, dl: &Delta, dr: &Delta, cols: &mut [Column], out: &[usize], sp: &mut Space) {
        let (left, pairs) = (self.left, &self.pairs);
        for &l in &dl.removed {
            let k = key(cols, &self.lk, l);
            if has_null(&k) { if left { sp.remove(self.out.remove(&(l, NONE)).unwrap()); } continue; }
            let e = self.ix.get_mut(&k).unwrap();
            drop_from(&mut e.l, l);
            for &r in &e.r { sp.remove(self.out.remove(&(l, r)).unwrap()); }
            if left && e.alone() { sp.remove(self.out.remove(&(l, NONE)).unwrap()); }
            if e.l.is_empty() && e.r.is_empty() { self.ix.remove(&k); }
        }
        for &r in &dr.removed {
            let k = key(cols, &self.rk, r);
            if has_null(&k) { continue; }
            let e = self.ix.get_mut(&k).unwrap();
            drop_from(&mut e.r, r);
            for &l in &e.l {
                sp.remove(self.out.remove(&(l, r)).unwrap());
                if left && e.alone() { self.out.insert((l, NONE), pairs.emit(cols, out, sp, l, NONE)); }
            }
            if e.l.is_empty() && e.r.is_empty() { self.ix.remove(&k); }
        }
        for &r in &dr.added {
            let k = key(cols, &self.rk, r);
            if has_null(&k) { continue; }
            let e = self.ix.entry(k).or_default();
            for &l in &e.l {
                if left && e.alone() { sp.remove(self.out.remove(&(l, NONE)).unwrap()); }
                self.out.insert((l, r), pairs.emit(cols, out, sp, l, r));
            }
            e.r.push(r);
        }
        for &l in &dl.added {
            let k = key(cols, &self.lk, l);
            if has_null(&k) { if left { self.out.insert((l, NONE), pairs.emit(cols, out, sp, l, NONE)); } continue; }
            let e = self.ix.entry(k).or_default();
            for &r in &e.r { self.out.insert((l, r), pairs.emit(cols, out, sp, l, r)); }
            if left && e.alone() { self.out.insert((l, NONE), pairs.emit(cols, out, sp, l, NONE)); }
            e.l.push(l);
        }
    }
}

#[derive(Default)]
struct Times { l: BTreeMap<i64, Vec<Slot>>, r: BTreeMap<i64, Slot> }

struct AsofOp {
    lk: Vec<usize>, rk: Vec<usize>, lt: usize, rt: usize, pairs: Pairs, ix: FxHashMap<Key, Times>, out: FxHashMap<Slot, (Slot, Slot)>,
    /// (clock, k) for each way a future left row can come about: its time is at least one of clock - k.
    floor: Option<Vec<(usize, i64)>>,
    left_of: Vec<Slot>,
    /// Keys to look at once no left row before this time can come, so that older right rows may go.
    wake: BTreeMap<i64, Vec<Key>>,
}

impl AsofOp {
    fn track(&mut self, o: Slot, l: Slot) {
        if self.left_of.len() <= o as usize { self.left_of.resize((o as usize + 1).next_power_of_two(), NONE); }
        self.left_of[o as usize] = l;
    }
    /// `rows` are output rows that are settled. Returns left and right rows that are no longer needed.
    fn forget(&mut self, cols: &[Column], clocks: &[i64], rows: &[Slot], added: &[Slot], right: &Space) -> (Vec<Slot>, Vec<Slot>) {
        let (mut done_l, mut done_r, mut look) = (vec![], vec![], vec![]);
        for &o in rows {
            let l = self.left_of[o as usize];
            self.out.remove(&l);
            done_l.push(l);
            let k = key(cols, &self.lk, l);
            if let (V::I(t), false) = (cols[self.lt].get(l), has_null(&k)) {
                let e = self.ix.get_mut(&k).unwrap();
                let v = e.l.get_mut(&t).unwrap();
                v.retain(|&x| x != l);
                if v.is_empty() { e.l.remove(&t); }
                look.push(k);
            }
        }
        for &r in added {
            let k = key(cols, &self.rk, r);
            match cols[self.rt].get(r) {
                V::I(t) if !has_null(&k) => if self.floor.is_some() { self.wake.entry(t).or_default().push(k) },
                _ => done_r.push(r), // matches nothing
            }
        }
        let low = self.floor.as_ref().and_then(|f| f.iter().map(|&(c, k)| clocks[c].saturating_sub(k)).min()).unwrap_or(i64::MIN);
        while let Some(e) = self.wake.first_entry() {
            if *e.key() > low { break; }
            look.append(&mut e.remove());
        }
        look.sort_unstable();
        look.dedup();
        for k in look {
            let Some(e) = self.ix.get_mut(&k) else { continue };
            // The latest right row up to `bound` serves everything that waits or is still to come.
            let bound = e.l.first_key_value().map_or(low, |(&t, _)| t.min(low));
            // Only a settled one, though: another might still be taken back, and then the one before it counts.
            let mut open = false;
            let keep = e.r.range(..=bound).rev().find(|(_, &r)| { let ok = right.settled[r as usize]; open |= !ok; ok }).map(|(&t, _)| t);
            if let Some(t) = keep {
                if e.r.first_key_value().is_some_and(|(&f, _)| f < t) {
                    let later = e.r.split_off(&t);
                    for (t, r) in std::mem::replace(&mut e.r, later) {
                        if right.settled[r as usize] { done_r.push(r) } else { e.r.insert(t, r); open = true; }
                    }
                }
            }
            if open && low > i64::MIN { self.wake.entry(low.saturating_add(1)).or_default().push(k.clone()); }
            if e.l.is_empty() && e.r.is_empty() { self.ix.remove(&k); }
        }
        (done_l, done_r)
    }
}

impl AsofOp {
    fn step(&mut self, dl: &Delta, dr: &Delta, cols: &mut [Column], out: &[usize], sp: &mut Space) -> Result<(), String> {
        let at = |cols: &[Column], ks: &[usize], t: usize, s: Slot| {
            let k = key(cols, ks, s);
            match cols[t].get(s) { V::I(t) if !has_null(&k) => Some((k, t)), _ => None }
        };
        // A right row at t governs left rows in [t, next right time); collect those, re-match each once.
        fn hit(e: &Times, t: i64, dirty: &mut Vec<(Key, i64, Slot)>, k: &Key) {
            use std::ops::Bound::*;
            let end = e.r.range((Excluded(t), Unbounded)).next().map_or(Unbounded, |(&n, _)| Excluded(n));
            for (&lt, ls) in e.l.range((Included(t), end)) { dirty.extend(ls.iter().map(|&l| (k.clone(), lt, l))); }
        }
        let mut dirty = vec![];
        for &l in &dl.removed {
            sp.remove(self.out.remove(&l).unwrap().1);
            if let Some((k, t)) = at(cols, &self.lk, self.lt, l) {
                let e = self.ix.get_mut(&k).unwrap();
                let v = e.l.get_mut(&t).unwrap();
                v.retain(|&x| x != l);
                if v.is_empty() { e.l.remove(&t); }
            }
        }
        for &r in &dr.removed {
            let Some((k, t)) = at(cols, &self.rk, self.rt, r) else { continue };
            let e = self.ix.get_mut(&k).unwrap();
            hit(e, t, &mut dirty, &k);
            e.r.remove(&t);
        }
        for &r in &dr.added {
            let Some((k, t)) = at(cols, &self.rk, self.rt, r) else { continue };
            let e = self.ix.entry(k.clone()).or_default();
            if e.r.insert(t, r).is_some() { return Err("as-of join: right side is not unique per (by, on)".into()); }
            hit(e, t, &mut dirty, &k);
        }
        for &l in &dl.added {
            let mut m = NONE;
            if let Some((k, t)) = at(cols, &self.lk, self.lt, l) {
                let e = self.ix.entry(k).or_default();
                m = e.r.range(..=t).next_back().map_or(NONE, |(_, &r)| r);
                e.l.entry(t).or_default().push(l);
            }
            let o = self.pairs.emit(cols, out, sp, l, m);
            self.track(o, l);
            self.out.insert(l, (m, o));
        }
        for (k, t, l) in dirty {
            let m = self.ix[&k].r.range(..=t).next_back().map_or(NONE, |(_, &r)| r);
            let o = self.out[&l];
            if o.0 != m {
                sp.remove(o.1);
                let n = self.pairs.emit(cols, out, sp, l, m);
                self.track(n, l);
                self.out.insert(l, (m, n));
            }
        }
        for d in [&dl.removed, &dr.removed] { // drop emptied keys
            for &s in d {
                let (ks, t) = if std::ptr::eq(d, &dl.removed) { (&self.lk, self.lt) } else { (&self.rk, self.rt) };
                if let Some((k, _)) = at(cols, ks, t, s) {
                    if self.ix.get(&k).is_some_and(|e| e.l.is_empty() && e.r.is_empty()) { self.ix.remove(&k); }
                }
            }
        }
        Ok(())
    }
}

enum Oper {
    /// `ids` maps key to live slot for keyed sources; `None` means append-only.
    Source { name: String, key: Vec<usize>, ids: Option<FxHashMap<Key, Slot>> },
    Filter { input: usize, pred: Ex },
    Select { input: usize, exprs: Vec<(usize, Ex)> },
    Agg { input: usize, op: AggOp },
    Join { l: usize, r: usize, op: JoinOp },
    Asof { l: usize, r: usize, op: AsofOp },
    Union { inputs: Vec<usize>, src: Vec<Vec<usize>>, out: FxHashMap<(u32, Slot), Slot> },
    /// Lets rows of its input through, like Filter, but later.
    Release { input: usize, wait: Waiter },
}

/// `settle` is set on steps that make rows, if those rows settle at some point.
/// `space` says which rows are live here, `home` is the space of the step that made them.
struct NodeState { op: Oper, cols: Vec<usize>, space: usize, home: usize, append_only: bool, delta: Delta, settle: Option<Waiter> }

fn mark(live: &mut Vec<bool>, rows: &[Slot]) {
    if let Some(&m) = rows.iter().max() { if live.len() <= m as usize { live.resize((m as usize + 1).next_power_of_two(), false); } }
    for &s in rows { live[s as usize] = true; }
}

pub struct Change { pub upserts: Option<Vec<Column>>, pub deletes: Option<Vec<Column>> }

pub struct Engine {
    cols: Vec<Column>, spaces: Vec<Space>, nodes: Vec<NodeState>, pub outs: Vec<usize>,
    pub schemas: Vec<Vec<(String, Ty)>>, pub syms: Interner, poisoned: bool,
    clocks: Vec<(String, i64)>, forget: bool,
    /// Per node: how many of the steps that look rows up again sit behind it, reading the same rows.
    behind: Vec<u16>,
}

impl Engine {
    pub fn new(plan: Plan) -> Result<Self, String> {
        let mut e = Engine { cols: vec![], spaces: vec![], nodes: vec![], schemas: vec![], syms: Interner::default(), poisoned: false,
            outs: if plan.outs.is_empty() { vec![plan.nodes.len().max(1) - 1] } else { plan.outs.clone() },
            clocks: plan.clocks.iter().map(|c| (c.clone(), i64::MIN + 1)).collect(), forget: plan.forget, behind: vec![] };
        let start = vec![i64::MIN + 1; plan.clocks.len()];
        let clock = |s: &str| plan.clocks.iter().position(|c| c == s).ok_or_else(|| format!("source {s} has no clock"));
        let schemas: Vec<Vec<(String, Ty)>> = plan.nodes.iter().map(|n| n.schema.clone()).collect();
        for (i, n) in plan.nodes.into_iter().enumerate() {
            let col = |cols: &[usize], n: usize, c: &str| -> Result<usize, String> {
                Ok(cols[schemas[n].iter().position(|(x, _)| x == c).ok_or_else(|| format!("no column {c}"))?])
            };
            let at = |nodes: &[NodeState], n: usize, c: &str| col(&nodes[n].cols, n, c);
            let waiter = |cols: &[usize], n: usize, w: &[plan::Wait]| -> Result<Waiter, String> {
                Ok(Waiter::new(w.iter().map(|(s, c, k)| Ok((clock(s)?, col(cols, n, c)?, *k))).collect::<Result<_, String>>()?, &start))
            };
            let ns = &e.nodes;
            let fresh = |cols: &mut Vec<Column>| -> Vec<usize> { schemas[i].iter().map(|(_, t)| { cols.push(Column::new(*t, 0)); cols.len() - 1 }).collect() };
            let (op, cols, shared, append_only) = match n.node {
                plan::Node::Source { name, key } => {
                    let cols = fresh(&mut e.cols);
                    let kc = key.iter().flatten().map(|k| schemas[i].iter().position(|(c, _)| c == k).map(|p| cols[p]).ok_or(format!("no column {k}"))).collect::<Result<_, _>>()?;
                    let ap = key.is_none();
                    (Oper::Source { name, key: kc, ids: key.map(|_| FxHashMap::default()) }, cols, None, ap)
                }
                plan::Node::Filter { input, pred } => {
                    let pred = resolve(&pred, &schemas[input], &ns[input].cols, &mut e.syms)?;
                    (Oper::Filter { input, pred }, ns[input].cols.clone(), None, ns[input].append_only)
                }
                plan::Node::Select { input, cols } => {
                    // Plain column references share the parent's storage.
                    let (mut out, mut exprs) = (vec![], vec![]);
                    for (_, x) in &cols {
                        out.push(match resolve(x, &schemas[input], &ns[input].cols, &mut e.syms)? {
                            Ex::Col(c) => c,
                            ex => { e.cols.push(Column::new(x.ty, 0)); exprs.push((e.cols.len() - 1, ex)); e.cols.len() - 1 }
                        });
                    }
                    (Oper::Select { input, exprs }, out, Some(ns[input].space), ns[input].append_only)
                }
                plan::Node::Agg { input, keys, aggs } => {
                    let keys = keys.iter().map(|k| at(ns, input, k)).collect::<Result<_, _>>()?;
                    let aggs = aggs.iter().map(|a| Ok(match &a.col {
                        None => (a.f, 0, Ty::I64),
                        Some(c) => (a.f, at(ns, input, c)?, schemas[input].iter().find(|(x, _)| x == c).unwrap().1),
                    })).collect::<Result<_, String>>()?;
                    let op = AggOp { keys, aggs, append_only: ns[input].append_only, ids: Default::default(), groups: vec![], free: vec![] };
                    (Oper::Agg { input, op }, fresh(&mut e.cols), None, false)
                }
                plan::Node::Join { left: l, right: r, on, how } => {
                    let lk = on.iter().map(|(a, _)| at(ns, l, a)).collect::<Result<_, _>>()?;
                    let rk = on.iter().map(|(_, b)| at(ns, r, b)).collect::<Result<_, _>>()?;
                    let pay = schemas[i][schemas[l].len()..].iter().map(|(c, _)| at(ns, r, c)).collect::<Result<_, _>>()?;
                    let ap = how == "inner" && ns[l].append_only && ns[r].append_only;
                    let op = JoinOp { lk, rk, left: how == "left", pairs: Pairs { l: ns[l].cols.clone(), r: pay }, ix: Default::default(), out: Default::default(),
                        until: match &n.until {
                            Some((a, b)) => [a.as_ref().map(|w| waiter(&ns[l].cols, l, w)).transpose()?, b.as_ref().map(|w| waiter(&ns[r].cols, r, w)).transpose()?],
                            None => [None, None],
                        } };
                    (Oper::Join { l, r, op }, fresh(&mut e.cols), None, ap)
                }
                plan::Node::Asof { left: l, right: r, by, on } => {
                    let lk = by.iter().map(|(a, _)| at(ns, l, a)).collect::<Result<_, _>>()?;
                    let rk = by.iter().map(|(_, b)| at(ns, r, b)).collect::<Result<_, _>>()?;
                    let pay = schemas[i][schemas[l].len()..].iter().map(|(c, _)| at(ns, r, c)).collect::<Result<_, _>>()?;
                    let op = AsofOp { lk, rk, lt: at(ns, l, &on.0)?, rt: at(ns, r, &on.1)?, pairs: Pairs { l: ns[l].cols.clone(), r: pay }, ix: Default::default(), out: Default::default(),
                        floor: n.floor.as_ref().map(|f| f.iter().map(|(s, k)| Ok((clock(s)?, *k))).collect::<Result<_, String>>()).transpose()?, left_of: vec![], wake: BTreeMap::new() };
                    (Oper::Asof { l, r, op }, fresh(&mut e.cols), None, false)
                }
                plan::Node::Release { input, waits } => {
                    let wait = waiter(&ns[input].cols, input, &waits)?;
                    (Oper::Release { input, wait }, ns[input].cols.clone(), None, true)
                }
                plan::Node::Union { inputs } => {
                    let src = inputs.iter().map(|&i| ns[i].cols.clone()).collect();
                    let ap = inputs.iter().all(|&i| ns[i].append_only);
                    (Oper::Union { inputs, src, out: Default::default() }, fresh(&mut e.cols), None, ap)
                }
            };
            let from = match &op { Oper::Filter { input, .. } | Oper::Select { input, .. } | Oper::Release { input, .. } => Some(ns[*input].home), _ => None };
            let settle = match (&n.settle, from) { (Some(w), None) => Some(waiter(&cols, i, w)?), _ => None };
            let space = shared.unwrap_or_else(|| { e.spaces.push(Space::default()); e.spaces.len() - 1 });
            e.nodes.push(NodeState { op, cols, space, home: from.unwrap_or(space), append_only, delta: Delta::default(), settle });
        }
        e.behind = vec![0; e.nodes.len()];
        for i in (0..e.nodes.len()).rev() {
            let (looks, through): (Vec<usize>, Vec<usize>) = match &e.nodes[i].op {
                Oper::Join { l, r, .. } | Oper::Asof { l, r, .. } => (vec![*l, *r], vec![]),
                Oper::Filter { input, .. } | Oper::Select { input, .. } | Oper::Release { input, .. } => (vec![], vec![*input]),
                _ => (vec![], vec![]),
            };
            if plan.keep && e.outs.contains(&i) { e.behind[i] += 1; }
            for p in looks { e.behind[p] += 1; }
            for p in through { e.behind[p] += e.behind[i]; }
            let s = e.nodes[i].home;
            e.spaces[s].readers = e.behind[i]; // the step that makes the rows comes last
        }
        for &o in &e.outs { e.schemas.push(schemas.get(o).ok_or("no such output")?.clone()); }
        Ok(e)
    }

    pub fn source_types(&self, name: &str) -> Option<(Vec<Ty>, Vec<Ty>)> {
        let ty = |c: &usize| match self.cols[*c].data { Data::I(_) => Ty::I64, Data::F(_) => Ty::F64, Data::B(_) => Ty::Bool, Data::S(_) => Ty::Str };
        self.nodes.iter().find_map(|n| match &n.op {
            Oper::Source { name: s, key, .. } if s == name => Some((n.cols.iter().map(ty).collect(), key.iter().map(ty).collect())),
            _ => None,
        })
    }

    /// One update cycle. All sources change together and the output moves from one consistent state to the next.
    pub fn cycle(&mut self, mut changes: FxHashMap<String, Change>, clocks: &[(String, i64)]) -> Result<(), String> {
        if self.poisoned { return Err("engine stopped after an earlier error".into()); }
        for (name, t) in clocks {
            let c = self.clocks.iter_mut().find(|c| c.0 == *name).ok_or_else(|| format!("source {name} has no clock"))?;
            c.1 = c.1.max(*t);
        }
        let now: Vec<i64> = self.clocks.iter().map(|c| c.1).collect();
        let mut dropped: Vec<(usize, Slot, u16)> = vec![]; // rows that a filter kept from this many readers
        for i in 0..self.nodes.len() {
            let (done, rest) = self.nodes.split_at_mut(i);
            let node = &mut rest[0];
            let (cols, out) = (&mut self.cols[..], &node.cols[..]);
            let sp = &mut self.spaces[node.space];
            let d = |i: usize| &done[i].delta;
            let mut own = true; // does this node publish through its own space?
            match &mut node.op {
                Oper::Source { name, key: kc, ids } => if let Some(ch) = changes.remove(name) {
                    if let (Some(dels), Some(ids)) = (ch.deletes, ids.as_mut()) {
                        let ix: Vec<usize> = (0..dels.len()).collect();
                        for r in 0..dels[0].ok.len() { if let Some(s) = ids.remove(&key(&dels, &ix, r as Slot)) { sp.remove(s); } }
                    }
                    if let Some(ups) = ch.upserts {
                        let n = ups.first().map_or(0, |c| c.ok.len());
                        let slots: Vec<Slot> = (0..n).map(|_| sp.add()).collect();
                        for (&c, u) in out.iter().zip(&ups) { cols[c].scatter(&slots, u); }
                        if let Some(ids) = ids { for s in slots { if let Some(old) = ids.insert(key(cols, kc, s), s) { sp.remove(old); } } }
                    }
                },
                Oper::Filter { input, pred } => {
                    let p = d(*input);
                    own = false;
                    let live = &mut sp.live;
                    let removed = p.removed.iter().copied().filter(|&s| live.get_mut(s as usize).is_some_and(std::mem::take)).collect();
                    let m = eval(pred, cols, &p.added);
                    let Data::B(v) = &m.data else { unreachable!("filter type") };
                    let added: Vec<Slot> = p.added.iter().enumerate().filter(|(i, _)| v[*i] && m.ok[*i]).map(|(_, &s)| s).collect();
                    if self.forget && self.behind[i] > 0 {
                        dropped.extend(p.added.iter().enumerate().filter(|(i, _)| !(v[*i] && m.ok[*i])).map(|(_, &s)| (node.home, s, self.behind[i])));
                    }
                    mark(live, &added);
                    node.delta = Delta { removed, added };
                }
                Oper::Release { input, wait } => {
                    let p = d(*input);
                    own = false;
                    for &s in &p.removed {
                        if !wait.remove(cols, s) { self.poisoned = true; return Err("a row that was final has been taken back".into()); }
                    }
                    let mut added = wait.advance(cols, &now);
                    added.extend(p.added.iter().copied().filter(|&s| wait.insert(cols, s)));
                    mark(&mut sp.live, &added);
                    node.delta = Delta { removed: vec![], added };
                }
                Oper::Select { input, exprs } => {
                    own = false;
                    node.delta = d(*input).clone();
                    for (c, ex) in exprs { let v = eval(ex, cols, &node.delta.added); cols[*c].scatter(&node.delta.added, &v); }
                }
                Oper::Agg { input, op } => if !d(*input).is_empty() { op.step(d(*input), cols, out, sp) },
                Oper::Join { l, r, op } => if !(d(*l).is_empty() && d(*r).is_empty()) { op.step(d(*l), d(*r), cols, out, sp) },
                Oper::Asof { l, r, op } => if !(d(*l).is_empty() && d(*r).is_empty()) {
                    if let Err(e) = op.step(d(*l), d(*r), cols, out, sp) { self.poisoned = true; return Err(e); }
                },
                Oper::Union { inputs, src, out: map } => for (j, &p) in inputs.iter().enumerate() {
                    for s in &d(p).removed { sp.remove(map.remove(&(j as u32, *s)).unwrap()); }
                    for &s in &d(p).added {
                        let n = sp.add();
                        for (&c, &o) in src[j].iter().zip(out) { let v = cols[c].get(s); cols[o].set(n, v); }
                        map.insert((j as u32, s), n);
                    }
                },
            }
            if own { node.delta = sp.take_delta(); }
        }
        if self.forget { self.sweep(&now, dropped); }
        for s in &mut self.spaces { s.end_cycle(); }
        Ok(())
    }

    /// Forget what the clocks have made useless. Goes backwards, so that a row can take its inputs along.
    fn sweep(&mut self, now: &[i64], dropped: Vec<(usize, Slot, u16)>) {
        let mut gone: Vec<(usize, Slot)> = vec![];
        fn done(spaces: &mut [Space], gone: &mut Vec<(usize, Slot)>, home: usize, s: Slot, n: u16) {
            let sp = &mut spaces[home];
            sp.need[s as usize] -= n;
            if sp.need[s as usize] == 0 && sp.settled[s as usize] { gone.push((home, s)); }
        }
        for (home, s, n) in dropped { done(&mut self.spaces, &mut gone, home, s, n); }
        let cols = &self.cols[..];
        let mut settled: Vec<Vec<Slot>> = vec![];
        for NodeState { home, delta, settle, .. } in &mut self.nodes {
            let mut fresh = vec![];
            if let Some(w) = settle {
                for &s in &delta.removed { w.remove(cols, s); }
                fresh = w.advance(cols, now);
                fresh.extend(delta.added.iter().copied().filter(|&s| w.insert(cols, s)));
                let sp = &mut self.spaces[*home];
                for &s in &fresh {
                    sp.settled[s as usize] = true;
                    if sp.need[s as usize] == 0 { gone.push((*home, s)); }
                }
            }
            settled.push(fresh);
        }
        for i in (0..self.nodes.len()).rev() {
            let (before, rest) = self.nodes.split_at_mut(i);
            let NodeState { op, cols: out, .. } = &mut rest[0];
            let fresh = std::mem::take(&mut settled[i]);
            match op {
                Oper::Agg { op, .. } => for &s in &fresh { op.settled(cols, out, s); },
                Oper::Asof { l, r, op } => {
                    let (hl, hr) = (before[*l].home, before[*r].home);
                    let (dl, dr) = op.forget(cols, now, &fresh, &before[*r].delta.added, &self.spaces[hr]);
                    for s in dl { done(&mut self.spaces, &mut gone, hl, s, 1); }
                    for s in dr { done(&mut self.spaces, &mut gone, hr, s, 1); }
                }
                Oper::Join { l, r, op } => for (side, &p) in [&*l, &*r].into_iter().enumerate() {
                    let Some(mut w) = op.until[side].take() else { continue };
                    let d = &before[p].delta;
                    for &s in &d.removed { w.remove(cols, s); }
                    let mut rows = w.advance(cols, now);
                    rows.extend(d.added.iter().copied().filter(|&s| w.insert(cols, s)));
                    op.until[side] = Some(w);
                    op.forget(cols, side, &rows);
                    for s in rows { done(&mut self.spaces, &mut gone, before[p].home, s, 1); }
                },
                _ => {}
            }
        }
        for (home, s) in gone {
            self.spaces[home].forget(s);
            for n in &self.nodes {
                if n.home == home && n.space != home { if let Some(l) = self.spaces[n.space].live.get_mut(s as usize) { *l = false; } }
            }
        }
    }

    pub fn stop(&mut self) { self.poisoned = true; }

    /// Rows held: in tables, waiting, and in the indexes of joins and groups.
    pub fn held(&self) -> (usize, usize, usize) {
        let rows = self.nodes.iter().filter(|n| n.space == n.home && !matches!(n.op, Oper::Select { .. })).map(|n| self.spaces[n.home].live.iter().filter(|&&l| l).count()).sum();
        let waiting = self.nodes.iter().map(|n| match &n.op { Oper::Release { wait, .. } => wait.len(), _ => 0 }).sum();
        let index = self.nodes.iter().map(|n| match &n.op {
            Oper::Agg { op, .. } => op.ids.len(),
            Oper::Join { op, .. } => op.out.len() + op.ix.values().map(|e| e.l.len() + e.r.len()).sum::<usize>(),
            Oper::Asof { op, .. } => op.out.len() + op.wake.values().map(|v| v.len()).sum::<usize>() + op.ix.values().map(|e| e.l.len() + e.r.len()).sum::<usize>(),
            _ => 0,
        }).sum();
        (rows, waiting, index)
    }

    /// One value of an output row.
    pub fn at(&self, o: usize, col: usize, s: Slot) -> V { self.cols[self.nodes[self.outs[o]].cols[col]].get(s) }
    /// Columns of an output restricted to the given slots.
    pub fn read(&self, o: usize, at: &[Slot]) -> Vec<Column> { self.nodes[self.outs[o]].cols.iter().map(|&c| self.cols[c].gather(at)).collect() }
    pub fn live(&self, o: usize) -> Vec<Slot> { live_slots(&self.spaces[self.nodes[self.outs[o]].space].live) }
    /// Rows of an output that the last cycle removed and added. Valid until the next one.
    pub fn delta(&self, o: usize) -> &Delta { &self.nodes[self.outs[o]].delta }
}
