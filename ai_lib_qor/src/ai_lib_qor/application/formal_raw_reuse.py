"""3-Layer Safe RAW-to-Formal Check Reuse & Controlled Stat-Trusted Fingerprint Engine (Layer 5).

Architectural invariants (strictly aligned with AGENTS.md):
1. Reuse ONLY verified check evidence & rule conclusions; NEVER reuse human acceptance status.
2. Manifest / Set-level rules (`LIB_DB_PAIRING`, `CORNER_ACCEPTANCE`, `PVT_CORNER_DIFF`,
   `FORMAL_SNAPSHOT_LINK_CONFLICT`) ALWAYS run freshly on the actual Formal NL snapshot (~1-2ms)
   so missing links, missing `.db`, missing corners, or symlink conflicts are NEVER masked.
3. Layer 1 (Exact-Set Reuse): When the Formal NL snapshot has 0 link conflicts and its exact
   `(view, path, version, absolute_path)` member set equals a saved RAW `check_*.json` with
   matching plugin versions, skip_parse_views, view_pairing_digest, liberty_filter, and default/matching
   plugin params, all eligible static FACTS check results are inherited directly with explicit
   `reused_from = <raw_check_filename>` provenance.
4. Layer 2 (Granular Input-Digest Reuse): When Formal NL is a partial promotion or mixed-version
   snapshot, individual check records (single-file checks or pairwise checks like `LEF_LIBERTY_PIN_MATCH`
   and `*_DIFF`) are matched strictly by `(check_id, plugin_version, sorted_input_file_sha256_tuples)`.
   Novel mixed-version pairs (e.g., `v3.lef <-> v2.lib`) ALWAYS miss cache and are recomputed!
5. Layer 3 (Controlled Stat-Trusted Fast Mode, OFF by default): When explicitly enabled via
   `trust_raw_stat_for_formal=True` (or `--trust-raw-stat`), verifies `(size, mtime_ns)` against L1
   `raw_observations.tsv` AND verifies the cached `fact_ca_*.json.gz` blob matches the recorded
   `source_sha256` from a saved check report — skipping full-file byte reads for sha256 on read-only
   NFS archives, while honestly disclosing `sha256_mode='STAT_TRUSTED'` in `tooling` and `note`.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from ai_lib_qor.checks.path_plugins import PATH_CHECK_PLUGIN_META
from ai_lib_qor.versions.store import read_json_readonly


def _params_digest(params: dict | None) -> str:
    if not isinstance(params, dict) or not params:
        return ''
    return hashlib.sha256(json.dumps(params, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()[:16]


def _iter_recent_raw_checks(folder: Path, vendor: str, library: str, *, business_ip: str | None = None, limit: int = 20) -> list[tuple[str, dict]]:
    """Read recent immutable `log/check_*.json` reports for this library/track (newest first)."""
    log_dir = folder / 'log'
    if not log_dir.is_dir() or log_dir.is_symlink():
        return []
    try:
        candidates = sorted(
            (p for p in log_dir.glob('check_*.json') if p.is_file() and not p.is_symlink()),
            key=lambda p: (p.stat().st_mtime_ns, p.name),
            reverse=True,
        )
    except OSError:
        return []

    out: list[tuple[str, dict]] = []
    for p in candidates:
        if len(out) >= limit:
            break
        try:
            doc = read_json_readonly(p, 'check_result_path')
        except (OSError, ValueError, TypeError):
            continue
        if (doc.get('vendor'), doc.get('library')) != (vendor, library):
            continue
        if business_ip is not None and doc.get('business_ip') != business_ip:
            continue
        if business_ip is None and doc.get('business_ip') is not None:
            continue
        out.append((p.name, doc))
    return out


def build_stat_trusted_sha256_index(folder: Path, vendor: str, library: str, *, max_reports: int = 24) -> dict[tuple[str, str, str, str], dict]:
    """Build `(view, source_version, rel_path, absolute_path) -> {source_sha256, pool_file, parser_sig}` from saved checks.

    Strictly read-only over saved `log/check_*.json` and `log/formal_check_*.json` reports.
    Used ONLY when Layer 3 (`trust_raw_stat_for_formal`) is explicitly enabled AND `(size, mtime_ns)`
    matches L1 `raw_observations.tsv`.
    """
    log_dir = folder / 'log'
    if not log_dir.is_dir() or log_dir.is_symlink():
        return {}
    files: list[Path] = []
    for pat in ('check_*.json', 'formal_check_*.json'):
        try:
            found = sorted(
                (p for p in log_dir.glob(pat) if p.is_file() and not p.is_symlink()),
                key=lambda x: (x.stat().st_mtime_ns, x.name),
                reverse=True,
            )
            files.extend(found[:max_reports])
        except OSError:
            pass

    index: dict[tuple[str, str, str, str], dict] = {}
    for p in files:
        try:
            doc = read_json_readonly(p)
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(doc, dict) or (doc.get('vendor'), doc.get('library')) != (vendor, library):
            continue
        ev = doc.get('facts_evidence')
        if not isinstance(ev, dict):
            continue
        for ptr in ev.values():
            if not isinstance(ptr, dict):
                continue
            src = ptr.get('source') or {}
            view = str(ptr.get('view') or '').upper()
            sver = str(src.get('version') or '')
            srel = str(src.get('relative_path') or '')
            sabs = str(src.get('absolute_path') or '')
            sha = str(ptr.get('source_sha256') or '')
            pool_rel = str(ptr.get('pool_file') or '')
            if not (view and sver and srel and sabs and sha and pool_rel):
                continue
            key = (view, sver, srel, sabs)
            if key not in index:
                index[key] = {'source_sha256': sha, 'pool_file': pool_rel}
    return index


def _ptr_parser_sig(ptr: dict, tooling: dict | None = None) -> str:
    view = str(ptr.get('view') or '').upper()
    if isinstance(tooling, dict):
        ps = tooling.get('parser_signatures')
        if isinstance(ps, dict) and view in ps and ps[view]:
            return str(ps[view])
    parser_obj = ptr.get('parser')
    if isinstance(parser_obj, dict) and parser_obj.get('name') and parser_obj.get('version'):
        return f"{parser_obj['name']}@{parser_obj['version']}"
    return ''


def _check_input_signature(
    check_item: dict,
    facts_ev: dict,
    tooling: dict | None = None,
) -> tuple[tuple[str, str, str, str], ...] | None:
    """Resolve a check item's `facts_refs` into a canonical sorted tuple of `(view, parser_sig, source_sha256, rel_path)`."""
    refs = check_item.get('facts_refs') or []
    if not refs:
        return None
    sigs: list[tuple[str, str, str, str]] = []
    for ref in refs:
        ptr = facts_ev.get(ref) or facts_ev.get(Path(str(ref)).name)
        if not isinstance(ptr, dict):
            return None
        sha = str(ptr.get('source_sha256') or '')
        view = str(ptr.get('view') or '').upper()
        rel = str((ptr.get('source') or {}).get('relative_path') or '')
        psig = _ptr_parser_sig(ptr, tooling)
        if not (sha and view and rel and psig):
            return None
        sigs.append((view, psig, sha, rel))
    return tuple(sorted(sigs))


