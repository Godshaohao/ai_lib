import json
import tempfile
import unittest
from pathlib import Path

from openpyxl import load_workbook

from ai_lib_qor.application.minimal_checks import run_revision
from ai_lib_qor.application.path_refresh import refresh_all
from ai_lib_qor.application.sequence_organizer import apply_sequence_plan, get_organizer_state
from ai_lib_qor.reporting.evolution_matrix import build_evolution_matrix
from ai_lib_qor.reporting.timeline_excel import render_timeline_excel_for_scope
from ai_lib_qor.workbench.path_app import create_path_app


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def _lef_text(macros: list[tuple[str, float, float, list[tuple[str, str, str]]]]) -> str:
    lines = ['VERSION 5.8 ;', 'UNITS', '  DATABASE MICRONS 1000 ;', 'END UNITS']
    for name, w, h, pins in macros:
        lines.append(f'MACRO {name}')
        lines.append('  CLASS BLOCK ;')
        lines.append(f'  SIZE {w} BY {h} ;')
        for pname, pdir, puse in pins:
            lines.append(f'  PIN {pname}')
            lines.append(f'    DIRECTION {pdir} ;')
            lines.append(f'    USE {puse} ;')
            lines.append(f'  END {pname}')
        lines.append(f'END {name}')
    lines.append('END LIBRARY')
    return '\n'.join(lines) + '\n'


def _lib_text(lib_name: str, voltage: float, temp: float, cells: list[tuple[str, list[tuple[str, str]]]]) -> str:
    lines = [
        f'library ({lib_name}) {{',
        '  operating_conditions (oc_nom) {',
        '    process : 1.0;',
        f'    voltage : {voltage};',
        f'    temperature : {temp};',
        '  }',
        '  default_operating_conditions : oc_nom;',
    ]
    for cname, pins in cells:
        lines.append(f'  cell ({cname}) {{')
        for pname, pdir in pins:
            lines.append(f'    pin ({pname}) {{ direction : {pdir}; }}')
        lines.append('  }')
    lines.append('}')
    return '\n'.join(lines) + '\n'


