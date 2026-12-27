//! Rebuildable SQLite read-projection catalog (ADR-0002, schema v2.3, 12 tables)
//! powered by `sqlx 0.8` (`sqlite + runtime-tokio`, NO `rusqlite`, NO compile-time `query!` macros).
//!
//! Design invariants:
//! - Immutable JSON/JSONL/TSV files under `work/libraries/` remain the SOLE source of truth.
//! - The SQLite file is strictly a derived, rebuildable query cache (safe to delete anytime).
//! - Supports `AI_LIB_QOR_CATALOG_SQLITE=0` (clean disable) and `AI_LIB_QOR_CATALOG_DB` (local SSD).
//! - Uses 100% identical 12-table DDL and `projection_version = "2.3"` as Python `catalog_projection.py`,
//!   so Python `sqlite3` and Rust `sqlx` can mutually read the exact same `projection.sqlite`.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::str::FromStr;
use std::time::Duration;

use qor_checks::parse_pvt_from_path;
use qor_sources::config_reader::load_work_config;
use qor_sources::layout::archive_files;
use qor_sources::minimal_delivery::is_delivery_minimal;
use qor_sources::timestamps::{parse_instant, utc_text};
use qor_versions::{
    CanonicalMode, canonical_sha256_hex, is_symlink, read_json_readonly, to_canonical_json,
};
use serde_json::{Value, json};
use sqlx::Row;
use sqlx::sqlite::{SqliteConnectOptions, SqliteJournalMode, SqlitePool, SqlitePoolOptions, SqliteSynchronous};

use crate::check_report_contract::read_check_report_summary;
use crate::error::{AppError, Result};
use crate::minimal_effective::load_effective_history;
use crate::path_acceptance::resolve_accepted_revision;

pub const PROJECTION_VERSION: &str = "2.3";

