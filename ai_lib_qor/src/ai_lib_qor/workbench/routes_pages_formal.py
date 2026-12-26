"""Formal (NL) portal, library, asset export, and check detail/HTML export routes."""
from io import BytesIO
import json
from pathlib import Path
import re
import tempfile

from flask import abort, render_template, request, send_file

from ai_lib_qor.application.path_acceptance import report_cache_is_current
from .routes_pages_helpers import _friendly_export_name
from .view_paging import CHECK_FILES_PAGE_SIZE, clamp_page, clamp_page_size, paginate_check_files


def register_formal_routes(app, ctx):
    work = ctx['work']
    read_cache = ctx['read_cache']
    request_signature = ctx['request_signature']
    library_signature = ctx['library_signature']
    storage_cache = ctx['storage_cache']
    scope = ctx['scope']
    index_state = ctx['index_state']
    source_config = ctx['source_config']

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
