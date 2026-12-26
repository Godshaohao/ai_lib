//! Pure Layer 1 inventory for RAW and Formal roots (`inventory_sources`),
//! matching `src/ai_lib_qor/sources/root_inventory.py`.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::os::unix::fs::MetadataExt;
use std::path::{Component, Path, PathBuf};

use once_cell::sync::Lazy;
use qor_versions::{
    CancelToken, CanonicalMode, ProgressSink, canonical_sha256_hex, check_cancel, emit_progress,
    is_symlink, lock_dir, read_json_readonly, sha1_hex, to_canonical_json, update_pointer,
    write_json_atomic,
};
use regex::Regex;
use serde_json::{Map, Value, json};

use crate::config_reader::{
    formal_exclusion_paths, load_work_config, raw_root_values, read_registration_times,
};
use crate::error::{Result, SourcesError};
use crate::fnmatch::fnmatch;
use crate::formal_inventory::{
    FormalIssue, FormalStats, RawLookupRecord, formal_issue_scopes, formal_link_cache_path,
    formal_snapshot_touches_issue, inventory_formal, is_version_directory, load_formal_link_cache,
};
use crate::layout::{archive_files, is_safe_name, library_folder, log_file, next_filename, storage_dir};
use crate::minimal_delivery::{
    directory_mtime, is_delivery_minimal, natural_version_key, order_deliveries, version_date,
};
use crate::raw_paths::{
    RawObservation, format_tsv_row, read_raw_observations, resolve_source, source_directories,
};
use crate::timestamps::{parse_instant, utc_text, utc_text_from_str};

pub const VIEW_EXTENSIONS_VERSION: &str = "1.0";

static VIEW_TOKEN_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"^[A-Z][A-Z0-9_]{1,31}$").unwrap());
static NL_VER_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"(?i)NL[\d._-]+").unwrap());
static SAFE_VER_TOK_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"[^A-Za-z0-9_.-]+").unwrap());

pub fn default_view_extensions() -> BTreeMap<String, String> {
    [
        (".lef", "LEF"),
        (".lib", "LIBERTY"),
        (".gds", "GDS"),
        (".oas", "OASIS"),
        (".oasis", "OASIS"),
        (".sp", "SPICE"),
        (".spice", "SPICE"),
        (".cdl", "CDL"),
        (".v", "VERILOG"),
        (".sv", "VERILOG"),
        (".sdc", "SDC"),
        (".db", "DB"),
        (".spef", "SPEF"),
        (".upf", "UPF"),
        (".cpf", "CPF"),
        (".pdf", "DOC"),
        (".txt", "DOC"),
        (".md", "DOC"),
        (".xlsx", "DOC"),
        (".xls", "DOC"),
    ]
    .into_iter()
    .map(|(k, v)| (k.to_string(), v.to_string()))
    .collect()
}

pub fn effective_view_extensions(
    extra: Option<&BTreeMap<String, String>>,
) -> BTreeMap<String, String> {
    let mut merged = default_view_extensions();
    if let Some(ex) = extra {
        for (k, v) in ex {
            merged.insert(k.to_lowercase(), v.trim().to_uppercase());
        }
    }
    merged
}

pub fn classify_view(rel_path: &str, extra_extensions: Option<&BTreeMap<String, String>>) -> String {
    let lower = rel_path.to_lowercase();
    let stripped = lower.strip_suffix(".gz").unwrap_or(&lower);
    let ext = Path::new(stripped)
        .extension()
        .and_then(|s| s.to_str())
        .map(|s| format!(".{s}"))
        .unwrap_or_default();
    if let Some(ex) = extra_extensions
        && let Some(v) = ex.get(&ext)
    {
        return v.clone();
    }
    let defaults = default_view_extensions();
    defaults
        .get(&ext)
        .cloned()
        .unwrap_or_else(|| "OTHER".to_string())
}

pub fn infer_nl_version(root: &Path) -> Result<String> {
    let name = root
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or_default();
    let Some(m) = NL_VER_RE.find(name) else {
        return Err(SourcesError::Invalid(
            "无法从 NL 目录名识别版本，请使用 --nl-version".into(),
        ));
    };
    Ok(m.as_str().replace(['_', '-'], ".").to_uppercase())
}

fn matches_ignore(name: &str, rel: &str, patterns: &[String]) -> bool {
    patterns
        .iter()
        .any(|pat| fnmatch(name, pat) || fnmatch(rel, pat))
}

fn load_work_inventory_options(out: &Path) -> (Option<Vec<String>>, BTreeMap<String, String>) {
    let mut ignore_patterns = None;
    let mut extra_extensions = BTreeMap::new();
    let cfg_path = out.join("path_sources.json");
    if cfg_path.is_file()
        && !is_symlink(&cfg_path)
        && let Ok(raw) = fs::read_to_string(&cfg_path)
        && let Ok(Value::Object(cfg)) = serde_json::from_str::<Value>(&raw)
    {
        if let Some(Value::Array(arr)) = cfg.get("ignore_patterns") {
            let pats: Vec<String> = arr
                .iter()
                .filter_map(|x| x.as_str())
                .filter(|s| !s.trim().is_empty())
                .map(ToString::to_string)
                .collect();
            ignore_patterns = Some(pats);
        }
        if let Some(Value::Object(ext_map)) = cfg.get("view_extensions") {
            for (k, v) in ext_map {
                if k.starts_with('.')
                    && let Some(vs) = v.as_str()
                {
                    let norm = vs.trim().to_uppercase();
                    if VIEW_TOKEN_RE.is_match(&norm) {
                        extra_extensions.insert(k.to_lowercase(), norm);
                    }
                }
            }
        }
    }
    (ignore_patterns, extra_extensions)
}

fn has_any_deliveries(out: &Path) -> bool {
    let libs_root = out.join("libraries");
    let Ok(vendors) = fs::read_dir(&libs_root) else {
        return false;
    };
    for v in vendors.flatten() {
        let Ok(libs) = fs::read_dir(v.path()) else {
            continue;
        };
        for l in libs.flatten() {
            if let Ok(files) = archive_files(&l.path(), "delivery", "delivery_*.json")
                && !files.is_empty()
            {
                return true;
            }
        }
    }
    false
}

fn check_view_extension_drift(
    out: &Path,
    extra_extensions: Option<&BTreeMap<String, String>>,
    warnings: &mut Vec<String>,
) -> Result<()> {
    let state_path = out.join(".view_extensions_state.json");
    if is_symlink(&state_path) {
        return Err(SourcesError::Invalid("View 映射状态文件不能为软链接".into()));
    }
    let current_map = effective_view_extensions(extra_extensions);
    let current_map_val = json!(current_map);
    // Python uses `json.dumps(current_map, sort_keys=True, separators=(',', ':'))` (ASCII default, keys/vals are ASCII anyway).
    let current_digest = canonical_sha256_hex(&current_map_val, CanonicalMode::CompactAscii);
    let has_deliv = has_any_deliveries(out);

    let _lock = lock_dir(out)?;
    let prev: Option<Value> = if state_path.is_file() {
        fs::read_to_string(&state_path)
            .ok()
            .and_then(|s| serde_json::from_str::<Value>(&s).ok())
            .filter(|v| v.get("mapping").is_some_and(Value::is_object))
    } else {
        None
    };

    if let Some(p) = &prev
        && p.get("digest").and_then(Value::as_str) != Some(current_digest.as_str())
    {
        let old_map = p.get("mapping").and_then(Value::as_object).unwrap();
        let mut all_exts: BTreeSet<String> = old_map.keys().cloned().collect();
        all_exts.extend(current_map.keys().cloned());
        let mut diffs = Vec::new();
        for ext in all_exts {
            let ov = old_map
                .get(&ext)
                .and_then(Value::as_str)
                .unwrap_or("OTHER");
            let nv = current_map.get(&ext).map(String::as_str).unwrap_or("OTHER");
            if ov != nv {
                diffs.push(format!("{ext} ({ov} → {nv})"));
            }
        }
        if !diffs.is_empty() && has_deliv {
            warnings.push(format!(
                "View 映射变更警告：{}；已归档交付不可变，同路径在新旧交付中可能分列不同 View 且 L2 不会自动替换，请人工核对",
                diffs.join("、")
            ));
        }
    }

    let need_write = prev
        .as_ref()
        .and_then(|p| p.get("digest").and_then(Value::as_str))
        != Some(current_digest.as_str());
    if need_write {
        let state = json!({
            "schema": "view_extensions_state.v1",
            "version": VIEW_EXTENSIONS_VERSION,
            "digest": current_digest,
            "updated_at": utc_text(None),
            "mapping": current_map_val,
        });
        write_json_atomic(&state_path, &state, false)?;
    }
    Ok(())
}

