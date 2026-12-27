//! Unified multi-core parallel QoR CheckRunner (Stage 2).
//!
//! Architectural upgrades over Python `minimal_checks.py` / `formal_checks.py`:
//! - Structured multi-core parallel parsing via `std::thread::scope` (zero GIL, zero extra crates)
//! - Immediate disk-staging of full facts into `facts/fact_ca_<VIEW>_<hash16>.json.gz`
//! - Compact `InterfaceSummary` kept in RAM so 60+ corner Liberty libraries never OOM
//! - Atomic commit of pool blobs + immutable CheckResult JSON + `latest_check.json` under `lock_dir`.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use chrono::Utc;
use qor_checks::{
    CheckContext, ExternalPluginSpec, FileKey, LoadedFact, TargetMember, plugin_versions,
    run_selected_plugins,
};
use qor_facts::{ParseProfile, supported_views};
use qor_sources::layout::{library_folder, storage_dir};
use qor_sources::timestamps::utc_text;
use qor_versions::{lock_dir, update_pointer, validate_schema, write_json_atomic};
use serde_json::{Map, Value, json};

use crate::check_report_contract::{
    cli_summary_view, ensure_nonempty_results, v1_file_rows, v1_summary,
};
use crate::compute_pool::{path_mem_weight, run_parallel_bounded};
use crate::error::{AppError, Result};
use crate::fact_resolver::{FactResolveStats, ResolvedFact, resolve_member_fact};
use crate::facts_pool::{commit_staged_pool_blob_with_replace, read_pool};
use crate::minimal_effective::{
    flatten_effective_views, load_deliveries, load_effective_history, norm_business_ip,
};
use crate::path_config::{load_library_check_policy, load_view_pairing_rules};

#[derive(Clone, Debug)]
pub struct CheckRunOptions {
    pub work: PathBuf,
    pub vendor: String,
    pub library: String,
    pub revision: Option<String>,
    pub baseline: Option<String>,
    pub business_ip: Option<String>,
    pub plugins: Vec<String>,
    pub external_plugins: Vec<ExternalPluginSpec>,
    pub max_workers: usize,
    pub allow_pg: bool,
}

fn build_member_map(
    effective: &Value,
    deliveries: &BTreeMap<String, Value>,
) -> Result<BTreeMap<FileKey, TargetMember>> {
    let flat = flatten_effective_views(effective);
    let mut out = BTreeMap::new();
    for ((view, rel), ver) in flat {
        let delivery = deliveries
            .get(&ver)
            .ok_or_else(|| AppError::Invalid(format!("交付版本不存在: {ver}")))?;
        let root = delivery["root"].as_str().unwrap_or("");
        let abs = PathBuf::from(root).join(&rel);
        out.insert(
            FileKey::new(view, rel.clone()),
            TargetMember {
                version: ver,
                path: abs,
                rel_path: Some(rel),
                link_path: None,
            },
        );
    }
    Ok(out)
}

fn effective_delta_context(
    target: &BTreeMap<FileKey, TargetMember>,
    previous: &BTreeMap<FileKey, TargetMember>,
) -> (bool, Vec<String>) {
    let changed_views: Vec<String> = target.keys().chain(previous.keys())
        .filter(|key| target.get(*key).map(|m| &m.version)
            != previous.get(*key).map(|m| &m.version))
        .map(|key| key.view.clone()).collect::<BTreeSet<_>>()
        .into_iter().collect();
    let inherited = target.iter().any(|(key, member)|
        previous.get(key).map(|old| &old.version) == Some(&member.version));
    (inherited && !changed_views.is_empty(), changed_views)
}

struct StagedPoolCommit {
    staged_path: Option<PathBuf>,
    final_path: PathBuf,
    replace_existing: bool,
}

fn facts_id_from_pool_rel(pool_rel: &str) -> String {
    Path::new(pool_rel)
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or(pool_rel)
        .to_string()
}

