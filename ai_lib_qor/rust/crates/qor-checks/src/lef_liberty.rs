//! `LEF_LIBERTY_PIN_MATCH` check plugin using Inverted-Index + Union-Find macro grouping,
//! directory-context affinity, explicit `view_pairing` selectors, and bus `<> <-> []` normalization.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use once_cell::sync::Lazy;
use regex::Regex;
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};

use crate::path_context::{context_match_score, extract_dir_context_key, matches_any_pattern};
use crate::types::{CheckContext, FileKey, LoadedFact, PluginOutput};
use crate::union_find::group_indices_by_macro_overlap;

static ANGLE_BUS_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"<(\d+(?::\d+)?)>").unwrap());

pub fn norm_pin_direction(direction: Option<&str>) -> String {
    let raw = direction
        .unwrap_or("")
        .to_uppercase()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ");
    if raw == "OUTPUT TRISTATE" {
        "OUTPUT".to_string()
    } else {
        raw
    }
}

pub fn norm_bus_pin_name(name: &str) -> String {
    if !name.contains('<') || !name.contains('>') {
        return name.to_string();
    }
    ANGLE_BUS_RE.replace_all(name, "[$1]").into_owned()
}

fn normalize_pin_map(pins: &BTreeMap<String, String>) -> (BTreeMap<String, String>, bool) {
    let mut mapped = BTreeMap::new();
    let mut changed = false;
    for (raw_name, pdir) in pins {
        let norm_name = norm_bus_pin_name(raw_name);
        if norm_name != *raw_name {
            changed = true;
        }
        if mapped.contains_key(&norm_name) {
            return (pins.clone(), false);
        }
        mapped.insert(norm_name, pdir.clone());
    }
    (mapped, changed)
}

fn has_sections(fact: &Value, req: &[&str]) -> bool {
    let Some(arr) = fact.get("covered_sections").and_then(Value::as_array) else {
        return false;
    };
    let set: HashSet<&str> = arr.iter().filter_map(Value::as_str).collect();
    req.iter().all(|r| set.contains(r))
}

pub fn extract_lef_signal_pins(lef_fact: &Value) -> Option<BTreeMap<String, BTreeMap<String, String>>> {
    if lef_fact.get("view").and_then(Value::as_str) != Some("LEF")
        || lef_fact.get("parse_status").and_then(Value::as_str) != Some("COMPLETE")
        || !has_sections(lef_fact, &["MACRO_NAME", "PIN_NAME", "PIN_DIRECTION"])
    {
        return None;
    }
    let macros = lef_fact.get("objects")?.get("macros")?.as_array()?;
    let mut out = BTreeMap::new();
    for m in macros {
        let mname = m.get("name")?.as_str()?.to_string();
        if out.contains_key(&mname) {
            return None;
        }
        let pins = m.get("pins")?.as_array()?;
        let mut pmap = BTreeMap::new();
        let mut seen = HashSet::new();
        for p in pins {
            let pname = p.get("name")?.as_str()?.to_string();
            if !seen.insert(pname.clone()) {
                return None;
            }
            let use_str = p
                .get("use")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_uppercase();
            if use_str == "POWER" || use_str == "GROUND" {
                continue;
            }
            pmap.insert(pname, norm_pin_direction(p.get("direction").and_then(Value::as_str)));
        }
        out.insert(mname, pmap);
    }
    Some(out)
}

#[derive(Clone, Debug)]
struct TypedLefMacro {
    signal_pins: BTreeMap<String, String>,
    bus_normed: bool,
    pg_pins: BTreeSet<String>,
}

#[derive(Clone, Debug)]
struct TypedLefIndex {
    ok: bool,
    macros: BTreeMap<String, TypedLefMacro>,
    macro_names: HashSet<String>,
}

impl TypedLefIndex {
    fn from_fact(fact: &Value) -> Self {
        let ok = fact.get("parse_status").and_then(Value::as_str) == Some("COMPLETE")
            && has_sections(fact, &["MACRO_NAME", "PIN_NAME", "PIN_DIRECTION"]);
        let mut macros = BTreeMap::new();
        let mut macro_names = HashSet::new();
        if let Some(arr) = fact
            .get("objects")
            .and_then(|o| o.get("macros"))
            .and_then(Value::as_array)
        {
            for m in arr {
                let Some(name) = m.get("name").and_then(Value::as_str) else {
                    continue;
                };
                macro_names.insert(name.to_string());
                let mut raw_lp: BTreeMap<String, String> = BTreeMap::new();
                let mut pg_pins: BTreeSet<String> = BTreeSet::new();
                if let Some(pins) = m.get("pins").and_then(Value::as_array) {
                    for p in pins {
                        let Some(pn) = p.get("name").and_then(Value::as_str) else {
                            continue;
                        };
                        let use_str = p
                            .get("use")
                            .and_then(Value::as_str)
                            .unwrap_or("")
                            .to_uppercase();
                        if use_str == "POWER" || use_str == "GROUND" {
                            pg_pins.insert(pn.to_string());
                        } else {
                            raw_lp.insert(
                                pn.to_string(),
                                norm_pin_direction(p.get("direction").and_then(Value::as_str)),
                            );
                        }
                    }
                }
                let (signal_pins, bus_normed) = normalize_pin_map(&raw_lp);
                macros.insert(
                    name.to_string(),
                    TypedLefMacro {
                        signal_pins,
                        bus_normed,
                        pg_pins,
                    },
                );
            }
        }
        Self {
            ok,
            macros,
            macro_names,
        }
    }
}

