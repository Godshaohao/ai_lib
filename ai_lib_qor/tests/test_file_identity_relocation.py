"""Simulated PCIE re-rooting, logical-key Effective dedup, 4-tier lazy fingerprinting, and honest multi-state tests."""
import csv
import json
import os
from pathlib import Path
import tempfile
import time
import unittest

import openpyxl

from ai_lib_qor.application.file_identity import (
    FingerprintCache,
    SAMPLE_TOTAL_THRESHOLD,
    analyze_delivery_identities,
    compare_file_pair_lazy,
)
from ai_lib_qor.application.minimal_checks import run_revision
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.workbench.path_app import create_path_app


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def _write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def _lef(macro: str, width: float, pins: list[tuple[str, str]]) -> str:
    lines = ['VERSION 5.8 ;', f'MACRO {macro}', f'  SIZE {width} BY 50 ;']
    for name, direction in pins:
        lines.extend([f'  PIN {name}', f'    DIRECTION {direction} ;', '    USE SIGNAL ;', f'  END {name}'])
    lines.extend([f'END {macro}', 'END LIBRARY'])
    return '\n'.join(lines) + '\n'


def _lib(cell: str, pins: list[tuple[str, str]]) -> str:
    body = ''.join(f'pin({n}){{direction:{d.lower()};}}' for n, d in pins)
    return f'library(t){{cell({cell}){{{body}}}}}\n'


