//! Layer 5 (`qor-reporting`): Unified read-only `ReportViewModel`, `minijinja` offline HTML
//! & EDA script generator (`AutoEscape::None` for `.csh.j2`), and `rust_xlsxwriter` Excel reports.

pub mod eda_scripts;
pub mod error;
pub mod excel_report;
pub mod html_report;
pub mod viewmodel;

pub use eda_scripts::render_eda_script;
pub use error::{ReportingError, Result};
pub use excel_report::{
    render_check_excel_bytes, sanitize_sheet_name, write_check_excel_atomic,
    write_overview_excel_atomic,
};
pub use html_report::{render_offline_html, write_offline_html_atomic};
pub use viewmodel::{
    ChangeRowVm, CheckRowVm, FileRowVm, FindingRowVm, ReportViewModel, build_report_viewmodel,
};

#[cfg(test)]
mod tests {
    use super::*;
    use calamine::{Reader, Xlsx, open_workbook};
    use serde_json::json;

    #[test]
    fn excel_roundtrip_verified_with_calamine_and_html_escapes_safely() {
        let report = json!({
            "vendor": "tsmc",
            "library": "stdcell",
            "revision": "rev_0002",
            "baseline": "rev_0001",
            "run_at": "2026-12-25T10:00:00Z",
            "state": "SUCCEEDED",
            "files": [
                {"view": "LIBERTY", "path": "lib/demo_ssg_0p72v_125c_cworst_T.lib", "version": "20260110_v2", "parse_status": "COMPLETE", "raw_sha256": "abcdef1234567890"}
            ],
            "checks": [
                {
                    "check_id": "LEF_LIBERTY_PIN_MATCH",
                    "result": "FAIL",
                    "coverage": "COMPLETE",
                    "scope_file_keys": ["lef/a.lef", "lib/a.lib"],
                    "detail": "Pin <script>alert(1)</script> mismatch",
                    "findings": [{
                        "view": "LIBERTY", "path": "lib/a.lib", "object_type": "PIN",
                        "object_name": "AND2.A1", "diff_type": "MISSING_PIN",
                        "old_value": "INPUT", "new_value": "MISSING", "detail": "missing"
                    }]
                }
            ],
            "changes": []
        });
        let vm = build_report_viewmodel(&report, Some("rev_0001"));
        assert_eq!(vm.verdict, "FAIL");
        assert_eq!(vm.fail_checks, 1);
        assert_eq!(vm.files[0].process, "SSG");
        assert_eq!(vm.files[0].rc, "cworst_T");

        // Verify XSS auto-escape in offline HTML (minijinja escapes `/` as `&#x2f;`)
        let html = render_offline_html(&vm).unwrap();
        assert!(!html.contains("<script>alert(1)</script>"));
        assert!(
            html.contains("&lt;script&gt;alert(1)&lt;&#x2f;script&gt;")
                || html.contains("&lt;script&gt;alert(1)&lt;/script&gt;")
        );

        // Write Excel via rust_xlsxwriter and verify every sheet via calamine!
        let tmp = tempfile::tempdir().unwrap();
        let xlsx_path = tmp.path().join("report.xlsx");
        write_check_excel_atomic(&vm, &xlsx_path).unwrap();

        let mut book: Xlsx<_> = open_workbook(&xlsx_path).unwrap();
        assert_eq!(
            book.sheet_names(),
            vec![
                "01-摘要总览",
                "02-规则与差异明细",
                "03-文件与PVT清单",
                "04-差异与对象变更"
            ]
        );
        let range = book.worksheet_range("03-文件与PVT清单").unwrap();
        assert_eq!(range.height(), 2);
        assert_eq!(range.get((1, 5)).unwrap().to_string(), "SSG");
        assert_eq!(range.get((1, 8)).unwrap().to_string(), "cworst_T");
    }
}
