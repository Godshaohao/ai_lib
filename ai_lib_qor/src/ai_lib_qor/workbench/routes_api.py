"""Stateless JSON API (/api/v1/*) core library/check/effective/acceptance routes and domain registrar facade."""

from flask import jsonify, request, url_for

from ai_lib_qor.sources.layout import library_folder
from .view_paging import (
    build_library_members_snapshot,
    clamp_page,
    clamp_page_size,
    paginate_check_changes,
    paginate_check_files,
    paginate_library_members,
)

from .routes_api_catalog import register_catalog_api_routes
from .routes_api_config import register_config_api_routes
from .routes_api_formal import register_formal_api_routes
from .routes_api_jobs import register_jobs_api_routes


def register_api_routes(app, ctx):
    work = ctx['work']
    read_cache = ctx['read_cache']
    library_signature = ctx['library_signature']
    scope = ctx['scope']

    register_catalog_api_routes(app, ctx)
    register_formal_api_routes(app, ctx)
    register_config_api_routes(app, ctx)
    register_jobs_api_routes(app, ctx)

    @app.get('/api/v1/portal/status')
    def api_portal_status():
        from ai_lib_qor.reporting.static_portal import portal_sync_status
        return jsonify(portal_sync_status(work))

    @app.post('/api/v1/portal/sync')
    def api_portal_sync():
        from ai_lib_qor.reporting.static_portal import build_static_portal
        body = request.get_json(silent=True) or {}
        force = bool(body.get('force', False))
        ensure_reports = bool(body.get('ensure_reports', True))
        try:
            res = build_static_portal(work, ensure_reports=ensure_reports, force=force)
            return jsonify(res)
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/tracks')
    def api_tracks():
        from ai_lib_qor.application.path_query import PathDataQuery
        v = request.args.get('vendor') or None
        lib = request.args.get('library') or None
        ip_type = request.args.get('ip_type') or None
        business_ip = (request.args.get('ip') or request.args.get('business_ip') or '').strip() or None
        try:
            return jsonify(PathDataQuery(work).list_tracks(vendor=v, library=lib, ip_type=ip_type, business_ip=business_ip))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/library')
    def api_library():
        from ai_lib_qor.application.ip_partition import active_tracks_for_library
        from ai_lib_qor.application.path_acceptance import acceptance_status
        from ai_lib_qor.application.path_query import PathDataQuery, build_track_index_view, unadopted_new_files
        vendor, library, folder = scope()
        revision = request.args.get('revision') or None
        baseline = request.args.get('baseline') or None
        business_ip = (request.args.get('ip') or request.args.get('business_ip') or '').strip() or None
        try:
            query = PathDataQuery(work)
            track_info = active_tracks_for_library(work, vendor, library)
            index = query.index(vendor, library)
            if business_ip:
                index, _, _ = build_track_index_view(folder, vendor, library, index, business_ip)
            rev = revision or (index['revisions'][-1] if index['revisions'] else None)
            ctx_data = query.get_check_context(vendor, library, rev, baseline=baseline, business_ip=business_ip) if rev else None
            acc = acceptance_status(work, vendor, library, limit=10, business_ip=business_ip) if (business_ip or not track_info['is_multi_track']) else None
            unadopted = unadopted_new_files(work, vendor, library, sample_limit=20, business_ip=business_ip) if (business_ip or not track_info['is_multi_track']) else None
            payload = {
                'vendor': vendor,
                'library': library,
                'ip_type': track_info['ip_type'],
                'is_multi_track': track_info['is_multi_track'],
                'revisions': index['revisions'],
                'deliveries': index['deliveries'],
                'acceptance': acc,
                'unadopted_new_files': unadopted,
                'context': {k: v for k, v in ctx_data.items() if k != 'index'} if ctx_data else None,
            }
            if business_ip:
                payload['business_ip'] = business_ip
            if track_info['is_multi_track']:
                payload['tracks'] = track_info['tracks']
                payload['needs_review'] = track_info['needs_review']
                if track_info.get('selections'):
                    payload['selections'] = track_info['selections']
                if track_info.get('shared_files'):
                    payload['shared_files'] = track_info['shared_files']
                if track_info.get('multi_track_files'):
                    payload['multi_track_files'] = track_info['multi_track_files']
            return jsonify(payload)
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/library/members')
    def api_library_members():
        from ai_lib_qor.application.path_query import PathDataQuery, build_track_index_view
        vendor, library, folder = scope()
        req_revision = (request.args.get('revision') or '').strip()
        req_baseline = (request.args.get('baseline') or '').strip()
        business_ip = (request.args.get('ip') or request.args.get('business_ip') or '').strip() or None
        try:
            lib_sig = library_signature(vendor, library)

            def _load_index():
                raw_idx = PathDataQuery(work).index(vendor, library)
                if not business_ip:
                    return raw_idx
                return read_cache.get_or_compute(
                    ('lib_track_index', vendor, library, business_ip),
                    lambda: build_track_index_view(folder, vendor, library, raw_idx, business_ip)[0],
                    sig=lib_sig,
                )

            def _load_snap():
                return build_library_members_snapshot(
                    work,
                    vendor,
                    library,
                    _load_index(),
                    business_ip=business_ip,
                    revision=req_revision,
                    baseline=req_baseline,
                )

            # Share exact cache key with library_page() so Page 2+ hits warm RAM in <5ms
            snap = read_cache.get_or_compute(
                ('lib_members_snap', vendor, library, business_ip or '', req_revision, req_baseline),
                _load_snap,
                sig=lib_sig,
            )
            all_revs = snap.get('all_revisions') or []
            paged = paginate_library_members(
                snap['members'],
                snap['removed'],
                diff=request.args.get('diff', 'all'),
                view=request.args.get('view', ''),
                content=request.args.get('content', ''),
                q=request.args.get('q', ''),
                page=clamp_page(request.args.get('page')),
                page_size=clamp_page_size(request.args.get('page_size')),
            )
            mc = snap['matched_check']
            check_name = mc['check_name'] if mc else None
            is_latest_rev = bool(snap['revision'] and all_revs and snap['revision'] == all_revs[-1])
            out_rows = []
            for row in paged['rows']:
                item = {
                    'is_removed': bool(row.get('is_removed')),
                    'view': row['view'],
                    'relative_path': row['relative_path'],
                    'path': row.get('path') or '',
                    'version': row.get('version') or '',
                    'diff_status': row.get('diff_status') or 'CURRENT',
                    'content_status': row.get('content_status') or '',
                    'parse_status': row.get('parse_status') or '',
                    'content_code': row.get('content_code') or 'UNCHECKED',
                    'facts_url': (
                        url_for('facts_view_page', vendor=vendor, library=library, check=check_name, ref=row['fact_ref'])
                        if (check_name and row.get('fact_ref') and not row.get('is_removed'))
                        else None
                    ),
                    'compare_url': (
                        url_for('facts_compare_page', vendor=vendor, library=library, check=check_name, old=row['compare_old'], new=row['compare_new'])
                        if (check_name and row.get('compare_old') and row.get('compare_new') and not row.get('is_removed'))
                        else None
                    ),
                    'compare_same': bool(row.get('compare_old') and row.get('compare_old') == row.get('compare_new')),
                }
                out_rows.append(item)
            return jsonify({
                'vendor': vendor,
                'library': library,
                'business_ip': business_ip,
                'revision': snap['revision'],
                'baseline_rev': snap['baseline_rev'],
                'is_latest_rev': is_latest_rev,
                'total': paged['total'],
                'matched': paged['matched'],
                'page': paged['page'],
                'pages': paged['pages'],
                'page_size': paged['page_size'],
                'rows': out_rows,
            })
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/check')
    def api_check():
        from ai_lib_qor.reporting.qor_views import build_check_view
        vendor, library, _ = scope()
        name = request.args.get('name', '')
        try:
            return jsonify(build_check_view(work, vendor, library, name))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 404

    @app.get('/api/v1/check/files')
    def api_check_files():
        from ai_lib_qor.reporting.qor_views import build_check_view
        vendor, library, _ = scope()
        name = request.args.get('name', '')
        try:
            view_data = build_check_view(work, vendor, library, name)
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 404
        paged = paginate_check_files(
            view_data['file_rows'],
            src=request.args.get('src', 'all'),
            view=request.args.get('view', ''),
            q=request.args.get('q', ''),
            page=clamp_page(request.args.get('page')),
            page_size=clamp_page_size(request.args.get('page_size')),
        )
        chk_name = view_data['check_name']
        rows_out = []
        for r in paged['rows']:
            rows_out.append({
                **r,
                'facts_url': (
                    url_for('facts_view_page', vendor=vendor, library=library, check=chk_name, ref=r['fact_ref'])
                    if r.get('fact_ref') else None
                ),
                'compare_url': (
                    url_for('facts_compare_page', vendor=vendor, library=library, check=chk_name, old=r['compare_old'], new=r['compare_new'])
                    if (r.get('compare_old') and r.get('compare_new')) else None
                ),
                'compare_same': bool(r.get('compare_old') and r.get('compare_old') == r.get('compare_new')),
            })
        return jsonify({
            'check_name': chk_name,
            'total': paged['total'],
            'matched': paged['matched'],
            'page': paged['page'],
            'pages': paged['pages'],
            'page_size': paged['page_size'],
            'rows': rows_out,
        })

    @app.get('/api/v1/check/changes')
    def api_check_changes():
        from ai_lib_qor.reporting.qor_views import build_check_view
        vendor, library, _ = scope()
        name = request.args.get('name', '')
        try:
            view_data = build_check_view(work, vendor, library, name)
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 404
        paged = paginate_check_changes(
            view_data['changes'],
            view_data['partial_comparisons'],
            attr=request.args.get('attr', ''),
            view=request.args.get('view', ''),
            q=request.args.get('q', ''),
            page=clamp_page(request.args.get('page')),
            page_size=clamp_page_size(request.args.get('page_size')),
        )
        return jsonify({
            'check_name': view_data['check_name'],
            'total': paged['total'],
            'matched': paged['matched'],
            'page': paged['page'],
            'pages': paged['pages'],
            'page_size': paged['page_size'],
            'rows': paged['rows'],
        })

    @app.get('/api/v1/check/macros')
    def api_check_macros():
        from ai_lib_qor.application.facts_pool import resolve_check_file
        from ai_lib_qor.reporting._report_enrichment import build_macro_summary_for_check
        from ai_lib_qor.reporting.qor_views import build_check_view, build_formal_check_view

        vendor, library, folder = scope()
        name = request.args.get('name', '').strip()
        kind = (request.args.get('kind') or 'effective').strip().lower()
        if not name:
            return jsonify({'error': '缺少检查文件名参数 name'}), 400
        try:
            cp = resolve_check_file(folder, name)
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 404

        lib_sig = library_signature(vendor, library)

        def _compute():
            if kind == 'formal' or cp.name.startswith('formal_check_'):
                vd = build_formal_check_view(work, vendor, library, cp.name)
            else:
                vd = build_check_view(work, vendor, library, cp.name)
            ms = build_macro_summary_for_check(
                folder,
                vd['report'],
                file_rows=vd.get('file_rows'),
            )
            chk_name = vd['check_name']
            rows_out = []
            for r in ms['rows']:
                rows_out.append({
                    **r,
                    'facts_url': (
                        url_for('facts_view_page', vendor=vendor, library=library, check=chk_name, ref=r['fact_ref'])
                        if r.get('fact_ref') else None
                    ),
                })
            return {
                'check_name': chk_name,
                'has_macros': ms['has_macros'],
                'summary': ms['summary'],
                'rows': rows_out,
                'source_note': ms['source_note'],
            }

        try:
            payload = read_cache.get_or_compute(
                ('check_macros', vendor, library, cp.name, kind),
                _compute,
                sig=lib_sig,
            )
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 404
        include_html = (request.args.get('include_html') or '').strip().lower() in ('1', 'true', 'yes')
        if include_html:
            from ai_lib_qor.reporting.fragment_env import render_fragment
            payload = {
                **payload,
                'body_html': render_fragment(
                    'fragments/macro_summary_body.html',
                    data=payload,
                    show_facts_link=True,
                ),
            }
        return jsonify(payload)

    @app.get('/api/v1/facts')
    def api_facts():
        from ai_lib_qor.reporting.qor_views import build_facts_view, load_fact_object, paginate_facts_view
        vendor, library, _ = scope()
        name = request.args.get('name', '') or None
        check_name = request.args.get('check', '') or None
        ref = request.args.get('ref', '') or None
        try:
            fact, label, _ = load_fact_object(work, vendor, library, name=name, check=check_name, ref=ref)
            raw_view = build_facts_view(fact, label=label)
            paged = paginate_facts_view(
                raw_view,
                q=request.args.get('q', ''),
                direction=request.args.get('direction', ''),
                use=request.args.get('use', ''),
                entity_page=int(request.args.get('entity_page', '1')),
                pin_page=int(request.args.get('pin_page', '1')),
                per_page=int(request.args.get('per_page', '100')),
            )
            return jsonify(paged)
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 404

    @app.get('/api/v1/inventory')
    def api_inventory():
        from ai_lib_qor.application.path_query import query_json_inventory
        v = (request.args.get('vendor') or '').strip() or None
        lib = (request.args.get('library') or '').strip() or None
        raw_ps = (request.args.get('page_size') or '').strip()
        try:
            page_size = int(raw_ps) if raw_ps else None
            return jsonify(query_json_inventory(work, vendor=v, library=lib, filters=request.args, page_size=page_size))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/index')
    def api_index():
        from ai_lib_qor.application.path_query import query_file_index
        vendor, library, _ = scope()
        business_ip = (request.args.get('ip') or request.args.get('business_ip') or '').strip() or None
        raw_page = (request.args.get('page') or '1').strip()
        raw_ps = (request.args.get('page_size') or '').strip()
        try:
            page = int(raw_page)
            page_size = int(raw_ps) if raw_ps else None
            return jsonify(query_file_index(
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
                page_size=page_size,
            ))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/overall')
    def api_overall():
        from ai_lib_qor.application.minimal_checks import _find_latest_overall_json
        from ai_lib_qor.application.minimal_effective import _norm_business_ip
        from ai_lib_qor.reporting.qor_views import build_overall_view
        vendor, library, folder = scope()
        name = (request.args.get('name') or '').strip()
        business_ip_raw = (request.args.get('ip') or request.args.get('business_ip') or '').strip() or None
        try:
            ip = _norm_business_ip(business_ip_raw)
            if not name:
                latest_ov = _find_latest_overall_json(folder / 'log', ip)
                if latest_ov is None:
                    return jsonify({'error': '未找到已保存的整体检查报告'}), 404
                name = latest_ov.name
            return jsonify(build_overall_view(work, vendor, library, name))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 404

    @app.get('/api/v1/acceptance')
    def api_acceptance_get():
        from ai_lib_qor.application.path_acceptance import acceptance_status
        vendor, library, _ = scope()
        business_ip = (request.args.get('ip') or request.args.get('business_ip') or '').strip() or None
        raw_limit = (request.args.get('limit') or '20').strip()
        try:
            limit = max(1, min(200, int(raw_limit)))
            return jsonify(acceptance_status(work, vendor, library, limit=limit, business_ip=business_ip))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/api/v1/acceptance')
    def api_acceptance_post():
        from ai_lib_qor.application.path_acceptance import accept_revision, rollback_acceptance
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
        action = str(payload.get('action') or 'accept').strip().lower()
        revision = str(payload.get('revision') or '').strip()
        reason = str(payload.get('reason') or '')
        actor = str(payload.get('actor') or 'api').strip() or 'api'
        business_ip = str(payload.get('business_ip') or payload.get('ip') or '').strip() or None
        try:
            if action == 'rollback':
                res = rollback_acceptance(work, vendor, library, revision, actor=actor, reason=reason, business_ip=business_ip)
            elif action == 'accept':
                res = accept_revision(work, vendor, library, revision, actor=actor, reason=reason, business_ip=business_ip)
            else:
                return jsonify({'error': 'action 必须为 accept 或 rollback'}), 400
            return jsonify(res)
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/api/v1/effective/preview')
    def api_effective_preview():
        from ai_lib_qor.application.minimal_effective import preview_update
        from ai_lib_qor.application.path_config import library_ip_config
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
        action = str(payload.get('action') or 'update').strip().lower()
        business_ip = str(payload.get('business_ip') or payload.get('ip') or '').strip() or None
        try:
            ip_cfg = library_ip_config(work, vendor, library)
            if action in ('update', 'set', 'remove', 'batch'):
                if 'operations' in payload and isinstance(payload['operations'], dict):
                    operations = payload['operations']
                elif action == 'set':
                    operations = {'set': [{'view': payload.get('view', ''), 'path': payload.get('path', ''), 'version': payload.get('version', '')}], 'remove': []}
                elif action == 'remove':
                    operations = {'set': [], 'remove': [{'view': payload.get('view', ''), 'path': payload.get('path', '')}]}
                else:
                    raise ValueError('请提供 operations 对象（含 set / remove 列表）')
                preview = preview_update(work, vendor, library, operations, business_ip=business_ip)
                return jsonify({
                    'vendor': vendor,
                    'library': library,
                    'business_ip': business_ip,
                    'ip_type': ip_cfg.get('ip_type'),
                    'action': action,
                    'parent': preview['parent'],
                    'operations': operations,
                    'changes': preview['changes'],
                    'issues': [],
                })
            if action == 'restore':
                from ai_lib_qor.application.minimal_effective import preview_restore
                revision = str(payload.get('revision') or '').strip()
                res_prev = preview_restore(work, vendor, library, revision, business_ip=business_ip)
                return jsonify({
                    'vendor': vendor,
                    'library': library,
                    'business_ip': business_ip,
                    'ip_type': ip_cfg.get('ip_type'),
                    'action': 'restore',
                    'revision': revision,
                    'parent': res_prev['parent'],
                    'changes': res_prev['changes'],
                    'issues': res_prev['issues'],
                })
            raise ValueError('action 必须为 update / set / remove / batch / restore')
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/api/v1/effective/apply')
    def api_effective_apply():
        from ai_lib_qor.application.minimal_effective import apply_update, restore_revision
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
        action = str(payload.get('action') or 'update').strip().lower()
        business_ip = str(payload.get('business_ip') or payload.get('ip') or '').strip() or None
        expected_parent = payload.get('expected_parent')
        actor = str(payload.get('actor') or 'api').strip() or 'api'
        try:
            if action == 'restore':
                revision = str(payload.get('revision') or '').strip()
                res = restore_revision(
                    work,
                    vendor,
                    library,
                    revision,
                    expected_parent=expected_parent,
                    actor=actor,
                    expected_issues=payload.get('expected_issues'),
                    business_ip=business_ip,
                )
            elif action in ('update', 'set', 'remove', 'batch'):
                operations = payload.get('operations')
                if not isinstance(operations, dict):
                    raise ValueError('请提供 operations 对象')
                res = apply_update(
                    work,
                    vendor,
                    library,
                    operations,
                    expected_parent=expected_parent,
                    actor=actor,
                    business_ip=business_ip,
                )
            else:
                raise ValueError('action 必须为 update / set / remove / batch / restore')
            return jsonify(res)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/api/v1/unadopted/ignore')
    def api_unadopted_ignore():
        from ai_lib_qor.application.path_config import set_unadopted_ignored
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
            res = set_unadopted_ignored(
                work,
                vendor,
                library,
                str(payload.get('view') or ''),
                str(payload.get('path') or ''),
                ignored=bool(payload.get('ignored', True)),
            )
            return jsonify(res)
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/api/v1/partition')
    def api_partition():
        from ai_lib_qor.application.ip_partition import partition_library_ips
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
            res = partition_library_ips(work, vendor, library, dry_run=bool(payload.get('dry_run', False)))
            return jsonify(res)
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/partition/audit')
    def api_partition_audit():
        from ai_lib_qor.application.ip_partition import audit_library_partition
        vendor, library, _ = scope()
        try:
            folder = library_folder(work, vendor, library)
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        if not folder.is_dir():
            return jsonify({'error': f'库目录不存在: {vendor}/{library}'}), 404
        try:
            return jsonify(audit_library_partition(work, vendor, library))
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/delivery/coverage')
    def api_delivery_coverage():
        from ai_lib_qor.application.path_query import delivery_coverage
        vendor, library, _ = scope()
        version = (request.args.get('version') or request.args.get('delivery') or '').strip()
        if not version:
            return jsonify({'error': '缺少 version 参数'}), 400
        try:
            folder = library_folder(work, vendor, library)
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        if not folder.is_dir():
            return jsonify({'error': f'库目录不存在: {vendor}/{library}'}), 404
        try:
            return jsonify(delivery_coverage(work, vendor, library, version))
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400
