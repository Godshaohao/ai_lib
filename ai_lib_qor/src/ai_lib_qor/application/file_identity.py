"""Path logical-identity normalization and 4-tier lazy content fingerprinting (L0 -> L1 -> L2 -> L3).

Design invariants:
- Pure string path normalization NEVER touches the filesystem and NEVER mutates L1 `delivery_*.json`.
- Wrapper/version prefix stripping is delivery-wide and strictly protected by an intra-delivery collision guard:
  if stripping a prefix would merge two distinct physical paths in the same delivery into one `(view, canonical_path)`,
  that strip step is rejected so coexisting variants are never silently collapsed.
- Content comparison is strictly lazy (never runs during index building):
  - L0 (0 content I/O): `size` inequality -> `MODIFIED`; identical `realpath` or `(st_dev, st_ino)` -> `UNCHANGED` / `RELOCATED_UNCHANGED`.
  - L1 (bounded <= 192KB read: head/mid/tail 64KB `blake2b`): invoked ONLY when logical key matches and size is equal.
    Files <= 192KB are hashed in full (`FULL_BLAKE2B`). Large binaries (`.db/.gds/.oas/.ndm` or > 20MB non-parsed files)
    stop at L1 by default and report honest `RELOCATED_QUICK_MATCH` / `QUICK_MATCH` unless `verify_full_hash=True`.
  - L2 (0 extra I/O): parsed views (`.lef/.lib/.v/.cdl/.spice`) reuse full SHA-256 already computed during parsing.
  - L3 (persistent rebuildable cache): `<library_folder>/log/.fingerprint_cache.json` keyed by
    `(realpath, size, mtime_ns, ctime_ns, ino)` with 50ms racy-mtime guard.
"""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import threading
import time
from typing import Any

from ai_lib_qor.versions.store import write_atomic

SAMPLE_CHUNK_BYTES = 64 * 1024
SAMPLE_TOTAL_THRESHOLD = 3 * SAMPLE_CHUNK_BYTES  # 192 KiB
LARGE_FILE_L1_ONLY_BYTES = 20 * 1024 * 1024      # 20 MiB
_RACY_WINDOW_NS = 50_000_000                     # 50 ms racy-mtime guard
_FINGERPRINT_CACHE_SCHEMA = 'fingerprint_cache.v1'

BINARY_L1_ONLY_VIEWS = frozenset({
    'DB', 'GDS', 'GDSII', 'OAS', 'OASIS', 'NDM',
    'MILKYWAY', 'FRAM', 'CEL', 'CEL_VIEW', 'OA', 'LEF_TAR',
})
BINARY_L1_ONLY_EXTS = frozenset({
    '.db', '.gds', '.gds2', '.gdsii', '.oas', '.oasis', '.ndm',
    '.tar', '.tgz', '.zip', '.bz2', '.xz', '.7z', '.bin',
})

# Technical view / EDA directory names that must NEVER be peeled as generic packaging wrappers.
_TECH_ANCHORS = frozenset({
    'lef', 'lib', 'liberty', 'timing', 'db', 'ccs', 'nldm', 'ecsm', 'lvf', 'pvt',
    'gds', 'gdsii', 'gds2', 'oas', 'oasis', 'ndm', 'oa', 'milkyway', 'fram', 'frame', 'cel',
    'verilog', 'v', 'rtl', 'sv', 'cdl', 'spice', 'sp', 'hspice', 'spectre', 'netlist', 'lvs',
    'doc', 'docs', 'readme', 'spec', 'datasheet', 'release_notes',
    'tf', 'itf', 'tluplus', 'qtech', 'qrc', 'spef', 'spf', 'dspf', 'upf', 'cpf', 'sdc', 'ctl',
    'atpg', 'mbist', 'dft', 'tessent', 'fastscan', 'tmax', 'tetramax',
    'ibis', 's2p', 'model', 'models', 'sim', 'simulation', 'behav', 'behavioral',
    'physical', 'logical', 'frontend', 'backend', 'abstract', 'layout', 'schematic',
    'drc', 'erc', 'ant', 'antenna', 'power', 'esd', 'em', 'apl', 'ir', 'pg',
    'pt', 'primetime', 'innovus', 'icc', 'icc2', 'starrc', 'calibre', 'pegasus', 'pvs', 'tempus', 'voltus',
    'src', 'inc', 'include', 'bin', 'scripts', 'tcl', 'csh', 'cfg', 'config', 'tech', 'views',
})

# Vendor / foundry wrapper directories: peeled ONLY when acting as a sole outer packaging wrapper
# (depth >= 3 and sole immediate child is a non-tech package/version directory, never `synopsys/foo.db`
# or `synopsys/timing/...` or sibling `synopsys/` + `cadence/`).
_VENDOR_WRAPPERS = frozenset({
    'synopsys', 'cadence', 'mentor', 'siemens', 'ansys', 'tsmc', 'smic', 'umc', 'gf', 'samsung',
    'akrostar', 'arm', 'alphawave', 'rambus', 'verisilicon', 'faraday', 'm31', 'ememory', 'inno',
})

# Explicit view anchor directory names used to bound Phase-4 inner version/Latest stripping.
# Only segments strictly BEFORE the first view anchor are eligible for inner version/Latest removal
# so technical sub-versions AFTER a view anchor (e.g. `lef/5.8/foo.lef`) are always preserved.
_VIEW_ANCHOR_DIRS = frozenset({
    'lef', 'lib', 'liberty', 'timing', 'db', 'ccs', 'nldm', 'ecsm', 'lvf',
    'gds', 'gdsii', 'gds2', 'oas', 'oasis', 'ndm', 'oa', 'milkyway', 'fram', 'frame', 'cel',
    'verilog', 'v', 'rtl', 'sv', 'cdl', 'spice', 'sp', 'hspice', 'spectre', 'netlist', 'lvs',
    'tf', 'itf', 'tluplus', 'qtech', 'qrc', 'spef', 'spf', 'dspf', 'upf', 'cpf', 'sdc', 'ctl',
    'atpg', 'mbist', 'dft', 'ibis', 's2p', 'abstract', 'layout', 'schematic', 'physical', 'logical',
    'frontend', 'backend', 'views',
})

_NON_TECH_VIEWS = frozenset({'DOC', 'DOCS', 'README', 'OTHER', 'TEXT', 'TXT', 'PDF'})

