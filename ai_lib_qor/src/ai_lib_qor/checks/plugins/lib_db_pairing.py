"""Manifest-level bidirectional pairing check between effective LIBERTY (.lib) and DB (.db) files.

Strictly zero disk reading of `.db` binary files or `.lib` contents — operates purely on
`ctx['target']` member paths of the target effective revision.
"""
import fnmatch
from pathlib import Path

from ._path_context import extract_lib_db_context_key


def _matches_any(rel_path: str, patterns: list[str]) -> bool:
    if not patterns:
        return False
    name = Path(rel_path).name
    for pat in patterns:
        if fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(rel_path, pat):
            return True
    return False


def _canonical_stem(
    rel_path: str,
    *,
    view: str,
    match_scope: str = 'basename',
    strip_suffixes: list[str] | None = None,
    extra_trim: list[str] | None = None,
    case_sensitive: bool = False,
    context_path: str | None = None,
) -> str:
    raw = Path(rel_path).name if match_scope in ('basename', 'context_basename') else rel_path.replace('\\', '/')
    s = raw
    for suf in (strip_suffixes or ['.gz']):
        if suf and s.lower().endswith(suf.lower()):
            s = s[:-len(suf)]
    ext = '.lib' if view == 'LIBERTY' else '.db'
    if s.lower().endswith(ext):
        s = s[:-len(ext)]
    for trim in (extra_trim or []):
        if trim and s.lower().endswith(trim.lower()):
            s = s[:-len(trim)]
    base = s if case_sensitive else s.casefold()
    if match_scope == 'context_basename':
        ctx_key = extract_lib_db_context_key(rel_path) or (extract_lib_db_context_key(context_path) if context_path else ())
        if ctx_key:
            return '/'.join(ctx_key) + ' :: ' + base
    return base


