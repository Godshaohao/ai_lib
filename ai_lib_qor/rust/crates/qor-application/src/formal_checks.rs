//! Formal (NL) snapshot QoR check runner unified on top of `qor-facts` parallel parsing,
//! content-addressed `facts/` pool, and `qor-checks` plugins (eliminating 1,500+ LOC duplication).

use std::collections::{BTreeMap, BTreeSet, HashSet};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use chrono::Utc;
use qor_checks::{
    CheckContext, FileKey, LoadedFact, TargetMember, plugin_versions, run_selected_plugins,
};
use qor_facts::{parse_file_payload, parser_signature, supported_views};
use qor_sources::layout::{archive_files, library_folder, storage_dir};
use qor_sources::timestamps::utc_text;
use qor_versions::{is_symlink, lock_dir, read_json_readonly, update_pointer, validate_schema, write_json_atomic};
use serde_json::{Map, Value, json};

use crate::error::{AppError, Result};
use crate::check_report_contract::{cli_summary_view, ensure_nonempty_results, v1_file_rows, v1_summary};
use crate::facts_pool::{
    commit_staged_pool_blob, pool_rel_path, project_interface_summary, stage_pool_blob,
};
use crate::minimal_effective::load_deliveries;
use crate::path_config::{load_library_check_policy, load_view_pairing_rules};

#[derive(Clone, Debug)]
pub struct FormalCheckOptions {
    pub work: PathBuf,
    pub vendor: String,
    pub library: String,
    pub nl_version: String,
    pub snapshot_id: Option<String>,
    pub plugins: Vec<String>,
    pub max_workers: usize,
    pub allow_pg: bool,
}

fn resolve_formal_snapshot(
    folder: &Path,
    nl_version: &str,
    snapshot_id: Option<&str>,
) -> Result<(String, Value)> {
    if nl_version.is_empty() || !nl_version.chars().all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '-' | '.')) {
        return Err(AppError::Invalid("Formal 版本名包含非法路径字符".into()));
    }
    if let Some(sid) = snapshot_id {
        if sid.contains('/') || sid.contains('\\') || sid == "." || sid == ".." {
            return Err(AppError::Invalid("Formal 快照 ID 只能是文件名".into()));
        }
        let p = folder.join("formal").join(sid);
        if is_symlink(&p) || !p.is_file() {
            return Err(AppError::Invalid(format!("未找到 Formal 快照: {sid}")));
        }
        let doc = read_json_readonly(&p, Some("formal_path"))?;
        return Ok((sid.to_string(), (*doc).clone()));
    }
    let ptr = folder.join(format!("latest_formal_{nl_version}.json"));
    if ptr.exists() {
        let can = std::fs::canonicalize(&ptr).map_err(|e| AppError::Io {
            context: format!("解析 {}", ptr.display()),
            source: e,
        })?;
        let sid = can
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("formal.json")
            .to_string();
        let doc = read_json_readonly(&can, Some("formal_path"))?;
        return Ok((sid, (*doc).clone()));
    }
    let pattern = format!("formal_{nl_version}_*.json");
    let files = archive_files(folder, "formal", &pattern)?;
    let last = files
        .last()
        .ok_or_else(|| AppError::Invalid(format!("未找到 {nl_version} 的 Formal 快照")))?;
    let sid = last
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("formal.json")
        .to_string();
    let doc = read_json_readonly(last, Some("formal_path"))?;
    Ok((sid, (*doc).clone()))
}

