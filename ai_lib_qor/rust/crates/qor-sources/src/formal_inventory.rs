//! Formal (NL) L1 symlink tree discovery, single-lstat link-cache verification, and issue scoping.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs;
use std::os::unix::fs::FileTypeExt;
use std::path::{Component, Path, PathBuf};

use once_cell::sync::Lazy;
use qor_versions::{CancelToken, check_cancel};
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};

use crate::error::Result;
use crate::layout::is_safe_name;
use crate::minimal_delivery::version_date;
use crate::raw_paths::normpath;
use crate::timestamps::utc_text;

static DATE8_PREFIX_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"^\d{8}(?:$|[_-])").unwrap());
static SAFE_CACHE_TOK_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"[^A-Za-z0-9._-]+").unwrap());

pub type RawLookupRecord = (String, String, String, String, String, String);
// (vendor, library, version, view, raw_path, resolved_expected)

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct FormalIssueSource {
    pub vendor: String,
    pub library: String,
    pub version: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct FormalIssue {
    pub path: String,
    pub target: Option<String>,
    pub resolved: Option<String>,
    pub reason: String,
    pub detail: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub sources: Vec<FormalIssueSource>,
}

#[derive(Clone, Debug, Default)]
pub struct FormalStats {
    pub formal_links_fast_verified: usize,
    pub formal_links_full_resolved: usize,
}

pub fn is_version_directory(name: &str) -> bool {
    is_safe_name(name) && (!DATE8_PREFIX_RE.is_match(name) || version_date(name).is_some())
}

pub fn formal_link_cache_path(out: &Path, nl_version: &str) -> PathBuf {
    let raw = if nl_version.is_empty() {
        "NL"
    } else {
        nl_version
    };
    let replaced = SAFE_CACHE_TOK_RE.replace_all(raw, "_");
    let trimmed = replaced.trim_matches('_');
    let tok = if trimmed.is_empty() { "NL" } else { trimmed };
    out.join(format!(".formal_link_cache_{tok}.json"))
}

pub fn load_formal_link_cache(
    out: &Path,
    nl_version: &str,
    root_str: &str,
) -> HashMap<String, (String, String)> {
    let cpath = formal_link_cache_path(out, nl_version);
    if !cpath.is_file() || qor_versions::is_symlink(&cpath) {
        return HashMap::new();
    }
    let Ok(raw) = fs::read_to_string(&cpath) else {
        return HashMap::new();
    };
    let Ok(doc) = serde_json::from_str::<Value>(&raw) else {
        return HashMap::new();
    };
    if doc.get("version").and_then(Value::as_str) != Some("1")
        || doc.get("nl_root").and_then(Value::as_str) != Some(root_str)
    {
        return HashMap::new();
    }
    let Some(links) = doc.get("links").and_then(Value::as_object) else {
        return HashMap::new();
    };
    let mut out_map = HashMap::with_capacity(links.len());
    for (rel, pair) in links {
        if let Some(arr) = pair.as_array()
            && arr.len() == 2
            && let (Some(a), Some(b)) = (arr[0].as_str(), arr[1].as_str())
        {
            out_map.insert(rel.clone(), (a.to_string(), b.to_string()));
        }
    }
    out_map
}

pub fn raw_library_scopes(paths: &[&Path], roots: &[PathBuf]) -> BTreeSet<(String, String)> {
    let mut scopes = BTreeSet::new();
    for path in paths {
        for root in roots {
            if let Ok(rel) = path.strip_prefix(root) {
                let parts: Vec<&str> = rel
                    .components()
                    .filter_map(|c| match c {
                        Component::Normal(s) => s.to_str(),
                        _ => None,
                    })
                    .collect();
                if parts.len() >= 2 && is_safe_name(parts[0]) && is_safe_name(parts[1]) {
                    scopes.insert((parts[0].to_string(), parts[1].to_string()));
                }
            }
        }
    }
    scopes
}

fn rel_posix(path: &Path, root: &Path) -> String {
    path.strip_prefix(root)
        .unwrap_or(path)
        .components()
        .filter_map(|c| match c {
            Component::Normal(s) => s.to_str(),
            _ => None,
        })
        .collect::<Vec<_>>()
        .join("/")
}

struct WalkEntry {
    path: PathBuf,
    projected_source: Option<PathBuf>,
}

#[allow(clippy::too_many_arguments)]
fn walk_formal_files(
    root: &Path,
    raw_roots: &[PathBuf],
    link_roots: &[PathBuf],
    scope: Option<&(String, String)>,
    excluded: &HashSet<String>,
    independent: &mut Vec<(String, String, String, String)>,
    unresolved: &mut Vec<FormalIssue>,
    cancel: Option<&CancelToken>,
) -> Result<Vec<WalkEntry>> {
    let mut record_issue =
        |path: &Path, target: Option<String>, resolved: Option<String>, reason: &str, msg: String| {
            unresolved.push(FormalIssue {
                path: rel_posix(path, root),
                target,
                resolved,
                reason: reason.to_string(),
                detail: msg,
                sources: Vec::new(),
            });
        };

    let ip = root.join("IP");
    let scan_root = match fs::symlink_metadata(&ip) {
        Ok(meta) => {
            if !meta.file_type().is_dir() {
                record_issue(
                    &ip,
                    None,
                    None,
                    "DIRECTORY_ERROR",
                    "NL IP 入口必须为普通目录".into(),
                );
                return Ok(Vec::new());
            }
            ip
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => root.to_path_buf(),
        Err(e) => {
            record_issue(
                &ip,
                None,
                None,
                "DIRECTORY_ERROR",
                format!("无法读取 NL IP 入口: {e}"),
            );
            return Ok(Vec::new());
        }
    };

    let mut allowed = Vec::with_capacity(raw_roots.len() + link_roots.len());
    allowed.extend_from_slice(raw_roots);
    allowed.extend_from_slice(link_roots);

    let mut yielded = Vec::new();
    let mut initial_ancestors = HashSet::new();
    initial_ancestors.insert(scan_root.clone());
    let mut pending: Vec<(PathBuf, PathBuf, Option<PathBuf>, HashSet<PathBuf>)> = vec![(
        scan_root.clone(),
        scan_root,
        None,
        initial_ancestors,
    )];

    while let Some((logical, directory, raw_dir, ancestors)) = pending.pop() {
        check_cancel(cancel, "L1 Formal 盘点已由用户终止")?;
        let read_dir = match fs::read_dir(&directory) {
            Ok(rd) => rd,
            Err(e) => {
                record_issue(
                    &logical,
                    raw_dir.as_ref().map(|p| p.to_string_lossy().into_owned()),
                    None,
                    "DIRECTORY_ERROR",
                    format!("NL 目录不可读取: {e}"),
                );
                continue;
            }
        };
        let mut children: Vec<fs::DirEntry> = Vec::new();
        let mut rd_err = None;
        for item in read_dir {
            match item {
                Ok(ent) => children.push(ent),
                Err(e) => {
                    rd_err = Some(e);
                    break;
                }
            }
        }
        if let Some(e) = rd_err {
            record_issue(
                &logical,
                raw_dir.as_ref().map(|p| p.to_string_lossy().into_owned()),
                None,
                "DIRECTORY_ERROR",
                format!("NL 目录不可读取: {e}"),
            );
            continue;
        }
        children.sort_by_key(|e| e.file_name());

        let mut subdirs = Vec::new();
        for (idx, entry) in children.into_iter().enumerate() {
            if idx % 256 == 0 {
                check_cancel(cancel, "L1 Formal 盘点已由用户终止")?;
            }
            let name = entry.file_name();
            let path = logical.join(&name);
            let rel = rel_posix(&path, root);
            if excluded.contains(&rel) {
                independent.push((rel, String::new(), String::new(), "NL_ONLY:EXCLUDED".into()));
                continue;
            }
            let actual = entry.path();
            let source = raw_dir.as_ref().map(|d| d.join(&name));
            let mut target = source.as_ref().map(|p| p.to_string_lossy().into_owned());

            let ftype = match entry.file_type() {
                Ok(ft) => ft,
                Err(e) => {
                    if target.is_none() {
                        target = fs::read_link(&actual)
                            .ok()
                            .map(|p| p.to_string_lossy().into_owned());
                    }
                    record_issue(
                        &path,
                        target,
                        Some(actual.to_string_lossy().into_owned()),
                        "DIRECTORY_ERROR",
                        format!("无法读取 NL 目录成员: {e}"),
                    );
                    continue;
                }
            };

            if ftype.is_dir() && !ftype.is_symlink() {
                let mut next_anc = ancestors.clone();
                next_anc.insert(actual.clone());
                subdirs.push((path, actual, source, next_anc));
                continue;
            }
            if !ftype.is_symlink() {
                yielded.push(WalkEntry {
                    path,
                    projected_source: source,
                });
                continue;
            }

            // Symlink: determine whether it resolves to a directory.
            let is_link_dir = match fs::metadata(&actual) {
                Ok(m) => m.is_dir(),
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => false,
                Err(e) if e.raw_os_error() == Some(40) => false, // ELOOP -> let file phase report UNRESOLVED
                Err(e) => {
                    if target.is_none() {
                        target = fs::read_link(&actual)
                            .ok()
                            .map(|p| p.to_string_lossy().into_owned());
                    }
                    record_issue(
                        &path,
                        target,
                        Some(actual.to_string_lossy().into_owned()),
                        "DIRECTORY_ERROR",
                        format!("无法读取 NL 目录成员: {e}"),
                    );
                    continue;
                }
            };

            if !is_link_dir {
                yielded.push(WalkEntry {
                    path,
                    projected_source: source,
                });
                continue;
            }

            // Directory symlink expansion
            let link_text = match fs::read_link(&actual) {
                Ok(lt) => lt,
                Err(e) => {
                    record_issue(
                        &path,
                        target,
                        None,
                        "DIRECTORY_SYMLINK",
                        format!("NL 目录链接无法展开: {e}"),
                    );
                    continue;
                }
            };
            let link_text_str = link_text.to_string_lossy().into_owned();
            let target_str = target.unwrap_or_else(|| link_text_str.clone());
            let textual = normpath(&actual.parent().unwrap_or(root).join(&link_text));
            let resolved = match fs::canonicalize(&actual) {
                Ok(r) => r,
                Err(e) => {
                    record_issue(
                        &path,
                        Some(target_str),
                        None,
                        "DIRECTORY_SYMLINK",
                        format!("NL 目录链接无法展开: {e}"),
                    );
                    continue;
                }
            };

            let eff_source = source.unwrap_or_else(|| {
                if !raw_library_scopes(&[textual.as_path()], raw_roots).is_empty() {
                    textual.clone()
                } else {
                    resolved.clone()
                }
            });
            let owners = raw_library_scopes(&[eff_source.as_path()], raw_roots);
            if let Some(sc) = scope
                && !owners.is_empty()
                && !owners.contains(sc)
            {
                continue;
            }
            if owners.is_empty() && !raw_roots.iter().any(|raw| resolved.starts_with(raw)) {
                independent.push((
                    rel,
                    target_str,
                    resolved.to_string_lossy().into_owned(),
                    "NL_ONLY:DIRECTORY_LINK".into(),
                ));
                continue;
            }
            if owners.is_empty() || !allowed.iter().any(|raw| resolved.starts_with(raw)) {
                if !owners.is_empty() {
                    record_issue(
                        &path,
                        Some(eff_source.to_string_lossy().into_owned()),
                        Some(resolved.to_string_lossy().into_owned()),
                        "RAW_EXTERNAL_TARGET",
                        "RAW 目录软链的最终目标位于已配置来源路径之外".into(),
                    );
                } else {
                    record_issue(
                        &path,
                        Some(target_str),
                        Some(resolved.to_string_lossy().into_owned()),
                        "DIRECTORY_SYMLINK",
                        "NL 目录链接范围无法确认".into(),
                    );
                }
                continue;
            }
            if ancestors.contains(&resolved) {
                record_issue(
                    &path,
                    Some(eff_source.to_string_lossy().into_owned()),
                    Some(resolved.to_string_lossy().into_owned()),
                    "DIRECTORY_CYCLE",
                    "NL 目录链接循环".into(),
                );
                continue;
            }
            let mut next_anc = ancestors.clone();
            next_anc.insert(resolved.clone());
            subdirs.push((path, resolved, Some(eff_source), next_anc));
        }
        for sd in subdirs.into_iter().rev() {
            pending.push(sd);
        }
    }

    Ok(yielded)
}

#[allow(clippy::too_many_arguments)]
pub fn inventory_formal(
    root: &Path,
    lookup: &HashMap<String, BTreeSet<RawLookupRecord>>,
    nl_version: &str,
    unresolved: &mut Vec<FormalIssue>,
    independent: &mut Vec<(String, String, String, String)>,
    raw_roots: &[PathBuf],
    link_roots: &[PathBuf],
    excluded: &HashSet<String>,
    version_failures: &HashMap<(String, String, String), String>,
    registered_versions: &HashSet<(String, String, String)>,
    scope: Option<&(String, String)>,
    link_cache: &HashMap<String, (String, String)>,
    mut next_link_cache: Option<&mut BTreeMap<String, [String; 2]>>,
    formal_stats: &mut FormalStats,
    cancel: Option<&CancelToken>,
) -> Result<Vec<Value>> {
    // (vendor, library) -> view -> version -> Vec<link Value>
    let mut groups: BTreeMap<(String, String), BTreeMap<String, BTreeMap<String, Vec<Value>>>> =
        BTreeMap::new();
    let scope_dirs: Vec<PathBuf> = if let Some((sv, sl)) = scope {
        raw_roots
            .iter()
            .map(|r| {
                let p = r.join(sv).join(sl);
                fs::canonicalize(&p).unwrap_or(p)
            })
            .collect()
    } else {
        Vec::new()
    };

    let entries = walk_formal_files(
        root,
        raw_roots,
        link_roots,
        scope,
        excluded,
        independent,
        unresolved,
        cancel,
    )?;

    let mut fast_verified = 0usize;
    let mut full_resolved = 0usize;

    for WalkEntry {
        path,
        projected_source,
    } in entries
    {
        let rel = rel_posix(&path, root);
        let is_link = qor_versions::is_symlink(&path);
        if projected_source.is_none() && !is_link {
            if path.is_file() {
                independent.push((
                    rel,
                    String::new(),
                    path.to_string_lossy().into_owned(),
                    "NL_ONLY:FILE".into(),
                ));
            }
            continue;
        }

        let target = if let Some(ps) = &projected_source {
            ps.to_string_lossy().into_owned()
        } else {
            match fs::read_link(&path) {
                Ok(t) => t.to_string_lossy().into_owned(),
                Err(e) => {
                    unresolved.push(FormalIssue {
                        path: rel,
                        target: None,
                        resolved: None,
                        reason: "READLINK_ERROR".into(),
                        detail: e.to_string(),
                        sources: Vec::new(),
                    });
                    continue;
                }
            }
        };

        let textual = normpath(&path.parent().unwrap_or(root).join(&target));
        let textual_str = textual.to_string_lossy().into_owned();
        let owners = raw_library_scopes(&[textual.as_path()], raw_roots);
        if let Some(sc) = scope
            && !owners.is_empty()
            && !owners.contains(sc)
        {
            continue;
        }

        let mut resolved: Option<PathBuf> = None;
        let mut resolved_str: Option<String> = None;

        if projected_source.is_none()
            && let Some((c_target, c_resolved)) = link_cache.get(&rel)
            && c_target == &target
            && c_resolved == &textual_str
            && let Ok(meta) = fs::symlink_metadata(&textual)
            && meta.file_type().is_file()
            && !meta.file_type().is_symlink()
        {
            resolved = Some(textual.clone());
            resolved_str = Some(textual_str.clone());
            fast_verified += 1;
        }

        if resolved.is_none() {
            full_resolved += 1;
            match fs::canonicalize(&path) {
                Ok(r) => {
                    let is_reg = fs::metadata(&r)
                        .map(|m| m.is_file() && !m.file_type().is_socket() && !m.file_type().is_fifo())
                        .unwrap_or(false);
                    if !is_reg {
                        unresolved.push(FormalIssue {
                            path: rel,
                            target: Some(target),
                            resolved: None,
                            reason: "UNRESOLVED".into(),
                            detail: "目标不是普通文件".into(),
                            sources: Vec::new(),
                        });
                        continue;
                    }
                    resolved_str = Some(r.to_string_lossy().into_owned());
                    resolved = Some(r);
                }
                Err(e) => {
                    unresolved.push(FormalIssue {
                        path: rel,
                        target: Some(target),
                        resolved: None,
                        reason: "UNRESOLVED".into(),
                        detail: e.to_string(),
                        sources: Vec::new(),
                    });
                    continue;
                }
            }
        }

        let resolved = resolved.unwrap();
        let resolved_str = resolved_str.unwrap();

        if projected_source.is_none()
            && let Some(cache_out) = next_link_cache.as_deref_mut()
            && resolved_str == textual_str
        {
            cache_out.insert(rel.clone(), [target.clone(), resolved_str.clone()]);
        }

        let direct: Vec<&RawLookupRecord> = lookup
            .get(&textual_str)
            .map(|set| set.iter().filter(|item| item.4 == textual_str).collect())
            .unwrap_or_default();

        let matches: Vec<&RawLookupRecord> = if !direct.is_empty() {
            direct
                .iter()
                .copied()
                .filter(|item| item.5 == resolved_str)
                .collect()
        } else {
            lookup
                .get(&resolved_str)
                .map(|set| set.iter().collect())
                .unwrap_or_default()
        };

        if !direct.is_empty() && matches.is_empty() {
            unresolved.push(FormalIssue {
                path: rel,
                target: Some(target),
                resolved: Some(resolved_str),
                reason: "RAW_TARGET_CHANGED".into(),
                detail: "当前目标与归档的 RAW 链接证据不同".into(),
                sources: Vec::new(),
            });
            continue;
        }

        if direct.is_empty()
            && let Some((sv, sl)) = scope
            && raw_roots.iter().any(|raw| textual.starts_with(raw))
            && !raw_roots
                .iter()
                .zip(scope_dirs.iter())
                .any(|(raw, sd)| textual.starts_with(raw.join(sv).join(sl)) || textual.starts_with(sd))
        {
            continue;
        }

        if matches.is_empty()
            && !raw_roots
                .iter()
                .any(|raw| resolved.starts_with(raw) || textual.starts_with(raw))
        {
            independent.push((rel, target, resolved_str, "NL_ONLY:LINK".into()));
            continue;
        }

        if matches.len() != 1 {
            let (reason, detail) = if !matches.is_empty() {
                (
                    "AMBIGUOUS".to_string(),
                    "同一目标匹配到多个已登记来源".to_string(),
                )
            } else {
                unmatched_formal_reason(
                    &textual,
                    &resolved,
                    raw_roots,
                    link_roots,
                    version_failures,
                    registered_versions,
                )
            };
            unresolved.push(FormalIssue {
                path: rel,
                target: Some(target),
                resolved: Some(resolved_str),
                reason,
                detail,
                sources: Vec::new(),
            });
            continue;
        }

        let (vendor, library, version, view, raw_path, _) = matches[0];
        let mut link = Map::new();
        link.insert("path".into(), json!(rel));
        link.insert("target".into(), json!(target));
        link.insert("resolved".into(), json!(resolved_str));
        if raw_path != &resolved_str {
            link.insert("raw_path".into(), json!(raw_path));
        }
        groups
            .entry((vendor.clone(), library.clone()))
            .or_default()
            .entry(view.clone())
            .or_default()
            .entry(version.clone())
            .or_default()
            .push(Value::Object(link));
    }

    formal_stats.formal_links_fast_verified = fast_verified;
    formal_stats.formal_links_full_resolved = full_resolved;

    let at = utc_text(None);
    let root_str = root.to_string_lossy().into_owned();
    let mut out = Vec::with_capacity(groups.len());
    for ((vendor, library), views) in groups {
        let mut views_obj = Map::new();
        for (v, versions) in views {
            let mut vers_obj = Map::new();
            for (ver, links) in versions {
                vers_obj.insert(ver, Value::Array(links));
            }
            views_obj.insert(v, Value::Object(vers_obj));
        }
        out.push(json!({
            "version": nl_version,
            "vendor": vendor,
            "library": library,
            "root": root_str,
            "observed_at": at,
            "views": Value::Object(views_obj),
        }));
    }
    Ok(out)
}

pub fn raw_issue_sources(
    paths: &[&Path],
    roots: &[PathBuf],
    directory: bool,
) -> BTreeSet<(String, String, String)> {
    let mut sources = BTreeSet::new();
    for path in paths {
        for root in roots {
            if let Ok(rel) = path.strip_prefix(root) {
                let parts: Vec<&str> = rel
                    .components()
                    .filter_map(|c| match c {
                        Component::Normal(s) => s.to_str(),
                        _ => None,
                    })
                    .collect();
                if parts.len() >= 2 && is_safe_name(parts[0]) && is_safe_name(parts[1]) {
                    let min_len = if directory { 3 } else { 4 };
                    let version = if parts.len() >= min_len && is_version_directory(parts[2]) {
                        parts[2].to_string()
                    } else {
                        String::new()
                    };
                    sources.insert((parts[0].to_string(), parts[1].to_string(), version));
                }
            }
        }
    }
    sources
}

pub fn unmatched_formal_reason(
    textual: &Path,
    resolved: &Path,
    raw_roots: &[PathBuf],
    link_roots: &[PathBuf],
    version_failures: &HashMap<(String, String, String), String>,
    registered: &HashSet<(String, String, String)>,
) -> (String, String) {
    let mut candidates = raw_issue_sources(&[textual], raw_roots, false);
    if candidates.is_empty() {
        candidates = raw_issue_sources(&[resolved], raw_roots, false);
    }
    if !candidates.is_empty()
        && !raw_roots
            .iter()
            .chain(link_roots.iter())
            .any(|root| resolved.starts_with(root))
    {
        return (
            "RAW_EXTERNAL_TARGET".into(),
            "RAW 逻辑路径的最终目标位于已配置来源路径之外".into(),
        );
    }
    let mut failures: Vec<&String> = candidates
        .iter()
        .filter_map(|k| version_failures.get(k))
        .collect();
    failures.sort();
    if let Some(first) = failures.first() {
        return ("RAW_VERSION_INCOMPLETE".into(), (*first).clone());
    }
    if !candidates.is_empty() && candidates.iter().all(|k| k.2.is_empty()) {
        return (
            "RAW_UNVERSIONED".into(),
            "目标位于库根，缺少版本目录".into(),
        );
    }
    if !candidates.is_empty() && candidates.iter().all(|k| !registered.contains(k)) {
        return (
            "RAW_VERSION_UNREGISTERED".into(),
            "当前没有对应的已登记 RAW Delivery".into(),
        );
    }
    if !candidates.is_empty() {
        return (
            "RAW_MEMBER_NOT_ARCHIVED".into(),
            "已登记交付未包含该文件，检查交付清单和忽略配置".into(),
        );
    }
    (
        "UNMATCHED".into(),
        "没有找到可核对的 RAW 来源路径".into(),
    )
}

pub fn formal_issue_scopes(
    root: &Path,
    unresolved: &mut [FormalIssue],
    raw_roots: &[PathBuf],
    lookup: &HashMap<String, BTreeSet<RawLookupRecord>>,
) -> (BTreeSet<(String, String)>, bool, HashSet<PathBuf>) {
    let mut blocked = BTreeSet::new();
    let mut stage_blocked = false;
    let mut problem_paths = HashSet::new();

    for issue in unresolved.iter_mut() {
        let path = root.join(&issue.path);
        problem_paths.insert(path.clone());
        let mut paths = Vec::new();
        if let Some(t) = &issue.target {
            paths.push(normpath(&path.parent().unwrap_or(root).join(t)));
        }
        if let Some(r) = &issue.resolved {
            paths.push(PathBuf::from(r));
        }
        let path_refs: Vec<&Path> = paths.iter().map(PathBuf::as_path).collect();
        let mut sources =
            raw_issue_sources(&path_refs, raw_roots, issue.reason.starts_with("DIRECTORY_"));
        for p in &paths {
            let key = p.to_string_lossy().into_owned();
            if let Some(recs) = lookup.get(&key) {
                for rec in recs {
                    sources.insert((rec.0.clone(), rec.1.clone(), rec.2.clone()));
                }
            }
        }
        let owners: BTreeSet<(String, String)> =
            sources.iter().map(|s| (s.0.clone(), s.1.clone())).collect();
        issue.sources = sources
            .into_iter()
            .map(|(vendor, library, version)| FormalIssueSource {
                vendor,
                library,
                version,
            })
            .collect();
        blocked.extend(owners.iter().cloned());
        if owners.is_empty() {
            stage_blocked = true;
        }
    }

    (blocked, stage_blocked, problem_paths)
}

pub fn formal_snapshot_touches_issue(snapshot: &Value, problem_paths: &HashSet<PathBuf>) -> bool {
    let Some(root_str) = snapshot.get("root").and_then(Value::as_str) else {
        return false;
    };
    let root = Path::new(root_str);
    let Some(views) = snapshot.get("views").and_then(Value::as_object) else {
        return false;
    };
    for versions in views.values() {
        let Some(vmap) = versions.as_object() else {
            continue;
        };
        for links in vmap.values() {
            let Some(arr) = links.as_array() else {
                continue;
            };
            for link in arr {
                if let Some(rel) = link.get("path").and_then(Value::as_str) {
                    let path = root.join(rel);
                    if problem_paths.contains(&path) {
                        return true;
                    }
                    let mut cur = path.parent();
                    while let Some(parent) = cur {
                        if problem_paths.contains(parent) {
                            return true;
                        }
                        cur = parent.parent();
                    }
                }
            }
        }
    }
    false
}
