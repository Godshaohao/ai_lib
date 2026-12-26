"""Shared pure path-context & pattern matching helpers for Layer-3 check plugins.

Used by LEF_LIBERTY_PIN_MATCH and LIB_DB_PAIRING so multi-BEOL / multi-metal-stack deliveries
(e.g. `1.00a_pre3/cm/lef/16M_3Mx_.../top.lef` <-> `1.00a_pre3/cm/timing/16M_3Mx_.../lib_pg/top_ff.lib.gz`)
and Formal NL symlinks disambiguate cleanly without hardcoding vendor folder conventions.
"""
from __future__ import annotations

import fnmatch
from pathlib import Path

_VIEW_DIR_TOKENS = frozenset({
    'lef', 'lefs', 'lef_view', 'lef58', 'lef_58', 'lef57', 'lef_57', '5.8', '5.7', '5.6',
    'abstract', 'physical', 'phy_view',
    'lib', 'libs', 'liberty', 'lib_pg', 'lib_npg', 'lib_ccs', 'lib_nldm', 'lib_ecsm', 'lib_lvf',
    'timing', 'timings', 'timing_lib', 'ccs', 'nldm', 'ecsm', 'lvf', 'ccsn', 'ccsp', 'ocv', 'aocv', 'pocv',
    'nldm_pg', 'nldm_npg', 'ccs_pg', 'ccs_npg', 'ccs_lvf', 'ecsm_pg', 'synopsys',
    'db', 'dbs', 'db_pg', 'db_npg', 'db_ccs', 'db_nldm', 'db_lvf',
    'pg', 'non_pg', 'no_pg', 'npg',
    'view', 'views', 'cadence', 'icc', 'icc2', 'innovus', 'pt', 'primetime', 'tempus',
    'sta', 'pnr', 'fe', 'be', 'frontend', 'backend', 'syn', 'synthesis', 'dc',
    'milkyway', 'ndm', 'gds', 'gdsii', 'oasis', 'cdl', 'spice', 'verilog', 'hdl', 'rtl',
})


def extract_dir_context(rel_path: str) -> tuple[str, ...]:
    """Return meaningful non-view parent directory segments preserving order."""
    if not rel_path:
        return ()
    parts = Path(str(rel_path).replace('\\', '/')).parent.parts
    out = []
    for seg in parts:
        clean = seg.strip()
        if not clean or clean in ('.', '..'):
            continue
        if clean.casefold() in _VIEW_DIR_TOKENS:
            continue
        out.append(clean)
    return tuple(out)


_TIMING_MODEL_QUALIFIER_MAP = {
    'ccs': 'ccs',
    'lib_ccs': 'ccs',
    'db_ccs': 'ccs',
    'nldm': 'nldm',
    'lib_nldm': 'nldm',
    'db_nldm': 'nldm',
    'ecsm': 'ecsm',
    'lib_ecsm': 'ecsm',
    'db_ecsm': 'ecsm',
    'lvf': 'lvf',
    'lib_lvf': 'lvf',
    'db_lvf': 'lvf',
    'ccsn': 'ccsn',
    'ccsp': 'ccsp',
    'ocv': 'ocv',
    'aocv': 'aocv',
    'pocv': 'pocv',
    'ccs_lvf': 'ccs_lvf',
    'ccs_pg': 'ccs_pg',
    'ccs_npg': 'ccs_npg',
    'nldm_pg': 'nldm_pg',
    'nldm_npg': 'nldm_npg',
    'ecsm_pg': 'ecsm_pg',
    'lib_pg': 'pg',
    'db_pg': 'pg',
    'pg': 'pg',
    'lib_npg': 'npg',
    'db_npg': 'npg',
    'npg': 'npg',
    'non_pg': 'npg',
    'no_pg': 'npg',
}


def extract_dir_context_key(rel_path: str) -> tuple[str, ...]:
    """Case-insensitive directory context tuple for deterministic matching."""
    return tuple(s.casefold() for s in extract_dir_context(rel_path))


def extract_lib_db_context_key(rel_path: str) -> tuple[str, ...]:
    """Directory context key for `.lib <-> .db` pairing that preserves canonical timing-model/PG qualifiers."""
    if not rel_path:
        return ()
    parts = Path(str(rel_path).replace('\\', '/')).parent.parts
    out = []
    for seg in parts:
        clean = seg.strip()
        if not clean or clean in ('.', '..'):
            continue
        low = clean.casefold()
        if low in _TIMING_MODEL_QUALIFIER_MAP:
            out.append(_TIMING_MODEL_QUALIFIER_MAP[low])
            continue
        if low in _VIEW_DIR_TOKENS:
            continue
        out.append(low)
    return tuple(out)


def context_match_score(a_paths: list[str], b_paths: list[str]) -> tuple[int, int, int, str]:
    """Score directory context affinity between two files (supporting optional Formal NL link_path).

    Returns `(tier, shared_tokens, neg_extra_tokens, display_label)`:
    - `tier == 2`: exact non-empty context tuple match (e.g. same version/block/metal-stack)
    - `tier == 1`: non-empty shared context token overlap
    - `tier == 0`: no non-empty context match (empty () vs empty () NEVER disambiguates!)
    """
    best = (0, 0, 0, '')
    for ap in a_paths:
        a_disp = extract_dir_context(ap)
        a_key = tuple(s.casefold() for s in a_disp)
        if not a_key:
            continue
        a_set = set(a_key)
        for bp in b_paths:
            b_key = extract_dir_context_key(bp)
            if not b_key:
                continue
            if a_key == b_key:
                cand = (2, len(a_key), 0, '/'.join(a_disp))
            else:
                b_set = set(b_key)
                shared = [tok for tok in a_key if tok in b_set]
                if not shared:
                    continue
                extra = len(a_set ^ b_set)
                shared_disp = [orig for orig, low in zip(a_disp, a_key) if low in b_set]
                cand = (1, len(shared), -extra, '/'.join(shared_disp))
            if cand[:3] > best[:3]:
                best = cand
    return best


def matches_any_pattern(rel_path: str, patterns: list[str] | tuple[str, ...]) -> bool:
    """Match relative path or basename against glob or plain case-insensitive substring patterns."""
    if not patterns:
        return False
    norm = str(rel_path).replace('\\', '/')
    norm_low = norm.casefold()
    name_low = Path(norm).name.casefold()
    for raw in patterns:
        pat = str(raw or '').strip()
        if not pat:
            continue
        pat_low = pat.casefold()
        if any(ch in pat_low for ch in ('*', '?', '[')):
            if fnmatch.fnmatch(name_low, pat_low) or fnmatch.fnmatch(norm_low, pat_low):
                return True
        else:
            if pat_low in norm_low:
                return True
    return False
