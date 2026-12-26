//! Strict pre-validated Liberty (.lib / .lib.gz) FileFacts extractor for `ai_lib_qor`.
//!
//! Pre-ingestion guards on top of `liberty-db v0.17.5`:
//! 1. Single-pass raw-file SHA-256 (matching Python `_HashingBinaryReader`).
//! 2. Gzip decompression by magic bytes (`0x1f 0x8b`), independent of file extension.
//! 3. Strict UTF-8 validation (no silent lossy `\u{FFFD}` substitution).
//! 4. Top-level scanner verifying no trailing garbage after closing `}` and detecting
//!    multiple `library(...)` blocks in a single file.

use flate2::read::MultiGzDecoder;
use liberty_db::{
    DefaultCtx, Library,
    pin::{Bus, Bundle, Pin},
    table::{TableCtx as _, TableLookUp},
    timing::TimingTableLookUp,
};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeMap, BTreeSet, HashMap},
    env,
    fs,
    io::Read,
    path::Path,
    process::ExitCode,
};

const TOOL_VERSION: &str = "0.1.0";
const LIBERTY_DB_VERSION: &str = "0.17.5";

/// Read file once, return `(raw_sha256_hex, decompressed_bytes)`.
fn read_and_hash(path: &Path) -> Result<(String, Vec<u8>), String> {
    let raw = fs::read(path).map_err(|e| format!("[IO_ERROR] Failed to read {}: {e}", path.display()))?;
    let mut hasher = Sha256::new();
    hasher.update(&raw);
    let sha256 = format!("{:x}", hasher.finalize());

    let plain = if raw.len() >= 2 && raw[0] == 0x1f && raw[1] == 0x8b {
        let mut decoder = MultiGzDecoder::new(&raw[..]);
        let mut out = Vec::with_capacity(raw.len().saturating_mul(4));
        decoder
            .read_to_end(&mut out)
            .map_err(|e| format!("[GZIP_INVALID] Failed to decompress gzip {}: {e}", path.display()))?;
        out
    } else {
        raw
    };
    Ok((sha256, plain))
}

/// Skip whitespace, `/* ... */` block comments, and `// ...` line comments starting at `pos`.
/// Returns `(next_pos, line_num)` or Err on unclosed block comment.
fn skip_ws_and_comments(bytes: &[u8], mut pos: usize, mut line: usize) -> Result<(usize, usize), String> {
    let n = bytes.len();
    while pos < n {
        let b = bytes[pos];
        if b == b'\n' {
            line += 1;
            pos += 1;
        } else if b.is_ascii_whitespace() {
            pos += 1;
        } else if b == b'/' && pos + 1 < n && bytes[pos + 1] == b'*' {
            let start_line = line;
            pos += 2;
            let mut closed = false;
            while pos + 1 < n {
                if bytes[pos] == b'\n' {
                    line += 1;
                }
                if bytes[pos] == b'*' && bytes[pos + 1] == b'/' {
                    pos += 2;
                    closed = true;
                    break;
                }
                pos += 1;
            }
            if !closed {
                return Err(format!("[SYNTAX_TRUNCATED] Unclosed block comment starting at line {start_line}"));
            }
        } else if b == b'/' && pos + 1 < n && bytes[pos + 1] == b'/' {
            pos += 2;
            while pos < n && bytes[pos] != b'\n' {
                pos += 1;
            }
        } else {
            break;
        }
    }
    Ok((pos, line))
}

