//! Layer 4 (`qor-application`): Path Trie file identity, 3-bucket typed config,
//! content-addressed facts pool, L2 effective, L3 FileIndex, 2PC human acceptance,
//! file-level IP partitioning, unified parallel RAW/Formal CheckRunner, and sqlx SQLite catalog projection.

pub mod catalog_projection;
pub mod check_report_contract;
pub mod check_runner;
pub mod compute_pool;
pub mod error;
pub mod effective_composition;
pub mod fact_resolver;
pub mod facts_pool;
pub mod file_identity;
pub mod formal_checks;
pub mod ip_partition;
pub mod minimal_effective;
pub mod minimal_file_index;
pub mod path_acceptance;
pub mod path_config;

pub use catalog_projection::{
    PROJECTION_VERSION, catalog_db_path, catalog_enabled, query_libraries, query_libraries_async,
    rebuild_catalog, rebuild_catalog_async,
};
pub use check_report_contract::{ReportSummaryView, read_check_report_summary};
pub use check_runner::{
    CheckRunOptions, DRY_RUN_REPORT_HTML, DRY_RUN_REPORT_JSON, DryRunCheckOptions,
    DryRunFileChoice, infer_dry_run_rules, run_dry_run_check, run_effective_check,
};
pub use compute_pool::{
    MAX_COMPUTE_WORKERS, default_compute_workers, file_mem_weight, path_mem_weight,
    resolve_worker_count, run_parallel_bounded,
};
pub use error::{AppError, Result};
pub use effective_composition::{
    CompositionPlan, DeliveryRule, FileChoice, PackageKind, load_composition_plan,
    save_composition_plan,
};
pub use fact_resolver::{
    FactCacheKey, FactResolveStats, ResolvedFact, clear_process_fact_cache, resolve_member_fact,
};
pub use facts_pool::{
    commit_staged_pool_blob, commit_staged_pool_blob_with_replace, pool_rel_path,
    project_interface_summary, read_pool, stage_pool_blob, stage_pool_blob_with_replace,
};
pub use file_identity::{
    DeliveryIdentityInfo, PathNormPolicy, analyze_delivery_identities, can_basename_relocate,
    delivery_views_from_value, format_logical_key, identity_semantics_sha256,
    identity_semantics_spec, is_in_effective_scope, is_technical_entry,
};
pub use formal_checks::{FormalCheckOptions, run_formal_check};
pub use ip_partition::{
    classify_delivery_files, match_ips_in_file, match_ips_in_text, partition_library,
};
pub use minimal_effective::{
    auto_evolve_effective, derive_processed_versions, load_deliveries, load_effective_history,
    preview_composition_plan,
};
pub use minimal_file_index::{FILE_INDEX_MANIFEST_SCHEMA, build_index, refresh_index};
pub use path_acceptance::{
    accept_revision, acceptance_status, rollback_acceptance, view_pairing_digest,
};
pub use path_config::{
    CheckPolicyConfig, RuntimeConfig, SourceScopeConfig, effective_exclude_patterns,
    effective_path_normalization, effective_scope_digest, effective_scope_policy,
    load_library_check_policy, path_normalization_digest, registration_times_digest,
};

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::BTreeMap;

    #[test]
    fn path_trie_peels_vendor_and_version_wrappers_safely() {
        let mut views = BTreeMap::new();
        views.insert(
            "LIBERTY".to_string(),
            vec![
                "synopsys/pkg_a/1.01a_pre3/ckrpt1_ew/1.01a_pre3/timing/a.lib".to_string(),
                "synopsys/pkg_a/1.01a_pre3/ckrpt1_ew/1.01a_pre3/timing/b.lib".to_string(),
            ],
        );
        views.insert("DOC".to_string(), vec!["doc/README.txt".to_string()]);
        let info = analyze_delivery_identities(&views, &PathNormPolicy::default());
        assert_eq!(info.detected_strip_prefix, "synopsys/pkg_a/1.01a_pre3");
        assert_eq!(
            info.by_rel[&(
                "LIBERTY".into(),
                "synopsys/pkg_a/1.01a_pre3/ckrpt1_ew/1.01a_pre3/timing/a.lib".into()
            )],
            "ckrpt1_ew/timing/a.lib"
        );
    }

    #[test]
    fn path_trie_rejects_peeling_into_collision() {
        let mut views = BTreeMap::new();
        views.insert("LEF".to_string(), vec!["a.lef".into(), "v1.0/a.lef".into()]);
        let info = analyze_delivery_identities(&views, &PathNormPolicy::default());
        assert_eq!(info.detected_strip_prefix, "");
        assert!(info.collisions.is_empty());
    }

    #[test]
    fn ip_matching_longest_subsumption_and_mixed_split() {
        let ips = vec!["ddr".into(), "ddr_phy".into(), "pcie".into()];
        assert_eq!(match_ips_in_text("ddr_phy_ss.lib", &ips), vec!["ddr_phy"]);

        let files = vec![
            ("LEF".into(), "ddr_phy_top.lef".into()),
            ("LIBERTY".into(), "pcie_ss.lib".into()),
            ("DOC".into(), "README.txt".into()),
        ];
        let res = classify_delivery_files("20260101_combo", &files, &ips);
        assert_eq!(res["outcome"], "MIXED");
        assert_eq!(res["shared_files"], serde_json::json!(["DOC:README.txt"]));
    }
}
