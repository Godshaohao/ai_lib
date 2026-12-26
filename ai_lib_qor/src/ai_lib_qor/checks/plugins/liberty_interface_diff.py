"""Cross-revision Liberty (.lib) interface diff plugin (Cell/Pin presence & direction).

Honest coverage boundary:
- Compares ONLY explicitly parsed Liberty Cell names, Signal Pin names, and Pin directions.
- Does NOT parse or verify timing arcs, slew/load tables, power/leakage tables, or operating_conditions.
- Emits `partial_comparisons` (coverage='PARTIAL') so untouched interfaces with changed source SHA/version
  are explicitly labeled as "接口一致（仅时序/功耗/注释等非接口段变化）" instead of falsely claiming full-file identity.
"""
from __future__ import annotations


def _norm_cell_map(fact: dict) -> dict[str, dict[str, str]]:
    cells: dict[str, dict[str, str]] = {}
    for cell in (fact.get('objects') or {}).get('cells') or ():
        cname = str(cell.get('name') or '').strip()
        if not cname:
            continue
        pmap: dict[str, str] = {}
        for pin in cell.get('pins') or ():
            pname = str(pin.get('name') or '').strip()
            if not pname:
                continue
            pdir = str(pin.get('direction') or '').strip().upper()
            # Keep non-internal pins; ignore internal nodes identically to pin-match rules
            if pdir == 'INTERNAL':
                continue
            pmap[pname] = pdir or 'UNKNOWN'
        cells[cname] = pmap
    return cells


def _norm_operating_conditions(fact: dict) -> dict[str, dict]:
    """Extract normalized operating_conditions `{name: {voltage, temperature, process}}` from Liberty FileFacts."""
    out: dict[str, dict] = {}
    for oc in (fact.get('objects') or {}).get('operating_conditions') or ():
        if not isinstance(oc, dict):
            continue
        name = str(oc.get('name') or 'nominal').strip() or 'nominal'
        vals: dict[str, float] = {}
        for k in ('voltage', 'temperature', 'process'):
            raw = oc.get(k)
            if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                vals[k] = round(float(raw), 6)
        if vals:
            out[name] = vals
    return out


def _fmt_oc_vals(vals: dict[str, float]) -> str:
    bits: list[str] = []
    if 'voltage' in vals:
        v = f'{vals["voltage"]:.3f}'.rstrip('0').rstrip('.')
        bits.append(f'V={v}V')
    if 'temperature' in vals:
        t = f'{vals["temperature"]:g}'
        bits.append(f'T={t}C')
    if 'process' in vals:
        bits.append(f'P={vals["process"]:g}')
    return ', '.join(bits) if bits else '—'


def compare_liberty_interface(old_fact: dict, new_fact: dict) -> dict | None:
    """Compare Cell/Pin interface + operating_conditions between two parsed LIBERTY facts.

    Returns `{added, removed, changed, operating_conditions}` (empty dict if identical),
    or None if coverage is insufficient.
    """
    required = {'CELL_NAME', 'PIN_NAME', 'PIN_DIRECTION'}
    for f in (old_fact, new_fact):
        if str(f.get('view') or '').upper() != 'LIBERTY':
            return None
        if not required.issubset(set(f.get('covered_sections') or ())):
            return None

    old_cells = _norm_cell_map(old_fact)
    new_cells = _norm_cell_map(new_fact)
    added = sorted(set(new_cells) - set(old_cells))
    removed = sorted(set(old_cells) - set(new_cells))
    changed: dict[str, dict] = {}
    for cname in sorted(set(old_cells) & set(new_cells)):
        op = old_cells[cname]
        np = new_cells[cname]
        p_added = sorted(set(np) - set(op))
        p_removed = sorted(set(op) - set(np))
        p_dir = {}
        for pn in sorted(set(op) & set(np)):
            if op[pn] != np[pn]:
                p_dir[pn] = {'old': op[pn], 'new': np[pn]}
        if p_added or p_removed or p_dir:
            entry: dict = {}
            if p_added:
                entry['added'] = p_added
            if p_removed:
                entry['removed'] = p_removed
            if p_dir:
                entry['direction_changed'] = p_dir
            changed[cname] = {'pins': entry}

    # Compare operating_conditions (voltage / temperature / process) when both sides declare them
    old_ocs = _norm_operating_conditions(old_fact)
    new_ocs = _norm_operating_conditions(new_fact)
    oc_changes: dict[str, dict] = {}
    if old_ocs and new_ocs:
        for oc_name in sorted(set(old_ocs) | set(new_ocs)):
            ov = old_ocs.get(oc_name)
            nv = new_ocs.get(oc_name)
            if ov != nv:
                oc_changes[oc_name] = {'old': ov or {}, 'new': nv or {}}

    diff: dict = {}
    if added:
        diff['added'] = added
    if removed:
        diff['removed'] = removed
    if changed:
        diff['changed'] = changed
    if oc_changes:
        diff['operating_conditions'] = oc_changes
    return diff