def _remap_check_item_refs(
    check_item: dict,
    raw_ev: dict,
    target_ref_by_sig: dict[tuple[str, str, str, str], str],
    source_check_name: str,
    raw_tooling: dict | None = None,
) -> dict | None:
    """Clone a RAW check item, remapping its `facts_refs` to the current Formal check's fact IDs."""
    new_refs: list[str] = []
    for ref in (check_item.get('facts_refs') or []):
        ptr = raw_ev.get(ref) or raw_ev.get(Path(str(ref)).name)
        if not isinstance(ptr, dict):
            return None
        sig = (
            str(ptr.get('view') or '').upper(),
            _ptr_parser_sig(ptr, raw_tooling),
            str(ptr.get('source_sha256') or ''),
            str((ptr.get('source') or {}).get('relative_path') or ''),
        )
        mapped = target_ref_by_sig.get(sig)
        if not mapped:
            return None
        new_refs.append(mapped)

    cloned = {
        'check_id': check_item['check_id'],
        'scope_file_keys': list(check_item.get('scope_file_keys') or []),
        'result': check_item['result'],
        'coverage': check_item['coverage'],
        'facts_refs': new_refs,
        'detail': check_item['detail'],
        'reused_from': source_check_name,
    }
    if check_item.get('severity'):
        cloned['severity'] = check_item['severity']
    if 'findings' in check_item and check_item['findings'] is not None:
        cloned['findings'] = json.loads(json.dumps(check_item['findings']))
    return cloned


