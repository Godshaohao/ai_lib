import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def _lef(macro: str, width: int = 10, height: int = 20, pin_dir: str = 'INPUT') -> str:
    return (
        'VERSION 5.8 ;\n'
        f'MACRO {macro}\n'
        f'  SIZE {width} BY {height} ;\n'
        f'  PIN IN\n    DIRECTION {pin_dir} ;\n    USE SIGNAL ;\n  END IN\n'
        f'END {macro}\n'
        'END LIBRARY\n'
    )


def _lib(cells: list[tuple[str, str]]) -> str:
    body = '\n'.join(
        f'  cell({cname}) {{\n    pin(IN) {{ direction : {cdir.lower()}; }}\n  }}'
        for cname, cdir in cells
    )
    return f'library(t) {{\n{body}\n}}\n'


class LefDiffPvtAndCautiousPairingTests(unittest.TestCase):
    def test_lef_macro_diff_emits_explicit_summary_check_in_json_web_and_excel(self):
        from ai_lib_qor.application.minimal_checks import run_revision
        from ai_lib_qor.application.path_refresh import refresh_all
        from ai_lib_qor.reporting.check_renderer import render_excel_from_check
        from ai_lib_qor.workbench.path_app import create_path_app
        from openpyxl import load_workbook

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()
            _write_text(raw / 'V1/PCIE/20261101_v1/LEF/cm.lef', _lef('cm_top', 10, 20))
            _write_text(raw / 'V1/PCIE/20261101_v1/LIB/cm_tt_0p8v_25c.lib', _lib([('cm_top', 'INPUT')]))
            _write_text(raw / 'V1/PCIE/20261105_v2/LEF/cm.lef', _lef('cm_top', 12, 20))
            _write_text(raw / 'V1/PCIE/20261105_v2/LIB/cm_tt_0p8v_25c.lib', _lib([('cm_top', 'INPUT')]))
            _write_text(work / 'path_sources.json', json.dumps({'raw_root': str(raw), 'update_formal': False}))
            refresh_all(work)

            # 1) With real LEF diff
            res = run_revision(
                work, 'V1', 'PCIE', 'rev_0002', baseline='rev_0001',
                render=True, single_renderer=render_excel_from_check,
            )
            doc = json.loads(Path(res['check']).read_text(encoding='utf-8'))
            diff_chks = [c for c in doc['checks'] if c['check_id'] == 'LEF_MACRO_DIFF']
            self.assertEqual(len(diff_chks), 1)
            self.assertEqual(diff_chks[0]['result'], 'PASS')
            self.assertEqual(diff_chks[0]['severity'], 'INFO')
            self.assertIn('1 份存在变化', diff_chks[0]['detail'])
            self.assertIn('LEF/cm.lef', diff_chks[0]['scope_file_keys'])
            self.assertTrue(any(f['diff_type'] == 'SIZE_CHANGED' and f['old_value'] == '10×20 um' and f['new_value'] == '12×20 um' for f in diff_chks[0].get('findings', [])))

            # Excel 00-决策概览 rule summary table shows LEF_MACRO_DIFF
            wb = load_workbook(res['excel'])
            sh0_vals = [str(v) for row in wb['00-决策概览'].iter_rows(values_only=True) for v in row if v is not None]
            self.assertTrue(any('LEF_MACRO_DIFF' in v for v in sh0_vals))
            wb.close()

            # Web detail page shows LEF_MACRO_DIFF in rule conclusions + structured SIZE_CHANGED badge + LEF↔LIB pair header
            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()
            html = client.get('/path/check/view', query_string={
                'vendor': 'V1', 'library': 'PCIE', 'name': Path(res['check']).name,
            }).get_data(as_text=True)
            self.assertIn('LEF_MACRO_DIFF', html)
            self.assertIn('1 份存在变化', html)
            self.assertIn('尺寸变化', html)
            self.assertIn('cm.lef ↔ cm_tt_0p8v_25c.lib', html)
            self.assertIn('已核验 Macro cm_top 共 1 个信号 Pin', html)

            # Help page includes new PVT / Corner inventory & cautious LEF-Liberty pairing docs
            help_html = client.get('/path/help').get_data(as_text=True)
            self.assertIn('PVT / Corner 统计表', help_html)
            self.assertIn('LEF ↔ Liberty 谨慎配对', help_html)
            self.assertIn('1 LEF ↔ 多 .lib', help_html)

            # 2) Identical LEF diff also records summary PASS
            _write_text(raw / 'V1/PCIE/20261110_v3/LEF/cm.lef', _lef('cm_top', 12, 20))
            _write_text(raw / 'V1/PCIE/20261110_v3/LIB/cm_tt_0p8v_25c.lib', _lib([('cm_top', 'INPUT')]))
            refresh_all(work)
            res3 = run_revision(work, 'V1', 'PCIE', 'rev_0003', baseline='rev_0002', render=False)
            doc3 = json.loads(Path(res3['check']).read_text(encoding='utf-8'))
            diff3 = [c for c in doc3['checks'] if c['check_id'] == 'LEF_MACRO_DIFF']
            self.assertEqual(len(diff3), 1)
            self.assertEqual(diff3[0]['result'], 'PASS')
            self.assertIn('全部内容一致', diff3[0]['detail'])

    def test_pvt_inventory_skips_non_timing_libs_and_filters_multirail_corners_zero_scan(self):
        from ai_lib_qor.application.minimal_checks import run_revision
        from ai_lib_qor.application.path_refresh import refresh_all
        from ai_lib_qor.checks.plugins.pvt_inventory import build_pvt_inventory
        from ai_lib_qor.workbench.path_app import create_path_app

        # Pure unit check on multi-rail, negative-temp, LIB+DB pairing
        inv = build_pvt_inventory([
            ('LIBERTY', 'cm/timing/nldm_pg/16M_3Mx/dwc_cm_ssgnp_0p72v_1p8v_m40c_ccs.lib.gz'),
            ('DB', 'cm/db/16M_3Mx/dwc_cm_ssgnp_0p72v_1p8v_m40c_ccs.db'),
            ('LIBERTY', 'cm/timing/nldm_pg/16M_3Mx/dwc_cm_tt_0p8v_25c_nldm.lib'),
            ('DB', 'txrx/db/16M_3Mx/dwc_txrx_ffgnp_0p88v_125c_lvf.db'),
        ])
        self.assertTrue(inv['has_timing_views'])
        self.assertEqual(inv['summary']['total_corners'], 3)
        self.assertEqual(inv['summary']['paired_corners'], 1)
        self.assertEqual(inv['summary']['lib_only_corners'], 1)
        self.assertEqual(inv['summary']['db_only_corners'], 1)
        by_stem = {r['stem']: r for r in inv['rows']}
        r1 = by_stem['dwc_cm_ssgnp_0p72v_1p8v_m40c_ccs']
        self.assertEqual(r1['process'], 'SSGNP')
        self.assertEqual(r1['voltage'], '0.72V / 1.8V')
        self.assertEqual(r1['temperature'], '-40C')
        self.assertEqual(r1['pair_status'], 'BOTH')
        self.assertIn('CCS', r1['models'])
        self.assertEqual(r1['context'], 'cm / 16M_3Mx')

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()
            # Lib A: NO .lib and NO .db (LEF only)
            _write_text(raw / 'V1/BUMP_ONLY/20261101_v1/LEF/bump.lef', _lef('bump_cell'))
            # Lib B: Has .lib + .db across multiple PVT corners
            _write_text(raw / 'V1/SERDES/20261101_v1/cm/lef/5.8/16M_3Mx/cm.lef', _lef('cm_top'))
            _write_text(raw / 'V1/SERDES/20261101_v1/cm/timing/nldm_pg/16M_3Mx/cm_ssgnp_0p72v_125c.lib', _lib([('cm_top', 'INPUT')]))
            _write_text(raw / 'V1/SERDES/20261101_v1/cm/db/16M_3Mx/cm_ssgnp_0p72v_125c.db', 'dummy')
            _write_text(raw / 'V1/SERDES/20261101_v1/cm/timing/nldm_pg/16M_3Mx/cm_ff_0p88v_m40c.lib', _lib([('cm_top', 'INPUT')]))
            _write_text(work / 'path_sources.json', json.dumps({'raw_root': str(raw), 'update_formal': False}))
            refresh_all(work)

            # Non-timing library produces ZERO LIBERTY_CORNER_COVERAGE / LIB_DB_PAIRING checks
            res_bump = run_revision(work, 'V1', 'BUMP_ONLY', 'rev_0001', render=False)
            doc_bump = json.loads(Path(res_bump['check']).read_text(encoding='utf-8'))
            chk_ids = {c['check_id'] for c in doc_bump['checks']}
            self.assertNotIn('LIBERTY_CORNER_COVERAGE', chk_ids)
            self.assertNotIn('LIB_DB_PAIRING', chk_ids)

            res_sd = run_revision(work, 'V1', 'SERDES', 'rev_0001', render=False)
            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()

            with patch('os.walk', side_effect=AssertionError('查询 PVT 统计不得扫描 RAW')):
                r_api_bump = client.get('/api/v1/pvt-inventory?vendor=V1&library=BUMP_ONLY')
                self.assertEqual(r_api_bump.status_code, 200)
                self.assertFalse(r_api_bump.get_json()['has_timing_views'])

                r_bump_html = client.get('/path/library?vendor=V1&library=BUMP_ONLY').get_data(as_text=True)
                self.assertNotIn('id="pvt-inventory-section"', r_bump_html)

                r_api_sd = client.get('/api/v1/pvt-inventory?vendor=V1&library=SERDES')
                self.assertEqual(r_api_sd.status_code, 200)
                sd_json = r_api_sd.get_json()
                self.assertTrue(sd_json['has_timing_views'])
                self.assertEqual(sd_json['summary']['total_corners'], 2)
                self.assertEqual(sd_json['summary']['paired_corners'], 1)

                r_sd_html = client.get('/path/library?vendor=V1&library=SERDES').get_data(as_text=True)
                self.assertIn('id="pvt-inventory-section"', r_sd_html)
                self.assertIn('PVT / Corner 统计表', r_sd_html)
                self.assertIn('SSGNP', r_sd_html)
                self.assertIn('-40C', r_sd_html)

                r_cv_html = client.get('/path/check/view', query_string={
                    'vendor': 'V1', 'library': 'SERDES', 'name': Path(res_sd['check']).name,
                }).get_data(as_text=True)
                self.assertIn('id="pvt-inventory-section"', r_cv_html)

    def test_cautious_lef_liberty_pairing_1_to_many_complementary_and_cross_dir_guard(self):
        from ai_lib_qor.application.minimal_checks import run_revision
        from ai_lib_qor.application.path_refresh import refresh_all

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()

            # Scenario A: 1 LEF -> many PVT .lib across cm & txrx subdirs with EDA view tokens (5.8, nldm_pg)
            _write_text(raw / 'V1/PCIE_A/20261101_v1/cm/lef/5.8/16M_3Mx/dwc_cm.lef', _lef('dwc_cm'))
            _write_text(raw / 'V1/PCIE_A/20261101_v1/txrx/lef/5.8/16M_3Mx/dwc_txrx.lef', _lef('dwc_txrx'))
            for corner in ('ss_0p72v_125c', 'tt_0p8v_25c', 'ff_0p88v_m40c'):
                _write_text(raw / f'V1/PCIE_A/20261101_v1/cm/timing/nldm_pg/16M_3Mx/dwc_cm_{corner}.lib', _lib([('dwc_cm', 'INPUT')]))
                _write_text(raw / f'V1/PCIE_A/20261101_v1/txrx/timing/nldm_pg/16M_3Mx/dwc_txrx_{corner}.lib', _lib([('dwc_txrx', 'INPUT')]))

            # Scenario B: Complementary disjoint LEFs (cm.lef + txrx.lef) against multi-cell Liberty ({cm, txrx})
            _write_text(raw / 'V1/PCIE_B/20261101_v1/lef/cm.lef', _lef('cm_blk'))
            _write_text(raw / 'V1/PCIE_B/20261101_v1/lef/txrx.lef', _lef('txrx_blk'))
            _write_text(
                raw / 'V1/PCIE_B/20261101_v1/lib/pcie_ss_125c.lib',
                _lib([('cm_blk', 'INPUT'), ('txrx_blk', 'INPUT')]),
            )

            # Scenario C: Cross-directory guard — 12M LEF fails to parse, MUST NOT cross-pair 16M LEF to 12M Liberty!
            _write_text(raw / 'V1/PCIE_C/20261101_v1/16M_stack/lef/top.lef', _lef('serdes_top'))
            _write_text(raw / 'V1/PCIE_C/20261101_v1/12M_stack/lef/top.lef', 'NOT A VALID LEF FILE {{{')
            _write_text(raw / 'V1/PCIE_C/20261101_v1/16M_stack/timing/top_ss.lib', _lib([('serdes_top', 'INPUT')]))
            _write_text(raw / 'V1/PCIE_C/20261101_v1/12M_stack/timing/top_ss.lib', _lib([('serdes_top', 'INPUT')]))

            _write_text(work / 'path_sources.json', json.dumps({'raw_root': str(raw), 'update_formal': False}))
            refresh_all(work)

            # Verify Scenario A: all 6 Liberty files PASS (1 LEF -> 3 libs per block)
            ra = run_revision(work, 'V1', 'PCIE_A', 'rev_0001', plugins=['LEF_LIBERTY_PIN_MATCH'], render=False)
            da = json.loads(Path(ra['check']).read_text(encoding='utf-8'))
            pins_a = [c for c in da['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            self.assertEqual(len(pins_a), 6)
            self.assertTrue(all(c['result'] == 'PASS' for c in pins_a))

            # Verify Scenario B: complementary disjoint LEFs both PASS cleanly (0 INCONCLUSIVE)
            rb = run_revision(work, 'V1', 'PCIE_B', 'rev_0001', plugins=['LEF_LIBERTY_PIN_MATCH'], render=False)
            db = json.loads(Path(rb['check']).read_text(encoding='utf-8'))
            pins_b = [c for c in db['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            self.assertEqual(len(pins_b), 2)
            self.assertTrue(all(c['result'] == 'PASS' for c in pins_b))

            # Verify Scenario C: 16M Liberty PASSES against 16M LEF, 12M Liberty REFUSES cross-dir pairing -> INCONCLUSIVE
            rc = run_revision(work, 'V1', 'PCIE_C', 'rev_0001', plugins=['LEF_LIBERTY_PIN_MATCH'], render=False)
            dc = json.loads(Path(rc['check']).read_text(encoding='utf-8'))
            pins_c = [c for c in dc['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            c_16m = [c for c in pins_c if '16M_stack/timing/top_ss.lib' in c['scope_file_keys']]
            c_12m = [c for c in pins_c if '12M_stack/timing/top_ss.lib' in c['scope_file_keys']]
            self.assertEqual(len(c_16m), 1)
            self.assertEqual(c_16m[0]['result'], 'PASS')
            self.assertEqual(len(c_12m), 1)
            self.assertEqual(c_12m[0]['result'], 'INCONCLUSIVE')
            self.assertIn('避免跨目录误配', c_12m[0]['detail'])
            self.assertTrue(any(f['diff_type'] == 'CROSS_DIR_GUARD' for f in c_12m[0].get('findings', [])))

    def test_lef_liberty_pin_match_skips_internal_and_downgrades_extra_pin_only_to_inconclusive(self):
        from ai_lib_qor.application.minimal_checks import run_revision
        from ai_lib_qor.application.path_refresh import refresh_all

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()

            # 1) Liberty with standard direction:internal pins -> PASS (disclosing skipped internal count)
            _write_text(raw / 'V1/LIB_INT/20261130_v1/LEF/top.lef', _lef('serdes_top'))
            _write_text(
                raw / 'V1/LIB_INT/20261130_v1/LIB/top_ss.lib',
                'library(t) {\n'
                '  cell(serdes_top) {\n'
                '    pin(IN) { direction : input; }\n'
                '    pin(PLL_WORD_CLK) { direction : internal; }\n'
                '    pin(CHK_INT_CLK) { direction : internal; }\n'
                '  }\n'
                '}\n',
            )

            # 2) Liberty with non-internal EXTRA_PIN only -> INCONCLUSIVE (WARNING) for human review
            _write_text(raw / 'V1/LIB_EXTRA/20261130_v1/LEF/top.lef', _lef('serdes_top'))
            _write_text(
                raw / 'V1/LIB_EXTRA/20261130_v1/LIB/top_ss.lib',
                'library(t) {\n'
                '  cell(serdes_top) {\n'
                '    pin(IN) { direction : input; }\n'
                '    pin(SCAN_AUX) { direction : input; }\n'
                '    pin(PLL_WORD_CLK) { direction : internal; }\n'
                '  }\n'
                '}\n',
            )

            # 3) MISSING_PIN stays hard FAIL even when EXTRA_PIN is also present
            _write_text(
                raw / 'V1/LIB_MISS/20261130_v1/LEF/top.lef',
                'VERSION 5.8 ;\nMACRO serdes_top\n  SIZE 10 BY 20 ;\n'
                '  PIN IN\n    DIRECTION INPUT ;\n    USE SIGNAL ;\n  END IN\n'
                '  PIN OUT\n    DIRECTION OUTPUT ;\n    USE SIGNAL ;\n  END OUT\n'
                'END serdes_top\nEND LIBRARY\n',
            )
            _write_text(
                raw / 'V1/LIB_MISS/20261130_v1/LIB/top_ss.lib',
                'library(t) {\n'
                '  cell(serdes_top) {\n'
                '    pin(IN) { direction : input; }\n'
                '    pin(SCAN_AUX) { direction : input; }\n'
                '  }\n'
                '}\n',
            )

            # 4) DIRECTION_MISMATCH stays hard FAIL
            _write_text(raw / 'V1/LIB_DIR/20261130_v1/LEF/top.lef', _lef('serdes_top', pin_dir='INPUT'))
            _write_text(
                raw / 'V1/LIB_DIR/20261130_v1/LIB/top_ss.lib',
                'library(t) {\n  cell(serdes_top) {\n    pin(IN) { direction : output; }\n  }\n}\n',
            )

            _write_text(work / 'path_sources.json', json.dumps({'raw_root': str(raw), 'update_formal': False}))
            refresh_all(work)

            r_int = run_revision(work, 'V1', 'LIB_INT', 'rev_0001', plugins=['LEF_LIBERTY_PIN_MATCH'], render=False)
            c_int = json.loads(Path(r_int['check']).read_text(encoding='utf-8'))['checks'][0]
            self.assertEqual(c_int['result'], 'PASS')
            self.assertIn('跳过 2 个 internal 内部节点', c_int['detail'])

            r_ext = run_revision(work, 'V1', 'LIB_EXTRA', 'rev_0001', plugins=['LEF_LIBERTY_PIN_MATCH'], render=False)
            c_ext = json.loads(Path(r_ext['check']).read_text(encoding='utf-8'))['checks'][0]
            self.assertEqual(c_ext['result'], 'INCONCLUSIVE')
            self.assertEqual(c_ext['severity'], 'WARNING')
            self.assertIn('SCAN_AUX', c_ext['detail'])
            self.assertIn('跳过 1 个 internal 内部节点', c_ext['detail'])
            self.assertTrue(any(f['diff_type'] == 'EXTRA_PIN' and f['object_name'] == 'serdes_top.SCAN_AUX' for f in c_ext.get('findings', [])))

            r_miss = run_revision(work, 'V1', 'LIB_MISS', 'rev_0001', plugins=['LEF_LIBERTY_PIN_MATCH'], render=False)
            c_miss = json.loads(Path(r_miss['check']).read_text(encoding='utf-8'))['checks'][0]
            self.assertEqual(c_miss['result'], 'FAIL')
            self.assertEqual(c_miss['severity'], 'ERROR')
            self.assertTrue(any(f['diff_type'] == 'MISSING_PIN' for f in c_miss.get('findings', [])))

            r_dir = run_revision(work, 'V1', 'LIB_DIR', 'rev_0001', plugins=['LEF_LIBERTY_PIN_MATCH'], render=False)
            c_dir = json.loads(Path(r_dir['check']).read_text(encoding='utf-8'))['checks'][0]
            self.assertEqual(c_dir['result'], 'FAIL')
            self.assertEqual(c_dir['severity'], 'ERROR')
            self.assertTrue(any(f['diff_type'] == 'DIRECTION_MISMATCH' for f in c_dir.get('findings', [])))


if __name__ == '__main__':
    unittest.main()