# Explicit non-technical sibling root directories allowed to coexist alongside a single technical
# wrapper directory (e.g. `synopsys/<pkg>/<ver>/...` + `doc/...` + `source_package/...`) without
# vetoing Phase-3 outer wrapper peeling, provided those sibling subtrees contain ZERO technical files.
_NON_TECH_SIBLING_DIRS = frozenset({
    'doc', 'docs', 'readme', 'release_notes', 'releasenotes', 'release_note',
    'source_package', 'package_info', 'license', 'licenses', 'misc', 'notes', 'info',
})

# Technical EDA file suffixes that must ALWAYS be treated as technical entries even when an older
# immutable L1 delivery archived them under `OTHER` (e.g. `.oas`/`.oasis` prior to VIEW_EXTENSIONS update).
_TECH_FILE_EXTS = frozenset({
    '.lef', '.lib', '.db', '.gds', '.gds2', '.gdsii', '.oas', '.oasis', '.ndm', '.oa',
    '.v', '.sv', '.vh', '.svh', '.vg', '.cdl', '.sp', '.spice', '.cir', '.scs', '.inc',
    '.sdc', '.upf', '.cpf', '.spef', '.spf', '.dspf', '.tf', '.itf', '.tluplus', '.nxtgrd',
    '.ctl', '.ibs', '.ibis', '.s2p', '.s4p', '.gds_tar', '.lef_tar', '.mdb',
})

# Explicit semantic logic version (bump ONLY when Phase 1-4 path identity logic changes).
IDENTITY_LOGIC_VERSION = '2'

# Version-like directory segment (e.g. `1.00a_pre3`, `1.04a`, `1.01a_ew_pre3`, `3.01a_cust1_pre1`,
# `v1.2`, `rev2_0`, `r1p0`, `20261016`, `2026-12-09`, `rel_1.04`)
_VERSION_SEG_RE = re.compile(
    r'^(?:'
    r'(?:v|ver|rev|rel|r|p)?[0-9]+(?:\.[0-9]+)+(?:[a-z0-9_.-]*)?'
    r'|(?:v|ver|rev|rel)[_-]?[0-9]+[a-z0-9_.-]*'
    r'|r[0-9]+p[0-9]+[a-z0-9_.-]*'
    r'|(?:19|20)[0-9]{6}(?:[_-][a-z0-9_.-]+)?'
    r'|(?:19|20)[0-9]{2}[_-](?:0[1-9]|1[0-2])[_-](?:0[1-9]|[12][0-9]|3[01])(?:[_-][a-z0-9_.-]+)?'
    r')$',
    re.IGNORECASE,
)

# Metal-stack / BEOL directory segment (e.g. `12m`, `15m_1x1xa1ya2y2r`, `m10`, `beol_12m`)
# Must NEVER be stripped as a generic wrapper or silently collapsed across distinct stacks.
_METAL_STACK_SEG_RE = re.compile(
    r'^(?:[0-9]{1,2}m(?:_[a-z0-9]+)*|m[0-9]{1,2}(?:_m[0-9]{1,2})?|beol(?:_[a-z0-9]+)*)$',
    re.IGNORECASE,
)

_TIMING_MODEL_QUALIFIERS = frozenset({'ccs', 'nldm', 'ecsm', 'lvf'})
_PG_QUALIFIERS = frozenset({'pg', 'npg', 'non_pg', 'power_ground'})
_LEF_SYNTAX_VER_RE = re.compile(r'^[0-9]+\.[0-9]+$')

# Packaging / wrapper directory depth limit for Phase-3 automatic outer wrapper peeling.
_DEFAULT_MAX_PEEL_DEPTH = 6


def is_technical_entry(view: str, rel_path: str) -> bool:
    """Return True if `(view, rel_path)` represents a technical EDA file (even if legacy L1 archived `.oas` as OTHER)."""
    if str(view or '').upper() not in _NON_TECH_VIEWS:
        return True
    name = str(rel_path or '').lower()
    if name.endswith('.gz'):
        name = name[:-3]
    dot = name.rfind('.')
    if dot == -1:
        return False
    return name[dot:] in _TECH_FILE_EXTS


def matches_exclude_patterns(
    rel_path: str,
    canonical_path: str | None = None,
    patterns: list[str] | tuple[str, ...] | None = None,
) -> bool:
    """Match declarative L2 exclusion glob patterns against rel_path, canonical_path, and basename."""
    if not patterns:
        return False
    cands = [str(rel_path or '').replace('\\', '/').lstrip('/')]
    if canonical_path:
        cp = str(canonical_path).replace('\\', '/').lstrip('/')
        if cp and cp not in cands:
            cands.append(cp)
    for raw_pat in patterns:
        pat = str(raw_pat or '').strip().replace('\\', '/')
        if not pat:
            continue
        pat_variants = [pat]
        if pat.startswith('**/'):
            pat_variants.append(pat[3:])
        if pat.endswith('/**'):
            pat_variants.append(pat[:-3] + '/*')
        for cand in cands:
            bn = PurePosixPath(cand).name
            for pv in pat_variants:
                if fnmatch.fnmatch(cand, pv) or ('/' not in pv and fnmatch.fnmatch(bn, pv)):
                    return True
                if pv.endswith('/**'):
                    prefix = pv[:-3].rstrip('/')
                    if cand == prefix or cand.startswith(prefix + '/'):
                        return True
    return False


