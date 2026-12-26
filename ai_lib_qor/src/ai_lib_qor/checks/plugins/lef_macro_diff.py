"""Compare only explicitly covered LEF macro size and pin presence facts."""


def _unique(records,label):
    result={}
    for item in records:
        if item['name'] in result:raise ValueError(f'重复 {label}: {item["name"]}')
        result[item['name']]=item
    return result


def compare(old,new):
    required={'MACRO_NAME','MACRO_SIZE','PIN_NAME','PIN_DIRECTION'}
    if any(f['view']!='LEF' or f['parse_status']!='COMPLETE' or not required.issubset(f['covered_sections']) for f in (old,new)):
        return None
    a=_unique(old['objects']['macros'],'Macro');b=_unique(new['objects']['macros'],'Macro');result=[]
    if old['units'].get('distance')!='um' or new['units'].get('distance')!='um': return None
    def add(typ,name,attr,x,y,unit):
        result.append({'object_type':typ,'object_name':name,'attribute':attr,'old_value':x,'new_value':y,'unit':unit,'facts_refs':[old['facts_id'],new['facts_id']]})
    for name in sorted(set(a)^set(b)):add('MACRO',name,'PRESENCE',name in a,name in b,None)
    for name in sorted(set(a)&set(b)):
        if a[name]['size_um']!=b[name]['size_um']: add('MACRO',name,'SIZE',a[name]['size_um'],b[name]['size_um'],'um')
        ap=_unique(a[name]['pins'],'Pin');bp=_unique(b[name]['pins'],'Pin')
        for pin in sorted(set(ap)^set(bp)):add('PIN',name+'/'+pin,'PRESENCE',pin in ap,pin in bp,None)
        for pin in sorted(set(ap)&set(bp)):
            if ap[pin]['direction'].upper()!=bp[pin]['direction'].upper():add('PIN',name+'/'+pin,'DIRECTION',ap[pin]['direction'],bp[pin]['direction'],None)
    return result


