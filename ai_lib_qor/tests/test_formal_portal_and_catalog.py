"""End-to-end tests for Dual-Plane Formal (NL) Portal, Snapshot Evolution, Cross-Snapshot Diff,
Stage Catalog Excel/Filelist, SQLite Formal Projection, and Staff Agent Tools."""
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
import zipfile

from openpyxl import load_workbook

from ai_lib_qor.agent.tools import run_l1_tool
from ai_lib_qor.application.catalog_projection import catalog_db_path, rebuild_catalog
from ai_lib_qor.application.formal_catalog import (
    build_formal_filelist,
    build_formal_stage_overview,
    build_library_formal_workspace,
    diff_formal_snapshots,
    list_formal_stages,
    list_library_formal_snapshots,
    query_formal_assets,
)
from ai_lib_qor.application.formal_checks import run_formal_check, run_formal_stage_checks
from ai_lib_qor.application.path_acceptance import accept_revision
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.cli import parser as cli_parser, run as cli_run
from ai_lib_qor.reporting.check_renderer import render_excel_from_formal_check
from ai_lib_qor.reporting.formal_excel import render_formal_stage_catalog_excel
from ai_lib_qor.reporting.html_report import render_formal_check_html_report
from ai_lib_qor.reporting.qor_views import build_formal_check_view
from ai_lib_qor.workbench.path_app import create_path_app

_LEF_V1 = 'MACRO SRAM_SP_64X32\n SIZE 10 BY 20 ;\n PIN CLK\n  DIRECTION INPUT ;\n END CLK\nEND SRAM_SP_64X32\n'
_LEF_V2 = 'MACRO SRAM_SP_64X32\n SIZE 12 BY 24 ;\n PIN CLK\n  DIRECTION INPUT ;\n END CLK\n PIN BIST_EN\n  DIRECTION INPUT ;\n END BIST_EN\nEND SRAM_SP_64X32\n'
_LIB_V1 = 'library(demo_ssg) {\n cell(SRAM_SP_64X32) {\n  pin(CLK) { direction : input; }\n }\n}\n'
_LIB_V2 = 'library(demo_ssg) {\n cell(SRAM_SP_64X32) {\n  pin(CLK) { direction : input; }\n  pin(BIST_EN) { direction : input; }\n }\n}\n'


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


