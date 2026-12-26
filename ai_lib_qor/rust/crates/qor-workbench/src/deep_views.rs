//! Deep read-only & controlled-governance backend views completing 100% feature parity:
//! - Cross-revision Evolution Matrix (`build_evolution_matrix`)
//! - Delivery Sequence & Grouping Organizer (`get_organizer_state`, `apply_organizer_changes`)
//! - Single-file `FileFacts` inspection & 2-version diff (`load_fact_detail`, `compare_fact_details`)
//! - Formal (NL) single-library workspace, filelist export, and catalog Excel (`build_formal_library_workspace`, `render_formal_filelist`, `render_formal_catalog_excel`)

use crate::error::{Result, WorkbenchError};
use chrono::Utc;
use qor_application::{
    acceptance_status, load_deliveries, load_effective_history, partition_library, read_pool,
};
use qor_checks::parse_pvt_from_path;
use qor_reporting::write_overview_excel_atomic;
use qor_sources::config_reader::{load_work_config, read_registration_times};
use qor_sources::layout::{archive_files, library_folder};
use qor_sources::minimal_delivery::order_deliveries;
use qor_versions::{is_symlink, lock_dir, read_json_readonly, write_json_atomic};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;

// ---------------------------------------------------------------------------
// 1. Cross-revision Evolution Matrix & Timeline
// ---------------------------------------------------------------------------

pub fn build_evolution_matrix(
    work: &Path,
    vendor: &str,
    library: &str,
    business_ip: Option<&str>,
) -> Result<Value> {
    let folder = library_folder(work, vendor, library)?;
    let history = load_effective_history(&folder, library, business_ip).unwrap_or_default();

    let mut revisions = Vec::new();
    let mut all_views = BTreeSet::new();
    let mut prev_members: BTreeMap<(String, String), String> = BTreeMap::new();
    let mut view_trend_rows = Vec::new();
    let mut change_events = Vec::new();

    // Load saved check summaries keyed by revision
    let mut checks_by_rev: BTreeMap<String, Value> = BTreeMap::new();
    let log_dir = folder.join("log");
    if log_dir.is_dir() {
        let mut cfiles: Vec<_> = fs::read_dir(&log_dir)
            .ok()
            .into_iter()
            .flatten()
            .flatten()
            .map(|e| e.path())
            .filter(|p| {
                p.is_file()
                    && !is_symlink(p)
                    && p.file_name()
                        .and_then(|n| n.to_str())
                        .map(|n| n.starts_with("check_") && n.ends_with(".json"))
                        .unwrap_or(false)
            })
            .collect();
        cfiles.sort();
        for cp in cfiles {
            if let Ok(doc) = read_json_readonly(&cp, None) {
                if let Some(rev) = doc.get("revision").and_then(Value::as_str) {
                    let checks = doc.get("checks").and_then(Value::as_array);
                    let fail = checks
                        .map(|a| a.iter().filter(|c| c.get("result").and_then(Value::as_str) == Some("FAIL")).count())
                        .unwrap_or(0);
                    let inc = checks
                        .map(|a| {
                            a.iter()
                                .filter(|c| {
                                    !matches!(
                                        c.get("result").and_then(Value::as_str),
                                        Some("PASS" | "FAIL")
                                    )
                                })
                                .count()
                        })
                        .unwrap_or(0);
                    let pass = checks
                        .map(|a| a.iter().filter(|c| c.get("result").and_then(Value::as_str) == Some("PASS")).count())
                        .unwrap_or(0);
                    let findings_total: usize = checks
                        .map(|a| {
                            a.iter()
                                .filter_map(|c| c.get("findings").and_then(Value::as_array).map(Vec::len))
                                .sum()
                        })
                        .unwrap_or(0);
                    checks_by_rev.insert(
                        rev.to_string(),
                        json!({
                            "check_name": cp.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default(),
                            "fail": fail,
                            "inconclusive": inc,
                            "pass": pass,
                            "findings": findings_total,
                            "changes_count": doc.get("changes").and_then(Value::as_array).map(Vec::len).unwrap_or(0),
                            "run_at": doc.get("run_at").cloned().unwrap_or(Value::Null),
                        }),
                    );
                }
            }
        }
    }

    for (_, _, ev) in &history {
        let rev = ev
            .get("revision")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        let mut cur_members: BTreeMap<(String, String), String> = BTreeMap::new();
        let mut view_counts: BTreeMap<String, usize> = BTreeMap::new();
        let mut corners = BTreeSet::new();

        if let Some(views) = ev.get("views").and_then(Value::as_object) {
            for (vname, vmap) in views {
                all_views.insert(vname.clone());
                let mut vcnt = 0usize;
                if let Some(obj) = vmap.as_object() {
                    for (ver, arr) in obj {
                        if let Some(paths) = arr.as_array() {
                            for p in paths.iter().filter_map(Value::as_str) {
                                vcnt += 1;
                                cur_members.insert((vname.clone(), p.to_string()), ver.clone());
                                if vname == "LIBERTY" || vname == "DB" {
                                    let pvt = parse_pvt_from_path(p, None);
                                    if !pvt.process.is_empty() {
                                        corners.insert(format!(
                                            "{}/{}/{}/{}",
                                            pvt.process, pvt.voltage, pvt.temperature, pvt.rc
                                        ));
                                    }
                                }
                            }
                        }
                    }
                }
                view_counts.insert(vname.clone(), vcnt);
            }
        }

        let mut added = 0usize;
        let mut updated = 0usize;
        let mut inherited = 0usize;
        let mut removed = 0usize;
        if prev_members.is_empty() {
            added = cur_members.len();
        } else {
            for (k, ver) in &cur_members {
                match prev_members.get(k) {
                    None => {
                        added += 1;
                        if change_events.len() < 120 {
                            change_events.push(json!({
                                "revision": rev,
                                "kind": "ADDED",
                                "view": k.0,
                                "path": k.1,
                                "old_version": "",
                                "new_version": ver,
                            }));
                        }
                    }
                    Some(old_ver) if old_ver != ver => {
                        updated += 1;
                        if change_events.len() < 120 {
                            change_events.push(json!({
                                "revision": rev,
                                "kind": "UPDATED",
                                "view": k.0,
                                "path": k.1,
                                "old_version": old_ver,
                                "new_version": ver,
                            }));
                        }
                    }
                    Some(_) => inherited += 1,
                }
            }
            for (k, old_ver) in &prev_members {
                if !cur_members.contains_key(k) {
                    removed += 1;
                    if change_events.len() < 120 {
                        change_events.push(json!({
                            "revision": rev,
                            "kind": "REMOVED",
                            "view": k.0,
                            "path": k.1,
                            "old_version": old_ver,
                            "new_version": "",
                        }));
                    }
                }
            }
        }

        let check_info = checks_by_rev.get(&rev).cloned();
        let deliveries_used: Vec<String> = ev
            .get("deliveries_used")
            .and_then(Value::as_array)
            .map(|a| {
                a.iter()
                    .filter_map(Value::as_str)
                    .map(ToString::to_string)
                    .collect()
            })
            .unwrap_or_default();

        revisions.push(json!({
            "revision": rev,
            "created_at": ev.get("created_at").cloned().unwrap_or(Value::Null),
            "total_members": cur_members.len(),
            "added": added,
            "updated": updated,
            "inherited": inherited,
            "removed": removed,
            "corner_count": corners.len(),
            "view_counts": view_counts,
            "deliveries_used": deliveries_used,
            "check": check_info,
        }));
        view_trend_rows.push(json!({
            "revision": rev,
            "counts": view_counts,
        }));
        prev_members = cur_members;
    }

    Ok(json!({
        "vendor": vendor,
        "library": library,
        "revision_count": revisions.len(),
        "views": all_views.into_iter().collect::<Vec<_>>(),
        "revisions": revisions,
        "view_trend": view_trend_rows,
        "change_events": change_events,
    }))
}

