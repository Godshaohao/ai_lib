"""Formal (NL) L1 symlink tree discovery, link-cache verification, and issue scoping (Layer 1).

Extracted from `sources/root_inventory.py` so RAW delivery scanning and Formal (NL)
symlink observation evolve cleanly without bloating a single 1,150+ LOC file.
"""
from __future__ import annotations

from collections import defaultdict
import json
import os
from pathlib import Path
import re
import stat as stat_mod

from ai_lib_qor.versions.runtime import check_cancel
from .layout import SAFE
from .minimal_delivery import version_date
from .timestamps import utc_text


def _version_directory(name: str) -> bool:
    return bool(SAFE.fullmatch(name)) and (
        not re.match(r'^\d{8}(?:$|[_-])', name) or version_date(name) is not None
    )


def _formal_link_cache_path(out: Path, nl_version: str) -> Path:
    tok = re.sub(r'[^A-Za-z0-9._-]+', '_', str(nl_version or 'NL')).strip('_') or 'NL'
    return out / f'.formal_link_cache_{tok}.json'


def _load_formal_link_cache(out: Path, nl_version: str, root_str: str) -> dict[str, tuple[str, str]]:
    """Load rebuildable L1 Formal symlink resolution cache (strictly advisory; verified via single lstat)."""
    cpath = _formal_link_cache_path(out, nl_version)
    if not cpath.is_file() or cpath.is_symlink():
        return {}
    try:
        doc = json.loads(cpath.read_text(encoding='utf-8'))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(doc, dict) or doc.get('version') != '1' or doc.get('nl_root') != root_str:
        return {}
    raw_links = doc.get('links')
    if not isinstance(raw_links, dict):
        return {}
    out_map: dict[str, tuple[str, str]] = {}
    for rel, pair in raw_links.items():
        if isinstance(rel, str) and isinstance(pair, list) and len(pair) == 2 and all(isinstance(x, str) for x in pair):
            out_map[rel] = (pair[0], pair[1])
    return out_map


def _raw_library_scopes(paths, roots):
    scopes = set()
    for path in paths:
        for root in roots:
            if path.is_relative_to(root):
                parts = path.relative_to(root).parts
                if len(parts) >= 2 and all(SAFE.fullmatch(part) and part not in ('.', '..') for part in parts[:2]):
                    scopes.add(parts[:2])
    return scopes


def _walk_formal_files(root, raw_roots, link_roots, scope, excluded, independent, record_issue, cancel_event):
    """Yield NL paths, plus a RAW entry path for files reached via a directory link."""
    ip = root / 'IP'
    try:
        ip_mode = ip.lstat().st_mode
    except FileNotFoundError:
        scan_root = root
    except OSError as exc:
        record_issue(ip, None, None, 'DIRECTORY_ERROR', f'无法读取 NL IP 入口: {exc}')
        return
    else:
        if not stat_mod.S_ISDIR(ip_mode):
            record_issue(ip, None, None, 'DIRECTORY_ERROR', 'NL IP 入口必须为普通目录')
            return
        scan_root = ip

    allowed = (*raw_roots, *link_roots)
    pending = [(scan_root, scan_root, None, frozenset((scan_root,)))]
    while pending:
        logical, directory, raw_dir, ancestors = pending.pop()
        check_cancel(cancel_event, 'L1 Formal 盘点已由用户终止')
        try:
            with os.scandir(directory) as entries:
                children = sorted(entries, key=lambda entry: entry.name)
        except OSError as exc:
            record_issue(logical, str(raw_dir) if raw_dir is not None else None, None,
                         'DIRECTORY_ERROR', f'NL 目录不可读取: {exc}')
            continue

        subdirs = []
        for index, entry in enumerate(children):
            if index % 256 == 0:
                check_cancel(cancel_event, 'L1 Formal 盘点已由用户终止')
            path = logical / entry.name
            rel = path.relative_to(root).as_posix()
            if rel in excluded:
                independent.append((rel, '', '', 'NL_ONLY:EXCLUDED'))
                continue
            actual = Path(entry.path)
            source = raw_dir / entry.name if raw_dir is not None else None
            target = str(source) if source is not None else None
            try:
                if entry.is_dir(follow_symlinks=False):
                    subdirs.append((path, actual, source, ancestors | {actual}))
                    continue
                if not entry.is_symlink():
                    yield path, source
                    continue
                is_link_dir = entry.is_dir()
            except OSError as exc:
                if target is None:
                    try:
                        target = os.readlink(actual)
                    except OSError:
                        pass
                record_issue(path, target, str(actual),
                             'DIRECTORY_ERROR', f'无法读取 NL 目录成员: {exc}')
                continue
            if not is_link_dir:
                yield path, source
                continue

            try:
                link_text = os.readlink(actual)
                target = target or link_text
                textual = Path(os.path.normpath(actual.parent / link_text))
                resolved = actual.resolve(strict=True)
            except (OSError, ValueError, RuntimeError) as exc:
                record_issue(path, target, None, 'DIRECTORY_SYMLINK', f'NL 目录链接无法展开: {exc}')
                continue

            source = source or (textual if _raw_library_scopes((textual,), raw_roots) else resolved)
            owners = _raw_library_scopes((source,), raw_roots)
            if scope and owners and scope not in owners:
                continue
            if not owners and not any(resolved.is_relative_to(raw) for raw in raw_roots):
                independent.append((path.relative_to(root).as_posix(), target, str(resolved), 'NL_ONLY:DIRECTORY_LINK'))
                continue
            if not owners or not any(resolved.is_relative_to(raw) for raw in allowed):
                if owners:
                    record_issue(path, str(source), str(resolved), 'RAW_EXTERNAL_TARGET',
                                 'RAW 目录软链的最终目标位于已配置来源路径之外')
                else:
                    record_issue(path, target, str(resolved), 'DIRECTORY_SYMLINK', 'NL 目录链接范围无法确认')
                continue
            if resolved in ancestors:
                record_issue(path, str(source), str(resolved), 'DIRECTORY_CYCLE', 'NL 目录链接循环')
                continue
            subdirs.append((path, resolved, source, ancestors | {resolved}))
        pending.extend(reversed(subdirs))


