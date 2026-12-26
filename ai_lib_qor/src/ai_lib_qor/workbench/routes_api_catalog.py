"""Workspace catalog, overview, activity, storage, and library search APIs."""

from flask import jsonify, request



def register_catalog_api_routes(app, ctx):
    work = ctx['work']
    read_cache = ctx['read_cache']
    request_signature = ctx['request_signature']
    sidebar_signature = ctx['sidebar_signature']
    storage_cache = ctx['storage_cache']

    @app.get('/api/v1/libraries')
    def api_libraries_search():
        q = (request.args.get('q') or '').strip().lower()
        vendor_f = (request.args.get('vendor') or '').strip()
        ip_type_f = (request.args.get('ip_type') or '').strip()
        try:
            limit = max(1, min(200, int(request.args.get('limit') or '30')))
        except ValueError:
            limit = 30

        all_libs = read_cache.get_or_compute('sidebar_all_libraries', ctx['load_libraries'], sig=sidebar_signature())
        matched = []
        for x in all_libs:
            if vendor_f and x['vendor'] != vendor_f:
                continue
            if ip_type_f and (x.get('ip_type') or '') != ip_type_f:
                continue
            if q and q not in f"{x['vendor']} {x['library']} {x.get('ip_type') or ''}".lower():
                continue
            matched.append(x)
        return jsonify({
            'total': len(all_libs),
            'matched': len(matched),
            'vendor': vendor_f,
            'ip_type': ip_type_f,
            'items': matched[:limit],
        })

    @app.get('/api/v1/overview')
    def api_overview():
        from ai_lib_qor.application.path_refresh import refresh_status
        from ai_lib_qor.application.path_storage import storage_stats
        refresh = read_cache.get_or_compute(
            'api_overview',
            lambda: refresh_status(work, limit=10),
            sig=request_signature(),
        )
        return jsonify({'refresh': refresh, 'storage': storage_stats(work, cache=storage_cache)})

    @app.get('/api/v1/activity')
    def api_activity():
        from ai_lib_qor.application.path_query import workspace_activity_and_readiness
        from ai_lib_qor.application.path_refresh import refresh_status
        raw_days = (request.args.get('days') or '7').strip().lower()
        if raw_days == 'all':
            days = None
        else:
            try:
                days = int(raw_days)
            except ValueError:
                return jsonify({'error': 'days 必须是正整数或 all'}), 400
        raw_basis = (request.args.get('basis') or 'archived').strip().lower()
        if raw_basis not in ('delivery', 'archived'):
            return jsonify({'error': "basis 必须是 'delivery' 或 'archived'"}), 400
        try:
            import time
            time_bucket = int(time.time() // 60)
            return jsonify(read_cache.get_or_compute(
                ('api_activity', days, raw_basis, time_bucket),
                lambda: workspace_activity_and_readiness(
                    work, days=days, time_basis=raw_basis, refresh_info=refresh_status(work, limit=5),
                ),
                sig=request_signature(),
            ))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/storage')
    def api_storage():
        from ai_lib_qor.application.path_storage import storage_stats
        v = request.args.get('vendor') or None
        lib = request.args.get('library') or None
        try:
            return jsonify(storage_stats(work, vendor=v, library=lib, cache=storage_cache))
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/catalog/summary')
    def api_catalog_summary():
        from ai_lib_qor.application.catalog_projection import catalog_web_fresh_ttl, query_catalog_summary
        try:
            return jsonify(query_catalog_summary(work, fresh_ttl_s=catalog_web_fresh_ttl()))
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/catalog/checks')
    def api_catalog_checks():
        from ai_lib_qor.application.catalog_projection import catalog_web_fresh_ttl, query_catalog_checks
        try:
            limit = int(request.args.get('limit') or '100')
            offset = int(request.args.get('offset') or '0')
        except ValueError:
            return jsonify({'error': 'limit 与 offset 必须为整数'}), 400
        inc_corrupt = (request.args.get('include_corrupt') or '1').strip().lower() not in ('0', 'false', 'no')
        bip_raw = request.args.get('ip') if 'ip' in request.args else request.args.get('business_ip')
        try:
            return jsonify(query_catalog_checks(
                work,
                vendor=(request.args.get('vendor') or '').strip() or None,
                library=(request.args.get('library') or '').strip() or None,
                business_ip=bip_raw.strip() if isinstance(bip_raw, str) and bip_raw.strip() else None,
                quality=(request.args.get('quality') or '').strip() or None,
                ip_type=(request.args.get('ip_type') or '').strip() or None,
                q=(request.args.get('q') or '').strip() or None,
                include_corrupt=inc_corrupt,
                limit=limit,
                offset=offset,
                fresh_ttl_s=catalog_web_fresh_ttl(),
            ))
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/catalog/check-items')
    def api_catalog_check_items():
        from ai_lib_qor.application.catalog_projection import catalog_web_fresh_ttl, query_catalog_check_items
        try:
            limit = int(request.args.get('limit') or '100')
            offset = int(request.args.get('offset') or '0')
        except ValueError:
            return jsonify({'error': 'limit 与 offset 必须为整数'}), 400
        latest_only = (request.args.get('latest_only') or '1').strip().lower() not in ('0', 'false', 'no')
        bip_raw = request.args.get('ip') if 'ip' in request.args else request.args.get('business_ip')
        try:
            return jsonify(query_catalog_check_items(
                work,
                check_id=(request.args.get('check_id') or '').strip() or None,
                result=(request.args.get('result') or '').strip() or None,
                vendor=(request.args.get('vendor') or '').strip() or None,
                library=(request.args.get('library') or '').strip() or None,
                business_ip=bip_raw.strip() if isinstance(bip_raw, str) and bip_raw.strip() else None,
                latest_only=latest_only,
                q=(request.args.get('q') or '').strip() or None,
                limit=limit,
                offset=offset,
                fresh_ttl_s=catalog_web_fresh_ttl(),
            ))
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/catalog/changes')
    def api_catalog_changes():
        from ai_lib_qor.application.catalog_projection import catalog_web_fresh_ttl, query_catalog_object_changes
        try:
            limit = int(request.args.get('limit') or '100')
            offset = int(request.args.get('offset') or '0')
        except ValueError:
            return jsonify({'error': 'limit 与 offset 必须为整数'}), 400
        latest_only = (request.args.get('latest_only') or '1').strip().lower() not in ('0', 'false', 'no')
        bip_raw = request.args.get('ip') if 'ip' in request.args else request.args.get('business_ip')
        try:
            return jsonify(query_catalog_object_changes(
                work,
                object_name=(request.args.get('object_name') or request.args.get('q') or '').strip() or None,
                change_kind=(request.args.get('change_kind') or '').strip() or None,
                view=(request.args.get('view') or '').strip() or None,
                vendor=(request.args.get('vendor') or '').strip() or None,
                library=(request.args.get('library') or '').strip() or None,
                business_ip=bip_raw.strip() if isinstance(bip_raw, str) and bip_raw.strip() else None,
                latest_only=latest_only,
                limit=limit,
                offset=offset,
                fresh_ttl_s=catalog_web_fresh_ttl(),
            ))
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/catalog/objects')
    def api_catalog_objects():
        from ai_lib_qor.application.catalog_projection import catalog_web_fresh_ttl, query_catalog_objects
        try:
            limit = int(request.args.get('limit') or '100')
            offset = int(request.args.get('offset') or '0')
        except ValueError:
            return jsonify({'error': 'limit 与 offset 必须为整数'}), 400
        latest_only = (request.args.get('latest_only') or '1').strip().lower() not in ('0', 'false', 'no')
        bip_raw = request.args.get('ip') if 'ip' in request.args else request.args.get('business_ip')
        try:
            return jsonify(query_catalog_objects(
                work,
                q=(request.args.get('q') or '').strip() or None,
                object_type=(request.args.get('object_type') or '').strip() or None,
                view=(request.args.get('view') or '').strip() or None,
                vendor=(request.args.get('vendor') or '').strip() or None,
                library=(request.args.get('library') or '').strip() or None,
                business_ip=bip_raw.strip() if isinstance(bip_raw, str) and bip_raw.strip() else None,
                latest_only=latest_only,
                limit=limit,
                offset=offset,
                fresh_ttl_s=catalog_web_fresh_ttl(),
            ))
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/catalog/corners')
    def api_catalog_corners():
        from ai_lib_qor.application.catalog_projection import catalog_web_fresh_ttl, query_catalog_corners
        try:
            limit = int(request.args.get('limit') or '100')
            offset = int(request.args.get('offset') or '0')
        except ValueError:
            return jsonify({'error': 'limit 与 offset 必须为整数'}), 400
        latest_only = (request.args.get('latest_only') or '1').strip().lower() not in ('0', 'false', 'no')
        bip_raw = request.args.get('ip') if 'ip' in request.args else request.args.get('business_ip')
        try:
            return jsonify(query_catalog_corners(
                work,
                q=(request.args.get('q') or '').strip() or None,
                view=(request.args.get('view') or '').strip() or None,
                vendor=(request.args.get('vendor') or '').strip() or None,
                library=(request.args.get('library') or '').strip() or None,
                business_ip=bip_raw.strip() if isinstance(bip_raw, str) and bip_raw.strip() else None,
                latest_only=latest_only,
                limit=limit,
                offset=offset,
                fresh_ttl_s=catalog_web_fresh_ttl(),
            ))
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/api/v1/catalog/rebuild')
    def api_catalog_rebuild():
        from ai_lib_qor.application.catalog_projection import rebuild_catalog
        try:
            res = rebuild_catalog(work)
            read_cache.invalidate()
            return jsonify(res)
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400
