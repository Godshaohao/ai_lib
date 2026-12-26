"""Read-only L-layer (L1/L2/L3) hygiene diagnostics & sequence dry-run preview.

Design invariants:
- Strictly read-only: NEVER scans RAW/Formal filesystems, NEVER mutates L1/L2/L3 JSON or SQLite,
  NEVER runs parsers, and NEVER auto-advances `acceptance.json`.
- Consumes ONLY saved L1 `delivery_*.json`, L2 `effective_*.json` / audit logs, L3 `file_index.json`,
  and (when already saved) cached `log/check_*.json` + `facts/fact_ca_*.json.gz`.
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

from ai_lib_qor.sources.layout import SAFE, library_folder
from ai_lib_qor.versions.store import read_json_readonly
from ._archive_readers import _deliveries, _flat, _history, _norm_business_ip
from .facts_pool import hydrate_fact, resolve_check_file
from .file_identity import (
    _NON_TECH_VIEWS,
    analyze_delivery_identities,
    can_basename_relocate,
    is_version_or_latest_segment,
)
from .minimal_effective import derive_processed_versions, fast_library_track_revisions
from .minimal_file_index import index_manifest_matches
from .path_config import (
    effective_path_normalization,
    excluded_versions,
    library_ip_config,
    registration_times,
)
from .sequence_organizer import (
    _safe_ordered_deliveries,
    _track_runtime_status,
    compute_single_track_registration_times,
    get_organizer_state,
)


def _iter_target_libraries(work: Path | str, vendor: str | None = None, library: str | None = None):
    if bool(vendor) != bool(library):
        raise ValueError('供应商和库必须同时指定或同时省略')
    root = Path(work)
    if vendor and library:
        folder = library_folder(root, vendor, library)
        return [(vendor, library, folder)] if folder.is_dir() else []
    libs_root = root / 'libraries'
    if not libs_root.is_dir():
        return []
    out = []
    for folder in sorted(libs_root.glob('*/*')):
        if not folder.is_dir() or folder.is_symlink() or folder.parent.is_symlink():
            continue
        v, lib = folder.parent.name, folder.name
        if SAFE.fullmatch(v) and SAFE.fullmatch(lib):
            out.append((v, lib, folder))
    return out


def _detect_latest_symlink_shadows(deliveries: dict[str, dict]) -> list[dict[str, Any]]:
    """Detect deliveries containing BOTH `Latest/` and versioned-dir copies of identical `(view, basename)`."""
    shadows: list[dict[str, Any]] = []
    for ver, deliv in sorted(deliveries.items()):
        views = deliv.get('views') or {}
        by_vbn: dict[tuple[str, str], list[str]] = defaultdict(list)
        for view, paths in sorted(views.items()):
            if str(view).upper() in _NON_TECH_VIEWS:
                continue
            for rel in paths or ():
                bn = Path(rel).name.casefold()
                if bn:
                    by_vbn[(str(view), bn)].append(str(rel))
        dup_examples: list[dict[str, Any]] = []
        shadow_count = 0
        for (view, bn), rels in sorted(by_vbn.items()):
            if len(rels) < 2:
                continue
            has_latest = [r for r in rels if any(seg.casefold() == 'latest' for seg in r.split('/')[:-1])]
            has_ver = [
                r for r in rels
                if any(seg.casefold() != 'latest' and is_version_or_latest_segment(seg) for seg in r.split('/')[:-1])
            ]
            if has_latest and has_ver:
                shadow_count += 1
                if len(dup_examples) < 5:
                    dup_examples.append({
                        'view': view,
                        'basename': Path(rels[0]).name,
                        'latest_paths': sorted(has_latest)[:3],
                        'versioned_paths': sorted(has_ver)[:3],
                    })
        if shadow_count > 0:
            shadows.append({
                'version': ver,
                'shadow_group_count': shadow_count,
                'examples': dup_examples,
            })
    return shadows


def _latest_check_file_for_track(folder: Path, library: str, revision: str, business_ip: str | None) -> Path | None:
    """Return the latest saved `check_*.json` path matching `(library, revision, business_ip)`, or None."""
    ip = _norm_business_ip(business_ip)
    log_dir = folder / 'log'
    if not log_dir.is_dir() or log_dir.is_symlink():
        return None
    patterns = (
        (f'check__{ip}__{revision}_*.json', f'check__{ip}__{revision}.json')
        if ip
        else (f'check_{library}_{revision}_*.json', f'check_{library}_{revision}.json')
    )
    matches: list[Path] = []
    for pat in patterns:
        matches.extend(p for p in sorted(log_dir.glob(pat)) if p.is_file() and not p.is_symlink())
    if not matches and ip is None:
        # Legacy flat root fallback
        for pat in patterns:
            matches.extend(p for p in sorted(folder.glob(pat)) if p.is_file() and not p.is_symlink())
    return sorted(matches)[-1] if matches else None


def _detect_duplicate_lef_macros(
    folder: Path,
    library: str,
    latest_revision: str,
    business_ip: str | None,
    members: dict[tuple[str, str], str],
    ranks: dict[str, int],
) -> list[dict[str, Any]]:
    """Detect duplicate LEF MACRO names coming from >= 2 distinct delivery versions (uses saved check facts only)."""
    check_path = _latest_check_file_for_track(folder, library, latest_revision, business_ip)
    if check_path is None:
        return []
    try:
        cp = resolve_check_file(folder, check_path.name)
        report = read_json_readonly(cp, 'check_result_path')
    except (OSError, ValueError, TypeError):
        return []

    evidence = report.get('facts_evidence') if isinstance(report.get('facts_evidence'), dict) else {}
    ev_by_name: dict[str, dict] = {}
    for ref_id, obj in evidence.items():
        if isinstance(obj, dict):
            ev_by_name[ref_id] = obj
            ev_by_name[Path(ref_id).name] = obj

    pool_cache: dict[str, dict] = {}
    macro_sources: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for frow in report.get('files') or ():
        if not isinstance(frow, dict) or frow.get('status') != 'PARSED':
            continue
        if str(frow.get('view') or '').upper() != 'LEF':
            continue
        rel_path = str(frow.get('path') or '').strip()
        ref = frow.get('facts')
        if not rel_path or not ref or ('LEF', rel_path) not in members:
            continue
        raw_obj = ev_by_name.get(ref) or ev_by_name.get(Path(ref).name)
        fact = None
        if raw_obj is not None:
            try:
                fact = hydrate_fact(folder, raw_obj, pool_cache)
            except (OSError, ValueError, TypeError, KeyError):
                fact = None
        else:
            name = Path(ref).name
            for base in (folder / 'log', folder):
                fp = base / name
                if fp.is_file() and not fp.is_symlink() and fp.resolve().is_relative_to(folder.resolve()):
                    try:
                        fact = read_json_readonly(fp)
                    except (OSError, ValueError, TypeError):
                        fact = None
                    break
        if not isinstance(fact, dict):
            continue
        ver = members[('LEF', rel_path)]
        macros = (fact.get('objects') or {}).get('macros') or ()
        seen_in_file: set[str] = set()
        for m in macros:
            if not isinstance(m, dict):
                continue
            macro_name = str(m.get('name') or '').strip()
            if not macro_name or macro_name in seen_in_file:
                continue
            seen_in_file.add(macro_name)
            macro_sources[macro_name].append({
                'path': rel_path,
                'version': ver,
                'rank': ranks.get(ver, -1),
            })

    dups: list[dict[str, Any]] = []
    for macro_name, srcs in sorted(macro_sources.items()):
        distinct_vers = sorted({s['version'] for s in srcs}, key=lambda v: (ranks.get(v, -1), v))
        if len(srcs) >= 2 and len(distinct_vers) >= 2:
            ordered = sorted(srcs, key=lambda s: (s['rank'], s['version'], s['path']))
            newest_rank = ordered[-1]['rank']
            dups.append({
                'macro': macro_name,
                'distinct_versions': distinct_vers,
                'sources': ordered,
                'recommended_keep': [s for s in ordered if s['rank'] == newest_rank],
                'recommended_remove': [s for s in ordered if s['rank'] < newest_rank],
            })
    return dups


def _audit_single_track(
    root: Path,
    folder: Path,
    vendor: str,
    library: str,
    *,
    business_ip: str | None,
    deliveries: dict[str, dict],
    excluded: set[str],
    ranks: dict[str, int],
    norm_policy: dict,
    allowed_versions: set[str] | None,
    seq_info: dict[str, Any],
    index_fresh: bool,
    index_exists: bool,
    latest_shadows: list[dict[str, Any]],
) -> dict[str, Any]:
    ip = _norm_business_ip(business_ip)
    revs_by_ip, acc_by_ip = fast_library_track_revisions(folder, library)
    revs = revs_by_ip.get(ip, [])
    accepted_rev = acc_by_ip.get(ip)
    is_accepted = bool(accepted_rev)
    latest_rev = revs[-1] if revs else None

    hist = _history(folder, library, business_ip=ip)
    processed = derive_processed_versions(folder, library, history=hist, business_ip=ip)

    # Active L1 deliveries belonging to this track
    active_deliveries = [
        v for v in deliveries
        if v not in excluded and (allowed_versions is None or v in allowed_versions)
    ]
    unprocessed = sorted(
        [v for v in active_deliveries if v not in processed],
        key=lambda v: (ranks.get(v, 10**9), v),
    )

    members = _flat(hist[-1][2]['views']) if hist else {}
    id_cache: dict[str, dict] = {}
    for ov in {v for v in members.values() if v in deliveries}:
        id_cache[ov] = analyze_delivery_identities(deliveries[ov].get('views') or {}, policy=norm_policy)

    # 1. Duplicate (view, basename) across >= 2 distinct delivery versions
    by_vbn: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for (view, rel_path), ver in sorted(members.items()):
        if str(view).upper() in _NON_TECH_VIEWS:
            continue
        bn = Path(rel_path).name.casefold()
        if not bn:
            continue
        canon = (id_cache.get(ver) or {}).get('by_rel', {}).get((view, rel_path), rel_path)
        by_vbn[(view, bn)].append({
            'view': view,
            'path': rel_path,
            'canonical_path': canon,
            'version': ver,
            'rank': ranks.get(ver, -1),
        })

    dup_basenames: list[dict[str, Any]] = []
    suggested_removes: list[dict[str, str]] = []
    seen_remove_keys: set[tuple[str, str]] = set()

    for (view, _bn_low), items in sorted(by_vbn.items()):
        distinct_vers = sorted({it['version'] for it in items}, key=lambda v: (ranks.get(v, -1), v))
        if len(items) < 2 or len(distinct_vers) < 2:
            continue
        ordered = sorted(items, key=lambda it: (it['rank'], it['version'], it['path']))
        newest = ordered[-1]
        newest_rank = newest['rank']
        # Check if older entries conflict in technical qualifiers (e.g. 12m vs 15m, ccs vs nldm)
        compatible_older = [
            it for it in ordered
            if it['rank'] < newest_rank and can_basename_relocate(it['path'], newest['path'])
        ]
        distinct_variant_older = [
            it for it in ordered
            if it['rank'] < newest_rank and not can_basename_relocate(it['path'], newest['path'])
        ]
        likely_distinct = bool(distinct_variant_older and not compatible_older)
        dup_basenames.append({
            'view': view,
            'basename': Path(newest['path']).name,
            'severity': 'INFO' if likely_distinct else 'WARNING',
            'likely_distinct_variant': likely_distinct,
            'distinct_versions': distinct_vers,
            'members': ordered,
            'recommended_keep': [it for it in ordered if it['rank'] == newest_rank],
            'recommended_remove': compatible_older,
        })
        for rem in compatible_older:
            rk = (rem['view'], rem['path'])
            if rk not in seen_remove_keys:
                seen_remove_keys.add(rk)
                suggested_removes.append({'view': rem['view'], 'path': rem['path']})

    # 2. Duplicate LEF MACRO names across >= 2 distinct delivery versions (from saved check facts only)
    dup_lef_macros = (
        _detect_duplicate_lef_macros(folder, library, latest_rev, ip, members, ranks)
        if latest_rev else []
    )
    for m_item in dup_lef_macros:
        for rem in m_item.get('recommended_remove') or ():
            rk = ('LEF', rem['path'])
            if rk not in seen_remove_keys:
                seen_remove_keys.add(rk)
                suggested_removes.append({'view': 'LEF', 'path': rem['path']})

    # 3. Order / partition issues relevant to this track
    order_error = seq_info.get('order_error')
    needs_review = seq_info.get('needs_review') or []
    track_shadows = [
        s for s in latest_shadows
        if allowed_versions is None or s['version'] in allowed_versions
    ]

    # 4. Aggregate issue list and actionable strategy
    issues: list[dict[str, Any]] = []
    if order_error:
        issues.append({
            'code': 'ORDER_ERROR',
            'severity': 'ERROR',
            'detail': f'交付排序冲突阻塞刷新：{order_error}',
        })
    if needs_review:
        issues.append({
            'code': 'IP_PARTITION_NEEDS_REVIEW',
            'severity': 'WARNING',
            'count': len(needs_review),
            'detail': f'存在 {len(needs_review)} 个待复核交付（多 IP 冲突或未归类）',
        })
    actionable_dups = [d for d in dup_basenames if not d['likely_distinct_variant']]
    if actionable_dups:
        issues.append({
            'code': 'DUPLICATE_BASENAME_MULTI_DELIVERY',
            'severity': 'WARNING',
            'count': len(actionable_dups),
            'removable_member_count': len(suggested_removes),
            'detail': (
                f'当前有效版本 {latest_rev} 存在 {len(actionable_dups)} 组跨交付同名旧路径并存'
                f'（建议清理 {len(suggested_removes)} 份旧成员）'
            ),
        })
    if dup_lef_macros:
        issues.append({
            'code': 'DUPLICATE_LEF_MACRO_MULTI_DELIVERY',
            'severity': 'ERROR',
            'count': len(dup_lef_macros),
            'detail': f'当前有效版本 {latest_rev} 存在 {len(dup_lef_macros)} 个同名 LEF MACRO 来自不同历史交付',
        })
    if track_shadows:
        issues.append({
            'code': 'LATEST_SYMLINK_SHADOW',
            'severity': 'WARNING',
            'count': len(track_shadows),
            'detail': f'{len(track_shadows)} 个交付同时包含 Latest/ 软链副本与版本号目录副本',
        })
    if unprocessed:
        issues.append({
            'code': 'L2_WATERMARK_LAG',
            'severity': 'INFO',
            'count': len(unprocessed),
            'versions': unprocessed,
            'detail': f'尚有 {len(unprocessed)} 个已归档交付未进入本轨道有效版本：{", ".join(unprocessed[:5])}',
        })
    if not index_exists or not index_fresh:
        issues.append({
            'code': 'L3_INDEX_LAG',
            'severity': 'INFO',
            'detail': 'L3 文件索引缺失或滞后，需执行 refresh-index 同步',
        })

    # Determine recommended curation strategy
    if not issues:
        strategy = 'HEALTHY'
        strategy_reason = 'L1/L2/L3 状态健康，无跨交付重复或排序异常。'
    elif order_error or needs_review:
        strategy = 'ORGANIZE_SEQUENCE'
        strategy_reason = (
            '先通过 organize-sequence 解决排序冲突或 IP 归属；'
            + ('本轨道已人工签核，禁止 Policy-A 重建。' if is_accepted else '本轨道未签核，可按需附加 --rebuild-tracks 无损重建。')
        )
    elif actionable_dups or dup_lef_macros:
        if is_accepted:
            strategy = 'PUBLISH_MANUAL'
            strategy_reason = (
                f'本轨道已人工签核 ({accepted_rev})，受保护禁止重建历史；'
                f'请用 path-effective-preview + path-effective-apply 发布新修订版移除 {len(suggested_removes)} 份旧路径，并同步推进水位线。'
            )
        else:
            strategy = 'POLICY_A_REBUILD_OR_PUBLISH_MANUAL'
            strategy_reason = (
                f'本轨道未签核：若整条历史混堆建议用 organize-sequence --rebuild-tracks 无损归档重建；'
                f'若仅需定点清理当前有效集，可用 path-effective-apply 移除 {len(suggested_removes)} 份旧路径。'
            )
    else:
        strategy = 'REFRESH_L2_L3'
        strategy_reason = '执行 refresh-effective / refresh-index 同步滞后的 L2/L3 派生状态。'

    suggested_remove_ops = (
        {'set': [], 'remove': sorted(suggested_removes, key=lambda r: (r['view'], r['path']))}
        if suggested_removes else None
    )

    return {
        'vendor': vendor,
        'library': library,
        'business_ip': ip,
        'track_key': f'{vendor}/{library}::{ip}' if ip else f'{vendor}/{library}',
        'latest_revision': latest_rev,
        'revision_count': len(revs),
        'accepted_revision': accepted_rev,
        'is_accepted': is_accepted,
        'rebuild_allowed': not is_accepted,
        'member_count': len(members),
        'unprocessed_deliveries': unprocessed,
        'index_exists': index_exists,
        'index_fresh': index_fresh,
        'issues': issues,
        'issue_count': len(issues),
        'duplicate_basenames': dup_basenames,
        'duplicate_lef_macros': dup_lef_macros,
        'latest_symlink_shadows': track_shadows,
        'recommended_strategy': strategy,
        'recommended_strategy_reason': strategy_reason,
        'suggested_remove_operations': suggested_remove_ops,
    }


def audit_effective_hygiene(
    work: Path | str,
    vendor: str | None = None,
    library: str | None = None,
    *,
    business_ip: str | None = None,
) -> dict[str, Any]:
    """Read-only L1/L2/L3 hygiene audit across one track, one library, or the entire workspace."""
    root = Path(work).expanduser().resolve()
    target_ip = _norm_business_ip(business_ip)
    if target_ip is not None and not (vendor and library):
        raise ValueError('指定 --ip 时必须同时指定 --vendor 和 --library')

    tracks_out: list[dict[str, Any]] = []
    for v, lib, folder in _iter_target_libraries(root, vendor, library):
        deliveries = _deliveries(folder, v, lib)
        excluded = excluded_versions(root, v, lib)
        reg_times = registration_times(root, v, lib)
        norm_policy = effective_path_normalization(root, v, lib)
        ordered_recs, _ = _safe_ordered_deliveries(
            {k: d for k, d in deliveries.items() if k not in excluded},
            reg_times,
        )
        ranks = {rec['version']: idx for idx, rec in enumerate(ordered_recs)}
        seq_info = get_organizer_state(root, v, lib)
        idx_path = folder / 'file_index.json'
        index_exists = idx_path.is_file() and not idx_path.is_symlink()
        index_fresh = bool(index_exists and index_manifest_matches(root, v, lib))
        latest_shadows = _detect_latest_symlink_shadows(deliveries)

        if seq_info['mode'] == 'multi_track':
            ip_list = list(seq_info.get('ip_list') or [])
            tracks_map = seq_info.get('tracks') or {}
            chosen_ips = [target_ip] if target_ip is not None else ip_list
            for ip in chosen_ips:
                allowed = {item['version'] for item in (tracks_map.get(ip) or [])}
                tracks_out.append(_audit_single_track(
                    root, folder, v, lib,
                    business_ip=ip,
                    deliveries=deliveries,
                    excluded=excluded,
                    ranks=ranks,
                    norm_policy=norm_policy,
                    allowed_versions=allowed,
                    seq_info=seq_info,
                    index_fresh=index_fresh,
                    index_exists=index_exists,
                    latest_shadows=latest_shadows,
                ))
        else:
            if target_ip is not None:
                raise ValueError(f'库 {v}/{lib} 为单轨模式，不存在业务 IP 轨道 {target_ip}')
            tracks_out.append(_audit_single_track(
                root, folder, v, lib,
                business_ip=None,
                deliveries=deliveries,
                excluded=excluded,
                ranks=ranks,
                norm_policy=norm_policy,
                allowed_versions=None,
                seq_info=seq_info,
                index_fresh=index_fresh,
                index_exists=index_exists,
                latest_shadows=latest_shadows,
            ))

    issue_tracks = [t for t in tracks_out if t['issue_count'] > 0]
    totals = {
        'tracks_audited': len(tracks_out),
        'healthy_tracks': len(tracks_out) - len(issue_tracks),
        'tracks_with_issues': len(issue_tracks),
        'accepted_tracks': sum(1 for t in tracks_out if t['is_accepted']),
        'duplicate_basename_groups': sum(
            sum(1 for d in t['duplicate_basenames'] if not d['likely_distinct_variant'])
            for t in tracks_out
        ),
        'duplicate_lef_macros': sum(len(t['duplicate_lef_macros']) for t in tracks_out),
        'latest_symlink_shadow_deliveries': sum(len(t['latest_symlink_shadows']) for t in tracks_out),
        'unprocessed_deliveries': sum(len(t['unprocessed_deliveries']) for t in tracks_out),
    }
    return {
        'state': 'ISSUES_FOUND' if issue_tracks else 'HEALTHY',
        'work': str(root),
        'totals': totals,
        'tracks': tracks_out,
    }


def preview_sequence_plan(
    work: Path | str,
    vendor: str,
    library: str,
    *,
    order: list[str] | None = None,
    tracks: dict[str, list[str]] | None = None,
    ip_list: list[str] | None = None,
    excluded: list[str] | None = None,
    rebuild_tracks: list[str] | None = None,
    allow_whole_package_multi_ip: bool = False,
) -> dict[str, Any]:
    """Read-only dry-run validation & impact preview for `apply_sequence_plan` (zero disk writes)."""
    root = Path(work).expanduser().resolve()
    folder = library_folder(root, vendor, library)
    if not folder.is_dir():
        raise ValueError(f'库目录不存在: {vendor}/{library}')

    deliveries = _deliveries(folder, vendor, library)
    all_versions = set(deliveries.keys())
    ip_cfg = library_ip_config(root, vendor, library)
    old_excluded = sorted(excluded_versions(root, vendor, library))
    new_excluded = sorted({str(v).strip() for v in (excluded if excluded is not None else old_excluded) if str(v).strip()})
    for v in new_excluded:
        if v not in all_versions:
            raise ValueError(f'待排除版本不存在: {v}')
    excluded_set = set(new_excluded)

    eff_ip_list = list(ip_list) if ip_list is not None else list(ip_cfg['ip_list'])
    is_multi = bool(eff_ip_list)
    rebuild_req = sorted(set(rebuild_tracks or []))
    accepted_blockers: list[str] = []

    if is_multi:
        if not isinstance(tracks, dict):
            raise ValueError('多业务 IP 模式 dry-run 需要提供 tracks 映射')
        for ip, vers in tracks.items():
            for v in vers:
                if v not in all_versions:
                    raise ValueError(f'轨道 {ip} 包含不存在的版本: {v}')
                if v in excluded_set:
                    raise ValueError(f'版本 {v} 不能同时位于轨道 {ip} 和排除列表中')
        if order:
            clean_o = [v for v in order if v not in excluded_set]
            compute_single_track_registration_times(deliveries, clean_o, registration_times(root, vendor, library))
        for ip in rebuild_req:
            st = _track_runtime_status(root, folder, vendor, library, business_ip=ip)
            if st['is_accepted']:
                accepted_blockers.append(f'{ip} ({st["accepted_revision"]})')
        plan_summary = {
            'mode': 'multi_track',
            'ip_list': eff_ip_list,
            'tracks': {k: list(v) for k, v in tracks.items()},
            'allow_whole_package_multi_ip': bool(allow_whole_package_multi_ip),
        }
    else:
        if order is None:
            raise ValueError('单轨模式 dry-run 需要提供 order 版本顺序列表')
        clean_order = [str(v).strip() for v in order if str(v).strip()]
        expected_active = all_versions - excluded_set
        if set(clean_order) != expected_active or len(clean_order) != len(expected_active):
            raise ValueError('版本顺序列表必须精确包含全部未排除交付版本')
        # Validate directory-date monotonicity & timestamp computability without writing
        compute_single_track_registration_times(deliveries, clean_order, registration_times(root, vendor, library))
        st = _track_runtime_status(root, folder, vendor, library, business_ip=None)
        want_rebuild = '__single__' in rebuild_req or library in rebuild_req
        if want_rebuild and st['is_accepted']:
            accepted_blockers.append(f'__single__ ({st["accepted_revision"]})')
        plan_summary = {
            'mode': 'single_track',
            'order': clean_order,
            'previous_revisions': st['revision_count'],
            'accepted_revision': st['accepted_revision'],
        }

    return {
        'dry_run': True,
        'state': 'BLOCKED_BY_ACCEPTANCE' if accepted_blockers else 'READY_TO_APPLY',
        'vendor': vendor,
        'library': library,
        'excluded_before': old_excluded,
        'excluded_after': new_excluded,
        'rebuild_tracks': rebuild_req,
        'accepted_blockers': accepted_blockers,
        'plan': plan_summary,
        'cascading_steps': [
            '1. 更新 path_sources.json（排序时间戳 / excluded_versions / ip_list）与 ip_partition.json（如多轨）',
            *(
                [f'2. Policy-A 无损归档旧有效版本与检查记录至 archive/，准备重建：{", ".join(rebuild_req)}']
                if rebuild_req else ['2. 保留已有有效版本历史（未请求重建）']
            ),
            '3. 执行 refresh_l2（按新顺序合成有效版本）→ refresh_l3（刷新 file_index.json）→ 增量更新 SQLite Catalog',
            '4. （可选，需用户确认）对最新有效版本执行 check 增量质检（自动复用 facts 缓存）',
        ],
    }
