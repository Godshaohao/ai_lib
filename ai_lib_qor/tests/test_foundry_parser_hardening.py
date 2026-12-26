"""Unit tests for Phase 1A P0 foundry parser & pairing hardening."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ai_lib_qor.checks.plugins.lef_liberty_pin_match import compare as compare_lef_liberty
from ai_lib_qor.checks.plugins.lib_db_pairing import run_lib_db_pairing
from ai_lib_qor.facts.registry import parse_lef, parse_liberty


class FoundryParserHardeningTests(unittest.TestCase):
    def test_lef_output_tristate_and_bus_brackets_match_liberty(self):
        with tempfile.TemporaryDirectory() as td:
            lef_path = Path(td) / 'io_pad.lef'
            lib_path = Path(td) / 'io_pad_ss.lib'
            lef_path.write_text(
                'VERSION 5.8 ;\n'
                'BUSBITCHARS "<>" ;\n'
                'MACRO IO_PAD\n'
                '  CLASS PAD ;\n'
                '  SIZE 10.0 BY 20.0 ;\n'
                '  PIN PAD_OUT\n'
                '    DIRECTION OUTPUT TRISTATE ;\n'
                '    USE SIGNAL ;\n'
                '  END PAD_OUT\n'
                '  PIN DATA<0>\n'
                '    DIRECTION INPUT ;\n'
                '    USE SIGNAL ;\n'
                '  END DATA<0>\n'
                '  PIN DATA<1>\n'
                '    DIRECTION INPUT ;\n'
                '    USE SIGNAL ;\n'
                '  END DATA<1>\n'
                'END IO_PAD\n'
                'END LIBRARY\n',
                encoding='utf-8',
            )
            lib_path.write_text(
                'library (io_ss) {\n'
                '  type (bus2) { base_type : array; data_type : bit; bit_width : 2; bit_from : 1; bit_to : 0; downto : true; }\n'
                '  cell (IO_PAD) {\n'
                '    pin (PAD_OUT) { direction : output; three_state : "!OE"; }\n'
                '    bus (DATA) {\n'
                '      bus_type : bus2;\n'
                '      pin (DATA[0]) { capacitance : 0.01; }\n'
                '      pin (DATA[1]) { capacitance : 0.01; }\n'
                '      direction : input;\n'
                '    }\n'
                '  }\n'
                '}\n',
                encoding='utf-8',
            )
            lef_fact = parse_lef(lef_path, allow_pg=True)
            lef_fact['facts_id'] = 'f_lef'
            lib_fact = parse_liberty(lib_path, allow_pg=True)
            lib_fact['facts_id'] = 'f_lib'

            # Verify LEF parser preserved OUTPUT TRISTATE
            pad_pin = next(p for p in lef_fact['objects']['macros'][0]['pins'] if p['name'] == 'PAD_OUT')
            self.assertEqual(pad_pin['direction'], 'OUTPUT TRISTATE')

            # Verify Liberty parser backfilled late bus direction onto DATA[0] and DATA[1]
            lib_pins = {p['name']: p['direction'] for p in lib_fact['objects']['cells'][0]['pins']}
            self.assertEqual(lib_pins['DATA[0]'], 'input')
            self.assertEqual(lib_pins['DATA[1]'], 'input')

            # Verify LEF_LIBERTY_PIN_MATCH normalizes OUTPUT TRISTATE -> OUTPUT and <> -> []
            chk = compare_lef_liberty(lef_fact, lib_fact, 'lef/io_pad.lef', 'lib/io_pad_ss.lib')
            self.assertEqual(chk['result'], 'PASS', chk['detail'])
            self.assertIn('归一化总线括号', chk['detail'])

    def test_liberty_bundle_members_and_comma_multi_pin(self):
        with tempfile.TemporaryDirectory() as td:
            lib_path = Path(td) / 'sram_tt.lib'
            lib_path.write_text(
                'library (sram_tt) {\n'
                '  cell (SRAM_1K) {\n'
                '    pin (CLK, CEN, WEN) {\n'
                '      direction : input;\n'
                '      capacitance : 0.02;\n'
                '    }\n'
                '    bundle (Q_GRP) {\n'
                '      members (Q0, Q1, Q2);\n'
                '      direction : output;\n'
                '      pin (Q0) { capacitance : 0.03; }\n'
                '    }\n'
                '  }\n'
                '}\n',
                encoding='utf-8',
            )
            lib_fact = parse_liberty(lib_path, allow_pg=True)
            self.assertEqual(lib_fact['parse_status'], 'COMPLETE')
            pins = {p['name']: p['direction'] for p in lib_fact['objects']['cells'][0]['pins']}
            self.assertEqual(pins, {
                'CLK': 'input',
                'CEN': 'input',
                'WEN': 'input',
                'Q0': 'output',
                'Q1': 'output',
                'Q2': 'output',
            })

    def test_lib_db_pairing_preserves_ccs_nldm_model_qualifiers(self):
        target = {
            ('LIBERTY', 'timing/lib_ccs/top_ss_0p72v_125c.lib.gz'): {'path': 'timing/lib_ccs/top_ss_0p72v_125c.lib.gz'},
            ('DB', 'timing/db_ccs/top_ss_0p72v_125c.db'): {'path': 'timing/db_ccs/top_ss_0p72v_125c.db'},
            ('LIBERTY', 'timing/lib_nldm/top_ss_0p72v_125c.lib.gz'): {'path': 'timing/lib_nldm/top_ss_0p72v_125c.lib.gz'},
            ('DB', 'timing/db_nldm/top_ss_0p72v_125c.db'): {'path': 'timing/db_nldm/top_ss_0p72v_125c.db'},
        }
        out = run_lib_db_pairing({'target': target, 'plugin_params': {}, 'explicit_plugins': False})
        self.assertEqual(len(out['checks']), 1)
        chk = out['checks'][0]
        self.assertEqual(chk['result'], 'PASS', chk['detail'])
        self.assertEqual(chk['findings'], [])
        self.assertIn('已配对 2 组', chk['detail'])


if __name__ == '__main__':
    unittest.main()