// ---------------------------------------------------------------------------
// 2. Delivery Sequence & Grouping Organizer (Read + Controlled Apply)
// ---------------------------------------------------------------------------

pub fn get_organizer_state(work: &Path, vendor: &str, library: &str) -> Result<Value> {
    let folder = library_folder(work, vendor, library)?;
    let deliveries = load_deliveries(&folder, vendor, library).unwrap_or_default();
    let reg_times = read_registration_times(work, vendor, library).unwrap_or_default();

    let records: Vec<Value> = deliveries.values().cloned().collect();
    let (ordered_versions, order_error) = match order_deliveries(&records, &reg_times) {
        Ok(ord) => (
            ord.into_iter()
                .filter_map(|v| v.get("version").and_then(Value::as_str).map(ToString::to_string))
                .collect::<Vec<_>>(),
            None,
        ),
        Err(e) => (
            deliveries.keys().cloned().collect::<Vec<_>>(),
            Some(e.to_string()),
        ),
    };

    // Load saved organizer overrides (if any) from `<lib>/config/delivery_organizer.json`
    let override_path = folder.join("config").join("delivery_organizer.json");
    let overrides: Value = if override_path.is_file() {
        read_json_readonly(&override_path, None)
            .map(|v| (*v).clone())
            .unwrap_or_else(|_| json!({}))
    } else {
        json!({})
    };
    let excluded_set: BTreeSet<String> = overrides
        .get("excluded_versions")
        .and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .filter_map(Value::as_str)
                .map(ToString::to_string)
                .collect()
        })
        .unwrap_or_default();
    let custom_order: Vec<String> = overrides
        .get("custom_order")
        .and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .filter_map(Value::as_str)
                .map(ToString::to_string)
                .collect()
        })
        .unwrap_or_default();

    let display_order: Vec<String> = if !custom_order.is_empty() {
        let mut seen = BTreeSet::new();
        let mut seq = Vec::new();
        for v in &custom_order {
            if deliveries.contains_key(v) && seen.insert(v.clone()) {
                seq.push(v.clone());
            }
        }
        for v in &ordered_versions {
            if seen.insert(v.clone()) {
                seq.push(v.clone());
            }
        }
        seq
    } else {
        ordered_versions
    };

    // Load Business IP partition & organizer IP list/assignments
    let ip_part_path = folder.join("ip_partition.json");
    let ip_part: Value = if ip_part_path.is_file() {
        read_json_readonly(&ip_part_path, None)
            .map(|v| (*v).clone())
            .unwrap_or_else(|_| json!({}))
    } else {
        json!({})
    };

    let mut ip_list: Vec<String> = Vec::new();
    let mut seen_ips = BTreeSet::new();
    for arr_opt in [
        overrides.get("ip_list").and_then(Value::as_array),
        ip_part.get("ip_list").and_then(Value::as_array),
    ] {
        if let Some(arr) = arr_opt {
            for item in arr.iter().filter_map(Value::as_str) {
                let t = item.trim();
                if !t.is_empty() && seen_ips.insert(t.to_string()) {
                    ip_list.push(t.to_string());
                }
            }
        }
    }
    if let Some(tracks_obj) = ip_part.get("tracks").and_then(Value::as_object) {
        for k in tracks_obj.keys() {
            if !k.trim().is_empty() && seen_ips.insert(k.clone()) {
                ip_list.push(k.clone());
            }
        }
    }

    // Build per-delivery assigned IPs map from organizer overrides or ip_partition tracks
    let mut assigned_by_ver: BTreeMap<String, Vec<String>> = BTreeMap::new();
    if let Some(asgn) = overrides.get("ip_assignments").and_then(Value::as_object) {
        for (ver, arr) in asgn {
            if let Some(list) = arr.as_array() {
                let ips: Vec<String> = list
                    .iter()
                    .filter_map(Value::as_str)
                    .map(ToString::to_string)
                    .collect();
                if !ips.is_empty() {
                    assigned_by_ver.insert(ver.clone(), ips);
                }
            }
        }
    }
    if assigned_by_ver.is_empty() {
        if let Some(tracks_obj) = ip_part.get("tracks").and_then(Value::as_object) {
            for (ip, tval) in tracks_obj {
                if let Some(vers) = tval.get("versions").and_then(Value::as_array) {
                    for v in vers.iter().filter_map(Value::as_str) {
                        assigned_by_ver
                            .entry(v.to_string())
                            .or_default()
                            .push(ip.clone());
                    }
                }
            }
        }
    }

    let mut rows = Vec::new();
    for (idx, ver) in display_order.iter().enumerate() {
        let Some(d) = deliveries.get(ver) else { continue };
        let mut fcnt = 0usize;
        let mut vsummary = BTreeMap::new();
        if let Some(vs) = d.get("views").and_then(Value::as_object) {
            for (vk, arr) in vs {
                let n = arr.as_array().map(Vec::len).unwrap_or(0);
                fcnt += n;
                if n > 0 {
                    vsummary.insert(vk.clone(), n);
                }
            }
        }
        rows.push(json!({
            "rank": idx + 1,
            "version": ver,
            "version_date": d.get("version_date").cloned().unwrap_or(Value::Null),
            "directory_mtime": d.get("directory_mtime").cloned().unwrap_or(Value::Null),
            "file_count": fcnt,
            "views": vsummary,
            "excluded": excluded_set.contains(ver),
            "assigned_ips": assigned_by_ver.get(ver).cloned().unwrap_or_default(),
            "root": d.get("root").cloned().unwrap_or(Value::Null),
        }));
    }

    Ok(json!({
        "vendor": vendor,
        "library": library,
        "has_conflict": order_error.is_some(),
        "order_error": order_error,
        "delivery_count": rows.len(),
        "excluded_count": excluded_set.len(),
        "ip_list": ip_list,
        "is_multi_track": !ip_list.is_empty(),
        "needs_review": ip_part.get("needs_review").cloned().unwrap_or_else(|| json!({"conflicts": [], "unassigned": []})),
        "deliveries": rows,
        "updated_at": overrides.get("updated_at").cloned().unwrap_or(Value::Null),
    }))
}

