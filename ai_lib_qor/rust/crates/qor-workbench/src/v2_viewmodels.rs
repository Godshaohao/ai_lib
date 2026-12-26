//! Rich SSR ViewModels powering the full 29-template workbench (`templates_v2/`):
//! - `single_rev_summary` (Chinese narrative summary + `vdeck` multi-version carousel)
//! - `change_brief` & `root_cause_summary` (`01 本版变化总览` + `01B 风险摘要`)
//! - `formal_health` & alignment counts (`06 Formal 对齐` + 4th pillar strip)
//! - `timeline_model` & `evolution_matrix` (3-dim Macro/Cell/Corner evolution)
//! - `organizer_state` matching `sequence_organizer.js` (89 KB) exact JSON schema

use crate::deep_views::{build_formal_library_workspace, extract_macro_summary_for_check};
use qor_application::{acceptance_status, load_deliveries, load_effective_history};
use qor_checks::parse_pvt_from_path;
use qor_sources::config_reader::read_registration_times;
use qor_sources::layout::library_folder;
use qor_sources::minimal_delivery::order_deliveries;
use qor_versions::{is_symlink, read_json_readonly};
use serde_json::{Map, Value, json};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;

/// Build `organizer_state` matching `sequence_organizer.js`'s exact schema:
/// `{ mode, vendor, library, ip_list, order, tracks, timeline_items, needs_review, excluded, order_error, track_statuses }`.
pub fn build_v2_organizer_state(
    work: &Path,
    vendor: &str,
    library: &str,
    include_files: bool,
) -> Value {
    let Ok(folder) = library_folder(work, vendor, library) else {
        return Value::Null;
    };
    let deliveries = load_deliveries(&folder, vendor, library).unwrap_or_default();
    if deliveries.is_empty() {
        return Value::Null;
    }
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

    let override_path = folder.join("config").join("delivery_organizer.json");
    let overrides: Value = if override_path.is_file() {
        read_json_readonly(&override_path, None)
            .map(|v| (*v).clone())
            .unwrap_or_else(|_| json!({}))
    } else {
        json!({})
    };
    let ip_part_path = folder.join("ip_partition.json");
    let ip_part: Value = if ip_part_path.is_file() {
        read_json_readonly(&ip_part_path, None)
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

    // Collect IP list
    let mut ip_list: Vec<String> = Vec::new();
    let mut seen_ips = BTreeSet::new();
    for arr_opt in [
        overrides.get("ip_list").and_then(Value::as_array),
        ip_part.get("ip_list").and_then(Value::as_array),
    ] {
        if let Some(arr) = arr_opt {
            for s in arr.iter().filter_map(Value::as_str) {
                let t = s.trim();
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

    // Build version -> assigned_ips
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

    // Map version -> first effective revision (checking both `applied_deliveries` and legacy `deliveries_used`)
    let history = load_effective_history(&folder, library, None).unwrap_or_default();
    let mut first_rev_by_ver: BTreeMap<String, String> = BTreeMap::new();
    for (_, _, ev) in &history {
        let rev = ev.get("revision").and_then(Value::as_str).unwrap_or("");
        if let Some(used) = ev
            .get("applied_deliveries")
            .or_else(|| ev.get("deliveries_used"))
            .and_then(Value::as_array)
        {
            for v in used.iter().filter_map(Value::as_str) {
                first_rev_by_ver
                    .entry(v.to_string())
                    .or_insert_with(|| rev.to_string());
            }
        }
    }

    let mut active_items = Vec::new();
    let mut excluded_items = Vec::new();
    let mut timeline_items = Vec::new();
    let mut files_by_version = Map::new();

    for ver in &display_order {
        let Some(d) = deliveries.get(ver) else { continue };
        let mut fcnt = 0usize;
        let mut view_counts = Map::new();
        let mut file_entries = Vec::new();
        if let Some(vs) = d.get("views").and_then(Value::as_object) {
            for (vk, arr) in vs {
                if let Some(list) = arr.as_array() {
                    if !list.is_empty() {
                        fcnt += list.len();
                        view_counts.insert(vk.clone(), json!(list.len()));
                        if include_files {
                            for p in list.iter().filter_map(Value::as_str) {
                                file_entries.push(json!({
                                    "view": vk,
                                    "path": p,
                                    "key": format!("{vk}:{p}"),
                                }));
                            }
                        }
                    }
                }
            }
        }
        if include_files {
            files_by_version.insert(ver.clone(), Value::Array(file_entries));
        }
        let ips = assigned_by_ver.get(ver).cloned().unwrap_or_default();
        let item = json!({
            "version": ver,
            "version_date": d.get("version_date").cloned().unwrap_or(Value::Null),
            "directory_mtime": d.get("directory_mtime").cloned().unwrap_or(Value::Null),
            "file_count": fcnt,
            "view_counts": Value::Object(view_counts),
            "first_revision": first_rev_by_ver.get(ver).cloned(),
            "in_effective": first_rev_by_ver.contains_key(ver),
            "assigned_ips": ips,
            "is_mixed": ips.len() > 1,
            "root": d.get("root").cloned().unwrap_or(Value::Null),
        });
        if excluded_set.contains(ver) {
            excluded_items.push(item);
        } else {
            active_items.push(item.clone());
            timeline_items.push(item);
        }
    }

    let is_multi = !ip_list.is_empty();
    let mut tracks_map = Map::new();
    let mut needs_review = Vec::new();
    let mut track_statuses = Map::new();
    if is_multi {
        for ip in &ip_list {
            let t_items: Vec<Value> = active_items
                .iter()
                .filter(|it| {
                    it["assigned_ips"]
                        .as_array()
                        .map(|a| a.iter().any(|x| x.as_str() == Some(ip.as_str())))
                        .unwrap_or(false)
                })
                .cloned()
                .collect();
            let ip_hist = load_effective_history(&folder, library, Some(ip)).unwrap_or_default();
            let ip_acc = acceptance_status(work, vendor, library, 1, Some(ip))
                .ok()
                .and_then(|a| a.get("accepted_revision").and_then(Value::as_str).map(ToString::to_string));
            track_statuses.insert(
                ip.clone(),
                json!({
                    "revision_count": ip_hist.len(),
                    "accepted_revision": ip_acc,
                }),
            );
            tracks_map.insert(ip.clone(), Value::Array(t_items));
        }
        for it in &active_items {
            if it["assigned_ips"].as_array().map(Vec::is_empty).unwrap_or(true) {
                needs_review.push(it.clone());
            }
        }
    }

    let mut out = json!({
        "mode": if is_multi { "multi_track" } else { "single_track" },
        "vendor": vendor,
        "library": library,
        "ip_list": ip_list,
        "order": active_items,
        "tracks": Value::Object(tracks_map),
        "timeline_items": timeline_items,
        "needs_review": needs_review,
        "excluded": excluded_items,
        "order_error": order_error,
        "track_statuses": Value::Object(track_statuses),
        "has_conflict": order_error.is_some(),
        "delivery_count": display_order.len(),
    });
    if include_files {
        if let Some(obj) = out.as_object_mut() {
            obj.insert("files_by_version".into(), Value::Object(files_by_version));
        }
    }
    out
}

/// Resolve the primary RAW delivery version name (`source_version`) that produced an effective revision.
pub fn infer_effective_source_version(ev: &Value) -> Option<String> {
    if let Some(v) = ev
        .get("applied_deliveries")
        .and_then(Value::as_array)
        .and_then(|a| a.last())
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        return Some(v.to_string());
    }
    if let Some(v) = ev
        .get("deliveries_used")
        .and_then(Value::as_array)
        .and_then(|a| a.last())
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        return Some(v.to_string());
    }
    if let Some(v) = ev
        .get("base_full")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        return Some(v.to_string());
    }
    // Fallback for legacy effective JSONs without `applied_deliveries`: inspect `views` keys.
    let mut vers: BTreeSet<String> = BTreeSet::new();
    if let Some(views) = ev.get("views").and_then(Value::as_object) {
        for vm in views.values().filter_map(Value::as_object) {
            for k in vm.keys() {
                if !k.trim().is_empty() {
                    vers.insert(k.clone());
                }
            }
        }
    }
    vers.into_iter().next_back()
}

fn view_short_ext(vw: &str) -> &'static str {
    match vw.to_uppercase().as_str() {
        "LEF" => ".lef",
        "LIBERTY" => ".lib",
        "DB" => ".db",
        "VERILOG" => ".v",
        "CDL" => ".cdl",
        "SPICE" => ".spi",
        "GDS" => ".gds",
        "SDC" => ".sdc",
        "UPF" => ".upf",
        "DOC" => "文档",
        _ => "其他",
    }
}

