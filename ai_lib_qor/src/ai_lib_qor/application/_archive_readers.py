"""Pure read-only archive, pointer & view-pairing file helpers (Layer 4 Tier-0 leaf module).

Imports ONLY `sources` and `versions` — NEVER imports any other module in `application/`.
Shared by `path_config`, `minimal_file_index`, `ip_partition`, `minimal_effective`,
`catalog_projection`, `path_query`, and `view_pairing` to keep intra-`application/` acyclic.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import re
from typing import Any

from ai_lib_qor.sources.layout import SAFE, archive_files, library_folder
from ai_lib_qor.sources.minimal_delivery import is_delivery_minimal
from ai_lib_qor.versions.store import read_json_readonly

VIEW_PAIRING_SCHEMA_VERSION = 'view_pairing.v1'
ACCEPTANCE_EVENTS_FILE = 'acceptance_events.jsonl'
ACCEPTANCE_PENDING_FILE = '.acceptance_pending.json'


def _norm_business_ip(business_ip):
    if business_ip is None:
        return None
    if not isinstance(business_ip, str):
        raise ValueError('业务 IP 标识必须为字符串')
    token = business_ip.strip()
    if not token:
        return None
    if not SAFE.fullmatch(token) or token in ('.', '..') or '__' in token:
        raise ValueError(f'业务 IP 标识不安全: {token}')
    return token


def _effective_stem(library: str, business_ip=None) -> str:
    ip = _norm_business_ip(business_ip)
    return f'effective_{library}__{ip}' if ip else f'effective_{library}'


def _latest_effective_pointer(business_ip=None) -> str:
    ip = _norm_business_ip(business_ip)
    return f'latest_effective__{ip}.json' if ip else 'latest_effective.json'


def _deliveries(folder, vendor, library):
    result = {}
    for path in archive_files(folder, 'delivery', 'delivery_*.json'):
        if path.is_symlink():
            raise ValueError('交付文件不能是软链接')
        item = read_json_readonly(path, 'delivery_minimal')
        if not is_delivery_minimal(item) or (item['vendor'], item['library']) != (vendor, library):
            raise ValueError('交付格式或来源范围不正确')
        if item['version'] in result:
            raise ValueError('来源版本不唯一')
        result[item['version']] = item
    return result


def _history(folder, library, *, business_ip=None):
    ip = _norm_business_ip(business_ip)
    stem = _effective_stem(library, ip)
    regex = re.compile(r'^' + re.escape(stem) + r'_(\d+)\.json$')
    rows = []
    for path in archive_files(folder, 'effective', stem + '_*.json'):
        match = regex.fullmatch(path.name)
        if not match:
            continue
        if path.is_symlink():
            raise ValueError('有效版本不能是软链接')
        row = read_json_readonly(path, 'effective_path')
        if row.get('revision') != f'rev_{int(match.group(1)):04d}':
            raise ValueError('有效版本与文件名不一致')
        if row.get('business_ip') != ip:
            raise ValueError('有效版本与业务 IP 轨道不一致')
        rows.append((int(match.group(1)), path, row))
    rows.sort()
    if [r[0] for r in rows] != list(range(1, len(rows) + 1)):
        raise ValueError('有效版本序列不连续')
    return rows


def _flat(views):
    return {(view, path): version for view, versions in views.items() for version, paths in versions.items() for path in paths}


def read_pending_acceptance(folder: Path):
    pending = folder / 'log' / ACCEPTANCE_PENDING_FILE
    if pending.is_symlink():
        raise ValueError('签核事务记录不能为软链接')
    return read_json_readonly(pending) if pending.is_file() else None


def acceptance_event_committed(folder: Path, event_id: str) -> bool:
    log = folder / 'log' / ACCEPTANCE_EVENTS_FILE
    if log.is_symlink():
        raise ValueError('采纳事件日志不能为软链接')
    if not log.is_file():
        return False
    lines = log.read_bytes().splitlines()
    return bool(lines and json.loads(lines[-1]).get('event_id') == event_id)


def _resolve_pointer_in_folder(folder: Path, pointer_name: str):
    path = folder / pointer_name
    try:
        pending = read_pending_acceptance(folder) if pointer_name.startswith('accepted_effective') else None
        if pending and pending['pointer'] == pointer_name:
            key = 'target' if acceptance_event_committed(folder, pending['event_id']) else 'previous_target'
            relative = pending[key]
            if relative is None:
                return None
            path = folder / relative
        elif not path.is_symlink():
            return None
        target = path.resolve(strict=True)
        if target.is_relative_to(folder.resolve()) and target.is_file():
            return target
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return None
    return None


def view_pairing_path(work: str | Path, vendor: str, library: str) -> Path:
    return library_folder(Path(work), vendor, library) / 'view_pairing.json'


def load_view_pairing(work: str | Path, vendor: str, library: str) -> dict[str, Any] | None:
    """Load and validate `work/libraries/<vendor>/<library>/view_pairing.json`, or return None if absent."""
    p = view_pairing_path(work, vendor, library)
    if p.is_symlink():
        raise ValueError('view_pairing.json 不能为符号链接')
    if not p.is_file():
        return None
    doc = read_json_readonly(p, 'view_pairing')
    if (doc.get('vendor'), doc.get('library')) != (vendor, library):
        raise ValueError('view_pairing.json 归属库与目录不匹配')
    return deepcopy(doc)


def view_pairing_digest(doc: dict[str, Any] | None) -> str | None:
    """Deterministic SHA-256[:16] over authoritative pairing rules ONLY (excludes `needs_review` & timestamps).

    Returns `None` when no confirmed or ignored rules exist so unconfigured libraries stay 100% unchanged.
    """
    if not isinstance(doc, dict):
        return None
    confirmed = doc.get('confirmed_pairs') or []
    ignored = doc.get('ignored_pairs') or []
    if not confirmed and not ignored:
        return None

    def _norm_confirmed(row: dict[str, Any]) -> dict[str, Any]:
        return {
            'pair_id': row.get('pair_id'),
            'pair_type': row.get('pair_type'),
            'business_ip': row.get('business_ip'),
            'liberty': row.get('liberty'),
            'lef': row.get('lef'),
            'expected_macros': sorted(row.get('expected_macros') or ()),
        }

    def _norm_ignored(row: dict[str, Any]) -> dict[str, Any]:
        return {
            'pair_id': row.get('pair_id'),
            'pair_type': row.get('pair_type'),
            'business_ip': row.get('business_ip'),
            'liberty': row.get('liberty'),
            'lef': row.get('lef'),
        }

    payload = {
        'schema_version': VIEW_PAIRING_SCHEMA_VERSION,
        'confirmed_pairs': sorted((_norm_confirmed(r) for r in confirmed), key=lambda x: str(x.get('pair_id') or '')),
        'ignored_pairs': sorted((_norm_ignored(r) for r in ignored), key=lambda x: str(x.get('pair_id') or '')),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()[:16]
