"""Library detail hub route (Members, Check Hub, Formal NL, Delivery Sequence & Sign-off)."""
from pathlib import Path

from flask import abort, render_template, request

from ai_lib_qor.application.path_acceptance import acceptance_status, report_cache_is_current
from ai_lib_qor.application.path_config import liberty_parse_filter, select_liberty_files, skip_parse_views
from ai_lib_qor.application.path_query import (
    format_bytes as _fmt_bytes,
    latest_check_for_scope,
    query_json_inventory,
    source_verification_note as _source_verification_note,
    unadopted_new_files,
)
from ai_lib_qor.application.path_storage import storage_stats
from .routes_pages_helpers import _resolve_library_track
from .view_paging import build_library_members_snapshot, clamp_page, clamp_page_size, paginate_library_members


def register_library_routes(app, ctx):
    work = ctx['work']
    read_cache = ctx['read_cache']
    request_signature = ctx['request_signature']
    library_signature = ctx['library_signature']
    storage_cache = ctx['storage_cache']
    scope = ctx['scope']
    index_state = ctx['index_state']
    source_config = ctx['source_config']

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
        evolution_matrix = None
        if index and index.get('revisions') and (business_ip or not track_info['is_multi_track']):
            try:
                timeline_model = read_cache.get_or_compute(
                    ('timeline_model', vendor, library, business_ip),
                    lambda: build_timeline_model(work, vendor, library, business_ip=business_ip, raw_index=index),
                    sig=lib_sig,
                )
            except (OSError, ValueError, TypeError):
                timeline_model = None
            if timeline_model:
                try:
                    from ai_lib_qor.reporting.evolution_matrix import build_evolution_matrix
                    evolution_matrix = read_cache.get_or_compute(
                        ('evolution_matrix', vendor, library, business_ip),
                        lambda: build_evolution_matrix(
                            work,
                            vendor,
                            library,
                            business_ip=business_ip,
                            raw_index=index,
                            timeline_model=timeline_model,
                            max_rows=30,
                        ),
                        sig=lib_sig,
                    )
                except (OSError, ValueError, TypeError):
                    evolution_matrix = None
        check_policy_summary = None
        script_export_ctx = None
        if index and revision:
            try:
                from ai_lib_qor.application.path_config import effective_check_plugins, effective_plugin_params
                from ai_lib_qor.checks.path_plugins import list_path_plugins, run_plugin_preflights
                from ai_lib_qor.reporting.eda_scripts import list_script_templates

                eff_ip_type = (track_info or {}).get('ip_type')
                raw_plugins = list_path_plugins()
                eff_plugins = effective_check_plugins(work, vendor, library, ip_type=eff_ip_type)
                enabled_set = {p['name'] for p in raw_plugins} if eff_plugins is None else set(eff_plugins)
                all_plugins = []
                for pmeta in raw_plugins:
                    all_plugins.append({**pmeta, 'enabled': pmeta['name'] in enabled_set})
                plugin_params = effective_plugin_params(work, vendor, library, ip_type=eff_ip_type)
                preflights = run_plugin_preflights(
                    work,
                    vendor,
                    library,
                    business_ip,
                    members,
                    ip_type=eff_ip_type,
                    enabled_set=enabled_set,
                    plugin_params=plugin_params,
                )
                corner_pf = preflights.get('corner_preview') or {}
                check_policy_summary = {
                    'plugins': all_plugins,
                    'enabled_count': sum(1 for x in all_plugins if x['enabled']),
                    'total_count': len(all_plugins),
                    'preflights': preflights,
                    'corner_preview': corner_pf.get('data'),
                    'corner_enabled': bool(corner_pf.get('enabled', False)),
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
            evolution_matrix=evolution_matrix,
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
