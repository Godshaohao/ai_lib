//! L3 FileIndex builder (`file_index.json`) and `file_index_manifest.v2` cache validation,
//! 100% schema- and manifest-compatible with `application/minimal_file_index.py`.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::os::unix::fs::MetadataExt;
use std::path::{Component, Path, PathBuf};

use qor_sources::config_reader::read_registration_times;
use qor_sources::layout::{archive_files, library_folder};
use qor_sources::minimal_delivery::order_deliveries;
use qor_sources::raw_paths::normpath;
use qor_sources::timestamps::{parse_instant, utc_text};
use qor_versions::{
    CanonicalMode, canonical_sha256_hex, is_symlink, lock_dir, read_json_readonly, sha256_hex,
    validate_schema, write_json_atomic,
};
use regex::Regex;
use serde_json::{Map, Value, json};

use crate::error::{AppError, Result};
use crate::file_identity::{
    analyze_delivery_identities, delivery_views_from_value, format_logical_key,
    identity_semantics_sha256,
};
use crate::minimal_effective::{load_deliveries, load_effective_history};
use crate::path_config::{
    effective_path_normalization, effective_scope_digest, path_normalization_digest,
    registration_times_digest,
};

pub const FILE_INDEX_MANIFEST_SCHEMA: &str = "file_index_manifest.v2";

fn validate_relative(value: &str) -> Result<&str> {
    let p = Path::new(value);
    if value.is_empty()
        || value.contains('\\')
        || p.is_absolute()
        || value.split('/').any(|seg| seg.is_empty() || seg == "." || seg == "..")
    {
        return Err(AppError::Invalid("文件相对路径无效".into()));
    }
    Ok(value)
}

fn validate_root(value: &str) -> Result<&str> {
    let p = Path::new(value);
    if !p.is_absolute() || normpath(p) != p {
        return Err(AppError::Invalid("来源根路径无效".into()));
    }
    Ok(value)
}

