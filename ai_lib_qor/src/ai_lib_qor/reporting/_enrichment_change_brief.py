"""Macro physical/interface summary and 3-question Version Change Brief builders."""
from __future__ import annotations

from collections import OrderedDict
import json
from pathlib import Path

from ai_lib_qor.checks.path_plugins import (
    diff_type_css_class,
    diff_type_label,
    get_plugin_meta,
    plugins_by_excel_diff_mode,
)


def _resolve_fact_payload(folder: Path, report: dict, ref: str, hydrated_facts: dict | None, pool_cache: dict):
    """Load one FileFacts payload from hydrated_facts, embedded facts_evidence, or content-addressed pool."""
    if not ref:
        return None
    rname = Path(str(ref)).name
    if isinstance(hydrated_facts, dict):
        hit = hydrated_facts.get(ref) or hydrated_facts.get(rname)
        if isinstance(hit, dict) and isinstance(hit.get('objects'), dict):
            return hit
    facts_ev = report.get('facts_evidence') if isinstance(report.get('facts_evidence'), dict) else {}
    ev = facts_ev.get(ref) or facts_ev.get(rname)
    if isinstance(ev, dict):
        if isinstance(ev.get('objects'), dict):
            return ev
        if ev.get('storage') == 'CONTENT_ADDRESSED_POOL' and isinstance(ev.get('pool_file'), str):
            pool_rel = ev['pool_file']
            if pool_rel not in pool_cache:
                from ai_lib_qor.application.facts_pool import read_pool
                try:
                    pool_cache[pool_rel] = read_pool(folder, pool_rel)
                except (OSError, ValueError):
                    pool_cache[pool_rel] = None
            return pool_cache[pool_rel]
    # Legacy standalone facts file fallback (only inside library folder)
    for cand in (folder / 'log' / rname, folder / rname):
        if cand.is_file() and not cand.is_symlink():
            try:
                obj = json.loads(cand.read_text(encoding='utf-8'))
                if isinstance(obj, dict) and isinstance(obj.get('objects'), dict):
                    return obj
            except (OSError, ValueError):
                pass
    return None


