"""Lightweight cross-version Verilog module/port diff check plugin."""
from ._shared_params import BREAKING_POLICY_PARAM


def run_verilog_partial_diff(ctx):
    """Compare lightweight Verilog module/port observations against baseline."""
    from ai_lib_qor.facts._compat.verilog import diff_verilog_summary
    checks, partial = [], []
    findings: list[dict] = []
    compared_paths: list[str] = []
    summary_refs: list[str] = []
    seen_refs: set[str] = set()
    changed_files = 0
    total_items = 0
    has_breaking = False

    def _add_v_finding(item: dict, *, breaking: bool = False):
        nonlocal total_items, has_breaking
        total_items += 1
        if breaking:
            has_breaking = True
        if len(findings) < 60:
            findings.append(item)

    for key, (newpath, newfact) in sorted(ctx['facts'].items()):
        view, path = key
        previous = ctx['baseline'].get(key)
        if view != 'VERILOG' or not previous:
            continue
        try:
            old_rel = previous.get('rel_path') or path
            oldpath, oldfact = ctx['obtain'](view, old_rel, previous)
            convert = lambda f: {'modules': {x['name']: x for x in f['objects']['modules']}}
            delta = diff_verilog_summary(convert(oldfact), convert(newfact))['module_changes']
            differences = {k: v for k, v in delta.items() if v}
            compared_paths.append(path)
            for ref in (oldpath.name, newpath.name):
                if ref and ref not in seen_refs and len(summary_refs) < 20:
                    seen_refs.add(ref)
                    summary_refs.append(ref)
            if differences:
                changed_files += 1
                v_tag = f"{previous['version']} → {ctx['target'][key]['version']}"
                for m in differences.get('added') or ():
                    _add_v_finding({
                        'view': 'VERILOG', 'path': path, 'object_type': 'MODULE', 'object_name': m,
                        'diff_type': 'MODULE_ADDED', 'old_value': '无', 'new_value': '存在',
                        'detail': f'{v_tag}：新增模块 {m}（{path}）',
                    })
                for m in differences.get('removed') or ():
                    _add_v_finding({
                        'view': 'VERILOG', 'path': path, 'object_type': 'MODULE', 'object_name': m,
                        'diff_type': 'MODULE_REMOVED', 'old_value': '存在', 'new_value': '无',
                        'detail': f'{v_tag}：移除模块 {m}（{path}）',
                    }, breaking=True)
                for m, mdiff in sorted((differences.get('changed') or {}).items()):
                    pdiff = (mdiff or {}).get('ports') or {}
                    for pn in pdiff.get('added') or ():
                        _add_v_finding({
                            'view': 'VERILOG', 'path': path, 'object_type': 'PORT', 'object_name': f'{m}.{pn}',
                            'diff_type': 'PORT_ADDED', 'old_value': '无', 'new_value': '存在',
                            'detail': f'{v_tag}：模块 {m} 新增端口 {pn}（{path}）',
                        })
                    for pn in pdiff.get('removed') or ():
                        _add_v_finding({
                            'view': 'VERILOG', 'path': path, 'object_type': 'PORT', 'object_name': f'{m}.{pn}',
                            'diff_type': 'PORT_REMOVED', 'old_value': '存在', 'new_value': '无',
                            'detail': f'{v_tag}：模块 {m} 移除端口 {pn}（{path}）',
                        }, breaking=True)
                    for pn, attrs in sorted((pdiff.get('changed') or {}).items()):
                        for ak, av in sorted((attrs or {}).items()):
                            _add_v_finding({
                                'view': 'VERILOG', 'path': path, 'object_type': 'PORT', 'object_name': f'{m}.{pn}',
                                'diff_type': 'PORT_DIRECTION_CHANGED' if ak == 'direction' else 'PORT_WIDTH_CHANGED',
                                'old_value': str((av or {}).get('old') or '—'),
                                'new_value': str((av or {}).get('new') or '—'),
                                'detail': f'{v_tag}：端口 {m}.{pn} {ak} 变化（{path}）',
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
                'check_id': 'VERILOG_PARTIAL_DIFF',
                'scope_file_keys': [path],
                'result': 'INCONCLUSIVE',
                'coverage': 'UNKNOWN',
                'facts_refs': [newpath.name],
                'detail': f'基线解析或比较失败: {exc}',
            })
    if compared_paths:
        v_params = (ctx.get('plugin_params') or {}).get('VERILOG_PARTIAL_DIFF') or {}
        v_policy = str(v_params.get('breaking_change_policy') or 'info').strip().lower()
        if has_breaking and v_policy == 'fail':
            res_code, sev = 'FAIL', 'ERROR'
        elif has_breaking and v_policy == 'warn':
            res_code, sev = 'INCONCLUSIVE', 'WARNING'
        else:
            res_code, sev = 'PASS', 'INFO'
        detail = (
            f'已完成 {len(compared_paths)} 份 Verilog 跨版本模块端口对比：'
            f'{changed_files} 份存在变化（共 {total_items} 项模块/端口差异），{len(compared_paths) - changed_files} 份模块端口一致；仅覆盖轻量端口定义'
            if changed_files
            else f'已完成 {len(compared_paths)} 份 Verilog 跨版本模块端口对比：全部模块端口一致；仅覆盖轻量端口定义'
        )
        summary_chk = {
            'check_id': 'VERILOG_PARTIAL_DIFF',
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
    'name': 'VERILOG_PARTIAL_DIFF',
    'handler': run_verilog_partial_diff,
    'version': '1.1',
    'title': 'Verilog 模块端口对比',
    'description': 'Verilog 轻量模块端口对比（输出汇总与结构化差异；PARTIAL）',
    'required_views': ('VERILOG',),
    'requires_baseline': True,
    'needs_facts': True,
    'category': 'DIFF',
    'param_schema': [BREAKING_POLICY_PARAM],
    'partial_diff_views': ('VERILOG',),
    'excel_diff_mode': 'findings',
    'surface_in_change_brief': False,
    'diff_types': {
        'MODULE_ADDED': {'label_zh': '新增 Module', 'tone': 'ok', 'is_blocker': False, 'nature': 'evolution'},
        'MODULE_REMOVED': {'label_zh': '移除 Module', 'tone': 'fail', 'is_blocker': True, 'nature': 'evolution'},
        'PORT_ADDED': {'label_zh': '新增 Port', 'tone': 'ok', 'is_blocker': False, 'nature': 'evolution'},
        'PORT_REMOVED': {'label_zh': '移除 Port', 'tone': 'fail', 'is_blocker': True, 'nature': 'evolution'},
        'PORT_DIRECTION_CHANGED': {'label_zh': 'Port 方向变化', 'tone': 'warn', 'is_blocker': True, 'nature': 'evolution'},
        'PORT_WIDTH_CHANGED': {'label_zh': 'Port 位宽变化', 'tone': 'warn', 'is_blocker': True, 'nature': 'evolution'},
    },
    'execution_mode': 'deterministic',
    'side_artifact_slots': (),
    'applicability': {},
    'output_kind': 'gate',
}
