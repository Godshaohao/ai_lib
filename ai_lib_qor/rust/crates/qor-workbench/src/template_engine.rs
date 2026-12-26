//! Flask-compatible MiniJinja 2 template engine that loads and renders the original
//! `src/ai_lib_qor/workbench/templates/` and `src/ai_lib_qor/reporting/web_fragments/`
//! HTML templates directly in Rust without modifying the original template files.

use crate::error::{Result, WorkbenchError};
use minijinja::value::{Enumerator, Kwargs, Object, ObjectRepr};
use minijinja::{AutoEscape, Environment, Error as MjError, ErrorKind, State, Value};
use qor_checks::builtin_plugins;
use std::collections::BTreeMap;
use std::fmt;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

// ---------------------------------------------------------------------------
// Mutable Jinja2-compatible containers for `namespace()` and local list `.append()`
// ---------------------------------------------------------------------------

#[derive(Debug, Default)]
struct MutList {
    items: Mutex<Vec<Value>>,
}

impl MutList {
    fn from_values(v: Vec<Value>) -> Value {
        Value::from_object(Self {
            items: Mutex::new(v),
        })
    }
}

impl Object for MutList {
    fn repr(self: &Arc<Self>) -> ObjectRepr {
        ObjectRepr::Seq
    }

    fn get_value(self: &Arc<Self>, key: &Value) -> Option<Value> {
        let idx = key.as_i64()?;
        let guard = self.items.lock().unwrap();
        let len = guard.len() as i64;
        let real = if idx < 0 { len + idx } else { idx };
        if real < 0 || real >= len {
            None
        } else {
            guard.get(real as usize).cloned()
        }
    }

    fn enumerate(self: &Arc<Self>) -> Enumerator {
        let len = self.items.lock().unwrap().len();
        Enumerator::Seq(len)
    }

    fn call_method(
        self: &Arc<Self>,
        _state: &State,
        name: &str,
        args: &[Value],
    ) -> std::result::Result<Value, MjError> {
        match name {
            "append" => {
                if let Some(v) = args.first() {
                    self.items.lock().unwrap().push(v.clone());
                }
                Ok(Value::from(()))
            }
            "extend" => {
                if let Some(seq) = args.first() {
                    if let Ok(iter) = seq.try_iter() {
                        let mut guard = self.items.lock().unwrap();
                        for item in iter {
                            guard.push(item);
                        }
                    }
                }
                Ok(Value::from(()))
            }
            _ => Err(MjError::from(ErrorKind::UnknownMethod)),
        }
    }
}

#[derive(Debug, Default)]
struct MutDict {
    map: Mutex<BTreeMap<String, Value>>,
}

impl MutDict {
    fn from_value(v: &Value) -> Value {
        let mut map = BTreeMap::new();
        if let Ok(iter) = v.try_iter() {
            for k in iter {
                if let Ok(val) = v.get_item(&k) {
                    map.insert(k.to_string(), wrap_mutable(val));
                }
            }
        }
        Value::from_object(Self {
            map: Mutex::new(map),
        })
    }
}

impl Object for MutDict {
    fn repr(self: &Arc<Self>) -> ObjectRepr {
        ObjectRepr::Map
    }

    fn get_value(self: &Arc<Self>, key: &Value) -> Option<Value> {
        let k = key.as_str()?;
        self.map.lock().unwrap().get(k).cloned()
    }

    fn enumerate(self: &Arc<Self>) -> Enumerator {
        let keys: Vec<Value> = self
            .map
            .lock()
            .unwrap()
            .keys()
            .cloned()
            .map(Value::from)
            .collect();
        Enumerator::Values(keys)
    }

    fn call_method(
        self: &Arc<Self>,
        _state: &State,
        name: &str,
        args: &[Value],
    ) -> std::result::Result<Value, MjError> {
        match name {
            "get" => {
                let k = args.first().map(|v| v.to_string()).unwrap_or_default();
                let default = args.get(1).cloned().unwrap_or(Value::from(()));
                Ok(self.map.lock().unwrap().get(&k).cloned().unwrap_or(default))
            }
            "items" => {
                let pairs: Vec<Value> = self
                    .map
                    .lock()
                    .unwrap()
                    .iter()
                    .map(|(k, v)| Value::from(vec![Value::from(k.clone()), v.clone()]))
                    .collect();
                Ok(Value::from(pairs))
            }
            "keys" => {
                let ks: Vec<Value> = self
                    .map
                    .lock()
                    .unwrap()
                    .keys()
                    .cloned()
                    .map(Value::from)
                    .collect();
                Ok(Value::from(ks))
            }
            "values" => {
                let vs: Vec<Value> = self.map.lock().unwrap().values().cloned().collect();
                Ok(Value::from(vs))
            }
            "update" => {
                if let Some(other) = args.first() {
                    if let Ok(iter) = other.try_iter() {
                        let mut guard = self.map.lock().unwrap();
                        for k in iter {
                            if let Ok(v) = other.get_item(&k) {
                                guard.insert(k.to_string(), v);
                            }
                        }
                    }
                }
                Ok(Value::from(()))
            }
            _ => Err(MjError::from(ErrorKind::UnknownMethod)),
        }
    }
}

