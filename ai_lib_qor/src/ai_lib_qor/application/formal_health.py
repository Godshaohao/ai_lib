"""Read-only Formal NL link health (C) and Effective-vs-Formal alignment (A) evaluators.

Design invariants:
- Strictly read-only over saved work/formal_observations.tsv, formal/formal_*.json, and file_index.json.
- Never scans RAW or Formal NL roots on disk.
- Alignment status is strictly separated from QoR quality PASS/FAIL verdicts (Boundary #1).
- Unresolved / NL_ONLY paths are never claimed as verified ownership of a library by filename hint alone (Boundary #3).
"""
from __future__ import annotations

from collections import Counter, defaultdict
import csv
import json
import os
from pathlib import Path

from ai_lib_qor.sources.layout import archive_files, ensure_csv_field_limit, library_folder
from ai_lib_qor.sources.timestamps import instant
from ai_lib_qor.versions.store import read_json_readonly
from .formal_comparison import formal_link_relation, latest_formal_snapshot


UNRESOLVED_REASON_LABELS = {
    'UNRESOLVED': '软链失效 / 目标不存在',
    'READLINK_ERROR': '软链不可读取',
    'RAW_TARGET_CHANGED': '指向的 RAW 软链已变更',
    'UNMATCHED': '无法归属到任何已盘点 RAW 交付',
    'RAW_VERSION_INCOMPLETE': 'RAW 交付盘点失败',
    'RAW_EXTERNAL_TARGET': 'RAW 链接目标超出已配置来源',
    'RAW_UNVERSIONED': 'RAW 库根散文件',
    'RAW_VERSION_UNREGISTERED': 'RAW 版本尚未登记',
    'RAW_MEMBER_NOT_ARCHIVED': '文件未纳入已登记交付',
    'AMBIGUOUS': '目标匹配多个 RAW 来源（归属歧义）',
    'DIRECTORY_SYMLINK': '目录软链无法安全展开',
    'DIRECTORY_CYCLE': '目录软链形成回环',
    'DIRECTORY_ERROR': 'NL 目录或成员不可读取',
    'WALK_ERROR': '目录遍历读取异常',
}

NL_ONLY_LABELS = {
    'NL_ONLY:EXCLUDED': '按配置排除',
    'NL_ONLY:FILE': 'NL 独立普通文件（不在 RAW 中）',
    'NL_ONLY:LINK': 'NL 独立文件软链（指向 RAW 外）',
    'NL_ONLY:DIRECTORY_LINK': 'NL 独立目录软链（指向 RAW 外）',
}

ISSUE_ACTIONS = {
    'RAW_VERSION_INCOMPLETE': '核对 RAW 失败路径。确认属于辅助目录后，可为该库配置 raw_ignore_patterns，再同步该库。',
    'RAW_EXTERNAL_TARGET': '核实外部目标和权限。属于现有 RAW 库的软链目标时，配置 raw_link_roots，再同步该库。',
    'RAW_UNVERSIONED': '核对供应商交付版本。将文件登记到实际交付版本后，再同步该库。',
    'RAW_VERSION_UNREGISTERED': '核对 RAW 版本目录并登记交付，再同步 Formal。',
    'RAW_MEMBER_NOT_ARCHIVED': '核对归档清单与现场路径。若是新增文件，登记新的供应商交付版本。',
    'RAW_TARGET_CHANGED': '检查 RAW 软链是否改指向，保留原交付证据并核对新来源。',
    'AMBIGUOUS': '核对列出的候选来源，确定实际引用的 RAW 库和交付版本。',
    'UNMATCHED': '核对正式链接与 RAW 配置后重扫，以获取归属证据。',
}


def _issue_evidence(row):
    if len(row) < 10:
        return {}
    try:
        evidence = json.loads(row[9])
    except ValueError:
        return {}
    if not isinstance(evidence, dict):
        return {}
    sources = evidence.get('sources')
    return {
        'detail': str(evidence.get('detail') or ''),
        'sources': [
            {key: str(source.get(key) or '') for key in ('vendor', 'library', 'version')}
            for source in sources if isinstance(source, dict) and source.get('vendor') and source.get('library')
        ] if isinstance(sources, list) else [],
    }


def _issue_libraries(issue):
    return {(source['vendor'], source['library']) for source in issue.get('sources', ())}


