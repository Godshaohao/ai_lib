//! Layer 6 (`qor-agent`): Headless QoR review advisor kernel.
//!
//! Strictly zero web-framework dependencies (no `axum`, no `tower`).
//! Provides:
//! - `0o600` atomic `agent_config.json` storage + redacted status view (never leaks API keys)
//! - Persistent JSONL advisor sessions & permanent `log/review_notes.jsonl`
//! - 16 KiB output-bounded read-only advisor tools (zero RAW scans)
//! - CAS-protected `decision_proposal.v1` preview/apply engine blocking `accepted_effective*` & source edits
//! - OpenAI-compatible async `reqwest` (rustls native roots + optional custom corporate CA PEM) client
//! - Air-gapped `build_offline_review_pack` generator

pub mod config;
pub mod error;
pub mod knowledge;
pub mod llm_client;
pub mod mcp;
pub mod proposals;
pub mod sessions;
pub mod skills;
pub mod tools;

pub use config::{
    AgentConfig, AgentConfigStatus, agent_config_path, agent_config_status, load_agent_config,
    redact_api_key, save_agent_config,
};
pub use error::{AgentError, Result};
pub use knowledge::{
    IP_RAG_SCHEMA_VERSION, dual_source_lib_qa, ingest_knowledge_doc, knowledge_db_path,
    knowledge_docs_dir, knowledge_status, list_knowledge_docs, rebuild_knowledge_index,
    search_knowledge_docs,
};
pub use llm_client::{ChatTurnResponse, LlmClient, OfflineReviewPack, build_offline_review_pack};
pub use mcp::{MCP_PROTOCOL_VERSION, handle_mcp_request, mcp_tool_definitions, serve_mcp_stdio};
pub use proposals::{
    DecisionProposal, PROPOSAL_SCHEMA_VERSION, ProposalApplyResult, ProposalKind, ProposalPreview,
    apply_proposal, assert_target_allowed, preview_proposal,
};
pub use sessions::{
    ReviewNote, SessionTurn, append_review_note, append_session_turn, list_review_notes,
    read_session_turns, review_notes_path, session_file_path,
};
pub use skills::{
    GateDecision, SkillSpec, SkillSummary, classify_gate_level,
    compose_pd_lib_agent_system_prompt, discover_skills, get_skill_by_name,
    load_pd_lib_agent_prompt, route_skills_for_query, skill_sync_report, web_skill_domains,
};
pub use tools::{
    MAX_TOOL_OUTPUT_BYTES, ToolDescriptor, ToolExecutionResult, discover_work_libraries,
    execute_tool, latest_check_report_path, list_advisor_tools, tool_library_status,
    truncate_utf8_to_limit,
};

