"""Shared read-only QoR & FileFacts view models with pluggable View adapters."""
from collections import Counter, OrderedDict
import json
import os
from pathlib import Path
import threading

from ai_lib_qor.application.facts_pool import load_check_bundle, resolve_check_file
from ai_lib_qor.sources.layout import library_folder
from ai_lib_qor.versions.store import read_json, read_json_readonly, validate

_CHECK_VIEW_CACHE_LOCK = threading.Lock()
_CHECK_VIEW_CACHE: OrderedDict = OrderedDict()
_CHECK_VIEW_CACHE_MAX = 32


def _safe_stat_token(path: Path):
    try:
        st = os.stat(path, follow_symlinks=False)
        return (st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)
    except OSError:
        return None


def _check_view_cache_key(work, vendor: str, library: str, check_filename: str):
    """Exact stat fingerprint for `build_check_view` catching check, index, Excel & per-pool blob edits."""
    folder = library_folder(work, vendor, library)
    check_path = resolve_check_file(folder, check_filename)
    check_stat = _safe_stat_token(check_path)
    idx_path = folder / 'file_index.json'
    idx_stat = _safe_stat_token(idx_path)
    if check_stat is None or idx_stat is None:
        return None
    report = read_json_readonly(check_path, 'check_result_path')
    excel_path = (
        check_path.with_suffix('.xlsx')
        if check_path.parent.name == 'log'
        else folder / ('report_' + str(report.get('run_id') or '') + '.xlsx')
    )
    fe = report.get('facts_evidence') or {}
    pool_rels = sorted({
        ev['pool_file']
        for ev in fe.values()
        if isinstance(ev, dict) and ev.get('storage') == 'CONTENT_ADDRESSED_POOL' and isinstance(ev.get('pool_file'), str)
    })
    pool_stats = tuple((rel, _safe_stat_token(folder / rel)) for rel in pool_rels)
    # Include legacy standalone facts stats when report references non-embedded facts
    standalone_stats = ()
    if not fe:
        st_names = sorted({
            Path(f['facts']).name
            for f in (report.get('files') or ())
            if isinstance(f, dict) and f.get('facts')
        })
        if st_names:
            standalone_stats = tuple(
                (n, _safe_stat_token(folder / 'log' / n), _safe_stat_token(folder / n))
                for n in st_names[:128]
            )
    part_stat = None
    if report.get('business_ip'):
        part_stat = (
            _safe_stat_token(folder / 'ip_partition.json'),
            _safe_stat_token(Path(work).resolve() / f'ip_partition_{library}.json'),
        )
    _acc_file = (
        folder / f"accepted_effective__{report['business_ip']}.json"
        if report.get('business_ip')
        else folder / 'accepted_effective.json'
    )
    return (
        str(folder.resolve()),
        check_filename,
        check_stat,
        idx_stat,
        _safe_stat_token(folder / '.file_index_manifest.json'),
        _safe_stat_token(Path(work).resolve() / 'path_sources.json'),
        _safe_stat_token(_acc_file),
        _safe_stat_token(folder / 'log' / 'acceptance_events.jsonl'),
        _safe_stat_token(folder / 'log' / 'review_notes.jsonl'),
        _safe_stat_token(folder / 'delivery'),
        _safe_stat_token(folder / 'formal'),
        _safe_stat_token(folder / 'effective'),
        _safe_stat_token(excel_path),
        _safe_stat_token(check_path.with_suffix('.html')),
        pool_stats,
        standalone_stats,
        part_stat,
    )


def _text(value):
    if value is None:
        return ''
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _view_lef(fact):
    macros = fact.get('objects', {}).get('macros', [])
    macro_rows = []
    pin_rows = []
    dir_counts = Counter()
    for m in macros:
        size = m.get('size_um') or [0, 0]
        w, h = float(size[0]), float(size[1])
        pins = m.get('pins', [])
        m_dirs = Counter((p.get('direction') or 'UNKNOWN').upper() for p in pins)
        dir_counts.update(m_dirs)
        macro_rows.append({
            'name': m['name'],
            'width_um': round(w, 4),
            'height_um': round(h, 4),
            'area_um2': round(w * h, 4),
            'pin_count': len(pins),
            'dir_summary': ', '.join(f'{k} {v}' for k, v in sorted(m_dirs.items())),
        })
        for p in pins:
            pin_rows.append({
                'parent': m['name'],
                'name': p['name'],
                'direction': (p.get('direction') or '').upper(),
                'use': (p.get('use') or 'SIGNAL').upper(),
            })
    return {
        'summary_metrics': [
            {'label': 'Macro 数量', 'value': len(macros)},
            {'label': 'Pin 总数', 'value': len(pin_rows)},
            {'label': 'INPUT / OUTPUT', 'value': f"{dir_counts.get('INPUT', 0)} / {dir_counts.get('OUTPUT', 0)}"},
            {'label': 'INOUT / 其他', 'value': sum(v for k, v in dir_counts.items() if k not in ('INPUT', 'OUTPUT'))},
        ],
        'entities_title': 'Macro 物理概览',
        'entities_columns': ['Macro 名称', '宽度 (um)', '高度 (um)', '面积 (um²)', 'Pin 数', '方向分布'],
        'entities': [
            [r['name'], r['width_um'], r['height_um'], r['area_um2'], r['pin_count'], r['dir_summary']]
            for r in macro_rows
        ],
        'pins_title': 'LEF Pin 明细',
        'pins': pin_rows,
        'pin_directions': sorted({p['direction'] for p in pin_rows if p['direction']}),
        'pin_uses': sorted({p['use'] for p in pin_rows if p['use']}),
        'coverage_note': '已解析 Macro 尺寸与 Pin 名称/方向/用途；不含金属层绕线与 DRC 几何图形。',
    }


def _view_liberty(fact):
    cells = fact.get('objects', {}).get('cells', [])
    cell_rows = []
    pin_rows = []
    dir_counts = Counter()
    for c in cells:
        pins = c.get('pins', [])
        c_dirs = Counter((p.get('direction') or 'UNKNOWN').upper() for p in pins)
        dir_counts.update(c_dirs)
        cell_rows.append({
            'name': c['name'],
            'pin_count': len(pins),
            'dir_summary': ', '.join(f'{k} {v}' for k, v in sorted(c_dirs.items())),
        })
        for p in pins:
            pin_rows.append({
                'parent': c['name'],
                'name': p['name'],
                'direction': (p.get('direction') or '').upper(),
                'use': 'SIGNAL',
            })
    return {
        'summary_metrics': [
            {'label': 'Cell 数量', 'value': len(cells)},
            {'label': '信号 Pin 总数', 'value': len(pin_rows)},
            {'label': 'INPUT / OUTPUT', 'value': f"{dir_counts.get('INPUT', 0)} / {dir_counts.get('OUTPUT', 0)}"},
            {'label': 'INOUT / 其他', 'value': sum(v for k, v in dir_counts.items() if k not in ('INPUT', 'OUTPUT'))},
        ],
        'entities_title': 'Liberty Cell 接口概览',
        'entities_columns': ['Cell 名称', '信号 Pin 数', '方向分布'],
        'entities': [[r['name'], r['pin_count'], r['dir_summary']] for r in cell_rows],
        'pins_title': 'Liberty 信号 Pin 明细',
        'pins': pin_rows,
        'pin_directions': sorted({p['direction'] for p in pin_rows if p['direction']}),
        'pin_uses': [],
        'coverage_note': '当前仅覆盖 CELL_NAME / PIN_NAME / PIN_DIRECTION，未解析 PG Pin、PVT Corner、时序弧或功耗表。',
    }


