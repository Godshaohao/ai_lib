//! Explicit 2PC crash-safe human acceptance state machine (`log/.acceptance_pending.json`
//! + `log/acceptance_events.jsonl` + `accepted_effective[__<ip>].json`) and `view_pairing_digest`.
//!
//! Strictly separates computed `latest_effective` from human-accepted `accepted_effective`:
//! `CheckResult PASS` NEVER mutates acceptance pointers.

use std::fs::{self, File};
use std::path::{Path, PathBuf};

use qor_sources::layout::{library_folder, storage_dir};
use qor_sources::timestamps::utc_text;
use qor_versions::{
    CanonicalMode, canonical_sha256_hex, is_symlink, lock_dir, read_json_readonly,
    to_canonical_json, update_pointer, write_bytes_atomic, write_json_atomic,
};
use serde_json::{Map, Value, json};

use crate::error::{AppError, Result};
use crate::minimal_effective::{load_effective_history, norm_business_ip};

pub const ACCEPTANCE_EVENTS_FILE: &str = "acceptance_events.jsonl";
pub const ACCEPTANCE_PENDING_FILE: &str = ".acceptance_pending.json";
pub const VIEW_PAIRING_SCHEMA_VERSION: &str = "view_pairing.v1";

pub fn accepted_pointer_name(business_ip: Option<&str>) -> String {
    match business_ip {
        Some(ip) => format!("accepted_effective__{ip}.json"),
        None => "accepted_effective.json".to_string(),
    }
}

pub fn read_pending_acceptance(folder: &Path) -> Result<Option<Value>> {
    let pending = folder.join("log").join(ACCEPTANCE_PENDING_FILE);
    if is_symlink(&pending) {
        return Err(AppError::Invalid("签核事务记录不能为软链接".into()));
    }
    if !pending.is_file() {
        return Ok(None);
    }
    Ok(Some((*read_json_readonly(&pending, None)?).clone()))
}

pub fn acceptance_event_committed(folder: &Path, event_id: &str) -> Result<bool> {
    let log = folder.join("log").join(ACCEPTANCE_EVENTS_FILE);
    if is_symlink(&log) {
        return Err(AppError::Invalid("采纳事件日志不能为软链接".into()));
    }
    if !log.is_file() {
        return Ok(false);
    }
    let raw = fs::read_to_string(&log).map_err(|e| AppError::Io {
        context: format!("读取 {}", log.display()),
        source: e,
    })?;
    let Some(last_line) = raw.lines().rev().find(|l| !l.trim().is_empty()) else {
        return Ok(false);
    };
    let val: Value = serde_json::from_str(last_line).map_err(|e| AppError::Json {
        context: format!("解析 {}", log.display()),
        source: e,
    })?;
    Ok(val.get("event_id").and_then(Value::as_str) == Some(event_id))
}

pub fn resolve_pointer_in_folder(folder: &Path, pointer_name: &str) -> Option<PathBuf> {
    let mut path = folder.join(pointer_name);
    if pointer_name.starts_with("accepted_effective")
        && let Ok(Some(pending)) = read_pending_acceptance(folder)
        && pending.get("pointer").and_then(Value::as_str) == Some(pointer_name)
    {
        let ev_id = pending.get("event_id").and_then(Value::as_str).unwrap_or("");
        let committed = acceptance_event_committed(folder, ev_id).unwrap_or(false);
        let key = if committed { "target" } else { "previous_target" };
        let rel = pending.get(key)?.as_str()?;
        path = folder.join(rel);
    } else if !is_symlink(&path) {
        return None;
    }

    let can_folder = fs::canonicalize(folder).ok()?;
    let target = fs::canonicalize(&path).ok()?;
    if target.starts_with(&can_folder) && target.is_file() {
        Some(target)
    } else {
        None
    }
}

fn publish_acceptance_pointer(folder: &Path, name: &str, target: Option<&str>) -> Result<()> {
    let pointer = folder.join(name);
    match target {
        None => {
            if is_symlink(&pointer) {
                fs::remove_file(&pointer).map_err(|e| AppError::Io {
                    context: format!("删除指针 {}", pointer.display()),
                    source: e,
                })?;
            }
        }
        Some(t) => {
            let need_update = !is_symlink(&pointer)
                || fs::read_link(&pointer)
                    .map(|p| p.to_string_lossy() != t)
                    .unwrap_or(true);
            if need_update {
                update_pointer(folder, name, t)?;
            }
        }
    }
    if let Ok(dir) = File::open(folder) {
        let _ = dir.sync_all();
    }
    Ok(())
}

