//! Rows sorted by when they stop waiting.
use crate::column::*;
use std::collections::BTreeSet;

/// Every wait is (clock, column, k), and over once that clock is past column + k. A row queues for its
/// first wait that is not over, then for the next. The queue it is in follows from the clocks last seen.
pub struct Waiter { waits: Vec<(usize, usize, i64)>, queues: Vec<BTreeSet<(i64, Slot)>>, seen: Vec<i64> }

impl Waiter {
    pub fn new(waits: Vec<(usize, usize, i64)>, clocks: &[i64]) -> Self {
        Waiter { queues: waits.iter().map(|_| BTreeSet::new()).collect(), waits, seen: clocks.to_vec() }
    }
    /// The queue for a row, from wait `i` on. None: it need not wait.
    fn place(&self, cols: &[Column], s: Slot, i: usize) -> Option<(usize, i64)> {
        self.waits.iter().enumerate().skip(i).find_map(|(j, &(clock, c, k))| match cols[c].get(s) {
            V::I(t) if t.saturating_add(k) >= self.seen[clock] => Some((j, t.saturating_add(k))),
            _ => None,
        })
    }
    /// Returns true if the row need not wait.
    pub fn insert(&mut self, cols: &[Column], s: Slot) -> bool {
        match self.place(cols, s, 0) { Some((j, t)) => { self.queues[j].insert((t, s)); false } None => true }
    }
    /// Take out a row. Returns false if it was not waiting.
    pub fn remove(&mut self, cols: &[Column], s: Slot) -> bool {
        self.place(cols, s, 0).is_some_and(|(j, t)| self.queues[j].remove(&(t, s)))
    }
    /// Move the clocks. Returns the rows whose last wait is over.
    pub fn advance(&mut self, cols: &[Column], clocks: &[i64]) -> Vec<Slot> {
        let mut out = vec![];
        if self.waits.iter().all(|w| self.seen[w.0] == clocks[w.0]) { return out; }
        self.seen.copy_from_slice(clocks);
        for i in 0..self.queues.len() {
            let now = self.seen[self.waits[i].0];
            while let Some(&(t, s)) = self.queues[i].first() {
                if t >= now { break; }
                self.queues[i].pop_first();
                match self.place(cols, s, i + 1) { Some((j, t)) => { self.queues[j].insert((t, s)); } None => out.push(s) }
            }
        }
        out
    }
    pub fn len(&self) -> usize { self.queues.iter().map(|q| q.len()).sum() }
}