def extract_formal_scope_manifest(
    formal_doc: dict | None,
    deliveries: dict[str, dict],
    *,
    policy: dict | None = None,
    allowed_versions: set[str] | None = None,
    is_allowed=None,
) -> dict[str, Any] | None:
    """Extract logical member scope manifest (exact / canonical / basename) from a Formal NL snapshot.

    Extracts ONLY logical member identities (Axis A: Scope Selection), completely decoupled from Formal's
    possibly stale delivery versions (Axis B: Version Currency).
    """
    if not isinstance(formal_doc, dict) or not isinstance(formal_doc.get('views'), dict):
        return None
    exact: set[tuple[str, str]] = set()
    canonical: set[tuple[str, str]] = set()
    by_basename: dict[tuple[str, str], list[str]] = defaultdict(list)
    ref_versions: set[str] = set()
    id_cache: dict[str, dict[str, Any]] = {}

    for view, versions in formal_doc['views'].items():
        if not isinstance(versions, dict):
            continue
        v_str = str(view)
        for ver, links in versions.items():
            if allowed_versions is not None and ver not in allowed_versions:
                continue
            delivery = deliveries.get(ver)
            if not delivery:
                continue
            d_root = Path(delivery['root'])
            allowed_in_view = set((delivery.get('views') or {}).get(v_str, []))
            for link in (links or ()):
                raw_target = link.get('raw_path', link.get('resolved')) if isinstance(link, dict) else None
                if not raw_target:
                    continue
                resolved = Path(raw_target)
                if not d_root.is_absolute() or not resolved.is_absolute() or not resolved.is_relative_to(d_root):
                    continue
                rel = resolved.relative_to(d_root).as_posix()
                if rel not in allowed_in_view:
                    continue
                if is_allowed is not None and not is_allowed(ver, v_str, rel):
                    continue
                if ver not in id_cache:
                    id_cache[ver] = analyze_delivery_identities(delivery.get('views') or {}, policy=policy)
                canon = id_cache[ver]['by_rel'].get((v_str, rel), rel)
                exact.add((v_str, rel))
                canonical.add((v_str, canon))
                ref_versions.add(str(ver))
                bn = Path(rel).name.casefold()
                if bn and rel not in by_basename[(v_str, bn)]:
                    by_basename[(v_str, bn)].append(rel)

    if not exact:
        return None
    # Also compute logical keys ALREADY present in Formal's reference deliveries that Formal did NOT select
    # (e.g. `top.lef` and 1,600 aux files) so future deliveries (1.06a) never flood previously-rejected files back in!
    rejected_exact: set[tuple[str, str]] = set()
    rejected_canonical: set[tuple[str, str]] = set()
    for ver in ref_versions:
        delivery = deliveries.get(ver)
        if not delivery:
            continue
        if ver not in id_cache:
            id_cache[ver] = analyze_delivery_identities(delivery.get('views') or {}, policy=policy)
        d_id = id_cache[ver]
        for v_str, paths in (delivery.get('views') or {}).items():
            for rel in (paths or ()):
                if is_allowed is not None and not is_allowed(ver, v_str, rel):
                    continue
                canon = d_id['by_rel'].get((v_str, rel), rel)
                if (v_str, rel) not in exact and (v_str, canon) not in canonical:
                    rejected_exact.add((v_str, rel))
                    rejected_canonical.add((v_str, canon))
    return {
        'exact': exact,
        'canonical': canonical,
        'by_basename': dict(by_basename),
        'reference_versions': ref_versions,
        'rejected_exact': rejected_exact,
        'rejected_canonical': rejected_canonical,
        'member_count': len(exact),
    }


def matches_scope_manifest(
    view: str,
    rel_path: str,
    canonical_path: str | None,
    manifest: dict[str, Any] | None,
) -> bool:
    """Check whether `(view, rel_path)` belongs to a Formal logical scope manifest (exact -> canonical -> guarded basename)."""
    if not manifest:
        return False
    v_str = str(view)
    if (v_str, rel_path) in manifest['exact']:
        return True
    canon = canonical_path if canonical_path is not None else rel_path
    if (v_str, canon) in manifest['canonical']:
        return True
    if is_technical_entry(v_str, rel_path):
        bn = Path(rel_path).name.casefold()
        refs = manifest['by_basename'].get((v_str, bn)) or ()
        if len(refs) == 1 and can_basename_relocate(refs[0], rel_path):
            return True
    return False


_DOC_BASENAME_PREFIXES = ('readme', 'release_note', 'releasenote', 'changelog', 'errata')


def _is_doc_or_readme_entry(view: str, rel_path: str) -> bool:
    if str(view or '').upper() in ('DOC', 'DOCS', 'README'):
        return True
    bn = Path(str(rel_path or '')).name.lower()
    return any(bn.startswith(pfx) for pfx in _DOC_BASENAME_PREFIXES)


def is_in_effective_scope(
    view: str,
    rel_path: str,
    *,
    canonical_path: str | None = None,
    scope: str = 'auto',
    exclude_patterns: list[str] | tuple[str, ...] | None = None,
    formal_manifest: dict[str, Any] | None = None,
    for_evolution_new: bool = False,
) -> bool:
    """Orthogonal Axis-A admission predicate for L2 Effective members (init + Pass-4 new files).

    - `all_files`: admit everything except `exclude_patterns`.
    - `technical_only`: admit ONLY `is_technical_entry` (drops both DOC and non-tech OTHER).
    - `formal_manifest`: strictly admit ONLY Formal logical manifest members.
    - `auto`:
        - With `formal_manifest`: init admits ONLY Formal manifest members; on future evolution (`for_evolution_new=True`),
          permanently rejects all `formal_manifest['rejected_*']` files (e.g. `top.lef` & 1,600 aux files on 1.06a)
          and non-technical OTHER junk, while allowing genuinely brand-new technical files (e.g. new Macro / new Corner).
        - Without `formal_manifest`: admits technical files + DOC/README (keeping README/release notes working while blocking
          non-technical OTHER scripts/logs/configs).
    """
    if matches_exclude_patterns(rel_path, canonical_path, exclude_patterns):
        return False
    canon = canonical_path if canonical_path is not None else rel_path
    mode = str(scope or 'auto').strip().lower()
    if mode == 'all_files':
        return True
    if mode == 'technical_only':
        return is_technical_entry(view, rel_path)
    if mode == 'formal_manifest':
        if formal_manifest:
            return matches_scope_manifest(view, rel_path, canonical_path, formal_manifest)
        return is_technical_entry(view, rel_path)
    # mode == 'auto'
    if formal_manifest:
        if not for_evolution_new:
            return matches_scope_manifest(view, rel_path, canonical_path, formal_manifest)
        if matches_scope_manifest(view, rel_path, canonical_path, formal_manifest):
            return True
        if (str(view), rel_path) in formal_manifest.get('rejected_exact', ()) or (str(view), canon) in formal_manifest.get('rejected_canonical', ()):
            return False
        # Admit genuinely brand-new technical files and DOC/README (never rejected at Formal reference versions); block OTHER junk
        return is_technical_entry(view, rel_path) or _is_doc_or_readme_entry(view, rel_path)
    # Without Formal NL: keep technical files + DOC/README, drop non-technical OTHER junk
    return is_technical_entry(view, rel_path) or _is_doc_or_readme_entry(view, rel_path)


