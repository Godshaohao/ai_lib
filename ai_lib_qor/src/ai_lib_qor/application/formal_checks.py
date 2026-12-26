"""Formal NL snapshot static QoR check orchestrator (B).

Design invariants:
- Strictly identity-isolated from EffectiveVersion checks (Boundary #2):
  - Stored as immutable `log/formal_check_<nl_version>_<YYYYMMDD>[_<seq>].json` (`formal_check_result.path.v1`).
  - Updates only `latest_formal_check_<nl_version>.json` / `.xlsx` (NEVER touches `latest_check.json` or acceptance).
- Single-snapshot static check by default: auto-selects only `requires_baseline=False` plugins
  (`LEF_LIBERTY_PIN_MATCH`, `LIB_DB_PAIRING`, `LIBERTY_CORNER_COVERAGE`, plus any custom static plugins)
  when `baseline_snapshot_id is None`.
- Shares the exact same content-addressed `facts/fact_ca_*.json.gz` pool as Effective checks (zero re-parsing).
"""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import json
import os
from pathlib import Path
import re
import uuid

from ai_lib_qor.checks.path_plugins import (
    PATH_CHECK_PLUGIN_META,
    describe_check_note,
    evaluate_check_verdict,
    resolve_path_plugins,
    run_path_plugins,
)
from ai_lib_qor.facts.parsers import _file_digest, parser_signature, supported_views
from ai_lib_qor.sources.layout import SAFE, archive_files, library_folder, storage_dir
from ai_lib_qor.sources.raw_paths import observed_raw_file, read_raw_observations
from ai_lib_qor.sources.root_inventory import update_pointer
from ai_lib_qor.sources.timestamps import instant, utc_text
from ai_lib_qor.versions.runtime import check_cancel, emit_progress, get_hook
from ai_lib_qor.versions.store import locked, read_json, read_json_readonly, validate, write_atomic
from .facts_pool import (
    commit_staged_pool_blob as _commit_staged_pool_blob,
    hydrate_fact as _hydrate_fact,
    read_pool as _read_pool,
    resolve_check_file as _resolve_check_file,
    slice_index_for_report,
    stage_pool_blob as _stage_pool_blob,
    verify_pool_blob as _verify_pool_blob,
)
from .formal_health import _parse_formal_observations, library_formal_issues
from .minimal_checks import _append_run, _next_dated_stem
from .minimal_effective import _deliveries
from .minimal_facts import _stat_key, build_facts

_SAFE_NL_TOKEN = re.compile(r'[^A-Za-z0-9_.-]+')


def _clean_nl_token(nl_version: str) -> str:
    tok = _SAFE_NL_TOKEN.sub('_', str(nl_version or '').strip()).strip('_')
    if not tok or not SAFE.fullmatch(tok):
        raise ValueError(f'Formal NL 版本标识不安全: {nl_version}')
    return tok


def resolve_formal_snapshot(
    folder: Path,
    vendor: str,
    library: str,
    *,
    nl_version: str | None = None,
    snapshot_id: str | None = None,
) -> tuple[Path, dict]:
    """Resolve and validate a single archived formal/formal_*.json file inside `folder`."""
    if (folder / 'formal').is_symlink():
        raise ValueError('Formal 快照目录不能为软链接')

    target: Path | None = None
    if snapshot_id:
        if '/' in snapshot_id or '\\' in snapshot_id or snapshot_id in ('.', '..') or not snapshot_id.startswith('formal_') or not snapshot_id.endswith('.json'):
            raise ValueError(f'Formal 快照文件名无效: {snapshot_id}')
        for cand in (folder / 'formal' / snapshot_id, folder / snapshot_id):
            if cand.is_symlink():
                raise ValueError(f'Formal 快照不能为软链接: {snapshot_id}')
            if cand.is_file():
                target = cand
                break
        if target is None:
            raise ValueError(f'Formal 快照不存在: {snapshot_id}')
    elif nl_version:
        ptr = folder / f'latest_formal_{nl_version}.json'
        if ptr.is_symlink():
            resolved = ptr.resolve(strict=True)
            if resolved.is_relative_to(folder.resolve()) and resolved.is_file() and not resolved.is_symlink():
                target = resolved
        if target is None:
            cands = [
                p for p in archive_files(folder, 'formal', f'formal_{nl_version}_*.json')
                if not p.is_symlink() and p.is_file()
            ]
            if cands:
                dated = []
                for p in cands:
                    doc = read_json_readonly(p, 'formal_path')
                    dated.append((instant(doc['observed_at']), p.name, p))
                dated.sort()
                target = dated[-1][2]
        if target is None:
            raise ValueError(f'未找到 NL 阶段 {nl_version} 的 Formal 快照')
    else:
        cands = [
            p for p in archive_files(folder, 'formal', 'formal_*.json')
            if not p.is_symlink() and p.is_file()
        ]
        if not cands:
            raise ValueError('当前库尚无 Formal NL 快照，请先执行 L1 Formal 盘点')
        dated = []
        for p in cands:
            doc = read_json_readonly(p, 'formal_path')
            dated.append((instant(doc['observed_at']), p.name, p))
        dated.sort()
        target = dated[-1][2]

    doc = read_json_readonly(target, 'formal_path')
    if (doc.get('vendor'), doc.get('library')) != (vendor, library):
        raise ValueError('Formal 快照归属与当前库不一致')
    if nl_version and doc.get('version') != nl_version:
        raise ValueError(f"Formal 快照版本 ({doc.get('version')}) 与指定 NL 版本 ({nl_version}) 不匹配")
    return target, doc


def _extract_snapshot_target(
    formal_doc: dict,
    deliveries: dict[str, dict],
    *,
    allowed_versions: set[str] | None = None,
    membership: dict | None = None,
) -> tuple[dict[tuple[str, str], dict], list[dict]]:
    """Extract canonical `(view, rel_path) -> {version, path, link_path}` map and intra-snapshot conflicts."""
    from .ip_partition import is_member_allowed
    target: dict[tuple[str, str], dict] = {}
    conflicts: list[dict] = []

    for view, versions in sorted((formal_doc.get('views') or {}).items()):
        for src_ver, links in sorted((versions or {}).items()):
            if allowed_versions is not None and src_ver not in allowed_versions:
                continue
            delivery = deliveries.get(src_ver)
            if delivery is None:
                raise ValueError(f'Formal 快照引用的 RAW 交付版本不存在: {src_ver}')
            raw_root = Path(delivery['root'])
            for link in sorted(links or (), key=lambda x: (str(x.get('path') or ''), str(x.get('resolved') or ''))):
                raw_abs = Path(link.get('raw_path', link['resolved']))
                if not raw_root.is_absolute() or not raw_abs.is_absolute() or not raw_abs.is_relative_to(raw_root):
                    raise ValueError(f'Formal 链接解析目标不在对应 RAW 交付目录内: {link.get("path")}')
                rel_path = raw_abs.relative_to(raw_root).as_posix()
                if membership is not None and not is_member_allowed(membership, src_ver, view, rel_path):
                    continue
                key = (view, rel_path)
                entry = {
                    'version': src_ver,
                    'path': str(raw_abs),
                    'link_path': str(link.get('path') or ''),
                }
                if key in target:
                    prev = target[key]
                    conflicts.append({
                        'view': view,
                        'path': rel_path,
                        'existing_version': prev['version'],
                        'existing_link': prev['link_path'],
                        'conflict_version': src_ver,
                        'conflict_link': entry['link_path'],
                        'kind': 'VERSION_CONFLICT' if prev['version'] != src_ver else 'DUPLICATE_ALIAS',
                    })
                    continue
                target[key] = entry
    return target, conflicts


def _formal_check_semantic_signature(report: dict) -> dict:
    from ._check_pipeline import canonical_fact_ref_key, normalize_facts_refs
    ev = report.get('facts_evidence') or {}

    files_sig = [
        (
            f.get('view'), f.get('path'), f.get('version'), f.get('link_path'),
            f.get('status'), f.get('note'), canonical_fact_ref_key(f.get('facts'), ev),
            f.get('not_checked_reason'),
        )
        for f in (report.get('files') or [])
    ]
    return {
        'vendor': report.get('vendor'),
        'library': report.get('library'),
        'business_ip': report.get('business_ip'),
        'nl_version': report.get('nl_version'),
        'snapshot_id': report.get('snapshot_id'),
        'baseline_snapshot_id': report.get('baseline_snapshot_id'),
        'state': report.get('state'),
        'files': files_sig,
        'checks': normalize_facts_refs(report.get('checks') or [], ev),
        'comparisons': normalize_facts_refs(report.get('comparisons') or [], ev),
        'partial_comparisons': normalize_facts_refs(report.get('partial_comparisons') or [], ev),
        'changes': normalize_facts_refs(report.get('changes') or [], ev),
        'summary': report.get('summary') or {},
        'formal_health': report.get('formal_health') or {},
        'tooling': report.get('tooling') or {},
        'note': report.get('note') or '',
    }


