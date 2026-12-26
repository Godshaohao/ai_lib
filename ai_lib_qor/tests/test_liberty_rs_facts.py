"""Regression tests for the static Rust `liberty-facts` backend, P0/P1 schema extraction, and pre-checks."""
import gzip
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from ai_lib_qor.facts.liberty_rs import parse_liberty_rs, resolve_liberty_rs_binary
from ai_lib_qor.facts.registry import (
    current_parser_info,
    parse_liberty,
    parse_liberty_python,
    parser_signature,
    shadow_compare_liberty,
)
from ai_lib_qor.versions.store import validate


_RICH_LIB = """\
/* Header comment */
library (demo_tt_0p8v_25c) {
  delay_model : table_lookup;
  time_unit : "1ns";
  voltage_unit : "1V";
  current_unit : "1mA";
  pulling_resistance_unit : "1kohm";
  capacitive_load_unit (1, pf);
  leakage_power_unit : "1nW";
  nom_process : 1.0;
  nom_voltage : 0.8;
  nom_temperature : 25.0;
  voltage_map (VDD, 0.8);
  voltage_map (VSS, 0.0);
  default_operating_conditions : tt_0p8v_25c;
  operating_conditions (tt_0p8v_25c) {
    process : 1.0;
    voltage : 0.8;
    temperature : 25.0;
    tree_type : balanced_tree;
  }
  type (bus2) {
    base_type : array;
    data_type : bit;
    bit_width : 2;
    bit_from : 1;
    bit_to : 0;
    downto : true;
  }
  lu_table_template (delay_2x2) {
    variable_1 : input_net_transition;
    variable_2 : total_output_net_capacitance;
    index_1 ("0.01, 0.05");
    index_2 ("0.001, 0.01");
  }
  power_lut_template (pwr_2x1) {
    variable_1 : input_transition_time;
    index_1 ("0.01, 0.05");
  }
  cell (AND2_X1) {
    area : 1.25;
    cell_footprint : "and2";
    cell_leakage_power : 2.5;
    pg_pin (VDD) {
      pg_type : primary_power;
      voltage_name : VDD;
    }
    pg_pin (VSS) {
      pg_type : primary_ground;
      voltage_name : VSS;
    }
    leakage_power () {
      related_pg_pin : VDD;
      when : "A1*A2";
      value : 3.1;
    }
    pin (A1, A2) {
      direction : input;
      capacitance : 0.002;
      rise_capacitance : 0.0021;
      fall_capacitance : 0.0019;
      internal_power () {
        related_pg_pin : VDD;
        rise_power (pwr_2x1) {
          index_1 ("0.01, 0.05");
          values ("0.11, 0.22");
        }
        fall_power (pwr_2x1) {
          index_1 ("0.01, 0.05");
          values ("0.10, 0.20");
        }
      }
    }
    pin (Z) {
      direction : output;
      function : "A1 * A2";
      max_capacitance : 0.08;
      timing () {
        related_pin : "A1";
        timing_sense : positive_unate;
        timing_type : combinational;
        cell_rise (delay_2x2) {
          index_1 ("0.01, 0.05");
          index_2 ("0.001, 0.01");
          values ("0.02, 0.04", "0.03, 0.06");
        }
        cell_fall (delay_2x2) {
          index_1 ("0.01, 0.05");
          index_2 ("0.001, 0.01");
          values ("0.015, 0.035", "0.025, 0.055");
        }
      }
    }
    bus (D) {
      bus_type : bus2;
      direction : input;
    }
    bundle (Q_GRP) {
      members (Q0, Q1);
      direction : output;
      pin (Q0) {
        capacitance : 0.005;
      }
    }
  }
}
"""


def _wrap_full_file_facts(payload: dict, path: Path) -> dict:
    return {
        'schema_version': 'file_facts.path.v1',
        'source': {
            'vendor': 'V',
            'library': 'L',
            'version': 'v1',
            'relative_path': path.name,
            'absolute_path': str(path.resolve()),
            'historical_content': 'UNVERIFIED',
        },
        'selection': {'kind': 'EFFECTIVE', 'value': 'rev_0001'},
        'parsed_at': '2026-12-12T10:00:00Z',
        **payload,
    }


