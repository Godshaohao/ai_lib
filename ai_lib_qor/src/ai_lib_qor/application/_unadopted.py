"""Read-only unadopted-new-files helper (Layer 4 Tier-3 module, breaks path_query <-> {catalog_projection, path_refresh})."""
from __future__ import annotations

import json

from ai_lib_qor.sources.layout import library_folder
from ._archive_readers import _deliveries, _flat, _history, _latest_effective_pointer, _norm_business_ip
from .file_identity import is_technical_entry, matches_exclude_patterns
from .ip_partition import is_member_allowed, resolve_track_membership
from .minimal_file_index import _configured_times, _ordered
from .path_config import effective_exclude_patterns, effective_scope_policy, ignored_unadopted_files


def revision_unadopted_source_files(
    index: dict | None,
    revision: str | None,
    *,
    ignored: set[tuple[str, str]] | None = None,
    exclude_patterns: list[str] | tuple[str, ...] | None = None,
    scope_mode: str | None = None,
    sample_limit: int | None = None,
) -> dict | None:
    """Pure read-only diff of source-delivery files missing from target `revision` (zero extra disk I/O).

    Covers BOTH:
    - Source A: files present in any source delivery actively referenced by `revision`'s effective members
      (catching Formal-seed omissions like `top.lef` even after subsequent patch deliveries);
    - Source B (only when `revision == latest_revision`): brand-new files in `latest_delivery` not yet merged.

    Separates:
    - active technical files (triggering completeness warning),
    - active non-technical files,
    - explicitly ignored files (`ignored_unadopted_files`), and
    - declaratively scope-excluded files (`effective_exclude_patterns` or non-tech under `technical_only`).
    """
    if not isinstance(index, dict) or not revision:
        return None
    views = index.get('views') or {}
    if not isinstance(views, dict):
        return None
    revs = [str(r) for r in (index.get('revisions') or ()) if r]
    deliveries = [d for d in (index.get('deliveries') or ()) if isinstance(d, dict) and d.get('version')]
    latest_rev = revs[-1] if revs else ''
    latest_deliv = str(deliveries[-1]['version']) if deliveries else ''
    is_latest_rev = bool(latest_rev and revision == latest_rev)
    rev_idx = revs.index(revision) if revision in revs else len(revs) - 1
    up_to_revs = set(revs[: rev_idx + 1]) if rev_idx >= 0 else {revision}
    ignored_set = set(ignored or ())
    excl_pats = list(exclude_patterns or ())
    eff_scope = str(scope_mode or '').strip().lower()

    curr_keys: set[tuple[str, str]] = set()
    curr_canon_keys: set[tuple[str, str]] = set()
    source_versions_used: set[str] = set()
    for view, group in views.items():
        if not isinstance(group, dict):
            continue
        for rel, row in group.items():
            if not isinstance(row, dict):
                continue
            cur = next((e for e in (row.get('effective') or ()) if e.get('revision') == revision), None)
            if cur is not None:
                curr_keys.add((view, rel))
                canon = str(row.get('canonical_path') or rel)
                curr_canon_keys.add((view, canon))
                ver = str(cur.get('version') or '')
                if ver:
                    source_versions_used.add(ver)

    # Identify ONLY the exact delivery versions pointed to by the latest Formal NL snapshot
    formal_ref_vers: set[str] = set()
    if eff_scope in ('auto', 'formal_manifest') and index.get('nl_snapshots'):
        latest_snap_id = index['nl_snapshots'][-1].get('snapshot_id')
        for group in views.values():
            if not isinstance(group, dict):
                continue
            for row in group.values():
                if not isinstance(row, dict):
                    continue
                nl_targets = {
                    str(n.get('raw_path') or n.get('resolved_path') or '')
                    for n in (row.get('nl') or ())
                    if n.get('snapshot_id') == latest_snap_id
                }
                if nl_targets:
                    for r in (row.get('raw') or ()):
                        if r.get('version') and str(r.get('path') or '') in nl_targets:
                            formal_ref_vers.add(str(r['version']))

    active_items: list[dict] = []
    ignored_items: list[dict] = []
    scope_excluded_items: list[dict] = []
    active_tech_cnt = 0
    active_non_tech_cnt = 0

    for view, group in sorted(views.items()):
        if not isinstance(group, dict):
            continue
        for rel, row in sorted(group.items()):
            if not isinstance(row, dict) or (view, rel) in curr_keys:
                continue
            eff_list = row.get('effective') or ()
            if any(str(e.get('revision') or '') in up_to_revs for e in eff_list):
                continue
            canon = str(row.get('canonical_path') or rel)
            if (view, canon) in curr_canon_keys:
                continue
            raw_list = [r for r in (row.get('raw') or ()) if isinstance(r, dict) and r.get('version')]
            if not raw_list:
                continue
            used_hits = [r for r in raw_list if str(r.get('version')) in source_versions_used]
            latest_hit = (
                next((r for r in raw_list if str(r.get('version')) == latest_deliv), None)
                if (is_latest_rev and latest_deliv)
                else None
            )
            if not used_hits and latest_hit is None:
                continue
            if used_hits:
                chosen = used_hits[-1]
                reason_code = 'SOURCE_DELIVERY_OMITTED'
                reason_zh = '源交付未纳入有效集（如 Formal 未部署或人工排除）'
            else:
                chosen = latest_hit
                reason_code = 'LATEST_DELIVERY_PENDING'
                reason_zh = '最新交付新增文件（尚未合并进有效版）'
            is_tech = is_technical_entry(view, rel)
            is_ign = (view, rel) in ignored_set
            is_excl_pat = matches_exclude_patterns(rel, canon, excl_pats)
            # Under explicit `formal_manifest`, historical files already present during Formal reference versions
            # (never selected by Formal) are expected scope exclusions; truly brand-new files in newer deliveries stay active.
            raw_vers = {str(r.get('version')) for r in raw_list}
            is_formal_scope_excl = bool(
                eff_scope == 'formal_manifest'
                and formal_ref_vers
                and (raw_vers & formal_ref_vers)
            )
            is_non_tech_scope_excl = bool(
                eff_scope == 'technical_only'
                and not is_tech
            )
            is_scope_excl = is_excl_pat or is_formal_scope_excl or is_non_tech_scope_excl
            if is_ign:
                st_zh = '已人工确认不纳入'
            elif is_excl_pat:
                st_zh = '按规则排除(exclude)'
            elif is_formal_scope_excl:
                st_zh = 'Formal作用域外'
            elif is_non_tech_scope_excl:
                st_zh = '非技术视图(作用域外)'
            else:
                st_zh = '待业务确认'
            entry = {
                'view': view,
                'path': rel,
                'is_technical': is_tech,
                'category_zh': '技术视图' if is_tech else '文档及其他',
                'delivery_version': str(chosen.get('version') or ''),
                'raw_abs_path': str(chosen.get('path') or ''),
                'reason_code': reason_code,
                'reason_zh': reason_zh,
                'ignored': is_ign or is_scope_excl,
                'excluded_by_scope': is_scope_excl and not is_ign,
                'status_zh': st_zh,
            }
            if is_ign:
                ignored_items.append(entry)
            elif is_scope_excl:
                scope_excluded_items.append(entry)
            else:
                active_items.append(entry)
                if is_tech:
                    active_tech_cnt += 1
                else:
                    active_non_tech_cnt += 1

    active_items.sort(key=lambda x: (0 if x['is_technical'] else 1, x['view'], x['path']))
    ignored_items.sort(key=lambda x: (0 if x['is_technical'] else 1, x['view'], x['path']))
    scope_excluded_items.sort(key=lambda x: (0 if x['is_technical'] else 1, x['view'], x['path']))
    all_items = active_items + ignored_items + scope_excluded_items
    return {
        'revision': revision,
        'is_latest_revision': is_latest_rev,
        'source_versions_used': sorted(source_versions_used),
        'latest_delivery': latest_deliv,
        'active_count': len(active_items),
        'active_tech_count': active_tech_cnt,
        'active_non_tech_count': active_non_tech_cnt,
        'ignored_count': len(ignored_items),
        'excluded_by_scope_count': len(scope_excluded_items),
        'total_count': len(all_items),
        'items': all_items if sample_limit is None else all_items[:sample_limit],
    }


