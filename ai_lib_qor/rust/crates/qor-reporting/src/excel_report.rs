//! Multi-sheet Excel workbook generator powered by `rust_xlsxwriter 0.95`
//! consuming the unified `ReportViewModel`, with atomic `0644` file writes.

use std::path::Path;

use qor_versions::write_bytes_atomic;
use rust_xlsxwriter::{Color, Format, Workbook};
use serde_json::Value;

use crate::error::Result;
use crate::viewmodel::ReportViewModel;

/// Sanitize Excel worksheet tab name (max 31 chars, strip forbidden `[]:*?/\`).
pub fn sanitize_sheet_name(raw: &str) -> String {
    let cleaned: String = raw
        .chars()
        .map(|c| {
            if matches!(c, '[' | ']' | ':' | '*' | '?' | '/' | '\\') {
                '_'
            } else {
                c
            }
        })
        .collect();
    let trimmed = cleaned.trim().trim_matches('\'');
    let out: String = trimmed.chars().take(31).collect();
    if out.is_empty() {
        "Sheet1".to_string()
    } else {
        out
    }
}

pub fn render_check_excel_bytes(vm: &ReportViewModel) -> Result<Vec<u8>> {
    let mut wb = Workbook::new();

    let hdr_fmt = Format::new()
        .set_bold()
        .set_background_color(Color::RGB(0x1F4E79))
        .set_font_color(Color::White);
    let pass_fmt = Format::new()
        .set_bold()
        .set_font_color(Color::RGB(0x15803D));
    let fail_fmt = Format::new()
        .set_bold()
        .set_font_color(Color::RGB(0xB91C1C));
    let warn_fmt = Format::new()
        .set_bold()
        .set_font_color(Color::RGB(0xB45309));

    // Sheet 1: 01-摘要总览
    {
        let ws = wb.add_worksheet();
        ws.set_name(&sanitize_sheet_name("01-摘要总览"))?;
        ws.set_column_width(0, 22)?;
        ws.set_column_width(1, 52)?;

        ws.write_string_with_format(0, 0, "指标项", &hdr_fmt)?;
        ws.write_string_with_format(0, 1, "值", &hdr_fmt)?;

        let kv: [(&str, String); 13] = [
            ("供应商 (Vendor)", vm.vendor.clone()),
            ("来源库 (Library)", vm.library.clone()),
            ("业务 IP 轨道", vm.business_ip.clone().unwrap_or_else(|| "单轨".into())),
            ("目标版本 (Revision)", vm.revision.clone()),
            ("基线版本 (Baseline)", vm.baseline.clone().unwrap_or_else(|| "无基线".into())),
            ("人工采纳版本", vm.accepted_revision.clone().unwrap_or_else(|| "未采纳".into())),
            ("综合结论 (Verdict)", vm.verdict.clone()),
            ("运行状态", vm.state.clone()),
            ("检查时间", vm.run_at.clone()),
            ("总文件数", vm.total_files.to_string()),
            ("完整/部分/失败/未检", format!("{}/{}/{}/{}", vm.parsed_complete, vm.parsed_partial, vm.parsed_failed, vm.not_checked)),
            ("规则通过 / 失败 / 无法判定", format!("{} / {} / {}", vm.pass_checks, vm.fail_checks, vm.inconclusive_checks)),
            ("结构化差异条数", vm.findings.len().to_string()),
        ];
        for (idx, (k, v)) in kv.iter().enumerate() {
            let row = (idx + 1) as u32;
            ws.write_string(row, 0, *k)?;
            if *k == "综合结论 (Verdict)" {
                let fmt = match v.as_str() {
                    "PASS" => &pass_fmt,
                    "FAIL" => &fail_fmt,
                    _ => &warn_fmt,
                };
                ws.write_string_with_format(row, 1, v, fmt)?;
            } else {
                ws.write_string(row, 1, v)?;
            }
        }
        ws.set_freeze_panes(1, 0)?;
    }

    // Sheet 2: 02-规则与差异明细
    {
        let ws = wb.add_worksheet();
        ws.set_name(&sanitize_sheet_name("02-规则与差异明细"))?;
        let headers = ["规则ID", "结论", "覆盖度", "文件数", "差异数", "说明"];
        for (c, h) in headers.iter().enumerate() {
            ws.write_string_with_format(0, c as u16, *h, &hdr_fmt)?;
        }
        for (idx, chk) in vm.checks.iter().enumerate() {
            let r = (idx + 1) as u32;
            ws.write_string(r, 0, &chk.check_id)?;
            let fmt = match chk.result.as_str() {
                "PASS" => &pass_fmt,
                "FAIL" => &fail_fmt,
                _ => &warn_fmt,
            };
            ws.write_string_with_format(r, 1, &chk.result, fmt)?;
            ws.write_string(r, 2, &chk.coverage)?;
            ws.write_number(r, 3, chk.scope_count as f64)?;
            ws.write_number(r, 4, chk.findings_count as f64)?;
            ws.write_string(r, 5, &chk.detail)?;
        }
        ws.set_column_width(0, 26)?;
        ws.set_column_width(1, 14)?;
        ws.set_column_width(2, 12)?;
        ws.set_column_width(5, 64)?;
        ws.set_freeze_panes(1, 0)?;
        ws.autofilter(0, 0, vm.checks.len() as u32, 5)?;
    }

    // Sheet 3: 03-文件与PVT清单
    {
        let ws = wb.add_worksheet();
        ws.set_name(&sanitize_sheet_name("03-文件与PVT清单"))?;
        let headers = [
            "视图", "相对路径", "交付版本", "解析状态", "SHA256前缀", "Process", "Voltage", "Temp", "RC",
        ];
        for (c, h) in headers.iter().enumerate() {
            ws.write_string_with_format(0, c as u16, *h, &hdr_fmt)?;
        }
        for (idx, f) in vm.files.iter().enumerate() {
            let r = (idx + 1) as u32;
            ws.write_string(r, 0, &f.view)?;
            ws.write_string(r, 1, &f.path)?;
            ws.write_string(r, 2, &f.version)?;
            ws.write_string(r, 3, &f.parse_status)?;
            ws.write_string(r, 4, &f.sha256_short)?;
            ws.write_string(r, 5, &f.process)?;
            ws.write_string(r, 6, &f.voltage)?;
            ws.write_string(r, 7, &f.temperature)?;
            ws.write_string(r, 8, &f.rc)?;
        }
        ws.set_column_width(0, 12)?;
        ws.set_column_width(1, 44)?;
        ws.set_column_width(2, 20)?;
        ws.set_freeze_panes(1, 0)?;
        ws.autofilter(0, 0, vm.files.len() as u32, 8)?;
    }

    // Sheet 4: 04-差异与对象变更
    {
        let ws = wb.add_worksheet();
        ws.set_name(&sanitize_sheet_name("04-差异与对象变更"))?;
        let headers = [
            "来源规则", "视图", "路径", "对象类型", "对象名", "差异类型", "旧值", "新值", "说明",
        ];
        for (c, h) in headers.iter().enumerate() {
            ws.write_string_with_format(0, c as u16, *h, &hdr_fmt)?;
        }
        for (idx, f) in vm.findings.iter().enumerate() {
            let r = (idx + 1) as u32;
            ws.write_string(r, 0, &f.check_id)?;
            ws.write_string(r, 1, &f.view)?;
            ws.write_string(r, 2, &f.path)?;
            ws.write_string(r, 3, &f.object_type)?;
            ws.write_string(r, 4, &f.object_name)?;
            ws.write_string(r, 5, &f.diff_type)?;
            ws.write_string(r, 6, &f.old_value)?;
            ws.write_string(r, 7, &f.new_value)?;
            ws.write_string(r, 8, &f.detail)?;
        }
        ws.set_column_width(0, 24)?;
        ws.set_column_width(2, 36)?;
        ws.set_column_width(4, 24)?;
        ws.set_column_width(8, 56)?;
        ws.set_freeze_panes(1, 0)?;
    }

    Ok(wb.save_to_buffer()?)
}

