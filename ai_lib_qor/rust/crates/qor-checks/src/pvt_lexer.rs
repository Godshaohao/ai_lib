//! Deterministic linear-time `O(L)` PVT & 3-axis RC Corner Token Lexer + Context Disambiguator.
//!
//! Architectural upgrade over Python `checks/plugins/pvt_inventory.py`:
//! - Eliminates all 26 lookaround regexes (`(?=...)`, `(?<!...)`) in favor of zero-backtracking
//!   boundary-aware byte/token scanning — compatible with linear-time `regex` and immune to ReDoS.
//! - Preserves 100% parity with `parse_pvt_from_path`, `parse_rc_from_filename`,
//!   `extract_liberty_fact_pvt`, and `build_pvt_inventory`.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::path::Path;

use once_cell::sync::Lazy;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::path_context::{extract_dir_context, extract_dir_context_key};

pub const DEFAULT_VT_PREFIXES: [&str; 7] = ["ulvt", "lvt", "slvt", "svt", "hvt", "rvt", "ehvt"];

// Ordered longest-first so `sspg` never degrades to `ssg`, `ssgnp` never degrades to `ssg`, etc.
const PROC_CORE_TOKENS: [&str; 33] = [
    "ssgnp", "ffgnp", "ttgnp", "ss_gnp", "ff_gnp", "tt_gnp", "sspg", "ffpg", "ttpg", "ssnp",
    "ffnp", "ttnp", "ssg", "ffg", "ttg", "sfg", "fsg", "ssp", "ffp", "ttp", "wcl", "wcz", "wcs",
    "ss", "ff", "tt", "sf", "fs", "wc", "bc", "ml", "lt", "tc",
];

const PROC_FALLBACK_WORDS: [&str; 7] = [
    "ttnominal",
    "nominal",
    "typical",
    "slow",
    "fast",
    "typ",
    "nom",
];

const COMMON_IC_TEMPS: [i32; 25] = [
    0, 25, 30, 50, 70, 75, 80, 85, 90, 95, 100, 105, 110, 115, 120, 125, 130, 135, 140, 145, 150,
    155, 160, 165, 175,
];

const MODEL_TOKENS: [&str; 8] = ["CCS", "NLDM", "ECSM", "LVF", "CCSN", "CCSP", "NPG", "PG"];

static RC_BASE_MAP: Lazy<HashMap<&'static str, (&'static str, bool)>> = Lazy::new(|| {
    [
        ("cworst", ("cworst", false)),
        ("cmax", ("cworst", false)),
        ("sigcmax", ("cworst", false)),
        ("cbest", ("cbest", false)),
        ("cmin", ("cbest", false)),
        ("sigcmin", ("cbest", false)),
        ("rcworst", ("rcworst", false)),
        ("rcmax", ("rcworst", false)),
        ("sigrcmax", ("rcworst", false)),
        ("rcbest", ("rcbest", false)),
        ("rcmin", ("rcbest", false)),
        ("sigrcmin", ("rcbest", false)),
        // Glued T-edition
        ("cworstt", ("cworst", true)),
        ("cmaxt", ("cworst", true)),
        ("sigcmaxt", ("cworst", true)),
        ("cbestt", ("cbest", true)),
        ("cmint", ("cbest", true)),
        ("sigcmint", ("cbest", true)),
        ("rcworstt", ("rcworst", true)),
        ("rcmaxt", ("rcworst", true)),
        ("sigrcmaxt", ("rcworst", true)),
        ("rcbestt", ("rcbest", true)),
        ("rcmint", ("rcbest", true)),
        ("sigrcmint", ("rcbest", true)),
        // Double-Patterning (DP)
        ("sigcmaxdp", ("cworst", false)),
        ("sigcmindp", ("cbest", false)),
        ("sigrcmaxdp", ("rcworst", false)),
        ("sigrcmindp", ("rcbest", false)),
        ("sigcmaxdpt", ("cworst", true)),
        ("sigcmindpt", ("cbest", true)),
        ("sigrcmaxdpt", ("rcworst", true)),
        ("sigrcmindpt", ("rcbest", true)),
        ("cmaxdp", ("cworst", false)),
        ("cmindp", ("cbest", false)),
        ("rcmaxdp", ("rcworst", false)),
        ("rcmindp", ("rcbest", false)),
        ("cworstdp", ("cworst", false)),
        ("cbestdp", ("cbest", false)),
        ("rcworstdp", ("rcworst", false)),
        ("rcbestdp", ("rcbest", false)),
        // Explicit RC-qualified typical
        ("rctyp", ("typical", false)),
        ("ctyp", ("typical", false)),
        ("typicalrc", ("typical", false)),
    ]
    .into_iter()
    .collect()
});

static CC_AXIS_MAP: Lazy<HashMap<&'static str, (&'static str, bool)>> = Lazy::new(|| {
    [
        ("ccworst", ("CCworst", false)),
        ("ccworstt", ("CCworst", true)),
        ("ccmax", ("CCworst", false)),
        ("ccmaxt", ("CCworst", true)),
        ("ccbest", ("CCbest", false)),
        ("ccbestt", ("CCbest", true)),
        ("ccmin", ("CCbest", false)),
        ("ccmint", ("CCbest", true)),
    ]
    .into_iter()
    .collect()
});

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct RcInfo {
    pub rc_base: Option<String>,
    pub cc_axis: Option<String>,
    pub temp_scaled: bool,
    pub rc_raw: Option<String>,
    pub conflict: bool,
}