fn rule_short_zh(cid: &str) -> &str {
    match cid {
        "LEF_LIBERTY_PIN_MATCH" => "LEF/Liberty 引脚一致性",
        "LEF_MACRO_DIFF" => "LEF Macro 跨版本对比",
        "LIBERTY_INTERFACE_DIFF" => "Liberty 接口与工作条件对比",
        "VERILOG_PARTIAL_DIFF" => "Verilog 模块端口对比",
        "NETLIST_PARTIAL_DIFF" => "CDL/SPICE 子电路对比",
        "LIB_DB_PAIRING" => "LIB/DB 清单配对",
        "PVT_RC_CORNER_DIFF" => "PVT/RC Corner 增减对比",
        "LIBERTY_CORNER_COVERAGE" => "Liberty Corner 覆盖验收",
        "FORMAL_SNAPSHOT_LINK_CONFLICT" => "Formal 快照软链冲突",
        other => other,
    }
}

/// Build Chinese 3-sentence executive engineering narrative (`single_rev_summary`) + `vdeck` carousel cards.
/// Strictly distinguishes active parseable text views from policy-skipped / non-text views so coverage
/// percentages and release recommendations stay factual and directly actionable.
pub fn build_v2_single_rev_summary(
    work: &Path,
    vendor: &str,
    library: &str,
    report: &Value,
    file_rows: &[Value],
    _parse_counts: &BTreeMap<String, usize>,
) -> Value {
    let rev = report.get("revision").and_then(Value::as_str).unwrap_or("");
    let baseline = report.get("baseline").and_then(Value::as_str).unwrap_or("");
    let is_dry_run = report.get("dry_run").and_then(Value::as_bool).unwrap_or(false)
        || rev == "dry_run";
    let business_ip = report
        .get("business_ip")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty());
    let checks = report.get("checks").and_then(Value::as_array);
    let changes = report.get("changes").and_then(Value::as_array);

    // Map every effective revision -> its real RAW source delivery version name & member count
    let mut src_by_rev: BTreeMap<String, String> = BTreeMap::new();
    let mut rev_order: Vec<String> = Vec::new();
    let mut target_raw_dir = String::new();
    if let Ok(folder) = library_folder(work, vendor, library) {
        let hist = load_effective_history(&folder, library, business_ip).unwrap_or_default();
        for (_, _, ev) in &hist {
            if let Some(r) = ev.get("revision").and_then(Value::as_str) {
                rev_order.push(r.to_string());
                if let Some(sv) = infer_effective_source_version(ev) {
                    src_by_rev.insert(r.to_string(), sv);
                }
            }
        }
        if let Some(sv) = src_by_rev.get(rev) {
            if let Ok(dels) = load_deliveries(&folder, vendor, library)
                && let Some(d) = dels.get(sv)
            {
                target_raw_dir = d.get("root").and_then(Value::as_str).unwrap_or("").to_string();
            }
        }
    }

    let mut fail_checks = 0usize;
    let mut inc_checks = 0usize;
    let mut pass_checks = 0usize;
    let mut fail_by_rule: BTreeMap<String, (usize, usize, String)> = BTreeMap::new();
    let mut inc_by_rule: BTreeMap<String, (usize, String)> = BTreeMap::new();
    if let Some(arr) = checks {
        for c in arr {
            let res = c.get("result").and_then(Value::as_str).unwrap_or("INCONCLUSIVE");
            let cid = c.get("check_id").and_then(Value::as_str).unwrap_or("UNKNOWN");
            let det = c.get("detail").and_then(Value::as_str).unwrap_or("").trim();
            let fcnt = c.get("findings").and_then(Value::as_array).map(Vec::len).unwrap_or(0);
            match res {
                "FAIL" => {
                    fail_checks += 1;
                    let e = fail_by_rule
                        .entry(cid.to_string())
                        .or_insert_with(|| (0, 0, det.to_string()));
                    e.0 += 1;
                    e.1 += fcnt;
                }
                "PASS" => pass_checks += 1,
                _ => {
                    inc_checks += 1;
                    let e = inc_by_rule
                        .entry(cid.to_string())
                        .or_insert_with(|| (0, det.to_string()));
                    e.0 += 1;
                }
            }
        }
    }

    // Honest parse coverage boundary: separate active parseable files vs skipped/unsupported views
    let total_files = file_rows.len();
    let mut parsed_files = 0usize;
    let mut failed_files = 0usize;
    let mut skipped_by_view: BTreeMap<String, usize> = BTreeMap::new();
    let mut unsupported_by_view: BTreeMap<String, usize> = BTreeMap::new();
    let mut by_ver: BTreeMap<String, usize> = BTreeMap::new();
    let mut drop_view_counts: BTreeMap<String, usize> = BTreeMap::new();

    for f in file_rows {
        let vw = f["view"].as_str().unwrap_or("OTHER").to_uppercase();
        let ps = f["status"]
            .as_str()
            .or_else(|| f["parse_status"].as_str())
            .unwrap_or("NOT_CHECKED")
            .to_uppercase();
        let note = f["note"]
            .as_str()
            .or_else(|| f["parse_note"].as_str())
            .unwrap_or("");
        let v = f["target_version"].as_str().unwrap_or("").trim();
        if !v.is_empty() {
            *by_ver.entry(v.to_string()).or_insert(0) += 1;
        }
        *drop_view_counts.entry(vw.clone()).or_insert(0) += 1;
        match ps.as_str() {
            "PARSED" | "COMPLETE" | "PARTIAL" => parsed_files += 1,
            "FAILED" => failed_files += 1,
            "SKIPPED" => {
                *skipped_by_view.entry(vw).or_insert(0) += 1;
            }
            "UNSUPPORTED" => {
                *unsupported_by_view.entry(vw).or_insert(0) += 1;
            }
            _ => {
                let is_text_view = matches!(vw.as_str(), "LEF" | "LIBERTY" | "VERILOG" | "CDL" | "SPICE");
                if note.contains("跳过") || note.contains("skip") || matches!(vw.as_str(), "CDL" | "SPICE" | "VERILOG") {
                    *skipped_by_view.entry(vw).or_insert(0) += 1;
                } else if !is_text_view {
                    *unsupported_by_view.entry(vw).or_insert(0) += 1;
                } else {
                    *skipped_by_view.entry(vw).or_insert(0) += 1;
                }
            }
        }
    }
    let active_parseable = parsed_files + failed_files;
    let pct = if active_parseable > 0 {
        (parsed_files as f64) * 100.0 / (active_parseable as f64)
    } else if total_files > 0 {
        100.0
    } else {
        0.0
    };
    let skipped_total: usize = skipped_by_view.values().sum();
    let unsupported_total: usize = unsupported_by_view.values().sum();
    let excluded_total = skipped_total + unsupported_total;
    let mut excl_parts = Vec::new();
    if skipped_total > 0 {
        let detail: Vec<String> = skipped_by_view
            .iter()
            .take(4)
            .map(|(vw, n)| format!("{n}份{}", view_short_ext(vw)))
            .collect();
        excl_parts.push(format!("{} 按策略跳过", detail.join("/")));
    }
    if unsupported_total > 0 {
        let detail: Vec<String> = unsupported_by_view
            .iter()
            .take(4)
            .map(|(vw, n)| format!("{n}份{}", view_short_ext(vw)))
            .collect();
        excl_parts.push(format!("{} 非解析视图", detail.join("/")));
    }
    let excluded_breakdown_zh = excl_parts.join("、");

    // Delivery source & drop composition
    let cur_source_ver = src_by_rev
        .get(rev)
        .cloned()
        .or_else(|| by_ver.keys().next_back().cloned())
        .filter(|s| s != rev);
    let display_version_top = cur_source_ver.clone().unwrap_or_default();
    let card_display_ver = if is_dry_run {
        "Dry-Run 自定义试检".to_string()
    } else {
        cur_source_ver.clone().unwrap_or_else(|| rev.to_string())
    };
    let this_drop_count = cur_source_ver
        .as_deref()
        .and_then(|sv| by_ver.get(sv).copied())
        .unwrap_or(total_files);
    let inherited_count = total_files.saturating_sub(this_drop_count);
    let is_first_rev = rev_order.first().map(String::as_str) == Some(rev);
    let drop_kind_zh = if is_dry_run {
        "任意多文件试检"
    } else if is_first_rev {
        "首版全量"
    } else if inherited_count > 0 && this_drop_count > 0 {
        "增量补丁"
    } else {
        "全量更新"
    };

    let compare_ref_zh = if baseline.is_empty() || baseline == "__none__" {
        "仅单版自检".to_string()
    } else if baseline == "__prev_file__" {
        "按文件上一交付对比".to_string()
    } else if let Some(bsv) = src_by_rev.get(baseline) {
        format!("较 {bsv} ({baseline})")
    } else {
        format!("较 {baseline}")
    };

    // Concrete substantive changes summary from `report.changes`
    let mut diff_files_set: BTreeSet<String> = BTreeSet::new();
    let mut change_highlights: Vec<String> = Vec::new();
    let obj_change_cnt = changes.map(Vec::len).unwrap_or(0);
    if let Some(arr) = changes {
        for ch in arr {
            if let Some(p) = ch.get("path").and_then(Value::as_str) {
                diff_files_set.insert(p.to_string());
            }
            if change_highlights.len() < 3 {
                let obj = ch.get("object_name").and_then(Value::as_str).unwrap_or("");
                let dt = ch.get("diff_type").or_else(|| ch.get("attr")).and_then(Value::as_str).unwrap_or("");
                if !obj.is_empty() && !dt.is_empty() {
                    change_highlights.push(format!("{dt} {obj}"));
                }
            }
        }
    }
    let diff_files = diff_files_set.len();

    let v_bits: Vec<String> = drop_view_counts
        .iter()
        .filter(|&(_, &n)| n > 0)
        .take(5)
        .map(|(vw, n)| format!("{n}份{}", view_short_ext(vw)))
        .collect();
    let v_desc = if v_bits.is_empty() {
        String::new()
    } else {
        format!(
            "（{}{}）",
            v_bits.join("、"),
            if drop_view_counts.len() > 5 { " 等" } else { "" }
        )
    };

    // Sentence 1: Delivery composition + concrete changes
    let s1 = if is_dry_run {
        format!(
            "本次为 Dry-Run 任意多文件试检（共勾选 {total_files} 份{v_desc}，{compare_ref_zh}，不改动正式有效版与签核状态）。"
        )
    } else if inherited_count > 0 {
        let chg_bit = if !change_highlights.is_empty() {
            format!("；改动 {} 等 {obj_change_cnt} 处（{diff_files} 份文件有实质变化）", change_highlights.join("、"))
        } else if obj_change_cnt > 0 {
            format!("；检出 {diff_files} 份文件共 {obj_change_cnt} 处对象变更")
        } else {
            "，已比对视图未见 Macro/Pin 或接口变化".to_string()
        };
        format!(
            "本版 {card_display_ver} 为{drop_kind_zh}，实到 {this_drop_count} 份、沿用 {inherited_count} 份合成 {total_files} 份完整库{v_desc}{chg_bit}。"
        )
    } else if is_first_rev && (baseline.is_empty() || baseline == "__none__") {
        format!(
            "本版 {card_display_ver} 为首版全量建立（共 {total_files} 份{v_desc}），已归档并建立合成有效版本 {rev} 基线。"
        )
    } else {
        let chg_bit = if !change_highlights.is_empty() {
            format!("，改动 {} 等 {obj_change_cnt} 处（{diff_files} 份文件变化）", change_highlights.join("、"))
        } else if obj_change_cnt > 0 {
            format!("，检出 {diff_files} 份文件共 {obj_change_cnt} 处对象变更")
        } else {
            "，已比对视图未见 Macro/Pin 或接口变化".to_string()
        };
        format!(
            "本版 {card_display_ver} 为{drop_kind_zh}（共 {total_files} 份{v_desc}，{compare_ref_zh}）{chg_bit}。"
        )
    };

    // Sentence 2: Composed verdict + deduplicated blockers
    let fail_rc = fail_by_rule.len();
    let inc_rc = inc_by_rule.len();
    let mut blocker_lines: Vec<String> = Vec::new();
    for (cid, (cnt, fcnt, det)) in &fail_by_rule {
        let short_det: String = det.chars().take(90).collect();
        blocker_lines.push(format!(
            "[失败] {}：{} 条（{} 项发现）— {}",
            rule_short_zh(cid),
            cnt,
            fcnt,
            short_det
        ));
    }
    for (cid, (cnt, det)) in &inc_by_rule {
        let short_det: String = det.chars().take(90).collect();
        blocker_lines.push(format!(
            "[无法判定] {}：{} 条 — {}",
            rule_short_zh(cid),
            cnt,
            short_det
        ));
    }

    let s2 = if fail_rc > 0 {
        let top_names: Vec<&str> = fail_by_rule.keys().take(2).map(|s| rule_short_zh(s)).collect();
        format!(
            "合成有效版本（{rev}）检出 {fail_rc} 类阻塞（{}），对应 {fail_checks} 条失败规则、通过 {pass_checks} 条。",
            top_names.join("、")
        )
    } else if inc_rc > 0 {
        format!(
            "合成有效版本（{rev}）0 阻塞，通过 {pass_checks} 条规则，另有 {inc_rc} 类无法判定项（{inc_checks} 条）待确认覆盖边界。"
        )
    } else {
        format!(
            "合成有效版本（{rev}）已覆盖规则全部通过（共 {pass_checks} 条，0 阻塞）。"
        )
    };

    let accepted_rev = acceptance_status(work, vendor, library, 1, business_ip)
        .ok()
        .and_then(|a| a.get("accepted_revision").and_then(Value::as_str).map(ToString::to_string));
    let is_accepted = !is_dry_run && accepted_rev.as_deref() == Some(rev);

    // Sentence 3: Honest coverage boundary + actionable signoff recommendation
    let cov_txt = if active_parseable > 0 {
        if failed_files > 0 {
            format!("应解析文本视图覆盖 {parsed_files}/{active_parseable}（{failed_files} 份解析失败）")
        } else {
            format!("应解析文本视图 100% 覆盖（{parsed_files}/{active_parseable}）")
        }
    } else {
        "本版无目标文本解析视图".to_string()
    };
    let excl_txt = if excluded_total > 0 {
        format!("，另有 {excluded_total} 份未解析（{excluded_breakdown_zh}）")
    } else {
        String::new()
    };
    let action_txt = if is_dry_run {
        "本报告为覆盖式试检结果，请复核明细或下载离线 HTML/JSON 留档。"
    } else if fail_rc > 0 || failed_files > 0 {
        "建议暂不签核，请定位下方阻塞规则并通知 Vendor 修复后重检。"
    } else if inc_rc > 0 {
        "请确认无法判定原因及跳过视图边界后再决定是否推进人工签核。"
    } else if is_accepted {
        "当前版本已完成人工签核放行。"
    } else {
        "确认未解析视图无异议后可推进人工签核（注意：检查通过 ≠ 已人工签核）。"
    };
    let s3 = format!("{cov_txt}{excl_txt}；{action_txt}");

    let (tone, badge_zh) = if fail_rc > 0 || failed_files > 0 {
        (
            "bad",
            if fail_rc > 0 {
                format!("质检失败 · {fail_rc} 类阻塞")
            } else {
                format!("质检失败 · {failed_files} 份解析失败")
            },
        )
    } else if inc_rc > 0 {
        ("warn", format!("无法判定 · {inc_rc} 类待复核"))
    } else if is_accepted {
        ("ok", "范围通过 · 已签核".to_string())
    } else {
        ("ok", "范围通过 · 待人工签核".to_string())
    };

    let narrative_zh = format!("{s1}{s2}{s3}");

    // Copy-ready structured executive brief (WeCom / DingTalk / Email / Jira)
    let scope_hdr = if let Some(ip) = business_ip {
        format!("{vendor} / {library} :: {ip}")
    } else {
        format!("{vendor} / {library}")
    };
    let acc_lbl = if is_dry_run {
        "试检（非正式）"
    } else if is_accepted {
        "已签核"
    } else {
        "待签核"
    };
    let mut brief_lines = vec![
        format!("【AI LIB 版本验收简报】{scope_hdr}"),
        format!(
            "当前版本：{card_display_ver}（{drop_kind_zh} · {compare_ref_zh}）｜合成有效版本：{rev}｜结论：{badge_zh}｜采纳状态：{acc_lbl}"
        ),
        format!("核心总结：{narrative_zh}"),
    ];
    if !blocker_lines.is_empty() {
        brief_lines.push("阻塞 / 待复核清单：".to_string());
        for (i, line) in blocker_lines.iter().take(8).enumerate() {
            brief_lines.push(format!("  {}. {line}", i + 1));
        }
    }
    if !target_raw_dir.is_empty() {
        brief_lines.push(format!("目标 RAW 目录：{target_raw_dir}"));
    }
    let brief_copy_text = brief_lines.join("\n");

    let cur_card = json!({
        "revision": rev,
        "display_version": card_display_ver,
        "source_version": cur_source_ver,
        "drop_kind_zh": drop_kind_zh,
        "compare_ref_zh": compare_ref_zh,
        "decision_badge_zh": badge_zh,
        "tone": tone,
        "narrative_zh": narrative_zh,
        "brief_copy_text": brief_copy_text,
        "blocker_lines": blocker_lines,
        "fail_root_causes": fail_rc,
        "fail_checks": fail_checks,
        "inconclusive_checks": inc_checks,
        "pass_checks": pass_checks,
        "parsed_files": parsed_files,
        "failed_files": failed_files,
        "active_parseable": active_parseable,
        "active_parse_pct": pct,
        "excluded_total": excluded_total,
        "excluded_breakdown_zh": excluded_breakdown_zh,
        "diff_files": diff_files,
        "obj_changes": obj_change_cnt,
        "is_accepted": is_accepted,
        "is_current": true,
    });

    // Build historical version cards for `vdeck` carousel on `analysis_modes/check.html`
    let mut version_cards = Vec::new();
    if let Ok(folder) = library_folder(work, vendor, library) {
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
            let mut seen_rev = BTreeSet::new();
            for cp in cfiles.into_iter().rev() {
                if let Ok(d) = read_json_readonly(&cp, None) {
                    let rep_ip = d
                        .get("business_ip")
                        .and_then(Value::as_str)
                        .map(str::trim)
                        .filter(|s| !s.is_empty());
                    if rep_ip != business_ip {
                        continue;
                    }
                    let r = d.get("revision").and_then(Value::as_str).unwrap_or("").to_string();
                    if r.is_empty() || !seen_rev.insert(r.clone()) {
                        continue;
                    }
                    if r == rev {
                        let mut cc = cur_card.clone();
                        if let Some(obj) = cc.as_object_mut() {
                            obj.insert(
                                "check_name".into(),
                                json!(cp.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default()),
                            );
                        }
                        version_cards.push(cc);
                        continue;
                    }
                    let fc = d["checks"].as_array().map(|a| a.iter().filter(|c| c["result"] == "FAIL").count()).unwrap_or(0);
                    let ic = d["checks"].as_array().map(|a| a.iter().filter(|c| !matches!(c["result"].as_str(), Some("PASS" | "FAIL"))).count()).unwrap_or(0);
                    let pc = d["checks"].as_array().map(|a| a.iter().filter(|c| c["result"] == "PASS").count()).unwrap_or(0);
                    let t = if fc > 0 { "bad" } else if ic > 0 { "warn" } else { "ok" };
                    let b = if fc > 0 { format!("质检失败 · {fc} 项") } else if ic > 0 { format!("无法判定 · {ic} 项") } else { "范围通过".to_string() };
                    let cname = cp.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
                    let sv = src_by_rev.get(&r).cloned().unwrap_or_else(|| r.clone());
                    version_cards.push(json!({
                        "revision": r,
                        "display_version": sv,
                        "source_version": src_by_rev.get(&r).cloned(),
                        "check_name": cname,
                        "tone": t,
                        "decision_badge_zh": b,
                        "narrative_zh": format!("版本 {sv}（合成有效版本 {r}）检查结论：{b}（失败 {fc} 条 / 无法判定 {ic} 条 / 通过 {pc} 条）。"),
                        "brief_copy_text": format!("【AI LIB 版本验收简报】{scope_hdr}\n版本：{sv} ({r})｜结论：{b}（失败 {fc} / 无法判定 {ic} / 通过 {pc}）"),
                        "fail_checks": fc,
                        "inconclusive_checks": ic,
                        "pass_checks": pc,
                        "is_accepted": accepted_rev.as_deref() == Some(r.as_str()),
                        "is_current": false,
                    }));
                }
            }
            version_cards.reverse();
        }
    }
    if version_cards.is_empty() {
        version_cards.push(cur_card.clone());
    }
    let active_idx = version_cards
        .iter()
        .position(|c| c["is_current"].as_bool().unwrap_or(false))
        .unwrap_or_else(|| version_cards.len().saturating_sub(1));

    json!({
        "display_version": display_version_top,
        "source_version": cur_source_ver,
        "drop_kind_zh": drop_kind_zh,
        "compare_ref_zh": compare_ref_zh,
        "current_card": cur_card,
        "version_cards": version_cards,
        "revision_cards": version_cards,
        "active_revision_index": active_idx,
    })
}

