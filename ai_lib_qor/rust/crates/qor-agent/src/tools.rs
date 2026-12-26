use crate::error::{AgentError, Result};
use crate::sessions::list_review_notes;
use crate::skills::{SkillSummary, discover_skills, get_skill_by_name};
use qor_application::acceptance_status;
use qor_checks::{builtin_plugins, parse_pvt_from_path, pvt_parsed_to_json};
use qor_reporting::{build_report_viewmodel, render_eda_script};
use qor_sources::layout::library_folder;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use std::fs;
use std::path::{Path, PathBuf};

/// Hard cap on any single tool response returned to an LLM (16 KiB).
pub const MAX_TOOL_OUTPUT_BYTES: usize = 16 * 1024;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ToolDescriptor {
    pub name: &'static str,
    pub read_only: bool,
    pub description: &'static str,
    pub parameters_schema: Value,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ToolExecutionResult {
    pub tool: String,
    pub truncated: bool,
    pub byte_len: usize,
    pub output: String,
}

pub fn list_advisor_tools() -> Vec<ToolDescriptor> {
    vec![
        ToolDescriptor {
            name: "list_libraries",
            read_only: true,
            description: "List known vendor/library scopes stored in the work directory (never scans RAW).",
            parameters_schema: json!({"type": "object", "properties": {}, "additionalProperties": false}),
        },
        ToolDescriptor {
            name: "get_library_status",
            read_only: true,
            description: "Read saved L2 effective revision, L3 file index summary, and latest check status for a library.",
            parameters_schema: json!({
                "type": "object",
                "properties": {
                    "vendor": {"type": "string"},
                    "library": {"type": "string"}
                },
                "required": ["vendor", "library"]
            }),
        },
        ToolDescriptor {
            name: "get_acceptance_status",
            read_only: true,
            description: "Read current human acceptance pointer and pending 2PC state for a library.",
            parameters_schema: json!({
                "type": "object",
                "properties": {
                    "vendor": {"type": "string"},
                    "library": {"type": "string"}
                },
                "required": ["vendor", "library"]
            }),
        },
        ToolDescriptor {
            name: "read_latest_check_report",
            read_only: true,
            description: "Build a concise ReportViewModel summary from the latest saved check report for a library.",
            parameters_schema: json!({
                "type": "object",
                "properties": {
                    "vendor": {"type": "string"},
                    "library": {"type": "string"},
                    "max_findings": {"type": "integer", "minimum": 1, "maximum": 100}
                },
                "required": ["vendor", "library"]
            }),
        },
        ToolDescriptor {
            name: "parse_pvt_paths",
            read_only: true,
            description: "Run the linear PVT/RC lexer on one or more library file paths.",
            parameters_schema: json!({
                "type": "object",
                "properties": {
                    "paths": {"type": "array", "items": {"type": "string"}}
                },
                "required": ["paths"]
            }),
        },
        ToolDescriptor {
            name: "list_plugins",
            read_only: true,
            description: "List built-in QoR check plugins and their data requirements.",
            parameters_schema: json!({"type": "object", "properties": {}, "additionalProperties": false}),
        },
        ToolDescriptor {
            name: "read_review_notes",
            read_only: true,
            description: "Read persistent engineer review notes recorded in log/review_notes.jsonl.",
            parameters_schema: json!({
                "type": "object",
                "properties": {
                    "vendor": {"type": "string"},
                    "library": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100}
                },
                "required": ["vendor", "library"]
            }),
        },
        ToolDescriptor {
            name: "export_eda_script_preview",
            read_only: true,
            description: "Render a PrimeTime or Innovus EDA check script preview from the saved L2 effective revision.",
            parameters_schema: json!({
                "type": "object",
                "properties": {
                    "vendor": {"type": "string"},
                    "library": {"type": "string"},
                    "template": {"type": "string", "enum": ["pt_check", "innovus_check"]},
                    "revision_id": {"type": "string"}
                },
                "required": ["vendor", "library", "template"]
            }),
        },
        ToolDescriptor {
            name: "list_skills",
            read_only: true,
            description: "List all dynamically loaded pd_lib_agent specialized Skills (name, category, description, references).",
            parameters_schema: json!({"type": "object", "properties": {}, "additionalProperties": false}),
        },
        ToolDescriptor {
            name: "read_skill",
            read_only: true,
            description: "Read the full SKILL.md playbook of a specialized pd_lib_agent Skill by name (16 KiB capped).",
            parameters_schema: json!({
                "type": "object",
                "properties": {
                    "name": {"type": "string"}
                },
                "required": ["name"]
            }),
        },
        ToolDescriptor {
            name: "search_docs_and_notes",
            read_only: true,
            description: "Dual-path retrieval across review notes, check report details, and saved library documentation snippets.",
            parameters_schema: json!({
                "type": "object",
                "properties": {
                    "vendor": {"type": "string"},
                    "library": {"type": "string"},
                    "query": {"type": "string"}
                },
                "required": ["vendor", "library", "query"]
            }),
        },
    ]
}

