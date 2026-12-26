//! Out-of-process JSON subprocess plugin protocol.
//!
//! Replaces dynamic Python `importlib.import_module` so site-specific PD/EDA rules
//! authored in Python, Perl, Tcl, or Shell can plug cleanly into the static Rust binary:
//! - Request JSON written to child `stdin`
//! - `PluginOutput` JSON read from child `stdout`
//! - Non-zero exit code returns structured `ChecksError::ExternalPlugin`.

use std::io::Write;
use std::path::Path;
use std::process::{Command, Stdio};

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::error::{ChecksError, Result};
use crate::types::{CheckContext, PluginOutput};

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ExternalPluginSpec {
    pub name: String,
    pub version: String,
    pub executable: String,
    #[serde(default)]
    pub args: Vec<String>,
}

pub fn run_external_plugin(
    spec: &ExternalPluginSpec,
    ctx: &CheckContext<'_>,
) -> Result<PluginOutput> {
    let exe = Path::new(&spec.executable);
    let mut child = Command::new(exe)
        .args(&spec.args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| ChecksError::ExternalPlugin {
            plugin: spec.name.clone(),
            detail: format!("无法启动插件可执行文件 {}: {e}", spec.executable),
        })?;

    let target_list: Vec<Value> = ctx
        .target
        .iter()
        .map(|(k, m)| {
            json!({
                "view": k.view,
                "path": k.path,
                "version": m.version,
                "abs_path": m.path,
                "link_path": m.link_path,
            })
        })
        .collect();
    let baseline_list: Vec<Value> = ctx
        .baseline
        .iter()
        .map(|(k, m)| {
            json!({
                "view": k.view,
                "path": k.path,
                "version": m.version,
                "abs_path": m.path,
            })
        })
        .collect();

    let request = json!({
        "protocol": "ai_lib_qor_plugin.v1",
        "plugin": spec.name,
        "version": spec.version,
        "params": ctx.plugin_params.get(&spec.name).cloned().unwrap_or(Value::Null),
        "target": target_list,
        "baseline": baseline_list,
    });
    let payload = serde_json::to_vec(&request).map_err(|e| ChecksError::Json {
        context: format!("序列化外部插件请求 {}", spec.name),
        source: e,
    })?;

    if let Some(mut stdin) = child.stdin.take() {
        stdin.write_all(&payload).map_err(|e| ChecksError::ExternalPlugin {
            plugin: spec.name.clone(),
            detail: format!("写入 stdin 失败: {e}"),
        })?;
    }

    let output = child.wait_with_output().map_err(|e| ChecksError::ExternalPlugin {
        plugin: spec.name.clone(),
        detail: format!("等待插件退出失败: {e}"),
    })?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
        return Err(ChecksError::ExternalPlugin {
            plugin: spec.name.clone(),
            detail: if stderr.is_empty() {
                format!("exit status {}", output.status)
            } else {
                stderr
            },
        });
    }

    let parsed: PluginOutput =
        serde_json::from_slice(&output.stdout).map_err(|e| ChecksError::ExternalPlugin {
            plugin: spec.name.clone(),
            detail: format!("插件输出非合法 PluginOutput JSON: {e}"),
        })?;
    Ok(parsed)
}