/// Scan all top-level `library(...) { ... }` byte ranges while strictly rejecting
/// any non-whitespace/non-comment garbage before, between, or after top-level library blocks.
fn scan_top_level_libraries(text: &str) -> Result<Vec<(usize, usize)>, String> {
    let bytes = text.as_bytes();
    let n = bytes.len();
    let mut pos = 0usize;
    let mut line = 1usize;
    let mut blocks = Vec::new();

    loop {
        (pos, line) = skip_ws_and_comments(bytes, pos, line)?;
        if pos >= n {
            break;
        }
        let block_start = pos;
        let block_start_line = line;

        // Check keyword `library` (case-insensitive) followed by whitespace or `(`
        let is_library_kw = pos + 7 <= n
            && bytes[pos..pos + 7].eq_ignore_ascii_case(b"library")
            && (pos + 7 == n || bytes[pos + 7].is_ascii_whitespace() || bytes[pos + 7] == b'(');

        if !is_library_kw {
            let preview_end = (pos + 64).min(n);
            let mut preview = text[pos..preview_end].replace('\n', "\\n");
            if preview_end < n {
                preview.push_str("...");
            }
            if blocks.is_empty() {
                return Err(format!(
                    "[INVALID_HEADER] Expected top-level `library(...)` at line {block_start_line}, found: `{preview}`"
                ));
            }
            return Err(format!(
                "[TRAILING_GARBAGE] Unexpected trailing content after library block at line {block_start_line}: `{preview}`"
            ));
        }

        // Advance to matching `{` ... `}`, properly handling strings, comments, and `\"` escapes
        let mut depth = 0usize;
        let mut saw_open_brace = false;
        let mut in_string = false;
        let mut escape = false;

        while pos < n {
            let b = bytes[pos];
            if in_string {
                if escape {
                    escape = false;
                } else if b == b'\\' {
                    escape = true;
                } else if b == b'"' {
                    in_string = false;
                }
                if b == b'\n' {
                    line += 1;
                }
                pos += 1;
                continue;
            }
            if b == b'"' {
                in_string = true;
                pos += 1;
                continue;
            }
            if b == b'/' && pos + 1 < n && (bytes[pos + 1] == b'*' || bytes[pos + 1] == b'/') {
                (pos, line) = skip_ws_and_comments(bytes, pos, line)?;
                continue;
            }
            if b == b'\n' {
                line += 1;
                pos += 1;
                continue;
            }
            if b == b'{' {
                depth += 1;
                saw_open_brace = true;
                pos += 1;
                continue;
            }
            if b == b'}' {
                if depth == 0 {
                    return Err(format!(
                        "[TRAILING_GARBAGE] Unexpected stray `}}` at line {line}"
                    ));
                }
                depth -= 1;
                pos += 1;
                if saw_open_brace && depth == 0 {
                    blocks.push((block_start, pos));
                    break;
                }
                continue;
            }
            pos += 1;
        }

        if !saw_open_brace || depth != 0 {
            return Err(format!(
                "[SYNTAX_TRUNCATED] Unclosed `library(...)` block starting at line {block_start_line}"
            ));
        }
    }

    if blocks.is_empty() {
        return Err("[NO_LIBRARY] No top-level `library(...)` block found".to_string());
    }
    Ok(blocks)
}

fn summarize_timing_lut(tbl: &TimingTableLookUp<DefaultCtx>, include_values: bool) -> Value {
    let template = tbl.extra_ctx.lut_template().as_ref().map(|t| t.name.clone());
    let mut min_v: Option<f64> = None;
    let mut max_v: Option<f64> = None;
    for &v in &tbl.values {
        if v.is_finite() {
            min_v = Some(min_v.map_or(v, |m| m.min(v)));
            max_v = Some(max_v.map_or(v, |m| m.max(v)));
        }
    }
    let mut obj = Map::new();
    obj.insert("name".into(), json!(tbl.name));
    if let Some(t) = template {
        obj.insert("template".into(), json!(t));
    }
    obj.insert("index_1_len".into(), json!(tbl.index_1.len()));
    obj.insert("index_2_len".into(), json!(tbl.index_2.len()));
    obj.insert("values_len".into(), json!(tbl.values.len()));
    if let Some(v) = min_v {
        obj.insert("min".into(), json!(v));
    }
    if let Some(v) = max_v {
        obj.insert("max".into(), json!(v));
    }
    if !tbl.lvf_moments_values.is_empty() {
        obj.insert("lvf_moments_len".into(), json!(tbl.lvf_moments_values.len()));
    }
    if !tbl.lvf_early_late_values.is_empty() {
        obj.insert("lvf_early_late_len".into(), json!(tbl.lvf_early_late_values.len()));
    }
    if include_values {
        obj.insert("index_1".into(), json!(tbl.index_1));
        obj.insert("index_2".into(), json!(tbl.index_2));
        obj.insert("values".into(), json!(tbl.values));
    }
    Value::Object(obj)
}

