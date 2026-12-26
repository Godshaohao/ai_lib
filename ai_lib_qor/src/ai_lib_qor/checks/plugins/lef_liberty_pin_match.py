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


def compare(lef, liberty, lef_key, liberty_key, *, check_pg_pins: bool = False, sampled_out_libs: int = 0):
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
    total_lib_pg_pins = 0
    pg_checked_macros = 0
    pg_skipped_no_lib_pg = 0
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

        if check_pg_pins:
            lef_pg_names = sorted(
                x['name'] for x in all_lef_pins.values()
                if str(x.get('use') or '').upper() in ('POWER', 'GROUND')
            )
            lib_pg_rows = cells[name].get('pg_pins') or []
            lib_pg_names = sorted({str(x.get('name') or '').strip() for x in lib_pg_rows if str(x.get('name') or '').strip()})
            total_lib_pg_pins += len(lib_pg_names)
            if not lib_pg_names and lef_pg_names:
                pg_skipped_no_lib_pg += 1
                extra_problems.append(f'{name}: 开启了 PG Pin 核验，但 Liberty 未定义 pg_pin（LEF 含 {", ".join(lef_pg_names[:6])}）')
                for pg in lef_pg_names[:20]:
                    findings.append({
                        'view': 'LIBERTY',
                        'path': liberty_key,
                        'object_type': 'PG_PIN',
                        'object_name': f'{name}.{pg}',
                        'diff_type': 'MISSING_PG_PIN',
                        'old_value': 'LEF_PG',
                        'new_value': 'MISSING',
                        'detail': f'LEF Macro {name} 定义了 PG Pin {pg}，但 Liberty Cell 未声明任何 pg_pin（若为 NPG 库请关闭 check_pg_pins）',
                    })
            elif lef_pg_names or lib_pg_names:
                pg_checked_macros += 1
                lef_pg_set = set(lef_pg_names)
                lib_pg_set = set(lib_pg_names)
                pg_miss = sorted(lef_pg_set - lib_pg_set)
                pg_extra = sorted(lib_pg_set - lef_pg_set)
                if pg_miss:
                    hard_problems.append(f'{name}: Liberty 缺少 PG Pin ' + ', '.join(pg_miss))
                    for pg in pg_miss[:20]:
                        findings.append({
                            'view': 'LIBERTY',
                            'path': liberty_key,
                            'object_type': 'PG_PIN',
                            'object_name': f'{name}.{pg}',
                            'diff_type': 'MISSING_PG_PIN',
                            'old_value': 'LEF_PG',
                            'new_value': 'MISSING',
                            'detail': f'LEF Macro {name} 存在 PG Pin {pg}，但 Liberty pg_pin 缺失',
                        })
                if pg_extra:
                    extra_problems.append(f'{name}: Liberty 多出 PG Pin ' + ', '.join(pg_extra))
                    for pg in pg_extra[:20]:
                        findings.append({
                            'view': 'LIBERTY',
                            'path': liberty_key,
                            'object_type': 'PG_PIN',
                            'object_name': f'{name}.{pg}',
                            'diff_type': 'EXTRA_PG_PIN',
                            'old_value': 'MISSING',
                            'new_value': 'LIB_PG',
                            'detail': f'Liberty Cell {name} 多出 PG Pin {pg}，LEF 未定义',
                        })
    macro_preview = '、'.join(checked_macros[:3]) + (f' 等 {len(checked_macros)} 个' if len(checked_macros) > 3 else '')
    pair_tag = f'LEF {lef_key} ↔ Liberty {liberty_key}'
    dir_bits = [f'{k} {sig_dir_counts[k]}' for k in ('INPUT', 'OUTPUT', 'INOUT') if sig_dir_counts[k]]
    if sig_dir_counts['OTHER']:
        dir_bits.append(f'其他 {sig_dir_counts["OTHER"]}')
    dir_breakdown = f'（{" / ".join(dir_bits)}）' if dir_bits else ''
    reconcile_bits = []
    if total_lef_pg_pins:
        reconcile_bits.append(f'LEF 另含 PG Pin {total_lef_pg_pins} 个（LEF 总 Pin {total_signal_pins + total_lef_pg_pins}）')
    if check_pg_pins and pg_checked_macros:
        reconcile_bits.append(f'已核验 PG Pin（Liberty pg_pin {total_lib_pg_pins} 个）')
    if skipped_internal_pins:
        reconcile_bits.append(f'已按 Liberty 规范跳过 {skipped_internal_pins} 个 internal 内部节点（Liberty 含 internal 共 {total_signal_pins + skipped_internal_pins}）')
    if len(macro_pin_summaries) > 1:
        reconcile_bits.append('分 Macro 构成：' + '；'.join(macro_pin_summaries[:4]) + ('…' if len(macro_pin_summaries) > 4 else ''))
    if bus_bracket_normalized:
        reconcile_bits.append('已归一化总线括号 <> ↔ []')
    if sampled_out_libs > 0:
        reconcile_bits.append(f'另有 {sampled_out_libs} 份 .lib 因抽样跳过未做 Pin 核验')
    internal_note = ('；' + '；'.join(reconcile_bits)) if reconcile_bits else ''
    pg_caveat = '未检查时序弧' if (check_pg_pins and pg_checked_macros) else '未检查 PG Pin 与时序弧'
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
            detail=f'LEF 信号 Pin 无缺失且方向一致，但存在需人工复核的附加差异：{"; ".join(extra_problems)}（{pair_tag}{internal_note}）',
        )
    else:
        check.update(
            result='PASS',
            severity='INFO',
            coverage='COMPLETE',
            detail=f'已核验 Macro {macro_preview} 共 {total_signal_pins} 个信号 Pin{dir_breakdown}，名称与方向一致（{pair_tag}{internal_note}；{pg_caveat}）',
        )
    if findings:
        check['findings'] = findings
    return check


