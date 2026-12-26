//! Strong-typed domain models for Layer 3 QoR check plugins and execution context.

use std::collections::{BTreeMap, HashMap};
use std::path::PathBuf;
use std::sync::Arc;

use serde::{Deserialize, Serialize};
use serde_json::Value;

/// Canonical `(view, rel_path)` member identifier.
#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
pub struct FileKey {
    pub view: String,
    pub path: String,
}

impl FileKey {
    pub fn new(view: impl Into<String>, path: impl Into<String>) -> Self {
        Self {
            view: view.into().to_uppercase(),
            path: path.into(),
        }
    }
}

/// Declares the minimum parsed data granularity required by a plugin, allowing the
/// runner to avoid hydrating heavy full JSON ASTs (like Liberty timing LUTs) when unnecessary.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub enum DataRequirement {
    /// Zero disk I/O and zero FileFacts parsing (e.g. `LIB_DB_PAIRING`, `PVT_RC_CORNER_DIFF`).
    ManifestOnly,
    /// Only compact Cell/Macro/Pin interface summaries are needed (e.g. `LEF_LIBERTY_PIN_MATCH`).
    InterfaceSummary,
    /// Full FileFacts JSON payload is needed.
    FullFacts,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct TargetMember {
    pub version: String,
    pub path: PathBuf,
    pub rel_path: Option<String>,
    pub link_path: Option<String>,
}

#[derive(Clone, Debug)]
pub struct LoadedFact {
    pub facts_id: String,
    pub fact: Arc<Value>,
}

/// Callback type for lazy baseline fact loading (`obtain(view, rel_path, baseline_member)`).
pub type BaselineFactLoader<'a> =
    &'a dyn Fn(&str, &str, &TargetMember) -> crate::error::Result<LoadedFact>;

/// Unified read-only check execution context passed to every built-in plugin.
pub struct CheckContext<'a> {
    pub target: &'a BTreeMap<FileKey, TargetMember>,
    pub baseline: &'a BTreeMap<FileKey, TargetMember>,
    pub facts: &'a BTreeMap<FileKey, LoadedFact>,
    pub plugin_params: &'a HashMap<String, Value>,
    pub pvt_rc_custom_rules: Option<&'a Value>,
    pub view_pairing_rules: &'a [Value],
    pub explicit_plugins: bool,
    pub sampled_out_libs: usize,
    pub is_incremental: bool,
    pub changed_views: Vec<String>,
    pub obtain_baseline: Option<BaselineFactLoader<'a>>,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct PluginOutput {
    #[serde(default)]
    pub checks: Vec<Value>,
    #[serde(default)]
    pub comparisons: Vec<Value>,
    #[serde(default)]
    pub partial_comparisons: Vec<Value>,
    #[serde(default)]
    pub changes: Vec<Value>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct PluginMeta {
    pub name: String,
    pub version: String,
    pub title: String,
    pub description: String,
    pub required_views: Vec<String>,
    pub requires_baseline: bool,
    pub data_requirement: DataRequirement,
    pub category: String,
}