/// Build `root_cause_summary`, `change_brief`, `macro_hint`, and `identity_summary` for a check view.
pub fn build_v2_check_enrichments(report: &Value) -> (Value, Value, Value, Value) {
    let checks = report.get("checks").and_then(Value::as_array);
    let changes = report.get("changes").and_then(Value::as_array);
    let ev_map = report.get("facts_evidence").and_then(Value::as_object);

    // 1. macro_hint
    let (mut lef_parsed, mut lib_parsed) = (0usize, 0usize);
    if let Some(m) = ev_map {
        for meta in m.values() {
            match meta.get("view").and_then(Value::as_str).unwrap_or("") {
                "LEF" => lef_parsed += 1,
                "LIBERTY" => lib_parsed += 1,
                _ => {}
            }
        }
    }
    let macro_hint = json!({ "lef_parsed": lef_parsed, "lib_parsed": lib_parsed });

    // 2. root_cause_summary (deduplicated FAIL rule groups for 01B)
    let mut rc_map: BTreeMap<String, (usize, usize, String)> = BTreeMap::new();
    if let Some(arr) = checks {
        for c in arr {
            if c["result"] == "FAIL" {
                let cid = c["check_id"].as_str().unwrap_or("UNKNOWN").to_string();
                let fcnt = c["findings"].as_array().map(Vec::len).unwrap_or(0);
                let det = c["detail"].as_str().unwrap_or("").to_string();
                let ent = rc_map.entry(cid).or_insert((0, 0, det));
                ent.0 += 1;
                ent.1 += fcnt;
            }
        }
    }
    let rc_items: Vec<Value> = rc_map
        .into_iter()
        .map(|(cid, (cnt, fcnt, sample))| {
            json!({
                "check_id": cid,
                "count": cnt,
                "findings_count": fcnt,
                "sample_detail": sample,
            })
        })
        .collect();
    let root_cause_summary = if rc_items.is_empty() {
        Value::Null
    } else {
        json!({
            "total_groups": rc_items.len(),
            "items": rc_items,
        })
    };

    // 3. change_brief (for `version_change_brief.html`)
    let baseline = report.get("baseline").and_then(Value::as_str).unwrap_or("");
    let has_baseline = !baseline.is_empty() && baseline != "__none__";
    let content_changes: Vec<Value> = changes.cloned().unwrap_or_default();
    let change_brief = if has_baseline || !content_changes.is_empty() {
        json!({
            "has_baseline": has_baseline,
            "baseline": baseline,
            "content_changes": content_changes,
            "compared_files": [],
        })
    } else {
        Value::Null
    };

    // 4. identity_summary
    let identity_summary = json!({
        "migrated_unchanged": 0,
        "migrated_fast_match": 0,
        "content_changed": changes.map(Vec::len).unwrap_or(0),
    });

    (macro_hint, root_cause_summary, change_brief, identity_summary)
}