/// Run a complete parallel QoR check on an Effective revision and atomically archive the result.
pub fn run_effective_check(opts: &CheckRunOptions) -> Result<Value> {
    let ip = norm_business_ip(opts.business_ip.as_deref())?;
    let folder = library_folder(&opts.work, &opts.vendor, &opts.library)?;
    let deliveries = load_deliveries(&folder, &opts.vendor, &opts.library)?;
    let history = load_effective_history(&folder, &opts.library, ip.as_deref())?;
    if history.is_empty() {
        return Err(AppError::Invalid("该库尚无有效版本，请先运行 L2 演化".into()));
    }

    let target_idx = if let Some(req_rev) = &opts.revision {
        history
            .iter()
            .position(|(_, _, doc)| doc["revision"].as_str() == Some(req_rev.as_str()))
            .ok_or_else(|| AppError::Invalid(format!("未找到目标有效版本: {req_rev}")))?
    } else {
        history.len() - 1
    };
    let target_doc = &history[target_idx].2;
    let target_rev = target_doc["revision"].as_str().unwrap().to_string();

    let baseline_doc: Option<&Value> = match opts.baseline.as_deref().map(str::trim) {
        Some("__none__") => None,
        None | Some("") | Some("__prev_file__") => {
            if target_idx > 0 {
                Some(&history[target_idx - 1].2)
            } else {
                None
            }
        }
        Some(base_rev) => Some(
            history
                .iter()
                .find(|(_, _, doc)| doc["revision"].as_str() == Some(base_rev))
                .map(|(_, _, d)| d)
                .ok_or_else(|| AppError::Invalid(format!("未找到基线有效版本: {base_rev}")))?,
        ),
    };
    let baseline_rev = baseline_doc.map(|d| d["revision"].as_str().unwrap().to_string());

    let policy = load_library_check_policy(&opts.work, &opts.vendor, &opts.library)?;
    let (view_pairing_rules, view_pairing_digest) = load_view_pairing_rules(&folder, &opts.vendor, &opts.library, ip.as_deref())?;
    let skip_views: HashSet<String> = policy.skip_parse_views.iter().cloned().collect();
    let supported: HashSet<&str> = supported_views().iter().copied().collect();

    let target_members = build_member_map(target_doc, &deliveries)?;
    let baseline_members = match baseline_doc {
        Some(bd) => build_member_map(bd, &deliveries)?,
        None => BTreeMap::new(),
    };
    let previous_members = if target_idx > 0 {
        build_member_map(&history[target_idx - 1].2, &deliveries)?
    } else {
        BTreeMap::new()
    };
    let (is_incremental, changed_views) = effective_delta_context(&target_members, &previous_members);

    // Unified CheckPlan: collect parseable target + baseline members, deduplicated by physical (view, path),
    // and resolve ALL of them in one parallel bounded FactResolver pass (Hash-First -> LRU -> Singleflight -> Disk Pool).
    let mut file_rows: Vec<Value> = Vec::new();
    let mut plan_items: Vec<(String, PathBuf, FileKey, TargetMember)> = Vec::new();
    let mut plan_seen: HashMap<(String, PathBuf), usize> = HashMap::new();
    let mut target_plan_links: Vec<(FileKey, String, usize)> = Vec::new();

    for (k, m) in &target_members {
        if skip_views.contains(&k.view) {
            file_rows.push(json!({
                "view": k.view,
                "path": k.path,
                "version": m.version,
                "parse_status": "NOT_CHECKED",
                "reason": "SKIP_PARSE_VIEW_POLICY",
            }));
        } else if supported.contains(k.view.as_str()) {
            let dedup_key = (k.view.clone(), m.path.clone());
            let idx = *plan_seen.entry(dedup_key).or_insert_with(|| {
                let i = plan_items.len();
                plan_items.push((k.view.clone(), m.path.clone(), k.clone(), m.clone()));
                i
            });
            target_plan_links.push((k.clone(), m.version.clone(), idx));
        } else {
            file_rows.push(json!({
                "view": k.view,
                "path": k.path,
                "version": m.version,
                "parse_status": "NOT_CHECKED",
                "reason": "UNSUPPORTED_VIEW",
            }));
        }
    }

    let mut baseline_plan_links: Vec<((String, PathBuf), usize)> = Vec::new();
    for (k, m) in &baseline_members {
        if skip_views.contains(&k.view) || !supported.contains(k.view.as_str()) {
            continue;
        }
        let dedup_key = (k.view.clone(), m.path.clone());
        let idx = *plan_seen.entry(dedup_key.clone()).or_insert_with(|| {
            let i = plan_items.len();
            plan_items.push((k.view.clone(), m.path.clone(), k.clone(), m.clone()));
            i
        });
        baseline_plan_links.push((dedup_key, idx));
    }

    let resolve_stats = FactResolveStats::default();
    let profile = ParseProfile::InterfaceNoLut;
    let (resolved_slots, workers) = run_parallel_bounded(
        &plan_items,
        opts.max_workers,
        |(_, path, _, _)| path_mem_weight(path),
        |(_, _, key, member)| {
            resolve_member_fact(
                Some(&folder),
                key,
                member,
                opts.allow_pg,
                profile,
                true,
                &resolve_stats,
            )
            .map_err(|e| e.to_string())
        },
    );

    let mut staged_commits: Vec<StagedPoolCommit> = Vec::new();
    let mut facts_map: BTreeMap<FileKey, LoadedFact> = BTreeMap::new();
    let mut facts_evidence = Map::new();

    for slot in &resolved_slots {
        if let Ok(entry) = slot {
            if let Some(final_path) = &entry.final_path {
                if entry.staged_path.is_some() {
                    staged_commits.push(StagedPoolCommit {
                        staged_path: entry.staged_path.clone(),
                        final_path: final_path.clone(),
                        replace_existing: entry.replace_existing,
                    });
                }
            }
        }
    }

    for (key, ver, idx) in &target_plan_links {
        match &resolved_slots[*idx] {
            Ok(entry) => {
                let facts_id = facts_id_from_pool_rel(&entry.pool_rel);
                file_rows.push(json!({
                    "view": key.view,
                    "path": key.path,
                    "version": ver,
                    "parse_status": entry.parse_status,
                    "raw_sha256": entry.raw_sha256,
                    "pool_file": entry.pool_rel,
                }));
                facts_evidence.insert(
                    facts_id.clone(),
                    json!({
                        "storage": "CONTENT_ADDRESSED_POOL",
                        "pool_file": entry.pool_rel,
                        "raw_sha256": entry.raw_sha256,
                    }),
                );
                facts_map.insert(
                    key.clone(),
                    LoadedFact {
                        facts_id,
                        fact: entry.slim_fact.clone(),
                    },
                );
            }
            Err(err_msg) => {
                file_rows.push(json!({
                    "view": key.view,
                    "path": key.path,
                    "version": ver,
                    "parse_status": "FAILED",
                    "error": err_msg,
                }));
            }
        }
    }

    // Pre-populated baseline lookup map (O(1) instant hit during plugin execution, zero serial disk I/O)
    let mut baseline_prefetched: HashMap<(String, PathBuf), std::result::Result<LoadedFact, String>> =
        HashMap::with_capacity(baseline_plan_links.len());
    for (dedup_key, idx) in baseline_plan_links {
        match &resolved_slots[idx] {
            Ok(entry) => {
                let facts_id = facts_id_from_pool_rel(&entry.pool_rel);
                facts_evidence.entry(facts_id.clone()).or_insert_with(|| {
                    json!({
                        "storage": "CONTENT_ADDRESSED_POOL",
                        "pool_file": entry.pool_rel,
                        "raw_sha256": entry.raw_sha256,
                    })
                });
                baseline_prefetched.insert(
                    dedup_key,
                    Ok(LoadedFact {
                        facts_id,
                        fact: entry.slim_fact.clone(),
                    }),
                );
            }
            Err(err_msg) => {
                baseline_prefetched.insert(dedup_key, Err(err_msg.clone()));
            }
        }
    }

    let baseline_fallback_cache: Mutex<HashMap<(String, PathBuf), LoadedFact>> =
        Mutex::new(HashMap::new());
    let baseline_staged: Mutex<Vec<StagedPoolCommit>> = Mutex::new(Vec::new());
    let baseline_loader = |view: &str,
                           rel_path: &str,
                           member: &TargetMember|
     -> qor_checks::Result<LoadedFact> {
        let dk = (view.to_string(), member.path.clone());
        if let Some(prefetched) = baseline_prefetched.get(&dk) {
            return prefetched
                .clone()
                .map_err(qor_checks::ChecksError::Invalid);
        }
        if let Some(hit) = baseline_fallback_cache.lock().unwrap().get(&dk) {
            return Ok(hit.clone());
        }
        let key = FileKey::new(view, rel_path);
        let entry: ResolvedFact = resolve_member_fact(
            Some(&folder),
            &key,
            member,
            opts.allow_pg,
            profile,
            true,
            &resolve_stats,
        )
        .map_err(|e| qor_checks::ChecksError::Invalid(e.to_string()))?;
        let facts_id = facts_id_from_pool_rel(&entry.pool_rel);
        let loaded = LoadedFact {
            facts_id,
            fact: entry.slim_fact,
        };
        if let Some(final_path) = entry.final_path {
            if entry.staged_path.is_some() {
                baseline_staged.lock().unwrap().push(StagedPoolCommit {
                    staged_path: entry.staged_path,
                    final_path,
                    replace_existing: entry.replace_existing,
                });
            }
        }
        baseline_fallback_cache
            .lock()
            .unwrap()
            .insert(dk, loaded.clone());
        Ok(loaded)
    };

    let selected_plugins = if !opts.plugins.is_empty() {
        opts.plugins.clone()
    } else {
        policy.check_plugins.clone()
    };

    let ctx = CheckContext {
        target: &target_members,
        baseline: &baseline_members,
        facts: &facts_map,
        plugin_params: &policy.check_plugin_params,
        pvt_rc_custom_rules: policy.pvt_rc_custom_rules.as_ref(),
        view_pairing_rules: &view_pairing_rules,
        explicit_plugins: !opts.plugins.is_empty(),
        sampled_out_libs: 0,
        is_incremental,
        changed_views,
        obtain_baseline: if baseline_members.is_empty() {
            None
        } else {
            Some(&baseline_loader)
        },
    };

    let plugin_out = run_selected_plugins(&selected_plugins, &opts.external_plugins, &ctx)?;
    staged_commits.extend(baseline_staged.into_inner().unwrap());

    ensure_nonempty_results(&plugin_out.checks)?;
    let report_files = v1_file_rows(&file_rows, &target_members)?;
    let summary = v1_summary(&plugin_out.checks, &report_files, &plugin_out.comparisons);
    let run_at = utc_text(None);
    let yyyymmdd = Utc::now().format("%Y%m%d").to_string();

    let report = json!({
        "schema_version": "check_result.path.v1",
        "run_id": uuid::Uuid::new_v4().simple().to_string(),
        "vendor": opts.vendor,
        "library": opts.library,
        "revision": target_rev,
        "baseline": baseline_rev,
        "run_at": run_at,
        "state": "SUCCEEDED",
        "files": report_files,
        "checks": plugin_out.checks,
        "comparisons": plugin_out.comparisons,
        "partial_comparisons": plugin_out.partial_comparisons,
        "changes": plugin_out.changes,
        "facts_evidence": Value::Object(facts_evidence),
        "summary": summary,
        "note": "Rust 有效版检查；结论仅限本次规则和文件覆盖范围",
        "tooling": {
            "plugins": selected_plugins,
            "plugin_versions": plugin_versions(&selected_plugins),
            "view_pairing_digest": view_pairing_digest,
        },
    });
    let mut report = report;
    if let Some(ip) = &ip {
        report["business_ip"] = json!(ip);
        report["track_id"] = json!(format!("{}/{}::{ip}", opts.vendor, opts.library));
    }
    if report["files"].as_array().into_iter().flatten().any(|row| {
        row["status"] == "FAILED"
            || row["note"]
                .as_str()
                .map(|n| n.contains("轻量部分解析") || n.contains("解析覆盖不完整"))
                .unwrap_or(false)
    }) {
        report["state"] = json!("PARTIAL");
    }
    validate_schema(&report, "check_result_path")?;

    // Atomic commit under per-library lock: publish all staged pool blobs FIRST, then CheckResult + pointer
    let report_rel = {
        let _lock = lock_dir(&folder)?;
        for item in &staged_commits {
            commit_staged_pool_blob_with_replace(
                item.staged_path.as_deref(),
                &item.final_path,
                item.replace_existing,
            )?;
        }
        let log_dir = storage_dir(&folder, "log")?;
        let base_stem = match &ip {
            Some(ip_s) => format!("check__{ip_s}__{target_rev}_{yyyymmdd}"),
            None => format!("check_{}_{target_rev}_{yyyymmdd}", opts.library),
        };
        let mut fname = format!("{base_stem}.json");
        let mut seq = 2usize;
        while log_dir.join(&fname).exists() {
            fname = format!("{base_stem}_{seq}.json");
            seq += 1;
        }
        let target_path = log_dir.join(&fname);
        write_json_atomic(&target_path, &report, true)?;

        let ptr_name = match &ip {
            Some(ip_s) => format!("latest_check__{ip_s}.json"),
            None => "latest_check.json".to_string(),
        };
        let rel = format!("log/{fname}");
        let current_history = load_effective_history(&folder, &opts.library, ip.as_deref())?;
        if current_history.last().and_then(|(_, _, doc)| doc["revision"].as_str()) == Some(target_rev.as_str()) {
            update_pointer(&folder, &ptr_name, &rel)?;
        }
        rel
    };

    // Quick verification helper exported for tests: ensure pool read works
    let _ = read_pool;

    let cli_summary = cli_summary_view(&report["summary"], &plugin_out.checks);
    Ok(json!({
        "report_path": report_rel,
        "revision": target_rev,
        "baseline": baseline_rev,
        "verdict": cli_summary["verdict"],
        "summary": cli_summary,
        "workers_used": workers,
        "parsed_files": facts_map.len(),
        "cache_stats": resolve_stats.to_json(),
        "report": report,
    }))
}

