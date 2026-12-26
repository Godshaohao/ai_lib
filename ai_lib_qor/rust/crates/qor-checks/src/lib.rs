//! Layer 3 (`qor-checks`): QoR check plugins, linear PVT/RC lexer, Union-Find LEF pairing,
//! and out-of-process JSON plugin protocol.

pub mod diff_plugins;
pub mod error;
pub mod external_plugin;
pub mod lef_liberty;
pub mod path_context;
pub mod pvt_lexer;
pub mod types;
pub mod union_find;

use std::collections::BTreeMap;

use serde_json::{Value, json};

pub use error::{ChecksError, Result};
pub use external_plugin::{ExternalPluginSpec, run_external_plugin};
pub use pvt_lexer::{PvtParsed, RcInfo, parse_pvt_from_path, parse_rc_from_filename, pvt_parsed_to_json};
pub use types::{
    BaselineFactLoader, CheckContext, DataRequirement, FileKey, LoadedFact, PluginMeta,
    PluginOutput, TargetMember,
};

pub fn builtin_plugins() -> Vec<PluginMeta> {
    vec![
        PluginMeta {
            name: "LEF_LIBERTY_PIN_MATCH".into(),
            version: "1.1".into(),
            title: "LEF ↔ Liberty 引脚一致性".into(),
            description: "LEF Macro 与 Liberty Cell 信号/PG 引脚核验（支持 Union-Find 重叠分组与 4 层配对）".into(),
            required_views: vec!["LEF".into(), "LIBERTY".into()],
            requires_baseline: false,
            data_requirement: DataRequirement::InterfaceSummary,
            category: "FACTS".into(),
        },
        PluginMeta {
            name: "LEF_MACRO_DIFF".into(),
            version: "1.1".into(),
            title: "LEF Macro 跨版本对比".into(),
            description: "LEF Macro SIZE 与 Pin 跨版本对比".into(),
            required_views: vec!["LEF".into()],
            requires_baseline: true,
            data_requirement: DataRequirement::InterfaceSummary,
            category: "DIFF".into(),
        },
        PluginMeta {
            name: "LIBERTY_INTERFACE_DIFF".into(),
            version: "1.1".into(),
            title: "Liberty 接口与工作条件对比".into(),
            description: "Liberty Cell/Pin 与 operating_conditions 跨版本对比（跨 Corner 差异去重）".into(),
            required_views: vec!["LIBERTY".into()],
            requires_baseline: true,
            data_requirement: DataRequirement::InterfaceSummary,
            category: "DIFF".into(),
        },
        PluginMeta {
            name: "VERILOG_PARTIAL_DIFF".into(),
            version: "1.1".into(),
            title: "Verilog 模块端口对比".into(),
            description: "Verilog 轻量模块端口跨版本对比（PARTIAL）".into(),
            required_views: vec!["VERILOG".into()],
            requires_baseline: true,
            data_requirement: DataRequirement::InterfaceSummary,
            category: "DIFF".into(),
        },
        PluginMeta {
            name: "NETLIST_PARTIAL_DIFF".into(),
            version: "1.1".into(),
            title: "CDL / SPICE 子电路对比".into(),
            description: "CDL/SPICE 轻量子电路引脚跨版本对比（PARTIAL）".into(),
            required_views: vec!["CDL".into(), "SPICE".into()],
            requires_baseline: true,
            data_requirement: DataRequirement::InterfaceSummary,
            category: "DIFF".into(),
        },
        PluginMeta {
            name: "LIB_DB_PAIRING".into(),
            version: "1.1".into(),
            title: "LIB ↔ DB 清单配对".into(),
            description: "零磁盘扫描的 .lib 与 .db 双向配对核验".into(),
            required_views: vec!["LIBERTY".into(), "DB".into()],
            requires_baseline: false,
            data_requirement: DataRequirement::ManifestOnly,
            category: "MANIFEST".into(),
        },
        PluginMeta {
            name: "PVT_RC_CORNER_DIFF".into(),
            version: "1.0".into(),
            title: "PVT / RC Corner 增减对比".into(),
            description: "基于线性 PVT/RC 词法扫描器的跨版本 Corner 覆盖对比".into(),
            required_views: vec!["LIBERTY".into(), "DB".into()],
            requires_baseline: true,
            data_requirement: DataRequirement::ManifestOnly,
            category: "DIFF".into(),
        },
    ]
}

pub fn plugin_versions(selected: &[String]) -> BTreeMap<String, String> {
    let all: BTreeMap<String, String> = builtin_plugins()
        .into_iter()
        .map(|p| (p.name, p.version))
        .collect();
    if selected.is_empty() {
        return all;
    }
    selected
        .iter()
        .filter_map(|name| all.get(name).map(|v| (name.clone(), v.clone())))
        .collect()
}

