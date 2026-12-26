//! Unified multi-core parallel QoR CheckRunner (Stage 2).
//!
//! Architectural upgrades over Python `minimal_checks.py` / `formal_checks.py`:
//! - Structured multi-core parallel parsing via `std::thread::scope` (zero GIL, zero extra crates)
//! - Immediate disk-staging of full facts into `facts/fact_ca_<VIEW>_<hash16>.json.gz`
//! - Compact `InterfaceSummary` kept in RAM so 60+ corner Liberty libraries never OOM
//! - Atomic commit of pool blobs + immutable CheckResult JSON + `latest_check.json` under `lock_dir`.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use chrono::Utc;
use qor_checks::{
    CheckContext, ExternalPluginSpec, FileKey, LoadedFact, TargetMember, plugin_versions,
    run_selected_plugins, summarize_checks,
};
use qor_facts::{parse_file_payload, parser_signature, supported_views};
use qor_sources::layout::{library_folder, storage_dir};
use qor_sources::timestamps::utc_text;
use qor_versions::{lock_dir, update_pointer, write_json_atomic};
use serde_json::{Map, Value, json};

use crate::error::{AppError, Result};
use crate::facts_pool::{
    commit_staged_pool_blob, pool_rel_path, project_interface_summary, read_pool, stage_pool_blob,
};
use crate::minimal_effective::{
    flatten_effective_views, load_deliveries, load_effective_history, norm_business_ip,
};
use crate::path_config::load_library_check_policy;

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

struct ParsedPoolEntry {
    key: FileKey,
    pool_rel: String,
    final_path: PathBuf,
    staged_path: Option<PathBuf>,
    slim_fact: Arc<Value>,
    raw_sha256: String,
    parse_status: String,
}

