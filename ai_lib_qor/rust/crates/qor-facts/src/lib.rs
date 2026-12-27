//! Layer 2 (`qor-facts`): pluggable FileFacts parsers for Liberty (`liberty-db 0.17.5`),
//! LEF (v2.6), CDL/SPICE (v2.0), and Verilog (v2.3) with single-pass SHA-256 hashing.

pub mod cdl;
pub mod error;
pub mod io;
pub mod lef;
pub mod liberty;
pub mod registry;
pub mod verilog;

pub use error::{FactsError, Result};
pub use io::{decode_strict_utf8_bytes, read_raw_with_sha256, read_strict_utf8_with_sha256};
pub use liberty::LibertyOptions;
pub use registry::{
    ParseProfile, ParsedFacts, ParserInfo, current_parser_info, parse_file_bytes_payload,
    parse_file_payload, parser_signature, parser_signature_for_profile, supported_views,
};

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    #[test]
    fn parser_signatures_match_python_exactly() {
        assert_eq!(
            parser_signature("LEF", true).unwrap(),
            "LEF|src_qor_lef:2.6+adapter-1.1|pg=1"
        );
        assert_eq!(
            parser_signature("LIBERTY", true).unwrap(),
            "LIBERTY|liberty_db_rs:0.17.5+tool-0.1.0+adapter-1.0|pg=1"
        );
        assert_eq!(
            parser_signature("VERILOG", false).unwrap(),
            "VERILOG|src_qor_verilog:2.3|pg=0"
        );
        assert_eq!(
            parser_signature("CDL", false).unwrap(),
            "CDL|src_qor_cdl:2.0:CDL|pg=0"
        );
        assert_eq!(
            parser_signature("SPICE", false).unwrap(),
            "SPICE|src_qor_cdl:2.0:SPICE|pg=0"
        );
    }

    #[test]
    fn lef_tristate_and_pg_guard() {
        let mut f = tempfile::NamedTempFile::new().unwrap();
        writeln!(
            f,
            r#"
VERSION 5.8 ;
MACRO BUF_X1
  SIZE 1.2 BY 2.4 ;
  PIN A
    DIRECTION INPUT ;
  END A
  PIN Z
    DIRECTION OUTPUT TRISTATE ;
  END Z
  PIN VDD
    DIRECTION INOUT ;
    USE POWER ;
  END VDD
END BUF_X1
"#
        )
        .unwrap();
        // allow_pg=false must reject POWER pin
        assert!(parse_file_payload(f.path(), "LEF", false).is_err());

        let parsed = parse_file_payload(f.path(), "LEF", true).unwrap();
        let macros = parsed.facts["objects"]["macros"].as_array().unwrap();
        assert_eq!(macros.len(), 1);
        assert_eq!(macros[0]["pins"][1]["direction"], "OUTPUT TRISTATE");
        assert_eq!(macros[0]["pins"][2]["use"], "POWER");
    }

    #[test]
    fn cdl_continuation_and_verilog_ports() {
        let mut cdl = tempfile::NamedTempFile::new().unwrap();
        writeln!(
            cdl,
            "* comment\n.INCLUDE \"base.cdl\"\n.SUBCKT INV A Z\n+ VDD VSS\nM1 Z A VDD VDD PMOS W=1u\n.ENDS\n"
        )
        .unwrap();
        let p = parse_file_payload(cdl.path(), "CDL", false).unwrap();
        let subckts = p.facts["objects"]["subcircuits"].as_array().unwrap();
        assert_eq!(subckts[0]["name"], "INV");
        assert_eq!(subckts[0]["pin_count"], 4);
        assert_eq!(subckts[0]["instance_count"], 1);

        let mut v = tempfile::NamedTempFile::new().unwrap();
        writeln!(
            v,
            "module TOP(input [3:0] a, output z);\nendmodule\n"
        )
        .unwrap();
        let vp = parse_file_payload(v.path(), "VERILOG", false).unwrap();
        let mods = vp.facts["objects"]["modules"].as_array().unwrap();
        assert_eq!(mods[0]["ports"]["a"]["width"], 4);
        assert_eq!(mods[0]["ports"]["z"]["direction"], "output");
    }

    #[test]
    fn liberty_interface_nolut_profile_skips_lut_summaries_and_matches_bytes_entry() {
        let lib_text = r#"
library(test_lib) {
  time_unit : "1ns";
  voltage_unit : "1V";
  nom_voltage : 0.8;
  nom_temperature : 25;
  cell(INV_X1) {
    area : 1.5;
    pg_pin(VDD) { pg_type : primary_power; voltage_name : VDD; }
    pin(A) { direction : input; capacitance : 0.01; }
    pin(Z) {
      direction : output;
      function : "!A";
      timing() {
        related_pin : "A";
        cell_rise(scalar) { values("0.1"); }
      }
      internal_power() {
        related_pin : "A";
        rise_power(scalar) { values("0.05"); }
      }
    }
  }
}
"#;
        let mut f = tempfile::NamedTempFile::new().unwrap();
        f.write_all(lib_text.as_bytes()).unwrap();
        let (raw, sha, _) = read_raw_with_sha256(f.path()).unwrap();

        let full = parse_file_bytes_payload(
            f.path(),
            &raw,
            &sha,
            "LIBERTY",
            true,
            ParseProfile::LegacyFull,
        )
        .unwrap();
        let nolut = parse_file_bytes_payload(
            f.path(),
            &raw,
            &sha,
            "LIBERTY",
            true,
            ParseProfile::InterfaceNoLut,
        )
        .unwrap();

        // LegacyFull keeps timing_arcs / internal_power
        assert!(full.facts["objects"]["cells"][0]["pins"][1].get("timing_arcs").is_some());
        assert!(full.facts["objects"]["cells"][0]["pins"][1].get("internal_power").is_some());
        // InterfaceNoLut skips them completely and preserves cells/pins/pg_pins/operating_conditions
        assert!(nolut.facts["objects"]["cells"][0]["pins"][1].get("timing_arcs").is_none());
        assert!(nolut.facts["objects"]["cells"][0]["pins"][1].get("internal_power").is_none());
        assert_eq!(nolut.facts["objects"]["cells"][0]["name"], "INV_X1");
        assert_eq!(nolut.facts["objects"]["cells"][0]["pins"][1]["direction"], "output");
        assert_eq!(nolut.facts["objects"]["cells"][0]["pg_pins"][0]["name"], "VDD");
        // Signatures are cleanly separated for LIBERTY
        assert_ne!(
            parser_signature_for_profile("LIBERTY", true, ParseProfile::LegacyFull).unwrap(),
            parser_signature_for_profile("LIBERTY", true, ParseProfile::InterfaceNoLut).unwrap()
        );
    }
}
