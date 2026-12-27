//! Content-addressed `facts/fact_ca_<VIEW>_<hash16>.json.gz` pool storage with
//! disk-staged atomic commits and RAM-saving `InterfaceSummary` projection.

use std::fs::{self, OpenOptions};
use std::io::{Read, Write};
use std::os::unix::fs::PermissionsExt;
use std::path::{Component, Path, PathBuf};

use flate2::Compression;
use flate2::read::MultiGzDecoder;
use flate2::write::GzEncoder;
use qor_versions::{CanonicalMode, is_symlink, sha256_hex, to_canonical_json};
use serde_json::{Map, Value, json};

use crate::error::{AppError, Result};

/// Compute deterministic content-addressed pool relative path `facts/fact_ca_<VIEW>_<hash16>.json.gz`.
pub fn pool_rel_path(view: &str, raw_sha256: &str, parser_sig: &str) -> String {
    let vu = view.trim().to_uppercase();
    let key_input = format!("{vu}|{raw_sha256}|{parser_sig}");
    let h16 = &sha256_hex(key_input.as_bytes())[..16];
    format!("facts/fact_ca_{vu}_{h16}.json.gz")
}

pub fn resolve_pool_target(folder: &Path, pool_rel: &str) -> Result<PathBuf> {
    let p = Path::new(pool_rel);
    if pool_rel.is_empty()
        || p.is_absolute()
        || p.components().any(|c| matches!(c, Component::ParentDir))
    {
        return Err(AppError::Invalid("事实共享池路径无效".into()));
    }
    let facts_dir = folder.join("facts");
    if is_symlink(&facts_dir) {
        return Err(AppError::Invalid("事实共享池目录不能为软链接".into()));
    }
    let target = folder.join(p);
    if is_symlink(&target) || !target.is_file() {
        return Err(AppError::Invalid("事实共享池文件不存在或越界".into()));
    }
    let can_folder = fs::canonicalize(folder).map_err(|e| AppError::Io {
        context: format!("规范化库目录 {}", folder.display()),
        source: e,
    })?;
    let can_target = fs::canonicalize(&target).map_err(|e| AppError::Io {
        context: format!("规范化共享池路径 {}", target.display()),
        source: e,
    })?;
    if !can_target.starts_with(&can_folder) {
        return Err(AppError::Invalid("事实共享池文件不存在或越界".into()));
    }
    Ok(target)
}

/// Compress and stage a pool blob to a hidden temp file inside `facts/` immediately
/// so full JSON ASTs do not accumulate in RAM during parallel parsing.
pub fn stage_pool_blob(final_path: &Path, payload: &Value) -> Result<Option<PathBuf>> {
    stage_pool_blob_with_replace(final_path, payload, false)
}

/// Same as `stage_pool_blob`, with explicit `replace_existing` for corrupt-pool recovery.
pub fn stage_pool_blob_with_replace(
    final_path: &Path,
    payload: &Value,
    replace_existing: bool,
) -> Result<Option<PathBuf>> {
    if is_symlink(final_path) {
        return Err(AppError::Invalid("事实共享池文件不能为软链接".into()));
    }
    if final_path.is_file() && !replace_existing {
        return Ok(None);
    }
    let parent = final_path
        .parent()
        .ok_or_else(|| AppError::Invalid("共享池路径缺少父目录".into()))?;
    fs::create_dir_all(parent).map_err(|e| AppError::Io {
        context: format!("创建共享池目录 {}", parent.display()),
        source: e,
    })?;

    let json_text = to_canonical_json(payload, CanonicalMode::CompactUtf8);
    let mut encoder = GzEncoder::new(Vec::with_capacity(json_text.len() / 3), Compression::default());
    encoder
        .write_all(json_text.as_bytes())
        .map_err(|e| AppError::Io {
            context: format!("压缩共享池 {}", final_path.display()),
            source: e,
        })?;
    let blob = encoder.finish().map_err(|e| AppError::Io {
        context: format!("完成压缩共享池 {}", final_path.display()),
        source: e,
    })?;

    let fname = final_path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("fact");
    let tmp = parent.join(format!(
        ".{fname}.{}.staging.tmp",
        uuid::Uuid::new_v4().simple()
    ));

    let write_res = (|| -> std::io::Result<()> {
        let mut f = OpenOptions::new().create_new(true).write(true).open(&tmp)?;
        f.set_permissions(fs::Permissions::from_mode(0o644))?;
        f.write_all(&blob)?;
        f.flush()?;
        f.sync_all()?;
        Ok(())
    })();

    if let Err(e) = write_res {
        let _ = fs::remove_file(&tmp);
        return Err(AppError::Io {
            context: format!("暂存共享池文件 {}", tmp.display()),
            source: e,
        });
    }
    Ok(Some(tmp))
}