#[derive(Clone, Debug, serde::Serialize, serde::Deserialize)]
pub struct DryRunFileChoice {
    #[serde(default)]
    pub view: String,
    #[serde(default)]
    pub version: String,
    #[serde(alias = "rel_path")]
    pub path: String,
}

#[derive(Clone, Debug)]
pub struct DryRunCheckOptions {
    pub work: PathBuf,
    pub vendor: String,
    pub library: String,
    pub files: Vec<DryRunFileChoice>,
    pub baseline_files: Vec<DryRunFileChoice>,
    pub baseline: Option<String>,
    pub business_ip: Option<String>,
    pub plugins: Vec<String>,
    pub external_plugins: Vec<ExternalPluginSpec>,
    pub max_workers: usize,
    pub allow_pg: bool,
}

pub const DRY_RUN_REPORT_JSON: &str = "dry_run_check.json";
pub const DRY_RUN_REPORT_HTML: &str = "dry_run_check.html";

fn infer_view_from_filename(path: &str) -> String {
    let low = path.to_ascii_lowercase();
    if low.ends_with(".lef") || low.ends_with(".lef.gz") {
        "LEF".to_string()
    } else if low.ends_with(".lib") || low.ends_with(".lib.gz") {
        "LIBERTY".to_string()
    } else if low.ends_with(".db") {
        "DB".to_string()
    } else if low.ends_with(".v") || low.ends_with(".sv") || low.ends_with(".v.gz") {
        "VERILOG".to_string()
    } else if low.ends_with(".cdl") || low.ends_with(".cdl.gz") {
        "CDL".to_string()
    } else if low.ends_with(".spi") || low.ends_with(".sp") || low.ends_with(".spice") {
        "SPICE".to_string()
    } else if low.ends_with(".gds") || low.ends_with(".gds2") || low.ends_with(".gds.gz") {
        "GDS".to_string()
    } else if low.ends_with(".sdc") {
        "SDC".to_string()
    } else {
        "OTHER".to_string()
    }
}

fn normalized_choice_view(choice: &DryRunFileChoice) -> String {
    if choice.view.trim().is_empty() {
        infer_view_from_filename(&choice.path)
    } else {
        choice.view.trim().to_ascii_uppercase()
    }
}