pub fn truncate_utf8_to_limit(text: &str, max_bytes: usize) -> (String, bool) {
    if text.len() <= max_bytes {
        return (text.to_string(), false);
    }
    let notice = "\n...[TRUNCATED: exceeded 16 KiB tool output limit]";
    let budget = max_bytes.saturating_sub(notice.len());
    let mut end = budget.min(text.len());
    while end > 0 && !text.is_char_boundary(end) {
        end -= 1;
    }
    let mut out = text[..end].to_string();
    out.push_str(notice);
    (out, true)
}

pub fn execute_tool(
    work_root: &Path,
    tool_name: &str,
    args: &Value,
) -> Result<ToolExecutionResult> {
    let raw_val = match tool_name {
        "list_libraries" => tool_list_libraries(work_root)?,
        "get_library_status" => {
            let (vendor, library) = require_scope(args)?;
            tool_library_status(work_root, &vendor, &library)?
        }
        "get_acceptance_status" => {
            let (vendor, library) = require_scope(args)?;
            acceptance_status(work_root, &vendor, &library, 20, None)?
        }
        "read_latest_check_report" => {
            let (vendor, library) = require_scope(args)?;
            let max_findings = args
                .get("max_findings")
                .and_then(Value::as_u64)
                .unwrap_or(30) as usize;
            tool_read_latest_check_report(work_root, &vendor, &library, max_findings)?
        }
        "parse_pvt_paths" => {
            let paths = args
                .get("paths")
                .and_then(Value::as_array)
                .ok_or_else(|| AgentError::InvalidArgument("missing paths array".to_string()))?;
            let items: Vec<Value> = paths
                .iter()
                .filter_map(Value::as_str)
                .map(|p| {
                    let info = parse_pvt_from_path(p, None);
                    json!({"path": p, "pvt": pvt_parsed_to_json(&info)})
                })
                .collect();
            json!({"count": items.len(), "items": items})
        }
        "list_plugins" => {
            let items: Vec<Value> = builtin_plugins()
                .into_iter()
                .map(|p| {
                    json!({
                        "plugin_id": p.name,
                        "version": p.version,
                        "title": p.title,
                        "description": p.description,
                        "required_views": p.required_views,
                        "requires_baseline": p.requires_baseline,
                        "data_requirement": format!("{:?}", p.data_requirement),
                        "category": p.category,
                    })
                })
                .collect();
            json!({"count": items.len(), "plugins": items})
        }
        "read_review_notes" => {
            let (vendor, library) = require_scope(args)?;
            let limit = args.get("limit").and_then(Value::as_u64).unwrap_or(20) as usize;
            let notes = list_review_notes(work_root, &vendor, &library, limit)?;
            json!({"vendor": vendor, "library": library, "notes": notes})
        }
        "query_knowledge_docs" => {
            let q = args.get("query").and_then(Value::as_str).unwrap_or("");
            let v = args.get("vendor").and_then(Value::as_str);
            let l = args.get("library").and_then(Value::as_str);
            let c = args.get("category").and_then(Value::as_str);
            let lim = args.get("limit").and_then(Value::as_u64).unwrap_or(8) as usize;
            crate::knowledge::search_knowledge_docs(work_root, q, v, l, c, lim)?
        }
        "dual_source_lib_qa" => {
            let (vendor, library) = require_scope(args)?;
            let ip = args.get("business_ip").and_then(Value::as_str);
            let q = args.get("query").and_then(Value::as_str).unwrap_or("");
            crate::knowledge::dual_source_lib_qa(work_root, &vendor, &library, ip, q)?
        }
        "export_eda_script_preview" => {
            let (vendor, library) = require_scope(args)?;
            let tpl_name = args
                .get("template")
                .and_then(Value::as_str)
                .unwrap_or("pt_check");
            let rev = args.get("revision_id").and_then(Value::as_str);
            let script = render_eda_script(
                work_root,
                &vendor,
                &library,
                rev,
                tpl_name,
                "./qor_eda_out",
                None,
            )?;
            json!({
                "vendor": vendor,
                "library": library,
                "template": tpl_name,
                "script": script
            })
        }
        "list_skills" => {
            let skills: Vec<SkillSummary> = discover_skills(work_root)
                .iter()
                .map(SkillSummary::from)
                .collect();
            json!({"agent": "pd_lib_agent", "count": skills.len(), "skills": skills})
        }
        "read_skill" => {
            let sname = args
                .get("name")
                .and_then(Value::as_str)
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .ok_or_else(|| AgentError::InvalidArgument("skill name is required".to_string()))?;
            let spec = get_skill_by_name(work_root, sname)
                .ok_or_else(|| AgentError::InvalidArgument(format!("unknown skill: {sname}")))?;
            json!({
                "name": spec.name,
                "category": spec.category,
                "description": spec.description,
                "references": spec.references,
                "body": spec.body,
            })
        }
        "search_docs_and_notes" => {
            let (vendor, library) = require_scope(args)?;
            let query = args
                .get("query")
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_lowercase();
            let notes = list_review_notes(work_root, &vendor, &library, 50).unwrap_or_default();
            let mut hits = Vec::new();
            for n in &notes {
                let hay = format!("{} {} {}", n.category, n.summary, n.details).to_lowercase();
                if query.is_empty() || hay.contains(&query) {
                    hits.push(json!({
                        "source": "review_notes.jsonl",
                        "created_at": n.created_at,
                        "category": n.category,
                        "summary": n.summary,
                        "snippet": n.details,
                    }));
                }
            }
            if let Ok(folder) = library_folder(work_root, &vendor, &library) {
                if let Some(rpt_path) = latest_check_report_path(&folder) {
                    if let Ok(raw) = fs::read_to_string(&rpt_path) {
                        if let Ok(doc) = serde_json::from_str::<Value>(&raw) {
                            if let Some(checks) = doc.get("checks").and_then(Value::as_array) {
                                for c in checks {
                                    let cid = c.get("check_id").and_then(Value::as_str).unwrap_or("");
                                    let det = c.get("detail").and_then(Value::as_str).unwrap_or("");
                                    let hay = format!("{cid} {det}").to_lowercase();
                                    if query.is_empty() || hay.contains(&query) {
                                        hits.push(json!({
                                            "source": rpt_path.file_name().map(|x| x.to_string_lossy().to_string()).unwrap_or_default(),
                                            "check_id": cid,
                                            "result": c.get("result").cloned().unwrap_or(Value::Null),
                                            "snippet": det,
                                        }));
                                    }
                                }
                            }
                        }
                    }
                }
            }
            json!({
                "vendor": vendor,
                "library": library,
                "query": query,
                "count": hits.len(),
                "hits": hits.into_iter().take(40).collect::<Vec<_>>(),
            })
        }
        _ => {
            return Err(AgentError::InvalidArgument(format!(
                "unknown advisor tool: {tool_name}"
            )));
        }
    };

    let serialized = serde_json::to_string_pretty(&raw_val)?;
    let (output, truncated) = truncate_utf8_to_limit(&serialized, MAX_TOOL_OUTPUT_BYTES);
    Ok(ToolExecutionResult {
        tool: tool_name.to_string(),
        truncated,
        byte_len: output.len(),
        output,
    })
}

