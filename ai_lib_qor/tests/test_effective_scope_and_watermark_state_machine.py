"""End-to-end state-machine & orthogonal scope verification (V1-V7 counterexamples)."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from ai_lib_qor.application._unadopted import revision_unadopted_source_files, unadopted_new_files
from ai_lib_qor.application.file_identity import plan_delivery_merge
from ai_lib_qor.application.minimal_checks import run_revision
from ai_lib_qor.application.minimal_effective import (
    _audit,
    _audit_recover,
    apply_update,
    derive_processed_versions,
    restore_revision,
)
from ai_lib_qor.application.path_query import PathDataQuery
from ai_lib_qor.application.path_refresh import refresh_all, refresh_l2
from ai_lib_qor.reporting.single_rev_summary import build_single_revision_summary

_LEF_MERGED = (
    'VERSION 5.8 ;\n'
    'MACRO SERDES_CM\n'
    '  SIZE 100.0 BY 50.0 ;\n'
    '  PIN A\n'
    '    DIRECTION INPUT ;\n'
    '  END A\n'
    'END SERDES_CM\n'
    'END LIBRARY\n'
)

_LEF_TOP_OLD = (
    'VERSION 5.8 ;\n'
    'MACRO SERDES_CM\n'
    '  SIZE 100.0 BY 50.0 ;\n'
    '  PIN A\n'
    '    DIRECTION INPUT ;\n'
    '  END A\n'
    '  PIN STALE_749_PIN\n'
    '    DIRECTION OUTPUT ;\n'
    '  END STALE_749_PIN\n'
    'END SERDES_CM\n'
    'END LIBRARY\n'
)

_LIB_OK = (
    'library(serdes_tt) {\n'
    '  nom_voltage : 0.8;\n'
    '  cell(SERDES_CM) {\n'
    '    pin(A) { direction : input; }\n'
    '  }\n'
    '}\n'
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def _populate_cm_serdes_delivery(raw_lib: Path, ver: str, *, gds_body: str | None = 'gds', extra_lib: str | None = None):
    d = raw_lib / ver
    _write(d / 'LEF/serdes_merged.lef', _LEF_MERGED)
    _write(d / 'LEF/top.lef', _LEF_TOP_OLD)
    _write(d / 'LIB/serdes_tt.lib', _LIB_OK + f'/* {ver} */\n')
    if gds_body is not None:
        _write(d / 'GDS/serdes_cm.gds', gds_body)
    if extra_lib is not None:
        _write(d / 'LIB/new_corner.lib', extra_lib)
    for i in range(10):
        _write(d / f'DOC/note_{i:02d}.txt', f'doc {ver} {i}\n')
        _write(d / f'OTHER/aux_{i:02d}.log', f'aux {ver} {i}\n')


class EffectiveScopeAndWatermarkStateMachineTests(unittest.TestCase):
    def test_v1_formal_mixed_seed_catches_up_gds_and_heals_poisoned_cache(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, nl, work = root / 'raw', root / 'NL1', root / 'work'
            nl.mkdir()
            work.mkdir()
            raw_lib = raw / 'snps/cm_serdes'
            _populate_cm_serdes_delivery(raw_lib, '20260703_1.02a', gds_body='gds-1.02a')
            _populate_cm_serdes_delivery(raw_lib, '20261020_1.04a', gds_body='gds-1.04a-228mb')
            _populate_cm_serdes_delivery(raw_lib, '20261204_1.05a', gds_body='gds-1.05a-231mb')

            # Mixed-version Formal NL: LEF+LIB at 1.05a, GDS stuck at 1.02a (omits top.lef & 20 DOC/OTHER)
            (nl / 'serdes_merged.lef').symlink_to(raw_lib / '20261204_1.05a/LEF/serdes_merged.lef')
            (nl / 'serdes_tt.lib').symlink_to(raw_lib / '20261204_1.05a/LIB/serdes_tt.lib')
            (nl / 'serdes_cm.gds').symlink_to(raw_lib / '20260703_1.02a/GDS/serdes_cm.gds')

            (work / 'path_sources.json').write_text(json.dumps({
                'raw_root': str(raw),
                'nl_root': str(nl),
                'nl_version': 'NL1',
                'effective_init_policy': 'formal_seed',
            }), encoding='utf-8')
            refresh_all(work)

            # Folded catch-up produces ONE clean rev_0002 (no ghost 1.04a rev), all 3 members at 1.05a, NO top.lef/DOC!
            idx = PathDataQuery(work).index('snps', 'cm_serdes')
            self.assertEqual(idx['revisions'], ['rev_0001', 'rev_0002'])
            ctx2 = PathDataQuery(work).get_check_context('snps', 'cm_serdes', 'rev_0002')
            members2 = {(m['view'], m['path']): m['version'] for m in ctx2['members']}
            self.assertEqual(members2, {
                ('GDS', 'GDS/serdes_cm.gds'): '20261204_1.05a',
                ('LEF', 'LEF/serdes_merged.lef'): '20261204_1.05a',
                ('LIBERTY', 'LIB/serdes_tt.lib'): '20261204_1.05a',
            })
            # Idempotent on second refresh
            r2 = refresh_l2(work)
            self.assertEqual(r2['effective_published'], 0)

            # Check passes with ZERO pin mismatches (no stale top.lef)
            chk = run_revision(work, 'snps', 'cm_serdes', 'rev_0002', baseline='rev_0001', render=False)
            doc = json.loads(Path(chk['check']).read_text(encoding='utf-8'))
            self.assertEqual(doc['summary']['failed_checks'], 0)

        # Also test poisoned-cache self-healing (simulating an existing PCIE cm_serdes stuck at 1.04a)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, nl, work = root / 'raw', root / 'NL1', root / 'work'
            nl.mkdir()
            work.mkdir()
            raw_lib = raw / 'snps/cm_serdes'
            _populate_cm_serdes_delivery(raw_lib, '20260703_1.02a', gds_body='gds-1.02a')
            _populate_cm_serdes_delivery(raw_lib, '20261020_1.04a', gds_body='gds-1.04a')
            _populate_cm_serdes_delivery(raw_lib, '20261204_1.05a', gds_body='gds-1.05a')
            (nl / 'serdes_merged.lef').symlink_to(raw_lib / '20261204_1.05a/LEF/serdes_merged.lef')
            (nl / 'serdes_tt.lib').symlink_to(raw_lib / '20261204_1.05a/LIB/serdes_tt.lib')
            (nl / 'serdes_cm.gds').symlink_to(raw_lib / '20260703_1.02a/GDS/serdes_cm.gds')
            (work / 'path_sources.json').write_text(json.dumps({
                'raw_root': str(raw),
                'nl_root': str(nl),
                'nl_version': 'NL1',
                'effective_init_policy': 'formal_seed',
            }), encoding='utf-8')
            from ai_lib_qor.application.minimal_effective import initialize_from_formal, save_auto_effective_state
            from ai_lib_qor.application.path_refresh import refresh_l1
            refresh_l1(work)
            folder = work / 'libraries/snps/cm_serdes'
            initialize_from_formal(work, 'snps', 'cm_serdes', next((folder / 'formal').glob('formal_*.json')))
            # Inject poisoned cache containing 1.05a (old bug symptom!)
            save_auto_effective_state(folder, [], ['20260703_1.02a', '20261204_1.05a'])
            # Audit TSV overrides poisoned cache -> self-heals to 1.05a!
            healed = refresh_l2(work)
            self.assertEqual(healed['effective_published'], 1)
            ctx_h = PathDataQuery(work).get_check_context('snps', 'cm_serdes', 'rev_0002')
            self.assertEqual(
                {(m['view'], m['path']): m['version'] for m in ctx_h['members']}[('GDS', 'GDS/serdes_cm.gds')],
                '20261204_1.05a',
            )

    def test_v2_and_v4_orthogonal_formal_manifest_plus_delivery_first_and_106a_timebomb_defused(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, nl, work = root / 'raw', root / 'NL1', root / 'work'
            nl.mkdir()
            work.mkdir()
            raw_lib = raw / 'snps/cm_serdes'
            _populate_cm_serdes_delivery(raw_lib, '20260703_1.02a', gds_body='gds-1.02a')
            _populate_cm_serdes_delivery(raw_lib, '20261020_1.04a', gds_body='gds-1.04a')
            _populate_cm_serdes_delivery(raw_lib, '20261204_1.05a', gds_body='gds-1.05a')

            # Formal NL defines ONLY logical scope (3 core members); its stale 1.02a GDS does NOT block currency!
            (nl / 'serdes_merged.lef').symlink_to(raw_lib / '20261204_1.05a/LEF/serdes_merged.lef')
            (nl / 'serdes_tt.lib').symlink_to(raw_lib / '20261204_1.05a/LIB/serdes_tt.lib')
            (nl / 'serdes_cm.gds').symlink_to(raw_lib / '20260703_1.02a/GDS/serdes_cm.gds')

            # Explicit strict formal_manifest + delivery_first: 1.06a upgrades core members, blocks top.lef & DOC/OTHER,
            # AND holds brand-new `new_corner.lib` in unadopted for manual confirmation.
            (work / 'path_sources.json').write_text(json.dumps({
                'raw_root': str(raw),
                'nl_root': str(nl),
                'nl_version': 'NL1',
                'effective_scope': 'formal_manifest',
            }), encoding='utf-8')
            refresh_all(work)

            idx = PathDataQuery(work).index('snps', 'cm_serdes')
            self.assertEqual(idx['revisions'], ['rev_0001', 'rev_0002', 'rev_0003'])
            for rev, expected_ver in (('rev_0001', '20260703_1.02a'), ('rev_0002', '20261020_1.04a'), ('rev_0003', '20261204_1.05a')):
                ctx = PathDataQuery(work).get_check_context('snps', 'cm_serdes', rev)
                self.assertEqual(
                    {(m['view'], m['path']): m['version'] for m in ctx['members']},
                    {
                        ('GDS', 'GDS/serdes_cm.gds'): expected_ver,
                        ('LEF', 'LEF/serdes_merged.lef'): expected_ver,
                        ('LIBERTY', 'LIB/serdes_tt.lib'): expected_ver,
                    },
                )

            # V4: Future 1.06a arrives with old top.lef + 20 DOC/OTHER + 1 truly brand-new `new_corner.lib`
            _populate_cm_serdes_delivery(
                raw_lib,
                '20261215_1.06a',
                gds_body='gds-1.06a',
                extra_lib=_LIB_OK + '/* brand new corner */\n',
            )
            refresh_all(work, formal=False)
            ctx4 = PathDataQuery(work).get_check_context('snps', 'cm_serdes', 'rev_0004')
            # All 3 scoped members advance to 1.06a; ZERO bloat from top.lef or 20 DOC/OTHER!
            self.assertEqual(
                {(m['view'], m['path']): m['version'] for m in ctx4['members']},
                {
                    ('GDS', 'GDS/serdes_cm.gds'): '20261215_1.06a',
                    ('LEF', 'LEF/serdes_merged.lef'): '20261215_1.06a',
                    ('LIBERTY', 'LIB/serdes_tt.lib'): '20261215_1.06a',
                },
            )
            # Brand-new technical `new_corner.lib` surfaces cleanly as active_tech; `top.lef` excluded by formal_manifest!
            idx4 = PathDataQuery(work).index('snps', 'cm_serdes')
            u4 = revision_unadopted_source_files(idx4, 'rev_0004', scope_mode='formal_manifest')
            active_paths = [it['path'] for it in u4['items'] if not it['ignored']]
            self.assertEqual(active_paths, ['LIB/new_corner.lib'])
            self.assertEqual(u4['active_tech_count'], 1)
            self.assertGreater(u4['excluded_by_scope_count'], 0)

    def test_v3_manual_pin_survives_cache_deletion_and_crash_recovery(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, nl, work = root / 'raw', root / 'NL1', root / 'work'
            nl.mkdir()
            work.mkdir()
            raw_lib = raw / 'snps/cm_serdes'
            _populate_cm_serdes_delivery(raw_lib, '20260703_1.02a', gds_body='gds-1.02a')
            _populate_cm_serdes_delivery(raw_lib, '20261020_1.04a', gds_body='gds-1.04a')
            _populate_cm_serdes_delivery(raw_lib, '20261204_1.05a', gds_body='gds-1.05a')
            (nl / 'serdes_merged.lef').symlink_to(raw_lib / '20261204_1.05a/LEF/serdes_merged.lef')
            (nl / 'serdes_cm.gds').symlink_to(raw_lib / '20260703_1.02a/GDS/serdes_cm.gds')
            (work / 'path_sources.json').write_text(json.dumps({
                'raw_root': str(raw),
                'nl_root': str(nl),
                'nl_version': 'NL1',
            }), encoding='utf-8')
            refresh_all(work)

            # Manually pin GDS back to 1.04a via apply_update
            apply_update(
                work,
                'snps',
                'cm_serdes',
                {'set': [{'view': 'GDS', 'version': '20261020_1.04a', 'path': 'GDS/serdes_cm.gds'}], 'remove': []},
                expected_parent='rev_0003',
                actor='pd-lead',
            )
            folder = work / 'libraries/snps/cm_serdes'
            # Delete cache completely -> refresh_l2 MUST publish 0 revisions
            (folder / 'log/.auto_effective_state.json').unlink(missing_ok=True)
            self.assertEqual(refresh_l2(work)['effective_published'], 0)
            ctx = PathDataQuery(work).get_check_context('snps', 'cm_serdes', 'rev_0004')
            self.assertEqual(
                {(m['view'], m['path']): m['version'] for m in ctx['members']}[('GDS', 'GDS/serdes_cm.gds')],
                '20261020_1.04a',
            )

            # Crash-recovery watermark preservation: INTENT carrying watermark -> _audit_recover -> RECOVERED keeps watermark!
            _audit(
                folder,
                'crash_op_1',
                'pd-lead',
                'RESTORE:rev_0002',
                'rev_0004',
                'rev_0005',
                'INTENT',
                [],
                'watermark=["20260703_1.02a","20261020_1.04a","20261204_1.05a","20261220_1.07a"]',
            )
            _audit_recover(folder, 'rev_0005')
            self.assertIn('20261220_1.07a', derive_processed_versions(folder, 'cm_serdes'))

            # restore_revision pin also survives cache deletion
            restore_revision(work, 'snps', 'cm_serdes', 'rev_0002', expected_parent='rev_0004', actor='pd-lead')
            (folder / 'log/.auto_effective_state.json').unlink(missing_ok=True)
            self.assertEqual(refresh_l2(work)['effective_published'], 0)

    def test_v5_no_formal_technical_only_and_exclude_patterns_prevent_bloat(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()
            raw_lib = raw / 'snps/no_nl_ip'
            _populate_cm_serdes_delivery(raw_lib, '20261020_1.04a', gds_body='gds-1.04a')
            # Add an `.oas` layout file to verify technical_only keeps binary layout views too
            _write(raw_lib / '20261020_1.04a/layout/sub.oas', 'oasis-bytes')

            (work / 'path_sources.json').write_text(json.dumps({
                'raw_root': str(raw),
                'effective_scope': 'technical_only',
                'effective_exclude_patterns': ['**/top.lef'],
            }), encoding='utf-8')
            refresh_all(work)

            # L1 keeps ALL 25 files (incl. 20 DOC/OTHER + top.lef)
            idx = PathDataQuery(work).index('snps', 'no_nl_ip')
            self.assertIn('DOC', idx['views'])
            self.assertIn('OTHER', idx['views'])
            self.assertIn('LEF/top.lef', idx['views']['LEF'])

            # L2 Effective keeps ONLY the 4 technical members (excluding top.lef & 20 DOC/OTHER!)
            ctx = PathDataQuery(work).get_check_context('snps', 'no_nl_ip', 'rev_0001')
            self.assertEqual(
                sorted((m['view'], m['path']) for m in ctx['members']),
                [
                    ('GDS', 'GDS/serdes_cm.gds'),
                    ('LEF', 'LEF/serdes_merged.lef'),
                    ('LIBERTY', 'LIB/serdes_tt.lib'),
                    ('OASIS', 'layout/sub.oas'),
                ],
            )
            # And unadopted count is 0 because DOC/OTHER & top.lef are expected scope exclusions!
            self.assertEqual(unadopted_new_files(work, 'snps', 'no_nl_ip')['count'], 0)

    def test_v6_partial_patch_catchup_and_multitrack_tier3_basename_isolation(self):
        # (a) Partial patch 1.05a has ONLY Liberty (no GDS); 1.04a has updated GDS -> catch-up lands GDS at 1.04a!
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, nl, work = root / 'raw', root / 'NL1', root / 'work'
            nl.mkdir()
            work.mkdir()
            raw_lib = raw / 'snps/patch_ip'
            _populate_cm_serdes_delivery(raw_lib, '20260703_1.02a', gds_body='gds-1.02a')
            _populate_cm_serdes_delivery(raw_lib, '20261020_1.04a', gds_body='gds-1.04a')
            _populate_cm_serdes_delivery(raw_lib, '20261204_1.05a', gds_body=None)  # No GDS in 1.05a!
            (nl / 'serdes_merged.lef').symlink_to(raw_lib / '20261204_1.05a/LEF/serdes_merged.lef')
            (nl / 'serdes_tt.lib').symlink_to(raw_lib / '20261204_1.05a/LIB/serdes_tt.lib')
            (nl / 'serdes_cm.gds').symlink_to(raw_lib / '20260703_1.02a/GDS/serdes_cm.gds')
            (work / 'path_sources.json').write_text(json.dumps({
                'raw_root': str(raw),
                'nl_root': str(nl),
                'nl_version': 'NL1',
                'effective_init_policy': 'formal_seed',
            }), encoding='utf-8')
            refresh_all(work)
            ctx = PathDataQuery(work).get_check_context('snps', 'patch_ip', 'rev_0002')
            self.assertEqual(
                {(m['view'], m['path']): m['version'] for m in ctx['members']},
                {
                    ('GDS', 'GDS/serdes_cm.gds'): '20261020_1.04a',
                    ('LEF', 'LEF/serdes_merged.lef'): '20261204_1.05a',
                    ('LIBERTY', 'LIB/serdes_tt.lib'): '20261204_1.05a',
                },
            )

        # (b) Multi-track Tier-3 basename relocation MUST ignore disallowed sibling track files!
        members_ip_a = {('GDS', 'old_dir/serdes_top.gds'): '20260703_1.02a'}
        shared_delivery = {'GDS': ['cm/gds/serdes_top.gds', 'pma/gds/serdes_top.gds']}
        ops_set, ops_rem, ops_relocs, upd, _ = plan_delivery_merge(
            members_ip_a,
            shared_delivery,
            '20261204_1.05a',
            is_allowed=lambda _v, p: p.startswith('cm/'),
            can_replace=lambda _ov: True,
            include_new=False,
        )
        self.assertEqual(upd, 1)
        self.assertEqual(ops_set, [{'view': 'GDS', 'version': '20261204_1.05a', 'path': 'cm/gds/serdes_top.gds'}])
        self.assertEqual(ops_rem, [{'view': 'GDS', 'path': 'old_dir/serdes_top.gds'}])
        self.assertEqual(len(ops_relocs), 1)

    def test_v7_display_disambiguation_never_compares_version_to_itself(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, nl, work = root / 'raw', root / 'NL1', root / 'work'
            nl.mkdir()
            work.mkdir()
            raw_lib = raw / 'snps/cm_serdes'
            _populate_cm_serdes_delivery(raw_lib, '20260703_1.02a', gds_body='gds-1.02a')
            _populate_cm_serdes_delivery(raw_lib, '20261204_1.05a', gds_body='gds-1.05a')
            (nl / 'serdes_merged.lef').symlink_to(raw_lib / '20261204_1.05a/LEF/serdes_merged.lef')
            (nl / 'serdes_tt.lib').symlink_to(raw_lib / '20261204_1.05a/LIB/serdes_tt.lib')
            (nl / 'serdes_cm.gds').symlink_to(raw_lib / '20260703_1.02a/GDS/serdes_cm.gds')
            (work / 'path_sources.json').write_text(json.dumps({
                'raw_root': str(raw),
                'nl_root': str(nl),
                'nl_version': 'NL1',
                'effective_init_policy': 'formal_seed',
            }), encoding='utf-8')
            refresh_all(work)
            # rev_0001 (Formal seed) + rev_0002 (catch-up GDS to 1.05a) + rev_0003 (manual adjust still mostly 1.05a)
            apply_update(
                work,
                'snps',
                'cm_serdes',
                {'set': [{'view': 'GDS', 'version': '20260703_1.02a', 'path': 'GDS/serdes_cm.gds'}], 'remove': []},
                expected_parent='rev_0002',
                actor='pd-lead',
            )
            chk2 = run_revision(work, 'snps', 'cm_serdes', 'rev_0002', baseline='rev_0001', render=False)
            doc2 = json.loads(Path(chk2['check']).read_text(encoding='utf-8'))
            idx = PathDataQuery(work).index('snps', 'cm_serdes')
            srs2 = build_single_revision_summary(doc2, idx, work=work, include_future_revisions=True)
            card1 = srs2['revision_cards'][0]
            card2 = srs2['revision_cards'][1]
            # rev_0001 is explicitly labeled as Formal 基线 (not bare 20261204_1.05a)
            self.assertEqual(card1['origin_kind'], 'FORMAL_INIT')
            self.assertIn('Formal 基线', card1['display_version'])
            # rev_0002 compare_ref_zh points cleanly to rev_0001's Formal 基线, never "20261204_1.05a 较 20261204_1.05a"
            self.assertNotEqual(card2['compare_ref_zh'], f'较 {card2["display_version"]}')
            self.assertIn('Formal 基线', card2['compare_ref_zh'])


if __name__ == '__main__':
    unittest.main()
