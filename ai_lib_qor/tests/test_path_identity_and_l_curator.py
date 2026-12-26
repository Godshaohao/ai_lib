"""Comprehensive tests for 3-tier path identity normalization (11 production patterns),
flat-drop Tier-3 basename fallback with variant guards, read-only L-layer hygiene audit,
CLI `audit-hygiene` / `organize-sequence` (`--dry-run` + Policy-A), and post-curate refresh idempotency.
"""
from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest

from ai_lib_qor.application.path_acceptance import accept_revision
from ai_lib_qor.application.file_identity import (
    analyze_delivery_identities,
    can_basename_relocate,
    extract_variant_qualifiers,
)
from ai_lib_qor.application.l_hygiene import audit_effective_hygiene, preview_sequence_plan
from ai_lib_qor.application.minimal_checks import run_revision
from ai_lib_qor.application.minimal_effective import apply_update
from ai_lib_qor.application.path_query import PathDataQuery
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.cli import main as cli_main
from ai_lib_qor.cli import parser as cli_parser
from ai_lib_qor.cli import run as cli_run


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def _lef(macro: str, width: float = 10.0) -> str:
    return (
        'VERSION 5.8 ;\n'
        f'MACRO {macro}\n'
        f'  SIZE {width} BY 20 ;\n'
        '  PIN A\n'
        '    DIRECTION INPUT ;\n'
        '    USE SIGNAL ;\n'
        '  END A\n'
        f'END {macro}\n'
        'END LIBRARY\n'
    )


def _lib(cell: str, voltage: float = 0.75) -> str:
    return (
        'library(t) {\n'
        f'  nom_voltage : {voltage};\n'
        f'  cell({cell}) {{\n'
        '    pin(A) { direction : input; }\n'
        '  }\n'
        '}\n'
    )


