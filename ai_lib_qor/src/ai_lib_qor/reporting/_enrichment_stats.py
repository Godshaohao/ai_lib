"""MECE parse coverage stats, substantive change stats, and designer blocker summarization."""
from __future__ import annotations

from collections import OrderedDict
from pathlib import Path

from ai_lib_qor.checks.path_plugins import get_plugin_meta, is_hint_diff_type
from ._enrichment_labels import build_root_cause_summary


_VIEW_SHORT_EXT = {
    'DB': '.db',
    'GDS': '.gds',
    'OASIS': '.oas',
    'NDM': '.ndm',
    'VERILOG': '.v',
    'CDL': '.cdl',
    'SPICE': '.spi',
    'LIBERTY': '.lib',
    'LEF': '.lef',
    'DOC': '文档',
    'OTHER': '其他',
}


def compute_parse_coverage_stats(report: dict) -> dict:
    """Four-state MECE parse coverage conservation: parsed + failed + policy_skipped + non_parseable == total."""
    files = list(report.get('files') or ())
    tooling = report.get('tooling') if isinstance(report.get('tooling'), dict) else {}
    skipped_views = {str(v).upper() for v in (tooling.get('skipped_views') or ()) if v}
    lf = tooling.get('liberty_filter') if isinstance(tooling.get('liberty_filter'), dict) else {}
    lf_applied = bool(lf.get('applied'))

    parsed = failed = policy_skipped = non_parseable = 0
    skip_by_view: OrderedDict[str, int] = OrderedDict()
    nonparse_by_view: OrderedDict[str, int] = OrderedDict()

    for f in files:
        if not isinstance(f, dict):
            continue
        st = str(f.get('status') or '')
        vw = str(f.get('view') or 'OTHER').upper()
        if st == 'PARSED':
            parsed += 1
        elif st == 'FAILED':
            failed += 1
        else:
            reason = f.get('not_checked_reason')
            if not reason:
                note_s = str(f.get('note') or '')
                if vw in skipped_views or 'skip_parse_views' in note_s:
                    reason = 'SKIPPED_VIEW'
                elif (vw == 'LIBERTY' and lf_applied) or 'liberty_parse_filter' in note_s:
                    reason = 'LIBERTY_SAMPLED_OUT'
                else:
                    reason = 'NON_PARSEABLE'
            if reason in ('SKIPPED_VIEW', 'LIBERTY_SAMPLED_OUT'):
                policy_skipped += 1
                skip_by_view[vw] = skip_by_view.get(vw, 0) + 1
            else:
                non_parseable += 1
                nonparse_by_view[vw] = nonparse_by_view.get(vw, 0) + 1

    total = parsed + failed + policy_skipped + non_parseable
    active_parseable = parsed + failed
    active_pct = round(parsed * 100.0 / active_parseable, 1) if active_parseable > 0 else None
    excluded_total = policy_skipped + non_parseable

    parts: list[str] = []
    for vw, cnt in nonparse_by_view.items():
        lbl = _VIEW_SHORT_EXT.get(vw, vw)
        parts.append(f'{cnt}{lbl}')
    for vw, cnt in skip_by_view.items():
        lbl = _VIEW_SHORT_EXT.get(vw, vw)
        suffix = '抽样跳过' if vw == 'LIBERTY' else '跳过'
        parts.append(f'{cnt}{lbl}{suffix}')
    breakdown_zh = ' / '.join(parts)

    return {
        'total': total,
        'parsed': parsed,
        'failed': failed,
        'policy_skipped': policy_skipped,
        'non_parseable': non_parseable,
        'active_parseable': active_parseable,
        'active_parse_pct': active_pct,
        'excluded_total': excluded_total,
        'excluded_breakdown_zh': breakdown_zh,
    }


