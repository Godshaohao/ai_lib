"""Unit tests for Phase 2 headless `agent/` core, L1 read-only tools, playbooks, and L2 CAS proposals."""
from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from ai_lib_qor.agent import (
    ProposalConflictError,
    agent_status,
    apply_proposal,
    build_offline_context_pack,
    list_playbooks,
    load_playbook,
    preview_proposal,
    run_l1_tool,
    save_agent_config,
)
from ai_lib_qor.agent.tools import MAX_TOOL_BYTES
from ai_lib_qor.application.minimal_checks import run_revision
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.application.view_pairing import load_view_pairing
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


class AgentCoreAndProposalsTests(unittest.TestCase):
    def _seed_work(self, root: Path) -> Path:
        work = root / 'work'
        raw = root / 'raw'
        nl = root / 'nl'
        work.mkdir(parents=True, exist_ok=True)
        nl.mkdir(parents=True, exist_ok=True)
        v1 = raw / 'SYNOPSYS' / 'SERDES' / '1.0'
        _write_lef(v1 / 'lef' / 'm8.lef', 'TOP_A')
        _write_lef(v1 / 'lef' / 'm10.lef', 'TOP_A')
        _write_lib(v1 / 'lib' / 'top_ss_0p72v_125c.lib', 'TOP_A')
        refresh_all(work, raw, nl, formal=False)
        run_revision(work, 'SYNOPSYS', 'SERDES', 'rev_0001', render=False)
        return work

    def test_playbooks_and_agent_config_secret_hygiene(self):
        pbs = list_playbooks()
        pb_ids = [p['id'] for p in pbs]
        self.assertEqual(pb_ids, [
            'release-signoff-review',
            'qor-diff-impact',
            'vendor-issue-brief',
            'pvt-corner-audit',
            'doc-qa-assistant',
        ])
        self.assertEqual(pbs[0]['title'], '版本签核把关评估')
        self.assertTrue(pbs[0]['quick_prompt'])
        self.assertIn('evidence_refs', load_playbook('release-signoff-review')['content'])

        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            # Zero-code workspace skill hot-plugging via Frontmatter under <work>/skills/
            custom_md = work / 'skills' / 'analog-ip-checklist' / 'SKILL.md'
            custom_md.parent.mkdir(parents=True)
            custom_md.write_text(
                '---\n'
                'title: 模拟 IP 专项核查\n'
                'order: 5\n'
                'summary: 复核模拟宏尺寸与端口\n'
                'quick_prompt: 请按模拟 IP 清单复核当前库。\n'
                '---\n'
                '# Custom Skill\n重点核查 Macro SIZE 与 CDL 端口。\n',
                encoding='utf-8',
            )
            ws_pbs = list_playbooks(work)
            self.assertEqual(ws_pbs[0]['id'], 'analog-ip-checklist')
            self.assertEqual(ws_pbs[0]['title'], '模拟 IP 专项核查')
            self.assertEqual(ws_pbs[0]['source'], 'workspace')
            loaded_custom = load_playbook('analog-ip-checklist', work=work)
            self.assertIn('Macro SIZE', loaded_custom['content'])
            self.assertNotIn('title: 模拟', loaded_custom['content'])
            # Clean default offline status
            st0 = agent_status(work)
            self.assertEqual(st0['mode'], 'offline')
            self.assertNotIn('api_key', st0)

            # Save config enforces 0600 permissions & never leaks api_key in status
            st1 = save_agent_config(work, {
                'provider': 'openai_compat',
                'base_url': 'http://127.0.0.1:8000/v1',
                'model': 'qwen-32b',
                'api_key': 'sk-super-secret-value',
            })
            self.assertEqual(st1['mode'], 'live')
            self.assertTrue(st1['has_api_key'])
            self.assertNotIn('sk-super-secret-value', json.dumps(st1))
            cfg_file = work / 'agent_config.json'
            mode = stat.S_IMODE(os.stat(cfg_file).st_mode)
            self.assertEqual(mode, 0o600)

    def test_l1_tools_budget_evidence_and_half_offline_proposal_loop(self):
        with tempfile.TemporaryDirectory() as td:
            work = self._seed_work(Path(td))

            # 1. All 7 L1 read-only tools work with zero RAW scan, <= 16KB, with evidence_refs
            for tname in (
                'query_library_status',
                'get_file_index_summary',
                'get_check_diff_detail',
                'get_pvt_inventory_summary',
                'get_needs_review_items',
                'get_formal_alignment_summary',
                'get_release_comparison_summary',
            ):
                res = run_l1_tool(work, tname, {'vendor': 'SYNOPSYS', 'library': 'SERDES'})
                raw_bytes = len(json.dumps(res, ensure_ascii=False).encode('utf-8'))
                self.assertLessEqual(raw_bytes, MAX_TOOL_BYTES)
                self.assertTrue(res.get('evidence_refs'), f'{tname} missing evidence_refs')

            # 2. Export half-offline context pack
            pack = build_offline_context_pack(
                work, 'SYNOPSYS', 'SERDES',
                playbook='release-signoff-review',
                question='请评估是否可签核',
            )
            self.assertIn('m8.lef', pack['prompt_markdown'])
            self.assertEqual(pack['fingerprints']['view_pairing'], 'absent')

            # 3. Forbidden target (accepted_effective) rejected by schema
            with self.assertRaises(ValueError):
                preview_proposal(work, {
                    'schema_version': 'decision_proposal.v1',
                    'proposal_id': 'prop_bad_01',
                    'target_kind': 'accepted_effective',
                    'vendor': 'SYNOPSYS',
                    'library': 'SERDES',
                    'expected_fingerprint': 'absent',
                    'rationale': 'bad',
                    'evidence_refs': ['libraries/SYNOPSYS/SERDES/file_index.json'],
                    'operations': [{'op': 'set'}],
                })

            # 4. Valid view_pairing proposal -> preview -> guard unconfirmed -> apply -> idempotent replay -> CAS 409
            proposal = {
                'schema_version': 'decision_proposal.v1',
                'proposal_id': 'prop_vp_001',
                'target_kind': 'view_pairing',
                'vendor': 'SYNOPSYS',
                'library': 'SERDES',
                'expected_fingerprint': 'absent',
                'rationale': '选择 m8.lef 作为标准金属层栈配对',
                'evidence_refs': pack['evidence_refs'],
                'operations': [{
                    'op': 'confirm',
                    'liberty': {'match_by': 'exact', 'value': 'lib/top_ss_0p72v_125c.lib'},
                    'lef': {'match_by': 'exact', 'value': 'lef/m8.lef'},
                    'reason': '8M 栈确认',
                }],
                'trigger_recheck': True,
            }
            prev = preview_proposal(work, proposal)
            self.assertTrue(prev['can_apply'])
            self.assertFalse(prev['fingerprint_conflict'])
            self.assertIsNone(load_view_pairing(work, 'SYNOPSYS', 'SERDES'))

            # Unconfirmed apply MUST fail
            with self.assertRaises(ValueError):
                apply_proposal(work, proposal, confirmed=False)

            # Confirmed apply succeeds with source=agent_confirmed
            res_apply = apply_proposal(work, proposal, actor='tester', confirmed=True)
            self.assertEqual(res_apply['status'], 'APPLIED')
            vp = load_view_pairing(work, 'SYNOPSYS', 'SERDES')
            assert vp is not None
            self.assertEqual(vp['confirmed_pairs'][0]['source'], 'agent_confirmed')

            # Replaying same proposal_id is idempotent
            res_replay = apply_proposal(work, proposal, actor='tester', confirmed=True)
            self.assertEqual(res_replay['status'], 'ALREADY_APPLIED')
            self.assertTrue(res_replay['idempotent'])

            # New proposal with stale fingerprint triggers CAS conflict
            stale_prop = dict(proposal, proposal_id='prop_vp_002', expected_fingerprint='absent')
            with self.assertRaises(ProposalConflictError):
                apply_proposal(work, stale_prop, actor='tester', confirmed=True)

            # 5. Flask HTTP endpoints (/api/v1/agent/status, offline-pack, preview, apply with CSRF)
            app = create_path_app(work)
            client = app.test_client()
            st_resp = client.get('/api/v1/agent/status')
            self.assertEqual(st_resp.status_code, 200)
            self.assertEqual(st_resp.get_json()['agent']['mode'], 'offline')

            with client.session_transaction() as sess:
                csrf = sess['csrf']
            pack_resp = client.post(
                '/api/v1/agent/offline-pack',
                json={'vendor': 'SYNOPSYS', 'library': 'SERDES', 'playbook': 'release-signoff-review'},
                headers={'X-CSRF-Token': csrf},
            )
            self.assertEqual(pack_resp.status_code, 200)
            self.assertIn('prompt_markdown', pack_resp.get_json())

            conflict_resp = client.post(
                '/api/v1/agent/proposals/apply',
                json={'proposal': stale_prop, 'confirmed': True},
                headers={'X-CSRF-Token': csrf},
            )
            self.assertEqual(conflict_resp.status_code, 409)


if __name__ == '__main__':
    unittest.main()