fn summarize_table_lookup(tbl: &TableLookUp<DefaultCtx>, include_values: bool) -> Value {
    let template = tbl.extra_ctx.lut_template().as_ref().map(|t| t.name.clone());
    let mut min_v: Option<f64> = None;
    let mut max_v: Option<f64> = None;
    for &v in &tbl.values.inner {
        if v.is_finite() {
            min_v = Some(min_v.map_or(v, |m| m.min(v)));
            max_v = Some(max_v.map_or(v, |m| m.max(v)));
        }
    }
    let mut obj = Map::new();
    obj.insert("name".into(), json!(tbl.name));
    if let Some(t) = template {
        obj.insert("template".into(), json!(t));
    }
    obj.insert("index_1_len".into(), json!(tbl.index_1.len()));
    obj.insert("index_2_len".into(), json!(tbl.index_2.len()));
    obj.insert("values_len".into(), json!(tbl.values.inner.len()));
    if let Some(v) = min_v {
        obj.insert("min".into(), json!(v));
    }
    if let Some(v) = max_v {
        obj.insert("max".into(), json!(v));
    }
    if include_values {
        obj.insert("index_1".into(), json!(tbl.index_1));
        obj.insert("index_2".into(), json!(tbl.index_2));
        obj.insert("values".into(), json!(tbl.values.inner));
    }
    Value::Object(obj)
}

#[derive(Default)]
struct SectionTracker {
    has_pg_pins: bool,
    has_op_conds: bool,
    has_units: bool,
    has_cell_area: bool,
    has_cell_footprint: bool,
    has_pin_function: bool,
    has_pin_capacitance: bool,
    has_buses: bool,
    has_timing_arcs: bool,
    has_timing_luts: bool,
    has_leakage_power: bool,
    has_internal_power: bool,
}