/// Match Python `root_inventory.py:_safe_version_token` byte-for-byte (including SHA-1 truncation).
pub fn safe_version_token(version: &str, max_len: usize) -> String {
    let replaced = SAFE_VER_TOK_RE.replace_all(version, "_");
    let trimmed = replaced.trim_matches(|c| c == '.' || c == '_' || c == '-');
    let cleaned = if trimmed.is_empty() { "v" } else { trimmed };
    if cleaned.len() <= max_len {
        return cleaned.to_string();
    }
    let digest = &sha1_hex(version.as_bytes())[..8];
    let keep = max_len.saturating_sub(digest.len() + 1).max(1);
    let prefix_raw: String = cleaned.chars().take(keep).collect();
    let prefix_trim = prefix_raw.trim_end_matches(|c| c == '.' || c == '_' || c == '-');
    let prefix = if prefix_trim.is_empty() {
        "v"
    } else {
        prefix_trim
    };
    format!("{prefix}_{digest}")
}

pub fn delivery_filename(delivery_dir: &Path, lib: &str, version: &str) -> String {
    let prefix = format!("delivery_{lib}__");
    let max_len = 180usize.saturating_sub(prefix.len()).max(16);
    let token = safe_version_token(version, max_len);
    let base = format!("{prefix}{token}");
    let candidate = format!("{base}.json");
    if !delivery_dir.join(&candidate).exists() {
        return candidate;
    }
    let mut number = 2usize;
    loop {
        let cand = format!("{base}_{number:03}.json");
        if !delivery_dir.join(&cand).exists() {
            return cand;
        }
        number += 1;
    }
}

fn load_archived_deliveries(
    out: &Path,
    vendor: Option<&str>,
    library: Option<&str>,
) -> (
    HashMap<(String, String, String), Value>,
    HashSet<(String, String, String)>,
) {
    let mut archived = HashMap::new();
    let mut reusable = HashSet::new();
    let libs_root = out.join("libraries");
    if !libs_root.is_dir() || is_symlink(&libs_root) {
        return (archived, reusable);
    }

    let mut folders = Vec::new();
    if let (Some(v), Some(l)) = (vendor, library) {
        folders.push(libs_root.join(v).join(l));
    } else if let Ok(v_entries) = fs::read_dir(&libs_root) {
        for ve in v_entries.flatten() {
            if is_symlink(&ve.path()) || !ve.path().is_dir() {
                continue;
            }
            if let Ok(l_entries) = fs::read_dir(ve.path()) {
                for le in l_entries.flatten() {
                    folders.push(le.path());
                }
            }
        }
    }

    for folder in folders {
        if is_symlink(&folder) || !folder.is_dir() || folder.parent().is_some_and(is_symlink) {
            continue;
        }
        let Ok(observed) = read_raw_observations(&folder) else {
            continue;
        };
        let observed_versions: HashSet<&str> = observed.keys().map(|(v, _)| v.as_str()).collect();
        let linked_versions: HashSet<&str> = observed
            .iter()
            .filter(|(_, obs)| obs.target.is_some())
            .map(|((v, _), _)| v.as_str())
            .collect();
        let Ok(files) = archive_files(&folder, "delivery", "delivery_*.json") else {
            continue;
        };
        for p in files {
            if is_symlink(&p) {
                continue;
            }
            if let Ok(val) = read_json_readonly(&p, None)
                && is_delivery_minimal(&val)
                && let (Some(v), Some(l), Some(ver)) = (
                    val.get("vendor").and_then(Value::as_str),
                    val.get("library").and_then(Value::as_str),
                    val.get("version").and_then(Value::as_str),
                )
            {
                let key = (v.to_string(), l.to_string(), ver.to_string());
                archived.insert(key.clone(), (*val).clone());
                if observed_versions.contains(ver) && !linked_versions.contains(ver) {
                    reusable.insert(key);
                }
            }
        }
    }
    (archived, reusable)
}

fn raw_directories(
    names: Vec<PathBuf>,
    roots: &[PathBuf],
    warnings: &mut Vec<String>,
    ignored: &[String],
) -> Vec<PathBuf> {
    let mut out = Vec::new();
    for child in names {
        let Some(fname) = child.file_name().and_then(|s| s.to_str()) else {
            continue;
        };
        if !is_safe_name(fname) || matches_ignore(fname, fname, ignored) {
            continue;
        }
        if is_symlink(&child)
            && let Err(exc) = resolve_source(&child, roots)
        {
            warnings.push(exc.to_string());
            continue;
        }
        if child.is_dir() {
            out.push(child);
        }
    }
    out
}

/// 3-stage real reachability proof for intra-version directory symlinks.
fn intra_version_real_reachable(
    version_real: &Path,
    target_real: &Path,
    ignored: &[String],
) -> (bool, Option<String>) {
    if target_real == version_real || !target_real.starts_with(version_real) {
        return (false, None);
    }
    let Ok(rel) = target_real.strip_prefix(version_real) else {
        return (false, None);
    };
    let parts: Vec<&str> = rel
        .components()
        .filter_map(|c| match c {
            Component::Normal(s) => s.to_str(),
            _ => None,
        })
        .collect();
    if parts.is_empty() {
        return (false, None);
    }
    let mut cur = version_real.to_path_buf();
    let mut rel_acc = String::new();
    for part in parts {
        cur.push(part);
        if !rel_acc.is_empty() {
            rel_acc.push('/');
        }
        rel_acc.push_str(part);
        if is_symlink(&cur) || !cur.is_dir() || matches_ignore(part, &rel_acc, ignored) {
            return (false, Some(rel_acc));
        }
    }
    (true, Some(rel_acc))
}

struct ScannedRawFile {
    rel: String,
    size: u64,
    mtime_ns: i128,
    target: Option<String>,
}

