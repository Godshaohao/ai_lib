"""Incremental column-appending effective-version timeline data model (pure ReadModel)."""
from pathlib import Path

from ai_lib_qor.application.minimal_effective import _norm_business_ip
from ai_lib_qor.application.path_acceptance import acceptance_status
from ai_lib_qor.application.path_query import PathDataQuery, build_track_index_view, find_latest_check
from ai_lib_qor.checks.path_plugins import PATH_CHECK_PLUGIN_META, evaluate_check_verdict, featured_timeline_plugins
from ai_lib_qor.sources.layout import library_folder, storage_dir
from ai_lib_qor.versions.store import read_json_readonly
from .excel_style import short_rule_title_excel
from .view_trend import build_view_count_trend


_RUN_STATE_ZH = {
    'SUCCEEDED': '执行完成',
    'PARTIAL': '部分完成',
    'FAILED': '执行失败',
    'NOT_CHECKED': '未检查',
}


def timeline_excel_filename(business_ip=None) -> str:
    ip = _norm_business_ip(business_ip)
    return f'timeline__{ip}.xlsx' if ip else 'timeline.xlsx'


def baseline_display_label(baseline) -> str:
    if baseline == '__prev_file__':
        return '按文件上一时间版本'
    if baseline in (None, '', '__none__'):
        return '无基线'
    return str(baseline)


def _rule_status_summary(checks: list[dict], check_id: str) -> str:
    hits = [c for c in checks if isinstance(c, dict) and c.get('check_id') == check_id]
    if not hits:
        return '—'
    fails = sum(1 for c in hits if c.get('result') == 'FAIL')
    incs = sum(1 for c in hits if c.get('result') == 'INCONCLUSIVE')
    passes = sum(1 for c in hits if c.get('result') == 'PASS')
    if fails:
        return f'失败 {fails}' + (f' / 无法判定 {incs}' if incs else '') + (f' / 通过 {passes}' if passes else '')
    if incs:
        return f'无法判定 {incs}' + (f' / 通过 {passes}' if passes else '')
    return f'通过 ({passes})'


def _role_label(revision: str, latest_rev: str | None, accepted_rev: str | None) -> str:
    is_latest = bool(latest_rev and revision == latest_rev)
    is_acc = bool(accepted_rev and revision == accepted_rev)
    if is_latest and is_acc:
        return '最新且已签核'
    if is_latest:
        return '最新有效版'
    if is_acc:
        return '当前已签核'
    return '历史有效版'


def _find_best_check_for_revision(work, vendor: str, library: str, revision: str, *, business_ip=None, prev_rev=None):
    """Find the most recent Schema-valid saved check JSON for `revision` (prefers Mode A `__prev_file__`)."""
    for cand_base in ('__prev_file__', prev_rev, None):
        hit = find_latest_check(
            work, vendor, library,
            revision=revision,
            baseline=cand_base,
            business_ip=business_ip,
        )
        if hit and hit.get('check_path'):
            cp = Path(hit['check_path'])
            if cp.is_file() and not cp.is_symlink():
                try:
                    return cp, read_json_readonly(cp, 'check_result_path')
                except (OSError, ValueError):
                    continue
    # Fallback: scan log dir directly for any Schema-valid check matching this revision (covers custom baseline runs)
    folder = library_folder(work, vendor, library)
    log_dir = folder / 'log'
    if not log_dir.is_dir():
        return None, None
    ip = _norm_business_ip(business_ip)
    pat = f'check__{ip}__{revision}_*.json' if ip else f'check_{library}_{revision}_*.json'
    candidates = sorted(
        (p for p in log_dir.glob(pat) if not p.is_symlink()),
        key=lambda p: p.stat().st_mtime_ns,
        reverse=True,
    )
    for cp in candidates:
        try:
            doc = read_json_readonly(cp, 'check_result_path')
            if doc.get('revision') == revision and doc.get('business_ip') == ip:
                return cp, doc
        except (OSError, ValueError):
            continue
    return None, None


