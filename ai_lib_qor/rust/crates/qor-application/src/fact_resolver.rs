//! Content-addressed FactResolver:
//! Hash-First single read -> Process-wide bounded LRU (`Arc<Value>`) -> Per-key Singleflight ->
//! Full-256-bit validated persistent disk pool -> Single-read `parse_file_bytes_payload`.
//!
//! Eliminates:
//! 1. Parse-before-cache-check overhead on warm/hot runs (`physical_parses == 0` on cache hit)
//! 2. Duplicate disk reads / TOCTOU between hashing and parsing
//! 3. Concurrent duplicate parses of the same file across parallel threads or Web Jobs
//! 4. Blind trust of 16-hex filenames (verifies full 64-hex `raw_sha256` & `parser_signature`
//!    and transparently falls back to re-parsing on corrupt or mismatched disk pool files).

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex};

use once_cell::sync::Lazy;
use qor_checks::{FileKey, TargetMember};
use qor_facts::{
    ParseProfile, parse_file_bytes_payload, parser_signature_for_profile, read_raw_with_sha256,
};
use serde_json::{Value, json};

use crate::error::{AppError, Result};
use crate::facts_pool::{
    pool_rel_path, project_interface_summary, read_pool, stage_pool_blob_with_replace,
};

const PROCESS_LRU_MAX_ENTRIES: usize = 2048;
const PROCESS_LRU_MAX_BYTES: usize = 256 * 1024 * 1024; // 256 MiB estimated cap

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct FactCacheKey {
    pub view: String,
    pub raw_sha256: String,
    pub parser_sig: String,
}

#[derive(Clone, Debug)]
struct CachedFact {
    slim_fact: Arc<Value>,
    parse_status: String,
    approx_bytes: usize,
    last_access: u64,
}

struct ProcessFactLru {
    entries: HashMap<FactCacheKey, CachedFact>,
    total_bytes: usize,
}

impl ProcessFactLru {
    fn new() -> Self {
        Self {
            entries: HashMap::new(),
            total_bytes: 0,
        }
    }

    fn get(&mut self, key: &FactCacheKey, tick: u64) -> Option<(Arc<Value>, String)> {
        let entry = self.entries.get_mut(key)?;
        entry.last_access = tick;
        Some((Arc::clone(&entry.slim_fact), entry.parse_status.clone()))
    }

    fn insert(
        &mut self,
        key: FactCacheKey,
        slim_fact: Arc<Value>,
        parse_status: String,
        approx_bytes: usize,
        tick: u64,
    ) {
        if let Some(old) = self.entries.remove(&key) {
            self.total_bytes = self.total_bytes.saturating_sub(old.approx_bytes);
        }
        while (self.entries.len() >= PROCESS_LRU_MAX_ENTRIES
            || self.total_bytes + approx_bytes > PROCESS_LRU_MAX_BYTES)
            && !self.entries.is_empty()
        {
            if let Some(oldest_key) = self
                .entries
                .iter()
                .min_by_key(|(_, v)| v.last_access)
                .map(|(k, _)| k.clone())
            {
                if let Some(removed) = self.entries.remove(&oldest_key) {
                    self.total_bytes = self.total_bytes.saturating_sub(removed.approx_bytes);
                }
            } else {
                break;
            }
        }
        self.total_bytes += approx_bytes;
        self.entries.insert(
            key,
            CachedFact {
                slim_fact,
                parse_status,
                approx_bytes,
                last_access: tick,
            },
        );
    }

    fn clear(&mut self) {
        self.entries.clear();
        self.total_bytes = 0;
    }
}

static ACCESS_TICK: AtomicU64 = AtomicU64::new(1);
static PROCESS_FACT_LRU: Lazy<Mutex<ProcessFactLru>> =
    Lazy::new(|| Mutex::new(ProcessFactLru::new()));

#[derive(Clone)]
enum FlightOutcome {
    Ok {
        slim_fact: Arc<Value>,
        parse_status: String,
    },
    Err(String),
}