#[derive(Clone, Debug)]
struct TypedLibCell {
    signal_pins: BTreeMap<String, String>,
    bus_normed: bool,
    skipped_internal_pins: usize,
    pg_pins: BTreeSet<String>,
}

#[derive(Clone, Debug)]
struct TypedLibIndex {
    ok: bool,
    cells: BTreeMap<String, TypedLibCell>,
    cell_names: HashSet<String>,
}

impl TypedLibIndex {
    fn from_fact(fact: &Value) -> Self {
        let ok = fact.get("parse_status").and_then(Value::as_str) == Some("COMPLETE")
            && has_sections(fact, &["CELL_NAME", "PIN_NAME", "PIN_DIRECTION"]);
        let mut cells = BTreeMap::new();
        let mut cell_names = HashSet::new();
        if let Some(arr) = fact
            .get("objects")
            .and_then(|o| o.get("cells"))
            .and_then(Value::as_array)
        {
            for c in arr {
                let Some(name) = c.get("name").and_then(Value::as_str) else {
                    continue;
                };
                cell_names.insert(name.to_string());
                let mut raw_bp: BTreeMap<String, String> = BTreeMap::new();
                let mut skipped_internal_pins = 0usize;
                if let Some(pins) = c.get("pins").and_then(Value::as_array) {
                    for p in pins {
                        let Some(pn) = p.get("name").and_then(Value::as_str) else {
                            continue;
                        };
                        let pdir = norm_pin_direction(p.get("direction").and_then(Value::as_str));
                        if pdir == "INTERNAL" {
                            skipped_internal_pins += 1;
                            continue;
                        }
                        raw_bp.insert(pn.to_string(), pdir);
                    }
                }
                let mut pg_pins: BTreeSet<String> = BTreeSet::new();
                if let Some(pgs) = c.get("pg_pins").and_then(Value::as_array) {
                    for pg in pgs {
                        if let Some(n) = pg.get("name").and_then(Value::as_str)
                            && !n.trim().is_empty()
                        {
                            pg_pins.insert(n.trim().to_string());
                        }
                    }
                }
                let (signal_pins, bus_normed) = normalize_pin_map(&raw_bp);
                cells.insert(
                    name.to_string(),
                    TypedLibCell {
                        signal_pins,
                        bus_normed,
                        skipped_internal_pins,
                        pg_pins,
                    },
                );
            }
        }
        Self {
            ok,
            cells,
            cell_names,
        }
    }

    /// Deterministic canonical SHA-256 digest of a Liberty file's normalized interface.
    /// Two Corners with the exact same digest are mathematically guaranteed to produce
    /// identical comparison outcomes against any given LEF (modulo per-file `scope_file_keys`,
    /// `facts_refs`, and `findings[].path`).
    fn canonical_interface_digest(&self, check_pg_pins: bool) -> [u8; 32] {
        let mut h = Sha256::new();
        h.update([u8::from(self.ok), u8::from(check_pg_pins)]);
        h.update((self.cells.len() as u64).to_le_bytes());
        for (cname, cell) in &self.cells {
            h.update((cname.len() as u64).to_le_bytes());
            h.update(cname.as_bytes());
            h.update([u8::from(cell.bus_normed)]);
            h.update((cell.skipped_internal_pins as u64).to_le_bytes());
            h.update((cell.signal_pins.len() as u64).to_le_bytes());
            for (pname, pdir) in &cell.signal_pins {
                h.update((pname.len() as u64).to_le_bytes());
                h.update(pname.as_bytes());
                h.update((pdir.len() as u64).to_le_bytes());
                h.update(pdir.as_bytes());
            }
            if check_pg_pins {
                h.update((cell.pg_pins.len() as u64).to_le_bytes());
                for pg in &cell.pg_pins {
                    h.update((pg.len() as u64).to_le_bytes());
                    h.update(pg.as_bytes());
                }
            }
        }
        let digest = h.finalize();
        let mut out = [0u8; 32];
        out.copy_from_slice(&digest);
        out
    }
}

#[derive(Clone, Debug)]
struct CompareOutcomeTemplate {
    result: String,
    severity: Option<String>,
    coverage: String,
    detail: String,
    findings: Vec<Value>,
}

impl CompareOutcomeTemplate {
    fn materialize(
        &self,
        lef_key: &str,
        liberty_key: &str,
        lef_facts_id: &str,
        lib_facts_id: &str,
    ) -> Value {
        let mut obj = Map::new();
        obj.insert("check_id".into(), json!("LEF_LIBERTY_PIN_MATCH"));
        obj.insert("scope_file_keys".into(), json!([lef_key, liberty_key]));
        obj.insert("result".into(), json!(self.result));
        if let Some(sev) = &self.severity {
            obj.insert("severity".into(), json!(sev));
        }
        obj.insert("coverage".into(), json!(self.coverage));
        obj.insert("facts_refs".into(), json!([lef_facts_id, lib_facts_id]));
        obj.insert("detail".into(), json!(self.detail));
        if !self.findings.is_empty() {
            let bound_findings: Vec<Value> = self
                .findings
                .iter()
                .map(|f| {
                    let mut cloned = f.clone();
                    if let Some(m) = cloned.as_object_mut() {
                        m.insert("path".into(), json!(liberty_key));
                    }
                    cloned
                })
                .collect();
            obj.insert("findings".into(), Value::Array(bound_findings));
        }
        Value::Object(obj)
    }
}