def build_timeline_model(work, vendor: str, library: str, *, business_ip=None, raw_index=None) -> dict:
    """Build shared horizontal timeline projection (revisions as columns) for both Web UI and Excel 2."""
    root = Path(work).resolve()
    folder = library_folder(root, vendor, library)
    ip = _norm_business_ip(business_ip)
    if raw_index is None:
        raw_index = PathDataQuery(root).index(vendor, library)
    ip_type = None
    if ip is not None:
        if raw_index.get('business_ip') == ip:
            index = raw_index
            ip_type = raw_index.get('ip_type')
        else:
            index, ip_type, _ = build_track_index_view(folder, vendor, library, raw_index, ip)
    else:
        index = raw_index

    revisions = list(index.get('revisions') or [])
    try:
        acc = acceptance_status(root, vendor, library, limit=1, business_ip=ip)
        accepted_rev = acc.get('accepted_revision')
    except (OSError, ValueError, KeyError):
        accepted_rev = None
    latest_rev = revisions[-1] if revisions else None

    deliv_order = {d['version']: i for i, d in enumerate(index.get('deliveries') or [])}
    rev_latest_deliv: dict[str, tuple[int, str]] = {}
    rev_members: dict[str, dict[tuple[str, str], str]] = {r: {} for r in revisions}
    all_file_keys: set[tuple[str, str]] = set()
    for view, group in (index.get('views') or {}).items():
        for rel, row in group.items():
            for entry in row.get('effective') or []:
                er = entry.get('revision')
                ev = entry.get('version') or ''
                if er in rev_members:
                    rev_members[er][(view, rel)] = ev
                    all_file_keys.add((view, rel))
                    ord_idx = deliv_order.get(ev, -1)
                    prev_best = rev_latest_deliv.get(er)
                    if ev and (prev_best is None or ord_idx > prev_best[0]):
                        rev_latest_deliv[er] = (ord_idx, ev)

    columns: list[dict] = []
    comp_by_rev: dict[str, dict[tuple[str, str], dict]] = {}
    check_rows_flat: list[list] = []
    extra_rule_ids: list[str] = []
    featured_rules = featured_timeline_plugins()
    _core_rules = tuple(item['name'] for item in featured_rules)

    for idx_r, rev in enumerate(revisions):
        prev_rev = revisions[idx_r - 1] if idx_r > 0 else None
        cp, doc = _find_best_check_for_revision(root, vendor, library, rev, business_ip=ip, prev_rev=prev_rev)
        src_ver = rev_latest_deliv.get(rev, (-1, ''))[1] or '—'
        member_cnt = len(rev_members.get(rev) or {})
        role = _role_label(rev, latest_rev, accepted_rev)

        if isinstance(doc, dict):
            from ._report_enrichment import compute_parse_coverage_stats, compute_substantive_change_stats
            verdict = evaluate_check_verdict(doc)
            files = doc.get('files') or []
            parse_st = compute_parse_coverage_stats(doc)
            chg_st = compute_substantive_change_stats(doc)
            summ = doc.get('summary') or {}
            checks = doc.get('checks') or []
            comps = {
                (c['view'], c['path']): c
                for c in (doc.get('comparisons') or [])
                if isinstance(c, dict) and c.get('view') and c.get('path')
            }
            comp_by_rev[rev] = comps
            state = doc.get('state') or 'UNKNOWN'
            col = {
                'seq': idx_r + 1,
                'revision': rev,
                'header': f'有效版 #{idx_r + 1} ({rev})',
                'role': role,
                'is_accepted': bool(accepted_rev and rev == accepted_rev),
                'source_version': src_ver,
                'checked': True,
                'baseline_label': baseline_display_label(doc.get('baseline')),
                'state_label': _RUN_STATE_ZH.get(state, state),
                'quality_code': verdict['code'],
                'quality_cls': verdict['cls'],
                'quality_text': verdict['text'],
                'member_count': member_cnt,
                'parsed_text': f"{parse_st['parsed']} / {parse_st['active_parseable']}（失败 {parse_st['failed']}）",
                'content_diff_count': chg_st['substantive_diff_files'],
                'object_changes_count': chg_st['substantive_object_changes'],
                'failed_checks': int(summ.get('failed_checks') or 0),
                'inconclusive_checks': int(summ.get('inconclusive_checks') or 0),
                **{
                    item['timeline_key']: _rule_status_summary(checks, item['name'])
                    for item in featured_rules
                },
                'run_at': (doc.get('run_at') or '')[:19].replace('T', ' '),
                'run_id': doc.get('run_id') or '',
                'check_name': cp.name if cp else None,
            }
            for c in checks:
                cid = c.get('check_id', '')
                if cid and cid not in _core_rules and cid not in extra_rule_ids:
                    extra_rule_ids.append(cid)
                meta = PATH_CHECK_PLUGIN_META.get(cid, {})
                col['rule__' + cid] = _rule_status_summary(checks, cid)
                check_rows_flat.append([
                    rev,
                    src_ver,
                    cid,
                    c.get('result', 'INCONCLUSIVE'),
                    c.get('coverage', 'UNKNOWN'),
                    '\n'.join(c.get('scope_file_keys') or []),
                    c.get('detail', ''),
                    short_rule_title_excel(meta.get('description') or cid, cid),
                ])
        else:
            comp_by_rev[rev] = {}
            col = {
                'seq': idx_r + 1,
                'revision': rev,
                'header': f'有效版 #{idx_r + 1} ({rev})',
                'role': role,
                'is_accepted': bool(accepted_rev and rev == accepted_rev),
                'source_version': src_ver,
                'checked': False,
                'baseline_label': '尚未检查',
                'state_label': '尚未检查',
                'quality_code': 'UNCHECKED',
                'quality_cls': 'tag-inherited',
                'quality_text': '尚未检查',
                'member_count': member_cnt,
                'parsed_text': '尚未检查',
                'content_diff_count': '尚未检查',
                'object_changes_count': '尚未检查',
                'failed_checks': '尚未检查',
                'inconclusive_checks': '尚未检查',
                **{item['timeline_key']: '尚未检查' for item in featured_rules},
                'run_at': '—',
                'run_id': '—',
                'check_name': None,
            }
        columns.append(col)

    # Sort check rows by severity (FAIL -> INCONCLUSIVE -> PASS) then revision descending
    _sev_ord = {'FAIL': 0, 'INCONCLUSIVE': 1, 'PASS': 2}
    check_rows_flat.sort(key=lambda r: (_sev_ord.get(r[3], 1), r[0], r[2]))

    # Sheet 1 (horizontal metric rows: metrics x revisions)
    metric_defs = [
        ('版本角色 / 签核状态', 'role'),
        ('最新来源交付版本', 'source_version'),
        ('对比模式 / 基线', 'baseline_label'),
        ('执行状态', 'state_label'),
        ('质量结论', 'quality_text'),
        ('有效文件数', 'member_count'),
        ('已解析 / 解析失败', 'parsed_text'),
        ('内容变化文件数', 'content_diff_count'),
        ('结构对象变化条数', 'object_changes_count'),
        ('失败规则数', 'failed_checks'),
        ('无法判定规则数', 'inconclusive_checks'),
        *[
            (short_rule_title_excel(item['description'], item['name']), item['timeline_key'])
            for item in featured_rules
        ],
    ]
    for extra_id in extra_rule_ids:
        emeta = PATH_CHECK_PLUGIN_META.get(extra_id, {})
        elbl = short_rule_title_excel(emeta.get('description') or extra_id, extra_id)
        metric_defs.append((elbl, 'rule__' + extra_id))
    metric_defs.extend([
        ('检查时间 (UTC)', 'run_at'),
        ('Run ID', 'run_id'),
    ])
    metric_rows = [
        {'label': label, 'key': key, 'values': [col.get(key, '—' if col.get('checked') else '尚未检查') for col in columns]}
        for label, key in metric_defs
    ]

    # Sheet 2 (horizontal file evolution matrix: files x revisions)
    file_timeline_rows: list[list[str]] = []
    for view, rel in sorted(all_file_keys):
        row_cells = [view, rel]
        seen_before = False
        prev_ver = None
        for rev in revisions:
            cur_ver = rev_members[rev].get((view, rel))
            if cur_ver is None:
                row_cells.append('已移除' if seen_before else '—')
                prev_ver = None
                continue
            comp = comp_by_rev.get(rev, {}).get((view, rel))
            if comp:
                c_tag = '内容变化' if comp.get('content_status') == 'CURRENT_CONTENT_DIFF' else '内容一致'
                if seen_before and cur_ver == prev_ver:
                    cell = f'{cur_ver} [沿用·{c_tag}]'
                else:
                    cell = f'{cur_ver} [{c_tag}]'
            elif not seen_before:
                cell = f'{cur_ver} [首次出现]'
            elif cur_ver == prev_ver:
                cell = f'{cur_ver} [沿用上版]'
            else:
                cell = f'{cur_ver} [来源更新]'
            row_cells.append(cell)
            seen_before = True
            prev_ver = cur_ver
        file_timeline_rows.append(row_cells)

    return {
        'vendor': vendor,
        'library': library,
        'business_ip': ip,
        'ip_type': ip_type,
        'latest_revision': latest_rev,
        'accepted_revision': accepted_rev,
        'columns': columns,
        'metric_rows': metric_rows,
        'file_timeline_rows': file_timeline_rows,
        'check_rows': check_rows_flat,
        'view_trend': build_view_count_trend(index),
        'filename': timeline_excel_filename(ip),
    }
