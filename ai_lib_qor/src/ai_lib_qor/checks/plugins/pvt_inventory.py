"""Pure manifest-level PVT & 3-axis RC Corner inventory extractor for LIBERTY (.lib) and DB (.db) views.

Strictly zero disk reading and zero RAW scanning: operates exclusively on saved member paths.
Key design principles:
1. Process preserves vendor original tokens verbatim (`SSPG`, `FFPG`, `SFG`, `FSG`, `SSP`, `FFP`,
   `TTP`, `SSGNP`, `FFGNP`, `SS`, `FF`, `TT`, `SF`, `FS`, ...) after stripping configurable VT
   prefixes (`ulvt`, `lvt`, `slvt`, `svt`, `hvt`, `rvt`, `ehvt`) so e.g. `lvtffgnp -> FFGNP`,
   `lvttt -> TT`, `sspg -> SSPG`.
2. RC Corner is decomposed into 3 orthogonal dimensions + 1 raw provenance field:
   - `rc_base`: canonical main RC bias envelope (`cworst` / `cbest` / `rcworst` / `rcbest` / `typical` / None)
   - `cc_axis`: coupling cap axis (`CCworst` / `CCbest` / None) — never fabricated when absent
   - `temp_scaled`: temperature-scaled T-edition (`True` / `False`) via glued `t` (`cmaxt`) or adjacent `_T`
   - `rc_raw`: exact original matched fragment (e.g. `CMAX_CCworst`, `cmaxt`, `cworst_CCworst_T`)
3. Display bucketing groups by `rc_base` for cross-vendor comparison, while unique keys & diffs use
   the full 3-tuple `(rc_base, cc_axis, temp_scaled)` so distinct variants never overwrite each other.
4. Low-priority `typ` / `typical` RC recognition only activates when PVT is already recognized,
   preventing false hits on module/version tokens.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import re

from ._path_context import extract_dir_context, extract_dir_context_key

DEFAULT_VT_PREFIXES: tuple[str, ...] = ('ulvt', 'lvt', 'slvt', 'svt', 'hvt', 'rvt', 'ehvt')

_PROCESS_ORDER = {
    'SSGNP': 1, 'SSPG': 2, 'SSNP': 3, 'SSP': 4, 'SSG': 5, 'SS': 6, 'WCL': 7, 'WCZ': 8, 'WCS': 9, 'WC': 10,
    'SFG': 12, 'SF': 13, 'FSG': 14, 'FS': 15,
    'TTGNP': 20, 'TTPG': 21, 'TTNP': 22, 'TTP': 23, 'TTG': 24, 'TT': 25, 'TC': 26,
    'FF': 30, 'FFG': 31, 'FFP': 32, 'FFNP': 33, 'FFPG': 34, 'FFGNP': 35, 'BC': 36, 'ML': 37, 'LT': 38,
    '未识别': 99,
}

# Ordered longest-first so `sspg` never degrades to `ssg`, `ssgnp` never degrades to `ssg`, etc.
_PROC_CORE_TOKENS: tuple[str, ...] = (
    'ssgnp', 'ffgnp', 'ttgnp', 'ss_gnp', 'ff_gnp', 'tt_gnp',
    'sspg', 'ffpg', 'ttpg', 'ssnp', 'ffnp', 'ttnp',
    'ssg', 'ffg', 'ttg', 'sfg', 'fsg', 'ssp', 'ffp', 'ttp',
    'wcl', 'wcz', 'wcs',
    'ss', 'ff', 'tt', 'sf', 'fs', 'wc', 'bc', 'ml', 'lt', 'tc',
)
_PROC_FALLBACK_WORDS: tuple[str, ...] = ('ttnominal', 'nominal', 'typical', 'slow', 'fast', 'typ', 'nom')

_PROC_CORE_ALT = '|'.join(_PROC_CORE_TOKENS)
_PROC_FALLBACK_ALT = '|'.join(_PROC_FALLBACK_WORDS)

_GLUED_VT_LOOKAHEAD = (
    r'(?=$|[^a-z0-9]|'
    r'(?:v)?\d(?:p|\.)\d{1,3}v|'
    r'v\d(?:p\d{1,3}|\d{2}(?=$|[^0-9]))|'
    r'\dv\d{1,3}|'
    r'(?:m|n|p)?\d{1,3}c(?=$|[^a-z0-9]))'
)

_PROCESS_NORM = {
    'slow': 'SS',
    'fast': 'FF',
    'typical': 'TT',
    'typ': 'TT',
    'nom': 'TT',
    'nominal': 'TT',
    'ttnominal': 'TT',
    'ss_gnp': 'SSGNP',
    'ff_gnp': 'FFGNP',
    'tt_gnp': 'TTGNP',
}

# Voltage Tier 1 (high precision, supports glued process prefix, mV, integer V, and glued temp/voltage/RC suffix)
_VOLT_AFTER = (
    r'(?=$|[^a-z0-9]|'
    r'(?:m|n|p|minus|-)?\d{1,3}c(?=$|[^a-z0-9])|'
    r'\dp\d{1,3}v|'
    r'v\d(?:p\d{1,3}|\d{2}(?=$|[^0-9]))|'
    r'cworst|cbest|rcworst|rcbest|cmax|cmin|rcmax|rcmin)'
)
_VOLT_P_RE = re.compile(rf'(?<![0-9])(\d)p(\d{{1,3}})v{_VOLT_AFTER}', re.IGNORECASE)
_VOLT_DOT_RE = re.compile(rf'(?<![0-9])(\d)\.(\d{{1,3}})v{_VOLT_AFTER}', re.IGNORECASE)
_VOLT_MV_RE = re.compile(rf'(?<![0-9a-z])(\d{{3,4}})mv{_VOLT_AFTER}', re.IGNORECASE)
_VOLT_INFIX_RE = re.compile(
    rf'(?:^|[^a-z0-9]|{_PROC_CORE_ALT})'
    rf'(\d)v(\d{{1,3}}){_VOLT_AFTER}',
    re.IGNORECASE,
)
_VOLT_INT_RE = re.compile(
    rf'(?:^|[^a-z0-9]|{_PROC_CORE_ALT})'
    rf'([1-5])v(?=$|[^a-z0-9]|(?:m|n|p|minus|-)?\d{{1,3}}c(?=$|[^a-z0-9]))',
    re.IGNORECASE,
)
# Voltage Tier 2 (also runs non-overlapping for mixed dual-rail like `0p72v_v1p8`; guards release tags like `lib_v1p0`)
_VOLT_VP_RE = re.compile(
    rf'(?:^|[^a-z0-9]|{_PROC_CORE_ALT})'
    rf'v([0-3])p(\d{{1,3}})(?=$|[^a-z0-9]|(?:m|n|p|minus|-)?\d{{1,3}}c(?=$|[^a-z0-9]))',
    re.IGNORECASE,
)
_VOLT_V3_RE = re.compile(
    rf'(?:^|[^a-z0-9]|{_PROC_CORE_ALT})'
    rf'v([0-3])(\d{{2}})(?=$|[^a-z0-9]|(?:m|n|p|minus|-)?\d{{1,3}}c(?=$|[^a-z0-9]))',
    re.IGNORECASE,
)
# Bare decimal voltage without `v`, accepted ONLY when immediately followed by an explicit temperature token (e.g. `ssg_0p72_125c`)
_VOLT_BARE_TEMP_RE = re.compile(
    rf'(?:^|[^a-z0-9]|{_PROC_CORE_ALT})'
    rf'([0-3])(?:p|\.)(\d{{2,3}})(?=(?:_|-)?(?:m|n|p|minus|-)?\d{{1,3}}c(?=$|[^a-z0-9]))',
    re.IGNORECASE,
)

# Temperature Tier 1 (glued/adjacent right after a voltage token ending in `v`)
_TEMP_AFTER_V_NEG_RE = re.compile(
    r'(?:\d(?:p|\.)\d{1,3}v)(?:_|-)?(?:m|n|minus|-)(\d{1,3})c(?=$|[^a-z0-9])',
    re.IGNORECASE,
)
_TEMP_AFTER_V_NEG_NOC_RE = re.compile(
    r'(?:\d(?:p|\.)\d{1,3}v)[_-](?:m|n|minus)(\d{2})(?=$|[^a-z0-9])',
    re.IGNORECASE,
)
_TEMP_AFTER_V_POS_RE = re.compile(
    r'(?:\d(?:p|\.)\d{1,3}v)(?:_|-)?p?(\d{1,3})c(?=$|[^a-z0-9])',
    re.IGNORECASE,
)
# Temperature Tier 2 (standalone delimited tokens)
_TEMP_NEG_RE = re.compile(r'(?:^|[^a-z0-9])(?:m|n|minus|-)(\d{1,3})c(?=$|[^a-z0-9])', re.IGNORECASE)
_TEMP_PPOS_RE = re.compile(r'(?:^|[^a-z0-9])p(\d{1,3})c(?=$|[^a-z0-9])', re.IGNORECASE)
_TEMP_POS_RE = re.compile(r'(?:^|[^a-z0-9])(\d{1,3})c(?=$|[^a-z0-9])', re.IGNORECASE)
_COMMON_IC_TEMPS = frozenset({
    0, 25, 30, 50, 70, 75, 80, 85, 90, 95, 100, 105, 110, 115, 120, 125, 130, 135, 140, 145, 150, 155, 160, 165, 175,
})

# ---------------------------------------------------------------------------
# 3-Orthogonal RC Corner Model: whole-token exact lookup + context anchoring
# ---------------------------------------------------------------------------
RC_BASE_MAP: dict[str, tuple[str, bool]] = {
    'cworst': ('cworst', False), 'cmax': ('cworst', False), 'sigcmax': ('cworst', False),
    'cbest': ('cbest', False), 'cmin': ('cbest', False), 'sigcmin': ('cbest', False),
    'rcworst': ('rcworst', False), 'rcmax': ('rcworst', False), 'sigrcmax': ('rcworst', False),
    'rcbest': ('rcbest', False), 'rcmin': ('rcbest', False), 'sigrcmin': ('rcbest', False),
    # Glued T-edition
    'cworstt': ('cworst', True), 'cmaxt': ('cworst', True), 'sigcmaxt': ('cworst', True),
    'cbestt': ('cbest', True), 'cmint': ('cbest', True), 'sigcmint': ('cbest', True),
    'rcworstt': ('rcworst', True), 'rcmaxt': ('rcworst', True), 'sigrcmaxt': ('rcworst', True),
    'rcbestt': ('rcbest', True), 'rcmint': ('rcbest', True), 'sigrcmint': ('rcbest', True),
    # Double-Patterning (DP) advanced-node RC tokens (e.g. SigCmaxDP / SigCminDP / SigRCmaxDP / SigRCminDP)
    'sigcmaxdp': ('cworst', False), 'sigcmindp': ('cbest', False),
    'sigrcmaxdp': ('rcworst', False), 'sigrcmindp': ('rcbest', False),
    'sigcmaxdpt': ('cworst', True), 'sigcmindpt': ('cbest', True),
    'sigrcmaxdpt': ('rcworst', True), 'sigrcmindpt': ('rcbest', True),
    'cmaxdp': ('cworst', False), 'cmindp': ('cbest', False),
    'rcmaxdp': ('rcworst', False), 'rcmindp': ('rcbest', False),
    'cworstdp': ('cworst', False), 'cbestdp': ('cbest', False),
    'rcworstdp': ('rcworst', False), 'rcbestdp': ('rcbest', False),
    # Explicit RC-qualified typical tokens (always safe as RC)
    'rctyp': ('typical', False), 'ctyp': ('typical', False), 'typicalrc': ('typical', False),
}

# Low-priority typical tokens: only treated as RC when PVT is already recognized
RC_TYPICAL_LOW_PRIORITY: dict[str, tuple[str, bool]] = {
    'typical': ('typical', False),
    'typ': ('typical', False),
}

CC_AXIS_MAP: dict[str, tuple[str, bool]] = {
    'ccworst': ('CCworst', False), 'ccworstt': ('CCworst', True), 'ccmax': ('CCworst', False), 'ccmaxt': ('CCworst', True),
    'ccbest': ('CCbest', False), 'ccbestt': ('CCbest', True), 'ccmin': ('CCbest', False), 'ccmint': ('CCbest', True),
}

# Optional glued temperature suffix on RC base (e.g. `cworst0c`, `cbest0c`, `rcworst125c`)
_RC_GLUED_TEMP_RE = re.compile(
    r'^(cworst|cbest|rcworst|rcbest|cmax|cmin|rcmax|rcmin)(?:m|n|p)?\d{1,3}c$',
    re.IGNORECASE,
)

_RC_BASE_ORDER = {
    'cworst': 1,
    'rcworst': 2,
    'typical': 3,
    'cbest': 4,
    'rcbest': 5,
    '未识别': 99,
}
_CC_AXIS_ORDER = {
    'CCworst': 1,
    'CCbest': 2,
    '未标注': 99,
}

_MODEL_TOKENS = ('CCS', 'NLDM', 'ECSM', 'LVF', 'CCSN', 'CCSP', 'NPG', 'PG')
_MODEL_RE = re.compile(
    r'(?:^|[^a-z0-9])(ccs|nldm|ecsm|lvf|ccsn|ccsp|npg|non_pg|no_pg|pg)(?=$|[^a-z0-9])',
    re.IGNORECASE,
)


@dataclass
class RCInfo:
    rc_base: str | None = None
    cc_axis: str | None = None
    temp_scaled: bool = False
    rc_raw: str | None = None
    conflict: bool = False

    def canonical_label(self) -> str:
        """Render canonical composite RC label from the 3 orthogonal fields (never fabricates absent axes)."""
        parts: list[str] = []
        if self.rc_base:
            parts.append(self.rc_base)
        if self.cc_axis:
            parts.append(self.cc_axis)
        if not parts:
            return '未识别'
        if self.temp_scaled:
            parts.append('T')
        return '_'.join(parts)

    def unique_key(self) -> tuple[str | None, str | None, bool]:
        return (self.rc_base, self.cc_axis, bool(self.temp_scaled))


def _strip_timing_ext(rel_path: str, view: str = 'LIBERTY') -> str:
    name = Path(str(rel_path).replace('\\', '/')).name
    return re.sub(r'\.(lib|db)(\.gz)?$', '', name, flags=re.IGNORECASE)


def _format_voltage_float(val: float) -> str:
    txt = f'{val:.3f}'.rstrip('0').rstrip('.')
    return f'{txt}V'


def _format_voltage(whole: str, frac: str) -> str:
    return _format_voltage_float(float(f'{whole}.{frac}'))


def extract_liberty_fact_pvt(fact: dict | None) -> dict:
    """Extract declared voltage(s) and temperature from parsed Liberty FileFacts `operating_conditions`."""
    if not isinstance(fact, dict):
        return {'voltages': [], 'temperature': None, 'temp_val': None}
    ocs = (fact.get('objects') or {}).get('operating_conditions') or ()
    voltages: list[str] = []
    temp_val: int | None = None
    temp_disp: str | None = None
    for oc in ocs:
        if not isinstance(oc, dict):
            continue
        v_raw = oc.get('voltage')
        if isinstance(v_raw, (int, float)) and not isinstance(v_raw, bool) and 0.05 <= float(v_raw) <= 20.0:
            v_str = _format_voltage_float(float(v_raw))
            if v_str not in voltages:
                voltages.append(v_str)
        t_raw = oc.get('temperature')
        if temp_val is None and isinstance(t_raw, (int, float)) and not isinstance(t_raw, bool) and -65 <= float(t_raw) <= 200:
            ti = int(round(float(t_raw)))
            temp_val = ti
            temp_disp = f'{ti}C'
    return {'voltages': voltages, 'temperature': temp_disp, 'temp_val': temp_val}


def _compile_process_regex(vt_prefixes: tuple[str, ...] | list[str] | None) -> tuple[re.Pattern, re.Pattern]:
    prefixes = [
        re.escape(str(p).strip().lower())
        for p in (vt_prefixes if vt_prefixes is not None else DEFAULT_VT_PREFIXES)
        if str(p).strip()
    ]
    prefixes.sort(key=len, reverse=True)
    vt_opt = f'(?:{"|".join(prefixes)})?' if prefixes else ''
    core_rx = re.compile(
        rf'(?:^|[^a-z0-9])(?:{vt_opt})({_PROC_CORE_ALT}){_GLUED_VT_LOOKAHEAD}',
        re.IGNORECASE,
    )
    fallback_rx = re.compile(
        rf'(?:^|[^a-z0-9])({_PROC_FALLBACK_ALT}){_GLUED_VT_LOOKAHEAD}',
        re.IGNORECASE,
    )
    return core_rx, fallback_rx


_DEFAULT_PROC_CORE_RE, _DEFAULT_PROC_FALLBACK_RE = _compile_process_regex(DEFAULT_VT_PREFIXES)


def _parse_rc_alias_target(val: str) -> tuple[str | None, str | None, bool]:
    """Parse a custom alias target like `'cworst'`, `'rcworst_T'`, `'cworst_CCworst_T'`, or `'CCworst'`."""
    s = str(val or '').strip()
    if not s:
        return None, None, False
    toks = [t for t in re.split(r'[_\-.]+', s) if t]
    base: str | None = None
    cc: str | None = None
    is_t = False
    for tok in toks:
        low = tok.lower()
        if low in RC_BASE_MAP:
            b, t_flag = RC_BASE_MAP[low]
            base = b
            is_t = is_t or t_flag
        elif low in RC_TYPICAL_LOW_PRIORITY:
            base = 'typical'
        elif low in CC_AXIS_MAP:
            c, t_flag = CC_AXIS_MAP[low]
            cc = c
            is_t = is_t or t_flag
        elif low == 't':
            is_t = True
    if base is None and cc is None:
        base = s
    return base, cc, is_t


def parse_rc_from_filename(
    filename: str,
    *,
    has_pvt: bool = True,
    custom_rules: dict | None = None,
) -> RCInfo:
    """Parse 3 orthogonal RC Corner dimensions via exact whole-token dictionary lookup & context anchoring.

    - Splits filename stem by `_`, `-`, and `.` after stripping `.lib(.gz)` / `.db(.gz)`.
    - Exact token lookup prevents substring false matches (`rcworst` never matches `cworst`).
    - Standalone `T`/`t` is recognized ONLY when immediately following an RC or CC token.
    - Low-priority `typical`/`typ` is only enabled when `has_pvt=True` and `enable_typical_rc` is true.
    - Never fabricates missing `cc_axis` or `temp_scaled`; optional `rc_semantic_map` in global config
      may explicitly map tokens if a team desires business-level remapping.
    """
    cr = custom_rules if isinstance(custom_rules, dict) else {}
    enable_typical = bool(cr.get('enable_typical_rc', True))

    # Build effective token maps merging built-ins + workspace global config aliases
    base_map = dict(RC_BASE_MAP)
    cc_map = dict(CC_AXIS_MAP)
    multi_tok_aliases: dict[tuple[str, ...], tuple[str | None, str | None, bool]] = {}
    for k, v in (cr.get('rc_base_aliases') or {}).items():
        kl = str(k or '').strip().lower()
        b, _, t_flag = _parse_rc_alias_target(str(v or ''))
        if kl and b:
            ktoks = tuple(t for t in re.split(r'[_\-.]+', kl) if t)
            if len(ktoks) > 1:
                multi_tok_aliases[ktoks] = (b, None, t_flag)
            elif len(ktoks) == 1:
                base_map[ktoks[0]] = (b, t_flag)
    for k, v in (cr.get('cc_axis_aliases') or {}).items():
        kl = str(k or '').strip().lower()
        _, c, t_flag = _parse_rc_alias_target(str(v or ''))
        if kl and c:
            ktoks = tuple(t for t in re.split(r'[_\-.]+', kl) if t)
            if len(ktoks) > 1:
                multi_tok_aliases[ktoks] = (None, c, t_flag)
            elif len(ktoks) == 1:
                cc_map[ktoks[0]] = (c, t_flag)
    # Legacy/convenience `rc_aliases` (supports single or multi-token keys & composite targets like `cworst_CCworst_T`)
    composite_aliases: dict[str, tuple[str | None, str | None, bool]] = {}
    for k, v in (cr.get('rc_aliases') or {}).items():
        kl = str(k or '').strip().lower()
        if kl and str(v or '').strip():
            parsed_v = _parse_rc_alias_target(str(v))
            ktoks = tuple(t for t in re.split(r'[_\-.]+', kl) if t)
            if len(ktoks) > 1:
                multi_tok_aliases[ktoks] = parsed_v
            elif len(ktoks) == 1:
                composite_aliases[ktoks[0]] = parsed_v
    max_multi_len = max((len(k) for k in multi_tok_aliases), default=0)

    stem = _strip_timing_ext(filename)
    tokens = [t for t in re.split(r'[_\-.]+', stem) if t]
    low_tokens = [t.lower() for t in tokens]

    info = RCInfo()
    raw_parts: list[str] = []
    last_rc_idx = -2

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        low = low_tokens[i]

        # Check multi-token custom aliases (longest exact token span first, e.g. `wc_c1 -> cworst`)
        if max_multi_len > 1:
            matched_span = 0
            for span in range(min(max_multi_len, len(tokens) - i), 1, -1):
                key_tuple = tuple(low_tokens[i:i + span])
                if key_tuple in multi_tok_aliases:
                    b, c, is_t = multi_tok_aliases[key_tuple]
                    if b:
                        if info.rc_base and info.rc_base != b:
                            info.conflict = True
                        info.rc_base = b
                    if c:
                        if info.cc_axis and info.cc_axis != c:
                            info.conflict = True
                        info.cc_axis = c
                    info.temp_scaled = info.temp_scaled or is_t
                    raw_parts.extend(tokens[i:i + span])
                    last_rc_idx = i + span - 1
                    matched_span = span
                    break
            if matched_span:
                i += matched_span
                continue

        if low in base_map:
            base, is_t = base_map[low]
            if info.rc_base and info.rc_base != base:
                info.conflict = True
            info.rc_base = base
            info.temp_scaled = info.temp_scaled or is_t
            raw_parts.append(tok)
            last_rc_idx = i
            i += 1
            continue

        if low in cc_map:
            cc, is_t = cc_map[low]
            if info.cc_axis and info.cc_axis != cc:
                info.conflict = True
            info.cc_axis = cc
            info.temp_scaled = info.temp_scaled or is_t
            raw_parts.append(tok)
            last_rc_idx = i
            i += 1
            continue

        # Handle glued temperature on RC base (e.g. `cworst0c`, `cbest0c`, `rcworst125c`)
        m_gt = _RC_GLUED_TEMP_RE.match(low)
        if m_gt:
            core = m_gt.group(1).lower()
            base, is_t = base_map[core]
            if info.rc_base and info.rc_base != base:
                info.conflict = True
            info.rc_base = base
            info.temp_scaled = info.temp_scaled or is_t
            raw_parts.append(tok)
            last_rc_idx = i
            i += 1
            continue

        if low in composite_aliases:
            b, c, is_t = composite_aliases[low]
            if b:
                if info.rc_base and info.rc_base != b:
                    info.conflict = True
                info.rc_base = b
            if c:
                if info.cc_axis and info.cc_axis != c:
                    info.conflict = True
                info.cc_axis = c
            info.temp_scaled = info.temp_scaled or is_t
            raw_parts.append(tok)
            last_rc_idx = i
            i += 1
            continue

        # Low-priority `typical` / `typ` only when PVT was already extracted and no primary RC hit yet
        if enable_typical and has_pvt and low in RC_TYPICAL_LOW_PRIORITY and not info.rc_base:
            base, is_t = RC_TYPICAL_LOW_PRIORITY[low]
            info.rc_base = base
            info.temp_scaled = info.temp_scaled or is_t
            raw_parts.append(tok)
            last_rc_idx = i
            i += 1
            continue

        # Standalone "T"/"t" ONLY immediately after an RC or CC token
        if low == 't' and i == last_rc_idx + 1:
            info.temp_scaled = True
            raw_parts.append(tok)
            last_rc_idx = i
        i += 1

    if raw_parts:
        info.rc_raw = '_'.join(raw_parts)

    # Optional configurable business-level semantic remapping (never hardcoded in parser!)
    sem_map = cr.get('rc_semantic_map')
    if isinstance(sem_map, dict) and info.rc_raw:
        rule = sem_map.get(info.rc_raw) or sem_map.get(info.rc_raw.lower())
        if isinstance(rule, dict):
            if rule.get('rc_base'):
                info.rc_base = str(rule['rc_base']).strip()
            if 'cc_axis' in rule:
                info.cc_axis = str(rule['cc_axis']).strip() or None if rule['cc_axis'] is not None else None
            if 'temp_scaled' in rule and rule['temp_scaled'] is not None:
                info.temp_scaled = bool(rule['temp_scaled'])

    return info


def _extract_temperature(stem_low: str, full_low: str) -> tuple[int | None, str]:
    # Tier 1: temperature glued or immediately adjacent to a voltage token (highest precision)
    for hay in (stem_low, full_low):
        m_vneg = _TEMP_AFTER_V_NEG_RE.search(hay)
        if m_vneg:
            num = int(m_vneg.group(1))
            if 0 < num <= 85:
                return -num, f'-{num}C'
        m_vnoc = _TEMP_AFTER_V_NEG_NOC_RE.search(hay)
        if m_vnoc:
            num = int(m_vnoc.group(1))
            if 10 <= num <= 65:
                return -num, f'-{num}C'
        m_vpos = _TEMP_AFTER_V_POS_RE.search(hay)
        if m_vpos:
            num = int(m_vpos.group(1))
            if 0 <= num <= 175:
                return num, f'{num}C'

    # Tier 2: explicit negative (`m40c`/`n40c`/`-40c`) or explicit `p` positive (`p125c`)
    for hay in (stem_low, full_low):
        m_neg = _TEMP_NEG_RE.search(hay)
        if m_neg:
            num = int(m_neg.group(1))
            if 0 < num <= 85:
                return -num, f'-{num}C'
        m_ppos = _TEMP_PPOS_RE.search(hay)
        if m_ppos:
            num = int(m_ppos.group(1))
            if 0 <= num <= 175:
                return num, f'{num}C'

    # Tier 3: standalone `<N>c`, preferring common IC corner temperatures near the tail
    # and guarding against channel/core counts like `4c`, `8c`, `16c`.
    for hay in (stem_low, full_low):
        nums = [int(m.group(1)) for m in _TEMP_POS_RE.finditer(hay)]
        valid = [n for n in nums if 0 <= n <= 175]
        if not valid:
            continue
        common = [n for n in valid if n in _COMMON_IC_TEMPS]
        if common:
            pick = common[-1]
            return pick, f'{pick}C'
        safe = [n for n in valid if n == 0 or n >= 20]
        if safe:
            pick = safe[-1]
            return pick, f'{pick}C'

    return None, '未识别'


def _apply_alias_map(stem_low: str, full_low: str, aliases: dict[str, str] | None) -> str | None:
    if not isinstance(aliases, dict) or not aliases:
        return None
    pairs = sorted(
        ((str(k).strip().casefold(), str(v).strip()) for k, v in aliases.items() if str(k).strip() and str(v).strip()),
        key=lambda kv: -len(kv[0]),
    )
    for hay in (stem_low, full_low):
        for pat, target in pairs:
            rx = re.compile(rf'(?:^|[^a-z0-9]){re.escape(pat)}(?=$|[^a-z0-9])', re.IGNORECASE)
            if rx.search(hay) or pat in hay:
                return target
    return None


def parse_pvt_from_path(rel_path: str, *, view: str = 'LIBERTY', custom_rules: dict | None = None) -> dict:
    """Extract Process, Voltage(s), Temperature, 3-axis RC Corner, timing model tags, and directory context."""
    norm = str(rel_path or '').replace('\\', '/')
    stem = _strip_timing_ext(norm, view)
    stem_low = stem.casefold()
    full_low = norm.casefold()
    cr = custom_rules if isinstance(custom_rules, dict) else {}

    # 1. Process (explicit user aliases first, then core explicit process tokens with VT-prefix stripping, then fallback words)
    custom_vt = cr.get('vt_prefixes')
    if custom_vt is not None:
        proc_core_rx, proc_fb_rx = _compile_process_regex(custom_vt)
    else:
        proc_core_rx, proc_fb_rx = _DEFAULT_PROC_CORE_RE, _DEFAULT_PROC_FALLBACK_RE

    proc = '未识别'
    proc_from_fallback = False
    if cr.get('process_aliases'):
        alias_p = _apply_alias_map(stem_low, full_low, cr.get('process_aliases'))
        if alias_p:
            proc = alias_p.upper()
    if proc == '未识别':
        m_proc = proc_core_rx.search(stem_low) or proc_core_rx.search(full_low)
        if m_proc is None:
            m_proc = proc_fb_rx.search(stem_low) or proc_fb_rx.search(full_low)
            if m_proc is not None:
                proc_from_fallback = True
        if m_proc:
            raw_p = m_proc.group(1).casefold()
            proc = _PROCESS_NORM.get(raw_p, raw_p.upper())

    # 2. Voltage(s) (Tier 1 explicit-v first; Tier 2 fallback only if Tier 1 finds nothing)
    voltages: list[str] = []

    def _collect_voltages(text: str):
        hits: list[tuple[int, str]] = []
        used_spans: list[tuple[int, int]] = []

        def _overlaps(s: int, e: int) -> bool:
            return any(not (e <= us or s >= ue) for us, ue in used_spans)

        for rx in (_VOLT_P_RE, _VOLT_DOT_RE):
            for m in rx.finditer(text):
                s, e = m.span(0)
                if _overlaps(s, e):
                    continue
                used_spans.append((s, e))
                hits.append((m.start(1), _format_voltage(m.group(1), m.group(2))))
        for m in _VOLT_MV_RE.finditer(text):
            mv = int(m.group(1))
            if not (200 <= mv <= 5500):
                continue
            s, e = m.span(0)
            if _overlaps(s, e):
                continue
            used_spans.append((s, e))
            hits.append((m.start(1), _format_voltage_float(mv / 1000.0)))
        for m in _VOLT_INFIX_RE.finditer(text):
            s, e = m.start(1), m.end(2)
            if _overlaps(s, e):
                continue
            used_spans.append((s, e))
            hits.append((m.start(1), _format_voltage(m.group(1), m.group(2))))
        for m in _VOLT_INT_RE.finditer(text):
            s, e = m.start(1), m.end(1) + 1
            if _overlaps(s, e):
                continue
            used_spans.append((s, e))
            hits.append((m.start(1), f'{m.group(1)}V'))
        for rx in (_VOLT_VP_RE, _VOLT_V3_RE):
            for m in rx.finditer(text):
                if rx is _VOLT_VP_RE and m.group(1) != '0' and m.group(2) in ('0', '00'):
                    # Guard release version tags like `lib_v1p0`, unless immediately followed by an explicit temp token (`ss_v1p0_125c`)
                    tail = text[m.end(2):m.end(2) + 8]
                    if not re.match(r'^(?:_|-)?(?:m|n|p|minus|-)?\d{1,3}c(?=$|[^a-z0-9])', tail, re.IGNORECASE):
                        continue
                s, e = m.start(1) - 1, m.end(2)
                if _overlaps(s, e):
                    continue
                used_spans.append((s, e))
                hits.append((m.start(1), _format_voltage(m.group(1), m.group(2))))
        if not hits:
            for m in _VOLT_BARE_TEMP_RE.finditer(text):
                s, e = m.start(1), m.end(2)
                if _overlaps(s, e):
                    continue
                used_spans.append((s, e))
                hits.append((m.start(1), _format_voltage(m.group(1), m.group(2))))
        hits.sort(key=lambda x: x[0])
        for _, v_str in hits:
            if v_str not in voltages:
                voltages.append(v_str)

    _collect_voltages(stem_low)
    if not voltages:
        _collect_voltages(full_low)
    voltage_disp = ' / '.join(voltages) if voltages else '未识别'

    # 3. Temperature (glued-after-voltage first, negative before positive, channel-count guarded)
    temp_val, temp_disp = _extract_temperature(stem_low, full_low)

    # 4. 3-Orthogonal RC Corner (token-based exact lookup; low-priority `typ`/`typical` only when explicit PVT exists)
    has_explicit_pvt = (proc != '未识别' and not proc_from_fallback) and (bool(voltages) or temp_val is not None)
    rc_info = parse_rc_from_filename(Path(norm).name, has_pvt=has_explicit_pvt, custom_rules=cr)
    if rc_info.rc_base is None and rc_info.cc_axis is None and '/' in norm:
        # Check parent directory names (token-based) only if filename itself had no RC token
        dir_rc = parse_rc_from_filename(norm.replace('/', '_'), has_pvt=has_explicit_pvt, custom_rules=cr)
        if dir_rc.rc_base is not None or dir_rc.cc_axis is not None:
            rc_info = dir_rc

    rc_label = rc_info.canonical_label()

    # 5. Timing model / PG tags
    found_models: set[str] = set()
    for m in _MODEL_RE.finditer(full_low):
        tok = m.group(1).upper()
        if tok in ('NON_PG', 'NO_PG'):
            tok = 'NPG'
        found_models.add(tok)
    if 'NPG' in found_models and 'PG' in found_models:
        found_models.discard('PG')
    models = [t for t in _MODEL_TOKENS if t in found_models]

    # 6. Directory context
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
        'rc': rc_label,
        'rc_base': rc_info.rc_base,
        'cc_axis': rc_info.cc_axis,
        'temp_scaled': bool(rc_info.temp_scaled),
        'rc_raw': rc_info.rc_raw,
        'rc_conflict': bool(rc_info.conflict),
        'rc_key': rc_info.unique_key(),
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


def _rc_sort_key(rc_base: str | None, cc_axis: str | None, temp_scaled: bool, rc_label: str) -> tuple:
    return (
        _RC_BASE_ORDER.get(rc_base or '未识别', 50),
        _CC_AXIS_ORDER.get(cc_axis or '未标注', 50),
        1 if temp_scaled else 0,
        rc_label,
    )


def build_pvt_inventory(members, *, custom_rules: dict | None = None, facts: dict | None = None) -> dict:
    """Build a structured, filterable PVT & 3-axis RC Corner inventory from effective members."""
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
                'rc_count': 0,
                'rc_base_count': 0,
                'cc_axis_count': 0,
                'temp_scaled_count': 0,
                'context_count': 0,
            },
            'facets': {
                'processes': [],
                'voltages': [],
                'temperatures': [],
                'rc_bases': [],
                'cc_axes': [],
                'temp_scaled': [],
                'rcs': [],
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
        parsed = parse_pvt_from_path(path, view=view, custom_rules=custom_rules)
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
                'rc': parsed['rc'],
                'rc_base': parsed['rc_base'],
                'cc_axis': parsed['cc_axis'],
                'temp_scaled': parsed['temp_scaled'],
                'rc_raw': parsed['rc_raw'],
                'rc_conflict': parsed['rc_conflict'],
                'models': list(parsed['models']),
                'context': parsed['context'],
                'lib_paths': [],
                'db_paths': [],
                'version': entry['version'],
            }
            buckets[key] = row
        else:
            if row.get('rc') == '未识别' and parsed['rc'] != '未识别':
                row['rc'] = parsed['rc']
                row['rc_base'] = parsed['rc_base']
                row['cc_axis'] = parsed['cc_axis']
                row['temp_scaled'] = parsed['temp_scaled']
                row['rc_raw'] = parsed['rc_raw']
                row['rc_conflict'] = parsed['rc_conflict']
            for m in parsed['models']:
                if m not in row['models']:
                    row['models'].append(m)
            if not row['version'] and entry['version']:
                row['version'] = entry['version']
        if view == 'LIBERTY':
            if path not in row['lib_paths']:
                row['lib_paths'].append(path)
            if facts and (row['voltage'] == '未识别' or row['temperature'] == '未识别'):
                f_entry = facts.get(('LIBERTY', path))
                f_doc = f_entry[1] if isinstance(f_entry, tuple) and len(f_entry) >= 2 else f_entry
                lib_pvt = extract_liberty_fact_pvt(f_doc)
                if row['voltage'] == '未识别' and lib_pvt['voltages']:
                    row['voltages'] = list(lib_pvt['voltages'])
                    row['voltage'] = ' / '.join(lib_pvt['voltages'])
                    row['pvt_source'] = 'LIBERTY_HEADER'
                if row['temperature'] == '未识别' and lib_pvt['temperature']:
                    row['temperature'] = lib_pvt['temperature']
                    row['temp_val'] = lib_pvt['temp_val']
                    row['pvt_source'] = 'LIBERTY_HEADER'
        else:
            if path not in row['db_paths']:
                row['db_paths'].append(path)

    rows = []
    proc_cnt: Counter = Counter()
    volt_cnt: Counter = Counter()
    temp_cnt: Counter = Counter()
    rc_base_cnt: Counter = Counter()
    cc_axis_cnt: Counter = Counter()
    t_scale_cnt: Counter = Counter()
    rc_cnt: Counter = Counter()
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
        rc_base_cnt[row['rc_base'] or '未识别'] += 1
        cc_axis_cnt[row['cc_axis'] or '未标注'] += 1
        t_scale_cnt['T' if row['temp_scaled'] else 'NON_T'] += 1
        rc_cnt[row['rc']] += 1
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
            _rc_sort_key(r['rc_base'], r['cc_axis'], r['temp_scaled'], r['rc']),
            r['context'],
            r['stem'].casefold(),
        )
    )

    def _facet_list(counter: Counter, sort_fn):
        return [{'value': k, 'count': counter[k]} for k in sorted(counter, key=sort_fn)]

    temp_map = {r['temperature']: r['temp_val'] for r in rows}
    rc_meta_map = {r['rc']: (r['rc_base'], r['cc_axis'], r['temp_scaled']) for r in rows}
    known_procs = [k for k in proc_cnt if k != '未识别']
    known_volts = [k for k in volt_cnt if k != '未识别']
    known_temps = [k for k in temp_cnt if k != '未识别']
    known_rcs = [k for k in rc_cnt if k != '未识别']
    known_rc_bases = [k for k in rc_base_cnt if k != '未识别']
    known_cc_axes = [k for k in cc_axis_cnt if k != '未标注']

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
            'rc_count': len(known_rcs),
            'rc_base_count': len(known_rc_bases),
            'cc_axis_count': len(known_cc_axes),
            'temp_scaled_count': int(t_scale_cnt.get('T', 0)),
            'context_count': len(ctx_cnt),
        },
        'facets': {
            'processes': _facet_list(proc_cnt, lambda k: (_PROCESS_ORDER.get(k, 50), k)),
            'voltages': _facet_list(volt_cnt, _voltage_sort_key),
            'temperatures': _facet_list(temp_cnt, lambda k: _temp_sort_key(temp_map.get(k))),
            'rc_bases': _facet_list(rc_base_cnt, lambda k: (_RC_BASE_ORDER.get(k, 50), k)),
            'cc_axes': _facet_list(cc_axis_cnt, lambda k: (_CC_AXIS_ORDER.get(k, 50), k)),
            'temp_scaled': [
                {'value': 'T', 'label': 'T 版', 'count': int(t_scale_cnt.get('T', 0))},
                {'value': 'NON_T', 'label': '非 T 版', 'count': int(t_scale_cnt.get('NON_T', 0))},
            ],
            'rcs': _facet_list(rc_cnt, lambda k: _rc_sort_key(*rc_meta_map.get(k, (None, None, False)), k)),
            'models': _facet_list(model_cnt, lambda k: (_MODEL_TOKENS.index(k) if k in _MODEL_TOKENS else 99, k)),
            'contexts': _facet_list(ctx_cnt, lambda k: (1 if k == '根目录' else 0, k)),
            'pair_statuses': pair_cnt,
        },
        'rows': rows,
    }