fn build_pin_obj(
    cell_name: &str,
    pin: &Pin<DefaultCtx>,
    inherited_dir: Option<&str>,
    include_lut_values: bool,
    tracker: &mut SectionTracker,
) -> Result<Value, String> {
    let dir_str = match &pin.direction {
        Some(d) => d.to_string(),
        None => match inherited_dir {
            Some(d) => d.to_string(),
            None => return Err(format!("[MISSING_DIRECTION] {cell_name}/{} 缺少方向", pin.name)),
        },
    };
    let mut obj = Map::new();
    obj.insert("name".into(), json!(pin.name));
    obj.insert("direction".into(), json!(dir_str));

    if let Some(func) = &pin.function {
        tracker.has_pin_function = true;
        obj.insert("function".into(), json!(func.to_string()));
    }
    if let Some(c) = pin.capacitance {
        tracker.has_pin_capacitance = true;
        obj.insert("capacitance".into(), json!(c));
    }
    if let Some(c) = pin.rise_capacitance {
        tracker.has_pin_capacitance = true;
        obj.insert("rise_capacitance".into(), json!(c));
    }
    if let Some(c) = pin.fall_capacitance {
        tracker.has_pin_capacitance = true;
        obj.insert("fall_capacitance".into(), json!(c));
    }
    if let Some(c) = pin.max_capacitance {
        tracker.has_pin_capacitance = true;
        obj.insert("max_capacitance".into(), json!(c));
    }

    // Timing arcs (P0) + Timing LUT summary (P1)
    if !pin.timing.is_empty() {
        let mut arcs = Vec::new();
        for t in &pin.timing {
            let mut arc = Map::new();
            let mut rpins: Vec<String> = t.related_pin.inner.iter().cloned().collect();
            rpins.sort();
            arc.insert("related_pin".into(), json!(rpins));
            if let Some(tt) = &t.timing_type {
                arc.insert("timing_type".into(), json!(tt.to_string()));
            }
            if let Some(ts) = &t.timing_sense {
                arc.insert("timing_sense".into(), json!(ts.to_string()));
            }
            if let Some(w) = &t.when {
                arc.insert("when".into(), json!(w.to_string()));
            }

            let mut luts = Map::new();
            for (k, tbl_opt) in [
                ("cell_rise", &t.cell_rise),
                ("cell_fall", &t.cell_fall),
                ("rise_transition", &t.rise_transition),
                ("fall_transition", &t.fall_transition),
                ("rise_constraint", &t.rise_constraint),
                ("fall_constraint", &t.fall_constraint),
            ] {
                if let Some(tbl) = tbl_opt {
                    tracker.has_timing_luts = true;
                    luts.insert(k.into(), summarize_timing_lut(tbl, include_lut_values));
                }
            }
            if !luts.is_empty() {
                arc.insert("luts".into(), Value::Object(luts));
            }
            arcs.push(Value::Object(arc));
        }
        if !arcs.is_empty() {
            tracker.has_timing_arcs = true;
            obj.insert("timing_arcs".into(), Value::Array(arcs));
        }
    }

    // Internal power (P1)
    if !pin.internal_power.is_empty() {
        let mut ip_rows = Vec::new();
        for ip in &pin.internal_power {
            let mut row = Map::new();
            let mut rpins: Vec<String> = ip.related_pin.inner.iter().cloned().collect();
            rpins.sort();
            if !rpins.is_empty() {
                row.insert("related_pin".into(), json!(rpins));
            }
            let mut pgpins: Vec<String> = ip.related_pg_pin.inner.iter().cloned().collect();
            pgpins.sort();
            if !pgpins.is_empty() {
                row.insert("related_pg_pin".into(), json!(pgpins));
            }
            if let Some(w) = &ip.when {
                row.insert("when".into(), json!(w.to_string()));
            }
            if let Some(rp) = &ip.rise_power {
                row.insert("rise_power".into(), summarize_table_lookup(rp, include_lut_values));
            }
            if let Some(fp) = &ip.fall_power {
                row.insert("fall_power".into(), summarize_table_lookup(fp, include_lut_values));
            }
            if let Some(p) = &ip.power {
                row.insert("power".into(), summarize_table_lookup(p, include_lut_values));
            }
            ip_rows.push(Value::Object(row));
        }
        if !ip_rows.is_empty() {
            tracker.has_internal_power = true;
            obj.insert("internal_power".into(), Value::Array(ip_rows));
        }
    }

    Ok(Value::Object(obj))
}

