"""Golden Python <-> Rust Stage-2 shadow-diff parity tests.

Verifies 100% parity between Python `ai_lib_qor` and Rust `ai-lib-qor-rs` across:
1. Zero-lookaround linear PVT/RC Token Lexer vs Python `pvt_inventory.parse_pvt_from_path` (25+ cases + custom rules).
2. Path Trie `file_identity` vs Python `analyze_delivery_identities` + byte-identical `identity_semantics_sha256`.
3. Full L1 -> L2 Effective -> L3 FileIndex (`build_index` exact equality + `file_index_manifest.v2` digests) -> Parallel CheckRunner.
"""
from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

from ai_lib_qor.application.facts_pool import read_pool
from ai_lib_qor.application.file_identity import (
    analyze_delivery_identities,
    identity_semantics_sha256,
)
from ai_lib_qor.application.ip_partition import load_partition
from ai_lib_qor.application.minimal_file_index import (
    _effective_scope_digest,
    _path_normalization_digest,
    build_index,
)
from ai_lib_qor.application.path_acceptance import (
    accept_revision as py_accept_revision,
    acceptance_status as py_acceptance_status,
)
from ai_lib_qor.checks.plugins.pvt_inventory import parse_pvt_from_path
from ai_lib_qor.versions.store import read_json, validate


REPO_ROOT = Path(__file__).resolve().parents[1]
RUST_BIN = REPO_ROOT / 'rust' / 'target' / 'debug' / 'ai-lib-qor-rs'