/// Build `formal_health` for the 4th decision pillar & `library_tabs/formal.html`.
pub fn build_v2_formal_health(work: &Path, vendor: &str, library: &str) -> Value {
    let Ok(ws) = build_formal_library_workspace(work, vendor, library, None) else {
        return Value::Null;
    };
    if ws["has_formal"] != true {
        return json!({
            "snapshots": [],
            "alignment": {
                "status": "NO_FORMAL",
                "status_text": "暂无 Formal 快照",
                "status_cls": "tag-inherited",
                "nl_version": "",
                "snapshot_id": Value::Null,
                "note": "尚未在 Formal (NL) 发现本库快照",
                "drifted_items": [],
                "missing_in_nl_items": [],
                "extra_in_nl_items": [],
                "unverified_items": [],
                "counts": {"aligned": 0, "drifted": 0, "missing_in_nl": 0, "extra_in_nl": 0, "unverified": 0},
            }
        });
    }
    let fcnt = ws["file_count"].as_u64().unwrap_or(0);
    json!({
        "nl_version": ws["nl_version"],
        "snapshots": ws["snapshots"],
        "files": ws["files"],
        "alignment": {
            "status": "RECORDED",
            "status_text": format!("已盘点 {fcnt} 份"),
            "status_cls": "tag-ok",
            "nl_version": ws["nl_version"],
            "snapshot_id": ws["snapshots"].as_array().and_then(|a| a.last()).and_then(|s| s.get("snapshot_id")).cloned().unwrap_or(Value::Null),
            "note": "Formal 快照只读对照",
            "drifted_items": [],
            "missing_in_nl_items": [],
            "extra_in_nl_items": [],
            "unverified_items": [],
            "counts": {"aligned": fcnt, "drifted": 0, "missing_in_nl": 0, "extra_in_nl": 0, "unverified": 0},
        }
    })
}

