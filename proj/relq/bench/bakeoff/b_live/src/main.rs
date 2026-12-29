#[path="../../../../crates/relq-live/src/column.rs"] mod column;
#[path="../../../../crates/relq-live/src/engine.rs"] mod engine;
#[path="../../../../crates/relq-live/src/plan.rs"] mod plan;
#[path="../../../../crates/relq-live/src/wait.rs"] mod wait;
#[path="../../wl.rs"] mod wl;
use {column::*, engine::*, wl::*, std::cell::RefCell};
fn cols(r: &[Row]) -> Vec<Column> { let c = |f: fn(&Row) -> i64| Column { data: Data::I(r.iter().map(f).collect()), ok: vec![true; r.len()] }; vec![c(|r| r.sym as i64), c(|r| r.ts), c(|r| r.val), c(|r| r.id)] }
fn main() {
    let q = std::env::args().nth(1).unwrap();
    let mut e = Engine::new(serde_json::from_str(&std::fs::read_to_string(format!(concat!(env!("CARGO_MANIFEST_DIR"), "/../{}.json"), q)).unwrap()).unwrap()).unwrap();
    if q != "asof" { let s: Vec<i64> = (0..K as i64).collect(); let c = |v: Vec<i64>| Column { ok: vec![true; v.len()], data: Data::I(v) };
        e.cycle([("r".to_string(), Change { upserts: Some(vec![c(s.clone()), c(s.iter().map(|&x| sector(x as u32)).collect())]), deletes: None })].into_iter().collect(), &[]).unwrap(); }
    let sum = RefCell::new(Sum::default());
    drive("ours", |ev| {
        let (mut t, mut qs, mut d) = (vec![], vec![], vec![]);
        for e in ev { match e { Ev::Trade(r) => t.push(*r), Ev::Quote(r) => qs.push(*r), Ev::Swap(a, b) => { if ev.len() > 1 && t.len() > 0 && a.id >= t[0].id { let i = t.iter().position(|x| x.id == a.id).unwrap(); t.remove(i); } else { d.push(a.id); } t.push(*b) } } }
        let mut m = rustc_hash::FxHashMap::default();
        if !t.is_empty() { m.insert("t".to_string(), Change { upserts: Some(cols(&t)), deletes: (!d.is_empty()).then(|| vec![Column { ok: vec![true; d.len()], data: Data::I(d) }]) }); }
        if !qs.is_empty() { m.insert("q".to_string(), Change { upserts: Some(cols(&qs)), deletes: None }); }
        e.cycle(m, &[]).unwrap();
        let mut s = sum.borrow_mut();
        for (sl, w) in [(&e.delta(0).removed, -1), (&e.delta(0).added, 1)] { let c = e.read(0, sl); for i in 0..sl.len() {
            let mut f = [0i64; 8]; for (j, c) in c.iter().enumerate() { let Data::I(v) = &c.data else { panic!() }; f[j] = v[i]; } s.put(&f[..c.len()], w); } }
    }, || { let s = sum.borrow(); (s.s, s.n) });
}