def build_macro_summary_for_check(
    folder: Path | str,
    report: dict,
    *,
    file_rows: list[dict] | None = None,
    pvt_inventory: dict | None = None,
    hydrated_facts: dict | None = None,
    max_lef_files: int = 24,
    max_lib_files: int = 12,
    max_verilog_files: int = 12,
    max_macros: int = 80,
) -> dict:
    """Aggregate bounded Macro physical & interface summary purely from persisted FileFacts (zero RAW scan)."""
    root = Path(folder)
    files = list(report.get('files') or ())
    pool_cache: dict = {}

    lef_files = [f for f in files if isinstance(f, dict) and str(f.get('view') or '').upper() == 'LEF' and f.get('status') == 'PARSED' and f.get('facts')]
    lib_files = [f for f in files if isinstance(f, dict) and str(f.get('view') or '').upper() == 'LIBERTY' and f.get('status') == 'PARSED' and f.get('facts')]
    v_files = [f for f in files if isinstance(f, dict) and str(f.get('view') or '').upper() == 'VERILOG' and f.get('status') == 'PARSED' and f.get('facts')]

    manifest_views = {
        str(r.get('view') or '').upper()
        for r in (file_rows if file_rows is not None else files)
        if isinstance(r, dict) and r.get('view')
    }

    macros: OrderedDict[str, dict] = OrderedDict()

    def _ensure_macro(name: str) -> dict:
        m = macros.get(name)
        if m is None:
            m = {
                'name': name,
                'width_um': None,
                'height_um': None,
                'area_um2': None,
                'sig_in': 0,
                'sig_out': 0,
                'sig_inout': 0,
                'sig_other': 0,
                'sig_total': 0,
                'pg_pins': set(),
                'views': set(),
                'has_lef': False,
                'has_lib': False,
                'has_verilog': False,
                'lef_path': '',
                'fact_ref': None,
                'lib_pin_count': None,
                'lib_internal_count': 0,
            }
            macros[name] = m
        return m

    lef_read = 0
    for finfo in lef_files[:max_lef_files]:
        payload = _resolve_fact_payload(root, report, finfo.get('facts'), hydrated_facts, pool_cache)
        if not isinstance(payload, dict):
            continue
        lef_read += 1
        ref_name = Path(str(finfo.get('facts'))).name
        rel_path = str(finfo.get('path') or '')
        for mac in (payload.get('objects') or {}).get('macros') or ():
            if not isinstance(mac, dict) or not mac.get('name'):
                continue
            row = _ensure_macro(str(mac['name']))
            row['has_lef'] = True
            row['views'].add('LEF')
            if not row['lef_path']:
                row['lef_path'] = rel_path
            if not row['fact_ref']:
                row['fact_ref'] = ref_name
            size = mac.get('size_um')
            if isinstance(size, (list, tuple)) and len(size) == 2 and row['width_um'] is None:
                try:
                    w = round(float(size[0]), 4)
                    h = round(float(size[1]), 4)
                    row['width_um'] = w
                    row['height_um'] = h
                    row['area_um2'] = round(w * h, 4)
                except (TypeError, ValueError):
                    pass
            if row['sig_total'] == 0 and not row['pg_pins']:
                for pin in mac.get('pins') or ():
                    if not isinstance(pin, dict):
                        continue
                    pname = str(pin.get('name') or '')
                    use = str(pin.get('use') or 'SIGNAL').upper()
                    direction = str(pin.get('direction') or '').upper()
                    if use in ('POWER', 'GROUND'):
                        if pname:
                            row['pg_pins'].add(pname)
                    else:
                        row['sig_total'] += 1
                        if direction == 'INPUT':
                            row['sig_in'] += 1
                        elif direction == 'OUTPUT':
                            row['sig_out'] += 1
                        elif direction == 'INOUT':
                            row['sig_inout'] += 1
                        else:
                            row['sig_other'] += 1

    lib_read = 0
    for finfo in lib_files[:max_lib_files]:
        payload = _resolve_fact_payload(root, report, finfo.get('facts'), hydrated_facts, pool_cache)
        if not isinstance(payload, dict):
            continue
        lib_read += 1
        ref_name = Path(str(finfo.get('facts'))).name
        for cell in (payload.get('objects') or {}).get('cells') or ():
            if not isinstance(cell, dict) or not cell.get('name'):
                continue
            cname = str(cell['name'])
            row = _ensure_macro(cname)
            row['has_lib'] = True
            row['views'].add('LIBERTY')
            if not row['fact_ref']:
                row['fact_ref'] = ref_name
            pins = cell.get('pins') or []
            sig_lib_pins = []
            internal_lib_cnt = 0
            for pin in pins:
                if not isinstance(pin, dict):
                    continue
                direction = str(pin.get('direction') or '').strip().upper()
                if direction == 'INTERNAL':
                    internal_lib_cnt += 1
                    continue
                if direction == 'OUTPUT TRISTATE':
                    direction = 'OUTPUT'
                sig_lib_pins.append(direction)
            if row['lib_pin_count'] is None:
                row['lib_pin_count'] = len(sig_lib_pins)
                row['lib_internal_count'] = internal_lib_cnt
            if not row['has_lef'] and row['sig_total'] == 0:
                for direction in sig_lib_pins:
                    row['sig_total'] += 1
                    if direction == 'INPUT':
                        row['sig_in'] += 1
                    elif direction == 'OUTPUT':
                        row['sig_out'] += 1
                    elif direction == 'INOUT':
                        row['sig_inout'] += 1
                    else:
                        row['sig_other'] += 1

    for finfo in v_files[:max_verilog_files]:
        payload = _resolve_fact_payload(root, report, finfo.get('facts'), hydrated_facts, pool_cache)
        if not isinstance(payload, dict):
            continue
        for mod in (payload.get('objects') or {}).get('modules') or ():
            if not isinstance(mod, dict) or not mod.get('name'):
                continue
            mname = str(mod['name'])
            if mname in macros:
                macros[mname]['has_verilog'] = True
                macros[mname]['views'].add('VERILOG')

    all_rows = list(macros.values())
    all_rows.sort(key=lambda r: (0 if r['has_lef'] else 1, -(r['area_um2'] or -1.0), r['name'].casefold()))

    with_lef = sum(1 for r in all_rows if r['width_um'] is not None and r['height_um'] is not None)
    missing_phys = len(all_rows) - with_lef
    total_area = sum(r['area_um2'] for r in all_rows if r['area_um2'] is not None)
    lib_matched_cnt = sum(1 for r in all_rows if r['has_lib'])
    pvt_corners = None
    if isinstance(pvt_inventory, dict):
        ps = pvt_inventory.get('summary') or {}
        if ps.get('total_corners') is not None:
            pvt_corners = int(ps.get('total_corners') or 0)

    out_rows = []
    for r in all_rows[:max_macros]:
        pg_sorted = sorted(r['pg_pins'])
        lib_matched = True if r['has_lib'] else (False if lib_read > 0 else None)
        out_rows.append({
            'name': r['name'],
            'width_um': r['width_um'],
            'height_um': r['height_um'],
            'area_um2': r['area_um2'],
            'sig_total': r['sig_total'],
            'sig_in': r['sig_in'],
            'sig_out': r['sig_out'],
            'sig_inout': r['sig_inout'],
            'sig_other': r['sig_other'],
            'pg_pins': pg_sorted,
            'views': sorted(r['views']),
            'lib_matched': lib_matched,
            'lib_pin_count': r['lib_pin_count'],
            'lib_internal_count': r['lib_internal_count'],
            'lef_path': r['lef_path'],
            'fact_ref': r['fact_ref'],
        })

    return {
        'has_macros': bool(out_rows),
        'summary': {
            'macro_count': len(all_rows),
            'shown_count': len(out_rows),
            'truncated': len(all_rows) > len(out_rows),
            'with_lef_count': with_lef,
            'missing_phys_count': missing_phys,
            'total_area_um2': round(total_area, 4) if with_lef > 0 else None,
            'lib_matched_count': lib_matched_cnt,
            'lef_files_parsed': lef_read,
            'lib_files_parsed': lib_read,
            'manifest_views': sorted(manifest_views),
            'pvt_corner_count': pvt_corners,
        },
        'rows': out_rows,
        'source_note': '聚合自本版已解析 LEF / Liberty / Verilog 缓存，零 RAW 扫描',
    }


