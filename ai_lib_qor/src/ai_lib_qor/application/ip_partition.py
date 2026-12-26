"""File-level & version-level business IP partitioning engine with unified TrackMembership and read-only audit."""
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path

from ai_lib_qor.sources.layout import SAFE, archive_files, library_folder
from ai_lib_qor.sources.root_inventory import VIEW_EXTENSIONS
from ai_lib_qor.sources.timestamps import utc_text
from ai_lib_qor.versions.store import locked, read_json_readonly, validate, write_atomic
from .path_config import excluded_versions, library_ip_config

CORE_EDA_EXTENSIONS = frozenset(
    {ext for ext, view in VIEW_EXTENSIONS.items() if view not in ('DOC', 'OTHER')}
    | {'.oas', '.spi'}
)


def track_id_for(vendor: str, library: str, business_ip: str) -> str:
    return f'{vendor}/{library}::{business_ip}'


def format_file_key(view: str, rel_path: str) -> str:
    return f'{str(view).strip().upper()}:{str(rel_path).strip()}'


def parse_file_key(token: str) -> tuple[str, str]:
    if not isinstance(token, str) or ':' not in token:
        raise ValueError(f'文件键格式无效（应为 VIEW:relative_path）: {token}')
    view, rel = token.split(':', 1)
    v = view.strip().upper()
    r = rel.strip()
    if not v or not r:
        raise ValueError(f'文件键格式无效（应为 VIEW:relative_path）: {token}')
    return v, r


def legacy_partition_path(work, library: str) -> Path:
    """Legacy workspace-root partition path `work/ip_partition_<lib>.json` (read-only fallback)."""
    if not isinstance(library, str) or not SAFE.fullmatch(library) or library in ('.', '..'):
        raise ValueError(f'库标识不安全: {library}')
    root = Path(work).resolve(strict=True)
    path = root / f'ip_partition_{library}.json'
    if path.is_symlink():
        raise ValueError(f'分轨配置文件不能为软链接: {path.name}')
    return path


def partition_path(work, vendor: str, library: str | None = None) -> Path:
    """Canonical per-(vendor, library) partition path `work/libraries/<vendor>/<library>/ip_partition.json`.

    Backward-compatibility: if called with 2 arguments `partition_path(work, library)`,
    returns the legacy path `work/ip_partition_<lib>.json`.
    """
    if library is None:
        return legacy_partition_path(work, vendor)
    root = Path(work).resolve(strict=True)
    folder = library_folder(root, vendor, library)
    path = folder / 'ip_partition.json'
    if path.is_symlink():
        raise ValueError(f'分轨配置文件不能为软链接: {vendor}/{library}/ip_partition.json')
    return path


