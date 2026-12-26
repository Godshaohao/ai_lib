//! Shared read-only work configuration reader (Layer 1, zero upward dependencies).

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Component, Path, PathBuf};

use qor_versions::{is_symlink, read_json_readonly};
use serde_json::{Map, Value};

use crate::error::{Result, SourcesError};

pub fn load_work_config(work: &Path, strict: bool) -> Result<Map<String, Value>> {
    let path = work.join("path_sources.json");
    if is_symlink(&path) {
        return Err(SourcesError::Invalid("来源配置不能为软链接".into()));
    }
    if !path.exists() {
        return Ok(Map::new());
    }
    let doc = read_json_readonly(&path, if strict { Some("path_sources") } else { None })?;
    let Some(obj) = doc.as_object() else {
        return Err(SourcesError::Invalid("来源配置格式无效".into()));
    };
    if let Some(libs) = obj.get("libraries")
        && !libs.is_object()
    {
        return Err(SourcesError::Invalid("来源配置格式无效".into()));
    }
    Ok(obj.clone())
}

pub fn raw_root_values(config: &Map<String, Value>) -> Vec<PathBuf> {
    let val = config.get("raw_roots").or_else(|| config.get("raw_root"));
    match val {
        Some(Value::String(s)) if !s.trim().is_empty() => vec![PathBuf::from(s)],
        Some(Value::Array(arr)) => arr
            .iter()
            .filter_map(|v| v.as_str())
            .filter(|s| !s.trim().is_empty())
            .map(PathBuf::from)
            .collect(),
        _ => Vec::new(),
    }
}

pub fn formal_exclusion_paths(val: Option<&Value>) -> Result<Vec<String>> {
    let Some(v) = val else {
        return Ok(Vec::new());
    };
    let Some(arr) = v.as_array() else {
        return Err(SourcesError::Invalid(
            "formal_excluded_paths 必须是 NL 相对路径数组".into(),
        ));
    };
    let mut result = BTreeSet::new();
    for entry in arr {
        let Some(s) = entry.as_str() else {
            return Err(SourcesError::Invalid(
                "formal_excluded_paths 需要非空路径".into(),
            ));
        };
        if s.trim().is_empty() {
            return Err(SourcesError::Invalid(
                "formal_excluded_paths 需要非空路径".into(),
            ));
        }
        let p = Path::new(s);
        let has_parent = p.components().any(|c| matches!(c, Component::ParentDir));
        if p.is_absolute() || has_parent || s.contains('\\') || s == "." || s == "IP" {
            return Err(SourcesError::Invalid(format!(
                "无效的 Formal 排除路径: {s}"
            )));
        }
        let normalized: Vec<&str> = p
            .components()
            .filter_map(|c| match c {
                Component::Normal(os) => os.to_str(),
                _ => None,
            })
            .collect();
        let posix = normalized.join("/");
        if posix.is_empty() || posix == "." || posix == "IP" {
            return Err(SourcesError::Invalid(format!(
                "无效的 Formal 排除路径: {s}"
            )));
        }
        result.insert(posix);
    }
    Ok(result.into_iter().collect())
}

pub fn read_registration_times(
    work: &Path,
    vendor: &str,
    library: &str,
) -> Result<BTreeMap<String, String>> {
    let config = load_work_config(work, false)?;
    if let Some(libs) = config.get("libraries").and_then(Value::as_object)
        && let Some(vmap) = libs.get(vendor).and_then(Value::as_object)
        && let Some(settings) = vmap.get(library)
    {
        let Some(sobj) = settings.as_object() else {
            return Err(SourcesError::Invalid("库配置格式无效".into()));
        };
        if let Some(times_val) = sobj.get("version_registration_times") {
            let Some(tmap) = times_val.as_object() else {
                return Err(SourcesError::Invalid("用户登记时间配置无效".into()));
            };
            let mut out = BTreeMap::new();
            for (k, v) in tmap {
                let Some(s) = v.as_str() else {
                    return Err(SourcesError::Invalid("用户登记时间配置无效".into()));
                };
                out.insert(k.clone(), s.to_string());
            }
            return Ok(out);
        }
    }

    // Compatibility fallback for historical scan_sources.json
    let old = work.join("scan_sources.json");
    if !old.exists() {
        return Ok(BTreeMap::new());
    }
    if is_symlink(&old) {
        return Err(SourcesError::Invalid("来源配置不能为软链接".into()));
    }
    let raw = fs::read_to_string(&old).map_err(|e| SourcesError::Io {
        context: format!("读取 {}", old.display()),
        source: e,
    })?;
    let data: Value = serde_json::from_str(&raw).map_err(|e| SourcesError::Json {
        context: format!("解析 {}", old.display()),
        source: e,
    })?;
    let rows: Vec<&Value> = data
        .get("sources")
        .and_then(Value::as_array)
        .map(|arr| {
            arr.iter()
                .filter(|x| {
                    x.get("vendor_id").and_then(Value::as_str) == Some(vendor)
                        && x.get("source_library_id").and_then(Value::as_str) == Some(library)
                })
                .collect()
        })
        .unwrap_or_default();
    if rows.len() > 1 {
        return Err(SourcesError::Invalid("来源配置不唯一".into()));
    }
    let mut out = BTreeMap::new();
    if let Some(row) = rows.first()
        && let Some(tmap) = row
            .get("version_registration_times")
            .and_then(Value::as_object)
    {
        for (k, v) in tmap {
            if let Some(s) = v.as_str() {
                out.insert(k.clone(), s.to_string());
            }
        }
    }
    Ok(out)
}
