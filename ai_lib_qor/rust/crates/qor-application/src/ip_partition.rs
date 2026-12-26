//! File-level & version-level business IP partitioning engine (ADR-0005).
//!
//! - Longest-name-first case-insensitive substring matching with span subsumption
//! - Version-name proposal + full file-level technical EDA verification
//! - Mixed-delivery splitting (`selections`, `shared_files`, `multi_track_files`)
//! - Strict preservation of human-confirmed tracks & selections on incremental re-runs.

use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};

use once_cell::sync::Lazy;
use qor_sources::layout::{is_safe_name, library_folder};
use qor_sources::root_inventory::default_view_extensions;
use qor_sources::timestamps::utc_text;
use qor_versions::{is_symlink, lock_dir, read_json_readonly, validate_schema, write_json_atomic};
use serde_json::{Map, Value, json};

use crate::error::{AppError, Result};
use crate::minimal_effective::load_deliveries;

static CORE_EDA_EXTENSIONS: Lazy<BTreeSet<String>> = Lazy::new(|| {
    let mut set: BTreeSet<String> = default_view_extensions()
        .into_iter()
        .filter(|(_, view)| view != "DOC" && view != "OTHER")
        .map(|(ext, _)| ext)
        .collect();
    set.insert(".oas".to_string());
    set.insert(".spi".to_string());
    set
});

pub fn format_file_key(view: &str, rel_path: &str) -> String {
    format!("{}:{}", view.trim().to_uppercase(), rel_path.trim())
}

fn is_core_eda_file(rel_path: &str) -> bool {
    let lower = rel_path.to_lowercase();
    let stripped = lower.strip_suffix(".gz").unwrap_or(&lower);
    let Some(dot) = stripped.rfind('.') else {
        return false;
    };
    CORE_EDA_EXTENSIONS.contains(&stripped[dot..])
}

/// Longest-name-first case-insensitive substring matching with span subsumption
/// (100% parity with `ip_partition.py:match_ips_in_text`).
pub fn match_ips_in_text(text: &str, ip_list: &[String]) -> Vec<String> {
    if text.is_empty() || ip_list.is_empty() {
        return Vec::new();
    }
    let hay = text.to_lowercase();
    let mut ordered: Vec<&String> = ip_list.iter().collect();
    ordered.sort_by(|a, b| b.len().cmp(&a.len()).then_with(|| a.cmp(b)));

    let mut occupied: Vec<(usize, usize)> = Vec::new();
    let mut matched: Vec<String> = Vec::new();

    for ip in ordered {
        let needle = ip.to_lowercase();
        if needle.is_empty() {
            continue;
        }
        let mut new_spans: Vec<(usize, usize)> = Vec::new();
        let mut pos = 0usize;
        while pos <= hay.len() {
            let Some(rel_idx) = hay[pos..].find(&needle) else {
                break;
            };
            let idx = pos + rel_idx;
            let span = (idx, idx + needle.len());
            let subsumed = occupied
                .iter()
                .any(|&(os, oe)| os <= span.0 && span.1 <= oe);
            if !subsumed {
                new_spans.push(span);
            }
            // Advance by 1 char boundary
            if let Some(ch) = hay[idx..].chars().next() {
                pos = idx + ch.len_utf8();
            } else {
                break;
            }
        }
        if !new_spans.is_empty() {
            matched.push(ip.clone());
            occupied.extend(new_spans);
        }
    }
    matched
}

pub fn match_ips_in_file(rel_path: &str, ip_list: &[String]) -> Vec<String> {
    let basename = Path::new(rel_path)
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or(rel_path);
    let hits = match_ips_in_text(basename, ip_list);
    if !hits.is_empty() {
        hits
    } else {
        match_ips_in_text(rel_path, ip_list)
    }
}