fn walk_raw_version(
    version: &Path,
    roots: &[PathBuf],
    ignored: &[String],
    errors: &mut Vec<String>,
    warnings: &mut Vec<String>,
    cancel: Option<&CancelToken>,
) -> Result<Vec<ScannedRawFile>> {
    let version_real = resolve_source(version, roots)?;
    let mut out = Vec::new();
    let mut skipped_latest_mirrors = 0usize;

    let mut init_anc = HashSet::new();
    init_anc.insert(version_real.clone());
    // DFS stack matching os.walk top-down sorted traversal
    let mut stack: Vec<(PathBuf, HashSet<PathBuf>)> = vec![(version.to_path_buf(), init_anc)];

    while let Some((here, ancestors)) = stack.pop() {
        check_cancel(cancel, "L1 RAW 盘点已由用户终止")?;
        let rd = match fs::read_dir(&here) {
            Ok(rd) => rd,
            Err(e) => {
                errors.push(format!("{}: {e}", here.display()));
                continue;
            }
        };
        let mut dirs: Vec<String> = Vec::new();
        let mut files: Vec<String> = Vec::new();
        for item in rd {
            match item {
                Ok(ent) => {
                    let Some(name) = ent.file_name().to_str().map(ToString::to_string) else {
                        continue;
                    };
                    let p = ent.path();
                    // os.walk(followlinks=True) treats symlinks to dirs as dirs
                    let is_dir = fs::metadata(&p).map(|m| m.is_dir()).unwrap_or(false);
                    if is_dir {
                        dirs.push(name);
                    } else {
                        files.push(name);
                    }
                }
                Err(e) => errors.push(e.to_string()),
            }
        }
        dirs.sort();
        files.sort();

        for name in files {
            let path = here.join(&name);
            let rel = path
                .strip_prefix(version)
                .unwrap_or(&path)
                .to_string_lossy()
                .replace('\\', "/");
            if matches_ignore(&name, &rel, ignored) {
                continue;
            }
            match resolve_source(&path, roots) {
                Ok(real) => {
                    if !real.is_file() {
                        errors.push(format!("{}: 非普通文件未扫描: {}", path.display(), path.display()));
                        continue;
                    }
                    match fs::metadata(&real) {
                        Ok(meta) => {
                            let mtime_ns = (meta.mtime() as i128) * 1_000_000_000
                                + (meta.mtime_nsec() as i128);
                            let target = if real != path {
                                Some(real.to_string_lossy().into_owned())
                            } else {
                                None
                            };
                            out.push(ScannedRawFile {
                                rel,
                                size: meta.size(),
                                mtime_ns,
                                target,
                            });
                        }
                        Err(e) => errors.push(format!("{}: {e}", path.display())),
                    }
                }
                Err(e) => errors.push(format!("{}: {e}", path.display())),
            }
        }

        let mut next_dirs = Vec::new();
        for name in dirs {
            let child = here.join(&name);
            let rel = child
                .strip_prefix(version)
                .unwrap_or(&child)
                .to_string_lossy()
                .replace('\\', "/");
            if matches_ignore(&name, &rel, ignored) {
                continue;
            }
            let real_opt = if is_symlink(&child) {
                match resolve_source(&child, roots) {
                    Ok(r) => {
                        if ancestors.contains(&r) {
                            errors.push(format!("{}: RAW 目录链接循环: {}", child.display(), child.display()));
                            continue;
                        }
                        Some(r)
                    }
                    Err(e) => {
                        errors.push(format!("{}: {e}", child.display()));
                        continue;
                    }
                }
            } else {
                None
            };

            if let Some(real) = &real_opt
                && real != &version_real
                && real.starts_with(&version_real)
            {
                let (reachable, target_rel) =
                    intra_version_real_reachable(&version_real, real, ignored);
                if reachable {
                    if name.eq_ignore_ascii_case("latest") {
                        skipped_latest_mirrors += 1;
                    } else {
                        warnings.push(format!(
                            "{}: 已跳过版本内冗余目录软链 {} -> {}（真实目录已纳入盘点）",
                            version.display(),
                            rel,
                            target_rel.unwrap_or_default()
                        ));
                    }
                    continue;
                }
                warnings.push(format!(
                    "{}: 保留版本内目录软链 {} -> {}（目标目录无法经真实路径直接到达，避免漏扫）",
                    version.display(),
                    rel,
                    target_rel.unwrap_or_else(|| real.to_string_lossy().into_owned())
                ));
            }

            let mut child_anc = ancestors.clone();
            let resolved_child = real_opt
                .or_else(|| fs::canonicalize(&child).ok())
                .unwrap_or_else(|| child.clone());
            child_anc.insert(resolved_child);
            next_dirs.push((child, child_anc));
        }

        for nd in next_dirs.into_iter().rev() {
            stack.push(nd);
        }
    }

    if skipped_latest_mirrors > 0 {
        warnings.push(format!(
            "{}: 已跳过版本内 {} 个 Latest 镜像软链（真实目录均已纳入盘点）",
            version.display(),
            skipped_latest_mirrors
        ));
    }

    Ok(out)
}

#[derive(Clone, Debug, Default)]
pub struct InventoryOptions {
    pub raw_roots: Vec<PathBuf>,
    pub nl_root: Option<PathBuf>,
    pub output: PathBuf,
    pub nl_version: Option<String>,
    pub update_raw: bool,
    pub update_formal: bool,
    pub vendor: Option<String>,
    pub library: Option<String>,
    pub verify_raw: bool,
    pub ignore_patterns: Option<Vec<String>>,
    pub extra_extensions: Option<BTreeMap<String, String>>,
}

fn update_latest_delivery_pointer(
    folder: &Path,
    warnings: &mut Vec<String>,
    work: &Path,
    vendor: &str,
    library: &str,
    existing_items: &[(PathBuf, Value)],
) -> Result<()> {
    if existing_items.is_empty() {
        return Ok(());
    }
    let chosen: &Path = if existing_items.len() == 1 {
        &existing_items[0].0
    } else {
        let times = read_registration_times(work, vendor, library)?;
        let values: Vec<Value> = existing_items.iter().map(|(_, v)| v.clone()).collect();
        match order_deliveries(&values, &times) {
            Ok(ordered) => {
                let last_ver = ordered
                    .last()
                    .and_then(|v| v.get("version").and_then(Value::as_str))
                    .unwrap_or_default();
                existing_items
                    .iter()
                    .find(|(_, v)| v.get("version").and_then(Value::as_str) == Some(last_ver))
                    .map(|(p, _)| p.as_path())
                    .unwrap_or(&existing_items[0].0)
            }
            Err(_) => {
                let pointer = folder.join("latest_delivery.json");
                if is_symlink(&pointer) {
                    let _ = fs::remove_file(&pointer);
                }
                warnings.push(format!(
                    "{}: 版本日期缺失或重复，最新交付次序未确认",
                    folder.display()
                ));
                return Ok(());
            }
        }
    };
    let rel = chosen
        .strip_prefix(folder)
        .unwrap_or(chosen)
        .to_string_lossy()
        .replace('\\', "/");
    update_pointer(folder, "latest_delivery.json", &rel)?;
    Ok(())
}