class FormalPortalAndCatalogTests(unittest.TestCase):
    def _setup_multi_stage_workspace(self, tmp: Path):
        raw_root = tmp / 'RAW'
        ext_root = tmp / 'OTHER_TEAM_LIBS'
        nl1_root = tmp / 'NL1.0'
        nl2_root = tmp / 'NL2.0'
        work = tmp / 'work'

        # External library file (not under our RAW root)
        ext_lef = _write(ext_root / 'analog_pll' / 'pll_top.lef', 'MACRO PLL_TOP\n SIZE 50 BY 50 ;\nEND PLL_TOP\n')

        # RAW v1
        v1 = raw_root / 'TSMC_N5' / 'SRAM_LIB' / '20261001_v1'
        lef1 = _write(v1 / 'lef' / 'sram_64x32.lef', _LEF_V1)
        lib1 = _write(v1 / 'lib' / 'sram_64x32_ssg_0p675v_m40c_cmax.lib', _LIB_V1)
        db1 = _write(v1 / 'db' / 'sram_64x32_ssg_0p675v_m40c_cmax.db', 'db-v1')

        # Flat NL1.0 snapshot #1 (all symlinks: 3 to RAW + 1 external symlink to other team lib)
        nl1_root.mkdir(parents=True, exist_ok=True)
        os.symlink(lef1, nl1_root / 'sram_64x32.lef')
        os.symlink(lib1, nl1_root / 'sram_64x32_ssg_0p675v_m40c_cmax.lib')
        os.symlink(db1, nl1_root / 'sram_64x32_ssg_0p675v_m40c_cmax.db')
        os.symlink(ext_lef, nl1_root / 'ext_pll_top.lef')

        r1 = refresh_all(work, raw_root=raw_root, nl_root=nl1_root, nl_version='NL1.0', actor='test')
        self.assertEqual(r1['l1']['formal_created'], 1)

        # RAW v2 arrives (size + BIST_EN pin updated) & gets promoted into the SAME NL1.0 stage!
        v2 = raw_root / 'TSMC_N5' / 'SRAM_LIB' / '20261101_v2'
        lef2 = _write(v2 / 'lef' / 'sram_64x32.lef', _LEF_V2)
        lib2 = _write(v2 / 'lib' / 'sram_64x32_ssg_0p675v_m40c_cmax.lib', _LIB_V2)
        db2 = _write(v2 / 'db' / 'sram_64x32_ssg_0p675v_m40c_cmax.db', 'db-v2')
        lib2_ff = _write(v2 / 'lib' / 'sram_64x32_ffg_0p825v_125c_cmin.lib', _LIB_V2)
        db2_ff = _write(v2 / 'db' / 'sram_64x32_ffg_0p825v_125c_cmin.db', 'db-v2-ff')

        # Promote v2 into NL1.0 (replace existing symlinks + add new ffg corner!)
        for name, target in (
            ('sram_64x32.lef', lef2),
            ('sram_64x32_ssg_0p675v_m40c_cmax.lib', lib2),
            ('sram_64x32_ssg_0p675v_m40c_cmax.db', db2),
        ):
            (nl1_root / name).unlink()
            os.symlink(target, nl1_root / name)
        os.symlink(lib2_ff, nl1_root / 'sram_64x32_ffg_0p825v_125c_cmin.lib')
        os.symlink(db2_ff, nl1_root / 'sram_64x32_ffg_0p825v_125c_cmin.db')

        r2 = refresh_all(work, raw_root=raw_root, nl_root=nl1_root, nl_version='NL1.0', actor='test')
        self.assertEqual(r2['l1']['formal_created'], 1)

        # Next stage NL2.0 begins fresh
        nl2_root.mkdir(parents=True, exist_ok=True)
        os.symlink(lef2, nl2_root / 'sram_64x32.lef')
        os.symlink(lib2, nl2_root / 'sram_64x32_ssg_0p675v_m40c_cmax.lib')
        os.symlink(db2, nl2_root / 'sram_64x32_ssg_0p675v_m40c_cmax.db')
        r3 = refresh_all(work, raw_root=raw_root, nl_root=nl2_root, nl_version='NL2.0', actor='test')
        self.assertEqual(r3['l1']['formal_created'], 1)

        # Sign off RAW rev_0002 so promotion readiness has a signed-off target
        accept_revision(work, 'TSMC_N5', 'SRAM_LIB', 'rev_0002', actor='lead', reason='signed off')
        return work, nl1_root, nl2_root

    def test_end_to_end_formal_portal_diff_excel_projection_cli_and_agent(self):
        with tempfile.TemporaryDirectory() as td:
            work, nl1_root, nl2_root = self._setup_multi_stage_workspace(Path(td))

            # 1. Multi-stage discovery & chronological snapshot evolution within NL1.0
            stages = list_formal_stages(work)
            self.assertEqual([s['nl_version'] for s in stages], ['NL1.0', 'NL2.0'])
            nl1_stage = stages[0]
            self.assertEqual(nl1_stage['library_count'], 1)
            self.assertEqual(nl1_stage['file_count'], 5)
            self.assertEqual(nl1_stage['external_link_count'], 1)

            snaps_nl1 = list_library_formal_snapshots(work, 'TSMC_N5', 'SRAM_LIB', nl_version='NL1.0')
            self.assertEqual(len(snaps_nl1), 2)
            self.assertIsNone(snaps_nl1[0]['prev_snapshot_id'])
            self.assertEqual(snaps_nl1[1]['prev_snapshot_id'], snaps_nl1[0]['snapshot_id'])
            self.assertEqual(snaps_nl1[1]['delta_counts']['added'], 2)
            self.assertEqual(snaps_nl1[1]['delta_counts']['updated'], 3)
            self.assertEqual(snaps_nl1[1]['delta_counts']['removed'], 0)

            # 2. Cross-snapshot diff check with baseline_snapshot_id='auto' on NL1.0
            fres = run_formal_check(
                work,
                'TSMC_N5',
                'SRAM_LIB',
                nl_version='NL1.0',
                baseline_snapshot_id='auto',
                render=True,
                single_renderer=render_excel_from_formal_check,
            )
            self.assertEqual(fres['baseline_snapshot_id'], snaps_nl1[0]['snapshot_id'])
            fcheck_name = Path(fres['check']).name
            fdoc = json.loads(Path(fres['check']).read_text(encoding='utf-8'))
            self.assertGreater(len(fdoc['changes']), 0)
            self.assertTrue(any(c.get('object_name') == 'SRAM_SP_64X32' for c in fdoc['changes']))

            # Excel includes optional 04-跨快照变更明细 sheet when baseline exists
            with zipfile.ZipFile(fres['excel']) as zf:
                wb_xml = zf.read('xl/workbook.xml').decode('utf-8')
                for sh in ('00-NL体检总览', '01-规则与风险清单', '02-NL快照文件清单', '03-证据溯源', '04-跨快照变更明细'):
                    self.assertIn(sh, wb_xml)

            # Shared view model + offline HTML narrative & diff
            fview = build_formal_check_view(work, 'TSMC_N5', 'SRAM_LIB', fcheck_name)
            self.assertIn('NL1.0', fview['formal_narrative_zh'])
            self.assertIn('【AI LIB 正式库 (NL) 体检简报】', fview['copyable_brief'])
            self.assertIsNotNone(fview['snapshot_delta'])
            fhtml = render_formal_check_html_report(fview)
            self.assertIn('正式快照核验简报', fhtml)
            self.assertIn('跨快照变更摘要', fhtml)

            # 3. Stage-wide batch check on NL2.0
            batch = run_formal_stage_checks(work, nl_version='NL2.0', baseline_mode='auto', render=False)
            self.assertEqual(batch['nl_version'], 'NL2.0')
            self.assertEqual(batch['total_libraries'], 1)
            self.assertEqual(batch['errors'], 0)

            # 4. Downstream staff cross-library formal asset search (using cached Facts, zero re-parse!)
            assets_macro = query_formal_assets(work, nl_version='NL1.0', macro='SRAM_SP_64X32')
            self.assertGreaterEqual(assets_macro['matched_count'], 3)
            self.assertTrue(all(str(nl1_root) in it['full_nl_path'] for it in assets_macro['items']))
            lef_hit = next(it for it in assets_macro['items'] if it['view'] == 'LEF')
            self.assertIn('SRAM_SP_64X32', lef_hit['macros'])
            self.assertTrue(any('12×24' in s for s in lef_hit['macro_sizes']))

            assets_corner = query_formal_assets(work, nl_version='NL1.0', view='LIBERTY', corner='ffg')
            self.assertEqual(assets_corner['matched_count'], 1)
            self.assertIn('ffg_0p825v_125c', assets_corner['items'][0]['filename'])

            # Filelist export
            fl_txt, fl_meta = build_formal_filelist(work, nl_version='NL1.0', view='LIBERTY')
            self.assertEqual(fl_meta['matched_count'], 2)
            self.assertIn(str(nl1_root / 'sram_64x32_ffg_0p825v_125c_cmin.lib'), fl_txt)

            # 5. Stage overview + external links + promotion readiness (NL2.0 missing ffg files vs signed-off rev_0002)
            ov_nl1 = build_formal_stage_overview(work, nl_version='NL1.0')
            self.assertEqual(ov_nl1['totals']['external_links'], 1)
            self.assertEqual(ov_nl1['external_links'][0]['path'], 'ext_pll_top.lef')
            self.assertEqual(ov_nl1['libraries'][0]['promotion']['status'], 'SYNCED')

            ov_nl2 = build_formal_stage_overview(work, nl_version='NL2.0')
            self.assertEqual(ov_nl2['libraries'][0]['promotion']['status'], 'PENDING_PROMOTION')

            # Stage Catalog Excel export (4 staff-facing sheets)
            cat_xlsx = Path(td) / 'formal_catalog_NL1.0.xlsx'
            render_formal_stage_catalog_excel(ov_nl1, assets_macro, cat_xlsx)
            self.assertTrue(cat_xlsx.is_file())
            wb = load_workbook(cat_xlsx, read_only=True, data_only=True)
            try:
                self.assertEqual(
                    wb.sheetnames,
                    ['00-NL阶段总览', '01-正式库台账', '02-正式文件与路径清单', '03-外部引用与异常链接'],
                )
            finally:
                wb.close()

            # 6. SQLite Catalog Projection includes formal_snapshots & formal_assets
            proj = rebuild_catalog(work)
            self.assertGreaterEqual(proj['formal_snapshots'], 3)
            self.assertGreaterEqual(proj['formal_assets'], 8)
            conn = sqlite3.connect(str(catalog_db_path(work)))
            try:
                snap_cnt = conn.execute('SELECT COUNT(*) FROM formal_snapshots').fetchone()[0]
                asset_cnt = conn.execute('SELECT COUNT(*) FROM formal_assets WHERE nl_version = ?', ('NL1.0',)).fetchone()[0]
                self.assertEqual(snap_cnt, 3)
                self.assertEqual(asset_cnt, 5)
            finally:
                conn.close()

            # 7. Staff Agent L1 Formal tools
            ag_ov = run_l1_tool(work, 'get_formal_stage_overview', {'nl_version': 'NL1.0'})
            self.assertEqual(ag_ov['asset_plane'], 'FORMAL_NL_PRODUCTION')
            self.assertEqual(ag_ov['totals']['libraries'], 1)

            ag_assets = run_l1_tool(work, 'query_formal_assets', {'nl_version': 'NL1.0', 'macro': 'SRAM_SP_64X32'})
            self.assertGreaterEqual(ag_assets['matched_count'], 3)

            ag_diff = run_l1_tool(work, 'get_formal_snapshot_diff', {'vendor': 'TSMC_N5', 'library': 'SRAM_LIB', 'nl_version': 'NL1.0'})
            self.assertEqual(ag_diff['counts']['added'], 2)
            self.assertEqual(ag_diff['counts']['updated'], 3)

            # 8. CLI formal-catalog & check-formal --all-libraries
            p = cli_parser()
            cli_ov = cli_run(p.parse_args(['formal-catalog', '--work', str(work), '--nl-version', 'NL1.0']))
            self.assertEqual(cli_ov['nl_version'], 'NL1.0')
            cli_fl = Path(td) / 'cli_fl.txt'
            cli_fl_res = cli_run(p.parse_args(['formal-catalog', '--work', str(work), '--nl-version', 'NL1.0', '--view', 'LEF', '--filelist', str(cli_fl)]))
            self.assertEqual(cli_fl_res['matched_count'], 1)
            self.assertTrue(cli_fl.is_file())
            cli_batch = cli_run(p.parse_args(['check-formal', '--work', str(work), '--all-libraries', '--nl-version', 'NL1.0', '--no-excel']))
            self.assertEqual(cli_batch['total_libraries'], 1)

            # 9. Web Portal, Library page, Formal Check view, Catalog Excel, Filelist & APIs
            client = create_path_app(work).test_client()
            r_portal = client.get('/path/formal?nl_version=NL1.0')
            self.assertEqual(r_portal.status_code, 200)
            p_html = r_portal.get_data(as_text=True)
            self.assertIn('正式库 (NL) 管理与资产服务门户', p_html)
            self.assertIn('SRAM_LIB', p_html)
            self.assertIn('ext_pll_top.lef', p_html)

            r_lib = client.get('/path/formal/library?vendor=TSMC_N5&library=SRAM_LIB&nl_version=NL1.0')
            self.assertEqual(r_lib.status_code, 200)
            l_html = r_lib.get_data(as_text=True)
            self.assertIn('快照演进链', l_html)
            self.assertIn('sram_64x32_ffg_0p825v_125c_cmin.lib', l_html)

            r_fv = client.get(f'/path/formal/check/view?vendor=TSMC_N5&library=SRAM_LIB&name={fcheck_name}')
            self.assertEqual(r_fv.status_code, 200)
            self.assertIn('跨快照增量变更', r_fv.get_data(as_text=True))

            r_api_ov = client.get('/api/v1/formal/overview?nl_version=NL1.0')
            self.assertEqual(r_api_ov.status_code, 200)
            self.assertEqual(r_api_ov.get_json()['totals']['files'], 5)

            r_api_as = client.get('/api/v1/formal/assets?nl_version=NL1.0&macro=SRAM_SP_64X32')
            self.assertEqual(r_api_as.status_code, 200)
            self.assertGreaterEqual(r_api_as.get_json()['matched_count'], 3)

            r_xlsx = client.get('/path/formal/catalog.xlsx?nl_version=NL1.0')
            self.assertEqual(r_xlsx.status_code, 200)
            self.assertGreater(len(r_xlsx.data), 2000)
            r_xlsx.close()

            r_txt = client.get('/path/formal/filelist.txt?nl_version=NL1.0&view=LIBERTY')
            self.assertEqual(r_txt.status_code, 200)
            self.assertIn('sram_64x32_ssg_0p675v_m40c_cmax.lib', r_txt.get_data(as_text=True))
            r_txt.close()

    def test_formal_narrative_surfaces_fail_blockers_without_contradiction(self):
        from ai_lib_qor.reporting._report_enrichment import build_formal_narrative_zh
        fake_report = {
            'vendor': 'TSMC_N5',
            'library': 'SRAM_COMPILER',
            'nl_version': 'NL_202611',
            'snapshot_id': 'formal_NL_202611_001.json',
            'baseline_snapshot_id': None,
            'formal_root': '/nl/NL_202611',
            'files': [
                {'view': 'LEF', 'path': 'lef/a.lef', 'version': 'v2', 'status': 'PARSED', 'note': 'ok'},
                {'view': 'LIBERTY', 'path': 'lib/a.lib', 'version': 'v1', 'status': 'PARSED', 'note': 'ok'},
            ],
            'checks': [
                {
                    'check_id': 'LEF_LIBERTY_PIN_MATCH',
                    'result': 'FAIL',
                    'coverage': 'FACTS',
                    'scope_file_keys': ['lef/a.lef', 'lib/a.lib'],
                    'facts_refs': [],
                    'detail': 'Pin BIST_EN missing in lib/a.lib',
                    'findings': [{
                        'view': 'LIBERTY',
                        'path': 'lib/a.lib',
                        'object_type': 'PIN',
                        'object_name': 'SRAM_SP.BIST_EN',
                        'diff_type': 'MISSING_IN_LIBERTY',
                        'detail': 'Pin BIST_EN missing in lib/a.lib',
                    }],
                },
            ],
            'formal_health': {'observation_status': 'COMPLETE', 'unresolved_count': 0, 'link_conflict_count': 0},
        }
        narrative, brief = build_formal_narrative_zh(fake_report)
        self.assertIn('阻塞风险', narrative)
        self.assertIn('建议先修复', narrative)
        self.assertNotIn('全部通过', narrative)
        self.assertNotIn('状态健康', narrative)
        self.assertIn('阻塞/待复核清单', brief)


    def test_multi_library_3_vendors_2_stages_search_batch_check_and_excel(self):
        """Realistic multi-library test: 5 libraries across 3 vendors, 2 NL stages, external dir/file links."""
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            raw = tmp / 'RAW'
            ext = tmp / 'EXT_LIBS'
            nl1 = tmp / 'NL1.0'
            nl2 = tmp / 'NL2.0'
            work = tmp / 'work'

            def _link(src: Path, dst: Path):
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.is_symlink() or dst.exists():
                    dst.unlink()
                os.symlink(src, dst)

            # External non-RAW file & directory symlinks
            ext_pll = _write(ext / 'pll' / 'ext_pll.lef', 'MACRO EXT_PLL\n SIZE 80 BY 80 ;\nEND EXT_PLL\n')
            ext_tech = ext / 'pdk_tech'
            _write(ext_tech / 'tech.lef', 'VERSION 5.8 ;\nEND LIBRARY\n')

            # 5 Libraries across 3 Vendors
            sram_v1 = raw / 'TSMC_N5' / 'SRAM_COMPILER' / '20261001_v1'
            sram_lef1 = _write(sram_v1 / 'lef' / 'sram_sp.lef', _LEF_V1)
            sram_lib1 = _write(sram_v1 / 'lib' / 'sram_sp_ssg_0p675v_125c_cmax.lib', _LIB_V1)
            sram_db1 = _write(sram_v1 / 'db' / 'sram_sp_ssg_0p675v_125c_cmax.db', 'db')

            std_v1 = raw / 'TSMC_N5' / 'STDCELL_HD' / '20261002_r1'
            std_lef = _write(std_v1 / 'lef' / 'hd_std.lef', 'MACRO INV_X1\n SIZE 1 BY 2 ;\n PIN A\n  DIRECTION INPUT ;\n END A\nEND INV_X1\n')
            std_lib = _write(std_v1 / 'lib' / 'hd_tt_0p75v_25c.lib', 'library(hd){ cell(INV_X1){ pin(A){ direction: input; } } }\n')
            std_db = _write(std_v1 / 'db' / 'hd_tt_0p75v_25c.db', 'db')

            io_v1 = raw / 'TSMC_N5' / 'GPIO_1P8V' / '20261003_v1'
            io_lef1 = _write(io_v1 / 'lef' / 'gpio_pad.lef', 'MACRO GPIO_PAD\n SIZE 40 BY 120 ;\n PIN PAD\n  DIRECTION INOUT ;\n END PAD\nEND GPIO_PAD\n')
            io_lib1 = _write(io_v1 / 'lib' / 'gpio_ffg_0p825v_m40c.lib', 'library(io){ cell(GPIO_PAD){ pin(PAD){ direction: inout; } } }\n')
            io_db1 = _write(io_v1 / 'db' / 'gpio_ffg_0p825v_m40c.db', 'db')

            pcie_v1 = raw / 'SNPS_N5' / 'PCIE5_PHY' / '20261004_rel1'
            pcie_lef = _write(pcie_v1 / 'lef' / 'pcie5.lef', 'MACRO PCIE5_X4\n SIZE 800 BY 400 ;\n PIN REFCLK\n  DIRECTION INPUT ;\n END REFCLK\nEND PCIE5_X4\n')
            pcie_lib = _write(pcie_v1 / 'lib' / 'pcie5_ssg_0p675v_125c.lib', 'library(pcie){ cell(PCIE5_X4){ pin(REFCLK){ direction: input; } } }\n')
            pcie_db = _write(pcie_v1 / 'db' / 'pcie5_ssg_0p675v_125c.db', 'db')

            rom_v1 = raw / 'ARM_N5' / 'ROM_WRAPPER' / '20261005_r0'
            rom_lef = _write(rom_v1 / 'lef' / 'rom64k.lef', 'MACRO ROM_64K\n SIZE 150 BY 100 ;\n PIN CLK\n  DIRECTION INPUT ;\n END CLK\nEND ROM_64K\n')
            rom_lib = _write(rom_v1 / 'lib' / 'rom64k_tt_0p75v_25c.lib', 'library(rom){ cell(ROM_64K){ pin(CLK){ direction: input; } } }\n')
            rom_db = _write(rom_v1 / 'db' / 'rom64k_tt_0p75v_25c.db', 'db')

            # Stage NL1.0 has 3 libraries
            for src in (sram_lef1, sram_lib1, sram_db1, std_lef, std_lib, std_db, pcie_lef, pcie_lib, pcie_db):
                _link(src, nl1 / src.name)
            refresh_all(work, raw_root=raw, nl_root=nl1, nl_version='NL1.0', actor='test')

            # Stage NL2.0 starts with all 5 libraries + 2 external symlinks (file + directory)
            for src in (
                sram_lef1, sram_lib1, sram_db1,
                std_lef, std_lib, std_db,
                io_lef1, io_lib1, io_db1,
                pcie_lef, pcie_lib, pcie_db,
                rom_lef, rom_lib, rom_db,
            ):
                _link(src, nl2 / src.name)
            _link(ext_pll, nl2 / 'ext_pll.lef')
            _link(ext_tech, nl2 / 'ext_pdk_tech')
            refresh_all(work, raw_root=raw, nl_root=nl2, nl_version='NL2.0', actor='test')

            # Rolling update inside NL2.0: SRAM gets v2 LEF (mismatching v1 LIB -> FAIL!) + GPIO gets signed-off v2 NOT yet in NL2.0
            sram_v2 = raw / 'TSMC_N5' / 'SRAM_COMPILER' / '20261101_v2'
            sram_lef2 = _write(sram_v2 / 'lef' / 'sram_sp.lef', _LEF_V2)
            io_v2 = raw / 'TSMC_N5' / 'GPIO_1P8V' / '20261102_v2'
            _write(io_v2 / 'lef' / 'gpio_pad.lef', 'MACRO GPIO_PAD\n SIZE 42 BY 120 ;\n PIN PAD\n  DIRECTION INOUT ;\n END PAD\nEND GPIO_PAD\n')
            _link(sram_lef2, nl2 / 'sram_sp.lef')
            refresh_all(work, raw_root=raw, nl_root=nl2, nl_version='NL2.0', actor='test')

            accept_revision(work, 'TSMC_N5', 'STDCELL_HD', 'rev_0001', actor='lead', reason='ok')
            accept_revision(work, 'TSMC_N5', 'GPIO_1P8V', 'rev_0002', actor='lead', reason='ready for NL')

            # Batch stage check across ALL 5 libraries in NL2.0
            batch = run_formal_stage_checks(work, nl_version='NL2.0', baseline_mode='auto', render=False)
            self.assertEqual(batch['total_libraries'], 5)
            self.assertEqual(batch['failed'], 1)       # SRAM_COMPILER fails BIST_EN mismatch
            self.assertEqual(batch['succeeded'], 4)    # Other 4 runs completed without blocking failures
            self.assertEqual(batch['errors'], 0)

            # Verify Stage Overview across all 5 libraries & 3 vendors
            ov = build_formal_stage_overview(work, nl_version='NL2.0')
            self.assertEqual(ov['totals']['libraries'], 5)
            self.assertEqual(ov['totals']['files'], 15)
            self.assertEqual(ov['totals']['fail_libraries'], 1)
            self.assertEqual(ov['totals']['pass_libraries'], 0)
            self.assertEqual(ov['totals']['warn_libraries'], 4)  # Saved verdicts report partial coverage
            self.assertEqual(ov['totals']['pending_promotion_libraries'], 1)
            self.assertEqual(ov['totals']['external_links'], 2)
            self.assertEqual(ov['vendors'], ['ARM_N5', 'SNPS_N5', 'TSMC_N5'])
            # Failed library sorted to the top!
            self.assertEqual(ov['libraries'][0]['library'], 'SRAM_COMPILER')

            # Cross-library asset search filters cleanly across vendors/macros/corners
            res_snps = query_formal_assets(work, nl_version='NL2.0', vendor='SNPS_N5')
            self.assertEqual(res_snps['matched_count'], 3)
            res_pcie_macro = query_formal_assets(work, nl_version='NL2.0', macro='PCIE5_X4')
            self.assertEqual(res_pcie_macro['matched_count'], 2)  # LEF + LIBERTY
            res_tt = query_formal_assets(work, nl_version='NL2.0', view='LIBERTY', corner='tt')
            self.assertEqual(res_tt['matched_count'], 2)  # STDCELL_HD + ROM_WRAPPER

            # SQLite projection indexes all 5 libraries & 15 NL2.0 assets
            proj = rebuild_catalog(work)
            self.assertEqual(proj['libraries'], 5)
            self.assertGreaterEqual(proj['formal_assets'], 24)  # 9 in NL1.0 + 15 in NL2.0

            # Multi-library Stage Catalog Excel & Web Portal smoke
            cat_xlsx = tmp / 'multi_lib_NL2.0.xlsx'
            all_assets = query_formal_assets(work, nl_version='NL2.0', include_external=False, limit=1000)
            render_formal_stage_catalog_excel(ov, all_assets, cat_xlsx)
            wb = load_workbook(cat_xlsx, read_only=True, data_only=True)
            try:
                lib_rows = list(wb['01-正式库台账'].iter_rows(min_row=5, values_only=True))
                non_empty_libs = [r for r in lib_rows if r and r[0]]
                self.assertEqual(len(non_empty_libs), 5)
                file_rows = list(wb['02-正式文件与路径清单'].iter_rows(min_row=5, values_only=True))
                non_empty_files = [r for r in file_rows if r and r[0]]
                self.assertEqual(len(non_empty_files), 15)
            finally:
                wb.close()

            client = create_path_app(work).test_client()
            p_html = client.get('/path/formal?nl_version=NL2.0').get_data(as_text=True)
            for lname in ('SRAM_COMPILER', 'STDCELL_HD', 'GPIO_1P8V', 'PCIE5_PHY', 'ROM_WRAPPER'):
                self.assertIn(lname, p_html)
            self.assertIn('ext_pll.lef', p_html)
            self.assertIn('ext_pdk_tech', p_html)

    def test_incremental_zero_io_skip_async_stage_job_and_l1_symlink_cache_safety(self):
        """Prove: (1) Zero-I/O pre-check skips unchanged libs, (2) async job endpoint works,
        (3) L1 symlink cache fast-verifies unchanged links yet NEVER misses broken links or --force-verify."""
        import time
        from unittest.mock import patch
        from ai_lib_qor.sources.root_inventory import inventory_sources

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            raw = tmp / 'RAW'
            nl = tmp / 'NL2.0'
            work = tmp / 'work'

            def _link(src: Path, dst: Path):
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.is_symlink() or dst.exists():
                    dst.unlink()
                os.symlink(src, dst)

            # Seed 3 libraries (9 symlinks total)
            files_map = {}
            for lname, macro in (('LIB_A', 'M_A'), ('LIB_B', 'M_B'), ('LIB_C', 'M_C')):
                d = raw / 'V1' / lname / '20261001_v1'
                lef = _write(d / 'lef' / f'{lname.lower()}.lef', f'MACRO {macro}\n SIZE 10 BY 10 ;\n PIN P\n  DIRECTION INPUT ;\n END P\nEND {macro}\n')
                lib = _write(d / 'lib' / f'{lname.lower()}_tt.lib', f'library({lname}){{ cell({macro}){{ pin(P){{ direction: input; }} }} }}\n')
                db = _write(d / 'db' / f'{lname.lower()}_tt.db', 'db')
                files_map[lname] = (lef, lib, db)
                for src in (lef, lib, db):
                    _link(src, nl / src.name)

            # 1) L1 sync #1: cold cache -> all 9 links full-resolved
            inv1 = inventory_sources(raw, nl, work, nl_version='NL2.0')
            self.assertEqual(inv1['formal_links_full_resolved'], 9)
            self.assertEqual(inv1['formal_links_fast_verified'], 0)

            # 2) L1 sync #2 (normal incremental, as refresh_l1 passes verify_raw=False): warm cache -> all 9 links fast-verified!
            inv2 = inventory_sources(raw, nl, work, nl_version='NL2.0', verify_raw=False)
            self.assertEqual(inv2['formal_links_fast_verified'], 9)
            self.assertEqual(inv2['formal_links_full_resolved'], 0)
            self.assertEqual(inv2['formal_created'], 0)

            # 3) L1 sync #3 with verify_raw=True (--force-verify): cache completely bypassed!
            inv3 = inventory_sources(raw, nl, work, nl_version='NL2.0', verify_raw=True)
            self.assertEqual(inv3['formal_links_fast_verified'], 0)
            self.assertEqual(inv3['formal_links_full_resolved'], 9)

            # 4) Run Formal stage check #1 (only_pending=True): checks all 3 libs
            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL2.0', actor='test')
            st1 = run_formal_stage_checks(work, nl_version='NL2.0', only_pending=True, render=False)
            self.assertEqual(st1['checked'], 3)
            self.assertEqual(st1['skipped_fresh'], 0)

            # 5) Run Formal stage check #2 (only_pending=True): ZERO calls to run_formal_check!
            with patch('ai_lib_qor.application.formal_checks.run_formal_check', side_effect=AssertionError('未变化库不应触发 run_formal_check')):
                st2 = run_formal_stage_checks(work, nl_version='NL2.0', only_pending=True, render=False)
            self.assertEqual(st2['checked'], 0)
            self.assertEqual(st2['skipped_fresh'], 3)
            self.assertTrue(all(r['status'] == 'SKIPPED_FRESH' for r in st2['results']))

            # 6) Promote 1 updated file ONLY into LIB_C -> incremental stage check runs ONLY 1 lib, skips 2!
            d_c2 = raw / 'V1' / 'LIB_C' / '20261101_v2'
            lef_c2 = _write(d_c2 / 'lef' / 'lib_c.lef', 'MACRO M_C\n SIZE 12 BY 12 ;\n PIN P\n  DIRECTION INPUT ;\n END P\nEND M_C\n')
            _link(lef_c2, nl / 'lib_c.lef')
            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL2.0', actor='test')
            st3 = run_formal_stage_checks(work, nl_version='NL2.0', only_pending=True, render=False)
            self.assertEqual(st3['checked'], 1)
            self.assertEqual(st3['skipped_fresh'], 2)

            # 7) Force full stage recheck (only_pending=False) checks all 3
            st4 = run_formal_stage_checks(work, nl_version='NL2.0', only_pending=False, render=False)
            self.assertEqual(st4['checked'], 3)
            self.assertEqual(st4['skipped_fresh'], 0)
            with self.assertRaisesRegex(ValueError, 'NL2.5.6'):
                run_formal_stage_checks(work, nl_version='NL2.5.6', only_pending=False, render=False)

            # 8) Exercise the real subprocess used by stage-wide jobs, which have no vendor/library.
            app = create_path_app(work, subprocess_jobs=True)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()
            with client.session_transaction() as sess:
                csrf = sess.get('csrf', 'test-csrf')
                sess['csrf'] = csrf
            r_job = client.post('/api/v1/jobs/check', data={
                'csrf': csrf,
                'kind': 'formal_stage',
                'nl_version': 'NL2.0',
                'baseline_mode': 'auto',
                'only_pending': '1',
                'lazy_excel': '1',
            })
            self.assertEqual(r_job.status_code, 202)
            jid = r_job.get_json()['job_id']
            final_job = None
            for _ in range(100):
                jr = client.get(f'/api/v1/jobs/{jid}').get_json()
                if jr['status'] in ('SUCCEEDED', 'FAILED', 'PARTIAL', 'CANCELLED'):
                    final_job = jr
                    break
                time.sleep(0.05)
            self.assertIsNotNone(final_job)
            self.assertEqual(final_job['status'], 'SUCCEEDED', final_job)
            self.assertEqual(final_job['result']['skipped_fresh'], 3)
            self.assertEqual(final_job['result']['checked'], 0)
            self.assertNotEqual(final_job['result']['_worker_pid'], os.getpid())

            # 9) Adversarial broken-link safety check WITH warm cache active (verify_raw=False): delete LIB_A RAW target!
            files_map['LIB_A'][0].unlink()
            inv_broken = inventory_sources(raw, nl, work, nl_version='NL2.0', update_raw=False, verify_raw=False)
            self.assertEqual(inv_broken['formal_observation_status'], 'PARTIAL')
            self.assertEqual(len(inv_broken['formal_unresolved']), 1)
            self.assertEqual(inv_broken['formal_unresolved'][0]['reason'], 'UNRESOLVED')

    def test_formal_downloads_include_more_than_the_browser_limit(self):
        from ai_lib_qor.application.path_refresh import refresh_l1

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, nl, work = root / 'RAW', root / 'NL2.0', root / 'work'
            nl.mkdir()
            work.mkdir()
            for n in range(1001):
                name = f'c{n:04d}.lef'
                src = _write(raw / 'V1' / 'LIB' / '20261001_v1' / 'lef' / name, _LEF_V1)
                (nl / name).symlink_to(src)

            refresh_l1(work, raw_root=raw, nl_root=nl, nl_version='NL2.0', raw=True, formal=True)
            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()
            params = {'nl_version': 'NL2.0'}

            preview = client.get('/api/v1/formal/assets', query_string={**params, 'limit': 1000}).get_json()
            self.assertEqual(len(preview['items']), 1000)
            self.assertTrue(preview['truncated'])

            downloaded = client.get('/path/formal/filelist.txt', query_string=params)
            self.assertEqual(downloaded.status_code, 200)
            npaths = sum(line.startswith('/') for line in downloaded.get_data(as_text=True).splitlines())
            self.assertEqual(npaths, 1001)

            excel = client.get('/path/formal/catalog.xlsx', query_string=params)
            self.assertEqual(excel.status_code, 200)
            book = load_workbook(BytesIO(excel.data), read_only=True)
            try:
                rows = book['02-正式文件与路径清单'].values
                count = sum(any(isinstance(value, str) and value.startswith(str(nl) + '/') for value in row) for row in rows)
                self.assertEqual(count, 1001)
            finally:
                book.close()

    def test_formal_library_explicit_snapshot_errors_in_web_and_api(self):
        with tempfile.TemporaryDirectory() as td:
            work, _, _ = self._setup_multi_stage_workspace(Path(td))
            vendor, library = 'TSMC_N5', 'SRAM_LIB'
            snapshots = list_library_formal_snapshots(work, vendor, library, nl_version='NL1.0')
            old_id, latest_id = (item['snapshot_id'] for item in snapshots)
            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()
            params = {'vendor': vendor, 'library': library, 'nl_version': 'NL1.0'}

            for route in ('/path/formal/library', '/api/v1/formal/library'):
                with self.subTest(route=route):
                    missing = client.get(route, query_string={**params, 'snapshot': 'formal_NL1.0_deleted.json'})
                    self.assertEqual(missing.status_code, 404)
                    message = missing.get_json()['error'] if missing.is_json else missing.get_data(as_text=True)
                    self.assertIn('快照不存在', message)
                    mismatch = client.get(route, query_string={**params, 'nl_version': 'NL2.0', 'snapshot': old_id})
                    self.assertEqual(mismatch.status_code, 404)

            for params_update, expected in (({}, latest_id), ({'snapshot': old_id}, old_id)):
                ok = client.get('/api/v1/formal/library', query_string={**params, **params_update})
                self.assertEqual(ok.status_code, 200)
                self.assertEqual(ok.get_json()['active_snapshot']['snapshot_id'], expected)

    def test_formal_directory_uses_verdict_of_the_selected_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            work, _, _ = self._setup_multi_stage_workspace(Path(td))
            vendor, library, stage = 'TSMC_N5', 'SRAM_LIB', 'NL1.0'
            old, latest = list_library_formal_snapshots(work, vendor, library, nl_version=stage)
            run_formal_check(work, vendor, library, snapshot_id=old['snapshot_id'], render=False)

            overview = build_formal_stage_overview(work, nl_version=stage)
            self.assertEqual(overview['totals']['unchecked_libraries'], 1)
            self.assertEqual(overview['totals']['pass_libraries'], 0)
            self.assertTrue(overview['libraries'][0]['latest_check']['is_stale_snapshot'])
            assets = query_formal_assets(work, nl_version=stage, include_external=False)
            self.assertEqual({item['check_code'] for item in assets['items']}, {'UNCHECKED'})
            selected = build_library_formal_workspace(work, vendor, library, snapshot_id=latest['snapshot_id'])
            self.assertIsNone(selected['active_check'])

            output = BytesIO()
            render_formal_stage_catalog_excel(overview, assets, output)
            output.seek(0)
            book = load_workbook(output, read_only=True)
            try:
                self.assertIn('当前快照待检', [row[9] for row in book['01-正式库台账'].values])
            finally:
                book.close()

            run_formal_check(
                work, vendor, library, snapshot_id=latest['snapshot_id'],
                plugins=['LEF_MACRO_DIFF'], render=False,
            )
            overview = build_formal_stage_overview(work, nl_version=stage)
            self.assertEqual(overview['libraries'][0]['latest_check']['quality_code'], 'PARTIAL')
            self.assertEqual(overview['totals']['warn_libraries'], 1)
            self.assertEqual(overview['totals']['pass_libraries'], 0)

    def test_formal_projection_failure_marks_cache_stale_and_keeps_archive(self):
        from unittest.mock import patch
        from ai_lib_qor.application.catalog_projection import is_projection_fresh_readonly

        with tempfile.TemporaryDirectory() as td:
            work, _, _ = self._setup_multi_stage_workspace(Path(td))
            archive = next((work / 'libraries' / 'TSMC_N5' / 'SRAM_LIB' / 'formal').glob('formal_*.json'))
            saved = archive.read_bytes()

            with patch('ai_lib_qor.application.formal_catalog._load_library_formal_docs', side_effect=OSError('temporary read failure')):
                with self.assertLogs('ai_lib_qor.application.catalog_projection', level='WARNING'):
                    rebuild_catalog(work)
            self.assertFalse(is_projection_fresh_readonly(work))
            self.assertEqual(archive.read_bytes(), saved)
            self.assertGreater(rebuild_catalog(work)['formal_snapshots'], 0)
            self.assertTrue(is_projection_fresh_readonly(work))


