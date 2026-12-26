//! L2 Effective Version state machine (single-track & multi-track business IP):
//! - Authoritative `effective_operations[__<ip>].tsv` `watermark=[...]` tracking
//! - Orthogonal Axis-A scope admission + Axis-B delivery-first evolution
//! - Schema-validated immutable `effective_<lib>[__<ip>]_NNN.json` + atomic `latest_effective[__<ip>].json`

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};

use once_cell::sync::Lazy;
use qor_sources::config_reader::read_registration_times;
use qor_sources::layout::{archive_files, is_safe_name, library_folder, log_file, storage_dir};
use qor_sources::minimal_delivery::{is_delivery_minimal, order_deliveries};
use qor_sources::raw_paths::{format_tsv_row, parse_tsv_row};
use qor_sources::timestamps::utc_text;
use qor_versions::{
    CanonicalMode, is_symlink, lock_dir, read_json_readonly, to_canonical_json, update_pointer,
    validate_schema, write_json_atomic,
};
use regex::Regex;
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};

use crate::error::{AppError, Result};
use crate::effective_composition::{FileChoice, PackageKind, load_composition_plan};
use crate::file_identity::{
    analyze_delivery_identities, can_basename_relocate, delivery_views_from_value,
    format_logical_key, is_in_effective_scope,
};
use crate::path_config::{
    effective_exclude_patterns, effective_path_normalization, effective_scope_policy,
};

static WATERMARK_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"watermark=(\[[^\]]*\])").unwrap());

pub fn norm_business_ip(business_ip: Option<&str>) -> Result<Option<String>> {
    let Some(raw) = business_ip else {
        return Ok(None);
    };
    let s = raw.trim();
    if s.is_empty() {
        return Ok(None);
    }
    if !is_safe_name(s) || s.contains("__") {
        return Err(AppError::Invalid(format!("业务 IP 标识不安全: {s}")));
    }
    Ok(Some(s.to_string()))
}

pub fn effective_stem(library: &str, business_ip: Option<&str>) -> String {
    match business_ip {
        Some(ip) => format!("effective_{library}__{ip}"),
        None => format!("effective_{library}"),
    }
}

pub fn latest_effective_pointer(business_ip: Option<&str>) -> String {
    match business_ip {
        Some(ip) => format!("latest_effective__{ip}.json"),
        None => "latest_effective.json".to_string(),
    }
}

pub fn audit_filename(business_ip: Option<&str>) -> String {
    match business_ip {
        Some(ip) => format!("effective_operations__{ip}.tsv"),
        None => "effective_operations.tsv".to_string(),
    }
}

pub fn load_deliveries(folder: &Path, vendor: &str, library: &str) -> Result<BTreeMap<String, Value>> {
    let mut out = BTreeMap::new();
    for p in archive_files(folder, "delivery", "delivery_*.json")? {
        if is_symlink(&p) {
            return Err(AppError::Invalid("交付文件不能是链接".into()));
        }
        let val = read_json_readonly(&p, Some("delivery_minimal"))?;
        if !is_delivery_minimal(&val) {
            return Err(AppError::Invalid("交付记录格式无效".into()));
        }
        if val.get("vendor").and_then(Value::as_str) != Some(vendor)
            || val.get("library").and_then(Value::as_str) != Some(library)
        {
            return Err(AppError::Invalid("交付归属不一致".into()));
        }
        let ver = val["version"].as_str().unwrap().to_string();
        if out.contains_key(&ver) {
            return Err(AppError::Invalid(format!("存在重复版本交付: {ver}")));
        }
        out.insert(ver, (*val).clone());
    }
    Ok(out)
}

/// Load ordered effective history `(rev_num, path, Value)` for a library (or track).
pub fn load_effective_history(
    folder: &Path,
    library: &str,
    business_ip: Option<&str>,
) -> Result<Vec<(usize, PathBuf, Value)>> {
    let ip = norm_business_ip(business_ip)?;
    let stem = effective_stem(library, ip.as_deref());
    let rx = Regex::new(&format!(r"^{}_(\d+)\.json$", regex::escape(&stem))).unwrap();
    let pattern = format!("{stem}_*.json");

    let mut rows = Vec::new();
    for p in archive_files(folder, "effective", &pattern)? {
        if is_symlink(&p) {
            return Err(AppError::Invalid("有效版本文件不能为软链接".into()));
        }
        let Some(fname) = p.file_name().and_then(|s| s.to_str()) else {
            continue;
        };
        let Some(caps) = rx.captures(fname) else {
            continue;
        };
        let num: usize = caps[1].parse().unwrap_or(0);
        let val = read_json_readonly(&p, Some("effective_path"))?;
        rows.push((num, p, (*val).clone()));
    }
    rows.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));
    Ok(rows)
}