const SCHEMA_STATEMENTS: &[&str] = &[
    "CREATE TABLE IF NOT EXISTS catalog_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS libraries (
        vendor TEXT NOT NULL, library TEXT NOT NULL, ip_type TEXT,
        is_multi_track INTEGER NOT NULL DEFAULT 0, ip_list_json TEXT NOT NULL DEFAULT '[]',
        tracks_json TEXT NOT NULL DEFAULT '{}', delivery_count INTEGER NOT NULL DEFAULT 0,
        formal_count INTEGER NOT NULL DEFAULT 0, revision_count INTEGER NOT NULL DEFAULT 0,
        latest_revision TEXT, accepted_revision TEXT, index_status TEXT NOT NULL DEFAULT 'MISSING',
        index_refreshed_at TEXT, unadopted_count INTEGER NOT NULL DEFAULT 0,
        needs_review_count INTEGER NOT NULL DEFAULT 0, latest_check_quality TEXT,
        latest_check_at TEXT, folder_sig TEXT NOT NULL, updated_at TEXT NOT NULL,
        PRIMARY KEY (vendor, library)
    )",
    "CREATE TABLE IF NOT EXISTS deliveries (
        vendor TEXT NOT NULL, library TEXT NOT NULL, version TEXT NOT NULL,
        filename TEXT NOT NULL, version_date TEXT, directory_mtime TEXT,
        archived_at TEXT NOT NULL, archived_ts REAL NOT NULL,
        delivery_at TEXT NOT NULL DEFAULT '', delivery_ts REAL NOT NULL DEFAULT 0,
        delivery_time_source TEXT NOT NULL DEFAULT 'archived',
        file_count INTEGER NOT NULL DEFAULT 0, view_counts_json TEXT NOT NULL DEFAULT '{}',
        is_new_library_ts REAL NOT NULL DEFAULT 0, is_new_library_delivery_ts REAL NOT NULL DEFAULT 0,
        track_ip TEXT, eff_state TEXT NOT NULL DEFAULT 'PENDING', eff_label TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (vendor, library, version)
    )",
    "CREATE INDEX IF NOT EXISTS idx_deliveries_ts ON deliveries(archived_ts DESC, vendor, library, version)",
    "CREATE INDEX IF NOT EXISTS idx_deliveries_delivery_ts ON deliveries(delivery_ts DESC, vendor, library, version)",
    "CREATE INDEX IF NOT EXISTS idx_deliveries_lib ON deliveries(vendor, library)",
    "CREATE TABLE IF NOT EXISTS revisions (
        vendor TEXT NOT NULL, library TEXT NOT NULL, business_ip TEXT NOT NULL DEFAULT '',
        revision TEXT NOT NULL, is_latest INTEGER NOT NULL DEFAULT 0, is_accepted INTEGER NOT NULL DEFAULT 0,
        latest_check_name TEXT, latest_check_quality TEXT, latest_check_state TEXT,
        failed_checks INTEGER NOT NULL DEFAULT 0, inconclusive_checks INTEGER NOT NULL DEFAULT 0,
        failed_files INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL,
        PRIMARY KEY (vendor, library, business_ip, revision)
    )",
    "CREATE INDEX IF NOT EXISTS idx_revisions_lib ON revisions(vendor, library, business_ip)",
    "CREATE TABLE IF NOT EXISTS checks (
        vendor TEXT NOT NULL, library TEXT NOT NULL, check_name TEXT NOT NULL,
        business_ip TEXT NOT NULL DEFAULT '', revision TEXT NOT NULL DEFAULT '',
        baseline TEXT, run_id TEXT, run_at TEXT NOT NULL DEFAULT '',
        state TEXT NOT NULL DEFAULT 'UNKNOWN', quality_code TEXT NOT NULL DEFAULT 'PARTIAL',
        quality_text TEXT NOT NULL DEFAULT '', failed_checks INTEGER NOT NULL DEFAULT 0,
        inconclusive_checks INTEGER NOT NULL DEFAULT 0, failed_files INTEGER NOT NULL DEFAULT 0,
        is_corrupt INTEGER NOT NULL DEFAULT 0, corrupt_reason TEXT, file_mtime_ns INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (vendor, library, check_name)
    )",
    "CREATE INDEX IF NOT EXISTS idx_checks_quality ON checks(quality_code, run_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_checks_scope ON checks(vendor, library, business_ip, revision)",
    "CREATE TABLE IF NOT EXISTS artifacts (
        vendor TEXT NOT NULL DEFAULT '', library TEXT NOT NULL DEFAULT '', rel_path TEXT NOT NULL,
        layer TEXT NOT NULL, layer_label TEXT NOT NULL, category TEXT NOT NULL,
        filename TEXT NOT NULL, scope_label TEXT NOT NULL, sync_group TEXT NOT NULL DEFAULT 'unchanged',
        status_label TEXT NOT NULL DEFAULT '', tag_cls TEXT NOT NULL DEFAULT 'tag-inherited',
        status_note TEXT NOT NULL DEFAULT '', pointer_badge TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL DEFAULT '', updated_ts REAL NOT NULL DEFAULT 0,
        size_text TEXT NOT NULL DEFAULT '0 B', size_bytes INTEGER NOT NULL DEFAULT 0,
        exists_flag INTEGER NOT NULL DEFAULT 1, action_kind TEXT NOT NULL DEFAULT 'library',
        revision TEXT NOT NULL DEFAULT '', business_ip TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (vendor, library, rel_path)
    )",
    "CREATE INDEX IF NOT EXISTS idx_artifacts_layer ON artifacts(layer, sync_group, updated_ts DESC)",
    "CREATE INDEX IF NOT EXISTS idx_artifacts_lib ON artifacts(vendor, library, layer)",
    "CREATE TABLE IF NOT EXISTS check_items (
        vendor TEXT NOT NULL, library TEXT NOT NULL, check_name TEXT NOT NULL,
        item_idx INTEGER NOT NULL, business_ip TEXT NOT NULL DEFAULT '',
        revision TEXT NOT NULL DEFAULT '', run_at TEXT NOT NULL DEFAULT '',
        is_latest_check INTEGER NOT NULL DEFAULT 0, is_latest_revision INTEGER NOT NULL DEFAULT 0,
        check_id TEXT NOT NULL, result TEXT NOT NULL, coverage TEXT NOT NULL DEFAULT 'UNKNOWN',
        severity TEXT, scope_files_count INTEGER NOT NULL DEFAULT 0,
        findings_count INTEGER NOT NULL DEFAULT 0, detail TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (vendor, library, check_name, item_idx)
    )",
    "CREATE INDEX IF NOT EXISTS idx_check_items_rule ON check_items(check_id, result, is_latest_check, is_latest_revision)",
    "CREATE INDEX IF NOT EXISTS idx_check_items_scope ON check_items(vendor, library, business_ip, revision)",
    "CREATE TABLE IF NOT EXISTS object_change_events (
        vendor TEXT NOT NULL, library TEXT NOT NULL, check_name TEXT NOT NULL,
        event_idx INTEGER NOT NULL, business_ip TEXT NOT NULL DEFAULT '',
        revision TEXT NOT NULL DEFAULT '', baseline TEXT, run_at TEXT NOT NULL DEFAULT '',
        is_latest_check INTEGER NOT NULL DEFAULT 0, is_latest_revision INTEGER NOT NULL DEFAULT 0,
        view TEXT NOT NULL DEFAULT '', file_path TEXT NOT NULL DEFAULT '',
        baseline_version TEXT NOT NULL DEFAULT '', version TEXT NOT NULL DEFAULT '',
        object_type TEXT NOT NULL DEFAULT '', object_name TEXT NOT NULL DEFAULT '',
        change_kind TEXT NOT NULL DEFAULT '', old_value TEXT NOT NULL DEFAULT '',
        new_value TEXT NOT NULL DEFAULT '', unit TEXT,
        PRIMARY KEY (vendor, library, check_name, event_idx)
    )",
    "CREATE INDEX IF NOT EXISTS idx_obj_changes_name ON object_change_events(object_name, change_kind, run_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_obj_changes_lib ON object_change_events(vendor, library, revision, is_latest_check)",
    "CREATE TABLE IF NOT EXISTS effective_views (
        vendor TEXT NOT NULL, library TEXT NOT NULL, business_ip TEXT NOT NULL DEFAULT '',
        revision TEXT NOT NULL, view TEXT NOT NULL, file_path TEXT NOT NULL,
        is_latest INTEGER NOT NULL DEFAULT 0, is_accepted INTEGER NOT NULL DEFAULT 0,
        source_version TEXT NOT NULL DEFAULT '', filename TEXT NOT NULL DEFAULT '',
        corner_hint TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (vendor, library, business_ip, revision, view, file_path)
    )",
    "CREATE INDEX IF NOT EXISTS idx_eff_views_corner ON effective_views(view, corner_hint)",
    "CREATE INDEX IF NOT EXISTS idx_eff_views_scope ON effective_views(vendor, library, business_ip, is_latest, is_accepted)",
    "CREATE TABLE IF NOT EXISTS effective_objects (
        vendor TEXT NOT NULL, library TEXT NOT NULL, business_ip TEXT NOT NULL DEFAULT '',
        revision TEXT NOT NULL, view TEXT NOT NULL, object_type TEXT NOT NULL,
        object_name TEXT NOT NULL, is_latest INTEGER NOT NULL DEFAULT 0,
        is_accepted INTEGER NOT NULL DEFAULT 0, pin_count INTEGER NOT NULL DEFAULT 0,
        width_um REAL, height_um REAL, area_um2 REAL, corner_file_count INTEGER NOT NULL DEFAULT 1,
        PRIMARY KEY (vendor, library, business_ip, revision, view, object_type, object_name)
    )",
    "CREATE INDEX IF NOT EXISTS idx_eff_objects_name ON effective_objects(object_name, object_type)",
    "CREATE INDEX IF NOT EXISTS idx_eff_objects_scope ON effective_objects(vendor, library, business_ip, is_latest, is_accepted)",
    "CREATE TABLE IF NOT EXISTS formal_snapshots (
        vendor TEXT NOT NULL, library TEXT NOT NULL, nl_version TEXT NOT NULL,
        snapshot_id TEXT NOT NULL, observed_at TEXT NOT NULL DEFAULT '',
        formal_root TEXT NOT NULL DEFAULT '', file_count INTEGER NOT NULL DEFAULT 0,
        view_counts_json TEXT NOT NULL DEFAULT '{}', raw_versions_json TEXT NOT NULL DEFAULT '[]',
        is_latest_in_stage INTEGER NOT NULL DEFAULT 0, latest_check_name TEXT,
        latest_check_quality TEXT, updated_at TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (vendor, library, snapshot_id)
    )",
    "CREATE INDEX IF NOT EXISTS idx_formal_snaps_stage ON formal_snapshots(nl_version, is_latest_in_stage, vendor, library)",
    "CREATE TABLE IF NOT EXISTS formal_assets (
        vendor TEXT NOT NULL, library TEXT NOT NULL, nl_version TEXT NOT NULL,
        snapshot_id TEXT NOT NULL, view TEXT NOT NULL, link_path TEXT NOT NULL,
        full_nl_path TEXT NOT NULL DEFAULT '', filename TEXT NOT NULL DEFAULT '',
        raw_version TEXT NOT NULL DEFAULT '', resolved_path TEXT NOT NULL DEFAULT '',
        corner_hint TEXT NOT NULL DEFAULT '', macros_json TEXT NOT NULL DEFAULT '[]',
        search_text TEXT NOT NULL DEFAULT '',
        PRIMARY KEY (vendor, library, nl_version, link_path)
    )",
    "CREATE INDEX IF NOT EXISTS idx_formal_assets_stage ON formal_assets(nl_version, view, vendor, library)",
    "CREATE INDEX IF NOT EXISTS idx_formal_assets_search ON formal_assets(nl_version, filename)",
];