fn compare_typed_kernel(
    lef: &TypedLefIndex,
    liberty: &TypedLibIndex,
    check_pg_pins: bool,
    sampled_out_libs: usize,
) -> CompareOutcomeTemplate {
    if !lef.ok || !liberty.ok {
        return CompareOutcomeTemplate {
            result: "INCONCLUSIVE".into(),
            severity: None,
            coverage: "PARTIAL".into(),
            detail: "无法确认完整的引脚覆盖".into(),
            findings: Vec::new(),
        };
    }

    if lef.macros.is_empty() {
        return CompareOutcomeTemplate {
            result: "INCONCLUSIVE".into(),
            severity: None,
            coverage: "UNKNOWN".into(),
            detail: "LEF 没有可确认的 Macro".into(),
            findings: Vec::new(),
        };
    }

    let mut hard_problems: Vec<String> = Vec::new();
    let mut extra_problems: Vec<String> = Vec::new();
    let mut unverifiable_macros: Vec<String> = Vec::new();
    let mut findings: Vec<Value> = Vec::new();
    let mut total_signal_pins = 0usize;
    let mut total_lef_pg_pins = 0usize;
    let mut skipped_internal_pins = 0usize;
    let mut bus_bracket_normalized = false;
    let checked_count = lef.macros.len();

    for (name, lef_macro) in &lef.macros {
        let Some(lib_cell) = liberty.cells.get(name) else {
            hard_problems.push(format!("{name}: Liberty 未找到 Cell"));
            findings.push(json!({
                "view": "LIBERTY",
                "path": "",
                "object_type": "CELL",
                "object_name": name,
                "diff_type": "MISSING_CELL",
                "old_value": "LEF_MACRO",
                "new_value": "MISSING",
                "detail": format!("LEF Macro {name} 在对应 Liberty 中未找到同名 Cell"),
            }));
            continue;
        };

        skipped_internal_pins += lib_cell.skipped_internal_pins;
        let lef_pg_names = &lef_macro.pg_pins;
        let lef_pg_cnt = lef_pg_names.len();
        let lp = &lef_macro.signal_pins;
        let bp = &lib_cell.signal_pins;

        // Do NOT early-return here: record unverifiable macro and continue checking remaining macros
        // so prior or subsequent FAIL findings are never silently dropped!
        if lp.is_empty() || bp.is_empty() {
            unverifiable_macros.push(name.clone());
            continue;
        }

        if lef_macro.bus_normed || lib_cell.bus_normed {
            bus_bracket_normalized = true;
        }
        total_signal_pins += lp.len();
        total_lef_pg_pins += lef_pg_cnt;

        if lp != bp {
            let mut hard_diffs = Vec::new();
            let missing: Vec<&String> = lp.keys().filter(|k| !bp.contains_key(*k)).collect();
            let extra: Vec<&String> = bp.keys().filter(|k| !lp.contains_key(*k)).collect();
            let mut dir_mismatches = Vec::new();
            for (pin, ldir) in lp {
                if let Some(bdir) = bp.get(pin)
                    && ldir != bdir
                {
                    dir_mismatches.push((pin.as_str(), ldir.as_str(), bdir.as_str()));
                }
            }

            if !missing.is_empty() {
                hard_diffs.push(format!(
                    "Liberty 缺少 {}",
                    missing.iter().map(|s| s.as_str()).collect::<Vec<_>>().join(", ")
                ));
                for pin in missing.iter().take(40) {
                    findings.push(json!({
                        "view": "LIBERTY",
                        "path": "",
                        "object_type": "PIN",
                        "object_name": format!("{name}.{pin}"),
                        "diff_type": "MISSING_PIN",
                        "old_value": lp[*pin],
                        "new_value": "MISSING",
                        "detail": format!("LEF Macro {name} 存在信号 Pin {pin} ({})，但 Liberty 缺失", lp[*pin]),
                    }));
                }
            }
            if !dir_mismatches.is_empty() {
                let txt = dir_mismatches
                    .iter()
                    .map(|(p, l, b)| format!("{p}({l}→{b})"))
                    .collect::<Vec<_>>()
                    .join(", ");
                hard_diffs.push(format!("方向不一致 {txt}"));
                for (pin, ldir, bdir) in &dir_mismatches {
                    findings.push(json!({
                        "view": "LIBERTY",
                        "path": "",
                        "object_type": "PIN",
                        "object_name": format!("{name}.{pin}"),
                        "diff_type": "DIRECTION_MISMATCH",
                        "old_value": ldir,
                        "new_value": bdir,
                        "detail": format!("{name}.{pin} 方向不一致：LEF={ldir}，Liberty={bdir}"),
                    }));
                }
            }
            if !extra.is_empty() {
                extra_problems.push(format!(
                    "{name}: Liberty 多出 {}",
                    extra.iter().map(|s| s.as_str()).collect::<Vec<_>>().join(", ")
                ));
                for pin in extra.iter().take(40) {
                    findings.push(json!({
                        "view": "LIBERTY",
                        "path": "",
                        "object_type": "PIN",
                        "object_name": format!("{name}.{pin}"),
                        "diff_type": "EXTRA_PIN",
                        "old_value": "MISSING",
                        "new_value": bp[*pin],
                        "detail": format!("Liberty Cell {name} 多出非 internal 信号 Pin {pin} ({})，LEF 未定义（待人工复核是否为虚拟建模节点或 LEF 漏出端口）", bp[*pin]),
                    }));
                }
            }
            if !hard_diffs.is_empty() {
                hard_problems.push(format!("{name}: {}", hard_diffs.join("; ")));
            }
        }

        if check_pg_pins {
            let lib_pg_names = &lib_cell.pg_pins;
            if lib_pg_names.is_empty() && !lef_pg_names.is_empty() {
                let preview: Vec<&str> = lef_pg_names.iter().take(6).map(String::as_str).collect();
                extra_problems.push(format!(
                    "{name}: 开启了 PG Pin 核验，但 Liberty 未定义 pg_pin（LEF 含 {}）",
                    preview.join(", ")
                ));
                for pg in lef_pg_names.iter().take(20) {
                    findings.push(json!({
                        "view": "LIBERTY",
                        "path": "",
                        "object_type": "PG_PIN",
                        "object_name": format!("{name}.{pg}"),
                        "diff_type": "MISSING_PG_PIN",
                        "old_value": "LEF_PG",
                        "new_value": "MISSING",
                        "detail": format!("LEF Macro {name} 定义了 PG Pin {pg}，但 Liberty Cell 未声明任何 pg_pin（若为 NPG 库请关闭 check_pg_pins）"),
                    }));
                }
            } else if !lef_pg_names.is_empty() || !lib_pg_names.is_empty() {
                let pg_miss: Vec<&String> = lef_pg_names.difference(lib_pg_names).collect();
                let pg_extra: Vec<&String> = lib_pg_names.difference(lef_pg_names).collect();
                if !pg_miss.is_empty() {
                    hard_problems.push(format!(
                        "{name}: Liberty 缺少 PG Pin {}",
                        pg_miss.iter().map(|s| s.as_str()).collect::<Vec<_>>().join(", ")
                    ));
                    for pg in pg_miss.iter().take(20) {
                        findings.push(json!({
                            "view": "LIBERTY",
                            "path": "",
                            "object_type": "PG_PIN",
                            "object_name": format!("{name}.{pg}"),
                            "diff_type": "MISSING_PG_PIN",
                            "old_value": "LEF_PG",
                            "new_value": "MISSING",
                            "detail": format!("LEF Macro {name} 存在 PG Pin {pg}，但 Liberty pg_pin 缺失"),
                        }));
                    }
                }
                if !pg_extra.is_empty() {
                    extra_problems.push(format!(
                        "{name}: Liberty 多出 PG Pin {}",
                        pg_extra.iter().map(|s| s.as_str()).collect::<Vec<_>>().join(", ")
                    ));
                    for pg in pg_extra.iter().take(20) {
                        findings.push(json!({
                            "view": "LIBERTY",
                            "path": "",
                            "object_type": "PG_PIN",
                            "object_name": format!("{name}.{pg}"),
                            "diff_type": "EXTRA_PG_PIN",
                            "old_value": "MISSING",
                            "new_value": "LIB_PG",
                            "detail": format!("Liberty Cell {name} 多出 PG Pin {pg}，LEF 未定义"),
                        }));
                    }
                }
            }
        }
    }

    let mut notes = Vec::new();
    if skipped_internal_pins > 0 {
        notes.push(format!("已跳过 Liberty internal 引脚 {skipped_internal_pins} 个"));
    }
    if bus_bracket_normalized {
        notes.push("已对总线括号 <> ↔ [] 做等价归一".to_string());
    }
    if sampled_out_libs > 0 {
        notes.push(format!("另有 {sampled_out_libs} 份 Liberty 按过滤策略跳过未检"));
    }
    if !unverifiable_macros.is_empty() && !hard_problems.is_empty() {
        notes.push(format!(
            "另有 {} 个 Macro 未发现可核实信号 Pin（{}）",
            unverifiable_macros.len(),
            unverifiable_macros.iter().take(5).cloned().collect::<Vec<_>>().join(", ")
        ));
    }
    let note_suffix = if notes.is_empty() {
        String::new()
    } else {
        format!("（{}）", notes.join("；"))
    };

    let coverage = if unverifiable_macros.is_empty() {
        "COMPLETE".to_string()
    } else {
        "PARTIAL".to_string()
    };

    if !hard_problems.is_empty() {
        let all_probs: Vec<String> = hard_problems.into_iter().chain(extra_problems).collect();
        CompareOutcomeTemplate {
            result: "FAIL".into(),
            severity: Some("ERROR".into()),
            coverage,
            detail: format!("{}{note_suffix}", all_probs.join("；")),
            findings,
        }
    } else if !unverifiable_macros.is_empty() {
        let unv_detail = if unverifiable_macros.len() == 1 && extra_problems.is_empty() {
            format!(
                "{}: 未发现可核实的信号 Pin；不能判断一致",
                unverifiable_macros[0]
            )
        } else {
            let mut parts: Vec<String> = unverifiable_macros
                .iter()
                .take(10)
                .map(|m| format!("{m}: 未发现可核实的信号 Pin；不能判断一致"))
                .collect();
            parts.extend(extra_problems);
            format!("{}{note_suffix}", parts.join("；"))
        };
        CompareOutcomeTemplate {
            result: "INCONCLUSIVE".into(),
            severity: Some("WARNING".into()),
            coverage: "PARTIAL".into(),
            detail: unv_detail,
            findings,
        }
    } else if !extra_problems.is_empty() {
        CompareOutcomeTemplate {
            result: "INCONCLUSIVE".into(),
            severity: Some("WARNING".into()),
            coverage,
            detail: format!(
                "待人工复核（仅存在 Liberty 多出引脚）：{}{note_suffix}",
                extra_problems.join("；")
            ),
            findings,
        }
    } else {
        CompareOutcomeTemplate {
            result: "PASS".into(),
            severity: Some("INFO".into()),
            coverage,
            detail: format!(
                "已核对 {checked_count} 个 Macro，共 {total_signal_pins} 个信号 Pin（另含 {total_lef_pg_pins} 个 LEF PG Pin）全部一致{note_suffix}"
            ),
            findings,
        }
    }
}