def _scoped_issue_rows(runs, substantive):
    """Apply newer single-library evidence only within its proven scope."""
    baseline = next((i for i in range(len(runs) - 1, -1, -1) if not runs[i]['scope']), -1)
    wider_scope = []
    by_library = defaultdict(list)
    for item in substantive['unresolved'] if baseline >= 0 else ():
        libraries = _issue_libraries(item)
        if len(libraries) == 1:
            by_library[next(iter(libraries))].append(item)
        else:
            wider_scope.append(item)
    for run in runs[baseline + 1:]:
        if not run['scope'] or '/' not in run['scope'] or run['nl_root'] != substantive['nl_root']:
            continue
        library = tuple(run['scope'].split('/', 1))
        incoming = run['unresolved']
        local = [item for item in incoming if _issue_libraries(item) == {library}]
        if len(local) == len(incoming):
            by_library[library] = local
        else:
            by_library[library].extend(local)
            wider_scope.extend(item for item in incoming if len(_issue_libraries(item)) != 1)
    rows = [item for _, entries in sorted(by_library.items()) for item in entries]
    return list({item['path']: item for item in (*rows, *wider_scope)}.values())


def _issue_group_id(item):
    sources = ';'.join(f"{s['vendor']}/{s['library']}/{s['version']}" for s in item.get('sources', ()))
    return f"{item['nl_version']}|{item['reason']}|{sources}"


def _group_issues(items):
    groups = {}
    for item in items:
        group_id = _issue_group_id(item)
        if group_id not in groups:
            sources = item.get('sources', [])
            scope = sources[0] if len(sources) == 1 else {}
            groups[group_id] = {
                'id': group_id, 'nl_version': item['nl_version'], 'reason': item['reason'],
                'reason_label': item['reason_label'], 'sources': sources,
                'vendor': scope.get('vendor'), 'library': scope.get('library'), 'version': scope.get('version'),
                'count': 0, 'action': ISSUE_ACTIONS.get(item['reason'], '检查正式路径、软链目标和目录读取权限，再重新同步。'),
            }
        groups[group_id]['count'] += 1
    return sorted(groups.values(), key=lambda group: (bool(group['sources']), -group['count'], group['id']))