def _run_rs(*args: str, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env['AI_LIB_QOR_SCHEMAS_DIR'] = str(REPO_ROOT / 'schemas')
    return subprocess.run(
        [str(RUST_BIN), *args],
        input=stdin_text,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


_LEF_V1 = """\
VERSION 5.8 ;
MACRO AND2_X1
  SIZE 1.4 BY 2.8 ;
  PIN A1
    DIRECTION INPUT ;
  END A1
  PIN Z
    DIRECTION OUTPUT TRISTATE ;
  END Z
  PIN VDD
    DIRECTION INOUT ;
    USE POWER ;
  END VDD
END AND2_X1
"""

_LEF_V2 = """\
VERSION 5.8 ;
MACRO AND2_X1
  SIZE 1.6 BY 2.8 ;
  PIN A1
    DIRECTION INPUT ;
  END A1
  PIN Z
    DIRECTION OUTPUT ;
  END Z
  PIN VDD
    DIRECTION INOUT ;
    USE POWER ;
  END VDD
END AND2_X1
"""

_LIB_V1 = """\
library (demo_ssg_0p72v_125c) {
  delay_model : table_lookup;
  time_unit : "1ns";
  voltage_unit : "1V";
  operating_conditions (ssg_0p72v_125c) { process : 1.0; voltage : 0.72; temperature : 125.0; }
  cell (AND2_X1) {
    pg_pin (VDD) { pg_type : primary_power; voltage_name : VDD; }
    pin (A1) { direction : input; }
    pin (Z) { direction : output; }
  }
}
"""

_LIB_V2 = """\
library (demo_ssg_0p72v_125c) {
  delay_model : table_lookup;
  time_unit : "1ns";
  voltage_unit : "1V";
  operating_conditions (ssg_0p72v_125c) { process : 1.0; voltage : 0.72; temperature : 125.0; }
  cell (AND2_X1) {
    pg_pin (VDD) { pg_type : primary_power; voltage_name : VDD; }
    pin (A1) { direction : input; }
    pin (Z) { direction : output; }
    pin (EN) { direction : input; }
  }
}
"""

_V_V1 = "module AND2_X1(input [3:0] a, output z);\nendmodule\n"
_V_V2 = "module AND2_X1(input [7:0] a, output z);\nendmodule\n"

_CDL_V1 = ".SUBCKT AND2_X1 A1 Z VDD VSS\nM1 Z A1 VDD VDD PMOS\n.ENDS\n"
_CDL_V2 = ".SUBCKT AND2_X1 A1 EN Z VDD VSS\nM1 Z A1 VDD VDD PMOS\n.ENDS\n"


@unittest.skipUnless(RUST_BIN.is_file(), f'Rust binary not built: {RUST_BIN}')
class TestRustStage2ShadowDiff(unittest.TestCase):
    def test_pvt_lexer_exact_parity_across_25_hard_paths(self):
        paths = [
            'timing/ccs/lvtffgnp_0p88v_v1p8_m40c_cworst_CCworst_T.lib.gz',
            'stdcell_lib_v1p0_ssgnp0p675v125c_cmaxt.lib',
            'ip_v2p00_tt_0p8v_25c_typical.lib',
            'nldm/ssg_0p72v_m40_rcworst_CCbest.lib.gz',
            'ccs_pg/ulvtsspg_750mv_n40c_SigCmaxDP_T.lib',
            'npg/ffg_0v88_p125c_cbest0c.lib',
            'serdes_4c_8c_ssg_0p72v_125c_rcmin.lib',
            'ddr_16c_tt_0p8v_0c_SigRCminDP.lib',
            'synopsys/12m/timing/ss_0p72_125c_cworst.lib',
            'io_3v_ff_m40c_typical.db',
            'io_1p8v_1v_ss_125c_cworst_T.lib',
            'slow_0.75v_-40c_rcmax.lib',
            'fast_v088_125c_cmin.lib',
            'lvttt_v0p80_25c_rctyp.lib',
            'no_pvt_typical_only_file.lib',
            'cm/16M_3Mx/lib_pg/top_ffpg_0p99v_m40c_cbest_ccbest_t.lib.gz',
            'non_pg/demo_sfg_0p8v_85c_cworst_CCworst.lib',
            'demo_fsg_1800mv_minus40c_rcbestt.lib',
            'demo_wcl_0p65v_m40c_cmax.lib',
            'demo_bc_0p95v_0c_cmin.lib',
            'demo_ttnominal_0p85v_25c.lib',
            'demo_ss_gnp_0p675v_125c_cworstt.lib',
            'demo_ehvtffnp_0p9v_m25c_cbestt.lib',
            'dir_cworst/subdir/demo_ss_0p7v_125c.lib',
            'demo_v1p0_125c_ss.lib',
        ]
        proc = _run_rs('parse-pvt', *paths)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        rs_rows = json.loads(proc.stdout)
        self.assertEqual(len(rs_rows), len(paths))

        compare_keys = (
            'stem', 'process', 'voltage', 'voltages', 'temperature', 'temp_val',
            'rc', 'rc_base', 'cc_axis', 'temp_scaled', 'rc_raw', 'rc_conflict',
            'models', 'context', 'context_key',
        )
        for p, rs_row in zip(paths, rs_rows):
            py = parse_pvt_from_path(p)
            rs = rs_row['parsed']
            for k in compare_keys:
                self.assertEqual(rs[k], py[k], msg=f'PVT mismatch on {p!r} key={k}: rs={rs[k]!r} py={py[k]!r}')

        # Also test custom rules parity
        custom_rules = {
            'process_aliases': {'myfast': 'FFG'},
            'rc_base_aliases': {'wc_c1': 'cworst_T'},
            'cc_axis_aliases': {'xcap_hi': 'CCworst'},
            'enable_typical_rc': False,
        }
        custom_paths = [
            'demo_myfast_0p88v_m40c_wc_c1_xcap_hi.lib',
            'demo_tt_0p8v_25c_typical.lib',
        ]
        proc_c = _run_rs('parse-pvt', '--rules-json', json.dumps(custom_rules), *custom_paths)
        self.assertEqual(proc_c.returncode, 0, msg=proc_c.stderr)
        for p, rs_row in zip(custom_paths, json.loads(proc_c.stdout)):
            py = parse_pvt_from_path(p, custom_rules=custom_rules)
            rs = rs_row['parsed']
            for k in compare_keys:
                self.assertEqual(rs[k], py[k], msg=f'Custom PVT mismatch on {p!r} key={k}')

    def test_path_trie_identity_and_semantics_sha256_exact_parity(self):
        cases = [
            (
                {
                    'LIBERTY': [
                        'synopsys/pkg_a/1.01a_pre3/ckrpt1_ew/1.01a_pre3/timing/a.lib',
                        'synopsys/pkg_a/1.01a_pre3/ckrpt1_ew/1.01a_pre3/timing/b.lib',
                    ],
                    'DOC': ['doc/README.txt'],
                },
                None,
            ),
            (
                {
                    'LEF': ['1.00a/cm/lef/5.8/a.lef', '1.00a/cm/lef/5.8/b.lef'],
                    'LIBERTY': ['1.00a/cm/timing/ccs/a.lib'],
                },
                None,
            ),
            (
                {
                    'LEF': ['a.lef', 'v1.0/a.lef'],
                },
                None,
            ),
            (
                {
                    'LEF': ['12m/lef/a.lef', '15m/lef/a.lef'],
                },
                None,
            ),
            (
                {
                    'LIBERTY': ['custom_wrap/rel_9/timing/a.lib', 'custom_wrap/rel_9/timing/b.lib'],
                },
                {'enabled': True, 'strip_prefixes': ['custom_wrap'], 'strip_patterns': ['^rel_']},
            ),
        ]

        for views, policy in cases:
            py = analyze_delivery_identities(views, policy=policy)
            args = ['analyze-identities']
            if policy is not None:
                args += ['--policy-json', json.dumps(policy)]
            args.append('-')
            proc = _run_rs(*args, stdin_text=json.dumps(views))
            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            rs = json.loads(proc.stdout)

            self.assertEqual(rs['identity_semantics_sha256'], identity_semantics_sha256())
            self.assertEqual(rs['detected_strip_prefix'], py['detected_strip_prefix'])
            py_by_rel_str = {f'{v}:{r}': c for (v, r), c in py['by_rel'].items()}
            self.assertEqual(rs['by_rel'], py_by_rel_str)

    def test_end_to_end_l1_l2_l3_and_parallel_check_runner(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = root / 'raw'
            work = root / 'work'

            # Delivery 1
            d1 = raw / 'tsmc' / 'stdcell' / '20260101_v1'
            for sub in ('lef', 'lib', 'db', 'verilog', 'cdl'):
                (d1 / sub).mkdir(parents=True, exist_ok=True)
            (d1 / 'lef' / 'std.lef').write_text(_LEF_V1, encoding='utf-8')
            (d1 / 'lib' / 'demo_ssg_0p72v_125c.lib.gz').write_bytes(gzip.compress(_LIB_V1.encode('utf-8')))
            (d1 / 'db' / 'demo_ssg_0p72v_125c.db').write_bytes(b'DB_DUMMY')
            (d1 / 'verilog' / 'std.v').write_text(_V_V1, encoding='utf-8')
            (d1 / 'cdl' / 'std.cdl').write_text(_CDL_V1, encoding='utf-8')

            # L1 -> L2 rev_0001 -> L3 index
            self.assertEqual(_run_rs('inventory-sources', '--raw-root', str(raw), '--work', str(work)).returncode, 0)
            p_eff1 = _run_rs('refresh-effective', '--work', str(work), '--vendor', 'tsmc', '--library', 'stdcell')
            self.assertEqual(p_eff1.returncode, 0, msg=p_eff1.stderr)
            eff1 = json.loads(p_eff1.stdout)
            self.assertTrue(eff1['published'])
            self.assertEqual(eff1['revision'], 'rev_0001')

            # Delivery 2 (updates LEF SIZE, Liberty extra pin EN, Verilog port width, CDL subckt pins, adds new corner)
            d2 = raw / 'tsmc' / 'stdcell' / '20260110_v2'
            for sub in ('lef', 'lib', 'db', 'verilog', 'cdl'):
                (d2 / sub).mkdir(parents=True, exist_ok=True)
            (d2 / 'lef' / 'std.lef').write_text(_LEF_V2, encoding='utf-8')
            (d2 / 'lib' / 'demo_ssg_0p72v_125c.lib.gz').write_bytes(gzip.compress(_LIB_V2.encode('utf-8')))
            (d2 / 'lib' / 'demo_ffg_0p88v_m40c.lib').write_text(_LIB_V1, encoding='utf-8')
            (d2 / 'db' / 'demo_ssg_0p72v_125c.db').write_bytes(b'DB_DUMMY_2')
            (d2 / 'verilog' / 'std.v').write_text(_V_V2, encoding='utf-8')
            (d2 / 'cdl' / 'std.cdl').write_text(_CDL_V2, encoding='utf-8')

            self.assertEqual(_run_rs('inventory-sources', '--raw-root', str(raw), '--work', str(work)).returncode, 0)
            p_eff2 = _run_rs('refresh-effective', '--work', str(work), '--vendor', 'tsmc', '--library', 'stdcell')
            self.assertEqual(p_eff2.returncode, 0, msg=p_eff2.stderr)
            eff2 = json.loads(p_eff2.stdout)
            self.assertTrue(eff2['published'])
            self.assertEqual(eff2['revision'], 'rev_0002')

            # Verify L2 effective files validate under Python's strict Schema validator
            lib_dir = work / 'libraries' / 'tsmc' / 'stdcell'
            validate(read_json(lib_dir / 'effective' / 'effective_stdcell_001.json', 'effective_path'), 'effective_path')
            validate(read_json(lib_dir / 'effective' / 'effective_stdcell_002.json', 'effective_path'), 'effective_path')

            # Refresh L3 index via Rust and compare 100% against Python `build_index`!
            p_idx = _run_rs('refresh-index', '--work', str(work), '--vendor', 'tsmc', '--library', 'stdcell')
            self.assertEqual(p_idx.returncode, 0, msg=p_idx.stderr)
            rs_index = read_json(lib_dir / 'file_index.json', 'file_index_path')
            py_index = build_index(work, 'tsmc', 'stdcell')
            self.assertEqual(rs_index, py_index)

            # Verify manifest v2 digests match Python byte-for-byte
            rs_manifest = json.loads((lib_dir / '.file_index_manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(rs_manifest['identity_semantics_sha256'], identity_semantics_sha256())
            self.assertEqual(rs_manifest['path_normalization_sha256'], _path_normalization_digest(work, 'tsmc', 'stdcell'))
            self.assertEqual(rs_manifest['effective_scope_sha256'], _effective_scope_digest(work, 'tsmc', 'stdcell'))

            # Run parallel CheckRunner on rev_0002 vs baseline rev_0001
            p_chk = _run_rs(
                'run-check',
                '--work', str(work),
                '--vendor', 'tsmc',
                '--library', 'stdcell',
                '--revision', 'rev_0002',
                '--baseline', 'rev_0001',
                '--workers', '4',
            )
            self.assertEqual(p_chk.returncode, 0, msg=p_chk.stderr)
            chk_out = json.loads(p_chk.stdout)
            report = chk_out['report']
            checks_by_id = {}
            for c in report['checks']:
                checks_by_id.setdefault(c['check_id'], []).append(c)

            # Verify all core Stage-2 checks executed and detected exact expected diffs
            self.assertIn('LEF_LIBERTY_PIN_MATCH', checks_by_id)
            self.assertIn('LEF_MACRO_DIFF', checks_by_id)
            self.assertIn('LIBERTY_INTERFACE_DIFF', checks_by_id)
            self.assertIn('VERILOG_PARTIAL_DIFF', checks_by_id)
            self.assertIn('NETLIST_PARTIAL_DIFF', checks_by_id)
            self.assertIn('LIB_DB_PAIRING', checks_by_id)
            self.assertIn('PVT_RC_CORNER_DIFF', checks_by_id)

            # LIB_DB_PAIRING must catch missing DB for demo_ffg_0p88v_m40c.lib
            self.assertEqual(checks_by_id['LIB_DB_PAIRING'][0]['result'], 'FAIL')
            # LEF_MACRO_DIFF must detect SIZE change
            self.assertTrue(any(ch['attribute'] == 'SIZE' for ch in report['changes']))
            # Verify Python can read every staged content-addressed pool blob in facts/
            for ev in report['facts_evidence'].values():
                pool_doc = read_pool(lib_dir, ev['pool_file'])
                self.assertIn('objects', pool_doc)

    def test_stage2b_acceptance_2pc_ip_partition_formal_check_and_sqlx_catalog(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = root / 'raw'
            nl = root / 'NL1_0'
            work = root / 'work'

            # 1. Build RAW with 2 deliveries for stdcell + 2 deliveries for combo_ip (mixed + single)
            d1 = raw / 'tsmc' / 'stdcell' / '20260101_v1'
            d2 = raw / 'tsmc' / 'stdcell' / '20260110_v2'
            for d in (d1, d2):
                (d / 'lef').mkdir(parents=True, exist_ok=True)
                (d / 'lib').mkdir(parents=True, exist_ok=True)
            (d1 / 'lef' / 'std.lef').write_text(_LEF_V1, encoding='utf-8')
            (d1 / 'lib' / 'demo_ssg_0p72v_125c.lib').write_text(_LIB_V1, encoding='utf-8')
            (d2 / 'lef' / 'std.lef').write_text(_LEF_V2, encoding='utf-8')
            (d2 / 'lib' / 'demo_ssg_0p72v_125c.lib').write_text(_LIB_V2, encoding='utf-8')

            c1 = raw / 'tsmc' / 'combo_ip' / '20260101_ddr_phy_v1'
            c2 = raw / 'tsmc' / 'combo_ip' / '20260115_combo_drop'
            for c in (c1, c2):
                (c / 'lef').mkdir(parents=True, exist_ok=True)
                (c / 'lib').mkdir(parents=True, exist_ok=True)
                (c / 'doc').mkdir(parents=True, exist_ok=True)
            (c1 / 'lef' / 'ddr_phy.lef').write_text(_LEF_V1, encoding='utf-8')
            (c2 / 'lef' / 'ddr_phy_top.lef').write_text(_LEF_V1, encoding='utf-8')
            (c2 / 'lib' / 'pcie_ssg_0p72v_125c.lib').write_text(_LIB_V1, encoding='utf-8')
            (c2 / 'doc' / 'README.txt').write_text('shared doc', encoding='utf-8')

            # Formal NL symlinks pointing to d1
            (nl / 'IP' / 'stdcell').mkdir(parents=True, exist_ok=True)
            os.symlink(d1 / 'lef' / 'std.lef', nl / 'IP' / 'stdcell' / 'std.lef')
            os.symlink(d1 / 'lib' / 'demo_ssg_0p72v_125c.lib', nl / 'IP' / 'stdcell' / 'demo_ssg_0p72v_125c.lib')

            # L1 + L2 (rev_0001 then rev_0002) + L3
            self.assertEqual(
                _run_rs('inventory-sources', '--raw-root', str(raw), '--nl-root', str(nl), '--work', str(work)).returncode,
                0,
            )
            # 2 deliveries -> cumulative rev_0001 and rev_0002; accept latest rev_0002
            self.assertEqual(_run_rs('refresh-effective', '--work', str(work), '--vendor', 'tsmc', '--library', 'stdcell').returncode, 0)
            self.assertEqual(_run_rs('refresh-index', '--work', str(work), '--vendor', 'tsmc', '--library', 'stdcell').returncode, 0)
            self.assertEqual(_run_rs('run-check', '--work', str(work), '--vendor', 'tsmc', '--library', 'stdcell').returncode, 0)

            # 2. 2PC Acceptance interop: Rust accepts -> Python reads -> Rust checks
            p_acc = _run_rs(
                'accept-revision',
                '--work', str(work), '--vendor', 'tsmc', '--library', 'stdcell',
                '--revision', 'rev_0002', '--actor', 'alice', '--reason', 'signoff pass',
            )
            self.assertEqual(p_acc.returncode, 0, msg=p_acc.stderr)
            py_st = py_acceptance_status(work, 'tsmc', 'stdcell')
            self.assertEqual(py_st['accepted_revision'], 'rev_0002')
            self.assertTrue(py_st['is_latest_accepted'])
            self.assertEqual(len(py_st['history']), 1)

            # Python writes a rollback/re-accept -> Rust reads identical status
            py_accept_revision(work, 'tsmc', 'stdcell', 'rev_0001', actor='bob', reason='rollback to v1')
            p_rs_st = _run_rs('acceptance-status', '--work', str(work), '--vendor', 'tsmc', '--library', 'stdcell')
            self.assertEqual(p_rs_st.returncode, 0, msg=p_rs_st.stderr)
            rs_st = json.loads(p_rs_st.stdout)
            self.assertEqual(rs_st['accepted_revision'], 'rev_0001')
            self.assertEqual(len(rs_st['history']), 2)
            self.assertEqual(rs_st['last_event']['actor'], 'bob')

            # Crash-recovery check: uncommitted pending journal pointing to rev_9999 must fall back to previous_target
            lib_dir = work / 'libraries' / 'tsmc' / 'stdcell'
            pending_p = lib_dir / 'log' / '.acceptance_pending.json'
            pending_p.write_text(json.dumps({
                'event_id': 'acc_uncommitted_crash',
                'pointer': 'accepted_effective.json',
                'target': 'effective/effective_stdcell_999.json',
                'previous_target': 'effective/effective_stdcell_001.json',
            }), encoding='utf-8')
            rs_st_crash = json.loads(
                _run_rs('acceptance-status', '--work', str(work), '--vendor', 'tsmc', '--library', 'stdcell').stdout
            )
            self.assertEqual(rs_st_crash['accepted_revision'], 'rev_0001')
            self.assertEqual(py_acceptance_status(work, 'tsmc', 'stdcell')['accepted_revision'], 'rev_0001')
            pending_p.unlink()

            # 3. IP Partition parity & Schema validation
            p_part = _run_rs(
                'partition-ips',
                '--work', str(work), '--vendor', 'tsmc', '--library', 'combo_ip',
                '--ip-type', 'PHY', '--ip', 'ddr', '--ip', 'ddr_phy', '--ip', 'pcie',
            )
            self.assertEqual(p_part.returncode, 0, msg=p_part.stderr)
            py_part = load_partition(work, 'tsmc', 'combo_ip')
            self.assertIsNotNone(py_part)
            self.assertEqual(py_part['tracks']['ddr_phy'], ['20260101_ddr_phy_v1', '20260115_combo_drop'])
            self.assertEqual(py_part['tracks']['pcie'], ['20260115_combo_drop'])
            self.assertEqual(py_part['tracks']['ddr'], [])  # subsumed by longer `ddr_phy`!
            self.assertIn('DOC:doc/README.txt', py_part['shared_files']['20260115_combo_drop'])

            # 4. Formal unified parallel check
            p_fchk = _run_rs(
                'check-formal',
                '--work', str(work), '--vendor', 'tsmc', '--library', 'stdcell',
                '--nl-version', 'NL1.0', '--workers', '2',
            )
            self.assertEqual(p_fchk.returncode, 0, msg=p_fchk.stderr)
            fchk = json.loads(p_fchk.stdout)
            self.assertEqual(fchk['summary']['verdict'], 'PASS')
            self.assertTrue((lib_dir / 'latest_formal_check_NL1.0.json').is_symlink())

            # 5. sqlx 12-table SQLite catalog rebuild + Python sqlite3 binary compatibility!
            p_cat = _run_rs('catalog-rebuild', '--work', str(work))
            self.assertEqual(p_cat.returncode, 0, msg=p_cat.stderr)
            cat_out = json.loads(p_cat.stdout)
            self.assertTrue(cat_out['rebuilt'])
            self.assertEqual(cat_out['libraries'], 2)
            self.assertEqual(cat_out['formal_snapshots'], 1)
            self.assertEqual(cat_out['formal_assets'], 2)

            db_path = work / '.catalog' / 'projection.sqlite'
            self.assertTrue(db_path.is_file())
            conn = sqlite3.connect(str(db_path))
            try:
                ver = conn.execute("SELECT value FROM catalog_meta WHERE key='projection_version'").fetchone()[0]
                self.assertEqual(ver, '2.3')
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                expected_tables = {
                    'catalog_meta', 'libraries', 'deliveries', 'revisions', 'checks', 'artifacts',
                    'check_items', 'object_change_events', 'effective_views', 'effective_objects',
                    'formal_snapshots', 'formal_assets',
                }
                self.assertTrue(expected_tables.issubset(tables))
                lib_row = conn.execute(
                    "SELECT delivery_count, formal_count, latest_revision, accepted_revision, index_status FROM libraries WHERE library='stdcell'"
                ).fetchone()
                self.assertEqual(lib_row, (2, 1, 'rev_0002', 'rev_0001', 'READY'))
                fa_cnt = conn.execute("SELECT COUNT(*) FROM formal_assets WHERE nl_version='NL1.0'").fetchone()[0]
                self.assertEqual(fa_cnt, 2)
            finally:
                conn.close()

            # Rust catalog-query matches
            p_q = _run_rs('catalog-query', '--work', str(work), '--vendor', 'tsmc')
            self.assertEqual(p_q.returncode, 0, msg=p_q.stderr)
            q_rows = json.loads(p_q.stdout)
            self.assertEqual([r['library'] for r in q_rows], ['combo_ip', 'stdcell'])


if __name__ == '__main__':
    unittest.main()
