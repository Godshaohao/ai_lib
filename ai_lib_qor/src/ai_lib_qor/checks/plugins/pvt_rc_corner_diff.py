"""Cross-revision PVT & RC Corner manifest diff plugin (zero disk reading).

Compares target vs baseline revision `.lib` / `.db` PVT + RC Corner inventories to detect:
- Removed PVT/RC corners (vendor dropped a corner relative to baseline)
- `.lib/.db` pairing regressions (was LIB+DB in baseline, degraded to LIB_ONLY or DB_ONLY)
- Newly added PVT/RC corners & pairing improvements
"""
from __future__ import annotations

from .pvt_inventory import build_pvt_inventory


def _corner_key(row: dict) -> tuple:
    p = str(row.get('process') or '未识别')
    v = str(row.get('voltage') or '未识别')
    t = str(row.get('temperature') or '未识别')
    rc_base = row.get('rc_base')
    cc_axis = row.get('cc_axis')
    temp_scaled = bool(row.get('temp_scaled'))
    ctx = str(row.get('context') or '根目录')
    if p == '未识别' and v == '未识别' and t == '未识别' and rc_base is None and cc_axis is None:
        return ('STEM', str(row.get('stem') or '').casefold(), ctx)
    # Full 3-tuple (rc_base, cc_axis, temp_scaled) guarantees distinct RC/CC/T variants never collide
    return ('PVTRC', p, v, t, rc_base or '', cc_axis or '', temp_scaled, ctx)


def _corner_label(row: dict) -> str:
    parts = [
        str(row.get('process') or '未识别'),
        str(row.get('voltage') or '未识别'),
        str(row.get('temperature') or '未识别'),
    ]
    rc = str(row.get('rc') or '未识别')
    if rc and rc != '未识别':
        parts.append(rc)
    ctx = str(row.get('context') or '根目录')
    base = ' / '.join(parts)
    if all(x == '未识别' for x in parts[:3]) and rc == '未识别':
        base = str(row.get('stem') or '未识别')
    return f'{base} [{ctx}]' if ctx and ctx != '根目录' else base


def _pair_label(status: str) -> str:
    return {'BOTH': 'LIB + DB', 'LIB_ONLY': '仅 .lib', 'DB_ONLY': '仅 .db'}.get(status, status)