fn require_scope(args: &Value) -> Result<(String, String)> {
    let vendor = args
        .get("vendor")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| AgentError::InvalidArgument("vendor is required".to_string()))?;
    let library = args
        .get("library")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| AgentError::InvalidArgument("library is required".to_string()))?;
    Ok((vendor.to_string(), library.to_string()))
}

pub fn discover_work_libraries(work_root: &Path) -> Result<Vec<(String, String, PathBuf)>> {
    let libs_root = work_root.join("libraries");
    let mut out = Vec::new();
    if !libs_root.is_dir() {
        return Ok(out);
    }
    let mut vendors: Vec<_> = fs::read_dir(&libs_root)?
        .filter_map(std::result::Result::ok)
        .filter(|e| e.path().is_dir())
        .collect();
    vendors.sort_by_key(|e| e.file_name());
    for v_entry in vendors {
        let vendor = v_entry.file_name().to_string_lossy().to_string();
        let mut libs: Vec<_> = fs::read_dir(v_entry.path())?
            .filter_map(std::result::Result::ok)
            .filter(|e| e.path().is_dir())
            .collect();
        libs.sort_by_key(|e| e.file_name());
        for l_entry in libs {
            let library = l_entry.file_name().to_string_lossy().to_string();
            out.push((vendor.clone(), library, l_entry.path()));
        }
    }
    Ok(out)
}

fn tool_list_libraries(work_root: &Path) -> Result<Value> {
    let libs = discover_work_libraries(work_root)?;
    let items: Vec<Value> = libs
        .into_iter()
        .map(|(vendor, library, folder)| {
            let has_effective = folder.join("latest_effective.json").exists();
            let has_index = folder.join("file_index.json").is_file();
            let has_checks = latest_check_report_path(&folder).is_some();
            json!({
                "vendor": vendor,
                "library": library,
                "has_effective": has_effective,
                "has_index": has_index,
                "has_checks": has_checks
            })
        })
        .collect();
    Ok(json!({"count": items.len(), "libraries": items}))
}