/// Automatically infer which QoR check & cross-file comparison rules apply to an arbitrary
/// Dry-Run selection (`files` + optional explicit `baseline_files` or revision `baseline`).
pub fn infer_dry_run_rules(
    files: &[DryRunFileChoice],
    baseline_files: &[DryRunFileChoice],
    baseline_rev: Option<&str>,
) -> Value {
    let mut target_views: BTreeMap<String, usize> = BTreeMap::new();
    let mut base_views: BTreeMap<String, usize> = BTreeMap::new();
    for f in files {
        if !f.path.trim().is_empty() {
            *target_views.entry(normalized_choice_view(f)).or_insert(0) += 1;
        }
    }
    for f in baseline_files {
        if !f.path.trim().is_empty() {
            *base_views.entry(normalized_choice_view(f)).or_insert(0) += 1;
        }
    }
    let has_rev_baseline = baseline_rev
        .map(str::trim)
        .filter(|s| !s.is_empty() && *s != "__none__")
        .is_some();
    let has_explicit_ab = !baseline_files.is_empty();

    let mut active_ids: Vec<String> = Vec::new();
    let mut rules_meta: Vec<Value> = Vec::new();
    let mut push_rule = |id: &str, title: &str, category: &str, active: bool, reason: String| {
        if active && !active_ids.iter().any(|x| x == id) {
            active_ids.push(id.to_string());
        }
        rules_meta.push(json!({
            "check_id": id,
            "title": title,
            "category": category,
            "active": active,
            "reason": reason,
        }));
    };

    let t_lef = target_views.get("LEF").copied().unwrap_or(0);
    let t_lib = target_views.get("LIBERTY").copied().unwrap_or(0);
    let t_db = target_views.get("DB").copied().unwrap_or(0);
    let t_v = target_views.get("VERILOG").copied().unwrap_or(0);
    let t_net = target_views.get("CDL").copied().unwrap_or(0)
        + target_views.get("SPICE").copied().unwrap_or(0);

    let b_lef = base_views.get("LEF").copied().unwrap_or(0);
    let b_lib = base_views.get("LIBERTY").copied().unwrap_or(0);
    let b_v = base_views.get("VERILOG").copied().unwrap_or(0);
    let b_net = base_views.get("CDL").copied().unwrap_or(0)
        + base_views.get("SPICE").copied().unwrap_or(0);

    // 1. LEF <-> LEF comparison
    let lef_diff = (t_lef >= 1 && (b_lef >= 1 || has_rev_baseline)) || (!has_explicit_ab && t_lef >= 2);
    push_rule(
        "LEF_MACRO_DIFF",
        "LEF ↔ LEF Macro / Pin 对比",
        "DIFF",
        lef_diff,
        if !has_explicit_ab && !has_rev_baseline && t_lef >= 2 {
            format!("检测到 {t_lef} 份 LEF 文件，自动按时间/顺序配对执行 LEF ↔ LEF 差异对比")
        } else if lef_diff {
            "目标组与基线均含 LEF，自动启用 LEF Macro/Pin 差异对比".to_string()
        } else {
            "需勾选 ≥2 份 LEF 或指定含 LEF 的对比基线".to_string()
        },
    );

    // 2. LEF <-> Liberty consistency
    let lef_lib = (t_lef >= 1 && t_lib >= 1) || (t_lef + b_lef >= 1 && t_lib + b_lib >= 1 && !has_explicit_ab);
    push_rule(
        "LEF_LIBERTY_PIN_MATCH",
        "LEF ↔ Liberty 引脚一致性",
        "FACTS",
        lef_lib,
        if lef_lib {
            format!("同时包含 LEF ({t_lef}) 与 LIBERTY ({t_lib})，自动启用跨视图引脚一致性检查")
        } else {
            "需同时勾选至少 1 份 LEF 与 1 份 LIBERTY".to_string()
        },
    );

    // 3. Liberty <-> Liberty interface diff
    let lib_diff = (t_lib >= 1 && (b_lib >= 1 || has_rev_baseline)) || (!has_explicit_ab && t_lib >= 2);
    push_rule(
        "LIBERTY_INTERFACE_DIFF",
        "Liberty ↔ Liberty 接口与电压/温度对比",
        "DIFF",
        lib_diff,
        if !has_explicit_ab && !has_rev_baseline && t_lib >= 2 {
            format!("检测到 {t_lib} 份 LIBERTY 文件，自动配对执行 Liberty ↔ Liberty 接口差异对比")
        } else if lib_diff {
            "目标组与基线均含 LIBERTY，自动启用 Liberty 接口差异对比".to_string()
        } else {
            "需勾选 ≥2 份 LIBERTY 或指定含 LIBERTY 的对比基线".to_string()
        },
    );

    // 4. PVT/RC Corner diff
    push_rule(
        "PVT_RC_CORNER_DIFF",
        "PVT / RC Corner 增减对比",
        "DIFF",
        lib_diff,
        if lib_diff {
            "自动分析目标与基线 LIBERTY 的 PVT/RC Corner 集合变化".to_string()
        } else {
            "需 ≥2 份 LIBERTY 或指定对比基线".to_string()
        },
    );

    // 5. LIB <-> DB pairing
    let lib_db = t_lib >= 1 && t_db >= 1;
    push_rule(
        "LIB_DB_PAIRING",
        "LIB ↔ DB 清单配对",
        "MANIFEST",
        lib_db,
        if lib_db {
            format!("同时包含 LIBERTY ({t_lib}) 与 DB ({t_db})，自动校验同名配对完整性")
        } else {
            "需同时勾选 LIBERTY 与 DB 文件".to_string()
        },
    );

    // 6. Verilog <-> Verilog port diff
    let v_diff = (t_v >= 1 && (b_v >= 1 || has_rev_baseline)) || (!has_explicit_ab && t_v >= 2);
    push_rule(
        "VERILOG_PARTIAL_DIFF",
        "Verilog ↔ Verilog 模块端口对比",
        "DIFF",
        v_diff,
        if !has_explicit_ab && !has_rev_baseline && t_v >= 2 {
            format!("检测到 {t_v} 份 Verilog 文件，自动配对执行模块端口与位宽对比")
        } else if v_diff {
            "目标组与基线均含 Verilog，自动启用模块端口对比".to_string()
        } else {
            "需勾选 ≥2 份 Verilog 或指定含 Verilog 的对比基线".to_string()
        },
    );

    // 7. CDL / SPICE <-> CDL / SPICE subckt diff
    let net_diff = (t_net >= 1 && (b_net >= 1 || has_rev_baseline)) || (!has_explicit_ab && t_net >= 2);
    push_rule(
        "NETLIST_PARTIAL_DIFF",
        "CDL / SPICE ↔ 子电路端口对比",
        "DIFF",
        net_diff,
        if !has_explicit_ab && !has_rev_baseline && t_net >= 2 {
            format!("检测到 {t_net} 份 CDL/SPICE 网表，自动配对执行子电路端口对比")
        } else if net_diff {
            "目标组与基线均含 CDL/SPICE，自动启用子电路端口对比".to_string()
        } else {
            "需勾选 ≥2 份 CDL/SPICE 或指定对比基线".to_string()
        },
    );

    let mode = if has_explicit_ab {
        "explicit_ab_compare"
    } else if has_rev_baseline {
        "revision_baseline_compare"
    } else if active_ids.iter().any(|id| id.contains("DIFF")) {
        "auto_pairwise_compare"
    } else {
        "single_group_consistency"
    };

    json!({
        "ok": true,
        "mode": mode,
        "target_views": target_views,
        "baseline_views": base_views,
        "active_plugins": active_ids,
        "rules": rules_meta,
    })
}

fn resolve_dry_run_choice(
    choice: &DryRunFileChoice,
    deliveries: &BTreeMap<String, Value>,
) -> Result<(String, String, PathBuf, String)> {
    let rel_clean = choice.path.trim().replace('\\', "/");
    if rel_clean.is_empty() {
        return Err(AppError::Invalid("文件路径不能为空".into()));
    }
    let view = normalized_choice_view(choice);
    let ver = choice.version.trim().to_string();

    if !ver.is_empty() && ver != "adhoc" {
        let delivery = deliveries
            .get(&ver)
            .ok_or_else(|| AppError::Invalid(format!("未找到交付版本: {ver}")))?;
        if rel_clean.starts_with('/') || rel_clean.split('/').any(|s| s == "..") {
            return Err(AppError::Invalid(format!("非法文件路径: {rel_clean}")));
        }
        let root = delivery["root"].as_str().unwrap_or("");
        let abs = PathBuf::from(root).join(&rel_clean);
        Ok((view, ver, abs, rel_clean))
    } else {
        let p = PathBuf::from(&rel_clean);
        if !p.is_file() {
            return Err(AppError::Invalid(format!("文件不存在: {rel_clean}")));
        }
        let rel_name = p
            .file_name()
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_else(|| rel_clean.clone());
        Ok((view, "adhoc".to_string(), p, rel_name))
    }
}