def resolve_existing_partition_path(work, vendor: str, library: str) -> tuple[Path | None, bool]:
    """Resolve active partition file: canonical per-library file first, then vendor-matched legacy fallback.

    Returns `(path, is_legacy)`. If a legacy `work/ip_partition_<lib>.json` exists but declares a
    different `vendor`, it is NOT claimed by this library (preventing cross-vendor collisions).
    """
    canonical = partition_path(work, vendor, library)
    if canonical.is_file():
        return canonical, False

    legacy = legacy_partition_path(work, library)
    if not legacy.is_file():
        return None, False

    try:
        raw = json.loads(legacy.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        # Preserve malformed JSON error reporting on load_partition rather than silently hiding it
        return legacy, True

    if isinstance(raw, dict):
        stored_vendor = raw.get('vendor')
        if stored_vendor is not None and stored_vendor != vendor:
            # Legacy file belongs to another vendor with the same library name; do not collide or claim it.
            return None, False
    return legacy, True


def _clean_file_key_list(raw_list, *, label: str) -> list[str]:
    if not isinstance(raw_list, list):
        raise ValueError(f'{label} 必须为字符串数组')
    out: list[str] = []
    seen: set[str] = set()
    for tok in raw_list:
        v, r = parse_file_key(tok)
        fkey = format_file_key(v, r)
        if fkey not in seen:
            seen.add(fkey)
            out.append(fkey)
    return out


def _validate_partition_payload(data, *, vendor: str, library: str, path_name: str) -> dict:
    if not isinstance(data, dict):
        raise ValueError(f'分轨配置格式无效 ({path_name})')
    stored_vendor = data.get('vendor')
    stored_library = data.get('library')
    if stored_vendor is not None and stored_vendor != vendor:
        raise ValueError(
            f'分轨配置文件 {path_name} 属于供应商 {stored_vendor}，与当前供应商 {vendor} 冲突（禁止跨供应商覆写）'
        )
    if stored_library is not None and stored_library != library:
        raise ValueError(f'分轨配置文件 {path_name} 属于库 {stored_library}，与当前库 {library} 不一致')

    raw_tracks = data.get('tracks')
    if raw_tracks is None:
        raw_tracks = {}
    if not isinstance(raw_tracks, dict):
        raise ValueError(f'分轨配置 tracks 必须为对象 ({path_name})')

    # Validate optional file-level selections first so we know which versions are explicitly file-split.
    raw_selections = data.get('selections')
    selections: dict[str, dict[str, str | list[str]]] = {}
    if raw_selections is not None:
        if not isinstance(raw_selections, dict):
            raise ValueError(f'分轨配置 selections 必须为对象 ({path_name})')
        for ip, ver_map in raw_selections.items():
            if not isinstance(ip, str) or not SAFE.fullmatch(ip) or '__' in ip:
                raise ValueError(f'分轨配置 selections 包含无效业务 IP 名称: {ip}')
            if not isinstance(ver_map, dict):
                raise ValueError(f'分轨配置 selections[{ip}] 必须为对象')
            clean_vmap: dict[str, str | list[str]] = {}
            for ver, sel in ver_map.items():
                if not isinstance(ver, str) or not ver.strip():
                    raise ValueError(f'分轨配置 selections[{ip}] 包含无效版本名')
                ver_s = ver.strip()
                if sel == 'ALL':
                    clean_vmap[ver_s] = 'ALL'
                elif isinstance(sel, list):
                    clean_vmap[ver_s] = sorted(_clean_file_key_list(sel, label=f'selections[{ip}][{ver_s}]'))
                else:
                    raise ValueError(f'分轨配置 selections[{ip}][{ver_s}] 必须为 "ALL" 或文件键数组')
            if clean_vmap:
                selections[ip] = clean_vmap

    tracks: dict[str, list[str]] = {}
    version_tracks: dict[str, list[str]] = {}
    for ip, versions in raw_tracks.items():
        if not isinstance(ip, str) or not SAFE.fullmatch(ip) or '__' in ip:
            raise ValueError(f'分轨配置包含无效业务 IP 名称: {ip}')
        if not isinstance(versions, list) or any(not isinstance(v, str) or not v.strip() for v in versions):
            raise ValueError(f'分轨配置轨道 {ip} 的版本列表无效')
        clean_list: list[str] = []
        seen_in_track: set[str] = set()
        for ver in versions:
            ver_s = ver.strip()
            if ver_s in seen_in_track:
                raise ValueError(f'分轨配置轨道 {ip} 包含重复版本: {ver_s}')
            seen_in_track.add(ver_s)
            version_tracks.setdefault(ver_s, []).append(ip)
            clean_list.append(ver_s)
        tracks[ip] = clean_list

    # Multi-track version guard:
    # A version may appear in multiple tracks ONLY when every participating track declares an explicit
    # selection in `selections[ip][ver]` — either a file-level list (mixed delivery) or `'ALL'`
    # (explicit whole-package shared delivery). Accidental duplicates without explicit selections are rejected.
    for ver_s, ips_for_ver in version_tracks.items():
        if len(ips_for_ver) > 1:
            missing_sel = [
                ip for ip in ips_for_ver
                if not (
                    selections.get(ip, {}).get(ver_s) == 'ALL'
                    or isinstance(selections.get(ip, {}).get(ver_s), list)
                )
            ]
            if missing_sel:
                raise ValueError(
                    f'版本 {ver_s} 同时出现在多个轨道中 ({ips_for_ver[0]}, {ips_for_ver[1]})，请先人工修正'
                )

    shared_files: dict[str, list[str]] = {}
    if data.get('shared_files') is not None:
        raw_shared = data['shared_files']
        if not isinstance(raw_shared, dict):
            raise ValueError(f'分轨配置 shared_files 必须为对象 ({path_name})')
        for ver, flist in raw_shared.items():
            if isinstance(ver, str) and ver.strip():
                cleaned = sorted(_clean_file_key_list(flist, label=f'shared_files[{ver}]'))
                if cleaned:
                    shared_files[ver.strip()] = cleaned

    multi_track_files: dict[str, dict[str, list[str]]] = {}
    if data.get('multi_track_files') is not None:
        raw_mt = data['multi_track_files']
        if not isinstance(raw_mt, dict):
            raise ValueError(f'分轨配置 multi_track_files 必须为对象 ({path_name})')
        for ver, fmap in raw_mt.items():
            if not isinstance(ver, str) or not ver.strip() or not isinstance(fmap, dict):
                raise ValueError(f'分轨配置 multi_track_files[{ver}] 无效')
            clean_fmap: dict[str, list[str]] = {}
            for tok, ips_list in fmap.items():
                v, r = parse_file_key(tok)
                if not isinstance(ips_list, list) or any(not isinstance(x, str) or not x.strip() for x in ips_list):
                    raise ValueError(f'分轨配置 multi_track_files[{ver}][{tok}] 必须为业务 IP 数组')
                clean_fmap[format_file_key(v, r)] = sorted({x.strip() for x in ips_list})
            if clean_fmap:
                multi_track_files[ver.strip()] = clean_fmap

    ignored_files: dict[str, list[str]] = {}
    if data.get('ignored_files') is not None:
        raw_ign = data['ignored_files']
        if not isinstance(raw_ign, dict):
            raise ValueError(f'分轨配置 ignored_files 必须为对象 ({path_name})')
        for ver, flist in raw_ign.items():
            if isinstance(ver, str) and ver.strip():
                cleaned = sorted(_clean_file_key_list(flist, label=f'ignored_files[{ver}]'))
                if cleaned:
                    ignored_files[ver.strip()] = cleaned

    raw_trace = data.get('auto_trace')
    auto_trace = dict(raw_trace) if isinstance(raw_trace, dict) else {}

    raw_review = data.get('needs_review')
    if isinstance(raw_review, dict):
        conflicts = list(raw_review.get('conflicts') or [])
        unassigned = list(raw_review.get('unassigned') or [])
    else:
        conflicts = []
        unassigned = []

    out = {
        'schema_version': data.get('schema_version') or 'ip_partition.v1',
        'vendor': vendor,
        'library': library,
        'ip_type': data.get('ip_type'),
        'ip_list': list(data.get('ip_list') or []),
        'tracks': tracks,
        'needs_review': {'conflicts': conflicts, 'unassigned': unassigned},
        'auto_trace': auto_trace,
        'updated_at': data.get('updated_at'),
    }
    if selections:
        out['selections'] = selections
    if shared_files:
        out['shared_files'] = shared_files
    if multi_track_files:
        out['multi_track_files'] = multi_track_files
    if ignored_files:
        out['ignored_files'] = ignored_files
    return out


def load_partition(work, vendor: str, library: str) -> dict | None:
    """Read and validate per-library `ip_partition.json` (with vendor-matched legacy fallback)."""
    path, _ = resolve_existing_partition_path(work, vendor, library)
    if path is None:
        return None
    raw = read_json_readonly(path, 'ip_partition')
    return _validate_partition_payload(raw, vendor=vendor, library=library, path_name=path.name)


def save_partition_payload(work, vendor: str, library: str, payload: dict) -> Path:
    """Validate against ip_partition JSON Schema and write atomically to canonical per-library path."""
    path = partition_path(work, vendor, library)
    validate(payload, 'ip_partition')
    write_atomic(path, payload)
    return path


def match_ips_in_text(text: str, ip_list: list[str]) -> list[str]:
    """Longest-name-first case-insensitive substring matching with span subsumption.

    If a longer IP name matches span [s, e), a shorter IP whose match falls inside [s, e)
    is subsumed rather than treated as a conflict. Only independent non-subsumed matches
    produce multiple hits.
    """
    if not text or not ip_list:
        return []
    hay = text.casefold()
    ordered_ips = sorted(ip_list, key=lambda item: (-len(item), item))
    occupied: list[tuple[int, int]] = []
    matched: list[str] = []

    for ip in ordered_ips:
        needle = ip.casefold()
        if not needle:
            continue
        new_spans: list[tuple[int, int]] = []
        pos = 0
        while True:
            idx = hay.find(needle, pos)
            if idx < 0:
                break
            span = (idx, idx + len(needle))
            subsumed = any(os_ <= span[0] and span[1] <= oe_ for os_, oe_ in occupied)
            if not subsumed:
                new_spans.append(span)
            pos = idx + 1
        if new_spans:
            matched.append(ip)
            occupied.extend(new_spans)

    return matched


def _is_core_eda_file(rel_path: str) -> bool:
    name = rel_path.lower().removesuffix('.gz')
    return Path(name).suffix in CORE_EDA_EXTENSIONS


def match_ips_in_file(rel_path: str, ip_list: list[str]) -> list[str]:
    """Match configured IP names in a file's basename first, falling back to full relative path."""
    basename = Path(rel_path).name
    hits = match_ips_in_text(basename, ip_list)
    if hits:
        return hits
    return match_ips_in_text(rel_path, ip_list)


def _scan_files_stage(rel_paths: list[str], ip_list: list[str]) -> dict[str, list[str]]:
    hits: dict[str, list[str]] = {}
    for rel in sorted(rel_paths):
        for ip in match_ips_in_file(rel, ip_list):
            hits.setdefault(ip, []).append(rel)
    return hits


def classify_delivery_files(
    version: str,
    view_files: list[tuple[str, str]],
    ip_list: list[str],
) -> dict:
    """Classify a delivery using version-name proposal + full file-level technical verification.

    Rules:
    - Never short-circuit on version name without verifying files inside the delivery.
    - If all IP signals (version name + technical files + all files) resolve to a single IP:
      returns `outcome='SINGLE'` (whole-package assignment to that IP).
    - If signals span >= 2 IPs (mixed delivery, e.g., `ddr5_phy.lef` + `pcie5_phy_ss.lib` in the
      same directory, regardless of whether the version directory name contains one IP or none):
      returns `outcome='MIXED'` and splits files across participating tracks:
        * File uniquely matching IP X -> exclusive to track X.
        * File matching multiple IPs (ambiguous at file level) -> assigned to all matched tracks
          (`multi_track_files`), without warning or incomplete blocking.
        * File matching no IP (e.g. shared tech LEF / common doc) -> defaults to `SHARED`,
          entering all participating tracks (`shared_files`).
    - If neither version name nor any file matches any IP: returns `outcome='UNASSIGNED'`.
    """
    ordered_files = sorted({(str(v).strip().upper(), str(r).strip()) for v, r in view_files if v and r})
    ver_hits = sorted(set(match_ips_in_text(version, ip_list)))
    ver_set = set(ver_hits)

    file_hits: dict[tuple[str, str], list[str]] = {}
    core_set: set[str] = set()
    all_file_set: set[str] = set()
    core_evidence: dict[str, list[str]] = {}
    all_evidence: dict[str, list[str]] = {}

    for view, rel in ordered_files:
        hits = sorted(set(match_ips_in_file(rel, ip_list)))
        file_hits[(view, rel)] = hits
        if hits:
            is_core = _is_core_eda_file(rel)
            for ip in hits:
                all_file_set.add(ip)
                all_evidence.setdefault(ip, []).append(rel)
                if is_core:
                    core_set.add(ip)
                    core_evidence.setdefault(ip, []).append(rel)

    tech_set = ver_set | core_set
    combined_set = tech_set | all_file_set
    if not combined_set:
        return {
            'outcome': 'UNASSIGNED',
            'ips': [],
            'selections': {},
            'shared_files': [],
            'multi_track_files': {},
            'stage': None,
            'detail': {'reason': '版本名及交付文件名均未命中任何配置的业务 IP'},
        }

    # Technical-file priority: README / generic non-EDA files are clues only.
    # If version name + technical EDA files resolve cleanly to 1 IP (with zero foreign technical files),
    # treat as a single-IP delivery rather than letting a stray DOC filename trigger mixed split.
    if len(tech_set) == 1 or (not tech_set and len(all_file_set) == 1):
        only_ip = next(iter(tech_set if tech_set else all_file_set))
        if ver_set:
            stage = 'stage1_version_name'
            matched_by = [version]
        elif core_set:
            stage = 'stage2_core_eda_files'
            matched_by = core_evidence.get(only_ip, [])[:10]
        else:
            stage = 'stage2_all_files'
            matched_by = all_evidence.get(only_ip, [])[:10]
        return {
            'outcome': 'SINGLE',
            'ips': [only_ip],
            'selections': {only_ip: 'ALL'},
            'shared_files': [],
            'multi_track_files': {},
            'stage': stage,
            'detail': {'stage': stage, 'matched_by': matched_by},
        }

    # Mixed delivery: >= 2 IPs involved across version name and/or technical files (or all files when no core EDA exists).
    shared_targets = sorted(tech_set) if len(tech_set) >= 2 else sorted(combined_set)

    per_ip: dict[str, list[str]] = {}
    shared: list[str] = []
    multi_track: dict[str, list[str]] = {}

    for view, rel in ordered_files:
        fkey = format_file_key(view, rel)
        hits = file_hits[(view, rel)]
        if len(hits) == 1:
            per_ip.setdefault(hits[0], []).append(fkey)
        elif len(hits) > 1:
            for ip in hits:
                per_ip.setdefault(ip, []).append(fkey)
            multi_track[fkey] = hits
        else:
            for ip in shared_targets:
                per_ip.setdefault(ip, []).append(fkey)
            shared.append(fkey)

    selections = {ip: sorted(set(files)) for ip, files in sorted(per_ip.items()) if files}
    active_ips = sorted(selections.keys())
    if not active_ips:
        return {
            'outcome': 'UNASSIGNED',
            'ips': [],
            'selections': {},
            'shared_files': [],
            'multi_track_files': {},
            'stage': None,
            'detail': {'reason': '交付目录不含可分轨文件'},
        }

    matched_by = sorted({
        *(f for files in core_evidence.values() for f in files[:5]),
        *(f for files in all_evidence.values() for f in files[:3]),
        *([version] if ver_hits else []),
    })[:12]

    return {
        'outcome': 'MIXED',
        'ips': active_ips,
        'selections': selections,
        'shared_files': sorted(set(shared)),
        'multi_track_files': multi_track,
        'stage': 'file_level_mixed',
        'detail': {
            'stage': 'file_level_mixed',
            'matched_by': matched_by,
            'ips': active_ips,
            'shared_count': len(shared),
            'multi_track_count': len(multi_track),
        },
    }


def classify_delivery_version(version: str, rel_paths: list[str], ip_list: list[str]) -> tuple[str, list[str], dict]:
    """Compatibility wrapper over `classify_delivery_files` when only relative paths are provided."""
    view_files = [('FILE', p) for p in rel_paths]
    res = classify_delivery_files(version, view_files, ip_list)
    outcome = res['outcome']
    if outcome == 'SINGLE':
        return 'MATCHED', res['ips'], res['detail']
    if outcome == 'MIXED':
        return 'MIXED', res['ips'], res['detail']
    return 'UNASSIGNED', [], res['detail']


def _view_files_by_version_from_index(index: dict) -> dict[str, list[tuple[str, str]]]:
    by_ver: dict[str, set[tuple[str, str]]] = {d['version']: set() for d in index.get('deliveries') or []}
    for view, group in (index.get('views') or {}).items():
        for rel_path, row in group.items():
            for item in row.get('raw') or []:
                ver = item.get('version')
                if ver in by_ver:
                    by_ver[ver].add((view, rel_path))
    return {ver: sorted(items) for ver, items in by_ver.items()}


def _semantic_snapshot(payload: dict) -> dict:
    return {
        'schema_version': payload.get('schema_version'),
        'vendor': payload.get('vendor'),
        'library': payload.get('library'),
        'ip_type': payload.get('ip_type'),
        'ip_list': payload.get('ip_list'),
        'tracks': payload.get('tracks'),
        'selections': payload.get('selections'),
        'shared_files': payload.get('shared_files'),
        'multi_track_files': payload.get('multi_track_files'),
        'ignored_files': payload.get('ignored_files'),
        'needs_review': payload.get('needs_review'),
        'auto_trace': payload.get('auto_trace'),
    }


def partition_library_ips(
    work,
    vendor: str,
    library: str,
    *,
    index: dict | None = None,
    dry_run: bool = False,
    _folder_locked: bool = False,
) -> dict:
    """Incrementally partition deliveries into per-IP tracks (supporting file-level mixed deliveries) while strictly preserving confirmed tracks."""
    root = Path(work).resolve(strict=True)
    folder = library_folder(root, vendor, library)
    if not folder.is_dir():
        raise ValueError(f'库目录不存在: {vendor}/{library}')

    ip_cfg = library_ip_config(root, vendor, library)
    if not ip_cfg['is_multi_track']:
        return {
            'state': 'SINGLE_TRACK',
            'vendor': vendor,
            'library': library,
            'ip_type': ip_cfg['ip_type'],
            'ip_list': [],
            'is_multi_track': False,
            'path': None,
            'tracks': {},
            'selections': {},
            'shared_files': {},
            'multi_track_files': {},
            'needs_review': {'conflicts': [], 'unassigned': []},
            'newly_assigned': [],
            'changed': False,
        }

    ip_list = ip_cfg['ip_list']
    ip_type = ip_cfg['ip_type']

    # Respect strict lock ordering: locked(folder) FIRST, then locked(root) SECOND.
    folder_ctx = nullcontext() if _folder_locked else locked(folder)
    with folder_ctx:
        if index is None:
            from .minimal_file_index import read_verified_index_locked
            index = read_verified_index_locked(root, vendor, library)

        excluded = excluded_versions(root, vendor, library)
        files_by_ver = _view_files_by_version_from_index(index)
        ordered_versions = [d['version'] for d in index.get('deliveries') or []]

        with locked(root):
            path = partition_path(root, vendor, library)
            existing_path, from_legacy = resolve_existing_partition_path(root, vendor, library)
            existing = load_partition(root, vendor, library) if existing_path is not None else None

            # Strictly preserve all existing confirmed tracks, their version order, and file-level selections.
            tracks: dict[str, list[str]] = {}
            for ip in ip_list:
                tracks[ip] = list(existing['tracks'].get(ip, [])) if existing else []
            if existing:
                for extra_ip, vers in existing['tracks'].items():
                    if extra_ip not in tracks and vers:
                        tracks[extra_ip] = list(vers)

            selections: dict[str, dict[str, str | list[str]]] = {
                ip: dict(vmap) for ip, vmap in ((existing.get('selections') or {}) if existing else {}).items()
            }
            shared_files: dict[str, list[str]] = {
                ver: list(flist) for ver, flist in ((existing.get('shared_files') or {}) if existing else {}).items()
            }
            multi_track_files: dict[str, dict[str, list[str]]] = {
                ver: {fk: list(ips_) for fk, ips_ in fmap.items()}
                for ver, fmap in ((existing.get('multi_track_files') or {}) if existing else {}).items()
            }
            ignored_files: dict[str, list[str]] = {
                ver: list(flist) for ver, flist in ((existing.get('ignored_files') or {}) if existing else {}).items()
            }

            confirmed = {ver for vers in tracks.values() for ver in vers}
            auto_trace = dict(existing['auto_trace']) if existing else {}
            conflicts: list[dict] = []
            unassigned: list[dict] = []
            newly_assigned: list[dict] = []
            now_ts = utc_text()

            for ver in ordered_versions:
                if ver in confirmed or ver in excluded:
                    continue
                res = classify_delivery_files(ver, files_by_ver.get(ver, []), ip_list)
                outcome = res['outcome']
                if outcome == 'SINGLE':
                    ip = res['ips'][0]
                    tracks.setdefault(ip, []).append(ver)
                    confirmed.add(ver)
                    auto_trace[ver] = {
                        'ip': ip,
                        'stage': res['stage'],
                        'matched_by': res['detail']['matched_by'],
                        'matched_at': now_ts,
                    }
                    newly_assigned.append({'version': ver, 'business_ip': ip, 'stage': res['stage']})
                elif outcome == 'MIXED':
                    ips = res['ips']
                    for ip in ips:
                        tracks.setdefault(ip, []).append(ver)
                        selections.setdefault(ip, {})[ver] = list(res['selections'][ip])
                        newly_assigned.append({
                            'version': ver,
                            'business_ip': ip,
                            'stage': 'file_level_mixed',
                            'selected_files': len(res['selections'][ip]),
                        })
                    if res['shared_files']:
                        shared_files[ver] = list(res['shared_files'])
                    if res['multi_track_files']:
                        multi_track_files[ver] = {k: list(v) for k, v in res['multi_track_files'].items()}
                    confirmed.add(ver)
                    auto_trace[ver] = {
                        'ip': ','.join(ips),
                        'ips': ips,
                        'stage': 'file_level_mixed',
                        'matched_by': res['detail']['matched_by'],
                        'shared_count': len(res['shared_files']),
                        'multi_track_count': len(res['multi_track_files']),
                        'matched_at': now_ts,
                    }
                else:
                    unassigned.append({
                        'version': ver,
                        'reason': res['detail']['reason'],
                    })

            has_file_level = bool(selections or shared_files or multi_track_files or ignored_files)
            schema_ver = (
                'ip_partition.v2'
                if has_file_level
                else (existing.get('schema_version') if existing else 'ip_partition.v1')
            )
            payload = {
                'schema_version': schema_ver or 'ip_partition.v1',
                'vendor': vendor,
                'library': library,
                'ip_type': ip_type,
                'ip_list': ip_list,
                'tracks': tracks,
                'needs_review': {
                    'conflicts': conflicts,
                    'unassigned': unassigned,
                },
                'auto_trace': auto_trace,
                'updated_at': existing['updated_at'] if (existing and existing.get('updated_at')) else now_ts,
            }
            if selections:
                payload['selections'] = selections
            if shared_files:
                payload['shared_files'] = shared_files
            if multi_track_files:
                payload['multi_track_files'] = multi_track_files
            if ignored_files:
                payload['ignored_files'] = ignored_files

            changed = existing is None or _semantic_snapshot(existing) != _semantic_snapshot(payload)
            migrated_from_legacy = bool(from_legacy and not path.is_file())
            if changed:
                payload['updated_at'] = now_ts
            if (changed or migrated_from_legacy) and not dry_run:
                validate(payload, 'ip_partition')
                write_atomic(path, payload)

    if (changed or migrated_from_legacy) and not dry_run:
        from ._projection_events import notify_library_changed
        notify_library_changed(work, vendor, library)

    has_review = bool(conflicts or unassigned)
    state = 'NEEDS_REVIEW' if has_review else ('UPDATED' if changed else 'UNCHANGED')
    return {
        'state': state,
        'vendor': vendor,
        'library': library,
        'ip_type': ip_type,
        'ip_list': ip_list,
        'is_multi_track': True,
        'path': str(path),
        'tracks': tracks,
        'selections': selections,
        'shared_files': shared_files,
        'multi_track_files': multi_track_files,
        'needs_review': {'conflicts': conflicts, 'unassigned': unassigned},
        'auto_trace': auto_trace,
        'newly_assigned': newly_assigned,
        'changed': changed,
        'migrated_from_legacy': migrated_from_legacy,
        'dry_run': dry_run,
    }


def active_tracks_for_library(work, vendor: str, library: str) -> dict:
    """Read-only summary of configured/discovered business IP tracks for a library."""
    ip_cfg = library_ip_config(work, vendor, library)
    if not ip_cfg['is_multi_track']:
        return {
            'is_multi_track': False,
            'ip_type': ip_cfg['ip_type'],
            'ip_list': [],
            'tracks': {},
            'selections': {},
            'shared_files': {},
            'multi_track_files': {},
            'ignored_files': {},
            'needs_review': {'conflicts': [], 'unassigned': []},
            'partition_path': None,
        }
    resolved_path, _ = resolve_existing_partition_path(work, vendor, library)
    part = load_partition(work, vendor, library) if resolved_path is not None else None
    if part is not None:
        tracks = dict(part['tracks'])
        for ip in ip_cfg['ip_list']:
            tracks.setdefault(ip, [])
        return {
            'is_multi_track': True,
            'ip_type': ip_cfg['ip_type'] or part.get('ip_type'),
            'ip_list': ip_cfg['ip_list'],
            'tracks': tracks,
            'selections': dict(part.get('selections') or {}),
            'shared_files': dict(part.get('shared_files') or {}),
            'multi_track_files': dict(part.get('multi_track_files') or {}),
            'ignored_files': dict(part.get('ignored_files') or {}),
            'needs_review': part.get('needs_review') or {'conflicts': [], 'unassigned': []},
            'partition_path': str(resolved_path),
        }
    return {
        'is_multi_track': True,
        'ip_type': ip_cfg['ip_type'],
        'ip_list': ip_cfg['ip_list'],
        'tracks': {ip: [] for ip in ip_cfg['ip_list']},
        'selections': {},
        'shared_files': {},
        'multi_track_files': {},
        'ignored_files': {},
        'needs_review': {'conflicts': [], 'unassigned': []},
        'partition_path': None,
    }


def delivery_track_map(part: dict | None) -> dict[str, list[str]]:
    """Map delivery version -> sorted list of business IPs that include this version."""
    mapping: dict[str, list[str]] = {}
    if not part:
        return mapping
    for ip_name, vers in (part.get('tracks') or {}).items():
        for ver in vers:
            bucket = mapping.setdefault(ver, [])
            if ip_name not in bucket:
                bucket.append(ip_name)
    for ver in mapping:
        mapping[ver].sort()
    return mapping


def resolve_track_membership(work, vendor: str, library: str, business_ip: str | None) -> dict | None:
    """Unified read-only TrackMembership consumed by L2, Formal init, queries, and checks.

    Returns `None` for single-track (`business_ip is None`) or when no partition file exists.
    When present, returns:
    - `versions`: ordered delivery versions in this track (excluding `excluded_versions`)
    - `allowed_versions`: set of allowed delivery versions
    - `selections`: `{version: None | frozenset[(view, rel_path)]}` (`None` means ALL files)
    - `ignored_by_ver`: `{version: frozenset[(view, rel_path)]}`
    - `shared_by_ver`: `{version: frozenset[(view, rel_path)]}`
    - `multi_track_by_ver`: `{version: {(view, rel_path): [ips...]}}`
    - `partition_digest`: deterministic 16-hex SHA-256 digest of this track's membership
    """
    if business_ip is None or work is None:
        return None
    ip = business_ip.strip() if isinstance(business_ip, str) else ''
    if not ip:
        return None
    part = load_partition(work, vendor, library)
    if part is None or ip not in part['tracks']:
        return None

    excl = excluded_versions(work, vendor, library)
    versions = [ver for ver in part['tracks'][ip] if ver not in excl]
    allowed_versions = set(versions)

    raw_sel_map = (part.get('selections') or {}).get(ip) or {}
    selections: dict[str, frozenset[tuple[str, str]] | None] = {}
    digest_sel: dict[str, str | list[str]] = {}
    for ver in versions:
        raw_sel = raw_sel_map.get(ver)
        if raw_sel is None or raw_sel == 'ALL':
            selections[ver] = None
            digest_sel[ver] = 'ALL'
        else:
            parsed = frozenset(parse_file_key(tok) for tok in raw_sel)
            selections[ver] = parsed
            digest_sel[ver] = sorted(raw_sel)

    ignored_by_ver: dict[str, frozenset[tuple[str, str]]] = {}
    for ver, flist in (part.get('ignored_files') or {}).items():
        if ver in allowed_versions:
            ignored_by_ver[ver] = frozenset(parse_file_key(tok) for tok in flist)

    shared_by_ver: dict[str, frozenset[tuple[str, str]]] = {}
    for ver, flist in (part.get('shared_files') or {}).items():
        if ver in allowed_versions:
            shared_by_ver[ver] = frozenset(parse_file_key(tok) for tok in flist)

    multi_track_by_ver: dict[str, dict[tuple[str, str], list[str]]] = {}
    for ver, fmap in (part.get('multi_track_files') or {}).items():
        if ver in allowed_versions:
            multi_track_by_ver[ver] = {parse_file_key(tok): list(ips_) for tok, ips_ in fmap.items()}

    digest_payload = {
        'vendor': vendor,
        'library': library,
        'business_ip': ip,
        'versions': versions,
        'selections': digest_sel,
        'ignored': {ver: sorted(format_file_key(v, r) for v, r in fs) for ver, fs in sorted(ignored_by_ver.items())},
    }
    digest = hashlib.sha256(
        json.dumps(digest_payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    ).hexdigest()[:16]

    return {
        'vendor': vendor,
        'library': library,
        'business_ip': ip,
        'ip_type': part.get('ip_type'),
        'versions': versions,
        'allowed_versions': allowed_versions,
        'selections': selections,
        'ignored_by_ver': ignored_by_ver,
        'shared_by_ver': shared_by_ver,
        'multi_track_by_ver': multi_track_by_ver,
        'partition_digest': digest,
    }


def is_member_allowed(membership: dict | None, version: str, view: str, rel_path: str) -> bool:
    """Return True if `(version, view, rel_path)` belongs to the given TrackMembership."""
    if membership is None:
        return True
    if version not in membership['allowed_versions']:
        return False
    key = (str(view).strip().upper(), str(rel_path).strip())
    if key in membership['ignored_by_ver'].get(version, ()):
        return False
    sel = membership['selections'].get(version)
    if sel is None:
        return True
    return key in sel


def audit_library_partition(work, vendor: str, library: str) -> dict:
    """Read-only dry-run audit detecting historical mixed deliveries, contaminated Effective revisions, and affected checks."""
    from ._archive_readers import _deliveries, _flat, _history

    root = Path(work).resolve(strict=True)
    folder = library_folder(root, vendor, library)
    if not folder.is_dir():
        raise ValueError(f'库目录不存在: {vendor}/{library}')

    ip_cfg = library_ip_config(root, vendor, library)
    if not ip_cfg['is_multi_track']:
        return {
            'vendor': vendor,
            'library': library,
            'is_multi_track': False,
            'misclassified_deliveries': [],
            'contaminated_revisions': [],
            'affected_checks': [],
            'has_issues': False,
        }

    ip_list = ip_cfg['ip_list']
    part = load_partition(root, vendor, library)
    deliveries = _deliveries(folder, vendor, library)
    ver_to_ips = delivery_track_map(part)
    existing_selections = (part.get('selections') or {}) if part else {}

    misclassified_deliveries: list[dict] = []
    for ver, d_row in sorted(deliveries.items()):
        view_files = [
            (view, rel)
            for view, paths in sorted((d_row.get('views') or {}).items())
            for rel in sorted(paths)
        ]
        cls = classify_delivery_files(ver, view_files, ip_list)
        current_ips = ver_to_ips.get(ver, [])
        if not current_ips:
            continue
        # Detect whole-package assignment of a delivery that actually contains files for other IPs
        if len(current_ips) == 1:
            cur_ip = current_ips[0]
            cur_sel = existing_selections.get(cur_ip, {}).get(ver)
            if cur_sel is None or cur_sel == 'ALL':
                foreign_files = []
                for view, rel in view_files:
                    hits = match_ips_in_file(rel, ip_list)
                    if hits and cur_ip not in hits:
                        foreign_files.append({
                            'view': view,
                            'path': rel,
                            'matched_ips': hits,
                        })
                if foreign_files:
                    misclassified_deliveries.append({
                        'version': ver,
                        'current_track': cur_ip,
                        'detected_outcome': cls['outcome'],
                        'detected_ips': cls['ips'],
                        'foreign_files': foreign_files,
                    })

    # Inspect immutable Effective histories for cross-IP file contamination
    contaminated_revisions: list[dict] = []
    contaminated_keys: set[tuple[str, str]] = set()
    all_ips = sorted(set(ip_list) | set((part.get('tracks') or {}).keys() if part else ()))
    for ip in all_ips:
        try:
            hist = _history(folder, library, business_ip=ip)
        except (OSError, ValueError):
            continue
        for _, _, row in hist:
            rev = row['revision']
            foreign = []
            for (view, rel), ver in sorted(_flat(row.get('views') or {}).items()):
                hits = match_ips_in_file(rel, ip_list)
                if hits and ip not in hits:
                    foreign.append({
                        'view': view,
                        'path': rel,
                        'version': ver,
                        'matched_ips': hits,
                    })
            if foreign:
                contaminated_keys.add((ip, rev))
                contaminated_revisions.append({
                    'business_ip': ip,
                    'revision': rev,
                    'foreign_files': foreign,
                })

    # Inspect saved CheckResult JSONs pointing at contaminated revisions
    affected_checks: list[dict] = []
    if contaminated_keys:
        for path in archive_files(folder, 'log', 'check__*.json'):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                rep = read_json_readonly(path)
            except (OSError, ValueError):
                continue
            if not isinstance(rep, dict):
                continue
            c_ip = rep.get('business_ip')
            c_rev = rep.get('revision')
            if (c_ip, c_rev) in contaminated_keys:
                affected_checks.append({
                    'business_ip': c_ip,
                    'revision': c_rev,
                    'baseline': rep.get('baseline'),
                    'check_name': path.name,
                    'run_at': rep.get('run_at'),
                    'state': rep.get('state'),
                })

    return {
        'vendor': vendor,
        'library': library,
        'is_multi_track': True,
        'misclassified_deliveries': misclassified_deliveries,
        'contaminated_revisions': contaminated_revisions,
        'affected_checks': affected_checks,
        'has_issues': bool(misclassified_deliveries or contaminated_revisions),
    }


def apply_manual_partition_override(
    work,
    vendor: str,
    library: str,
    *,
    version: str,
    business_ip: str,
    actor: str = 'local',
) -> dict:
    """Manually assign a delivery `version` to a confirmed `business_ip` track (locked library -> root)."""
    from ai_lib_qor.sources.timestamps import utc_text

    root = Path(work)
    folder = library_folder(root, vendor, library)
    if not folder.is_dir():
        raise ValueError(f'库目录不存在: {vendor}/{library}')
    ver = str(version or '').strip()
    ip = str(business_ip or '').strip()
    if not ver or not ip:
        raise ValueError('version 与 business_ip 均不能为空')

    now_ts = utc_text()
    path = partition_path(root, vendor, library)
    with locked(folder):
        with locked(root):
            cfg = library_ip_config(root, vendor, library)
            ip_list = list(cfg.get('ip_list') or [])
            if ip not in ip_list:
                raise ValueError(f'business_ip "{ip}" 不在该库 ip_list（{ip_list}）中')
            existing = load_partition(root, vendor, library)
            tracks = {k: list(v) for k, v in ((existing or {}).get('tracks') or {}).items()}
            for tip in ip_list:
                tracks.setdefault(tip, [])
            # Remove from other single-track lists (preserve if explicit file-level selections exist)
            selections = {k: dict(v) for k, v in ((existing or {}).get('selections') or {}).items()}
            for other_ip, vlist in tracks.items():
                if other_ip != ip and ver in vlist and ver not in (selections.get(other_ip) or {}):
                    tracks[other_ip] = [x for x in vlist if x != ver]
            if ver not in tracks[ip]:
                tracks[ip].append(ver)
            nr = dict((existing or {}).get('needs_review') or {})
            conflicts = [c for c in (nr.get('conflicts') or []) if c.get('version') != ver]
            unassigned = [u for u in (nr.get('unassigned') or []) if u.get('version') != ver]
            auto_trace = dict((existing or {}).get('auto_trace') or {})
            auto_trace[ver] = {
                'ip': ip,
                'stage': 'manual_override',
                'matched_by': [f'manual:{actor}'],
                'matched_at': now_ts,
            }
            payload = {
                'schema_version': (existing or {}).get('schema_version') or 'ip_partition.v1',
                'vendor': vendor,
                'library': library,
                'ip_type': cfg.get('ip_type'),
                'ip_list': ip_list,
                'tracks': tracks,
                'needs_review': {'conflicts': conflicts, 'unassigned': unassigned},
                'auto_trace': auto_trace,
                'updated_at': now_ts,
            }
            for opt_k in ('selections', 'shared_files', 'multi_track_files', 'ignored_files'):
                if existing and existing.get(opt_k):
                    payload[opt_k] = existing[opt_k]
            validate(payload, 'ip_partition')
            write_atomic(path, payload)

    from ._projection_events import notify_library_changed
    notify_library_changed(root, vendor, library)
    return {'vendor': vendor, 'library': library, 'version': ver, 'business_ip': ip, 'path': str(path)}