/// Authoritatively derive evaluated delivery versions from `effective_operations[__<ip>].tsv` `watermark=[...]`.
pub fn derive_processed_versions(folder: &Path, business_ip: Option<&str>) -> Result<BTreeSet<String>> {
    let ip = norm_business_ip(business_ip)?;
    let audit_path = log_file(folder, &audit_filename(ip.as_deref()))?;
    if is_symlink(&audit_path) {
        return Err(AppError::Invalid("操作审计不能为软链接".into()));
    }
    let mut derived = BTreeSet::new();
    if !audit_path.is_file() {
        return Ok(derived);
    }
    let raw = fs::read_to_string(&audit_path).map_err(|e| AppError::Io {
        context: format!("读取操作审计 {}", audit_path.display()),
        source: e,
    })?;
    let mut lines = raw.lines();
    let Some(header_line) = lines.next() else {
        return Ok(derived);
    };
    let headers = parse_tsv_row(header_line);
    let col = |name: &str| headers.iter().position(|h| h == name);
    let idx_action = col("action");
    let idx_status = col("status");
    let idx_detail = col("detail");
    let idx_changes = col("changes");

    for line in lines {
        if line.is_empty() {
            continue;
        }
        let row = parse_tsv_row(line);
        let status = idx_status
            .and_then(|i| row.get(i))
            .map(|s| s.trim().to_uppercase())
            .unwrap_or_default();
        if !matches!(
            status.as_str(),
            "PUBLISHED" | "PUBLISHED_INDEX_STALE" | "RECOVERED"
        ) {
            continue;
        }
        let action = idx_action
            .and_then(|i| row.get(i))
            .map(|s| s.trim().to_uppercase())
            .unwrap_or_default();
        if matches!(action.as_str(), "INITIALIZE" | "INITIALIZE_FORMAL") {
            continue;
        }
        let detail = idx_detail.and_then(|i| row.get(i)).map(String::as_str).unwrap_or("");
        if let Some(caps) = WATERMARK_RE.captures(detail)
            && let Ok(Value::Array(arr)) = serde_json::from_str::<Value>(&caps[1])
        {
            for v in arr.iter().filter_map(Value::as_str) {
                derived.insert(v.to_string());
            }
            continue;
        }
        if matches!(
            action.as_str(),
            "INITIALIZE_DELIVERY" | "AUTO_UPDATE" | "AUTO_ACK"
        ) && let Some(chg_txt) = idx_changes.and_then(|i| row.get(i))
            && let Ok(Value::Array(arr)) = serde_json::from_str::<Value>(chg_txt)
        {
            for item in arr {
                if let Some(after) = item.get("after").and_then(Value::as_str) {
                    derived.insert(after.to_string());
                }
            }
        }
    }
    Ok(derived)
}

fn append_audit_row(
    folder: &Path,
    business_ip: Option<&str>,
    action: &str,
    parent: Option<&str>,
    revision: &str,
    status: &str,
    changes: &Value,
    detail: &str,
    watermark: &[String],
) -> Result<()> {
    let audit_path = log_file(folder, &audit_filename(business_ip))?;
    if is_symlink(&audit_path) {
        return Err(AppError::Invalid("操作审计不能为软链接".into()));
    }
    let need_header = !audit_path.is_file() || fs::metadata(&audit_path).map(|m| m.len() == 0).unwrap_or(true);
    let mut f = OpenOptions::new()
        .create(true)
        .append(true)
        .open(&audit_path)
        .map_err(|e| AppError::Io {
            context: format!("打开 {}", audit_path.display()),
            source: e,
        })?;
    if need_header {
        let hdr = format_tsv_row(&[
            "operation".into(),
            "at".into(),
            "actor".into(),
            "action".into(),
            "parent".into(),
            "revision".into(),
            "status".into(),
            "changes".into(),
            "detail".into(),
        ]);
        f.write_all(hdr.as_bytes()).map_err(|e| AppError::Io {
            context: format!("写入表头 {}", audit_path.display()),
            source: e,
        })?;
    }

    let wm_sorted: BTreeSet<String> = watermark.iter().cloned().collect();
    let full_detail = if wm_sorted.is_empty() {
        detail.to_string()
    } else {
        let tag = format!(
            "watermark={}",
            to_canonical_json(&json!(wm_sorted.into_iter().collect::<Vec<_>>()), CanonicalMode::CompactUtf8)
        );
        if detail.is_empty() {
            tag
        } else {
            format!("{detail}; {tag}")
        }
    };

    let row = format_tsv_row(&[
        uuid::Uuid::new_v4().simple().to_string(),
        utc_text(None),
        "rust_auto".to_string(),
        action.to_string(),
        parent.unwrap_or("").to_string(),
        revision.to_string(),
        status.to_string(),
        to_canonical_json(changes, CanonicalMode::CompactUtf8),
        full_detail,
    ]);
    f.write_all(row.as_bytes()).map_err(|e| AppError::Io {
        context: format!("写入审计 {}", audit_path.display()),
        source: e,
    })?;
    f.flush().and_then(|_| f.sync_all()).map_err(|e| AppError::Io {
        context: format!("fsync {}", audit_path.display()),
        source: e,
    })?;
    Ok(())
}

/// Flatten `effective["views"]` into `(view, rel_path) -> version`.
pub fn flatten_effective_views(effective: &Value) -> BTreeMap<(String, String), String> {
    let mut out = BTreeMap::new();
    if let Some(views) = effective.get("views").and_then(Value::as_object) {
        for (view, versions) in views {
            if let Some(vmap) = versions.as_object() {
                for (ver, paths) in vmap {
                    if let Some(arr) = paths.as_array() {
                        for p in arr.iter().filter_map(Value::as_str) {
                            out.insert((view.clone(), p.to_string()), ver.clone());
                        }
                    }
                }
            }
        }
    }
    out
}

fn unflatten_effective_views(flat: &BTreeMap<(String, String), String>) -> Value {
    let mut views: BTreeMap<String, BTreeMap<String, Vec<String>>> = BTreeMap::new();
    for ((view, path), ver) in flat {
        views
            .entry(view.clone())
            .or_default()
            .entry(ver.clone())
            .or_default()
            .push(path.clone());
    }
    for vmap in views.values_mut() {
        for paths in vmap.values_mut() {
            paths.sort();
            paths.dedup();
        }
    }
    json!(views)
}

