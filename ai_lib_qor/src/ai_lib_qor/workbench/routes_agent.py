"""Workbench Flask HTTP/SSE adapter for the headless `ai_lib_qor.agent` layer.

Lives in `workbench/` (Layer 7) so `agent/` (Layer 6) remains 100% Flask-free.
"""
from __future__ import annotations

import json
from flask import Response, jsonify, request, stream_with_context


def register_agent_routes(app, ctx):
    work = ctx['work']
    read_cache = ctx['read_cache']
    jobs = ctx['jobs']

    @app.get('/api/v1/agent/status')
    def api_agent_status():
        from ai_lib_qor.agent import TOOL_SCHEMAS, agent_status, list_playbooks, session_retention_limit
        return jsonify({
            'agent': agent_status(work),
            'retention_limit': session_retention_limit(work),
            'playbooks': list_playbooks(work),
            'tools': [
                {'name': t['name'], 'level': t['level'], 'description': t['description']}
                for t in TOOL_SCHEMAS
            ],
        })

    @app.post('/api/v1/agent/config')
    def api_agent_config_save():
        from ai_lib_qor.agent import save_agent_config
        body = request.get_json(silent=True) or {}
        try:
            status = save_agent_config(work, body)
            return jsonify({'status': 'SAVED', 'agent': status})
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/agent/sessions')
    def api_agent_sessions_list():
        from ai_lib_qor.agent import list_sessions
        vendor = (request.args.get('vendor') or '').strip() or None
        library = (request.args.get('library') or '').strip() or None
        business_ip = (request.args.get('ip') or request.args.get('business_ip') or '').strip() or None
        try:
            return jsonify(list_sessions(work, vendor, library, business_ip=business_ip))
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/agent/sessions/<session_id>')
    def api_agent_session_detail(session_id: str):
        from ai_lib_qor.agent import load_session
        vendor = (request.args.get('vendor') or '').strip() or None
        library = (request.args.get('library') or '').strip() or None
        try:
            data = load_session(work, session_id, vendor, library)
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400
        if data is None:
            return jsonify({'error': '未找到对应会话记录'}), 404
        return jsonify(data)

    @app.post('/api/v1/agent/sessions/delete')
    def api_agent_session_delete():
        from ai_lib_qor.agent import delete_session
        body = request.get_json(silent=True) or {}
        sid = str(body.get('session_id') or '').strip()
        vendor = str(body.get('vendor') or '').strip() or None
        library = str(body.get('library') or '').strip() or None
        if not sid:
            return jsonify({'error': '缺少 session_id'}), 400
        try:
            deleted = delete_session(work, sid, vendor, library)
            return jsonify({'deleted': deleted, 'session_id': sid})
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.get('/api/v1/agent/review-notes')
    def api_agent_review_notes_list():
        from ai_lib_qor.agent import list_review_notes
        vendor = (request.args.get('vendor') or '').strip()
        library = (request.args.get('library') or '').strip()
        if not vendor or not library:
            return jsonify({'error': '缺少 vendor 或 library 参数'}), 400
        revision = (request.args.get('revision') or '').strip() or None
        check_name = (request.args.get('check_name') or '').strip() or None
        business_ip = (request.args.get('ip') or request.args.get('business_ip') or '').strip() or None
        try:
            notes = list_review_notes(
                work, vendor, library,
                revision=revision,
                check_name=check_name,
                business_ip=business_ip,
            )
            return jsonify({'vendor': vendor, 'library': library, 'count': len(notes), 'notes': notes})
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/api/v1/agent/review-notes')
    def api_agent_review_notes_create():
        from ai_lib_qor.agent import save_review_note
        body = request.get_json(silent=True) or {}
        vendor = str(body.get('vendor') or '').strip()
        library = str(body.get('library') or '').strip()
        if not vendor or not library:
            return jsonify({'error': '缺少 vendor 或 library 参数'}), 400
        try:
            note = save_review_note(
                work, vendor, library,
                title=str(body.get('title') or ''),
                content_md=str(body.get('content_md') or ''),
                revision=str(body.get('revision') or '').strip() or None,
                check_name=str(body.get('check_name') or '').strip() or None,
                business_ip=str(body.get('business_ip') or body.get('ip') or '').strip() or None,
                playbook=str(body.get('playbook') or '').strip() or None,
                verdict_tag=str(body.get('verdict_tag') or 'INFO'),
                evidence_refs=body.get('evidence_refs') if isinstance(body.get('evidence_refs'), list) else [],
                source_session_id=str(body.get('source_session_id') or '').strip() or None,
                saved_by=str(body.get('saved_by') or 'engineer'),
            )
            read_cache.invalidate()
            return jsonify({'status': 'SAVED', 'note': note})
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/api/v1/agent/offline-pack')
    def api_agent_offline_pack():
        from ai_lib_qor.agent import build_offline_context_pack
        body = request.get_json(silent=True) or {}
        vendor = str(body.get('vendor') or '').strip()
        library = str(body.get('library') or '').strip()
        if not vendor or not library:
            return jsonify({'error': '缺少 vendor 或 library 参数'}), 400
        try:
            pack = build_offline_context_pack(
                work,
                vendor,
                library,
                revision=(str(body.get('revision') or '').strip() or None),
                business_ip=(str(body.get('business_ip') or body.get('ip') or '').strip() or None),
                playbook=str(body.get('playbook') or 'release-signoff-review').strip(),
                question=str(body.get('question') or ''),
            )
            return jsonify(pack)
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/api/v1/agent/proposals/preview')
    def api_agent_proposal_preview():
        from ai_lib_qor.agent import preview_proposal
        body = request.get_json(silent=True) or {}
        proposal = body.get('proposal') if isinstance(body.get('proposal'), dict) else body
        try:
            return jsonify(preview_proposal(work, proposal))
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

    @app.post('/api/v1/agent/proposals/apply')
    def api_agent_proposal_apply():
        from ai_lib_qor.agent import ProposalConflictError, apply_proposal
        body = request.get_json(silent=True) or {}
        proposal = body.get('proposal') if isinstance(body.get('proposal'), dict) else body
        confirmed = bool(body.get('confirmed', False))
        run_recheck = bool(body.get('run_recheck', False))
        recheck_revision = str(body.get('revision') or '').strip() or None
        actor = str(body.get('actor') or 'web_user').strip() or 'web_user'
        try:
            res = apply_proposal(work, proposal, actor=actor, confirmed=confirmed)
            read_cache.invalidate()
        except ProposalConflictError as exc:
            return jsonify({'error': str(exc), 'code': 'FINGERPRINT_CONFLICT'}), 409
        except (OSError, ValueError) as exc:
            return jsonify({'error': str(exc)}), 400

        # Controlled built-in Python recheck via JobManager (NEVER executes external EDA tools)
        if (
            run_recheck
            and res.get('status') == 'APPLIED'
            and res.get('target_kind') in ('view_pairing', 'library_config', 'corner_acceptance')
        ):
            v = res['vendor']
            lib = res['library']
            bip = proposal.get('business_ip') if isinstance(proposal, dict) else None
            try:
                from ai_lib_qor.application.minimal_checks import run_revision
                from ai_lib_qor.application.path_query import PathDataQuery, build_track_index_view
                from ai_lib_qor.sources.layout import library_folder
                rev = recheck_revision
                if not rev:
                    idx = PathDataQuery(work).index(v, lib)
                    if bip:
                        idx, _, _ = build_track_index_view(library_folder(work, v, lib), v, lib, idx, bip)
                    revs = idx.get('revisions') or []
                    rev = revs[-1] if revs else None
                if rev:
                    def _run_recheck_job(progress_cb, cancel_event):
                        return run_revision(
                            work, v, lib, rev,
                            business_ip=bip,
                            progress_cb=progress_cb,
                            cancel_event=cancel_event,
                        )
                    scope_key = f'check:{v}/{lib}:{bip or ""}:{rev}'
                    label = f'提案落盘重查 {v}/{lib}' + (f' ({bip})' if bip else '') + f' {rev}'
                    job = jobs.submit('check_revision', label, _run_recheck_job, scope_key=scope_key)
                    res['recheck_job'] = {'job_id': job['job_id'], 'status': job['status'], 'revision': rev}
            except Exception as exc:
                res['recheck_error'] = str(exc)

        return jsonify(res)

    @app.post('/api/v1/agent/chat')
    def api_agent_chat_sse():
        """POST SSE streaming chat endpoint (non-blocking, independent of JobManager, persisted per library)."""
        from ai_lib_qor.agent.runtime import stream_agent_chat
        from ai_lib_qor.agent.sessions import append_session_turn
        body = request.get_json(silent=True) or {}
        message = str(body.get('message') or '').strip()
        if not message:
            return jsonify({'error': '请输入问题内容'}), 400
        context = body.get('context') if isinstance(body.get('context'), dict) else {}
        history = body.get('history') if isinstance(body.get('history'), list) else []
        playbook = str(body.get('playbook') or 'release-signoff-review').strip()
        session_id = str(body.get('session_id') or '').strip() or None
        persist = bool(body.get('persist', True))

        def _sse_stream():
            text_parts: list[str] = []
            tool_calls_log: list[dict] = []
            proposals_log: list[dict] = []
            evidence_acc: list[str] = []
            try:
                for event in stream_agent_chat(
                    work,
                    message=message,
                    context=context,
                    history=history,
                    playbook=playbook,
                ):
                    ev_type = str(event.get('event') or 'message')
                    if ev_type == 'delta' and event.get('text'):
                        text_parts.append(str(event['text']))
                    elif ev_type == 'tool_call':
                        tool_calls_log.append({'tool': event.get('tool'), 'args': event.get('args')})
                    elif ev_type == 'proposal':
                        proposals_log.append({'proposal': event.get('proposal'), 'preview': event.get('preview')})
                    elif ev_type == 'done':
                        evidence_acc.extend(event.get('evidence_refs') or ())
                        if persist:
                            try:
                                saved_sess = append_session_turn(
                                    work,
                                    session_id=session_id,
                                    vendor=str(context.get('vendor') or '').strip() or None,
                                    library=str(context.get('library') or '').strip() or None,
                                    business_ip=str(context.get('business_ip') or '').strip() or None,
                                    revision=str(context.get('revision') or '').strip() or None,
                                    check_name=str(context.get('check_name') or '').strip() or None,
                                    playbook=playbook,
                                    user_message=message,
                                    assistant_message=''.join(text_parts),
                                    tool_calls=tool_calls_log,
                                    evidence_refs=evidence_acc,
                                    proposals=proposals_log,
                                )
                                event = {
                                    **event,
                                    'session_id': saved_sess['session_id'],
                                    'retention_limit': saved_sess['retention_limit'],
                                }
                            except (OSError, ValueError):
                                pass
                    data_str = json.dumps(event, ensure_ascii=False, separators=(',', ':'))
                    yield f'event: {ev_type}\ndata: {data_str}\n\n'
            except Exception as exc:  # pragma: no cover - defensive SSE error boundary
                err_str = json.dumps({'event': 'error', 'error': str(exc)}, ensure_ascii=False)
                yield f'event: error\ndata: {err_str}\n\n'

        return Response(
            stream_with_context(_sse_stream()),
            mimetype='text/event-stream',
            headers={
                'Cache-Control': 'no-cache',
                'X-Accel-Buffering': 'no',
            },
        )