fn wrap_mutable(v: Value) -> Value {
    match v.kind() {
        minijinja::value::ValueKind::Map => MutDict::from_value(&v),
        minijinja::value::ValueKind::Seq => {
            let items: Vec<Value> = v
                .try_iter()
                .map(|it| it.map(wrap_mutable).collect())
                .unwrap_or_default();
            MutList::from_values(items)
        }
        _ => v,
    }
}

fn fn_namespace(kwargs: Kwargs) -> std::result::Result<Value, MjError> {
    // Use minijinja's built-in namespace so `{% set ns.field = ... %}` works,
    // while wrapping any dict/list initial values in `MutDict`/`MutList`!
    let mut wrapped = BTreeMap::new();
    for key in kwargs.args() {
        let val: Value = kwargs.get(key)?;
        wrapped.insert(key.to_string(), wrap_mutable(val));
    }
    minijinja::functions::namespace(Some(Value::from(wrapped)))
}

/// Jinja2-compatible `sum(attribute=..., start=0)` filter.
fn filter_sum(seq: Value, kwargs: Kwargs) -> std::result::Result<Value, MjError> {
    let attr: Option<String> = kwargs.get("attribute")?;
    let start: Option<Value> = kwargs.get("start")?;
    let mut total: i64 = start.as_ref().and_then(|v| v.as_i64()).unwrap_or(0);
    let mut total_f: f64 = total as f64;
    let mut is_float = false;

    if let Ok(iter) = seq.try_iter() {
        for item in iter {
            let v = if let Some(ref a) = attr {
                item.get_attr(a).unwrap_or(Value::from(0))
            } else {
                item
            };
            if let Some(i) = v.as_i64() {
                total += i;
                total_f += i as f64;
            } else if let Ok(f) = v.to_string().parse::<f64>() {
                is_float = true;
                total_f += f;
            }
        }
    }
    if is_float {
        Ok(Value::from(total_f))
    } else {
        Ok(Value::from(total))
    }
}

// ---------------------------------------------------------------------------
// Flask-compatible `request` object (`request.endpoint` + `request.args.get(...)`)
// ---------------------------------------------------------------------------

#[derive(Debug, Clone)]
struct RequestArgs {
    params: BTreeMap<String, String>,
}

impl Object for RequestArgs {
    fn repr(self: &Arc<Self>) -> ObjectRepr {
        ObjectRepr::Map
    }

    fn get_value(self: &Arc<Self>, key: &Value) -> Option<Value> {
        let k = key.as_str()?;
        self.params.get(k).cloned().map(Value::from)
    }

    fn enumerate(self: &Arc<Self>) -> Enumerator {
        let keys: Vec<Value> = self.params.keys().cloned().map(Value::from).collect();
        Enumerator::Values(keys)
    }

    fn call_method(
        self: &Arc<Self>,
        _state: &State,
        name: &str,
        args: &[Value],
    ) -> std::result::Result<Value, MjError> {
        match name {
            "get" => {
                let k = args.first().map(|v| v.to_string()).unwrap_or_default();
                let default = args.get(1).cloned().unwrap_or(Value::from(()));
                Ok(self
                    .params
                    .get(&k)
                    .cloned()
                    .map(Value::from)
                    .unwrap_or(default))
            }
            "items" => {
                let pairs: Vec<Value> = self
                    .params
                    .iter()
                    .map(|(k, v)| Value::from(vec![Value::from(k.clone()), Value::from(v.clone())]))
                    .collect();
                Ok(Value::from(pairs))
            }
            _ => Err(MjError::from(ErrorKind::UnknownMethod)),
        }
    }
}

#[derive(Debug, Clone)]
pub struct RequestContext {
    pub endpoint: String,
    pub args: BTreeMap<String, String>,
}

impl Object for RequestContext {
    fn repr(self: &Arc<Self>) -> ObjectRepr {
        ObjectRepr::Map
    }

    fn get_value(self: &Arc<Self>, key: &Value) -> Option<Value> {
        match key.as_str()? {
            "endpoint" => Some(Value::from(self.endpoint.clone())),
            "args" => Some(Value::from_object(RequestArgs {
                params: self.args.clone(),
            })),
            _ => None,
        }
    }

    fn enumerate(self: &Arc<Self>) -> Enumerator {
        Enumerator::Str(&["endpoint", "args"])
    }
}

// ---------------------------------------------------------------------------
// Flask-compatible `url_for(endpoint, **kwargs)`
// ---------------------------------------------------------------------------

