"""Read-only HTML pages and file download routes for the path workbench (thin adapter over application/reporting)."""
from io import BytesIO
import json
from pathlib import Path
import re
import tempfile

from flask import abort, render_template, request, send_file

from ai_lib_qor.application.facts_pool import load_check_bundle
from ai_lib_qor.application.path_acceptance import acceptance_status, report_cache_is_current
from ai_lib_qor.application.path_config import liberty_parse_filter, select_liberty_files, skip_parse_views
from ai_lib_qor.application.path_query import (
    collect_json_inventory as _collect_json_inventory,
    format_bytes as _fmt_bytes,
    latest_check_for_scope,
    query_file_index,
    query_json_inventory,
    source_verification_note as _source_verification_note,
    unadopted_new_files,
)
from ai_lib_qor.application.path_refresh import refresh_status
from ai_lib_qor.application.path_storage import storage_stats
from ai_lib_qor.sources.layout import archive_files, library_folder
from .view_paging import (
    CHECK_FILES_PAGE_SIZE,
    build_library_members_snapshot,
    clamp_page,
    clamp_page_size,
    paginate_check_changes,
    paginate_check_files,
    paginate_library_members,
)


_SAFE_DL_SEG = re.compile(r'[^A-Za-z0-9_.-]+')


def _clean_dl_token(val: str) -> str:
    return _SAFE_DL_SEG.sub('_', str(val or '').strip()).strip('_') or 'item'


def _friendly_export_name(
    library: str,
    disk_name: str,
    *,
    ext: str,
    report: dict | None = None,
    business_ip: str | None = None,
) -> str:
    """Build a human-readable HTTP download filename while keeping on-disk authoritative filenames unchanged."""
    clean_ext = ext if ext.startswith('.') else f'.{ext}'
    lib_tok = _clean_dl_token(library)
    stem = Path(disk_name).stem

    # 0. Formal NL Snapshot CheckReport (.xlsx / .html / .json)
    if isinstance(report, dict) and report.get('target_kind') == 'FORMAL_SNAPSHOT':
        nl_tok = _clean_dl_token(report.get('nl_version') or 'NL')
        run_at = str(report.get('run_at') or '')
        date_tok = run_at[:10].replace('-', '') if len(run_at) >= 10 else ''
        m_dup = re.search(r'_([0-9]{8}(?:_[0-9]+)?)\Z', stem)
        if m_dup:
            date_tok = m_dup.group(1)
        head = f'formal_check__{lib_tok}__{nl_tok}'
        return f'{head}_{date_tok}{clean_ext}' if date_tok else f'{head}{clean_ext}'

    # 1. Single-revision CheckReport (.xlsx / .html / .json)
    if isinstance(report, dict) and report.get('revision'):
        ip = business_ip or report.get('business_ip')
        rev = _clean_dl_token(report.get('revision'))
        base_raw = report.get('baseline')
        if base_raw == '__prev_file__':
            base_tok = 'prev_file'
        elif base_raw:
            base_tok = f'vs_{_clean_dl_token(base_raw)}'
        else:
            base_tok = 'static'
        run_at = str(report.get('run_at') or '')
        date_tok = run_at[:10].replace('-', '') if len(run_at) >= 10 else ''
        m_dup = re.search(r'_([0-9]{8}(?:_[0-9]+)?)\Z', stem)
        if m_dup:
            date_tok = m_dup.group(1)
        parts = [lib_tok]
        if ip:
            parts.append(_clean_dl_token(ip))
        parts.extend([rev, base_tok])
        head = '__'.join(parts)
        return f'{head}_{date_tok}{clean_ext}' if date_tok else f'{head}{clean_ext}'

    # 2. Multi-revision Overall report (.xlsx / .html / .json)
    if disk_name.startswith('overall_'):
        ip = business_ip or (report.get('business_ip') if isinstance(report, dict) else None)
        m_tag = re.search(r'(?:__|_)([0-9]{8}(?:_[0-9]+)?|run_[a-f0-9]{8,32})\Z', stem)
        tag_tok = m_tag.group(1) if m_tag else ''
        parts = ['overall', lib_tok]
        if ip:
            parts.append(_clean_dl_token(ip))
        head = '__'.join(parts)
        return f'{head}__{tag_tok}{clean_ext}' if tag_tok else f'{head}{clean_ext}'

    # 3. Timeline Excel
    if disk_name.startswith('timeline') and clean_ext == '.xlsx':
        if business_ip:
            return f'timeline__{lib_tok}__{_clean_dl_token(business_ip)}.xlsx'
        return f'timeline__{lib_tok}.xlsx'

    # 4. Library-scoped audit TSV & file_index.json
    if disk_name.startswith('effective_operations') and clean_ext == '.tsv':
        m_ip = re.fullmatch(r'effective_operations__([A-Za-z0-9][A-Za-z0-9_.-]{0,127})\.tsv', disk_name)
        ip = business_ip or (m_ip.group(1) if m_ip else None)
        return f'effective_operations__{lib_tok}__{_clean_dl_token(ip)}.tsv' if ip else f'effective_operations__{lib_tok}.tsv'
    if disk_name == 'file_index.json':
        return f'file_index__{lib_tok}.json'

    return Path(disk_name).with_suffix(clean_ext).name


def _resolve_library_track(work, vendor, library, folder, index, *, read_cache=None, lib_sig=None):
    """Read-only helper: resolve optional multi-track ?ip= param and project file_index onto the active track."""
    from ai_lib_qor.application.ip_partition import active_tracks_for_library
    from ai_lib_qor.application.minimal_effective import _norm_business_ip, list_track_effective_ips
    from ai_lib_qor.application.path_query import PathDataQuery, build_track_index_view

    def _load_meta():
        t_info = active_tracks_for_library(work, vendor, library)
        if not t_info['is_multi_track']:
            return t_info, [], []
        avail_ips = list(dict.fromkeys([
            *t_info['ip_list'],
            *t_info['tracks'].keys(),
            *list_track_effective_ips(folder, library),
        ]))
        t_rows = PathDataQuery(work).list_tracks(vendor=vendor, library=library, include_checks=False)['tracks']
        return t_info, avail_ips, t_rows

    if read_cache is not None and lib_sig is not None:
        track_info, available_ips, track_rows = read_cache.get_or_compute(
            ('lib_track_meta', vendor, library), _load_meta, sig=lib_sig,
        )
    else:
        track_info, available_ips, track_rows = _load_meta()

    requested_raw = (request.args.get('ip') or request.args.get('business_ip') or '').strip()
    if not track_info['is_multi_track']:
        if requested_raw:
            abort(400)
        return index, None, track_info, []

    try:
        requested_ip = _norm_business_ip(requested_raw) if requested_raw else None
    except ValueError:
        abort(400)
    if requested_ip is not None and requested_ip not in available_ips:
        abort(400)

    track_map = {t['business_ip']: t for t in track_rows}
    if requested_ip is not None:
        active_ip = requested_ip
    else:
        first_with_rev = next((t['business_ip'] for t in track_rows if t.get('revisions')), None)
        active_ip = first_with_rev or (available_ips[0] if available_ips else None)

    available_tracks = []
    for ip_name in available_ips:
        t = track_map.get(ip_name) or {}
        available_tracks.append({
            'business_ip': ip_name,
            'version_count': len(track_info['tracks'].get(ip_name) or []),
            'revision_count': len(t.get('revisions') or []),
            'latest_revision': t.get('latest_revision'),
            'accepted_revision': t.get('accepted_revision'),
            'is_active': ip_name == active_ip,
        })

    projected = index
    if index and active_ip:
        if read_cache is not None and lib_sig is not None:
            projected = read_cache.get_or_compute(
                ('lib_track_index', vendor, library, active_ip),
                lambda: build_track_index_view(folder, vendor, library, index, active_ip)[0],
                sig=lib_sig,
            )
        else:
            projected, _, _ = build_track_index_view(folder, vendor, library, index, active_ip)
    return projected, active_ip, track_info, available_tracks


