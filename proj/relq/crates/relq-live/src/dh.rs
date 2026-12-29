//! Receives table changes from the Java bridge (java/relq/Bridge.java) and runs them on the engine.
//!
//! Deephaven's update thread only copies values into a staging area. At the end of its cycle the
//! staged changes are sent, as one unit, to a worker thread that owns the engine. A slow query or
//! an engine failure therefore never blocks or breaks Deephaven's own update cycle.
use crate::{column::*, engine::*, plan::Ty};
use jni_sys::*;
use pyo3::{exceptions::PyRuntimeError, prelude::*, types::PyBytes};
use rustc_hash::FxHashMap;
use std::{
    collections::BTreeMap, panic::{catch_unwind, AssertUnwindSafe},
    sync::{atomic::{AtomicU64, Ordering::*}, mpsc::{channel, Sender}, Arc, Condvar, Mutex}, time::{Duration, Instant},
};

#[derive(Default)]
struct Part { removed: Vec<i64>, shifts: Vec<(i64, i64, i64)>, keys: Vec<i64>, cols: Vec<Vec<i64>> }
#[derive(Default)]
struct Stage { parts: Vec<Part>, syms: Vec<String> }
enum Msg { Commit(Stage, Instant), Fail(String), Stop }

struct Sess { width: Vec<usize>, stage: Mutex<Stage>, tx: Sender<Msg>, sent: AtomicU64, state: Mutex<State>, cv: Condvar, engine: Mutex<Engine>, java_ns: Mutex<Vec<u64>> }
#[derive(Default)]
struct State { done: u64, error: Option<String>, lag_ns: Vec<u64>, run_ns: Vec<u64> }

impl Sess { fn fresh(width: &[usize]) -> Stage { Stage { parts: width.iter().map(|&w| Part { cols: vec![vec![]; w], ..Default::default() }).collect(), syms: vec![] } } }

/// One Deephaven table as an engine source. Row keys can shift, so each row gets a lasting id.
struct Feed { name: String, types: Vec<Ty>, append: bool, ids: BTreeMap<i64, i64>, next: i64 }

fn typed(raw: Vec<i64>, ty: Ty, codes: &[u32]) -> Column {
    let ok: Vec<bool>;
    let data = match ty {
        Ty::F64 => { let v: Vec<f64> = raw.into_iter().map(|x| f64::from_bits(x as u64)).collect(); ok = v.iter().map(|x| !x.is_nan() && *x != -f64::MAX).collect(); Data::F(v) }
        _ => {
            ok = raw.iter().map(|x| *x != i64::MIN).collect();
            match ty { Ty::I64 => Data::I(raw), Ty::Bool => Data::B(raw.into_iter().map(|x| x == 1).collect()), _ => Data::S(raw.into_iter().zip(&ok).map(|(x, o)| if *o { codes[x as usize] } else { 0 }).collect()) }
        }
    };
    Column { data, ok }
}

impl Feed {
    fn change(&mut self, p: Part, codes: &[u32]) -> Result<Option<Change>, String> {
        let mut gone = vec![];
        if !self.append {
            for k in &p.removed { gone.push(self.ids.remove(k).ok_or("removed row was never added")?); }
            // Take every shifted range out before putting any back: ranges may land on each other's old keys.
            let mut moved = vec![];
            for (b, e, d) in p.shifts { let ks: Vec<i64> = self.ids.range(b..=e).map(|(k, _)| *k).collect(); for k in ks { moved.push((k + d, self.ids.remove(&k).unwrap())); } }
            self.ids.extend(moved);
        }
        if gone.is_empty() && p.keys.is_empty() { return Ok(None); }
        let n = p.keys.len();
        let mut cols: Vec<Column> = p.cols.into_iter().zip(&self.types).map(|(c, t)| typed(c, *t, codes)).collect();
        if self.append { return Ok(Some(Change { upserts: Some(cols), deletes: None })); }
        let ids = p.keys.iter().map(|k| *self.ids.entry(*k).or_insert_with(|| { self.next += 1; self.next })).collect();
        cols.push(Column { data: Data::I(ids), ok: vec![true; n] });
        let deletes = (!gone.is_empty()).then(|| vec![Column { ok: vec![true; gone.len()], data: Data::I(gone) }]);
        Ok(Some(Change { upserts: (n > 0).then_some(cols), deletes }))
    }
}