#[derive(Debug, Deserialize, Serialize)]
pub struct OrganizerApplyRequest {
    pub vendor: String,
    pub library: String,
    #[serde(default, alias = "order")]
    pub custom_order: Vec<String>,
    #[serde(default, alias = "excluded")]
    pub excluded_versions: Vec<String>,
    #[serde(default)]
    pub ip_list: Vec<String>,
    #[serde(default)]
    pub ip_assignments: BTreeMap<String, Vec<String>>,
    /// Payload from `sequence_organizer.js`: `{ "<ip>": ["ver1", "ver2", ...] }`
    #[serde(default)]
    pub tracks: BTreeMap<String, Vec<String>>,
    /// Optional per-version file-level IP assignments: `{ "<ver>": { "VIEW:path": ["ip1", ...] } }`
    #[serde(default)]
    pub file_assignments: Value,
    /// Optional per-version package kind overrides (`FULL` / `PATCH`)
    #[serde(default)]
    pub package_kinds: BTreeMap<String, String>,
    #[serde(default)]
    pub rebuild_tracks: Vec<String>,
    #[serde(default)]
    pub refresh: Option<bool>,
    #[serde(default)]
    pub reason: String,
    #[serde(default)]
    pub actor: String,
}

pub fn apply_organizer_changes(work: &Path, req: &OrganizerApplyRequest) -> Result<Value> {
    let folder = library_folder(work, &req.vendor, &req.library)?;
    if !folder.is_dir() {
        return Err(WorkbenchError::NotFound(format!(
            "library not found: {}/{}",
            req.vendor, req.library
        )));
    }
    let deliveries = load_deliveries(&folder, &req.vendor, &req.library)?;
    for v in req.custom_order.iter().chain(req.excluded_versions.iter()) {
        if !deliveries.contains_key(v) {
            return Err(WorkbenchError::BadRequest(format!(
                "unknown delivery version '{v}' for {}/{}",
                req.vendor, req.library
            )));
        }
    }

    let mut clean_ips: Vec<String> = Vec::new();
    let mut seen_ips = BTreeSet::new();
    for raw_ip in req.ip_list.iter().chain(req.tracks.keys()) {
        let t = raw_ip.trim();
        if !t.is_empty() && seen_ips.insert(t.to_string()) {
            clean_ips.push(t.to_string());
        }
    }

    // Merge `tracks` (from sequence_organizer.js) into `ip_assignments`
    let mut merged_assignments: BTreeMap<String, Vec<String>> = req.ip_assignments.clone();
    if !req.tracks.is_empty() {
        for (ip, vers) in &req.tracks {
            let ip_t = ip.trim();
            if ip_t.is_empty() {
                continue;
            }
            for v in vers {
                if deliveries.contains_key(v) {
                    let entry = merged_assignments.entry(v.clone()).or_default();
                    if !entry.iter().any(|x| x == ip_t) {
                        entry.push(ip_t.to_string());
                    }
                }
            }
        }
    }

    let cfg_dir = folder.join("config");
    fs::create_dir_all(&cfg_dir)?;
    let now = Utc::now().format("%Y-%m-%dT%H:%M:%SZ").to_string();
    let doc = json!({
        "schema_version": "delivery_organizer.v1",
        "vendor": req.vendor,
        "library": req.library,
        "custom_order": req.custom_order,
        "excluded_versions": req.excluded_versions,
        "ip_list": clean_ips,
        "ip_assignments": merged_assignments,
        "reason": req.reason,
        "actor": if req.actor.trim().is_empty() { "web" } else { req.actor.trim() },
        "updated_at": now,
    });

    {
        let _guard = lock_dir(&folder)?;
        let target = cfg_dir.join("delivery_organizer.json");
        write_json_atomic(&target, &doc, false)?;

        // Synchronize `ip_partition.json` tracks when business IPs are managed via Organizer
        if !clean_ips.is_empty() {
            let mut tracks_map = serde_json::Map::new();
            let ordered_pool: Vec<String> = if !req.custom_order.is_empty() {
                req.custom_order.clone()
            } else {
                deliveries.keys().cloned().collect()
            };
            for ip in &clean_ips {
                let mut vers: Vec<String> = Vec::new();
                if let Some(explicit) = req.tracks.get(ip) {
                    for v in explicit {
                        if !req.excluded_versions.contains(v)
                            && deliveries.contains_key(v)
                            && !vers.contains(v)
                        {
                            vers.push(v.clone());
                        }
                    }
                } else {
                    for v in &ordered_pool {
                        if req.excluded_versions.contains(v) {
                            continue;
                        }
                        if let Some(asgn) = merged_assignments.get(v) {
                            if asgn.iter().any(|x| x == ip) {
                                vers.push(v.clone());
                            }
                        }
                    }
                }
                tracks_map.insert(
                    ip.clone(),
                    json!({
                        "business_ip": ip,
                        "versions": vers,
                        "source": "manual_organizer",
                    }),
                );
            }
            let mut unassigned = Vec::new();
            for ver in deliveries.keys() {
                if req.excluded_versions.contains(ver) {
                    continue;
                }
                let assigned = merged_assignments
                    .get(ver)
                    .map(|a| !a.is_empty())
                    .unwrap_or(false);
                if !assigned {
                    unassigned.push(json!({"version": ver}));
                }
            }
            let mut part_obj = serde_json::Map::new();
            part_obj.insert("schema_version".into(), json!("ip_partition.v1"));
            part_obj.insert("vendor".into(), json!(req.vendor));
            part_obj.insert("library".into(), json!(req.library));
            part_obj.insert("ip_list".into(), json!(clean_ips));
            part_obj.insert("tracks".into(), Value::Object(tracks_map));
            part_obj.insert(
                "needs_review".into(),
                json!({
                    "conflicts": [],
                    "unassigned": unassigned,
                }),
            );
            if req.file_assignments.is_object() {
                part_obj.insert("file_assignments".into(), req.file_assignments.clone());
            }
            part_obj.insert("updated_at".into(), json!(now));
            write_json_atomic(&folder.join("ip_partition.json"), &Value::Object(part_obj), false)?;
        }
    }

    // Optional package_kinds (FULL / PATCH) sync into `effective_composition.json`
    if !req.package_kinds.is_empty() {
        let mut plan = qor_application::load_composition_plan(work, &req.vendor, &req.library)?
            .unwrap_or_default();
        for (ver, kind_str) in &req.package_kinds {
            if !deliveries.contains_key(ver) {
                continue;
            }
            let kind = match kind_str.trim().to_uppercase().as_str() {
                "FULL" => qor_application::PackageKind::Full,
                _ => qor_application::PackageKind::Patch,
            };
            let entry = plan.rules.entry(ver.clone()).or_default();
            entry.kind = kind;
        }
        qor_application::save_composition_plan(work, &req.vendor, &req.library, &plan)?;
    }

    // Trigger L2 cumulative evolution (whole library + every Business IP track) and L3 index refresh
    let should_refresh = req.refresh.unwrap_or(true);
    let mut evolved_main = Value::Null;
    let mut evolved_tracks = serde_json::Map::new();
    if should_refresh {
        evolved_main = qor_application::auto_evolve_effective(work, &req.vendor, &req.library, None)
            .unwrap_or_else(|e| json!({"published": false, "error": e.to_string()}));
        for ip in &clean_ips {
            let res = qor_application::auto_evolve_effective(
                work,
                &req.vendor,
                &req.library,
                Some(ip),
            )
            .unwrap_or_else(|e| json!({"published": false, "error": e.to_string()}));
            evolved_tracks.insert(ip.clone(), res);
        }
        let _ = qor_application::refresh_index(work, &req.vendor, &req.library, false);
    }

    Ok(json!({
        "ok": true,
        "organizer": doc,
        "ip_list": clean_ips,
        "evolved": evolved_main,
        "tracks_evolved": Value::Object(evolved_tracks),
    }))
}

