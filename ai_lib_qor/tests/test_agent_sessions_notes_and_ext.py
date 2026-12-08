"""Unit tests for shared JSONL sessions with retention, permanent review notes,
exact check_name context, and L2 workspace_skill / script_template proposals + recheck trigger.
"""
from __future__ import annotations

from contextlib import ExitStack
import json
import tempfile
import unittest
from pathlib import Path

from ai_lib_qor.agent import (
    ProposalConflictError,
    append_session_turn,
    apply_proposal,
    list_playbooks,
    list_review_notes,
    list_sessions,
    load_session,
    preview_proposal,
    run_l1_tool,
    save_review_note,
)
from ai_lib_qor.application.minimal_checks import run_revision
from ai_lib_qor.application.path_config import update_workspace_config
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.application.path_storage import storage_stats
from ai_lib_qor.reporting.eda_scripts import list_script_templates
from ai_lib_qor.workbench.path_app import create_path_app


def _write_lef(path: Path, macro: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'VERSION 5.8 ;\nMACRO {macro}\n  CLASS BLOCK ;\n  SIZE 10.0 BY 20.0 ;\n'
        '  PIN A\n    DIRECTION INPUT ;\n    USE SIGNAL ;\n  END A\n'
        f'END {macro}\nEND LIBRARY\n',
        encoding='utf-8',
    )


def _write_lib(path: Path, cell: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'library ({cell}_ss) {{\n  cell ({cell}) {{\n    pin (A) {{ direction : input; }}\n  }}\n}}\n',
        encoding='utf-8',
    )


