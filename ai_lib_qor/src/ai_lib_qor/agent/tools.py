"""L1 read-only agent tools and half-offline context pack builder.

Hard guarantees:
- ZERO RAW/Formal filesystem scans: reads strictly from saved `work/` business data & read models.
- Every tool response is bounded to <= 16 KB (`MAX_TOOL_BYTES`) with explicit `truncated` & `total_count`.
- Every tool response returns `evidence_refs` pointing to authoritative immutable files (never SQLite rows).
- NEVER reads or exposes `agent_config.json` or any secret file.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ai_lib_qor.application.formal_health import evaluate_library_formal_health
from ai_lib_qor.application.ip_partition import active_tracks_for_library
from ai_lib_qor.application.path_acceptance import acceptance_status
from ai_lib_qor.application.path_config import get_library_config_view
from ai_lib_qor.application.path_query import (
    PathDataQuery,
    build_track_index_view,
    find_latest_check,
    query_pvt_inventory,
)
from ai_lib_qor.application.view_pairing import analyze_view_pairing, view_pairing_fingerprint
from ai_lib_qor.sources.layout import library_folder
from ai_lib_qor.sources.timestamps import utc_text
from ai_lib_qor.versions.store import read_json_readonly

from .playbooks import load_playbook

MAX_TOOL_BYTES = 16 * 1024
MAX_PAGE_SIZE = 50


def _clamp_page(val: Any, default: int = 1) -> int:
    try:
        return max(1, int(val))
    except (TypeError, ValueError):
        return default


def _clamp_page_size(val: Any, default: int = 30) -> int:
    try:
        return max(1, min(MAX_PAGE_SIZE, int(val)))
    except (TypeError, ValueError):
        return default


def _enforce_budget(payload: dict[str, Any], *, max_bytes: int = MAX_TOOL_BYTES) -> dict[str, Any]:
    """Ensure serialized JSON response never exceeds `max_bytes`, preserving `evidence_refs` & `truncated`."""
    raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    if len(raw) <= max_bytes:
        payload.setdefault('truncated', False)
        return payload
    trimmed = dict(payload)
    trimmed['truncated'] = True
    # Progressively shrink list fields largest-first while keeping metadata and evidence_refs intact
    for _ in range(12):
        list_keys = [
            (k, len(v)) for k, v in trimmed.items()
            if isinstance(v, list) and k != 'evidence_refs' and len(v) > 1
        ]
        if not list_keys:
            break
        target_key = max(list_keys, key=lambda kv: kv[1])[0]
        cur_list = trimmed[target_key]
        trimmed[target_key] = cur_list[: max(1, len(cur_list) // 2)]
        raw = json.dumps(trimmed, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        if len(raw) <= max_bytes:
            return trimmed
    # Final fallback: truncate long string fields
    for k, v in list(trimmed.items()):
        if isinstance(v, str) and len(v) > 400:
            trimmed[k] = v[:400] + '…[truncated]'
    return trimmed


def _rel_work(work: Path, path: Path) -> str:
    try:
        return path.resolve().relative_to(work.resolve()).as_posix()
    except ValueError:
        return path.name


def _resolve_saved_check_path(folder: Path, check_name: str | None) -> tuple[Path, str] | None:
    """Safely locate an explicitly requested saved check JSON inside `folder/log/` or `folder/`."""
    name = str(check_name or '').strip()
    if not name:
        return None
    if '/' in name or '\\' in name or '..' in name or not name.endswith('.json'):
        raise ValueError(f'无效的检查报告文件名: {check_name}')
    schema_name = 'formal_check_result_path' if name.startswith('formal_check_') else 'check_result_path'
    for cand in (folder / 'log' / name, folder / name):
        if cand.is_symlink():
            raise ValueError('检查报告路径不能为符号链接')
        if cand.is_file():
            return cand, schema_name
    return None


def query_library_status(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    business_ip: str | None = None,
) -> dict[str, Any]:
    work_path = Path(work)
    folder = library_folder(work_path, vendor, library)
    query = PathDataQuery(work_path)
    idx = query.index(vendor, library)
    track_info = active_tracks_for_library(work_path, vendor, library)
    if business_ip:
        idx, _, _ = build_track_index_view(folder, vendor, library, idx, business_ip)
    revs = list(idx.get('revisions') or [])
    latest_rev = revs[-1] if revs else None
    latest_chk = find_latest_check(work_path, vendor, library, revision=latest_rev, business_ip=business_ip) if latest_rev else None
    acc = acceptance_status(work_path, vendor, library, limit=5, business_ip=business_ip) if (business_ip or not track_info['is_multi_track']) else None
    vp = analyze_view_pairing(work_path, vendor, library, revision=latest_rev, business_ip=business_ip, save_needs_review=False)

    evidence = [_rel_work(work_path, folder / 'file_index.json')]
    if latest_chk and latest_chk.get('check_path'):
        evidence.append(_rel_work(work_path, Path(latest_chk['check_path'])))
    if vp.get('exists'):
        evidence.append(_rel_work(work_path, folder / 'view_pairing.json'))

    return _enforce_budget({
        'vendor': vendor,
        'library': library,
        'business_ip': business_ip,
        'ip_type': track_info.get('ip_type'),
        'is_multi_track': track_info.get('is_multi_track'),
        'tracks': [t.get('business_ip') for t in (track_info.get('tracks') or ())],
        'delivery_count': len(idx.get('deliveries') or []),
        'latest_deliveries': [d.get('version') for d in (idx.get('deliveries') or [])[-5:]],
        'revision_count': len(revs),
        'latest_revision': latest_rev,
        'latest_check': {
            'run_id': latest_chk.get('run_id'),
            'revision': latest_chk.get('revision'),
            'baseline': latest_chk.get('baseline'),
            'state': latest_chk.get('state'),
            'quality_code': latest_chk.get('quality_code'),
            'quality_text': latest_chk.get('quality_text'),
            'failed_checks': latest_chk.get('failed_checks'),
            'inconclusive_checks': latest_chk.get('inconclusive_checks'),
            'failed_files': latest_chk.get('failed_files'),
            'tooling_status': latest_chk.get('tooling_status'),
        } if latest_chk else None,
        'acceptance': {
            'accepted_revision': acc.get('accepted_revision'),
            'is_current': acc.get('is_current'),
        } if isinstance(acc, dict) else None,
        'view_pairing_summary': {
            'fingerprint': vp['fingerprint'],
            'confirmed_count': len(vp['confirmed_pairs']),
            'ignored_count': len(vp['ignored_pairs']),
            'needs_review_count': len(vp['needs_review']),
        },
        'total_count': len(revs),
        'evidence_refs': evidence,
    })


def get_file_index_summary(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    business_ip: str | None = None,
    view: str | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 30,
) -> dict[str, Any]:
    work_path = Path(work)
    folder = library_folder(work_path, vendor, library)
    idx = PathDataQuery(work_path).index(vendor, library)
    if business_ip:
        idx, _, _ = build_track_index_view(folder, vendor, library, idx, business_ip)

    view_filter = str(view or '').strip().upper()
    q_low = str(q or '').strip().casefold()
    pg = _clamp_page(page)
    ps = _clamp_page_size(page_size)

    rows = []
    view_counts: dict[str, int] = {}
    for vw, group in sorted((idx.get('views') or {}).items()):
        view_counts[vw] = len(group)
        if view_filter and vw != view_filter:
            continue
        for rel_path, info in sorted(group.items()):
            if q_low and q_low not in rel_path.casefold():
                continue
            effs = info.get('effective') or []
            raws = info.get('raw') or []
            rows.append({
                'view': vw,
                'path': rel_path,
                'latest_effective_rev': effs[-1]['revision'] if effs else None,
                'latest_effective_version': effs[-1]['version'] if effs else None,
                'raw_versions': [r['version'] for r in raws[-3:]],
            })

    total = len(rows)
    start = (pg - 1) * ps
    sliced = rows[start: start + ps]
    return _enforce_budget({
        'vendor': vendor,
        'library': library,
        'business_ip': business_ip,
        'view_counts': view_counts,
        'page': pg,
        'page_size': ps,
        'total_count': total,
        'truncated': (start + ps) < total,
        'files': sliced,
        'evidence_refs': [_rel_work(work_path, folder / 'file_index.json')],
    })


def get_check_diff_detail(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    revision: str | None = None,
    check_name: str | None = None,
    business_ip: str | None = None,
    check_id: str | None = None,
    only_issues: bool = True,
    limit: int = 30,
) -> dict[str, Any]:
    work_path = Path(work)
    folder = library_folder(work_path, vendor, library)
    explicit = _resolve_saved_check_path(folder, check_name)
    if explicit is not None:
        chk_path, schema_name = explicit
        doc = read_json_readonly(chk_path, schema_name)
    else:
        target_rev = revision
        if not target_rev:
            idx = PathDataQuery(work_path).index(vendor, library)
            if business_ip:
                idx, _, _ = build_track_index_view(folder, vendor, library, idx, business_ip)
            revs = idx.get('revisions') or []
            target_rev = revs[-1] if revs else None
        if not target_rev:
            return {'error': '该库尚未生成有效版本', 'total_count': 0, 'evidence_refs': []}

        latest = find_latest_check(work_path, vendor, library, revision=target_rev, business_ip=business_ip)
        if not latest or not latest.get('check_path'):
            return {'error': f'{target_rev} 暂无已保存检查报告', 'total_count': 0, 'evidence_refs': []}

        chk_path = Path(latest['check_path'])
        doc = read_json_readonly(chk_path, 'check_result_path')
    cap = _clamp_page_size(limit, default=30)

    cid_filter = str(check_id or '').strip().upper()
    checks_out = []
    for chk in doc.get('checks') or ():
        if cid_filter and str(chk.get('check_id') or '').upper() != cid_filter:
            continue
        if only_issues and chk.get('result') == 'PASS':
            continue
        findings = list(chk.get('findings') or ())
        checks_out.append({
            'check_id': chk.get('check_id'),
            'result': chk.get('result'),
            'severity': chk.get('severity'),
            'coverage': chk.get('coverage'),
            'scope_file_keys': list(chk.get('scope_file_keys') or ())[:12],
            'detail': str(chk.get('detail') or '')[:500],
            'findings_count': len(findings),
            'findings': findings[:10],
        })

    failed_files = [
        {'view': f.get('view'), 'path': f.get('path'), 'note': str(f.get('note') or '')[:240]}
        for f in (doc.get('files') or ())
        if f.get('status') == 'FAILED'
    ]
    changes = list(doc.get('changes') or ())[:20]

    total = len(checks_out)
    return _enforce_budget({
        'vendor': vendor,
        'library': library,
        'business_ip': business_ip,
        'revision': doc.get('revision'),
        'baseline': doc.get('baseline'),
        'run_id': doc.get('run_id'),
        'state': doc.get('state'),
        'summary': doc.get('summary'),
        'tooling': doc.get('tooling'),
        'note': str(doc.get('note') or '')[:400],
        'total_count': total,
        'truncated': total > cap,
        'checks': checks_out[:cap],
        'failed_files': failed_files[:15],
        'changes': changes,
        'evidence_refs': [_rel_work(work_path, chk_path)],
    })


def get_pvt_inventory_summary(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    revision: str | None = None,
    business_ip: str | None = None,
    process: str | None = None,
    voltage: str | None = None,
    temp: str | None = None,
    rc: str | None = None,
    page: int = 1,
    page_size: int = 30,
) -> dict[str, Any]:
    work_path = Path(work)
    folder = library_folder(work_path, vendor, library)
    inv = query_pvt_inventory(
        work_path, vendor, library,
        revision=revision,
        business_ip=business_ip,
    )
    rows = list(inv.get('rows') or ())
    p_f = str(process or '').strip().casefold()
    v_f = str(voltage or '').strip().casefold()
    t_f = str(temp or '').strip().casefold()
    rc_f = str(rc or '').strip().casefold()
    if p_f:
        rows = [r for r in rows if str(r.get('process') or '').casefold() == p_f]
    if v_f:
        rows = [r for r in rows if v_f in str(r.get('voltage') or '').casefold()]
    if t_f:
        rows = [r for r in rows if t_f in str(r.get('temperature') or r.get('temp') or '').casefold()]
    if rc_f:
        rows = [
            r for r in rows
            if any(
                rc_f in str(r.get(k) or '').casefold()
                for k in ('rc', 'rc_base', 'cc_axis', 'rc_raw')
            )
        ]
    pg = _clamp_page(page)
    ps = _clamp_page_size(page_size)
    start = (pg - 1) * ps
    sliced = rows[start: start + ps]
    return _enforce_budget({
        'vendor': vendor,
        'library': library,
        'business_ip': business_ip,
        'revision': inv.get('revision'),
        'has_timing_views': inv.get('has_timing_views'),
        'summary': inv.get('summary'),
        'facets': inv.get('facets'),
        'page': pg,
        'page_size': ps,
        'total_count': len(rows),
        'truncated': (start + ps) < len(rows),
        'rows': sliced,
        'evidence_refs': [_rel_work(work_path, folder / 'file_index.json')],
    })


def get_needs_review_items(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    business_ip: str | None = None,
) -> dict[str, Any]:
    work_path = Path(work)
    folder = library_folder(work_path, vendor, library)
    vp = analyze_view_pairing(work_path, vendor, library, business_ip=business_ip, save_needs_review=False)
    tracks = active_tracks_for_library(work_path, vendor, library)
    ip_review = list(tracks.get('needs_review') or ())

    evidence = [_rel_work(work_path, folder / 'file_index.json')]
    if vp.get('exists'):
        evidence.append(_rel_work(work_path, folder / 'view_pairing.json'))
    if (folder / 'ip_partition.json').is_file():
        evidence.append(_rel_work(work_path, folder / 'ip_partition.json'))

    return _enforce_budget({
        'vendor': vendor,
        'library': library,
        'business_ip': business_ip,
        'view_pairing_fingerprint': vp['fingerprint'],
        'view_pairing_confirmed': vp['confirmed_pairs'],
        'view_pairing_ignored': vp['ignored_pairs'],
        'view_pairing_needs_review': vp['needs_review'],
        'ip_partition_needs_review': ip_review[:25],
        'total_count': len(vp['needs_review']) + len(ip_review),
        'evidence_refs': evidence,
    })


def get_formal_alignment_summary(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    revision: str | None = None,
    business_ip: str | None = None,
    nl_version: str | None = None,
) -> dict[str, Any]:
    """Read-only Formal (NL) link health + alignment vs latest effective revision (zero disk scan)."""
    work_path = Path(work)
    folder = library_folder(work_path, vendor, library)
    idx = PathDataQuery(work_path).index(vendor, library)
    if business_ip:
        idx, _, _ = build_track_index_view(folder, vendor, library, idx, business_ip)
    revs = list(idx.get('revisions') or [])
    target_rev = revision or (revs[-1] if revs else None)

    fh = evaluate_library_formal_health(
        work_path, vendor, library,
        index=idx,
        revision=target_rev,
        nl_version=nl_version,
        max_items=25,
    )
    obs = fh.get('observation') or {}
    align = fh.get('alignment') or {}
    evidence = [_rel_work(work_path, folder / 'file_index.json')]
    if (work_path / 'formal_observations.tsv').is_file():
        evidence.append('formal_observations.tsv')
    snap = fh.get('active_snapshot')
    if isinstance(snap, dict) and snap.get('path'):
        evidence.append(_rel_work(work_path, Path(snap['path'])))

    return _enforce_budget({
        'vendor': vendor,
        'library': library,
        'business_ip': business_ip,
        'revision': target_rev,
        'active_nl_version': fh.get('active_nl_version'),
        'nl_versions': list(fh.get('nl_versions') or ())[:10],
        'health_code': fh.get('health_code'),
        'health_text': fh.get('health_text'),
        'observation': {
            'status': obs.get('status'),
            'observed_at': obs.get('observed_at'),
            'workspace_unresolved_count': obs.get('workspace_unresolved_count', 0),
            'workspace_nl_only_count': obs.get('workspace_nl_only_count', 0),
            'likely_unresolved': list(obs.get('likely_unresolved') or ())[:15],
            'likely_nl_only': list(obs.get('likely_nl_only') or ())[:15],
        },
        'alignment': {
            'status': align.get('status'),
            'status_text': align.get('status_text'),
            'counts': align.get('counts') or {},
            'drifted_items': list(align.get('drifted_items') or ())[:15],
            'missing_in_nl_items': list(align.get('missing_in_nl_items') or ())[:15],
            'extra_in_nl_items': list(align.get('extra_in_nl_items') or ())[:15],
            'unverified_items': list(align.get('unverified_items') or ())[:15],
        },
        'total_count': (
            int((align.get('counts') or {}).get('drifted', 0))
            + int((align.get('counts') or {}).get('missing_in_nl', 0))
            + int((align.get('counts') or {}).get('unverified', 0))
        ),
        'evidence_refs': evidence,
    })


def get_release_comparison_summary(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    revision: str | None = None,
    check_name: str | None = None,
    business_ip: str | None = None,
) -> dict[str, Any]:
    """Release-gate summary separating source changes vs confirmed content diffs, parse blind spots, and issue buckets."""
    work_path = Path(work)
    folder = library_folder(work_path, vendor, library)
    query = PathDataQuery(work_path)
    idx = query.index(vendor, library)
    track_info = active_tracks_for_library(work_path, vendor, library)
    if business_ip:
        idx, _, _ = build_track_index_view(folder, vendor, library, idx, business_ip)
    revs = list(idx.get('revisions') or [])
    target_rev = revision or (revs[-1] if revs else None)
    acc = acceptance_status(work_path, vendor, library, limit=3, business_ip=business_ip) if (business_ip or not track_info['is_multi_track']) else None
    evidence = [_rel_work(work_path, folder / 'file_index.json')]

    explicit = _resolve_saved_check_path(folder, check_name)
    tooling_st = None
    if explicit is not None:
        chk_path, schema_name = explicit
        evidence.append(_rel_work(work_path, chk_path))
        doc = read_json_readonly(chk_path, schema_name)
        from ai_lib_qor.application.path_query import check_tooling_status
        tooling_st = check_tooling_status(doc, work=work_path)
    else:
        if not target_rev:
            return _enforce_budget({
                'vendor': vendor,
                'library': library,
                'business_ip': business_ip,
                'error': '该库尚未生成有效版本',
                'total_count': 0,
                'evidence_refs': evidence,
            })

        latest = find_latest_check(work_path, vendor, library, revision=target_rev, business_ip=business_ip)
        if not latest or not latest.get('check_path'):
            return _enforce_budget({
                'vendor': vendor,
                'library': library,
                'business_ip': business_ip,
                'revision': target_rev,
                'accepted_revision': acc.get('accepted_revision') if isinstance(acc, dict) else None,
                'has_check': False,
                'total_count': 0,
                'evidence_refs': evidence,
            })

        chk_path = Path(latest['check_path'])
        evidence.append(_rel_work(work_path, chk_path))
        doc = read_json_readonly(chk_path, 'check_result_path')
        tooling_st = latest.get('tooling_status')

    files = doc.get('files') or []
    parse_counts = {'PARSED': 0, 'FAILED': 0, 'NOT_CHECKED': 0}
    not_checked_views: dict[str, int] = {}
    failed_files = []
    for f in files:
        st = str(f.get('status') or 'NOT_CHECKED')
        parse_counts[st] = parse_counts.get(st, 0) + 1
        if st == 'NOT_CHECKED':
            vw = str(f.get('view') or 'UNKNOWN')
            not_checked_views[vw] = not_checked_views.get(vw, 0) + 1
        elif st == 'FAILED':
            failed_files.append({'view': f.get('view'), 'path': f.get('path'), 'note': str(f.get('note') or '')[:200]})

    # Aggregate findings by (check_id, result, diff_type) so vendor briefs deduplicate across corners cleanly
    issue_buckets: dict[tuple[str, str, str], dict[str, Any]] = {}
    for chk in doc.get('checks') or ():
        res = str(chk.get('result') or '')
        if res == 'PASS':
            continue
        cid = str(chk.get('check_id') or '')
        findings = chk.get('findings') or []
        if not findings:
            key = (cid, res, 'SUMMARY')
            slot = issue_buckets.setdefault(key, {'check_id': cid, 'result': res, 'diff_type': 'SUMMARY', 'count': 0, 'samples': []})
            slot['count'] += 1
            if len(slot['samples']) < 4:
                slot['samples'].append({'scope': list(chk.get('scope_file_keys') or ())[:3], 'detail': str(chk.get('detail') or '')[:220]})
        else:
            for fd in findings:
                dt = str(fd.get('diff_type') or 'FINDING')
                key = (cid, res, dt)
                slot = issue_buckets.setdefault(key, {'check_id': cid, 'result': res, 'diff_type': dt, 'count': 0, 'samples': []})
                slot['count'] += 1
                if len(slot['samples']) < 5:
                    slot['samples'].append({
                        'object_name': fd.get('object_name'),
                        'path': fd.get('path'),
                        'old_value': fd.get('old_value'),
                        'new_value': fd.get('new_value'),
                        'detail': str(fd.get('detail') or '')[:200],
                    })

    partial_diffs = [
        {
            'view': pc.get('view'),
            'path': pc.get('path'),
            'baseline_version': pc.get('baseline_version'),
            'version': pc.get('version'),
            'note': str(pc.get('note') or '')[:220],
        }
        for pc in (doc.get('partial_comparisons') or ())
        if pc.get('differences')
    ]
    changes = list(doc.get('changes') or ())
    buckets_list = sorted(issue_buckets.values(), key=lambda x: (x['result'] != 'FAIL', -x['count'], x['check_id']))

    # Enrich with unified 3-question Change Brief, Macro physical summary & delta/waiver-aware root causes (zero RAW scan)
    change_brief_compact = None
    macro_summary_compact = None
    delivery_delta_compact = None
    root_causes_compact = None
    single_rev_summary_compact = None
    try:
        from ai_lib_qor.application.path_config import effective_accepted_findings
        from ai_lib_qor.reporting._report_enrichment import (
            build_delivery_delta_summary,
            build_macro_summary_for_check,
            build_root_cause_summary,
            build_version_change_brief,
        )
        from ai_lib_qor.reporting.qor_views import build_check_view
        from ai_lib_qor.reporting.single_rev_summary import build_single_revision_summary

        if chk_path.name.startswith('formal_check_'):
            ms = build_macro_summary_for_check(folder, doc, max_macros=15)
            macro_summary_compact = {'summary': ms['summary'], 'rows': ms['rows'][:15]} if ms.get('has_macros') else None
        else:
            cv = build_check_view(work_path, vendor, library, chk_path.name, live_index=idx)
            cb = cv.get('change_brief') or build_version_change_brief(
                doc, file_rows=cv.get('file_rows'), checks=cv.get('checks'), source_version=cv.get('source_version', ''),
            )
            change_brief_compact = {
                'source_version': cb.get('source_version'),
                'baseline': cb.get('baseline'),
                'counts': cb.get('counts'),
                'content_changes': (cb.get('content_changes') or [])[:15],
                'compared_files': (cb.get('compared_files') or [])[:12],
            }
            dd = cv.get('delivery_delta') or build_delivery_delta_summary(cv.get('file_rows'), doc)
            delivery_delta_compact = {
                'mode': dd.get('mode'),
                'mode_zh': dd.get('mode_zh'),
                'headline': dd.get('headline'),
                'changed_views': dd.get('changed_views'),
            }
            waivers = effective_accepted_findings(work_path, vendor, library)
            rc_rows = cv.get('root_cause_summary') or build_root_cause_summary(cv.get('checks'), waivers=waivers)
            root_causes_compact = rc_rows[:15]
            ms = build_macro_summary_for_check(folder, doc, file_rows=cv.get('file_rows'), max_macros=15)
            macro_summary_compact = {'summary': ms['summary'], 'rows': ms['rows'][:15]} if ms.get('has_macros') else None
            srs = cv.get('single_rev_summary') or build_single_revision_summary(
                doc,
                idx,
                work=work_path,
                acceptance=acc,
                formal_alignment=cv.get('formal_alignment'),
                macro_summary=ms,
                raw_dir_summary=cv.get('raw_dir_summary'),
                source_version=cv.get('source_version', ''),
            )
            single_rev_summary_compact = {
                'display_version': srs.get('display_version'),
                'snapshot_label': srs.get('snapshot_label'),
                'decision_badge_zh': srs.get('decision_badge_zh'),
                'narrative_zh': srs.get('narrative_zh'),
                'verdict': srs.get('verdict'),
                'blocker_lines': srs.get('blocker_lines'),
                'fail_root_causes': srs.get('fail_root_causes'),
                'waived_fail_root_causes': srs.get('waived_fail_root_causes'),
                'active_parseable': srs.get('active_parseable'),
                'active_parse_pct': srs.get('active_parse_pct'),
                'identity_summary_zh': srs.get('identity_summary_zh'),
                'identity_counts': srs.get('identity_counts'),
                'scope_counts': srs.get('scope_counts'),
                'formal_status_zh': srs.get('formal_status_zh'),
                'up_to_rev_history': (srs.get('up_to_rev_history') or [])[-6:],
            }
    except (OSError, ValueError, TypeError):
        pass

    return _enforce_budget({
        'vendor': vendor,
        'library': library,
        'business_ip': business_ip,
        'revision': doc.get('revision'),
        'baseline': doc.get('baseline'),
        'accepted_revision': acc.get('accepted_revision') if isinstance(acc, dict) else None,
        'is_accepted_current': acc.get('is_current') if isinstance(acc, dict) else None,
        'has_check': True,
        'run_id': doc.get('run_id'),
        'check_name': chk_path.name,
        'state': doc.get('state'),
        'summary': doc.get('summary') or {},
        'tooling_status': tooling_st,
        'single_rev_summary': single_rev_summary_compact,
        'delivery_delta': delivery_delta_compact,
        'change_brief': change_brief_compact,
        'macro_summary': macro_summary_compact,
        'root_cause_summary': root_causes_compact,
        'parse_coverage': {
            'total_files': len(files),
            'counts': parse_counts,
            'not_checked_views': not_checked_views,
            'failed_files': failed_files[:10],
        },
        'issue_buckets': buckets_list[:20],
        'content_changes_count': len(changes),
        'content_changes': changes[:20],
        'partial_diff_count': len(partial_diffs),
        'partial_diffs': partial_diffs[:12],
        'total_count': len(buckets_list) + len(changes) + len(partial_diffs),
        'evidence_refs': evidence,
    })


def get_script_template_content(
    work: str | Path,
    template_name: str,
) -> dict[str, Any]:
    """Read-only inspection of one built-in or workspace EDA script template plus its workspace CAS fingerprint."""
    import hashlib
    from ai_lib_qor.reporting.eda_scripts import list_script_templates

    work_path = Path(work)
    name = str(template_name or '').strip()
    if not name or '/' in name or '\\' in name or '..' in name:
        raise ValueError(f'无效的模板名: {template_name}')

    templates = {t['name']: t for t in list_script_templates(work_path)}
    info = templates.get(name)
    if info is None:
        return {
            'template_name': name,
            'exists': False,
            'available_templates': sorted(templates.keys()),
            'workspace_fingerprint': 'absent',
            'total_count': 0,
            'evidence_refs': [],
        }

    p = Path(info['path'])
    content = p.read_text(encoding='utf-8')
    ws_file = work_path / 'script_templates' / f'{name}.csh.j2'
    if ws_file.is_file() and not ws_file.is_symlink():
        ws_fp = hashlib.sha256(ws_file.read_bytes()).hexdigest()[:16]
    else:
        ws_fp = 'absent'

    return _enforce_budget({
        'template_name': name,
        'exists': True,
        'source': info['source'],
        'tool': info.get('tool'),
        'label': info.get('label'),
        'workspace_fingerprint': ws_fp,
        'content': content[:10000],
        'truncated': len(content) > 10000,
        'total_count': 1,
        'evidence_refs': [f'script_templates/{p.name}'],
    })


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        'name': 'query_library_status',
        'level': 'L1_READ',
        'description': '查询指定库的最新有效版本、检查结论、工具过期状态、采纳指针与视图配对摘要（零扫描）。',
        'parameters': {
            'type': 'object',
            'required': ['vendor', 'library'],
            'properties': {
                'vendor': {'type': 'string'},
                'library': {'type': 'string'},
                'business_ip': {'type': 'string'},
            },
        },
    },
    {
        'name': 'get_file_index_summary',
        'level': 'L1_READ',
        'description': '分页查询指定库已保存 file_index.json 的视图分布与文件清单（支持 view/q 过滤）。',
        'parameters': {
            'type': 'object',
            'required': ['vendor', 'library'],
            'properties': {
                'vendor': {'type': 'string'},
                'library': {'type': 'string'},
                'business_ip': {'type': 'string'},
                'view': {'type': 'string'},
                'q': {'type': 'string'},
                'page': {'type': 'integer'},
                'page_size': {'type': 'integer'},
            },
        },
    },
    {
        'name': 'get_check_diff_detail',
        'level': 'L1_READ',
        'description': '查询指定有效版本最新已保存检查报告中的 FAIL/INCONCLUSIVE 明细、findings 与跨版本变更。',
        'parameters': {
            'type': 'object',
            'required': ['vendor', 'library'],
            'properties': {
                'vendor': {'type': 'string'},
                'library': {'type': 'string'},
                'revision': {'type': 'string'},
                'check_name': {'type': 'string'},
                'business_ip': {'type': 'string'},
                'check_id': {'type': 'string'},
                'only_issues': {'type': 'boolean'},
                'limit': {'type': 'integer'},
            },
        },
    },
    {
        'name': 'get_pvt_inventory_summary',
        'level': 'L1_READ',
        'description': '按 Process/Voltage/Temp/RC 筛选指定库的 .lib/.db PVT 与 RC Corner 统计表（零扫描）。',
        'parameters': {
            'type': 'object',
            'required': ['vendor', 'library'],
            'properties': {
                'vendor': {'type': 'string'},
                'library': {'type': 'string'},
                'revision': {'type': 'string'},
                'business_ip': {'type': 'string'},
                'process': {'type': 'string'},
                'voltage': {'type': 'string'},
                'temp': {'type': 'string'},
                'rc': {'type': 'string'},
                'page': {'type': 'integer'},
                'page_size': {'type': 'integer'},
            },
        },
    },
    {
        'name': 'get_needs_review_items',
        'level': 'L1_READ',
        'description': '汇总指定库的待人工复核项（LEF↔Liberty 歧义配对队列与多业务 IP 分轨待审项）及当前 CAS 指纹。',
        'parameters': {
            'type': 'object',
            'required': ['vendor', 'library'],
            'properties': {
                'vendor': {'type': 'string'},
                'library': {'type': 'string'},
                'business_ip': {'type': 'string'},
            },
        },
    },
    {
        'name': 'get_formal_alignment_summary',
        'level': 'L1_READ',
        'description': '只读查询指定库的 Formal (NL) 软链健康度（断链/未匹配 RAW）及与最新合成有效版本的对齐差异。',
        'parameters': {
            'type': 'object',
            'required': ['vendor', 'library'],
            'properties': {
                'vendor': {'type': 'string'},
                'library': {'type': 'string'},
                'revision': {'type': 'string'},
                'business_ip': {'type': 'string'},
                'nl_version': {'type': 'string'},
            },
        },
    },
    {
        'name': 'get_formal_stage_overview',
        'level': 'L1_READ',
        'description': '只读查询正式库 (NL) 阶段总览：包含全部正式库列表、各库文件数/View 分布/来源 RAW 版本、最近合入变化、体检状态及外部非本 RAW 软链概况（不含未签核 RAW 草稿）。',
        'parameters': {
            'type': 'object',
            'required': [],
            'properties': {
                'nl_version': {'type': 'string'},
            },
        },
    },
    {
        'name': 'query_formal_assets',
        'level': 'L1_READ',
        'description': '面向下游工作人员跨库检索正式库 (NL) 官方资产：按关键字、Vendor、Library、View、PVT/Corner 或 Macro 名查找可直接使用的正式 NL 绝对路径、来源 RAW 版本及已解析规格（绝不混入未签核 RAW）。',
        'parameters': {
            'type': 'object',
            'required': [],
            'properties': {
                'nl_version': {'type': 'string'},
                'q': {'type': 'string'},
                'vendor': {'type': 'string'},
                'library': {'type': 'string'},
                'view': {'type': 'string'},
                'corner': {'type': 'string'},
                'macro': {'type': 'string'},
                'limit': {'type': 'integer'},
            },
        },
    },
    {
        'name': 'get_formal_snapshot_diff',
        'level': 'L1_READ',
        'description': '只读查询指定库两次正式库 (NL) 快照之间的增量演进差异（默认最新 NL 快照对比同阶段上一快照，也可跨阶段对比）：列出新合入、版本更新、移除与沿用的正式文件。',
        'parameters': {
            'type': 'object',
            'required': ['vendor', 'library'],
            'properties': {
                'vendor': {'type': 'string'},
                'library': {'type': 'string'},
                'nl_version': {'type': 'string'},
                'target_snapshot_id': {'type': 'string'},
                'baseline_snapshot_id': {'type': 'string'},
            },
        },
    },
    {
        'name': 'get_release_comparison_summary',
        'level': 'L1_READ',
        'description': '只读汇总版本签核把关所需的核心指标：来源变化 vs 实质内容变更、解析覆盖盲区、去重聚合后的异常根因桶与跨版本 Macro/Pin/部分解析差异。',
        'parameters': {
            'type': 'object',
            'required': ['vendor', 'library'],
            'properties': {
                'vendor': {'type': 'string'},
                'library': {'type': 'string'},
                'revision': {'type': 'string'},
                'check_name': {'type': 'string'},
                'business_ip': {'type': 'string'},
            },
        },
    },
    {
        'name': 'get_script_template_content',
        'level': 'L1_READ',
        'description': '只读查看内置或 work/script_templates/ 下的 EDA 检查脚本模板（如 pt_check / innovus_check）源码与 CAS 指纹。',
        'parameters': {
            'type': 'object',
            'required': ['template_name'],
            'properties': {
                'template_name': {'type': 'string'},
            },
        },
    },
    {
        'name': 'list_library_documents',
        'level': 'L1_READ',
        'description': '零扫描列出指定库当前有效版本中可读的交付文档（PDF、TXT、MD、README、Release Notes、Errata 等），返回相对路径与来源版本。',
        'parameters': {
            'type': 'object',
            'required': ['vendor', 'library'],
            'properties': {
                'vendor': {'type': 'string'},
                'library': {'type': 'string'},
                'revision': {'type': 'string'},
                'business_ip': {'type': 'string'},
                'query': {'type': 'string'},
                'limit': {'type': 'integer'},
            },
        },
    },
    {
        'name': 'read_library_document',
        'level': 'L1_READ',
        'description': '按已索引的 relative_path 分段只读提取库内 PDF/TXT/README/Release Notes 文档文本（支持字符偏移与 PDF 页码范围）。',
        'parameters': {
            'type': 'object',
            'required': ['vendor', 'library', 'relative_path'],
            'properties': {
                'vendor': {'type': 'string'},
                'library': {'type': 'string'},
                'relative_path': {'type': 'string'},
                'revision': {'type': 'string'},
                'business_ip': {'type': 'string'},
                'offset_chars': {'type': 'integer'},
                'max_chars': {'type': 'integer'},
                'page_start': {'type': 'integer'},
                'page_end': {'type': 'integer'},
            },
        },
    },
    {
        'name': 'search_library_documents',
        'level': 'L1_READ',
        'description': '跨当前有效版本内的 PDF/TXT/README/Release Notes 文档按关键词检索命中片段，返回文档路径、版本与行号摘录。',
        'parameters': {
            'type': 'object',
            'required': ['vendor', 'library', 'query'],
            'properties': {
                'vendor': {'type': 'string'},
                'library': {'type': 'string'},
                'query': {'type': 'string'},
                'revision': {'type': 'string'},
                'business_ip': {'type': 'string'},
                'max_files': {'type': 'integer'},
                'max_hits_per_file': {'type': 'integer'},
            },
        },
    },
]


def tool_list_library_documents(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    revision: str | None = None,
    business_ip: str | None = None,
    query: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    from .docs_reader import list_library_documents
    work_path = Path(work)
    res = list_library_documents(work_path, vendor, library, revision=revision, business_ip=business_ip, query=query, limit=limit)
    folder = Path(res.pop('folder'))
    res['evidence_refs'] = [_rel_work(work_path, folder / 'file_index.json')]
    return _enforce_budget(res)


def tool_read_library_document(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    relative_path: str,
    revision: str | None = None,
    business_ip: str | None = None,
    offset_chars: int = 0,
    max_chars: int = 6000,
    page_start: int | None = None,
    page_end: int | None = None,
) -> dict[str, Any]:
    from .docs_reader import read_library_document
    work_path = Path(work)
    res = read_library_document(
        work_path, vendor, library, relative_path,
        revision=revision, business_ip=business_ip,
        offset_chars=offset_chars, max_chars=max_chars,
        page_start=page_start, page_end=page_end,
    )
    folder = Path(res.pop('folder'))
    res['evidence_refs'] = [
        _rel_work(work_path, folder / 'file_index.json'),
        f"{vendor}/{library}@{res.get('version') or res.get('revision')}:{res['relative_path']}",
    ]
    return _enforce_budget(res)


def tool_search_library_documents(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    query: str,
    revision: str | None = None,
    business_ip: str | None = None,
    max_files: int = 15,
    max_hits_per_file: int = 4,
) -> dict[str, Any]:
    from .docs_reader import search_library_documents
    work_path = Path(work)
    res = search_library_documents(
        work_path, vendor, library, query,
        revision=revision, business_ip=business_ip,
        max_files=max_files, max_hits_per_file=max_hits_per_file,
    )
    folder = Path(res.pop('folder'))
    refs = [_rel_work(work_path, folder / 'file_index.json')]
    for m in (res.get('matches') or ())[:8]:
        refs.append(f"{vendor}/{library}@{m.get('version') or res.get('revision')}:{m['relative_path']}")
    res['evidence_refs'] = refs
    return _enforce_budget(res)


def tool_get_formal_stage_overview(
    work: str | Path,
    *,
    nl_version: str | None = None,
) -> dict[str, Any]:
    from ai_lib_qor.application.formal_catalog import build_formal_stage_overview
    work_path = Path(work)
    ov = build_formal_stage_overview(work_path, nl_version=nl_version)
    libs_compact = [
        {
            'vendor': x['vendor'],
            'library': x['library'],
            'ip_type': x['ip_type'],
            'file_count': x['file_count'],
            'snapshot_count': x['snapshot_count'],
            'view_counts': x['view_counts'],
            'raw_versions': x['raw_versions'][:6],
            'delta_text': x['delta_text'],
            'check_quality': (x.get('latest_check') or {}).get('quality_text') or '未体检',
            'promotion_status': (x.get('promotion') or {}).get('status_text') or '',
        }
        for x in (ov.get('libraries') or ())[:40]
    ]
    return _enforce_budget({
        'asset_plane': 'FORMAL_NL_PRODUCTION',
        'nl_version': ov.get('nl_version'),
        'stages': [s['nl_version'] for s in (ov.get('stages') or ())],
        'totals': ov.get('totals') or {},
        'libraries': libs_compact,
        'external_links_sample': (ov.get('external_links') or [])[:15],
        'unresolved_sample': (ov.get('unresolved_items') or [])[:15],
        'evidence_refs': ['formal_observations.tsv'] if (work_path / 'formal_observations.tsv').is_file() else [],
    })


def tool_query_formal_assets(
    work: str | Path,
    *,
    nl_version: str | None = None,
    q: str = '',
    vendor: str = '',
    library: str = '',
    view: str = '',
    corner: str = '',
    macro: str = '',
    limit: int = 30,
) -> dict[str, Any]:
    from ai_lib_qor.application.formal_catalog import query_formal_assets
    res = query_formal_assets(
        work,
        nl_version=nl_version,
        q=q,
        vendor=vendor,
        library=library,
        view=view,
        corner=corner,
        macro=macro,
        limit=max(1, min(60, int(limit or 30))),
    )
    items_out = [
        {
            'vendor': it['vendor'],
            'library': it['library'],
            'view': it['view'],
            'filename': it['filename'],
            'full_nl_path': it['full_nl_path'],
            'raw_version': it['raw_version'],
            'corner': it['corner'],
            'macros': it['macros'][:10],
            'macro_sizes': it['macro_sizes'][:4],
            'pin_count': it['pin_count'],
            'check_quality': it['check_quality'],
        }
        for it in (res.get('items') or ())
    ]
    return _enforce_budget({
        'asset_plane': 'FORMAL_NL_PRODUCTION',
        'nl_version': res.get('nl_version'),
        'matched_count': res.get('matched_count', 0),
        'truncated': res.get('truncated', False),
        'items': items_out,
        'external_matches': (res.get('external_matches') or [])[:10],
        'facets': res.get('facets') or {},
        'evidence_refs': sorted({f"libraries/{it['vendor']}/{it['library']}/formal/{it['snapshot_id']}" for it in (res.get('items') or ())[:10]}),
    })


def tool_get_formal_snapshot_diff(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    nl_version: str | None = None,
    target_snapshot_id: str | None = None,
    baseline_snapshot_id: str | None = None,
) -> dict[str, Any]:
    from ai_lib_qor.application.formal_catalog import diff_formal_snapshots
    diff = diff_formal_snapshots(
        work,
        vendor,
        library,
        target_snapshot_id=target_snapshot_id,
        baseline_snapshot_id=baseline_snapshot_id or 'auto',
        nl_version=nl_version,
    )
    refs = [f"libraries/{vendor}/{library}/formal/{diff['target_snapshot_id']}"]
    if diff.get('baseline_snapshot_id'):
        refs.append(f"libraries/{vendor}/{library}/formal/{diff['baseline_snapshot_id']}")
    return _enforce_budget({
        'asset_plane': 'FORMAL_NL_PRODUCTION',
        'vendor': vendor,
        'library': library,
        'nl_version': diff['nl_version'],
        'target_snapshot_id': diff['target_snapshot_id'],
        'baseline_snapshot_id': diff['baseline_snapshot_id'],
        'is_cross_stage': diff['is_cross_stage'],
        'counts': diff['counts'],
        'added': diff['added'][:25],
        'updated': diff['updated'][:25],
        'removed': diff['removed'][:25],
        'evidence_refs': refs,
    })


_TOOL_FN_MAP = {
    'query_library_status': query_library_status,
    'get_file_index_summary': get_file_index_summary,
    'get_check_diff_detail': get_check_diff_detail,
    'get_pvt_inventory_summary': get_pvt_inventory_summary,
    'get_needs_review_items': get_needs_review_items,
    'get_formal_alignment_summary': get_formal_alignment_summary,
    'get_formal_stage_overview': tool_get_formal_stage_overview,
    'query_formal_assets': tool_query_formal_assets,
    'get_formal_snapshot_diff': tool_get_formal_snapshot_diff,
    'get_release_comparison_summary': get_release_comparison_summary,
    'get_script_template_content': get_script_template_content,
    'list_library_documents': tool_list_library_documents,
    'read_library_document': tool_read_library_document,
    'search_library_documents': tool_search_library_documents,
}


def run_l1_tool(work: str | Path, name: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    """Execute one allowlisted L1 read-only tool with strict parameter filtering and 16 KB cap."""
    tool_name = str(name or '').strip()
    fn = _TOOL_FN_MAP.get(tool_name)
    if fn is None:
        raise ValueError(f'不允许的只读工具名: {name}')
    params = dict(args or {})
    if tool_name == 'get_script_template_content':
        tname = str(params.get('template_name') or '').strip()
        if not tname:
            raise ValueError('get_script_template_content 缺少必需参数 template_name')
        return fn(work, tname)
    if tool_name in ('get_formal_stage_overview', 'query_formal_assets'):
        import inspect
        sig = inspect.signature(fn)
        allowed = {k: v for k, v in params.items() if k in sig.parameters and k != 'work' and v is not None}
        return fn(work, **allowed)
    vendor = str(params.pop('vendor', '') or '').strip()
    library = str(params.pop('library', '') or '').strip()
    if not vendor or not library:
        raise ValueError('工具调用缺少必需参数 vendor / library')
    # Filter to accepted kwargs of fn
    allowed = {k for k in next(s['parameters']['properties'] for s in TOOL_SCHEMAS if s['name'] == tool_name) if k not in ('vendor', 'library')}
    clean_kwargs = {k: v for k, v in params.items() if k in allowed and v is not None}
    return fn(work, vendor, library, **clean_kwargs)


def build_offline_context_pack(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    revision: str | None = None,
    business_ip: str | None = None,
    playbook: str = 'release-signoff-review',
    question: str = '',
) -> dict[str, Any]:
    """Build a self-contained half-offline Context Pack (JSON + copyable Markdown prompt) with CAS fingerprints."""
    work_path = Path(work)
    pb = load_playbook(playbook, work=work_path)
    status = query_library_status(work_path, vendor, library, business_ip=business_ip)
    checks = get_check_diff_detail(work_path, vendor, library, revision=revision, business_ip=business_ip, only_issues=True, limit=25)
    release_cmp = get_release_comparison_summary(work_path, vendor, library, revision=revision, business_ip=business_ip)
    formal_align = get_formal_alignment_summary(work_path, vendor, library, revision=revision, business_ip=business_ip)
    pvt_sum = get_pvt_inventory_summary(work_path, vendor, library, revision=revision, business_ip=business_ip, page=1, page_size=20)
    review = get_needs_review_items(work_path, vendor, library, business_ip=business_ip)
    lib_cfg = get_library_config_view(work_path, vendor, library)

    vp_fp = view_pairing_fingerprint(work_path, vendor, library)
    evidence_refs = sorted(set(
        list(status.get('evidence_refs') or ())
        + list(checks.get('evidence_refs') or ())
        + list(release_cmp.get('evidence_refs') or ())
        + list(formal_align.get('evidence_refs') or ())
        + list(review.get('evidence_refs') or ())
    ))

    pack_json = {
        'schema_version': 'offline_context_pack.v1',
        'generated_at': utc_text(),
        'playbook': pb['id'],
        'scope': {
            'vendor': vendor,
            'library': library,
            'business_ip': business_ip,
            'revision': checks.get('revision') or status.get('latest_revision'),
        },
        'question': str(question or '').strip(),
        'fingerprints': {
            'view_pairing': vp_fp,
        },
        'library_status': status,
        'release_comparison': release_cmp,
        'formal_alignment': formal_align,
        'pvt_inventory': {
            'has_timing_views': pvt_sum.get('has_timing_views'),
            'summary': pvt_sum.get('summary'),
            'facets': pvt_sum.get('facets'),
            'total_count': pvt_sum.get('total_count'),
        },
        'check_issues': checks,
        'needs_review': review,
        'active_library_config': {
            'ip_type': lib_cfg.get('ip_type'),
            'skip_parse_views': lib_cfg.get('skip_parse_views'),
            'check_plugins': lib_cfg.get('check_plugins'),
        },
        'evidence_refs': evidence_refs,
    }

    prompt_md = (
        f"# ai_lib_qor 离线排障上下文包（{vendor} / {library}）\n\n"
        f"## 1. 领域剧本（{pb['id']}）\n{pb['content'].strip()}\n\n"
        f"## 2. 工程师问题\n{question.strip() or '请基于下方已保存检查与待审数据，分析根因并给出可导入的 decision_proposal.v1 提案 JSON。'}\n\n"
        f"## 3. 结构化现场数据（保留内网真实路径，含 CAS 指纹）\n"
        f"```json\n{json.dumps(pack_json, ensure_ascii=False, indent=2)}\n```\n\n"
        f"## 4. 决策提案输出模板（如需回导 ai_lib_qor 预览落盘，请严格输出以下 JSON）\n"
        f"```json\n"
        + json.dumps({
            'schema_version': 'decision_proposal.v1',
            'proposal_id': f'prop_{vendor}_{library}_001',
            'target_kind': 'view_pairing',
            'vendor': vendor,
            'library': library,
            'business_ip': business_ip,
            'expected_fingerprint': vp_fp,
            'rationale': '请写明基于哪些文件路径/目录上下文做出的配对结论',
            'evidence_refs': evidence_refs[:5],
            'operations': [
                {
                    'op': 'confirm',
                    'liberty': {'match_by': 'exact', 'value': '<相对路径或glob>'},
                    'lef': {'match_by': 'exact', 'value': '<相对路径或glob>'},
                    'reason': '配对理由',
                }
            ],
            'trigger_recheck': True,
        }, ensure_ascii=False, indent=2)
        + "\n```\n"
    )

    return {
        'context_pack': pack_json,
        'prompt_markdown': prompt_md,
        'fingerprints': pack_json['fingerprints'],
        'evidence_refs': evidence_refs,
    }