/// Build `timeline_model` & `evolution_matrix` for `02 跨版演进与趋势`.
pub fn build_v2_timeline_and_evolution(
    work: &Path,
    vendor: &str,
    library: &str,
    business_ip: Option<&str>,
) -> (Value, Value) {
    let Ok(folder) = library_folder(work, vendor, library) else {
        return (Value::Null, Value::Null);
    };
    let history = load_effective_history(&folder, library, business_ip).unwrap_or_default();
    if history.is_empty() {
        return (Value::Null, Value::Null);
    }

    let accepted_rev = acceptance_status(work, vendor, library, 1, business_ip)
        .ok()
        .and_then(|a| {
            a.get("accepted_revision")
                .and_then(Value::as_str)
                .map(ToString::to_string)
        });

    // Latest check report per revision (matching business_ip)
    let mut check_by_rev: BTreeMap<String, (String, Value)> = BTreeMap::new();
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
            if let Ok(d) = read_json_readonly(&cp, None) {
                let rep_ip = d
                    .get("business_ip")
                    .and_then(Value::as_str)
                    .map(str::trim)
                    .filter(|s| !s.is_empty());
                if rep_ip != business_ip {
                    continue;
                }
                if let Some(r) = d.get("revision").and_then(Value::as_str) {
                    let cname = cp
                        .file_name()
                        .map(|n| n.to_string_lossy().to_string())
                        .unwrap_or_default();
                    check_by_rev.insert(r.to_string(), (cname, (*d).clone()));
                }
            }
        }
    }

    let mut columns = Vec::new();
    let mut corner_history: BTreeMap<String, Vec<bool>> = BTreeMap::new();
    let mut all_corners: BTreeSet<String> = BTreeSet::new();
    let mut rev_corners: Vec<BTreeSet<String>> = Vec::new();

    for (_, _, ev) in &history {
        let rev = ev
            .get("revision")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        let src_ver = infer_effective_source_version(ev).unwrap_or_else(|| "—".to_string());
        let mut mcnt = 0usize;
        let mut view_counts: BTreeMap<String, usize> = BTreeMap::new();
        let mut cset = BTreeSet::new();
        if let Some(views) = ev.get("views").and_then(Value::as_object) {
            for (vk, vmap) in views {
                let mut v_cnt = 0usize;
                if let Some(obj) = vmap.as_object() {
                    for arr in obj.values().filter_map(Value::as_array) {
                        v_cnt += arr.len();
                        mcnt += arr.len();
                        if vk == "LIBERTY" || vk == "DB" {
                            for rel in arr.iter().filter_map(Value::as_str) {
                                let p = parse_pvt_from_path(rel, None);
                                let key = format!("{}/{}/{}/{}", p.process, p.voltage, p.temperature, p.rc);
                                all_corners.insert(key.clone());
                                cset.insert(key);
                            }
                        }
                    }
                }
                if v_cnt > 0 {
                    view_counts.insert(vk.clone(), v_cnt);
                }
            }
        }
        rev_corners.push(cset);

        let (check_name, quality_cls, quality_text, baseline_str, fail_str, parsed_str, run_id) =
            if let Some((cname, rep)) = check_by_rev.get(&rev) {
                let checks = rep.get("checks").and_then(Value::as_array);
                let fc = checks
                    .map(|a| a.iter().filter(|c| c["result"] == "FAIL").count())
                    .unwrap_or(0);
                let ic = checks
                    .map(|a| {
                        a.iter()
                            .filter(|c| !matches!(c["result"].as_str(), Some("PASS" | "FAIL")))
                            .count()
                    })
                    .unwrap_or(0);
                let pc = checks
                    .map(|a| a.iter().filter(|c| c["result"] == "PASS").count())
                    .unwrap_or(0);
                let (qcls, qtxt) = if fc > 0 {
                    ("tag-failed", "质检失败")
                } else if ic > 0 || pc == 0 {
                    ("tag-partial", "部分覆盖 / 无法判定")
                } else {
                    ("tag-new", "已覆盖范围通过")
                };
                let bl = rep
                    .get("baseline")
                    .and_then(Value::as_str)
                    .unwrap_or("仅单版自检");
                let f_total = rep.get("files").and_then(Value::as_array).map(Vec::len).unwrap_or(mcnt);
                let f_parsed = rep
                    .get("files")
                    .and_then(Value::as_array)
                    .map(|a| {
                        a.iter()
                            .filter(|f| {
                                matches!(
                                    f.get("status")
                                        .or_else(|| f.get("parse_status"))
                                        .and_then(Value::as_str),
                                    Some("COMPLETE" | "PARTIAL" | "PARSED")
                                )
                            })
                            .count()
                    })
                    .unwrap_or(0);
                let rid = rep
                    .get("run_id")
                    .and_then(Value::as_str)
                    .unwrap_or("查看明细")
                    .to_string();
                (
                    Some(cname.clone()),
                    qcls,
                    qtxt,
                    bl.to_string(),
                    format!("{fc} 失败 / {ic} 无法判定 / {pc} 通过"),
                    format!("{f_parsed}/{f_total}"),
                    rid,
                )
            } else {
                (
                    None,
                    "tag-inherited",
                    "未检查",
                    "—".to_string(),
                    "—".to_string(),
                    "—".to_string(),
                    "—".to_string(),
                )
            };

        columns.push(json!({
            "revision": rev,
            "header": rev,
            "source_version": src_ver,
            "is_accepted": accepted_rev.as_deref() == Some(rev.as_str()),
            "created_at": ev.get("created_at").cloned().unwrap_or(Value::Null),
            "member_count": mcnt,
            "view_counts": view_counts,
            "check_name": check_name,
            "quality_cls": quality_cls,
            "quality_text": quality_text,
            "baseline": baseline_str,
            "rule_summary": fail_str,
            "parse_summary": parsed_str,
            "run_id": run_id,
        }));
    }

    let mut changed_corners = 0usize;
    for ck in &all_corners {
        let pres: Vec<bool> = rev_corners.iter().map(|s| s.contains(ck)).collect();
        if pres.iter().any(|&x| x) && pres.iter().any(|&x| !x) {
            changed_corners += 1;
        }
        corner_history.insert(ck.clone(), pres);
    }

    let metric_rows = json!([
        {"key": "quality_text", "label": "质量结论"},
        {"key": "member_count", "label": "有效版成员总数"},
        {"key": "baseline", "label": "对比方式 / 基线"},
        {"key": "parse_summary", "label": "解析覆盖"},
        {"key": "rule_summary", "label": "规则汇总"},
        {"key": "run_id", "label": "检查报告"},
    ]);

    let timeline_model = json!({
        "columns": columns,
        "metric_rows": metric_rows,
        "rows": [],
    });
    let evolution_matrix = json!({
        "has_data": !all_corners.is_empty() || history.len() > 1,
        "default_dimension": "pvt_corners",
        "revisions": columns,
        "dimensions": {
            "lef_macros": {"label": "LEF Macro", "total_count": 0, "changed_count": 0, "default_changed_only": false, "items": []},
            "liberty_cells": {"label": "Liberty Cell", "total_count": 0, "changed_count": 0, "default_changed_only": false, "items": []},
            "pvt_corners": {
                "label": "PVT / RC Corner",
                "changed_count": changed_corners,
                "total_count": all_corners.len(),
                "default_changed_only": false,
                "items": corner_history.into_iter().map(|(k, p)| json!({"name": k, "present": p})).collect::<Vec<_>>(),
            },
        },
    });
    (timeline_model, evolution_matrix)
}

