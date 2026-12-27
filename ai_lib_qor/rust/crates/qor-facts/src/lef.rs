//! LEF parser (exact port of `facts/_compat/lef.py` v2.6 + `facts/registry.py:parse_lef`).

use std::collections::{HashMap, HashSet};
use std::path::Path;

use once_cell::sync::Lazy;
use regex::Regex;
use serde_json::{Map, Value, json};

use crate::error::{FactsError, Result};
use crate::io::read_strict_utf8_with_sha256;

pub const LEF_PARSER_NAME: &str = "src_qor_lef";
pub const LEF_PARSER_VERSION: &str = "2.6";
pub const ADAPTER_VERSION: &str = "1.1";
pub const LEF_FULL_VERSION: &str = "2.6+adapter-1.1";

static RE_MACRO_START: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?i)^\s*MACRO\s+(?P<name>\S+)").unwrap());
static RE_END: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?i)^\s*END(?:\s+(?P<name>\S+))?").unwrap());
static RE_SIZE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?i)^\s*SIZE\s+(?P<x>[-\d.]+)\s+BY\s+(?P<y>[-\d.]+)\s*;").unwrap());
static RE_PIN_START: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?i)^\s*PIN\s+(?P<name>\S+)").unwrap());
static RE_PORT: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?i)^\s*PORT\b").unwrap());
static RE_DIRECTION: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)^\s*DIRECTION\s+(?P<direction>\S+(?:\s+TRISTATE)?)\s*;").unwrap()
});
static RE_USE: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?i)^\s*USE\s+(?P<use>\S+)\s*;").unwrap());
static RE_SHAPE: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?i)^\s*SHAPE\s+(?P<shape>\S+)\s*;").unwrap());
static RE_LAYER_START: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?i)^\s*LAYER\s+(?P<layer>\S+)\s*;?\s*$").unwrap());
static RE_LAYER_REF: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?i)^\s*LAYER\s+(?P<layer>\S+)\s*;").unwrap());
static RE_RECT: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)^\s*RECT\s+(?P<x1>[-\d.]+)\s+(?P<y1>[-\d.]+)\s+(?P<x2>[-\d.]+)\s+(?P<y2>[-\d.]+)\s*;")
        .unwrap()
});
static RE_OBS: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?i)^\s*OBS\b").unwrap());
static RE_ANTENNA: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?i)^\s*(?P<key>ANTENNA\w+)\s+(?P<value>.+?)\s*;").unwrap());
static RE_PROP_START: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?i)^PROPERTYDEFINITIONS\b").unwrap());
static RE_PROP_END: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?i)^END\s+PROPERTYDEFINITIONS\b").unwrap());
static RE_AUX_START: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"(?i)^(VIA|VIARULE|SITE|NONDEFAULTRULE)\s+(\S+)").unwrap());
static RE_UNSUP_GEOM: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)^(POLYGON|PATH|VIA|RECT\s+(MASK|ITERATE)|LAYER\s+\S+\s+(EXCEPTPGNET|SPACING|DESIGNRULEWIDTH))\b")
        .unwrap()
});

struct LefStmt {
    _line: usize,
    text: String,
    valid: bool,
}

fn lef_statements(text: &str) -> Vec<LefStmt> {
    let mut out = Vec::new();
    let mut buffer = String::new();
    let mut quoted = false;
    let mut escaped = false;
    let mut start = 1usize;

    for (idx, raw) in text.split('\n').enumerate() {
        let line_no = idx + 1;
        let trimmed_eol = raw.trim_end_matches('\r');
        if buffer.is_empty() {
            start = line_no;
        }
        for ch in trimmed_eol.chars() {
            if !quoted && ch == '#' {
                break;
            }
            buffer.push(ch);
            if quoted && escaped {
                escaped = false;
            } else if quoted && ch == '\\' {
                escaped = true;
            } else if ch == '"' {
                quoted = !quoted;
            } else if !quoted && ch == ';' {
                let s = buffer.trim().to_string();
                out.push(LefStmt {
                    _line: start,
                    text: s,
                    valid: true,
                });
                buffer.clear();
                start = line_no;
            }
        }
        if quoted {
            buffer.push('\n');
            escaped = false;
        } else {
            let s = buffer.trim().to_string();
            if !s.is_empty() {
                out.push(LefStmt {
                    _line: start,
                    text: s,
                    valid: true,
                });
            }
            buffer.clear();
        }
    }
    if !buffer.is_empty() {
        out.push(LefStmt {
            _line: start,
            text: buffer.trim().to_string(),
            valid: false,
        });
    }
    out
}

#[derive(Default)]
struct ParsedPin {
    name: String,
    direction: Option<String>,
    use_kind: Option<String>,
    port_count: usize,
}

#[derive(Default)]
struct ParsedMacro {
    name: String,
    size: Option<[f64; 2]>,
    pins: Vec<ParsedPin>,
    pin_index: HashMap<String, usize>,
}