pub fn catalog_enabled(work: Option<&Path>) -> bool {
    if let Ok(env_flag) = std::env::var("AI_LIB_QOR_CATALOG_SQLITE")
        && !env_flag.trim().is_empty()
    {
        return !matches!(
            env_flag.trim().to_lowercase().as_str(),
            "0" | "false" | "no" | "off"
        );
    }
    if let Some(w) = work
        && let Ok(cfg) = load_work_config(w, false)
        && let Some(b) = cfg
            .get("workbench")
            .and_then(|wb| wb.get("catalog_sqlite"))
            .and_then(Value::as_bool)
    {
        return b;
    }
    true
}

pub fn catalog_db_path(work: &Path) -> PathBuf {
    let root = fs::canonicalize(work).unwrap_or_else(|_| work.to_path_buf());
    if let Ok(env_p) = std::env::var("AI_LIB_QOR_CATALOG_DB")
        && !env_p.trim().is_empty()
    {
        let p = PathBuf::from(env_p.trim());
        return if p.is_absolute() { p } else { root.join(p) };
    }
    if let Ok(cfg) = load_work_config(&root, false)
        && let Some(cfg_p) = cfg
            .get("workbench")
            .and_then(|wb| wb.get("catalog_db_path"))
            .and_then(Value::as_str)
        && !cfg_p.trim().is_empty()
    {
        let p = PathBuf::from(cfg_p.trim());
        return if p.is_absolute() { p } else { root.join(p) };
    }
    root.join(".catalog").join("projection.sqlite")
}

async fn open_sqlite_pool(db_path: &Path, single_writer: bool) -> Result<SqlitePool> {
    if let Some(parent) = db_path.parent() {
        fs::create_dir_all(parent).map_err(|e| AppError::Io {
            context: format!("创建 Catalog 目录 {}", parent.display()),
            source: e,
        })?;
    }
    let url = format!("sqlite://{}", db_path.to_string_lossy());
    let opts = SqliteConnectOptions::from_str(&url)
        .map_err(|e| AppError::Invalid(format!("SQLite 连接选项无效: {e}")))?
        .create_if_missing(true)
        .busy_timeout(Duration::from_secs(5))
        .journal_mode(SqliteJournalMode::Wal)
        .synchronous(SqliteSynchronous::Normal);

    let max_conns = if single_writer { 1 } else { 4 };
    let pool = SqlitePoolOptions::new()
        .max_connections(max_conns)
        .connect_with(opts)
        .await
        .map_err(|e| AppError::Invalid(format!("打开 SQLite 失败: {e}")))?;

    let _ = sqlx::query("PRAGMA temp_store = MEMORY").execute(&pool).await;
    Ok(pool)
}

async fn ensure_schema(pool: &SqlitePool) -> Result<()> {
    for stmt in SCHEMA_STATEMENTS {
        sqlx::query(stmt)
            .execute(pool)
            .await
            .map_err(|e| AppError::Invalid(format!("初始化 SQLite 表失败: {e}")))?;
    }
    sqlx::query(
        "INSERT OR REPLACE INTO catalog_meta (key, value) VALUES ('projection_version', ?1)",
    )
    .bind(PROJECTION_VERSION)
    .execute(pool)
    .await
    .map_err(|e| AppError::Invalid(format!("写入 catalog_meta 失败: {e}")))?;
    Ok(())
}

