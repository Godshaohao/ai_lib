"""Reporting-layer Excel rendering orchestrators for saved CheckResult and OverallRun artifacts."""
import json
import os
from pathlib import Path
import time
import uuid

from ai_lib_qor.application.facts_pool import load_check_bundle, resolve_check_file
from ai_lib_qor.application.path_acceptance import acceptance_status
from ai_lib_qor.application.path_config import (
    effective_accepted_findings,
    effective_diff_command,
    effective_pvt_rc_custom_rules,
)
from ai_lib_qor.application.path_query import PathDataQuery, build_track_index_view
from ai_lib_qor.sources.layout import library_folder
from ai_lib_qor.versions.store import validate
from ._report_enrichment import (
    build_delivery_delta_summary,
    build_macro_summary_for_check,
    build_pvt_inventory_for_report,
    build_root_cause_summary,
    extract_readme_digest_for_report,
)
from .excel import render_excel
from .formal_excel import render_formal_excel
from .html_report import (
    render_check_html_report,
    render_formal_check_html_report,
    render_overall_html_report,
)
from .overall_excel import render_overall_excel
from .qor_views import build_check_view, build_formal_check_view, build_overall_view
from .timeline_excel import (
    baseline_display_label,
    build_timeline_model,
    render_timeline_excel_for_scope,
    timeline_excel_filename,
)


def _safe_acceptance(work, vendor, library, business_ip=None):
    try:
        return acceptance_status(work, vendor, library, business_ip=business_ip, limit=5)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _members(index, revision):
    return {
        (view, path): entry
        for view, group in index['views'].items()
        for path, row in group.items()
        for entry in row['effective']
        if entry['revision'] == revision
    }


def _index_source_deltas(index, revision, baseline):
    curr_m = _members(index, revision)
    if not baseline:
        return len(curr_m), None, None, None
    base_m = _members(index, baseline)
    curr_keys = set(curr_m)
    base_keys = set(base_m)
    added = len(curr_keys - base_keys)
    removed = len(base_keys - curr_keys)
    changed = sum(1 for k in (curr_keys & base_keys) if curr_m[k]['version'] != base_m[k]['version'])
    return len(curr_m), added, changed, removed


