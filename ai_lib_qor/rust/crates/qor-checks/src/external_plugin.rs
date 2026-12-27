//! Out-of-process JSON subprocess plugin protocol with timeout and bounded stdout/stderr guards.
//!
//! Replaces dynamic Python `importlib.import_module` so site-specific PD/EDA rules
//! authored in Python, Perl, Tcl, or Shell can plug cleanly into the static Rust binary:
//! - Request JSON written to child `stdin`
//! - `PluginOutput` JSON read from child `stdout` (capped at 16 MiB)
//! - Explicit timeout guard (default 60s) kills runaway subprocesses cleanly
//! - Non-zero exit code returns structured `ChecksError::ExternalPlugin`.

use std::io::{Read, Write};
#[cfg(unix)]
use std::os::unix::process::CommandExt;
use std::path::Path;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::error::{ChecksError, Result};
use crate::types::{CheckContext, PluginOutput};

pub const DEFAULT_PLUGIN_TIMEOUT_SECS: u64 = 60;
pub const MAX_PLUGIN_OUTPUT_BYTES: usize = 16 * 1024 * 1024; // 16 MiB cap per stream

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ExternalPluginSpec {
    pub name: String,
    pub version: String,
    pub executable: String,
    #[serde(default)]
    pub args: Vec<String>,
    /// Optional per-plugin wall-clock timeout in seconds (defaults to 60s).
    #[serde(default)]
    pub timeout_secs: Option<u64>,
}

fn read_bounded<R: Read>(mut reader: R, cap: usize) -> std::io::Result<(Vec<u8>, bool)> {
    let mut buf = Vec::new();
    let mut limited = reader.by_ref().take((cap + 1) as u64);
    limited.read_to_end(&mut buf)?;
    let exceeded = buf.len() > cap;
    if exceeded {
        buf.truncate(cap);
    }
    Ok((buf, exceeded))
}

