"""Formal (NL) health, checks, portal overview, asset search, and settings APIs."""

from flask import jsonify, request



def register_formal_api_routes(app, ctx):
    work = ctx['work']
    scope = ctx['scope']

    @app.get('/api/v1/formal/health')
    def api_formal_health():
        from ai_lib_qor.application.formal_health import evaluate_library_formal_health, read_formal_issue_page, summarize_workspace_formal_health
        from ai_lib_qor.application.path_query import PathDataQuery
        v = (request.args.get('vendor') or '').strip() or None
        lib = (request.args.get('library') or '').strip() or None
        nl_ver = (request.args.get('nl_version') or '').strip() or None
        rev = (request.args.get('revision') or '').strip() or None
        issue = request.args.get('issue')
        if bool(v) != bool(lib):
            return jsonify({'error': 'vendor 和 library 必须同时指定或同时省略'}), 400
        try:
            if issue:
                if not nl_ver or v or lib:
                    return jsonify({'error': '需要 nl_version，库范围由 issue 指定'}), 400
                return jsonify(read_formal_issue_page(work, nl_ver, issue, request.args.get('page', 1, type=int)))
            if v and lib:
                try:
                    idx = PathDataQuery(work).index(v, lib)
                except (OSError, ValueError):
                    idx = None
                target_rev = rev or ((idx.get('revisions') or [None])[-1] if isinstance(idx, dict) else None)
                return jsonify(evaluate_library_formal_health(
                    work, v, lib, index=idx, revision=target_rev, nl_version=nl_ver,
                ))
            return jsonify(summarize_workspace_formal_health(work, nl_version=nl_ver))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/formal/checks')
    def api_formal_checks():
        from ai_lib_qor.application.formal_checks import list_formal_checks
        from ai_lib_qor.reporting.qor_views import build_formal_check_view
        vendor, library, _ = scope()
        name = (request.args.get('name') or '').strip() or None
        nl_ver = (request.args.get('nl_version') or '').strip() or None
        try:
            if name:
                return jsonify(build_formal_check_view(work, vendor, library, name))
            return jsonify({
                'vendor': vendor,
                'library': library,
                'nl_version': nl_ver,
                'checks': list_formal_checks(work, vendor, library, nl_version=nl_ver),
            })
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 404

    @app.get('/api/v1/formal/overview')
    def api_formal_overview():
        from ai_lib_qor.application.formal_catalog import build_formal_stage_overview
        nl_ver = (request.args.get('nl_version') or '').strip() or None
        return jsonify(build_formal_stage_overview(work, nl_version=nl_ver))

    @app.get('/api/v1/formal/assets')
    def api_formal_assets():
        from ai_lib_qor.application.formal_catalog import query_formal_assets
        nl_ver = (request.args.get('nl_version') or '').strip() or None
        try:
            limit = max(1, min(1000, int(request.args.get('limit') or '100')))
        except ValueError:
            limit = 100
        return jsonify(query_formal_assets(
            work,
            nl_version=nl_ver,
            q=(request.args.get('q') or '').strip(),
            vendor=(request.args.get('vendor') or '').strip(),
            library=(request.args.get('library') or '').strip(),
            view=(request.args.get('view') or '').strip(),
            corner=(request.args.get('corner') or '').strip(),
            macro=(request.args.get('macro') or '').strip(),
            limit=limit,
        ))

    @app.get('/api/v1/formal/library')
    def api_formal_library():
        from ai_lib_qor.application.formal_catalog import build_library_formal_workspace
        vendor, library, _ = scope()
        nl_ver = (request.args.get('nl_version') or '').strip() or None
        snap_id = (request.args.get('snapshot') or '').strip() or None
        base_id = (request.args.get('baseline') or '').strip() or None
        try:
            return jsonify(build_library_formal_workspace(
                work,
                vendor,
                library,
                nl_version=nl_ver,
                snapshot_id=snap_id,
                baseline_snapshot_id=base_id,
            ))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 404

    @app.post('/api/v1/formal/settings')
    def api_formal_settings():
        from ai_lib_qor.application.path_config import trust_raw_stat_for_formal, update_workspace_config
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({'error': '请求体必须为 JSON 对象'}), 400
        updates = {}
        if 'trust_raw_stat_for_formal' in payload:
            updates['trust_raw_stat_for_formal'] = bool(payload['trust_raw_stat_for_formal'])
        try:
            if updates:
                update_workspace_config(work, updates)
            return jsonify({'ok': True, 'trust_raw_stat_for_formal': trust_raw_stat_for_formal(work)})
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400