def _fmt_change_val(val, *, attr: str = '', unit: str | None = None) -> str:
    """Format object diff values cleanly for chip engineers (e.g. [142.4, 96.8] um -> '142.4 × 96.8 µm')."""
    if attr.upper() == 'PRESENCE':
        if val is True or str(val).lower() == 'true':
            return '存在'
        if val is False or str(val).lower() == 'false':
            return '无'
    if isinstance(val, (list, tuple)):
        if len(val) == 2 and all(isinstance(x, (int, float)) for x in val):
            u_txt = f' {unit}' if unit else ''
            return f'{val[0]} × {val[1]}{u_txt}'
        return ', '.join(str(x) for x in val)
    if val is None or val == '':
        return '—'
    u_txt = f' {unit}' if (unit and str(val) not in ('无', '存在', '缺失', '—')) else ''
    return f'{val}{u_txt}'


def _humanize_attr(obj_type: str, attr: str, old_val, new_val, *, rule_id: str = '') -> tuple[str, str]:
    """Return `(change_label_zh, tag_cls)` for an object-level content change."""
    a = str(attr or '').upper()
    ot = str(obj_type or '').upper()
    if a == 'SIZE':
        return '尺寸变更 (SIZE)', 'tag-partial'
    if a == 'PRESENCE':
        if new_val is True or str(new_val).lower() == 'true':
            return ('新增引脚' if ot == 'PIN' else '新增对象'), 'tag-new'
        return ('移除引脚' if ot == 'PIN' else '移除对象'), 'tag-failed'
    if a == 'DIRECTION':
        return '引脚方向变更', 'tag-failed'
    if a == 'USE':
        return '引脚用途变更', 'tag-partial'
    if a:
        lbl = diff_type_label(a, fallback=attr or '属性变更', rule_id=rule_id)
        if lbl != a:
            return lbl, diff_type_css_class(a, rule_id=rule_id)
    return attr or '属性变更', 'tag-updated'