def identity_semantics_spec() -> dict[str, Any]:
    """Deterministic structured spec of path-identity semantics (stable against comments/formatting refactors)."""
    return {
        'logic_version': IDENTITY_LOGIC_VERSION,
        'default_max_peel_depth': _DEFAULT_MAX_PEEL_DEPTH,
        'tech_anchors': sorted(_TECH_ANCHORS),
        'vendor_wrappers': sorted(_VENDOR_WRAPPERS),
        'view_anchor_dirs': sorted(_VIEW_ANCHOR_DIRS),
        'non_tech_views': sorted(_NON_TECH_VIEWS),
        'non_tech_sibling_dirs': sorted(_NON_TECH_SIBLING_DIRS),
        'tech_file_exts': sorted(_TECH_FILE_EXTS),
        'timing_model_qualifiers': sorted(_TIMING_MODEL_QUALIFIERS),
        'pg_qualifiers': sorted(_PG_QUALIFIERS),
        'version_seg_re': _VERSION_SEG_RE.pattern,
        'metal_stack_seg_re': _METAL_STACK_SEG_RE.pattern,
        'lef_syntax_ver_re': _LEF_SYNTAX_VER_RE.pattern,
    }


def identity_semantics_sha256() -> str:
    """SHA-256 digest of the canonical path-identity semantics specification (L3 FileIndex invalidation key)."""
    payload = json.dumps(identity_semantics_spec(), sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def is_version_or_latest_segment(seg: str) -> bool:
    """Return True if a directory segment represents a release version or `Latest` symlink copy."""
    s = str(seg or '').strip()
    if not s:
        return False
    if s.casefold() == 'latest':
        return True
    return bool(_VERSION_SEG_RE.fullmatch(s))


def extract_variant_qualifiers(rel_path: str) -> dict[str, set[str]]:
    """Extract technical variant qualifiers from directory segments (excluding basename).

    Used by Tier-3 unique basename relocation fallback to prevent collapsing genuinely distinct
    technical variants (e.g. `12m/` vs `15m/`, `ccs/` vs `nldm/`, `lef/5.7/` vs `lef/5.8/`,
    or `synopsys/` vs `cadence/` tool-view folders). Flat root paths return empty sets and are
    compatible with any single nested target.
    """
    parts = [p for p in str(rel_path or '').replace('\\', '/').split('/') if p]
    dirs = parts[:-1]  # filename itself is identical in basename matching
    metal_stacks: set[str] = set()
    timing_models: set[str] = set()
    pg_modes: set[str] = set()
    lef_vers: set[str] = set()
    tool_vendors: set[str] = set()

    for idx, seg in enumerate(dirs):
        low = seg.casefold()
        if _METAL_STACK_SEG_RE.fullmatch(low):
            metal_stacks.add(low)
        if low in _TIMING_MODEL_QUALIFIERS:
            timing_models.add(low)
        if low in _PG_QUALIFIERS:
            pg_modes.add(low)
        if low == 'lef' and idx + 1 < len(dirs) and _LEF_SYNTAX_VER_RE.fullmatch(dirs[idx + 1]):
            lef_vers.add(dirs[idx + 1])
        # Only treat vendor dir as tool-view qualifier when it sits right above the file or a tech anchor
        if low in _VENDOR_WRAPPERS:
            if idx == len(dirs) - 1 or dirs[idx + 1].casefold() in _TECH_ANCHORS:
                tool_vendors.add(low)

    out: dict[str, set[str]] = {}
    if metal_stacks:
        out['metal_stack'] = metal_stacks
    if timing_models:
        out['timing_model'] = timing_models
    if pg_modes:
        out['pg_mode'] = pg_modes
    if lef_vers:
        out['lef_ver'] = lef_vers
    if tool_vendors:
        out['tool_vendor'] = tool_vendors
    return out


def can_basename_relocate(old_path: str, new_path: str) -> bool:
    """Return True if two paths sharing `(view, basename)` have no conflicting technical directory qualifiers."""
    q_old = extract_variant_qualifiers(old_path)
    q_new = extract_variant_qualifiers(new_path)
    for key in q_old.keys() & q_new.keys():
        if q_old[key] != q_new[key]:
            return False
    return True


def normalize_path_policy(raw_policy: dict | None) -> dict:
    """Normalize optional `path_normalization` configuration into canonical shape."""
    cfg = raw_policy if isinstance(raw_policy, dict) else {}
    enabled = bool(cfg.get('enabled', True))
    strip_prefixes: list[str] = []
    for item in cfg.get('strip_prefixes') or ():
        s = str(item or '').strip().replace('\\', '/').strip('/')
        if s and s not in strip_prefixes:
            strip_prefixes.append(s)
    strip_patterns: list[str] = []
    for item in cfg.get('strip_patterns') or ():
        s = str(item or '').strip()
        if s and s not in strip_patterns:
            try:
                re.compile(s)
                strip_patterns.append(s)
            except re.error:
                continue
    return {
        'enabled': enabled,
        'strip_prefixes': strip_prefixes,
        'strip_patterns': strip_patterns,
    }


def _strip_single_prefix(rel_path: str, prefix: str) -> str:
    pfx = prefix.strip('/') + '/'
    if rel_path.startswith(pfx) and len(rel_path) > len(pfx):
        return rel_path[len(pfx):]
    return rel_path


def _has_collision(pairs: list[tuple[str, str]]) -> bool:
    return len(set(pairs)) != len(pairs)


def _strip_inner_version_segments(rel_path: str) -> str:
    """Strip inner `VER` / `Latest` directory segments strictly BEFORE the first view anchor directory.

    Examples:
    - `ckrpt1_ew/1.01a_ew_pre3/timing/a.lib` -> `ckrpt1_ew/timing/a.lib`
    - `ckrpt1_ew/Latest/timing/a.lib` -> `ckrpt1_ew/timing/a.lib`
    - `cm/lef/5.8/a.lef` -> `cm/lef/5.8/a.lef` (5.8 is AFTER anchor `lef`, preserved!)
    """
    parts = rel_path.split('/')
    if len(parts) < 3:
        return rel_path
    anchor_idx = None
    for idx in range(len(parts) - 1):
        if parts[idx].casefold() in _VIEW_ANCHOR_DIRS:
            anchor_idx = idx
            break
    if anchor_idx is None or anchor_idx == 0:
        return rel_path
    kept_prefix = [seg for seg in parts[:anchor_idx] if not is_version_or_latest_segment(seg)]
    if len(kept_prefix) == anchor_idx:
        return rel_path
    return '/'.join(kept_prefix + parts[anchor_idx:])


def analyze_delivery_identities(
    delivery_views: dict[str, list[str]] | None,
    *,
    policy: dict | None = None,
) -> dict[str, Any]:
    """Derive collision-safe `(view, canonical_path)` logical keys for one delivery (pure string, 0 I/O).

    Rules:
    1. Apply explicit `strip_prefixes` / `strip_patterns` if configured, guarded against intra-delivery collisions.
    2. Phase 3 (Outer Wrapper Peeling): peel up to `_DEFAULT_MAX_PEEL_DEPTH` delivery-wide common leading
       wrapper/version directory segments (not in `_TECH_ANCHORS` and not metal-stack directories), stopping
       immediately after peeling a version/`Latest` segment when the next segment is a sub-block directory
       (preserving `cm/`, `pma/`, `ckrpt1_ew/`). Vendor names in `_VENDOR_WRAPPERS` (e.g. `synopsys`, `akrostar`)
       are peeled ONLY when acting as a sole outer packaging wrapper (depth >= 3 and sole immediate child is a
       non-tech package/version directory — never `synopsys/foo.db` or `synopsys/timing/...`).
    3. Phase 4 (Inner Version / Latest Stripping): for technical EDA views, strip intermediate `VER` / `Latest`
       segments strictly BEFORE the first view-anchor directory (`timing`, `lef`, `netlist`, ...), guarded by an
       intra-delivery collision check so `1.01a_ew_pre3/ckrpt1_ew/1.01a_ew_pre3/timing/...` and
       `Latest/ckrpt1_ew/Latest/timing/...` both converge to `ckrpt1_ew/timing/...`.
    4. Never strip segments that distinguish coexisting sibling subdirectories within the same delivery.
    """
    pol = normalize_path_policy(policy)
    entries: list[tuple[str, str]] = []
    for view, paths in sorted((delivery_views or {}).items()):
        for rel in sorted(paths or ()):
            entries.append((str(view), str(rel)))

    if not entries:
        return {
            'detected_strip_prefix': '',
            'by_rel': {},
            'by_logical': {},
            'collisions': {},
        }

    cur_map: dict[tuple[str, str], str] = {pair: pair[1] for pair in entries}
    peeled_parts: list[str] = []

    if pol['enabled']:
        # Phase 1: explicit configured strip_prefixes (longest first, collision-guarded)
        for pfx in sorted(pol['strip_prefixes'], key=len, reverse=True):
            cand = {pair: _strip_single_prefix(cur_p, pfx) for pair, cur_p in cur_map.items()}
            if cand != cur_map and not _has_collision([(v, cp) for (v, _), cp in cand.items()]):
                cur_map = cand
                peeled_parts.append(pfx)

        # Phase 2: explicit configured strip_patterns on leading segment (collision-guarded)
        compiled_pats = [re.compile(p) for p in pol['strip_patterns']]
        if compiled_pats:
            for _ in range(_DEFAULT_MAX_PEEL_DEPTH):
                changed = False
                cand: dict[tuple[str, str], str] = {}
                matched_segs: set[str] = set()
                for (v, rel), cur_p in cur_map.items():
                    if '/' in cur_p:
                        seg0, rest = cur_p.split('/', 1)
                        if rest and seg0.casefold() not in _TECH_ANCHORS and any(rx.search(seg0) for rx in compiled_pats):
                            cand[(v, rel)] = rest
                            matched_segs.add(seg0)
                            changed = True
                            continue
                    cand[(v, rel)] = cur_p
                if not changed:
                    break
                if _has_collision([(v, cp) for (v, _), cp in cand.items()]):
                    break
                cur_map = cand
                if len(matched_segs) == 1:
                    peeled_parts.append(next(iter(matched_segs)))

        # Phase 3: automatic delivery-wide single common wrapper / vendor-wrapper / version root peeling
        peeled_version = False
        for _ in range(_DEFAULT_MAX_PEEL_DEPTH):
            tech_deep = [
                (pair, cur_p)
                for pair, cur_p in cur_map.items()
                if '/' in cur_p and is_technical_entry(pair[0], pair[1])
            ]
            # Fallback to all deep entries if the delivery only has pure DOC/OTHER files
            scoped = tech_deep if tech_deep else [(pair, cur_p) for pair, cur_p in cur_map.items() if '/' in cur_p]
            if not scoped:
                break
            first_segs = {cur_p.split('/', 1)[0] for _, cur_p in scoped}
            if len(first_segs) != 1:
                break
            seg0 = next(iter(first_segs))
            seg0_low = seg0.casefold()
            if seg0_low in _TECH_ANCHORS or _METAL_STACK_SEG_RE.fullmatch(seg0_low):
                break
            seg0_is_ver = is_version_or_latest_segment(seg0)
            if peeled_version and not seg0_is_ver:
                # Preserve sub-block directories (e.g. `cm/`, `pma/`, `ckrpt1_ew/`) immediately after a version wrapper.
                break
            if not seg0_is_ver and any(cur_p.count('/') < 2 for _, cur_p in scoped):
                # Preserve direct non-version leaf directories (e.g. `Hardent/ip.lef`, `pvt/a.lib`) instead of collapsing to flat root.
                break
            if seg0_low in _VENDOR_WRAPPERS:
                # Only peel a vendor directory when it wraps a single non-tech package/version directory (depth >= 3).
                second_segs = {cur_p.split('/', 2)[1] for _, cur_p in scoped}
                if len(second_segs) != 1:
                    break
                sec_low = next(iter(second_segs)).casefold()
                if sec_low in _TECH_ANCHORS or sec_low in _VENDOR_WRAPPERS or _METAL_STACK_SEG_RE.fullmatch(sec_low):
                    break
            # Allow explicit pure non-technical sibling root dirs (e.g. `doc/`, `source_package/`) without
            # vetoing outer wrapper peeling, while still blocking on ANY technical sibling (incl. `.oas` in `OTHER`)
            # or unknown sibling directory.
            other_deep = [
                cur_p for pair, cur_p in cur_map.items()
                if '/' in cur_p and cur_p.split('/', 1)[0] != seg0 and (
                    is_technical_entry(pair[0], pair[1])
                    or cur_p.split('/', 1)[0].casefold() not in _NON_TECH_SIBLING_DIRS
                )
            ]
            if other_deep:
                # Another technical or unknown sibling directory exists at root -> NOT a single common wrapper.
                break

            cand = {}
            for pair, cur_p in cur_map.items():
                if '/' in cur_p and cur_p.split('/', 1)[0] == seg0:
                    cand[pair] = cur_p.split('/', 1)[1]
                else:
                    cand[pair] = cur_p
            if _has_collision([(v, cp) for (v, _), cp in cand.items()]):
                break
            cur_map = cand
            peeled_parts.append(seg0)
            if seg0_is_ver:
                peeled_version = True

        # Phase 4: collision-guarded stripping of inner `VER` / `Latest` segments before view anchor (technical files only)
        cand_inner: dict[tuple[str, str], str] = {}
        for (v, rel), cur_p in cur_map.items():
            if not is_technical_entry(v, rel) or '/' not in cur_p:
                cand_inner[(v, rel)] = cur_p
            else:
                cand_inner[(v, rel)] = _strip_inner_version_segments(cur_p)
        if cand_inner != cur_map and not _has_collision([(v, cp) for (v, _), cp in cand_inner.items()]):
            cur_map = cand_inner

    by_logical: dict[tuple[str, str], list[str]] = defaultdict(list)
    for (v, rel), canon in cur_map.items():
        by_logical[(v, canon)].append(rel)

    collisions = {lk: sorted(rels) for lk, rels in by_logical.items() if len(rels) > 1}
    return {
        'detected_strip_prefix': '/'.join(peeled_parts),
        'by_rel': cur_map,
        'by_logical': {lk: sorted(rels) for lk, rels in by_logical.items()},
        'collisions': collisions,
    }


def format_logical_key(view: str, canonical_path: str) -> str:
    return f'{str(view).upper()}:{canonical_path}'


def plan_delivery_merge(
    members: dict[tuple[str, str], str],
    delivery_views: dict[str, list[str]] | None,
    incoming_version: str,
    *,
    old_id_by_ver: dict[str, dict[str, Any]] | None = None,
    inc_id: dict[str, Any] | None = None,
    policy: dict | None = None,
    is_allowed=None,
    allow_new=None,
    can_replace=None,
    include_new: bool = True,
    ignored: set[tuple[str, str]] | None = None,
    skip_ignored_all: bool = False,
) -> tuple[list[dict[str, str]], list[dict[str, str]], list[dict[str, str]], int, int]:
    """Plan deterministic 3-tier member merge ops (`set`, `remove`, `relocations`) for one incoming delivery.

    Matching tiers (strict precedence):
    - Tier 1: Exact `(view, rel_path)` match.
    - Tier 2: Collision-free `(view, canonical_path)` logical-key relocation replacement.
    - Tier 3: Protected 1-to-1 same-`(view, basename)` fallback (EDA views only, strict 1-to-1 uniqueness in BOTH
      existing members and incoming delivery, plus `can_basename_relocate` variant-qualifier compatibility guard).
      Handles flat root-level drops and directory reorganizations without ever collapsing multi-copy or
      cross-metal-stack / cross-timing-model variants.
    """
    pol = normalize_path_policy(policy)
    ign = ignored or set()
    allow_fn = is_allowed if is_allowed is not None else (lambda _v, _p: True)
    replace_fn = can_replace if can_replace is not None else (lambda _ov: True)
    views_map = delivery_views or {}

    ops_set: list[dict[str, str]] = []
    ops_remove: list[dict[str, str]] = []
    ops_relocs: list[dict[str, str]] = []
    updated_count = 0
    added_count = 0
    matched_old: set[tuple[str, str]] = set()
    matched_new: set[tuple[str, str]] = set()

    # Pre-filter incoming paths once for deterministic ordering
    allowed_incoming: list[tuple[str, str]] = []
    incoming_by_view: dict[str, set[str]] = {}
    for view, paths in sorted(views_map.items()):
        v_str = str(view)
        for rel in sorted(paths or ()):
            p_str = str(rel)
            if not allow_fn(v_str, p_str):
                continue
            if skip_ignored_all and (v_str, p_str) in ign:
                continue
            allowed_incoming.append((v_str, p_str))
            incoming_by_view.setdefault(v_str, set()).add(p_str)

    # Pass 1 (Tier 1): exact `(view, path)` matches
    for (view, path), old_ver in sorted(members.items()):
        if path in incoming_by_view.get(view, ()):
            matched_old.add((view, path))
            matched_new.add((view, path))
            if replace_fn(old_ver):
                ops_set.append({'view': view, 'version': incoming_version, 'path': path})
                updated_count += 1

    # Pass 2 (Tier 2): collision-free logical-key relocation replacement
    if pol['enabled'] and old_id_by_ver is not None and inc_id is not None:
        old_by_lkey: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for (v, p), ov in sorted(members.items()):
            canon = (old_id_by_ver.get(ov) or {}).get('by_rel', {}).get((v, p), p)
            old_by_lkey.setdefault((v, canon), []).append((p, ov))

        for view, new_path in allowed_incoming:
            if (view, new_path) in matched_new:
                continue
            canon = inc_id['by_rel'].get((view, new_path), new_path)
            lkey = (view, canon)
            if lkey in inc_id['collisions']:
                continue
            if len(inc_id['by_logical'].get(lkey, [])) != 1:
                continue
            old_cands = [
                (op, ov) for op, ov in old_by_lkey.get(lkey, [])
                if (view, op) not in matched_old
            ]
            if len(old_cands) != 1:
                continue
            old_path, old_ver = old_cands[0]
            if old_path != new_path and replace_fn(old_ver):
                ops_set.append({'view': view, 'version': incoming_version, 'path': new_path})
                ops_remove.append({'view': view, 'path': old_path})
                ops_relocs.append({
                    'view': view,
                    'logical_key': format_logical_key(view, canon),
                    'from_version': old_ver,
                    'from_path': old_path,
                    'to_version': incoming_version,
                    'to_path': new_path,
                })
                matched_old.add((view, old_path))
                matched_new.add((view, new_path))
                updated_count += 1

    # Pass 3 (Tier 3): protected 1-to-1 same-(view, basename) fallback scoped strictly to allowed_incoming
    if pol['enabled']:
        inc_by_bn: dict[tuple[str, str], list[str]] = defaultdict(list)
        for v_str, p_str in allowed_incoming:
            if not is_technical_entry(v_str, p_str):
                continue
            bn = Path(p_str).name.casefold()
            if bn:
                inc_by_bn[(v_str, bn)].append(p_str)

        old_by_bn: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
        for (v, p), ov in sorted(members.items()):
            if not is_technical_entry(v, p):
                continue
            bn = Path(p).name.casefold()
            if bn:
                old_by_bn[(v, bn)].append((p, ov))

        for view, new_path in allowed_incoming:
            if (view, new_path) in matched_new or not is_technical_entry(view, new_path):
                continue
            bn = Path(new_path).name.casefold()
            if not bn:
                continue
            # Strict 1-to-1 uniqueness across BOTH full incoming delivery and full existing effective set
            if len(inc_by_bn.get((view, bn), ())) != 1:
                continue
            old_all = old_by_bn.get((view, bn), ())
            if len(old_all) != 1:
                continue
            old_path, old_ver = old_all[0]
            if (view, old_path) in matched_old or old_path == new_path:
                continue
            if not can_basename_relocate(old_path, new_path):
                continue
            if replace_fn(old_ver):
                ops_set.append({'view': view, 'version': incoming_version, 'path': new_path})
                ops_remove.append({'view': view, 'path': old_path})
                ops_relocs.append({
                    'view': view,
                    'logical_key': format_logical_key(view, f'@basename/{Path(new_path).name}'),
                    'from_version': old_ver,
                    'from_path': old_path,
                    'to_version': incoming_version,
                    'to_path': new_path,
                })
                matched_old.add((view, old_path))
                matched_new.add((view, new_path))
                updated_count += 1

    # Pass 4: truly new paths (respecting optional Axis-A scope admission filter `allow_new`)
    if include_new:
        new_fn = allow_new if allow_new is not None else (lambda _v, _p: True)
        for view, path in allowed_incoming:
            if (
                (view, path) not in matched_new
                and (view, path) not in members
                and (view, path) not in ign
                and new_fn(view, path)
            ):
                ops_set.append({'view': view, 'version': incoming_version, 'path': path})
                added_count += 1

    return ops_set, ops_remove, ops_relocs, updated_count, added_count


def _is_l1_only_file(view: str, file_path: Path, size: int) -> bool:
    v_up = str(view or '').upper()
    if v_up in BINARY_L1_ONLY_VIEWS:
        return True
    suffix = file_path.suffix.lower()
    if suffix in BINARY_L1_ONLY_EXTS:
        return True
    if size > LARGE_FILE_L1_ONLY_BYTES:
        return True
    return False


class FingerprintCache:
    """Thread-safe rebuildable L3 content fingerprint cache persisted under `<lib>/log/.fingerprint_cache.json`."""

    def __init__(self, cache_path: Path | str | None = None):
        self.path = Path(cache_path) if cache_path is not None else None
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any]] = {}
        self._dirty = False
        self.hits = 0
        self.misses = 0
        self._load()

    def _load(self) -> None:
        if self.path is None or self.path.is_symlink() or not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding='utf-8'))
            if isinstance(raw, dict) and raw.get('schema_version') == _FINGERPRINT_CACHE_SCHEMA:
                entries = raw.get('entries')
                if isinstance(entries, dict):
                    self._entries = entries
        except (OSError, ValueError, TypeError):
            self._entries = {}

    @staticmethod
    def make_key(realpath: str, st: os.stat_result, mode: str) -> str:
        return f'{mode}|{realpath}|{st.st_size}|{st.st_mtime_ns}|{st.st_ctime_ns}|{st.st_ino}'

    def get(self, realpath: str, st: os.stat_result, mode: str) -> dict[str, Any] | None:
        now_ns = time.time_ns()
        if abs(now_ns - st.st_mtime_ns) < _RACY_WINDOW_NS:
            return None
        key = self.make_key(realpath, st, mode)
        with self._lock:
            hit = self._entries.get(key)
            if hit is not None:
                self.hits += 1
                return dict(hit)
            # A cached FULL_BLAKE2B does NOT equal L1_SAMPLE digest, so keep modes strictly separated.
            self.misses += 1
            return None

    def put(self, realpath: str, st: os.stat_result, mode: str, digest: str, bytes_read: int) -> None:
        now_ns = time.time_ns()
        if abs(now_ns - st.st_mtime_ns) < _RACY_WINDOW_NS:
            return
        key = self.make_key(realpath, st, mode)
        with self._lock:
            self._entries[key] = {
                'mode': mode,
                'digest': digest,
                'bytes_read': int(bytes_read),
            }
            self._dirty = True

    def save(self) -> None:
        if self.path is None or not self._dirty:
            return
        if self.path.is_symlink():
            return
        from ai_lib_qor.versions.store import locked
        lock_dir = self.path.parent.parent if self.path.parent.name == 'log' else self.path.parent
        lock_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            with locked(lock_dir):
                merged = {}
                if self.path.is_file() and not self.path.is_symlink():
                    try:
                        disk_doc = json.loads(self.path.read_text(encoding='utf-8'))
                        if isinstance(disk_doc, dict) and isinstance(disk_doc.get('entries'), dict):
                            merged.update(disk_doc['entries'])
                    except (OSError, ValueError, TypeError):
                        pass
                merged.update(self._entries)
                self._entries = merged
                payload = {
                    'schema_version': _FINGERPRINT_CACHE_SCHEMA,
                    'updated_at_ns': time.time_ns(),
                    'entries': self._entries,
                }
                self.path.parent.mkdir(parents=True, exist_ok=True)
                write_atomic(self.path, payload)
                self._dirty = False


