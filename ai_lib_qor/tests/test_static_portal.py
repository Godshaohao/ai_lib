"""Tests for incremental static portal (`index.html` + `portal_detail.html` + `portal_search_index.js`),
missing offline HTML/Excel auto-materialization, Formal (NL) tab, portable bundle export,
Web background silent auto-sync, and CLI `export-portal`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
import time
import unittest
from urllib.parse import unquote

from ai_lib_qor.application.formal_checks import run_formal_check
from ai_lib_qor.application.minimal_checks import run_revision
from ai_lib_qor.application.path_acceptance import accept_revision
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.cli import parser as cli_parser
from ai_lib_qor.cli import run as cli_run
from ai_lib_qor.reporting.static_portal import (
    build_static_portal,
    disable_auto_portal_sync,
    portal_sync_status,
    schedule_portal_sync,
)
from ai_lib_qor.workbench.path_app import create_path_app


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def _lef(macro: str, width: float = 100.0) -> str:
    return (
        'VERSION 5.8 ;\n'
        f'MACRO {macro}\n'
        f'  SIZE {width} BY 40 ;\n'
        '  PIN CLK\n'
        '    DIRECTION INPUT ;\n'
        '    USE SIGNAL ;\n'
        '  END CLK\n'
        f'END {macro}\n'
        'END LIBRARY\n'
    )


def _lib(cell: str, voltage: float = 0.75) -> str:
    return (
        'library(t) {\n'
        f'  nom_voltage : {voltage};\n'
        f'  cell({cell}) {{\n'
        '    pin(CLK) { direction : input; }\n'
        '  }\n'
        '}\n'
    )


def _extract_local_hrefs(html_text: str) -> list[str]:
    without_scripts = re.sub(r'<script\b[^>]*>.*?</script>', '', html_text, flags=re.S)
    hrefs = re.findall(r'href="([^"]+)"', without_scripts)
    return [h for h in hrefs if not h.startswith(('http://', 'https://', '#', 'mailto:'))]


class StaticPortalTests(unittest.TestCase):
    def test_in_place_portal_materializes_missing_reports_formal_and_search_index(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = root / 'raw'
            nl = root / 'nl'
            work = root / 'work'

            lef1 = raw / 'snps/dwc_phy/20261101_v1/lef/dwc_phy.lef'
            lib1 = raw / 'snps/dwc_phy/20261101_v1/timing/dwc_phy_ss_0p75v_125c.lib'
            lef2 = raw / 'snps/dwc_phy/20261201_v2/lef/dwc_phy.lef'
            lib2 = raw / 'snps/dwc_phy/20261201_v2/timing/dwc_phy_ss_0p75v_125c.lib'
            _write(lef1, _lef('DWC_PHY_MACRO', 100.0))
            _write(lib1, _lib('DWC_PHY_MACRO', 0.75))
            _write(lef2, _lef('DWC_PHY_MACRO', 105.0))
            _write(lib2, _lib('DWC_PHY_MACRO', 0.80))

            # Add Formal NL symlinks pointing to v1 (so rev_0001=v1 from Formal, rev_0002=v2 from RAW!)
            nl_lib = nl / 'snps/dwc_phy'
            nl_lib.mkdir(parents=True, exist_ok=True)
            os.symlink(lef1, nl_lib / 'dwc_phy.lef')
            os.symlink(lib1, nl_lib / 'dwc_phy_ss_0p75v_125c.lib')

            refresh_all(
                work,
                [str(raw)],
                str(nl),
                nl_version='NL2.0',
                raw=True,
                formal=True,
                auto_effective=True,
                update_index=True,
            )

            # Run checks WITH render=False so companion .html/.xlsx are intentionally MISSING!
            run_revision(work, 'snps', 'dwc_phy', 'rev_0001', render=False)
            run_revision(work, 'snps', 'dwc_phy', 'rev_0002', baseline='rev_0001', render=False)
            run_formal_check(work, 'snps', 'dwc_phy', nl_version='NL2.0', render=False)

            # Build static portal via CLI `export-portal`
            res1 = cli_run(cli_parser().parse_args(['export-portal', '--work', str(work)]))
            self.assertEqual(res1['state'], 'SUCCEEDED')
            self.assertEqual(res1['tracks_total'], 1)
            self.assertEqual(res1['details_rendered'], 1)
            self.assertEqual(res1['details_skipped'], 0)
            self.assertTrue(res1['has_formal'])
            self.assertGreaterEqual(res1['reports_materialized'], 4)  # check html/xlsx + timeline + overview + formal

            index_html = work / 'index.html'
            search_js = work / 'portal_search_index.js'
            detail_html = work / 'libraries/snps/dwc_phy/portal_detail.html'
            self.assertTrue(index_html.is_file())
            self.assertTrue(search_js.is_file())
            self.assertTrue(detail_html.is_file())
            self.assertTrue((work / 'overview.xlsx').is_file())
            self.assertTrue((work / 'formal_catalog.xlsx').is_file())

            # Verify zero fetch() calls in static HTML (100% file:// compatible!)
            idx_text = index_html.read_text(encoding='utf-8')
            det_text = detail_html.read_text(encoding='utf-8')
            self.assertNotIn('fetch(', idx_text)
            self.assertNotIn('fetch(', det_text)
            self.assertIn('portal_search_index.js', idx_text)
            self.assertIn('正式发布区', idx_text)
            self.assertIn('DWC_PHY_MACRO', search_js.read_text(encoding='utf-8'))

            # Verify every embedded link in inline portal-data resolves to a real existing file!
            m = re.search(r'<script type="application/json" id="portal-data">(.+?)</script>', idx_text)
            self.assertIsNotNone(m)
            pdata = json.loads(m.group(1))
            tr0 = pdata['tracks'][0]
            for key in ('detail_href', 'check_html_href', 'check_excel_href', 'timeline_excel_href'):
                self.assertTrue(tr0.get(key), f'Missing {key}')
                target = (work / unquote(tr0[key])).resolve()
                self.assertTrue(target.is_file(), f'Broken link {key} -> {target}')
            # Formal links must also resolve!
            self.assertTrue(pdata['formal']['has_formal'])
            f0 = pdata['formal']['libraries'][0]
            for key in ('formal_html_href', 'formal_excel_href', 'raw_detail_href'):
                self.assertTrue(f0.get(key), f'Missing formal {key}')
                self.assertTrue((work / unquote(f0[key])).resolve().is_file())

            # Verify all local hrefs inside detail.html resolve cleanly (including back link to index.html)!
            for h in _extract_local_hrefs(det_text):
                self.assertTrue((detail_html.parent / unquote(h)).resolve().is_file(), f'Broken detail href: {h}')

            # Verify incremental skip on 2nd run when nothing changed
            res2 = build_static_portal(work, ensure_reports=True)
            self.assertEqual(res2['details_rendered'], 0)
            self.assertEqual(res2['details_skipped'], 1)

            # Verify portable standalone bundle export (`--bundle-out`)
            bundle_dir = root / 'portable_bundle'
            res_b = cli_run(cli_parser().parse_args([
                'export-portal', '--work', str(work), '--bundle-out', str(bundle_dir),
            ]))
            self.assertEqual(res_b['state'], 'SUCCEEDED')
            self.assertTrue((bundle_dir / 'index.html').is_file())
            self.assertTrue((bundle_dir / 'overview.xlsx').is_file())
            self.assertTrue((bundle_dir / 'portal_search_index.js').is_file())
            self.assertTrue((bundle_dir / 'formal_catalog.xlsx').is_file())
            b_idx_text = (bundle_dir / 'index.html').read_text(encoding='utf-8')
            bm = re.search(r'<script type="application/json" id="portal-data">(.+?)</script>', b_idx_text)
            bdata = json.loads(bm.group(1))
            btr = bdata['tracks'][0]
            for key in ('detail_href', 'check_html_href', 'check_excel_href', 'timeline_excel_href'):
                p = (bundle_dir / unquote(btr[key])).resolve()
                self.assertTrue(p.is_file() and p.is_relative_to(bundle_dir.resolve()))

    def test_web_background_auto_sync_and_portal_api(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = root / 'raw'
            work = root / 'work'
            _write(raw / 'v1/liba/20261201_v1/lef/top.lef', _lef('TOP_BLK', 50.0))
            _write(raw / 'v1/liba/20261201_v1/timing/top_tt_0p8v_25c.lib', _lib('TOP_BLK', 0.8))

            refresh_all(work, [str(raw)], None, raw=True, formal=False, auto_effective=True, update_index=True)
            run_revision(work, 'v1', 'liba', 'rev_0001', render=False)

            app = create_path_app(work)
            try:
                client = app.test_client()
                # Trigger a real Web-domain mutation (`accept_revision` -> `notify_library_changed` -> auto portal sync!)
                accept_revision(work, 'v1', 'liba', 'rev_0001', actor='lead', reason='signoff')
                # Re-schedule with short debounce so test completes quickly (< 0.5s)
                schedule_portal_sync(work, 'v1', 'liba', debounce_sec=0.05)

                deadline = time.time() + 10.0
                while time.time() < deadline:
                    if (work / 'index.html').is_file() and not portal_sync_status(work).get('in_progress'):
                        break
                    time.sleep(0.05)

                self.assertTrue((work / 'index.html').is_file())
                st = client.get('/api/v1/portal/status')
                self.assertEqual(st.status_code, 200)
                st_data = st.get_json()
                self.assertTrue(st_data['index_exists'])
                self.assertTrue(st_data['auto_enabled'])

                # Verify POST /api/v1/portal/sync works with CSRF
                home = client.get('/')
                self.assertEqual(home.status_code, 200)
                self.assertIn('静态门户', home.get_data(as_text=True))
                m_csrf = re.search(r'data-csrf="([0-9a-f]+)"', home.get_data(as_text=True))
                self.assertIsNotNone(m_csrf)
                sync_resp = client.post(
                    '/api/v1/portal/sync',
                    json={'ensure_reports': True, 'force': False},
                    headers={'X-CSRF-Token': m_csrf.group(1)},
                )
                self.assertEqual(sync_resp.status_code, 200)
                self.assertEqual(sync_resp.get_json()['state'], 'SUCCEEDED')

                # Verify Web /portal/ route serves index.html, search JS, detail HTML, and rejects non-portal files
                self.assertEqual(client.get('/portal').status_code, 302)
                p_idx = client.get('/portal/')
                self.assertEqual(p_idx.status_code, 200)
                self.assertIn('IP 库质量静态门户', p_idx.get_data(as_text=True))
                p_idx.close()
                p_js = client.get('/portal/portal_search_index.js')
                self.assertEqual(p_js.status_code, 200)
                self.assertIn('__PORTAL_SEARCH_INDEX__', p_js.get_data(as_text=True))
                p_js.close()
                p_det = client.get('/portal/libraries/v1/liba/portal_detail.html')
                self.assertEqual(p_det.status_code, 200)
                p_det.close()
                # Security: config JSON must never be exposed via /portal/
                self.assertEqual(client.get('/portal/path_sources.json').status_code, 404)
                self.assertEqual(client.get('/portal/../etc/passwd').status_code, 400)
            finally:
                disable_auto_portal_sync(work)

    def test_d1_d2_d3_revs_by_ip_mixed_sort_sig_dp_rc_and_pvt_ellipsis(self):
        from ai_lib_qor.application.path_query import PathDataQuery
        from ai_lib_qor.checks.plugins.pvt_inventory import parse_rc_from_filename
        from ai_lib_qor.reporting.html_report import render_check_html_report

        # D2: SigCmaxDP / SigCminDP / SigRCmaxDP / SigRCminDP built-in recognition
        for fname, exp_base, exp_t in (
            ('ip_ss_0p75v_125c_SigCmaxDP.lib', 'cworst', False),
            ('ip_ff_0p88v_m40c_SigCminDP.lib', 'cbest', False),
            ('ip_ss_0p75v_125c_SigRCmaxDP.lib', 'rcworst', False),
            ('ip_ff_0p88v_m40c_SigRCminDP.lib', 'rcbest', False),
            ('ip_ss_0p75v_125c_SigRCmaxDPT.lib', 'rcworst', True),
        ):
            rc = parse_rc_from_filename(fname)
            self.assertEqual(rc.rc_base, exp_base, f'Failed on {fname}')
            self.assertEqual(rc.temp_scaled, exp_t, f'Failed temp_scaled on {fname}')

        # D1: Mixed None + str keys in revs_by_ip must NOT crash list_tracks() with TypeError!
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = root / 'raw'
            work = root / 'work'
            _write(raw / 'v1/mixedlib/20261101_v1/lef/a.lef', _lef('M1', 10.0))
            _write(raw / 'v1/mixedlib/20261101_v1/timing/a_ss_0p75v_125c_SigCmaxDP.lib', _lib('M1', 0.75))
            refresh_all(work, [str(raw)], None, raw=True, formal=False, auto_effective=True, update_index=True)
            # Simulate a multi-track effective JSON alongside an existing single-track effective JSON
            eff_dir = work / 'libraries/v1/mixedlib/effective'
            single_eff = eff_dir / 'effective_mixedlib_001.json'
            data = json.loads(single_eff.read_text(encoding='utf-8'))
            data['business_ip'] = 'ipA'
            data['track_id'] = 'v1/mixedlib::ipA'
            (eff_dir / 'effective_mixedlib__ipA_001.json').write_text(json.dumps(data), encoding='utf-8')
            cfg = {
                'raw_roots': [str(raw)],
                'nl_root': '',
                'nl_version': '',
                'libraries': {'v1': {'mixedlib': {'ip_list': ['ipA']}}},
            }
            (work / 'path_sources.json').write_text(json.dumps(cfg), encoding='utf-8')
            tracks = PathDataQuery(work).list_tracks(vendor='v1', library='mixedlib', include_checks=False)
            self.assertGreaterEqual(len(tracks['tracks']), 1)

        # D3: Offline HTML PVT/RC table uses single-line ellipsis & hover title on path column
        long_path = 'synopsys/very_long_pkg_name_128g_phy_sssf4x/1.05a_pre1/cm/timing/' + ('corner_' * 20) + 'ss_0p75v_125c_SigCmaxDP.lib'
        fake_data = {
            'vendor': 'v1', 'library': 'libx', 'check_name': 'check_libx_rev_0001_20261209.json',
            'report': {'vendor': 'v1', 'library': 'libx', 'revision': 'rev_0001', 'run_id': 'r1', 'run_at': '2026-12-09T00:00:00Z', 'checks': [], 'files': [], 'summary': {}},
            'quality': {'text': '范围通过', 'cls': 'tag-new'},
            'checks': [], 'file_rows': [], 'changes': [], 'partial_comparisons': [],
            'pvt_inventory': {
                'has_timing_views': True,
                'summary': {'total_corners': 1, 'lib_files': 1, 'db_files': 0, 'process_count': 1, 'voltage_count': 1, 'temperature_count': 1, 'rc_base_count': 1, 'rc_count': 1},
                'facets': {'processes': [], 'voltages': [], 'temperatures': [], 'rc_bases': [], 'cc_axes': [], 'rcs': [], 'models': [], 'contexts': []},
                'rows': [{'stem': 'long_stem', 'lib_path': long_path, 'db_path': '', 'process': 'SS', 'voltage': '0.75V', 'temperature': '125C', 'rc': 'cworst', 'rc_base': 'cworst', 'cc_axis': '', 'temp_scaled': False, 'rc_raw': 'SigCmaxDP', 'pair_status': 'LIB_ONLY', 'models': [], 'context': ''}],
            },
        }
        html = render_check_html_report(fake_data)
        self.assertIn('class="mono pvt-col-path"', html)
        self.assertIn('class="sub mono pvt-ellip" title="' + long_path + '"', html)


if __name__ == '__main__':
    unittest.main()