fn percent_encode(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for b in s.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' | b'/' => {
                out.push(b as char);
            }
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

fn percent_encode_query(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for b in s.bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(b as char);
            }
            _ => out.push_str(&format!("%{b:02X}")),
        }
    }
    out
}

fn fn_url_for(endpoint: String, kwargs: Kwargs) -> std::result::Result<String, MjError> {
    let mut params: BTreeMap<String, String> = BTreeMap::new();
    for key in kwargs.args() {
        let val: Value = kwargs.get(key)?;
        if !val.is_undefined() && !val.is_none() {
            params.insert(key.to_string(), val.to_string());
        }
    }

    let base = match endpoint.as_str() {
        "static" => {
            let fn_arg = params.remove("filename").unwrap_or_default();
            format!("/static/{}", percent_encode(&fn_arg))
        }
        "shared_assets" => {
            let fn_arg = params.remove("filename").unwrap_or_default();
            format!("/shared-assets/{}", percent_encode(&fn_arg))
        }
        "static_portal_serve" => {
            let rel = params.remove("rel_path").unwrap_or_default();
            format!("/portal/{}", percent_encode(&rel))
        }
        "overview" => "/".to_string(),
        "overview_export_excel" => "/path/overview/export.xlsx".to_string(),
        "library_page" => "/path/library".to_string(),
        "index_page" => "/path/index".to_string(),
        "help_page" => "/path/help".to_string(),
        "dry_run_workbench_page" => "/path/dry-run".to_string(),
        "knowledge_base_page" => "/path/knowledge".to_string(),
        "agent_page" => "/agent".to_string(),
        "system_ops_page" => "/system".to_string(),
        "formal_portal_page" => "/path/formal".to_string(),
        "formal_library_page" => "/path/formal/library".to_string(),
        "formal_catalog_excel_download" => "/path/formal/catalog.xlsx".to_string(),
        "formal_filelist_download" => "/path/formal/filelist.txt".to_string(),
        "formal_check_view_page" => "/path/formal/check/view".to_string(),
        "formal_check_export_html" => "/path/formal/check/export.html".to_string(),
        "check_view_page" => "/path/check/view".to_string(),
        "check_export_html" => "/path/check/export.html".to_string(),
        "overall_view_page" => "/path/overall/view".to_string(),
        "overall_export_html" => "/path/overall/export.html".to_string(),
        "facts_view_page" => "/path/facts/view".to_string(),
        "facts_compare_page" => "/path/facts/compare".to_string(),
        "facts_download" => "/path/facts/download".to_string(),
        "artifact" => "/path/artifact".to_string(),
        // Actions
        "refresh_layer" | "update" => "/path/refresh".to_string(),
        "partition_action" => "/path/partition".to_string(),
        "check" => "/path/check".to_string(),
        "facts" => "/path/facts".to_string(),
        "effective_preview" => "/path/effective/preview".to_string(),
        "effective_apply" => "/path/effective/apply".to_string(),
        "acceptance_action" => "/path/acceptance".to_string(),
        "unadopted_ignore_action" => "/path/unadopted/ignore".to_string(),
        "run_formal_stage_check_action" => "/path/formal/check/stage".to_string(),
        // APIs
        "api_overview" => "/api/v1/overview".to_string(),
        "api_portal_status" => "/api/v1/portal/status".to_string(),
        "api_portal_sync" => "/api/v1/portal/sync".to_string(),
        "api_library_members" => "/api/v1/library/members".to_string(),
        "api_check_files" => "/api/v1/check/files".to_string(),
        "api_check_changes" => "/api/v1/check/changes".to_string(),
        "api_check_macros" => "/api/v1/check/macros".to_string(),
        "api_catalog_summary" => "/api/v1/catalog/summary".to_string(),
        "api_catalog_check_items" => "/api/v1/catalog/check-items".to_string(),
        "api_catalog_changes" => "/api/v1/catalog/changes".to_string(),
        "api_catalog_objects" => "/api/v1/catalog/objects".to_string(),
        "api_catalog_corners" => "/api/v1/catalog/corners".to_string(),
        "api_catalog_rebuild" => "/api/v1/catalog/rebuild".to_string(),
        "api_formal_assets" => "/api/v1/formal/assets".to_string(),
        "api_formal_settings" => "/api/v1/formal/settings".to_string(),
        "api_job_check" => "/api/v1/jobs/check".to_string(),
        "api_job_refresh" => "/api/v1/jobs/refresh".to_string(),
        "api_pvt_inventory_get" => "/api/v1/pvt-inventory".to_string(),
        "api_script_export" => "/api/v1/scripts/export".to_string(),
        "api_script_files" => "/api/v1/scripts/files".to_string(),
        other => format!("/{other}"),
    };

    let anchor = params.remove("_anchor");
    let full = if params.is_empty() {
        base
    } else {
        let query: Vec<String> = params
            .into_iter()
            .map(|(k, v)| format!("{}={}", percent_encode_query(&k), percent_encode_query(&v)))
            .collect();
        format!("{base}?{}", query.join("&"))
    };
    if let Some(a) = anchor {
        if !a.is_empty() {
            return Ok(format!("{full}#{a}"));
        }
    }
    Ok(full)
}

