"""End-to-end tests for Formal NL link health (C), Effective-vs-Formal alignment (A), and Formal snapshot QoR checks (B)."""
import json
import os
from pathlib import Path
import tempfile
import unittest
import zipfile

from ai_lib_qor.application.formal_checks import (
    list_formal_checks,
    load_formal_check_bundle,
    run_formal_check,
)
from ai_lib_qor.application.formal_health import (
    evaluate_formal_alignment,
    evaluate_library_formal_health,
    summarize_workspace_formal_health,
)
from ai_lib_qor.application.minimal_checks import run_revision
from ai_lib_qor.application.path_acceptance import acceptance_status
from ai_lib_qor.application.path_query import PathDataQuery, find_latest_check
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.application.path_storage import clean_cache, storage_stats
from ai_lib_qor.cli import parser as cli_parser, run as cli_run
from ai_lib_qor.reporting.check_renderer import render_excel_from_check, render_excel_from_formal_check
from ai_lib_qor.reporting.html_report import render_check_html_report, render_formal_check_html_report
from ai_lib_qor.reporting.qor_views import build_check_view, build_formal_check_view, load_fact_object
from ai_lib_qor.versions.store import validate
from ai_lib_qor.workbench.path_app import create_path_app

_LEF_V1 = 'MACRO M1\n SIZE 2 BY 3 ;\n PIN A\n  DIRECTION INPUT ;\n END A\nEND M1\n'
_LEF_V2 = 'MACRO M1\n SIZE 3 BY 4 ;\n PIN A\n  DIRECTION INPUT ;\n END A\nEND M1\n'
_LIB_OK = 'library(demo) {\n cell(M1) {\n  pin(A) { direction : input; }\n }\n}\n'


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


