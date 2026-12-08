"""Explicit human acceptance state for path-based libraries (strictly separated from latest computed revision)."""
import json
import os
from pathlib import Path
import stat
import uuid

from ai_lib_qor.sources.layout import library_folder, storage_dir
from ai_lib_qor.sources.root_inventory import update_pointer
from ai_lib_qor.sources.timestamps import utc_text
from ai_lib_qor.versions.store import locked, write_atomic, write_bytes_atomic
from ._archive_readers import (
    ACCEPTANCE_EVENTS_FILE,
    ACCEPTANCE_PENDING_FILE,
    _history,
    _latest_effective_pointer,
    _norm_business_ip,
    _resolve_pointer_in_folder,
    acceptance_event_committed,
    read_pending_acceptance,
)
from .path_config import library_ip_config


def _accepted_pointer_name(business_ip=None) -> str:
    ip = _norm_business_ip(business_ip)
    return f'accepted_effective__{ip}.json' if ip else 'accepted_effective.json'


def report_cache_is_current(folder, excel, business_ip=None, *, include_latest=False):
    """Check whether the rendered report projection (.xlsx / .html) predates pointers or review notes."""
    if excel.is_symlink() or not excel.is_file():
        return False
    try:
        rendered_at = excel.stat().st_mtime_ns
    except FileNotFoundError:
        return False
    names = [_accepted_pointer_name(business_ip)]
    if include_latest:
        names.append(_latest_effective_pointer(business_ip))
    for name in names:
        try:
            if (folder / name).lstat().st_ctime_ns > rendered_at:
                return False
        except FileNotFoundError:
            continue
    notes_file = folder / 'log' / 'review_notes.jsonl'
    try:
        st = notes_file.lstat()
        if max(st.st_mtime_ns, st.st_ctime_ns) > rendered_at:
            return False
    except FileNotFoundError:
        pass
    # Also invalidate rendered .xlsx/.html when workspace path_sources.json (e.g. accepted_findings / PVT rules) changed
    if folder.parent.parent.name == 'libraries':
        cfg_file = folder.parent.parent.parent / 'path_sources.json'
        try:
            st = cfg_file.lstat()
            if max(st.st_mtime_ns, st.st_ctime_ns) > rendered_at:
                return False
        except FileNotFoundError:
            pass
    return True


def _events_path(folder: Path) -> Path:
    return storage_dir(folder, 'log') / ACCEPTANCE_EVENTS_FILE


def _append_event(folder: Path, event: dict):
    path = _events_path(folder)
    if path.is_symlink():
        raise ValueError('采纳事件日志不能为软链接')
    with path.open('a+b') as stream:
        mode = stat.S_IMODE(os.fstat(stream.fileno()).st_mode)
        stream.seek(0)
        previous = stream.read()
    separator = b'\n' if previous and not previous.endswith(b'\n') else b''
    line = (json.dumps(event, ensure_ascii=False) + '\n').encode('utf-8')
    write_bytes_atomic(path, previous + separator + line, mode=mode)


def _publish_acceptance_pointer(folder: Path, name: str, target: str | None):
    pointer = folder / name
    if target is None:
        if pointer.is_symlink():
            pointer.unlink()
    elif not pointer.is_symlink() or os.readlink(pointer) != target:
        update_pointer(folder, name, target)
    directory = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _recover_pending_acceptance(folder: Path):
    pending = read_pending_acceptance(folder)
    if not pending:
        return
    committed = acceptance_event_committed(folder, pending['event_id'])
    target = pending['target'] if committed else pending['previous_target']
    _publish_acceptance_pointer(folder, pending['pointer'], target)
    (folder / 'log' / ACCEPTANCE_PENDING_FILE).unlink()


def _read_events(folder: Path, *, limit: int = 20, business_ip=None):
    ip = _norm_business_ip(business_ip)
    path = folder / 'log' / ACCEPTANCE_EVENTS_FILE
    if path.is_symlink() or not path.is_file():
        return []
    events = []
    try:
        for line in path.read_text(encoding='utf-8').splitlines():
            if line.strip():
                ev = json.loads(line)
                if ev.get('business_ip') == ip:
                    events.append(ev)
    except (OSError, ValueError, TypeError):
        return []
    return list(reversed(events[-limit:]))


def _resolve_accepted_pointer(folder: Path, library: str, *, business_ip=None):
    ip = _norm_business_ip(business_ip)
    target = _resolve_pointer_in_folder(folder, _accepted_pointer_name(ip))
    if target is None:
        return None
    try:
        row = json.loads(target.read_text(encoding='utf-8'))
        if row.get('library') != library or row.get('business_ip') != ip:
            return None
        return row.get('revision')
    except (OSError, ValueError, TypeError):
        return None


