//! Path logical-identity normalization via Delivery Path Trie (Phase 1–4) and
//! byte-identical `identity_semantics_sha256()` matching `application/file_identity.py`.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};

use once_cell::sync::Lazy;
use qor_sources::fnmatch::fnmatch;
use qor_versions::{CanonicalMode, canonical_sha256_hex};
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

pub const IDENTITY_LOGIC_VERSION: &str = "2";
pub const DEFAULT_MAX_PEEL_DEPTH: usize = 6;

const VERSION_SEG_PATTERN: &str = r"^(?:(?:v|ver|rev|rel|r|p)?[0-9]+(?:\.[0-9]+)+(?:[a-z0-9_.-]*)?|(?:v|ver|rev|rel)[_-]?[0-9]+[a-z0-9_.-]*|r[0-9]+p[0-9]+[a-z0-9_.-]*|(?:19|20)[0-9]{6}(?:[_-][a-z0-9_.-]+)?|(?:19|20)[0-9]{2}[_-](?:0[1-9]|1[0-2])[_-](?:0[1-9]|[12][0-9]|3[01])(?:[_-][a-z0-9_.-]+)?)$";
const METAL_STACK_SEG_PATTERN: &str =
    r"^(?:[0-9]{1,2}m(?:_[a-z0-9]+)*|m[0-9]{1,2}(?:_m[0-9]{1,2})?|beol(?:_[a-z0-9]+)*)$";
const LEF_SYNTAX_VER_PATTERN: &str = r"^[0-9]+\.[0-9]+$";

static VERSION_SEG_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(&format!("(?i){VERSION_SEG_PATTERN}")).unwrap());
static METAL_STACK_SEG_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(&format!("(?i){METAL_STACK_SEG_PATTERN}")).unwrap());
static LEF_SYNTAX_VER_RE: Lazy<Regex> = Lazy::new(|| Regex::new(LEF_SYNTAX_VER_PATTERN).unwrap());

static TECH_ANCHORS: Lazy<BTreeSet<&'static str>> = Lazy::new(|| {
    [
        "lef", "lib", "liberty", "timing", "db", "ccs", "nldm", "ecsm", "lvf", "pvt", "gds",
        "gdsii", "gds2", "oas", "oasis", "ndm", "oa", "milkyway", "fram", "frame", "cel",
        "verilog", "v", "rtl", "sv", "cdl", "spice", "sp", "hspice", "spectre", "netlist", "lvs",
        "doc", "docs", "readme", "spec", "datasheet", "release_notes", "tf", "itf", "tluplus",
        "qtech", "qrc", "spef", "spf", "dspf", "upf", "cpf", "sdc", "ctl", "atpg", "mbist", "dft",
        "tessent", "fastscan", "tmax", "tetramax", "ibis", "s2p", "model", "models", "sim",
        "simulation", "behav", "behavioral", "physical", "logical", "frontend", "backend",
        "abstract", "layout", "schematic", "drc", "erc", "ant", "antenna", "power", "esd", "em",
        "apl", "ir", "pg", "pt", "primetime", "innovus", "icc", "icc2", "starrc", "calibre",
        "pegasus", "pvs", "tempus", "voltus", "src", "inc", "include", "bin", "scripts", "tcl",
        "csh", "cfg", "config", "tech", "views",
    ]
    .into_iter()
    .collect()
});

static VENDOR_WRAPPERS: Lazy<BTreeSet<&'static str>> = Lazy::new(|| {
    [
        "synopsys", "cadence", "mentor", "siemens", "ansys", "tsmc", "smic", "umc", "gf",
        "samsung", "akrostar", "arm", "alphawave", "rambus", "verisilicon", "faraday", "m31",
        "ememory", "inno",
    ]
    .into_iter()
    .collect()
});

static VIEW_ANCHOR_DIRS: Lazy<BTreeSet<&'static str>> = Lazy::new(|| {
    [
        "lef", "lib", "liberty", "timing", "db", "ccs", "nldm", "ecsm", "lvf", "gds", "gdsii",
        "gds2", "oas", "oasis", "ndm", "oa", "milkyway", "fram", "frame", "cel", "verilog", "v",
        "rtl", "sv", "cdl", "spice", "sp", "hspice", "spectre", "netlist", "lvs", "tf", "itf",
        "tluplus", "qtech", "qrc", "spef", "spf", "dspf", "upf", "cpf", "sdc", "ctl", "atpg",
        "mbist", "dft", "ibis", "s2p", "abstract", "layout", "schematic", "physical", "logical",
        "frontend", "backend", "views",
    ]
    .into_iter()
    .collect()
});

