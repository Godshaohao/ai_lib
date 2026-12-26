//! Single-source-of-truth read-only `ReportViewModel` consumed identically by
//! Excel (`rust_xlsxwriter`), Offline HTML (`minijinja`), and Workbench JSON APIs.

use qor_checks::parse_pvt_from_path;
use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct FileRowVm {
    pub view: String,
    pub path: String,
    pub version: String,
    pub parse_status: String,
    pub sha256_short: String,
    pub process: String,
    pub voltage: String,
    pub temperature: String,
    pub rc: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct CheckRowVm {
    pub check_id: String,
    pub result: String,
    pub severity: String,
    pub coverage: String,
    pub scope_count: usize,
    pub findings_count: usize,
    pub detail: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct FindingRowVm {
    pub check_id: String,
    pub view: String,
    pub path: String,
    pub object_type: String,
    pub object_name: String,
    pub diff_type: String,
    pub old_value: String,
    pub new_value: String,
    pub detail: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ChangeRowVm {
    pub view: String,
    pub path: String,
    pub baseline_version: String,
    pub version: String,
    pub object_type: String,
    pub object_name: String,
    pub attribute: String,
    pub old_value: String,
    pub new_value: String,
    pub unit: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ReportViewModel {
    pub vendor: String,
    pub library: String,
    pub business_ip: Option<String>,
    pub revision: String,
    pub baseline: Option<String>,
    pub accepted_revision: Option<String>,
    pub run_at: String,
    pub state: String,
    pub verdict: String,
    pub total_files: usize,
    pub parsed_complete: usize,
    pub parsed_partial: usize,
    pub parsed_failed: usize,
    pub not_checked: usize,
    pub pass_checks: usize,
    pub fail_checks: usize,
    pub inconclusive_checks: usize,
    pub checks: Vec<CheckRowVm>,
    pub findings: Vec<FindingRowVm>,
    pub files: Vec<FileRowVm>,
    pub changes: Vec<ChangeRowVm>,
}

/// Build the unified, strictly read-only `ReportViewModel` from a saved CheckResult / FormalCheckResult JSON.
pub fn build_report_viewmodel(
    report: &Value,
    accepted_revision: Option<&str>,
) -> ReportViewModel {
    let s = |k: &str| {
        report
            .get(k)
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string()
    };
    let revision = report
        .get("revision")
        .or_else(|| report.get("nl_version"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();

    let mut files = Vec::new();
    let mut parsed_complete = 0usize;
    let mut parsed_partial = 0usize;
    let mut parsed_failed = 0usize;
    let mut not_checked = 0usize;

    if let Some(arr) = report.get("files").and_then(Value::as_array) {
        for f in arr {
            let view = f.get("view").and_then(Value::as_str).unwrap_or("").to_string();
            let path = f.get("path").and_then(Value::as_str).unwrap_or("").to_string();
            let version = f.get("version").and_then(Value::as_str).unwrap_or("").to_string();
            let note_str = f
                .get("note")
                .or_else(|| f.get("error"))
                .and_then(Value::as_str)
                .unwrap_or("");
            let raw_st = f
                .get("status")
                .or_else(|| f.get("parse_status"))
                .and_then(Value::as_str)
                .unwrap_or("NOT_CHECKED");
            let st = if raw_st == "NOT_CHECKED"
                && (note_str.contains("轻量部分解析") || note_str.contains("解析覆盖不完整"))
            {
                "PARTIAL".to_string()
            } else {
                raw_st.to_string()
            };
            match st.as_str() {
                "PARSED" | "COMPLETE" => parsed_complete += 1,
                "PARTIAL" => parsed_partial += 1,
                "FAILED" => parsed_failed += 1,
                _ => not_checked += 1,
            }
            let sha = f.get("raw_sha256").and_then(Value::as_str).unwrap_or("");
            let sha256_short = sha.chars().take(12).collect();
            let (process, voltage, temperature, rc) = if view == "LIBERTY" || view == "DB" {
                let p = parse_pvt_from_path(&path, None);
                (p.process, p.voltage, p.temperature, p.rc)
            } else {
                (String::new(), String::new(), String::new(), String::new())
            };
            files.push(FileRowVm {
                view,
                path,
                version,
                parse_status: st,
                sha256_short,
                process,
                voltage,
                temperature,
                rc,
            });
        }
    }

    let mut checks = Vec::new();
    let mut findings = Vec::new();
    let mut pass_checks = 0usize;
    let mut fail_checks = 0usize;
    let mut inconclusive_checks = 0usize;

    if let Some(arr) = report.get("checks").and_then(Value::as_array) {
        for c in arr {
            let cid = c.get("check_id").and_then(Value::as_str).unwrap_or("").to_string();
            let res = c
                .get("result")
                .and_then(Value::as_str)
                .unwrap_or("INCONCLUSIVE")
                .to_string();
            match res.as_str() {
                "PASS" => pass_checks += 1,
                "FAIL" => fail_checks += 1,
                _ => inconclusive_checks += 1,
            }
            let sev = c
                .get("severity")
                .and_then(Value::as_str)
                .unwrap_or(if res == "FAIL" {
                    "ERROR"
                } else if res == "PASS" {
                    "INFO"
                } else {
                    "WARNING"
                })
                .to_string();
            let cov = c
                .get("coverage")
                .and_then(Value::as_str)
                .unwrap_or("UNKNOWN")
                .to_string();
            let scope_count = c
                .get("scope_file_keys")
                .and_then(Value::as_array)
                .map(Vec::len)
                .unwrap_or(0);
            let f_arr = c.get("findings").and_then(Value::as_array);
            let findings_count = f_arr.map(Vec::len).unwrap_or(0);
            let detail = c.get("detail").and_then(Value::as_str).unwrap_or("").to_string();

            if let Some(flist) = f_arr {
                for item in flist {
                    findings.push(FindingRowVm {
                        check_id: cid.clone(),
                        view: item.get("view").and_then(Value::as_str).unwrap_or("").to_string(),
                        path: item.get("path").and_then(Value::as_str).unwrap_or("").to_string(),
                        object_type: item.get("object_type").and_then(Value::as_str).unwrap_or("").to_string(),
                        object_name: item.get("object_name").and_then(Value::as_str).unwrap_or("").to_string(),
                        diff_type: item.get("diff_type").and_then(Value::as_str).unwrap_or("").to_string(),
                        old_value: item.get("old_value").and_then(Value::as_str).unwrap_or("").to_string(),
                        new_value: item.get("new_value").and_then(Value::as_str).unwrap_or("").to_string(),
                        detail: item.get("detail").and_then(Value::as_str).unwrap_or("").to_string(),
                    });
                }
            }

            checks.push(CheckRowVm {
                check_id: cid,
                result: res,
                severity: sev,
                coverage: cov,
                scope_count,
                findings_count,
                detail,
            });
        }
    }

    let mut changes = Vec::new();
    if let Some(arr) = report.get("changes").and_then(Value::as_array) {
        for ch in arr {
            changes.push(ChangeRowVm {
                view: ch.get("view").and_then(Value::as_str).unwrap_or("").to_string(),
                path: ch.get("path").and_then(Value::as_str).unwrap_or("").to_string(),
                baseline_version: ch.get("baseline_version").and_then(Value::as_str).unwrap_or("").to_string(),
                version: ch.get("version").and_then(Value::as_str).unwrap_or("").to_string(),
                object_type: ch.get("object_type").and_then(Value::as_str).unwrap_or("").to_string(),
                object_name: ch.get("object_name").and_then(Value::as_str).unwrap_or("").to_string(),
                attribute: ch.get("attribute").and_then(Value::as_str).unwrap_or("").to_string(),
                old_value: val_to_display(ch.get("old_value")),
                new_value: val_to_display(ch.get("new_value")),
                unit: ch.get("unit").and_then(Value::as_str).unwrap_or("").to_string(),
            });
        }
    }

    let verdict = if fail_checks > 0 {
        "FAIL".to_string()
    } else if inconclusive_checks > 0 || pass_checks == 0 {
        "PARTIAL".to_string()
    } else {
        "PASS".to_string()
    };

    ReportViewModel {
        vendor: s("vendor"),
        library: s("library"),
        business_ip: report
            .get("business_ip")
            .and_then(Value::as_str)
            .map(ToString::to_string),
        revision,
        baseline: report
            .get("baseline")
            .and_then(Value::as_str)
            .map(ToString::to_string),
        accepted_revision: accepted_revision.map(ToString::to_string),
        run_at: s("run_at"),
        state: s("state"),
        verdict,
        total_files: files.len(),
        parsed_complete,
        parsed_partial,
        parsed_failed,
        not_checked,
        pass_checks,
        fail_checks,
        inconclusive_checks,
        checks,
        findings,
        files,
        changes,
    }
}

fn val_to_display(v: Option<&Value>) -> String {
    match v {
        None | Some(Value::Null) => String::new(),
        Some(Value::String(s)) => s.clone(),
        Some(other) => other.to_string(),
    }
}