fn expand_bus_pins(
    lib: &Library<DefaultCtx>,
    cell_name: &str,
    bus: &Bus<DefaultCtx>,
    include_lut_values: bool,
    tracker: &mut SectionTracker,
    seen_pins: &mut BTreeSet<String>,
    out_pins: &mut Vec<Value>,
) -> Result<Value, String> {
    let parent_dir = bus.direction.as_ref().map(|d| d.to_string());
    let ctx = bus.bus_type.ctx.as_ref();
    let lib_bt = lib.r#type.get(&bus.bus_type.name);
    let bit_width = ctx.map(|c| c.bit_width).or_else(|| lib_bt.map(|b| b.bit_width));
    let bit_from = ctx.map(|c| c.bit_from).or_else(|| lib_bt.map(|b| b.bit_from));
    let bit_to = ctx.map(|c| c.bit_to).or_else(|| lib_bt.map(|b| b.bit_to));

    let mut member_names = Vec::new();

    if !bus.pin.is_empty() {
        for bpin in &bus.pin {
            if !seen_pins.insert(bpin.name.clone()) {
                return Err(format!("[DUPLICATE_PIN] {cell_name}/{} Pin 名称重复", bpin.name));
            }
            member_names.push(bpin.name.clone());
            out_pins.push(build_pin_obj(
                cell_name,
                bpin,
                parent_dir.as_deref(),
                include_lut_values,
                tracker,
            )?);
        }
    } else if let (Some(bf), Some(bt), Some(dir)) = (bit_from, bit_to, parent_dir.as_deref()) {
        // Match `_compat/liberty.py`: expand bus range when no explicit member pins are declared
        let count = bf.abs_diff(bt) + 1;
        if count == 0 || count > 4096 {
            return Err(format!("[BUS_INVALID] {cell_name}/{} bus width out of range ({count})", bus.name));
        }
        let mut bit = bf as isize;
        let target = bt as isize;
        let step = if bf >= bt { -1isize } else { 1isize };
        loop {
            let member_name = format!("{}[{bit}]", bus.name);
            if !seen_pins.insert(member_name.clone()) {
                return Err(format!("[DUPLICATE_PIN] {cell_name}/{member_name} Pin 名称重复"));
            }
            member_names.push(member_name.clone());
            let mut obj = Map::new();
            obj.insert("name".into(), json!(member_name));
            obj.insert("direction".into(), json!(dir));
            if let Some(c) = bus.capacitance {
                tracker.has_pin_capacitance = true;
                obj.insert("capacitance".into(), json!(c));
            }
            out_pins.push(Value::Object(obj));
            if bit == target {
                break;
            }
            bit += step;
        }
    } else {
        return Err(format!(
            "[BUS_INCOMPLETE] {cell_name}/{} 缺少显式成员引脚或可展开 bus_type/direction",
            bus.name
        ));
    }

    let mut bus_obj = Map::new();
    bus_obj.insert("name".into(), json!(bus.name));
    bus_obj.insert("bus_type".into(), json!(bus.bus_type.name));
    if let Some(w) = bit_width {
        bus_obj.insert("bit_width".into(), json!(w));
    }
    if let Some(f) = bit_from {
        bus_obj.insert("bit_from".into(), json!(f));
    }
    if let Some(t) = bit_to {
        bus_obj.insert("bit_to".into(), json!(t));
    }
    if let Some(d) = parent_dir {
        bus_obj.insert("direction".into(), json!(d));
    }
    bus_obj.insert("member_pins".into(), json!(member_names));
    Ok(Value::Object(bus_obj))
}

fn expand_bundle_pins(
    cell_name: &str,
    bundle: &Bundle<DefaultCtx>,
    include_lut_values: bool,
    tracker: &mut SectionTracker,
    seen_pins: &mut BTreeSet<String>,
    out_pins: &mut Vec<Value>,
) -> Result<(), String> {
    let parent_dir = bundle.direction.as_ref().map(|d| d.to_string());
    let mut explicit_names = BTreeSet::new();
    for bpin in &bundle.pin {
        if !seen_pins.insert(bpin.name.clone()) {
            return Err(format!("[DUPLICATE_PIN] {cell_name}/{} Pin 名称重复", bpin.name));
        }
        explicit_names.insert(bpin.name.clone());
        out_pins.push(build_pin_obj(
            cell_name,
            bpin,
            parent_dir.as_deref(),
            include_lut_values,
            tracker,
        )?);
    }
    for m in &bundle.members {
        if explicit_names.contains(m) {
            continue;
        }
        let Some(dir) = parent_dir.as_deref() else {
            return Err(format!("[MISSING_DIRECTION] {cell_name}/{m} bundle 成员缺少方向"));
        };
        if !seen_pins.insert(m.clone()) {
            return Err(format!("[DUPLICATE_PIN] {cell_name}/{m} Pin 名称重复"));
        }
        let mut obj = Map::new();
        obj.insert("name".into(), json!(m));
        obj.insert("direction".into(), json!(dir));
        out_pins.push(Value::Object(obj));
    }
    Ok(())
}