def list_formal_checks(
    work,
    vendor: str,
    library: str,
    *,
    nl_version: str | None = None,
    business_ip: str | None = None,
    include_tracks: bool = False,
) -> list[dict]:
    """List saved immutable `log/formal_check_*.json` reports for one library (newest first)."""
    from .minimal_effective import _norm_business_ip
    ip = _norm_business_ip(business_ip)
    folder = library_folder(work, vendor, library)
    log_dir = folder / 'log'
    if not log_dir.is_dir() or log_dir.is_symlink():
        return []

    rows = []
    for p in sorted(log_dir.glob('formal_check_*.json'), key=lambda x: (x.stat().st_mtime_ns, x.name), reverse=True):
        if p.is_symlink() or not p.is_file():
            continue
        try:
            doc = read_json_readonly(p, 'formal_check_result_path')
        except (OSError, ValueError, TypeError):
            continue
        if (doc.get('vendor'), doc.get('library')) != (vendor, library):
            continue
        if nl_version and doc.get('nl_version') != nl_version:
            continue
        if ip is not None and doc.get('business_ip') != ip:
            continue
        if ip is None and business_ip is None and not include_tracks and doc.get('business_ip') is not None:
            # Keep whole-library Formal check list strictly isolated from per-IP partial track runs
            continue
        verdict = evaluate_check_verdict(doc)
        excel_path = p.with_suffix('.xlsx')
        rows.append({
            'check_name': p.name,
            'check_path': str(p),
            'excel_name': excel_path.name,
            'excel_cached': excel_path.is_file() and not excel_path.is_symlink(),
            'run_id': doc['run_id'],
            'run_at': doc['run_at'],
            'business_ip': doc.get('business_ip'),
            'nl_version': doc['nl_version'],
            'snapshot_id': doc['snapshot_id'],
            'snapshot_observed_at': doc['snapshot_observed_at'],
            'baseline_snapshot_id': doc.get('baseline_snapshot_id'),
            'state': doc['state'],
            'quality_code': verdict['code'],
            'quality_cls': verdict['cls'],
            'quality_text': verdict['text'],
            'failed_checks': verdict['failed_checks'],
            'inconclusive_checks': verdict['inconclusive_checks'],
            'failed_files': verdict['failed_files'],
            'file_count': len(doc.get('files') or ()),
            'formal_health': doc.get('formal_health') or {},
            'plugins': (doc.get('tooling') or {}).get('plugins') or [],
        })
    rows.sort(key=lambda r: (r['run_at'], r['check_name']), reverse=True)
    return rows


def find_latest_formal_check(
    work,
    vendor: str,
    library: str,
    *,
    nl_version: str | None = None,
    snapshot_id: str | None = None,
    baseline_snapshot_id: str | None = None,
    business_ip: str | None = None,
    plugins: list[str] | None = None,
) -> dict | None:
    """Return newest matching saved Formal NL check metadata or None."""
    from .minimal_effective import _norm_business_ip
    ip = _norm_business_ip(business_ip)
    for item in list_formal_checks(work, vendor, library, nl_version=nl_version, business_ip=ip):
        if item.get('business_ip') != ip:
            continue
        if snapshot_id is not None and item['snapshot_id'] != snapshot_id:
            continue
        if baseline_snapshot_id is not None and item['baseline_snapshot_id'] != baseline_snapshot_id:
            continue
        if baseline_snapshot_id is None and item['baseline_snapshot_id'] is not None:
            continue
        if plugins is not None and list(item.get('plugins') or ()) != list(plugins):
            continue
        return item
    return None


def load_formal_check_bundle(
    work,
    vendor: str,
    library: str,
    check_filename: str,
    *,
    live_index: dict | None = None,
    hydrate_facts: bool = True,
) -> dict:
    """Read-only loader for saved `formal_check_*.json` reports + shared pool facts."""
    from .path_query import PathDataQuery
    folder = library_folder(work, vendor, library)
    check_path = _resolve_check_file(folder, check_filename)
    report = (
        read_json(check_path, 'formal_check_result_path')
        if hydrate_facts
        else read_json_readonly(check_path, 'formal_check_result_path')
    )
    if (report.get('vendor'), report.get('library')) != (vendor, library):
        raise ValueError('Formal 检查结果与当前库归属不一致')

    index = None
    if live_index is not None:
        index = slice_index_for_report(live_index, report)
    else:
        try:
            idx = PathDataQuery(work).index(vendor, library)
            index = slice_index_for_report(idx, report)
        except (OSError, ValueError):
            index = None

    facts_map = {}
    pool_cache = {}
    for ref_id, fact_obj in (report.get('facts_evidence') or {}).items():
        if isinstance(fact_obj, dict):
            if not hydrate_facts and fact_obj.get('storage') == 'CONTENT_ADDRESSED_POOL' and fact_obj.get('view'):
                if _verify_pool_blob(folder, fact_obj.get('pool_file') or ''):
                    facts_map[ref_id] = fact_obj
                    facts_map[Path(ref_id).name] = fact_obj
                continue
            try:
                hydrated = _hydrate_fact(folder, fact_obj, pool_cache)
            except (OSError, ValueError, TypeError, KeyError):
                hydrated = None
            if hydrated is not None:
                facts_map[ref_id] = hydrated
                facts_map[Path(ref_id).name] = hydrated

    candidate_refs = [f.get('facts') for f in report.get('files', []) if f.get('facts')]
    for c in report.get('checks', []):
        candidate_refs.extend(c.get('facts_refs') or [])
    for key in ('comparisons', 'partial_comparisons', 'changes'):
        for comp in report.get(key, []):
            candidate_refs.extend(comp.get('facts_refs') or [])

    return {
        'folder': folder,
        'check_path': check_path,
        'report': report,
        'index': index,
        'facts': facts_map,
        'unavailable_facts': sorted({
            ref for ref in [*candidate_refs, *(report.get('facts_evidence') or {})]
            if ref and ref not in facts_map and Path(ref).name not in facts_map
        }),
    }


def render_excel_from_formal_check(work, vendor: str, library: str, check_filename: str, excel_path=None):
    """Delegate Excel rendering via composition-root hook (strict 8-layer DAG)."""
    impl = get_hook('reporting.render_excel_from_formal_check')
    if impl is None:
        raise RuntimeError('未注册 reporting.render_excel_from_formal_check 渲染器')
    return impl(work, vendor, library, check_filename, excel_path=excel_path)


def render_html_from_formal_check(work, vendor: str, library: str, check_filename: str, html_path=None):
    """Delegate offline HTML rendering via composition-root hook (co-located with Excel)."""
    impl = get_hook('reporting.render_html_from_formal_check')
    if impl is None:
        return None
    return impl(work, vendor, library, check_filename, html_path=html_path)