/// Compare one LEF fact against one Liberty fact (exact parity with `lef_liberty_pin_match.py:compare`).
pub fn compare_lef_liberty_pair(
    lef: &LoadedFact,
    liberty: &LoadedFact,
    lef_key: &str,
    liberty_key: &str,
    check_pg_pins: bool,
    sampled_out_libs: usize,
) -> Value {
    let typed_lef = TypedLefIndex::from_fact(&lef.fact);
    let typed_lib = TypedLibIndex::from_fact(&liberty.fact);
    let tpl = compare_typed_kernel(&typed_lef, &typed_lib, check_pg_pins, sampled_out_libs);
    tpl.materialize(lef_key, liberty_key, &lef.facts_id, &liberty.facts_id)
}

fn target_context_paths(ctx: &CheckContext<'_>, key: &FileKey) -> Vec<String> {
    let mut paths = vec![key.path.clone()];
    if let Some(m) = ctx.target.get(key)
        && let Some(lp) = &m.link_path
        && !lp.is_empty()
        && !paths.contains(lp)
    {
        paths.push(lp.clone());
    }
    paths
}

fn match_view_selector(
    selector: Option<&Value>,
    rel_path: &str,
    ctx_paths: &[String],
    allow_all_overlapping: bool,
) -> bool {
    let Some(obj) = selector.and_then(Value::as_object) else {
        return false;
    };
    let mode = obj
        .get("match_by")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .to_lowercase();
    if mode == "all_overlapping" {
        return allow_all_overlapping;
    }
    let val = obj
        .get("value")
        .and_then(Value::as_str)
        .unwrap_or("")
        .trim()
        .replace('\\', "/");
    if val.is_empty() {
        return false;
    }
    let cands: Vec<String> = if ctx_paths.is_empty() {
        vec![rel_path.replace('\\', "/")]
    } else {
        ctx_paths.iter().map(|s| s.replace('\\', "/")).collect()
    };
    match mode.as_str() {
        "exact" => cands.iter().any(|cp| cp == &val),
        "glob" => cands.iter().any(|cp| matches_any_pattern(cp, &[val.clone()])),
        "dir_context" => {
            let vlow = val.to_lowercase();
            cands
                .iter()
                .any(|cp| extract_dir_context_key(cp).join("/") == vlow)
        }
        "context_basename" => {
            let vlow = val.to_lowercase();
            cands.iter().any(|cp| {
                let base = cp.rsplit('/').next().unwrap_or(cp).to_lowercase();
                let ctx_str = extract_dir_context_key(cp).join("/");
                let key = if ctx_str.is_empty() {
                    base.clone()
                } else {
                    format!("{ctx_str} :: {base}")
                };
                key == vlow || (!vlow.contains("::") && base == vlow)
            })
        }
        _ => false,
    }
}

