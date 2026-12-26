"""Read-only cross-revision evolution matrix for LEF Macros, Liberty Cells (Pins + Voltages), and PVT/RC Corners.

Strictly zero RAW/Formal scanning and zero re-parsing:
- Reads ONLY saved `file_index.json`, immutable `log/check_*.json`, and cached `facts/fact_ca_*.json.gz`.
- Shares one in-memory `pool_cache` across all revisions so unchanged content-addressed facts are decompressed once.
- Consumed identically by Web UI (`02 跨版演进与趋势`) and `timeline.xlsx` (`03-Macro与Corner演进`).
"""
from __future__ import annotations

import json
from pathlib import Path

from ai_lib_qor.application.facts_pool import hydrate_fact, resolve_check_file
from ai_lib_qor.application.minimal_effective import _norm_business_ip
from ai_lib_qor.application.path_config import effective_pvt_rc_custom_rules
from ai_lib_qor.application.path_query import PathDataQuery, build_track_index_view
from ai_lib_qor.checks.plugins.pvt_inventory import (
    build_pvt_inventory,
    extract_liberty_fact_pvt,
    parse_pvt_from_path,
)
from ai_lib_qor.sources.layout import library_folder
from ai_lib_qor.versions.store import read_json_readonly

_PG_USES = frozenset({'POWER', 'GROUND'})


def _fmt_num(val: float) -> str:
    txt = f'{float(val):.4f}'.rstrip('0').rstrip('.')
    return txt or '0'


def _fmt_size(size_um) -> str:
    if not isinstance(size_um, (list, tuple)) or len(size_um) != 2:
        return '—'
    return f'{_fmt_num(size_um[0])}×{_fmt_num(size_um[1])} μm'


def _fmt_volt_num(v: float) -> str:
    txt = f'{float(v):.4f}'.rstrip('0').rstrip('.')
    return f'{txt}V' if txt else '0V'


def _volt_sort_key(tok: str) -> tuple[int, float, str]:
    s = str(tok or '').strip()
    if s.lower().endswith('v'):
        try:
            return (0, float(s[:-1]), s)
        except ValueError:
            pass
    return (1, 0.0, s)


def _load_revision_facts(
    folder: Path,
    check_name: str,
    pool_cache: dict[str, dict],
) -> tuple[dict[tuple[str, str], dict], dict[tuple[str, str], dict]]:
    """Load cached LEF & LIBERTY facts from one saved `check_*.json` without touching RAW."""
    lef_facts: dict[tuple[str, str], dict] = {}
    lib_facts: dict[tuple[str, str], dict] = {}
    try:
        cp = resolve_check_file(folder, check_name)
        report = read_json_readonly(cp, 'check_result_path')
    except (OSError, ValueError, TypeError):
        return lef_facts, lib_facts

    evidence = report.get('facts_evidence') if isinstance(report.get('facts_evidence'), dict) else {}
    ev_by_name: dict[str, dict] = {}
    for ref_id, obj in evidence.items():
        if isinstance(obj, dict):
            ev_by_name[ref_id] = obj
            ev_by_name[Path(ref_id).name] = obj

    for frow in report.get('files') or ():
        if not isinstance(frow, dict):
            continue
        if frow.get('status') != 'PARSED':
            continue
        view = str(frow.get('view') or '').upper()
        if view not in ('LEF', 'LIBERTY'):
            continue
        rel_path = str(frow.get('path') or '').strip()
        ref = frow.get('facts')
        if not rel_path or not ref:
            continue
        raw_obj = ev_by_name.get(ref) or ev_by_name.get(Path(ref).name)
        fact = None
        if raw_obj is not None:
            try:
                fact = hydrate_fact(folder, raw_obj, pool_cache)
            except (OSError, ValueError, TypeError, KeyError):
                fact = None
        else:
            name = Path(ref).name
            for base in (folder / 'log', folder):
                fp = base / name
                if fp.is_file() and not fp.is_symlink() and fp.resolve().is_relative_to(folder.resolve()):
                    try:
                        fact = json.loads(fp.read_text(encoding='utf-8'))
                    except (OSError, ValueError, TypeError):
                        fact = None
                    break
        if isinstance(fact, dict):
            if view == 'LEF':
                lef_facts[(view, rel_path)] = fact
            else:
                lib_facts[(view, rel_path)] = fact
    return lef_facts, lib_facts


