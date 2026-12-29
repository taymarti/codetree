// Shared workload: same rows, same events, same checksum for every engine.
#![allow(dead_code)]
use std::collections::HashSet;
#[derive(Clone, Copy, Debug)]
pub struct Row { pub sym: u32, pub ts: i64, pub val: i64, pub id: i64 }
#[derive(Clone, Copy, Debug)]
pub enum Ev { Quote(Row), Trade(Row), Swap(Row, Row) } // Swap: delete first, insert second
pub const K: u32 = 200;
pub const WIN: i64 = 4000;
fn mix(mut x: u64) -> u64 { x ^= x >> 33; x = x.wrapping_mul(0xff51afd7ed558ccd); x ^= x >> 33; x = x.wrapping_mul(0xc4ceb9fe1a85ec53); x ^ (x >> 33) }
pub fn h(f: &[i64]) -> u64 { f.iter().fold(7u64, |a, &x| mix(a.wrapping_mul(31).wrapping_add(x as u64).wrapping_add(0x9e3779b97f4a7c15))) }
pub fn sector(sym: u32) -> i64 { (sym % 11) as i64 }
pub struct Wl { pub q: String, pub load_quotes: Vec<Row>, pub load_trades: Vec<Row>, pub single: Vec<Ev>, pub batch: Vec<Vec<Ev>> }
pub fn make() -> Wl {
    let a: Vec<String> = std::env::args().collect();
    let (q, n, skew) = (a[1].clone(), a[2].parse::<i64>().unwrap(), a[3] == "skew");
    let mut used = HashSet::new();
    let mut gen = |i: i64, live: bool| -> (bool, Row) {
        let r = mix(i as u64 + 1);
        let sym = if skew && r & 1 == 0 { 0 } else { ((r >> 8) % K as u64) as u32 };
        let late = live && (r >> 40) % 100 == 0;
        let mut ts = if late { 2 * (i - 1 - ((r >> 48) % 900) as i64) + 1 } else { 2 * i };
        while late && !used.insert(ts) { ts -= 2; }
        (i % 5 == 0, Row { sym, ts, val: (r >> 20) as i64 % 1000, id: i })
    };
    let (mut lq, mut lt) = (vec![], vec![]);
    for i in 0..n { let (t, r) = gen(i, false); if t { lt.push(r) } else { lq.push(r) } }
    let mut alive = lt.clone();
    let quotes = q == "asof";
    let mut next = n;
    let mut ev = |c: usize| -> Vec<Ev> { let mut v = vec![]; while v.len() < c {
        let (t, r) = gen(next, true); next += 1;
        if q == "del" { let j = mix(next as u64 ^ 77) as usize % alive.len(); v.push(Ev::Swap(alive[j], r)); alive[j] = r; }
        else if quotes { v.push(if t { Ev::Trade(r) } else { Ev::Quote(r) }) } else { v.push(Ev::Trade(r)) }
    } v };
    let soak: usize = std::env::var("SOAK").map_or(0, |x| x.parse().unwrap()); let single = ev(if soak > 0 { soak } else { 20000 });
    let batch = (0..200).map(|_| ev(1000)).collect();
    if !quotes { lq.clear(); }
    Wl { q: q.clone(), load_quotes: lq, load_trades: lt, single, batch }
}
/// Independent brute-force answer over the final state.
pub fn truth(w: &Wl) -> (u64, i64) {
    use std::collections::{BTreeMap, HashMap};
    let mut tr: HashMap<i64, Row> = w.load_trades.iter().map(|r| (r.id, *r)).collect();
    let mut qs: HashMap<u32, BTreeMap<i64, i64>> = HashMap::new();
    for r in &w.load_quotes { qs.entry(r.sym).or_default().insert(r.ts, r.val); }
    for e in w.single.iter().chain(w.batch.iter().flatten()) { match e {
        Ev::Quote(r) => { qs.entry(r.sym).or_default().insert(r.ts, r.val); }
        Ev::Trade(r) => { tr.insert(r.id, *r); }
        Ev::Swap(a, b) => { tr.remove(&a.id); tr.insert(b.id, *b); } } }
    let (mut s, mut n) = (0u64, 0i64);
    let mut put = |f: &[i64]| { s = s.wrapping_add(h(f)); n += 1; };
    match w.q.as_str() {
        "agg" => { let mut g: BTreeMap<u32, (i64, i64)> = BTreeMap::new(); for r in tr.values() { let e = g.entry(r.sym).or_default(); e.0 += r.val; e.1 += 1; }
            for (k, (v, c)) in g { put(&[k as i64, sector(k), v, c]); } }
        "del" => for r in tr.values() { put(&[r.id, r.sym as i64, r.val, sector(r.sym)]) },
        "asof" => for r in tr.values() { put(&[r.id, r.sym as i64, qs.get(&r.sym).and_then(|m| m.range(..=r.ts).next_back()).map_or(-1, |x| *x.1)]) },
        _ => { let mut g: HashMap<u32, Vec<Row>> = HashMap::new(); for r in tr.values() { g.entry(r.sym).or_default().push(*r); }
            for (k, mut v) in g { v.sort_by_key(|r| r.ts); let (mut lo, mut sum) = (0, 0); for i in 0..v.len() { sum += v[i].val; while v[lo].ts < v[i].ts - WIN { sum -= v[lo].val; lo += 1; } put(&[k as i64, v[i].ts, sum]); } } }
    }
    (s, n)
}
pub fn rss(k: &str) -> f64 { std::fs::read_to_string("/proc/self/status").unwrap().lines().find(|l| l.starts_with(k)).unwrap().split_whitespace().nth(1).unwrap().parse::<f64>().unwrap() / 1024. }
#[derive(Default)]
pub struct Sum { pub s: u64, pub n: i64 }
impl Sum { #[inline] pub fn put(&mut self, f: &[i64], w: i64) { self.s = self.s.wrapping_add(h(f).wrapping_mul(w as u64)); self.n += w; } }
pub fn drive(name: &str, mut step: impl FnMut(&[Ev]), out: impl Fn() -> (u64, i64)) {
    use std::time::Instant;
    let mut w = make(); let want = truth(&w); let base = rss("VmRSS");
    let load: Vec<Ev> = std::mem::take(&mut w.load_quotes).into_iter().map(Ev::Quote).chain(std::mem::take(&mut w.load_trades).into_iter().map(Ev::Trade)).collect();
    let t = Instant::now(); for c in load.chunks(100_000) { step(c); } let load_s = t.elapsed().as_secs_f64(); let nl = load.len(); drop(load);
    let mem = rss("VmRSS") - base;
    let budget = Instant::now();
    let mut l: Vec<f64> = vec![]; let mut cut = false;
    let soak = std::env::var("SOAK").is_ok(); let q4 = w.single.len() / 4;
    for (i, e) in w.single.iter().enumerate() { if soak && i % q4 == 0 { println!("SOAK {name} after {i}: rss {:.0}MB", rss("VmRSS")); } let t = Instant::now(); step(std::slice::from_ref(e)); l.push(t.elapsed().as_secs_f64() * 1e6); if !soak && budget.elapsed().as_secs() > 60 { cut = true; break } }
    let mut thr = f64::NAN;
    if !cut { let t = Instant::now(); for b in &w.batch { step(b); } thr = 200_000. / t.elapsed().as_secs_f64(); }
    l.sort_by(|a, b| a.total_cmp(b)); let p = |q: f64| l[((l.len() - 1) as f64 * q) as usize];
    let got = out();
    println!("RES {:8} {:5} {:4} load {:7.0}/s mem {:5.0}MB single us p50 {:8.1} p99 {:8.1} max {:9.1} batch1k {:8.0}/s {}", name, w.q, std::env::args().nth(3).unwrap(), nl as f64 / load_s, mem, p(0.5), p(0.99), p(1.0), thr,
        if cut { format!("CUT after {} events", l.len()) } else if got == want { "OK".into() } else { format!("WRONG got {got:?} want {want:?}") });
}