fn check_cross_lef_signal_consistency(
    candidates: &[(&FileKey, &LoadedFact)],
    target_cells: &HashSet<String>,
) -> Option<bool> {
    if candidates.len() < 2 {
        return Some(true);
    }
    let mut macro_ref: HashMap<String, BTreeMap<String, String>> = HashMap::new();
    for (_, loaded) in candidates {
        let pins_map = extract_lef_signal_pins(&loaded.fact)?;
        for (m, pmap) in pins_map {
            if !target_cells.contains(&m) {
                continue;
            }
            if let Some(prev) = macro_ref.get(&m) {
                if prev != &pmap {
                    return Some(false);
                }
            } else {
                macro_ref.insert(m, pmap);
            }
        }
    }
    Some(true)
}

pub fn run_lef_liberty_pin_match(ctx: &CheckContext<'_>) -> PluginOutput {
    let mut out = PluginOutput::default();
    let params = ctx
        .plugin_params
        .get("LEF_LIBERTY_PIN_MATCH")
        .and_then(Value::as_object);
    let inc_pats: Vec<String> = params
        .and_then(|m| m.get("lef_include_patterns"))
        .and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .filter_map(Value::as_str)
                .map(ToString::to_string)
                .collect()
        })
        .unwrap_or_default();
    let exc_pats: Vec<String> = params
        .and_then(|m| m.get("lef_exclude_patterns"))
        .and_then(Value::as_array)
        .map(|a| {
            a.iter()
                .filter_map(Value::as_str)
                .map(ToString::to_string)
                .collect()
        })
        .unwrap_or_default();
    let multi_policy = params
        .and_then(|m| m.get("multi_lef_policy"))
        .and_then(Value::as_str)
        .unwrap_or("strict")
        .trim()
        .to_lowercase();
    let check_pg_pins = params
        .and_then(|m| m.get("check_pg_pins"))
        .and_then(Value::as_bool)
        .unwrap_or(false);

    let all_lefs: Vec<(&FileKey, &LoadedFact)> = ctx
        .facts
        .iter()
        .filter(|(k, _)| k.view == "LEF")
        .collect();
    let libs: Vec<(&FileKey, &LoadedFact)> = ctx
        .facts
        .iter()
        .filter(|(k, _)| k.view == "LIBERTY")
        .collect();

    if all_lefs.is_empty() {
        out.checks.push(json!({
            "check_id": "LEF_LIBERTY_PIN_MATCH",
            "scope_file_keys": [],
            "result": "INCONCLUSIVE",
            "coverage": "UNKNOWN",
            "facts_refs": [],
            "detail": "未解析到 LEF，接口检查未执行",
        }));
        return out;
    }

    let mut lefs: Vec<(&FileKey, &LoadedFact)> = Vec::new();
    let mut excluded_lefs: Vec<String> = Vec::new();
    for (k, f) in all_lefs {
        let ctx_paths = target_context_paths(ctx, k);
        if !inc_pats.is_empty() && !ctx_paths.iter().any(|cp| matches_any_pattern(cp, &inc_pats)) {
            excluded_lefs.push(k.path.clone());
            continue;
        }
        if !exc_pats.is_empty() && ctx_paths.iter().any(|cp| matches_any_pattern(cp, &exc_pats)) {
            excluded_lefs.push(k.path.clone());
            continue;
        }
        lefs.push((k, f));
    }

    if lefs.is_empty() {
        out.checks.push(json!({
            "check_id": "LEF_LIBERTY_PIN_MATCH",
            "scope_file_keys": excluded_lefs.into_iter().take(20).collect::<Vec<_>>(),
            "result": "INCONCLUSIVE",
            "coverage": "UNKNOWN",
            "facts_refs": [],
            "detail": "全部 LEF 均被 lef_include_patterns / lef_exclude_patterns 过滤，接口检查未执行",
        }));
        return out;
    }

    if libs.is_empty() {
        out.checks.push(json!({
            "check_id": "LEF_LIBERTY_PIN_MATCH",
            "scope_file_keys": lefs.iter().map(|(k, _)| k.path.clone()).take(20).collect::<Vec<_>>(),
            "result": "INCONCLUSIVE",
            "coverage": "UNKNOWN",
            "facts_refs": [],
            "detail": "未解析到 Liberty，接口检查未执行",
        }));
        return out;
    }

    // Precompute typed normalized LEF indexes + inverted Macro -> LEF candidate index ONCE.
    let typed_lefs: Vec<TypedLefIndex> = lefs
        .iter()
        .map(|(_, f)| TypedLefIndex::from_fact(&f.fact))
        .collect();
    let mut macro_to_lefs: HashMap<&str, Vec<usize>> = HashMap::new();
    for (idx, tlef) in typed_lefs.iter().enumerate() {
        for mname in &tlef.macro_names {
            macro_to_lefs.entry(mname.as_str()).or_default().push(idx);
        }
    }
    let lef_ctx_paths: Vec<Vec<String>> = lefs
        .iter()
        .map(|(k, _)| target_context_paths(ctx, k))
        .collect();

    // Per-run Canonical Interface Equivalence cache:
    // `(lef_idx, canonical_lib_interface_digest) -> CompareOutcomeTemplate`
    // 66 identical-interface Corner Liberties evaluate the pin comparison kernel ONCE while
    // emitting 66 distinct, independently auditable per-file CheckResult objects.
    let mut equiv_kernel_cache: HashMap<(usize, [u8; 32]), CompareOutcomeTemplate> =
        HashMap::new();

    for (lib_key, lib_fact) in libs {
        let typed_lib = TypedLibIndex::from_fact(&lib_fact.fact);
        let lib_digest = typed_lib.canonical_interface_digest(check_pg_pins);
        let lib_cells = &typed_lib.cell_names;
        let lib_ctx = target_context_paths(ctx, lib_key);

        let mut emit_pair = |lef_idx: usize, out_checks: &mut Vec<Value>| {
            let (lk, lf) = lefs[lef_idx];
            let tpl = equiv_kernel_cache
                .entry((lef_idx, lib_digest))
                .or_insert_with(|| {
                    compare_typed_kernel(
                        &typed_lefs[lef_idx],
                        &typed_lib,
                        check_pg_pins,
                        ctx.sampled_out_libs,
                    )
                });
            out_checks.push(tpl.materialize(
                &lk.path,
                &lib_key.path,
                &lf.facts_id,
                &lib_fact.facts_id,
            ));
        };

        // Layer 1: Explicit view_pairing rule matching
        let mut explicit_idxs = BTreeSet::new();
        let mut matched_rules = 0usize;
        let mut stale_rule_ids = Vec::new();
        for rule in ctx.view_pairing_rules {
            if rule.get("pair_type").and_then(Value::as_str) != Some("LEF_LIBERTY") {
                continue;
            }
            if !match_view_selector(rule.get("liberty"), &lib_key.path, &lib_ctx, false) {
                continue;
            }
            matched_rules += 1;
            let matched: Vec<usize> = (0..lefs.len())
                .filter(|&i| {
                    match_view_selector(rule.get("lef"), &lefs[i].0.path, &lef_ctx_paths[i], true)
                })
                .collect();
            if matched.is_empty() {
                stale_rule_ids.push(rule["pair_id"].as_str().unwrap_or("未命名规则").to_string());
            } else {
                explicit_idxs.extend(matched);
            }
        }
        if matched_rules > 0 && (!stale_rule_ids.is_empty() || explicit_idxs.len() != 1) {
            out.checks.push(json!({
                "check_id": "LEF_LIBERTY_PIN_MATCH",
                "scope_file_keys": [lib_key.path],
                "result": "INCONCLUSIVE",
                "severity": "WARNING",
                "coverage": "UNKNOWN",
                "facts_refs": [lib_fact.facts_id],
                "detail": format!("人工配对规则无法唯一定位 LEF：{} 条规则，{} 个候选，缺失规则 {:?}；不回退自动配对", matched_rules, explicit_idxs.len(), stale_rule_ids),
            }));
            continue;
        }

        let cand_idxs: Vec<usize> = if matched_rules > 0 {
            explicit_idxs.into_iter().collect()
        } else {
            // O(|cells_in_lib|) inverted-index lookup instead of scanning all LEF macro sets
            let mut overlapping_set = BTreeSet::new();
            for cname in lib_cells {
                if let Some(hit_lefs) = macro_to_lefs.get(cname.as_str()) {
                    overlapping_set.extend(hit_lefs.iter().copied());
                }
            }
            if overlapping_set.is_empty() {
                (0..lefs.len()).collect()
            } else {
                overlapping_set.into_iter().collect()
            }
        };

        // Partition candidates into connected components via Inverted-Index + Union-Find!
        let cand_macro_refs: Vec<&HashSet<String>> =
            cand_idxs.iter().map(|&i| &typed_lefs[i].macro_names).collect();
        let comp_local = group_indices_by_macro_overlap(&cand_macro_refs, lib_cells);

        for local_group in comp_local {
            let group_idxs: Vec<usize> = local_group.into_iter().map(|li| cand_idxs[li]).collect();
            if group_idxs.len() == 1 || multi_policy == "check_all_variants" {
                for idx in group_idxs {
                    emit_pair(idx, &mut out.checks);
                }
                continue;
            }

            // Layer 2: Directory context affinity disambiguation
            let scored: Vec<(usize, (i32, i32, i32, String))> = group_idxs
                .iter()
                .map(|&i| (i, context_match_score(&lef_ctx_paths[i], &lib_ctx)))
                .collect();
            let best_score = scored
                .iter()
                .map(|(_, s)| (s.0, s.1, s.2))
                .max()
                .unwrap_or((0, 0, 0));
            let top_idxs: Vec<usize> = if best_score.0 > 0 {
                scored
                    .iter()
                    .filter(|(_, s)| (s.0, s.1, s.2) == best_score)
                    .map(|(i, _)| *i)
                    .collect()
            } else {
                group_idxs.clone()
            };

            if top_idxs.len() == 1 {
                emit_pair(top_idxs[0], &mut out.checks);
                continue;
            }

            // Layer 3: Cross-LEF signal consistency (if all competing LEFs have identical signal pins)
            let top_cands: Vec<(&FileKey, &LoadedFact)> = top_idxs.iter().map(|&i| lefs[i]).collect();
            if check_cross_lef_signal_consistency(&top_cands, lib_cells) == Some(true) {
                emit_pair(top_idxs[0], &mut out.checks);
                continue;
            }

            // Layer 4: Unresolved multi-LEF ambiguity -> honest INCONCLUSIVE
            let mut scope_keys: Vec<String> = top_idxs.iter().map(|&i| lefs[i].0.path.clone()).collect();
            scope_keys.push(lib_key.path.clone());
            let mut refs: Vec<String> = top_idxs.iter().map(|&i| lefs[i].1.facts_id.clone()).collect();
            refs.push(lib_fact.facts_id.clone());
            out.checks.push(json!({
                "check_id": "LEF_LIBERTY_PIN_MATCH",
                "scope_file_keys": scope_keys,
                "result": "INCONCLUSIVE",
                "severity": "WARNING",
                "coverage": "PARTIAL",
                "facts_refs": refs,
                "detail": format!("存在 {} 份同 Macro 重叠且信号引脚存在差异的候选 LEF，请在 view_pairing.json 中显式指定配对规则", top_idxs.len()),
            }));
        }
    }

    out
}

