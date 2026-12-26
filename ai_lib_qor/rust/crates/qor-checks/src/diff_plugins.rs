//! Built-in diff and manifest QoR check plugins:
//! - `LEF_MACRO_DIFF`
//! - `LIBERTY_INTERFACE_DIFF` (with cross-corner finding deduplication)
//! - `VERILOG_PARTIAL_DIFF`
//! - `NETLIST_PARTIAL_DIFF`
//! - `LIB_DB_PAIRING`
//! - `PVT_RC_CORNER_DIFF`

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::path::Path;

use qor_sources::fnmatch::fnmatch;
use serde_json::{Map, Value, json};

use crate::path_context::extract_lib_db_context_key;
use crate::pvt_lexer::{build_corner_signature_map, format_voltage_float};
use crate::types::{CheckContext, PluginOutput};

fn breaking_verdict(has_breaking: bool, policy: &str) -> (&'static str, &'static str) {
    if has_breaking && policy == "fail" {
        ("FAIL", "ERROR")
    } else if has_breaking && policy == "warn" {
        ("INCONCLUSIVE", "WARNING")
    } else {
        ("PASS", "INFO")
    }
}

fn plugin_policy(ctx: &CheckContext<'_>, plugin: &str) -> String {
    ctx.plugin_params
        .get(plugin)
        .and_then(|v| v.get("breaking_change_policy"))
        .and_then(Value::as_str)
        .unwrap_or("info")
        .trim()
        .to_lowercase()
}

// ---------------------------------------------------------------------------
// 1. LEF_MACRO_DIFF
// ---------------------------------------------------------------------------

pub fn compare_lef_facts(old: &Value, new: &Value, old_id: &str, new_id: &str) -> Option<Vec<Value>> {
    let req = ["MACRO_NAME", "MACRO_SIZE", "PIN_NAME", "PIN_DIRECTION"];
    for f in [old, new] {
        if f.get("view").and_then(Value::as_str) != Some("LEF")
            || f.get("parse_status").and_then(Value::as_str) != Some("COMPLETE")
            || f.get("units").and_then(|u| u.get("distance")).and_then(Value::as_str) != Some("um")
        {
            return None;
        }
        let secs: BTreeSet<&str> = f
            .get("covered_sections")
            .and_then(Value::as_array)?
            .iter()
            .filter_map(Value::as_str)
            .collect();
        if !req.iter().all(|r| secs.contains(r)) {
            return None;
        }
    }

    let mut a: BTreeMap<String, &Value> = BTreeMap::new();
    for m in old.get("objects")?.get("macros")?.as_array()? {
        a.insert(m.get("name")?.as_str()?.to_string(), m);
    }
    let mut b: BTreeMap<String, &Value> = BTreeMap::new();
    for m in new.get("objects")?.get("macros")?.as_array()? {
        b.insert(m.get("name")?.as_str()?.to_string(), m);
    }

    let mut result = Vec::new();
    let all_names: BTreeSet<&String> = a.keys().chain(b.keys()).collect();
    for name in all_names {
        match (a.get(name), b.get(name)) {
            (Some(_), None) => result.push(json!({
                "object_type": "MACRO", "object_name": name, "attribute": "PRESENCE",
                "old_value": true, "new_value": false, "unit": null, "facts_refs": [old_id, new_id],
            })),
            (None, Some(_)) => result.push(json!({
                "object_type": "MACRO", "object_name": name, "attribute": "PRESENCE",
                "old_value": false, "new_value": true, "unit": null, "facts_refs": [old_id, new_id],
            })),
            (Some(ma), Some(mb)) => {
                if ma.get("size_um") != mb.get("size_um") {
                    result.push(json!({
                        "object_type": "MACRO", "object_name": name, "attribute": "SIZE",
                        "old_value": ma["size_um"], "new_value": mb["size_um"], "unit": "um",
                        "facts_refs": [old_id, new_id],
                    }));
                }
                let mut ap: BTreeMap<String, String> = BTreeMap::new();
                if let Some(arr) = ma.get("pins").and_then(Value::as_array) {
                    for p in arr {
                        if let (Some(pn), Some(pd)) = (
                            p.get("name").and_then(Value::as_str),
                            p.get("direction").and_then(Value::as_str),
                        ) {
                            ap.insert(pn.to_string(), pd.to_string());
                        }
                    }
                }
                let mut bp: BTreeMap<String, String> = BTreeMap::new();
                if let Some(arr) = mb.get("pins").and_then(Value::as_array) {
                    for p in arr {
                        if let (Some(pn), Some(pd)) = (
                            p.get("name").and_then(Value::as_str),
                            p.get("direction").and_then(Value::as_str),
                        ) {
                            bp.insert(pn.to_string(), pd.to_string());
                        }
                    }
                }
                let all_pins: BTreeSet<&String> = ap.keys().chain(bp.keys()).collect();
                for pin in all_pins {
                    match (ap.get(pin), bp.get(pin)) {
                        (Some(_), None) => result.push(json!({
                            "object_type": "PIN", "object_name": format!("{name}/{pin}"),
                            "attribute": "PRESENCE", "old_value": true, "new_value": false,
                            "unit": null, "facts_refs": [old_id, new_id],
                        })),
                        (None, Some(_)) => result.push(json!({
                            "object_type": "PIN", "object_name": format!("{name}/{pin}"),
                            "attribute": "PRESENCE", "old_value": false, "new_value": true,
                            "unit": null, "facts_refs": [old_id, new_id],
                        })),
                        (Some(da), Some(db)) if da.to_uppercase() != db.to_uppercase() => {
                            result.push(json!({
                                "object_type": "PIN", "object_name": format!("{name}/{pin}"),
                                "attribute": "DIRECTION", "old_value": da, "new_value": db,
                                "unit": null, "facts_refs": [old_id, new_id],
                            }));
                        }
                        _ => {}
                    }
                }
            }
            (None, None) => {}
        }
    }
    Some(result)
}