def _view_verilog(fact):
    modules = fact.get('objects', {}).get('modules', [])
    entity_rows = []
    pin_rows = []
    for m in modules:
        name = m.get('name', '')
        ports = m.get('ports') or m.get('port_names') or []
        entity_rows.append([name, len(ports), _text(m.get('port_directions') or '')])
        if isinstance(ports, list):
            for p in ports:
                if isinstance(p, dict):
                    pin_rows.append({'parent': name, 'name': p.get('name', _text(p)), 'direction': p.get('direction', ''), 'use': 'PORT'})
                else:
                    pin_rows.append({'parent': name, 'name': str(p), 'direction': '', 'use': 'PORT'})
    return {
        'summary_metrics': [
            {'label': 'Module 数量', 'value': len(modules)},
            {'label': '观察端口数', 'value': len(pin_rows)},
            {'label': '解析覆盖', 'value': fact.get('parse_status', 'PARTIAL')},
        ],
        'entities_title': 'Verilog Module 概览（部分解析）',
        'entities_columns': ['Module 名称', '端口数', '方向摘要'],
        'entities': entity_rows,
        'pins_title': 'Module 端口清单',
        'pins': pin_rows,
        'pin_directions': sorted({p['direction'] for p in pin_rows if p['direction']}),
        'pin_uses': [],
        'coverage_note': '仅轻量提取模块与端口声明（PARTIAL），不代表功能逻辑或完整网表已核验。',
    }


def _view_netlist(fact):
    subckts = fact.get('objects', {}).get('subcircuits', [])
    includes = fact.get('objects', {}).get('includes', [])
    entity_rows = []
    pin_rows = []
    for s in subckts:
        name = s.get('name', '')
        ports = s.get('pins') or s.get('ports') or []
        entity_rows.append([name, len(ports), len(s.get('instances', [])) if isinstance(s.get('instances'), list) else '—'])
        if isinstance(ports, list):
            for p in ports:
                pin_rows.append({'parent': name, 'name': str(p), 'direction': '', 'use': 'NET'})
    return {
        'summary_metrics': [
            {'label': 'Subcircuit 数量', 'value': len(subckts)},
            {'label': '观察引脚数', 'value': len(pin_rows)},
            {'label': 'Include 引用数', 'value': len(includes)},
        ],
        'entities_title': f"{fact.get('view', 'NETLIST')} Subcircuit 概览（部分解析）",
        'entities_columns': ['Subcircuit 名称', '引脚数', '子实例数'],
        'entities': entity_rows,
        'pins_title': 'Subcircuit 引脚清单',
        'pins': pin_rows,
        'pin_directions': [],
        'pin_uses': [],
        'includes': includes,
        'coverage_note': '仅轻量提取子电路接口与 .INCLUDE 声明（PARTIAL），不代表完整电路拓扑一致。',
    }


def _view_generic(fact):
    objs = fact.get('objects', {})
    return {
        'summary_metrics': [
            {'label': 'View 类型', 'value': fact.get('view', 'UNKNOWN')},
            {'label': '对象顶层键', 'value': len(objs)},
            {'label': '解析状态', 'value': fact.get('parse_status', 'UNKNOWN')},
        ],
        'entities_title': '对象摘要（通用视图）',
        'entities_columns': ['字段键', '项数 / 类型', '预览'],
        'entities': [
            [k, len(v) if isinstance(v, (list, dict)) else type(v).__name__, _text(v)[:200]]
            for k, v in sorted(objs.items())
        ],
        'pins_title': '',
        'pins': [],
        'pin_directions': [],
        'pin_uses': [],
        'coverage_note': '使用通用对象呈现器展示已解析结构。',
    }


FACTS_VIEW_REGISTRY = {
    'LEF': _view_lef,
    'LIBERTY': _view_liberty,
    'VERILOG': _view_verilog,
    'CDL': _view_netlist,
    'SPICE': _view_netlist,
}


def register_facts_view(view, handler, *, registry=FACTS_VIEW_REGISTRY):
    if not isinstance(view, str) or not view.strip() or not callable(handler):
        raise ValueError('Facts 视图注册参数无效')
    registry[view.upper()] = handler


def build_facts_view(fact_data, *, label=None, registry=FACTS_VIEW_REGISTRY):
    view = fact_data.get('view', 'UNKNOWN')
    adapter = registry.get(view, _view_generic)
    body = adapter(fact_data)
    return {
        'label': label or '',
        'schema_version': fact_data.get('schema_version'),
        'view': view,
        'source': fact_data.get('source', {}),
        'selection': fact_data.get('selection', {}),
        'parsed_at': fact_data.get('parsed_at', ''),
        'parser': fact_data.get('parser', {}),
        'parse_status': fact_data.get('parse_status', 'UNKNOWN'),
        'covered_sections': fact_data.get('covered_sections', []),
        'units': fact_data.get('units', {}),
        **body,
    }


def _extract_pin_map(fact):
    view = fact.get('view')
    objs = fact.get('objects', {})
    pins = {}
    sizes = {}
    if view == 'LEF':
        for m in objs.get('macros', []):
            sizes[m['name']] = m.get('size_um')
            for p in m.get('pins', []):
                pins[(m['name'], p['name'])] = {'direction': (p.get('direction') or '').upper(), 'use': (p.get('use') or 'SIGNAL').upper()}
    elif view == 'LIBERTY':
        for c in objs.get('cells', []):
            for p in c.get('pins', []):
                pins[(c['name'], p['name'])] = {'direction': (p.get('direction') or '').upper(), 'use': 'SIGNAL'}
    elif view == 'VERILOG':
        for m in objs.get('modules', []):
            for p in (m.get('ports') or m.get('port_names') or []):
                pname = p.get('name', str(p)) if isinstance(p, dict) else str(p)
                pdir = p.get('direction', '') if isinstance(p, dict) else ''
                pins[(m.get('name', ''), pname)] = {'direction': pdir, 'use': 'PORT'}
    elif view in ('CDL', 'SPICE'):
        for s in objs.get('subcircuits', []):
            for p in (s.get('pins') or s.get('ports') or []):
                pins[(s.get('name', ''), str(p))] = {'direction': '', 'use': 'NET'}
    return sizes, pins


