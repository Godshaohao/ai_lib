"""High-signal v3 8-sheet workbook model for path-mode CheckResult reports."""
from collections import Counter, defaultdict
from pathlib import Path

from ai_lib_qor.application._unadopted import revision_unadopted_source_files
from ai_lib_qor.application.formal_comparison import compare_formal_member, formal_link_relation, latest_formal_snapshot
from ai_lib_qor.checks.path_plugins import (
    PATH_CHECK_PLUGIN_META,
    plugin_for_partial_view,
    plugins_by_excel_diff_mode,
)

from ._report_enrichment import build_pvt_inventory_for_report, build_root_cause_summary
from .excel_style import short_rule_title_excel
from .workbook_diff import (
    MAX_PARTIAL_DIFF_ROWS_PER_FILE,
    MAX_PIN_DIFF_ROWS_PER_CHECK,
    _fmt_signed,
    _nat_key,
    _norm_obj_name,
    _text,
    analyze_pin_match_check as _analyze_pin_match_check,
    build_deduped_pin_diff_rows as _build_deduped_pin_diff_rows,
    evidence_label,
    evidence_list_label,
    extract_corner_hint,
    format_lef_change,
    unpack_partial_diff as _unpack_partial_diff,
    unpack_plugin_findings,
)

_RUN_STATE_ZH = {
    'SUCCEEDED': '执行完成',
    'PARTIAL': '部分完成',
    'FAILED': '执行失败',
    'RUNNING': '运行中',
    'NOT_CHECKED': '未检查',
}


def _quality_verdict(report):
    from ai_lib_qor.checks.path_plugins import evaluate_check_verdict
    verdict = evaluate_check_verdict(report)
    return verdict['text'], verdict['code']


def _format_paths_cell(paths, max_show=3):
    uniq = sorted(set(paths))
    if not uniq:
        return ''
    if len(uniq) <= max_show:
        return '\n'.join(uniq)
    return '\n'.join(uniq[:max_show]) + f'\n… 共 {len(uniq)} 个文件'


