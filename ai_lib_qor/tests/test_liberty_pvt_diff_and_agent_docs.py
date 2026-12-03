"""Tests for LIBERTY_INTERFACE_DIFF, PVT_RC_CORNER_DIFF, and Agent PDF/TXT/README document Q&A."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zlib

import openpyxl


def _make_minimal_pdf(text_lines: list[str], *, compressed: bool = False) -> bytes:
    """Build a valid minimal single-page PDF 1.4 file with optional FlateDecode text stream."""
    def _esc(s: str) -> str:
        return s.replace('\\', '\\\\').replace('(', '\\(').replace(')', '\\)')

    ops = ['BT', '/F1 12 Tf', '72 720 Td']
    for i, line in enumerate(text_lines):
        if i > 0:
            ops.append('0 -16 Td')
        ops.append(f'({_esc(line)}) Tj')
    ops.append('ET')
    raw_stream = ('\n'.join(ops) + '\n').encode('ascii')
    if compressed:
        stream_data = zlib.compress(raw_stream)
        stream_dict = f'<< /Length {len(stream_data)} /Filter /FlateDecode >>'
    else:
        stream_data = raw_stream
        stream_dict = f'<< /Length {len(stream_data)} >>'

    objs = [
        b'1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n',
        b'2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n',
        b'3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n',
        b'4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n',
        b'5 0 obj\n' + stream_dict.encode('ascii') + b'\nstream\n' + stream_data + b'\nendstream\nendobj\n',
    ]
    out = bytearray(b'%PDF-1.4\n')
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f'xref\n0 {len(objs) + 1}\n0000000000 65535 f \n'.encode('ascii'))
    for off in offsets[1:]:
        out.extend(f'{off:010d} 00000 n \n'.encode('ascii'))
    out.extend(
        f'trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n'.encode('ascii')
    )
    return bytes(out)


def _write_text(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding='utf-8')


def _write_bytes(p: Path, data: bytes) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def _lef(macro: str, pins: list[tuple[str, str]]) -> str:
    lines = ['VERSION 5.8 ;', f'MACRO {macro}', '  SIZE 50 BY 20 ;']
    for pn, pd in pins:
        lines.extend([f'  PIN {pn}', f'    DIRECTION {pd} ;', f'  END {pn}'])
    lines.extend([f'END {macro}', 'END LIBRARY', ''])
    return '\n'.join(lines)


class LibertyPvtDiffAndAgentDocsTests(unittest.TestCase):
    def test_liberty_interface_diff_and_pvt_rc_corner_diff_end_to_end(self):
        from ai_lib_qor.application.minimal_checks import run_revision
        from ai_lib_qor.application.path_config import update_library_config
        from ai_lib_qor.application.path_refresh import refresh_all

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()

            # v1: 2 PVT/RC corners (cworst_CCworst_T LIB+DB, cbest_CCbest_T LIB+DB) + timing-only corner tt0p8v25c
            _write_text(raw / 'TSMC/PLL_IP/20261101_v1/LEF/pll.lef', _lef('PLL_TOP', [('CLK', 'INPUT'), ('OUT', 'OUTPUT')]))
            lib_v1 = '/* v1 delay=1.0 */\nlibrary(t){cell(PLL_TOP){pin(CLK){direction:input;}pin(OUT){direction:output;}}}'
            _write_text(raw / 'TSMC/PLL_IP/20261101_v1/LIB/pll_ssgnp0p675v125c_cworst_CCworst_T.lib', lib_v1)
            _write_text(raw / 'TSMC/PLL_IP/20261101_v1/DB/pll_ssgnp0p675v125c_cworst_CCworst_T.db', 'db1')
            _write_text(raw / 'TSMC/PLL_IP/20261101_v1/LIB/pll_ffgnp0p88vm40c_cbest_CCbest_T.lib', lib_v1)
            _write_text(raw / 'TSMC/PLL_IP/20261101_v1/DB/pll_ffgnp0p88vm40c_cbest_CCbest_T.db', 'db2')
            _write_text(raw / 'TSMC/PLL_IP/20261101_v1/LIB/pll_tt0p8v25c_rctyp.lib', lib_v1)

            # v2 (full delivery, disable carry-forward or remove cworst_CCworst_T & cbest .db via explicit effective update):
            # - tt0p8v25c_rctyp.lib: ONLY comment/timing changed, Cell/Pin interface 100% identical!
            # - ffgnp0p88vm40c_cbest_CCbest_T.lib: real interface change (OUT direction -> inout, added LOCK pin)
            # - new corner sspg0p72v_m40c_rcworst_T.lib added
            lib_v2_timing_only = '/* v2 delay=0.92 updated timing */\nlibrary(t){cell(PLL_TOP){pin(CLK){direction:input;}pin(OUT){direction:output;}}}'
            lib_v2_iface_chg = 'library(t){cell(PLL_TOP){pin(CLK){direction:input;}pin(OUT){direction:inout;}pin(LOCK){direction:output;}}cell(PLL_AUX){pin(EN){direction:input;}}}'
            _write_text(raw / 'TSMC/PLL_IP/20261110_v2/LEF/pll.lef', _lef('PLL_TOP', [('CLK', 'INPUT'), ('OUT', 'OUTPUT')]))
            _write_text(raw / 'TSMC/PLL_IP/20261110_v2/LIB/pll_tt0p8v25c_rctyp.lib', lib_v2_timing_only)
            _write_text(raw / 'TSMC/PLL_IP/20261110_v2/LIB/pll_ffgnp0p88vm40c_cbest_CCbest_T.lib', lib_v2_iface_chg)
            _write_text(raw / 'TSMC/PLL_IP/20261110_v2/LIB/pll_sspg0p72v_m40c_rcworst_T.lib', lib_v1)

            # Non-timing library
            _write_text(raw / 'TSMC/PAD_ONLY/20261101_v1/LEF/pad.lef', _lef('PAD1', [('IO', 'INOUT')]))
            _write_text(raw / 'TSMC/PAD_ONLY/20261110_v2/LEF/pad.lef', _lef('PAD1', [('IO', 'INOUT')]))

            _write_text(work / 'path_sources.json', json.dumps({'raw_root': str(raw), 'update_formal': False}))
            refresh_all(work)

            # Explicitly remove cworst_CCworst_T (.lib & .db) and cbest .db in rev_0003 to simulate dropped corner + pairing regression
            from ai_lib_qor.application.minimal_effective import update_effective
            update_effective(work, 'TSMC', 'PLL_IP', {
                'set': [],
                'remove': [
                    {'view': 'LIBERTY', 'path': 'LIB/pll_ssgnp0p675v125c_cworst_CCworst_T.lib'},
                    {'view': 'DB', 'path': 'DB/pll_ssgnp0p675v125c_cworst_CCworst_T.db'},
                    {'view': 'DB', 'path': 'DB/pll_ffgnp0p88vm40c_cbest_CCbest_T.db'},
                ],
            })

            res = run_revision(work, 'TSMC', 'PLL_IP', 'rev_0003', baseline='rev_0001', render=True)
            doc = json.loads(Path(res['check']).read_text(encoding='utf-8'))

            # 1) LIBERTY_INTERFACE_DIFF distinguishes timing-only vs real interface change
            lib_chk = next(c for c in doc['checks'] if c['check_id'] == 'LIBERTY_INTERFACE_DIFF')
            self.assertEqual(lib_chk['result'], 'PASS')
            self.assertIn('仅时序/功耗/注释变化', lib_chk['detail'])
            self.assertIn('Cell/Pin 变化', lib_chk['detail'])
            p_by_path = {p['path']: p for p in doc['partial_comparisons'] if p['view'] == 'LIBERTY'}
            self.assertEqual(p_by_path['LIB/pll_tt0p8v25c_rctyp.lib']['differences'], {})
            self.assertIn('仅时序/功耗/注释', p_by_path['LIB/pll_tt0p8v25c_rctyp.lib']['note'])
            cbest_diff = p_by_path['LIB/pll_ffgnp0p88vm40c_cbest_CCbest_T.lib']['differences']
            self.assertEqual(cbest_diff['added'], ['PLL_AUX'])
            self.assertEqual(cbest_diff['changed']['PLL_TOP']['pins']['added'], ['LOCK'])
            self.assertEqual(cbest_diff['changed']['PLL_TOP']['pins']['direction_changed']['OUT'], {'old': 'OUTPUT', 'new': 'INOUT'})

            # 2) PVT_RC_CORNER_DIFF detects dropped corner, pairing regression, and added corner
            pvt_chk = next(c for c in doc['checks'] if c['check_id'] == 'PVT_RC_CORNER_DIFF')
            self.assertEqual(pvt_chk['result'], 'FAIL')
            ftypes = {f['diff_type'] for f in pvt_chk.get('findings') or ()}
            self.assertEqual(ftypes, {'CORNER_REMOVED', 'PAIRING_REGRESSED', 'CORNER_ADDED'})
            self.assertIn('缺失 1 个 Corner', pvt_chk['detail'])
            self.assertIn('配对退化 1 个', pvt_chk['detail'])
            self.assertIn('新增 1 个 Corner', pvt_chk['detail'])

            # 3) Excel 03-对象与接口差异 and Offline HTML both surface Liberty interface diff
            wb = openpyxl.load_workbook(res['excel'], data_only=True)
            sh3_txt = '\n'.join(str(v) for row in wb['03-对象与接口差异'].iter_rows(values_only=True) for v in row if v is not None)
            self.assertIn('跨版本Liberty接口对比', sh3_txt)
            self.assertIn('PLL_AUX', sh3_txt)
            self.assertIn('PLL_TOP / LOCK', sh3_txt)

            html_txt = Path(res['html']).read_text(encoding='utf-8')
            self.assertIn('PVT_RC_CORNER_DIFF', html_txt)
            self.assertIn('LIBERTY_INTERFACE_DIFF', html_txt)
            self.assertIn('PLL_AUX', html_txt)
            self.assertIn('新增信号 Pin', html_txt)

            # 4) Relaxed plugin params downgrade PVT_RC_CORNER_DIFF to INCONCLUSIVE
            update_library_config(work, 'TSMC', 'PLL_IP', {
                'check_plugin_params': {
                    'PVT_RC_CORNER_DIFF': {
                        'fail_on_removed_corner': False,
                        'fail_on_pairing_regression': False,
                    },
                },
            })
            res_relaxed = run_revision(work, 'TSMC', 'PLL_IP', 'rev_0003', baseline='rev_0001', render=False)
            doc_rel = json.loads(Path(res_relaxed['check']).read_text(encoding='utf-8'))
            pvt_rel = next(c for c in doc_rel['checks'] if c['check_id'] == 'PVT_RC_CORNER_DIFF')
            self.assertEqual(pvt_rel['result'], 'INCONCLUSIVE')

            # 5) Non-timing library produces ZERO PVT_RC_CORNER_DIFF / LIBERTY_INTERFACE_DIFF noise
            res_pad = run_revision(work, 'TSMC', 'PAD_ONLY', 'rev_0002', baseline='rev_0001', render=False)
            doc_pad = json.loads(Path(res_pad['check']).read_text(encoding='utf-8'))
            pad_ids = {c['check_id'] for c in doc_pad['checks']}
            self.assertNotIn('PVT_RC_CORNER_DIFF', pad_ids)
            self.assertNotIn('LIBERTY_INTERFACE_DIFF', pad_ids)

    def test_agent_library_docs_pdf_txt_readme_qa_zero_raw_scan(self):
        from ai_lib_qor.agent.docs_reader import _extract_pdf_text_stdlib
        from ai_lib_qor.agent.runtime import stream_agent_chat
        from ai_lib_qor.agent.tools import MAX_TOOL_BYTES, run_l1_tool
        from ai_lib_qor.application.path_refresh import refresh_all

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw, work = root / 'raw', root / 'work'
            work.mkdir()

            _write_text(raw / 'SYNOPSYS/SERDES_DOC/20261115_v1/LEF/s.lef', _lef('S_TOP', [('CLK', 'INPUT')]))
            _write_text(raw / 'SYNOPSYS/SERDES_DOC/20261115_v1/README', 'Synopsys PCIe5 SerDes Delivery\nKnown note: VDD_CORE nominal is 0.75V.\n')
            _write_text(raw / 'SYNOPSYS/SERDES_DOC/20261115_v1/doc/release_notes.txt', 'v1.2 Release Notes\n- Fixed TXP output drive strength.\n- Updated cworst_CCworst_T corner.\n')
            pdf_bytes = _make_minimal_pdf([
                'PCIe5 SerDes Datasheet Rev 1.2',
                'SERDES_V2_ERRATA_007: Max RMS jitter is 1.2ps at 0.675V 125C.',
                'Power rail sequence: ramp AVDD before DVDD.',
            ], compressed=True)
            pdf_path = raw / 'SYNOPSYS/SERDES_DOC/20261115_v1/doc/datasheet.pdf'
            _write_bytes(pdf_path, pdf_bytes)
            _write_bytes(raw / 'SYNOPSYS/SERDES_DOC/20261115_v1/GDS/s.gds', b'\x00\x06\x00\x02')

            # Verify stdlib FlateDecode PDF fallback works even without pdftotext
            stdlib_txt = _extract_pdf_text_stdlib(pdf_path)
            self.assertIn('SERDES_V2_ERRATA_007', stdlib_txt)
            self.assertIn('AVDD before DVDD', stdlib_txt)

            _write_text(work / 'path_sources.json', json.dumps({'raw_root': str(raw), 'update_formal': False}))
            refresh_all(work)

            # Strictly ZERO os.walk across all 3 Agent doc tools and offline doc Q&A
            with patch('os.walk', side_effect=AssertionError('Agent 文档工具不得扫描 RAW')):
                listed = run_l1_tool(work, 'list_library_documents', {'vendor': 'SYNOPSYS', 'library': 'SERDES_DOC'})
                self.assertEqual(listed['total_documents'], 3)
                self.assertEqual(listed['pdf_count'], 1)
                self.assertEqual(listed['text_count'], 2)
                rel_paths = [d['relative_path'] for d in listed['documents']]
                self.assertIn('README', rel_paths)
                self.assertIn('doc/release_notes.txt', rel_paths)
                self.assertIn('doc/datasheet.pdf', rel_paths)
                self.assertLessEqual(len(json.dumps(listed, ensure_ascii=False).encode('utf-8')), MAX_TOOL_BYTES)

                # Read PDF via indexed relative_path
                rd_pdf = run_l1_tool(work, 'read_library_document', {
                    'vendor': 'SYNOPSYS', 'library': 'SERDES_DOC', 'relative_path': 'doc/datasheet.pdf',
                })
                self.assertEqual(rd_pdf['extract_status'], 'OK')
                self.assertIn('SERDES_V2_ERRATA_007', rd_pdf['content'])
                self.assertTrue(rd_pdf['evidence_refs'])

                # Read extensionless README
                rd_readme = run_l1_tool(work, 'read_library_document', {
                    'vendor': 'SYNOPSYS', 'library': 'SERDES_DOC', 'relative_path': 'README',
                })
                self.assertIn('VDD_CORE nominal is 0.75V', rd_readme['content'])

                # Search across PDF + TXT + README
                srch = run_l1_tool(work, 'search_library_documents', {
                    'vendor': 'SYNOPSYS', 'library': 'SERDES_DOC', 'query': 'SERDES_V2_ERRATA_007',
                })
                self.assertEqual(srch['matched_documents'], 1)
                self.assertEqual(srch['matches'][0]['relative_path'], 'doc/datasheet.pdf')
                self.assertIn('1.2ps', srch['matches'][0]['hits'][0]['excerpt'])

                # Security: unindexed / traversal path strictly rejected
                with self.assertRaises(ValueError):
                    run_l1_tool(work, 'read_library_document', {
                        'vendor': 'SYNOPSYS', 'library': 'SERDES_DOC', 'relative_path': '../../etc/passwd',
                    })

                # Offline Agent runtime answers PDF/README question using indexed docs
                events = list(stream_agent_chat(
                    work,
                    message='请查一下 PDF 和 README 里关于 SERDES_V2_ERRATA_007 的说明',
                    context={'vendor': 'SYNOPSYS', 'library': 'SERDES_DOC'},
                    playbook='doc-qa-assistant',
                ))
                text_out = ''.join(ev.get('text', '') for ev in events if ev.get('event') == 'delta')
                self.assertIn('doc/datasheet.pdf', text_out)
                self.assertIn('SERDES_V2_ERRATA_007', text_out)


if __name__ == '__main__':
    unittest.main()
