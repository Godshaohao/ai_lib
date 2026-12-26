//! Pluggable View -> Parser registry, signatures, and metadata matching `facts/registry.py`.

use std::path::Path;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::cdl::{CDL_PARSER_NAME, CDL_PARSER_VERSION, parse_netlist_file};
use crate::error::{FactsError, Result};
use crate::lef::{LEF_FULL_VERSION, LEF_PARSER_NAME, parse_lef_file};
use crate::liberty::{
    LIBERTY_RS_FULL_VERSION, LIBERTY_RS_PARSER_NAME, LibertyOptions, parse_liberty_file,
};
use crate::verilog::{VERILOG_PARSER_NAME, VERILOG_PARSER_VERSION, parse_verilog_file};

pub const SUPPORTED_VIEWS: [&str; 5] = ["LEF", "LIBERTY", "VERILOG", "CDL", "SPICE"];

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
