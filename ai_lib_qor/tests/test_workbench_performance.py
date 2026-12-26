"""Regression & correctness tests for workbench algorithmic optimizations and stat-verified caching."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from ai_lib_qor.application.minimal_effective import _history, fast_library_track_revisions
from ai_lib_qor.application.path_acceptance import accept_revision, acceptance_status
from ai_lib_qor.application.path_query import PathDataQuery, workspace_activity_and_readiness
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.application.path_storage import StorageStatsCache, _measure_folder, storage_stats
from ai_lib_qor.versions.store import read_json, read_json_readonly, write_atomic
from ai_lib_qor.workbench.path_app import create_path_app
from ai_lib_qor.workbench.read_cache import compute_work_signature


def _write_text(path: Path, text: str = 'dummy\n') -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


class WorkbenchPerformanceTests(unittest.TestCase):
    def test_web_storage_stats_share_library_cache_and_refresh_changed_library(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            a, b = (work / 'libraries' / 'V1' / name for name in ('A', 'B'))
            run_log = a / 'log' / 'runs.jsonl'
            nested = b / 'log' / 'nested'
            _write_text(run_log, '{}\n')
            _write_text(nested / 'report.xlsx', 'stub')
            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()

            with patch('ai_lib_qor.application.path_storage._measure_folder', wraps=_measure_folder) as measure:
                self.assertEqual(client.get('/').status_code, 200)
                self.assertEqual(measure.call_count, 2)
                measure.reset_mock()
                first = client.get('/api/v1/storage').json
                self.assertEqual(client.get('/api/v1/overview').json['storage'], first)
                self.assertEqual(client.get('/api/v1/storage?vendor=V1&library=B').json['library_count'], 1)
                response = client.get('/path/overview/export.xlsx')
                self.assertEqual(response.status_code, 200)
                response.close()
                self.assertEqual(measure.call_count, 0)

                # Appending does not change the parent directory mtime.
                with run_log.open('a', encoding='utf-8') as stream:
                    stream.write('{}\n')
                second = client.get('/api/v1/overview').json['storage']
                self.assertEqual(second['total_bytes'], first['total_bytes'] + 3)
                self.assertEqual([call.args[0] for call in measure.call_args_list], [a])
                measure.reset_mock()

                (nested / 'report.xlsx').unlink()
                third = client.get('/api/v1/storage').json
                self.assertEqual(third['total_bytes'], second['total_bytes'] - 4)
                self.assertEqual([call.args[0] for call in measure.call_args_list], [b])
            self.assertEqual(storage_stats(work), third)

    def test_storage_cache_rechecks_external_in_place_size_at_expiry(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            artifact = work / 'libraries' / 'V1' / 'A' / 'other.bin'
            _write_text(artifact, '1')
            cache = StorageStatsCache(max_age=60)
            with patch('ai_lib_qor.application.path_storage.monotonic', return_value=10):
                self.assertEqual(storage_stats(work, cache=cache)['total_bytes'], 1)
            _write_text(artifact, '123')
            self.assertEqual(storage_stats(work)['total_bytes'], 3)
            with patch('ai_lib_qor.application.path_storage.monotonic', return_value=69):
                self.assertEqual(storage_stats(work, cache=cache)['total_bytes'], 1)
            with patch('ai_lib_qor.application.path_storage.monotonic', return_value=70):
                self.assertEqual(storage_stats(work, cache=cache)['total_bytes'], 3)

    def test_read_json_cache_mutation_safety_and_invalidation(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'sample.json'
            write_atomic(p, {'k': 1, 'items': ['a']})
            a = read_json(p, None)
            a['items'].append('mutated')
            # Mutating read_json() result must NOT poison the cache
            b = read_json_readonly(p)
            self.assertEqual(b['items'], ['a'])
            # Atomic overwrite changes inode/mtime and must invalidate immediately
            write_atomic(p, {'k': 2, 'items': ['b']})
            c = read_json_readonly(p)
            self.assertEqual(c['k'], 2)
            self.assertEqual(c['items'], ['b'])

    def test_fast_library_track_revisions_and_cache_invalidation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = root / 'raw'
            work = root / 'work'
            work.mkdir()

            # Create a multi-track library with 2 business IPs and 2 deliveries for IP_A, 1 for IP_B
            _write_text(raw / 'V1' / 'MULTI' / '20261001_IP_A_v1' / 'LIB' / 'a_ss.lib', 'library(a){}\n')
            _write_text(raw / 'V1' / 'MULTI' / '20261005_IP_A_v2' / 'LIB' / 'a_ss.lib', 'library(a){/*v2*/}\n')
            _write_text(raw / 'V1' / 'MULTI' / '20261002_IP_B_v1' / 'LIB' / 'b_ss.lib', 'library(b){}\n')

            write_atomic(work / 'path_sources.json', {
                'raw_root': str(raw),
                'update_formal': False,
                'libraries': {
                    'V1': {
                        'MULTI': {
                            'ip_type': 'ANALOG',
                            'ip_list': ['IP_A', 'IP_B'],
                        },
                    },
                },
            })
            refresh_all(work)
            accept_revision(work, 'V1', 'MULTI', 'rev_0002', actor='tester', reason='ok', business_ip='IP_A')

            folder = work / 'libraries' / 'V1' / 'MULTI'
            revs_by_ip, accepted_by_ip = fast_library_track_revisions(folder, 'MULTI')
            for ip in ('IP_A', 'IP_B'):
                hist = _history(folder, 'MULTI', business_ip=ip)
                acc = acceptance_status(work, 'V1', 'MULTI', limit=1, business_ip=ip)
                self.assertEqual(revs_by_ip[ip], [row['revision'] for _, _, row in hist])
                self.assertEqual(accepted_by_ip.get(ip), acc.get('accepted_revision'))

            # Fast list_tracks(include_checks=False) matches exact track metadata
            tracks_fast = PathDataQuery(work).list_tracks(vendor='V1', library='MULTI', include_checks=False)
            by_ip = {t['business_ip']: t for t in tracks_fast['tracks']}
            self.assertEqual(by_ip['IP_A']['latest_revision'], 'rev_0002')
            self.assertEqual(by_ip['IP_A']['accepted_revision'], 'rev_0002')
            self.assertIsNone(by_ip['IP_A']['latest_check'])
            self.assertEqual(by_ip['IP_B']['latest_revision'], 'rev_0001')
            self.assertIsNone(by_ip['IP_B']['accepted_revision'])

            # WorkbenchReadCache: warm GET / hits cache, out-of-band acceptance invalidates immediately
            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()

            r1 = client.get('/')
            self.assertEqual(r1.status_code, 200)
            sig_before = compute_work_signature(work)

            with patch('ai_lib_qor.application.path_refresh.refresh_status', side_effect=AssertionError('Warm GET / should hit read_cache')):
                r2 = client.get('/')
                self.assertEqual(r2.status_code, 200)

            # Out-of-band CLI mutation (not via Web POST!)
            accept_revision(work, 'V1', 'MULTI', 'rev_0001', actor='cli', reason='cli accept', business_ip='IP_B')
            sig_after = compute_work_signature(work)
            self.assertNotEqual(sig_before, sig_after)

            r3 = client.get('/')
            self.assertEqual(r3.status_code, 200)
            html3 = r3.get_data(as_text=True)
            self.assertIn('已签核 2/2', html3)

    def test_workspace_activity_skips_parsing_out_of_window_deliveries(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = root / 'raw'
            work = root / 'work'
            work.mkdir()

            _write_text(raw / 'V1' / 'LIB1' / '20260101_v1' / 'LIB' / 'old.lib', 'library(old){}\n')
            _write_text(raw / 'V1' / 'LIB1' / '20261120_v2' / 'LIB' / 'new.lib', 'library(new){}\n')
            write_atomic(work / 'path_sources.json', {
                'raw_root': str(raw),
                'update_formal': False,
            })
            refresh_all(work)

            # Backdate old delivery file's mtime by 30 days
            deliv_dir = work / 'libraries' / 'V1' / 'LIB1' / 'delivery'
            old_deliv = next(p for p in deliv_dir.glob('delivery_*.json') if '20260101_v1' in p.name)
            old_ts = (datetime.now(timezone.utc) - timedelta(days=30)).timestamp()
            os.utime(old_deliv, (old_ts, old_ts))

            parsed_paths: list[str] = []
            orig_ro = read_json_readonly

            def _spy_ro(path, schema=None):
                parsed_paths.append(Path(path).name)
                return orig_ro(path, schema)

            with patch('ai_lib_qor.versions.store.read_json_readonly', side_effect=_spy_ro):
                act = workspace_activity_and_readiness(work, days=7)

            self.assertNotIn(old_deliv.name, parsed_paths)
            versions_in_act = [r['version'] for r in act['raw_changes']]
            self.assertIn('20261120_v2', versions_in_act)
            self.assertNotIn('20260101_v1', versions_in_act)

    def test_overview_caps_oversized_activity_table_and_warm_is_fast(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = root / 'raw'
            work = root / 'work'
            work.mkdir()

            # Build 4 libraries × 3 tracks × 2 deliveries to verify cold vs warm switching
            libs_cfg = {}
            for li in range(4):
                lib_name = f'LIB_{li}'
                libs_cfg[lib_name] = {'ip_type': 'ANALOG', 'ip_list': ['IP_0', 'IP_1', 'IP_2']}
                for ip_idx in range(3):
                    ip = f'IP_{ip_idx}'
                    _write_text(raw / 'V1' / lib_name / f'20261101_{ip}_v1' / 'LIB' / f'{ip}.lib', f'library({ip}){{}}\n')
                    _write_text(raw / 'V1' / lib_name / f'20261110_{ip}_v2' / 'LIB' / f'{ip}.lib', f'library({ip}){{/*v2*/}}\n')

            write_atomic(work / 'path_sources.json', {
                'raw_root': str(raw),
                'update_formal': False,
                'libraries': {'V1': libs_cfg},
            })
            refresh_all(work)

            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()

            t0 = time.perf_counter()
            r_cold = client.get('/')
            cold_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(r_cold.status_code, 200)

            t1 = time.perf_counter()
            r_warm = client.get('/')
            warm_ms = (time.perf_counter() - t1) * 1000.0
            self.assertEqual(r_warm.status_code, 200)
            self.assertLess(warm_ms, cold_ms + 50.0)
            self.assertLess(warm_ms, 500.0)

            # Verify library page track switching works cleanly with cached organizer_state
            r_lib_a = client.get('/path/library?vendor=V1&library=LIB_0&ip=IP_0')
            r_lib_b = client.get('/path/library?vendor=V1&library=LIB_0&ip=IP_1')
            self.assertEqual(r_lib_a.status_code, 200)
            self.assertEqual(r_lib_b.status_code, 200)
            self.assertIn('organizer-initial-data', r_lib_a.get_data(as_text=True))

            # Verify overview caps inline raw_changes rows at 200 when activity has >200 entries
            real_act = workspace_activity_and_readiness(work, days=7)
            tmpl_row = real_act['raw_changes'][0]
            fake_rows = [{**tmpl_row, 'version': f'20261101_IP_0_v{i}'} for i in range(250)]
            fake_act = {**real_act, 'raw_changes': fake_rows}
            app.extensions['read_cache'].invalidate()
            with patch('ai_lib_qor.application.path_query.workspace_activity_and_readiness', return_value=fake_act):
                r_cap = client.get('/?days=7')
                self.assertEqual(r_cap.status_code, 200)
                cap_html = r_cap.get_data(as_text=True)
                self.assertIn('首屏展示最新 200 条', cap_html)
                self.assertIn('20261101_IP_0_v0', cap_html)
                self.assertNotIn('20261101_IP_0_v249', cap_html)

    def test_large_library_and_check_html_stay_bounded_with_live_pagination_and_gzip(self):
        """Regression guard for 50MB HTML bloat on multi-thousand-file IP libraries (e.g. LPDDR6_PHY / gpio)."""
        import gzip as _gzip
        import json as _json
        import re as _re
        from ai_lib_qor.application.minimal_file_index import refresh_index
        from ai_lib_qor.application.path_refresh import refresh_l2

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            work = root / 'work'
            folder = work / 'libraries' / 'V1' / 'LPDDR6_PHY'
            (folder / 'delivery').mkdir(parents=True, exist_ok=True)
            (folder / 'effective').mkdir(parents=True, exist_ok=True)
            (folder / 'log').mkdir(parents=True, exist_ok=True)
            (folder / 'facts').mkdir(parents=True, exist_ok=True)
            write_atomic(work / 'path_sources.json', {'raw_root': str(root / 'raw'), 'update_formal': False})

            # Synthesize a real 3,000-file delivery + real L2/L3 (1000 LIBERTY, 1000 DB, 500 LEF, 500 GDS)
            deliv_views = {}
            all_file_keys = []
            check_files = []
            for view_name, count, ext in (('LIBERTY', 1000, 'lib'), ('DB', 1000, 'db'), ('LEF', 500, 'lef'), ('GDS', 500, 'gds')):
                deliv_views[view_name] = []
                for i in range(count):
                    rel = f'{view_name}/lpddr6_phy_corner_{i:04d}.{ext}'
                    phys = f'/nfs/vendor/foundry/n3/lpddr6_phy/20261127_r1/{rel}'
                    deliv_views[view_name].append(rel)
                    all_file_keys.append(f'{view_name}:{rel}')
                    check_files.append({
                        'view': view_name,
                        'path': rel,
                        'version': '20261127_r1',
                        'absolute_path': phys,
                        'status': 'PARSED' if view_name == 'LEF' and i < 5 else 'NOT_CHECKED',
                        'facts': None,
                        'note': 'ok',
                    })

            write_atomic(folder / 'delivery' / 'delivery_LPDDR6_PHY_20261127_r1.json', {
                'vendor': 'V1',
                'library': 'LPDDR6_PHY',
                'version': '20261127_r1',
                'version_date': '2026-11-27',
                'directory_mtime': '2026-11-27T07:00:00Z',
                'root': '/nfs/vendor/foundry/n3/lpddr6_phy/20261127_r1',
                'views': deliv_views,
            })
            refresh_l2(work, vendor='V1', library='LPDDR6_PHY')
            refresh_index(work, 'V1', 'LPDDR6_PHY')

            # Synthesize a heavy CheckResult with 600 rule entries (one with 2000 scope_file_keys!) and 600 changes
            pool_rel = 'facts/fact_ca_dummy.json.gz'
            (folder / pool_rel).write_bytes(_gzip.compress(_json.dumps({
                'view': 'LEF', 'parser': {'name': 'lef', 'version': '1'}, 'parse_status': 'COMPLETE',
                'covered_sections': ['MACRO'], 'units': {}, 'objects': {'macros': []},
            }).encode('utf-8')))

            heavy_checks = [{
                'check_id': 'MANIFEST_CHECK',
                'result': 'FAIL',
                'coverage': 'MANIFEST',
                'detail': 'Huge scope check across 2000 files',
                'scope_file_keys': all_file_keys[:2000],
                'facts_refs': [],
            }]
            for i in range(600):
                heavy_checks.append({
                    'check_id': 'LEF_LIBERTY_PIN_MATCH',
                    'result': 'FAIL' if i < 5 else 'PASS',
                    'coverage': 'FULL',
                    'detail': f'Pin check entry #{i:04d}',
                    'scope_file_keys': [all_file_keys[i % len(all_file_keys)]],
                    'facts_refs': ['ref_0'],
                })
            heavy_changes = [
                {
                    'view': 'LEF',
                    'path': f'LEF/lpddr6_phy_corner_{i % 500:04d}.lef',
                    'baseline_version': '20261120_r0',
                    'version': '20261127_r1',
                    'object_type': 'PIN',
                    'object_name': f'DQ_{i:04d}',
                    'attribute': 'DIRECTION',
                    'old_value': 'INPUT',
                    'new_value': 'INOUT',
                    'unit': None,
                    'facts_refs': ['ref_0', 'ref_0'],
                }
                for i in range(600)
            ]
            chk_name = 'check_rev_0001_20261127_1.json'
            check_doc = {
                'schema_version': 'check_result.path.v1',
                'run_id': 'run_00000000000000000000000000000009',
                'vendor': 'V1',
                'library': 'LPDDR6_PHY',
                'revision': 'rev_0001',
                'baseline': None,
                'run_at': '2026-11-27T08:00:00Z',
                'state': 'PARTIAL',
                'files': check_files,
                'checks': heavy_checks,
                'comparisons': [],
                'partial_comparisons': [],
                'changes': heavy_changes,
                'facts_evidence': {
                    'ref_0': {
                        'storage': 'CONTENT_ADDRESSED_POOL',
                        'schema_version': 'file_facts.path.v1',
                        'pool_file': pool_rel,
                        'source_sha256': '0' * 64,
                        'view': 'LEF',
                        'source': {'relative_path': 'LEF/lpddr6_phy_corner_0000.lef', 'version': '20261127_r1'},
                        'selection': {},
                        'parsed_at': '2026-11-27T08:00:00Z',
                        'parser': {'name': 'lef', 'version': '1'},
                        'parse_status': 'COMPLETE',
                        'covered_sections': ['MACRO'],
                        'units': {},
                    }
                },
                'summary': {
                    'failed_checks': 6,
                    'inconclusive_checks': 0,
                    'failed_files': 0,
                    'files_with_new_source': 0,
                    'files_with_confirmed_content_change': 5,
                },
                'note': 'synthetic heavy check',
            }
            write_atomic(folder / 'log' / chk_name, check_doc)

            app = create_path_app(work)
            self.addCleanup(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()

            # 1) /path/library HTML must stay strictly bounded (< 350 KB uncompressed, < 50 KB gzipped)
            #    and build_check_view must NOT call read_pool (uses lightweight stat-cached verification)!
            with patch('ai_lib_qor.application.facts_pool.read_pool', side_effect=AssertionError('build_check_view 不应全量反序列化 Facts 池')):
                r_lib = client.get('/path/library?vendor=V1&library=LPDDR6_PHY')
                r_lib_gz = client.get('/path/library?vendor=V1&library=LPDDR6_PHY', headers={'Accept-Encoding': 'gzip'})
                r_cv = client.get(f'/path/check/view?vendor=V1&library=LPDDR6_PHY&name={chk_name}')

            self.assertEqual(r_lib.status_code, 200)
            lib_bytes = r_lib.get_data()
            lib_html = lib_bytes.decode('utf-8')
            self.assertLess(len(lib_bytes), 350_000, f'Library HTML too large: {len(lib_bytes)} bytes')
            self.assertIn('data-server-paged="1"', lib_html)
            self.assertIn('id="members-pager"', lib_html)
            self.assertIn('共 3000 项', lib_html)
            # Script modal must NOT inline 1000 .db / 500 .lef / 1000 .lib paths
            self.assertNotIn('lpddr6_phy_corner_0999.db', lib_html)
            # Only 100 rows rendered inside #members-table tbody
            mem_tbody = lib_html.split('id="members-table"', 1)[1].split('<tbody>', 1)[1].split('</tbody>', 1)[0]
            self.assertEqual(len(_re.findall(r'<tr\b', mem_tbody)), 100)

            # Gzip response shrinks wire payload dramatically (< 40 KB)
            self.assertEqual(r_lib_gz.status_code, 200)
            self.assertEqual(r_lib_gz.headers.get('Content-Encoding'), 'gzip')
            self.assertLess(len(r_lib_gz.get_data()), 40_000)
            self.assertEqual(_gzip.decompress(r_lib_gz.get_data()), lib_bytes)

            # 2) Live paginated JSON API for members & lazy script files
            r_m2 = client.get('/api/v1/library/members?vendor=V1&library=LPDDR6_PHY&view=DB&q=099&page=1&page_size=50')
            self.assertEqual(r_m2.status_code, 200)
            m2 = r_m2.get_json()
            self.assertEqual(m2['total'], 3000)
            self.assertEqual(m2['matched'], 11)  # 0099 + 0990..0999
            self.assertTrue(any('0999.db' in row['relative_path'] for row in m2['rows']))

            r_sf = client.get('/api/v1/scripts/files?vendor=V1&library=LPDDR6_PHY&revision=rev_0001')
            self.assertEqual(r_sf.status_code, 200)
            sf = r_sf.get_json()
            self.assertEqual(len(sf['db_files']), 1000)
            self.assertEqual(len(sf['lef_files']), 500)
            self.assertEqual(len(sf['lib_files']), 1000)

            # 3) /path/check/view HTML must also stay strictly bounded (< 300 KB) + live files/changes APIs
            self.assertEqual(r_cv.status_code, 200)
            cv_bytes = r_cv.get_data()
            cv_html = cv_bytes.decode('utf-8')
            self.assertLess(len(cv_bytes), 300_000, f'CheckView HTML too large: {len(cv_bytes)} bytes')
            self.assertIn('id="cv-files-pager"', cv_html)
            self.assertIn('id="cv-ch-pager"', cv_html)
            self.assertIn('已内联前 50 / 共 600 条结论', cv_html)

            r_cf = client.get(f'/api/v1/check/files?vendor=V1&library=LPDDR6_PHY&name={chk_name}&view=GDS&q=0499')
            self.assertEqual(r_cf.status_code, 200)
            self.assertEqual(r_cf.get_json()['matched'], 1)

            r_cc = client.get(f'/api/v1/check/changes?vendor=V1&library=LPDDR6_PHY&name={chk_name}&q=DQ_0599')
            self.assertEqual(r_cc.status_code, 200)
            self.assertEqual(r_cc.get_json()['matched'], 1)

            # 4) Static JS/CSS assets are served gzip-compressed when client accepts gzip
            r_js = client.get('/static/path_workbench.js', headers={'Accept-Encoding': 'gzip'})
            r_lib_js = client.get('/static/workbench_library.js', headers={'Accept-Encoding': 'gzip'})
            r_css = client.get('/static/path_workbench.css', headers={'Accept-Encoding': 'gzip'})
            self.assertEqual(r_js.status_code, 200)
            self.assertEqual(r_js.headers.get('Content-Encoding'), 'gzip')
            self.assertLess(len(r_js.get_data()), 25_000)
            self.assertIn('runAsyncJobForm', _gzip.decompress(r_js.get_data()).decode('utf-8'))
            self.assertEqual(r_lib_js.status_code, 200)
            self.assertEqual(r_lib_js.headers.get('Content-Encoding'), 'gzip')
            self.assertLess(len(r_lib_js.get_data()), 25_000)
            self.assertIn('applyMemberFilters', _gzip.decompress(r_lib_js.get_data()).decode('utf-8'))
            for mod in (
                'workbench_nav.js',
                'workbench_config.js',
                'workbench_checks.js',
                'workbench_catalog.js',
                'workbench_pvtrc_macro.js',
            ):
                rm = client.get(f'/static/{mod}')
                self.assertEqual(rm.status_code, 200, mod)
                rm.close()
            self.assertEqual(r_css.status_code, 200)
            self.assertEqual(r_css.headers.get('Content-Encoding'), 'gzip')
            self.assertLess(len(r_css.get_data()), 35_000)

            # 5) Shared lib_members_snap cache & build_check_view cache hit cleanly,
            #    and in-place truncation of a Facts pool blob invalidates build_check_view immediately!
            with patch(
                'ai_lib_qor.workbench.routes_api.build_library_members_snapshot',
                side_effect=AssertionError('Page 2 API 应命中与 library_page 共享的快照缓存'),
            ):
                r_m_hit = client.get('/api/v1/library/members?vendor=V1&library=LPDDR6_PHY&page=2')
                self.assertEqual(r_m_hit.status_code, 200)
                self.assertEqual(len(r_m_hit.get_json()['rows']), 100)

            with patch(
                'ai_lib_qor.reporting.qor_views.load_check_bundle',
                side_effect=AssertionError('Warm check/files API 应命中 build_check_view 缓存'),
            ):
                r_cf_hit = client.get(f'/api/v1/check/files?vendor=V1&library=LPDDR6_PHY&name={chk_name}&page=2')
                self.assertEqual(r_cf_hit.status_code, 200)
                self.assertEqual(len(r_cf_hit.get_json()['rows']), 100)

            # In-place truncation of pool file must invalidate build_check_view cache immediately
            (folder / pool_rel).write_bytes(b'corrupt_gz_12')
            r_cv_bad = client.get(f'/api/v1/check?vendor=V1&library=LPDDR6_PHY&name={chk_name}')
            self.assertEqual(r_cv_bad.status_code, 200)
            self.assertIn('ref_0', r_cv_bad.get_json()['unavailable_facts'])

    def test_fast_validate_strict_rejection_and_wal_signature_stability(self):
        from ai_lib_qor.versions.fast_validate import (
            fast_validate_check_result_path,
            fast_validate_delivery_minimal,
            fast_validate_file_index_path,
        )
        from ai_lib_qor.versions.store import validate

        # 1) Fast validators MUST reject malformed inputs and fall back to Draft202012Validator ValueError
        bad_fi = {'vendor': 'V1', 'library': 'L1', 'deliveries': [], 'nl_snapshots': [], 'revisions': ['rev_0001', 'rev_0001'], 'views': {}}
        self.assertFalse(fast_validate_file_index_path(bad_fi))
        with self.assertRaises(ValueError):
            validate(bad_fi, 'file_index_path')

        bad_dm = {
            'vendor': 'V1', 'library': 'L1', 'version': 'v1', 'version_date': '2026-11-27',
            'directory_mtime': '2026-11-27T00:00:00Z', 'directory_created_at': '2026-11-27T00:00:00Z',
            'root': '/r', 'views': {},
        }
        self.assertFalse(fast_validate_delivery_minimal(bad_dm))
        with self.assertRaises(ValueError):
            validate(bad_dm, 'delivery_minimal')

        bad_cr = {
            'schema_version': 'check_result.path.v1', 'run_id': 'r1', 'vendor': 'V1', 'library': 'L1',
            'revision': 'rev_0001', 'baseline': None, 'run_at': '2026-11-27T00:00:00Z', 'state': 'SUCCEEDED',
            'files': [], 'checks': [], 'comparisons': [], 'changes': [],
            # bool is subclass of int in Python — must be rejected strictly!
            'summary': {
                'failed_checks': True, 'inconclusive_checks': 0, 'failed_files': 0,
                'files_with_new_source': 0, 'files_with_confirmed_content_change': 0,
            },
            'note': 'bad bool',
        }
        self.assertFalse(fast_validate_check_result_path(bad_cr))
        with self.assertRaises(ValueError):
            validate(bad_cr, 'check_result_path')

        # 2) Writing derived SQLite WAL files in work root must NOT invalidate compute_work_signature
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            write_atomic(work / 'path_sources.json', {'raw_root': str(work / 'raw'), 'update_formal': False})
            sig_before = compute_work_signature(work)
            (work / 'catalog.sqlite3-wal').write_bytes(b'wal-churn')
            sig_after = compute_work_signature(work)
            self.assertEqual(sig_before, sig_after)


if __name__ == '__main__':
    unittest.main()
