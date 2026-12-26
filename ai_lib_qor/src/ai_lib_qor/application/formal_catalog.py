"""Read-only Formal (NL) Asset Management, Snapshot Evolution & Downstream Staff Catalog (Layer 5).

Core principles:
- Strictly read-only over archived `work/libraries/*/*/formal/formal_*.json`, `log/formal_check_*.json`,
  `facts/fact_ca_*.json.gz`, and `work/formal_observations.tsv`. Zero disk scanning of external RAW or NL roots.
- Un-flattens physically flat Formal (NL) symlink directories back into a structured hierarchy:
  `NL Stage -> Vendor -> Library -> View -> Official File (with full NL path, source RAW version,
  cached technical specs, and snapshot evolution delta)`.
- Separates external non-RAW symlinks (`NL_ONLY:LINK` / `NL_ONLY:DIRECTORY_LINK`, pointing to other
  libraries outside managed RAW roots) from truly broken links (`UNRESOLVED`).
- Never mixes unapproved RAW review drafts into downstream Formal asset search results.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from itertools import islice
import os
from pathlib import Path
import re
from typing import Any

from ai_lib_qor.checks.path_plugins import evaluate_check_verdict
from ai_lib_qor.checks.plugins.pvt_inventory import parse_pvt_from_path
from ai_lib_qor.sources.config_reader import load_work_config
from ai_lib_qor.sources.layout import archive_files, library_folder
from ai_lib_qor.sources.timestamps import instant, utc_text
from ai_lib_qor.versions.store import read_json_readonly

from .facts_pool import read_pool
from .formal_checks import list_formal_checks
from .formal_health import (
    _parse_formal_observations,
    evaluate_formal_alignment,
    summarize_workspace_formal_health,
)
from .path_acceptance import acceptance_status
from .path_query import PathDataQuery


_STAGE_NUM_RE = re.compile(r'(\d+)')


def _stage_sort_key(nl_version: str) -> tuple:
    parts = []
    for tok in _STAGE_NUM_RE.split(str(nl_version or '')):
        if tok.isdigit():
            parts.append((1, int(tok)))
        elif tok:
            parts.append((0, tok.upper()))
    return tuple(parts)


def _iter_library_folders(work: Path) -> list[tuple[str, str, Path]]:
    libs_root = work / 'libraries'
    if not libs_root.is_dir() or libs_root.is_symlink():
        return []
    out: list[tuple[str, str, Path]] = []
    try:
        for vdir in sorted(libs_root.iterdir()):
            if not vdir.is_dir() or vdir.is_symlink():
                continue
            for ldir in sorted(vdir.iterdir()):
                if not ldir.is_dir() or ldir.is_symlink():
                    continue
                out.append((vdir.name, ldir.name, ldir))
    except OSError:
        pass
    return out


def _join_nl_path(formal_root: str, link_path: str) -> str:
    lp = str(link_path or '').lstrip('/')
    rt = str(formal_root or '').rstrip('/')
    if not rt:
        return lp
    if not lp:
        return rt
    return f'{rt}/{lp}'


def _flatten_formal_doc_entries(doc: dict) -> list[dict]:
    """Flatten a `formal_path.schema.json` document into normalized per-link records."""
    formal_root = str(doc.get('root') or '')
    nl_version = str(doc.get('version') or '')
    observed_at = str(doc.get('observed_at') or '')
    rows: list[dict] = []
    views = doc.get('views') or {}
    for view in sorted(views):
        by_ver = views.get(view) or {}
        for raw_ver in sorted(by_ver):
            for link in (by_ver.get(raw_ver) or []):
                if not isinstance(link, dict):
                    continue
                lpath = str(link.get('path') or '')
                resolved = str(link.get('resolved') or '')
                raw_path = str(link.get('raw_path') or resolved)
                fname = Path(lpath).name if lpath else Path(raw_path).name
                rows.append({
                    'view': str(view),
                    'nl_version': nl_version,
                    'observed_at': observed_at,
                    'raw_version': str(raw_ver),
                    'link_path': lpath,
                    'full_nl_path': _join_nl_path(formal_root, lpath),
                    'filename': fname,
                    'target': str(link.get('target') or ''),
                    'resolved': resolved,
                    'raw_path': raw_path,
                })
    rows.sort(key=lambda r: (r['view'], r['link_path'], r['raw_version']))
    return rows


def _load_library_formal_docs(folder: Path, *, nl_version: str | None = None) -> list[dict]:
    """Load all immutable `formal/formal_*.json` snapshots for one library, ordered oldest -> newest."""
    pattern = f'formal_{nl_version}_*.json' if nl_version else 'formal_*.json'
    items: list[tuple[str, str, dict]] = []
    for p in archive_files(folder, 'formal', pattern):
        if p.is_symlink() or not p.is_file():
            continue
        try:
            doc = read_json_readonly(p, 'formal_path')
        except (OSError, ValueError, TypeError):
            continue
        if nl_version and doc.get('version') != nl_version:
            continue
        obs = str(doc.get('observed_at') or '')
        try:
            obs_norm = utc_text(instant(obs))
        except (ValueError, TypeError):
            obs_norm = obs
        items.append((obs_norm, p.name, doc))
    items.sort(key=lambda x: (x[0], x[1]))
    out = []
    for _, snap_id, doc in items:
        out.append({'snapshot_id': snap_id, 'doc': doc})
    return out


def _compute_snapshot_pair_delta(target_entries: list[dict], base_entries: list[dict]) -> dict:
    """Compute link-level delta between target Formal snapshot entries and baseline snapshot entries."""
    t_map: dict[tuple[str, str], dict] = {}
    for e in target_entries:
        t_map[(e['view'], e['link_path'])] = e
    b_map: dict[tuple[str, str], dict] = {}
    for e in base_entries:
        b_map[(e['view'], e['link_path'])] = e

    added: list[dict] = []
    updated: list[dict] = []
    removed: list[dict] = []
    unchanged: list[dict] = []

    for key in sorted(set(t_map) | set(b_map)):
        te = t_map.get(key)
        be = b_map.get(key)
        if te and not be:
            added.append({
                'change': 'ADDED',
                'change_zh': '新合入',
                'view': te['view'],
                'filename': te['filename'],
                'link_path': te['link_path'],
                'full_nl_path': te['full_nl_path'],
                'old_raw_version': '',
                'new_raw_version': te['raw_version'],
                'old_resolved': '',
                'new_resolved': te['resolved'],
            })
        elif be and not te:
            removed.append({
                'change': 'REMOVED',
                'change_zh': '已移除',
                'view': be['view'],
                'filename': be['filename'],
                'link_path': be['link_path'],
                'full_nl_path': be['full_nl_path'],
                'old_raw_version': be['raw_version'],
                'new_raw_version': '',
                'old_resolved': be['resolved'],
                'new_resolved': '',
            })
        elif te and be:
            if (te['raw_version'], te['resolved']) != (be['raw_version'], be['resolved']):
                updated.append({
                    'change': 'UPDATED',
                    'change_zh': '版本更新',
                    'view': te['view'],
                    'filename': te['filename'],
                    'link_path': te['link_path'],
                    'full_nl_path': te['full_nl_path'],
                    'old_raw_version': be['raw_version'],
                    'new_raw_version': te['raw_version'],
                    'old_resolved': be['resolved'],
                    'new_resolved': te['resolved'],
                })
            else:
                unchanged.append({
                    'change': 'UNCHANGED',
                    'change_zh': '沿用不变',
                    'view': te['view'],
                    'filename': te['filename'],
                    'link_path': te['link_path'],
                    'full_nl_path': te['full_nl_path'],
                    'old_raw_version': be['raw_version'],
                    'new_raw_version': te['raw_version'],
                    'old_resolved': be['resolved'],
                    'new_resolved': te['resolved'],
                })

    return {
        'counts': {
            'added': len(added),
            'updated': len(updated),
            'removed': len(removed),
            'unchanged': len(unchanged),
            'total_target': len(t_map),
            'total_baseline': len(b_map),
        },
        'added': added,
        'updated': updated,
        'removed': removed,
        'changed_items': added + updated + removed,
        'unchanged_count': len(unchanged),
    }


def _extract_specs_from_pool_blob(blob: dict, filename: str) -> dict:
    """Extract compact staff-friendly engineering specs from a cached `fact_ca_*.json.gz` blob."""
    view = str(blob.get('view') or '').upper()
    objs = blob.get('objects') if isinstance(blob.get('objects'), dict) else {}
    macros: list[str] = []
    macro_sizes: list[str] = []
    pins_sample: list[str] = []
    pin_total = 0

    if view == 'LEF':
        for m in (objs.get('macros') or []):
            if not isinstance(m, dict):
                continue
            mname = str(m.get('name') or '').strip()
            if mname:
                macros.append(mname)
            sz = m.get('size_um')
            if isinstance(sz, list) and len(sz) == 2:
                try:
                    w_s, h_s = f'{float(sz[0]):g}', f'{float(sz[1]):g}'
                except (TypeError, ValueError):
                    w_s, h_s = str(sz[0]), str(sz[1])
                macro_sizes.append(f'{w_s}×{h_s} um' if len(objs.get('macros') or ()) == 1 else (f'{mname}: {w_s}×{h_s} um' if mname else f'{w_s}×{h_s} um'))
            pins = m.get('pins') or []
            pin_total += len(pins)
            for p in pins:
                if len(pins_sample) < 16 and isinstance(p, dict) and p.get('name'):
                    pins_sample.append(str(p['name']))
    elif view == 'LIBERTY':
        for c in (objs.get('cells') or []):
            if not isinstance(c, dict):
                continue
            cname = str(c.get('name') or '').strip()
            if cname:
                macros.append(cname)
            pins = c.get('pins') or []
            pin_total += len(pins)
            for p in pins:
                if len(pins_sample) < 16 and isinstance(p, dict) and p.get('name'):
                    pins_sample.append(str(p['name']))
    elif view == 'VERILOG':
        for mod in (objs.get('modules') or []):
            if not isinstance(mod, dict):
                continue
            mname = str(mod.get('name') or '').strip()
            if mname:
                macros.append(mname)
            ports = mod.get('ports')
            if not isinstance(ports, (dict, list)):
                continue
            pin_total += len(ports)
            for port in islice(ports, 16 - len(pins_sample)):
                name = port.get('name') if isinstance(port, dict) else str(port)
                if name:
                    pins_sample.append(str(name))
    elif view in ('SPICE', 'CDL'):
        for sub in (objs.get('subcircuits') or objs.get('subckts') or []):
            if not isinstance(sub, dict):
                continue
            sname = str(sub.get('name') or '').strip()
            if sname:
                macros.append(sname)
            ports = sub.get('ports') or []
            pin_total += len(ports)

    pvt_info = parse_pvt_from_path(filename, view=view) if view in ('LIBERTY', 'DB', 'SPEF') else {}
    corner_label = _format_corner_label(pvt_info)
    return {
        'macros': macros[:32],
        'macro_count': len(macros),
        'macro_sizes': macro_sizes[:12],
        'pin_count': pin_total,
        'pins_sample': pins_sample[:16],
        'corner': corner_label,
        'pvt_detail': pvt_info,
    }


def _format_corner_label(pvt_info: dict | None) -> str:
    if not isinstance(pvt_info, dict) or not pvt_info:
        return ''
    parts = []
    for k in ('process', 'voltage', 'temperature', 'rc'):
        val = str(pvt_info.get(k) or '').strip()
        if val and val not in ('未识别', '—', '-', '无'):
            parts.append(val)
    return ' · '.join(parts)


def _load_cached_facts_lookup(folder: Path, *, max_reports: int = 8) -> dict[tuple[str, str, str], dict]:
    """Build a zero-reparse lookup `(view, raw_version, filename) -> extracted_specs` from saved check reports.

    Reads only existing `log/formal_check_*.json` and `log/check_*.json` facts_evidence pointers +
    `facts/fact_ca_*.json.gz` blobs. Never touches external RAW or Formal files.
    """
    log_dir = folder / 'log'
    if not log_dir.is_dir() or log_dir.is_symlink():
        return {}

    candidates: list[Path] = []
    for pat in ('formal_check_*.json', 'check_*.json'):
        try:
            files = sorted(
                (p for p in log_dir.glob(pat) if p.is_file() and not p.is_symlink()),
                key=lambda x: (x.stat().st_mtime_ns, x.name),
                reverse=True,
            )
            candidates.extend(files[:max_reports])
        except OSError:
            pass

    specs_by_key: dict[tuple[str, str, str], dict] = {}
    specs_by_abs: dict[tuple[str, str], dict] = {}
    pool_cache: dict[str, dict] = {}

    for rp in candidates:
        try:
            doc = read_json_readonly(rp)
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(doc, dict):
            continue
        ev = doc.get('facts_evidence')
        if not isinstance(ev, dict):
            continue
        for ptr in ev.values():
            if not isinstance(ptr, dict):
                continue
            pool_rel = ptr.get('pool_file')
            src = ptr.get('source') or {}
            view = str(ptr.get('view') or '').upper()
            src_ver = str(src.get('version') or '')
            src_rel = str(src.get('relative_path') or '')
            src_abs = str(src.get('absolute_path') or '')
            fname = Path(src_rel or src_abs).name
            if not (pool_rel and view and fname):
                continue
            k_ver = (view, src_ver, fname)
            k_abs = (view, src_abs) if src_abs else None
            if k_ver in specs_by_key and (k_abs is None or k_abs in specs_by_abs):
                continue
            spec = pool_cache.get(pool_rel)
            if spec is None:
                try:
                    blob = read_pool(folder, pool_rel)
                except (OSError, ValueError, TypeError):
                    continue
                if not isinstance(blob, dict):
                    continue
                try:
                    spec = _extract_specs_from_pool_blob(blob, fname)
                except (TypeError, ValueError):
                    # Cached engineering details are optional; retain the archived asset.
                    continue
                pool_cache[pool_rel] = spec
            specs_by_key.setdefault(k_ver, spec)
            if k_abs:
                specs_by_abs.setdefault(k_abs, spec)

    return {'by_ver': specs_by_key, 'by_abs': specs_by_abs}


def _enrich_formal_entry_specs(entry: dict, facts_lookup: dict) -> dict:
    view = entry['view'].upper()
    fname = entry['filename']
    spec = (facts_lookup.get('by_abs') or {}).get((view, entry.get('raw_path') or ''))
    if spec is None:
        spec = (facts_lookup.get('by_abs') or {}).get((view, entry.get('resolved') or ''))
    if spec is None:
        spec = (facts_lookup.get('by_ver') or {}).get((view, entry.get('raw_version') or '', fname))

    corner = ''
    if spec and spec.get('corner'):
        corner = spec['corner']
    elif view in ('LIBERTY', 'DB', 'SPEF'):
        corner = _format_corner_label(parse_pvt_from_path(fname, view=view))

    return {
        **entry,
        'has_facts': spec is not None,
        'macros': list((spec or {}).get('macros') or []),
        'macro_count': int((spec or {}).get('macro_count') or 0),
        'macro_sizes': list((spec or {}).get('macro_sizes') or []),
        'pin_count': int((spec or {}).get('pin_count') or 0),
        'pins_sample': list((spec or {}).get('pins_sample') or []),
        'corner': corner,
    }


def list_formal_stages(work) -> list[dict]:
    """List all discovered Formal (NL) stages across saved snapshots & formal_observations.tsv."""
    work_path = Path(work)
    obs_stages = _parse_formal_observations(work_path)

    stage_libs: dict[str, set[tuple[str, str]]] = defaultdict(set)
    stage_snaps: dict[str, int] = Counter()
    stage_files: dict[str, int] = Counter()
    stage_latest_obs: dict[str, str] = {}
    stage_roots: dict[str, str] = {}

    for vendor, library, folder in _iter_library_folders(work_path):
        docs = _load_library_formal_docs(folder)
        by_stage: dict[str, list[dict]] = defaultdict(list)
        for item in docs:
            by_stage[item['doc']['version']].append(item)
        for ver, items in by_stage.items():
            stage_libs[ver].add((vendor, library))
            stage_snaps[ver] += len(items)
            latest_doc = items[-1]['doc']
            latest_entries = _flatten_formal_doc_entries(latest_doc)
            stage_files[ver] += len(latest_entries)
            obs_at = str(latest_doc.get('observed_at') or '')
            if obs_at > stage_latest_obs.get(ver, ''):
                stage_latest_obs[ver] = obs_at
            if latest_doc.get('root') and not stage_roots.get(ver):
                stage_roots[ver] = str(latest_doc['root'])

    all_vers = sorted(set(stage_libs.keys()) | set(obs_stages.keys()), key=_stage_sort_key)
    out = []
    for ver in all_vers:
        ost = obs_stages.get(ver) or {}
        nl_only_items = ost.get('nl_only') or []
        ext_links = [x for x in nl_only_items if x.get('kind') in ('NL_ONLY:LINK', 'NL_ONLY:DIRECTORY_LINK')]
        standalone_files = [x for x in nl_only_items if x.get('kind') == 'NL_ONLY:FILE']
        unres_n = int(ost.get('unresolved_count', 0))
        if unres_n > 0:
            h_code, h_text, h_cls = 'ISSUES', f'来源待办 {unres_n} 条', 'tag-failed'
        elif ext_links or standalone_files:
            h_code, h_text, h_cls = 'HEALTHY', f'链接健康 · 含 {len(ext_links)} 项外部软链' if ext_links else f'链接健康 · 含 {len(standalone_files)} 份独立文件', 'tag-new'
        elif stage_libs.get(ver):
            h_code, h_text, h_cls = 'HEALTHY', '链接健康完整', 'tag-new'
        else:
            h_code, h_text, h_cls = 'NO_FORMAL', '尚无观察', 'tag-inherited'
        out.append({
            'nl_version': ver,
            'formal_root': stage_roots.get(ver) or ost.get('nl_root') or '',
            'library_count': len(stage_libs.get(ver) or ()),
            'snapshot_count': int(stage_snaps.get(ver, 0)),
            'file_count': int(stage_files.get(ver, 0)),
            'latest_observed_at': stage_latest_obs.get(ver) or ost.get('observed_at') or '',
            'observation_status': ost.get('observation_status') or ('COMPLETE' if stage_libs.get(ver) else 'NO_OBSERVATION'),
            'health_code': h_code,
            'health_text': h_text,
            'health_cls': h_cls,
            'unresolved_count': unres_n,
            'external_link_count': len(ext_links),
            'standalone_file_count': len(standalone_files),
            'nl_only_count': int(ost.get('nl_only_count', 0)),
        })
    return out


def list_library_formal_snapshots(
    work,
    vendor: str,
    library: str,
    *,
    nl_version: str | None = None,
) -> list[dict]:
    """Return chronological Formal snapshot evolution chain for one library (oldest -> newest).

    Each snapshot includes its link-level delta (`added`, `updated`, `removed`, `unchanged`)
    relative to the immediately preceding snapshot in the SAME `nl_version` stage, plus
    any matching saved `formal_check_*.json` summary.
    """
    work_path = Path(work)
    folder = library_folder(work_path, vendor, library)
    docs = _load_library_formal_docs(folder, nl_version=nl_version)
    if not docs:
        return []

    checks = list_formal_checks(work_path, vendor, library, nl_version=nl_version)
    check_by_snap: dict[str, dict] = {}
    for c in checks:
        sid = str(c.get('snapshot_id') or '')
        if sid and sid not in check_by_snap:
            check_by_snap[sid] = c

    prev_entries_by_stage: dict[str, tuple[str, list[dict]]] = {}
    out: list[dict] = []
    for item in docs:
        sid = item['snapshot_id']
        doc = item['doc']
        ver = str(doc.get('version') or '')
        entries = _flatten_formal_doc_entries(doc)
        view_counts = dict(sorted(Counter(e['view'] for e in entries).items()))
        raw_versions = sorted({e['raw_version'] for e in entries if e.get('raw_version')})

        prev_info = prev_entries_by_stage.get(ver)
        prev_sid = prev_info[0] if prev_info else None
        if prev_info:
            delta = _compute_snapshot_pair_delta(entries, prev_info[1])
            d_counts = delta['counts']
            delta_text = (
                f"新增 {d_counts['added']} · 更新 {d_counts['updated']} · 移除 {d_counts['removed']}"
                if (d_counts['added'] or d_counts['updated'] or d_counts['removed'])
                else '内容与上一快照一致'
            )
        else:
            d_counts = {
                'added': len(entries),
                'updated': 0,
                'removed': 0,
                'unchanged': 0,
                'total_target': len(entries),
                'total_baseline': 0,
            }
            delta_text = f'首版收录 · {len(entries)} 份'

        prev_entries_by_stage[ver] = (sid, entries)
        chk = check_by_snap.get(sid)
        chk_out = None
        if chk:
            chk_out = {
                'check_name': chk['check_name'],
                'baseline_snapshot_id': chk.get('baseline_snapshot_id'),
                'quality_code': chk['quality_code'],
                'quality_text': chk['quality_text'],
                'quality_cls': chk['quality_cls'],
                'failed_checks': chk.get('failed_checks', 0),
                'inconclusive_checks': chk.get('inconclusive_checks', 0),
                'run_at': chk.get('run_at', ''),
            }
        out.append({
            'snapshot_id': sid,
            'nl_version': ver,
            'observed_at': str(doc.get('observed_at') or ''),
            'formal_root': str(doc.get('root') or ''),
            'file_count': len(entries),
            'view_counts': view_counts,
            'raw_versions': raw_versions,
            'prev_snapshot_id': prev_sid,
            'delta_counts': d_counts,
            'delta_text': delta_text,
            'latest_check': chk_out,
        })
    return out


def diff_formal_snapshots(
    work,
    vendor: str,
    library: str,
    target_snapshot_id: str | None = None,
    baseline_snapshot_id: str | None = None,
    *,
    nl_version: str | None = None,
) -> dict:
    """Compute structured link-level diff between two Formal snapshots of one library.

    When `target_snapshot_id` is omitted, selects the latest snapshot (in `nl_version` if given).
    When `baseline_snapshot_id` is omitted or `'auto'`, selects the immediately preceding snapshot
    in the same `nl_version` stage (if available).
    """
    work_path = Path(work)
    folder = library_folder(work_path, vendor, library)
    all_docs = _load_library_formal_docs(folder)
    if not all_docs:
        raise ValueError(f'{vendor}/{library} 尚未归档 Formal (NL) 快照')

    doc_by_id = {d['snapshot_id']: d for d in all_docs}
    scoped_docs = [d for d in all_docs if (not nl_version or d['doc']['version'] == nl_version)]
    if not scoped_docs:
        raise ValueError(f'{vendor}/{library} 未找到阶段 {nl_version} 的 Formal 快照')

    if target_snapshot_id:
        if target_snapshot_id not in doc_by_id:
            raise ValueError(f'目标 Formal 快照不存在: {target_snapshot_id}')
        target_item = doc_by_id[target_snapshot_id]
    else:
        target_item = scoped_docs[-1]

    t_ver = target_item['doc']['version']
    same_stage = [d for d in all_docs if d['doc']['version'] == t_ver]
    t_idx = next((i for i, d in enumerate(same_stage) if d['snapshot_id'] == target_item['snapshot_id']), -1)

    base_item = None
    if baseline_snapshot_id and baseline_snapshot_id not in ('auto', '__prev_snapshot__'):
        if baseline_snapshot_id not in doc_by_id:
            raise ValueError(f'基线 Formal 快照不存在: {baseline_snapshot_id}')
        base_item = doc_by_id[baseline_snapshot_id]
    elif t_idx > 0:
        base_item = same_stage[t_idx - 1]

    target_entries = _flatten_formal_doc_entries(target_item['doc'])
    base_entries = _flatten_formal_doc_entries(base_item['doc']) if base_item else []
    delta = _compute_snapshot_pair_delta(target_entries, base_entries) if base_item else {
        'counts': {
            'added': len(target_entries),
            'updated': 0,
            'removed': 0,
            'unchanged': 0,
            'total_target': len(target_entries),
            'total_baseline': 0,
        },
        'added': [
            {
                'change': 'INITIAL',
                'change_zh': '阶段首版',
                'view': e['view'],
                'filename': e['filename'],
                'link_path': e['link_path'],
                'full_nl_path': e['full_nl_path'],
                'old_raw_version': '',
                'new_raw_version': e['raw_version'],
                'old_resolved': '',
                'new_resolved': e['resolved'],
            }
            for e in target_entries
        ],
        'updated': [],
        'removed': [],
        'changed_items': [],
        'unchanged_count': 0,
    }
    if base_item is None:
        delta['changed_items'] = list(delta['added'])

    return {
        'vendor': vendor,
        'library': library,
        'nl_version': t_ver,
        'target_snapshot_id': target_item['snapshot_id'],
        'target_observed_at': target_item['doc']['observed_at'],
        'baseline_snapshot_id': base_item['snapshot_id'] if base_item else None,
        'baseline_nl_version': base_item['doc']['version'] if base_item else None,
        'baseline_observed_at': base_item['doc']['observed_at'] if base_item else None,
        'is_cross_stage': bool(base_item and base_item['doc']['version'] != t_ver),
        'has_baseline': base_item is not None,
        **delta,
    }


def _compute_promotion_readiness(work_path: Path, vendor: str, library: str, nl_version: str) -> dict:
    """Read-only comparison between signed-off (accepted) RAW revision(s) and current Formal NL stage.

    Supports both single-track libraries and multi-track (per-business_ip) libraries cleanly.
    """
    from .path_query import build_track_index_view

    q = PathDataQuery(work_path)
    try:
        idx = q.index(vendor, library)
    except (OSError, ValueError):
        idx = None
    if not idx:
        return {
            'accepted_revision': None,
            'compared_revision': None,
            'status': 'NO_RAW_REV',
            'status_text': '尚无合成有效版本',
            'status_cls': 'tag-inherited',
            'counts': {'aligned': 0, 'drifted': 0, 'missing_in_nl': 0, 'extra_in_nl': 0},
            'drifted_items': [],
            'missing_in_nl_items': [],
        }

    revs = list(idx.get('revisions') or ())
    if not revs:
        # Multi-track library: aggregate per-IP track alignment instead of falsely returning NO_RAW_REV!
        from .path_config import library_ip_config
        try:
            ip_list = list(library_ip_config(work_path, vendor, library).get('ip_list') or ())
            tracks = [{'business_ip': bip} for bip in ip_list if bip]
        except (OSError, ValueError):
            tracks = []
        folder = library_folder(work_path, vendor, library)
        agg_counts = {'aligned': 0, 'drifted': 0, 'missing_in_nl': 0, 'extra_in_nl': 0}
        drifted_all: list[dict] = []
        missing_all: list[dict] = []
        accepted_labels: list[str] = []
        compared_labels: list[str] = []
        any_track_rev = False
        all_accepted = True
        for tr in tracks:
            bip = tr['business_ip']
            try:
                t_idx, _, _ = build_track_index_view(folder, vendor, library, idx, bip)
                t_acc = acceptance_status(work_path, vendor, library, business_ip=bip)
            except (OSError, ValueError):
                continue
            t_revs = list((t_idx or {}).get('revisions') or ())
            t_acc_rev = t_acc.get('accepted_revision')
            t_target = t_acc_rev or (t_revs[-1] if t_revs else None)
            if not t_target:
                all_accepted = False
                continue
            any_track_rev = True
            compared_labels.append(f'{bip}:{t_target}')
            if t_acc_rev:
                accepted_labels.append(f'{bip}:{t_acc_rev}')
            else:
                all_accepted = False
            al = evaluate_formal_alignment(t_idx, t_target, nl_version=nl_version, max_items=40)
            c = al.get('counts') or {}
            for k in agg_counts:
                agg_counts[k] += int(c.get(k, 0))
            for it in (al.get('drifted_items') or []):
                if len(drifted_all) < 80:
                    drifted_all.append({**it, 'business_ip': bip})
            for it in (al.get('missing_in_nl_items') or []):
                if len(missing_all) < 80:
                    missing_all.append({**it, 'business_ip': bip})

        if not any_track_rev:
            return {
                'accepted_revision': None,
                'compared_revision': None,
                'status': 'NO_RAW_REV',
                'status_text': '尚无合成有效版本',
                'status_cls': 'tag-inherited',
                'counts': agg_counts,
                'drifted_items': [],
                'missing_in_nl_items': [],
            }
        pending = agg_counts['drifted'] + agg_counts['missing_in_nl']
        if not accepted_labels:
            st_code = 'UNACCEPTED_RAW'
            st_text = f'多轨 RAW 未签核 · 差 {pending} 项' if pending else '多轨 RAW 未签核 · 内容一致'
            st_cls = 'tag-inherited'
        elif pending == 0 and all_accepted:
            st_code = 'SYNCED'
            st_text = f'多轨已同步（{len(accepted_labels)} 轨）'
            st_cls = 'tag-new'
        elif pending == 0:
            st_code = 'UNACCEPTED_RAW'
            st_text = f'部分轨道未签核（已签 {len(accepted_labels)}/{len(compared_labels)}）· 内容一致'
            st_cls = 'tag-inherited'
        else:
            st_code = 'PENDING_PROMOTION'
            st_text = f'多轨待合入 {pending} 项（已签 {len(accepted_labels)}/{len(compared_labels)}）'
            st_cls = 'tag-partial'
        return {
            'accepted_revision': ', '.join(accepted_labels) if accepted_labels else None,
            'compared_revision': ', '.join(compared_labels),
            'status': st_code,
            'status_text': st_text,
            'status_cls': st_cls,
            'counts': agg_counts,
            'drifted_items': drifted_all,
            'missing_in_nl_items': missing_all,
            'extra_in_nl_items': [],
        }

    try:
        acc = acceptance_status(work_path, vendor, library)
    except (OSError, ValueError):
        acc = {}
    accepted_rev = acc.get('accepted_revision')
    target_rev = accepted_rev or revs[-1]
    al = evaluate_formal_alignment(idx, target_rev, nl_version=nl_version, max_items=80)
    cnts = al.get('counts') or {}
    pending = int(cnts.get('drifted', 0)) + int(cnts.get('missing_in_nl', 0))
    extra_n = int(cnts.get('extra_in_nl', 0))
    if not accepted_rev:
        st_code = 'UNACCEPTED_RAW'
        st_text = f'RAW 未签核 · 差 {pending} 项' if pending else 'RAW 未签核 · 内容一致'
        st_cls = 'tag-inherited'
    elif pending == 0:
        st_code = 'SYNCED'
        st_text = f'已同步 {accepted_rev}' + (f'（另含 {extra_n} 项多余链）' if extra_n else '')
        st_cls = 'tag-new'
    else:
        st_code = 'PENDING_PROMOTION'
        st_text = f'待合入 {pending} 项（{accepted_rev}）'
        st_cls = 'tag-partial'
    return {
        'accepted_revision': accepted_rev,
        'compared_revision': target_rev,
        'status': st_code,
        'status_text': st_text,
        'status_cls': st_cls,
        'counts': cnts,
        'drifted_items': al.get('drifted_items') or [],
        'missing_in_nl_items': al.get('missing_in_nl_items') or [],
        'extra_in_nl_items': al.get('extra_in_nl_items') or [],
    }


def build_formal_stage_overview(work, *, nl_version: str | None = None) -> dict:
    """Workspace-wide Formal (NL) Portal read model for one NL stage (defaults to latest stage)."""
    work_path = Path(work)
    stages = list_formal_stages(work_path)
    if not stages:
        return {
            'has_formal': False,
            'stages': [],
            'active_stage': None,
            'nl_version': None,
            'totals': {
                'libraries': 0,
                'files': 0,
                'snapshots': 0,
                'checked_libraries': 0,
                'pass_libraries': 0,
                'fail_libraries': 0,
                'warn_libraries': 0,
                'unchecked_libraries': 0,
                'pending_check_libraries': 0,
                'pending_promotion_libraries': 0,
                'external_links': 0,
                'standalone_files': 0,
                'unresolved': 0,
                'excluded': 0,
            },
            'libraries': [],
            'external_links': [],
            'standalone_files': [],
            'unresolved_items': [],
            'issue_groups': [],
            'excluded_paths': [],
            'view_totals': {},
            'vendors': [],
        }

    stage_by_ver = {s['nl_version']: s for s in stages}
    active_ver = nl_version if (nl_version and nl_version in stage_by_ver) else stages[-1]['nl_version']
    active_stage = stage_by_ver[active_ver]

    cfg = load_work_config(work_path) or {}
    libs_cfg = cfg.get('libraries') if isinstance(cfg.get('libraries'), dict) else {}

    ws_health = summarize_workspace_formal_health(work_path, nl_version=active_ver, max_items=500)
    nl_only_items = ws_health.get('nl_only_items') or []
    external_links = [x for x in nl_only_items if x.get('kind') in ('NL_ONLY:LINK', 'NL_ONLY:DIRECTORY_LINK')]
    standalone_files = [x for x in nl_only_items if x.get('kind') == 'NL_ONLY:FILE']
    unresolved_items = ws_health.get('unresolved_items') or []
    excluded_paths = [x for x in nl_only_items if x.get('kind') == 'NL_ONLY:EXCLUDED']
    nl_only_counts = ws_health['totals']['nl_only_counts']

    lib_rows: list[dict] = []
    view_totals: Counter = Counter()
    pass_cnt = fail_cnt = warn_cnt = unchecked_cnt = pending_promo_cnt = pending_chk_cnt = 0
    total_files = total_snaps = 0

    for vendor, library, folder in _iter_library_folders(work_path):
        snaps = list_library_formal_snapshots(work_path, vendor, library, nl_version=active_ver)
        if not snaps:
            continue
        latest = snaps[-1]
        total_files += latest['file_count']
        total_snaps += len(snaps)
        for v, c in (latest.get('view_counts') or {}).items():
            view_totals[v] += int(c)

        v_cfg = libs_cfg.get(vendor) if isinstance(libs_cfg.get(vendor), dict) else {}
        l_cfg = v_cfg.get(library) if isinstance(v_cfg.get(library), dict) else {}
        ip_type = str(l_cfg.get('ip_type') or '').strip()

        chk = latest.get('latest_check')
        if chk is None:
            # Fall back to newest formal check for this stage even if run on an older snapshot
            all_fcs = list_formal_checks(work_path, vendor, library, nl_version=active_ver)
            if all_fcs:
                top = all_fcs[0]
                chk = {
                    'check_name': top['check_name'],
                    'baseline_snapshot_id': top.get('baseline_snapshot_id'),
                    'quality_code': top['quality_code'],
                    'quality_text': top['quality_text'],
                    'quality_cls': top['quality_cls'],
                    'failed_checks': top.get('failed_checks', 0),
                    'inconclusive_checks': top.get('inconclusive_checks', 0),
                    'run_at': top.get('run_at', ''),
                    'is_stale_snapshot': top.get('snapshot_id') != latest['snapshot_id'],
                }
        else:
            chk = {**chk, 'is_stale_snapshot': False}

        if chk is None or chk.get('is_stale_snapshot'):
            pending_chk_cnt += 1
            unchecked_cnt += 1
        elif chk['quality_code'] == 'FAIL':
            fail_cnt += 1
        elif chk['quality_code'] == 'SCOPE_PASS':
            pass_cnt += 1
        else:
            warn_cnt += 1

        promo = _compute_promotion_readiness(work_path, vendor, library, active_ver)
        if promo['status'] == 'PENDING_PROMOTION':
            pending_promo_cnt += 1

        lib_rows.append({
            'vendor': vendor,
            'library': library,
            'ip_type': ip_type,
            'nl_version': active_ver,
            'latest_snapshot_id': latest['snapshot_id'],
            'prev_snapshot_id': latest.get('prev_snapshot_id'),
            'snapshot_count': len(snaps),
            'observed_at': latest['observed_at'],
            'formal_root': latest['formal_root'],
            'file_count': latest['file_count'],
            'view_counts': latest['view_counts'],
            'raw_versions': latest['raw_versions'],
            'delta_counts': latest['delta_counts'],
            'delta_text': latest['delta_text'],
            'latest_check': chk,
            'promotion': promo,
        })

    # Sort: failed formal checks first, then recently observed, then vendor/library
    def _lib_sort_key(row: dict):
        chk = row.get('latest_check')
        prio = 0 if (chk and chk['quality_code'] == 'FAIL') else (1 if (chk and chk['quality_code'] not in ('SCOPE_PASS', 'PASS')) else 2)
        return (prio, row['vendor'], row['library'])

    lib_rows.sort(key=_lib_sort_key)

    return {
        'has_formal': True,
        'stages': stages,
        'active_stage': active_stage,
        'nl_version': active_ver,
        'totals': {
            'libraries': len(lib_rows),
            'files': total_files,
            'snapshots': total_snaps,
            'checked_libraries': len(lib_rows) - unchecked_cnt,
            'pass_libraries': pass_cnt,
            'fail_libraries': fail_cnt,
            'warn_libraries': warn_cnt,
            'unchecked_libraries': unchecked_cnt,
            'pending_check_libraries': pending_chk_cnt,
            'pending_promotion_libraries': pending_promo_cnt,
            'external_links': sum(nl_only_counts.get(kind, 0) for kind in ('NL_ONLY:LINK', 'NL_ONLY:DIRECTORY_LINK')),
            'standalone_files': nl_only_counts.get('NL_ONLY:FILE', 0),
            'unresolved': ws_health['totals']['unresolved'],
            'excluded': ws_health['totals']['excluded'],
        },
        'libraries': lib_rows,
        'external_links': external_links,
        'standalone_files': standalone_files,
        'unresolved_items': unresolved_items,
        'issue_groups': ws_health['issue_groups'],
        'excluded_paths': excluded_paths,
        'view_totals': dict(sorted(view_totals.items())),
        'vendors': sorted({r['vendor'] for r in lib_rows}),
    }


def build_library_formal_workspace(
    work,
    vendor: str,
    library: str,
    *,
    nl_version: str | None = None,
    snapshot_id: str | None = None,
    baseline_snapshot_id: str | None = None,
) -> dict:
    """Un-flattened structured Formal (NL) management view for one library."""
    work_path = Path(work)
    folder = library_folder(work_path, vendor, library)
    all_snaps = list_library_formal_snapshots(work_path, vendor, library)
    snap_by_id = {s['snapshot_id']: s for s in all_snaps}
    if snapshot_id and snapshot_id not in snap_by_id:
        raise ValueError(f'Formal 快照不存在: {snapshot_id}')
    if not all_snaps:
        return {
            'has_formal': False,
            'vendor': vendor,
            'library': library,
            'stages': [],
            'nl_version': nl_version,
            'active_snapshot': None,
            'snapshots': [],
            'files': [],
            'views': [],
            'raw_versions': [],
            'snapshot_diff': None,
            'promotion': None,
            'active_check': None,
            'checks': [],
        }

    stages_available = sorted({s['nl_version'] for s in all_snaps}, key=_stage_sort_key)

    if snapshot_id:
        active_snap = snap_by_id[snapshot_id]
        active_ver = active_snap['nl_version']
        if nl_version and active_ver != nl_version:
            raise ValueError(f'Formal 快照 {snapshot_id} 属于 {active_ver}，与指定阶段 {nl_version} 不一致')
    else:
        if nl_version and nl_version not in stages_available:
            raise ValueError(f'{vendor}/{library} 未找到阶段 {nl_version} 的 Formal 快照')
        active_ver = nl_version or stages_available[-1]
        stage_snaps = [s for s in all_snaps if s['nl_version'] == active_ver]
        active_snap = stage_snaps[-1]

    stage_snaps = [s for s in all_snaps if s['nl_version'] == active_ver]
    from .formal_checks import resolve_formal_snapshot
    snap_path, doc = resolve_formal_snapshot(folder, vendor, library, snapshot_id=active_snap['snapshot_id'])
    entries = _flatten_formal_doc_entries(doc)
    facts_lookup = _load_cached_facts_lookup(folder)

    # Diff against selected baseline or previous snapshot in same stage
    diff_res = diff_formal_snapshots(
        work_path,
        vendor,
        library,
        target_snapshot_id=active_snap['snapshot_id'],
        baseline_snapshot_id=baseline_snapshot_id or 'auto',
        nl_version=active_ver,
    )
    change_by_link: dict[tuple[str, str], dict] = {}
    for ch in (diff_res.get('added') or []) + (diff_res.get('updated') or []):
        change_by_link[(ch['view'], ch['link_path'])] = ch

    enriched_files = []
    all_macros: set[str] = set()
    all_corners: set[str] = set()
    for e in entries:
        ef = _enrich_formal_entry_specs(e, facts_lookup)
        ch = change_by_link.get((e['view'], e['link_path']))
        if ch:
            ef['delta_change'] = ch['change']
            ef['delta_change_zh'] = ch['change_zh']
            ef['old_raw_version'] = ch.get('old_raw_version') or ''
        else:
            ef['delta_change'] = 'UNCHANGED' if diff_res['has_baseline'] else 'INITIAL'
            ef['delta_change_zh'] = '沿用不变' if diff_res['has_baseline'] else '阶段首版'
            ef['old_raw_version'] = e['raw_version'] if diff_res['has_baseline'] else ''
        all_macros.update(ef['macros'])
        if ef['corner']:
            all_corners.add(ef['corner'])
        enriched_files.append(ef)

    checks = list_formal_checks(work_path, vendor, library, nl_version=active_ver)
    active_check = next((check for check in checks if check['snapshot_id'] == active_snap['snapshot_id']), None)
    promo = _compute_promotion_readiness(work_path, vendor, library, active_ver)

    # Baseline candidates: all other snapshots of this library (same stage first, then cross-stage)
    baseline_candidates = [
        {
            'snapshot_id': s['snapshot_id'],
            'nl_version': s['nl_version'],
            'observed_at': s['observed_at'],
            'file_count': s['file_count'],
            'is_same_stage': s['nl_version'] == active_ver,
        }
        for s in reversed(all_snaps)
        if s['snapshot_id'] != active_snap['snapshot_id']
    ]

    return {
        'has_formal': True,
        'vendor': vendor,
        'library': library,
        'stages': stages_available,
        'nl_version': active_ver,
        'active_snapshot': active_snap,
        'snapshots': stage_snaps,
        'all_snapshots': all_snaps,
        'baseline_candidates': baseline_candidates,
        'files': enriched_files,
        'views': sorted({f['view'] for f in enriched_files}),
        'raw_versions': sorted({f['raw_version'] for f in enriched_files}),
        'macros': sorted(all_macros),
        'corners': sorted(all_corners),
        'snapshot_diff': diff_res,
        'promotion': promo,
        'active_check': active_check,
        'checks': checks,
    }


def query_formal_assets(
    work,
    *,
    nl_version: str | None = None,
    q: str = '',
    vendor: str = '',
    library: str = '',
    view: str = '',
    corner: str = '',
    macro: str = '',
    include_external: bool = True,
    limit: int | None = 100,
) -> dict:
    """Downstream staff cross-library search over official Formal (NL) assets.

    Strictly searches ONLY official Formal (NL) latest snapshots in the selected stage
    (plus optional external non-RAW symlinks); never leaks unapproved RAW review drafts.
    """
    work_path = Path(work)
    stages = list_formal_stages(work_path)
    if not stages:
        return {
            'nl_version': nl_version,
            'stages': [],
            'total_scanned': 0,
            'matched_count': 0,
            'items': [],
            'external_matches': [],
            'facets': {'vendors': [], 'views': [], 'corners': []},
        }

    stage_vers = [s['nl_version'] for s in stages]
    active_ver = nl_version if (nl_version and nl_version in stage_vers) else stage_vers[-1]

    q_toks = [t for t in str(q or '').strip().lower().split() if t]
    v_f = str(vendor or '').strip()
    l_f = str(library or '').strip()
    view_f = str(view or '').strip().upper()
    corner_f = str(corner or '').strip().lower()
    macro_f = str(macro or '').strip().lower()
    cap = None if limit is None else max(1, min(1000, int(limit or 100)))

    matched: list[dict] = []
    total_scanned = 0
    vendors_seen: set[str] = set()
    views_seen: set[str] = set()
    corners_seen: set[str] = set()

    for vname, lname, folder in _iter_library_folders(work_path):
        if v_f and vname != v_f:
            continue
        if l_f and lname != l_f:
            continue
        docs = _load_library_formal_docs(folder, nl_version=active_ver)
        if not docs:
            continue
        latest_item = docs[-1]
        entries = _flatten_formal_doc_entries(latest_item['doc'])
        if not entries:
            continue
        vendors_seen.add(vname)
        facts_lookup = _load_cached_facts_lookup(folder)
        fcs = list_formal_checks(work_path, vname, lname, nl_version=active_ver)
        current_check = next((check for check in fcs if check['snapshot_id'] == latest_item['snapshot_id']), None)
        chk_quality = current_check['quality_text'] if current_check else '未体检'
        chk_code = current_check['quality_code'] if current_check else 'UNCHECKED'

        for e in entries:
            total_scanned += 1
            views_seen.add(e['view'])
            if view_f and e['view'].upper() != view_f:
                continue
            ef = _enrich_formal_entry_specs(e, facts_lookup)
            if ef['corner']:
                corners_seen.add(ef['corner'])
            if corner_f and corner_f not in (ef['corner'] or '').lower() and corner_f not in ef['filename'].lower():
                continue
            if macro_f:
                hay_m = ' '.join(ef['macros'] + ef['pins_sample'] + [ef['filename']]).lower()
                if macro_f not in hay_m:
                    continue
            if q_toks:
                hay = ' '.join([
                    vname,
                    lname,
                    ef['view'],
                    ef['filename'],
                    ef['link_path'],
                    ef['full_nl_path'],
                    ef['raw_version'],
                    ef['corner'],
                    ' '.join(ef['macros']),
                    ' '.join(ef['macro_sizes']),
                    ' '.join(ef['pins_sample']),
                ]).lower()
                if not all(tok in hay for tok in q_toks):
                    continue
            matched.append({
                'vendor': vname,
                'library': lname,
                'nl_version': active_ver,
                'snapshot_id': latest_item['snapshot_id'],
                'view': ef['view'],
                'filename': ef['filename'],
                'link_path': ef['link_path'],
                'full_nl_path': ef['full_nl_path'],
                'raw_version': ef['raw_version'],
                'resolved': ef['resolved'],
                'corner': ef['corner'],
                'macros': ef['macros'],
                'macro_count': ef['macro_count'],
                'macro_sizes': ef['macro_sizes'],
                'pin_count': ef['pin_count'],
                'pins_sample': ef['pins_sample'],
                'has_facts': ef['has_facts'],
                'check_quality': chk_quality,
                'check_code': chk_code,
            })

    external_matches: list[dict] = []
    if include_external and not v_f and not l_f and not view_f and not corner_f and not macro_f:
        ws_h = summarize_workspace_formal_health(work_path, nl_version=active_ver, max_items=500)
        for x in (ws_h.get('nl_only_items') or []):
            if x.get('kind') not in ('NL_ONLY:LINK', 'NL_ONLY:DIRECTORY_LINK'):
                continue
            if q_toks:
                hay = f"{x.get('path', '')} {x.get('target', '')} {x.get('resolved', '')}".lower()
                if not all(tok in hay for tok in q_toks):
                    continue
            external_matches.append(x)

    return {
        'nl_version': active_ver,
        'stages': stage_vers,
        'total_scanned': total_scanned,
        'matched_count': len(matched),
        'truncated': cap is not None and len(matched) > cap,
        'items': matched if cap is None else matched[:cap],
        'external_matches': external_matches[:50],
        'facets': {
            'vendors': sorted(vendors_seen),
            'views': sorted(views_seen),
            'corners': sorted(corners_seen),
        },
    }


def build_formal_filelist(
    work,
    *,
    nl_version: str | None = None,
    q: str = '',
    vendor: str = '',
    library: str = '',
    view: str = '',
    corner: str = '',
    macro: str = '',
) -> tuple[str, dict]:
    """Generate an EDA-ready newline-separated Formal NL absolute filelist for downstream engineers."""
    res = query_formal_assets(
        work,
        nl_version=nl_version,
        q=q,
        vendor=vendor,
        library=library,
        view=view,
        corner=corner,
        macro=macro,
        include_external=False,
        limit=None,
    )
    lines = [
        f"# AI LIB Formal (NL) Official Filelist · Stage: {res.get('nl_version') or 'N/A'}",
        f"# Filters: vendor={vendor or '*'} library={library or '*'} view={view or '*'} corner={corner or '*'} macro={macro or '*'} q={q or '*'}",
        f"# Matched files: {res['matched_count']}",
    ]
    seen: set[str] = set()
    for item in res['items']:
        p = item['full_nl_path']
        if p and p not in seen:
            seen.add(p)
            lines.append(p)
    return '\n'.join(lines) + '\n', res
