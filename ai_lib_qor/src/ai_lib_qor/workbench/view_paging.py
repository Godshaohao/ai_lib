"""Shared pagination, filtering, and cached read-model helpers for heavy workbench tables.

Keeps initial HTML payloads strictly bounded (O(page_size) instead of O(library_files))
while preserving instant client-side filtering for small libraries (<= page_size) and
seamless server-backed JSON pagination for large libraries (thousands of files/changes).
"""
from __future__ import annotations

from collections import Counter

from ai_lib_qor.application.path_query import latest_check_for_scope

MEMBER_PAGE_SIZE = 100
CHECK_FILES_PAGE_SIZE = 60
CHECK_CHANGES_PAGE_SIZE = 100
MAX_PAGE_SIZE = 200


def clamp_page_size(raw, default: int = MEMBER_PAGE_SIZE) -> int:
    try:
        val = int(raw) if raw not in (None, '') else default
    except (TypeError, ValueError):
        return default
    return max(20, min(MAX_PAGE_SIZE, val))


def clamp_page(raw) -> int:
    try:
        val = int(raw) if raw not in (None, '') else 1
    except (TypeError, ValueError):
        return 1
    return max(1, val)


def _member_content_code(row: dict) -> str:
    cs = row.get('content_status')
    if cs == 'CURRENT_CONTENT_DIFF':
        return 'DIFF'
    if cs == 'CURRENT_CONTENT_MATCH':
        return 'MATCH'
    if row.get('parse_status') == 'PARSED':
        return 'PARSED'
    return 'UNCHECKED'