struct FlightSlot {
    outcome: Mutex<Option<FlightOutcome>>,
    cvar: Condvar,
}

static IN_FLIGHT: Lazy<Mutex<HashMap<FactCacheKey, Arc<FlightSlot>>>> =
    Lazy::new(|| Mutex::new(HashMap::new()));

/// Clear the process-wide in-memory fact LRU cache (used by tests and cold/warm/hot benchmarks).
pub fn clear_process_fact_cache() {
    PROCESS_FACT_LRU
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .clear();
}

/// Ephemeral per-run cache and parsing telemetry (NEVER written into strict v1 archived reports).
#[derive(Default, Debug)]
pub struct FactResolveStats {
    pub hash_reads: AtomicUsize,
    pub memory_hits: AtomicUsize,
    pub persistent_hits: AtomicUsize,
    pub misses: AtomicUsize,
    pub singleflight_joins: AtomicUsize,
    pub physical_parses: AtomicUsize,
    pub corrupt_fallbacks: AtomicUsize,
    pub pool_blobs_staged: AtomicUsize,
}

impl FactResolveStats {
    pub fn to_json(&self) -> Value {
        json!({
            "hash_reads": self.hash_reads.load(Ordering::Relaxed),
            "memory_hits": self.memory_hits.load(Ordering::Relaxed),
            "persistent_hits": self.persistent_hits.load(Ordering::Relaxed),
            "misses": self.misses.load(Ordering::Relaxed),
            "singleflight_joins": self.singleflight_joins.load(Ordering::Relaxed),
            "physical_parses": self.physical_parses.load(Ordering::Relaxed),
            "corrupt_fallbacks": self.corrupt_fallbacks.load(Ordering::Relaxed),
            "pool_blobs_staged": self.pool_blobs_staged.load(Ordering::Relaxed),
        })
    }
}

#[derive(Clone, Debug)]
pub struct ResolvedFact {
    pub key: FileKey,
    pub pool_rel: String,
    pub final_path: Option<PathBuf>,
    pub staged_path: Option<PathBuf>,
    pub replace_existing: bool,
    pub slim_fact: Arc<Value>,
    pub raw_sha256: String,
    pub parse_status: String,
}

fn estimate_fact_bytes(val: &Value) -> usize {
    match val {
        Value::Null | Value::Bool(_) | Value::Number(_) => 16,
        Value::String(s) => 24 + s.len(),
        Value::Array(arr) => 24 + arr.iter().map(estimate_fact_bytes).sum::<usize>(),
        Value::Object(map) => {
            32 + map
                .iter()
                .map(|(k, v)| 24 + k.len() + estimate_fact_bytes(v))
                .sum::<usize>()
        }
    }
}

fn validate_pool_payload(
    payload: &Value,
    expected_view: &str,
    expected_sha256: &str,
    expected_sig: &str,
) -> bool {
    let Some(obj) = payload.as_object() else {
        return false;
    };
    if obj
        .get("view")
        .and_then(Value::as_str)
        .map(|v| !v.eq_ignore_ascii_case(expected_view))
        .unwrap_or(true)
    {
        return false;
    }
    if !obj.get("objects").map(Value::is_object).unwrap_or(false) {
        return false;
    }
    if let Some(meta) = obj.get("_cache_meta").and_then(Value::as_object) {
        if meta.get("raw_sha256").and_then(Value::as_str) != Some(expected_sha256) {
            return false;
        }
        if meta.get("parser_signature").and_then(Value::as_str) != Some(expected_sig) {
            return false;
        }
    }
    true
}

fn attach_cache_meta(facts: &Value, raw_sha256: &str, parser_sig: &str) -> Value {
    let mut out = facts.clone();
    if let Some(obj) = out.as_object_mut() {
        obj.insert(
            "_cache_meta".into(),
            json!({
                "raw_sha256": raw_sha256,
                "parser_signature": parser_sig,
            }),
        );
    }
    out
}

/// Drop guard guaranteeing that any panic or early return by a singleflight leader
/// removes its flight entry and wakes all waiting threads instead of deadlocking.
struct FlightLeaderGuard {
    key: FactCacheKey,
    slot: Arc<FlightSlot>,
    completed: bool,
}

