"""Cross-revision PVT & RC Corner manifest diff plugin (zero disk reading).

Compares target vs baseline revision `.lib` / `.db` PVT + RC Corner inventories to detect:
- Removed PVT/RC corners (vendor dropped a corner relative to baseline)
- `.lib/.db` pairing regressions (was LIB+DB in baseline, degraded to LIB_ONLY or DB_ONLY)
- Newly added PVT/RC corners & pairing improvements
"""
from __future__ import annotations

from collections import Counter

from .pvt_inventory import build_pvt_inventory, extract_liberty_fact_pvt


def _base_corner_key(row: dict) -> tuple:
    p = str(row.get('process') or '未识别')
    v = str(row.get('voltage') or '未识别')
    t = str(row.get('temperature') or '未识别')
    rc_base = row.get('rc_base')
    cc_axis = row.get('cc_axis')
    temp_scaled = bool(row.get('temp_scaled'))
    models = tuple(sorted(str(m) for m in (row.get('models') or ()) if m))
    ctx = str(row.get('context') or '根目录')
    if p == '未识别' and v == '未识别' and t == '未识别' and rc_base is None and cc_axis is None:
        return ('STEM', str(row.get('stem') or '').casefold(), models, ctx)
    # Full 3-tuple (rc_base, cc_axis, temp_scaled) + models guarantees distinct RC/CC/T/Model variants never collide
    return ('PVTRC', p, v, t, rc_base or '', cc_axis or '', temp_scaled, models, ctx)


def _index_inventory_rows(curr_rows: list[dict], base_rows: list[dict]) -> tuple[dict[tuple, dict], dict[tuple, dict]]:
    """Build collision-free maps for target and baseline inventories.

    Normal 1-file-per-corner libraries match cleanly by `(P,V,T,RC,models,context)`;
    if either side has multiple distinct stems sharing the same base key (e.g. multi-block
    libraries in one directory), disambiguate that key by stem so no corner is silently overwritten.
    """
    curr_counts = Counter(_base_corner_key(r) for r in curr_rows)
    base_counts = Counter(_base_corner_key(r) for r in base_rows)
    ambiguous = {k for k, c in curr_counts.items() if c > 1} | {k for k, c in base_counts.items() if c > 1}

    def _to_map(rows: list[dict]) -> dict[tuple, dict]:
        out: dict[tuple, dict] = {}
        for r in rows:
            bk = _base_corner_key(r)
            k = (*bk, str(r.get('stem') or '').casefold()) if bk in ambiguous else bk
            out[k] = r
        return out

    return _to_map(curr_rows), _to_map(base_rows)


def _effective_display_vt(row: dict, facts: dict | None = None) -> tuple[str, str, bool]:
    """Return `(voltage_disp, temp_disp, from_lib_header)` using already-parsed facts as zero-I/O fallback."""
    v = str(row.get('voltage') or '未识别')
    t = str(row.get('temperature') or '未识别')
    from_hdr = row.get('pvt_source') == 'LIBERTY_HEADER'
    if facts and (v == '未识别' or t == '未识别'):
        for lp in row.get('lib_paths') or ():
            f_entry = facts.get(('LIBERTY', lp))
            f_doc = f_entry[1] if isinstance(f_entry, tuple) and len(f_entry) >= 2 else f_entry
            lpvt = extract_liberty_fact_pvt(f_doc)
            if v == '未识别' and lpvt['voltages']:
                v = ' / '.join(lpvt['voltages'])
                from_hdr = True
            if t == '未识别' and lpvt['temperature']:
                t = lpvt['temperature']
                from_hdr = True
            if v != '未识别' and t != '未识别':
                break
    return v, t, from_hdr


def _corner_label(row: dict, *, facts: dict | None = None, include_stem: bool = False) -> str:
    v_disp, t_disp, from_hdr = _effective_display_vt(row, facts=facts)
    v_lbl = f'{v_disp}(lib声明)' if from_hdr and v_disp != '未识别' and row.get('voltage') == '未识别' else v_disp
    parts = [
        str(row.get('process') or '未识别'),
        v_lbl,
        t_disp,
    ]
    rc = str(row.get('rc') or '未识别')
    if rc and rc != '未识别':
        parts.append(rc)
    models = [str(m) for m in (row.get('models') or ()) if m]
    ctx = str(row.get('context') or '根目录')
    base = ' / '.join(parts)
    if all(x == '未识别' for x in parts[:3]) and rc == '未识别':
        base = str(row.get('stem') or '未识别')
    if models:
        base = f'{base} ({",".join(models)})'
    if include_stem and row.get('stem') and str(row['stem']) not in base:
        base = f'{base} · {row["stem"]}'
    return f'{base} [{ctx}]' if ctx and ctx != '根目录' else base


def _fmt_dim_list(values: list[str], *, limit: int = 8) -> str:
    clean = [v for v in values if v and v != '未识别']
    if not clean:
        return '未识别'
    if len(clean) <= limit:
        return ' / '.join(clean)
    return ' / '.join(clean[:limit]) + f' 等{len(clean)}项'


