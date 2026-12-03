"""Unit & integration tests for Foundry PVT+RC extraction, co-located offline HTML, and upgraded Excel QoR."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import openpyxl


def _lef(macro: str, w: int, pins: list[tuple[str, str]]) -> str:
    body = [f'VERSION 5.8 ;', f'MACRO {macro}', f'  SIZE {w} BY 10 ;']
    for pname, pdir in pins:
        body.append(f'  PIN {pname}')
        body.append(f'    DIRECTION {pdir} ;')
        body.append(f'  END {pname}')
    body.extend([f'END {macro}', 'END LIBRARY', ''])
    return '\n'.join(body)


def _lib(cell: str, pins: list[tuple[str, str]]) -> str:
    p_blocks = ''.join(f'pin({n}){{direction:{d.lower()};}}' for n, d in pins)
    return f'library(t){{cell({cell}){{{p_blocks}}}}}'


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


class PvtRcAndOfflineReportsTests(unittest.TestCase):
    def test_foundry_glued_pvt_rc_parsing_and_false_positive_guards(self):
        from ai_lib_qor.checks.plugins.pvt_inventory import build_pvt_inventory, parse_pvt_from_path

        cases = [
            (
                'timing/tcbn5_ssgnp0p675v125c_cworst_CCworst_T.lib.gz',
                'SSGNP', '0.675V', '125C', 'cworst_CCworst_T',
            ),
            (
                'db/dwc_phy_ffgnp0p88vm40c_cbest_CCbest_T.db',
                'FFGNP', '0.88V', '-40C', 'cbest_CCbest_T',
            ),
            (
                'lib/top_tt0p8v25c_rctyp.lib',
                'TT', '0.8V', '25C', 'typical',
            ),
            (
                'lib/ip_sspg0p72v_125c_rcworst_T.lib',
                'SSPG', '0.72V', '125C', 'rcworst_T',
            ),
            (
                'lib/ip_ffpg0p88v0c_sigrcmin.lib',
                'FFPG', '0.88V', '0C', 'rcbest',
            ),
            (
                'cworst_CCworst_T/top_ss_v072_p125c.lib',
                'SS', '0.72V', '125C', 'cworst_CCworst_T',
            ),
            (
                'lib/top_tt0v8_m40c_sigrcmax.lib',
                'TT', '0.8V', '-40C', 'rcworst',
            ),
            (
                'lib/phy_ssgnp0p75v1p8v125c_cworst.lib',
                'SSGNP', '0.75V / 1.8V', '125C', 'cworst',
            ),
            # False-positive guards: cln16ff != FF, v1p0 != 1V, 8c != 8C
            (
                'lib/serdes_8c_myip_v1p0_cln16ff_ssg_0p72v_125c.lib',
                'SSG', '0.72V', '125C', '未识别',
            ),
            # False-positive guard: 16c != 16C when no real temperature present
            (
                'lib/core_16c_ss_0p72v.lib',
                'SS', '0.72V', '未识别', '未识别',
            ),
        ]
        for rel, exp_p, exp_v, exp_t, exp_rc in cases:
            view = 'DB' if rel.endswith('.db') else 'LIBERTY'
            got = parse_pvt_from_path(rel, view=view)
            self.assertEqual((got['process'], got['voltage'], got['temperature'], got['rc']), (exp_p, exp_v, exp_t, exp_rc), msg=rel)

        inv = build_pvt_inventory([
            ('LIBERTY', 'timing/tcbn5_ssgnp0p675v125c_cworst_CCworst_T.lib.gz'),
            ('DB', 'db/tcbn5_ssgnp0p675v125c_cworst_CCworst_T.db'),
            ('LIBERTY', 'timing/tcbn5_ffgnp0p88vm40c_cbest_CCbest_T.lib'),
        ])
        self.assertTrue(inv['has_timing_views'])
        self.assertEqual(inv['summary']['total_corners'], 2)
        self.assertEqual(inv['summary']['paired_corners'], 1)
        self.assertEqual(inv['summary']['rc_count'], 2)
        rc_vals = [f['value'] for f in inv['facets']['rcs']]
        self.assertEqual(rc_vals, ['cworst_CCworst_T', 'cbest_CCbest_T'])

    def test_colocated_offline_html_excel_pvt_rc_notes_and_cleanup(self):
        from ai_lib_qor.agent.review_notes import save_review_note
        from ai_lib_qor.agent.tools import get_pvt_inventory_summary
        from ai_lib_qor.application.minimal_checks import run_library, run_revision
        from ai_lib_qor.application.path_refresh import refresh_all
        from ai_lib_qor.application.path_storage import clean_cache, storage_stats
        from ai_lib_qor.workbench.path_app import create_path_app

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()

            # Timing library with 2 versions, glued PVT+RC names, LEF size diff, and multi-corner pin mismatch
            _write(raw / 'TSMC/PCIE_PHY/20261101_v1/LEF/phy.lef', _lef('PHY_TOP', 100, [('CLK', 'INPUT'), ('DATA', 'OUTPUT')]))
            _write(raw / 'TSMC/PCIE_PHY/20261101_v1/LIB/phy_ssgnp0p675v125c_cworst_CCworst_T.lib', _lib('PHY_TOP', [('CLK', 'INPUT'), ('DATA', 'OUTPUT')]))
            _write(raw / 'TSMC/PCIE_PHY/20261101_v1/DB/phy_ssgnp0p675v125c_cworst_CCworst_T.db', 'db')

            _write(raw / 'TSMC/PCIE_PHY/20261110_v2/LEF/phy.lef', _lef('PHY_TOP', 120, [('CLK', 'INPUT'), ('DATA', 'OUTPUT')]))
            # Both corners disagree with LEF on DATA direction (triggers repeated multi-corner FAIL -> root-cause dedup)
            _write(raw / 'TSMC/PCIE_PHY/20261110_v2/LIB/phy_ssgnp0p675v125c_cworst_CCworst_T.lib', _lib('PHY_TOP', [('CLK', 'INPUT'), ('DATA', 'INPUT')]))
            _write(raw / 'TSMC/PCIE_PHY/20261110_v2/DB/phy_ssgnp0p675v125c_cworst_CCworst_T.db', 'db')
            _write(raw / 'TSMC/PCIE_PHY/20261110_v2/LIB/phy_ffgnp0p88vm40c_cbest_CCbest_T.lib', _lib('PHY_TOP', [('CLK', 'INPUT'), ('DATA', 'INPUT')]))

            # Non-timing library (LEF only) to verify 08-PVT与RC统计 is omitted
            _write(raw / 'TSMC/BUMP_IP/20261101_v1/LEF/bump.lef', _lef('BUMP_CELL', 10, [('PAD', 'INOUT')]))

            _write(work / 'path_sources.json', json.dumps({'raw_root': str(raw), 'update_formal': False}))
            refresh_all(work)

            # Save a permanent review note for rev_0002 BEFORE rendering so it embeds into Excel & offline HTML
            save_review_note(
                work,
                'TSMC',
                'PCIE_PHY',
                revision='rev_0002',
                title='PCIE_PHY rev_0002 阻断审查纪要',
                content_md='确认 DATA 引脚方向在全部 PVT/RC Corner 中与 LEF 冲突，退回供应商重出。',
                verdict_tag='HOLD',
                saved_by='qa-engineer',
            )

            r2 = run_revision(work, 'TSMC', 'PCIE_PHY', 'rev_0002', render=True)
            chk_path = Path(r2['check'])
            xlsx_path = Path(r2['excel'])
            html_path = Path(r2['html'])

            # 1) Offline HTML is co-located and identically named with Excel
            self.assertTrue(xlsx_path.is_file())
            self.assertTrue(html_path.is_file())
            self.assertEqual(html_path.parent, xlsx_path.parent)
            self.assertEqual(html_path.stem, xlsx_path.stem)
            self.assertEqual(html_path, chk_path.with_suffix('.html'))

            lib_dir = work / 'libraries/TSMC/PCIE_PHY'
            self.assertTrue((lib_dir / 'latest_check.xlsx').is_symlink())
            self.assertTrue((lib_dir / 'latest_check.html').is_symlink())
            self.assertEqual(os.readlink(lib_dir / 'latest_check.html'), f'log/{html_path.name}')

            # 2) Offline HTML content checks
            html_txt = html_path.read_text(encoding='utf-8')
            self.assertIn('<style>', html_txt)
            self.assertNotIn('<link rel="stylesheet"', html_txt)
            self.assertIn('本版审查纪要', html_txt)
            self.assertIn('确认 DATA 引脚方向在全部 PVT/RC Corner 中与 LEF 冲突', html_txt)
            self.assertIn('需设计确认的风险摘要', html_txt)
            self.assertIn('对象与接口差异明细', html_txt)
            self.assertIn('尺寸变化', html_txt)
            self.assertIn('100 × 10 um → 120 × 10 um', html_txt)
            self.assertIn('PVT / RC Corner 统计表', html_txt)
            self.assertIn('cworst_CCworst_T', html_txt)
            self.assertIn('cbest_CCbest_T', html_txt)
            self.assertIn('0.675V', html_txt)
            self.assertIn('-40C', html_txt)
            self.assertNotIn('>INCONCLUSIVE<', html_txt)
            self.assertNotIn('>NOT_EXECUTED<', html_txt)

            # 3) Excel workbook checks (timing library has 08-PVT与RC统计 + review notes + root-cause summary)
            wb = openpyxl.load_workbook(xlsx_path, data_only=True)
            self.assertIn('08-PVT与RC统计', wb.sheetnames)
            ov_text = '\n'.join(str(v) for row in wb['00-决策概览'].iter_rows(values_only=True) for v in row if v is not None)
            self.assertIn('异常根因去重摘要', ov_text)
            self.assertIn('本版审查纪要', ov_text)
            self.assertIn('PCIE_PHY rev_0002 阻断审查纪要', ov_text)
            pvt_text = '\n'.join(str(v) for row in wb['08-PVT与RC统计'].iter_rows(values_only=True) for v in row if v is not None)
            self.assertIn('SSGNP', pvt_text)
            self.assertIn('0.675V', pvt_text)
            self.assertIn('cworst_CCworst_T', pvt_text)
            self.assertIn('cbest_CCbest_T', pvt_text)

            # Non-timing library Excel omits 08-PVT与RC统计
            rb = run_revision(work, 'TSMC', 'BUMP_IP', 'rev_0001', render=True)
            wb_bump = openpyxl.load_workbook(rb['excel'], data_only=True)
            self.assertNotIn('08-PVT与RC统计', wb_bump.sheetnames)
            self.assertTrue(Path(rb['html']).is_file())
            self.assertNotIn('PVT / RC Corner 统计表', Path(rb['html']).read_text(encoding='utf-8'))

            # 4) Overall run also creates co-located overall_*.html + latest_overall.html
            ov = run_library(work, 'TSMC', 'PCIE_PHY', rerun=True)
            ov_xlsx = Path(ov['excel'])
            ov_html = Path(ov['html'])
            self.assertTrue(ov_html.is_file())
            self.assertEqual(ov_html.parent, ov_xlsx.parent)
            self.assertEqual(ov_html.stem, ov_xlsx.stem)
            self.assertTrue((lib_dir / 'latest_overall.html').is_symlink())
            self.assertEqual(os.readlink(lib_dir / 'latest_overall.html'), f'log/{ov_html.name}')

            # 5) API RC filter + Agent tool RC/temp filters (zero RAW scan)
            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()
            with patch('os.walk', side_effect=AssertionError('只读查询不得扫描 RAW')):
                r_rc = client.get('/api/v1/pvt-inventory?vendor=TSMC&library=PCIE_PHY&rc=cworst_CCworst_T')
                self.assertEqual(r_rc.status_code, 200)
                j_rc = r_rc.get_json()
                self.assertEqual(len(j_rc['rows']), 1)
                self.assertEqual(j_rc['rows'][0]['rc'], 'cworst_CCworst_T')

                ag_rc = get_pvt_inventory_summary(work, 'TSMC', 'PCIE_PHY', rc='cbest_CCbest_T', temp='-40C')
                self.assertEqual(ag_rc['total_count'], 1)
                self.assertEqual(ag_rc['rows'][0]['process'], 'FFGNP')

                # Web check view renders root-cause summary card
                r_cv = client.get('/path/check/view', query_string={'vendor': 'TSMC', 'library': 'PCIE_PHY', 'name': chk_path.name})
                self.assertEqual(r_cv.status_code, 200)
                self.assertIn('id="check-root-cause"', r_cv.get_data(as_text=True))

                # Adding a second review note invalidates cached offline HTML so export refreshes automatically
                time.sleep(0.02)
                save_review_note(
                    work,
                    'TSMC',
                    'PCIE_PHY',
                    revision='rev_0002',
                    title='补充结论',
                    content_md='已通知供应商于本周五补发修复版。',
                    verdict_tag='CONDITIONAL',
                    saved_by='lead',
                )
                r_dl = client.get('/path/check/export.html', query_string={'vendor': 'TSMC', 'library': 'PCIE_PHY', 'name': chk_path.name})
                self.assertEqual(r_dl.status_code, 200)
                self.assertIn('已通知供应商于本周五补发修复版', r_dl.get_data(as_text=True))
                r_dl.close()

                # Direct artifact download also supports co-located .html
                r_art = client.get('/path/artifact', query_string={'vendor': 'TSMC', 'library': 'PCIE_PHY', 'name': html_path.name})
                self.assertEqual(r_art.status_code, 200)
                r_art.close()

            # 6) Storage accounting & clean_cache safely prune rebuildable .xlsx + .html while keeping .json
            st = storage_stats(work, vendor='TSMC', library='PCIE_PHY')
            self.assertGreater(st['bytes_by_kind']['excel_cache'], 0)
            cleaned = clean_cache(work, vendor='TSMC', library='PCIE_PHY', clean_excel=True, dry_run=False)
            cleaned_files = {item['file'] for item in cleaned['removed']}
            self.assertIn(f'log/{xlsx_path.name}', cleaned_files)
            self.assertIn(f'log/{html_path.name}', cleaned_files)
            self.assertFalse(html_path.exists())
            self.assertFalse((lib_dir / 'latest_check.html').exists())
            self.assertTrue(chk_path.is_file())

    def test_offline_html_caps_large_file_tables_at_500_rows(self):
        from ai_lib_qor.reporting.html_report import render_check_html_report

        rows = [
            {
                'view': 'LIBERTY',
                'path': f'lib/cell_{i:04d}.lib',
                'source_status': 'UPDATED' if i < 5 else 'INHERITED',
                'parse_status': 'PARSED',
                'parse_note': '',
                'content_status': 'CURRENT_CONTENT_DIFF' if i < 3 else 'CURRENT_CONTENT_MATCH',
                'target_version': '20261110_v2',
                'baseline_version': '20261101_v1',
            }
            for i in range(650)
        ]
        html = render_check_html_report({
            'vendor': 'V',
            'library': 'BIG_STDCELL',
            'check_name': 'check_BIG_STDCELL_rev_0002_20261110.json',
            'report': {
                'revision': 'rev_0002',
                'baseline': 'rev_0001',
                'run_id': '20261110',
                'run_at': '2026-11-10T00:00:00Z',
                'summary': {'files_with_confirmed_content_change': 3, 'failed_checks': 0, 'inconclusive_checks': 0},
                'note': '大库测试',
                'files': [],
            },
            'quality': {'text': '已覆盖通过', 'cls': 'tag-new'},
            'source_counts': {'UPDATED': 5, 'INHERITED': 645},
            'parse_counts': {'PARSED': 650},
            'view_coverage': [],
            'file_rows': rows,
            'checks': [],
            'changes': [],
            'partial_comparisons': [],
            'views_present': ['LIBERTY'],
        })
        self.assertIn('优先内联展示前 500 个文件', html)
        self.assertIn('lib/cell_0000.lib', html)
        self.assertEqual(html.count('data-view="LIBERTY"'), 500)

    def test_three_axis_rc_model_real_foundry_samples_and_global_config(self):
        from ai_lib_qor.application.minimal_checks import run_revision
        from ai_lib_qor.application.path_refresh import refresh_all
        from ai_lib_qor.checks.plugins.pvt_inventory import build_pvt_inventory, parse_pvt_from_path
        from ai_lib_qor.workbench.path_app import create_path_app

        # 1) All real production foundry samples from user spec (Process verbatim + VT stripping + 3-axis RC)
        # Tuple: (path, exp_proc, exp_volt, exp_temp, exp_rc_base, exp_cc_axis, exp_temp_scaled, exp_rc_raw)
        real_samples = [
            ('lib/MXTDIODE_ss_1p08v_m40c.lib', 'SS', '1.08V', '-40C', None, None, False, None),
            ('lib/MXTDIODE_ff_1p32v_m40c.lib', 'FF', '1.32V', '-40C', None, None, False, None),
            ('lib/ma_tcbn07_lvttt_0p75v_85c_typical_lvf_ccs.lib', 'TT', '0.75V', '85C', 'typical', None, False, 'typical'),
            ('lib/SE04LPPV12_DDC_sf_0p675v_m40c_cmaxt_h.lib', 'SF', '0.675V', '-40C', 'cworst', None, True, 'cmaxt'),
            ('lib/DTC0_R0.func_sspg0p675v0c_cworst0c_hold.pg.lib', 'SSPG', '0.675V', '0C', 'cworst', None, False, 'cworst0c'),
            ('lib/DTC0_R0.func_ffpg0p825v0c_cbest0c_hold.pg.lib', 'FFPG', '0.825V', '0C', 'cbest', None, False, 'cbest0c'),
            ('lib/DTC0_R0.func_sfg0p675v0c_cworst0c_hold.pg.lib', 'SFG', '0.675V', '0C', 'cworst', None, False, 'cworst0c'),
            ('lib/aks_pcie5_pma_x4_ns_ffgnp0p99v0c_0p715v_CMAX_CCworst.lib.gz', 'FFGNP', '0.99V / 0.715V', '0C', 'cworst', 'CCworst', False, 'CMAX_CCworst'),
            ('lib/ma_tcbn07_mbl_lvtffgnp_0p715v_0c_cbest_CCbest_T_lvf_ccs.lib', 'FFGNP', '0.715V', '0C', 'cbest', 'CCbest', True, 'cbest_CCbest_T'),
            ('lib/ma_tcbn07_mbl_lvtssgnp_0p675v_0c_cworst_CCworst_T_lvf_ccs.lib', 'SSGNP', '0.675V', '0C', 'cworst', 'CCworst', True, 'cworst_CCworst_T'),
            ('lib/dwc_usbc31dptxphy_ff0p825v0c_rcworst_CCworst.lib.gz', 'FF', '0.825V', '0C', 'rcworst', 'CCworst', False, 'rcworst_CCworst'),
            ('lib/core_ssp_0p72v_125c_cmint.lib', 'SSP', '0.72V', '125C', 'cbest', None, True, 'cmint'),
            ('lib/core_ffp_0p88v_m40c_rcmaxt.lib', 'FFP', '0.88V', '-40C', 'rcworst', None, True, 'rcmaxt'),
            ('lib/core_ttp_0p8v_25c_rcmint.lib', 'TTP', '0.8V', '25C', 'rcbest', None, True, 'rcmint'),
            # Context-anchored `_T` guard: unrelated `_t_` before PVT must NOT set temp_scaled=True
            ('lib/ip_t_ss_0p72v_125c_cworst_CCworst.lib', 'SS', '0.72V', '125C', 'cworst', 'CCworst', False, 'cworst_CCworst'),
            # Low-priority `typ` guard: without explicit PVT, `typ` in module name is NOT double-consumed as RC
            ('lib/cln16ff_8c_v1p0_typ_module.lib', 'TT', '未识别', '未识别', None, None, False, None),
        ]
        for rel, ep, ev, et, eb, ecc, ets, eraw in real_samples:
            got = parse_pvt_from_path(rel, view='LIBERTY')
            self.assertEqual(
                (got['process'], got['voltage'], got['temperature'], got['rc_base'], got['cc_axis'], got['temp_scaled'], got['rc_raw']),
                (ep, ev, et, eb, ecc, ets, eraw),
                msg=rel,
            )

        # 2) Unique key separation: cbest_CCbest vs cbest_CCworst & non-T vs T MUST stay distinct corners
        inv = build_pvt_inventory([
            ('LIBERTY', 'lib/ip_ffgnp_0p88v_0c_cbest_CCbest.lib'),
            ('LIBERTY', 'lib/ip_ffgnp_0p88v_0c_cbest_CCworst.lib'),
            ('LIBERTY', 'lib/ip_ffgnp_0p88v_0c_cbest_CCbest_T.lib'),
            ('LIBERTY', 'lib/ip_sf_0p675v_m40c_cmaxt_h.lib'),
        ])
        self.assertEqual(inv['summary']['total_corners'], 4)
        self.assertEqual(inv['summary']['temp_scaled_count'], 2)
        base_buckets = {f['value']: f['count'] for f in inv['facets']['rc_bases']}
        self.assertEqual(base_buckets['cbest'], 3)
        self.assertEqual(base_buckets['cworst'], 1)
        cc_buckets = {f['value']: f['count'] for f in inv['facets']['cc_axes']}
        self.assertEqual(cc_buckets['CCbest'], 2)
        self.assertEqual(cc_buckets['CCworst'], 1)
        self.assertEqual(cc_buckets['未标注'], 1)

        # 3) Global config persistence + rc_semantic_map + PVT_RC_CORNER_DIFF non-collision + live tester API
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()

            _write(raw / 'FOUNDX/SERDES/20261101_v1/LIB/serdes_sf_0p675v_m40c_cmaxt_h.lib', _lib('SERDES', [('CLK', 'INPUT')]))
            _write(raw / 'FOUNDX/SERDES/20261101_v1/LIB/serdes_lvtffgnp_0p715v_0c_cbest_CCbest.lib', _lib('SERDES', [('CLK', 'INPUT')]))
            # v2 switches cbest_CCbest -> cbest_CCbest_T (temp_scaled change) and adds cbest_CCworst (cc_axis change)
            _write(raw / 'FOUNDX/SERDES/20261110_v2/LIB/serdes_sf_0p675v_m40c_cmaxt_h.lib', _lib('SERDES', [('CLK', 'INPUT')]))
            _write(raw / 'FOUNDX/SERDES/20261110_v2/LIB/serdes_lvtffgnp_0p715v_0c_cbest_CCbest_T.lib', _lib('SERDES', [('CLK', 'INPUT')]))
            _write(raw / 'FOUNDX/SERDES/20261110_v2/LIB/serdes_lvtffgnp_0p715v_0c_cbest_CCworst.lib', _lib('SERDES', [('CLK', 'INPUT')]))

            _write(work / 'path_sources.json', json.dumps({'raw_root': str(raw), 'update_formal': False}))
            refresh_all(work)

            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()
            import re as _re
            home_html = client.get('/').get_data(as_text=True)
            m_csrf = _re.search(r'name="csrf"\s+value="([^"]+)"', home_html) or _re.search(r'data-csrf="([^"]+)"', home_html)
            csrf = m_csrf.group(1) if m_csrf else ''
            hdrs = {'X-CSRF-Token': csrf}

            # Save global PVT/RC rules via /api/v1/config (including rc_semantic_map for cmaxt -> cworst + CCworst + T)
            r_save = client.post('/api/v1/config', headers=hdrs, json={
                'pvt_rc_custom_rules': {
                    'vt_prefixes': ['ulvt', 'lvt', 'slvt', 'svt', 'hvt', 'rvt', 'ehvt', 'xvt'],
                    'enable_typical_rc': False,
                    'rc_base_aliases': {'custom_wc': 'cworst'},
                    'cc_axis_aliases': {'cc_hi': 'CCworst'},
                    'rc_semantic_map': {
                        'cmaxt': {'rc_base': 'cworst', 'cc_axis': 'CCworst', 'temp_scaled': True},
                    },
                },
            })
            self.assertEqual(r_save.status_code, 200)
            saved_cfg = json.loads((work / 'path_sources.json').read_text(encoding='utf-8'))
            self.assertIn('pvt_rc_custom_rules', saved_cfg)
            self.assertEqual(saved_cfg['pvt_rc_custom_rules']['enable_typical_rc'], False)
            self.assertIn('xvt', saved_cfg['pvt_rc_custom_rules']['vt_prefixes'])

            # Live tester endpoint uses draft rules or saved workspace rules
            r_test = client.post('/api/v1/pvt-rc/test', headers=hdrs, json={
                'filenames': [
                    'xvtssgnp_0p675v_0c_custom_wc_cc_hi_T.lib',
                    'SE04LPPV12_DDC_sf_0p675v_m40c_cmaxt_h.lib',
                    'ma_tcbn07_lvttt_0p75v_85c_typical_lvf_ccs.lib',
                ],
            })
            self.assertEqual(r_test.status_code, 200)
            t_rows = r_test.get_json()['results']
            self.assertEqual((t_rows[0]['process'], t_rows[0]['rc_base'], t_rows[0]['cc_axis'], t_rows[0]['temp_scaled']), ('SSGNP', 'cworst', 'CCworst', True))
            # rc_semantic_map enriched cmaxt with CCworst from global config
            self.assertEqual((t_rows[1]['process'], t_rows[1]['rc_base'], t_rows[1]['cc_axis'], t_rows[1]['temp_scaled'], t_rows[1]['rc_raw']), ('SF', 'cworst', 'CCworst', True, 'cmaxt'))
            # enable_typical_rc=False disabled low-priority `typical`
            self.assertIsNone(t_rows[2]['rc_base'])

            # API 3-axis filtering on /api/v1/pvt-inventory
            r_inv = client.get('/api/v1/pvt-inventory?vendor=FOUNDX&library=SERDES&revision=rev_0002&rc_base=cbest&cc_axis=CCbest&temp_scaled=1')
            self.assertEqual(r_inv.status_code, 200)
            j_inv = r_inv.get_json()
            self.assertEqual(len(j_inv['rows']), 1)
            self.assertEqual(j_inv['rows'][0]['rc_raw'], 'cbest_CCbest_T')

            # PVT_RC_CORNER_DIFF sees cbest_CCbest_T and cbest_CCworst as distinct from cbest_CCbest
            res2 = run_revision(work, 'FOUNDX', 'SERDES', 'rev_0002', baseline='rev_0001', render=False)
            doc2 = json.loads(Path(res2['check']).read_text(encoding='utf-8'))
            diff_chk = next(c for c in doc2['checks'] if c['check_id'] == 'PVT_RC_CORNER_DIFF')
            self.assertIn('新增 2 个 Corner', diff_chk['detail'])
            findings_txt = json.dumps(diff_chk.get('findings') or [], ensure_ascii=False)
            self.assertIn('cbest_CCbest_T', findings_txt)
            self.assertIn('cbest_CCworst', findings_txt)

    def test_absolute_raw_paths_doublecheck_and_configurable_diff_command(self):
        import re as _re
        from ai_lib_qor.application.minimal_checks import run_revision
        from ai_lib_qor.application.path_config import effective_diff_command
        from ai_lib_qor.application.path_refresh import refresh_all
        from ai_lib_qor.workbench.path_app import create_path_app

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()

            lef_v1 = raw / 'TSMC/DIFF_IP/20261101_v1/LEF/core.lef'
            lef_v2 = raw / 'TSMC/DIFF_IP/20261110_v2/LEF/core.lef'
            lib_v1 = raw / 'TSMC/DIFF_IP/20261101_v1/LIB/core_ss_0p72v_125c.lib'
            _write(lef_v1, _lef('CORE', 100, [('CLK', 'INPUT'), ('OUT', 'OUTPUT')]))
            _write(lib_v1, _lib('CORE', [('CLK', 'INPUT'), ('OUT', 'OUTPUT')]))
            # v2 is incremental: only updates LEF, inherits LIB from v1
            _write(lef_v2, _lef('CORE', 125, [('CLK', 'INPUT'), ('OUT', 'OUTPUT'), ('TEST', 'INPUT')]))

            _write(work / 'path_sources.json', json.dumps({'raw_root': str(raw), 'update_formal': False}))
            refresh_all(work)

            # Default diff command is vimdiff
            self.assertEqual(effective_diff_command(work), 'vimdiff')

            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()
            home_html = client.get('/').get_data(as_text=True)
            m_csrf = _re.search(r'name="csrf"\s+value="([^"]+)"', home_html) or _re.search(r'data-csrf="([^"]+)"', home_html)
            hdrs = {'X-CSRF-Token': m_csrf.group(1) if m_csrf else ''}

            # Reject unsafe shell metacharacters in diff_command
            r_bad = client.post('/api/v1/config', headers=hdrs, json={'workbench': {'diff_command': 'vimdiff; rm -rf /'}})
            self.assertEqual(r_bad.status_code, 400)

            # Switch globally to gvim -d
            r_ok = client.post('/api/v1/config', headers=hdrs, json={'workbench': {'diff_command': 'gvim -d'}})
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(effective_diff_command(work), 'gvim -d')

            r2 = run_revision(work, 'TSMC', 'DIFF_IP', 'rev_0002', baseline='rev_0001', render=True)
            chk_name = Path(r2['check']).name

            # 1) Web check view has RAW dir bar, gvim -d, and row-level old/new absolute paths
            web_cv = client.get('/path/check/view', query_string={'vendor': 'TSMC', 'library': 'DIFF_IP', 'name': chk_name}).get_data(as_text=True)
            self.assertIn('data-diff-cmd="gvim -d"', web_cv)
            self.assertIn('id="check-raw-dir-bar"', web_cv)
            self.assertIn(str(lef_v2.parent.parent), web_cv)
            self.assertIn(str(lef_v1.parent.parent), web_cv)
            self.assertIn(str(lef_v2), web_cv)
            self.assertIn(str(lef_v1), web_cv)

            # 2) /api/v1/check/files exposes baseline_raw_path & target_raw_path
            api_files = client.get('/api/v1/check/files', query_string={'vendor': 'TSMC', 'library': 'DIFF_IP', 'name': chk_name}).get_json()
            lef_row = next(r for r in api_files['rows'] if r['view'] == 'LEF')
            self.assertEqual(lef_row['baseline_raw_path'], str(lef_v1))
            self.assertEqual(lef_row['target_raw_path'], str(lef_v2))

            # 3) facts_compare page renders double-check card with both absolute paths & gvim -d command
            cmp_html = client.get('/path/facts/compare', query_string={
                'vendor': 'TSMC', 'library': 'DIFF_IP', 'check': chk_name,
                'old': lef_row['compare_old'], 'new': lef_row['compare_new'],
            }).get_data(as_text=True)
            self.assertIn('id="compare-raw-doublecheck"', cmp_html)
            self.assertIn(f"gvim -d '{lef_v1}' '{lef_v2}'", cmp_html)

            # 4) Offline HTML embeds RAW dir bar, gvim -d, and copyDiff buttons
            off_html = Path(r2['html']).read_text(encoding='utf-8')
            self.assertIn('id="sec-raw-dirs"', off_html)
            self.assertIn('var _DIFF_CMD="gvim -d";', off_html)
            self.assertIn(str(lef_v1), off_html)
            self.assertIn(str(lef_v2), off_html)

            # 5) Excel 02-文件版本矩阵 & 03-对象与接口差异 contain BOTH baseline & target RAW absolute paths
            wb = openpyxl.load_workbook(r2['excel'], data_only=True)
            sh2_txt = '\n'.join(str(v) for row in wb['02-文件版本矩阵'].iter_rows(values_only=True) for v in row if v is not None)
            self.assertIn('基线 RAW 绝对路径', sh2_txt)
            self.assertIn(str(lef_v1), sh2_txt)
            self.assertIn(str(lef_v2), sh2_txt)
            sh3_txt = '\n'.join(str(v) for row in wb['03-对象与接口差异'].iter_rows(values_only=True) for v in row if v is not None)
            self.assertIn('基线 RAW 绝对路径', sh3_txt)
            self.assertIn(str(lef_v1), sh3_txt)
            self.assertIn(str(lef_v2), sh3_txt)

    def test_stratified_lef_liberty_sampling_pin_reconcile_and_global_corner_rules(self):
        from ai_lib_qor.application.minimal_checks import run_revision
        from ai_lib_qor.application.path_config import (
            DEFAULT_LIBERTY_PARSE_FILTER,
            save_corner_table_config,
            select_liberty_files,
            update_library_config,
        )
        from ai_lib_qor.application.path_query import check_tooling_status
        from ai_lib_qor.application.path_refresh import refresh_all
        from ai_lib_qor.workbench.path_app import create_path_app

        # 1) Pure unit verification: 8 LEF subdirs (> max_selected=6) -> Stage 1 auto-covers ALL 8 LEF subdirs
        subdirs = ['1.00a_pre3', '1.04a', 'ssf4x_x4ns', 'synopsys', '_merged', '2.00a', '2.01a', '2.02a']
        lef_paths_8 = [f'{sd}/lef/phy_{i}.lef' for i, sd in enumerate(subdirs)]
        lib_paths_80 = [
            f'{sd}/timing/phy_{i}_{c}.lib'
            for i, sd in enumerate(subdirs)
            for c in ('tt_0p75v_25c', 'ss_0p675v_125c', 'ff_0p825v_m40c', 'ss_0p675v_m40c', 'ff_0p825v_125c',
                      'tt_0p75v_85c', 'ss_0p675v_0c', 'ff_0p825v_0c', 'ss_0p72v_125c', 'ff_0p88v_m40c')
        ]
        sel8 = select_liberty_files(lib_paths_80, DEFAULT_LIBERTY_PARSE_FILTER, lef_paths=lef_paths_8)
        self.assertTrue(sel8['applied'])
        self.assertEqual(sel8['lef_context_total'], 8)
        self.assertEqual(sel8['lef_context_covered'], 8)
        self.assertEqual(sel8['selected_count'], 8)
        for sd in subdirs:
            self.assertTrue(any(p.startswith(f'{sd}/') for p in sel8['selected']), msg=f'Missing subdir {sd}')

        # 2) End-to-end PCIE multi-subdir check: all 5 LEF subdirs get Liberty pin-checked,
        #    Pin reconciliation ledger discloses signal + PG + internal counts,
        #    sampling wording is neutral (no false warn KPI), and corner_acceptance supports match_ip_type & default_groups
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()

            def _lef_with_pg(macro: str) -> str:
                return '\n'.join([
                    'VERSION 5.8 ;',
                    f'MACRO {macro}',
                    '  SIZE 100 BY 50 ;',
                    '  PIN CLK', '    DIRECTION INPUT ;', '    USE SIGNAL ;', '  END CLK',
                    '  PIN DOUT', '    DIRECTION OUTPUT ;', '    USE SIGNAL ;', '  END DOUT',
                    '  PIN PAD_IO', '    DIRECTION INOUT ;', '    USE SIGNAL ;', '  END PAD_IO',
                    '  PIN VDD', '    DIRECTION INOUT ;', '    USE POWER ;', '  END VDD',
                    '  PIN VSS', '    DIRECTION INOUT ;', '    USE GROUND ;', '  END VSS',
                    f'END {macro}',
                    'END LIBRARY',
                ])

            def _lib_with_internal(cell: str) -> str:
                return (
                    f'library(t){{cell({cell}){{'
                    'pin(CLK){direction:input;}'
                    'pin(DOUT){direction:output;}'
                    'pin(PAD_IO){direction:inout;}'
                    'pin(INT_NODE){direction:internal;}'
                    '}}'
                )

            pcie_dirs = ['1.00a_pre3', '1.04a', 'ssf4x_x4ns', 'synopsys', '_merged']
            for idx, sd in enumerate(pcie_dirs):
                mname = f'PCIE_BLK_{idx}'
                _write(raw / f'Vendor_A/PCIE/20261101_v1/{sd}/lef/{mname}.lef', _lef_with_pg(mname))
                for corner in ('tt_0p75v_25c', 'ss_0p675v_125c', 'ff_0p825v_m40c', 'ss_0p675v_0c'):
                    _write(raw / f'Vendor_A/PCIE/20261101_v1/{sd}/timing/{mname}_{corner}.lib', _lib_with_internal(mname))

            _write(work / 'path_sources.json', json.dumps({'raw_root': str(raw), 'update_formal': False}))
            refresh_all(work)
            update_library_config(work, 'Vendor_A', 'PCIE', {'ip_type': 'PCIE'})

            # Configure corner_acceptance.json with match_ip_type='PCIE' (no manual per-library rule needed!)
            save_corner_table_config(work, {
                'schema_version': 'corner_acceptance.v1',
                'groups': {
                    'PHY_SOC_XCORE_G1': ['tt+25c', 'ss+125c', 'ff+m40c'],
                    'STD_BASE': ['tt+25c'],
                },
                'ip_groups': {},
                'ip_rules': [
                    {'match_ip_type': 'PCIE', 'groups': ['PHY_SOC_XCORE_G1'], 'note': 'All PCIE IPs'},
                ],
                'default_groups': ['STD_BASE'],
            })

            res = run_revision(work, 'Vendor_A', 'PCIE', 'rev_0001', render=True)
            doc = json.loads(Path(res['check']).read_text(encoding='utf-8'))

            # Tooling status MUST be CURRENT (not false STALE_TOOLING!)
            tst = check_tooling_status(doc, work=work)
            self.assertEqual(tst['status'], 'CURRENT', msg=tst)

            # All 5 LEF subdirs matched & passed LEF_LIBERTY_PIN_MATCH with full Pin reconciliation breakdown!
            pin_chks = [c for c in doc['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            self.assertEqual(len(pin_chks), 6)  # 5 LEF subdirs (Stage 1) + 1 extra round-robin slot (Stage 2) = 6
            self.assertTrue(all(c['result'] == 'PASS' for c in pin_chks), msg=pin_chks)
            covered_lefs = {c['scope_file_keys'][0] for c in pin_chks}
            self.assertEqual(len(covered_lefs), 5)
            sample_detail = pin_chks[0]['detail']
            self.assertIn('共 3 个信号 Pin（INPUT 1 / OUTPUT 1 / INOUT 1）', sample_detail)
            self.assertIn('LEF 另含 PG Pin 2 个（LEF 总 Pin 5）', sample_detail)
            self.assertIn('已按 Liberty 规范跳过 1 个 internal 内部节点（Liberty 含 internal 共 4）', sample_detail)

            # Corner coverage matched via match_ip_type='PCIE' -> PASS!
            cc_chks = [c for c in doc['checks'] if c['check_id'] == 'LIBERTY_CORNER_COVERAGE']
            self.assertEqual(len(cc_chks), 1)
            self.assertEqual(cc_chks[0]['result'], 'PASS')
            self.assertIn('PHY_SOC_XCORE_G1', cc_chks[0]['detail'])

            # Web check view renders neutral sampling strip (not amber warn KPI!)
            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()
            web_cv = client.get('/path/check/view', query_string={
                'vendor': 'Vendor_A', 'library': 'PCIE', 'name': Path(res['check']).name,
            }).get_data(as_text=True)
            self.assertIn('boundary-strip-neutral', web_cv)
            self.assertIn('覆盖 5/5 个 LEF 目录', web_cv)
            self.assertIn('策略抽样跳过 14', web_cv)
            # Offline HTML also carries neutral sampling explanation
            off_html = Path(res['html']).read_text(encoding='utf-8')
            self.assertIn('属预期抽样策略，非漏查风险', off_html)
            self.assertIn('覆盖 5/5 个 LEF 目录', off_html)

            # Excel report aligns Pin count (excludes Liberty internal), neutral sampling & RAW primary dir!
            wb_f = openpyxl.load_workbook(res['excel'], data_only=False)
            wb_v = openpyxl.load_workbook(res['excel'], data_only=True)
            sh0_txt = '\n'.join(str(v) for row in wb_v['00-决策概览'].iter_rows(values_only=True) for v in row if v is not None)
            self.assertIn('目标 RAW 主目录', sh0_txt)
            self.assertIn(str(raw / 'Vendor_A/PCIE/20261101_v1'), sh0_txt)
            self.assertIn('Liberty 抽样策略', sh0_txt)
            self.assertIn('已抽样解析 6 / 20 份（覆盖 5/5 个 LEF 目录）', sh0_txt)
            self.assertIn('策略跳过 / 暂不支持', sh0_txt)
            self.assertIn('14 / 0', sh0_txt)

            sh6_headers = [c for c in next(wb_v['06-Liberty单元明细'].iter_rows(min_row=5, max_row=5, values_only=True)) if c is not None]
            self.assertEqual(sh6_headers[-2:], ['INTERNAL 跳过', '共享池证据'])
            self.assertIn('SUBTOTAL(109,K6:', str(wb_f['06-Liberty单元明细']['K4'].value))
            sh6_rows = list(wb_v['06-Liberty单元明细'].iter_rows(min_row=6, values_only=True))
            self.assertEqual(len(sh6_rows), 6)
            for row6 in sh6_rows:
                # 3 signal pins (excluding 1 internal pin) -> matches LEF 3=3!
                self.assertEqual(row6[4], 3)
                self.assertEqual(row6[5], '一致 (3=3)')
                self.assertEqual(row6[9], 0)   # 其他方向 = 0 (internal NOT mixed into 其他方向)
                self.assertEqual(row6[10], 1)  # INTERNAL 跳过 = 1

            # Macro summary also excludes Liberty internal pins from lib_pin_count
            from ai_lib_qor.reporting._report_enrichment import build_macro_summary_for_check
            msum = build_macro_summary_for_check(work / 'libraries/Vendor_A/PCIE', doc)
            self.assertTrue(msum['has_macros'])
            for mrow in msum['rows']:
                self.assertEqual(mrow['sig_total'], 3)
                self.assertEqual(mrow['lib_pin_count'], 3)
                self.assertEqual(mrow['lib_internal_count'], 1)


if __name__ == '__main__':
    unittest.main()