@unittest.skipUnless(resolve_liberty_rs_binary() is not None, 'liberty-facts binary not built')
class TestLibertyRsFacts(unittest.TestCase):
    def test_p0_p1_extraction_schema_and_sha256(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'demo_tt.lib'
            p.write_text(_RICH_LIB, encoding='utf-8')
            expected_sha = hashlib.sha256(p.read_bytes()).hexdigest()

            digest_out = {}
            payload = parse_liberty_rs(p, allow_pg=True, digest_out=digest_out)
            self.assertEqual(digest_out['sha256'], expected_sha)

            # Validate full FileFacts against schemas/file_facts_path.schema.json
            full_doc = _wrap_full_file_facts(payload, p)
            validate(full_doc, 'file_facts_path')

            self.assertEqual(payload['parser']['name'], 'liberty_db_rs')
            self.assertEqual(payload['units']['time'], '1ns')
            self.assertEqual(payload['units']['voltage'], '1V')
            self.assertEqual(payload['units']['current'], '1mA')
            self.assertEqual(payload['units']['leakage_power'], '1nW')
            self.assertIn('pf', payload['units']['capacitive_load'].lower())

            # Covered sections reflect P0/P1 extraction
            for sec in (
                'CELL_NAME', 'PIN_NAME', 'PIN_DIRECTION', 'PG_PIN', 'OPERATING_CONDITIONS',
                'UNITS', 'CELL_AREA', 'CELL_FOOTPRINT', 'PIN_FUNCTION', 'PIN_CAPACITANCE',
                'BUS', 'TIMING_ARC', 'TIMING_LUT', 'LEAKAGE_POWER', 'INTERNAL_POWER',
            ):
                self.assertIn(sec, payload['covered_sections'])

            meta = payload['objects']['library_meta']
            self.assertEqual(meta['name'], 'demo_tt_0p8v_25c')
            self.assertEqual(meta['voltage_map']['VDD'], 0.8)

            cell = payload['objects']['cells'][0]
            self.assertEqual(cell['name'], 'AND2_X1')
            self.assertAlmostEqual(cell['area'], 1.25)
            self.assertEqual(cell['cell_footprint'], 'and2')
            self.assertAlmostEqual(cell['cell_leakage_power'], 2.5)
            self.assertEqual(len(cell['leakage_power']), 1)
            self.assertAlmostEqual(cell['leakage_power'][0]['value'], 3.1)
            self.assertEqual(cell['leakage_power'][0]['when'], 'A1*A2')

            # PG pins include resolved voltage from voltage_map
            pg_by_name = {pg['name']: pg for pg in cell['pg_pins']}
            self.assertEqual(pg_by_name['VDD']['pg_type'], 'primary_power')
            self.assertAlmostEqual(pg_by_name['VDD']['voltage'], 0.8)
            self.assertEqual(pg_by_name['VSS']['pg_type'], 'primary_ground')
            self.assertAlmostEqual(pg_by_name['VSS']['voltage'], 0.0)

            # Buses metadata + flattened bus/bundle/multi-pin members
            self.assertEqual(len(cell['buses']), 1)
            self.assertEqual(cell['buses'][0]['bit_width'], 2)
            self.assertEqual(cell['buses'][0]['member_pins'], ['D[1]', 'D[0]'])

            pins = {pin['name']: pin for pin in cell['pins']}
            self.assertEqual(set(pins), {'A1', 'A2', 'Z', 'D[1]', 'D[0]', 'Q0', 'Q1'})
            self.assertEqual(pins['Z']['direction'], 'output')
            self.assertEqual(pins['Z']['function'], 'A1*A2')
            self.assertAlmostEqual(pins['Z']['max_capacitance'], 0.08)
            self.assertAlmostEqual(pins['A1']['rise_capacitance'], 0.0021)
            self.assertAlmostEqual(pins['A1']['fall_capacitance'], 0.0019)
            self.assertEqual(pins['Z']['timing_arcs'][0]['related_pin'], ['A1'])
            self.assertEqual(pins['Z']['timing_arcs'][0]['luts']['cell_rise']['template'], 'delay_2x2')
            self.assertEqual(pins['Z']['timing_arcs'][0]['luts']['cell_rise']['values_len'], 4)
            self.assertNotIn('values', pins['Z']['timing_arcs'][0]['luts']['cell_rise'])
            self.assertEqual(pins['A1']['internal_power'][0]['rise_power']['template'], 'pwr_2x1')

            # Opt-in --include-lut-values returns full LUT arrays
            payload_full = parse_liberty_rs(p, allow_pg=True, include_lut_values=True)
            z_pin_full = next(x for x in payload_full['objects']['cells'][0]['pins'] if x['name'] == 'Z')
            self.assertEqual(z_pin_full['timing_arcs'][0]['luts']['cell_rise']['values'], [0.02, 0.04, 0.03, 0.06])

    def test_gzip_and_magic_header_without_gz_suffix(self):
        with tempfile.TemporaryDirectory() as td:
            gz_path = Path(td) / 'demo_tt.lib.gz'
            raw_gz = gzip.compress(_RICH_LIB.encode('utf-8'))
            gz_path.write_bytes(raw_gz)
            dat_path = Path(td) / 'demo_tt_magic.dat'
            dat_path.write_bytes(raw_gz)

            for cand in (gz_path, dat_path):
                dig = {}
                payload = parse_liberty_rs(cand, allow_pg=True, digest_out=dig)
                self.assertEqual(dig['sha256'], hashlib.sha256(raw_gz).hexdigest())
                self.assertEqual(payload['objects']['cells'][0]['name'], 'AND2_X1')

    def test_pre_ingestion_guards_utf8_trailing_and_multi_library(self):
        with tempfile.TemporaryDirectory() as td:
            # 1. Invalid UTF-8 byte in comment must be rejected (no silent lossy conversion)
            bad_utf8 = Path(td) / 'bad_utf8.lib'
            bad_utf8.write_bytes(b'/* 25\xb0C */\n' + _RICH_LIB.encode('utf-8'))
            with self.assertRaisesRegex(ValueError, r'\[UTF8_INVALID\]'):
                parse_liberty_rs(bad_utf8, allow_pg=True)

            # 2. Trailing garbage after closing brace must be rejected
            trailing = Path(td) / 'trailing.lib'
            trailing.write_text(_RICH_LIB + '\nGARBAGE_TOKEN {{{', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, r'\[TRAILING_GARBAGE\]'):
                parse_liberty_rs(trailing, allow_pg=True)

            # 3. Trailing comments/whitespace only must still be accepted
            trailing_comment = Path(td) / 'trailing_comment.lib'
            trailing_comment.write_text(_RICH_LIB + '\n/* trailing ok */\n// end\n', encoding='utf-8')
            ok_payload = parse_liberty_rs(trailing_comment, allow_pg=True)
            self.assertEqual(ok_payload['parse_status'], 'COMPLETE')

            # 4. Multiple library(...) blocks rejected by default, allowed with opt-in flag
            two_libs = Path(td) / 'two_libs.lib'
            two_libs.write_text(
                'library(L1) { cell(C1) { pin(A) { direction : input; } } }\n'
                'library(L2) { cell(C2) { pin(B) { direction : output; } } }\n',
                encoding='utf-8',
            )
            with self.assertRaisesRegex(ValueError, r'\[MULTI_LIBRARY\]'):
                parse_liberty_rs(two_libs, allow_pg=True)
            multi_ok = parse_liberty_rs(two_libs, allow_pg=True, allow_multi_library=True)
            self.assertEqual({c['name'] for c in multi_ok['objects']['cells']}, {'C1', 'C2'})

            # 5. Truncated library rejected
            trunc = Path(td) / 'trunc.lib'
            trunc.write_text('library(T1) { cell(C1) { pin(A) { direction : input; }', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, r'\[SYNTAX_TRUNCATED\]'):
                parse_liberty_rs(trunc, allow_pg=True)

    def test_shadow_compare_and_backend_switch_signature_isolation(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'demo_tt.lib'
            p.write_text(_RICH_LIB, encoding='utf-8')

            diff = shadow_compare_liberty(p, allow_pg=True)
            self.assertTrue(diff['python_ok'], diff)
            self.assertTrue(diff['rust_ok'], diff)
            self.assertTrue(diff['sha256_match'], diff)
            self.assertTrue(diff['interface_match'], diff)

            # Dynamic parser signature changes cleanly between python and rust backends
            with mock.patch.dict(os.environ, {'AI_LIB_QOR_LIBERTY_BACKEND': 'python'}):
                sig_py = parser_signature('LIBERTY', allow_pg=True)
                info_py = current_parser_info('LIBERTY', allow_pg=True)
                res_py = parse_liberty(p, allow_pg=True)
            with mock.patch.dict(os.environ, {'AI_LIB_QOR_LIBERTY_BACKEND': 'rust'}):
                sig_rs = parser_signature('LIBERTY', allow_pg=True)
                info_rs = current_parser_info('LIBERTY', allow_pg=True)
                res_rs = parse_liberty(p, allow_pg=True)

            self.assertNotEqual(sig_py, sig_rs)
            self.assertEqual(info_py['name'], 'src_qor_liberty_interface')
            self.assertEqual(info_rs['name'], 'liberty_db_rs')
            self.assertEqual(res_py['parser']['name'], 'src_qor_liberty_interface')
            self.assertEqual(res_rs['parser']['name'], 'liberty_db_rs')
            self.assertEqual(
                {c['name'] for c in parse_liberty_python(p, allow_pg=True)['objects']['cells']},
                {c['name'] for c in res_rs['objects']['cells']},
            )


if __name__ == '__main__':
    unittest.main()