def render_excel_from_check(work, vendor, library, check_filename, excel_path=None):
    """Pure read-only report renderer decoupled from check execution (atomic file placement)."""
    bundle = load_check_bundle(work, vendor, library, check_filename)
    report = bundle['report']
    if excel_path is None:
        cp = bundle['check_path']
        excel_path = cp.with_suffix('.xlsx') if cp.parent.name == 'log' else bundle['folder'] / ('report_' + report['run_id'] + '.xlsx')
    else:
        excel_path = Path(excel_path)
    if excel_path.is_symlink():
        raise ValueError('Excel 输出路径不能为软链接')
    excel_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = excel_path.parent / f'.{excel_path.stem}.{uuid.uuid4().hex}.tmp.xlsx'
    rendered_at = time.time_ns()
    acceptance = _safe_acceptance(work, vendor, library, business_ip=report.get('business_ip'))
    custom_rules = effective_pvt_rc_custom_rules(work, vendor, library)
    waivers = effective_accepted_findings(work, vendor, library)
    pvt_inventory = build_pvt_inventory_for_report(report, bundle.get('index'), custom_rules=custom_rules)
    doc_digest = extract_readme_digest_for_report(bundle.get('index'), report.get('revision'))
    # Compute changed paths relative to baseline (or delivery_origin under __prev_file__) so Excel Overview
    # tags current-delta vs carried-over issues accurately in all baseline modes.
    idx = bundle.get('index') or {}
    rev = report.get('revision')
    base = report.get('baseline')
    changed_paths = None
    files_list = list(report.get('files') or ())
    if any(isinstance(f, dict) and f.get('delivery_origin') for f in files_list):
        changed_paths = {
            str(f.get('path') or '') for f in files_list
            if isinstance(f, dict) and f.get('delivery_origin') != 'INHERITED' and f.get('path')
        }
    elif base and base != '__prev_file__' and isinstance(idx.get('views'), dict):
        curr_m = _members(idx, rev)
        base_m = _members(idx, base)
        chg_k = (set(curr_m) ^ set(base_m)) | {k for k in (set(curr_m) & set(base_m)) if curr_m[k]['version'] != base_m[k]['version']}
        changed_paths = {p for (_, p) in chg_k}
    root_cause_summary = build_root_cause_summary(report.get('checks'), changed_paths=changed_paths, waivers=waivers)
    from .single_rev_summary import build_up_to_revision_history
    up_to_rev_history = build_up_to_revision_history(
        work,
        vendor,
        library,
        bundle.get('index'),
        rev,
        business_ip=report.get('business_ip'),
        acceptance=acceptance,
        current_report=report,
        waivers=waivers,
    )
    from ai_lib_qor.application.path_config import (
        effective_exclude_patterns,
        effective_scope_policy,
        ignored_unadopted_files,
    )
    ignored_unadopted = ignored_unadopted_files(work, vendor, library)
    excl_pats = effective_exclude_patterns(work, vendor, library)
    eff_scope = effective_scope_policy(work, vendor, library)
    try:
        render_excel(
            {
                **report,
                '_path_context': {
                    'index': bundle['index'],
                    'facts': bundle['facts'],
                    'acceptance': acceptance,
                    'unavailable_facts': bundle['unavailable_facts'],
                    'pvt_inventory': pvt_inventory,
                    'root_cause_summary': root_cause_summary,
                    'doc_digest': doc_digest,
                    'up_to_rev_history': up_to_rev_history,
                    'waivers': waivers,
                    'ignored_unadopted': ignored_unadopted,
                    'effective_exclude_patterns': excl_pats,
                    'effective_scope': eff_scope,
                },
            },
            tmp,
        )
        # Anchor cache freshness before reading acceptance, including changes during rendering.
        os.utime(tmp, ns=(rendered_at, rendered_at))
        os.replace(tmp, excel_path)
    finally:
        tmp.unlink(missing_ok=True)
    return str(excel_path)


def _write_html_atomic(html_path: Path, html_str: str, rendered_at: int) -> str:
    if html_path.is_symlink():
        raise ValueError('HTML 输出路径不能为软链接')
    html_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = html_path.parent / f'.{html_path.stem}.{uuid.uuid4().hex}.tmp.html'
    try:
        tmp.write_text(html_str, encoding='utf-8')
        os.utime(tmp, ns=(rendered_at, rendered_at))
        os.replace(tmp, html_path)
    finally:
        tmp.unlink(missing_ok=True)
    return str(html_path)


def render_html_from_check(work, vendor, library, check_filename, html_path=None):
    """Pure read-only offline HTML renderer co-located and identically named with Excel."""
    folder = library_folder(work, vendor, library)
    cp = resolve_check_file(folder, check_filename)
    view_data = build_check_view(work, vendor, library, cp.name)
    report = view_data['report']
    if html_path is None:
        html_path = cp.with_suffix('.html') if cp.parent.name == 'log' else folder / ('report_' + report['run_id'] + '.html')
    else:
        html_path = Path(html_path)
    rendered_at = time.time_ns()
    index = None
    try:
        raw_idx = PathDataQuery(work).index(vendor, library)
        if report.get('business_ip'):
            index, _, _ = build_track_index_view(folder, vendor, library, raw_idx, report.get('business_ip'))
        else:
            index = raw_idx
    except (OSError, ValueError):
        index = None
    custom_rules = effective_pvt_rc_custom_rules(work, vendor, library)
    waivers = effective_accepted_findings(work, vendor, library)
    pvt_inventory = build_pvt_inventory_for_report(report, index, custom_rules=custom_rules)
    delivery_delta = build_delivery_delta_summary(view_data.get('file_rows'), report)
    chg_paths = delivery_delta['changed_paths'] if delivery_delta['mode'] != 'STATIC' else None
    root_cause_summary = build_root_cause_summary(view_data.get('checks'), changed_paths=chg_paths, waivers=waivers)
    from .view_trend import build_view_count_trend
    doc_digest = extract_readme_digest_for_report(index, report.get('revision'))
    view_trend = build_view_count_trend(index)
    macro_summary = build_macro_summary_for_check(
        folder,
        report,
        file_rows=view_data.get('file_rows'),
        pvt_inventory=pvt_inventory,
    )
    html_str = render_check_html_report(
        view_data,
        pvt_inventory=pvt_inventory,
        root_cause_summary=root_cause_summary,
        delivery_delta=delivery_delta,
        doc_digest=doc_digest,
        view_trend=view_trend,
        macro_summary=macro_summary,
        diff_command=effective_diff_command(work),
    )
    return _write_html_atomic(html_path, html_str, rendered_at)