pub fn run_builtin_plugin(name: &str, ctx: &CheckContext<'_>) -> Result<PluginOutput> {
    match name {
        "LEF_LIBERTY_PIN_MATCH" => Ok(lef_liberty::run_lef_liberty_pin_match(ctx)),
        "LEF_MACRO_DIFF" => Ok(diff_plugins::run_lef_macro_diff(ctx)),
        "LIBERTY_INTERFACE_DIFF" => Ok(diff_plugins::run_liberty_interface_diff(ctx)),
        "VERILOG_PARTIAL_DIFF" => Ok(diff_plugins::run_verilog_partial_diff(ctx)),
        "NETLIST_PARTIAL_DIFF" => Ok(diff_plugins::run_netlist_partial_diff(ctx)),
        "LIB_DB_PAIRING" => Ok(diff_plugins::run_lib_db_pairing(ctx)),
        "PVT_RC_CORNER_DIFF" => Ok(diff_plugins::run_pvt_rc_corner_diff(ctx)),
        other => Err(ChecksError::Invalid(format!("未知检查插件: {other}"))),
    }
}

pub fn run_selected_plugins(
    selected: &[String],
    external: &[ExternalPluginSpec],
    ctx: &CheckContext<'_>,
) -> Result<PluginOutput> {
    let mut agg = PluginOutput::default();
    let names: Vec<String> = if selected.is_empty() {
        builtin_plugins().into_iter().map(|p| p.name).collect()
    } else {
        selected.to_vec()
    };

    for name in names {
        let part = if let Some(ext) = external.iter().find(|e| e.name == name) {
            run_external_plugin(ext, ctx)?
        } else {
            run_builtin_plugin(&name, ctx)?
        };
        agg.checks.extend(part.checks);
        agg.comparisons.extend(part.comparisons);
        agg.partial_comparisons.extend(part.partial_comparisons);
        agg.changes.extend(part.changes);
    }
    Ok(agg)
}

/// Evaluate canonical CheckResult summary counts & quality verdict code (`PASS`/`FAIL`/`PARTIAL`).
pub fn summarize_checks(checks: &[Value]) -> Value {
    let mut pass = 0usize;
    let mut fail = 0usize;
    let mut inconclusive = 0usize;
    for c in checks {
        match c.get("result").and_then(Value::as_str).unwrap_or("") {
            "PASS" => pass += 1,
            "FAIL" => fail += 1,
            _ => inconclusive += 1,
        }
    }
    let verdict = if fail > 0 {
        "FAIL"
    } else if inconclusive > 0 || pass == 0 {
        "PARTIAL"
    } else {
        "PASS"
    };
    json!({
        "pass": pass,
        "fail": fail,
        "inconclusive": inconclusive,
        "total": checks.len(),
        "verdict": verdict,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashSet;

    #[test]
    fn pvt_lexer_handles_glued_dual_rail_and_rc_t_edition() {
        let p1 = parse_pvt_from_path(
            "timing/ccs/lvtffgnp_0p88v_v1p8_m40c_cworst_CCworst_T.lib.gz",
            None,
        );
        assert_eq!(p1.process, "FFGNP");
        assert_eq!(p1.voltages, vec!["0.88V", "1.8V"]);
        assert_eq!(p1.temperature, "-40C");
        assert_eq!(p1.rc, "cworst_CCworst_T");
        assert_eq!(p1.models, vec!["CCS"]);

        // Release tag `v1p0` must NOT be misidentified as 1V voltage
        let p2 = parse_pvt_from_path("stdcell_lib_v1p0_ssgnp0p675v125c_cmaxt.lib", None);
        assert_eq!(p2.process, "SSGNP");
        assert_eq!(p2.voltages, vec!["0.675V"]);
        assert_eq!(p2.temperature, "125C");
        assert_eq!(p2.rc, "cworst_T");
    }

    #[test]
    fn union_find_groups_overlapping_lefs_in_linear_time() {
        let m0: HashSet<String> = ["A", "B"].into_iter().map(String::from).collect();
        let m1: HashSet<String> = ["B", "C"].into_iter().map(String::from).collect();
        let m2: HashSet<String> = ["D"].into_iter().map(String::from).collect();
        let target: HashSet<String> = ["A", "B", "C", "D"].into_iter().map(String::from).collect();
        let groups = union_find::group_indices_by_macro_overlap(&[&m0, &m1, &m2], &target);
        assert_eq!(groups, vec![vec![0, 1], vec![2]]);
    }
}