/// Run a non-mutating Dry-Run QoR check & comparison over arbitrary user-selected files using
/// the exact same `qor-facts` parsers and `qor-checks` plugins, with automatic rule inference
/// (LEF↔LEF, LEF↔LIB, LIB↔LIB, Verilog↔Verilog, CDL↔CDL, LIB↔DB).
///
/// Always overwrites the fixed report path `<lib>/log/dry_run_check.json` and NEVER modifies
/// `effective/`, `delivery/`, `facts/`, `latest_check.json`, or `acceptance/`.
pub fn run_dry_run_check(opts: &DryRunCheckOptions) -> Result<Value> {
    if opts.files.is_empty() {
        return Err(AppError::Invalid("Dry-Run 检查至少需要选择 1 个文件".into()));
    }
    let ip = norm_business_ip(opts.business_ip.as_deref())?;
    let folder = library_folder(&opts.work, &opts.vendor, &opts.library)?;
    let deliveries = load_deliveries(&folder, &opts.vendor, &opts.library)?;
    let history = load_effective_history(&folder, &opts.library, ip.as_deref())?;

    let inferred = infer_dry_run_rules(&opts.files, &opts.baseline_files, opts.baseline.as_deref());

    let baseline_doc: Option<&Value> = if !opts.baseline_files.is_empty() {
        None
    } else {
        opts.baseline.as_deref().and_then(|base_rev| {
            if base_rev.is_empty() || base_rev == "__none__" || base_rev == "__prev_file__" {
                None
            } else {
                history
                    .iter()
                    .find(|(_, _, doc)| doc["revision"].as_str() == Some(base_rev))
                    .map(|(_, _, d)| d)
            }
        })
    };
    if let Some(base_rev) = opts.baseline.as_deref() {
        if !opts.baseline_files.is_empty() {
            return Err(AppError::Invalid("试检不能同时指定基线文件组与基线修订号".into()));
        }
        if !matches!(base_rev, "" | "__none__" | "__prev_file__") && baseline_doc.is_none() {
            return Err(AppError::Invalid(format!("未找到试检基线有效版本: {base_rev}")));
        }
    }

    let policy = load_library_check_policy(&opts.work, &opts.vendor, &opts.library)?;
    let (view_pairing_rules, view_pairing_digest) = load_view_pairing_rules(&folder, &opts.vendor, &opts.library, ip.as_deref())?;
    let supported: HashSet<&str> = supported_views().iter().copied().collect();

    let mut resolved_targets: Vec<(String, String, PathBuf, String)> = Vec::new();
    for choice in &opts.files {
        if choice.path.trim().is_empty() {
            continue;
        }
        resolved_targets.push(resolve_dry_run_choice(choice, &deliveries)?);
    }
    if resolved_targets.is_empty() {
        return Err(AppError::Invalid("没有有效的待检文件".into()));
    }

    let mut target_members: BTreeMap<FileKey, TargetMember> = BTreeMap::new();
    let mut baseline_members: BTreeMap<FileKey, TargetMember> = BTreeMap::new();
    let mut selected_manifest: Vec<Value> = Vec::new();
    let mut baseline_label: Option<String> = baseline_doc
        .and_then(|d| d["revision"].as_str())
        .map(ToString::to_string);

    if !opts.baseline_files.is_empty() {
        // Explicit A (baseline_files) vs B (files) comparison!
        let mut resolved_base: Vec<(String, String, PathBuf, String)> = Vec::new();
        for choice in &opts.baseline_files {
            if choice.path.trim().is_empty() {
                continue;
            }
            resolved_base.push(resolve_dry_run_choice(choice, &deliveries)?);
        }
        // Group by view so 1-to-1 same-view files with different paths (e.g. a.lef vs b.lef) pair cleanly!
        let mut t_by_view: BTreeMap<String, Vec<(String, PathBuf, String)>> = BTreeMap::new();
        let mut b_by_view: BTreeMap<String, Vec<(String, PathBuf, String)>> = BTreeMap::new();
        for (vw, ver, abs, rel) in &resolved_targets {
            selected_manifest.push(json!({"role": "target", "view": vw, "version": ver, "path": rel}));
            t_by_view.entry(vw.clone()).or_default().push((ver.clone(), abs.clone(), rel.clone()));
        }
        for (vw, ver, abs, rel) in &resolved_base {
            selected_manifest.push(json!({"role": "baseline", "view": vw, "version": ver, "path": rel}));
            b_by_view.entry(vw.clone()).or_default().push((ver.clone(), abs.clone(), rel.clone()));
        }
        for (vw, t_list) in &t_by_view {
            let b_list = b_by_view.get(vw).cloned().unwrap_or_default();
            if t_list.len() == 1 && b_list.len() == 1 {
                // Direct 1-to-1 pair on this view (even if filenames differ!)
                let (t_ver, t_abs, t_rel) = &t_list[0];
                let (b_ver, b_abs, b_rel) = &b_list[0];
                let key = FileKey::new(vw.clone(), t_rel.clone());
                target_members.insert(key.clone(), TargetMember {
                    version: t_ver.clone(),
                    path: t_abs.clone(),
                    rel_path: Some(t_rel.clone()),
                    link_path: None,
                });
                baseline_members.insert(key, TargetMember {
                    version: b_ver.clone(),
                    path: b_abs.clone(),
                    rel_path: Some(b_rel.clone()),
                    link_path: None,
                });
            } else {
                for (t_ver, t_abs, t_rel) in t_list {
                    let fk = if target_members.contains_key(&FileKey::new(vw.clone(), t_rel.clone())) {
                        FileKey::new(vw.clone(), format!("{t_ver}/{t_rel}"))
                    } else {
                        FileKey::new(vw.clone(), t_rel.clone())
                    };
                    target_members.insert(fk, TargetMember {
                        version: t_ver.clone(),
                        path: t_abs.clone(),
                        rel_path: Some(t_rel.clone()),
                        link_path: None,
                    });
                }
                for (b_ver, b_abs, b_rel) in &b_list {
                    let fk = if baseline_members.contains_key(&FileKey::new(vw.clone(), b_rel.clone())) {
                        FileKey::new(vw.clone(), format!("{b_ver}/{b_rel}"))
                    } else {
                        FileKey::new(vw.clone(), b_rel.clone())
                    };
                    baseline_members.insert(fk, TargetMember {
                        version: b_ver.clone(),
                        path: b_abs.clone(),
                        rel_path: Some(b_rel.clone()),
                        link_path: None,
                    });
                }
            }
        }
        baseline_label = Some("custom_baseline_group".to_string());
    } else if let Some(bd) = baseline_doc {
        for (vw, ver, abs, rel) in &resolved_targets {
            selected_manifest.push(json!({"role": "target", "view": vw, "version": ver, "path": rel}));
            let fk = if target_members.contains_key(&FileKey::new(vw.clone(), rel.clone())) {
                FileKey::new(vw.clone(), format!("{ver}/{rel}"))
            } else {
                FileKey::new(vw.clone(), rel.clone())
            };
            target_members.insert(fk, TargetMember {
                version: ver.clone(),
                path: abs.clone(),
                rel_path: Some(rel.clone()),
                link_path: None,
            });
        }
        baseline_members = build_member_map(bd, &deliveries)?;
    } else {
        // Smart single-pool auto-pairing:
        // If user selects >=2 files of the SAME view (e.g., 2 LEFs, 2 LIBs, 2 Verilogs, 2 CDLs),
        // automatically pair older vs newer so LEF↔LEF, LIB↔LIB, Verilog↔Verilog diffs run automatically!
        let mut by_view: BTreeMap<String, Vec<(String, PathBuf, String)>> = BTreeMap::new();
        for (vw, ver, abs, rel) in &resolved_targets {
            selected_manifest.push(json!({"role": "selected", "view": vw, "version": ver, "path": rel}));
            by_view.entry(vw.clone()).or_default().push((ver.clone(), abs.clone(), rel.clone()));
        }
        let mut auto_paired_any = false;
        for (vw, mut items) in by_view {
            let is_diffable = matches!(vw.as_str(), "LEF" | "LIBERTY" | "VERILOG" | "CDL" | "SPICE");
            if is_diffable && items.len() == 2 {
                // Sort chronologically by version name so earlier = baseline, newer = target
                items.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.2.cmp(&b.2)));
                let (b_ver, b_abs, b_rel) = items.remove(0);
                let (t_ver, t_abs, t_rel) = items.remove(0);
                let key = FileKey::new(vw.clone(), t_rel.clone());
                baseline_members.insert(key.clone(), TargetMember {
                    version: b_ver,
                    path: b_abs,
                    rel_path: Some(b_rel),
                    link_path: None,
                });
                target_members.insert(key, TargetMember {
                    version: t_ver,
                    path: t_abs,
                    rel_path: Some(t_rel),
                    link_path: None,
                });
                auto_paired_any = true;
            } else if is_diffable && items.len() > 2 {
                // Group by identical relative path across multiple deliveries: earliest -> baseline, latest -> target
                let mut by_rel: BTreeMap<String, Vec<(String, PathBuf)>> = BTreeMap::new();
                for (ver, abs, rel) in items {
                    by_rel.entry(rel).or_default().push((ver, abs));
                }
                for (rel, mut vers) in by_rel {
                    vers.sort_by(|a, b| a.0.cmp(&b.0));
                    if vers.len() >= 2 {
                        let (b_ver, b_abs) = vers.remove(0);
                        let (t_ver, t_abs) = vers.pop().unwrap();
                        let key = FileKey::new(vw.clone(), rel.clone());
                        baseline_members.insert(key.clone(), TargetMember {
                            version: b_ver,
                            path: b_abs,
                            rel_path: Some(rel.clone()),
                            link_path: None,
                        });
                        target_members.insert(key, TargetMember {
                            version: t_ver,
                            path: t_abs,
                            rel_path: Some(rel),
                            link_path: None,
                        });
                        auto_paired_any = true;
                    } else if let Some((t_ver, t_abs)) = vers.pop() {
                        target_members.insert(FileKey::new(vw.clone(), rel.clone()), TargetMember {
                            version: t_ver,
                            path: t_abs,
                            rel_path: Some(rel),
                            link_path: None,
                        });
                    }
                }
            } else {
                for (ver, abs, rel) in items {
                    target_members.insert(FileKey::new(vw.clone(), rel.clone()), TargetMember {
                        version: ver,
                        path: abs,
                        rel_path: Some(rel),
                        link_path: None,
                    });
                }
            }
        }
        if auto_paired_any {
            baseline_label = Some("auto_pairwise".to_string());
        }
    }
    let baseline_rev = baseline_label;

    let mut file_rows: Vec<Value> = Vec::new();
    let mut plan_items: Vec<(String, PathBuf, FileKey, TargetMember)> = Vec::new();
    let mut plan_seen: HashMap<(String, PathBuf), usize> = HashMap::new();
    let mut target_plan_links: Vec<(FileKey, String, usize)> = Vec::new();

    for (key, member) in &target_members {
        if !supported.contains(key.view.as_str()) {
            file_rows.push(json!({
                "view": key.view,
                "path": key.path,
                "version": member.version,
                "parse_status": "NOT_CHECKED",
            }));
        } else {
            let dk = (key.view.clone(), member.path.clone());
            let idx = *plan_seen.entry(dk).or_insert_with(|| {
                let i = plan_items.len();
                plan_items.push((key.view.clone(), member.path.clone(), key.clone(), member.clone()));
                i
            });
            target_plan_links.push((key.clone(), member.version.clone(), idx));
        }
    }

    let mut baseline_plan_links: Vec<((String, PathBuf), usize)> = Vec::new();
    for (key, member) in &baseline_members {
        if !supported.contains(key.view.as_str()) {
            continue;
        }
        let dk = (key.view.clone(), member.path.clone());
        let idx = *plan_seen.entry(dk.clone()).or_insert_with(|| {
            let i = plan_items.len();
            plan_items.push((key.view.clone(), member.path.clone(), key.clone(), member.clone()));
            i
        });
        baseline_plan_links.push((dk, idx));
    }

    // Parallel FactResolver read-only pass (ZERO writes to `facts/` pool for strict dry-run hygiene,
    // while still getting instant hits from process LRU and existing validated disk pool!)
    let resolve_stats = FactResolveStats::default();
    let profile = ParseProfile::InterfaceNoLut;
    let (resolved_slots, workers) = run_parallel_bounded(
        &plan_items,
        opts.max_workers,
        |(_, path, _, _)| path_mem_weight(path),
        |(_, _, key, member)| {
            resolve_member_fact(
                Some(&folder),
                key,
                member,
                opts.allow_pg,
                profile,
                false,
                &resolve_stats,
            )
            .map_err(|e| e.to_string())
        },
    );

    let mut facts_map: BTreeMap<FileKey, LoadedFact> = BTreeMap::new();
    let mut facts_evidence = Map::new();
    for (key, ver, idx) in &target_plan_links {
        match &resolved_slots[*idx] {
            Ok(entry) => {
                let short_hash: String = entry.raw_sha256.chars().take(16).collect();
                let facts_id = format!("dryrun_{}_{short_hash}", key.view);
                file_rows.push(json!({
                    "view": key.view,
                    "path": key.path,
                    "version": ver,
                    "parse_status": entry.parse_status,
                    "raw_sha256": entry.raw_sha256,
                    "facts_ref": facts_id,
                }));
                facts_evidence.insert(
                    facts_id.clone(),
                    json!({
                        "view": key.view,
                        "path": key.path,
                        "version": ver,
                        "raw_sha256": entry.raw_sha256,
                        "parse_status": entry.parse_status,
                    }),
                );
                facts_map.insert(
                    key.clone(),
                    LoadedFact {
                        facts_id,
                        fact: entry.slim_fact.clone(),
                    },
                );
            }
            Err(err_msg) => {
                file_rows.push(json!({
                    "view": key.view,
                    "path": key.path,
                    "version": ver,
                    "parse_status": "FAILED",
                    "error": err_msg,
                }));
            }
        }
    }

    let mut baseline_prefetched: HashMap<(String, PathBuf), std::result::Result<LoadedFact, String>> =
        HashMap::with_capacity(baseline_plan_links.len());
    for (dk, idx) in baseline_plan_links {
        match &resolved_slots[idx] {
            Ok(entry) => {
                let short_hash: String = entry.raw_sha256.chars().take(16).collect();
                let facts_id = format!("dryrun_base_{}_{short_hash}", dk.0);
                baseline_prefetched.insert(
                    dk,
                    Ok(LoadedFact {
                        facts_id,
                        fact: entry.slim_fact.clone(),
                    }),
                );
            }
            Err(err_msg) => {
                baseline_prefetched.insert(dk, Err(err_msg.clone()));
            }
        }
    }

    let baseline_fallback_cache: Mutex<HashMap<(String, PathBuf), LoadedFact>> =
        Mutex::new(HashMap::new());
    let baseline_loader = |view: &str,
                           rel_path: &str,
                           member: &TargetMember|
     -> qor_checks::Result<LoadedFact> {
        let dk = (view.to_string(), member.path.clone());
        if let Some(prefetched) = baseline_prefetched.get(&dk) {
            return prefetched
                .clone()
                .map_err(qor_checks::ChecksError::Invalid);
        }
        if let Some(hit) = baseline_fallback_cache.lock().unwrap().get(&dk) {
            return Ok(hit.clone());
        }
        let key = FileKey::new(view, rel_path);
        let entry = resolve_member_fact(
            Some(&folder),
            &key,
            member,
            opts.allow_pg,
            profile,
            false,
            &resolve_stats,
        )
        .map_err(|e| qor_checks::ChecksError::Invalid(e.to_string()))?;
        let short_hash: String = entry.raw_sha256.chars().take(16).collect();
        let loaded = LoadedFact {
            facts_id: format!("dryrun_base_{view}_{short_hash}"),
            fact: entry.slim_fact,
        };
        baseline_fallback_cache
            .lock()
            .unwrap()
            .insert(dk, loaded.clone());
        Ok(loaded)
    };

    let inferred_ids: Vec<String> = inferred["active_plugins"]
        .as_array()
        .map(|a| {
            a.iter()
                .filter_map(Value::as_str)
                .map(ToString::to_string)
                .collect()
        })
        .unwrap_or_default();
    let selected_plugins = if !opts.plugins.is_empty() {
        opts.plugins.clone()
    } else if !inferred_ids.is_empty() {
        inferred_ids
    } else {
        policy.check_plugins.clone()
    };

    let ctx = CheckContext {
        target: &target_members,
        baseline: &baseline_members,
        facts: &facts_map,
        plugin_params: &policy.check_plugin_params,
        pvt_rc_custom_rules: policy.pvt_rc_custom_rules.as_ref(),
        view_pairing_rules: &view_pairing_rules,
        explicit_plugins: true,
        sampled_out_libs: 0,
        is_incremental: false,
        changed_views: Vec::new(),
        obtain_baseline: if baseline_members.is_empty() {
            None
        } else {
            Some(&baseline_loader)
        },
    };

    let plugin_out = run_selected_plugins(&selected_plugins, &opts.external_plugins, &ctx)?;
    ensure_nonempty_results(&plugin_out.checks)?;
    let report_files = v1_file_rows(&file_rows, &target_members)?;
    let summary = v1_summary(&plugin_out.checks, &report_files, &plugin_out.comparisons);
    let run_at = utc_text(None);

    let report = json!({
        "schema_version": "dry_run_check_result.path.v1",
        "run_id": uuid::Uuid::new_v4().simple().to_string(),
        "dry_run": true,
        "vendor": opts.vendor,
        "library": opts.library,
        "business_ip": ip,
        "revision": "dry_run",
        "baseline": baseline_rev,
        "run_at": run_at,
        "state": "SUCCEEDED",
        "selected_files": selected_manifest,
        "inferred_rules": inferred,
        "files": report_files,
        "checks": plugin_out.checks,
        "comparisons": plugin_out.comparisons,
        "partial_comparisons": plugin_out.partial_comparisons,
        "changes": plugin_out.changes,
        "facts_evidence": Value::Object(facts_evidence),
        "summary": summary,
        "note": "独立试检；不更新正式有效版、检查指针或采纳状态",
        "tooling": {
            "plugins": selected_plugins,
            "plugin_versions": plugin_versions(&selected_plugins),
            "view_pairing_digest": view_pairing_digest,
        },
    });
    let mut report = report;
    if report["files"].as_array().into_iter().flatten().any(|row| {
        row["status"] == "FAILED"
            || row["note"]
                .as_str()
                .map(|n| n.contains("轻量部分解析") || n.contains("解析覆盖不完整"))
                .unwrap_or(false)
    }) {
        report["state"] = json!("PARTIAL");
    }
    validate_schema(&report, "dry_run_check_result_path")?;

    // Always overwrite the fixed dry-run report file; NEVER touch `latest_check.json` or `effective/`.
    let log_dir = storage_dir(&folder, "log")?;
    let target_path = log_dir.join(DRY_RUN_REPORT_JSON);
    write_json_atomic(&target_path, &report, false)?;

    let cli_summary = cli_summary_view(&report["summary"], &plugin_out.checks);
    Ok(json!({
        "dry_run": true,
        "report_path": format!("log/{DRY_RUN_REPORT_JSON}"),
        "report_file": DRY_RUN_REPORT_JSON,
        "selected_count": report["selected_files"].as_array().map(Vec::len).unwrap_or(target_members.len()),
        "parsed_files": facts_map.len(),
        "baseline": baseline_rev,
        "inferred_rules": report["inferred_rules"],
        "verdict": cli_summary["verdict"],
        "summary": cli_summary,
        "workers_used": workers,
        "cache_stats": resolve_stats.to_json(),
        "report": report,
    }))
}