pub fn run_lef_macro_diff(ctx: &CheckContext<'_>) -> PluginOutput {
    let mut out = PluginOutput::default();
    let Some(obtain) = ctx.obtain_baseline else {
        return out;
    };

    for (key, loaded) in ctx.facts {
        if key.view != "LEF" {
            continue;
        }
        let Some(prev) = ctx.baseline.get(key) else {
            continue;
        };
        let old_rel = prev.rel_path.as_deref().unwrap_or(&key.path);
        match obtain("LEF", old_rel, prev) {
            Ok(old_loaded) => {
                let Some(diff) = compare_lef_facts(
                    &old_loaded.fact,
                    &loaded.fact,
                    &old_loaded.facts_id,
                    &loaded.facts_id,
                ) else {
                    out.checks.push(json!({
                        "check_id": "LEF_MACRO_DIFF",
                        "scope_file_keys": [key.path],
                        "result": "INCONCLUSIVE",
                        "coverage": "UNKNOWN",
                        "facts_refs": [loaded.facts_id],
                        "detail": "基线解析或比较失败: LEF 对比覆盖不足",
                    }));
                    continue;
                };
                let target_ver = ctx.target.get(key).map(|m| m.version.as_str()).unwrap_or("");
                let mut comp = json!({
                    "view": "LEF",
                    "path": key.path,
                    "baseline_version": prev.version,
                    "version": target_ver,
                    "content_status": if diff.is_empty() { "CURRENT_CONTENT_MATCH" } else { "CURRENT_CONTENT_DIFF" },
                    "facts_refs": [old_loaded.facts_id, loaded.facts_id],
                });
                if old_rel != key.path {
                    comp["baseline_path"] = json!(old_rel);
                }
                out.comparisons.push(comp);
                for mut item in diff {
                    if let Some(m) = item.as_object_mut() {
                        m.insert("view".into(), json!("LEF"));
                        m.insert("path".into(), json!(key.path));
                        m.insert("baseline_version".into(), json!(prev.version));
                        m.insert("version".into(), json!(target_ver));
                        if old_rel != key.path {
                            m.insert("baseline_path".into(), json!(old_rel));
                        }
                    }
                    out.changes.push(item);
                }
            }
            Err(exc) => {
                out.checks.push(json!({
                    "check_id": "LEF_MACRO_DIFF",
                    "scope_file_keys": [key.path],
                    "result": "INCONCLUSIVE",
                    "coverage": "UNKNOWN",
                    "facts_refs": [loaded.facts_id],
                    "detail": format!("基线解析或比较失败: {exc}"),
                }));
            }
        }
    }

    if !out.comparisons.is_empty() {
        let diff_files = out
            .comparisons
            .iter()
            .filter(|c| c.get("content_status").and_then(Value::as_str) == Some("CURRENT_CONTENT_DIFF"))
            .count();
        let same_files = out.comparisons.len() - diff_files;
        let mut has_breaking = false;
        let mut findings = Vec::new();
        for (idx, ch) in out.changes.iter().enumerate() {
            let otype = ch.get("object_type").and_then(Value::as_str).unwrap_or("MACRO");
            let attr = ch.get("attribute").and_then(Value::as_str).unwrap_or("CHANGED");
            let kind = match attr {
                "PRESENCE" => {
                    if ch.get("new_value").and_then(Value::as_bool) == Some(true) {
                        format!("{otype}_ADDED")
                    } else {
                        format!("{otype}_REMOVED")
                    }
                }
                "SIZE" => "SIZE_CHANGED".to_string(),
                "DIRECTION" => "PIN_DIRECTION_CHANGED".to_string(),
                other => other.to_string(),
            };
            if matches!(
                kind.as_str(),
                "MACRO_REMOVED" | "PIN_REMOVED" | "SIZE_CHANGED" | "PIN_DIRECTION_CHANGED"
            ) {
                has_breaking = true;
            }
            if idx < 40 {
                findings.push(json!({
                    "view": "LEF",
                    "path": ch.get("path").and_then(Value::as_str).unwrap_or(""),
                    "object_type": otype,
                    "object_name": ch.get("object_name").and_then(Value::as_str).unwrap_or("—"),
                    "diff_type": kind,
                    "old_value": ch["old_value"].to_string(),
                    "new_value": ch["new_value"].to_string(),
                    "detail": format!(
                        "{} → {}：{}",
                        ch.get("baseline_version").and_then(Value::as_str).unwrap_or("基线"),
                        ch.get("version").and_then(Value::as_str).unwrap_or("当前"),
                        ch.get("path").and_then(Value::as_str).unwrap_or("")
                    ),
                }));
            }
        }
        let policy = plugin_policy(ctx, "LEF_MACRO_DIFF");
        let (res_code, sev) = breaking_verdict(has_breaking, &policy);
        let detail = if diff_files > 0 {
            format!(
                "已完成 {} 份 LEF 跨版本 Macro/Pin 对比：{diff_files} 份存在变化（共 {} 项对象/Pin 差异），{same_files} 份内容一致",
                out.comparisons.len(),
                out.changes.len()
            )
        } else {
            format!(
                "已完成 {} 份 LEF 跨版本 Macro/Pin 对比：全部内容一致，无对象或 Pin 变化",
                out.comparisons.len()
            )
        };
        let mut chk = json!({
            "check_id": "LEF_MACRO_DIFF",
            "scope_file_keys": out.comparisons.iter().filter_map(|c| c.get("path").and_then(Value::as_str)).collect::<Vec<_>>(),
            "result": res_code,
            "severity": sev,
            "coverage": "COMPLETE",
            "facts_refs": [],
            "detail": detail,
        });
        if !findings.is_empty() {
            chk["findings"] = Value::Array(findings);
        }
        out.checks.push(chk);
    }
    out
}