/// Auto-initialize (`rev_0001`) or fold-evolve L2 Effective revisions along ordered L1 deliveries,
/// preserving exact `effective_path.schema.json`, `watermark=[...]` auditability, and relocation tracking.
pub fn auto_evolve_effective(
    work: &Path,
    vendor: &str,
    library: &str,
    business_ip: Option<&str>,
) -> Result<Value> {
    let ip = norm_business_ip(business_ip)?;
    let folder = library_folder(work, vendor, library)?;
    let _lock = lock_dir(&folder)?;

    let deliveries_map = load_deliveries(&folder, vendor, library)?;
    if deliveries_map.is_empty() {
        return Err(AppError::Invalid("没有来源交付".into()));
    }
    let times = read_registration_times(work, vendor, library)?;
    let mut ordered = order_deliveries(
        &deliveries_map.values().cloned().collect::<Vec<_>>(),
        &times,
    )?;
    let organizer_path = folder.join("config/delivery_organizer.json");
    if is_symlink(&organizer_path) || is_symlink(&folder.join("config")) {
        return Err(AppError::Invalid("交付编排配置不能使用符号链接".into()));
    }
    let organizer = if organizer_path.is_file() {
        Some(read_json_readonly(&organizer_path, None)?)
    } else {
        None
    };
    let custom_order: Vec<String> = organizer.as_ref()
        .and_then(|o| o.get("custom_order"))
        .and_then(Value::as_array)
        .into_iter().flatten().filter_map(Value::as_str).map(ToString::to_string).collect();
    let excluded_versions: BTreeSet<String> = organizer.as_ref()
        .and_then(|o| o.get("excluded_versions"))
        .and_then(Value::as_array)
        .into_iter().flatten().filter_map(Value::as_str).map(ToString::to_string).collect();
    if !custom_order.is_empty() {
        let mut by_version: HashMap<String, Value> = ordered.drain(..)
            .map(|d| (d["version"].as_str().unwrap().to_string(), d)).collect();
        for version in &custom_order {
            if let Some(d) = by_version.remove(version) {
                ordered.push(d);
            }
        }
        let remaining = order_deliveries(&by_version.into_values().collect::<Vec<_>>(), &times)?;
        ordered.extend(remaining);
    }

    // Multi-business-IP track filtering from `ip_partition.json` when `ip` is specified.
    let mut track_file_filter: HashMap<String, BTreeSet<(String, String)>> = HashMap::new();
    let mut ip_track_digest_seed: Option<Value> = None;
    if let Some(ip_str) = ip.as_deref() {
        let part_path = folder.join("ip_partition.json");
        if is_symlink(&part_path) {
            return Err(AppError::Invalid("业务 IP 分轨配置不能使用符号链接".into()));
        }
        if part_path.is_file() {
            let part_doc = read_json_readonly(&part_path, None)?;
            if let Some(track) = part_doc
                .get("tracks")
                .and_then(Value::as_object)
                .and_then(|t| t.get(ip_str))
            {
                let track_vers: BTreeSet<String> = track
                    .get("versions")
                    .and_then(Value::as_array)
                    .into_iter()
                    .flatten()
                    .filter_map(Value::as_str)
                    .map(ToString::to_string)
                    .collect();
                if !track_vers.is_empty() {
                    ordered.retain(|d| {
                        d.get("version")
                            .and_then(Value::as_str)
                            .is_some_and(|v| track_vers.contains(v))
                    });
                }
                // Optional per-version file assignments: either `track.file_assignments[ver] = ["VIEW:path"]`
                // or `part_doc.file_assignments[ver] = { "VIEW:path": ["ip1", ...] }`.
                if let Some(fa_obj) = track.get("file_assignments").and_then(Value::as_object) {
                    for (ver, arr) in fa_obj {
                        if let Some(list) = arr.as_array() {
                            let mut set = BTreeSet::new();
                            for item in list {
                                if let Some(s) = item.as_str() {
                                    if let Some((vw, p)) = s.split_once(':') {
                                        set.insert((vw.to_string(), p.to_string()));
                                    }
                                } else if let (Some(vw), Some(p)) = (
                                    item.get("view").and_then(Value::as_str),
                                    item.get("path").and_then(Value::as_str),
                                ) {
                                    set.insert((vw.to_string(), p.to_string()));
                                }
                            }
                            if !set.is_empty() {
                                track_file_filter.insert(ver.clone(), set);
                            }
                        }
                    }
                }
                if track_file_filter.is_empty() {
                    if let Some(fa_root) = part_doc.get("file_assignments").and_then(Value::as_object) {
                        for (ver, fmap) in fa_root {
                            if let Some(m) = fmap.as_object() {
                                let mut set = BTreeSet::new();
                                for (k, ips_v) in m {
                                    let assigned = ips_v
                                        .as_array()
                                        .map(|a| a.iter().any(|x| x.as_str() == Some(ip_str)))
                                        .unwrap_or(false);
                                    if assigned {
                                        if let Some((vw, p)) = k.split_once(':') {
                                            set.insert((vw.to_string(), p.to_string()));
                                        }
                                    }
                                }
                                if !set.is_empty() {
                                    track_file_filter.insert(ver.clone(), set);
                                }
                            }
                        }
                    }
                }
                ip_track_digest_seed = Some(json!({
                    "ip": ip_str,
                    "versions": track_vers,
                    "file_filter": track_file_filter.iter().map(|(k, s)| (k, s.iter().collect::<Vec<_>>())).collect::<BTreeMap<_, _>>(),
                }));
            }
        }
    }

    // Never gate effective version evolution on Formal/NL manifest; always evolve cumulatively from RAW deliveries.
    let raw_scope = effective_scope_policy(work, vendor, library)?;
    let scope = if raw_scope == "formal_manifest" {
        "all_files".to_string()
    } else {
        raw_scope
    };
    let exclude_pats = effective_exclude_patterns(work, vendor, library)?;
    let norm_policy = effective_path_normalization(work, vendor, library)?;

    let history = load_effective_history(&folder, library, ip.as_deref())?;
    let mut processed = derive_processed_versions(&folder, ip.as_deref())?;
    let plan = load_composition_plan(work, vendor, library)?;
    let plan_digest = if plan.is_some()
        || !custom_order.is_empty()
        || !excluded_versions.is_empty()
        || ip_track_digest_seed.is_some()
    {
        let bytes = serde_json::to_vec(&json!({
            "plan": &plan,
            "order": &custom_order,
            "excluded": &excluded_versions,
            "ip_track": &ip_track_digest_seed,
        }))
        .map_err(|e| AppError::Invalid(format!("序列化有效版组建规则失败: {e}")))?;
        Some(format!("{:x}", Sha256::digest(bytes)))
    } else {
        None
    };
    let recompose = history.last().is_some_and(|(_, _, last)| {
        last.get("composition_digest").and_then(Value::as_str) != plan_digest.as_deref()
    });

    // Unprocessed deliveries in chronological / organizer order
    let pending: Vec<&Value> = ordered
        .iter()
        .filter(|d| recompose || !processed.contains(d["version"].as_str().unwrap()))
        .collect();

    if pending.is_empty() && !history.is_empty() {
        let last = &history.last().unwrap().2;
        return Ok(json!({
            "published": false,
            "revision": last["revision"],
            "reason": "UP_TO_DATE",
        }));
    }

    let (mut parent_rev, mut current_flat, mut next_num) = if let Some((last_num, _, last_doc)) =
        history.last()
    {
        (
            Some(last_doc["revision"].as_str().unwrap().to_string()),
            if recompose { BTreeMap::new() } else { flatten_effective_views(last_doc) },
            last_num + 1,
        )
    } else {
        (None, BTreeMap::new(), 1usize)
    };

    // Build identity lookup for current members' deliveries
    let mut id_cache: HashMap<String, BTreeMap<(String, String), String>> = HashMap::new();
    let get_ident = |ver: &str,
                     cache: &mut HashMap<String, BTreeMap<(String, String), String>>|
     -> BTreeMap<(String, String), String> {
        if let Some(hit) = cache.get(ver) {
            return hit.clone();
        }
        let map = deliveries_map
            .get(ver)
            .and_then(|d| d.get("views"))
            .map(|v| {
                let views = delivery_views_from_value(v);
                analyze_delivery_identities(&views, &norm_policy).by_rel
            })
            .unwrap_or_default();
        cache.insert(ver.to_string(), map.clone());
        map
    };

    let mut relocations: Vec<Value> = Vec::new();
    let mut change_items: Vec<Value> = Vec::new();
    let mut applied_versions: Vec<String> = Vec::new();
    let mut published_revisions: Vec<String> = Vec::new();
    let mut last_published_doc: Option<Value> = None;
    let mut last_published_fname = String::new();
    let mut chain: Vec<String> = if recompose {
        Vec::new()
    } else {
        history.last()
            .and_then(|(_, _, last)| last.get("applied_deliveries"))
            .and_then(Value::as_array)
            .map(|rows| rows.iter().filter_map(Value::as_str).map(ToString::to_string).collect())
            .unwrap_or_default()
    };
    let mut base_full: Option<String> = if recompose {
        None
    } else {
        history.last()
            .and_then(|(_, _, last)| last.get("base_full"))
            .and_then(Value::as_str)
            .map(ToString::to_string)
    };

    let eff_dir = storage_dir(&folder, "effective")?;
    let stem = effective_stem(library, ip.as_deref());
    let ptr_name = latest_effective_pointer(ip.as_deref());

    for delivery in &pending {
        let ver = delivery["version"].as_str().unwrap().to_string();
        let rule = plan.as_ref().and_then(|p| p.rules.get(&ver));
        if excluded_versions.contains(&ver) || rule.is_some_and(|r| r.excluded) {
            processed.insert(ver);
            continue;
        }
        let kind = rule.map(|r| r.kind).unwrap_or(if current_flat.is_empty() && chain.is_empty() {
            PackageKind::Full
        } else {
            PackageKind::Patch
        });
        if kind == PackageKind::Full {
            for ((view, path), old_ver) in &current_flat {
                change_items.push(json!({"view": view, "path": path, "before": old_ver, "after": null}));
            }
            current_flat.clear();
            chain.clear();
            base_full = Some(ver.clone());
        }
        chain.push(ver.clone());
        let excluded_files: BTreeSet<FileChoice> = rule
            .map(|r| r.excluded_files.iter().cloned().collect())
            .unwrap_or_default();
        let allowed_ip_files = track_file_filter.get(&ver);
        let views = delivery_views_from_value(&delivery["views"]);
        let d_ident = analyze_delivery_identities(&views, &norm_policy);
        id_cache.insert(ver.clone(), d_ident.by_rel.clone());

        // Map existing members by (view, canonical_path) and unique (view, basename)
        let mut by_canon: HashMap<(String, String), (String, String)> = HashMap::new();
        let mut by_basename: HashMap<(String, String), Vec<(String, String)>> = HashMap::new();
        for ((v, rel), old_ver) in &current_flat {
            let old_ident = get_ident(old_ver, &mut id_cache);
            let canon = old_ident
                .get(&(v.clone(), rel.clone()))
                .cloned()
                .unwrap_or_else(|| rel.clone());
            by_canon.insert((v.clone(), canon), (rel.clone(), old_ver.clone()));
            let bn = rel.rsplit('/').next().unwrap_or(rel).to_lowercase();
            by_basename
                .entry((v.clone(), bn))
                .or_default()
                .push((rel.clone(), old_ver.clone()));
        }

        for (view, paths) in &views {
            for rel in paths {
                if let Some(allowed) = allowed_ip_files
                    && !allowed.contains(&(view.clone(), rel.clone()))
                {
                    continue;
                }
                if excluded_files.contains(&FileChoice { view: view.clone(), path: rel.clone() }) {
                    continue;
                }
                let canon = d_ident
                    .by_rel
                    .get(&(view.clone(), rel.clone()))
                    .cloned()
                    .unwrap_or_else(|| rel.clone());

                // Pass 1: exact (view, rel) match
                if let Some(old_ver) = current_flat.get(&(view.clone(), rel.clone())).cloned() {
                    if old_ver != ver {
                        current_flat.insert((view.clone(), rel.clone()), ver.clone());
                        change_items.push(json!({"view": view, "path": rel, "before": old_ver, "after": ver}));
                    }
                    continue;
                }
                // Pass 2: canonical path relocation match
                if let Some((old_rel, old_ver)) = by_canon.get(&(view.clone(), canon.clone())) {
                    current_flat.remove(&(view.clone(), old_rel.clone()));
                    current_flat.insert((view.clone(), rel.clone()), ver.clone());
                    relocations.push(json!({
                        "view": view,
                        "logical_key": format_logical_key(view, &canon),
                        "from_version": old_ver,
                        "from_path": old_rel,
                        "to_version": ver,
                        "to_path": rel,
                    }));
                    change_items.push(json!({"view": view, "path": rel, "before": old_ver, "after": ver}));
                    continue;
                }
                // Pass 3: unique guarded basename relocation
                let bn = rel.rsplit('/').next().unwrap_or(rel).to_lowercase();
                if let Some(cands) = by_basename.get(&(view.clone(), bn))
                    && cands.len() == 1
                    && can_basename_relocate(&cands[0].0, rel)
                {
                    let (old_rel, old_ver) = &cands[0];
                    current_flat.remove(&(view.clone(), old_rel.clone()));
                    current_flat.insert((view.clone(), rel.clone()), ver.clone());
                    relocations.push(json!({
                        "view": view,
                        "logical_key": format_logical_key(view, &canon),
                        "from_version": old_ver,
                        "from_path": old_rel,
                        "to_version": ver,
                        "to_path": rel,
                    }));
                    change_items.push(json!({"view": view, "path": rel, "before": old_ver, "after": ver}));
                    continue;
                }
                // Pass 4: brand-new member admission (cumulative scope predicate, never gated by NL)
                if is_in_effective_scope(view, rel, Some(&canon), &scope, &exclude_pats) {
                    current_flat.insert((view.clone(), rel.clone()), ver.clone());
                    change_items.push(json!({"view": view, "path": rel, "before": null, "after": ver}));
                }
            }
        }
        applied_versions.push(ver.clone());
        processed.insert(ver.clone());

        // When NOT recomposing an already-evolved history, emit 1 cumulative effective revision per delivery
        // (N deliveries -> rev_0001 .. rev_000N).
        if !recompose {
            let mut snap_flat = current_flat.clone();
            if let Some(plan) = &plan {
                for file in &plan.excluded_members {
                    if let Some(old_ver) = snap_flat.remove(&(file.view.clone(), file.path.clone())) {
                        change_items.push(json!({"view": file.view, "path": file.path, "before": old_ver, "after": null}));
                    }
                }
            }
            let revision = format!("rev_{next_num:04}");
            let step_action = if parent_rev.is_none() { "INITIALIZE_DELIVERY" } else { "AUTO_UPDATE" };
            let mut doc = Map::new();
            doc.insert("vendor".into(), json!(vendor));
            doc.insert("library".into(), json!(library));
            if let Some(ip_str) = &ip {
                doc.insert("business_ip".into(), json!(ip_str));
                doc.insert("track_id".into(), json!(format!("{vendor}/{library}::{ip_str}")));
            }
            doc.insert("revision".into(), json!(revision));
            doc.insert("created_at".into(), json!(utc_text(None)));
            doc.insert("views".into(), unflatten_effective_views(&snap_flat));
            doc.insert("applied_deliveries".into(), json!(chain));
            if let Some(base) = &base_full {
                doc.insert("base_full".into(), json!(base));
            }
            if let Some(digest) = &plan_digest {
                doc.insert("composition_digest".into(), json!(digest));
            }
            if !relocations.is_empty() {
                doc.insert("relocations".into(), Value::Array(std::mem::take(&mut relocations)));
            }
            let doc_val = Value::Object(doc);
            validate_schema(&doc_val, "effective_path")?;

            let fname = format!("{stem}_{next_num:03}.json");
            let target = eff_dir.join(&fname);
            write_json_atomic(&target, &doc_val, true)?;
            update_pointer(&folder, &ptr_name, &format!("effective/{fname}"))?;

            let wm_list: Vec<String> = processed.iter().cloned().collect();
            append_audit_row(
                &folder,
                ip.as_deref(),
                step_action,
                parent_rev.as_deref(),
                &revision,
                "PUBLISHED",
                &Value::Array(std::mem::take(&mut change_items)),
                &format!("已演化交付版本 {ver} ({})", if kind == PackageKind::Full { "FULL" } else { "PATCH" }),
                &wm_list,
            )?;

            parent_rev = Some(revision.clone());
            published_revisions.push(revision);
            next_num += 1;
            last_published_fname = fname;
            last_published_doc = Some(doc_val);
        }
    }

    if !recompose {
        if let Some(doc_val) = last_published_doc {
            let revision = doc_val["revision"].as_str().unwrap_or("").to_string();
            return Ok(json!({
                "published": true,
                "revision": revision,
                "published_revisions": published_revisions,
                "file": format!("effective/{last_published_fname}"),
                "applied_versions": applied_versions,
                "member_count": current_flat.len(),
                "base_full": doc_val.get("base_full"),
                "applied_deliveries": doc_val.get("applied_deliveries"),
            }));
        } else {
            return Ok(json!({
                "published": false,
                "revision": parent_rev,
                "reason": "ALL_EXCLUDED",
            }));
        }
    }

    if let Some(plan) = &plan {
        for file in &plan.excluded_members {
            if let Some(old_ver) = current_flat.remove(&(file.view.clone(), file.path.clone())) {
                change_items.push(json!({"view": file.view, "path": file.path, "before": old_ver, "after": null}));
            }
        }
    }

    let revision = format!("rev_{next_num:04}");
    let mut doc = Map::new();
    doc.insert("vendor".into(), json!(vendor));
    doc.insert("library".into(), json!(library));
    if let Some(ip_str) = &ip {
        doc.insert("business_ip".into(), json!(ip_str));
        doc.insert("track_id".into(), json!(format!("{vendor}/{library}::{ip_str}")));
    }
    doc.insert("revision".into(), json!(revision));
    doc.insert("created_at".into(), json!(utc_text(None)));
    doc.insert("views".into(), unflatten_effective_views(&current_flat));
    doc.insert("applied_deliveries".into(), json!(chain));
    if let Some(base) = base_full {
        doc.insert("base_full".into(), json!(base));
    }
    if let Some(digest) = plan_digest {
        doc.insert("composition_digest".into(), json!(digest));
    }
    if !relocations.is_empty() {
        doc.insert("relocations".into(), Value::Array(relocations));
    }
    let doc_val = Value::Object(doc);
    validate_schema(&doc_val, "effective_path")?;

    let fname = format!("{stem}_{next_num:03}.json");
    let target = eff_dir.join(&fname);
    write_json_atomic(&target, &doc_val, true)?;
    update_pointer(&folder, &ptr_name, &format!("effective/{fname}"))?;

    let wm_list: Vec<String> = processed.into_iter().collect();
    append_audit_row(
        &folder,
        ip.as_deref(),
        "RECOMPOSE",
        parent_rev.as_deref(),
        &revision,
        "PUBLISHED",
        &Value::Array(change_items),
        &format!("已按新规则重组 {} 个交付版本", applied_versions.len()),
        &wm_list,
    )?;

    Ok(json!({
        "published": true,
        "revision": revision,
        "published_revisions": [revision],
        "file": format!("effective/{fname}"),
        "applied_versions": applied_versions,
        "member_count": current_flat.len(),
        "base_full": doc_val.get("base_full"),
        "applied_deliveries": doc_val.get("applied_deliveries"),
    }))
}

