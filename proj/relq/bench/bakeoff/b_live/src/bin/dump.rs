#[path="../../../wl.rs"] mod wl; use wl::*; use std::io::Write;
fn main() { let w = make(); let mut o = std::io::BufWriter::new(std::fs::File::create(concat!(env!("CARGO_MANIFEST_DIR"), "/../wl.bin")).unwrap());
 let mut p = |k: i64, r: &Row| for x in [k, r.sym as i64, r.ts, r.val, r.id] { o.write_all(&x.to_le_bytes()).unwrap(); };
 for r in &w.load_quotes { p(0, r) } for r in &w.load_trades { p(1, r) } p(9, &Row { sym: 0, ts: 0, val: 0, id: 0 });
 for e in w.single.iter().chain(w.batch.iter().flatten()) { match e { Ev::Quote(r) => p(0, r), Ev::Trade(r) => p(1, r), _ => panic!() } }
 let t = truth(&w); println!("{} {}", t.0, t.1); }
