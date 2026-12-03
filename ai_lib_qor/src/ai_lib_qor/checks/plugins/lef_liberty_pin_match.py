"""Compare supported scalar signal pin names and directions for matched objects."""
import re

from .lef_macro_diff import _unique

_ANGLE_BUS_RE = re.compile(r'<(\d+(?::\d+)?)>')


def _norm_pin_direction(direction: str | None) -> str:
    raw = ' '.join(str(direction or '').upper().split())
    if raw == 'OUTPUT TRISTATE':
        return 'OUTPUT'
    return raw


def _norm_bus_pin_name(name: str) -> str:
    if '<' not in name or '>' not in name:
        return name
    return _ANGLE_BUS_RE.sub(r'[\1]', name)


def _normalize_pin_map(pins: dict[str, str]) -> tuple[dict[str, str], bool]:
    """Normalize `<N>` bus brackets to `[N]` if collision-free; return `(mapped, normalized)`."""
    mapped: dict[str, str] = {}
    changed = False
    for raw_name, pdir in pins.items():
        norm_name = _norm_bus_pin_name(raw_name)
        if norm_name != raw_name:
            changed = True
        if norm_name in mapped:
            # Collision between e.g. `A<0>` and `A[0]` in the same view: fall back to raw names safely.
            return pins, False
        mapped[norm_name] = pdir
    return mapped, changed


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
            x['name']: _norm_pin_direction(x.get('direction'))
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
    hard_problems = []
    extra_problems = []
    findings = []
    checked_macros = sorted(macros)
    total_signal_pins = 0
    total_lef_pg_pins = 0
    sig_dir_counts = {'INPUT': 0, 'OUTPUT': 0, 'INOUT': 0, 'OTHER': 0}
    macro_pin_summaries: list[str] = []
    skipped_internal_pins = 0
    bus_bracket_normalized = False
    for name, macro in sorted(macros.items()):
        if name not in cells:
            hard_problems.append(f'{name}: Liberty 未找到 Cell')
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
        all_lef_pins = _unique(macro['pins'], 'LEF Pin')
        raw_lp = {
            x['name']: _norm_pin_direction(x.get('direction'))
            for x in all_lef_pins.values()
            if str(x.get('use') or '').upper() not in ('POWER', 'GROUND')
        }
        lef_pg_cnt = len(all_lef_pins) - len(raw_lp)
        all_lib_pins = _unique(cells[name]['pins'], 'Liberty Pin')
        raw_bp = {}
        lib_int_cnt = 0
        for pname, pinfo in all_lib_pins.items():
            pdir = _norm_pin_direction(pinfo.get('direction'))
            if pdir == 'INTERNAL':
                skipped_internal_pins += 1
                lib_int_cnt += 1
                continue
            raw_bp[pname] = pdir
        if not raw_lp or not raw_bp:
            check.update(result='INCONCLUSIVE', coverage='PARTIAL', detail=f'{name}: 未发现可核实的信号 Pin；不能判断一致')
            return check
        lp, lp_normed = _normalize_pin_map(raw_lp)
        bp, bp_normed = _normalize_pin_map(raw_bp)
        if lp_normed or bp_normed:
            bus_bracket_normalized = True
        total_signal_pins += len(lp)
        total_lef_pg_pins += lef_pg_cnt
        m_dirs = {'INPUT': 0, 'OUTPUT': 0, 'INOUT': 0, 'OTHER': 0}
        for pdir in lp.values():
            if pdir in ('INPUT', 'OUTPUT', 'INOUT'):
                sig_dir_counts[pdir] += 1
                m_dirs[pdir] += 1
            else:
                sig_dir_counts['OTHER'] += 1
                m_dirs['OTHER'] += 1
        m_dir_parts = [f'{k} {m_dirs[k]}' for k in ('INPUT', 'OUTPUT', 'INOUT') if m_dirs[k]]
        if m_dirs['OTHER']:
            m_dir_parts.append(f'其他 {m_dirs["OTHER"]}')
        m_pg_txt = f'+PG {lef_pg_cnt}=LEF总{len(all_lef_pins)}' if lef_pg_cnt else ''
        m_int_txt = f'/Lib跳过internal {lib_int_cnt}' if lib_int_cnt else ''
        macro_pin_summaries.append(f'{name}:信号{len(lp)}({"/".join(m_dir_parts)}){m_pg_txt}{m_int_txt}')
        if lp != bp:
            hard_diffs = []
            missing = sorted(set(lp) - set(bp))
            extra = sorted(set(bp) - set(lp))
            direction = [f'{pin}({lp[pin]}→{bp[pin]})' for pin in sorted(set(lp) & set(bp)) if lp[pin] != bp[pin]]
            if missing:
                hard_diffs.append('Liberty 缺少 ' + ', '.join(missing))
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
            if direction:
                hard_diffs.append('方向不一致 ' + ', '.join(direction))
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
            if extra:
                extra_problems.append(f'{name}: Liberty 多出 ' + ', '.join(extra))
                for pin in extra[:40]:
                    findings.append({
                        'view': 'LIBERTY',
                        'path': liberty_key,
                        'object_type': 'PIN',
                        'object_name': f'{name}.{pin}',
                        'diff_type': 'EXTRA_PIN',
                        'old_value': 'MISSING',
                        'new_value': bp[pin],
                        'detail': f'Liberty Cell {name} 多出非 internal 信号 Pin {pin} ({bp[pin]})，LEF 未定义（待人工复核是否为虚拟建模节点或 LEF 漏出端口）',
                    })
            if hard_diffs:
                hard_problems.append(f'{name}: ' + '; '.join(hard_diffs))
    macro_preview = '、'.join(checked_macros[:3]) + (f' 等 {len(checked_macros)} 个' if len(checked_macros) > 3 else '')
    pair_tag = f'LEF {lef_key} ↔ Liberty {liberty_key}'
    dir_bits = [f'{k} {sig_dir_counts[k]}' for k in ('INPUT', 'OUTPUT', 'INOUT') if sig_dir_counts[k]]
    if sig_dir_counts['OTHER']:
        dir_bits.append(f'其他 {sig_dir_counts["OTHER"]}')
    dir_breakdown = f'（{" / ".join(dir_bits)}）' if dir_bits else ''
    reconcile_bits = []
    if total_lef_pg_pins:
        reconcile_bits.append(f'LEF 另含 PG Pin {total_lef_pg_pins} 个（LEF 总 Pin {total_signal_pins + total_lef_pg_pins}）')
    if skipped_internal_pins:
        reconcile_bits.append(f'已按 Liberty 规范跳过 {skipped_internal_pins} 个 internal 内部节点（Liberty 含 internal 共 {total_signal_pins + skipped_internal_pins}）')
    if len(macro_pin_summaries) > 1:
        reconcile_bits.append('分 Macro 构成：' + '；'.join(macro_pin_summaries[:4]) + ('…' if len(macro_pin_summaries) > 4 else ''))
    if bus_bracket_normalized:
        reconcile_bits.append('已归一化总线括号 <> ↔ []')
    internal_note = ('；' + '；'.join(reconcile_bits)) if reconcile_bits else ''
    if hard_problems:
        all_msgs = hard_problems + extra_problems
        check.update(
            result='FAIL',
            severity='ERROR',
            coverage='COMPLETE',
            detail=f'{"; ".join(all_msgs)}（{pair_tag}{internal_note}）',
        )
    elif extra_problems:
        check.update(
            result='INCONCLUSIVE',
            severity='WARNING',
            coverage='COMPLETE',
            detail=f'LEF 信号 Pin 无缺失且方向一致，但 Liberty 多出非 internal Pin，需人工复核：{"; ".join(extra_problems)}（{pair_tag}{internal_note}）',
        )
    else:
        check.update(
            result='PASS',
            severity='INFO',
            coverage='COMPLETE',
            detail=f'已核验 Macro {macro_preview} 共 {total_signal_pins} 个信号 Pin{dir_breakdown}，名称与方向一致（{pair_tag}{internal_note}；未检查 PG Pin 与时序弧）',
        )
    if findings:
        check['findings'] = findings
    return check
