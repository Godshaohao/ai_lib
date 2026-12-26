//! Shared pure path-context & pattern matching helpers for Layer-3 check plugins,
//! matching `checks/plugins/_path_context.py`.

use std::collections::{HashMap, HashSet};
use std::path::Path;

use once_cell::sync::Lazy;
use qor_sources::fnmatch::fnmatch;

static VIEW_DIR_TOKENS: Lazy<HashSet<&'static str>> = Lazy::new(|| {
    [
        "lef", "lefs", "lef_view", "lef58", "lef_58", "lef57", "lef_57", "5.8", "5.7", "5.6",
        "abstract", "physical", "phy_view", "lib", "libs", "liberty", "lib_pg", "lib_npg",
        "lib_ccs", "lib_nldm", "lib_ecsm", "lib_lvf", "timing", "timings", "timing_lib", "ccs",
        "nldm", "ecsm", "lvf", "ccsn", "ccsp", "ocv", "aocv", "pocv", "nldm_pg", "nldm_npg",
        "ccs_pg", "ccs_npg", "ccs_lvf", "ecsm_pg", "synopsys", "db", "dbs", "db_pg", "db_npg",
        "db_ccs", "db_nldm", "db_lvf", "pg", "non_pg", "no_pg", "npg", "view", "views", "cadence",
        "icc", "icc2", "innovus", "pt", "primetime", "tempus", "sta", "pnr", "fe", "be",
        "frontend", "backend", "syn", "synthesis", "dc", "milkyway", "ndm", "gds", "gdsii",
        "oasis", "cdl", "spice", "verilog", "hdl", "rtl",
    ]
    .into_iter()
    .collect()
});

static TIMING_MODEL_QUALIFIER_MAP: Lazy<HashMap<&'static str, &'static str>> = Lazy::new(|| {
    [
        ("ccs", "ccs"),
        ("lib_ccs", "ccs"),
        ("db_ccs", "ccs"),
        ("nldm", "nldm"),
        ("lib_nldm", "nldm"),
        ("db_nldm", "nldm"),
        ("ecsm", "ecsm"),
        ("lib_ecsm", "ecsm"),
        ("db_ecsm", "ecsm"),
        ("lvf", "lvf"),
        ("lib_lvf", "lvf"),
        ("db_lvf", "lvf"),
        ("ccsn", "ccsn"),
        ("ccsp", "ccsp"),
        ("ocv", "ocv"),
        ("aocv", "aocv"),
        ("pocv", "pocv"),
        ("ccs_lvf", "ccs_lvf"),
        ("ccs_pg", "ccs_pg"),
        ("ccs_npg", "ccs_npg"),
        ("nldm_pg", "nldm_pg"),
        ("nldm_npg", "nldm_npg"),
        ("ecsm_pg", "ecsm_pg"),
        ("lib_pg", "pg"),
        ("db_pg", "pg"),
        ("pg", "pg"),
        ("lib_npg", "npg"),
        ("db_npg", "npg"),
        ("npg", "npg"),
        ("non_pg", "npg"),
        ("no_pg", "npg"),
    ]
    .into_iter()
    .collect()
});

fn parent_segments(rel_path: &str) -> Vec<&str> {
    let norm = rel_path.trim();
    if norm.is_empty() {
        return Vec::new();
    }
    let parts: Vec<&str> = norm.split(['/', '\\']).collect();
    if parts.len() <= 1 {
        return Vec::new();
    }
    parts[..parts.len() - 1]
        .iter()
        .map(|s| s.trim())
        .filter(|s| !s.is_empty() && *s != "." && *s != "..")
        .collect()
}

pub fn extract_dir_context(rel_path: &str) -> Vec<String> {
    parent_segments(rel_path)
        .into_iter()
        .filter(|seg| !VIEW_DIR_TOKENS.contains(seg.to_lowercase().as_str()))
        .map(ToString::to_string)
        .collect()
}

pub fn extract_dir_context_key(rel_path: &str) -> Vec<String> {
    extract_dir_context(rel_path)
        .into_iter()
        .map(|s| s.to_lowercase())
        .collect()
}

pub fn extract_lib_db_context_key(rel_path: &str) -> Vec<String> {
    let mut out = Vec::new();
    for seg in parent_segments(rel_path) {
        let low = seg.to_lowercase();
        if let Some(&mapped) = TIMING_MODEL_QUALIFIER_MAP.get(low.as_str()) {
            out.push(mapped.to_string());
        } else if !VIEW_DIR_TOKENS.contains(low.as_str()) {
            out.push(low);
        }
    }
    out
}

/// Score directory context affinity between two files: `(tier, shared_tokens, neg_extra_tokens, display_label)`.
pub fn context_match_score(a_paths: &[String], b_paths: &[String]) -> (i32, i32, i32, String) {
    let mut best = (0i32, 0i32, 0i32, String::new());
    for ap in a_paths {
        let a_disp = extract_dir_context(ap);
        let a_key: Vec<String> = a_disp.iter().map(|s| s.to_lowercase()).collect();
        if a_key.is_empty() {
            continue;
        }
        let a_set: HashSet<&str> = a_key.iter().map(String::as_str).collect();
        for bp in b_paths {
            let b_key = extract_dir_context_key(bp);
            if b_key.is_empty() {
                continue;
            }
            let cand = if a_key == b_key {
                (2, a_key.len() as i32, 0, a_disp.join("/"))
            } else {
                let b_set: HashSet<&str> = b_key.iter().map(String::as_str).collect();
                let shared_cnt = a_key.iter().filter(|t| b_set.contains(t.as_str())).count();
                if shared_cnt == 0 {
                    continue;
                }
                let sym_diff = a_set.symmetric_difference(&b_set).count() as i32;
                let shared_disp: Vec<&str> = a_disp
                    .iter()
                    .zip(a_key.iter())
                    .filter(|(_, low)| b_set.contains(low.as_str()))
                    .map(|(orig, _)| orig.as_str())
                    .collect();
                (1, shared_cnt as i32, -sym_diff, shared_disp.join("/"))
            };
            if (cand.0, cand.1, cand.2) > (best.0, best.1, best.2) {
                best = cand;
            }
        }
    }
    best
}

pub fn matches_any_pattern(rel_path: &str, patterns: &[String]) -> bool {
    if patterns.is_empty() {
        return false;
    }
    let norm = rel_path.replace('\\', "/");
    let norm_low = norm.to_lowercase();
    let name_low = Path::new(&norm)
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_lowercase();
    for raw in patterns {
        let pat = raw.trim();
        if pat.is_empty() {
            continue;
        }
        let pat_low = pat.to_lowercase();
        if pat_low.contains('*') || pat_low.contains('?') || pat_low.contains('[') {
            if fnmatch(&name_low, &pat_low) || fnmatch(&norm_low, &pat_low) {
                return true;
            }
        } else if norm_low.contains(&pat_low) {
            return true;
        }
    }
    false
}
