"""Shared download naming and multi-track resolution helpers for workbench page routes."""
from pathlib import Path
import re

from flask import abort, request

from ai_lib_qor.application.path_query import latest_check_for_scope


_SAFE_DL_SEG = re.compile(r'[^A-Za-z0-9_.-]+')


def _clean_dl_token(val: str) -> str:
    return _SAFE_DL_SEG.sub('_', str(val or '').strip()).strip('_') or 'item'


def _friendly_export_name(
    library: str,
    disk_name: str,
    *,
    ext: str,
    report: dict | None = None,
    business_ip: str | None = None,
) -> str:
    """Build a human-readable HTTP download filename while keeping on-disk authoritative filenames unchanged."""
    clean_ext = ext if ext.startswith('.') else f'.{ext}'
    lib_tok = _clean_dl_token(library)
    stem = Path(disk_name).stem

    # 0. Formal NL Snapshot CheckReport (.xlsx / .html / .json)
    if isinstance(report, dict) and report.get('target_kind') == 'FORMAL_SNAPSHOT':
        nl_tok = _clean_dl_token(report.get('nl_version') or 'NL')
        run_at = str(report.get('run_at') or '')
        date_tok = run_at[:10].replace('-', '') if len(run_at) >= 10 else ''
        m_dup = re.search(r'_([0-9]{8}(?:_[0-9]+)?)\Z', stem)
        if m_dup:
            date_tok = m_dup.group(1)
        head = f'formal_check__{lib_tok}__{nl_tok}'
        return f'{head}_{date_tok}{clean_ext}' if date_tok else f'{head}{clean_ext}'

    # 1. Single-revision CheckReport (.xlsx / .html / .json)
    if isinstance(report, dict) and report.get('revision'):
        ip = business_ip or report.get('business_ip')
        rev = _clean_dl_token(report.get('revision'))
        base_raw = report.get('baseline')
        if base_raw == '__prev_file__':
            base_tok = 'prev_file'
        elif base_raw:
            base_tok = f'vs_{_clean_dl_token(base_raw)}'
        else:
            base_tok = 'static'
        run_at = str(report.get('run_at') or '')
        date_tok = run_at[:10].replace('-', '') if len(run_at) >= 10 else ''
        m_dup = re.search(r'_([0-9]{8}(?:_[0-9]+)?)\Z', stem)
        if m_dup:
            date_tok = m_dup.group(1)
        parts = [lib_tok]
        if ip:
            parts.append(_clean_dl_token(ip))
        parts.extend([rev, base_tok])
        head = '__'.join(parts)
        return f'{head}_{date_tok}{clean_ext}' if date_tok else f'{head}{clean_ext}'

    # 2. Multi-revision Overall report (.xlsx / .html / .json)
    if disk_name.startswith('overall_'):
        ip = business_ip or (report.get('business_ip') if isinstance(report, dict) else None)
        m_tag = re.search(r'(?:__|_)([0-9]{8}(?:_[0-9]+)?|run_[a-f0-9]{8,32})\Z', stem)
        tag_tok = m_tag.group(1) if m_tag else ''
        parts = ['overall', lib_tok]
        if ip:
            parts.append(_clean_dl_token(ip))
        head = '__'.join(parts)
        return f'{head}__{tag_tok}{clean_ext}' if tag_tok else f'{head}{clean_ext}'

    # 3. Timeline Excel
    if disk_name.startswith('timeline') and clean_ext == '.xlsx':
        if business_ip:
            return f'timeline__{lib_tok}__{_clean_dl_token(business_ip)}.xlsx'
        return f'timeline__{lib_tok}.xlsx'

    # 4. Library-scoped audit TSV & file_index.json
    if disk_name.startswith('effective_operations') and clean_ext == '.tsv':
        m_ip = re.fullmatch(r'effective_operations__([A-Za-z0-9][A-Za-z0-9_.-]{0,127})\.tsv', disk_name)
        ip = business_ip or (m_ip.group(1) if m_ip else None)
        return f'effective_operations__{lib_tok}__{_clean_dl_token(ip)}.tsv' if ip else f'effective_operations__{lib_tok}.tsv'
    if disk_name == 'file_index.json':
        return f'file_index__{lib_tok}.json'

    return Path(disk_name).with_suffix(clean_ext).name


def _resolve_library_track(work, vendor, library, folder, index, *, read_cache=None, lib_sig=None):
    """Read-only helper: resolve optional multi-track ?ip= param and project file_index onto the active track."""
    from ai_lib_qor.application.ip_partition import active_tracks_for_library
    from ai_lib_qor.application.minimal_effective import _norm_business_ip, list_track_effective_ips
    from ai_lib_qor.application.path_query import PathDataQuery, build_track_index_view

    def _load_meta():
        t_info = active_tracks_for_library(work, vendor, library)
        if not t_info['is_multi_track']:
            return t_info, [], []
        avail_ips = list(dict.fromkeys([
            *t_info['ip_list'],
            *t_info['tracks'].keys(),
            *list_track_effective_ips(folder, library),
        ]))
        t_rows = PathDataQuery(work).list_tracks(vendor=vendor, library=library, include_checks=False)['tracks']
        return t_info, avail_ips, t_rows

    if read_cache is not None and lib_sig is not None:
        track_info, available_ips, track_rows = read_cache.get_or_compute(
            ('lib_track_meta', vendor, library), _load_meta, sig=lib_sig,
        )
    else:
        track_info, available_ips, track_rows = _load_meta()

    requested_raw = (request.args.get('ip') or request.args.get('business_ip') or '').strip()
    if not track_info['is_multi_track']:
        if requested_raw:
            abort(400)
        return index, None, track_info, []

    try:
        requested_ip = _norm_business_ip(requested_raw) if requested_raw else None
    except ValueError:
        abort(400)
    if requested_ip is not None and requested_ip not in available_ips:
        abort(400)

    track_map = {t['business_ip']: t for t in track_rows}
    if requested_ip is not None:
        active_ip = requested_ip
    else:
        first_with_rev = next((t['business_ip'] for t in track_rows if t.get('revisions')), None)
        active_ip = first_with_rev or (available_ips[0] if available_ips else None)

    available_tracks = []
    for ip_name in available_ips:
        t = track_map.get(ip_name) or {}
        available_tracks.append({
            'business_ip': ip_name,
            'version_count': len(track_info['tracks'].get(ip_name) or []),
            'revision_count': len(t.get('revisions') or []),
            'latest_revision': t.get('latest_revision'),
            'accepted_revision': t.get('accepted_revision'),
            'is_active': ip_name == active_ip,
        })

    projected = index
    if index and active_ip:
        if read_cache is not None and lib_sig is not None:
            projected = read_cache.get_or_compute(
                ('lib_track_index', vendor, library, active_ip),
                lambda: build_track_index_view(folder, vendor, library, index, active_ip)[0],
                sig=lib_sig,
            )
        else:
            projected, _, _ = build_track_index_view(folder, vendor, library, index, active_ip)
    return projected, active_ip, track_info, available_tracks
