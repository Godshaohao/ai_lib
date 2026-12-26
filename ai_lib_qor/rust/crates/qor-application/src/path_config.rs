//! Three-bucket strongly typed workspace & library configuration (`SourceScopeConfig`,
//! `CheckPolicyConfig`, `RuntimeConfig`) with 100% Python-compatible policy digests.

use std::collections::{BTreeMap, HashMap};
use std::path::Path;

use qor_sources::config_reader::{load_work_config, read_registration_times};
use qor_versions::{CanonicalMode, canonical_sha256_hex};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};

use crate::error::Result;
use crate::file_identity::PathNormPolicy;

/// Bucket 1: Source Scope (external read-only directories, symlinks, exclusions, view extensions).
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct SourceScopeConfig {
    pub raw_roots: Vec<String>,
    pub raw_link_roots: Vec<String>,
    pub nl_root: Option<String>,
    pub nl_version: Option<String>,
    pub ignore_patterns: Vec<String>,
    pub formal_excluded_paths: Vec<String>,
    pub view_extensions: BTreeMap<String, String>,
}

/// Bucket 2: Check Policy (all quality-policy settings aggregated so no field can bypass invalidation).
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct CheckPolicyConfig {
    pub effective_scope: String,
    pub effective_exclude_patterns: Vec<String>,
    pub effective_init_policy: String,
    pub path_normalization: PathNormPolicy,
    pub skip_parse_views: Vec<String>,
    pub check_plugins: Vec<String>,
    pub check_plugin_params: HashMap<String, Value>,
    pub pvt_rc_custom_rules: Option<Value>,
}

impl Default for CheckPolicyConfig {
    fn default() -> Self {
        Self {
            effective_scope: "auto".to_string(),
            effective_exclude_patterns: Vec::new(),
            effective_init_policy: "delivery_first".to_string(),
            path_normalization: PathNormPolicy::default(),
            skip_parse_views: Vec::new(),
            check_plugins: Vec::new(),
            check_plugin_params: HashMap::new(),
            pvt_rc_custom_rules: None,
        }
    }
}

/// Bucket 3: Runtime / Workbench settings (never affects business identity or quality verdict).
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct RuntimeConfig {
    pub max_workers: usize,
    pub trust_raw_stat_for_formal: bool,
}

impl Default for RuntimeConfig {
    fn default() -> Self {
        Self {
            max_workers: 4,
            trust_raw_stat_for_formal: false,
        }
    }
}

fn lib_settings<'a>(
    cfg: &'a Map<String, Value>,
    vendor: &str,
    library: &str,
) -> Option<&'a Map<String, Value>> {
    cfg.get("libraries")?
        .as_object()?
        .get(vendor)?
        .as_object()?
        .get(library)?
        .as_object()
}

pub fn effective_path_normalization(
    work: &Path,
    vendor: &str,
    library: &str,
) -> Result<PathNormPolicy> {
    let cfg = load_work_config(work, false)?;
    let raw = lib_settings(&cfg, vendor, library)
        .and_then(|s| s.get("path_normalization"))
        .or_else(|| cfg.get("path_normalization"));
    Ok(PathNormPolicy::from_value(raw))
}

pub fn effective_scope_policy(work: &Path, vendor: &str, library: &str) -> Result<String> {
    let cfg = load_work_config(work, false)?;
    let raw = lib_settings(&cfg, vendor, library)
        .and_then(|s| s.get("effective_scope"))
        .and_then(Value::as_str)
        .or_else(|| cfg.get("effective_scope").and_then(Value::as_str))
        .unwrap_or("auto");
    let mode = raw.trim().to_lowercase();
    match mode.as_str() {
        "auto" | "formal_manifest" | "technical_only" | "all_files" => Ok(mode),
        _ => Ok("auto".to_string()),
    }
}