def _inventory_formal(
    root,
    lookup,
    nl_version,
    unresolved,
    independent,
    *,
    raw_roots=(),
    link_roots=(),
    excluded=(),
    version_failures=None,
    registered_versions=(),
    scope_vendor=None,
    scope_library=None,
    link_cache=None,
    next_link_cache=None,
    formal_stats=None,
    cancel_event=None,
    now_fn=None,
):
    groups = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    scope = (scope_vendor, scope_library) if scope_library else None
    scope_dirs = [(raw / scope_vendor / scope_library).resolve() for raw in raw_roots] if scope_library else []
    cache_in = link_cache if isinstance(link_cache, dict) else {}
    fast_verified = 0
    full_resolved = 0

    def record_issue(path, target, resolved, reason, message):
        rel = path.relative_to(root).as_posix()
        unresolved.append({'path': rel, 'target': target, 'resolved': resolved, 'reason': reason, 'detail': message})

    for path, projected_source in _walk_formal_files(
        root, raw_roots, link_roots, scope, excluded, independent, record_issue, cancel_event,
    ):
        rel = path.relative_to(root).as_posix()
        if projected_source is None and not path.is_symlink():
            if path.is_file():
                independent.append((rel, '', str(path), 'NL_ONLY:FILE'))
            continue
        try:
            # A file reached through a directory link has no individual NL readlink value.
            target = str(projected_source) if projected_source is not None else os.readlink(path)
        except OSError as exc:
            record_issue(path, None, None, 'READLINK_ERROR', str(exc))
            continue

        textual_str = os.path.normpath(path.parent / target)
        textual = Path(textual_str)
        owners = _raw_library_scopes((textual,), raw_roots)
        if scope and owners and scope not in owners:
            continue
        resolved = None
        resolved_str = None

        # Safe single-lstat fast path: if (rel, target) was previously resolved directly to textual_str
        # AND textual_str is STILL an existing regular file (1 lstat syscall vs 10-15 resolve syscalls!),
        # reuse canonical resolution without full multi-hop Path.resolve(strict=True).
        cached_pair = cache_in.get(rel)
        if projected_source is None and cached_pair is not None and cached_pair[0] == target and cached_pair[1] == textual_str:
            try:
                st = os.lstat(textual_str)
                if stat_mod.S_ISREG(st.st_mode):
                    resolved = textual
                    resolved_str = textual_str
                    fast_verified += 1
            except OSError:
                resolved = None

        if resolved is None:
            full_resolved += 1
            try:
                resolved = path.resolve(strict=True)
                if not resolved.is_file():
                    raise OSError('目标不是普通文件')
                resolved_str = str(resolved)
            except (OSError, RuntimeError) as exc:
                record_issue(path, target, None, 'UNRESOLVED', str(exc))
                continue

        if projected_source is None and next_link_cache is not None and resolved_str == textual_str:
            next_link_cache[rel] = [target, resolved_str]

        # Direct references identify the RAW path even when multiple aliases share its target.
        direct = {item for item in lookup.get(textual_str, ()) if item[-2] == textual_str}
        matches = {item for item in direct if item[-1] == resolved_str} if direct else lookup.get(resolved_str, ())
        if direct and not matches:
            record_issue(path, target, resolved_str, 'RAW_TARGET_CHANGED', '当前目标与归档的 RAW 链接证据不同')
            continue
        if not direct and scope_dirs and any(textual.is_relative_to(raw) for raw in raw_roots) and not any(
            textual.is_relative_to(raw / scope_vendor / scope_library) or textual.is_relative_to(scope_d)
            for raw, scope_d in zip(raw_roots, scope_dirs)
        ):
            continue
        if not matches and not any(resolved.is_relative_to(raw) or textual.is_relative_to(raw) for raw in raw_roots):
            independent.append((rel, target, resolved_str, 'NL_ONLY:LINK'))
            continue
        if len(matches) != 1:
            reason, detail = (
                ('AMBIGUOUS', '同一目标匹配到多个已登记来源')
                if matches else _unmatched_formal_reason(
                    textual, resolved, raw_roots, link_roots, version_failures or {}, registered_versions,
                )
            )
            record_issue(path, target, resolved_str, reason, detail)
            continue
        (vendor, library, version, view, raw_path, _), = matches
        link = {'path': rel, 'target': target, 'resolved': resolved_str}
        if raw_path != resolved_str:
            link['raw_path'] = raw_path
        groups[(vendor, library)][view][version].append(link)
    if isinstance(formal_stats, dict):
        formal_stats['formal_links_fast_verified'] = fast_verified
        formal_stats['formal_links_full_resolved'] = full_resolved
    at = (now_fn or utc_text)()
    return [
        {
            'version': nl_version,
            'vendor': vendor,
            'library': library,
            'root': str(root),
            'observed_at': at,
            'views': {v: dict(sorted(versions.items())) for v, versions in sorted(views.items())},
        }
        for (vendor, library), views in sorted(groups.items())
    ]


