"""POST action routes for refresh, checks, effective curation, and human acceptance."""
import json
from pathlib import Path
import re

from flask import redirect, render_template, request, session, url_for

from ai_lib_qor.versions.store import locked
from .refresh_forms import refresh_form, run_refresh_form


def register_action_routes(app, ctx):
    work = ctx['work']
    scope = ctx['scope']
    source_config = ctx['source_config']

    @app.post('/path/update', endpoint='update')
    @app.post('/path/refresh')
    def refresh_layer():
        settings = request.path == '/path/update'
        layer = 'all' if settings else (request.form.get('layer') or 'all').lower()
        vendor = request.form.get('vendor') or None
        library = request.form.get('library') or None
        business_ip = (request.form.get('ip') or request.form.get('business_ip') or '').strip() or None
        try:
            options = refresh_form(request.form, source_config(), settings=settings)
            if settings and request.form.get('save_only') == '1':
                from ai_lib_qor.application.path_config import load_path_config, save_path_config
                with locked(work):
                    save_path_config(work, {**load_path_config(work), **options}, already_locked=True)
                session['path_notice'] = {
                    'title': '工作区配置已保存',
                    'details': '目录路径、忽略视图、演进保留窗口与 Liberty 筛选策略已保存（未扫描外部目录，可按需手动同步）。',
                    'warnings': [],
                }
                return redirect(url_for('overview', view='config'))
            res = run_refresh_form(work, layer, request.form, options, vendor=vendor, library=library, actor='web')
            if settings and request.form.get('save_settings') == '1':
                from ai_lib_qor.application.path_config import load_path_config, save_path_config
                with locked(work):
                    save_path_config(work, {**load_path_config(work), **options}, already_locked=True)
            title = '更新完成' if settings else {
                'l1': '外部来源扫描完成', 'l2': '有效版本更新完成',
                'l3': '文件索引更新完成', 'all': '全部数据同步完成',
            }[layer]
            if res.get('effective_failed'):
                title = f"有效版本更新失败（{res['effective_failed']} 个库）"
            elif res.get('indexes_failed'):
                title = f"文件索引更新失败（{res['indexes_failed']} 个库）"
            elif res.get('status') == 'SKIPPED':
                title = '同步选项均已关闭'
            elif res['warnings']:
                title += '（有待处理）'
            stages = {r['layer']: r for r in ([res['l1'], res['l2'], res['l3']] if layer == 'all' else [res])}
            details = []
            for name, stage in stages.items():
                if stage.get('status') == 'SKIPPED':
                    stage_zh = {'L1': '外部来源扫描', 'L2': '有效版本更新', 'L3': '文件索引更新'}.get(name, name)
                    details.append(f'{stage_zh}已关闭')
                elif name == 'L1':
                    details.append(f"新增交付 {stage['delivery_created']} · 新增 Formal (NL) 快照 {stage['formal_created']}")
                elif name == 'L2':
                    details.append(f"首次建版 {stage['initialized']} · 新增有效版 {stage['effective_published']} · 待处理 {stage['effective_pending']} · 失败 {stage['effective_failed']}")
                else:
                    details.append(f"更新索引 {stage['indexes_updated']} · 跳过重建 {stage['indexes_skipped_rebuild']} · 失败 {stage['indexes_failed']}")
            session['path_notice'] = {'title': title, 'details': ' · '.join(details), 'warnings': res['warnings'][:8]}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            session['path_notice'] = {'title': '刷新未完成', 'details': str(exc), 'warnings': []}
        if vendor and library:
            params = {'vendor': vendor, 'library': library}
            if business_ip:
                params['ip'] = business_ip
            return redirect(url_for('library_page', **params))
        return redirect(url_for('overview'))

    @app.post('/path/partition')
    def partition_action():
        from ai_lib_qor.application.ip_partition import partition_library_ips
        vendor, library, _ = scope()
        business_ip = (request.form.get('ip') or request.form.get('business_ip') or '').strip() or None
        try:
            res = partition_library_ips(work, vendor, library)
            tracks = res.get('tracks') or {}
            nr = res.get('needs_review') or {}
            conflicts = nr.get('conflicts') or []
            unassigned = nr.get('unassigned') or []
            nr_count = len(conflicts) + len(unassigned)
            track_desc = ' · '.join(f'{k}({len(vs)})' for k, vs in tracks.items()) or '无已归类轨道'
            warnings = []
            if conflicts:
                warnings.append(f"多命中冲突 {len(conflicts)} 个版本：{', '.join(c['version'] for c in conflicts[:6])}")
            if unassigned:
                u_vers = [u['version'] if isinstance(u, dict) else str(u) for u in unassigned[:6]]
                warnings.append(f"未归类 {len(unassigned)} 个版本：{', '.join(u_vers)}")
            newly_raw = res.get('newly_assigned') or []
            if isinstance(newly_raw, list):
                newly_cnt = len({x.get('version') for x in newly_raw if isinstance(x, dict) and x.get('version')})
                mixed_new_cnt = len({x.get('version') for x in newly_raw if isinstance(x, dict) and x.get('stage') == 'file_level_mixed'})
            else:
                newly_cnt = int(newly_raw or 0)
                mixed_new_cnt = 0
            mixed_note = f'（含 {mixed_new_cnt} 个混装交付按文件拆轨）' if mixed_new_cnt else ''
            session['path_notice'] = {
                'title': '业务 IP 分轨完成' + (f'（待复核 {nr_count} 项）' if nr_count else ''),
                'details': f"已保留人工确认轨道，自动匹配 {newly_cnt} 个新版本{mixed_note}；轨道分布：{track_desc}",
                'warnings': warnings,
            }
        except (OSError, ValueError, KeyError, TypeError) as exc:
            session['path_notice'] = {'title': '分轨未完成', 'details': str(exc), 'warnings': []}
        params = {'vendor': vendor, 'library': library}
        if business_ip:
            params['ip'] = business_ip
        return redirect(url_for('library_page', **params))

    @app.post('/path/check')
    def check():
        from ai_lib_qor.application.minimal_checks import run_library, run_revision
        from ai_lib_qor.reporting.check_renderer import (
            render_excel_from_check,
            render_overall_excel_rows,
            render_timeline_excel_for_scope,
        )
        vendor, library, _ = scope()
        if request.form.get('kind') == 'formal':
            from ai_lib_qor.application.formal_checks import run_formal_check
            from ai_lib_qor.reporting.check_renderer import render_excel_from_formal_check
            nl_ver = (request.form.get('nl_version') or '').strip() or None
            snap_id = (request.form.get('snapshot_id') or '').strip() or None
            base_snap_id = (request.form.get('baseline_snapshot_id') or '').strip() or None
            business_ip = (request.form.get('ip') or request.form.get('business_ip') or '').strip() or None
            lazy_excel = request.form.get('lazy_excel') == '1'
            try:
                result = run_formal_check(
                    work,
                    vendor,
                    library,
                    nl_version=nl_ver,
                    snapshot_id=snap_id,
                    baseline_snapshot_id=base_snap_id,
                    business_ip=business_ip,
                    render=not lazy_excel,
                    single_renderer=render_excel_from_formal_check,
                )
                session['path_notice'] = {
                    'title': 'Formal (NL) 快照检查完成' if result['state'] == 'SUCCEEDED' else 'Formal (NL) 快照检查部分完成',
                    'details': (
                        '本次 Formal (NL) 检查与已保存结果一致，已直接复用既有报告。'
                        if result.get('reused')
                        else (
                            f"已完成 {result['nl_version']} ({result['snapshot_id']}) 跨快照对比体检（基线：{result['baseline_snapshot_id']}；独立于合成有效版本与签核）。"
                            if result.get('baseline_snapshot_id')
                            else f"已完成 {result['nl_version']} ({result['snapshot_id']}) 静态体检（独立于合成有效版本与签核）。"
                        )
                    ),
                    'warnings': [],
                }
                return redirect(url_for('formal_check_view_page', vendor=vendor, library=library, name=Path(result['check']).name))
            except (OSError, ValueError, KeyError, TypeError) as exc:
                session['path_notice'] = {'title': 'Formal (NL) 检查未完成', 'details': str(exc), 'warnings': []}
                return redirect(url_for('library_page', vendor=vendor, library=library, _anchor='checks-formal'))

        revision = request.form.get('revision', '')
        baseline = request.form.get('baseline') or None
        business_ip = (request.form.get('ip') or request.form.get('business_ip') or '').strip() or None
        lazy_excel = request.form.get('lazy_excel') == '1'
        update_timeline = request.form.get('update_timeline', '1') != '0'
        try:
            result = (
                run_library(work, vendor, library, business_ip=business_ip, rerun=request.form.get('rerun') == '1', render_single_excel=not lazy_excel, single_renderer=render_excel_from_check, overall_renderer=render_overall_excel_rows)
                if request.form.get('kind') == 'all'
                else run_revision(work, vendor, library, revision, baseline=baseline, business_ip=business_ip, render=not lazy_excel, single_renderer=render_excel_from_check)
            )
            timeline_path = None
            if update_timeline:
                try:
                    timeline_path = render_timeline_excel_for_scope(work, vendor, library, business_ip=business_ip)
                except (OSError, ValueError, KeyError, TypeError):
                    timeline_path = None
            aggregate = request.form.get('kind') == 'all' and request.form.get('rerun') != '1'
            excel_note = (
                '已产出本版明细 Excel 与增量更新后的演进时间线 Excel。'
                if (not lazy_excel and timeline_path)
                else ('已增量更新演进时间线 Excel，本版明细支持在线查看与按需导出。' if timeline_path else '报告已保存到本库，可在下方在线查看或按需导出 Excel。')
            )
            session['path_notice'] = {
                'title': ('汇总已生成' if aggregate else ('检查已完成' if result['state'] == 'SUCCEEDED' else '检查部分完成')),
                'details': (
                    '本次检查与已保存结果完全一致，已复用既有报告并刷新演进时间线。'
                    if result.get('reused')
                    else excel_note + ('尚未检查的版本在报告中标为「尚未检查」。' if aggregate else '')
                ),
                'warnings': [],
            }
            if request.form.get('kind') == 'all':
                return redirect(url_for('overall_view_page', vendor=vendor, library=library, name=Path(result['overall']).name))
            return redirect(url_for('check_view_page', vendor=vendor, library=library, name=Path(result['check']).name))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            session['path_notice'] = {'title': '检查未完成', 'details': str(exc), 'warnings': []}
        params = {'vendor': vendor, 'library': library, 'revision': revision}
        if baseline:
            params['baseline'] = baseline
        if business_ip:
            params['ip'] = business_ip
        return redirect(url_for('library_page', _anchor='checks', **params))

    @app.post('/path/facts')
    def facts():
        from ai_lib_qor.application.minimal_facts import build_facts
        vendor, library, _ = scope()
        view = request.form.get('view', '')
        path = request.form.get('path', '')
        revision = request.form.get('revision') or None
        version = request.form.get('version') or None
        try:
            result = build_facts(work, vendor, library, view, path, revision=revision, version=version)
            session['path_notice'] = {'title': '文件解析明细已生成', 'details': Path(result['path']).name, 'artifact': Path(result['path']).name, 'warnings': []}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            session['path_notice'] = {'title': '未能生成文件解析明细', 'details': str(exc), 'warnings': []}
        return redirect(url_for('index_page', vendor=vendor, library=library))

    @app.post('/path/effective/preview')
    def effective_preview():
        from ai_lib_qor.application.minimal_effective import preview_update
        from ai_lib_qor.application.path_config import library_ip_config
        vendor, library, folder = scope()
        action = request.form.get('action')
        business_ip = (request.form.get('ip') or request.form.get('business_ip') or '').strip() or None
        ip_cfg = library_ip_config(work, vendor, library)
        try:
            if action in ('set', 'remove', 'batch'):
                view = request.form.get('view', '')
                path = request.form.get('path', '')
                operations = {'set': [], 'remove': []}
                if action == 'set':
                    operations['set'].append({'view': view, 'path': path, 'version': request.form.get('version', '')})
                elif action == 'remove':
                    operations['remove'].append({'view': view, 'path': path})
                else:
                    selected = request.form.getlist('selection')
                    for key in request.form:
                        if re.fullmatch(r'selection_\d+', key):
                            values = request.form.getlist(key)
                            if len(values) != 1:
                                raise ValueError('每个文件只能选择一个操作')
                            if values[0]:
                                selected.append(values[0])
                    if not selected or len(selected) > 50 or sum(len(x.encode('utf-8')) for x in selected) > 2000:
                        raise ValueError('请选择 1 至 50 项，单次选择内容不超过 2000 字节')
                    for value in selected:
                        item = json.loads(value)
                        if not isinstance(item, dict):
                            raise ValueError('文件选择无效')
                        if item.get('action') == 'set' and set(item) == {'action', 'view', 'path', 'version'}:
                            operations['set'].append({k: item[k] for k in ('view', 'path', 'version')})
                        elif item.get('action') == 'remove' and set(item) == {'action', 'view', 'path'}:
                            operations['remove'].append({k: item[k] for k in ('view', 'path')})
                        else:
                            raise ValueError('文件选择无效')
                preview = preview_update(work, vendor, library, operations, business_ip=business_ip)
                draft = {
                    'vendor': vendor,
                    'library': library,
                    'business_ip': business_ip,
                    'ip_type': ip_cfg.get('ip_type'),
                    'action': action,
                    'operations': operations,
                    'parent': preview['parent'],
                }
                changes = preview['changes']
                issues = []
            elif action == 'restore':
                from ai_lib_qor.application.minimal_effective import preview_restore
                revision = request.form.get('revision', '')
                res_prev = preview_restore(work, vendor, library, revision, business_ip=business_ip)
                changes = res_prev['changes']
                issues = res_prev['issues']
                draft = {
                    'vendor': vendor,
                    'library': library,
                    'business_ip': business_ip,
                    'ip_type': ip_cfg.get('ip_type'),
                    'action': action,
                    'revision': revision,
                    'parent': res_prev['parent'],
                    'issues': issues,
                }
            else:
                raise ValueError('操作类型无效')
            session['effective_draft'] = draft
            return render_template('path_effective_preview.html', vendor=vendor, library=library, draft=draft, changes=changes, issues=issues, csrf=session['csrf'])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            session.pop('effective_draft', None)
            session['path_notice'] = {'title': '无法预览', 'details': str(exc), 'warnings': []}
            params = {'vendor': vendor, 'library': library}
            if business_ip:
                params['ip'] = business_ip
            return redirect(url_for('library_page', **params))

    @app.post('/path/effective/apply')
    def effective_apply():
        from ai_lib_qor.application.minimal_effective import apply_update, restore_revision
        vendor, library, _ = scope()
        draft = session.pop('effective_draft', None)
        business_ip = draft.get('business_ip') if isinstance(draft, dict) else None
        try:
            if not isinstance(draft, dict) or (draft.get('vendor'), draft.get('library')) != (vendor, library):
                raise ValueError('预览已失效，请重新选择')
            if draft['action'] == 'restore':
                result = restore_revision(
                    work, vendor, library, draft['revision'],
                    expected_parent=draft['parent'], actor='web',
                    expected_issues=draft['issues'], business_ip=business_ip,
                )
            else:
                result = apply_update(
                    work, vendor, library, draft['operations'],
                    expected_parent=draft['parent'], actor='web',
                    business_ip=business_ip,
                )
            state_map = {
                'PUBLISHED': '已发布',
                'PUBLISHED_INDEX_STALE': '已发布（索引待刷新）',
                'UNCHANGED': '无变化',
            }
            session['path_notice'] = {
                'title': '有效版本已处理',
                'details': state_map.get(result['state'], result['state']) + ' · ' + result['revision'] + (f' ({business_ip})' if business_ip else ''),
                'warnings': [result['index_error']] if result.get('index_error') else [],
            }
        except (OSError, ValueError, KeyError, TypeError) as exc:
            session['path_notice'] = {'title': '发布未完成', 'details': str(exc), 'warnings': []}
        params = {'vendor': vendor, 'library': library}
        if business_ip:
            params['ip'] = business_ip
        return redirect(url_for('library_page', **params))

    @app.post('/path/acceptance')
    def acceptance_action():
        from ai_lib_qor.application.path_acceptance import accept_revision, rollback_acceptance
        vendor, library, _ = scope()
        action = request.form.get('action', 'accept')
        revision = request.form.get('revision', '')
        reason = request.form.get('reason', '')
        business_ip = (request.form.get('ip') or request.form.get('business_ip') or '').strip() or None
        try:
            track_suffix = f'（轨道 {business_ip}）' if business_ip else ''
            if action == 'rollback':
                res = rollback_acceptance(work, vendor, library, revision, actor='web', reason=reason, business_ip=business_ip)
                session['path_notice'] = {'title': '版本签核已回退', 'details': f"已将签核版本回退至 {res['revision']}{track_suffix}（原签核：{res.get('previous_accepted') or '无'}）", 'warnings': []}
            else:
                res = accept_revision(work, vendor, library, revision, actor='web', reason=reason, business_ip=business_ip)
                session['path_notice'] = {'title': '已完成版本签核', 'details': f"已将 {res['revision']}{track_suffix} 设为当前签核版本（与最新有效版本独立维护）", 'warnings': []}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            session['path_notice'] = {'title': '签核未完成', 'details': str(exc), 'warnings': []}
        params = {'vendor': vendor, 'library': library, 'revision': revision}
        if business_ip:
            params['ip'] = business_ip
        return redirect(url_for('library_page', **params) + '#ops')

    @app.post('/path/unadopted/ignore')
    def unadopted_ignore_action():
        from ai_lib_qor.application.path_config import set_unadopted_ignored
        vendor, library, _ = scope()
        view = request.form.get('view', '')
        rel_path = request.form.get('path', '')
        ignored = request.form.get('ignored', '1') == '1'
        try:
            set_unadopted_ignored(work, vendor, library, view, rel_path, ignored=ignored)
            session['path_notice'] = {
                'title': '已忽略未纳入文件提醒' if ignored else '已恢复未纳入文件提醒',
                'details': f'{view}:{rel_path}（不影响有效版本文件清单）',
                'warnings': [],
            }
        except (OSError, ValueError, KeyError, TypeError) as exc:
            session['path_notice'] = {'title': '操作未完成', 'details': str(exc), 'warnings': []}
        return redirect(url_for('library_page', vendor=vendor, library=library))

    @app.post('/path/formal/check/stage')
    def run_formal_stage_check_action():
        from ai_lib_qor.application.formal_checks import run_formal_stage_checks
        from ai_lib_qor.reporting.check_renderer import render_excel_from_formal_check
        nl_ver = (request.form.get('nl_version') or '').strip() or None
        baseline_mode = (request.form.get('baseline_mode') or 'auto').strip()
        only_pending = (request.form.get('only_pending') or '1').strip().lower() not in ('0', 'false', 'no')
        try:
            res = run_formal_stage_checks(
                work,
                nl_version=nl_ver,
                baseline_mode=baseline_mode,
                only_pending=only_pending,
                render=False,
                single_renderer=render_excel_from_formal_check,
            )
            session['path_notice'] = {
                'title': f"Formal (NL) 阶段 {res.get('nl_version') or ''} {'增量' if only_pending else '全量'}体检完成",
                'details': (
                    f"共 {res['total_libraries']} 个正式库：实际体检 {res.get('checked', 0)} · "
                    f"跳过未变 {res.get('skipped_fresh', 0)} · 失败 {res['failed']} · 异常 {res['errors']}。"
                ),
                'warnings': [],
            }
            return redirect(url_for('formal_portal_page', nl_version=res.get('nl_version')))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            session['path_notice'] = {'title': 'Formal 阶段批量体检未完成', 'details': str(exc), 'warnings': []}
            return redirect(url_for('formal_portal_page', nl_version=nl_ver))