#[cfg(test)]
mod contract_tests {
    use super::*;
    use crate::minimal_effective::auto_evolve_effective;
    use std::fs;

    #[test]
    fn incremental_context_requires_inheritance_and_change() {
        let member = |version: &str| TargetMember {
            version: version.into(), path: PathBuf::from("/synthetic/not-read"),
            rel_path: None, link_path: None,
        };
        let old = BTreeMap::from([
            (FileKey::new("LEF", "cell.lef"), member("D1")),
            (FileKey::new("LIBERTY", "cell.lib"), member("D1")),
        ]);
        let patch = BTreeMap::from([
            (FileKey::new("LEF", "cell.lef"), member("D1")),
            (FileKey::new("LIBERTY", "cell.lib"), member("D2")),
        ]);
        let full = BTreeMap::from([
            (FileKey::new("LEF", "cell.lef"), member("D3")),
            (FileKey::new("LIBERTY", "cell.lib"), member("D3")),
        ]);
        assert_eq!(effective_delta_context(&patch, &old), (true, vec!["LIBERTY".into()]));
        assert_eq!(effective_delta_context(&full, &patch), (false, vec!["LEF".into(), "LIBERTY".into()]));
    }

    #[test]
    fn effective_writer_publishes_schema_valid_v1_without_touching_raw_files() {
        let temp = tempfile::tempdir().unwrap();
        let folder = temp.path().join("libraries/V/L");
        fs::create_dir_all(folder.join("delivery")).unwrap();
        let delivery = json!({
            "vendor": "V", "library": "L", "version": "20260101_full",
            "version_date": "2026-01-01", "directory_mtime": "2026-01-01T00:00:00Z",
            "root": "/synthetic/raw/not-read", "views": {"DB": ["memory.db"]}
        });
        fs::write(folder.join("delivery/delivery_20260101_full.json"), delivery.to_string()).unwrap();
        auto_evolve_effective(temp.path(), "V", "L", None).unwrap();
        let result = run_effective_check(&CheckRunOptions {
            work: temp.path().to_path_buf(), vendor: "V".into(), library: "L".into(),
            revision: None, baseline: None, business_ip: None,
            plugins: vec!["LIB_DB_PAIRING".into()], external_plugins: Vec::new(),
            max_workers: 1, allow_pg: false,
        }).unwrap();
        assert!(result["report"]["run_id"].as_str().is_some());
        assert_eq!(result["report"]["summary"]["failed_files"], 0);
        assert_eq!(result["report"]["files"][0]["status"], "NOT_CHECKED");
        validate_schema(&result["report"], "check_result_path").unwrap();
        let mut invalid = result["report"].clone();
        invalid.as_object_mut().unwrap().remove("run_id");
        assert!(validate_schema(&invalid, "check_result_path").is_err());
        let mut invalid = result["report"].clone();
        invalid["summary"]["pass"] = json!(1);
        assert!(validate_schema(&invalid, "check_result_path").is_err());
        assert!(!Path::new("/synthetic/raw/not-read").exists());
    }