def build_facts_diff(old_fact, new_fact, *, old_label=None, new_label=None):
    if old_fact.get('view') != new_fact.get('view'):
        raise ValueError('只能对比相同 View 的 FileFacts')
    old_sizes, old_pins = _extract_pin_map(old_fact)
    new_sizes, new_pins = _extract_pin_map(new_fact)

    size_diffs = []
    for name in sorted(old_sizes.keys() | new_sizes.keys()):
        o, n = old_sizes.get(name), new_sizes.get(name)
        status = 'ADDED' if o is None else ('REMOVED' if n is None else ('CHANGED' if o != n else 'UNCHANGED'))
        size_diffs.append({'name': name, 'old': o, 'new': n, 'status': status})

    pin_diffs = []
    counts = Counter()
    for parent, pname in sorted(old_pins.keys() | new_pins.keys()):
        o, n = old_pins.get((parent, pname)), new_pins.get((parent, pname))
        if o is None:
            status = 'ADDED'
        elif n is None:
            status = 'REMOVED'
        elif o['direction'] != n['direction']:
            status = 'DIRECTION_CHANGED'
        elif o['use'] != n['use']:
            status = 'USE_CHANGED'
        else:
            status = 'UNCHANGED'
        counts[status] += 1
        pin_diffs.append({
            'parent': parent,
            'name': pname,
            'status': status,
            'old_direction': o['direction'] if o else '',
            'new_direction': n['direction'] if n else '',
            'old_use': o['use'] if o else '',
            'new_use': n['use'] if n else '',
        })

    old_src = old_fact.get('source', {})
    new_src = new_fact.get('source', {})
    same_source = bool(
        old_src.get('absolute_path')
        and old_src.get('absolute_path') == new_src.get('absolute_path')
        and old_src.get('version') == new_src.get('version')
    )
    return {
        'view': new_fact.get('view'),
        'old_label': old_label or '',
        'new_label': new_label or '',
        'old_source': old_src,
        'new_source': new_src,
        'same_source': same_source,
        'size_diffs': size_diffs,
        'pin_diffs': pin_diffs,
        'counts': {
            'total': len(pin_diffs),
            'changed': len(pin_diffs) - counts['UNCHANGED'],
            'ADDED': counts['ADDED'],
            'REMOVED': counts['REMOVED'],
            'DIRECTION_CHANGED': counts['DIRECTION_CHANGED'],
            'USE_CHANGED': counts['USE_CHANGED'],
            'UNCHANGED': counts['UNCHANGED'],
        },
    }


def load_fact_object(work, vendor, library, *, name=None, check=None, ref=None, bundle=None):
    """Safely load a FileFacts JSON either from standalone disk file or embedded CheckResult evidence."""
    folder = library_folder(work, vendor, library)
    if check and ref:
        if bundle is None:
            if str(check).startswith('formal_check_'):
                from ai_lib_qor.application.formal_checks import load_formal_check_bundle
                bundle = load_formal_check_bundle(work, vendor, library, check)
            else:
                bundle = load_check_bundle(work, vendor, library, check)
        fact = bundle['facts'].get(ref) or bundle['facts'].get(Path(ref).name)
        if not fact:
            raise ValueError('指定的 FileFacts 证据不可用或不在本次检查记录中')
        return fact, Path(ref).name, None
    if name:
        if '/' in name or '\\' in name or name in ('', '.', '..'):
            raise ValueError('事实文件名不安全')
        for base in (folder / 'log', folder):
            if base.is_symlink():
                continue
            path = base / name
            if path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(folder.resolve()):
                data = read_json(path, 'file_facts_path')
                return data, path.name, path
        raise ValueError('FileFacts 文件不存在')
    raise ValueError('必须指定事实文件名或检查结果引用')