static NON_TECH_VIEWS: Lazy<BTreeSet<&'static str>> = Lazy::new(|| {
    ["DOC", "DOCS", "README", "OTHER", "TEXT", "TXT", "PDF"]
        .into_iter()
        .collect()
});

static NON_TECH_SIBLING_DIRS: Lazy<BTreeSet<&'static str>> = Lazy::new(|| {
    [
        "doc", "docs", "readme", "release_notes", "releasenotes", "release_note", "source_package",
        "package_info", "license", "licenses", "misc", "notes", "info",
    ]
    .into_iter()
    .collect()
});

static TECH_FILE_EXTS: Lazy<BTreeSet<&'static str>> = Lazy::new(|| {
    [
        ".lef", ".lib", ".db", ".gds", ".gds2", ".gdsii", ".oas", ".oasis", ".ndm", ".oa", ".v",
        ".sv", ".vh", ".svh", ".vg", ".cdl", ".sp", ".spice", ".cir", ".scs", ".inc", ".sdc",
        ".upf", ".cpf", ".spef", ".spf", ".dspf", ".tf", ".itf", ".tluplus", ".nxtgrd", ".ctl",
        ".ibs", ".ibis", ".s2p", ".s4p", ".gds_tar", ".lef_tar", ".mdb",
    ]
    .into_iter()
    .collect()
});

static TIMING_MODEL_QUALIFIERS: Lazy<BTreeSet<&'static str>> =
    Lazy::new(|| ["ccs", "nldm", "ecsm", "lvf"].into_iter().collect());

static PG_QUALIFIERS: Lazy<BTreeSet<&'static str>> =
    Lazy::new(|| ["pg", "npg", "non_pg", "power_ground"].into_iter().collect());

const DOC_BASENAME_PREFIXES: [&str; 5] =
    ["readme", "release_note", "releasenote", "changelog", "errata"];

pub fn identity_semantics_spec() -> Value {
    json!({
        "logic_version": IDENTITY_LOGIC_VERSION,
        "default_max_peel_depth": DEFAULT_MAX_PEEL_DEPTH,
        "tech_anchors": TECH_ANCHORS.iter().copied().collect::<Vec<_>>(),
        "vendor_wrappers": VENDOR_WRAPPERS.iter().copied().collect::<Vec<_>>(),
        "view_anchor_dirs": VIEW_ANCHOR_DIRS.iter().copied().collect::<Vec<_>>(),
        "non_tech_views": NON_TECH_VIEWS.iter().copied().collect::<Vec<_>>(),
        "non_tech_sibling_dirs": NON_TECH_SIBLING_DIRS.iter().copied().collect::<Vec<_>>(),
        "tech_file_exts": TECH_FILE_EXTS.iter().copied().collect::<Vec<_>>(),
        "timing_model_qualifiers": TIMING_MODEL_QUALIFIERS.iter().copied().collect::<Vec<_>>(),
        "pg_qualifiers": PG_QUALIFIERS.iter().copied().collect::<Vec<_>>(),
        "version_seg_re": VERSION_SEG_PATTERN,
        "metal_stack_seg_re": METAL_STACK_SEG_PATTERN,
        "lef_syntax_ver_re": LEF_SYNTAX_VER_PATTERN,
    })
}

/// 100% byte-identical with Python `file_identity.py:identity_semantics_sha256()`.
pub fn identity_semantics_sha256() -> String {
    canonical_sha256_hex(&identity_semantics_spec(), CanonicalMode::CompactUtf8)
}

pub fn format_logical_key(view: &str, canonical_path: &str) -> String {
    format!("{}:{}", view.trim().to_uppercase(), canonical_path.trim())
}

pub fn is_technical_entry(view: &str, rel_path: &str) -> bool {
    if !NON_TECH_VIEWS.contains(view.to_uppercase().as_str()) {
        return true;
    }
    let lower = rel_path.to_lowercase();
    let stripped = lower.strip_suffix(".gz").unwrap_or(&lower);
    let Some(dot) = stripped.rfind('.') else {
        return false;
    };
    TECH_FILE_EXTS.contains(&stripped[dot..])
}

pub fn is_doc_or_readme_entry(view: &str, rel_path: &str) -> bool {
    let vu = view.to_uppercase();
    if matches!(vu.as_str(), "DOC" | "DOCS" | "README") {
        return true;
    }
    let bn = rel_path
        .rsplit(['/', '\\'])
        .next()
        .unwrap_or(rel_path)
        .to_lowercase();
    DOC_BASENAME_PREFIXES.iter().any(|p| bn.starts_with(p))
}

