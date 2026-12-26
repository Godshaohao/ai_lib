use crate::config::AgentConfig;
use crate::error::{AgentError, Result};
use crate::sessions::{append_session_turn, list_review_notes};
use crate::skills::{
    GateDecision, classify_gate_level, compose_pd_lib_agent_system_prompt, discover_skills,
    route_skills_for_query,
};
use crate::tools::{execute_tool, list_advisor_tools, tool_library_status};
use chrono::Utc;
use reqwest::{Certificate, Client};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::fs;
use std::path::Path;
use std::time::Duration;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OfflineReviewPack {
    pub generated_at: String,
    pub vendor: String,
    pub library: String,
    pub library_status: Value,
    pub review_notes: Value,
    pub prompt_markdown: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChatTurnResponse {
    pub agent: String,
    pub reply: String,
    pub rounds_used: usize,
    pub tool_trace: Vec<Value>,
    pub activated_skills: Vec<String>,
    pub gate: GateDecision,
}

/// Builds a self-contained offline review bundle (zero network access) for air-gapped intranets.
pub fn build_offline_review_pack(
    work_root: &Path,
    vendor: &str,
    library: &str,
) -> Result<OfflineReviewPack> {
    let status = tool_library_status(work_root, vendor, library)?;
    let notes = list_review_notes(work_root, vendor, library, 20)?;
    let latest_report = execute_tool(
        work_root,
        "read_latest_check_report",
        &json!({"vendor": vendor, "library": library, "max_findings": 40}),
    )
    .ok()
    .map(|r| r.output);

    let generated_at = Utc::now().format("%Y-%m-%dT%H:%M:%SZ").to_string();
    let mut md = String::new();
    md.push_str(&format!("# QoR Offline Review Pack: {vendor} / {library}\n\n"));
    md.push_str(&format!("- Generated At: `{generated_at}`\n"));
    if let Some(rev) = status.get("latest_effective_revision").and_then(Value::as_str) {
        md.push_str(&format!("- Latest Effective Revision: `{rev}`\n"));
    }
    if let Some(verdict) = status
        .get("latest_check")
        .and_then(|c| c.get("verdict"))
        .and_then(Value::as_str)
    {
        md.push_str(&format!("- Latest Verdict: **{verdict}**\n"));
    }
    md.push_str("\n## Library Status (JSON)\n```json\n");
    md.push_str(&serde_json::to_string_pretty(&status)?);
    md.push_str("\n```\n");

    if let Some(rpt) = latest_report {
        md.push_str("\n## Latest Check Report Summary (16 KiB capped)\n```json\n");
        md.push_str(&rpt);
        md.push_str("\n```\n");
    }

    if !notes.is_empty() {
        md.push_str("\n## Recent Engineer Review Notes\n");
        for n in &notes {
            md.push_str(&format!(
                "- [{}] ({}) **{}**: {}\n",
                n.created_at, n.category, n.summary, n.details
            ));
        }
    }

    Ok(OfflineReviewPack {
        generated_at,
        vendor: vendor.to_string(),
        library: library.to_string(),
        library_status: status,
        review_notes: serde_json::to_value(&notes)?,
        prompt_markdown: md,
    })
}

/// OpenAI-compatible async client using rustls + native corporate roots (zero OpenSSL).
pub struct LlmClient {
    http: Client,
    cfg: AgentConfig,
}

impl LlmClient {
    pub fn from_config(cfg: AgentConfig) -> Result<Self> {
        let mut builder = Client::builder().timeout(Duration::from_secs(cfg.timeout_secs.max(5)));
        if let Some(ca_path) = cfg.ca_cert_pem.as_deref() {
            let trimmed = ca_path.trim();
            if !trimmed.is_empty() {
                let pem = fs::read(trimmed)?;
                let cert = Certificate::from_pem(&pem)?;
                builder = builder.add_root_certificate(cert);
            }
        }
        let http = builder.build()?;
        Ok(Self { http, cfg })
    }

    pub async fn chat_with_tools(
        &self,
        work_root: &Path,
        vendor: &str,
        library: &str,
        user_message: &str,
    ) -> Result<ChatTurnResponse> {
        self.chat_with_skills(work_root, vendor, library, None, user_message, &[])
            .await
    }

    pub async fn chat_with_skills(
        &self,
        work_root: &Path,
        vendor: &str,
        library: &str,
        business_ip: Option<&str>,
        user_message: &str,
        requested_skills: &[String],
    ) -> Result<ChatTurnResponse> {
        if !self.cfg.enabled || self.cfg.base_url.trim().is_empty() || self.cfg.api_key.trim().is_empty() {
            return Err(AgentError::Llm(
                "LLM client is not enabled/configured; use build_offline_review_pack for air-gapped review".to_string(),
            ));
        }

        let all_skills = discover_skills(work_root);
        let activated = route_skills_for_query(user_message, &all_skills, requested_skills);
        let activated_names: Vec<String> = activated.iter().map(|s| s.name.clone()).collect();
        let gate = classify_gate_level(user_message);
        let sys_prompt = compose_pd_lib_agent_system_prompt(
            work_root,
            vendor,
            library,
            business_ip,
            &activated,
            &gate,
        );

        let _ = append_session_turn(
            work_root,
            vendor,
            library,
            "user",
            user_message,
            Vec::new(),
            self.cfg.session_retention,
        );

        let tools_payload: Vec<Value> = list_advisor_tools()
            .into_iter()
            .map(|t| {
                json!({
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters_schema,
                    }
                })
            })
            .collect();

        let mut messages = vec![
            json!({
                "role": "system",
                "content": sys_prompt
            }),
            json!({"role": "user", "content": user_message}),
        ];

        let endpoint = format!("{}/chat/completions", self.cfg.base_url.trim_end_matches('/'));
        let mut tool_trace = Vec::new();
        let max_rounds = self.cfg.max_tool_rounds.max(1);

        for round in 1..=max_rounds {
            let body = json!({
                "model": self.cfg.model,
                "messages": messages,
                "tools": tools_payload,
                "tool_choice": "auto",
            });
            let resp = self
                .http
                .post(&endpoint)
                .bearer_auth(&self.cfg.api_key)
                .json(&body)
                .send()
                .await?;
            let status = resp.status();
            let payload: Value = resp.json().await?;
            if !status.is_success() {
                return Err(AgentError::Llm(format!(
                    "LLM HTTP {status}: {payload}"
                )));
            }

            let message = payload
                .get("choices")
                .and_then(Value::as_array)
                .and_then(|arr| arr.first())
                .and_then(|c| c.get("message"))
                .cloned()
                .ok_or_else(|| AgentError::Llm("missing choices[0].message".to_string()))?;

            let tool_calls = message
                .get("tool_calls")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default();

            if tool_calls.is_empty() {
                let reply = message
                    .get("content")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                let _ = append_session_turn(
                    work_root,
                    vendor,
                    library,
                    "assistant",
                    &reply,
                    tool_trace.clone(),
                    self.cfg.session_retention,
                );
                return Ok(ChatTurnResponse {
                    agent: "pd_lib_agent".to_string(),
                    reply,
                    rounds_used: round,
                    tool_trace,
                    activated_skills: activated_names,
                    gate,
                });
            }

            messages.push(message);
            for call in tool_calls {
                let call_id = call
                    .get("id")
                    .and_then(Value::as_str)
                    .unwrap_or("call_0")
                    .to_string();
                let func = call.get("function").cloned().unwrap_or(Value::Null);
                let name = func
                    .get("name")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                let raw_args = func
                    .get("arguments")
                    .and_then(Value::as_str)
                    .unwrap_or("{}");
                let parsed_args: Value = serde_json::from_str(raw_args).unwrap_or_else(|_| json!({}));
                let result_text = match execute_tool(work_root, &name, &parsed_args) {
                    Ok(res) => {
                        tool_trace.push(json!({
                            "tool": name,
                            "truncated": res.truncated,
                            "byte_len": res.byte_len
                        }));
                        res.output
                    }
                    Err(e) => {
                        let msg = json!({"error": e.to_string()}).to_string();
                        tool_trace.push(json!({"tool": name, "error": e.to_string()}));
                        msg
                    }
                };
                messages.push(json!({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": result_text,
                }));
            }
        }

        Err(AgentError::Llm(format!(
            "exceeded max_tool_rounds ({max_rounds}) circuit breaker"
        )))
    }
}