def build_check_view(work, vendor, library, check_filename, *, live_index=None):
    """Unified read-only single-revision comparison & QoR view combining FileIndex + CheckResult."""
    cache_key = None
    try:
        cache_key = _check_view_cache_key(work, vendor, library, check_filename)
    except (OSError, ValueError, TypeError, KeyError):
        cache_key = None
    if cache_key is not None:
        with _CHECK_VIEW_CACHE_LOCK:
            cached = _CHECK_VIEW_CACHE.get(cache_key)
            if cached is not None:
                _CHECK_VIEW_CACHE.move_to_end(cache_key)
                return cached

    bundle = load_check_bundle(work, vendor, library, check_filename, live_index=live_index, hydrate_facts=False)
    report = bundle['report']
    index = bundle['index']
    facts_map = bundle['facts']
    revision = report['revision']
    baseline = report.get('baseline')

    parsed_by_key = {(f['view'], f['path']): f for f in report.get('files', [])}
    comp_by_key = {(c['view'], c['path']): c for c in report.get('comparisons', [])}
    partial_by_key = {(c['view'], c['path']): c for c in report.get('partial_comparisons', [])}
    relocated_old_keys = {
        (f['view'], f['relocated_from'])
        for f in report.get('files', [])
        if isinstance(f, dict) and f.get('relocated_from')
    }

    file_rows = []
    source_counts = Counter()
    parse_counts = Counter()

    for view, group in index['views'].items():
        for path, hist in group.items():
            raw_hist = hist.get('raw') or []
            raw_path_by_ver = {
                str(r.get('version') or ''): str(r.get('path') or '')
                for r in raw_hist
                if isinstance(r, dict) and r.get('version') and r.get('path')
            }
            curr = next((x for x in hist['effective'] if x['revision'] == revision), None)
            finfo = parsed_by_key.get((view, path))
            reloc_from = finfo.get('relocated_from') if isinstance(finfo, dict) else None
            if not curr and (view, path) in relocated_old_keys:
                # Replaced via logical-key relocation; surfaced on the destination path with baseline_raw_path intact
                continue
            if reloc_from:
                old_hist = group.get(reloc_from) or {}
                b_ver_hint = (finfo.get('baseline_version') if isinstance(finfo, dict) else None) or ''
                if baseline and baseline != '__prev_file__':
                    prev = next((x for x in (old_hist.get('effective') or []) if x['revision'] == baseline), None)
                else:
                    prev = None
                if prev is None and b_ver_hint:
                    old_raw_map = {
                        str(r.get('version') or ''): str(r.get('path') or '')
                        for r in (old_hist.get('raw') or [])
                        if isinstance(r, dict) and r.get('version') and r.get('path')
                    }
                    prev = {'version': b_ver_hint, 'path': old_raw_map.get(b_ver_hint, '')}
            elif baseline == '__prev_file__':
                comp_hit = comp_by_key.get((view, path)) or partial_by_key.get((view, path))
                if comp_hit and comp_hit.get('baseline_version'):
                    prev = {'version': comp_hit['baseline_version']}
                elif curr is not None:
                    pos = next((i for i, r in enumerate(raw_hist) if r.get('version') == curr['version']), -1)
                    prev = {'version': raw_hist[pos - 1]['version']} if pos > 0 else None
                else:
                    prev = None
            else:
                prev = next((x for x in hist['effective'] if x['revision'] == baseline), None) if baseline else None
            if not curr and not prev:
                continue
            if curr and not prev:
                src_status = 'CURRENT' if (not baseline or baseline == '__prev_file__') else 'NEW'
            elif prev and not curr:
                src_status = 'REMOVED'
            elif not reloc_from and curr['version'] == prev['version']:
                src_status = 'INHERITED'
            else:
                src_status = 'UPDATED'
            source_counts[src_status] += 1

            p_status = finfo['status'] if finfo else ('REMOVED' if src_status == 'REMOVED' else 'NOT_CHECKED')
            parse_counts[p_status] += 1

            id_state = finfo.get('identity_state') if isinstance(finfo, dict) else None
            fp_level = finfo.get('fingerprint_level') if isinstance(finfo, dict) else None
            from .single_rev_summary import identity_state_label
            id_state_zh = identity_state_label(id_state)

            comp = comp_by_key.get((view, path))
            pcomp = partial_by_key.get((view, path))
            if comp:
                content_status = comp['content_status']
                compare_refs = comp.get('facts_refs') or []
            elif pcomp:
                content_status = 'PARTIAL_DIFF' if pcomp.get('differences') else 'PARTIAL_MATCH'
                compare_refs = pcomp.get('facts_refs') or []
            elif id_state in ('RELOCATED_UNCHANGED', 'RELOCATED_QUICK_MATCH', 'MODIFIED', 'UNPAIRED_AMBIGUOUS'):
                content_status = id_state
                compare_refs = []
            else:
                content_status = 'NOT_COMPARED'
                compare_refs = []

            fact_ref = Path(finfo['facts']).name if (finfo and finfo.get('facts')) else None
            has_fact = bool(fact_ref and (fact_ref in facts_map or (finfo and finfo.get('facts') in facts_map)))
            can_compare = len(compare_refs) == 2 and all(
                (r in facts_map or Path(r).name in facts_map) for r in compare_refs
            )

            t_ver = curr['version'] if curr else ''
            b_ver = prev['version'] if prev else ''
            t_raw_path = (str(curr.get('path') or '') if isinstance(curr, dict) else '') or raw_path_by_ver.get(t_ver, '')
            b_raw_path = (str(prev.get('path') or '') if isinstance(prev, dict) else '') or raw_path_by_ver.get(b_ver, '')

            file_rows.append({
                'view': view,
                'path': path,
                'source_status': src_status,
                'baseline_version': b_ver,
                'target_version': t_ver,
                'baseline_raw_path': b_raw_path,
                'target_raw_path': t_raw_path,
                'relocated_from': reloc_from,
                'identity_state': id_state,
                'identity_state_zh': id_state_zh,
                'fingerprint_level': fp_level,
                'parse_status': p_status,
                'parse_note': finfo['note'] if finfo else '',
                'content_status': content_status,
                'fact_ref': fact_ref if has_fact else None,
                'compare_old': Path(compare_refs[0]).name if can_compare else None,
                'compare_new': Path(compare_refs[1]).name if can_compare else None,
            })

    from ai_lib_qor.checks.path_plugins import PATH_CHECK_PLUGIN_META, evaluate_check_verdict
    verdict = evaluate_check_verdict(report)
    q_code, q_cls, q_text = verdict['code'], verdict['cls'], verdict['text']

    facts_ev = report.get('facts_evidence') if isinstance(report.get('facts_evidence'), dict) else {}
    checks_out = []
    for c in report.get('checks', []):
        refs = []
        for r in (c.get('facts_refs') or []):
            rname = Path(r).name
            fobj = facts_map.get(r) or facts_map.get(rname)
            ev_meta = facts_ev.get(r) or facts_ev.get(rname) or {}
            src_info = (fobj.get('source') if isinstance(fobj, dict) else None) or (ev_meta.get('source') if isinstance(ev_meta, dict) else None) or {}
            src_rel = src_info.get('relative_path') or ''
            src_view = (fobj.get('view') if isinstance(fobj, dict) else None) or (ev_meta.get('view') if isinstance(ev_meta, dict) else None) or ''
            src_ver = src_info.get('version') or ''
            if src_rel:
                base_name = Path(src_rel).name
                label = f'{base_name} ({src_view})' if src_view else base_name
                if src_ver:
                    label = f'{label} · {src_ver}'
            else:
                label = rname
            refs.append({
                'name': rname,
                'label': label,
                'available': (r in facts_map or rname in facts_map),
            })
        meta = PATH_CHECK_PLUGIN_META.get(c['check_id'], {})
        description = meta.get('description')
        category = meta.get('category') or ('MANIFEST' if c.get('coverage') == 'MANIFEST' else 'FACTS')
        checks_out.append({**c, 'description': description, 'category': category, 'resolved_refs': refs})

    excel_path = bundle['check_path'].with_suffix('.xlsx') if bundle['check_path'].parent.name == 'log' else bundle['folder'] / ('report_' + report['run_id'] + '.xlsx')
    excel_cached = excel_path.is_file()

    # Build per-View parse & content-diff coverage bars for HTML visualization
    tooling = report.get('tooling') if isinstance(report.get('tooling'), dict) else {}
    skipped_set = {str(v).upper() for v in (tooling.get('skipped_views') or [])}
    vc_map: dict[str, dict] = {}
    for row in file_rows:
        vk = row['view']
        b = vc_map.setdefault(vk, {
            'view': vk,
            'total': 0,
            'parsed': 0,
            'failed': 0,
            'not_checked': 0,
            'diff_count': 0,
            'is_skipped_policy': vk.upper() in skipped_set,
        })
        b['total'] += 1
        ps = row['parse_status']
        if ps == 'PARSED':
            b['parsed'] += 1
        elif ps == 'FAILED':
            b['failed'] += 1
        else:
            b['not_checked'] += 1
        if row['content_status'] in ('CURRENT_CONTENT_DIFF', 'PARTIAL_DIFF'):
            b['diff_count'] += 1
    view_coverage = []
    for vk in sorted(vc_map):
        b = vc_map[vk]
        tot = b['total'] or 1
        b['parsed_pct'] = round(b['parsed'] * 100.0 / tot, 1)
        b['failed_pct'] = round(b['failed'] * 100.0 / tot, 1)
        view_coverage.append(b)

    focus_files = [
        r for r in file_rows
        if r['parse_status'] == 'FAILED'
        or r['content_status'] in ('CURRENT_CONTENT_DIFF', 'PARTIAL_DIFF')
        or r['source_status'] in ('NEW', 'UPDATED', 'REMOVED')
    ]

    from ai_lib_qor.application.formal_health import evaluate_formal_alignment
    from ai_lib_qor.application.path_config import effective_accepted_findings
    from ._report_enrichment import (
        build_delivery_delta_summary,
        build_root_cause_summary,
        build_version_change_brief,
        extract_readme_digest_for_report,
    )
    formal_alignment = evaluate_formal_alignment(index, revision, max_items=100)
    delivery_delta = build_delivery_delta_summary(file_rows, report)
    chg_paths = delivery_delta['changed_paths'] if delivery_delta['mode'] != 'STATIC' else None
    waivers = effective_accepted_findings(work, vendor, library)
    root_cause_summary = build_root_cause_summary(checks_out, changed_paths=chg_paths, waivers=waivers)
    doc_digest = extract_readme_digest_for_report(index, revision)
    html_path = bundle['check_path'].with_suffix('.html') if bundle['check_path'].parent.name == 'log' else bundle['folder'] / ('report_' + report['run_id'] + '.html')
    html_cached = not html_path.is_symlink() and html_path.is_file()

    # Resolve real delivery source_version for this revision (zero extra disk I/O)
    deliv_order = {}
    for i, d in enumerate(index.get('deliveries') or ()):
        dk = d.get('version') if isinstance(d, dict) else d
        if isinstance(dk, str) and dk:
            deliv_order[dk] = i
    source_version = ''
    best_ord = -1
    for r in file_rows:
        tv = r.get('target_version') or ''
        if tv:
            ord_i = deliv_order.get(tv, -1)
            if ord_i >= best_ord:
                best_ord = ord_i
                source_version = tv
    macro_hint = {
        'lef_parsed': sum(1 for r in file_rows if r['view'] == 'LEF' and r['parse_status'] == 'PARSED' and r.get('fact_ref')),
        'lib_parsed': sum(1 for r in file_rows if r['view'] == 'LIBERTY' and r['parse_status'] == 'PARSED' and r.get('fact_ref')),
        'verilog_parsed': sum(1 for r in file_rows if r['view'] == 'VERILOG' and r['parse_status'] == 'PARSED' and r.get('fact_ref')),
    }
    # Derive delivery root absolute directories from saved paths (zero extra disk I/O)
    def _delivery_root(abs_p: str, rel_p: str) -> str:
        ap = str(abs_p or '').rstrip('/')
        rp = str(rel_p or '').lstrip('/')
        if not ap:
            return ''
        if rp and ap.endswith('/' + rp):
            return ap[:-(len(rp) + 1)]
        return str(Path(ap).parent)

    target_dir_counts: dict[tuple[str, str], int] = {}
    base_dir_counts: dict[tuple[str, str], int] = {}
    for r in file_rows:
        t_root = _delivery_root(r.get('target_raw_path') or '', r.get('path') or '')
        if t_root and r.get('target_version'):
            k_t = (r['target_version'], t_root)
            target_dir_counts[k_t] = target_dir_counts.get(k_t, 0) + 1
        b_root = _delivery_root(r.get('baseline_raw_path') or '', r.get('path') or '')
        if b_root and r.get('baseline_version') and r.get('baseline_version') != r.get('target_version'):
            k_b = (r['baseline_version'], b_root)
            base_dir_counts[k_b] = base_dir_counts.get(k_b, 0) + 1
    # Fallback baseline dirs if all files were inherited (baseline == target)
    if not base_dir_counts and baseline:
        for r in file_rows:
            b_root = _delivery_root(r.get('baseline_raw_path') or '', r.get('path') or '')
            if b_root and r.get('baseline_version'):
                k_b = (r['baseline_version'], b_root)
                base_dir_counts[k_b] = base_dir_counts.get(k_b, 0) + 1

    target_dirs_sorted = sorted(
        target_dir_counts.items(),
        key=lambda kv: (0 if kv[0][0] == source_version else 1, -deliv_order.get(kv[0][0], -1), -kv[1]),
    )
    base_dirs_sorted = sorted(
        base_dir_counts.items(),
        key=lambda kv: (-kv[1], -deliv_order.get(kv[0][0], -1)),
    )
    raw_dir_summary = {
        'target_version': target_dirs_sorted[0][0][0] if target_dirs_sorted else source_version,
        'target_primary_dir': target_dirs_sorted[0][0][1] if target_dirs_sorted else '',
        'target_primary_files': target_dirs_sorted[0][1] if target_dirs_sorted else 0,
        'target_extra_dirs': [
            {'version': v, 'dir': d, 'files': cnt}
            for (v, d), cnt in target_dirs_sorted[1:]
        ],
        'baseline_version': base_dirs_sorted[0][0][0] if base_dirs_sorted else '',
        'baseline_primary_dir': base_dirs_sorted[0][0][1] if base_dirs_sorted else '',
        'baseline_primary_files': base_dirs_sorted[0][1] if base_dirs_sorted else 0,
        'baseline_extra_dirs': [
            {'version': v, 'dir': d, 'files': cnt}
            for (v, d), cnt in base_dirs_sorted[1:]
        ],
    }

    change_brief = build_version_change_brief(
        report,
        file_rows=file_rows,
        checks=checks_out,
        source_version=source_version,
    )
    from ai_lib_qor.application.path_acceptance import acceptance_status
    from ai_lib_qor.application.path_config import effective_diff_command, effective_pvt_rc_custom_rules
    from ._report_enrichment import build_pvt_inventory_for_report
    from .single_rev_summary import build_single_revision_summary
    try:
        _acc_doc = acceptance_status(work, vendor, library, business_ip=report.get('business_ip'), limit=3)
    except (OSError, ValueError, TypeError, KeyError):
        _acc_doc = None
    try:
        _pvt_brief = build_pvt_inventory_for_report(
            report,
            index,
            custom_rules=effective_pvt_rc_custom_rules(work, vendor, library),
        )
    except (OSError, ValueError, TypeError, KeyError):
        _pvt_brief = None
    single_rev_summary = build_single_revision_summary(
        report,
        index,
        work=work,
        acceptance=_acc_doc,
        formal_alignment=formal_alignment,
        pvt_inventory=_pvt_brief,
        raw_dir_summary=raw_dir_summary,
        source_version=source_version,
        current_check_name=bundle['check_path'].name,
        include_future_revisions=True,
        diff_command=effective_diff_command(work),
    )

    result = {
        'vendor': vendor,
        'library': library,
        'business_ip': report.get('business_ip'),
        'ip_type': report.get('ip_type'),
        'track_id': report.get('track_id'),
        'source_version': source_version,
        'raw_dir_summary': raw_dir_summary,
        'identity_summary': report.get('identity_summary'),
        'single_rev_summary': single_rev_summary,
        'macro_hint': macro_hint,
        'change_brief': change_brief,
        'check_name': bundle['check_path'].name,
        'excel_name': excel_path.name if (excel_cached or bundle['check_path'].parent.name == 'log') else None,
        'excel_cached': excel_cached,
        'html_name': html_path.name if (html_cached or bundle['check_path'].parent.name == 'log') else None,
        'html_cached': html_cached,
        'report': report,
        'quality': {'code': q_code, 'cls': q_cls, 'text': q_text},
        'formal_alignment': formal_alignment,
        'delivery_delta': {k: (sorted(v) if isinstance(v, set) else v) for k, v in delivery_delta.items()},
        'doc_digest': doc_digest,
        'root_cause_summary': root_cause_summary,
        'unavailable_facts': bundle['unavailable_facts'],
        'source_counts': dict(source_counts),
        'parse_counts': dict(parse_counts),
        'view_coverage': view_coverage,
        'focus_files': focus_files,
        'file_rows': file_rows,
        'checks': checks_out,
        'changes': report.get('changes', []),
        'partial_comparisons': report.get('partial_comparisons', []),
        'views_present': sorted({r['view'] for r in file_rows}),
    }
    if cache_key is not None:
        with _CHECK_VIEW_CACHE_LOCK:
            _CHECK_VIEW_CACHE[cache_key] = result
            _CHECK_VIEW_CACHE.move_to_end(cache_key)
            while len(_CHECK_VIEW_CACHE) > _CHECK_VIEW_CACHE_MAX:
                _CHECK_VIEW_CACHE.popitem(last=False)
    return result


