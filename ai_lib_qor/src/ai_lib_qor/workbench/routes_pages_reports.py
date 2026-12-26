"""Check analysis, overall matrix, FileFacts inspection/compare, and artifact download routes."""
from io import BytesIO
import json
from pathlib import Path
import re
import tempfile

from flask import abort, render_template, request, send_file

from ai_lib_qor.application.facts_pool import load_check_bundle
from ai_lib_qor.application.path_acceptance import report_cache_is_current
from ai_lib_qor.application.path_query import format_bytes as _fmt_bytes
from ai_lib_qor.sources.layout import archive_files
from .routes_pages_helpers import _friendly_export_name
from .view_paging import (
    CHECK_FILES_PAGE_SIZE,
    clamp_page,
    clamp_page_size,
    paginate_check_changes,
    paginate_check_files,
)


def register_report_routes(app, ctx):
    work = ctx['work']
    read_cache = ctx['read_cache']
    request_signature = ctx['request_signature']
    library_signature = ctx['library_signature']
    storage_cache = ctx['storage_cache']
    scope = ctx['scope']
    index_state = ctx['index_state']
    source_config = ctx['source_config']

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
        from ai_lib_qor.application.path_config import effective_pvt_rc_custom_rules
        from ai_lib_qor.checks.plugins.pvt_inventory import build_pvt_inventory
        pvt_inventory = build_pvt_inventory([
            {'view': r.get('view'), 'path': r.get('path'), 'version': r.get('target_version') or ''}
            for r in (view_data.get('file_rows') or ())
            if r.get('view') in ('LIBERTY', 'DB')
        ], custom_rules=effective_pvt_rc_custom_rules(work, vendor, library))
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