def _raw_issue_sources(paths, roots, *, directory=False):
    sources = set()
    for path in paths:
        for root in roots:
            if not path.is_relative_to(root):
                continue
            parts = path.relative_to(root).parts
            if len(parts) >= 2 and all(SAFE.fullmatch(part) for part in parts[:2]):
                version = parts[2] if len(parts) >= (3 if directory else 4) and _version_directory(parts[2]) else ''
                sources.add((*parts[:2], version))
    return sources


def _unmatched_formal_reason(textual, resolved, raw_roots, link_roots, version_failures, registered):
    candidates = _raw_issue_sources((textual,), raw_roots) or _raw_issue_sources((resolved,), raw_roots)
    if candidates and not any(resolved.is_relative_to(root) for root in (*raw_roots, *link_roots)):
        return 'RAW_EXTERNAL_TARGET', 'RAW 逻辑路径的最终目标位于已配置来源路径之外'
    failures = sorted({version_failures[key] for key in candidates if key in version_failures})
    if failures:
        return 'RAW_VERSION_INCOMPLETE', failures[0]
    if candidates and all(not key[2] for key in candidates):
        return 'RAW_UNVERSIONED', '目标位于库根，缺少版本目录'
    if candidates and candidates.isdisjoint(registered):
        return 'RAW_VERSION_UNREGISTERED', '当前没有对应的已登记 RAW Delivery'
    if candidates:
        return 'RAW_MEMBER_NOT_ARCHIVED', '已登记交付未包含该文件，检查交付清单和忽略配置'
    return 'UNMATCHED', '没有找到可核对的 RAW 来源路径'


def _formal_issue_scopes(root, unresolved, raw_roots, lookup):
    blocked = set()
    stage_blocked = False
    problem_paths = set()
    for issue in unresolved:
        path = root / issue['path']
        problem_paths.add(path)
        paths = []
        if issue['target']:
            paths.append(Path(os.path.normpath(path.parent / issue['target'])))
        if issue['resolved']:
            paths.append(Path(issue['resolved']))
        sources = _raw_issue_sources(paths, raw_roots, directory=issue['reason'].startswith('DIRECTORY_'))
        indexed = {item[:3] for p in paths for item in lookup.get(str(p), ())}
        sources.update(indexed)
        owners = {item[:2] for item in sources}
        issue['sources'] = [
            {'vendor': vendor, 'library': library, 'version': version}
            for vendor, library, version in sorted(sources)
        ]
        blocked.update(owners)
        if not owners:
            stage_blocked = True
    return blocked, stage_blocked, problem_paths


def _formal_snapshot_touches_issue(snapshot, problem_paths):
    root = Path(snapshot['root'])
    for versions in snapshot['views'].values():
        for links in versions.values():
            for link in links:
                path = root / link['path']
                if path in problem_paths or any(parent in problem_paths for parent in path.parents):
                    return True
    return False
