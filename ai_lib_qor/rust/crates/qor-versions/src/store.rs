//! Local filesystem store primitives:
//! - POSIX `flock` via `fs2` with runtime-enforced lock ordering (library lock before work root lock,
//!   lexicographical multi-library order, non-reentrant deadlock prevention)
//! - Same-directory atomic writes (`tempfile`) with explicit Unix permissions (`0o644` default,
//!   customizable to `0o600` for secrets) and parent directory `fsync`
//! - Atomic immutable creation (`hard_link`, never overwrites history)
//! - Atomic relative symlink replacement
//! - Linux `/proc/<pid>/stat` process start-ticks liveness guard against PID reuse
//! - Stat-keyed cached JSON reader & Draft 2020-12 JSON Schema validator (`jsonschema`)

use std::cell::RefCell;
use std::collections::HashMap;
use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::path::{Component, Path, PathBuf};
use std::sync::{Arc, Mutex};

use chrono::{SecondsFormat, Utc};
use fs2::FileExt;
use jsonschema::Validator;
use once_cell::sync::Lazy;
use serde_json::Value;
use tempfile::Builder as TempFileBuilder;

use crate::canonical::{CanonicalMode, to_canonical_json};
use crate::error::{Result, VersionsError};

const DEFAULT_FILE_MODE: u32 = 0o644;
const READ_CACHE_MAX: usize = 8192;
const INDEX_READ_CACHE_MAX: usize = 64;

thread_local! {
    static HELD_LOCKS: RefCell<Vec<PathBuf>> = const { RefCell::new(Vec::new()) };
}

/// UTC ISO-8601 timestamp with second precision, matching `versions/store.py:now()`.
pub fn now_iso_utc() -> String {
    Utc::now().to_rfc3339_opts(SecondsFormat::Secs, false)
}

/// UTC ISO-8601 timestamp ending in `Z`, matching `sources/timestamps.py:utc_text()`.
pub fn now_utc_z() -> String {
    Utc::now().to_rfc3339_opts(SecondsFormat::Secs, true)
}

/// RAII POSIX exclusive directory lock on `<root>/.versions.lock` with runtime lock-order checks.
///
/// IMPORTANT for async code: NEVER acquire or hold `DirLock` across `.await` points!
/// Always wrap locked operations in `tokio::task::spawn_blocking`.
pub struct DirLock {
    file: File,
    resolved: PathBuf,
}

impl Drop for DirLock {
    fn drop(&mut self) {
        HELD_LOCKS.with(|stack| {
            let mut held = stack.borrow_mut();
            if let Some(pos) = held.iter().rposition(|p| p == &self.resolved) {
                held.remove(pos);
            }
        });
        let _ = self.file.unlock();
    }
}

fn check_lock_order(resolved: &Path) -> Result<()> {
    HELD_LOCKS.with(|stack| {
        let held = stack.borrow();
        for prev in held.iter() {
            if prev == resolved {
                return Err(VersionsError::LockViolation(format!(
                    "检测到同线程重复获取同一锁（不可重入，防止自死锁）: {}",
                    resolved.display()
                )));
            }
            if resolved.starts_with(prev) {
                return Err(VersionsError::LockViolation(format!(
                    "违反锁序规范：禁止在持有外层目录锁 {} 期间获取内层库目录锁 {}（必须先库锁、后工作区根锁）",
                    prev.display(),
                    resolved.display()
                )));
            }
            if !prev.starts_with(resolved) && resolved.to_string_lossy() < prev.to_string_lossy() {
                return Err(VersionsError::LockViolation(format!(
                    "违反同级多库锁序规范：必须按路径字典序依次加锁（已持有 {}，尝试获取 {}）",
                    prev.display(),
                    resolved.display()
                )));
            }
        }
        Ok(())
    })
}

