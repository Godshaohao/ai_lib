"""Regression tests for P0 (identity_semantics_sha256 manifest v2), P1-A (other_deep/.oas/leaf guard),
P1-B (intra-version symlink reachability skip + warnings), P1-C (delivery_first global default),
and P2 (report unadopted source-delivery diff across Excel, Offline HTML, and Web ReadModel)."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ai_lib_qor.application._unadopted import revision_unadopted_source_files
from ai_lib_qor.application.file_identity import (
    analyze_delivery_identities,
    identity_semantics_sha256,
    is_technical_entry,
)
from ai_lib_qor.application.minimal_checks import run_revision
from ai_lib_qor.application.minimal_file_index import (
    FILE_INDEX_MANIFEST_SCHEMA,
    index_manifest_matches,
    refresh_index,
)
from ai_lib_qor.application.path_config import (
    DEFAULT_EFFECTIVE_INIT_POLICY,
    effective_init_policy,
    set_unadopted_ignored,
)
from ai_lib_qor.application.path_query import PathDataQuery
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.reporting.check_renderer import render_excel_from_check, render_html_from_check
from ai_lib_qor.reporting.path_workbook_model import build_path_workbook_spec
from ai_lib_qor.reporting.qor_views import build_check_view

_LEF_MERGED = (
    'VERSION 5.8 ;\n'
    'MACRO PHY_MERGED\n'
    '  SIZE 10.0 BY 20.0 ;\n'
    '  PIN A\n'
    '    DIRECTION INPUT ;\n'
    '  END A\n'
    'END PHY_MERGED\n'
    'END LIBRARY\n'
)

_LEF_TOP = (
    'VERSION 5.8 ;\n'
    'MACRO PHY_TOP\n'
    '  SIZE 15.0 BY 25.0 ;\n'
    '  PIN B\n'
    '    DIRECTION OUTPUT ;\n'
    '  END B\n'
    'END PHY_TOP\n'
    'END LIBRARY\n'
)

_LIB_V1 = (
    'library(phy_tt) {\n'
    '  nom_voltage : 0.8;\n'
    '  cell(PHY_MERGED) {\n'
    '    pin(A) { direction : input; }\n'
    '  }\n'
    '}\n'
)

_LIB_V2 = (
    'library(phy_tt) {\n'
    '  nom_voltage : 0.8;\n'
    '  cell(PHY_MERGED) {\n'
    '    pin(A) { direction : input; }\n'
    '  }\n'
    '}\n'
    '/* patch v2 */\n'
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


class IdentitySemanticsSymlinkDeliveryFirstUnadoptedTests(unittest.TestCase):
    def test_p0_manifest_v2_invalidates_on_identity_semantics_change_and_upgrades_v1(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()
            _write(raw / 'v/lib/20261001_v1/synopsys/pkg/1.04a/lef/a.lef', _LEF_MERGED)
            (work / 'path_sources.json').write_text(json.dumps({'raw_root': str(raw)}), encoding='utf-8')
            refresh_all(work)

            mpath = work / 'libraries/v/lib/.file_index_manifest.json'
            manifest = json.loads(mpath.read_text(encoding='utf-8'))
            self.assertEqual(manifest['schema'], FILE_INDEX_MANIFEST_SCHEMA)
            self.assertEqual(manifest['identity_semantics_sha256'], identity_semantics_sha256())
            self.assertEqual(manifest['fast_stat']['identity_semantics_sha256'], identity_semantics_sha256())
            self.assertEqual(manifest['archive']['identity_semantics_sha256'], identity_semantics_sha256())

            # Unchanged -> fast & normal match, refresh skips rebuild
            self.assertTrue(index_manifest_matches(work, 'v', 'lib', fast=True)[0])
            self.assertTrue(index_manifest_matches(work, 'v', 'lib', fast=False)[0])
            r_skip = refresh_index(work, 'v', 'lib')
            self.assertTrue(r_skip['skipped_rebuild'])

            # Simulated identity semantics change -> BOTH fast and normal mismatch -> triggers rebuild!
            with patch(
                'ai_lib_qor.application.minimal_file_index._identity_semantics_digest',
                return_value='deadbeef' * 8,
            ):
                self.assertFalse(index_manifest_matches(work, 'v', 'lib', fast=True)[0])
                self.assertFalse(index_manifest_matches(work, 'v', 'lib', fast=False)[0])
                r_rebuilt = refresh_index(work, 'v', 'lib')
                self.assertFalse(r_rebuilt['skipped_rebuild'])

            # Legacy v1 manifest without identity_semantics_sha256 -> stale -> auto-rebuilds cleanly to v2
            v1_manifest = dict(manifest)
            v1_manifest['schema'] = 'file_index_manifest.v1'
            v1_manifest.pop('identity_semantics_sha256', None)
            v1_manifest['fast_stat'].pop('identity_semantics_sha256', None)
            v1_manifest['archive'].pop('identity_semantics_sha256', None)
            mpath.write_text(json.dumps(v1_manifest), encoding='utf-8')

            self.assertFalse(index_manifest_matches(work, 'v', 'lib', fast=True)[0])
            self.assertFalse(index_manifest_matches(work, 'v', 'lib', fast=False)[0])
            r_up = refresh_index(work, 'v', 'lib')
            self.assertFalse(r_up['skipped_rebuild'])
            upgraded = json.loads(mpath.read_text(encoding='utf-8'))
            self.assertEqual(upgraded['schema'], FILE_INDEX_MANIFEST_SCHEMA)
            self.assertEqual(upgraded['identity_semantics_sha256'], identity_semantics_sha256())

    def test_p1a_other_deep_non_tech_allowlist_oas_protection_and_leaf_guard(self):
        # 1) Pure non-tech sibling dirs (`doc/`, `source_package/`) MUST NOT veto peeling `synopsys/<pkg>/<ver>`
        d_with_docs = {
            'LEF': ['synopsys/dwc_phy/1.05a/cm/lef/5.8/a.lef'],
            'DOC': ['doc/release_note.pdf'],
            'OTHER': ['source_package/manifest.txt'],
        }
        res_docs = analyze_delivery_identities(d_with_docs)
        self.assertEqual(
            res_docs['by_rel'][('LEF', 'synopsys/dwc_phy/1.05a/cm/lef/5.8/a.lef')],
            'cm/lef/5.8/a.lef',
        )

        # 2) Legacy `.oas` archived under OTHER is STILL recognized as technical -> NEVER half-peeled!
        self.assertTrue(is_technical_entry('OTHER', 'partial_gds/vm_sensor.oas'))
        self.assertTrue(is_technical_entry('OTHER', 'csc_clk_ddc_top.final_merge.oas.gz'))
        self.assertFalse(is_technical_entry('OTHER', 'source_package/manifest.txt'))

        d_oas_sibling = {
            'LEF': ['synopsys/dwc_phy/1.05a/cm/lef/5.8/a.lef'],
            'OTHER': ['partial_gds/vm_sensor.oas'],
        }
        res_oas = analyze_delivery_identities(d_oas_sibling)
        # Because `partial_gds/vm_sensor.oas` is technical in another root dir, Phase-3 outer peeling is blocked!
        self.assertEqual(res_oas['detected_strip_prefix'], '')
        self.assertTrue(
            res_oas['by_rel'][('LEF', 'synopsys/dwc_phy/1.05a/cm/lef/5.8/a.lef')].startswith('synopsys/dwc_phy/')
        )

        # 3) `pvt/` (tech anchor) and non-version direct leaf dirs (`Hardent/ip.lef`) are NEVER over-peeled!
        r_pvt = analyze_delivery_identities({'LIBERTY': ['pvt/tt_0p8v_25c/a.lib']})
        self.assertEqual(r_pvt['by_rel'][('LIBERTY', 'pvt/tt_0p8v_25c/a.lib')], 'pvt/tt_0p8v_25c/a.lib')

        r_leaf = analyze_delivery_identities({'LEF': ['Hardent/ip.lef'], 'DOC': ['doc/readme.pdf']})
        self.assertEqual(r_leaf['by_rel'][('LEF', 'Hardent/ip.lef')], 'Hardent/ip.lef')

        # 4) New L1 scan classifies `.oas`/`.oasis` as `OASIS`
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()
            _write(raw / 'v/lib/20261001_v1/layout/vm_sensor.oas', 'oasis-bytes')
            _write(raw / 'v/lib/20261001_v1/layout/top.oasis.gz', 'oasis-gz-bytes')
            (work / 'path_sources.json').write_text(json.dumps({'raw_root': str(raw)}), encoding='utf-8')
            refresh_all(work)
            idx = PathDataQuery(work).index('v', 'lib')
            self.assertIn('OASIS', idx['views'])
            self.assertEqual(sorted(idx['views']['OASIS'].keys()), ['layout/top.oasis.gz', 'layout/vm_sensor.oas'])

    def test_p1b_intra_version_symlink_reachability_skip_and_non_silent_warnings(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()
            ver = raw / 'v/lib/20261001_v1'
            # Real directories inside version
            _write(ver / '1.04a/lef/a.lef', _LEF_MERGED)
            _write(ver / 'real_sdc/top.sdc', 'create_clock -period 1 [get_ports clk]\n')
            # Ignored hidden directory reachable ONLY via symlink `unique_alias`
            _write(ver / 'hidden_dir/unique.lef', _LEF_TOP)

            # 1) Confirmed Latest mirror -> skipped with summary warning (0 content loss)
            (ver / 'Latest').symlink_to(ver / '1.04a')
            # 2) Non-Latest redundant alias -> skipped with explicit per-symlink warning
            (ver / 'sdc_alias').symlink_to(ver / 'real_sdc')
            # 3) Symlink to an ignored dir (NOT real-path reachable) -> PRESERVED with explicit warning!
            (ver / 'unique_alias').symlink_to(ver / 'hidden_dir')

            (work / 'path_sources.json').write_text(json.dumps({
                'raw_root': str(raw),
                'ignore_patterns': ['hidden_dir'],
            }), encoding='utf-8')
            res = refresh_all(work)
            warnings = res['l1']['warnings']

            idx = PathDataQuery(work).index('v', 'lib')
            lef_paths = sorted(idx['views'].get('LEF', {}).keys())
            sdc_paths = sorted(idx['views'].get('SDC', {}).keys())

            # Real files present, Latest/sdc_alias mirrors NOT duplicated, unique_alias PRESERVED!
            self.assertEqual(lef_paths, ['1.04a/lef/a.lef', 'unique_alias/unique.lef'])
            self.assertEqual(sdc_paths, ['real_sdc/top.sdc'])
            self.assertTrue(any('Latest 镜像软链' in w for w in warnings), warnings)
            self.assertTrue(any('sdc_alias -> real_sdc' in w for w in warnings), warnings)
            self.assertTrue(any('保留版本内目录软链 unique_alias' in w for w in warnings), warnings)

    def test_p1c_delivery_first_is_global_default_and_formal_nl_is_reference_only(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, nl, work = root / 'raw', root / 'NL1', root / 'work'
            nl.mkdir()
            work.mkdir()
            p_merged = _write(raw / 'v/lib/20261001_v1/LEF/phy_merged.lef', _LEF_MERGED)
            _write(raw / 'v/lib/20261001_v1/LEF/top.lef', _LEF_TOP)
            # Formal NL only links phy_merged.lef (omits top.lef)
            (nl / 'phy_merged.lef').symlink_to(p_merged)

            # Under delivery_first + technical_only, Formal NL is reference only -> top.lef is INCLUDED!
            (work / 'path_sources.json').write_text(json.dumps({
                'raw_root': str(raw),
                'nl_root': str(nl),
                'nl_version': 'NL1',
                'effective_scope': 'technical_only',
            }), encoding='utf-8')
            self.assertEqual(effective_init_policy(work, 'v', 'lib'), DEFAULT_EFFECTIVE_INIT_POLICY)
            self.assertEqual(DEFAULT_EFFECTIVE_INIT_POLICY, 'delivery_first')

            refresh_all(work)
            ctx = PathDataQuery(work).get_check_context('v', 'lib', 'rev_0001')
            self.assertEqual(
                [(m['view'], m['path']) for m in ctx['members']],
                [('LEF', 'LEF/phy_merged.lef'), ('LEF', 'LEF/top.lef')],
            )

    def test_p2_unadopted_source_files_across_patch_delivery_excel_html_web_and_ignore_closure(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, nl, work = root / 'raw', root / 'NL1', root / 'work'
            nl.mkdir()
            work.mkdir()

            # V1 has _merged.lef + top.lef + LIB + DOC; Formal NL links only _merged.lef + LIB
            p_merged = _write(raw / 'v/lib/20261001_v1/LEF/phy_merged.lef', _LEF_MERGED)
            _write(raw / 'v/lib/20261001_v1/LEF/top.lef', _LEF_TOP)
            p_lib1 = _write(raw / 'v/lib/20261001_v1/LIB/phy_tt.lib', _LIB_V1)
            _write(raw / 'v/lib/20261001_v1/DOC/readme.txt', 'release notes\n')
            (nl / 'phy_merged.lef').symlink_to(p_merged)
            (nl / 'phy_tt.lib').symlink_to(p_lib1)

            # Opt into formal_seed (simulating a legacy Formal-initialized library where Formal omitted top.lef)
            (work / 'path_sources.json').write_text(json.dumps({
                'raw_root': str(raw),
                'nl_root': str(nl),
                'nl_version': 'NL1',
                'effective_init_policy': 'formal_seed',
            }), encoding='utf-8')
            refresh_all(work)

            # Now a LIB-only patch V2 arrives -> rev_0002 inherits V1's phy_merged.lef + updates LIB from V2.
            # Note: latest_delivery is V2 (NO top.lef!), yet V1's top.lef MUST STILL be surfaced on rev_0002!
            _write(raw / 'v/lib/20261002_v2/LIB/phy_tt.lib', _LIB_V2)
            refresh_all(work, formal=False)

            chk = run_revision(work, 'v', 'lib', 'rev_0002', baseline='rev_0001', render=False)
            check_path = Path(chk['check'])
            check_name = check_path.name
            idx = PathDataQuery(work).index('v', 'lib')

            # 1) Pure helper catches BOTH top.lef (tech) and readme.txt (non-tech) from V1 even after V2 patch!
            u = revision_unadopted_source_files(idx, 'rev_0002')
            self.assertEqual(u['active_tech_count'], 1)
            self.assertEqual(u['active_non_tech_count'], 1)
            self.assertEqual([it['path'] for it in u['items']], ['LEF/top.lef', 'DOC/readme.txt'])

            # 2) Excel spec: 00-决策概览 downgrades callout to warn (verdict stays SCOPE_PASS),
            #    02 matrix & 05 LEF stay pure effective-set, 09-未纳入交付清单 lists top.lef & readme.txt!
            xlsx_path = render_excel_from_check(work, 'v', 'lib', check_name)
            self.assertTrue(Path(xlsx_path).is_file())
            report_doc = json.loads(check_path.read_text(encoding='utf-8'))
            spec = build_path_workbook_spec({
                **report_doc,
                '_path_context': {'index': idx, 'facts': {}, 'acceptance': None},
            })
            sheet_names = [s['name'] for s in spec['sheets']]
            self.assertIn('09-未纳入交付清单', sheet_names)
            ov = spec['sheets'][0]
            self.assertEqual(ov['verdict_code'], 'SCOPE_PASS')
            self.assertEqual(ov['action_callout'][0], 'warn')
            self.assertIn('LEF/top.lef', ov['action_callout'][1])
            sh02 = next(s for s in spec['sheets'] if s['name'].startswith('02-'))
            self.assertNotIn('LEF/top.lef', [r[2] for r in sh02['rows']])
            sh09 = next(s for s in spec['sheets'] if s['name'] == '09-未纳入交付清单')
            self.assertEqual([r[2] for r in sh09['rows']], ['LEF/top.lef', 'DOC/readme.txt'])

            # 3) Web ReadModel & Offline HTML render shared fragment + warn callout
            view_data = build_check_view(work, 'v', 'lib', check_name)
            srs = view_data['single_rev_summary']
            self.assertEqual(srs['unadopted_summary']['active_tech_count'], 1)
            self.assertEqual(srs['current_card']['tone'], 'warn')
            html_path = render_html_from_check(work, 'v', 'lib', check_name)
            html_text = Path(html_path).read_text(encoding='utf-8')
            self.assertIn('id="sec-unadopted-files"', html_text)
            self.assertIn('LEF/top.lef', html_text)

            # 4) Business confirmation (Option C): ignore LEF/top.lef -> active_tech_count=0 -> callout returns to ok!
            set_unadopted_ignored(work, 'v', 'lib', 'LEF', 'LEF/top.lef', ignored=True)
            spec_ign = build_path_workbook_spec({
                **report_doc,
                '_path_context': {
                    'index': idx,
                    'facts': {},
                    'acceptance': None,
                    'ignored_unadopted': {('LEF', 'LEF/top.lef')},
                },
            })
            self.assertEqual(spec_ign['sheets'][0]['action_callout'][0], 'ok')
            sh09_ign = next(s for s in spec_ign['sheets'] if s['name'] == '09-未纳入交付清单')
            top_row = next(r for r in sh09_ign['rows'] if r[2] == 'LEF/top.lef')
            self.assertEqual(top_row[4], '已人工确认不纳入')

            # 5) Historical revision guard: future delivery V3's brand-new file MUST NOT leak into rev_0001!
            _write(raw / 'v/lib/20261003_v3/LEF/future_v3.lef', _LEF_TOP)
            refresh_all(work, formal=False)
            idx3 = PathDataQuery(work).index('v', 'lib')
            u_hist = revision_unadopted_source_files(idx3, 'rev_0001')
            self.assertNotIn('LEF/future_v3.lef', [it['path'] for it in u_hist['items']])


if __name__ == '__main__':
    unittest.main()
