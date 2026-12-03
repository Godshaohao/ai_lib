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


def compare_liberty_interface(old_fact: dict, new_fact: dict) -> dict | None:
    """Compare Cell/Pin interface between two parsed LIBERTY facts.

    Returns `{added, removed, changed}` (empty dict if interface is identical),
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

    diff: dict = {}
    if added:
        diff['added'] = added
    if removed:
        diff['removed'] = removed
    if changed:
        diff['changed'] = changed
    return diff


def run_liberty_interface_diff(ctx: dict) -> dict:
    """Path-mode plugin comparing baseline and target Liberty (.lib) Cell/Pin interfaces."""
    facts = ctx['facts']
    target = ctx['target']
    baseline = ctx['baseline']
    obtain = ctx['obtain']

    checks: list[dict] = []
    partial: list[dict] = []
    findings: list[dict] = []
    compared_paths: list[str] = []
    summary_refs: list[str] = []
    seen_refs: set[str] = set()

    iface_changed_files = 0
    timing_only_files = 0
    identical_source_files = 0
    total_change_items = 0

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
                iface_changed_files += 1
                note = '检测到 Cell/Pin 接口变化（仅覆盖 Cell/Pin 名称与方向；未解析时序/功耗表）'
                for c in diff.get('added') or ():
                    total_change_items += 1
                    if len(findings) < 60:
                        findings.append({
                            'view': 'LIBERTY',
                            'path': path,
                            'object_type': 'CELL',
                            'object_name': c,
                            'diff_type': 'CELL_ADDED',
                            'old_value': '无',
                            'new_value': '存在',
                            'detail': f"{previous['version']} → {target[key]['version']}：新增 Cell {c}（{path}）",
                        })
                for c in diff.get('removed') or ():
                    total_change_items += 1
                    if len(findings) < 60:
                        findings.append({
                            'view': 'LIBERTY',
                            'path': path,
                            'object_type': 'CELL',
                            'object_name': c,
                            'diff_type': 'CELL_REMOVED',
                            'old_value': '存在',
                            'new_value': '无',
                            'detail': f"{previous['version']} → {target[key]['version']}：移除 Cell {c}（{path}）",
                        })
                for cname, cdiff in sorted((diff.get('changed') or {}).items()):
                    pdiff = cdiff.get('pins') or {}
                    for pn in pdiff.get('added') or ():
                        total_change_items += 1
                        if len(findings) < 60:
                            findings.append({
                                'view': 'LIBERTY',
                                'path': path,
                                'object_type': 'PIN',
                                'object_name': f'{cname}/{pn}',
                                'diff_type': 'PIN_ADDED',
                                'old_value': '无',
                                'new_value': '存在',
                                'detail': f"{previous['version']} → {target[key]['version']}：新增信号 Pin {cname}/{pn}（{path}）",
                            })
                    for pn in pdiff.get('removed') or ():
                        total_change_items += 1
                        if len(findings) < 60:
                            findings.append({
                                'view': 'LIBERTY',
                                'path': path,
                                'object_type': 'PIN',
                                'object_name': f'{cname}/{pn}',
                                'diff_type': 'PIN_REMOVED',
                                'old_value': '存在',
                                'new_value': '无',
                                'detail': f"{previous['version']} → {target[key]['version']}：移除信号 Pin {cname}/{pn}（{path}）",
                            })
                    for pn, dirs in sorted((pdiff.get('direction_changed') or {}).items()):
                        total_change_items += 1
                        if len(findings) < 60:
                            findings.append({
                                'view': 'LIBERTY',
                                'path': path,
                                'object_type': 'PIN',
                                'object_name': f'{cname}/{pn}',
                                'diff_type': 'PIN_DIRECTION_CHANGED',
                                'old_value': str(dirs.get('old') or ''),
                                'new_value': str(dirs.get('new') or ''),
                                'detail': f"{previous['version']} → {target[key]['version']}：Pin 方向变更 {dirs.get('old')} → {dirs.get('new')}（{path}）",
                            })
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

    if compared_paths:
        if iface_changed_files:
            detail = (
                f'已完成 {len(compared_paths)} 份 .lib 跨版本接口对比：'
                f'{iface_changed_files} 份存在 Cell/Pin 变化（共 {total_change_items} 项差异），'
                f'{timing_only_files} 份仅时序/功耗/注释变化（接口一致），'
                f'{identical_source_files} 份源文件未变；未解析时序表'
            )
        else:
            detail = (
                f'已完成 {len(compared_paths)} 份 .lib 跨版本接口对比：全部 Cell/Pin 接口一致'
                f'（其中 {timing_only_files} 份仅时序/功耗/注释变化，{identical_source_files} 份源文件未变）；未解析时序表'
            )
        summary_chk = {
            'check_id': 'LIBERTY_INTERFACE_DIFF',
            'scope_file_keys': compared_paths,
            'result': 'PASS',
            'severity': 'INFO',
            'coverage': 'PARTIAL',
            'facts_refs': summary_refs,
            'detail': detail,
        }
        if findings:
            summary_chk['findings'] = findings
        checks.append(summary_chk)

    return {'checks': checks, 'partial_comparisons': partial}