def read_formal_issue_page(work, nl_version, group_id, page=1, page_size=25):
    stage = _parse_formal_observations(Path(work)).get(nl_version, {})
    items = [item for item in stage.get('unresolved', ()) if _issue_group_id(item) == group_id]
    page_count = max(1, (len(items) + page_size - 1) // page_size)
    page = min(page_count, max(1, page))
    start = (page - 1) * page_size
    details = {item.get('detail') or '' for item in items}
    return {
        'items': items[start:start + page_size], 'total': len(items), 'page': page, 'page_count': page_count,
        'shared_detail': details.pop() if len(details) == 1 else '',
    }


def library_formal_issues(stage, vendor, library, snapshot=None):
    """Include issues affecting this source or an address in its retained snapshot."""
    items = (stage or {}).get('unresolved', ())
    snapshot_paths = set()
    if items and snapshot and snapshot['root'] == stage['nl_root']:
        for versions in snapshot['views'].values():
            for links in versions.values():
                for link in links:
                    path = Path(link['path'])
                    snapshot_paths.add(path.as_posix())
                    snapshot_paths.update(parent.as_posix() for parent in path.parents)
    return [
        item for item in items
        if item['path'] in snapshot_paths or not _issue_libraries(item) or (vendor, library) in _issue_libraries(item)
    ]


def _parse_formal_observations(work: Path) -> dict[str, dict]:
    """Parse work/formal_observations.tsv without scanning any source directories.

    Returns `{nl_version: stage_observation_summary}` where each entry captures the latest
    observation timestamp and the latest substantive workspace-wide run details.
    """
    log = Path(work) / 'formal_observations.tsv'
    if log.is_symlink():
        raise ValueError('正式来源观察日志不能为软链接')
    if not log.is_file():
        return {}

    ensure_csv_field_limit()
    runs_by_ver: dict[str, list[dict]] = {}
    run_lookup: dict[tuple[str, str], dict] = {}

    with log.open('r', encoding='utf-8', newline='') as fh:
        reader = csv.reader(fh, delimiter='\t')
        for row in reader:
            if len(row) < 9:
                continue
            stamp, nl_root, nl_ver, status, rel_path, target, resolved, tag, run_id = row[:9]
            if not nl_ver or not run_id:
                continue
            rkey = (nl_ver, run_id)
            rec = run_lookup.get(rkey)
            if rec is None:
                rec = {
                    'nl_version': nl_ver,
                    'nl_root': nl_root,
                    'run_id': run_id,
                    'observed_at': stamp,
                    'status': status,
                    'scope': None,
                    'deduplicated': False,
                    'matched_count': 0,
                    'matched_by_lib': Counter(),
                    'unresolved': [],
                    'nl_only': [],
                }
                run_lookup[rkey] = rec
                runs_by_ver.setdefault(nl_ver, []).append(rec)

            if rel_path == '':
                rec['observed_at'] = stamp or rec['observed_at']
                rec['status'] = status or rec['status']
                if status == 'UNCHANGED':
                    rec['deduplicated'] = True
                elif tag.startswith('SCOPE:'):
                    rec['scope'] = tag[len('SCOPE:'):]
                continue

            if tag.startswith('MATCHED:'):
                rec['matched_count'] += 1
                parts = tag[len('MATCHED:'):].split('/', 3)
                if len(parts) >= 2:
                    rec['matched_by_lib'][(parts[0], parts[1])] += 1
            elif tag.startswith('NL_ONLY:'):
                rec['nl_only'].append({
                    'nl_version': nl_ver,
                    'kind': tag,
                    'kind_label': NL_ONLY_LABELS.get(tag, tag),
                    'path': rel_path,
                    'target': target,
                    'resolved': resolved,
                })
            else:
                reason = tag or 'UNRESOLVED'
                rec['unresolved'].append({
                    'nl_version': nl_ver,
                    'reason': reason,
                    'reason_label': UNRESOLVED_REASON_LABELS.get(reason, reason),
                    'path': rel_path,
                    'target': target,
                    'resolved': resolved,
                    **_issue_evidence(row),
                })

    stages: dict[str, dict] = {}
    for nl_ver, run_list in sorted(runs_by_ver.items()):
        latest_any = run_list[-1]
        # Prefer the latest full-workspace substantive (non-UNCHANGED, non-SCOPE) run.
        full_runs = [r for r in run_list if not r['deduplicated'] and not r['scope']]
        substantive = full_runs[-1] if full_runs else next(
            (r for r in reversed(run_list) if not r['deduplicated']),
            latest_any,
        )
        scoped_latest: dict[tuple[str, str], dict] = {}
        for r in run_list:
            if r['scope'] and '/' in r['scope']:
                v, lib = r['scope'].split('/', 1)
                scoped_latest[(v, lib)] = r

        unresolved = _scoped_issue_rows(run_list, substantive)
        obs_status = 'PARTIAL' if unresolved or (substantive['status'] == 'PARTIAL' and not substantive['unresolved']) else 'COMPLETE'
        reason_counts = dict(sorted(Counter(x['reason'] for x in unresolved).items()))
        nl_only_counts = dict(sorted(Counter(x['kind'] for x in substantive['nl_only']).items()))

        if obs_status == 'PARTIAL':
            health_code, health_text, health_cls = 'ISSUES', '存在来源待办', 'tag-failed'
        elif substantive['nl_only']:
            health_code, health_text, health_cls = 'WARNING', '链接完整（含 NL 独立条目）', 'tag-partial'
        else:
            health_code, health_text, health_cls = 'HEALTHY', '链接健康完整', 'tag-new'

        stages[nl_ver] = {
            'nl_version': nl_ver,
            'nl_root': latest_any['nl_root'] or substantive['nl_root'],
            'observation_status': obs_status,
            'observed_at': latest_any['observed_at'],
            'substantive_observed_at': substantive['observed_at'],
            'deduplicated': bool(latest_any['deduplicated']),
            'matched_count': substantive['matched_count'],
            'matched_by_lib': dict(substantive['matched_by_lib']),
            'unresolved_count': len(unresolved),
            'nl_only_count': len(substantive['nl_only']),
            'reason_counts': reason_counts,
            'nl_only_counts': nl_only_counts,
            'unresolved': unresolved,
            'nl_only': substantive['nl_only'],
            'scoped_latest': scoped_latest,
            'health_code': health_code,
            'health_text': health_text,
            'health_cls': health_cls,
        }
    return stages


def summarize_workspace_formal_health(
    work,
    *,
    nl_version: str | None = None,
    max_items: int = 500,
) -> dict:
    """Summarize Formal NL link health across the workspace solely from saved formal_observations.tsv."""
    stages_map = _parse_formal_observations(Path(work))
    all_versions = sorted(stages_map.keys())
    selected_versions = [nl_version] if (nl_version and nl_version in stages_map) else all_versions

    stages_out = []
    unresolved_all = []
    nl_only_all = []
    reason_totals: Counter = Counter()
    nl_only_totals: Counter = Counter()
    matched_total = 0
    partial_stages = 0

    for ver in selected_versions:
        st = stages_map[ver]
        matched_total += st['matched_count']
        if st['observation_status'] == 'PARTIAL':
            partial_stages += 1
        reason_totals.update(st['reason_counts'])
        nl_only_totals.update(st['nl_only_counts'])
        unresolved_all.extend(st['unresolved'])
        nl_only_all.extend(st['nl_only'])
        stages_out.append({
            'nl_version': st['nl_version'],
            'nl_root': st['nl_root'],
            'observation_status': st['observation_status'],
            'observed_at': st['observed_at'],
            'substantive_observed_at': st['substantive_observed_at'],
            'deduplicated': st['deduplicated'],
            'matched_count': st['matched_count'],
            'unresolved_count': st['unresolved_count'],
            'nl_only_count': st['nl_only_count'],
            'reason_counts': st['reason_counts'],
            'nl_only_counts': st['nl_only_counts'],
            'health_code': st['health_code'],
            'health_text': st['health_text'],
            'health_cls': st['health_cls'],
        })

    if not stages_out:
        h_code, h_text, h_cls = 'NO_FORMAL', '尚无 Formal 观察记录', 'tag-inherited'
    elif unresolved_all or partial_stages > 0:
        h_code, h_text, h_cls = 'ISSUES', f'有 {len(unresolved_all)} 条来源待办记录', 'tag-failed'
    elif nl_only_all:
        h_code, h_text, h_cls = 'WARNING', f'链接完整 · 含 {len(nl_only_all)} 项 NL 独立条目', 'tag-partial'
    else:
        h_code, h_text, h_cls = 'HEALTHY', '全部 Formal 链接健康完整', 'tag-new'

    cap = max(1, int(max_items))
    return {
        'has_observations': bool(stages_out),
        'nl_versions': all_versions,
        'selected_nl_version': nl_version if nl_version in stages_map else None,
        'health_code': h_code,
        'health_text': h_text,
        'health_cls': h_cls,
        'totals': {
            'stages': len(stages_out),
            'partial_stages': partial_stages,
            'matched': matched_total,
            'unresolved': len(unresolved_all),
            'nl_only': len(nl_only_all),
            'excluded': nl_only_totals['NL_ONLY:EXCLUDED'],
            'reason_counts': dict(sorted(reason_totals.items())),
            'nl_only_counts': dict(sorted(nl_only_totals.items())),
        },
        'stages': stages_out,
        'issue_groups': _group_issues(unresolved_all),
        'unresolved_items': unresolved_all[:cap],
        'unresolved_truncated': len(unresolved_all) > cap,
        'nl_only_items': nl_only_all[:cap],
        'nl_only_truncated': len(nl_only_all) > cap,
    }


def _resolve_raw_version(row: dict, link: dict) -> str:
    target_path = link.get('raw_path') or link.get('resolved_path') or ''
    for raw_entry in row.get('raw') or ():
        if raw_entry.get('path') == target_path:
            return str(raw_entry.get('version') or '')
    return ''


def evaluate_formal_alignment(
    index: dict | None,
    revision: str | None,
    *,
    nl_version: str | None = None,
    observation_status: str | None = None,
    max_items: int = 200,
) -> dict:
    """Evaluate alignment between an Effective revision and a Formal NL snapshot (A).

    Boundary #1: Alignment is strictly separate from QoR PASS/FAIL quality verdicts.
    """
    if not isinstance(index, dict):
        return {
            'status': 'NO_FORMAL',
            'status_text': '尚无索引数据',
            'status_cls': 'tag-inherited',
            'nl_version': nl_version,
            'snapshot_id': None,
            'snapshot_observed_at': None,
            'revision': revision,
            'observation_status': observation_status,
            'counts': {'effective_members': 0, 'formal_links': 0, 'aligned': 0, 'drifted': 0, 'missing_in_nl': 0, 'extra_in_nl': 0, 'unverified': 0},
            'drifted_items': [],
            'missing_in_nl_items': [],
            'extra_in_nl_items': [],
            'unverified_items': [],
            'truncated': False,
            'note': '对齐状态仅反映 Formal NL 软链与目标有效版本是否一致，不改变文件质量检查的 PASS/FAIL 结论。',
        }

    snap = latest_formal_snapshot(index, nl_version or None)
    if snap is None:
        return {
            'status': 'NO_FORMAL',
            'status_text': '尚无 Formal 快照',
            'status_cls': 'tag-inherited',
            'nl_version': nl_version,
            'snapshot_id': None,
            'snapshot_observed_at': None,
            'revision': revision,
            'observation_status': observation_status,
            'counts': {'effective_members': 0, 'formal_links': 0, 'aligned': 0, 'drifted': 0, 'missing_in_nl': 0, 'extra_in_nl': 0, 'unverified': 0},
            'drifted_items': [],
            'missing_in_nl_items': [],
            'extra_in_nl_items': [],
            'unverified_items': [],
            'truncated': False,
            'note': '当前库尚未归档 Formal NL 快照；对齐状态独立于文件质量结论。',
        }

    snap_id = snap.get('snapshot_id')
    aligned_count = 0
    eff_count = 0
    formal_count = 0
    drifted_items = []
    missing_in_nl_items = []
    extra_in_nl_items = []
    unverified_items = []

    for view, group in sorted((index.get('views') or {}).items()):
        for rel_path, row in sorted(group.items()):
            eff = (
                next((e for e in (row.get('effective') or ()) if e.get('revision') == revision), None)
                if revision
                else None
            )
            nl_links = [
                lk for lk in (row.get('nl') or ())
                if (snap_id and lk.get('snapshot_id') == snap_id)
                or (not snap_id and lk.get('version') == snap.get('nl_version') and lk.get('observed_at') == snap.get('observed_at'))
            ]
            if eff is not None:
                eff_count += 1
            if nl_links:
                formal_count += len(nl_links)

            if eff is not None and nl_links:
                matched_here = False
                for lk in nl_links:
                    rel_lbl = formal_link_relation(lk, eff)
                    if rel_lbl == '来源相同':
                        matched_here = True
                    elif rel_lbl == '来源不同':
                        drifted_items.append({
                            'view': view,
                            'path': rel_path,
                            'effective_version': eff.get('version') or '',
                            'formal_version': _resolve_raw_version(row, lk),
                            'link_path': lk.get('link_path') or '',
                            'relation': '来源不同',
                        })
                    else:
                        unverified_items.append({
                            'view': view,
                            'path': rel_path,
                            'effective_version': eff.get('version') or '',
                            'formal_version': _resolve_raw_version(row, lk),
                            'link_path': lk.get('link_path') or '',
                            'relation': rel_lbl,
                        })
                if matched_here and not any(
                    d['view'] == view and d['path'] == rel_path for d in drifted_items
                ) and not any(
                    u['view'] == view and u['path'] == rel_path for u in unverified_items
                ):
                    aligned_count += 1
            elif eff is not None and not nl_links:
                missing_in_nl_items.append({
                    'view': view,
                    'path': rel_path,
                    'effective_version': eff.get('version') or '',
                    'formal_version': '',
                    'link_path': '',
                    'relation': 'NL 缺失软链',
                })
            elif eff is None and nl_links and revision:
                for lk in nl_links:
                    extra_in_nl_items.append({
                        'view': view,
                        'path': rel_path,
                        'effective_version': '',
                        'formal_version': _resolve_raw_version(row, lk),
                        'link_path': lk.get('link_path') or '',
                        'relation': 'NL 额外软链',
                    })

    drifted_n = len(drifted_items)
    missing_n = len(missing_in_nl_items)
    extra_n = len(extra_in_nl_items)
    unver_n = len(unverified_items)

    if not revision:
        status = 'NO_EFFECTIVE'
        status_text = '尚无有效版本可对照'
        status_cls = 'tag-inherited'
    elif drifted_n == 0 and missing_n == 0 and extra_n == 0 and unver_n == 0:
        status = 'ALIGNED'
        if observation_status == 'PARTIAL':
            status_text = '快照与有效版一致（最近 NL 盘点不完整）'
            status_cls = 'tag-partial'
        else:
            status_text = '与 Formal NL 已对齐'
            status_cls = 'tag-new'
    else:
        status = 'DRIFT'
        bits = []
        if drifted_n:
            bits.append(f'版本漂移 {drifted_n}')
        if missing_n:
            bits.append(f'NL 缺链 {missing_n}')
        if extra_n:
            bits.append(f'NL 多出 {extra_n}')
        if unver_n:
            bits.append(f'待确认 {unver_n}')
        status_text = '存在同步差异（' + ' · '.join(bits) + '）'
        status_cls = 'tag-partial'

    note = '对齐状态仅反映 Formal NL 软链与目标有效版本是否一致，不改变文件质量检查的 PASS/FAIL 结论。'
    if observation_status == 'PARTIAL':
        note += ' 注意：最近一次 Formal 盘点存在未解析项（PARTIAL），已保存快照可能滞后于磁盘现场。'

    cap = max(1, int(max_items))
    truncated = any(len(lst) > cap for lst in (drifted_items, missing_in_nl_items, extra_in_nl_items, unverified_items))
    return {
        'status': status,
        'status_text': status_text,
        'status_cls': status_cls,
        'nl_version': snap.get('nl_version'),
        'snapshot_id': snap_id,
        'snapshot_observed_at': snap.get('observed_at'),
        'formal_root': snap.get('root'),
        'revision': revision,
        'observation_status': observation_status,
        'counts': {
            'effective_members': eff_count,
            'formal_links': formal_count,
            'aligned': aligned_count,
            'drifted': drifted_n,
            'missing_in_nl': missing_n,
            'extra_in_nl': extra_n,
            'unverified': unver_n,
        },
        'drifted_items': drifted_items[:cap],
        'missing_in_nl_items': missing_in_nl_items[:cap],
        'extra_in_nl_items': extra_in_nl_items[:cap],
        'unverified_items': unverified_items[:cap],
        'truncated': truncated,
        'note': note,
    }


def list_library_formal_snapshots(work, vendor: str, library: str) -> list[dict]:
    """List all archived formal/formal_*.json snapshots for one library (newest first)."""
    folder = library_folder(work, vendor, library)
    if not folder.is_dir():
        return []

    latest_targets: dict[str, str] = {}
    for ptr in folder.glob('latest_formal_*.json'):
        if ptr.is_symlink():
            try:
                rel = os.readlink(ptr)
                stage = ptr.name[len('latest_formal_'):-len('.json')]
                latest_targets[stage] = Path(rel).name
            except OSError:
                continue

    snaps = []
    for p in archive_files(folder, 'formal', 'formal_*.json'):
        if p.is_symlink() or not p.is_file():
            continue
        try:
            doc = read_json_readonly(p, 'formal_path')
        except (OSError, ValueError, TypeError):
            continue
        if (doc.get('vendor'), doc.get('library')) != (vendor, library):
            continue
        views_map = doc.get('views') or {}
        view_counts = {}
        total_links = 0
        raw_versions = set()
        for view, ver_map in sorted(views_map.items()):
            cnt = 0
            for src_ver, links in (ver_map or {}).items():
                raw_versions.add(src_ver)
                cnt += len(links or ())
            if cnt:
                view_counts[view] = cnt
                total_links += cnt
        stage = doc['version']
        snaps.append({
            'snapshot_id': p.name,
            'nl_version': stage,
            'observed_at': doc['observed_at'],
            'root': doc['root'],
            'link_count': total_links,
            'view_counts': view_counts,
            'raw_versions': sorted(raw_versions),
            'is_latest': latest_targets.get(stage) == p.name,
            '_sort_ts': instant(doc['observed_at']),
        })
    snaps.sort(key=lambda x: (x['_sort_ts'], x['snapshot_id']), reverse=True)
    for s in snaps:
        s.pop('_sort_ts', None)
    return snaps


def _path_hints_library(item: dict, vendor: str, library: str) -> bool:
    """Conservative heuristic to surface likely-related unresolved/NL_ONLY entries for human inspection only."""
    needle_vl = f'/{vendor}/{library}/'.lower()
    needle_l = f'/{library}/'.lower()
    for field in ('path', 'target', 'resolved'):
        val = '/' + str(item.get(field) or '').replace('\\', '/').strip('/') + '/'
        lv = val.lower()
        if needle_vl in lv or needle_l in lv:
            return True
    return False


def evaluate_library_formal_health(
    work,
    vendor: str,
    library: str,
    *,
    index: dict | None = None,
    revision: str | None = None,
    nl_version: str | None = None,
    max_items: int = 100,
) -> dict:
    """Combined read-only Formal NL health (C) + alignment (A) + snapshot catalog for one library."""
    work_path = Path(work)
    snapshots = list_library_formal_snapshots(work_path, vendor, library)
    stages_map = _parse_formal_observations(work_path)

    nl_versions = list(dict.fromkeys([s['nl_version'] for s in snapshots]))
    active_nl = (
        nl_version
        if (nl_version and (nl_version in nl_versions or nl_version in stages_map))
        else (nl_versions[0] if nl_versions else (sorted(stages_map.keys())[-1] if stages_map else None))
    )
    active_snap = next((s for s in snapshots if s['nl_version'] == active_nl), None) if active_nl else None

    obs_stage = stages_map.get(active_nl) if active_nl else None
    scoped_obs = (obs_stage or {}).get('scoped_latest', {}).get((vendor, library)) if obs_stage else None
    ws_unresolved = (obs_stage or {}).get('unresolved') or []
    ws_nl_only = (obs_stage or {}).get('nl_only') or []
    snapshot_doc = None
    if active_snap and ws_unresolved:
        folder = library_folder(work_path, vendor, library)
        for path in archive_files(folder, 'formal', active_snap['snapshot_id']):
            if path.is_symlink():
                continue
            try:
                snapshot_doc = read_json_readonly(path, 'formal_path')
            except (OSError, ValueError, TypeError):
                continue
            break
    blocking = library_formal_issues(obs_stage, vendor, library, snapshot_doc)
    related = [x for x in blocking if _issue_libraries(x)]
    unscoped = len(blocking) - len(related)
    legacy_partial = obs_stage and obs_stage['observation_status'] == 'PARTIAL' and not ws_unresolved
    obs_status = 'PARTIAL' if blocking or legacy_partial else ('COMPLETE' if obs_stage else 'NO_OBSERVATION')
    likely_unresolved = [x for x in blocking if _issue_libraries(x) or _path_hints_library(x, vendor, library)]
    likely_nl_only = [x for x in ws_nl_only if _path_hints_library(x, vendor, library)]

    if active_snap is None and obs_stage is None:
        h_code, h_text, h_cls = 'NO_FORMAL', '尚无 Formal 快照', 'tag-inherited'
    elif obs_status == 'PARTIAL':
        text = f'本库 {len(related)} 条来源待办' if related else '阶段有待确认范围的记录'
        h_code, h_text, h_cls = 'ISSUES', text, 'tag-failed'
    elif active_snap is None:
        h_code, h_text, h_cls = 'WARNING', '已盘点 NL，但尚未匹配到本库软链', 'tag-partial'
    elif likely_nl_only:
        h_code, h_text, h_cls = 'WARNING', '本库快照完整，另有可能相关的独立条目', 'tag-partial'
    else:
        h_code, h_text, h_cls = 'HEALTHY', '本库 Formal 链接健康完整', 'tag-new'

    alignment = evaluate_formal_alignment(
        index,
        revision,
        nl_version=active_nl,
        observation_status=obs_status if obs_stage else None,
        max_items=max_items,
    )

    cap = max(1, int(max_items))
    return {
        'vendor': vendor,
        'library': library,
        'nl_versions': nl_versions,
        'active_nl_version': active_nl,
        'active_snapshot': active_snap,
        'snapshots': snapshots,
        'health_code': h_code,
        'health_text': h_text,
        'health_cls': h_cls,
        'observation': {
            'status': obs_status,
            'observed_at': (obs_stage or {}).get('observed_at'),
            'nl_root': (obs_stage or {}).get('nl_root') or (active_snap or {}).get('root'),
            'deduplicated': bool((obs_stage or {}).get('deduplicated', False)),
            'workspace_matched_count': int((obs_stage or {}).get('matched_count', 0)),
            'workspace_unresolved_count': len(ws_unresolved),
            'workspace_nl_only_count': len(ws_nl_only),
            'library_unresolved_count': len(related),
            'unscoped_unresolved_count': unscoped,
            'issue_groups': _group_issues(related),
            'reason_counts': (obs_stage or {}).get('reason_counts') or {},
            'nl_only_counts': (obs_stage or {}).get('nl_only_counts') or {},
            'likely_unresolved': likely_unresolved[:cap],
            'likely_nl_only': likely_nl_only[:cap],
            'has_scoped_observation': scoped_obs is not None,
        },
        'alignment': alignment,
    }
