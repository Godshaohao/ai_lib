//! Standard Model Context Protocol (MCP) JSON-RPC 2.0 Server over stdio (`ai-lib-qor-rs mcp`).
//!
//! Enables external AI clients (OpenCode, Claude Code, Cursor, Codex, Antigravity) to connect
//! directly to `ai_lib_qor` with zero RAW scans, 16 KiB bounded outputs, L0/L1/L2 safety gates,
//! dual-source knowledge retrieval (`projection.sqlite` + `ip_rag.db`), Dry-Run auto-inferred
//! comparison, and unified single-source Skills as MCP prompts.

use crate::error::Result;
use crate::knowledge::{
    dual_source_lib_qa, knowledge_status, list_knowledge_docs, search_knowledge_docs,
};
use crate::proposals::{DecisionProposal, preview_proposal};
use crate::skills::{discover_skills, get_skill_by_name, skill_sync_report};
use crate::tools::{discover_work_libraries, execute_tool, list_advisor_tools};
use qor_application::{DryRunCheckOptions, DryRunFileChoice, infer_dry_run_rules, run_dry_run_check};
use serde_json::{Value, json};
use std::io::{BufRead, Write};
use std::path::Path;

pub const MCP_PROTOCOL_VERSION: &str = "2024-11-05";

/// Return the full list of MCP tool schemas exposed by `ai-lib-qor-mcp`.
pub fn mcp_tool_definitions() -> Vec<Value> {
    let mut defs: Vec<Value> = list_advisor_tools()
        .into_iter()
        .map(|t| {
            json!({
                "name": t.name,
                "description": t.description,
                "inputSchema": t.parameters_schema,
            })
        })
        .collect();

    defs.push(json!({
        "name": "query_knowledge_docs",
        "description": "检索 ip_rag.db 中的 IP 交付文档（Release Note / User Guide / README / 团队知识库），返回来源路径与匹配片段。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键字或问题"},
                "vendor": {"type": "string"},
                "library": {"type": "string"},
                "category": {"type": "string"},
                "limit": {"type": "integer", "default": 8}
            },
            "required": ["query"]
        }
    }));
    defs.push(json!({
        "name": "dual_source_lib_qa",
        "description": "执行 lib-qa 双源交叉核验：同时查询结构化事实（projection.sqlite/work）与文档库（ip_rag.db），显式标明来源、适用版本、缺失证据与 GO/CONDITIONAL/HOLD 建议。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "vendor": {"type": "string"},
                "library": {"type": "string"},
                "business_ip": {"type": "string"},
                "query": {"type": "string"}
            },
            "required": ["vendor", "library", "query"]
        }
    }));
    defs.push(json!({
        "name": "dry_run_infer_rules",
        "description": "根据多选文件自动识别适用的对比与检查规则（LEF↔LEF、LEF↔Liberty、Liberty↔Liberty、Verilog↔Verilog、CDL↔CDL、LIB↔DB）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "files": {"type": "array", "items": {"type": "object"}},
                "baseline_files": {"type": "array", "items": {"type": "object"}},
                "baseline": {"type": "string"}
            },
            "required": ["files"]
        }
    }));
    defs.push(json!({
        "name": "dry_run_compare",
        "description": "执行非侵入式 Dry-Run 任意多文件试检与对比（自动识别规则，固定覆盖 log/dry_run_check.json，不改动有效版与签核状态）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "vendor": {"type": "string"},
                "library": {"type": "string"},
                "files": {"type": "array", "items": {"type": "object"}},
                "baseline_files": {"type": "array", "items": {"type": "object"}},
                "baseline": {"type": "string"},
                "business_ip": {"type": "string"}
            },
            "required": ["vendor", "library", "files"]
        }
    }));
    defs.push(json!({
        "name": "preview_proposal",
        "description": "L2 安全门禁：只读预览配置变更提案（decision_proposal.v1）的 diff 与 CAS SHA-256 指纹，绝不直接写入或触碰人工签核指针。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "proposal": {"type": "object"}
            },
            "required": ["proposal"]
        }
    }));
    defs
}