pub fn run_external_plugin(
    spec: &ExternalPluginSpec,
    ctx: &CheckContext<'_>,
) -> Result<PluginOutput> {
    let timeout = Duration::from_secs(
        spec.timeout_secs
            .unwrap_or(DEFAULT_PLUGIN_TIMEOUT_SECS)
            .max(1),
    );
    let exe = Path::new(&spec.executable);
    let mut cmd = Command::new(exe);
    cmd.args(&spec.args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(unix)]
    cmd.process_group(0);
    let mut child = cmd.spawn().map_err(|e| ChecksError::ExternalPlugin {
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

    // Drain stdout and stderr concurrently with bounded caps so pipes never deadlock or OOM.
    let stdout_pipe = child.stdout.take();
    let stderr_pipe = child.stderr.take();
    let stdout_handle = std::thread::spawn(move || match stdout_pipe {
        Some(p) => read_bounded(p, MAX_PLUGIN_OUTPUT_BYTES),
        None => Ok((Vec::new(), false)),
    });
    let stderr_handle = std::thread::spawn(move || match stderr_pipe {
        Some(p) => read_bounded(p, MAX_PLUGIN_OUTPUT_BYTES),
        None => Ok((Vec::new(), false)),
    });

    if let Some(mut stdin) = child.stdin.take() {
        let _ = stdin.write_all(&payload);
    }

    let start = Instant::now();
    let status = loop {
        match child.try_wait() {
            Ok(Some(st)) => break st,
            Ok(None) => {
                if start.elapsed() >= timeout {
                    #[cfg(unix)]
                    {
                        let pgid = format!("-{}", child.id());
                        let _ = Command::new("kill")
                            .args(["-KILL", &pgid])
                            .stdin(Stdio::null())
                            .stdout(Stdio::null())
                            .stderr(Stdio::null())
                            .status();
                    }
                    let _ = child.kill();
                    let _ = child.wait();
                    drop(stdout_handle);
                    drop(stderr_handle);
                    return Err(ChecksError::ExternalPlugin {
                        plugin: spec.name.clone(),
                        detail: format!(
                            "插件执行超时（超过 {} 秒），已强制终止子进程组",
                            timeout.as_secs()
                        ),
                    });
                }
                std::thread::sleep(Duration::from_millis(15));
            }
            Err(e) => {
                let _ = child.kill();
                let _ = child.wait();
                return Err(ChecksError::ExternalPlugin {
                    plugin: spec.name.clone(),
                    detail: format!("等待插件退出失败: {e}"),
                });
            }
        }
    };

    let (stdout_bytes, stdout_exceeded) = stdout_handle
        .join()
        .map_err(|_| ChecksError::ExternalPlugin {
            plugin: spec.name.clone(),
            detail: "读取插件 stdout 线程异常".into(),
        })?
        .map_err(|e| ChecksError::ExternalPlugin {
            plugin: spec.name.clone(),
            detail: format!("读取插件 stdout 失败: {e}"),
        })?;
    let (stderr_bytes, _) = stderr_handle
        .join()
        .map_err(|_| ChecksError::ExternalPlugin {
            plugin: spec.name.clone(),
            detail: "读取插件 stderr 线程异常".into(),
        })?
        .map_err(|e| ChecksError::ExternalPlugin {
            plugin: spec.name.clone(),
            detail: format!("读取插件 stderr 失败: {e}"),
        })?;

    if stdout_exceeded {
        return Err(ChecksError::ExternalPlugin {
            plugin: spec.name.clone(),
            detail: format!(
                "插件 stdout 输出超过上限 {} MiB",
                MAX_PLUGIN_OUTPUT_BYTES / (1024 * 1024)
            ),
        });
    }

    if !status.success() {
        let stderr = String::from_utf8_lossy(&stderr_bytes).trim().to_string();
        return Err(ChecksError::ExternalPlugin {
            plugin: spec.name.clone(),
            detail: if stderr.is_empty() {
                format!("exit status {status}")
            } else {
                stderr
            },
        });
    }

    let parsed: PluginOutput =
        serde_json::from_slice(&stdout_bytes).map_err(|e| ChecksError::ExternalPlugin {
            plugin: spec.name.clone(),
            detail: format!("插件输出非合法 PluginOutput JSON: {e}"),
        })?;
    Ok(parsed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::{BTreeMap, HashMap};

    fn empty_ctx<'a>(
        target: &'a BTreeMap<crate::types::FileKey, crate::types::TargetMember>,
        baseline: &'a BTreeMap<crate::types::FileKey, crate::types::TargetMember>,
        facts: &'a BTreeMap<crate::types::FileKey, crate::types::LoadedFact>,
        params: &'a HashMap<String, Value>,
    ) -> CheckContext<'a> {
        CheckContext {
            target,
            baseline,
            facts,
            plugin_params: params,
            pvt_rc_custom_rules: None,
            view_pairing_rules: &[],
            explicit_plugins: true,
            sampled_out_libs: 0,
            is_incremental: false,
            changed_views: Vec::new(),
            obtain_baseline: None,
        }
    }

    #[test]
    fn external_plugin_kills_hanging_process_on_timeout() {
        let target = BTreeMap::new();
        let baseline = BTreeMap::new();
        let facts = BTreeMap::new();
        let params = HashMap::new();
        let ctx = empty_ctx(&target, &baseline, &facts, &params);
        let spec = ExternalPluginSpec {
            name: "hang_test".into(),
            version: "1.0".into(),
            executable: "/bin/sh".into(),
            args: vec!["-c".into(), "sleep 10".into()],
            timeout_secs: Some(1),
        };
        let t0 = Instant::now();
        let err = run_external_plugin(&spec, &ctx).unwrap_err();
        assert!(t0.elapsed() < Duration::from_secs(5));
        assert!(err.to_string().contains("超时"));
    }

    #[test]
    fn external_plugin_parses_valid_json_response() {
        let target = BTreeMap::new();
        let baseline = BTreeMap::new();
        let facts = BTreeMap::new();
        let params = HashMap::new();
        let ctx = empty_ctx(&target, &baseline, &facts, &params);
        let spec = ExternalPluginSpec {
            name: "ok_test".into(),
            version: "1.0".into(),
            executable: "/bin/sh".into(),
            args: vec![
                "-c".into(),
                r#"cat >/dev/null; printf '{"checks":[{"check_id":"EXT_OK","result":"PASS"}]}'"#
                    .into(),
            ],
            timeout_secs: Some(5),
        };
        let out = run_external_plugin(&spec, &ctx).unwrap();
        assert_eq!(out.checks.len(), 1);
        assert_eq!(out.checks[0]["check_id"], "EXT_OK");
    }
}