def run_lef_liberty_pin_match(ctx):
    """Cross-check LEF Macro signal pins against Liberty Cell pins with cautious directory-aware pairing."""
    from ._lef_pairing import run_lef_liberty_pin_match as _run_pairing
    return _run_pairing(ctx, compare_fn=compare, extract_signal_pins_fn=extract_signal_pins)


PLUGIN_SPEC = {
    'name': 'LEF_LIBERTY_PIN_MATCH',
    'handler': run_lef_liberty_pin_match,
    'version': '1.2',
    'title': 'LEF / Liberty 信号 Pin 一致性',
    'description': 'LEF/Liberty 信号 Pin 一致性核验（支持同金属层栈目录消歧、多变体策略与可选 PG Pin 核验）',
    'required_views': ('LEF', 'LIBERTY'),
    'requires_baseline': False,
    'needs_facts': True,
    'category': 'FACTS',
    'param_schema': [
        {
            'key': 'multi_lef_policy',
            'label': '同目录多 LEF 变体策略',
            'type': 'select',
            'default': 'strict',
            'options': [
                {'value': 'strict', 'label': '严格模式 (strict)：无法唯一配对时判无法判定'},
                {'value': 'check_all_variants', 'label': '逐变体核验 (check_all_variants)：逐个 LEF 分别比对'},
            ],
            'help': '当同一金属层栈目录下存在多个候选 LEF 文件时的处理方式。',
        },
        {
            'key': 'check_pg_pins',
            'label': '同时核验 PG Pin（VDD/VSS）一致性',
            'type': 'bool',
            'default': False,
            'help': '开启后，核对 LEF 中 POWER/GROUND 引脚与 Liberty pg_pin 名称是否一致（非 PG 库请保持关闭）。',
        },
        {
            'key': 'lef_include_patterns',
            'label': '仅纳入匹配的 LEF（逗号或换行分隔 glob）',
            'type': 'string_list',
            'default': [],
            'placeholder': '如 *main*.lef, *phy*.lef',
            'help': '留空表示不限制；填写后仅对匹配路径的 LEF 执行配对。',
        },
        {
            'key': 'lef_exclude_patterns',
            'label': '排除匹配的 LEF（逗号或换行分隔 glob）',
            'type': 'string_list',
            'default': [],
            'placeholder': '如 *antenna*, *dummy*, *tech*',
            'help': '常用于排除天线/辅助 LEF 变体，消除无法判定干扰。',
        },
    ],
    'timeline_featured': True,
    'timeline_priority': 30,
    'timeline_key': 'pin_status',
    'excel_diff_mode': 'dedup_cross_corner',
    'blocker_group': {
        'label_zh': '接口未同步',
        'strategy': 'cross_view_pair',
    },
    'scope_display': {
        'pair_format': True,
    },
    'ui_hints': {
        'inline_pairing_diff_types': (
            'AMBIGUOUS_LEF',
            'PIN_CONSISTENT_VARIANT',
            'VARIANT_PIN_CONFLICT',
            'CROSS_DIR_GUARD',
        ),
    },
    'diff_types': {
        'MISSING_CELL': {'label_zh': '缺失 Cell', 'tone': 'fail', 'is_blocker': True, 'nature': 'defect'},
        'MISSING_PIN': {'label_zh': '缺信号 Pin', 'tone': 'fail', 'is_blocker': True, 'nature': 'defect'},
        'EXTRA_PIN': {'label_zh': '多出信号 Pin', 'tone': 'warn', 'is_blocker': False, 'nature': 'defect'},
        'MISSING_PG_PIN': {'label_zh': '缺少 PG Pin', 'tone': 'fail', 'is_blocker': True, 'nature': 'defect'},
        'EXTRA_PG_PIN': {'label_zh': '多出 PG Pin', 'tone': 'warn', 'is_blocker': False, 'nature': 'defect'},
        'DIRECTION_MISMATCH': {'label_zh': 'Pin 方向不一致', 'tone': 'fail', 'is_blocker': True, 'nature': 'defect'},
        'PIN_CONSISTENT_VARIANT': {'label_zh': '候选 LEF（Pin 一致）', 'tone': 'warn', 'is_blocker': False, 'nature': 'defect'},
        'VARIANT_PIN_CONFLICT': {'label_zh': 'LEF 变体 Pin 冲突', 'tone': 'fail', 'is_blocker': True, 'nature': 'defect'},
        'AMBIGUOUS_LEF': {'label_zh': '候选 LEF 不唯一', 'tone': 'warn', 'is_blocker': False, 'nature': 'defect'},
        'CROSS_DIR_GUARD': {'label_zh': '跨目录误配拦截', 'tone': 'warn', 'is_blocker': False, 'nature': 'defect'},
        'STALE_PAIRING_REF': {'label_zh': '配对规则引用失效', 'tone': 'warn', 'is_blocker': False, 'nature': 'defect'},
        'PAIRING_CONFIG_CONFLICT': {'label_zh': '配对规则冲突', 'tone': 'warn', 'is_blocker': False, 'nature': 'defect'},
        'PAIRING_MACRO_DRIFT': {'label_zh': '配对 Macro 漂移', 'tone': 'warn', 'is_blocker': False, 'nature': 'defect'},
    },
    'execution_mode': 'deterministic',
    'side_artifact_slots': (),
    'applicability': {},
    'output_kind': 'gate',
}