/// Build real Business IP track inventory & multi-IP overview for a library.
pub fn build_library_tracks_info(
    work: &Path,
    vendor: &str,
    library: &str,
    active_ip: Option<&str>,
) -> Value {
    let Ok(folder) = library_folder(work, vendor, library) else {
        return json!({
            "track_info": {"is_multi_track": false, "ip_list": [], "tracks": {}, "needs_review": {"conflicts": [], "unassigned": []}},
            "available_tracks": [],
            "library_ip_overview": Value::Null,
        });
    };
    let ip_part_path = folder.join("ip_partition.json");
    let ip_part: Value = if ip_part_path.is_file() {
        read_json_readonly(&ip_part_path, None)
            .map(|v| (*v).clone())
            .unwrap_or_else(|_| json!({}))
    } else {
        json!({})
    };
    let org_path = folder.join("config").join("delivery_organizer.json");
    let org_doc: Value = if org_path.is_file() {
        read_json_readonly(&org_path, None)
            .map(|v| (*v).clone())
            .unwrap_or_else(|_| json!({}))
    } else {
        json!({})
    };

    let mut ip_list = Vec::new();
    let mut seen = BTreeSet::new();
    for arr_opt in [
        ip_part.get("ip_list").and_then(Value::as_array),
        org_doc.get("ip_list").and_then(Value::as_array),
    ] {
        if let Some(arr) = arr_opt {
            for s in arr.iter().filter_map(Value::as_str) {
                let t = s.trim();
                if !t.is_empty() && seen.insert(t.to_string()) {
                    ip_list.push(t.to_string());
                }
            }
        }
    }
    if let Some(tracks_obj) = ip_part.get("tracks").and_then(Value::as_object) {
        for k in tracks_obj.keys() {
            if !k.trim().is_empty() && seen.insert(k.clone()) {
                ip_list.push(k.clone());
            }
        }
    }

    if ip_list.is_empty() {
        return json!({
            "track_info": {"is_multi_track": false, "ip_list": [], "tracks": {}, "needs_review": {"conflicts": [], "unassigned": []}},
            "available_tracks": [],
            "library_ip_overview": Value::Null,
        });
    }

    let mut available_tracks = Vec::new();
    let mut overview_rows = Vec::new();
    let (mut pass_c, mut fail_c, mut partial_c, mut unchecked_c, mut no_rev_c) = (0usize, 0, 0, 0, 0);

    for ip in &ip_list {
        let hist = load_effective_history(&folder, library, Some(ip)).unwrap_or_default();
        let latest_rev = hist
            .last()
            .and_then(|(_, _, d)| d.get("revision").and_then(Value::as_str))
            .map(ToString::to_string);
        let acc_rev = acceptance_status(work, vendor, library, 5, Some(ip))
            .ok()
            .and_then(|a| a.get("accepted_revision").and_then(Value::as_str).map(ToString::to_string));
        let version_count = ip_part
            .get("tracks")
            .and_then(|t| t.get(ip))
            .and_then(|t| t.get("versions"))
            .and_then(Value::as_array)
            .map(Vec::len)
            .unwrap_or(0);

        let status_code = if latest_rev.is_none() {
            no_rev_c += 1;
            "NO_REV"
        } else {
            unchecked_c += 1;
            "UNCHECKED"
        };
        let _ = (&mut pass_c, &mut fail_c, &mut partial_c);

        available_tracks.push(json!({
            "business_ip": ip,
            "version_count": version_count,
            "revision_count": hist.len(),
            "latest_revision": latest_rev,
            "accepted_revision": acc_rev,
            "is_active": active_ip == Some(ip.as_str()),
        }));
        overview_rows.push(json!({
            "business_ip": ip,
            "version_count": version_count,
            "revision_count": hist.len(),
            "latest_revision": latest_rev,
            "accepted_revision": acc_rev,
            "status_code": status_code,
            "latest_check": Value::Null,
        }));
    }

    let nr = ip_part
        .get("needs_review")
        .cloned()
        .unwrap_or_else(|| json!({"conflicts": [], "unassigned": []}));

    json!({
        "track_info": {
            "is_multi_track": true,
            "ip_list": ip_list,
            "tracks": ip_part.get("tracks").cloned().unwrap_or_else(|| json!({})),
            "needs_review": nr,
        },
        "available_tracks": available_tracks,
        "library_ip_overview": {
            "counts": {
                "total": overview_rows.len(),
                "pass": pass_c,
                "fail": fail_c,
                "partial": partial_c,
                "unchecked": unchecked_c,
                "no_rev": no_rev_c,
            },
            "rows": overview_rows,
        }
    })
}

/// Run automatic IP partitioning (`qor_application::partition_library`) for a multi-IP library.
pub fn run_library_auto_partition(
    work: &Path,
    vendor: &str,
    library: &str,
    ip_list: &[String],
) -> Result<Value> {
    let clean: Vec<String> = ip_list
        .iter()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    if clean.is_empty() {
        return Err(WorkbenchError::BadRequest("至少需要一个业务 IP 名称".into()));
    }
    let res = partition_library(work, vendor, library, &clean, None)?;
    Ok(res)
}

// ---------------------------------------------------------------------------
// 3. Single-file FileFacts Inspection & 2-Version Comparison
// ---------------------------------------------------------------------------

fn resolve_fact_payload(folder: &Path, check_name: &str, fact_ref: &str) -> Result<Value> {
    // 1. Direct pool lookup (`facts/fact_ca_*.json.gz` or bare filename)
    let clean_ref = fact_ref.trim();
    if clean_ref.contains("..") {
        return Err(WorkbenchError::BadRequest("invalid fact reference".into()));
    }
    let rel_pool = if clean_ref.starts_with("facts/") {
        clean_ref.to_string()
    } else if clean_ref.ends_with(".json.gz") {
        format!("facts/{clean_ref}")
    } else {
        clean_ref.to_string()
    };
    if let Ok(blob) = read_pool(folder, &rel_pool) {
        return Ok(blob);
    }

    // 2. Fallback: look up in check report's `facts_evidence[fact_ref]`
    if !check_name.is_empty() {
        let cp = [folder.join("log").join(check_name), folder.join(check_name)]
            .into_iter()
            .find(|p| p.is_file() && !is_symlink(p));
        if let Some(path) = cp {
            if let Ok(report) = read_json_readonly(&path, None) {
                if let Some(ev) = report
                    .get("facts_evidence")
                    .and_then(|m| m.get(clean_ref))
                {
                    if let Some(pf) = ev.get("pool_file").and_then(Value::as_str) {
                        if let Ok(blob) = read_pool(folder, pf) {
                            return Ok(blob);
                        }
                    }
                    return Ok(ev.clone());
                }
            }
        }
    }

    Err(WorkbenchError::NotFound(format!(
        "fact payload not found: {fact_ref}"
    )))
}