#[cfg(test)]
mod pairing_contract_tests {
    use super::*;
    use std::path::PathBuf;
    use std::sync::Arc;
    use crate::types::TargetMember;

    #[test]
    fn stale_confirmed_pair_is_inconclusive_without_heuristic_fallback() {
        let lef = FileKey::new("LEF", "actual.lef");
        let lib = FileKey::new("LIBERTY", "cell.lib");
        let members = BTreeMap::from([
            (lef.clone(), TargetMember { version: "D1".into(), path: PathBuf::from("/synthetic/actual.lef"), rel_path: None, link_path: None }),
            (lib.clone(), TargetMember { version: "D1".into(), path: PathBuf::from("/synthetic/cell.lib"), rel_path: None, link_path: None }),
        ]);
        let facts = BTreeMap::from([
            (lef, LoadedFact { facts_id: "lef-facts".into(), fact: Arc::new(json!({"objects":{"macros":[{"name":"BUF_X1","pins":[]}]}})) }),
            (lib, LoadedFact { facts_id: "lib-facts".into(), fact: Arc::new(json!({"objects":{"cells":[{"name":"BUF_X1","pins":[]}]}})) }),
        ]);
        let params = HashMap::new();
        let rules = vec![json!({
            "pair_id":"manual-1", "pair_type":"LEF_LIBERTY",
            "liberty":{"match_by":"exact","value":"cell.lib"},
            "lef":{"match_by":"exact","value":"missing.lef"}
        })];
        let ctx = CheckContext {
            target: &members, baseline: &BTreeMap::new(), facts: &facts,
            plugin_params: &params, pvt_rc_custom_rules: None, view_pairing_rules: &rules,
            explicit_plugins: true, sampled_out_libs: 0, is_incremental: false,
            changed_views: Vec::new(), obtain_baseline: None,
        };
        let output = run_lef_liberty_pin_match(&ctx);
        assert_eq!(output.checks.len(), 1);
        assert_eq!(output.checks[0]["result"], "INCONCLUSIVE");
        assert!(output.checks[0]["detail"].as_str().unwrap().contains("不回退自动配对"));
    }

