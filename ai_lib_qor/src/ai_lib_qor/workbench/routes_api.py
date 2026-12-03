"""Stateless JSON API (/api/v1/*) and async background job endpoints (/api/v1/jobs/*)."""
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode

from flask import abort, jsonify, request, send_file, url_for

from ai_lib_qor.sources.layout import library_folder
from .jobs import JobConflictError
from .refresh_forms import refresh_form, run_refresh_form
from .view_paging import (
    build_library_members_snapshot,
    clamp_page,
    clamp_page_size,
    paginate_check_changes,
    paginate_check_files,
    paginate_library_members,
)


def register_api_routes(app, ctx):
    work = ctx['work']
    jobs = ctx['jobs']
    read_cache = ctx['read_cache']
    request_signature = ctx['request_signature']
    sidebar_signature = ctx['sidebar_signature']
    library_signature = ctx['library_signature']
    storage_cache = ctx['storage_cache']
    scope = ctx['scope']
    source_config = ctx['source_config']

    @app.get('/api/v1/libraries')
    def api_libraries_search():
        q = (request.args.get('q') or '').strip().lower()
        vendor_f = (request.args.get('vendor') or '').strip()
        ip_type_f = (request.args.get('ip_type') or '').strip()
        try:
            limit = max(1, min(200, int(request.args.get('limit') or '30')))
        except ValueError:
            limit = 30

        def _load_libs():
            cfg = ctx['source_config']() or {}
            libs_cfg = cfg.get('libraries') if isinstance(cfg.get('libraries'), dict) else {}
            out = []
            try:
                for f in sorted((work / 'libraries').glob('*/*')):
                    if f.is_dir() and not f.is_symlink() and not f.parent.is_symlink():
                        vname, lname = f.parent.name, f.name
                        v_cfg = libs_cfg.get(vname) if isinstance(libs_cfg.get(vname), dict) else {}
                        l_cfg = v_cfg.get(lname) if isinstance(v_cfg.get(lname), dict) else {}
                        out.append({
                            'vendor': vname,
                            'library': lname,
                            'ip_type': str(l_cfg.get('ip_type') or '').strip(),
                        })
            except OSError:
                pass
            return out

        all_libs = read_cache.get_or_compute('sidebar_all_libraries', _load_libs, sig=sidebar_signature())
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

    @app.get('/api/v1/view-pairing')
    def api_get_view_pairing():
        from ai_lib_qor.application.view_pairing import analyze_view_pairing
        vendor, library, _ = scope()
        business_ip = (request.args.get('ip') or request.args.get('business_ip') or '').strip() or None
        try:
            return jsonify(analyze_view_pairing(work, vendor, library, business_ip=business_ip, save_needs_review=False))
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/api/v1/view-pairing')
    def api_post_view_pairing():
        from ai_lib_qor.application.view_pairing import ViewPairingConflictError, analyze_view_pairing, upsert_view_pairing_rule
        body = request.get_json(silent=True) or {}
        vendor = str(body.get('vendor') or request.args.get('vendor') or '').strip()
        library = str(body.get('library') or request.args.get('library') or '').strip()
        if not vendor or not library:
            return jsonify({'error': '缺少 vendor 或 library 参数'}), 400
        action = str(body.get('action') or '').strip().lower()
        business_ip = str(body.get('business_ip') or body.get('ip') or '').strip() or None
        expected_fp = body.get('expected_fingerprint')
        actor = str(body.get('actor') or 'web_user').strip() or 'web_user'
        try:
            if action == 'sync_review':
                res = analyze_view_pairing(work, vendor, library, business_ip=business_ip, save_needs_review=True, actor=actor)
            else:
                res = upsert_view_pairing_rule(
                    work, vendor, library,
                    action=action,
                    liberty_selector=body.get('liberty'),
                    lef_selector=body.get('lef'),
                    pair_id=body.get('pair_id'),
                    business_ip=business_ip,
                    source=str(body.get('source') or 'manual'),
                    reason=str(body.get('reason') or ''),
                    expected_macros=body.get('expected_macros'),
                    expected_fingerprint=expected_fp,
                    actor=actor,
                )
            read_cache.invalidate()
            return jsonify(res)
        except ViewPairingConflictError as exc:
            return jsonify({'error': str(exc), 'code': 'FINGERPRINT_CONFLICT'}), 409
        except (OSError, ValueError) as exc:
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

    @app.get('/api/v1/scripts/files')
    def api_script_files():
        from ai_lib_qor.application.path_query import PathDataQuery, build_track_index_view
        vendor, library, folder = scope()
        req_revision = (request.args.get('revision') or '').strip()
        business_ip = (request.args.get('ip') or request.args.get('business_ip') or '').strip() or None
        try:
            lib_sig = library_signature(vendor, library)
            def _load_files():
                raw_idx = PathDataQuery(work).index(vendor, library)
                index = (
                    read_cache.get_or_compute(
                        ('lib_track_index', vendor, library, business_ip),
                        lambda: build_track_index_view(folder, vendor, library, raw_idx, business_ip)[0],
                        sig=lib_sig,
                    )
                    if business_ip
                    else raw_idx
                )
                revs = index.get('revisions') or []
                rev = req_revision or (revs[-1] if revs else '')
                if rev and rev not in revs:
                    raise ValueError('有效版本不存在')
                db_files, lef_files, lib_files = [], [], []
                for view_name, target_list in (('DB', db_files), ('LEF', lef_files), ('LIBERTY', lib_files)):
                    group = (index.get('views') or {}).get(view_name) or {}
                    for rel_path, row in group.items():
                        hit = next((e for e in (row.get('effective') or ()) if e.get('revision') == rev), None)
                        if hit is not None:
                            target_list.append({'path': rel_path, 'version': hit.get('version') or ''})
                    target_list.sort(key=lambda x: x['path'])
                return {
                    'vendor': vendor,
                    'library': library,
                    'business_ip': business_ip or '',
                    'revision': rev,
                    'db_files': db_files,
                    'lef_files': lef_files,
                    'lib_files': lib_files,
                }
            return jsonify(read_cache.get_or_compute(
                ('script_export_files', vendor, library, business_ip or '', req_revision),
                _load_files,
                sig=lib_sig,
            ))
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

    @app.get('/api/v1/formal/health')
    def api_formal_health():
        from ai_lib_qor.application.formal_health import evaluate_library_formal_health, summarize_workspace_formal_health
        from ai_lib_qor.application.path_query import PathDataQuery
        v = (request.args.get('vendor') or '').strip() or None
        lib = (request.args.get('library') or '').strip() or None
        nl_ver = (request.args.get('nl_version') or '').strip() or None
        rev = (request.args.get('revision') or '').strip() or None
        if bool(v) != bool(lib):
            return jsonify({'error': 'vendor 和 library 必须同时指定或同时省略'}), 400
        try:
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

    @app.get('/api/v1/config')
    def api_config_get():
        from ai_lib_qor.application.path_config import get_library_config_view, get_workspace_config_view
        v = (request.args.get('vendor') or '').strip() or None
        lib = (request.args.get('library') or '').strip() or None
        if bool(v) != bool(lib):
            return jsonify({'error': 'vendor 和 library 必须同时指定或同时省略'}), 400
        try:
            if v and lib:
                folder = library_folder(work, v, lib)
                if not folder.is_dir():
                    return jsonify({'error': f'库目录不存在: {v}/{lib}'}), 404
                return jsonify(get_library_config_view(work, v, lib))
            return jsonify(get_workspace_config_view(work))
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/api/v1/config')
    def api_config_update():
        from ai_lib_qor.application.path_config import update_library_config, update_workspace_config
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({'error': '请求体必须为 JSON 对象'}), 400
        v = str(payload.get('vendor') or '').strip() or None
        lib = str(payload.get('library') or '').strip() or None
        if bool(v) != bool(lib):
            return jsonify({'error': 'vendor 和 library 必须同时指定或同时省略'}), 400
        if 'updates' in payload and isinstance(payload['updates'], dict):
            updates = payload['updates']
        else:
            updates = {k: val for k, val in payload.items() if k not in ('vendor', 'library')}
        try:
            from ai_lib_qor.application.catalog_projection import invalidate_projection_freshness_cache, sync_library_projection
            if v and lib:
                folder = library_folder(work, v, lib)
                if not folder.is_dir():
                    return jsonify({'error': f'库目录不存在: {v}/{lib}'}), 404
                out = update_library_config(work, v, lib, updates)
                sync_library_projection(work, v, lib)
                read_cache.invalidate()
                return jsonify(out)
            out = update_workspace_config(work, updates)
            invalidate_projection_freshness_cache(work)
            read_cache.invalidate()
            return jsonify(out)
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/corner-table')
    def api_corner_table_get():
        from ai_lib_qor.application.path_config import load_corner_table_config
        try:
            return jsonify(load_corner_table_config(work))
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/api/v1/corner-table')
    def api_corner_table_post():
        from ai_lib_qor.application.path_config import save_corner_table_config
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({'error': '请求体必须为 JSON 对象'}), 400
        table = payload.get('table') if isinstance(payload.get('table'), dict) else payload
        try:
            out = save_corner_table_config(work, table)
            read_cache.invalidate()
            return jsonify(out)
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/api/v1/pvt-rc/test')
    def api_pvt_rc_test():
        from ai_lib_qor.application.path_config import _normalize_pvt_rc_custom_rules, effective_pvt_rc_custom_rules
        from ai_lib_qor.checks.plugins.pvt_inventory import parse_pvt_from_path

        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify({'error': '请求体必须为 JSON 对象'}), 400
        raw_samples = payload.get('filenames')
        if isinstance(raw_samples, str):
            samples = [ln.strip() for ln in raw_samples.splitlines() if ln.strip()]
        elif isinstance(raw_samples, list):
            samples = [str(x or '').strip() for x in raw_samples if str(x or '').strip()]
        else:
            samples = []
        if not samples:
            return jsonify({'error': '请至少输入 1 个 .lib 或 .db 文件名'}), 400
        try:
            if 'rules' in payload and payload['rules'] is not None:
                rules = _normalize_pvt_rc_custom_rules(payload['rules'])
            else:
                rules = effective_pvt_rc_custom_rules(work)
        except ValueError as exc:
            return jsonify({'error': str(exc)}), 400
        results = []
        for s in samples[:30]:
            view = 'DB' if s.lower().endswith(('.db', '.db.gz')) else 'LIBERTY'
            p = parse_pvt_from_path(s, view=view, custom_rules=rules)
            results.append({
                'filename': s,
                'process': p['process'],
                'voltage': p['voltage'],
                'temperature': p['temperature'],
                'rc_base': p['rc_base'],
                'cc_axis': p['cc_axis'],
                'temp_scaled': p['temp_scaled'],
                'rc_raw': p['rc_raw'],
                'rc_conflict': p['rc_conflict'],
                'rc': p['rc'],
                'models': p['models'],
            })
        return jsonify({'results': results})

    @app.get('/api/v1/pvt-inventory')
    def api_pvt_inventory_get():
        from ai_lib_qor.application.path_query import query_pvt_inventory
        vendor, library, _ = scope()
        business_ip = (request.args.get('ip') or request.args.get('business_ip') or '').strip() or None
        revision = (request.args.get('revision') or '').strip() or None
        try:
            data = query_pvt_inventory(work, vendor, library, revision=revision, business_ip=business_ip)
            rows = data.get('rows') or []
            proc = (request.args.get('proc') or '').strip()
            volt = (request.args.get('volt') or '').strip()
            temp = (request.args.get('temp') or '').strip()
            rc_base = (request.args.get('rc_base') or '').strip()
            cc_axis = (request.args.get('cc_axis') or '').strip()
            temp_scaled = (request.args.get('temp_scaled') or '').strip().upper()
            rc = (request.args.get('rc') or '').strip()
            model = (request.args.get('model') or '').strip()
            ctx_val = (request.args.get('ctx') or '').strip()
            pair = (request.args.get('pair') or '').strip()
            q = (request.args.get('q') or '').strip().lower()
            if any((proc, volt, temp, rc_base, cc_axis, temp_scaled, rc, model, ctx_val, pair, q)):
                filtered = []
                for r in rows:
                    if proc and r.get('process') != proc:
                        continue
                    if volt and r.get('voltage') != volt:
                        continue
                    if temp and r.get('temperature') != temp:
                        continue
                    if rc_base and (r.get('rc_base') or '未识别') != rc_base:
                        continue
                    if cc_axis and (r.get('cc_axis') or '未标注') != cc_axis:
                        continue
                    if temp_scaled in ('T', '1', 'true', 'yes') and not r.get('temp_scaled'):
                        continue
                    if temp_scaled in ('NON_T', '0', 'false', 'no') and r.get('temp_scaled'):
                        continue
                    if rc and (r.get('rc') or '未识别') != rc:
                        continue
                    if ctx_val and r.get('context') != ctx_val:
                        continue
                    if pair and r.get('pair_status') != pair:
                        continue
                    if model and model not in (r.get('models') or ()):
                        continue
                    if q:
                        hay = ' '.join([
                            r.get('stem') or '', r.get('lib_path') or '', r.get('db_path') or '',
                            r.get('process') or '', r.get('voltage') or '', r.get('temperature') or '',
                            r.get('rc') or '', r.get('rc_base') or '', r.get('cc_axis') or '',
                            r.get('rc_raw') or '', r.get('context') or '', ' '.join(r.get('models') or ()),
                        ]).lower()
                        if q not in hay:
                            continue
                    filtered.append(r)
            else:
                filtered = rows
            raw_ps = (request.args.get('page_size') or '').strip()
            raw_pg = (request.args.get('page') or '').strip()
            if raw_ps or raw_pg:
                ps = max(1, min(200, int(raw_ps or '60')))
                total_matched = len(filtered)
                pages = max(1, (total_matched + ps - 1) // ps)
                pg = max(1, min(pages, int(raw_pg or '1')))
                start = (pg - 1) * ps
                data = {
                    **data,
                    'rows': filtered[start:start + ps],
                    'total': len(rows),
                    'matched': total_matched,
                    'page': pg,
                    'pages': pages,
                    'page_size': ps,
                }
            else:
                data = {**data, 'rows': filtered, 'total': len(rows), 'matched': len(filtered)}
            return jsonify(data)
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400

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
        from ai_lib_qor.application.minimal_effective import _history, preview_update, restore_issues
        from ai_lib_qor.application.path_config import library_ip_config
        from ai_lib_qor.application.path_query import PathDataQuery, build_track_index_view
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
                revision = str(payload.get('revision') or '').strip()
                query = PathDataQuery(work)
                index = query.index(vendor, library)
                if business_ip:
                    index, _, _ = build_track_index_view(folder, vendor, library, index, business_ip)
                if not index['revisions'] or revision not in index['revisions']:
                    raise ValueError('有效版本不存在')
                parent = index['revisions'][-1]
                before = query.get_check_context(vendor, library, parent, business_ip=business_ip)['members']
                after = query.get_check_context(vendor, library, revision, business_ip=business_ip)['members']
                a = {(x['view'], x['path']): x for x in before}
                b = {(x['view'], x['path']): x for x in after}
                changes = [
                    {'view': v, 'path': p, 'before': a.get((v, p), {}).get('version'), 'after': b.get((v, p), {}).get('version')}
                    for v, p in sorted(a.keys() | b.keys())
                    if a.get((v, p), {}).get('version') != b.get((v, p), {}).get('version')
                ]
                target = next(row for _, _, row in _history(folder, library, business_ip=business_ip) if row['revision'] == revision)
                issues = restore_issues(work, vendor, library, target['views'])
                return jsonify({
                    'vendor': vendor,
                    'library': library,
                    'business_ip': business_ip,
                    'ip_type': ip_cfg.get('ip_type'),
                    'action': 'restore',
                    'revision': revision,
                    'parent': parent,
                    'changes': changes,
                    'issues': issues,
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

    @app.get('/api/v1/scripts/templates')
    def api_script_templates():
        from ai_lib_qor.reporting.eda_scripts import list_script_templates
        return jsonify({'templates': list_script_templates(work)})

    @app.get('/api/v1/scripts/export')
    def api_script_export():
        from ai_lib_qor.reporting.eda_scripts import render_eda_script
        vendor, library, _ = scope()
        revision = (request.args.get('revision') or '').strip() or None
        business_ip = (request.args.get('ip') or request.args.get('business_ip') or '').strip() or None
        template = (request.args.get('template') or 'pt_check').strip()
        output_dir = (request.args.get('output_dir') or '').strip() or None
        download = (request.args.get('download') or '').strip().lower() in ('1', 'true', 'yes')

        def _parse_sel(param_name: str, filter_flag: str) -> list[str] | None:
            raw_vals = [x.strip() for x in request.args.getlist(param_name) if x.strip()]
            if raw_vals:
                return raw_vals
            if (request.args.get(filter_flag) or '').strip() in ('1', 'true', 'yes'):
                return []
            return None

        selected_db = _parse_sel('db', 'filter_db')
        selected_lef = _parse_sel('lef', 'filter_lef')
        selected_lib = _parse_sel('lib', 'filter_lib')
        try:
            rendered = render_eda_script(
                work,
                vendor,
                library,
                revision,
                template=template,
                business_ip=business_ip,
                output_dir=output_dir,
                selected_db=selected_db,
                selected_lef=selected_lef,
                selected_lib=selected_lib,
            )
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400
        if download:
            return send_file(
                BytesIO(rendered['content'].encode('utf-8')),
                mimetype='text/plain; charset=utf-8',
                as_attachment=True,
                download_name=rendered['filename'],
            )
        return jsonify(rendered)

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
        vendor, library, _ = scope()
        if kind == 'formal':
            from ai_lib_qor.application.formal_checks import run_formal_check
            from ai_lib_qor.reporting.check_renderer import render_excel_from_formal_check
            nl_ver = (request.form.get('nl_version') or '').strip() or None
            snap_id = (request.form.get('snapshot_id') or '').strip() or None
            base_snap_id = (request.form.get('baseline_snapshot_id') or '').strip() or None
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
                refresh=bool(payload.get('refresh', True)),
                actor='web-organizer',
            )
            return jsonify(res)
        except (OSError, ValueError, TypeError) as exc:
            return jsonify({'error': str(exc)}), 400