fn extract_facts(
    path: &Path,
    allow_pg: bool,
    include_lut_values: bool,
    allow_multi_library: bool,
) -> Result<Value, String> {
    let (raw_sha256, plain_bytes) = read_and_hash(path)?;

    // Pre-check 1: strict UTF-8 (no silent lossy conversion!)
    let text = String::from_utf8(plain_bytes).map_err(|e| {
        let valid_up_to = e.utf8_error().valid_up_to();
        format!("[UTF8_INVALID] Non-UTF-8 byte sequence at byte offset {valid_up_to}: {}", e.utf8_error())
    })?;

    // Pre-check 2: top-level library blocks + trailing garbage / multi-library guard
    let blocks = scan_top_level_libraries(&text)?;
    if blocks.len() > 1 && !allow_multi_library {
        return Err(format!(
            "[MULTI_LIBRARY] Found {} top-level library(...) blocks in {} (strict single-library check failed)",
            blocks.len(),
            path.display()
        ));
    }

    let mut units_map = BTreeMap::<String, String>::new();
    let mut op_conds = Vec::<Value>::new();
    let mut cells = Vec::<Value>::new();
    let mut seen_cells = BTreeSet::<String>::new();
    let mut lib_metas = Vec::<Value>::new();
    let mut tracker = SectionTracker::default();

    for (start, end) in &blocks {
        let slice = &text[*start..*end];
        let lib = Library::<DefaultCtx>::parse_lib(slice, Some(path))
            .map_err(|e| format!("[PARSE_ERROR] {e}"))?;

        // Units (P0)
        units_map.insert("time".into(), lib.time_unit.to_string());
        units_map.insert("voltage".into(), lib.voltage_unit.to_string());
        if let Some(u) = &lib.current_unit {
            units_map.insert("current".into(), u.to_string());
        }
        if let Some(u) = &lib.pulling_resistance_unit {
            units_map.insert("pulling_resistance".into(), u.to_string());
        }
        if let Some(u) = &lib.capacitive_load_unit {
            units_map.insert("capacitive_load".into(), u.to_string());
        }
        if let Some(u) = &lib.leakage_power_unit {
            units_map.insert("leakage_power".into(), u.to_string());
        }
        if !units_map.is_empty() {
            tracker.has_units = true;
        }

        // Voltage map lookup for PG pin resolution
        let mut voltage_map_lookup = HashMap::<String, f64>::new();
        let mut voltage_map_json = Map::new();
        for vm in &lib.voltage_map {
            voltage_map_lookup.insert(vm.name.clone(), vm.voltage);
            voltage_map_json.insert(vm.name.clone(), json!(vm.voltage));
        }

        let lib_name_joined = lib.name.join(",");
        let mut meta = Map::new();
        meta.insert("name".into(), json!(lib_name_joined));
        meta.insert("delay_model".into(), json!(lib.delay_model.to_string()));
        if let Some(doc) = &lib.default_operating_conditions {
            meta.insert("default_operating_conditions".into(), json!(doc));
        }
        if let Some(v) = lib.nom_process {
            meta.insert("nom_process".into(), json!(v));
        }
        if let Some(v) = lib.nom_voltage {
            meta.insert("nom_voltage".into(), json!(v));
        }
        if let Some(v) = lib.nom_temperature {
            meta.insert("nom_temperature".into(), json!(v));
        }
        if !voltage_map_json.is_empty() {
            meta.insert("voltage_map".into(), Value::Object(voltage_map_json));
        }
        meta.insert(
            "template_counts".into(),
            json!({
                "lu_table": lib.lu_table_template.len(),
                "power_lut": lib.power_lut_template.len(),
                "output_current": lib.output_current_template.len(),
                "compact_lut": lib.compact_lut_template.len(),
            }),
        );
        lib_metas.push(Value::Object(meta));

        // Operating conditions (exact parity with registry.py)
        if !lib.operating_conditions.is_empty() {
            let mut ocs: Vec<_> = lib.operating_conditions.iter().collect();
            ocs.sort_by(|a, b| a.name.cmp(&b.name));
            for oc in ocs {
                let mut entry = Map::new();
                entry.insert("name".into(), json!(oc.name));
                entry.insert("process".into(), json!(oc.process));
                entry.insert("voltage".into(), json!(oc.voltage));
                entry.insert("temperature".into(), json!(oc.temperature));
                if let Some(tt) = &oc.tree_type {
                    entry.insert("tree_type".into(), json!(tt.to_string()));
                }
                op_conds.push(Value::Object(entry));
                tracker.has_op_conds = true;
            }
        } else if lib.nom_voltage.is_some() || lib.nom_temperature.is_some() || lib.nom_process.is_some() {
            let mut entry = Map::new();
            let oc_name = lib
                .default_operating_conditions
                .clone()
                .unwrap_or_else(|| "nominal".to_string());
            entry.insert("name".into(), json!(oc_name));
            entry.insert("source".into(), json!("library_nominal"));
            if let Some(v) = lib.nom_process {
                entry.insert("process".into(), json!(v));
            }
            if let Some(v) = lib.nom_voltage {
                entry.insert("voltage".into(), json!(v));
            }
            if let Some(v) = lib.nom_temperature {
                entry.insert("temperature".into(), json!(v));
            }
            op_conds.push(Value::Object(entry));
            tracker.has_op_conds = true;
        }

        // Cells
        for cell in &lib.cell {
            if !seen_cells.insert(cell.name.clone()) {
                return Err(format!("[DUPLICATE_CELL] Cell 名称重复: {}", cell.name));
            }
            let mut seen_pins = BTreeSet::<String>::new();
            let mut pin_objs = Vec::<Value>::new();

            for pin in &cell.pin {
                if !seen_pins.insert(pin.name.clone()) {
                    return Err(format!("[DUPLICATE_PIN] {}/{} Pin 名称重复", cell.name, pin.name));
                }
                pin_objs.push(build_pin_obj(
                    &cell.name,
                    pin,
                    None,
                    include_lut_values,
                    &mut tracker,
                )?);
            }

            let mut bus_objs = Vec::<Value>::new();
            for bus in &cell.bus {
                tracker.has_buses = true;
                bus_objs.push(expand_bus_pins(
                    &lib,
                    &cell.name,
                    bus,
                    include_lut_values,
                    &mut tracker,
                    &mut seen_pins,
                    &mut pin_objs,
                )?);
            }

            for bundle in &cell.bundle {
                expand_bundle_pins(
                    &cell.name,
                    bundle,
                    include_lut_values,
                    &mut tracker,
                    &mut seen_pins,
                    &mut pin_objs,
                )?;
            }

            let mut cell_obj = Map::new();
            cell_obj.insert("name".into(), json!(cell.name));
            cell_obj.insert("pins".into(), Value::Array(pin_objs));

            if let Some(area) = cell.area {
                tracker.has_cell_area = true;
                cell_obj.insert("area".into(), json!(area));
            }
            if let Some(fp) = &cell.cell_footprint {
                tracker.has_cell_footprint = true;
                cell_obj.insert("cell_footprint".into(), json!(fp));
            }
            if let Some(lp) = cell.cell_leakage_power {
                tracker.has_leakage_power = true;
                cell_obj.insert("cell_leakage_power".into(), json!(lp));
            }
            if !cell.leakage_power.is_empty() {
                tracker.has_leakage_power = true;
                let lps: Vec<Value> = cell
                    .leakage_power
                    .iter()
                    .map(|lp| {
                        let mut r = Map::new();
                        r.insert("value".into(), json!(lp.value));
                        if let Some(w) = &lp.when {
                            r.insert("when".into(), json!(w.to_string()));
                        }
                        let mut pg: Vec<String> = lp.related_pg_pin.inner.iter().cloned().collect();
                        pg.sort();
                        if !pg.is_empty() {
                            r.insert("related_pg_pin".into(), json!(pg));
                        }
                        Value::Object(r)
                    })
                    .collect();
                cell_obj.insert("leakage_power".into(), Value::Array(lps));
            }
            if !bus_objs.is_empty() {
                cell_obj.insert("buses".into(), Value::Array(bus_objs));
            }

            if allow_pg && !cell.pg_pin.is_empty() {
                let mut pgs: Vec<_> = cell.pg_pin.iter().collect();
                pgs.sort_by(|a, b| a.name.cmp(&b.name));
                let pg_list: Vec<Value> = pgs
                    .into_iter()
                    .map(|pg| {
                        let mut row = Map::new();
                        row.insert("name".into(), json!(pg.name));
                        row.insert("pg_type".into(), json!(pg.pg_type.to_string()));
                        if !pg.voltage_name.is_empty() {
                            row.insert("voltage_name".into(), json!(pg.voltage_name));
                            if let Some(&v) = voltage_map_lookup.get(&pg.voltage_name) {
                                row.insert("voltage".into(), json!(v));
                            }
                        }
                        Value::Object(row)
                    })
                    .collect();
                if !pg_list.is_empty() {
                    tracker.has_pg_pins = true;
                    cell_obj.insert("pg_pins".into(), Value::Array(pg_list));
                }
            }

            cells.push(Value::Object(cell_obj));
        }
    }

    if cells.is_empty() {
        return Err("[NO_CELLS] Liberty 不含可确认 Cell".to_string());
    }

    let mut sections = vec!["CELL_NAME", "PIN_NAME", "PIN_DIRECTION"];
    if tracker.has_pg_pins { sections.push("PG_PIN"); }
    if tracker.has_op_conds { sections.push("OPERATING_CONDITIONS"); }
    if tracker.has_units { sections.push("UNITS"); }
    if tracker.has_cell_area { sections.push("CELL_AREA"); }
    if tracker.has_cell_footprint { sections.push("CELL_FOOTPRINT"); }
    if tracker.has_pin_function { sections.push("PIN_FUNCTION"); }
    if tracker.has_pin_capacitance { sections.push("PIN_CAPACITANCE"); }
    if tracker.has_buses { sections.push("BUS"); }
    if tracker.has_timing_arcs { sections.push("TIMING_ARC"); }
    if tracker.has_timing_luts { sections.push("TIMING_LUT"); }
    if tracker.has_leakage_power { sections.push("LEAKAGE_POWER"); }
    if tracker.has_internal_power { sections.push("INTERNAL_POWER"); }

    let mut objects = Map::new();
    objects.insert("cells".into(), Value::Array(cells));
    if !op_conds.is_empty() {
        objects.insert("operating_conditions".into(), Value::Array(op_conds));
    }
    if lib_metas.len() == 1 {
        objects.insert("library_meta".into(), lib_metas.remove(0));
    } else if !lib_metas.is_empty() {
        objects.insert("library_meta".into(), json!({ "libraries": lib_metas }));
    }

    Ok(json!({
        "raw_sha256": raw_sha256,
        "facts": {
            "view": "LIBERTY",
            "parser": {
                "name": "liberty_db_rs",
                "version": format!("{LIBERTY_DB_VERSION}+tool-{TOOL_VERSION}")
            },
            "parse_status": "COMPLETE",
            "covered_sections": sections,
            "units": units_map,
            "objects": Value::Object(objects),
        }
    }))
}

