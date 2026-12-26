use crate::error::{AgentError, Result};
use chrono::Utc;
use qor_sources::layout::library_folder;
use qor_versions::{lock_dir, write_bytes_atomic};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use uuid::Uuid;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SessionTurn {
    pub turn_id: String,
    pub created_at: String,
    pub role: String,
    pub content: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub tool_calls: Vec<Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReviewNote {
    pub note_id: String,
    pub created_at: String,
    pub author: String,
    pub revision_id: Option<String>,
    pub category: String,
    pub summary: String,
    pub details: String,
    #[serde(default)]
    pub tags: Vec<String>,
}

pub(crate) fn append_jsonl_locked(path: &Path, value: &Value) -> Result<()> {
    let parent = path
        .parent()
        .ok_or_else(|| AgentError::InvalidArgument("path has no parent".to_string()))?;
    fs::create_dir_all(parent)?;
    let _guard = lock_dir(parent)?;
    let mut f = OpenOptions::new().create(true).append(true).open(path)?;
    let line = serde_json::to_string(value)?;
    f.write_all(line.as_bytes())?;
    f.write_all(b"\n")?;
    f.sync_all()?;
    Ok(())
}

fn sanitize_scope_segment(s: &str) -> Result<String> {
    let trimmed = s.trim();
    if trimmed.is_empty()
        || trimmed.contains('/')
        || trimmed.contains('\\')
        || trimmed.contains("..")
    {
        return Err(AgentError::InvalidArgument(format!(
            "invalid scope segment: {s}"
        )));
    }
    Ok(trimmed
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '_' || c == '-' || c == '.' {
                c
            } else {
                '_'
            }
        })
        .collect())
}

pub fn session_file_path(work_root: &Path, vendor: &str, library: &str) -> Result<PathBuf> {
    let v = sanitize_scope_segment(vendor)?;
    let l = sanitize_scope_segment(library)?;
    Ok(work_root
        .join("agent_sessions")
        .join(format!("{v}__{l}.jsonl")))
}

pub fn append_session_turn(
    work_root: &Path,
    vendor: &str,
    library: &str,
    role: &str,
    content: &str,
    tool_calls: Vec<Value>,
    retention: usize,
) -> Result<SessionTurn> {
    let path = session_file_path(work_root, vendor, library)?;
    let parent = path.parent().expect("session file has parent");
    fs::create_dir_all(parent)?;
    let _guard = lock_dir(parent)?;

    let mut turns = read_session_turns_unlocked(&path)?;
    let turn = SessionTurn {
        turn_id: Uuid::new_v4().to_string(),
        created_at: Utc::now().format("%Y-%m-%dT%H:%M:%SZ").to_string(),
        role: role.to_string(),
        content: content.to_string(),
        tool_calls,
    };
    turns.push(turn.clone());

    let keep = retention.max(1);
    if turns.len() > keep {
        let start = turns.len() - keep;
        turns = turns.split_off(start);
    }

    let mut buf = String::new();
    for item in &turns {
        buf.push_str(&serde_json::to_string(item)?);
        buf.push('\n');
    }
    write_bytes_atomic(&path, buf.as_bytes(), false, Some(0o600))?;
    Ok(turn)
}

fn read_session_turns_unlocked(path: &Path) -> Result<Vec<SessionTurn>> {
    if !path.is_file() {
        return Ok(Vec::new());
    }
    let raw = fs::read_to_string(path)?;
    let mut out = Vec::new();
    for line in raw.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        if let Ok(turn) = serde_json::from_str::<SessionTurn>(trimmed) {
            out.push(turn);
        }
    }
    Ok(out)
}

pub fn read_session_turns(
    work_root: &Path,
    vendor: &str,
    library: &str,
) -> Result<Vec<SessionTurn>> {
    let path = session_file_path(work_root, vendor, library)?;
    read_session_turns_unlocked(&path)
}

pub fn review_notes_path(work_root: &Path, vendor: &str, library: &str) -> Result<PathBuf> {
    let folder = library_folder(work_root, vendor, library)?;
    Ok(folder.join("log").join("review_notes.jsonl"))
}

pub fn append_review_note(
    work_root: &Path,
    vendor: &str,
    library: &str,
    author: &str,
    revision_id: Option<&str>,
    category: &str,
    summary: &str,
    details: &str,
    tags: Vec<String>,
) -> Result<ReviewNote> {
    if summary.trim().is_empty() {
        return Err(AgentError::InvalidArgument(
            "review note summary cannot be empty".to_string(),
        ));
    }
    let path = review_notes_path(work_root, vendor, library)?;
    let note = ReviewNote {
        note_id: format!("note_{}", Uuid::new_v4().simple()),
        created_at: Utc::now().format("%Y-%m-%dT%H:%M:%SZ").to_string(),
        author: if author.trim().is_empty() {
            "engineer".to_string()
        } else {
            author.trim().to_string()
        },
        revision_id: revision_id.map(|s| s.to_string()),
        category: if category.trim().is_empty() {
            "general".to_string()
        } else {
            category.trim().to_string()
        },
        summary: summary.trim().to_string(),
        details: details.trim().to_string(),
        tags,
    };
    let val = serde_json::to_value(&note)?;
    append_jsonl_locked(&path, &val)?;
    Ok(note)
}

pub fn list_review_notes(
    work_root: &Path,
    vendor: &str,
    library: &str,
    limit: usize,
) -> Result<Vec<ReviewNote>> {
    let path = review_notes_path(work_root, vendor, library)?;
    if !path.is_file() {
        return Ok(Vec::new());
    }
    let raw = fs::read_to_string(&path)?;
    let mut notes = Vec::new();
    for line in raw.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        if let Ok(note) = serde_json::from_str::<ReviewNote>(trimmed) {
            notes.push(note);
        }
    }
    if limit > 0 && notes.len() > limit {
        let start = notes.len() - limit;
        notes = notes.split_off(start);
    }
    Ok(notes)
}