def _extract_lef_snapshot(lef_facts: dict[tuple[str, str], dict]) -> dict[str, dict]:
    """Build `{macro_name: {size_um, sig_pins, pg_pins, pin_map, path}}` for one revision."""
    snap: dict[str, dict] = {}
    for (_, rel_path), fact in sorted(lef_facts.items()):
        macros = (fact.get('objects') or {}).get('macros') or ()
        for m in macros:
            if not isinstance(m, dict):
                continue
            mname = str(m.get('name') or '').strip()
            if not mname:
                continue
            raw_size = m.get('size_um')
            size_um = (
                [round(float(raw_size[0]), 4), round(float(raw_size[1]), 4)]
                if isinstance(raw_size, (list, tuple)) and len(raw_size) == 2
                else None
            )
            sig_pins = 0
            pg_pins = 0
            pin_map: dict[str, str] = {}
            for p in m.get('pins') or ():
                if not isinstance(p, dict):
                    continue
                pname = str(p.get('name') or '').strip()
                if not pname:
                    continue
                use = str(p.get('use') or '').strip().upper()
                pdir = str(p.get('direction') or '').strip().upper() or 'UNKNOWN'
                if use in _PG_USES:
                    pg_pins += 1
                else:
                    sig_pins += 1
                    pin_map[pname] = pdir
            snap[mname] = {
                'size_um': size_um,
                'sig_pins': sig_pins,
                'pg_pins': pg_pins,
                'pin_map': pin_map,
                'path': rel_path,
            }
    return snap


def _extract_liberty_snapshot(
    lib_facts: dict[tuple[str, str], dict],
    *,
    custom_rules: dict | None = None,
) -> dict[str, dict]:
    """Build `{cell_name: {pin_map, pin_count, voltages, corner_count, sample_path}}` for one revision."""
    snap: dict[str, dict] = {}
    for (_, rel_path), fact in sorted(lib_facts.items()):
        lib_pvt = extract_liberty_fact_pvt(fact)
        volts = list(lib_pvt.get('voltages') or [])
        if not volts:
            parsed = parse_pvt_from_path(rel_path, view='LIBERTY', custom_rules=custom_rules)
            volts = list(parsed.get('voltages') or [])
        cells = (fact.get('objects') or {}).get('cells') or ()
        for cell in cells:
            if not isinstance(cell, dict):
                continue
            cname = str(cell.get('name') or '').strip()
            if not cname:
                continue
            entry = snap.get(cname)
            if entry is None:
                entry = {
                    'pin_dirs': {},
                    'voltages': set(),
                    'corner_paths': set(),
                    'sample_path': rel_path,
                }
                snap[cname] = entry
            entry['corner_paths'].add(rel_path)
            for vtok in volts:
                entry['voltages'].add(str(vtok))
            for pin in cell.get('pins') or ():
                if not isinstance(pin, dict):
                    continue
                pname = str(pin.get('name') or '').strip()
                if not pname:
                    continue
                pdir = str(pin.get('direction') or '').strip().upper() or 'UNKNOWN'
                if pdir == 'INTERNAL':
                    continue
                entry['pin_dirs'].setdefault(pname, set()).add(pdir)
    out: dict[str, dict] = {}
    for cname, entry in snap.items():
        sorted_volts = sorted(entry['voltages'], key=_volt_sort_key)
        pin_map = {
            pn: '/'.join(sorted(dirs))
            for pn, dirs in entry['pin_dirs'].items()
        }
        out[cname] = {
            'pin_map': pin_map,
            'pin_count': len(pin_map),
            'voltages': sorted_volts,
            'corner_count': len(entry['corner_paths']),
            'sample_path': entry['sample_path'],
        }
    return out