// ---------------------------------------------------------------------------
// 2. LIBERTY_INTERFACE_DIFF (with cross-corner finding deduplication)
// ---------------------------------------------------------------------------

fn norm_cell_map(fact: &Value) -> BTreeMap<String, BTreeMap<String, String>> {
    let mut cells = BTreeMap::new();
    if let Some(arr) = fact.get("objects").and_then(|o| o.get("cells")).and_then(Value::as_array) {
        for cell in arr {
            let Some(cname) = cell.get("name").and_then(Value::as_str).map(str::trim) else {
                continue;
            };
            if cname.is_empty() {
                continue;
            }
            let mut pmap = BTreeMap::new();
            if let Some(pins) = cell.get("pins").and_then(Value::as_array) {
                for pin in pins {
                    let Some(pname) = pin.get("name").and_then(Value::as_str).map(str::trim) else {
                        continue;
                    };
                    if pname.is_empty() {
                        continue;
                    }
                    let pdir = pin
                        .get("direction")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .trim()
                        .to_uppercase();
                    if pdir == "INTERNAL" {
                        continue;
                    }
                    pmap.insert(
                        pname.to_string(),
                        if pdir.is_empty() { "UNKNOWN".to_string() } else { pdir },
                    );
                }
            }
            cells.insert(cname.to_string(), pmap);
        }
    }
    cells
}

fn norm_operating_conditions(fact: &Value) -> BTreeMap<String, BTreeMap<String, f64>> {
    let mut out = BTreeMap::new();
    if let Some(arr) = fact
        .get("objects")
        .and_then(|o| o.get("operating_conditions"))
        .and_then(Value::as_array)
    {
        for oc in arr {
            let name = oc
                .get("name")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .unwrap_or("nominal")
                .to_string();
            let mut vals = BTreeMap::new();
            for k in ["voltage", "temperature", "process"] {
                if let Some(v) = oc.get(k).and_then(Value::as_f64) {
                    vals.insert(k.to_string(), (v * 1_000_000.0).round() / 1_000_000.0);
                }
            }
            if !vals.is_empty() {
                out.insert(name, vals);
            }
        }
    }
    out
}

fn fmt_oc_vals(vals: &BTreeMap<String, f64>) -> String {
    let mut bits = Vec::new();
    if let Some(&v) = vals.get("voltage") {
        bits.push(format!("V={}", format_voltage_float(v)));
    }
    if let Some(&t) = vals.get("temperature") {
        bits.push(format!("T={t}C"));
    }
    if let Some(&p) = vals.get("process") {
        bits.push(format!("P={p}"));
    }
    if bits.is_empty() {
        "—".to_string()
    } else {
        bits.join(", ")
    }
}

pub fn compare_liberty_interface(old_fact: &Value, new_fact: &Value) -> Option<Map<String, Value>> {
    let req = ["CELL_NAME", "PIN_NAME", "PIN_DIRECTION"];
    for f in [old_fact, new_fact] {
        if f.get("view").and_then(Value::as_str) != Some("LIBERTY") {
            return None;
        }
        let secs: BTreeSet<&str> = f
            .get("covered_sections")
            .and_then(Value::as_array)?
            .iter()
            .filter_map(Value::as_str)
            .collect();
        if !req.iter().all(|r| secs.contains(r)) {
            return None;
        }
    }

    let old_cells = norm_cell_map(old_fact);
    let new_cells = norm_cell_map(new_fact);
    let added: Vec<String> = new_cells
        .keys()
        .filter(|k| !old_cells.contains_key(*k))
        .cloned()
        .collect();
    let removed: Vec<String> = old_cells
        .keys()
        .filter(|k| !new_cells.contains_key(*k))
        .cloned()
        .collect();

    let mut changed = Map::new();
    for (cname, op) in &old_cells {
        let Some(np) = new_cells.get(cname) else {
            continue;
        };
        let p_added: Vec<&String> = np.keys().filter(|k| !op.contains_key(*k)).collect();
        let p_removed: Vec<&String> = op.keys().filter(|k| !np.contains_key(*k)).collect();
        let mut p_dir = Map::new();
        for (pn, od) in op {
            if let Some(nd) = np.get(pn)
                && od != nd
            {
                p_dir.insert(pn.clone(), json!({"old": od, "new": nd}));
            }
        }
        if !p_added.is_empty() || !p_removed.is_empty() || !p_dir.is_empty() {
            let mut entry = Map::new();
            if !p_added.is_empty() {
                entry.insert("added".into(), json!(p_added));
            }
            if !p_removed.is_empty() {
                entry.insert("removed".into(), json!(p_removed));
            }
            if !p_dir.is_empty() {
                entry.insert("direction_changed".into(), Value::Object(p_dir));
            }
            changed.insert(cname.clone(), json!({"pins": Value::Object(entry)}));
        }
    }

    let old_ocs = norm_operating_conditions(old_fact);
    let new_ocs = norm_operating_conditions(new_fact);
    let mut oc_changes = Map::new();
    if !old_ocs.is_empty() && !new_ocs.is_empty() {
        let all_ocs: BTreeSet<&String> = old_ocs.keys().chain(new_ocs.keys()).collect();
        for name in all_ocs {
            let ov = old_ocs.get(name);
            let nv = new_ocs.get(name);
            if ov != nv {
                oc_changes.insert(
                    name.clone(),
                    json!({
                        "old": ov.cloned().unwrap_or_default(),
                        "new": nv.cloned().unwrap_or_default(),
                    }),
                );
            }
        }
    }

    let mut diff = Map::new();
    if !added.is_empty() {
        diff.insert("added".into(), json!(added));
    }
    if !removed.is_empty() {
        diff.insert("removed".into(), json!(removed));
    }
    if !changed.is_empty() {
        diff.insert("changed".into(), Value::Object(changed));
    }
    if !oc_changes.is_empty() {
        diff.insert("operating_conditions".into(), Value::Object(oc_changes));
    }
    Some(diff)
}

