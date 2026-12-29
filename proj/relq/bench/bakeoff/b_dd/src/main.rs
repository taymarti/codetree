#[path="../../wl.rs"] mod wl;
use {wl::*, std::{cell::RefCell, rc::Rc}, differential_dataflow::input::InputSession, timely::dataflow::operators::probe::Handle};
fn main() {
    timely::execute_directly(|worker| {
        let q = std::env::args().nth(1).unwrap();
        let sum = Rc::new(RefCell::new(Sum::default())); let s2 = sum.clone();
        let mut t: InputSession<u64, (u32, (i64, i64, i64)), isize> = InputSession::new();
        let mut qs: InputSession<u64, (u32, (i64, i64, i64)), isize> = InputSession::new();
        let mut r: InputSession<u64, (u32, i64), isize> = InputSession::new();
        let probe = Handle::new();
        worker.dataflow::<u64, _, _>(|scope| {
            let (t, qs, r) = (t.to_collection(scope), qs.to_collection(scope), r.to_collection(scope));
            let o = match q.as_str() {
                // value carried in the difference type, the idiomatic fast path for sums
                "agg" => { use differential_dataflow::operators::count::CountTotal;
                    t.explode(|(k, (_, x, _))| Some((k, (x as isize, 1isize)))).count_total().join_map(r, |k, (x, n), s| vec![*k as i64, *s, *x as i64, *n as i64]) }
                "del" => t.join_map(r, |k, (_, x, id), s| vec![*id, *k as i64, *x, *s]),
                // no native operator: rebuild the whole key on each change
                "asof" => t.map(|(k, (ts, _, id))| (k, (ts, 1i64, id, 0i64))).concat(qs.map(|(k, (ts, x, _))| (k, (ts, 0, 0, x)))).reduce(|_, i, o| { let mut m = -1; for ((_, is_t, id, x), _) in i { if *is_t == 1 { o.push(((*id, m), 1isize)) } else { m = *x } } o.sort(); }).map(|(k, (id, m))| vec![id, k as i64, m]),
                _ => t.reduce(|_, i, o| { let (mut lo, mut s) = (0, 0); for j in 0..i.len() { s += i[j].0.1; while i[lo].0.0 < i[j].0.0 - WIN { s -= i[lo].0.1; lo += 1; } o.push(((i[j].0.0, s), 1isize)); } }).map(|(k, (ts, s))| vec![k as i64, ts, s]),
            };
            o.inspect(move |(f, _, w)| s2.borrow_mut().put(f, *w as i64)).probe_with(&probe);
        });
        let mut now = 0u64;
        for s in 0..K { r.update((s, sector(s)), 1); }
        drive("diffflow", |ev| {
            for e in ev { match e { Ev::Trade(x) => t.update((x.sym, (x.ts, x.val, x.id)), 1), Ev::Quote(x) => qs.update((x.sym, (x.ts, x.val, x.id)), 1),
                Ev::Swap(a, b) => { t.update((a.sym, (a.ts, a.val, a.id)), -1); t.update((b.sym, (b.ts, b.val, b.id)), 1) } } }
            now += 1; t.advance_to(now); t.flush(); qs.advance_to(now); qs.flush(); r.advance_to(now); r.flush();
            while probe.less_than(&now) { worker.step(); }
        }, || { let s = sum.borrow(); (s.s, s.n) });
    });
}