def run_pvt_rc_corner_diff(ctx: dict) -> dict:
    """Manifest-level cross-revision PVT & RC Corner delta check (strictly zero disk reading)."""
    baseline_rev = ctx.get('baseline_revision')
    baseline = ctx.get('baseline_full') or ctx.get('baseline') or {}
    target = ctx.get('target') or {}

    # Requires an explicit revision-to-revision baseline (skip in static or __prev_file__ mode)
    if not baseline or not baseline_rev or baseline_rev == '__prev_file__':
        return {'checks': []}

    curr_members = [
        {'view': v, 'path': p, 'version': (src or {}).get('version') or ''}
        for (v, p), src in target.items()
        if str(v).upper() in ('LIBERTY', 'DB')
    ]
    base_members = [
        {'view': v, 'path': p, 'version': (src or {}).get('version') or ''}
        for (v, p), src in baseline.items()
        if str(v).upper() in ('LIBERTY', 'DB')
    ]
    if not curr_members and not base_members:
        return {'checks': []}

    delta_info = ctx.get('delta_info') if isinstance(ctx.get('delta_info'), dict) else {}
    changed_views = set(delta_info.get('changed_views') or ())
    if delta_info.get('is_incremental') and not ctx.get('explicit_plugins') and not (changed_views & {'LIBERTY', 'DB'}):
        return {
            'checks': [{
                'check_id': 'PVT_RC_CORNER_DIFF',
                'scope_file_keys': [m['path'] for m in curr_members[:20]],
                'result': 'PASS',
                'severity': 'INFO',
                'coverage': 'MANIFEST_ONLY',
                'facts_refs': [],
                'detail': f'本批为增量交付（变动视图：{", ".join(sorted(changed_views)) or "无"}），未涉及 .lib/.db 视图，PVT/RC Corner 集合沿用基线 {baseline_rev}',
            }],
        }

    custom_rules = ctx.get('pvt_rc_custom_rules')
    curr_inv = build_pvt_inventory(curr_members, custom_rules=custom_rules)
    base_inv = build_pvt_inventory(base_members, custom_rules=custom_rules)

    curr_map: dict[tuple, dict] = {}
    for r in curr_inv.get('rows') or ():
        curr_map[_corner_key(r)] = r
    base_map: dict[tuple, dict] = {}
    for r in base_inv.get('rows') or ():
        base_map[_corner_key(r)] = r

    params = ((ctx.get('plugin_params') or {}).get('PVT_RC_CORNER_DIFF') or {})
    fail_on_removed = bool(params.get('fail_on_removed_corner', True))
    fail_on_regression = bool(params.get('fail_on_pairing_regression', True))

    removed_keys = [k for k in base_map if k not in curr_map]
    added_keys = [k for k in curr_map if k not in base_map]
    regressed_keys = []
    improved_keys = []
    for k in curr_map:
        if k not in base_map:
            continue
        b_st = base_map[k].get('pair_status')
        c_st = curr_map[k].get('pair_status')
        if b_st == 'BOTH' and c_st != 'BOTH':
            regressed_keys.append(k)
        elif b_st != 'BOTH' and c_st == 'BOTH':
            improved_keys.append(k)

    findings: list[dict] = []
    scope_files: list[str] = []

    def _add_scope(p: str):
        if p and p not in scope_files and len(scope_files) < 50:
            scope_files.append(p)

    for k in removed_keys:
        row = base_map[k]
        p = str(row.get('primary_path') or '')
        _add_scope(p)
        if len(findings) < 60:
            findings.append({
                'view': 'LIBERTY' if row.get('has_lib') else 'DB',
                'path': p,
                'object_type': 'PVT_RC_CORNER',
                'object_name': _corner_label(row),
                'diff_type': 'CORNER_REMOVED',
                'old_value': _pair_label(str(row.get('pair_status') or '')),
                'new_value': '缺失',
                'detail': f'相对基线 {baseline_rev} 缺失该 PVT/RC Corner（基线文件：{p}）',
            })

    for k in regressed_keys:
        brow = base_map[k]
        crow = curr_map[k]
        p = str(crow.get('primary_path') or brow.get('primary_path') or '')
        _add_scope(p)
        if len(findings) < 60:
            findings.append({
                'view': 'LIBERTY' if crow.get('has_lib') else 'DB',
                'path': p,
                'object_type': 'PVT_RC_CORNER',
                'object_name': _corner_label(crow),
                'diff_type': 'PAIRING_REGRESSED',
                'old_value': _pair_label(str(brow.get('pair_status') or '')),
                'new_value': _pair_label(str(crow.get('pair_status') or '')),
                'detail': f'相对基线 {baseline_rev} 配对退化：LIB + DB → {_pair_label(str(crow.get("pair_status") or ""))}（{p}）',
            })

    for k in added_keys:
        row = curr_map[k]
        p = str(row.get('primary_path') or '')
        _add_scope(p)
        if len(findings) < 60:
            findings.append({
                'view': 'LIBERTY' if row.get('has_lib') else 'DB',
                'path': p,
                'object_type': 'PVT_RC_CORNER',
                'object_name': _corner_label(row),
                'diff_type': 'CORNER_ADDED',
                'old_value': '无',
                'new_value': _pair_label(str(row.get('pair_status') or '')),
                'detail': f'相对基线 {baseline_rev} 新增 PVT/RC Corner（{p}）',
            })

    for k in improved_keys:
        brow = base_map[k]
        crow = curr_map[k]
        p = str(crow.get('primary_path') or '')
        _add_scope(p)
        if len(findings) < 60:
            findings.append({
                'view': 'LIBERTY',
                'path': p,
                'object_type': 'PVT_RC_CORNER',
                'object_name': _corner_label(crow),
                'diff_type': 'PAIRING_IMPROVED',
                'old_value': _pair_label(str(brow.get('pair_status') or '')),
                'new_value': 'LIB + DB',
                'detail': f'相对基线 {baseline_rev} 配对补齐：{_pair_label(str(brow.get("pair_status") or ""))} → LIB + DB（{p}）',
            })

    has_removed = bool(removed_keys)
    has_regressed = bool(regressed_keys)
    if (has_removed and fail_on_removed) or (has_regressed and fail_on_regression):
        result, severity = 'FAIL', 'ERROR'
    elif has_removed or has_regressed:
        result, severity = 'INCONCLUSIVE', 'WARNING'
    else:
        result, severity = 'PASS', 'INFO'

    curr_n = len(curr_map)
    base_n = len(base_map)
    if not removed_keys and not added_keys and not regressed_keys and not improved_keys:
        detail = f'本版 PVT/RC Corner 集合与基线 {baseline_rev} 完全一致（共 {curr_n} 个 Corner，无缺失或配对退化）'
    else:
        bits = []
        if removed_keys:
            bits.append(f'缺失 {len(removed_keys)} 个 Corner')
        if regressed_keys:
            bits.append(f'配对退化 {len(regressed_keys)} 个')
        if added_keys:
            bits.append(f'新增 {len(added_keys)} 个 Corner')
        if improved_keys:
            bits.append(f'配对补齐 {len(improved_keys)} 个')
        detail = f'相比基线 {baseline_rev}：{"、".join(bits)}（本版 {curr_n} 个 / 基线 {base_n} 个 Corner）'

    chk = {
        'check_id': 'PVT_RC_CORNER_DIFF',
        'scope_file_keys': scope_files or [str(r.get('primary_path') or '') for r in (curr_inv.get('rows') or ())[:20] if r.get('primary_path')],
        'result': result,
        'severity': severity,
        'coverage': 'MANIFEST_ONLY',
        'facts_refs': [],
        'detail': detail,
    }
    if findings:
        chk['findings'] = findings
    return {'checks': [chk]}