def build_library_members_snapshot(
    work,
    vendor: str,
    library: str,
    index: dict | None,
    *,
    business_ip: str | None = None,
    revision: str = '',
    baseline: str = '',
    ver_to_track: dict | None = None,
    conflict_vers: set | None = None,
    unassigned_vers: set | None = None,
) -> dict:
    """Compute immutable revision member list, diff counts, rev metadata & matched check in one pass."""
    ver_to_track = ver_to_track or {}
    conflict_vers = conflict_vers or set()
    unassigned_vers = unassigned_vers or set()

    members: list[dict] = []
    removed: list[dict] = []
    delivery_rows: list[dict] = []
    member_views: list[str] = []
    rev_meta: dict[str, dict] = {}
    prev_rev = None
    next_rev = None
    baseline_rev = None
    check_baseline_param = '__prev_file__'
    rev_idx = -1
    diff_counts = {'NEW': 0, 'UPDATED': 0, 'INHERITED': 0, 'REMOVED': 0, 'CHANGED': 0}

    if not index:
        return {
            'revision': revision,
            'all_revisions': [],
            'rev_idx': rev_idx,
            'prev_rev': prev_rev,
            'next_rev': next_rev,
            'baseline_rev': baseline_rev,
            'check_baseline_param': check_baseline_param,
            'members': members,
            'removed': removed,
            'diff_counts': diff_counts,
            'rev_meta': rev_meta,
            'member_views': member_views,
            'delivery_rows': delivery_rows,
            'matched_check': None,
        }

    revs = index.get('revisions') or []
    if revision and revision not in revs:
        raise ValueError('有效版本不存在')
    if not revision and revs:
        revision = revs[-1]
    if revision:
        rev_idx = revs.index(revision)
        prev_rev = revs[rev_idx - 1] if rev_idx > 0 else None
        next_rev = revs[rev_idx + 1] if rev_idx < len(revs) - 1 else None
    if baseline == '__none__':
        baseline_rev = None
        check_baseline_param = '__none__'
    elif baseline == '__prev_file__':
        baseline_rev = prev_rev
        check_baseline_param = '__prev_file__'
    elif baseline:
        if baseline not in revs or revs.index(baseline) >= rev_idx:
            raise ValueError('基线版本无效')
        baseline_rev = baseline
        check_baseline_param = baseline
    else:
        baseline_rev = prev_rev
        check_baseline_param = '__prev_file__'

    deliv_order = {d['version']: i for i, d in enumerate(index.get('deliveries') or [])}
    rev_latest_deliv: dict[str, tuple[int, str]] = {}
    deliv_total_counts: dict[str, int] = {}
    deliv_view_counts: dict[str, dict[str, int]] = {}

    for view, group in (index.get('views') or {}).items():
        for path, row in group.items():
            curr_entry = None
            base_entry = None
            for entry in row.get('effective') or ():
                er = entry['revision']
                ev_ver = entry.get('version') or ''
                if ev_ver:
                    ord_idx = deliv_order.get(ev_ver, -1)
                    prev_best = rev_latest_deliv.get(er)
                    if prev_best is None or ord_idx > prev_best[0]:
                        rev_latest_deliv[er] = (ord_idx, ev_ver)
                if er == revision:
                    curr_entry = entry
                if baseline_rev and er == baseline_rev:
                    base_entry = entry
            if curr_entry is not None:
                if baseline_rev:
                    if base_entry is not None:
                        diff_status = 'INHERITED' if base_entry['version'] == curr_entry['version'] else 'UPDATED'
                    else:
                        diff_status = 'NEW'
                else:
                    diff_status = 'CURRENT'
                members.append({'view': view, 'relative_path': path, 'diff_status': diff_status, **curr_entry})
            elif base_entry is not None:
                removed.append({'view': view, 'relative_path': path, **base_entry})

            seen_vers = {entry['version'] for entry in (row.get('raw') or ())}
            for dv in seen_vers:
                deliv_total_counts[dv] = deliv_total_counts.get(dv, 0) + 1
                vmap = deliv_view_counts.setdefault(dv, {})
                vmap[view] = vmap.get(view, 0) + 1

    for idx_r, rev_id in enumerate(revs, 1):
        src_ver = rev_latest_deliv.get(rev_id, (-1, ''))[1]
        rev_meta[rev_id] = {
            'seq': idx_r,
            'source_version': src_ver,
            'short': f'有效版 #{idx_r} ({rev_id})',
            'label': f'有效版 #{idx_r} ({rev_id}) · {src_ver}' if src_ver else f'有效版 #{idx_r} ({rev_id})',
        }

    member_views = sorted({m['view'] for m in members} | {r['view'] for r in removed})
    diff_counts = {
        'NEW': sum(1 for m in members if m['diff_status'] == 'NEW'),
        'UPDATED': sum(1 for m in members if m['diff_status'] == 'UPDATED'),
        'INHERITED': sum(1 for m in members if m['diff_status'] == 'INHERITED'),
        'REMOVED': len(removed),
    }
    diff_counts['CHANGED'] = diff_counts['NEW'] + diff_counts['UPDATED'] + diff_counts['REMOVED']

    for delivery in index.get('deliveries') or ():
        dv = delivery['version']
        delivery_rows.append({
            **delivery,
            'file_count': deliv_total_counts.get(dv, 0),
            'view_counts': deliv_view_counts.get(dv, {}),
            'track_ip': ver_to_track.get(dv),
            'review_status': 'CONFLICT' if dv in conflict_vers else ('UNASSIGNED' if dv in unassigned_vers else None),
        })

    matched_check = None
    if revision:
        if baseline == '__prev_file__':
            matched_check = latest_check_for_scope(work, vendor, library, revision, '__prev_file__', business_ip=business_ip)
        elif baseline == '__none__':
            matched_check = latest_check_for_scope(work, vendor, library, revision, None, business_ip=business_ip)
        elif baseline:
            matched_check = latest_check_for_scope(work, vendor, library, revision, baseline_rev, business_ip=business_ip)
        else:
            matched_check = (
                latest_check_for_scope(work, vendor, library, revision, '__prev_file__', business_ip=business_ip)
                or latest_check_for_scope(work, vendor, library, revision, baseline_rev, business_ip=business_ip)
                or latest_check_for_scope(work, vendor, library, revision, None, business_ip=business_ip)
            )
    if matched_check:
        fmap = matched_check['files']
        for m in members:
            info = fmap.get((m['view'], m['relative_path']))
            if info:
                m.update(info)

    return {
        'revision': revision,
        'all_revisions': list(revs),
        'rev_idx': rev_idx,
        'prev_rev': prev_rev,
        'next_rev': next_rev,
        'baseline_rev': baseline_rev,
        'check_baseline_param': check_baseline_param,
        'members': members,
        'removed': removed,
        'diff_counts': diff_counts,
        'rev_meta': rev_meta,
        'member_views': member_views,
        'delivery_rows': delivery_rows,
        'matched_check': matched_check,
    }


