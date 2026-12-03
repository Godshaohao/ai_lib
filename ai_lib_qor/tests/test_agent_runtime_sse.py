"""Unit tests for Phase 3 LLM streaming runtime, step cap, L2 proposal interception, and SSE endpoint."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from ai_lib_qor.agent.runtime import stream_agent_chat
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


class AgentRuntimeSseTests(unittest.TestCase):
    def _seed_work(self, root: Path) -> Path:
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
        run_revision(work, 'SYNOPSYS', 'SERDES', 'rev_0001', render=False)
        return work

    def test_live_tool_loop_l2_interception_and_step_cap(self):
        with tempfile.TemporaryDirectory() as td:
            work = self._seed_work(Path(td))

            call_idx = {'n': 0}

            def mock_llm(cfg, messages, tools, *, stream_cb=None):
                call_idx['n'] += 1
                if call_idx['n'] == 1:
                    return {
                        'content': '',
                        'tool_calls': [{
                            'id': 'c1',
                            'name': 'get_needs_review_items',
                            'arguments': {},
                        }],
                    }
                if call_idx['n'] == 2:
                    return {
                        'content': '',
                        'tool_calls': [{
                            'id': 'c2',
                            'name': 'propose_decision',
                            'arguments': {
                                'proposal': {
                                    'schema_version': 'decision_proposal.v1',
                                    'proposal_id': 'prop_sse_01',
                                    'target_kind': 'view_pairing',
                                    'vendor': 'SYNOPSYS',
                                    'library': 'SERDES',
                                    'expected_fingerprint': 'absent',
                                    'rationale': '推荐配对 m8.lef',
                                    'evidence_refs': ['libraries/SYNOPSYS/SERDES/file_index.json'],
                                    'operations': [{
                                        'op': 'confirm',
                                        'liberty': {'match_by': 'exact', 'value': 'lib/top_ss.lib'},
                                        'lef': {'match_by': 'exact', 'value': 'lef/m8.lef'},
                                        'reason': '8M',
                                    }],
                                },
                            },
                        }],
                    }
                if stream_cb:
                    stream_cb('已生成配对提案，请点击确认落盘。')
                return {'content': '已生成配对提案，请点击确认落盘。', 'tool_calls': []}

            events = list(stream_agent_chat(
                work,
                message='请评估当前库并给出配对提案',
                context={'vendor': 'SYNOPSYS', 'library': 'SERDES'},
                playbook='release-signoff-review',
                llm_caller=mock_llm,
            ))
            ev_types = [e['event'] for e in events]
            self.assertIn('tool_call', ev_types)
            self.assertIn('proposal', ev_types)
            self.assertIn('delta', ev_types)
            self.assertEqual(ev_types[-1], 'done')
            # L2 interception guarantee: view_pairing.json MUST NOT have been written silently!
            self.assertIsNone(load_view_pairing(work, 'SYNOPSYS', 'SERDES'))

            # Step limit circuit breaker test
            def infinite_tool_llm(cfg, messages, tools, *, stream_cb=None):
                return {
                    'content': '',
                    'tool_calls': [{'id': 'loop', 'name': 'query_library_status', 'arguments': {}}],
                }

            loop_events = list(stream_agent_chat(
                work,
                message='loop test',
                context={'vendor': 'SYNOPSYS', 'library': 'SERDES'},
                llm_caller=infinite_tool_llm,
            ))
            done_ev = loop_events[-1]
            self.assertEqual(done_ev['event'], 'done')
            self.assertTrue(done_ev.get('limit_reached'))

    def test_post_sse_chat_offline_degradation_and_ui_presence(self):
        with tempfile.TemporaryDirectory() as td:
            work = self._seed_work(Path(td))
            app = create_path_app(work)
            client = app.test_client()

            # Page renders default-collapsed sidecar + context object
            lib_resp = client.get('/path/library?vendor=SYNOPSYS&library=SERDES')
            self.assertEqual(lib_resp.status_code, 200)
            html = lib_resp.get_data(as_text=True)
            self.assertIn('id="agent-sidecar"', html)
            self.assertIn('window.__AI_LIB_CONTEXT__', html)

            # Library page also renders inline "固定配对到此 LEF" button for ambiguous LEF_LIBERTY_PIN_MATCH
            self.assertIn('固定配对到此 LEF', html)

            with client.session_transaction() as sess:
                csrf = sess['csrf']

            # POST SSE endpoint works cleanly across all 4 core QoR playbooks in offline mode
            for pb_id, expected_marker in (
                ('release-signoff-review', '版本签核把关离线评估'),
                ('qor-diff-impact', '跨版本变更与下游影响离线研判'),
                ('vendor-issue-brief', 'Vendor 缺陷反馈单草稿'),
                ('pvt-corner-audit', 'PVT 与 .lib/.db 完整性离线体检'),
            ):
                sse_resp = client.post(
                    '/api/v1/agent/chat',
                    json={'message': '运行离线审查', 'playbook': pb_id, 'context': {'vendor': 'SYNOPSYS', 'library': 'SERDES'}},
                    headers={'X-CSRF-Token': csrf},
                )
                self.assertEqual(sse_resp.status_code, 200)
                self.assertIn('text/event-stream', sse_resp.content_type)
                body = sse_resp.get_data(as_text=True)
                self.assertIn('event: meta', body)
                self.assertIn(expected_marker, body)
                self.assertIn('event: done', body)


if __name__ == '__main__':
    unittest.main()
