//! Rust SSR context builders for the original 29 Jinja2 templates in
//! `src/ai_lib_qor/workbench/templates/` and `src/ai_lib_qor/reporting/web_fragments/`.
//!
//! Strictly read-only on page load: NEVER scans RAW directories, NEVER mutates
//! immutable history, and reads only archived JSONs / FileIndex / Catalog projections.

use crate::deep_views::build_library_tracks_info;
use crate::error::{Result, WorkbenchError};
use crate::v2_viewmodels::{
    build_v2_check_enrichments, build_v2_formal_health, build_v2_organizer_state,
    build_v2_single_rev_summary, build_v2_timeline_and_evolution,
};
use chrono::Utc;
use qor_agent::{
    SkillSummary, agent_config_status, discover_skills, discover_work_libraries,
    latest_check_report_path,
};
use qor_application::{
    acceptance_status, build_index, load_deliveries, load_effective_history,
    load_library_check_policy,
};
use qor_checks::{builtin_plugins, parse_pvt_from_path};
use qor_sources::config_reader::{load_work_config, raw_root_values};
use qor_sources::layout::{archive_files, library_folder};
use qor_versions::{is_symlink, read_json_readonly};
use serde_json::{Map, Value, json};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;

pub fn format_bytes(bytes: u64) -> String {
    const UNITS: &[&str] = &["B", "KB", "MB", "GB", "TB"];
    let mut val = bytes as f64;
    let mut idx = 0usize;
    while val >= 1024.0 && idx + 1 < UNITS.len() {
        val /= 1024.0;
        idx += 1;
    }
    if idx == 0 {
        format!("{bytes} B")
    } else {
        format!("{val:.1} {}", UNITS[idx])
    }
}

fn dir_size_bytes(path: &Path) -> u64 {
    let mut total = 0u64;
    if let Ok(entries) = fs::read_dir(path) {
        for e in entries.flatten() {
            let p = e.path();
            if is_symlink(&p) {
                continue;
            }
            if let Ok(m) = e.metadata() {
                if m.is_file() {
                    total += m.len();
                } else if m.is_dir() {
                    total += dir_size_bytes(&p);
                }
            }
        }
    }
    total
}