def build_path_workbook_spec(report):
    """Build structured v3 8-sheet specification for a single path-mode CheckResult."""
    context = report['_path_context']
    index = context['index']
    facts = context['facts']
    acceptance = context.get('acceptance')
    facts_evidence = report.get('facts_evidence') or {}

    vendor = report.get('vendor') or index.get('vendor') or ''
    owner = report['library']
    revision = report['revision']
    baseline = report.get('baseline')
    is_prev_file_mode = (baseline == '__prev_file__')
    baseline_display = '按文件上一时间版本' if is_prev_file_mode else (baseline or '无基线')
    files = report.get('files') or []
    checks = report.get('checks') or []
    changes = report.get('changes') or []
    comparisons = report.get('comparisons') or []
    partial_comparisons = report.get('partial_comparisons') or []
    summary = report.get('summary') or {}

    parsed_by_key = {(f['view'], f['path']): f for f in files}
    comp_by_key = {(c['view'], c['path']): c for c in comparisons}
    partial_by_key = {(c['view'], c['path']): c for c in partial_comparisons}
    relocated_old_keys = {
        (f['view'], f['relocated_from'])
        for f in files
        if isinstance(f, dict) and f.get('relocated_from')
    }
    latest_nl_snap = latest_formal_snapshot(index)

    # --- Sheet 02: Unified File Version Matrix ---
    matrix_rows = []
    raw_paths_by_key: dict[tuple[str, str], tuple[str, str]] = {}
    target_dir_counts: Counter = Counter()
    base_dir_counts: Counter = Counter()
    base_dir_fallback_counts: Counter = Counter()
    current_views = defaultdict(list)
    current_member_paths = {}
    src_counts = Counter()
    parse_counts = Counter()
    policy_skipped_cnt = 0
    unsupported_cnt = 0
    nl_match_count = 0
    nl_drift_count = 0
    total_raw_occ = 0

    def _delivery_root(abs_p: str, rel_p: str) -> str:
        ap = str(abs_p or '').rstrip('/')
        rp = str(rel_p or '').lstrip('/')
        if not ap:
            return ''
        if rp and ap.endswith('/' + rp):
            return ap[:-(len(rp) + 1)]
        return str(Path(ap).parent)

    for view, group in index.get('views', {}).items():
        for path, row in group.items():
            raw = row.get('raw') or []
            raw_path_by_ver = {
                str(r.get('version') or ''): str(r.get('path') or '')
                for r in raw
                if isinstance(r, dict) and r.get('version') and r.get('path')
            }
            current = next((x for x in row.get('effective', []) if x['revision'] == revision), None)
            item = parsed_by_key.get((view, path))
            reloc_from = item.get('relocated_from') if isinstance(item, dict) else None
            if reloc_from:
                old_row = group.get(reloc_from) or {}
                b_ver_hint = (item.get('baseline_version') if isinstance(item, dict) else None) or ''
                before = (
                    next((x for x in old_row.get('effective', []) if x['revision'] == baseline), None)
                    if (baseline and not is_prev_file_mode) else None
                )
                if before is None and b_ver_hint:
                    old_raw_map = {
                        str(r.get('version') or ''): str(r.get('path') or '')
                        for r in (old_row.get('raw') or [])
                        if isinstance(r, dict) and r.get('version') and r.get('path')
                    }
                    before = {'version': b_ver_hint, 'path': old_raw_map.get(b_ver_hint, '')}
            elif is_prev_file_mode:
                _d_origin = item.get('delivery_origin') if isinstance(item, dict) else None
                if _d_origin == 'INHERITED' and current is not None:
                    before = {'version': current['version'], 'path': current.get('path', '')}
                elif _d_origin == 'DELIVERED_NEW':
                    before = None
                else:
                    comp_hit = comp_by_key.get((view, path)) or partial_by_key.get((view, path))
                    if comp_hit and comp_hit.get('baseline_version'):
                        before = {'version': comp_hit['baseline_version']}
                    elif isinstance(item, dict) and item.get('baseline_version'):
                        before = {'version': item['baseline_version']}
                    elif current is not None:
                        pos = next((i for i, r in enumerate(raw) if r.get('version') == current['version']), -1)
                        before = {'version': raw[pos - 1]['version']} if pos > 0 else None
                    else:
                        before = None
            else:
                before = next((x for x in row.get('effective', []) if x['revision'] == baseline), None) if baseline else None

            in_curr = current is not None
            in_base = before is not None
            is_relocated_old = (not in_curr and (view, path) in relocated_old_keys)
            # Strict single-revision scope: exclude unrelated library-wide historical RAW files and replaced old paths!
            if not in_curr and (not in_base or is_relocated_old):
                continue
            total_raw_occ += len(raw)
            if in_curr:
                current_views[view].append(path)
                current_member_paths[(view, path)] = current['path']

            membership = '当前有效' if in_curr else '仅基线移除'
            _d_origin = item.get('delivery_origin') if isinstance(item, dict) else None
            if in_curr and reloc_from:
                src_rel = '迁移替换'
            elif in_curr and in_base:
                src_rel = '来源相同' if before['version'] == current['version'] else '来源变化'
            elif in_curr and not in_base:
                if _d_origin == 'DELIVERED_NEW':
                    src_rel = '新增'
                else:
                    src_rel = '首版纳入' if (baseline is None or is_prev_file_mode) else '新增'
            else:
                src_rel = '移除'
            src_counts[src_rel] += 1

            if not in_curr:
                parse_lbl = '已移除'
            elif not item or item.get('status') == 'NOT_CHECKED':
                note_s = str(item.get('note', '')) if item else ''
                is_policy_skip = bool(item and ('liberty_parse_filter' in note_s or 'skip_parse_views' in note_s))
                parse_lbl = '按配置跳过(NOT_CHECKED)' if is_policy_skip else '暂不支持(NOT_CHECKED)'
                parse_counts['NOT_CHECKED'] += 1
                if is_policy_skip:
                    policy_skipped_cnt += 1
                else:
                    unsupported_cnt += 1
            elif item.get('status') == 'FAILED':
                parse_lbl = '解析失败'
                parse_counts['FAILED'] += 1
            elif item.get('status') == 'PARSED':
                fobj = facts.get(item.get('facts')) or facts.get(Path(item['facts']).name) if item.get('facts') else None
                if item.get('facts') and not fobj:
                    parse_lbl = '证据不可用'
                    parse_counts['EVIDENCE_UNAVAILABLE'] += 1
                elif fobj and fobj.get('parse_status') == 'PARTIAL':
                    parse_lbl = '部分解析'
                    parse_counts['PARTIAL'] += 1
                else:
                    parse_lbl = '已解析'
                    parse_counts['PARSED'] += 1
            else:
                parse_lbl = str(item.get('status'))

            comp = comp_by_key.get((view, path))
            pcomp = partial_by_key.get((view, path))
            id_state = item.get('identity_state') if isinstance(item, dict) else None
            if comp:
                content_lbl = ('实质变更' if reloc_from else '内容变化') if comp.get('content_status') == 'CURRENT_CONTENT_DIFF' else ('迁移未变' if reloc_from else '内容一致')
            elif pcomp:
                content_lbl = ('实质变更' if reloc_from else '部分差异') if pcomp.get('differences') else ('迁移未变' if reloc_from else '部分一致')
            elif id_state == 'RELOCATED_UNCHANGED':
                content_lbl = '迁移未变'
            elif id_state == 'RELOCATED_QUICK_MATCH':
                content_lbl = '迁移快检一致'
            elif id_state == 'MODIFIED':
                content_lbl = '实质变更'
            elif id_state == 'TRULY_NEW':
                content_lbl = '真正新增'
            elif id_state == 'UNPAIRED_AMBIGUOUS':
                content_lbl = '待配对冲突'
            elif not in_curr:
                content_lbl = '未对比'
            elif baseline is None:
                content_lbl = '无基线未对比'
            else:
                content_lbl = '未对比'

            _, nl_lbl = compare_formal_member(latest_nl_snap, row['nl'], current)
            if in_curr:
                if nl_lbl == '来源相同':
                    nl_match_count += 1
                elif nl_lbl == '来源不同':
                    nl_drift_count += 1

            base_abs_path = (
                (str(before.get('path') or '') or raw_path_by_ver.get(str(before.get('version') or ''), ''))
                if isinstance(before, dict) else ''
            )
            target_abs_path = (
                (str(current.get('path') or '') or raw_path_by_ver.get(str(current.get('version') or ''), ''))
                if isinstance(current, dict) else (str(raw[-1].get('path') or '') if raw else '')
            )
            raw_paths_by_key[(view.upper(), path)] = (base_abs_path, target_abs_path)
            if in_curr and target_abs_path:
                t_root = _delivery_root(target_abs_path, path)
                if t_root:
                    target_dir_counts[(current['version'], t_root)] += 1
            if in_base and base_abs_path:
                b_root = _delivery_root(base_abs_path, path)
                if b_root:
                    if not in_curr or before['version'] != current['version']:
                        base_dir_counts[(before['version'], b_root)] += 1
                    else:
                        base_dir_fallback_counts[(before['version'], b_root)] += 1

            sort_key = (0 if in_curr else (1 if in_base else 2), view, path)
            matrix_rows.append((sort_key, [
                membership,
                view,
                path,
                src_rel,
                before['version'] if before else '无',
                current['version'] if current else '无',
                parse_lbl,
                content_lbl,
                nl_lbl,
                len(raw),
                raw[-1]['version'] if raw else '无',
                base_abs_path,
                target_abs_path,
            ]))
    matrix_rows.sort(key=lambda pair: pair[0])
    matrix_table = [r for _, r in matrix_rows]

    # --- Sheet 03: Structured & Multi-Corner-Deduplicated Object & Interface Differences ---
    diff_rows = []
    for ch in changes:
        fmt = format_lef_change(ch, facts_evidence)
        diff_rows.append([
            '跨版本LEF对比', ch.get('view', 'LEF'), ch.get('path', ''),
            fmt['object_type'], fmt['object_name'], fmt['diff_type'],
            fmt['old_text'], fmt['new_text'], fmt['note'], fmt['evidence'],
        ])

    partial_diff_files = 0
    for pitem in partial_comparisons:
        unpacked = _unpack_partial_diff(pitem, facts_evidence)
        if unpacked:
            partial_diff_files += 1
            diff_rows.extend(unpacked)

    dedup_cids = plugins_by_excel_diff_mode('dedup_cross_corner')
    fail_pin_checks = [q for q in checks if q.get('check_id') in dedup_cids and q.get('result') == 'FAIL']
    pin_diff_rows, pin_meta = _build_deduped_pin_diff_rows(fail_pin_checks, facts, facts_evidence)
    diff_rows.extend(pin_diff_rows)
    per_check_stats = dict(pin_meta['per_check_stats'])

    plugin_finding_rows, plugin_badges = unpack_plugin_findings(
        checks,
        facts_evidence,
        exclude_object_ids={id(q) for q in fail_pin_checks},
    )
    diff_rows.extend(plugin_finding_rows)
    for k, v in plugin_badges.items():
        per_check_stats.setdefault(k, v)

    # Tag each diff row with handling nature + baseline/target RAW absolute paths (cols 0..9 intact)
    for r in diff_rows:
        src_lbl = str(r[0]) if r else ''
        nature = '缺陷·待修复' if (src_lbl == '跨视图Pin核验' or src_lbl.startswith('插件:')) else '演进·跨版变更'
        r_view = str(r[1] or '').upper() if len(r) > 1 else ''
        r_path = str(r[2] or '') if len(r) > 2 else ''
        b_abs, t_abs = raw_paths_by_key.get((r_view, r_path), ('', ''))
        if not t_abs and r_path:
            # Fallback if view tag is composite (e.g. 'LEF vs LIBERTY')
            for (vk, pk), pair in raw_paths_by_key.items():
                if pk == r_path:
                    b_abs, t_abs = pair
                    break
        r.extend([nature, b_abs, t_abs])

    # --- Sheet 01: Risks & Engineering Checks (severity-sorted, drill-down link + concise summary) ---
    severity_rank = {'FAIL': 0, 'FAILED': 0, 'INCONCLUSIVE': 1, 'PASS': 2}
    risk_items = []
    for row in files:
        if row.get('status') == 'FAILED':
            risk_items.append((
                0, '文件解析', f"PARSE_FAILED ({row['view']})", 'FAILED', 'FAILED',
                '—', row['path'], row.get('note') or '文件解析失败', '', '文件解析失败',
            ))
    for q in checks:
        res = q.get('result', 'INCONCLUSIVE')
        cid = q.get('check_id', '')
        meta = PATH_CHECK_PLUGIN_META.get(cid) or {}
        rule_zh = short_rule_title_excel(meta.get('description') or cid, cid)
        drill = '—'
        detail_txt = q.get('detail', '')
        if id(q) in per_check_stats:
            _, badge, clean_detail = per_check_stats[id(q)]
            drill = ('link', '03-对象与接口差异', badge)
            detail_txt = clean_detail
        elif res == 'FAIL' and diff_rows:
            drill = ('link', '03-对象与接口差异', '查看差异 →')
        risk_items.append((
            severity_rank.get(res, 1),
            '工程检查',
            cid,
            res,
            q.get('coverage', 'UNKNOWN'),
            drill,
            '\n'.join(q.get('scope_file_keys') or []),
            detail_txt,
            evidence_list_label(q.get('facts_refs') or [], facts_evidence),
            rule_zh,
        ))
    risk_items.sort(key=lambda x: (x[0], x[2], x[6]))
    risk_rows = [[idx, *item[1:]] for idx, item in enumerate(risk_items, 1)]

    # --- Sheets 04 / 05 / 06: MacroView Alignment + LEF Detail + Liberty Detail ---
    macro_entries = defaultdict(lambda: defaultdict(list))
    cdl_entries = defaultdict(list)
    cdl_instantiated = set()
    lef_sig_pin_counts = {}  # macro_name -> signal pin count (for Liberty cross-check column)
    lef_raw_records = []
    lib_raw_records = []
    view_status_map = defaultdict(set)

    for row in files:
        view_status_map[row['view']].add(row.get('status', 'NOT_CHECKED'))
        if row.get('status') != 'PARSED' or not row.get('facts'):
            continue
        fact = facts.get(row['facts']) or facts.get(Path(row['facts']).name)
        if not fact:
            continue
        view = row['view']
        obj = fact.get('objects') or {}
        ev_lbl = evidence_label(row['facts'], facts_evidence)

        if view == 'LEF':
            for m in obj.get('macros', []):
                name = m['name']
                macro_entries[name]['LEF'].append(row['path'])
                size = m.get('size_um') or [0.0, 0.0]
                w, h = float(size[0]), float(size[1])
                pins = m.get('pins') or []
                sig_pins = [p for p in pins if str(p.get('use') or '').upper() not in ('POWER', 'GROUND')]
                pg_pins = [p for p in pins if str(p.get('use') or '').upper() in ('POWER', 'GROUND')]
                lef_sig_pin_counts[name] = len(sig_pins)
                pg_names = sorted((p['name'] for p in pg_pins), key=_nat_key)
                if not pg_names:
                    pg_text = '无'
                elif len(pg_names) <= 8:
                    pg_text = ', '.join(pg_names)
                else:
                    pg_text = ', '.join(pg_names[:8]) + f' … 共{len(pg_names)}个'
                sig_dirs = Counter((p.get('direction') or 'UNKNOWN').upper() for p in sig_pins)
                dir_txt = ', '.join(f'{k} {v}' for k, v in sorted(sig_dirs.items())) or '无'
                lef_raw_records.append((
                    row['path'], row['version'], name,
                    round(w, 4), round(h, 4), round(w * h, 4),
                    round(w / h, 3) if h > 0 else 0.0,
                    len(pins), len(sig_pins), len(pg_pins),
                    pg_text, dir_txt, ', '.join(fact.get('covered_sections') or []), ev_lbl,
                ))
        elif view == 'LIBERTY':
            corner_hint = extract_corner_hint(row['path'])
            for c in obj.get('cells', []):
                name = c['name']
                macro_entries[name]['LIBERTY'].append(row['path'])
                pins = c.get('pins') or []
                sig_dirs = Counter()
                internal_cnt = 0
                for p in pins:
                    d = str(p.get('direction') or 'UNKNOWN').strip().upper()
                    if d == 'INTERNAL':
                        internal_cnt += 1
                        continue
                    if d == 'OUTPUT TRISTATE':
                        d = 'OUTPUT'
                    sig_dirs[d] += 1
                sig_pin_n = sum(sig_dirs.values())
                lib_raw_records.append((
                    row['path'], corner_hint, row['version'], name,
                    sig_pin_n,
                    sig_dirs.get('INPUT', 0), sig_dirs.get('OUTPUT', 0), sig_dirs.get('INOUT', 0),
                    sum(v for k, v in sig_dirs.items() if k not in ('INPUT', 'OUTPUT', 'INOUT')),
                    internal_cnt,
                    '仅信号接口（未解析 PVT/PG/时序）', ev_lbl,
                ))
        elif view == 'VERILOG':
            for mod in obj.get('modules', []):
                name = mod.get('name')
                if name:
                    macro_entries[name]['VERILOG'].append(row['path'])
        elif view in ('CDL', 'SPICE'):
            for sub in obj.get('subcircuits', []):
                name = sub.get('name')
                if name:
                    cdl_entries[name].append(row['path'])
                    for inst in sub.get('instances') or []:
                        tgt = inst.get('target')
                        if tgt:
                            cdl_instantiated.add(tgt)

    # Finalize LEF rows with live Excel aspect-ratio formula (data starts at Excel Row 6!)
    lef_rows = []
    lef_sum_area = 0.0
    lef_sum_pins = lef_sum_sig = lef_sum_pg = 0
    for idx, rec in enumerate(lef_raw_records):
        erow = 6 + idx
        w, h, area, ratio = rec[3], rec[4], rec[5], rec[6]
        lef_sum_area += area
        lef_sum_pins += rec[7]
        lef_sum_sig += rec[8]
        lef_sum_pg += rec[9]
        lef_rows.append([
            rec[0], rec[1], rec[2], w, h,
            ('formula', f'=ROUND(D{erow}*E{erow},4)', area),
            ('formula', f'=IF(E{erow}>0,ROUND(D{erow}/E{erow},3),0)', ratio),
            rec[7], rec[8], rec[9], rec[10], rec[11], rec[12], rec[13],
        ])

    # Finalize Liberty rows with cross-check vs LEF signal pin count (excluding direction:internal)
    lib_rows = []
    lib_sum_sig = lib_sum_in = lib_sum_out = lib_sum_io = lib_sum_other = lib_sum_internal = 0
    for rec in lib_raw_records:
        path, hint, ver, cname, sig_n, in_c, out_c, io_c, oth_c, int_c, cov, ev_lbl = rec
        lib_sum_sig += sig_n
        lib_sum_in += in_c
        lib_sum_out += out_c
        lib_sum_io += io_c
        lib_sum_other += oth_c
        lib_sum_internal += int_c
        lef_n = lef_sig_pin_counts.get(cname)
        if lef_n is None:
            vs_lef = '无匹配LEF'
        elif lef_n == sig_n:
            vs_lef = f'一致 ({sig_n}={lef_n})'
        else:
            vs_lef = f'差异 (Lib {sig_n} vs LEF {lef_n})'
        lib_rows.append([path, hint, ver, cname, sig_n, vs_lef, in_c, out_c, io_c, oth_c, int_c, ev_lbl])

    # Filter CDL/SPICE internal transistor-level subcircuits cleanly
    primary_names = set(macro_entries.keys())
    filtered_internal_subckts = 0
    if primary_names:
        for name, paths in cdl_entries.items():
            if name in primary_names:
                macro_entries[name]['NETLIST'].extend(paths)
            else:
                filtered_internal_subckts += 1
    else:
        top_subckts = [n for n in cdl_entries if n not in cdl_instantiated] or list(cdl_entries.keys())
        filtered_internal_subckts = len(cdl_entries) - len(top_subckts)
        for name in top_subckts:
            macro_entries[name]['NETLIST'].extend(cdl_entries[name])

    def _view_cell_status(hit_paths, view_keys):
        if hit_paths:
            return _format_paths_cell(hit_paths, max_show=3)
        present = any(v in current_views for v in view_keys)
        if not present:
            return '无此View'
        statuses = set().union(*(view_status_map.get(v, set()) for v in view_keys))
        if 'FAILED' in statuses and 'PARSED' not in statuses:
            return '解析失败'
        if 'PARSED' in statuses:
            return '未命中同名对象'
        return '存在（未解析）'

    gds_status = f"存在（未解析，{len(current_views['GDS'])} 个文件）" if current_views.get('GDS') else '无此View'
    db_status = f"存在（未解析，{len(current_views['DB'])} 个文件）" if current_views.get('DB') else '无此View'
    parseable_present_groups = [
        grp for grp in (('LEF',), ('LIBERTY',), ('VERILOG',), ('CDL', 'SPICE'))
        if any(v in current_views for v in grp)
    ]
    denom = max(1, len(parseable_present_groups))

    macro_rows = []
    for name in sorted(macro_entries, key=_nat_key):
        vmap = macro_entries[name]
        hits = sum(1 for k in ('LEF', 'LIBERTY', 'VERILOG', 'NETLIST') if vmap.get(k))
        missing_views = []
        for lbl, key, vkeys in (('LEF', 'LEF', ('LEF',)), ('Liberty', 'LIBERTY', ('LIBERTY',)), ('Verilog', 'VERILOG', ('VERILOG',)), ('CDL/SPICE', 'NETLIST', ('CDL', 'SPICE'))):
            if any(v in current_views for v in vkeys) and not vmap.get(key):
                missing_views.append(lbl)
        align_note = '可解析视图同名齐全' if not missing_views else ('缺少同名对象: ' + ', '.join(missing_views))
        macro_rows.append([
            name,
            f'{hits}/{denom}',
            _view_cell_status(vmap.get('LEF'), ('LEF',)),
            _view_cell_status(vmap.get('LIBERTY'), ('LIBERTY',)),
            _view_cell_status(vmap.get('VERILOG'), ('VERILOG',)),
            _view_cell_status(vmap.get('NETLIST'), ('CDL', 'SPICE')),
            gds_status,
            db_status,
            align_note,
        ])

    # --- Sheet 07: Formal NL Links (strictly scoped to current revision members) + FileFacts Pool Provenance ---
    formal_rows = []
    for view, group in index.get('views', {}).items():
        for path, row in group.items():
            if (view, path) not in current_member_paths:
                continue
            curr_abs = current_member_paths[(view, path)]
            for link in row.get('nl') or []:
                rel_curr = formal_link_relation(link, {'path': curr_abs} if curr_abs else None)
                formal_rows.append([
                    link.get('version', ''),
                    link.get('observed_at', ''),
                    view,
                    path,
                    rel_curr,
                    link.get('source_match', ''),
                    link.get('link_path', ''),
                    link.get('link_target', ''),
                    link.get('resolved_path', ''),
                ])

    unavailable_refs = set(context.get('unavailable_facts') or [])
    provenance_rows = []
    seen_refs = set()
    for ref_id, ev in sorted(facts_evidence.items()):
        if not isinstance(ev, dict):
            continue
        seen_refs.add(ref_id)
        src = ev.get('source') or {}
        parser_info = ev.get('parser') or {}
        sha = ev.get('source_sha256') or ''
        provenance_rows.append([
            ref_id,
            ev.get('view', ''),
            src.get('relative_path', ''),
            src.get('version', ''),
            '证据不可用' if ref_id in unavailable_refs else ev.get('parse_status', ''),
            ev.get('pool_file') or '(内嵌/旧格式)',
            sha[:16] if sha else '未记录',
            f"{parser_info.get('name', '')} {parser_info.get('version', '')}".strip(),
            ', '.join(ev.get('covered_sections') or []),
        ])
    for row in files:
        ref_id = row.get('facts')
        if ref_id and ref_id not in seen_refs:
            fobj = facts.get(ref_id) or facts.get(Path(ref_id).name)
            if fobj:
                parser_info = fobj.get('parser') or {}
                provenance_rows.append([
                    ref_id, row['view'], row['path'], row['version'],
                    fobj.get('parse_status', ''), Path(ref_id).name, '未记录',
                    f"{parser_info.get('name', '')} {parser_info.get('version', '')}".strip(),
                    ', '.join(fobj.get('covered_sections') or []),
                ])

    # --- Sheet 00: Decision Overview (with Action Callout + Live Cross-Sheet Formulas) ---
    verdict_zh, verdict_code = _quality_verdict(report)
    run_state_zh = _RUN_STATE_ZH.get(report.get('state', ''), report.get('state', ''))
    latest_rev = index['revisions'][-1] if index.get('revisions') else '无'
    business_ip = report.get('business_ip')
    ip_type = report.get('ip_type')
    acc_pointer_name = f'accepted_effective__{business_ip}.json' if business_ip else 'accepted_effective.json'
    if isinstance(acceptance, dict):
        acc_rev = acceptance.get('accepted_revision')
        if acc_rev is None:
            acc_status = '尚未人工采纳'
        elif acc_rev == revision:
            acc_status = '当前版本已采纳'
        else:
            acc_status = f'已采纳 {acc_rev}（非本次检查版本）'
    else:
        acc_rev = None
        acc_status = f'未读取（请核对 {acc_pointer_name}）'

    pass_checks = sum(1 for q in checks if q.get('result') == 'PASS')
    fail_checks = summary.get('failed_checks', 0)
    inc_checks = summary.get('inconclusive_checks', 0)
    fail_files = summary.get('failed_files', 0)
    curr_total = sum(len(v) for v in current_views.values())
    track_scope = (
        f"  |  业务 IP: {business_ip}" + (f" ({ip_type})" if ip_type else "")
        if business_ip else ""
    )
    scope_line = f"供应商: {vendor or '未指定'}  |  库: {owner}{track_scope}  |  目标版本: {revision}  |  基线: {baseline_display}  |  执行时间: {report.get('run_at', '')}"

    # Action recommendation banner tailored to exact decision state
    if verdict_code == 'FAIL':
        dedup_hint = (
            f"（多 Corner 同构合并后 {pin_meta['dedup_total']} 条，原始 {pin_meta['raw_total']} 条）"
            if pin_meta['raw_total'] > pin_meta['dedup_total']
            else f"（共 {len(diff_rows)} 条差异）"
        )
        action_callout = (
            'fail',
            f"【阻塞 · 建议暂缓采纳】本次存在 {fail_checks} 项质检失败、{fail_files} 个文件解析失败{dedup_hint}。"
            f"请优先查看「01-风险与检查」与「03-对象与接口差异」，确认修复并重检后再行人工采纳。",
        )
    elif verdict_code == 'SCOPE_PASS' and acc_rev == revision:
        action_callout = (
            'ok',
            f"【已采纳放行】{revision} 已通过全部已覆盖范围检查，且与当前人工采纳指针 ({acc_pointer_name}) 一致。"
            f"若需检查未覆盖视图（GDS/DB/PVT/时序），请结合专项工具核验。",
        )
    elif verdict_code == 'SCOPE_PASS':
        accept_cmd = f"accept-revision --revision {revision}" + (f" --ip {business_ip}" if business_ip else "")
        action_callout = (
            'info',
            f"【可推进人工复核】已覆盖范围检查全部通过（通过 {pass_checks} / 失败 0）；"
            f"请确认「02-文件版本矩阵」中的覆盖范围与 Formal NL 状态无异议后，执行 {accept_cmd} 完成人工采纳。",
        )
    else:
        if policy_skipped_cnt > 0:
            gap_parts = []
            if inc_checks > 0:
                gap_parts.append(f"不确定检查（{inc_checks} 项）")
            if parse_counts['PARTIAL'] > 0:
                gap_parts.append(f"部分解析视图（{parse_counts['PARTIAL']} 个）")
            if unsupported_cnt > 0:
                gap_parts.append(f"暂不支持视图（{unsupported_cnt} 个）")
            gap_txt = '、'.join(gap_parts) if gap_parts else '仅存在按配置跳过视图'
            tone_else = 'info' if not gap_parts else 'warn'
            action_callout = (
                tone_else,
                f"【部分覆盖 · 需人工核对边界】{gap_txt}；另有 {policy_skipped_cnt} 个文件按策略抽样/配置跳过（属预期配置，非漏查风险）。"
                f"请核对「01-风险与检查」与「02-文件版本矩阵」覆盖边界后再决策是否采纳。",
            )
        else:
            action_callout = (
                'warn',
                f"【部分覆盖 · 需人工核对边界】存在部分解析视图（{parse_counts['PARTIAL']} 个）、未解析视图（{parse_counts['NOT_CHECKED']} 个）或不确定检查（{inc_checks} 项）。"
                f"请核对「01-风险与检查」与「02-文件版本矩阵」覆盖缺口后再决策是否采纳。",
            )

    unavailable = context.get('unavailable_facts') or []
    if unavailable:
        action_callout = (
            'warn',
            f'证据不可用（{len(unavailable)} 份）。检查结论保留为原运行记录，'
            '请先核对缺失证据再决定是否采纳。',
        )

    risk_tab = '#DC2626' if (fail_checks > 0 or fail_files > 0) else ('#D97706' if inc_checks > 0 else '#16A34A')
    diff_tab = '#D97706' if diff_rows else '#64748B'

    diff_empty = (
        '无对比基线（未执行跨版本对象对比），且本版本 LEF/Liberty 信号 Pin 检查无异常差异。'
        if baseline is None else
        '本次基线对比及跨视图接口检查均未发现对象或引脚差异。'
    )
    diff_sub_extra = (
        f"  |  多 Corner Pin 差异已自动同构合并：原始 {pin_meta['raw_total']} 条 → {pin_meta['dedup_total']} 条"
        f"（角点特异性异常 {pin_meta['corner_specific']} 条）。"
        if pin_meta['raw_total'] > pin_meta['dedup_total']
        else '  |  包含跨版本 LEF 变更、网表部分接口差异及本版 LEF-Liberty 逐 Pin 不一致拆行。'
    )
    macro_sub = scope_line + (
        f'\n注：仅展示顶层对象对齐；CDL/SPICE 中另有 {filtered_internal_subckts} 个非顶层内部子电路已过滤，避免淹没顶层视图。'
        if filtered_internal_subckts else
        '\n注：仅基于本次已解析 FileFacts 的同名对象对齐；Verilog/CDL/SPICE 为部分解析，GDS/DB 仅反映有效集存在性。'
    )

    def _count_formula(sheet_name, col_let, start_excel_row, count):
        if count <= 0:
            return 0
        end_row = start_excel_row + count - 1
        return ('formula', f"=COUNTA('{sheet_name}'!{col_let}{start_excel_row}:{col_let}{end_row})", count)

    pin_dir_summary = (
        f"LEF/Lib Pin 异常 {pin_meta['dedup_total']}（原始 {pin_meta['raw_total']} 去重合并）"
        if pin_meta['raw_total'] > pin_meta['dedup_total']
        else f"LEF/Lib Pin 异常 {pin_meta['dedup_total']}"
    )
    directory_rows = [
        [('01-风险与检查', '01-风险与检查'), _count_formula('01-风险与检查', 'A', 5, len(risk_rows)),
         f"失败 {fail_checks} · 不确定 {inc_checks} · 文件失败 {fail_files} · 通过 {pass_checks}",
         '工程检查结论、文件解析故障与差异一键钻取（按严重度置顶）'],
        [('02-文件版本矩阵', '02-文件版本矩阵'), _count_formula('02-文件版本矩阵', 'C', 6, len(matrix_table)),
         f"本版有效 {curr_total} · 来源变更 {src_counts['来源变化']} · 迁移替换 {src_counts['迁移替换']} · 新增 {src_counts['新增']} · 移除 {src_counts['移除']}",
         '纯净本版文件清单（已剔除非本版历史无关文件）：来源演进、五态中文状态、Formal NL 及基线/目标 RAW 绝对路径'],
        [('03-对象与接口差异', '03-对象与接口差异'), _count_formula('03-对象与接口差异', 'E', 5, len(diff_rows)),
         f"LEF对象变更 {len(changes)} · 网表部分差异文件 {partial_diff_files} · {pin_dir_summary}",
         '跨版本 Macro/Pin/网表变化与多 Corner 去重合并后的 LEF-Liberty 逐 Pin 差异（含 RAW 绝对路径）'],
        [('04-MacroView对齐', '04-MacroView对齐'), _count_formula('04-MacroView对齐', 'A', 5, len(macro_rows)),
         f"顶层对象 {len(macro_rows)} 个" + (f"（已过滤 {filtered_internal_subckts} 个 CDL 内部子电路）" if filtered_internal_subckts else ''),
         '顶层 Macro/Cell 跨视图齐套矩阵与 GDS/DB 实际存在状态'],
        [('05-LEF宏明细', '05-LEF宏明细'), _count_formula('05-LEF宏明细', 'C', 6, len(lef_rows)),
         f"已解析 LEF Macro {len(lef_rows)} 个 · 面积合计 {lef_sum_area:,.2f} um² · 信号/PG Pin {lef_sum_sig}/{lef_sum_pg}",
         'LEF 物理尺寸、面积、宽高比公式、信号/PG Pin 拆分与 PG 引脚名'],
        [('06-Liberty单元明细', '06-Liberty单元明细'), _count_formula('06-Liberty单元明细', 'D', 6, len(lib_rows)),
         f"已解析 Liberty Cell {len(lib_rows)} 条 · 信号 Pin 合计 {lib_sum_sig}（另跳过 internal {lib_sum_internal}）",
         'Liberty 信号接口明细（已剔除 direction:internal 与 LEF 同口径比对）与 IN/OUT/INOUT 分布'],
        [('07-正式库与证据溯源', '07-正式库与证据溯源'), len(formal_rows) + len(provenance_rows),
         f"Formal 链接 {len(formal_rows)} 条（一致 {nl_match_count} / 漂移 {nl_drift_count}）· 共享池证据 {len(provenance_rows)} 份",
         'Formal NL 正式库软链对照与内容寻址 FileFacts 磁盘溯源清单'],
    ]

    pvt_inventory = context.get('pvt_inventory')
    if pvt_inventory is None:
        pvt_inventory = build_pvt_inventory_for_report(report, index)
    has_pvt_sheet = bool(isinstance(pvt_inventory, dict) and pvt_inventory.get('has_timing_views'))
    pvt_table_rows = []
    if has_pvt_sheet:
        _pair_zh = {'BOTH': 'LIB + DB', 'LIB_ONLY': '仅 .lib', 'DB_ONLY': '仅 .db'}
        for prow in pvt_inventory.get('rows') or ():
            rc_base_disp = prow.get('rc_base') or '—'
            cc_axis_disp = prow.get('cc_axis') or '—'
            t_scaled_disp = ('是' if prow.get('temp_scaled') else '否') if (prow.get('rc_base') or prow.get('cc_axis')) else '—'
            rc_raw_disp = prow.get('rc_raw') or (prow.get('rc') if (prow.get('rc') and prow.get('rc') != '未识别') else '—')
            pvt_table_rows.append([
                prow.get('process') or '未识别',
                prow.get('voltage') or '未识别',
                prow.get('temperature') or '未识别',
                rc_base_disp,
                cc_axis_disp,
                t_scaled_disp,
                rc_raw_disp,
                ', '.join(prow.get('models') or ()) or '—',
                prow.get('context') or '根目录',
                len(prow.get('lib_paths') or ()),
                len(prow.get('db_paths') or ()),
                _pair_zh.get(prow.get('pair_status') or '', prow.get('pair_status') or ''),
                prow.get('primary_path') or '',
            ])
        ps = pvt_inventory.get('summary') or {}
        rc_bit = f" / {ps.get('rc_base_count', 0)} 类主 RC" if ps.get('rc_base_count') else (f" / {ps.get('rc_count', 0)} 种 RC" if ps.get('rc_count') else '')
        directory_rows.append([
            ('08-PVT与RC统计', '08-PVT与RC统计'),
            _count_formula('08-PVT与RC统计', 'A', 6, len(pvt_table_rows)),
            f"Corner {ps.get('total_corners', len(pvt_table_rows))} 个 · .lib {ps.get('lib_files', 0)} / .db {ps.get('db_files', 0)} · {ps.get('process_count', 0)} 工艺 / {ps.get('voltage_count', 0)} 电压 / {ps.get('temperature_count', 0)} 温度{rc_bit}",
            '按 Process / Voltage / Temp / RC 三维正交轴（rc_base / cc_axis / T 版 / 原文）汇总的 .lib/.db 齐套清单',
        ])

    unadopted_summary = revision_unadopted_source_files(
        index,
        revision,
        ignored=context.get('ignored_unadopted'),
        exclude_patterns=context.get('effective_exclude_patterns'),
        scope_mode=context.get('effective_scope'),
    ) or {}
    unadopted_rows = []
    for uit in (unadopted_summary.get('items') or ()):
        unadopted_rows.append([
            uit.get('view') or '',
            uit.get('category_zh') or '',
            uit.get('path') or '',
            uit.get('delivery_version') or '',
            uit.get('status_zh') or '',
            uit.get('reason_zh') or '',
            uit.get('raw_abs_path') or '',
        ])
    u_active_cnt = int(unadopted_summary.get('active_count') or 0)
    u_tech_cnt = int(unadopted_summary.get('active_tech_count') or 0)
    u_nontech_cnt = int(unadopted_summary.get('active_non_tech_count') or 0)
    u_ign_cnt = int(unadopted_summary.get('ignored_count') or 0)
    has_unadopted_sheet = bool(unadopted_rows)
    if has_unadopted_sheet:
        directory_rows.append([
            ('09-未纳入交付清单', '09-未纳入交付清单'),
            _count_formula('09-未纳入交付清单', 'C', 6, len(unadopted_rows)),
            f"待确认 {u_active_cnt}（技术视图 {u_tech_cnt} / 文档及其他 {u_nontech_cnt}）· 已忽略 {u_ign_cnt}",
            '本版关联源交付（及最新交付）中未纳入当前有效集的文件差集，不污染 02 有效成员矩阵',
        ])

    root_cause_items = context.get('root_cause_summary')
    if root_cause_items is None:
        root_cause_items = build_root_cause_summary(checks)
    root_cause_rows = []
    for it in (root_cause_items or ())[:20]:
        scope_tag = '已确认' if it.get('waived') else str(it.get('delta_scope_zh') or '本版')
        detail_txt = it['sample_detail'] or '—'
        if it.get('waived'):
            detail_txt = f"[设计已确认/{it.get('waived_by') or 'designer'}：{it.get('waived_reason') or '可接受'}] " + detail_txt
        root_cause_rows.append([
            it['check_id'],
            f"[{scope_tag}] {it['result_zh']} · {it['category']}",
            f"{it['object_name']}（{it['occurrences']} 次 / {it['affected_files_count']} 文件）",
            detail_txt,
        ])

    doc_digest = context.get('doc_digest') or {}
    doc_digest_rows = []
    if isinstance(doc_digest, dict) and doc_digest.get('total_docs'):
        for d in (doc_digest.get('docs') or ())[:8]:
            excerpt = (
                doc_digest.get('readme_excerpt')
                if d.get('relative_path') == doc_digest.get('readme_path')
                else '（随包交付文档，请直接查看源文件）'
            )
            doc_digest_rows.append([
                str(d.get('kind') or 'DOC'),
                str(d.get('version') or '—'),
                str(d.get('relative_path') or ''),
                str(excerpt or ''),
            ])

    # Compute delivery mode summary for 00-决策概览
    chg_tot = src_counts['来源变化'] + src_counts['新增'] + src_counts['移除']
    inh_tot = src_counts['来源相同']
    if not baseline:
        delivery_mode_disp = f'首版/无基线核查（共 {curr_total} 项）'
    elif inh_tot > 0 and chg_tot > 0:
        delivery_mode_disp = f'增量交付（变动 {chg_tot} 项 / 沿用上版 {inh_tot} 项）'
    elif chg_tot == 0:
        delivery_mode_disp = f'来源无变动（全部 {inh_tot} 项沿用基线）'
    else:
        delivery_mode_disp = f'全量更新（变动 {chg_tot} 项）'

    tooling = report.get('tooling') or {}
    lf_info = tooling.get('liberty_filter') if isinstance(tooling.get('liberty_filter'), dict) else None
    skip_views = [str(v) for v in (tooling.get('skipped_views') or tooling.get('skip_parse_views') or ()) if v]

    _deliv_ord = {
        (d.get('version') if isinstance(d, dict) else str(d)): i
        for i, d in enumerate(index.get('deliveries') or ())
    }
    target_dirs_sorted = sorted(
        target_dir_counts.items(),
        key=lambda kv: (-_deliv_ord.get(kv[0][0], -1), -kv[1], kv[0][0], kv[0][1]),
    )
    base_src_counts = base_dir_counts if base_dir_counts else base_dir_fallback_counts
    base_dirs_sorted = sorted(
        base_src_counts.items(),
        key=lambda kv: (-_deliv_ord.get(kv[0][0], -1), -kv[1], kv[0][0], kv[0][1]),
    )
    target_raw_primary = target_dirs_sorted[0][0][1] if target_dirs_sorted else ''
    if target_raw_primary and len(target_dirs_sorted) > 1:
        target_raw_disp = f"{target_raw_primary}（另有 {len(target_dirs_sorted) - 1} 个历史沿用目录，详见 02 表末列）"
    else:
        target_raw_disp = target_raw_primary
    base_raw_primary = base_dirs_sorted[0][0][1] if base_dirs_sorted else ''
    if not baseline:
        base_raw_disp = '无基线'
    elif base_raw_primary and base_raw_primary == target_raw_primary and not base_dir_counts:
        base_raw_disp = f"{base_raw_primary}（与目标相同）"
    elif base_raw_primary and len(base_dirs_sorted) > 1:
        base_raw_disp = f"{base_raw_primary}（另有 {len(base_dirs_sorted) - 1} 个目录，详见 02 表末列）"
    else:
        base_raw_disp = base_raw_primary or '无'

    from ._report_enrichment import (
        build_version_narrative_zh,
        compute_parse_coverage_stats,
        compute_substantive_change_stats,
        summarize_blocker_lines,
    )
    from .single_rev_summary import format_identity_summary_zh

    parse_st = compute_parse_coverage_stats(report)
    chg_st = compute_substantive_change_stats(report)
    _excel_waivers = context.get('waivers')
    _this_drop_paths = {
        str(f.get('path') or '') for f in (report.get('files') or ())
        if isinstance(f, dict) and f.get('delivery_origin') != 'INHERITED' and f.get('path')
    } or None
    cur_hist_row = next(
        (ev for ev in (context.get('up_to_rev_history') or ()) if isinstance(ev, dict) and ev.get('is_current')),
        None,
    )
    cur_display_ver = (
        str((cur_hist_row or {}).get('display_version') or '')
        or (target_dirs_sorted[0][0][0] if target_dirs_sorted else '')
        or revision
    )
    blk_st = summarize_blocker_lines(
        report,
        this_drop_paths=_this_drop_paths,
        this_drop_ver=cur_display_ver,
        waivers=_excel_waivers,
        max_lines=4,
    )
    parse_cov_disp = (
        f"{parse_st['parsed']} / {parse_st['active_parseable']}（{parse_st['active_parse_pct']:.0f}% · 失败 {parse_st['failed']}）"
        + (f"；非解析/跳过 {parse_st['excluded_total']}（{parse_st['excluded_breakdown_zh']}）" if parse_st['excluded_total'] else '')
        if parse_st['active_parseable'] > 0
        else f"0 / 0（无目标文本视图；非解析/跳过 {parse_st['excluded_total']}）"
    )
    if blk_st['unwaived_fail_root_causes'] > 0:
        wav_bit = f"（另 {blk_st['waived_fail_root_causes']} 类已豁免）" if blk_st['waived_fail_root_causes'] else ''
        root_cause_disp = f"{blk_st['unwaived_fail_root_causes']} 类阻塞根因（涉及 {blk_st['raw_fail_checks']} 条失败规则）{wav_bit}"
    elif blk_st['waived_fail_root_causes'] > 0:
        root_cause_disp = f"0 未豁免阻塞（{blk_st['waived_fail_root_causes']} 类已获设计确认豁免）"
    elif blk_st['unwaived_inc_root_causes'] > 0:
        root_cause_disp = f"0 阻塞 · {blk_st['unwaived_inc_root_causes']} 类待定"
    else:
        root_cause_disp = '0 阻塞（全部通过）'

    # Unified deterministic Chinese narrative for Excel 00-决策概览 (100% consistent with Web & Offline HTML)
    if not unavailable:
        _nl_st_zh = (
            f'存在漂移 ({nl_drift_count})' if nl_drift_count > 0
            else ('与 Formal 一致' if nl_match_count > 0 else '')
        )
        _drop_v_cnts: dict[str, int] = {}
        for _rf in (report.get('files') or ()):
            if isinstance(_rf, dict) and _rf.get('delivery_origin') != 'INHERITED':
                _vw = str(_rf.get('view') or 'OTHER').upper()
                _drop_v_cnts[_vw] = _drop_v_cnts.get(_vw, 0) + 1
        _id_raw = report.get('identity_summary') if isinstance(report.get('identity_summary'), dict) else {}
        _this_drop_n = int(_id_raw.get('this_drop_count') or (chg_tot if inh_tot else curr_total))
        _inh_n = int(_id_raw.get('inherited_count') or inh_tot)
        _narr_zh, _ = build_version_narrative_zh(
            vendor=vendor or '',
            library=owner,
            business_ip=business_ip,
            display_version=cur_display_ver,
            revision=revision,
            drop_kind_zh=str((cur_hist_row or {}).get('drop_kind_zh') or ('增量补丁' if _inh_n > 0 else '全量更新')),
            compare_ref_zh=str((cur_hist_row or {}).get('compare_ref_zh') or baseline_display),
            is_accepted=bool(acc_rev and acc_rev == revision),
            verdict_code=verdict_code,
            pass_checks=pass_checks,
            this_drop_count=_this_drop_n,
            inherited_count=_inh_n,
            member_count=curr_total,
            drop_view_counts=_drop_v_cnts,
            relocated_total=int(_id_raw.get('relocated_total') or 0),
            modified_count=int(_id_raw.get('modified_count') or 0),
            chg_st=chg_st,
            parse_st=parse_st,
            blk_st=blk_st,
            formal_status_zh=_nl_st_zh,
            target_raw_dir=target_raw_primary,
        )
        _callout_tone = (
            'fail' if (blk_st['unwaived_fail_root_causes'] > 0 or fail_files > 0)
            else ('ok' if verdict_code == 'SCOPE_PASS' else 'warn')
        )
        _callout_prefix = (
            '【阻塞 · 建议暂缓采纳】' if _callout_tone == 'fail'
            else ('【已采纳放行】' if (verdict_code == 'SCOPE_PASS' and acc_rev == revision)
                  else ('【可推进采纳】' if verdict_code == 'SCOPE_PASS' else '【待复核】'))
        )
        if u_tech_cnt > 0 and _callout_tone == 'ok' and acc_rev != revision:
            _sample_u = '、'.join(it['path'] for it in (unadopted_summary.get('items') or ())[:2] if not it.get('ignored'))
            _sample_bit = f'（如 {_sample_u}）' if _sample_u else ''
            _callout_tone = 'warn'
            _callout_prefix = '【待核对 · 存在源交付未纳入技术文件】'
            _narr_zh = (
                _narr_zh
                + f' 另注意：本版关联源交付目录中存在 {u_tech_cnt} 份技术视图文件未纳入当前有效集{_sample_bit}，请先核对「09-未纳入交付清单」确认是否漏纳或标记忽略，再推进人工采纳。'
            )
        action_callout = (_callout_tone, f'{_callout_prefix}{_narr_zh}')

    title_owner = f'{owner} / {business_ip}' if business_ip else owner
    identity_cards = [
        ('供应商 (Vendor)', vendor or '未指定', '来源库 (Library)', owner),
    ]
    if business_ip:
        identity_cards.append(('业务 IP 轨道', business_ip, 'IP 类型 (ip_type)', ip_type or '未分类'))
    identity_cards.extend([
        ('当前版本 / 合成有效版本', f'{cur_display_ver}（合成有效版本 {revision}）', '对比基线版本', baseline_display),
        ('本次交付形态', delivery_mode_disp, '关键工程变更', chg_st['change_summary_zh'] or '接口/物理无实质变化'),
        ('质检结论', verdict_zh, '根因归并阻塞', root_cause_disp),
        ('应解析视图覆盖', parse_cov_disp, '运行状态', run_state_zh),
        ('人工采纳状态', acc_status, '最新合成有效版本', latest_rev),
        ('Run ID', report['run_id'], '执行时间 (UTC)', report.get('run_at', '')),
    ])
    if target_raw_disp:
        identity_cards.append(('目标 RAW 主目录', target_raw_disp, '基线 RAW 主目录', base_raw_disp))
    id_sum = report.get('identity_summary') if isinstance(report.get('identity_summary'), dict) else None
    if id_sum and (id_sum.get('relocated_total') or id_sum.get('ambiguous_count')):
        id_disp = format_identity_summary_zh(id_sum)
        fp_kb = round(int(id_sum.get('bytes_read') or 0) / 1024.0, 1)
        fp_disp = f"懒指纹读取 {fp_kb} KB · 缓存命中 {id_sum.get('cache_hits', 0)} · 耗时 {id_sum.get('elapsed_ms', 0)} ms（大二进制默认 192KB 抽样）"
        identity_cards.append(('逻辑身份与五态迁移', id_disp, '四级懒指纹统计', fp_disp))
    if lf_info and lf_info.get('applied'):
        lef_dirs_tot = int(lf_info.get('lef_context_total') or lf_info.get('lef_dirs_total') or 0)
        lef_dirs_cov = int(lf_info.get('lef_context_covered') or lf_info.get('lef_dirs_covered') or 0)
        tot_lib = int(lf_info.get('total_liberty_files') or lf_info.get('total_liberty') or (int(lf_info.get('selected_count') or 0) + int(lf_info.get('skipped_count') or 0)))
        lef_cov_bit = f"（覆盖 {lef_dirs_cov}/{lef_dirs_tot} 个 LEF 目录）" if lef_dirs_tot > 0 else ''
        lf_disp = (
            f"已抽样解析 {lf_info.get('selected_count', 0)} / {tot_lib} 份"
            f"{lef_cov_bit}，其余 {lf_info.get('skipped_count', 0)} 份按配置跳过（预期策略，非漏查）"
        )
        identity_cards.append(('Liberty 抽样策略', lf_disp, '按配置跳过视图', ', '.join(skip_views) if skip_views else '无'))
    elif skip_views:
        identity_cards.append(('解析范围配置', '全量解析可支持视图', '按配置跳过视图', ', '.join(skip_views)))
    # Per-rule summary table for Sheet 00 (no hyperlinks so directory link count remains exact)
    _cat_zh = {'MANIFEST': '清单级', 'FACTS': '结构级', 'DIFF': '对比级'}
    rule_buckets = defaultdict(lambda: {'PASS': 0, 'FAIL': 0, 'INCONCLUSIVE': 0})
    for q in checks:
        cid = q.get('check_id') or ''
        res = q.get('result') or 'INCONCLUSIVE'
        if res not in ('PASS', 'FAIL', 'INCONCLUSIVE'):
            res = 'INCONCLUSIVE'
        rule_buckets[cid][res] += 1
    rule_summary_items = []
    for cid, cnts in rule_buckets.items():
        meta = PATH_CHECK_PLUGIN_META.get(cid) or {}
        rule_zh = short_rule_title_excel(meta.get('description') or cid, cid)
        cat_lbl = _cat_zh.get(meta.get('category', ''), meta.get('category') or '工程检查')
        if cnts['FAIL'] > 0:
            rk, st_zh = 0, 'FAIL'
        elif cnts['INCONCLUSIVE'] > 0:
            rk, st_zh = 1, 'INCONCLUSIVE'
        else:
            rk, st_zh = 2, 'PASS'
        stat_txt = f"通过 {cnts['PASS']} · 失败 {cnts['FAIL']} · 无结论 {cnts['INCONCLUSIVE']}"
        rule_summary_items.append((rk, cid, [f'{rule_zh} ({cid})', cat_lbl, st_zh, stat_txt]))
    # Surface executed lightweight partial diffs (Liberty / Verilog / CDL / SPICE) honestly as PARTIAL
    partial_by_rule = defaultdict(lambda: {'total': 0, 'changed': 0})
    for pc in (report.get('partial_comparisons') or ()):
        v_up = str(pc.get('view') or '').upper()
        p_cid = plugin_for_partial_view(v_up)
        partial_by_rule[p_cid]['total'] += 1
        if pc.get('differences'):
            partial_by_rule[p_cid]['changed'] += 1
    for p_cid, p_cnt in partial_by_rule.items():
        if p_cid in rule_buckets:
            continue
        meta = PATH_CHECK_PLUGIN_META.get(p_cid) or {}
        rule_zh = short_rule_title_excel(meta.get('description') or p_cid, p_cid)
        stat_txt = f"轻量对比 {p_cnt['total']} 份 · 有变化 {p_cnt['changed']} 份（仅部分解析）"
        rule_summary_items.append((1, p_cid, [f'{rule_zh} ({p_cid})', '对比级', 'PARTIAL', stat_txt]))
    rule_summary_items.sort(key=lambda x: (x[0], x[1]))
    rule_summary_rows = [item[2] for item in rule_summary_items]

    up_to_rev_hist = context.get('up_to_rev_history') or []
    evolution_rows = []
    if len(up_to_rev_hist) >= 2:
        for ev in up_to_rev_hist:
            disp_v = str(ev.get('display_version') or ev.get('source_version') or ev.get('revision') or '')
            rev_s = str(ev.get('revision') or '')
            rev_lbl = f'{disp_v}（合成有效版本 {rev_s}）' if (disp_v and disp_v != rev_s) else f'合成有效版本 {rev_s}'
            tags = []
            if ev.get('is_current'):
                tags.append('当前版')
            if ev.get('is_accepted'):
                tags.append('已采纳')
            if tags:
                rev_lbl += f" [{' / '.join(tags)}]"
            fc_rc = int(ev.get('fail_root_causes') or 0)
            fc_raw = int(ev.get('fail_checks') or 0)
            fail_bit = f"阻塞 {fc_rc} 类（{fc_raw} 条）" if fc_rc else f"失败 {fc_raw}"
            evolution_rows.append([
                rev_lbl,
                str(ev.get('delivery_delta_zh') or ev.get('source_version') or '—'),
                str(ev.get('decision_badge_zh') or ev.get('verdict_text') or '未检查'),
                f"合成全集 {ev.get('member_count', 0)} · {fail_bit} · 变更 {ev.get('change_summary_zh') or '无'}",
            ])

    overview_spec = {
        'name': '00-决策概览',
        'kind': 'overview',
        'tab_color': '#1B365D',
        'title': f'IP 库质量检查决策报告 · {vendor + " / " if vendor else ""}{title_owner} · {cur_display_ver}（合成有效版本 {revision}）',
        'subtitle': f"Run ID: {report['run_id']}  |  执行时间: {report.get('run_at', '')}  |  本报告严格限定为当前单版本范围（不含非本版无关历史文件），未检查项不视为通过。",
        'action_callout': action_callout,
        'identity_cards': identity_cards,
        'evolution_headers': ['合成有效版本 (≤ 本版)', '主要交付来源', '质检结论', '规模与检查摘要'],
        'evolution_rows': evolution_rows,
        'evolution_col_specs': [
            {'kind': 'text', 'min_w': 20, 'max_w': 28},
            {'kind': 'center', 'min_w': 18, 'max_w': 26},
            {'kind': 'status', 'min_w': 16, 'max_w': 20},
            {'kind': 'text', 'min_w': 32, 'max_w': 52},
        ],
        'kpi_cards': [
            ('合成有效集成员总数', curr_total, '应解析覆盖 / 部分解析', f"{parse_st['parsed']} / {parse_st['active_parseable']}（部分 {parse_counts['PARTIAL']}）"),
            (
                ('策略跳过 / 暂不支持', f"{parse_st['policy_skipped']} / {parse_st['non_parseable']}", '解析失败文件', fail_files)
                if parse_st['policy_skipped'] > 0
                else ('非解析二进制/文档', parse_st['non_parseable'], '解析失败文件', fail_files)
            ),
            ('来源变化 / 新增 / 移除', f"{src_counts['来源变化']} / {src_counts['新增']} / {src_counts['移除']}" if baseline else '无基线', '实质内容变化文件', chg_st['substantive_diff_files'] if baseline else '无基线'),
            ('检查通过 / 失败 / 不确定', f'{pass_checks} / {fail_checks} / {inc_checks}', '对象与Pin差异（合并后）', len(diff_rows)),
            ('顶层 Macro/Cell 数', len(macro_rows), 'Formal NL 一致 / 漂移', f'{nl_match_count} / {nl_drift_count}'),
            (
                '源交付未纳入有效集',
                (
                    f'待确认 {u_active_cnt}（技术 {u_tech_cnt} / 文档及其他 {u_nontech_cnt}）'
                    + (f' · 已忽略 {u_ign_cnt}' if u_ign_cnt else '')
                    if (u_active_cnt or u_ign_cnt)
                    else '0（关联源交付已全量纳入）'
                ),
                '有效集完整性提示',
                '存在未纳入技术视图，详见 09-未纳入交付清单' if u_tech_cnt > 0 else ('仅含文档/已忽略项' if (u_active_cnt or u_ign_cnt) else '无漏纳差异'),
            ),
        ],
        'rule_summary_headers': ['检查规则', '类别', '结论', '结果统计'],
        'rule_summary_rows': rule_summary_rows,
        'rule_summary_col_specs': [
            {'kind': 'text', 'min_w': 28, 'max_w': 48},
            {'kind': 'center', 'min_w': 10, 'max_w': 14},
            {'kind': 'status', 'min_w': 14, 'max_w': 18},
            {'kind': 'text', 'min_w': 26, 'max_w': 44},
        ],
        'root_cause_headers': ['规则标识', '状态 / 类别', '对象与重复次数', '代表性异常说明'],
        'root_cause_rows': root_cause_rows,
        'root_cause_col_specs': [
            {'kind': 'text', 'min_w': 24, 'max_w': 36},
            {'kind': 'status', 'min_w': 16, 'max_w': 22},
            {'kind': 'text', 'min_w': 26, 'max_w': 40},
            {'kind': 'text', 'min_w': 36, 'max_w': 58},
        ],
        'doc_digest_headers': ['文档类型', '来源版本', '相对路径', 'README 要点预览 / 检索提示'],
        'doc_digest_rows': doc_digest_rows,
        'doc_digest_col_specs': [
            {'kind': 'center', 'min_w': 12, 'max_w': 16},
            {'kind': 'center', 'min_w': 16, 'max_w': 22},
            {'kind': 'text', 'min_w': 26, 'max_w': 40},
            {'kind': 'text', 'min_w': 40, 'max_w': 64},
        ],
        'directory_headers': ['工作表（点击跳转）', '记录数', '关键指标摘要', '表内核心内容'],
        'directory_rows': directory_rows,
        'directory_col_specs': [
            {'kind': 'link', 'min_w': 22, 'max_w': 28},
            {'kind': 'int', 'min_w': 10, 'max_w': 12},
            {'kind': 'text', 'min_w': 36, 'max_w': 56},
            {'kind': 'text', 'min_w': 38, 'max_w': 58},
        ],
        'boundaries': [
            ('检查范围与红线', (report.get('note') or '仅覆盖已列出规则与已解析视图。') + ' 规则 PASS 不等于整库通过（未覆盖 GDS/DB/PVT/时序），亦不等同于人工采纳。'),
            ('来源与证据边界', '版本来源变化 ≠ 内容变化；文件名 Corner 提示 ≠ 业务身份确权；本报告仅反映已保存快照与共享池证据。'),
        ],
        'verdict_code': verdict_code,
    }

    # Build dynamic SUBTOTAL bars for Sheets 02, 05, 06
    m_end = 5 + len(matrix_table)
    matrix_subtotal = (
        {
            'label': '动态筛选汇总（筛选下方任意列，可见文件数与累计交付数自动重算）：',
            'formulas': {
                2: (f'=SUBTOTAL(103,C6:C{m_end})', len(matrix_table), 'int'),
                9: (f'=SUBTOTAL(109,J6:J{m_end})', total_raw_occ, 'int'),
            },
        }
        if matrix_table else None
    )

    lef_end = 5 + len(lef_rows)
    lef_subtotal = (
        {
            'label': '动态筛选汇总（筛选后自动重算 Macro 数、面积、总/信号/PG Pin 合计）：',
            'formulas': {
                2: (f'=SUBTOTAL(103,C6:C{lef_end})', len(lef_rows), 'int'),
                5: (f'=SUBTOTAL(109,F6:F{lef_end})', round(lef_sum_area, 4), 'float'),
                7: (f'=SUBTOTAL(109,H6:H{lef_end})', lef_sum_pins, 'int'),
                8: (f'=SUBTOTAL(109,I6:I{lef_end})', lef_sum_sig, 'int'),
                9: (f'=SUBTOTAL(109,J6:J{lef_end})', lef_sum_pg, 'int'),
            },
        }
        if lef_rows else None
    )

    lib_end = 5 + len(lib_rows)
    lib_subtotal = (
        {
            'label': '动态筛选汇总（可按文件名 Corner 提示筛选，自动重算 Cell、信号 Pin 与 INTERNAL 跳过合计）：',
            'formulas': {
                3: (f'=SUBTOTAL(103,D6:D{lib_end})', len(lib_rows), 'int'),
                4: (f'=SUBTOTAL(109,E6:E{lib_end})', lib_sum_sig, 'int'),
                6: (f'=SUBTOTAL(109,G6:G{lib_end})', lib_sum_in, 'int'),
                7: (f'=SUBTOTAL(109,H6:H{lib_end})', lib_sum_out, 'int'),
                8: (f'=SUBTOTAL(109,I6:I{lib_end})', lib_sum_io, 'int'),
                9: (f'=SUBTOTAL(109,J6:J{lib_end})', lib_sum_other, 'int'),
                10: (f'=SUBTOTAL(109,K6:K{lib_end})', lib_sum_internal, 'int'),
            },
        }
        if lib_rows else None
    )

    table_sheets = [
        {
            'name': '01-风险与检查',
            'kind': 'table',
            'tab_color': risk_tab,
            'back_sheet': '00-决策概览',
            'title': f'01 · 工程检查与风险清单 — {owner} ({revision})',
            'subtitle': scope_line + '  |  按严重度置顶（FAIL / FAILED → INCONCLUSIVE → PASS）；点击「差异钻取」直达逐 Pin 明细。',
            'headers': ['序号', '类别', '检查项 / 问题ID', '结论', '覆盖度', '差异钻取', '涉及文件', '异常摘要 / 结论说明', '事实证据文件', '规则名称'],
            'rows': risk_rows,
            'col_specs': [
                {'kind': 'int', 'min_w': 8, 'max_w': 10},
                {'kind': 'center', 'min_w': 11, 'max_w': 14},
                {'kind': 'text', 'min_w': 24, 'max_w': 30},
                {'kind': 'status', 'min_w': 13, 'max_w': 16},
                {'kind': 'center', 'min_w': 12, 'max_w': 15},
                {'kind': 'link_center', 'min_w': 18, 'max_w': 26},
                {'kind': 'text', 'min_w': 32, 'max_w': 48},
                {'kind': 'text', 'min_w': 36, 'max_w': 56},
                {'kind': 'text', 'min_w': 28, 'max_w': 46},
                {'kind': 'text', 'min_w': 20, 'max_w': 32},
            ],
            'empty_message': '本次检查未配置检查项且无文件解析失败。',
        },
        {
            'name': '02-文件版本矩阵',
            'kind': 'table',
            'tab_color': '#334155',
            'back_sheet': '00-决策概览',
            'subtotal': matrix_subtotal,
            'title': f'02 · 文件版本与状态矩阵 — {owner} ({revision} vs {baseline_display})',
            'subtitle': scope_line + '  |  仅含本版有效成员及相对基线移除项（已剔除非本版历史无关文件）；展示五态中文状态，末两列附基线/目标 RAW 绝对路径。',
            'headers': ['有效集归属', 'View', '相对路径', '来源关系', '基线来源版本', '目标来源版本', '解析状态', '内容对比结论', 'Formal NL 现状', 'RAW 版本数', 'RAW 最新版本', '基线 RAW 绝对路径', '目标 RAW 绝对路径'],
            'rows': matrix_table,
            'col_specs': [
                {'kind': 'status', 'min_w': 16, 'max_w': 20},
                {'kind': 'center', 'min_w': 11, 'max_w': 14},
                {'kind': 'text', 'min_w': 34, 'max_w': 50},
                {'kind': 'status', 'min_w': 12, 'max_w': 16},
                {'kind': 'center', 'min_w': 18, 'max_w': 24},
                {'kind': 'center', 'min_w': 18, 'max_w': 24},
                {'kind': 'status', 'min_w': 18, 'max_w': 22},
                {'kind': 'status', 'min_w': 14, 'max_w': 18},
                {'kind': 'status', 'min_w': 18, 'max_w': 24},
                {'kind': 'int', 'min_w': 11, 'max_w': 13},
                {'kind': 'center', 'min_w': 18, 'max_w': 24},
                {'kind': 'text', 'min_w': 32, 'max_w': 54},
                {'kind': 'text', 'min_w': 32, 'max_w': 54},
            ],
            'empty_message': '当前库索引中暂无文件记录。',
        },
        {
            'name': '03-对象与接口差异',
            'kind': 'table',
            'tab_color': diff_tab,
            'back_sheet': '00-决策概览',
            'title': f'03 · 对象变化与接口差异明细 — {owner} ({revision} vs {baseline_display})',
            'subtitle': scope_line + diff_sub_extra,
            'headers': ['差异来源', 'View', '相对路径', '对象类型', '对象名称', '差异类型', '旧值 / LEF参考', '新值 / Liberty实测', '说明与变化量', '证据文件', '处理性质', '基线 RAW 绝对路径', '目标 RAW 绝对路径'],
            'rows': diff_rows,
            'col_specs': [
                {'kind': 'center', 'min_w': 15, 'max_w': 18},
                {'kind': 'center', 'min_w': 12, 'max_w': 18},
                {'kind': 'text', 'min_w': 30, 'max_w': 48},
                {'kind': 'center', 'min_w': 10, 'max_w': 14},
                {'kind': 'text', 'min_w': 24, 'max_w': 40},
                {'kind': 'status', 'min_w': 14, 'max_w': 18},
                {'kind': 'text', 'min_w': 16, 'max_w': 32},
                {'kind': 'text', 'min_w': 16, 'max_w': 32},
                {'kind': 'text', 'min_w': 34, 'max_w': 54},
                {'kind': 'text', 'min_w': 28, 'max_w': 48},
                {'kind': 'status', 'min_w': 14, 'max_w': 18},
                {'kind': 'text', 'min_w': 32, 'max_w': 54},
                {'kind': 'text', 'min_w': 32, 'max_w': 54},
            ],
            'empty_message': diff_empty,
        },
        {
            'name': '04-MacroView对齐',
            'kind': 'table',
            'tab_color': '#0D9488',
            'back_sheet': '00-决策概览',
            'title': f'04 · 顶层对象 MacroView 对齐矩阵 — {owner} ({revision})',
            'subtitle': macro_sub,
            'headers': ['顶层对象 (Macro / Cell)', '视图齐套', 'LEF', 'Liberty', 'Verilog (部分)', 'CDL / SPICE (部分)', 'GDS (有效集状态)', 'DB (有效集状态)', '对齐说明'],
            'rows': macro_rows,
            'col_specs': [
                {'kind': 'text', 'min_w': 24, 'max_w': 38},
                {'kind': 'center', 'min_w': 11, 'max_w': 13},
                {'kind': 'text', 'min_w': 26, 'max_w': 44},
                {'kind': 'text', 'min_w': 28, 'max_w': 48},
                {'kind': 'text', 'min_w': 24, 'max_w': 40},
                {'kind': 'text', 'min_w': 24, 'max_w': 40},
                {'kind': 'status', 'min_w': 18, 'max_w': 24},
                {'kind': 'status', 'min_w': 14, 'max_w': 22},
                {'kind': 'status', 'min_w': 24, 'max_w': 40},
            ],
            'empty_message': '本次检查未解析到顶层 Macro / Cell / Module 对象。',
        },
        {
            'name': '05-LEF宏明细',
            'kind': 'table',
            'tab_color': '#475569',
            'back_sheet': '00-决策概览',
            'subtotal': lef_subtotal,
            'title': f'05 · LEF Macro 物理与引脚明细 — {owner} ({revision})',
            'subtitle': scope_line + '  |  面积与宽高比使用动态公式；PG 引脚名取自 LEF USE POWER/GROUND（LEF-Liberty 检查仅比对信号 Pin）。',
            'headers': ['相对路径', '来源版本', 'Macro 名称', '宽度 (um)', '高度 (um)', '面积 (um²)', '宽高比 (W/H)', '总 Pin 数', '信号 Pin 数', 'PG Pin 数', 'PG 引脚名', '信号方向分布', '解析覆盖范围', '共享池证据'],
            'rows': lef_rows,
            'col_specs': [
                {'kind': 'text', 'min_w': 26, 'max_w': 42},
                {'kind': 'center', 'min_w': 18, 'max_w': 22},
                {'kind': 'text', 'min_w': 22, 'max_w': 34},
                {'kind': 'float', 'min_w': 12, 'max_w': 15},
                {'kind': 'float', 'min_w': 12, 'max_w': 15},
                {'kind': 'float', 'min_w': 14, 'max_w': 18},
                {'kind': 'float', 'min_w': 13, 'max_w': 15},
                {'kind': 'int', 'min_w': 11, 'max_w': 13},
                {'kind': 'int', 'min_w': 12, 'max_w': 14},
                {'kind': 'int', 'min_w': 11, 'max_w': 13},
                {'kind': 'text', 'min_w': 14, 'max_w': 28},
                {'kind': 'text', 'min_w': 22, 'max_w': 34},
                {'kind': 'text', 'min_w': 26, 'max_w': 42},
                {'kind': 'text', 'min_w': 26, 'max_w': 40},
            ],
            'empty_message': '本次检查未解析到 LEF Macro 记录。',
        },
        {
            'name': '06-Liberty单元明细',
            'kind': 'table',
            'tab_color': '#475569',
            'back_sheet': '00-决策概览',
            'subtotal': lib_subtotal,
            'title': f'06 · Liberty Cell 信号接口明细 — {owner} ({revision})',
            'subtitle': scope_line + '\n注：信号 Pin 数已按 Liberty 规范剔除 direction:internal 内部节点（单独列于「INTERNAL 跳过」列），与跨视图信号 Pin 一致性核验完全同口径；「文件名 Corner 提示」仅供参考，当前未解析 PVT/PG/时序弧。',
            'headers': ['相对路径', '文件名 Corner 提示', '来源版本', 'Cell 名称', '信号 Pin 数', '相对 LEF 信号Pin', 'INPUT', 'OUTPUT', 'INOUT', '其他方向', 'INTERNAL 跳过', '共享池证据'],
            'rows': lib_rows,
            'col_specs': [
                {'kind': 'text', 'min_w': 32, 'max_w': 48},
                {'kind': 'center', 'min_w': 18, 'max_w': 24},
                {'kind': 'center', 'min_w': 18, 'max_w': 22},
                {'kind': 'text', 'min_w': 22, 'max_w': 34},
                {'kind': 'int', 'min_w': 12, 'max_w': 14},
                {'kind': 'status', 'min_w': 18, 'max_w': 24},
                {'kind': 'int', 'min_w': 9, 'max_w': 11},
                {'kind': 'int', 'min_w': 10, 'max_w': 12},
                {'kind': 'int', 'min_w': 9, 'max_w': 11},
                {'kind': 'int', 'min_w': 10, 'max_w': 12},
                {'kind': 'int', 'min_w': 13, 'max_w': 15},
                {'kind': 'text', 'min_w': 26, 'max_w': 40},
            ],
            'empty_message': '本次检查未解析到 Liberty Cell 记录。',
        },
        {
            'name': '07-正式库与证据溯源',
            'kind': 'provenance',
            'tab_color': '#64748B',
            'back_sheet': '00-决策概览',
            'title': f'07 · Formal NL 正式链接与证据溯源 — {owner} ({revision})',
            'subtitle': scope_line + '  |  上表核对 Formal NL 软链相对当前合成有效版本的一致/漂移状态；下表映射本次解析所使用的内容寻址共享池文件。',
            'formal_headers': ['正式阶段', '观测时间', 'View', 'RAW 相对路径', '与当前有效集关系', '链接状态', '链接路径', '链接目标', '解析目标路径'],
            'formal_rows': formal_rows,
            'formal_col_specs': [
                {'kind': 'center', 'min_w': 12, 'max_w': 18},
                {'kind': 'center', 'min_w': 20, 'max_w': 24},
                {'kind': 'center', 'min_w': 11, 'max_w': 14},
                {'kind': 'text', 'min_w': 30, 'max_w': 44},
                {'kind': 'status', 'min_w': 18, 'max_w': 22},
                {'kind': 'status', 'min_w': 15, 'max_w': 18},
                {'kind': 'text', 'min_w': 28, 'max_w': 46},
                {'kind': 'text', 'min_w': 26, 'max_w': 44},
                {'kind': 'text', 'min_w': 28, 'max_w': 46},
            ],
            'formal_empty': '尚未在已扫描的 Formal NL 正式目录中发现该库的软链引用。',
            'prov_headers': ['逻辑引用', 'View', '相对路径', '来源版本', '解析状态', '共享池磁盘文件', '源文件 SHA-256 (前16位)', '解析器', '解析覆盖范围'],
            'prov_rows': provenance_rows,
            'prov_col_specs': [
                {'kind': 'text', 'min_w': 24, 'max_w': 36},
                {'kind': 'center', 'min_w': 11, 'max_w': 14},
                {'kind': 'text', 'min_w': 30, 'max_w': 44},
                {'kind': 'center', 'min_w': 18, 'max_w': 22},
                {'kind': 'status', 'min_w': 12, 'max_w': 16},
                {'kind': 'text', 'min_w': 28, 'max_w': 40},
                {'kind': 'center', 'min_w': 20, 'max_w': 22},
                {'kind': 'text', 'min_w': 24, 'max_w': 36},
                {'kind': 'text', 'min_w': 28, 'max_w': 46},
            ],
            'prov_empty': '本次检查未产生已解析的 FileFacts 证据。',
        },
    ]

    if has_pvt_sheet:
        ps = pvt_inventory.get('summary') or {}
        pvt_end = 5 + len(pvt_table_rows)
        pvt_subtotal = (
            {
                'label': '动态筛选汇总（按 Process/Voltage/Temp/RC 三维轴筛选后自动重算 Corner 与 .lib/.db 文件数）：',
                'formulas': {
                    0: (f'=SUBTOTAL(103,A6:A{pvt_end})', len(pvt_table_rows), 'int'),
                    9: (f'=SUBTOTAL(109,J6:J{pvt_end})', int(ps.get('lib_files') or 0), 'int'),
                    10: (f'=SUBTOTAL(109,K6:K{pvt_end})', int(ps.get('db_files') or 0), 'int'),
                },
            }
            if pvt_table_rows else None
        )
        table_sheets.append({
            'name': '08-PVT与RC统计',
            'kind': 'table',
            'tab_color': '#0D5659',
            'back_sheet': '00-决策概览',
            'subtotal': pvt_subtotal,
            'title': f'08 · PVT 与 RC Corner 齐套统计 — {owner} ({revision})',
            'subtitle': scope_line + '  |  纯路径清单提取（Process 原文 / Voltage / Temp / RC 三维正交轴：主 RC 偏置、耦合轴 CC、T 版与原文），不含磁盘重扫描。',
            'headers': ['Process', 'Voltage', 'Temp', 'RC 主偏置', '耦合轴 (CC)', 'T 版', 'RC 原文', '模型 / 类型', '目录上下文', '.lib 数', '.db 数', '配对状态', '代表文件路径'],
            'rows': pvt_table_rows,
            'col_specs': [
                {'kind': 'center', 'min_w': 11, 'max_w': 14},
                {'kind': 'center', 'min_w': 14, 'max_w': 20},
                {'kind': 'center', 'min_w': 10, 'max_w': 12},
                {'kind': 'center', 'min_w': 12, 'max_w': 15},
                {'kind': 'center', 'min_w': 12, 'max_w': 15},
                {'kind': 'center', 'min_w': 8, 'max_w': 10},
                {'kind': 'center', 'min_w': 16, 'max_w': 24},
                {'kind': 'center', 'min_w': 12, 'max_w': 18},
                {'kind': 'text', 'min_w': 16, 'max_w': 26},
                {'kind': 'int', 'min_w': 9, 'max_w': 11},
                {'kind': 'int', 'min_w': 9, 'max_w': 11},
                {'kind': 'status', 'min_w': 12, 'max_w': 15},
                {'kind': 'text', 'min_w': 36, 'max_w': 56},
            ],
            'empty_message': '当前版本无 .lib / .db 时序视图。',
        })

    if has_unadopted_sheet:
        table_sheets.append({
            'name': '09-未纳入交付清单',
            'kind': 'table',
            'tab_color': '#D97706' if u_tech_cnt > 0 else '#64748B',
            'back_sheet': '00-决策概览',
            'title': f'09 · 源交付未纳入有效集清单 — {owner} ({revision})',
            'subtitle': (
                scope_line
                + '  |  列出本版关联源交付（及最新交付）中未纳入当前有效集的文件差集；不混入 02 有效成员矩阵与 05-LEF宏明细。'
                + '若确认业务有意不纳入，请在配置 ignored_unadopted_files 中标记忽略。'
            ),
            'headers': ['View', '分类', '相对路径', '所在源交付版本', '处置状态', '未纳入来源说明', '源交付绝对路径'],
            'rows': unadopted_rows,
            'col_specs': [
                {'kind': 'center', 'min_w': 11, 'max_w': 14},
                {'kind': 'center', 'min_w': 12, 'max_w': 15},
                {'kind': 'text', 'min_w': 32, 'max_w': 50},
                {'kind': 'center', 'min_w': 18, 'max_w': 24},
                {'kind': 'status', 'min_w': 14, 'max_w': 18},
                {'kind': 'text', 'min_w': 28, 'max_w': 46},
                {'kind': 'text', 'min_w': 36, 'max_w': 60},
            ],
            'empty_message': '关联源交付文件已全部纳入当前有效集。',
        })

    return {
        'properties': {
            'title': f'IP 库检查报告 · {owner} ({revision})',
            'subject': '路径式合成有效版本检查结论、文件矩阵与 FileFacts 证据',
        },
        'sheets': [overview_spec, *table_sheets],
    }


def build_path_sheets(report):
    """Flat (name, headers, rows) projection for inspection or tabular consumers."""
    spec = build_path_workbook_spec(report)
    out = []
    for sh in spec['sheets']:
        if sh['kind'] == 'overview':
            rows = [[k1, v1, k2, v2] for k1, v1, k2, v2 in sh['identity_cards']]
            rows.extend([[k1, v1, k2, v2] for k1, v1, k2, v2 in sh['kpi_cards']])
            out.append((sh['name'], ['字段', '值', '字段2', '值2'], rows))
        elif sh['kind'] == 'provenance':
            out.append((sh['name'], sh['formal_headers'], sh['formal_rows']))
        else:
            out.append((sh['name'], sh['headers'], sh['rows']))
    return out
