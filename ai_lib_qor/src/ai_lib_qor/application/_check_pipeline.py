"""Shared internal check-pipeline primitives for RAW Effective and Formal NL checks (Layer 4).

Unifies the proven drift surfaces between `minimal_checks.py` and `formal_checks.py`
without coupling EffectiveVersion and FormalSnapshot schemas or orchestration:
1. Canonical semantic-signature normalization (`canonical_fact_ref_key`, `normalize_facts_refs`)
2. File skip / Liberty sampling preparation (`prepare_check_file_selection`)
3. Atomic pool-blob verification & commit (`commit_verified_pool_blobs`)
4. Check-policy `tooling` block assembly (`build_check_policy_tooling`)
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .facts_pool import (
    commit_staged_pool_blob as _commit_staged_pool_blob,
    stage_pool_blob as _stage_pool_blob,
)
from .path_config import (
    config_check_policy_digests,
    liberty_filter_evidence,
    liberty_parse_filter,
    select_liberty_files,
    skip_parse_views,
)


def canonical_fact_ref_key(ref: Any, facts_evidence: dict) -> Any:
    """Map an ephemeral `fact_<uuid>` reference to a stable content-addressed tuple."""
    if not ref:
        return None
    info = facts_evidence.get(str(ref))
    if isinstance(info, dict):
        src = info.get('source') or {}
        return (
            info.get('pool_file') or info.get('source_sha256') or str(ref),
            info.get('view'),
            src.get('version'),
            src.get('relative_path'),
        )
    return str(ref)


def normalize_facts_refs(obj: Any, facts_evidence: dict) -> Any:
    """Recursively replace `facts_refs` lists with stable canonical tuples for dedup comparison."""
    if isinstance(obj, dict):
        return {
            k: (
                [canonical_fact_ref_key(r, facts_evidence) for r in v]
                if k == 'facts_refs' and isinstance(v, list)
                else normalize_facts_refs(v, facts_evidence)
            )
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [normalize_facts_refs(item, facts_evidence) for item in obj]
    return obj


def prepare_check_file_selection(
    work,
    vendor: str,
    library: str,
    target: dict[tuple[str, str], dict],
) -> dict[str, Any]:
    """Resolve `skip_parse_views` and `liberty_parse_filter` identically for RAW & Formal checks."""
    skipped_views_list = skip_parse_views(work, vendor, library)
    skipped_views = set(skipped_views_list)
    lef_target_paths = [] if 'LEF' in skipped_views else [p for (v, p) in target if v == 'LEF']
    lib_selection = select_liberty_files(
        [] if 'LIBERTY' in skipped_views else [p for (v, p) in target if v == 'LIBERTY'],
        liberty_parse_filter(work, vendor, library),
        lef_paths=lef_target_paths,
    )
    selected_lib_paths = set(lib_selection['selected'])
    lib_skip_note = None
    if lib_selection['applied']:
        kw_desc = f"，关键词: {', '.join(lib_selection['keywords'])}" if lib_selection['keywords'] else ''
        lef_cov_desc = (
            f"，覆盖 {lib_selection['lef_context_covered']}/{lib_selection['lef_context_total']} 个 LEF 目录"
            if lib_selection.get('lef_context_total') else ''
        )
        lib_skip_note = (
            f"按抽样策略跳过（liberty_parse_filter：LIBERTY 共 {lib_selection['total_liberty_files']} 份 > 阈值 "
            f"{lib_selection['threshold']}，已抽样解析 {lib_selection['selected_count']} 份{lef_cov_desc}{kw_desc}；属预期配置）"
        )
    return {
        'skipped_views_list': skipped_views_list,
        'skipped_views': skipped_views,
        'lib_selection': lib_selection,
        'selected_lib_paths': selected_lib_paths,
        'lib_skip_note': lib_skip_note,
        'sampling_evidence': liberty_filter_evidence(lib_selection),
    }


def commit_verified_pool_blobs(
    used_pool_blobs: dict[str, tuple[Path, Path | None]],
    pool_mem: dict[str, dict],
) -> None:
    """Commit all staged pool blobs under `locked(folder)` and guard against concurrent GC eviction."""
    for pool_rel_k, (pool_path, staged_path) in sorted(used_pool_blobs.items()):
        if staged_path is None and not pool_path.is_file():
            mem_blob = pool_mem.get(pool_rel_k)
            if mem_blob is not None:
                staged_path = _stage_pool_blob(pool_path, mem_blob)
            else:
                raise ValueError(f'并发缓存清理移除了共享事实文件，无法提交报告: {pool_rel_k}')
        _commit_staged_pool_blob(staged_path, pool_path)


def build_check_policy_tooling(
    work,
    vendor: str,
    library: str,
    *,
    ip_type: str | None,
    used_parser_sigs: dict[str, str],
    plugins_executed: list[str],
    executed_plugin_versions: dict[str, str],
    plugin_coverage: dict[str, str],
    skipped_views_list: list[str],
    vp_digest: str | None,
    sampling_evidence: dict | None,
    policy_digests: dict[str, str | None] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a consistent `tooling` block (shared by RAW check_result & Formal formal_check_result)."""
    digests = policy_digests if policy_digests is not None else config_check_policy_digests(
        work, vendor, library, ip_type=ip_type,
    )
    tooling_block: dict[str, Any] = {
        'parser_signatures': dict(sorted(used_parser_sigs.items())),
        'plugins': list(plugins_executed),
        'plugin_versions': dict(sorted(executed_plugin_versions.items())),
        'plugin_coverage': dict(plugin_coverage),
        'plugin_params_digest': digests['plugin_params_digest'],
    }
    if digests.get('corner_acceptance_digest') is not None:
        tooling_block['corner_acceptance_digest'] = digests['corner_acceptance_digest']
    if digests.get('pvt_rc_rules_digest') is not None:
        tooling_block['pvt_rc_rules_digest'] = digests['pvt_rc_rules_digest']
    if skipped_views_list:
        tooling_block['skipped_views'] = list(skipped_views_list)
    if vp_digest is not None:
        tooling_block['view_pairing_digest'] = vp_digest
    if sampling_evidence is not None:
        tooling_block['liberty_filter'] = sampling_evidence
    if extra:
        tooling_block.update(extra)
    return tooling_block