impl RcInfo {
    pub fn canonical_label(&self) -> String {
        let mut parts = Vec::new();
        if let Some(b) = &self.rc_base {
            parts.push(b.as_str());
        }
        if let Some(c) = &self.cc_axis {
            parts.push(c.as_str());
        }
        if parts.is_empty() {
            return "未识别".to_string();
        }
        if self.temp_scaled {
            parts.push("T");
        }
        parts.join("_")
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct PvtParsed {
    pub stem: String,
    pub process: String,
    pub voltage: String,
    pub voltages: Vec<String>,
    pub temperature: String,
    pub temp_val: Option<i32>,
    pub rc: String,
    pub rc_base: Option<String>,
    pub cc_axis: Option<String>,
    pub temp_scaled: bool,
    pub rc_raw: Option<String>,
    pub rc_conflict: bool,
    pub models: Vec<String>,
    pub context: String,
    pub context_key: String,
}

#[inline]
fn is_alnum(b: u8) -> bool {
    b.is_ascii_alphanumeric()
}

#[inline]
fn is_digit(b: u8) -> bool {
    b.is_ascii_digit()
}

pub fn format_voltage_float(val: f64) -> String {
    let s = format!("{val:.3}");
    let trimmed = s.trim_end_matches('0').trim_end_matches('.');
    format!("{trimmed}V")
}

fn format_voltage_parts(whole: &str, frac: &str) -> String {
    let v: f64 = format!("{whole}.{frac}").parse().unwrap_or(0.0);
    format_voltage_float(v)
}

fn strip_timing_ext(rel_path: &str) -> String {
    let norm = rel_path.replace('\\', "/");
    let name = Path::new(&norm)
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or(&norm);
    let low = name.to_lowercase();
    let base = if low.ends_with(".lib.gz") {
        &name[..name.len() - 7]
    } else if low.ends_with(".db.gz") {
        &name[..name.len() - 6]
    } else if low.ends_with(".lib") {
        &name[..name.len() - 4]
    } else if low.ends_with(".db") {
        &name[..name.len() - 3]
    } else {
        name
    };
    base.to_string()
}

/// Check if `tail` starts with a glued temperature token `(?:m|n|p|minus|-)?\d{1,3}c` followed by boundary.
fn starts_with_glued_temp(tail: &[u8], allow_minus_word: bool) -> bool {
    let mut i = 0usize;
    if allow_minus_word && tail.len() >= 5 && &tail[..5] == b"minus" {
        i = 5;
    } else if i < tail.len()
        && (matches!(tail[i], b'm' | b'n' | b'p') || (allow_minus_word && tail[i] == b'-'))
    {
        i += 1;
    }
    let d_start = i;
    while i < tail.len() && is_digit(tail[i]) && i - d_start < 3 {
        i += 1;
    }
    let d_len = i - d_start;
    if !(1..=3).contains(&d_len) || i >= tail.len() || tail[i] != b'c' {
        return false;
    }
    let after = i + 1;
    after == tail.len() || !is_alnum(tail[after])
}

/// Check if `tail` starts with a voltage token (matching `_GLUED_VT_LOOKAHEAD`).
fn starts_with_glued_vt(tail: &[u8]) -> bool {
    if tail.is_empty() || !is_alnum(tail[0]) {
        return true;
    }
    // (?:v)?\d(?:p|\.)\d{1,3}v
    {
        let mut i = usize::from(tail[0] == b'v');
        if i < tail.len() && is_digit(tail[i]) {
            i += 1;
            if i < tail.len() && (tail[i] == b'p' || tail[i] == b'.') {
                i += 1;
                let ds = i;
                while i < tail.len() && is_digit(tail[i]) && i - ds < 3 {
                    i += 1;
                }
                if i > ds && i < tail.len() && tail[i] == b'v' {
                    return true;
                }
            }
        }
    }
    // v\d(?:p\d{1,3}|\d{2}(?=$|[^0-9]))
    if tail.len() >= 4 && tail[0] == b'v' && is_digit(tail[1]) {
        if tail[2] == b'p' && is_digit(tail[3]) {
            return true;
        }
        if is_digit(tail[2]) && is_digit(tail[3]) && (tail.len() == 4 || !is_digit(tail[4])) {
            return true;
        }
    }
    // \dv\d{1,3}
    if tail.len() >= 3 && is_digit(tail[0]) && tail[1] == b'v' && is_digit(tail[2]) {
        return true;
    }
    // (?:m|n|p)?\d{1,3}c(?=$|[^a-z0-9])
    starts_with_glued_temp(tail, false)
}

/// Check if `tail` satisfies `_VOLT_AFTER` right boundary (zero lookaround).
fn satisfies_volt_after(tail: &[u8]) -> bool {
    if tail.is_empty() || !is_alnum(tail[0]) {
        return true;
    }
    if starts_with_glued_temp(tail, true) {
        return true;
    }
    // \dp\d{1,3}v
    if tail.len() >= 4 && is_digit(tail[0]) && tail[1] == b'p' && is_digit(tail[2]) {
        let mut i = 2;
        while i < tail.len() && is_digit(tail[i]) && i - 2 < 3 {
            i += 1;
        }
        if i < tail.len() && tail[i] == b'v' {
            return true;
        }
    }
    // v\d(?:p\d{1,3}|\d{2}(?=$|[^0-9]))
    if tail.len() >= 4 && tail[0] == b'v' && is_digit(tail[1]) {
        if tail[2] == b'p' && is_digit(tail[3]) {
            return true;
        }
        if is_digit(tail[2]) && is_digit(tail[3]) && (tail.len() == 4 || !is_digit(tail[4])) {
            return true;
        }
    }
    for kw in [
        &b"cworst"[..],
        b"cbest",
        b"rcworst",
        b"rcbest",
        b"cmax",
        b"cmin",
        b"rcmax",
        b"rcmin",
    ] {
        if tail.starts_with(kw) {
            return true;
        }
    }
    false
}

/// Check if `prefix` ends with a delimiter/start OR one of `PROC_CORE_TOKENS`.
fn ends_with_delim_or_proc(prefix: &[u8]) -> bool {
    if prefix.is_empty() || !is_alnum(prefix[prefix.len() - 1]) {
        return true;
    }
    PROC_CORE_TOKENS
        .iter()
        .any(|tok| prefix.ends_with(tok.as_bytes()))
}

fn find_process_token(hay: &str, vt_prefixes: &[String], core_only: bool) -> Option<String> {
    let bytes = hay.as_bytes();
    let n = bytes.len();
    let tokens: &[&str] = if core_only {
        &PROC_CORE_TOKENS
    } else {
        &PROC_FALLBACK_WORDS
    };

    for pos in 0..n {
        if pos > 0 && is_alnum(bytes[pos - 1]) {
            continue;
        }
        let rest = &bytes[pos..];
        if core_only {
            // Try optional VT prefix first, then direct token (matching `(?:vt_opt)(core_alt)`).
            for vt in vt_prefixes {
                if rest.starts_with(vt.as_bytes()) {
                    let after_vt = &rest[vt.len()..];
                    for &tok in tokens {
                        if after_vt.starts_with(tok.as_bytes())
                            && starts_with_glued_vt(&after_vt[tok.len()..])
                        {
                            return Some(tok.to_string());
                        }
                    }
                }
            }
        }
        for &tok in tokens {
            if rest.starts_with(tok.as_bytes()) && starts_with_glued_vt(&rest[tok.len()..]) {
                return Some(tok.to_string());
            }
        }
    }
    None
}

fn normalize_process_token(raw: &str) -> String {
    match raw {
        "slow" => "SS".to_string(),
        "fast" => "FF".to_string(),
        "typical" | "typ" | "nom" | "nominal" | "ttnominal" => "TT".to_string(),
        "ss_gnp" => "SSGNP".to_string(),
        "ff_gnp" => "FFGNP".to_string(),
        "tt_gnp" => "TTGNP".to_string(),
        other => other.to_uppercase(),
    }
}

fn collect_voltages(text: &str, out: &mut Vec<String>) {
    let bytes = text.as_bytes();
    let n = bytes.len();
    let mut hits: Vec<(usize, String)> = Vec::new();
    let mut used: Vec<(usize, usize)> = Vec::new();

    let overlaps = |s: usize, e: usize, used: &[(usize, usize)]| -> bool {
        used.iter().any(|&(us, ue)| !(e <= us || s >= ue))
    };

    // 1. _VOLT_P_RE: (?<![0-9])(\d)p(\d{1,3})v + _VOLT_AFTER
    // 2. _VOLT_DOT_RE: (?<![0-9])(\d)\.(\d{1,3})v + _VOLT_AFTER
    for sep in [b'p', b'.'] {
        let mut i = 0;
        while i + 3 < n {
            if is_digit(bytes[i])
                && (i == 0 || !is_digit(bytes[i - 1]))
                && bytes[i + 1] == sep
                && is_digit(bytes[i + 2])
            {
                let mut j = i + 2;
                while j < n && is_digit(bytes[j]) && j - (i + 2) < 3 {
                    j += 1;
                }
                if j < n && bytes[j] == b'v' && satisfies_volt_after(&bytes[j + 1..]) {
                    let (s, e) = (i, j + 1);
                    if !overlaps(s, e, &used) {
                        used.push((s, e));
                        hits.push((
                            i,
                            format_voltage_parts(&text[i..i + 1], &text[i + 2..j]),
                        ));
                    }
                    i = e;
                    continue;
                }
            }
            i += 1;
        }
    }

    // 3. _VOLT_MV_RE: (?<![0-9a-z])(\d{3,4})mv + _VOLT_AFTER
    {
        let mut i = 0;
        while i + 4 < n {
            if is_digit(bytes[i]) && (i == 0 || !is_alnum(bytes[i - 1])) {
                let mut j = i;
                while j < n && is_digit(bytes[j]) && j - i < 4 {
                    j += 1;
                }
                let dlen = j - i;
                if (3..=4).contains(&dlen)
                    && j + 2 <= n
                    && &bytes[j..j + 2] == b"mv"
                    && satisfies_volt_after(&bytes[j + 2..])
                {
                    if let Ok(mv) = text[i..j].parse::<u32>()
                        && (200..=5500).contains(&mv)
                    {
                        let (s, e) = (i, j + 2);
                        if !overlaps(s, e, &used) {
                            used.push((s, e));
                            hits.push((i, format_voltage_float(mv as f64 / 1000.0)));
                        }
                    }
                    i = j + 2;
                    continue;
                }
            }
            i += 1;
        }
    }

    // 4. _VOLT_INFIX_RE: (?:^|[^a-z0-9]|PROC)(\d)v(\d{1,3}) + _VOLT_AFTER
    {
        let mut i = 0;
        while i + 2 < n {
            if is_digit(bytes[i])
                && bytes[i + 1] == b'v'
                && is_digit(bytes[i + 2])
                && ends_with_delim_or_proc(&bytes[..i])
            {
                let mut j = i + 2;
                while j < n && is_digit(bytes[j]) && j - (i + 2) < 3 {
                    j += 1;
                }
                if satisfies_volt_after(&bytes[j..]) {
                    let (s, e) = (i, j);
                    if !overlaps(s, e, &used) {
                        used.push((s, e));
                        hits.push((i, format_voltage_parts(&text[i..i + 1], &text[i + 2..j])));
                    }
                    i = e;
                    continue;
                }
            }
            i += 1;
        }
    }

    // 5. _VOLT_INT_RE: (?:^|[^a-z0-9]|PROC)([1-5])v(?=$|[^a-z0-9]|temp)
    {
        let mut i = 0;
        while i + 1 < n {
            if (b'1'..=b'5').contains(&bytes[i])
                && bytes[i + 1] == b'v'
                && ends_with_delim_or_proc(&bytes[..i])
            {
                let tail = &bytes[i + 2..];
                if tail.is_empty() || !is_alnum(tail[0]) || starts_with_glued_temp(tail, true) {
                    let (s, e) = (i, i + 2);
                    if !overlaps(s, e, &used) {
                        used.push((s, e));
                        hits.push((i, format!("{}V", bytes[i] as char)));
                    }
                    i = e;
                    continue;
                }
            }
            i += 1;
        }
    }

    // 6. _VOLT_VP_RE: (?:^|[^a-z0-9]|PROC)v([0-3])p(\d{1,3})(?=$|[^a-z0-9]|temp)
    {
        let mut i = 0;
        while i + 3 < n {
            if bytes[i] == b'v'
                && (b'0'..=b'3').contains(&bytes[i + 1])
                && bytes[i + 2] == b'p'
                && is_digit(bytes[i + 3])
                && ends_with_delim_or_proc(&bytes[..i])
            {
                let mut j = i + 3;
                while j < n && is_digit(bytes[j]) && j - (i + 3) < 3 {
                    j += 1;
                }
                let tail = &bytes[j..];
                if tail.is_empty() || !is_alnum(tail[0]) || starts_with_glued_temp(tail, true) {
                    let whole = &text[i + 1..i + 2];
                    let frac = &text[i + 3..j];
                    let mut allow = true;
                    if whole != "0" && (frac == "0" || frac == "00") {
                        // Guard release version tags like `lib_v1p0` unless immediately followed by temp
                        let t2 = if !tail.is_empty() && (tail[0] == b'_' || tail[0] == b'-') {
                            &tail[1..]
                        } else {
                            tail
                        };
                        if !starts_with_glued_temp(t2, true) {
                            allow = false;
                        }
                    }
                    if allow {
                        let (s, e) = (i, j);
                        if !overlaps(s, e, &used) {
                            used.push((s, e));
                            hits.push((i + 1, format_voltage_parts(whole, frac)));
                        }
                    }
                    i = j;
                    continue;
                }
            }
            i += 1;
        }
    }

    // 7. _VOLT_V3_RE: (?:^|[^a-z0-9]|PROC)v([0-3])(\d{2})(?=$|[^a-z0-9]|temp)
    {
        let mut i = 0;
        while i + 3 < n {
            if bytes[i] == b'v'
                && (b'0'..=b'3').contains(&bytes[i + 1])
                && is_digit(bytes[i + 2])
                && is_digit(bytes[i + 3])
                && ends_with_delim_or_proc(&bytes[..i])
            {
                let tail = &bytes[i + 4..];
                if tail.is_empty() || !is_alnum(tail[0]) || starts_with_glued_temp(tail, true) {
                    let (s, e) = (i, i + 4);
                    if !overlaps(s, e, &used) {
                        used.push((s, e));
                        hits.push((
                            i + 1,
                            format_voltage_parts(&text[i + 1..i + 2], &text[i + 2..i + 4]),
                        ));
                    }
                    i = e;
                    continue;
                }
            }
            i += 1;
        }
    }

    // 8. Bare decimal voltage without `v`, ONLY when immediately followed by explicit temp token
    if hits.is_empty() {
        let mut i = 0;
        while i + 3 < n {
            if (b'0'..=b'3').contains(&bytes[i])
                && (bytes[i + 1] == b'p' || bytes[i + 1] == b'.')
                && is_digit(bytes[i + 2])
                && ends_with_delim_or_proc(&bytes[..i])
            {
                let mut j = i + 2;
                while j < n && is_digit(bytes[j]) && j - (i + 2) < 3 {
                    j += 1;
                }
                let flen = j - (i + 2);
                if (2..=3).contains(&flen) {
                    let tail = &bytes[j..];
                    let t2 = if !tail.is_empty() && (tail[0] == b'_' || tail[0] == b'-') {
                        &tail[1..]
                    } else {
                        tail
                    };
                    if starts_with_glued_temp(t2, true) {
                        let (s, e) = (i, j);
                        if !overlaps(s, e, &used) {
                            used.push((s, e));
                            hits.push((i, format_voltage_parts(&text[i..i + 1], &text[i + 2..j])));
                        }
                        i = j;
                        continue;
                    }
                }
            }
            i += 1;
        }
    }

    hits.sort_by_key(|h| h.0);
    for (_, v_str) in hits {
        if !out.contains(&v_str) {
            out.push(v_str);
        }
    }
}

/// Find a voltage ending in `v` (`\d[p.]\d{1,3}v`) and return the index right after `v`.
fn voltage_end_after(bytes: &[u8], i: usize) -> Option<usize> {
    let n = bytes.len();
    if i + 3 < n && is_digit(bytes[i]) && (bytes[i + 1] == b'p' || bytes[i + 1] == b'.') {
        let mut j = i + 2;
        while j < n && is_digit(bytes[j]) && j - (i + 2) < 3 {
            j += 1;
        }
        if j > i + 2 && j < n && bytes[j] == b'v' {
            return Some(j + 1);
        }
    }
    None
}

fn extract_temperature(stem_low: &str, full_low: &str) -> (Option<i32>, String) {
    // Tier 1: glued or adjacent right after a voltage token ending in `v`
    for hay in [stem_low, full_low] {
        let b = hay.as_bytes();
        let n = b.len();
        // 1a. neg with `c`
        for i in 0..n {
            if let Some(mut p) = voltage_end_after(b, i) {
                if p < n && (b[p] == b'_' || b[p] == b'-') {
                    p += 1;
                }
                let neg_len = if b[p..].starts_with(b"minus") {
                    5
                } else if p < n && matches!(b[p], b'm' | b'n' | b'-') {
                    1
                } else {
                    0
                };
                if neg_len > 0 {
                    p += neg_len;
                    let ds = p;
                    while p < n && is_digit(b[p]) && p - ds < 3 {
                        p += 1;
                    }
                    if p > ds && p < n && b[p] == b'c' && (p + 1 == n || !is_alnum(b[p + 1])) {
                        let num: i32 = hay[ds..p].parse().unwrap_or(0);
                        if num > 0 && num <= 85 {
                            return (Some(-num), format!("-{num}C"));
                        }
                    }
                }
            }
        }
        // 1b. neg without `c`: [_ -](m|n|minus)(\d{2})
        for i in 0..n {
            if let Some(mut p) = voltage_end_after(b, i) {
                if p < n && (b[p] == b'_' || b[p] == b'-') {
                    p += 1;
                    let neg_len = if b[p..].starts_with(b"minus") {
                        5
                    } else if p < n && matches!(b[p], b'm' | b'n') {
                        1
                    } else {
                        0
                    };
                    if neg_len > 0 {
                        p += neg_len;
                        if p + 2 <= n
                            && is_digit(b[p])
                            && is_digit(b[p + 1])
                            && (p + 2 == n || !is_alnum(b[p + 2]))
                        {
                            let num: i32 = hay[p..p + 2].parse().unwrap_or(0);
                            if (10..=65).contains(&num) {
                                return (Some(-num), format!("-{num}C"));
                            }
                        }
                    }
                }
            }
        }
        // 1c. pos after v: (?:_|-)?p?(\d{1,3})c
        for i in 0..n {
            if let Some(mut p) = voltage_end_after(b, i) {
                if p < n && (b[p] == b'_' || b[p] == b'-') {
                    p += 1;
                }
                if p < n && b[p] == b'p' {
                    p += 1;
                }
                let ds = p;
                while p < n && is_digit(b[p]) && p - ds < 3 {
                    p += 1;
                }
                if p > ds && p < n && b[p] == b'c' && (p + 1 == n || !is_alnum(b[p + 1])) {
                    let num: i32 = hay[ds..p].parse().unwrap_or(-1);
                    if (0..=175).contains(&num) {
                        return (Some(num), format!("{num}C"));
                    }
                }
            }
        }
    }

    // Tier 2: explicit negative (`m40c`/`n40c`/`minus40c`/`-40c`) or explicit `p` positive (`p125c`)
    for hay in [stem_low, full_low] {
        let b = hay.as_bytes();
        let n = b.len();
        for i in 0..n {
            if i > 0 && is_alnum(b[i - 1]) {
                continue;
            }
            let neg_len = if b[i..].starts_with(b"minus") {
                5
            } else if matches!(b[i], b'm' | b'n' | b'-') {
                1
            } else {
                0
            };
            if neg_len > 0 {
                let mut p = i + neg_len;
                let ds = p;
                while p < n && is_digit(b[p]) && p - ds < 3 {
                    p += 1;
                }
                if p > ds && p < n && b[p] == b'c' && (p + 1 == n || !is_alnum(b[p + 1])) {
                    let num: i32 = hay[ds..p].parse().unwrap_or(0);
                    if num > 0 && num <= 85 {
                        return (Some(-num), format!("-{num}C"));
                    }
                }
            }
        }
        for i in 0..n {
            if i > 0 && is_alnum(b[i - 1]) {
                continue;
            }
            if b[i] == b'p' {
                let mut p = i + 1;
                let ds = p;
                while p < n && is_digit(b[p]) && p - ds < 3 {
                    p += 1;
                }
                if p > ds && p < n && b[p] == b'c' && (p + 1 == n || !is_alnum(b[p + 1])) {
                    let num: i32 = hay[ds..p].parse().unwrap_or(-1);
                    if (0..=175).contains(&num) {
                        return (Some(num), format!("{num}C"));
                    }
                }
            }
        }
    }

    // Tier 3: standalone `<N>c`, preferring common IC corner temperatures near tail
    for hay in [stem_low, full_low] {
        let b = hay.as_bytes();
        let n = b.len();
        let mut valid = Vec::new();
        for i in 0..n {
            if i > 0 && is_alnum(b[i - 1]) {
                continue;
            }
            if is_digit(b[i]) {
                let mut p = i;
                while p < n && is_digit(b[p]) && p - i < 3 {
                    p += 1;
                }
                if p > i && p < n && b[p] == b'c' && (p + 1 == n || !is_alnum(b[p + 1])) {
                    if let Ok(num) = hay[i..p].parse::<i32>()
                        && (0..=175).contains(&num)
                    {
                        valid.push(num);
                    }
                }
            }
        }
        if valid.is_empty() {
            continue;
        }
        if let Some(&pick) = valid.iter().rev().find(|n| COMMON_IC_TEMPS.contains(n)) {
            return (Some(pick), format!("{pick}C"));
        }
        if let Some(&pick) = valid.iter().rev().find(|&&n| n == 0 || n >= 20) {
            return (Some(pick), format!("{pick}C"));
        }
    }

    (None, "未识别".to_string())
}

fn parse_rc_alias_target(val: &str) -> (Option<String>, Option<String>, bool) {
    let s = val.trim();
    if s.is_empty() {
        return (None, None, false);
    }
    let mut base: Option<String> = None;
    let mut cc: Option<String> = None;
    let mut is_t = false;
    for tok in s.split(['_', '-', '.']).filter(|t| !t.is_empty()) {
        let low = tok.to_lowercase();
        if let Some(&(b, tf)) = RC_BASE_MAP.get(low.as_str()) {
            base = Some(b.to_string());
            is_t = is_t || tf;
        } else if low == "typical" || low == "typ" {
            base = Some("typical".to_string());
        } else if let Some(&(c, tf)) = CC_AXIS_MAP.get(low.as_str()) {
            cc = Some(c.to_string());
            is_t = is_t || tf;
        } else if low == "t" {
            is_t = true;
        }
    }
    if base.is_none() && cc.is_none() {
        base = Some(s.to_string());
    }
    (base, cc, is_t)
}

fn match_rc_glued_temp(low: &str) -> Option<&'static str> {
    for kw in [
        "rcworst", "rcbest", "rcmax", "rcmin", "cworst", "cbest", "cmax", "cmin",
    ] {
        if let Some(rest) = low.strip_prefix(kw) {
            let b = rest.as_bytes();
            if !b.is_empty() && starts_with_glued_temp(b, false) {
                // Verify entire token is consumed by glued temp
                let mut idx = usize::from(matches!(b[0], b'm' | b'n' | b'p'));
                let ds = idx;
                while idx < b.len() && is_digit(b[idx]) {
                    idx += 1;
                }
                if (1..=3).contains(&(idx - ds)) && idx + 1 == b.len() && b[idx] == b'c' {
                    return Some(kw);
                }
            }
        }
    }
    None
}

pub fn parse_rc_from_filename(
    filename: &str,
    has_pvt: bool,
    custom_rules: Option<&Value>,
) -> RcInfo {
    let cr = custom_rules.and_then(Value::as_object);
    let enable_typical = cr
        .and_then(|m| m.get("enable_typical_rc"))
        .and_then(Value::as_bool)
        .unwrap_or(true);

    let mut base_map: HashMap<String, (String, bool)> = RC_BASE_MAP
        .iter()
        .map(|(&k, &(b, t))| (k.to_string(), (b.to_string(), t)))
        .collect();
    let mut cc_map: HashMap<String, (String, bool)> = CC_AXIS_MAP
        .iter()
        .map(|(&k, &(c, t))| (k.to_string(), (c.to_string(), t)))
        .collect();
    let mut multi_tok_aliases: HashMap<Vec<String>, (Option<String>, Option<String>, bool)> =
        HashMap::new();
    let mut composite_aliases: HashMap<String, (Option<String>, Option<String>, bool)> =
        HashMap::new();

    if let Some(cr_obj) = cr {
        if let Some(m) = cr_obj.get("rc_base_aliases").and_then(Value::as_object) {
            for (k, v) in m {
                let kl = k.trim().to_lowercase();
                let (b, _, tf) = parse_rc_alias_target(v.as_str().unwrap_or(""));
                if !kl.is_empty()
                    && let Some(b_str) = b
                {
                    let ktoks: Vec<String> = kl
                        .split(['_', '-', '.'])
                        .filter(|s| !s.is_empty())
                        .map(ToString::to_string)
                        .collect();
                    if ktoks.len() > 1 {
                        multi_tok_aliases.insert(ktoks, (Some(b_str), None, tf));
                    } else if ktoks.len() == 1 {
                        base_map.insert(ktoks[0].clone(), (b_str, tf));
                    }
                }
            }
        }
        if let Some(m) = cr_obj.get("cc_axis_aliases").and_then(Value::as_object) {
            for (k, v) in m {
                let kl = k.trim().to_lowercase();
                let (_, c, tf) = parse_rc_alias_target(v.as_str().unwrap_or(""));
                if !kl.is_empty()
                    && let Some(c_str) = c
                {
                    let ktoks: Vec<String> = kl
                        .split(['_', '-', '.'])
                        .filter(|s| !s.is_empty())
                        .map(ToString::to_string)
                        .collect();
                    if ktoks.len() > 1 {
                        multi_tok_aliases.insert(ktoks, (None, Some(c_str), tf));
                    } else if ktoks.len() == 1 {
                        cc_map.insert(ktoks[0].clone(), (c_str, tf));
                    }
                }
            }
        }
        if let Some(m) = cr_obj.get("rc_aliases").and_then(Value::as_object) {
            for (k, v) in m {
                let kl = k.trim().to_lowercase();
                let vs = v.as_str().unwrap_or("").trim();
                if !kl.is_empty() && !vs.is_empty() {
                    let parsed_v = parse_rc_alias_target(vs);
                    let ktoks: Vec<String> = kl
                        .split(['_', '-', '.'])
                        .filter(|s| !s.is_empty())
                        .map(ToString::to_string)
                        .collect();
                    if ktoks.len() > 1 {
                        multi_tok_aliases.insert(ktoks, parsed_v);
                    } else if ktoks.len() == 1 {
                        composite_aliases.insert(ktoks[0].clone(), parsed_v);
                    }
                }
            }
        }
    }

    let max_multi_len = multi_tok_aliases.keys().map(Vec::len).max().unwrap_or(0);
    let stem = strip_timing_ext(filename);
    let tokens: Vec<&str> = stem.split(['_', '-', '.']).filter(|s| !s.is_empty()).collect();
    let low_tokens: Vec<String> = tokens.iter().map(|s| s.to_lowercase()).collect();

    let mut info = RcInfo::default();
    let mut raw_parts: Vec<String> = Vec::new();
    let mut last_rc_idx: isize = -2;

    let mut i = 0usize;
    while i < tokens.len() {
        let tok = tokens[i];
        let low = low_tokens[i].as_str();

        if max_multi_len > 1 {
            let mut matched_span = 0usize;
            for span in (2..=max_multi_len.min(tokens.len() - i)).rev() {
                let slice: Vec<String> = low_tokens[i..i + span].to_vec();
                if let Some((b, c, is_t)) = multi_tok_aliases.get(&slice) {
                    if let Some(b_str) = b {
                        if info.rc_base.as_deref().is_some_and(|x| x != b_str) {
                            info.conflict = true;
                        }
                        info.rc_base = Some(b_str.clone());
                    }
                    if let Some(c_str) = c {
                        if info.cc_axis.as_deref().is_some_and(|x| x != c_str) {
                            info.conflict = true;
                        }
                        info.cc_axis = Some(c_str.clone());
                    }
                    info.temp_scaled = info.temp_scaled || *is_t;
                    for t in &tokens[i..i + span] {
                        raw_parts.push((*t).to_string());
                    }
                    last_rc_idx = (i + span - 1) as isize;
                    matched_span = span;
                    break;
                }
            }
            if matched_span > 0 {
                i += matched_span;
                continue;
            }
        }

        if let Some((base, is_t)) = base_map.get(low) {
            if info.rc_base.as_deref().is_some_and(|x| x != base) {
                info.conflict = true;
            }
            info.rc_base = Some(base.clone());
            info.temp_scaled = info.temp_scaled || *is_t;
            raw_parts.push(tok.to_string());
            last_rc_idx = i as isize;
            i += 1;
            continue;
        }

        if let Some((cc, is_t)) = cc_map.get(low) {
            if info.cc_axis.as_deref().is_some_and(|x| x != cc) {
                info.conflict = true;
            }
            info.cc_axis = Some(cc.clone());
            info.temp_scaled = info.temp_scaled || *is_t;
            raw_parts.push(tok.to_string());
            last_rc_idx = i as isize;
            i += 1;
            continue;
        }

        if let Some(core) = match_rc_glued_temp(low)
            && let Some((base, is_t)) = base_map.get(core)
        {
            if info.rc_base.as_deref().is_some_and(|x| x != base) {
                info.conflict = true;
            }
            info.rc_base = Some(base.clone());
            info.temp_scaled = info.temp_scaled || *is_t;
            raw_parts.push(tok.to_string());
            last_rc_idx = i as isize;
            i += 1;
            continue;
        }

        if let Some((b, c, is_t)) = composite_aliases.get(low) {
            if let Some(b_str) = b {
                if info.rc_base.as_deref().is_some_and(|x| x != b_str) {
                    info.conflict = true;
                }
                info.rc_base = Some(b_str.clone());
            }
            if let Some(c_str) = c {
                if info.cc_axis.as_deref().is_some_and(|x| x != c_str) {
                    info.conflict = true;
                }
                info.cc_axis = Some(c_str.clone());
            }
            info.temp_scaled = info.temp_scaled || *is_t;
            raw_parts.push(tok.to_string());
            last_rc_idx = i as isize;
            i += 1;
            continue;
        }

        if enable_typical && has_pvt && (low == "typical" || low == "typ") && info.rc_base.is_none()
        {
            info.rc_base = Some("typical".to_string());
            raw_parts.push(tok.to_string());
            last_rc_idx = i as isize;
            i += 1;
            continue;
        }

        if low == "t" && (i as isize) == last_rc_idx + 1 {
            info.temp_scaled = true;
            raw_parts.push(tok.to_string());
            last_rc_idx = i as isize;
        }
        i += 1;
    }

    if !raw_parts.is_empty() {
        info.rc_raw = Some(raw_parts.join("_"));
    }

    if let Some(sem_map) = cr.and_then(|m| m.get("rc_semantic_map")).and_then(Value::as_object)
        && let Some(raw) = &info.rc_raw
        && let Some(rule) = sem_map
            .get(raw)
            .or_else(|| sem_map.get(&raw.to_lowercase()))
            .and_then(Value::as_object)
    {
        if let Some(b) = rule.get("rc_base").and_then(Value::as_str)
            && !b.trim().is_empty()
        {
            info.rc_base = Some(b.trim().to_string());
        }
        if let Some(cc_val) = rule.get("cc_axis") {
            info.cc_axis = cc_val
                .as_str()
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty());
        }
        if let Some(ts) = rule.get("temp_scaled").and_then(Value::as_bool) {
            info.temp_scaled = ts;
        }
    }