pub fn is_version_or_latest_segment(seg: &str) -> bool {
    let s = seg.trim();
    if s.is_empty() {
        return false;
    }
    if s.eq_ignore_ascii_case("latest") {
        return true;
    }
    VERSION_SEG_RE.is_match(s)
}

pub fn matches_exclude_patterns(
    rel_path: &str,
    canonical_path: Option<&str>,
    patterns: &[String],
) -> bool {
    if patterns.is_empty() {
        return false;
    }
    let mut cands = vec![rel_path.replace('\\', "/").trim_start_matches('/').to_string()];
    if let Some(cp) = canonical_path {
        let norm_cp = cp.replace('\\', "/").trim_start_matches('/').to_string();
        if !norm_cp.is_empty() && !cands.contains(&norm_cp) {
            cands.push(norm_cp);
        }
    }
    for raw_pat in patterns {
        let pat = raw_pat.trim().replace('\\', "/");
        if pat.is_empty() {
            continue;
        }
        let mut variants = vec![pat.clone()];
        if let Some(rest) = pat.strip_prefix("**/") {
            variants.push(rest.to_string());
        }
        if let Some(prefix) = pat.strip_suffix("/**") {
            variants.push(format!("{prefix}/*"));
        }
        for cand in &cands {
            let bn = cand.rsplit('/').next().unwrap_or(cand);
            for pv in &variants {
                if fnmatch(cand, pv) || (!pv.contains('/') && fnmatch(bn, pv)) {
                    return true;
                }
                if let Some(prefix) = pv.strip_suffix("/**") {
                    let p = prefix.trim_end_matches('/');
                    if cand == p || cand.starts_with(&format!("{p}/")) {
                        return true;
                    }
                }
            }
        }
    }
    false
}

pub fn extract_variant_qualifiers(rel_path: &str) -> BTreeMap<&'static str, BTreeSet<String>> {
    let parts: Vec<&str> = rel_path
        .split(['/', '\\'])
        .filter(|s| !s.is_empty())
        .collect();
    let dirs = if parts.len() > 1 {
        &parts[..parts.len() - 1]
    } else {
        &[][..]
    };
    let mut metal_stacks = BTreeSet::new();
    let mut timing_models = BTreeSet::new();
    let mut pg_modes = BTreeSet::new();
    let mut lef_vers = BTreeSet::new();
    let mut tool_vendors = BTreeSet::new();

    for (idx, &seg) in dirs.iter().enumerate() {
        let low = seg.to_lowercase();
        if METAL_STACK_SEG_RE.is_match(&low) {
            metal_stacks.insert(low.clone());
        }
        if TIMING_MODEL_QUALIFIERS.contains(low.as_str()) {
            timing_models.insert(low.clone());
        }
        if PG_QUALIFIERS.contains(low.as_str()) {
            pg_modes.insert(low.clone());
        }
        if low == "lef"
            && idx + 1 < dirs.len()
            && LEF_SYNTAX_VER_RE.is_match(dirs[idx + 1])
        {
            lef_vers.insert(dirs[idx + 1].to_string());
        }
        if VENDOR_WRAPPERS.contains(low.as_str())
            && (idx + 1 == dirs.len()
                || TECH_ANCHORS.contains(dirs[idx + 1].to_lowercase().as_str()))
        {
            tool_vendors.insert(low);
        }
    }

    let mut out = BTreeMap::new();
    if !metal_stacks.is_empty() {
        out.insert("metal_stack", metal_stacks);
    }
    if !timing_models.is_empty() {
        out.insert("timing_model", timing_models);
    }
    if !pg_modes.is_empty() {
        out.insert("pg_mode", pg_modes);
    }
    if !lef_vers.is_empty() {
        out.insert("lef_ver", lef_vers);
    }
    if !tool_vendors.is_empty() {
        out.insert("tool_vendor", tool_vendors);
    }
    out
}

