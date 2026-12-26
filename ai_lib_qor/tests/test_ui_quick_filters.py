from datetime import date, timedelta
import json
import tempfile
import unittest
from pathlib import Path

from ai_lib_qor.application.minimal_checks import run_revision
from ai_lib_qor.application.path_query import query_file_index
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.workbench.path_app import create_path_app


class UiQuickFiltersP0P2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.raw = root / 'raw'
        self.nl = root / 'NL1'
        self.nl.mkdir()
        self.work = root / 'work'

        lef_v1 = (
            'MACRO CELL_A\n'
            ' SIZE 2 BY 3 ;\n'
            ' PIN A\n  DIRECTION INPUT ;\n  USE SIGNAL ;\n END A\n'
            ' PIN VDD\n  DIRECTION INOUT ;\n  USE POWER ;\n END VDD\n'
            'END CELL_A\n'
            'MACRO CELL_B\n'
            ' SIZE 5 BY 5 ;\n'
            ' PIN Y\n  DIRECTION OUTPUT ;\n  USE SIGNAL ;\n END Y\n'
            'END CELL_B\n'
        )
        lef_v2 = (
            'MACRO CELL_A\n'
            ' SIZE 4 BY 3 ;\n'
            ' PIN A\n  DIRECTION OUTPUT ;\n  USE CLOCK ;\n END A\n'
            ' PIN VDD\n  DIRECTION INOUT ;\n  USE POWER ;\n END VDD\n'
            'END CELL_A\n'
            'MACRO CELL_B\n'
            ' SIZE 5 BY 5 ;\n'
            ' PIN Y\n  DIRECTION OUTPUT ;\n  USE CLOCK ;\n END Y\n'
            'END CELL_B\n'
        )
        lib_ss = 'library(ss_corner) { cell(CELL_A) { pin(A) { direction : input; } } }\n'
        lib_tt = 'library(tt_corner) { cell(CELL_A) { pin(A) { direction : input; } } }\n'

        # Library 1: V1/PHY_COMBO (multi-track with DDR5_PHY & PCIE5_PHY)
        today = date.today()
        d1 = (today - timedelta(days=4)).strftime('%Y%m%d')
        d2 = (today - timedelta(days=2)).strftime('%Y%m%d')
        d3 = (today - timedelta(days=1)).strftime('%Y%m%d')
        d_sram = (today - timedelta(days=3)).strftime('%Y%m%d')
        v1 = f'{d1}_ddr5_phy_r1'
        v2 = f'{d2}_ddr5_phy_r2'
        v3 = f'{d3}_pcie5_phy_r1'
        for ver, lef_txt in ((v1, lef_v1), (v2, lef_v2)):
            lp = self.raw / 'V1/PHY_COMBO' / ver / 'LEF/ddr5_phy.lef'
            lp.parent.mkdir(parents=True, exist_ok=True)
            lp.write_text(lef_txt, encoding='utf-8')
            for lname, ltxt in (('ddr5_phy_ss_125c.lib', lib_ss), ('ddr5_phy_tt_25c.lib', lib_tt)):
                bp = self.raw / 'V1/PHY_COMBO' / ver / 'LIB' / lname
                bp.parent.mkdir(parents=True, exist_ok=True)
                bp.write_text(ltxt, encoding='utf-8')
            if ver == v1:
                (self.nl / 'ddr5_phy.lef').symlink_to(lp)

        p3 = self.raw / 'V1/PHY_COMBO' / v3 / 'LEF/pcie5_phy.lef'
        p3.parent.mkdir(parents=True, exist_ok=True)
        p3.write_text(lef_v1, encoding='utf-8')
        (self.nl / 'pcie5_phy.lef').symlink_to(p3)

        # Library 2: V2/SRAM_STD (single-track for vendor/IP-type chips)
        s1 = self.raw / f'V2/SRAM_STD/{d_sram}_sram_r1/LEF/sram.lef'
        s1.parent.mkdir(parents=True, exist_ok=True)
        s1.write_text(lef_v1, encoding='utf-8')
        (self.nl / 'sram.lef').symlink_to(s1)

        self.work.mkdir(parents=True, exist_ok=True)
        (self.work / 'path_sources.json').write_text(
            json.dumps({
                'raw_root': str(self.raw),
                'nl_root': str(self.nl),
                'nl_version': 'NL1',
                'update_raw': True,
                'update_formal': True,
                'update_index': True,
                'auto_effective': True,
                'libraries': {
                    'V1': {'PHY_COMBO': {'ip_type': 'PHY', 'ip_list': ['DDR5_PHY', 'PCIE5_PHY'], 'effective_scope': 'technical_only'}},
                    'V2': {'SRAM_STD': {'ip_type': 'SRAM'}},
                },
            }, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )
        refresh_all(self.work)
        self.chk = run_revision(
            self.work, 'V1', 'PHY_COMBO', 'rev_0002',
            baseline='rev_0001', business_ip='DDR5_PHY', render=False,
        )
        self.check_name = Path(self.chk['check']).name

        self.app = create_path_app(self.work)
        self.addCleanup(self.app.extensions['jobs'].shutdown, wait=True)
        self.client = self.app.test_client()

    def test_p0_organizer_file_index_json_inventory_and_catalog_controls(self):
        # 1. File Index facet_counts + adoption seg + View & Formal chips
        idx_data = query_file_index(self.work, 'V1', 'PHY_COMBO', business_ip='DDR5_PHY')
        self.assertIn('facet_counts', idx_data)
        self.assertGreaterEqual(idx_data['facet_counts']['adoption']['adopted'], 1)
        self.assertIn('LEF', idx_data['facet_counts']['views'])

        r_idx = self.client.get('/path/index', query_string={'vendor': 'V1', 'library': 'PHY_COMBO', 'ip': 'DDR5_PHY'})
        self.assertEqual(r_idx.status_code, 200)
        h_idx = r_idx.get_data(as_text=True)
        self.assertIn('按有效版纳入状态筛选', h_idx)
        self.assertIn('按 View 快捷切换', h_idx)
        self.assertIn('按 Formal 关系快捷切换', h_idx)
        self.assertNotIn('<select name="adoption"', h_idx)

        # 2. Library page: Organizer filter bar + clickable JSON summary pills + JSON layer/status segs
        r_lib = self.client.get('/path/library', query_string={'vendor': 'V1', 'library': 'PHY_COMBO', 'ip': 'DDR5_PHY'})
        self.assertEqual(r_lib.status_code, 200)
        h_lib = r_lib.get_data(as_text=True)
        self.assertIn('id="org-scope-seg"', h_lib)
        self.assertIn('id="org-view-chips"', h_lib)
        self.assertIn('id="org-filter-reset"', h_lib)
        self.assertIn('class="summary-pill-btn', h_lib)
        self.assertNotIn('<select name="json_layer"', h_lib)
        self.assertNotIn('<select name="json_status"', h_lib)

        # 3. Overview Catalog: result seg + object-type seg + change-kind select + vendor chips + reset
        r_ov = self.client.get('/', query_string={'view': 'catalog'})
        self.assertEqual(r_ov.status_code, 200)
        h_ov = r_ov.get_data(as_text=True)
        self.assertIn('id="cat-result-seg"', h_ov)
        self.assertIn('id="cat-object-type-seg"', h_ov)
        self.assertIn('<select id="cat-change-kind"', h_ov)
        self.assertIn('id="cat-vendor-chips"', h_ov)
        self.assertIn('id="cat-reset-btn"', h_ov)

        # 4. JSON summary "共 N 项" pill clears both json_layer and json_status; CSS enforces [hidden]
        r_json = self.client.get('/', query_string={'view': 'json', 'json_layer': 'L1'})
        self.assertEqual(r_json.status_code, 200)
        h_json = r_json.get_data(as_text=True)
        self.assertIn('json_layer=&amp;json_status=', h_json)
        r_css = self.client.get('/static/path_workbench.css')
        self.assertEqual(r_css.status_code, 200)
        self.assertIn('[hidden]{display:none !important}', r_css.get_data(as_text=True))
        r_css.close()

    def test_p1_p2_library_overview_check_view_and_facts_controls(self):
        # 1. Overview Activity, Sync History, Libraries
        r_ov = self.client.get('/')
        self.assertEqual(r_ov.status_code, 200)
        h_ov = r_ov.get_data(as_text=True)
        self.assertIn('id="raw-act-reset"', h_ov)
        self.assertIn('id="nl-act-reset"', h_ov)
        self.assertIn('id="sync-runs-layer-seg"', h_ov)
        self.assertIn('id="sync-runs-status-chips"', h_ov)
        self.assertIn('id="sync-runs-reset"', h_ov)
        self.assertIn('id="lib-vendor-chips"', h_ov)
        self.assertIn('id="lib-iptype-chips"', h_ov)
        self.assertIn('id="lib-trait-chips"', h_ov)
        self.assertIn('id="lib-filter-reset"', h_ov)

        # 2. Library Members, All-IP, History Artifacts, EDA Script Export Modal
        r_lib = self.client.get('/path/library', query_string={
            'vendor': 'V1', 'library': 'PHY_COMBO', 'ip': 'DDR5_PHY',
            'revision': 'rev_0002', 'baseline': 'rev_0001',
        })
        self.assertEqual(r_lib.status_code, 200)
        h_lib = r_lib.get_data(as_text=True)
        self.assertIn('id="member-view-chips"', h_lib)
        self.assertIn('id="member-filter-count"', h_lib)
        self.assertIn('id="member-filter-reset"', h_lib)
        self.assertIn('id="all-ips-acc-chips"', h_lib)
        self.assertIn('id="all-ips-reset"', h_lib)
        self.assertIn('id="art-quality-seg"', h_lib)
        self.assertIn('id="art-search-input"', h_lib)
        self.assertIn('id="art-filter-reset"', h_lib)
        self.assertIn("setScriptSelMode('db','checked'", h_lib)
        self.assertIn("toggleScriptCorner('lib','ss'", h_lib)

        # 3. Check View: clickable View coverage cards + View chips + Object Changes toolbar
        r_cv = self.client.get('/path/check/view', query_string={
            'vendor': 'V1', 'library': 'PHY_COMBO', 'name': self.check_name,
        })
        self.assertEqual(r_cv.status_code, 200)
        h_cv = r_cv.get_data(as_text=True)
        self.assertIn('class="view-cov-card is-clickable"', h_cv)
        self.assertIn('<button type="button" class="view-cov-card is-clickable"', h_cv)
        self.assertIn('toggleCvViewCard(', h_cv)
        self.assertIn('id="cv-view-chips"', h_cv)
        self.assertIn('id="cv-filter-reset"', h_cv)
        self.assertIn('id="cv-changes-table"', h_cv)
        self.assertIn('id="cv-ch-q"', h_cv)

        # 4. Facts View & Compare: direction seg + use chips + size-diff toggle + USE_CHANGED
        chk_doc = json.loads(Path(self.chk['check']).read_text(encoding='utf-8'))
        lef_refs = [k for k, v in (chk_doc.get('facts_evidence') or {}).items() if v.get('view') == 'LEF']
        self.assertGreaterEqual(len(lef_refs), 2)
        r_fv = self.client.get('/path/facts/view', query_string={
            'vendor': 'V1', 'library': 'PHY_COMBO', 'check': self.check_name, 'ref': lef_refs[0],
        })
        self.assertEqual(r_fv.status_code, 200)
        h_fv = r_fv.get_data(as_text=True)
        self.assertIn('按 Pin 方向切换', h_fv)
        self.assertIn('按 Pin 用途切换', h_fv)
        self.assertNotIn('<select name="direction"', h_fv)

        from ai_lib_qor.reporting.qor_views import build_check_view
        cv_data = build_check_view(self.work, 'V1', 'PHY_COMBO', self.check_name)
        fc = next(x for x in cv_data['file_rows'] if x.get('view') == 'LEF' and x.get('compare_old') and x.get('compare_new'))
        r_fc = self.client.get('/path/facts/compare', query_string={
            'vendor': 'V1', 'library': 'PHY_COMBO', 'check': self.check_name,
            'old': fc['compare_old'], 'new': fc['compare_new'], 'status': 'all',
        })
        self.assertEqual(r_fc.status_code, 200)
        h_fc = r_fc.get_data(as_text=True)
        self.assertIn('id="size-diff-seg"', h_fc)
        self.assertIn('用途变化', h_fc)

    def test_help_page_flowcharts_glossary_actions_and_consistent_entry(self):
        # Consistent topbar + sidebar Help entry on Overview, Library, File Index & Help itself
        for path, qs in (
            ('/', {}),
            ('/path/library', {'vendor': 'V1', 'library': 'PHY_COMBO', 'ip': 'DDR5_PHY'}),
            ('/path/index', {'vendor': 'V1', 'library': 'PHY_COMBO', 'ip': 'DDR5_PHY'}),
            ('/path/help', {}),
        ):
            resp = self.client.get(path, query_string=qs)
            self.assertEqual(resp.status_code, 200)
            html = resp.get_data(as_text=True)
            self.assertIn('href="/path/help"', html)
            self.assertIn('topbar-help-link', html)

        # Help page content: 2 SVG flowcharts, glossary & operation button filters, zero RAW scan
        r_help = self.client.get('/path/help')
        self.assertEqual(r_help.status_code, 200)
        h = r_help.get_data(as_text=True)
        self.assertIn('id="svg-flow1-title"', h)
        self.assertIn('id="svg-flow2-title"', h)
        self.assertIn('id="help-glossary-seg"', h)
        self.assertIn('id="help-glossary-search"', h)
        self.assertIn('id="help-act-page-seg"', h)
        self.assertIn('id="help-act-level-chips"', h)
        self.assertIn('id="help-act-search"', h)
        self.assertIn('EXCLUSIVE', h)
        self.assertIn('SHARED', h)
        self.assertIn('按文件上一交付', h)
        self.assertIn('无损归档旧版并重建', h)
        self.assertIn('切勿整目录清理', h)

    def test_scalable_sidebar_filters_medium_grouped_and_large_vendor_directory(self):
        # 1. Small workspace (2 libraries, 2 vendors, 2 ip_types): sidebar has search + vendor select + ip_type select
        r_small = self.client.get('/')
        self.assertEqual(r_small.status_code, 200)
        h_small = r_small.get_data(as_text=True)
        self.assertIn('id="sidebar-lib-filter"', h_small)
        self.assertIn('id="sidebar-vendor-select"', h_small)
        self.assertIn('id="sidebar-iptype-select"', h_small)

        # /api/v1/libraries supports vendor + ip_type + q filters
        api_v1 = self.client.get('/api/v1/libraries', query_string={'vendor': 'V1', 'ip_type': 'PHY'})
        self.assertEqual(api_v1.status_code, 200)
        d1 = api_v1.get_json()
        self.assertEqual(d1['matched'], 1)
        self.assertEqual(d1['items'][0]['library'], 'PHY_COMBO')

        # 2. Medium workspace (12 libraries across 3 vendors): grouped into collapsible <details class="sidebar-vendor-folder">
        with tempfile.TemporaryDirectory() as td_med:
            w_med = Path(td_med) / 'work'
            for vi in range(1, 4):
                for li in range(1, 5):
                    (w_med / 'libraries' / f'V{vi}' / f'LIB_{vi}_{li}').mkdir(parents=True, exist_ok=True)
            app_med = create_path_app(w_med)
            self.addCleanup(app_med.extensions['jobs'].shutdown, wait=True)
            h_med = app_med.test_client().get('/').get_data(as_text=True)
            self.assertIn('id="sidebar-grouped-list"', h_med)
            self.assertIn('class="sidebar-vendor-folder"', h_med)
            self.assertIn('id="sidebar-vendor-select"', h_med)

        # 3. Large workspace (10 vendors x 6 libs = 60 libraries > 50): compact Vendor Directory (NEVER flat-dumps 60 rows!)
        with tempfile.TemporaryDirectory() as td_big:
            w_big = Path(td_big) / 'work'
            libs_cfg = {}
            for vi in range(1, 11):
                vname = f'VENDOR_{vi:02d}'
                libs_cfg[vname] = {}
                for li in range(1, 7):
                    lname = f'IP_LIB_{vi:02d}_{li:02d}'
                    (w_big / 'libraries' / vname / lname).mkdir(parents=True, exist_ok=True)
                    libs_cfg[vname][lname] = {'ip_type': 'PHY' if li % 2 else 'SRAM'}
            (w_big / 'path_sources.json').write_text(
                json.dumps({'libraries': libs_cfg}, ensure_ascii=False),
                encoding='utf-8',
            )
            app_big = create_path_app(w_big)
            self.addCleanup(app_big.extensions['jobs'].shutdown, wait=True)
            c_big = app_big.test_client()
            h_big = c_big.get('/').get_data(as_text=True)
            self.assertIn('id="sidebar-vendor-dir"', h_big)
            self.assertIn('共 10 个供应商 · 点击按供应商展开', h_big)
            self.assertIn('id="sidebar-vendor-select"', h_big)
            self.assertIn('id="sidebar-iptype-select"', h_big)
            self.assertNotIn('IP_LIB_05_03', h_big.split('id="sidebar-vendor-dir"', 1)[1].split('id="sidebar-lib-list"', 1)[0])

            # Remote API filters 60 libraries cleanly by vendor + ip_type
            res_big = c_big.get('/api/v1/libraries', query_string={'vendor': 'VENDOR_05', 'ip_type': 'PHY'}).get_json()
            self.assertEqual(res_big['total'], 60)
            self.assertEqual(res_big['matched'], 3)
            self.assertTrue(all(x['vendor'] == 'VENDOR_05' and x['ip_type'] == 'PHY' for x in res_big['items']))


if __name__ == '__main__':
    unittest.main()