fn work(s: Arc<Sess>, rx: std::sync::mpsc::Receiver<Msg>, mut feeds: Vec<Feed>) {
    let mut codes: Vec<u32> = vec![];
    for m in rx {
        let mut failed = s.state.lock().unwrap().error.is_some();
        let mut step = |stage: Stage| -> Result<(), String> {
            let mut e = s.engine.lock().map_err(|_| "engine lock poisoned")?;
            for x in stage.syms { codes.push(e.syms.id(&x)); }
            let mut ch = FxHashMap::default();
            for (f, p) in feeds.iter_mut().zip(stage.parts) { if let Some(c) = f.change(p, &codes)? { ch.insert(f.name.clone(), c); } }
            if ch.is_empty() { Ok(()) } else { e.cycle(ch, &[]) }
        };
        let (r, at, run) = match m {
            Msg::Stop => return,
            Msg::Fail(e) => (Err(e), None, 0),
            Msg::Commit(..) if failed => (Ok(()), None, 0), // stay drained, keep the first error
            Msg::Commit(stage, at) => {
                let t = Instant::now();
                let r = catch_unwind(AssertUnwindSafe(|| step(stage))).unwrap_or_else(|p| Err(format!("engine panicked: {}", p.downcast_ref::<String>().cloned().or(p.downcast_ref::<&str>().map(|s| s.to_string())).unwrap_or_default())));
                (r, Some(at), t.elapsed().as_nanos() as u64)
            }
        };
        let mut st = s.state.lock().unwrap();
        if let Err(e) = r { failed = true; st.error.get_or_insert(e); }
        if !failed { if let Some(at) = at { st.lag_ns.push(at.elapsed().as_nanos() as u64); st.run_ns.push(run); } }
        st.done += 1;
        s.cv.notify_all();
    }
}

unsafe fn sess<'a>(h: jlong) -> &'a Sess { &*(h as *const Sess) }
unsafe fn text(addr: jlong, len: jint) -> String { String::from_utf8_lossy(std::slice::from_raw_parts(addr as *const u8, len as usize)).into_owned() }

#[no_mangle] pub unsafe extern "system" fn Java_relq_Bridge_address(env: *mut JNIEnv, _: jclass, b: jobject) -> jlong { ((**env).GetDirectBufferAddress.unwrap())(env, b) as jlong }
#[no_mangle] pub unsafe extern "system" fn Java_relq_Bridge_symbol(_: *mut JNIEnv, _: jclass, h: jlong, a: jlong, n: jint) { sess(h).stage.lock().unwrap().syms.push(text(a, n)); }
#[no_mangle] pub unsafe extern "system" fn Java_relq_Bridge_shift(_: *mut JNIEnv, _: jclass, h: jlong, t: jint, b: jlong, e: jlong, d: jlong) { sess(h).stage.lock().unwrap().parts[t as usize].shifts.push((b, e, d)); }
#[no_mangle] pub unsafe extern "system" fn Java_relq_Bridge_rows(env: *mut JNIEnv, _: jclass, h: jlong, t: jint, removed: jboolean, keys: jlong, cols: jlongArray, n: jint) {
    let s = sess(h);
    let mut g = s.stage.lock().unwrap();
    let p = &mut g.parts[t as usize];
    let at = |a: jlong| std::slice::from_raw_parts(a as *const i64, n as usize);
    if removed != 0 { p.removed.extend_from_slice(at(keys)); return; }
    let mut ad = vec![0 as jlong; s.width[t as usize]];
    ((**env).GetLongArrayRegion.unwrap())(env, cols, 0, ad.len() as jsize, ad.as_mut_ptr());
    p.keys.extend_from_slice(at(keys));
    for (c, a) in p.cols.iter_mut().zip(ad) { c.extend_from_slice(at(a)); }
}
#[no_mangle] pub unsafe extern "system" fn Java_relq_Bridge_commit(_: *mut JNIEnv, _: jclass, h: jlong, nanos: jlong) {
    let s = sess(h);
    let stage = std::mem::replace(&mut *s.stage.lock().unwrap(), Sess::fresh(&s.width));
    s.sent.fetch_add(1, SeqCst);
    let _ = s.tx.send(Msg::Commit(stage, Instant::now()));
    s.java_ns.lock().unwrap().push(nanos as u64);
}
#[no_mangle] pub unsafe extern "system" fn Java_relq_Bridge_fail(_: *mut JNIEnv, _: jclass, h: jlong, a: jlong, n: jint) { let s = sess(h); s.sent.fetch_add(1, SeqCst); let _ = s.tx.send(Msg::Fail(text(a, n))); }