def run_formal_check(
    work,
    vendor: str,
    library: str,
    *,
    nl_version: str | None = None,
    snapshot_id: str | None = None,
    baseline_snapshot_id: str | None = None,
    business_ip: str | None = None,
    plugins: list[str] | None = None,
    reuse_raw: bool = True,
    trust_raw_stat: bool | None = None,
    render: bool = True,
    single_renderer=None,
    progress_cb=None,
    cancel_event=None,
) -> dict:
    """Run static (or optional cross-snapshot) QoR checks directly against a saved `formal/formal_*.json`.

    Supports 3-layer safe RAW reuse:
    - Layer 1 (Exact-Set): inherits eligible static FACTS checks when Formal member set == RAW check set.
    - Layer 2 (Granular): reuses single-file / pairwise checks matching exact input sha256 tuples.
    - Layer 3 (Opt-in `trust_raw_stat`): reuses recorded sha256 when `(size, mtime_ns)` matches L1 observation
      and cached pool blob exists (default OFF; honestly disclosed as `STAT_TRUSTED`).
    """
    from .formal_raw_reuse import (
        annotate_granular_pairwise_reuse,
        build_stat_trusted_sha256_index,
        evaluate_raw_reuse_plan,
    )
    from .minimal_effective import _norm_business_ip
    from .path_config import (
        effective_check_plugins,
        effective_plugin_params,
        liberty_filter_evidence,
        liberty_parse_filter,
        library_ip_config,
        select_liberty_files,
        skip_parse_views,
        trust_raw_stat_for_formal,
    )
    from .path_query import PathDataQuery, build_track_index_view, resolve_check_allowed_scope

    eff_trust_stat = bool(trust_raw_stat_for_formal(work) if trust_raw_stat is None else trust_raw_stat)

    ip = _norm_business_ip(business_ip)
    check_cancel(cancel_event, f'Formal NL 检查 {vendor}/{library} 已终止')
    folder = library_folder(work, vendor, library)
    snap_path, formal_doc = resolve_formal_snapshot(
        folder, vendor, library, nl_version=nl_version, snapshot_id=snapshot_id,
    )
    eff_nl_version = formal_doc['version']
    eff_snapshot_id = snap_path.name

    base_doc = None
    eff_baseline_snap_id = None
    if baseline_snapshot_id in ('auto', '__prev_snapshot__'):
        # Automatically pick the immediately preceding snapshot in the SAME NL stage (if any)
        prev_snaps = []
        for p in archive_files(folder, 'formal', f'formal_{eff_nl_version}_*.json'):
            if p.is_symlink() or not p.is_file():
                continue
            try:
                d = read_json_readonly(p, 'formal_path')
            except (OSError, ValueError, TypeError):
                continue
            if d.get('version') != eff_nl_version:
                continue
            try:
                obs_norm = utc_text(instant(d.get('observed_at', '')))
            except (ValueError, TypeError):
                obs_norm = str(d.get('observed_at', ''))
            prev_snaps.append((obs_norm, p.name, p, d))
        prev_snaps.sort(key=lambda x: (x[0], x[1]))
        cur_idx = next((i for i, x in enumerate(prev_snaps) if x[1] == eff_snapshot_id), -1)
        if cur_idx > 0:
            _, prev_name, _, prev_d = prev_snaps[cur_idx - 1]
            eff_baseline_snap_id = prev_name
            base_doc = prev_d
    elif baseline_snapshot_id:
        base_path, base_doc = resolve_formal_snapshot(
            folder, vendor, library, snapshot_id=baseline_snapshot_id,
        )
        eff_baseline_snap_id = base_path.name

    deliveries = _deliveries(folder, vendor, library)
    ip_cfg = library_ip_config(work, vendor, library)
    eff_ip_type = ip_cfg.get('ip_type')

    # Best-effort file_index for build_facts, track filtering & report_context.
    try:
        physical_index = PathDataQuery(work).index(vendor, library)
    except (OSError, ValueError):
        physical_index = None

    allowed_vers = None
    membership = None
    if ip is not None:
        if physical_index is not None:
            index, track_ip_type, _ = build_track_index_view(folder, vendor, library, physical_index, ip)
            if track_ip_type is not None:
                eff_ip_type = track_ip_type
            allowed_vers, membership = resolve_check_allowed_scope(work, vendor, library, index, business_ip=ip)
        else:
            # Never silently fall back to whole-library scope when file_index.json is missing/stale!
            from .ip_partition import resolve_track_membership
            membership = resolve_track_membership(work, vendor, library, ip)
            if membership is None:
                raise ValueError(f'多轨业务 IP "{ip}" 缺少分轨配置 ip_partition.json，拒绝按全库文件执行分轨 Formal 检查')
            allowed_vers = set(membership.get('versions') or membership.get('allowed_versions') or ())
            if membership.get('ip_type') is not None:
                eff_ip_type = membership['ip_type']
            index = None
    else:
        index = physical_index

    target, link_conflicts = _extract_snapshot_target(
        formal_doc, deliveries, allowed_versions=allowed_vers, membership=membership,
    )
    baseline_map = (
        _extract_snapshot_target(base_doc, deliveries, allowed_versions=allowed_vers, membership=membership)[0]
        if base_doc is not None
        else {}
    )

    if index is None:
        index = {
            'vendor': vendor,
            'library': library,
            'deliveries': [
                {'version': v, 'version_date': d.get('version_date'), 'root': d['root']}
                for v, d in sorted(deliveries.items())
            ],
            'nl_snapshots': [{
                'snapshot_id': eff_snapshot_id,
                'nl_version': eff_nl_version,
                'observed_at': formal_doc['observed_at'],
                'root': formal_doc['root'],
            }],
            'revisions': [],
            'views': {
                view: {
                    rel: {'raw': [{'version': src['version'], 'path': src['path']}], 'nl': [], 'effective': []}
                    for (v, rel), src in target.items()
                    if v == view
                }
                for view in sorted({v for v, _ in target})
            },
        }

    # Capture point-in-time L1 Formal observation health context (Boundary #3: NL_ONLY is noted, not guessed into library).
    obs_stages = _parse_formal_observations(Path(work))
    obs_stage = obs_stages.get(eff_nl_version)
    relevant_issues = library_formal_issues(obs_stage, vendor, library, formal_doc)
    legacy_partial = obs_stage and obs_stage['observation_status'] == 'PARTIAL' and not obs_stage['unresolved']
    obs_status = 'PARTIAL' if relevant_issues or legacy_partial else ('COMPLETE' if obs_stage else 'NO_OBSERVATION')
    ws_nl_only_cnt = int((obs_stage or {}).get('nl_only_count', 0))
    raw_vers_used = sorted({src['version'] for src in target.values()})
    health_notes = [f'快照包含 {len(target)} 个已归属 RAW 软链文件']
    if len(raw_vers_used) > 1:
        health_notes.append(f'快照混合引用了 {len(raw_vers_used)} 个 RAW 交付版本（{", ".join(raw_vers_used[:4])}{" 等" if len(raw_vers_used) > 4 else ""}）')
    if link_conflicts:
        ver_c = sum(1 for c in link_conflicts if c.get('kind') == 'VERSION_CONFLICT')
        dup_c = len(link_conflicts) - ver_c
        bits = []
        if ver_c:
            bits.append(f'跨版本冲突 {ver_c} 处')
        if dup_c:
            bits.append(f'重复别名链接 {dup_c} 处')
        health_notes.append(f'快照内部存在 {len(link_conflicts)} 处同逻辑路径多链接冲突（{"、".join(bits)}）')
    if obs_status == 'PARTIAL':
        health_notes.append(f'L1 有 {len(relevant_issues)} 条本库相关或范围未知的待办，当前快照可能滞后于现场')
    if ws_nl_only_cnt > 0:
        health_notes.append(f'当前 NL 根目录另存在 {ws_nl_only_cnt} 项未归属 RAW 的 NL_ONLY 独立条目（未纳入本库规则检查）')
    formal_health_block = {
        'observation_status': obs_status,
        'unresolved_count': len(relevant_issues),
        'nl_only_count': ws_nl_only_cnt,
        'snapshot_file_count': len(target),
        'link_conflict_count': len(link_conflicts),
        'note': '；'.join(health_notes),
    }

    parseable = set(supported_views())
    raw_obs = read_raw_observations(folder)
    stat_sha_index = build_stat_trusted_sha256_index(folder, vendor, library) if eff_trust_stat else {}
    stat_trusted_files = 0
    pool_dir = storage_dir(folder, 'facts')
    pool_mem: OrderedDict = OrderedDict()
    _POOL_MEM_MAX = 16
    used_pool_blobs: dict[str, tuple[Path, Path | None]] = {}
    used_parser_sigs: dict[str, str] = {}
    evidence: dict[str, dict] = {}
    facts: dict[tuple[str, str], tuple[Path, dict]] = {}
    cache: dict[tuple[str, str, str], tuple] = {}

    def _remember_pool_mem(rel_key: str, blob_obj: dict):
        pool_mem[rel_key] = blob_obj
        pool_mem.move_to_end(rel_key)
        while len(pool_mem) > _POOL_MEM_MAX:
            pool_mem.popitem(last=False)

    def _cleanup_staged():
        for _, (_, staged) in used_pool_blobs.items():
            if staged is not None:
                try:
                    staged.unlink(missing_ok=True)
                except OSError:
                    pass

    def obtain(view: str, path: str, source: dict):
        source_version = source['version']
        key = (view, path, source_version)
        if key in cache:
            p, data, pointer, before, _, pool_rel, pool_path, staged_path = cache[key]
            actual = observed_raw_file(deliveries[source_version]['root'], path, Path(source['path']), raw_obs.get((source_version, path)))
            if _stat_key(actual) != before:
                raise ValueError('检查期间 RAW 源文件发生变化')
            evidence[str(p)] = pointer
            used_pool_blobs[pool_rel] = (pool_path, staged_path if (staged_path is not None and staged_path.is_file()) else None)
            used_parser_sigs[view] = parser_signature(view, allow_pg=True)
            return p, data

        if view not in parseable:
            raise ValueError('此 View 暂不支持 FileFacts 解析')
        d_rec = deliveries.get(source_version)
        if d_rec is None:
            raise ValueError(f'来源交付版本不存在: {source_version}')
        nonlocal stat_trusted_files
        absolute = Path(source['path'])
        obs_rec = raw_obs.get((source_version, path))
        real = observed_raw_file(d_rec['root'], path, absolute, obs_rec)
        sig = parser_signature(view, allow_pg=True)
        before = _stat_key(real)
        digest = None
        if eff_trust_stat and obs_rec is not None:
            obs_size, obs_mtime = obs_rec[0], obs_rec[1]
            if (before[2], before[3]) == (obs_size, obs_mtime):
                cand_sha = stat_sha_index.get((view, source_version, path, str(absolute)))
                if cand_sha:
                    c_digest = cand_sha['source_sha256']
                    c_pool_hash = hashlib.sha256(f'{sig}|{c_digest}'.encode('utf-8')).hexdigest()[:16]
                    c_pool_rel = f'facts/fact_ca_{view}_{c_pool_hash}.json.gz'
                    c_pool_path = pool_dir / f'fact_ca_{view}_{c_pool_hash}.json.gz'
                    if c_pool_path.is_file() and not c_pool_path.is_symlink():
                        try:
                            c_blob = _read_pool(folder, c_pool_rel)
                            if (
                                isinstance(c_blob, dict)
                                and c_blob.get('source_sha256') == c_digest
                                and c_blob.get('parser_sig') == sig
                                and c_blob.get('view') == view
                                and isinstance(c_blob.get('objects'), dict)
                            ):
                                digest = c_digest
                                _remember_pool_mem(c_pool_rel, c_blob)
                                stat_trusted_files += 1
                        except (OSError, ValueError, TypeError):
                            digest = None
        if digest is None:
            digest = _file_digest(real)
            if _stat_key(real) != before:
                raise ValueError('读取 RAW 文件时发生变化')

        pool_hash = hashlib.sha256(f'{sig}|{digest}'.encode('utf-8')).hexdigest()[:16]
        pool_filename = f'fact_ca_{view}_{pool_hash}.json.gz'
        pool_rel = f'facts/{pool_filename}'
        pool_path = pool_dir / pool_filename

        staged_path = used_pool_blobs.get(pool_rel, (pool_path, None))[1]
        pool_data = pool_mem.get(pool_rel)
        if pool_data is not None:
            pool_mem.move_to_end(pool_rel)
        elif pool_path.is_file() and not pool_path.is_symlink():
            candidate = _read_pool(folder, pool_rel)
            if (
                not isinstance(candidate, dict)
                or candidate.get('source_sha256') != digest
                or candidate.get('parser_sig') != sig
                or candidate.get('view') != view
                or not isinstance(candidate.get('objects'), dict)
            ):
                raise ValueError(f'Facts 共享池记录与来源不一致: {pool_rel}')
            pool_data = candidate
            _remember_pool_mem(pool_rel, pool_data)

        if pool_data is not None:
            if _stat_key(real) != before:
                raise ValueError('事实复用核验期间文件变化')
            data = {
                'schema_version': 'file_facts.path.v1',
                'source': {
                    'vendor': vendor,
                    'library': library,
                    'version': source_version,
                    'relative_path': path,
                    'absolute_path': str(absolute),
                    'historical_content': 'UNVERIFIED',
                },
                'selection': {'kind': 'DELIVERY', 'value': source_version},
                'parsed_at': utc_text(),
                'view': pool_data['view'],
                'parser': pool_data['parser'],
                'parse_status': pool_data['parse_status'],
                'covered_sections': pool_data['covered_sections'],
                'units': pool_data['units'],
                'objects': pool_data['objects'],
            }
            if staged_path is None and not pool_path.is_file():
                staged_path = _stage_pool_blob(pool_path, pool_data)
        else:
            result = build_facts(
                work,
                vendor,
                library,
                view,
                path,
                version=source_version,
                _capture=True,
                _in_memory=True,
                _index=index,
                _raw_obs=raw_obs,
                _precomputed_stamp=(before, digest),
            )
            data = result['_facts']
            before, digest = result['_source_stamp']
            if _stat_key(real) != before:
                raise ValueError('事实复用核验期间文件变化')
            pool_data = {
                'schema_version': 'file_facts_pool.v1',
                'source_sha256': digest,
                'parser_sig': sig,
                'view': data['view'],
                'parser': data['parser'],
                'parse_status': data['parse_status'],
                'covered_sections': data['covered_sections'],
                'units': data['units'],
                'objects': data['objects'],
            }
            staged_path = _stage_pool_blob(pool_path, pool_data)
            _remember_pool_mem(pool_rel, pool_data)

        p = Path('fact_' + uuid.uuid4().hex)
        pointer = {
            'storage': 'CONTENT_ADDRESSED_POOL',
            'schema_version': data['schema_version'],
            'pool_file': pool_rel,
            'source_sha256': digest,
            'view': data['view'],
            'source': data['source'],
            'selection': data['selection'],
            'parsed_at': data['parsed_at'],
            'parser': data['parser'],
            'parse_status': data['parse_status'],
            'covered_sections': data['covered_sections'],
            'units': data['units'],
        }
        cache[key] = (p, data, pointer, before, digest, pool_rel, pool_path, staged_path)
        evidence[str(p)] = pointer
        used_pool_blobs[pool_rel] = (pool_path, staged_path)
        used_parser_sigs[view] = sig
        return p, data

    from ._check_pipeline import prepare_check_file_selection
    sel = prepare_check_file_selection(work, vendor, library, target)
    skipped_views_list = sel['skipped_views_list']
    skipped_views = sel['skipped_views']
    skipped_view_counts: dict[str, int] = {}
    lib_selection = sel['lib_selection']
    selected_lib_paths = sel['selected_lib_paths']
    lib_skip_note = sel['lib_skip_note']

    rows = []
    target_items = sorted(target.items())
    total_files = len(target_items)
    try:
        for f_idx, ((view, path), source) in enumerate(target_items, 1):
            check_cancel(cancel_event, f'Formal 解析 {view} {path} 前任务已终止')
            emit_progress(progress_cb, 'PARSE', f'Formal {eff_nl_version} 文件 {view} {path} ({f_idx}/{total_files})', completed=f_idx - 1, total=total_files)
            row = {
                'view': view,
                'path': path,
                'version': source['version'],
                'absolute_path': source['path'],
                'link_path': source['link_path'],
                'status': 'NOT_CHECKED',
                'facts': None,
                'note': '暂不支持此 View 的解析',
            }
            if view in skipped_views:
                row['note'] = f'已按 skip_parse_views 配置跳过解析（当前暂不处理 {view}）'
                row['not_checked_reason'] = 'SKIPPED_VIEW'
                skipped_view_counts[view] = skipped_view_counts.get(view, 0) + 1
            elif view == 'LIBERTY' and lib_selection['applied'] and path not in selected_lib_paths:
                row['note'] = lib_skip_note
                row['not_checked_reason'] = 'LIBERTY_SAMPLED_OUT'
            elif view in parseable:
                try:
                    fp, fact = obtain(view, path, source)
                    facts[(view, path)] = (fp, fact)
                    row.update(
                        status='PARSED',
                        facts=str(fp),
                        note=('部分解析；' if fact['parse_status'] == 'PARTIAL' else '') + '仅覆盖 ' + ', '.join(fact['covered_sections']),
                    )
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    row.update(status='FAILED', note=f'{type(exc).__name__}: {exc}')
            else:
                row['not_checked_reason'] = 'NON_PARSEABLE'
            rows.append(row)

        configured_plugins = effective_check_plugins(
            work, vendor, library, ip_type=eff_ip_type, explicit_plugins=plugins,
        )
        all_candidates = [name for name, _ in resolve_path_plugins(configured_plugins)]
        if plugins is None and eff_baseline_snap_id is None:
            # Default single-snapshot NL check: execute only non-baseline static rules (no Diff rules).
            selected_plugins = [
                name for name in all_candidates
                if not PATH_CHECK_PLUGIN_META.get(name, {}).get('requires_baseline', False)
            ]
            if not selected_plugins:
                selected_plugins = all_candidates
        else:
            selected_plugins = all_candidates

        from .path_config import config_check_policy_digests, effective_pvt_rc_custom_rules
        from .view_pairing import load_view_pairing, view_pairing_digest
        plugin_params = effective_plugin_params(work, vendor, library, ip_type=eff_ip_type)
        policy_digests = config_check_policy_digests(work, vendor, library, ip_type=eff_ip_type)
        pvt_rc_custom_rules = effective_pvt_rc_custom_rules(work, vendor, library)
        vp_doc = load_view_pairing(work, vendor, library)
        vp_digest = view_pairing_digest(vp_doc)
        sampling_evidence = liberty_filter_evidence(lib_selection)

        reuse_plan = (
            evaluate_raw_reuse_plan(
                folder,
                vendor,
                library,
                business_ip=ip,
                target=target,
                link_conflicts=link_conflicts,
                selected_plugins=selected_plugins,
                skipped_views=skipped_views,
                vp_digest=vp_digest,
                sampling_evidence=sampling_evidence,
                plugin_params=plugin_params,
                evidence=evidence,
                used_parser_sigs=used_parser_sigs,
                plugin_params_digest=policy_digests['plugin_params_digest'],
            )
            if reuse_raw
            else {
                'mode': 'NONE',
                'plugins_to_skip': set(),
                'reused_checks': [],
                'granular_index': {},
                'source_checks': [],
                'reused_plugins': [],
            }
        )
        plugins_to_run = [p for p in selected_plugins if p not in reuse_plan['plugins_to_skip']]
        plugin_ctx = {
            'work': work,
            'vendor': vendor,
            'library': library,
            'business_ip': ip,
            'ip_type': eff_ip_type,
            'track_id': f'{vendor}/{library}::{ip}' if ip is not None else None,
            'revision': eff_nl_version,
            'baseline_revision': eff_baseline_snap_id,
            'target': target,
            'baseline': baseline_map,
            'baseline_full': baseline_map if base_doc is not None else None,
            'delta_info': None,
            'facts': facts,
            'obtain': obtain,
            'plugin_params': plugin_params,
            'pvt_rc_custom_rules': pvt_rc_custom_rules,
            'view_pairing': vp_doc,
            'liberty_filter': lib_selection,
            'explicit_plugins': plugins is not None,
        }
        out = run_path_plugins(plugin_ctx, plugins=plugins_to_run) if plugins_to_run else {
            'checks': [],
            'comparisons': [],
            'partial_comparisons': [],
            'changes': [],
            'plugins_executed': [],
            'plugin_versions': {},
            'plugin_produced': {},
        }
    except BaseException:
        _cleanup_staged()
        raise

    checks = list(reuse_plan['reused_checks']) + list(out['checks'])
    comparisons = out['comparisons']
    partial_comparisons = out['partial_comparisons']
    changes = out['changes']
    plugins_executed = list(selected_plugins)
    executed_plugin_versions = dict(out['plugin_versions'])
    plugin_produced = dict(out.get('plugin_produced') or {})
    for rp in reuse_plan['plugins_to_skip']:
        executed_plugin_versions[rp] = str(PATH_CHECK_PLUGIN_META.get(rp, {}).get('version') or '1.0')
        plugin_produced[rp] = True

    raw_reuse_summary = (
        annotate_granular_pairwise_reuse(
            checks,
            evidence,
            reuse_plan['granular_index'],
            already_reused_checks=reuse_plan['reused_checks'],
            already_sources=reuse_plan['source_checks'],
            already_plugins=reuse_plan['reused_plugins'],
            initial_mode=reuse_plan['mode'],
            used_parser_sigs=used_parser_sigs,
        )
        if reuse_raw
        else {
            'mode': 'NONE',
            'source_checks': [],
            'reused_check_count': 0,
            'recomputed_check_count': len(checks),
            'reused_plugins': [],
        }
    )

    # Surface intra-snapshot link conflicts explicitly as a MANIFEST FAIL check.
    if link_conflicts:
        ver_cnt = sum(1 for c in link_conflicts if c.get('kind') == 'VERSION_CONFLICT')
        alias_cnt = len(link_conflicts) - ver_cnt
        detail_bits = []
        if ver_cnt:
            detail_bits.append(f'指向不同 RAW 版本 {ver_cnt} 处')
        if alias_cnt:
            detail_bits.append(f'同一 RAW 文件被重复链接 {alias_cnt} 处')
        checks.insert(0, {
            'check_id': 'FORMAL_SNAPSHOT_LINK_CONFLICT',
            'scope_file_keys': sorted({c['path'] for c in link_conflicts}),
            'result': 'FAIL',
            'coverage': 'MANIFEST',
            'facts_refs': [],
            'severity': 'ERROR',
            'detail': f'Formal 快照内部存在 {len(link_conflicts)} 处同逻辑路径多链接冲突（{"；".join(detail_bits)}）',
            'findings': [
                {
                    'view': c['view'],
                    'path': c['path'],
                    'object_type': 'FORMAL_LINK',
                    'object_name': c['conflict_link'],
                    'diff_type': c.get('kind') or 'DUPLICATE_TARGET',
                    'old_value': f"{c['existing_version']} ({c['existing_link']})",
                    'new_value': f"{c['conflict_version']} ({c['conflict_link']})",
                    'detail': (
                        f"指向不同 RAW 版本：{c['existing_version']} vs {c['conflict_version']}"
                        if c.get('kind') == 'VERSION_CONFLICT'
                        else f"与 {c['existing_link']} 重复指向同一 RAW 文件 ({c['existing_version']})"
                    ),
                }
                for c in link_conflicts[:100]
            ],
        })

    target_views = {v for v, _ in target}
    any_produced = bool(checks or comparisons or partial_comparisons or any(plugin_produced.values()))
    plugin_coverage = {}
    for pname in plugins_executed:
        if plugin_produced.get(pname, False):
            plugin_coverage[pname] = 'EXECUTED'
            continue
        meta = PATH_CHECK_PLUGIN_META.get(pname, {})
        req_views = set(meta.get('required_views') or ())
        req_baseline = bool(meta.get('requires_baseline', False))
        needs_facts = bool(meta.get('needs_facts', True))
        if (plugins is not None) or not any_produced:
            plugin_coverage[pname] = 'NOT_EXECUTED'
            if eff_baseline_snap_id is None and req_baseline:
                reason = '单份 Formal NL 快照无基线，跨版本对比规则未执行'
            elif needs_facts and req_views and (req_views <= skipped_views):
                reason = f'所需视图（{"/".join(sorted(req_views))}）已按 skip_parse_views 跳过解析'
            elif req_views and not (req_views & target_views):
                reason = f'当前 Formal 快照缺少所需视图（{"/".join(sorted(req_views))}）'
            else:
                reason = '当前 Formal 快照未命中可执行对象或验收配置'
            checks.append({
                'check_id': pname,
                'scope_file_keys': [],
                'result': 'INCONCLUSIVE',
                'coverage': 'UNKNOWN',
                'facts_refs': [],
                'detail': reason,
            })
        else:
            plugin_coverage[pname] = 'NOT_APPLICABLE'

    state = (
        'PARTIAL'
        if any(r['status'] != 'PARSED' for r in rows)
        or any(f['parse_status'] != 'COMPLETE' for _, f in facts.values())
        or any(c['result'] == 'INCONCLUSIVE' for c in checks)
        or any(v == 'NOT_EXECUTED' for v in plugin_coverage.values())
        or not (checks or comparisons or partial_comparisons)
        else 'SUCCEEDED'
    )

    parsed_views = {v for (v, _), (_, f) in facts.items() if f.get('parse_status') == 'COMPLETE'}
    partial_views = {v for (v, _), (_, f) in facts.items() if f.get('parse_status') == 'PARTIAL'}
    not_checked_views = {r['view'] for r in rows if r['status'] == 'NOT_CHECKED'}
    if lib_selection['applied'] and 'LIBERTY' in parsed_views:
        not_checked_views.discard('LIBERTY')
    mode_prefix = (
        f'Formal NL 快照（{eff_nl_version} · {eff_snapshot_id}）单版静态体检（默认不执行跨版本 Diff；独立于有效版本与人工采纳）'
        if eff_baseline_snap_id is None
        else f'Formal NL 快照对比体检（{eff_snapshot_id} vs {eff_baseline_snap_id}；独立于有效版本与人工采纳）'
    )
    dynamic_note = mode_prefix + '；' + describe_check_note(
        plugins_executed,
        parsed_views=parsed_views,
        partial_views=partial_views,
        not_checked_views=not_checked_views,
        plugin_coverage=plugin_coverage,
    )
    if skipped_view_counts:
        skip_parts = '/'.join(f'{v}({c})' for v, c in sorted(skipped_view_counts.items()))
        dynamic_note = f'已按 skip_parse_views 跳过 {skip_parts} 解析（NOT_CHECKED）；{dynamic_note}'
    if raw_reuse_summary['reused_check_count'] > 0:
        src_txt = ', '.join(raw_reuse_summary['source_checks'][:3])
        mode_zh = '全集等价复用' if raw_reuse_summary['mode'] == 'EXACT_SET' else '细粒度指纹复用'
        dynamic_note += f'；RAW 结论{mode_zh} {raw_reuse_summary["reused_check_count"]} 条（源自 {src_txt}；清单类规则均按当前 NL 现算）'
    if stat_trusted_files > 0:
        dynamic_note += f'；已启用 trust_raw_stat_for_formal 快模式：{stat_trusted_files} 份文件按已归档 size+mtime 沿用内容指纹（未重读字节计算 sha256）'

    run_at = utc_text()
    from ._check_pipeline import build_check_policy_tooling
    tooling_block = build_check_policy_tooling(
        work, vendor, library,
        ip_type=eff_ip_type,
        used_parser_sigs=used_parser_sigs,
        plugins_executed=plugins_executed,
        executed_plugin_versions=executed_plugin_versions,
        plugin_coverage=plugin_coverage,
        skipped_views_list=skipped_views_list,
        vp_digest=vp_digest,
        sampling_evidence=sampling_evidence,
        policy_digests=policy_digests,
        extra={
            'sha256_mode': 'STAT_TRUSTED' if stat_trusted_files > 0 else 'STRICT_SHA256',
            'stat_trusted_files': stat_trusted_files,
            'raw_reuse': raw_reuse_summary,
        },
    )

    nl_snaps = index.get('nl_snapshots') or []
    formal_snap_ids = [s['snapshot_id'] for s in nl_snaps if s.get('snapshot_id')]
    if eff_snapshot_id not in formal_snap_ids:
        formal_snap_ids.append(eff_snapshot_id)

    report = {
        'schema_version': 'formal_check_result.path.v1',
        'target_kind': 'FORMAL_SNAPSHOT',
        'run_id': 'pending',
        'vendor': vendor,
        'library': library,
        'ip_type': eff_ip_type,
        'nl_version': eff_nl_version,
        'snapshot_id': eff_snapshot_id,
        'snapshot_observed_at': formal_doc['observed_at'],
        'formal_root': formal_doc['root'],
        'baseline_snapshot_id': eff_baseline_snap_id,
        'run_at': run_at,
        'state': state,
        'files': rows,
        'checks': checks,
        'comparisons': comparisons,
        'partial_comparisons': partial_comparisons,
        'changes': changes,
        'summary': {
            'failed_checks': sum(x['result'] == 'FAIL' for x in checks),
            'inconclusive_checks': sum(x['result'] == 'INCONCLUSIVE' for x in checks),
            'failed_files': sum(x['status'] == 'FAILED' for x in rows),
            'files_with_new_source': sum(x['baseline_version'] != x['version'] for x in comparisons),
            'files_with_confirmed_content_change': sum(x['content_status'] == 'CURRENT_CONTENT_DIFF' for x in comparisons),
        },
        'formal_health': formal_health_block,
        'facts_evidence': evidence,
        'tooling': tooling_block,
        'report_context': {
            'captured_at': run_at,
            'deliveries': sorted(deliveries.keys()),
            'revisions': list(index.get('revisions') or []),
            'nl_observed_cutoff': formal_doc['observed_at'],
            'formal_snapshots': formal_snap_ids,
            **({'partition_digest': membership['partition_digest']} if membership is not None and membership.get('partition_digest') else {}),
        },
        'note': dynamic_note,
    }
    if ip is not None:
        report['business_ip'] = ip
        report['track_id'] = f'{vendor}/{library}::{ip}'

    log = storage_dir(folder, 'log')
    nl_tok = _clean_nl_token(eff_nl_version)
    latest_json_name = f'latest_formal_check__{ip}__{nl_tok}.json' if ip is not None else f'latest_formal_check_{nl_tok}.json'
    latest_xlsx_name = f'latest_formal_check__{ip}__{nl_tok}.xlsx' if ip is not None else f'latest_formal_check_{nl_tok}.xlsx'
    latest_html_name = f'latest_formal_check__{ip}__{nl_tok}.html' if ip is not None else f'latest_formal_check_{nl_tok}.html'
    date_str = run_at[:10].replace('-', '')
    base_prefix = f'formal_check__{ip}__{nl_tok}' if ip is not None else f'formal_check_{nl_tok}'
    candidate_sig = _formal_check_semantic_signature(report)
    reused = False

    try:
        with locked(folder):
            existing_hit = find_latest_formal_check(
                work,
                vendor,
                library,
                nl_version=eff_nl_version,
                snapshot_id=eff_snapshot_id,
                baseline_snapshot_id=eff_baseline_snap_id,
                business_ip=ip,
                plugins=plugins_executed,
            )
            matched_existing = None
            if existing_hit and existing_hit.get('check_path'):
                ex_path = Path(existing_hit['check_path'])
                if ex_path.parent.resolve() == log.resolve() and ex_path.is_file() and not ex_path.is_symlink():
                    try:
                        ex_report = read_json_readonly(ex_path, 'formal_check_result_path')
                        if _formal_check_semantic_signature(ex_report) == candidate_sig:
                            matched_existing = (ex_path, ex_report)
                    except (OSError, ValueError, TypeError):
                        matched_existing = None

            if matched_existing is not None:
                check, ex_report = matched_existing
                run_id = ex_report['run_id']
                excel = check.with_suffix('.xlsx')
                html = check.with_suffix('.html')
                check_rel = str(check.relative_to(folder))
                from ._check_pipeline import commit_verified_pool_blobs
                commit_verified_pool_blobs(used_pool_blobs, pool_mem)
                update_pointer(folder, latest_json_name, check_rel)
                from .path_acceptance import report_cache_is_current
                if report_cache_is_current(folder, excel, business_ip=ip):
                    update_pointer(folder, latest_xlsx_name, str(excel.relative_to(folder)))
                elif (folder / latest_xlsx_name).is_symlink():
                    (folder / latest_xlsx_name).unlink()
                if report_cache_is_current(folder, html, business_ip=ip):
                    update_pointer(folder, latest_html_name, str(html.relative_to(folder)))
                elif (folder / latest_html_name).is_symlink():
                    (folder / latest_html_name).unlink()
                reused = True
            else:
                stem, run_id = _next_dated_stem(log, base_prefix, date_str)
                report['run_id'] = run_id
                validate(report, 'formal_check_result_path')
                check = log / (stem + '.json')
                excel = log / (stem + '.xlsx')
                html = log / (stem + '.html')
                check_rel = str(check.relative_to(folder))
                from ._check_pipeline import commit_verified_pool_blobs
                commit_verified_pool_blobs(used_pool_blobs, pool_mem)
                write_atomic(check, report, immutable=True)
                update_pointer(folder, latest_json_name, check_rel)
                for stale_ptr_name in (latest_xlsx_name, latest_html_name):
                    stale_ptr = folder / stale_ptr_name
                    if stale_ptr.is_symlink():
                        stale_ptr.unlink()
                run_ev = {
                    'type': 'FORMAL_CHECK',
                    'run_id': run_id,
                    'nl_version': eff_nl_version,
                    'snapshot_id': eff_snapshot_id,
                    'baseline_snapshot_id': eff_baseline_snap_id,
                    'plugins': plugins_executed,
                    'state': state,
                    'time': report['run_at'],
                    'json': check_rel,
                    'excel': str(excel.relative_to(folder)) if render else None,
                    'html': str(html.relative_to(folder)) if render else None,
                }
                if ip is not None:
                    run_ev['business_ip'] = ip
                    run_ev['track_id'] = f'{vendor}/{library}::{ip}'
                _append_run(log, run_ev)
    finally:
        _cleanup_staged()

    from ._projection_events import notify_library_changed
    notify_library_changed(work, vendor, library)

    if render:
        from .path_acceptance import report_cache_is_current
        if not (reused and report_cache_is_current(folder, excel, ip) and excel.stat().st_mtime_ns >= check.stat().st_mtime_ns):
            renderer = single_renderer or render_excel_from_formal_check
            renderer(work, vendor, library, check.name, excel)
            if excel.is_file():
                with locked(folder):
                    latest_json_ptr = folder / latest_json_name
                    if latest_json_ptr.is_symlink() and os.readlink(latest_json_ptr) == check_rel:
                        update_pointer(folder, latest_xlsx_name, str(excel.relative_to(folder)))
        if not (reused and report_cache_is_current(folder, html, ip) and html.stat().st_mtime_ns >= check.stat().st_mtime_ns):
            render_html_from_formal_check(work, vendor, library, check.name, html)
            if html.is_file():
                with locked(folder):
                    latest_json_ptr = folder / latest_json_name
                    if latest_json_ptr.is_symlink() and os.readlink(latest_json_ptr) == check_rel:
                        update_pointer(folder, latest_html_name, str(html.relative_to(folder)))

    verdict = evaluate_check_verdict(report)
    ret = {
        'target_kind': 'FORMAL_SNAPSHOT',
        'state': state,
        'quality_code': verdict['code'],
        'quality_text': verdict['text'],
        'nl_version': eff_nl_version,
        'snapshot_id': eff_snapshot_id,
        'baseline_snapshot_id': eff_baseline_snap_id,
        'run_id': run_id,
        'check': str(check),
        'excel': str(excel) if render else None,
        'html': str(html) if (render and html.is_file()) else None,
        'reused': reused,
        'raw_reuse': raw_reuse_summary,
        'sha256_mode': tooling_block['sha256_mode'],
        'stat_trusted_files': stat_trusted_files,
        'formal_health': formal_health_block,
    }
    if ip is not None:
        ret['business_ip'] = ip
        ret['track_id'] = f'{vendor}/{library}::{ip}'
    return ret