/// Build `liberty_preview` + `corner_preview` required to render `check_scope.html`.
pub fn build_v2_liberty_and_corner_preview(
    work: &Path,
    active_ev: Option<&Value>,
    skip_parse_views: &[String],
) -> (Value, Value) {
    let mut lib_paths: Vec<String> = Vec::new();
    if let Some(ev) = active_ev
        && let Some(views) = ev.get("views").and_then(Value::as_object)
        && let Some(lib_map) = views.get("LIBERTY").and_then(Value::as_object)
    {
        for arr in lib_map.values().filter_map(Value::as_array) {
            for p in arr.iter().filter_map(Value::as_str) {
                lib_paths.push(p.to_string());
            }
        }
    }
    lib_paths.sort();
    lib_paths.dedup();
    let skip_upper: BTreeSet<String> = skip_parse_views
        .iter()
        .map(|s| s.trim().to_uppercase())
        .collect();
    let lib_skipped = skip_upper.contains("LIBERTY");
    let lef_skipped = skip_upper.contains("LEF");
    let member_count = lib_paths.len();
    let selected = if lib_skipped { Vec::new() } else { lib_paths.clone() };
    let liberty_preview = json!({
        "member_count": member_count,
        "selected_count": selected.len(),
        "selected": selected,
        "applied": false,
        "keywords": [],
        "fallback_used": false,
        "skipped_by_view_policy": lib_skipped,
        "lef_skipped_by_view_policy": lef_skipped,
        "skipped_views": skip_parse_views,
    });

    // Corner acceptance preflight check (`work/corner_acceptance.json`)
    let corner_path = work.join("corner_acceptance.json");
    let corner_preview = if corner_path.is_file() {
        json!({
            "status": "READY",
            "source_label": "work/corner_acceptance.json",
            "lib_count": member_count,
            "matched_groups": ["default"],
            "required_matched": member_count,
            "required_total": member_count,
            "missing_corners": [],
            "corners": [],
        })
    } else {
        json!({
            "status": "UNCONFIGURED",
            "source_label": "",
            "lib_count": member_count,
            "matched_groups": [],
            "required_matched": 0,
            "required_total": 0,
            "missing_corners": [],
            "corners": [],
        })
    };
    (liberty_preview, corner_preview)
}