/// Architectural layer index in the strict 8-layer DAG.
pub const LAYER: u8 = 6;

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::fs;
    use std::path::Path;
    #[cfg(unix)]
    use std::os::unix::fs::PermissionsExt;
    use tempfile::tempdir;

    #[test]
    fn config_saves_with_0600_and_never_leaks_api_key() {
        let dir = tempdir().unwrap();
        let cfg = AgentConfig {
            base_url: "https://llm.intranet.local/v1".to_string(),
            api_key: "sk-super-secret-intranet-9876".to_string(),
            model: "qwen2.5-coder-32b".to_string(),
            enabled: true,
            ..Default::default()
        };
        let path = save_agent_config(dir.path(), &cfg).unwrap();
        #[cfg(unix)]
        {
            let mode = fs::metadata(&path).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o600, "agent_config.json must be mode 0600");
        }
        let status = agent_config_status(dir.path()).unwrap();
        assert!(status.api_key_configured);
        assert!(status.ready_for_online_chat);
        let hint = status.api_key_hint.unwrap();
        assert!(!hint.contains("super-secret"));
        assert_eq!(hint, "sk-****9876");
    }

    #[test]
    fn tool_output_is_capped_at_16kb() {
        let big = "A".repeat(32 * 1024);
        let (out, truncated) = truncate_utf8_to_limit(&big, MAX_TOOL_OUTPUT_BYTES);
        assert!(truncated);
        assert!(out.len() <= MAX_TOOL_OUTPUT_BYTES);
        assert!(out.contains("TRUNCATED"));
    }

    #[test]
    fn proposal_forbids_acceptance_and_source_targets_and_enforces_cas() {
        let dir = tempdir().unwrap();
        let lib_dir = dir.path().join("libraries").join("ACME").join("stdcell_7t");
        fs::create_dir_all(&lib_dir).unwrap();

        let bad = DecisionProposal {
            schema_version: PROPOSAL_SCHEMA_VERSION.to_string(),
            proposal_id: "p_bad".to_string(),
            kind: ProposalKind::LibraryConfig,
            target_path: "libraries/ACME/stdcell_7t/effective/accepted_effective".to_string(),
            vendor: Some("ACME".to_string()),
            library: Some("stdcell_7t".to_string()),
            rationale: "attempt bypass".to_string(),
            patch: json!({"x": 1}),
            expected_base_sha256: None,
        };
        assert!(matches!(
            preview_proposal(dir.path(), &bad),
            Err(AgentError::ForbiddenTarget(_))
        ));

        let mut good = DecisionProposal {
            schema_version: PROPOSAL_SCHEMA_VERSION.to_string(),
            proposal_id: "p_good".to_string(),
            kind: ProposalKind::LibraryConfig,
            target_path: "libraries/ACME/stdcell_7t/config/library_overrides.json".to_string(),
            vendor: Some("ACME".to_string()),
            library: Some("stdcell_7t".to_string()),
            rationale: "set custom corner hint".to_string(),
            patch: json!({"preferred_corner": "tt_0p85v_25c"}),
            expected_base_sha256: None,
        };
        let preview = preview_proposal(dir.path(), &good).unwrap();
        assert!(preview.changed);

        // Wrong CAS must fail
        good.expected_base_sha256 = Some("0000deadbeef".to_string());
        assert!(matches!(
            apply_proposal(dir.path(), &good, "alice"),
            Err(AgentError::CasConflict(_))
        ));

        // Exact CAS succeeds and writes audit event
        good.expected_base_sha256 = Some(preview.current_sha256.clone());
        let applied = apply_proposal(dir.path(), &good, "alice").unwrap();
        assert_eq!(applied.new_sha256, preview.proposed_sha256);
        assert!(Path::new(&applied.audit_log_path).is_file());
    }

    #[test]
    fn sessions_trim_to_retention_and_review_notes_persist() {
        let dir = tempdir().unwrap();
        let lib_dir = dir.path().join("libraries").join("ACME").join("io_lib");
        fs::create_dir_all(&lib_dir).unwrap();

        for i in 0..5 {
            append_session_turn(dir.path(), "ACME", "io_lib", "user", &format!("q{i}"), vec![], 3)
                .unwrap();
        }
        let turns = read_session_turns(dir.path(), "ACME", "io_lib").unwrap();
        assert_eq!(turns.len(), 3);
        assert_eq!(turns[0].content, "q2");
        assert_eq!(turns[2].content, "q4");

        append_review_note(
            dir.path(),
            "ACME",
            "io_lib",
            "bob",
            Some("rev_0001"),
            "waiver",
            "Verified missing bias pin is intentional",
            "Confirmed with vendor PDK note 4.2",
            vec!["lef".to_string()],
        )
        .unwrap();
        let notes = list_review_notes(dir.path(), "ACME", "io_lib", 10).unwrap();
        assert_eq!(notes.len(), 1);
        assert_eq!(notes[0].author, "bob");

        let pack = build_offline_review_pack(dir.path(), "ACME", "io_lib").unwrap();
        assert!(pack.prompt_markdown.contains("ACME / io_lib"));
        assert!(pack.prompt_markdown.contains("Verified missing bias pin"));
    }

    #[test]
    fn pd_lib_agent_loads_skills_routes_and_classifies_three_tier_gates() {
        let dir = tempdir().unwrap();
        let (persona, _src) = load_pd_lib_agent_prompt(dir.path());
        assert!(persona.contains("pd_lib_agent"));

        let skills = discover_skills(dir.path());
        let names: Vec<&str> = skills.iter().map(|s| s.name.as_str()).collect();
        for required in [
            "ai-lib-qor-reviewer",
            "ai-lib-l-curator",
            "ai-lib-ops-publisher",
            "ai-lib-check-extender",
        ] {
            assert!(names.contains(&required), "missing skill {required}");
        }

        let routed_curator = route_skills_for_query("排查交付排序冲突和多业务 IP 分轨", &skills, &[]);
        assert_eq!(routed_curator[0].name, "ai-lib-l-curator");

        let routed_qor = route_skills_for_query("为什么 FAIL？是否建议签核并整理 Vendor 反馈单", &skills, &[]);
        assert_eq!(routed_qor[0].name, "ai-lib-qor-reviewer");

        assert_eq!(classify_gate_level("查看最新报告差异").level, "L0");
        assert_eq!(classify_gate_level("批量检查待检库").level, "L1");
        assert_eq!(classify_gate_level("帮我签核采纳 rev_0002").level, "L2");

        let list_res = execute_tool(dir.path(), "list_skills", &json!({})).unwrap();
        assert!(list_res.output.contains("ai-lib-qor-reviewer"));
        let read_res = execute_tool(
            dir.path(),
            "read_skill",
            &json!({"name": "ai-lib-qor-reviewer"}),
        )
        .unwrap();
        assert!(read_res.output.contains("ai-lib-qor-reviewer"));
    }

    #[test]
    fn unified_skills_dual_source_kb_and_mcp_protocol() {
        let dir = tempdir().unwrap();
        let sync = skill_sync_report(dir.path());
        assert_eq!(sync["cli_routing_skills"], 8);
        assert_eq!(sync["opencode_skills"], 12);
        assert_eq!(sync["web_scenario_skills"], 10);
        let domains = web_skill_domains(dir.path());
        assert_eq!(domains.len(), 6);

        // Dual-source KB: ingest a User Guide -> search -> dual_source_lib_qa
        let ing = ingest_knowledge_doc(
            dir.path(),
            "SerDes PHY User Guide v2.1",
            "user_guide",
            Some("ACME"),
            Some("serdes_phy"),
            Some("serdes_user_guide.md"),
            "# SerDes PHY User Guide\n\nKnown limitation: VDDA must stay within 0.85V +/- 5%.\nRelease Note: fixed cm_ana_ref pin mismatch in rev_0005.",
        )
        .unwrap();
        assert_eq!(ing["ok"], true);
        let hits = search_knowledge_docs(dir.path(), "VDDA limitation", Some("ACME"), Some("serdes_phy"), None, 5).unwrap();
        assert!(hits["hit_count"].as_u64().unwrap() >= 1);

        let qa = dual_source_lib_qa(dir.path(), "ACME", "serdes_phy", None, "VDDA limitation").unwrap();
        assert_eq!(qa["signoff_verdict"], "HOLD"); // no check report yet -> docs alone MUST NOT approve!
        assert!(qa["document_evidence"]["hit_count"].as_u64().unwrap() >= 1);

        // MCP JSON-RPC 2.0 protocol check
        let init = handle_mcp_request(dir.path(), &json!({"jsonrpc":"2.0","id":1,"method":"initialize","params":{}})).unwrap();
        assert_eq!(init["result"]["serverInfo"]["name"], "ai-lib-qor-mcp");
        let tools = handle_mcp_request(dir.path(), &json!({"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}})).unwrap();
        assert!(tools["result"]["tools"].as_array().unwrap().len() >= 14);
        let call = handle_mcp_request(
            dir.path(),
            &json!({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "query_knowledge_docs", "arguments": {"query": "VDDA"}}
            }),
        )
        .unwrap();
        assert_eq!(call["result"]["isError"], false);
        assert!(call["result"]["structuredContent"]["hit_count"].as_u64().unwrap() >= 1);
    }
}