/// Pure Layer 1 inventory: scan RAW & Formal roots and archive immutable deliveries/snapshots only.
pub fn inventory_sources(
    opts: &InventoryOptions,
    progress: Option<&dyn ProgressSink>,
    cancel: Option<&CancelToken>,
) -> Result<Value> {
    if !opts.update_raw && !opts.update_formal {
        return Err(SourcesError::Invalid(
            "L1 盘点至少需要启用 RAW 或 Formal 之一".into(),
        ));
    }
    if opts.vendor.is_some() != opts.library.is_some() {
        return Err(SourcesError::Invalid("供应商和库必须同时指定且名称安全".into()));
    }
    if let (Some(v), Some(l)) = (&opts.vendor, &opts.library)
        && (!is_safe_name(v) || !is_safe_name(l))
    {
        return Err(SourcesError::Invalid("供应商和库必须同时指定且名称安全".into()));
    }

    let config = load_work_config(&opts.output, false)?;
    let raw_input = if !opts.raw_roots.is_empty() {
        opts.raw_roots.clone()
    } else {
        raw_root_values(&config)
    };
    let raw_roots = source_directories(&raw_input)?;
    let link_roots = if !raw_roots.is_empty() {
        let lr_vals: Vec<PathBuf> = match config.get("raw_link_roots") {
            Some(Value::String(s)) if !s.trim().is_empty() => vec![PathBuf::from(s)],
            Some(Value::Array(arr)) => arr
                .iter()
                .filter_map(Value::as_str)
                .filter(|s| !s.trim().is_empty())
                .map(PathBuf::from)
                .collect(),
            _ => Vec::new(),
        };
        source_directories(&lr_vals)?
    } else {
        Vec::new()
    };

    let nl: Option<PathBuf> = if opts.update_formal {
        if let Some(p) = &opts.nl_root {
            let can = fs::canonicalize(p).map_err(|e| SourcesError::Io {
                context: format!("解析 NL 根目录 {}", p.display()),
                source: e,
            })?;
            Some(can)
        } else {
            None
        }
    } else {
        None
    };

    fs::create_dir_all(&opts.output).map_err(|e| SourcesError::Io {
        context: format!("创建工作目录 {}", opts.output.display()),
        source: e,
    })?;
    let out = fs::canonicalize(&opts.output).map_err(|e| SourcesError::Io {
        context: format!("规范化工作目录 {}", opts.output.display()),
        source: e,
    })?;

    if opts.update_raw && raw_roots.is_empty() {
        return Err(SourcesError::Invalid("需要 RAW 总目录".into()));
    }
    if opts.update_formal && !nl.as_ref().is_some_and(|p| p.is_dir()) {
        return Err(SourcesError::Invalid("需要 NL 总目录".into()));
    }
    for p in raw_roots
        .iter()
        .chain(link_roots.iter())
        .chain(nl.iter())
    {
        if out.starts_with(p) || p.starts_with(&out) {
            return Err(SourcesError::Invalid(
                "输出目录不得与 RAW 或 NL 目录重叠".into(),
            ));
        }
    }

    let nl_version = if opts.update_formal {
        let v = match &opts.nl_version {
            Some(v) if !v.is_empty() => v.clone(),
            _ => infer_nl_version(nl.as_ref().unwrap())?,
        };
        if !is_safe_name(&v) {
            return Err(SourcesError::Invalid("NL 版本名称不安全".into()));
        }
        Some(v)
    } else {
        None
    };

    let excluded: HashSet<String> = if opts.update_formal {
        formal_exclusion_paths(config.get("formal_excluded_paths"))?
            .into_iter()
            .collect()
    } else {
        HashSet::new()
    };

    let (cfg_ignore, cfg_ext) = load_work_inventory_options(&out);
    let ignore_patterns: Vec<String> = opts
        .ignore_patterns
        .clone()
        .or(cfg_ignore)
        .unwrap_or_default();
    let merged_ext: Option<BTreeMap<String, String>> =
        if !cfg_ext.is_empty() || opts.extra_extensions.is_some() {
            let mut m = cfg_ext;
            if let Some(ex) = &opts.extra_extensions {
                for (k, v) in ex {
                    m.insert(k.to_lowercase(), v.trim().to_uppercase());
                }
            }
            Some(m)
        } else {
            None
        };

    let scope = opts
        .vendor
        .as_ref()
        .zip(opts.library.as_ref())
        .map(|(v, l)| (v.clone(), l.clone()));

    let (archived, reusable_all) = if !raw_roots.is_empty() {
        load_archived_deliveries(&out, opts.vendor.as_deref(), opts.library.as_deref())
    } else {
        (HashMap::new(), HashSet::new())
    };
    let reusable = if opts.verify_raw {
        HashSet::new()
    } else {
        reusable_all
    };

    let mut warnings: Vec<String> = Vec::new();
    let mut observations: HashMap<(String, String, String), BTreeMap<String, RawObservation>> =
        HashMap::new();
    let mut version_failures: HashMap<(String, String, String), String> = HashMap::new();
    let mut source_verifications: Vec<Value> = Vec::new();
    let mut deliveries: Vec<Value> = Vec::new();
    let mut lookup: HashMap<String, BTreeSet<RawLookupRecord>> = HashMap::new();
    let mut raw_walked = 0usize;
    let mut raw_skipped = 0usize;

    // --- Phase 1: RAW inventory ---
    if !raw_roots.is_empty() {
        let mut allowed = Vec::with_capacity(raw_roots.len() + link_roots.len());
        allowed.extend_from_slice(&raw_roots);
        allowed.extend_from_slice(&link_roots);

        let mut targets: BTreeMap<(String, String), Vec<PathBuf>> = BTreeMap::new();
        for raw in &raw_roots {
            let vendor_candidates: Vec<PathBuf> = if let Some(sv) = &opts.vendor {
                vec![raw.join(sv)]
            } else {
                let mut v = Vec::new();
                if let Ok(rd) = fs::read_dir(raw) {
                    for ent in rd.flatten() {
                        if ent.file_name() != "reports" {
                            v.push(ent.path());
                        }
                    }
                }
                v.sort();
                v
            };
            for vendor_dir in raw_directories(vendor_candidates, &allowed, &mut warnings, &ignore_patterns)
            {
                let vname = vendor_dir.file_name().unwrap().to_string_lossy().into_owned();
                let lib_candidates: Vec<PathBuf> = if let Some(sl) = &opts.library {
                    vec![vendor_dir.join(sl)]
                } else {
                    let mut l = Vec::new();
                    if let Ok(rd) = fs::read_dir(&vendor_dir) {
                        for ent in rd.flatten() {
                            l.push(ent.path());
                        }
                    }
                    l.sort();
                    l
                };
                for lib_dir in raw_directories(lib_candidates, &allowed, &mut warnings, &ignore_patterns)
                {
                    let lname = lib_dir.file_name().unwrap().to_string_lossy().into_owned();
                    targets.entry((vname.clone(), lname)).or_default().push(lib_dir);
                }
            }
        }

        let total_libs = targets.len();
        let lib_settings = config.get("libraries").and_then(Value::as_object);
        for (idx, ((vendor, lib), paths)) in targets.into_iter().enumerate() {
            check_cancel(cancel, "L1 RAW 盘点已由用户终止")?;
            emit_progress(
                progress,
                "L1",
                &format!("L1 盘点 RAW {vendor}/{lib} ({}/{total_libs})", idx + 1),
                Some(idx),
                Some(total_libs),
            );

            let mut ignored_files = ignore_patterns.clone();
            if let Some(local) = lib_settings
                .and_then(|ls| ls.get(&vendor))
                .and_then(Value::as_object)
                .and_then(|vc| vc.get(&lib))
                .and_then(Value::as_object)
                .and_then(|c| c.get("raw_ignore_patterns"))
            {
                let Some(arr) = local.as_array() else {
                    return Err(SourcesError::Invalid(format!(
                        "{vendor}/{lib}: raw_ignore_patterns 必须是非空模式字符串数组"
                    )));
                };
                for pat in arr {
                    let Some(s) = pat.as_str() else {
                        return Err(SourcesError::Invalid(format!(
                            "{vendor}/{lib}: raw_ignore_patterns 必须是非空模式字符串数组"
                        )));
                    };
                    if s.trim().is_empty() {
                        return Err(SourcesError::Invalid(format!(
                            "{vendor}/{lib}: raw_ignore_patterns 必须是非空模式字符串数组"
                        )));
                    }
                    ignored_files.push(s.to_string());
                }
            }

            let mut versions: HashMap<String, Vec<PathBuf>> = HashMap::new();
            for lib_dir in paths {
                let mut children = Vec::new();
                if let Ok(rd) = fs::read_dir(&lib_dir) {
                    for ent in rd.flatten() {
                        children.push(ent.path());
                    }
                }
                children.sort();
                for path in raw_directories(children, &allowed, &mut warnings, &ignore_patterns) {
                    let vname = path.file_name().unwrap().to_string_lossy().into_owned();
                    if !is_version_directory(&vname) {
                        warnings.push(format!("无效日期版本目录，已跳过: {}", path.display()));
                        continue;
                    }
                    versions.entry(vname).or_default().push(path);
                }
            }

            let walked_before = raw_walked;
            let skipped_before = raw_skipped;
            let mut incomplete = 0usize;
            let mut first_observed: Option<BTreeMap<(String, String), RawObservation>> = None;

            let mut ver_names: Vec<String> = versions.keys().cloned().collect();
            ver_names.sort_by_key(|v| natural_version_key(v));

            for name in ver_names {
                check_cancel(cancel, "L1 RAW 盘点已由用户终止")?;
                let candidates = &versions[&name];
                let uniq_real: HashSet<PathBuf> = candidates
                    .iter()
                    .filter_map(|p| fs::canonicalize(p).ok())
                    .collect();
                if uniq_real.len() > 1 {
                    let list_str = candidates
                        .iter()
                        .map(|p| p.to_string_lossy().into_owned())
                        .collect::<Vec<_>>()
                        .join(", ");
                    let detail = format!("多个 RAW 根存在同名版本，未登记: {list_str}");
                    warnings.push(format!("{vendor}/{lib}/{name}: {detail}"));
                    version_failures.insert((vendor.clone(), lib.clone(), name), detail);
                    incomplete += 1;
                    continue;
                }

                let key = (vendor.clone(), lib.clone(), name.clone());
                let previous = archived.get(&key);
                let prev_root = previous.and_then(|p| p.get("root").and_then(Value::as_str));
                let version = candidates
                    .iter()
                    .find(|p| prev_root == Some(p.to_string_lossy().as_ref()))
                    .unwrap_or(&candidates[0]);
                let version_str = version.to_string_lossy().into_owned();

                if reusable.contains(&key)
                    && prev_root == Some(version_str.as_str())
                    && fs::canonicalize(version).ok().as_deref() == Some(version.as_path())
                {
                    let prev_val = previous.unwrap().clone();
                    if let Some(views) = prev_val.get("views").and_then(Value::as_object) {
                        for (kind, paths_val) in views {
                            if let Some(arr) = paths_val.as_array() {
                                for rel_v in arr {
                                    if let Some(rel) = rel_v.as_str() {
                                        let raw_path =
                                            version.join(rel).to_string_lossy().into_owned();
                                        lookup.entry(raw_path.clone()).or_default().insert((
                                            vendor.clone(),
                                            lib.clone(),
                                            name.clone(),
                                            kind.clone(),
                                            raw_path.clone(),
                                            raw_path,
                                        ));
                                    }
                                }
                            }
                        }
                    }
                    deliveries.push(prev_val);
                    raw_skipped += 1;
                    continue;
                }

                raw_walked += 1;
                let mut errors = Vec::new();
                let scanned = match walk_raw_version(
                    version,
                    &allowed,
                    &ignored_files,
                    &mut errors,
                    &mut warnings,
                    cancel,
                ) {
                    Ok(s) => s,
                    Err(e) => {
                        errors.push(e.to_string());
                        Vec::new()
                    }
                };
                if !errors.is_empty() {
                    incomplete += 1;
                    let detail = if errors.len() > 1 {
                        format!("{}（共 {} 个读取错误）", errors[0], errors.len())
                    } else {
                        errors[0].clone()
                    };
                    version_failures.insert(key, detail.clone());
                    warnings.push(format!("{}: 盘点不完整，不发布：{detail}", version.display()));
                    continue;
                }
                if scanned.is_empty() {
                    continue;
                }

                if first_observed.is_none() {
                    first_observed = if out.is_dir() {
                        library_folder(&out, &vendor, &lib)
                            .and_then(|f| read_raw_observations(&f))
                            .ok()
                    } else {
                        Some(BTreeMap::new())
                    };
                }

                let mut archived_members: HashMap<String, String> = HashMap::new();
                if let Some(prev) = previous
                    && let Some(views) = prev.get("views").and_then(Value::as_object)
                {
                    for (kind, arr) in views {
                        if let Some(items) = arr.as_array() {
                            for rel in items.iter().filter_map(Value::as_str) {
                                archived_members.insert(rel.to_string(), kind.clone());
                            }
                        }
                    }
                }

                let mut views_map: BTreeMap<String, Vec<String>> = BTreeMap::new();
                let mut obs_map: BTreeMap<String, RawObservation> = BTreeMap::new();

                for f in scanned {
                    let mut kind = classify_view(&f.rel, merged_ext.as_ref());
                    views_map.entry(kind.clone()).or_default().push(f.rel.clone());

                    let mut add_lookup = true;
                    if let Some(prev) = previous {
                        if prev.get("root").and_then(Value::as_str) != Some(version_str.as_str())
                            || !archived_members.contains_key(&f.rel)
                        {
                            add_lookup = false;
                        } else {
                            kind = archived_members[&f.rel].clone();
                        }
                    } else if !opts.update_raw {
                        add_lookup = false;
                    }

                    if add_lookup {
                        let raw_path = version.join(&f.rel).to_string_lossy().into_owned();
                        let recorded_target = first_observed
                            .as_ref()
                            .and_then(|m| m.get(&(name.clone(), f.rel.clone())))
                            .and_then(|o| o.target.clone());
                        let expected = recorded_target.or_else(|| f.target.clone());
                        let rec: RawLookupRecord = (
                            vendor.clone(),
                            lib.clone(),
                            name.clone(),
                            kind,
                            raw_path.clone(),
                            expected.clone().unwrap_or_else(|| raw_path.clone()),
                        );
                        lookup.entry(raw_path).or_default().insert(rec.clone());
                        if let Some(exp) = expected
                            && f.target.as_deref() == Some(exp.as_str())
                        {
                            lookup.entry(exp).or_default().insert(rec);
                        }
                    }

                    obs_map.insert(
                        f.rel,
                        RawObservation {
                            size: f.size,
                            mtime_ns: f.mtime_ns,
                            target: f.target,
                        },
                    );
                }

                for paths in views_map.values_mut() {
                    paths.sort();
                }

                deliveries.push(json!({
                    "vendor": vendor,
                    "library": lib,
                    "version": name,
                    "version_date": version_date(&name),
                    "directory_mtime": directory_mtime(version),
                    "root": version_str,
                    "views": views_map,
                }));
                observations.insert(key, obs_map);
            }

            if !versions.is_empty() && opts.update_raw {
                source_verifications.push(json!({
                    "vendor": vendor,
                    "library": lib,
                    "source": "RAW",
                    "at": utc_text(None),
                    "versions_walked": raw_walked - walked_before,
                    "versions_reused": raw_skipped - skipped_before,
                    "versions_incomplete": incomplete,
                }));
            }
        }
    }

    check_cancel(cancel, "L1 扫描已由用户终止")?;

    // --- Phase 2: Formal inventory ---
    let mut unresolved: Vec<FormalIssue> = Vec::new();
    let mut independent: Vec<(String, String, String, String)> = Vec::new();
    let mut formal_stats = FormalStats::default();
    let mut next_link_cache: BTreeMap<String, [String; 2]> = BTreeMap::new();

    let formals: Vec<Value> = if opts.update_formal {
        let nl_path = nl.as_ref().unwrap();
        let ver_str = nl_version.as_deref().unwrap();
        emit_progress(progress, "L1", &format!("L1 盘点 Formal NL ({ver_str})…"), None, None);
        let link_cache = if !opts.verify_raw {
            load_formal_link_cache(&out, ver_str, &nl_path.to_string_lossy())
        } else {
            HashMap::new()
        };
        let mut reg_versions: HashSet<(String, String, String)> = archived.keys().cloned().collect();
        for d in &deliveries {
            if let (Some(v), Some(l), Some(ver)) = (
                d.get("vendor").and_then(Value::as_str),
                d.get("library").and_then(Value::as_str),
                d.get("version").and_then(Value::as_str),
            ) {
                reg_versions.insert((v.to_string(), l.to_string(), ver.to_string()));
            }
        }
        inventory_formal(
            nl_path,
            &lookup,
            ver_str,
            &mut unresolved,
            &mut independent,
            &raw_roots,
            &link_roots,
            &excluded,
            &version_failures,
            &reg_versions,
            scope.as_ref(),
            &link_cache,
            if scope.is_none() {
                Some(&mut next_link_cache)
            } else {
                None
            },
            &mut formal_stats,
            cancel,
        )?
    } else {
        Vec::new()
    };

    if opts.update_raw {
        check_view_extension_drift(&out, merged_ext.as_ref(), &mut warnings)?;
    }

    let mut result_map = Map::new();
    let mut delivery_created = 0usize;
    let mut delivery_unchanged = 0usize;
    let mut formal_created = 0usize;
    let mut formal_unchanged = 0usize;
    let mut new_deliveries_by_lib: BTreeMap<String, Vec<String>> = BTreeMap::new();
    let mut new_formals_by_lib: BTreeMap<String, Vec<String>> = BTreeMap::new();
    let mut touched_libraries: Vec<(String, String)> = Vec::new();

    let mut blocked_libraries: BTreeSet<(String, String)> = BTreeSet::new();
    let mut stage_blocked = false;
    let mut problem_paths: HashSet<PathBuf> = HashSet::new();

    if opts.update_formal {
        let nl_path = nl.as_ref().unwrap();
        let ver_str = nl_version.as_deref().unwrap();
        let status = if unresolved.is_empty() {
            "COMPLETE"
        } else {
            "PARTIAL"
        };
        let (bl, sb, pp) = formal_issue_scopes(nl_path, &mut unresolved, &raw_roots, &lookup);
        blocked_libraries = bl;
        stage_blocked = sb;
        problem_paths = pp;

        let mut reason_counts: BTreeMap<String, usize> = BTreeMap::new();
        for issue in &unresolved {
            *reason_counts.entry(issue.reason.clone()).or_insert(0) += 1;
        }
        if !unresolved.is_empty() {
            let scope_text = if stage_blocked {
                "归属范围未明，暂停本阶段发布".to_string()
            } else {
                format!("涉及 {} 个来源库", blocked_libraries.len())
            };
            warnings.push(format!(
                "Formal {ver_str} 有 {} 条待处理记录，{scope_text}。例如 {}，详情见 Formal 来源治理或观察 TSV",
                unresolved.len(),
                unresolved[0].path
            ));
        }

        let mut without_matches: BTreeSet<(String, String)> = BTreeSet::new();
        if let Some((sv, sl)) = &scope {
            if formals.is_empty() {
                without_matches.insert((sv.clone(), sl.clone()));
            }
        } else if !blocked_libraries.is_empty() {
            let mut tracked: BTreeSet<(String, String)> =
                archived.keys().map(|(v, l, _)| (v.clone(), l.clone())).collect();
            for d in &deliveries {
                if let (Some(v), Some(l)) = (
                    d.get("vendor").and_then(Value::as_str),
                    d.get("library").and_then(Value::as_str),
                ) {
                    tracked.insert((v.to_string(), l.to_string()));
                }
            }
            let candidates: BTreeSet<(String, String)> = formals
                .iter()
                .filter_map(|f| {
                    Some((
                        f.get("vendor")?.as_str()?.to_string(),
                        f.get("library")?.as_str()?.to_string(),
                    ))
                })
                .collect();
            for k in &blocked_libraries {
                if tracked.contains(k) && !candidates.contains(k) {
                    without_matches.insert(k.clone());
                }
            }
        }
        for (mv, ml) in without_matches {
            let blocked = stage_blocked || blocked_libraries.contains(&(mv.clone(), ml.clone()));
            source_verifications.push(json!({
                "vendor": mv,
                "library": ml,
                "source": "FORMAL",
                "nl_version": ver_str,
                "status": if blocked { "PARTIAL" } else { "NO_MATCH" },
                "at": utc_text(None),
            }));
        }

        // Write formal_observations.tsv + .formal_observation_state.json + link cache under work root lock
        let log_path = out.join("formal_observations.tsv");
        let state_file = out.join(".formal_observation_state.json");
        let scoped_formal = scope.is_some();

        let mut matched_rows: Vec<[String; 4]> = Vec::new();
        for formal in &formals {
            let fv = formal.get("vendor").and_then(Value::as_str).unwrap_or("");
            let fl = formal.get("library").and_then(Value::as_str).unwrap_or("");
            if let Some(views) = formal.get("views").and_then(Value::as_object) {
                for (kind, versions) in views {
                    if let Some(vmap) = versions.as_object() {
                        for (src_ver, links) in vmap {
                            if let Some(arr) = links.as_array() {
                                for link in arr {
                                    matched_rows.push([
                                        link.get("path").and_then(Value::as_str).unwrap_or("").to_string(),
                                        link.get("target").and_then(Value::as_str).unwrap_or("").to_string(),
                                        link.get("resolved").and_then(Value::as_str).unwrap_or("").to_string(),
                                        format!("MATCHED:{fv}/{fl}/{src_ver}/{kind}"),
                                    ]);
                                }
                            }
                        }
                    }
                }
            }
        }

        let mut observed_rows: Vec<[String; 4]> = matched_rows.clone();
        for (a, b, c, d) in &independent {
            observed_rows.push([a.clone(), b.clone(), c.clone(), d.clone()]);
        }

        let nl_str = nl_path.to_string_lossy().into_owned();
        let digest_payload = json!({
            "nl_root": nl_str,
            "nl_version": ver_str,
            "matched": observed_rows,
        });
        let obs_digest = canonical_sha256_hex(&digest_payload, CanonicalMode::CompactUtf8);

        let deduplicated = {
            let _lock = lock_dir(&out)?;
            if !scoped_formal && unresolved.is_empty() {
                let _ = write_json_atomic(
                    &formal_link_cache_path(&out, ver_str),
                    &json!({"version": "1", "nl_root": nl_str, "links": next_link_cache}),
                    false,
                );
            }
            if is_symlink(&log_path) {
                return Err(SourcesError::Invalid("正式来源观察日志不能为软链接".into()));
            }
            if is_symlink(&state_file) {
                return Err(SourcesError::Invalid("正式观察状态文件不能为软链接".into()));
            }
            let mut prev_state: Map<String, Value> = if !scoped_formal && state_file.is_file() {
                fs::read_to_string(&state_file)
                    .ok()
                    .and_then(|s| serde_json::from_str::<Value>(&s).ok())
                    .and_then(|v| v.as_object().cloned())
                    .unwrap_or_default()
            } else {
                Map::new()
            };

            let expected_entry = json!({
                "nl_root": nl_str,
                "digest": obs_digest,
                "matched_count": matched_rows.len(),
            });
            let dedup = !scoped_formal
                && unresolved.is_empty()
                && log_path.is_file()
                && prev_state.get(ver_str) == Some(&expected_entry);

            let mut file = OpenOptions::new()
                .create(true)
                .append(true)
                .open(&log_path)
                .map_err(|e| SourcesError::Io {
                    context: format!("打开 {}", log_path.display()),
                    source: e,
                })?;
            let stamp = utc_text(None);
            let run = uuid::Uuid::new_v4().simple().to_string();
            if dedup {
                let line = format_tsv_row(&[
                    stamp,
                    nl_str.clone(),
                    ver_str.to_string(),
                    "UNCHANGED".to_string(),
                    String::new(),
                    String::new(),
                    String::new(),
                    format!("SAME_AS_PREVIOUS:{}", matched_rows.len()),
                    run,
                ]);
                file.write_all(line.as_bytes()).map_err(|e| SourcesError::Io {
                    context: format!("写入 {}", log_path.display()),
                    source: e,
                })?;
            } else {
                let tag = if let Some((sv, sl)) = &scope {
                    format!("SCOPE:{sv}/{sl}")
                } else {
                    String::new()
                };
                let hdr = format_tsv_row(&[
                    stamp.clone(),
                    nl_str.clone(),
                    ver_str.to_string(),
                    status.to_string(),
                    String::new(),
                    String::new(),
                    String::new(),
                    tag,
                    run.clone(),
                ]);
                file.write_all(hdr.as_bytes()).map_err(|e| SourcesError::Io {
                    context: format!("写入 {}", log_path.display()),
                    source: e,
                })?;
                for [mp, mt, mr, mtag] in &observed_rows {
                    let row = format_tsv_row(&[
                        stamp.clone(),
                        nl_str.clone(),
                        ver_str.to_string(),
                        status.to_string(),
                        mp.clone(),
                        mt.clone(),
                        mr.clone(),
                        mtag.clone(),
                        run.clone(),
                    ]);
                    file.write_all(row.as_bytes()).map_err(|e| SourcesError::Io {
                        context: format!("写入 {}", log_path.display()),
                        source: e,
                    })?;
                }
                for item in &unresolved {
                    let evidence = json!({
                        "sources": item.sources,
                        "detail": item.detail,
                    });
                    let ev_str = to_canonical_json(&evidence, CanonicalMode::CompactUtf8);
                    let row = format_tsv_row(&[
                        stamp.clone(),
                        nl_str.clone(),
                        ver_str.to_string(),
                        status.to_string(),
                        item.path.clone(),
                        item.target.clone().unwrap_or_default(),
                        item.resolved.clone().unwrap_or_default(),
                        item.reason.clone(),
                        run.clone(),
                        ev_str,
                    ]);
                    file.write_all(row.as_bytes()).map_err(|e| SourcesError::Io {
                        context: format!("写入 {}", log_path.display()),
                        source: e,
                    })?;
                }
            }
            file.flush().map_err(|e| SourcesError::Io {
                context: format!("刷新 {}", log_path.display()),
                source: e,
            })?;
            file.sync_all().map_err(|e| SourcesError::Io {
                context: format!("fsync {}", log_path.display()),
                source: e,
            })?;

            if !scoped_formal && !dedup {
                if unresolved.is_empty() {
                    prev_state.insert(ver_str.to_string(), expected_entry);
                    write_json_atomic(&state_file, &Value::Object(prev_state), false)?;
                } else if prev_state.remove(ver_str).is_some() {
                    write_json_atomic(&state_file, &Value::Object(prev_state), false)?;
                }
            }
            dedup
        };

        result_map.insert("formal_observation_status".into(), json!(status));
        result_map.insert("formal_unresolved".into(), json!(unresolved));
        result_map.insert("formal_independent_count".into(), json!(independent.len()));
        result_map.insert("formal_independent".into(), json!(independent));
        result_map.insert("formal_issue_counts".into(), json!(reason_counts));
        result_map.insert("formal_observation_deduplicated".into(), json!(deduplicated));
    }

    // --- Phase 3: Group by (vendor, library) and commit under per-library lock ---
    struct LibBatch {
        deliveries: Vec<Value>,
        formals: Vec<Value>,
    }
    let mut grouped: BTreeMap<(String, String), LibBatch> = BTreeMap::new();
    if opts.update_raw {
        for row in deliveries {
            let v = row["vendor"].as_str().unwrap().to_string();
            let l = row["library"].as_str().unwrap().to_string();
            grouped
                .entry((v, l))
                .or_insert_with(|| LibBatch {
                    deliveries: Vec::new(),
                    formals: Vec::new(),
                })
                .deliveries
                .push(row);
        }
    }
    for row in formals {
        let v = row["vendor"].as_str().unwrap().to_string();
        let l = row["library"].as_str().unwrap().to_string();
        grouped
            .entry((v, l))
            .or_insert_with(|| LibBatch {
                deliveries: Vec::new(),
                formals: Vec::new(),
            })
            .formals
            .push(row);
    }
    if let Some(sc) = &scope {
        grouped.retain(|k, _| k == sc);
    }

    for ((v, lib), batch) in grouped {
        touched_libraries.push((v.clone(), lib.clone()));
        let folder = library_folder(&out, &v, &lib)?;
        let _lib_lock = lock_dir(&folder)?;

        // 3a. raw_observations.tsv
        let obs_path = log_file(&folder, "raw_observations.tsv")?;
        if is_symlink(&obs_path) {
            return Err(SourcesError::Invalid("RAW 观察记录不能为软链接".into()));
        }
        let mut baseline: HashMap<String, HashMap<String, RawObservation>> = HashMap::new();
        for ((old_ver, old_path), stat) in read_raw_observations(&folder)? {
            baseline.entry(old_ver).or_default().insert(old_path, stat);
        }
        let mut new_obs_rows: Vec<Vec<String>> = Vec::new();
        for delivery in &batch.deliveries {
            let vname = delivery["version"].as_str().unwrap().to_string();
            let Some(current) = observations.get(&(v.clone(), lib.clone(), vname.clone())) else {
                continue;
            };
            if let Some(base_ver) = baseline.get(&vname) {
                let changed_cnt = current
                    .iter()
                    .filter(|(p, st)| base_ver.get(*p).is_some_and(|b| b != *st))
                    .count();
                if changed_cnt > 0 {
                    warnings.push(format!(
                        "{v}/{lib}/{vname}: {changed_cnt} 个文件大小或修改时间变化，疑似原地修改；不证明内容相同或历史可还原"
                    ));
                }
            } else {
                let stamp = utc_text(None);
                for (path, st) in current {
                    let mut row = vec![
                        vname.clone(),
                        path.clone(),
                        st.size.to_string(),
                        st.mtime_ns.to_string(),
                        stamp.clone(),
                    ];
                    if let Some(t) = &st.target {
                        row.push(t.clone());
                    }
                    new_obs_rows.push(row);
                }
            }
        }
        if !new_obs_rows.is_empty() {
            let mut f = OpenOptions::new()
                .create(true)
                .append(true)
                .open(&obs_path)
                .map_err(|e| SourcesError::Io {
                    context: format!("打开 {}", obs_path.display()),
                    source: e,
                })?;
            for row in &new_obs_rows {
                let line = format_tsv_row(row);
                f.write_all(line.as_bytes()).map_err(|e| SourcesError::Io {
                    context: format!("写入 {}", obs_path.display()),
                    source: e,
                })?;
            }
            f.flush().map_err(|e| SourcesError::Io {
                context: format!("刷新 {}", obs_path.display()),
                source: e,
            })?;
            f.sync_all().map_err(|e| SourcesError::Io {
                context: format!("fsync {}", obs_path.display()),
                source: e,
            })?;
        }

        // 3b. Deliveries
        let mut existing_items: Vec<(PathBuf, Value)> = Vec::new();
        let mut existing_by_version: HashMap<String, Vec<Value>> = HashMap::new();
        if !batch.deliveries.is_empty() || opts.update_raw {
            for p in archive_files(&folder, "delivery", "delivery_*.json")? {
                if is_symlink(&p) {
                    return Err(SourcesError::Invalid("交付文件不能是链接".into()));
                }
                let val = read_json_readonly(&p, None)?;
                if !is_delivery_minimal(&val) {
                    return Err(SourcesError::Invalid("输出目录含非规范交付，需使用独立目录".into()));
                }
                let ver = val["version"].as_str().unwrap().to_string();
                existing_items.push((p, (*val).clone()));
                existing_by_version
                    .entry(ver)
                    .or_default()
                    .push((*val).clone());
            }
        }

        for delivery in &batch.deliveries {
            let ver = delivery["version"].as_str().unwrap();
            if let Some(prior) = existing_by_version.get(ver) {
                if prior.len() > 1 {
                    return Err(SourcesError::Invalid("输出含重复版本交付".into()));
                }
                let mut former = prior[0].as_object().cloned().unwrap();
                let mut cur = delivery.as_object().cloned().unwrap();
                if former.contains_key("directory_mtime") != cur.contains_key("directory_mtime") {
                    former.remove("directory_created_at");
                    former.remove("directory_mtime");
                    cur.remove("directory_created_at");
                    cur.remove("directory_mtime");
                }
                for m in [&mut former, &mut cur] {
                    if let Some(dm) = m.get("directory_mtime").and_then(Value::as_str)
                        && let Ok(norm) = utc_text_from_str(dm)
                    {
                        m.insert("directory_mtime".into(), Value::String(norm));
                    }
                }
                if former != cur {
                    let mut all_keys: BTreeSet<String> = former.keys().cloned().collect();
                    all_keys.extend(cur.keys().cloned());
                    let changed: Vec<String> = all_keys
                        .into_iter()
                        .filter(|k| former.get(k) != cur.get(k))
                        .map(|k| match k.as_str() {
                            "directory_mtime" => "目录修改时间(mtime)".to_string(),
                            "views" => "文件清单".to_string(),
                            "root" => "来源目录".to_string(),
                            _ => k,
                        })
                        .collect();
                    warnings.push(format!(
                        "{v}/{lib}/{ver}: {}与已登记交付不同；保留历史，未比较文件内容",
                        changed.join("、")
                    ));
                } else {
                    delivery_unchanged += 1;
                }
                continue;
            }
            let delivery_dir = storage_dir(&folder, "delivery")?;
            let fname = delivery_filename(&delivery_dir, &lib, ver);
            let target_delivery = delivery_dir.join(fname);
            write_json_atomic(&target_delivery, delivery, true)?;
            existing_items.push((target_delivery, delivery.clone()));
            existing_by_version
                .entry(ver.to_string())
                .or_default()
                .push(delivery.clone());
            delivery_created += 1;
            new_deliveries_by_lib
                .entry(format!("{v}/{lib}"))
                .or_default()
                .push(ver.to_string());
        }

        if opts.update_raw {
            update_latest_delivery_pointer(&folder, &mut warnings, &out, &v, &lib, &existing_items)?;
        }

        // 3c. Formal snapshots
        if !batch.formals.is_empty() {
            let nl_ver = nl_version.as_deref().unwrap();
            let pattern = format!("formal_{nl_ver}_*.json");
            let mut previous: Vec<(String, String, PathBuf, Value)> = Vec::new();
            for p in archive_files(&folder, "formal", &pattern)? {
                if is_symlink(&p) {
                    return Err(SourcesError::Invalid("正式快照文件不能是链接".into()));
                }
                let val = read_json_readonly(&p, None)?;
                let obs_at = val["observed_at"].as_str().unwrap_or("");
                let dt_str = utc_text(Some(parse_instant(obs_at)?));
                let fname = p.file_name().unwrap().to_string_lossy().into_owned();
                previous.push((dt_str, fname, p, (*val).clone()));
            }
            previous.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));

            for formal in batch.formals {
                let touches = !problem_paths.is_empty()
                    && previous
                        .last()
                        .is_some_and(|last| formal_snapshot_touches_issue(&last.3, &problem_paths));
                let blocked =
                    stage_blocked || blocked_libraries.contains(&(v.clone(), lib.clone())) || touches;
                source_verifications.push(json!({
                    "vendor": v,
                    "library": lib,
                    "source": "FORMAL",
                    "nl_version": nl_ver,
                    "status": if blocked { "PARTIAL" } else { "COMPLETE" },
                    "at": formal["observed_at"],
                }));
                if blocked {
                    continue;
                }
                let strip_obs = |x: &Value| -> Map<String, Value> {
                    let mut m = x.as_object().cloned().unwrap_or_default();
                    m.remove("observed_at");
                    m
                };
                if let Some(last) = previous.last()
                    && strip_obs(&last.3) == strip_obs(&formal)
                {
                    formal_unchanged += 1;
                    let rel = last
                        .2
                        .strip_prefix(&folder)
                        .unwrap_or(&last.2)
                        .to_string_lossy()
                        .replace('\\', "/");
                    update_pointer(&folder, &format!("latest_formal_{nl_ver}.json"), &rel)?;
                    continue;
                }
                let obs_dt = parse_instant(formal["observed_at"].as_str().unwrap())?;
                let stamp = obs_dt.format("%Y%m%dT%H%M%SZ").to_string();
                let formal_dir = storage_dir(&folder, "formal")?;
                let prefix = format!("formal_{nl_ver}_{stamp}");
                let fname = next_filename(&formal_dir, &prefix)?;
                let target = formal_dir.join(&fname);
                write_json_atomic(&target, &formal, true)?;
                let rel = target
                    .strip_prefix(&folder)
                    .unwrap_or(&target)
                    .to_string_lossy()
                    .replace('\\', "/");
                update_pointer(&folder, &format!("latest_formal_{nl_ver}.json"), &rel)?;
                previous.push((utc_text(Some(obs_dt)), fname.clone(), target, formal));
                formal_created += 1;
                new_formals_by_lib
                    .entry(format!("{v}/{lib}"))
                    .or_default()
                    .push(fname);
            }
        }
    }

    result_map.insert("delivery_created".into(), json!(delivery_created));
    result_map.insert("delivery_unchanged".into(), json!(delivery_unchanged));
    result_map.insert("formal_created".into(), json!(formal_created));
    result_map.insert("formal_unchanged".into(), json!(formal_unchanged));
    result_map.insert("raw_versions_walked".into(), json!(raw_walked));
    result_map.insert("raw_versions_skipped".into(), json!(raw_skipped));
    result_map.insert(
        "formal_links_fast_verified".into(),
        json!(formal_stats.formal_links_fast_verified),
    );
    result_map.insert(
        "formal_links_full_resolved".into(),
        json!(formal_stats.formal_links_full_resolved),
    );
    result_map.insert("new_deliveries_by_lib".into(), json!(new_deliveries_by_lib));
    result_map.insert("new_formals_by_lib".into(), json!(new_formals_by_lib));
    result_map.insert("touched_libraries".into(), json!(touched_libraries));
    result_map.insert("source_verifications".into(), json!(source_verifications));
    result_map.insert("warnings".into(), json!(warnings));

    Ok(Value::Object(result_map))
}