pub fn run_formal_check(opts: &FormalCheckOptions) -> Result<Value> {
    let folder = library_folder(&opts.work, &opts.vendor, &opts.library)?;
    let deliveries = load_deliveries(&folder, &opts.vendor, &opts.library)?;
    let (snapshot_id, snap) =
        resolve_formal_snapshot(&folder, &opts.nl_version, opts.snapshot_id.as_deref())?;
    if snap["vendor"] != opts.vendor || snap["library"] != opts.library || snap["version"] != opts.nl_version {
        return Err(AppError::Invalid("Formal 快照归属与请求不一致".into()));
    }

    let policy = load_library_check_policy(&opts.work, &opts.vendor, &opts.library)?;
    let (view_pairing_rules, view_pairing_digest) = load_view_pairing_rules(&folder, &opts.vendor, &opts.library, None)?;
    let skip_views: HashSet<String> = policy.skip_parse_views.iter().cloned().collect();
    let supported: HashSet<&str> = supported_views().iter().copied().collect();

    // Build Formal target member map & detect cross-version / duplicate link conflicts
    let mut target_members: BTreeMap<FileKey, TargetMember> = BTreeMap::new();
    let mut versions_by_view: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    let mut link_conflicts: Vec<Value> = Vec::new();
    let mut seen_resolved: BTreeMap<(String, String), String> = BTreeMap::new();

    if let Some(views) = snap.get("views").and_then(Value::as_object) {
        for (view, versions) in views {
            let Some(vmap) = versions.as_object() else {
                continue;
            };
            for (ver, links) in vmap {
                versions_by_view
                    .entry(view.clone())
                    .or_default()
                    .insert(ver.clone());
                let d_root = deliveries
                    .get(ver)
                    .and_then(|d| d.get("root"))
                    .and_then(Value::as_str)
                    .map(PathBuf::from);
                let Some(arr) = links.as_array() else {
                    continue;
                };
                for link in arr {
                    let link_path = link["path"].as_str().unwrap_or("").to_string();
                    let resolved_str = link["resolved"].as_str().unwrap_or("").to_string();
                    let raw_path_str = link
                        .get("raw_path")
                        .and_then(Value::as_str)
                        .unwrap_or(&resolved_str);
                    let rel = d_root
                        .as_ref()
                        .and_then(|dr| Path::new(raw_path_str).strip_prefix(dr).ok())
                        .map(|p| p.to_string_lossy().replace('\\', "/"))
                        .unwrap_or_else(|| link_path.clone());

                    if let Some(prev_lp) =
                        seen_resolved.insert((view.clone(), resolved_str.clone()), link_path.clone())
                    {
                        link_conflicts.push(json!({
                            "view": view,
                            "path": link_path,
                            "object_type": "SYMLINK",
                            "object_name": resolved_str,
                            "diff_type": "DUPLICATE_ALIAS",
                            "old_value": prev_lp,
                            "new_value": link_path,
                            "detail": format!("Formal 快照存在重复软链别名指向同一目标: {prev_lp} vs {link_path}"),
                        }));
                    }

                    target_members.insert(
                        FileKey::new(view, rel.clone()),
                        TargetMember {
                            version: ver.clone(),
                            path: PathBuf::from(&resolved_str),
                            rel_path: Some(rel),
                            link_path: Some(link_path),
                        },
                    );
                }
            }
        }
    }

    let mut to_parse: Vec<(FileKey, TargetMember)> = Vec::new();
    let mut file_rows: Vec<Value> = Vec::new();
    for (k, m) in &target_members {
        if skip_views.contains(&k.view) {
            file_rows.push(json!({
                "view": k.view, "path": k.path, "version": m.version, "link_path": m.link_path,
                "parse_status": "NOT_CHECKED", "reason": "SKIP_PARSE_VIEW_POLICY",
            }));
        } else if supported.contains(k.view.as_str()) {
            to_parse.push((k.clone(), m.clone()));
        } else {
            file_rows.push(json!({
                "view": k.view, "path": k.path, "version": m.version, "link_path": m.link_path,
                "parse_status": "NOT_CHECKED", "reason": "UNSUPPORTED_VIEW",
            }));
        }
    }

    let workers = opts
        .max_workers
        .max(1)
        .min(std::thread::available_parallelism().map(|n| n.get()).unwrap_or(4))
        .min(to_parse.len().max(1));

    struct ParsedRow {
        key: FileKey,
        pool_rel: String,
        final_path: PathBuf,
        staged: Option<PathBuf>,
        slim: Arc<Value>,
        raw_sha256: String,
        parse_status: String,
    }

    let next_idx = Mutex::new(0usize);
    let parsed_ok: Mutex<Vec<ParsedRow>> = Mutex::new(Vec::new());
    let parsed_err: Mutex<Vec<(FileKey, String, String)>> = Mutex::new(Vec::new());

    std::thread::scope(|s| {
        for _ in 0..workers {
            s.spawn(|| loop {
                let idx = {
                    let mut g = next_idx.lock().unwrap();
                    let cur = *g;
                    if cur >= to_parse.len() {
                        break;
                    }
                    *g += 1;
                    cur
                };
                let (ref key, ref member) = to_parse[idx];
                let res = (|| -> Result<ParsedRow> {
                    let parsed = parse_file_payload(&member.path, &key.view, opts.allow_pg)?;
                    let sig = parser_signature(&key.view, opts.allow_pg)?;
                    let pool_rel = pool_rel_path(&key.view, &parsed.raw_sha256, &sig);
                    let final_path = folder.join(&pool_rel);
                    let staged = if final_path.is_file() {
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
                    Ok(ParsedRow {
                        key: key.clone(),
                        pool_rel,
                        final_path,
                        staged,
                        slim: Arc::new(project_interface_summary(&parsed.facts)),
                        raw_sha256: parsed.raw_sha256,
                        parse_status,
                    })
                })();
                match res {
                    Ok(row) => parsed_ok.lock().unwrap().push(row),
                    Err(e) => parsed_err
                        .lock()
                        .unwrap()
                        .push((key.clone(), member.version.clone(), e.to_string())),
                }
            });
        }
    });

    let mut staged_commits = Vec::new();
    let mut facts_map: BTreeMap<FileKey, LoadedFact> = BTreeMap::new();
    let mut facts_evidence = Map::new();

    for row in parsed_ok.into_inner().unwrap() {
        let fid = Path::new(&row.pool_rel)
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or(&row.pool_rel)
            .to_string();
        let m = &target_members[&row.key];
        file_rows.push(json!({
            "view": row.key.view,
            "path": row.key.path,
            "version": m.version,
            "link_path": m.link_path,
            "parse_status": row.parse_status,
            "raw_sha256": row.raw_sha256,
            "pool_file": row.pool_rel,
        }));
        facts_evidence.insert(
            fid.clone(),
            json!({
                "storage": "CONTENT_ADDRESSED_POOL",
                "pool_file": row.pool_rel,
                "raw_sha256": row.raw_sha256,
            }),
        );
        facts_map.insert(
            row.key,
            LoadedFact {
                facts_id: fid,
                fact: row.slim,
            },
        );
        staged_commits.push((row.staged, row.final_path));
    }
    for (key, ver, err) in parsed_err.into_inner().unwrap() {
        file_rows.push(json!({
            "view": key.view,
            "path": key.path,
            "version": ver,
            "parse_status": "FAILED",
            "error": err,
        }));
    }

    let empty_baseline = BTreeMap::new();
    let selected = if !opts.plugins.is_empty() {
        opts.plugins.clone()
    } else {
        vec![
            "LEF_LIBERTY_PIN_MATCH".to_string(),
            "LIB_DB_PAIRING".to_string(),
        ]
    };
    let ctx = CheckContext {
        target: &target_members,
        baseline: &empty_baseline,
        facts: &facts_map,
        plugin_params: &policy.check_plugin_params,
        pvt_rc_custom_rules: policy.pvt_rc_custom_rules.as_ref(),
        view_pairing_rules: &view_pairing_rules,
        explicit_plugins: !opts.plugins.is_empty(),
        sampled_out_libs: 0,
        is_incremental: false,
        changed_views: Vec::new(),
        obtain_baseline: None,
    };

    let mut plugin_out = run_selected_plugins(&selected, &[], &ctx)?;
    if !link_conflicts.is_empty() {
        plugin_out.checks.push(json!({
            "check_id": "FORMAL_SNAPSHOT_LINK_CONFLICT",
            "scope_file_keys": [],
            "result": "INCONCLUSIVE",
            "severity": "WARNING",
            "coverage": "MANIFEST",
            "facts_refs": [],
            "detail": format!("Formal 快照存在 {} 处软链别名冲突", link_conflicts.len()),
            "findings": link_conflicts,
        }));
    }

    ensure_nonempty_results(&plugin_out.checks)?;
    let report_files = v1_file_rows(&file_rows, &target_members)?;
    let summary = v1_summary(&plugin_out.checks, &report_files, &plugin_out.comparisons);
    let run_at = utc_text(None);
    let yyyymmdd = Utc::now().format("%Y%m%d").to_string();

    let report = json!({
        "schema_version": "formal_check_result.path.v1",
        "target_kind": "FORMAL_SNAPSHOT",
        "run_id": uuid::Uuid::new_v4().simple().to_string(),
        "vendor": opts.vendor,
        "library": opts.library,
        "nl_version": opts.nl_version,
        "snapshot_id": snapshot_id,
        "snapshot_observed_at": snap["observed_at"],
        "formal_root": snap["root"],
        "baseline_snapshot_id": null,
        "run_at": run_at,
        "state": "SUCCEEDED",
        "files": report_files,
        "checks": plugin_out.checks,
        "comparisons": plugin_out.comparisons,
        "partial_comparisons": plugin_out.partial_comparisons,
        "changes": plugin_out.changes,
        "facts_evidence": Value::Object(facts_evidence),
        "summary": summary,
        "formal_health": {
            "observation_status": "NO_OBSERVATION",
            "unresolved_count": 0,
            "nl_only_count": 0,
            "snapshot_file_count": target_members.len(),
            "link_conflict_count": link_conflicts.len(),
            "note": "当前 Rust 检查只读取已登记快照，未加载 L1 Formal 观察健康状态；0 表示本次未记录，不代表现场无问题"
        },
        "note": "Formal 快照检查；L1 观察状态未核验",
        "tooling": {
            "plugins": selected,
            "plugin_versions": plugin_versions(&selected),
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
    }) || !link_conflicts.is_empty() {
        report["state"] = json!("PARTIAL");
    }
    validate_schema(&report, "formal_check_result_path")?;

    let report_rel = {
        let _lock = lock_dir(&folder)?;
        for (staged, final_p) in &staged_commits {
            commit_staged_pool_blob(staged.as_deref(), final_p)?;
        }
        let log_dir = storage_dir(&folder, "log")?;
        let base_stem = format!("formal_check_{}_{yyyymmdd}", opts.nl_version);
        let mut fname = format!("{base_stem}.json");
        let mut seq = 2usize;
        while log_dir.join(&fname).exists() {
            fname = format!("{base_stem}_{seq}.json");
            seq += 1;
        }
        write_json_atomic(&log_dir.join(&fname), &report, true)?;
        let rel = format!("log/{fname}");
        let (current_snapshot_id, _) = resolve_formal_snapshot(&folder, &opts.nl_version, None)?;
        if current_snapshot_id == snapshot_id {
            update_pointer(&folder, &format!("latest_formal_check_{}.json", opts.nl_version), &rel)?;
        }
        rel
    };

    let cli_summary = cli_summary_view(&report["summary"], &plugin_out.checks);
    Ok(json!({
        "report_path": report_rel,
        "nl_version": opts.nl_version,
        "snapshot_id": snapshot_id,
        "verdict": cli_summary["verdict"],
        "summary": cli_summary,
        "workers_used": workers,
        "parsed_files": facts_map.len(),
        "report": report,
    }))
}

#[cfg(test)]
mod contract_tests {
    use super::*;
    use std::fs;

    #[test]
    fn formal_writer_publishes_schema_valid_v1_from_registered_snapshot() {
        let temp = tempfile::tempdir().unwrap();
        let folder = temp.path().join("libraries/V/L");
        fs::create_dir_all(folder.join("delivery")).unwrap();
        fs::create_dir_all(folder.join("formal")).unwrap();
        let delivery = json!({
            "vendor": "V", "library": "L", "version": "20260101_full",
            "version_date": "2026-01-01", "directory_mtime": "2026-01-01T00:00:00Z",
            "root": "/synthetic/raw/not-read", "views": {"DB": ["memory.db"]}
        });
        fs::write(folder.join("delivery/delivery_20260101_full.json"), delivery.to_string()).unwrap();
        let snap = json!({
            "version": "NL1", "vendor": "V", "library": "L",
            "root": "/synthetic/formal/not-read", "observed_at": "2026-01-01T00:00:00Z",
            "views": {"DB": {"20260101_full": [{
                "path": "memory.db", "target": "/synthetic/raw/not-read/memory.db",
                "resolved": "/synthetic/raw/not-read/memory.db"
            }]}}
        });
        fs::write(folder.join("formal/formal_NL1_001.json"), snap.to_string()).unwrap();
        let result = run_formal_check(&FormalCheckOptions {
            work: temp.path().to_path_buf(), vendor: "V".into(), library: "L".into(),
            nl_version: "NL1".into(), snapshot_id: Some("formal_NL1_001.json".into()),
            plugins: vec!["LIB_DB_PAIRING".into()], max_workers: 1, allow_pg: false,
        }).unwrap();
        assert_eq!(result["report"]["formal_health"]["observation_status"], "NO_OBSERVATION");
        assert_eq!(result["report"]["files"][0]["status"], "NOT_CHECKED");
        validate_schema(&result["report"], "formal_check_result_path").unwrap();
    }

    #[test]
    fn older_formal_snapshot_does_not_replace_latest_formal_check_pointer() {
        let temp = tempfile::tempdir().unwrap();
        let folder = temp.path().join("libraries/V/L");
        fs::create_dir_all(folder.join("formal")).unwrap();
        fs::create_dir_all(folder.join("delivery")).unwrap();
        fs::write(folder.join("delivery/delivery_20260101_full.json"), json!({
            "vendor":"V", "library":"L", "version":"20260101_full",
            "version_date":"2026-01-01", "directory_mtime":"2026-01-01T00:00:00Z",
            "root":"/synthetic/raw/not-read", "views":{"DB":["memory.db"]}
        }).to_string()).unwrap();
        for sid in ["formal_NL1_001.json", "formal_NL1_002.json"] {
            fs::write(folder.join("formal").join(sid), json!({
                "version":"NL1", "vendor":"V", "library":"L",
                "root":"/synthetic/formal/not-read", "observed_at":"2026-01-01T00:00:00Z",
                "views":{"DB":{"20260101_full":[{
                    "path":"memory.db", "target":"/synthetic/raw/not-read/memory.db",
                    "resolved":"/synthetic/raw/not-read/memory.db"
                }]}}
            }).to_string()).unwrap();
        }
        let mut opts = FormalCheckOptions {
            work: temp.path().to_path_buf(), vendor: "V".into(), library: "L".into(),
            nl_version: "NL1".into(), snapshot_id: None,
            plugins: vec!["LIB_DB_PAIRING".into()], max_workers: 1, allow_pg: false,
        };
        run_formal_check(&opts).unwrap();
        let ptr = folder.join("latest_formal_check_NL1.json");
        let before = fs::read_link(&ptr).unwrap();
        opts.snapshot_id = Some("formal_NL1_001.json".into());
        run_formal_check(&opts).unwrap();
        assert_eq!(fs::read_link(&ptr).unwrap(), before);
        opts.snapshot_id = Some("../formal_NL1_002.json".into());
        assert!(run_formal_check(&opts).is_err());
    }
}