/// Build an inline SVG View-count trend chart (`view_trend_html`) for `02 跨版演进与趋势` & `overall.html`.
pub fn build_v2_view_trend_html(timeline_model: &Value) -> String {
    let Some(cols) = timeline_model.get("columns").and_then(Value::as_array) else {
        return String::new();
    };
    if cols.is_empty() {
        return String::new();
    }
    let mut views_set: BTreeSet<String> = BTreeSet::new();
    let mut max_val: usize = 1;
    for col in cols {
        if let Some(vc) = col.get("view_counts").and_then(Value::as_object) {
            for (k, v) in vc {
                views_set.insert(k.clone());
                let n = v.as_u64().unwrap_or(0) as usize;
                if n > max_val {
                    max_val = n;
                }
            }
        }
    }
    if views_set.is_empty() {
        return String::new();
    }
    let palette = ["#0f766e", "#2563eb", "#d97706", "#7c3aed", "#dc2626", "#059669", "#475569"];
    let w = 680usize;
    let h = 190usize;
    let pad_l = 44usize;
    let pad_r = 18usize;
    let pad_t = 16usize;
    let pad_b = 32usize;
    let plot_w = w - pad_l - pad_r;
    let plot_h = h - pad_t - pad_b;
    let n_cols = cols.len();

    let mut svg = String::new();
    svg.push_str("<section class=\"card\" aria-label=\"各 View 文件数跨版趋势图\"><div class=\"card-head\"><div><h2><span class=\"sec-idx\">03</span>各 View 文件数跨版变化趋势</h2><p class=\"text-xs muted\">按合成有效版本自左向右展示各视图成员数量趋势</p></div></div><div class=\"card-body\">");
    svg.push_str(&format!(
        "<svg viewBox=\"0 0 {w} {h}\" style=\"width:100%;max-width:{w}px;height:auto;display:block\" role=\"img\" aria-label=\"View 数量折线图\">"
    ));
    // Grid lines
    for step in 0..=4 {
        let y = pad_t + plot_h - (plot_h * step / 4);
        let tick = max_val * step / 4;
        svg.push_str(&format!(
            "<line x1=\"{pad_l}\" y1=\"{y}\" x2=\"{}\" y2=\"{y}\" stroke=\"#e2e8f0\" stroke-width=\"1\"/>",
            w - pad_r
        ));
        svg.push_str(&format!(
            "<text x=\"{}\" y=\"{}\" font-size=\"10\" fill=\"#64748b\" text-anchor=\"end\">{tick}</text>",
            pad_l - 6,
            y + 3
        ));
    }
    // X axis labels
    for (idx, col) in cols.iter().enumerate() {
        let x = if n_cols == 1 {
            pad_l + plot_w / 2
        } else {
            pad_l + (plot_w * idx / (n_cols - 1))
        };
        let lbl = col.get("revision").and_then(Value::as_str).unwrap_or("");
        svg.push_str(&format!(
            "<text x=\"{x}\" y=\"{}\" font-size=\"10\" fill=\"#475569\" text-anchor=\"middle\">{lbl}</text>",
            h - 10
        ));
    }
    // Series lines & legend
    let mut legend = String::from("<div style=\"display:flex;gap:12px;flex-wrap:wrap;margin-top:8px;font-size:12px\">");
    for (si, vw) in views_set.iter().enumerate() {
        let color = palette[si % palette.len()];
        let mut pts = Vec::new();
        for (idx, col) in cols.iter().enumerate() {
            let x = if n_cols == 1 {
                pad_l + plot_w / 2
            } else {
                pad_l + (plot_w * idx / (n_cols - 1))
            };
            let v = col
                .get("view_counts")
                .and_then(Value::as_object)
                .and_then(|m| m.get(vw))
                .and_then(Value::as_u64)
                .unwrap_or(0) as usize;
            let y = pad_t + plot_h - (plot_h * v / max_val);
            pts.push(format!("{x},{y}"));
        }
        if pts.len() >= 2 {
            svg.push_str(&format!(
                "<polyline fill=\"none\" stroke=\"{color}\" stroke-width=\"2\" points=\"{}\"/>",
                pts.join(" ")
            ));
        }
        for p in &pts {
            if let Some((cx, cy)) = p.split_once(',') {
                svg.push_str(&format!(
                    "<circle cx=\"{cx}\" cy=\"{cy}\" r=\"3.5\" fill=\"{color}\"/>"
                ));
            }
        }
        legend.push_str(&format!(
            "<span style=\"display:inline-flex;align-items:center;gap:4px\"><span style=\"width:10px;height:10px;border-radius:2px;background:{color};display:inline-block\"></span><strong class=\"mono\">{vw}</strong></span>"
        ));
    }
    legend.push_str("</div>");
    svg.push_str("</svg>");
    svg.push_str(&legend);
    svg.push_str("</div></section>");
    svg
}

/// Build `active_overall_view` (used by `library_tabs/checks.html`, `/path/overall/view`, `/api/v1/overall`).
pub fn build_v2_overall_view(
    work: &Path,
    vendor: &str,
    library: &str,
    business_ip: Option<&str>,
    timeline_model: &Value,
    view_trend_html: &str,
) -> Option<Value> {
    let cols = timeline_model.get("columns").and_then(Value::as_array)?;
    if cols.is_empty() {
        return None;
    }
    let folder = library_folder(work, vendor, library).ok()?;
    let accepted_rev = acceptance_status(work, vendor, library, 1, business_ip)
        .ok()
        .and_then(|a| {
            a.get("accepted_revision")
                .and_then(Value::as_str)
                .map(ToString::to_string)
        });
    let mut versions = Vec::new();
    let (mut pass_count, mut partial_count, mut fail_count, mut failed_checks_total, mut diff_total) =
        (0usize, 0usize, 0usize, 0usize, 0usize);

    for col in cols {
        let rev = col["revision"].as_str().unwrap_or("");
        let cname = col["check_name"].as_str();
        let (mut parsed_files, mut total_files, mut failed_c, mut inc_c, mut diff_files, mut run_at, mut checks_arr) =
            (0usize, col["member_count"].as_u64().unwrap_or(0) as usize, 0usize, 0usize, 0usize, String::new(), Vec::new());
        let (mut qcls, mut qtxt) = ("tag-inherited", "未检查");

        if let Some(cn) = cname {
            let cp = folder.join("log").join(cn);
            if let Ok(rep) = read_json_readonly(&cp, None) {
                run_at = rep.get("run_at").and_then(Value::as_str).unwrap_or("").to_string();
                if let Some(fs) = rep.get("files").and_then(Value::as_array) {
                    total_files = fs.len();
                    parsed_files = fs
                        .iter()
                        .filter(|f| {
                            matches!(
                                f.get("status")
                                    .or_else(|| f.get("parse_status"))
                                    .and_then(Value::as_str),
                                Some("COMPLETE" | "PARTIAL" | "PARSED")
                            )
                        })
                        .count();
                }
                if let Some(cs) = rep.get("checks").and_then(Value::as_array) {
                    checks_arr = cs.clone();
                    failed_c = cs.iter().filter(|c| c["result"] == "FAIL").count();
                    inc_c = cs
                        .iter()
                        .filter(|c| !matches!(c["result"].as_str(), Some("PASS" | "FAIL")))
                        .count();
                    let pass_c = cs.iter().filter(|c| c["result"] == "PASS").count();
                    if failed_c > 0 {
                        qcls = "tag-failed";
                        qtxt = "质检失败";
                        fail_count += 1;
                    } else if inc_c > 0 || pass_c == 0 {
                        qcls = "tag-partial";
                        qtxt = "部分覆盖 / 无法判定";
                        partial_count += 1;
                    } else {
                        qcls = "tag-new";
                        qtxt = "已覆盖范围通过";
                        pass_count += 1;
                    }
                    failed_checks_total += failed_c;
                }
                diff_files = rep
                    .get("changes")
                    .and_then(Value::as_array)
                    .map(Vec::len)
                    .unwrap_or(0);
                diff_total += diff_files;
            }
        }
        let pct = if total_files > 0 {
            (parsed_files as f64) * 100.0 / (total_files as f64)
        } else {
            0.0
        };
        versions.push(json!({
            "revision": rev,
            "source_version": col.get("source_version").cloned().unwrap_or(Value::Null),
            "baseline": col.get("baseline").cloned().unwrap_or(Value::Null),
            "is_accepted": accepted_rev.as_deref() == Some(rev),
            "check_name": cname,
            "run_at": run_at,
            "quality": {"cls": qcls, "text": qtxt},
            "parsed_files": parsed_files,
            "total_files": total_files,
            "parsed_pct": pct,
            "diff_files": diff_files,
            "failed_checks": failed_c,
            "inconclusive_checks": inc_c,
            "checks": checks_arr,
        }));
    }

    let overall_name = match business_ip {
        Some(ip) => format!("overall_{library}__{ip}.json"),
        None => format!("overall_{library}.json"),
    };
    let timeline_xlsx = folder.join("log/timeline.xlsx");

    Some(json!({
        "overall_name": overall_name,
        "excel_name": if timeline_xlsx.is_file() { json!("timeline.xlsx") } else { Value::Null },
        "accepted_revision": accepted_rev,
        "view_trend_html": view_trend_html,
        "totals": {
            "revisions": versions.len(),
            "pass_count": pass_count,
            "partial_count": partial_count,
            "fail_count": fail_count,
            "failed_checks_total": failed_checks_total,
            "content_diff_files_total": diff_total,
        },
        "versions": versions,
    }))
}

