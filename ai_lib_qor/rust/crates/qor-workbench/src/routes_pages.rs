//! Clean IA multi-page SSR routes (`/`, `/path/library`, `/path/check/view`,
//! `/path/facts/view`, `/path/facts/compare`, `/path/formal`, `/path/formal/library`,
//! `/system`, `/path/index`, `/path/help`) + deep JSON APIs (`evolution`, `organizer`,
//! `facts`, `formal`, `search`) + form action handlers.

use crate::app::AppState;
use crate::deep_views::{
    OrganizerApplyRequest, apply_organizer_changes, build_catalog_4dim, build_evolution_matrix,
    build_formal_library_workspace, compare_fact_details, cross_library_search,
    extract_macro_summary_for_check, get_organizer_state, list_all_formal_assets, load_fact_detail,
    render_formal_catalog_excel_bytes, render_formal_filelist, run_library_auto_partition,
};
use crate::error::{Result, WorkbenchError};
use crate::ssr_views::{
    build_check_analysis_context, build_formal_portal_context, build_help_context,
    build_index_page_context, build_library_context, build_overview_context,
    build_pvt_inventory_value, common_context,
};
use crate::template_engine::RequestContext;
use crate::v2_viewmodels::{build_v2_check_macros_api, build_v2_organizer_state};
use axum::Json;
use axum::body::Bytes;
use axum::extract::{Form, Query, State};
use axum::http::{HeaderMap, HeaderValue, header};
use axum::response::{Html, IntoResponse, Redirect, Response};
use qor_agent::{
    SkillSummary, agent_config_status, discover_skills, list_advisor_tools,
    load_pd_lib_agent_prompt,
};
use qor_application::{
    CheckRunOptions, accept_revision, acceptance_status, auto_evolve_effective, load_deliveries,
    load_effective_history, query_libraries, rebuild_catalog, refresh_index, rollback_acceptance,
    run_effective_check,
};
use qor_reporting::{
    build_report_viewmodel, render_eda_script, render_offline_html, write_overview_excel_atomic,
};
use qor_sources::config_reader::{load_work_config, raw_root_values};
use qor_sources::root_inventory::{InventoryOptions, inventory_sources};
use qor_sources::layout::library_folder;
use qor_versions::{read_json_readonly, write_json_atomic};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::sync::Arc;

fn rule_title_zh(rule_id: &str) -> &str {
    match rule_id {
        "LEF_LIBERTY_PIN_MATCH" => "LEF ↔ Liberty 引脚一致性",
        "LEF_MACRO_DIFF" => "LEF Macro 跨版本对比",
        "LIBERTY_INTERFACE_DIFF" => "Liberty 接口与工作条件对比",
        "VERILOG_PARTIAL_DIFF" => "Verilog 模块端口对比",
        "NETLIST_PARTIAL_DIFF" => "CDL / SPICE 子电路对比",
        "LIB_DB_PAIRING" => "LIB ↔ DB 清单配对",
        "PVT_RC_CORNER_DIFF" => "PVT / RC Corner 增减对比",
        "LIBERTY_CORNER_COVERAGE" => "Liberty PVT/RC Corner 覆盖验收",
        "FORMAL_SNAPSHOT_LINK_CONFLICT" => "Formal 快照软链冲突核验",
        other => other,
    }
}

fn infer_view_from_check(check_id: &str) -> &'static str {
    let up = check_id.to_uppercase();
    if up.contains("LEF") && up.contains("LIBERTY") {
        "LEF"
    } else if up.contains("LEF") {
        "LEF"
    } else if up.contains("LIBERTY") || up.contains("PVT") || up.contains("CORNER") {
        "LIBERTY"
    } else if up.contains("DB") {
        "DB"
    } else if up.contains("VERILOG") {
        "VERILOG"
    } else if up.contains("NETLIST") || up.contains("CDL") || up.contains("SPICE") {
        "CDL"
    } else {
        "ALL"
    }
}

fn effective_sources(effective: Option<&Value>) -> (Vec<String>, bool) {
    let Some(effective) = effective else { return (Vec::new(), false) };
    if let Some(chain) = effective.get("applied_deliveries").and_then(Value::as_array) {
        return (chain.iter().filter_map(Value::as_str).map(ToString::to_string).collect(), true);
    }
    let mut sources = BTreeSet::new();
    if let Some(views) = effective.get("views").and_then(Value::as_object) {
        for versions in views.values().filter_map(Value::as_object) {
            sources.extend(versions.keys().cloned());
        }
    }
    (sources.into_iter().collect(), false)
}

#[cfg(test)]
mod effective_source_tests {
    use super::*;

    #[test]
    fn legacy_member_sources_are_not_misrepresented_as_ordered_chain() {
        let legacy = json!({"views": {"LEF": {"20260101_base": ["a.lef"], "20260201_fix": ["b.lef"]}}});
        let (sources, recorded) = effective_sources(Some(&legacy));
        assert_eq!(sources, vec!["20260101_base", "20260201_fix"]);
        assert!(!recorded);
        let modern = json!({"applied_deliveries": ["20260201_full", "20260301_patch"]});
        let (sources, recorded) = effective_sources(Some(&modern));
        assert_eq!(sources, vec!["20260201_full", "20260301_patch"]);
        assert!(recorded);
    }
}

fn value_compact(v: Option<&Value>) -> String {
    match v {
        None | Some(Value::Null) => "—".to_string(),
        Some(Value::String(s)) if !s.trim().is_empty() => s.clone(),
        Some(Value::String(_)) => "—".to_string(),
        Some(other) => other.to_string(),
    }
}

fn flatten_findings_from_checks(checks: &[Value]) -> (Vec<Value>, Vec<String>) {
    let mut rows = Vec::new();
    let mut diff_types = BTreeSet::new();
    for c in checks {
        let cid = c.get("check_id").and_then(Value::as_str).unwrap_or("");
        let fallback_view = infer_view_from_check(cid);
        if let Some(findings) = c.get("findings").and_then(Value::as_array) {
            for f in findings.iter().take(200) {
                let vw = f
                    .get("view")
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .unwrap_or(fallback_view);
                let dt = f
                    .get("diff_type")
                    .or_else(|| f.get("type"))
                    .or_else(|| f.get("code"))
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .unwrap_or("INFO");
                diff_types.insert(dt.to_string());
                let obj_name = f
                    .get("object_name")
                    .or_else(|| f.get("macro"))
                    .or_else(|| f.get("cell"))
                    .or_else(|| f.get("module"))
                    .or_else(|| f.get("object"))
                    .or_else(|| f.get("pin"))
                    .or_else(|| f.get("path"))
                    .and_then(Value::as_str)
                    .unwrap_or("—");
                let detail = f
                    .get("detail")
                    .or_else(|| f.get("message"))
                    .or_else(|| f.get("reason"))
                    .and_then(Value::as_str)
                    .unwrap_or("");
                rows.push(json!({
                    "check_id": cid,
                    "view": vw,
                    "object_name": obj_name,
                    "diff_type": dt,
                    "old_value": value_compact(f.get("old_value").or_else(|| f.get("old"))),
                    "new_value": value_compact(f.get("new_value").or_else(|| f.get("new"))),
                    "detail": detail,
                }));
            }
        }
    }
    (rows, diff_types.into_iter().collect())
}

fn group_checks_by_rule(checks: &[Value]) -> Vec<Value> {
    let mut by_id: BTreeMap<String, Vec<Value>> = BTreeMap::new();
    for c in checks {
        let cid = c.get("check_id").and_then(Value::as_str).unwrap_or("UNKNOWN").to_string();
        by_id.entry(cid).or_default().push(c.clone());
    }
    let mut groups: Vec<Value> = by_id
        .into_iter()
        .map(|(cid, mut entries)| {
            entries.sort_by_key(|e| match e["result"].as_str().unwrap_or("") {
                "FAIL" => 0,
                "INCONCLUSIVE" => 1,
                _ => 2,
            });
            let fail_c = entries.iter().filter(|e| e["result"] == "FAIL").count();
            let inc_c = entries
                .iter()
                .filter(|e| e["result"] != "PASS" && e["result"] != "FAIL")
                .count();
            let pass_c = entries.iter().filter(|e| e["result"] == "PASS").count();
            let findings_total: usize = entries
                .iter()
                .map(|e| e["findings"].as_array().map(Vec::len).unwrap_or(0))
                .sum();
            let priority = if fail_c > 0 { 2 } else if inc_c > 0 { 1 } else { 0 };
            let status_code = if fail_c > 0 {
                "FAIL"
            } else if inc_c > 0 {
                "INCONCLUSIVE"
            } else {
                "PASS"
            };
            json!({
                "check_id": cid,
                "title": rule_title_zh(&cid),
                "priority": priority,
                "status_code": status_code,
                "fail_count": fail_c,
                "inconclusive_count": inc_c,
                "pass_count": pass_c,
                "total_count": entries.len(),
                "findings_total": findings_total,
                "entries": entries,
            })
        })
        .collect();
    groups.sort_by(|a, b| {
        b["priority"]
            .as_u64()
            .cmp(&a["priority"].as_u64())
            .then_with(|| b["fail_count"].as_u64().cmp(&a["fail_count"].as_u64()))
            .then_with(|| a["check_id"].as_str().cmp(&b["check_id"].as_str()))
    });
    groups
}

fn quality_copy(code: &str, fail: usize, inc: usize, pass: usize, total_files: usize, parsed_files: usize) -> (&'static str, String, &'static str) {
    match code {
        "FAIL" => (
            "● 阻断 (FAIL)",
            format!("{fail} 项失败{}", if inc > 0 { format!("，{inc} 项无法判定") } else { String::new() }),
            "查看阻断",
        ),
        "INCONCLUSIVE" | "PARTIAL" => (
            "▲ 无法判定（缺证据）",
            format!("{inc} 项缺证据（未覆盖或无基线）· 0 失败"),
            "复核确认",
        ),
        "SCOPE_PASS" => (
            if parsed_files < total_files && total_files > 0 {
                "◐ 已检项通过（未全覆盖）"
            } else {
                "✓ 范围内通过"
            },
            format!("{pass} 项通过 · 已解析 {parsed_files}/{total_files}（待人工采纳）"),
            "去签核",
        ),
        "PASS" => (
            "✓ 规则全通过",
            format!("{pass}/{pass} 项通过（待人工采纳）"),
            "去签核",
        ),
        _ => ("○ 尚未检查", "未检查 ≠ 通过".to_string(), "去检查"),
    }
}

fn enrich_sidebar_quality(ctx: &mut Map<String, Value>, libraries: &[Value]) {
    let mut by_key = BTreeMap::new();
    for l in libraries {
        let v = l["vendor"].as_str().unwrap_or("");
        let n = l["library"].as_str().unwrap_or("");
        let qc = l["quality_code"].as_str().unwrap_or("UNCHECKED");
        by_key.insert((v.to_string(), n.to_string()), qc.to_string());
    }
    if let Some(arr) = ctx.get_mut("all_libraries").and_then(Value::as_array_mut) {
        for item in arr {
            let v = item["vendor"].as_str().unwrap_or("").to_string();
            let n = item["library"].as_str().unwrap_or("").to_string();
            let qc = by_key.get(&(v, n)).cloned().unwrap_or_else(|| "UNCHECKED".to_string());
            if let Some(obj) = item.as_object_mut() {
                obj.insert("quality_code".into(), json!(qc));
            }
        }
    }
}