def run_liberty_interface_diff(ctx: dict) -> dict:
    """Path-mode plugin comparing baseline and target Liberty (.lib) Cell/Pin interfaces & operating conditions."""
    facts = ctx['facts']
    target = ctx['target']
    baseline = ctx['baseline']
    obtain = ctx['obtain']
    params = (ctx.get('plugin_params') or {}).get('LIBERTY_INTERFACE_DIFF') or {}
    breaking_policy = str(params.get('breaking_change_policy') or 'info').strip().lower()
    if breaking_policy not in ('info', 'warn', 'fail'):
        breaking_policy = 'info'

    checks: list[dict] = []
    partial: list[dict] = []
    # Deduplicate identical cross-corner findings by (diff_type, object_name, old_value, new_value)
    dedup_findings: dict[tuple[str, str, str, str], dict] = {}
    compared_paths: list[str] = []
    summary_refs: list[str] = []
    seen_refs: set[str] = set()

    iface_changed_files = 0
    oc_changed_files = 0
    timing_only_files = 0
    identical_source_files = 0
    total_change_items = 0
    has_breaking = False

    def _record_finding(item: dict, path: str, *, breaking: bool = False):
        nonlocal total_change_items, has_breaking
        total_change_items += 1
        if breaking:
            has_breaking = True
        sig = (
            str(item.get('diff_type') or ''),
            str(item.get('object_name') or ''),
            str(item.get('old_value') or ''),
            str(item.get('new_value') or ''),
        )
        ex = dedup_findings.get(sig)
        if ex is None:
            if len(dedup_findings) < 60:
                copy_item = dict(item)
                copy_item['_paths'] = [path]
                dedup_findings[sig] = copy_item
        else:
            if path not in ex['_paths']:
                ex['_paths'].append(path)

    for key, (newpath, newfact) in sorted(facts.items()):
        view, path = key
        if view != 'LIBERTY':
            continue
        previous = baseline.get(key)
        if not previous:
            continue
        try:
            old_rel = previous.get('rel_path') or path
            oldpath, oldfact = obtain('LIBERTY', old_rel, previous)
            diff = compare_liberty_interface(oldfact, newfact)
            if diff is None:
                raise ValueError('Liberty 接口覆盖不足（缺少 CELL_NAME/PIN_NAME/PIN_DIRECTION）')
            compared_paths.append(path)
            for ref in (oldpath.name, newpath.name):
                if ref and ref not in seen_refs and len(summary_refs) < 20:
                    seen_refs.add(ref)
                    summary_refs.append(ref)

            old_sha = str((oldfact.get('source') or {}).get('sha256') or '')
            new_sha = str((newfact.get('source') or {}).get('sha256') or '')
            same_source = bool(old_sha and new_sha and old_sha == new_sha) or (
                not old_sha and previous.get('version') == target[key].get('version')
            )

            if diff:
                has_cell_pin_diff = bool(diff.get('added') or diff.get('removed') or diff.get('changed'))
                has_oc_diff = bool(diff.get('operating_conditions'))
                if has_cell_pin_diff:
                    iface_changed_files += 1
                if has_oc_diff:
                    oc_changed_files += 1
                note_parts = []
                if has_cell_pin_diff:
                    note_parts.append('检测到 Cell/Pin 接口变化')
                if has_oc_diff:
                    note_parts.append('检测到 operating_conditions（电压/温度/工艺）变化')
                note = '；'.join(note_parts) + '（未解析时序/功耗查表）'

                for c in diff.get('added') or ():
                    _record_finding({
                        'view': 'LIBERTY',
                        'path': path,
                        'object_type': 'CELL',
                        'object_name': c,
                        'diff_type': 'CELL_ADDED',
                        'old_value': '无',
                        'new_value': '存在',
                        'detail': f"{previous['version']} → {target[key]['version']}：新增 Cell {c}（{path}）",
                    }, path)
                for c in diff.get('removed') or ():
                    _record_finding({
                        'view': 'LIBERTY',
                        'path': path,
                        'object_type': 'CELL',
                        'object_name': c,
                        'diff_type': 'CELL_REMOVED',
                        'old_value': '存在',
                        'new_value': '无',
                        'detail': f"{previous['version']} → {target[key]['version']}：移除 Cell {c}（{path}）",
                    }, path, breaking=True)
                for cname, cdiff in sorted((diff.get('changed') or {}).items()):
                    pdiff = cdiff.get('pins') or {}
                    for pn in pdiff.get('added') or ():
                        _record_finding({
                            'view': 'LIBERTY',
                            'path': path,
                            'object_type': 'PIN',
                            'object_name': f'{cname}/{pn}',
                            'diff_type': 'PIN_ADDED',
                            'old_value': '无',
                            'new_value': '存在',
                            'detail': f"{previous['version']} → {target[key]['version']}：新增信号 Pin {cname}/{pn}（{path}）",
                        }, path)
                    for pn in pdiff.get('removed') or ():
                        _record_finding({
                            'view': 'LIBERTY',
                            'path': path,
                            'object_type': 'PIN',
                            'object_name': f'{cname}/{pn}',
                            'diff_type': 'PIN_REMOVED',
                            'old_value': '存在',
                            'new_value': '无',
                            'detail': f"{previous['version']} → {target[key]['version']}：移除信号 Pin {cname}/{pn}（{path}）",
                        }, path, breaking=True)
                    for pn, dirs in sorted((pdiff.get('direction_changed') or {}).items()):
                        _record_finding({
                            'view': 'LIBERTY',
                            'path': path,
                            'object_type': 'PIN',
                            'object_name': f'{cname}/{pn}',
                            'diff_type': 'PIN_DIRECTION_CHANGED',
                            'old_value': str(dirs.get('old') or ''),
                            'new_value': str(dirs.get('new') or ''),
                            'detail': f"{previous['version']} → {target[key]['version']}：Pin 方向变更 {dirs.get('old')} → {dirs.get('new')}（{path}）",
                        }, path, breaking=True)
                for oc_name, oc_delta in sorted((diff.get('operating_conditions') or {}).items()):
                    old_s = _fmt_oc_vals(oc_delta.get('old') or {})
                    new_s = _fmt_oc_vals(oc_delta.get('new') or {})
                    _record_finding({
                        'view': 'LIBERTY',
                        'path': path,
                        'object_type': 'OPERATING_CONDITION',
                        'object_name': oc_name,
                        'diff_type': 'OPERATING_CONDITION_CHANGED',
                        'old_value': old_s,
                        'new_value': new_s,
                        'detail': f"{previous['version']} → {target[key]['version']}：.lib 内部 operating_conditions ({oc_name}) 变化 {old_s} → {new_s}（{path}）",
                    }, path, breaking=True)
            else:
                if same_source:
                    identical_source_files += 1
                    note = '源文件与 Cell/Pin 接口完全一致'
                else:
                    timing_only_files += 1
                    note = 'Cell/Pin 接口完全一致（仅时序/功耗/注释等非接口段变化；未解析时序表）'

            p_item = {
                'view': 'LIBERTY',
                'path': path,
                'baseline_version': previous['version'],
                'version': target[key]['version'],
                'coverage': 'PARTIAL',
                'differences': diff,
                'facts_refs': [oldpath.name, newpath.name],
                'note': note,
            }
            if old_rel != path:
                p_item['baseline_path'] = old_rel
            partial.append(p_item)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            checks.append({
                'check_id': 'LIBERTY_INTERFACE_DIFF',
                'scope_file_keys': [path],
                'result': 'INCONCLUSIVE',
                'coverage': 'UNKNOWN',
                'facts_refs': [newpath.name],
                'detail': f'Liberty 基线解析或接口比对失败: {exc}',
            })

    findings: list[dict] = []
    for item in dedup_findings.values():
        paths = item.pop('_paths', [])
        if len(paths) > 1:
            item['detail'] = f'{item["detail"]}（共涉及 {len(paths)} 个 .lib Corner，已去重合并）'
        findings.append(item)

    if compared_paths:
        if iface_changed_files or oc_changed_files:
            chg_bits = []
            if iface_changed_files:
                chg_bits.append(f'{iface_changed_files} 份存在 Cell/Pin 变化')
            if oc_changed_files:
                chg_bits.append(f'{oc_changed_files} 份存在 operating_conditions 电压/温度变化')
            detail = (
                f'已完成 {len(compared_paths)} 份 .lib 跨版本接口对比：'
                f'{"、".join(chg_bits)}（去重后 {len(findings)} 项 / 共 {total_change_items} 项差异），'
                f'{timing_only_files} 份仅时序/功耗/注释变化（接口一致），'
                f'{identical_source_files} 份源文件未变；未解析时序表'
            )
        else:
            detail = (
                f'已完成 {len(compared_paths)} 份 .lib 跨版本接口对比：全部 Cell/Pin 接口一致'
                f'（其中 {timing_only_files} 份仅时序/功耗/注释变化，{identical_source_files} 份源文件未变）；未解析时序表'
            )
        if has_breaking and breaking_policy == 'fail':
            res_code, sev = 'FAIL', 'ERROR'
        elif has_breaking and breaking_policy == 'warn':
            res_code, sev = 'INCONCLUSIVE', 'WARNING'
        else:
            res_code, sev = 'PASS', 'INFO'
        summary_chk = {
            'check_id': 'LIBERTY_INTERFACE_DIFF',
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


from ._shared_params import BREAKING_POLICY_PARAM  # noqa: E402

PLUGIN_SPEC = {
    'name': 'LIBERTY_INTERFACE_DIFF',
    'handler': run_liberty_interface_diff,
    'version': '1.1',
    'title': 'Liberty 跨版本接口对比',
    'description': '跨版本 .lib Cell/Pin 与 operating_conditions 对比（多 Corner 自动去重，支持破坏性变更门禁；PARTIAL）',
    'required_views': ('LIBERTY',),
    'requires_baseline': True,
    'needs_facts': True,
    'category': 'DIFF',
    'param_schema': [BREAKING_POLICY_PARAM],
    'partial_diff_views': ('LIBERTY',),
    'excel_diff_mode': 'findings',
    'surface_in_change_brief': True,
    'change_brief_default_view': 'LIBERTY',
    'change_brief_always_current': False,
    'diff_types': {
        'CELL_ADDED': {'label_zh': '新增 Cell', 'tone': 'ok', 'is_blocker': False, 'nature': 'evolution'},
        'CELL_REMOVED': {'label_zh': '移除 Cell', 'tone': 'fail', 'is_blocker': True, 'nature': 'evolution'},
        'PIN_ADDED': {'label_zh': '新增 Pin', 'tone': 'ok', 'is_blocker': False, 'nature': 'evolution'},
        'PIN_REMOVED': {'label_zh': '移除 Pin', 'tone': 'fail', 'is_blocker': True, 'nature': 'evolution'},
        'PIN_DIRECTION_CHANGED': {'label_zh': 'Pin 方向变化', 'tone': 'fail', 'is_blocker': True, 'nature': 'evolution'},
        'OPERATING_CONDITION_CHANGED': {'label_zh': '工作条件（电压/温度）变化', 'tone': 'fail', 'is_blocker': True, 'nature': 'evolution'},
    },
    'execution_mode': 'deterministic',
    'side_artifact_slots': (),
    'applicability': {},
    'output_kind': 'gate',
}