def _extract_pvt_snapshot(
    timing_members: list[dict],
    lib_facts: dict[tuple[str, str], dict],
    *,
    custom_rules: dict | None = None,
) -> dict[str, dict]:
    """Build `{corner_key: {label, context, pair_status, lib_count, db_count, primary_path}}` for one revision."""
    if not timing_members:
        return {}
    inv = build_pvt_inventory(timing_members, custom_rules=custom_rules, facts=lib_facts or None)
    snap: dict[str, dict] = {}
    for row in inv.get('rows') or ():
        ctx = row.get('context') or '根目录'
        proc = row.get('process') or '未识别'
        volt = row.get('voltage') or '未识别'
        temp = row.get('temperature') or '未识别'
        rc = row.get('rc') or '未识别'
        if proc == '未识别' and volt == '未识别' and temp == '未识别' and rc == '未识别':
            key = f'{ctx}::{row.get("stem") or row.get("primary_path")}'
            title = str(row.get('stem') or row.get('primary_path') or '未命名 Corner')
        else:
            key = f'{ctx}||{proc}||{volt}||{temp}||{rc}'
            parts = [p for p in (proc, volt, temp, rc) if p and p != '未识别']
            title = ' · '.join(parts) if parts else str(row.get('stem') or 'Corner')
        cur = snap.get(key)
        lib_cnt = len(row.get('lib_paths') or ())
        db_cnt = len(row.get('db_paths') or ())
        if cur is None:
            snap[key] = {
                'title': title,
                'context': ctx,
                'process': proc,
                'voltage': volt,
                'temperature': temp,
                'rc': rc,
                'lib_count': lib_cnt,
                'db_count': db_cnt,
                'pair_status': row.get('pair_status') or 'LIB_ONLY',
                'primary_path': row.get('primary_path') or '',
            }
        else:
            cur['lib_count'] += lib_cnt
            cur['db_count'] += db_cnt
            has_l = cur['lib_count'] > 0
            has_d = cur['db_count'] > 0
            cur['pair_status'] = 'BOTH' if (has_l and has_d) else ('LIB_ONLY' if has_l else 'DB_ONLY')
    return snap


def _diff_pin_maps(old_pins: dict[str, str], new_pins: dict[str, str]) -> tuple[list[str], list[str]]:
    """Return `(badges, diff_lines)` comparing two signal pin maps."""
    added = sorted(set(new_pins) - set(old_pins))
    removed = sorted(set(old_pins) - set(new_pins))
    dir_chg = [
        (p, old_pins[p], new_pins[p])
        for p in sorted(set(old_pins) & set(new_pins))
        if old_pins[p] != new_pins[p]
    ]
    badges: list[str] = []
    lines: list[str] = []
    if added:
        badges.append(f'+{len(added)} Pin')
        sample = ', '.join(f'{p} ({new_pins[p]})' for p in added[:6])
        if len(added) > 6:
            sample += f' 等 {len(added)} 个'
        lines.append(f'新增 Pin：{sample}')
    if removed:
        badges.append(f'-{len(removed)} Pin')
        sample = ', '.join(f'{p} ({old_pins[p]})' for p in removed[:6])
        if len(removed) > 6:
            sample += f' 等 {len(removed)} 个'
        lines.append(f'移除 Pin：{sample}')
    if dir_chg:
        badges.append(f'改向 {len(dir_chg)}')
        sample = ', '.join(f'{p} ({o}→{n})' for p, o, n in dir_chg[:5])
        if len(dir_chg) > 5:
            sample += f' 等 {len(dir_chg)} 个'
        lines.append(f'Pin 方向变化：{sample}')
    return badges, lines