def run_lef_macro_diff(ctx):
    """Compare target LEF macros & pins against baseline revision LEF facts."""
    checks, comparisons, changes = [], [], []
    facts = ctx['facts']
    target = ctx['target']
    baseline = ctx['baseline']
    obtain = ctx['obtain']
    for key, (lefpath, leffact) in facts.items():
        if key[0] != 'LEF':
            continue
        previous = baseline.get(key)
        if not previous:
            continue
        try:
            old_rel = previous.get('rel_path') or key[1]
            oldpath, oldfact = obtain('LEF', old_rel, previous)
            old = {**oldfact, 'facts_id': oldpath.name}
            new = {**leffact, 'facts_id': lefpath.name}
            diff = compare(old, new)
            if diff is None:
                raise ValueError('LEF 对比覆盖不足')
            comp_item = {
                'view': 'LEF',
                'path': key[1],
                'baseline_version': previous['version'],
                'version': target[key]['version'],
                'content_status': 'CURRENT_CONTENT_DIFF' if diff else 'CURRENT_CONTENT_MATCH',
                'facts_refs': [oldpath.name, lefpath.name],
            }
            if old_rel != key[1]:
                comp_item['baseline_path'] = old_rel
            comparisons.append(comp_item)
            for item in diff:
                chg_item = {
                    'view': 'LEF',
                    'path': key[1],
                    'baseline_version': previous['version'],
                    'version': target[key]['version'],
                    **item,
                }
                if old_rel != key[1]:
                    chg_item['baseline_path'] = old_rel
                changes.append(chg_item)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            checks.append({
                'check_id': 'LEF_MACRO_DIFF',
                'scope_file_keys': [key[1]],
                'result': 'INCONCLUSIVE',
                'coverage': 'UNKNOWN',
                'facts_refs': [lefpath.name],
                'detail': f'基线解析或比较失败: {exc}',
            })
    if comparisons:
        diff_files = sum(1 for c in comparisons if c.get('content_status') == 'CURRENT_CONTENT_DIFF')
        same_files = len(comparisons) - diff_files
        seen_refs: set[str] = set()
        summary_refs: list[str] = []
        for c in comparisons:
            for ref in c.get('facts_refs') or ():
                if ref and ref not in seen_refs:
                    seen_refs.add(ref)
                    summary_refs.append(ref)
                    if len(summary_refs) >= 20:
                        break
            if len(summary_refs) >= 20:
                break
        detail = (
            f'已完成 {len(comparisons)} 份 LEF 跨版本 Macro/Pin 对比：'
            f'{diff_files} 份存在变化（共 {len(changes)} 项对象/Pin 差异'
            + (f'，明细展示前 40/{len(changes)} 项' if len(changes) > 40 else '')
            + f'），{same_files} 份内容一致；详见对象与接口差异'
            if diff_files
            else f'已完成 {len(comparisons)} 份 LEF 跨版本 Macro/Pin 对比：全部内容一致，无对象或 Pin 变化'
        )

        def _fmt_num(x):
            return f'{x:g}' if isinstance(x, (int, float)) and not isinstance(x, bool) else str(x)

        def _fmt_diff_val(val, unit=None):
            if isinstance(val, bool):
                return '存在' if val else '无'
            if isinstance(val, (list, tuple)) and len(val) == 2:
                u = f' {unit}' if unit else ''
                return f'{_fmt_num(val[0])}×{_fmt_num(val[1])}{u}'
            return '' if val is None else (f'{_fmt_num(val)} {unit}' if unit else _fmt_num(val))

        breaking_kinds = {'MACRO_REMOVED', 'PIN_REMOVED', 'SIZE_CHANGED', 'PIN_DIRECTION_CHANGED'}
        has_breaking = False
        diff_findings = []
        for idx_ch, ch in enumerate(changes):
            otype = str(ch.get('object_type') or 'MACRO').upper()
            attr = str(ch.get('attribute') or 'CHANGED').upper()
            old_raw = ch.get('old_value')
            new_raw = ch.get('new_value')
            unit = ch.get('unit')
            if attr == 'PRESENCE':
                ch_kind = (f'{otype}_ADDED' if new_raw and not old_raw else f'{otype}_REMOVED')
            elif attr == 'SIZE':
                ch_kind = 'SIZE_CHANGED'
            elif attr == 'DIRECTION':
                ch_kind = 'PIN_DIRECTION_CHANGED'
            else:
                ch_kind = attr
            if ch_kind in breaking_kinds:
                has_breaking = True
            if idx_ch < 40:
                diff_findings.append({
                    'view': 'LEF',
                    'path': str(ch.get('path') or ''),
                    'object_type': otype,
                    'object_name': str(ch.get('object_name') or '—'),
                    'diff_type': ch_kind,
                    'old_value': _fmt_diff_val(old_raw, unit),
                    'new_value': _fmt_diff_val(new_raw, unit),
                    'detail': f"{ch.get('baseline_version') or '基线'} → {ch.get('version') or '当前'}：{ch.get('path') or ''}",
                })
        lef_params = (ctx.get('plugin_params') or {}).get('LEF_MACRO_DIFF') or {}
        lef_policy = str(lef_params.get('breaking_change_policy') or 'info').strip().lower()
        if has_breaking and lef_policy == 'fail':
            res_code, sev = 'FAIL', 'ERROR'
        elif has_breaking and lef_policy == 'warn':
            res_code, sev = 'INCONCLUSIVE', 'WARNING'
        else:
            res_code, sev = 'PASS', 'INFO'
        summary_chk = {
            'check_id': 'LEF_MACRO_DIFF',
            'scope_file_keys': [c['path'] for c in comparisons],
            'result': res_code,
            'severity': sev,
            'coverage': 'COMPLETE',
            'facts_refs': summary_refs,
            'detail': detail,
        }
        if diff_findings:
            summary_chk['findings'] = diff_findings
        checks.append(summary_chk)
    return {'checks': checks, 'comparisons': comparisons, 'changes': changes}


from ._shared_params import BREAKING_POLICY_PARAM  # noqa: E402

PLUGIN_SPEC = {
    'name': 'LEF_MACRO_DIFF',
    'handler': run_lef_macro_diff,
    'version': '1.1',
    'title': 'LEF Macro 跨版本对比',
    'description': 'LEF Macro SIZE 与 Pin 跨版本对比（支持可配置破坏性变更门禁）',
    'required_views': ('LEF',),
    'requires_baseline': True,
    'needs_facts': True,
    'category': 'DIFF',
    'param_schema': [BREAKING_POLICY_PARAM],
    'excel_diff_mode': 'changes',
    'surface_in_change_brief': False,
    'diff_types': {
        'SIZE_CHANGED': {'label_zh': '尺寸变化', 'tone': 'warn', 'is_blocker': True, 'nature': 'evolution'},
        'MACRO_ADDED': {'label_zh': '新增 Macro', 'tone': 'ok', 'is_blocker': False, 'nature': 'evolution'},
        'MACRO_REMOVED': {'label_zh': '移除 Macro', 'tone': 'fail', 'is_blocker': True, 'nature': 'evolution'},
        'PIN_ADDED': {'label_zh': '新增 Pin', 'tone': 'ok', 'is_blocker': False, 'nature': 'evolution'},
        'PIN_REMOVED': {'label_zh': '移除 Pin', 'tone': 'fail', 'is_blocker': True, 'nature': 'evolution'},
        'PIN_DIRECTION_CHANGED': {'label_zh': 'Pin 方向变化', 'tone': 'fail', 'is_blocker': True, 'nature': 'evolution'},
    },
    'execution_mode': 'deterministic',
    'side_artifact_slots': (),
    'applicability': {},
    'output_kind': 'gate',
}