def _collect_pvt_axes(rows: list[dict], *, facts: dict | None = None) -> dict[str, list[str]]:
    procs: list[str] = []
    volts: list[str] = []
    temps: list[str] = []
    rcs: list[str] = []
    for r in rows:
        p = str(r.get('process') or '未识别')
        if p != '未识别' and p not in procs:
            procs.append(p)
        v_disp, t_disp, _ = _effective_display_vt(r, facts=facts)
        if v_disp != '未识别':
            for tok in v_disp.split(' / '):
                tok = tok.strip()
                if tok and tok not in volts:
                    volts.append(tok)
        if t_disp != '未识别' and t_disp not in temps:
            temps.append(t_disp)
        rc = str(r.get('rc') or '未识别')
        if rc != '未识别' and rc not in rcs:
            rcs.append(rc)
    return {'processes': procs, 'voltages': volts, 'temperatures': temps, 'rcs': rcs}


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
                'coverage': 'MANIFEST',
                'facts_refs': [],
                'detail': f'本批为增量交付（变动视图：{", ".join(sorted(changed_views)) or "无"}），未涉及 .lib/.db 视图，PVT/RC Corner 集合沿用基线 {baseline_rev}',
            }],
        }

    custom_rules = ctx.get('pvt_rc_custom_rules')
    facts = ctx.get('facts') if isinstance(ctx.get('facts'), dict) else None
    curr_inv = build_pvt_inventory(curr_members, custom_rules=custom_rules)
    base_inv = build_pvt_inventory(base_members, custom_rules=custom_rules)

    curr_rows = list(curr_inv.get('rows') or ())
    base_rows = list(base_inv.get('rows') or ())
    curr_map, base_map = _index_inventory_rows(curr_rows, base_rows)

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
                'object_name': _corner_label(row, include_stem=(len(k) == 10)),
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
                'object_name': _corner_label(crow, facts=facts, include_stem=(len(k) == 10)),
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
                'object_name': _corner_label(row, facts=facts, include_stem=(len(k) == 10)),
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
                'object_name': _corner_label(crow, facts=facts, include_stem=(len(k) == 10)),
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

    curr_axes = _collect_pvt_axes(curr_rows, facts=facts)
    base_axes = _collect_pvt_axes(base_rows)
    cov_parts = [
        f'电压：{_fmt_dim_list(curr_axes["voltages"])}',
        f'Process：{_fmt_dim_list(curr_axes["processes"])}',
        f'温度：{_fmt_dim_list(curr_axes["temperatures"])}',
    ]
    if curr_axes['rcs']:
        cov_parts.append(f'RC：{_fmt_dim_list(curr_axes["rcs"], limit=6)}')
    cov_str = '；'.join(cov_parts)

    curr_n = len(curr_map)
    base_n = len(base_map)
    if not removed_keys and not added_keys and not regressed_keys and not improved_keys:
        detail = f'本版 PVT/RC Corner 集合与基线 {baseline_rev} 完全一致（共 {curr_n} 个 Corner；{cov_str}）'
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
        v_removed = [v for v in base_axes['voltages'] if v not in curr_axes['voltages']]
        v_added = [v for v in curr_axes['voltages'] if v not in base_axes['voltages']]
        v_delta_bits = []
        if v_removed:
            v_delta_bits.append(f'缺失电压 {"/".join(v_removed)}')
        if v_added:
            v_delta_bits.append(f'新增电压 {"/".join(v_added)}')
        v_delta_str = ('；' + '、'.join(v_delta_bits)) if v_delta_bits else ''
        detail = f'相比基线 {baseline_rev}：{"、".join(bits)}（本版 {curr_n} 个 / 基线 {base_n} 个 Corner{v_delta_str}；{cov_str}）'

    chk = {
        'check_id': 'PVT_RC_CORNER_DIFF',
        'scope_file_keys': scope_files or [str(r.get('primary_path') or '') for r in (curr_inv.get('rows') or ())[:20] if r.get('primary_path')],
        'result': result,
        'severity': severity,
        'coverage': 'MANIFEST',
        'facts_refs': [],
        'detail': detail,
    }
    if findings:
        chk['findings'] = findings
    return {'checks': [chk]}


PLUGIN_SPEC = {
    'name': 'PVT_RC_CORNER_DIFF',
    'handler': run_pvt_rc_corner_diff,
    'version': '1.1',
    'title': 'PVT / RC Corner 跨版本增删对比',
    'description': '跨版本 .lib/.db 电压/工艺/温度与 RC Corner 增删及配对退化核验（清单级，含电压覆盖摘要）',
    'required_views': ('LIBERTY', 'DB'),
    'requires_baseline': True,
    'needs_facts': False,
    'category': 'DIFF',
    'param_schema': [
        {
            'key': 'fail_on_removed_corner',
            'label': '相对基线缺失 Corner 时判失败',
            'type': 'bool',
            'default': True,
            'help': '开启后，本版相比基线少交付任何 PVT/RC Corner 直接判失败；关闭则判无法判定。',
        },
        {
            'key': 'fail_on_pairing_regression',
            'label': 'LIB+DB 配对退化时判失败',
            'type': 'bool',
            'default': True,
            'help': '开启后，基线 LIB+DB 齐全但本版退化为仅 .lib 或仅 .db 时判失败。',
        },
    ],
    'excel_diff_mode': 'findings',
    'surface_in_change_brief': True,
    'change_brief_default_view': 'PVT',
    'change_brief_always_current': True,
    'diff_types': {
        'CORNER_REMOVED': {'label_zh': '缺失 Corner', 'tone': 'fail', 'is_blocker': True, 'nature': 'evolution'},
        'CORNER_ADDED': {'label_zh': '新增 Corner', 'tone': 'ok', 'is_blocker': False, 'nature': 'evolution'},
        'PAIRING_REGRESSED': {'label_zh': 'LIB/DB 配对退化', 'tone': 'fail', 'is_blocker': True, 'nature': 'evolution'},
        'PAIRING_IMPROVED': {'label_zh': 'LIB/DB 配对补齐', 'tone': 'ok', 'is_blocker': False, 'nature': 'evolution'},
    },
    'execution_mode': 'deterministic',
    'side_artifact_slots': (),
    'applicability': {},
    'output_kind': 'gate',
}
