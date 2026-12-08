"""Read-only unadopted-new-files helper (Layer 4 Tier-3 module, breaks path_query <-> {catalog_projection, path_refresh})."""
from __future__ import annotations

import json

from ai_lib_qor.sources.layout import library_folder
from ._archive_readers import _deliveries, _flat, _history, _latest_effective_pointer, _norm_business_ip
from .ip_partition import is_member_allowed, resolve_track_membership
from .minimal_file_index import _configured_times, _ordered
from .path_config import ignored_unadopted_files


def unadopted_new_files(work, vendor, library, *, sample_limit=20, business_ip=None):
    """Read-only diff of files present in latest archived delivery (or track's latest delivery) but not yet in latest effective revision."""
    ip = _norm_business_ip(business_ip)
    folder = library_folder(work, vendor, library)
    if not folder.is_dir():
        return None
    try:
        latest_eff_ptr = folder / _latest_effective_pointer(ip)
        eff_dir = folder / 'effective'
        if not latest_eff_ptr.is_symlink() and not eff_dir.is_dir() and not any(folder.glob(f'effective_{library}_*.json')):
            return None
        eff_data = None
        if latest_eff_ptr.is_symlink():
            tgt = latest_eff_ptr.resolve(strict=True)
            if tgt.is_relative_to(folder.resolve()) and tgt.is_file():
                eff_data = json.loads(tgt.read_text(encoding='utf-8'))
        if eff_data is None:
            hist = _history(folder, library, business_ip=ip)
            eff_data = hist[-1][2] if hist else None
        if not eff_data:
            return None

        deliv_data = None
        membership = None
        if ip is not None:
            membership = resolve_track_membership(work, vendor, library, ip)
            track_vers = membership['versions'] if membership else []
            if not track_vers:
                return None
            deliveries = _deliveries(folder, vendor, library)
            latest_track_ver = track_vers[-1]
            deliv_data = deliveries.get(latest_track_ver)
        else:
            latest_deliv_ptr = folder / 'latest_delivery.json'
            if latest_deliv_ptr.is_symlink():
                tgt = latest_deliv_ptr.resolve(strict=True)
                if tgt.is_relative_to(folder.resolve()) and tgt.is_file():
                    deliv_data = json.loads(tgt.read_text(encoding='utf-8'))
            if deliv_data is None:
                deliveries = _deliveries(folder, vendor, library)
                if not deliveries:
                    return None
                ordered = _ordered(list(deliveries.values()), _configured_times(work, vendor, library))
                deliv_data = ordered[-1] if ordered else None
        if not deliv_data:
            return None

        eff_members = set(_flat(eff_data.get('views') or {}).keys())
        ignored = ignored_unadopted_files(work, vendor, library)
        deliv_ver = deliv_data.get('version')
        active = []
        ignored_count = 0
        for view, paths in sorted((deliv_data.get('views') or {}).items()):
            for rel in sorted(paths):
                if membership is not None and not is_member_allowed(membership, deliv_ver, view, rel):
                    continue
                if (view, rel) in eff_members:
                    continue
                if (view, rel) in ignored:
                    ignored_count += 1
                    continue
                active.append({'view': view, 'path': rel})
        res = {
            'latest_delivery': deliv_data.get('version'),
            'latest_revision': eff_data.get('revision'),
            'count': len(active),
            'ignored_count': ignored_count,
            'sample': active[:sample_limit],
        }
        if ip is not None:
            res['business_ip'] = ip
        return res
    except (OSError, ValueError, TypeError, KeyError):
        return None