pub fn run_liberty_interface_diff(ctx: &CheckContext<'_>) -> PluginOutput {
    let mut out = PluginOutput::default();
    let Some(obtain) = ctx.obtain_baseline else {
        return out;
    };

    // Deduplicate cross-corner findings by (diff_type, object_name, old_value, new_value)
    let mut dedup: BTreeMap<(String, String, String, String), (Value, BTreeSet<String>)> =
        BTreeMap::new();
    let mut compared_paths = Vec::new();
    let mut has_breaking = false;
    let mut iface_changed_files = 0usize;

    let mut record = |diff_type: &str,
                      obj_type: &str,
                      obj_name: String,
                      old_v: String,
                      new_v: String,
                      path: &str,
                      detail: String,
                      breaking: bool| {
        if breaking {
            has_breaking = true;
        }
        let sig = (
            diff_type.to_string(),
            obj_name.clone(),
            old_v.clone(),
            new_v.clone(),
        );
        let entry = dedup.entry(sig).or_insert_with(|| {
            (
                json!({
                    "view": "LIBERTY",
                    "path": path,
                    "object_type": obj_type,
                    "object_name": obj_name,
                    "diff_type": diff_type,
                    "old_value": old_v,
                    "new_value": new_v,
                    "detail": detail,
                }),
                BTreeSet::new(),
            )
        });
        entry.1.insert(path.to_string());
    };

    for (key, loaded) in ctx.facts {
        if key.view != "LIBERTY" {
            continue;
        }
        let Some(prev) = ctx.baseline.get(key) else {
            continue;
        };
        let old_rel = prev.rel_path.as_deref().unwrap_or(&key.path);
        match obtain("LIBERTY", old_rel, prev) {
            Ok(old_loaded) => {
                let Some(diff) = compare_liberty_interface(&old_loaded.fact, &loaded.fact) else {
                    continue;
                };
                compared_paths.push(key.path.clone());
                let target_ver = ctx.target.get(key).map(|m| m.version.as_str()).unwrap_or("");
                if !diff.is_empty() {
                    iface_changed_files += 1;
                    let vtag = format!("{} → {target_ver}", prev.version);
                    if let Some(arr) = diff.get("added").and_then(Value::as_array) {
                        for c in arr.iter().filter_map(Value::as_str) {
                            record("CELL_ADDED", "CELL", c.to_string(), "无".into(), "存在".into(), &key.path, format!("{vtag}：新增 Cell {c}"), false);
                        }
                    }
                    if let Some(arr) = diff.get("removed").and_then(Value::as_array) {
                        for c in arr.iter().filter_map(Value::as_str) {
                            record("CELL_REMOVED", "CELL", c.to_string(), "存在".into(), "无".into(), &key.path, format!("{vtag}：移除 Cell {c}"), true);
                        }
                    }
                    if let Some(ch) = diff.get("changed").and_then(Value::as_object) {
                        for (cname, cdiff) in ch {
                            if let Some(pins) = cdiff.get("pins").and_then(Value::as_object) {
                                if let Some(arr) = pins.get("added").and_then(Value::as_array) {
                                    for p in arr.iter().filter_map(Value::as_str) {
                                        record("PIN_ADDED", "PIN", format!("{cname}.{p}"), "无".into(), "存在".into(), &key.path, format!("{vtag}：Cell {cname} 新增 Pin {p}"), false);
                                    }
                                }
                                if let Some(arr) = pins.get("removed").and_then(Value::as_array) {
                                    for p in arr.iter().filter_map(Value::as_str) {
                                        record("PIN_REMOVED", "PIN", format!("{cname}.{p}"), "存在".into(), "无".into(), &key.path, format!("{vtag}：Cell {cname} 移除 Pin {p}"), true);
                                    }
                                }
                                if let Some(dm) = pins.get("direction_changed").and_then(Value::as_object) {
                                    for (p, dv) in dm {
                                        let ov = dv.get("old").and_then(Value::as_str).unwrap_or("—").to_string();
                                        let nv = dv.get("new").and_then(Value::as_str).unwrap_or("—").to_string();
                                        record("PIN_DIRECTION_CHANGED", "PIN", format!("{cname}.{p}"), ov, nv, &key.path, format!("{vtag}：Pin {cname}.{p} 方向变化"), true);
                                    }
                                }
                            }
                        }
                    }
                    if let Some(ocs) = diff.get("operating_conditions").and_then(Value::as_object) {
                        for (oc_name, oc_d) in ocs {
                            let parse_map = |v: Option<&Value>| -> BTreeMap<String, f64> {
                                v.and_then(Value::as_object)
                                    .map(|m| {
                                        m.iter()
                                            .filter_map(|(k, x)| Some((k.clone(), x.as_f64()?)))
                                            .collect()
                                    })
                                    .unwrap_or_default()
                            };
                            let ov = fmt_oc_vals(&parse_map(oc_d.get("old")));
                            let nv = fmt_oc_vals(&parse_map(oc_d.get("new")));
                            record("OPERATING_CONDITIONS_CHANGED", "OPERATING_CONDITIONS", oc_name.clone(), ov, nv, &key.path, format!("{vtag}：operating_conditions {oc_name} 变化"), true);
                        }
                    }
                }
                let mut p_item = json!({
                    "view": "LIBERTY",
                    "path": key.path,
                    "baseline_version": prev.version,
                    "version": target_ver,
                    "coverage": "PARTIAL",
                    "differences": Value::Object(diff),
                    "facts_refs": [old_loaded.facts_id, loaded.facts_id],
                    "note": "仅比较 Cell/Pin 接口与 operating_conditions；未覆盖时序/功耗表数值变化",
                });
                if old_rel != key.path {
                    p_item["baseline_path"] = json!(old_rel);
                }
                out.partial_comparisons.push(p_item);
            }
            Err(exc) => {
                out.checks.push(json!({
                    "check_id": "LIBERTY_INTERFACE_DIFF",
                    "scope_file_keys": [key.path],
                    "result": "INCONCLUSIVE",
                    "coverage": "UNKNOWN",
                    "facts_refs": [loaded.facts_id],
                    "detail": format!("Liberty 基线解析或比较失败: {exc}"),
                }));
            }
        }
    }

    if !compared_paths.is_empty() {
        let findings: Vec<Value> = dedup
            .into_values()
            .take(80)
            .map(|(mut f, paths)| {
                if paths.len() > 1 {
                    f["corner_count"] = json!(paths.len());
                    if let Some(d) = f.get("detail").and_then(Value::as_str).map(ToString::to_string) {
                        f["detail"] = json!(format!("{d}（跨 {} 份 Corner 一致出现）", paths.len()));
                    }
                }
                f
            })
            .collect();
        let policy = plugin_policy(ctx, "LIBERTY_INTERFACE_DIFF");
        let (res_code, sev) = breaking_verdict(has_breaking, &policy);
        let detail = if iface_changed_files > 0 {
            format!(
                "已完成 {} 份 Liberty 接口对比：{iface_changed_files} 份存在接口/PVT 变化（去重后 {} 项）",
                compared_paths.len(),
                findings.len()
            )
        } else {
            format!(
                "已完成 {} 份 Liberty 接口对比：全部 Cell/Pin 接口一致（未覆盖时序/功耗表）",
                compared_paths.len()
            )
        };
        let mut chk = json!({
            "check_id": "LIBERTY_INTERFACE_DIFF",
            "scope_file_keys": compared_paths,
            "result": res_code,
            "severity": sev,
            "coverage": "PARTIAL",
            "facts_refs": [],
            "detail": detail,
        });
        if !findings.is_empty() {
            chk["findings"] = Value::Array(findings);
        }
        out.checks.push(chk);
    }
    out
}

