//! Shared v1 writer shape; the archived JSON must satisfy its published schema.

use std::collections::BTreeMap;

use qor_checks::{FileKey, TargetMember};
use serde_json::{Value, json};

use crate::error::{AppError, Result};

pub(crate) fn v1_file_rows(
    rows: &[Value],
    members: &BTreeMap<FileKey, TargetMember>,
) -> Result<Vec<Value>> {
    rows.iter()
        .map(|row| {
            let view = row["view"]
                .as_str()
                .ok_or_else(|| AppError::Invalid("检查文件缺少视图".into()))?;
            let path = row["path"]
                .as_str()
                .ok_or_else(|| AppError::Invalid("检查文件缺少路径".into()))?;
            let member = members
                .get(&FileKey::new(view, path))
                .ok_or_else(|| AppError::Invalid(format!("检查文件不是目标成员: {view}:{path}")))?;
            let parse = row["parse_status"].as_str().unwrap_or("NOT_CHECKED");
            let status = match parse {
                "COMPLETE" => "PARSED",
                "FAILED" => "FAILED",
                _ => "NOT_CHECKED",
            };
            let note = row["error"]
                .as_str()
                .or_else(|| row["reason"].as_str())
                .unwrap_or(if parse == "PARTIAL" {
                    "轻量部分解析（仅覆盖接口/端口摘要，未做完整语义解析）"
                } else {
                    ""
                });
            let facts = row["pool_file"]
                .as_str()
                .and_then(|p| p.rsplit('/').next())
                .or_else(|| row["facts_ref"].as_str());
            let mut file = json!({
                "view": view,
                "path": path,
                "version": member.version,
                "absolute_path": member.path.to_string_lossy(),
                "status": status,
                "facts": facts,
                "note": note,
            });
            if let Some(link) = &member.link_path {
                file["link_path"] = json!(link);
            }
            if status == "NOT_CHECKED" {
                file["not_checked_reason"] = if parse == "PARTIAL" {
                    Value::Null
                } else if parse == "NOT_CHECKED" && row["reason"] == "SKIP_PARSE_VIEW_POLICY" {
                    json!("SKIPPED_VIEW")
                } else {
                    json!("NON_PARSEABLE")
                };
            }
            Ok(file)
        })
        .collect()
}

/// Derive an enriched ephemeral CLI/API summary envelope (adds `pass_checks`, `total_checks`,
/// and `verdict`) WITHOUT mutating the strict schema-validated `report["summary"]` archived on disk.
pub(crate) fn cli_summary_view(schema_summary: &Value, checks: &[Value]) -> Value {
    let mut out = schema_summary.clone();
    let pass_checks = checks.iter().filter(|v| v["result"] == "PASS").count();
    let failed_checks = checks.iter().filter(|v| v["result"] == "FAIL").count();
    let inconclusive_checks = checks.iter().filter(|v| v["result"] == "INCONCLUSIVE").count();
    let verdict = if failed_checks > 0 {
        "FAIL"
    } else if inconclusive_checks > 0 || pass_checks == 0 {
        "INCONCLUSIVE"
    } else {
        "PASS"
    };
    if let Some(obj) = out.as_object_mut() {
        obj.insert("pass_checks".into(), json!(pass_checks));
        obj.insert("total_checks".into(), json!(checks.len()));
        obj.insert("verdict".into(), json!(verdict));
    }
    out
}

pub(crate) fn v1_summary(checks: &[Value], files: &[Value], comparisons: &[Value]) -> Value {
    json!({
        "failed_checks": checks.iter().filter(|v| v["result"] == "FAIL").count(),
        "inconclusive_checks": checks.iter().filter(|v| v["result"] == "INCONCLUSIVE").count(),
        "failed_files": files.iter().filter(|v| v["status"] == "FAILED").count(),
        "files_with_new_source": comparisons.iter().filter(|v| {
            v["baseline_version"].as_str() != v["version"].as_str()
        }).count(),
        "files_with_confirmed_content_change": comparisons.iter().filter(|v| {
            v["content_status"] == "CURRENT_CONTENT_DIFF"
        }).count(),
    })
}

pub(crate) fn ensure_nonempty_results(checks: &[Value]) -> Result<()> {
    if checks.is_empty() {
        return Err(AppError::Invalid(
            "没有产生规则结论；不能发布空检查结果".into(),
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::PathBuf;

    #[test]
    fn v1_rows_and_summary_keep_unknown_distinct_from_zero() {
        let mut members = BTreeMap::new();
        members.insert(
            FileKey::new("LEF", "a.lef"),
            TargetMember {
                version: "D1".into(),
                path: PathBuf::from("/synthetic/a.lef"),
                rel_path: Some("a.lef".into()),
                link_path: None,
            },
        );
        let files = v1_file_rows(
            &[json!({"view":"LEF","path":"a.lef","parse_status":"FAILED","error":"bad LEF"})],
            &members,
        )
        .unwrap();
        assert_eq!(files[0]["status"], "FAILED");
        assert_eq!(files[0]["facts"], Value::Null);
        let checks = [json!({"result":"INCONCLUSIVE"})];
        let summary = v1_summary(&checks, &files, &[]);
        assert_eq!(summary["failed_files"], 1);
        assert_eq!(summary["inconclusive_checks"], 1);
        assert!(ensure_nonempty_results(&[]).is_err());
        let partial = v1_file_rows(
            &[json!({"view":"LEF","path":"a.lef","parse_status":"PARTIAL"})],
            &members,
        )
        .unwrap();
        assert_eq!(partial[0]["status"], "NOT_CHECKED");
        assert_eq!(partial[0]["not_checked_reason"], Value::Null);
        assert!(partial[0]["note"].as_str().unwrap().contains("轻量部分解析"));
    }
}
