"""End-to-end tests for incremental delta awareness, custom PVT/RC aliases, designer waivers, and README digests."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

import openpyxl


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def _lef(w: int, pins: list[tuple[str, str]]) -> str:
    lines = ['VERSION 5.8 ;', 'MACRO IP_CORE', f'  SIZE {w} BY 20 ;']
    for pn, pd in pins:
        lines.extend([f'  PIN {pn}', f'    DIRECTION {pd} ;', f'  END {pn}'])
    lines.extend(['END IP_CORE', 'END LIBRARY', ''])
    return '\n'.join(lines)


def _lib(pins: list[tuple[str, str]]) -> str:
    p = ''.join(f'pin({n}){{direction:{d.lower()};}}' for n, d in pins)
    return f'library(t){{cell(IP_CORE){{{p}}}}}'


class IncrementalDeltaWaiversAndAliasesTests(unittest.TestCase):
    def test_incremental_patch_avoids_false_failures_and_separates_delta_vs_carried_over(self):
        from ai_lib_qor.application.minimal_checks import run_revision
        from ai_lib_qor.application.path_config import update_library_config
        from ai_lib_qor.application.path_query import query_pvt_inventory
        from ai_lib_qor.application.path_refresh import refresh_all
        from ai_lib_qor.workbench.path_app import create_path_app

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()

            # v1: full initial delivery with non-standard vendor PVT/RC naming + 1 paired .db + 1 missing .db + README
            _write(raw / 'VENDORX/CUSTOM_IP/20261101_v1/LEF/ip.lef', _lef(50, [('CLK', 'INPUT'), ('OUT', 'OUTPUT')]))
            _write(raw / 'VENDORX/CUSTOM_IP/20261101_v1/LIB/ip_slow_hv_0p72v_125c_wc_c1.lib', _lib([('CLK', 'INPUT'), ('OUT', 'OUTPUT'), ('KNOWN_TEST_PIN', 'INPUT')]))
            _write(raw / 'VENDORX/CUSTOM_IP/20261101_v1/DB/ip_slow_hv_0p72v_125c_wc_c1.db', 'db1')
            _write(raw / 'VENDORX/CUSTOM_IP/20261101_v1/LIB/ip_fast_lv_0p88v_m40c_bc_c2.lib', _lib([('CLK', 'INPUT'), ('OUT', 'OUTPUT')]))
            _write(raw / 'VENDORX/CUSTOM_IP/20261101_v1/README', 'VendorX CUSTOM_IP v1.0\nNOTE: KNOWN_TEST_PIN is reserved for ATE probe only.\n')

            # v2: LEF-only incremental patch (only LEF updated, .lib/.db untouched & inherited!)
            _write(raw / 'VENDORX/CUSTOM_IP/20261110_v2_lef_patch/LEF/ip.lef', _lef(64, [('CLK', 'INPUT'), ('OUT', 'OUTPUT')]))

            # v3: LIB-only incremental patch (adds a new .lib corner without .db yet)
            _write(raw / 'VENDORX/CUSTOM_IP/20261120_v3_lib_patch/LIB/ip_tt_0p8v_25c_typ_c0.lib', _lib([('CLK', 'INPUT'), ('OUT', 'INPUT')]))

            _write(work / 'path_sources.json', json.dumps({'raw_root': str(raw), 'update_formal': False}))
            refresh_all(work)

            # Configure custom vendor PVT/RC aliases & designer-confirmed waiver for KNOWN_TEST_PIN
            update_library_config(work, 'VENDORX', 'CUSTOM_IP', {
                'pvt_rc_custom_rules': {
                    'process_aliases': {'slow_hv': 'SS', 'fast_lv': 'FF'},
                    'rc_aliases': {'wc_c1': 'cworst', 'bc_c2': 'cbest', 'typ_c0': 'rctyp'},
                },
                'accepted_findings': [{
                    'check_id': 'LEF_LIBERTY_PIN_MATCH',
                    'object_name': 'IP_CORE/KNOWN_TEST_PIN',
                    'reason': 'ATE 专用测试引脚，设计团队已确认保留',
                    'confirmed_by': 'analog-lead',
                }],
            })

            # 1) Custom PVT/RC aliases resolve non-standard VendorX naming cleanly
            inv = query_pvt_inventory(work, 'VENDORX', 'CUSTOM_IP', revision='rev_0001')
            by_stem = {r['stem']: r for r in inv['rows']}
            self.assertEqual(by_stem['ip_slow_hv_0p72v_125c_wc_c1']['process'], 'SS')
            self.assertEqual(by_stem['ip_slow_hv_0p72v_125c_wc_c1']['rc'], 'cworst')
            self.assertEqual(by_stem['ip_fast_lv_0p88v_m40c_bc_c2']['process'], 'FF')
            self.assertEqual(by_stem['ip_fast_lv_0p88v_m40c_bc_c2']['rc'], 'cbest')

            # 2) On LEF-only incremental patch (rev_0002 vs rev_0001), untouched .lib/.db checks MUST NOT false-FAIL!
            r2 = run_revision(work, 'VENDORX', 'CUSTOM_IP', 'rev_0002', baseline='rev_0001', render=True)
            doc2 = json.loads(Path(r2['check']).read_text(encoding='utf-8'))
            lib_db_2 = next(c for c in doc2['checks'] if c['check_id'] == 'LIB_DB_PAIRING')
            self.assertEqual(lib_db_2['result'], 'PASS')
            self.assertIn('本批为增量交付', lib_db_2['detail'])
            self.assertIn('未涉及 .lib/.db', lib_db_2['detail'])
            pvt_diff_2 = next(c for c in doc2['checks'] if c['check_id'] == 'PVT_RC_CORNER_DIFF')
            self.assertEqual(pvt_diff_2['result'], 'PASS')
            self.assertIn('未涉及 .lib/.db', pvt_diff_2['detail'])

            # 3) On LIB-only incremental patch (rev_0003 vs rev_0002), missing .db downgrades to INCONCLUSIVE for designer review
            r3 = run_revision(work, 'VENDORX', 'CUSTOM_IP', 'rev_0003', baseline='rev_0002', render=True)
            doc3 = json.loads(Path(r3['check']).read_text(encoding='utf-8'))
            lib_db_3 = next(c for c in doc3['checks'] if c['check_id'] == 'LIB_DB_PAIRING')
            self.assertEqual(lib_db_3['result'], 'INCONCLUSIVE')
            self.assertIn('未随批交付 .db', lib_db_3['detail'])

            # 4) Offline HTML shows incremental banner, waived finding, current-delta vs carried-over tags, custom RC & README excerpt
            html3 = Path(r3['html']).read_text(encoding='utf-8')
            self.assertIn('增量交付', html3)
            self.assertIn('Web 默认承接最新合成有效版本', html3)
            self.assertIn('设计已确认', html3)
            self.assertIn('ATE 专用测试引脚，设计团队已确认保留', html3)
            self.assertIn('本版变动', html3)
            self.assertIn('随包交付文档与 README 要点', html3)
            self.assertIn('reserved for ATE probe only', html3)
            self.assertIn('cworst', html3)
            self.assertIn('typical', html3)
            self.assertIn('typ_c0', html3)

            # 5) Excel 00-决策概览 shows delivery mode, waiver tag, README digest, and 08-PVT与RC统计 shows custom aliases
            wb3 = openpyxl.load_workbook(r3['excel'], data_only=True)
            ov3_txt = '\n'.join(str(v) for row in wb3['00-决策概览'].iter_rows(values_only=True) for v in row if v is not None)
            self.assertIn('增量交付', ov3_txt)
            self.assertIn('设计已确认/analog-lead', ov3_txt)
            self.assertIn('随包交付文档与 README 要点', ov3_txt)
            self.assertIn('reserved for ATE probe only', ov3_txt)
            pvt3_txt = '\n'.join(str(v) for row in wb3['08-PVT与RC统计'].iter_rows(values_only=True) for v in row if v is not None)
            self.assertIn('cworst', pvt3_txt)
            self.assertIn('typical', pvt3_txt)
            self.assertIn('typ_c0', pvt3_txt)

            # 6) Web check view renders delivery-delta banner & waived badge
            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()
            resp = client.get('/path/check/view', query_string={
                'vendor': 'VENDORX', 'library': 'CUSTOM_IP', 'name': Path(r3['check']).name,
            })
            self.assertEqual(resp.status_code, 200)
            web_txt = resp.get_data(as_text=True)
            self.assertIn('id="check-delivery-delta"', web_txt)
            self.assertIn('增量交付', web_txt)
            self.assertIn('设计已确认', web_txt)

    def test_orphan_db_is_notice_by_default_and_view_count_trend_line_chart(self):
        from ai_lib_qor.application.minimal_checks import run_library, run_revision
        from ai_lib_qor.application.path_config import update_library_config
        from ai_lib_qor.application.path_refresh import refresh_all
        from ai_lib_qor.reporting.timeline_excel import render_timeline_excel_for_scope
        from ai_lib_qor.workbench.path_app import create_path_app

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()

            # v1: 1 paired .lib/.db + 1 independent .db in another directory (no corresponding .lib!)
            _write(raw / 'TSMC/IO_LIB/20261001_v1/LEF/io.lef', _lef(40, [('PAD', 'INOUT')]))
            _write(raw / 'TSMC/IO_LIB/20261001_v1/LIB/io_tt_0p8v_25c.lib', _lib([('PAD', 'INOUT')]))
            _write(raw / 'TSMC/IO_LIB/20261001_v1/DB/io_tt_0p8v_25c.db', 'db_pair')
            _write(raw / 'TSMC/IO_LIB/20261001_v1/extra_db_only/io_special_only.db', 'db_independent')

            # v2: adds 2 more .lib + 1 GDS so view counts evolve across time & revision
            _write(raw / 'TSMC/IO_LIB/20261115_v2/LIB/io_ss_0p72v_125c.lib', _lib([('PAD', 'INOUT')]))
            _write(raw / 'TSMC/IO_LIB/20261115_v2/DB/io_ss_0p72v_125c.db', 'db_ss')
            _write(raw / 'TSMC/IO_LIB/20261115_v2/LIB/io_ff_0p88v_m40c.lib', _lib([('PAD', 'INOUT')]))
            _write(raw / 'TSMC/IO_LIB/20261115_v2/DB/io_ff_0p88v_m40c.db', 'db_ff')
            _write(raw / 'TSMC/IO_LIB/20261115_v2/GDS/io.gds', 'gds')

            _write(work / 'path_sources.json', json.dumps({'raw_root': str(raw), 'update_formal': False}))
            refresh_all(work)

            # 1) Independent .db without matching .lib -> INCONCLUSIVE notice (NOT FAIL) by default!
            r1 = run_revision(work, 'TSMC', 'IO_LIB', 'rev_0001', render=False)
            doc1 = json.loads(Path(r1['check']).read_text(encoding='utf-8'))
            p1 = next(c for c in doc1['checks'] if c['check_id'] == 'LIB_DB_PAIRING')
            self.assertEqual(p1['result'], 'INCONCLUSIVE')
            self.assertEqual(p1['severity'], 'WARNING')
            self.assertIn('提示：独立 .db', p1['detail'])

            # Explicit strict_orphan_db=True still enforces FAIL when desired
            update_library_config(work, 'TSMC', 'IO_LIB', {
                'check_plugin_params': {'LIB_DB_PAIRING': {'strict_orphan_db': True}},
            })
            r1_strict = run_revision(work, 'TSMC', 'IO_LIB', 'rev_0001', render=False)
            doc1_s = json.loads(Path(r1_strict['check']).read_text(encoding='utf-8'))
            p1_s = next(c for c in doc1_s['checks'] if c['check_id'] == 'LIB_DB_PAIRING')
            self.assertEqual(p1_s['result'], 'FAIL')

            # Reset to default and render v2 + overall + timeline Excel
            update_library_config(work, 'TSMC', 'IO_LIB', {'inherit_check_plugin_params': True})
            r2 = run_revision(work, 'TSMC', 'IO_LIB', 'rev_0002', baseline='rev_0001', render=True)
            ov = run_library(work, 'TSMC', 'IO_LIB', rerun=True)
            tl_path = Path(render_timeline_excel_for_scope(work, 'TSMC', 'IO_LIB'))

            # 2) Offline single-rev HTML & overall HTML both embed RAW Time × Version SVG line chart + table
            chk_html = Path(r2['html']).read_text(encoding='utf-8')
            self.assertIn('id="vt-chk-section"', chk_html)
            self.assertIn('<polyline', chk_html)
            self.assertIn('RAW 原始交付', chk_html)
            self.assertIn('2026-10-01', chk_html)
            self.assertIn('2026-11-15', chk_html)
            self.assertIn('20261001_v1', chk_html)
            self.assertIn('20261115_v2', chk_html)

            ov_html = Path(ov['html']).read_text(encoding='utf-8')
            self.assertIn('id="vt-ov-section"', ov_html)
            self.assertIn('<polyline', ov_html)
            self.assertIn('20261115_v2', ov_html)

            # 3) Timeline Excel embeds RAW delivery file-type count matrix (actual per-drop counts, NOT cumulative) AND native Excel line chart
            wb_tl = openpyxl.load_workbook(tl_path, data_only=True)
            sh0 = wb_tl['00-版本演进时间线']
            sh0_rows = [list(row) for row in sh0.iter_rows(values_only=True)]
            sh0_txt = '\n'.join(str(v) for row in sh0_rows for v in row if v is not None)
            self.assertIn('各 RAW 原始交付文件类型数量变化表与折线图', sh0_txt)
            self.assertIn('2026-10-01 · 20261001_v1', sh0_txt)
            self.assertIn('2026-11-15 · 20261115_v2', sh0_txt)
            # Verify raw per-delivery counts: v1 dropped 1 LEF, v2 dropped 0 LEF (not cumulative 1!)
            lef_row = next(r for r in sh0_rows if r and r[0] == 'LEF')
            self.assertEqual(lef_row[1], 1)
            self.assertEqual(lef_row[2], 0)
            tot_row = next(r for r in sh0_rows if r and r[0] == '文件总数')
            self.assertEqual(tot_row[1], 4)  # v1: 1 LEF + 1 LIB + 2 DB
            self.assertEqual(tot_row[2], 5)  # v2: 2 LIB + 2 DB + 1 GDS (actual RAW drop!)
            self.assertGreaterEqual(len(sh0._charts), 1)

            # 4) Web library page & overall page render interactive SVG line chart
            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()
            r_lib = client.get('/path/library?vendor=TSMC&library=IO_LIB')
            self.assertEqual(r_lib.status_code, 200)
            lib_html = r_lib.get_data(as_text=True)
            self.assertIn('id="vt-lib-section"', lib_html)
            self.assertIn('<polyline', lib_html)
            self.assertIn('2026-11-15', lib_html)

            r_ov = client.get('/path/overall/view', query_string={
                'vendor': 'TSMC', 'library': 'IO_LIB', 'name': Path(ov['overall']).name,
            })
            self.assertEqual(r_ov.status_code, 200)
            self.assertIn('id="vt-ov-web-section"', r_ov.get_data(as_text=True))


if __name__ == '__main__':
    unittest.main()
