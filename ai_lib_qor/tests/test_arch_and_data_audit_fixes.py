"""Regression tests for P0 & P1 Architecture and Data-Lineage Audit fixes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from openpyxl import load_workbook

from ai_lib_qor.agent.proposals import ProposalConflictError, apply_proposal, preview_proposal
from ai_lib_qor.application.formal_catalog import _compute_promotion_readiness, _extract_specs_from_pool_blob
from ai_lib_qor.application.formal_checks import (
    is_formal_snapshot_check_fresh,
    list_formal_checks,
    run_formal_check,
)
from ai_lib_qor.application.ip_partition import partition_library_ips
from ai_lib_qor.application.minimal_checks import run_revision
from ai_lib_qor.application.minimal_file_index import refresh_index
from ai_lib_qor.application.path_acceptance import accept_revision
from ai_lib_qor.application.path_config import (
    load_corner_table_config,
    load_path_config,
    update_library_config,
    update_workspace_config,
)
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.application.path_storage import clean_cache
from ai_lib_qor.reporting._report_enrichment import (
    build_formal_narrative_zh,
    compute_parse_coverage_stats,
    compute_substantive_change_stats,
    summarize_blocker_lines,
)
from ai_lib_qor.reporting.check_renderer import render_excel_from_formal_check
from ai_lib_qor.reporting.qor_views import build_check_view
from ai_lib_qor.reporting.single_rev_summary import _read_effective_origin_map
from ai_lib_qor.versions.store import read_json_readonly
from ai_lib_qor.workbench.path_app import create_path_app

_LEF_V1 = 'MACRO CELL_A\n SIZE 10 BY 20 ;\n PIN CLK\n  DIRECTION INPUT ;\n END CLK\nEND CELL_A\n'
_LEF_V2 = 'MACRO CELL_A\n SIZE 12 BY 24 ;\n PIN CLK\n  DIRECTION INPUT ;\n END CLK\n PIN BIST_EN\n  DIRECTION INPUT ;\n END BIST_EN\nEND CELL_A\n'
_LIB_V1 = 'library(demo_ss) {\n cell(CELL_A) {\n  pin(CLK) { direction : input; }\n }\n}\n'
_LIB_V2 = 'library(demo_ss) {\n cell(CELL_A) {\n  pin(CLK) { direction : input; }\n  pin(BIST_EN) { direction : input; }\n }\n}\n'


def _w(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


class TestArchitectureAndDataAuditFixes(unittest.TestCase):
    def test_p0_1_formal_narrative_and_excel_report_real_substantive_diff_and_compare_route_200(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw, nl, work = root / 'raw', root / 'NL2.0', root / 'work'
            lef1 = _w(raw / 'V1' / 'LIB1' / '20261001_v1' / 'lef' / 'a.lef', _LEF_V1)
            lib1 = _w(raw / 'V1' / 'LIB1' / '20261001_v1' / 'lib' / 'a_ss.lib', _LIB_V1)
            nl.mkdir()
            os.symlink(lef1, nl / 'a.lef')
            os.symlink(lib1, nl / 'a_ss.lib')
            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL2.0', actor='test')

            lef2 = _w(raw / 'V1' / 'LIB1' / '20261101_v2' / 'lef' / 'a.lef', _LEF_V2)
            lib2 = _w(raw / 'V1' / 'LIB1' / '20261101_v2' / 'lib' / 'a_ss.lib', _LIB_V2)
            (nl / 'a.lef').unlink()
            (nl / 'a_ss.lib').unlink()
            os.symlink(lef2, nl / 'a.lef')
            os.symlink(lib2, nl / 'a_ss.lib')
            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL2.0', actor='test')

            res = run_formal_check(work, 'V1', 'LIB1', nl_version='NL2.0', baseline_snapshot_id='auto', render=False)
            chk_name = Path(res['check']).name
            doc = read_json_readonly(Path(res['check']), 'formal_check_result_path')
            self.assertGreater(len(doc['changes']), 0)

            sub_st = compute_substantive_change_stats(doc)
            self.assertGreater(sub_st['substantive_diff_files'], 0)
            narr, _ = build_formal_narrative_zh(
                doc,
                parse_stats=compute_parse_coverage_stats(doc),
                substantive=sub_st,
                blockers=summarize_blocker_lines(doc),
            )
            self.assertNotIn('未检出实质对象变更', narr)
            self.assertIn('工程内容变化', narr)

            xlsx = render_excel_from_formal_check(work, 'V1', 'LIB1', chk_name)
            wb = load_workbook(xlsx)
            ws0 = wb['00-NL体检总览']
            txt = '\n'.join(str(c.value or '') for row in ws0.iter_rows() for c in row)
            self.assertIn(f"实质差异文件 {sub_st['substantive_diff_files']} 份", txt)
            self.assertNotIn('实质差异文件 0 份', txt)

            # P1-5: /path/facts/compare MUST return 200 OK for formal_check_*.json!
            comp = doc['comparisons'][0]
            app = create_path_app(work)
            client = app.test_client()
            resp = client.get(
                f"/path/facts/compare?vendor=V1&library=LIB1&check={chk_name}"
                f"&old={comp['facts_refs'][0]}&new={comp['facts_refs'][1]}"
            )
            self.assertEqual(resp.status_code, 200)

    def test_p0_2_raw_reuse_blocks_stale_pass_across_params_and_parser_upgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw, nl, work = root / 'raw', root / 'NL2.0', root / 'work'
            lef1 = _w(raw / 'V1' / 'LIB2' / 'v1' / 'lef' / 'a.lef', _LEF_V1)
            lib1 = _w(raw / 'V1' / 'LIB2' / 'v1' / 'lib' / 'a_ss.lib', _LIB_V1)
            nl.mkdir()
            os.symlink(lef1, nl / 'a.lef')
            os.symlink(lib1, nl / 'a_ss.lib')
            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL2.0', actor='test')

            # Run RAW check WITH custom plugin_params, then REMOVE custom plugin_params
            update_library_config(work, 'V1', 'LIB2', {
                'check_plugin_params': {'LEF_LIBERTY_PIN_MATCH': {'multi_lef_policy': 'check_all_variants'}},
            })
            run_revision(work, 'V1', 'LIB2', 'rev_0001', render=False)
            update_library_config(work, 'V1', 'LIB2', {'inherit_check_plugin_params': True})

            f_res = run_formal_check(work, 'V1', 'LIB2', nl_version='NL2.0', render=False)
            self.assertEqual(f_res['raw_reuse']['mode'], 'NONE', 'MUST NOT reuse RAW check run with different plugin_params!')
            self.assertEqual(f_res['raw_reuse']['reused_check_count'], 0)

            # Now run RAW check with matching default params, then simulate a parser upgrade!
            run_revision(work, 'V1', 'LIB2', 'rev_0001', render=False)
            with patch('ai_lib_qor.application.formal_checks.parser_signature', return_value='LEF:bumped-9.9'):
                fresh, _, reason = is_formal_snapshot_check_fresh(work, 'V1', 'LIB2', nl_version='NL2.0')
                self.assertFalse(fresh)
                self.assertEqual(reason, 'PARSER_SIGNATURE_CHANGED')
                f_up = run_formal_check(work, 'V1', 'LIB2', nl_version='NL2.0', render=False)
                self.assertEqual(f_up['raw_reuse']['mode'], 'NONE', 'MUST NOT reuse RAW check across parser upgrade!')

    def test_p0_3_and_p0_9_multitrack_formal_isolation_list_filter_and_promotion_readiness(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw, nl, work = root / 'raw', root / 'NL2.0', root / 'work'
            lef_a = _w(raw / 'V1' / 'COMBO' / '20261001_ipA_v1' / 'lef' / 'ipA.lef', _LEF_V1)
            lib_a = _w(raw / 'V1' / 'COMBO' / '20261001_ipA_v1' / 'lib' / 'ipA_ss.lib', _LIB_V1)
            lef_b = _w(raw / 'V1' / 'COMBO' / '20261002_ipB_v1' / 'lef' / 'ipB.lef', _LEF_V2)
            lib_b = _w(raw / 'V1' / 'COMBO' / '20261002_ipB_v1' / 'lib' / 'ipB_ss.lib', _LIB_V2)
            nl.mkdir()
            for src in (lef_a, lib_a, lef_b, lib_b):
                os.symlink(src, nl / src.name)

            # Configure multi-track library BEFORE refresh
            work.mkdir()
            (work / 'path_sources.json').write_text(json.dumps({
                'raw_root': str(raw),
                'libraries': {'V1': {'COMBO': {'ip_type': 'SRAM', 'ip_list': ['ipA', 'ipB']}}},
            }), encoding='utf-8')
            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL2.0', actor='test')
            partition_library_ips(work, 'V1', 'COMBO')
            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL2.0', actor='test')

            # P0-9: Multi-track Promotion Readiness must NOT return NO_RAW_REV
            accept_revision(work, 'V1', 'COMBO', 'rev_0001', business_ip='ipA', actor='lead', reason='ok')
            accept_revision(work, 'V1', 'COMBO', 'rev_0001', business_ip='ipB', actor='lead', reason='ok')
            pr = _compute_promotion_readiness(work, 'V1', 'COMBO', 'NL2.0')
            self.assertNotEqual(pr['status'], 'NO_RAW_REV')
            self.assertEqual(pr['status'], 'SYNCED')

            # P0-9b: CDL/SPICE subcircuits extraction
            specs = _extract_specs_from_pool_blob(
                {'view': 'CDL', 'objects': {'subcircuits': [{'name': 'SRAM_SUB', 'ports': ['A', 'B']}]}},
                'top.cdl',
            )
            self.assertEqual(specs['macros'], ['SRAM_SUB'])
            self.assertEqual(specs['macro_count'], 1)

            # P0-3: Delete file_index.json -> run Formal check for ipA -> MUST still isolate ipA ONLY!
            idx_path = work / 'libraries' / 'V1' / 'COMBO' / 'file_index.json'
            idx_path.unlink()
            res_a = run_formal_check(work, 'V1', 'COMBO', nl_version='NL2.0', business_ip='ipA', render=False)
            doc_a = read_json_readonly(Path(res_a['check']), 'formal_check_result_path')
            self.assertEqual(doc_a['business_ip'], 'ipA')
            paths_a = {f['path'] for f in doc_a['files']}
            self.assertTrue(all('ipA' in p for p in paths_a), f'ipB leaked into ipA Formal check: {paths_a}')
            self.assertFalse(any('ipB' in p for p in paths_a))

            # list_formal_checks(business_ip=None) MUST exclude per-IP track checks!
            self.assertEqual(list_formal_checks(work, 'V1', 'COMBO', nl_version='NL2.0'), [])
            self.assertEqual(len(list_formal_checks(work, 'V1', 'COMBO', nl_version='NL2.0', business_ip='ipA')), 1)
            self.assertEqual(len(list_formal_checks(work, 'V1', 'COMBO', nl_version='NL2.0', include_tracks=True)), 1)

    def test_p0_4_and_p0_5_qor_views_cache_invalidation_and_effective_origin_map(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw, nl, work = root / 'raw', root / 'NL2.0', root / 'work'
            lef1 = _w(raw / 'V1' / 'LIB4' / 'v1' / 'lef' / 'a.lef', _LEF_V1)
            lib1 = _w(raw / 'V1' / 'LIB4' / 'v1' / 'lib' / 'a_ss.lib', _LIB_V1)
            nl.mkdir()
            os.symlink(lef1, nl / 'a.lef')
            os.symlink(lib1, nl / 'a_ss.lib')
            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL2.0', actor='test')

            # P0-5: _read_effective_origin_map MUST parse real effective_operations.tsv columns!
            omap = _read_effective_origin_map(work, 'V1', 'LIB4')
            self.assertIn('rev_0001', omap)
            self.assertTrue(omap['rev_0001']['action'])

            # P0-4: build_check_view cache MUST invalidate immediately after accept_revision!
            chk = run_revision(work, 'V1', 'LIB4', 'rev_0001', render=False)
            cname = Path(chk['check']).name
            v1 = build_check_view(work, 'V1', 'LIB4', cname)
            self.assertIsNone(v1['single_rev_summary']['accepted_revision'])

            accept_revision(work, 'V1', 'LIB4', 'rev_0001', actor='lead', reason='signed')
            v2 = build_check_view(work, 'V1', 'LIB4', cname)
            self.assertEqual(v2['single_rev_summary']['accepted_revision'], 'rev_0001', 'qor_views cache stayed stale after accept_revision!')

    def test_p0_6_and_p0_7_and_p1_1_formal_settings_lock_proposals_and_path_normalization(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw, nl, work = root / 'raw', root / 'NL2.0', root / 'work'
            lef1 = _w(raw / 'V1' / 'LIB7' / '20261001_v1' / 'pkg' / 'lef' / 'a.lef', _LEF_V1)
            lib1 = _w(raw / 'V1' / 'LIB7' / '20261001_v1' / 'pkg' / 'lib' / 'a_ss.lib', _LIB_V1)
            nl.mkdir()
            os.symlink(lef1, nl / 'a.lef')
            os.symlink(lib1, nl / 'a_ss.lib')
            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL2.0', actor='test')

            # P0-6: Concurrent /api/v1/formal/settings + update_workspace_config loses zero keys
            app = create_path_app(work)
            errors = []

            def worker_api():
                try:
                    c = app.test_client()
                    with c.session_transaction() as sess:
                        sess['csrf'] = 'tok'
                    for flag in (True, False, True):
                        r = c.post('/api/v1/formal/settings', json={'trust_raw_stat_for_formal': flag}, headers={'X-CSRF-Token': 'tok'})
                        assert r.status_code == 200
                except Exception as exc:
                    errors.append(exc)

            def worker_cfg():
                try:
                    for tail in (3, 4, 5):
                        update_workspace_config(work, {'initial_delivery_tail': tail})
                except Exception as exc:
                    errors.append(exc)

            t1 = threading.Thread(target=worker_api)
            t2 = threading.Thread(target=worker_cfg)
            t1.start()
            t2.start()
            t1.join()
            t2.join()
            self.assertEqual(errors, [])
            final_cfg = load_path_config(work)
            self.assertEqual(final_cfg.get('initial_delivery_tail'), 5)
            self.assertTrue(final_cfg.get('trust_raw_stat_for_formal'))

            # P0-7a: corner_acceptance proposal apply works cleanly!
            from ai_lib_qor.agent.proposals import _target_fingerprint
            corner_doc = {
                'schema_version': 'decision_proposal.v1',
                'proposal_id': 'prop_corner_1',
                'target_kind': 'corner_acceptance',
                'vendor': 'V1',
                'library': 'LIB7',
                'expected_fingerprint': _target_fingerprint(work, 'corner_acceptance', 'V1', 'LIB7'),
                'rationale': 'Add basic group',
                'evidence_refs': ['corner_acceptance.json'],
                'operations': [{'op': 'upsert_group', 'key': 'BASIC', 'value': ['ss_0p7v_125c']}],
            }
            preview_proposal(work, corner_doc)
            apply_proposal(work, corner_doc, confirmed=True, actor='tester')
            ct = load_corner_table_config(work)
            self.assertTrue(ct['exists'])
            self.assertEqual(ct['table']['groups']['BASIC'], ['ss_0p7v_125c'])

            # P0-7b: library_config CAS detects nested skip_parse_views drift!
            cfg_doc = {
                'schema_version': 'decision_proposal.v1',
                'proposal_id': 'prop_cfg_1',
                'target_kind': 'library_config',
                'vendor': 'V1',
                'library': 'LIB7',
                'expected_fingerprint': _target_fingerprint(work, 'library_config', 'V1', 'LIB7'),
                'rationale': 'Update skip views',
                'evidence_refs': ['path_sources.json'],
                'operations': [{'op': 'set', 'key': 'skip_parse_views', 'value': ['GDS']}],
            }
            preview_proposal(work, cfg_doc)
            update_library_config(work, 'V1', 'LIB7', {'skip_parse_views': ['SPICE']})
            with self.assertRaises(ProposalConflictError):
                apply_proposal(work, cfg_doc, confirmed=True, actor='tester')

            # P0-7c: ip_partition proposal apply works cleanly!
            update_library_config(work, 'V1', 'LIB7', {'ip_list': ['ipX', 'ipY']})
            part_prop = {
                'schema_version': 'decision_proposal.v1',
                'proposal_id': 'prop_part_1',
                'target_kind': 'ip_partition',
                'vendor': 'V1',
                'library': 'LIB7',
                'expected_fingerprint': _target_fingerprint(work, 'ip_partition', 'V1', 'LIB7'),
                'rationale': 'Assign 20261001_v1 to ipX',
                'evidence_refs': ['ip_partition.json'],
                'operations': [{'op': 'assign_version', 'version': '20261001_v1', 'business_ip': 'ipX'}],
            }
            preview_proposal(work, part_prop)
            apply_proposal(work, part_prop, confirmed=True, actor='tester')
            part_doc = read_json_readonly(work / 'libraries' / 'V1' / 'LIB7' / 'ip_partition.json', 'ip_partition')
            self.assertIn('20261001_v1', part_doc['tracks']['ipX'])

            # P1-1: path_normalization change (disabling normalization changes strip_prefix 'pkg' -> '')
            # MUST invalidate manifest AND rebuild L3 cleanly without ValueError deadlock!
            update_workspace_config(work, {'path_normalization': {'enabled': False}})
            r_idx = refresh_index(work, 'V1', 'LIB7', force_verify=False)
            self.assertEqual(r_idx['state'], 'UPDATED')
            self.assertFalse(r_idx['skipped_rebuild'])
            r_idx2 = refresh_index(work, 'V1', 'LIB7', force_verify=True)
            self.assertEqual(r_idx2['state'], 'UNCHANGED')

    def test_p1_4_clean_orphan_facts_protects_policy_a_archived_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw, nl, work = root / 'raw', root / 'NL2.0', root / 'work'
            lef1 = _w(raw / 'V1' / 'LIBA' / 'v1' / 'lef' / 'a.lef', _LEF_V1)
            lib1 = _w(raw / 'V1' / 'LIBA' / 'v1' / 'lib' / 'a_ss.lib', _LIB_V1)
            nl.mkdir()
            os.symlink(lef1, nl / 'a.lef')
            os.symlink(lib1, nl / 'a_ss.lib')
            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL2.0', actor='test')
            chk = run_revision(work, 'V1', 'LIBA', 'rev_0001', render=False)
            chk_path = Path(chk['check'])
            # Simulate Policy A archiving the check JSON into work/archive/<ts>/V1/LIBA/default/
            arch_dir = work / 'archive' / '20261207T000000Z_轨道重建' / 'V1' / 'LIBA' / 'default'
            arch_dir.mkdir(parents=True)
            arch_chk = arch_dir / chk_path.name
            chk_path.rename(arch_chk)
            res = clean_cache(work, clean_excel=False, clean_orphan_facts=True, dry_run=False)
            self.assertEqual(res['removed_count'], 0, 'clean_orphan_facts MUST NOT delete pool blobs referenced by work/archive/!')

    def test_job_worker_formal_stage_without_vendor_and_preview_restore_and_routes_intact(self):
        from ai_lib_qor.application.minimal_effective import preview_restore
        from ai_lib_qor.workbench.job_worker import _run_spec

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw, nl, work = root / 'raw', root / 'NL2.0', root / 'work'
            lef1 = _w(raw / 'V1' / 'LIBW' / '20261001_v1' / 'lef' / 'a.lef', _LEF_V1)
            lib1 = _w(raw / 'V1' / 'LIBW' / '20261001_v1' / 'lib' / 'a_ss.lib', _LIB_V1)
            nl.mkdir()
            os.symlink(lef1, nl / 'a.lef')
            os.symlink(lib1, nl / 'a_ss.lib')
            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL2.0', actor='test')

            # Second delivery for preview_restore test
            _w(raw / 'V1' / 'LIBW' / '20261101_v2' / 'lef' / 'a.lef', _LEF_V2)
            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL2.0', actor='test')

            # 1) Regression for screenshot bug: check_formal_stage spec has NO vendor/library!
            stage_res = _run_spec({
                'work': str(work),
                'task': 'check_formal_stage',
                'nl_version': 'NL2.0',
                'baseline_mode': 'auto',
                'only_pending': True,
                'lazy_excel': True,
            })
            self.assertEqual(stage_res['checked'], 1)
            self.assertEqual(stage_res['errors'], 0)

            # 2) Shared preview_restore() works identically via Python & HTTP API
            pr = preview_restore(work, 'V1', 'LIBW', 'rev_0001')
            self.assertEqual(pr['parent'], 'rev_0002')
            self.assertEqual(len(pr['changes']), 1)

            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown)
            # Verify all domain-split API routes are registered
            rules = {r.rule for r in app.url_map.iter_rules()}
            for must_exist in (
                '/api/v1/catalog/summary',
                '/api/v1/formal/overview',
                '/api/v1/formal/settings',
                '/api/v1/config',
                '/api/v1/jobs/check',
                '/api/v1/effective/preview',
            ):
                self.assertIn(must_exist, rules)
            client = app.test_client()
            with client.session_transaction() as sess:
                sess['csrf'] = 'tok-restore'
            resp = client.post(
                '/api/v1/effective/preview',
                json={'vendor': 'V1', 'library': 'LIBW', 'action': 'restore', 'revision': 'rev_0001'},
                headers={'X-CSRF-Token': 'tok-restore'},
            )
            self.assertEqual(resp.status_code, 200)
            body = resp.get_json()
            self.assertEqual(body['parent'], 'rev_0002')
            self.assertEqual(len(body['changes']), 1)

    def test_p0_1_eda_script_jinja_sandbox_and_output_dir_validation(self):
        from jinja2.exceptions import SecurityError
        from ai_lib_qor.agent.proposals import preview_proposal
        from ai_lib_qor.reporting.eda_scripts import render_eda_script

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw, nl, work = root / 'raw', root / 'NL1.0', root / 'work'
            _w(raw / 'V1' / 'LIBS' / '20261001_v1' / 'lef' / 'a.lef', _LEF_V1)
            _w(raw / 'V1' / 'LIBS' / '20261001_v1' / 'lib' / 'a_ss.lib', _LIB_V1)
            nl.mkdir()
            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL1.0', actor='test')

            # 1) Unsafe output_dir rejected
            for bad_out in ('./run; rm -rf /', './run$(id)', './run"bad', './run\necho hi'):
                with self.assertRaisesRegex(ValueError, 'output_dir'):
                    render_eda_script(work, 'V1', 'LIBS', template='pt_check', output_dir=bad_out)

            # 2) Malicious workspace template blocked at render time by SandboxedEnvironment / DictLoader
            tpl_dir = work / 'script_templates'
            tpl_dir.mkdir(parents=True, exist_ok=True)
            (tpl_dir / 'evil_ssti.csh.j2').write_text('{{ ().__class__.__mro__ }}\n', encoding='utf-8')
            with self.assertRaises(SecurityError):
                render_eda_script(work, 'V1', 'LIBS', template='evil_ssti')

            # 3) Proposal preview blocks both private attribute access and external {% include %}
            for bad_tpl in ('{{ ().__class__.__mro__ }}', '{% include "/etc/passwd" %}'):
                prop = {
                    'schema_version': 'decision_proposal.v1',
                    'proposal_id': 'prop_bad_tpl_01',
                    'vendor': 'V1',
                    'library': 'LIBS',
                    'target_kind': 'script_template',
                    'rationale': 'test sandbox guard',
                    'evidence_refs': ['script_templates/x.csh.j2'],
                    'expected_fingerprint': 'MISSING',
                    'operations': [{'op': 'upsert_template', 'template_name': 'bad_tpl', 'content': bad_tpl}],
                }
                with self.assertRaisesRegex(ValueError, '安全限制'):
                    preview_proposal(work, prop)

    def test_p0_2_formal_check_business_ip_without_physical_index(self):
        from ai_lib_qor.application.formal_checks import run_formal_check
        from ai_lib_qor.application.ip_partition import partition_library_ips

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw, nl, work = root / 'raw', root / 'NL3.0', root / 'work'
            lef_a = _w(raw / 'V1' / 'COMBO' / '20261001_ipa_v1' / 'lef' / 'ipa.lef', _LEF_V1)
            lib_a = _w(raw / 'V1' / 'COMBO' / '20261001_ipa_v1' / 'lib' / 'ipa_ss.lib', _LIB_V1)
            lef_b = _w(raw / 'V1' / 'COMBO' / '20261002_ipb_v1' / 'lef' / 'ipb.lef', _LEF_V2)
            nl.mkdir()
            os.symlink(lef_a, nl / 'ipa.lef')
            os.symlink(lib_a, nl / 'ipa_ss.lib')
            os.symlink(lef_b, nl / 'ipb.lef')
            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL3.0', actor='test')
            update_library_config(work, 'V1', 'COMBO', {'ip_list': ['IPA', 'IPB']})
            partition_library_ips(work, 'V1', 'COMBO')

            # Remove file_index.json so run_formal_snapshot_check takes the physical_index is None branch!
            idx_path = work / 'libraries' / 'V1' / 'COMBO' / 'file_index.json'
            if idx_path.exists():
                idx_path.unlink()

            res = run_formal_check(work, 'V1', 'COMBO', nl_version='NL3.0', business_ip='IPA', render=False)
            chk_doc = json.loads(Path(res['check']).read_text(encoding='utf-8'))
            paths = {f['path'] for f in chk_doc['files']}
            self.assertIn('lef/ipa.lef', paths, 'Formal check for business_ip without file_index.json MUST NOT be empty!')
            self.assertIn('lib/ipa_ss.lib', paths)
            self.assertNotIn('lef/ipb.lef', paths)

    def test_p0_3_jobs_stderr_non_deadlock_and_submit_failure_releases_lease(self):
        import subprocess
        import sys
        from unittest.mock import patch
        from ai_lib_qor.workbench.jobs import JobManager

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / 'work'
            work.mkdir()
            jm = JobManager(max_workers=2, work_root=work)
            self.addCleanup(jm.shutdown)

            # 1) Subprocess writing 256KB to stderr before stdout JSON must NOT deadlock
            real_popen = subprocess.Popen
            script = (
                "import json, sys; "
                "sys.stdin.read(); "
                "sys.stderr.write('X' * 262144); sys.stderr.flush(); "
                "print(json.dumps({'event': 'result', 'data': {'ok': True}}), flush=True)"
            )

            def _fake_popen(cmd, **kwargs):
                return real_popen([sys.executable, '-c', script], **kwargs)

            with patch('ai_lib_qor.workbench.jobs.subprocess.Popen', side_effect=_fake_popen):
                rec = jm.submit_subprocess('test_stderr', '256KB stderr', {'task': 'noop'}, scope_key='stderr_test')
                for _ in range(100):
                    cur = jm.get(rec['job_id'])
                    if cur and cur['status'] in ('SUCCEEDED', 'FAILED', 'CANCELLED'):
                        break
                    import time
                    time.sleep(0.05)
                self.assertEqual(cur['status'], 'SUCCEEDED')
                self.assertEqual(cur['result'], {'ok': True})

            # 2) Executor submit failure must release disk scope lease immediately
            class _BrokenExec:
                def submit(self, *a, **kw):
                    raise RuntimeError('executor closed')

            with patch.object(jm, '_get_executor', return_value=_BrokenExec()):
                with self.assertRaisesRegex(RuntimeError, 'executor closed'):
                    jm.submit('test_fail', 'broken', lambda r, c: None, scope_key='lease_recovery')

            # Submitting again with the same scope_key MUST succeed (no leaked lease!)
            rec2 = jm.submit('test_ok', 'recovered', lambda r, c: {'recovered': True}, scope_key='lease_recovery')
            for _ in range(100):
                cur2 = jm.get(rec2['job_id'])
                if cur2 and cur2['status'] in ('SUCCEEDED', 'FAILED', 'CANCELLED'):
                    break
                import time
                time.sleep(0.05)
            self.assertEqual(cur2['status'], 'SUCCEEDED')

    def test_p0_4_and_p1_config_schema_digests_freshness_and_proposal_audit(self):
        from ai_lib_qor.agent.proposals import apply_proposal, preview_proposal
        from ai_lib_qor.application.catalog_projection import is_projection_fresh_readonly, rebuild_catalog
        from ai_lib_qor.application.path_config import (
            config_check_policy_digests,
            effective_path_normalization,
            load_path_config,
            save_corner_table_config,
            save_path_config,
        )
        from ai_lib_qor.checks.path_plugins import PATH_CHECK_PLUGIN_META

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw, nl, work = root / 'raw', root / 'NL1.0', root / 'work'
            _w(raw / 'V1' / 'LIBC' / '20261001_v1' / 'lef' / 'a.lef', _LEF_V1)
            _w(raw / 'V1' / 'LIBC' / '20261001_v1' / 'lib' / 'a_ss.lib', _LIB_V1)
            nl.mkdir()
            refresh_all(work, raw_root=raw, nl_root=nl, nl_version='NL1.0', actor='test')

            # 1) update_library_config persists path_normalization & inherit_path_normalization
            update_library_config(work, 'V1', 'LIBC', {
                'path_normalization': {'enabled': True, 'strip_prefixes': ['v1/']},
            })
            eff_pn = effective_path_normalization(work, 'V1', 'LIBC')
            self.assertIn('v1', eff_pn['strip_prefixes'])
            update_library_config(work, 'V1', 'LIBC', {'inherit_path_normalization': True})
            self.assertNotIn('v1', effective_path_normalization(work, 'V1', 'LIBC')['strip_prefixes'])

            # 2) workbench.subprocess_jobs passes strict path_sources schema validation
            cfg = load_path_config(work)
            cfg.setdefault('workbench', {})['subprocess_jobs'] = True
            save_path_config(work, cfg)
            self.assertTrue(load_path_config(work)['workbench']['subprocess_jobs'])

            # 3) Custom LIBERTY_CORNER_COVERAGE table_file change invalidates corner_acceptance_digest
            custom_tbl = work / 'custom_corners.json'
            custom_tbl.write_text(json.dumps({
                'schema_version': 'corner_acceptance.v1',
                'groups': {'G1': ['ss']},
                'ip_groups': {'LIBC': 'G1'},
            }), encoding='utf-8')
            update_library_config(work, 'V1', 'LIBC', {
                'check_plugin_params': {'LIBERTY_CORNER_COVERAGE': {'table_file': 'custom_corners.json'}},
            })
            d1 = config_check_policy_digests(work, 'V1', 'LIBC')['corner_acceptance_digest']
            custom_tbl.write_text(json.dumps({
                'schema_version': 'corner_acceptance.v1',
                'groups': {'G1': ['ss', 'ff']},
                'ip_groups': {'LIBC': 'G1'},
            }), encoding='utf-8')
            d2 = config_check_policy_digests(work, 'V1', 'LIBC')['corner_acceptance_digest']
            self.assertNotEqual(d1, d2)

            # 4) is_projection_fresh_readonly detects config_sig change (e.g. corner_acceptance.json saved)
            rebuild_catalog(work)
            self.assertTrue(is_projection_fresh_readonly(work))
            save_corner_table_config(work, {
                'schema_version': 'corner_acceptance.v1',
                'groups': {'G_NEW': ['ss']},
                'ip_groups': {'LIBC': 'G_NEW'},
            })
            # Mutate path_sources.json directly (bypassing incremental sync) -> config_sig mismatch must be caught!
            cfg2 = load_path_config(work)
            cfg2['ignore_patterns'] = ['*.tmp_test']
            save_path_config(work, cfg2)
            self.assertFalse(is_projection_fresh_readonly(work))

            # 5) Workspace-scoped proposal writes idempotency audit consistently to work/decision_events.jsonl
            prop = {
                'schema_version': 'decision_proposal.v1',
                'proposal_id': 'prop_ws_tpl_stable_01',
                'vendor': 'V1',
                'library': 'LIBC',
                'target_kind': 'script_template',
                'rationale': 'stable workspace audit log',
                'evidence_refs': ['script_templates/custom_pt.csh.j2'],
                'expected_fingerprint': 'absent',
                'operations': [{'op': 'upsert_template', 'template_name': 'custom_pt', 'content': '#!/bin/csh\necho {{ library }}\n'}],
            }
            apply_proposal(work, prop, confirmed=True)
            self.assertTrue((work / 'decision_events.jsonl').is_file())
            # Previewing from a different library context STILL sees already_applied=True!
            prop_other_ctx = dict(prop, vendor='V2', library='OTHER_LIB')
            self.assertTrue(preview_proposal(work, prop_other_ctx)['already_applied'])

            # 6) LIB_DB_PAIRING param_schema exposes all 4 previously hidden params
            ldp_keys = {f['key'] for f in PATH_CHECK_PLUGIN_META['LIB_DB_PAIRING']['param_schema']}
            for k in ('strip_suffixes', 'lib_suffix_trim', 'db_suffix_trim', 'incremental_partial_as_review'):
                self.assertIn(k, ldp_keys)

    def test_raw_only_workspace_refresh_all_and_l1_without_nl_root(self):
        import time
        from ai_lib_qor.application.path_config import save_path_config

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw, work = root / 'raw', root / 'work'
            _w(raw / 'V1' / 'LIBR' / '20261001_v1' / 'lef' / 'a.lef', _LEF_V1)
            _w(raw / 'V1' / 'LIBR' / '20261001_v1' / 'lib' / 'a_ss.lib', _LIB_V1)
            work.mkdir()
            # RAW-only workspace: raw_root configured, nl_root NOT configured
            save_path_config(work, {'raw_root': str(raw)})

            # 1) Python API refresh_all(work) succeeds without raising '需要 NL 总目录'
            res_all = refresh_all(work, actor='test')
            self.assertEqual(res_all['status'], 'SUCCEEDED')
            self.assertFalse(res_all['options']['update_formal'])

            # 2) Web async /api/v1/jobs/refresh (layer=all & layer=l1) both succeed
            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown)
            client = app.test_client()
            with client.session_transaction() as sess:
                sess['csrf'] = 'tok-raw-only'
            for layer in ('all', 'l1'):
                r = client.post(
                    '/api/v1/jobs/refresh',
                    data={'csrf': 'tok-raw-only', 'layer': layer},
                )
                self.assertEqual(r.status_code, 202, r.get_data(as_text=True))
                jid = r.get_json()['job_id']
                final = None
                for _ in range(100):
                    jr = client.get(f'/api/v1/jobs/{jid}').get_json()
                    if jr['status'] in ('SUCCEEDED', 'FAILED', 'CANCELLED', 'PARTIAL'):
                        final = jr
                        break
                    time.sleep(0.05)
                self.assertIsNotNone(final)
                self.assertEqual(final['status'], 'SUCCEEDED', f'layer={layer} failed: {final}')

            # 3) Explicit formal=True without nl_root STILL raises '需要 NL 总目录'
            with self.assertRaisesRegex(ValueError, '需要 NL 总目录'):
                refresh_all(work, formal=True, actor='test')


if __name__ == '__main__':
    unittest.main()