pub fn lock_dir(root: &Path) -> Result<DirLock> {
    if is_symlink(root) {
        return Err(VersionsError::InvalidInput("锁目录不能为符号链接".into()));
    }
    fs::create_dir_all(root).map_err(|e| VersionsError::Io {
        context: format!("创建锁目录 {}", root.display()),
        source: e,
    })?;
    let resolved = fs::canonicalize(root).map_err(|e| VersionsError::Io {
        context: format!("规范化锁目录 {}", root.display()),
        source: e,
    })?;
    check_lock_order(&resolved)?;

    let lockfile = root.join(".versions.lock");
    if is_symlink(&lockfile) {
        return Err(VersionsError::InvalidInput("锁文件不能为软链接".into()));
    }
    let file = OpenOptions::new()
        .create(true)
        .read(true)
        .append(true)
        .open(&lockfile)
        .map_err(|e| VersionsError::Io {
            context: format!("打开锁文件 {}", lockfile.display()),
            source: e,
        })?;
    file.lock_exclusive().map_err(|e| VersionsError::Io {
        context: format!("获取排他文件锁 {}", lockfile.display()),
        source: e,
    })?;
    HELD_LOCKS.with(|stack| stack.borrow_mut().push(resolved.clone()));
    Ok(DirLock { file, resolved })
}

pub fn is_symlink(path: &Path) -> bool {
    fs::symlink_metadata(path)
        .map(|m| m.file_type().is_symlink())
        .unwrap_or(false)
}

/// Write raw bytes atomically inside `path.parent()`.
///
/// - When `immutable` is true, uses POSIX `hard_link` so existing history is NEVER overwritten.
/// - Applies explicit Unix mode (default `0o644` so team members / portals can read outputs,
///   avoiding `tempfile`'s `0o600` default; pass `Some(0o600)` for secret configs).
/// - Calls `sync_all()` on both file and parent directory.
pub fn write_bytes_atomic(
    path: &Path,
    data: &[u8],
    immutable: bool,
    mode: Option<u32>,
) -> Result<()> {
    let parent = path.parent().ok_or_else(|| {
        VersionsError::InvalidInput(format!("路径缺少父目录: {}", path.display()))
    })?;
    fs::create_dir_all(parent).map_err(|e| VersionsError::Io {
        context: format!("创建父目录 {}", parent.display()),
        source: e,
    })?;

    let mut tmp = TempFileBuilder::new()
        .prefix(".tmp-")
        .tempfile_in(parent)
        .map_err(|e| VersionsError::Io {
            context: format!("在 {} 创建临时文件", parent.display()),
            source: e,
        })?;

    let file_mode = mode.unwrap_or(DEFAULT_FILE_MODE);
    tmp.as_file()
        .set_permissions(fs::Permissions::from_mode(file_mode))
        .map_err(|e| VersionsError::Io {
            context: format!("设置临时文件权限 {:o}", file_mode),
            source: e,
        })?;
    tmp.write_all(data).map_err(|e| VersionsError::Io {
        context: format!("写入临时文件 {}", path.display()),
        source: e,
    })?;
    tmp.flush().map_err(|e| VersionsError::Io {
        context: format!("刷新临时文件 {}", path.display()),
        source: e,
    })?;
    tmp.as_file().sync_all().map_err(|e| VersionsError::Io {
        context: format!("fsync 临时文件 {}", path.display()),
        source: e,
    })?;

    if immutable {
        // Atomic create via hard_link: fails with AlreadyExists instead of overwriting history.
        match fs::hard_link(tmp.path(), path) {
            Ok(()) => {
                // Drop tmp automatically removes the temporary link.
                drop(tmp);
            }
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {
                return Err(VersionsError::ImmutableExists(path.display().to_string()));
            }
            Err(e) => {
                return Err(VersionsError::Io {
                    context: format!("不可变原子落盘 {}", path.display()),
                    source: e,
                });
            }
        }
    } else {
        tmp.persist(path).map_err(|e| VersionsError::Io {
            context: format!("原子替换 {}", path.display()),
            source: e.error,
        })?;
    }

    if let Ok(dir) = File::open(parent) {
        let _ = dir.sync_all();
    }
    Ok(())
}