pub fn can_basename_relocate(old_path: &str, new_path: &str) -> bool {
    let q_old = extract_variant_qualifiers(old_path);
    let q_new = extract_variant_qualifiers(new_path);
    for (k, v_old) in &q_old {
        if let Some(v_new) = q_new.get(k)
            && v_old != v_new
        {
            return false;
        }
    }
    true
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct PathNormPolicy {
    pub enabled: bool,
    pub strip_prefixes: Vec<String>,
    pub strip_patterns: Vec<String>,
}

impl Default for PathNormPolicy {
    fn default() -> Self {
        Self {
            enabled: true,
            strip_prefixes: Vec::new(),
            strip_patterns: Vec::new(),
        }
    }
}

impl PathNormPolicy {
    pub fn from_value(raw: Option<&Value>) -> Self {
        let Some(obj) = raw.and_then(Value::as_object) else {
            return Self::default();
        };
        let enabled = obj.get("enabled").and_then(Value::as_bool).unwrap_or(true);
        let mut strip_prefixes = Vec::new();
        if let Some(arr) = obj.get("strip_prefixes").and_then(Value::as_array) {
            for item in arr {
                if let Some(s) = item.as_str() {
                    let clean = s.trim().replace('\\', "/").trim_matches('/').to_string();
                    if !clean.is_empty() && !strip_prefixes.contains(&clean) {
                        strip_prefixes.push(clean);
                    }
                }
            }
        }
        let mut strip_patterns = Vec::new();
        if let Some(arr) = obj.get("strip_patterns").and_then(Value::as_array) {
            for item in arr {
                if let Some(s) = item.as_str() {
                    let clean = s.trim().to_string();
                    if !clean.is_empty()
                        && !strip_patterns.contains(&clean)
                        && Regex::new(&clean).is_ok()
                    {
                        strip_patterns.push(clean);
                    }
                }
            }
        }
        Self {
            enabled,
            strip_prefixes,
            strip_patterns,
        }
    }
}

/// Compact Delivery Path Trie used for Phase-3 structural outer wrapper peeling in `O(Nodes)`.
#[derive(Default)]
struct PathTrie {
    children: BTreeMap<String, PathTrie>,
    direct_tech_files: usize,
    direct_non_tech_files: usize,
    subtree_tech_files: usize,
    subtree_total_files: usize,
}

impl PathTrie {
    fn insert(&mut self, rel_path: &str, is_tech: bool) {
        let segs: Vec<&str> = rel_path.split('/').collect();
        self.insert_slice(&segs, is_tech);
    }

    fn insert_slice(&mut self, segs: &[&str], is_tech: bool) {
        self.subtree_total_files += 1;
        if is_tech {
            self.subtree_tech_files += 1;
        }
        if segs.len() <= 1 {
            if is_tech {
                self.direct_tech_files += 1;
            } else {
                self.direct_non_tech_files += 1;
            }
            return;
        }
        self.children
            .entry(segs[0].to_string())
            .or_default()
            .insert_slice(&segs[1..], is_tech);
    }

    /// Return true if any file under this subtree has fewer than `min_slashes` slashes remaining
    /// (i.e. sits directly under this directory as a leaf).
    fn has_shallow_tech_leaf(&self, require_tech: bool) -> bool {
        if require_tech {
            self.direct_tech_files > 0
        } else {
            self.direct_tech_files > 0 || self.direct_non_tech_files > 0
        }
    }
}

fn has_collision(cur_map: &BTreeMap<(String, String), String>) -> bool {
    let mut seen: HashSet<(&str, &str)> = HashSet::with_capacity(cur_map.len());
    for ((v, _), cp) in cur_map {
        if !seen.insert((v.as_str(), cp.as_str())) {
            return true;
        }
    }
    false
}

fn strip_inner_version_segments(rel_path: &str) -> String {
    let parts: Vec<&str> = rel_path.split('/').collect();
    if parts.len() < 3 {
        return rel_path.to_string();
    }
    let anchor_idx = (0..parts.len() - 1)
        .find(|&idx| VIEW_ANCHOR_DIRS.contains(parts[idx].to_lowercase().as_str()));
    let Some(anchor) = anchor_idx else {
        return rel_path.to_string();
    };
    if anchor == 0 {
        return rel_path.to_string();
    }
    let kept: Vec<&str> = parts[..anchor]
        .iter()
        .copied()
        .filter(|seg| !is_version_or_latest_segment(seg))
        .collect();
    if kept.len() == anchor {
        return rel_path.to_string();
    }
    let mut combined = kept;
    combined.extend_from_slice(&parts[anchor..]);
    combined.join("/")
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct DeliveryIdentityInfo {
    pub detected_strip_prefix: String,
    pub by_rel: BTreeMap<(String, String), String>,
    pub by_logical: BTreeMap<(String, String), Vec<String>>,
    pub collisions: BTreeMap<(String, String), Vec<String>>,
}

/// Derive collision-safe `(view, canonical_path)` logical keys for one delivery (Phase 1–4).
pub fn analyze_delivery_identities(
    delivery_views: &BTreeMap<String, Vec<String>>,
    policy: &PathNormPolicy,
) -> DeliveryIdentityInfo {
    let mut cur_map: BTreeMap<(String, String), String> = BTreeMap::new();
    for (view, paths) in delivery_views {
        for rel in paths {
            cur_map.insert((view.clone(), rel.clone()), rel.clone());
        }
    }
    if cur_map.is_empty() {
        return DeliveryIdentityInfo {
            detected_strip_prefix: String::new(),
            by_rel: BTreeMap::new(),
            by_logical: BTreeMap::new(),
            collisions: BTreeMap::new(),
        };
    }

    let mut peeled_parts: Vec<String> = Vec::new();

    if policy.enabled {
        // Phase 1: explicit configured strip_prefixes (longest first, collision-guarded)
        let mut sorted_pfx = policy.strip_prefixes.clone();
        sorted_pfx.sort_by(|a, b| b.len().cmp(&a.len()));
        for pfx in sorted_pfx {
            let needle = format!("{}/", pfx.trim_matches('/'));
            let mut cand = BTreeMap::new();
            for (pair, cur_p) in &cur_map {
                let next_p = if cur_p.starts_with(&needle) && cur_p.len() > needle.len() {
                    cur_p[needle.len()..].to_string()
                } else {
                    cur_p.clone()
                };
                cand.insert(pair.clone(), next_p);
            }
            if cand != cur_map && !has_collision(&cand) {
                cur_map = cand;
                peeled_parts.push(pfx);
            }
        }

        // Phase 2: explicit configured strip_patterns on leading segment (collision-guarded)
        let compiled: Vec<Regex> = policy
            .strip_patterns
            .iter()
            .filter_map(|p| Regex::new(p).ok())
            .collect();
        if !compiled.is_empty() {
            for _ in 0..DEFAULT_MAX_PEEL_DEPTH {
                let mut changed = false;
                let mut cand = BTreeMap::new();
                let mut matched_segs = HashSet::new();
                for ((v, rel), cur_p) in &cur_map {
                    if let Some((seg0, rest)) = cur_p.split_once('/')
                        && !rest.is_empty()
                        && !TECH_ANCHORS.contains(seg0.to_lowercase().as_str())
                        && compiled.iter().any(|rx| rx.is_match(seg0))
                    {
                        cand.insert((v.clone(), rel.clone()), rest.to_string());
                        matched_segs.insert(seg0.to_string());
                        changed = true;
                        continue;
                    }
                    cand.insert((v.clone(), rel.clone()), cur_p.clone());
                }
                if !changed || has_collision(&cand) {
                    break;
                }
                cur_map = cand;
                if matched_segs.len() == 1 {
                    peeled_parts.push(matched_segs.into_iter().next().unwrap());
                }
            }
        }

        // Phase 3: Path Trie-driven delivery-wide outer wrapper / vendor-wrapper / version peeling
        let mut peeled_version = false;
        for _ in 0..DEFAULT_MAX_PEEL_DEPTH {
            let mut trie = PathTrie::default();
            for ((v, rel), cur_p) in &cur_map {
                trie.insert(cur_p, is_technical_entry(v, rel));
            }
            let has_deep_tech = trie.children.values().any(|c| c.subtree_tech_files > 0);
            let active_children: Vec<(&String, &PathTrie)> = trie
                .children
                .iter()
                .filter(|(_, node)| {
                    if has_deep_tech {
                        node.subtree_tech_files > 0
                    } else {
                        node.subtree_total_files > 0
                    }
                })
                .collect();
            if active_children.len() != 1 {
                break;
            }
            let (seg0, child_node) = active_children[0];
            let seg0_low = seg0.to_lowercase();
            if TECH_ANCHORS.contains(seg0_low.as_str()) || METAL_STACK_SEG_RE.is_match(&seg0_low) {
                break;
            }
            let seg0_is_ver = is_version_or_latest_segment(seg0);
            if peeled_version && !seg0_is_ver {
                break;
            }
            if !seg0_is_ver && child_node.has_shallow_tech_leaf(has_deep_tech) {
                break;
            }
            if VENDOR_WRAPPERS.contains(seg0_low.as_str()) {
                let sec_active: Vec<&String> = child_node
                    .children
                    .iter()
                    .filter(|(_, n)| {
                        if has_deep_tech {
                            n.subtree_tech_files > 0
                        } else {
                            n.subtree_total_files > 0
                        }
                    })
                    .map(|(k, _)| k)
                    .collect();
                if sec_active.len() != 1 {
                    break;
                }
                let sec_low = sec_active[0].to_lowercase();
                if TECH_ANCHORS.contains(sec_low.as_str())
                    || VENDOR_WRAPPERS.contains(sec_low.as_str())
                    || METAL_STACK_SEG_RE.is_match(&sec_low)
                {
                    break;
                }
            }
            // Check non-seg0 sibling root dirs in the Trie: only pure whitelisted non-tech sibling dirs allowed
            let blocked_by_sibling = trie.children.iter().any(|(other_seg, other_node)| {
                other_seg != seg0
                    && (other_node.subtree_tech_files > 0
                        || !NON_TECH_SIBLING_DIRS.contains(other_seg.to_lowercase().as_str()))
            });
            if blocked_by_sibling {
                break;
            }

            let seg0_owned = seg0.clone();
            let mut cand = BTreeMap::new();
            for (pair, cur_p) in &cur_map {
                if let Some((first, rest)) = cur_p.split_once('/')
                    && first == seg0_owned
                {
                    cand.insert(pair.clone(), rest.to_string());
                } else {
                    cand.insert(pair.clone(), cur_p.clone());
                }
            }
            if has_collision(&cand) {
                break;
            }
            cur_map = cand;
            peeled_parts.push(seg0_owned);
            if seg0_is_ver {
                peeled_version = true;
            }
        }

        // Phase 4: collision-guarded stripping of inner VER/Latest before first view anchor (technical only)
        let mut cand_inner = BTreeMap::new();
        for ((v, rel), cur_p) in &cur_map {
            let next_p = if !is_technical_entry(v, rel) || !cur_p.contains('/') {
                cur_p.clone()
            } else {
                strip_inner_version_segments(cur_p)
            };
            cand_inner.insert((v.clone(), rel.clone()), next_p);
        }
        if cand_inner != cur_map && !has_collision(&cand_inner) {
            cur_map = cand_inner;
        }
    }

    let mut by_logical: BTreeMap<(String, String), Vec<String>> = BTreeMap::new();
    for ((v, rel), canon) in &cur_map {
        by_logical
            .entry((v.clone(), canon.clone()))
            .or_default()
            .push(rel.clone());
    }
    for rels in by_logical.values_mut() {
        rels.sort();
    }
    let collisions: BTreeMap<(String, String), Vec<String>> = by_logical
        .iter()
        .filter(|(_, v)| v.len() > 1)
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect();

    DeliveryIdentityInfo {
        detected_strip_prefix: peeled_parts.join("/"),
        by_rel: cur_map,
        by_logical,
        collisions,
    }
}

/// Pure helper converting a `delivery["views"]` JSON object to `BTreeMap<String, Vec<String>>`.
pub fn delivery_views_from_value(val: &Value) -> BTreeMap<String, Vec<String>> {
    let mut out = BTreeMap::new();
    if let Some(obj) = val.as_object() {
        for (k, v) in obj {
            if let Some(arr) = v.as_array() {
                let mut paths: Vec<String> = arr
                    .iter()
                    .filter_map(Value::as_str)
                    .map(ToString::to_string)
                    .collect();
                paths.sort();
                out.insert(k.clone(), paths);
            }
        }
    }
    out
}

/// Scope predicate matching Python `file_identity.py:is_in_effective_scope` (Axis A).
pub fn is_in_effective_scope(
    view: &str,
    rel_path: &str,
    canonical_path: Option<&str>,
    scope: &str,
    exclude_patterns: &[String],
) -> bool {
    if matches_exclude_patterns(rel_path, canonical_path, exclude_patterns) {
        return false;
    }
    match scope.trim().to_lowercase().as_str() {
        "all_files" => true,
        "technical_only" | "formal_manifest" => is_technical_entry(view, rel_path),
        _ => is_technical_entry(view, rel_path) || is_doc_or_readme_entry(view, rel_path),
    }
}

/// Return a fast lookup map from `(view, rel_path) -> canonical_path`.
pub fn canonical_lookup_for_delivery(
    delivery: &Value,
    policy: &PathNormPolicy,
) -> HashMap<(String, String), String> {
    let views = delivery
        .get("views")
        .map(delivery_views_from_value)
        .unwrap_or_default();
    let info = analyze_delivery_identities(&views, policy);
    info.by_rel.into_iter().collect()
}