def _resolve_auto_baseline_snapshot(folder: Path, eff_nl_version: str, eff_snapshot_id: str) -> tuple[str | None, dict | None]:
    """Return `(prev_snapshot_id, prev_doc)` in the same NL stage immediately preceding `eff_snapshot_id`."""
    prev_snaps = []
    for p in archive_files(folder, 'formal', f'formal_{eff_nl_version}_*.json'):
        if p.is_symlink() or not p.is_file():
            continue
        try:
            d = read_json_readonly(p, 'formal_path')
        except (OSError, ValueError, TypeError):
            continue
        if d.get('version') != eff_nl_version:
            continue
        try:
            obs_norm = utc_text(instant(d.get('observed_at', '')))
        except (ValueError, TypeError):
            obs_norm = str(d.get('observed_at', ''))
        prev_snaps.append((obs_norm, p.name, d))
    prev_snaps.sort(key=lambda x: (x[0], x[1]))
    cur_idx = next((i for i, x in enumerate(prev_snaps) if x[1] == eff_snapshot_id), -1)
    if cur_idx > 0:
        return prev_snaps[cur_idx - 1][1], prev_snaps[cur_idx - 1][2]
    return None, None


def is_formal_snapshot_check_fresh(
    work,
    vendor: str,
    library: str,
    *,
    nl_version: str | None = None,
    snapshot_id: str | None = None,
    baseline_mode: str = 'auto',
    business_ip: str | None = None,
    plugins: list[str] | None = None,
    trust_raw_stat: bool | None = None,
) -> tuple[bool, dict | None, str]:
    """Zero-I/O freshness check: decide whether a library's latest Formal snapshot already has an up-to-date check.

    Reads ONLY archived JSON metadata (`formal_*.json`, `log/formal_check_*.json`, config) —
    performs ZERO RAW/NL file reads, ZERO sha256 hashing, and ZERO parsing.
    """
    from .minimal_effective import _norm_business_ip
    from .path_config import (
        config_check_policy_digests,
        effective_check_plugins,
        liberty_filter_evidence,
        liberty_parse_filter,
        library_ip_config,
        select_liberty_files,
        skip_parse_views,
        trust_raw_stat_for_formal,
    )
    from .view_pairing import load_view_pairing, view_pairing_digest

    work_path = Path(work)
    ip = _norm_business_ip(business_ip)
    folder = library_folder(work_path, vendor, library)
    snap_path, formal_doc = resolve_formal_snapshot(
        folder, vendor, library, nl_version=nl_version, snapshot_id=snapshot_id,
    )
    eff_nl_version = formal_doc['version']
    eff_snapshot_id = snap_path.name

    eff_baseline_snap_id = None
    if baseline_mode in ('auto', '__prev_snapshot__'):
        eff_baseline_snap_id, _ = _resolve_auto_baseline_snapshot(folder, eff_nl_version, eff_snapshot_id)
    elif baseline_mode and baseline_mode != 'none':
        eff_baseline_snap_id = baseline_mode

    ip_cfg = library_ip_config(work_path, vendor, library)
    eff_ip_type = ip_cfg.get('ip_type')
    configured_plugins = effective_check_plugins(
        work_path, vendor, library, ip_type=eff_ip_type, explicit_plugins=plugins,
    )
    all_candidates = [name for name, _ in resolve_path_plugins(configured_plugins)]
    if plugins is None and eff_baseline_snap_id is None:
        selected_plugins = [
            name for name in all_candidates
            if not PATH_CHECK_PLUGIN_META.get(name, {}).get('requires_baseline', False)
        ] or all_candidates
    else:
        selected_plugins = all_candidates

    existing = find_latest_formal_check(
        work_path,
        vendor,
        library,
        nl_version=eff_nl_version,
        snapshot_id=eff_snapshot_id,
        baseline_snapshot_id=eff_baseline_snap_id,
        business_ip=ip,
        plugins=selected_plugins,
    )
    if existing is None:
        any_stage_chk = list_formal_checks(work_path, vendor, library, nl_version=eff_nl_version, business_ip=ip)
        return False, None, ('NEW_SNAPSHOT_OR_BASELINE' if any_stage_chk else 'UNCHECKED')

    chk_path = Path(existing['check_path'])
    try:
        doc = read_json_readonly(chk_path, 'formal_check_result_path')
    except (OSError, ValueError, TypeError):
        return False, None, 'CORRUPT_CHECK'

    tooling = doc.get('tooling') or {}
    expected_pvers = {
        name: str(PATH_CHECK_PLUGIN_META.get(name, {}).get('version') or '1.0')
        for name in selected_plugins
    }
    if (tooling.get('plugin_versions') or {}) != expected_pvers:
        return False, None, 'PLUGIN_VERSION_CHANGED'

    # Parser signature upgrade detection (fixes stale PASS after parser bugfix)
    saved_psigs = tooling.get('parser_signatures') or {}
    cur_supported = supported_views()
    for view_k, saved_sig in saved_psigs.items():
        if view_k in cur_supported:
            cur_sig = parser_signature(view_k, allow_pg=True)
            if saved_sig != cur_sig:
                return False, None, 'PARSER_SIGNATURE_CHANGED'

    expected_skip = sorted(skip_parse_views(work_path, vendor, library))
    if sorted(tooling.get('skipped_views') or ()) != expected_skip:
        return False, None, 'SKIP_VIEWS_CHANGED'

    vp_digest = view_pairing_digest(load_view_pairing(work_path, vendor, library))
    if tooling.get('view_pairing_digest') != vp_digest:
        return False, None, 'VIEW_PAIRING_CHANGED'

    # Check policy digests (plugin_params, corner_acceptance, pvt_rc_custom_rules)
    policy_digests = config_check_policy_digests(work_path, vendor, library, ip_type=eff_ip_type)
    if tooling.get('plugin_params_digest') != policy_digests['plugin_params_digest']:
        return False, None, 'PLUGIN_PARAMS_CHANGED'
    if tooling.get('corner_acceptance_digest') != policy_digests['corner_acceptance_digest']:
        return False, None, 'CORNER_ACCEPTANCE_CHANGED'
    if tooling.get('pvt_rc_rules_digest') != policy_digests['pvt_rc_rules_digest']:
        return False, None, 'PVT_RC_RULES_CHANGED'

    # Liberty sampling policy change detection (e.g., disabling sampling before tapeout!)
    doc_files = doc.get('files') or []
    skipped_set = set(expected_skip)
    lef_paths = [] if 'LEF' in skipped_set else [f['path'] for f in doc_files if f.get('view') == 'LEF']
    lib_paths = [] if 'LIBERTY' in skipped_set else [f['path'] for f in doc_files if f.get('view') == 'LIBERTY']
    cur_lf = liberty_filter_evidence(
        select_liberty_files(lib_paths, liberty_parse_filter(work_path, vendor, library), lef_paths=lef_paths)
    )
    saved_lf = tooling.get('liberty_filter')
    if bool((cur_lf or {}).get('applied')) != bool((saved_lf or {}).get('applied')):
        return False, None, 'LIBERTY_FILTER_CHANGED'
    if (cur_lf or {}).get('applied') and cur_lf != saved_lf:
        return False, None, 'LIBERTY_FILTER_CHANGED'

    eff_trust_stat = trust_raw_stat_for_formal(work_path) if trust_raw_stat is None else bool(trust_raw_stat)
    if not eff_trust_stat and tooling.get('sha256_mode') == 'STAT_TRUSTED':
        return False, None, 'SHA256_MODE_UPGRADED_TO_STRICT'

    return True, existing, 'FRESH'