/// Write a pretty-printed UTF-8 JSON document (`indent=2` + trailing `\n`) atomically.
pub fn write_json_atomic(path: &Path, value: &Value, immutable: bool) -> Result<()> {
    let payload = to_canonical_json(value, CanonicalMode::PrettyUtf8);
    write_bytes_atomic(path, payload.as_bytes(), immutable, None)
}

/// Write a pretty-printed UTF-8 JSON document atomically with explicit Unix file mode (e.g. `0o600`).
pub fn write_json_atomic_with_mode(
    path: &Path,
    value: &Value,
    immutable: bool,
    mode: u32,
) -> Result<()> {
    let payload = to_canonical_json(value, CanonicalMode::PrettyUtf8);
    write_bytes_atomic(path, payload.as_bytes(), immutable, Some(mode))
}

/// Atomically create or replace a relative symlink inside `folder` (matching `root_inventory.py:update_pointer`).
pub fn update_pointer(folder: &Path, name: &str, target: &str) -> Result<()> {
    let pointer = folder.join(name);
    if fs::symlink_metadata(&pointer).is_ok() && !is_symlink(&pointer) {
        return Err(VersionsError::InvalidInput(format!(
            "拒绝覆盖非软链接指针: {}",
            pointer.display()
        )));
    }
    let target_path = Path::new(target);
    let comps: Vec<Component<'_>> = target_path.components().collect();
    if target_path.is_absolute()
        || comps.iter().any(|c| matches!(c, Component::ParentDir))
        || comps.len() > 2
        || (comps.len() == 2
            && !matches!(
                comps[0].as_os_str().to_str(),
                Some("delivery" | "formal" | "effective" | "log")
            ))
    {
        return Err(VersionsError::InvalidInput("指针目标必须在本库目录".into()));
    }
    if comps.len() == 2 && is_symlink(&folder.join(comps[0].as_os_str())) {
        return Err(VersionsError::InvalidInput("指针目录不能为软链接".into()));
    }
    let resolved_target = folder.join(target_path);
    if !resolved_target.is_file() || is_symlink(&resolved_target) {
        return Err(VersionsError::InvalidInput("指针目标无效".into()));
    }
    if is_symlink(&pointer)
        && let Ok(existing) = fs::read_link(&pointer)
        && existing == target_path
    {
        return Ok(());
    }
    let tmp = folder.join(format!(".pointer_{}", uuid::Uuid::new_v4().simple()));
    std::os::unix::fs::symlink(target_path, &tmp).map_err(|e| VersionsError::Io {
        context: format!("创建临时软链 {}", tmp.display()),
        source: e,
    })?;
    if let Err(e) = fs::rename(&tmp, &pointer) {
        let _ = fs::remove_file(&tmp);
        return Err(VersionsError::Io {
            context: format!("原子更新软链 {}", pointer.display()),
            source: e,
        });
    }
    Ok(())
}

/// Read Linux `/proc/<pid>/stat` process start ticks (field 22) to guard against PID reuse.
pub fn pid_start_ticks(pid: u32) -> Option<u64> {
    let raw = fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
    let rparen = raw.rfind(')')?;
    let fields: Vec<&str> = raw[rparen + 2..].split_whitespace().collect();
    // Field 22 in /proc/<pid>/stat is index 19 after ") " (fields start at field 3: state)
    fields.get(19)?.parse::<u64>().ok()
}

/// Check local Linux PID liveness and optional start-ticks match without external crates.
pub fn pid_alive(pid: u32, expected_start_ticks: Option<u64>) -> bool {
    if pid == 0 {
        return false;
    }
    let proc_dir = PathBuf::from(format!("/proc/{pid}"));
    if !proc_dir.exists() {
        return false;
    }
    if let Some(expected) = expected_start_ticks
        && let Some(actual) = pid_start_ticks(pid)
        && actual != expected
    {
        return false;
    }
    true
}

// ---------------------------------------------------------------------------
// Schema Resolution, Validation Cache, and Stat-Verified JSON Read Cache
// ---------------------------------------------------------------------------