    #[test]
    fn empty_pin_macro_does_not_drop_prior_macro_failure() {
        let lef = LoadedFact {
            facts_id: "lef-1".into(),
            fact: Arc::new(json!({
                "view": "LEF",
                "parse_status": "COMPLETE",
                "covered_sections": ["MACRO_NAME", "PIN_NAME", "PIN_DIRECTION"],
                "objects": {
                    "macros": [
                        {"name": "A_BAD", "pins": [{"name": "IN", "direction": "INPUT"}, {"name": "OUT", "direction": "OUTPUT"}]},
                        {"name": "B_EMPTY", "pins": [{"name": "VDD", "direction": "INOUT", "use": "POWER"}]}
                    ]
                }
            })),
        };
        let lib = LoadedFact {
            facts_id: "lib-1".into(),
            fact: Arc::new(json!({
                "view": "LIBERTY",
                "parse_status": "COMPLETE",
                "covered_sections": ["CELL_NAME", "PIN_NAME", "PIN_DIRECTION"],
                "objects": {
                    "cells": [
                        {"name": "A_BAD", "pins": [{"name": "IN", "direction": "INPUT"}]},
                        {"name": "B_EMPTY", "pins": []}
                    ]
                }
            })),
        };
        let res = compare_lef_liberty_pair(&lef, &lib, "a.lef", "a.lib", false, 0);
        // Must preserve A_BAD FAIL instead of returning early INCONCLUSIVE on B_EMPTY!
        assert_eq!(res["result"], "FAIL");
        assert_eq!(res["coverage"], "PARTIAL");
        assert!(res["findings"].as_array().unwrap().iter().any(|f| f["object_name"] == "A_BAD.OUT"));
    }