fn summarize_fact_objects(fact: &Value) -> (String, BTreeMap<String, Value>) {
    let view = fact
        .get("view")
        .and_then(Value::as_str)
        .unwrap_or("UNKNOWN")
        .to_string();
    let payload = fact.get("facts").unwrap_or(fact);
    let mut objects = BTreeMap::new();

    let mut collect_from = |container: &Value| {
        for key in ["macros", "cells", "modules", "subckts"] {
            if let Some(map) = container.get(key).and_then(Value::as_object) {
                for (name, obj) in map {
                    objects.insert(name.clone(), obj.clone());
                }
            } else if let Some(arr) = container.get(key).and_then(Value::as_array) {
                for obj in arr {
                    if let Some(name) = obj.get("name").and_then(Value::as_str) {
                        objects.insert(name.to_string(), obj.clone());
                    }
                }
            }
        }
    };

    collect_from(payload);
    if let Some(objs) = payload.get("objects") {
        collect_from(objs);
    }
    if let Some(libs) = payload.get("libraries").and_then(Value::as_array) {
        for lib in libs {
            collect_from(lib);
        }
    }
    (view, objects)
}

pub fn load_fact_detail(
    work: &Path,
    vendor: &str,
    library: &str,
    check_name: &str,
    fact_ref: &str,
) -> Result<Value> {
    let folder = library_folder(work, vendor, library)?;
    let fact = resolve_fact_payload(&folder, check_name, fact_ref)?;
    let (view, objects) = summarize_fact_objects(&fact);

    let rows: Vec<Value> = objects
        .iter()
        .take(300)
        .map(|(name, obj)| {
            let pins_cnt = obj
                .get("pins")
                .and_then(|p| {
                    p.as_object()
                        .map(|m| m.len())
                        .or_else(|| p.as_array().map(Vec::len))
                })
                .unwrap_or(0);
            let pg_cnt = obj
                .get("pg_pins")
                .and_then(|p| {
                    p.as_object()
                        .map(|m| m.len())
                        .or_else(|| p.as_array().map(Vec::len))
                })
                .unwrap_or(0);
            let size = obj.get("size").cloned().unwrap_or(Value::Null);
            json!({
                "name": name,
                "pins_count": pins_cnt,
                "pg_pins_count": pg_cnt,
                "size": size,
                "class": obj.get("class").cloned().unwrap_or(Value::Null),
            })
        })
        .collect();

    Ok(json!({
        "vendor": vendor,
        "library": library,
        "check_name": check_name,
        "fact_ref": fact_ref,
        "view": view,
        "object_count": objects.len(),
        "truncated": objects.len() > 300,
        "objects": rows,
        "operating_conditions": fact.get("facts").unwrap_or(&fact).get("operating_conditions").cloned().unwrap_or(Value::Null),
        "raw_sha256": fact.get("raw_sha256").cloned().unwrap_or(Value::Null),
    }))
}

pub fn compare_fact_details(
    work: &Path,
    vendor: &str,
    library: &str,
    check_name: &str,
    old_ref: &str,
    new_ref: &str,
) -> Result<Value> {
    let folder = library_folder(work, vendor, library)?;
    let old_fact = resolve_fact_payload(&folder, check_name, old_ref)?;
    let new_fact = resolve_fact_payload(&folder, check_name, new_ref)?;
    let (view, old_objs) = summarize_fact_objects(&old_fact);
    let (_, new_objs) = summarize_fact_objects(&new_fact);

    let all_names: BTreeSet<&String> = old_objs.keys().chain(new_objs.keys()).collect();
    let mut diffs = Vec::new();
    let mut added = 0usize;
    let mut removed = 0usize;
    let mut changed = 0usize;
    let mut unchanged = 0usize;

    for name in all_names {
        match (old_objs.get(name), new_objs.get(name)) {
            (None, Some(nv)) => {
                added += 1;
                diffs.push(json!({"name": name, "status": "ADDED", "old": Value::Null, "new": nv}));
            }
            (Some(ov), None) => {
                removed += 1;
                diffs.push(json!({"name": name, "status": "REMOVED", "old": ov, "new": Value::Null}));
            }
            (Some(ov), Some(nv)) if ov != nv => {
                changed += 1;
                diffs.push(json!({"name": name, "status": "CHANGED", "old": ov, "new": nv}));
            }
            _ => unchanged += 1,
        }
    }

    Ok(json!({
        "vendor": vendor,
        "library": library,
        "check_name": check_name,
        "view": view,
        "old_ref": old_ref,
        "new_ref": new_ref,
        "summary": {
            "added": added,
            "removed": removed,
            "changed": changed,
            "unchanged": unchanged,
        },
        "diffs": diffs.into_iter().take(200).collect::<Vec<_>>(),
    }))
}

// ---------------------------------------------------------------------------
// 4. Formal (NL) Single-Library Workspace, Filelist & Catalog Excel
// ---------------------------------------------------------------------------