#[derive(Clone, Debug, Hash, PartialEq, Eq)]
struct SchemaStamp {
    path: PathBuf,
    mtime_ns: i128,
    size: u64,
}

static VALIDATOR_CACHE: Lazy<Mutex<HashMap<SchemaStamp, Arc<Validator>>>> =
    Lazy::new(|| Mutex::new(HashMap::new()));

#[derive(Clone, Debug, Hash, PartialEq, Eq)]
struct ReadCacheKey {
    canonical_path: PathBuf,
    mtime_ns: i128,
    ctime_ns: i128,
    size: u64,
    ino: u64,
    schema: Option<String>,
    schema_stamp: Option<SchemaStamp>,
}

struct ReadCache {
    general: HashMap<ReadCacheKey, std::result::Result<Arc<Value>, String>>,
    index: HashMap<ReadCacheKey, std::result::Result<Arc<Value>, String>>,
}

static READ_CACHE: Lazy<Mutex<ReadCache>> = Lazy::new(|| {
    Mutex::new(ReadCache {
        general: HashMap::new(),
        index: HashMap::new(),
    })
});

pub fn resolve_schema_path(name: &str) -> Result<PathBuf> {
    let filename = format!("{name}.schema.json");
    if let Ok(dir) = std::env::var("AI_LIB_QOR_SCHEMAS_DIR")
        && !dir.trim().is_empty()
    {
        let p = PathBuf::from(dir.trim()).join(&filename);
        if p.is_file() {
            return Ok(p);
        }
    }
    // Check relative to current working directory (`schemas/` or `../schemas/`)
    for rel in ["schemas", "../schemas", "../../schemas"] {
        let p = PathBuf::from(rel).join(&filename);
        if p.is_file() {
            return Ok(p);
        }
    }
    // Check compile-time repo root (`rust/crates/qor-versions` -> `../../../schemas`)
    let manifest_dir = Path::new(env!("CARGO_MANIFEST_DIR"));
    let repo_schemas = manifest_dir
        .join("..")
        .join("..")
        .join("..")
        .join("schemas")
        .join(&filename);
    if repo_schemas.is_file() {
        return Ok(repo_schemas);
    }
    Err(VersionsError::SchemaValidation(format!(
        "未找到 Schema 文件 {filename}（可设置 AI_LIB_QOR_SCHEMAS_DIR）"
    )))
}

fn schema_stamp(name: &str) -> Result<SchemaStamp> {
    let path = resolve_schema_path(name)?;
    let meta = fs::metadata(&path).map_err(|e| VersionsError::Io {
        context: format!("读取 Schema 元数据 {}", path.display()),
        source: e,
    })?;
    let mtime_ns = (meta.mtime() as i128) * 1_000_000_000 + (meta.mtime_nsec() as i128);
    Ok(SchemaStamp {
        path,
        mtime_ns,
        size: meta.size(),
    })
}

fn compiled_validator(stamp: &SchemaStamp) -> Result<Arc<Validator>> {
    {
        let cache = VALIDATOR_CACHE.lock().unwrap();
        if let Some(v) = cache.get(stamp) {
            return Ok(Arc::clone(v));
        }
    }
    let raw = fs::read_to_string(&stamp.path).map_err(|e| VersionsError::Io {
        context: format!("读取 Schema {}", stamp.path.display()),
        source: e,
    })?;
    let schema_json: Value = serde_json::from_str(&raw).map_err(|e| VersionsError::Json {
        context: format!("解析 Schema {}", stamp.path.display()),
        source: e,
    })?;
    let validator = jsonschema::draft202012::new(&schema_json).map_err(|e| {
        VersionsError::SchemaValidation(format!("编译 Schema {} 失败: {e}", stamp.path.display()))
    })?;
    let arc = Arc::new(validator);
    let mut cache = VALIDATOR_CACHE.lock().unwrap();
    if cache.len() >= 64 {
        cache.clear();
    }
    cache.insert(stamp.clone(), Arc::clone(&arc));
    Ok(arc)
}

