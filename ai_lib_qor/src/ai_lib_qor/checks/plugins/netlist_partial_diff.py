"""Lightweight cross-version CDL/SPICE subcircuit diff check plugin."""
from ._shared_params import BREAKING_POLICY_PARAM


def run_netlist_partial_diff(ctx):
    """Compare lightweight CDL/SPICE subcircuit observations against baseline."""
    from ai_lib_qor.facts._compat.cdl import diff_cdl_summary
    checks, partial = [], []
    findings: list[dict] = []
    compared_paths: list[str] = []
    summary_refs: list[str] = []
    seen_refs: set[str] = set()
    changed_files = 0
    total_items = 0
    has_breaking = False

    def _add_n_finding(item: dict, *, breaking: bool = False):
        nonlocal total_items, has_breaking
        total_items += 1
        if breaking:
            has_breaking = True
        if len(findings) < 60:
            findings.append(item)

    for key, (newpath, newfact) in sorted(ctx['facts'].items()):
        view, path = key
        previous = ctx['baseline'].get(key)
        if view not in ('CDL', 'SPICE') or not previous:
            continue
        try:
            old_rel = previous.get('rel_path') or path
            oldpath, oldfact = ctx['obtain'](view, old_rel, previous)
            convert = lambda f: {'subckts': {x['name']: x for x in f['objects']['subcircuits']}}
            delta = diff_cdl_summary(convert(oldfact), convert(newfact))['subckt_changes']
            differences = {k: v for k, v in delta.items() if v}
            compared_paths.append(path)
            for ref in (oldpath.name, newpath.name):
                if ref and ref not in seen_refs and len(summary_refs) < 20:
                    seen_refs.add(ref)
                    summary_refs.append(ref)
            if differences:
                changed_files += 1
                v_tag = f"{previous['version']} → {ctx['target'][key]['version']}"
                for s in differences.get('added') or ():
                    _add_n_finding({
                        'view': view, 'path': path, 'object_type': 'SUBCKT', 'object_name': s,
                        'diff_type': 'SUBCKT_ADDED', 'old_value': '无', 'new_value': '存在',
                        'detail': f'{v_tag}：新增子电路 {s}（{path}）',
                    })
                for s in differences.get('removed') or ():
                    _add_n_finding({
                        'view': view, 'path': path, 'object_type': 'SUBCKT', 'object_name': s,
                        'diff_type': 'SUBCKT_REMOVED', 'old_value': '存在', 'new_value': '无',
                        'detail': f'{v_tag}：移除子电路 {s}（{path}）',
                    }, breaking=True)
                for s, sdiff in sorted((differences.get('changed') or {}).items()):
                    pins_d = (sdiff or {}).get('pins') or {}
                    old_pins = list(pins_d.get('old') or ())
                    new_pins = list(pins_d.get('new') or ())
                    _add_n_finding({
                        'view': view, 'path': path, 'object_type': 'SUBCKT', 'object_name': s,
                        'diff_type': 'SUBCKT_PINS_CHANGED',
                        'old_value': f'{len(old_pins)} pins',
                        'new_value': f'{len(new_pins)} pins',
                        'detail': f'{v_tag}：子电路 {s} 引脚列表变化（{path}）',
                    }, breaking=True)
            p_item = {
                'view': view,
                'path': path,
                'baseline_version': previous['version'],
                'version': ctx['target'][key]['version'],
                'coverage': 'PARTIAL',
                'differences': differences,
                'facts_refs': [oldpath.name, newpath.name],
                'note': '仅比较轻量解析到的模块端口或子电路引脚；不代表完整网表一致',
            }
            if old_rel != path:
                p_item['baseline_path'] = old_rel
            partial.append(p_item)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            checks.append({
                'check_id': 'NETLIST_PARTIAL_DIFF',
                'scope_file_keys': [path],
                'result': 'INCONCLUSIVE',
                'coverage': 'UNKNOWN',
                'facts_refs': [newpath.name],
                'detail': f'{view} 基线解析或比较失败: {exc}',
            })
    if compared_paths:
        n_params = (ctx.get('plugin_params') or {}).get('NETLIST_PARTIAL_DIFF') or {}
        n_policy = str(n_params.get('breaking_change_policy') or 'info').strip().lower()
        if has_breaking and n_policy == 'fail':
            res_code, sev = 'FAIL', 'ERROR'
        elif has_breaking and n_policy == 'warn':
            res_code, sev = 'INCONCLUSIVE', 'WARNING'
        else:
            res_code, sev = 'PASS', 'INFO'
        detail = (
            f'已完成 {len(compared_paths)} 份 CDL/SPICE 跨版本子电路对比：'
            f'{changed_files} 份存在变化（共 {total_items} 项子电路/引脚差异），{len(compared_paths) - changed_files} 份子电路引脚一致；仅覆盖轻量子电路引脚'
            if changed_files
            else f'已完成 {len(compared_paths)} 份 CDL/SPICE 跨版本子电路对比：全部子电路引脚一致；仅覆盖轻量子电路引脚'
        )
        summary_chk = {
            'check_id': 'NETLIST_PARTIAL_DIFF',
            'scope_file_keys': compared_paths,
            'result': res_code,
            'severity': sev,
            'coverage': 'PARTIAL',
            'facts_refs': summary_refs,
            'detail': detail,
        }
        if findings:
            summary_chk['findings'] = findings
        checks.append(summary_chk)
    return {'checks': checks, 'partial_comparisons': partial}


PLUGIN_SPEC = {
    'name': 'NETLIST_PARTIAL_DIFF',
    'handler': run_netlist_partial_diff,
    'version': '1.1',
    'title': 'CDL / SPICE 子电路对比',
    'description': 'CDL/SPICE 轻量子电路引脚对比（输出汇总与结构化差异；PARTIAL）',
    'required_views': ('CDL', 'SPICE'),
    'requires_baseline': True,
    'needs_facts': True,
    'category': 'DIFF',
    'param_schema': [BREAKING_POLICY_PARAM],
    'partial_diff_views': ('CDL', 'SPICE'),
    'excel_diff_mode': 'findings',
    'surface_in_change_brief': False,
    'diff_types': {
        'SUBCKT_ADDED': {'label_zh': '新增 Subckt', 'tone': 'ok', 'is_blocker': False, 'nature': 'evolution'},
        'SUBCKT_REMOVED': {'label_zh': '移除 Subckt', 'tone': 'fail', 'is_blocker': True, 'nature': 'evolution'},
        'SUBCKT_PINS_CHANGED': {'label_zh': 'Subckt 引脚变化', 'tone': 'warn', 'is_blocker': True, 'nature': 'evolution'},
    },
    'execution_mode': 'deterministic',
    'side_artifact_slots': (),
    'applicability': {},
    'output_kind': 'gate',
}
