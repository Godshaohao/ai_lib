"""Workbench overview, file-index browser, help, and Static Portal serving routes."""
from io import BytesIO
from pathlib import Path
import tempfile

from flask import abort, redirect, render_template, request, send_file, url_for

from ai_lib_qor.application.path_config import liberty_parse_filter

from ai_lib_qor.application.path_query import (
    collect_json_inventory as _collect_json_inventory,
    format_bytes as _fmt_bytes,
    query_file_index,
    query_json_inventory,
    source_verification_note as _source_verification_note,
)
from ai_lib_qor.application.path_refresh import refresh_status
from ai_lib_qor.application.path_storage import storage_stats
from ai_lib_qor.sources.layout import library_folder
from .routes_pages_helpers import _resolve_library_track
from .view_paging import clamp_page, clamp_page_size


def register_overview_routes(app, ctx):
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
                lambda: __import__('ai_lib_qor.workbench.routes_pages', fromlist=['_collect_json_inventory'])._collect_json_inventory(
                    work, status, libraries, filters=request.args
                ),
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

    @app.get('/portal')
    def static_portal_redirect():
        return redirect(url_for('static_portal_serve'))

    @app.get('/portal/')
    @app.get('/portal/<path:rel_path>')
    def static_portal_serve(rel_path: str = 'index.html'):
        """Serve the static HTML portal (`<work>/index.html`, per-track detail HTML, search JS, and linked Excel reports)."""
        rel = str(rel_path or 'index.html').strip().lstrip('/')
        if not rel or rel.endswith('/'):
            rel = rel + 'index.html'
        if '\\' in rel or rel.startswith('/') or '..' in Path(rel).parts:
            abort(400)
        allowed_exts = {'.html', '.js', '.xlsx'}
        if Path(rel).suffix.lower() not in allowed_exts:
            abort(404)
        work_resolved = work.resolve()
        target = (work_resolved / rel).resolve()
        if not target.is_relative_to(work_resolved):
            abort(403)
        if rel == 'index.html' and not target.is_file():
            try:
                from ai_lib_qor.reporting.static_portal import build_static_portal
                build_static_portal(work, ensure_reports=True)
            except (OSError, ValueError):
                abort(404)
        raw_target = work_resolved / rel
        if raw_target.is_symlink() or not target.is_file():
            abort(404)
        as_dl = target.suffix.lower() == '.xlsx'
        return send_file(
            target,
            as_attachment=as_dl,
            download_name=target.name if as_dl else None,
            conditional=True,
        )