impl FlightLeaderGuard {
    fn finish(mut self, outcome: FlightOutcome) {
        {
            let mut map = IN_FLIGHT.lock().unwrap_or_else(|e| e.into_inner());
            map.remove(&self.key);
        }
        {
            let mut guard = self.slot.outcome.lock().unwrap_or_else(|e| e.into_inner());
            *guard = Some(outcome);
            self.slot.cvar.notify_all();
        }
        self.completed = true;
    }
}

impl Drop for FlightLeaderGuard {
    fn drop(&mut self) {
        if !self.completed {
            {
                let mut map = IN_FLIGHT.lock().unwrap_or_else(|e| e.into_inner());
                map.remove(&self.key);
            }
            let mut guard = self.slot.outcome.lock().unwrap_or_else(|e| e.into_inner());
            if guard.is_none() {
                *guard = Some(FlightOutcome::Err("并发解析任务异常中断".into()));
                self.slot.cvar.notify_all();
            }
        }
    }
}

/// Resolve a member's FileFacts via:
/// 1. Single raw file read + full 64-hex SHA-256
/// 2. Process-wide bounded LRU (`Arc<Value>`)
/// 3. Per-key Singleflight
/// 4. Validated persistent disk pool (`facts/fact_ca_<VIEW>_<hash16>.json.gz`)
/// 5. Single-read in-memory bytes parse (`parse_file_bytes_payload`) + optional disk pool staging
pub fn resolve_member_fact(
    folder: Option<&Path>,
    key: &FileKey,
    member: &TargetMember,
    allow_pg: bool,
    profile: ParseProfile,
    allow_pool_write: bool,
    stats: &FactResolveStats,
) -> Result<ResolvedFact> {
    let view_upper = key.view.trim().to_ascii_uppercase();
    let (raw_bytes, raw_sha256, _) = read_raw_with_sha256(&member.path)?;
    stats.hash_reads.fetch_add(1, Ordering::Relaxed);

    let parser_sig = parser_signature_for_profile(&view_upper, allow_pg, profile)?;
    let pool_rel = pool_rel_path(&view_upper, &raw_sha256, &parser_sig);
    let final_path = folder.map(|f| f.join(&pool_rel));

    let cache_key = FactCacheKey {
        view: view_upper.clone(),
        raw_sha256: raw_sha256.clone(),
        parser_sig: parser_sig.clone(),
    };

    // Fast path 1: Process-wide bounded LRU cache hit
    let tick = ACCESS_TICK.fetch_add(1, Ordering::Relaxed);
    if let Some((slim_fact, parse_status)) = PROCESS_FACT_LRU
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .get(&cache_key, tick)
    {
        stats.memory_hits.fetch_add(1, Ordering::Relaxed);
        // Ensure this library's disk pool has the blob if `allow_pool_write` is requested
        // (e.g., when a previous Dry-Run or another library populated the process LRU).
        let mut staged_path = None;
        if allow_pool_write {
            if let Some(fp) = final_path.as_deref() {
                if !fp.is_file() {
                    let disk_payload = attach_cache_meta(&slim_fact, &raw_sha256, &parser_sig);
                    staged_path = stage_pool_blob_with_replace(fp, &disk_payload, false)?;
                    if staged_path.is_some() {
                        stats.pool_blobs_staged.fetch_add(1, Ordering::Relaxed);
                    }
                }
            }
        }
        return Ok(ResolvedFact {
            key: key.clone(),
            pool_rel,
            final_path,
            staged_path,
            replace_existing: false,
            slim_fact,
            raw_sha256,
            parse_status,
        });
    }

    // Fast path 2: Per-key Singleflight coordination
    let (leader_guard, wait_slot) = {
        let mut map = IN_FLIGHT.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(existing) = map.get(&cache_key) {
            (None, Some(Arc::clone(existing)))
        } else {
            let slot = Arc::new(FlightSlot {
                outcome: Mutex::new(None),
                cvar: Condvar::new(),
            });
            map.insert(cache_key.clone(), Arc::clone(&slot));
            (
                Some(FlightLeaderGuard {
                    key: cache_key.clone(),
                    slot,
                    completed: false,
                }),
                None,
            )
        }
    };

    if let Some(slot) = wait_slot {
        stats.singleflight_joins.fetch_add(1, Ordering::Relaxed);
        let mut guard = slot.outcome.lock().unwrap_or_else(|e| e.into_inner());
        while guard.is_none() {
            guard = slot.cvar.wait(guard).unwrap_or_else(|e| e.into_inner());
        }
        match guard.as_ref().unwrap().clone() {
            FlightOutcome::Ok {
                slim_fact,
                parse_status,
                ..
            } => {
                let mut staged_path = None;
                if allow_pool_write {
                    if let Some(fp) = final_path.as_deref() {
                        if !fp.is_file() {
                            let disk_payload =
                                attach_cache_meta(&slim_fact, &raw_sha256, &parser_sig);
                            staged_path = stage_pool_blob_with_replace(fp, &disk_payload, false)?;
                            if staged_path.is_some() {
                                stats.pool_blobs_staged.fetch_add(1, Ordering::Relaxed);
                            }
                        }
                    }
                }
                return Ok(ResolvedFact {
                    key: key.clone(),
                    pool_rel,
                    final_path,
                    staged_path,
                    replace_existing: false,
                    slim_fact,
                    raw_sha256,
                    parse_status,
                });
            }
            FlightOutcome::Err(msg) => return Err(AppError::Invalid(msg)),
        }
    }

    let leader = leader_guard.unwrap();

    // Leader path: check validated persistent disk pool first (zero re-parse on hot disk hit!)
    let mut disk_was_corrupt = false;
    if let (Some(f), Some(fp)) = (folder, final_path.as_deref()) {
        if fp.is_file() {
            match read_pool(f, &pool_rel) {
                Ok(blob)
                    if validate_pool_payload(&blob, &view_upper, &raw_sha256, &parser_sig) =>
                {
                    let parse_status = blob
                        .get("parse_status")
                        .and_then(Value::as_str)
                        .unwrap_or("COMPLETE")
                        .to_string();
                    let slim_val = project_interface_summary(&blob);
                    let approx_bytes = estimate_fact_bytes(&slim_val);
                    let slim_fact = Arc::new(slim_val);
                    let t = ACCESS_TICK.fetch_add(1, Ordering::Relaxed);
                    PROCESS_FACT_LRU
                        .lock()
                        .unwrap_or_else(|e| e.into_inner())
                        .insert(
                            cache_key,
                            Arc::clone(&slim_fact),
                            parse_status.clone(),
                            approx_bytes,
                            t,
                        );
                    stats.persistent_hits.fetch_add(1, Ordering::Relaxed);
                    leader.finish(FlightOutcome::Ok {
                        slim_fact: Arc::clone(&slim_fact),
                        parse_status: parse_status.clone(),
                    });
                    return Ok(ResolvedFact {
                        key: key.clone(),
                        pool_rel,
                        final_path,
                        staged_path: None,
                        replace_existing: false,
                        slim_fact,
                        raw_sha256,
                        parse_status,
                    });
                }
                _ => {
                    disk_was_corrupt = true;
                    stats.corrupt_fallbacks.fetch_add(1, Ordering::Relaxed);
                }
            }
        }
    }

    // Cache miss (or corrupt pool fallback): parse directly from already-read bytes!
    stats.misses.fetch_add(1, Ordering::Relaxed);
    stats.physical_parses.fetch_add(1, Ordering::Relaxed);
    let parsed = match parse_file_bytes_payload(
        &member.path,
        &raw_bytes,
        &raw_sha256,
        &view_upper,
        allow_pg,
        profile,
    ) {
        Ok(p) => p,
        Err(e) => {
            let msg = e.to_string();
            leader.finish(FlightOutcome::Err(msg));
            return Err(e.into());
        }
    };

    let parse_status = parsed
        .facts
        .get("parse_status")
        .and_then(Value::as_str)
        .unwrap_or("COMPLETE")
        .to_string();

    let mut staged_path = None;
    if allow_pool_write {
        if let Some(fp) = final_path.as_deref() {
            let disk_payload = attach_cache_meta(&parsed.facts, &raw_sha256, &parser_sig);
            staged_path = stage_pool_blob_with_replace(fp, &disk_payload, disk_was_corrupt)?;
            if staged_path.is_some() {
                stats.pool_blobs_staged.fetch_add(1, Ordering::Relaxed);
            }
        }
    }

    let slim_val = if matches!(profile, ParseProfile::InterfaceNoLut) {
        project_interface_summary(&parsed.facts)
    } else {
        project_interface_summary(&parsed.facts)
    };
    let approx_bytes = estimate_fact_bytes(&slim_val);
    let slim_fact = Arc::new(slim_val);

    let t = ACCESS_TICK.fetch_add(1, Ordering::Relaxed);
    PROCESS_FACT_LRU
        .lock()
        .unwrap_or_else(|e| e.into_inner())
        .insert(
            cache_key,
            Arc::clone(&slim_fact),
            parse_status.clone(),
            approx_bytes,
            t,
        );

    leader.finish(FlightOutcome::Ok {
        slim_fact: Arc::clone(&slim_fact),
        parse_status: parse_status.clone(),
    });

    Ok(ResolvedFact {
        key: key.clone(),
        pool_rel,
        final_path,
        staged_path,
        replace_existing: disk_was_corrupt,
        slim_fact,
        raw_sha256,
        parse_status,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::facts_pool::commit_staged_pool_blob_with_replace;
    use std::fs;
    use tempfile::TempDir;

    fn sample_lef(pin_name: &str) -> String {
        format!(
            "VERSION 5.8 ;\nMACRO INV_X1\n  SIZE 1.0 BY 2.0 ;\n  PIN {pin_name}\n    DIRECTION INPUT ;\n  END {pin_name}\nEND INV_X1\n"
        )
    }

    #[test]
    fn cold_warm_hot_corrupt_and_modified_content_lifecycle() {
        clear_process_fact_cache();
        let tmp = TempDir::new().unwrap();
        let folder = tmp.path().join("lib");
        fs::create_dir_all(&folder).unwrap();
        let lef_path = tmp.path().join("inv.lef");
        fs::write(&lef_path, sample_lef("A")).unwrap();

        let key = FileKey::new("LEF", "inv.lef");
        let member = TargetMember {
            version: "D1".into(),
            path: lef_path.clone(),
            rel_path: Some("inv.lef".into()),
            link_path: None,
        };

        // 1. Cold run: 1 physical parse, stages disk pool blob
        let s1 = FactResolveStats::default();
        let r1 = resolve_member_fact(
            Some(&folder),
            &key,
            &member,
            true,
            ParseProfile::InterfaceNoLut,
            true,
            &s1,
        )
        .unwrap();
        assert_eq!(s1.physical_parses.load(Ordering::Relaxed), 1);
        assert_eq!(s1.misses.load(Ordering::Relaxed), 1);
        assert!(r1.staged_path.is_some());
        commit_staged_pool_blob_with_replace(
            r1.staged_path.as_deref(),
            r1.final_path.as_deref().unwrap(),
            r1.replace_existing,
        )
        .unwrap();

        // 2. Warm run (in-process LRU hit): 0 physical parses, 1 memory hit
        let s2 = FactResolveStats::default();
        let r2 = resolve_member_fact(
            Some(&folder),
            &key,
            &member,
            true,
            ParseProfile::InterfaceNoLut,
            true,
            &s2,
        )
        .unwrap();
        assert_eq!(s2.physical_parses.load(Ordering::Relaxed), 0);
        assert_eq!(s2.memory_hits.load(Ordering::Relaxed), 1);
        assert_eq!(r2.raw_sha256, r1.raw_sha256);

        // 3. Hot restart run (clear LRU -> persistent disk pool hit): 0 physical parses, 1 persistent hit
        clear_process_fact_cache();
        let s3 = FactResolveStats::default();
        let r3 = resolve_member_fact(
            Some(&folder),
            &key,
            &member,
            true,
            ParseProfile::InterfaceNoLut,
            true,
            &s3,
        )
        .unwrap();
        assert_eq!(s3.physical_parses.load(Ordering::Relaxed), 0);
        assert_eq!(s3.persistent_hits.load(Ordering::Relaxed), 1);
        assert_eq!(r3.slim_fact["objects"]["macros"][0]["pins"][0]["name"], "A");

        // 4. Corrupt pool file fallback: corrupt the gzip blob, clear LRU -> falls back & replaces!
        clear_process_fact_cache();
        fs::write(r1.final_path.as_deref().unwrap(), b"not-valid-gzip").unwrap();
        let s4 = FactResolveStats::default();
        let r4 = resolve_member_fact(
            Some(&folder),
            &key,
            &member,
            true,
            ParseProfile::InterfaceNoLut,
            true,
            &s4,
        )
        .unwrap();
        assert_eq!(s4.corrupt_fallbacks.load(Ordering::Relaxed), 1);
        assert_eq!(s4.physical_parses.load(Ordering::Relaxed), 1);
        assert!(r4.replace_existing);
        commit_staged_pool_blob_with_replace(
            r4.staged_path.as_deref(),
            r4.final_path.as_deref().unwrap(),
            r4.replace_existing,
        )
        .unwrap();

        // 5. Same path + same file size, different content (`A` -> `B`): SHA-256 changes -> re-parses!
        fs::write(&lef_path, sample_lef("B")).unwrap();
        let s5 = FactResolveStats::default();
        let r5 = resolve_member_fact(
            Some(&folder),
            &key,
            &member,
            true,
            ParseProfile::InterfaceNoLut,
            true,
            &s5,
        )
        .unwrap();
        assert_eq!(s5.physical_parses.load(Ordering::Relaxed), 1);
        assert_ne!(r5.raw_sha256, r1.raw_sha256);
        assert_eq!(r5.slim_fact["objects"]["macros"][0]["pins"][0]["name"], "B");
    }

    #[test]
    fn concurrent_singleflight_parses_identical_content_only_once() {
        clear_process_fact_cache();
        let tmp = TempDir::new().unwrap();
        let folder = tmp.path().join("lib");
        fs::create_dir_all(&folder).unwrap();
        let lef_path = tmp.path().join("shared.lef");
        // Distinct content so it never collides with other tests in the shared LRU
        fs::write(&lef_path, sample_lef("SF_UNIQUE_PIN_99")).unwrap();

        let stats = Arc::new(FactResolveStats::default());
        let barrier = Arc::new(std::sync::Barrier::new(8));
        std::thread::scope(|s| {
            for i in 0..8 {
                let folder = folder.clone();
                let lef_path = lef_path.clone();
                let stats = Arc::clone(&stats);
                let barrier = Arc::clone(&barrier);
                s.spawn(move || {
                    let key = FileKey::new("LEF", format!("copy_{i}.lef"));
                    let member = TargetMember {
                        version: "D1".into(),
                        path: lef_path,
                        rel_path: Some(format!("copy_{i}.lef")),
                        link_path: None,
                    };
                    barrier.wait();
                    let resolved = resolve_member_fact(
                        Some(&folder),
                        &key,
                        &member,
                        true,
                        ParseProfile::InterfaceNoLut,
                        false,
                        &stats,
                    )
                    .unwrap();
                    assert_eq!(
                        resolved.slim_fact["objects"]["macros"][0]["pins"][0]["name"],
                        "SF_UNIQUE_PIN_99"
                    );
                });
            }
        });
        assert_eq!(stats.physical_parses.load(Ordering::Relaxed), 1);
        assert_eq!(
            stats.memory_hits.load(Ordering::Relaxed)
                + stats.singleflight_joins.load(Ordering::Relaxed),
            7
        );
    }
}