def _build_lef_dimension(
    rev_cols: list[dict],
    lef_snaps: dict[str, dict[str, dict]],
    *,
    max_rows: int,
) -> dict:
    all_names = sorted({name for snap in lef_snaps.values() for name in snap})
    has_checked = any(c['checked'] for c in rev_cols)
    rows: list[dict] = []

    for name in all_names:
        cells: list[dict] = []
        prev_seen: dict | None = None
        seen_ever = False
        row_badges: list[str] = []
        row_has_change = False
        subtitle = ''

        for col in rev_cols:
            rev = col['revision']
            if not col['checked']:
                cells.append({
                    'revision': rev,
                    'status': 'UNCHECKED',
                    'primary': '尚未检查',
                    'secondary': '',
                    'badges': [],
                    'diff_lines': ['该有效版本尚未执行检查，暂无已保存的 LEF 解析事实。'],
                    'check_name': None,
                })
                continue
            cur = lef_snaps.get(rev, {}).get(name)
            if cur is not None:
                if not subtitle:
                    subtitle = cur.get('path') or ''
                primary = _fmt_size(cur.get('size_um'))
                sec = f"信号 {cur['sig_pins']}" + (f" · PG {cur['pg_pins']}" if cur['pg_pins'] else '')
                if not seen_ever:
                    is_first_checked = all(
                        (not c2['checked']) for c2 in rev_cols[:rev_cols.index(col)]
                    )
                    status = 'INITIAL' if is_first_checked else 'ADDED'
                    badges = [] if status == 'INITIAL' else ['新增']
                    diff_lines = (
                        [f'首次出现：{primary}（{sec}）']
                        if status == 'ADDED'
                        else [f'基线版本：{primary}（{sec}）']
                    )
                    if status == 'ADDED':
                        row_has_change = True
                        if '新增' not in row_badges:
                            row_badges.append('新增')
                elif prev_seen is None:
                    status = 'ADDED'
                    badges = ['重新出现']
                    diff_lines = [f'重新出现：{primary}（{sec}）']
                    row_has_change = True
                    if '重新出现' not in row_badges:
                        row_badges.append('重新出现')
                else:
                    badges = []
                    diff_lines = []
                    if prev_seen.get('size_um') != cur.get('size_um'):
                        badges.append('尺寸变')
                        diff_lines.append(
                            f"尺寸变化：{_fmt_size(prev_seen.get('size_um'))} → {primary}"
                        )
                    p_badges, p_lines = _diff_pin_maps(prev_seen.get('pin_map') or {}, cur.get('pin_map') or {})
                    badges.extend(p_badges)
                    diff_lines.extend(p_lines)
                    if prev_seen.get('pg_pins') != cur.get('pg_pins'):
                        badges.append('PG 变')
                        diff_lines.append(
                            f"PG Pin 数量：{prev_seen.get('pg_pins', 0)} → {cur.get('pg_pins', 0)}"
                        )
                    if badges:
                        status = 'CHANGED'
                        row_has_change = True
                        for b in badges:
                            if b not in row_badges:
                                row_badges.append(b)
                    else:
                        status = 'UNCHANGED'
                seen_ever = True
                prev_seen = cur
                cells.append({
                    'revision': rev,
                    'status': status,
                    'primary': primary,
                    'secondary': sec,
                    'badges': badges,
                    'diff_lines': diff_lines,
                    'check_name': col.get('check_name'),
                })
            else:
                if prev_seen is not None:
                    status = 'REMOVED'
                    row_has_change = True
                    if '已移除' not in row_badges:
                        row_badges.append('已移除')
                    cells.append({
                        'revision': rev,
                        'status': status,
                        'primary': '已移除',
                        'secondary': '',
                        'badges': ['已移除'],
                        'diff_lines': [f'Macro {name} 在 {rev} 中已移除（上一版为 {_fmt_size(prev_seen.get("size_um"))}）'],
                        'check_name': col.get('check_name'),
                    })
                    prev_seen = None
                else:
                    cells.append({
                        'revision': rev,
                        'status': 'ABSENT',
                        'primary': '—',
                        'secondary': '',
                        'badges': [],
                        'diff_lines': [],
                        'check_name': col.get('check_name'),
                    })

        rows.append({
            'id': name,
            'title': name,
            'subtitle': subtitle,
            'has_change': row_has_change,
            'change_badges': row_badges[:4],
            'cells': cells,
        })

    rows.sort(key=lambda r: (0 if r['has_change'] else 1, r['title'].casefold()))
    changed_count = sum(1 for r in rows if r['has_change'])
    total_count = len(rows)
    shown = rows[:max_rows]
    return {
        'key': 'lef_macros',
        'label': 'LEF Macro',
        'total_count': total_count,
        'displayed_count': len(shown),
        'changed_count': changed_count,
        'truncated': max(0, total_count - len(shown)),
        'default_changed_only': bool(total_count > 50 and changed_count > 0),
        'has_checked_rev': has_checked,
        'rows': shown,
    }


