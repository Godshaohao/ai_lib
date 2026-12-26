"""Async background jobs (/api/v1/jobs/*) and sequence organizer APIs."""
from pathlib import Path
from urllib.parse import urlencode

from flask import abort, jsonify, request, url_for

from ai_lib_qor.sources.layout import library_folder
from .jobs import JobConflictError
from .refresh_forms import refresh_form, run_refresh_form


def register_jobs_api_routes(app, ctx):
    work = ctx['work']
    jobs = ctx['jobs']
    scope = ctx['scope']
    source_config = ctx['source_config']

    @app.post('/api/v1/jobs/refresh')
    def api_job_refresh():
        layer = (request.form.get('layer') or 'all').lower()
        vendor = request.form.get('vendor') or None
        library = request.form.get('library') or None
        if bool(vendor) != bool(library):
            return jsonify({'error': 'vendor 和 library 必须同时指定'}), 400
        if vendor:
            try:
                library_folder(work, vendor, library)
            except ValueError as exc:
                return jsonify({'error': str(exc)}), 400
        if layer not in ('l1', 'l2', 'l3', 'all'):
            return jsonify({'error': '无效的刷新层级'}), 400
        form = request.form.to_dict()
        try:
            options = refresh_form(form, source_config())
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400

        def fn(cb, ev):
            return run_refresh_form(
                work, layer, form, options, vendor=vendor, library=library, actor='web-async',
                progress_cb=cb, cancel_event=ev,
            )

        scope_key = f'refresh:{vendor}/{library}' if vendor else 'refresh:__all__'
        label = f'刷新 {layer.upper()}' + (f' ({vendor}/{library})' if vendor else '')
        try:
            if jobs.subprocess_enabled:
                job = jobs.submit_subprocess(
                    'refresh',
                    label,
                    {
                        'task': 'refresh',
                        'work': str(work),
                        'layer': layer,
                        'form': form,
                        'options': options,
                        'vendor': vendor,
                        'library': library,
                        'actor': 'web-async',
                    },
                    scope_key=scope_key,
                )
            else:
                job = jobs.submit('refresh', label, fn, scope_key=scope_key)
        except JobConflictError as exc:
            return jsonify({'error': str(exc), 'active_job': exc.active_job}), 409
        return jsonify(job), 202

    @app.post('/api/v1/jobs/check')
    def api_job_check():
        from ai_lib_qor.application.minimal_checks import run_library, run_revision
        from ai_lib_qor.application.path_batch import check_pending
        from ai_lib_qor.reporting.check_renderer import (
            render_excel_from_check,
            render_overall_excel_rows,
            render_timeline_excel_for_scope,
        )
        kind = request.form.get('kind', 'single')
        lazy_excel = request.form.get('lazy_excel', '1') == '1'
        update_timeline = request.form.get('update_timeline', '1') != '0'
        business_ip = (request.form.get('ip') or request.form.get('business_ip') or '').strip() or None
        ip_type = (request.form.get('ip_type') or '').strip() or None
        if kind == 'pending':
            v = request.form.get('vendor') or None
            lib = request.form.get('library') or None
            if bool(v) != bool(lib):
                return jsonify({'error': 'vendor 和 library 必须同时指定'}), 400
            rerun_flag = request.form.get('rerun') == '1'
            include_outdated = request.form.get('include_outdated') == '1'
            fn = lambda cb, ev: check_pending(
                work,
                vendor=v,
                library=lib,
                business_ip=business_ip,
                ip_type=ip_type,
                render_excel=not lazy_excel,
                single_renderer=render_excel_from_check,
                rerun=rerun_flag,
                include_outdated=include_outdated,
                progress_cb=cb,
                cancel_event=ev,
            )
            scope_key = f'check:{v}/{lib}' + (f'::{business_ip}' if business_ip else '') if v else 'check:__pending__'
            try:
                if jobs.subprocess_enabled:
                    job = jobs.submit_subprocess(
                        'check_pending',
                        '增量检查待检库',
                        {
                            'task': 'check_pending',
                            'work': str(work),
                            'vendor': v,
                            'library': lib,
                            'business_ip': business_ip,
                            'ip_type': ip_type,
                            'render_excel': not lazy_excel,
                            'rerun': rerun_flag,
                            'include_outdated': include_outdated,
                        },
                        scope_key=scope_key,
                    )
                else:
                    job = jobs.submit('check_pending', '增量检查待检库', fn, scope_key=scope_key)
            except JobConflictError as exc:
                return jsonify({'error': str(exc), 'active_job': exc.active_job}), 409
            return jsonify(job), 202
        if kind == 'formal_stage':
            from ai_lib_qor.application.formal_checks import run_formal_stage_checks
            from ai_lib_qor.reporting.check_renderer import render_excel_from_formal_check
            nl_ver = (request.form.get('nl_version') or '').strip() or None
            baseline_mode = (request.form.get('baseline_mode') or 'auto').strip()
            only_pending = (request.form.get('only_pending') or '1').strip().lower() not in ('0', 'false', 'no')
            reuse_raw = (request.form.get('reuse_raw') or '1').strip().lower() not in ('0', 'false', 'no')
            raw_stat_arg = (request.form.get('trust_raw_stat') or '').strip().lower()
            trust_raw_stat = (True if raw_stat_arg in ('1', 'true', 'yes') else (False if raw_stat_arg in ('0', 'false', 'no') else None))
            mode_zh = '增量体检待检库' if only_pending else '全量重检本阶段'
            job_label = f'Formal (NL) {nl_ver or ""} {mode_zh}'.strip()

            def _run_formal_stage_job(cb, ev):
                return run_formal_stage_checks(
                    work,
                    nl_version=nl_ver,
                    baseline_mode=baseline_mode,
                    only_pending=only_pending,
                    reuse_raw=reuse_raw,
                    trust_raw_stat=trust_raw_stat,
                    render=not lazy_excel,
                    single_renderer=render_excel_from_formal_check,
                    progress_cb=cb,
                    cancel_event=ev,
                )

            scope_key = f'check_formal_stage:{nl_ver or "latest"}'
            try:
                if jobs.subprocess_enabled:
                    job = jobs.submit_subprocess(
                        'check_formal_stage',
                        job_label,
                        {
                            'task': 'check_formal_stage',
                            'work': str(work),
                            'nl_version': nl_ver,
                            'baseline_mode': baseline_mode,
                            'only_pending': only_pending,
                            'reuse_raw': reuse_raw,
                            'trust_raw_stat': trust_raw_stat,
                            'lazy_excel': lazy_excel,
                        },
                        scope_key=scope_key,
                    )
                else:
                    job = jobs.submit('check_formal_stage', job_label, _run_formal_stage_job, scope_key=scope_key)
            except JobConflictError as exc:
                return jsonify({'error': str(exc), 'active_job': exc.active_job}), 409
            return jsonify(job), 202
        vendor, library, _ = scope()
        if kind == 'formal':
            from ai_lib_qor.application.formal_checks import run_formal_check
            from ai_lib_qor.reporting.check_renderer import render_excel_from_formal_check
            nl_ver = (request.form.get('nl_version') or '').strip() or None
            snap_id = (request.form.get('snapshot_id') or '').strip() or None
            base_snap_id = (request.form.get('baseline_snapshot_id') or '').strip() or None
            reuse_raw = (request.form.get('reuse_raw') or '1').strip().lower() not in ('0', 'false', 'no')
            raw_stat_arg = (request.form.get('trust_raw_stat') or '').strip().lower()
            trust_raw_stat = (True if raw_stat_arg in ('1', 'true', 'yes') else (False if raw_stat_arg in ('0', 'false', 'no') else None))
            report_page = url_for('formal_check_view_page', vendor=vendor, library=library)
            label_tag = snap_id or nl_ver or '最新快照'

            def _run_formal_job(cb, ev):
                res = run_formal_check(
                    work,
                    vendor,
                    library,
                    nl_version=nl_ver,
                    snapshot_id=snap_id,
                    baseline_snapshot_id=base_snap_id,
                    business_ip=business_ip,
                    reuse_raw=reuse_raw,
                    trust_raw_stat=trust_raw_stat,
                    render=not lazy_excel,
                    single_renderer=render_excel_from_formal_check,
                    progress_cb=cb,
                    cancel_event=ev,
                )
                res['report_url'] = report_page + '&' + urlencode({'name': Path(res['check']).name})
                return res

            ip_scope_part = f'::{business_ip}' if business_ip else ''
            scope_key = f'check_formal:{vendor}/{library}{ip_scope_part}:{nl_ver or snap_id or "latest"}'
            try:
                if jobs.subprocess_enabled:
                    job = jobs.submit_subprocess(
                        'check_formal',
                        f'Formal (NL) 检查 {vendor}/{library}{ip_scope_part} ({label_tag})',
                        {
                            'task': 'check_formal',
                            'work': str(work),
                            'vendor': vendor,
                            'library': library,
                            'business_ip': business_ip,
                            'nl_version': nl_ver,
                            'snapshot_id': snap_id,
                            'baseline_snapshot_id': base_snap_id,
                            'reuse_raw': reuse_raw,
                            'trust_raw_stat': trust_raw_stat,
                            'lazy_excel': lazy_excel,
                            'report_page': report_page,
                        },
                        scope_key=scope_key,
                    )
                else:
                    job = jobs.submit('check_formal', f'Formal (NL) 检查 {vendor}/{library}{ip_scope_part} ({label_tag})', _run_formal_job, scope_key=scope_key)
            except JobConflictError as exc:
                return jsonify({'error': str(exc), 'active_job': exc.active_job}), 409
            return jsonify(job), 202

        revision = request.form.get('revision', '')
        baseline = request.form.get('baseline') or None
        track_tag = f'::{business_ip}' if business_ip else ''
        if kind == 'all':
            rerun = request.form.get('rerun') == '1'
            report_page = url_for('overall_view_page', vendor=vendor, library=library)
            def _run_lib_job(cb, ev):
                res = run_library(
                    work, vendor, library,
                    business_ip=business_ip,
                    rerun=rerun,
                    render_single_excel=not lazy_excel,
                    single_renderer=render_excel_from_check,
                    overall_renderer=render_overall_excel_rows,
                    progress_cb=cb,
                    cancel_event=ev,
                )
                if update_timeline:
                    try:
                        res['timeline_excel'] = render_timeline_excel_for_scope(work, vendor, library, business_ip=business_ip)
                    except (OSError, ValueError, KeyError, TypeError):
                        pass
                res['report_url'] = report_page + '&' + urlencode({'name': Path(res['overall']).name})
                return res
            try:
                if jobs.subprocess_enabled:
                    job = jobs.submit_subprocess(
                        'check_library',
                        f'库级检查 {vendor}/{library}{track_tag}',
                        {
                            'task': 'check_library',
                            'work': str(work),
                            'vendor': vendor,
                            'library': library,
                            'business_ip': business_ip,
                            'rerun': rerun,
                            'lazy_excel': lazy_excel,
                            'update_timeline': update_timeline,
                            'report_page': report_page,
                        },
                        scope_key=f'check:{vendor}/{library}{track_tag}',
                    )
                else:
                    job = jobs.submit('check_library', f'库级检查 {vendor}/{library}{track_tag}', _run_lib_job, scope_key=f'check:{vendor}/{library}{track_tag}')
            except JobConflictError as exc:
                return jsonify({'error': str(exc), 'active_job': exc.active_job}), 409
            return jsonify(job), 202

        report_page = url_for('check_view_page', vendor=vendor, library=library)

        def _run_rev_job(cb, ev):
            res = run_revision(
                work, vendor, library, revision,
                baseline=baseline,
                business_ip=business_ip,
                render=not lazy_excel,
                single_renderer=render_excel_from_check,
                progress_cb=cb,
                cancel_event=ev,
            )
            if update_timeline:
                try:
                    res['timeline_excel'] = render_timeline_excel_for_scope(work, vendor, library, business_ip=business_ip)
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            res['report_url'] = report_page + '&' + urlencode({'name': Path(res['check']).name})
            return res

        try:
            if jobs.subprocess_enabled:
                job = jobs.submit_subprocess(
                    'check_revision',
                    f'单版本检查 {vendor}/{library}{track_tag} {revision}',
                    {
                        'task': 'check_revision',
                        'work': str(work),
                        'vendor': vendor,
                        'library': library,
                        'revision': revision,
                        'baseline': baseline,
                        'business_ip': business_ip,
                        'lazy_excel': lazy_excel,
                        'update_timeline': update_timeline,
                        'report_page': report_page,
                    },
                    scope_key=f'check:{vendor}/{library}{track_tag}:{revision}',
                )
            else:
                job = jobs.submit('check_revision', f'单版本检查 {vendor}/{library}{track_tag} {revision}', _run_rev_job, scope_key=f'check:{vendor}/{library}{track_tag}:{revision}')
        except JobConflictError as exc:
            return jsonify({'error': str(exc), 'active_job': exc.active_job}), 409
        return jsonify(job), 202

    @app.get('/api/v1/jobs')
    def api_jobs_list():
        return jsonify({'jobs': jobs.list_recent(limit=20)})

    @app.get('/api/v1/jobs/<job_id>')
    def api_job_status(job_id):
        job = jobs.get(job_id)
        if not job:
            abort(404)
        return jsonify(job)

    @app.post('/api/v1/jobs/<job_id>/cancel')
    def api_job_cancel(job_id):
        job = jobs.cancel(job_id)
        if not job:
            abort(404)
        return jsonify(job)

    @app.get('/api/v1/organizer')
    def api_organizer_state():
        from ai_lib_qor.application.sequence_organizer import get_organizer_state
        vendor, library, _ = scope()
        inc_files = (request.args.get('include_files') or '1').strip().lower() not in ('0', 'false', 'no')
        try:
            return jsonify(get_organizer_state(work, vendor, library, include_files=inc_files))
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/api/v1/organizer/apply')
    def api_organizer_apply():
        from ai_lib_qor.application.sequence_organizer import apply_sequence_plan
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({'error': '请求体必须为 JSON 对象'}), 400
        vendor = str(payload.get('vendor') or '').strip()
        library = str(payload.get('library') or '').strip()
        try:
            folder = library_folder(work, vendor, library)
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        if not folder.is_dir():
            return jsonify({'error': f'库目录不存在: {vendor}/{library}'}), 404
        try:
            res = apply_sequence_plan(
                work,
                vendor,
                library,
                tracks=payload.get('tracks'),
                order=payload.get('order'),
                excluded=payload.get('excluded') or [],
                rebuild_tracks=payload.get('rebuild_tracks') or [],
                ip_list=payload.get('ip_list'),
                allow_whole_package_multi_ip=bool(payload.get('allow_whole_package_multi_ip', False)),
                refresh=bool(payload.get('refresh', True)),
                actor='web-organizer',
            )
            return jsonify(res)
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400