class TestMultiIpOrganizerAndEvolutionMatrix(unittest.TestCase):
    def test_whole_package_multi_ip_from_single_track_and_unified_timeline(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = root / 'raw'
            work = root / 'work'
            work.mkdir()

            # Two deliveries on an initially single-track library
            v1 = raw / 'SNPS' / 'SERDES_PKG' / '20260110_r1'
            v2 = raw / 'SNPS' / 'SERDES_PKG' / '20260120_r2'
            _write(v1 / 'lef' / 'common.lef', _lef_text([
                ('M_COMMON', 10.0, 20.0, [('CLK', 'INPUT', 'SIGNAL'), ('VDD', 'INOUT', 'POWER')]),
            ]))
            _write(v2 / 'lef' / 'pcie_only.lef', _lef_text([
                ('M_PCIE', 12.0, 22.0, [('TXP', 'OUTPUT', 'SIGNAL'), ('VDD', 'INOUT', 'POWER')]),
            ]))

            (work / 'path_sources.json').write_text(
                json.dumps({'raw_root': str(raw), 'update_formal': False}),
                encoding='utf-8',
            )
            refresh_all(work)

            st0 = get_organizer_state(work, 'SNPS', 'SERDES_PKG')
            self.assertEqual(st0['mode'], 'single_track')
            self.assertEqual([x['version'] for x in st0['timeline_items']], ['20260110_r1', '20260120_r2'])

            # Add two business IPs directly via apply_sequence_plan, assigning 20260110_r1 whole-package to BOTH IPs!
            res = apply_sequence_plan(
                work,
                'SNPS',
                'SERDES_PKG',
                ip_list=['PCIE_PHY', 'DDR_PHY'],
                tracks={
                    'PCIE_PHY': ['20260110_r1', '20260120_r2'],
                    'DDR_PHY': ['20260110_r1'],
                },
                order=['20260110_r1', '20260120_r2'],
                excluded=[],
                allow_whole_package_multi_ip=True,
                refresh=True,
            )
            self.assertEqual(res['status'], 'OK')
            self.assertEqual(res['mode'], 'multi_track')

            st1 = get_organizer_state(work, 'SNPS', 'SERDES_PKG')
            self.assertEqual(st1['mode'], 'multi_track')
            self.assertEqual(st1['ip_list'], ['PCIE_PHY', 'DDR_PHY'])
            tl_by_ver = {x['version']: x for x in st1['timeline_items']}
            self.assertEqual(sorted(tl_by_ver['20260110_r1']['assigned_ips']), ['DDR_PHY', 'PCIE_PHY'])
            self.assertEqual(tl_by_ver['20260120_r2']['assigned_ips'], ['PCIE_PHY'])
            self.assertEqual(st1['track_statuses']['PCIE_PHY']['revision_count'], 2)
            self.assertEqual(st1['track_statuses']['DDR_PHY']['revision_count'], 1)

            # Removing all IPs cleanly reverts to single-track mode
            res_back = apply_sequence_plan(
                work,
                'SNPS',
                'SERDES_PKG',
                ip_list=[],
                order=['20260110_r1', '20260120_r2'],
                excluded=[],
                refresh=True,
            )
            self.assertEqual(res_back['mode'], 'single_track')
            st2 = get_organizer_state(work, 'SNPS', 'SERDES_PKG')
            self.assertEqual(st2['mode'], 'single_track')
            self.assertEqual(st2['ip_list'], [])

    def test_evolution_matrix_lef_liberty_voltage_and_pvt_corners_web_and_excel(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw = root / 'raw'
            work = root / 'work'
            work.mkdir()

            # Delivery 1: baseline
            d1 = raw / 'TSMC' / 'SRAM_N5' / '20260110_v1'
            _write(d1 / 'lef' / 'sram.lef', _lef_text([
                ('SRAM_256X32', 10.0, 20.0, [
                    ('IN_A', 'INPUT', 'SIGNAL'),
                    ('OUT_Q', 'OUTPUT', 'SIGNAL'),
                    ('VDD', 'INOUT', 'POWER'),
                    ('VSS', 'INOUT', 'GROUND'),
                ]),
            ]))
            _write(d1 / 'lib' / 'sram_ss_0p72v_125c.lib', _lib_text(
                'sram_ss', 0.72, 125.0, [('SRAM_256X32', [('IN_A', 'input'), ('OUT_Q', 'output')])]
            ))
            _write(d1 / 'db' / 'sram_ss_0p72v_125c.db', 'db1')
            _write(d1 / 'lib' / 'sram_ff_0p88v_m40c.lib', _lib_text(
                'sram_ff', 0.88, -40.0, [('SRAM_256X32', [('IN_A', 'input'), ('OUT_Q', 'output')])]
            ))
            _write(d1 / 'db' / 'sram_ff_0p88v_m40c.db', 'db2')

            # Delivery 2: LEF resize + new pin; Liberty voltage drop 0.72V -> 0.675V + new pin; new corner tt; ff loses db
            d2 = raw / 'TSMC' / 'SRAM_N5' / '20260215_v2'
            _write(d2 / 'lef' / 'sram.lef', _lef_text([
                ('SRAM_256X32', 12.5, 20.0, [
                    ('IN_A', 'INPUT', 'SIGNAL'),
                    ('OUT_Q', 'OUTPUT', 'SIGNAL'),
                    ('TEST_EN', 'INPUT', 'SIGNAL'),
                    ('VDD', 'INOUT', 'POWER'),
                    ('VSS', 'INOUT', 'GROUND'),
                ]),
            ]))
            _write(d2 / 'lib' / 'sram_ss_0p72v_125c.lib', _lib_text(
                'sram_ss', 0.675, 125.0,
                [('SRAM_256X32', [('IN_A', 'input'), ('OUT_Q', 'output'), ('TEST_EN', 'input')])]
            ))
            _write(d2 / 'db' / 'sram_ss_0p72v_125c.db', 'db1_v2')
            _write(d2 / 'lib' / 'sram_tt_0p80v_25c.lib', _lib_text(
                'sram_tt', 0.80, 25.0,
                [('SRAM_256X32', [('IN_A', 'input'), ('OUT_Q', 'output'), ('TEST_EN', 'input')])]
            ))
            _write(d2 / 'db' / 'sram_tt_0p80v_25c.db', 'db_tt')

            # Delivery 3: New LEF Macro added + Liberty pin direction changed (IN_A: INPUT -> INOUT)
            d3 = raw / 'TSMC' / 'SRAM_N5' / '20260320_v3'
            _write(d3 / 'lef' / 'sram.lef', _lef_text([
                ('SRAM_256X32', 12.5, 20.0, [
                    ('IN_A', 'INOUT', 'SIGNAL'),
                    ('OUT_Q', 'OUTPUT', 'SIGNAL'),
                    ('TEST_EN', 'INPUT', 'SIGNAL'),
                    ('VDD', 'INOUT', 'POWER'),
                    ('VSS', 'INOUT', 'GROUND'),
                ]),
                ('SRAM_512X32', 20.0, 25.0, [
                    ('CLK', 'INPUT', 'SIGNAL'),
                    ('VDD', 'INOUT', 'POWER'),
                ]),
            ]))
            _write(d3 / 'lib' / 'sram_ss_0p72v_125c.lib', _lib_text(
                'sram_ss', 0.675, 125.0,
                [('SRAM_256X32', [('IN_A', 'inout'), ('OUT_Q', 'output'), ('TEST_EN', 'input')])]
            ))

            (work / 'path_sources.json').write_text(
                json.dumps({'raw_root': str(raw), 'update_formal': False}),
                encoding='utf-8',
            )
            refresh_all(work)

            for rev in ('rev_0001', 'rev_0002', 'rev_0003'):
                run_revision(work, 'TSMC', 'SRAM_N5', rev, baseline='__prev_file__', render=False)

            evo = build_evolution_matrix(work, 'TSMC', 'SRAM_N5')
            self.assertTrue(evo['has_data'])
            self.assertEqual([c['revision'] for c in evo['revisions']], ['rev_0001', 'rev_0002', 'rev_0003'])

            # 1. LEF Macro assertions
            lef_dim = evo['dimensions']['lef_macros']
            self.assertEqual(lef_dim['total_count'], 2)
            self.assertEqual(lef_dim['changed_count'], 2)
            lef_by_id = {r['id']: r for r in lef_dim['rows']}
            m256 = lef_by_id['SRAM_256X32']
            self.assertIn('尺寸变', m256['cells'][1]['badges'])
            self.assertIn('+1 Pin', m256['cells'][1]['badges'])
            self.assertIn('改向 1', m256['cells'][2]['badges'])
            m512 = lef_by_id['SRAM_512X32']
            self.assertEqual(m512['cells'][0]['status'], 'ABSENT')
            self.assertEqual(m512['cells'][2]['status'], 'ADDED')

            # 2. Liberty Cell assertions (Pin + nominal voltage change!)
            lib_dim = evo['dimensions']['liberty_cells']
            self.assertEqual(lib_dim['total_count'], 1)
            c256 = lib_dim['rows'][0]
            self.assertEqual(c256['id'], 'SRAM_256X32')
            self.assertIn('+1 Pin', c256['cells'][1]['badges'])
            self.assertIn('电压变', c256['cells'][1]['badges'])
            self.assertTrue(any('0.675V' in line for line in c256['cells'][1]['diff_lines']))
            self.assertIn('改向 1', c256['cells'][2]['badges'])

            # 3. PVT / RC Corner assertions
            pvt_dim = evo['dimensions']['pvt_corners']
            self.assertGreaterEqual(pvt_dim['total_count'], 3)
            tt_rows = [r for r in pvt_dim['rows'] if 'TT' in r['title']]
            self.assertTrue(tt_rows)
            self.assertEqual(tt_rows[0]['cells'][0]['status'], 'ABSENT')
            self.assertEqual(tt_rows[0]['cells'][1]['status'], 'ADDED')

            # 4. Excel Sheet 3 (`03-Macro与Corner演进`)
            xlsx_path = Path(render_timeline_excel_for_scope(work, 'TSMC', 'SRAM_N5'))
            wb = load_workbook(xlsx_path, read_only=True)
            try:
                self.assertIn('03-Macro与Corner演进', wb.sheetnames)
                ws = wb['03-Macro与Corner演进']
                all_text = '\n'.join(
                    str(v) for row in ws.iter_rows(values_only=True) for v in row if v is not None
                )
                self.assertIn('SRAM_256X32', all_text)
                self.assertIn('SRAM_512X32', all_text)
                self.assertIn('0.675V', all_text)
            finally:
                wb.close()

            # 5. Web UI renders both Unified Multi-IP Organizer and Evolution Matrix cleanly
            app = create_path_app(work)
            client = app.test_client()
            resp = client.get('/path/library?vendor=TSMC&library=SRAM_N5')
            self.assertEqual(resp.status_code, 200)
            html = resp.get_data(as_text=True)
            self.assertIn('id="org-ip-manager"', html)
            self.assertIn('id="inline-evolution-matrix"', html)
            self.assertIn('SRAM_256X32', html)
            self.assertIn('0.675V', html)


if __name__ == '__main__':
    unittest.main()