// ---------------------------------------------------------------------------
// 3. VERILOG_PARTIAL_DIFF & 4. NETLIST_PARTIAL_DIFF
// ---------------------------------------------------------------------------

pub fn run_verilog_partial_diff(ctx: &CheckContext<'_>) -> PluginOutput {
    let mut out = PluginOutput::default();
    let Some(obtain) = ctx.obtain_baseline else {
        return out;
    };
    let mut compared_paths = Vec::new();
    let mut findings = Vec::new();
    let mut changed_files = 0usize;
    let mut has_breaking = false;

    for (key, loaded) in ctx.facts {
        if key.view != "VERILOG" {
            continue;
        }
        let Some(prev) = ctx.baseline.get(key) else {
            continue;
        };
        let old_rel = prev.rel_path.as_deref().unwrap_or(&key.path);
        match obtain("VERILOG", old_rel, prev) {
            Ok(old_loaded) => {
                let to_map = |f: &Value| -> BTreeMap<String, BTreeMap<String, (Value, Value)>> {
                    let mut m = BTreeMap::new();
                    if let Some(mods) = f.get("objects").and_then(|o| o.get("modules")).and_then(Value::as_array) {
                        for md in mods {
                            if let Some(mn) = md.get("name").and_then(Value::as_str) {
                                let mut pm = BTreeMap::new();
                                if let Some(ports) = md.get("ports").and_then(Value::as_object) {
                                    for (pn, pv) in ports {
                                        pm.insert(
                                            pn.clone(),
                                            (
                                                pv.get("direction").cloned().unwrap_or(Value::Null),
                                                pv.get("width").cloned().unwrap_or(Value::Null),
                                            ),
                                        );
                                    }
                                }
                                m.insert(mn.to_string(), pm);
                            }
                        }
                    }
                    m
                };
                let om = to_map(&old_loaded.fact);
                let nm = to_map(&loaded.fact);
                let added: Vec<String> = nm.keys().filter(|k| !om.contains_key(*k)).cloned().collect();
                let removed: Vec<String> = om.keys().filter(|k| !nm.contains_key(*k)).cloned().collect();
                let mut changed = Map::new();
                for (mn, op) in &om {
                    let Some(np) = nm.get(mn) else {
                        continue;
                    };
                    let pa: Vec<&String> = np.keys().filter(|k| !op.contains_key(*k)).collect();
                    let pr: Vec<&String> = op.keys().filter(|k| !np.contains_key(*k)).collect();
                    let mut pc = Map::new();
                    for (pn, (od, ow)) in op {
                        if let Some((nd, nw)) = np.get(pn) {
                            let mut d = Map::new();
                            if od != nd {
                                d.insert("direction".into(), json!({"old": od, "new": nd}));
                            }
                            if ow != nw {
                                d.insert("width".into(), json!({"old": ow, "new": nw}));
                            }
                            if !d.is_empty() {
                                pc.insert(pn.clone(), Value::Object(d));
                            }
                        }
                    }
                    if !pa.is_empty() || !pr.is_empty() || !pc.is_empty() {
                        changed.insert(mn.clone(), json!({"ports": {"added": pa, "removed": pr, "changed": pc}}));
                    }
                }
                let mut differences = Map::new();
                if !added.is_empty() {
                    differences.insert("added".into(), json!(added));
                }
                if !removed.is_empty() {
                    has_breaking = true;
                    differences.insert("removed".into(), json!(removed));
                }
                if !changed.is_empty() {
                    has_breaking = true;
                    differences.insert("changed".into(), Value::Object(changed));
                }
                if !differences.is_empty() {
                    changed_files += 1;
                    if findings.len() < 60 {
                        findings.push(json!({
                            "view": "VERILOG",
                            "path": key.path,
                            "object_type": "MODULE",
                            "object_name": key.path,
                            "diff_type": if !removed.is_empty() { "MODULE_REMOVED" } else { "PORT_WIDTH_CHANGED" },
                            "old_value": prev.version,
                            "new_value": ctx.target.get(key).map(|m| m.version.as_str()).unwrap_or(""),
                            "detail": format!("Verilog 模块端口存在差异: {}", key.path),
                        }));
                    }
                }
                compared_paths.push(key.path.clone());
                out.partial_comparisons.push(json!({
                    "view": "VERILOG",
                    "path": key.path,
                    "baseline_version": prev.version,
                    "version": ctx.target.get(key).map(|m| m.version.as_str()).unwrap_or(""),
                    "coverage": "PARTIAL",
                    "differences": Value::Object(differences),
                    "facts_refs": [old_loaded.facts_id, loaded.facts_id],
                    "note": "仅比较轻量解析到的模块端口或子电路引脚；不代表完整网表一致",
                }));
            }
            Err(exc) => {
                out.checks.push(json!({
                    "check_id": "VERILOG_PARTIAL_DIFF",
                    "scope_file_keys": [key.path],
                    "result": "INCONCLUSIVE",
                    "coverage": "UNKNOWN",
                    "facts_refs": [loaded.facts_id],
                    "detail": format!("基线解析或比较失败: {exc}"),
                }));
            }
        }
    }

    if !compared_paths.is_empty() {
        let policy = plugin_policy(ctx, "VERILOG_PARTIAL_DIFF");
        let (res_code, sev) = breaking_verdict(has_breaking, &policy);
        let mut chk = json!({
            "check_id": "VERILOG_PARTIAL_DIFF",
            "scope_file_keys": compared_paths,
            "result": res_code,
            "severity": sev,
            "coverage": "PARTIAL",
            "facts_refs": [],
            "detail": format!("已完成 {} 份 Verilog 跨版本模块端口对比：{changed_files} 份存在变化", compared_paths.len()),
        });
        if !findings.is_empty() {
            chk["findings"] = Value::Array(findings);
        }
        out.checks.push(chk);
    }
    out
}