def build_version_change_brief(
    report: dict,
    *,
    file_rows: list[dict] | None = None,
    checks: list[dict] | None = None,
    source_version: str = '',
    max_content_rows: int = 30,
    max_compared_rows: int = 24,
) -> dict:
    """Build a unified, designer-first answer to the 3 core questions for any CheckResult:

    1. What changed in this version (new / updated / removed files vs inherited)?
    2. Which previous files were compared against (`baseline_version -> version`, diff vs identical)?
    3. What exact content inside files changed (Macro SIZE, Pin add/remove/direction, Liberty Cell/Pin, PVT/RC Corner)?

    Zero RAW disk scanning and zero `read_pool` calls; strictly aggregates saved CheckResult fields.
    """
    rows = list(file_rows or ())
    baseline = report.get('baseline')
    has_baseline = bool(baseline)
    src_ver = str(source_version or '').strip()

    # Map (view, path) -> file_row metadata (compare links, target/baseline version, source status)
    row_by_key: dict[tuple[str, str], dict] = {}
    for r in rows:
        vk = str(r.get('view') or '').upper()
        pk = str(r.get('path') or '')
        if vk and pk:
            row_by_key[(vk, pk)] = r

    # Identify files actually delivered in THIS raw package (when source_version is known)
    if src_ver:
        this_drop_rows = [r for r in rows if str(r.get('target_version') or '') == src_ver and r.get('source_status') != 'REMOVED']
    else:
        this_drop_rows = [r for r in rows if r.get('source_status') in ('NEW', 'UPDATED')]
    removed_rows = [r for r in rows if r.get('source_status') == 'REMOVED']
    inherited_count = max(0, len(rows) - len(this_drop_rows) - len(removed_rows))
    this_drop_keys = {(str(r.get('view') or '').upper(), str(r.get('path') or '')) for r in this_drop_rows}

    # 1) Collect unified object-level content changes across LEF + Liberty + PVT/RC + Verilog/CDL
    content_changes: list[dict] = []
    change_count_by_file: dict[tuple[str, str], int] = {}

    # 1a. Structured `report['changes']` (e.g. LEF macro/pin changes)
    _changes_plugins = sorted(plugins_by_excel_diff_mode('changes'))
    _default_changes_plugin = _changes_plugins[0] if _changes_plugins else 'CHANGE_DIFF'
    for ch in report.get('changes') or ():
        if not isinstance(ch, dict):
            continue
        v = str(ch.get('view') or '').upper()
        p = str(ch.get('path') or '')
        fr = row_by_key.get((v, p)) or {}
        bver = str(ch.get('baseline_version') or fr.get('baseline_version') or '')
        tver = str(ch.get('version') or fr.get('target_version') or '')
        ot = str(ch.get('object_type') or '')
        oname = str(ch.get('object_name') or '')
        attr = str(ch.get('attribute') or '')
        unit = ch.get('unit')
        lbl_zh, lbl_cls = _humanize_attr(ot, attr, ch.get('old_value'), ch.get('new_value'), rule_id=_default_changes_plugin)
        is_curr = (v, p) in this_drop_keys or (bool(src_ver) and tver == src_ver)
        refs = ch.get('facts_refs') or []
        cmp_old = fr.get('compare_old') or (Path(refs[0]).name if len(refs) == 2 else None)
        cmp_new = fr.get('compare_new') or (Path(refs[1]).name if len(refs) == 2 else None)
        change_count_by_file[(v, p)] = change_count_by_file.get((v, p), 0) + 1
        content_changes.append({
            'view': v,
            'path': p,
            'baseline_version': bver,
            'target_version': tver,
            'baseline_raw_path': str(fr.get('baseline_raw_path') or ''),
            'target_raw_path': str(fr.get('target_raw_path') or ''),
            'object_type': ot,
            'object_name': oname,
            'change_label': lbl_zh,
            'change_cls': lbl_cls,
            'old_text': _fmt_change_val(ch.get('old_value'), attr=attr, unit=unit),
            'new_text': _fmt_change_val(ch.get('new_value'), attr=attr, unit=unit),
            'is_current_drop': is_curr,
            'compare_old': cmp_old,
            'compare_new': cmp_new,
            'source_plugin': _default_changes_plugin,
        })

    # 1b. Declarative `surface_in_change_brief=True` plugin findings from `checks`
    for c in (checks if checks is not None else (report.get('checks') or ())):
        if not isinstance(c, dict):
            continue
        cid = str(c.get('check_id') or '')
        pmeta = get_plugin_meta(cid)
        if not pmeta.get('surface_in_change_brief'):
            continue
        default_view = str(pmeta.get('change_brief_default_view') or '').upper()
        always_curr = bool(pmeta.get('change_brief_always_current', False))
        for f in c.get('findings') or ():
            if not isinstance(f, dict):
                continue
            v = str(f.get('view') or default_view).upper()
            p = str(f.get('path') or '')
            fr = row_by_key.get((v, p)) or {}
            bver = str(fr.get('baseline_version') or '')
            tver = str(fr.get('target_version') or '')
            det = str(f.get('detail') or '')
            if (not bver or not tver) and '→' in det:
                head = det.split('：', 1)[0]
                if '→' in head:
                    parts = [x.strip() for x in head.split('→', 1)]
                    if len(parts) == 2:
                        bver = bver or parts[0]
                        tver = tver or parts[1]
            ot = str(f.get('object_type') or '')
            oname = str(f.get('object_name') or '')
            dtype = str(f.get('diff_type') or '')
            lbl_zh, lbl_cls = _humanize_attr(ot, dtype, f.get('old_value'), f.get('new_value'), rule_id=cid)
            is_curr = (v, p) in this_drop_keys or (bool(src_ver) and tver == src_ver) or always_curr
            if p:
                change_count_by_file[(v, p)] = change_count_by_file.get((v, p), 0) + 1
            content_changes.append({
                'view': v,
                'path': p,
                'baseline_version': bver,
                'target_version': tver,
                'baseline_raw_path': str(fr.get('baseline_raw_path') or ''),
                'target_raw_path': str(fr.get('target_raw_path') or ''),
                'object_type': ot,
                'object_name': oname,
                'change_label': lbl_zh,
                'change_cls': lbl_cls,
                'old_text': _fmt_change_val(f.get('old_value')),
                'new_text': _fmt_change_val(f.get('new_value')),
                'is_current_drop': is_curr,
                'compare_old': fr.get('compare_old'),
                'compare_new': fr.get('compare_new'),
                'source_plugin': cid,
            })

    # 1c. Verilog / CDL / Netlist partial_comparisons with differences (skip LIBERTY already unpacked above)
    for pc in report.get('partial_comparisons') or ():
        if not isinstance(pc, dict):
            continue
        v = str(pc.get('view') or '').upper()
        if v == 'LIBERTY':
            continue
        diffs = pc.get('differences')
        if not diffs:
            continue
        p = str(pc.get('path') or '')
        fr = row_by_key.get((v, p)) or {}
        bver = str(pc.get('baseline_version') or fr.get('baseline_version') or '')
        tver = str(pc.get('version') or fr.get('target_version') or '')
        is_curr = (v, p) in this_drop_keys or (bool(src_ver) and tver == src_ver)
        change_count_by_file[(v, p)] = change_count_by_file.get((v, p), 0) + 1
        diff_txt = json.dumps(diffs, ensure_ascii=False) if isinstance(diffs, (dict, list)) else str(diffs)
        content_changes.append({
            'view': v,
            'path': p,
            'baseline_version': bver,
            'target_version': tver,
            'baseline_raw_path': str(fr.get('baseline_raw_path') or ''),
            'target_raw_path': str(fr.get('target_raw_path') or ''),
            'object_type': 'INTERFACE',
            'object_name': Path(p).name if p else v,
            'change_label': '接口差异 (部分解析)',
            'change_cls': 'tag-partial',
            'old_text': '基线接口',
            'new_text': diff_txt[:140],
            'is_current_drop': is_curr,
            'compare_old': fr.get('compare_old'),
            'compare_new': fr.get('compare_new'),
            'source_plugin': 'PARTIAL_DIFF',
        })

    # Sort content changes: current drop first, then LEF/Macro/Pin/Liberty, then name
    view_order = {'LEF': 0, 'LIBERTY': 1, 'VERILOG': 2, 'CDL': 3, 'SPICE': 4, 'DB': 5}
    content_changes.sort(key=lambda x: (
        0 if x['is_current_drop'] else 1,
        view_order.get(x['view'], 9),
        x['path'].casefold(),
        x['object_name'].casefold(),
    ))

    # 2) Collect compared-files table (explicitly answering "对比了之前的哪些文件？")
    compared_files: list[dict] = []
    seen_cmp_keys: set[tuple[str, str]] = set()

    def _add_compared(v: str, p: str, bver: str, tver: str, status_code: str, status_zh: str, status_cls: str, note: str = '', refs=None):
        key = (v, p)
        if key in seen_cmp_keys:
            return
        seen_cmp_keys.add(key)
        fr = row_by_key.get(key) or {}
        is_curr = key in this_drop_keys or (bool(src_ver) and tver == src_ver) or status_code == 'REMOVED'
        cmp_old = fr.get('compare_old') or (Path(refs[0]).name if refs and len(refs) == 2 else None)
        cmp_new = fr.get('compare_new') or (Path(refs[1]).name if refs and len(refs) == 2 else None)
        if cmp_old and cmp_new and cmp_old == cmp_new:
            cmp_old = cmp_new = None
        compared_files.append({
            'view': v,
            'path': p,
            'baseline_version': bver,
            'target_version': tver,
            'baseline_raw_path': str(fr.get('baseline_raw_path') or ''),
            'target_raw_path': str(fr.get('target_raw_path') or ''),
            'status_code': status_code,
            'status_zh': status_zh,
            'status_cls': status_cls,
            'change_count': change_count_by_file.get(key, 0),
            'note': note,
            'is_current_drop': is_curr,
            'fact_ref': fr.get('fact_ref'),
            'compare_old': cmp_old,
            'compare_new': cmp_new,
        })

    # 2a. Full structural comparisons (LEF, etc.)
    for cmp in report.get('comparisons') or ():
        if not isinstance(cmp, dict):
            continue
        v = str(cmp.get('view') or '').upper()
        p = str(cmp.get('path') or '')
        bver = str(cmp.get('baseline_version') or '')
        tver = str(cmp.get('version') or '')
        bpath = str(cmp.get('baseline_path') or '')
        relocated = bool(bpath and bpath != p)
        cst = str(cmp.get('content_status') or '')
        if bver and bver == tver and not relocated and cst != 'CURRENT_CONTENT_DIFF':
            continue
        cnt = change_count_by_file.get((v, p), 0)
        if cst == 'CURRENT_CONTENT_DIFF':
            _add_compared(v, p, bver, tver, 'DIFF', f'内容有变（{cnt} 项）' if cnt else '内容有变', 'tag-partial', refs=cmp.get('facts_refs'))
        else:
            lbl = '换目录搬家但内容一致' if relocated else '版本更新但内容一致'
            _add_compared(v, p, bver, tver, 'MATCH', lbl, 'tag-new', refs=cmp.get('facts_refs'))

    # 2b. Partial structural comparisons (Liberty interface, Verilog, CDL)
    for pc in report.get('partial_comparisons') or ():
        if not isinstance(pc, dict):
            continue
        v = str(pc.get('view') or '').upper()
        p = str(pc.get('path') or '')
        bver = str(pc.get('baseline_version') or '')
        tver = str(pc.get('version') or '')
        bpath = str(pc.get('baseline_path') or '')
        relocated = bool(bpath and bpath != p)
        has_diff = bool(pc.get('differences'))
        if bver and bver == tver and not relocated and not has_diff:
            continue
        cnt = change_count_by_file.get((v, p), 0)
        note = str(pc.get('note') or '')
        if has_diff:
            _add_compared(v, p, bver, tver, 'PARTIAL_DIFF', f'接口有变（{cnt} 项）' if cnt else '接口有变', 'tag-partial', note=note, refs=pc.get('facts_refs'))
        else:
            st_zh = '仅时序/注释变化（接口一致）' if (v == 'LIBERTY' and bver != tver) else '接口一致'
            _add_compared(v, p, bver, tver, 'PARTIAL_MATCH', st_zh, 'tag-inherited', note=note, refs=pc.get('facts_refs'))

    # 2c. Files delivered in THIS package (or removed) that had no parser comparison (e.g. .db, .gds, .txt, new files)
    for r in this_drop_rows:
        v = str(r.get('view') or '').upper()
        p = str(r.get('path') or '')
        if (v, p) in seen_cmp_keys:
            continue
        bver = str(r.get('baseline_version') or '')
        tver = str(r.get('target_version') or '')
        if bver and bver != tver:
            _add_compared(v, p, bver, tver, 'SOURCE_UPDATED', '来源已更新（未做内容解析）', 'tag-updated', note=str(r.get('parse_note') or ''))
        else:
            _add_compared(v, p, '', tver, 'NEW_FILE', '本版新增（无旧版对照）', 'tag-new', note=str(r.get('parse_note') or ''))
    for r in removed_rows:
        v = str(r.get('view') or '').upper()
        p = str(r.get('path') or '')
        if (v, p) in seen_cmp_keys:
            continue
        _add_compared(v, p, str(r.get('baseline_version') or ''), '', 'REMOVED', '本版已移除', 'tag-failed')

    status_rank = {'DIFF': 0, 'PARTIAL_DIFF': 1, 'REMOVED': 2, 'NEW_FILE': 3, 'SOURCE_UPDATED': 4, 'MATCH': 5, 'PARTIAL_MATCH': 6}
    compared_files.sort(key=lambda x: (
        0 if x['is_current_drop'] else 1,
        status_rank.get(x['status_code'], 9),
        view_order.get(x['view'], 9),
        x['path'].casefold(),
    ))

    # Summary counters
    macro_size_cnt = sum(1 for x in content_changes if x['object_type'] == 'MACRO')
    pin_cnt = sum(1 for x in content_changes if x['object_type'] == 'PIN')
    cell_cnt = sum(1 for x in content_changes if x['object_type'] == 'CELL')
    corner_cnt = sum(1 for x in content_changes if x['object_type'] == 'PVT_RC_CORNER')
    compared_diff_cnt = sum(1 for x in compared_files if x['status_code'] in ('DIFF', 'PARTIAL_DIFF'))
    compared_match_cnt = sum(1 for x in compared_files if x['status_code'] in ('MATCH', 'PARTIAL_MATCH'))
    compared_pair_cnt = sum(1 for x in compared_files if x['baseline_version'])

    return {
        'has_baseline': has_baseline,
        'source_version': src_ver,
        'revision': str(report.get('revision') or ''),
        'baseline': str(baseline or ''),
        'counts': {
            'this_drop_files': len(this_drop_rows),
            'removed_files': len(removed_rows),
            'inherited_files': inherited_count,
            'total_files': len(rows),
            'compared_pairs': compared_pair_cnt,
            'compared_diff': compared_diff_cnt,
            'compared_match': compared_match_cnt,
            'content_changes_total': len(content_changes),
            'current_drop_changes': sum(1 for x in content_changes if x['is_current_drop']),
            'macro_changes': macro_size_cnt,
            'pin_changes': pin_cnt,
            'cell_changes': cell_cnt,
            'corner_changes': corner_cnt,
        },
        'content_changes': content_changes[:max_content_rows],
        'content_changes_truncated': len(content_changes) > max_content_rows,
        'compared_files': compared_files[:max_compared_rows],
        'compared_files_truncated': len(compared_files) > max_compared_rows,
    }