fn compute_folder_sig(folder: &Path) -> String {
    let mut parts = Vec::new();
    for sub in ["delivery", "formal", "effective", "log"] {
        let dir = folder.join(sub);
        if let Ok(meta) = fs::metadata(&dir) {
            parts.push(json!([sub, meta.mtime(), meta.mtime_nsec()]));
        }
    }
    if let Ok(meta) = fs::metadata(folder.join("file_index.json")) {
        parts.push(json!(["file_index.json", meta.size(), meta.mtime(), meta.mtime_nsec()]));
    }
    canonical_sha256_hex(&Value::Array(parts), CanonicalMode::CompactUtf8)[..24].to_string()
}

/// Atomically rebuild the entire 12-table SQLite projection from authoritative `work/libraries/*/*` files.
pub async fn rebuild_catalog_async(work: &Path) -> Result<Value> {
    if !catalog_enabled(Some(work)) {
        return Ok(json!({"enabled": false, "rebuilt": false}));
    }
    let db_path = catalog_db_path(work);
    let tmp_path = db_path.with_extension(format!(
        "sqlite.{}.tmp",
        uuid::Uuid::new_v4().simple()
    ));

    let pool = open_sqlite_pool(&tmp_path, true).await?;
    ensure_schema(&pool).await?;

    let now = utc_text(None);
    let cfg = load_work_config(work, false).unwrap_or_default();
    let libs_root = work.join("libraries");

    let mut lib_count = 0usize;
    let mut del_count = 0usize;
    let mut rev_count = 0usize;
    let mut formal_snap_count = 0usize;
    let mut formal_asset_count = 0usize;
    let mut check_count = 0usize;

    let mut tx = pool
        .begin()
        .await
        .map_err(|e| AppError::Invalid(format!("开启 SQLite 事务失败: {e}")))?;

    if libs_root.is_dir() && !is_symlink(&libs_root) {
        let mut pairs: Vec<(String, String, PathBuf)> = Vec::new();
        if let Ok(vendors) = fs::read_dir(&libs_root) {
            for ve in vendors.flatten() {
                if is_symlink(&ve.path()) || !ve.path().is_dir() {
                    continue;
                }
                let vname = ve.file_name().to_string_lossy().into_owned();
                if let Ok(libs) = fs::read_dir(ve.path()) {
                    for le in libs.flatten() {
                        if is_symlink(&le.path()) || !le.path().is_dir() {
                            continue;
                        }
                        let lname = le.file_name().to_string_lossy().into_owned();
                        pairs.push((vname.clone(), lname, le.path()));
                    }
                }
            }
        }
        pairs.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));

        for (vendor, library, folder) in pairs {
            lib_count += 1;
            let lcfg = cfg
                .get("libraries")
                .and_then(|l| l.get(&vendor))
                .and_then(|v| v.get(&library))
                .and_then(Value::as_object);
            let ip_type = lcfg
                .and_then(|m| m.get("ip_type"))
                .and_then(Value::as_str)
                .map(ToString::to_string);
            let ip_list: Vec<String> = lcfg
                .and_then(|m| m.get("ip_list"))
                .and_then(Value::as_array)
                .map(|a| a.iter().filter_map(Value::as_str).map(ToString::to_string).collect())
                .unwrap_or_default();
            let is_multi = i64::from(!ip_list.is_empty());

            // 1. Deliveries
            let del_files = archive_files(&folder, "delivery", "delivery_*.json").unwrap_or_default();
            let mut this_del_cnt = 0i64;
            for dp in &del_files {
                if is_symlink(dp) {
                    continue;
                }
                let Ok(doc) = read_json_readonly(dp, None) else {
                    continue;
                };
                if !is_delivery_minimal(&doc) {
                    continue;
                }
                this_del_cnt += 1;
                del_count += 1;
                let ver = doc["version"].as_str().unwrap_or("");
                let fname = dp.file_name().unwrap().to_string_lossy().into_owned();
                let vdate = doc.get("version_date").and_then(Value::as_str);
                let dmtime = doc.get("directory_mtime").and_then(Value::as_str);
                let meta = fs::metadata(dp).ok();
                let arch_ts = meta.as_ref().map(|m| m.mtime() as f64).unwrap_or(0.0);
                let del_ts = dmtime
                    .and_then(|s| parse_instant(s).ok())
                    .map(|dt| dt.timestamp() as f64)
                    .unwrap_or(arch_ts);
                let mut vcounts: BTreeMap<String, usize> = BTreeMap::new();
                let mut fcnt = 0i64;
                if let Some(views) = doc.get("views").and_then(Value::as_object) {
                    for (vk, arr) in views {
                        let c = arr.as_array().map(Vec::len).unwrap_or(0);
                        vcounts.insert(vk.clone(), c);
                        fcnt += c as i64;
                    }
                }
                sqlx::query(
                    "INSERT OR REPLACE INTO deliveries (
                        vendor, library, version, filename, version_date, directory_mtime,
                        archived_at, archived_ts, delivery_at, delivery_ts, delivery_time_source,
                        file_count, view_counts_json
                    ) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13)",
                )
                .bind(&vendor)
                .bind(&library)
                .bind(ver)
                .bind(&fname)
                .bind(vdate)
                .bind(dmtime)
                .bind(&now)
                .bind(arch_ts)
                .bind(dmtime.unwrap_or(&now))
                .bind(del_ts)
                .bind(if dmtime.is_some() { "directory_mtime" } else { "archived" })
                .bind(fcnt)
                .bind(to_canonical_json(&json!(vcounts), CanonicalMode::CompactUtf8))
                .execute(&mut *tx)
                .await
                .map_err(|e| AppError::Invalid(format!("写入 deliveries 失败: {e}")))?;
            }

            // 2. Effective revisions + effective_views
            let history = load_effective_history(&folder, &library, None).unwrap_or_default();
            let latest_rev = history
                .last()
                .and_then(|(_, _, d)| d.get("revision").and_then(Value::as_str))
                .map(ToString::to_string);
            let accepted_rev = resolve_accepted_revision(&folder, &library, None);

            for (_, _, eff) in &history {
                rev_count += 1;
                let rev = eff["revision"].as_str().unwrap_or("");
                let is_latest = i64::from(latest_rev.as_deref() == Some(rev));
                let is_accepted = i64::from(accepted_rev.as_deref() == Some(rev));
                sqlx::query(
                    "INSERT OR REPLACE INTO revisions (
                        vendor, library, business_ip, revision, is_latest, is_accepted, updated_at
                    ) VALUES (?1,?2,'',?3,?4,?5,?6)",
                )
                .bind(&vendor)
                .bind(&library)
                .bind(rev)
                .bind(is_latest)
                .bind(is_accepted)
                .bind(&now)
                .execute(&mut *tx)
                .await
                .map_err(|e| AppError::Invalid(format!("写入 revisions 失败: {e}")))?;

                if let Some(views) = eff.get("views").and_then(Value::as_object) {
                    for (view, versions) in views {
                        let Some(vmap) = versions.as_object() else {
                            continue;
                        };
                        for (src_ver, paths) in vmap {
                            let Some(arr) = paths.as_array() else {
                                continue;
                            };
                            for rel in arr.iter().filter_map(Value::as_str) {
                                let fname = Path::new(rel)
                                    .file_name()
                                    .and_then(|s| s.to_str())
                                    .unwrap_or(rel);
                                let corner = if view == "LIBERTY" || view == "DB" {
                                    let p = parse_pvt_from_path(rel, None);
                                    format!("{}|{}|{}|{}", p.process, p.voltage, p.temperature, p.rc)
                                } else {
                                    String::new()
                                };
                                sqlx::query(
                                    "INSERT OR REPLACE INTO effective_views (
                                        vendor, library, business_ip, revision, view, file_path,
                                        is_latest, is_accepted, source_version, filename, corner_hint
                                    ) VALUES (?1,?2,'',?3,?4,?5,?6,?7,?8,?9,?10)",
                                )
                                .bind(&vendor)
                                .bind(&library)
                                .bind(rev)
                                .bind(view)
                                .bind(rel)
                                .bind(is_latest)
                                .bind(is_accepted)
                                .bind(src_ver)
                                .bind(fname)
                                .bind(&corner)
                                .execute(&mut *tx)
                                .await
                                .map_err(|e| AppError::Invalid(format!("写入 effective_views 失败: {e}")))?;
                            }
                        }
                    }
                }
            }

            // 3. Formal snapshots + formal_assets
            let formal_files = archive_files(&folder, "formal", "formal_*.json").unwrap_or_default();
            let mut latest_by_stage: BTreeMap<String, (String, String)> = BTreeMap::new();
            let mut parsed_formals: Vec<(String, Value)> = Vec::new();
            for fp in &formal_files {
                if is_symlink(fp) {
                    continue;
                }
                let Ok(doc) = read_json_readonly(fp, None) else {
                    continue;
                };
                let sid = fp.file_name().unwrap().to_string_lossy().into_owned();
                let nlv = doc.get("version").and_then(Value::as_str).unwrap_or("").to_string();
                let obs = doc.get("observed_at").and_then(Value::as_str).unwrap_or("").to_string();
                let replace = latest_by_stage
                    .get(&nlv)
                    .map(|(pobs, psid)| (&obs, &sid) > (pobs, psid))
                    .unwrap_or(true);
                if replace {
                    latest_by_stage.insert(nlv, (obs, sid.clone()));
                }
                parsed_formals.push((sid, (*doc).clone()));
            }
            let this_formal_cnt = parsed_formals.len() as i64;
            for (sid, doc) in parsed_formals {
                formal_snap_count += 1;
                let nlv = doc["version"].as_str().unwrap_or("");
                let obs = doc["observed_at"].as_str().unwrap_or("");
                let froot = doc["root"].as_str().unwrap_or("");
                let is_latest_stage = i64::from(
                    latest_by_stage
                        .get(nlv)
                        .map(|(_, lsid)| lsid == &sid)
                        .unwrap_or(false),
                );
                let mut vcounts: BTreeMap<String, usize> = BTreeMap::new();
                let mut raw_vers: BTreeSet<String> = BTreeSet::new();
                let mut fcnt = 0i64;
                if let Some(views) = doc.get("views").and_then(Value::as_object) {
                    for (view, versions) in views {
                        let Some(vmap) = versions.as_object() else {
                            continue;
                        };
                        let mut vc = 0usize;
                        for (rv, links) in vmap {
                            raw_vers.insert(rv.clone());
                            let Some(arr) = links.as_array() else {
                                continue;
                            };
                            vc += arr.len();
                            if is_latest_stage == 1 {
                                for link in arr {
                                    formal_asset_count += 1;
                                    let lp = link["path"].as_str().unwrap_or("");
                                    let resolved = link["resolved"].as_str().unwrap_or("");
                                    let full_nl = format!("{froot}/{lp}");
                                    let fname = Path::new(lp)
                                        .file_name()
                                        .and_then(|s| s.to_str())
                                        .unwrap_or(lp);
                                    let corner = if view == "LIBERTY" || view == "DB" {
                                        let p = parse_pvt_from_path(lp, None);
                                        format!("{}|{}|{}|{}", p.process, p.voltage, p.temperature, p.rc)
                                    } else {
                                        String::new()
                                    };
                                    let search_text = format!("{vendor} {library} {nlv} {view} {fname} {lp} {corner}").to_lowercase();
                                    sqlx::query(
                                        "INSERT OR REPLACE INTO formal_assets (
                                            vendor, library, nl_version, snapshot_id, view, link_path,
                                            full_nl_path, filename, raw_version, resolved_path, corner_hint,
                                            macros_json, search_text
                                        ) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,'[]',?12)",
                                    )
                                    .bind(&vendor)
                                    .bind(&library)
                                    .bind(nlv)
                                    .bind(&sid)
                                    .bind(view)
                                    .bind(lp)
                                    .bind(&full_nl)
                                    .bind(fname)
                                    .bind(rv)
                                    .bind(resolved)
                                    .bind(&corner)
                                    .bind(&search_text)
                                    .execute(&mut *tx)
                                    .await
                                    .map_err(|e| AppError::Invalid(format!("写入 formal_assets 失败: {e}")))?;
                                }
                            }
                        }
                        vcounts.insert(view.clone(), vc);
                        fcnt += vc as i64;
                    }
                }
                sqlx::query(
                    "INSERT OR REPLACE INTO formal_snapshots (
                        vendor, library, nl_version, snapshot_id, observed_at, formal_root,
                        file_count, view_counts_json, raw_versions_json, is_latest_in_stage, updated_at
                    ) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11)",
                )
                .bind(&vendor)
                .bind(&library)
                .bind(nlv)
                .bind(&sid)
                .bind(obs)
                .bind(froot)
                .bind(fcnt)
                .bind(to_canonical_json(&json!(vcounts), CanonicalMode::CompactUtf8))
                .bind(to_canonical_json(&json!(raw_vers.into_iter().collect::<Vec<_>>()), CanonicalMode::CompactUtf8))
                .bind(is_latest_stage)
                .bind(&now)
                .execute(&mut *tx)
                .await
                .map_err(|e| AppError::Invalid(format!("写入 formal_snapshots 失败: {e}")))?;
            }

            // 4. Checks & check_items
            let latest_ptr_path = folder.join("log").join("latest_check.json");
            let latest_ptr_target_name: Option<String> = fs::read_link(&latest_ptr_path)
                .ok()
                .and_then(|p| p.file_name().map(|n| n.to_string_lossy().into_owned()));
            let mut ptr_check_quality: Option<(String, String)> = None;
            let mut latest_rev_check: Option<(String, String)> = None;
            let mut fallback_check: Option<(String, String)> = None;

            let check_files = archive_files(&folder, "log", "check_*.json").unwrap_or_default();
            for cp in &check_files {
                if is_symlink(cp) {
                    continue;
                }
                let Ok(doc) = read_json_readonly(cp, None) else {
                    continue;
                };
                check_count += 1;
                let cname = cp.file_name().unwrap().to_string_lossy().into_owned();
                let bip = doc.get("business_ip").and_then(Value::as_str).unwrap_or("");
                let rev = doc.get("revision").and_then(Value::as_str).unwrap_or("");
                let base = doc.get("baseline").and_then(Value::as_str);
                let run_at = doc.get("run_at").and_then(Value::as_str).unwrap_or("");
                let state = doc.get("state").and_then(Value::as_str).unwrap_or("UNKNOWN");
                let rsum = read_check_report_summary(&doc);
                let verdict = rsum.verdict.as_str();
                let fail_c = rsum.failed_checks as i64;
                let inc_c = rsum.inconclusive_checks as i64;
                let mtime_ns = fs::metadata(cp)
                    .map(|m| m.mtime() * 1_000_000_000 + m.mtime_nsec())
                    .unwrap_or(0);

                if latest_ptr_target_name.as_deref() == Some(cname.as_str()) {
                    ptr_check_quality = Some((verdict.to_string(), run_at.to_string()));
                }
                if latest_rev.as_deref().map(|lr| lr == rev).unwrap_or(false)
                    && latest_rev_check
                        .as_ref()
                        .map(|(_, prev_at)| run_at > prev_at.as_str())
                        .unwrap_or(true)
                {
                    latest_rev_check = Some((verdict.to_string(), run_at.to_string()));
                }
                if fallback_check
                    .as_ref()
                    .map(|(_, prev_at)| run_at > prev_at.as_str())
                    .unwrap_or(true)
                {
                    fallback_check = Some((verdict.to_string(), run_at.to_string()));
                }

                sqlx::query(
                    "INSERT OR REPLACE INTO checks (
                        vendor, library, check_name, business_ip, revision, baseline,
                        run_at, state, quality_code, failed_checks, inconclusive_checks, file_mtime_ns
                    ) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12)",
                )
                .bind(&vendor)
                .bind(&library)
                .bind(&cname)
                .bind(bip)
                .bind(rev)
                .bind(base)
                .bind(run_at)
                .bind(state)
                .bind(verdict)
                .bind(fail_c)
                .bind(inc_c)
                .bind(mtime_ns)
                .execute(&mut *tx)
                .await
                .map_err(|e| AppError::Invalid(format!("写入 checks 失败: {e}")))?;

                if let Some(items) = doc.get("checks").and_then(Value::as_array) {
                    for (idx, item) in items.iter().enumerate() {
                        let cid = item.get("check_id").and_then(Value::as_str).unwrap_or("");
                        let res = item.get("result").and_then(Value::as_str).unwrap_or("INCONCLUSIVE");
                        let cov = item.get("coverage").and_then(Value::as_str).unwrap_or("UNKNOWN");
                        let sev = item.get("severity").and_then(Value::as_str);
                        let scnt = item.get("scope_file_keys").and_then(Value::as_array).map(Vec::len).unwrap_or(0) as i64;
                        let fcnt = item.get("findings").and_then(Value::as_array).map(Vec::len).unwrap_or(0) as i64;
                        let detail = item.get("detail").and_then(Value::as_str).unwrap_or("");
                        sqlx::query(
                            "INSERT OR REPLACE INTO check_items (
                                vendor, library, check_name, item_idx, business_ip, revision, run_at,
                                check_id, result, coverage, severity, scope_files_count, findings_count, detail
                            ) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14)",
                        )
                        .bind(&vendor)
                        .bind(&library)
                        .bind(&cname)
                        .bind(idx as i64)
                        .bind(bip)
                        .bind(rev)
                        .bind(run_at)
                        .bind(cid)
                        .bind(res)
                        .bind(cov)
                        .bind(sev)
                        .bind(scnt)
                        .bind(fcnt)
                        .bind(detail)
                        .execute(&mut *tx)
                        .await
                        .map_err(|e| AppError::Invalid(format!("写入 check_items 失败: {e}")))?;
                    }
                }
            }

            if ptr_check_quality.is_none() && latest_ptr_path.is_file() {
                if let Ok(ptr_doc) = read_json_readonly(&latest_ptr_path, None) {
                    let rsum = read_check_report_summary(&ptr_doc);
                    let run_at = ptr_doc
                        .get("run_at")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                        .to_string();
                    ptr_check_quality = Some((rsum.verdict, run_at));
                }
            }
            let (latest_check_quality, latest_check_at) = match ptr_check_quality
                .or(latest_rev_check)
                .or(fallback_check)
            {
                Some((q, at)) => (Some(q), Some(at)),
                None => (None, None),
            };

            // 5. Library summary row
            let index_status = if folder.join("file_index.json").is_file() {
                "READY"
            } else {
                "MISSING"
            };
            let folder_sig = compute_folder_sig(&folder);
            sqlx::query(
                "INSERT OR REPLACE INTO libraries (
                    vendor, library, ip_type, is_multi_track, ip_list_json, delivery_count,
                    formal_count, revision_count, latest_revision, accepted_revision,
                    index_status, latest_check_quality, latest_check_at, folder_sig, updated_at
                ) VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14,?15)",
            )
            .bind(&vendor)
            .bind(&library)
            .bind(&ip_type)
            .bind(is_multi)
            .bind(to_canonical_json(&json!(ip_list), CanonicalMode::CompactUtf8))
            .bind(this_del_cnt)
            .bind(this_formal_cnt)
            .bind(history.len() as i64)
            .bind(&latest_rev)
            .bind(&accepted_rev)
            .bind(index_status)
            .bind(&latest_check_quality)
            .bind(&latest_check_at)
            .bind(&folder_sig)
            .bind(&now)
            .execute(&mut *tx)
            .await
            .map_err(|e| AppError::Invalid(format!("写入 libraries 失败: {e}")))?;
        }
    }

    tx.commit()
        .await
        .map_err(|e| AppError::Invalid(format!("提交 SQLite 事务失败: {e}")))?;
    // Checkpoint WAL before atomic rename so the single .sqlite file is self-contained
    let _ = sqlx::query("PRAGMA wal_checkpoint(TRUNCATE)").execute(&pool).await;
    pool.close().await;

    // Remove transient WAL/SHM sidecars of tmp file, then atomically replace target DB
    let _ = fs::remove_file(format!("{}-wal", tmp_path.to_string_lossy()));
    let _ = fs::remove_file(format!("{}-shm", tmp_path.to_string_lossy()));
    let _ = fs::remove_file(format!("{}-wal", db_path.to_string_lossy()));
    let _ = fs::remove_file(format!("{}-shm", db_path.to_string_lossy()));
    fs::rename(&tmp_path, &db_path).map_err(|e| AppError::Io {
        context: format!("原子替换 Catalog SQLite {}", db_path.display()),
        source: e,
    })?;

    Ok(json!({
        "enabled": true,
        "rebuilt": true,
        "projection_version": PROJECTION_VERSION,
        "db_path": db_path,
        "libraries": lib_count,
        "deliveries": del_count,
        "revisions": rev_count,
        "checks": check_count,
        "formal_snapshots": formal_snap_count,
        "formal_assets": formal_asset_count,
    }))
}

