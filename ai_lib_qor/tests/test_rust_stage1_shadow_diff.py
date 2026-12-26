"""Golden Python <-> Rust Stage-1 shadow-diff parity tests.

Verifies 100% compatibility between Python `ai_lib_qor` (Layers 0-2) and the Rust
`ai-lib-qor-rs` binary across:
1. Canonical JSON serialization & SHA-256 digests (compact-utf8, compact-ascii, spaced-utf8).
2. All 5 FileFacts parsers (LEF, LIBERTY, VERILOG, CDL, SPICE) including gzip & strict guards.
3. L1 RAW & Formal NL `inventory_sources` outputs, pointers, state digests, and dedup heartbeats.
4. Bidirectional coexistence on the same `work/` directory (Python -> Rust and Rust -> Python).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from ai_lib_qor.facts.parsers import parse_file_payload
from ai_lib_qor.facts.registry import current_parser_info, parser_signature
from ai_lib_qor.sources.minimal_delivery import order_deliveries
from ai_lib_qor.sources.root_inventory import inventory_sources
from ai_lib_qor.versions.store import read_json, validate


REPO_ROOT = Path(__file__).resolve().parents[1]
RUST_BIN = REPO_ROOT / 'rust' / 'target' / 'debug' / 'ai-lib-qor-rs'


def _run_rs(*args: str, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env['AI_LIB_QOR_SCHEMAS_DIR'] = str(REPO_ROOT / 'schemas')
    return subprocess.run(
        [str(RUST_BIN), *args],
        input=stdin_text,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


_RICH_LIB = """\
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
  cell (AND2_X1) {
    area : 1.25;
    cell_footprint : "and2";
    cell_leakage_power : 2.5;
    pg_pin (VDD) { pg_type : primary_power; voltage_name : VDD; }
    pg_pin (VSS) { pg_type : primary_ground; voltage_name : VSS; }
    pin (A1, A2) { direction : input; capacitance : 0.002; }
    pin (Z) {
      direction : output;
      function : "A1 * A2";
      timing () {
        related_pin : "A1";
        timing_sense : positive_unate;
        timing_type : combinational;
        cell_rise (delay_2x2) {
          index_1 ("0.01, 0.05");
          index_2 ("0.001, 0.01");
          values ("0.02, 0.04", "0.03, 0.06");
        }
      }
    }
    bus (D) { bus_type : bus2; direction : input; }
    bundle (Q_GRP) { members (Q0, Q1); direction : output; }
  }
}
"""

_RICH_LEF = """\
VERSION 5.8 ;
BUSBITCHARS "[]" ;
DIVIDERCHAR "/" ;
PROPERTYDEFINITIONS
  MACRO LEF58_NOTE STRING "multi-line
quoted property with ; semicolon" ;
END PROPERTYDEFINITIONS
MACRO AND2_X1
  CLASS CORE ;
  ORIGIN 0 0 ;
  SIZE 1.4 BY 2.8 ;
  SYMMETRY X Y ;
  PIN A1
    DIRECTION INPUT ;
    USE SIGNAL ;
    PORT
      LAYER M1 ;
      RECT 0.1 0.1 0.2 0.2 ;
    END
  END A1
  PIN Z
    DIRECTION OUTPUT TRISTATE ;
    USE SIGNAL ;
  END Z
  PIN VDD
    DIRECTION INOUT ;
    USE POWER ;
  END VDD
  OBS
    LAYER M1 ;
    RECT 0.0 0.0 1.4 2.8 ;
  END
END AND2_X1
"""

_RICH_CDL = """\
* Header comment
.INCLUDE "std_base.cdl"
.SUBCKT AND2_X1 A1 A2 Z
+ VDD VSS
M1 N1 A1 VDD VDD PMOS W=0.2u L=0.02u
XBUF N1 Z VDD VSS INV_X1
.ENDS AND2_X1
"""

_RICH_VERILOG = """\
/* Block comment */
module AND2_X1 (
  input [3:0] a,
  input b,
  output z
);
  // line comment