def run_formal_stage_checks(
    work,
    *,
    nl_version: str | None = None,
    baseline_mode: str = 'auto',
    only_pending: bool = True,
    plugins: list[str] | None = None,
    reuse_raw: bool = True,
    trust_raw_stat: bool | None = None,
    render: bool = False,
    single_renderer=None,
    progress_cb=None,
    cancel_event=None,
) -> dict:
    """Batch-run Formal NL checks across libraries in a Formal NL stage.

    - `only_pending=True` (default): Zero-I/O pre-check skips libraries whose latest NL snapshot
      already has a fresh Formal check matching current baseline/plugins/policy (0 sha256, 0 parsing!).
    - `only_pending=False`: Forces full re-verification across every library in the stage.
    - `baseline_mode='auto'`: compares each library's latest stage snapshot against its immediately
      preceding snapshot in the same stage (or static check on first snapshot).
    """
    from ai_lib_qor.sources.source_discovery import natural_version_key
    from .formal_health import list_library_formal_snapshots as _list_lib_snaps

    work_path = Path(work)
    libs_root = work_path / 'libraries'
    all_stage_vers: set[str] = set(_parse_formal_observations(work_path).keys())
    snaps_by_lib: dict[tuple[str, str], list[dict]] = {}
    if libs_root.is_dir() and not libs_root.is_symlink():
        for vdir in sorted(libs_root.iterdir()):
            if not vdir.is_dir() or vdir.is_symlink():
                continue
            for ldir in sorted(vdir.iterdir()):
                if not ldir.is_dir() or ldir.is_symlink():
                    continue
                snaps = _list_lib_snaps(work_path, vdir.name, ldir.name)
                if snaps:
                    snaps_by_lib[(vdir.name, ldir.name)] = snaps
                    for s in snaps:
                        if s.get('nl_version'):
                            all_stage_vers.add(s['nl_version'])
    stage_vers = sorted(all_stage_vers, key=natural_version_key)
    if nl_version and nl_version not in stage_vers:
        raise ValueError(f'未找到 NL 阶段 {nl_version} 的 Formal 快照')
    if not stage_vers:
        return {
            'nl_version': nl_version,
            'baseline_mode': baseline_mode,
            'only_pending': bool(only_pending),
            'total_libraries': 0,
            'checked': 0,
            'skipped_fresh': 0,
            'succeeded': 0,
            'failed': 0,
            'errors': 0,
            'results': [],
        }
    target_ver = nl_version or stage_vers[-1]

    targets: list[tuple[str, str]] = [
        (vname, lname)
        for (vname, lname), snaps in sorted(snaps_by_lib.items())
        if any(s.get('nl_version') == target_ver for s in snaps)
    ]

    results: list[dict] = []
    pass_cnt = fail_cnt = err_cnt = skipped_fresh_cnt = checked_cnt = 0
    eff_base = 'auto' if str(baseline_mode or 'auto').lower() in ('auto', '__prev_snapshot__') else None

    pending_targets: list[tuple[str, str, str]] = []
    for vname, lname in targets:
        check_cancel(cancel_event, f'Formal 阶段批量体检 {target_ver} 已终止')
        if only_pending:
            fresh, existing, reason = is_formal_snapshot_check_fresh(
                work_path, vname, lname,
                nl_version=target_ver,
                baseline_mode=baseline_mode,
                plugins=plugins,
                trust_raw_stat=trust_raw_stat,
            )
            if fresh and existing is not None:
                skipped_fresh_cnt += 1
                qcode = existing.get('quality_code') or ''
                if qcode == 'FAIL':
                    fail_cnt += 1
                else:
                    pass_cnt += 1
                results.append({
                    'vendor': vname,
                    'library': lname,
                    'status': 'SKIPPED_FRESH',
                    'quality_code': qcode,
                    'quality_text': existing.get('quality_text', ''),
                    'snapshot_id': existing.get('snapshot_id'),
                    'baseline_snapshot_id': existing.get('baseline_snapshot_id'),
                    'check_name': existing.get('check_name', ''),
                    'reused': True,
                })
                continue
            pending_targets.append((vname, lname, reason))
        else:
            pending_targets.append((vname, lname, 'FORCED'))

    total_to_run = len(pending_targets)
    if total_to_run == 0:
        emit_progress(
            progress_cb,
            'CHECK',
            f'Formal {target_ver} 全部 {len(targets)} 个库均为最新已检快照，零 I/O 跳过',
            completed=len(targets),
            total=max(1, len(targets)),
        )
        return {
            'nl_version': target_ver,
            'baseline_mode': baseline_mode,
            'only_pending': bool(only_pending),
            'total_libraries': len(targets),
            'checked': 0,
            'skipped_fresh': skipped_fresh_cnt,
            'succeeded': pass_cnt,
            'failed': fail_cnt,
            'errors': 0,
            'results': results,
        }

    for idx_i, (vname, lname, _reason) in enumerate(pending_targets, 1):
        check_cancel(cancel_event, f'Formal 阶段批量体检 {target_ver} 已终止')
        emit_progress(
            progress_cb,
            'CHECK',
            f'Formal {target_ver} {"增量" if only_pending else "全量"}体检 {vname}/{lname} ({idx_i}/{total_to_run}，已跳过 {skipped_fresh_cnt} 个未变库)',
            completed=idx_i - 1,
            total=total_to_run,
        )
        try:
            res = run_formal_check(
                work_path,
                vname,
                lname,
                nl_version=target_ver,
                baseline_snapshot_id=eff_base,
                plugins=plugins,
                reuse_raw=reuse_raw,
                trust_raw_stat=trust_raw_stat,
                render=render,
                single_renderer=single_renderer,
                cancel_event=cancel_event,
            )
            checked_cnt += 1
            qcode = res.get('quality_code') or ''
            if qcode == 'FAIL':
                fail_cnt += 1
            else:
                pass_cnt += 1
            results.append({
                'vendor': vname,
                'library': lname,
                'status': 'OK',
                'quality_code': qcode,
                'quality_text': res.get('quality_text', ''),
                'snapshot_id': res.get('snapshot_id'),
                'baseline_snapshot_id': res.get('baseline_snapshot_id'),
                'check_name': Path(res['check']).name if res.get('check') else '',
                'reused': bool(res.get('reused')),
            })
        except Exception as exc:
            err_cnt += 1
            results.append({
                'vendor': vname,
                'library': lname,
                'status': 'ERROR',
                'error': f'{type(exc).__name__}: {exc}',
            })

    emit_progress(
        progress_cb,
        'CHECK',
        f'Formal {target_ver} 体检完成：实检 {checked_cnt} · 跳过未变 {skipped_fresh_cnt} · 失败 {fail_cnt}',
        completed=total_to_run,
        total=total_to_run,
    )
    return {
        'nl_version': target_ver,
        'baseline_mode': baseline_mode,
        'only_pending': bool(only_pending),
        'total_libraries': len(targets),
        'checked': checked_cnt,
        'skipped_fresh': skipped_fresh_cnt,
        'succeeded': pass_cnt,
        'failed': fail_cnt,
        'errors': err_cnt,
        'results': results,
    }