pub fn run_netlist_partial_diff(ctx: &CheckContext<'_>) -> PluginOutput {
    let mut out = PluginOutput::default();
    let Some(obtain) = ctx.obtain_baseline else {
        return out;
    };
    let mut compared_paths = Vec::new();
    let mut changed_files = 0usize;
    let mut has_breaking = false;

    for (key, loaded) in ctx.facts {
        if key.view != "CDL" && key.view != "SPICE" {
            continue;
        }
        let Some(prev) = ctx.baseline.get(key) else {
            continue;
        };
        let old_rel = prev.rel_path.as_deref().unwrap_or(&key.path);
        match obtain(&key.view, old_rel, prev) {
            Ok(old_loaded) => {
                let to_map = |f: &Value| -> BTreeMap<String, Vec<String>> {
                    let mut m = BTreeMap::new();
                    if let Some(arr) = f.get("objects").and_then(|o| o.get("subcircuits")).and_then(Value::as_array) {
                        for s in arr {
                            if let Some(sn) = s.get("name").and_then(Value::as_str) {
                                let pins = s
                                    .get("pins")
                                    .and_then(Value::as_array)
                                    .map(|a| a.iter().filter_map(Value::as_str).map(ToString::to_string).collect())
                                    .unwrap_or_default();
                                m.insert(sn.to_string(), pins);
                            }
                        }
                    }
                    m
                };
                let om = to_map(&old_loaded.fact);
                let nm = to_map(&loaded.fact);
                let added: Vec<String> = nm.keys().filter(|k| !om.contains_key(*k)).cloned().collect();
                let removed: Vec<String> = om.keys().filter(|k| !nm.contains_key(*k)).cloned().collect();
                let mut changed = Map::new();
                for (sn, op) in &om {
                    if let Some(np) = nm.get(sn)
                        && op != np
                    {
                        changed.insert(sn.clone(), json!({"pins": {"old": op, "new": np}}));
                    }
                }
                let mut differences = Map::new();
                if !added.is_empty() {
                    differences.insert("added".into(), json!(added));
                }
                if !removed.is_empty() {
                    has_breaking = true;
                    differences.insert("removed".into(), json!(removed));
                }
                if !changed.is_empty() {
                    has_breaking = true;
                    differences.insert("changed".into(), Value::Object(changed));
                }
                if !differences.is_empty() {
                    changed_files += 1;
                }
                compared_paths.push(key.path.clone());
                out.partial_comparisons.push(json!({
                    "view": key.view,
                    "path": key.path,
                    "baseline_version": prev.version,
                    "version": ctx.target.get(key).map(|m| m.version.as_str()).unwrap_or(""),
                    "coverage": "PARTIAL",
                    "differences": Value::Object(differences),
                    "facts_refs": [old_loaded.facts_id, loaded.facts_id],
                    "note": "仅比较轻量解析到的模块端口或子电路引脚；不代表完整网表一致",
                }));
            }
            Err(exc) => {
                out.checks.push(json!({
                    "check_id": "NETLIST_PARTIAL_DIFF",
                    "scope_file_keys": [key.path],
                    "result": "INCONCLUSIVE",
                    "coverage": "UNKNOWN",
                    "facts_refs": [loaded.facts_id],
                    "detail": format!("{} 基线解析或比较失败: {exc}", key.view),
                }));
            }
        }
    }

    if !compared_paths.is_empty() {
        let policy = plugin_policy(ctx, "NETLIST_PARTIAL_DIFF");
        let (res_code, sev) = breaking_verdict(has_breaking, &policy);
        out.checks.push(json!({
            "check_id": "NETLIST_PARTIAL_DIFF",
            "scope_file_keys": compared_paths,
            "result": res_code,
            "severity": sev,
            "coverage": "PARTIAL",
            "facts_refs": [],
            "detail": format!("已完成 {} 份 CDL/SPICE 跨版本子电路对比：{changed_files} 份存在变化", compared_paths.len()),
        }));
    }
    out
}