pub fn effective_exclude_patterns(work: &Path, vendor: &str, library: &str) -> Result<Vec<String>> {
    let cfg = load_work_config(work, false)?;
    let mut out = Vec::new();
    for arr in [
        cfg.get("effective_exclude_patterns").and_then(Value::as_array),
        lib_settings(&cfg, vendor, library)
            .and_then(|s| s.get("effective_exclude_patterns"))
            .and_then(Value::as_array),
    ]
    .into_iter()
    .flatten()
    {
        for item in arr {
            if let Some(s) = item.as_str() {
                let clean = s.trim().to_string();
                if !clean.is_empty() && !out.contains(&clean) {
                    out.push(clean);
                }
            }
        }
    }
    Ok(out)
}

pub fn effective_init_policy(work: &Path, vendor: &str, library: &str) -> Result<String> {
    let cfg = load_work_config(work, false)?;
    let raw = lib_settings(&cfg, vendor, library)
        .and_then(|s| s.get("effective_init_policy"))
        .and_then(Value::as_str)
        .or_else(|| cfg.get("effective_init_policy").and_then(Value::as_str))
        .unwrap_or("delivery_first");
    let mode = raw.trim().to_lowercase();
    if mode == "formal_seed" {
        Ok(mode)
    } else {
        Ok("delivery_first".to_string())
    }
}

pub fn load_library_check_policy(
    work: &Path,
    vendor: &str,
    library: &str,
) -> Result<CheckPolicyConfig> {
    let cfg = load_work_config(work, false)?;
    let lset = lib_settings(&cfg, vendor, library);

    let skip_parse_views: Vec<String> = lset
        .and_then(|s| s.get("skip_parse_views"))
        .or_else(|| cfg.get("skip_parse_views"))
        .and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .filter_map(Value::as_str)
                .map(|s| s.trim().to_uppercase())
                .filter(|s| !s.is_empty())
                .collect()
        })
        .unwrap_or_default();

    let check_plugins: Vec<String> = lset
        .and_then(|s| s.get("check_plugins"))
        .or_else(|| cfg.get("check_plugins"))
        .and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .filter_map(Value::as_str)
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty())
                .collect()
        })
        .unwrap_or_default();

    let mut check_plugin_params = HashMap::new();
    for src in [
        cfg.get("check_plugin_params").and_then(Value::as_object),
        lset.and_then(|s| s.get("check_plugin_params"))
            .and_then(Value::as_object),
    ]
    .into_iter()
    .flatten()
    {
        for (k, v) in src {
            check_plugin_params.insert(k.clone(), v.clone());
        }
    }

    let pvt_rc_custom_rules = cfg.get("pvt_rc_custom_rules").cloned();

    Ok(CheckPolicyConfig {
        effective_scope: effective_scope_policy(work, vendor, library)?,
        effective_exclude_patterns: effective_exclude_patterns(work, vendor, library)?,
        effective_init_policy: effective_init_policy(work, vendor, library)?,
        path_normalization: effective_path_normalization(work, vendor, library)?,
        skip_parse_views,
        check_plugins,
        check_plugin_params,
        pvt_rc_custom_rules,
    })
}

/// 100% Python-compatible `file_index_manifest.v2` policy digests (`minimal_file_index.py:176-198`).
pub fn effective_scope_digest(work: &Path, vendor: &str, library: &str) -> String {
    let payload = match (
        effective_scope_policy(work, vendor, library),
        effective_exclude_patterns(work, vendor, library),
    ) {
        (Ok(scope), Ok(exclude_patterns)) => json!({
            "scope": scope,
            "exclude_patterns": exclude_patterns,
        }),
        _ => json!({}),
    };
    canonical_sha256_hex(&payload, CanonicalMode::CompactUtf8)
}

pub fn path_normalization_digest(work: &Path, vendor: &str, library: &str) -> String {
    let payload = match effective_path_normalization(work, vendor, library) {
        Ok(pol) => json!(pol),
        Err(_) => json!({}),
    };
    canonical_sha256_hex(&payload, CanonicalMode::CompactUtf8)
}

pub fn registration_times_digest(work: &Path, vendor: &str, library: &str) -> String {
    let payload = match read_registration_times(work, vendor, library) {
        Ok(times) => json!(times),
        Err(_) => json!({}),
    };
    canonical_sha256_hex(&payload, CanonicalMode::CompactUtf8)
}