fn parse_one_to_pool(
    folder: &Path,
    key: &FileKey,
    member: &TargetMember,
    allow_pg: bool,
) -> Result<ParsedPoolEntry> {
    let parsed = parse_file_payload(&member.path, &key.view, allow_pg)?;
    let sig = parser_signature(&key.view, allow_pg)?;
    let pool_rel = pool_rel_path(&key.view, &parsed.raw_sha256, &sig);
    let final_path = folder.join(&pool_rel);

    let staged_path = if final_path.is_file() {
        None
    } else {
        stage_pool_blob(&final_path, &parsed.facts)?
    };
    let parse_status = parsed
        .facts
        .get("parse_status")
        .and_then(Value::as_str)
        .unwrap_or("COMPLETE")
        .to_string();
    let slim_fact = Arc::new(project_interface_summary(&parsed.facts));

    Ok(ParsedPoolEntry {
        key: key.clone(),
        pool_rel,
        final_path,
        staged_path,
        slim_fact,
        raw_sha256: parsed.raw_sha256,
        parse_status,
    })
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

    let baseline_doc: Option<&Value> = if let Some(base_rev) = &opts.baseline {
        history
            .iter()
            .find(|(_, _, doc)| doc["revision"].as_str() == Some(base_rev.as_str()))
            .map(|(_, _, d)| d)
    } else if target_idx > 0 {
        Some(&history[target_idx - 1].2)
    } else {
        None
    };
    let baseline_rev = baseline_doc.map(|d| d["revision"].as_str().unwrap().to_string());

    let policy = load_library_check_policy(&opts.work, &opts.vendor, &opts.library)?;
    let skip_views: HashSet<String> = policy.skip_parse_views.iter().cloned().collect();
    let supported: HashSet<&str> = supported_views().iter().copied().collect();

    let target_members = build_member_map(target_doc, &deliveries)?;
    let baseline_members = match baseline_doc {
        Some(bd) => build_member_map(bd, &deliveries)?,
        None => BTreeMap::new(),
    };

    // Partition target members into parseable vs skipped/unsupported
    let mut to_parse: Vec<(FileKey, TargetMember)> = Vec::new();
    let mut file_rows: Vec<Value> = Vec::new();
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
            to_parse.push((k.clone(), m.clone()));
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

    // Parallel multi-core parsing via std::thread::scope (zero GIL, bounded workers)
    let workers = opts
        .max_workers
        .max(1)
        .min(
            std::thread::available_parallelism()
                .map(|n| n.get())
                .unwrap_or(4),
        )
        .min(to_parse.len().max(1));

    let next_idx = Mutex::new(0usize);
    let parsed_ok: Mutex<Vec<ParsedPoolEntry>> = Mutex::new(Vec::new());
    let parsed_err: Mutex<Vec<(FileKey, String, String)>> = Mutex::new(Vec::new());

    std::thread::scope(|s| {
        for _ in 0..workers {
            s.spawn(|| loop {
                let idx = {
                    let mut guard = next_idx.lock().unwrap();
                    let cur = *guard;
                    if cur >= to_parse.len() {
                        break;
                    }
                    *guard += 1;
                    cur
                };
                let (ref key, ref member) = to_parse[idx];
                match parse_one_to_pool(&folder, key, member, opts.allow_pg) {
                    Ok(entry) => parsed_ok.lock().unwrap().push(entry),
                    Err(e) => parsed_err.lock().unwrap().push((
                        key.clone(),
                        member.version.clone(),
                        e.to_string(),
                    )),
                }
            });
        }
    });

    let mut staged_commits: Vec<(Option<PathBuf>, PathBuf)> = Vec::new();
    let mut facts_map: BTreeMap<FileKey, LoadedFact> = BTreeMap::new();
    let mut facts_evidence = Map::new();

    for entry in parsed_ok.into_inner().unwrap() {
        let facts_id = Path::new(&entry.pool_rel)
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or(&entry.pool_rel)
            .to_string();
        file_rows.push(json!({
            "view": entry.key.view,
            "path": entry.key.path,
            "version": target_members[&entry.key].version,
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
            entry.key,
            LoadedFact {
                facts_id,
                fact: entry.slim_fact,
            },
        );
        staged_commits.push((entry.staged_path, entry.final_path));
    }

    for (key, ver, err_msg) in parsed_err.into_inner().unwrap() {
        file_rows.push(json!({
            "view": key.view,
            "path": key.path,
            "version": ver,
            "parse_status": "FAILED",
            "error": err_msg,
        }));
    }

    // Lazy baseline fact loader (also stages into facts/ pool and caches compact summaries)
    let baseline_cache: Mutex<HashMap<(String, String), LoadedFact>> = Mutex::new(HashMap::new());
    let baseline_staged: Mutex<Vec<(Option<PathBuf>, PathBuf)>> = Mutex::new(Vec::new());
    let baseline_loader = |view: &str,
                           rel_path: &str,
                           member: &TargetMember|
     -> qor_checks::Result<LoadedFact> {
        let ck = (view.to_string(), format!("{}:{rel_path}", member.version));
        if let Some(hit) = baseline_cache.lock().unwrap().get(&ck) {
            return Ok(hit.clone());
        }
        let key = FileKey::new(view, rel_path);
        let entry = parse_one_to_pool(&folder, &key, member, opts.allow_pg)
            .map_err(|e| qor_checks::ChecksError::Invalid(e.to_string()))?;
        let facts_id = Path::new(&entry.pool_rel)
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or(&entry.pool_rel)
            .to_string();
        let loaded = LoadedFact {
            facts_id,
            fact: entry.slim_fact,
        };
        baseline_staged
            .lock()
            .unwrap()
            .push((entry.staged_path, entry.final_path));
        baseline_cache.lock().unwrap().insert(ck, loaded.clone());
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
        view_pairing_rules: &[],
        explicit_plugins: !opts.plugins.is_empty(),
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
    staged_commits.extend(baseline_staged.into_inner().unwrap());

    let summary = summarize_checks(&plugin_out.checks);
    let run_at = utc_text(None);
    let yyyymmdd = Utc::now().format("%Y%m%d").to_string();

    let report = json!({
        "schema_version": "check_result.path.v1",
        "vendor": opts.vendor,
        "library": opts.library,
        "business_ip": ip,
        "revision": target_rev,
        "baseline": baseline_rev,
        "run_at": run_at,
        "state": "SUCCEEDED",
        "files": file_rows,
        "checks": plugin_out.checks,
        "comparisons": plugin_out.comparisons,
        "partial_comparisons": plugin_out.partial_comparisons,
        "changes": plugin_out.changes,
        "facts_evidence": Value::Object(facts_evidence),
        "summary": summary,
        "tooling": {
            "engine": "ai_lib_qor_rs",
            "plugins": plugin_versions(&selected_plugins),
            "workers": workers,
        },
    });

    // Atomic commit under per-library lock: publish all staged pool blobs FIRST, then CheckResult + pointer
    let report_rel = {
        let _lock = lock_dir(&folder)?;
        for (staged, final_p) in &staged_commits {
            commit_staged_pool_blob(staged.as_deref(), final_p)?;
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
        update_pointer(&folder, &ptr_name, &rel)?;
        rel
    };

    // Quick verification helper exported for tests: ensure pool read works
    let _ = read_pool;

    Ok(json!({
        "report_path": report_rel,
        "revision": target_rev,
        "baseline": baseline_rev,
        "summary": report["summary"],
        "workers_used": workers,
        "parsed_files": facts_map.len(),
        "report": report,
    }))
}

#[derive(Clone, Debug, serde::Serialize, serde::Deserialize)]
pub struct DryRunFileChoice {
    #[serde(default)]
    pub view: String,
    #[serde(default)]
    pub version: String,
    pub path: String,
}

#[derive(Clone, Debug)]
pub struct DryRunCheckOptions {
    pub work: PathBuf,
    pub vendor: String,
    pub library: String,
    pub files: Vec<DryRunFileChoice>,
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

/// Run a non-mutating Dry-Run QoR check over an arbitrary user-selected set of files using
/// the exact same `qor-facts` parsers and `qor-checks` plugins.
///
/// Always overwrites the fixed report path `<lib>/log/dry_run_check.json` and NEVER modifies
/// `effective/`, `delivery/`, `facts/`, `latest_check.json`, or `acceptance/`.
pub fn run_dry_run_check(opts: &DryRunCheckOptions) -> Result<Value> {
    if opts.files.is_empty() {
        return Err(AppError::Invalid("Dry-Run 检查至少需要选择 1 个文件".into()));
    }
    let ip = norm_business_ip(opts.business_ip.as_deref())?;
    let folder = library_folder(&opts.work, &opts.vendor, &opts.library)?;
    let deliveries = load_deliveries(&folder, &opts.vendor, &opts.library).unwrap_or_default();
    let history = load_effective_history(&folder, &opts.library, ip.as_deref()).unwrap_or_default();

    let baseline_doc: Option<&Value> = opts.baseline.as_deref().and_then(|base_rev| {
        if base_rev.is_empty() || base_rev == "__none__" {
            None
        } else {
            history
                .iter()
                .find(|(_, _, doc)| doc["revision"].as_str() == Some(base_rev))
                .map(|(_, _, d)| d)
        }
    });
    let baseline_rev = baseline_doc.map(|d| d["revision"].as_str().unwrap_or("").to_string());

    let policy = load_library_check_policy(&opts.work, &opts.vendor, &opts.library)?;
    let supported: HashSet<&str> = supported_views().iter().copied().collect();

    // Resolve each user-selected file into TargetMember
    let mut target_members: BTreeMap<FileKey, TargetMember> = BTreeMap::new();
    let mut selected_manifest: Vec<Value> = Vec::new();
    for choice in &opts.files {
        let rel_clean = choice.path.trim().replace('\\', "/");
        if rel_clean.is_empty() {
            continue;
        }
        let view = if choice.view.trim().is_empty() {
            infer_view_from_filename(&rel_clean)
        } else {
            choice.view.trim().to_ascii_uppercase()
        };
        let ver = choice.version.trim().to_string();

        let (resolved_ver, abs_path, key_rel) = if !ver.is_empty() && ver != "adhoc" {
            let delivery = deliveries
                .get(&ver)
                .ok_or_else(|| AppError::Invalid(format!("未找到交付版本: {ver}")))?;
            if rel_clean.starts_with('/') || rel_clean.split('/').any(|s| s == "..") {
                return Err(AppError::Invalid(format!("非法文件路径: {rel_clean}")));
            }
            let root = delivery["root"].as_str().unwrap_or("");
            let abs = PathBuf::from(root).join(&rel_clean);
            (ver.clone(), abs, rel_clean.clone())
        } else {
            let p = PathBuf::from(&rel_clean);
            if !p.is_file() {
                return Err(AppError::Invalid(format!("文件不存在: {rel_clean}")));
            }
            let rel_name = p
                .file_name()
                .map(|n| n.to_string_lossy().to_string())
                .unwrap_or_else(|| rel_clean.clone());
            ("adhoc".to_string(), p, rel_name)
        };

        // If same (view, rel_path) selected across multiple deliveries, disambiguate key cleanly
        let fk = if target_members.contains_key(&FileKey::new(view.clone(), key_rel.clone())) {
            FileKey::new(view.clone(), format!("{resolved_ver}/{key_rel}"))
        } else {
            FileKey::new(view.clone(), key_rel.clone())
        };
        selected_manifest.push(json!({
            "view": view,
            "version": resolved_ver,
            "path": key_rel,
        }));
        target_members.insert(
            fk,
            TargetMember {
                version: resolved_ver,
                path: abs_path,
                rel_path: Some(key_rel),
                link_path: None,
            },
        );
    }

    if target_members.is_empty() {
        return Err(AppError::Invalid("没有有效的待检文件".into()));
    }

    let baseline_members = match baseline_doc {
        Some(bd) => build_member_map(bd, &deliveries)?,
        None => BTreeMap::new(),
    };

    let mut parse_queue: Vec<(FileKey, TargetMember)> = Vec::new();
    let mut file_rows: Vec<Value> = Vec::new();
    for (key, member) in &target_members {
        if !supported.contains(key.view.as_str()) {
            file_rows.push(json!({
                "view": key.view,
                "path": key.path,
                "version": member.version,
                "parse_status": "NOT_CHECKED",
            }));
        } else {
            parse_queue.push((key.clone(), member.clone()));
        }
    }

    // Parallel in-memory parsing (ZERO writes to `facts/` pool for strict dry-run hygiene)
    let workers = opts.max_workers.max(1).min(parse_queue.len().max(1));
    let queue_idx = std::sync::atomic::AtomicUsize::new(0);
    let parsed_ok: Mutex<Vec<(FileKey, String, String, String, Arc<Value>)>> =
        Mutex::new(Vec::new());
    let parsed_err: Mutex<Vec<(FileKey, String, String)>> = Mutex::new(Vec::new());

    std::thread::scope(|s| {
        for _ in 0..workers {
            s.spawn(|| loop {
                let idx = queue_idx.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                if idx >= parse_queue.len() {
                    break;
                }
                let (key, member) = &parse_queue[idx];
                match parse_file_payload(&member.path, &key.view, opts.allow_pg) {
                    Ok(parsed) => {
                        let status = parsed
                            .facts
                            .get("parse_status")
                            .and_then(Value::as_str)
                            .unwrap_or("COMPLETE")
                            .to_string();
                        let slim = Arc::new(project_interface_summary(&parsed.facts));
                        parsed_ok.lock().unwrap().push((
                            key.clone(),
                            member.version.clone(),
                            parsed.raw_sha256,
                            status,
                            slim,
                        ));
                    }
                    Err(e) => {
                        parsed_err.lock().unwrap().push((
                            key.clone(),
                            member.version.clone(),
                            e.to_string(),
                        ));
                    }
                }
            });
        }
    });

    let mut facts_map: BTreeMap<FileKey, LoadedFact> = BTreeMap::new();
    let mut facts_evidence = Map::new();
    for (key, ver, raw_sha256, parse_status, slim_fact) in parsed_ok.into_inner().unwrap() {
        let short_hash: String = raw_sha256.chars().take(16).collect();
        let facts_id = format!("dryrun_{}_{short_hash}", key.view);
        file_rows.push(json!({
            "view": key.view,
            "path": key.path,
            "version": ver,
            "parse_status": parse_status,
            "raw_sha256": raw_sha256,
            "facts_ref": facts_id,
        }));
        facts_evidence.insert(
            facts_id.clone(),
            json!({
                "view": key.view,
                "path": key.path,
                "version": ver,
                "raw_sha256": raw_sha256,
                "parse_status": parse_status,
            }),
        );
        facts_map.insert(
            key,
            LoadedFact {
                facts_id,
                fact: slim_fact,
            },
        );
    }
    for (key, ver, err_msg) in parsed_err.into_inner().unwrap() {
        file_rows.push(json!({
            "view": key.view,
            "path": key.path,
            "version": ver,
            "parse_status": "FAILED",
            "error": err_msg,
        }));
    }

    let baseline_cache: Mutex<HashMap<(String, String), LoadedFact>> = Mutex::new(HashMap::new());
    let baseline_loader = |view: &str,
                           rel_path: &str,
                           member: &TargetMember|
     -> qor_checks::Result<LoadedFact> {
        let ck = (view.to_string(), format!("{}:{rel_path}", member.version));
        if let Some(hit) = baseline_cache.lock().unwrap().get(&ck) {
            return Ok(hit.clone());
        }
        let parsed = parse_file_payload(&member.path, view, opts.allow_pg)
            .map_err(|e| qor_checks::ChecksError::Invalid(e.to_string()))?;
        let short_hash: String = parsed.raw_sha256.chars().take(16).collect();
        let loaded = LoadedFact {
            facts_id: format!("dryrun_base_{view}_{short_hash}"),
            fact: Arc::new(project_interface_summary(&parsed.facts)),
        };
        baseline_cache.lock().unwrap().insert(ck, loaded.clone());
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
        view_pairing_rules: &[],
        explicit_plugins: !opts.plugins.is_empty(),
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
    let summary = summarize_checks(&plugin_out.checks);
    let run_at = utc_text(None);

    let report = json!({
        "schema_version": "check_result.path.v1",
        "dry_run": true,
        "vendor": opts.vendor,
        "library": opts.library,
        "business_ip": ip,
        "revision": "dry_run",
        "baseline": baseline_rev,
        "run_at": run_at,
        "state": "SUCCEEDED",
        "selected_files": selected_manifest,
        "files": file_rows,
        "checks": plugin_out.checks,
        "comparisons": plugin_out.comparisons,
        "partial_comparisons": plugin_out.partial_comparisons,
        "changes": plugin_out.changes,
        "facts_evidence": Value::Object(facts_evidence),
        "summary": summary,
        "tooling": {
            "engine": "ai_lib_qor_rs",
            "mode": "dry_run",
            "plugins": plugin_versions(&selected_plugins),
            "workers": workers,
        },
    });

    // Always overwrite the fixed dry-run report file; NEVER touch `latest_check.json` or `effective/`.
    let log_dir = storage_dir(&folder, "log")?;
    let target_path = log_dir.join(DRY_RUN_REPORT_JSON);
    write_json_atomic(&target_path, &report, false)?;

    Ok(json!({
        "dry_run": true,
        "report_path": format!("log/{DRY_RUN_REPORT_JSON}"),
        "report_file": DRY_RUN_REPORT_JSON,
        "selected_count": target_members.len(),
        "parsed_files": facts_map.len(),
        "baseline": baseline_rev,
        "summary": report["summary"],
        "workers_used": workers,
        "report": report,
    }))
}