class FormalChecksAndHealthTests(unittest.TestCase):
    def _build_fixture(self, tmp: Path):
        raw_root = tmp / 'RAW'
        nl_root = tmp / 'lib_NL2.5_3'
        work = tmp / 'work'

        # RAW v1.0 (matches Formal NL2.5.3)
        v1 = raw_root / 'TSMC' / 'sram_sp' / 'v1.0_20260101'
        lef1 = _write(v1 / 'lef' / 'sram_sp.lef', _LEF_V1)
        lib1 = _write(v1 / 'lib' / 'sram_sp_tt.lib', _LIB_OK)
        db1 = _write(v1 / 'db' / 'sram_sp_tt.db', 'dummy-db-v1')

        # Formal NL symlinks pointing to v1.0 + one NL_ONLY file
        (nl_root / 'sram_sp' / 'lef').mkdir(parents=True, exist_ok=True)
        (nl_root / 'sram_sp' / 'lib').mkdir(parents=True, exist_ok=True)
        (nl_root / 'sram_sp' / 'db').mkdir(parents=True, exist_ok=True)
        os.symlink(lef1, nl_root / 'sram_sp' / 'lef' / 'sram_sp.lef')
        os.symlink(lib1, nl_root / 'sram_sp' / 'lib' / 'sram_sp_tt.lib')
        os.symlink(db1, nl_root / 'sram_sp' / 'db' / 'sram_sp_tt.db')
        _write(nl_root / 'sram_sp' / 'README_NL_ONLY.txt', 'standalone note in NL')

        res = refresh_all(work, raw_root=raw_root, nl_root=nl_root, nl_version='NL2.5.3', actor='test')
        self.assertEqual(res['l1']['formal_created'], 1)
        self.assertEqual(res['l2']['initialized'], 1)
        return raw_root, nl_root, work

    def test_formal_health_alignment_and_static_check_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            raw_root, nl_root, work = self._build_fixture(tmp)

            # 1. C: Workspace & library Formal health (COMPLETE + 1 NL_ONLY)
            ws_h = summarize_workspace_formal_health(work)
            self.assertTrue(ws_h['has_observations'])
            self.assertEqual(ws_h['health_code'], 'WARNING')
            self.assertEqual(ws_h['totals']['matched'], 3)
            self.assertEqual(ws_h['totals']['unresolved'], 0)
            self.assertEqual(ws_h['totals']['nl_only'], 1)
            self.assertEqual(ws_h['nl_only_items'][0]['kind'], 'NL_ONLY:FILE')

            idx = PathDataQuery(work).index('TSMC', 'sram_sp')
            lib_h = evaluate_library_formal_health(work, 'TSMC', 'sram_sp', index=idx, revision='rev_0001')
            self.assertEqual(lib_h['alignment']['status'], 'ALIGNED')
            self.assertEqual(lib_h['alignment']['counts']['aligned'], 3)
            self.assertEqual(lib_h['alignment']['counts']['drifted'], 0)
            self.assertEqual(len(lib_h['observation']['likely_nl_only']), 1)

            # 2. B: Direct Formal NL snapshot check (single snapshot -> static plugins ONLY, no DIFF!)
            fres = run_formal_check(
                work,
                'TSMC',
                'sram_sp',
                nl_version='NL2.5.3',
                render=True,
                single_renderer=render_excel_from_formal_check,
            )
            self.assertEqual(fres['target_kind'], 'FORMAL_SNAPSHOT')
            self.assertFalse(fres['reused'])
            fcheck_path = Path(fres['check'])
            fexcel_path = Path(fres['excel'])
            self.assertTrue(fcheck_path.is_file())
            self.assertTrue(fexcel_path.is_file())

            # Validate schema + verify DIFF plugins were NOT executed on single snapshot
            fdoc = json.loads(fcheck_path.read_text(encoding='utf-8'))
            validate(fdoc, 'formal_check_result_path')
            # Binary .db is honestly NOT_CHECKED (PARTIAL state), while all executed static rules PASS!
            self.assertEqual(fdoc['summary']['failed_checks'], 0)
            self.assertEqual(fdoc['summary']['inconclusive_checks'], 0)
            self.assertEqual(fdoc['summary']['failed_files'], 0)
            self.assertTrue(all(c['result'] == 'PASS' for c in fdoc['checks']))
            self.assertIn('LEF_LIBERTY_PIN_MATCH', {c['check_id'] for c in fdoc['checks']})
            self.assertIn('LIB_DB_PAIRING', {c['check_id'] for c in fdoc['checks']})
            executed = set(fdoc['tooling']['plugins'])
            self.assertIn('LEF_LIBERTY_PIN_MATCH', executed)
            self.assertIn('LIB_DB_PAIRING', executed)
            self.assertNotIn('LEF_MACRO_DIFF', executed)
            self.assertNotIn('VERILOG_PARTIAL_DIFF', executed)
            self.assertNotIn('NETLIST_PARTIAL_DIFF', executed)
            self.assertEqual(fdoc['formal_health']['nl_only_count'], 1)
            self.assertEqual(fdoc['formal_health']['link_conflict_count'], 0)

            # Verify Excel workbook has 4 clean sheets
            with zipfile.ZipFile(fexcel_path) as zf:
                wb_xml = zf.read('xl/workbook.xml').decode('utf-8')
                for sh in ('00-NL体检总览', '01-规则与风险清单', '02-NL快照文件清单', '03-证据溯源'):
                    self.assertIn(sh, wb_xml)

            # Verify idempotent reuse when running again on unchanged snapshot
            fres2 = run_formal_check(work, 'TSMC', 'sram_sp', nl_version='NL2.5.3', render=False)
            self.assertTrue(fres2['reused'])
            self.assertEqual(fres2['check'], fres['check'])

            # Boundary #2: Formal check NEVER pollutes Effective latest_check.json or acceptance
            folder = work / 'libraries' / 'TSMC' / 'sram_sp'
            self.assertFalse((folder / 'latest_check.json').exists())
            self.assertTrue((folder / 'latest_formal_check_NL2.5.3.json').is_symlink())
            self.assertIsNone(find_latest_check(work, 'TSMC', 'sram_sp', revision='rev_0001'))
            acc = acceptance_status(work, 'TSMC', 'sram_sp')
            self.assertIsNone(acc['accepted_revision'])

            # Storage classification + orphan-facts protection for formal_check_*.json!
            st = storage_stats(work, vendor='TSMC', library='sram_sp')
            bk = st['libraries'][0]['files_by_kind']
            self.assertEqual(bk['formal'], 1)
            self.assertEqual(bk['check_json'], 1)
            self.assertGreaterEqual(bk['facts_pool'], 2)
            clean_res = clean_cache(work, vendor='TSMC', library='sram_sp', clean_excel=False, clean_orphan_facts=True, dry_run=False)
            self.assertEqual(clean_res['removed_count'], 0, 'Must NOT delete facts pool blobs referenced by formal_check_*.json')

            # Shared facts pool reuse: now run Effective check on rev_0001 -> must reuse existing fact_ca_* blobs!
            pool_before = {p.name: p.stat().st_mtime_ns for p in (folder / 'facts').glob('fact_ca_*.json.gz')}
            eff_res1 = run_revision(work, 'TSMC', 'sram_sp', 'rev_0001', render=False, single_renderer=render_excel_from_check)
            pool_after = {p.name: p.stat().st_mtime_ns for p in (folder / 'facts').glob('fact_ca_*.json.gz')}
            self.assertEqual(pool_before, pool_after, 'Effective check should reuse facts pool written by Formal check')
            self.assertTrue((folder / 'latest_check.json').is_symlink())

            # 3. A: Advance RAW to v2.0 (rev_0002) while Formal NL stays on v1.0 -> DRIFT, NOT quality FAIL!
            v2 = raw_root / 'TSMC' / 'sram_sp' / 'v2.0_20260110'
            _write(v2 / 'lef' / 'sram_sp.lef', _LEF_V2)
            _write(v2 / 'lib' / 'sram_sp_tt.lib', _LIB_OK)
            _write(v2 / 'db' / 'sram_sp_tt.db', 'dummy-db-v2')
            refresh_all(work, raw_root=raw_root, nl_root=nl_root, nl_version='NL2.5.3', actor='test')

            eff_res2 = run_revision(work, 'TSMC', 'sram_sp', 'rev_0002', render=False, single_renderer=render_excel_from_check)
            chk_view = build_check_view(work, 'TSMC', 'sram_sp', Path(eff_res2['check']).name)
            # Boundary #1: quality verdict is NOT FAIL due to NL drift!
            self.assertNotEqual(chk_view['quality']['code'], 'FAIL')
            fa = chk_view['formal_alignment']
            self.assertEqual(fa['status'], 'DRIFT')
            self.assertEqual(fa['counts']['drifted'], 3)
            self.assertEqual(fa['drifted_items'][0]['effective_version'], 'v2.0_20260110')
            self.assertEqual(fa['drifted_items'][0]['formal_version'], 'v1.0_20260101')

            # Offline HTML exports (both Effective with alignment + Formal check)
            eff_html = render_check_html_report(chk_view)
            self.assertIn('Formal NL 对齐核验', eff_html)
            self.assertIn('v2.0_20260110', eff_html)

            fview = build_formal_check_view(work, 'TSMC', 'sram_sp', fcheck_path.name)
            f_html = render_formal_check_html_report(fview)
            self.assertIn('Formal NL 快照离线体检报告', f_html)
            self.assertIn('NL2.5.3', f_html)

            # Facts drill-down via load_fact_object for formal_check_*.json
            parsed_row = next(r for r in fview['file_rows'] if r['fact_ref'])
            fact_obj, label, _ = load_fact_object(work, 'TSMC', 'sram_sp', check=fcheck_path.name, ref=parsed_row['fact_ref'])
            self.assertEqual(fact_obj['view'], parsed_row['view'])
            self.assertTrue(label)

    def test_broken_nl_symlink_partial_observation_and_cli_and_web_routes(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            raw_root, nl_root, work = self._build_fixture(tmp)

            # Introduce a broken symlink in NL root -> L1 reports PARTIAL without overwriting formal snapshot
            os.symlink('/nonexistent/missing.lef', nl_root / 'sram_sp' / 'lef' / 'broken_link.lef')
            res_partial = refresh_all(work, raw_root=raw_root, nl_root=nl_root, nl_version='NL2.5.3', actor='test')
            self.assertEqual(res_partial['l1']['formal_observation_status'], 'PARTIAL')

            ws_h = summarize_workspace_formal_health(work)
            self.assertEqual(ws_h['health_code'], 'ISSUES')
            self.assertEqual(ws_h['totals']['unresolved'], 1)
            self.assertEqual(ws_h['unresolved_items'][0]['reason'], 'UNRESOLVED')

            # CLI: formal-health (workspace & library) and check-formal
            p = cli_parser()
            cli_ws = cli_run(p.parse_args(['formal-health', '--work', str(work)]))
            self.assertEqual(cli_ws['health_code'], 'ISSUES')
            cli_lib = cli_run(p.parse_args(['formal-health', '--work', str(work), '--vendor', 'TSMC', '--library', 'sram_sp']))
            self.assertEqual(cli_lib['observation']['status'], 'PARTIAL')

            cli_fc = cli_run(p.parse_args(['check-formal', '--work', str(work), '--vendor', 'TSMC', '--library', 'sram_sp', '--no-excel']))
            self.assertEqual(cli_fc['target_kind'], 'FORMAL_SNAPSHOT')
            self.assertEqual(cli_fc['formal_health']['observation_status'], 'PARTIAL')
            self.assertEqual(cli_fc['formal_health']['unresolved_count'], 1)
            fc_name = Path(cli_fc['check']).name

            # Web routes & APIs smoke test
            app = create_path_app(work)
            client = app.test_client()

            r_ov = client.get('/?view=layers')
            self.assertEqual(r_ov.status_code, 200)
            summary_section = r_ov.get_data(as_text=True).split('id="workspace-formal-health"', 1)[1].split('</section>', 1)[0]
            self.assertIn('Formal (NL) 来源核验', summary_section)
            self.assertNotIn('broken_link.lef', summary_section)
            group_id = ws_h['issue_groups'][0]['id']
            issues = client.get('/path/formal', query_string={'tab': 'external', 'nl_version': 'NL2.5.3', 'issue': group_id})
            self.assertEqual(issues.status_code, 200)
            self.assertIn('broken_link.lef', issues.get_data(as_text=True))

            r_lib = client.get('/path/library?vendor=TSMC&library=sram_sp')
            self.assertEqual(r_lib.status_code, 200)
            lib_html = r_lib.get_data(as_text=True)
            self.assertIn('Formal (NL) 检查与对账', lib_html)
            self.assertIn(fc_name, lib_html)

            r_fv = client.get(f'/path/formal/check/view?vendor=TSMC&library=sram_sp&name={fc_name}')
            self.assertEqual(r_fv.status_code, 200)
            fv_html = r_fv.get_data(as_text=True)
            self.assertIn('Formal (NL) 检查', fv_html)
            self.assertIn('PARTIAL', fv_html)

            r_fhtml = client.get(f'/path/formal/check/export.html?vendor=TSMC&library=sram_sp&name={fc_name}')
            self.assertEqual(r_fhtml.status_code, 200)
            self.assertIn('Formal NL 快照离线体检报告', r_fhtml.get_data(as_text=True))

            # Lazy on-demand Excel download for formal_check_*.xlsx
            fxlsx_name = Path(fc_name).with_suffix('.xlsx').name
            r_fx = client.get(f'/path/artifact?vendor=TSMC&library=sram_sp&name={fxlsx_name}')
            self.assertEqual(r_fx.status_code, 200)
            self.assertGreater(len(r_fx.data), 1000)
            r_fx.close()

            # Read-only APIs
            r_api_h = client.get('/api/v1/formal/health')
            self.assertEqual(r_api_h.status_code, 200)
            self.assertEqual(r_api_h.get_json()['totals']['unresolved'], 1)

            r_api_lh = client.get('/api/v1/formal/health?vendor=TSMC&library=sram_sp')
            self.assertEqual(r_api_lh.status_code, 200)
            self.assertEqual(r_api_lh.get_json()['alignment']['status'], 'ALIGNED')

            r_api_fc = client.get('/api/v1/formal/checks?vendor=TSMC&library=sram_sp')
            self.assertEqual(r_api_fc.status_code, 200)
            self.assertEqual(len(r_api_fc.get_json()['checks']), 1)

    def test_optional_cross_snapshot_diff_and_intra_snapshot_conflict(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            raw_root, nl_root, work = self._build_fixture(tmp)

            # Add v2.0 and update NL symlink to v2.0 -> produces 2nd snapshot for NL2.5.3
            v2 = raw_root / 'TSMC' / 'sram_sp' / 'v2.0_20260110'
            lef2 = _write(v2 / 'lef' / 'sram_sp.lef', _LEF_V2)
            lib2 = _write(v2 / 'lib' / 'sram_sp_tt.lib', _LIB_OK)
            db2 = _write(v2 / 'db' / 'sram_sp_tt.db', 'dummy-db-v2')
            (nl_root / 'sram_sp' / 'lef' / 'sram_sp.lef').unlink()
            (nl_root / 'sram_sp' / 'lib' / 'sram_sp_tt.lib').unlink()
            (nl_root / 'sram_sp' / 'db' / 'sram_sp_tt.db').unlink()
            os.symlink(lef2, nl_root / 'sram_sp' / 'lef' / 'sram_sp.lef')
            os.symlink(lib2, nl_root / 'sram_sp' / 'lib' / 'sram_sp_tt.lib')
            os.symlink(db2, nl_root / 'sram_sp' / 'db' / 'sram_sp_tt.db')

            refresh_all(work, raw_root=raw_root, nl_root=nl_root, nl_version='NL2.5.3', actor='test')
            snaps = evaluate_library_formal_health(work, 'TSMC', 'sram_sp')['snapshots']
            self.assertEqual(len(snaps), 2)
            newest_id, older_id = snaps[0]['snapshot_id'], snaps[1]['snapshot_id']

            # Optional explicit baseline snapshot -> runs DIFF plugins and detects LEF SIZE change
            diff_res = run_formal_check(
                work,
                'TSMC',
                'sram_sp',
                snapshot_id=newest_id,
                baseline_snapshot_id=older_id,
                render=False,
            )
            diff_doc = json.loads(Path(diff_res['check']).read_text(encoding='utf-8'))
            self.assertIn('LEF_MACRO_DIFF', diff_doc['tooling']['plugins'])
            self.assertGreaterEqual(diff_doc['summary']['files_with_confirmed_content_change'], 1)

            # Intra-snapshot duplicate link conflict -> flagged cleanly as FORMAL_SNAPSHOT_LINK_CONFLICT FAIL
            os.symlink(lef2, nl_root / 'sram_sp' / 'lef' / 'sram_sp_alias.lef')
            refresh_all(work, raw_root=raw_root, nl_root=nl_root, nl_version='NL2.5.3', actor='test')
            snaps3 = evaluate_library_formal_health(work, 'TSMC', 'sram_sp')['snapshots']
            conflict_res = run_formal_check(work, 'TSMC', 'sram_sp', snapshot_id=snaps3[0]['snapshot_id'], render=False)
            self.assertEqual(conflict_res['quality_code'], 'FAIL')
            cdoc = json.loads(Path(conflict_res['check']).read_text(encoding='utf-8'))
            self.assertEqual(cdoc['formal_health']['link_conflict_count'], 1)
            self.assertTrue(any(c['check_id'] == 'FORMAL_SNAPSHOT_LINK_CONFLICT' and c['result'] == 'FAIL' for c in cdoc['checks']))


if __name__ == '__main__':
    unittest.main()