// ---------------------------------------------------------------------------
// Python method polyfills via `set_unknown_method_callback`
// ---------------------------------------------------------------------------

fn python_method_polyfill(
    _state: &State,
    value: &Value,
    method: &str,
    args: &[Value],
) -> std::result::Result<Value, MjError> {
    match value.kind() {
        minijinja::value::ValueKind::Map => match method {
            "get" => {
                let key = args.first().cloned().unwrap_or(Value::from(()));
                let default = args.get(1).cloned().unwrap_or(Value::from(()));
                match value.get_item(&key) {
                    Ok(v) if !v.is_undefined() => Ok(v),
                    _ => Ok(default),
                }
            }
            "items" => {
                let mut pairs = Vec::new();
                if let Ok(iter) = value.try_iter() {
                    for k in iter {
                        let v = value.get_item(&k).unwrap_or(Value::from(()));
                        pairs.push(Value::from(vec![k, v]));
                    }
                }
                Ok(Value::from(pairs))
            }
            "keys" => {
                let keys: Vec<Value> = value
                    .try_iter()
                    .map(|it| it.collect())
                    .unwrap_or_default();
                Ok(Value::from(keys))
            }
            "values" => {
                let mut vals = Vec::new();
                if let Ok(iter) = value.try_iter() {
                    for k in iter {
                        vals.push(value.get_item(&k).unwrap_or(Value::from(())));
                    }
                }
                Ok(Value::from(vals))
            }
            "update" => Ok(Value::from(())),
            _ => Err(MjError::from(ErrorKind::UnknownMethod)),
        },
        minijinja::value::ValueKind::String => {
            let s = value.as_str().unwrap_or("");
            match method {
                "lower" => Ok(Value::from(s.to_lowercase())),
                "upper" => Ok(Value::from(s.to_uppercase())),
                "strip" => {
                    if let Some(chars) = args.first().and_then(|v| v.as_str()) {
                        let cs: Vec<char> = chars.chars().collect();
                        Ok(Value::from(s.trim_matches(cs.as_slice()).to_string()))
                    } else {
                        Ok(Value::from(s.trim().to_string()))
                    }
                }
                "rstrip" => {
                    if let Some(chars) = args.first().and_then(|v| v.as_str()) {
                        let cs: Vec<char> = chars.chars().collect();
                        Ok(Value::from(s.trim_end_matches(cs.as_slice()).to_string()))
                    } else {
                        Ok(Value::from(s.trim_end().to_string()))
                    }
                }
                "lstrip" => {
                    if let Some(chars) = args.first().and_then(|v| v.as_str()) {
                        let cs: Vec<char> = chars.chars().collect();
                        Ok(Value::from(s.trim_start_matches(cs.as_slice()).to_string()))
                    } else {
                        Ok(Value::from(s.trim_start().to_string()))
                    }
                }
                "rsplit" => {
                    let sep = args.first().and_then(|v| v.as_str()).unwrap_or(" ");
                    let maxsplit = args.get(1).and_then(|v| v.as_i64()).map(|n| n.max(0) as usize);
                    let mut parts: Vec<Value> = match maxsplit {
                        Some(n) => s.rsplitn(n + 1, sep).map(Value::from).collect(),
                        None => s.rsplit(sep).map(Value::from).collect(),
                    };
                    parts.reverse();
                    Ok(Value::from(parts))
                }
                "startswith" => {
                    let pfx = args.first().and_then(|v| v.as_str()).unwrap_or("");
                    Ok(Value::from(s.starts_with(pfx)))
                }
                "endswith" => {
                    let sfx = args.first().and_then(|v| v.as_str()).unwrap_or("");
                    Ok(Value::from(s.ends_with(sfx)))
                }
                "replace" => {
                    let old = args.first().and_then(|v| v.as_str()).unwrap_or("");
                    let new = args.get(1).and_then(|v| v.as_str()).unwrap_or("");
                    Ok(Value::from(s.replace(old, new)))
                }
                "split" => {
                    let parts: Vec<Value> = match args.first().and_then(|v| v.as_str()) {
                        Some(sep) => s.split(sep).map(Value::from).collect(),
                        None => s.split_whitespace().map(Value::from).collect(),
                    };
                    Ok(Value::from(parts))
                }
                _ => Err(MjError::from(ErrorKind::UnknownMethod)),
            }
        }
        minijinja::value::ValueKind::Seq => match method {
            "append" => Ok(Value::from(())),
            "replace" | "strip" | "rstrip" | "lstrip" | "lower" | "upper" => Ok(Value::from("")),
            _ => Err(MjError::from(ErrorKind::UnknownMethod)),
        },
        minijinja::value::ValueKind::Undefined | minijinja::value::ValueKind::None => match method {
            "get" => Ok(args.get(1).cloned().unwrap_or(Value::from(()))),
            "items" | "keys" | "values" => Ok(Value::from(Vec::<Value>::new())),
            "replace" | "strip" | "rstrip" | "lstrip" | "lower" | "upper" => Ok(Value::from("")),
            "startswith" | "endswith" => Ok(Value::from(false)),
            _ => Err(MjError::from(ErrorKind::UnknownMethod)),
        },
        _ => Err(MjError::from(ErrorKind::UnknownMethod)),
    }
}

