use crate::error::{AgentError, Result};
use qor_versions::write_json_atomic_with_mode;
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};

pub const DEFAULT_MODEL: &str = "gpt-4o-mini";
pub const DEFAULT_TIMEOUT_SECS: u64 = 60;
pub const DEFAULT_MAX_TOOL_ROUNDS: usize = 6;
pub const DEFAULT_SESSION_RETENTION: usize = 20;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AgentConfig {
    #[serde(default)]
    pub base_url: String,
    #[serde(default)]
    pub api_key: String,
    #[serde(default = "default_model")]
    pub model: String,
    #[serde(default)]
    pub ca_cert_pem: Option<String>,
    #[serde(default = "default_timeout_secs")]
    pub timeout_secs: u64,
    #[serde(default = "default_max_tool_rounds")]
    pub max_tool_rounds: usize,
    #[serde(default = "default_session_retention")]
    pub session_retention: usize,
    #[serde(default)]
    pub enabled: bool,
}

fn default_model() -> String {
    DEFAULT_MODEL.to_string()
}

fn default_timeout_secs() -> u64 {
    DEFAULT_TIMEOUT_SECS
}

fn default_max_tool_rounds() -> usize {
    DEFAULT_MAX_TOOL_ROUNDS
}

fn default_session_retention() -> usize {
    DEFAULT_SESSION_RETENTION
}

impl Default for AgentConfig {
    fn default() -> Self {
        Self {
            base_url: String::new(),
            api_key: String::new(),
            model: default_model(),
            ca_cert_pem: None,
            timeout_secs: default_timeout_secs(),
            max_tool_rounds: default_max_tool_rounds(),
            session_retention: default_session_retention(),
            enabled: false,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AgentConfigStatus {
    pub config_path: String,
    pub enabled: bool,
    pub base_url: String,
    pub model: String,
    pub api_key_configured: bool,
    pub api_key_hint: Option<String>,
    pub ca_cert_pem: Option<String>,
    pub timeout_secs: u64,
    pub max_tool_rounds: usize,
    pub session_retention: usize,
    pub ready_for_online_chat: bool,
}

pub fn agent_config_path(work_root: &Path) -> PathBuf {
    work_root.join("agent_config.json")
}

pub fn redact_api_key(key: &str) -> Option<String> {
    let trimmed = key.trim();
    if trimmed.is_empty() {
        return None;
    }
    let chars: Vec<char> = trimmed.chars().collect();
    if chars.len() <= 8 {
        return Some("***".to_string());
    }
    let prefix: String = chars[..3].iter().collect();
    let suffix: String = chars[chars.len() - 4..].iter().collect();
    Some(format!("{prefix}****{suffix}"))
}

pub fn load_agent_config(work_root: &Path) -> Result<AgentConfig> {
    let path = agent_config_path(work_root);
    let mut cfg = if path.is_file() {
        let raw = fs::read_to_string(&path)?;
        serde_json::from_str::<AgentConfig>(&raw)?
    } else {
        AgentConfig::default()
    };

    if let Ok(v) = std::env::var("AI_LIB_QOR_LLM_BASE_URL") {
        if !v.trim().is_empty() {
            cfg.base_url = v.trim().to_string();
        }
    }
    if let Ok(v) = std::env::var("AI_LIB_QOR_LLM_API_KEY") {
        if !v.trim().is_empty() {
            cfg.api_key = v.trim().to_string();
        }
    }
    if let Ok(v) = std::env::var("AI_LIB_QOR_LLM_MODEL") {
        if !v.trim().is_empty() {
            cfg.model = v.trim().to_string();
        }
    }
    if let Ok(v) = std::env::var("AI_LIB_QOR_LLM_CA_CERT") {
        if !v.trim().is_empty() {
            cfg.ca_cert_pem = Some(v.trim().to_string());
        }
    }
    Ok(cfg)
}

/// Persists `agent_config.json` atomically with strict `0o600` permissions.
pub fn save_agent_config(work_root: &Path, cfg: &AgentConfig) -> Result<PathBuf> {
    if cfg.timeout_secs == 0 || cfg.timeout_secs > 600 {
        return Err(AgentError::InvalidArgument(
            "timeout_secs must be in 1..=600".to_string(),
        ));
    }
    if cfg.max_tool_rounds == 0 || cfg.max_tool_rounds > 24 {
        return Err(AgentError::InvalidArgument(
            "max_tool_rounds must be in 1..=24".to_string(),
        ));
    }
    let path = agent_config_path(work_root);
    let value = serde_json::to_value(cfg)?;
    write_json_atomic_with_mode(&path, &value, false, 0o600)?;
    Ok(path)
}

pub fn agent_config_status(work_root: &Path) -> Result<AgentConfigStatus> {
    let path = agent_config_path(work_root);
    let cfg = load_agent_config(work_root)?;
    let api_key_configured = !cfg.api_key.trim().is_empty();
    let ready_for_online_chat =
        cfg.enabled && api_key_configured && !cfg.base_url.trim().is_empty();
    Ok(AgentConfigStatus {
        config_path: path.to_string_lossy().to_string(),
        enabled: cfg.enabled,
        base_url: cfg.base_url,
        model: cfg.model,
        api_key_configured,
        api_key_hint: redact_api_key(&cfg.api_key),
        ca_cert_pem: cfg.ca_cert_pem,
        timeout_secs: cfg.timeout_secs,
        max_tool_rounds: cfg.max_tool_rounds,
        session_retention: cfg.session_retention,
        ready_for_online_chat,
    })
}