/// Clean IA Triage Overview (`/` -> `overview.html`).
pub async fn overview_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let templates = Arc::clone(&state.templates);
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let mut ctx = build_overview_context(&work, &csrf, &params)?;
        let raw_libs = ctx
            .get("libraries")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();

        let mut fail_count = 0usize;
        let mut inconclusive_count = 0usize;
        let mut unchecked_count = 0usize;
        let mut accepted_count = 0usize;
        let mut pending_accept_count = 0usize;
        let mut delivery_count = 0usize;
        let mut enriched = Vec::new();

        for mut row in raw_libs {
            delivery_count += row["delivery_count"].as_u64().unwrap_or(0) as usize;
            let latest_rev = row["latest_revision"].as_str().map(ToString::to_string);
            let acc_rev = row["accepted_revision"].as_str().map(ToString::to_string);
            let is_latest_accepted = latest_rev.is_some() && latest_rev == acc_rev;
            if is_latest_accepted {
                accepted_count += 1;
            }
            let (q_code, fail_c, inc_c, pass_c) = if let Some(c) = row.get("latest_check").filter(|v| v.is_object()) {
                (
                    c["quality_code"].as_str().unwrap_or("PARTIAL").to_string(),
                    c["failed_checks"].as_u64().unwrap_or(0) as usize,
                    c["inconclusive_checks"].as_u64().unwrap_or(0) as usize,
                    c["pass_checks"].as_u64().unwrap_or(0) as usize,
                )
            } else {
                ("UNCHECKED".to_string(), 0, 0, 0)
            };
            match q_code.as_str() {
                "FAIL" => fail_count += 1,
                "INCONCLUSIVE" | "PARTIAL" => inconclusive_count += 1,
                "UNCHECKED" => unchecked_count += 1,
                _ => {}
            }
            if q_code != "UNCHECKED" && !is_latest_accepted {
                pending_accept_count += 1;
            }
            let (badge, detail, next_label) = quality_copy(&q_code, fail_c, inc_c, pass_c, 0, 0);
            let sev_rank: u8 = match q_code.as_str() {
                "FAIL" => 0,
                "INCONCLUSIVE" | "PARTIAL" => 1,
                "UNCHECKED" => 2,
                _ if !is_latest_accepted => 3,
                _ => 4,
            };
            if let Some(obj) = row.as_object_mut() {
                obj.insert("quality_code".into(), json!(q_code));
                obj.insert("quality_badge".into(), json!(badge));
                obj.insert("quality_detail".into(), json!(detail));
                obj.insert("next_action_label".into(), json!(next_label));
                obj.insert("is_latest_accepted".into(), json!(is_latest_accepted));
                obj.insert("severity_rank".into(), json!(sev_rank));
            }
            enriched.push(row);
        }

        enriched.sort_by(|a, b| {
            a["severity_rank"]
                .as_u64()
                .cmp(&b["severity_rank"].as_u64())
                .then_with(|| a["vendor"].as_str().cmp(&b["vendor"].as_str()))
                .then_with(|| a["library"].as_str().cmp(&b["library"].as_str()))
        });

        let triage_rows: Vec<Value> = enriched
            .iter()
            .filter(|r| r["severity_rank"].as_u64().unwrap_or(4) < 4)
            .cloned()
            .collect();

        let tab = params
            .get("tab")
            .map(|s| s.trim().to_lowercase())
            .filter(|t| matches!(t.as_str(), "triage" | "libraries" | "search"))
            .unwrap_or_else(|| "triage".to_string());
        let search_q = params.get("q").cloned().unwrap_or_default();
        let search_view = params.get("view").cloned().unwrap_or_default();
        let search_result = if tab == "search" && !search_q.trim().is_empty() {
            cross_library_search(&work, &search_q, &search_view)?
        } else {
            json!({"query": search_q, "count": 0, "items": []})
        };
        let catalog_4dim = if tab == "search" {
            build_catalog_4dim(&work)?
        } else {
            json!({"check_items": [], "rule_groups": [], "changes": [], "objects": [], "corners": []})
        };

        enrich_sidebar_quality(&mut ctx, &enriched);
        let vendors_n = ctx["summary"]["vendors"].as_u64().unwrap_or(0);
        let actionable_n = triage_rows.len();
        ctx.insert("active_tab".into(), json!(tab));
        ctx.insert("triage_count".into(), json!(actionable_n));
        ctx.insert("triage_rows".into(), Value::Array(triage_rows));
        ctx.insert("libraries".into(), Value::Array(enriched.clone()));
        ctx.insert(
            "triage".into(),
            json!({
                "fail_count": fail_count,
                "inconclusive_count": inconclusive_count,
                "unchecked_count": unchecked_count,
                "accepted_count": accepted_count,
                "pending_accept_count": pending_accept_count,
                "actionable_count": actionable_n,
                "total_libraries": enriched.len(),
                "vendor_count": vendors_n,
                "delivery_count": delivery_count,
            }),
        );
        ctx.insert("search_q".into(), json!(search_q));
        ctx.insert("search_view".into(), json!(search_view));
        ctx.insert("search_result".into(), search_result);
        ctx.insert("catalog_4dim".into(), catalog_4dim);

        templates.render(
            "path_overview.html",
            RequestContext {
                endpoint: "overview".to_string(),
                args: params,
            },
            ctx,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

/// Clean IA Single-Library Decision Page (`/path/library` -> `library.html`).
pub async fn library_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    if vendor.is_empty() || library.is_empty() {
        return Err(WorkbenchError::BadRequest(
            "vendor and library query parameters are required".to_string(),
        ));
    }
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let templates = Arc::clone(&state.templates);
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let mut ctx = build_library_context(&work, &vendor, &library, &csrf, &params)?;
        let active_ip = ctx["business_ip"].as_str().map(ToString::to_string);
        let evolution = build_evolution_matrix(&work, &vendor, &library, active_ip.as_deref())?;
        let organizer = get_organizer_state(&work, &vendor, &library)?;
        let formal_ws = build_formal_library_workspace(&work, &vendor, &library, None)?;

        let rev_names: Vec<String> = ctx
            .get("rev_meta")
            .and_then(Value::as_object)
            .map(|m| m.keys().cloned().collect())
            .unwrap_or_default();
        let active_rev = ctx["revision"].as_str().map(ToString::to_string);
        let latest_rev = rev_names.last().cloned();
        let accepted_rev = ctx
            .get("acceptance")
            .and_then(|a| a.get("accepted_revision"))
            .and_then(Value::as_str)
            .map(ToString::to_string);
        let is_current_accepted = active_rev.is_some() && active_rev == accepted_rev;

        // Build 4-slot decision verdict card + separate issues vs passed rules + findings & macros
        let mut active_checks_issues = Vec::new();
        let mut active_checks_pass = Vec::new();
        let mut active_checks_fail_cnt = 0usize;
        let mut active_checks_inc_cnt = 0usize;
        let mut flattened_findings = Vec::new();
        let mut finding_diff_types = Vec::new();
        let (verdict_code, verdict_badge, verdict_summary, coverage_text, compare_label, plain_note) =
            if let Some(acv) = ctx.get("active_check_view").filter(|v| v.is_object()) {
                let q = &acv["quality"];
                let code = q["code"].as_str().unwrap_or("PARTIAL");
                let fail_c = q["failed_checks"].as_u64().unwrap_or(0) as usize;
                let inc_c = q["inconclusive_checks"].as_u64().unwrap_or(0) as usize;
                let pass_c = q["pass_checks"].as_u64().unwrap_or(0) as usize;
                let total_f = acv["file_rows"].as_array().map(Vec::len).unwrap_or(0);
                let parsed_f = acv["parse_counts"]["PARSED"].as_u64().unwrap_or(0) as usize;
                let (badge, summary, _) =
                    quality_copy(code, fail_c, inc_c, pass_c, total_f, parsed_f);
                let base_str = acv["report"]["baseline"].as_str().unwrap_or("");
                let cmp_lbl = if base_str.is_empty() || base_str == "__none__" {
                    "仅当前版自检（无基线）".to_string()
                } else if base_str == "__prev_file__" {
                    "对比上一版交付".to_string()
                } else {
                    format!("对比 {base_str}")
                };

                if let Some(checks) = acv["checks"].as_array() {
                    let (ff, fdt) = flatten_findings_from_checks(checks);
                    flattened_findings = ff;
                    finding_diff_types = fdt;
                    for c in checks {
                        let cid = c["check_id"].as_str().unwrap_or("");
                        let res = c["result"].as_str().unwrap_or("INCONCLUSIVE");
                        let detail = c["detail"].as_str().unwrap_or("");
                        let fcnt = c["findings"].as_array().map(Vec::len).unwrap_or(0);
                        let row = json!({
                            "check_id": cid,
                            "title": rule_title_zh(cid),
                            "result": res,
                            "result_label": match res { "PASS" => "通过", "FAIL" => "阻断失败", _ => "无法判定" },
                            "coverage": c["coverage"].as_str().unwrap_or("UNKNOWN"),
                            "findings_count": fcnt,
                            "detail": detail,
                        });
                        if res == "PASS" {
                            active_checks_pass.push(row);
                        } else {
                            if res == "FAIL" {
                                active_checks_fail_cnt += 1;
                            } else {
                                active_checks_inc_cnt += 1;
                            }
                            active_checks_issues.push(row);
                        }
                    }
                }

                let note = match code {
                    "FAIL" => format!("存在 {fail_c} 项规则阻断，请先定位下方差异项或联系供应商修复，暂不建议人工采纳。"),
                    "INCONCLUSIVE" | "PARTIAL" => format!("当前有 {inc_c} 项规则无法判定（缺基线或跳过部分视图解析），请复核缺口后再决定是否签核。"),
                    _ => format!("已覆盖的 {pass_c} 项规则未发现阻断问题；请注意「检查通过」不等于已签核，需显式点击右上角人工采纳。"),
                };
                (
                    code.to_string(),
                    badge.to_string(),
                    summary,
                    format!("已解析 {parsed_f}/{total_f} 文件"),
                    cmp_lbl,
                    note,
                )
            } else {
                (
                    "UNCHECKED".to_string(),
                    "○ 尚未检查".to_string(),
                    "未检查 ≠ 通过".to_string(),
                    "尚无解析记录".to_string(),
                    "尚未执行检查".to_string(),
                    "当前版本尚未运行质量检查。".to_string(),
                )
            };

        // Sort issues FAIL -> INCONCLUSIVE, then append PASS
        active_checks_issues.sort_by_key(|r| if r["result"] == "FAIL" { 0 } else { 1 });
        let mut all_check_rows = active_checks_issues.clone();
        all_check_rows.extend(active_checks_pass.iter().cloned());

        let active_check_name = ctx
            .get("latest_check")
            .and_then(|lc| lc.get("check_name").or_else(|| lc.get("name")))
            .and_then(Value::as_str)
            .map(ToString::to_string);
        let macro_summary = active_check_name
            .as_deref()
            .map(|cn| extract_macro_summary_for_check(&work, &vendor, &library, cn))
            .unwrap_or_default();

        // Enrich artifact rows with non-jargon labels
        if let Some(arts) = ctx.get_mut("artifacts").and_then(Value::as_array_mut) {
            for a in arts {
                let f = a["failed_checks"].as_u64().unwrap_or(0) as usize;
                let inc = a["inconclusive_checks"].as_u64().unwrap_or(0) as usize;
                let qc = if f > 0 {
                    "FAIL"
                } else if inc > 0 {
                    "INCONCLUSIVE"
                } else {
                    "SCOPE_PASS"
                };
                let (badge, short, _) = quality_copy(qc, f, inc, 0, 0, 0);
                if let Some(obj) = a.as_object_mut() {
                    obj.insert("quality_code".into(), json!(qc));
                    obj.insert("quality_badge".into(), json!(badge));
                    obj.insert("detail_short".into(), json!(short));
                }
            }
        }

        let formal_reconcile_label = match formal_ws["reconcile_state"].as_str().unwrap_or("") {
            "RECORDED_ONLY" => "仅记录现状（尚未人工采纳）",
            "PENDING_VERIFICATION" => "待核对差异（已有已采纳版本）",
            _ => "暂无 Formal 快照",
        };

        let member_count = ctx["members"].as_array().map(Vec::len).unwrap_or(0);
        let delivery_count = ctx["total_delivery_count"].as_u64().unwrap_or(0);
        let latest_raw = organizer["deliveries"].as_array().and_then(|rows| rows.last());
        let folder = library_folder(&work, &vendor, &library)?;
        let active_effective = load_effective_history(&folder, &library, active_ip.as_deref())?
            .into_iter()
            .find(|(_, _, ev)| ev["revision"].as_str() == active_rev.as_deref())
            .map(|(_, _, ev)| ev);
        let (source_versions, chain_recorded) = effective_sources(active_effective.as_ref());
        let composition_brief = json!({
            "raw_version": latest_raw.and_then(|d| d["version"].as_str()),
            "raw_file_count": latest_raw.and_then(|d| d["file_count"].as_u64()),
            "effective_revision": active_rev,
            "effective_file_count": member_count,
            "base_full": active_effective.as_ref().and_then(|e| e["base_full"].as_str()),
            "source_versions": source_versions,
            "chain_recorded": chain_recorded,
        });

        ctx.insert("revision_names".into(), json!(rev_names));
        ctx.insert("revision_count".into(), json!(rev_names.len()));
        ctx.insert("delivery_count".into(), json!(delivery_count));
        ctx.insert("member_count".into(), json!(member_count));
        ctx.insert("composition_brief".into(), composition_brief);
        ctx.insert("latest_revision".into(), json!(latest_rev));
        ctx.insert("accepted_revision".into(), json!(accepted_rev));
        ctx.insert("is_current_accepted".into(), json!(is_current_accepted));
        ctx.insert("baseline_label".into(), json!(compare_label));
        ctx.insert(
            "verdict".into(),
            json!({
                "code": verdict_code,
                "badge": verdict_badge,
                "summary": verdict_summary,
                "coverage_text": coverage_text,
                "compare_label": compare_label,
                "plain_note": plain_note,
            }),
        );
        let grouped_checks = ctx
            .get("active_check_view")
            .and_then(|v| v.get("checks"))
            .and_then(Value::as_array)
            .map(|a| group_checks_by_rule(a))
            .unwrap_or_default();
        ctx.insert("all_check_rows".into(), Value::Array(all_check_rows));
        ctx.insert("grouped_checks".into(), Value::Array(grouped_checks));
        ctx.insert("active_checks_issues".into(), Value::Array(active_checks_issues));
        ctx.insert("active_checks_pass".into(), Value::Array(active_checks_pass));
        ctx.insert("active_checks_fail_cnt".into(), json!(active_checks_fail_cnt));
        ctx.insert("active_checks_inc_cnt".into(), json!(active_checks_inc_cnt));
        ctx.insert("flattened_findings".into(), Value::Array(flattened_findings));
        ctx.insert("finding_diff_types".into(), json!(finding_diff_types));
        ctx.insert("macro_summary".into(), Value::Array(macro_summary));
        ctx.insert("evolution".into(), evolution);
        ctx.insert("organizer".into(), organizer);
        ctx.insert("formal_ws".into(), formal_ws);
        ctx.insert("formal_reconcile_label".into(), json!(formal_reconcile_label));

        templates.render(
            "path_library.html",
            RequestContext {
                endpoint: "library_page".to_string(),
                args: params,
            },
            ctx,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

pub async fn check_view_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let name = params.get("name").cloned().unwrap_or_default();
    if vendor.is_empty() || library.is_empty() || name.is_empty() {
        return Err(WorkbenchError::BadRequest(
            "vendor, library, and name query parameters are required".to_string(),
        ));
    }
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let templates = Arc::clone(&state.templates);
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let mut ctx = build_check_analysis_context(&work, &vendor, &library, &name, &csrf)?;
        let q = &ctx["data"]["quality"];
        let code = q["code"].as_str().unwrap_or("PARTIAL");
        let (badge, summary, _) = quality_copy(
            code,
            q["failed_checks"].as_u64().unwrap_or(0) as usize,
            q["inconclusive_checks"].as_u64().unwrap_or(0) as usize,
            q["pass_checks"].as_u64().unwrap_or(0) as usize,
            ctx["data"]["file_rows"].as_array().map(Vec::len).unwrap_or(0),
            ctx["data"]["parse_counts"]["PARSED"].as_u64().unwrap_or(0) as usize,
        );
        let (flattened_findings, finding_diff_types) = ctx["data"]["checks"]
            .as_array()
            .map(|arr| flatten_findings_from_checks(arr))
            .unwrap_or_default();
        let grouped_checks = ctx["data"]["checks"]
            .as_array()
            .map(|arr| group_checks_by_rule(arr))
            .unwrap_or_default();
        let macro_summary = extract_macro_summary_for_check(&work, &vendor, &library, &name);
        let folder = library_folder(&work, &vendor, &library)?;
        let revision = ctx["revision"].as_str();
        let ip = ctx["business_ip"].as_str();
        let effective = load_effective_history(&folder, &library, ip)?
            .into_iter()
            .find(|(_, _, ev)| ev["revision"].as_str() == revision)
            .map(|(_, _, ev)| ev);
        let (source_versions, chain_recorded) = effective_sources(effective.as_ref());
        let source_version = if chain_recorded || source_versions.len() == 1 {
            source_versions.last().map(String::as_str)
        } else {
            None
        };
        let deliveries = load_deliveries(&folder, &vendor, &library)?;
        let raw_count = source_version.and_then(|v| deliveries.get(v)).and_then(|d| d["views"].as_object())
            .map(|views| views.values().filter_map(Value::as_array).map(Vec::len).sum::<usize>());
        ctx.insert("composition_brief".into(), json!({
            "raw_version": source_version,
            "source_versions": source_versions,
            "chain_recorded": chain_recorded,
            "raw_file_count": raw_count,
            "effective_revision": revision,
            "base_full": effective.as_ref().and_then(|ev| ev["base_full"].as_str()),
            "effective_file_count": effective.as_ref().and_then(|ev| ev["views"].as_object())
                .map(|views| views.values().filter_map(Value::as_object).flat_map(|v| v.values()).filter_map(Value::as_array).map(Vec::len).sum::<usize>()),
        }));
        ctx.insert("verdict_badge".into(), json!(badge));
        ctx.insert("verdict_summary".into(), json!(summary));
        ctx.insert("grouped_checks".into(), Value::Array(grouped_checks));
        ctx.insert("flattened_findings".into(), Value::Array(flattened_findings));
        ctx.insert("finding_diff_types".into(), json!(finding_diff_types));
        ctx.insert("macro_summary".into(), Value::Array(macro_summary));
        templates.render(
            "path_analysis.html",
            RequestContext {
                endpoint: "check_view_page".to_string(),
                args: params,
            },
            ctx,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

pub async fn facts_view_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let check = params.get("check").cloned().unwrap_or_default();
    let fact_ref = params.get("ref").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let templates = Arc::clone(&state.templates);
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let mut ctx = common_context(&work, &csrf, &vendor, &library)?;
        let fact = load_fact_detail(&work, &vendor, &library, &check, &fact_ref)?;
        ctx.insert("vendor".into(), json!(vendor));
        ctx.insert("library".into(), json!(library));
        ctx.insert("fact".into(), fact);
        templates.render(
            "facts_view.html",
            RequestContext {
                endpoint: "facts_view_page".to_string(),
                args: params,
            },
            ctx,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

pub async fn facts_compare_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let check = params.get("check").cloned().unwrap_or_default();
    let old_ref = params.get("old").cloned().unwrap_or_default();
    let new_ref = params.get("new").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let templates = Arc::clone(&state.templates);
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let mut ctx = common_context(&work, &csrf, &vendor, &library)?;
        let cmp = compare_fact_details(&work, &vendor, &library, &check, &old_ref, &new_ref)?;
        ctx.insert("vendor".into(), json!(vendor));
        ctx.insert("library".into(), json!(library));
        ctx.insert("cmp".into(), cmp);
        templates.render(
            "facts_compare.html",
            RequestContext {
                endpoint: "facts_compare_page".to_string(),
                args: params,
            },
            ctx,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

pub async fn check_export_html_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Response> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let name = params.get("name").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let (html, fname) = tokio::task::spawn_blocking(move || -> Result<(String, String)> {
        let folder = library_folder(&work, &vendor, &library)?;
        let cp = [folder.join("log").join(&name), folder.join(&name)]
            .into_iter()
            .find(|p| p.is_file())
            .ok_or_else(|| WorkbenchError::NotFound(format!("check report not found: {name}")))?;
        let raw = fs::read_to_string(&cp)?;
        let report: Value = serde_json::from_str(&raw)?;
        let accepted = acceptance_status(&work, &vendor, &library, 1, None)
            .ok()
            .and_then(|v| {
                v.get("accepted_revision")
                    .and_then(Value::as_str)
                    .map(ToString::to_string)
            });
        let vm = build_report_viewmodel(&report, accepted.as_deref());
        let html = render_offline_html(&vm)?;
        let dl = format!("{library}__{}.html", vm.revision);
        Ok((html, dl))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;

    let mut resp = Html(html).into_response();
    if let Ok(val) = HeaderValue::from_str(&format!("attachment; filename=\"{fname}\"")) {
        resp.headers_mut().insert(header::CONTENT_DISPOSITION, val);
    }
    Ok(resp)
}

pub async fn overview_export_excel(State(state): State<Arc<AppState>>) -> Result<Response> {
    let work = state.work_root.clone();
    let bytes = tokio::task::spawn_blocking(move || -> Result<Vec<u8>> {
        let rows = query_libraries(&work, None, None)?;
        let tmp = tempfile::NamedTempFile::new()?;
        write_overview_excel_atomic(&rows, tmp.path())?;
        Ok(fs::read(tmp.path())?)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;

    let mut resp = Response::new(axum::body::Body::from(bytes));
    resp.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
    );
    resp.headers_mut().insert(
        header::CONTENT_DISPOSITION,
        HeaderValue::from_static("attachment; filename=\"ai_lib_qor_workspace_overview.xlsx\""),
    );
    Ok(resp)
}

pub async fn index_browser_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    if vendor.is_empty() || library.is_empty() {
        return Err(WorkbenchError::BadRequest(
            "vendor and library query parameters are required".to_string(),
        ));
    }
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let templates = Arc::clone(&state.templates);
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let ctx = build_index_page_context(&work, &vendor, &library, &csrf, &params)?;
        templates.render(
            "path_index.html",
            RequestContext {
                endpoint: "index_page".to_string(),
                args: params,
            },
            ctx,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

pub async fn formal_portal_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let nl_ver = params.get("nl_version").filter(|s| !s.is_empty()).cloned();
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let templates = Arc::clone(&state.templates);
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let mut ctx = build_formal_portal_context(&work, &csrf, &params)?;
        let formal_assets = list_all_formal_assets(&work, nl_ver.as_deref())?;
        let mut vendors = BTreeSet::new();
        let mut nl_versions = BTreeSet::new();
        let mut views = BTreeSet::new();
        if let Some(libs) = ctx["overview"]["libraries"].as_array() {
            for r in libs {
                if let Some(v) = r["vendor"].as_str() {
                    vendors.insert(v.to_string());
                }
                if let Some(nv) = r["nl_version"].as_str() {
                    nl_versions.insert(nv.to_string());
                }
            }
        }
        for a in &formal_assets {
            if let Some(vw) = a["view"].as_str() {
                views.insert(vw.to_string());
            }
        }
        ctx.insert("formal_assets".into(), Value::Array(formal_assets));
        ctx.insert("formal_vendors".into(), json!(vendors.into_iter().collect::<Vec<_>>()));
        ctx.insert("formal_nl_versions".into(), json!(nl_versions.into_iter().collect::<Vec<_>>()));
        ctx.insert("formal_views".into(), json!(views.into_iter().collect::<Vec<_>>()));
        templates.render(
            "path_formal_portal.html",
            RequestContext {
                endpoint: "formal_portal_page".to_string(),
                args: params,
            },
            ctx,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

/// Dedicated AI Advisor Q&A & LLM Config Page (`/agent` -> `agent.html`).
pub async fn agent_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let selected_vendor = params.get("vendor").cloned().unwrap_or_default();
    let selected_library = params.get("library").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let templates = Arc::clone(&state.templates);
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let mut ctx = common_context(&work, &csrf, &selected_vendor, &selected_library)?;
        let agent = agent_config_status(&work)?;
        let tools = list_advisor_tools();
        let (_, persona_source) = load_pd_lib_agent_prompt(&work);
        let skills: Vec<SkillSummary> = discover_skills(&work)
            .iter()
            .map(SkillSummary::from)
            .collect();
        ctx.insert("agent".into(), serde_json::to_value(agent)?);
        ctx.insert("tools".into(), serde_json::to_value(tools)?);
        ctx.insert("skills".into(), serde_json::to_value(skills)?);
        ctx.insert("persona_source".into(), json!(persona_source));
        ctx.insert("selected_vendor".into(), json!(selected_vendor));
        ctx.insert("selected_library".into(), json!(selected_library));
        templates.render(
            "agent.html",
            RequestContext {
                endpoint: "agent_page".to_string(),
                args: params,
            },
            ctx,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

pub async fn formal_library_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let nl_ver = params.get("nl_version").filter(|s| !s.is_empty()).cloned();
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let templates = Arc::clone(&state.templates);
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let mut ctx = common_context(&work, &csrf, &vendor, &library)?;
        let ws = build_formal_library_workspace(&work, &vendor, &library, nl_ver.as_deref())?;
        ctx.insert("vendor".into(), json!(vendor));
        ctx.insert("library".into(), json!(library));
        ctx.insert("ws".into(), ws);
        templates.render(
            "formal_library.html",
            RequestContext {
                endpoint: "formal_library_page".to_string(),
                args: params,
            },
            ctx,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

pub async fn formal_filelist_download(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Response> {
    let nl_ver = params.get("nl_version").filter(|s| !s.is_empty()).cloned();
    let work = state.work_root.clone();
    let txt = tokio::task::spawn_blocking(move || render_formal_filelist(&work, nl_ver.as_deref()))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    let mut resp = Response::new(axum::body::Body::from(txt));
    resp.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("text/plain; charset=utf-8"),
    );
    resp.headers_mut().insert(
        header::CONTENT_DISPOSITION,
        HeaderValue::from_static("attachment; filename=\"formal_filelist.txt\""),
    );
    Ok(resp)
}

pub async fn formal_catalog_excel_download(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Response> {
    let nl_ver = params.get("nl_version").filter(|s| !s.is_empty()).cloned();
    let work = state.work_root.clone();
    let bytes = tokio::task::spawn_blocking(move || {
        render_formal_catalog_excel_bytes(&work, nl_ver.as_deref())
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    let mut resp = Response::new(axum::body::Body::from(bytes));
    resp.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
    );
    resp.headers_mut().insert(
        header::CONTENT_DISPOSITION,
        HeaderValue::from_static("attachment; filename=\"formal_catalog.xlsx\""),
    );
    Ok(resp)
}

/// Dedicated Backstage System & Sync Ops Page (`/system` -> `system_ops.html`).
pub async fn system_ops_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let templates = Arc::clone(&state.templates);
    let jobs_mgr = Arc::clone(&state.jobs);
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let mut ctx = build_overview_context(&work, &csrf, &params)?;
        let jobs = jobs_mgr.list_jobs(30).unwrap_or_default();
        let agent = agent_config_status(&work)?;
        let readiness = ctx["activity"]["readiness"].clone();
        ctx.insert("storage".into(), ctx["storage_display"].clone());
        ctx.insert("raw_roots".into(), readiness["raw_roots"].clone());
        ctx.insert("formal_root".into(), readiness["formal_root"].clone());
        ctx.insert("formal_version".into(), readiness["formal_version"].clone());
        ctx.insert("jobs".into(), serde_json::to_value(jobs)?);
        ctx.insert("agent".into(), serde_json::to_value(agent)?);
        templates.render(
            "system_ops.html",
            RequestContext {
                endpoint: "system_ops_page".to_string(),
                args: params,
            },
            ctx,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

pub async fn help_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let templates = Arc::clone(&state.templates);
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let ctx = build_help_context(&work, &csrf)?;
        templates.render(
            "path_help.html",
            RequestContext {
                endpoint: "help_page".to_string(),
                args: params,
            },
            ctx,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

// ---------------------------------------------------------------------------
// Deep JSON APIs & Legacy Compatibility Endpoints
// ---------------------------------------------------------------------------

pub async fn api_evolution(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let ip = params.get("ip").filter(|s| !s.is_empty()).cloned();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || {
        build_evolution_matrix(&work, &vendor, &library, ip.as_deref())
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

#[derive(Debug, Deserialize)]
pub struct PartitionRunBody {
    pub vendor: String,
    pub library: String,
    #[serde(default)]
    pub ip_list: Vec<String>,
}

pub async fn api_partition_run(
    State(state): State<Arc<AppState>>,
    Json(body): Json<PartitionRunBody>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let mut res = run_library_auto_partition(&work, &body.vendor, &body.library, &body.ip_list)?;
        // Also evolve every discovered Business IP track immediately so rev_0001..rev_000N exist
        let mut tracks_evolved = Map::new();
        let mut ips: Vec<String> = body.ip_list.clone();
        if let Some(tmap) = res.get("tracks").and_then(Value::as_object) {
            for k in tmap.keys() {
                if !ips.contains(k) {
                    ips.push(k.clone());
                }
            }
        }
        for ip in &ips {
            let ev = auto_evolve_effective(&work, &body.vendor, &body.library, Some(ip))
                .unwrap_or_else(|e| json!({"published": false, "error": e.to_string()}));
            tracks_evolved.insert(ip.clone(), ev);
        }
        if let Some(obj) = res.as_object_mut() {
            obj.insert("tracks_evolved".into(), Value::Object(tracks_evolved));
        }
        Ok(res)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn action_partition_form(
    State(state): State<Arc<AppState>>,
    Form(form): Form<BTreeMap<String, String>>,
) -> Result<Redirect> {
    let vendor = form.get("vendor").cloned().unwrap_or_default();
    let library = form.get("library").cloned().unwrap_or_default();
    let ip = form.get("ip").filter(|s| !s.is_empty()).cloned();
    let work = state.work_root.clone();
    let v_c = vendor.clone();
    let l_c = library.clone();
    tokio::task::spawn_blocking(move || -> Result<()> {
        let res = run_library_auto_partition(&work, &v_c, &l_c, &[])?;
        if let Some(tmap) = res.get("tracks").and_then(Value::as_object) {
            for track_ip in tmap.keys() {
                let _ = auto_evolve_effective(&work, &v_c, &l_c, Some(track_ip));
            }
        }
        let _ = refresh_index(&work, &v_c, &l_c, false);
        Ok(())
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    let ip_q = ip.map(|x| format!("&ip={x}")).unwrap_or_default();
    Ok(Redirect::to(&format!(
        "/path/library?vendor={vendor}&library={library}{ip_q}#deliveries"
    )))
}

pub async fn api_config_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let cfg = load_work_config(&work, false).unwrap_or_default();
        let global = Value::Object(cfg.clone());
        let lib_cfg = if !vendor.is_empty() && !library.is_empty() {
            cfg.get("libraries")
                .and_then(Value::as_object)
                .and_then(|libs| libs.get(&vendor))
                .and_then(Value::as_object)
                .and_then(|vmap| vmap.get(&library))
                .cloned()
                .unwrap_or_else(|| json!({}))
        } else {
            json!({})
        };
        let mut ip_list: Vec<String> = lib_cfg
            .get("ip_list")
            .and_then(Value::as_array)
            .map(|a| a.iter().filter_map(Value::as_str).map(ToString::to_string).collect())
            .unwrap_or_default();
        if ip_list.is_empty() && !vendor.is_empty() && !library.is_empty() {
            if let Ok(folder) = library_folder(&work, &vendor, &library) {
                let p = folder.join("ip_partition.json");
                if p.is_file() {
                    if let Ok(doc) = read_json_readonly(&p, None) {
                        if let Some(arr) = doc.get("ip_list").and_then(Value::as_array) {
                            ip_list = arr.iter().filter_map(Value::as_str).map(ToString::to_string).collect();
                        }
                    }
                }
            }
        }
        Ok(json!({
            "ok": true,
            "vendor": vendor,
            "library": library,
            "global": global,
            "library_config": lib_cfg,
            "ip_list": ip_list,
            "ip_type": lib_cfg.get("ip_type").cloned().unwrap_or(Value::Null),
            "skip_parse_views": lib_cfg.get("skip_parse_views").or_else(|| cfg.get("skip_parse_views")).cloned().unwrap_or(json!([])),
            "effective_exclude_patterns": lib_cfg.get("effective_exclude_patterns").or_else(|| cfg.get("effective_exclude_patterns")).cloned().unwrap_or(json!([])),
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

#[derive(Debug, Default, Deserialize)]
pub struct ConfigUpdateBody {
    pub vendor: Option<String>,
    pub library: Option<String>,
    #[serde(default)]
    pub updates: Map<String, Value>,
    #[serde(default)]
    pub ip_type: Option<String>,
    #[serde(default)]
    pub ip_list: Option<Vec<String>>,
}

pub async fn api_config_post(
    State(state): State<Arc<AppState>>,
    Json(body): Json<ConfigUpdateBody>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let cfg_path = work.join("work_config.json");
        let mut cfg = load_work_config(&work, false).unwrap_or_default();
        let mut updates = body.updates;
        if let Some(t) = body.ip_type {
            updates.insert("ip_type".into(), json!(t));
        }
        if let Some(ips) = body.ip_list {
            updates.insert("ip_list".into(), json!(ips));
        }

        let vendor = body.vendor.unwrap_or_default().trim().to_string();
        let library = body.library.unwrap_or_default().trim().to_string();
        let mut partition_result = Value::Null;

        if !vendor.is_empty() && !library.is_empty() {
            let libs = cfg
                .entry("libraries".to_string())
                .or_insert_with(|| json!({}));
            if !libs.is_object() {
                *libs = json!({});
            }
            let v_obj = libs
                .as_object_mut()
                .unwrap()
                .entry(vendor.clone())
                .or_insert_with(|| json!({}));
            if !v_obj.is_object() {
                *v_obj = json!({});
            }
            let l_obj = v_obj
                .as_object_mut()
                .unwrap()
                .entry(library.clone())
                .or_insert_with(|| json!({}));
            if !l_obj.is_object() {
                *l_obj = json!({});
            }
            let l_map = l_obj.as_object_mut().unwrap();
            for (k, v) in &updates {
                if v.is_null() {
                    l_map.remove(k);
                } else {
                    l_map.insert(k.clone(), v.clone());
                }
            }
            write_json_atomic(&cfg_path, &Value::Object(cfg.clone()), false)?;

            // If `ip_list` was updated, trigger partition & evolve IP tracks automatically
            if let Some(ips_val) = updates.get("ip_list").and_then(Value::as_array) {
                let ips: Vec<String> = ips_val
                    .iter()
                    .filter_map(Value::as_str)
                    .map(|s| s.trim().to_string())
                    .filter(|s| !s.is_empty())
                    .collect();
                if !ips.is_empty() {
                    partition_result = run_library_auto_partition(&work, &vendor, &library, &ips)
                        .unwrap_or_else(|e| json!({"error": e.to_string()}));
                    for ip in &ips {
                        let _ = auto_evolve_effective(&work, &vendor, &library, Some(ip));
                    }
                }
            }
        } else {
            for (k, v) in &updates {
                if v.is_null() {
                    cfg.remove(k);
                } else {
                    cfg.insert(k.clone(), v.clone());
                }
            }
            write_json_atomic(&cfg_path, &Value::Object(cfg.clone()), false)?;
        }

        Ok(json!({
            "ok": true,
            "vendor": vendor,
            "library": library,
            "updated_keys": updates.keys().cloned().collect::<Vec<_>>(),
            "partition": partition_result,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_corner_table_get(State(state): State<Arc<AppState>>) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let p = work.join("corner_acceptance.json");
        if !p.is_file() || qor_versions::is_symlink(&p) {
            return Ok(json!({
                "ok": true,
                "exists": false,
                "path": "corner_acceptance.json",
                "config": {},
                "groups": {},
                "ip_groups": {},
                "corners": [],
                "rows": [],
            }));
        }
        let doc = read_json_readonly(&p, None)?;
        let groups = doc.get("groups").cloned().unwrap_or_else(|| json!({}));
        let ip_groups = doc.get("ip_groups").cloned().unwrap_or_else(|| json!({}));
        let mut corners = Vec::new();
        if let Some(gmap) = groups.as_object() {
            for (gname, arr) in gmap {
                for item in arr.as_array().into_iter().flatten() {
                    let mut row = item.clone();
                    if let Some(obj) = row.as_object_mut() {
                        obj.entry("group".to_string()).or_insert_with(|| json!(gname));
                    }
                    corners.push(row);
                }
            }
        }
        Ok(json!({
            "ok": true,
            "exists": true,
            "path": "corner_acceptance.json",
            "config": *doc,
            "groups": groups,
            "ip_groups": ip_groups,
            "corners": corners,
            "rows": corners,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_corner_table_post(
    State(state): State<Arc<AppState>>,
    Json(body): Json<Value>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let payload = body.get("config").cloned().unwrap_or(body);
        if !payload.is_object() {
            return Err(WorkbenchError::BadRequest(
                "corner_acceptance payload must be a JSON object".to_string(),
            ));
        }
        if payload.get("schema_version").is_some() {
            qor_versions::validate_schema(&payload, "corner_acceptance")
                .map_err(|e| WorkbenchError::BadRequest(format!("Corner 表 Schema 校验失败: {e}")))?;
        }
        let p = work.join("corner_acceptance.json");
        if qor_versions::is_symlink(&p) {
            return Err(WorkbenchError::BadRequest(
                "corner_acceptance.json cannot be a symlink".to_string(),
            ));
        }
        write_json_atomic(&p, &payload, false)?;
        Ok(json!({
            "ok": true,
            "saved": true,
            "path": "corner_acceptance.json",
            "config": payload,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_organizer_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let include_files = params
        .get("include_files")
        .map(|s| s == "1" || s.eq_ignore_ascii_case("true"))
        .unwrap_or(false);
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        if include_files {
            Ok(build_v2_organizer_state(&work, &vendor, &library, true))
        } else {
            let mut v = get_organizer_state(&work, &vendor, &library)?;
            let v2 = build_v2_organizer_state(&work, &vendor, &library, false);
            if let (Some(dst), Some(src)) = (v.as_object_mut(), v2.as_object()) {
                for (k, val) in src {
                    dst.entry(k.clone()).or_insert_with(|| val.clone());
                }
            }
            Ok(v)
        }
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_organizer_apply(
    State(state): State<Arc<AppState>>,
    Json(req): Json<OrganizerApplyRequest>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || apply_organizer_changes(&work, &req))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_facts_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let check = params.get("check").cloned().unwrap_or_default();
    let fact_ref = params.get("ref").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || {
        load_fact_detail(&work, &vendor, &library, &check, &fact_ref)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_formal_library_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let nl_ver = params.get("nl_version").filter(|s| !s.is_empty()).cloned();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || {
        build_formal_library_workspace(&work, &vendor, &library, nl_ver.as_deref())
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_search(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let q = params.get("q").cloned().unwrap_or_default();
    let view = params.get("view").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || cross_library_search(&work, &q, &view))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_catalog_4dim(State(state): State<Arc<AppState>>) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || build_catalog_4dim(&work))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_formal_assets_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let nl_ver = params.get("nl_version").filter(|s| !s.is_empty()).cloned();
    let work = state.work_root.clone();
    let items = tokio::task::spawn_blocking(move || list_all_formal_assets(&work, nl_ver.as_deref()))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(json!({ "count": items.len(), "items": items })))
}

pub async fn api_overview_compat(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let ctx = build_overview_context(&work, &csrf, &params)?;
        Ok(json!({
            "summary": ctx.get("summary").cloned().unwrap_or(Value::Null),
            "libraries": ctx.get("libraries").cloned().unwrap_or(json!([])),
            "storage_display": ctx.get("storage_display").cloned().unwrap_or(Value::Null),
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_catalog_summary_compat(State(state): State<Arc<AppState>>) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let rows = query_libraries(&work, None, None).unwrap_or_default();
        let c4 = build_catalog_4dim(&work)?;
        let by_check_id: Vec<Value> = c4["rule_groups"]
            .as_array()
            .cloned()
            .unwrap_or_default()
            .into_iter()
            .map(|g| {
                json!({
                    "check_id": g["check_id"],
                    "fail_count": g["fail_count"],
                    "inconclusive_count": g["inconclusive_count"],
                    "pass_count": g["pass_count"],
                    "total_count": g["total_count"],
                    "libraries_count": g["libraries_count"],
                })
            })
            .collect();
        let mut counts_by_view: BTreeMap<String, usize> = BTreeMap::new();
        if let Some(arr) = c4["corners"].as_array() {
            for f in arr {
                let vw = f["view"].as_str().unwrap_or("OTHER").to_string();
                *counts_by_view.entry(vw).or_insert(0) += 1;
            }
        }
        let ci_n = c4["check_items"].as_array().map(Vec::len).unwrap_or(0);
        let ch_n = c4["changes"].as_array().map(Vec::len).unwrap_or(0);
        let ob_n = c4["objects"].as_array().map(Vec::len).unwrap_or(0);
        let co_n = c4["corners"].as_array().map(Vec::len).unwrap_or(0);
        Ok(json!({
            "enabled": true,
            "backend": "rust",
            "projection_version": "2.3",
            "libraries_count": rows.len(),
            "libraries": rows,
            "totals": {
                "libraries": rows.len(),
                "check_items": ci_n,
                "changes": ch_n,
                "object_changes": ch_n,
                "objects": ob_n,
                "corners": co_n,
                "view_files": co_n,
            },
            "by_check_id": by_check_id,
            "counts_by_view": counts_by_view,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

fn parse_page_bounds(params: &BTreeMap<String, String>) -> (usize, usize) {
    let limit = params
        .get("limit")
        .and_then(|s| s.parse::<usize>().ok())
        .unwrap_or(50)
        .clamp(1, 500);
    let offset = params
        .get("offset")
        .and_then(|s| s.parse::<usize>().ok())
        .unwrap_or(0);
    (limit, offset)
}

pub async fn api_catalog_check_items_compat(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let c4 = build_catalog_4dim(&work)?;
        let q = params.get("q").map(|s| s.trim().to_lowercase()).unwrap_or_default();
        let vendor = params.get("vendor").map(|s| s.trim().to_string()).unwrap_or_default();
        let result = params.get("result").map(|s| s.trim().to_uppercase()).unwrap_or_default();
        let check_id = params.get("check_id").map(|s| s.trim().to_string()).unwrap_or_default();
        let (limit, offset) = parse_page_bounds(&params);

        let all = c4["check_items"].as_array().cloned().unwrap_or_default();
        let filtered: Vec<Value> = all
            .into_iter()
            .filter(|c| {
                if !vendor.is_empty() && c["vendor"].as_str() != Some(vendor.as_str()) {
                    return false;
                }
                if !result.is_empty() && c["result"].as_str() != Some(result.as_str()) {
                    return false;
                }
                if !check_id.is_empty() && c["check_id"].as_str() != Some(check_id.as_str()) {
                    return false;
                }
                if !q.is_empty() {
                    let hay = format!(
                        "{} {} {} {}",
                        c["vendor"].as_str().unwrap_or(""),
                        c["library"].as_str().unwrap_or(""),
                        c["check_id"].as_str().unwrap_or(""),
                        c["detail"].as_str().unwrap_or("")
                    )
                    .to_lowercase();
                    if !hay.contains(&q) {
                        return false;
                    }
                }
                true
            })
            .collect();
        let total = filtered.len();
        let rule_groups = group_checks_by_rule(&filtered);
        let page: Vec<Value> = filtered.into_iter().skip(offset).take(limit).collect();
        Ok(json!({
            "backend": "rust",
            "total": total,
            "limit": limit,
            "offset": offset,
            "items": page,
            "rule_groups": rule_groups,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_catalog_changes_compat(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let c4 = build_catalog_4dim(&work)?;
        let q = params.get("q").map(|s| s.trim().to_lowercase()).unwrap_or_default();
        let vendor = params.get("vendor").map(|s| s.trim().to_string()).unwrap_or_default();
        let view = params.get("view").map(|s| s.trim().to_uppercase()).unwrap_or_default();
        let (limit, offset) = parse_page_bounds(&params);
        let filtered: Vec<Value> = c4["changes"]
            .as_array()
            .cloned()
            .unwrap_or_default()
            .into_iter()
            .filter(|c| {
                if !vendor.is_empty() && c["vendor"].as_str() != Some(vendor.as_str()) {
                    return false;
                }
                if !view.is_empty() && c["view"].as_str() != Some(view.as_str()) {
                    return false;
                }
                if !q.is_empty() && !c.to_string().to_lowercase().contains(&q) {
                    return false;
                }
                true
            })
            .collect();
        let total = filtered.len();
        let page: Vec<Value> = filtered.into_iter().skip(offset).take(limit).collect();
        Ok(json!({
            "backend": "rust",
            "total": total,
            "limit": limit,
            "offset": offset,
            "counts_by_kind": {},
            "items": page,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_catalog_objects_compat(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let c4 = build_catalog_4dim(&work)?;
        let q = params.get("q").map(|s| s.trim().to_lowercase()).unwrap_or_default();
        let vendor = params.get("vendor").map(|s| s.trim().to_string()).unwrap_or_default();
        let otype = params.get("object_type").map(|s| s.trim().to_uppercase()).unwrap_or_default();
        let view = params.get("view").map(|s| s.trim().to_uppercase()).unwrap_or_default();
        let (limit, offset) = parse_page_bounds(&params);
        let mut counts_by_type: BTreeMap<String, usize> = BTreeMap::new();
        let filtered: Vec<Value> = c4["objects"]
            .as_array()
            .cloned()
            .unwrap_or_default()
            .into_iter()
            .filter(|o| {
                if !vendor.is_empty() && o["vendor"].as_str() != Some(vendor.as_str()) {
                    return false;
                }
                if !view.is_empty() && o["view"].as_str() != Some(view.as_str()) {
                    return false;
                }
                if !q.is_empty() && !o.to_string().to_lowercase().contains(&q) {
                    return false;
                }
                let t = o["object_type"].as_str().unwrap_or("MACRO").to_string();
                *counts_by_type.entry(t.clone()).or_insert(0) += 1;
                if !otype.is_empty() && t != otype {
                    return false;
                }
                true
            })
            .collect();
        let total = filtered.len();
        let page: Vec<Value> = filtered.into_iter().skip(offset).take(limit).collect();
        Ok(json!({
            "backend": "rust",
            "total": total,
            "limit": limit,
            "offset": offset,
            "counts_by_type": counts_by_type,
            "items": page,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_catalog_corners_compat(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let c4 = build_catalog_4dim(&work)?;
        let q = params.get("q").map(|s| s.trim().to_lowercase()).unwrap_or_default();
        let vendor = params.get("vendor").map(|s| s.trim().to_string()).unwrap_or_default();
        let view = params.get("view").map(|s| s.trim().to_uppercase()).unwrap_or_default();
        let (limit, offset) = parse_page_bounds(&params);
        let tokens: Vec<&str> = q.split(['+', ' ']).filter(|s| !s.is_empty()).collect();
        let mut counts_by_view: BTreeMap<String, usize> = BTreeMap::new();
        let filtered: Vec<Value> = c4["corners"]
            .as_array()
            .cloned()
            .unwrap_or_default()
            .into_iter()
            .filter(|f| {
                if !vendor.is_empty() && f["vendor"].as_str() != Some(vendor.as_str()) {
                    return false;
                }
                let vw = f["view"].as_str().unwrap_or("OTHER").to_string();
                let hay = format!(
                    "{} {} {} {} {} {} {}",
                    f["vendor"].as_str().unwrap_or(""),
                    f["library"].as_str().unwrap_or(""),
                    f["path"].as_str().unwrap_or(""),
                    f["process"].as_str().unwrap_or(""),
                    f["voltage"].as_str().unwrap_or(""),
                    f["temperature"].as_str().unwrap_or(""),
                    f["rc"].as_str().unwrap_or("")
                )
                .to_lowercase();
                if !tokens.iter().all(|t| hay.contains(t)) {
                    return false;
                }
                *counts_by_view.entry(vw.clone()).or_insert(0) += 1;
                if !view.is_empty() && vw != view {
                    return false;
                }
                true
            })
            .collect();
        let total = filtered.len();
        let page: Vec<Value> = filtered.into_iter().skip(offset).take(limit).collect();
        Ok(json!({
            "backend": "rust",
            "total": total,
            "limit": limit,
            "offset": offset,
            "counts_by_view": counts_by_view,
            "items": page,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_check_macros_compat(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let name = params
        .get("name")
        .or_else(|| params.get("check_name"))
        .cloned()
        .unwrap_or_default();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || {
        build_v2_check_macros_api(&work, &vendor, &library, &name)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))?;
    Ok(Json(val))
}

pub async fn artifact_download(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Response> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let name = params.get("name").cloned().unwrap_or_default();
    if name.contains("..") || name.contains('/') || name.contains('\\') || name.is_empty() {
        return Err(WorkbenchError::BadRequest("invalid artifact name".into()));
    }
    let work = state.work_root.clone();
    let (bytes, fname) = tokio::task::spawn_blocking(move || -> Result<(Vec<u8>, String)> {
        let folder = library_folder(&work, &vendor, &library)?;
        let cand = [folder.join(&name), folder.join("log").join(&name)]
            .into_iter()
            .find(|p| p.is_file())
            .ok_or_else(|| WorkbenchError::NotFound(format!("artifact not found: {name}")))?;
        Ok((fs::read(&cand)?, name))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    let mut resp = Response::new(axum::body::Body::from(bytes));
    if let Ok(val) = HeaderValue::from_str(&format!("attachment; filename=\"{fname}\"")) {
        resp.headers_mut().insert(header::CONTENT_DISPOSITION, val);
    }
    Ok(resp)
}

fn discover_all_work_libraries(work: &std::path::Path) -> Vec<(String, String, std::path::PathBuf)> {
    let mut out = Vec::new();
    let root = work.join("libraries");
    if !root.is_dir() {
        return out;
    }
    let mut vendors: Vec<_> = fs::read_dir(&root).ok().into_iter().flatten().flatten().collect();
    vendors.sort_by_key(|e| e.file_name());
    for ve in vendors {
        let vp = ve.path();
        if !vp.is_dir() || qor_versions::is_symlink(&vp) {
            continue;
        }
        let vname = ve.file_name().to_string_lossy().to_string();
        let mut libs: Vec<_> = fs::read_dir(&vp).ok().into_iter().flatten().flatten().collect();
        libs.sort_by_key(|e| e.file_name());
        for le in libs {
            let lp = le.path();
            if !lp.is_dir() || qor_versions::is_symlink(&lp) {
                continue;
            }
            out.push((vname.clone(), le.file_name().to_string_lossy().to_string(), lp));
        }
    }
    out
}

/// Authoritative workspace or single-library refresh covering L1 (RAW/Formal scan),
/// L2 (cumulative effective evolution for whole lib + all Business IP tracks),
/// L3 (`file_index.json` + SQLite catalog). Used by both `/api/v1/jobs/refresh` & `/path/refresh`.
fn execute_refresh_pipeline(
    work: &std::path::Path,
    vendor_opt: Option<&str>,
    library_opt: Option<&str>,
    business_ip: Option<&str>,
    layer: &str,
    tok: &qor_versions::CancelToken,
    prog: Option<&crate::jobs::JobProgress>,
) -> std::result::Result<Value, String> {
    let norm_layer = layer.trim().to_ascii_lowercase();
    let do_l1 = matches!(norm_layer.as_str(), "l1" | "all" | "sync" | "scan");
    let do_l2 = matches!(norm_layer.as_str(), "l2" | "all" | "sync" | "effective");
    let do_l3 = matches!(norm_layer.as_str(), "l3" | "all" | "sync" | "index" | "");

    let mut l1_result = json!({"status": "SKIPPED"});
    if do_l1 {
        if let Some(p) = prog {
            p.update("l1", Some(10), 0, 1, "正在扫描外部来源（L1 RAW / Formal）…");
        }
        if let Ok(cfg) = load_work_config(work, false) {
            let raw_roots = raw_root_values(&cfg);
            let nl_root = cfg
                .get("formal_root")
                .or_else(|| cfg.get("nl_root"))
                .and_then(Value::as_str)
                .filter(|s| !s.trim().is_empty())
                .map(std::path::PathBuf::from);
            let nl_version = cfg
                .get("nl_version")
                .or_else(|| cfg.get("formal_version"))
                .and_then(Value::as_str)
                .map(ToString::to_string);
            if !raw_roots.is_empty() || nl_root.is_some() {
                let inv_opts = InventoryOptions {
                    raw_roots: raw_roots.clone(),
                    nl_root: nl_root.clone(),
                    output: work.to_path_buf(),
                    nl_version,
                    update_raw: !raw_roots.is_empty(),
                    update_formal: nl_root.is_some(),
                    vendor: vendor_opt.map(ToString::to_string),
                    library: library_opt.map(ToString::to_string),
                    verify_raw: true,
                    ignore_patterns: None,
                    extra_extensions: None,
                };
                match inventory_sources(&inv_opts, None, None) {
                    Ok(v) => {
                        l1_result = json!({"status": "OK", "detail": v});
                    }
                    Err(e) => {
                        l1_result = json!({"status": "FAILED", "error": e.to_string()});
                    }
                }
            } else {
                l1_result = json!({"status": "NO_SOURCES_CONFIGURED"});
            }
        }
    }

    let targets: Vec<(String, String, std::path::PathBuf)> =
        if let (Some(v), Some(l)) = (vendor_opt, library_opt) {
            let folder = library_folder(work, v, l).map_err(|e| e.to_string())?;
            vec![(v.to_string(), l.to_string(), folder)]
        } else {
            discover_all_work_libraries(work)
        };

    let total = targets.len().max(1);
    let mut libraries_processed = 0usize;
    let mut libraries_failed: Vec<Value> = Vec::new();
    let mut effective_failures: Vec<Value> = Vec::new();
    let mut per_lib_results: Vec<Value> = Vec::new();

    for (idx, (v, l, folder)) in targets.iter().enumerate() {
        if tok.is_cancelled() {
            return Err("已安全终止刷新任务".to_string());
        }
        let pct = (15 + ((idx * 75) / total)).min(92) as u8;
        if let Some(p) = prog {
            p.update(
                if do_l2 { "l2" } else { "l3" },
                Some(pct),
                idx,
                total,
                format!("正在处理 {v}/{l}（{}/{total}）…", idx + 1),
            );
        }

        let mut l2_out = Value::Null;
        let mut ip_tracks_updated = 0usize;
        if do_l2 {
            match auto_evolve_effective(work, v, l, business_ip) {
                Ok(ev) => l2_out = ev,
                Err(e) => {
                    let msg = e.to_string();
                    effective_failures.push(json!({"layer": "L2", "vendor": v, "library": l, "reason": msg}));
                }
            }
            // Also evolve every configured Business IP track when refreshing whole library/workspace
            if business_ip.is_none() {
                let ip_p = folder.join("ip_partition.json");
                if ip_p.is_file() {
                    if let Ok(doc) = read_json_readonly(&ip_p, None) {
                        if let Some(tmap) = doc.get("tracks").and_then(Value::as_object) {
                            for track_ip in tmap.keys() {
                                if auto_evolve_effective(work, v, l, Some(track_ip)).is_ok() {
                                    ip_tracks_updated += 1;
                                }
                            }
                        }
                    }
                }
            }
        }

        let mut l3_out = Value::Null;
        if do_l3 {
            match refresh_index(work, v, l, false) {
                Ok(ix) => l3_out = ix,
                Err(e) => {
                    libraries_failed.push(json!({"layer": "L3", "vendor": v, "library": l, "reason": e.to_string()}));
                }
            }
        }

        libraries_processed += 1;
        per_lib_results.push(json!({
            "vendor": v,
            "library": l,
            "l2": l2_out,
            "ip_tracks_updated": ip_tracks_updated,
            "l3": l3_out,
        }));
    }

    let mut catalog_rebuilt = false;
    if do_l3 {
        if let Some(p) = prog {
            p.update("catalog", Some(95), total, total, "正在更新跨库检索目录（Catalog）…");
        }
        catalog_rebuilt = rebuild_catalog(work).is_ok();
    }

    Ok(json!({
        "ok": libraries_failed.is_empty(),
        "layer": norm_layer.to_uppercase(),
        "l1": l1_result,
        "l2": {"status": if do_l2 { "OK" } else { "SKIPPED" }},
        "l3": {"status": if do_l3 { "OK" } else { "SKIPPED" }},
        "libraries_processed": libraries_processed,
        "libraries_failed": libraries_failed,
        "effective_failures": effective_failures,
        "catalog_rebuilt": catalog_rebuilt,
        "results": per_lib_results,
    }))
}

pub async fn action_refresh_form(
    State(state): State<Arc<AppState>>,
    Form(form): Form<BTreeMap<String, String>>,
) -> Result<Redirect> {
    let vendor = form.get("vendor").cloned().unwrap_or_default();
    let library = form.get("library").cloned().unwrap_or_default();
    let layer = form
        .get("layer")
        .filter(|s| !s.trim().is_empty())
        .cloned()
        .unwrap_or_else(|| if vendor.is_empty() { "all".to_string() } else { "l3".to_string() });
    let ip = form.get("ip").filter(|s| !s.is_empty()).cloned();
    let work = state.work_root.clone();
    let v_c = vendor.clone();
    let l_c = library.clone();
    let ip_c = ip.clone();
    let scope = format!("refresh:{vendor}/{library}:{layer}");
    let label = if vendor.is_empty() {
        format!("全局工作区同步 ({layer})")
    } else {
        format!("单库数据刷新 ({layer}) · {vendor}/{library}")
    };
    let _ = state.jobs.submit_blocking_with_progress("refresh", &scope, &label, move |tok, prog| {
        let v_opt = (!v_c.is_empty()).then_some(v_c.as_str());
        let l_opt = (!l_c.is_empty()).then_some(l_c.as_str());
        execute_refresh_pipeline(&work, v_opt, l_opt, ip_c.as_deref(), &layer, &tok, Some(&prog))
    })?;
    if !vendor.is_empty() && !library.is_empty() {
        let ip_q = ip.map(|x| format!("&ip={x}")).unwrap_or_default();
        return Ok(Redirect::to(&format!(
            "/path/library?vendor={vendor}&library={library}{ip_q}"
        )));
    }
    Ok(Redirect::to("/"))
}

pub async fn api_portal_status_compat() -> Json<Value> {
    Json(json!({
        "enabled": true,
        "engine": "rust",
        "ready": true,
    }))
}

pub async fn api_pvt_inventory_compat(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let ip = params
        .get("ip")
        .or_else(|| params.get("business_ip"))
        .filter(|s| !s.trim().is_empty())
        .cloned();
    let rev_req = params
        .get("revision")
        .filter(|s| !s.trim().is_empty())
        .cloned();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let folder = library_folder(&work, &vendor, &library)?;
        let history = load_effective_history(&folder, &library, ip.as_deref()).unwrap_or_default();
        let target_ev = match rev_req.as_deref() {
            Some(r) => history
                .iter()
                .find(|(_, _, ev)| ev.get("revision").and_then(Value::as_str) == Some(r))
                .map(|(_, _, ev)| ev),
            None => history.last().map(|(_, _, ev)| ev),
        };
        let mut files = Vec::new();
        if let Some(ev) = target_ev {
            if let Some(views) = ev.get("views").and_then(Value::as_object) {
                for (view, vmap) in views {
                    if let Some(obj) = vmap.as_object() {
                        for (ver, arr) in obj {
                            if let Some(list) = arr.as_array() {
                                for p in list.iter().filter_map(Value::as_str) {
                                    files.push((view.clone(), p.to_string(), ver.clone()));
                                }
                            }
                        }
                    }
                }
            }
        }
        let mut out = build_pvt_inventory_value(&files);
        if let Some(obj) = out.as_object_mut() {
            obj.insert("business_ip".into(), json!(ip));
            obj.insert(
                "revision".into(),
                target_ev
                    .and_then(|e| e.get("revision"))
                    .cloned()
                    .unwrap_or(Value::Null),
            );
        }
        Ok(out)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_script_files_compat(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let ip = params
        .get("ip")
        .or_else(|| params.get("business_ip"))
        .filter(|s| !s.trim().is_empty())
        .cloned();
    let rev_req = params
        .get("revision")
        .filter(|s| !s.trim().is_empty())
        .cloned();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let folder = library_folder(&work, &vendor, &library)?;
        let deliveries = load_deliveries(&folder, &vendor, &library).unwrap_or_default();
        let history = load_effective_history(&folder, &library, ip.as_deref()).unwrap_or_default();
        let target_ev = match rev_req.as_deref() {
            Some(r) => history
                .iter()
                .find(|(_, _, ev)| ev.get("revision").and_then(Value::as_str) == Some(r))
                .map(|(_, _, ev)| ev),
            None => history.last().map(|(_, _, ev)| ev),
        };
        let mut items = Vec::new();
        if let Some(ev) = target_ev {
            if let Some(views) = ev.get("views").and_then(Value::as_object) {
                for (view, vmap) in views {
                    if let Some(obj) = vmap.as_object() {
                        for (ver, arr) in obj {
                            let d_root = deliveries
                                .get(ver)
                                .and_then(|d| d.get("root"))
                                .and_then(Value::as_str)
                                .unwrap_or("");
                            if let Some(list) = arr.as_array() {
                                for rel in list.iter().filter_map(Value::as_str) {
                                    items.push(json!({
                                        "view": view,
                                        "version": ver,
                                        "relative_path": rel,
                                        "absolute_path": format!("{d_root}/{rel}"),
                                    }));
                                }
                            }
                        }
                    }
                }
            }
        }
        Ok(json!({
            "count": items.len(),
            "business_ip": ip,
            "revision": target_ev.and_then(|e| e.get("revision")).cloned().unwrap_or(Value::Null),
            "files": items,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_script_export_compat(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Response> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let ip = params
        .get("ip")
        .or_else(|| params.get("business_ip"))
        .filter(|s| !s.trim().is_empty())
        .cloned();
    let template = params
        .get("template")
        .cloned()
        .unwrap_or_else(|| "pt_check".to_string());
    let revision = params.get("revision").filter(|s| !s.is_empty()).cloned();
    let output_dir = params
        .get("output_dir")
        .filter(|s| !s.is_empty())
        .cloned()
        .unwrap_or_else(|| "./qor_eda_out".to_string());
    let work = state.work_root.clone();
    let script = tokio::task::spawn_blocking(move || {
        render_eda_script(
            &work,
            &vendor,
            &library,
            revision.as_deref(),
            &template,
            &output_dir,
            ip.as_deref(),
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;

    let mut resp = Response::new(axum::body::Body::from(script));
    resp.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("text/plain; charset=utf-8"),
    );
    Ok(resp)
}

#[derive(Debug, Default, Deserialize)]
pub struct JobCheckCompatBody {
    #[serde(default)]
    pub vendor: String,
    #[serde(default)]
    pub library: String,
    #[serde(default, alias = "ip")]
    pub business_ip: Option<String>,
    #[serde(default)]
    pub revision: Option<String>,
    #[serde(default)]
    pub baseline: Option<String>,
    #[serde(default)]
    pub kind: Option<String>,
    #[serde(default)]
    pub rerun: Option<String>,
    #[serde(default)]
    pub snapshot_id: Option<String>,
}

fn pct_decode(s: &str) -> String {
    let bytes = s.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        match bytes[i] {
            b'+' => {
                out.push(b' ');
                i += 1;
            }
            b'%' if i + 2 < bytes.len() => {
                if let Ok(hex) = std::str::from_utf8(&bytes[i + 1..i + 3])
                    && let Ok(v) = u8::from_str_radix(hex, 16)
                {
                    out.push(v);
                    i += 3;
                    continue;
                }
                out.push(bytes[i]);
                i += 1;
            }
            b => {
                out.push(b);
                i += 1;
            }
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn parse_form_urlencoded(raw: &[u8]) -> Vec<(String, String)> {
    let text = String::from_utf8_lossy(raw);
    text.split('&')
        .filter(|pair| !pair.is_empty())
        .map(|pair| match pair.split_once('=') {
            Some((k, v)) => (pct_decode(k), pct_decode(v)),
            None => (pct_decode(pair), String::new()),
        })
        .collect()
}

pub async fn api_job_check_compat(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    raw: Bytes,
) -> Result<Json<Value>> {
    let ct_raw = headers
        .get(header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    let ct = ct_raw.to_lowercase();
    let body: JobCheckCompatBody = if ct.contains("application/x-www-form-urlencoded")
        || ct.contains("multipart/form-data")
    {
        let pairs = if ct.contains("multipart/form-data") {
            crate::security::parse_multipart_form_fields(ct_raw, &raw)
        } else {
            parse_form_urlencoded(&raw)
        };
        let mut parsed = JobCheckCompatBody::default();
        for (k, v) in pairs {
            let val = v.trim().to_string();
            match k.as_str() {
                "vendor" => parsed.vendor = val,
                "library" => parsed.library = val,
                "ip" | "business_ip" => {
                    if !val.is_empty() {
                        parsed.business_ip = Some(val);
                    }
                }
                "revision" => {
                    if !val.is_empty() {
                        parsed.revision = Some(val);
                    }
                }
                "baseline" => {
                    if !val.is_empty() {
                        parsed.baseline = Some(val);
                    }
                }
                "kind" => {
                    if !val.is_empty() {
                        parsed.kind = Some(val);
                    }
                }
                "rerun" => {
                    if !val.is_empty() {
                        parsed.rerun = Some(val);
                    }
                }
                "snapshot_id" | "nl_version" => {
                    if !val.is_empty() {
                        parsed.snapshot_id = Some(val);
                    }
                }
                _ => {}
            }
        }
        parsed
    } else if raw.is_empty() {
        JobCheckCompatBody::default()
    } else {
        serde_json::from_slice(&raw)
            .map_err(|e| WorkbenchError::BadRequest(format!("invalid check request body: {e}")))?
    };

    let vendor = body.vendor.trim().to_string();
    let library = body.library.trim().to_string();
    let business_ip = body
        .business_ip
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    let revision = body
        .revision
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    let baseline = body
        .baseline
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    let kind = body.kind.unwrap_or_default().trim().to_lowercase();
    let rerun = body
        .rerun
        .as_deref()
        .map(|s| matches!(s, "1" | "true" | "yes"))
        .unwrap_or(false);
    let snapshot_id = body.snapshot_id.filter(|s| !s.trim().is_empty());

    let work = state.work_root.clone();
    let scope = if vendor.is_empty() {
        format!("check:{kind}")
    } else if let Some(ref ip) = business_ip {
        format!("check:{vendor}/{library}::{ip}")
    } else {
        format!("check:{vendor}/{library}")
    };
    let job_kind = match kind.as_str() {
        "pending" => "check_pending",
        "all" => "check_all",
        "formal" => "check_formal",
        _ => "run_check",
    };
    let label = match (&business_ip, kind.as_str()) {
        (_, "formal") => format!("Formal (NL) 正式库检查 · {vendor}/{library}"),
        (Some(ip), "all") => format!("批量全版检查 · {vendor}/{library} / {ip}"),
        (None, "all") => format!("批量全版检查 · {vendor}/{library}"),
        (_, "pending") => format!("批量待检检查 · {vendor}/{library}"),
        (Some(ip), _) => format!("质量检查 · {vendor}/{library} / {ip}"),
        (None, _) => format!("质量检查 · {vendor}/{library}"),
    };

    let rec = state.jobs.submit_blocking_with_progress(job_kind, &scope, &label, move |tok, prog| {
        if kind == "formal" {
            prog.update("check", Some(25), 0, 1, "正在执行 Formal (NL) 正式库快照检查…");
            let res = qor_application::run_formal_check(&qor_application::FormalCheckOptions {
                work: work.clone(),
                vendor: vendor.clone(),
                library: library.clone(),
                nl_version: snapshot_id.clone().unwrap_or_else(|| "NL".to_string()),
                snapshot_id: snapshot_id.clone(),
                plugins: Vec::new(),
                max_workers: qor_application::default_compute_workers(),
                allow_pg: true,
            })
            .map_err(|e| e.to_string())?;
            prog.update("render", Some(95), 1, 1, "Formal 正式库检查完成，正在整理结果…");
            let mut out = res;
            if let Some(obj) = out.as_object_mut() {
                obj.insert(
                    "report_url".into(),
                    json!(format!("/path/library?vendor={vendor}&library={library}#checks")),
                );
            }
            return Ok(out);
        }

        if kind == "all" && !vendor.is_empty() && !library.is_empty() {
            let folder = library_folder(&work, &vendor, &library).map_err(|e| e.to_string())?;
            let hist = load_effective_history(&folder, &library, business_ip.as_deref())
                .map_err(|e| e.to_string())?;
            let total = hist.len().max(1);
            let mut results = Vec::new();
            let mut prev_r: Option<String> = None;
            for (idx, (_, _, ev)) in hist.iter().enumerate() {
                if tok.is_cancelled() {
                    return Err("已取消批量检查".to_string());
                }
                let r = ev
                    .get("revision")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                let pct = ((idx * 90) / total).min(95) as u8;
                prog.update(
                    "check",
                    Some(pct),
                    idx,
                    total,
                    format!("正在检查 {r}（{}/{total}）…", idx + 1),
                );
                // If not rerun, skip revisions that already have a check report
                if !rerun {
                    let already = fs::read_dir(folder.join("log"))
                        .ok()
                        .into_iter()
                        .flatten()
                        .flatten()
                        .any(|e| {
                            let n = e.file_name().to_string_lossy().to_string();
                            n.starts_with("check_") && n.ends_with(".json") && n.contains(&r)
                        });
                    if already {
                        prev_r = Some(r);
                        continue;
                    }
                }
                let res = run_effective_check(&CheckRunOptions {
                    work: work.clone(),
                    vendor: vendor.clone(),
                    library: library.clone(),
                    revision: Some(r.clone()),
                    baseline: prev_r.clone(),
                    business_ip: business_ip.clone(),
                    plugins: Vec::new(),
                    external_plugins: Vec::new(),
                    max_workers: qor_application::default_compute_workers(),
                    allow_pg: true,
                })
                .map_err(|e| e.to_string())?;
                results.push(res);
                prev_r = Some(r);
            }
            let ip_q = business_ip
                .as_ref()
                .map(|x| format!("&ip={x}"))
                .unwrap_or_default();
            return Ok(json!({
                "ok": true,
                "checked": results.len(),
                "total": hist.len(),
                "report_url": format!("/path/library?vendor={vendor}&library={library}{ip_q}#checks"),
                "results": results,
            }));
        }

        if kind == "pending" {
            // Support BOTH single-library multi-IP pending check AND global workspace cross-library pending check
            let mut targets: Vec<(String, String, Option<String>)> = Vec::new();
            if !vendor.is_empty() && !library.is_empty() {
                let folder = library_folder(&work, &vendor, &library).map_err(|e| e.to_string())?;
                let p = folder.join("ip_partition.json");
                let mut found_ips = false;
                if p.is_file() {
                    if let Ok(doc) = read_json_readonly(&p, None) {
                        if let Some(tmap) = doc.get("tracks").and_then(Value::as_object) {
                            for k in tmap.keys() {
                                targets.push((vendor.clone(), library.clone(), Some(k.clone())));
                                found_ips = true;
                            }
                        }
                    }
                }
                if !found_ips {
                    targets.push((vendor.clone(), library.clone(), business_ip.clone()));
                }
            } else {
                for (v, l, folder) in discover_all_work_libraries(&work) {
                    let p = folder.join("ip_partition.json");
                    let mut found_ips = false;
                    if p.is_file() {
                        if let Ok(doc) = read_json_readonly(&p, None) {
                            if let Some(tmap) = doc.get("tracks").and_then(Value::as_object) {
                                for k in tmap.keys() {
                                    if !load_effective_history(&folder, &l, Some(k))
                                        .unwrap_or_default()
                                        .is_empty()
                                    {
                                        targets.push((v.clone(), l.clone(), Some(k.clone())));
                                        found_ips = true;
                                    }
                                }
                            }
                        }
                    }
                    if !found_ips
                        && !load_effective_history(&folder, &l, None)
                            .unwrap_or_default()
                            .is_empty()
                    {
                        targets.push((v, l, None));
                    }
                }
            }

            let total = targets.len().max(1);
            let mut results = Vec::new();
            let mut skipped = 0usize;
            let mut libraries_failed: Vec<Value> = Vec::new();
            for (idx, (tv, tl, track_ip)) in targets.iter().enumerate() {
                if tok.is_cancelled() {
                    return Err("已取消批量检查".to_string());
                }
                let pct = ((idx * 90) / total).min(95) as u8;
                let tlabel = match track_ip {
                    Some(ip_s) => format!("{tv}/{tl} ({ip_s})"),
                    None => format!("{tv}/{tl}"),
                };
                // Skip if latest revision already checked (unless rerun=true)
                if !rerun
                    && let Ok(folder) = library_folder(&work, tv, tl)
                    && let Ok(hist) = load_effective_history(&folder, tl, track_ip.as_deref())
                    && let Some((_, _, last_ev)) = hist.last()
                    && let Some(last_rev) = last_ev.get("revision").and_then(Value::as_str)
                {
                    let already = fs::read_dir(folder.join("log"))
                        .ok()
                        .into_iter()
                        .flatten()
                        .flatten()
                        .any(|e| {
                            let p = e.path();
                            let n = e.file_name().to_string_lossy().to_string();
                            if !(n.starts_with("check_") && n.ends_with(".json")) {
                                return false;
                            }
                            read_json_readonly(&p, None)
                                .ok()
                                .map(|d| {
                                    d.get("revision").and_then(Value::as_str) == Some(last_rev)
                                        && d.get("business_ip")
                                            .and_then(Value::as_str)
                                            .map(str::trim)
                                            .filter(|s| !s.is_empty())
                                            == track_ip.as_deref()
                                })
                                .unwrap_or(false)
                        });
                    if already {
                        skipped += 1;
                        prog.push_event(format!("跳过已检查：{tlabel} ({last_rev})"));
                        continue;
                    }
                }
                prog.update(
                    "check",
                    Some(pct),
                    idx,
                    total,
                    format!("正在批量检查 {tlabel}（{}/{total}）…", idx + 1),
                );
                match run_effective_check(&CheckRunOptions {
                    work: work.clone(),
                    vendor: tv.clone(),
                    library: tl.clone(),
                    revision: None,
                    baseline: baseline.clone(),
                    business_ip: track_ip.clone(),
                    plugins: Vec::new(),
                    external_plugins: Vec::new(),
                    max_workers: qor_application::default_compute_workers(),
                    allow_pg: true,
                }) {
                    Ok(r) => results.push(r),
                    Err(e) => libraries_failed.push(json!({
                        "vendor": tv,
                        "library": tl,
                        "business_ip": track_ip,
                        "reason": e.to_string(),
                    })),
                }
            }
            let report_url = if !vendor.is_empty() && !library.is_empty() {
                format!("/path/library?vendor={vendor}&library={library}#checks")
            } else {
                "/".to_string()
            };
            return Ok(json!({
                "ok": libraries_failed.is_empty(),
                "checked": results.len(),
                "skipped": skipped,
                "total_targets": targets.len(),
                "libraries_failed": libraries_failed,
                "report_url": report_url,
                "results": results,
            }));
        }

        // Single revision check
        let rev_disp = revision.as_deref().unwrap_or("最新有效版");
        prog.update("parse", Some(20), 0, 1, format!("正在加载与解析 {vendor}/{library} ({rev_disp}) 文件…"));
        let mut res = run_effective_check(&CheckRunOptions {
            work: work.clone(),
            vendor: vendor.clone(),
            library: library.clone(),
            revision: revision.clone(),
            baseline: baseline.clone(),
            business_ip: business_ip.clone(),
            plugins: Vec::new(),
            external_plugins: Vec::new(),
            max_workers: qor_application::default_compute_workers(),
            allow_pg: true,
        })
        .map_err(|e| e.to_string())?;
        prog.update("render", Some(92), 1, 1, "规则核验完成，正在生成报告入口…");
        let report_file = res
            .get("report_path")
            .or_else(|| res.get("report_file"))
            .or_else(|| res.get("file"))
            .and_then(Value::as_str)
            .map(|p| std::path::Path::new(p).file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_else(|| p.to_string()));
        let ip_q = business_ip
            .as_ref()
            .map(|x| format!("&ip={x}"))
            .unwrap_or_default();
        let report_url = if let Some(ref rf) = report_file {
            format!("/path/check/view?vendor={vendor}&library={library}&name={rf}")
        } else {
            format!("/path/library?vendor={vendor}&library={library}{ip_q}#checks")
        };
        if let Some(obj) = res.as_object_mut() {
            obj.insert("report_url".into(), json!(report_url));
        }
        Ok(res)
    })?;
    Ok(Json(serde_json::to_value(rec)?))
}

#[derive(Debug, Default, Deserialize)]
pub struct JobRefreshCompatBody {
    pub vendor: Option<String>,
    pub library: Option<String>,
    pub layer: Option<String>,
}

pub async fn api_job_refresh_compat(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    raw: Bytes,
) -> Result<Json<Value>> {
    let ct_raw = headers
        .get(header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    let ct = ct_raw.to_lowercase();
    let body: JobRefreshCompatBody = if ct.contains("application/x-www-form-urlencoded")
        || ct.contains("multipart/form-data")
    {
        let pairs = if ct.contains("multipart/form-data") {
            crate::security::parse_multipart_form_fields(ct_raw, &raw)
        } else {
            parse_form_urlencoded(&raw)
        };
        let mut parsed = JobRefreshCompatBody::default();
        for (k, v) in pairs {
            let val = v.trim().to_string();
            if val.is_empty() {
                continue;
            }
            match k.as_str() {
                "vendor" => parsed.vendor = Some(val),
                "library" => parsed.library = Some(val),
                "layer" => parsed.layer = Some(val),
                _ => {}
            }
        }
        parsed
    } else if raw.is_empty() {
        JobRefreshCompatBody::default()
    } else {
        serde_json::from_slice(&raw)
            .map_err(|e| WorkbenchError::BadRequest(format!("invalid refresh request body: {e}")))?
    };
    let work = state.work_root.clone();
    let vendor = body.vendor.unwrap_or_default();
    let library = body.library.unwrap_or_default();
    let layer = body
        .layer
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| if vendor.is_empty() { "all".to_string() } else { "l3".to_string() });
    let scope = format!("refresh:{vendor}/{library}:{layer}");
    let label = if vendor.is_empty() {
        format!("全局工作区同步 ({layer})")
    } else {
        format!("数据刷新 ({layer}) · {vendor}/{library}")
    };
    let rec = state
        .jobs
        .submit_blocking_with_progress("refresh", &scope, &label, move |tok, prog| {
            let v_opt = (!vendor.is_empty()).then_some(vendor.as_str());
            let l_opt = (!library.is_empty()).then_some(library.as_str());
            execute_refresh_pipeline(&work, v_opt, l_opt, None, &layer, &tok, Some(&prog))
        })?;
    Ok(Json(serde_json::to_value(rec)?))
}

pub async fn action_check_form(
    State(state): State<Arc<AppState>>,
    Form(form): Form<BTreeMap<String, String>>,
) -> Result<Redirect> {
    let vendor = form.get("vendor").cloned().unwrap_or_default();
    let library = form.get("library").cloned().unwrap_or_default();
    let business_ip = form.get("ip").filter(|s| !s.is_empty()).cloned();
    let revision = form.get("revision").filter(|s| !s.is_empty()).cloned();
    let baseline = form
        .get("baseline")
        .filter(|s| !s.is_empty())
        .cloned();
    let work = state.work_root.clone();
    let v_clone = vendor.clone();
    let l_clone = library.clone();
    let ip_clone = business_ip.clone();
    let scope = format!("check:{vendor}/{library}");
    let _ = state.jobs.submit_blocking("run_check", &scope, move |_| {
        run_effective_check(&CheckRunOptions {
            work,
            vendor: v_clone,
            library: l_clone,
            revision,
            baseline,
            business_ip: ip_clone,
            plugins: Vec::new(),
            external_plugins: Vec::new(),
            max_workers: qor_application::default_compute_workers(),
            allow_pg: true,
        })
        .map_err(|e| e.to_string())
    })?;
    let ip_q = business_ip.map(|x| format!("&ip={x}")).unwrap_or_default();
    Ok(Redirect::to(&format!(
        "/path/library?vendor={vendor}&library={library}{ip_q}"
    )))
}

pub async fn action_acceptance_form(
    State(state): State<Arc<AppState>>,
    Form(form): Form<BTreeMap<String, String>>,
) -> Result<Redirect> {
    let vendor = form.get("vendor").cloned().unwrap_or_default();
    let library = form.get("library").cloned().unwrap_or_default();
    let business_ip = form.get("ip").filter(|s| !s.is_empty()).cloned();
    let revision = form.get("revision").cloned().unwrap_or_default();
    let action = form
        .get("action")
        .map(|s| s.trim().to_ascii_lowercase())
        .unwrap_or_else(|| "accept".to_string());
    let reason = form
        .get("reason")
        .cloned()
        .unwrap_or_else(|| {
            if action == "rollback" {
                "web rollback".to_string()
            } else {
                "web acceptance".to_string()
            }
        });
    let work = state.work_root.clone();
    let v_c = vendor.clone();
    let l_c = library.clone();
    let ip_c = business_ip.clone();
    tokio::task::spawn_blocking(move || {
        if action == "rollback" {
            rollback_acceptance(&work, &v_c, &l_c, &revision, "web", &reason, ip_c.as_deref())
        } else {
            accept_revision(&work, &v_c, &l_c, &revision, "web", &reason, ip_c.as_deref())
        }
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    let ip_q = business_ip.map(|x| format!("&ip={x}")).unwrap_or_default();
    Ok(Redirect::to(&format!(
        "/path/library?vendor={vendor}&library={library}{ip_q}#ops"
    )))
}