/// Classify a delivery using version-name proposal + full file-level technical verification.
pub fn classify_delivery_files(
    version: &str,
    view_files: &[(String, String)],
    ip_list: &[String],
) -> Value {
    let ordered_files: BTreeSet<(String, String)> = view_files
        .iter()
        .filter(|(v, r)| !v.trim().is_empty() && !r.trim().is_empty())
        .map(|(v, r)| (v.trim().to_uppercase(), r.trim().to_string()))
        .collect();

    let ver_hits: BTreeSet<String> = match_ips_in_text(version, ip_list).into_iter().collect();

    let mut file_hits: BTreeMap<(String, String), Vec<String>> = BTreeMap::new();
    let mut core_set: BTreeSet<String> = BTreeSet::new();
    let mut all_file_set: BTreeSet<String> = BTreeSet::new();
    let mut core_evidence: BTreeMap<String, Vec<String>> = BTreeMap::new();
    let mut all_evidence: BTreeMap<String, Vec<String>> = BTreeMap::new();

    for (view, rel) in &ordered_files {
        let mut hits: Vec<String> = match_ips_in_file(rel, ip_list)
            .into_iter()
            .collect::<BTreeSet<_>>()
            .into_iter()
            .collect();
        hits.sort();
        if !hits.is_empty() {
            let is_core = is_core_eda_file(rel);
            for ip in &hits {
                all_file_set.insert(ip.clone());
                all_evidence.entry(ip.clone()).or_default().push(rel.clone());
                if is_core {
                    core_set.insert(ip.clone());
                    core_evidence.entry(ip.clone()).or_default().push(rel.clone());
                }
            }
        }
        file_hits.insert((view.clone(), rel.clone()), hits);
    }

    let tech_set: BTreeSet<String> = ver_hits.union(&core_set).cloned().collect();
    let combined_set: BTreeSet<String> = tech_set.union(&all_file_set).cloned().collect();

    if combined_set.is_empty() {
        return json!({
            "outcome": "UNASSIGNED",
            "ips": [],
            "selections": {},
            "shared_files": [],
            "multi_track_files": {},
            "stage": null,
            "detail": {"reason": "版本名及交付文件名均未命中任何配置的业务 IP"},
        });
    }

    if tech_set.len() == 1 || (tech_set.is_empty() && all_file_set.len() == 1) {
        let only_ip = tech_set
            .iter()
            .next()
            .or_else(|| all_file_set.iter().next())
            .unwrap()
            .clone();
        let (stage, matched_by) = if !ver_hits.is_empty() {
            ("stage1_version_name", vec![version.to_string()])
        } else if !core_set.is_empty() {
            (
                "stage2_core_eda_files",
                core_evidence
                    .get(&only_ip)
                    .map(|v| v.iter().take(10).cloned().collect())
                    .unwrap_or_default(),
            )
        } else {
            (
                "stage2_all_files",
                all_evidence
                    .get(&only_ip)
                    .map(|v| v.iter().take(10).cloned().collect())
                    .unwrap_or_default(),
            )
        };
        return json!({
            "outcome": "SINGLE",
            "ips": [only_ip],
            "selections": { only_ip: "ALL" },
            "shared_files": [],
            "multi_track_files": {},
            "stage": stage,
            "detail": {"stage": stage, "matched_by": matched_by},
        });
    }

    let shared_targets: Vec<String> = if tech_set.len() >= 2 {
        tech_set.iter().cloned().collect()
    } else {
        combined_set.iter().cloned().collect()
    };

    let mut per_ip: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    let mut shared: BTreeSet<String> = BTreeSet::new();
    let mut multi_track: BTreeMap<String, Vec<String>> = BTreeMap::new();

    for (view, rel) in &ordered_files {
        let fkey = format_file_key(view, rel);
        let hits = &file_hits[&(view.clone(), rel.clone())];
        if hits.len() == 1 {
            per_ip.entry(hits[0].clone()).or_default().insert(fkey);
        } else if hits.len() > 1 {
            for ip in hits {
                per_ip.entry(ip.clone()).or_default().insert(fkey.clone());
            }
            multi_track.insert(fkey, hits.clone());
        } else {
            for ip in &shared_targets {
                per_ip.entry(ip.clone()).or_default().insert(fkey.clone());
            }
            shared.insert(fkey);
        }
    }

    let mut selections = Map::new();
    let mut active_ips = Vec::new();
    for (ip, files) in per_ip {
        if !files.is_empty() {
            active_ips.push(ip.clone());
            selections.insert(ip, json!(files.into_iter().collect::<Vec<_>>()));
        }
    }

    if active_ips.is_empty() {
        return json!({
            "outcome": "UNASSIGNED",
            "ips": [],
            "selections": {},
            "shared_files": [],
            "multi_track_files": {},
            "stage": null,
            "detail": {"reason": "交付目录不含可分轨文件"},
        });
    }

    let mut matched_by_set: BTreeSet<String> = BTreeSet::new();
    for files in core_evidence.values() {
        for f in files.iter().take(5) {
            matched_by_set.insert(f.clone());
        }
    }
    for files in all_evidence.values() {
        for f in files.iter().take(3) {
            matched_by_set.insert(f.clone());
        }
    }
    if !ver_hits.is_empty() {
        matched_by_set.insert(version.to_string());
    }
    let matched_by: Vec<String> = matched_by_set.into_iter().take(12).collect();

    json!({
        "outcome": "MIXED",
        "ips": active_ips,
        "selections": Value::Object(selections),
        "shared_files": shared.iter().cloned().collect::<Vec<_>>(),
        "multi_track_files": multi_track,
        "stage": "file_level_mixed",
        "detail": {
            "stage": "file_level_mixed",
            "matched_by": matched_by,
            "ips": active_ips,
            "shared_count": shared.len(),
            "multi_track_count": multi_track.len(),
        },
    })
}