def compute_substantive_change_stats(report: dict) -> dict:
    """Unified, same-dimension count of substantive file/object changes + IC engineering tags."""
    changes = list(report.get('changes') or ())
    comparisons = list(report.get('comparisons') or ())
    partial_comparisons = list(report.get('partial_comparisons') or ())
    files = list(report.get('files') or ())

    diff_file_keys: set[tuple[str, str]] = set()
    for c in comparisons:
        if isinstance(c, dict) and c.get('content_status') == 'CURRENT_CONTENT_DIFF':
            diff_file_keys.add((str(c.get('view') or '').upper(), str(c.get('path') or '')))

    lib_obj_cnt = 0
    netlist_obj_cnt = 0
    tags: list[str] = []
    highlights: list[str] = []

    def _add_tag(t: str):
        if t and t not in tags:
            tags.append(t)

    def _add_hl(h: str):
        if h and h not in highlights:
            highlights.append(h)

    lef_obj_cnt = 0
    prose_bits: list[str] = []

    def _add_prose(s: str):
        if s and s not in prose_bits:
            prose_bits.append(s)

    def _pin_short(name: str) -> str:
        s = str(name or '')
        if '/' in s:
            return s.rsplit('/', 1)[-1]
        if '.' in s:
            return s.rsplit('.', 1)[-1]
        return s

    for ch in changes:
        if not isinstance(ch, dict):
            continue
        lef_obj_cnt += 1
        attr = str(ch.get('attribute') or '').upper()
        otype = str(ch.get('object_type') or '').upper()
        oname = str(ch.get('object_name') or '')
        old_v = ch.get('old_value')
        new_v = ch.get('new_value')
        unit = str(ch.get('unit') or '').strip()
        if attr == 'SIZE':
            _add_tag('尺寸变更')
            if isinstance(old_v, (list, tuple)) and isinstance(new_v, (list, tuple)) and len(old_v) == 2 and len(new_v) == 2:
                u_s = f' {unit}' if unit else ''
                sz_txt = f'{old_v[0]}×{old_v[1]} → {new_v[0]}×{new_v[1]}{u_s}'
                _add_hl(f'{oname} {sz_txt}' if oname else sz_txt)
                _add_prose(f'{oname} 尺寸由 {sz_txt}' if oname else f'Macro 尺寸由 {sz_txt}')
            elif oname:
                _add_hl(f'{oname} 尺寸变更')
                _add_prose(f'{oname} 尺寸变更')
        elif attr in ('PIN_ADDED', 'ADDED') or (otype == 'PIN' and attr == 'PRESENCE' and (old_v is None or old_v is False) and bool(new_v)):
            _add_tag('+Pin')
            ps = _pin_short(oname)
            if ps:
                _add_hl(f'+{ps}')
                _add_prose(f'新增引脚 {ps}')
        elif attr in ('PIN_REMOVED', 'REMOVED') or (otype == 'PIN' and attr == 'PRESENCE' and (new_v is None or new_v is False) and bool(old_v)):
            _add_tag('-Pin')
            ps = _pin_short(oname)
            if ps:
                _add_hl(f'-{ps}')
                _add_prose(f'移除引脚 {ps}')
        elif 'DIRECTION' in attr:
            _add_tag('Pin方向变更')
            ps = _pin_short(oname) or oname
            if ps:
                _add_hl(f'{ps} 改向')
                _add_prose(f'引脚 {ps} 方向变更（{old_v} → {new_v}）')
        elif attr:
            _add_tag('对象变更')

    synced_lib_corners: list[str] = []
    for pc in partial_comparisons:
        if not isinstance(pc, dict):
            continue
        diffs = pc.get('differences')
        if not diffs:
            continue
        vw = str(pc.get('view') or '').upper()
        pk = str(pc.get('path') or '')
        diff_file_keys.add((vw, pk))
        if vw == 'LIBERTY' and isinstance(diffs, dict):
            c_add = diffs.get('added') or []
            c_rem = diffs.get('removed') or []
            c_chg_raw = diffs.get('changed') or []
            c_chg_items = list(c_chg_raw.values()) if isinstance(c_chg_raw, dict) else (list(c_chg_raw) if isinstance(c_chg_raw, list) else [])
            n_here = len(c_add) + len(c_rem)
            if c_add:
                _add_tag('+Cell')
                _add_prose(f'新增 Cell {", ".join(str(x) for x in c_add[:2])}')
            if c_rem:
                _add_tag('-Cell')
                _add_prose(f'移除 Cell {", ".join(str(x) for x in c_rem[:2])}')
            for item in c_chg_items:
                if not isinstance(item, dict):
                    continue
                pins = item.get('pins') if isinstance(item.get('pins'), dict) else {}
                pa = pins.get('added') or []
                pr = pins.get('removed') or []
                pd = pins.get('direction_changed') or []
                n_here += len(pa) + len(pr) + len(pd)
                if pa:
                    _add_tag('+Pin')
                    for pn in pa[:2]:
                        _add_hl(f'+{pn}')
                        _add_prose(f'新增引脚 {pn}')
                if pr:
                    _add_tag('-Pin')
                    for pn in pr[:2]:
                        _add_hl(f'-{pn}')
                        _add_prose(f'移除引脚 {pn}')
                if pd:
                    _add_tag('Pin方向变更')
            lib_obj_cnt += max(1, n_here)
            if pk:
                synced_lib_corners.append(Path(pk).stem)
        else:
            n_here = 0
            if isinstance(diffs, dict):
                for val in diffs.values():
                    if isinstance(val, list):
                        n_here += len(val)
                    elif isinstance(val, dict):
                        n_here += len(val)
                    elif val:
                        n_here += 1
            elif isinstance(diffs, list):
                n_here = len(diffs)
            netlist_obj_cnt += max(1, n_here)
            _add_tag(f'{vw} 接口变更')

    # Detect newly delivered Corners (.lib files with delivery_origin == DELIVERED_NEW or identity_state == TRULY_NEW)
    new_lib_files = [
        f for f in files
        if isinstance(f, dict)
        and str(f.get('view') or '').upper() == 'LIBERTY'
        and (f.get('delivery_origin') == 'DELIVERED_NEW' or f.get('identity_state') == 'TRULY_NEW')
    ]
    if new_lib_files:
        _add_tag(f'+{len(new_lib_files)} Corner')
        stem = Path(str(new_lib_files[0].get('path') or '')).stem
        if stem:
            _add_hl(f'+{stem}')
            _add_prose(f'新增 {len(new_lib_files)} 个 Corner（{stem}）' if len(new_lib_files) == 1 else f'新增 {len(new_lib_files)} 个 Corner')

    total_obj = lef_obj_cnt + lib_obj_cnt + netlist_obj_cnt
    prose_tail = f' 等 {len(prose_bits)} 处' if len(prose_bits) > 3 else ''
    return {
        'substantive_diff_files': len(diff_file_keys),
        'substantive_object_changes': total_obj,
        'lef_object_changes': lef_obj_cnt,
        'lib_object_changes': lib_obj_cnt,
        'netlist_object_changes': netlist_obj_cnt,
        'new_corner_count': len(new_lib_files),
        'synced_lib_corners': synced_lib_corners[:3],
        'change_tags': tags[:4],
        'change_highlights': highlights[:3],
        'change_summary_zh': ' · '.join(tags[:4]) if tags else '',
        'change_detail_zh': ' · '.join(highlights[:3]) if highlights else '',
        'change_prose_zh': ('、'.join(prose_bits[:3]) + prose_tail) if prose_bits else '',
    }