    #[test]
    fn equivalence_kernel_matches_ungrouped_oracle_on_66_corners_and_catches_66th_defect() {
        let lef_key = FileKey::new("LEF", "top.lef");
        let lef_fact = LoadedFact {
            facts_id: "fact_ca_LEF_001".into(),
            fact: Arc::new(json!({
                "view": "LEF",
                "parse_status": "COMPLETE",
                "covered_sections": ["MACRO_NAME", "PIN_NAME", "PIN_DIRECTION", "PIN_USE"],
                "objects": {
                    "macros": [
                        {
                            "name": "INV_X1",
                            "pins": [
                                {"name": "A", "direction": "INPUT"},
                                {"name": "Z", "direction": "OUTPUT"},
                                {"name": "VDD", "direction": "INOUT", "use": "POWER"}
                            ]
                        }
                    ]
                }
            })),
        };
        let mut members = BTreeMap::new();
        let mut facts = BTreeMap::new();
        members.insert(
            lef_key.clone(),
            TargetMember {
                version: "D1".into(),
                path: PathBuf::from("/synthetic/top.lef"),
                rel_path: Some("top.lef".into()),
                link_path: None,
            },
        );
        facts.insert(lef_key.clone(), lef_fact.clone());

        let mut lib_list = Vec::new();
        for i in 1..=66 {
            let path = format!("corner_{i:02}.lib");
            let key = FileKey::new("LIBERTY", path.clone());
            let pins = if i == 66 {
                // 66th Corner has a missing output pin Z!
                json!([{"name": "A", "direction": "INPUT"}])
            } else {
                json!([{"name": "A", "direction": "INPUT"}, {"name": "Z", "direction": "OUTPUT"}])
            };
            let lf = LoadedFact {
                facts_id: format!("fact_ca_LIBERTY_{i:02}"),
                fact: Arc::new(json!({
                    "view": "LIBERTY",
                    "parse_status": "COMPLETE",
                    "covered_sections": ["CELL_NAME", "PIN_NAME", "PIN_DIRECTION", "PG_PIN"],
                    "objects": {
                        "cells": [{
                            "name": "INV_X1",
                            "pins": pins,
                            "pg_pins": [{"name": "VDD", "pg_type": "primary_power"}]
                        }]
                    }
                })),
            };
            members.insert(
                key.clone(),
                TargetMember {
                    version: "D1".into(),
                    path: PathBuf::from(format!("/synthetic/{path}")),
                    rel_path: Some(path),
                    link_path: None,
                },
            );
            facts.insert(key.clone(), lf.clone());
            lib_list.push((key, lf));
        }

        let params = HashMap::from([(
            "LEF_LIBERTY_PIN_MATCH".to_string(),
            json!({"check_pg_pins": true}),
        )]);
        let ctx = CheckContext {
            target: &members,
            baseline: &BTreeMap::new(),
            facts: &facts,
            plugin_params: &params,
            pvt_rc_custom_rules: None,
            view_pairing_rules: &[],
            explicit_plugins: true,
            sampled_out_libs: 0,
            is_incremental: false,
            changed_views: Vec::new(),
            obtain_baseline: None,
        };
        let out = run_lef_liberty_pin_match(&ctx);
        assert_eq!(out.checks.len(), 66);

        // Differential oracle check: every single one of the 66 results MUST match ungrouped compare_lef_liberty_pair!
        for (idx, (lib_key, lib_fact)) in lib_list.iter().enumerate() {
            let expected = compare_lef_liberty_pair(
                &lef_fact,
                lib_fact,
                &lef_key.path,
                &lib_key.path,
                true,
                0,
            );
            assert_eq!(out.checks[idx], expected, "mismatch at corner {}", idx + 1);
        }
        assert_eq!(out.checks[64]["result"], "PASS");
        assert_eq!(out.checks[65]["result"], "FAIL");
        assert_eq!(out.checks[65]["scope_file_keys"][1], "corner_66.lib");
        assert_eq!(out.checks[65]["findings"][0]["path"], "corner_66.lib");
    }
}
