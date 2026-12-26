use crate::error::{AgentError, Result};
use crate::sessions::append_jsonl_locked;
use chrono::Utc;
use qor_sources::layout::library_folder;
use qor_versions::{CanonicalMode, canonical_sha256_hex, lock_dir, write_json_atomic};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::fs;
use std::path::{Path, PathBuf};
use uuid::Uuid;

pub const PROPOSAL_SCHEMA_VERSION: &str = "decision_proposal.v1";

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ProposalKind {
    LibraryConfig,
    IpPartitionRule,
    ViewPairingHint,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DecisionProposal {
    pub schema_version: String,
    pub proposal_id: String,
    pub kind: ProposalKind,
    pub target_path: String,
    pub vendor: Option<String>,
    pub library: Option<String>,
    pub rationale: String,
    pub patch: Value,
    pub expected_base_sha256: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProposalPreview {
    pub proposal_id: String,
    pub kind: ProposalKind,
    pub target_path: String,
    pub current_sha256: String,
    pub proposed_sha256: String,
    pub changed: bool,
    pub merged_preview: Value,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProposalApplyResult {
    pub proposal_id: String,
    pub target_path: String,
    pub previous_sha256: String,
    pub new_sha256: String,
    pub audit_log_path: String,
}

/// Hard security guardrail: an AI proposal MUST NEVER mutate source code,
/// RAW/Formal trees, or human acceptance pointers (`accepted_effective*`).
pub fn assert_target_allowed(target_rel: &str) -> Result<()> {
    let norm = target_rel.trim().replace('\\', "/").to_lowercase();
    if norm.is_empty() || norm.starts_with('/') || norm.contains("..") {
        return Err(AgentError::ForbiddenTarget(format!(
            "target must be a safe relative path under work root: {target_rel}"
        )));
    }
    const FORBIDDEN_TOKENS: &[&str] = &[
        "accepted_effective",
        "acceptance_events",
        ".acceptance_pending",
        "src/",
        "rust/",
        "/raw/",
        "/formal/",
        "effective/rev_",
        "facts/",
    ];
    for tok in FORBIDDEN_TOKENS {
        if norm.contains(tok) {
            return Err(AgentError::ForbiddenTarget(format!(
                "AI decision proposals are strictly forbidden from modifying '{target_rel}' (matched '{tok}')"
            )));
        }
    }
    Ok(())
}

fn resolve_target_file(work_root: &Path, proposal: &DecisionProposal) -> Result<(PathBuf, PathBuf)> {
    assert_target_allowed(&proposal.target_path)?;
    match proposal.kind {
        ProposalKind::LibraryConfig => {
            if let (Some(v), Some(l)) = (proposal.vendor.as_deref(), proposal.library.as_deref()) {
                let folder = library_folder(work_root, v, l)?;
                Ok((
                    folder.join("config").join("library_overrides.json"),
                    folder.join("log").join("decision_events.jsonl"),
                ))
            } else {
                Ok((
                    work_root.join("config").join("agent_overrides.json"),
                    work_root.join("log").join("decision_events.jsonl"),
                ))
            }
        }
        ProposalKind::IpPartitionRule => {
            let v = proposal.vendor.as_deref().ok_or_else(|| {
                AgentError::InvalidArgument("vendor required for ip_partition_rule".to_string())
            })?;
            let l = proposal.library.as_deref().ok_or_else(|| {
                AgentError::InvalidArgument("library required for ip_partition_rule".to_string())
            })?;
            let folder = library_folder(work_root, v, l)?;
            Ok((
                folder.join("config").join("ip_partition_rules.json"),
                folder.join("log").join("decision_events.jsonl"),
            ))
        }
        ProposalKind::ViewPairingHint => {
            let v = proposal.vendor.as_deref().ok_or_else(|| {
                AgentError::InvalidArgument("vendor required for view_pairing_hint".to_string())
            })?;
            let l = proposal.library.as_deref().ok_or_else(|| {
                AgentError::InvalidArgument("library required for view_pairing_hint".to_string())
            })?;
            let folder = library_folder(work_root, v, l)?;
            Ok((
                folder.join("config").join("view_pairing_hints.json"),
                folder.join("log").join("decision_events.jsonl"),
            ))
        }
    }
}

fn load_json_or_empty(path: &Path) -> Result<Value> {
    if !path.is_file() {
        return Ok(json!({}));
    }
    let raw = fs::read_to_string(path)?;
    Ok(serde_json::from_str(&raw)?)
}

fn shallow_merge_objects(base: &Value, patch: &Value) -> Result<Value> {
    let mut out = match base {
        Value::Object(map) => map.clone(),
        _ => serde_json::Map::new(),
    };
    let patch_map = patch.as_object().ok_or_else(|| {
        AgentError::InvalidArgument("proposal.patch must be a JSON object".to_string())
    })?;
    for (k, v) in patch_map {
        if v.is_null() {
            out.remove(k);
        } else {
            out.insert(k.clone(), v.clone());
        }
    }
    Ok(Value::Object(out))
}

pub fn preview_proposal(work_root: &Path, proposal: &DecisionProposal) -> Result<ProposalPreview> {
    let (target_file, _) = resolve_target_file(work_root, proposal)?;
    let current = load_json_or_empty(&target_file)?;
    let current_sha = canonical_sha256_hex(&current, CanonicalMode::CompactUtf8);
    if let Some(expected) = proposal.expected_base_sha256.as_deref() {
        if !expected.is_empty() && expected != current_sha {
            return Err(AgentError::CasConflict(format!(
                "expected base sha256 {expected}, found {current_sha}"
            )));
        }
    }
    let merged = shallow_merge_objects(&current, &proposal.patch)?;
    let proposed_sha = canonical_sha256_hex(&merged, CanonicalMode::CompactUtf8);
    Ok(ProposalPreview {
        proposal_id: if proposal.proposal_id.is_empty() {
            format!("prop_{}", Uuid::new_v4().simple())
        } else {
            proposal.proposal_id.clone()
        },
        kind: proposal.kind,
        target_path: target_file.to_string_lossy().to_string(),
        changed: current_sha != proposed_sha,
        current_sha256: current_sha,
        proposed_sha256: proposed_sha,
        merged_preview: merged,
    })
}

pub fn apply_proposal(
    work_root: &Path,
    proposal: &DecisionProposal,
    approved_by: &str,
) -> Result<ProposalApplyResult> {
    if approved_by.trim().is_empty() {
        return Err(AgentError::InvalidArgument(
            "approved_by is required to apply a decision proposal".to_string(),
        ));
    }
    let (target_file, audit_log) = resolve_target_file(work_root, proposal)?;
    let parent = target_file.parent().expect("target file has parent");
    fs::create_dir_all(parent)?;
    let _guard = lock_dir(parent)?;

    let current = load_json_or_empty(&target_file)?;
    let current_sha = canonical_sha256_hex(&current, CanonicalMode::CompactUtf8);
    let expected = proposal.expected_base_sha256.as_deref().ok_or_else(|| {
        AgentError::CasConflict("expected_base_sha256 is required for CAS apply".to_string())
    })?;
    if expected != current_sha {
        return Err(AgentError::CasConflict(format!(
            "CAS mismatch: expected {expected}, actual {current_sha}"
        )));
    }

    let merged = shallow_merge_objects(&current, &proposal.patch)?;
    let new_sha = canonical_sha256_hex(&merged, CanonicalMode::CompactUtf8);
    write_json_atomic(&target_file, &merged, false)?;

    let event = json!({
        "schema_version": PROPOSAL_SCHEMA_VERSION,
        "event_id": format!("dec_{}", Uuid::new_v4().simple()),
        "applied_at": Utc::now().format("%Y-%m-%dT%H:%M:%SZ").to_string(),
        "proposal_id": proposal.proposal_id,
        "kind": proposal.kind,
        "approved_by": approved_by.trim(),
        "rationale": proposal.rationale,
        "target_path": target_file.to_string_lossy(),
        "previous_sha256": current_sha,
        "new_sha256": new_sha,
    });
    append_jsonl_locked(&audit_log, &event)?;

    Ok(ProposalApplyResult {
        proposal_id: proposal.proposal_id.clone(),
        target_path: target_file.to_string_lossy().to_string(),
        previous_sha256: current_sha,
        new_sha256: new_sha,
        audit_log_path: audit_log.to_string_lossy().to_string(),
    })
}