def summarize_blocker_lines(
    report: dict,
    *,
    this_drop_paths: set[str] | None = None,
    this_drop_ver: str = '',
    waivers: list[dict] | None = None,
    max_lines: int = 2,
) -> dict:
    """Deduplicate non-PASS rule findings into actionable root-cause blocker lines with source attribution."""
    checks = list(report.get('checks') or ())
    files = list(report.get('files') or ())
    file_origin_by_path: dict[str, tuple[str, str]] = {}
    for f in files:
        if not isinstance(f, dict):
            continue
        pk = str(f.get('path') or '')
        if pk:
            file_origin_by_path[pk] = (
                str(f.get('delivery_origin') or ''),
                str(f.get('version') or ''),
            )

    rc_items = build_root_cause_summary(checks, changed_paths=this_drop_paths, waivers=waivers)
    fail_rcs = [
        r for r in rc_items
        if r.get('result') == 'FAIL'
        and not is_hint_diff_type(str(r.get('category') or ''), rule_id=str(r.get('check_id') or ''))
    ]
    if not fail_rcs:
        fail_rcs = [r for r in rc_items if r.get('result') == 'FAIL']
    unwaived_fail_rcs = [r for r in fail_rcs if not r.get('waived')]
    waived_fail_rcs = [r for r in fail_rcs if r.get('waived')]
    inc_rcs = [r for r in rc_items if r.get('result') != 'FAIL']
    unwaived_inc_rcs = [r for r in inc_rcs if not r.get('waived')]

    raw_fail = sum(1 for c in checks if isinstance(c, dict) and c.get('result') == 'FAIL')
    raw_inc = sum(1 for c in checks if isinstance(c, dict) and c.get('result') == 'INCONCLUSIVE')

    # Sort primary actionable blockers ahead of informational hints (declarative via PLUGIN_SPEC diff_types)
    def _blocker_prio(r: dict) -> tuple[int, int, int]:
        cat = str(r.get('category') or '').upper()
        is_hint = 1 if is_hint_diff_type(cat, rule_id=str(r.get('check_id') or '')) else 0
        is_carried = 1 if r.get('delta_scope') == 'CARRIED_OVER' else 0
        return (is_hint, is_carried, -int(r.get('occurrences') or 1))

    ordered_items = sorted(unwaived_fail_rcs, key=_blocker_prio) + sorted(unwaived_inc_rcs, key=_blocker_prio)
    all_lines: list[dict] = []

    def _bare_path(raw_k: str) -> str:
        s = str(raw_k or '')
        if ':' in s:
            head, rest = s.split(':', 1)
            if head.isupper() and rest:
                return rest
        return s

    for item in ordered_items:
        cid = str(item.get('check_id') or '')
        cat = str(item.get('category') or '').upper()
        obj = str(item.get('object_name') or '')
        occ = int(item.get('occurrences') or 1)
        det = str(item.get('sample_detail') or '').strip()
        aff = list(item.get('affected_files') or ()) or list(item.get('sample_files') or ())
        res = str(item.get('result') or 'FAIL')
        d_scope = str(item.get('delta_scope') or 'STATIC')
        scope_tag = '本版引入' if d_scope == 'CURRENT_DELTA' else ('历史存量' if d_scope == 'CARRIED_OVER' else '')

        bg = get_plugin_meta(cid).get('blocker_group') or {}
        bg_strategy = str(bg.get('strategy') or 'generic')
        bg_label = str(bg.get('label_zh') or cid)

        attr_zh = ''
        if bg_strategy == 'cross_view_pair':
            all_fail_paths = [
                _bare_path(sf)
                for c in checks
                if isinstance(c, dict) and c.get('check_id') == cid and c.get('result') == res
                for sf in (c.get('scope_file_keys') or ())
            ] or [_bare_path(p) for p in aff]
            lef_new = any(
                p.lower().endswith('.lef') and (
                    file_origin_by_path.get(p, ('', ''))[0] in ('DELIVERED_NEW', 'DELIVERED_UPDATED')
                    or (this_drop_ver and file_origin_by_path.get(p, ('', ''))[1] == this_drop_ver)
                )
                for p in all_fail_paths
            )
            lib_inherited = any(
                p.lower().endswith('.lib') and (
                    file_origin_by_path.get(p, ('', ''))[0] == 'INHERITED'
                    or (this_drop_ver and file_origin_by_path.get(p, ('', ''))[1] and file_origin_by_path.get(p, ('', ''))[1] != this_drop_ver)
                )
                for p in all_fail_paths
            )
            if lef_new and lib_inherited:
                attr_zh = '本版新 LEF ↔ 沿用旧 LIB'
                if not scope_tag:
                    scope_tag = '本版引入'
            elif lef_new:
                attr_zh = '本版 LEF ↔ LIB 失配'
            if obj and obj != '—' and '缺失' in det:
                core = f'{obj} 在 {occ} 份 .lib 缺失' if occ > 1 else f'{obj} 在 Liberty 缺失'
            else:
                short_det = det.split('（', 1)[0].strip() if '（' in det else det[:52]
                core = f'{short_det}（{occ} 份 .lib）' if occ > 1 else short_det
            text = f'{bg_label}：{core}' + (f'（{attr_zh}）' if attr_zh else '')
            all_lines.append({
                'kind': 'fail' if res == 'FAIL' else 'warn',
                'label': bg_label,
                'scope_tag': scope_tag,
                'delta_scope': d_scope,
                'object_name': obj,
                'occurrences': occ,
                'text': text,
            })
        elif bg_strategy == 'missing_pair':
            if cat == 'MISSING_DB' and obj and obj != '—':
                lib_hit = next(
                    (info for pk, info in file_origin_by_path.items() if pk.endswith(obj) or Path(pk).name == obj),
                    None,
                )
                if lib_hit and lib_hit[0] == 'INHERITED':
                    scope_tag = '历史存量'
                    d_scope = 'CARRIED_OVER'
                elif lib_hit and lib_hit[0] in ('DELIVERED_NEW', 'DELIVERED_UPDATED'):
                    scope_tag = '本版引入'
                    d_scope = 'CURRENT_DELTA'
                text = f'{bg_label}：{obj} 缺少配对 .db' + (f'（共 {occ} 项）' if occ > 1 else '')
            else:
                short_det = det.split('；提示：', 1)[0].strip()
                if '缺 .db' in short_det:
                    short_det = short_det[short_det.find('缺 .db'):]
                text = f'{bg_label}：{short_det[:78]}'
            all_lines.append({
                'kind': 'fail' if res == 'FAIL' else 'warn',
                'label': bg_label,
                'scope_tag': scope_tag,
                'delta_scope': d_scope,
                'object_name': obj,
                'occurrences': occ,
                'text': text,
            })
        else:
            short_det = det[:86] + ('…' if len(det) > 86 else '')
            prefix = f'{cid}' + (f' ({obj})' if obj and obj != '—' else '')
            occ_txt = f' ×{occ}' if occ > 1 else ''
            all_lines.append({
                'kind': 'fail' if res == 'FAIL' else 'warn',
                'label': cid,
                'scope_tag': scope_tag,
                'delta_scope': d_scope,
                'object_name': obj,
                'occurrences': occ,
                'text': f'{prefix}{occ_txt}：{short_det}',
            })

    return {
        'fail_root_causes': len(fail_rcs),
        'unwaived_fail_root_causes': len(unwaived_fail_rcs),
        'waived_fail_root_causes': len(waived_fail_rcs),
        'inc_root_causes': len(inc_rcs),
        'unwaived_inc_root_causes': len(unwaived_inc_rcs),
        'raw_fail_checks': raw_fail,
        'raw_inc_checks': raw_inc,
        'blocker_lines': all_lines[:max_lines],
        'all_blocker_lines': all_lines,
    }