/// Validate a JSON value against `<name>.schema.json` (Draft 2020-12).
pub fn validate_schema(data: &Value, name: &str) -> Result<()> {
    let stamp = schema_stamp(name)?;
    let validator = compiled_validator(&stamp)?;
    let mut errors: Vec<(String, String)> = validator
        .iter_errors(data)
        .map(|err| {
            let loc = err.instance_path.to_string();
            let dotted = loc.trim_start_matches('/').replace('/', ".");
            (dotted, err.to_string())
        })
        .collect();
    if !errors.is_empty() {
        errors.sort_by(|a, b| a.0.cmp(&b.0));
        let (path_txt, msg) = &errors[0];
        let loc = if path_txt.is_empty() {
            String::new()
        } else {
            format!(" ({path_txt})")
        };
        return Err(VersionsError::SchemaValidation(format!(
            "{name} Schema 校验失败{loc}: {msg}"
        )));
    }
    Ok(())
}

/// Thread-safe stat + schema-verified JSON read cache returning shared read-only `Arc<Value>`.
pub fn read_json_readonly(path: &Path, schema: Option<&str>) -> Result<Arc<Value>> {
    let canonical = fs::canonicalize(path).map_err(|e| VersionsError::Io {
        context: format!("规范化读取路径 {}", path.display()),
        source: e,
    })?;
    let meta = fs::metadata(&canonical).map_err(|e| VersionsError::Io {
        context: format!("读取文件元数据 {}", canonical.display()),
        source: e,
    })?;
    let mtime_ns = (meta.mtime() as i128) * 1_000_000_000 + (meta.mtime_nsec() as i128);
    let ctime_ns = (meta.ctime() as i128) * 1_000_000_000 + (meta.ctime_nsec() as i128);
    let s_stamp = match schema {
        Some(name) => Some(schema_stamp(name)?),
        None => None,
    };
    let is_index = schema == Some("file_index_path");
    let key = ReadCacheKey {
        canonical_path: canonical.clone(),
        mtime_ns,
        ctime_ns,
        size: meta.size(),
        ino: meta.ino(),
        schema: schema.map(ToString::to_string),
        schema_stamp: s_stamp,
    };

    {
        let cache = READ_CACHE.lock().unwrap();
        let bucket = if is_index { &cache.index } else { &cache.general };
        if let Some(hit) = bucket.get(&key) {
            return match hit {
                Ok(v) => Ok(Arc::clone(v)),
                Err(msg) => Err(VersionsError::SchemaValidation(msg.clone())),
            };
        }
    }

    let raw = fs::read_to_string(&canonical).map_err(|e| VersionsError::Io {
        context: format!("读取 JSON {}", canonical.display()),
        source: e,
    })?;
    let parsed: Value = serde_json::from_str(&raw).map_err(|e| VersionsError::Json {
        context: format!("解析 JSON {}", canonical.display()),
        source: e,
    })?;

    let validated = match schema {
        Some(name) => match validate_schema(&parsed, name) {
            Ok(()) => Ok(Arc::new(parsed)),
            Err(VersionsError::SchemaValidation(msg)) => Err(msg),
            Err(other) => return Err(other),
        },
        None => Ok(Arc::new(parsed)),
    };

    {
        let mut cache = READ_CACHE.lock().unwrap();
        let (bucket, limit) = if is_index {
            (&mut cache.index, INDEX_READ_CACHE_MAX)
        } else {
            (&mut cache.general, READ_CACHE_MAX)
        };
        if bucket.len() >= limit {
            bucket.clear();
        }
        bucket.insert(key, validated.clone());
    }

    match validated {
        Ok(v) => Ok(v),
        Err(msg) => Err(VersionsError::SchemaValidation(msg)),
    }
}

/// Owned clone of a schema-validated JSON document (matching Python `read_json`).
pub fn read_json(path: &Path, schema: &str) -> Result<Value> {
    let arc = read_json_readonly(path, Some(schema))?;
    Ok((*arc).clone())
}