fn library_ip_type(work_cfg: &Map<String, Value>, vendor: &str, library: &str) -> String {
    work_cfg
        .get("libraries")
        .and_then(Value::as_object)
        .and_then(|libs| libs.get(vendor))
        .and_then(Value::as_object)
        .and_then(|v| v.get(library))
        .and_then(Value::as_object)
        .and_then(|l| l.get("ip_type"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_string()
}

/// Global context shared by `path_base.html` across every page.
pub fn common_context(
    work: &Path,
    csrf: &str,
    cur_vendor: &str,
    cur_library: &str,
) -> Result<Map<String, Value>> {
    let work_cfg = load_work_config(work, false).unwrap_or_default();
    let libs = discover_work_libraries(work)?;

    let mut all_libs = Vec::new();
    let mut vendor_counts: BTreeMap<String, usize> = BTreeMap::new();
    let mut iptype_counts: BTreeMap<String, usize> = BTreeMap::new();

    for (v, l, _) in &libs {
        let ip_type = library_ip_type(&work_cfg, v, l);
        *vendor_counts.entry(v.clone()).or_insert(0) += 1;
        if !ip_type.is_empty() {
            *iptype_counts.entry(ip_type.clone()).or_insert(0) += 1;
        }
        all_libs.push(json!({
            "vendor": v,
            "library": l,
            "ip_type": ip_type,
        }));
    }

    let total_libs = all_libs.len();
    let sidebar_compact = total_libs > 50;
    let sidebar_grouped = !sidebar_compact && total_libs > 8 && vendor_counts.len() > 1;
    let sidebar_libs = if sidebar_compact {
        let mut subset: Vec<Value> = all_libs
            .iter()
            .filter(|x| {
                x["vendor"].as_str() == Some(cur_vendor)
                    && x["library"].as_str() == Some(cur_library)
            })
            .cloned()
            .collect();
        for item in &all_libs {
            if subset.len() >= 24 {
                break;
            }
            if !subset.contains(item) {
                subset.push(item.clone());
            }
        }
        subset
    } else {
        all_libs
    };

    let sidebar_vendors: Vec<Value> = vendor_counts
        .into_iter()
        .map(|(k, v)| json!([k, v]))
        .collect();
    let sidebar_ip_types: Vec<Value> = iptype_counts
        .into_iter()
        .map(|(k, v)| json!([k, v]))
        .collect();

    let diff_cmd = work_cfg
        .get("diff_command")
        .and_then(Value::as_str)
        .unwrap_or("vimdiff")
        .to_string();

    let agent_st = agent_config_status(work).ok();
    let skills_sum: Vec<SkillSummary> = discover_skills(work)
        .iter()
        .map(SkillSummary::from)
        .collect();
    let mut ctx = Map::new();
    ctx.insert("csrf".into(), json!(csrf));
    ctx.insert("work_root".into(), json!(work.to_string_lossy()));
    ctx.insert("diff_command".into(), json!(diff_cmd));
    ctx.insert("notice".into(), Value::Null);
    ctx.insert("all_libraries".into(), Value::Array(sidebar_libs));
    ctx.insert("all_libraries_total".into(), json!(total_libs));
    ctx.insert("sidebar_compact".into(), json!(sidebar_compact));
    ctx.insert("sidebar_grouped".into(), json!(sidebar_grouped));
    ctx.insert("sidebar_vendors".into(), Value::Array(sidebar_vendors));
    ctx.insert("sidebar_ip_types".into(), Value::Array(sidebar_ip_types));
    ctx.insert(
        "floating_agent".into(),
        agent_st
            .and_then(|s| serde_json::to_value(s).ok())
            .unwrap_or_else(|| json!({"ready_for_online_chat": false, "model": "gpt-4o-mini", "enabled": false, "base_url": "", "timeout_secs": 60, "max_tool_rounds": 6})),
    );
    ctx.insert(
        "floating_skills".into(),
        serde_json::to_value(&skills_sum).unwrap_or_else(|_| json!([])),
    );
    Ok(ctx)
}

fn read_latest_check_summary(folder: &Path) -> Option<Value> {
    let rpt_path = latest_check_report_path(folder)?;
    let val = read_json_readonly(&rpt_path, None).ok()?;
    let checks = val
        .get("checks")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    let mut fail = 0usize;
    let mut inc = 0usize;
    let mut pass = 0usize;
    for c in &checks {
        match c.get("result").and_then(Value::as_str).unwrap_or("") {
            "FAIL" => fail += 1,
            "PASS" => pass += 1,
            _ => inc += 1,
        }
    }
    let (q_code, q_cls, q_text) = if fail > 0 {
        ("FAIL", "failed", "质检失败")
    } else if inc > 0 || pass == 0 {
        ("PARTIAL", "partial", "部分覆盖 / 无法判定")
    } else {
        ("SCOPE_PASS", "ok", "已覆盖范围通过")
    };
    Some(json!({
        "check_name": rpt_path.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default(),
        "revision": val.get("revision").cloned().unwrap_or(Value::Null),
        "baseline": val.get("baseline").cloned().unwrap_or(Value::Null),
        "run_at": val.get("run_at").cloned().unwrap_or(Value::Null),
        "state": val.get("state").cloned().unwrap_or(json!("SUCCEEDED")),
        "quality_code": q_code,
        "quality_cls": q_cls,
        "quality_text": q_text,
        "failed_checks": fail,
        "inconclusive_checks": inc,
        "pass_checks": pass,
    }))
}

fn load_saved_index_or_build(work: &Path, vendor: &str, library: &str, folder: &Path) -> Option<Value> {
    let idx_path = folder.join("file_index.json");
    if idx_path.is_file() && !is_symlink(&idx_path) {
        if let Ok(v) = read_json_readonly(&idx_path, None) {
            return Some((*v).clone());
        }
    }
    build_index(work, vendor, library).ok()
}

/// Build full context for original `path_overview.html`.
pub fn build_overview_context(
    work: &Path,
    csrf: &str,
    params: &BTreeMap<String, String>,
) -> Result<Map<String, Value>> {
    let mut ctx = common_context(work, csrf, "", "")?;
    let work_cfg = load_work_config(work, false).unwrap_or_default();
    let libs_raw = discover_work_libraries(work)?;

    let mut libraries = Vec::new();
    let mut vendors_set = BTreeSet::new();
    let mut ip_types_set = BTreeSet::new();
    let mut total_deliveries = 0usize;
    let mut total_revisions = 0usize;
    let mut with_effective = 0usize;
    let mut accepted_libs = 0usize;
    let mut index_fresh = 0usize;
    let mut index_stale = 0usize;
    let mut index_missing = 0usize;
    let mut issues = 0usize;
    let mut raw_changes = Vec::new();
    let mut nl_changes = Vec::new();
    let mut json_rows = Vec::new();
    let mut json_counts: BTreeMap<String, usize> = BTreeMap::new();

    for (vendor, library, folder) in &libs_raw {
        vendors_set.insert(vendor.clone());
        let ip_type = library_ip_type(&work_cfg, vendor, library);
        if !ip_type.is_empty() {
            ip_types_set.insert(ip_type.clone());
        }

        let deliveries = archive_files(folder, "delivery", "delivery_*.json").unwrap_or_default();
        let formals = archive_files(folder, "formal", "formal_*.json").unwrap_or_default();
        let history = load_effective_history(folder, library, None).unwrap_or_default();

        total_deliveries += deliveries.len();
        total_revisions += history.len();
        if !history.is_empty() {
            with_effective += 1;
        }
        let latest_rev = history
            .last()
            .and_then(|(_, _, d)| d.get("revision").and_then(Value::as_str))
            .map(ToString::to_string);

        let acc = acceptance_status(work, vendor, library, 5, None).ok();
        let accepted_rev = acc
            .as_ref()
            .and_then(|a| a.get("accepted_revision").and_then(Value::as_str))
            .map(ToString::to_string);
        if accepted_rev.is_some() {
            accepted_libs += 1;
        }

        let idx_path = folder.join("file_index.json");
        let manifest_path = folder.join(".file_index_manifest.json");
        let (index_status, index_refreshed_at, err_msg) = if !idx_path.is_file() {
            index_missing += 1;
            ("MISSING", None, Some("索引未生成，请刷新 L3".to_string()))
        } else if manifest_path.is_file() {
            index_fresh += 1;
            let refreshed = read_json_readonly(&manifest_path, None)
                .ok()
                .and_then(|m| m.get("updated_at").and_then(Value::as_str).map(ToString::to_string));
            ("FRESH", refreshed, None)
        } else {
            index_stale += 1;
            ("STALE", None, Some("归档已更新，索引待刷新 (L3)".to_string()))
        };
        if err_msg.is_some() {
            issues += 1;
        }

        let latest_check = read_latest_check_summary(folder);

        // View counts from latest effective
        let mut view_counts: BTreeMap<String, usize> = BTreeMap::new();
        if let Some((_, _, ev)) = history.last() {
            if let Some(views) = ev.get("views").and_then(Value::as_object) {
                for (vk, vm) in views {
                    let cnt: usize = vm
                        .as_object()
                        .map(|m| m.values().filter_map(Value::as_array).map(Vec::len).sum())
                        .unwrap_or(0);
                    if cnt > 0 {
                        view_counts.insert(vk.clone(), cnt);
                    }
                }
            }
        }

        // Collect recent raw delivery rows for Activity tab
        for dp in deliveries.iter().rev().take(3) {
            if let Ok(dval) = read_json_readonly(dp, None) {
                let ver = dval.get("version").and_then(Value::as_str).unwrap_or("");
                let vdate = dval.get("version_date").and_then(Value::as_str).unwrap_or("");
                let mut vc_map = Map::new();
                let mut fcnt = 0usize;
                if let Some(vs) = dval.get("views").and_then(Value::as_object) {
                    for (vk, arr) in vs {
                        let n = arr.as_array().map(Vec::len).unwrap_or(0);
                        fcnt += n;
                        vc_map.insert(vk.clone(), json!(n));
                    }
                }
                let dmtime = dval
                    .get("directory_mtime")
                    .and_then(Value::as_str)
                    .unwrap_or(vdate);
                let event_at = if !vdate.is_empty() { vdate } else { dmtime };
                raw_changes.push(json!({
                    "vendor": vendor,
                    "library": library,
                    "version": ver,
                    "version_date": vdate,
                    "directory_mtime": dmtime,
                    "archived_at": dmtime,
                    "event_at": event_at,
                    "event_time_source": if !vdate.is_empty() { "version_date" } else { "directory_mtime" },
                    "file_count": fcnt,
                    "view_counts": Value::Object(vc_map),
                    "adoption_status": if !history.is_empty() { "ADOPTED" } else { "PENDING" },
                    "eff_status": if !history.is_empty() { "ADOPTED" } else { "PENDING" },
                    "eff_label": if !history.is_empty() { "已纳入有效版本" } else { "待纳入" },
                    "is_new_library": deliveries.len() == 1,
                }));
                *json_counts.entry("L1".to_string()).or_insert(0) += 1;
                let fname = dp
                    .file_name()
                    .map(|n| n.to_string_lossy().to_string())
                    .unwrap_or_default();
                let rel_p = dp
                    .strip_prefix(work)
                    .unwrap_or(dp)
                    .to_string_lossy()
                    .to_string();
                json_rows.push(json!({
                    "layer": "L1",
                    "layer_label": "L1 归档",
                    "category": "RAW 交付快照",
                    "scope": "delivery",
                    "status": "unchanged",
                    "status_label": "已归档",
                    "status_note": "",
                    "tag_cls": "tag-ok",
                    "exists": true,
                    "vendor": vendor,
                    "library": library,
                    "business_ip": Value::Null,
                    "revision": Value::Null,
                    "filename": fname,
                    "rel_path": rel_p,
                    "updated_at": dmtime,
                    "size_text": format_bytes(fs::metadata(dp).map(|m| m.len()).unwrap_or(0)),
                    "action_kind": "library",
                    "pointer_badge": Value::Null,
                }));
            }
        }
        for fp in formals.iter().rev().take(2) {
            if let Ok(fval) = read_json_readonly(fp, None) {
                let nl_v = fval
                    .get("nl_version")
                    .or_else(|| fval.get("formal_version"))
                    .and_then(Value::as_str)
                    .unwrap_or("NL");
                let cap = fval
                    .get("captured_at")
                    .or_else(|| fval.get("scanned_at"))
                    .and_then(Value::as_str)
                    .unwrap_or("");
                nl_changes.push(json!({
                    "vendor": vendor,
                    "library": library,
                    "nl_version": nl_v,
                    "snapshot_id": fval.get("snapshot_id").cloned().unwrap_or(Value::Null),
                    "captured_at": cap,
                    "event_at": cap,
                    "archived_at": cap,
                    "change_kind": if formals.len() == 1 { "INITIAL" } else { "UPDATED" },
                    "file_count": fval.get("file_count").cloned().unwrap_or(json!(0)),
                    "delta_summary": "",
                }));
            }
        }

        let tracks_bundle = build_library_tracks_info(work, vendor, library, None);
        let t_info = &tracks_bundle["track_info"];
        let is_multi = t_info["is_multi_track"].as_bool().unwrap_or(false);
        let ip_list = t_info["ip_list"].clone();
        let avail_tracks = tracks_bundle["available_tracks"].clone();
        let acc_track_cnt = avail_tracks
            .as_array()
            .map(|a| a.iter().filter(|t| t["accepted_revision"].is_string()).count())
            .unwrap_or(0);
        let nr_cnt = t_info["needs_review"]["conflicts"].as_array().map(Vec::len).unwrap_or(0)
            + t_info["needs_review"]["unassigned"].as_array().map(Vec::len).unwrap_or(0);

        libraries.push(json!({
            "vendor": vendor,
            "library": library,
            "ip_type": ip_type,
            "delivery_count": deliveries.len(),
            "formal_count": formals.len(),
            "revision_count": history.len(),
            "latest_revision": latest_rev,
            "accepted_revision": accepted_rev,
            "index_status": index_status,
            "index_refreshed_at": index_refreshed_at,
            "error": err_msg,
            "is_multi_track": is_multi,
            "ip_list": ip_list,
            "track_items": avail_tracks,
            "accepted_track_count": acc_track_cnt,
            "needs_review_count": nr_cnt,
            "unadopted_new_files_count": 0,
            "latest_check": latest_check,
            "view_counts": view_counts,
            "raw_verification_note": Value::Null,
            "formal_verification_notes": {},
            "source_verifications": {"RAW": Value::Null, "FORMAL": {}},
        }));
    }

    let req_view = params
        .get("view")
        .map(|s| s.trim().to_lowercase())
        .unwrap_or_default();
    let req_pipe = params
        .get("pipe_tab")
        .map(|s| s.trim().to_lowercase())
        .unwrap_or_default();
    let (active_domain, active_pipeline_tab) = match req_view.as_str() {
        "layers" | "json" | "history" => ("pipeline", req_view.as_str()),
        "pipeline" => (
            "pipeline",
            if matches!(req_pipe.as_str(), "layers" | "json" | "history") {
                req_pipe.as_str()
            } else {
                "layers"
            },
        ),
        "activity" | "libraries" | "catalog" | "config" => (req_view.as_str(), "layers"),
        _ => ("libraries", "layers"),
    };
    let active_view = if active_domain == "pipeline" {
        active_pipeline_tab
    } else {
        active_domain
    };

    let raw_roots_list: Vec<String> = raw_root_values(&work_cfg)
        .into_iter()
        .map(|p| p.to_string_lossy().into_owned())
        .collect();
    let raw_roots_ready: Vec<Value> = raw_roots_list
        .iter()
        .map(|p| {
            let exists = Path::new(p).is_dir();
            json!({
                "path": p,
                "exists": exists,
                "readable": exists,
                "status": if exists { "READY" } else { "MISSING" }
            })
        })
        .collect();
    let formal_root = work_cfg
        .get("formal_root")
        .or_else(|| work_cfg.get("nl_root"))
        .and_then(Value::as_str)
        .unwrap_or("");
    let formal_ver = work_cfg
        .get("nl_version")
        .or_else(|| work_cfg.get("formal_version"))
        .and_then(Value::as_str)
        .unwrap_or("");

    let total_bytes = dir_size_bytes(work);
    let cache_bytes = dir_size_bytes(&work.join(".catalog"));
    let auth_bytes = total_bytes.saturating_sub(cache_bytes);

    let mut vendor_counts: BTreeMap<String, usize> = BTreeMap::new();
    for row in &libraries {
        if let Some(v) = row["vendor"].as_str() {
            *vendor_counts.entry(v.to_string()).or_insert(0) += 1;
        }
    }
    let vendor_summary: Vec<Value> = vendor_counts
        .into_iter()
        .map(|(k, v)| json!([k, v]))
        .collect();

    let totals = json!({
        "vendors": vendors_set.len(),
        "libraries": libraries.len(),
        "deliveries": total_deliveries,
        "revisions": total_revisions,
        "libraries_with_effective": with_effective,
        "index_fresh": index_fresh,
        "index_stale_or_unverified": index_stale,
        "index_missing": index_missing,
        "unadopted_new_files": 0,
    });

    let mut cfg_val = Value::Object(work_cfg.clone());
    if let Some(obj) = cfg_val.as_object_mut() {
        obj.insert("raw_roots".into(), json!(raw_roots_list));
    }

    ctx.insert("libraries".into(), Value::Array(libraries.clone()));
    ctx.insert("libraries_total".into(), json!(libraries.len()));
    ctx.insert("libraries_lazy".into(), json!(false));
    ctx.insert("libraries_pagination".into(), Value::Null);
    ctx.insert("vendor_summary".into(), Value::Array(vendor_summary));
    ctx.insert("large_workspace".into(), json!(libraries.len() > 50));
    ctx.insert("config".into(), cfg_val);
    ctx.insert(
        "runtime_settings".into(),
        json!({
            "max_workers": 2,
            "index_page_size": 100,
            "json_inventory_page_size": 100,
        }),
    );
    ctx.insert(
        "effective_liberty_filter".into(),
        json!({"enabled": true, "threshold": 12, "patterns": []}),
    );
    let multi_track_libs = libraries
        .iter()
        .filter(|l| l.get("is_multi_track").and_then(Value::as_bool).unwrap_or(false))
        .count();
    let mut needs_review_libraries: Vec<Value> = Vec::new();
    for (vendor, library, folder) in &libs_raw {
        let mut reasons: Vec<String> = Vec::new();
        let ip_part = folder.join("ip_partition.json");
        if ip_part.is_file() {
            if let Ok(doc) = read_json_readonly(&ip_part, None) {
                let un = doc
                    .get("needs_review")
                    .and_then(|n| n.get("unassigned"))
                    .and_then(Value::as_array)
                    .map(Vec::len)
                    .unwrap_or(0);
                let cf = doc
                    .get("needs_review")
                    .and_then(|n| n.get("conflicts"))
                    .and_then(Value::as_array)
                    .map(Vec::len)
                    .unwrap_or(0);
                if un > 0 {
                    reasons.push(format!("有 {un} 批交付未分配业务 IP"));
                }
                if cf > 0 {
                    reasons.push(format!("有 {cf} 项业务 IP 归属冲突"));
                }
            }
        }
        if !reasons.is_empty() {
            needs_review_libraries.push(json!({
                "vendor": vendor,
                "library": library,
                "reason": reasons.join("；"),
                "reasons": reasons,
            }));
        }
    }
    let formal_health_ov = json!({
        "configured": !formal_root.is_empty(),
        "formal_root": formal_root,
        "formal_version": formal_ver,
        "snapshots_count": nl_changes.len(),
        "status": if !nl_changes.is_empty() { "RECORDED" } else if !formal_root.is_empty() { "READY" } else { "UNCONFIGURED" },
    });

    ctx.insert("formal_health".into(), formal_health_ov);
    ctx.insert(
        "summary".into(),
        json!({
            "vendors": vendors_set.len(),
            "libraries": libraries.len(),
            "with_effective": with_effective,
            "accepted": accepted_libs,
            "revisions": total_revisions,
            "issues": issues,
            "multi_track_libraries": multi_track_libs,
            "needs_review_total": needs_review_libraries.len(),
        }),
    );
    ctx.insert(
        "refresh_info".into(),
        json!({
            "work": work.to_string_lossy(),
            "totals": totals,
            "last_by_layer": {},
            "recent_runs": [],
            "libraries": libraries,
        }),
    );
    ctx.insert(
        "storage_display".into(),
        json!({
            "total": format_bytes(total_bytes),
            "auth": format_bytes(auth_bytes),
            "cache": format_bytes(cache_bytes),
        }),
    );
    let j_total = json_rows.len();
    json_counts.insert("total".to_string(), j_total);
    json_counts.insert("updated".to_string(), 0);
    json_counts.insert("issue".to_string(), 0);
    json_counts.insert("unchanged".to_string(), j_total);
    ctx.insert(
        "json_inventory".into(),
        json!({
            "rows": json_rows,
            "total": j_total,
            "total_all": j_total,
            "filtered_total": j_total,
            "counts": json_counts,
            "page": 1,
            "page_size": 100,
            "total_pages": 1,
            "has_prev": false,
            "has_next": false,
            "query": {
                "json_layer": "",
                "json_status": "",
                "json_scope": "",
                "json_lib": "",
                "json_q": "",
                "json_sort": "",
                "json_page": 1,
            },
            "filters": {},
        }),
    );
    ctx.insert("json_inventory_lazy".into(), json!(false));
    ctx.insert(
        "activity".into(),
        json!({
            "work": work.to_string_lossy(),
            "now": Utc::now().format("%Y-%m-%dT%H:%M:%SZ").to_string(),
            "window_days": 7,
            "window_label": "近 7 天",
            "time_basis": "delivery",
            "time_basis_label": "按交付日期",
            "cutoff": "",
            "readiness": {
                "config_exists": work.join("path_sources.json").is_file() || work.join("work_config.json").is_file(),
                "raw_status": if raw_roots_ready.iter().any(|r| r["exists"] == true) { "READY" } else { "MISSING" },
                "raw_roots": raw_roots_ready,
                "formal_status": if !formal_root.is_empty() && Path::new(formal_root).is_dir() { "READY" } else { "UNCONFIGURED" },
                "formal_root": formal_root,
                "formal_version": formal_ver,
                "formal_observation_status": "COMPLETE",
                "formal_independent_count": 0,
                "formal_warning_count": 0,
                "libraries_total": libraries.len(),
                "libraries_with_effective": with_effective,
                "indexes_ready": index_fresh,
                "indexes_issue": index_stale + index_missing,
                "skip_parse_views": ["CDL", "SPICE", "VERILOG"],
                "initial_delivery_tail": 3,
                "liberty_filter_enabled": true,
                "liberty_filter_threshold": 12,
            },
            "counts": {
                "new_libraries": 0,
                "raw_deliveries": raw_changes.len(),
                "new_library_deliveries": 0,
                "existing_library_deliveries": raw_changes.len(),
                "raw_libraries_touched": libraries.len(),
                "nl_changes": nl_changes.len(),
                "nl_libraries_touched": nl_changes.len(),
            },
            "raw_changes_truncated": false,
            "raw_changes_shown": raw_changes.len(),
            "raw_changes": raw_changes,
            "nl_changes": nl_changes,
        }),
    );
    ctx.insert("activity_lazy".into(), json!(false));
    ctx.insert("active_view".into(), json!(active_view));
    ctx.insert("active_domain".into(), json!(active_domain));
    ctx.insert("active_pipeline_tab".into(), json!(active_pipeline_tab));
    ctx.insert(
        "ip_types".into(),
        json!(ip_types_set.into_iter().collect::<Vec<_>>()),
    );
    let mut triage_items: Vec<(u8, Value)> = Vec::new();
    let mut triage_fail = 0usize;
    let mut triage_compose = 0usize;
    let mut triage_signoff = 0usize;
    for lib in &libraries {
        let v = lib["vendor"].as_str().unwrap_or("");
        let l = lib["library"].as_str().unwrap_or("");
        let del_cnt = lib["delivery_count"].as_u64().unwrap_or(0);
        let latest_rev = lib["latest_revision"].as_str();
        let accepted_rev = lib["accepted_revision"].as_str();
        let nr_cnt = lib["needs_review_count"].as_u64().unwrap_or(0);
        let verdict = lib
            .get("latest_check")
            .and_then(|c| c.get("verdict").or_else(|| c.get("overall")))
            .and_then(Value::as_str)
            .unwrap_or("");
        let fail_cnt = lib
            .get("latest_check")
            .and_then(|c| c.get("fail_count"))
            .and_then(Value::as_u64)
            .unwrap_or(0);

        if verdict == "FAIL" || fail_cnt > 0 {
            triage_fail += 1;
            triage_items.push((
                1,
                json!({
                    "priority": 1,
                    "vendor": v,
                    "library": l,
                    "badge": "检查失败",
                    "tag_cls": "tag-failed",
                    "summary": format!("最新质量检查检出 {} 项阻断失败，需复核差异与规则证据", fail_cnt.max(1)),
                    "tab": "checks",
                    "action_label": "查看失败规则 →",
                }),
            ));
        } else if del_cnt > 0 && latest_rev.is_none() {
            triage_compose += 1;
            triage_items.push((
                2,
                json!({
                    "priority": 2,
                    "vendor": v,
                    "library": l,
                    "badge": "待组建",
                    "tag_cls": "tag-partial",
                    "summary": format!("已归档 {} 批 RAW 交付，尚未合成有效版本", del_cnt),
                    "tab": "deliveries",
                    "action_label": "前往有效版组建 →",
                }),
            ));
        } else if nr_cnt > 0 {
            triage_compose += 1;
            triage_items.push((
                3,
                json!({
                    "priority": 3,
                    "vendor": v,
                    "library": l,
                    "badge": "IP 待复核",
                    "tag_cls": "tag-partial",
                    "summary": format!("存在 {} 项业务 IP 归属冲突或未分配交付", nr_cnt),
                    "tab": "deliveries",
                    "action_label": "核对 IP 分轨 →",
                }),
            ));
        } else if let Some(lrev) = latest_rev
            && accepted_rev != Some(lrev)
        {
            triage_signoff += 1;
            let detail = if let Some(arev) = accepted_rev {
                format!("最新版本 {lrev} 尚未人工签核（当前已签核 {arev}）")
            } else {
                format!("最新有效版 {lrev} 尚未人工签核放行")
            };
            triage_items.push((
                4,
                json!({
                    "priority": 4,
                    "vendor": v,
                    "library": l,
                    "badge": "待签核",
                    "tag_cls": "tag-updated",
                    "summary": detail,
                    "tab": "ops",
                    "action_label": "前往版本签核 →",
                }),
            ));
        }
    }
    triage_items.sort_by(|a, b| {
        a.0.cmp(&b.0)
            .then_with(|| {
                a.1["vendor"]
                    .as_str()
                    .unwrap_or("")
                    .cmp(b.1["vendor"].as_str().unwrap_or(""))
            })
            .then_with(|| {
                a.1["library"]
                    .as_str()
                    .unwrap_or("")
                    .cmp(b.1["library"].as_str().unwrap_or(""))
            })
    });
    let triage_list: Vec<Value> = triage_items.into_iter().map(|(_, v)| v).collect();

    ctx.insert("triage_items".into(), Value::Array(triage_list.clone()));
    ctx.insert(
        "triage_counts".into(),
        json!({
            "total": triage_list.len(),
            "fail": triage_fail,
            "compose": triage_compose,
            "signoff": triage_signoff,
        }),
    );
    ctx.insert("needs_review_libraries".into(), Value::Array(needs_review_libraries));
    Ok(ctx)
}

/// Build PVT/RC inventory object matching `pvt_inventory_panel.html`.
pub fn build_pvt_inventory_value(files: &[(String, String, String)]) -> Value {
    let mut rows = Vec::new();
    let mut proc_cnt: BTreeMap<String, usize> = BTreeMap::new();
    let mut volt_cnt: BTreeMap<String, usize> = BTreeMap::new();
    let mut temp_cnt: BTreeMap<String, usize> = BTreeMap::new();
    let mut rc_base_cnt: BTreeMap<String, usize> = BTreeMap::new();
    let mut lib_files = 0usize;
    let mut db_files = 0usize;

    for (view, path, version) in files {
        if view != "LIBERTY" && view != "DB" {
            continue;
        }
        if view == "LIBERTY" {
            lib_files += 1;
        } else {
            db_files += 1;
        }
        let p = parse_pvt_from_path(path, None);
        if !p.process.is_empty() {
            *proc_cnt.entry(p.process.clone()).or_insert(0) += 1;
        }
        if !p.voltage.is_empty() {
            *volt_cnt.entry(p.voltage.clone()).or_insert(0) += 1;
        }
        if !p.temperature.is_empty() {
            *temp_cnt.entry(p.temperature.clone()).or_insert(0) += 1;
        }
        let rc_base = if p.rc.is_empty() { "未识别".to_string() } else { p.rc.clone() };
        *rc_base_cnt.entry(rc_base.clone()).or_insert(0) += 1;

        rows.push(json!({
            "view": view,
            "path": path,
            "version": version,
            "process": if p.process.is_empty() { "未识别" } else { &p.process },
            "voltage": if p.voltage.is_empty() { "未识别" } else { &p.voltage },
            "temperature": if p.temperature.is_empty() { "未识别" } else { &p.temperature },
            "rc": rc_base,
            "rc_base": rc_base,
            "cc_axis": "未标注",
            "temp_scaled": if p.rc.ends_with("_T") { "T" } else { "" },
            "models": p.models,
            "corner_key": format!("{}/{}/{}/{}", p.process, p.voltage, p.temperature, p.rc),
            "lib_count": if view == "LIBERTY" { 1 } else { 0 },
            "db_count": if view == "DB" { 1 } else { 0 },
            "pairing": if view == "LIBERTY" { "LIB_ONLY" } else { "DB_ONLY" },
        }));
    }

    let to_facets = |m: BTreeMap<String, usize>| -> Vec<Value> {
        m.into_iter()
            .map(|(v, c)| json!({"value": v, "count": c}))
            .collect()
    };

    json!({
        "has_timing_views": lib_files + db_files > 0,
        "summary": {
            "total_corners": rows.len(),
            "lib_files": lib_files,
            "db_files": db_files,
            "paired_corners": 0,
            "lib_only_corners": lib_files,
            "db_only_corners": db_files,
            "process_count": proc_cnt.len(),
            "voltage_count": volt_cnt.len(),
            "temperature_count": temp_cnt.len(),
            "rc_count": rc_base_cnt.len(),
            "rc_base_count": rc_base_cnt.len(),
            "cc_axis_count": 0,
            "temp_scaled_count": 0,
            "context_count": 1,
        },
        "facets": {
            "processes": to_facets(proc_cnt),
            "voltages": to_facets(volt_cnt),
            "temperatures": to_facets(temp_cnt),
            "rc_bases": to_facets(rc_base_cnt),
            "cc_axes": [],
            "temp_scaled": [],
            "models": [],
            "contexts": [],
        },
        "rows": rows,
        "corners": rows,
    })
}

/// Build `active_check_view` / `check_view_page` data structure matching `analysis_modes/check.html` and `check_rules.html`.
pub fn build_check_view_value(
    work: &Path,
    vendor: &str,
    library: &str,
    check_name: &str,
) -> Result<Value> {
    let folder = library_folder(work, vendor, library)?;
    let candidates = [folder.join("log").join(check_name), folder.join(check_name)];
    let cp = candidates
        .into_iter()
        .find(|p| p.is_file() && !is_symlink(p))
        .ok_or_else(|| WorkbenchError::NotFound(format!("check report not found: {check_name}")))?;

    let report = read_json_readonly(&cp, None)?;
    let checks_raw = report
        .get("checks")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();

    let mut fail_c = 0usize;
    let mut inc_c = 0usize;
    let mut pass_c = 0usize;
    for c in &checks_raw {
        match c.get("result").and_then(Value::as_str).unwrap_or("") {
            "FAIL" => fail_c += 1,
            "PASS" => pass_c += 1,
            _ => inc_c += 1,
        }
    }
    let (q_code, q_cls, q_text) = if fail_c > 0 {
        ("FAIL", "failed", "质检失败")
    } else if inc_c > 0 || pass_c == 0 {
        ("PARTIAL", "partial", "部分覆盖 / 无法判定")
    } else {
        ("SCOPE_PASS", "ok", "已覆盖范围通过")
    };

    let mut parse_counts: BTreeMap<String, usize> = BTreeMap::new();
    let mut source_counts: BTreeMap<String, usize> = BTreeMap::new();
    let mut view_cov_map: BTreeMap<String, (usize, usize, usize)> = BTreeMap::new();
    let mut file_rows = Vec::new();
    let mut views_present = BTreeSet::new();

    // Map (view, path) -> fact_id from report.facts_evidence if available
    let mut fact_ref_by_vp: BTreeMap<(String, String), String> = BTreeMap::new();
    if let Some(ev_map) = report.get("facts_evidence").and_then(Value::as_object) {
        for (fid, meta) in ev_map {
            let vw = meta.get("view").and_then(Value::as_str).unwrap_or("");
            let p = meta
                .get("path")
                .or_else(|| meta.get("relative_path"))
                .and_then(Value::as_str)
                .unwrap_or("");
            if !vw.is_empty() && !p.is_empty() {
                fact_ref_by_vp.insert((vw.to_string(), p.to_string()), fid.clone());
            }
        }
    }

    if let Some(files) = report.get("files").and_then(Value::as_array) {
        for f in files {
            let view = f.get("view").and_then(Value::as_str).unwrap_or("").to_string();
            let path = f.get("path").and_then(Value::as_str).unwrap_or("").to_string();
            let ver = f.get("version").and_then(Value::as_str).unwrap_or("").to_string();
            let raw_ps = f
                .get("status")
                .or_else(|| f.get("parse_status"))
                .and_then(Value::as_str)
                .unwrap_or("NOT_CHECKED");
            let ps = match raw_ps {
                "COMPLETE" | "PARTIAL" | "PARSED" => "PARSED",
                "FAILED" => "FAILED",
                other => other,
            };
            *parse_counts.entry(ps.to_string()).or_insert(0) += 1;
            *source_counts.entry("CURRENT".to_string()).or_insert(0) += 1;
            let entry = view_cov_map.entry(view.clone()).or_insert((0, 0, 0));
            entry.0 += 1;
            if ps == "PARSED" {
                entry.1 += 1;
            } else if ps == "FAILED" {
                entry.2 += 1;
            }
            if !view.is_empty() {
                views_present.insert(view.clone());
            }
            let fref = f
                .get("fact_ref")
                .or_else(|| f.get("facts_ref"))
                .and_then(Value::as_str)
                .map(ToString::to_string)
                .or_else(|| fact_ref_by_vp.get(&(view.clone(), path.clone())).cloned());
            file_rows.push(json!({
                "view": view,
                "path": path,
                "source_status": "CURRENT",
                "baseline_version": "",
                "target_version": ver,
                "baseline_raw_path": "",
                "target_raw_path": "",
                "relocated_from": Value::Null,
                "identity_state": Value::Null,
                "identity_state_zh": "",
                "fingerprint_level": Value::Null,
                "parse_status": ps,
                "parse_note": f.get("error").or_else(|| f.get("parse_note")).and_then(Value::as_str).unwrap_or(""),
                "content_status": "NOT_COMPARED",
                "fact_ref": fref,
                "compare_old": Value::Null,
                "compare_new": Value::Null,
            }));
        }
    }

    let view_coverage: Vec<Value> = view_cov_map
        .into_iter()
        .map(|(view, (total, parsed, failed))| {
            let pct = if total > 0 {
                (parsed as f64) * 100.0 / (total as f64)
            } else {
                0.0
            };
            json!({
                "view": view,
                "total": total,
                "parsed": parsed,
                "failed": failed,
                "not_checked": total.saturating_sub(parsed + failed),
                "active_parse_pct": pct,
                "parsed_pct": pct,
                "parse_pct": pct,
            })
        })
        .collect();

    let stem = cp
        .file_stem()
        .map(|s| s.to_string_lossy().to_string())
        .unwrap_or_else(|| check_name.to_string());
    let excel_name = format!("{stem}.xlsx");
    let html_name = format!("{stem}.html");

    let single_rev_summary =
        build_v2_single_rev_summary(work, vendor, library, &report, &file_rows, &parse_counts);
    let resolved_source_version = single_rev_summary
        .get("source_version")
        .cloned()
        .unwrap_or(Value::Null);
    let (macro_hint, root_cause_summary, change_brief, identity_summary) =
        build_v2_check_enrichments(&report);

    // Enrich every check entry with pluggable plugin metadata (`category`, `description`,
    // `plugin_version`, `plugin_source`, `required_views`, `resolved_refs`) so builtin &
    // future external/custom check plugins render identically with rich grouping & filtering.
    let builtin_map: BTreeMap<String, _> = builtin_plugins()
        .into_iter()
        .map(|p| (p.name.to_string(), p))
        .collect();
    let facts_dir = folder.join("facts");
    let mut fact_by_path: BTreeMap<String, String> = BTreeMap::new();
    for ((_, p), fid) in &fact_ref_by_vp {
        fact_by_path.insert(p.clone(), fid.clone());
    }

    let checks_enriched: Vec<Value> = checks_raw
        .into_iter()
        .map(|mut c| {
            if let Some(obj) = c.as_object_mut() {
                let cid = obj
                    .get("check_id")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                let meta = builtin_map.get(&cid);
                let has_cat = obj
                    .get("category")
                    .and_then(Value::as_str)
                    .map(|s| !s.trim().is_empty())
                    .unwrap_or(false);
                if !has_cat {
                    let cat = if let Some(m) = meta {
                        m.category.to_string()
                    } else if obj.get("coverage").and_then(Value::as_str) == Some("MANIFEST") {
                        "MANIFEST".to_string()
                    } else if cid.contains("DIFF") {
                        "DIFF".to_string()
                    } else if cid.contains("PAIRING") || cid.contains("COVERAGE") {
                        "MANIFEST".to_string()
                    } else {
                        "FACTS".to_string()
                    };
                    obj.insert("category".into(), json!(cat));
                }
                let has_desc = obj
                    .get("description")
                    .and_then(Value::as_str)
                    .map(|s| !s.trim().is_empty())
                    .unwrap_or(false);
                if !has_desc {
                    if let Some(m) = meta {
                        obj.insert("description".into(), json!(m.description));
                        obj.insert("plugin_title".into(), json!(m.title));
                    } else {
                        obj.insert("description".into(), json!(cid));
                    }
                } else if let Some(m) = meta {
                    obj.entry("plugin_title".to_string())
                        .or_insert_with(|| json!(m.title));
                }
                if let Some(m) = meta {
                    obj.entry("plugin_version".to_string())
                        .or_insert_with(|| json!(m.version));
                    obj.entry("plugin_source".to_string())
                        .or_insert_with(|| json!("builtin"));
                    obj.entry("required_views".to_string())
                        .or_insert_with(|| json!(m.required_views));
                    obj.entry("requires_baseline".to_string())
                        .or_insert_with(|| json!(m.requires_baseline));
                } else {
                    obj.entry("plugin_version".to_string())
                        .or_insert_with(|| json!("custom"));
                    obj.entry("plugin_source".to_string())
                        .or_insert_with(|| json!("external"));
                    obj.entry("required_views".to_string())
                        .or_insert_with(|| json!([]));
                }

                // Resolve clickable `resolved_refs` from `evidence_refs` or `scope_file_keys`
                let has_refs = obj
                    .get("resolved_refs")
                    .and_then(Value::as_array)
                    .map(|a| !a.is_empty())
                    .unwrap_or(false);
                if !has_refs {
                    let mut refs = Vec::new();
                    let mut seen_refs = BTreeSet::new();
                    if let Some(erefs) = obj.get("evidence_refs").and_then(Value::as_array) {
                        for r in erefs.iter().filter_map(Value::as_str) {
                            if seen_refs.insert(r.to_string()) {
                                let avail = facts_dir.join(r).is_file()
                                    || report
                                        .get("facts_evidence")
                                        .and_then(Value::as_object)
                                        .map(|m| m.contains_key(r))
                                        .unwrap_or(false);
                                refs.push(json!({"name": r, "label": r, "available": avail}));
                            }
                        }
                    }
                    if refs.is_empty()
                        && let Some(keys) = obj.get("scope_file_keys").and_then(Value::as_array)
                    {
                        for k in keys.iter().filter_map(Value::as_str).take(20) {
                            let bare = k.split_once(':').map(|(_, p)| p).unwrap_or(k);
                            if let Some(fid) = fact_by_path.get(bare)
                                && seen_refs.insert(fid.clone())
                            {
                                let avail = facts_dir.join(fid).is_file()
                                    || report
                                        .get("facts_evidence")
                                        .and_then(Value::as_object)
                                        .map(|m| m.contains_key(fid))
                                        .unwrap_or(false);
                                refs.push(json!({
                                    "name": fid,
                                    "label": Path::new(bare).file_name().and_then(|n| n.to_str()).unwrap_or(bare),
                                    "available": avail,
                                }));
                            }
                        }
                    }
                    obj.insert("resolved_refs".into(), Value::Array(refs));
                }
            }
            c
        })
        .collect();

    Ok(json!({
        "vendor": vendor,
        "library": library,
        "business_ip": report.get("business_ip").cloned().unwrap_or(Value::Null),
        "ip_type": report.get("ip_type").cloned().unwrap_or(Value::Null),
        "track_id": Value::Null,
        "source_version": resolved_source_version,
        "raw_dir_summary": Value::Null,
        "identity_summary": identity_summary,
        "single_rev_summary": single_rev_summary,
        "macro_hint": macro_hint,
        "change_brief": change_brief,
        "check_name": check_name,
        "excel_name": excel_name,
        "excel_cached": cp.with_extension("xlsx").is_file(),
        "html_name": html_name,
        "html_cached": cp.with_extension("html").is_file(),
        "report": *report,
        "quality": {
            "code": q_code,
            "cls": q_cls,
            "text": q_text,
            "failed_checks": fail_c,
            "inconclusive_checks": inc_c,
            "pass_checks": pass_c,
            "failed_files": parse_counts.get("FAILED").copied().unwrap_or(0),
        },
        "formal_alignment": Value::Null,
        "delivery_delta": Value::Null,
        "doc_digest": Value::Null,
        "root_cause_summary": root_cause_summary,
        "unavailable_facts": [],
        "source_counts": source_counts,
        "parse_counts": parse_counts,
        "view_coverage": view_coverage,
        "focus_files": [],
        "file_rows": file_rows,
        "checks": checks_enriched,
        "changes": report.get("changes").cloned().unwrap_or(json!([])),
        "partial_comparisons": report.get("partial_comparisons").cloned().unwrap_or(json!([])),
        "views_present": views_present.into_iter().collect::<Vec<_>>(),
    }))
}

/// Shared ReadModel for effective version members + diff against previous revision +
/// matched check report's `parse_status`, `content_status`, `fact_ref`, and `parse_note`.
/// Consumed by BOTH SSR `build_library_context` AND paginated `/api/v1/library/members` so
/// initial render, filtering, and pagination always show 100% consistent business statuses.
pub fn build_library_members_readmodel(
    work: &Path,
    vendor: &str,
    library: &str,
    business_ip: Option<&str>,
    req_rev: Option<&str>,
    req_baseline: Option<&str>,
) -> Result<Value> {
    let folder = library_folder(work, vendor, library)?;
    let deliveries = load_deliveries(&folder, vendor, library).unwrap_or_default();
    let history = load_effective_history(&folder, library, business_ip).unwrap_or_default();
    let rev_names: Vec<String> = history
        .iter()
        .filter_map(|(_, _, ev)| ev.get("revision").and_then(Value::as_str).map(ToString::to_string))
        .collect();
    let active_rev = req_rev
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .and_then(|r| rev_names.iter().find(|x| x.as_str() == r).cloned())
        .or_else(|| rev_names.last().cloned());
    let rev_idx = active_rev
        .as_deref()
        .and_then(|r| rev_names.iter().position(|x| x == r));
    let prev_rev = rev_idx.and_then(|i| if i > 0 { rev_names.get(i - 1).cloned() } else { None });
    let active_ev = active_rev.as_deref().and_then(|r| {
        history
            .iter()
            .find(|(_, _, d)| d.get("revision").and_then(Value::as_str) == Some(r))
            .map(|(_, _, d)| d)
    });
    let prev_ev = prev_rev.as_deref().and_then(|pr| {
        history
            .iter()
            .find(|(_, _, d)| d.get("revision").and_then(Value::as_str) == Some(pr))
            .map(|(_, _, d)| d)
    });

    // Find strictly matched check report for (business_ip, active_rev, effective_baseline)
    fn baseline_norm(v: Option<&str>) -> Option<&str> {
        v.map(str::trim)
            .filter(|s| !s.is_empty() && *s != "__none__")
    }
    let eff_bl = match req_baseline.map(str::trim) {
        Some("__none__") => None,
        Some(b) if !b.is_empty() => Some(b.to_string()),
        _ => prev_rev.clone(),
    };
    let target_bl = baseline_norm(eff_bl.as_deref());
    let mut matched_report: Option<Value> = None;
    let mut fallback_report: Option<Value> = None;
    let log_dir = folder.join("log");
    if log_dir.is_dir() && active_rev.is_some() {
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
        cfiles.reverse();
        for cp in cfiles {
            if let Ok(d) = read_json_readonly(&cp, None) {
                let rep_ip = d
                    .get("business_ip")
                    .and_then(Value::as_str)
                    .map(str::trim)
                    .filter(|s| !s.is_empty());
                if rep_ip != business_ip {
                    continue;
                }
                if d.get("revision").and_then(Value::as_str) != active_rev.as_deref() {
                    continue;
                }
                if baseline_norm(d.get("baseline").and_then(Value::as_str)) == target_bl {
                    matched_report = Some((*d).clone());
                    break;
                }
                if fallback_report.is_none() {
                    fallback_report = Some((*d).clone());
                }
            }
        }
    }
    let check_doc = matched_report.or(fallback_report);

    // Index check report file status + changed file set
    let mut check_file_map: BTreeMap<(String, String), (String, String, Option<String>)> =
        BTreeMap::new();
    let mut changed_files: BTreeSet<(String, String)> = BTreeSet::new();
    if let Some(ref rep) = check_doc {
        let mut fact_by_vp: BTreeMap<(String, String), String> = BTreeMap::new();
        if let Some(ev_map) = rep.get("facts_evidence").and_then(Value::as_object) {
            for (fid, meta) in ev_map {
                let vw = meta.get("view").and_then(Value::as_str).unwrap_or("");
                let p = meta
                    .get("path")
                    .or_else(|| meta.get("relative_path"))
                    .and_then(Value::as_str)
                    .unwrap_or("");
                if !vw.is_empty() && !p.is_empty() {
                    fact_by_vp.insert((vw.to_string(), p.to_string()), fid.clone());
                }
            }
        }
        for chg in rep.get("changes").and_then(Value::as_array).into_iter().flatten() {
            let vw = chg.get("view").and_then(Value::as_str).unwrap_or("");
            let p = chg
                .get("path")
                .or_else(|| chg.get("relative_path"))
                .and_then(Value::as_str)
                .unwrap_or("");
            if !vw.is_empty() && !p.is_empty() {
                changed_files.insert((vw.to_string(), p.to_string()));
            }
        }
        for f in rep.get("files").and_then(Value::as_array).into_iter().flatten() {
            let vw = f.get("view").and_then(Value::as_str).unwrap_or("").to_string();
            let p = f.get("path").and_then(Value::as_str).unwrap_or("").to_string();
            let raw_ps = f
                .get("status")
                .or_else(|| f.get("parse_status"))
                .and_then(Value::as_str)
                .unwrap_or("NOT_CHECKED");
            let ps = match raw_ps {
                "COMPLETE" | "PARTIAL" | "PARSED" => "PARSED",
                other => other,
            }
            .to_string();
            let note = f
                .get("note")
                .or_else(|| f.get("error"))
                .or_else(|| f.get("parse_note"))
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            let fref = f
                .get("facts")
                .or_else(|| f.get("fact_ref"))
                .or_else(|| f.get("facts_ref"))
                .and_then(Value::as_str)
                .map(ToString::to_string)
                .or_else(|| fact_by_vp.get(&(vw.clone(), p.clone())).cloned());
            check_file_map.insert((vw, p), (ps, note, fref));
        }
    }

    let mut prev_map: BTreeMap<(String, String), String> = BTreeMap::new();
    if let Some(pev) = prev_ev
        && let Some(vs) = pev.get("views").and_then(Value::as_object)
    {
        for (vw, vmap) in vs {
            if let Some(obj) = vmap.as_object() {
                for (ver, arr) in obj {
                    for rel in arr.as_array().into_iter().flatten().filter_map(Value::as_str) {
                        prev_map.insert((vw.clone(), rel.to_string()), ver.clone());
                    }
                }
            }
        }
    }

    let mut rows = Vec::new();
    let mut view_counts: BTreeMap<String, usize> = BTreeMap::new();
    let mut cur_keys: BTreeSet<(String, String)> = BTreeSet::new();
    let (mut added_c, mut updated_c) = (0usize, 0usize);
    let (mut c_diff, mut c_match, mut c_parsed, mut c_unchecked) = (0usize, 0usize, 0usize, 0usize);

    if let Some(ev) = active_ev
        && let Some(views) = ev.get("views").and_then(Value::as_object)
    {
        for (view, vmap) in views {
            let Some(obj) = vmap.as_object() else { continue };
            for (ver, paths) in obj {
                let Some(arr) = paths.as_array() else { continue };
                let d_root = deliveries
                    .get(ver)
                    .and_then(|d| d.get("root"))
                    .and_then(Value::as_str)
                    .unwrap_or("");
                for rel in arr.iter().filter_map(Value::as_str) {
                    *view_counts.entry(view.clone()).or_insert(0) += 1;
                    cur_keys.insert((view.clone(), rel.to_string()));
                    let diff_status = if prev_ev.is_some() {
                        match prev_map.get(&(view.clone(), rel.to_string())) {
                            None => {
                                added_c += 1;
                                "ADDED"
                            }
                            Some(old_v) if old_v != ver => {
                                updated_c += 1;
                                "UPDATED"
                            }
                            _ => "INHERITED",
                        }
                    } else {
                        "INHERITED"
                    };
                    let (parse_status, parse_note, fact_ref) = check_file_map
                        .get(&(view.clone(), rel.to_string()))
                        .cloned()
                        .unwrap_or_else(|| ("NOT_CHECKED".to_string(), String::new(), None));
                    let (content_code, content_status) = if changed_files.contains(&(view.clone(), rel.to_string())) {
                        c_diff += 1;
                        ("DIFF", "CONFIRMED_DIFF")
                    } else if parse_status == "PARSED" {
                        if check_doc.as_ref().and_then(|r| r.get("baseline").and_then(Value::as_str)).is_some() {
                            c_match += 1;
                            ("MATCH", "MATCHED")
                        } else {
                            c_parsed += 1;
                            ("PARSED", "PARSED_ONLY")
                        }
                    } else {
                        c_unchecked += 1;
                        ("UNCHECKED", "NOT_COMPARED")
                    };
                    let abs_path = if d_root.is_empty() {
                        rel.to_string()
                    } else {
                        format!("{d_root}/{rel}")
                    };
                    rows.push(json!({
                        "view": view,
                        "relative_path": rel,
                        "path": abs_path,
                        "version": ver,
                        "diff_status": diff_status,
                        "content_code": content_code,
                        "content_status": content_status,
                        "parse_status": parse_status,
                        "parse_note": parse_note,
                        "is_removed": false,
                        "fact_ref": fact_ref,
                        "compare_old": Value::Null,
                        "compare_new": Value::Null,
                    }));
                }
            }
        }
    }

    let mut removed = Vec::new();
    if prev_ev.is_some() {
        for ((vw, rel), old_v) in &prev_map {
            if !cur_keys.contains(&(vw.clone(), rel.clone())) {
                removed.push(json!({"view": vw, "relative_path": rel, "version": old_v}));
            }
        }
    }

    Ok(json!({
        "revision": active_rev,
        "rows": rows,
        "view_counts": view_counts,
        "diff_counts": {"added": added_c, "updated": updated_c, "removed": removed.len()},
        "removed": removed,
        "content_counts": {"DIFF": c_diff, "MATCH": c_match, "PARSED": c_parsed, "UNCHECKED": c_unchecked},
        "has_content_variety": (c_diff + c_match + c_parsed) > 0,
    }))
}

/// Build full context for original `path_library.html` (all 7 tabs).
pub fn build_library_context(
    work: &Path,
    vendor: &str,
    library: &str,
    csrf: &str,
    params: &BTreeMap<String, String>,
) -> Result<Map<String, Value>> {
    let folder = library_folder(work, vendor, library)?;
    if !folder.is_dir() {
        return Err(WorkbenchError::NotFound(format!(
            "library not found: {vendor}/{library}"
        )));
    }
    let mut ctx = common_context(work, csrf, vendor, library)?;
    let business_ip = params
        .get("ip")
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    let index_opt = load_saved_index_or_build(work, vendor, library, &folder);
    let deliveries = load_deliveries(&folder, vendor, library).unwrap_or_default();
    let history = load_effective_history(&folder, library, business_ip.as_deref()).unwrap_or_default();
    let tracks_bundle = build_library_tracks_info(work, vendor, library, business_ip.as_deref());

    let mut rev_names = Vec::new();
    let mut rev_meta = Map::new();
    for (_, _, ev) in &history {
        if let Some(r) = ev.get("revision").and_then(Value::as_str) {
            rev_names.push(r.to_string());
            let mut mcnt = 0usize;
            if let Some(views) = ev.get("views").and_then(Value::as_object) {
                for vm in views.values().filter_map(Value::as_object) {
                    for arr in vm.values().filter_map(Value::as_array) {
                        mcnt += arr.len();
                    }
                }
            }
            let src_ver = crate::v2_viewmodels::infer_effective_source_version(ev);
            let used_list = ev
                .get("applied_deliveries")
                .or_else(|| ev.get("deliveries_used"))
                .cloned()
                .unwrap_or(json!([]));
            rev_meta.insert(
                r.to_string(),
                json!({
                    "revision": r,
                    "source_version": src_ver,
                    "base_full": ev.get("base_full").cloned().unwrap_or(Value::Null),
                    "applied_deliveries": used_list.clone(),
                    "created_at": ev.get("created_at").cloned().unwrap_or(Value::Null),
                    "reason": ev.get("reason").cloned().unwrap_or(Value::Null),
                    "actor": ev.get("actor").cloned().unwrap_or(json!("automatic")),
                    "member_count": mcnt,
                    "change_count": ev.get("changes").and_then(Value::as_array).map(Vec::len).unwrap_or(0),
                    "deliveries_used": used_list,
                }),
            );
        }
    }

    let req_rev = params
        .get("revision")
        .map(|s| s.trim())
        .filter(|s| !s.is_empty());
    let active_rev = req_rev
        .and_then(|r| rev_names.iter().find(|x| x.as_str() == r).cloned())
        .or_else(|| rev_names.last().cloned());
    let rev_idx = active_rev
        .as_deref()
        .and_then(|r| rev_names.iter().position(|x| x == r));
    let prev_rev = rev_idx.and_then(|i| if i > 0 { rev_names.get(i - 1).cloned() } else { None });
    let next_rev = rev_idx.and_then(|i| rev_names.get(i + 1).cloned());

    let active_ev = active_rev.as_deref().and_then(|r| {
        history
            .iter()
            .find(|(_, _, d)| d.get("revision").and_then(Value::as_str) == Some(r))
            .map(|(_, _, d)| d)
    });

    let mut members = Vec::new();
    let mut member_views_counts: BTreeMap<String, usize> = BTreeMap::new();
    let mut pvt_input = Vec::new();
    if let Some(ev) = active_ev {
        if let Some(views) = ev.get("views").and_then(Value::as_object) {
            for (view, vmap) in views {
                let Some(obj) = vmap.as_object() else { continue };
                for (ver, paths) in obj {
                    let Some(arr) = paths.as_array() else { continue };
                    for rel in arr.iter().filter_map(Value::as_str) {
                        *member_views_counts.entry(view.clone()).or_insert(0) += 1;
                        pvt_input.push((view.clone(), rel.to_string(), ver.clone()));
                        let d_root = deliveries
                            .get(ver)
                            .and_then(|d| d.get("root"))
                            .and_then(Value::as_str)
                            .unwrap_or("");
                        let abs_path = if d_root.is_empty() {
                            rel.to_string()
                        } else {
                            format!("{d_root}/{rel}")
                        };
                        members.push(json!({
                            "view": view,
                            "relative_path": rel,
                            "path": abs_path,
                            "version": ver,
                            "diff_status": "INHERITED",
                            "content_code": "UNCHECKED",
                            "content_status": "NOT_COMPARED",
                            "parse_status": "NOT_CHECKED",
                            "is_removed": false,
                            "fact_ref": Value::Null,
                            "compare_old": Value::Null,
                            "compare_new": Value::Null,
                        }));
                    }
                }
            }
        }
    }

    let total_members = members.len();
    let member_views: Vec<String> = member_views_counts.keys().cloned().collect();
    let members_page = json!({
        "rows": members,
        "items": members,
        "total": total_members,
        "total_all": total_members,
        "matched": total_members,
        "page": 1,
        "pages": 1,
        "page_size": 100,
        "total_pages": 1,
        "has_prev": false,
        "has_next": false,
        "server_paged": false,
        "view_counts": member_views_counts,
        "views": member_views_counts,
        "content_counts": {"DIFF": 0, "MATCH": 0, "PARSED": 0, "UNCHECKED": total_members},
        "has_content_variety": false,
        "filters": {"q": "", "view": "", "diff": "all", "content": ""},
    });

    let delivery_rows: Vec<Value> = deliveries
        .iter()
        .map(|(ver, d)| {
            let mut fcnt = 0usize;
            let mut vlist = Vec::new();
            if let Some(vs) = d.get("views").and_then(Value::as_object) {
                for (vk, arr) in vs {
                    let n = arr.as_array().map(Vec::len).unwrap_or(0);
                    fcnt += n;
                    vlist.push(json!({"view": vk, "count": n}));
                }
            }
            json!({
                "version": ver,
                "version_date": d.get("version_date").cloned().unwrap_or(Value::Null),
                "directory_mtime": d.get("directory_mtime").cloned().unwrap_or(Value::Null),
                "root": d.get("root").cloned().unwrap_or(Value::Null),
                "file_count": fcnt,
                "views": vlist,
            })
        })
        .collect();

    let req_baseline = params
        .get("baseline")
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    let effective_baseline = match req_baseline.as_deref() {
        Some("__none__") => None,
        Some(b) => Some(b.to_string()),
        None => prev_rev.clone(),
    };

    // Collect check artifacts from `log/check_*.json`, strictly scoped to current `business_ip`
    let mut artifacts = Vec::new();
    let log_dir = folder.join("log");
    if log_dir.is_dir() {
        let mut check_files: Vec<_> = fs::read_dir(&log_dir)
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
        check_files.sort();
        check_files.reverse();
        for cp in check_files {
            if let Ok(d) = read_json_readonly(&cp, None) {
                let rep_ip = d
                    .get("business_ip")
                    .and_then(Value::as_str)
                    .map(str::trim)
                    .filter(|s| !s.is_empty());
                if rep_ip != business_ip.as_deref() {
                    continue;
                }
                let cname = cp
                    .file_name()
                    .map(|n| n.to_string_lossy().to_string())
                    .unwrap_or_default();
                let stem = cp
                    .file_stem()
                    .map(|n| n.to_string_lossy().to_string())
                    .unwrap_or_default();
                let checks = d.get("checks").and_then(Value::as_array);
                let fail_c = checks
                    .map(|a| a.iter().filter(|c| c.get("result").and_then(Value::as_str) == Some("FAIL")).count())
                    .unwrap_or(0);
                let inc_c = checks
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
                let (q_cls, q_text) = if fail_c > 0 {
                    ("failed", "质检失败")
                } else if inc_c > 0 {
                    ("partial", "部分覆盖 / 无法判定")
                } else {
                    ("ok", "已覆盖范围通过")
                };
                artifacts.push(json!({
                    "kind": "CHECK",
                    "name": format!("{stem}.xlsx"),
                    "check_name": cname,
                    "business_ip": rep_ip,
                    "revision": d.get("revision").cloned().unwrap_or(Value::Null),
                    "baseline": d.get("baseline").cloned().unwrap_or(Value::Null),
                    "run_at": d.get("run_at").cloned().unwrap_or(Value::Null),
                    "state": d.get("state").cloned().unwrap_or(json!("SUCCEEDED")),
                    "quality_cls": q_cls,
                    "quality_text": q_text,
                    "failed_checks": fail_c,
                    "inconclusive_checks": inc_c,
                    "failed_files": 0,
                    "facts_files_count": 0,
                    "corrupt": false,
                    "label": format!("{} · 失败 {} · 无法判定 {}", d.get("revision").and_then(Value::as_str).unwrap_or(""), fail_c, inc_c),
                    "excel_cached": cp.with_extension("xlsx").is_file(),
                    "available": true,
                }));
            }
        }
    }

    // Strict check report matching: (business_ip, revision, baseline) exact first, then same (business_ip, revision)
    fn baseline_norm(v: Option<&str>) -> Option<&str> {
        v.map(str::trim)
            .filter(|s| !s.is_empty() && *s != "__none__")
    }
    let target_bl = baseline_norm(effective_baseline.as_deref());
    let matched_check = artifacts
        .iter()
        .find(|a| {
            a.get("revision").and_then(Value::as_str) == active_rev.as_deref()
                && baseline_norm(a.get("baseline").and_then(Value::as_str)) == target_bl
        })
        .or_else(|| {
            artifacts
                .iter()
                .find(|a| a.get("revision").and_then(Value::as_str) == active_rev.as_deref())
        })
        .cloned();
    let active_check_view = matched_check
        .as_ref()
        .and_then(|mc| mc.get("check_name").and_then(Value::as_str))
        .and_then(|cn| build_check_view_value(work, vendor, library, cn).ok());
    let latest_check = matched_check.as_ref().map(|mc| {
        json!({
            "revision": mc["revision"],
            "run_at": mc["run_at"],
            "name": mc["check_name"],
            "check_name": mc["check_name"],
        })
    });

    let acceptance = acceptance_status(work, vendor, library, 10, business_ip.as_deref()).ok();
    let pvt_inventory = build_pvt_inventory_value(&pvt_input);
    let policy = load_library_check_policy(work, vendor, library).ok();
    let plugins_list: Vec<Value> = builtin_plugins()
        .into_iter()
        .map(|p| {
            json!({
                "name": p.name,
                "version": p.version,
                "title": p.title,
                "description": p.description,
                "category": p.category,
                "required_views": p.required_views,
                "requires_baseline": p.requires_baseline,
                "enabled": true,
            })
        })
        .collect();

    let lib_total_bytes = dir_size_bytes(&folder);
    let lib_facts_bytes = dir_size_bytes(&folder.join("facts"));

    ctx.insert("vendor".into(), json!(vendor));
    ctx.insert("library".into(), json!(library));
    ctx.insert("business_ip".into(), json!(business_ip));
    ctx.insert("track_info".into(), tracks_bundle["track_info"].clone());
    ctx.insert("available_tracks".into(), tracks_bundle["available_tracks"].clone());
    ctx.insert("index".into(), index_opt.unwrap_or(Value::Null));
    ctx.insert("error".into(), Value::Null);
    ctx.insert("revision".into(), json!(active_rev));
    ctx.insert("rev_meta".into(), Value::Object(rev_meta));
    let organizer_state = build_v2_organizer_state(work, vendor, library, false);
    let formal_health = build_v2_formal_health(work, vendor, library);
    let (timeline_model, evolution_matrix) =
        build_v2_timeline_and_evolution(work, vendor, library, business_ip.as_deref());
    let view_trend_html = crate::v2_viewmodels::build_v2_view_trend_html(&timeline_model);
    let active_overall_view = crate::v2_viewmodels::build_v2_overall_view(
        work,
        vendor,
        library,
        business_ip.as_deref(),
        &timeline_model,
        &view_trend_html,
    );
    let (formal_checks, active_formal_check_view) =
        crate::v2_viewmodels::build_v2_formal_checks(work, vendor, library);
    let skip_views_vec = policy
        .as_ref()
        .map(|p| p.skip_parse_views.clone())
        .unwrap_or_default();
    let (liberty_preview, corner_preview) =
        crate::v2_viewmodels::build_v2_liberty_and_corner_preview(work, active_ev, &skip_views_vec);

    // Consume shared Members ReadModel so SSR initial render matches `/api/v1/library/members` 100%
    let members_rm = build_library_members_readmodel(
        work,
        vendor,
        library,
        business_ip.as_deref(),
        active_rev.as_deref(),
        req_baseline.as_deref(),
    )?;
    let members = members_rm["rows"].as_array().cloned().unwrap_or_default();
    let removed_rows = members_rm["removed"].as_array().cloned().unwrap_or_default();
    let added_c = members_rm["diff_counts"]["added"].as_u64().unwrap_or(0) as usize;
    let updated_c = members_rm["diff_counts"]["updated"].as_u64().unwrap_or(0) as usize;
    let mut cur_keys: BTreeSet<(String, String)> = BTreeSet::new();
    for m in &members {
        cur_keys.insert((
            m["view"].as_str().unwrap_or("").to_string(),
            m["relative_path"].as_str().unwrap_or("").to_string(),
        ));
    }
    let mut members_page = members_page;
    if let Some(obj) = members_page.as_object_mut() {
        obj.insert("content_counts".into(), members_rm["content_counts"].clone());
        obj.insert(
            "has_content_variety".into(),
            members_rm["has_content_variety"].clone(),
        );
    }

    // Compute `unadopted_new_files` (files in latest delivery not present in active_ev and not ignored)
    let ignored_unadopted: BTreeSet<String> = {
        let p = folder.join("config/ignored_unadopted.json");
        if p.is_file() {
            read_json_readonly(&p, None)
                .ok()
                .and_then(|v| v.get("ignored").and_then(Value::as_array).cloned())
                .into_iter()
                .flatten()
                .filter_map(|x| x.as_str().map(ToString::to_string))
                .collect()
        } else {
            BTreeSet::new()
        }
    };
    let mut unadopted_items: Vec<Value> = Vec::new();
    if let Some((latest_dver, latest_del)) = deliveries.iter().next_back()
        && let Some(vs) = latest_del.get("views").and_then(Value::as_object)
    {
        for (vw, arr) in vs {
            for rel in arr.as_array().into_iter().flatten().filter_map(Value::as_str) {
                let key = format!("{vw}:{rel}");
                if !cur_keys.contains(&(vw.clone(), rel.to_string()))
                    && !ignored_unadopted.contains(&key)
                {
                    unadopted_items.push(json!({
                        "view": vw,
                        "path": rel,
                        "version": latest_dver,
                        "key": key,
                    }));
                }
            }
        }
    }
    let latest_del_ver = deliveries
        .keys()
        .next_back()
        .cloned()
        .unwrap_or_default();
    let unadopted_new_files = if unadopted_items.is_empty() {
        Value::Null
    } else {
        json!({
            "count": unadopted_items.len(),
            "latest_delivery": latest_del_ver,
            "latest_revision": active_rev.clone().unwrap_or_default(),
            "ignored_count": ignored_unadopted.len(),
            "items": unadopted_items,
        })
    };

    // Build `library_json_inventory` (L1/L2/L3 JSON files for this library matching `json_inventory_controls.html`)
    let mut lib_json_rows: Vec<Value> = Vec::new();
    let mut lib_json_counts: BTreeMap<String, usize> = BTreeMap::new();
    for (layer, layer_label, category, sub, pat) in [
        ("L1", "来源归档", "RAW 交付快照", "delivery", "delivery_*.json"),
        ("L1", "来源归档", "Formal 正式库快照", "formal", "formal_*.json"),
        ("L2", "合成有效版本", "有效版本快照", "effective", "effective_*.json"),
    ] {
        for p in archive_files(&folder, sub, pat).unwrap_or_default() {
            let fname = p
                .file_name()
                .map(|n| n.to_string_lossy().to_string())
                .unwrap_or_default();
            let sz = fs::metadata(&p).map(|m| m.len()).unwrap_or(0);
            *lib_json_counts.entry(layer.to_string()).or_insert(0) += 1;
            lib_json_rows.push(json!({
                "layer": layer,
                "layer_label": layer_label,
                "category": category,
                "scope": sub,
                "status": "unchanged",
                "status_label": "已归档",
                "status_note": "",
                "tag_cls": "tag-ok",
                "exists": true,
                "vendor": vendor,
                "library": library,
                "business_ip": business_ip,
                "revision": Value::Null,
                "filename": fname,
                "rel_path": p.strip_prefix(work).unwrap_or(&p).to_string_lossy().to_string(),
                "updated_at": "",
                "size_text": format_bytes(sz),
                "action_kind": "library",
                "pointer_badge": Value::Null,
            }));
        }
    }
    if folder.join("file_index.json").is_file() {
        let p = folder.join("file_index.json");
        *lib_json_counts.entry("L3".to_string()).or_insert(0) += 1;
        lib_json_rows.push(json!({
            "layer": "L3",
            "layer_label": "文件索引",
            "category": "L3 文件索引",
            "scope": "index",
            "status": "unchanged",
            "status_label": "已归档",
            "status_note": "",
            "tag_cls": "tag-ok",
            "exists": true,
            "vendor": vendor,
            "library": library,
            "business_ip": business_ip,
            "revision": Value::Null,
            "filename": "file_index.json",
            "rel_path": p.strip_prefix(work).unwrap_or(&p).to_string_lossy().to_string(),
            "updated_at": "",
            "size_text": format_bytes(fs::metadata(&p).map(|m| m.len()).unwrap_or(0)),
            "action_kind": "library",
            "pointer_badge": Value::Null,
        }));
    }
    let lj_total = lib_json_rows.len();
    lib_json_counts.insert("total".to_string(), lj_total);
    lib_json_counts.insert("updated".to_string(), 0);
    lib_json_counts.insert("issue".to_string(), 0);
    lib_json_counts.insert("unchanged".to_string(), lj_total);
    let library_json_inventory = json!({
        "total": lj_total,
        "total_all": lj_total,
        "matched": lj_total,
        "filtered_total": lj_total,
        "page": 1,
        "pages": 1,
        "total_pages": 1,
        "page_size": 100,
        "has_prev": false,
        "has_next": false,
        "counts": lib_json_counts,
        "query": {
            "json_layer": "",
            "json_status": "",
            "json_scope": "",
            "json_q": "",
            "json_sort": "priority",
        },
        "rows": lib_json_rows,
    });

    let timeline_xlsx_exists = folder.join("log/timeline.xlsx").is_file();
    let enabled_plugins = plugins_list.iter().filter(|p| p["enabled"] == true).count();

    let mut members_page = members_page;
    if let Some(obj) = members_page.as_object_mut() {
        obj.insert("rows".into(), Value::Array(members.clone()));
        obj.insert("items".into(), Value::Array(members.clone()));
    }
    ctx.insert("members".into(), Value::Array(members));
    ctx.insert("members_page".into(), members_page);
    ctx.insert("view_trend_html".into(), json!(view_trend_html));
    ctx.insert("organizer_state".into(), organizer_state);
    ctx.insert(
        "library_storage".into(),
        json!({
            "total": format_bytes(lib_total_bytes),
            "auth": format_bytes(lib_total_bytes.saturating_sub(lib_facts_bytes)),
            "cache": format_bytes(lib_facts_bytes),
            "excel": "0 B",
            "excel_count": 0,
            "facts": format_bytes(lib_facts_bytes),
            "facts_count": 0,
            "file_index": format_bytes(fs::metadata(folder.join("file_index.json")).map(|m| m.len()).unwrap_or(0)),
            "clean_cmd": format!("ai-lib-qor-rs catalog-rebuild --work {}", work.display()),
        }),
    );
    ctx.insert("formal_health".into(), formal_health);
    ctx.insert("formal_checks".into(), Value::Array(formal_checks));
    ctx.insert(
        "active_formal_check_view".into(),
        active_formal_check_view.unwrap_or(Value::Null),
    );
    ctx.insert("active_check_view".into(), active_check_view.unwrap_or(Value::Null));
    ctx.insert(
        "active_overall_view".into(),
        active_overall_view.unwrap_or(Value::Null),
    );
    ctx.insert("timeline_model".into(), timeline_model);
    ctx.insert("evolution_matrix".into(), evolution_matrix);
    ctx.insert(
        "timeline_excel_name".into(),
        if timeline_xlsx_exists {
            json!("timeline.xlsx")
        } else {
            Value::Null
        },
    );
    ctx.insert("timeline_excel_exists".into(), json!(timeline_xlsx_exists));
    ctx.insert(
        "check_baseline_param".into(),
        json!(effective_baseline.as_deref().unwrap_or("__none__")),
    );
    ctx.insert(
        "library_ip_overview".into(),
        tracks_bundle["library_ip_overview"].clone(),
    );
    ctx.insert(
        "check_policy_summary".into(),
        json!({
            "plugins": plugins_list,
            "enabled_count": enabled_plugins,
            "total_count": plugins_list.len(),
            "skip_parse_views": skip_views_vec,
            "allow_pg": true,
            "corner_preview": corner_preview,
            "preflights": {
                "corner_preview": {"check_id": "LIBERTY_CORNER_COVERAGE"}
            },
        }),
    );
    ctx.insert(
        "script_export_ctx".into(),
        json!({
            "templates": [
                {"name": "pt_check", "title": "PrimeTime Check (.csh)"},
                {"name": "innovus_check", "title": "Innovus Check (.csh)"}
            ],
            "revision": active_rev,
        }),
    );
    ctx.insert("pvt_inventory".into(), pvt_inventory);
    ctx.insert(
        "diff_counts".into(),
        json!({"added": added_c, "updated": updated_c, "removed": removed_rows.len()}),
    );
    ctx.insert("removed".into(), Value::Array(removed_rows));
    ctx.insert("total_delivery_count".into(), json!(delivery_rows.len()));
    ctx.insert("delivery_rows".into(), Value::Array(delivery_rows));
    ctx.insert("artifacts".into(), Value::Array(artifacts));
    ctx.insert("audit_available".into(), json!(folder.join("log/effective_operations.tsv").is_file()));
    ctx.insert("audit_filename".into(), json!("effective_operations.tsv"));
    ctx.insert("member_views".into(), json!(member_views));
    ctx.insert("liberty_preview".into(), liberty_preview);
    ctx.insert("prev_rev".into(), json!(prev_rev));
    ctx.insert("next_rev".into(), json!(next_rev));
    ctx.insert("baseline_rev".into(), json!(effective_baseline));
    ctx.insert("rev_idx".into(), json!(rev_idx));
    ctx.insert("latest_check".into(), latest_check.unwrap_or(Value::Null));
    ctx.insert("matched_check".into(), matched_check.unwrap_or(Value::Null));
    ctx.insert("acceptance".into(), acceptance.unwrap_or(Value::Null));
    ctx.insert("unadopted_new_files".into(), unadopted_new_files);
    ctx.insert("library_json_inventory".into(), library_json_inventory);
    Ok(ctx)
}

/// Build context for original `path_analysis.html` (`mode='check'`).
pub fn build_check_analysis_context(
    work: &Path,
    vendor: &str,
    library: &str,
    check_name: &str,
    csrf: &str,
) -> Result<Map<String, Value>> {
    let mut ctx = common_context(work, csrf, vendor, library)?;
    let view_data = build_check_view_value(work, vendor, library, check_name)?;
    let file_rows = view_data["file_rows"].as_array().cloned().unwrap_or_default();
    let mut view_cnts: BTreeMap<String, usize> = BTreeMap::new();
    let mut pvt_in = Vec::new();
    for r in &file_rows {
        let v = r["view"].as_str().unwrap_or("").to_string();
        let p = r["path"].as_str().unwrap_or("").to_string();
        let ver = r["target_version"].as_str().unwrap_or("").to_string();
        *view_cnts.entry(v.clone()).or_insert(0) += 1;
        pvt_in.push((v, p, ver));
    }
    let changes = view_data["changes"].as_array().cloned().unwrap_or_default();
    let pvt_inventory = build_pvt_inventory_value(&pvt_in);

    ctx.insert("mode".into(), json!("check"));
    ctx.insert("vendor".into(), json!(vendor));
    ctx.insert("library".into(), json!(library));
    ctx.insert("business_ip".into(), view_data["business_ip"].clone());
    ctx.insert("revision".into(), view_data["report"]["revision"].clone());
    ctx.insert("check_name".into(), json!(check_name));
    ctx.insert("data".into(), view_data);
    ctx.insert(
        "cv_files_page".into(),
        json!({
            "items": file_rows,
            "total": file_rows.len(),
            "total_all": file_rows.len(),
            "page": 1,
            "page_size": 100,
            "total_pages": 1,
            "has_prev": false,
            "has_next": false,
            "src": "all",
            "view": "",
            "q": "",
            "counts": {"all": file_rows.len(), "views": view_cnts},
        }),
    );
    ctx.insert(
        "cv_changes_page".into(),
        json!({
            "items": changes,
            "total": changes.len(),
            "total_all": changes.len(),
            "page": 1,
            "page_size": 100,
            "total_pages": 1,
            "has_prev": false,
            "has_next": false,
            "attr": "",
            "view": "",
            "q": "",
            "facets": {"attrs": {}, "views": {}},
        }),
    );
    ctx.insert("pvt_inventory".into(), pvt_inventory);
    Ok(ctx)
}

/// Build context for original `path_formal_portal.html`.
pub fn build_formal_portal_context(
    work: &Path,
    csrf: &str,
    params: &BTreeMap<String, String>,
) -> Result<Map<String, Value>> {
    let mut ctx = common_context(work, csrf, "", "")?;
    let libs_raw = discover_work_libraries(work)?;

    let mut formal_libs = Vec::new();
    let mut stages_set = BTreeSet::new();
    let mut total_files = 0usize;
    let mut total_snaps = 0usize;
    let mut vendors_set = BTreeSet::new();
    let mut view_totals: BTreeMap<String, usize> = BTreeMap::new();

    for (vendor, library, folder) in &libs_raw {
        let snaps = archive_files(folder, "formal", "formal_*.json").unwrap_or_default();
        if snaps.is_empty() {
            continue;
        }
        total_snaps += snaps.len();
        vendors_set.insert(vendor.clone());
        let latest = snaps.last().unwrap();
        if let Ok(val) = read_json_readonly(latest, None) {
            let nl_v = val
                .get("nl_version")
                .or_else(|| val.get("formal_version"))
                .and_then(Value::as_str)
                .unwrap_or("NL")
                .to_string();
            stages_set.insert(nl_v.clone());
            let mut vc = BTreeMap::new();
            let mut fcnt = 0usize;
            if let Some(vs) = val.get("views").and_then(Value::as_object) {
                for (vk, arr) in vs {
                    let n = arr.as_array().map(Vec::len).unwrap_or(0);
                    fcnt += n;
                    vc.insert(vk.clone(), n);
                    *view_totals.entry(vk.clone()).or_insert(0) += n;
                }
            }
            total_files += fcnt;
            formal_libs.push(json!({
                "vendor": vendor,
                "library": library,
                "nl_version": nl_v,
                "snapshot_id": val.get("snapshot_id").cloned().unwrap_or(Value::Null),
                "snapshot_count": snaps.len(),
                "file_count": fcnt,
                "view_counts": vc,
                "check_status": "UNCHECKED",
                "quality_cls": "muted",
                "quality_text": "尚未检查",
                "pending_promotion": false,
            }));
        }
    }

    let stages: Vec<String> = stages_set.into_iter().collect();
    let active_nl = params
        .get("nl_version")
        .filter(|s| !s.is_empty())
        .cloned()
        .or_else(|| stages.last().cloned());
    let tab = params
        .get("tab")
        .map(|s| s.trim().to_lowercase())
        .filter(|t| matches!(t.as_str(), "libraries" | "assets" | "external"))
        .unwrap_or_else(|| "libraries".to_string());

    ctx.insert(
        "overview".into(),
        json!({
            "has_formal": !formal_libs.is_empty(),
            "stages": stages,
            "active_stage": active_nl,
            "nl_version": active_nl,
            "totals": {
                "libraries": formal_libs.len(),
                "files": total_files,
                "snapshots": total_snaps,
                "checked_libraries": 0,
                "pass_libraries": 0,
                "fail_libraries": 0,
                "warn_libraries": 0,
                "unchecked_libraries": formal_libs.len(),
                "pending_check_libraries": formal_libs.len(),
                "pending_promotion_libraries": 0,
                "external_links": 0,
                "standalone_files": 0,
                "unresolved": 0,
                "excluded": 0,
            },
            "libraries": formal_libs,
            "external_links": [],
            "standalone_files": [],
            "unresolved_items": [],
            "issue_groups": [],
            "excluded_paths": [],
            "view_totals": view_totals,
            "vendors": vendors_set.into_iter().collect::<Vec<_>>(),
        }),
    );
    ctx.insert(
        "init_assets".into(),
        json!({
            "nl_version": active_nl,
            "stages": [],
            "total_scanned": total_files,
            "matched_count": 0,
            "truncated": false,
            "items": [],
            "external_matches": [],
            "facets": {"vendors": [], "libraries": [], "views": [], "corners": []},
        }),
    );
    ctx.insert("active_tab".into(), json!(tab));
    ctx.insert("issue_group".into(), Value::Null);
    ctx.insert("issue_detail".into(), Value::Null);
    ctx.insert(
        "issue_filters".into(),
        json!({"reasons": {}, "libraries": [], "reason": "", "scope": ""}),
    );
    ctx.insert("issue_groups".into(), json!([]));
    ctx.insert("issue_pages".into(), json!({"current": 1, "total": 1}));
    ctx.insert("init_q".into(), json!(params.get("q").cloned().unwrap_or_default()));
    ctx.insert("init_vendor".into(), json!(params.get("vendor").cloned().unwrap_or_default()));
    ctx.insert("init_library".into(), json!(params.get("library").cloned().unwrap_or_default()));
    ctx.insert("init_view".into(), json!(params.get("view").cloned().unwrap_or_default()));
    ctx.insert("init_corner".into(), json!(params.get("corner").cloned().unwrap_or_default()));
    ctx.insert("init_macro".into(), json!(params.get("macro").cloned().unwrap_or_default()));
    let trust_raw_stat = load_work_config(work, false)
        .ok()
        .and_then(|c| c.get("trust_raw_stat_for_formal").and_then(Value::as_bool))
        .unwrap_or(false);
    ctx.insert("trust_raw_stat".into(), json!(trust_raw_stat));
    Ok(ctx)
}

/// Build context for original `path_index.html`.
pub fn build_index_page_context(
    work: &Path,
    vendor: &str,
    library: &str,
    csrf: &str,
    params: &BTreeMap<String, String>,
) -> Result<Map<String, Value>> {
    let folder = library_folder(work, vendor, library)?;
    if !folder.is_dir() {
        return Err(WorkbenchError::NotFound(format!(
            "library not found: {vendor}/{library}"
        )));
    }
    let mut ctx = common_context(work, csrf, vendor, library)?;
    let idx = load_saved_index_or_build(work, vendor, library, &folder)
        .unwrap_or_else(|| json!({"views": {}, "deliveries": [], "revisions": [], "nl_snapshots": []}));

    let mut rows = Vec::new();
    let mut fc_views: BTreeMap<String, usize> = BTreeMap::new();
    let q_filter = params.get("q").map(|s| s.to_lowercase()).unwrap_or_default();
    let v_filter = params.get("view").cloned().unwrap_or_default();

    if let Some(views) = idx.get("views").and_then(Value::as_object) {
        for (vk, vobj) in views {
            let Some(entries) = vobj.as_object() else { continue };
            for (rel, meta) in entries {
                *fc_views.entry(vk.clone()).or_insert(0) += 1;
                if !v_filter.is_empty() && v_filter != *vk {
                    continue;
                }
                if !q_filter.is_empty() && !rel.to_lowercase().contains(&q_filter) {
                    continue;
                }
                rows.push(json!({
                    "view": vk,
                    "path": rel,
                    "latest_version": meta.get("latest_version").cloned().unwrap_or(Value::Null),
                    "versions": meta.get("versions").cloned().unwrap_or(json!([])),
                    "effective_version": meta.get("effective_version").cloned().unwrap_or(Value::Null),
                    "adoption_status": meta.get("adoption_status").cloned().unwrap_or(json!("ADOPTED")),
                    "nl_relation": meta.get("nl_relation").cloned().unwrap_or(json!("NONE")),
                }));
            }
        }
    }

    let total = rows.len();
    let business_ip = params
        .get("ip")
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    let tracks_bundle = build_library_tracks_info(work, vendor, library, business_ip.as_deref());

    ctx.insert("vendor".into(), json!(vendor));
    ctx.insert("library".into(), json!(library));
    ctx.insert("business_ip".into(), json!(business_ip));
    ctx.insert("track_info".into(), tracks_bundle["track_info"].clone());
    ctx.insert("available_tracks".into(), tracks_bundle["available_tracks"].clone());
    ctx.insert("index".into(), idx);
    ctx.insert("error".into(), Value::Null);
    ctx.insert(
        "idx_view".into(),
        json!({
            "items": rows,
            "total": total,
            "page": 1,
            "page_size": 50,
            "total_pages": 1,
            "has_prev": false,
            "has_next": false,
            "facets": {
                "views": fc_views,
                "nl_relations": {},
                "adoptions": {},
            },
        }),
    );
    ctx.insert("q".into(), json!(params.get("q").cloned().unwrap_or_default()));
    ctx.insert("view".into(), json!(v_filter));
    ctx.insert("delivery".into(), json!(params.get("delivery").cloned().unwrap_or_default()));
    ctx.insert("nl_version".into(), json!(params.get("nl_version").cloned().unwrap_or_default()));
    ctx.insert("adoption".into(), json!(params.get("adoption").cloned().unwrap_or_default()));
    ctx.insert("nl_rel".into(), json!(params.get("nl_rel").cloned().unwrap_or_default()));
    ctx.insert("revision".into(), json!(params.get("revision").cloned().unwrap_or_default()));
    Ok(ctx)
}

/// Build context for original `path_help.html`.
pub fn build_help_context(work: &Path, csrf: &str) -> Result<Map<String, Value>> {
    common_context(work, csrf, "", "")
}