def register_page_routes(app, ctx):
    work = ctx['work']
    read_cache = ctx['read_cache']
    request_signature = ctx['request_signature']
    library_signature = ctx['library_signature']
    storage_cache = ctx['storage_cache']
    scope = ctx['scope']
    index_state = ctx['index_state']
    source_config = ctx['source_config']

    @app.get('/')
    def overview():
        from ai_lib_qor.application.path_query import PathDataQuery, workspace_activity_and_readiness

        sig = request_signature()

        def _compute_core():
            status = refresh_status(work, limit=8)
            query = PathDataQuery(work)
            libraries = []
            for item in status['libraries']:
                err = None
                attempt = item['index_attempt'] or {}
                if attempt.get('status') == 'FAILED':
                    err = attempt['reason']
                elif item['index_status'] == 'MISSING':
                    err = '索引未生成，请刷新 L3'
                elif item['index_status'] == 'STALE':
                    err = '归档已更新，索引待刷新 (L3)'
                sources = item['source_verifications']
                track_items = []
                accepted_track_count = 0
                if item.get('is_multi_track'):
                    try:
                        track_items = query.list_tracks(
                            vendor=item['vendor'],
                            library=item['library'],
                            include_checks=False,
                        )['tracks']
                        accepted_track_count = sum(1 for t in track_items if t.get('accepted_revision'))
                    except (OSError, ValueError):
                        track_items = []
                libraries.append({
                    **item,
                    'error': err,
                    'track_items': track_items,
                    'accepted_track_count': accepted_track_count,
                    'raw_verification_note': _source_verification_note('RAW', sources.get('RAW')),
                    'formal_verification_notes': {
                        version: _source_verification_note('Formal', evidence)
                        for version, evidence in sorted(sources.get('FORMAL', {}).items())
                    },
                })
            ip_types = sorted({x['ip_type'] for x in libraries if x.get('ip_type')})
            needs_review_libraries = [x for x in libraries if int(x.get('needs_review_count', 0)) > 0]
            summary = {
                'vendors': status['totals']['vendors'],
                'libraries': status['totals']['libraries'],
                'with_effective': status['totals']['libraries_with_effective'],
                'accepted': sum(1 for x in libraries if x.get('accepted_revision') or x.get('accepted_track_count', 0) > 0),
                'revisions': status['totals']['revisions'],
                'issues': sum(1 for x in libraries if x.get('error') or int(x.get('needs_review_count', 0)) > 0),
                'multi_track_libraries': sum(1 for x in libraries if x.get('is_multi_track')),
                'needs_review_total': sum(int(x.get('needs_review_count', 0)) for x in libraries),
            }
            return status, libraries, ip_types, needs_review_libraries, summary

        status, libraries, ip_types, needs_review_libraries, summary = read_cache.get_or_compute(
            'overview_core', _compute_core, sig=sig,
        )
        try:
            st = storage_stats(work, cache=storage_cache)
            storage_display = {
                'total': _fmt_bytes(st['total_bytes']),
                'auth': _fmt_bytes(st['authoritative_bytes']),
                'cache': _fmt_bytes(st['rebuildable_cache_bytes']),
            }
        except (OSError, ValueError):
            storage_display = None

        req_view = (request.args.get('view') or '').strip().lower()
        req_pipe = (request.args.get('pipe_tab') or '').strip().lower()
        has_json_q = any(request.args.get(k) for k in ('json_layer', 'json_status', 'json_scope', 'json_lib', 'json_q', 'json_page', 'json_sort'))
        has_lib_q = any(request.args.get(k) for k in ('lib_page', 'lib_q', 'lib_vendor', 'lib_status', 'lib_iptype'))
        if req_view in ('layers', 'json', 'history'):
            active_domain = 'pipeline'
            active_pipeline_tab = req_view
        elif req_view == 'pipeline':
            active_domain = 'pipeline'
            active_pipeline_tab = req_pipe if req_pipe in ('layers', 'json', 'history') else ('json' if has_json_q else 'layers')
        elif req_view in ('activity', 'libraries', 'catalog', 'config'):
            active_domain = req_view
            active_pipeline_tab = 'json' if has_json_q else 'layers'
        elif has_json_q:
            active_domain = 'pipeline'
            active_pipeline_tab = 'json'
        elif has_lib_q:
            active_domain = 'libraries'
            active_pipeline_tab = 'layers'
        else:
            active_domain = 'activity'
            active_pipeline_tab = 'layers'
        active_view = active_pipeline_tab if active_domain == 'pipeline' else active_domain

        large_workspace = len(libraries) > 50
        json_inventory = None
        json_inventory_lazy = bool(large_workspace and active_pipeline_tab != 'json')
        if not json_inventory_lazy:
            json_filter_key = tuple(
                (k, request.args.get(k, ''))
                for k in ('json_layer', 'json_status', 'json_scope', 'json_lib', 'json_q', 'json_sort', 'json_page')
            )
            json_inventory = read_cache.get_or_compute(
                ('overview_json_inventory', json_filter_key),
                lambda: _collect_json_inventory(work, status, libraries, filters=request.args),
                sig=sig,
            )

        activity = None
        activity_lazy = bool(large_workspace and active_domain != 'activity')
        if not activity_lazy:
            raw_days = (request.args.get('days') or '7').strip().lower()
            if raw_days == 'all':
                activity_days = None
            else:
                try:
                    activity_days = max(1, int(raw_days))
                except ValueError:
                    activity_days = 7
            raw_basis = (request.args.get('basis') or 'delivery').strip().lower()
            activity_basis = raw_basis if raw_basis in ('delivery', 'archived') else 'delivery'
            import time
            time_bucket = int(time.time() // 60)
            activity = read_cache.get_or_compute(
                ('overview_activity', activity_days, activity_basis, time_bucket),
                lambda: workspace_activity_and_readiness(
                    work, days=activity_days, time_basis=activity_basis, refresh_info=status,
                ),
                sig=sig,
            )

        # Lightweight server-side library table pagination for large workspaces (>50 libraries)
        libraries_lazy = bool(large_workspace and active_domain != 'libraries')
        libraries_pagination = None
        vendor_counts = {}
        for row in libraries:
            vendor_counts[row['vendor']] = vendor_counts.get(row['vendor'], 0) + 1
        vendor_summary = sorted(vendor_counts.items())
        if libraries_lazy:
            libraries_rows = []
        elif large_workspace:
            lib_status = (request.args.get('lib_status') or 'all').strip().lower()
            lib_vendor = (request.args.get('lib_vendor') or '').strip()
            lib_iptype = (request.args.get('lib_iptype') or '').strip()
            lib_q = (request.args.get('lib_q') or '').strip().lower()
            try:
                lib_page = max(1, int(request.args.get('lib_page') or '1'))
            except ValueError:
                lib_page = 1
            lib_page_size = 50
            filtered_libs = []
            for row in libraries:
                if lib_status == 'has_rev' and not (row.get('revision_count') or 0) > 0:
                    continue
                if lib_status == 'no_rev' and (row.get('revision_count') or 0) > 0:
                    continue
                if lib_status == 'issue' and not (row.get('error') or int(row.get('needs_review_count') or 0) > 0):
                    continue
                if lib_vendor and row.get('vendor') != lib_vendor:
                    continue
                if lib_iptype and (row.get('ip_type') or '') != lib_iptype:
                    continue
                if lib_q:
                    hay = f"{row.get('vendor', '')} {row.get('library', '')} {row.get('ip_type') or ''} {' '.join(row.get('ip_list') or [])}".lower()
                    if lib_q not in hay:
                        continue
                filtered_libs.append(row)
            total_filtered = len(filtered_libs)
            total_pages = max(1, (total_filtered + lib_page_size - 1) // lib_page_size)
            lib_page = min(lib_page, total_pages)
            start_i = (lib_page - 1) * lib_page_size
            libraries_rows = filtered_libs[start_i:start_i + lib_page_size]
            libraries_pagination = {
                'page': lib_page,
                'page_size': lib_page_size,
                'total': total_filtered,
                'total_all': len(libraries),
                'total_pages': total_pages,
                'has_prev': lib_page > 1,
                'has_next': lib_page < total_pages,
                'status': lib_status,
                'vendor': lib_vendor,
                'ip_type': lib_iptype,
                'q': request.args.get('lib_q') or '',
            }
        else:
            libraries_rows = libraries

        from ai_lib_qor.application.path_config import workbench_runtime_settings
        try:
            runtime_settings = workbench_runtime_settings(work)
        except (OSError, ValueError, TypeError):
            runtime_settings = None
        try:
            effective_liberty_filter = liberty_parse_filter(work)
        except (OSError, ValueError, TypeError):
            effective_liberty_filter = None
        try:
            from ai_lib_qor.application.formal_health import summarize_workspace_formal_health
            formal_health = read_cache.get_or_compute(
                'overview_formal_health',
                lambda: summarize_workspace_formal_health(work, max_items=200),
                sig=sig,
            )
        except (OSError, ValueError, TypeError):
            formal_health = None
        return render_template(
            'path_overview.html',
            libraries=libraries_rows,
            libraries_total=len(libraries),
            libraries_lazy=libraries_lazy,
            libraries_pagination=libraries_pagination,
            vendor_summary=vendor_summary,
            large_workspace=large_workspace,
            config=source_config(),
            runtime_settings=runtime_settings,
            effective_liberty_filter=effective_liberty_filter,
            formal_health=formal_health,
            summary=summary,
            refresh_info=status,
            storage_display=storage_display,
            json_inventory=json_inventory,
            json_inventory_lazy=json_inventory_lazy,
            activity=activity,
            activity_lazy=activity_lazy,
            active_view=active_view,
            active_domain=active_domain,
            active_pipeline_tab=active_pipeline_tab,
            ip_types=ip_types,
            needs_review_libraries=needs_review_libraries,
        )

    @app.get('/path/overview/export.xlsx')
    def overview_export_excel():
        from ai_lib_qor.reporting.work_overview_excel import render_work_overview_excel
        with tempfile.TemporaryDirectory() as tmpdir:
            out = Path(tmpdir) / 'workspace_overview.xlsx'
            render_work_overview_excel(work, out, overwrite=True, storage_cache=storage_cache)
            data = out.read_bytes()
        return send_file(
            BytesIO(data),
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            as_attachment=True,
            download_name='ai_lib_qor_workspace_overview.xlsx',
        )

    @app.get('/path/library')
    def library_page():
        vendor, library, folder = scope()
        lib_sig = library_signature(vendor, library)
        raw_index, error = index_state(vendor, library, folder)
        index, business_ip, track_info, available_tracks = _resolve_library_track(
            work, vendor, library, folder, raw_index, read_cache=read_cache, lib_sig=lib_sig,
        )
        req_revision = request.args.get('revision', '')
        req_baseline = request.args.get('baseline', '')
        ver_to_tracks = {}
        conflict_vers = set()
        unassigned_vers = set()
        if track_info['is_multi_track']:
            for ip_name, vers in (track_info.get('tracks') or {}).items():
                for ver in vers:
                    bucket = ver_to_tracks.setdefault(ver, [])
                    if ip_name not in bucket:
                        bucket.append(ip_name)
            nr = track_info.get('needs_review') or {}
            conflict_vers = {c['version'] for c in (nr.get('conflicts') or []) if isinstance(c, dict) and c.get('version')}
            unassigned_vers = {
                (u['version'] if isinstance(u, dict) else str(u))
                for u in (nr.get('unassigned') or [])
                if (isinstance(u, dict) and u.get('version')) or isinstance(u, str)
            }
        ver_to_track = {
            dv: (ips[0] if len(ips) == 1 else ','.join(sorted(ips)))
            for dv, ips in ver_to_tracks.items()
        }
        total_delivery_count = len((raw_index or {}).get('deliveries') or [])

        try:
            snap = read_cache.get_or_compute(
                ('lib_members_snap', vendor, library, business_ip or '', req_revision, req_baseline),
                lambda: build_library_members_snapshot(
                    work,
                    vendor,
                    library,
                    index,
                    business_ip=business_ip,
                    revision=req_revision,
                    baseline=req_baseline,
                    ver_to_track=ver_to_track,
                    conflict_vers=conflict_vers,
                    unassigned_vers=unassigned_vers,
                ),
                sig=lib_sig,
            )
        except ValueError:
            abort(400)

        revision = snap['revision']
        rev_idx = snap['rev_idx']
        prev_rev = snap['prev_rev']
        next_rev = snap['next_rev']
        baseline_rev = snap['baseline_rev']
        check_baseline_param = snap['check_baseline_param']
        members = snap['members']
        removed = snap['removed']
        diff_counts = snap['diff_counts']
        rev_meta = snap['rev_meta']
        member_views = snap['member_views']
        delivery_rows = snap['delivery_rows']
        matched_check = snap['matched_check']

        members_page = paginate_library_members(
            members,
            removed,
            diff=request.args.get('member_diff', 'all'),
            view=request.args.get('member_view', ''),
            content=request.args.get('member_content', ''),
            q=request.args.get('member_q', ''),
            page=clamp_page(request.args.get('member_page')),
            page_size=clamp_page_size(request.args.get('member_page_size')),
        )

        liberty_preview = None
        if index and revision and not error:
            liberty_paths = [m['relative_path'] for m in members if m['view'] == 'LIBERTY']
            lef_paths = [m['relative_path'] for m in members if m['view'] == 'LEF']
            skipped_views = skip_parse_views(work, vendor, library)
            lf_policy = liberty_parse_filter(work, vendor, library)
            liberty_preview = select_liberty_files(
                [] if 'LIBERTY' in skipped_views else liberty_paths,
                lf_policy,
                lef_paths=[] if 'LEF' in skipped_views else lef_paths,
            )
            liberty_preview['member_count'] = len(liberty_paths)
            liberty_preview['skipped_by_view_policy'] = 'LIBERTY' in skipped_views
            liberty_preview['lef_skipped_by_view_policy'] = 'LEF' in skipped_views
            liberty_preview['skipped_views'] = skipped_views

        def _collect_artifacts():
            from ai_lib_qor.checks.path_plugins import evaluate_check_verdict
            from ai_lib_qor.versions.store import read_json_readonly
            out = []
            log_dir = folder / 'log'
            if business_ip:
                check_candidates = [
                    *folder.glob('check_run_*.json'),
                    *(log_dir.glob(f'check__{business_ip}__*.json') if log_dir.is_dir() else ()),
                ]
            else:
                check_candidates = [
                    *folder.glob('check_run_*.json'),
                    *(p for p in (log_dir.glob('check_*.json') if log_dir.is_dir() else ()) if not p.name.startswith('check__')),
                ]
            for path in sorted(check_candidates, key=lambda p: p.stat().st_mtime_ns, reverse=True):
                if path.is_symlink():
                    continue
                try:
                    d = read_json_readonly(path, 'check_result_path')
                except ValueError as exc:
                    raw_rev = ''
                    raw_ip = None
                    try:
                        raw_d = read_json_readonly(path)
                        if isinstance(raw_d, dict):
                            raw_rev = str(raw_d.get('revision') or '')
                            raw_ip = raw_d.get('business_ip')
                    except (OSError, ValueError):
                        pass
                    if raw_ip == business_ip:
                        out.append({
                            'kind': 'SINGLE',
                            'name': path.name,
                            'raw_name': path.name,
                            'check': None,
                            'revision': raw_rev or '损坏记录',
                            'baseline': None,
                            'business_ip': business_ip,
                            'run_at': '',
                            'run_state': 'CORRUPT',
                            'quality_code': 'CORRUPT',
                            'quality_cls': 'tag-removed',
                            'quality_text': '报告格式损坏',
                            'failed_checks': 0,
                            'inconclusive_checks': 0,
                            'failed_files': 0,
                            'facts_files': [],
                            'corrupt': True,
                            'corrupt_reason': str(exc),
                            'label': f'{path.name} · 记录损坏（已排除汇总）',
                            'excel_cached': False,
                            'available': False,
                        })
                    continue
                except OSError:
                    continue
                try:
                    if d.get('schema_version') == 'check_result.path.v1' and d.get('business_ip') == business_ip:
                        report = path.with_suffix('.xlsx').name if path.parent.name == 'log' else 'report_' + d['run_id'] + '.xlsx'
                        verdict = evaluate_check_verdict(d)
                        failed_checks = verdict['failed_checks']
                        inconclusive_checks = verdict['inconclusive_checks']
                        failed_files = verdict['failed_files']
                        run_state = d.get('state', 'UNKNOWN')
                        q_code, q_cls, q_text = verdict['code'], verdict['cls'], verdict['text']
                        facts_files_count = len({Path(f['facts']).name for f in d.get('files', []) if f.get('facts')})
                        out.append({
                            'kind': 'SINGLE',
                            'name': report,
                            'check': path.name,
                            'revision': d['revision'],
                            'baseline': d.get('baseline'),
                            'business_ip': d.get('business_ip'),
                            'run_at': d.get('run_at', ''),
                            'run_state': run_state,
                            'quality_code': q_code,
                            'quality_cls': q_cls,
                            'quality_text': q_text,
                            'failed_checks': failed_checks,
                            'inconclusive_checks': inconclusive_checks,
                            'failed_files': failed_files,
                            'facts_files_count': facts_files_count,
                            'corrupt': False,
                            'label': d['revision'] + ' · 运行 ' + run_state + ' · 失败 ' + str(failed_checks) + ' · 无法判定 ' + str(inconclusive_checks) + ' · 文件失败 ' + str(failed_files),
                            'excel_cached': (path.parent / report).is_file(),
                            'available': (path.parent / report).is_file() or path.parent.name == 'log',
                        })
                except (OSError, ValueError, KeyError):
                    continue
            overall_candidates = (
                list((folder / 'log').glob(f'overall__{business_ip}__*.xlsx'))
                if business_ip
                else [
                    *folder.glob('overall_*.xlsx'),
                    *(p for p in (folder / 'log').glob('overall_*.xlsx') if not p.name.startswith('overall__')),
                ]
            )
            for path in sorted(overall_candidates, key=lambda p: p.stat().st_mtime_ns, reverse=True):
                if not path.is_symlink():
                    out.append({
                        'kind': 'OVERALL',
                        'name': path.name,
                        'business_ip': business_ip,
                        'label': '整体报告 · ' + path.name,
                        'overall_json': path.with_suffix('.json').name if path.with_suffix('.json').is_file() and not path.with_suffix('.json').is_symlink() else None,
                        'available': True,
                    })
            return out

        artifacts = read_cache.get_or_compute(
            ('lib_artifacts', vendor, library, business_ip or ''),
            _collect_artifacts,
            sig=lib_sig,
        )
        audit_filename = f'effective_operations__{business_ip}.tsv' if business_ip else 'effective_operations.tsv'
        audit_available = any(p.is_file() and not p.is_symlink() for p in (folder / audit_filename, folder / 'log' / audit_filename))
        from ai_lib_qor.versions.store import read_json_readonly
        latest_check = None
        latest_path = folder / (f'latest_check__{business_ip}.json' if business_ip else 'latest_check.json')
        if latest_path.is_symlink():
            try:
                target = latest_path.resolve(strict=True)
                if target.is_relative_to(folder.resolve()) and target.is_file():
                    row = read_json_readonly(target, 'check_result_path')
                    if (row.get('vendor'), row.get('library')) == (vendor, library) and row.get('business_ip') == business_ip:
                        latest_check = {'revision': row['revision'], 'run_at': row['run_at'], 'name': target.name}
            except (OSError, ValueError, KeyError):
                pass
        try:
            acceptance = acceptance_status(work, vendor, library, limit=10, business_ip=business_ip) if (business_ip or not track_info['is_multi_track']) else None
        except (OSError, ValueError):
            acceptance = None
        unadopted = unadopted_new_files(work, vendor, library, sample_limit=10, business_ip=business_ip) if (business_ip or not track_info['is_multi_track']) else None
        try:
            lib_json_key = tuple(
                (k, request.args.get(k, ''))
                for k in ('json_layer', 'json_status', 'json_scope', 'json_q', 'json_sort', 'json_page')
            )
            library_json_inventory = read_cache.get_or_compute(
                ('lib_json_inventory', vendor, library, lib_json_key),
                lambda: query_json_inventory(work, vendor=vendor, library=library, filters=request.args),
                sig=lib_sig,
            )
        except (OSError, ValueError, TypeError):
            library_json_inventory = None
        organizer_state = None
        try:
            from ai_lib_qor.application.sequence_organizer import get_organizer_state
            organizer_state = read_cache.get_or_compute(
                ('organizer_state', vendor, library),
                lambda: get_organizer_state(work, vendor, library),
                sig=lib_sig,
            )
        except (OSError, ValueError, TypeError):
            organizer_state = None
        active_check_view = None
        active_check_candidate = matched_check['check_name'] if matched_check else None
        if active_check_candidate:
            try:
                from ai_lib_qor.reporting.qor_views import build_check_view
                active_check_view = build_check_view(work, vendor, library, active_check_candidate, live_index=index)
            except (OSError, ValueError, TypeError):
                active_check_view = None
        active_overall_view = None
        latest_overall_json = next((a['overall_json'] for a in artifacts if a.get('kind') == 'OVERALL' and a.get('overall_json')), None)
        if latest_overall_json:
            try:
                from ai_lib_qor.reporting.qor_views import build_overall_view
                active_overall_view = read_cache.get_or_compute(
                    ('overall_view', vendor, library, latest_overall_json),
                    lambda: build_overall_view(work, vendor, library, latest_overall_json),
                    sig=lib_sig,
                )
            except (OSError, ValueError, TypeError):
                active_overall_view = None
        library_ip_overview = None
        if track_info and track_info.get('is_multi_track') and available_tracks:
            def _compute_ip_overview():
                from ai_lib_qor.application.path_query import PathDataQuery
                rows_out = []
                counts = {'total': 0, 'pass': 0, 'fail': 0, 'partial': 0, 'unchecked': 0, 'no_rev': 0}
                t_res = PathDataQuery(work).list_tracks(vendor=vendor, library=library, include_checks=True)
                by_ip = {t['business_ip']: t for t in (t_res.get('tracks') or []) if t.get('business_ip')}
                for t in available_tracks:
                    ip_name = t['business_ip']
                    info = by_ip.get(ip_name, {})
                    lc = info.get('latest_check')
                    latest_r = t.get('latest_revision') or info.get('latest_revision')
                    rev_cnt = t.get('revision_count') or 0
                    if not latest_r:
                        status_code = 'NO_REV'
                        counts['no_rev'] += 1
                    elif not lc:
                        status_code = 'UNCHECKED'
                        counts['unchecked'] += 1
                    else:
                        qcode = lc.get('quality_code') or 'PARTIAL'
                        status_code = qcode
                        if qcode == 'FAIL':
                            counts['fail'] += 1
                        elif qcode == 'SCOPE_PASS':
                            counts['pass'] += 1
                        else:
                            counts['partial'] += 1
                    counts['total'] += 1
                    rows_out.append({
                        'business_ip': ip_name,
                        'version_count': t.get('version_count') or 0,
                        'revision_count': rev_cnt,
                        'latest_revision': latest_r,
                        'accepted_revision': t.get('accepted_revision') or info.get('accepted_revision'),
                        'latest_check': lc,
                        'status_code': status_code,
                    })
                return {'rows': rows_out, 'counts': counts}
            try:
                library_ip_overview = read_cache.get_or_compute(
                    ('lib_ip_overview', vendor, library),
                    _compute_ip_overview,
                    sig=lib_sig,
                )
            except (OSError, ValueError, TypeError):
                library_ip_overview = None
        from ai_lib_qor.reporting.timeline_excel import build_timeline_model, timeline_excel_filename
        timeline_excel_name = timeline_excel_filename(business_ip) if (index and index.get('revisions')) else None
        timeline_excel_exists = bool(
            timeline_excel_name
            and (folder / 'log' / timeline_excel_name).is_file()
            and not (folder / 'log' / timeline_excel_name).is_symlink()
        )
        timeline_model = None
        if index and index.get('revisions') and (business_ip or not track_info['is_multi_track']):
            try:
                timeline_model = read_cache.get_or_compute(
                    ('timeline_model', vendor, library, business_ip),
                    lambda: build_timeline_model(work, vendor, library, business_ip=business_ip, raw_index=index),
                    sig=lib_sig,
                )
            except (OSError, ValueError, TypeError):
                timeline_model = None
        check_policy_summary = None
        script_export_ctx = None
        if index and revision:
            try:
                from ai_lib_qor.application.path_config import effective_check_plugins, effective_plugin_params
                from ai_lib_qor.checks.path_plugins import list_path_plugins
                from ai_lib_qor.checks.plugins.liberty_corner_coverage import preview_corner_acceptance
                from ai_lib_qor.reporting.eda_scripts import list_script_templates

                eff_ip_type = (track_info or {}).get('ip_type')
                raw_plugins = list_path_plugins()
                eff_plugins = effective_check_plugins(work, vendor, library, ip_type=eff_ip_type)
                enabled_set = {p['name'] for p in raw_plugins} if eff_plugins is None else set(eff_plugins)
                all_plugins = []
                for pmeta in raw_plugins:
                    all_plugins.append({**pmeta, 'enabled': pmeta['name'] in enabled_set})
                plugin_params = effective_plugin_params(work, vendor, library, ip_type=eff_ip_type)
                lib_member_paths = [m['relative_path'] for m in members if m.get('view') == 'LIBERTY']
                corner_preview = preview_corner_acceptance(
                    work,
                    vendor,
                    library,
                    business_ip,
                    lib_member_paths,
                    ip_type=eff_ip_type,
                    params=(plugin_params or {}).get('LIBERTY_CORNER_COVERAGE'),
                )
                check_policy_summary = {
                    'plugins': all_plugins,
                    'enabled_count': sum(1 for x in all_plugins if x['enabled']),
                    'total_count': len(all_plugins),
                    'corner_preview': corner_preview,
                    'corner_enabled': 'LIBERTY_CORNER_COVERAGE' in enabled_set,
                }
                script_export_ctx = {
                    'templates': list_script_templates(work),
                    'db_count': sum(1 for m in members if m.get('view') == 'DB'),
                    'lef_count': sum(1 for m in members if m.get('view') == 'LEF'),
                    'lib_count': sum(1 for m in members if m.get('view') == 'LIBERTY'),
                }
            except (OSError, ValueError, TypeError):
                check_policy_summary = None
                script_export_ctx = None
        from ai_lib_qor.application.path_config import effective_pvt_rc_custom_rules
        from ai_lib_qor.checks.plugins.pvt_inventory import build_pvt_inventory
        pvt_inventory = build_pvt_inventory([
            {'view': m.get('view'), 'path': m.get('relative_path'), 'version': m.get('version') or ''}
            for m in (members or ())
            if m.get('view') in ('LIBERTY', 'DB')
        ], custom_rules=effective_pvt_rc_custom_rules(work, vendor, library))
        library_storage = None
        try:
            st_lib = storage_stats(work, vendor=vendor, library=library, cache=storage_cache)
            if st_lib.get('libraries'):
                entry = st_lib['libraries'][0]
                bk = entry.get('bytes_by_kind') or {}
                fk = entry.get('files_by_kind') or {}
                library_storage = {
                    'total': _fmt_bytes(entry.get('total_bytes', 0)),
                    'auth': _fmt_bytes(entry.get('authoritative_bytes', 0)),
                    'cache': _fmt_bytes(entry.get('rebuildable_cache_bytes', 0)),
                    'check_json': _fmt_bytes(bk.get('check_json', 0)),
                    'check_json_count': int(fk.get('check_json', 0)),
                    'audit': _fmt_bytes(bk.get('audit', 0)),
                    'audit_count': int(fk.get('audit', 0)),
                    'excel': _fmt_bytes(bk.get('excel_cache', 0)),
                    'excel_count': int(fk.get('excel_cache', 0)),
                    'facts': _fmt_bytes(bk.get('facts_pool', 0)),
                    'facts_count': int(fk.get('facts_pool', 0)),
                    'file_index': _fmt_bytes(bk.get('file_index', 0)),
                    'clean_cmd': (
                        f"PYTHONPATH=src python3 -m ai_lib_qor cache-clean --work {work} "
                        f"--vendor {vendor} --library {library} --excel --orphan-facts"
                    ),
                }
        except (OSError, ValueError):
            library_storage = None
        formal_health = None
        formal_checks = []
        active_formal_check_view = None
        try:
            from ai_lib_qor.application.formal_checks import list_formal_checks
            from ai_lib_qor.application.formal_health import evaluate_library_formal_health
            formal_health = read_cache.get_or_compute(
                ('lib_formal_health', vendor, library, business_ip or '', revision or ''),
                lambda: evaluate_library_formal_health(
                    work, vendor, library, index=index, revision=revision, max_items=30,
                ),
                sig=lib_sig,
            )
            formal_checks = read_cache.get_or_compute(
                ('lib_formal_checks', vendor, library, business_ip or ''),
                lambda: list_formal_checks(work, vendor, library, business_ip=business_ip)
                or (list_formal_checks(work, vendor, library) if business_ip else []),
                sig=lib_sig,
            )
            if formal_checks:
                from ai_lib_qor.reporting.qor_views import build_formal_check_view
                top_fc_name = formal_checks[0]['check_name']
                active_formal_check_view = read_cache.get_or_compute(
                    ('lib_active_formal_view', vendor, library, top_fc_name),
                    lambda: build_formal_check_view(work, vendor, library, top_fc_name, live_index=index),
                    sig=lib_sig,
                )
        except (OSError, ValueError, TypeError):
            formal_health = None
            formal_checks = []
            active_formal_check_view = None
        from ai_lib_qor.reporting.view_trend import build_view_count_trend, render_view_trend_card_html
        _vt_data = build_view_count_trend(index) if index else {'has_data': False, 'points': []}
        view_trend_html = render_view_trend_card_html(
            _vt_data,
            uid='vt-lib',
            style_mode='web',
        ) if (_vt_data.get('has_data') and len(_vt_data.get('points') or ()) >= 2) else ''
        return render_template(
            'path_library.html',
            vendor=vendor,
            library=library,
            business_ip=business_ip,
            track_info=track_info,
            available_tracks=available_tracks,
            index=index,
            error=error,
            revision=revision,
            rev_meta=rev_meta,
            members=members,
            members_page=members_page,
            view_trend_html=view_trend_html,
            organizer_state=organizer_state,
            library_storage=library_storage,
            formal_health=formal_health,
            formal_checks=formal_checks,
            active_formal_check_view=active_formal_check_view,
            active_check_view=active_check_view,
            active_overall_view=active_overall_view,
            timeline_model=timeline_model,
            timeline_excel_name=timeline_excel_name,
            timeline_excel_exists=timeline_excel_exists,
            check_baseline_param=check_baseline_param,
            library_ip_overview=library_ip_overview,
            check_policy_summary=check_policy_summary,
            script_export_ctx=script_export_ctx,
            pvt_inventory=pvt_inventory,
            removed=removed,
            diff_counts=diff_counts,
            delivery_rows=delivery_rows,
            total_delivery_count=total_delivery_count,
            artifacts=artifacts,
            audit_available=audit_available,
            audit_filename=audit_filename,
            member_views=member_views,
            liberty_preview=liberty_preview,
            prev_rev=prev_rev,
            next_rev=next_rev,
            baseline_rev=baseline_rev,
            rev_idx=rev_idx,
            latest_check=latest_check,
            matched_check=matched_check,
            acceptance=acceptance,
            unadopted_new_files=unadopted,
            library_json_inventory=library_json_inventory,
        )

    @app.get('/path/index')
    def index_page():
        vendor, library, folder = scope()
        lib_sig = library_signature(vendor, library)
        raw_index, error = index_state(vendor, library, folder)
        index, business_ip, track_info, available_tracks = _resolve_library_track(
            work, vendor, library, folder, raw_index, read_cache=read_cache, lib_sig=lib_sig,
        )
        try:
            page = max(1, int(request.args.get('page', '1')))
        except ValueError:
            abort(400)
        try:
            idx_view = query_file_index(
                work,
                vendor,
                library,
                business_ip=business_ip,
                q=request.args.get('q', ''),
                view=request.args.get('view', ''),
                delivery=request.args.get('delivery', ''),
                nl_version=request.args.get('nl_version', ''),
                adoption=request.args.get('adoption', ''),
                nl_rel=request.args.get('nl_rel', ''),
                revision=request.args.get('revision', ''),
                page=page,
                index=index if index is not None else {'views': {}, 'nl_snapshots': [], 'deliveries': [], 'revisions': []},
            )
        except ValueError:
            abort(400)
        from ai_lib_qor.facts.parsers import supported_views
        return render_template(
            'path_index.html',
            vendor=vendor,
            library=library,
            business_ip=business_ip,
            track_info=track_info,
            available_tracks=available_tracks,
            index=index,
            error=error,
            rows=idx_view['rows'],
            views=idx_view['views'],
            parseable_views=sorted(supported_views()),
            view=idx_view['view'],
            q=idx_view['q'],
            delivery=idx_view['delivery'],
            nl_version=idx_view['nl_version'],
            nl_versions=idx_view['nl_versions'],
            adoption=idx_view['adoption'],
            nl_rel=idx_view['nl_rel'],
            page=idx_view['page'],
            pages=idx_view['pages'],
            total=idx_view['total'],
            revision=idx_view['revision'],
            facet_counts=idx_view.get('facet_counts') or {'views': {}, 'adoption': {'all': 0, 'adopted': 0, 'unadopted': 0}, 'nl_rel': {}},
        )

    @app.get('/path/help')
    def help_page():
        return render_template('path_help.html')

    @app.get('/path/check/view')
    def check_view_page():
        from ai_lib_qor.reporting.qor_views import build_check_view
        vendor, library, _ = scope()
        name = request.args.get('name', '')
        try:
            view_data = build_check_view(work, vendor, library, name)
        except ValueError:
            abort(404)
        cv_files_page = paginate_check_files(
            view_data['file_rows'],
            src=request.args.get('cv_src', 'all'),
            view=request.args.get('cv_view', ''),
            q=request.args.get('cv_q', ''),
            page=clamp_page(request.args.get('cv_page')),
            page_size=clamp_page_size(request.args.get('cv_page_size'), default=CHECK_FILES_PAGE_SIZE),
        )
        cv_changes_page = paginate_check_changes(
            view_data['changes'],
            view_data['partial_comparisons'],
            attr=request.args.get('ch_attr', ''),
            view=request.args.get('ch_view', ''),
            q=request.args.get('ch_q', ''),
            page=clamp_page(request.args.get('ch_page')),
            page_size=clamp_page_size(request.args.get('ch_page_size')),
        )
        from ai_lib_qor.agent.review_notes import list_review_notes
        from ai_lib_qor.application.path_config import effective_pvt_rc_custom_rules
        from ai_lib_qor.checks.plugins.pvt_inventory import build_pvt_inventory
        pvt_inventory = build_pvt_inventory([
            {'view': r.get('view'), 'path': r.get('path'), 'version': r.get('target_version') or ''}
            for r in (view_data.get('file_rows') or ())
            if r.get('view') in ('LIBERTY', 'DB')
        ], custom_rules=effective_pvt_rc_custom_rules(work, vendor, library))
        review_notes = list_review_notes(
            work, vendor, library,
            revision=view_data['report'].get('revision'),
            check_name=view_data.get('check_name'),
            business_ip=view_data.get('business_ip'),
            limit=20,
        )
        return render_template(
            'path_analysis.html',
            mode='check',
            vendor=vendor,
            library=library,
            business_ip=view_data.get('business_ip'),
            revision=view_data['report'].get('revision'),
            check_name=view_data.get('check_name'),
            data=view_data,
            cv_files_page=cv_files_page,
            cv_changes_page=cv_changes_page,
            pvt_inventory=pvt_inventory,
            review_notes=review_notes,
        )

    @app.get('/path/check/export.html')
    def check_export_html():
        from ai_lib_qor.application.facts_pool import resolve_check_file
        from ai_lib_qor.reporting.check_renderer import render_html_from_check
        vendor, library, folder = scope()
        name = request.args.get('name', '')
        try:
            cp = resolve_check_file(folder, name)
            report = json.loads(cp.read_text(encoding='utf-8'))
            if (report.get('vendor'), report.get('library')) != (vendor, library):
                abort(404)
            target_html = cp.with_suffix('.html') if cp.parent.name == 'log' else folder / ('report_' + report['run_id'] + '.html')
            if not report_cache_is_current(folder, target_html, report.get('business_ip')):
                render_html_from_check(work, vendor, library, cp.name, target_html)
        except (OSError, ValueError, KeyError, TypeError):
            abort(404)
        dl_name = _friendly_export_name(
            library,
            cp.name,
            ext='.html',
            report=report,
            business_ip=report.get('business_ip'),
        )
        return send_file(
            BytesIO(target_html.read_bytes()),
            mimetype='text/html; charset=utf-8',
            as_attachment=True,
            download_name=dl_name,
        )

    @app.get('/path/formal')
    def formal_portal_page():
        from ai_lib_qor.application.formal_catalog import build_formal_stage_overview, query_formal_assets
        from ai_lib_qor.application.formal_health import read_formal_issue_page
        from ai_lib_qor.application.path_config import trust_raw_stat_for_formal
        nl_ver = (request.args.get('nl_version') or '').strip() or None
        tab = (request.args.get('tab') or 'libraries').strip().lower()
        if tab not in ('libraries', 'assets', 'external'):
            tab = 'libraries'
        q_init = (request.args.get('q') or '').strip()
        v_init = (request.args.get('vendor') or '').strip()
        lib_init = (request.args.get('library') or '').strip()
        vw_init = (request.args.get('view') or '').strip()
        c_init = (request.args.get('corner') or '').strip()
        m_init = (request.args.get('macro') or '').strip()
        overview_data = read_cache.get_or_compute(
            ('formal_portal_overview', nl_ver or ''),
            lambda: build_formal_stage_overview(work, nl_version=nl_ver),
            sig=request_signature(),
        )
        init_assets = read_cache.get_or_compute(
            ('formal_portal_assets', overview_data.get('nl_version') or '', q_init, v_init, lib_init, vw_init, c_init, m_init),
            lambda: query_formal_assets(
                work,
                nl_version=overview_data.get('nl_version'),
                q=q_init,
                vendor=v_init,
                library=lib_init,
                view=vw_init,
                corner=c_init,
                macro=m_init,
                limit=80,
            ),
            sig=request_signature(),
        )
        issue_id = request.args.get('issue', '')
        groups = overview_data['issue_groups']
        issue_group = next((group for group in groups if group['id'] == issue_id), None)
        issue_reason = request.args.get('issue_reason', '')
        issue_scope = request.args.get('issue_scope', '')
        reasons = {group['reason']: group['reason_label'] for group in groups}
        issue_libraries = sorted({f"{s['vendor']}/{s['library']}" for group in groups for s in group['sources']})
        filtered = [
            group for group in groups
            if (not issue_reason or group['reason'] == issue_reason)
            and (not issue_scope or (
                (issue_scope == 'unassigned' and not group['sources'])
                or any(f"{s['vendor']}/{s['library']}" == issue_scope for s in group['sources'])
            ))
        ]
        page_count = max(1, (len(filtered) + 19) // 20)
        group_page = min(page_count, max(1, request.args.get('group_page', 1, type=int)))
        issue_detail = None
        if tab == 'external' and issue_group:
            page = request.args.get('issue_page', 1, type=int)
            issue_detail = read_formal_issue_page(work, overview_data['nl_version'], issue_id, page)
        return render_template(
            'path_formal_portal.html',
            overview=overview_data,
            init_assets=init_assets,
            active_tab=tab,
            issue_group=issue_group,
            issue_detail=issue_detail,
            issue_filters={'reasons': reasons, 'libraries': issue_libraries, 'reason': issue_reason, 'scope': issue_scope},
            issue_groups=filtered[(group_page - 1) * 20:group_page * 20],
            issue_pages={'current': group_page, 'total': page_count},
            init_q=q_init,
            init_vendor=v_init,
            init_library=lib_init,
            init_view=vw_init,
            init_corner=c_init,
            init_macro=m_init,
            trust_raw_stat=trust_raw_stat_for_formal(work),
        )

    @app.get('/path/formal/library')
    def formal_library_page():
        from ai_lib_qor.application.formal_catalog import build_library_formal_workspace
        from ai_lib_qor.reporting.qor_views import build_formal_check_view
        vendor, library, _ = scope()
        nl_ver = (request.args.get('nl_version') or '').strip() or None
        snap_id = (request.args.get('snapshot') or '').strip() or None
        base_id = (request.args.get('baseline') or '').strip() or None
        try:
            ws = read_cache.get_or_compute(
                ('formal_library_ws', vendor, library, nl_ver or '', snap_id or '', base_id or ''),
                lambda: build_library_formal_workspace(
                    work,
                    vendor,
                    library,
                    nl_version=nl_ver,
                    snapshot_id=snap_id,
                    baseline_snapshot_id=base_id,
                ),
                sig=library_signature(vendor, library),
            )
        except ValueError as exc:
            abort(404, description=str(exc))
        active_fc_view = None
        if ws.get('active_check'):
            top_name = ws['active_check']['check_name']
            try:
                active_fc_view = read_cache.get_or_compute(
                    ('formal_lib_active_fc', vendor, library, top_name),
                    lambda: build_formal_check_view(work, vendor, library, top_name),
                    sig=library_signature(vendor, library),
                )
            except (OSError, ValueError):
                active_fc_view = None
        return render_template(
            'path_formal_library.html',
            vendor=vendor,
            library=library,
            ws=ws,
            active_formal_check_view=active_fc_view,
        )

    @app.get('/path/formal/catalog.xlsx')
    def formal_catalog_excel_download():
        from ai_lib_qor.application.formal_catalog import build_formal_stage_overview, query_formal_assets
        from ai_lib_qor.reporting.formal_excel import render_formal_stage_catalog_excel
        nl_ver = (request.args.get('nl_version') or '').strip() or None
        ov = build_formal_stage_overview(work, nl_version=nl_ver)
        assets = query_formal_assets(work, nl_version=ov.get('nl_version'), include_external=False, limit=None)
        buf = BytesIO()
        render_formal_stage_catalog_excel(ov, assets, buf)
        buf.seek(0)
        ver_tok = re.sub(r'[^A-Za-z0-9._-]+', '_', str(ov.get('nl_version') or 'NL')).strip('_') or 'NL'
        return send_file(
            buf,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            as_attachment=True,
            download_name=f'formal_catalog_{ver_tok}.xlsx',
        )

    @app.get('/path/formal/filelist.txt')
    def formal_filelist_download():
        from ai_lib_qor.application.formal_catalog import build_formal_filelist
        nl_ver = (request.args.get('nl_version') or '').strip() or None
        txt, res = build_formal_filelist(
            work,
            nl_version=nl_ver,
            q=(request.args.get('q') or '').strip(),
            vendor=(request.args.get('vendor') or '').strip(),
            library=(request.args.get('library') or '').strip(),
            view=(request.args.get('view') or '').strip(),
            corner=(request.args.get('corner') or '').strip(),
            macro=(request.args.get('macro') or '').strip(),
        )
        ver_tok = re.sub(r'[^A-Za-z0-9._-]+', '_', str(res.get('nl_version') or 'NL')).strip('_') or 'NL'
        return send_file(
            BytesIO(txt.encode('utf-8')),
            mimetype='text/plain; charset=utf-8',
            as_attachment=True,
            download_name=f'formal_filelist_{ver_tok}.txt',
        )

    @app.get('/path/formal/check/view')
    def formal_check_view_page():
        from ai_lib_qor.reporting.qor_views import build_formal_check_view
        vendor, library, _ = scope()
        name = request.args.get('name', '')
        try:
            view_data = build_formal_check_view(work, vendor, library, name)
        except ValueError:
            abort(404)
        return render_template(
            'path_analysis.html',
            mode='formal_check',
            vendor=vendor,
            library=library,
            business_ip=view_data.get('business_ip'),
            revision=None,
            data=view_data,
        )

    @app.get('/path/formal/check/export.html')
    def formal_check_export_html():
        from ai_lib_qor.application.facts_pool import resolve_check_file
        from ai_lib_qor.reporting.check_renderer import render_html_from_formal_check
        vendor, library, folder = scope()
        name = request.args.get('name', '')
        try:
            cp = resolve_check_file(folder, name)
            report = json.loads(cp.read_text(encoding='utf-8'))
            if (report.get('vendor'), report.get('library')) != (vendor, library):
                abort(404)
            target_html = cp.with_suffix('.html')
            if not (report_cache_is_current(folder, target_html, report.get('business_ip')) and target_html.stat().st_mtime_ns >= cp.stat().st_mtime_ns):
                render_html_from_formal_check(work, vendor, library, cp.name, target_html)
        except (OSError, ValueError, KeyError, TypeError):
            abort(404)
        dl_name = _friendly_export_name(
            library,
            cp.name,
            ext='.html',
            report=report,
        )
        return send_file(
            BytesIO(target_html.read_bytes()),
            mimetype='text/html; charset=utf-8',
            as_attachment=True,
            download_name=dl_name,
        )

    @app.get('/path/overall/view')
    def overall_view_page():
        from ai_lib_qor.reporting.qor_views import build_overall_view
        vendor, library, _ = scope()
        name = request.args.get('name', '')
        try:
            ov_data = build_overall_view(work, vendor, library, name)
        except ValueError:
            abort(404)
        return render_template(
            'path_analysis.html',
            mode='overall',
            vendor=vendor,
            library=library,
            business_ip=ov_data.get('business_ip'),
            data=ov_data,
        )

    @app.get('/path/overall/export.html')
    def overall_export_html():
        from ai_lib_qor.application.facts_pool import resolve_check_file
        from ai_lib_qor.reporting.check_renderer import render_overall_html_from_saved
        vendor, library, folder = scope()
        name = request.args.get('name', '')
        try:
            cp = resolve_check_file(folder, name)
            report = json.loads(cp.read_text(encoding='utf-8'))
            if (report.get('vendor'), report.get('library')) != (vendor, library):
                abort(404)
            target_html = cp.with_suffix('.html')
            if not report_cache_is_current(folder, target_html, report.get('business_ip'), include_latest=True):
                render_overall_html_from_saved(work, vendor, library, cp.name, target_html)
        except (OSError, ValueError, KeyError, TypeError):
            abort(404)
        dl_name = _friendly_export_name(
            library,
            cp.name,
            ext='.html',
            report=report,
            business_ip=report.get('business_ip'),
        )
        return send_file(
            BytesIO(target_html.read_bytes()),
            mimetype='text/html; charset=utf-8',
            as_attachment=True,
            download_name=dl_name,
        )

    @app.get('/path/facts/view')
    def facts_view_page():
        from ai_lib_qor.reporting.qor_views import build_facts_view, load_fact_object, paginate_facts_view
        vendor, library, _ = scope()
        name = request.args.get('name', '') or None
        check_name = request.args.get('check', '') or None
        ref = request.args.get('ref', '') or None
        try:
            if check_name and ref and check_name.startswith('formal_check_'):
                from ai_lib_qor.application.formal_checks import load_formal_check_bundle
                bundle = load_formal_check_bundle(work, vendor, library, check_name)
            else:
                bundle = load_check_bundle(work, vendor, library, check_name) if check_name and ref else None
            fact, label, _ = load_fact_object(work, vendor, library, name=name, check=check_name, ref=ref, bundle=bundle)
            entity_page = int(request.args.get('entity_page', '1'))
            pin_page = int(request.args.get('pin_page', '1'))
            per_page = int(request.args.get('per_page', '100'))
        except ValueError:
            abort(404)
        raw_view = build_facts_view(fact, label=label)
        view_data = paginate_facts_view(
            raw_view,
            q=request.args.get('q', ''),
            direction=request.args.get('direction', ''),
            use=request.args.get('use', ''),
            entity_page=entity_page,
            pin_page=pin_page,
            per_page=per_page,
        )
        report = bundle['report'] if bundle else {}
        return render_template(
            'path_analysis.html', mode='facts', vendor=vendor, library=library, data=view_data,
            check_name=check_name, fact_ref=ref, fact_name=name, origin_report=report,
            business_ip=report.get('business_ip'), revision=report.get('revision'),
        )

    @app.get('/path/facts/compare')
    def facts_compare_page():
        from ai_lib_qor.reporting.qor_views import build_facts_diff, load_fact_object, paginate_facts_diff
        vendor, library, _ = scope()
        check_name = request.args.get('check', '') or None
        old_ref = request.args.get('old', '') or None
        new_ref = request.args.get('new', '') or None
        if not old_ref or not new_ref:
            abort(400)
        try:
            if check_name and check_name.startswith('formal_check_'):
                from ai_lib_qor.application.formal_checks import load_formal_check_bundle
                bundle = load_formal_check_bundle(work, vendor, library, check_name)
            elif check_name:
                bundle = load_check_bundle(work, vendor, library, check_name)
            else:
                bundle = None
            old_fact, old_label, _ = load_fact_object(work, vendor, library, name=old_ref, check=check_name, ref=old_ref, bundle=bundle)
            new_fact, new_label, _ = load_fact_object(work, vendor, library, name=new_ref, check=check_name, ref=new_ref, bundle=bundle)
            raw_diff = build_facts_diff(old_fact, new_fact, old_label=old_label, new_label=new_label)
            pin_page = int(request.args.get('pin_page', '1'))
            per_page = int(request.args.get('per_page', '100'))
        except ValueError:
            abort(404)
        diff = paginate_facts_diff(
            raw_diff,
            q=request.args.get('q', ''),
            status=request.args.get('status', 'auto'),
            pin_page=pin_page,
            per_page=per_page,
        )
        report = bundle['report'] if bundle else {}
        return render_template(
            'path_analysis.html', mode='compare', vendor=vendor, library=library, data=diff,
            check_name=check_name, old_ref=old_ref, new_ref=new_ref, origin_report=report,
            business_ip=report.get('business_ip'), revision=report.get('revision'),
        )

    @app.get('/path/facts/download')
    def facts_download():
        from ai_lib_qor.reporting.qor_views import load_fact_object
        vendor, library, _ = scope()
        name = request.args.get('name', '') or None
        check_name = request.args.get('check', '') or None
        ref = request.args.get('ref', '') or None
        try:
            fact, label, _ = load_fact_object(work, vendor, library, name=name, check=check_name, ref=ref)
        except ValueError:
            abort(404)
        filename = label if label.endswith('.json') else label + '.json'
        payload = json.dumps(fact, ensure_ascii=False, indent=2).encode('utf-8')
        return send_file(BytesIO(payload), mimetype='application/json', as_attachment=True, download_name=filename)

    @app.get('/path/artifact')
    def artifact():
        vendor, library, folder = scope()
        name = request.args.get('name', '')
        _ip_seg = r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}'
        _run_tag = r'(?:run_[a-f0-9]{32}|[0-9]{8}(?:_[0-9]+)?)'
        if not re.fullmatch(
            rf'(?:report_run_[a-f0-9]{{32}}\.(?:xlsx|html)|timeline(?:__{_ip_seg})?\.xlsx|overall(?:__{_ip_seg}__|_{_ip_seg}_|_){_run_tag}\.(?:xlsx|html|json)|check_run_[a-f0-9]{{32}}\.json|check(?:__{_ip_seg}__|_{_ip_seg}_|_)rev_[0-9]+_{_run_tag}\.(?:xlsx|html|json)|formal_check(?:__{_ip_seg}__|_){_ip_seg}_{_run_tag}\.(?:xlsx|html|json)|facts_[A-Z]+_[A-Za-z0-9_]+\.json|file_index\.json|effective_operations(?:__{_ip_seg})?\.tsv|file_index_reconciliation\.tsv|formal_observations\.tsv)',
            name,
        ):
            abort(400)
        if (folder / 'log').is_symlink():
            abort(400)
        path = folder / 'log' / name if (folder / 'log' / name).is_file() else folder / name
        dl_report = None
        dl_ip = None
        if name.startswith('timeline') and name.endswith('.xlsx') and not path.is_symlink():
            from ai_lib_qor.reporting.check_renderer import render_timeline_excel_for_scope
            m_tl = re.fullmatch(rf'timeline(?:__({_ip_seg}))?\.xlsx', name)
            tl_ip = m_tl.group(1) if m_tl else None
            dl_ip = tl_ip
            target_xlsx = folder / 'log' / name
            try:
                if not report_cache_is_current(folder, target_xlsx, tl_ip, include_latest=True):
                    render_timeline_excel_for_scope(work, vendor, library, business_ip=tl_ip, excel_path=target_xlsx)
            except (OSError, ValueError, KeyError, TypeError):
                abort(404)
            path = target_xlsx
        elif name.startswith('formal_check_') and name.endswith(('.xlsx', '.html')) and not path.is_symlink():
            from ai_lib_qor.reporting.check_renderer import render_excel_from_formal_check, render_html_from_formal_check
            json_name = Path(name).stem + '.json'
            json_path = folder / 'log' / json_name
            if not json_path.is_file() or json_path.is_symlink():
                abort(404)
            is_html = name.endswith('.html')
            target_out = json_path.with_suffix('.html' if is_html else '.xlsx')
            try:
                report = json.loads(json_path.read_text(encoding='utf-8'))
                if (report.get('vendor'), report.get('library')) != (vendor, library):
                    abort(404)
                dl_report = report
                if not (report_cache_is_current(folder, target_out, report.get('business_ip')) and target_out.stat().st_mtime_ns >= json_path.stat().st_mtime_ns):
                    if is_html:
                        render_html_from_formal_check(work, vendor, library, json_path.name, target_out)
                    else:
                        render_excel_from_formal_check(work, vendor, library, json_path.name, target_out)
            except (OSError, ValueError, KeyError, TypeError):
                abort(404)
            path = target_out
        elif name.endswith(('.xlsx', '.html')) and not path.is_symlink():
            from ai_lib_qor.reporting.check_renderer import (
                render_excel_from_check,
                render_html_from_check,
                render_overall_excel_from_saved,
                render_overall_html_from_saved,
            )
            is_html = name.endswith('.html')
            ext = '.html' if is_html else '.xlsx'
            legacy = name.startswith('report_run_')
            stem = Path(name).stem
            json_name = ('check_' + stem.removeprefix('report_') if legacy else stem) + '.json'
            json_path = next((p for p in (folder / 'log' / json_name, folder / json_name)
                              if p.is_file() and not p.is_symlink()), None)
            if json_path is not None:
                overall = name.startswith('overall_')
                target_out = path if path.is_file() or legacy else json_path.with_suffix(ext)
                try:
                    report = json.loads(json_path.read_text(encoding='utf-8'))
                    if (report.get('vendor'), report.get('library')) != (vendor, library):
                        abort(404)
                    dl_report = report
                    dl_ip = report.get('business_ip')
                    if not report_cache_is_current(folder, target_out, report.get('business_ip'), include_latest=overall):
                        if is_html:
                            renderer = render_overall_html_from_saved if overall else render_html_from_check
                        else:
                            renderer = render_overall_excel_from_saved if overall else render_excel_from_check
                        renderer(work, vendor, library, json_path.name, target_out)
                except (OSError, ValueError, KeyError, TypeError):
                    abort(404)
                path = target_out
        elif (name.startswith('check_') or name.startswith('overall_') or name.startswith('formal_check_')) and name.endswith('.json') and path.is_file() and not path.is_symlink():
            try:
                raw_doc = json.loads(path.read_text(encoding='utf-8'))
                if isinstance(raw_doc, dict) and (raw_doc.get('vendor'), raw_doc.get('library')) == (vendor, library):
                    dl_report = raw_doc
                    dl_ip = raw_doc.get('business_ip')
            except (OSError, ValueError, TypeError):
                pass
        if not path.is_file() and name == 'formal_observations.tsv' and (work / name).is_file():
            path = work / name
        if path.is_symlink() or not path.is_file():
            abort(404)
        dl_name = _friendly_export_name(
            library,
            name,
            ext=Path(name).suffix,
            report=dl_report,
            business_ip=dl_ip,
        )
        return send_file(path, as_attachment=True, download_name=dl_name)
