//! Safe flat library paths and controlled 5-subdirectory layout (`delivery`, `formal`, `effective`, `log`, `facts`).

use std::fs;
use std::path::{Path, PathBuf};

use once_cell::sync::Lazy;
use qor_versions::is_symlink;
use regex::Regex;

use crate::error::{Result, SourcesError};
use crate::fnmatch::fnmatch;

static SAFE_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$").unwrap());

pub fn is_safe_name(value: &str) -> bool {
    !value.is_empty() && value != "." && value != ".." && SAFE_RE.is_match(value)
}

pub fn library_folder(work: &Path, vendor: &str, library: &str) -> Result<PathBuf> {
    if !is_safe_name(vendor) || !is_safe_name(library) {
        return Err(SourcesError::Invalid("供应商或库标识不安全".into()));
    }
    let root = fs::canonicalize(work).map_err(|e| SourcesError::Io {
        context: format!("规范化工作区根目录 {}", work.display()),
        source: e,
    })?;
    let folder = root.join("libraries").join(vendor).join(library);
    let mut cur = folder.as_path();
    while cur != root {
        if is_symlink(cur) {
            return Err(SourcesError::Invalid("库目录越界或包含符号链接".into()));
        }
        match cur.parent() {
            Some(p) if p.starts_with(&root) => cur = p,
            _ => return Err(SourcesError::Invalid("库目录越界或包含符号链接".into())),
        }
    }
    Ok(folder)
}

pub fn storage_dir(folder: &Path, name: &str) -> Result<PathBuf> {
    if !matches!(name, "delivery" | "formal" | "effective" | "log" | "facts") {
        return Err(SourcesError::Invalid("目录类别无效".into()));
    }
    let path = folder.join(name);
    if is_symlink(&path) {
        return Err(SourcesError::Invalid("存储目录不能为软链接".into()));
    }
    fs::create_dir_all(&path).map_err(|e| SourcesError::Io {
        context: format!("创建存储目录 {}", path.display()),
        source: e,
    })?;
    Ok(path)
}

/// Match `archive_files(folder, name, pattern)` searching both `<folder>/<pattern>` and `<folder>/<name>/<pattern>`.
pub fn archive_files(folder: &Path, name: &str, pattern: &str) -> Result<Vec<PathBuf>> {
    let dir = folder.join(name);
    if is_symlink(&dir) {
        return Err(SourcesError::Invalid("存储目录不能为软链接".into()));
    }
    let mut out = Vec::new();
    for base in [folder, dir.as_path()] {
        if !base.is_dir() {
            continue;
        }
        let entries = fs::read_dir(base).map_err(|e| SourcesError::Io {
            context: format!("读取目录 {}", base.display()),
            source: e,
        })?;
        for entry in entries.flatten() {
            let fname = entry.file_name();
            if let Some(s) = fname.to_str()
                && fnmatch(s, pattern)
            {
                out.push(entry.path());
            }
        }
    }
    out.sort();
    Ok(out)
}

pub fn log_file(folder: &Path, name: &str) -> Result<PathBuf> {
    let old = folder.join(name);
    if old.exists() || is_symlink(&old) {
        Ok(old)
    } else {
        Ok(storage_dir(folder, "log")?.join(name))
    }
}

pub fn next_filename(folder: &Path, prefix: &str) -> Result<String> {
    if !is_safe_name(prefix) {
        return Err(SourcesError::Invalid("文件名前缀不安全".into()));
    }
    let rx = Regex::new(&format!(r"^{}_(\d+)\.json$", regex::escape(prefix))).unwrap();
    let mut max_num = 0usize;
    if let Ok(entries) = fs::read_dir(folder) {
        for entry in entries.flatten() {
            if let Some(name) = entry.file_name().to_str()
                && let Some(caps) = rx.captures(name)
                && let Ok(n) = caps[1].parse::<usize>()
            {
                max_num = max_num.max(n);
            }
        }
    }
    let mut number = max_num + 1;
    loop {
        let name = format!("{prefix}_{number:03}.json");
        if !folder.join(&name).exists() {
            return Ok(name);
        }
        number += 1;
    }
}