/// Atomically publish a disk-staged pool blob under `lock_dir(folder)`, or discard if already present.
pub fn commit_staged_pool_blob(staged: Option<&Path>, final_path: &Path) -> Result<()> {
    commit_staged_pool_blob_with_replace(staged, final_path, false)
}

/// Same as `commit_staged_pool_blob`, allowing atomic replacement when recovering from a corrupt blob.
pub fn commit_staged_pool_blob_with_replace(
    staged: Option<&Path>,
    final_path: &Path,
    replace_existing: bool,
) -> Result<()> {
    if is_symlink(final_path) {
        return Err(AppError::Invalid("事实共享池文件不能为软链接".into()));
    }
    let Some(staged_path) = staged else {
        return Ok(());
    };
    if final_path.is_file() && !replace_existing {
        let _ = fs::remove_file(staged_path);
        return Ok(());
    }
    if staged_path.is_file() {
        fs::rename(staged_path, final_path).map_err(|e| AppError::Io {
            context: format!("发布共享池文件 {}", final_path.display()),
            source: e,
        })?;
    }
    Ok(())
}

pub fn read_pool(folder: &Path, pool_rel: &str) -> Result<Value> {
    let target = resolve_pool_target(folder, pool_rel)?;
    let raw = fs::read(&target).map_err(|e| AppError::Io {
        context: format!("读取共享池 {}", target.display()),
        source: e,
    })?;
    let mut decoder = MultiGzDecoder::new(&raw[..]);
    let mut text = String::new();
    decoder.read_to_string(&mut text).map_err(|e| {
        AppError::Invalid(format!("Facts 共享池文件损坏: {pool_rel}: {e}"))
    })?;
    serde_json::from_str(&text).map_err(|e| AppError::Json {
        context: format!("解析共享池 JSON {pool_rel}"),
        source: e,
    })
}

/// Strip heavy Liberty timing LUTs and power tables from an in-memory fact value when a plugin
/// only requires `DataRequirement::InterfaceSummary` (cuts RAM usage by 10x–30x on large `.lib`s!).
pub fn project_interface_summary(fact: &Value) -> Value {
    if fact.get("view").and_then(Value::as_str) != Some("LIBERTY") {
        return fact.clone();
    }
    let Some(obj) = fact.as_object() else {
        return fact.clone();
    };
    let mut out = obj.clone();
    if let Some(objects) = obj.get("objects").and_then(Value::as_object) {
        let mut slim_objs = Map::new();
        if let Some(ocs) = objects.get("operating_conditions") {
            slim_objs.insert("operating_conditions".into(), ocs.clone());
        }
        if let Some(cells) = objects.get("cells").and_then(Value::as_array) {
            let slim_cells: Vec<Value> = cells
                .iter()
                .map(|c| {
                    let mut cm = Map::new();
                    if let Some(n) = c.get("name") {
                        cm.insert("name".into(), n.clone());
                    }
                    if let Some(pgs) = c.get("pg_pins") {
                        cm.insert("pg_pins".into(), pgs.clone());
                    }
                    if let Some(pins) = c.get("pins").and_then(Value::as_array) {
                        let slim_pins: Vec<Value> = pins
                            .iter()
                            .map(|p| {
                                json!({
                                    "name": p.get("name").cloned().unwrap_or(Value::Null),
                                    "direction": p.get("direction").cloned().unwrap_or(Value::Null),
                                })
                            })
                            .collect();
                        cm.insert("pins".into(), Value::Array(slim_pins));
                    }
                    Value::Object(cm)
                })
                .collect();
            slim_objs.insert("cells".into(), Value::Array(slim_cells));
        }
        out.insert("objects".into(), Value::Object(slim_objs));
    }
    Value::Object(out)
}
