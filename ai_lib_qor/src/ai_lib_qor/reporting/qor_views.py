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
        _safe_stat_token(folder / 'delivery'),
        _safe_stat_token(folder / 'formal'),
        _safe_stat_token(folder / 'effective'),
        _safe_stat_token(excel_path),
        _safe_stat_token(check_path.with_suffix('.html')),
        pool_stats,
        standalone_stats,
        part_stat,
    )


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


# Backward-compatible re-exports from modular split files
from .facts_views import (  # noqa: E402, F401
    FACTS_VIEW_REGISTRY,
    _extract_pin_map,
    _text,
    _view_generic,
    _view_lef,
    _view_liberty,
    _view_netlist,
    _view_verilog,
    build_facts_diff,
    build_facts_view,
    load_fact_object,
    paginate_facts_diff,
    paginate_facts_view,
    register_facts_view,
)
from .qor_formal_overall_views import (  # noqa: E402, F401
    build_formal_check_view,
    build_overall_view,
)
from ai_lib_qor.application.path_query import latest_check_for_scope  # noqa: E402, F401