def _liberty_filter_equivalent(raw_lf: dict | None, cur_lf: dict | None) -> bool:
    r_app = bool((raw_lf or {}).get('applied'))
    c_app = bool((cur_lf or {}).get('applied'))
    if r_app != c_app:
        return False
    if not r_app:
        return True
    return dict(raw_lf or {}) == dict(cur_lf or {})


def evaluate_raw_reuse_plan(
    folder: Path,
    vendor: str,
    library: str,
    *,
    business_ip: str | None = None,
    target: dict[tuple[str, str], dict],
    link_conflicts: list[dict],
    selected_plugins: list[str],
    skipped_views: set[str],
    vp_digest: str | None,
    sampling_evidence: dict | None,
    plugin_params: dict | None,
    evidence: dict[str, dict],
    used_parser_sigs: dict[str, str] | None = None,
    plugin_params_digest: str | None = None,
) -> dict[str, Any]:
    """Compute Layer 1 (Exact-Set) and Layer 2 (Granular Input-Digest) reuse plan from saved RAW checks.

    Returns:
        {
            'mode': 'NONE' | 'EXACT_SET' | 'GRANULAR',
            'plugins_to_skip': set[str],            # Static FACTS plugins completely satisfied by RAW reuse
            'reused_checks': list[dict],            # Cloned check items with `reused_from` set
            'granular_index': dict,                 # (check_id, ver, input_sig) -> (raw_name, check_item, raw_ev)
            'source_checks': list[str],             # Unique RAW check filenames referenced
            'reused_plugins': list[str],            # Plugin IDs reused
        }
    """
    raw_checks = _iter_recent_raw_checks(folder, vendor, library, business_ip=business_ip, limit=20)
    if not raw_checks:
        return {
            'mode': 'NONE',
            'plugins_to_skip': set(),
            'reused_checks': [],
            'granular_index': {},
            'source_checks': [],
            'reused_plugins': [],
        }

    cur_tooling = {'parser_signatures': dict(used_parser_sigs or {})}
    cur_params_dig = plugin_params_digest if plugin_params_digest is not None else (_params_digest(plugin_params) or 'default')

    # Map current Formal check's parsed files -> fact_ref ID by canonical content + parser signature
    target_ref_by_sig: dict[tuple[str, str, str, str], str] = {}
    target_sigs_by_view: dict[str, set[tuple[str, str, str, str]]] = {}
    for fact_ref, ptr in evidence.items():
        if not isinstance(ptr, dict):
            continue
        v = str(ptr.get('view') or '').upper()
        sha = str(ptr.get('source_sha256') or '')
        rel = str((ptr.get('source') or {}).get('relative_path') or '')
        psig = _ptr_parser_sig(ptr, cur_tooling)
        if v and sha and rel and psig:
            sig = (v, psig, sha, rel)
            target_ref_by_sig[sig] = fact_ref
            target_sigs_by_view.setdefault(v, set()).add(sig)

    formal_member_set = {
        (view, rel, str(src.get('version') or ''), str(src.get('path') or ''))
        for (view, rel), src in target.items()
    }
    cur_skip_sorted = sorted(skipped_views)
    p_params = plugin_params if isinstance(plugin_params, dict) else {}

    def _parser_sigs_compatible(raw_tool: dict, views: set[str] | None = None) -> bool:
        raw_ps = raw_tool.get('parser_signatures') or {}
        cur_ps = cur_tooling['parser_signatures']
        if not cur_ps:
            return True
        keys = (views & set(cur_ps.keys())) if views is not None else set(cur_ps.keys())
        return all(raw_ps.get(v) == cur_ps.get(v) for v in keys)

    def _params_digest_compatible(raw_tool: dict) -> bool:
        raw_dig = raw_tool.get('plugin_params_digest')
        return raw_dig == cur_params_dig

    # Candidate static FACTS plugins (NEVER skip MANIFEST rules or DIFF rules at Layer 1)
    static_facts_plugins = [
        pname for pname in selected_plugins
        if not PATH_CHECK_PLUGIN_META.get(pname, {}).get('requires_baseline', False)
        and PATH_CHECK_PLUGIN_META.get(pname, {}).get('needs_facts', True)
        and PATH_CHECK_PLUGIN_META.get(pname, {}).get('category', 'FACTS') != 'MANIFEST'
    ]

    # =========================================================================
    # LAYER 1: Exact-Set Reuse (Formal member set == RAW check member set & 0 link conflicts)
    # =========================================================================
    if not link_conflicts and static_facts_plugins:
        for raw_name, raw_doc in raw_checks:
            raw_files = raw_doc.get('files') or []
            raw_member_set = {
                (str(f.get('view') or ''), str(f.get('path') or ''), str(f.get('version') or ''), str(f.get('absolute_path') or ''))
                for f in raw_files
            }
            if raw_member_set != formal_member_set:
                continue
            r_tool = raw_doc.get('tooling') or {}
            if sorted(r_tool.get('skipped_views') or ()) != cur_skip_sorted:
                continue
            if r_tool.get('view_pairing_digest') != vp_digest:
                continue
            if not _params_digest_compatible(r_tool):
                continue
            if not _parser_sigs_compatible(r_tool):
                continue
            if not _liberty_filter_equivalent(r_tool.get('liberty_filter'), sampling_evidence):
                continue

            raw_pvers = r_tool.get('plugin_versions') or {}
            raw_ev = raw_doc.get('facts_evidence') or {}
            plugins_reused: set[str] = set()
            reused_items: list[dict] = []

            for pname in static_facts_plugins:
                cur_ver = str(PATH_CHECK_PLUGIN_META.get(pname, {}).get('version') or '1.0')
                if raw_pvers.get(pname) != cur_ver:
                    continue
                matched_raw = [c for c in (raw_doc.get('checks') or []) if c.get('check_id') == pname]
                if not matched_raw:
                    continue
                if any(c.get('result') not in ('PASS', 'FAIL') for c in matched_raw):
                    continue
                remapped_all: list[dict] = []
                all_ok = True
                for c in matched_raw:
                    mc = _remap_check_item_refs(c, raw_ev, target_ref_by_sig, raw_name, raw_tooling=r_tool)
                    if mc is None:
                        all_ok = False
                        break
                    remapped_all.append(mc)
                if all_ok and remapped_all:
                    plugins_reused.add(pname)
                    reused_items.extend(remapped_all)

            if plugins_reused:
                return {
                    'mode': 'EXACT_SET',
                    'plugins_to_skip': plugins_reused,
                    'reused_checks': reused_items,
                    'granular_index': {},
                    'source_checks': [raw_name],
                    'reused_plugins': sorted(plugins_reused),
                }

    # =========================================================================
    # LAYER 2: Granular Input-Digest Reuse (for partial promotion / mixed-version NL!)
    # =========================================================================
    # Index every eligible (PASS/FAIL) non-MANIFEST FACTS check item by exact (view, parser_sig, sha256, rel) tuple!
    granular_index: dict[tuple[str, str, tuple[tuple[str, str, str, str], ...]], tuple[str, dict, dict]] = {}
    for raw_name, raw_doc in raw_checks:
        r_tool = raw_doc.get('tooling') or {}
        if r_tool.get('view_pairing_digest') != vp_digest:
            continue
        if not _params_digest_compatible(r_tool):
            continue
        raw_pvers = r_tool.get('plugin_versions') or {}
        raw_ev = raw_doc.get('facts_evidence') or {}
        for c in (raw_doc.get('checks') or []):
            cid = str(c.get('check_id') or '')
            meta = PATH_CHECK_PLUGIN_META.get(cid, {})
            if meta.get('category') == 'MANIFEST' or not meta.get('needs_facts', True):
                continue
            if c.get('result') not in ('PASS', 'FAIL'):
                continue
            cur_ver = str(meta.get('version') or '1.0')
            if raw_pvers.get(cid) != cur_ver:
                continue
            in_sig = _check_input_signature(c, raw_ev, r_tool)
            if not in_sig:
                continue
            key = (cid, cur_ver, in_sig)
            if key not in granular_index:
                granular_index[key] = (raw_name, c, raw_ev)

    # Also check whole-view-slice match for static FACTS plugins (e.g., LEF+LIBERTY set identical even if GDS/DOC differ!)
    plugins_reused_l2: set[str] = set()
    reused_items_l2: list[dict] = []
    source_checks_l2: set[str] = set()

    if not link_conflicts:
        for pname in static_facts_plugins:
            meta = PATH_CHECK_PLUGIN_META.get(pname, {})
            req_views = {v.upper() for v in (meta.get('required_views') or ())}
            if not req_views:
                continue
            cur_ver = str(meta.get('version') or '1.0')
            cur_view_sigs = set()
            for rv in req_views:
                cur_view_sigs.update(target_sigs_by_view.get(rv, ()))
            if not cur_view_sigs:
                continue

            for raw_name, raw_doc in raw_checks:
                r_tool = raw_doc.get('tooling') or {}
                if (r_tool.get('plugin_versions') or {}).get(pname) != cur_ver:
                    continue
                if r_tool.get('view_pairing_digest') != vp_digest:
                    continue
                if not _params_digest_compatible(r_tool):
                    continue
                if not _parser_sigs_compatible(r_tool, req_views):
                    continue
                raw_ev = raw_doc.get('facts_evidence') or {}
                raw_view_sigs = {
                    (
                        str(ptr.get('view') or '').upper(),
                        _ptr_parser_sig(ptr, r_tool),
                        str(ptr.get('source_sha256') or ''),
                        str((ptr.get('source') or {}).get('relative_path') or ''),
                    )
                    for ptr in raw_ev.values()
                    if isinstance(ptr, dict) and str(ptr.get('view') or '').upper() in req_views
                    and ptr.get('source_sha256') and _ptr_parser_sig(ptr, r_tool)
                }
                if raw_view_sigs != cur_view_sigs:
                    continue
                matched_raw = [c for c in (raw_doc.get('checks') or []) if c.get('check_id') == pname]
                if not matched_raw or any(c.get('result') not in ('PASS', 'FAIL') for c in matched_raw):
                    continue
                remapped_all: list[dict] = []
                all_ok = True
                for c in matched_raw:
                    mc = _remap_check_item_refs(c, raw_ev, target_ref_by_sig, raw_name, raw_tooling=r_tool)
                    if mc is None:
                        all_ok = False
                        break
                    remapped_all.append(mc)
                if all_ok and remapped_all:
                    plugins_reused_l2.add(pname)
                    reused_items_l2.extend(remapped_all)
                    source_checks_l2.add(raw_name)
                    break

    return {
        'mode': 'GRANULAR' if plugins_reused_l2 else 'NONE',
        'plugins_to_skip': plugins_reused_l2,
        'reused_checks': reused_items_l2,
        'granular_index': granular_index,
        'source_checks': sorted(source_checks_l2),
        'reused_plugins': sorted(plugins_reused_l2),
    }