fn main() -> ExitCode {
    let args: Vec<String> = env::args().collect();
    let mut allow_pg = false;
    let mut include_lut_values = false;
    let mut allow_multi_library = false;
    let mut file_path: Option<String> = None;

    for arg in args.iter().skip(1) {
        match arg.as_str() {
            "--version" | "-V" => {
                println!("liberty-facts {TOOL_VERSION} (liberty-db {LIBERTY_DB_VERSION})");
                return ExitCode::SUCCESS;
            }
            "--allow-pg" => allow_pg = true,
            "--include-lut-values" => include_lut_values = true,
            "--allow-multi-library" => allow_multi_library = true,
            "--help" | "-h" => {
                eprintln!(
                    "Usage: liberty-facts [--allow-pg] [--include-lut-values] [--allow-multi-library] <path.lib[.gz]>"
                );
                return ExitCode::SUCCESS;
            }
            other if !other.starts_with('-') && file_path.is_none() => {
                file_path = Some(other.to_string());
            }
            other => {
                eprintln!("[CLI_ERROR] Unexpected argument: {other}");
                return ExitCode::from(2);
            }
        }
    }

    let Some(fp) = file_path else {
        eprintln!("[CLI_ERROR] Missing input Liberty file path");
        return ExitCode::from(2);
    };

    match extract_facts(Path::new(&fp), allow_pg, include_lut_values, allow_multi_library) {
        Ok(val) => {
            println!("{}", serde_json::to_string(&val).unwrap());
            ExitCode::SUCCESS
        }
        Err(msg) => {
            eprintln!("{msg}");
            ExitCode::FAILURE
        }
    }
}
