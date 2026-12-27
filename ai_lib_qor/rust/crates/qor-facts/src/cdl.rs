//! CDL / SPICE netlist parser (exact port of `facts/_compat/cdl.py` v2.0 + `facts/registry.py`).

use std::collections::HashMap;
use std::path::Path;

use once_cell::sync::Lazy;
use regex::Regex;
use serde_json::{Value, json};

use crate::error::Result;
use crate::io::read_strict_utf8_with_sha256;

pub const CDL_PARSER_NAME: &str = "src_qor_cdl";
pub const CDL_PARSER_VERSION: &str = "2.0";

static RE_SUBCKT: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?i)^\s*\.SUBCKT\s+(\S+)\s*(.*)$").unwrap());
static RE_ENDS: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?i)^\s*\.ENDS(?:\s+(\S+))?").unwrap());
static RE_INCLUDE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r#"(?i)^\s*\.(?:INCLUDE|INC)\s+["']?([^"'\s]+)"#).unwrap());

fn kind_by_prefix(ch: char) -> &'static str {
    match ch.to_ascii_uppercase() {
        'X' => "subckt",
        'M' => "mos",
        'R' => "resistor",
        'C' => "capacitor",
        'L' => "inductor",
        'D' => "diode",
        'Q' => "bjt",
        'J' => "jfet",
        'V' => "voltage_source",
        'I' => "current_source",
        _ => "device",
    }
}

fn logical_lines(text: &str) -> Vec<(usize, String)> {
    let mut out = Vec::new();
    let mut start_line: Option<usize> = None;
    let mut parts: Vec<String> = Vec::new();

    for (idx, raw) in text.lines().enumerate() {
        let line_no = idx + 1;
        let stripped = raw.trim();
        if stripped.is_empty() || stripped.starts_with('*') {
            continue;
        }
        if let Some(rest) = stripped.strip_prefix('+') {
            if start_line.is_none() {
                start_line = Some(line_no);
            }
            parts.push(rest.trim().to_string());
            continue;
        }
        if !parts.is_empty()
            && let Some(sl) = start_line
        {
            let joined = parts
                .iter()
                .filter(|p| !p.is_empty())
                .cloned()
                .collect::<Vec<_>>()
                .join(" ");
            out.push((sl, joined));
        }
        start_line = Some(line_no);
        parts = vec![stripped.to_string()];
    }
    if !parts.is_empty()
        && let Some(sl) = start_line
    {
        let joined = parts
            .iter()
            .filter(|p| !p.is_empty())
            .cloned()
            .collect::<Vec<_>>()
            .join(" ");
        out.push((sl, joined));
    }
    out
}

fn instance_pins_and_target(kind: &str, tokens: &[&str]) -> (Vec<String>, Option<String>) {
    let non_params: Vec<String> = tokens
        .iter()
        .filter(|t| !t.contains('='))
        .map(|s| (*s).to_string())
        .collect();
    if non_params.is_empty() {
        return (Vec::new(), None);
    }
    match kind {
        "subckt" => (
            non_params[..non_params.len() - 1].to_vec(),
            Some(non_params[non_params.len() - 1].clone()),
        ),
        "mos" => (
            non_params.iter().take(4).cloned().collect(),
            non_params.get(4).cloned(),
        ),
        "resistor" | "capacitor" | "inductor" | "voltage_source" | "current_source" | "diode" => (
            non_params.iter().take(2).cloned().collect(),
            non_params.get(2).cloned(),
        ),
        "bjt" | "jfet" => (
            non_params.iter().take(3).cloned().collect(),
            non_params.get(3).cloned(),
        ),
        _ => (
            non_params[..non_params.len() - 1].to_vec(),
            if non_params.len() > 1 {
                Some(non_params[non_params.len() - 1].clone())
            } else {
                None
            },
        ),
    }
}

struct SubcktRec {
    name: String,
    line_start: usize,
    line_end: Option<usize>,
    pins: Vec<String>,
    instances: Vec<Value>,
}

/// Parse CDL or SPICE file returning `(raw_sha256, facts_payload)`.
pub fn parse_netlist_file(path: &Path, view_name: &str) -> Result<(String, Value)> {
    let (raw_sha256, text, _) = read_strict_utf8_with_sha256(path)?;
    let facts = parse_netlist_text(&text, view_name)?;
    Ok((raw_sha256, facts))
}

/// Parse decoded CDL or SPICE text directly (zero disk I/O).
pub fn parse_netlist_text(text: &str, view_name: &str) -> Result<Value> {
    let mut subckts: Vec<SubcktRec> = Vec::new();
    let mut subckt_index: HashMap<String, usize> = HashMap::new();
    let mut includes: Vec<Value> = Vec::new();
    let mut current: Option<usize> = None;

    for (line_no, line) in logical_lines(text) {
        if let Some(caps) = RE_INCLUDE.captures(&line) {
            includes.push(json!({
                "file": &caps[1],
                "line": line_no,
            }));
            continue;
        }
        if let Some(caps) = RE_SUBCKT.captures(&line) {
            let name = caps[1].to_string();
            let pins: Vec<String> = caps[2].split_whitespace().map(ToString::to_string).collect();
            let rec = SubcktRec {
                name: name.clone(),
                line_start: line_no,
                line_end: None,
                pins,
                instances: Vec::new(),
            };
            let idx = if let Some(&existing) = subckt_index.get(&name) {
                subckts[existing] = rec;
                existing
            } else {
                let i = subckts.len();
                subckts.push(rec);
                subckt_index.insert(name, i);
                i
            };
            current = Some(idx);
            continue;
        }
        if RE_ENDS.is_match(&line)
            && let Some(idx) = current
        {
            subckts[idx].line_end = Some(line_no);
            current = None;
            continue;
        }
        if let Some(idx) = current {
            let tokens: Vec<&str> = line.split_whitespace().collect();
            if tokens.is_empty() || tokens[0].starts_with('.') {
                continue;
            }
            let name = tokens[0];
            let kind = name.chars().next().map(kind_by_prefix).unwrap_or("device");
            let (pins, target) = instance_pins_and_target(kind, &tokens[1..]);
            let subckt_name = subckts[idx].name.clone();
            subckts[idx].instances.push(json!({
                "name": name,
                "kind": kind,
                "target": target,
                "pins": pins,
                "pin_count": pins.len(),
                "line": line_no,
                "subckt": subckt_name,
            }));
        }
    }

    let subckt_values: Vec<Value> = subckts
        .into_iter()
        .map(|s| {
            let icnt = s.instances.len();
            let pcnt = s.pins.len();
            json!({
                "name": s.name,
                "line_start": s.line_start,
                "line_end": s.line_end,
                "pins": s.pins,
                "pin_count": pcnt,
                "instances": s.instances,
                "instance_count": icnt,
                "device_count": icnt,
            })
        })
        .collect();

    let facts = json!({
        "view": view_name,
        "parser": {
            "name": CDL_PARSER_NAME,
            "version": CDL_PARSER_VERSION,
        },
        "parse_status": "PARTIAL",
        "covered_sections": ["SUBCIRCUIT_OBSERVATIONS", "INSTANCE_OBSERVATIONS"],
        "units": {},
        "objects": {
            "subcircuits": subckt_values,
            "includes": includes,
        },
    });

    Ok(facts)
}
