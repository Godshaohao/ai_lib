"""Compare supported scalar signal pin names and directions for matched objects."""
from .lef_macro_diff import _unique


def extract_signal_pins(lef_fact: dict) -> dict[str, dict[str, str]] | None:
    """Extract `{macro_name: {pin_name: DIRECTION}}` for signal pins, or None if coverage is incomplete."""
    req = {'MACRO_NAME', 'PIN_NAME', 'PIN_DIRECTION'}
    if (
        not isinstance(lef_fact, dict)
        or lef_fact.get('view') != 'LEF'
        or lef_fact.get('parse_status') != 'COMPLETE'
        or not req.issubset(set(lef_fact.get('covered_sections') or ()))
    ):
        return None
    try:
        macros = _unique(lef_fact['objects']['macros'], 'Macro')
    except ValueError:
        return None
    out = {}
    for name, macro in sorted(macros.items()):
        try:
            pins = _unique(macro['pins'], 'LEF Pin')
        except ValueError:
            return None
        out[name] = {
            x['name']: x['direction'].upper()
            for x in pins.values()
            if str(x.get('use') or '').upper() not in ('POWER', 'GROUND')
        }
    return out


def compare(lef, liberty, lef_key, liberty_key):
    req = {'PIN_NAME', 'PIN_DIRECTION'}
    check = {
        'check_id': 'LEF_LIBERTY_PIN_MATCH',
        'scope_file_keys': [lef_key, liberty_key],
        'result': 'INCONCLUSIVE',
        'coverage': 'UNKNOWN',
        'facts_refs': [lef['facts_id'], liberty['facts_id']],
        'detail': '无法确认完整的引脚覆盖',
    }
    if lef['view'] != 'LEF' or liberty['view'] != 'LIBERTY':
        raise ValueError('检查需要 LEF 和 Liberty 事实')
    if any(
        f['parse_status'] != 'COMPLETE' or not required.issubset(f['covered_sections'])
        for f, required in ((lef, req | {'MACRO_NAME'}), (liberty, req | {'CELL_NAME'}))
    ):
        check['coverage'] = 'PARTIAL'
        return check
    macros = _unique(lef['objects']['macros'], 'Macro')
    cells = _unique(liberty['objects']['cells'], 'Cell')
    if not macros:
        check['detail'] = 'LEF 没有可确认的 Macro'
        return check
    problems = []
    findings = []
    checked_macros = sorted(macros)
    total_signal_pins = 0
    for name, macro in sorted(macros.items()):
        if name not in cells:
            problems.append(f'{name}: Liberty 未找到 Cell')
            findings.append({
                'view': 'LIBERTY',
                'path': liberty_key,
                'object_type': 'CELL',
                'object_name': name,
                'diff_type': 'MISSING_CELL',
                'old_value': 'LEF_MACRO',
                'new_value': 'MISSING',
                'detail': f'LEF Macro {name} 在对应 Liberty 中未找到同名 Cell',
            })
            continue
        lp = {
            x['name']: x['direction'].upper()
            for x in _unique(macro['pins'], 'LEF Pin').values()
            if str(x.get('use') or '').upper() not in ('POWER', 'GROUND')
        }
        bp = {
            x['name']: x['direction'].upper()
            for x in _unique(cells[name]['pins'], 'Liberty Pin').values()
        }
        if not lp or not bp:
            check.update(result='INCONCLUSIVE', coverage='PARTIAL', detail=f'{name}: 未发现可核实的信号 Pin；不能判断一致')
            return check
        total_signal_pins += len(lp)
        if lp != bp:
            differences = []
            missing = sorted(set(lp) - set(bp))
            extra = sorted(set(bp) - set(lp))
            direction = [f'{pin}({lp[pin]}→{bp[pin]})' for pin in sorted(set(lp) & set(bp)) if lp[pin] != bp[pin]]
            if missing:
                differences.append('Liberty 缺少 ' + ', '.join(missing))
                for pin in missing[:40]:
                    findings.append({
                        'view': 'LIBERTY',
                        'path': liberty_key,
                        'object_type': 'PIN',
                        'object_name': f'{name}.{pin}',
                        'diff_type': 'MISSING_PIN',
                        'old_value': lp[pin],
                        'new_value': 'MISSING',
                        'detail': f'LEF Macro {name} 存在信号 Pin {pin} ({lp[pin]})，但 Liberty 缺失',
                    })
            if extra:
                differences.append('Liberty 多出 ' + ', '.join(extra))
                for pin in extra[:40]:
                    findings.append({
                        'view': 'LIBERTY',
                        'path': liberty_key,
                        'object_type': 'PIN',
                        'object_name': f'{name}.{pin}',
                        'diff_type': 'EXTRA_PIN',
                        'old_value': 'MISSING',
                        'new_value': bp[pin],
                        'detail': f'Liberty Cell {name} 多出信号 Pin {pin} ({bp[pin]})，LEF 未定义',
                    })
            if direction:
                differences.append('方向不一致 ' + ', '.join(direction))
                for pin in sorted(set(lp) & set(bp)):
                    if lp[pin] != bp[pin]:
                        findings.append({
                            'view': 'LIBERTY',
                            'path': liberty_key,
                            'object_type': 'PIN',
                            'object_name': f'{name}.{pin}',
                            'diff_type': 'DIRECTION_MISMATCH',
                            'old_value': lp[pin],
                            'new_value': bp[pin],
                            'detail': f'{name}.{pin} 方向不一致：LEF={lp[pin]}，Liberty={bp[pin]}',
                        })
            problems.append(f'{name}: ' + '; '.join(differences))
    macro_preview = '、'.join(checked_macros[:3]) + (f' 等 {len(checked_macros)} 个' if len(checked_macros) > 3 else '')
    pair_tag = f'LEF {lef_key} ↔ Liberty {liberty_key}'
    check.update(
        result='FAIL' if problems else 'PASS',
        severity='ERROR' if problems else 'INFO',
        coverage='COMPLETE',
        detail=(
            f'{"; ".join(problems)}（{pair_tag}）'
            if problems
            else f'已核验 Macro {macro_preview} 共 {total_signal_pins} 个信号 Pin，名称与方向一致（{pair_tag}；未检查 PG Pin 与时序弧）'
        ),
    )
    if findings:
        check['findings'] = findings
    return check