/// Handle a single MCP JSON-RPC 2.0 request object and return an optional JSON-RPC response
/// (`None` for notifications that expect no reply).
pub fn handle_mcp_request(work_root: &Path, req: &Value) -> Option<Value> {
    let id = req.get("id").cloned();
    let method = req.get("method").and_then(Value::as_str).unwrap_or("");
    let params = req.get("params").cloned().unwrap_or_else(|| json!({}));

    // Notifications without `id` return no response
    if id.is_none() && method.starts_with("notifications/") {
        return None;
    }
    let req_id = id.unwrap_or(Value::Null);

    let ok_resp = |result: Value| -> Option<Value> {
        Some(json!({
            "jsonrpc": "2.0",
            "id": req_id,
            "result": result,
        }))
    };
    let err_resp = |code: i64, message: String| -> Option<Value> {
        Some(json!({
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {
                "code": code,
                "message": message,
            }
        }))
    };

    match method {
        "initialize" => ok_resp(json!({
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "capabilities": {
                "tools": {"listChanged": false},
                "resources": {"subscribe": false, "listChanged": false},
                "prompts": {"listChanged": false},
            },
            "serverInfo": {
                "name": "ai-lib-qor-mcp",
                "version": env!("CARGO_PKG_VERSION"),
            }
        })),
        "ping" => ok_resp(json!({})),
        "tools/list" => ok_resp(json!({
            "tools": mcp_tool_definitions(),
        })),
        "tools/call" => {
            let tool_name = params.get("name").and_then(Value::as_str).unwrap_or("");
            let args = params.get("arguments").cloned().unwrap_or_else(|| json!({}));
            let tool_res: std::result::Result<Value, String> = match tool_name {
                "query_knowledge_docs" => {
                    let q = args.get("query").and_then(Value::as_str).unwrap_or("");
                    let v = args.get("vendor").and_then(Value::as_str);
                    let l = args.get("library").and_then(Value::as_str);
                    let c = args.get("category").and_then(Value::as_str);
                    let lim = args.get("limit").and_then(Value::as_u64).unwrap_or(8) as usize;
                    search_knowledge_docs(work_root, q, v, l, c, lim).map_err(|e| e.to_string())
                }
                "dual_source_lib_qa" => {
                    let v = args.get("vendor").and_then(Value::as_str).unwrap_or("");
                    let l = args.get("library").and_then(Value::as_str).unwrap_or("");
                    let ip = args.get("business_ip").and_then(Value::as_str);
                    let q = args.get("query").and_then(Value::as_str).unwrap_or("");
                    dual_source_lib_qa(work_root, v, l, ip, q).map_err(|e| e.to_string())
                }
                "dry_run_infer_rules" => {
                    let files: Vec<DryRunFileChoice> = serde_json::from_value(
                        args.get("files").cloned().unwrap_or_else(|| json!([])),
                    )
                    .unwrap_or_default();
                    let bfiles: Vec<DryRunFileChoice> = serde_json::from_value(
                        args.get("baseline_files").cloned().unwrap_or_else(|| json!([])),
                    )
                    .unwrap_or_default();
                    let bl = args.get("baseline").and_then(Value::as_str);
                    Ok(infer_dry_run_rules(&files, &bfiles, bl))
                }
                "dry_run_compare" => {
                    let v = args.get("vendor").and_then(Value::as_str).unwrap_or("").to_string();
                    let l = args.get("library").and_then(Value::as_str).unwrap_or("").to_string();
                    let files: Vec<DryRunFileChoice> = serde_json::from_value(
                        args.get("files").cloned().unwrap_or_else(|| json!([])),
                    )
                    .unwrap_or_default();
                    let bfiles: Vec<DryRunFileChoice> = serde_json::from_value(
                        args.get("baseline_files").cloned().unwrap_or_else(|| json!([])),
                    )
                    .unwrap_or_default();
                    let bl = args.get("baseline").and_then(Value::as_str).map(ToString::to_string);
                    let ip = args.get("business_ip").and_then(Value::as_str).map(ToString::to_string);
                    run_dry_run_check(&DryRunCheckOptions {
                        work: work_root.to_path_buf(),
                        vendor: v,
                        library: l,
                        files,
                        baseline_files: bfiles,
                        baseline: bl,
                        business_ip: ip,
                        plugins: Vec::new(),
                        external_plugins: Vec::new(),
                        max_workers: qor_application::default_compute_workers(),
                        allow_pg: true,
                    })
                    .map_err(|e| e.to_string())
                }
                "preview_proposal" => {
                    let prop_val = args.get("proposal").cloned().unwrap_or(args.clone());
                    match serde_json::from_value::<DecisionProposal>(prop_val) {
                        Ok(prop) => preview_proposal(work_root, &prop)
                            .and_then(|p| Ok(serde_json::to_value(p)?))
                            .map_err(|e| e.to_string()),
                        Err(e) => Err(format!("invalid DecisionProposal: {e}")),
                    }
                }
                other => execute_tool(work_root, other, &args)
                    .map(|r| serde_json::to_value(r).unwrap_or(Value::Null))
                    .map_err(|e| e.to_string()),
            };

            match tool_res {
                Ok(val) => {
                    let txt = serde_json::to_string_pretty(&val).unwrap_or_default();
                    ok_resp(json!({
                        "content": [{"type": "text", "text": txt}],
                        "structuredContent": val,
                        "isError": false,
                    }))
                }
                Err(msg) => ok_resp(json!({
                    "content": [{"type": "text", "text": msg}],
                    "isError": true,
                })),
            }
        }
        "resources/list" => ok_resp(json!({
            "resources": [
                {
                    "uri": "qor://workspace/status",
                    "name": "Workspace Libraries & Status",
                    "mimeType": "application/json",
                },
                {
                    "uri": "qor://skills/catalog",
                    "name": "Unified Single-Source Skill Catalog",
                    "mimeType": "application/json",
                },
                {
                    "uri": "qor://knowledge/status",
                    "name": "Dual-Source Knowledge Base Status (projection.sqlite + ip_rag.db)",
                    "mimeType": "application/json",
                },
                {
                    "uri": "qor://knowledge/docs",
                    "name": "Indexed IP Documents & Team User Guides",
                    "mimeType": "application/json",
                }
            ]
        })),
        "resources/read" => {
            let uri = params.get("uri").and_then(Value::as_str).unwrap_or("");
            let payload = match uri {
                "qor://workspace/status" => {
                    let libs: Vec<Value> = discover_work_libraries(work_root)
                        .unwrap_or_default()
                        .into_iter()
                        .map(|(v, l, _)| json!({"vendor": v, "library": l}))
                        .collect();
                    json!({"work": work_root.to_string_lossy(), "libraries_count": libs.len(), "libraries": libs})
                }
                "qor://skills/catalog" => {
                    json!({
                        "sync": skill_sync_report(work_root),
                        "skills": discover_skills(work_root),
                    })
                }
                "qor://knowledge/status" => {
                    knowledge_status(work_root).unwrap_or_else(|e| json!({"error": e.to_string()}))
                }
                "qor://knowledge/docs" => list_knowledge_docs(work_root, None, None, None, None, 100)
                    .unwrap_or_else(|e| json!({"error": e.to_string()})),
                _ => return err_resp(-32602, format!("unknown resource uri: {uri}")),
            };
            ok_resp(json!({
                "contents": [{
                    "uri": uri,
                    "mimeType": "application/json",
                    "text": serde_json::to_string_pretty(&payload).unwrap_or_default(),
                }]
            }))
        }
        "prompts/list" => {
            let prompts: Vec<Value> = discover_skills(work_root)
                .into_iter()
                .map(|s| {
                    json!({
                        "name": s.name,
                        "description": format!("[{} · {}] {}", s.category, s.gate_level, s.description),
                        "arguments": [
                            {"name": "vendor", "required": false},
                            {"name": "library", "required": false},
                            {"name": "question", "required": false}
                        ]
                    })
                })
                .collect();
            ok_resp(json!({ "prompts": prompts }))
        }
        "prompts/get" => {
            let name = params.get("name").and_then(Value::as_str).unwrap_or("");
            let Some(skill) = get_skill_by_name(work_root, name) else {
                return err_resp(-32602, format!("skill prompt not found: {name}"));
            };
            let args = params.get("arguments").cloned().unwrap_or_else(|| json!({}));
            let v = args.get("vendor").and_then(Value::as_str).unwrap_or("");
            let l = args.get("library").and_then(Value::as_str).unwrap_or("");
            let q = args.get("question").and_then(Value::as_str).unwrap_or("");
            let text = format!(
                "# Skill: {} ({})\nGate: {}\nScope: {}/{}\nQuestion: {}\n\n{}",
                skill.name, skill.title, skill.gate_level, v, l, q, skill.body
            );
            ok_resp(json!({
                "description": skill.description,
                "messages": [{
                    "role": "user",
                    "content": {"type": "text", "text": text}
                }]
            }))
        }
        other => err_resp(-32601, format!("method not found: {other}")),
    }
}

/// Run the stdio JSON-RPC 2.0 MCP server loop (reads one JSON-RPC line per request from stdin,
/// writes one compact JSON-RPC line per response to stdout).
pub fn serve_mcp_stdio(work_root: &Path) -> Result<()> {
    let stdin = std::io::stdin();
    let stdout = std::io::stdout();
    let mut out = stdout.lock();
    for line_res in stdin.lock().lines() {
        let line = line_res?;
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let resp = match serde_json::from_str::<Value>(trimmed) {
            Ok(req) => handle_mcp_request(work_root, &req),
            Err(e) => Some(json!({
                "jsonrpc": "2.0",
                "id": Value::Null,
                "error": {"code": -32700, "message": format!("parse error: {e}")}
            })),
        };
        if let Some(r) = resp {
            serde_json::to_writer(&mut out, &r)?;
            out.write_all(b"\n")?;
            out.flush()?;
        }
    }
    Ok(())
}