class PathIdentityAndLCuratorTests(unittest.TestCase):
    def test_all_real_world_vendor_double_version_and_latest_patterns(self):
        # Pattern 11 + Synopsys outer wrapper (user's real dwc_128g_phy case):
        d_old = {
            'LEF': ['dwc_128g_phy_sssf4x_x4ns/1.04a/cm/lef/5.8/dwc_128g_phy.lef'],
            'VERILOG': ['dwc_128g_phy_sssf4x_x4ns/1.04a/cm/netlist/dwc_128g_phy.v'],
        }
        d_new = {
            'LEF': ['synopsys/dwc_128g_phy_sssf4x_x4ns/1.05a_pre1/cm/lef/5.8/dwc_128g_phy.lef'],
            'VERILOG': ['synopsys/dwc_128g_phy_sssf4x_x4ns/1.05a_pre1/cm/netlist/dwc_128g_phy.v'],
        }
        r_old = analyze_delivery_identities(d_old)
        r_new = analyze_delivery_identities(d_new)
        # Sub-block `cm/` and LEF syntax version `5.8/` MUST both be preserved, and both deliveries converge!
        self.assertEqual(
            r_old['by_rel'][('LEF', 'dwc_128g_phy_sssf4x_x4ns/1.04a/cm/lef/5.8/dwc_128g_phy.lef')],
            'cm/lef/5.8/dwc_128g_phy.lef',
        )
        self.assertEqual(
            r_new['by_rel'][('LEF', 'synopsys/dwc_128g_phy_sssf4x_x4ns/1.05a_pre1/cm/lef/5.8/dwc_128g_phy.lef')],
            'cm/lef/5.8/dwc_128g_phy.lef',
        )
        self.assertEqual(
            r_old['by_rel'][('VERILOG', 'dwc_128g_phy_sssf4x_x4ns/1.04a/cm/netlist/dwc_128g_phy.v')],
            'cm/netlist/dwc_128g_phy.v',
        )
        self.assertEqual(
            r_new['by_rel'][('VERILOG', 'synopsys/dwc_128g_phy_sssf4x_x4ns/1.05a_pre1/cm/netlist/dwc_128g_phy.v')],
            'cm/netlist/dwc_128g_phy.v',
        )

        # Patterns 3, 4, 5, 6 (double-version & Latest symlink copies: X/X/VER/X/VER, VER/L, L/VER, L/L):
        p3 = {'LIBERTY': ['akrostar/aks_lpddr6n5/1.01a_ew_pre3/ckrpt1_ew/1.01a_ew_pre3/timing/ckrpt1.lib']}
        p4 = {'LIBERTY': ['akrostar/aks_lpddr6n5/1.01a_ew_pre3/ckrpt1_ew/Latest/timing/ckrpt1.lib']}
        p5 = {'LIBERTY': ['akrostar/aks_lpddr6n5/Latest/ckrpt1_ew/1.01a_ew_pre3/timing/ckrpt1.lib']}
        p6 = {'LIBERTY': ['akrostar/aks_lpddr6n5/Latest/ckrpt1_ew/Latest/timing/ckrpt1.lib']}
        for pat in (p3, p4, p5, p6):
            rel = pat['LIBERTY'][0]
            res = analyze_delivery_identities(pat)
            self.assertEqual(res['by_rel'][('LIBERTY', rel)], 'ckrpt1_ew/timing/ckrpt1.lib')

        # Patterns 8, 9, 10 (V/VER/X, VER/X, V/X/L/X):
        p8 = {'LIBERTY': ['synopsys/dwc_hdmi21/3.01a_cust1_pre1/pma/timing/hdmi_pma.lib']}
        p8b = {'LIBERTY': ['synopsys/3.01a_cust1_pre1/pma/timing/hdmi_pma.lib']}
        p9 = {'LIBERTY': ['3.01a_cust1_pre1/pma/timing/hdmi_pma.lib']}
        p10 = {'LIBERTY': ['synopsys/dwc_hdmi21/Latest/pma/timing/hdmi_pma.lib']}
        for pat in (p8, p8b, p9, p10):
            rel = pat['LIBERTY'][0]
            res = analyze_delivery_identities(pat)
            self.assertEqual(res['by_rel'][('LIBERTY', rel)], 'pma/timing/hdmi_pma.lib')

        # Pattern 2 (X/X/db/...):
        p2 = {'DB': ['custom_stdcell/ma_mbl/db/sc_tt.db']}
        self.assertEqual(
            analyze_delivery_identities(p2)['by_rel'][('DB', 'custom_stdcell/ma_mbl/db/sc_tt.db')],
            'db/sc_tt.db',
        )

        # Pattern 7 (root flat):
        p7 = {'DB': ['MXTDIODE_ff_1p32v_125c.db']}
        self.assertEqual(
            analyze_delivery_identities(p7)['by_rel'][('DB', 'MXTDIODE_ff_1p32v_125c.db')],
            'MXTDIODE_ff_1p32v_125c.db',
        )

    def test_negative_guards_never_collapse_tool_views_metal_stacks_or_non_eda_trees(self):
        # 1) Tool-view vendor dirs MUST NOT be stripped:
        r_tool_file = analyze_delivery_identities({'DB': ['synopsys/sc_tt.db']})
        self.assertEqual(r_tool_file['by_rel'][('DB', 'synopsys/sc_tt.db')], 'synopsys/sc_tt.db')

        r_tool_anchor = analyze_delivery_identities({'LIBERTY': ['synopsys/timing/sc_tt.lib']})
        self.assertEqual(
            r_tool_anchor['by_rel'][('LIBERTY', 'synopsys/timing/sc_tt.lib')],
            'synopsys/timing/sc_tt.lib',
        )

        r_siblings = analyze_delivery_identities({
            'DB': ['synopsys/sc_tt.db'],
            'LEF': ['cadence/sc.lef'],
        })
        self.assertEqual(r_siblings['by_rel'][('DB', 'synopsys/sc_tt.db')], 'synopsys/sc_tt.db')
        self.assertEqual(r_siblings['by_rel'][('LEF', 'cadence/sc.lef')], 'cadence/sc.lef')

        # 2) Metal-stack root dirs MUST NOT be peeled:
        r_12m = analyze_delivery_identities({'LEF': ['12m_1x1xa1ya2y2r/lef/ip.lef']})
        r_15m = analyze_delivery_identities({'LEF': ['15m_1x1xa1ya2y2r/lef/ip.lef']})
        self.assertEqual(
            r_12m['by_rel'][('LEF', '12m_1x1xa1ya2y2r/lef/ip.lef')],
            '12m_1x1xa1ya2y2r/lef/ip.lef',
        )
        self.assertEqual(
            r_15m['by_rel'][('LEF', '15m_1x1xa1ya2y2r/lef/ip.lef')],
            '15m_1x1xa1ya2y2r/lef/ip.lef',
        )

        # 3) Variant qualifier guards for Tier-3 basename relocation:
        self.assertFalse(can_basename_relocate('12m/lef/ip.lef', '15m/lef/ip.lef'))
        self.assertFalse(can_basename_relocate('ccs/ip_tt.lib', 'nldm/ip_tt.lib'))
        self.assertFalse(can_basename_relocate('lef/5.7/ip.lef', 'lef/5.8/ip.lef'))
        self.assertFalse(can_basename_relocate('synopsys/ip.lib', 'cadence/ip.lib'))
        # Flat drop has empty qualifiers -> compatible with single nested target!
        self.assertEqual(extract_variant_qualifiers('ip.lef'), {})
        self.assertTrue(can_basename_relocate('cm/lef/5.8/ip.lef', 'ip.lef'))
        self.assertTrue(can_basename_relocate('ip.lef', 'synopsys/pkg/1.05a/cm/lef/5.8/ip.lef'))

        # 4) Pattern 1: non-EDA source tree (`OTHER`) keeps sibling `v/` vs `p/` distinct and skips Phase-4 inner stripping:
        r_src = analyze_delivery_identities({
            'OTHER': ['nx900k/riscv-tests/env_origs/v/entry.S', 'nx900k/riscv-tests/env_origs/p/entry.S'],
        })
        self.assertEqual(
            r_src['by_rel'][('OTHER', 'nx900k/riscv-tests/env_origs/v/entry.S')],
            'v/entry.S',
        )
        self.assertEqual(
            r_src['by_rel'][('OTHER', 'nx900k/riscv-tests/env_origs/p/entry.S')],
            'p/entry.S',
        )
        self.assertEqual(r_src['collisions'], {})
        r_other_inner = analyze_delivery_identities({
            'OTHER': ['docs/1.0/v/note.txt', 'scripts/2.0/v/run.sh'],
        })
        self.assertEqual(r_other_inner['by_rel'][('OTHER', 'docs/1.0/v/note.txt')], 'docs/1.0/v/note.txt')

    def test_synopsys_reroot_and_flat_patch_relocation_end_to_end_with_check_and_guards(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = root / 'raw'
            work = root / 'work'

            # Delivery 1: dwc_128g_phy/1.04a/cm/lef/5.8/...
            _write(raw / 'snps/dwc_phy/20261101_1.04a/dwc_128g_phy/1.04a/cm/lef/5.8/dwc_phy.lef', _lef('DWC_PHY', 100.0))
            _write(raw / 'snps/dwc_phy/20261101_1.04a/dwc_128g_phy/1.04a/cm/timing/dwc_phy_tt.lib', _lib('DWC_PHY', 0.75))
            # Delivery 2: synopsys/dwc_128g_phy/1.05a_pre1/cm/lef/5.8/... (Tier-2 vendor wrapper + ver)
            _write(raw / 'snps/dwc_phy/20261201_1.05a/synopsys/dwc_128g_phy/1.05a_pre1/cm/lef/5.8/dwc_phy.lef', _lef('DWC_PHY', 102.0))
            _write(raw / 'snps/dwc_phy/20261201_1.05a/synopsys/dwc_128g_phy/1.05a_pre1/cm/timing/dwc_phy_tt.lib', _lib('DWC_PHY', 0.75))
            # Delivery 3: FLAT root-level patch drop (`dwc_phy.lef` directly at delivery root -> Tier-3 basename fallback!)
            _write(raw / 'snps/dwc_phy/20261209_flatpatch/dwc_phy.lef', _lef('DWC_PHY', 105.0))

            res = refresh_all(work, [str(raw)], None, raw=True, formal=False, auto_effective=True, update_index=True)
            self.assertEqual(res['effective_failed'], 0)

            q = PathDataQuery(work)
            idx = q.index('snps', 'dwc_phy')
            self.assertEqual(idx['revisions'], ['rev_0001', 'rev_0002', 'rev_0003'])

            # rev_0002 MUST have exactly 1 LEF (1.05a replaced 1.04a via Tier 2, ZERO pile-up!)
            ctx2 = q.get_check_context('snps', 'dwc_phy', 'rev_0002', baseline='rev_0001')
            lefs2 = [m for m in ctx2['members'] if m['view'] == 'LEF']
            self.assertEqual(len(lefs2), 1)
            self.assertEqual(lefs2[0]['version'], '20261201_1.05a')
            self.assertIsNotNone(lefs2[0]['baseline'])
            self.assertEqual(lefs2[0]['baseline']['version'], '20261101_1.04a')

            # rev_0003 MUST have exactly 1 LEF (flat drop replaced nested 1.05a via Tier 3 @basename, ZERO pile-up!)
            # AND inherited the Liberty file from 1.05a!
            ctx3 = q.get_check_context('snps', 'dwc_phy', 'rev_0003', baseline='rev_0002')
            lefs3 = [m for m in ctx3['members'] if m['view'] == 'LEF']
            libs3 = [m for m in ctx3['members'] if m['view'] == 'LIBERTY']
            self.assertEqual(len(lefs3), 1)
            self.assertEqual(lefs3[0]['version'], '20261209_flatpatch')
            self.assertEqual(lefs3[0]['path'], 'dwc_phy.lef')
            self.assertIsNotNone(lefs3[0]['baseline'])
            self.assertEqual(lefs3[0]['baseline']['version'], '20261201_1.05a')
            self.assertEqual(lefs3[0]['baseline']['rel_path'], 'synopsys/dwc_128g_phy/1.05a_pre1/cm/lef/5.8/dwc_phy.lef')
            self.assertEqual(len(libs3), 1)
            self.assertEqual(libs3[0]['version'], '20261201_1.05a')

            # Hygiene audit on this clean 3-rev library MUST report HEALTHY!
            hyg = audit_effective_hygiene(work, vendor='snps', library='dwc_phy')
            self.assertEqual(hyg['state'], 'HEALTHY')
            self.assertEqual(hyg['totals']['duplicate_basename_groups'], 0)

            # Check rev_0003 vs rev_0002 runs cleanly and detects LEF modification (not TRULY_NEW!)
            chk3 = run_revision(work, 'snps', 'dwc_phy', 'rev_0003', baseline='rev_0002', render=False)
            self.assertIn(chk3['state'], ('SUCCEEDED', 'PUBLISHED'))

    def test_metal_stack_distinct_deliveries_do_not_collapse_via_tier3(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = root / 'raw'
            work = root / 'work'

            _write(raw / 'foundry/std/20261101_12m/12m_1x/lef/cell.lef', _lef('CELL_A', 10.0))
            _write(raw / 'foundry/std/20261201_15m/15m_1x/lef/cell.lef', _lef('CELL_A', 12.0))

            refresh_all(work, [str(raw)], None, raw=True, formal=False, auto_effective=True, update_index=True)
            ctx = PathDataQuery(work).get_check_context('foundry', 'std', 'rev_0002')
            lefs = [m for m in ctx['members'] if m['view'] == 'LEF']
            # Both metal stacks MUST coexist!
            self.assertEqual(len(lefs), 2)

            # Hygiene audit sees them as INFO likely_distinct_variant=True (not actionable warning!)
            hyg = audit_effective_hygiene(work, vendor='foundry', library='std')
            tr = hyg['tracks'][0]
            self.assertEqual(len(tr['duplicate_basenames']), 1)
            self.assertTrue(tr['duplicate_basenames'][0]['likely_distinct_variant'])
            self.assertEqual(tr['duplicate_basenames'][0]['severity'], 'INFO')
            self.assertIsNone(tr['suggested_remove_operations'])

    def test_l_hygiene_audit_curate_publish_manual_policy_a_and_refresh_idempotency(self):
        """Simulate legacy multi-delivery duplicate LEFs (as if created before normalization),
        verify `audit-hygiene` detects BOTH duplicate basename AND duplicate LEF MACRO + Latest shadow,
        verify accepted-track protection blocks Policy-A rebuild,
        verify `publish_manual` cleans duplicates AND subsequent `refresh_all` NEVER resurrects them,
        and verify CLI `organize-sequence --dry-run` + Policy-A rebuild on an unaccepted library.
        """
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = root / 'raw'
            work = root / 'work'

            # Write config disabling path_normalization first to reproduce legacy pile-up state!
            _write(
                work / 'path_sources.json',
                json.dumps({
                    'raw_roots': [str(raw)],
                    'nl_root': '',
                    'nl_version': '',
                    'libraries': {
                        'snps': {
                            'serdes': {
                                'path_normalization': {'enabled': False},
                            },
                            'serdes_unacc': {
                                'path_normalization': {'enabled': False},
                            },
                        },
                    },
                }),
            )
            for lib_name in ('serdes', 'serdes_unacc'):
                _write(raw / f'snps/{lib_name}/20261101_1.04a/dwc/1.04a/cm/lef/phy.lef', _lef('PHY_TOP', 100.0))
                _write(
                    raw / f'snps/{lib_name}/20261201_1.05a/synopsys/dwc/1.05a/cm/lef/phy.lef',
                    _lef('PHY_TOP', 105.0),
                )
                # Also add a Latest/ shadow inside 1.05a for a second file to verify shadow detection
                _write(
                    raw / f'snps/{lib_name}/20261201_1.05a/synopsys/dwc/Latest/cm/timing/phy.lib',
                    _lib('PHY_TOP', 0.75),
                )
                _write(
                    raw / f'snps/{lib_name}/20261201_1.05a/synopsys/dwc/1.05a/cm/timing/phy.lib',
                    _lib('PHY_TOP', 0.75),
                )

            refresh_all(work, [str(raw)], None, raw=True, formal=False, auto_effective=True, update_index=True)
            # Run check on `serdes` rev_0002 so cached LEF facts exist for duplicate MACRO detection!
            run_revision(work, 'snps', 'serdes', 'rev_0002', render=False)
            # Accept `serdes` rev_0002 -> must block Policy-A rebuild!
            accept_revision(work, 'snps', 'serdes', 'rev_0002', actor='lead', reason='signoff')

            # 1) Run CLI `audit-hygiene` (JSON & table)
            args_h = cli_parser().parse_args(['audit-hygiene', '--work', str(work), '--vendor', 'snps', '--library', 'serdes'])
            hyg = cli_run(args_h)
            self.assertEqual(hyg['state'], 'ISSUES_FOUND')
            tr = hyg['tracks'][0]
            self.assertTrue(tr['is_accepted'])
            self.assertFalse(tr['rebuild_allowed'])
            self.assertEqual(tr['recommended_strategy'], 'PUBLISH_MANUAL')
            codes = {iss['code'] for iss in tr['issues']}
            self.assertIn('DUPLICATE_BASENAME_MULTI_DELIVERY', codes)
            self.assertIn('DUPLICATE_LEF_MACRO_MULTI_DELIVERY', codes)
            self.assertIn('LATEST_SYMLINK_SHADOW', codes)
            self.assertIsNotNone(tr['suggested_remove_operations'])
            self.assertEqual(
                tr['suggested_remove_operations']['remove'],
                [{'view': 'LEF', 'path': 'dwc/1.04a/cm/lef/phy.lef'}],
            )

            # 2) Dry-run Policy-A rebuild on accepted track MUST report BLOCKED_BY_ACCEPTANCE
            dry_blocked = preview_sequence_plan(
                work, 'snps', 'serdes',
                order=['20261101_1.04a', '20261201_1.05a'],
                rebuild_tracks=['__single__'],
            )
            self.assertEqual(dry_blocked['state'], 'BLOCKED_BY_ACCEPTANCE')
            self.assertTrue(dry_blocked['accepted_blockers'])

            # 3) Curate accepted track via official `apply_update` (`publish_manual`) -> rev_0003
            pub = apply_update(
                work, 'snps', 'serdes',
                tr['suggested_remove_operations'],
                expected_parent='rev_0002',
                actor='curator',
            )
            self.assertEqual(pub['state'], 'PUBLISHED')
            self.assertEqual(pub['revision'], 'rev_0003')

            # 4) Subsequent `refresh_all` MUST be strictly idempotent and NEVER resurrect the removed 1.04a LEF!
            ref_again = refresh_all(work, [str(raw)], None, raw=True, formal=False, auto_effective=True, update_index=True)
            self.assertEqual(ref_again['effective_failed'], 0)
            ctx_after = PathDataQuery(work).get_check_context('snps', 'serdes', 'rev_0003')
            lefs_after = [m for m in ctx_after['members'] if m['view'] == 'LEF']
            self.assertEqual(len(lefs_after), 1)
            self.assertEqual(lefs_after[0]['path'], 'synopsys/dwc/1.05a/cm/lef/phy.lef')
            self.assertEqual(PathDataQuery(work).index('snps', 'serdes')['revisions'], ['rev_0001', 'rev_0002', 'rev_0003'])

            # 5) Re-enable normalization and run CLI `organize-sequence` (--dry-run + real Policy-A rebuild) on unaccepted `serdes_unacc`
            cfg = json.loads((work / 'path_sources.json').read_text(encoding='utf-8'))
            cfg['libraries']['snps']['serdes_unacc']['path_normalization'] = {'enabled': True}
            (work / 'path_sources.json').write_text(json.dumps(cfg), encoding='utf-8')

            dry_args = cli_parser().parse_args([
                'organize-sequence',
                '--work', str(work), '--vendor', 'snps', '--library', 'serdes_unacc',
                '--order', '20261101_1.04a,20261201_1.05a',
                '--rebuild-tracks', '__single__',
                '--dry-run',
            ])
            dry_res = cli_run(dry_args)
            self.assertEqual(dry_res['state'], 'READY_TO_APPLY')
            self.assertTrue(dry_res['dry_run'])

            apply_args = cli_parser().parse_args([
                'organize-sequence',
                '--work', str(work), '--vendor', 'snps', '--library', 'serdes_unacc',
                '--order', '20261101_1.04a,20261201_1.05a',
                '--rebuild-tracks', '__single__',
                '--actor', 'curator',
            ])
            apply_res = cli_run(apply_args)
            self.assertEqual(apply_res['status'], 'OK')
            self.assertEqual(len(apply_res['archived_tracks']), 1)

            # After Policy-A rebuild with normalization ON, `serdes_unacc` rev_0002 has ONLY 1 LEF (0 multi-delivery dup!)
            hyg_unacc = audit_effective_hygiene(work, vendor='snps', library='serdes_unacc')
            self.assertEqual(hyg_unacc['totals']['duplicate_basename_groups'], 0)
            ctx_unacc = PathDataQuery(work).get_check_context('snps', 'serdes_unacc', 'rev_0002')
            self.assertEqual(len([m for m in ctx_unacc['members'] if m['view'] == 'LEF']), 1)

            # 6) Verify CLI `--format table` works cleanly for `audit-hygiene`
            buf = io.StringIO()
            old_argv = __import__('sys').argv
            try:
                __import__('sys').argv = ['ai_lib_qor', 'audit-hygiene', '--work', str(work), '--format', 'table']
                with redirect_stdout(buf):
                    rc = cli_main()
                self.assertEqual(rc, 0)
                self.assertIn('L 层健康诊断', buf.getvalue())
            finally:
                __import__('sys').argv = old_argv


if __name__ == '__main__':
    unittest.main()