class TestRawToFormalCheckReuse(unittest.TestCase):
    """Verify 3-Layer Safe RAW -> Formal Check Reuse & Controlled STAT_TRUSTED Fast Mode."""

    def test_layer1_exact_set_reuse_layer2_mixed_version_adversarial_and_layer3_stat_trusted(self):
        from unittest.mock import patch
        from ai_lib_qor.application.formal_checks import (
            is_formal_snapshot_check_fresh,
            run_formal_check,
        )
        from ai_lib_qor.application.minimal_checks import run_revision
        from ai_lib_qor.application.path_config import trust_raw_stat_for_formal
        from ai_lib_qor.checks.path_plugins import PATH_CHECK_PLUGINS
        from ai_lib_qor.versions.store import read_json_readonly

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / 'raw'
            nl = root / 'nl_NL2.0'
            work = root / 'work'

            # Build RAW v2 (CLK pin only -> PASS)
            v2_lef = _write(raw / 'V1' / 'LIB_MIX' / 'v2' / 'lef' / 'inv.lef', _LEF_V1)
            v2_lib = _write(raw / 'V1' / 'LIB_MIX' / 'v2' / 'lib' / 'inv_tt_0p8v_25c.lib', _LIB_V1)
            v2_db = _write(raw / 'V1' / 'LIB_MIX' / 'v2' / 'db' / 'inv_tt_0p8v_25c.db', 'dummy-db-v2')

            # Stage 1: only v2 exists in RAW and flat NL2.0 (exact match for Layer 1 & Layer 3!)
            nl.mkdir(parents=True, exist_ok=True)
            os.symlink(v2_lef, nl / 'inv.lef')
            os.symlink(v2_lib, nl / 'inv_tt_0p8v_25c.lib')
            os.symlink(v2_db, nl / 'inv_tt_0p8v_25c.db')

            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL2.0', actor='test')

            # Run RAW check on rev_0001 (v2)
            raw_v2 = run_revision(work, 'V1', 'LIB_MIX', 'rev_0001', render=False)
            raw_v2_name = Path(raw_v2['check']).name

            # -----------------------------------------------------------------
            # LAYER 1: Exact-Set Reuse (0 re-execution of LEF_LIBERTY_PIN_MATCH,
            # while MANIFEST rule LIB_DB_PAIRING still executes freshly!)
            # -----------------------------------------------------------------
            orig_pin_fn = PATH_CHECK_PLUGINS['LEF_LIBERTY_PIN_MATCH']
            orig_pair_fn = PATH_CHECK_PLUGINS['LIB_DB_PAIRING']
            pin_calls = []
            pair_calls = []

            def spy_pin(ctx):
                pin_calls.append(1)
                return orig_pin_fn(ctx)

            def spy_pair(ctx):
                pair_calls.append(1)
                return orig_pair_fn(ctx)

            with patch.dict(PATH_CHECK_PLUGINS, {'LEF_LIBERTY_PIN_MATCH': spy_pin, 'LIB_DB_PAIRING': spy_pair}):
                f_l1 = run_formal_check(work, 'V1', 'LIB_MIX', nl_version='NL2.0', render=False)

            self.assertEqual(f_l1['raw_reuse']['mode'], 'EXACT_SET')
            self.assertGreaterEqual(f_l1['raw_reuse']['reused_check_count'], 1)
            self.assertIn(raw_v2_name, f_l1['raw_reuse']['source_checks'])
            self.assertIn('LEF_LIBERTY_PIN_MATCH', f_l1['raw_reuse']['reused_plugins'])
            self.assertEqual(len(pin_calls), 0, 'Layer 1 MUST skip re-executing LEF_LIBERTY_PIN_MATCH')
            self.assertEqual(len(pair_calls), 1, 'Manifest rule LIB_DB_PAIRING MUST always execute freshly')
            self.assertEqual(f_l1['sha256_mode'], 'STRICT_SHA256')
            self.assertEqual(f_l1['stat_trusted_files'], 0)

            f_l1_doc = read_json_readonly(Path(f_l1['check']), 'formal_check_result_path')
            pin_items = [c for c in f_l1_doc['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            self.assertTrue(pin_items)
            self.assertTrue(all(c.get('reused_from') == raw_v2_name for c in pin_items))
            self.assertIn('RAW 结论全集等价复用', f_l1_doc['note'])

            # Verify --no-reuse-raw (reuse_raw=False) disables reuse and recomputes independently
            with patch.dict(PATH_CHECK_PLUGINS, {'LEF_LIBERTY_PIN_MATCH': spy_pin}):
                f_noreuse = run_formal_check(work, 'V1', 'LIB_MIX', nl_version='NL2.0', reuse_raw=False, render=False)
            self.assertEqual(f_noreuse['raw_reuse']['mode'], 'NONE')
            self.assertEqual(f_noreuse['raw_reuse']['reused_check_count'], 0)
            self.assertEqual(len(pin_calls), 1, 'reuse_raw=False MUST run LEF_LIBERTY_PIN_MATCH freshly')
            f_noreuse_doc = read_json_readonly(Path(f_noreuse['check']), 'formal_check_result_path')
            self.assertTrue(all('reused_from' not in c for c in f_noreuse_doc['checks']))

            # -----------------------------------------------------------------
            # LAYER 3: Controlled STAT_TRUSTED Fast Mode (ZERO _file_digest calls!)
            # + Honest Disclosure in JSON, Offline HTML, Excel + Strict Upgrade
            # -----------------------------------------------------------------
            self.assertFalse(trust_raw_stat_for_formal(work), 'trust_raw_stat_for_formal MUST default to False')

            def forbid_digest(_path):
                raise AssertionError('_file_digest MUST NOT be called when STAT_TRUSTED matches archived size+mtime & pool!')

            with patch('ai_lib_qor.application.formal_checks._file_digest', side_effect=forbid_digest):
                f_fast = run_formal_check(
                    work, 'V1', 'LIB_MIX', nl_version='NL2.0',
                    trust_raw_stat=True, render=False,
                )
            self.assertEqual(f_fast['sha256_mode'], 'STAT_TRUSTED')
            self.assertGreaterEqual(f_fast['stat_trusted_files'], 2)
            self.assertEqual(f_fast['raw_reuse']['mode'], 'EXACT_SET')
            f_fast_doc = read_json_readonly(Path(f_fast['check']), 'formal_check_result_path')
            self.assertEqual(f_fast_doc['tooling']['sha256_mode'], 'STAT_TRUSTED')
            self.assertIn('trust_raw_stat_for_formal', f_fast_doc['note'])

            # Render Offline HTML & Excel and assert honest disclosure
            html_out = render_formal_check_html_report(
                build_formal_check_view(work, 'V1', 'LIB_MIX', Path(f_fast['check']).name)
            )
            self.assertIn('全集等价直出', html_out)
            self.assertIn('STAT_TRUSTED', html_out)
            self.assertIn(raw_v2_name, html_out)
            xlsx_path = render_excel_from_formal_check(work, 'V1', 'LIB_MIX', Path(f_fast['check']).name)
            self.assertTrue(Path(xlsx_path).is_file())
            wb = load_workbook(xlsx_path)
            ws0 = wb['00-NL体检总览']
            flat_txt = '\n'.join(str(c.value or '') for row in ws0.iter_rows() for c in row)
            self.assertIn('全集等价复用', flat_txt)
            self.assertIn('STAT_TRUSTED', flat_txt)

            # Freshness check: upgrading from STAT_TRUSTED -> STRICT_SHA256 MUST NOT skip!
            fresh_fast, _, reason_fast = is_formal_snapshot_check_fresh(
                work, 'V1', 'LIB_MIX', nl_version='NL2.0', trust_raw_stat=True,
            )
            self.assertTrue(fresh_fast)
            self.assertEqual(reason_fast, 'FRESH')
            fresh_strict, _, reason_strict = is_formal_snapshot_check_fresh(
                work, 'V1', 'LIB_MIX', nl_version='NL2.0', trust_raw_stat=False,
            )
            self.assertFalse(fresh_strict)
            self.assertEqual(reason_strict, 'SHA256_MODE_UPGRADED_TO_STRICT')

            # Web API toggle POST /api/v1/formal/settings
            app = create_path_app(work)
            client = app.test_client()
            with client.session_transaction() as sess:
                csrf = sess.get('csrf', 'test-csrf-reuse')
                sess['csrf'] = csrf
            r_on = client.post(
                '/api/v1/formal/settings',
                json={'trust_raw_stat_for_formal': True},
                headers={'X-CSRF-Token': csrf},
            )
            self.assertEqual(r_on.status_code, 200)
            self.assertTrue(r_on.get_json()['trust_raw_stat_for_formal'])
            self.assertTrue(trust_raw_stat_for_formal(work))
            r_off = client.post(
                '/api/v1/formal/settings',
                json={'trust_raw_stat_for_formal': False},
                headers={'X-CSRF-Token': csrf},
            )
            self.assertEqual(r_off.status_code, 200)
            self.assertFalse(trust_raw_stat_for_formal(work))

            # -----------------------------------------------------------------
            # LAYER 2 ADVERSARIAL ANTI-FALSE-PASS TEST:
            # Add v3 to RAW (both v3.lef and v3.lib have BIST_EN -> PASS in RAW rev_0002).
            # Then promote ONLY v3.lef into NL2.0 while keeping v2.lib (missing BIST_EN!).
            # Formal check MUST NOT reuse v2/v3 PASS for the novel v3.lef <-> v2.lib pair
            # and MUST catch FAIL (missing pin BIST_EN)!
            # -----------------------------------------------------------------
            v3_lef = _write(raw / 'V1' / 'LIB_MIX' / 'v3' / 'lef' / 'inv.lef', _LEF_V2)
            v3_lib = _write(raw / 'V1' / 'LIB_MIX' / 'v3' / 'lib' / 'inv_tt_0p8v_25c.lib', _LIB_V2)
            v3_db = _write(raw / 'V1' / 'LIB_MIX' / 'v3' / 'db' / 'inv_tt_0p8v_25c.db', 'dummy-db-v3')

            # Promote ONLY v3.lef into NL2.0 (mixed-version NL: v3.lef + v2.lib!)
            (nl / 'inv.lef').unlink()
            os.symlink(v3_lef, nl / 'inv.lef')

            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL2.0', actor='test')
            raw_v3 = run_revision(work, 'V1', 'LIB_MIX', 'rev_0002', render=False)
            raw_v3_doc = read_json_readonly(Path(raw_v3['check']), 'check_result_path')
            self.assertEqual(raw_v3_doc['summary']['failed_checks'], 0, 'RAW v3 itself is internally consistent and PASS')

            f_mixed = run_formal_check(work, 'V1', 'LIB_MIX', nl_version='NL2.0', render=False)
            self.assertNotEqual(f_mixed['raw_reuse']['mode'], 'EXACT_SET')
            self.assertEqual(f_mixed['quality_code'], 'FAIL', 'Mixed v3.lef + v2.lib MUST catch BIST_EN mismatch FAIL!')
            f_mixed_doc = read_json_readonly(Path(f_mixed['check']), 'formal_check_result_path')
            mixed_pin = [c for c in f_mixed_doc['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            self.assertTrue(mixed_pin)
            self.assertEqual(mixed_pin[0]['result'], 'FAIL')
            self.assertNotIn('reused_from', mixed_pin[0], 'Novel mixed pair MUST NOT carry reused_from!')

            # -----------------------------------------------------------------
            # TAMPER PROTECTION TEST: silently modify v2.lib on disk; STAT_TRUSTED
            # MUST NOT blindly trust stale size+mtime!
            # -----------------------------------------------------------------
            _write(v2_lib, _LIB_V1 + '\n/* tampered-bytes */\n')
            f_tamper = run_formal_check(work, 'V1', 'LIB_MIX', nl_version='NL2.0', trust_raw_stat=True, render=False)
            f_tamper_doc = read_json_readonly(Path(f_tamper['check']), 'formal_check_result_path')
            lib_row = next(r for r in f_tamper_doc['files'] if r['view'] == 'LIBERTY')
            self.assertEqual(lib_row['status'], 'FAILED', 'Tampered RAW file MUST be rejected even in STAT_TRUSTED mode!')

    def test_layer2_partial_promotion_granular_reuse_and_manifest_fresh_fail(self):
        """Partial promotion (RAW has inv.lef + c1/c2.lib + c1/c2.db; NL promotes everything EXCEPT c2.db):
        Layer 1 MUST NOT match (member set differs), Layer 2 GRANULAR reuses LEF_LIBERTY_PIN_MATCH,
        and MANIFEST rule LIB_DB_PAIRING runs freshly to catch missing c2.db!"""
        from unittest.mock import patch
        from ai_lib_qor.application.formal_checks import run_formal_check
        from ai_lib_qor.application.minimal_checks import run_revision
        from ai_lib_qor.checks.path_plugins import PATH_CHECK_PLUGINS
        from ai_lib_qor.versions.store import read_json_readonly

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / 'raw'
            nl = root / 'nl_NL2.0'
            work = root / 'work'

            v2_lef = _write(raw / 'V1' / 'LIB_PART' / 'v2' / 'lef' / 'inv.lef', _LEF_V1)
            v2_lib1 = _write(raw / 'V1' / 'LIB_PART' / 'v2' / 'lib' / 'inv_tt_0p8v_25c.lib', _LIB_V1)
            v2_lib2 = _write(raw / 'V1' / 'LIB_PART' / 'v2' / 'lib' / 'inv_ssg_0p72v_m40c.lib', _LIB_V1)
            v2_db1 = _write(raw / 'V1' / 'LIB_PART' / 'v2' / 'db' / 'inv_tt_0p8v_25c.db', 'dummy-db-1')
            _write(raw / 'V1' / 'LIB_PART' / 'v2' / 'db' / 'inv_ssg_0p72v_m40c.db', 'dummy-db-2')

            # Step 1: RAW-only refresh & RAW check on rev_0001 (complete 5-file delivery -> PASS)
            refresh_all(work, raw_root=raw, nl_root=None, formal=False, actor='test')
            raw_v2 = run_revision(work, 'V1', 'LIB_PART', 'rev_0001', render=False)
            raw_v2_name = Path(raw_v2['check']).name
            raw_v2_doc = read_json_readonly(Path(raw_v2['check']), 'check_result_path')
            self.assertEqual(raw_v2_doc['summary']['failed_checks'], 0)

            # Step 2: Partial promotion into NL2.0 (accidental omission of inv_ssg_0p72v_m40c.db!)
            nl.mkdir(parents=True, exist_ok=True)
            os.symlink(v2_lef, nl / 'inv.lef')
            os.symlink(v2_lib1, nl / 'inv_tt_0p8v_25c.lib')
            os.symlink(v2_lib2, nl / 'inv_ssg_0p72v_m40c.lib')
            os.symlink(v2_db1, nl / 'inv_tt_0p8v_25c.db')

            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL2.0', actor='test')

            orig_pin = PATH_CHECK_PLUGINS['LEF_LIBERTY_PIN_MATCH']
            pin_calls = []

            def spy_pin(ctx):
                pin_calls.append(1)
                return orig_pin(ctx)

            with patch.dict(PATH_CHECK_PLUGINS, {'LEF_LIBERTY_PIN_MATCH': spy_pin}):
                res = run_formal_check(work, 'V1', 'LIB_PART', nl_version='NL2.0', render=False)

            self.assertEqual(res['raw_reuse']['mode'], 'GRANULAR')
            self.assertGreaterEqual(res['raw_reuse']['reused_check_count'], 1)
            self.assertIn(raw_v2_name, res['raw_reuse']['source_checks'])
            self.assertEqual(len(pin_calls), 0, 'Layer 2 whole-view-slice MUST skip re-executing LEF_LIBERTY_PIN_MATCH')

            doc = read_json_readonly(Path(res['check']), 'formal_check_result_path')
            pin_c = next(c for c in doc['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH')
            pair_c = next(c for c in doc['checks'] if c['check_id'] == 'LIB_DB_PAIRING')
            self.assertEqual(pin_c['result'], 'PASS')
            self.assertEqual(pin_c.get('reused_from'), raw_v2_name)
            self.assertEqual(pair_c['result'], 'FAIL', 'Fresh MANIFEST check MUST catch missing .db!')
            self.assertNotIn('reused_from', pair_c)


if __name__ == '__main__':
    unittest.main()