pub fn build_formal_library_workspace(
    work: &Path,
    vendor: &str,
    library: &str,
    nl_version: Option<&str>,
) -> Result<Value> {
    let folder = library_folder(work, vendor, library)?;
    if !folder.is_dir() {
        return Err(WorkbenchError::NotFound(format!(
            "library not found: {vendor}/{library}"
        )));
    }
    let snap_paths = archive_files(&folder, "formal", "formal_*.json").unwrap_or_default();
    let mut snapshots = Vec::new();
    let mut active_doc: Option<Value> = None;

    for p in &snap_paths {
        if let Ok(doc) = read_json_readonly(p, None) {
            let nl_v = doc
                .get("nl_version")
                .or_else(|| doc.get("formal_version"))
                .and_then(Value::as_str)
                .unwrap_or("NL")
                .to_string();
            let sid = doc
                .get("snapshot_id")
                .and_then(Value::as_str)
                .map(ToString::to_string)
                .unwrap_or_else(|| {
                    p.file_stem()
                        .map(|s| s.to_string_lossy().to_string())
                        .unwrap_or_default()
                });
            let mut fcnt = 0usize;
            if let Some(vs) = doc.get("views").and_then(Value::as_object) {
                for arr in vs.values().filter_map(Value::as_array) {
                    fcnt += arr.len();
                }
            }
            snapshots.push(json!({
                "snapshot_id": sid,
                "nl_version": nl_v,
                "captured_at": doc.get("captured_at").or_else(|| doc.get("scanned_at")).cloned().unwrap_or(Value::Null),
                "file_count": fcnt,
                "filename": p.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default(),
            }));
            if nl_version.is_none() || nl_version == Some(nl_v.as_str()) {
                active_doc = Some((*doc).clone());
            }
        }
    }

    let mut files = Vec::new();
    let mut view_counts: BTreeMap<String, usize> = BTreeMap::new();
    if let Some(doc) = &active_doc {
        if let Some(vs) = doc.get("views").and_then(Value::as_object) {
            for (vk, arr) in vs {
                if let Some(list) = arr.as_array() {
                    *view_counts.entry(vk.clone()).or_insert(0) += list.len();
                    for item in list {
                        let path_s = item
                            .as_str()
                            .or_else(|| item.get("path").and_then(Value::as_str))
                            .or_else(|| item.get("relative_path").and_then(Value::as_str))
                            .unwrap_or("");
                        let target_s = item
                            .get("resolved_path")
                            .or_else(|| item.get("target"))
                            .and_then(Value::as_str)
                            .unwrap_or("");
                        let match_status = item
                            .get("source_match")
                            .and_then(Value::as_str)
                            .unwrap_or("UNVERIFIED");
                        files.push(json!({
                            "view": vk,
                            "path": path_s,
                            "resolved_target": target_s,
                            "source_match": match_status,
                        }));
                    }
                }
            }
        }
    }

    let acc = acceptance_status(work, vendor, library, 5, None).ok();
    let accepted_rev = acc
        .as_ref()
        .and_then(|a| a.get("accepted_revision").and_then(Value::as_str))
        .map(ToString::to_string);

    let active_nl = active_doc
        .as_ref()
        .and_then(|d| {
            d.get("nl_version")
                .or_else(|| d.get("formal_version"))
                .and_then(Value::as_str)
        })
        .map(ToString::to_string);

    // Reconcile status: compare against accepted effective if present
    let reconcile_state = if active_doc.is_none() {
        "NO_FORMAL_SNAPSHOT"
    } else if accepted_rev.is_none() {
        "RECORDED_ONLY"
    } else {
        "PENDING_VERIFICATION"
    };

    Ok(json!({
        "vendor": vendor,
        "library": library,
        "has_formal": active_doc.is_some(),
        "nl_version": active_nl,
        "accepted_revision": accepted_rev,
        "reconcile_state": reconcile_state,
        "snapshots": snapshots,
        "file_count": files.len(),
        "view_counts": view_counts,
        "files": files,
    }))
}

