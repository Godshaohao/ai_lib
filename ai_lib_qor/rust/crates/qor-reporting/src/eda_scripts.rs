//! Read-only EDA check script generator (PrimeTime / Innovus `.csh`) powered by `minijinja 2`.
//!
//! CRITICAL: Explicitly uses `AutoEscape::None` so shell redirections (`>`, `<< 'EOF'`, `&`, `"`)
//! are NEVER HTML-escaped and EDA scripts stay 100% syntactically valid.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};

use minijinja::{AutoEscape, Environment};
use once_cell::sync::Lazy;
use qor_application::{load_deliveries, load_effective_history};
use qor_sources::layout::library_folder;
use qor_sources::timestamps::utc_text;
use qor_versions::is_symlink;
use regex::Regex;
use serde_json::{Value, json};

use crate::error::{ReportingError, Result};

const BUILTIN_PT_CHECK: &str =
    include_str!("../../../../src/ai_lib_qor/reporting/script_templates/pt_check.csh.j2");
const BUILTIN_INNOVUS_CHECK: &str =
    include_str!("../../../../src/ai_lib_qor/reporting/script_templates/innovus_check.csh.j2");

static SAFE_TPL_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$").unwrap());
static UNSAFE_OUT_DIR_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r#"["'`$;|&\[\]{}()<>\\\r\n\x00]"#).unwrap());

fn normalize_template_name(raw: &str) -> Result<String> {
    let mut name = raw.trim();
    if let Some(s) = name.strip_suffix(".csh.j2") {
        name = s;
    } else if let Some(s) = name.strip_suffix(".csh") {
        name = s;
    }
    if name.is_empty() || name == "." || name == ".." || !SAFE_TPL_RE.is_match(name) {
        return Err(ReportingError::Invalid(format!("脚本模板名称无效: {raw}")));
    }
    Ok(name.to_string())
}

fn load_template_source(work: &Path, name: &str) -> Result<(String, String)> {
    // Workspace override first (`<work>/script_templates/<name>.csh.j2` or `.csh`)
    let ws_dir = work.join("script_templates");
    if ws_dir.is_dir() && !is_symlink(&ws_dir) {
        for suffix in [".csh.j2", ".csh"] {
            let cand = ws_dir.join(format!("{name}{suffix}"));
            if cand.is_file() && !is_symlink(&cand) {
                let text = fs::read_to_string(&cand).map_err(|e| ReportingError::Io {
                    context: format!("读取工作区模板 {}", cand.display()),
                    source: e,
                })?;
                return Ok((text, format!("workspace:script_templates/{name}{suffix}")));
            }
        }
    }
    match name {
        "pt_check" => Ok((BUILTIN_PT_CHECK.to_string(), "builtin:pt_check.csh.j2".into())),
        "innovus_check" => Ok((
            BUILTIN_INNOVUS_CHECK.to_string(),
            "builtin:innovus_check.csh.j2".into(),
        )),
        _ => Err(ReportingError::Invalid(format!(
            "未找到脚本模板: {name}（可用内置模板：pt_check, innovus_check）"
        ))),
    }
}

pub fn render_eda_script(
    work: &Path,
    vendor: &str,
    library: &str,
    revision: Option<&str>,
    template: &str,
    output_dir: &str,
    business_ip: Option<&str>,
) -> Result<String> {
    let name = normalize_template_name(template)?;
    if output_dir.trim().is_empty() || UNSAFE_OUT_DIR_RE.is_match(output_dir) {
        return Err(ReportingError::Invalid(format!(
            "output_dir 包含不安全 Shell 字符: {output_dir}"
        )));
    }
    let (src, template_source) = load_template_source(work, &name)?;

    let folder = library_folder(work, vendor, library)?;
    let deliveries = load_deliveries(&folder, vendor, library)?;
    let history = load_effective_history(&folder, library, business_ip)?;
    if history.is_empty() {
        return Err(ReportingError::Invalid("该库尚无有效版本".into()));
    }
    let eff_doc = if let Some(rev) = revision {
        history
            .iter()
            .find(|(_, _, d)| d.get("revision").and_then(Value::as_str) == Some(rev))
            .map(|(_, _, d)| d)
            .ok_or_else(|| ReportingError::Invalid(format!("未找到有效版本: {rev}")))?
    } else {
        &history.last().unwrap().2
    };

    let eff_rev = eff_doc["revision"].as_str().unwrap_or("");
    let mut db_files = Vec::new();
    let mut lib_files = Vec::new();
    let mut lef_files = Vec::new();
    let mut verilog_files = Vec::new();
    let mut cdl_files = Vec::new();
    let mut deliveries_used: BTreeSet<String> = BTreeSet::new();

    if let Some(views) = eff_doc.get("views").and_then(Value::as_object) {
        for (view, versions) in views {
            let Some(vmap) = versions.as_object() else {
                continue;
            };
            for (ver, paths) in vmap {
                deliveries_used.insert(ver.clone());
                let d_root = deliveries
                    .get(ver)
                    .and_then(|d| d.get("root"))
                    .and_then(Value::as_str)
                    .unwrap_or("");
                let Some(arr) = paths.as_array() else {
                    continue;
                };
                for rel in arr.iter().filter_map(Value::as_str) {
                    let abs = PathBuf::from(d_root)
                        .join(rel)
                        .to_string_lossy()
                        .into_owned();
                    let row = json!({
                        "view": view,
                        "version": ver,
                        "relative_path": rel,
                        "absolute_path": abs,
                    });
                    match view.as_str() {
                        "DB" => db_files.push(row),
                        "LIBERTY" => lib_files.push(row),
                        "LEF" => lef_files.push(row),
                        "VERILOG" => verilog_files.push(row),
                        "CDL" | "SPICE" => cdl_files.push(row),
                        _ => {}
                    }
                }
            }
        }
    }

    let mut counts: BTreeMap<&str, usize> = BTreeMap::new();
    counts.insert("DB", db_files.len());
    counts.insert("LIBERTY", lib_files.len());
    counts.insert("LEF", lef_files.len());
    counts.insert("VERILOG", verilog_files.len());
    counts.insert("CDL", cdl_files.len());

    let mut env = Environment::new();
    // NEVER HTML-escape EDA csh/Tcl scripts!
    env.set_auto_escape_callback(|_| AutoEscape::None);
    env.add_template(&name, &src)?;
    let tmpl = env.get_template(&name)?;
    let rendered = tmpl.render(json!({
        "vendor": vendor,
        "library": library,
        "business_ip": business_ip,
        "ip_type": eff_doc.get("ip_type").cloned().unwrap_or(Value::Null),
        "revision": eff_rev,
        "generated_at": utc_text(None),
        "template": name,
        "template_source": template_source,
        "output_dir": output_dir,
        "deliveries_used": deliveries_used.into_iter().collect::<Vec<_>>(),
        "counts": counts,
        "db_files": db_files,
        "lib_files": lib_files,
        "lef_files": lef_files,
        "verilog_files": verilog_files,
        "cdl_files": cdl_files,
    }))?;

    Ok(rendered)
}
