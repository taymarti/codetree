#[path="../../wl.rs"] mod wl;
use {wl::*, std::cell::RefCell, dbsp::{Runtime, utils::{Tup2, Tup3, Tup4}, typed_batch::IndexedZSetReader, operator::time_series::{RelRange, RelOffset}}};
type V = Tup3<i64, i64, i64>; // ts, val, id
fn main() {
    let q = std::env::args().nth(1).unwrap(); let q2 = q.clone();
    let sum = RefCell::new(Sum::default());
    let v = |r: &Row| Tup3(r.ts, r.val, r.id);
    if q == "roll" {
        let (mut c, (h, out)) = Runtime::init_circuit(1, |c| {
            let (t, h) = c.add_input_indexed_zset::<u64, Tup2<u32, i64>>();
            let o = t.partitioned_rolling_aggregate_linear(|Tup2(s, x)| (*s, *x), |x: &i64| *x, |a: i64| a, RelRange::new(RelOffset::Before(WIN as u64), RelOffset::Before(0)));
            Ok((h, o.accumulate_output()))
        }).unwrap();
        drive("dbsp", |ev| { for e in ev { if let Ev::Trade(r) = e { h.push(r.ts as u64, (Tup2(r.sym, r.val), 1)); } } c.transaction().unwrap();
            let mut s = sum.borrow_mut(); for (k, Tup2(ts, x), w) in out.concat().consolidate().iter() { s.put(&[k as i64, ts as i64, x.unwrap()], w); } }, || { let s = sum.borrow(); (s.s, s.n) });
        return;
    }
    macro_rules! circ { () => { move |c: &mut dbsp::RootCircuit| {
        let (t, ht) = c.add_input_indexed_zset::<u32, V>();
        let (qs, hq) = c.add_input_indexed_zset::<u32, V>();
        let (r, hr) = c.add_input_indexed_zset::<u32, i64>();
        let o = match q2.as_str() {
            "agg" => t.aggregate_linear(|Tup3(_, x, _)| Tup2(*x, 1i64)).join(&r, |k, Tup2(x, n), s| Tup4(*k as i64, *s, *x, *n)),
            "del" => t.join(&r, |k, Tup3(_, x, id), s| Tup4(*id, *k as i64, *x, *s)),
            _ => t.asof_join(&qs, |k, Tup3(_, _, id), m| Tup4(*id, *k as i64, m.map_or(-1, |m| m.1), 0), |v| v.0, |v| v.0),
        };
        Ok((ht, hq, hr, o.accumulate_output()))
    } } }
    enum C { M(dbsp::DBSPHandle), S(dbsp::CircuitHandle) }
    impl C { fn tx(&mut self) { match self { C::M(c) => { c.transaction().unwrap(); } C::S(c) => { c.transaction().unwrap(); } } } }
    let st = std::env::var("ST").is_ok();
    let (mut c, (ht, hq, hr, out)) = if st { let (c, h) = dbsp::RootCircuit::build(circ!()).unwrap(); (C::S(c), h) } else { let (c, h) = Runtime::init_circuit(1, circ!()).unwrap(); (C::M(c), h) };
    for s in 0..K { hr.push(s, (sector(s), 1)); } c.tx();
    let nf = if q == "asof" { 3 } else { 4 };
    let mut l: Vec<f64> = (0..3000).map(|_| { let t = std::time::Instant::now(); c.tx(); t.elapsed().as_secs_f64() * 1e6 }).collect(); l.sort_by(|a, b| a.total_cmp(b));
    println!("idle cycle us p50 {:.1}", l[1500]);
    drive(if st { "dbsp-st" } else { "dbsp" }, |ev| {
        for e in ev { match e { Ev::Trade(r) => ht.push(r.sym, (v(r), 1)), Ev::Quote(r) => hq.push(r.sym, (v(r), 1)), Ev::Swap(a, b) => { ht.push(a.sym, (v(a), -1)); ht.push(b.sym, (v(b), 1)) } } }
        c.tx();
        let mut s = sum.borrow_mut();
        for (Tup4(a, b, c, d), _, w) in out.concat().consolidate().iter() { s.put(&[a, b, c, d][..nf], w); }
    }, || { let s = sum.borrow(); (s.s, s.n) });
}
