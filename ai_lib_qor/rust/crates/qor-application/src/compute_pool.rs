//! Shared process-wide bounded compute pool (up to 32 workers + memory-weight permits).
//!
//! Prevents concurrent Web Jobs / CLI runs from oversubscribing CPU cores or OOMing on
//! multi-hundred-MB `.lib` files while preserving deterministic output order.

use std::path::Path;
use std::sync::{Condvar, Mutex};
use std::sync::atomic::{AtomicUsize, Ordering};

use once_cell::sync::Lazy;

pub const MAX_COMPUTE_WORKERS: usize = 32;
const DEFAULT_MEM_PERMITS: usize = 32;

/// Default worker count for check/parse compute tasks:
/// respects `AI_LIB_COMPUTE_WORKERS` (clamped `1..=32`) or auto-detects CPU parallelism up to 32.
pub fn default_compute_workers() -> usize {
    if let Ok(raw) = std::env::var("AI_LIB_COMPUTE_WORKERS") {
        if let Ok(v) = raw.trim().parse::<usize>() {
            return v.clamp(1, MAX_COMPUTE_WORKERS);
        }
    }
    std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(4)
        .clamp(1, MAX_COMPUTE_WORKERS)
}

/// Resolve actual worker count for a batch of `item_count` items.
/// `requested == 0` uses `default_compute_workers()`; explicit values are clamped to `1..=32`.
pub fn resolve_worker_count(requested: usize, item_count: usize) -> usize {
    let base = if requested == 0 {
        default_compute_workers()
    } else {
        requested.clamp(1, MAX_COMPUTE_WORKERS)
    };
    base.min(item_count.max(1))
}

/// Memory-weight heuristic based on raw file size so huge Liberty files consume more
/// concurrent permits without starving or deadlocking.
pub fn file_mem_weight(file_size_bytes: u64) -> usize {
    const MIB: u64 = 1024 * 1024;
    if file_size_bytes >= 128 * MIB {
        8
    } else if file_size_bytes >= 64 * MIB {
        4
    } else if file_size_bytes >= 16 * MIB {
        2
    } else {
        1
    }
}

/// Estimate memory-weight permits from a path's metadata (defaults to `1` on metadata miss).
pub fn path_mem_weight(path: &Path) -> usize {
    std::fs::metadata(path)
        .map(|m| file_mem_weight(m.len()))
        .unwrap_or(1)
}

struct BudgetState {
    cpu_used: usize,
    mem_used: usize,
}

/// Process-wide bounded CPU + memory-weight semaphore shared across all concurrent jobs.
pub struct ComputeBudget {
    cpu_cap: usize,
    mem_cap: usize,
    state: Mutex<BudgetState>,
    cvar: Condvar,
}

pub struct ComputePermit<'a> {
    budget: &'a ComputeBudget,
    mem_weight: usize,
}

impl Drop for ComputePermit<'_> {
    fn drop(&mut self) {
        let mut st = self.budget.state.lock().unwrap_or_else(|e| e.into_inner());
        st.cpu_used = st.cpu_used.saturating_sub(1);
        st.mem_used = st.mem_used.saturating_sub(self.mem_weight);
        self.budget.cvar.notify_all();
    }
}

impl ComputeBudget {
    pub fn new(cpu_cap: usize, mem_cap: usize) -> Self {
        Self {
            cpu_cap: cpu_cap.clamp(1, MAX_COMPUTE_WORKERS),
            mem_cap: mem_cap.max(8),
            state: Mutex::new(BudgetState {
                cpu_used: 0,
                mem_used: 0,
            }),
            cvar: Condvar::new(),
        }
    }

    pub fn acquire(&self, requested_mem_weight: usize) -> ComputePermit<'_> {
        // Clamp requested weight to `mem_cap` so a single giant file can never deadlock.
        let mem_weight = requested_mem_weight.clamp(1, self.mem_cap);
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        while st.cpu_used >= self.cpu_cap || st.mem_used + mem_weight > self.mem_cap {
            st = self.cvar.wait(st).unwrap_or_else(|e| e.into_inner());
        }
        st.cpu_used += 1;
        st.mem_used += mem_weight;
        ComputePermit {
            budget: self,
            mem_weight,
        }
    }
}

static GLOBAL_COMPUTE_BUDGET: Lazy<ComputeBudget> = Lazy::new(|| {
    let cpu_cap = std::env::var("AI_LIB_COMPUTE_BUDGET_CPUS")
        .ok()
        .and_then(|s| s.trim().parse::<usize>().ok())
        .unwrap_or(MAX_COMPUTE_WORKERS)
        .clamp(1, MAX_COMPUTE_WORKERS);
    let mem_cap = std::env::var("AI_LIB_COMPUTE_MEM_PERMITS")
        .ok()
        .and_then(|s| s.trim().parse::<usize>().ok())
        .unwrap_or(DEFAULT_MEM_PERMITS)
        .max(8);
    ComputeBudget::new(cpu_cap, mem_cap)
});

/// Run `f` across `items` using up to `resolve_worker_count(requested_workers, items.len())`
/// worker threads governed by the process-wide `GLOBAL_COMPUTE_BUDGET`.
///
/// Guarantees 100% deterministic output order matching `items` regardless of thread scheduling.
pub fn run_parallel_bounded<T, R, W, F>(
    items: &[T],
    requested_workers: usize,
    weight_fn: W,
    f: F,
) -> (Vec<R>, usize)
where
    T: Sync,
    R: Send,
    W: Fn(&T) -> usize + Sync,
    F: Fn(&T) -> R + Sync,
{
    if items.is_empty() {
        return (Vec::new(), 1);
    }
    let workers = resolve_worker_count(requested_workers, items.len());
    if workers == 1 || items.len() == 1 {
        let out = items
            .iter()
            .map(|item| {
                let _permit = GLOBAL_COMPUTE_BUDGET.acquire(weight_fn(item));
                f(item)
            })
            .collect();
        return (out, 1);
    }

    let next_idx = AtomicUsize::new(0);
    let slots: Vec<Mutex<Option<R>>> = (0..items.len()).map(|_| Mutex::new(None)).collect();

    std::thread::scope(|s| {
        for _ in 0..workers {
            s.spawn(|| loop {
                let idx = next_idx.fetch_add(1, Ordering::Relaxed);
                if idx >= items.len() {
                    break;
                }
                let item = &items[idx];
                let _permit = GLOBAL_COMPUTE_BUDGET.acquire(weight_fn(item));
                let res = f(item);
                *slots[idx].lock().unwrap_or_else(|e| e.into_inner()) = Some(res);
            });
        }
    });

    let out = slots
        .into_iter()
        .map(|slot| {
            slot.into_inner()
                .unwrap_or_else(|e| e.into_inner())
                .expect("every parallel work item must populate its output slot")
        })
        .collect();
    (out, workers)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parallel_bounded_preserves_deterministic_order_and_respects_32_cap() {
        let items: Vec<usize> = (0..66).collect();
        let (out, used) = run_parallel_bounded(&items, 64, |&x| if x % 17 == 0 { 4 } else { 1 }, |&x| x * 3 + 1);
        assert_eq!(used, MAX_COMPUTE_WORKERS);
        let expected: Vec<usize> = items.iter().map(|&x| x * 3 + 1).collect();
        assert_eq!(out, expected);
    }

    #[test]
    fn huge_mem_weight_never_deadlocks_budget() {
        let budget = ComputeBudget::new(2, 8);
        let p = budget.acquire(999);
        drop(p);
        let _p2 = budget.acquire(8);
    }
}
