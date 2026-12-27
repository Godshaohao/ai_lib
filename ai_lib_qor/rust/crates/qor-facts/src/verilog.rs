//! Verilog lightweight RTL interface parser (exact port of `facts/_compat/verilog.py` v2.3).

use std::collections::{HashMap, HashSet};
use std::path::Path;

use once_cell::sync::Lazy;
use regex::Regex;
use serde_json::{Map, Value, json};

use crate::error::Result;
use crate::io::read_strict_utf8_with_sha256;

pub const VERILOG_PARSER_NAME: &str = "src_qor_verilog";
pub const VERILOG_PARSER_VERSION: &str = "2.3";

static RE_BLOCK_COMMENT: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?s)/\*.*?\*/").unwrap());
static RE_LINE_COMMENT: Lazy<Regex> = Lazy::new(|| Regex::new(r"//[^\n]*").unwrap());
static RE_MODULE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?s)\bmodule\s+([A-Za-z_][\w$]*)\s*(?:#\s*\(.*?\)\s*)?\((.*?)\)\s*;").unwrap()
});
static RE_ENDMODULE: Lazy<Regex> = Lazy::new(|| Regex::new(r"\bendmodule\b").unwrap());
static RE_DECL: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?is)\b(input|output|inout)\b\s*(?:wire|reg|logic)?\s*(\[[^\]]+\])?\s*([^;]+);")
        .unwrap()
});
static RE_RANGE: Lazy<Regex> = Lazy::new(|| Regex::new(r"\[\s*([^:\]]+)\s*:\s*([^\]]+)\s*\]").unwrap());
static RE_PORT: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)^(?:(input|output|inout)\s+)?(?:(?:wire|reg|logic|bit|signed|unsigned)\s+)*(\[[^\]]+\])?\s*([A-Za-z_][\w$]*)$").unwrap()
});

fn strip_comments(text: &str) -> String {
    let no_block = RE_BLOCK_COMMENT.replace_all(text, "");
    RE_LINE_COMMENT.replace_all(&no_block, "").into_owned()
}

fn parse_width(range_text: Option<&str>) -> Value {
    let Some(r) = range_text else {
        return json!(1);
    };
    let Some(caps) = RE_RANGE.captures(r) else {
        return json!(r);
    };
    if let (Ok(a), Ok(b)) = (caps[1].trim().parse::<i64>(), caps[2].trim().parse::<i64>()) {
        json!(a.abs_diff(b) + 1)
    } else {
        json!(r)
    }
}

struct PortRec {
    name: String,
    direction: Option<String>,
    width: Value,
    declared_range: Option<String>,
}

struct ModuleRec {
    name: String,
    ports: Vec<PortRec>,
    port_index: HashMap<String, usize>,
    port_order: Vec<String>,
}

/// Parse Verilog / SystemVerilog file returning `(raw_sha256, facts_payload)`.
pub fn parse_verilog_file(path: &Path) -> Result<(String, Value)> {
    let (raw_sha256, text, _) = read_strict_utf8_with_sha256(path)?;
    let facts = parse_verilog_text(&text)?;
    Ok((raw_sha256, facts))
}

