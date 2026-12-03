"""Workspace-shared JSONL session persistence for the QoR Review Advisor with configurable retention.

Storage layout:
- Per-library sessions: `work/libraries/<vendor>/<library>/agent_sessions/<session_id>.jsonl`
- Workspace-level sessions (no library context): `work/agent_sessions/<session_id>.jsonl`

Invariants:
- Shared across all users of the workspace; strictly isolated from authoritative `log/review_notes.jsonl`
  and `log/decision_events.jsonl`.
- Retention limit defaults to `workbench.agent_session_retention` (20 sessions per scope, configurable 1..200).
- Pruning old sessions NEVER deletes saved Review Notes or decision audit logs.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any
import uuid

from ai_lib_qor.application.path_config import (
    DEFAULT_AGENT_SESSION_RETENTION,
    workbench_runtime_settings,
)
from ai_lib_qor.sources.layout import library_folder
from ai_lib_qor.sources.timestamps import utc_text

_SAFE_SESSION_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]{3,79}\Z')


def session_retention_limit(work: str | Path) -> int:
    """Resolve configured per-scope retention limit (default 20)."""
    try:
        return int(workbench_runtime_settings(work).get('agent_session_retention') or DEFAULT_AGENT_SESSION_RETENTION)
    except (OSError, ValueError, TypeError):
        return DEFAULT_AGENT_SESSION_RETENTION


def _sessions_dir(work: str | Path, vendor: str | None = None, library: str | None = None, *, create: bool = False) -> Path:
    work_path = Path(work)
    if vendor and library:
        folder = library_folder(work_path, vendor, library)
        if not folder.is_dir():
            raise ValueError(f'库目录不存在: {vendor}/{library}')
        sdir = folder / 'agent_sessions'
    else:
        sdir = work_path / 'agent_sessions'
    if sdir.is_symlink():
        raise ValueError('agent_sessions 目录不能为符号链接')
    if create:
        sdir.mkdir(parents=True, exist_ok=True)
    return sdir


def _validate_session_id(session_id: str) -> str:
    sid = str(session_id or '').strip()
    if not _SAFE_SESSION_ID_RE.match(sid):
        raise ValueError(f'无效的 session_id: {session_id}')
    return sid


def _read_session_file(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    if path.is_symlink() or not path.is_file():
        return None
    meta: dict[str, Any] | None = None
    turns: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding='utf-8').splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            if not isinstance(obj, dict):
                continue
            if obj.get('type') == 'session_meta':
                meta = obj
            elif obj.get('type') == 'turn':
                turns.append(obj)
    except (OSError, ValueError):
        return None
    if meta is None:
        return None
    return meta, turns


def _write_session_file(path: Path, meta: dict[str, Any], turns: list[dict[str, Any]]) -> None:
    if path.is_symlink():
        raise ValueError('会话文件不能为符号链接')
    tmp = path.with_suffix('.jsonl.tmp')
    if tmp.is_symlink():
        raise ValueError('临时会话文件不能为符号链接')
    lines = [json.dumps(meta, ensure_ascii=False, separators=(',', ':'))]
    for t in turns:
        lines.append(json.dumps(t, ensure_ascii=False, separators=(',', ':')))
    tmp.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    os.replace(tmp, path)


def _prune_old_sessions(sdir: Path, retention: int) -> int:
    if not sdir.is_dir():
        return 0
    rows: list[tuple[str, int, Path]] = []
    for p in sdir.glob('*.jsonl'):
        if p.is_symlink() or not p.is_file():
            continue
        parsed = _read_session_file(p)
        if parsed is None:
            continue
        meta, _ = parsed
        try:
            mtime_ns = p.stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
        rows.append((str(meta.get('updated_at') or ''), mtime_ns, p))
    rows.sort(key=lambda x: (x[0], x[1]), reverse=True)
    pruned = 0
    for _, _, old_path in rows[max(1, int(retention)):]:
        try:
            old_path.unlink(missing_ok=True)
            pruned += 1
        except OSError:
            pass
    return pruned


def list_sessions(
    work: str | Path,
    vendor: str | None = None,
    library: str | None = None,
    *,
    business_ip: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """List saved shared sessions for a library (or workspace) ordered newest first."""
    retention = session_retention_limit(work)
    sdir = _sessions_dir(work, vendor, library, create=False)
    items: list[dict[str, Any]] = []
    if sdir.is_dir():
        for p in sdir.glob('*.jsonl'):
            parsed = _read_session_file(p)
            if parsed is None:
                continue
            meta, turns = parsed
            if business_ip and meta.get('business_ip') and meta.get('business_ip') != business_ip:
                continue
            items.append({
                'session_id': meta.get('session_id') or p.stem,
                'vendor': meta.get('vendor') or '',
                'library': meta.get('library') or '',
                'business_ip': meta.get('business_ip') or '',
                'revision': meta.get('revision') or '',
                'check_name': meta.get('check_name') or '',
                'playbook': meta.get('playbook') or 'release-signoff-review',
                'title': meta.get('title') or '未命名审查会话',
                'created_at': meta.get('created_at') or '',
                'updated_at': meta.get('updated_at') or '',
                'turn_count': len(turns),
            })
    items.sort(key=lambda x: (x['updated_at'], x['session_id']), reverse=True)
    cap = limit if (limit is not None and limit > 0) else retention
    return {
        'retention_limit': retention,
        'total_count': len(items),
        'sessions': items[:cap],
    }


def load_session(
    work: str | Path,
    session_id: str,
    vendor: str | None = None,
    library: str | None = None,
) -> dict[str, Any] | None:
    sid = _validate_session_id(session_id)
    sdir = _sessions_dir(work, vendor, library, create=False)
    p = sdir / f'{sid}.jsonl'
    parsed = _read_session_file(p)
    if parsed is None:
        return None
    meta, turns = parsed
    history = [
        {'role': t.get('role'), 'content': t.get('content') or ''}
        for t in turns
        if t.get('role') in ('user', 'assistant') and t.get('content')
    ]
    return {
        'session_id': sid,
        'meta': meta,
        'turns': turns,
        'history': history,
    }


def append_session_turn(
    work: str | Path,
    *,
    session_id: str | None = None,
    vendor: str | None = None,
    library: str | None = None,
    business_ip: str | None = None,
    revision: str | None = None,
    check_name: str | None = None,
    playbook: str | None = None,
    user_message: str,
    assistant_message: str,
    tool_calls: list[dict[str, Any]] | None = None,
    evidence_refs: list[str] | None = None,
    proposals: list[dict[str, Any]] | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Append one user+assistant exchange to a shared session file and enforce retention limit."""
    sdir = _sessions_dir(work, vendor, library, create=True)
    now = utc_text()
    sid = _validate_session_id(session_id) if session_id else f'sess_{now[:10].replace("-", "")}_{uuid.uuid4().hex[:8]}'
    p = sdir / f'{sid}.jsonl'
    parsed = _read_session_file(p)

    clean_title = str(title or '').strip() or str(user_message or '').strip().splitlines()[0][:48] or 'QoR 审查会话'
    if parsed is not None:
        meta, turns = parsed
        meta['updated_at'] = now
        if revision:
            meta['revision'] = revision
        if check_name:
            meta['check_name'] = check_name
        if playbook:
            meta['playbook'] = playbook
    else:
        meta = {
            'type': 'session_meta',
            'session_id': sid,
            'vendor': vendor or '',
            'library': library or '',
            'business_ip': business_ip or '',
            'revision': revision or '',
            'check_name': check_name or '',
            'playbook': playbook or 'release-signoff-review',
            'title': clean_title,
            'created_at': now,
            'updated_at': now,
        }
        turns = []

    turns.append({
        'type': 'turn',
        'turn_id': f't_{uuid.uuid4().hex[:10]}',
        'ts': now,
        'role': 'user',
        'content': str(user_message or ''),
        'playbook': playbook or meta.get('playbook'),
    })
    turns.append({
        'type': 'turn',
        'turn_id': f't_{uuid.uuid4().hex[:10]}',
        'ts': now,
        'role': 'assistant',
        'content': str(assistant_message or ''),
        'playbook': playbook or meta.get('playbook'),
        'tool_calls': list(tool_calls or ())[:16],
        'evidence_refs': sorted({str(r) for r in (evidence_refs or ()) if str(r).strip()})[:30],
        'proposals': list(proposals or ())[:6],
    })
    meta['turn_count'] = len(turns)
    _write_session_file(p, meta, turns)

    retention = session_retention_limit(work)
    pruned = _prune_old_sessions(sdir, retention)
    return {
        'session_id': sid,
        'meta': meta,
        'retention_limit': retention,
        'pruned_sessions': pruned,
    }


def delete_session(
    work: str | Path,
    session_id: str,
    vendor: str | None = None,
    library: str | None = None,
) -> bool:
    sid = _validate_session_id(session_id)
    sdir = _sessions_dir(work, vendor, library, create=False)
    p = sdir / f'{sid}.jsonl'
    if p.is_symlink() or not p.is_file():
        return False
    p.unlink()
    return True
