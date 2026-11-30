"""Pure manifest-level PVT / Corner inventory extractor for LIBERTY (.lib) and DB (.db) views.

Strictly zero disk reading and zero RAW scanning: operates exclusively on saved member paths.
When a library/revision contains neither LIBERTY nor DB files, returns `has_timing_views=False`
so UI and reports avoid unnecessary Corner noise.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import re

from ._path_context import extract_dir_context, extract_dir_context_key

_PROCESS_ORDER = {
    'SSGNP': 1, 'SSG': 2, 'SS': 3, 'WCL': 4, 'WCZ': 5, 'WC': 6,
    'SF': 10, 'FS': 11,
    'TTGNP': 20, 'TTG': 21, 'TT': 22, 'TC': 23,
    'FF': 30, 'FFG': 31, 'FFGNP': 32, 'BC': 33, 'ML': 34, 'LT': 35,
    '未识别': 99,
}

_PROCESS_RE = re.compile(
    r'(?:^|[^a-z0-9])(ssgnp|ffgnp|ttgnp|ssg|ffg|ttg|sfg|fsg|wcl|wcz|slow|fast|typical|typ|ss|ff|tt|sf|fs|wc|bc|ml|lt|tc)(?=$|[^a-z0-9])',
    re.IGNORECASE,
)
_PROCESS_NORM = {
    'slow': 'SS',
    'fast': 'FF',
    'typical': 'TT',
    'typ': 'TT',
}

_VOLT_P_RE = re.compile(r'(?:^|[^a-z0-9])(?:v)?(\d)p(\d{1,3})v(?=$|[^a-z0-9])', re.IGNORECASE)
_VOLT_VP_RE = re.compile(r'(?:^|[^a-z0-9])v(\d)p(\d{1,3})(?=$|[^a-z0-9])', re.IGNORECASE)
_VOLT_INFIX_RE = re.compile(r'(?:^|[^a-z0-9])(\d)v(\d{1,3})(?=$|[^a-z0-9])', re.IGNORECASE)
_VOLT_DOT_RE = re.compile(r'(?:^|[^a-z0-9])(\d\.\d{1,3})v(?=$|[^a-z0-9])', re.IGNORECASE)

_TEMP_NEG_RE = re.compile(r'(?:^|[^a-z0-9])(?:m|n|minus|-)(\d{1,3})c(?=$|[^a-z0-9])', re.IGNORECASE)
_TEMP_POS_RE = re.compile(r'(?:^|[^a-z0-9])(\d{1,3})c(?=$|[^a-z0-9])', re.IGNORECASE)

_MODEL_TOKENS = ('CCS', 'NLDM', 'ECSM', 'LVF', 'CCSN', 'CCSP', 'NPG', 'PG')
_MODEL_RE = re.compile(
    r'(?:^|[^a-z0-9])(ccs|nldm|ecsm|lvf|ccsn|ccsp|npg|non_pg|no_pg|pg)(?=$|[^a-z0-9])',
    re.IGNORECASE,
)


def _strip_timing_ext(rel_path: str, view: str) -> str:
    name = Path(str(rel_path).replace('\\', '/')).name
    low = name.lower()
    if low.endswith('.gz'):
        name = name[:-3]
        low = name.lower()
    ext = '.lib' if view == 'LIBERTY' else '.db'
    if low.endswith(ext):
        name = name[:-len(ext)]
    return name


def _format_voltage(whole: str, frac: str) -> str:
    val = float(f'{whole}.{frac}')
    # Preserve clean precision without trailing noise (e.g. 0.72V, 0.8V, 1.8V)
    txt = f'{val:.3f}'.rstrip('0').rstrip('.')
    return f'{txt}V'


def parse_pvt_from_path(rel_path: str, *, view: str = 'LIBERTY') -> dict:
    """Extract Process, Voltage(s), Temperature, timing model tags, and directory context from a timing file path."""
    norm = str(rel_path or '').replace('\\', '/')
    stem = _strip_timing_ext(norm, view)
    stem_low = stem.casefold()
    full_low = norm.casefold()

    # 1. Process (prefer filename stem, fall back to full path)
    proc = '未识别'
    m_proc = _PROCESS_RE.search(stem_low) or _PROCESS_RE.search(full_low)
    if m_proc:
        raw_p = m_proc.group(1).casefold()
        proc = _PROCESS_NORM.get(raw_p, raw_p.upper())

    # 2. Voltage(s) (extract all rails in order from stem first, then path)
    voltages: list[str] = []

    def _collect_voltages(text: str):
        hits: list[tuple[int, str]] = []
        for rx in (_VOLT_P_RE, _VOLT_VP_RE, _VOLT_INFIX_RE):
            for m in rx.finditer(text):
                v_str = _format_voltage(m.group(1), m.group(2))
                hits.append((m.start(), v_str))
        for m in _VOLT_DOT_RE.finditer(text):
            parts = m.group(1).split('.', 1)
            v_str = _format_voltage(parts[0], parts[1])
            hits.append((m.start(), v_str))
        hits.sort(key=lambda x: x[0])
        for _, v_str in hits:
            if v_str not in voltages:
                voltages.append(v_str)

    _collect_voltages(stem_low)
    if not voltages:
        _collect_voltages(full_low)
    voltage_disp = ' / '.join(voltages) if voltages else '未识别'

    # 3. Temperature (negative checked before positive so `-40c` / `m40c` never mis-matches `40c`)
    temp_val: int | None = None
    temp_disp = '未识别'
    for hay in (stem_low, full_low):
        m_neg = _TEMP_NEG_RE.search(hay)
        if m_neg:
            num = int(m_neg.group(1))
            if 0 < num <= 85:
                temp_val = -num
                temp_disp = f'-{num}C'
                break
        m_pos = _TEMP_POS_RE.search(hay)
        if m_pos:
            num = int(m_pos.group(1))
            if 0 <= num <= 175:
                temp_val = num
                temp_disp = f'{num}C'
                break

    # 4. Timing model / PG tags
    found_models: set[str] = set()
    for m in _MODEL_RE.finditer(full_low):
        tok = m.group(1).upper()
        if tok in ('NON_PG', 'NO_PG'):
            tok = 'NPG'
        found_models.add(tok)
    if 'NPG' in found_models and 'PG' in found_models:
        found_models.discard('PG')
    models = [t for t in _MODEL_TOKENS if t in found_models]

    # 5. Directory context
    ctx_tuple = extract_dir_context(norm)
    ctx_disp = ' / '.join(ctx_tuple) if ctx_tuple else '根目录'
    ctx_key = '/'.join(extract_dir_context_key(norm))

    return {
        'stem': stem,
        'process': proc,
        'voltage': voltage_disp,
        'voltages': voltages,
        'temperature': temp_disp,
        'temp_val': temp_val,
        'models': models,
        'context': ctx_disp,
        'context_key': ctx_key,
    }


def _voltage_sort_key(v_str: str) -> tuple[int, float, str]:
    if not v_str or v_str == '未识别':
        return (1, 999.0, '')
    first = v_str.split(' / ', 1)[0].rstrip('V')
    try:
        return (0, float(first), v_str)
    except ValueError:
        return (1, 999.0, v_str)


def _temp_sort_key(t_val: int | None) -> tuple[int, int]:
    return (0, t_val) if t_val is not None else (1, 9999)


def build_pvt_inventory(members) -> dict:
    """Build a structured, filterable PVT / Corner inventory from effective member dicts or `(view, path)` tuples.

    Each input item may be:
    - dict with keys `view`, `path` (and optional `version`, `parse_status`)
    - tuple `(view, path)`
    """
    lib_entries: list[dict] = []
    db_entries: list[dict] = []

    for item in members or ():
        if isinstance(item, dict):
            view = str(item.get('view') or '').upper()
            path = str(item.get('path') or '')
            version = str(item.get('version') or item.get('target_version') or '')
        elif isinstance(item, (tuple, list)) and len(item) >= 2:
            view = str(item[0] or '').upper()
            path = str(item[1] or '')
            version = ''
        else:
            continue
        if not path:
            continue
        if view == 'LIBERTY':
            lib_entries.append({'view': view, 'path': path, 'version': version})
        elif view == 'DB':
            db_entries.append({'view': view, 'path': path, 'version': version})

    if not lib_entries and not db_entries:
        return {
            'has_timing_views': False,
            'summary': {
                'total_corners': 0,
                'lib_files': 0,
                'db_files': 0,
                'paired_corners': 0,
                'lib_only_corners': 0,
                'db_only_corners': 0,
                'process_count': 0,
                'voltage_count': 0,
                'temperature_count': 0,
                'context_count': 0,
            },
            'facets': {
                'processes': [],
                'voltages': [],
                'temperatures': [],
                'models': [],
                'contexts': [],
                'pair_statuses': {'BOTH': 0, 'LIB_ONLY': 0, 'DB_ONLY': 0},
            },
            'rows': [],
        }

    buckets: dict[tuple[str, str], dict] = {}
    for entry in (*lib_entries, *db_entries):
        view = entry['view']
        path = entry['path']
        parsed = parse_pvt_from_path(path, view=view)
        key = (parsed['context_key'], parsed['stem'].casefold())
        row = buckets.get(key)
        if row is None:
            row = {
                'stem': parsed['stem'],
                'process': parsed['process'],
                'voltage': parsed['voltage'],
                'voltages': list(parsed['voltages']),
                'temperature': parsed['temperature'],
                'temp_val': parsed['temp_val'],
                'models': list(parsed['models']),
                'context': parsed['context'],
                'lib_paths': [],
                'db_paths': [],
                'version': entry['version'],
            }
            buckets[key] = row
        else:
            for m in parsed['models']:
                if m not in row['models']:
                    row['models'].append(m)
            if not row['version'] and entry['version']:
                row['version'] = entry['version']
        if view == 'LIBERTY':
            if path not in row['lib_paths']:
                row['lib_paths'].append(path)
        else:
            if path not in row['db_paths']:
                row['db_paths'].append(path)

    rows = []
    proc_cnt: Counter = Counter()
    volt_cnt: Counter = Counter()
    temp_cnt: Counter = Counter()
    model_cnt: Counter = Counter()
    ctx_cnt: Counter = Counter()
    pair_cnt = {'BOTH': 0, 'LIB_ONLY': 0, 'DB_ONLY': 0}

    for row in buckets.values():
        has_lib = bool(row['lib_paths'])
        has_db = bool(row['db_paths'])
        pair_status = 'BOTH' if (has_lib and has_db) else ('LIB_ONLY' if has_lib else 'DB_ONLY')
        pair_cnt[pair_status] += 1
        row['has_lib'] = has_lib
        row['has_db'] = has_db
        row['pair_status'] = pair_status
        row['lib_path'] = row['lib_paths'][0] if has_lib else ''
        row['db_path'] = row['db_paths'][0] if has_db else ''
        row['primary_path'] = row['lib_path'] or row['db_path']
        row['models'] = [t for t in _MODEL_TOKENS if t in row['models']]
        proc_cnt[row['process']] += 1
        volt_cnt[row['voltage']] += 1
        temp_cnt[row['temperature']] += 1
        ctx_cnt[row['context']] += 1
        for m in row['models']:
            model_cnt[m] += 1
        rows.append(row)

    rows.sort(
        key=lambda r: (
            _PROCESS_ORDER.get(r['process'], 50),
            r['process'],
            _voltage_sort_key(r['voltage']),
            _temp_sort_key(r['temp_val']),
            r['context'],
            r['stem'].casefold(),
        )
    )

    def _facet_list(counter: Counter, sort_fn):
        return [{'value': k, 'count': counter[k]} for k in sorted(counter, key=sort_fn)]

    temp_map = {r['temperature']: r['temp_val'] for r in rows}
    known_procs = [k for k in proc_cnt if k != '未识别']
    known_volts = [k for k in volt_cnt if k != '未识别']
    known_temps = [k for k in temp_cnt if k != '未识别']

    return {
        'has_timing_views': True,
        'summary': {
            'total_corners': len(rows),
            'lib_files': len(lib_entries),
            'db_files': len(db_entries),
            'paired_corners': pair_cnt['BOTH'],
            'lib_only_corners': pair_cnt['LIB_ONLY'],
            'db_only_corners': pair_cnt['DB_ONLY'],
            'process_count': len(known_procs),
            'voltage_count': len(known_volts),
            'temperature_count': len(known_temps),
            'context_count': len(ctx_cnt),
        },
        'facets': {
            'processes': _facet_list(proc_cnt, lambda k: (_PROCESS_ORDER.get(k, 50), k)),
            'voltages': _facet_list(volt_cnt, _voltage_sort_key),
            'temperatures': _facet_list(temp_cnt, lambda k: _temp_sort_key(temp_map.get(k))),
            'models': _facet_list(model_cnt, lambda k: (_MODEL_TOKENS.index(k) if k in _MODEL_TOKENS else 99, k)),
            'contexts': _facet_list(ctx_cnt, lambda k: (1 if k == '根目录' else 0, k)),
            'pair_statuses': pair_cnt,
        },
        'rows': rows,
    }
