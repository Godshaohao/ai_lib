//! Complete compatibility routes for original Python Workbench pages, actions,
//! frontend JS paginated endpoints, Formal NL checks, static portal, and ops APIs.

use crate::app::AppState;
use crate::deep_views::{build_formal_library_workspace, build_library_tracks_info};
use crate::error::{Result, WorkbenchError};
use crate::ssr_views::{build_overview_context, common_context};
use crate::template_engine::RequestContext;
use crate::v2_viewmodels::{
    build_v2_formal_checks, build_v2_formal_health, build_v2_overall_view,
    build_v2_timeline_and_evolution, build_v2_view_trend_html, infer_effective_source_version,
};
use axum::Json;
use axum::extract::{Form, Path as AxumPath, Query, State};
use axum::http::{HeaderValue, header};
use axum::response::{Html, Redirect, Response};
use chrono::Utc;
use qor_application::{
    CheckRunOptions, FormalCheckOptions, acceptance_status, auto_evolve_effective, load_deliveries,
    load_effective_history, rebuild_catalog, refresh_index, run_effective_check, run_formal_check,
};
use qor_checks::parse_pvt_from_path;
use qor_sources::config_reader::load_work_config;
use qor_sources::layout::{archive_files, library_folder};
use qor_versions::{is_symlink, read_json_readonly, write_json_atomic};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;

fn discover_libraries(work: &Path) -> Vec<(String, String, PathBuf)> {
    let mut out = Vec::new();
    let root = work.join("libraries");
    if !root.is_dir() {
        return out;
    }
    let mut vendors: Vec<_> = fs::read_dir(&root)
        .ok()
        .into_iter()
        .flatten()
        .flatten()
        .collect();
    vendors.sort_by_key(|e| e.file_name());
    for ve in vendors {
        let vp = ve.path();
        if !vp.is_dir() || is_symlink(&vp) {
            continue;
        }
        let vname = ve.file_name().to_string_lossy().to_string();
        let mut libs: Vec<_> = fs::read_dir(&vp)
            .ok()
            .into_iter()
            .flatten()
            .flatten()
            .collect();
        libs.sort_by_key(|e| e.file_name());
        for le in libs {
            let lp = le.path();
            if !lp.is_dir() || is_symlink(&lp) {
                continue;
            }
            let lname = le.file_name().to_string_lossy().to_string();
            out.push((vname.clone(), lname, lp));
        }
    }
    out
}

fn dir_size_bytes(path: &Path) -> u64 {
    if !path.exists() || is_symlink(path) {
        return 0;
    }
    if path.is_file() {
        return fs::metadata(path).map(|m| m.len()).unwrap_or(0);
    }
    let mut total = 0u64;
    if let Ok(rd) = fs::read_dir(path) {
        for entry in rd.flatten() {
            let p = entry.path();
            if is_symlink(&p) {
                continue;
            }
            if p.is_file() {
                total += fs::metadata(&p).map(|m| m.len()).unwrap_or(0);
            } else if p.is_dir() {
                total += dir_size_bytes(&p);
            }
        }
    }
    total
}

fn find_check_report_path(folder: &Path, check_name: &str) -> Option<std::path::PathBuf> {
    if check_name.contains('/') || check_name.contains('\\') || check_name.contains("..") {
        return None;
    }
    [folder.join("log").join(check_name), folder.join(check_name)]
        .into_iter()
        .find(|p| p.is_file() && !is_symlink(p))
}

// =========================================================================
// 1. Missing Page & Export Routes
// =========================================================================

pub async fn overall_view_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let ip = params.get("ip").filter(|s| !s.is_empty()).cloned();
    if vendor.is_empty() || library.is_empty() {
        return Err(WorkbenchError::BadRequest(
            "vendor and library query parameters are required".to_string(),
        ));
    }
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let templates = Arc::clone(&state.templates);
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let mut ctx = common_context(&work, &csrf, &vendor, &library)?;
        let (tl, _) = build_v2_timeline_and_evolution(&work, &vendor, &library, ip.as_deref());
        let trend = build_v2_view_trend_html(&tl);
        let data = build_v2_overall_view(&work, &vendor, &library, ip.as_deref(), &tl, &trend)
            .unwrap_or_else(|| {
                json!({
                    "overall_name": format!("overall_{library}.json"),
                    "accepted_revision": Value::Null,
                    "view_trend_html": "",
                    "totals": {"revisions": 0, "pass_count": 0, "partial_count": 0, "fail_count": 0, "failed_checks_total": 0, "content_diff_files_total": 0},
                    "versions": [],
                })
            });
        let ret = if let Some(ref ip_s) = ip {
            format!("/path/library?vendor={vendor}&library={library}&ip={ip_s}#checks")
        } else {
            format!("/path/library?vendor={vendor}&library={library}#checks")
        };
        ctx.insert("mode".into(), json!("overall"));
        ctx.insert("vendor".into(), json!(vendor));
        ctx.insert("library".into(), json!(library));
        ctx.insert("business_ip".into(), json!(ip));
        ctx.insert("report_ip".into(), json!(ip));
        ctx.insert("report_ip_type".into(), Value::Null);
        ctx.insert("report_return_url".into(), json!(ret));
        ctx.insert("data".into(), data);
        templates.render(
            "path_analysis.html",
            RequestContext {
                endpoint: "overall_view_page".to_string(),
                args: params,
            },
            ctx,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

pub async fn overall_export_html_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Response> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let ip = params.get("ip").filter(|s| !s.is_empty()).cloned();
    let work = state.work_root.clone();
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let (tl, _) = build_v2_timeline_and_evolution(&work, &vendor, &library, ip.as_deref());
        let trend = build_v2_view_trend_html(&tl);
        let data = build_v2_overall_view(&work, &vendor, &library, ip.as_deref(), &tl, &trend)
            .unwrap_or_else(|| json!({"versions": []}));
        let mut rows_html = String::new();
        if let Some(vers) = data.get("versions").and_then(Value::as_array) {
            for v in vers {
                rows_html.push_str(&format!(
                    "<tr><td>{}</td><td>{}</td><td>{}</td><td>{}/{}</td><td>{} 失败 / {} 无法判定</td></tr>",
                    v["revision"].as_str().unwrap_or(""),
                    v["source_version"].as_str().unwrap_or("—"),
                    v["quality"]["text"].as_str().unwrap_or("—"),
                    v["parsed_files"].as_u64().unwrap_or(0),
                    v["total_files"].as_u64().unwrap_or(0),
                    v["failed_checks"].as_u64().unwrap_or(0),
                    v["inconclusive_checks"].as_u64().unwrap_or(0),
                ));
            }
        }
        Ok(format!(
            "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\"><title>{vendor}/{library} 跨版本演进汇总</title><style>body{{font-family:system-ui,sans-serif;max-width:1080px;margin:24px auto;padding:0 16px;color:#0f172a}}table{{width:100%;border-collapse:collapse;margin-top:16px}}th,td{{border:1px solid #cbd5e1;padding:8px 10px;text-align:left;font-size:13px}}th{{background:#f8fafc}}</style></head><body><h1>{vendor} / {library} 跨版本演进汇总</h1>{trend}<table><thead><tr><th>有效版</th><th>来源交付</th><th>质量结论</th><th>解析覆盖</th><th>规则汇总</th></tr></thead><tbody>{rows_html}</tbody></table></body></html>"
        ))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;

    let mut resp = Response::new(axum::body::Body::from(html));
    resp.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("text/html; charset=utf-8"),
    );
    Ok(resp)
}

pub async fn formal_check_view_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let name = params.get("name").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let templates = Arc::clone(&state.templates);
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let mut ctx = common_context(&work, &csrf, &vendor, &library)?;
        let (_, active_fc) = build_v2_formal_checks(&work, &vendor, &library);
        let data = active_fc.unwrap_or_else(|| {
            json!({
                "check_name": name,
                "nl_version": "NL",
                "snapshot_id": "",
                "quality": {"cls": "partial", "text": "暂无 Formal 检查报告", "failed_checks": 0, "inconclusive_checks": 0, "pass_checks": 0},
                "parse_counts": {"PARSED": 0, "TOTAL": 0},
                "file_rows": [],
                "view_coverage": [],
                "checks": [],
                "report": {"run_at": "", "state": "NOT_CHECKED", "summary": {"failed_checks": 0, "inconclusive_checks": 0}},
            })
        });
        ctx.insert("mode".into(), json!("formal_check"));
        ctx.insert("vendor".into(), json!(vendor));
        ctx.insert("library".into(), json!(library));
        ctx.insert("business_ip".into(), Value::Null);
        ctx.insert("report_ip".into(), Value::Null);
        ctx.insert("report_ip_type".into(), Value::Null);
        ctx.insert(
            "report_return_url".into(),
            json!(format!("/path/library?vendor={vendor}&library={library}#checks")),
        );
        ctx.insert("data".into(), data);
        templates.render(
            "path_analysis.html",
            RequestContext {
                endpoint: "formal_check_view_page".to_string(),
                args: params,
            },
            ctx,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

pub async fn formal_check_export_html_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Response> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let (_, active_fc) = build_v2_formal_checks(&work, &vendor, &library);
        let mut rows = String::new();
        if let Some(fc) = &active_fc
            && let Some(cs) = fc.get("checks").and_then(Value::as_array)
        {
            for c in cs {
                rows.push_str(&format!(
                    "<tr><td>{}</td><td>{}</td><td>{}</td></tr>",
                    c["check_id"].as_str().unwrap_or(""),
                    c["result"].as_str().unwrap_or(""),
                    c["detail"].as_str().unwrap_or(""),
                ));
            }
        }
        Ok(format!(
            "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\"><title>{vendor}/{library} Formal 检查报告</title><style>body{{font-family:system-ui,sans-serif;max-width:1080px;margin:24px auto;padding:0 16px}}table{{width:100%;border-collapse:collapse}}th,td{{border:1px solid #cbd5e1;padding:8px}}</style></head><body><h1>{vendor} / {library} Formal (NL) 正式库检查报告</h1><table><thead><tr><th>规则</th><th>状态</th><th>详情</th></tr></thead><tbody>{rows}</tbody></table></body></html>"
        ))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;

    let mut resp = Response::new(axum::body::Body::from(html));
    resp.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("text/html; charset=utf-8"),
    );
    Ok(resp)
}

