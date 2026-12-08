"""Thread-safe stat-cached reader for `work/refresh_history.jsonl` (Layer 4 leaf helper).

Extracted from `path_refresh.py` so both `path_refresh.py` and `catalog_projection.py`
can read refresh history without circular intra-application imports.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading

from ai_lib_qor.sources.timestamps import instant, utc_text

_HISTORY_CACHE: dict = {}
_HISTORY_CACHE_LOCK = threading.Lock()


def read_refresh_history(work, *, limit: int = 10):
    """Project recorded refreshes by layer, library and observed source (stat-verified cached)."""
    log = Path(work) / 'refresh_history.jsonl'
    cache_key = None
    if log.is_file() and not log.is_symlink():
        try:
            st = log.stat()
            cache_key = (str(log.resolve()), st.st_mtime_ns, st.st_size, st.st_ino, limit)
            with _HISTORY_CACHE_LOCK:
                cached = _HISTORY_CACHE.get(cache_key)
            if cached is not None:
                return (list(cached[0]), dict(cached[1]), dict(cached[2]), dict(cached[3]))
        except OSError:
            cache_key = None

    recent = []
    last_by_layer = {'L1': None, 'L2': None, 'L3': None}
    source_verifications = {}
    index_attempts = {}
    read_failed = False
    if log.is_file() and not log.is_symlink():
        try:
            with log.open(encoding='utf-8') as stream:
                for line in stream:
                    try:
                        item = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(item, dict) or item.get('layer') not in last_by_layer:
                        continue
                    at = item.get('at')
                    layer = item['layer']
                    last_by_layer[layer] = item
                    if limit > 0:
                        recent.append(item)
                        if len(recent) > limit:
                            recent.pop(0)
                    if layer == 'L1':
                        for evidence in item.get('source_verifications', []):
                            key = (evidence['vendor'], evidence['library'])
                            record = {**evidence, 'at': evidence.get('at') or at}
                            sources = source_verifications.setdefault(key, {})
                            raw = evidence['source'] == 'RAW'
                            source = sources if raw else sources.setdefault('FORMAL', {})
                            name = 'RAW' if raw else evidence['nl_version']
                            complete = (
                                not (evidence['versions_incomplete'] or evidence['versions_reused'])
                                if raw else evidence['status'] == 'COMPLETE'
                            )
                            previous = source.get(name, {})
                            verified_at = previous.get('verified_at')
                            if complete and record['at'] and (not verified_at or record['at'] > verified_at):
                                verified_at = record['at']
                            latest = record if (record['at'] or '') >= (previous.get('at') or '') else previous
                            source[name] = {**latest, 'verified_at': verified_at}
                    if layer in ('L2', 'L3'):
                        for field, state in (
                            ('libraries_changed' if layer == 'L3' else 'indexes_refreshed', 'UPDATED'),
                            ('libraries_unchanged', 'UNCHANGED'),
                            ('libraries_failed', 'FAILED'),
                        ):
                            for row in item.get(field, []):
                                index_attempts[(row['vendor'], row['library'])] = {'status': state, **row, 'at': at}
        except OSError:
            read_failed = True
    result = (list(reversed(recent)), last_by_layer, source_verifications, index_attempts)
    if cache_key is not None and not read_failed:
        with _HISTORY_CACHE_LOCK:
            if len(_HISTORY_CACHE) > 64:
                _HISTORY_CACHE.clear()
            _HISTORY_CACHE[cache_key] = result
    return (list(result[0]), dict(result[1]), dict(result[2]), dict(result[3]))


def load_delivery_discovery_times(work) -> dict[tuple[str, str, str], float]:
    """Read immutable L1 discovery timestamps from work/refresh_history.jsonl (migration-safe vs cp/st_mtime)."""
    log = Path(work) / 'refresh_history.jsonl'
    out: dict[tuple[str, str, str], float] = {}
    if not log.is_file() or log.is_symlink():
        return out
    try:
        with log.open('r', encoding='utf-8') as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict) or entry.get('layer') != 'L1':
                    continue
                at_raw = entry.get('at')
                if not isinstance(at_raw, str) or not at_raw:
                    continue
                try:
                    ts = instant(at_raw).timestamp()
                except (ValueError, TypeError):
                    continue
                for ch in (entry.get('libraries_changed') or []):
                    if not isinstance(ch, dict):
                        continue
                    v = ch.get('vendor')
                    lib = ch.get('library')
                    if not (isinstance(v, str) and isinstance(lib, str)):
                        continue
                    for ver in (ch.get('new_deliveries') or []):
                        if isinstance(ver, str) and ver:
                            k = (v, lib, ver)
                            if k not in out or ts < out[k]:
                                out[k] = ts
    except OSError:
        return {}
    return out


def resolve_archived_time(
    vendor: str,
    library: str,
    version: str,
    file_mtime_ts: float,
    discovery_map: dict[tuple[str, str, str], float] | None = None,
) -> float:
    """Resolve migration-safe discovery timestamp: min(refresh_history L1 at, file st_mtime).

    When work/ is copied across machines without preserving mtime (cp -r / zip), file st_mtime jumps
    forward while refresh_history.jsonl keeps the original L1 discovery instant, so min() stays pinned
    to the true discovery time. Legacy workspaces without history fall back cleanly to file st_mtime.
    """
    if discovery_map:
        hist_ts = discovery_map.get((vendor, library, version))
        if hist_ts is not None:
            return min(float(hist_ts), float(file_mtime_ts))
    return float(file_mtime_ts)


def resolve_delivery_time(
    version_date: str | None,
    directory_mtime: str | None,
    archived_ts: float,
) -> tuple[float, str, str]:
    """Return (epoch_ts, display_iso_or_date, source) for a RAW delivery's business delivery time.

    Priority:
    1. version_date (YYYY-MM-DD from RAW version directory name) -> end-of-day UTC so calendar-day
       windows include the full boundary day; display text remains plain 'YYYY-MM-DD'.
    2. directory_mtime / directory_created_at persisted inside delivery_*.json -> exact UTC ISO.
    3. archived_ts fallback when both fields are absent.
    """
    if isinstance(version_date, str):
        vd = version_date.strip()
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', vd):
            try:
                dt = datetime.strptime(vd, '%Y-%m-%d').replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
                return dt.timestamp(), vd, 'version_date'
            except ValueError:
                pass
    if isinstance(directory_mtime, str) and directory_mtime.strip():
        try:
            dt = instant(directory_mtime.strip())
            return dt.timestamp(), utc_text(dt), 'directory_mtime'
        except (ValueError, TypeError):
            pass
    ts_val = float(archived_ts)
    return ts_val, utc_text(datetime.fromtimestamp(ts_val, tz=timezone.utc)), 'archived'
