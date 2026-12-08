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
import hashlib
import json
import os
from pathlib import Path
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
    'lef', 'lib', 'liberty', 'timing', 'db', 'ccs', 'nldm', 'ecsm', 'lvf',
    'gds', 'gdsii', 'gds2', 'oas', 'oasis', 'ndm', 'oa', 'milkyway', 'fram', 'frame', 'cel',
    'verilog', 'v', 'rtl', 'sv', 'cdl', 'spice', 'sp', 'hspice', 'spectre', 'netlist', 'lvs',
    'doc', 'docs', 'readme', 'spec', 'datasheet', 'release_notes',
    'synopsys', 'cadence', 'mentor', 'siemens', 'ansys', 'tsmc', 'smic', 'umc', 'gf', 'samsung',
    'tf', 'itf', 'tluplus', 'qtech', 'qrc', 'spef', 'spf', 'dspf', 'upf', 'cpf', 'sdc', 'ctl',
    'atpg', 'mbist', 'dft', 'tessent', 'fastscan', 'tmax', 'tetramax',
    'ibis', 's2p', 'model', 'models', 'sim', 'simulation', 'behav', 'behavioral',
    'physical', 'logical', 'frontend', 'backend', 'abstract', 'layout', 'schematic',
    'drc', 'erc', 'ant', 'antenna', 'power', 'esd', 'em', 'apl', 'ir', 'pg',
    'pt', 'primetime', 'innovus', 'icc', 'icc2', 'starrc', 'calibre', 'pegasus', 'pvs', 'tempus', 'voltus',
    'src', 'inc', 'include', 'bin', 'scripts', 'tcl', 'csh', 'cfg', 'config', 'tech', 'views',
})

_NON_TECH_VIEWS = frozenset({'DOC', 'DOCS', 'README', 'OTHER', 'TEXT', 'TXT', 'PDF'})

# Version-like directory segment (e.g. `1.00a_pre3`, `1.04a`, `v1.2`, `rev2_0`, `r1p0`, `20261016`, `rel_1.04`)
_VERSION_SEG_RE = re.compile(
    r'^(?:'
    r'(?:v|ver|rev|rel|r|p)?[0-9]+(?:\.[0-9]+)+(?:[a-z][a-z0-9_.-]*)?'
    r'|(?:v|ver|rev|rel)[_-]?[0-9]+[a-z0-9_.-]*'
    r'|r[0-9]+p[0-9]+[a-z0-9_.-]*'
    r'|(?:19|20)[0-9]{6}(?:[_-][a-z0-9_.-]+)?'
    r')$',
    re.IGNORECASE,
)

# Packaging / wrapper directory names often added around re-packaged IP deliveries (e.g. `dwc_pcie5_...`)
_DEFAULT_MAX_PEEL_DEPTH = 3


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


def analyze_delivery_identities(
    delivery_views: dict[str, list[str]] | None,
    *,
    policy: dict | None = None,
) -> dict[str, Any]:
    """Derive collision-safe `(view, canonical_path)` logical keys for one delivery (pure string, 0 I/O).

    Rules:
    1. Apply explicit `strip_prefixes` / `strip_patterns` if configured, guarded against intra-delivery collisions.
    2. Peel up to 3 delivery-wide common leading wrapper/version directory segments (not in `_TECH_ANCHORS`),
       strictly checking that every peeled step preserves 1-to-1 uniqueness inside the delivery.
       - Handles root-level `README`/`DOC` files gracefully: if all technical files with depth >= 2 share one
         common non-anchor leading segment, peel that segment from those paths (again collision-guarded).
    3. Never strip segments that distinguish coexisting sibling subdirectories within the same delivery.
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

        # Phase 3: automatic delivery-wide single common wrapper / version root peeling
        for _ in range(_DEFAULT_MAX_PEEL_DEPTH):
            tech_deep = [
                (pair, cur_p)
                for pair, cur_p in cur_map.items()
                if '/' in cur_p and pair[0].upper() not in _NON_TECH_VIEWS
            ]
            # Fallback to all deep entries if the delivery only has DOC/OTHER files
            scoped = tech_deep if tech_deep else [(pair, cur_p) for pair, cur_p in cur_map.items() if '/' in cur_p]
            if not scoped:
                break
            first_segs = {cur_p.split('/', 1)[0] for _, cur_p in scoped}
            if len(first_segs) != 1:
                break
            seg0 = next(iter(first_segs))
            if seg0.casefold() in _TECH_ANCHORS:
                break
            # Check that all deep non-tech paths either share seg0 or are root-level files (depth 1).
            other_deep = [
                cur_p for pair, cur_p in cur_map.items()
                if '/' in cur_p and cur_p.split('/', 1)[0] != seg0
            ]
            if other_deep:
                # Another non-anchor sibling directory exists at root -> NOT a single common wrapper.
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