// ---------------------------------------------------------------------------
// 5. LIB_DB_PAIRING (zero disk I/O manifest check)
// ---------------------------------------------------------------------------

fn canonical_lib_db_stem(
    rel_path: &str,
    view: &str,
    match_scope: &str,
    strip_suffixes: &[String],
    extra_trim: &[String],
    case_sensitive: bool,
    context_path: Option<&str>,
) -> String {
    let raw = if match_scope == "basename" || match_scope == "context_basename" {
        Path::new(rel_path)
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or(rel_path)
            .to_string()
    } else {
        rel_path.replace('\\', "/")
    };
    let mut s = raw;
    for suf in strip_suffixes {
        if !suf.is_empty() && s.to_lowercase().ends_with(&suf.to_lowercase()) {
            s.truncate(s.len() - suf.len());
        }
    }
    let ext = if view == "LIBERTY" { ".lib" } else { ".db" };
    if s.to_lowercase().ends_with(ext) {
        s.truncate(s.len() - ext.len());
    }
    for tr in extra_trim {
        if !tr.is_empty() && s.to_lowercase().ends_with(&tr.to_lowercase()) {
            s.truncate(s.len() - tr.len());
        }
    }
    let base = if case_sensitive { s } else { s.to_lowercase() };
    if match_scope == "context_basename" {
        let mut ctx_key = extract_lib_db_context_key(rel_path);
        if ctx_key.is_empty()
            && let Some(cp) = context_path
        {
            ctx_key = extract_lib_db_context_key(cp);
        }
        if !ctx_key.is_empty() {
            return format!("{} :: {base}", ctx_key.join("/"));
        }
    }
    base
}

pub fn run_lib_db_pairing(ctx: &CheckContext<'_>) -> PluginOutput {
    let mut out = PluginOutput::default();
    let params = ctx.plugin_params.get("LIB_DB_PAIRING").and_then(Value::as_object);
    let ignore_pats: Vec<String> = params
        .and_then(|m| m.get("ignore_patterns"))
        .and_then(Value::as_array)
        .map(|a| a.iter().filter_map(Value::as_str).map(ToString::to_string).collect())
        .unwrap_or_default();
    let match_scope = params
        .and_then(|m| m.get("match_scope"))
        .and_then(Value::as_str)
        .unwrap_or("auto")
        .trim()
        .to_lowercase();
    let strip_suffixes: Vec<String> = params
        .and_then(|m| m.get("strip_suffixes"))
        .and_then(Value::as_array)
        .map(|a| a.iter().filter_map(Value::as_str).map(ToString::to_string).collect())
        .unwrap_or_else(|| vec![".gz".to_string()]);
    let case_sensitive = params
        .and_then(|m| m.get("case_sensitive"))
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let strict_orphan_db = params
        .and_then(|m| m.get("strict_orphan_db"))
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let require_db = params
        .and_then(|m| m.get("require_db"))
        .and_then(Value::as_bool)
        .unwrap_or(false);

    let matches_ign = |p: &str| {
        let name = Path::new(p).file_name().and_then(|s| s.to_str()).unwrap_or(p);
        ignore_pats.iter().any(|pat| fnmatch(name, pat) || fnmatch(p, pat))
    };

    let lib_paths: Vec<(&crate::types::FileKey, &crate::types::TargetMember)> = ctx
        .target
        .iter()
        .filter(|(k, _)| k.view == "LIBERTY" && !matches_ign(&k.path))
        .collect();
    let db_paths: Vec<(&crate::types::FileKey, &crate::types::TargetMember)> = ctx
        .target
        .iter()
        .filter(|(k, _)| k.view == "DB" && !matches_ign(&k.path))
        .collect();

    if lib_paths.is_empty() && db_paths.is_empty() {
        return out;
    }
    if ctx.is_incremental
        && !ctx.explicit_plugins
        && !ctx.changed_views.iter().any(|v| v == "LIBERTY" || v == "DB")
    {
        out.checks.push(json!({
            "check_id": "LIB_DB_PAIRING",
            "scope_file_keys": [],
            "result": "PASS",
            "severity": "INFO",
            "coverage": "MANIFEST",
            "facts_refs": [],
            "detail": "本批为增量交付，未涉及 .lib/.db（沿用上版），无需重复核验",
        }));
        return out;
    }
    if !lib_paths.is_empty() && db_paths.is_empty() && !require_db && !ctx.explicit_plugins {
        return out;
    }

    let bucket = |scope_mode: &str| {
        let mut l_map: HashMap<String, Vec<String>> = HashMap::new();
        for (k, m) in &lib_paths {
            let st = canonical_lib_db_stem(
                &k.path, "LIBERTY", scope_mode, &strip_suffixes, &[], case_sensitive, m.link_path.as_deref(),
            );
            l_map.entry(st).or_default().push(k.path.clone());
        }
        let mut d_map: HashMap<String, Vec<String>> = HashMap::new();
        for (k, m) in &db_paths {
            let st = canonical_lib_db_stem(
                &k.path, "DB", scope_mode, &strip_suffixes, &[], case_sensitive, m.link_path.as_deref(),
            );
            d_map.entry(st).or_default().push(k.path.clone());
        }
        (l_map, d_map)
    };

    let (lib_by_stem, db_by_stem) = if match_scope == "auto" {
        let (lb, db) = bucket("basename");
        let base_dups = lb.values().filter(|v| v.len() > 1).count()
            + db.values().filter(|v| v.len() > 1).count();
        if base_dups > 0 {
            let (lc, dc) = bucket("context_basename");
            let ctx_dups = lc.values().filter(|v| v.len() > 1).count()
                + dc.values().filter(|v| v.len() > 1).count();
            if ctx_dups < base_dups { (lc, dc) } else { (lb, db) }
        } else {
            (lb, db)
        }
    } else {
        bucket(&match_scope)
    };

    let missing_db: Vec<&String> = lib_by_stem.keys().filter(|k| !db_by_stem.contains_key(*k)).collect();
    let orphan_db: Vec<&String> = db_by_stem.keys().filter(|k| !lib_by_stem.contains_key(*k)).collect();
    let matched_cnt = lib_by_stem.keys().filter(|k| db_by_stem.contains_key(*k)).count();

    let mut findings = Vec::new();
    for st in &missing_db {
        for p in &lib_by_stem[*st] {
            findings.push(json!({
                "view": "LIBERTY", "path": p, "object_type": "FILE", "object_name": st,
                "diff_type": "MISSING_DB", "old_value": "LIB", "new_value": "MISSING",
                "detail": format!("缺少配对 .db 文件：{p}"),
            }));
        }
    }
    for st in &orphan_db {
        for p in &db_by_stem[*st] {
            findings.push(json!({
                "view": "DB", "path": p, "object_type": "FILE", "object_name": st,
                "diff_type": "ORPHAN_DB", "old_value": "MISSING", "new_value": "DB",
                "detail": format!("存在孤立 .db（无配对 .lib）：{p}"),
            }));
        }
    }

    let (res_code, sev) = if !missing_db.is_empty() || (strict_orphan_db && !orphan_db.is_empty()) {
        ("FAIL", "ERROR")
    } else if !orphan_db.is_empty() {
        ("INCONCLUSIVE", "WARNING")
    } else {
        ("PASS", "INFO")
    };

    let mut chk = json!({
        "check_id": "LIB_DB_PAIRING",
        "scope_file_keys": lib_paths.iter().map(|(k, _)| k.path.clone()).take(20).collect::<Vec<_>>(),
        "result": res_code,
        "severity": sev,
        "coverage": "MANIFEST",
        "facts_refs": [],
        "detail": format!("LIB↔DB 配对核验：已配对 {matched_cnt} 对，缺 DB {} 项，孤立 DB {} 项", missing_db.len(), orphan_db.len()),
    });
    if !findings.is_empty() {
        chk["findings"] = Value::Array(findings);
    }
    out.checks.push(chk);
    out
}

