//! Persistent disk-backed background `JobManager` (`work/.jobs/{jobs,leases,cancel}`).
//!
//! Safety invariants matching Python `workbench/jobs.py`:
//! - Never follows symlinked `.jobs` / `jobs` / `leases` / `cancel` directories.
//! - Uses `OpenOptions::create_new(true)` (`O_EXCL`) for atomic scope leases to prevent
//!   concurrent duplicate mutations on the same library scope.
//! - Reconciles stale leases strictly via OS process liveness (`/proc/<pid>/stat` start ticks)
//!   via `qor_versions::pid_alive` — NEVER timeout-kills a live process.
//! - Dispatches all blocking `qor-application` work inside `tokio::task::spawn_blocking`
//!   bounded by a `tokio::sync::Semaphore` so Tokio async threads are never starved and
//!   `fs2` locks are never held across `.await`.

use crate::error::{Result, WorkbenchError};
use chrono::Utc;
use qor_versions::{
    CancelToken, is_symlink, pid_alive, pid_start_ticks, sha256_hex, write_json_atomic,
};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashMap;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use tokio::sync::Semaphore;
use uuid::Uuid;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct JobRecord {
    pub job_id: String,
    pub kind: String,
    pub scope_key: String,
    pub status: String,
    #[serde(default)]
    pub label: String,
    #[serde(default)]
    pub stage: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub percent: Option<u8>,
    #[serde(default)]
    pub completed: usize,
    #[serde(default)]
    pub total: usize,
    #[serde(default)]
    pub elapsed_seconds: f64,
    #[serde(default)]
    pub events: Vec<String>,
    pub created_at: String,
    pub started_at: Option<String>,
    pub finished_at: Option<String>,
    pub owner_pid: u32,
    pub owner_start_ticks: Option<u64>,
    pub message: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub result: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

/// Live progress reporter passed into blocking background jobs so `#async-job-panel`
/// renders real-time stage, percentage, counters, and Chinese event logs.
#[derive(Clone)]
pub struct JobProgress {
    mgr: Arc<JobManager>,
    record: Arc<Mutex<JobRecord>>,
}

impl JobProgress {
    pub fn set_label(&self, label: impl Into<String>) {
        if let Ok(mut rec) = self.record.lock() {
            rec.label = label.into();
            rec.elapsed_seconds = compute_elapsed_seconds(&rec);
            let _ = self.mgr.persist_job(&rec);
        }
    }

    pub fn update(
        &self,
        stage: &str,
        percent: Option<u8>,
        completed: usize,
        total: usize,
        message: impl Into<String>,
    ) {
        if let Ok(mut rec) = self.record.lock() {
            let msg = message.into();
            rec.stage = stage.to_string();
            rec.percent = percent.map(|p| p.min(100));
            rec.completed = completed;
            rec.total = total;
            rec.message = msg.clone();
            rec.elapsed_seconds = compute_elapsed_seconds(&rec);
            if !msg.is_empty() {
                let ts = Utc::now().format("%H:%M:%S").to_string();
                rec.events.push(format!("[{ts}] {msg}"));
                if rec.events.len() > 80 {
                    let drop_n = rec.events.len() - 80;
                    rec.events.drain(0..drop_n);
                }
            }
            let _ = self.mgr.persist_job(&rec);
        }
    }

    pub fn push_event(&self, event: impl Into<String>) {
        if let Ok(mut rec) = self.record.lock() {
            let ev = event.into();
            if !ev.is_empty() {
                let ts = Utc::now().format("%H:%M:%S").to_string();
                rec.events.push(format!("[{ts}] {ev}"));
                if rec.events.len() > 80 {
                    let drop_n = rec.events.len() - 80;
                    rec.events.drain(0..drop_n);
                }
            }
            rec.elapsed_seconds = compute_elapsed_seconds(&rec);
            let _ = self.mgr.persist_job(&rec);
        }
    }
}

fn compute_elapsed_seconds(rec: &JobRecord) -> f64 {
    let start_str = rec.started_at.as_deref().unwrap_or(&rec.created_at);
    let Ok(start) = chrono::DateTime::parse_from_rfc3339(start_str) else {
        return 0.0;
    };
    let end = rec
        .finished_at
        .as_deref()
        .and_then(|s| chrono::DateTime::parse_from_rfc3339(s).ok())
        .map(|d| d.with_timezone(&Utc))
        .unwrap_or_else(Utc::now);
    let ms = (end - start.with_timezone(&Utc)).num_milliseconds().max(0);
    ((ms as f64) / 100.0).round() / 10.0
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct ScopeLease {
    job_id: String,
    scope_key: String,
    owner_pid: u32,
    owner_start_ticks: Option<u64>,
    acquired_at: String,
}

pub struct JobManager {
    jobs_dir: PathBuf,
    leases_dir: PathBuf,
    cancel_dir: PathBuf,
    semaphore: Arc<Semaphore>,
    tokens: Mutex<HashMap<String, CancelToken>>,
    local_pid: u32,
    local_start_ticks: Option<u64>,
}

impl JobManager {
    pub fn new(work_root: &Path, max_workers: usize) -> Result<Arc<Self>> {
        let jroot = work_root.join(".jobs");
        if is_symlink(&jroot) {
            return Err(WorkbenchError::BadRequest(
                "job state directory cannot be a symlink".to_string(),
            ));
        }
        fs::create_dir_all(&jroot)?;
        let jobs_dir = jroot.join("jobs");
        let leases_dir = jroot.join("leases");
        let cancel_dir = jroot.join("cancel");
        for sub in [&jobs_dir, &leases_dir, &cancel_dir] {
            if is_symlink(sub) {
                return Err(WorkbenchError::BadRequest(format!(
                    "job subdirectory cannot be a symlink: {}",
                    sub.display()
                )));
            }
            fs::create_dir_all(sub)?;
        }

        let local_pid = std::process::id();
        let local_start_ticks = pid_start_ticks(local_pid);
        let mgr = Arc::new(Self {
            jobs_dir,
            leases_dir,
            cancel_dir,
            semaphore: Arc::new(Semaphore::new(max_workers.max(1))),
            tokens: Mutex::new(HashMap::new()),
            local_pid,
            local_start_ticks,
        });
        mgr.reconcile_stale_on_startup();
        Ok(mgr)
    }

    fn scope_lease_path(&self, scope_key: &str) -> PathBuf {
        let hash = &sha256_hex(scope_key.as_bytes())[..24];
        self.leases_dir.join(format!("{hash}.json"))
    }

    fn job_file_path(&self, job_id: &str) -> PathBuf {
        self.jobs_dir.join(format!("{job_id}.json"))
    }

    fn cancel_file_path(&self, job_id: &str) -> PathBuf {
        self.cancel_dir.join(format!("{job_id}.cancel"))
    }

    fn persist_job(&self, rec: &JobRecord) -> Result<()> {
        let val = serde_json::to_value(rec)?;
        write_json_atomic(&self.job_file_path(&rec.job_id), &val, false)?;
        Ok(())
    }

    fn reconcile_stale_on_startup(&self) {
        if let Ok(entries) = fs::read_dir(&self.leases_dir) {
            for entry in entries.flatten() {
                let path = entry.path();
                if let Ok(raw) = fs::read_to_string(&path) {
                    if let Ok(lease) = serde_json::from_str::<ScopeLease>(&raw) {
                        if !pid_alive(lease.owner_pid, lease.owner_start_ticks) {
                            let _ = fs::remove_file(&path);
                            self.mark_orphaned_job(&lease.job_id);
                        }
                    }
                }
            }
        }
    }

    fn mark_orphaned_job(&self, job_id: &str) {
        let path = self.job_file_path(job_id);
        if let Ok(raw) = fs::read_to_string(&path) {
            if let Ok(mut rec) = serde_json::from_str::<JobRecord>(&raw) {
                if matches!(rec.status.as_str(), "QUEUED" | "RUNNING" | "CANCELLING") {
                    rec.status = "FAILED".to_string();
                    rec.finished_at = Some(now_utc());
                    rec.error = Some("owner process exited unexpectedly (reconciled)".to_string());
                    let _ = self.persist_job(&rec);
                }
            }
        }
    }

    fn try_acquire_lease(&self, scope_key: &str, job_id: &str) -> Result<PathBuf> {
        let lease_path = self.scope_lease_path(scope_key);
        for attempt in 0..2 {
            let lease = ScopeLease {
                job_id: job_id.to_string(),
                scope_key: scope_key.to_string(),
                owner_pid: self.local_pid,
                owner_start_ticks: self.local_start_ticks,
                acquired_at: now_utc(),
            };
            match OpenOptions::new()
                .create_new(true)
                .write(true)
                .open(&lease_path)
            {
                Ok(mut f) => {
                    let bytes = serde_json::to_vec_pretty(&lease)?;
                    f.write_all(&bytes)?;
                    f.sync_all()?;
                    return Ok(lease_path);
                }
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {
                    if let Ok(raw) = fs::read_to_string(&lease_path) {
                        if let Ok(existing) = serde_json::from_str::<ScopeLease>(&raw) {
                            if !pid_alive(existing.owner_pid, existing.owner_start_ticks)
                                && attempt == 0
                            {
                                let _ = fs::remove_file(&lease_path);
                                self.mark_orphaned_job(&existing.job_id);
                                continue;
                            }
                            let active_job = self
                                .get_job(&existing.job_id)
                                .ok()
                                .flatten()
                                .and_then(|r| serde_json::to_value(r).ok());
                            return Err(WorkbenchError::Conflict {
                                message: format!(
                                    "scope '{scope_key}' already has active job '{}'",
                                    existing.job_id
                                ),
                                active_job,
                            });
                        }
                    }
                    return Err(WorkbenchError::Conflict {
                        message: format!("scope '{scope_key}' is currently locked by another job"),
                        active_job: None,
                    });
                }
                Err(e) => return Err(e.into()),
            }
        }
        Err(WorkbenchError::Conflict {
            message: format!("failed to acquire lease for scope '{scope_key}'"),
            active_job: None,
        })
    }

    /// Submit a blocking background job bound to a scope lease.
    pub fn submit_blocking<F>(
        self: &Arc<Self>,
        kind: &str,
        scope_key: &str,
        task_fn: F,
    ) -> Result<JobRecord>
    where
        F: FnOnce(CancelToken) -> std::result::Result<Value, String> + Send + 'static,
    {
        let label = format!("{kind} · {scope_key}");
        self.submit_blocking_with_progress(kind, scope_key, &label, move |tok, _prog| task_fn(tok))
    }

    /// Submit a blocking background job with live progress reporting for `#async-job-panel`.
    pub fn submit_blocking_with_progress<F>(
        self: &Arc<Self>,
        kind: &str,
        scope_key: &str,
        label: &str,
        task_fn: F,
    ) -> Result<JobRecord>
    where
        F: FnOnce(CancelToken, JobProgress) -> std::result::Result<Value, String> + Send + 'static,
    {
        let job_id = format!("job_{}", Uuid::new_v4().simple());
        let lease_path = self.try_acquire_lease(scope_key, &job_id)?;
        let cancel_path = self.cancel_file_path(&job_id);
        let cancel_token = CancelToken::with_file(cancel_path.clone());
        let ts = Utc::now().format("%H:%M:%S").to_string();

        let record = JobRecord {
            job_id: job_id.clone(),
            kind: kind.to_string(),
            scope_key: scope_key.to_string(),
            status: "QUEUED".to_string(),
            label: label.to_string(),
            stage: "queued".to_string(),
            percent: Some(0),
            completed: 0,
            total: 1,
            elapsed_seconds: 0.0,
            events: vec![format!("[{ts}] 任务已入队：{label}")],
            created_at: now_utc(),
            started_at: None,
            finished_at: None,
            owner_pid: self.local_pid,
            owner_start_ticks: self.local_start_ticks,
            message: "排队等待执行…".to_string(),
            result: None,
            error: None,
        };
        if let Err(e) = self.persist_job(&record) {
            let _ = fs::remove_file(&lease_path);
            return Err(e);
        }

        {
            let mut guard = self.tokens.lock().unwrap();
            guard.insert(job_id.clone(), cancel_token.clone());
        }

        let mgr = Arc::clone(self);
        let shared_rec = Arc::new(Mutex::new(record.clone()));
        let progress = JobProgress {
            mgr: Arc::clone(self),
            record: Arc::clone(&shared_rec),
        };
        tokio::spawn(async move {
            let _permit = mgr.semaphore.clone().acquire_owned().await;
            if cancel_token.is_cancelled() {
                if let Ok(mut rec) = shared_rec.lock() {
                    rec.status = "CANCELLED".to_string();
                    rec.stage = "cancelled".to_string();
                    rec.finished_at = Some(now_utc());
                    rec.elapsed_seconds = compute_elapsed_seconds(&rec);
                    rec.message = "开始前已安全终止".to_string();
                    let _ = mgr.persist_job(&rec);
                }
                mgr.cleanup_finished(&job_id, &lease_path, &cancel_path);
                return;
            }
            if let Ok(mut rec) = shared_rec.lock() {
                rec.status = "RUNNING".to_string();
                rec.stage = "running".to_string();
                rec.percent = Some(5);
                rec.started_at = Some(now_utc());
                rec.message = "正在启动执行…".to_string();
                let ts_s = Utc::now().format("%H:%M:%S").to_string();
                let lbl = rec.label.clone();
                rec.events.push(format!("[{ts_s}] 开始执行：{lbl}"));
                let _ = mgr.persist_job(&rec);
            }

            let tok_for_worker = cancel_token.clone();
            let prog_for_worker = progress.clone();
            let outcome =
                tokio::task::spawn_blocking(move || task_fn(tok_for_worker, prog_for_worker)).await;
            if let Ok(mut rec) = shared_rec.lock() {
                match outcome {
                    Ok(Ok(val)) => {
                        if cancel_token.is_cancelled() {
                            rec.status = "CANCELLED".to_string();
                            rec.stage = "cancelled".to_string();
                            rec.message = "已安全终止".to_string();
                        } else {
                            rec.status = "SUCCEEDED".to_string();
                            rec.stage = "done".to_string();
                            rec.percent = Some(100);
                            if rec.total > 0 {
                                rec.completed = rec.total;
                            }
                            rec.message = "执行完成".to_string();
                            let ts_d = Utc::now().format("%H:%M:%S").to_string();
                            rec.events.push(format!("[{ts_d}] 任务已完成"));
                            rec.result = Some(val);
                        }
                    }
                    Ok(Err(err_msg)) => {
                        if cancel_token.is_cancelled() {
                            rec.status = "CANCELLED".to_string();
                            rec.stage = "cancelled".to_string();
                            rec.message = "已安全终止".to_string();
                        } else {
                            rec.status = "FAILED".to_string();
                            rec.stage = "failed".to_string();
                            rec.message = format!("执行失败：{err_msg}");
                            let ts_f = Utc::now().format("%H:%M:%S").to_string();
                            rec.events.push(format!("[{ts_f}] 失败：{err_msg}"));
                            rec.error = Some(err_msg);
                        }
                    }
                    Err(join_err) => {
                        rec.status = "FAILED".to_string();
                        rec.stage = "failed".to_string();
                        rec.message = "后台工作线程异常退出".to_string();
                        rec.error = Some(join_err.to_string());
                    }
                }
                rec.finished_at = Some(now_utc());
                rec.elapsed_seconds = compute_elapsed_seconds(&rec);
                let _ = mgr.persist_job(&rec);
            }
            mgr.cleanup_finished(&job_id, &lease_path, &cancel_path);
        });

        Ok(record)
    }

    fn cleanup_finished(&self, job_id: &str, lease_path: &Path, cancel_path: &Path) {
        if let Ok(mut guard) = self.tokens.lock() {
            guard.remove(job_id);
        }
        let _ = fs::remove_file(lease_path);
        let _ = fs::remove_file(cancel_path);
    }

    pub fn get_job(&self, job_id: &str) -> Result<Option<JobRecord>> {
        if job_id.contains('/') || job_id.contains('\\') || job_id.contains("..") {
            return Err(WorkbenchError::BadRequest(format!(
                "invalid job_id: {job_id}"
            )));
        }
        let path = self.job_file_path(job_id);
        if !path.is_file() {
            return Ok(None);
        }
        let raw = fs::read_to_string(&path)?;
        let mut rec: JobRecord = serde_json::from_str(&raw)?;
        rec.elapsed_seconds = compute_elapsed_seconds(&rec);
        Ok(Some(rec))
    }

    pub fn list_jobs(&self, limit: usize) -> Result<Vec<JobRecord>> {
        let mut records = Vec::new();
        for entry in fs::read_dir(&self.jobs_dir)?.flatten() {
            let path = entry.path();
            if path.extension().and_then(|s| s.to_str()) != Some("json") {
                continue;
            }
            if let Ok(raw) = fs::read_to_string(&path) {
                if let Ok(mut rec) = serde_json::from_str::<JobRecord>(&raw) {
                    rec.elapsed_seconds = compute_elapsed_seconds(&rec);
                    records.push(rec);
                }
            }
        }
        records.sort_by(|a, b| b.created_at.cmp(&a.created_at));
        if limit > 0 && records.len() > limit {
            records.truncate(limit);
        }
        Ok(records)
    }

    pub fn cancel_job(&self, job_id: &str) -> Result<JobRecord> {
        let mut rec = self
            .get_job(job_id)?
            .ok_or_else(|| WorkbenchError::NotFound(format!("job not found: {job_id}")))?;
        if matches!(
            rec.status.as_str(),
            "SUCCEEDED" | "PARTIAL" | "FAILED" | "CANCELLED"
        ) {
            return Ok(rec);
        }
        let cancel_path = self.cancel_file_path(job_id);
        let tok = {
            let guard = self.tokens.lock().unwrap();
            guard.get(job_id).cloned()
        };
        if let Some(t) = tok {
            t.cancel();
        } else {
            CancelToken::with_file(cancel_path).cancel();
        }
        rec.status = "CANCELLING".to_string();
        rec.message = "cancellation requested".to_string();
        self.persist_job(&rec)?;
        Ok(rec)
    }
}

fn now_utc() -> String {
    Utc::now().format("%Y-%m-%dT%H:%M:%SZ").to_string()
}