def run_lib_db_pairing(ctx: dict) -> dict:
    """Verify 1:1 naming/presence correspondence between LIBERTY (.lib) and DB (.db) in target."""
    target = ctx.get('target') or {}
    params = (ctx.get('plugin_params') or {}).get('LIB_DB_PAIRING') or {}
    explicit = bool(ctx.get('explicit_plugins'))

    ignore_patterns = [str(p) for p in (params.get('ignore_patterns') or []) if str(p).strip()]
    match_scope = str(params.get('match_scope') or 'auto').strip().lower()
    if match_scope not in ('auto', 'basename', 'context_basename', 'relative_path'):
        match_scope = 'auto'
    strip_suffixes = list(params.get('strip_suffixes') or ['.gz'])
    lib_trim = list(params.get('lib_suffix_trim') or [])
    db_trim = list(params.get('db_suffix_trim') or [])
    case_sensitive = bool(params.get('case_sensitive', False))
    strict_orphan_db = bool(params.get('strict_orphan_db', False))
    require_db = params.get('require_db')

    lib_paths = sorted(
        path for (view, path) in target
        if view == 'LIBERTY' and not _matches_any(path, ignore_patterns)
    )
    db_paths = sorted(
        path for (view, path) in target
        if view == 'DB' and not _matches_any(path, ignore_patterns)
    )

    if not lib_paths and not db_paths:
        return {'checks': []}

    # Incremental delivery awareness: skip re-failing untouched .lib/.db on e.g. LEF/README-only patches.
    delta_info = ctx.get('delta_info') if isinstance(ctx.get('delta_info'), dict) else {}
    changed_views = set(delta_info.get('changed_views') or ())
    if delta_info.get('is_incremental') and not explicit and not (changed_views & {'LIBERTY', 'DB'}):
        return {
            'checks': [{
                'check_id': 'LIB_DB_PAIRING',
                'scope_file_keys': sorted(set(lib_paths) | set(db_paths))[:20],
                'result': 'PASS',
                'severity': 'INFO',
                'coverage': 'MANIFEST',
                'facts_refs': [],
                'detail': f'本批为增量交付（变动视图：{", ".join(sorted(changed_views)) or "无"}），未涉及 .lib/.db（沿用上版），无需重复核验',
                'findings': [],
            }],
        }

    # Auto-applicability: if a library has .lib but zero .db, only enforce when require_db=True or explicitly requested.
    if lib_paths and not db_paths and not require_db and not explicit:
        return {'checks': []}

    def _link_for(view: str, path: str) -> str | None:
        entry = target.get((view, path))
        return str(entry.get('link_path') or '') if isinstance(entry, dict) and entry.get('link_path') else None

    def _bucket(scope_mode: str):
        l_map: dict[str, list[str]] = {}
        for p in lib_paths:
            st = _canonical_stem(
                p, view='LIBERTY', match_scope=scope_mode,
                strip_suffixes=strip_suffixes, extra_trim=lib_trim,
                case_sensitive=case_sensitive, context_path=_link_for('LIBERTY', p),
            )
            l_map.setdefault(st, []).append(p)
        d_map: dict[str, list[str]] = {}
        for p in db_paths:
            st = _canonical_stem(
                p, view='DB', match_scope=scope_mode,
                strip_suffixes=strip_suffixes, extra_trim=db_trim,
                case_sensitive=case_sensitive, context_path=_link_for('DB', p),
            )
            d_map.setdefault(st, []).append(p)
        return l_map, d_map

    context_promoted = False
    if match_scope == 'auto':
        lib_by_stem, db_by_stem = _bucket('basename')
        has_base_dup = any(len(v) > 1 for v in lib_by_stem.values()) or any(len(v) > 1 for v in db_by_stem.values())
        if has_base_dup:
            ctx_lib, ctx_db = _bucket('context_basename')
            base_dup_cnt = sum(1 for v in lib_by_stem.values() if len(v) > 1) + sum(1 for v in db_by_stem.values() if len(v) > 1)
            ctx_dup_cnt = sum(1 for v in ctx_lib.values() if len(v) > 1) + sum(1 for v in ctx_db.values() if len(v) > 1)
            if ctx_dup_cnt < base_dup_cnt:
                lib_by_stem, db_by_stem = ctx_lib, ctx_db
                context_promoted = True
    else:
        lib_by_stem, db_by_stem = _bucket(match_scope)

    lib_stems = set(lib_by_stem)
    db_stems = set(db_by_stem)
    matched_stems = sorted(lib_stems & db_stems)
    missing_db_stems = sorted(lib_stems - db_stems)
    orphan_db_stems = sorted(db_stems - lib_stems)
    dup_lib = {k: v for k, v in lib_by_stem.items() if len(v) > 1}
    dup_db = {k: v for k, v in db_by_stem.items() if len(v) > 1}

    findings = []
    for st in missing_db_stems:
        for lp in lib_by_stem[st]:
            findings.append({
                'view': 'DB',
                'path': lp,
                'object_type': 'LIB_DB_PAIR',
                'object_name': Path(lp).name,
                'diff_type': 'MISSING_DB',
                'detail': f'存在 .lib 但缺少对应 .db（stem={st}）',
            })
    for st in orphan_db_stems:
        for dp in db_by_stem[st]:
            findings.append({
                'view': 'DB',
                'path': dp,
                'object_type': 'LIB_DB_PAIR',
                'object_name': Path(dp).name,
                'diff_type': 'ORPHAN_DB',
                'detail': f'独立 .db（当前无对应 .lib，可能位于其他目录或厂商仅交付 .db；stem={st}，供设计人员确认）',
            })
    for st, paths in sorted(dup_lib.items()):
        findings.append({
            'view': 'LIBERTY',
            'path': paths[0],
            'object_type': 'LIB_DB_PAIR',
            'object_name': st,
            'diff_type': 'DUPLICATE_LIB_STEM',
            'detail': f'多个 .lib 映射到同一配对名 {st}: {", ".join(paths)}',
        })
    for st, paths in sorted(dup_db.items()):
        findings.append({
            'view': 'DB',
            'path': paths[0],
            'object_type': 'LIB_DB_PAIR',
            'object_name': st,
            'diff_type': 'DUPLICATE_DB_STEM',
            'detail': f'多个 .db 映射到同一配对名 {st}: {", ".join(paths)}',
        })

    scope_keys = sorted(set(lib_paths) | set(db_paths))
    summary_parts = [
        f'已配对 {len(matched_stems)} 组（.lib={len(lib_paths)}，.db={len(db_paths)}'
        + ('，已按目录上下文/金属层栈自动消歧' if context_promoted else '')
        + '）'
    ]

    if missing_db_stems:
        sample = ', '.join(Path(lib_by_stem[s][0]).name for s in missing_db_stems[:6])
        more = f' 等共 {len(missing_db_stems)} 项' if len(missing_db_stems) > 6 else ''
        summary_parts.append(f'缺 .db {len(missing_db_stems)} 项：{sample}{more}')
    if orphan_db_stems:
        sample = ', '.join(Path(db_by_stem[s][0]).name for s in orphan_db_stems[:6])
        more = f' 等共 {len(orphan_db_stems)} 项' if len(orphan_db_stems) > 6 else ''
        summary_parts.append(f'提示：独立 .db（无对应 .lib，可能位于其他目录或仅交付 .db）{len(orphan_db_stems)} 项：{sample}{more}')
    if dup_lib or dup_db:
        summary_parts.append(f'重名冲突（.lib 重复 {len(dup_lib)}，.db 重复 {len(dup_db)}）')

    caveat = '（仅核验有效版本文件清单的命名与存在性对应，未读取 .db 内容；模型一致性需由 PT 验证）'
    inc_partial_review = bool(params.get('incremental_partial_as_review', True))
    is_lib_only_incremental = bool(
        delta_info.get('is_incremental')
        and inc_partial_review
        and ('LIBERTY' in changed_views)
        and ('DB' not in changed_views)
        and missing_db_stems
        and not dup_lib
        and not dup_db
        and not orphan_db_stems
    )
    if is_lib_only_incremental:
        result = 'INCONCLUSIVE'
        severity = 'WARNING'
        summary_parts.append('本批增量仅更新 .lib、未随批交付 .db，供设计人员确认是否等待后续 .db 补丁')
    elif missing_db_stems or dup_lib or dup_db or (orphan_db_stems and strict_orphan_db):
        result = 'FAIL'
        severity = 'ERROR'
    elif orphan_db_stems:
        result = 'INCONCLUSIVE'
        severity = 'WARNING'
    else:
        result = 'PASS'
        severity = 'INFO'

    return {
        'checks': [{
            'check_id': 'LIB_DB_PAIRING',
            'scope_file_keys': scope_keys,
            'result': result,
            'severity': severity,
            'coverage': 'MANIFEST',
            'facts_refs': [],
            'detail': '；'.join(summary_parts) + caveat,
            'findings': findings,
        }],
    }