// ---------------------------------------------------------------------------
// 6. PVT_RC_CORNER_DIFF (zero disk I/O cross-revision Corner diff)
// ---------------------------------------------------------------------------

pub fn run_pvt_rc_corner_diff(ctx: &CheckContext<'_>) -> PluginOutput {
    let mut out = PluginOutput::default();
    if ctx.baseline.is_empty() {
        return out;
    }
    let cur_members: Vec<(String, String)> = ctx
        .target
        .keys()
        .map(|k| (k.view.clone(), k.path.clone()))
        .collect();
    let base_members: Vec<(String, String)> = ctx
        .baseline
        .keys()
        .map(|k| (k.view.clone(), k.path.clone()))
        .collect();

    let cur_map = build_corner_signature_map(&cur_members, ctx.pvt_rc_custom_rules);
    let base_map = build_corner_signature_map(&base_members, ctx.pvt_rc_custom_rules);
    if cur_map.is_empty() && base_map.is_empty() {
        return out;
    }

    let added: Vec<&String> = cur_map.keys().filter(|k| !base_map.contains_key(*k)).collect();
    let removed: Vec<&String> = base_map.keys().filter(|k| !cur_map.contains_key(*k)).collect();
    let mut findings = Vec::new();
    for k in &added {
        findings.push(json!({
            "view": "LIBERTY", "path": cur_map[*k].1.iter().next().cloned().unwrap_or_default(),
            "object_type": "CORNER", "object_name": k,
            "diff_type": "CORNER_ADDED", "old_value": "无", "new_value": "存在",
            "detail": format!("新增 PVT/RC Corner：{k}"),
        }));
    }
    for k in &removed {
        findings.push(json!({
            "view": "LIBERTY", "path": base_map[*k].1.iter().next().cloned().unwrap_or_default(),
            "object_type": "CORNER", "object_name": k,
            "diff_type": "CORNER_REMOVED", "old_value": "存在", "new_value": "无",
            "detail": format!("缺失 PVT/RC Corner：{k}"),
        }));
    }

    let policy = plugin_policy(ctx, "PVT_RC_CORNER_DIFF");
    let (res_code, sev) = breaking_verdict(!removed.is_empty(), &policy);
    let mut chk = json!({
        "check_id": "PVT_RC_CORNER_DIFF",
        "scope_file_keys": [],
        "result": res_code,
        "severity": sev,
        "coverage": "MANIFEST",
        "facts_refs": [],
        "detail": format!("PVT/RC Corner 对比：当前 {} 个，基线 {} 个，新增 {} 个，减少 {} 个", cur_map.len(), base_map.len(), added.len(), removed.len()),
    });
    if !findings.is_empty() {
        chk["findings"] = Value::Array(findings);
    }
    out.checks.push(chk);
    out
}
