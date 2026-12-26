"""Regression tests for Batch 1 & Batch 2 check-rule upgrades (Python 3.11.10)."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from ai_lib_qor.application.minimal_checks import run_revision
from ai_lib_qor.application.path_config import update_library_config
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.checks.path_plugins import run_path_plugins
from ai_lib_qor.checks.plugins.pvt_inventory import build_pvt_inventory, parse_pvt_from_path


def _w(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


_LEF_V1 = """VERSION 5.8 ;
UNITS
  DATABASE MICRONS 1000 ;
END UNITS
MACRO TOP_BLK
  CLASS BLOCK ;
  SIZE 10.0 BY 20.0 ;
  PIN A
    DIRECTION INPUT ;
    USE SIGNAL ;
  END A
  PIN Y
    DIRECTION OUTPUT ;
    USE SIGNAL ;
  END Y
  PIN VDD
    DIRECTION INOUT ;
    USE POWER ;
  END VDD
  PIN VSS
    DIRECTION INOUT ;
    USE GROUND ;
  END VSS
END TOP_BLK
END LIBRARY
"""

_LEF_V2_SIZE_CHG = _LEF_V1.replace('SIZE 10.0 BY 20.0 ;', 'SIZE 12.5 BY 20.0 ;')

_LIB_PG_V1 = """library (top_ss) {
  nom_process : 1.0;
  nom_voltage : 0.72;
  nom_temperature : 125.0;
  operating_conditions (ssg_0p72v_125c) {
    process : 1.0;
    voltage : 0.72;
    temperature : 125.0;
  }
  cell (TOP_BLK) {
    pg_pin (VDD) { pg_type : primary_power; voltage_name : VDD; }
    pg_pin (VSS) { pg_type : primary_ground; voltage_name : VSS; }
    pin (A) { direction : input; }
    pin (Y) { direction : output; }
  }
}
"""

_LIB_PG_MISSING_VSS = """library (top_ss) {
  operating_conditions (ssg_0p72v_125c) {
    process : 1.0;
    voltage : 0.72;
    temperature : 125.0;
  }
  cell (TOP_BLK) {
    pg_pin (VDD) { pg_type : primary_power; voltage_name : VDD; }
    pin (A) { direction : input; }
    pin (Y) { direction : output; }
  }
}
"""

_LIB_VOLT_DRIFT = """library (top_ss) {
  operating_conditions (ssg_0p72v_125c) {
    process : 1.0;
    voltage : 0.675;
    temperature : 125.0;
  }
  cell (TOP_BLK) {
    pg_pin (VDD) { pg_type : primary_power; voltage_name : VDD; }
    pg_pin (VSS) { pg_type : primary_ground; voltage_name : VSS; }
    pin (A) { direction : input; }
    pin (Y) { direction : output; }
  }
}
"""

_V_V1 = """module TOP_BLK (input A, output Y);
endmodule
"""

_V_V2 = """module TOP_BLK (input A, output Y, output Z);
endmodule
"""

_V_V3_DROP = """module TOP_BLK (input A);
endmodule
"""

_CDL_V1 = """.SUBCKT TOP_BLK A Y VDD VSS
.ENDS
"""

_CDL_V2 = """.SUBCKT TOP_BLK A Y Z VDD VSS
.ENDS
"""


class CheckRulesBatch1And2Tests(unittest.TestCase):
    def test_pvt_voltage_parsing_mv_int_bare_mixed_dual_rail_and_lib_header_fallback(self):
        self.assertEqual(parse_pvt_from_path('lib/sram_ssg_720mv_125c.lib')['voltage'], '0.72V')
        self.assertEqual(parse_pvt_from_path('lib/io_ff_1800mv_m40c.lib')['voltage'], '1.8V')
        self.assertEqual(parse_pvt_from_path('lib/io_ss_1v_125c.lib')['voltage'], '1V')
        self.assertEqual(parse_pvt_from_path('lib/io_ff_3v_m40c.lib')['voltage'], '3V')
        self.assertEqual(parse_pvt_from_path('lib/core_ssg_0p72_125c.lib')['voltage'], '0.72V')
        self.assertEqual(parse_pvt_from_path('lib/core_ss_v1p0_125c.lib')['voltage'], '1V')
        # Guard: release version tag `v1p0` NOT adjacent to temp must NOT become voltage
        self.assertEqual(parse_pvt_from_path('lib/sram_v1p0_ss.lib')['voltage'], '未识别')
        # Mixed dual-rail: Tier 1 + Tier 2 both captured
        self.assertEqual(parse_pvt_from_path('lib/io_ssg_0p72v_v1p8_125c.lib')['voltage'], '0.72V / 1.8V')

        # Fallback from parsed Liberty FileFacts `operating_conditions` when filename omits voltage/temp
        fake_facts = {
            ('LIBERTY', 'lib/sram_ss_wc.lib'): (
                Path('/tmp/f.json'),
                {'objects': {'operating_conditions': [{'name': 'wc', 'voltage': 0.72, 'temperature': 125.0}]}},
            )
        }
        inv = build_pvt_inventory([{'view': 'LIBERTY', 'path': 'lib/sram_ss_wc.lib'}], facts=fake_facts)
        self.assertEqual(inv['rows'][0]['voltage'], '0.72V')
        self.assertEqual(inv['rows'][0]['temperature'], '125C')
        self.assertEqual(inv['rows'][0]['pvt_source'], 'LIBERTY_HEADER')

    def test_pvt_rc_corner_diff_shows_voltages_and_no_model_or_block_collision(self):
        # 1) PASS summary explicitly includes Voltage / Process / Temp
        base_target = {
            ('LIBERTY', 'lib/blkA_ssg_0p72v_125c_ccs.lib'): {'version': 'v1'},
            ('DB', 'db/blkA_ssg_0p72v_125c_ccs.db'): {'version': 'v1'},
            ('LIBERTY', 'lib/blkA_ssg_0p72v_125c_nldm.lib'): {'version': 'v1'},
            ('DB', 'db/blkA_ssg_0p72v_125c_nldm.db'): {'version': 'v1'},
            ('LIBERTY', 'lib/blkB_ssg_0p72v_125c_ccs.lib'): {'version': 'v1'},
            ('DB', 'db/blkB_ssg_0p72v_125c_ccs.db'): {'version': 'v1'},
        }
        res_same = run_path_plugins({
            'baseline_revision': 'rev_0001',
            'baseline_full': dict(base_target),
            'target': dict(base_target),
            'facts': {},
            'plugin_params': {},
        }, plugins=['PVT_RC_CORNER_DIFF'])
        chk_same = res_same['checks'][0]
        self.assertEqual(chk_same['result'], 'PASS')
        self.assertIn('电压：0.72V', chk_same['detail'])
        self.assertIn('Process：SSG', chk_same['detail'])
        self.assertIn('温度：125C', chk_same['detail'])
        self.assertIn('共 3 个 Corner', chk_same['detail'])

        # 2) Dropping NLDM variant OR dropping blkB must NOT be masked by CCS/blkA!
        dropped = {
            k: v for k, v in base_target.items()
            if 'nldm' not in k[1] and 'blkB' not in k[1]
        }
        dropped[('LIBERTY', 'lib/blkA_ffg_0p88v_m40c_ccs.lib')] = {'version': 'v2'}
        res_diff = run_path_plugins({
            'baseline_revision': 'rev_0001',
            'baseline_full': dict(base_target),
            'target': dropped,
            'facts': {},
            'plugin_params': {},
        }, plugins=['PVT_RC_CORNER_DIFF'])
        chk_diff = res_diff['checks'][0]
        self.assertEqual(chk_diff['result'], 'FAIL')
        self.assertIn('缺失 2 个 Corner', chk_diff['detail'])
        self.assertIn('新增电压 0.88V', chk_diff['detail'])
        self.assertIn('电压：0.72V / 0.88V', chk_diff['detail'])

    def test_end_to_end_rules_operating_cond_pg_pin_skew_verilog_cdl_and_breaking_policy(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'

            # Delivery v1
            _w(raw / 'V1' / 'IP1' / '20261001_v1' / 'lef' / 'top.lef', _LEF_V1)
            _w(raw / 'V1' / 'IP1' / '20261001_v1' / 'lib' / 'top_ssg_0p72v_125c.lib', _LIB_PG_V1)
            _w(raw / 'V1' / 'IP1' / '20261001_v1' / 'lib' / 'top_ssg_0p72v_m40c.lib', _LIB_PG_V1)
            _w(raw / 'V1' / 'IP1' / '20261001_v1' / 'db' / 'top_ssg_0p72v_125c.db', 'db')
            _w(raw / 'V1' / 'IP1' / '20261001_v1' / 'db' / 'top_ssg_0p72v_m40c.db', 'db')
            _w(raw / 'V1' / 'IP1' / '20261001_v1' / 'verilog' / 'top.v', _V_V1)
            _w(raw / 'V1' / 'IP1' / '20261001_v1' / 'cdl' / 'top.cdl', _CDL_V1)
            refresh_all(work, raw_root=raw, actor='test')

            # Delivery v2: LEF size changed, Liberty voltage drifted inside .lib (0.72 -> 0.675) on BOTH corners,
            # DB NOT re-delivered (triggers VERSION_SKEW!), Verilog removed port Y, CDL added pin Z
            _w(raw / 'V1' / 'IP1' / '20261101_v2' / 'lef' / 'top.lef', _LEF_V2_SIZE_CHG)
            _w(raw / 'V1' / 'IP1' / '20261101_v2' / 'lib' / 'top_ssg_0p72v_125c.lib', _LIB_VOLT_DRIFT)
            _w(raw / 'V1' / 'IP1' / '20261101_v2' / 'lib' / 'top_ssg_0p72v_m40c.lib', _LIB_VOLT_DRIFT)
            _w(raw / 'V1' / 'IP1' / '20261101_v2' / 'verilog' / 'top.v', _V_V3_DROP)
            _w(raw / 'V1' / 'IP1' / '20261101_v2' / 'cdl' / 'top.cdl', _CDL_V2)
            refresh_all(work, raw_root=raw, actor='test')

            # Default run (non-breaking default policies; enable VERILOG & CDL parsing)
            update_library_config(work, 'V1', 'IP1', {'skip_parse_views': []})
            res = run_revision(work, 'V1', 'IP1', 'rev_0002', baseline='rev_0001', render=False)
            doc = json.loads(Path(res['check']).read_text(encoding='utf-8'))
            by_id = {c['check_id']: c for c in doc['checks']}

            # 1) LIBERTY_INTERFACE_DIFF detects operating_conditions voltage drift & deduplicates across 2 corners
            self.assertIn('LIBERTY_INTERFACE_DIFF', by_id)
            lib_chk = by_id['LIBERTY_INTERFACE_DIFF']
            self.assertEqual(lib_chk['result'], 'PASS')
            self.assertIn('operating_conditions 电压/温度变化', lib_chk['detail'])
            self.assertEqual(len(lib_chk['findings']), 1)
            self.assertEqual(lib_chk['findings'][0]['diff_type'], 'OPERATING_CONDITION_CHANGED')
            self.assertIn('共涉及 2 个 .lib Corner', lib_chk['findings'][0]['detail'])

            # 2) VERILOG_PARTIAL_DIFF & NETLIST_PARTIAL_DIFF emit summary checks + findings!
            self.assertIn('VERILOG_PARTIAL_DIFF', by_id)
            v_chk = by_id['VERILOG_PARTIAL_DIFF']
            self.assertEqual(v_chk['result'], 'PASS')
            self.assertTrue(any(f['diff_type'] == 'PORT_REMOVED' for f in v_chk['findings']))

            self.assertIn('NETLIST_PARTIAL_DIFF', by_id)
            n_chk = by_id['NETLIST_PARTIAL_DIFF']
            self.assertEqual(n_chk['result'], 'PASS')
            self.assertTrue(any(f['diff_type'] == 'SUBCKT_PINS_CHANGED' for f in n_chk['findings']))

            # 3) LIB_DB_PAIRING detects VERSION_SKEW between v2 .lib and v1 .db
            pair_chk = by_id['LIB_DB_PAIRING']
            self.assertEqual(pair_chk['result'], 'PASS')
            self.assertIn('配对交付版本不一致 2 组', pair_chk['detail'])
            self.assertTrue(any(f['diff_type'] == 'VERSION_SKEW' for f in pair_chk['findings']))

            # 4) PVT_RC_CORNER_DIFF includes explicit voltage in PASS summary
            pvt_chk = by_id['PVT_RC_CORNER_DIFF']
            self.assertIn('电压：0.72V', pvt_chk['detail'])

            # 5) Enable Batch 2 strict policies + PG Pin check
            update_library_config(work, 'V1', 'IP1', {
                'check_plugin_params': {
                    'LEF_MACRO_DIFF': {'breaking_change_policy': 'fail'},
                    'LIBERTY_INTERFACE_DIFF': {'breaking_change_policy': 'fail'},
                    'VERILOG_PARTIAL_DIFF': {'breaking_change_policy': 'warn'},
                    'NETLIST_PARTIAL_DIFF': {'breaking_change_policy': 'fail'},
                    'LIB_DB_PAIRING': {'version_skew_policy': 'warn'},
                    'LEF_LIBERTY_PIN_MATCH': {'check_pg_pins': True},
                },
            })
            res_strict = run_revision(work, 'V1', 'IP1', 'rev_0002', baseline='rev_0001', render=False)
            doc_s = json.loads(Path(res_strict['check']).read_text(encoding='utf-8'))
            by_id_s = {c['check_id']: c for c in doc_s['checks']}
            self.assertEqual(by_id_s['LEF_MACRO_DIFF']['result'], 'FAIL')
            self.assertEqual(by_id_s['LIBERTY_INTERFACE_DIFF']['result'], 'FAIL')
            self.assertEqual(by_id_s['VERILOG_PARTIAL_DIFF']['result'], 'INCONCLUSIVE')
            self.assertEqual(by_id_s['NETLIST_PARTIAL_DIFF']['result'], 'FAIL')
            self.assertEqual(by_id_s['LIB_DB_PAIRING']['result'], 'INCONCLUSIVE')
            pin_chks = [c for c in doc_s['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            self.assertTrue(pin_chks)
            self.assertTrue(all(c['result'] == 'PASS' and '已核验 PG Pin' in c['detail'] for c in pin_chks))

            # 6) Delivery v3 with missing PG pin VSS in Liberty -> check_pg_pins=True catches MISSING_PG_PIN as FAIL!
            _w(raw / 'V1' / 'IP1' / '20261201_v3' / 'lib' / 'top_ssg_0p72v_125c.lib', _LIB_PG_MISSING_VSS)
            refresh_all(work, raw_root=raw, actor='test')
            res_pg_fail = run_revision(work, 'V1', 'IP1', 'rev_0003', baseline='rev_0002', render=False)
            doc_pg = json.loads(Path(res_pg_fail['check']).read_text(encoding='utf-8'))
            pg_fails = [
                c for c in doc_pg['checks']
                if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH' and c['result'] == 'FAIL'
            ]
            self.assertTrue(pg_fails)
            self.assertTrue(any(
                f['diff_type'] == 'MISSING_PG_PIN' and f['object_name'] == 'TOP_BLK.VSS'
                for c in pg_fails for f in (c.get('findings') or ())
            ))


if __name__ == '__main__':
    unittest.main()