#[pyclass]
pub struct DhSession { s: Arc<Sess> }

#[pymethods]
impl DhSession {
    /// `tables`: (source name, append-only) in the order the Java side numbers them.
    #[new]
    fn new(plan: &str, tables: Vec<(String, bool)>) -> PyResult<Self> {
        let e = Engine::new(serde_json::from_str(plan).map_err(crate::err)?).map_err(crate::err)?;
        let feeds = tables.into_iter().map(|(name, append)| {
            let mut types = e.source_types(&name).ok_or_else(|| crate::err(format!("no source {name}")))?.0;
            if !append { types.pop(); } // the hidden row id
            Ok(Feed { name, types, append, ids: BTreeMap::new(), next: 0 })
        }).collect::<PyResult<Vec<_>>>()?;
        let width: Vec<usize> = feeds.iter().map(|f| f.types.len()).collect();
        let (tx, rx) = channel();
        let s = Arc::new(Sess { stage: Mutex::new(Sess::fresh(&width)), width, tx, sent: AtomicU64::new(0), state: Default::default(), cv: Condvar::new(), engine: Mutex::new(e), java_ns: Default::default() });
        let w = s.clone();
        std::thread::Builder::new().name("relq-live".into()).spawn(move || work(w, rx, feeds)).map_err(crate::err)?;
        Ok(DhSession { s })
    }
    /// Address for the Java side. It holds a reference for the life of the process, so a late callback is harmless.
    fn handle(&self) -> i64 { Arc::into_raw(self.s.clone()) as i64 }
    /// Wait until everything Deephaven has committed so far is applied.
    fn wait(&self, py: Python<'_>, timeout_s: f64) -> PyResult<()> {
        py.detach(|| {
            let want = self.s.sent.load(SeqCst);
            let st = self.s.state.lock().unwrap();
            let (st, t) = self.s.cv.wait_timeout_while(st, Duration::from_secs_f64(timeout_s), |s| s.done < want).unwrap();
            if let Some(e) = &st.error { return Err(e.clone()); }
            if t.timed_out() { Err(format!("{} updates still queued", want - st.done)) } else { Ok(()) }
        }).map_err(PyRuntimeError::new_err::<String>)
    }
    fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyBytes>> {
        let b = py.detach(|| { let e = self.s.engine.lock().map_err(|_| "engine failed".to_string())?; crate::encode(&e, 0, &e.live(0), None) }).map_err(PyRuntimeError::new_err::<String>)?;
        Ok(PyBytes::new(py, &b))
    }
    /// Per-cycle nanoseconds since the last call: (inside Deephaven's cycle, commit to applied, engine only).
    fn timings(&self) -> (Vec<u64>, Vec<u64>, Vec<u64>) { let mut s = self.s.state.lock().unwrap(); (std::mem::take(&mut *self.s.java_ns.lock().unwrap()), std::mem::take(&mut s.lag_ns), std::mem::take(&mut s.run_ns)) }
    fn queued(&self) -> u64 { self.s.sent.load(SeqCst) - self.s.state.lock().unwrap().done }
    fn close(&self) { let _ = self.s.tx.send(Msg::Stop); }
    /// Testing aid: make the engine fail, or hold it busy.
    fn _sabotage(&self, py: Python<'_>, hold_ms: u64) { py.detach(|| if hold_ms > 0 { let g = self.s.engine.lock().unwrap(); std::thread::sleep(Duration::from_millis(hold_ms)); drop(g) } else { let _ = self.s.tx.send(Msg::Commit(Stage { parts: vec![Part { keys: vec![1], cols: vec![vec![1 << 40]], ..Default::default() }], syms: vec![] }, Instant::now())); self.s.sent.fetch_add(1, SeqCst); }) }
}