fn normalize_upper_ws(s: &str) -> String {
    s.to_uppercase()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}

/// Parse a LEF file (`.lef` or `.lef.gz`) returning `(raw_sha256, facts_payload)`.
pub fn parse_lef_file(path: &Path, allow_pg: bool) -> Result<(String, Value)> {
    let (raw_sha256, text, _) = read_strict_utf8_with_sha256(path)?;
    let facts = parse_lef_text(&text, allow_pg)?;
    Ok((raw_sha256, facts))
}

/// Parse decoded LEF text directly (zero disk I/O).
pub fn parse_lef_text(text: &str, allow_pg: bool) -> Result<Value> {
    let stmts = lef_statements(text);

    let mut macros: Vec<ParsedMacro> = Vec::new();
    let mut macro_order: Vec<String> = Vec::new();
    let mut macro_index: HashMap<String, usize> = HashMap::new();

    let mut current_macro: Option<usize> = None;
    let mut current_pin: Option<usize> = None;
    let mut current_tech_layer: Option<String> = None;
    let mut in_pin_port = false;
    let mut in_obs = false;
    let mut in_properties = false;
    let mut auxiliary_block: Option<String> = None;

    let mut duplicate_pin = false;
    let mut malformed = false;

    for stmt in stmts {
        let line = stmt.text.as_str();
        if line.is_empty() {
            continue;
        }
        if !stmt.valid {
            malformed = true;
            continue;
        }
        if RE_MACRO_START.is_match(line)
            && (current_macro.is_some() || auxiliary_block.is_some() || current_tech_layer.is_some())
        {
            malformed = true;
            continue;
        }
        if let Some(aux) = &auxiliary_block {
            if let Some(caps) = RE_END.captures(line)
                && caps.name("name").map(|m| m.as_str()) == Some(aux.as_str())
            {
                auxiliary_block = None;
            }
            continue;
        }
        if in_properties {
            if RE_PROP_END.is_match(line) {
                in_properties = false;
            }
            continue;
        }
        if current_macro.is_none() && RE_PROP_START.is_match(line) {
            in_properties = true;
            continue;
        }
        if (in_pin_port || in_obs) && RE_UNSUP_GEOM.is_match(line) {
            // Tracked for geometry coverage in _compat/lef.py; does not break interface_complete
        }

        if let Some(tl) = &current_tech_layer {
            if let Some(caps) = RE_END.captures(line)
                && caps.name("name").map(|m| m.as_str()) == Some(tl.as_str())
            {
                current_tech_layer = None;
            }
            continue;
        }

        if current_macro.is_none() {
            if let Some(caps) = RE_AUX_START.captures(line) {
                auxiliary_block = Some(caps[2].to_string());
                continue;
            }
            if let Some(caps) = RE_LAYER_START.captures(line) {
                current_tech_layer = Some(caps["layer"].to_string());
                continue;
            }
            if let Some(caps) = RE_MACRO_START.captures(line) {
                let name = caps["name"].to_string();
                macro_order.push(name.clone());
                let idx = if let Some(&existing) = macro_index.get(&name) {
                    macros[existing] = ParsedMacro {
                        name: name.clone(),
                        ..Default::default()
                    };
                    existing
                } else {
                    let i = macros.len();
                    macros.push(ParsedMacro {
                        name: name.clone(),
                        ..Default::default()
                    });
                    macro_index.insert(name, i);
                    i
                };
                current_macro = Some(idx);
                continue;
            }
            continue;
        }

        let m_idx = current_macro.unwrap();

        if let Some(p_idx) = current_pin {
            if RE_PIN_START.is_match(line) || RE_MACRO_START.is_match(line) {
                malformed = true;
                continue;
            }
            if RE_PORT.is_match(line) {
                if in_pin_port {
                    malformed = true;
                }
                in_pin_port = true;
                macros[m_idx].pins[p_idx].port_count += 1;
                continue;
            }
            if let Some(caps) = RE_END.captures(line) {
                let end_name = caps.name("name").map(|m| m.as_str());
                let pin_name = macros[m_idx].pins[p_idx].name.as_str();
                if end_name == Some(pin_name) || (end_name.is_none() && !in_pin_port) {
                    if in_pin_port || end_name.is_none() {
                        malformed = true;
                    }
                    current_pin = None;
                    in_pin_port = false;
                    continue;
                }
                if end_name.is_none() && in_pin_port {
                    in_pin_port = false;
                    continue;
                }
                malformed = true;
                continue;
            }
            if let Some(caps) = RE_DIRECTION.captures(line) {
                macros[m_idx].pins[p_idx].direction = Some(normalize_upper_ws(&caps["direction"]));
                continue;
            }
            if let Some(caps) = RE_USE.captures(line) {
                macros[m_idx].pins[p_idx].use_kind = Some(normalize_upper_ws(&caps["use"]));
                continue;
            }
            if RE_SHAPE.is_match(line)
                || RE_LAYER_REF.is_match(line)
                || RE_RECT.is_match(line)
                || RE_ANTENNA.is_match(line)
            {
                continue;
            }
            continue;
        }

        if in_obs {
            if let Some(caps) = RE_END.captures(line) {
                let end_name = caps.name("name").map(|m| m.as_str());
                if end_name.is_none() || end_name.is_some_and(|n| n.eq_ignore_ascii_case("OBS")) {
                    in_obs = false;
                    continue;
                }
            }
            continue;
        }

        if let Some(caps) = RE_END.captures(line)
            && caps.name("name").map(|m| m.as_str()) == Some(macros[m_idx].name.as_str())
        {
            current_macro = None;
            continue;
        }
        if let Some(caps) = RE_SIZE.captures(line) {
            let x: f64 = caps["x"]
                .parse()
                .map_err(|_| FactsError::Parse(format!("非法 SIZE X: {}", &caps["x"])))?;
            let y: f64 = caps["y"]
                .parse()
                .map_err(|_| FactsError::Parse(format!("非法 SIZE Y: {}", &caps["y"])))?;
            macros[m_idx].size = Some([x, y]);
            continue;
        }
        if let Some(caps) = RE_PIN_START.captures(line) {
            let pname = caps["name"].to_string();
            if macros[m_idx].pin_index.contains_key(&pname) {
                duplicate_pin = true;
            }
            let pidx = if let Some(&existing) = macros[m_idx].pin_index.get(&pname) {
                macros[m_idx].pins[existing] = ParsedPin {
                    name: pname.clone(),
                    ..Default::default()
                };
                existing
            } else {
                let i = macros[m_idx].pins.len();
                macros[m_idx].pins.push(ParsedPin {
                    name: pname.clone(),
                    ..Default::default()
                });
                macros[m_idx].pin_index.insert(pname, i);
                i
            };
            current_pin = Some(pidx);
            in_pin_port = false;
            continue;
        }
        if RE_OBS.is_match(line) {
            in_obs = true;
            continue;
        }
    }

    let complete = !(malformed
        || current_macro.is_some()
        || current_pin.is_some()
        || in_obs
        || in_properties
        || current_tech_layer.is_some()
        || auxiliary_block.is_some());
    let unique = macro_order.len() == macro_order.iter().collect::<HashSet<_>>().len();
    let interface_complete = complete && unique && !duplicate_pin;

    if !complete || !unique || !interface_complete {
        return Err(FactsError::Parse("LEF 结构不完整或解析覆盖不足".into()));
    }

    let mut result = Vec::with_capacity(macros.len());
    let mut seen_macros = HashSet::new();
    for m in macros {
        if !seen_macros.insert(m.name.clone()) {
            return Err(FactsError::Parse("Macro 名称重复".into()));
        }
        let Some([sx, sy]) = m.size else {
            return Err(FactsError::Parse(format!("{} 缺少可确认 SIZE", m.name)));
        };
        let mut pins_out = Vec::with_capacity(m.pins.len());
        let mut seen_pins = HashSet::new();
        for p in m.pins {
            if !seen_pins.insert(p.name.clone()) {
                return Err(FactsError::Parse("Pin 名称重复".into()));
            }
            let use_str = p.use_kind.as_deref().unwrap_or("").to_uppercase();
            if (use_str == "POWER" || use_str == "GROUND") && !allow_pg {
                return Err(FactsError::Parse(format!(
                    "{}/{} 是电源引脚，v3 事实无法保留 Pin 类型",
                    m.name, p.name
                )));
            }
            let Some(dir) = p.direction else {
                return Err(FactsError::Parse(format!("{}/{} 缺少方向", m.name, p.name)));
            };
            let mut row = Map::new();
            row.insert("name".into(), json!(p.name));
            row.insert("direction".into(), json!(dir));
            if allow_pg && !use_str.is_empty() {
                row.insert("use".into(), json!(use_str));
            }
            pins_out.push(Value::Object(row));
        }
        result.push(json!({
            "name": m.name,
            "size_um": [sx, sy],
            "pins": pins_out,
        }));
    }

    if result.is_empty() {
        return Err(FactsError::Parse("LEF 不含可确认 Macro".into()));
    }

    let mut sections = vec!["MACRO_NAME", "MACRO_SIZE", "PIN_NAME", "PIN_DIRECTION"];
    if allow_pg {
        sections.push("PIN_USE");
    }

    let facts = json!({
        "view": "LEF",
        "parser": {
            "name": LEF_PARSER_NAME,
            "version": LEF_FULL_VERSION,
        },
        "parse_status": "COMPLETE",
        "covered_sections": sections,
        "units": { "distance": "um" },
        "objects": { "macros": result },
    });

    Ok(facts)
}