    #[test]
    fn historical_check_does_not_replace_latest_check_pointer() {
        let temp = tempfile::tempdir().unwrap();
        let folder = temp.path().join("libraries/V/L");
        fs::create_dir_all(folder.join("delivery")).unwrap();
        for (version, date, file) in [
            ("20260101_full", "2026-01-01", "old.db"),
            ("20260102_full", "2026-01-02", "new.db"),
        ] {
            fs::write(folder.join(format!("delivery/delivery_{version}.json")), json!({
                "vendor":"V", "library":"L", "version":version, "version_date":date,
                "directory_mtime":format!("{date}T00:00:00Z"),
                "root":"/synthetic/raw/not-read", "views":{"DB":[file]}
            }).to_string()).unwrap();
        }
        auto_evolve_effective(temp.path(), "V", "L", None).unwrap();
        let history = load_effective_history(&folder, "L", None).unwrap();
        assert_eq!(history.len(), 2);
        let mut opts = CheckRunOptions {
            work: temp.path().to_path_buf(), vendor: "V".into(), library: "L".into(),
            revision: None, baseline: None, business_ip: None,
            plugins: vec!["LIB_DB_PAIRING".into()], external_plugins: Vec::new(),
            max_workers: 1, allow_pg: false,
        };
        let newest = run_effective_check(&opts).unwrap();
        let before = fs::read_link(folder.join("latest_check.json")).unwrap();
        opts.revision = Some(history[0].2["revision"].as_str().unwrap().to_string());
        let old = run_effective_check(&opts).unwrap();
        assert_ne!(newest["report_path"], old["report_path"]);
        assert_eq!(fs::read_link(folder.join("latest_check.json")).unwrap(), before);
        opts.revision = None;
        opts.baseline = Some("__prev_file__".into());
        let prev_mode = run_effective_check(&opts).unwrap();
        assert_eq!(prev_mode["report"]["baseline"], history[0].2["revision"]);
        opts.baseline = Some("__none__".into());
        let none_mode = run_effective_check(&opts).unwrap();
        assert_eq!(none_mode["report"]["baseline"], Value::Null);
        opts.baseline = Some("rev_999999".into());
        assert!(run_effective_check(&opts).is_err());
    }

