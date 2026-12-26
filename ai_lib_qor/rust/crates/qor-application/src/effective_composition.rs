//! Explicit, reviewable controls for composing effective files from RAW deliveries.

use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

use qor_sources::layout::{is_safe_name, library_folder};
use qor_versions::{is_symlink, lock_dir, read_json_readonly, write_json_atomic};
use serde::{Deserialize, Serialize};

use crate::error::{AppError, Result};
use crate::minimal_effective::load_deliveries;

#[derive(Clone, Copy, Debug, Default, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
pub enum PackageKind {
    Full,
    #[default]
    Patch,
}

#[derive(Clone, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize)]
pub struct FileChoice {
    pub view: String,
    pub path: String,
}

fn deserialize_kind_or_default<'de, D>(deserializer: D) -> std::result::Result<PackageKind, D::Error>
where
    D: serde::Deserializer<'de>,
{
    let opt = Option::<PackageKind>::deserialize(deserializer)?;
    Ok(opt.unwrap_or_default())
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct DeliveryRule {
    #[serde(default, deserialize_with = "deserialize_kind_or_default")]
    pub kind: PackageKind,
    #[serde(default)]
    pub excluded_files: Vec<FileChoice>,
    #[serde(default)]
    pub excluded: bool,
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct CompositionPlan {
    #[serde(default)]
    pub rules: BTreeMap<String, DeliveryRule>,
    #[serde(default, alias = "final_excluded_files")]
    pub excluded_members: Vec<FileChoice>,
}

fn plan_path(folder: &Path) -> std::path::PathBuf {
    folder.join("config/effective_composition.json")
}

pub fn load_composition_plan(work: &Path, vendor: &str, library: &str) -> Result<Option<CompositionPlan>> {
    let folder = library_folder(work, vendor, library)?;
    let path = plan_path(&folder);
    if is_symlink(&folder.join("config")) || is_symlink(&path) {
        return Err(AppError::Invalid("组建配置不能使用符号链接".into()));
    }
    if !path.is_file() {
        return Ok(None);
    }
    let value = read_json_readonly(&path, None)?;
    let plan = serde_json::from_value::<CompositionPlan>((*value).clone())
        .map_err(|e| AppError::Invalid(format!("有效版组建配置无效: {e}")))?;
    Ok(Some(plan))
}

pub fn save_composition_plan(
    work: &Path,
    vendor: &str,
    library: &str,
    plan: &CompositionPlan,
) -> Result<()> {
    let folder = library_folder(work, vendor, library)?;
    let _lock = lock_dir(&folder)?;
    if is_symlink(&folder.join("config")) || is_symlink(&plan_path(&folder)) {
        return Err(AppError::Invalid("组建配置不能使用符号链接".into()));
    }
    let deliveries = load_deliveries(&folder, vendor, library)?;
    for (version, rule) in &plan.rules {
        if !is_safe_name(version) || !deliveries.contains_key(version) {
            return Err(AppError::Invalid(format!("组建配置引用未知交付: {version}")));
        }
        let delivery = &deliveries[version];
        let available: BTreeSet<FileChoice> = delivery["views"]
            .as_object()
            .into_iter()
            .flat_map(|views| views.iter())
            .flat_map(|(view, paths)| {
                paths.as_array().into_iter().flatten().filter_map(move |p| {
                    p.as_str().map(|path| FileChoice { view: view.clone(), path: path.to_string() })
                })
            })
            .collect();
        for file in &rule.excluded_files {
            if !available.contains(file) {
                return Err(AppError::Invalid(format!(
                    "交付 {version} 不包含文件 {}:{}", file.view, file.path
                )));
            }
        }
    }
    let all_files: BTreeSet<FileChoice> = deliveries.values()
        .flat_map(|d| d["views"].as_object().into_iter().flat_map(|views| views.iter()))
        .flat_map(|(view, paths)| paths.as_array().into_iter().flatten().filter_map(move |p| {
            p.as_str().map(|path| FileChoice { view: view.clone(), path: path.to_string() })
        }))
        .collect();
    for file in &plan.excluded_members {
        if !all_files.contains(file) {
            return Err(AppError::Invalid(format!("未知有效版文件 {}:{}", file.view, file.path)));
        }
    }
    std::fs::create_dir_all(folder.join("config")).map_err(|e| AppError::Io {
        context: "创建组建配置目录".into(), source: e,
    })?;
    let value = serde_json::to_value(plan)
        .map_err(|e| AppError::Invalid(format!("序列化组建配置失败: {e}")))?;
    write_json_atomic(&plan_path(&folder), &value, false)?;
    Ok(())
}