def render_html_from_formal_check(work, vendor, library, check_filename, html_path=None):
    """Pure read-only offline HTML renderer for saved `formal_check_*.json` reports (co-located with Excel)."""
    folder = library_folder(work, vendor, library)
    cp = resolve_check_file(folder, check_filename)
    view_data = build_formal_check_view(work, vendor, library, cp.name)
    target = cp.with_suffix('.html') if html_path is None else Path(html_path)
    rendered_at = time.time_ns()
    macro_summary = build_macro_summary_for_check(
        folder,
        view_data['report'],
        file_rows=view_data.get('file_rows'),
    )
    from ai_lib_qor.application.path_config import effective_pvt_rc_custom_rules
    html_str = render_formal_check_html_report(
        view_data,
        macro_summary=macro_summary,
        custom_rules=effective_pvt_rc_custom_rules(work, vendor, library),
    )
    return _write_html_atomic(target, html_str, rendered_at)


def render_overall_html_from_saved(work, vendor, library, overall_filename, html_path=None, *, live_index=None):
    """Pure read-only offline HTML renderer for saved `overall_*.json` summaries (co-located with Excel)."""
    folder = library_folder(work, vendor, library)
    overall_path = resolve_check_file(folder, overall_filename)
    ov_data = build_overall_view(work, vendor, library, overall_path.name, live_index=live_index)
    target = overall_path.with_suffix('.html') if html_path is None else Path(html_path)
    rendered_at = time.time_ns()
    html_str = render_overall_html_report(ov_data)
    return _write_html_atomic(target, html_str, rendered_at)


def render_excel_from_formal_check(work, vendor, library, check_filename, excel_path=None):
    """Pure read-only Excel renderer for saved `formal_check_*.json` reports (atomic write)."""
    from ai_lib_qor.application.formal_checks import load_formal_check_bundle
    bundle = load_formal_check_bundle(work, vendor, library, check_filename, hydrate_facts=False)
    report = bundle['report']
    if excel_path is None:
        cp = bundle['check_path']
        excel_path = cp.with_suffix('.xlsx')
    else:
        excel_path = Path(excel_path)
    if excel_path.is_symlink():
        raise ValueError('Excel 输出路径不能为软链接')
    excel_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = excel_path.parent / f'.{excel_path.stem}.{uuid.uuid4().hex}.tmp.xlsx'
    from ai_lib_qor.application.path_config import effective_accepted_findings
    waivers = effective_accepted_findings(work, vendor, library)
    rendered_at = time.time_ns()
    try:
        render_formal_excel(report, tmp, waivers=waivers)
        os.utime(tmp, ns=(rendered_at, rendered_at))
        os.replace(tmp, excel_path)
    finally:
        tmp.unlink(missing_ok=True)
    return str(excel_path)