def _build_liberty_dimension(
    rev_cols: list[dict],
    lib_snaps: dict[str, dict[str, dict]],
    *,
    max_rows: int,
) -> dict:
    all_names = sorted({name for snap in lib_snaps.values() for name in snap})
    has_checked = any(c['checked'] for c in rev_cols)
    rows: list[dict] = []

    for name in all_names:
        cells: list[dict] = []
        prev_seen: dict | None = None
        seen_ever = False
        row_badges: list[str] = []
        row_has_change = False
        subtitle = ''

        for col in rev_cols:
            rev = col['revision']
            if not col['checked']:
                cells.append({
                    'revision': rev,
                    'status': 'UNCHECKED',
                    'primary': '尚未检查',
                    'secondary': '',
                    'badges': [],
                    'diff_lines': ['该有效版本尚未执行检查，暂无已保存的 Liberty 解析事实。'],
                    'check_name': None,
                })
                continue
            cur = lib_snaps.get(rev, {}).get(name)
            if cur is not None:
                if not subtitle:
                    subtitle = cur.get('sample_path') or ''
                volts = cur.get('voltages') or []
                volt_txt = ' / '.join(volts[:3]) + (f' +{len(volts) - 3}' if len(volts) > 3 else '') if volts else '电压未声明'
                primary = f"{cur['pin_count']} Pin"
                sec = volt_txt
                if not seen_ever:
                    is_first_checked = all(
                        (not c2['checked']) for c2 in rev_cols[:rev_cols.index(col)]
                    )
                    status = 'INITIAL' if is_first_checked else 'ADDED'
                    badges = [] if status == 'INITIAL' else ['新增']
                    diff_lines = (
                        [f'首次出现：{primary}，标称电压：{", ".join(volts) or "未声明"}']
                        if status == 'ADDED'
                        else [f'基线版本：{primary}，标称电压：{", ".join(volts) or "未声明"}']
                    )
                    if status == 'ADDED':
                        row_has_change = True
                        if '新增' not in row_badges:
                            row_badges.append('新增')
                elif prev_seen is None:
                    status = 'ADDED'
                    badges = ['重新出现']
                    diff_lines = [f'重新出现：{primary}，标称电压：{", ".join(volts) or "未声明"}']
                    row_has_change = True
                    if '重新出现' not in row_badges:
                        row_badges.append('重新出现')
                else:
                    badges = []
                    diff_lines = []
                    p_badges, p_lines = _diff_pin_maps(prev_seen.get('pin_map') or {}, cur.get('pin_map') or {})
                    badges.extend(p_badges)
                    diff_lines.extend(p_lines)
                    old_v = prev_seen.get('voltages') or []
                    new_v = volts
                    if old_v and new_v and old_v != new_v:
                        badges.append('电压变')
                        diff_lines.append(f"标称电压变化：{' / '.join(old_v)} → {' / '.join(new_v)}")
                    elif bool(old_v) != bool(new_v):
                        badges.append('电压变')
                        diff_lines.append(
                            f"标称电压变化：{' / '.join(old_v) or '未声明'} → {' / '.join(new_v) or '未声明'}"
                        )
                    if badges:
                        status = 'CHANGED'
                        row_has_change = True
                        for b in badges:
                            if b not in row_badges:
                                row_badges.append(b)
                    else:
                        status = 'UNCHANGED'
                seen_ever = True
                prev_seen = cur
                cells.append({
                    'revision': rev,
                    'status': status,
                    'primary': primary,
                    'secondary': sec,
                    'badges': badges,
                    'diff_lines': diff_lines,
                    'check_name': col.get('check_name'),
                })
            else:
                if prev_seen is not None:
                    status = 'REMOVED'
                    row_has_change = True
                    if '已移除' not in row_badges:
                        row_badges.append('已移除')
                    cells.append({
                        'revision': rev,
                        'status': status,
                        'primary': '已移除',
                        'secondary': '',
                        'badges': ['已移除'],
                        'diff_lines': [f'Liberty Cell {name} 在 {rev} 中已移除（上一版含 {prev_seen["pin_count"]} Pin）'],
                        'check_name': col.get('check_name'),
                    })
                    prev_seen = None
                else:
                    cells.append({
                        'revision': rev,
                        'status': 'ABSENT',
                        'primary': '—',
                        'secondary': '',
                        'badges': [],
                        'diff_lines': [],
                        'check_name': col.get('check_name'),
                    })

        rows.append({
            'id': name,
            'title': name,
            'subtitle': subtitle,
            'has_change': row_has_change,
            'change_badges': row_badges[:4],
            'cells': cells,
        })

    rows.sort(key=lambda r: (0 if r['has_change'] else 1, r['title'].casefold()))
    changed_count = sum(1 for r in rows if r['has_change'])
    total_count = len(rows)
    shown = rows[:max_rows]
    return {
        'key': 'liberty_cells',
        'label': 'Liberty Cell',
        'total_count': total_count,
        'displayed_count': len(shown),
        'changed_count': changed_count,
        'truncated': max(0, total_count - len(shown)),
        'default_changed_only': bool(total_count > 50 and changed_count > 0),
        'has_checked_rev': has_checked,
        'rows': shown,
    }