pub async fn facts_download_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Response> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let check = params.get("check").cloned().unwrap_or_default();
    let fact_ref = params.get("ref").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let bytes = tokio::task::spawn_blocking(move || -> Result<Vec<u8>> {
        let val = crate::deep_views::load_fact_detail(&work, &vendor, &library, &check, &fact_ref)?;
        Ok(serde_json::to_vec_pretty(&val)?)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;

    let mut resp = Response::new(axum::body::Body::from(bytes));
    resp.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("application/json; charset=utf-8"),
    );
    Ok(resp)
}

pub async fn static_portal_index(State(state): State<Arc<AppState>>) -> Result<Response> {
    serve_portal_rel(&state.work_root, "index.html")
}

pub async fn static_portal_serve(
    State(state): State<Arc<AppState>>,
    AxumPath(rel_path): AxumPath<String>,
) -> Result<Response> {
    let rel = if rel_path.trim().is_empty() {
        "index.html"
    } else {
        rel_path.trim_start_matches('/')
    };
    serve_portal_rel(&state.work_root, rel)
}

fn serve_portal_rel(work_root: &Path, rel: &str) -> Result<Response> {
    if rel.contains("..") || rel.contains('\\') {
        return Err(WorkbenchError::BadRequest("invalid portal path".to_string()));
    }
    let portal_root = work_root.join("portal");
    let target = portal_root.join(rel);
    if !target.is_file() || is_symlink(&target) {
        let html = "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\"><title>静态总览门户未生成</title><style>body{font-family:system-ui,sans-serif;max-width:720px;margin:48px auto;padding:0 16px;color:#0f172a}a{color:#0f766e}</style></head><body><h2>静态总览门户尚未导出</h2><p>请返回工作台总览点击「同步静态门户」按钮（或调用 <code>POST /api/v1/portal/sync</code>）生成离线只读门户。</p><p><a href=\"/\">← 返回工作台总览</a></p></body></html>";
        let mut resp = Response::new(axum::body::Body::from(html));
        resp.headers_mut().insert(
            header::CONTENT_TYPE,
            HeaderValue::from_static("text/html; charset=utf-8"),
        );
        return Ok(resp);
    }
    let bytes = fs::read(&target)?;
    let mime = if rel.ends_with(".html") {
        "text/html; charset=utf-8"
    } else if rel.ends_with(".json") {
        "application/json; charset=utf-8"
    } else if rel.ends_with(".css") {
        "text/css; charset=utf-8"
    } else if rel.ends_with(".js") {
        "application/javascript; charset=utf-8"
    } else {
        "application/octet-stream"
    };
    let mut resp = Response::new(axum::body::Body::from(bytes));
    resp.headers_mut()
        .insert(header::CONTENT_TYPE, HeaderValue::from_static(mime));
    Ok(resp)
}

// =========================================================================
// 2. Missing Action Routes
// =========================================================================

pub async fn action_formal_stage_check(
    State(state): State<Arc<AppState>>,
    Form(form): Form<BTreeMap<String, String>>,
) -> Result<Redirect> {
    let vendor = form.get("vendor").cloned().unwrap_or_default();
    let library = form.get("library").cloned().unwrap_or_default();
    let nl_version = form
        .get("nl_version")
        .or_else(|| form.get("snapshot_id"))
        .filter(|s| !s.is_empty())
        .cloned();
    let work = state.work_root.clone();
    let v_c = vendor.clone();
    let l_c = library.clone();
    let _ = tokio::task::spawn_blocking(move || {
        run_formal_check(&FormalCheckOptions {
            work,
            vendor: v_c,
            library: l_c,
            nl_version: nl_version.clone().unwrap_or_else(|| "NL".to_string()),
            snapshot_id: nl_version,
            plugins: Vec::new(),
            max_workers: qor_application::default_compute_workers(),
            allow_pg: true,
        })
    })
    .await;
    Ok(Redirect::to(&format!(
        "/path/library?vendor={vendor}&library={library}#checks"
    )))
}

pub async fn action_facts_run(
    State(state): State<Arc<AppState>>,
    Form(form): Form<BTreeMap<String, String>>,
) -> Result<Redirect> {
    let vendor = form.get("vendor").cloned().unwrap_or_default();
    let library = form.get("library").cloned().unwrap_or_default();
    let business_ip = form.get("ip").filter(|s| !s.is_empty()).cloned();
    let revision = form.get("revision").filter(|s| !s.is_empty()).cloned();
    let work = state.work_root.clone();
    let v_c = vendor.clone();
    let l_c = library.clone();
    let ip_c = business_ip.clone();
    let scope = format!("check:{vendor}/{library}");
    let _ = state.jobs.submit_blocking("run_check", &scope, move |_| {
        run_effective_check(&CheckRunOptions {
            work,
            vendor: v_c,
            library: l_c,
            revision,
            baseline: None,
            business_ip: ip_c,
            plugins: Vec::new(),
            external_plugins: Vec::new(),
            max_workers: qor_application::default_compute_workers(),
            allow_pg: true,
        })
        .map_err(|e| e.to_string())
    })?;
    let ip_q = business_ip.map(|x| format!("&ip={x}")).unwrap_or_default();
    Ok(Redirect::to(&format!(
        "/path/library?vendor={vendor}&library={library}{ip_q}#checks"
    )))
}