fn recover_pending_acceptance(folder: &Path) -> Result<()> {
    let Some(pending) = read_pending_acceptance(folder)? else {
        return Ok(());
    };
    let ev_id = pending.get("event_id").and_then(Value::as_str).unwrap_or("");
    let pointer = pending
        .get("pointer")
        .and_then(Value::as_str)
        .ok_or_else(|| AppError::Invalid("签核待提交记录缺少 pointer".into()))?;
    let committed = acceptance_event_committed(folder, ev_id)?;
    let target = if committed {
        pending.get("target").and_then(Value::as_str)
    } else {
        pending.get("previous_target").and_then(Value::as_str)
    };
    publish_acceptance_pointer(folder, pointer, target)?;
    let pending_path = folder.join("log").join(ACCEPTANCE_PENDING_FILE);
    let _ = fs::remove_file(pending_path);
    Ok(())
}

fn append_acceptance_event(folder: &Path, event: &Value) -> Result<()> {
    let log_dir = storage_dir(folder, "log")?;
    let path = log_dir.join(ACCEPTANCE_EVENTS_FILE);
    if is_symlink(&path) {
        return Err(AppError::Invalid("采纳事件日志不能为软链接".into()));
    }
    let mut bytes = if path.is_file() {
        fs::read(&path).map_err(|e| AppError::Io {
            context: format!("读取 {}", path.display()),
            source: e,
        })?
    } else {
        Vec::new()
    };
    if !bytes.is_empty() && !bytes.ends_with(b"\n") {
        bytes.push(b'\n');
    }
    let line = format!(
        "{}\n",
        to_canonical_json(event, CanonicalMode::SpacedUtf8)
    );
    bytes.extend_from_slice(line.as_bytes());
    write_bytes_atomic(&path, &bytes, false, None)?;
    Ok(())
}

pub fn resolve_accepted_revision(
    folder: &Path,
    library: &str,
    business_ip: Option<&str>,
) -> Option<String> {
    let ip = norm_business_ip(business_ip).ok()?;
    let target = resolve_pointer_in_folder(folder, &accepted_pointer_name(ip.as_deref()))?;
    let raw = fs::read_to_string(&target).ok()?;
    let doc: Value = serde_json::from_str(&raw).ok()?;
    if doc.get("library").and_then(Value::as_str) != Some(library) {
        return None;
    }
    let doc_ip = doc.get("business_ip").and_then(Value::as_str);
    if doc_ip != ip.as_deref() {
        return None;
    }
    doc.get("revision").and_then(Value::as_str).map(ToString::to_string)
}

fn read_events(folder: &Path, limit: usize, business_ip: Option<&str>) -> Vec<Value> {
    let path = folder.join("log").join(ACCEPTANCE_EVENTS_FILE);
    if is_symlink(&path) || !path.is_file() {
        return Vec::new();
    }
    let Ok(raw) = fs::read_to_string(&path) else {
        return Vec::new();
    };
    let mut events = Vec::new();
    for line in raw.lines() {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        if let Ok(ev) = serde_json::from_str::<Value>(trimmed)
            && ev.get("business_ip").and_then(Value::as_str) == business_ip
        {
            events.push(ev);
        }
    }
    let start = events.len().saturating_sub(limit);
    events[start..].iter().rev().cloned().collect()
}