_PAIR_ZH = {
    'BOTH': 'LIB+DB',
    'LIB_ONLY': '仅 .lib',
    'DB_ONLY': '仅 .db',
}


def _build_pvt_dimension(
    rev_cols: list[dict],
    pvt_snaps: dict[str, dict[str, dict]],
    *,
    max_rows: int,
) -> dict:
    all_keys = sorted({k for snap in pvt_snaps.values() for k in snap})
    rows: list[dict] = []

    for key in all_keys:
        cells: list[dict] = []
        prev_seen: dict | None = None
        seen_ever = False
        row_badges: list[str] = []
        row_has_change = False
        title = key
        subtitle = ''

        for idx_c, col in enumerate(rev_cols):
            rev = col['revision']
            cur = pvt_snaps.get(rev, {}).get(key)
            if cur is not None:
                title = cur['title']
                if not subtitle:
                    subtitle = '' if cur.get('context') == '根目录' else str(cur.get('context') or '')
                ps = cur['pair_status']
                primary = _PAIR_ZH.get(ps, ps)
                sec = f"{cur['lib_count']} lib · {cur['db_count']} db"
                if not seen_ever:
                    status = 'INITIAL' if idx_c == 0 else 'ADDED'
                    badges = [] if status == 'INITIAL' else ['新增']
                    diff_lines = (
                        [f'新增 Corner：{title}（{primary}，{sec}）']
                        if status == 'ADDED'
                        else [f'基线 Corner：{title}（{primary}，{sec}）']
                    )
                    if status == 'ADDED':
                        row_has_change = True
                        if '新增' not in row_badges:
                            row_badges.append('新增')
                elif prev_seen is None:
                    status = 'ADDED'
                    badges = ['恢复']
                    diff_lines = [f'Corner 重新出现：{title}（{primary}）']
                    row_has_change = True
                    if '恢复' not in row_badges:
                        row_badges.append('恢复')
                else:
                    old_ps = prev_seen['pair_status']
                    if old_ps != ps:
                        if old_ps == 'BOTH' and ps != 'BOTH':
                            b_lbl = '配对退化'
                        elif old_ps != 'BOTH' and ps == 'BOTH':
                            b_lbl = '配对补齐'
                        else:
                            b_lbl = '视图切换'
                        status = 'CHANGED'
                        badges = [b_lbl]
                        diff_lines = [f'配对状态变化：{_PAIR_ZH.get(old_ps, old_ps)} → {primary}（{sec}）']
                        row_has_change = True
                        if b_lbl not in row_badges:
                            row_badges.append(b_lbl)
                    else:
                        status = 'UNCHANGED'
                        badges = []
                        diff_lines = []
                seen_ever = True
                prev_seen = cur
                cells.append({
                    'revision': rev,
                    'status': status,
                    'primary': primary,
                    'secondary': sec,
                    'badges': badges,
                    'diff_lines': diff_lines,
                    'check_name': col.get('check_name'),
                })
            else:
                if prev_seen is not None:
                    row_has_change = True
                    if '缺失' not in row_badges:
                        row_badges.append('缺失')
                    cells.append({
                        'revision': rev,
                        'status': 'REMOVED',
                        'primary': '缺失',
                        'secondary': '',
                        'badges': ['缺失'],
                        'diff_lines': [f'Corner {title} 在 {rev} 中缺失（上一版为 {_PAIR_ZH.get(prev_seen["pair_status"], "")}）'],
                        'check_name': col.get('check_name'),
                    })
                    prev_seen = None
                else:
                    cells.append({
                        'revision': rev,
                        'status': 'ABSENT',
                        'primary': '—',
                        'secondary': '',
                        'badges': [],
                        'diff_lines': [],
                        'check_name': col.get('check_name'),
                    })

        rows.append({
            'id': key,
            'title': title,
            'subtitle': subtitle,
            'has_change': row_has_change,
            'change_badges': row_badges[:4],
            'cells': cells,
        })

    rows.sort(key=lambda r: (0 if r['has_change'] else 1, r['title'].casefold()))
    changed_count = sum(1 for r in rows if r['has_change'])
    total_count = len(rows)
    shown = rows[:max_rows]
    return {
        'key': 'pvt_corners',
        'label': 'PVT / RC Corner',
        'total_count': total_count,
        'displayed_count': len(shown),
        'changed_count': changed_count,
        'truncated': max(0, total_count - len(shown)),
        'default_changed_only': bool(total_count > 50 and changed_count > 0),
        'has_checked_rev': True,
        'rows': shown,
    }