/// Pure read-only preview of what a candidate `CompositionPlan` will produce vs the current latest effective revision.
/// Never writes any files or mutates history.
pub fn preview_composition_plan(
    work: &Path,
    vendor: &str,
    library: &str,
    business_ip: Option<&str>,
    plan: &crate::effective_composition::CompositionPlan,
) -> Result<Value> {
    let ip = norm_business_ip(business_ip)?;
    let folder = library_folder(work, vendor, library)?;
    let deliveries_map = load_deliveries(&folder, vendor, library)?;
    if deliveries_map.is_empty() {
        return Err(AppError::Invalid("没有来源交付".into()));
    }
    let times = read_registration_times(work, vendor, library)?;
    let mut ordered = order_deliveries(
        &deliveries_map.values().cloned().collect::<Vec<_>>(),
        &times,
    )?;

    let organizer_path = folder.join("config/delivery_organizer.json");
    let organizer = if organizer_path.is_file() && !is_symlink(&organizer_path) {
        read_json_readonly(&organizer_path, None).ok()
    } else {
        None
    };
    let custom_order: Vec<String> = organizer
        .as_ref()
        .and_then(|o| o.get("custom_order"))
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .map(ToString::to_string)
        .collect();
    let excluded_versions: BTreeSet<String> = organizer
        .as_ref()
        .and_then(|o| o.get("excluded_versions"))
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .map(ToString::to_string)
        .collect();
    if !custom_order.is_empty() {
        let mut by_version: HashMap<String, Value> = ordered
            .drain(..)
            .map(|d| (d["version"].as_str().unwrap().to_string(), d))
            .collect();
        for version in &custom_order {
            if let Some(d) = by_version.remove(version) {
                ordered.push(d);
            }
        }
        let remaining = order_deliveries(&by_version.into_values().collect::<Vec<_>>(), &times)?;
        ordered.extend(remaining);
    }

    let mut track_file_filter: HashMap<String, BTreeSet<(String, String)>> = HashMap::new();
    if let Some(ip_str) = ip.as_deref() {
        let part_path = folder.join("ip_partition.json");
        if part_path.is_file() && !is_symlink(&part_path) {
            if let Ok(part_doc) = read_json_readonly(&part_path, None) {
                if let Some(track) = part_doc
                    .get("tracks")
                    .and_then(Value::as_object)
                    .and_then(|t| t.get(ip_str))
                {
                    let track_vers: BTreeSet<String> = track
                        .get("versions")
                        .and_then(Value::as_array)
                        .into_iter()
                        .flatten()
                        .filter_map(Value::as_str)
                        .map(ToString::to_string)
                        .collect();
                    if !track_vers.is_empty() {
                        ordered.retain(|d| {
                            d.get("version")
                                .and_then(Value::as_str)
                                .is_some_and(|v| track_vers.contains(v))
                        });
                    }
                    if let Some(fa_obj) = track.get("file_assignments").and_then(Value::as_object) {
                        for (ver, arr) in fa_obj {
                            if let Some(list) = arr.as_array() {
                                let mut set = BTreeSet::new();
                                for item in list {
                                    if let Some(s) = item.as_str()
                                        && let Some((vw, p)) = s.split_once(':')
                                    {
                                        set.insert((vw.to_string(), p.to_string()));
                                    }
                                }
                                if !set.is_empty() {
                                    track_file_filter.insert(ver.clone(), set);
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    let raw_scope = effective_scope_policy(work, vendor, library)?;
    let scope = if raw_scope == "formal_manifest" {
        "all_files".to_string()
    } else {
        raw_scope
    };
    let exclude_pats = effective_exclude_patterns(work, vendor, library)?;
    let norm_policy = effective_path_normalization(work, vendor, library)?;

    let history = load_effective_history(&folder, library, ip.as_deref())?;
    let current_rev = history
        .last()
        .and_then(|(_, _, d)| d.get("revision").and_then(Value::as_str))
        .map(ToString::to_string);
    let current_flat = history
        .last()
        .map(|(_, _, d)| flatten_effective_views(d))
        .unwrap_or_default();

    let mut id_cache: HashMap<String, BTreeMap<(String, String), String>> = HashMap::new();
    let get_ident = |ver: &str,
                     cache: &mut HashMap<String, BTreeMap<(String, String), String>>|
     -> BTreeMap<(String, String), String> {
        if let Some(hit) = cache.get(ver) {
            return hit.clone();
        }
        let map = deliveries_map
            .get(ver)
            .and_then(|d| d.get("views"))
            .map(|v| {
                let views = delivery_views_from_value(v);
                analyze_delivery_identities(&views, &norm_policy).by_rel
            })
            .unwrap_or_default();
        cache.insert(ver.to_string(), map.clone());
        map
    };

    let mut proposed_flat: BTreeMap<(String, String), String> = BTreeMap::new();
    let mut applied_chain: Vec<String> = Vec::new();
    let mut base_full: Option<String> = None;
    let mut chain_steps: Vec<Value> = Vec::new();

    for delivery in &ordered {
        let ver = delivery["version"].as_str().unwrap().to_string();
        let views = delivery_views_from_value(&delivery["views"]);
        let raw_count: usize = views.values().map(Vec::len).sum();
        let rule = plan.rules.get(&ver);
        let is_excl = excluded_versions.contains(&ver) || rule.is_some_and(|r| r.excluded);
        let kind = rule
            .map(|r| r.kind)
            .unwrap_or(if proposed_flat.is_empty() && applied_chain.is_empty() {
                PackageKind::Full
            } else {
                PackageKind::Patch
            });
        let kind_str = if kind == PackageKind::Full { "FULL" } else { "PATCH" };
        if is_excl {
            chain_steps.push(json!({
                "version": ver,
                "kind": kind_str,
                "excluded": true,
                "raw_count": raw_count,
                "excluded_file_count": raw_count,
                "included_count": 0,
                "reset_chain": false,
            }));
            continue;
        }
        let reset = kind == PackageKind::Full;
        if reset {
            proposed_flat.clear();
            applied_chain.clear();
            base_full = Some(ver.clone());
        }
        applied_chain.push(ver.clone());
        let excluded_files: BTreeSet<FileChoice> = rule
            .map(|r| r.excluded_files.iter().cloned().collect())
            .unwrap_or_default();
        let allowed_ip_files = track_file_filter.get(&ver);
        let d_ident = analyze_delivery_identities(&views, &norm_policy);
        id_cache.insert(ver.clone(), d_ident.by_rel.clone());

        let mut by_canon: HashMap<(String, String), (String, String)> = HashMap::new();
        let mut by_basename: HashMap<(String, String), Vec<(String, String)>> = HashMap::new();
        for ((v, rel), old_ver) in &proposed_flat {
            let old_ident = get_ident(old_ver, &mut id_cache);
            let canon = old_ident
                .get(&(v.clone(), rel.clone()))
                .cloned()
                .unwrap_or_else(|| rel.clone());
            by_canon.insert((v.clone(), canon), (rel.clone(), old_ver.clone()));
            let bn = rel.rsplit('/').next().unwrap_or(rel).to_lowercase();
            by_basename
                .entry((v.clone(), bn))
                .or_default()
                .push((rel.clone(), old_ver.clone()));
        }

        let mut step_included = 0usize;
        let mut step_excluded = 0usize;
        for (view, paths) in &views {
            for rel in paths {
                if let Some(allowed) = allowed_ip_files
                    && !allowed.contains(&(view.clone(), rel.clone()))
                {
                    step_excluded += 1;
                    continue;
                }
                if excluded_files.contains(&FileChoice {
                    view: view.clone(),
                    path: rel.clone(),
                }) {
                    step_excluded += 1;
                    continue;
                }
                let canon = d_ident
                    .by_rel
                    .get(&(view.clone(), rel.clone()))
                    .cloned()
                    .unwrap_or_else(|| rel.clone());
                if proposed_flat.contains_key(&(view.clone(), rel.clone())) {
                    proposed_flat.insert((view.clone(), rel.clone()), ver.clone());
                    step_included += 1;
                    continue;
                }
                if let Some((old_rel, _)) = by_canon.get(&(view.clone(), canon.clone())) {
                    proposed_flat.remove(&(view.clone(), old_rel.clone()));
                    proposed_flat.insert((view.clone(), rel.clone()), ver.clone());
                    step_included += 1;
                    continue;
                }
                let bn = rel.rsplit('/').next().unwrap_or(rel).to_lowercase();
                if let Some(cands) = by_basename.get(&(view.clone(), bn))
                    && cands.len() == 1
                    && can_basename_relocate(&cands[0].0, rel)
                {
                    proposed_flat.remove(&(view.clone(), cands[0].0.clone()));
                    proposed_flat.insert((view.clone(), rel.clone()), ver.clone());
                    step_included += 1;
                    continue;
                }
                if is_in_effective_scope(view, rel, Some(&canon), &scope, &exclude_pats) {
                    proposed_flat.insert((view.clone(), rel.clone()), ver.clone());
                    step_included += 1;
                } else {
                    step_excluded += 1;
                }
            }
        }
        chain_steps.push(json!({
            "version": ver,
            "kind": kind_str,
            "excluded": false,
            "raw_count": raw_count,
            "excluded_file_count": step_excluded,
            "included_count": step_included,
            "cumulative_count": proposed_flat.len(),
            "reset_chain": reset,
        }));
    }

    for file in &plan.excluded_members {
        proposed_flat.remove(&(file.view.clone(), file.path.clone()));
    }

    // Compute exact added / updated / removed / unchanged diff against current latest effective
    let mut added = Vec::new();
    let mut updated = Vec::new();
    let mut removed = Vec::new();
    let mut unchanged = 0usize;

    for ((vw, rel), new_ver) in &proposed_flat {
        match current_flat.get(&(vw.clone(), rel.clone())) {
            None => added.push(json!({"view": vw, "path": rel, "after": new_ver})),
            Some(old_ver) if old_ver != new_ver => {
                updated.push(json!({"view": vw, "path": rel, "before": old_ver, "after": new_ver}))
            }
            Some(_) => unchanged += 1,
        }
    }
    for ((vw, rel), old_ver) in &current_flat {
        if !proposed_flat.contains_key(&(vw.clone(), rel.clone())) {
            removed.push(json!({"view": vw, "path": rel, "before": old_ver}));
        }
    }

    Ok(json!({
        "ok": true,
        "vendor": vendor,
        "library": library,
        "business_ip": ip,
        "current_revision": current_rev,
        "base_full": base_full,
        "applied_deliveries": applied_chain,
        "current_count": current_flat.len(),
        "proposed_count": proposed_flat.len(),
        "unchanged_count": unchanged,
        "added_count": added.len(),
        "updated_count": updated.len(),
        "removed_count": removed.len(),
        "added": added,
        "updated": updated,
        "removed": removed,
        "chain": chain_steps,
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::effective_composition::{CompositionPlan, DeliveryRule, FileChoice, PackageKind, save_composition_plan};

    fn add_delivery(work: &Path, version: &str, views: Value) {
        let folder = work.join("libraries/ACME/core/delivery");
        fs::create_dir_all(&folder).unwrap();
        let doc = json!({
            "vendor": "ACME", "library": "core", "version": version,
            "version_date": format!("{}-{}-{}", &version[0..4], &version[4..6], &version[6..8]),
            "directory_mtime": format!("{}-{}-{}T00:00:00Z", &version[0..4], &version[4..6], &version[6..8]),
            "root": format!("/unread/raw/{version}"), "views": views,
        });
        fs::write(folder.join(format!("delivery_{version}.json")), serde_json::to_vec(&doc).unwrap()).unwrap();
    }

    #[test]
    fn full_resets_patch_chain_and_file_exclusions_recompose_without_touching_raw() {
        let dir = tempfile::tempdir().unwrap();
        let work = dir.path();
        add_delivery(work, "20260101_full", json!({"LEF": ["a.lef"], "LIBERTY": ["a.lib"]}));
        let first = auto_evolve_effective(work, "ACME", "core", None).unwrap();
        assert_eq!(first["base_full"], "20260101_full");

        add_delivery(work, "20260201_fix", json!({"LEF": ["a.lef", "b.lef"]}));
        let second = auto_evolve_effective(work, "ACME", "core", None).unwrap();
        let folder = work.join("libraries/ACME/core");
        let history = load_effective_history(&folder, "core", None).unwrap();
        assert_eq!(second["revision"], "rev_0002");
        let flat = flatten_effective_views(&history.last().unwrap().2);
        assert_eq!(flat.len(), 3);
        assert_eq!(flat[&("LEF".into(), "a.lef".into())], "20260201_fix");
        assert_eq!(flat[&("LIBERTY".into(), "a.lib".into())], "20260101_full");

        add_delivery(work, "20260301_full", json!({"LEF": ["fresh.lef"], "LIBERTY": ["fresh.lib"]}));
        let mut plan = CompositionPlan::default();
        plan.rules.insert("20260101_full".into(), DeliveryRule { kind: PackageKind::Full, ..Default::default() });
        plan.rules.insert("20260201_fix".into(), DeliveryRule { kind: PackageKind::Patch, ..Default::default() });
        plan.rules.insert("20260301_full".into(), DeliveryRule {
            kind: PackageKind::Full,
            excluded_files: vec![FileChoice { view: "LIBERTY".into(), path: "fresh.lib".into() }],
            excluded: false,
        });
        save_composition_plan(work, "ACME", "core", &plan).unwrap();
        let third = auto_evolve_effective(work, "ACME", "core", None).unwrap();
        assert_eq!(third["revision"], "rev_0003");
        assert_eq!(third["base_full"], "20260301_full");
        assert_eq!(third["applied_deliveries"], json!(["20260301_full"]));
        let history = load_effective_history(&folder, "core", None).unwrap();
        assert_eq!(history.len(), 3);
        let flat = flatten_effective_views(&history.last().unwrap().2);
        assert_eq!(flat.len(), 1);
        assert_eq!(flat[&("LEF".into(), "fresh.lef".into())], "20260301_full");
        assert_eq!(auto_evolve_effective(work, "ACME", "core", None).unwrap()["published"], false);

        plan.rules.get_mut("20260301_full").unwrap().excluded_files.clear();
        save_composition_plan(work, "ACME", "core", &plan).unwrap();
        let fourth = auto_evolve_effective(work, "ACME", "core", None).unwrap();
        assert_eq!(fourth["revision"], "rev_0004");
        assert_eq!(flatten_effective_views(&load_effective_history(&folder, "core", None).unwrap().last().unwrap().2).len(), 2);
        plan.excluded_members.push(FileChoice { view: "LEF".into(), path: "fresh.lef".into() });
        save_composition_plan(work, "ACME", "core", &plan).unwrap();
        let fifth = auto_evolve_effective(work, "ACME", "core", None).unwrap();
        assert_eq!(fifth["revision"], "rev_0005");
        let final_members = flatten_effective_views(&load_effective_history(&folder, "core", None).unwrap().last().unwrap().2);
        assert_eq!(final_members.len(), 1);
        assert!(final_members.contains_key(&("LIBERTY".into(), "fresh.lib".into())));
        fs::write(folder.join("config/delivery_organizer.json"), json!({
            "custom_order": ["20260301_full", "20260201_fix", "20260101_full"],
            "excluded_versions": ["20260101_full"]
        }).to_string()).unwrap();
        let reordered = auto_evolve_effective(work, "ACME", "core", None).unwrap();
        assert_eq!(reordered["revision"], "rev_0006");
        assert_eq!(reordered["base_full"], "20260301_full");
        assert_eq!(reordered["applied_deliveries"], json!(["20260301_full", "20260201_fix"]));
        assert_eq!(flatten_effective_views(&load_effective_history(&folder, "core", None).unwrap().last().unwrap().2).len(), 3);
        assert!(folder.join("delivery/delivery_20260101_full.json").is_file());
    }
}