// ---------------------------------------------------------------------------
// Flask custom filters & globals matching `path_app.py` and `path_plugins.py`
// ---------------------------------------------------------------------------

fn filter_actor_label(v: Value) -> String {
    let key = v.as_str().unwrap_or("").trim();
    match key {
        "web" => "页面操作",
        "web-async" => "页面触发",
        "web-auto" => "自动推进",
        "web-manual" => "手工操作",
        "automatic" => "自动推进",
        "local" => "本地执行",
        "cli" => "命令行",
        "" => "系统",
        other => other,
    }
    .to_string()
}

fn filter_run_state_label(v: Value) -> String {
    let key = v.as_str().unwrap_or("").trim();
    match key {
        "SUCCEEDED" => "已完成",
        "PARTIAL" => "部分完成",
        "FAILED" => "执行失败",
        "RUNNING" => "运行中",
        "NOT_CHECKED" => "尚未检查",
        "" => "未知",
        other => other,
    }
    .to_string()
}

fn filter_baseline_label(v: Value) -> String {
    if v.is_none() || v.is_undefined() {
        return "仅单版自检".to_string();
    }
    let s = v.to_string();
    match s.as_str() {
        "__prev_file__" => "按文件上一交付".to_string(),
        "" | "__none__" => "仅单版自检".to_string(),
        _ => s,
    }
}

fn filter_parse_status_label(v: Value) -> String {
    let key = v.as_str().unwrap_or("").trim();
    match key {
        "PARSED" => "已解析",
        "COMPLETE" => "完整解析",
        "PARTIAL" => "部分解析",
        "FAILED" => "解析失败",
        "NOT_CHECKED" => "未解析",
        "UNSUPPORTED" => "暂不支持",
        "SKIPPED" => "已跳过",
        "" => "未解析",
        other => other,
    }
    .to_string()
}

fn filter_acceptance_action_label(v: Value) -> String {
    let key = v.as_str().unwrap_or("").trim();
    match key {
        "ACCEPT" => "确认签核",
        "ROLLBACK" => "签核回退",
        "" => "签核变更",
        other => other,
    }
    .to_string()
}

fn filter_web_quality_label(v: Value) -> String {
    let s = v.as_str().unwrap_or("").trim();
    if s.is_empty() {
        return "尚未检查".to_string();
    }
    match s {
        "已覆盖范围通过" => "范围通过".to_string(),
        "未检查" => "尚未检查".to_string(),
        "记录损坏（Schema 无效）" => "报告格式损坏".to_string(),
        _ => s.replace("无结论", "无法判定"),
    }
}

fn filter_source_match_label(v: Value) -> String {
    let key = v.as_str().unwrap_or("").trim();
    match key {
        "MATCHED_RAW" => "已匹配 RAW",
        "UNVERIFIED" => "未核验",
        "UNRESOLVED" => "未解析",
        "BROKEN" => "软链失效",
        "" => "未核验",
        other => other,
    }
    .to_string()
}

fn filter_historical_content_label(v: Value) -> String {
    let key = v.as_str().unwrap_or("").trim();
    match key {
        "UNVERIFIED" => "未核验历史快照",
        "VERIFIED" => "已核验一致",
        "MATCH" => "历史内容一致",
        "CHANGED" | "MISMATCH" => "历史内容已变更",
        "" => "未核验历史快照",
        other => other,
    }
    .to_string()
}

fn filter_compact_parse_note(note: Value, status: Option<String>) -> String {
    let txt = note.as_str().unwrap_or("").trim();
    let st = status.unwrap_or_default().trim().to_uppercase();
    if txt.is_empty() {
        return String::new();
    }
    if st == "FAILED" {
        return txt.to_string();
    }
    if st == "PARSED" {
        if txt.contains("部分解析") || txt.to_uppercase().contains("PARTIAL") {
            return "部分解析".to_string();
        }
        return String::new();
    }
    if txt.contains("liberty_parse_filter") || txt.contains("抽样") {
        return "未入选".to_string();
    }
    if txt.contains("skip_parse_views") || txt.contains("跳过") {
        return "按策略跳过".to_string();
    }
    if txt.contains("暂不支持") || txt.contains("不支持") || st == "UNSUPPORTED" {
        return "暂不支持".to_string();
    }
    let chars: Vec<char> = txt.chars().collect();
    if chars.len() > 28 {
        format!("{}…", chars[..28].iter().collect::<String>())
    } else {
        txt.to_string()
    }
}