pub fn acceptance_status(
    work: &Path,
    vendor: &str,
    library: &str,
    limit: usize,
    business_ip: Option<&str>,
) -> Result<Value> {
    let ip = norm_business_ip(business_ip)?;
    let folder = library_folder(work, vendor, library)?;
    if !folder.is_dir() {
        return Err(AppError::Invalid("库目录不存在".into()));
    }
    let history = load_effective_history(&folder, library, ip.as_deref())?;
    let latest_rev = history
        .last()
        .and_then(|(_, _, doc)| doc.get("revision").and_then(Value::as_str))
        .map(ToString::to_string);
    let accepted_rev = resolve_accepted_revision(&folder, library, ip.as_deref());
    let events = read_events(&folder, limit, ip.as_deref());
    let latest_event = events.first().cloned();
    let is_latest_accepted = latest_rev.is_some() && latest_rev == accepted_rev;

    let mut out = Map::new();
    out.insert("vendor".into(), json!(vendor));
    out.insert("library".into(), json!(library));
    out.insert("latest_revision".into(), json!(latest_rev));
    out.insert("accepted_revision".into(), json!(accepted_rev));
    out.insert("is_latest_accepted".into(), json!(is_latest_accepted));
    out.insert("last_event".into(), json!(latest_event));
    out.insert("history".into(), Value::Array(events));
    if let Some(ip_s) = &ip {
        out.insert("business_ip".into(), json!(ip_s));
        out.insert("track_id".into(), json!(format!("{vendor}/{library}::{ip_s}")));
    }
    Ok(Value::Object(out))
}

#[allow(clippy::too_many_arguments)]
fn record_acceptance(
    work: &Path,
    vendor: &str,
    library: &str,
    revision: &str,
    action: &str,
    actor: &str,
    reason: &str,
    business_ip: Option<&str>,
) -> Result<Value> {
    let ip = norm_business_ip(business_ip)?;
    if actor.trim().is_empty() {
        return Err(AppError::Invalid("必须提供操作者 actor".into()));
    }
    if reason.trim().is_empty() {
        return Err(AppError::Invalid("必须提供采纳或回退原因 reason".into()));
    }
    let folder = library_folder(work, vendor, library)?;
    if !folder.is_dir() {
        return Err(AppError::Invalid("库目录不存在".into()));
    }

    let (previous, event) = {
        let _lock = lock_dir(&folder)?;
        recover_pending_acceptance(&folder)?;
        let history = load_effective_history(&folder, library, ip.as_deref())?;
        let (_, target_path, _) = history
            .iter()
            .find(|(_, _, doc)| doc.get("revision").and_then(Value::as_str) == Some(revision))
            .ok_or_else(|| AppError::Invalid(format!("有效版本不存在: {revision}")))?;

        let previous = resolve_accepted_revision(&folder, library, ip.as_deref());
        let event_id = format!("acc_{}", &uuid::Uuid::new_v4().simple().to_string()[..16]);
        let mut ev = Map::new();
        ev.insert("schema_version".into(), json!("path_acceptance_event.v1"));
        ev.insert("event_id".into(), json!(event_id));
        ev.insert("action".into(), json!(action));
        ev.insert("vendor".into(), json!(vendor));
        ev.insert("library".into(), json!(library));
        ev.insert("revision".into(), json!(revision));
        ev.insert("previous_accepted".into(), json!(previous));
        ev.insert("acted_at".into(), json!(utc_text(None)));
        ev.insert("actor".into(), json!(actor.trim()));
        ev.insert("reason".into(), json!(reason.trim()));
        if let Some(ip_s) = &ip {
            ev.insert("business_ip".into(), json!(ip_s));
            ev.insert("track_id".into(), json!(format!("{vendor}/{library}::{ip_s}")));
        }
        let ev_val = Value::Object(ev);

        let pointer = accepted_pointer_name(ip.as_deref());
        let prior_target = resolve_pointer_in_folder(&folder, &pointer)
            .and_then(|p| p.strip_prefix(&folder).ok().map(|r| r.to_string_lossy().replace('\\', "/")));
        let target_rel = target_path
            .strip_prefix(&folder)
            .unwrap_or(target_path)
            .to_string_lossy()
            .replace('\\', "/");

        let pending_path = storage_dir(&folder, "log")?.join(ACCEPTANCE_PENDING_FILE);
        write_json_atomic(
            &pending_path,
            &json!({
                "event_id": event_id,
                "pointer": pointer,
                "target": target_rel,
                "previous_target": prior_target,
            }),
            false,
        )?;

        let commit_res = (|| -> Result<()> {
            publish_acceptance_pointer(&folder, &pointer, Some(&target_rel))?;
            append_acceptance_event(&folder, &ev_val)?;
            Ok(())
        })();

        match commit_res {
            Ok(()) => {
                let _ = fs::remove_file(&pending_path);
            }
            Err(err) => {
                let committed = acceptance_event_committed(&folder, &event_id).unwrap_or(false);
                let _ = recover_pending_acceptance(&folder);
                if !committed {
                    return Err(err);
                }
            }
        }
        (previous, ev_val)
    };

    let mut out = Map::new();
    out.insert(
        "state".into(),
        json!(if action == "ACCEPT" { "ACCEPTED" } else { "ROLLED_BACK" }),
    );
    out.insert("vendor".into(), json!(vendor));
    out.insert("library".into(), json!(library));
    out.insert("revision".into(), json!(revision));
    out.insert("previous_accepted".into(), json!(previous));
    out.insert("event".into(), event);
    if let Some(ip_s) = &ip {
        out.insert("business_ip".into(), json!(ip_s));
        out.insert("track_id".into(), json!(format!("{vendor}/{library}::{ip_s}")));
    }
    Ok(Value::Object(out))
}

