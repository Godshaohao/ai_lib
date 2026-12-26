//! Read-only source path resolution, lexical normpath, and RAW observations TSV reader.

use std::collections::BTreeMap;
use std::fs;
use std::path::{Component, Path, PathBuf};

use qor_versions::is_symlink;

use crate::error::{Result, SourcesError};

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RawObservation {
    pub size: u64,
    pub mtime_ns: i128,
    pub target: Option<String>,
}

/// Lexical path normalization matching Python `os.path.normpath`.
pub fn normpath(path: &Path) -> PathBuf {
    let mut is_abs = false;
    let mut parts: Vec<std::ffi::OsString> = Vec::new();
    for comp in path.components() {
        match comp {
            Component::RootDir => {
                is_abs = true;
                parts.clear();
            }
            Component::CurDir => {}
            Component::ParentDir => {
                if let Some(last) = parts.last() {
                    if last != ".." {
                        parts.pop();
                    } else if !is_abs {
                        parts.push("..".into());
                    }
                } else if !is_abs {
                    parts.push("..".into());
                }
            }
            Component::Normal(seg) => parts.push(seg.to_os_string()),
            Component::Prefix(p) => parts.push(p.as_os_str().to_os_string()),
        }
    }
    let mut out = PathBuf::new();
    if is_abs {
        out.push("/");
    }
    for seg in parts {
        out.push(seg);
    }
    if out.as_os_str().is_empty() {
        out.push(".");
    }
    out
}

pub fn source_directories(values: &[PathBuf]) -> Result<Vec<PathBuf>> {
    if values.is_empty() {
        return Ok(Vec::new());
    }
    let mut roots = Vec::new();
    for raw in values {
        let canonical = fs::canonicalize(raw).map_err(|e| SourcesError::Io {
            context: format!("解析来源根目录 {}", raw.display()),
            source: e,
        })?;
        if !canonical.is_dir() {
            return Err(SourcesError::Invalid("RAW 根路径必须是目录".into()));
        }
        if !roots.contains(&canonical) {
            roots.push(canonical);
        }
    }
    Ok(roots)
}

pub fn resolve_source(path: &Path, roots: &[PathBuf]) -> Result<PathBuf> {
    let real = fs::canonicalize(path).map_err(|e| {
        if e.raw_os_error() == Some(40) {
            SourcesError::Invalid(format!("来源链接循环: {}", path.display()))
        } else {
            SourcesError::Io {
                context: format!("解析来源路径 {}", path.display()),
                source: e,
            }
        }
    })?;
    if !roots.iter().any(|r| real.starts_with(r)) {
        return Err(SourcesError::Invalid(format!(
            "来源链接超出允许目录: {} → {}",
            path.display(),
            real.display()
        )));
    }
    Ok(real)
}

/// Parse RFC-4180 style TSV line matching Python `csv.reader(..., delimiter='\t')`.
pub fn parse_tsv_row(line: &str) -> Vec<String> {
    let mut fields = Vec::new();
    let mut cur = String::new();
    let mut chars = line.chars().peekable();
    let mut in_quotes = false;
    while let Some(c) = chars.next() {
        if in_quotes {
            if c == '"' {
                if chars.peek() == Some(&'"') {
                    chars.next();
                    cur.push('"');
                } else {
                    in_quotes = false;
                }
            } else {
                cur.push(c);
            }
        } else if c == '"' && cur.is_empty() {
            in_quotes = true;
        } else if c == '\t' {
            fields.push(std::mem::take(&mut cur));
        } else {
            cur.push(c);
        }
    }
    fields.push(cur);
    fields
}

/// Format a TSV row matching Python `csv.writer(..., delimiter='\t', lineterminator='\n')`.
pub fn format_tsv_row(fields: &[String]) -> String {
    let mut out = String::new();
    for (idx, field) in fields.iter().enumerate() {
        if idx > 0 {
            out.push('\t');
        }
        let needs_quote = field.contains('\t')
            || field.contains('"')
            || field.contains('\n')
            || field.contains('\r');
        if needs_quote {
            out.push('"');
            for ch in field.chars() {
                if ch == '"' {
                    out.push_str("\"\"");
                } else {
                    out.push(ch);
                }
            }
            out.push('"');
        } else {
            out.push_str(field);
        }
    }
    out.push('\n');
    out
}

pub fn read_raw_observations(folder: &Path) -> Result<BTreeMap<(String, String), RawObservation>> {
    let root_path = folder.join("raw_observations.tsv");
    let observation = if root_path.exists() || is_symlink(&root_path) {
        root_path
    } else {
        folder.join("log/raw_observations.tsv")
    };
    if is_symlink(&observation) || observation.parent().is_some_and(is_symlink) {
        return Err(SourcesError::Invalid("RAW 观察记录不能为软链接".into()));
    }
    let mut records = BTreeMap::new();
    if observation.is_file() {
        let raw = fs::read_to_string(&observation).map_err(|e| SourcesError::Io {
            context: format!("读取 {}", observation.display()),
            source: e,
        })?;
        for line in raw.lines() {
            if line.is_empty() {
                continue;
            }
            let row = parse_tsv_row(line);
            if row.len() != 5 && row.len() != 6 {
                return Err(SourcesError::Invalid("RAW 观察记录格式无效".into()));
            }
            let size: u64 = row[2]
                .parse()
                .map_err(|_| SourcesError::Invalid("RAW 观察记录格式无效".into()))?;
            let mtime_ns: i128 = row[3]
                .parse()
                .map_err(|_| SourcesError::Invalid("RAW 观察记录格式无效".into()))?;
            let target = if row.len() == 6 && !row[5].is_empty() {
                Some(row[5].clone())
            } else {
                None
            };
            records
                .entry((row[0].clone(), row[1].clone()))
                .or_insert(RawObservation {
                    size,
                    mtime_ns,
                    target,
                });
        }
    }
    Ok(records)
}