fn filter_rule_category_label(v: Value) -> String {
    let key = v.as_str().unwrap_or("").trim().to_uppercase();
    match key.as_str() {
        "MANIFEST" => "文件清单检查",
        "FACTS" => "内容解析检查",
        "DIFF" => "跨版本对比",
        "" => "内容解析检查",
        other => other,
    }
    .to_string()
}

fn canonical_rule_title(rule_id: &str, desc: &str) -> String {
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
        _ => {
            if !desc.trim().is_empty() {
                return desc.trim().to_string();
            }
            rule_id
        }
    }
    .to_string()
}

fn filter_short_rule_title(desc: Value, rule_id: Option<String>) -> String {
    let rid = rule_id.unwrap_or_default();
    let d = desc.as_str().unwrap_or("");
    canonical_rule_title(&rid, d)
}

fn filter_format(fmt_str: String, val: Value) -> String {
    if fmt_str.contains("%.0f") {
        let f = val.to_string().parse::<f64>().unwrap_or(0.0);
        return format!("{f:.0}");
    }
    if fmt_str.contains("%.1f") {
        let f = val.to_string().parse::<f64>().unwrap_or(0.0);
        return format!("{f:.1}");
    }
    if fmt_str.contains("%.2f") {
        let f = val.to_string().parse::<f64>().unwrap_or(0.0);
        return format!("{f:.2}");
    }
    fmt_str.replacen("%s", &val.to_string(), 1)
}

fn filter_length(v: Value) -> usize {
    if v.is_undefined() || v.is_none() {
        return 0;
    }
    v.len().unwrap_or(0)
}

fn filter_forceescape(val: Value) -> Value {
    let s = val.to_string();
    let escaped = s
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#39;");
    Value::from_safe_string(escaped)
}

fn filter_safe_json_for_script(val: Value) -> Value {
    let s = serde_json::to_string(&val).unwrap_or_else(|_| "null".to_string());
    let escaped = s
        .replace('<', "\\u003c")
        .replace('>', "\\u003e")
        .replace('&', "\\u0026");
    Value::from_safe_string(escaped)
}

fn diff_type_label_str(code: &str) -> &'static str {
    match code.trim().to_uppercase().as_str() {
        "MISSING_PIN" => "缺失引脚",
        "EXTRA_PIN" => "多出引脚",
        "DIRECTION_MISMATCH" => "引脚方向不一致",
        "PG_MISMATCH" => "电源地引脚不一致",
        "MISSING_MACRO" => "缺失 Macro",
        "ADDED_MACRO" => "新增 Macro",
        "REMOVED_MACRO" => "删除 Macro",
        "SIZE_CHANGED" => "Macro 尺寸变化",
        "ADDED_CELL" => "新增 Cell",
        "REMOVED_CELL" => "删除 Cell",
        "ADDED_PIN" => "新增引脚",
        "REMOVED_PIN" => "删除引脚",
        "VOLTAGE_CHANGED" => "电压变化",
        "TEMP_CHANGED" => "温度变化",
        "MISSING_DB" => "缺少对应 DB",
        "MISSING_LIB" => "缺少对应 LIB",
        "ADDED_CORNER" => "新增 Corner",
        "REMOVED_CORNER" => "删除 Corner",
        "VERSION_CONFLICT" => "跨版本软链冲突",
        "DUPLICATE_ALIAS" => "重复别名链接",
        "DUPLICATE_TARGET" => "重复链接冲突",
        "INFO" => "提示",
        _ => "",
    }
}

fn fn_diff_type_label(code: String, _kwargs: Kwargs) -> String {
    let zh = diff_type_label_str(&code);
    if zh.is_empty() {
        code
    } else {
        zh.to_string()
    }
}

fn fn_diff_type_css_class(code: String, _kwargs: Kwargs) -> String {
    match code.trim().to_uppercase().as_str() {
        "MISSING_PIN" | "DIRECTION_MISMATCH" | "PG_MISMATCH" | "MISSING_MACRO"
        | "REMOVED_MACRO" | "REMOVED_CELL" | "REMOVED_PIN" | "MISSING_DB" | "MISSING_LIB"
        | "REMOVED_CORNER" | "VERSION_CONFLICT" => "tag-failed",
        "INFO" | "ADDED_MACRO" | "ADDED_CELL" | "ADDED_PIN" | "ADDED_CORNER" => "tag-info",
        _ => "tag-warn",
    }
    .to_string()
}