class AgentSessionsNotesAndExtTests(unittest.TestCase):
    def _seed_work(self, root: Path) -> tuple[Path, str]:
        work = root / 'work'
        raw = root / 'raw'
        nl = root / 'nl'
        work.mkdir(parents=True, exist_ok=True)
        nl.mkdir(parents=True, exist_ok=True)
        v1 = raw / 'SYNOPSYS' / 'SERDES' / '1.0'
        _write_lef(v1 / 'lef' / 'm8.lef', 'TOP_A')
        _write_lef(v1 / 'lef' / 'm10.lef', 'TOP_A')
        _write_lib(v1 / 'lib' / 'top_ss.lib', 'TOP_A')
        refresh_all(work, raw, nl, formal=False)
        res = run_revision(work, 'SYNOPSYS', 'SERDES', 'rev_0001', render=False)
        return work, Path(res['check']).name

    def test_shared_sessions_retention_and_permanent_review_notes(self):
        with tempfile.TemporaryDirectory() as td:
            work, check_name = self._seed_work(Path(td))

            # Configure retention limit = 2 via path_sources.json workbench section
            update_workspace_config(work, {'workbench': {'agent_session_retention': 2}})

            # Save a permanent review note first
            note = save_review_note(
                work, 'SYNOPSYS', 'SERDES',
                revision='rev_0001',
                check_name=check_name,
                verdict_tag='CONDITIONAL',
                title='rev_0001 需确认 8M/10M LEF 配对',
                content_md='待确认 m8.lef 为当前项目金属层栈后放行。',
                evidence_refs=[f'libraries/SYNOPSYS/SERDES/log/{check_name}'],
                saved_by='alice',
            )
            self.assertEqual(note['verdict_tag'], 'CONDITIONAL')

            # Create 4 distinct sessions -> retention=2 prunes oldest 2 automatically
            created_ids = []
            for idx in range(4):
                saved = append_session_turn(
                    work,
                    vendor='SYNOPSYS',
                    library='SERDES',
                    revision='rev_0001',
                    check_name=check_name,
                    user_message=f'问题 #{idx}',
                    assistant_message=f'回答 #{idx}',
                )
                created_ids.append(saved['session_id'])

            listed = list_sessions(work, 'SYNOPSYS', 'SERDES')
            self.assertEqual(listed['retention_limit'], 2)
            self.assertEqual(listed['total_count'], 2)
            kept_ids = {s['session_id'] for s in listed['sessions']}
            self.assertEqual(kept_ids, set(created_ids[-2:]))
            # Loaded session preserves turns and history
            loaded = load_session(work, created_ids[-1], 'SYNOPSYS', 'SERDES')
            assert loaded is not None
            self.assertEqual(len(loaded['turns']), 2)

            # Permanent review note MUST survive session pruning & be classified under authoritative audit
            notes = list_review_notes(work, 'SYNOPSYS', 'SERDES', revision='rev_0001', check_name=check_name)
            self.assertEqual(len(notes), 1)
            self.assertEqual(notes[0]['note_id'], note['note_id'])
            st = storage_stats(work, vendor='SYNOPSYS', library='SERDES')['libraries'][0]
            self.assertGreaterEqual(st['files_by_kind']['agent_sessions'], 2)
            self.assertGreaterEqual(st['files_by_kind']['audit'], 1)

            # Exact check_name context works in L1 tools & check page renders saved review note
            rc = run_l1_tool(work, 'get_release_comparison_summary', {
                'vendor': 'SYNOPSYS', 'library': 'SERDES', 'check_name': check_name,
            })
            self.assertEqual(rc['check_name'], check_name)

            app = create_path_app(work)
            client = app.test_client()
            resp = client.get(f'/path/check/view?vendor=SYNOPSYS&library=SERDES&name={check_name}')
            self.assertEqual(resp.status_code, 200)
            html = resp.get_data(as_text=True)
            self.assertIn('id="check-review-notes"', html)
            self.assertIn('rev_0001 需确认 8M/10M LEF 配对', html)
            self.assertIn(check_name, html)

    def test_workspace_skill_and_script_template_proposals_with_recheck(self):
        with tempfile.TemporaryDirectory() as td, ExitStack() as app_cleanup:
            work, check_name = self._seed_work(Path(td))

            # 1. L2 workspace_skill proposal -> unified diff preview -> confirmed apply -> hot-discovered by list_playbooks
            skill_prop = {
                'schema_version': 'decision_proposal.v1',
                'proposal_id': 'prop_skill_001',
                'target_kind': 'workspace_skill',
                'vendor': 'SYNOPSYS',
                'library': 'SERDES',
                'expected_fingerprint': 'absent',
                'rationale': '沉淀 SerDes 8M 层栈核查经验',
                'evidence_refs': [f'libraries/SYNOPSYS/SERDES/log/{check_name}'],
                'operations': [{
                    'op': 'upsert_skill',
                    'skill_id': 'serdes-metal-check',
                    'content': (
                        '---\n'
                        'title: SerDes 层栈专项复核\n'
                        'order: 15\n'
                        'summary: 核查多金属层栈 LEF 配对\n'
                        'quick_prompt: 请按 SerDes 8M 层栈规范复核当前库。\n'
                        '---\n'
                        '# SerDes Check\n重点确认 8M LEF。\n'
                    ),
                }],
            }
            prev = preview_proposal(work, skill_prop)
            self.assertTrue(prev['can_apply'])
            self.assertIn('unified_diff', prev['diff_preview'][0])
            res_sk = apply_proposal(work, skill_prop, confirmed=True)
            self.assertEqual(res_sk['status'], 'APPLIED')
            pbs = list_playbooks(work)
            self.assertTrue(any(p['id'] == 'serdes-metal-check' and p['source'] == 'workspace' for p in pbs))

            # 2. L1 script template read + L2 script_template invalid Jinja2 rejected + valid override applied
            tpl_info = run_l1_tool(work, 'get_script_template_content', {'template_name': 'pt_check'})
            self.assertTrue(tpl_info['exists'])
            self.assertEqual(tpl_info['workspace_fingerprint'], 'absent')

            bad_tpl_prop = {
                'schema_version': 'decision_proposal.v1',
                'proposal_id': 'prop_tpl_bad',
                'target_kind': 'script_template',
                'vendor': 'SYNOPSYS',
                'library': 'SERDES',
                'expected_fingerprint': 'absent',
                'rationale': 'broken jinja test',
                'evidence_refs': ['script_templates/pt_check.csh.j2'],
                'operations': [{
                    'op': 'upsert_template',
                    'template_name': 'pt_check',
                    'content': '{% if unclosed %} echo hi\n',
                }],
            }
            with self.assertRaises(ValueError):
                preview_proposal(work, bad_tpl_prop)

            good_tpl_prop = {
                'schema_version': 'decision_proposal.v1',
                'proposal_id': 'prop_tpl_001',
                'target_kind': 'script_template',
                'vendor': 'SYNOPSYS',
                'library': 'SERDES',
                'expected_fingerprint': 'absent',
                'rationale': '在 PT 模板中增加自定义变量',
                'evidence_refs': ['script_templates/pt_check.csh.j2'],
                'operations': [{
                    'op': 'upsert_template',
                    'template_name': 'pt_check',
                    'content': '#!/bin/csh -f\n# Custom PT check for {{ vendor }}/{{ library }} ({{ revision }})\n',
                }],
            }
            prev_tpl = preview_proposal(work, good_tpl_prop)
            self.assertTrue(prev_tpl['can_apply'])
            res_tpl = apply_proposal(work, good_tpl_prop, confirmed=True)
            self.assertEqual(res_tpl['status'], 'APPLIED')
            tpls = {t['name']: t for t in list_script_templates(work)}
            self.assertEqual(tpls['pt_check']['source'], 'workspace_override')

            # CAS mismatch on second edit with stale fingerprint rejected
            stale_tpl = dict(good_tpl_prop, proposal_id='prop_tpl_002', expected_fingerprint='absent')
            with self.assertRaises(ProposalConflictError):
                apply_proposal(work, stale_tpl, confirmed=True)

            # 3. HTTP endpoints: chat persists session, review-notes API works, proposal apply can enqueue recheck job
            app = create_path_app(work)
            app_cleanup.callback(app.extensions['jobs'].shutdown, wait=True)
            client = app.test_client()
            client.get('/path/library?vendor=SYNOPSYS&library=SERDES')
            with client.session_transaction() as sess:
                csrf = sess['csrf']

            chat_r = client.post(
                '/api/v1/agent/chat',
                json={
                    'message': '请讲解本份报告',
                    'context': {'vendor': 'SYNOPSYS', 'library': 'SERDES', 'revision': 'rev_0001', 'check_name': check_name},
                },
                headers={'X-CSRF-Token': csrf},
            )
            self.assertEqual(chat_r.status_code, 200)
            self.assertIn('"session_id":', chat_r.get_data(as_text=True))

            vp_prop = {
                'schema_version': 'decision_proposal.v1',
                'proposal_id': 'prop_vp_recheck_01',
                'target_kind': 'view_pairing',
                'vendor': 'SYNOPSYS',
                'library': 'SERDES',
                'expected_fingerprint': 'absent',
                'rationale': '确认 m8.lef 配对并重查',
                'evidence_refs': [f'libraries/SYNOPSYS/SERDES/log/{check_name}'],
                'operations': [{
                    'op': 'confirm',
                    'liberty': {'match_by': 'exact', 'value': 'lib/top_ss.lib'},
                    'lef': {'match_by': 'exact', 'value': 'lef/m8.lef'},
                }],
            }
            apply_r = client.post(
                '/api/v1/agent/proposals/apply',
                json={'proposal': vp_prop, 'confirmed': True, 'run_recheck': True, 'revision': 'rev_0001'},
                headers={'X-CSRF-Token': csrf},
            )
            self.assertEqual(apply_r.status_code, 200)
            apply_data = apply_r.get_json()
            self.assertEqual(apply_data['status'], 'APPLIED')
            self.assertIn('recheck_job', apply_data)
            self.assertTrue(apply_data['recheck_job']['job_id'])


if __name__ == '__main__':
    unittest.main()