/// Build the complete L3 `file_index.json` document from immutable L1 Delivery, L1 Formal, and L2 Effective archives.
pub fn build_index(work: &Path, vendor: &str, library: &str) -> Result<Value> {
    let folder = library_folder(work, vendor, library)?;
    let deliveries_map = load_deliveries(&folder, vendor, library)?;
    if deliveries_map.is_empty() {
        return Err(AppError::Invalid("没有来源交付".into()));
    }
    let times = read_registration_times(work, vendor, library)?;
    let ordered = order_deliveries(
        &deliveries_map.values().cloned().collect::<Vec<_>>(),
        &times,
    )?;
    let norm_policy = effective_path_normalization(work, vendor, library)?;

    let mut out_deliveries: Vec<Value> = Vec::with_capacity(ordered.len());
    let mut out_snapshots: Vec<Value> = Vec::new();
    let mut out_revisions: Vec<String> = Vec::new();

    // view -> rel_path -> entry Map
    let mut views_map: BTreeMap<String, BTreeMap<String, Map<String, Value>>> = BTreeMap::new();
    let mut known: HashMap<(String, String, String), String> = HashMap::new();

    for d in &ordered {
        let root_str = validate_root(d["root"].as_str().unwrap_or(""))?.to_string();
        let ver = d["version"].as_str().unwrap().to_string();
        let d_views = delivery_views_from_value(&d["views"]);
        let id_info = analyze_delivery_identities(&d_views, &norm_policy);

        let mut d_entry = json!({
            "version": ver,
            "version_date": d["version_date"],
            "root": root_str,
        });
        if !id_info.detected_strip_prefix.is_empty() {
            d_entry["strip_prefix"] = json!(id_info.detected_strip_prefix);
        }
        out_deliveries.push(d_entry);

        for (view, paths) in &d_views {
            for rel in paths {
                validate_relative(rel)?;
                let key = (view.clone(), ver.clone(), rel.clone());
                if known.contains_key(&key) {
                    return Err(AppError::Invalid("同一来源文件重复".into()));
                }
                let absolute = format!("{root_str}/{rel}");
                known.insert(key, absolute.clone());

                let entry = views_map
                    .entry(view.clone())
                    .or_default()
                    .entry(rel.clone())
                    .or_insert_with(|| {
                        let mut m = Map::new();
                        m.insert("raw".into(), Value::Array(Vec::new()));
                        m.insert("nl".into(), Value::Array(Vec::new()));
                        m.insert("effective".into(), Value::Array(Vec::new()));
                        m
                    });
                entry
                    .get_mut("raw")
                    .and_then(Value::as_array_mut)
                    .unwrap()
                    .push(json!({"version": ver, "path": absolute}));
                let canon = id_info
                    .by_rel
                    .get(&(view.clone(), rel.clone()))
                    .cloned()
                    .unwrap_or_else(|| rel.clone());
                entry.insert("canonical_path".into(), json!(canon));
                entry.insert("logical_key".into(), json!(format_logical_key(view, &canon)));
            }
        }
    }

    // Formal snapshots
    let mut snapshots = Vec::new();
    for p in archive_files(&folder, "formal", "formal_*.json")? {
        if is_symlink(&p) {
            return Err(AppError::Invalid("正式快照不能为软链接".into()));
        }
        let f = read_json_readonly(&p, Some("formal_path"))?;
        if f.get("vendor").and_then(Value::as_str) != Some(vendor)
            || f.get("library").and_then(Value::as_str) != Some(library)
        {
            return Err(AppError::Invalid("正式快照范围或格式不正确".into()));
        }
        let dt = parse_instant(f["observed_at"].as_str().unwrap_or(""))?;
        let name = p.file_name().unwrap().to_string_lossy().into_owned();
        snapshots.push((dt, name, (*f).clone()));
    }
    snapshots.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| a.1.cmp(&b.1)));

    for (_, snapshot_id, f) in snapshots {
        let root_str = validate_root(f["root"].as_str().unwrap_or(""))?.to_string();
        let nl_ver = f["version"].as_str().unwrap().to_string();
        let obs_at = f["observed_at"].as_str().unwrap().to_string();
        out_snapshots.push(json!({
            "snapshot_id": snapshot_id,
            "nl_version": nl_ver,
            "observed_at": obs_at,
            "root": root_str,
        }));

        if let Some(fviews) = f.get("views").and_then(Value::as_object) {
            for (view, versions) in fviews {
                let Some(vmap) = versions.as_object() else {
                    continue;
                };
                for (ver, links) in vmap {
                    let d = deliveries_map
                        .get(ver)
                        .ok_or_else(|| AppError::Invalid("正式来源版本不存在".into()))?;
                    let raw_root = Path::new(validate_root(d["root"].as_str().unwrap_or(""))?);
                    let Some(arr) = links.as_array() else {
                        continue;
                    };
                    for link in arr {
                        let link_rel = validate_relative(link["path"].as_str().unwrap_or(""))?;
                        let resolved = validate_root(link["resolved"].as_str().unwrap_or(""))?;
                        let raw_path = validate_root(
                            link.get("raw_path")
                                .and_then(Value::as_str)
                                .unwrap_or(resolved),
                        )?;
                        let raw_p = Path::new(raw_path);
                        let rel = raw_p
                            .strip_prefix(raw_root)
                            .map_err(|_| AppError::Invalid("正式来源不在记录的版本目录".into()))?
                            .components()
                            .filter_map(|c| match c {
                                Component::Normal(s) => s.to_str(),
                                _ => None,
                            })
                            .collect::<Vec<_>>()
                            .join("/");
                        validate_relative(&rel)?;
                        if known.get(&(view.clone(), ver.clone(), rel.clone())).map(String::as_str)
                            != Some(raw_path)
                        {
                            return Err(AppError::Invalid("正式来源不在交付清单中".into()));
                        }
                        let link_target = link["target"]
                            .as_str()
                            .ok_or_else(|| AppError::Invalid("正式链接目标无效".into()))?;
                        let link_path = format!("{root_str}/{link_rel}");
                        let textual = if Path::new(link_target).is_absolute() {
                            normpath(Path::new(link_target))
                        } else {
                            let parent = Path::new(&link_path).parent().unwrap_or(Path::new(&root_str));
                            normpath(&parent.join(link_target))
                        };
                        let has_raw_path = link.get("raw_path").is_some();
                        let source_match =
                            if textual.to_string_lossy() == resolved || has_raw_path {
                                "MATCHED_RAW"
                            } else {
                                "UNVERIFIED"
                            };
                        let mut row = json!({
                            "snapshot_id": snapshot_id,
                            "version": nl_ver,
                            "observed_at": obs_at,
                            "link_path": link_path,
                            "link_target": link_target,
                            "resolved_path": resolved,
                            "source_match": source_match,
                        });
                        if has_raw_path {
                            row["raw_path"] = json!(raw_path);
                        }
                        views_map
                            .get_mut(view)
                            .and_then(|m| m.get_mut(&rel))
                            .unwrap()
                            .get_mut("nl")
                            .and_then(Value::as_array_mut)
                            .unwrap()
                            .push(row);
                    }
                }
            }
        }
    }

    // Effective revisions (single-track physical history)
    for (_, _, effective) in load_effective_history(&folder, library, None)? {
        if effective.get("vendor").and_then(Value::as_str) != Some(vendor)
            || effective.get("library").and_then(Value::as_str) != Some(library)
        {
            return Err(AppError::Invalid("有效版本范围不一致".into()));
        }
        let rev = effective["revision"].as_str().unwrap().to_string();
        out_revisions.push(rev.clone());
        let mut seen = HashSet::new();
        if let Some(eviews) = effective.get("views").and_then(Value::as_object) {
            for (view, versions) in eviews {
                let Some(vmap) = versions.as_object() else {
                    continue;
                };
                for (ver, paths) in vmap {
                    let Some(arr) = paths.as_array() else {
                        continue;
                    };
                    for rel in arr.iter().filter_map(Value::as_str) {
                        validate_relative(rel)?;
                        if !seen.insert((view.clone(), rel.to_string())) {
                            return Err(AppError::Invalid("有效文件成员重复".into()));
                        }
                        let source = known
                            .get(&(view.clone(), ver.clone(), rel.to_string()))
                            .ok_or_else(|| AppError::Invalid("有效版本来源不在交付清单中".into()))?;
                        views_map
                            .get_mut(view)
                            .and_then(|m| m.get_mut(rel))
                            .unwrap()
                            .get_mut("effective")
                            .and_then(Value::as_array_mut)
                            .unwrap()
                            .push(json!({
                                "revision": rev,
                                "version": ver,
                                "path": source,
                            }));
                    }
                }
            }
        }
    }

    let mut views_json = Map::new();
    for (v, files) in views_map {
        let mut fobj = Map::new();
        for (rel, entry) in files {
            fobj.insert(rel, Value::Object(entry));
        }
        views_json.insert(v, Value::Object(fobj));
    }

    let index = json!({
        "vendor": vendor,
        "library": library,
        "deliveries": out_deliveries,
        "nl_snapshots": out_snapshots,
        "revisions": out_revisions,
        "views": Value::Object(views_json),
    });
    validate_schema(&index, "file_index_path")?;
    Ok(index)
}