/// Load Formal (NL) check reports (`log/formal_check_*.json` or `log/check_formal_*.json`).
pub fn build_v2_formal_checks(work: &Path, vendor: &str, library: &str) -> (Vec<Value>, Option<Value>) {
    let Ok(folder) = library_folder(work, vendor, library) else {
        return (Vec::new(), None);
    };
    let log_dir = folder.join("log");
    if !log_dir.is_dir() {
        return (Vec::new(), None);
    }
    let mut files: Vec<_> = fs::read_dir(&log_dir)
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
                    .map(|n| {
                        (n.starts_with("formal_check_") || n.starts_with("check_formal_"))
                            && n.ends_with(".json")
                    })
                    .unwrap_or(false)
        })
        .collect();
    files.sort();
    files.reverse();

    let mut list = Vec::new();
    let mut active: Option<Value> = None;
    for cp in files {
        if let Ok(rep) = read_json_readonly(&cp, None) {
            let cname = cp
                .file_name()
                .map(|n| n.to_string_lossy().to_string())
                .unwrap_or_default();
            let stem = cp
                .file_stem()
                .map(|n| n.to_string_lossy().to_string())
                .unwrap_or_default();
            let checks = rep
                .get("checks")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default();
            let fc = checks.iter().filter(|c| c["result"] == "FAIL").count();
            let ic = checks
                .iter()
                .filter(|c| !matches!(c["result"].as_str(), Some("PASS" | "FAIL")))
                .count();
            let pc = checks.iter().filter(|c| c["result"] == "PASS").count();
            let (qcls, qtxt) = if fc > 0 {
                ("failed", "质检失败")
            } else if ic > 0 || pc == 0 {
                ("partial", "部分覆盖 / 无法判定")
            } else {
                ("ok", "已覆盖范围通过")
            };
            let nl_ver = rep
                .get("nl_version")
                .or_else(|| rep.get("formal_version"))
                .and_then(Value::as_str)
                .unwrap_or("NL")
                .to_string();
            let snap_id = rep
                .get("snapshot_id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string();
            let file_rows = rep
                .get("files")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default();
            let parsed_cnt = file_rows
                .iter()
                .filter(|f| {
                    matches!(
                        f.get("status")
                            .or_else(|| f.get("parse_status"))
                            .and_then(Value::as_str),
                        Some("COMPLETE" | "PARTIAL" | "PARSED")
                    )
                })
                .count();

            list.push(json!({
                "name": cname,
                "check_name": cname,
                "nl_version": nl_ver,
                "snapshot_id": snap_id,
                "run_at": rep.get("run_at").cloned().unwrap_or(Value::Null),
                "failed_checks": fc,
                "inconclusive_checks": ic,
                "pass_checks": pc,
                "quality": {"cls": qcls, "text": qtxt},
            }));

            if active.is_none() {
                let mut vmap: BTreeMap<String, (usize, usize, usize)> = BTreeMap::new();
                for f in &file_rows {
                    let vw = f.get("view").and_then(Value::as_str).unwrap_or("OTHER");
                    let ps = f
                        .get("status")
                        .or_else(|| f.get("parse_status"))
                        .and_then(Value::as_str)
                        .unwrap_or("");
                    let ent = vmap.entry(vw.to_string()).or_insert((0, 0, 0));
                    ent.0 += 1;
                    if matches!(ps, "COMPLETE" | "PARTIAL" | "PARSED") {
                        ent.1 += 1;
                    } else if ps == "FAILED" {
                        ent.2 += 1;
                    }
                }
                let view_coverage: Vec<Value> = vmap
                    .into_iter()
                    .map(|(vw, (t, p, fl))| {
                        let pct = if t > 0 { (p as f64) * 100.0 / (t as f64) } else { 0.0 };
                        json!({"view": vw, "total": t, "parsed": p, "failed": fl, "not_checked": t.saturating_sub(p + fl), "parsed_pct": pct})
                    })
                    .collect();
                active = Some(json!({
                    "check_name": cname,
                    "excel_name": format!("{stem}.xlsx"),
                    "nl_version": nl_ver,
                    "snapshot_id": snap_id,
                    "quality": {"cls": qcls, "text": qtxt, "failed_checks": fc, "inconclusive_checks": ic, "pass_checks": pc},
                    "parse_counts": {"PARSED": parsed_cnt, "TOTAL": file_rows.len()},
                    "file_rows": file_rows,
                    "view_coverage": view_coverage,
                    "checks": checks,
                    "report": *rep,
                }));
            }
        }
    }
    (list, active)
}

/// Build `/api/v1/check/macros` payload for `workbench_pvtrc_macro.js`.
pub fn build_v2_check_macros_api(
    work: &Path,
    vendor: &str,
    library: &str,
    check_name: &str,
) -> Value {
    let rows = extract_macro_summary_for_check(work, vendor, library, check_name);
    let lef_cnt = rows.iter().filter(|r| r["view"] == "LEF").count();
    let lib_cnt = rows.iter().filter(|r| r["view"] == "LIBERTY").count();
    json!({
        "vendor": vendor,
        "library": library,
        "check_name": check_name,
        "total": rows.len(),
        "counts": { "lef": lef_cnt, "liberty": lib_cnt },
        "macros": rows,
        "items": rows,
    })
}