def build_formal_check_view(work, vendor: str, library: str, check_filename: str, *, live_index=None) -> dict:
    """Shared read-only view model for a saved `log/formal_check_*.json` Formal NL snapshot check."""
    from ai_lib_qor.application.formal_checks import load_formal_check_bundle
    from ai_lib_qor.checks.path_plugins import PATH_CHECK_PLUGIN_META, evaluate_check_verdict

    bundle = load_formal_check_bundle(work, vendor, library, check_filename, live_index=live_index, hydrate_facts=False)
    report = bundle['report']
    facts_map = bundle['facts']
    comp_by_key = {(c['view'], c['path']): c for c in report.get('comparisons', [])}
    partial_by_key = {(c['view'], c['path']): c for c in report.get('partial_comparisons', [])}

    file_rows = []
    parse_counts = Counter()
    for finfo in report.get('files', []):
        view = finfo['view']
        path = finfo['path']
        p_status = finfo.get('status') or 'NOT_CHECKED'
        parse_counts[p_status] += 1
        comp = comp_by_key.get((view, path))
        pcomp = partial_by_key.get((view, path))
        if comp:
            content_status = comp['content_status']
            compare_refs = comp.get('facts_refs') or []
        elif pcomp:
            content_status = 'PARTIAL_DIFF' if pcomp.get('differences') else 'PARTIAL_MATCH'
            compare_refs = pcomp.get('facts_refs') or []
        else:
            content_status = 'NOT_COMPARED'
            compare_refs = []
        fact_ref = Path(finfo['facts']).name if finfo.get('facts') else None
        has_fact = bool(fact_ref and (fact_ref in facts_map or finfo.get('facts') in facts_map))
        can_compare = len(compare_refs) == 2 and all(
            (r in facts_map or Path(r).name in facts_map) for r in compare_refs
        )
        formal_root = str(report.get('formal_root') or '').rstrip('/')
        lpath_raw = str(finfo.get('link_path') or '')
        full_nl_p = f'{formal_root}/{lpath_raw.lstrip("/")}' if (formal_root and lpath_raw) else lpath_raw
        file_rows.append({
            'view': view,
            'path': path,
            'link_path': lpath_raw,
            'full_nl_path': full_nl_p,
            'source_status': 'CURRENT',
            'baseline_version': comp.get('baseline_version', '') if comp else (pcomp.get('baseline_version', '') if pcomp else ''),
            'target_version': finfo.get('version') or '',
            'parse_status': p_status,
            'parse_note': finfo.get('note') or '',
            'content_status': content_status,
            'fact_ref': fact_ref if has_fact else None,
            'compare_old': Path(compare_refs[0]).name if can_compare else None,
            'compare_new': Path(compare_refs[1]).name if can_compare else None,
        })

    verdict = evaluate_check_verdict(report)
    facts_ev = report.get('facts_evidence') if isinstance(report.get('facts_evidence'), dict) else {}
    checks_out = []
    for c in report.get('checks', []):
        refs = []
        for r in (c.get('facts_refs') or []):
            rname = Path(r).name
            fobj = facts_map.get(r) or facts_map.get(rname)
            ev_meta = facts_ev.get(r) or facts_ev.get(rname) or {}
            src_info = (fobj.get('source') if isinstance(fobj, dict) else None) or (ev_meta.get('source') if isinstance(ev_meta, dict) else None) or {}
            src_rel = src_info.get('relative_path') or ''
            src_view = (fobj.get('view') if isinstance(fobj, dict) else None) or (ev_meta.get('view') if isinstance(ev_meta, dict) else None) or ''
            src_ver = src_info.get('version') or ''
            if src_rel:
                base_name = Path(src_rel).name
                label = f'{base_name} ({src_view})' if src_view else base_name
                if src_ver:
                    label = f'{label} · {src_ver}'
            else:
                label = rname
            refs.append({
                'name': rname,
                'label': label,
                'available': (r in facts_map or rname in facts_map),
            })
        meta = PATH_CHECK_PLUGIN_META.get(c['check_id'], {})
        description = meta.get('description') or ('Formal 快照同路径多链接冲突检查' if c['check_id'] == 'FORMAL_SNAPSHOT_LINK_CONFLICT' else c['check_id'])
        category = meta.get('category') or ('MANIFEST' if c.get('coverage') == 'MANIFEST' else 'FACTS')
        checks_out.append({**c, 'description': description, 'category': category, 'resolved_refs': refs})

    tooling = report.get('tooling') if isinstance(report.get('tooling'), dict) else {}
    skipped_set = {str(v).upper() for v in (tooling.get('skipped_views') or [])}
    vc_map: dict[str, dict] = {}
    for row in file_rows:
        vk = row['view']
        b = vc_map.setdefault(vk, {
            'view': vk,
            'total': 0,
            'parsed': 0,
            'failed': 0,
            'not_checked': 0,
            'diff_count': 0,
            'is_skipped_policy': vk.upper() in skipped_set,
        })
        b['total'] += 1
        if row['parse_status'] == 'PARSED':
            b['parsed'] += 1
        elif row['parse_status'] == 'FAILED':
            b['failed'] += 1
        else:
            b['not_checked'] += 1
        if row['content_status'] in ('CURRENT_CONTENT_DIFF', 'PARTIAL_DIFF'):
            b['diff_count'] += 1
    view_coverage = []
    for vk in sorted(vc_map):
        b = vc_map[vk]
        tot = b['total'] or 1
        b['parsed_pct'] = round(b['parsed'] * 100.0 / tot, 1)
        b['failed_pct'] = round(b['failed'] * 100.0 / tot, 1)
        view_coverage.append(b)

    excel_path = bundle['check_path'].with_suffix('.xlsx')
    excel_cached = excel_path.is_file() and not excel_path.is_symlink()
    formal_alignment = None
    b_idx = bundle.get('index')
    if isinstance(b_idx, dict) and b_idx.get('revisions'):
        from ai_lib_qor.application.formal_health import evaluate_formal_alignment
        latest_rev = b_idx['revisions'][-1]
        obs_st = (report.get('formal_health') or {}).get('observation_status')
        formal_alignment = evaluate_formal_alignment(
            b_idx,
            latest_rev,
            nl_version=report.get('nl_version'),
            observation_status=obs_st if obs_st in ('COMPLETE', 'PARTIAL') else None,
            max_items=50,
        )
    macro_hint = {
        'lef_parsed': sum(1 for r in file_rows if r['view'] == 'LEF' and r['parse_status'] == 'PARSED' and r.get('fact_ref')),
        'lib_parsed': sum(1 for r in file_rows if r['view'] == 'LIBERTY' and r['parse_status'] == 'PARSED' and r.get('fact_ref')),
        'verilog_parsed': sum(1 for r in file_rows if r['view'] == 'VERILOG' and r['parse_status'] == 'PARSED' and r.get('fact_ref')),
    }

    # RAW-parity enrichment: parse coverage denominator, waivers, root-cause deduplication, snapshot delta & 3-sentence narrative
    from ai_lib_qor.application.formal_catalog import diff_formal_snapshots, list_library_formal_snapshots
    from ai_lib_qor.application.path_config import effective_accepted_findings
    from ._report_enrichment import (
        build_formal_narrative_zh,
        compute_parse_coverage_stats,
        compute_substantive_change_stats,
        summarize_blocker_lines,
    )

    waivers = effective_accepted_findings(work, vendor, library)
    parse_coverage = compute_parse_coverage_stats(report)
    substantive_changes = compute_substantive_change_stats(report)
    blockers = summarize_blocker_lines(report, waivers=waivers)

    snapshot_delta = None
    if report.get('baseline_snapshot_id'):
        try:
            snapshot_delta = diff_formal_snapshots(
                work,
                vendor,
                library,
                target_snapshot_id=report['snapshot_id'],
                baseline_snapshot_id=report['baseline_snapshot_id'],
                nl_version=report['nl_version'],
            )
        except (OSError, ValueError):
            snapshot_delta = None

    formal_narrative_zh, copyable_brief = build_formal_narrative_zh(
        report,
        parse_stats=parse_coverage,
        substantive=substantive_changes,
        blockers=blockers,
        snapshot_delta=snapshot_delta,
    )

    try:
        snapshot_timeline = list_library_formal_snapshots(work, vendor, library, nl_version=report['nl_version'])
    except (OSError, ValueError):
        snapshot_timeline = []

    return {
        'target_kind': 'FORMAL_SNAPSHOT',
        'vendor': vendor,
        'library': library,
        'business_ip': report.get('business_ip'),
        'ip_type': report.get('ip_type'),
        'nl_version': report['nl_version'],
        'snapshot_id': report['snapshot_id'],
        'baseline_snapshot_id': report.get('baseline_snapshot_id'),
        'macro_hint': macro_hint,
        'check_name': bundle['check_path'].name,
        'excel_name': excel_path.name,
        'excel_cached': excel_cached,
        'report': report,
        'quality': {'code': verdict['code'], 'cls': verdict['cls'], 'text': verdict['text']},
        'formal_health': report.get('formal_health') or {},
        'formal_alignment': formal_alignment,
        'unavailable_facts': bundle['unavailable_facts'],
        'parse_counts': dict(parse_counts),
        'parse_coverage': parse_coverage,
        'substantive_changes': substantive_changes,
        'blockers': blockers,
        'snapshot_delta': snapshot_delta,
        'snapshot_timeline': snapshot_timeline,
        'formal_narrative_zh': formal_narrative_zh,
        'copyable_brief': copyable_brief,
        'view_coverage': view_coverage,
        'file_rows': file_rows,
        'checks': checks_out,
        'changes': report.get('changes', []),
        'partial_comparisons': report.get('partial_comparisons', []),
        'views_present': sorted({r['view'] for r in file_rows}),
    }


