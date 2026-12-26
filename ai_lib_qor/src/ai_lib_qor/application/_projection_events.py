"""Decoupled write-through projection notification helpers (Layer 4 leaf module).

Dispatches via the package composition-root hook registry (`versions/runtime.py`)
so authoritative writers (`minimal_effective`, `ip_partition`, `formal_checks`,
`minimal_checks`, `path_config`, `view_pairing`, `path_acceptance`, `sequence_organizer`)
never create circular intra-application imports back into `catalog_projection.py`.
"""
from __future__ import annotations

import logging

from ai_lib_qor.versions.runtime import get_hook

_LOG = logging.getLogger(__name__)


def notify_library_changed(work, vendor: str, library: str, *, best_effort: bool = True):
    """Trigger incremental SQLite projection sync & optional background static portal sync for one library."""
    result = None
    hook = get_hook('catalog.sync_library')
    if hook is not None:
        try:
            result = hook(work, vendor, library, best_effort=best_effort)
        except Exception as exc:  # noqa: BLE001
            if best_effort:
                _LOG.warning('Incremental catalog projection sync skipped for %s/%s: %s', vendor, library, exc)
            else:
                raise
    portal_hook = get_hook('portal.schedule_sync')
    if portal_hook is not None:
        try:
            portal_hook(work, vendor, library)
        except Exception as exc:  # noqa: BLE001
            _LOG.warning('Static portal auto-sync scheduling skipped for %s/%s: %s', vendor, library, exc)
    return result


def notify_config_changed(work) -> None:
    """Invalidate SQLite freshness TTL cache & schedule background static portal sync after config changes."""
    hook = get_hook('catalog.invalidate_freshness')
    if hook is not None:
        try:
            hook(work)
        except (OSError, ValueError, TypeError) as exc:
            _LOG.warning('Catalog freshness cache invalidation skipped: %s', exc)
    portal_hook = get_hook('portal.schedule_sync')
    if portal_hook is not None:
        try:
            portal_hook(work, None, None)
        except Exception as exc:  # noqa: BLE001
            _LOG.warning('Static portal auto-sync scheduling skipped on config change: %s', exc)
