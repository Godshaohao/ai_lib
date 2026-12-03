"""Regression tests for 3-mode Check Hub, Macro physical/interface disclosure, section numbering, and sticky jump bar."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ai_lib_qor.application.formal_checks import run_formal_check
from ai_lib_qor.application.minimal_checks import run_revision
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.reporting.check_renderer import render_html_from_check, render_html_from_formal_check
from ai_lib_qor.workbench.path_app import create_path_app


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def _lef_sample(macro_name: str, w: float, h: float) -> str:
    return (
        f'VERSION 5.8 ;\n'
        f'BUSBITCHARS "[]" ;\n'
        f'DIVIDERCHAR "/" ;\n'
        f'UNITS DATABASE MICRONS 1000 ; END UNITS\n'
        f'MACRO {macro_name}\n'
        f'  CLASS BLOCK ;\n'
        f'  SIZE {w} BY {h} ;\n'
        f'  PIN CLK\n'
        f'    DIRECTION INPUT ;\n'
        f'    USE SIGNAL ;\n'
        f'    PORT LAYER M1 ; RECT 0 0 1 1 ; END\n'
        f'  END CLK\n'
        f'  PIN DOUT\n'
        f'    DIRECTION OUTPUT ;\n'
        f'    USE SIGNAL ;\n'
        f'    PORT LAYER M1 ; RECT 2 0 3 1 ; END\n'
        f'  END DOUT\n'
        f'  PIN VDD\n'
        f'    DIRECTION INOUT ;\n'
        f'    USE POWER ;\n'
        f'    PORT LAYER M2 ; RECT 0 2 1 3 ; END\n'
        f'  END VDD\n'
        f'  PIN VSS\n'
        f'    DIRECTION INOUT ;\n'
        f'    USE GROUND ;\n'
        f'    PORT LAYER M2 ; RECT 2 2 3 3 ; END\n'
        f'  END VSS\n'
        f'END {macro_name}\n'
        f'END LIBRARY\n'
    )


def _lib_sample(cell_name: str) -> str:
    return (
        'library(demo_ssgnp0p675v125c_cworst) {\n'
        f'  cell({cell_name}) {{\n'
        '    pin(CLK) { direction : input; }\n'
        '    pin(DOUT) { direction : output; }\n'
        '  }\n'
        '}\n'
    )


class TestCheckHubMacrosAndUi(unittest.TestCase):
    def test_three_mode_hub_macro_api_and_offline_html(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / 'raw'
            formal = root / 'formal'
            work = root / 'work'

            # Delivery 1 -> rev_0001
            d1 = raw / 'V1' / 'SRAM_IP' / '20261101_v1'
            _write_text(d1 / 'lef' / 'sram_macro.lef', _lef_sample('SRAM_SP_1024X32', 120.5, 80.0))
            _write_text(d1 / 'lib' / 'sram_ssgnp0p675v125c_cworst.lib', _lib_sample('SRAM_SP_1024X32'))
            _write_text(d1 / 'db' / 'sram_ssgnp0p675v125c_cworst.db', 'db-placeholder')
            refresh_all(work, raw_root=raw, formal=False)

            # Delivery 2 (updates sram_macro.lef size + adds second macro) + Formal NL symlink -> rev_0002
            d2 = raw / 'V1' / 'SRAM_IP' / '20261115_v2'
            _write_text(d2 / 'lef' / 'sram_macro.lef', _lef_sample('SRAM_SP_1024X32', 124.0, 80.0))
            _write_text(d2 / 'lef' / 'sram_aux.lef', _lef_sample('SRAM_DP_512X16', 64.0, 42.5))
            _write_text(d2 / 'lib' / 'sram_ssgnp0p675v125c_cworst.lib', _lib_sample('SRAM_SP_1024X32'))
            _write_text(d2 / 'db' / 'sram_ssgnp0p675v125c_cworst.db', 'db-placeholder')

            nl_dir = formal / 'NL_202611' / 'V1' / 'SRAM_IP'
            (nl_dir / 'lef').mkdir(parents=True, exist_ok=True)
            (nl_dir / 'lib').mkdir(parents=True, exist_ok=True)
            os.symlink(d2 / 'lef' / 'sram_macro.lef', nl_dir / 'lef' / 'sram_macro.lef')
            os.symlink(d2 / 'lib' / 'sram_ssgnp0p675v125c_cworst.lib', nl_dir / 'lib' / 'sram_ssgnp0p675v125c_cworst.lib')

            refresh_all(work, raw_root=raw, nl_root=formal / 'NL_202611', nl_version='NL_202611')
            chk = run_revision(work, 'V1', 'SRAM_IP', 'rev_0002', baseline='rev_0001')
            fchk = run_formal_check(work, 'V1', 'SRAM_IP', nl_version='NL_202611')

            chk_name = Path(chk['check']).name
            fchk_name = Path(fchk['check']).name

            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()

            # 1) /path/library surfaces all 3 check modes + delivery dual-labeling + Macro card shell + hash-preserving nav + Advisor context
            r_lib = client.get('/path/library?vendor=V1&library=SRAM_IP')
            self.assertEqual(r_lib.status_code, 200)
            lib_html = r_lib.get_data(as_text=True)
            self.assertIn('id="check-subtab-single"', lib_html)
            self.assertIn('id="check-subtab-overall"', lib_html)
            self.assertIn('id="check-subtab-formal"', lib_html)
            self.assertIn('id="check-pane-formal"', lib_html)
            self.assertIn('id="lib-check-history"', lib_html)
            self.assertIn('navigateLibWithHash', lib_html)
            self.assertIn('openAdvisorForCurrentReport()', lib_html)
            self.assertIn(f'"check_name": "{chk_name}"', lib_html)
            self.assertIn('20261115_v2', lib_html)
            self.assertIn('rev_0002', lib_html)
            self.assertIn('NL_202611', lib_html)
            self.assertIn('id="lib-macro-summary-card"', lib_html)
            self.assertIn('class="sec-idx"', lib_html)

            # 1b) Upgraded Agent skills & release comparison tool include change_brief + macro_summary
            from ai_lib_qor.agent.playbooks import list_playbooks
            from ai_lib_qor.agent.tools import get_release_comparison_summary
            sk_names = {s['id'] for s in list_playbooks(work)}
            self.assertTrue({'release-signoff-review', 'qor-diff-impact', 'vendor-issue-brief', 'pvt-corner-audit', 'doc-qa-assistant'}.issubset(sk_names))
            rc_tool = get_release_comparison_summary(work, 'V1', 'SRAM_IP', revision='rev_0002')
            self.assertIsNotNone(rc_tool.get('change_brief'))
            self.assertEqual(rc_tool['change_brief']['counts']['macro_changes'], 1)
            self.assertIsNotNone(rc_tool.get('macro_summary'))
            self.assertEqual(rc_tool['macro_summary']['summary']['macro_count'], 2)

            # 2) /path/check/view surfaces Version Change Brief at top + sticky jump bar + dual delivery label + Macro card
            r_cv = client.get(f'/path/check/view?vendor=V1&library=SRAM_IP&name={chk_name}')
            self.assertEqual(r_cv.status_code, 200)
            cv_html = r_cv.get_data(as_text=True)
            self.assertIn('id="sec-change-brief"', cv_html)
            self.assertIn('本版变化总览', cv_html)
            self.assertIn('120.5 × 80.0 um', cv_html)
            self.assertIn('124.0 × 80.0 um', cv_html)
            self.assertIn('20261101_v1', cv_html)
            self.assertIn('20261115_v2', cv_html)
            self.assertIn('data-sec-jump-bar', cv_html)
            self.assertIn('id="sec-macros"', cv_html)
            self.assertIn('<span class="sec-idx">02</span>', cv_html)
            self.assertIn('<span class="sec-idx">03</span>', cv_html)

            # 3) /api/v1/check/macros returns accurate Macro physical & pin details with ZERO os.walk
            with patch('os.walk', side_effect=AssertionError('不应扫描 RAW')):
                r_mac = client.get(f'/api/v1/check/macros?vendor=V1&library=SRAM_IP&name={chk_name}')
            self.assertEqual(r_mac.status_code, 200)
            mdata = r_mac.get_json()
            self.assertTrue(mdata['has_macros'])
            self.assertEqual(mdata['summary']['macro_count'], 2)
            self.assertEqual(mdata['summary']['with_lef_count'], 2)
            by_name = {r['name']: r for r in mdata['rows']}
            self.assertIn('SRAM_SP_1024X32', by_name)
            m1 = by_name['SRAM_SP_1024X32']
            self.assertEqual(m1['width_um'], 124.0)
            self.assertEqual(m1['height_um'], 80.0)
            self.assertEqual(m1['area_um2'], 9920.0)
            self.assertEqual(m1['sig_in'], 1)
            self.assertEqual(m1['sig_out'], 1)
            self.assertEqual(m1['pg_pins'], ['VDD', 'VSS'])
            self.assertTrue(m1['lib_matched'])
            self.assertIn('LEF', m1['views'])
            self.assertIn('LIBERTY', m1['views'])

            # 4) Formal check view + Formal macro API
            r_fv = client.get(f'/path/formal/check/view?vendor=V1&library=SRAM_IP&name={fchk_name}')
            self.assertEqual(r_fv.status_code, 200)
            fv_html = r_fv.get_data(as_text=True)
            self.assertIn('data-sec-jump-bar', fv_html)
            self.assertIn('id="sec-formal-macros"', fv_html)

            r_fmac = client.get(f'/api/v1/check/macros?vendor=V1&library=SRAM_IP&name={fchk_name}&kind=formal')
            self.assertEqual(r_fmac.status_code, 200)
            fmdata = r_fmac.get_json()
            self.assertEqual(fmdata['summary']['macro_count'], 1)

            # 5) Offline HTML reports contain Version Change Brief + Macro physical summary + jump bar
            off_chk = Path(render_html_from_check(work, 'V1', 'SRAM_IP', chk_name)).read_text(encoding='utf-8')
            self.assertIn('id="sec-change-brief"', off_chk)
            self.assertIn('120.5 × 80.0 um', off_chk)
            self.assertIn('124.0 × 80.0 um', off_chk)
            self.assertIn('id="sec-macros"', off_chk)
            self.assertIn('SRAM_SP_1024X32', off_chk)
            self.assertIn('9920.0', off_chk)
            self.assertIn('class="sec-jump-bar"', off_chk)

            off_fchk = Path(render_html_from_formal_check(work, 'V1', 'SRAM_IP', fchk_name)).read_text(encoding='utf-8')
            self.assertIn('id="sec-macros"', off_fchk)
            self.assertIn('SRAM_SP_1024X32', off_fchk)


if __name__ == '__main__':
    unittest.main()