pub fn write_check_excel_atomic(vm: &ReportViewModel, output_path: &Path) -> Result<()> {
    let buf = render_check_excel_bytes(vm)?;
    write_bytes_atomic(output_path, &buf, false, None)?;
    Ok(())
}

/// Export workspace-level overview Excel directly from Catalog library rows.
pub fn write_overview_excel_atomic(libraries: &[Value], output_path: &Path) -> Result<()> {
    let mut wb = Workbook::new();
    let hdr_fmt = Format::new()
        .set_bold()
        .set_background_color(Color::RGB(0x1F4E79))
        .set_font_color(Color::White);
    let ws = wb.add_worksheet();
    ws.set_name(&sanitize_sheet_name("01-工作区库总览"))?;

    let headers = [
        "供应商", "来源库", "IP类型", "交付数", "Formal数", "有效版本数", "最新版本", "已采纳版本", "索引状态", "最新质检结论",
    ];
    for (c, h) in headers.iter().enumerate() {
        ws.write_string_with_format(0, c as u16, *h, &hdr_fmt)?;
    }
    for (idx, row) in libraries.iter().enumerate() {
        let r = (idx + 1) as u32;
        ws.write_string(r, 0, row.get("vendor").and_then(Value::as_str).unwrap_or(""))?;
        ws.write_string(r, 1, row.get("library").and_then(Value::as_str).unwrap_or(""))?;
        ws.write_string(r, 2, row.get("ip_type").and_then(Value::as_str).unwrap_or(""))?;
        ws.write_number(r, 3, row.get("delivery_count").and_then(Value::as_i64).unwrap_or(0) as f64)?;
        ws.write_number(r, 4, row.get("formal_count").and_then(Value::as_i64).unwrap_or(0) as f64)?;
        ws.write_number(r, 5, row.get("revision_count").and_then(Value::as_i64).unwrap_or(0) as f64)?;
        ws.write_string(r, 6, row.get("latest_revision").and_then(Value::as_str).unwrap_or(""))?;
        ws.write_string(r, 7, row.get("accepted_revision").and_then(Value::as_str).unwrap_or("未采纳"))?;
        ws.write_string(r, 8, row.get("index_status").and_then(Value::as_str).unwrap_or(""))?;
        ws.write_string(r, 9, row.get("latest_check_quality").and_then(Value::as_str).unwrap_or("未检查"))?;
    }
    ws.set_freeze_panes(1, 0)?;
    ws.autofilter(0, 0, libraries.len() as u32, 9)?;

    let buf = wb.save_to_buffer()?;
    write_bytes_atomic(output_path, &buf, false, None)?;
    Ok(())
}
