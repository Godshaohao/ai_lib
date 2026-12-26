"""Adapter for the static Rust `liberty-facts` binary (liberty-db v0.17.5 + strict pre-checks).

Provides:
- Zero-dependency invocation of the statically linked musl x86_64 binary (`bin/liberty-facts-linux-x86_64`),
  compatible with legacy CentOS/RHEL glibc environments without requiring Rust on target hosts.
- Pre-ingestion validation enforced inside the Rust binary:
  1. Single-pass raw-file SHA-256 (fills `digest_out['sha256']`).
  2. Gzip magic-byte detection (`0x1f 0x8b`), independent of file extension.
  3. Strict UTF-8 decoding (no silent lossy replacement).
  4. Top-level trailing-garbage and multi-`library(...)` block rejection.
- P0/P1 Liberty FileFacts extraction (units, library_meta, operating_conditions, cell area/footprint,
  pin direction/function/capacitance, PG pins + resolved voltages, buses, timing arcs/LUT summaries,
  leakage_power, and internal_power).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import shutil
import subprocess

LIBERTY_RS_PARSER_NAME = 'liberty_db_rs'
LIBERTY_RS_PARSER_VERSION = '0.17.5+tool-0.1.0'
LIBERTY_RS_ADAPTER_VERSION = '1.0'
LIBERTY_RS_FULL_VERSION = f'{LIBERTY_RS_PARSER_VERSION}+adapter-{LIBERTY_RS_ADAPTER_VERSION}'


def _repo_root() -> Path:
    # src/ai_lib_qor/facts/liberty_rs.py -> parents[3] == repo root
    return Path(__file__).resolve().parents[3]


def resolve_liberty_rs_binary() -> Path | None:
    """Locate the `liberty-facts` executable (env override -> bundled static binary -> PATH)."""
    env_bin = os.environ.get('AI_LIB_QOR_LIBERTY_BIN', '').strip()
    if env_bin:
        cand = Path(env_bin).expanduser()
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand
        return None

    sys_name = platform.system().lower()
    machine = platform.machine().lower()
    if sys_name == 'linux' and machine in {'x86_64', 'amd64'}:
        bundled = _repo_root() / 'bin' / 'liberty-facts-linux-x86_64'
        if bundled.is_file() and os.access(bundled, os.X_OK):
            return bundled

    found = shutil.which('liberty-facts')
    if found:
        return Path(found)
    return None


def liberty_backend_mode() -> str:
    """Return configured Liberty parser backend: `auto` (default), `rust`, or `python`."""
    raw = os.environ.get('AI_LIB_QOR_LIBERTY_BACKEND', 'auto').strip().lower()
    if raw in {'auto', 'rust', 'python'}:
        return raw
    return 'auto'


def use_liberty_rs_backend() -> bool:
    """Determine whether the Rust `liberty-facts` backend is active under current environment."""
    mode = liberty_backend_mode()
    if mode == 'python':
        return False
    if mode == 'rust':
        return True
    return resolve_liberty_rs_binary() is not None


def parse_liberty_rs(
    path: str | Path,
    *,
    allow_pg: bool = False,
    digest_out: dict | None = None,
    include_lut_values: bool = False,
    allow_multi_library: bool = False,
    binary: str | Path | None = None,
) -> dict:
    """Invoke the static Rust `liberty-facts` binary and return a `file_facts.path.v1`-compatible payload."""
    bin_path = Path(binary) if binary is not None else resolve_liberty_rs_binary()
    if bin_path is None or not bin_path.is_file():
        raise RuntimeError(
            '未找到 liberty-facts 二进制（请检查 bin/liberty-facts-linux-x86_64 或设置 AI_LIB_QOR_LIBERTY_BIN）'
        )

    cmd = [str(bin_path)]
    if allow_pg:
        cmd.append('--allow-pg')
    if include_lut_values:
        cmd.append('--include-lut-values')
    if allow_multi_library:
        cmd.append('--allow-multi-library')
    cmd.append(str(Path(path)))

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or '').strip()
        if '[UTF8_INVALID]' in err:
            raise UnicodeDecodeError('utf-8', b'', 0, 1, f'liberty-facts 解析失败: {err}')
        raise ValueError(f'liberty-facts 解析失败: {err or f"exit code {proc.returncode}"}')

    try:
        envelope = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError(f'liberty-facts 输出非合法 JSON: {exc}') from exc

    if digest_out is not None and envelope.get('raw_sha256'):
        digest_out['sha256'] = str(envelope['raw_sha256'])

    facts = envelope.get('facts')
    if not isinstance(facts, dict):
        raise ValueError('liberty-facts 输出缺少 facts 对象')

    facts['parser'] = {
        'name': LIBERTY_RS_PARSER_NAME,
        'version': LIBERTY_RS_FULL_VERSION,
    }
    return facts


def shadow_compare_liberty(
    path: str | Path,
    *,
    allow_pg: bool = True,
    py_parser=None,
    rs_binary: str | Path | None = None,
) -> dict:
    """Read-only shadow comparison between a Python Liberty parser callable and Rust `liberty-facts`."""
    if py_parser is None:
        raise ValueError('shadow_compare_liberty 需要传入 py_parser（请通过 facts.registry.shadow_compare_liberty 调用）')

    py_fn = py_parser
    src = Path(path)
    out: dict = {'file': str(src), 'python_ok': False, 'rust_ok': False}

    py_digest: dict = {}
    rs_digest: dict = {}
    py_fact = None
    rs_fact = None

    try:
        py_fact = py_fn(src, allow_pg=allow_pg, digest_out=py_digest)
        out['python_ok'] = True
    except Exception as exc:  # noqa: BLE001
        out['python_error'] = str(exc)

    try:
        rs_fact = parse_liberty_rs(src, allow_pg=allow_pg, digest_out=rs_digest, binary=rs_binary)
        out['rust_ok'] = True
    except Exception as exc:  # noqa: BLE001
        out['rust_error'] = str(exc)

    if py_fact is None or rs_fact is None:
        out['interface_match'] = False
        return out

    out['sha256_match'] = (py_digest.get('sha256') == rs_digest.get('sha256'))

    def _cell_pins(fact: dict) -> dict[str, dict[str, str]]:
        res = {}
        for c in (fact.get('objects') or {}).get('cells') or ():
            res[c['name']] = {p['name']: str(p['direction']).lower() for p in c.get('pins') or ()}
        return res

    def _cell_pgs(fact: dict) -> dict[str, dict[str, tuple[str, str]]]:
        res = {}
        for c in (fact.get('objects') or {}).get('cells') or ():
            pgs = c.get('pg_pins') or ()
            if pgs:
                res[c['name']] = {
                    pg['name']: (str(pg.get('pg_type') or ''), str(pg.get('voltage_name') or ''))
                    for pg in pgs
                }
        return res

    py_cells = _cell_pins(py_fact)
    rs_cells = _cell_pins(rs_fact)
    cells_only_py = sorted(set(py_cells) - set(rs_cells))
    cells_only_rs = sorted(set(rs_cells) - set(py_cells))
    pin_diffs = {}
    for cname in sorted(set(py_cells) & set(rs_cells)):
        if py_cells[cname] != rs_cells[cname]:
            pin_diffs[cname] = {
                'only_python': sorted(set(py_cells[cname]) - set(rs_cells[cname])),
                'only_rust': sorted(set(rs_cells[cname]) - set(py_cells[cname])),
                'dir_mismatch': {
                    k: {'python': py_cells[cname][k], 'rust': rs_cells[cname][k]}
                    for k in sorted(set(py_cells[cname]) & set(rs_cells[cname]))
                    if py_cells[cname][k] != rs_cells[cname][k]
                },
            }

    pg_match = (_cell_pgs(py_fact) == _cell_pgs(rs_fact))
    out['cells_only_python'] = cells_only_py
    out['cells_only_rust'] = cells_only_rs
    out['pin_diffs'] = pin_diffs
    out['pg_match'] = pg_match
    out['rust_covered_sections'] = rs_fact.get('covered_sections') or []
    out['interface_match'] = (
        not cells_only_py and not cells_only_rs and not pin_diffs and pg_match and out['sha256_match']
    )
    return out