def annotate_granular_pairwise_reuse(
    checks: list[dict],
    evidence: dict[str, dict],
    granular_index: dict,
    *,
    already_reused_checks: list[dict],
    already_sources: list[str],
    already_plugins: list[str],
    initial_mode: str,
    used_parser_sigs: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Post-annotate any per-file / per-pair check items whose exact input sha256 tuple matches RAW history.

    For mixed-version snapshots (e.g., `v3.lef + v2.lib`), unchanged pairs (`v2.lef <-> v2.lib`) get
    cleanly linked to their originating RAW check provenance while novel pairs stay freshly computed.
    """
    sources = set(already_sources)
    plugins = set(already_plugins)
    reused_cnt = len(already_reused_checks)
    recomputed_cnt = 0
    cur_tooling = {'parser_signatures': dict(used_parser_sigs or {})}

    for c in checks:
        if c.get('reused_from'):
            sources.add(c['reused_from'])
            plugins.add(c['check_id'])
            continue
        cid = str(c.get('check_id') or '')
        meta = PATH_CHECK_PLUGIN_META.get(cid, {})
        cur_ver = str(meta.get('version') or '1.0')
        in_sig = _check_input_signature(c, evidence, cur_tooling)
        hit = granular_index.get((cid, cur_ver, in_sig)) if in_sig else None
        if hit is not None:
            raw_name, raw_c, _ = hit
            if raw_c.get('result') == c.get('result') and raw_c.get('detail') == c.get('detail'):
                c['reused_from'] = raw_name
                sources.add(raw_name)
                plugins.add(cid)
                reused_cnt += 1
                continue
        recomputed_cnt += 1

    mode = initial_mode
    if mode == 'NONE' and reused_cnt > 0:
        mode = 'GRANULAR'
    return {
        'mode': mode,
        'source_checks': sorted(sources),
        'reused_check_count': reused_cnt,
        'recomputed_check_count': recomputed_cnt,
        'reused_plugins': sorted(plugins),
    }
