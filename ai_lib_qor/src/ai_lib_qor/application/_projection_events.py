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
    """Trigger incremental SQLite projection sync for one library (no-op if hook unset)."""
    hook = get_hook('catalog.sync_library')
    if hook is None:
        return None
    try:
        return hook(work, vendor, library, best_effort=best_effort)
    except Exception as exc:  # noqa: BLE001
        if best_effort:
            _LOG.warning('Incremental catalog projection sync skipped for %s/%s: %s', vendor, library, exc)
            return None
        raise


def notify_config_changed(work) -> None:
    """Invalidate SQLite freshness TTL cache after workspace/library config changes."""
    hook = get_hook('catalog.invalidate_freshness')
    if hook is None:
        return
    try:
        hook(work)
    except (OSError, ValueError, TypeError) as exc:
        _LOG.warning('Catalog freshness cache invalidation skipped: %s', exc)
