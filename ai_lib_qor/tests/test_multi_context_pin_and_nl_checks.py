"""Tests for multi-BEOL context disambiguation (LEF/LIB + LIB/DB), multi-LEF policies, Formal NL checks, and findings UI."""
import json
import os
from pathlib import Path
import tempfile
import unittest

from ai_lib_qor.application.formal_checks import run_formal_check
from ai_lib_qor.application.minimal_checks import run_revision
from ai_lib_qor.application.path_config import save_path_config, update_library_config
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.reporting.html_report import render_check_html_report, render_formal_check_html_report
from ai_lib_qor.reporting.qor_views import build_check_view, build_formal_check_view
from ai_lib_qor.workbench.path_app import create_path_app

_LEF_OK = 'MACRO dwc_serdes_top\n SIZE 10 BY 20 ;\n PIN RX_P\n  DIRECTION INPUT ;\n END RX_P\n PIN TX_P\n  DIRECTION OUTPUT ;\n END TX_P\nEND dwc_serdes_top\n'
_LEF_DIFF_PIN = 'MACRO dwc_serdes_top\n SIZE 10 BY 20 ;\n PIN RX_P\n  DIRECTION OUTPUT ;\n END RX_P\n PIN TX_P\n  DIRECTION OUTPUT ;\n END TX_P\nEND dwc_serdes_top\n'
_LIB_OK = 'library(serdes) {\n cell(dwc_serdes_top) {\n  pin(RX_P) { direction : input; }\n  pin(TX_P) { direction : output; }\n }\n}\n'
_LIB_BAD_DIR = 'library(serdes) {\n cell(dwc_serdes_top) {\n  pin(RX_P) { direction : output; }\n  pin(TX_P) { direction : output; }\n }\n}\n'


def _write(path: Path, content: str | bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding='utf-8')
    return path