fn fn_get_plugin_meta(name: String) -> Value {
    for p in builtin_plugins() {
        if p.name == name {
            return Value::from_serialize(&serde_json::json!({
                "name": p.name,
                "version": p.version,
                "title": p.title,
                "description": p.description,
                "required_views": p.required_views,
                "requires_baseline": p.requires_baseline,
                "category": p.category,
                "ui_hints": {},
            }));
        }
    }
    Value::from_serialize(&serde_json::json!({
        "name": name,
        "version": "1.0",
        "title": canonical_rule_title(&name, ""),
        "description": "",
        "required_views": [],
        "requires_baseline": false,
        "category": "FACTS",
        "ui_hints": {},
    }))
}

// ---------------------------------------------------------------------------
// Template Engine container
// ---------------------------------------------------------------------------

/// Preprocess tiny Python-specific list initializations in memory so `.append()` mutates across loops.
fn preprocess_jinja_compat(src: &str) -> String {
    src.replace("{% set _view_tip = [] %}", "{% set _view_tip = _mut_list() %}")
        .replace(
            "{% set active_nl_rels = [] %}",
            "{% set active_nl_rels = _mut_list() %}",
        )
        .replace(
            "{% set _lib_scopes = [] %}",
            "{% set _lib_scopes = _mut_list() %}",
        )
}

const EMBEDDED_TEMPLATES: &[(&str, &str)] = &[
    ("base.html", include_str!("../templates/base.html")),
    ("overview.html", include_str!("../templates/overview.html")),
    ("library.html", include_str!("../templates/library.html")),
    ("formal_portal.html", include_str!("../templates/formal_portal.html")),
    ("formal_library.html", include_str!("../templates/formal_library.html")),
    ("check_detail.html", include_str!("../templates/check_detail.html")),
    ("file_index.html", include_str!("../templates/file_index.html")),
    ("facts_view.html", include_str!("../templates/facts_view.html")),
    ("facts_compare.html", include_str!("../templates/facts_compare.html")),
    ("system_ops.html", include_str!("../templates/system_ops.html")),
    ("agent.html", include_str!("../templates/agent.html")),
    ("help.html", include_str!("../templates/help.html")),
];

pub struct TemplateEngine {
    templates_dir: Option<PathBuf>,
    fragments_dir: Option<PathBuf>,
    work_root: PathBuf,
    asset_version: String,
}

impl fmt::Debug for TemplateEngine {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("TemplateEngine")
            .field("templates_dir", &self.templates_dir)
            .field("fragments_dir", &self.fragments_dir)
            .finish()
    }
}

impl TemplateEngine {
    pub fn discover(
        work_root: PathBuf,
        templates_dir: Option<PathBuf>,
        fragments_dir: Option<PathBuf>,
        static_dir: Option<&Path>,
        shared_assets_dir: Option<&Path>,
    ) -> Self {
        let mut max_mtime = 1u64;
        for dir_opt in [static_dir, shared_assets_dir] {
            if let Some(d) = dir_opt {
                if let Ok(entries) = fs::read_dir(d) {
                    for e in entries.flatten() {
                        if let Ok(meta) = e.metadata() {
                            if let Ok(mt) = meta.modified() {
                                if let Ok(dur) = mt.duration_since(std::time::UNIX_EPOCH) {
                                    max_mtime = max_mtime.max(dur.as_secs());
                                }
                            }
                        }
                    }
                }
            }
        }
        Self {
            templates_dir,
            fragments_dir,
            work_root,
            asset_version: max_mtime.to_string(),
        }
    }

    pub fn is_available(&self) -> bool {
        self.templates_dir
            .as_ref()
            .map(|d| d.join("path_base.html").is_file())
            .unwrap_or(false)
    }

    pub fn asset_version(&self) -> &str {
        &self.asset_version
    }

    fn build_env(&self) -> Result<Environment<'static>> {
        let mut env = Environment::new();
        env.set_undefined_behavior(minijinja::UndefinedBehavior::Chainable);
        env.set_auto_escape_callback(|name| {
            if name.ends_with(".html") || name.ends_with(".htm") {
                AutoEscape::Html
            } else {
                AutoEscape::None
            }
        });
        env.set_unknown_method_callback(python_method_polyfill);