    info
}

fn apply_alias_map(stem_low: &str, full_low: &str, aliases: &serde_json::Map<String, Value>) -> Option<String> {
    let mut pairs: Vec<(String, String)> = aliases
        .iter()
        .filter_map(|(k, v)| {
            let ks = k.trim().to_lowercase();
            let vs = v.as_str()?.trim().to_string();
            if ks.is_empty() || vs.is_empty() {
                None
            } else {
                Some((ks, vs))
            }
        })
        .collect();
    pairs.sort_by(|a, b| b.0.len().cmp(&a.0.len()));
    for hay in [stem_low, full_low] {
        for (pat, target) in &pairs {
            if hay.contains(pat.as_str()) {
                return Some(target.clone());
            }
        }
    }
    None
}

fn extract_models(full_low: &str) -> Vec<String> {
    let bytes = full_low.as_bytes();
    let n = bytes.len();
    let mut found: HashSet<&'static str> = HashSet::new();
    let candidates: [(&[u8], &'static str); 10] = [
        (b"non_pg", "NPG"),
        (b"no_pg", "NPG"),
        (b"ccsn", "CCSN"),
        (b"ccsp", "CCSP"),
        (b"nldm", "NLDM"),
        (b"ecsm", "ECSM"),
        (b"ccs", "CCS"),
        (b"lvf", "LVF"),
        (b"npg", "NPG"),
        (b"pg", "PG"),
    ];
    for pos in 0..n {
        if pos > 0 && is_alnum(bytes[pos - 1]) {
            continue;
        }
        let rest = &bytes[pos..];
        for &(pat, canonical) in &candidates {
            if rest.starts_with(pat) {
                let end = pos + pat.len();
                if end == n || !is_alnum(bytes[end]) {
                    found.insert(canonical);
                    break;
                }
            }
        }
    }
    if found.contains("NPG") {
        found.remove("PG");
    }
    MODEL_TOKENS
        .iter()
        .filter(|&&t| found.contains(t))
        .map(|&t| t.to_string())
        .collect()
}

pub fn parse_pvt_from_path(rel_path: &str, custom_rules: Option<&Value>) -> PvtParsed {
    let norm = rel_path.replace('\\', "/");
    let stem = strip_timing_ext(&norm);
    let stem_low = stem.to_lowercase();
    let full_low = norm.to_lowercase();
    let cr = custom_rules.and_then(Value::as_object);

    // 1. Process
    let mut vt_prefixes: Vec<String> = match cr.and_then(|m| m.get("vt_prefixes")).and_then(Value::as_array) {
        Some(arr) => arr
            .iter()
            .filter_map(Value::as_str)
            .map(|s| s.trim().to_lowercase())
            .filter(|s| !s.is_empty())
            .collect(),
        None => DEFAULT_VT_PREFIXES.iter().map(|s| (*s).to_string()).collect(),
    };
    vt_prefixes.sort_by(|a, b| b.len().cmp(&a.len()));

    let mut proc = "未识别".to_string();
    let mut proc_from_fallback = false;
    if let Some(aliases) = cr.and_then(|m| m.get("process_aliases")).and_then(Value::as_object)
        && let Some(alias_p) = apply_alias_map(&stem_low, &full_low, aliases)
    {
        proc = alias_p.to_uppercase();
    }
    if proc == "未识别" {
        if let Some(raw_p) = find_process_token(&stem_low, &vt_prefixes, true)
            .or_else(|| find_process_token(&full_low, &vt_prefixes, true))
        {
            proc = normalize_process_token(&raw_p);
        } else if let Some(raw_p) = find_process_token(&stem_low, &vt_prefixes, false)
            .or_else(|| find_process_token(&full_low, &vt_prefixes, false))
        {
            proc_from_fallback = true;
            proc = normalize_process_token(&raw_p);
        }
    }

    // 2. Voltage(s)
    let mut voltages = Vec::new();
    collect_voltages(&stem_low, &mut voltages);
    if voltages.is_empty() {
        collect_voltages(&full_low, &mut voltages);
    }
    let voltage = if voltages.is_empty() {
        "未识别".to_string()
    } else {
        voltages.join(" / ")
    };

    // 3. Temperature
    let (temp_val, temperature) = extract_temperature(&stem_low, &full_low);

    // 4. 3-axis RC Corner
    let has_explicit_pvt =
        (proc != "未识别" && !proc_from_fallback) && (!voltages.is_empty() || temp_val.is_some());
    let fname = Path::new(&norm)
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or(&norm);
    let mut rc_info = parse_rc_from_filename(fname, has_explicit_pvt, custom_rules);
    if rc_info.rc_base.is_none() && rc_info.cc_axis.is_none() && norm.contains('/') {
        let dir_rc = parse_rc_from_filename(&norm.replace('/', "_"), has_explicit_pvt, custom_rules);
        if dir_rc.rc_base.is_some() || dir_rc.cc_axis.is_some() {
            rc_info = dir_rc;
        }
    }
    let rc = rc_info.canonical_label();

    // 5. Timing models
    let models = extract_models(&full_low);

    // 6. Directory context
    let ctx_vec = extract_dir_context(&norm);
    let context = if ctx_vec.is_empty() {
        "根目录".to_string()
    } else {
        ctx_vec.join(" / ")
    };
    let context_key = extract_dir_context_key(&norm).join("/");

    PvtParsed {
        stem,
        process: proc,
        voltage,
        voltages,
        temperature,
        temp_val,
        rc,
        rc_base: rc_info.rc_base,
        cc_axis: rc_info.cc_axis,
        temp_scaled: rc_info.temp_scaled,
        rc_raw: rc_info.rc_raw,
        rc_conflict: rc_info.conflict,
        models,
        context,
        context_key,
    }
}

pub fn extract_liberty_fact_pvt(fact: &Value) -> (Vec<String>, Option<String>, Option<i32>) {
    let mut voltages = Vec::new();
    let mut temp_val = None;
    let mut temp_disp = None;
    if let Some(ocs) = fact
        .get("objects")
        .and_then(|o| o.get("operating_conditions"))
        .and_then(Value::as_array)
    {
        for oc in ocs {
            if let Some(v) = oc.get("voltage").and_then(Value::as_f64)
                && (0.05..=20.0).contains(&v)
            {
                let vs = format_voltage_float(v);
                if !voltages.contains(&vs) {
                    voltages.push(vs);
                }
            }
            if temp_val.is_none()
                && let Some(t) = oc.get("temperature").and_then(Value::as_f64)
                && (-65.0..=200.0).contains(&t)
            {
                let ti = t.round() as i32;
                temp_val = Some(ti);
                temp_disp = Some(format!("{ti}C"));
            }
        }
    }
    (voltages, temp_disp, temp_val)
}

/// Build summary PVT & RC corner set for a list of `(view, rel_path)` members (used by `PVT_RC_CORNER_DIFF`).
pub fn build_corner_signature_map(
    members: &[(String, String)],
    custom_rules: Option<&Value>,
) -> BTreeMap<String, (PvtParsed, BTreeSet<String>)> {
    let mut out: BTreeMap<String, (PvtParsed, BTreeSet<String>)> = BTreeMap::new();
    for (view, path) in members {
        if view != "LIBERTY" && view != "DB" {
            continue;
        }
        let parsed = parse_pvt_from_path(path, custom_rules);
        let key = format!(
            "{} | {} | {} | {}",
            parsed.process, parsed.voltage, parsed.temperature, parsed.rc
        );
        out.entry(key)
            .or_insert_with(|| (parsed, BTreeSet::new()))
            .1
            .insert(path.clone());
    }
    out
}

pub fn pvt_parsed_to_json(p: &PvtParsed) -> Value {
    json!({
        "stem": p.stem,
        "process": p.process,
        "voltage": p.voltage,
        "voltages": p.voltages,
        "temperature": p.temperature,
        "temp_val": p.temp_val,
        "rc": p.rc,
        "rc_base": p.rc_base,
        "cc_axis": p.cc_axis,
        "temp_scaled": p.temp_scaled,
        "rc_raw": p.rc_raw,
        "rc_conflict": p.rc_conflict,
        "models": p.models,
        "context": p.context,
        "context_key": p.context_key,
    })
}
