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
    version_skew_policy = str(params.get('version_skew_policy') or 'info').strip().lower()
    if version_skew_policy not in ('info', 'warn', 'fail'):
        version_skew_policy = 'info'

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

    def _ver_for(view: str, path: str) -> str:
        entry = target.get((view, path))
        return str(entry.get('version') or '').strip() if isinstance(entry, dict) else ''

    version_skew_items: list[tuple[str, str, str, str, str]] = []
    for st in matched_stems:
        lps = lib_by_stem[st]
        dps = db_by_stem[st]
        if len(lps) == 1 and len(dps) == 1:
            lv = _ver_for('LIBERTY', lps[0])
            dv = _ver_for('DB', dps[0])
            if lv and dv and lv != dv:
                version_skew_items.append((st, lps[0], lv, dps[0], dv))

    findings = []
    max_findings = 80
    total_raw_findings = 0

    def _add_finding(item: dict):
        nonlocal total_raw_findings
        total_raw_findings += 1
        if len(findings) < max_findings:
            findings.append(item)

    for st in missing_db_stems:
        for lp in lib_by_stem[st]:
            _add_finding({
                'view': 'DB',
                'path': lp,
                'object_type': 'LIB_DB_PAIR',
                'object_name': Path(lp).name,
                'diff_type': 'MISSING_DB',
                'detail': f'存在 .lib 但缺少对应 .db（stem={st}）',
            })
    for st in orphan_db_stems:
        for dp in db_by_stem[st]:
            _add_finding({
                'view': 'DB',
                'path': dp,
                'object_type': 'LIB_DB_PAIR',
                'object_name': Path(dp).name,
                'diff_type': 'ORPHAN_DB',
                'detail': f'独立 .db（当前无对应 .lib，可能位于其他目录或厂商仅交付 .db；stem={st}，供设计人员确认）',
            })
    for st, paths in sorted(dup_lib.items()):
        _add_finding({
            'view': 'LIBERTY',
            'path': paths[0],
            'object_type': 'LIB_DB_PAIR',
            'object_name': st,
            'diff_type': 'DUPLICATE_LIB_STEM',
            'detail': f'多个 .lib 映射到同一配对名 {st}: {", ".join(paths)}',
        })
    for st, paths in sorted(dup_db.items()):
        _add_finding({
            'view': 'DB',
            'path': paths[0],
            'object_type': 'LIB_DB_PAIR',
            'object_name': st,
            'diff_type': 'DUPLICATE_DB_STEM',
            'detail': f'多个 .db 映射到同一配对名 {st}: {", ".join(paths)}',
        })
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
    if version_skew_items and (not is_lib_only_incremental or version_skew_policy != 'info'):
        for st, lp, lv, dp, dv in version_skew_items:
            _add_finding({
                'view': 'DB',
                'path': dp,
                'object_type': 'LIB_DB_PAIR',
                'object_name': Path(lp).name,
                'diff_type': 'VERSION_SKEW',
                'old_value': f'.lib:{lv}',
                'new_value': f'.db:{dv}',
                'detail': f'同名 .lib ({lv}) 与 .db ({dv}) 来自不同交付版本，请确认 .db 是否已同步重新编译（{lp} ↔ {dp}）',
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
    if version_skew_items:
        sample = ', '.join(Path(x[1]).name for x in version_skew_items[:4])
        more = f' 等共 {len(version_skew_items)} 组' if len(version_skew_items) > 4 else ''
        summary_parts.append(f'配对交付版本不一致 {len(version_skew_items)} 组（.lib 与 .db 来自不同版本：{sample}{more}）')
    if total_raw_findings > len(findings):
        summary_parts.append(f'明细已截断展示前 {len(findings)}/{total_raw_findings} 项')

    caveat = '（仅核验有效版本文件清单的命名与存在性对应，未读取 .db 内容；模型一致性需由 PT 验证）'
    if is_lib_only_incremental:
        result = 'INCONCLUSIVE'
        severity = 'WARNING'
        summary_parts.append('本批增量仅更新 .lib、未随批交付 .db，供设计人员确认是否等待后续 .db 补丁')
    elif missing_db_stems or dup_lib or dup_db or (orphan_db_stems and strict_orphan_db) or (version_skew_items and version_skew_policy == 'fail'):
        result = 'FAIL'
        severity = 'ERROR'
    elif orphan_db_stems or (version_skew_items and version_skew_policy == 'warn'):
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


PLUGIN_SPEC = {
    'name': 'LIB_DB_PAIRING',
    'handler': run_lib_db_pairing,
    'version': '1.2',
    'title': '.lib 与 .db 双向配对核验',
    'description': '有效版本 / NL 快照 .lib 与 .db 双向对应及交付版本一致性核验（清单级）',
    'required_views': ('LIBERTY', 'DB'),
    'requires_baseline': False,
    'needs_facts': False,
    'category': 'MANIFEST',
    'param_schema': [
        {
            'key': 'match_scope',
            'label': '配对键范围',
            'type': 'select',
            'default': 'auto',
            'options': [
                {'value': 'auto', 'label': '自动 (auto)：多目录自动按同金属层栈上下文配对'},
                {'value': 'context_basename', 'label': '同层栈上下文 + 文件名 (context_basename)'},
                {'value': 'basename', 'label': '仅按文件名 (basename)'},
                {'value': 'relative_path', 'label': '严格相对路径 (relative_path)'},
            ],
            'help': '零读取 .db 二进制内容，仅基于清单路径核验一一对应。',
        },
        {
            'key': 'require_db',
            'label': '无 .db 文件时强制报错',
            'type': 'bool',
            'default': False,
            'help': '开启后，存在 .lib 但完全缺少 .db 文件时判失败。',
        },
        {
            'key': 'strict_orphan_db',
            'label': '存在独立 .db（无对应 .lib）时判失败',
            'type': 'bool',
            'default': False,
            'help': '默认关闭（仅做提示供设计确认，因为部分目录的 .db 天然无对应 .lib）；开启后才判失败。',
        },
        {
            'key': 'version_skew_policy',
            'label': '配对 .lib / .db 交付版本不一致策略',
            'type': 'select',
            'default': 'info',
            'options': [
                {'value': 'info', 'label': '仅提示 (info)：记录 VERSION_SKEW 提示，不影响 PASS'},
                {'value': 'warn', 'label': '告警待复核 (warn)：判无法判定，提醒确认 .db 是否滞后'},
                {'value': 'fail', 'label': '严格拦截 (fail)：版本不一致直接判失败'},
            ],
            'help': '当同名 .lib 与 .db 来自不同供应商交付版本时的处理方式。',
        },
        {
            'key': 'case_sensitive',
            'label': '文件名区分大小写',
            'type': 'bool',
            'default': False,
            'help': '默认忽略文件名大小写进行配对。',
        },
        {
            'key': 'ignore_patterns',
            'label': '忽略配对的文件 glob',
            'type': 'string_list',
            'default': [],
            'placeholder': '如 *test*.lib, *dummy*.db',
            'help': '匹配这些模式的文件不参与 .lib/.db 配对检查。',
        },
        {
            'key': 'strip_suffixes',
            'label': '剥离压缩/公共后缀',
            'type': 'string_list',
            'default': ['.gz'],
            'placeholder': '如 .gz, .bz2',
            'help': '配对前先剥离的公共扩展后缀（默认 .gz）。',
        },
        {
            'key': 'lib_suffix_trim',
            'label': '.lib 名称尾缀裁剪',
            'type': 'string_list',
            'default': [],
            'placeholder': '如 _ccs, _nldm',
            'help': '配对时从 .lib 主干末尾裁剪的可选后缀列表。',
        },
        {
            'key': 'db_suffix_trim',
            'label': '.db 名称尾缀裁剪',
            'type': 'string_list',
            'default': [],
            'placeholder': '如 _ccs, _nldm',
            'help': '配对时从 .db 主干末尾裁剪的可选后缀列表。',
        },
        {
            'key': 'incremental_partial_as_review',
            'label': '增量部分交付降级为待复核',
            'type': 'bool',
            'default': True,
            'help': '增量版本中仅交付部分 .lib/.db 时，将缺失对端记为提示/复核而非硬失败。',
        },
    ],
    'timeline_featured': True,
    'timeline_priority': 20,
    'timeline_key': 'lib_db_status',
    'excel_diff_mode': 'findings',
    'blocker_group': {
        'label_zh': '交付缺件',
        'strategy': 'missing_pair',
    },
    'diff_types': {
        'MISSING_DB': {'label_zh': '缺少 .db', 'tone': 'fail', 'is_blocker': True, 'nature': 'defect'},
        'ORPHAN_DB': {'label_zh': '多余 .db', 'tone': 'fail', 'is_blocker': False, 'is_hint': True, 'nature': 'defect'},
        'EXTRA_DB': {'label_zh': '多余 .db', 'tone': 'warn', 'is_blocker': False, 'is_hint': True, 'nature': 'defect'},
        'DUPLICATE_LIB_STEM': {'label_zh': '重名 .lib', 'tone': 'fail', 'is_blocker': True, 'nature': 'defect'},
        'DUPLICATE_DB_STEM': {'label_zh': '重名 .db', 'tone': 'fail', 'is_blocker': True, 'nature': 'defect'},
        'VERSION_SKEW': {'label_zh': '配对版本不一致', 'tone': 'warn', 'is_blocker': False, 'nature': 'defect'},
    },
    'execution_mode': 'deterministic',
    'side_artifact_slots': (),
    'applicability': {},
    'output_kind': 'gate',
}
