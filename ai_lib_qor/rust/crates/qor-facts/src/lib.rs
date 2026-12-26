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
pub use liberty::LibertyOptions;
pub use registry::{
    ParsedFacts, ParserInfo, current_parser_info, parse_file_payload, parser_signature,
    supported_views,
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
}
