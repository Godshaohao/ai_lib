//! Zero-dependency runtime progress & cooperative cancellation primitives.

use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};

use crate::error::{Result, VersionsError};

/// Cooperative cancel token backed by an atomic flag and an optional cross-process sentinel file.
#[derive(Clone, Debug, Default)]
pub struct CancelToken {
    flag: Arc<AtomicBool>,
    cancel_file: Option<PathBuf>,
}

impl CancelToken {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn with_file(path: PathBuf) -> Self {
        Self {
            flag: Arc::new(AtomicBool::new(false)),
            cancel_file: Some(path),
        }
    }

    pub fn cancel(&self) {
        self.flag.store(true, Ordering::SeqCst);
        if let Some(p) = &self.cancel_file {
            if let Some(parent) = p.parent() {
                let _ = std::fs::create_dir_all(parent);
            }
            let _ = std::fs::OpenOptions::new().create(true).write(true).truncate(false).open(p);
        }
    }

    pub fn is_cancelled(&self) -> bool {
        if self.flag.load(Ordering::Relaxed) {
            return true;
        }
        if let Some(p) = &self.cancel_file
            && p.is_file()
        {
            self.flag.store(true, Ordering::SeqCst);
            return true;
        }
        false
    }

    pub fn check(&self, message: &str) -> Result<()> {
        if self.is_cancelled() {
            return Err(VersionsError::Cancelled(message.to_string()));
        }
        Ok(())
    }
}

pub fn check_cancel(token: Option<&CancelToken>, message: &str) -> Result<()> {
    if let Some(t) = token {
        t.check(message)?;
    }
    Ok(())
}

/// Optional progress reporting callback matching Python `emit_progress(stage, message, completed, total)`.
pub trait ProgressSink: Send + Sync {
    fn emit(&self, stage: &str, message: &str, completed: Option<usize>, total: Option<usize>);
}

pub fn emit_progress(
    sink: Option<&dyn ProgressSink>,
    stage: &str,
    message: &str,
    completed: Option<usize>,
    total: Option<usize>,
) {
    if let Some(s) = sink {
        s.emit(stage, message, completed, total);
    }
}