def build_overall_view(work, vendor: str, library: str, name: str, *, live_index: dict | None = None) -> dict:
    """Build a shared read-only HTML/export view model from a saved `overall_*.json` (zero re-running)."""
    from ai_lib_qor.application.path_acceptance import acceptance_status
    from ai_lib_qor.checks.path_plugins import evaluate_check_verdict

    if not isinstance(name, str) or not name.endswith('.json') or '/' in name or '\\' in name or name in ('.', '..'):
        raise ValueError('整体报告文件名无效')
    folder = library_folder(work, vendor, library)
    cand = folder / 'log' / name
    if not cand.is_file() or cand.is_symlink():
        cand = folder / name
    if not cand.is_file() or cand.is_symlink():
        raise ValueError(f'整体报告不存在: {name}')

    raw = json.loads(cand.read_text(encoding='utf-8'))
    if not isinstance(raw, dict) or not isinstance(raw.get('versions'), list):
        raise ValueError('整体报告 JSON 格式无效')
    if (raw.get('vendor'), raw.get('library')) != (vendor, library):
        raise ValueError('整体报告不属于当前库')

    ip = raw.get('business_ip')
    ip_type = raw.get('ip_type')
    try:
        acc = acceptance_status(work, vendor, library, limit=1, business_ip=ip)
        accepted_rev = acc.get('accepted_revision')
    except (OSError, ValueError):
        accepted_rev = None

    excel_path = cand.with_suffix('.xlsx')
    excel_name = excel_path.name if excel_path.is_file() and not excel_path.is_symlink() else None

    version_rows = []
    totals = {
        'revisions': 0,
        'pass_count': 0,
        'fail_count': 0,
        'partial_count': 0,
        'corrupt_count': 0,
        'failed_checks_total': 0,
        'content_diff_files_total': 0,
    }
    for entry in raw.get('versions') or []:
        if not isinstance(entry, dict):
            continue
        rev = str(entry.get('revision') or '')
        chk_rel = str(entry.get('check') or '')
        chk_path = (folder / 'log' / Path(chk_rel).name) if chk_rel else None
        if chk_path and (not chk_path.is_file() or chk_path.is_symlink()):
            alt = folder / chk_rel
            chk_path = alt if (alt.is_file() and not alt.is_symlink()) else None

        chk_doc = None
        corrupt_reason = None
        if chk_path is not None:
            try:
                chk_doc = read_json_readonly(chk_path, 'check_result_path')
            except (OSError, ValueError) as exc:
                chk_doc = None
                corrupt_reason = str(exc)

        if isinstance(chk_doc, dict):
            verdict = evaluate_check_verdict(chk_doc)
            summ = chk_doc.get('summary') or {}
            files = chk_doc.get('files') or []
            parsed_cnt = sum(1 for f in files if isinstance(f, dict) and f.get('status') == 'PARSED')
            failed_files = int(summ.get('failed_files') or 0)
            failed_checks = int(summ.get('failed_checks') or 0)
            inconclusive_checks = int(summ.get('inconclusive_checks') or 0)
            diff_files = int(summ.get('files_with_confirmed_content_change') or 0)
            checks_list = chk_doc.get('checks') or []
            tooling = chk_doc.get('tooling') or {}
            row = {
                'revision': rev,
                'baseline': chk_doc.get('baseline'),
                'run_id': entry.get('run_id') or chk_doc.get('run_id') or '',
                'run_at': chk_doc.get('run_at') or '',
                'state': entry.get('state') or chk_doc.get('state') or 'UNKNOWN',
                'check_name': chk_path.name if chk_path else None,
                'excel_name': chk_path.with_suffix('.xlsx').name if (chk_path and chk_path.with_suffix('.xlsx').is_file()) else None,
                'quality': {'code': verdict['code'], 'cls': verdict['cls'], 'text': verdict['text']},
                'is_corrupt': False,
                'is_accepted': bool(accepted_rev and rev == accepted_rev),
                'total_files': len(files),
                'parsed_files': parsed_cnt,
                'parsed_pct': round(parsed_cnt * 100.0 / len(files), 1) if files else 0.0,
                'failed_files': failed_files,
                'failed_checks': failed_checks,
                'inconclusive_checks': inconclusive_checks,
                'diff_files': diff_files,
                'changes_count': len(chk_doc.get('changes') or []),
                'checks': checks_list,
                'skipped_views': list(tooling.get('skipped_views') or []),
                'note': chk_doc.get('note') or '',
            }
        elif corrupt_reason is not None:
            row = {
                'revision': rev,
                'baseline': None,
                'run_id': entry.get('run_id') or '',
                'run_at': '',
                'state': 'CORRUPT',
                'check_name': None,
                'excel_name': None,
                'quality': {
                    'code': 'CORRUPT',
                    'cls': 'tag-removed',
                    'text': '记录损坏（已排除汇总）',
                },
                'is_corrupt': True,
                'corrupt_reason': corrupt_reason,
                'is_accepted': bool(accepted_rev and rev == accepted_rev),
                'total_files': 0,
                'parsed_files': 0,
                'parsed_pct': 0.0,
                'failed_files': 0,
                'failed_checks': 0,
                'inconclusive_checks': 0,
                'diff_files': 0,
                'changes_count': 0,
                'checks': [],
                'skipped_views': [],
                'note': f'检查结果 Schema 校验失败，已标记损坏并退出有效汇总：{corrupt_reason}',
            }
        else:
            is_not_checked = (entry.get('state') == 'NOT_CHECKED' or not chk_rel)
            row = {
                'revision': rev,
                'baseline': None,
                'run_id': entry.get('run_id') or '',
                'run_at': '',
                'state': entry.get('state') or 'NOT_CHECKED',
                'check_name': None,
                'excel_name': None,
                'quality': {
                    'code': 'PARTIAL',
                    'cls': 'tag-inherited',
                    'text': '未检查' if is_not_checked else '明细文件缺失',
                },
                'is_corrupt': False,
                'is_accepted': bool(accepted_rev and rev == accepted_rev),
                'total_files': 0,
                'parsed_files': 0,
                'parsed_pct': 0.0,
                'failed_files': 0,
                'failed_checks': 0,
                'inconclusive_checks': 0,
                'diff_files': 0,
                'changes_count': 0,
                'checks': [],
                'skipped_views': [],
                'note': '该版本尚未执行单版本检查' if is_not_checked else '未找到关联的单版本检查 JSON 文件',
            }

        totals['revisions'] += 1
        qcode = row['quality']['code']
        if qcode == 'CORRUPT':
            totals['corrupt_count'] += 1
        elif qcode == 'FAIL':
            totals['fail_count'] += 1
        elif qcode == 'SCOPE_PASS':
            totals['pass_count'] += 1
        else:
            totals['partial_count'] += 1
        if qcode != 'CORRUPT':
            totals['failed_checks_total'] += row['failed_checks']
            totals['content_diff_files_total'] += row['diff_files']
        version_rows.append(row)

    from ai_lib_qor.application.path_query import PathDataQuery, build_track_index_view
    from .view_trend import build_view_count_trend, render_view_trend_card_html
    view_trend = {'has_data': False, 'views': [], 'view_colors': {}, 'points': []}
    try:
        if isinstance(live_index, dict):
            idx_for_trend = live_index
        else:
            raw_idx = PathDataQuery(work).index(vendor, library)
            idx_for_trend = build_track_index_view(folder, vendor, library, raw_idx, ip)[0] if ip else raw_idx
        view_trend = build_view_count_trend(idx_for_trend)
    except (OSError, ValueError):
        pass
    view_trend_html = render_view_trend_card_html(view_trend, uid='vt-ov-web', style_mode='web') if view_trend.get('has_data') else ''

    return {
        'vendor': vendor,
        'library': library,
        'business_ip': ip,
        'ip_type': ip_type,
        'track_id': raw.get('track_id'),
        'overall_name': cand.name,
        'excel_name': excel_name,
        'accepted_revision': accepted_rev,
        'totals': totals,
        'versions': version_rows,
        'view_trend': view_trend,
        'view_trend_html': view_trend_html,
    }


