"""Phase 1 regression tests: 3 live/latent bug fixes, declarative PLUGIN_SPEC autonomy, and VerdictVM."""
import json
from pathlib import Path
import tempfile
import unittest

from ai_lib_qor.application.plugin_loader import isolated_registries
from ai_lib_qor.checks.path_plugins import (
    PATH_CHECK_PLUGIN_META,
    PATH_CHECK_PLUGINS,
    build_verdict_vm,
    diff_type_css_class,
    diff_type_label,
    diff_type_tone,
    evaluate_check_verdict,
    featured_timeline_plugins,
    list_path_plugins,
    plugin_for_partial_view,
    plugins_by_excel_diff_mode,
    run_path_plugins,
)
from ai_lib_qor.checks.plugins.pvt_rc_corner_diff import run_pvt_rc_corner_diff
from ai_lib_qor.reporting._report_enrichment import (
    build_version_change_brief,
    check_status_zh,
    summarize_blocker_lines,
)
from ai_lib_qor.reporting.static_portal import _build_track_detail_model
from ai_lib_qor.reporting.workbook_diff import (
    analyze_pin_match_check,
    build_deduped_pin_diff_rows,
    unpack_plugin_findings,
)


class Phase1PluginSpecAndBugFixesTests(unittest.TestCase):
    def test_bug1_static_portal_reads_identity_summary(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            chk_path = work / 'check_LIBA_rev_0002_20261209T000000Z.json'
            rep = {
                'schema_version': 'check_result.path.v1',
                'run_id': 'run_1',
                'vendor': 'V',
                'library': 'LIBA',
                'revision': 'rev_0002',
                'baseline': 'rev_0001',
                'run_at': '2026-12-09T00:00:00Z',
                'state': 'SUCCEEDED',
                'files': [],
                'checks': [{
                    'check_id': 'LIB_DB_PAIRING',
                    'scope_file_keys': ['LIB/a.lib'],
                    'result': 'PASS',
                    'coverage': 'MANIFEST',
                    'facts_refs': [],
                    'detail': '配对一致',
                }],
                'comparisons': [],
                'changes': [],
                'summary': {
                    'files_with_new_source': 1,
                    'files_with_confirmed_content_change': 1,
                    'failed_checks': 0,
                    'inconclusive_checks': 0,
                    'failed_files': 0,
                },
                'identity_summary': {
                    'initial_count': 0,
                    'unchanged_count': 5,
                    'quick_match_count': 2,
                    'relocated_unchanged_count': 1,
                    'relocated_quick_match_count': 0,
                    'modified_count': 3,
                    'truly_new_count': 4,
                    'ambiguous_count': 0,
                    'relocated_total': 1,
                    'this_drop_count': 7,
                    'inherited_count': 10,
                    'delivered_unchanged_count': 0,
                    'bytes_read': 0,
                    'cache_hits': 0,
                    'elapsed_ms': 1,
                },
                'note': 'ok',
            }
            chk_path.write_text(json.dumps(rep), encoding='utf-8')
            folder = work / 'libraries' / 'V' / 'LIBA'
            folder.mkdir(parents=True, exist_ok=True)
            payload = _build_track_detail_model(
                work,
                folder,
                'V',
                'LIBA',
                business_ip=None,
                ip_type=None,
                latest_rev='rev_0002',
                accepted_rev=None,
                revision_count=2,
                artifacts={'check_json': chk_path, 'check_html': None, 'check_excel': None, 'timeline_excel': None},
                generated_at='2026-12-09 00:00:00',
                back_index_href='../index.html',
                href_base_dir=work / 'portal',
                ensure_reports=False,
            )
            self.assertIn('实质变更 3', payload['summary_line'])
            self.assertIn('新增 4', payload['summary_line'])
            self.assertIn('未变化/沿用 18', payload['summary_line'])

    def test_bug2_pvt_rc_corner_diff_emits_canonical_manifest_coverage(self):
        # Incremental skip path
        res_skip = run_pvt_rc_corner_diff({
            'baseline_revision': 'rev_0001',
            'target': {('LIBERTY', 'LIB/a_tt_0p8v_25c.lib'): {'version': 'v2'}},
            'baseline': {('LIBERTY', 'LIB/a_tt_0p8v_25c.lib'): {'version': 'v1'}},
            'delta_info': {'is_incremental': True, 'changed_views': ['LEF']},
        })
        self.assertEqual(res_skip['checks'][0]['coverage'], 'MANIFEST')

        # Normal diff path
        res_full = run_pvt_rc_corner_diff({
            'baseline_revision': 'rev_0001',
            'target': {('LIBERTY', 'LIB/a_tt_0p8v_25c.lib'): {'version': 'v2'}},
            'baseline': {('LIBERTY', 'LIB/a_tt_0p8v_25c.lib'): {'version': 'v1'}},
            'delta_info': {'is_incremental': False, 'changed_views': ['LIBERTY']},
        })
        self.assertEqual(res_full['checks'][0]['coverage'], 'MANIFEST')

    def test_bug3_workbook_diff_pin_match_is_findings_first_and_no_duplicates(self):
        chk = {
            'check_id': 'LEF_LIBERTY_PIN_MATCH',
            'scope_file_keys': ['LEF/m1.lef', 'LIB/m1_tt.lib'],
            'result': 'FAIL',
            'facts_refs': ['lef_1.json', 'lib_1.json'],
            'detail': 'M1: Liberty 缺少 A[0]; 缺少 PG Pin VDD',
            'findings': [
                {
                    'view': 'LIBERTY',
                    'path': 'LIB/m1_tt.lib',
                    'object_type': 'PIN',
                    'object_name': 'M1.A[0]',
                    'diff_type': 'MISSING_PIN',
                    'old_value': 'INPUT',
                    'new_value': 'MISSING',
                    'detail': 'LEF Macro M1 存在信号 Pin A[0] (INPUT)，但 Liberty 缺失',
                },
                {
                    'view': 'LIBERTY',
                    'path': 'LIB/m1_tt.lib',
                    'object_type': 'PG_PIN',
                    'object_name': 'M1.VDD',
                    'diff_type': 'MISSING_PG_PIN',
                    'old_value': 'LEF_PG',
                    'new_value': 'MISSING',
                    'detail': 'LEF Macro M1 定义了 PG Pin VDD，但 Liberty 缺失',
                },
            ],
        }
        # Even with empty raw facts pool, findings[]-first extracts exact signal + PG pin mismatches
        ana = analyze_pin_match_check(chk, {})
        self.assertIsNotNone(ana)
        self.assertEqual(ana['counts']['Pin缺失'], 1)
        self.assertEqual(ana['counts']['缺PG Pin'], 1)

        rows, meta = build_deduped_pin_diff_rows([chk], {}, {})
        self.assertEqual(len(rows), 2)
        self.assertEqual(meta['dedup_total'], 2)

        # Excluding already-deduped check avoids duplicate rows in unpack_plugin_findings
        extra_rows, _ = unpack_plugin_findings([chk], {}, exclude_object_ids={id(chk)})
        self.assertEqual(extra_rows, [])

    def test_declarative_synthetic_plugin_flows_end_to_end_without_downstream_edits(self):
        with isolated_registries() as api:
            def _synth_plugin(ctx):
                # Verify future-proofing ctx placeholders are always present
                self.assertIn('side_evidence', ctx)
                self.assertIn('ip_profile', ctx)
                return {
                    'checks': [{
                        'check_id': 'SYNTH_ESD_CHECK',
                        'scope_file_keys': ['CDL/top.cdl'],
                        'result': 'FAIL',
                        'severity': 'ERROR',
                        'coverage': 'PARTIAL',
                        'facts_refs': [],
                        'detail': 'ESD 2nd 保护电阻不足 200Ω',
                        'findings': [{
                            'view': 'CDL',
                            'path': 'CDL/top.cdl',
                            'object_type': 'ESD_RES',
                            'object_name': 'IO_PAD_0',
                            'diff_type': 'ESD_RES_LOW',
                            'old_value': '>=200Ω',
                            'new_value': '120Ω',
                            'detail': '端口 IO_PAD_0 内部 ESD 电阻仅 120Ω',
                        }],
                    }],
                }

            api['register_path_plugin'](
                'SYNTH_ESD_CHECK',
                _synth_plugin,
                version='1.0',
                title='IO PAD ESD 2nd 电阻核验',
                description='从 SPICE/CDL 提取 IO PAD 内部 ESD 2nd 保护电阻',
                required_views=('CDL', 'SPICE'),
                requires_baseline=False,
                needs_facts=False,
                category='FACTS',
                surface_in_change_brief=True,
                change_brief_default_view='CDL',
                change_brief_always_current=True,
                timeline_featured=True,
                timeline_priority=5,
                timeline_key='synth_esd_status',
                diff_types={
                    'ESD_RES_LOW': {
                        'label_zh': 'ESD 电阻偏低',
                        'tone': 'fail',
                        'is_blocker': True,
                        'nature': 'defect',
                    },
                },
                execution_mode='side_artifact',
                side_artifact_slots=('esd_rpt',),
                applicability={'has_io_pad': True},
                output_kind='hybrid',
            )

            out = run_path_plugins({'facts': {}, 'target': {}, 'baseline': {}}, plugins=['SYNTH_ESD_CHECK'])
            self.assertEqual(len(out['checks']), 1)

            # Declarative diff_type label/tone/css
            self.assertEqual(diff_type_label('ESD_RES_LOW', rule_id='SYNTH_ESD_CHECK'), 'ESD 电阻偏低')
            self.assertEqual(diff_type_tone('ESD_RES_LOW', rule_id='SYNTH_ESD_CHECK'), 'fail')
            self.assertEqual(diff_type_css_class('ESD_RES_LOW', rule_id='SYNTH_ESD_CHECK'), 'tag-failed')

            # Declarative timeline featured ordering
            featured = featured_timeline_plugins()
            self.assertEqual(featured[0]['name'], 'SYNTH_ESD_CHECK')

            # Declarative change brief surfacing
            brief = build_version_change_brief({'baseline': 'rev_0001', 'changes': [], 'checks': out['checks']})
            self.assertEqual(len(brief['content_changes']), 1)
            self.assertEqual(brief['content_changes'][0]['change_label'], 'ESD 电阻偏低')
            self.assertEqual(brief['content_changes'][0]['change_cls'], 'tag-failed')

            # Declarative Excel findings unpacking
            f_rows, _ = unpack_plugin_findings(out['checks'], {})
            self.assertEqual(len(f_rows), 1)
            self.assertEqual(f_rows[0][5], 'ESD 电阻偏低')

            # Declarative blocker summary without hardcoded check_id
            bsum = summarize_blocker_lines({'checks': out['checks'], 'files': []})
            self.assertEqual(bsum['unwaived_fail_root_causes'], 1)

            # Future-proofing metadata exposed in list_path_plugins()
            listed = {p['name']: p for p in list_path_plugins()}
            self.assertEqual(listed['SYNTH_ESD_CHECK']['execution_mode'], 'side_artifact')
            self.assertEqual(listed['SYNTH_ESD_CHECK']['side_artifact_slots'], ['esd_rpt'])
            self.assertEqual(listed['SYNTH_ESD_CHECK']['applicability'], {'has_io_pad': True})
            self.assertEqual(listed['SYNTH_ESD_CHECK']['output_kind'], 'hybrid')

        # Registry cleanly restored after isolated_registries()
        self.assertNotIn('SYNTH_ESD_CHECK', PATH_CHECK_PLUGINS)
        self.assertNotIn('SYNTH_ESD_CHECK', PATH_CHECK_PLUGIN_META)

    def test_unified_verdict_vm_and_future_checklist_states(self):
        # Normalization of NOT_CHECKED / '' -> UNCHECKED
        self.assertEqual(build_verdict_vm('NOT_CHECKED')['code'], 'UNCHECKED')
        self.assertEqual(build_verdict_vm('')['code'], 'UNCHECKED')
        self.assertEqual(build_verdict_vm('')['tone'], 'muted')

        # Future checklist states map onto the 5 canonical tones
        self.assertEqual(build_verdict_vm('NA')['tone'], 'muted')
        self.assertEqual(build_verdict_vm('PENDING_INPUT')['tone'], 'info')
        self.assertEqual(build_verdict_vm('AI_UNVERIFIED')['tone'], 'warn')
        self.assertEqual(build_verdict_vm('INFO_EXTRACTED')['tone'], 'info')

        self.assertEqual(check_status_zh('NA'), ('不适用', 'tag-inherited'))
        self.assertEqual(check_status_zh('PENDING_INPUT'), ('待人工提供', 'tag-updated'))
        self.assertEqual(check_status_zh('AI_UNVERIFIED'), ('AI 已提·待复核', 'tag-partial'))

        # Existing evaluate_check_verdict preserves legacy cls while exposing tone & label_zh
        v = evaluate_check_verdict({'state': 'SUCCEEDED', 'checks': [{'result': 'PASS'}], 'summary': {}})
        self.assertEqual(v['code'], 'SCOPE_PASS')
        self.assertEqual(v['tone'], 'ok')
        self.assertEqual(v['cls'], 'tag-new')
        self.assertEqual(v['label_zh'], v['text'])

    def test_builtin_declarative_queries(self):
        self.assertEqual(plugin_for_partial_view('LIBERTY'), 'LIBERTY_INTERFACE_DIFF')
        self.assertEqual(plugin_for_partial_view('VERILOG'), 'VERILOG_PARTIAL_DIFF')
        self.assertEqual(plugin_for_partial_view('CDL'), 'NETLIST_PARTIAL_DIFF')
        self.assertEqual(plugin_for_partial_view('SPICE'), 'NETLIST_PARTIAL_DIFF')
        self.assertIn('LEF_LIBERTY_PIN_MATCH', plugins_by_excel_diff_mode('dedup_cross_corner'))
        self.assertEqual(
            [x['name'] for x in featured_timeline_plugins()],
            ['LIBERTY_CORNER_COVERAGE', 'LIB_DB_PAIRING', 'LEF_LIBERTY_PIN_MATCH'],
        )


if __name__ == '__main__':
    unittest.main()