def build_evolution_matrix(
    work,
    vendor: str,
    library: str,
    *,
    business_ip=None,
    raw_index: dict | None = None,
    timeline_model: dict | None = None,
    max_rows: int = 200,
) -> dict:
    """Build cross-revision LEF Macro / Liberty Cell / PVT-RC Corner evolution matrix solely from saved artifacts."""
    root = Path(work).resolve()
    folder = library_folder(root, vendor, library)
    ip = _norm_business_ip(business_ip)

    if raw_index is None:
        raw_index = PathDataQuery(root).index(vendor, library)
    if ip is not None:
        if raw_index.get('business_ip') == ip:
            index = raw_index
        else:
            index, _, _ = build_track_index_view(folder, vendor, library, raw_index, ip)
    else:
        index = raw_index

    if timeline_model is None:
        from .timeline_model import build_timeline_model
        timeline_model = build_timeline_model(root, vendor, library, business_ip=ip, raw_index=index)

    columns = list((timeline_model or {}).get('columns') or ())
    if not columns:
        return {
            'has_data': False,
            'revisions': [],
            'dimensions': {},
            'default_dimension': 'lef_macros',
        }

    rev_cols = [
        {
            'seq': c['seq'],
            'revision': c['revision'],
            'header': c['header'],
            'source_version': c.get('source_version') or '—',
            'is_accepted': bool(c.get('is_accepted')),
            'checked': bool(c.get('checked')),
            'check_name': c.get('check_name'),
        }
        for c in columns
    ]
    rev_set = {c['revision'] for c in rev_cols}

    # Gather timing members (LIBERTY / DB) per effective revision from saved file_index
    timing_by_rev: dict[str, list[dict]] = {r: [] for r in rev_set}
    for view_name in ('LIBERTY', 'DB'):
        group = (index.get('views') or {}).get(view_name) or {}
        for rel_path, row in group.items():
            for entry in row.get('effective') or ():
                er = entry.get('revision')
                if er in timing_by_rev:
                    timing_by_rev[er].append({
                        'view': view_name,
                        'path': rel_path,
                        'version': entry.get('version') or '',
                    })

    custom_rules = effective_pvt_rc_custom_rules(root, vendor, library)
    pool_cache: dict[str, dict] = {}
    lef_snaps: dict[str, dict[str, dict]] = {}
    lib_snaps: dict[str, dict[str, dict]] = {}
    pvt_snaps: dict[str, dict[str, dict]] = {}

    for col in rev_cols:
        rev = col['revision']
        check_name = col.get('check_name')
        lef_facts: dict[tuple[str, str], dict] = {}
        lib_facts: dict[tuple[str, str], dict] = {}
        if col['checked'] and check_name:
            lef_facts, lib_facts = _load_revision_facts(folder, check_name, pool_cache)
        lef_snaps[rev] = _extract_lef_snapshot(lef_facts)
        lib_snaps[rev] = _extract_liberty_snapshot(lib_facts, custom_rules=custom_rules)
        pvt_snaps[rev] = _extract_pvt_snapshot(timing_by_rev.get(rev, []), lib_facts, custom_rules=custom_rules)

    dim_lef = _build_lef_dimension(rev_cols, lef_snaps, max_rows=max_rows)
    dim_lib = _build_liberty_dimension(rev_cols, lib_snaps, max_rows=max_rows)
    dim_pvt = _build_pvt_dimension(rev_cols, pvt_snaps, max_rows=max_rows)

    if dim_lef['total_count'] > 0:
        default_dim = 'lef_macros'
    elif dim_lib['total_count'] > 0:
        default_dim = 'liberty_cells'
    elif dim_pvt['total_count'] > 0:
        default_dim = 'pvt_corners'
    else:
        default_dim = 'lef_macros'

    has_data = bool(dim_lef['total_count'] or dim_lib['total_count'] or dim_pvt['total_count'])
    return {
        'has_data': has_data,
        'revisions': rev_cols,
        'dimensions': {
            'lef_macros': dim_lef,
            'liberty_cells': dim_lib,
            'pvt_corners': dim_pvt,
        },
        'default_dimension': default_dim,
    }


def evolution_matrix_excel_rows(matrix: dict) -> list[list[str]]:
    """Flatten evolution matrix into concise rows for Excel `03-Macro与Corner演进` sheet."""
    if not matrix or not matrix.get('has_data'):
        return []
    dims = matrix.get('dimensions') or {}
    out: list[list[str]] = []
    for dim_key in ('lef_macros', 'liberty_cells', 'pvt_corners'):
        dim = dims.get(dim_key)
        if not dim:
            continue
        label = dim.get('label') or dim_key
        for row in dim.get('rows') or ():
            summary = ' / '.join(row.get('change_badges') or ()) if row.get('has_change') else '跨版无变化'
            cell_texts: list[str] = []
            for cell in row.get('cells') or ():
                txt = cell.get('primary') or '—'
                sec = cell.get('secondary') or ''
                badges = cell.get('badges') or []
                if sec:
                    txt += f'\n{sec}'
                if badges:
                    txt += f"\n[{' / '.join(badges)}]"
                cell_texts.append(txt)
            out.append([
                label,
                row.get('title') or '',
                row.get('subtitle') or '—',
                summary,
                *cell_texts,
            ])
    return out