endmodule
module LEGACY_MOD (clk, d, q);
  input clk;
  input [7:0] d;
  output [7:0] q;
endmodule
"""


@unittest.skipUnless(RUST_BIN.is_file(), f'Rust Stage-1 binary not built: {RUST_BIN}')
class TestRustStage1ShadowDiff(unittest.TestCase):
    def test_canonical_json_and_sha256_byte_identical(self):
        payload = {
            'z_key': '中文内容 + 特殊字符 "quoted" \\slash\n\t\x07',
            'a_nums': [0, 1, -42, 0.0, -0.0, 1.0, 0.0001, 0.00001, 1e-10, 1e15, 1e16, 3.141592653589793, 0.8, 25.0],
            'nested': {'k2': [True, False, None, {}], 'k1': []},
            'emoji': '🚀',
        }
        raw_in = json.dumps(payload, ensure_ascii=False)
        cases = [
            ('compact-utf8', dict(ensure_ascii=False, sort_keys=True, separators=(',', ':'))),
            ('compact-ascii', dict(ensure_ascii=True, sort_keys=True, separators=(',', ':'))),
            ('spaced-utf8', dict(ensure_ascii=False, sort_keys=True)),
        ]
        for mode, py_kwargs in cases:
            expected_str = json.dumps(payload, **py_kwargs)
            expected_sha = hashlib.sha256(expected_str.encode('utf-8')).hexdigest()
            proc = _run_rs('canonical-digest', '--mode', mode, '-', stdin_text=raw_in)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            got = json.loads(proc.stdout)
            self.assertEqual(got['canonical'], expected_str, msg=f'mode={mode}')
            self.assertEqual(got['sha256'], expected_sha, msg=f'mode={mode}')

    def test_parser_info_and_signatures_match_python(self):
        for allow_pg in (False, True):
            args = ['parser-info'] + (['--allow-pg'] if allow_pg else [])
            proc = _run_rs(*args)
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            rs_infos = {row['view']: row for row in json.loads(proc.stdout)}
            for view in ('LEF', 'LIBERTY', 'VERILOG', 'CDL', 'SPICE'):
                py_info = current_parser_info(view, allow_pg=allow_pg)
                self.assertEqual(rs_infos[view], py_info, msg=f'view={view} allow_pg={allow_pg}')

    def test_all_five_parsers_exact_parity_including_gzip(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lib_p = root / 'demo.lib'
            lib_gz = root / 'demo.lib.gz'
            lef_p = root / 'demo.lef'
            cdl_p = root / 'demo.cdl'
            sp_p = root / 'demo.sp'
            v_p = root / 'demo.v'

            lib_p.write_text(_RICH_LIB, encoding='utf-8')
            with gzip.open(lib_gz, 'wb') as gz:
                gz.write(_RICH_LIB.encode('utf-8'))
            lef_p.write_text(_RICH_LEF, encoding='utf-8')
            cdl_p.write_text(_RICH_CDL, encoding='utf-8')
            sp_p.write_text(_RICH_CDL, encoding='utf-8')
            v_p.write_text(_RICH_VERILOG, encoding='utf-8')

            cases = [
                ('LIBERTY', lib_p, True),
                ('LIBERTY', lib_gz, True),
                ('LIBERTY', lib_p, False),
                ('LEF', lef_p, True),
                ('VERILOG', v_p, False),
                ('CDL', cdl_p, False),
                ('SPICE', sp_p, False),
            ]
            for view, path, allow_pg in cases:
                py_digest: dict = {}
                py_facts = parse_file_payload(path, view, allow_pg=allow_pg, digest_out=py_digest)
                if not py_digest.get('sha256'):
                    py_digest['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()

                args = ['parse-fact', '--view', view] + (['--allow-pg'] if allow_pg else []) + [str(path)]
                proc = _run_rs(*args)
                self.assertEqual(proc.returncode, 0, msg=f'{view} {path.name}: {proc.stderr}')
                rs_out = json.loads(proc.stdout)

                self.assertEqual(rs_out['raw_sha256'], py_digest['sha256'])
                self.assertEqual(rs_out['parser_signature'], parser_signature(view, allow_pg=allow_pg))
                self.assertEqual(rs_out['facts'], py_facts, msg=f'Mismatch for {view} allow_pg={allow_pg}')

            # Verify negative guard: LEF POWER pin rejected when allow_pg=False
            proc_ng = _run_rs('parse-fact', '--view', 'LEF', str(lef_p))
            self.assertNotEqual(proc_ng.returncode, 0)

    def test_l1_inventory_raw_formal_parity_and_coexistence(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = root / 'raw'
            nl = root / 'NL1_0'
            work_py = root / 'work_py'
            work_rs = root / 'work_rs'

            # Build realistic RAW deliveries with 2 versions, gzipped lib, oasis, and Latest mirror symlink
            v1 = raw / 'tsmc' / 'stdcell' / '20260101_v1'
            v2 = raw / 'tsmc' / 'stdcell' / '20260110_v2'
            for d in (v1 / 'lef', v1 / 'lib', v2 / 'lef', v2 / 'lib', v2 / 'oas'):
                d.mkdir(parents=True, exist_ok=True)
            (v1 / 'lef' / 'a.lef').write_text(_RICH_LEF, encoding='utf-8')
            (v1 / 'lib' / 'a.lib').write_text(_RICH_LIB, encoding='utf-8')
            (v2 / 'lef' / 'a.lef').write_text(_RICH_LEF, encoding='utf-8')
            (v2 / 'lib' / 'a.lib.gz').write_bytes(gzip.compress(_RICH_LIB.encode('utf-8')))
            (v2 / 'oas' / 'a.oas').write_bytes(b'OASIS_DUMMY')
            # Intra-version Latest mirror symlink -> must be skipped by both Python and Rust
            os.symlink(v2 / 'lef', v2 / 'Latest')

            # Build Formal NL symlink tree
            (nl / 'IP' / 'stdcell').mkdir(parents=True, exist_ok=True)
            os.symlink(v2 / 'lef' / 'a.lef', nl / 'IP' / 'stdcell' / 'a.lef')
            os.symlink(v2 / 'lib' / 'a.lib.gz', nl / 'IP' / 'stdcell' / 'a.lib.gz')
            (nl / 'IP' / 'stdcell' / 'README.txt').write_text('independent nl doc', encoding='utf-8')

            # 1. Run Python into work_py
            py_res = inventory_sources(raw, nl, work_py, update_raw=True, update_formal=True)
            self.assertEqual(py_res['delivery_created'], 2)
            self.assertEqual(py_res['formal_created'], 1)

            # 2. Run Rust into work_rs
            proc = _run_rs(
                'inventory-sources',
                '--raw-root', str(raw),
                '--nl-root', str(nl),
                '--work', str(work_rs),
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            rs_res = json.loads(proc.stdout)
            self.assertEqual(rs_res['delivery_created'], 2)
            self.assertEqual(rs_res['formal_created'], 1)
            self.assertEqual(rs_res['formal_observation_status'], py_res['formal_observation_status'])
            self.assertEqual(rs_res['formal_independent_count'], py_res['formal_independent_count'])

            # Compare delivery files byte/field identically
            py_lib = work_py / 'libraries' / 'tsmc' / 'stdcell'
            rs_lib = work_rs / 'libraries' / 'tsmc' / 'stdcell'
            py_dels = sorted((py_lib / 'delivery').glob('delivery_*.json'))
            rs_dels = sorted((rs_lib / 'delivery').glob('delivery_*.json'))
            self.assertEqual([p.name for p in rs_dels], [p.name for p in py_dels])
            for pp, rp in zip(py_dels, rs_dels):
                py_doc = read_json(pp, 'delivery_minimal')
                rs_doc = read_json(rp, 'delivery_minimal')
                self.assertEqual(rs_doc, py_doc)
                # Validate via Rust CLI too
                vp = _run_rs('validate-schema', '--schema', 'delivery_minimal', str(rp))
                self.assertEqual(vp.returncode, 0, msg=vp.stderr)

            # Compare latest_delivery.json pointer
            self.assertEqual(
                os.readlink(rs_lib / 'latest_delivery.json'),
                os.readlink(py_lib / 'latest_delivery.json'),
            )

            # Compare formal snapshot content (ignoring observed_at)
            py_f = read_json(py_lib / 'latest_formal_NL1.0.json', 'formal_path')
            rs_f = read_json(rs_lib / 'latest_formal_NL1.0.json', 'formal_path')
            validate(rs_f, 'formal_path')
            py_f.pop('observed_at')
            rs_f.pop('observed_at')
            self.assertEqual(rs_f, py_f)

            # Compare state digests (CRITICAL for cross-coexistence!)
            py_vext = json.loads((work_py / '.view_extensions_state.json').read_text(encoding='utf-8'))
            rs_vext = json.loads((work_rs / '.view_extensions_state.json').read_text(encoding='utf-8'))
            self.assertEqual(rs_vext['digest'], py_vext['digest'])

            py_fobs = json.loads((work_py / '.formal_observation_state.json').read_text(encoding='utf-8'))
            rs_fobs = json.loads((work_rs / '.formal_observation_state.json').read_text(encoding='utf-8'))
            self.assertEqual(rs_fobs, py_fobs)

            # 3. Bidirectional coexistence:
            # 3a. Run Rust on Python's work_py -> must reuse deliveries, formal, AND dedup formal_observations.tsv!
            proc_co1 = _run_rs(
                'inventory-sources',
                '--raw-root', str(raw),
                '--nl-root', str(nl),
                '--work', str(work_py),
                '--no-verify-raw',
            )
            self.assertEqual(proc_co1.returncode, 0, msg=proc_co1.stderr)
            co1 = json.loads(proc_co1.stdout)
            self.assertEqual(co1['delivery_created'], 0)
            self.assertEqual(co1['delivery_unchanged'], 2)
            self.assertEqual(co1['formal_created'], 0)
            self.assertEqual(co1['formal_unchanged'], 1)
            self.assertTrue(co1['formal_observation_deduplicated'])
            self.assertEqual(co1['raw_versions_skipped'], 2)

            # 3b. Run Python on Rust's work_rs -> must reuse Rust's deliveries, formal, AND dedup!
            co2 = inventory_sources(raw, nl, work_rs, update_raw=True, update_formal=True, verify_raw=False)
            self.assertEqual(co2['delivery_created'], 0)
            self.assertEqual(co2['delivery_unchanged'], 2)
            self.assertEqual(co2['formal_created'], 0)
            self.assertEqual(co2['formal_unchanged'], 1)
            self.assertTrue(co2['formal_observation_deduplicated'])
            self.assertEqual(co2['raw_versions_skipped'], 2)

            # 4. Order deliveries CLI parity
            proc_ord = _run_rs('order-deliveries', '--work', str(work_rs), '--vendor', 'tsmc', '--library', 'stdcell')
            self.assertEqual(proc_ord.returncode, 0, msg=proc_ord.stderr)
            ord_out = json.loads(proc_ord.stdout)
            self.assertEqual(ord_out['ordered_versions'], ['20260101_v1', '20260110_v2'])
            py_ordered = order_deliveries([read_json(p, 'delivery_minimal') for p in py_dels], {})
            self.assertEqual(ord_out['ordered_versions'], [d['version'] for d in py_ordered])


if __name__ == '__main__':
    unittest.main()