pub async fn action_unadopted_ignore(
    State(state): State<Arc<AppState>>,
    Form(form): Form<BTreeMap<String, String>>,
) -> Result<Redirect> {
    let vendor = form.get("vendor").cloned().unwrap_or_default();
    let library = form.get("library").cloned().unwrap_or_default();
    let key = form.get("key").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let v_c = vendor.clone();
    let l_c = library.clone();
    tokio::task::spawn_blocking(move || -> Result<()> {
        let folder = library_folder(&work, &v_c, &l_c)?;
        let cfg_dir = folder.join("config");
        fs::create_dir_all(&cfg_dir)?;
        let p = cfg_dir.join("ignored_unadopted.json");
        let mut list: Vec<String> = if p.is_file() {
            read_json_readonly(&p, None)
                .ok()
                .and_then(|v| v.get("ignored").and_then(Value::as_array).cloned())
                .into_iter()
                .flatten()
                .filter_map(|x| x.as_str().map(ToString::to_string))
                .collect()
        } else {
            Vec::new()
        };
        if !key.is_empty() && !list.contains(&key) {
            list.push(key);
        }
        write_json_atomic(&p, &json!({"ignored": list}), false)?;
        Ok(())
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Redirect::to(&format!(
        "/path/library?vendor={vendor}&library={library}#files"
    )))
}

fn draft_filename(business_ip: Option<&str>) -> String {
    if let Some(ip) = business_ip.filter(|s| !s.trim().is_empty()) {
        let safe: String = ip
            .chars()
            .map(|c| if c.is_ascii_alphanumeric() || c == '_' || c == '-' { c } else { '_' })
            .collect();
        format!("effective_draft_{safe}.json")
    } else {
        "effective_draft.json".to_string()
    }
}

fn flatten_effective_views(ev: &Value) -> BTreeMap<(String, String), String> {
    let mut out = BTreeMap::new();
    if let Some(vs) = ev.get("views").and_then(Value::as_object) {
        for (vw, by_ver) in vs {
            if let Some(m) = by_ver.as_object() {
                for (ver, arr) in m {
                    for p in arr.as_array().into_iter().flatten().filter_map(Value::as_str) {
                        out.insert((vw.clone(), p.to_string()), ver.clone());
                    }
                }
            }
        }
    }
    out
}

fn nest_effective_views(members: &BTreeMap<(String, String), String>) -> Value {
    let mut by_view: BTreeMap<String, BTreeMap<String, Vec<String>>> = BTreeMap::new();
    for ((vw, p), ver) in members {
        by_view
            .entry(vw.clone())
            .or_default()
            .entry(ver.clone())
            .or_default()
            .push(p.clone());
    }
    let mut root = Map::new();
    for (vw, by_ver) in by_view {
        let mut vm = Map::new();
        for (ver, mut paths) in by_ver {
            paths.sort();
            paths.dedup();
            vm.insert(ver, json!(paths));
        }
        root.insert(vw, Value::Object(vm));
    }
    Value::Object(root)
}

pub async fn action_effective_compat_redirect(
    Query(params): Query<BTreeMap<String, String>>,
) -> Redirect {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    if !vendor.is_empty() && !library.is_empty() {
        Redirect::to(&format!(
            "/path/library?vendor={vendor}&library={library}#deliveries"
        ))
    } else {
        Redirect::to("/")
    }
}

/// Real `POST /path/effective/preview`: computes proposed effective member changes
/// (`remove`, `set`, `restore`, `batch`), persists a reviewable draft, and renders
/// `path_effective_preview.html`.
pub async fn action_effective_preview(
    State(state): State<Arc<AppState>>,
    Form(form): Form<BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let vendor = form.get("vendor").cloned().unwrap_or_default();
    let library = form.get("library").cloned().unwrap_or_default();
    let business_ip = form.get("ip").filter(|s| !s.trim().is_empty()).cloned();
    let action = form.get("action").cloned().unwrap_or_default();
    if vendor.is_empty() || library.is_empty() {
        return Err(WorkbenchError::BadRequest(
            "vendor and library are required".to_string(),
        ));
    }
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let templates = Arc::clone(&state.templates);
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let folder = library_folder(&work, &vendor, &library)?;
        let history = load_effective_history(&folder, &library, business_ip.as_deref())?;
        let (_, _, parent_ev) = history.last().ok_or_else(|| {
            WorkbenchError::BadRequest(format!(
                "no effective revision exists yet for {vendor}/{library}"
            ))
        })?;
        let parent_rev = parent_ev
            .get("revision")
            .and_then(Value::as_str)
            .unwrap_or("rev_0001")
            .to_string();
        let current_members = flatten_effective_views(parent_ev);
        let mut proposed = current_members.clone();
        let mut issues: Vec<String> = Vec::new();
        let mut target_restore_rev: Option<String> = None;

        match action.as_str() {
            "remove" => {
                let vw = form.get("view").cloned().unwrap_or_default();
                let p = form.get("path").cloned().unwrap_or_default();
                if vw.is_empty() || p.is_empty() {
                    issues.push("缺少待移除成员的 view 或 path 参数".to_string());
                } else if proposed.remove(&(vw.clone(), p.clone())).is_none() {
                    issues.push(format!("成员 {vw}:{p} 不存在于当前父版本 {parent_rev}"));
                }
            }
            "set" => {
                let vw = form.get("view").cloned().unwrap_or_default();
                let p = form.get("path").cloned().unwrap_or_default();
                let ver = form.get("version").cloned().unwrap_or_default();
                if vw.is_empty() || p.is_empty() || ver.is_empty() {
                    issues.push("缺少待选用成员的 view、path 或 version 参数".to_string());
                } else {
                    proposed.insert((vw, p), ver);
                }
            }
            "restore" => {
                let target_rev = form.get("revision").cloned().unwrap_or_default();
                target_restore_rev = Some(target_rev.clone());
                if let Some((_, _, target_ev)) = history
                    .iter()
                    .find(|(_, _, ev)| ev.get("revision").and_then(Value::as_str) == Some(target_rev.as_str()))
                {
                    proposed = flatten_effective_views(target_ev);
                } else {
                    issues.push(format!("未找到历史有效版本 {target_rev}"));
                }
            }
            "batch" => {
                let mut count = 0usize;
                for (k, v) in &form {
                    if !k.starts_with("selection_") || v.trim().is_empty() {
                        continue;
                    }
                    count += 1;
                    if count > 50 {
                        issues.push("单次批量调整最多支持 50 项".to_string());
                        break;
                    }
                    if let Ok(sel) = serde_json::from_str::<Value>(v) {
                        let act = sel.get("action").and_then(Value::as_str).unwrap_or("");
                        let vw = sel.get("view").and_then(Value::as_str).unwrap_or("");
                        let p = sel.get("path").and_then(Value::as_str).unwrap_or("");
                        if act == "remove" && !vw.is_empty() && !p.is_empty() {
                            proposed.remove(&(vw.to_string(), p.to_string()));
                        } else if act == "set" && !vw.is_empty() && !p.is_empty() {
                            if let Some(ver) = sel.get("version").and_then(Value::as_str)
                                && !ver.is_empty()
                            {
                                proposed.insert((vw.to_string(), p.to_string()), ver.to_string());
                            }
                        }
                    }
                }
            }
            other => {
                issues.push(format!("未知的有效版预览动作: {other}"));
            }
        }

        let all_keys: BTreeSet<(String, String)> = current_members
            .keys()
            .chain(proposed.keys())
            .cloned()
            .collect();
        let mut changes = Vec::new();
        for key in all_keys {
            let before = current_members.get(&key).cloned();
            let after = proposed.get(&key).cloned();
            if before != after {
                changes.push(json!({
                    "view": key.0,
                    "path": key.1,
                    "before": before,
                    "after": after,
                }));
            }
        }

        let ip_type = parent_ev.get("ip_type").cloned().unwrap_or(Value::Null);
        let draft = json!({
            "vendor": vendor,
            "library": library,
            "business_ip": business_ip,
            "ip_type": ip_type,
            "parent": parent_rev,
            "action": action,
            "revision": target_restore_rev,
            "proposed_views": nest_effective_views(&proposed),
            "changes": changes,
            "issues": issues,
            "created_at": Utc::now().format("%Y-%m-%dT%H:%M:%SZ").to_string(),
        });
        let draft_path = folder.join(draft_filename(business_ip.as_deref()));
        write_json_atomic(&draft_path, &draft, false)?;

        let mut ctx = common_context(&work, &csrf, &vendor, &library)?;
        ctx.insert("vendor".into(), json!(vendor));
        ctx.insert("library".into(), json!(library));
        ctx.insert("business_ip".into(), json!(business_ip));
        ctx.insert("draft".into(), draft);
        ctx.insert("changes".into(), Value::Array(changes));
        ctx.insert("issues".into(), json!(issues));

        templates.render(
            "path_effective_preview.html",
            RequestContext {
                endpoint: "effective_preview".to_string(),
                args: BTreeMap::new(),
            },
            ctx,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

/// Real `POST /path/effective/apply`: publishes the previously previewed effective
/// draft as a brand-new immutable revision (`rev_000N+1`) without modifying any history,
/// appends an audit row, refreshes `file_index.json`, and redirects back to the library.
pub async fn action_effective_apply(
    State(state): State<Arc<AppState>>,
    Form(form): Form<BTreeMap<String, String>>,
) -> Result<Redirect> {
    let vendor = form.get("vendor").cloned().unwrap_or_default();
    let library = form.get("library").cloned().unwrap_or_default();
    let business_ip = form.get("ip").filter(|s| !s.trim().is_empty()).cloned();
    if vendor.is_empty() || library.is_empty() {
        return Err(WorkbenchError::BadRequest(
            "vendor and library are required".to_string(),
        ));
    }
    let work = state.work_root.clone();
    let v_c = vendor.clone();
    let l_c = library.clone();
    let ip_c = business_ip.clone();
    let new_rev = tokio::task::spawn_blocking(move || -> Result<Option<String>> {
        let folder = library_folder(&work, &v_c, &l_c)?;
        let draft_path = folder.join(draft_filename(ip_c.as_deref()));
        if !draft_path.is_file() {
            return Err(WorkbenchError::BadRequest(
                "未找到待确认的有效版预览草稿，请重新预览后再发布".to_string(),
            ));
        }
        let draft = (*read_json_readonly(&draft_path, None)?).clone();
        let changes = draft
            .get("changes")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        if changes.is_empty() {
            let _ = fs::remove_file(&draft_path);
            return Ok(None);
        }

        let history = load_effective_history(&folder, &l_c, ip_c.as_deref())?;
        let (last_num, _, parent_ev) = history.last().ok_or_else(|| {
            WorkbenchError::BadRequest("当前库缺少父有效版本，无法发布变更".to_string())
        })?;
        let current_latest = parent_ev
            .get("revision")
            .and_then(Value::as_str)
            .unwrap_or("");
        let draft_parent = draft.get("parent").and_then(Value::as_str).unwrap_or("");
        if !draft_parent.is_empty() && current_latest != draft_parent {
            return Err(WorkbenchError::Conflict {
                message: format!(
                    "父有效版本已从 {draft_parent} 变更为 {current_latest}，请重新预览"
                ),
                active_job: None,
            });
        }

        let next_num = last_num + 1;
        let rev_id = format!("rev_{next_num:04}");
        let now = Utc::now().format("%Y-%m-%dT%H:%M:%SZ").to_string();
        let eff_dir = if let Some(ref ip) = ip_c {
            folder.join("tracks").join(ip).join("effective")
        } else {
            folder.join("effective")
        };
        fs::create_dir_all(&eff_dir)?;
        let fname = format!("effective_{l_c}_{next_num:03}.json");
        let eff_path = eff_dir.join(&fname);

        let proposed_views = draft
            .get("proposed_views")
            .cloned()
            .unwrap_or_else(|| json!({}));
        let ev_changes: Vec<Value> = changes
            .iter()
            .map(|c| {
                let kind = if c["before"].is_null() {
                    "ADDED"
                } else if c["after"].is_null() {
                    "REMOVED"
                } else {
                    "UPDATED"
                };
                json!({
                    "kind": kind,
                    "view": c["view"],
                    "path": c["path"],
                    "before": c["before"],
                    "after": c["after"],
                })
            })
            .collect();
        let mut doc = json!({
            "schema_version": "1.0",
            "vendor": v_c,
            "library": l_c,
            "revision": rev_id,
            "parent_revision": current_latest,
            "created_at": now,
            "trigger": format!("manual_{}", draft.get("action").and_then(Value::as_str).unwrap_or("edit")),
            "views": proposed_views,
            "changes": ev_changes,
        });
        if let Some(ref ip) = ip_c
            && let Some(obj) = doc.as_object_mut()
        {
            obj.insert("business_ip".into(), json!(ip));
        }
        write_json_atomic(&eff_path, &doc, false)?;

        let ptr_path = if let Some(ref ip) = ip_c {
            folder.join("tracks").join(ip).join("latest_effective.json")
        } else {
            folder.join("latest_effective.json")
        };
        let ptr_rel = eff_path
            .strip_prefix(&folder)
            .unwrap_or(&eff_path)
            .to_string_lossy()
            .to_string();
        write_json_atomic(
            &ptr_path,
            &json!({
                "revision": rev_id,
                "file": ptr_rel,
                "updated_at": now,
            }),
            false,
        )?;

        let log_dir = folder.join("log");
        fs::create_dir_all(&log_dir)?;
        let audit_path = log_dir.join("effective_operations.tsv");
        let header_needed = !audit_path.is_file();
        let mut line = String::new();
        if header_needed {
            line.push_str("timestamp\trevision\tparent\taction\tchanges\n");
        }
        line.push_str(&format!(
            "{now}\t{rev_id}\t{current_latest}\tmanual_{}\t{}\n",
            draft.get("action").and_then(Value::as_str).unwrap_or("edit"),
            changes.len()
        ));
        use std::io::Write;
        let mut f = fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(&audit_path)?;
        f.write_all(line.as_bytes())?;

        let _ = fs::remove_file(&draft_path);
        let _ = refresh_index(&work, &v_c, &l_c, false);
        Ok(Some(rev_id))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;

    let mut q = format!("/path/library?vendor={vendor}&library={library}");
    if let Some(ip) = business_ip {
        q.push_str(&format!("&ip={ip}"));
    }
    if let Some(rev) = new_rev {
        q.push_str(&format!("&revision={rev}"));
    }
    Ok(Redirect::to(&q))
}

// =========================================================================
// 3. The 5 Missing Frontend JS APIs (Zero 404s across static/*.js)
// =========================================================================

pub async fn api_check_files_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let name = params
        .get("name")
        .or_else(|| params.get("check"))
        .cloned()
        .unwrap_or_default();
    let q = params.get("q").cloned().unwrap_or_default().to_lowercase();
    let view_f = params.get("view").cloned().unwrap_or_default().to_uppercase();
    let parse_f = params
        .get("parse_status")
        .cloned()
        .unwrap_or_default()
        .to_uppercase();
    let page: usize = params
        .get("page")
        .and_then(|s| s.parse().ok())
        .unwrap_or(1)
        .max(1);
    let page_size: usize = params
        .get("page_size")
        .or_else(|| params.get("limit"))
        .and_then(|s| s.parse().ok())
        .unwrap_or(100)
        .clamp(1, 1000);
    let work = state.work_root.clone();

    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let folder = library_folder(&work, &vendor, &library)?;
        let cp = find_check_report_path(&folder, &name)
            .ok_or_else(|| WorkbenchError::NotFound(format!("check report not found: {name}")))?;
        let rep = read_json_readonly(&cp, None)?;
        let mut items: Vec<Value> = Vec::new();
        for f in rep.get("files").and_then(Value::as_array).into_iter().flatten() {
            let vw = f.get("view").and_then(Value::as_str).unwrap_or("");
            let path = f.get("path").and_then(Value::as_str).unwrap_or("");
            let raw_ps = f
                .get("status")
                .or_else(|| f.get("parse_status"))
                .and_then(Value::as_str)
                .unwrap_or("NOT_CHECKED");
            let ps = match raw_ps {
                "COMPLETE" | "PARTIAL" | "PARSED" => "PARSED",
                other => other,
            };
            if !view_f.is_empty() && vw.to_uppercase() != view_f {
                continue;
            }
            if !parse_f.is_empty() && ps.to_uppercase() != parse_f {
                continue;
            }
            if !q.is_empty()
                && !path.to_lowercase().contains(&q)
                && !vw.to_lowercase().contains(&q)
            {
                continue;
            }
            items.push(json!({
                "view": vw,
                "path": path,
                "target_version": f.get("version").and_then(Value::as_str).unwrap_or(""),
                "parse_status": ps,
                "source_status": "CURRENT",
                "content_status": "NOT_COMPARED",
                "parse_note": f.get("note").or_else(|| f.get("error")).or_else(|| f.get("parse_note")).and_then(Value::as_str).unwrap_or(""),
                "fact_ref": f.get("facts").or_else(|| f.get("fact_ref")).or_else(|| f.get("facts_ref")).cloned().unwrap_or(Value::Null),
            }));
        }
        let total = items.len();
        let total_pages = (total + page_size - 1).max(1) / page_size;
        let start = (page - 1).saturating_mul(page_size).min(total);
        let end = (start + page_size).min(total);
        let slice = items[start..end].to_vec();
        Ok(json!({
            "ok": true,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "rows": slice,
            "items": slice,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_check_changes_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let name = params
        .get("name")
        .or_else(|| params.get("check"))
        .cloned()
        .unwrap_or_default();
    let q = params.get("q").cloned().unwrap_or_default().to_lowercase();
    let page: usize = params
        .get("page")
        .and_then(|s| s.parse().ok())
        .unwrap_or(1)
        .max(1);
    let page_size: usize = params
        .get("page_size")
        .or_else(|| params.get("limit"))
        .and_then(|s| s.parse().ok())
        .unwrap_or(100)
        .clamp(1, 1000);
    let work = state.work_root.clone();

    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let folder = library_folder(&work, &vendor, &library)?;
        let cp = find_check_report_path(&folder, &name)
            .ok_or_else(|| WorkbenchError::NotFound(format!("check report not found: {name}")))?;
        let rep = read_json_readonly(&cp, None)?;
        let mut items: Vec<Value> = rep
            .get("changes")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        if !q.is_empty() {
            items.retain(|it| it.to_string().to_lowercase().contains(&q));
        }
        let total = items.len();
        let total_pages = (total + page_size - 1).max(1) / page_size;
        let start = (page - 1).saturating_mul(page_size).min(total);
        let end = (start + page_size).min(total);
        let slice = items[start..end].to_vec();
        Ok(json!({
            "ok": true,
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "rows": slice,
            "items": slice,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_library_members_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let ip = params.get("ip").filter(|s| !s.is_empty()).cloned();
    let rev_req = params.get("revision").filter(|s| !s.is_empty()).cloned();
    let bl_req = params.get("baseline").filter(|s| !s.is_empty()).cloned();
    let view_f = params.get("view").cloned().unwrap_or_default().to_uppercase();
    let diff_f = params.get("diff").cloned().unwrap_or_default().to_lowercase();
    let content_f = params.get("content").cloned().unwrap_or_default().to_uppercase();
    let q = params.get("q").cloned().unwrap_or_default().to_lowercase();
    let page: usize = params
        .get("page")
        .and_then(|s| s.parse().ok())
        .unwrap_or(1)
        .max(1);
    let page_size: usize = params
        .get("page_size")
        .or_else(|| params.get("limit"))
        .and_then(|s| s.parse().ok())
        .unwrap_or(100)
        .clamp(1, 2000);
    let work = state.work_root.clone();

    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let rm = crate::ssr_views::build_library_members_readmodel(
            &work,
            &vendor,
            &library,
            ip.as_deref(),
            rev_req.as_deref(),
            bl_req.as_deref(),
        )?;
        let all_unfiltered = rm["rows"].as_array().cloned().unwrap_or_default();
        let total_all = all_unfiltered.len();
        let mut filtered: Vec<Value> = Vec::new();
        for row in all_unfiltered {
            let vw = row["view"].as_str().unwrap_or("");
            let rel = row["relative_path"].as_str().unwrap_or("");
            let ver = row["version"].as_str().unwrap_or("");
            let ds = row["diff_status"].as_str().unwrap_or("");
            let cc = row["content_code"].as_str().unwrap_or("");
            if !view_f.is_empty() && vw.to_uppercase() != view_f {
                continue;
            }
            if !diff_f.is_empty() && diff_f != "all" && ds.to_lowercase() != diff_f {
                continue;
            }
            if !content_f.is_empty() && cc.to_uppercase() != content_f {
                continue;
            }
            if !q.is_empty()
                && !rel.to_lowercase().contains(&q)
                && !ver.to_lowercase().contains(&q)
                && !vw.to_lowercase().contains(&q)
            {
                continue;
            }
            filtered.push(row);
        }
        let matched = filtered.len();
        let total_pages = (matched + page_size - 1).max(1) / page_size;
        let start = (page - 1).saturating_mul(page_size).min(matched);
        let end = (start + page_size).min(matched);
        let slice = filtered[start..end].to_vec();
        Ok(json!({
            "ok": true,
            "revision": rm["revision"],
            "total": matched,
            "total_all": total_all,
            "matched": matched,
            "page": page,
            "pages": total_pages,
            "total_pages": total_pages,
            "page_size": page_size,
            "has_prev": page > 1,
            "has_next": page < total_pages,
            "view_counts": rm["view_counts"],
            "diff_counts": rm["diff_counts"],
            "content_counts": rm["content_counts"],
            "has_content_variety": rm["has_content_variety"],
            "rows": slice,
            "items": slice,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_delivery_coverage_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let folder = library_folder(&work, &vendor, &library)?;
        let deliveries = load_deliveries(&folder, &vendor, &library)?;
        let mut views_set: BTreeSet<String> = BTreeSet::new();
        let mut rows = Vec::new();
        for (ver, d) in &deliveries {
            let mut vc = Map::new();
            let mut total = 0usize;
            if let Some(vs) = d.get("views").and_then(Value::as_object) {
                for (vk, arr) in vs {
                    let n = arr.as_array().map(Vec::len).unwrap_or(0);
                    if n > 0 {
                        views_set.insert(vk.clone());
                        vc.insert(vk.clone(), json!(n));
                        total += n;
                    }
                }
            }
            rows.push(json!({
                "version": ver,
                "version_date": d.get("version_date").cloned().unwrap_or(Value::Null),
                "total_files": total,
                "view_counts": Value::Object(vc),
            }));
        }
        Ok(json!({
            "ok": true,
            "vendor": vendor,
            "library": library,
            "views": views_set.into_iter().collect::<Vec<_>>(),
            "deliveries": rows,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

#[derive(Debug, Default, Deserialize)]
pub struct PvtRcTestBody {
    #[serde(default)]
    pub paths: Vec<String>,
    #[serde(default)]
    pub path: Option<String>,
}

pub async fn api_pvt_rc_test_post(Json(body): Json<PvtRcTestBody>) -> Json<Value> {
    let mut inputs = body.paths;
    if let Some(p) = body.path
        && !p.trim().is_empty()
    {
        inputs.push(p);
    }
    let rows: Vec<Value> = inputs
        .iter()
        .map(|p| {
            let parsed = parse_pvt_from_path(p, None);
            json!({
                "path": p,
                "process": parsed.process,
                "voltage": parsed.voltage,
                "temperature": parsed.temperature,
                "rc": parsed.rc,
                "corner": format!("{}/{}/{}/{}", parsed.process, parsed.voltage, parsed.temperature, parsed.rc),
            })
        })
        .collect();
    Json(json!({
        "ok": true,
        "count": rows.len(),
        "results": rows,
    }))
}

// =========================================================================
// 4. Ops, Portal, Formal & Legacy Read-Only Compatibility APIs
// =========================================================================

fn html_esc(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}

pub async fn api_portal_sync_post(State(state): State<Arc<AppState>>) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let started = std::time::Instant::now();
        let discovered = discover_libraries(&work);
        let portal_dir = work.join("portal");
        fs::create_dir_all(&portal_dir)?;
        let now = Utc::now().format("%Y-%m-%dT%H:%M:%SZ").to_string();

        let mut index_rows = String::new();
        let mut details_rendered = 0usize;
        let mut reports_materialized = 0usize;
        let mut manifest_libs: Vec<Value> = Vec::new();

        for (v, l, folder) in &discovered {
            let deliveries = load_deliveries(folder, v, l).unwrap_or_default();
            let hist = load_effective_history(folder, l, None).unwrap_or_default();
            let latest_rev = hist
                .last()
                .and_then(|(_, _, ev)| ev.get("revision").and_then(Value::as_str))
                .unwrap_or("—")
                .to_string();
            let acc_rev = acceptance_status(&work, v, l, 1, None)
                .ok()
                .and_then(|a| {
                    a.get("accepted_revision")
                        .and_then(Value::as_str)
                        .map(ToString::to_string)
                })
                .unwrap_or_else(|| "待签核".to_string());

            // Collect & materialize offline HTML check reports for this library
            let mut check_entries: Vec<(String, String, String, String, String)> = Vec::new();
            let log_dir = folder.join("log");
            let mut check_files: Vec<PathBuf> = Vec::new();
            if log_dir.is_dir() {
                for ent in fs::read_dir(&log_dir).into_iter().flatten().flatten() {
                    let p = ent.path();
                    let fname = p
                        .file_name()
                        .and_then(|n| n.to_str())
                        .unwrap_or("")
                        .to_string();
                    if fname.starts_with("check_") && fname.ends_with(".json") && !is_symlink(&p) {
                        check_files.push(p);
                    }
                }
            }
            check_files.sort();
            let rep_dir = portal_dir.join("reports").join(v).join(l);
            for cp in check_files.iter().rev() {
                if let Ok(doc) = read_json_readonly(cp, None) {
                    let stem = cp
                        .file_stem()
                        .and_then(|s| s.to_str())
                        .unwrap_or("check")
                        .to_string();
                    let rev = doc
                        .get("revision")
                        .and_then(Value::as_str)
                        .unwrap_or("—")
                        .to_string();
                    let run_at = doc
                        .get("run_at")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_string();
                    let bl = doc.get("baseline").and_then(Value::as_str);
                    let vm = qor_reporting::build_report_viewmodel(&doc, bl);
                    let verdict = vm.verdict.clone();
                    let rel_rep = format!("reports/{v}/{l}/{stem}.html");
                    if let Ok(rep_html) = qor_reporting::render_offline_html(&vm) {
                        fs::create_dir_all(&rep_dir)?;
                        fs::write(rep_dir.join(format!("{stem}.html")), rep_html)?;
                        reports_materialized += 1;
                    }
                    check_entries.push((stem, rev, verdict, run_at, rel_rep));
                }
            }

            let latest_verdict = check_entries
                .first()
                .map(|x| x.2.clone())
                .unwrap_or_else(|| "—".to_string());
            let latest_rep_link = check_entries
                .first()
                .map(|x| format!("<a href=\"{}\">离线报告</a>", html_esc(&x.4)))
                .unwrap_or_else(|| "<span style=\"color:#64748b\">—</span>".to_string());

            // Render per-library offline detail HTML
            let lib_dir = portal_dir.join("libraries").join(v);
            fs::create_dir_all(&lib_dir)?;
            let mut rev_rows = String::new();
            for (_, _, ev) in hist.iter().rev() {
                let r = ev.get("revision").and_then(Value::as_str).unwrap_or("—");
                let src = infer_effective_source_version(ev).unwrap_or_else(|| "—".to_string());
                let at = ev.get("created_at").and_then(Value::as_str).unwrap_or("—");
                let mcnt = flatten_effective_views(ev).len();
                rev_rows.push_str(&format!(
                    "<tr><td><code>{}</code></td><td><code>{}</code></td><td>{}</td><td>{}</td></tr>",
                    html_esc(r),
                    html_esc(&src),
                    mcnt,
                    html_esc(at),
                ));
            }
            let mut rep_rows = String::new();
            for (stem, rev, verdict, run_at, rel_rep) in &check_entries {
                rep_rows.push_str(&format!(
                    "<tr><td><code>{}</code></td><td>{}</td><td>{}</td><td><a href=\"../../{}\">打开离线报告</a></td></tr>",
                    html_esc(rev),
                    html_esc(verdict),
                    html_esc(run_at),
                    html_esc(rel_rep),
                ));
                let _ = stem;
            }
            let lib_html = format!(
                "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\"><title>{v_e} / {l_e} · 离线库详情</title><style>body{{font-family:system-ui,sans-serif;max-width:1100px;margin:24px auto;padding:0 16px;color:#0f172a}}table{{width:100%;border-collapse:collapse;margin:12px 0 24px}}th,td{{border:1px solid #cbd5e1;padding:8px 10px;text-align:left;font-size:13px}}th{{background:#f8fafc}}.kpi{{display:flex;gap:16px;flex-wrap:wrap;margin:12px 0}}.kpi div{{border:1px solid #cbd5e1;border-radius:8px;padding:10px 14px;background:#f8fafc}}a{{color:#0f766e}}</style></head><body><p><a href=\"../../index.html\">← 返回离线门户总览</a> · <a href=\"/path/library?vendor={v_e}&library={l_e}\">打开在线工作台</a></p><h1>{v_e} / {l_e}</h1><div class=\"kpi\"><div><strong>RAW 交付</strong><br>{del_n} 批</div><div><strong>最新有效版</strong><br><code>{lrev_e}</code></div><div><strong>已人工签核</strong><br><code>{acc_e}</code></div><div><strong>最新质检</strong><br>{verd_e}</div></div><h2>有效版本历史（{rev_n} 版）</h2><table><thead><tr><th>有效版</th><th>来源交付</th><th>成员数</th><th>生成时间</th></tr></thead><tbody>{rev_rows}</tbody></table><h2>离线质量检查报告（{rep_n} 份）</h2><table><thead><tr><th>有效版</th><th>结论</th><th>执行时间</th><th>离线报告</th></tr></thead><tbody>{rep_rows}</tbody></table></body></html>",
                v_e = html_esc(v),
                l_e = html_esc(l),
                del_n = deliveries.len(),
                lrev_e = html_esc(&latest_rev),
                acc_e = html_esc(&acc_rev),
                verd_e = html_esc(&latest_verdict),
                rev_n = hist.len(),
                rep_n = check_entries.len(),
                rev_rows = if rev_rows.is_empty() {
                    "<tr><td colspan=\"4\">尚未生成有效版本</td></tr>".to_string()
                } else {
                    rev_rows
                },
                rep_rows = if rep_rows.is_empty() {
                    "<tr><td colspan=\"4\">暂无质量检查报告</td></tr>".to_string()
                } else {
                    rep_rows
                },
            );
            fs::write(lib_dir.join(format!("{l}.html")), lib_html)?;
            details_rendered += 1;

            let detail_rel = format!("libraries/{v}/{l}.html");
            index_rows.push_str(&format!(
                "<tr><td>{}</td><td><a href=\"{}\"><strong>{}</strong></a></td><td>{}</td><td><code>{}</code></td><td><code>{}</code></td><td>{}</td><td>{}</td></tr>",
                html_esc(v),
                html_esc(&detail_rel),
                html_esc(l),
                deliveries.len(),
                html_esc(&latest_rev),
                html_esc(&acc_rev),
                html_esc(&latest_verdict),
                latest_rep_link,
            ));
            manifest_libs.push(json!({
                "vendor": v,
                "library": l,
                "deliveries": deliveries.len(),
                "revisions": hist.len(),
                "latest_revision": latest_rev,
                "accepted_revision": acc_rev,
                "latest_verdict": latest_verdict,
                "detail_html": detail_rel,
                "reports_count": check_entries.len(),
            }));
        }

        let index_path = portal_dir.join("index.html");
        let index_html = format!(
            "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\"><title>AI LIB 静态总览门户</title><style>body{{font-family:system-ui,sans-serif;max-width:1180px;margin:24px auto;padding:0 16px;color:#0f172a}}table{{width:100%;border-collapse:collapse;margin-top:16px}}th,td{{border:1px solid #cbd5e1;padding:8px 10px;text-align:left;font-size:13px}}th{{background:#f8fafc}}a{{color:#0f766e}}</style></head><body><h1>AI LIB 离线静态总览门户</h1><p>生成时间：{now} · 共 {} 个库 · 离线详情 {} 份 · 离线报告 {} 份 · <a href=\"/\">返回在线工作台</a></p><table><thead><tr><th>Vendor</th><th>Library（离线详情）</th><th>交付数</th><th>最新有效版</th><th>已签核版</th><th>质检结论</th><th>最新离线报告</th></tr></thead><tbody>{index_rows}</tbody></table></body></html>",
            discovered.len(),
            details_rendered,
            reports_materialized,
        );
        fs::write(&index_path, index_html)?;
        let elapsed_ms = started.elapsed().as_millis() as u64;
        write_json_atomic(
            &portal_dir.join("manifest.json"),
            &json!({
                "generated_at": now,
                "engine": "rust",
                "libraries": discovered.len(),
                "details_rendered": details_rendered,
                "details_skipped": 0,
                "reports_materialized": reports_materialized,
                "elapsed_ms": elapsed_ms,
                "items": manifest_libs,
            }),
            false,
        )?;
        Ok(json!({
            "ok": true,
            "generated_at": now,
            "elapsed_ms": elapsed_ms,
            "index_html": index_path.to_string_lossy(),
            "libraries": discovered.len(),
            "details_rendered": details_rendered,
            "details_skipped": 0,
            "reports_materialized": reports_materialized,
            "portal_url": "/portal/index.html",
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_catalog_rebuild_post(State(state): State<Arc<AppState>>) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || rebuild_catalog(&work))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(json!({"ok": true, "catalog": val})))
}

pub async fn api_storage_get(State(state): State<Arc<AppState>>) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let libs = discover_libraries(&work);
        let mut total = 0u64;
        let mut facts = 0u64;
        let mut per_lib = Vec::new();
        for (v, l, folder) in libs {
            let sz = dir_size_bytes(&folder);
            let fsz = dir_size_bytes(&folder.join("facts"));
            total += sz;
            facts += fsz;
            per_lib.push(json!({
                "vendor": v,
                "library": l,
                "total_bytes": sz,
                "facts_bytes": fsz,
            }));
        }
        Ok(json!({
            "ok": true,
            "total_bytes": total,
            "facts_bytes": facts,
            "auth_bytes": total.saturating_sub(facts),
            "libraries": per_lib,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_activity_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let ctx = build_overview_context(&work, &csrf, &params)?;
        Ok(ctx.get("activity").cloned().unwrap_or_else(|| json!({})))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_view_pairing_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let folder = library_folder(&work, &vendor, &library)?;
        let history = load_effective_history(&folder, &library, None).unwrap_or_default();
        let mut libs: BTreeSet<String> = BTreeSet::new();
        let mut dbs: BTreeSet<String> = BTreeSet::new();
        if let Some((_, _, ev)) = history.last()
            && let Some(vs) = ev.get("views").and_then(Value::as_object)
        {
            for (vk, target) in [("LIBERTY", &mut libs), ("DB", &mut dbs)] {
                if let Some(m) = vs.get(vk).and_then(Value::as_object) {
                    for arr in m.values().filter_map(Value::as_array) {
                        for p in arr.iter().filter_map(Value::as_str) {
                            let stem = Path::new(p)
                                .file_stem()
                                .map(|s| s.to_string_lossy().to_string())
                                .unwrap_or_default();
                            if !stem.is_empty() {
                                target.insert(stem);
                            }
                        }
                    }
                }
            }
        }
        let paired: Vec<String> = libs.intersection(&dbs).cloned().collect();
        let missing_db: Vec<String> = libs.difference(&dbs).cloned().collect();
        let missing_lib: Vec<String> = dbs.difference(&libs).cloned().collect();
        Ok(json!({
            "ok": true,
            "paired_count": paired.len(),
            "missing_db_count": missing_db.len(),
            "missing_lib_count": missing_lib.len(),
            "paired": paired,
            "missing_db": missing_db,
            "missing_lib": missing_lib,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_scripts_templates_get() -> Json<Value> {
    Json(json!({
        "ok": true,
        "templates": [
            {"name": "pt_check", "title": "PrimeTime Check (.csh)", "tool": "PrimeTime"},
            {"name": "innovus_check", "title": "Innovus Check (.csh)", "tool": "Innovus"}
        ]
    }))
}

pub async fn api_overall_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let ip = params.get("ip").filter(|s| !s.is_empty()).cloned();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let (tl, _) = build_v2_timeline_and_evolution(&work, &vendor, &library, ip.as_deref());
        let trend = build_v2_view_trend_html(&tl);
        Ok(build_v2_overall_view(&work, &vendor, &library, ip.as_deref(), &tl, &trend)
            .unwrap_or_else(|| json!({"versions": []})))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_formal_checks_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || {
        let (list, active) = build_v2_formal_checks(&work, &vendor, &library);
        json!({"ok": true, "checks": list, "latest": active})
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))?;
    Ok(Json(val))
}

pub async fn api_formal_health_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || build_v2_formal_health(&work, &vendor, &library))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))?;
    Ok(Json(val))
}

pub async fn api_formal_overview_get(State(state): State<Arc<AppState>>) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let libs = discover_libraries(&work);
        let mut items = Vec::new();
        for (v, l, _) in libs {
            if let Ok(ws) = build_formal_library_workspace(&work, &v, &l, None)
                && ws["has_formal"] == true
            {
                items.push(ws);
            }
        }
        Ok(json!({"ok": true, "count": items.len(), "libraries": items}))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

#[derive(Debug, Default, Deserialize)]
pub struct FormalSettingsBody {
    pub trust_raw_stat_for_formal: Option<bool>,
    pub trust_raw_stat: Option<bool>,
    pub formal_excluded_paths: Option<Vec<String>>,
}

pub async fn api_formal_settings_get(State(state): State<Arc<AppState>>) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || {
        let cfg = load_work_config(&work, false).unwrap_or_default();
        json!({
            "ok": true,
            "trust_raw_stat": cfg.get("trust_raw_stat_for_formal").and_then(Value::as_bool).unwrap_or(false),
            "formal_excluded_paths": cfg.get("formal_excluded_paths").cloned().unwrap_or(json!([])),
        })
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))?;
    Ok(Json(val))
}

pub async fn api_formal_settings_post(
    State(state): State<Arc<AppState>>,
    Json(body): Json<FormalSettingsBody>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let cfg_path = work.join("work_config.json");
        let mut cfg = load_work_config(&work, false).unwrap_or_default();
        if let Some(v) = body.trust_raw_stat_for_formal.or(body.trust_raw_stat) {
            cfg.insert("trust_raw_stat_for_formal".into(), json!(v));
        }
        if let Some(ex) = body.formal_excluded_paths {
            cfg.insert("formal_excluded_paths".into(), json!(ex));
        }
        write_json_atomic(&cfg_path, &Value::Object(cfg.clone()), false)?;
        Ok(json!({
            "ok": true,
            "trust_raw_stat": cfg.get("trust_raw_stat_for_formal").and_then(Value::as_bool).unwrap_or(false),
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

// Legacy read-only query APIs (`/api/v1/library`, `/api/v1/tracks`, `/api/v1/acceptance`, `/api/v1/index`, `/api/v1/inventory`, `/api/v1/check`, `/api/v1/partition/audit`, `/api/v1/catalog/checks`)

pub async fn api_library_legacy_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let ip = params.get("ip").filter(|s| !s.is_empty()).cloned();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let folder = library_folder(&work, &vendor, &library)?;
        let deliveries = load_deliveries(&folder, &vendor, &library).unwrap_or_default();
        let history = load_effective_history(&folder, &library, ip.as_deref()).unwrap_or_default();
        let revs: Vec<Value> = history
            .iter()
            .map(|(_, _, ev)| {
                json!({
                    "revision": ev.get("revision").cloned().unwrap_or(Value::Null),
                    "source_version": infer_effective_source_version(ev),
                    "created_at": ev.get("created_at").cloned().unwrap_or(Value::Null),
                })
            })
            .collect();
        let acc = acceptance_status(&work, &vendor, &library, 5, ip.as_deref()).ok();
        let tracks = build_library_tracks_info(&work, &vendor, &library, ip.as_deref());
        Ok(json!({
            "ok": true,
            "vendor": vendor,
            "library": library,
            "business_ip": ip,
            "delivery_count": deliveries.len(),
            "revisions": revs,
            "acceptance": acc,
            "track_info": tracks["track_info"],
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_tracks_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let ip = params.get("ip").filter(|s| !s.is_empty()).cloned();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || {
        build_library_tracks_info(&work, &vendor, &library, ip.as_deref())
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))?;
    Ok(Json(val))
}

pub async fn api_acceptance_legacy_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let ip = params.get("ip").filter(|s| !s.is_empty()).cloned();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || {
        acceptance_status(&work, &vendor, &library, 20, ip.as_deref())
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_index_legacy_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let folder = library_folder(&work, &vendor, &library)?;
        let idx_path = folder.join("file_index.json");
        if idx_path.is_file() {
            Ok((*read_json_readonly(&idx_path, None)?).clone())
        } else {
            Ok(json!({"ok": false, "reason": "INDEX_MISSING"}))
        }
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_inventory_legacy_get(State(state): State<Arc<AppState>>) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let libs = discover_libraries(&work);
        let mut rows = Vec::new();
        for (v, l, folder) in libs {
            let dels = archive_files(&folder, "delivery", "delivery_*.json").unwrap_or_default();
            let effs = archive_files(&folder, "effective", "effective_*.json").unwrap_or_default();
            rows.push(json!({
                "vendor": v,
                "library": l,
                "deliveries": dels.len(),
                "revisions": effs.len(),
            }));
        }
        Ok(json!({"ok": true, "libraries": rows}))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_check_legacy_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let name = params
        .get("name")
        .or_else(|| params.get("check"))
        .cloned()
        .unwrap_or_default();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let folder = library_folder(&work, &vendor, &library)?;
        let cp = find_check_report_path(&folder, &name)
            .ok_or_else(|| WorkbenchError::NotFound(format!("check report not found: {name}")))?;
        Ok((*read_json_readonly(&cp, None)?).clone())
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_partition_audit_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let folder = library_folder(&work, &vendor, &library)?;
        let p = folder.join("ip_partition.json");
        if p.is_file() {
            Ok((*read_json_readonly(&p, None)?).clone())
        } else {
            Ok(json!({"ok": true, "is_multi_track": false, "tracks": {}}))
        }
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_catalog_checks_legacy_get(State(state): State<Arc<AppState>>) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let libs = discover_libraries(&work);
        let mut checks = Vec::new();
        for (v, l, folder) in libs {
            let log_dir = folder.join("log");
            if !log_dir.is_dir() {
                continue;
            }
            for entry in fs::read_dir(&log_dir).into_iter().flatten().flatten() {
                let p = entry.path();
                let fname = p
                    .file_name()
                    .and_then(|n| n.to_str())
                    .unwrap_or("")
                    .to_string();
                if fname.starts_with("check_") && fname.ends_with(".json") && !is_symlink(&p) {
                    if let Ok(d) = read_json_readonly(&p, None) {
                        checks.push(json!({
                            "vendor": v,
                            "library": l,
                            "check_name": fname,
                            "revision": d.get("revision").cloned().unwrap_or(Value::Null),
                            "run_at": d.get("run_at").cloned().unwrap_or(Value::Null),
                        }));
                    }
                }
            }
        }
        Ok(json!({"ok": true, "total": checks.len(), "items": checks}))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

/// Controlled, user-confirmed cumulative history rebuild (`rev_0001..rev_000N`) for legacy single-rev libraries.
/// Archives prior `effective/` and `log/effective_operations.tsv` into `archive_backup_<ts>/` without ever touching RAW `delivery/`.
pub async fn api_rebuild_cumulative_post(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let folder = library_folder(&work, &vendor, &library)?;
        if !folder.is_dir() {
            return Err(WorkbenchError::NotFound(format!(
                "library not found: {vendor}/{library}"
            )));
        }
        let ts = Utc::now().format("%Y%m%dT%H%M%SZ").to_string();
        let backup_dir = folder.join(format!("effective_backup_{ts}"));
        let eff_dir = folder.join("effective");
        if eff_dir.is_dir() {
            fs::create_dir_all(&backup_dir)?;
            for entry in fs::read_dir(&eff_dir)?.flatten() {
                let p = entry.path();
                if p.is_file() && !is_symlink(&p) {
                    let dst = backup_dir.join(entry.file_name());
                    fs::rename(&p, &dst)?;
                }
            }
        }
        let audit = folder.join("log/effective_operations.tsv");
        if audit.is_file() && !is_symlink(&audit) {
            fs::create_dir_all(&backup_dir)?;
            fs::rename(&audit, backup_dir.join("effective_operations.tsv"))?;
        }
        let ptr = folder.join("latest_effective.json");
        if ptr.is_file() && !is_symlink(&ptr) {
            fs::create_dir_all(&backup_dir)?;
            fs::rename(&ptr, backup_dir.join("latest_effective.json"))?;
        }
        let evolved = auto_evolve_effective(&work, &vendor, &library, None)?;
        let _ = refresh_index(&work, &vendor, &library, false);
        Ok(json!({
            "ok": true,
            "backup_dir": backup_dir.file_name().map(|n| n.to_string_lossy().to_string()),
            "evolved": evolved,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

// =========================================================================
// 5. Dry-Run Arbitrary Multi-File Check (Fixed Overwrite Report + Download)
// =========================================================================

pub async fn api_dry_run_files_get(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let ver_filter = params.get("version").cloned().unwrap_or_default();
    let view_filter = params.get("view").cloned().unwrap_or_default().to_uppercase();
    let q = params.get("q").cloned().unwrap_or_default().to_lowercase();
    let page: usize = params
        .get("page")
        .and_then(|s| s.parse().ok())
        .unwrap_or(1)
        .max(1);
    let page_size: usize = params
        .get("page_size")
        .or_else(|| params.get("limit"))
        .and_then(|s| s.parse().ok())
        .unwrap_or(200)
        .clamp(1, 1000);
    let work = state.work_root.clone();

    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let folder = library_folder(&work, &vendor, &library)?;
        let deliveries = load_deliveries(&folder, &vendor, &library).unwrap_or_default();
        let mut versions: Vec<String> = deliveries.keys().cloned().collect();
        versions.reverse();
        let mut views_set: BTreeSet<String> = BTreeSet::new();
        let mut files: Vec<Value> = Vec::new();
        for (ver, d) in deliveries.iter().rev() {
            if !ver_filter.is_empty() && ver != &ver_filter {
                continue;
            }
            if let Some(vs) = d.get("views").and_then(Value::as_object) {
                for (vw, arr) in vs {
                    views_set.insert(vw.clone());
                    if !view_filter.is_empty() && vw.to_uppercase() != view_filter {
                        continue;
                    }
                    for rel in arr.as_array().into_iter().flatten().filter_map(Value::as_str) {
                        if !q.is_empty()
                            && !rel.to_lowercase().contains(&q)
                            && !ver.to_lowercase().contains(&q)
                            && !vw.to_lowercase().contains(&q)
                        {
                            continue;
                        }
                        files.push(json!({
                            "view": vw,
                            "version": ver,
                            "path": rel,
                            "key": format!("{vw}:{ver}:{rel}"),
                        }));
                    }
                }
            }
        }

        let total = files.len();
        let total_pages = (total + page_size - 1).max(1) / page_size;
        let clamped_page = page.min(total_pages);
        let start = (clamped_page - 1).saturating_mul(page_size).min(total);
        let end = (start + page_size).min(total);
        let page_slice = files[start..end].to_vec();

        // Report metadata if fixed dry-run report already exists
        let fixed_json = folder.join("log").join(qor_application::DRY_RUN_REPORT_JSON);
        let existing_report = if fixed_json.is_file() && !is_symlink(&fixed_json) {
            read_json_readonly(&fixed_json, None).ok().map(|rep| {
                json!({
                    "exists": true,
                    "run_at": rep.get("run_at").cloned().unwrap_or(Value::Null),
                    "business_ip": rep.get("business_ip").cloned().unwrap_or(Value::Null),
                    "selected_count": rep.get("selected_files").and_then(Value::as_array).map(Vec::len).unwrap_or(0),
                    "summary": rep.get("summary").cloned().unwrap_or(Value::Null),
                    "view_url": format!("/path/dry-run/report?vendor={vendor}&library={library}"),
                    "download_html_url": format!("/api/v1/libraries/{vendor}/{library}/dry-run/report.html?download=1"),
                    "download_json_url": format!("/api/v1/libraries/{vendor}/{library}/dry-run/report?download=1"),
                })
            })
        } else {
            None
        };

        Ok(json!({
            "ok": true,
            "vendor": vendor,
            "library": library,
            "versions": versions,
            "views": views_set.into_iter().collect::<Vec<_>>(),
            "total": total,
            "page": clamped_page,
            "page_size": page_size,
            "total_pages": total_pages,
            "has_prev": clamped_page > 1,
            "has_next": clamped_page < total_pages,
            "files": page_slice,
            "existing_report": existing_report,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

#[derive(Debug, Default, Deserialize)]
pub struct DryRunCheckRequest {
    #[serde(default)]
    pub files: Vec<qor_application::DryRunFileChoice>,
    #[serde(default)]
    pub baseline_files: Vec<qor_application::DryRunFileChoice>,
    #[serde(default)]
    pub baseline: Option<String>,
    #[serde(default, alias = "ip")]
    pub business_ip: Option<String>,
    #[serde(default)]
    pub plugins: Vec<String>,
}

/// Standalone Dry-Run Compare & Auto-Rule Inference Workbench page (`/path/dry-run`).
pub async fn dry_run_workbench_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let templates = Arc::clone(&state.templates);
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let libs = discover_libraries(&work);
        let req_v = params.get("vendor").cloned().unwrap_or_default();
        let req_l = params.get("library").cloned().unwrap_or_default();
        let (vendor, library) = if !req_v.is_empty() && !req_l.is_empty() {
            (req_v, req_l)
        } else if let Some((v, l, _)) = libs.first() {
            (v.clone(), l.clone())
        } else {
            (String::new(), String::new())
        };
        let ip = params.get("ip").filter(|s| !s.trim().is_empty()).cloned();
        let mut ctx = common_context(&work, &csrf, &vendor, &library)?;
        let mut revisions: Vec<Value> = Vec::new();
        if !vendor.is_empty() && !library.is_empty() {
            if let Ok(folder) = library_folder(&work, &vendor, &library) {
                let hist = load_effective_history(&folder, &library, ip.as_deref()).unwrap_or_default();
                for (_, _, ev) in hist.iter().rev() {
                    revisions.push(json!({
                        "revision": ev.get("revision").and_then(Value::as_str).unwrap_or(""),
                        "source_version": infer_effective_source_version(ev),
                    }));
                }
            }
        }
        ctx.insert("vendor".into(), json!(vendor));
        ctx.insert("library".into(), json!(library));
        ctx.insert("business_ip".into(), json!(ip));
        ctx.insert("dry_run_revisions".into(), Value::Array(revisions));
        templates.render(
            "path_dry_run.html",
            RequestContext {
                endpoint: "dry_run_workbench_page".to_string(),
                args: params,
            },
            ctx,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

/// Real-time auto rule inference preview (`POST /api/v1/libraries/{v}/{l}/dry-run/infer`).
pub async fn api_dry_run_infer_post(
    Json(body): Json<DryRunCheckRequest>,
) -> Json<Value> {
    Json(qor_application::infer_dry_run_rules(
        &body.files,
        &body.baseline_files,
        body.baseline.as_deref(),
    ))
}

pub async fn api_dry_run_check_post(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
    Json(body): Json<DryRunCheckRequest>,
) -> Result<Json<Value>> {
    if body.files.is_empty() {
        return Err(WorkbenchError::BadRequest(
            "Dry-Run 检查至少需要勾选 1 个文件".to_string(),
        ));
    }
    let work = state.work_root.clone();
    let files = body.files;
    let baseline_files = body.baseline_files;
    let baseline = body
        .baseline
        .filter(|s| !s.trim().is_empty() && s.trim() != "__none__");
    let business_ip = body.business_ip.filter(|s| !s.trim().is_empty());
    let plugins = body.plugins;
    let scope = format!("dry_run:{vendor}/{library}");
    let total_sel = files.len() + baseline_files.len();
    let label = format!("Dry-Run 自动规则对比试检（{} 个文件）· {vendor}/{library}", total_sel);

    let rec = state
        .jobs
        .submit_blocking_with_progress("dry_run_check", &scope, &label, move |_tok, prog| {
            prog.update(
                "parse",
                Some(20),
                0,
                total_sel,
                format!("正在自动识别规则并解析所选 {total_sel} 个文件（Dry-Run 模式，不改写有效版与历史）…"),
            );
            let mut res = qor_application::run_dry_run_check(&qor_application::DryRunCheckOptions {
                work: work.clone(),
                vendor: vendor.clone(),
                library: library.clone(),
                files: files.clone(),
                baseline_files: baseline_files.clone(),
                baseline,
                business_ip,
                plugins,
                external_plugins: Vec::new(),
                max_workers: qor_application::default_compute_workers(),
                allow_pg: true,
            })
            .map_err(|e| e.to_string())?;

            prog.update("render", Some(85), files.len(), files.len(), "正在生成固定离线 HTML 试检报告（默认覆盖）…");
            let vm = qor_reporting::build_report_viewmodel(&res["report"], None);
            if let Ok(html) = qor_reporting::render_offline_html(&vm) {
                if let Ok(folder) = library_folder(&work, &vendor, &library) {
                    let html_path = folder.join("log").join(qor_application::DRY_RUN_REPORT_HTML);
                    let _ = fs::write(&html_path, html);
                }
            }
            let view_url = format!("/path/dry-run/report?vendor={vendor}&library={library}");
            let dl_html = format!("/api/v1/libraries/{vendor}/{library}/dry-run/report.html?download=1");
            let dl_json = format!("/api/v1/libraries/{vendor}/{library}/dry-run/report?download=1");
            if let Some(obj) = res.as_object_mut() {
                obj.insert("report_url".into(), json!(view_url));
                obj.insert("download_html_url".into(), json!(dl_html));
                obj.insert("download_json_url".into(), json!(dl_json));
            }
            Ok(res)
        })?;
    Ok(Json(serde_json::to_value(rec)?))
}

pub async fn api_dry_run_report_json_get(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Response> {
    let download = params
        .get("download")
        .map(|s| matches!(s.as_str(), "1" | "true"))
        .unwrap_or(false);
    let work = state.work_root.clone();
    let lib_c = library.clone();
    let bytes = tokio::task::spawn_blocking(move || -> Result<Vec<u8>> {
        let folder = library_folder(&work, &vendor, &lib_c)?;
        let p = folder.join("log").join(qor_application::DRY_RUN_REPORT_JSON);
        if !p.is_file() || is_symlink(&p) {
            return Err(WorkbenchError::NotFound(
                "尚未生成 Dry-Run 固定报告，请先执行一次 Dry-Run 试检".to_string(),
            ));
        }
        Ok(fs::read(&p)?)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;

    let mut resp = Response::new(axum::body::Body::from(bytes));
    resp.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("application/json; charset=utf-8"),
    );
    if download {
        if let Ok(hv) = HeaderValue::from_str(&format!(
            "attachment; filename=\"{library}__dry_run_check.json\""
        )) {
            resp.headers_mut().insert(header::CONTENT_DISPOSITION, hv);
        }
    }
    Ok(resp)
}

pub async fn api_dry_run_report_html_get(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Response> {
    let download = params
        .get("download")
        .map(|s| matches!(s.as_str(), "1" | "true"))
        .unwrap_or(false);
    let work = state.work_root.clone();
    let lib_c = library.clone();
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let folder = library_folder(&work, &vendor, &lib_c)?;
        let html_p = folder.join("log").join(qor_application::DRY_RUN_REPORT_HTML);
        if html_p.is_file() && !is_symlink(&html_p) {
            return Ok(fs::read_to_string(&html_p)?);
        }
        let json_p = folder.join("log").join(qor_application::DRY_RUN_REPORT_JSON);
        if !json_p.is_file() || is_symlink(&json_p) {
            return Err(WorkbenchError::NotFound(
                "尚未生成 Dry-Run 固定报告，请先执行一次 Dry-Run 试检".to_string(),
            ));
        }
        let rep = read_json_readonly(&json_p, None)?;
        let vm = qor_reporting::build_report_viewmodel(&rep, None);
        let rendered = qor_reporting::render_offline_html(&vm)?;
        let _ = fs::write(&html_p, &rendered);
        Ok(rendered)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;

    let mut resp = Response::new(axum::body::Body::from(html));
    resp.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("text/html; charset=utf-8"),
    );
    if download {
        if let Ok(hv) = HeaderValue::from_str(&format!(
            "attachment; filename=\"{library}__dry_run_check.html\""
        )) {
            resp.headers_mut().insert(header::CONTENT_DISPOSITION, hv);
        }
    }
    Ok(resp)
}

/// Dedicated standalone Dry-Run Report viewer (`/path/dry-run/report?vendor=...&library=...`),
/// completely separated from official `/path/check/view` reports.
pub async fn dry_run_report_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let vendor = params.get("vendor").cloned().unwrap_or_default();
    let library = params.get("library").cloned().unwrap_or_default();
    if vendor.trim().is_empty() || library.trim().is_empty() {
        return Err(WorkbenchError::BadRequest(
            "缺少 vendor 或 library 参数".to_string(),
        ));
    }
    let work = state.work_root.clone();
    let v_c = vendor.clone();
    let l_c = library.clone();
    let raw_html = tokio::task::spawn_blocking(move || -> Result<String> {
        let folder = library_folder(&work, &v_c, &l_c)?;
        let html_p = folder.join("log").join(qor_application::DRY_RUN_REPORT_HTML);
        if html_p.is_file() && !is_symlink(&html_p) {
            return Ok(fs::read_to_string(&html_p)?);
        }
        let json_p = folder.join("log").join(qor_application::DRY_RUN_REPORT_JSON);
        if !json_p.is_file() || is_symlink(&json_p) {
            return Err(WorkbenchError::NotFound(
                "尚未生成 Dry-Run 固定报告，请先在独立 Dry-Run 工作台执行一次试检".to_string(),
            ));
        }
        let rep = read_json_readonly(&json_p, None)?;
        let vm = qor_reporting::build_report_viewmodel(&rep, None);
        let rendered = qor_reporting::render_offline_html(&vm)?;
        let _ = fs::write(&html_p, &rendered);
        Ok(rendered)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;

    let banner = format!(
        r#"<div style="position:sticky;top:0;z-index:999;background:#0f172a;color:#f8fafc;padding:10px 18px;display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;border-bottom:2px solid #f59e0b;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;font-size:13px">
  <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
    <span style="background:#f59e0b;color:#0f172a;font-weight:800;padding:2px 8px;border-radius:999px;font-size:11px">DRY-RUN 独立试检报告</span>
    <strong>{vendor} / {library}</strong>
    <span style="color:#94a3b8;font-size:12px">固定覆盖路径 · 与正式库 CheckResult / 签核完全隔离</span>
  </div>
  <div style="display:flex;align-items:center;gap:8px">
    <a href="/path/dry-run?vendor={vendor}&library={library}" style="color:#5eead4;text-decoration:none;border:1px solid rgba(94,234,212,.4);padding:4px 10px;border-radius:6px;font-weight:600">← 返回 Dry-Run 工作台</a>
    <a href="/api/v1/libraries/{vendor}/{library}/dry-run/report.html?download=1" style="color:#fff;background:#0f766e;text-decoration:none;padding:4px 10px;border-radius:6px;font-weight:600">下载离线 HTML</a>
    <a href="/api/v1/libraries/{vendor}/{library}/dry-run/report?download=1" style="color:#e2e8f0;text-decoration:none;border:1px solid rgba(255,255,255,.25);padding:4px 10px;border-radius:6px">下载 JSON</a>
  </div>
</div>"#
    );
    let injected = if let Some(pos) = raw_html.find("<body") {
        if let Some(gt) = raw_html[pos..].find('>') {
            let split = pos + gt + 1;
            format!("{}{banner}{}", &raw_html[..split], &raw_html[split..])
        } else {
            format!("{banner}{raw_html}")
        }
    } else {
        format!("{banner}{raw_html}")
    };
    Ok(Html(injected))
}