pub fn accept_revision(
    work: &Path,
    vendor: &str,
    library: &str,
    revision: &str,
    actor: &str,
    reason: &str,
    business_ip: Option<&str>,
) -> Result<Value> {
    record_acceptance(
        work,
        vendor,
        library,
        revision,
        "ACCEPT",
        actor,
        reason,
        business_ip,
    )
}

pub fn rollback_acceptance(
    work: &Path,
    vendor: &str,
    library: &str,
    revision: &str,
    actor: &str,
    reason: &str,
    business_ip: Option<&str>,
) -> Result<Value> {
    record_acceptance(
        work,
        vendor,
        library,
        revision,
        "ROLLBACK_ACCEPTANCE",
        actor,
        reason,
        business_ip,
    )
}

/// Deterministic SHA-256[:16] over `view_pairing.json` authoritative rules ONLY,
/// 100% byte-identical with Python `_archive_readers.py:view_pairing_digest`.
pub fn view_pairing_digest(doc: Option<&Value>) -> Option<String> {
    let obj = doc?.as_object()?;
    let confirmed = obj
        .get("confirmed_pairs")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let ignored = obj
        .get("ignored_pairs")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    if confirmed.is_empty() && ignored.is_empty() {
        return None;
    }

    let mut norm_confirmed: Vec<Value> = confirmed
        .iter()
        .map(|row| {
            let mut macros: Vec<Value> = row
                .get("expected_macros")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default();
            macros.sort_by(|a, b| a.as_str().unwrap_or("").cmp(b.as_str().unwrap_or("")));
            json!({
                "pair_id": row.get("pair_id").cloned().unwrap_or(Value::Null),
                "pair_type": row.get("pair_type").cloned().unwrap_or(Value::Null),
                "business_ip": row.get("business_ip").cloned().unwrap_or(Value::Null),
                "liberty": row.get("liberty").cloned().unwrap_or(Value::Null),
                "lef": row.get("lef").cloned().unwrap_or(Value::Null),
                "expected_macros": macros,
            })
        })
        .collect();
    norm_confirmed.sort_by(|a, b| {
        a.get("pair_id")
            .and_then(Value::as_str)
            .unwrap_or("")
            .cmp(b.get("pair_id").and_then(Value::as_str).unwrap_or(""))
    });

    let mut norm_ignored: Vec<Value> = ignored
        .iter()
        .map(|row| {
            json!({
                "pair_id": row.get("pair_id").cloned().unwrap_or(Value::Null),
                "pair_type": row.get("pair_type").cloned().unwrap_or(Value::Null),
                "business_ip": row.get("business_ip").cloned().unwrap_or(Value::Null),
                "liberty": row.get("liberty").cloned().unwrap_or(Value::Null),
                "lef": row.get("lef").cloned().unwrap_or(Value::Null),
            })
        })
        .collect();
    norm_ignored.sort_by(|a, b| {
        a.get("pair_id")
            .and_then(Value::as_str)
            .unwrap_or("")
            .cmp(b.get("pair_id").and_then(Value::as_str).unwrap_or(""))
    });

    let payload = json!({
        "schema_version": VIEW_PAIRING_SCHEMA_VERSION,
        "confirmed_pairs": norm_confirmed,
        "ignored_pairs": norm_ignored,
    });
    Some(canonical_sha256_hex(&payload, CanonicalMode::CompactUtf8)[..16].to_string())
}