def render_overall_excel_rows(work, vendor, library, rows, excel_path, *, business_ip=None, ip_type=None):
    """Render library-level or business-IP-track multi-revision overall Excel atomically."""
    excel_path = Path(excel_path)
    if excel_path.is_symlink():
        raise ValueError('Excel 输出路径不能为软链接')
    excel_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = excel_path.parent / f'.{excel_path.stem}.{uuid.uuid4().hex}.tmp.xlsx'
    rendered_at = time.time_ns()
    acceptance = _safe_acceptance(work, vendor, library, business_ip=business_ip)
    owner = {'vendor': vendor, 'library': library}
    if business_ip:
        owner['ip'] = business_ip
    if ip_type:
        owner['ip_type'] = ip_type
    try:
        render_overall_excel(owner, rows, tmp, acceptance=acceptance)
        os.utime(tmp, ns=(rendered_at, rendered_at))
        os.replace(tmp, excel_path)
    finally:
        tmp.unlink(missing_ok=True)
    return str(excel_path)


def render_overall_excel_from_saved(work, vendor, library, overall_filename, excel_path=None):
    """Pure read-only re-renderer for a saved overall_run_*.json without mutating JSON/runs.jsonl."""
    folder = library_folder(work, vendor, library)
    index = PathDataQuery(work).index(vendor, library)
    overall_path = resolve_check_file(folder, overall_filename)
    saved = json.loads(overall_path.read_text(encoding='utf-8'))
    if (saved.get('vendor'), saved.get('library')) != (vendor, library) or not isinstance(saved.get('versions'), list):
        raise ValueError('整体运行记录与当前库归属不一致或格式无效')
    business_ip = saved.get('business_ip')
    ip_type = saved.get('ip_type')
    if business_ip:
        index, eff_ip_type, _ = build_track_index_view(folder, vendor, library, index, business_ip)
        if ip_type is None:
            ip_type = eff_ip_type
    available = index.get('revisions') or []
    rows = []
    for entry in saved['versions']:
        rev = entry['revision']
        pos = available.index(rev) if rev in available else -1
        default_base = available[pos - 1] if pos > 0 else None
        chk_path_raw = entry.get('check')
        chk_file = None
        if chk_path_raw:
            cand = Path(chk_path_raw)
            if cand.is_file() and not cand.is_symlink() and cand.resolve().is_relative_to(folder.resolve()):
                chk_file = cand
            else:
                try:
                    chk_file = resolve_check_file(folder, cand.name)
                except ValueError:
                    chk_file = None
        if not chk_file:
            member_cnt, src_add, src_chg, src_rem = _index_source_deltas(index, rev, default_base)
            rows.append({
                'revision': rev,
                'baseline': default_base,
                'run_id': entry.get('run_id') or '',
                'state': entry.get('state') or 'NOT_CHECKED',
                'plan': '未执行',
                'note': '无已保存的单版本检查结果',
                'checks': [],
                'changes': [],
                'member_count': member_cnt,
                'index_source_added': src_add,
                'index_source_changes': src_chg,
                'index_source_removed': src_rem,
            })
            continue
        check = json.loads(chk_file.read_text(encoding='utf-8'))
        validate(check, 'check_result_path')
        member_cnt, src_add, src_chg, src_rem = _index_source_deltas(index, rev, check.get('baseline'))
        rows.append({
            'revision': rev,
            'baseline': check.get('baseline'),
            'run_id': check['run_id'],
            'run_at': check.get('run_at', ''),
            'state': check['state'],
            'plan': '路径式有效版本检查',
            'summary': check['summary'],
            'checks': check['checks'],
            'changes': check.get('changes') or [],
            'facts_evidence': check.get('facts_evidence') or {},
            'parsed_files': sum(1 for f in check.get('files', []) if f.get('status') == 'PARSED'),
            'member_count': member_cnt,
            'index_source_added': src_add,
            'index_source_changes': src_chg,
            'index_source_removed': src_rem,
            'note': check['note'] + '；从已保存历史结果重新渲染',
            'error': f"解析失败 {check['summary']['failed_files']} 个文件" if check['summary']['failed_files'] else None,
            'comparison_count': len(check['comparisons']),
        })
    target = overall_path.with_suffix('.xlsx') if excel_path is None else Path(excel_path)
    return render_overall_excel_rows(
        work,
        vendor,
        library,
        rows,
        target,
        business_ip=business_ip,
        ip_type=ip_type,
    )