class FileIdentityAndRelocationTests(unittest.TestCase):
    def test_path_normalization_wrapper_stripping_and_collision_guard(self):
        # 1) Three PCIE re-root layouts converge to identical canonical paths
        d1 = {
            'LEF': ['1.00a_pre3/lef/pcie_phy.lef'],
            'LIBERTY': ['1.00a_pre3/timing/pcie_phy_tt_0p75v_25c.lib'],
            'GDS': ['1.00a_pre3/gds/pcie_phy.gds'],
            'DOC': ['README.txt'],
        }
        d2 = {
            'LEF': ['1.04a/lef/pcie_phy.lef'],
            'LIBERTY': ['1.04a/timing/pcie_phy_tt_0p75v_25c.lib'],
            'GDS': ['1.04a/gds/pcie_phy.gds'],
            'DOC': ['README.txt'],
        }
        d3 = {
            'LEF': ['dwc_pcie5_pma_x4/1.04a/lef/pcie_phy.lef'],
            'LIBERTY': ['dwc_pcie5_pma_x4/1.04a/timing/pcie_phy_tt_0p75v_25c.lib'],
            'GDS': ['dwc_pcie5_pma_x4/1.04a/gds/pcie_phy.gds'],
            'DOC': ['dwc_pcie5_pma_x4/1.04a/README.txt'],
        }
        r1 = analyze_delivery_identities(d1)
        r2 = analyze_delivery_identities(d2)
        r3 = analyze_delivery_identities(d3)

        self.assertEqual(r1['detected_strip_prefix'], '1.00a_pre3')
        self.assertEqual(r2['detected_strip_prefix'], '1.04a')
        self.assertEqual(r3['detected_strip_prefix'], 'dwc_pcie5_pma_x4/1.04a')

        self.assertEqual(r1['by_rel'][('LEF', '1.00a_pre3/lef/pcie_phy.lef')], 'lef/pcie_phy.lef')
        self.assertEqual(r2['by_rel'][('LEF', '1.04a/lef/pcie_phy.lef')], 'lef/pcie_phy.lef')
        self.assertEqual(r3['by_rel'][('LEF', 'dwc_pcie5_pma_x4/1.04a/lef/pcie_phy.lef')], 'lef/pcie_phy.lef')
        self.assertEqual(r1['collisions'], {})
        self.assertEqual(r2['collisions'], {})
        self.assertEqual(r3['collisions'], {})

        # 2) Intra-delivery collision guard: coexisting 1.00a_pre3 and 1.04a inside SAME delivery MUST NOT collapse!
        mixed_same_delivery = {
            'LEF': ['1.00a_pre3/lef/pcie_phy.lef', '1.04a/lef/pcie_phy.lef'],
            'LIBERTY': ['1.00a_pre3/timing/pcie_phy_tt.lib', '1.04a/timing/pcie_phy_tt.lib'],
        }
        rm = analyze_delivery_identities(mixed_same_delivery)
        self.assertEqual(rm['detected_strip_prefix'], '')
        self.assertEqual(rm['by_rel'][('LEF', '1.00a_pre3/lef/pcie_phy.lef')], '1.00a_pre3/lef/pcie_phy.lef')
        self.assertEqual(rm['by_rel'][('LEF', '1.04a/lef/pcie_phy.lef')], '1.04a/lef/pcie_phy.lef')
        self.assertEqual(rm['collisions'], {})

        # Even explicit strip_patterns that would cause an intra-delivery collision MUST be rejected!
        rm_forced = analyze_delivery_identities(
            mixed_same_delivery,
            policy={'enabled': True, 'strip_patterns': [r'^1\.[0-9]+']},
        )
        self.assertEqual(rm_forced['by_rel'][('LEF', '1.00a_pre3/lef/pcie_phy.lef')], '1.00a_pre3/lef/pcie_phy.lef')
        self.assertEqual(rm_forced['by_rel'][('LEF', '1.04a/lef/pcie_phy.lef')], '1.04a/lef/pcie_phy.lef')

        # 3) Technical view anchor folder (e.g. single-view `LEF/ip.lef`) is NEVER stripped
        single_view = {'LEF': ['LEF/ip_top.lef']}
        rs = analyze_delivery_identities(single_view)
        self.assertEqual(rs['detected_strip_prefix'], '')
        self.assertEqual(rs['by_rel'][('LEF', 'LEF/ip_top.lef')], 'LEF/ip_top.lef')

    def test_four_tier_lazy_fingerprint_io_bounds_and_cache(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cache = FingerprintCache(root / '.fingerprint_cache.json')

            # Create 2 MiB binary GDS files (> 192 KiB threshold) with backdated mtime (> 50ms racy window)
            big_size = 2 * 1024 * 1024
            payload_a = (b'HEAD' * 16384) + (b'\x11' * (big_size - 131072)) + (b'TAIL' * 16384)
            gds1 = root / 'v1/a.gds'
            gds2 = root / 'v2/a.gds'
            gds_diff_size = root / 'v3/a.gds'
            gds_diff_tail = root / 'v4/a.gds'
            _write_bytes(gds1, payload_a)
            _write_bytes(gds2, payload_a)
            _write_bytes(gds_diff_size, payload_a + b'X')
            _write_bytes(gds_diff_tail, payload_a[:-4] + b'DIFF')
            # Backdate mtimes by 5 seconds so L3 cache never hits 50ms racy-mtime guard
            old_ts = time.time() - 5.0
            for p in (gds1, gds2, gds_diff_size, gds_diff_tail):
                os.utime(p, (old_ts, old_ts))

            # L0: size diff -> 0 bytes read!
            r_size = compare_file_pair_lazy(gds1, gds_diff_size, view='GDS', relocated=True, cache=cache)
            self.assertEqual(r_size['identity_state'], 'MODIFIED')
            self.assertEqual(r_size['fingerprint_level'], 'L0_SIZE')
            self.assertEqual(r_size['bytes_read'], 0)

            # L0: hardlink / same inode -> 0 bytes read!
            gds_hl = root / 'v2_hl/a.gds'
            gds_hl.parent.mkdir(parents=True, exist_ok=True)
            os.link(gds1, gds_hl)
            r_ino = compare_file_pair_lazy(gds1, gds_hl, view='GDS', relocated=True, cache=cache)
            self.assertEqual(r_ino['identity_state'], 'RELOCATED_UNCHANGED')
            self.assertEqual(r_ino['fingerprint_level'], 'L0_INODE')
            self.assertEqual(r_ino['bytes_read'], 0)

            # L1: identical 2 MiB GDS stops at 192 KiB per file -> RELOCATED_QUICK_MATCH (honest!)
            r_l1 = compare_file_pair_lazy(gds1, gds2, view='GDS', relocated=True, cache=cache)
            self.assertEqual(r_l1['identity_state'], 'RELOCATED_QUICK_MATCH')
            self.assertEqual(r_l1['fingerprint_level'], 'L1_SAMPLE')
            self.assertEqual(r_l1['bytes_read'], 2 * SAMPLE_TOTAL_THRESHOLD)

            # L3 cache hit on reloaded cache -> 0 bytes read!
            cache.save()
            cache2 = FingerprintCache(root / '.fingerprint_cache.json')
            r_l3 = compare_file_pair_lazy(gds1, gds2, view='GDS', relocated=True, cache=cache2)
            self.assertEqual(r_l3['identity_state'], 'RELOCATED_QUICK_MATCH')
            self.assertEqual(r_l3['bytes_read'], 0)
            self.assertEqual(r_l3['cache_hits'], 2)

            # Explicit verify_full_hash=True -> escalates to FULL_BLAKE2B -> RELOCATED_UNCHANGED
            r_full = compare_file_pair_lazy(gds1, gds2, view='GDS', relocated=True, cache=cache2, verify_full_hash=True)
            self.assertEqual(r_full['identity_state'], 'RELOCATED_UNCHANGED')
            self.assertEqual(r_full['fingerprint_level'], 'FULL_BLAKE2B')
            self.assertEqual(r_full['bytes_read'], 2 * big_size)

            # L1 detects tail modification with same file size using only <= 192 KiB read
            r_tail = compare_file_pair_lazy(gds1, gds_diff_tail, view='GDS', relocated=True, cache=cache2)
            self.assertEqual(r_tail['identity_state'], 'MODIFIED')
            self.assertEqual(r_tail['fingerprint_level'], 'L1_SAMPLE')
            self.assertLessEqual(r_tail['bytes_read'], SAMPLE_TOTAL_THRESHOLD)  # gds1 cached!

            # L2: parser SHA-256 reuse -> 0 extra I/O
            r_l2 = compare_file_pair_lazy(
                gds1, gds2, view='LEF', relocated=True, cache=cache2,
                old_sha256='abc123', new_sha256='abc123',
            )
            self.assertEqual(r_l2['identity_state'], 'RELOCATED_UNCHANGED')
            self.assertEqual(r_l2['fingerprint_level'], 'L2_SHA256')
            self.assertEqual(r_l2['bytes_read'], 0)

    def test_pcie_three_delivery_reroot_effective_dedup_diff_and_reports(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()

            big_gds_v1 = b'GDS_V1_' + (b'\x22' * (512 * 1024))
            big_db_same = b'DB_BIN_' + (b'\x33' * (400 * 1024))
            pins_v1 = [('CLK', 'INPUT'), ('DOUT', 'OUTPUT')]
            pins_v2 = [('CLK', 'INPUT'), ('DOUT', 'OUTPUT'), ('TEST_EN', 'INPUT')]

            # Delivery 1: 1.00a_pre3/ (1 LEF + 30 .lib + 30 .db + 1 big .gds = 62 files)
            d1_root = raw / 'Vendor_A/PCIE/20261001_v1/1.00a_pre3'
            _write(d1_root / 'lef/pcie_phy.lef', _lef('PCIE_PHY', 100.0, pins_v1))
            _write_bytes(d1_root / 'gds/pcie_phy.gds', big_gds_v1)
            for idx in range(30):
                cname = f'tt_0p75v_{idx:02d}c' if idx == 0 else f'ss_0p675v_{idx:02d}c'
                _write(d1_root / f'timing/pcie_phy_{cname}.lib', _lib('PCIE_PHY', pins_v1))
                _write_bytes(d1_root / f'timing/pcie_phy_{cname}.db', big_db_same)

            # Delivery 2: 1.04a/ (re-rooted! LEF resized 100->125 & adds TEST_EN; Liberty adds TEST_EN;
            #             .gds & .db byte-identical; + 1 truly new doc file = 63 files)
            d2_root = raw / 'Vendor_A/PCIE/20261016_v2/1.04a'
            _write(d2_root / 'lef/pcie_phy.lef', _lef('PCIE_PHY', 125.0, pins_v2))
            _write_bytes(d2_root / 'gds/pcie_phy.gds', big_gds_v1)
            _write(d2_root / 'doc/errata.txt', '1.04a release notes\n')
            for idx in range(30):
                cname = f'tt_0p75v_{idx:02d}c' if idx == 0 else f'ss_0p675v_{idx:02d}c'
                _write(d2_root / f'timing/pcie_phy_{cname}.lib', _lib('PCIE_PHY', pins_v2))
                _write_bytes(d2_root / f'timing/pcie_phy_{cname}.db', big_db_same)

            # Delivery 3: dwc_pcie5_pma_x4/1.04a/ (pure repackage move! ALL 63 files byte-identical to Delivery 2)
            d3_root = raw / 'Vendor_A/PCIE/20261020_v3/dwc_pcie5_pma_x4/1.04a'
            _write(d3_root / 'lef/pcie_phy.lef', _lef('PCIE_PHY', 125.0, pins_v2))
            _write_bytes(d3_root / 'gds/pcie_phy.gds', big_gds_v1)
            _write(d3_root / 'doc/errata.txt', '1.04a release notes\n')
            for idx in range(30):
                cname = f'tt_0p75v_{idx:02d}c' if idx == 0 else f'ss_0p675v_{idx:02d}c'
                _write(d3_root / f'timing/pcie_phy_{cname}.lib', _lib('PCIE_PHY', pins_v2))
                _write_bytes(d3_root / f'timing/pcie_phy_{cname}.db', big_db_same)

            # Backdate all raw files so L3 cache populates cleanly without racy-mtime skip
            old_ts = time.time() - 5.0
            for p in raw.rglob('*'):
                if p.is_file():
                    os.utime(p, (old_ts, old_ts))

            _write(work / 'path_sources.json', json.dumps({'raw_root': str(raw), 'update_formal': False}))
            refresh_all(work)

            lib_dir = work / 'libraries/Vendor_A/PCIE'

            # 1) L1 delivery_*.json remains 100% pure physical rel_path
            delivs = sorted((lib_dir / 'delivery').glob('delivery_*.json'))
            self.assertEqual(len(delivs), 3)
            d3_doc = json.loads(delivs[-1].read_text(encoding='utf-8'))
            self.assertIn('dwc_pcie5_pma_x4/1.04a/lef/pcie_phy.lef', d3_doc['views']['LEF'])

            # 2) L2 effective_*.json deduplicates by logical_key (ZERO member bloat across re-rooting!)
            effs = sorted((lib_dir / 'effective').glob('effective_PCIE_*.json'))
            self.assertEqual(len(effs), 3)
            e1 = json.loads(effs[0].read_text(encoding='utf-8'))
            e2 = json.loads(effs[1].read_text(encoding='utf-8'))
            e3 = json.loads(effs[2].read_text(encoding='utf-8'))

            def _member_count(eff_doc):
                return sum(len(paths) for versions in eff_doc['views'].values() for paths in versions.values())

            self.assertEqual(_member_count(e1), 62)
            self.assertEqual(_member_count(e2), 63)  # 62 replaced + 1 truly new errata.txt (NOT 125!)
            self.assertEqual(_member_count(e3), 63)  # 63 replaced (NOT 126!)
            self.assertEqual(len(e2.get('relocations') or []), 62)
            self.assertEqual(len(e3.get('relocations') or []), 63)
            # Audit TSV records relocated_from cleanly without 63 fake REMOVEs + 63 fake ADDs
            with (lib_dir / 'log/effective_operations.tsv').open(encoding='utf-8') as fh:
                audit_rows = list(csv.DictReader(fh, delimiter='\t'))
            rev3_pub = next(r for r in audit_rows if r['revision'] == 'rev_0003' and r['status'] == 'PUBLISHED')
            rev3_changes = json.loads(rev3_pub['changes'])
            self.assertEqual(len(rev3_changes), 63)
            self.assertTrue(all(ch.get('relocated_from') for ch in rev3_changes))

            # 3) L3 file_index.json preserves physical rel_path + adds strip_prefix & logical_key
            idx_doc = json.loads((lib_dir / 'file_index.json').read_text(encoding='utf-8'))
            self.assertEqual(
                [d.get('strip_prefix') for d in idx_doc['deliveries']],
                ['1.00a_pre3', '1.04a', 'dwc_pcie5_pma_x4/1.04a'],
            )
            self.assertEqual(
                idx_doc['views']['LEF']['dwc_pcie5_pma_x4/1.04a/lef/pcie_phy.lef']['logical_key'],
                'LEF:lef/pcie_phy.lef',
            )

            # 4) Check rev_0001 (true initial revision) -> all INITIAL, never fake TRULY_NEW
            r1 = run_revision(work, 'Vendor_A', 'PCIE', 'rev_0001', render=False)
            c1 = json.loads(Path(r1['check']).read_text(encoding='utf-8'))
            self.assertEqual(c1['identity_summary']['initial_count'], 62)
            self.assertEqual(c1['identity_summary']['truly_new_count'], 0)
            self.assertEqual(c1['identity_summary']['ambiguous_count'], 0)

            # 5) Check rev_0002 vs rev_0001 (1.00a_pre3 -> 1.04a: path AND content both changed!)
            r2 = run_revision(work, 'Vendor_A', 'PCIE', 'rev_0002', baseline='rev_0001', render=True)
            c2 = json.loads(Path(r2['check']).read_text(encoding='utf-8'))
            # LEF diff ACTUALLY RAN across re-root and detected SIZE 100->125 + PIN TEST_EN!
            self.assertEqual(len(c2['comparisons']), 1)
            self.assertEqual(c2['comparisons'][0]['content_status'], 'CURRENT_CONTENT_DIFF')
            self.assertEqual(c2['comparisons'][0]['baseline_path'], '1.00a_pre3/lef/pcie_phy.lef')
            chg_attrs = {(ch['object_type'], ch['object_name'], ch['attribute']) for ch in c2['changes']}
            self.assertIn(('MACRO', 'PCIE_PHY', 'SIZE'), chg_attrs)
            self.assertIn(('PIN', 'PCIE_PHY/TEST_EN', 'PRESENCE'), chg_attrs)
            # Liberty interface diff ACTUALLY RAN across re-root and detected TEST_EN!
            lib_partials = [p for p in c2['partial_comparisons'] if p['view'] == 'LIBERTY']
            self.assertGreaterEqual(len(lib_partials), 1)
            self.assertTrue(all(p['differences'] for p in lib_partials))
            self.assertTrue(all(p['baseline_path'].startswith('1.00a_pre3/timing/') for p in lib_partials))
            # Identity summary accurately separates MODIFIED, RELOCATED_QUICK_MATCH (big .gds/.db), and TRULY_NEW (errata.txt)
            is2 = c2['identity_summary']
            self.assertEqual(is2['truly_new_count'], 1)
            self.assertEqual(is2['modified_count'], 31)  # 1 LEF + 30 .lib modified
            self.assertEqual(is2['relocated_quick_match_count'], 31)  # 1 big .gds + 30 big .db
            self.assertEqual(is2['ambiguous_count'], 0)

            # 6) Check rev_0003 vs rev_0002 (1.04a -> dwc_pcie5_pma_x4/1.04a: pure identical repackage!)
            r3 = run_revision(work, 'Vendor_A', 'PCIE', 'rev_0003', baseline='rev_0002', render=True)
            c3 = json.loads(Path(r3['check']).read_text(encoding='utf-8'))
            is3 = c3['identity_summary']
            self.assertEqual(is3['relocated_total'], 63)
            self.assertEqual(is3['modified_count'], 0)
            self.assertEqual(is3['truly_new_count'], 0)
            self.assertEqual(is3['ambiguous_count'], 0)
            self.assertEqual(is3['relocated_unchanged_count'], 32)   # 1 LEF + 30 .lib + 1 doc (<=192KB or L2 SHA-256)
            self.assertEqual(is3['relocated_quick_match_count'], 31) # 1 big .gds + 30 big .db (L1 192KB sampling!)
            # LEF comparison across pure repackage reports CURRENT_CONTENT_MATCH!
            self.assertEqual(c3['comparisons'][0]['content_status'], 'CURRENT_CONTENT_MATCH')
            self.assertEqual(c3['comparisons'][0]['baseline_path'], '1.04a/lef/pcie_phy.lef')

            # L3 cache file persisted cleanly
            self.assertTrue((lib_dir / 'log/.fingerprint_cache.json').is_file())

            # 7) Web, Offline HTML, Excel, and Agent ALL share unified ReadModel, 1+5 Summary Deck & Chinese 5-state labels!
            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()
            chk3_name = Path(r3['check']).name
            web_cv = client.get('/path/check/view', query_string={
                'vendor': 'Vendor_A', 'library': 'PCIE', 'name': chk3_name,
            }).get_data(as_text=True)
            self.assertIn('id="sec-summary-deck"', web_cv)
            self.assertIn('vdeck-stage', web_cv)
            self.assertIn('data-vdeck-card="0"', web_cv)
            self.assertIn('rev_0001', web_cv)
            self.assertIn('rev_0002', web_cv)
            self.assertIn('rev_0003', web_cv)
            self.assertIn('id="check-identity-strip"', web_cv)
            self.assertIn('迁移未变', web_cv)
            self.assertIn('迁移快检一致', web_cv)
            self.assertIn('实质变更', web_cv)

            api_files = client.get('/api/v1/check/files', query_string={
                'vendor': 'Vendor_A', 'library': 'PCIE', 'name': chk3_name, 'view': 'LEF',
            }).get_json()
            self.assertEqual(len(api_files['rows']), 1)
            lef_api = api_files['rows'][0]
            self.assertEqual(lef_api['relocated_from'], '1.04a/lef/pcie_phy.lef')
            self.assertEqual(lef_api['identity_state'], 'RELOCATED_UNCHANGED')
            self.assertEqual(lef_api['identity_state_zh'], '迁移未变')
            self.assertEqual(lef_api['baseline_raw_path'], str(d2_root / 'lef/pcie_phy.lef'))
            self.assertEqual(lef_api['target_raw_path'], str(d3_root / 'lef/pcie_phy.lef'))

            off_html = Path(r3['html']).read_text(encoding='utf-8')
            self.assertIn('id="sec-summary-deck"', off_html)
            self.assertIn('vdeck-stage', off_html)
            self.assertIn('data-vdeck-card="0"', off_html)
            self.assertIn('rev_0001', off_html)
            self.assertIn('rev_0002', off_html)
            self.assertIn('rev_0003', off_html)
            self.assertIn('迁移快检一致', off_html)

            wb = openpyxl.load_workbook(r3['excel'], data_only=True)
            sh0_txt = '\n'.join(str(v) for row in wb['00-决策概览'].iter_rows(values_only=True) for v in row if v is not None)
            self.assertIn('逻辑身份与五态迁移', sh0_txt)
            self.assertIn('迁移未变 32 · 迁移快检一致 31 · 实质变更 0 · 真正新增 0 · 待配对冲突 0', sh0_txt)
            self.assertIn('截至本版演进脉络', sh0_txt)
            sh2_rows = list(wb['02-文件版本矩阵'].iter_rows(min_row=6, values_only=True))
            # Strict single-revision scope: ONLY 63 current members (0 old replaced paths, 0 unrelated RAW!)
            self.assertEqual(len(sh2_rows), 63)
            lef_new_xl = next(r for r in sh2_rows if r[2] == 'dwc_pcie5_pma_x4/1.04a/lef/pcie_phy.lef')
            self.assertEqual(lef_new_xl[3], '迁移替换')
            self.assertEqual(lef_new_xl[7], '迁移未变')
            self.assertEqual(lef_new_xl[11], str(d2_root / 'lef/pcie_phy.lef'))
            self.assertEqual(lef_new_xl[12], str(d3_root / 'lef/pcie_phy.lef'))
            gds_new_xl = next(r for r in sh2_rows if r[2] == 'dwc_pcie5_pma_x4/1.04a/gds/pcie_phy.gds')
            self.assertEqual(gds_new_xl[7], '迁移快检一致')

            # Agent tool returns the exact same Chinese 5-state single_rev_summary!
            from ai_lib_qor.agent.tools import get_release_comparison_summary
            agent_sum = get_release_comparison_summary(work, 'Vendor_A', 'PCIE', revision='rev_0003')
            self.assertIn('single_rev_summary', agent_sum)
            self.assertEqual(
                agent_sum['single_rev_summary']['identity_summary_zh'],
                '迁移未变 32 · 迁移快检一致 31 · 实质变更 0 · 真正新增 0 · 待配对冲突 0',
            )
            self.assertEqual(len(agent_sum['single_rev_summary']['up_to_rev_history']), 3)

    def test_ambiguous_logical_key_never_auto_deletes_and_reports_unpaired_ambiguous(self):
        from ai_lib_qor.application.minimal_file_index import build_index
        from ai_lib_qor.application.path_query import build_check_context_from_index

        # Synthesize an index where baseline has 2 distinct paths sharing canonical_path `lef/phy.lef`
        # and target introduces a 3rd path also mapped to `lef/phy.lef` -> MUST report identity_ambiguous=True!
        index = {
            'vendor': 'V',
            'library': 'L',
            'deliveries': [
                {'version': 'v1', 'version_date': '2026-10-01', 'root': '/raw/v1'},
                {'version': 'v2', 'version_date': '2026-10-10', 'root': '/raw/v2'},
            ],
            'nl_snapshots': [],
            'revisions': ['rev_0001', 'rev_0002'],
            'views': {
                'LEF': {
                    'pkgA/lef/phy.lef': {
                        'canonical_path': 'lef/phy.lef',
                        'logical_key': 'LEF:lef/phy.lef',
                        'raw': [{'version': 'v1', 'path': '/raw/v1/pkgA/lef/phy.lef'}],
                        'nl': [],
                        'effective': [{'revision': 'rev_0001', 'version': 'v1', 'path': '/raw/v1/pkgA/lef/phy.lef'}],
                    },
                    'pkgB/lef/phy.lef': {
                        'canonical_path': 'lef/phy.lef',
                        'logical_key': 'LEF:lef/phy.lef',
                        'raw': [{'version': 'v1', 'path': '/raw/v1/pkgB/lef/phy.lef'}],
                        'nl': [],
                        'effective': [{'revision': 'rev_0001', 'version': 'v1', 'path': '/raw/v1/pkgB/lef/phy.lef'}],
                    },
                    'pkgC/lef/phy.lef': {
                        'canonical_path': 'lef/phy.lef',
                        'logical_key': 'LEF:lef/phy.lef',
                        'raw': [{'version': 'v2', 'path': '/raw/v2/pkgC/lef/phy.lef'}],
                        'nl': [],
                        'effective': [{'revision': 'rev_0002', 'version': 'v2', 'path': '/raw/v2/pkgC/lef/phy.lef'}],
                    },
                },
            },
        }
        ctx = build_check_context_from_index('V', 'L', index, 'rev_0002', baseline='rev_0001')
        self.assertEqual(len(ctx['members']), 1)
        self.assertIsNone(ctx['members'][0]['baseline'])
        self.assertTrue(ctx['members'][0]['identity_ambiguous'])

    def test_scale_1695_relocated_files_cold_and_warm_cache_performance(self):
        """Benchmark 1,695 relocated files (1.04a -> dwc_pcie5/1.04a) cold vs warm L3 cache."""
        from ai_lib_qor.application.file_identity import verify_pairs_batch

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            d_old = root / '20261016/1.04a'
            d_new = root / '20261020/dwc_pcie5/1.04a'
            d_old.mkdir(parents=True)
            d_new.mkdir(parents=True)

            # Build 1,695 relocated files: 1,600 small files + 95 large 300KB binary .db/.gds files
            old_views = {'LIBERTY': [], 'DB': [], 'GDS': []}
            new_views = {'LIBERTY': [], 'DB': [], 'GDS': []}
            pairs = []
            big_blob = b'BINARY_BLK_' + (b'\x55' * (300 * 1024))
            old_ts = time.time() - 5.0
            for i in range(1695):
                if i < 1600:
                    view = 'LIBERTY'
                    rel_inner = f'timing/corner_{i:04d}.lib'
                    data = f'library(c{i}){{cell(P){{pin(A){{direction:input;}}}}}}\n'.encode('utf-8')
                elif i < 1690:
                    view = 'DB'
                    rel_inner = f'db/corner_{i:04d}.db'
                    data = big_blob
                else:
                    view = 'GDS'
                    rel_inner = f'gds/blk_{i:04d}.gds'
                    data = big_blob
                p_old = d_old / rel_inner
                p_new = d_new / rel_inner
                p_old.parent.mkdir(parents=True, exist_ok=True)
                p_new.parent.mkdir(parents=True, exist_ok=True)
                p_old.write_bytes(data)
                p_new.write_bytes(data)
                os.utime(p_old, (old_ts, old_ts))
                os.utime(p_new, (old_ts, old_ts))
                old_views[view].append(f'1.04a/{rel_inner}')
                new_views[view].append(f'dwc_pcie5/1.04a/{rel_inner}')
                pairs.append({
                    'view': view,
                    'path': f'dwc_pcie5/1.04a/{rel_inner}',
                    'old_abs': p_old,
                    'new_abs': p_new,
                    'relocated': True,
                })

            # 1) Pure-string normalization aligns 100% (1,695 / 1,695) with 0 collisions
            t0 = time.perf_counter()
            id_old = analyze_delivery_identities(old_views)
            id_new = analyze_delivery_identities(new_views)
            norm_ms = int(round((time.perf_counter() - t0) * 1000))
            self.assertEqual(id_old['detected_strip_prefix'], '1.04a')
            self.assertEqual(id_new['detected_strip_prefix'], 'dwc_pcie5/1.04a')
            self.assertEqual(set(id_old['by_logical'].keys()), set(id_new['by_logical'].keys()))
            self.assertEqual(len(id_old['by_logical']), 1695)
            self.assertEqual(id_old['collisions'], {})
            self.assertEqual(id_new['collisions'], {})
            self.assertLess(norm_ms, 2000)

            # 2) Cold lazy fingerprint batch (1,600 FULL_BLAKE2B + 95 L1 192KB sample)
            cache_path = root / '.fingerprint_cache.json'
            cache_cold = FingerprintCache(cache_path)
            res_cold, stats_cold = verify_pairs_batch(pairs, cache=cache_cold, max_workers=8)
            self.assertEqual(len(res_cold), 1695)
            unchanged_n = sum(1 for r in res_cold.values() if r['identity_state'] == 'RELOCATED_UNCHANGED')
            quick_n = sum(1 for r in res_cold.values() if r['identity_state'] == 'RELOCATED_QUICK_MATCH')
            self.assertEqual(unchanged_n, 1600)
            self.assertEqual(quick_n, 95)
            # Large binary files NEVER read full 300KB: strictly bounded to 192KB each
            max_expected_bytes = (1600 * 2 * 100) + (95 * 2 * SAMPLE_TOTAL_THRESHOLD)
            self.assertLessEqual(stats_cold['bytes_read'], max_expected_bytes)

            # 3) Warm L3 cache batch -> 0 bytes read, 3,390 cache hits!
            cache_warm = FingerprintCache(cache_path)
            res_warm, stats_warm = verify_pairs_batch(pairs, cache=cache_warm, max_workers=8)
            self.assertEqual(len(res_warm), 1695)
            self.assertEqual(stats_warm['bytes_read'], 0)
            self.assertEqual(stats_warm['cache_hits'], 1695 * 2)

    def test_patch_drop_separates_delivery_from_composed_effective_and_deduplicates_root_causes(self):
        """A 3-file patch drop under __prev_file__ must NOT mark inherited files as TRULY_NEW or MODIFIED,
        must compute active_parseable denominator excluding binaries/skipped views, deduplicate cross-corner
        failures into root causes with source attribution, and display delivery version as hero + 合成有效版本."""
        from ai_lib_qor.application.minimal_checks import run_revision
        from ai_lib_qor.application.path_config import update_library_config
        from ai_lib_qor.application.path_refresh import refresh_all
        from ai_lib_qor.reporting.qor_views import build_check_view
        from ai_lib_qor.versions.store import validate
        from ai_lib_qor.workbench.path_app import create_path_app

        def _sram_lef(w: int, extra_bist: bool = False) -> str:
            bist = '  PIN BIST_EN\n    DIRECTION INPUT ;\n  END BIST_EN\n' if extra_bist else ''
            return (
                f'VERSION 5.8 ;\nMACRO SRAM_SP\n  SIZE {w} BY 20 ;\n'
                f'  PIN CLK\n    DIRECTION INPUT ;\n  END CLK\n{bist}END SRAM_SP\nEND LIBRARY\n'
            )

        def _sram_lib(corner: str, extra_bist: bool = False) -> str:
            bist = '    pin(BIST_EN) { direction : input; }\n' if extra_bist else ''
            return f'library(sram_{corner}) {{\n  cell(SRAM_SP) {{\n    pin(CLK) {{ direction : input; }}\n{bist}  }}\n}}\n'

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()

            # v1 (initial full: 1 LEF + 2 LIB + 2 DB + 1 GDS + 1 VERILOG = 7 files)
            d1 = raw / 'V1/SRAM/20261015_v1'
            for rel, data in (
                ('lef/sram_sp.lef', _sram_lef(100)),
                ('lib/sram_tt0p75v25c.lib', _sram_lib('tt')),
                ('lib/sram_ss0p675v125c.lib', _sram_lib('ss')),
                ('db/sram_tt0p75v25c.db', 'DB_V1_TT'),
                ('db/sram_ss0p675v125c.db', 'DB_V1_SS'),
                ('gds/sram_sp.gds', 'GDS_V1'),
                ('verilog/sram_sp.v', 'module SRAM_SP(input CLK); endmodule\n'),
            ):
                p = d1 / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(data, encoding='utf-8')

            # v2 (updates 1 LIB + 1 DB, adds 1 LIB + 1 DB -> total 9 effective members)
            d2 = raw / 'V1/SRAM/20261101_v2'
            for rel, data in (
                ('lib/sram_tt0p75v25c.lib', _sram_lib('tt') + '/* v2 timing */\n'),
                ('db/sram_tt0p75v25c.db', 'DB_V2_TT_LONGER_PAYLOAD'),
                ('lib/sram_ff0p825vm40c.lib', _sram_lib('ff')),
                ('db/sram_ff0p825vm40c.db', 'DB_V2_FF'),
            ):
                p = d2 / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(data, encoding='utf-8')

            # v3_patch (ONLY 3 files: updates LEF with SIZE+BIST_EN, updates ss LIB with BIST_EN, adds sf LIB without DB!)
            d3 = raw / 'V1/SRAM/20261120_v3_patch'
            for rel, data in (
                ('lef/sram_sp.lef', _sram_lef(112, extra_bist=True)),
                ('lib/sram_ss0p675v125c.lib', _sram_lib('ss', extra_bist=True)),
                ('lib/sram_sf0p675vm40c.lib', _sram_lib('sf', extra_bist=False)),
            ):
                p = d3 / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(data, encoding='utf-8')

            (work / 'path_sources.json').write_text(json.dumps({
                'raw_root': str(raw),
                'update_formal': False,
            }), encoding='utf-8')
            refresh_all(work)
            update_library_config(work, 'V1', 'SRAM', {'skip_parse_views': ['VERILOG']})

            r3 = run_revision(work, 'V1', 'SRAM', 'rev_0003', baseline='__prev_file__', render=True)
            c3 = json.loads(Path(r3['check']).read_text(encoding='utf-8'))
            validate(c3, 'check_result_path')

            # 1) Orthogonal delivery_origin vs identity_state: 3 delivered + 7 inherited = 10 total members
            is3 = c3['identity_summary']
            self.assertEqual(len(c3['files']), 10)
            self.assertEqual(is3['this_drop_count'], 3)
            self.assertEqual(is3['inherited_count'], 7)
            self.assertEqual(is3['truly_new_count'], 1)   # ONLY sf .lib (ZERO inherited files!)
            self.assertEqual(is3['modified_count'], 2)    # ONLY updated LEF + ss .lib (ZERO stale v2 files!)
            self.assertEqual(is3['unchanged_count'], 7)   # All 7 inherited files locked to UNCHANGED!

            # Only the updated ss .lib produces differences; inherited tt/ff .lib have ZERO stale v2 diffs!
            pc_diff_paths = {p['path'] for p in (c3.get('partial_comparisons') or ()) if p.get('differences')}
            self.assertEqual(pc_diff_paths, {'lib/sram_ss0p675v125c.lib'})

            # 2) Unified ReadModel separates hero delivery version + 合成有效版本 + root-cause dedup + active parseable
            view_data = build_check_view(work, 'V1', 'SRAM', Path(r3['check']).name)
            srs = view_data['single_rev_summary']
            cur_card = srs['current_card']
            self.assertEqual(cur_card['display_version'], '20261120_v3_patch')
            self.assertEqual(cur_card['snapshot_label'], '合成有效版本 rev_0003')
            self.assertEqual(cur_card['drop_kind_zh'], '增量补丁')
            self.assertEqual(cur_card['compare_ref_zh'], '较 20261101_v2')
            # Parse denominator excludes 3 .db + 1 .gds + 1 skipped .v -> 5 / 5 (100%)
            self.assertEqual(cur_card['parsed_files'], 5)
            self.assertEqual(cur_card['active_parseable'], 5)
            self.assertEqual(cur_card['active_parse_pct'], 100.0)
            self.assertEqual(cur_card['excluded_total'], 5)
            # Substantive changes count BOTH LEF + ss LIB = 2 files, 3 object changes (SIZE + BIST_EN in LEF + BIST_EN in LIB)
            self.assertEqual(cur_card['diff_files'], 2)
            self.assertEqual(cur_card['obj_changes'], 3)
            # 3 corner missing BIST_EN -> 1 FAIL root cause; .lib-only incremental patch missing .db -> 1 INCONCLUSIVE root cause!
            self.assertEqual(cur_card['fail_checks'], 3)
            self.assertEqual(cur_card['fail_root_causes'], 1)
            self.assertEqual(cur_card['inc_checks'], 1)
            self.assertEqual(cur_card['inc_root_causes'], 1)
            self.assertIn('+Pin', cur_card['change_summary_zh'])
            self.assertIn('BIST_EN', cur_card['narrative_zh'])
            self.assertIn('100.0×20.0 → 112.0×20.0', cur_card['narrative_zh'])
            self.assertIn('【AI LIB 版本验收简报】', cur_card['brief_copy_text'])
            blocker_joined = '\n'.join(b['text'] for b in cur_card['blocker_lines'])
            self.assertIn('本版新 LEF ↔ 沿用旧 LIB', blocker_joined)
            self.assertIn('交付缺件', blocker_joined)

            # 3) Web, Offline HTML, and Excel ALL share unified narrative + active parseable + root-cause blockers
            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            web_html = app.test_client().get('/path/check/view', query_string={
                'vendor': 'V1', 'library': 'SRAM', 'name': Path(r3['check']).name,
            }).get_data(as_text=True)
            self.assertIn('20261120_v3_patch', web_html)
            self.assertIn('合成有效版本 rev_0003', web_html)
            self.assertIn('本版新 LEF ↔ 沿用旧 LIB', web_html)
            self.assertIn('5/5 (100%)', web_html)
            self.assertIn('复制简报', web_html)

            off_html = Path(r3['html']).read_text(encoding='utf-8')
            self.assertIn('20261120_v3_patch', off_html)
            self.assertIn('合成有效版本 rev_0003', off_html)
            self.assertIn('本版新 LEF ↔ 沿用旧 LIB', off_html)
            self.assertIn('复制简报', off_html)

            wb_p = openpyxl.load_workbook(r3['excel'], data_only=True)
            sh0_p = '\n'.join(str(v) for row in wb_p['00-决策概览'].iter_rows(values_only=True) for v in row if v is not None)
            self.assertIn('BIST_EN', sh0_p)
            self.assertIn('100.0×20.0 → 112.0×20.0', sh0_p)
            self.assertIn('5 / 5（100%', sh0_p)
            wb_p.close()

            # 4) Designer waiver propagates consistently across Web card, Excel 00-决策概览, and Agent tool!
            update_library_config(work, 'V1', 'SRAM', {
                'accepted_findings': [{
                    'check_id': 'LEF_LIBERTY_PIN_MATCH',
                    'object_name': '*BIST_EN*',
                    'reason': '设计师确认 BIST_EN 仅需 ss Corner 同步',
                    'confirmed_by': 'lead_ic',
                }],
            })
            view_waived = build_check_view(work, 'V1', 'SRAM', Path(r3['check']).name)
            w_card = view_waived['single_rev_summary']['current_card']
            self.assertEqual(w_card['fail_root_causes'], 0)
            self.assertEqual(w_card['waived_fail_root_causes'], 1)
            self.assertIn('已豁免 1 类', w_card['decision_badge_zh'])

            from ai_lib_qor.agent.tools import get_release_comparison_summary
            ag = get_release_comparison_summary(work, 'V1', 'SRAM', revision='rev_0003')
            self.assertEqual(ag['single_rev_summary']['fail_root_causes'], 0)
            self.assertEqual(ag['single_rev_summary']['waived_fail_root_causes'], 1)
            self.assertIn('BIST_EN', ag['single_rev_summary']['narrative_zh'])

            from ai_lib_qor.reporting.check_renderer import render_excel_from_check
            waived_xlsx = root / 'waived_check.xlsx'
            render_excel_from_check(work, 'V1', 'SRAM', Path(r3['check']).name, excel_path=waived_xlsx)
            wb_w = openpyxl.load_workbook(waived_xlsx, data_only=True)
            sh0_w = '\n'.join(str(v) for row in wb_w['00-决策概览'].iter_rows(values_only=True) for v in row if v is not None)
            self.assertIn('0 未豁免阻塞（1 类已获设计确认豁免）', sh0_w)
            wb_w.close()


if __name__ == '__main__':
    unittest.main()
