"""Unit tests for Phase 1B `view_pairing.json` decision slot & 6-point invalidation chain."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ai_lib_qor.application.minimal_checks import run_revision
from ai_lib_qor.application.path_query import check_tooling_status
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.application.path_storage import storage_stats
from ai_lib_qor.application.view_pairing import (
    ViewPairingConflictError,
    analyze_view_pairing,
    load_view_pairing,
    save_view_pairing,
    upsert_view_pairing_rule,
    view_pairing_digest,
    view_pairing_fingerprint,
)
from ai_lib_qor.versions.fast_validate import fast_validate_check_result_path
from ai_lib_qor.versions.store import validate


def _write_lef(path: Path, macro: str, pins: list[tuple[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ['VERSION 5.8 ;', f'MACRO {macro}', '  CLASS BLOCK ;', '  SIZE 10.0 BY 20.0 ;']
    for pname, pdir in pins:
        lines.extend([f'  PIN {pname}', f'    DIRECTION {pdir} ;', '    USE SIGNAL ;', f'  END {pname}'])
    lines.extend([f'END {macro}', 'END LIBRARY'])
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def _write_lib(path: Path, cell: str, pins: list[tuple[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [f'library ({cell}_ss) {{', f'  cell ({cell}) {{']
    for pname, pdir in pins:
        lines.append(f'    pin ({pname}) {{ direction : {pdir.lower()}; }}')
    lines.extend(['  }', '}'])
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


class ViewPairingDecisionSlotTests(unittest.TestCase):
    def _seed_ambiguous_library(self, root: Path) -> tuple[Path, Path]:
        work = root / 'work'
        raw = root / 'raw'
        nl = root / 'nl'
        work.mkdir(parents=True, exist_ok=True)
        nl.mkdir(parents=True, exist_ok=True)
        raw_v1 = raw / 'SYNOPSYS' / 'SERDES' / '1.0'
        _write_lef(raw_v1 / 'lef' / 'top_m8.lef', 'TOP_BLK', [('A', 'INPUT'), ('Y', 'OUTPUT')])
        _write_lef(raw_v1 / 'lef' / 'top_m10.lef', 'TOP_BLK', [('A', 'INPUT'), ('Y', 'OUTPUT')])
        _write_lib(raw_v1 / 'lib' / 'top_ss.lib', 'TOP_BLK', [('A', 'INPUT'), ('Y', 'OUTPUT')])

        refresh_all(work, raw, nl, formal=False)
        return work, raw_v1

    def test_end_to_end_ambiguity_confirm_invalidation_and_fast_validate(self):
        with tempfile.TemporaryDirectory() as td:
            work, _ = self._seed_ambiguous_library(Path(td))

            # 1. Without view_pairing.json: ambiguous 2 LEFs -> INCONCLUSIVE, tooling has no view_pairing_digest
            r1 = run_revision(work, 'SYNOPSYS', 'SERDES', 'rev_0001', render=False)
            doc1 = json.loads(Path(r1['check']).read_text(encoding='utf-8'))
            pin_chks1 = [c for c in doc1['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            self.assertEqual(len(pin_chks1), 1)
            self.assertEqual(pin_chks1[0]['result'], 'INCONCLUSIVE')
            self.assertNotIn('view_pairing_digest', doc1['tooling'])
            self.assertFalse(check_tooling_status(doc1, work=work)['is_stale'])

            # 2. Zero-scan analyze_view_pairing discovers pending ambiguous pair
            an = analyze_view_pairing(work, 'SYNOPSYS', 'SERDES', save_needs_review=True)
            self.assertEqual(len(an['needs_review']), 1)
            self.assertEqual(an['needs_review'][0]['liberty_path'], 'lib/top_ss.lib')
            self.assertEqual(sorted(an['needs_review'][0]['candidate_lefs']), ['lef/top_m10.lef', 'lef/top_m8.lef'])
            # Saving needs_review ONLY must NOT invalidate check tooling!
            self.assertIsNone(an['view_pairing_digest'])
            self.assertFalse(check_tooling_status(doc1, work=work)['is_stale'])

            # 3. Confirm explicit rule -> invalidates doc1 immediately via view_pairing_digest
            fp = view_pairing_fingerprint(work, 'SYNOPSYS', 'SERDES')
            saved = upsert_view_pairing_rule(
                work, 'SYNOPSYS', 'SERDES',
                action='confirm',
                liberty_selector={'match_by': 'exact', 'value': 'lib/top_ss.lib'},
                lef_selector={'match_by': 'exact', 'value': 'lef/top_m8.lef'},
                reason='8M metal stack is active',
                expected_macros=['TOP_BLK'],
                expected_fingerprint=fp,
                actor='engineer_a',
            )
            self.assertIsNotNone(saved['view_pairing_digest'])
            st_stale = check_tooling_status(doc1, work=work)
            self.assertTrue(st_stale['is_stale'])
            self.assertTrue(any('view_pairing.json' in msg for msg in st_stale['reasons']))

            # 4. Re-running check_path resolves via Layer 0 -> PASS, passes both fast_validate & jsonschema
            r2 = run_revision(work, 'SYNOPSYS', 'SERDES', 'rev_0001', render=False)
            self.assertFalse(r2.get('reused'))
            doc2 = json.loads(Path(r2['check']).read_text(encoding='utf-8'))
            self.assertTrue(fast_validate_check_result_path(doc2))
            validate(doc2, 'check_result_path')
            self.assertEqual(doc2['tooling'].get('view_pairing_digest'), saved['view_pairing_digest'])
            self.assertFalse(check_tooling_status(doc2, work=work)['is_stale'])
            pin_chks2 = [c for c in doc2['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            self.assertEqual(len(pin_chks2), 1)
            self.assertEqual(pin_chks2[0]['result'], 'PASS', pin_chks2[0]['detail'])
            self.assertIn('view_pairing.json', pin_chks2[0]['detail'])

            # 5. Path storage classifies view_pairing.json under authoritative config
            storage = storage_stats(work, vendor='SYNOPSYS', library='SERDES')
            lib_row = storage['libraries'][0]
            self.assertEqual(lib_row['legacy_root_file_count'], 0)
            self.assertGreaterEqual(lib_row['files_by_kind']['config'], 1)

    def test_cas_conflict_manual_protection_and_error_diagnostics(self):
        with tempfile.TemporaryDirectory() as td:
            work, _ = self._seed_ambiguous_library(Path(td))

            # Reject absolute paths in selectors
            with self.assertRaises(ValueError):
                upsert_view_pairing_rule(
                    work, 'SYNOPSYS', 'SERDES',
                    action='confirm',
                    liberty_selector={'match_by': 'exact', 'value': '/abs/path/top_ss.lib'},
                    lef_selector={'match_by': 'exact', 'value': 'lef/top_m8.lef'},
                )

            # Confirm manual rule
            res1 = upsert_view_pairing_rule(
                work, 'SYNOPSYS', 'SERDES',
                action='confirm',
                pair_id='vp_m8',
                liberty_selector={'match_by': 'exact', 'value': 'lib/top_ss.lib'},
                lef_selector={'match_by': 'exact', 'value': 'lef/top_m8.lef'},
                source='manual',
            )
            # CAS mismatch raises ViewPairingConflictError
            with self.assertRaises(ViewPairingConflictError):
                upsert_view_pairing_rule(
                    work, 'SYNOPSYS', 'SERDES',
                    action='ignore',
                    liberty_selector={'match_by': 'exact', 'value': 'lib/top_ss.lib'},
                    lef_selector={'match_by': 'exact', 'value': 'lef/top_m10.lef'},
                    expected_fingerprint='deadbeef00000000',
                )

            # Auto save MUST NOT overwrite manual entry
            doc = load_view_pairing(work, 'SYNOPSYS', 'SERDES')
            assert doc is not None
            doc['confirmed_pairs'] = [{
                'pair_id': 'vp_m8',
                'pair_type': 'LEF_LIBERTY',
                'business_ip': None,
                'liberty': {'match_by': 'exact', 'value': 'lib/top_ss.lib'},
                'lef': {'match_by': 'exact', 'value': 'lef/top_m10.lef'},
                'source': 'auto',
            }]
            save_view_pairing(work, 'SYNOPSYS', 'SERDES', doc, preserve_manual=True, actor='auto')
            after = load_view_pairing(work, 'SYNOPSYS', 'SERDES')
            assert after is not None
            self.assertEqual(after['confirmed_pairs'][0]['lef']['value'], 'lef/top_m8.lef')
            self.assertEqual(after['confirmed_pairs'][0]['source'], 'manual')

            # Add conflicting second rule -> PAIRING_CONFIG_CONFLICT (no silent fallback)
            upsert_view_pairing_rule(
                work, 'SYNOPSYS', 'SERDES',
                action='confirm',
                pair_id='vp_m10',
                liberty_selector={'match_by': 'exact', 'value': 'lib/top_ss.lib'},
                lef_selector={'match_by': 'exact', 'value': 'lef/top_m10.lef'},
                source='manual',
            )
            r_conf = run_revision(work, 'SYNOPSYS', 'SERDES', 'rev_0001', render=False)
            doc_conf = json.loads(Path(r_conf['check']).read_text(encoding='utf-8'))
            pin_chks = [c for c in doc_conf['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            self.assertEqual(pin_chks[0]['result'], 'INCONCLUSIVE')
            self.assertEqual(pin_chks[0]['findings'][0]['diff_type'], 'PAIRING_CONFIG_CONFLICT')

            # Macro drift check -> PAIRING_MACRO_DRIFT
            upsert_view_pairing_rule(work, 'SYNOPSYS', 'SERDES', action='remove', pair_id='vp_m10')
            upsert_view_pairing_rule(
                work, 'SYNOPSYS', 'SERDES',
                action='confirm',
                pair_id='vp_m8',
                liberty_selector={'match_by': 'exact', 'value': 'lib/top_ss.lib'},
                lef_selector={'match_by': 'exact', 'value': 'lef/top_m8.lef'},
                expected_macros=['OLD_MACRO'],
            )
            r_drift = run_revision(work, 'SYNOPSYS', 'SERDES', 'rev_0001', render=False)
            doc_drift = json.loads(Path(r_drift['check']).read_text(encoding='utf-8'))
            pin_drift = [c for c in doc_drift['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            self.assertEqual(pin_drift[0]['result'], 'INCONCLUSIVE')
            self.assertEqual(pin_drift[0]['findings'][0]['diff_type'], 'PAIRING_MACRO_DRIFT')

            # Stale ref check -> STALE_PAIRING_REF
            upsert_view_pairing_rule(
                work, 'SYNOPSYS', 'SERDES',
                action='confirm',
                pair_id='vp_m8',
                liberty_selector={'match_by': 'exact', 'value': 'lib/top_ss.lib'},
                lef_selector={'match_by': 'exact', 'value': 'lef/nonexistent.lef'},
            )
            r_stale = run_revision(work, 'SYNOPSYS', 'SERDES', 'rev_0001', render=False)
            doc_stale = json.loads(Path(r_stale['check']).read_text(encoding='utf-8'))
            pin_stale = [c for c in doc_stale['checks'] if c['check_id'] == 'LEF_LIBERTY_PIN_MATCH']
            self.assertEqual(pin_stale[0]['result'], 'INCONCLUSIVE')
            self.assertEqual(pin_stale[0]['findings'][0]['diff_type'], 'STALE_PAIRING_REF')


if __name__ == '__main__':
    unittest.main()