    #[test]
    fn dry_run_writer_uses_isolated_schema_and_does_not_create_formal_pointer() {
        let temp = tempfile::tempdir().unwrap();
        let folder = temp.path().join("libraries/V/L");
        fs::create_dir_all(&folder).unwrap();
        let raw_lib = temp.path().join("sample.lib");
        let raw_db = temp.path().join("sample.db");
        fs::write(&raw_lib, "synthetic library content").unwrap();
        fs::write(&raw_db, "synthetic binary content").unwrap();
        let opts = DryRunCheckOptions {
            work: temp.path().to_path_buf(), vendor: "V".into(), library: "L".into(),
            files: vec![
                DryRunFileChoice { view: "LIBERTY".into(), version: "adhoc".into(), path: raw_lib.to_string_lossy().to_string() },
                DryRunFileChoice { view: "DB".into(), version: "adhoc".into(), path: raw_db.to_string_lossy().to_string() },
            ],
            baseline_files: Vec::new(), baseline: None, business_ip: None,
            plugins: vec!["LIB_DB_PAIRING".into()], external_plugins: Vec::new(),
            max_workers: 1, allow_pg: false,
        };
        let result = run_dry_run_check(&opts).unwrap();
        validate_schema(&result["report"], "dry_run_check_result_path").unwrap();
        assert!(validate_schema(&result["report"], "check_result_path").is_err());
        assert_eq!(result["report"]["files"].as_array().unwrap().len(), 2);
        assert!(!folder.join("latest_check.json").exists());
        assert!(!folder.join("effective").exists());
        assert!(!folder.join("facts").exists());
        let before = fs::read(folder.join("log").join(DRY_RUN_REPORT_JSON)).unwrap();
        fs::create_dir_all(folder.join("delivery")).unwrap();
        fs::write(folder.join("delivery/delivery_bad.json"), "not-json").unwrap();
        assert!(run_dry_run_check(&opts).is_err());
        assert_eq!(fs::read(folder.join("log").join(DRY_RUN_REPORT_JSON)).unwrap(), before);
    }

    #[test]
    fn parsed_lef_change_keeps_comparison_and_schema_valid() {
        let temp = tempfile::tempdir().unwrap();
        let folder = temp.path().join("libraries/V/L");
        fs::create_dir_all(folder.join("delivery")).unwrap();
        for (version, date, width) in [
            ("20260101_full", "2026-01-01", "1.0"),
            ("20260102_full", "2026-01-02", "1.2"),
        ] {
            let raw = temp.path().join(version);
            fs::create_dir_all(&raw).unwrap();
            fs::write(raw.join("cell.lef"), format!(
                "VERSION 5.8 ;\nMACRO BUF_X1\n  SIZE {width} BY 2.0 ;\n  PIN A\n    DIRECTION INPUT ;\n  END A\nEND BUF_X1\n"
            )).unwrap();
            fs::write(folder.join(format!("delivery/delivery_{version}.json")), json!({
                "vendor":"V", "library":"L", "version":version, "version_date":date,
                "directory_mtime":format!("{date}T00:00:00Z"),
                "root":raw.to_string_lossy(), "views":{"LEF":["cell.lef"]}
            }).to_string()).unwrap();
        }
        auto_evolve_effective(temp.path(), "V", "L", None).unwrap();
        let result = run_effective_check(&CheckRunOptions {
            work: temp.path().to_path_buf(), vendor: "V".into(), library: "L".into(),
            revision: None, baseline: None, business_ip: None,
            plugins: vec!["LEF_MACRO_DIFF".into()], external_plugins: Vec::new(),
            max_workers: 1, allow_pg: false,
        }).unwrap();
        validate_schema(&result["report"], "check_result_path").unwrap();
        assert_eq!(result["report"]["files"][0]["status"], "PARSED");
        assert!(!result["report"]["changes"].as_array().unwrap().is_empty());
    }
}