def paginate_facts_view(view_data, *, q='', direction='', use='', entity_page=1, pin_page=1, per_page=100):
    """Server-side search & pagination over build_facts_view() so large PDK files never overwhelm browser DOM."""
    q_norm = (q or '').strip().casefold()
    dir_norm = (direction or '').strip()
    use_norm = (use or '').strip()
    per_page = max(10, min(500, int(per_page or 100)))

    all_entities = view_data.get('entities', [])
    if q_norm:
        filtered_entities = [row for row in all_entities if any(q_norm in str(cell).casefold() for cell in row)]
    else:
        filtered_entities = all_entities
    e_total = len(filtered_entities)
    e_pages = max(1, (e_total + per_page - 1) // per_page)
    e_page = max(1, min(int(entity_page or 1), e_pages))
    paged_entities = filtered_entities[(e_page - 1) * per_page : e_page * per_page]

    all_pins = view_data.get('pins', [])
    filtered_pins = []
    for p in all_pins:
        if dir_norm and p.get('direction', '') != dir_norm:
            continue
        if use_norm and p.get('use', '') != use_norm:
            continue
        if q_norm and q_norm not in (f"{p.get('parent', '')} {p.get('name', '')}").casefold():
            continue
        filtered_pins.append(p)
    p_total = len(filtered_pins)
    p_pages = max(1, (p_total + per_page - 1) // per_page)
    p_page = max(1, min(int(pin_page or 1), p_pages))
    paged_pins = filtered_pins[(p_page - 1) * per_page : p_page * per_page]

    return {
        **view_data,
        'entities': paged_entities,
        'pins': paged_pins,
        'pagination': {
            'q': q or '',
            'direction': dir_norm,
            'use': use_norm,
            'per_page': per_page,
            'entity_total': e_total,
            'entity_unfiltered': len(all_entities),
            'entity_page': e_page,
            'entity_pages': e_pages,
            'pin_total': p_total,
            'pin_unfiltered': len(all_pins),
            'pin_page': p_page,
            'pin_pages': p_pages,
        },
    }


def paginate_facts_diff(diff_data, *, q='', status='auto', pin_page=1, per_page=100):
    """Server-side filter & pagination over build_facts_diff(); defaults to showing changed rows first."""
    q_norm = (q or '').strip().casefold()
    per_page = max(10, min(500, int(per_page or 100)))
    effective_status = (status or 'auto').strip()
    if effective_status == 'auto':
        effective_status = 'changed' if diff_data.get('counts', {}).get('changed', 0) > 0 else 'all'

    all_sizes = diff_data.get('size_diffs', [])
    filtered_sizes = [
        s for s in all_sizes
        if (effective_status == 'all' or (effective_status == 'changed' and s['status'] != 'UNCHANGED') or s['status'] == effective_status)
        and (not q_norm or q_norm in s['name'].casefold())
    ]

    all_pins = diff_data.get('pin_diffs', [])
    filtered_pins = []
    for p in all_pins:
        if effective_status == 'changed':
            if p['status'] == 'UNCHANGED':
                continue
        elif effective_status != 'all' and p['status'] != effective_status:
            continue
        if q_norm and q_norm not in (f"{p['parent']} {p['name']}").casefold():
            continue
        filtered_pins.append(p)

    p_total = len(filtered_pins)
    p_pages = max(1, (p_total + per_page - 1) // per_page)
    p_page = max(1, min(int(pin_page or 1), p_pages))
    paged_pins = filtered_pins[(p_page - 1) * per_page : p_page * per_page]

    return {
        **diff_data,
        'size_diffs': filtered_sizes[:200],
        'size_diffs_total': len(filtered_sizes),
        'pin_diffs': paged_pins,
        'pagination': {
            'q': q or '',
            'status': effective_status,
            'per_page': per_page,
            'pin_total': p_total,
            'pin_unfiltered': len(all_pins),
            'pin_page': p_page,
            'pin_pages': p_pages,
        },
    }


from ai_lib_qor.application.path_query import latest_check_for_scope  # noqa: F401 (re-exported for compatibility)