/// Parse decoded Verilog / SystemVerilog text directly (zero disk I/O).
pub fn parse_verilog_text(text: &str) -> Result<Value> {
    let clean = strip_comments(text);

    let headers: Vec<regex::Captures<'_>> = RE_MODULE.captures_iter(&clean).collect();
    let ends: Vec<regex::Match<'_>> = RE_ENDMODULE.find_iter(&clean).collect();

    let mut modules: Vec<ModuleRec> = Vec::new();
    let mut mod_index: HashMap<String, usize> = HashMap::new();
    let mut end_index = 0usize;

    for (idx, mm) in headers.iter().enumerate() {
        let full = mm.get(0).unwrap();
        let name = mm[1].to_string();
        let header = &mm[2];

        let m_idx = if let Some(&existing) = mod_index.get(&name) {
            modules[existing] = ModuleRec {
                name: name.clone(),
                ports: Vec::new(),
                port_index: HashMap::new(),
                port_order: Vec::new(),
            };
            existing
        } else {
            let i = modules.len();
            modules.push(ModuleRec {
                name: name.clone(),
                ports: Vec::new(),
                port_index: HashMap::new(),
                port_order: Vec::new(),
            });
            mod_index.insert(name, i);
            i
        };

        let mut inherited_dir: Option<String> = None;
        let mut inherited_range: Option<String> = None;

        let flat_header = header.replace('\n', " ");
        for raw_port in flat_header.split(',').map(str::trim).filter(|s| !s.is_empty()) {
            let Some(caps) = RE_PORT.captures(raw_port) else {
                continue;
            };
            let direction = caps.get(1).map(|m| m.as_str().to_lowercase());
            let rng = caps.get(2).map(|m| m.as_str().to_string());
            let pname = caps[3].to_string();

            if let Some(d) = direction {
                inherited_dir = Some(d);
                inherited_range = rng;
            }
            let width = if inherited_dir.is_some() {
                parse_width(inherited_range.as_deref())
            } else {
                Value::Null
            };
            let rec = PortRec {
                name: pname.clone(),
                direction: inherited_dir.clone(),
                width,
                declared_range: inherited_range.clone(),
            };
            if let Some(&existing_p) = modules[m_idx].port_index.get(&pname) {
                modules[m_idx].ports[existing_p] = rec;
            } else {
                let pi = modules[m_idx].ports.len();
                modules[m_idx].ports.push(rec);
                modules[m_idx].port_index.insert(pname.clone(), pi);
            }
            modules[m_idx].port_order.push(pname);
        }

        while end_index < ends.len() && ends[end_index].start() < full.end() {
            end_index += 1;
        }
        let end = ends.get(end_index);
        let next_header = headers
            .get(idx + 1)
            .map(|h| h.get(0).unwrap().start())
            .unwrap_or(clean.len());
        let Some(end_m) = end else {
            continue;
        };
        if end_m.start() > next_header {
            continue;
        }

        let mut declared: HashSet<String> = modules[m_idx]
            .ports
            .iter()
            .filter(|p| p.direction.is_some())
            .map(|p| p.name.clone())
            .collect();

        let body = &clean[full.end()..end_m.start()];
        for decl in RE_DECL.captures_iter(body) {
            let dir = decl[1].to_lowercase();
            let rng = decl.get(2).map(|m| m.as_str().to_string());
            let names = &decl[3];
            for tok in names.split(',') {
                let pname = tok.trim();
                if !modules[m_idx].port_index.contains_key(pname) || declared.contains(pname) {
                    continue;
                }
                declared.insert(pname.to_string());
                let pi = modules[m_idx].port_index[pname];
                modules[m_idx].ports[pi].direction = Some(dir.clone());
                modules[m_idx].ports[pi].width = parse_width(rng.as_deref());
                modules[m_idx].ports[pi].declared_range = rng.clone();
            }
        }
    }

    let module_values: Vec<Value> = modules
        .into_iter()
        .map(|m| {
            let mut ports_map = Map::new();
            for p in m.ports {
                ports_map.insert(
                    p.name.clone(),
                    json!({
                        "name": p.name,
                        "direction": p.direction,
                        "width": p.width,
                        "declared_range": p.declared_range,
                    }),
                );
            }
            json!({
                "name": m.name,
                "ports": Value::Object(ports_map),
                "port_order": m.port_order,
                "parameters": [],
            })
        })
        .collect();

    let facts = json!({
        "view": "VERILOG",
        "parser": {
            "name": VERILOG_PARSER_NAME,
            "version": VERILOG_PARSER_VERSION,
        },
        "parse_status": "PARTIAL",
        "covered_sections": ["MODULE_NAME", "PORT_OBSERVATIONS"],
        "units": {},
        "objects": {
            "modules": module_values,
        },
    });

    Ok(facts)
}