pub async fn query_libraries_async(
    work: &Path,
    vendor: Option<&str>,
    ip_type: Option<&str>,
) -> Result<Vec<Value>> {
    let db_path = catalog_db_path(work);
    if !db_path.is_file() {
        return Err(AppError::Invalid("Catalog SQLite 尚未构建，请先运行 catalog-rebuild".into()));
    }
    let pool = open_sqlite_pool(&db_path, false).await?;
    let mut qb = sqlx::QueryBuilder::new(
        "SELECT vendor, library, ip_type, delivery_count, formal_count, revision_count, \
         latest_revision, accepted_revision, index_status, latest_check_quality \
         FROM libraries WHERE 1=1",
    );
    if let Some(v) = vendor {
        qb.push(" AND vendor = ");
        qb.push_bind(v);
    }
    if let Some(t) = ip_type {
        qb.push(" AND ip_type = ");
        qb.push_bind(t);
    }
    qb.push(" ORDER BY vendor, library");

    let rows = qb
        .build()
        .fetch_all(&pool)
        .await
        .map_err(|e| AppError::Invalid(format!("查询 libraries 失败: {e}")))?;

    let mut out = Vec::with_capacity(rows.len());
    for r in rows {
        out.push(json!({
            "vendor": r.try_get::<String, _>("vendor").unwrap_or_default(),
            "library": r.try_get::<String, _>("library").unwrap_or_default(),
            "ip_type": r.try_get::<Option<String>, _>("ip_type").ok().flatten(),
            "delivery_count": r.try_get::<i64, _>("delivery_count").unwrap_or(0),
            "formal_count": r.try_get::<i64, _>("formal_count").unwrap_or(0),
            "revision_count": r.try_get::<i64, _>("revision_count").unwrap_or(0),
            "latest_revision": r.try_get::<Option<String>, _>("latest_revision").ok().flatten(),
            "accepted_revision": r.try_get::<Option<String>, _>("accepted_revision").ok().flatten(),
            "index_status": r.try_get::<String, _>("index_status").unwrap_or_default(),
            "latest_check_quality": r.try_get::<Option<String>, _>("latest_check_quality").ok().flatten(),
        }));
    }
    pool.close().await;
    Ok(out)
}