        let tdir = self.templates_dir.clone();
        let fdir = self.fragments_dir.clone();
        let v2_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("templates_v2");
        env.set_loader(move |name: &str| -> std::result::Result<Option<String>, MjError> {
            // 1. Rust-owned evolved copy of the full 29-template workbench (`templates_v2/`)
            let v2_cand = v2_dir.join(name);
            if v2_cand.is_file() {
                let raw = fs::read_to_string(&v2_cand).map_err(|e| {
                    MjError::new(ErrorKind::InvalidOperation, format!("read {name}: {e}"))
                })?;
                return Ok(Some(preprocess_jinja_compat(&raw)));
            }
            // 2. Embedded Rust-only templates (`agent.html`, `system_ops.html`, etc.)
            for (ename, src) in EMBEDDED_TEMPLATES {
                if *ename == name {
                    return Ok(Some((*src).to_string()));
                }
            }
            // 3. Fallback to repo Python templates/fragments
            let candidates = [tdir.as_ref(), fdir.as_ref()];
            for base_opt in candidates {
                let Some(base) = base_opt else { continue };
                let p = base.join(name);
                if p.is_file() {
                    let raw = fs::read_to_string(&p).map_err(|e| {
                        MjError::new(ErrorKind::InvalidOperation, format!("read {name}: {e}"))
                    })?;
                    return Ok(Some(preprocess_jinja_compat(&raw)));
                }
            }
            Ok(None)
        });

        let work_prefix = format!("{}/libraries/", self.work_root.to_string_lossy());
        env.add_filter("clean_warning", move |v: Value| -> String {
            let s = v.to_string();
            s.replace(&work_prefix, "")
        });
        env.add_filter("actor_label", filter_actor_label);
        env.add_filter("run_state_label", filter_run_state_label);
        env.add_filter("baseline_label", filter_baseline_label);
        env.add_filter("parse_status_label", filter_parse_status_label);
        env.add_filter("acceptance_action_label", filter_acceptance_action_label);
        env.add_filter("web_quality_label", filter_web_quality_label);
        env.add_filter("source_match_label", filter_source_match_label);
        env.add_filter("historical_content_label", filter_historical_content_label);
        env.add_filter("compact_parse_note", filter_compact_parse_note);
        env.add_filter("rule_category_label", filter_rule_category_label);
        env.add_filter("short_rule_title", filter_short_rule_title);
        env.add_filter("format", filter_format);
        env.add_filter("forceescape", filter_forceescape);
        env.add_filter("length", filter_length);
        env.add_filter("count", filter_length);
        env.add_filter("safe_json_for_script", filter_safe_json_for_script);
        env.add_filter("sum", filter_sum);

        env.add_function("url_for", fn_url_for);
        env.add_function("namespace", fn_namespace);
        env.add_function("_mut_list", || MutList::from_values(Vec::new()));
        env.add_function("diff_type_label", fn_diff_type_label);
        env.add_function("diff_type_css_class", fn_diff_type_css_class);
        env.add_function("get_plugin_meta", fn_get_plugin_meta);
        env.add_global(
            "RULE_CATEGORY_ZH",
            Value::from_serialize(&serde_json::json!({
                "MANIFEST": "文件清单检查",
                "FACTS": "内容解析检查",
                "DIFF": "跨版本对比",
            })),
        );
        env.add_global(
            "PLUGIN_DIFF_TYPE_ZH",
            Value::from_serialize(&serde_json::json!({
                "MISSING_PIN": "缺失引脚",
                "EXTRA_PIN": "多出引脚",
                "DIRECTION_MISMATCH": "引脚方向不一致",
                "PG_MISMATCH": "电源地引脚不一致",
                "MISSING_MACRO": "缺失 Macro",
                "ADDED_MACRO": "新增 Macro",
                "REMOVED_MACRO": "删除 Macro",
                "SIZE_CHANGED": "Macro 尺寸变化",
                "ADDED_CELL": "新增 Cell",
                "REMOVED_CELL": "删除 Cell",
                "MISSING_DB": "缺少对应 DB",
                "MISSING_LIB": "缺少对应 LIB",
                "ADDED_CORNER": "新增 Corner",
                "REMOVED_CORNER": "删除 Corner",
                "VERSION_CONFLICT": "跨版本软链冲突",
                "INFO": "提示",
            })),
        );
        Ok(env)
    }

    pub fn render(
        &self,
        template_name: &str,
        req_ctx: RequestContext,
        mut context: serde_json::Map<String, serde_json::Value>,
    ) -> Result<String> {
        let env = self.build_env()?;
        let tmpl = env.get_template(template_name).map_err(|e| {
            WorkbenchError::Internal(format!("load template {template_name}: {e:#}"))
        })?;

        context.insert(
            "asset_version".to_string(),
            serde_json::Value::String(self.asset_version.clone()),
        );

        let mut mj_map = BTreeMap::new();
        for (k, v) in context {
            mj_map.insert(k, Value::from_serialize(&v));
        }
        mj_map.insert("request".to_string(), Value::from_object(req_ctx));

        tmpl.render(Value::from(mj_map)).map_err(|e| {
            let mut msg = format!("render template {template_name}: {e}");
            let mut src = std::error::Error::source(&e);
            while let Some(cause) = src {
                msg.push_str(&format!(" | caused by: {cause}"));
                src = cause.source();
            }
            WorkbenchError::Internal(msg)
        })
    }
}