pub fn latest_check_report_path(lib_folder: &Path) -> Option<PathBuf> {
    let latest_ptr = lib_folder.join("latest_check.json");
    if latest_ptr.exists() {
        if let Ok(resolved) = fs::canonicalize(&latest_ptr) {
            if resolved.is_file() {
                return Some(resolved);
            }
        }
    }
    let log_dir = lib_folder.join("log");
    if !log_dir.is_dir() {
        return None;
    }
    let mut candidates: Vec<PathBuf> = fs::read_dir(&log_dir)
        .ok()?
        .filter_map(std::result::Result::ok)
        .map(|e| e.path())
        .filter(|p| {
            p.is_file()
                && p.file_name()
                    .and_then(|n| n.to_str())
                    .map(|n| n.starts_with("check_") && n.ends_with(".json"))
                    .unwrap_or(false)
        })
        .collect();
    candidates.sort();
    candidates.pop()
}

pub fn tool_library_status(work_root: &Path, vendor: &str, library: &str) -> Result<Value> {
    let folder = library_folder(work_root, vendor, library)?;
    if !folder.is_dir() {
        return Err(AgentError::NotFound(format!(
            "library folder not found: {vendor}/{library}"
        )));
    }
    let mut obj = Map::new();
    obj.insert("vendor".to_string(), json!(vendor));
    obj.insert("library".to_string(), json!(library));

    let latest_eff = folder.join("latest_effective.json");
    if latest_eff.exists() {
        if let Ok(resolved) = fs::canonicalize(&latest_eff) {
            if let Ok(raw) = fs::read_to_string(&resolved) {
                if let Ok(ev) = serde_json::from_str::<Value>(&raw) {
                    if let Some(rev) = ev.get("revision").and_then(Value::as_str) {
                        obj.insert("latest_effective_revision".to_string(), json!(rev));
                    }
                    let member_count = ev
                        .get("members")
                        .and_then(Value::as_array)
                        .map(|a| a.len())
                        .unwrap_or_else(|| {
                            ev.get("views")
                                .and_then(Value::as_object)
                                .map(|views| {
                                    views
                                        .values()
                                        .filter_map(Value::as_object)
                                        .flat_map(|m| m.values())
                                        .filter_map(Value::as_array)
                                        .map(Vec::len)
                                        .sum()
                                })
                                .unwrap_or(0)
                        });
                    obj.insert("member_count".to_string(), json!(member_count));
                    obj.insert(
                        "change_count".to_string(),
                        json!(ev.get("changes").and_then(Value::as_array).map(|a| a.len()).unwrap_or(0)),
                    );
                }
            }
        }
    }

    let idx_path = folder.join("file_index.json");
    if idx_path.is_file() {
        if let Ok(raw) = fs::read_to_string(&idx_path) {
            if let Ok(idx) = serde_json::from_str::<Value>(&raw) {
                obj.insert(
                    "index_delivery_count".to_string(),
                    json!(idx.get("deliveries").and_then(Value::as_array).map(|a| a.len()).unwrap_or(0)),
                );
                obj.insert(
                    "index_revision_count".to_string(),
                    json!(idx.get("revisions").and_then(Value::as_array).map(|a| a.len()).unwrap_or(0)),
                );
            }
        }
    }

    if let Ok(acc) = acceptance_status(work_root, vendor, library, 20, None) {
        obj.insert("acceptance".to_string(), acc);
    }

    if let Some(rpt_path) = latest_check_report_path(&folder) {
        if let Ok(raw) = fs::read_to_string(&rpt_path) {
            if let Ok(rpt) = serde_json::from_str::<Value>(&raw) {
                let vm = build_report_viewmodel(&rpt, None);
                obj.insert(
                    "latest_check".to_string(),
                    json!({
                        "report_file": rpt_path.file_name().map(|n| n.to_string_lossy().to_string()),
                        "verdict": vm.verdict,
                        "pass_checks": vm.pass_checks,
                        "fail_checks": vm.fail_checks,
                        "inconclusive_checks": vm.inconclusive_checks,
                        "total_checks": vm.checks.len(),
                        "total_findings": vm.findings.len(),
                    }),
                );
            }
        }
    }

    Ok(Value::Object(obj))
}

fn tool_read_latest_check_report(
    work_root: &Path,
    vendor: &str,
    library: &str,
    max_findings: usize,
) -> Result<Value> {
    let folder = library_folder(work_root, vendor, library)?;
    let rpt_path = latest_check_report_path(&folder).ok_or_else(|| {
        AgentError::NotFound(format!("no check report found for {vendor}/{library}"))
    })?;
    let raw = fs::read_to_string(&rpt_path)?;
    let report: Value = serde_json::from_str(&raw)?;
    let mut vm = build_report_viewmodel(&report, None);
    if vm.findings.len() > max_findings {
        vm.findings.truncate(max_findings);
    }
    Ok(serde_json::to_value(&vm)?)
}
