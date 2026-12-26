"""Workspace/library config, corner table, PVT/RC rules, view pairing, and EDA script APIs."""
from io import BytesIO

from flask import jsonify, request, send_file

from ai_lib_qor.sources.layout import library_folder


def register_config_api_routes(app, ctx):
    work = ctx['work']
    read_cache = ctx['read_cache']
    library_signature = ctx['library_signature']
    scope = ctx['scope']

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
            include_html = (request.args.get('include_html') or '').strip().lower() in ('1', 'true', 'yes')
            if include_html:
                from ai_lib_qor.reporting.fragment_env import render_fragment
                show_ctx = (request.args.get('show_ctx') or '').strip() == '1' or (
                    len((data.get('facets') or {}).get('contexts') or ()) > 1
                )
                data = {
                    **data,
                    'rows_html': render_fragment(
                        'fragments/pvt_inventory_rows.html',
                        rows=data.get('rows') or [],
                        show_ctx=show_ctx,
                        emit_filter_attrs=False,
                        offline_mode=False,
                        empty_message='当前筛选条件下无匹配 Corner。',
                    ),
                }
            return jsonify(data)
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