fn archive_candidates(folder: &Path, library: &str) -> Result<Vec<PathBuf>> {
    if !folder.is_dir() {
        return Ok(Vec::new());
    }
    let eff_re = Regex::new(&format!(r"^effective_{}_(\d+)\.json$", regex::escape(library))).unwrap();
    let mut set: BTreeMap<String, PathBuf> = BTreeMap::new();
    for p in archive_files(folder, "delivery", "delivery_*.json")? {
        let rel = p.strip_prefix(folder).unwrap_or(&p).to_string_lossy().replace('\\', "/");
        set.insert(rel, p);
    }
    for p in archive_files(folder, "formal", "formal_*.json")? {
        let rel = p.strip_prefix(folder).unwrap_or(&p).to_string_lossy().replace('\\', "/");
        set.insert(rel, p);
    }
    for p in archive_files(folder, "effective", &format!("effective_{library}_*.json"))? {
        if let Some(name) = p.file_name().and_then(|s| s.to_str())
            && eff_re.is_match(name)
        {
            let rel = p.strip_prefix(folder).unwrap_or(&p).to_string_lossy().replace('\\', "/");
            set.insert(rel, p);
        }
    }
    Ok(set.into_values().collect())
}

fn archive_fingerprint(work: &Path, vendor: &str, library: &str, folder: &Path) -> Result<(String, Value)> {
    let mut files_meta = Map::new();
    let mut digest_rows: Vec<Value> = Vec::new();
    for entry in archive_candidates(folder, library)? {
        let rel = entry
            .strip_prefix(folder)
            .unwrap_or(&entry)
            .to_string_lossy()
            .replace('\\', "/");
        if is_symlink(&entry) || !entry.is_file() {
            return Err(AppError::Invalid(format!("归档记录不能为软链接: {rel}")));
        }
        let raw = fs::read(&entry).map_err(|e| AppError::Io {
            context: format!("读取归档 {rel}"),
            source: e,
        })?;
        let st = fs::metadata(&entry).map_err(|e| AppError::Io {
            context: format!("读取归档元数据 {rel}"),
            source: e,
        })?;
        let mtime_ns = (st.mtime() as i128) * 1_000_000_000 + (st.mtime_nsec() as i128);
        let ctime_ns = (st.ctime() as i128) * 1_000_000_000 + (st.ctime_nsec() as i128);
        let sha = sha256_hex(&raw);
        files_meta.insert(
            rel.clone(),
            json!({
                "sha256": sha,
                "size": st.size(),
                "mtime_ns": mtime_ns,
                "ctime_ns": ctime_ns,
                "ino": st.ino(),
            }),
        );
        digest_rows.push(json!([rel, sha]));
    }
    let reg_sha = registration_times_digest(work, vendor, library);
    let norm_sha = path_normalization_digest(work, vendor, library);
    let scope_sha = effective_scope_digest(work, vendor, library);
    let id_sha = identity_semantics_sha256();
    let fp_payload = json!({
        "files": digest_rows,
        "registration_times_sha256": reg_sha,
        "path_normalization_sha256": norm_sha,
        "effective_scope_sha256": scope_sha,
        "identity_semantics_sha256": id_sha,
    });
    let fp = canonical_sha256_hex(&fp_payload, CanonicalMode::CompactUtf8);
    let manifest = json!({
        "schema_version": FILE_INDEX_MANIFEST_SCHEMA,
        "vendor": vendor,
        "library": library,
        "archive_fingerprint": fp,
        "registration_times_sha256": reg_sha,
        "path_normalization_sha256": norm_sha,
        "effective_scope_sha256": scope_sha,
        "identity_semantics_sha256": id_sha,
        "updated_at": utc_text(None),
        "files": Value::Object(files_meta),
    });
    Ok((fp, manifest))
}