def acceptance_status(work, vendor, library, *, limit: int = 20, business_ip=None):
    """Read-only view separating latest computed revision from explicitly accepted revision (single or per-IP track)."""
    ip = _norm_business_ip(business_ip)
    folder = library_folder(work, vendor, library)
    if not folder.is_dir():
        raise ValueError('库目录不存在')
    history = _history(folder, library, business_ip=ip)
    latest_rev = history[-1][2]['revision'] if history else None
    accepted_rev = _resolve_accepted_pointer(folder, library, business_ip=ip)
    events = _read_events(folder, limit=limit, business_ip=ip)
    latest_event = events[0] if events else None
    ip_cfg = library_ip_config(work, vendor, library)
    out = {
        'vendor': vendor,
        'library': library,
        'latest_revision': latest_rev,
        'accepted_revision': accepted_rev,
        'is_latest_accepted': bool(latest_rev and accepted_rev == latest_rev),
        'last_event': latest_event,
        'history': events,
    }
    if ip is not None:
        out['business_ip'] = ip
        out['ip_type'] = ip_cfg['ip_type']
        out['track_id'] = f'{vendor}/{library}::{ip}'
    elif ip_cfg['ip_type'] is not None:
        out['ip_type'] = ip_cfg['ip_type']
    return out


def _record_acceptance(work, vendor, library, revision, *, action: str, actor: str, reason: str, business_ip=None):
    ip = _norm_business_ip(business_ip)
    if not isinstance(actor, str) or not actor.strip():
        raise ValueError('必须提供操作者 actor')
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError('必须提供采纳或回退原因 reason')
    folder = library_folder(work, vendor, library)
    if not folder.is_dir():
        raise ValueError('库目录不存在')
    ip_cfg = library_ip_config(work, vendor, library)
    with locked(folder):
        _recover_pending_acceptance(folder)
        history = _history(folder, library, business_ip=ip)
        match = next(((num, path, row) for num, path, row in history if row['revision'] == revision), None)
        if not match:
            raise ValueError(f'有效版本不存在: {revision}')
        _, target_path, _ = match
        previous = _resolve_accepted_pointer(folder, library, business_ip=ip)
        event = {
            'schema_version': 'path_acceptance_event.v1',
            'event_id': 'acc_' + uuid.uuid4().hex[:16],
            'action': action,
            'vendor': vendor,
            'library': library,
            'revision': revision,
            'previous_accepted': previous,
            'acted_at': utc_text(),
            'actor': actor.strip(),
            'reason': reason.strip(),
        }
        if ip is not None:
            event['business_ip'] = ip
            event['ip_type'] = ip_cfg['ip_type']
            event['track_id'] = f'{vendor}/{library}::{ip}'
        pointer = _accepted_pointer_name(ip)
        prior_target = _resolve_pointer_in_folder(folder, pointer)
        target = str(target_path.relative_to(folder))
        pending_path = storage_dir(folder, 'log') / ACCEPTANCE_PENDING_FILE
        write_atomic(pending_path, {
            'event_id': event['event_id'],
            'pointer': pointer,
            'target': target,
            'previous_target': str(prior_target.relative_to(folder)) if prior_target is not None else None,
        })
        try:
            _publish_acceptance_pointer(folder, pointer, target)
            _append_event(folder, event)
        except (OSError, ValueError):
            # A filesystem error raised after atomic log replacement may still have committed.
            committed = acceptance_event_committed(folder, event['event_id'])
            _recover_pending_acceptance(folder)
            if not committed:
                raise
        else:
            try:
                pending_path.unlink()
            except OSError:
                # The committed event remains authoritative until the next write removes the journal.
                pass
    from ._projection_events import notify_library_changed
    notify_library_changed(work, vendor, library)
    out = {
        'state': 'ACCEPTED' if action == 'ACCEPT' else 'ROLLED_BACK',
        'vendor': vendor,
        'library': library,
        'revision': revision,
        'previous_accepted': previous,
        'event': event,
    }
    if ip is not None:
        out['business_ip'] = ip
        out['ip_type'] = ip_cfg['ip_type']
        out['track_id'] = f'{vendor}/{library}::{ip}'
    return out


def accept_revision(work, vendor, library, revision, *, actor='local', reason='', business_ip=None):
    """Explicitly mark a revision as human-accepted without altering latest computed revision."""
    return _record_acceptance(work, vendor, library, revision, action='ACCEPT', actor=actor, reason=reason, business_ip=business_ip)


def rollback_acceptance(work, vendor, library, revision, *, actor='local', reason='', business_ip=None):
    """Explicitly move the accepted pointer back to an earlier revision without rewriting effective history."""
    return _record_acceptance(work, vendor, library, revision, action='ROLLBACK_ACCEPTANCE', actor=actor, reason=reason, business_ip=business_ip)


def acceptance_summary_by_ip_type(work, ip_type: str | None = None, *, vendor=None, library=None, business_ip=None):
    """Aggregate read-only acceptance status across libraries/tracks filtered by ip_type and/or business_ip."""
    from .path_query import PathDataQuery
    result = PathDataQuery(work).list_tracks(vendor=vendor, library=library, ip_type=ip_type, business_ip=business_ip)
    rows = result['tracks']
    return {
        'work': result['work'],
        'filters': result['filters'],
        'total_tracks': len(rows),
        'accepted_tracks': sum(1 for r in rows if r.get('accepted_revision')),
        'latest_accepted_tracks': sum(1 for r in rows if r.get('is_latest_accepted')),
        'tracks': rows,
    }