class MultiContextPinAndFormalChecksTests(unittest.TestCase):
    def _make_phy_workspace(self, tmp: Path, files: dict[str, str | bytes], *, lib_cfg: dict | None = None):
        raw = tmp / 'RAW'
        nl = tmp / 'lib_NL2.5_3'
        work = tmp / 'work'
        v1 = raw / 'SYNOPSYS' / 'dwc_128g_phy' / 'v1.0_20261101'
        for rel, body in files.items():
            fp = _write(v1 / rel, body)
            link = nl / 'dwc_128g_phy' / rel
            link.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(fp, link)
        save_path_config(work, {
            'raw_roots': [str(raw)],
            'nl_root': str(nl),
            'nl_version': 'NL2.5.3',
            'libraries': {'SYNOPSYS': {'dwc_128g_phy': lib_cfg or {'ip_type': 'SERDES'}}},
        })
        refresh_all(work)
        return raw, nl, work

    def test_multi_beol_metal_stacks_disambiguate_cleanly_in_effective_and_formal_checks(self):
        with tempfile.TemporaryDirectory() as td:
            _, _, work = self._make_phy_workspace(Path(td), {
                # Metal stack 16M (all OK)
                '1.00a_pre3/cm/lef/16M_3Mx_2Fx_7Dx_2Hx_2Iz_LB/dwc_serdes_top.lef': _LEF_OK,
                '1.00a_pre3/cm/timing/16M_3Mx_2Fx_7Dx_2Hx_2Iz_LB/lib_pg/dwc_serdes_top_ff.lib': _LIB_OK,
                '1.00a_pre3/cm/timing/16M_3Mx_2Fx_7Dx_2Hx_2Iz_LB/lib_pg/dwc_serdes_top_ss.lib': _LIB_OK,
                '1.00a_pre3/cm/timing/16M_3Mx_2Fx_7Dx_2Hx_2Iz_LB/db_pg/dwc_serdes_top_ff.db': b'\x00DB16FF',
                '1.00a_pre3/cm/timing/16M_3Mx_2Fx_7Dx_2Hx_2Iz_LB/db_pg/dwc_serdes_top_ss.db': b'\x00DB16SS',
                # Metal stack 15M (ss corner has real RX_P direction bug!)
                '1.00a_pre3/cm/lef/15M_2Mx_2Fx_7Dx_2Hx_2Iz_LB/dwc_serdes_top.lef': _LEF_OK,
                '1.00a_pre3/cm/timing/15M_2Mx_2Fx_7Dx_2Hx_2Iz_LB/lib_pg/dwc_serdes_top_ff.lib': _LIB_OK,
                '1.00a_pre3/cm/timing/15M_2Mx_2Fx_7Dx_2Hx_2Iz_LB/lib_pg/dwc_serdes_top_ss.lib': _LIB_BAD_DIR,
                '1.00a_pre3/cm/timing/15M_2Mx_2Fx_7Dx_2Hx_2Iz_LB/db_pg/dwc_serdes_top_ff.db': b'\x00DB15FF',
                '1.00a_pre3/cm/timing/15M_2Mx_2Fx_7Dx_2Hx_2Iz_LB/db_pg/dwc_serdes_top_ss.db': b'\x00DB15SS',
            })

            # 1) Effective check
            eff_res = run_revision(work, 'SYNOPSYS', 'dwc_128g_phy', 'rev_0001', render=False)
            eff_doc = json.loads(Path(eff_res['check']).read_text(encoding='utf-8'))
            pin_checks = [c for c in eff_doc['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            # Exactly 4 exact-stack pairs (2 for 16M, 2 for 15M) — ZERO cross-stack Cartesian INCONCLUSIVE!
            self.assertEqual(len(pin_checks), 4)
            self.assertEqual(sum(1 for c in pin_checks if c['result'] == 'INCONCLUSIVE'), 0)
            self.assertEqual(sum(1 for c in pin_checks if c['result'] == 'PASS'), 3)
            fails = [c for c in pin_checks if c['result'] == 'FAIL']
            self.assertEqual(len(fails), 1)
            self.assertIn('15M_2Mx_2Fx_7Dx_2Hx_2Iz_LB', fails[0]['scope_file_keys'][1])
            self.assertEqual(fails[0]['findings'][0]['diff_type'], 'DIRECTION_MISMATCH')
            self.assertEqual(fails[0]['findings'][0]['object_name'], 'dwc_serdes_top.RX_P')

            # LIB_DB_PAIRING auto-promotes to context_basename across 16M vs 15M -> PASS!
            db_checks = [c for c in eff_doc['checks'] if c['check_id'] == 'LIB_DB_PAIRING']
            self.assertEqual(len(db_checks), 1)
            self.assertEqual(db_checks[0]['result'], 'PASS')
            self.assertIn('已配对 4 组', db_checks[0]['detail'])
            self.assertIn('金属层栈自动消歧', db_checks[0]['detail'])

            # 2) Formal NL check inherits the exact same multi-BEOL precision!
            f_res = run_formal_check(work, 'SYNOPSYS', 'dwc_128g_phy', nl_version='NL2.5.3', render=False)
            f_doc = json.loads(Path(f_res['check']).read_text(encoding='utf-8'))
            f_pins = [c for c in f_doc['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            self.assertEqual(len(f_pins), 4)
            self.assertEqual(sum(1 for c in f_pins if c['result'] == 'PASS'), 3)
            self.assertEqual(sum(1 for c in f_pins if c['result'] == 'FAIL'), 1)
            f_db = [c for c in f_doc['checks'] if c['check_id'] == 'LIB_DB_PAIRING']
            self.assertEqual(f_db[0]['result'], 'PASS')

            # 3) Web UI & Offline HTML render structured findings & Formal inline dashboard cleanly
            eff_name = Path(eff_res['check']).name
            fc_name = Path(f_res['check']).name
            app = create_path_app(work)
            client = app.test_client()

            r_cv = client.get(f'/path/check/view?vendor=SYNOPSYS&library=dwc_128g_phy&name={eff_name}')
            self.assertEqual(r_cv.status_code, 200)
            cv_html = r_cv.get_data(as_text=True)
            self.assertIn('check-findings-box', cv_html)
            self.assertIn('Pin 方向不一致', cv_html)
            self.assertIn('dwc_serdes_top.RX_P', cv_html)

            r_fv = client.get(f'/path/formal/check/view?vendor=SYNOPSYS&library=dwc_128g_phy&name={fc_name}')
            self.assertEqual(r_fv.status_code, 200)
            fv_html = r_fv.get_data(as_text=True)
            self.assertIn('fc-files-table', fv_html)
            self.assertIn('与最新合成有效版本对齐参考', fv_html)
            self.assertIn('Pin 方向不一致', fv_html)

            r_lib = client.get('/path/library?vendor=SYNOPSYS&library=dwc_128g_phy')
            self.assertEqual(r_lib.status_code, 200)
            lib_html = r_lib.get_data(as_text=True)
            self.assertIn('历史 Formal (NL) 检查记录', lib_html)
            self.assertIn('Pin 方向不一致', lib_html)

            off_eff = render_check_html_report(build_check_view(work, 'SYNOPSYS', 'dwc_128g_phy', eff_name))
            self.assertIn('DIRECTION_MISMATCH', off_eff)
            off_fc = render_formal_check_html_report(build_formal_check_view(work, 'SYNOPSYS', 'dwc_128g_phy', fc_name))
            self.assertIn('DIRECTION_MISMATCH', off_fc)

    def test_same_context_lef_variants_strict_filter_and_check_all_variants(self):
        with tempfile.TemporaryDirectory() as td:
            _, _, work = self._make_phy_workspace(Path(td), {
                '1.00a_pre3/cm/lef/16M_stack/dwc_serdes_top_v1.lef': _LEF_OK,
                '1.00a_pre3/cm/lef/16M_stack/dwc_serdes_top_alt.lef': _LEF_OK,
                '1.00a_pre3/cm/timing/16M_stack/lib_pg/dwc_serdes_top_ff.lib': _LIB_OK,
                '1.00a_pre3/cm/timing/16M_stack/lib_pg/dwc_serdes_top_ss.lib': _LIB_OK,
            })

            # 1) Default strict: ONE consolidated INCONCLUSIVE per Liberty (2 total, NOT 4!) listing both candidate LEFs
            r1 = run_revision(work, 'SYNOPSYS', 'dwc_128g_phy', 'rev_0001', render=False)
            d1 = json.loads(Path(r1['check']).read_text(encoding='utf-8'))
            pins1 = [c for c in d1['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            self.assertEqual(len(pins1), 2)
            self.assertTrue(all(c['result'] == 'INCONCLUSIVE' for c in pins1))
            self.assertIn('dwc_serdes_top_v1.lef', pins1[0]['detail'])
            self.assertIn('dwc_serdes_top_alt.lef', pins1[0]['detail'])
            self.assertIn('信号 Pin 定义一致', pins1[0]['detail'])
            self.assertEqual(len(pins1[0]['findings']), 2)

            # 2) Layer 2a: lef_exclude_patterns excludes *_alt.lef -> PASS cleanly!
            update_library_config(work, 'SYNOPSYS', 'dwc_128g_phy', {
                'check_plugin_params': {
                    'LEF_LIBERTY_PIN_MATCH': {'lef_exclude_patterns': ['*_alt.lef']},
                },
            })
            r2 = run_revision(work, 'SYNOPSYS', 'dwc_128g_phy', 'rev_0001', render=False)
            d2 = json.loads(Path(r2['check']).read_text(encoding='utf-8'))
            pins2 = [c for c in d2['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            self.assertEqual(len(pins2), 2)
            self.assertTrue(all(c['result'] == 'PASS' for c in pins2))

            # 3) Layer 2b: multi_lef_policy='check_all_variants' passes when variants have consistent signal pins
            update_library_config(work, 'SYNOPSYS', 'dwc_128g_phy', {
                'check_plugin_params': {
                    'LEF_LIBERTY_PIN_MATCH': {'multi_lef_policy': 'check_all_variants'},
                },
            })
            r3 = run_formal_check(work, 'SYNOPSYS', 'dwc_128g_phy', nl_version='NL2.5.3', render=False)
            d3 = json.loads(Path(r3['check']).read_text(encoding='utf-8'))
            pins3 = [c for c in d3['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            self.assertEqual(len(pins3), 2)
            self.assertTrue(all(c['result'] == 'PASS' for c in pins3))
            self.assertIn('check_all_variants', pins3[0]['detail'])

        # 4) Variant pin conflict under check_all_variants MUST FAIL (never fake PASS!)
        with tempfile.TemporaryDirectory() as td:
            _, _, work = self._make_phy_workspace(
                Path(td),
                {
                    '1.00a_pre3/cm/lef/16M_stack/dwc_serdes_top_v1.lef': _LEF_OK,
                    '1.00a_pre3/cm/lef/16M_stack/dwc_serdes_top_bad.lef': _LEF_DIFF_PIN,
                    '1.00a_pre3/cm/timing/16M_stack/lib_pg/dwc_serdes_top_ff.lib': _LIB_OK,
                },
                lib_cfg={
                    'ip_type': 'SERDES',
                    'check_plugin_params': {
                        'LEF_LIBERTY_PIN_MATCH': {'multi_lef_policy': 'check_all_variants'},
                    },
                },
            )
            r4 = run_formal_check(work, 'SYNOPSYS', 'dwc_128g_phy', nl_version='NL2.5.3', render=False)
            self.assertEqual(r4['quality_code'], 'FAIL')
            d4 = json.loads(Path(r4['check']).read_text(encoding='utf-8'))
            pin4 = next(c for c in d4['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH')
            self.assertEqual(pin4['result'], 'FAIL')
            self.assertEqual(pin4['findings'][0]['diff_type'], 'VARIANT_PIN_CONFLICT')

    def test_subdir_variant_antenna_loses_to_exact_context_main_lef(self):
        with tempfile.TemporaryDirectory() as td:
            _, _, work = self._make_phy_workspace(Path(td), {
                '1.00a_pre3/cm/lef/16M_stack/dwc_serdes_top.lef': _LEF_OK,
                '1.00a_pre3/cm/lef/16M_stack/antenna/dwc_serdes_top.lef': _LEF_OK,
                '1.00a_pre3/cm/timing/16M_stack/lib_pg/dwc_serdes_top_ff.lib': _LIB_OK,
            })
            res = run_revision(work, 'SYNOPSYS', 'dwc_128g_phy', 'rev_0001', render=False)
            doc = json.loads(Path(res['check']).read_text(encoding='utf-8'))
            pins = [c for c in doc['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            # Exact context main LEF uniquely wins and PASSes; antenna LEF is honestly reported unmatched
            passed = [c for c in pins if c['result'] == 'PASS']
            self.assertEqual(len(passed), 1)
            self.assertEqual(passed[0]['scope_file_keys'][0], '1.00a_pre3/cm/lef/16M_stack/dwc_serdes_top.lef')


if __name__ == '__main__':
    unittest.main()