/// Build and atomically write `file_index.json` + `.file_index_manifest.json` under `lock_dir(folder)`.
pub fn refresh_index(work: &Path, vendor: &str, library: &str, force: bool) -> Result<Value> {
    let folder = library_folder(work, vendor, library)?;
    let _lock = lock_dir(&folder)?;
    let index_path = folder.join("file_index.json");
    let manifest_path = folder.join(".file_index_manifest.json");
    if is_symlink(&index_path) || is_symlink(&manifest_path) {
        return Err(AppError::Invalid("索引或清单文件不能为软链接".into()));
    }

    let (fp, manifest) = archive_fingerprint(work, vendor, library, &folder)?;
    if !force
        && index_path.is_file()
        && manifest_path.is_file()
        && let Ok(existing) = read_json_readonly(&manifest_path, None)
        && existing.get("archive_fingerprint").and_then(Value::as_str) == Some(fp.as_str())
    {
        return Ok(json!({
            "updated": false,
            "archive_fingerprint": fp,
            "path": index_path,
        }));
    }

    let index = build_index(work, vendor, library)?;
    write_json_atomic(&index_path, &index, false)?;
    write_json_atomic(&manifest_path, &manifest, false)?;
    Ok(json!({
        "updated": true,
        "archive_fingerprint": fp,
        "path": index_path,
        "deliveries": index["deliveries"].as_array().map(Vec::len).unwrap_or(0),
        "revisions": index["revisions"].as_array().map(Vec::len).unwrap_or(0),
    }))
}
