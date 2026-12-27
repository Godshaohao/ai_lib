//! Pluggable View -> Parser registry, signatures, and metadata matching `facts/registry.py`.

use std::path::Path;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::cdl::{CDL_PARSER_NAME, CDL_PARSER_VERSION, parse_netlist_file, parse_netlist_text};
use crate::error::{FactsError, Result};
use crate::io::decode_strict_utf8_bytes;
use crate::lef::{LEF_FULL_VERSION, LEF_PARSER_NAME, parse_lef_file, parse_lef_text};
use crate::liberty::{
    LIBERTY_RS_FULL_VERSION, LIBERTY_RS_PARSER_NAME, LibertyOptions, parse_liberty_file,
    parse_liberty_text,
};
use crate::verilog::{
    VERILOG_PARSER_NAME, VERILOG_PARSER_VERSION, parse_verilog_file, parse_verilog_text,
};

pub const SUPPORTED_VIEWS: [&str; 5] = ["LEF", "LIBERTY", "VERILOG", "CDL", "SPICE"];

/// Explicit parse profile separating full Stage-1 parity facts (`LegacyFull`) from
/// high-throughput interface/PVT check facts (`InterfaceNoLut`) that skip LUT & internal-power summaries.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Default)]
pub enum ParseProfile {
    #[default]
    LegacyFull,
    InterfaceNoLut,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ParserInfo {
    pub view: String,
    pub name: String,
    pub version: String,
    pub signature: String,
}

#[derive(Clone, Debug)]
pub struct ParsedFacts {
    pub raw_sha256: String,
    pub facts: Value,
}

pub fn supported_views() -> &'static [&'static str] {
    &SUPPORTED_VIEWS
}

fn active_meta(view: &str) -> Result<(&'static str, &'static str, String)> {
    match view.to_uppercase().as_str() {
        "LEF" => Ok((
            LEF_PARSER_NAME,
            LEF_FULL_VERSION,
            format!("{LEF_PARSER_NAME}:{LEF_FULL_VERSION}"),
        )),
        "LIBERTY" => Ok((
            LIBERTY_RS_PARSER_NAME,
            LIBERTY_RS_FULL_VERSION,
            format!("{LIBERTY_RS_PARSER_NAME}:{LIBERTY_RS_FULL_VERSION}"),
        )),
        "VERILOG" => Ok((
            VERILOG_PARSER_NAME,
            VERILOG_PARSER_VERSION,
            format!("{VERILOG_PARSER_NAME}:{VERILOG_PARSER_VERSION}"),
        )),
        "CDL" => Ok((
            CDL_PARSER_NAME,
            CDL_PARSER_VERSION,
            format!("{CDL_PARSER_NAME}:{CDL_PARSER_VERSION}:CDL"),
        )),
        "SPICE" => Ok((
            CDL_PARSER_NAME,
            CDL_PARSER_VERSION,
            format!("{CDL_PARSER_NAME}:{CDL_PARSER_VERSION}:SPICE"),
        )),
        other => Err(FactsError::UnsupportedView(format!(
            "不支持解析的 View: {other}"
        ))),
    }
}

/// Deterministic parser identity matching Python `facts/registry.py:parser_signature`.
pub fn parser_signature(view: &str, allow_pg: bool) -> Result<String> {
    let norm = view.to_uppercase();
    let (_, _, sig) = active_meta(&norm)?;
    let pg = usize::from(allow_pg);
    Ok(format!("{norm}|{sig}|pg={pg}"))
}

/// Profile-aware parser signature: `LegacyFull` keeps the exact Stage-1 signature;
/// `InterfaceNoLut` distinguishes `LIBERTY` so full-LUT and no-LUT cached pools never collide.
pub fn parser_signature_for_profile(
    view: &str,
    allow_pg: bool,
    profile: ParseProfile,
) -> Result<String> {
    let base = parser_signature(view, allow_pg)?;
    if profile == ParseProfile::InterfaceNoLut && view.eq_ignore_ascii_case("LIBERTY") {
        Ok(format!("{base}|profile=interface_nolut"))
    } else {
        Ok(base)
    }
}

pub fn current_parser_info(view: &str, allow_pg: bool) -> Option<ParserInfo> {
    let norm = view.to_uppercase();
    let (name, version, _) = active_meta(&norm).ok()?;
    let signature = parser_signature(&norm, allow_pg).ok()?;
    Some(ParserInfo {
        view: norm,
        name: name.to_string(),
        version: version.to_string(),
        signature,
    })
}

/// Parse any supported view (`LEF`, `LIBERTY`, `VERILOG`, `CDL`, `SPICE`) with single-pass SHA-256.
pub fn parse_file_payload(path: &Path, view: &str, allow_pg: bool) -> Result<ParsedFacts> {
    let norm = view.to_uppercase();
    let (raw_sha256, facts) = match norm.as_str() {
        "LEF" => parse_lef_file(path, allow_pg)?,
        "LIBERTY" => parse_liberty_file(
            path,
            LibertyOptions {
                allow_pg,
                include_lut_values: false,
                allow_multi_library: false,
                skip_lut_summaries: false,
            },
        )?,
        "VERILOG" => parse_verilog_file(path)?,
        "CDL" => parse_netlist_file(path, "CDL")?,
        "SPICE" => parse_netlist_file(path, "SPICE")?,
        other => {
            return Err(FactsError::UnsupportedView(format!(
                "不支持解析的 View: {other}"
            )));
        }
    };
    Ok(ParsedFacts { raw_sha256, facts })
}

/// Parse directly from already-read raw bytes and precomputed full SHA-256 (zero second disk read,
/// eliminating TOCTOU between hash lookup and parse).
pub fn parse_file_bytes_payload(
    path_hint: &Path,
    raw_bytes: &[u8],
    raw_sha256: &str,
    view: &str,
    allow_pg: bool,
    profile: ParseProfile,
) -> Result<ParsedFacts> {
    let norm = view.to_uppercase();
    let text = decode_strict_utf8_bytes(raw_bytes, &path_hint.display().to_string())?;
    let facts = match norm.as_str() {
        "LEF" => parse_lef_text(&text, allow_pg)?,
        "LIBERTY" => parse_liberty_text(
            &text,
            Some(path_hint),
            LibertyOptions {
                allow_pg,
                include_lut_values: false,
                allow_multi_library: false,
                skip_lut_summaries: matches!(profile, ParseProfile::InterfaceNoLut),
            },
        )?,
        "VERILOG" => parse_verilog_text(&text)?,
        "CDL" => parse_netlist_text(&text, "CDL")?,
        "SPICE" => parse_netlist_text(&text, "SPICE")?,
        other => {
            return Err(FactsError::UnsupportedView(format!(
                "不支持解析的 View: {other}"
            )));
        }
    };
    Ok(ParsedFacts {
        raw_sha256: raw_sha256.to_string(),
        facts,
    })
}