def paginate_library_members(
    members: list[dict],
    removed: list[dict],
    *,
    diff: str = 'all',
    view: str = '',
    content: str = '',
    q: str = '',
    page: int = 1,
    page_size: int = MEMBER_PAGE_SIZE,
) -> dict:
    """Filter and slice library effective members + removed rows while reporting full-set facet counts."""
    diff_f = (diff or 'all').strip()
    view_f = (view or '').strip()
    content_f = (content or '').strip()
    q_f = (q or '').strip().lower()
    ps = clamp_page_size(page_size, MEMBER_PAGE_SIZE)
    pg = clamp_page(page)

    view_counts: Counter = Counter()
    content_counts = {'DIFF': 0, 'MATCH': 0, 'PARSED': 0, 'UNCHECKED': 0}
    matched_refs: list[tuple[bool, dict, str]] = []

    for m in members:
        mv = m['view']
        md = m.get('diff_status') or 'CURRENT'
        mc = _member_content_code(m)
        view_counts[mv] += 1
        content_counts[mc] += 1

        if view_f and mv != view_f:
            continue
        if content_f and mc != content_f:
            continue
        if diff_f == 'changed':
            if md not in ('NEW', 'UPDATED'):
                continue
        elif diff_f not in ('', 'all') and md != diff_f:
            continue
        if q_f:
            if q_f not in m.get('relative_path', '').lower() and q_f not in m.get('version', '').lower() and q_f not in mv.lower():
                continue
        matched_refs.append((False, m, mc))

    for r in removed:
        rv = r['view']
        view_counts[rv] += 1
        if view_f and rv != view_f:
            continue
        if content_f and content_f != 'REMOVED':
            continue
        if diff_f not in ('', 'all', 'changed', 'REMOVED'):
            continue
        if q_f:
            if q_f not in r.get('relative_path', '').lower() and q_f not in r.get('version', '').lower() and q_f not in rv.lower():
                continue
        matched_refs.append((True, r, 'REMOVED'))

    total = len(members) + len(removed)
    matched = len(matched_refs)
    pages = max(1, (matched + ps - 1) // ps)
    pg = min(pg, pages)
    start = (pg - 1) * ps
    page_rows = [
        ({**row, 'is_removed': True, 'diff_status': 'REMOVED', 'content_code': 'REMOVED'}
         if is_rem else {**row, 'is_removed': False, 'content_code': mc})
        for is_rem, row, mc in matched_refs[start:start + ps]
    ]
    return {
        'rows': page_rows,
        'total': total,
        'members_count': len(members),
        'removed_count': len(removed),
        'matched': matched,
        'page': pg,
        'pages': pages,
        'page_size': ps,
        'server_paged': total > ps,
        'view_counts': dict(view_counts),
        'content_counts': content_counts,
        'has_content_variety': sum(1 for v in content_counts.values() if v > 0) > 1,
        'filters': {'diff': diff_f or 'all', 'view': view_f, 'content': content_f, 'q': q or ''},
    }


def paginate_check_files(
    file_rows: list[dict],
    *,
    src: str = 'all',
    view: str = '',
    q: str = '',
    page: int = 1,
    page_size: int = CHECK_FILES_PAGE_SIZE,
) -> dict:
    """Filter and slice CheckView file comparison rows while keeping exact full-set counts."""
    src_f = (src or 'all').strip()
    view_f = (view or '').strip()
    q_f = (q or '').strip().lower()
    ps = clamp_page_size(page_size, CHECK_FILES_PAGE_SIZE)
    pg = clamp_page(page)

    counts = {'changed': 0, 'diff': 0, 'failed': 0, 'unchecked': 0, 'views': {}}
    matched_rows: list[dict] = []

    for r in file_rows:
        rv = r['view']
        rs = r['source_status']
        rp = r['parse_status']
        rc = r['content_status']
        counts['views'][rv] = counts['views'].get(rv, 0) + 1
        if rs in ('NEW', 'UPDATED', 'REMOVED'):
            counts['changed'] += 1
        if rc in ('CURRENT_CONTENT_DIFF', 'PARTIAL_DIFF'):
            counts['diff'] += 1
        if rp == 'FAILED':
            counts['failed'] += 1
        if rp == 'NOT_CHECKED':
            counts['unchecked'] += 1

        if view_f and rv != view_f:
            continue
        if src_f == 'changed' and rs not in ('NEW', 'UPDATED', 'REMOVED'):
            continue
        if src_f == 'diff' and rc not in ('CURRENT_CONTENT_DIFF', 'PARTIAL_DIFF'):
            continue
        if src_f == 'failed' and rp != 'FAILED':
            continue
        if src_f == 'unchecked' and rp != 'NOT_CHECKED':
            continue
        if q_f:
            hay = f"{r.get('path', '')} {r.get('target_version', '')} {r.get('baseline_version', '')}".lower()
            if q_f not in hay:
                continue
        matched_rows.append(r)

    total = len(file_rows)
    matched = len(matched_rows)
    pages = max(1, (matched + ps - 1) // ps)
    pg = min(pg, pages)
    start = (pg - 1) * ps
    return {
        'rows': matched_rows[start:start + ps],
        'total': total,
        'matched': matched,
        'page': pg,
        'pages': pages,
        'page_size': ps,
        'server_paged': total > ps,
        'counts': counts,
        'filters': {'src': src_f or 'all', 'view': view_f, 'q': q or ''},
    }


def paginate_check_changes(
    changes: list[dict],
    partial_comparisons: list[dict],
    *,
    attr: str = '',
    view: str = '',
    q: str = '',
    page: int = 1,
    page_size: int = CHECK_CHANGES_PAGE_SIZE,
) -> dict:
    """Filter and slice CheckView object-level changes + partial comparisons with exact facet counts."""
    attr_f = (attr or '').strip()
    view_f = (view or '').strip()
    q_f = (q or '').strip().lower()
    ps = clamp_page_size(page_size, CHECK_CHANGES_PAGE_SIZE)
    pg = clamp_page(page)

    facets = {'views': {}, 'attrs': {}}
    matched_refs: list[tuple[str, dict]] = []

    for ch in changes:
        cv = ch.get('view') or ''
        ca = ch.get('attribute') or ''
        facets['views'][cv] = facets['views'].get(cv, 0) + 1
        facets['attrs'][ca] = facets['attrs'].get(ca, 0) + 1
        if view_f and cv != view_f:
            continue
        if attr_f and ca != attr_f:
            continue
        if q_f:
            hay = (
                f"{cv} {ch.get('path', '')} {ch.get('object_type', '')} {ch.get('object_name', '')} "
                f"{ca} {ch.get('old_value', '')} {ch.get('new_value', '')}"
            ).lower()
            if q_f not in hay:
                continue
        matched_refs.append(('change', ch))

    for pc in partial_comparisons:
        pv = pc.get('view') or ''
        facets['views'][pv] = facets['views'].get(pv, 0) + 1
        facets['attrs']['PARTIAL'] = facets['attrs'].get('PARTIAL', 0) + 1
        if view_f and pv != view_f:
            continue
        if attr_f and attr_f != 'PARTIAL':
            continue
        if q_f:
            hay = f"{pv} {pc.get('path', '')} partial {pc.get('differences', '')}".lower()
            if q_f not in hay:
                continue
        matched_refs.append(('partial', pc))

    total = len(changes) + len(partial_comparisons)
    matched = len(matched_refs)
    pages = max(1, (matched + ps - 1) // ps)
    pg = min(pg, pages)
    start = (pg - 1) * ps
    return {
        'rows': [{'row_kind': kind, **row} for kind, row in matched_refs[start:start + ps]],
        'total': total,
        'matched': matched,
        'page': pg,
        'pages': pages,
        'page_size': ps,
        'server_paged': total > ps,
        'facets': facets,
        'filters': {'attr': attr_f, 'view': view_f, 'q': q or ''},
    }