def compute_lazy_fingerprint(
    file_path: Path | str,
    *,
    cache: FingerprintCache | None = None,
    full: bool = False,
    precomputed_sha256: str | None = None,
) -> tuple[str, str, int, bool]:
    """Compute bounded lazy fingerprint for a single file.

    Returns `(mode, digest, bytes_read, cache_hit)` where `mode` is one of:
    - `'L2_SHA256'` (reused from parser, 0 extra bytes read)
    - `'FULL_BLAKE2B'` (file <= 192KB or `full=True`, mathematically full file hash)
    - `'L1_SAMPLE'` (size + head/mid/tail 64KB `blake2b`, strictly <= 192KB read)
    """
    if precomputed_sha256:
        return 'L2_SHA256', str(precomputed_sha256), 0, True

    p = Path(file_path)
    real = os.path.realpath(str(p))
    st = os.stat(real)
    size = st.st_size
    want_full = bool(full or size <= SAMPLE_TOTAL_THRESHOLD)
    mode = 'FULL_BLAKE2B' if want_full else 'L1_SAMPLE'

    if cache is not None:
        cached = cache.get(real, st, mode)
        if cached is not None and cached.get('digest'):
            return mode, str(cached['digest']), 0, True

    h = hashlib.blake2b(digest_size=32)
    bytes_read = 0
    if want_full:
        h.update(f'FULL:{size}:'.encode('ascii'))
        with open(real, 'rb') as fh:
            while True:
                chunk = fh.read(SAMPLE_CHUNK_BYTES)
                if not chunk:
                    break
                h.update(chunk)
                bytes_read += len(chunk)
    else:
        # Strictly bounded 192 KiB read: head 64KB + mid 64KB + tail 64KB
        h.update(f'L1:{size}:'.encode('ascii'))
        mid_off = max(0, (size - SAMPLE_CHUNK_BYTES) // 2)
        tail_off = max(0, size - SAMPLE_CHUNK_BYTES)
        with open(real, 'rb') as fh:
            head = fh.read(SAMPLE_CHUNK_BYTES)
            bytes_read += len(head)
            fh.seek(mid_off)
            mid = fh.read(SAMPLE_CHUNK_BYTES)
            bytes_read += len(mid)
            fh.seek(tail_off)
            tail = fh.read(SAMPLE_CHUNK_BYTES)
            bytes_read += len(tail)
        h.update(head)
        h.update(mid)
        h.update(tail)

    digest = h.hexdigest()
    if cache is not None:
        cache.put(real, st, mode, digest, bytes_read)
    return mode, digest, bytes_read, False


def compare_file_pair_lazy(
    old_abs: Path | str,
    new_abs: Path | str,
    *,
    view: str,
    relocated: bool,
    cache: FingerprintCache | None = None,
    old_sha256: str | None = None,
    new_sha256: str | None = None,
    verify_full_hash: bool = False,
) -> dict[str, Any]:
    """Run L0 -> L2 -> L1/Full lazy comparison between baseline and target physical files.

    Returns dict with:
    - `identity_state`: `'UNCHANGED'` | `'QUICK_MATCH'` | `'RELOCATED_UNCHANGED'` | `'RELOCATED_QUICK_MATCH'` | `'MODIFIED'`
    - `fingerprint_level`: `'L0_INODE'` | `'L0_SIZE'` | `'L0_MISSING'` | `'L2_SHA256'` | `'L1_SAMPLE'` | `'FULL_BLAKE2B'`
    - `bytes_read`: exact bytes read from disk during this call (0 on L0/L2/L3 cache hit)
    - `cache_hits`: number of L3 cache hits
    """
    try:
        old_real = os.path.realpath(str(old_abs))
        new_real = os.path.realpath(str(new_abs))
        old_st = os.stat(old_real)
        new_st = os.stat(new_real)
    except OSError:
        return {
            'identity_state': 'MODIFIED',
            'fingerprint_level': 'L0_MISSING',
            'bytes_read': 0,
            'cache_hits': 0,
        }

    # L0a: same realpath or same filesystem inode -> mathematically identical, 0 content I/O
    if old_real == new_real or (old_st.st_dev == new_st.st_dev and old_st.st_ino == new_st.st_ino):
        return {
            'identity_state': 'RELOCATED_UNCHANGED' if relocated else 'UNCHANGED',
            'fingerprint_level': 'L0_INODE',
            'bytes_read': 0,
            'cache_hits': 0,
        }

    # L0b: different byte size -> definitely modified, 0 content I/O
    if old_st.st_size != new_st.st_size:
        return {
            'identity_state': 'MODIFIED',
            'fingerprint_level': 'L0_SIZE',
            'bytes_read': 0,
            'cache_hits': 0,
        }

    # L2: reuse parser-computed full SHA-256 when both sides already parsed (0 extra I/O)
    if old_sha256 and new_sha256:
        if old_sha256 == new_sha256:
            return {
                'identity_state': 'RELOCATED_UNCHANGED' if relocated else 'UNCHANGED',
                'fingerprint_level': 'L2_SHA256',
                'bytes_read': 0,
                'cache_hits': 2,
            }
        return {
            'identity_state': 'MODIFIED',
            'fingerprint_level': 'L2_SHA256',
            'bytes_read': 0,
            'cache_hits': 2,
        }

    # L1 / Full: large binaries & >20MB files stop at L1 192KB sampling unless verify_full_hash=True
    l1_only = (not verify_full_hash) and _is_l1_only_file(view, Path(new_real), new_st.st_size)
    want_full = bool(verify_full_hash or (not l1_only and new_st.st_size <= SAMPLE_TOTAL_THRESHOLD))
    # Even for medium non-parsed text files (192KB..20MB), L1 sampling runs first; if L1 differs -> fast MODIFIED!
    # If L1 matches and file is NOT l1_only and verify_full_hash is True -> escalate to FULL_BLAKE2B.
    m_old, d_old, b_old, h_old = compute_lazy_fingerprint(old_real, cache=cache, full=want_full)
    m_new, d_new, b_new, h_new = compute_lazy_fingerprint(new_real, cache=cache, full=want_full)
    total_bytes = b_old + b_new
    total_hits = int(h_old) + int(h_new)

    if d_old != d_new:
        return {
            'identity_state': 'MODIFIED',
            'fingerprint_level': m_new,
            'bytes_read': total_bytes,
            'cache_hits': total_hits,
        }

    if m_old == 'FULL_BLAKE2B' and m_new == 'FULL_BLAKE2B':
        return {
            'identity_state': 'RELOCATED_UNCHANGED' if relocated else 'UNCHANGED',
            'fingerprint_level': 'FULL_BLAKE2B',
            'bytes_read': total_bytes,
            'cache_hits': total_hits,
        }

    return {
        'identity_state': 'RELOCATED_QUICK_MATCH' if relocated else 'QUICK_MATCH',
        'fingerprint_level': 'L1_SAMPLE',
        'bytes_read': total_bytes,
        'cache_hits': total_hits,
    }


def verify_pairs_batch(
    items: list[dict[str, Any]],
    *,
    cache: FingerprintCache | None = None,
    max_workers: int = 8,
    verify_full_hash: bool = False,
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, int]]:
    """Verify a batch of matched `(baseline, target)` pairs concurrently with bounded I/O threads."""
    t0 = time.perf_counter()
    results: dict[tuple[str, str], dict[str, Any]] = {}
    if not items:
        return results, {'bytes_read': 0, 'cache_hits': 0, 'elapsed_ms': 0}

    def _one(it: dict[str, Any]) -> tuple[tuple[str, str], dict[str, Any]]:
        key = (it['view'], it['path'])
        res = compare_file_pair_lazy(
            it['old_abs'],
            it['new_abs'],
            view=it['view'],
            relocated=bool(it.get('relocated')),
            cache=cache,
            old_sha256=it.get('old_sha256'),
            new_sha256=it.get('new_sha256'),
            verify_full_hash=verify_full_hash,
        )
        return key, res

    workers = max(1, min(int(max_workers or 8), 16, len(items)))
    if workers > 1 and len(items) >= 4:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for key, res in pool.map(_one, items):
                results[key] = res
    else:
        for it in items:
            key, res = _one(it)
            results[key] = res

    if cache is not None:
        cache.save()

    total_bytes = sum(int(r.get('bytes_read') or 0) for r in results.values())
    total_hits = sum(int(r.get('cache_hits') or 0) for r in results.values())
    elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
    return results, {'bytes_read': total_bytes, 'cache_hits': total_hits, 'elapsed_ms': elapsed_ms}