/// Synchronous wrapper for CLI callers using a lightweight current-thread Tokio runtime.
pub fn rebuild_catalog(work: &Path) -> Result<Value> {
    let rt = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(|e| AppError::Invalid(format!("创建 Tokio 运行时失败: {e}")))?;
    rt.block_on(rebuild_catalog_async(work))
}

pub fn query_libraries(
    work: &Path,
    vendor: Option<&str>,
    ip_type: Option<&str>,
) -> Result<Vec<Value>> {
    let rt = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(|e| AppError::Invalid(format!("创建 Tokio 运行时失败: {e}")))?;
    rt.block_on(query_libraries_async(work, vendor, ip_type))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;
    use tempfile::TempDir;

    #[test]
    fn catalog_reads_strict_v1_summary_and_respects_latest_check_pointer() {
        let tmp = TempDir::new().unwrap();
        let work = tmp.path();
        let lib_dir = work.join("libraries").join("V").join("L");
        let log_dir = lib_dir.join("log");
        let eff_dir = lib_dir.join("effective");
        fs::create_dir_all(&log_dir).unwrap();
        fs::create_dir_all(&eff_dir).unwrap();
        fs::write(
            eff_dir.join("rev_0001.json"),
            r#"{"revision":"rev_0001","members":{}}"#,
        )
        .unwrap();
        fs::write(
            eff_dir.join("rev_0002.json"),
            r#"{"revision":"rev_0002","members":{}}"#,
        )
        .unwrap();

        // Latest revision rev_0002 PASS report (strict v1: no summary.verdict, no summary.fail)
        let latest_report = json!({
            "schema": "check_result.path.v1",
            "revision": "rev_0002",
            "run_at": "2026-12-27T10:00:00Z",
            "state": "COMPLETE",
            "checks": [{"check_id": "lef_vs_liberty_pin_consistency", "result": "PASS", "coverage": "FULL"}],
            "summary": {
                "failed_checks": 0,
                "inconclusive_checks": 0,
                "failed_files": 0,
                "files_with_new_source": 0,
                "files_with_confirmed_content_change": 0
            }
        });
        let latest_file = log_dir.join("check_20261227_100000_rev_0002.json");
        fs::write(&latest_file, serde_json::to_string_pretty(&latest_report).unwrap()).unwrap();
        symlink("check_20261227_100000_rev_0002.json", log_dir.join("latest_check.json")).unwrap();

        // Historical revision rev_0001 rerun LATER with FAIL (strict v1)
        let old_rev_rerun = json!({
            "schema": "check_result.path.v1",
            "revision": "rev_0001",
            "run_at": "2026-12-27T11:00:00Z",
            "state": "COMPLETE",
            "checks": [
                {"check_id": "c1", "result": "FAIL", "coverage": "FULL"},
                {"check_id": "c2", "result": "FAIL", "coverage": "FULL"},
                {"check_id": "c3", "result": "INCONCLUSIVE", "coverage": "PARTIAL"}
            ],
            "summary": {
                "failed_checks": 2,
                "inconclusive_checks": 1,
                "failed_files": 0,
                "files_with_new_source": 0,
                "files_with_confirmed_content_change": 0
            }
        });
        fs::write(
            log_dir.join("check_20261227_110000_rev_0001.json"),
            serde_json::to_string_pretty(&old_rev_rerun).unwrap(),
        )
        .unwrap();

        let res = rebuild_catalog(work).unwrap();
        assert_eq!(res["rebuilt"], true);
        assert_eq!(res["checks"], 2);

        // Library latest_check_quality MUST follow latest_check.json (PASS), NOT be overwritten by rev_0001 rerun!
        let libs = query_libraries(work, Some("V"), None).unwrap();
        assert_eq!(libs.len(), 1);
        assert_eq!(libs[0]["latest_check_quality"], "PASS");

        // Verify checks table captured exact strict v1 failed_checks=2 and inconclusive_checks=1 for rev_0001
        let rt = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .unwrap();
        rt.block_on(async {
            let pool = open_sqlite_pool(&catalog_db_path(work), false).await.unwrap();
            let row = sqlx::query(
                "SELECT quality_code, failed_checks, inconclusive_checks FROM checks WHERE revision = 'rev_0001'",
            )
            .fetch_one(&pool)
            .await
            .unwrap();
            assert_eq!(row.try_get::<String, _>("quality_code").unwrap(), "FAIL");
            assert_eq!(row.try_get::<i64, _>("failed_checks").unwrap(), 2);
            assert_eq!(row.try_get::<i64, _>("inconclusive_checks").unwrap(), 1);
            pool.close().await;
        });
    }
}
