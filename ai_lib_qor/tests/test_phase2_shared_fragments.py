"""Phase 2 regression tests: Layer-5 shared web_assets, web_fragments, ChoiceLoader, and opt-in ?include_html=1."""
import json
from pathlib import Path
import tempfile
import unittest

from ai_lib_qor.application.minimal_checks import run_revision
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.checks.path_plugins import evaluate_check_verdict
from ai_lib_qor.reporting._portal_templates import render_portal_detail_html, render_portal_index_html
from ai_lib_qor.reporting.fragment_env import load_shared_css, render_fragment
from ai_lib_qor.reporting.html_report import render_check_html_report
from ai_lib_qor.workbench.path_app import create_path_app


class Phase2SharedFragmentsTests(unittest.TestCase):
    def test_shared_css_tokens_unify_teal_palette_across_portal_and_offline(self):
        tokens = str(load_shared_css('tokens.css'))
        self.assertIn('--accent:#0d5659', tokens)
        self.assertIn('--ok:var(--green)', tokens)

        portal_idx = render_portal_index_html({
            'work_name': 'demo',
            'generated_at': '2026-12-09 00:00:00',
            'totals': {'libraries': 1, 'tracks': 1},
            'tracks': [],
            'formal': {'has_formal': False},
        })
        self.assertIn('--accent:#0d5659', portal_idx)
        self.assertNotIn('#2563eb', portal_idx)
        self.assertNotIn('fetch(', portal_idx)
        self.assertNotIn('<link rel="stylesheet"', portal_idx)

        portal_det = render_portal_detail_html({
            'vendor': 'V',
            'library': 'L',
            'latest_revision': 'rev_0001',
            'check_items': [],
            'members': [],
            'revisions': [],
        })
        self.assertIn('--accent:#0d5659', portal_det)
        self.assertNotIn('fetch(', portal_det)

    def test_offline_report_supports_l2_extra_panels_slot(self):
        rep = {
            'vendor': 'V', 'library': 'L', 'revision': 'rev_0001', 'baseline': None,
            'run_at': '2026-12-09T00:00:00Z', 'state': 'SUCCEEDED', 'note': 'ok',
            'files': [], 'checks': [], 'comparisons': [], 'partial_comparisons': [],
            'changes': [], 'summary': {'failed_checks': 0, 'inconclusive_checks': 0, 'failed_files': 0},
            'tooling': {'plugins': []},
        }
        html = render_check_html_report({
            'vendor': 'V', 'library': 'L', 'business_ip': None, 'ip_type': None,
            'check_name': 'check_L_rev_0001_20261209.json', 'report': rep,
            'quality': evaluate_check_verdict(rep), 'checks': [], 'file_rows': [],
            'comparisons': [], 'partial_comparisons': [], 'changes': [],
            'view_coverage': [], 'parse_counts': {}, 'source_counts': {}, 'content_counts': {},
            'views_present': [], 'tooling': rep['tooling'],
            'tooling_status': {'status': 'CURRENT', 'is_stale': False, 'reasons': []},
            'acceptance': None, 'excel_name': None, 'excel_cached': False,
            'extra_panels': ['<div class="card" id="sec-signoff-demo">Sign-off Checklist Slot</div>'],
        })
        self.assertIn('id="sec-signoff-demo"', html)
        self.assertIn('--accent:#0d5659', html)
        self.assertNotIn('<link rel="stylesheet"', html)

    def test_workbench_shared_assets_and_opt_in_include_html_apis(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = root / 'raw'
            work = root / 'work'
            v1 = raw / 'V1' / 'LIB1' / '20261201_v1'
            (v1 / 'LEF').mkdir(parents=True)
            (v1 / 'LIB').mkdir(parents=True)
            (v1 / 'LEF' / 'm1.lef').write_text(
                'VERSION 5.8 ;\nUNITS DATABASE MICRONS 1000 ; END UNITS\n'
                'MACRO M1\n  SIZE 10.0 BY 20.0 ;\n  PIN A\n    DIRECTION INPUT ;\n  END A\nEND M1\nEND LIBRARY\n',
                encoding='utf-8',
            )
            (v1 / 'LIB' / 'm1_tt_0p8v_25c_cworst_CCworst_T.lib').write_text(
                'library(m1_tt) {\n  operating_conditions(tt) { process : 1.0; voltage : 0.8; temperature : 25; }\n'
                '  cell(M1) {\n    pin(A) { direction : input; }\n  }\n}\n',
                encoding='utf-8',
            )
            work.mkdir()
            (work / 'path_sources.json').write_text(json.dumps({
                'schema_version': 'path_sources.v1',
                'raw_root': str(raw),
            }), encoding='utf-8')
            refresh_all(work)
            chk = run_revision(work, 'V1', 'LIB1', 'rev_0001', render=False)
            chk_name = Path(chk['check']).name

            app = create_path_app(work)
            try:
                client = app.test_client()

                # 1. Layer-5 shared CSS served via /shared-assets/
                with client.get('/shared-assets/tokens.css') as r_tok:
                    self.assertEqual(r_tok.status_code, 200)
                    self.assertIn(b'--accent:#0d5659', r_tok.data)
                with client.get('/shared-assets/report_panels.css') as r_pnl:
                    self.assertEqual(r_pnl.status_code, 200)
                    self.assertIn(b'.macro-kpi-strip', r_pnl.data)

                # 2. Default JSON APIs stay 100% backward compatible (no HTML keys unless opted in)
                r_pvt_json = client.get('/api/v1/pvt-inventory?vendor=V1&library=LIB1&page=1&page_size=5')
                self.assertEqual(r_pvt_json.status_code, 200)
                d_pvt_json = r_pvt_json.get_json()
                self.assertNotIn('rows_html', d_pvt_json)

                r_pvt_html = client.get('/api/v1/pvt-inventory?vendor=V1&library=LIB1&page=1&page_size=5&include_html=1')
                self.assertEqual(r_pvt_html.status_code, 200)
                d_pvt_html = r_pvt_html.get_json()
                self.assertIn('rows_html', d_pvt_html)
                self.assertIn('pvt-stem', d_pvt_html['rows_html'])
                self.assertIn('m1_tt_0p8v_25c_cworst_CCworst_T', d_pvt_html['rows_html'])

                r_mac_json = client.get(f'/api/v1/check/macros?vendor=V1&library=LIB1&name={chk_name}')
                self.assertEqual(r_mac_json.status_code, 200)
                self.assertNotIn('body_html', r_mac_json.get_json())

                r_mac_html = client.get(f'/api/v1/check/macros?vendor=V1&library=LIB1&name={chk_name}&include_html=1')
                self.assertEqual(r_mac_html.status_code, 200)
                d_mac_html = r_mac_html.get_json()
                self.assertIn('body_html', d_mac_html)
                self.assertIn('macro-kpi-strip', d_mac_html['body_html'])
                self.assertIn('M1', d_mac_html['body_html'])

                # 3. Direct Layer-5 fragment rendering matches ChoiceLoader SSR
                frag_html = render_fragment(
                    'fragments/pvt_inventory_rows.html',
                    rows=d_pvt_html['rows'],
                    show_ctx=False,
                    emit_filter_attrs=False,
                    offline_mode=False,
                    empty_message='',
                )
                self.assertEqual(frag_html, d_pvt_html['rows_html'])
            finally:
                app.extensions['jobs'].shutdown(wait=True)


if __name__ == '__main__':
    unittest.main()