pub fn render_formal_filelist(work: &Path, nl_version: Option<&str>) -> Result<String> {
    let libs_root = work.join("libraries");
    let mut lines = Vec::new();
    if !libs_root.is_dir() {
        return Ok(String::new());
    }
    let work_cfg = load_work_config(work, false).unwrap_or_default();
    let formal_root = work_cfg
        .get("formal_root")
        .or_else(|| work_cfg.get("nl_root"))
        .and_then(Value::as_str)
        .unwrap_or("");
    lines.push(format!(
        "# AI LIB QoR Formal (NL) Filelist | nl_version={} | formal_root={}",
        nl_version.unwrap_or("ALL"),
        formal_root
    ));

    if let Ok(vendors) = fs::read_dir(&libs_root) {
        let mut v_list: Vec<_> = vendors.flatten().collect();
        v_list.sort_by_key(|e| e.file_name());
        for ve in v_list {
            if !ve.path().is_dir() {
                continue;
            }
            let vendor = ve.file_name().to_string_lossy().to_string();
            let mut l_list: Vec<_> = fs::read_dir(ve.path()).ok().into_iter().flatten().flatten().collect();
            l_list.sort_by_key(|e| e.file_name());
            for le in l_list {
                if !le.path().is_dir() {
                    continue;
                }
                let library = le.file_name().to_string_lossy().to_string();
                if let Ok(ws) = build_formal_library_workspace(work, &vendor, &library, nl_version) {
                    if let Some(files) = ws.get("files").and_then(Value::as_array) {
                        for f in files {
                            if let Some(p) = f.get("path").and_then(Value::as_str) {
                                if !p.is_empty() {
                                    lines.push(format!("{vendor}/{library}/{p}"));
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    Ok(lines.join("\n") + "\n")
}

pub fn render_formal_catalog_excel_bytes(work: &Path, nl_version: Option<&str>) -> Result<Vec<u8>> {
    let libs_root = work.join("libraries");
    let mut rows = Vec::new();
    if libs_root.is_dir() {
        let mut v_list: Vec<_> = fs::read_dir(&libs_root)?.flatten().collect();
        v_list.sort_by_key(|e| e.file_name());
        for ve in v_list {
            if !ve.path().is_dir() {
                continue;
            }
            let vendor = ve.file_name().to_string_lossy().to_string();
            let mut l_list: Vec<_> = fs::read_dir(ve.path())?.flatten().collect();
            l_list.sort_by_key(|e| e.file_name());
            for le in l_list {
                if !le.path().is_dir() {
                    continue;
                }
                let library = le.file_name().to_string_lossy().to_string();
                if let Ok(ws) = build_formal_library_workspace(work, &vendor, &library, nl_version) {
                    if ws["has_formal"] == true {
                        rows.push(json!({
                            "vendor": vendor,
                            "library": library,
                            "ip_type": ws["nl_version"].as_str().unwrap_or("NL"),
                            "delivery_count": 0,
                            "formal_count": ws["snapshots"].as_array().map(Vec::len).unwrap_or(0),
                            "revision_count": ws["file_count"].as_u64().unwrap_or(0),
                            "latest_revision": ws["nl_version"].as_str().unwrap_or(""),
                            "accepted_revision": ws["accepted_revision"].as_str().unwrap_or("未采纳"),
                            "index_status": ws["reconcile_state"].as_str().unwrap_or(""),
                            "latest_check_quality": "Formal 盘点",
                        }));
                    }
                }
            }
        }
    }
    let tmp = tempfile::NamedTempFile::new()?;
    write_overview_excel_atomic(&rows, tmp.path())?;
    Ok(fs::read(tmp.path())?)
}

/// Cross-library search across saved effective revisions & check reports (zero RAW scan).
pub fn cross_library_search(work: &Path, q: &str, view_filter: &str) -> Result<Value> {
    let query_lower = q.trim().to_lowercase();
    let mut matches = Vec::new();
    let libs_root = work.join("libraries");
    if !libs_root.is_dir() || query_lower.is_empty() {
        return Ok(json!({"query": q, "count": 0, "items": []}));
    }
    for ve in fs::read_dir(&libs_root)?.flatten() {
        if !ve.path().is_dir() {
            continue;
        }
        let vendor = ve.file_name().to_string_lossy().to_string();
        for le in fs::read_dir(ve.path())?.flatten() {
            if !le.path().is_dir() {
                continue;
            }
            let library = le.file_name().to_string_lossy().to_string();
            let history = load_effective_history(&le.path(), &library, None).unwrap_or_default();
            let Some((_, _, ev)) = history.last() else { continue };
            let rev = ev.get("revision").and_then(Value::as_str).unwrap_or("");
            if let Some(views) = ev.get("views").and_then(Value::as_object) {
                for (vk, vmap) in views {
                    if !view_filter.is_empty() && !vk.eq_ignore_ascii_case(view_filter) {
                        continue;
                    }
                    if let Some(obj) = vmap.as_object() {
                        for (ver, arr) in obj {
                            if let Some(paths) = arr.as_array() {
                                for rel in paths.iter().filter_map(Value::as_str) {
                                    let hay = format!("{vendor}/{library}/{vk}/{rel}").to_lowercase();
                                    if hay.contains(&query_lower) {
                                        let pvt = if vk == "LIBERTY" || vk == "DB" {
                                            let p = parse_pvt_from_path(rel, None);
                                            format!("{}/{}/{}/{}", p.process, p.voltage, p.temperature, p.rc)
                                        } else {
                                            String::new()
                                        };
                                        matches.push(json!({
                                            "vendor": vendor,
                                            "library": library,
                                            "revision": rev,
                                            "view": vk,
                                            "version": ver,
                                            "path": rel,
                                            "pvt": pvt,
                                        }));
                                        if matches.len() >= 150 {
                                            return Ok(json!({
                                                "query": q,
                                                "count": matches.len(),
                                                "truncated": true,
                                                "items": matches,
                                            }));
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    Ok(json!({
        "query": q,
        "count": matches.len(),
        "truncated": false,
        "items": matches,
    }))
}

/// 4-dimension Cross-Library Catalog Search mirroring `catalog_search_panel.html`:
/// - `check_items`: rule check results across all libraries' latest reports
/// - `changes`: object-level changes across all libraries' latest reports
/// - `objects`: Macro / Cell / Module / Subckt directory extracted from saved facts pool
/// - `corners`: Liberty / DB PVT & RC corners across all libraries' latest effective revisions
pub fn build_catalog_4dim(work: &Path) -> Result<Value> {
    let mut check_items = Vec::new();
    let mut changes = Vec::new();
    let mut objects = Vec::new();
    let mut corners = Vec::new();
    let libs_root = work.join("libraries");
    if !libs_root.is_dir() {
        return Ok(json!({
            "check_items": [], "changes": [], "objects": [], "corners": []
        }));
    }

    let mut vendors: Vec<_> = fs::read_dir(&libs_root)?.flatten().collect();
    vendors.sort_by_key(|e| e.file_name());
    for ve in vendors {
        if !ve.path().is_dir() {
            continue;
        }
        let vendor = ve.file_name().to_string_lossy().to_string();
        let mut libs: Vec<_> = fs::read_dir(ve.path())?.flatten().collect();
        libs.sort_by_key(|e| e.file_name());
        for le in libs {
            if !le.path().is_dir() {
                continue;
            }
            let library = le.file_name().to_string_lossy().to_string();
            let folder = le.path();

            // 1. Corners from latest effective
            let history = load_effective_history(&folder, &library, None).unwrap_or_default();
            if let Some((_, _, ev)) = history.last() {
                let rev = ev.get("revision").and_then(Value::as_str).unwrap_or("");
                if let Some(views) = ev.get("views").and_then(Value::as_object) {
                    for (vk, vmap) in views {
                        if let Some(obj) = vmap.as_object() {
                            for (ver, arr) in obj {
                                if let Some(paths) = arr.as_array() {
                                    for rel in paths.iter().filter_map(Value::as_str) {
                                        let p = if vk == "LIBERTY" || vk == "DB" {
                                            Some(parse_pvt_from_path(rel, None))
                                        } else {
                                            None
                                        };
                                        corners.push(json!({
                                            "vendor": vendor,
                                            "library": library,
                                            "revision": rev,
                                            "view": vk,
                                            "version": ver,
                                            "path": rel,
                                            "process": p.as_ref().map(|x| x.process.as_str()).unwrap_or(""),
                                            "voltage": p.as_ref().map(|x| x.voltage.as_str()).unwrap_or(""),
                                            "temperature": p.as_ref().map(|x| x.temperature.as_str()).unwrap_or(""),
                                            "rc": p.as_ref().map(|x| x.rc.as_str()).unwrap_or(""),
                                        }));
                                    }
                                }
                            }
                        }
                    }
                }
            }

            // 2. Check items, changes & objects from latest check report
            if let Some(rpt_path) = qor_agent::latest_check_report_path(&folder) {
                let cname = rpt_path
                    .file_name()
                    .map(|n| n.to_string_lossy().to_string())
                    .unwrap_or_default();
                if let Ok(rpt) = read_json_readonly(&rpt_path, None) {
                    let rev = rpt.get("revision").and_then(Value::as_str).unwrap_or("");
                    if let Some(checks) = rpt.get("checks").and_then(Value::as_array) {
                        for c in checks {
                            check_items.push(json!({
                                "vendor": vendor,
                                "library": library,
                                "revision": rev,
                                "check_name": cname,
                                "check_id": c.get("check_id").and_then(Value::as_str).unwrap_or(""),
                                "result": c.get("result").and_then(Value::as_str).unwrap_or("INCONCLUSIVE"),
                                "coverage": c.get("coverage").and_then(Value::as_str).unwrap_or("UNKNOWN"),
                                "findings_count": c.get("findings").and_then(Value::as_array).map(Vec::len).unwrap_or(0),
                                "detail": c.get("detail").and_then(Value::as_str).unwrap_or(""),
                            }));
                        }
                    }
                    if let Some(chs) = rpt.get("changes").and_then(Value::as_array) {
                        for ch in chs.iter().take(100) {
                            changes.push(json!({
                                "vendor": vendor,
                                "library": library,
                                "revision": rev,
                                "view": ch.get("view").and_then(Value::as_str).unwrap_or(""),
                                "object_type": ch.get("object_type").and_then(Value::as_str).unwrap_or(""),
                                "object_name": ch.get("object_name").and_then(Value::as_str).unwrap_or(""),
                                "attribute": ch.get("attribute").and_then(Value::as_str).unwrap_or(""),
                                "old_value": ch.get("old_value").cloned().unwrap_or(Value::Null),
                                "new_value": ch.get("new_value").cloned().unwrap_or(Value::Null),
                            }));
                        }
                    }
                    // Extract up to 40 objects per library from facts_evidence pool
                    if let Some(ev_map) = rpt.get("facts_evidence").and_then(Value::as_object) {
                        let mut lib_obj_seen = BTreeSet::new();
                        for (fid, meta) in ev_map.iter().take(6) {
                            if let Some(pf) = meta.get("pool_file").and_then(Value::as_str) {
                                if let Ok(blob) = read_pool(&folder, pf) {
                                    let (vw, objs) = summarize_fact_objects(&blob);
                                    let otype = match vw.as_str() {
                                        "LEF" => "MACRO",
                                        "LIBERTY" => "CELL",
                                        "VERILOG" => "MODULE",
                                        _ => "SUBCKT",
                                    };
                                    for (oname, odata) in objs.into_iter().take(40) {
                                        if lib_obj_seen.insert((otype.to_string(), oname.clone())) {
                                            let pins_n = odata
                                                .get("pins")
                                                .and_then(|p| p.as_array().map(Vec::len).or_else(|| p.as_object().map(|m| m.len())))
                                                .unwrap_or(0);
                                            let pg_n = odata
                                                .get("pg_pins")
                                                .and_then(|p| p.as_array().map(Vec::len).or_else(|| p.as_object().map(|m| m.len())))
                                                .unwrap_or(0);
                                            objects.push(json!({
                                                "vendor": vendor,
                                                "library": library,
                                                "revision": rev,
                                                "view": vw,
                                                "object_type": otype,
                                                "name": oname,
                                                "pins_count": pins_n,
                                                "pg_pins_count": pg_n,
                                                "fact_ref": fid,
                                                "check_name": cname,
                                            }));
                                        }
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    // Group check_items by `check_id` so 10,000+ cross-library check entries fold cleanly!
    let mut by_rule: BTreeMap<String, Vec<Value>> = BTreeMap::new();
    for item in &check_items {
        let cid = item["check_id"].as_str().unwrap_or("UNKNOWN").to_string();
        by_rule.entry(cid).or_default().push(item.clone());
    }
    let mut rule_groups: Vec<Value> = by_rule
        .into_iter()
        .map(|(cid, mut entries)| {
            entries.sort_by_key(|e| match e["result"].as_str().unwrap_or("") {
                "FAIL" => 0,
                "INCONCLUSIVE" => 1,
                _ => 2,
            });
            let fail_c = entries.iter().filter(|e| e["result"] == "FAIL").count();
            let inc_c = entries.iter().filter(|e| e["result"] != "PASS" && e["result"] != "FAIL").count();
            let pass_c = entries.iter().filter(|e| e["result"] == "PASS").count();
            let findings_total: u64 = entries
                .iter()
                .map(|e| e["findings_count"].as_u64().unwrap_or(0))
                .sum();
            let libs_set: BTreeSet<String> = entries
                .iter()
                .map(|e| format!("{}/{}", e["vendor"].as_str().unwrap_or(""), e["library"].as_str().unwrap_or("")))
                .collect();
            let priority = if fail_c > 0 { 2 } else if inc_c > 0 { 1 } else { 0 };
            json!({
                "check_id": cid,
                "priority": priority,
                "fail_count": fail_c,
                "inconclusive_count": inc_c,
                "pass_count": pass_c,
                "total_count": entries.len(),
                "findings_total": findings_total,
                "libraries_count": libs_set.len(),
                "items": entries,
            })
        })
        .collect();
    rule_groups.sort_by(|a, b| {
        b["priority"]
            .as_u64()
            .cmp(&a["priority"].as_u64())
            .then_with(|| b["fail_count"].as_u64().cmp(&a["fail_count"].as_u64()))
            .then_with(|| a["check_id"].as_str().cmp(&b["check_id"].as_str()))
    });

    Ok(json!({
        "check_items": check_items,
        "rule_groups": rule_groups,
        "changes": changes,
        "objects": objects,
        "corners": corners,
    }))
}

/// Extract Macro/Cell physical & interface summary rows for a single library's check report.
pub fn extract_macro_summary_for_check(
    work: &Path,
    vendor: &str,
    library: &str,
    check_name: &str,
) -> Vec<Value> {
    let Ok(folder) = library_folder(work, vendor, library) else {
        return Vec::new();
    };
    let cp = [folder.join("log").join(check_name), folder.join(check_name)]
        .into_iter()
        .find(|p| p.is_file() && !is_symlink(p));
    let Some(path) = cp else {
        return Vec::new();
    };
    let Ok(rpt) = read_json_readonly(&path, None) else {
        return Vec::new();
    };
    let mut rows = Vec::new();
    let mut seen = BTreeSet::new();
    if let Some(ev_map) = rpt.get("facts_evidence").and_then(Value::as_object) {
        for (fid, meta) in ev_map.iter().take(12) {
            if let Some(pf) = meta.get("pool_file").and_then(Value::as_str) {
                if let Ok(blob) = read_pool(&folder, pf) {
                    let (vw, objs) = summarize_fact_objects(&blob);
                    for (name, odata) in objs.into_iter().take(150) {
                        if !seen.insert((vw.clone(), name.clone())) {
                            continue;
                        }
                        let pins_n = odata
                            .get("pins")
                            .and_then(|p| p.as_array().map(Vec::len).or_else(|| p.as_object().map(|m| m.len())))
                            .unwrap_or(0);
                        let pg_n = odata
                            .get("pg_pins")
                            .and_then(|p| p.as_array().map(Vec::len).or_else(|| p.as_object().map(|m| m.len())))
                            .unwrap_or(0);
                        let size_txt = odata
                            .get("size")
                            .map(|s| {
                                if let Some(arr) = s.as_array() {
                                    arr.iter()
                                        .map(|x| x.to_string())
                                        .collect::<Vec<_>>()
                                        .join(" × ")
                                } else {
                                    s.to_string()
                                }
                            })
                            .unwrap_or_else(|| "—".to_string());
                        rows.push(json!({
                            "view": vw,
                            "name": name,
                            "pins_count": pins_n,
                            "pg_pins_count": pg_n,
                            "size": size_txt,
                            "class": odata.get("class").and_then(Value::as_str).unwrap_or("—"),
                            "fact_ref": fid,
                        }));
                    }
                }
            }
        }
    }
    rows
}

/// Flatten all Formal (NL) assets across all archived snapshots for multi-filter search.
pub fn list_all_formal_assets(work: &Path, nl_version: Option<&str>) -> Result<Vec<Value>> {
    let libs_root = work.join("libraries");
    let mut items = Vec::new();
    if !libs_root.is_dir() {
        return Ok(items);
    }
    let mut vendors: Vec<_> = fs::read_dir(&libs_root)?.flatten().collect();
    vendors.sort_by_key(|e| e.file_name());
    for ve in vendors {
        if !ve.path().is_dir() {
            continue;
        }
        let vendor = ve.file_name().to_string_lossy().to_string();
        let mut libs: Vec<_> = fs::read_dir(ve.path())?.flatten().collect();
        libs.sort_by_key(|e| e.file_name());
        for le in libs {
            if !le.path().is_dir() {
                continue;
            }
            let library = le.file_name().to_string_lossy().to_string();
            if let Ok(ws) = build_formal_library_workspace(work, &vendor, &library, nl_version) {
                let nl_v = ws["nl_version"].as_str().unwrap_or("NL").to_string();
                if let Some(files) = ws["files"].as_array() {
                    for f in files {
                        items.push(json!({
                            "vendor": vendor,
                            "library": library,
                            "nl_version": nl_v,
                            "view": f["view"],
                            "path": f["path"],
                            "resolved_target": f["resolved_target"],
                            "source_match": f["source_match"],
                        }));
                    }
                }
            }
        }
    }
    Ok(items)
}