pub fn partition_path(work: &Path, vendor: &str, library: &str) -> Result<PathBuf> {
    let folder = library_folder(work, vendor, library)?;
    let path = folder.join("ip_partition.json");
    if is_symlink(&path) {
        return Err(AppError::Invalid(format!(
            "分轨配置文件不能为软链接: {vendor}/{library}/ip_partition.json"
        )));
    }
    Ok(path)
}

/// Incrementally partition a library's deliveries across `ip_list`, strictly preserving
/// any existing human-confirmed `tracks` and `selections`, validated against `ip_partition.schema.json`.
pub fn partition_library(
    work: &Path,
    vendor: &str,
    library: &str,
    ip_list: &[String],
    ip_type: Option<&str>,
) -> Result<Value> {
    for ip in ip_list {
        if !is_safe_name(ip) || ip.contains("__") {
            return Err(AppError::Invalid(format!("无效业务 IP 名称: {ip}")));
        }
    }
    let folder = library_folder(work, vendor, library)?;
    let _lock = lock_dir(&folder)?;
    let deliveries = load_deliveries(&folder, vendor, library)?;
    let p_path = partition_path(work, vendor, library)?;

    // Preserve existing human-confirmed tracks & selections
    let mut tracks: BTreeMap<String, Vec<String>> = ip_list
        .iter()
        .map(|ip| (ip.clone(), Vec::new()))
        .collect();
    let mut selections: BTreeMap<String, BTreeMap<String, Value>> = BTreeMap::new();
    let mut shared_files: BTreeMap<String, Vec<String>> = BTreeMap::new();
    let mut multi_track_files: BTreeMap<String, BTreeMap<String, Vec<String>>> = BTreeMap::new();
    let mut auto_trace: BTreeMap<String, Value> = BTreeMap::new();
    let mut existing_versions: BTreeSet<String> = BTreeSet::new();

    if p_path.is_file() {
        let prev = read_json_readonly(&p_path, Some("ip_partition"))?;
        if let Some(prev_tracks) = prev.get("tracks").and_then(Value::as_object) {
            for (ip, arr) in prev_tracks {
                let entry = tracks.entry(ip.clone()).or_default();
                if let Some(vers) = arr.as_array() {
                    for v in vers.iter().filter_map(Value::as_str) {
                        if !entry.contains(&v.to_string()) {
                            entry.push(v.to_string());
                        }
                        existing_versions.insert(v.to_string());
                    }
                }
            }
        }
        if let Some(prev_sel) = prev.get("selections").and_then(Value::as_object) {
            for (ip, vmap) in prev_sel {
                if let Some(vo) = vmap.as_object() {
                    let dst = selections.entry(ip.clone()).or_default();
                    for (ver, sel) in vo {
                        dst.insert(ver.clone(), sel.clone());
                    }
                }
            }
        }
    }

    let mut unassigned: Vec<Value> = Vec::new();
    let now = utc_text(None);

    for (ver, delivery) in &deliveries {
        if existing_versions.contains(ver) {
            continue;
        }
        let mut view_files: Vec<(String, String)> = Vec::new();
        if let Some(views) = delivery.get("views").and_then(Value::as_object) {
            for (view, arr) in views {
                if let Some(paths) = arr.as_array() {
                    for p in paths.iter().filter_map(Value::as_str) {
                        view_files.push((view.clone(), p.to_string()));
                    }
                }
            }
        }
        let res = classify_delivery_files(ver, &view_files, ip_list);
        match res["outcome"].as_str().unwrap_or("") {
            "SINGLE" => {
                let ip = res["ips"][0].as_str().unwrap().to_string();
                let entry = tracks.entry(ip.clone()).or_default();
                if !entry.contains(ver) {
                    entry.push(ver.clone());
                }
                auto_trace.insert(
                    ver.clone(),
                    json!({
                        "ip": ip,
                        "stage": res["stage"],
                        "matched_by": res["detail"]["matched_by"],
                        "matched_at": now,
                    }),
                );
            }
            "MIXED" => {
                if let Some(sel_obj) = res["selections"].as_object() {
                    for (ip, files_val) in sel_obj {
                        let entry = tracks.entry(ip.clone()).or_default();
                        if !entry.contains(ver) {
                            entry.push(ver.clone());
                        }
                        selections
                            .entry(ip.clone())
                            .or_default()
                            .insert(ver.clone(), files_val.clone());
                    }
                }
                if let Some(sf) = res["shared_files"].as_array()
                    && !sf.is_empty()
                {
                    shared_files.insert(
                        ver.clone(),
                        sf.iter().filter_map(Value::as_str).map(ToString::to_string).collect(),
                    );
                }
                if let Some(mt) = res["multi_track_files"].as_object()
                    && !mt.is_empty()
                {
                    let mut m_map = BTreeMap::new();
                    for (fk, ips_v) in mt {
                        if let Some(a) = ips_v.as_array() {
                            m_map.insert(
                                fk.clone(),
                                a.iter().filter_map(Value::as_str).map(ToString::to_string).collect(),
                            );
                        }
                    }
                    multi_track_files.insert(ver.clone(), m_map);
                }
                auto_trace.insert(
                    ver.clone(),
                    json!({
                        "stage": "file_level_mixed",
                        "matched_by": res["detail"]["matched_by"],
                        "matched_at": now,
                    }),
                );
            }
            _ => {
                unassigned.push(json!({
                    "version": ver,
                    "reason": res["detail"]["reason"],
                }));
            }
        }
    }

    let mut payload = json!({
        "schema_version": "ip_partition.v1",
        "vendor": vendor,
        "library": library,
        "ip_type": ip_type,
        "ip_list": ip_list,
        "tracks": tracks,
        "selections": selections,
        "needs_review": {
            "conflicts": [],
            "unassigned": unassigned,
        },
        "auto_trace": auto_trace,
        "updated_at": now,
    });
    if !shared_files.is_empty() {
        payload["shared_files"] = json!(shared_files);
    }
    if !multi_track_files.is_empty() {
        payload["multi_track_files"] = json!(multi_track_files);
    }

    validate_schema(&payload, "ip_partition")?;
    write_json_atomic(&p_path, &payload, false)?;
    Ok(payload)
}