def unadopted_new_files(work, vendor, library, *, sample_limit=20, business_ip=None):
    """Read-only diff of files present in latest archived delivery (or track's latest delivery) but not yet in latest effective revision."""
    ip = _norm_business_ip(business_ip)
    folder = library_folder(work, vendor, library)
    if not folder.is_dir():
        return None
    try:
        latest_eff_ptr = folder / _latest_effective_pointer(ip)
        eff_dir = folder / 'effective'
        if not latest_eff_ptr.is_symlink() and not eff_dir.is_dir() and not any(folder.glob(f'effective_{library}_*.json')):
            return None
        eff_data = None
        if latest_eff_ptr.is_symlink():
            tgt = latest_eff_ptr.resolve(strict=True)
            if tgt.is_relative_to(folder.resolve()) and tgt.is_file():
                eff_data = json.loads(tgt.read_text(encoding='utf-8'))
        if eff_data is None:
            hist = _history(folder, library, business_ip=ip)
            eff_data = hist[-1][2] if hist else None
        if not eff_data:
            return None

        deliv_data = None
        membership = None
        if ip is not None:
            membership = resolve_track_membership(work, vendor, library, ip)
            track_vers = membership['versions'] if membership else []
            if not track_vers:
                return None
            deliveries = _deliveries(folder, vendor, library)
            latest_track_ver = track_vers[-1]
            deliv_data = deliveries.get(latest_track_ver)
        else:
            latest_deliv_ptr = folder / 'latest_delivery.json'
            if latest_deliv_ptr.is_symlink():
                tgt = latest_deliv_ptr.resolve(strict=True)
                if tgt.is_relative_to(folder.resolve()) and tgt.is_file():
                    deliv_data = json.loads(tgt.read_text(encoding='utf-8'))
            if deliv_data is None:
                deliveries = _deliveries(folder, vendor, library)
                if not deliveries:
                    return None
                ordered = _ordered(list(deliveries.values()), _configured_times(work, vendor, library))
                deliv_data = ordered[-1] if ordered else None
        if not deliv_data:
            return None

        eff_members = set(_flat(eff_data.get('views') or {}).keys())
        ignored = ignored_unadopted_files(work, vendor, library)
        excl_pats = effective_exclude_patterns(work, vendor, library)
        scope_pol = effective_scope_policy(work, vendor, library)
        deliv_ver = deliv_data.get('version')
        active = []
        ignored_count = 0
        excluded_by_scope_count = 0
        for view, paths in sorted((deliv_data.get('views') or {}).items()):
            for rel in sorted(paths):
                if membership is not None and not is_member_allowed(membership, deliv_ver, view, rel):
                    continue
                if (view, rel) in eff_members:
                    continue
                if (view, rel) in ignored:
                    ignored_count += 1
                    continue
                if matches_exclude_patterns(rel, None, excl_pats):
                    excluded_by_scope_count += 1
                    continue
                if scope_pol == 'technical_only' and not is_technical_entry(view, rel):
                    excluded_by_scope_count += 1
                    continue
                active.append({'view': view, 'path': rel})
        res = {
            'latest_delivery': deliv_data.get('version'),
            'latest_revision': eff_data.get('revision'),
            'count': len(active),
            'ignored_count': ignored_count,
            'excluded_by_scope_count': excluded_by_scope_count,
            'sample': active[:sample_limit],
        }
        if ip is not None:
            res['business_ip'] = ip
        return res
    except (OSError, ValueError, TypeError, KeyError):
        return None
