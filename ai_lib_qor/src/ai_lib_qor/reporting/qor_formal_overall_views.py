"""Read-only Formal NL check view and multi-revision Overall QoR view builders."""
from collections import Counter, OrderedDict
import json
from pathlib import Path

from ai_lib_qor.application.facts_pool import load_check_bundle
from ai_lib_qor.sources.layout import library_folder
from ai_lib_qor.versions.store import read_json, read_json_readonly, validate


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
