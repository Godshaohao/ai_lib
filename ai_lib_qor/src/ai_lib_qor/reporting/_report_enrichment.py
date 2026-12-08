"""Shared reporting-layer enrichment helpers (strictly Layer 5; zero agent/flask imports).

Provides:
- Pure read-only reader for permanent `log/review_notes.jsonl` (avoiding upward imports to `agent/`).
- Delivery delta classifier (`INCREMENTAL` / `FULL` / `STATIC`) for designer-focused review briefs.
- Root-cause deduplication with current-delta vs carried-over tagging and designer Waiver support.
- Manifest-level PVT + RC Corner inventory builder with custom vendor alias rules.
- Lightweight zero-RAW-scan README / release-notes digest for offline HTML and Excel overview.
- Unified Chinese status labels for offline HTML & Excel.
"""
from __future__ import annotations

from collections import OrderedDict
import fnmatch
import json
from pathlib import Path
import re

from ai_lib_qor.checks.plugins.pvt_inventory import build_pvt_inventory


_CORNER_NOISE_RE = re.compile(
    r'(?:ssgnp|ffgnp|ttgnp|sspg|ffpg|ssg|ffg|ttg|ss|ff|tt|sf|fs)[_-]?'
    r'(?:\d(?:p|\.)\d{1,3}v)?[_-]?(?:m|n|p)?\d{1,3}c',
    re.IGNORECASE,
)
_DOC_TEXT_EXTS = frozenset({'.txt', '.md', '.markdown', '.rst', '.readme', '.note', '.notes', '.release_notes', '.errata', '.log'})
_DOC_NAME_HINTS = ('readme', 'release_note', 'release-note', 'releasenote', 'changelog', 'errata', 'known_issue', 'datasheet', 'guide')
_README_HINTS = ('readme', 'release_note', 'release-note', 'releasenote', 'changelog', 'errata')


def check_status_zh(status: str) -> tuple[str, str]:
    """Return `(chinese_label, css_class)` for a check rule status."""
    s = str(status or '').upper()
    if s == 'PASS':
        return '通过', 'tag-new'
    if s == 'FAIL':
        return '失败', 'tag-failed'
    if s == 'INCONCLUSIVE':
        return '无法判定', 'tag-partial'
    if s == 'NOT_EXECUTED':
        return '未执行', 'tag-inherited'
    return s or '未知', 'tag-inherited'


def parse_status_zh(status: str) -> tuple[str, str]:
    """Return `(chinese_label, css_class)` for a file parse status."""
    s = str(status or '').upper()
    if s == 'PARSED':
        return '已解析', 'tag-accent'
    if s == 'PARTIAL':
        return '部分解析', 'tag-partial'
    if s == 'FAILED':
        return '解析失败', 'tag-failed'
    if s == 'NOT_CHECKED':
        return '未检查', 'tag-inherited'
    return s or '未知', 'tag-inherited'


def read_review_notes_for_report(
    folder: Path | str,
    *,
    revision: str | None = None,
    check_name: str | None = None,
    business_ip: str | None = None,
    limit: int = 50,
) -> list[dict]:
    """Pure stdlib reader for `<library>/log/review_notes.jsonl` (rejects symlinks; newest first)."""
    root = Path(folder)
    log_dir = root / 'log'
    if log_dir.is_symlink() or not log_dir.is_dir():
        return []
    path = log_dir / 'review_notes.jsonl'
    if path.is_symlink() or not path.is_file():
        return []
    rev_f = str(revision or '').strip()
    chk_f = str(check_name or '').strip()
    ip_f = str(business_ip or '').strip()
    rows: list[dict] = []
    try:
        with path.open('r', encoding='utf-8') as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if rev_f and str(obj.get('revision') or '').strip() != rev_f:
                    continue
                if chk_f and str(obj.get('check_name') or '').strip() not in ('', chk_f):
                    continue
                if ip_f and str(obj.get('business_ip') or '').strip() not in ('', ip_f):
                    continue
                rows.append(obj)
    except OSError:
        return []
    rows.sort(key=lambda r: str(r.get('saved_at') or r.get('created_at') or ''), reverse=True)
    return rows[: max(1, int(limit))]


def build_delivery_delta_summary(file_rows: list[dict] | None, report: dict) -> dict:
    """Classify this revision's delivery form (`INCREMENTAL`, `FULL`, `STATIC`) for designers."""
    baseline = report.get('baseline')
    rows = list(file_rows or ())
    if not baseline:
        return {
            'mode': 'STATIC',
            'mode_zh': '单版/首版核查',
            'headline': f'首版/无基线核查（共 {len(rows)} 项成员）',
            'added': len(rows),
            'updated': 0,
            'removed': 0,
            'inherited': 0,
            'changed_count': len(rows),
            'changed_views': sorted({str(r.get('view') or '') for r in rows if r.get('view')}),
            'changed_paths': set(),
        }
    added = sum(1 for r in rows if r.get('source_status') == 'NEW')
    updated = sum(1 for r in rows if r.get('source_status') == 'UPDATED')
    removed = sum(1 for r in rows if r.get('source_status') == 'REMOVED')
    inherited = sum(1 for r in rows if r.get('source_status') == 'INHERITED')
    changed_rows = [r for r in rows if r.get('source_status') in ('NEW', 'UPDATED', 'REMOVED')]
    changed_views = sorted({str(r.get('view') or '') for r in changed_rows if r.get('view')})
    changed_paths = {str(r.get('path') or '') for r in changed_rows if r.get('path')}
    changed_count = added + updated + removed

    if inherited > 0 and changed_count > 0:
        mode = 'INCREMENTAL'
        mode_zh = '增量交付'
        v_txt = '、'.join(changed_views) if changed_views else '无'
        headline = f'增量交付：本版变动 {changed_count} 项（新增 {added} / 更新 {updated} / 移除 {removed}），沿用上版 {inherited} 项 · 涉及视图：{v_txt}'
    elif changed_count == 0:
        mode = 'NO_DELTA'
        mode_zh = '来源无变动'
        headline = f'来源无变动：全部 {inherited} 项均沿用基线 {baseline}'
    else:
        mode = 'FULL'
        mode_zh = '全量更新'
        v_txt = '、'.join(changed_views) if changed_views else '无'
        headline = f'全量更新：共变动 {changed_count} 项（新增 {added} / 更新 {updated} / 移除 {removed}）· 涉及视图：{v_txt}'

    return {
        'mode': mode,
        'mode_zh': mode_zh,
        'headline': headline,
        'added': added,
        'updated': updated,
        'removed': removed,
        'inherited': inherited,
        'changed_count': changed_count,
        'changed_views': changed_views,
        'changed_paths': changed_paths,
    }


def _normalize_detail_sig(detail: str) -> str:
    txt = str(detail or '').strip()
    txt = _CORNER_NOISE_RE.sub('<PVT>', txt)
    txt = re.sub(r'\s+', ' ', txt)
    return txt[:120]


def _match_waiver(
    cid: str,
    obj_name: str,
    category: str,
    waivers: list[dict] | None,
    *,
    detail: str = '',
) -> dict | None:
    obj_norm = obj_name.casefold().replace('.', '/')
    det_norm = str(detail or '').casefold().replace('.', '/')
    for w in waivers or ():
        if not isinstance(w, dict):
            continue
        w_cid = str(w.get('check_id') or '').strip()
        w_obj = str(w.get('object_name') or '').strip()
        w_cat = str(w.get('category') or '').strip()
        if w_cid != '*' and w_cid != cid:
            continue
        if w_cat and w_cat != '*' and w_cat.casefold() != category.casefold():
            continue
        w_norm = w_obj.casefold().replace('.', '/')
        if w_obj == '*' or fnmatch.fnmatch(obj_norm, w_norm):
            return w
        # Also match rule-level summary alerts where object_name is '—' and pin/object appears in detail text
        if obj_name in ('', '—') and w_norm and w_norm in det_norm:
            return w
    return None


def build_root_cause_summary(
    checks: list[dict] | None,
    *,
    changed_paths: set[str] | list[str] | None = None,
    waivers: list[dict] | None = None,
) -> list[dict]:
    """Deduplicate repeated multi-corner / multi-file non-PASS findings with delta & waiver tags."""
    chg_set = {str(p) for p in (changed_paths or ()) if p} if changed_paths is not None else None
    buckets: OrderedDict[tuple[str, str, str, str], dict] = OrderedDict()
    for c in checks or ():
        res = str(c.get('result') or c.get('status') or 'INCONCLUSIVE').upper()
        if res == 'PASS':
            continue
        cid = str(c.get('check_id') or '')
        scope_files = [str(x) for x in (c.get('scope_file_keys') or ()) if x]
        findings = c.get('findings') or []
        if findings:
            for f in findings:
                if not isinstance(f, dict):
                    continue
                dtype = str(f.get('diff_type') or f.get('kind') or 'FINDING').strip()
                obj_name = str(f.get('object_name') or f.get('object') or '').strip()
                detail = str(f.get('detail') or c.get('detail') or '').strip()
                sig = obj_name or _normalize_detail_sig(detail)
                key = (cid, res, dtype, sig)
                row = buckets.get(key)
                if row is None:
                    row = {
                        'check_id': cid,
                        'result': res,
                        'category': dtype,
                        'object_name': obj_name or '—',
                        'occurrences': 0,
                        'affected_files': set(),
                        'sample_detail': detail,
                    }
                    buckets[key] = row
                row['occurrences'] += 1
                f_path = str(f.get('path') or f.get('file') or '').strip()
                if f_path:
                    row['affected_files'].add(f_path)
                for sf in scope_files:
                    row['affected_files'].add(sf)
        else:
            detail = str(c.get('detail') or c.get('message') or c.get('summary') or '').strip()
            sig = _normalize_detail_sig(detail)
            key = (cid, res, 'RULE', sig)
            row = buckets.get(key)
            if row is None:
                row = {
                    'check_id': cid,
                    'result': res,
                    'category': '规则结论',
                    'object_name': '—',
                    'occurrences': 0,
                    'affected_files': set(),
                    'sample_detail': detail,
                }
                buckets[key] = row
            row['occurrences'] += 1
            for sf in scope_files:
                row['affected_files'].add(sf)

    sev_rank = {'FAIL': 0, 'INCONCLUSIVE': 1, 'NOT_EXECUTED': 2}
    scope_rank = {'CURRENT_DELTA': 0, 'STATIC': 1, 'CARRIED_OVER': 2}
    out = []
    for row in buckets.values():
        files_sorted = sorted(row['affected_files'])
        zh, cls = check_status_zh(row['result'])
        if chg_set is None:
            d_scope, d_zh = 'STATIC', '本版'
        elif not files_sorted or any(p in chg_set for p in files_sorted):
            d_scope, d_zh = 'CURRENT_DELTA', '本版变动'
        else:
            d_scope, d_zh = 'CARRIED_OVER', '存量沿用'

        w_hit = _match_waiver(
            row['check_id'],
            row['object_name'],
            row['category'],
            waivers,
            detail=row['sample_detail'],
        )
        out.append({
            'check_id': row['check_id'],
            'result': row['result'],
            'result_zh': '设计已确认' if w_hit else zh,
            'result_cls': 'tag-inherited' if w_hit else cls,
            'category': row['category'],
            'object_name': row['object_name'],
            'occurrences': row['occurrences'],
            'affected_files_count': len(files_sorted),
            'sample_files': files_sorted[:3],
            'sample_detail': row['sample_detail'],
            'delta_scope': d_scope,
            'delta_scope_zh': d_zh,
            'waived': bool(w_hit),
            'waived_reason': str(w_hit.get('reason') or '') if w_hit else '',
            'waived_by': str(w_hit.get('confirmed_by') or '') if w_hit else '',
        })
    out.sort(key=lambda r: (
        1 if r['waived'] else 0,
        scope_rank.get(r['delta_scope'], 1),
        sev_rank.get(r['result'], 9),
        -r['occurrences'],
        -r['affected_files_count'],
        r['check_id'],
        r['object_name'],
    ))
    return out


def build_pvt_inventory_for_report(
    report: dict,
    index: dict | None = None,
    *,
    custom_rules: dict | None = None,
) -> dict:
    """Build manifest-level PVT + RC Corner inventory for a CheckResult (zero disk scanning)."""
    rev = report.get('revision')
    members: list[dict] = []
    if isinstance(index, dict) and isinstance(index.get('views'), dict) and rev:
        for view, group in index['views'].items():
            if str(view).upper() not in ('LIBERTY', 'DB'):
                continue
            for path, row in (group or {}).items():
                for entry in row.get('effective') or ():
                    if entry.get('revision') == rev:
                        members.append({'view': view, 'path': path, 'version': entry.get('version') or ''})
                        break
    if not members:
        for f in report.get('files') or ():
            v = str(f.get('view') or '').upper()
            p = str(f.get('path') or '')
            if v in ('LIBERTY', 'DB') and p:
                members.append({'view': v, 'path': p, 'version': f.get('version') or ''})
    return build_pvt_inventory(members, custom_rules=custom_rules)


def extract_readme_digest_for_report(index: dict | None, revision: str | None) -> dict:
    """Zero-RAW-scan discovery of delivered docs (`README`/`Release Notes`/`.pdf`/`.txt`) + brief README excerpt."""
    if not isinstance(index, dict) or not isinstance(index.get('views'), dict) or not revision:
        return {'total_docs': 0, 'docs': [], 'readme_path': '', 'readme_excerpt': ''}

    docs: list[dict] = []
    for view, group in index['views'].items():
        if str(view).upper() not in ('DOC', 'OTHER'):
            continue
        for rel_path, row in (group or {}).items():
            p = Path(str(rel_path).replace('\\', '/'))
            ext = p.suffix.lower()
            nlow = p.name.lower()
            if ext == '.pdf':
                kind = 'PDF'
            elif ext in _DOC_TEXT_EXTS or (not ext and any(h in nlow for h in _DOC_NAME_HINTS)):
                kind = 'TEXT'
            else:
                continue
            for entry in row.get('effective') or ():
                if entry.get('revision') == revision:
                    is_rm = any(h in nlow for h in _README_HINTS)
                    docs.append({
                        'relative_path': rel_path,
                        'kind': kind,
                        'version': str(entry.get('version') or ''),
                        'abs_path': str(entry.get('path') or ''),
                        'is_readme': is_rm,
                    })
                    break

    docs.sort(key=lambda d: (0 if (d['is_readme'] and d['kind'] == 'TEXT') else (1 if d['is_readme'] else 2), d['relative_path'].casefold()))
    readme_path = ''
    readme_excerpt = ''
    for d in docs:
        if d['kind'] != 'TEXT' or not d['abs_path']:
            continue
        ap = Path(d['abs_path'])
        try:
            if ap.is_file() and ap.stat().st_size <= 2 * 1024 * 1024:
                raw = ap.read_bytes()[:4096]
                for enc in ('utf-8-sig', 'utf-8', 'gb18030', 'latin-1'):
                    try:
                        txt = raw.decode(enc)
                        break
                    except UnicodeDecodeError:
                        txt = ''
                clean = '\n'.join(ln.rstrip() for ln in txt.splitlines() if ln.strip())[:600].strip()
                if clean:
                    readme_path = d['relative_path']
                    readme_excerpt = clean
                    break
        except OSError:
            continue

    return {
        'total_docs': len(docs),
        'docs': [
            {'relative_path': d['relative_path'], 'kind': d['kind'], 'version': d['version']}
            for d in docs[:10]
        ],
        'readme_path': readme_path,
        'readme_excerpt': readme_excerpt,
    }


def _resolve_fact_payload(folder: Path, report: dict, ref: str, hydrated_facts: dict | None, pool_cache: dict):
    """Load one FileFacts payload from hydrated_facts, embedded facts_evidence, or content-addressed pool."""
    if not ref:
        return None
    rname = Path(str(ref)).name
    if isinstance(hydrated_facts, dict):
        hit = hydrated_facts.get(ref) or hydrated_facts.get(rname)
        if isinstance(hit, dict) and isinstance(hit.get('objects'), dict):
            return hit
    facts_ev = report.get('facts_evidence') if isinstance(report.get('facts_evidence'), dict) else {}
    ev = facts_ev.get(ref) or facts_ev.get(rname)
    if isinstance(ev, dict):
        if isinstance(ev.get('objects'), dict):
            return ev
        if ev.get('storage') == 'CONTENT_ADDRESSED_POOL' and isinstance(ev.get('pool_file'), str):
            pool_rel = ev['pool_file']
            if pool_rel not in pool_cache:
                from ai_lib_qor.application.facts_pool import read_pool
                try:
                    pool_cache[pool_rel] = read_pool(folder, pool_rel)
                except (OSError, ValueError):
                    pool_cache[pool_rel] = None
            return pool_cache[pool_rel]
    # Legacy standalone facts file fallback (only inside library folder)
    for cand in (folder / 'log' / rname, folder / rname):
        if cand.is_file() and not cand.is_symlink():
            try:
                obj = json.loads(cand.read_text(encoding='utf-8'))
                if isinstance(obj, dict) and isinstance(obj.get('objects'), dict):
                    return obj
            except (OSError, ValueError):
                pass
    return None


def build_macro_summary_for_check(
    folder: Path | str,
    report: dict,
    *,
    file_rows: list[dict] | None = None,
    pvt_inventory: dict | None = None,
    hydrated_facts: dict | None = None,
    max_lef_files: int = 24,
    max_lib_files: int = 12,
    max_verilog_files: int = 12,
    max_macros: int = 80,
) -> dict:
    """Aggregate bounded Macro physical & interface summary purely from persisted FileFacts (zero RAW scan)."""
    root = Path(folder)
    files = list(report.get('files') or ())
    pool_cache: dict = {}

    lef_files = [f for f in files if isinstance(f, dict) and str(f.get('view') or '').upper() == 'LEF' and f.get('status') == 'PARSED' and f.get('facts')]
    lib_files = [f for f in files if isinstance(f, dict) and str(f.get('view') or '').upper() == 'LIBERTY' and f.get('status') == 'PARSED' and f.get('facts')]
    v_files = [f for f in files if isinstance(f, dict) and str(f.get('view') or '').upper() == 'VERILOG' and f.get('status') == 'PARSED' and f.get('facts')]

    manifest_views = {
        str(r.get('view') or '').upper()
        for r in (file_rows if file_rows is not None else files)
        if isinstance(r, dict) and r.get('view')
    }

    macros: OrderedDict[str, dict] = OrderedDict()

    def _ensure_macro(name: str) -> dict:
        m = macros.get(name)
        if m is None:
            m = {
                'name': name,
                'width_um': None,
                'height_um': None,
                'area_um2': None,
                'sig_in': 0,
                'sig_out': 0,
                'sig_inout': 0,
                'sig_other': 0,
                'sig_total': 0,
                'pg_pins': set(),
                'views': set(),
                'has_lef': False,
                'has_lib': False,
                'has_verilog': False,
                'lef_path': '',
                'fact_ref': None,
                'lib_pin_count': None,
                'lib_internal_count': 0,
            }
            macros[name] = m
        return m

    lef_read = 0
    for finfo in lef_files[:max_lef_files]:
        payload = _resolve_fact_payload(root, report, finfo.get('facts'), hydrated_facts, pool_cache)
        if not isinstance(payload, dict):
            continue
        lef_read += 1
        ref_name = Path(str(finfo.get('facts'))).name
        rel_path = str(finfo.get('path') or '')
        for mac in (payload.get('objects') or {}).get('macros') or ():
            if not isinstance(mac, dict) or not mac.get('name'):
                continue
            row = _ensure_macro(str(mac['name']))
            row['has_lef'] = True
            row['views'].add('LEF')
            if not row['lef_path']:
                row['lef_path'] = rel_path
            if not row['fact_ref']:
                row['fact_ref'] = ref_name
            size = mac.get('size_um')
            if isinstance(size, (list, tuple)) and len(size) == 2 and row['width_um'] is None:
                try:
                    w = round(float(size[0]), 4)
                    h = round(float(size[1]), 4)
                    row['width_um'] = w
                    row['height_um'] = h
                    row['area_um2'] = round(w * h, 4)
                except (TypeError, ValueError):
                    pass
            if row['sig_total'] == 0 and not row['pg_pins']:
                for pin in mac.get('pins') or ():
                    if not isinstance(pin, dict):
                        continue
                    pname = str(pin.get('name') or '')
                    use = str(pin.get('use') or 'SIGNAL').upper()
                    direction = str(pin.get('direction') or '').upper()
                    if use in ('POWER', 'GROUND'):
                        if pname:
                            row['pg_pins'].add(pname)
                    else:
                        row['sig_total'] += 1
                        if direction == 'INPUT':
                            row['sig_in'] += 1
                        elif direction == 'OUTPUT':
                            row['sig_out'] += 1
                        elif direction == 'INOUT':
                            row['sig_inout'] += 1
                        else:
                            row['sig_other'] += 1

    lib_read = 0
    for finfo in lib_files[:max_lib_files]:
        payload = _resolve_fact_payload(root, report, finfo.get('facts'), hydrated_facts, pool_cache)
        if not isinstance(payload, dict):
            continue
        lib_read += 1
        ref_name = Path(str(finfo.get('facts'))).name
        for cell in (payload.get('objects') or {}).get('cells') or ():
            if not isinstance(cell, dict) or not cell.get('name'):
                continue
            cname = str(cell['name'])
            row = _ensure_macro(cname)
            row['has_lib'] = True
            row['views'].add('LIBERTY')
            if not row['fact_ref']:
                row['fact_ref'] = ref_name
            pins = cell.get('pins') or []
            sig_lib_pins = []
            internal_lib_cnt = 0
            for pin in pins:
                if not isinstance(pin, dict):
                    continue
                direction = str(pin.get('direction') or '').strip().upper()
                if direction == 'INTERNAL':
                    internal_lib_cnt += 1
                    continue
                if direction == 'OUTPUT TRISTATE':
                    direction = 'OUTPUT'
                sig_lib_pins.append(direction)
            if row['lib_pin_count'] is None:
                row['lib_pin_count'] = len(sig_lib_pins)
                row['lib_internal_count'] = internal_lib_cnt
            if not row['has_lef'] and row['sig_total'] == 0:
                for direction in sig_lib_pins:
                    row['sig_total'] += 1
                    if direction == 'INPUT':
                        row['sig_in'] += 1
                    elif direction == 'OUTPUT':
                        row['sig_out'] += 1
                    elif direction == 'INOUT':
                        row['sig_inout'] += 1
                    else:
                        row['sig_other'] += 1

    for finfo in v_files[:max_verilog_files]:
        payload = _resolve_fact_payload(root, report, finfo.get('facts'), hydrated_facts, pool_cache)
        if not isinstance(payload, dict):
            continue
        for mod in (payload.get('objects') or {}).get('modules') or ():
            if not isinstance(mod, dict) or not mod.get('name'):
                continue
            mname = str(mod['name'])
            if mname in macros:
                macros[mname]['has_verilog'] = True
                macros[mname]['views'].add('VERILOG')

    all_rows = list(macros.values())
    all_rows.sort(key=lambda r: (0 if r['has_lef'] else 1, -(r['area_um2'] or -1.0), r['name'].casefold()))

    with_lef = sum(1 for r in all_rows if r['width_um'] is not None and r['height_um'] is not None)
    missing_phys = len(all_rows) - with_lef
    total_area = sum(r['area_um2'] for r in all_rows if r['area_um2'] is not None)
    lib_matched_cnt = sum(1 for r in all_rows if r['has_lib'])
    pvt_corners = None
    if isinstance(pvt_inventory, dict):
        ps = pvt_inventory.get('summary') or {}
        if ps.get('total_corners') is not None:
            pvt_corners = int(ps.get('total_corners') or 0)

    out_rows = []
    for r in all_rows[:max_macros]:
        pg_sorted = sorted(r['pg_pins'])
        lib_matched = True if r['has_lib'] else (False if lib_read > 0 else None)
        out_rows.append({
            'name': r['name'],
            'width_um': r['width_um'],
            'height_um': r['height_um'],
            'area_um2': r['area_um2'],
            'sig_total': r['sig_total'],
            'sig_in': r['sig_in'],
            'sig_out': r['sig_out'],
            'sig_inout': r['sig_inout'],
            'sig_other': r['sig_other'],
            'pg_pins': pg_sorted,
            'views': sorted(r['views']),
            'lib_matched': lib_matched,
            'lib_pin_count': r['lib_pin_count'],
            'lib_internal_count': r['lib_internal_count'],
            'lef_path': r['lef_path'],
            'fact_ref': r['fact_ref'],
        })

    return {
        'has_macros': bool(out_rows),
        'summary': {
            'macro_count': len(all_rows),
            'shown_count': len(out_rows),
            'truncated': len(all_rows) > len(out_rows),
            'with_lef_count': with_lef,
            'missing_phys_count': missing_phys,
            'total_area_um2': round(total_area, 4) if with_lef > 0 else None,
            'lib_matched_count': lib_matched_cnt,
            'lef_files_parsed': lef_read,
            'lib_files_parsed': lib_read,
            'manifest_views': sorted(manifest_views),
            'pvt_corner_count': pvt_corners,
        },
        'rows': out_rows,
        'source_note': '聚合自本版已解析 LEF / Liberty / Verilog 缓存，零 RAW 扫描',
    }


def _fmt_change_val(val, *, attr: str = '', unit: str | None = None) -> str:
    """Format object diff values cleanly for chip engineers (e.g. [142.4, 96.8] um -> '142.4 × 96.8 µm')."""
    if attr.upper() == 'PRESENCE':
        if val is True or str(val).lower() == 'true':
            return '存在'
        if val is False or str(val).lower() == 'false':
            return '无'
    if isinstance(val, (list, tuple)):
        if len(val) == 2 and all(isinstance(x, (int, float)) for x in val):
            u_txt = f' {unit}' if unit else ''
            return f'{val[0]} × {val[1]}{u_txt}'
        return ', '.join(str(x) for x in val)
    if val is None or val == '':
        return '—'
    u_txt = f' {unit}' if (unit and str(val) not in ('无', '存在', '缺失', '—')) else ''
    return f'{val}{u_txt}'


def _humanize_attr(obj_type: str, attr: str, old_val, new_val) -> tuple[str, str]:
    """Return `(change_label_zh, tag_cls)` for an object-level content change."""
    a = str(attr or '').upper()
    ot = str(obj_type or '').upper()
    if a == 'SIZE':
        return '尺寸变更 (SIZE)', 'tag-partial'
    if a == 'PRESENCE':
        if new_val is True or str(new_val).lower() == 'true':
            return ('新增引脚' if ot == 'PIN' else '新增对象'), 'tag-new'
        return ('移除引脚' if ot == 'PIN' else '移除对象'), 'tag-failed'
    if a == 'DIRECTION':
        return '引脚方向变更', 'tag-failed'
    if a == 'USE':
        return '引脚用途变更', 'tag-partial'
    if a == 'CELL_ADDED':
        return '新增 Cell', 'tag-new'
    if a == 'CELL_REMOVED':
        return '移除 Cell', 'tag-failed'
    if a == 'PIN_ADDED':
        return '新增引脚', 'tag-new'
    if a == 'PIN_REMOVED':
        return '移除引脚', 'tag-failed'
    if a == 'PIN_DIRECTION_CHANGED':
        return '引脚方向变更', 'tag-failed'
    if a == 'CORNER_ADDED':
        return '新增 Corner', 'tag-new'
    if a == 'CORNER_REMOVED':
        return '移除 Corner', 'tag-failed'
    if a == 'PAIRING_REGRESSED':
        return 'LIB/DB 配对退化', 'tag-failed'
    if a == 'PAIRING_IMPROVED':
        return 'LIB/DB 配对补齐', 'tag-new'
    return attr or '属性变更', 'tag-updated'


def build_version_change_brief(
    report: dict,
    *,
    file_rows: list[dict] | None = None,
    checks: list[dict] | None = None,
    source_version: str = '',
    max_content_rows: int = 30,
    max_compared_rows: int = 24,
) -> dict:
    """Build a unified, designer-first answer to the 3 core questions for any CheckResult:

    1. What changed in this version (new / updated / removed files vs inherited)?
    2. Which previous files were compared against (`baseline_version -> version`, diff vs identical)?
    3. What exact content inside files changed (Macro SIZE, Pin add/remove/direction, Liberty Cell/Pin, PVT/RC Corner)?

    Zero RAW disk scanning and zero `read_pool` calls; strictly aggregates saved CheckResult fields.
    """
    rows = list(file_rows or ())
    baseline = report.get('baseline')
    has_baseline = bool(baseline)
    src_ver = str(source_version or '').strip()

    # Map (view, path) -> file_row metadata (compare links, target/baseline version, source status)
    row_by_key: dict[tuple[str, str], dict] = {}
    for r in rows:
        vk = str(r.get('view') or '').upper()
        pk = str(r.get('path') or '')
        if vk and pk:
            row_by_key[(vk, pk)] = r

    # Identify files actually delivered in THIS raw package (when source_version is known)
    if src_ver:
        this_drop_rows = [r for r in rows if str(r.get('target_version') or '') == src_ver and r.get('source_status') != 'REMOVED']
    else:
        this_drop_rows = [r for r in rows if r.get('source_status') in ('NEW', 'UPDATED')]
    removed_rows = [r for r in rows if r.get('source_status') == 'REMOVED']
    inherited_count = max(0, len(rows) - len(this_drop_rows) - len(removed_rows))
    this_drop_keys = {(str(r.get('view') or '').upper(), str(r.get('path') or '')) for r in this_drop_rows}

    # 1) Collect unified object-level content changes across LEF + Liberty + PVT/RC + Verilog/CDL
    content_changes: list[dict] = []
    change_count_by_file: dict[tuple[str, str], int] = {}

    # 1a. Structured LEF/generic `report['changes']`
    for ch in report.get('changes') or ():
        if not isinstance(ch, dict):
            continue
        v = str(ch.get('view') or '').upper()
        p = str(ch.get('path') or '')
        fr = row_by_key.get((v, p)) or {}
        bver = str(ch.get('baseline_version') or fr.get('baseline_version') or '')
        tver = str(ch.get('version') or fr.get('target_version') or '')
        ot = str(ch.get('object_type') or '')
        oname = str(ch.get('object_name') or '')
        attr = str(ch.get('attribute') or '')
        unit = ch.get('unit')
        lbl_zh, lbl_cls = _humanize_attr(ot, attr, ch.get('old_value'), ch.get('new_value'))
        is_curr = (v, p) in this_drop_keys or (bool(src_ver) and tver == src_ver)
        refs = ch.get('facts_refs') or []
        cmp_old = fr.get('compare_old') or (Path(refs[0]).name if len(refs) == 2 else None)
        cmp_new = fr.get('compare_new') or (Path(refs[1]).name if len(refs) == 2 else None)
        change_count_by_file[(v, p)] = change_count_by_file.get((v, p), 0) + 1
        content_changes.append({
            'view': v,
            'path': p,
            'baseline_version': bver,
            'target_version': tver,
            'baseline_raw_path': str(fr.get('baseline_raw_path') or ''),
            'target_raw_path': str(fr.get('target_raw_path') or ''),
            'object_type': ot,
            'object_name': oname,
            'change_label': lbl_zh,
            'change_cls': lbl_cls,
            'old_text': _fmt_change_val(ch.get('old_value'), attr=attr, unit=unit),
            'new_text': _fmt_change_val(ch.get('new_value'), attr=attr, unit=unit),
            'is_current_drop': is_curr,
            'compare_old': cmp_old,
            'compare_new': cmp_new,
            'source_plugin': 'LEF_MACRO_DIFF',
        })

    # 1b. Liberty interface diff & PVT/RC Corner diff findings from `checks`
    for c in (checks if checks is not None else (report.get('checks') or ())):
        if not isinstance(c, dict):
            continue
        cid = str(c.get('check_id') or '')
        if cid not in ('LIBERTY_INTERFACE_DIFF', 'PVT_RC_CORNER_DIFF'):
            continue
        for f in c.get('findings') or ():
            if not isinstance(f, dict):
                continue
            v = str(f.get('view') or ('LIBERTY' if cid == 'LIBERTY_INTERFACE_DIFF' else 'PVT')).upper()
            p = str(f.get('path') or '')
            fr = row_by_key.get((v, p)) or {}
            bver = str(fr.get('baseline_version') or '')
            tver = str(fr.get('target_version') or '')
            # Extract `old -> new` from finding detail if row doesn't have baseline_version
            det = str(f.get('detail') or '')
            if (not bver or not tver) and '→' in det:
                head = det.split('：', 1)[0]
                if '→' in head:
                    parts = [x.strip() for x in head.split('→', 1)]
                    if len(parts) == 2:
                        bver = bver or parts[0]
                        tver = tver or parts[1]
            ot = str(f.get('object_type') or '')
            oname = str(f.get('object_name') or '')
            dtype = str(f.get('diff_type') or '')
            lbl_zh, lbl_cls = _humanize_attr(ot, dtype, f.get('old_value'), f.get('new_value'))
            is_curr = (v, p) in this_drop_keys or (bool(src_ver) and tver == src_ver) or cid == 'PVT_RC_CORNER_DIFF'
            if p:
                change_count_by_file[(v, p)] = change_count_by_file.get((v, p), 0) + 1
            content_changes.append({
                'view': v,
                'path': p,
                'baseline_version': bver,
                'target_version': tver,
                'baseline_raw_path': str(fr.get('baseline_raw_path') or ''),
                'target_raw_path': str(fr.get('target_raw_path') or ''),
                'object_type': ot,
                'object_name': oname,
                'change_label': lbl_zh,
                'change_cls': lbl_cls,
                'old_text': _fmt_change_val(f.get('old_value')),
                'new_text': _fmt_change_val(f.get('new_value')),
                'is_current_drop': is_curr,
                'compare_old': fr.get('compare_old'),
                'compare_new': fr.get('compare_new'),
                'source_plugin': cid,
            })

    # 1c. Verilog / CDL / Netlist partial_comparisons with differences (skip LIBERTY already unpacked above)
    for pc in report.get('partial_comparisons') or ():
        if not isinstance(pc, dict):
            continue
        v = str(pc.get('view') or '').upper()
        if v == 'LIBERTY':
            continue
        diffs = pc.get('differences')
        if not diffs:
            continue
        p = str(pc.get('path') or '')
        fr = row_by_key.get((v, p)) or {}
        bver = str(pc.get('baseline_version') or fr.get('baseline_version') or '')
        tver = str(pc.get('version') or fr.get('target_version') or '')
        is_curr = (v, p) in this_drop_keys or (bool(src_ver) and tver == src_ver)
        change_count_by_file[(v, p)] = change_count_by_file.get((v, p), 0) + 1
        diff_txt = json.dumps(diffs, ensure_ascii=False) if isinstance(diffs, (dict, list)) else str(diffs)
        content_changes.append({
            'view': v,
            'path': p,
            'baseline_version': bver,
            'target_version': tver,
            'baseline_raw_path': str(fr.get('baseline_raw_path') or ''),
            'target_raw_path': str(fr.get('target_raw_path') or ''),
            'object_type': 'INTERFACE',
            'object_name': Path(p).name if p else v,
            'change_label': '接口差异 (部分解析)',
            'change_cls': 'tag-partial',
            'old_text': '基线接口',
            'new_text': diff_txt[:140],
            'is_current_drop': is_curr,
            'compare_old': fr.get('compare_old'),
            'compare_new': fr.get('compare_new'),
            'source_plugin': 'PARTIAL_DIFF',
        })

    # Sort content changes: current drop first, then LEF/Macro/Pin/Liberty, then name
    view_order = {'LEF': 0, 'LIBERTY': 1, 'VERILOG': 2, 'CDL': 3, 'SPICE': 4, 'DB': 5}
    content_changes.sort(key=lambda x: (
        0 if x['is_current_drop'] else 1,
        view_order.get(x['view'], 9),
        x['path'].casefold(),
        x['object_name'].casefold(),
    ))

    # 2) Collect compared-files table (explicitly answering "对比了之前的哪些文件？")
    compared_files: list[dict] = []
    seen_cmp_keys: set[tuple[str, str]] = set()

    def _add_compared(v: str, p: str, bver: str, tver: str, status_code: str, status_zh: str, status_cls: str, note: str = '', refs=None):
        key = (v, p)
        if key in seen_cmp_keys:
            return
        seen_cmp_keys.add(key)
        fr = row_by_key.get(key) or {}
        is_curr = key in this_drop_keys or (bool(src_ver) and tver == src_ver) or status_code == 'REMOVED'
        cmp_old = fr.get('compare_old') or (Path(refs[0]).name if refs and len(refs) == 2 else None)
        cmp_new = fr.get('compare_new') or (Path(refs[1]).name if refs and len(refs) == 2 else None)
        if cmp_old and cmp_new and cmp_old == cmp_new:
            cmp_old = cmp_new = None
        compared_files.append({
            'view': v,
            'path': p,
            'baseline_version': bver,
            'target_version': tver,
            'baseline_raw_path': str(fr.get('baseline_raw_path') or ''),
            'target_raw_path': str(fr.get('target_raw_path') or ''),
            'status_code': status_code,
            'status_zh': status_zh,
            'status_cls': status_cls,
            'change_count': change_count_by_file.get(key, 0),
            'note': note,
            'is_current_drop': is_curr,
            'fact_ref': fr.get('fact_ref'),
            'compare_old': cmp_old,
            'compare_new': cmp_new,
        })

    # 2a. Full structural comparisons (LEF, etc.)
    for cmp in report.get('comparisons') or ():
        if not isinstance(cmp, dict):
            continue
        v = str(cmp.get('view') or '').upper()
        p = str(cmp.get('path') or '')
        bver = str(cmp.get('baseline_version') or '')
        tver = str(cmp.get('version') or '')
        bpath = str(cmp.get('baseline_path') or '')
        relocated = bool(bpath and bpath != p)
        cst = str(cmp.get('content_status') or '')
        if bver and bver == tver and not relocated and cst != 'CURRENT_CONTENT_DIFF':
            continue
        cnt = change_count_by_file.get((v, p), 0)
        if cst == 'CURRENT_CONTENT_DIFF':
            _add_compared(v, p, bver, tver, 'DIFF', f'内容有变（{cnt} 项）' if cnt else '内容有变', 'tag-partial', refs=cmp.get('facts_refs'))
        else:
            lbl = '换目录搬家但内容一致' if relocated else '版本更新但内容一致'
            _add_compared(v, p, bver, tver, 'MATCH', lbl, 'tag-new', refs=cmp.get('facts_refs'))

    # 2b. Partial structural comparisons (Liberty interface, Verilog, CDL)
    for pc in report.get('partial_comparisons') or ():
        if not isinstance(pc, dict):
            continue
        v = str(pc.get('view') or '').upper()
        p = str(pc.get('path') or '')
        bver = str(pc.get('baseline_version') or '')
        tver = str(pc.get('version') or '')
        bpath = str(pc.get('baseline_path') or '')
        relocated = bool(bpath and bpath != p)
        has_diff = bool(pc.get('differences'))
        if bver and bver == tver and not relocated and not has_diff:
            continue
        cnt = change_count_by_file.get((v, p), 0)
        note = str(pc.get('note') or '')
        if has_diff:
            _add_compared(v, p, bver, tver, 'PARTIAL_DIFF', f'接口有变（{cnt} 项）' if cnt else '接口有变', 'tag-partial', note=note, refs=pc.get('facts_refs'))
        else:
            st_zh = '仅时序/注释变化（接口一致）' if (v == 'LIBERTY' and bver != tver) else '接口一致'
            _add_compared(v, p, bver, tver, 'PARTIAL_MATCH', st_zh, 'tag-inherited', note=note, refs=pc.get('facts_refs'))

    # 2c. Files delivered in THIS package (or removed) that had no parser comparison (e.g. .db, .gds, .txt, new files)
    for r in this_drop_rows:
        v = str(r.get('view') or '').upper()
        p = str(r.get('path') or '')
        if (v, p) in seen_cmp_keys:
            continue
        bver = str(r.get('baseline_version') or '')
        tver = str(r.get('target_version') or '')
        if bver and bver != tver:
            _add_compared(v, p, bver, tver, 'SOURCE_UPDATED', '来源已更新（未做内容解析）', 'tag-updated', note=str(r.get('parse_note') or ''))
        else:
            _add_compared(v, p, '', tver, 'NEW_FILE', '本版新增（无旧版对照）', 'tag-new', note=str(r.get('parse_note') or ''))
    for r in removed_rows:
        v = str(r.get('view') or '').upper()
        p = str(r.get('path') or '')
        if (v, p) in seen_cmp_keys:
            continue
        _add_compared(v, p, str(r.get('baseline_version') or ''), '', 'REMOVED', '本版已移除', 'tag-failed')

    status_rank = {'DIFF': 0, 'PARTIAL_DIFF': 1, 'REMOVED': 2, 'NEW_FILE': 3, 'SOURCE_UPDATED': 4, 'MATCH': 5, 'PARTIAL_MATCH': 6}
    compared_files.sort(key=lambda x: (
        0 if x['is_current_drop'] else 1,
        status_rank.get(x['status_code'], 9),
        view_order.get(x['view'], 9),
        x['path'].casefold(),
    ))

    # Summary counters
    macro_size_cnt = sum(1 for x in content_changes if x['object_type'] == 'MACRO')
    pin_cnt = sum(1 for x in content_changes if x['object_type'] == 'PIN')
    cell_cnt = sum(1 for x in content_changes if x['object_type'] == 'CELL')
    corner_cnt = sum(1 for x in content_changes if x['object_type'] == 'PVT_RC_CORNER')
    compared_diff_cnt = sum(1 for x in compared_files if x['status_code'] in ('DIFF', 'PARTIAL_DIFF'))
    compared_match_cnt = sum(1 for x in compared_files if x['status_code'] in ('MATCH', 'PARTIAL_MATCH'))
    compared_pair_cnt = sum(1 for x in compared_files if x['baseline_version'])

    return {
        'has_baseline': has_baseline,
        'source_version': src_ver,
        'revision': str(report.get('revision') or ''),
        'baseline': str(baseline or ''),
        'counts': {
            'this_drop_files': len(this_drop_rows),
            'removed_files': len(removed_rows),
            'inherited_files': inherited_count,
            'total_files': len(rows),
            'compared_pairs': compared_pair_cnt,
            'compared_diff': compared_diff_cnt,
            'compared_match': compared_match_cnt,
            'content_changes_total': len(content_changes),
            'current_drop_changes': sum(1 for x in content_changes if x['is_current_drop']),
            'macro_changes': macro_size_cnt,
            'pin_changes': pin_cnt,
            'cell_changes': cell_cnt,
            'corner_changes': corner_cnt,
        },
        'content_changes': content_changes[:max_content_rows],
        'content_changes_truncated': len(content_changes) > max_content_rows,
        'compared_files': compared_files[:max_compared_rows],
        'compared_files_truncated': len(compared_files) > max_compared_rows,
    }


_VIEW_SHORT_EXT = {
    'DB': '.db',
    'GDS': '.gds',
    'OASIS': '.oas',
    'NDM': '.ndm',
    'VERILOG': '.v',
    'CDL': '.cdl',
    'SPICE': '.spi',
    'LIBERTY': '.lib',
    'LEF': '.lef',
    'DOC': '文档',
    'OTHER': '其他',
}


def compute_parse_coverage_stats(report: dict) -> dict:
    """Four-state MECE parse coverage conservation: parsed + failed + policy_skipped + non_parseable == total."""
    files = list(report.get('files') or ())
    tooling = report.get('tooling') if isinstance(report.get('tooling'), dict) else {}
    skipped_views = {str(v).upper() for v in (tooling.get('skipped_views') or ()) if v}
    lf = tooling.get('liberty_filter') if isinstance(tooling.get('liberty_filter'), dict) else {}
    lf_applied = bool(lf.get('applied'))

    parsed = failed = policy_skipped = non_parseable = 0
    skip_by_view: OrderedDict[str, int] = OrderedDict()
    nonparse_by_view: OrderedDict[str, int] = OrderedDict()

    for f in files:
        if not isinstance(f, dict):
            continue
        st = str(f.get('status') or '')
        vw = str(f.get('view') or 'OTHER').upper()
        if st == 'PARSED':
            parsed += 1
        elif st == 'FAILED':
            failed += 1
        else:
            reason = f.get('not_checked_reason')
            if not reason:
                note_s = str(f.get('note') or '')
                if vw in skipped_views or 'skip_parse_views' in note_s:
                    reason = 'SKIPPED_VIEW'
                elif (vw == 'LIBERTY' and lf_applied) or 'liberty_parse_filter' in note_s:
                    reason = 'LIBERTY_SAMPLED_OUT'
                else:
                    reason = 'NON_PARSEABLE'
            if reason in ('SKIPPED_VIEW', 'LIBERTY_SAMPLED_OUT'):
                policy_skipped += 1
                skip_by_view[vw] = skip_by_view.get(vw, 0) + 1
            else:
                non_parseable += 1
                nonparse_by_view[vw] = nonparse_by_view.get(vw, 0) + 1

    total = parsed + failed + policy_skipped + non_parseable
    active_parseable = parsed + failed
    active_pct = round(parsed * 100.0 / active_parseable, 1) if active_parseable > 0 else None
    excluded_total = policy_skipped + non_parseable

    parts: list[str] = []
    for vw, cnt in nonparse_by_view.items():
        lbl = _VIEW_SHORT_EXT.get(vw, vw)
        parts.append(f'{cnt}{lbl}')
    for vw, cnt in skip_by_view.items():
        lbl = _VIEW_SHORT_EXT.get(vw, vw)
        suffix = '抽样跳过' if vw == 'LIBERTY' else '跳过'
        parts.append(f'{cnt}{lbl}{suffix}')
    breakdown_zh = ' / '.join(parts)

    return {
        'total': total,
        'parsed': parsed,
        'failed': failed,
        'policy_skipped': policy_skipped,
        'non_parseable': non_parseable,
        'active_parseable': active_parseable,
        'active_parse_pct': active_pct,
        'excluded_total': excluded_total,
        'excluded_breakdown_zh': breakdown_zh,
    }


def compute_substantive_change_stats(report: dict) -> dict:
    """Unified, same-dimension count of substantive file/object changes + IC engineering tags."""
    changes = list(report.get('changes') or ())
    comparisons = list(report.get('comparisons') or ())
    partial_comparisons = list(report.get('partial_comparisons') or ())
    files = list(report.get('files') or ())

    diff_file_keys: set[tuple[str, str]] = set()
    for c in comparisons:
        if isinstance(c, dict) and c.get('content_status') == 'CURRENT_CONTENT_DIFF':
            diff_file_keys.add((str(c.get('view') or '').upper(), str(c.get('path') or '')))

    lib_obj_cnt = 0
    netlist_obj_cnt = 0
    tags: list[str] = []
    highlights: list[str] = []

    def _add_tag(t: str):
        if t and t not in tags:
            tags.append(t)

    def _add_hl(h: str):
        if h and h not in highlights:
            highlights.append(h)

    lef_obj_cnt = 0
    prose_bits: list[str] = []

    def _add_prose(s: str):
        if s and s not in prose_bits:
            prose_bits.append(s)

    def _pin_short(name: str) -> str:
        s = str(name or '')
        if '/' in s:
            return s.rsplit('/', 1)[-1]
        if '.' in s:
            return s.rsplit('.', 1)[-1]
        return s

    for ch in changes:
        if not isinstance(ch, dict):
            continue
        lef_obj_cnt += 1
        attr = str(ch.get('attribute') or '').upper()
        otype = str(ch.get('object_type') or '').upper()
        oname = str(ch.get('object_name') or '')
        old_v = ch.get('old_value')
        new_v = ch.get('new_value')
        unit = str(ch.get('unit') or '').strip()
        if attr == 'SIZE':
            _add_tag('尺寸变更')
            if isinstance(old_v, (list, tuple)) and isinstance(new_v, (list, tuple)) and len(old_v) == 2 and len(new_v) == 2:
                u_s = f' {unit}' if unit else ''
                sz_txt = f'{old_v[0]}×{old_v[1]} → {new_v[0]}×{new_v[1]}{u_s}'
                _add_hl(f'{oname} {sz_txt}' if oname else sz_txt)
                _add_prose(f'{oname} 尺寸由 {sz_txt}' if oname else f'Macro 尺寸由 {sz_txt}')
            elif oname:
                _add_hl(f'{oname} 尺寸变更')
                _add_prose(f'{oname} 尺寸变更')
        elif attr in ('PIN_ADDED', 'ADDED') or (otype == 'PIN' and attr == 'PRESENCE' and (old_v is None or old_v is False) and bool(new_v)):
            _add_tag('+Pin')
            ps = _pin_short(oname)
            if ps:
                _add_hl(f'+{ps}')
                _add_prose(f'新增引脚 {ps}')
        elif attr in ('PIN_REMOVED', 'REMOVED') or (otype == 'PIN' and attr == 'PRESENCE' and (new_v is None or new_v is False) and bool(old_v)):
            _add_tag('-Pin')
            ps = _pin_short(oname)
            if ps:
                _add_hl(f'-{ps}')
                _add_prose(f'移除引脚 {ps}')
        elif 'DIRECTION' in attr:
            _add_tag('Pin方向变更')
            ps = _pin_short(oname) or oname
            if ps:
                _add_hl(f'{ps} 改向')
                _add_prose(f'引脚 {ps} 方向变更（{old_v} → {new_v}）')
        elif attr:
            _add_tag('对象变更')

    synced_lib_corners: list[str] = []
    for pc in partial_comparisons:
        if not isinstance(pc, dict):
            continue
        diffs = pc.get('differences')
        if not diffs:
            continue
        vw = str(pc.get('view') or '').upper()
        pk = str(pc.get('path') or '')
        diff_file_keys.add((vw, pk))
        if vw == 'LIBERTY' and isinstance(diffs, dict):
            c_add = diffs.get('added') or []
            c_rem = diffs.get('removed') or []
            c_chg_raw = diffs.get('changed') or []
            c_chg_items = list(c_chg_raw.values()) if isinstance(c_chg_raw, dict) else (list(c_chg_raw) if isinstance(c_chg_raw, list) else [])
            n_here = len(c_add) + len(c_rem)
            if c_add:
                _add_tag('+Cell')
                _add_prose(f'新增 Cell {", ".join(str(x) for x in c_add[:2])}')
            if c_rem:
                _add_tag('-Cell')
                _add_prose(f'移除 Cell {", ".join(str(x) for x in c_rem[:2])}')
            for item in c_chg_items:
                if not isinstance(item, dict):
                    continue
                pins = item.get('pins') if isinstance(item.get('pins'), dict) else {}
                pa = pins.get('added') or []
                pr = pins.get('removed') or []
                pd = pins.get('direction_changed') or []
                n_here += len(pa) + len(pr) + len(pd)
                if pa:
                    _add_tag('+Pin')
                    for pn in pa[:2]:
                        _add_hl(f'+{pn}')
                        _add_prose(f'新增引脚 {pn}')
                if pr:
                    _add_tag('-Pin')
                    for pn in pr[:2]:
                        _add_hl(f'-{pn}')
                        _add_prose(f'移除引脚 {pn}')
                if pd:
                    _add_tag('Pin方向变更')
            lib_obj_cnt += max(1, n_here)
            if pk:
                synced_lib_corners.append(Path(pk).stem)
        else:
            n_here = 0
            if isinstance(diffs, dict):
                for val in diffs.values():
                    if isinstance(val, list):
                        n_here += len(val)
                    elif isinstance(val, dict):
                        n_here += len(val)
                    elif val:
                        n_here += 1
            elif isinstance(diffs, list):
                n_here = len(diffs)
            netlist_obj_cnt += max(1, n_here)
            _add_tag(f'{vw} 接口变更')

    # Detect newly delivered Corners (.lib files with delivery_origin == DELIVERED_NEW or identity_state == TRULY_NEW)
    new_lib_files = [
        f for f in files
        if isinstance(f, dict)
        and str(f.get('view') or '').upper() == 'LIBERTY'
        and (f.get('delivery_origin') == 'DELIVERED_NEW' or f.get('identity_state') == 'TRULY_NEW')
    ]
    if new_lib_files:
        _add_tag(f'+{len(new_lib_files)} Corner')
        stem = Path(str(new_lib_files[0].get('path') or '')).stem
        if stem:
            _add_hl(f'+{stem}')
            _add_prose(f'新增 {len(new_lib_files)} 个 Corner（{stem}）' if len(new_lib_files) == 1 else f'新增 {len(new_lib_files)} 个 Corner')

    total_obj = lef_obj_cnt + lib_obj_cnt + netlist_obj_cnt
    prose_tail = f' 等 {len(prose_bits)} 处' if len(prose_bits) > 3 else ''
    return {
        'substantive_diff_files': len(diff_file_keys),
        'substantive_object_changes': total_obj,
        'lef_object_changes': lef_obj_cnt,
        'lib_object_changes': lib_obj_cnt,
        'netlist_object_changes': netlist_obj_cnt,
        'new_corner_count': len(new_lib_files),
        'synced_lib_corners': synced_lib_corners[:3],
        'change_tags': tags[:4],
        'change_highlights': highlights[:3],
        'change_summary_zh': ' · '.join(tags[:4]) if tags else '',
        'change_detail_zh': ' · '.join(highlights[:3]) if highlights else '',
        'change_prose_zh': ('、'.join(prose_bits[:3]) + prose_tail) if prose_bits else '',
    }


def summarize_blocker_lines(
    report: dict,
    *,
    this_drop_paths: set[str] | None = None,
    this_drop_ver: str = '',
    waivers: list[dict] | None = None,
    max_lines: int = 2,
) -> dict:
    """Deduplicate non-PASS rule findings into actionable root-cause blocker lines with source attribution."""
    checks = list(report.get('checks') or ())
    files = list(report.get('files') or ())
    file_origin_by_path: dict[str, tuple[str, str]] = {}
    for f in files:
        if not isinstance(f, dict):
            continue
        pk = str(f.get('path') or '')
        if pk:
            file_origin_by_path[pk] = (
                str(f.get('delivery_origin') or ''),
                str(f.get('version') or ''),
            )

    rc_items = build_root_cause_summary(checks, changed_paths=this_drop_paths, waivers=waivers)
    _HINT_CATS = {'EXTRA_DB', 'ORPHAN_DB', 'INFO'}
    fail_rcs = [r for r in rc_items if r.get('result') == 'FAIL' and str(r.get('category') or '').upper() not in _HINT_CATS]
    if not fail_rcs:
        fail_rcs = [r for r in rc_items if r.get('result') == 'FAIL']
    unwaived_fail_rcs = [r for r in fail_rcs if not r.get('waived')]
    waived_fail_rcs = [r for r in fail_rcs if r.get('waived')]
    inc_rcs = [r for r in rc_items if r.get('result') != 'FAIL']
    unwaived_inc_rcs = [r for r in inc_rcs if not r.get('waived')]

    raw_fail = sum(1 for c in checks if isinstance(c, dict) and c.get('result') == 'FAIL')
    raw_inc = sum(1 for c in checks if isinstance(c, dict) and c.get('result') == 'INCONCLUSIVE')

    # Sort primary actionable blockers ahead of informational hints (e.g. MISSING_DB before EXTRA_DB)
    def _blocker_prio(r: dict) -> tuple[int, int, int]:
        cat = str(r.get('category') or '').upper()
        is_hint = 1 if cat in _HINT_CATS else 0
        is_carried = 1 if r.get('delta_scope') == 'CARRIED_OVER' else 0
        return (is_hint, is_carried, -int(r.get('occurrences') or 1))

    ordered_items = sorted(unwaived_fail_rcs, key=_blocker_prio) + sorted(unwaived_inc_rcs, key=_blocker_prio)
    all_lines: list[dict] = []

    def _bare_path(raw_k: str) -> str:
        s = str(raw_k or '')
        if ':' in s:
            head, rest = s.split(':', 1)
            if head.isupper() and rest:
                return rest
        return s

    for item in ordered_items:
        cid = str(item.get('check_id') or '')
        cat = str(item.get('category') or '').upper()
        obj = str(item.get('object_name') or '')
        occ = int(item.get('occurrences') or 1)
        det = str(item.get('sample_detail') or '').strip()
        aff = list(item.get('affected_files') or ()) or list(item.get('sample_files') or ())
        res = str(item.get('result') or 'FAIL')
        d_scope = str(item.get('delta_scope') or 'STATIC')
        scope_tag = '本版引入' if d_scope == 'CURRENT_DELTA' else ('历史存量' if d_scope == 'CARRIED_OVER' else '')

        attr_zh = ''
        if cid == 'LEF_LIBERTY_PIN_MATCH':
            all_fail_paths = [
                _bare_path(sf)
                for c in checks
                if isinstance(c, dict) and c.get('check_id') == cid and c.get('result') == res
                for sf in (c.get('scope_file_keys') or ())
            ] or [_bare_path(p) for p in aff]
            lef_new = any(
                p.lower().endswith('.lef') and (
                    file_origin_by_path.get(p, ('', ''))[0] in ('DELIVERED_NEW', 'DELIVERED_UPDATED')
                    or (this_drop_ver and file_origin_by_path.get(p, ('', ''))[1] == this_drop_ver)
                )
                for p in all_fail_paths
            )
            lib_inherited = any(
                p.lower().endswith('.lib') and (
                    file_origin_by_path.get(p, ('', ''))[0] == 'INHERITED'
                    or (this_drop_ver and file_origin_by_path.get(p, ('', ''))[1] and file_origin_by_path.get(p, ('', ''))[1] != this_drop_ver)
                )
                for p in all_fail_paths
            )
            if lef_new and lib_inherited:
                attr_zh = '本版新 LEF ↔ 沿用旧 LIB'
                if not scope_tag:
                    scope_tag = '本版引入'
            elif lef_new:
                attr_zh = '本版 LEF ↔ LIB 失配'
            if obj and obj != '—' and '缺失' in det:
                core = f'{obj} 在 {occ} 份 .lib 缺失' if occ > 1 else f'{obj} 在 Liberty 缺失'
            else:
                short_det = det.split('（', 1)[0].strip() if '（' in det else det[:52]
                core = f'{short_det}（{occ} 份 .lib）' if occ > 1 else short_det
            text = f'接口未同步：{core}' + (f'（{attr_zh}）' if attr_zh else '')
            all_lines.append({
                'kind': 'fail' if res == 'FAIL' else 'warn',
                'label': '接口未同步',
                'scope_tag': scope_tag,
                'delta_scope': d_scope,
                'object_name': obj,
                'occurrences': occ,
                'text': text,
            })
        elif cid == 'LIB_DB_PAIRING':
            # Re-evaluate carried-over when missing .lib itself is inherited from earlier delivery
            if cat == 'MISSING_DB' and obj and obj != '—':
                lib_hit = next(
                    (info for pk, info in file_origin_by_path.items() if pk.endswith(obj) or Path(pk).name == obj),
                    None,
                )
                if lib_hit and lib_hit[0] == 'INHERITED':
                    scope_tag = '历史存量'
                    d_scope = 'CARRIED_OVER'
                elif lib_hit and lib_hit[0] in ('DELIVERED_NEW', 'DELIVERED_UPDATED'):
                    scope_tag = '本版引入'
                    d_scope = 'CURRENT_DELTA'
                text = f'交付缺件：{obj} 缺少配对 .db' + (f'（共 {occ} 项）' if occ > 1 else '')
            else:
                short_det = det.split('；提示：', 1)[0].strip()
                if '缺 .db' in short_det:
                    short_det = short_det[short_det.find('缺 .db'):]
                text = f'交付缺件：{short_det[:78]}'
            all_lines.append({
                'kind': 'fail' if res == 'FAIL' else 'warn',
                'label': '交付缺件',
                'scope_tag': scope_tag,
                'delta_scope': d_scope,
                'object_name': obj,
                'occurrences': occ,
                'text': text,
            })
        else:
            short_det = det[:86] + ('…' if len(det) > 86 else '')
            prefix = f'{cid}' + (f' ({obj})' if obj and obj != '—' else '')
            occ_txt = f' ×{occ}' if occ > 1 else ''
            all_lines.append({
                'kind': 'fail' if res == 'FAIL' else 'warn',
                'label': cid,
                'scope_tag': scope_tag,
                'delta_scope': d_scope,
                'object_name': obj,
                'occurrences': occ,
                'text': f'{prefix}{occ_txt}：{short_det}',
            })

    return {
        'fail_root_causes': len(fail_rcs),
        'unwaived_fail_root_causes': len(unwaived_fail_rcs),
        'waived_fail_root_causes': len(waived_fail_rcs),
        'inc_root_causes': len(inc_rcs),
        'unwaived_inc_root_causes': len(unwaived_inc_rcs),
        'raw_fail_checks': raw_fail,
        'raw_inc_checks': raw_inc,
        'blocker_lines': all_lines[:max_lines],
        'all_blocker_lines': all_lines,
    }


def build_version_narrative_zh(
    *,
    vendor: str,
    library: str,
    business_ip: str | None,
    display_version: str,
    revision: str,
    drop_kind_zh: str,
    compare_ref_zh: str,
    is_accepted: bool,
    verdict_code: str,
    pass_checks: int,
    this_drop_count: int,
    inherited_count: int,
    member_count: int,
    drop_view_counts: dict[str, int] | None,
    relocated_total: int,
    modified_count: int,
    chg_st: dict,
    parse_st: dict,
    blk_st: dict,
    formal_status_zh: str = '',
    formal_nl_version: str = '',
    target_raw_dir: str = '',
) -> tuple[str, str]:
    """Build deterministic 3-sentence Chinese engineering narrative + copy-ready Vendor/Team brief."""
    # Sentence 1: Delivery drop composition + concrete engineering changes
    v_bits = [
        f'{cnt} 份 {_VIEW_SHORT_EXT.get(vw, vw)}'
        for vw, cnt in (drop_view_counts or {}).items()
        if cnt > 0
    ]
    v_desc = '、'.join(v_bits[:4]) + (f' 等' if len(v_bits) > 4 else '')
    if relocated_total > 0 and modified_count == 0 and inherited_count == 0:
        s1 = f'本版为目录重打包搬家（实到 {this_drop_count} 份，迁移未变/快检一致 {relocated_total} 份），未见 Macro/Pin 或接口实质变化。'
    elif inherited_count > 0:
        comp_bit = f'（{v_desc}）' if v_desc else ''
        chg_p = chg_st.get('change_prose_zh') or ''
        if chg_p:
            sync_c = chg_st.get('synced_lib_corners') or []
            sync_note = f'（{len(sync_c)} 份 .lib 同步更新）' if sync_c else ''
            s1 = f'本版为{drop_kind_zh}，实到 {this_drop_count} 份{comp_bit}、沿用 {inherited_count} 份合成 {member_count} 份完整库；改动 {chg_p}{sync_note}。'
        else:
            s1 = f'本版为{drop_kind_zh}，实到 {this_drop_count} 份{comp_bit}、沿用 {inherited_count} 份合成 {member_count} 份完整库，已比对视图未见接口变化。'
    else:
        chg_p = chg_st.get('change_prose_zh') or ''
        if chg_p:
            s1 = f'本版为{drop_kind_zh}（共 {member_count} 份，{compare_ref_zh}），改动 {chg_p}。'
        elif compare_ref_zh in ('首版自检', '首版交付'):
            s1 = f'本版为首版全量建立（共 {member_count} 份），已归档并建立合成有效版本 {revision} 基线。'
        else:
            s1 = f'本版为{drop_kind_zh}（共 {member_count} 份，{compare_ref_zh}），已比对视图未见 Macro/Pin 或接口变化。'

    # Sentence 2: Composed effective verdict + root-cause summary + Formal status
    unw_fail = int(blk_st.get('unwaived_fail_root_causes') or 0)
    wav_fail = int(blk_st.get('waived_fail_root_causes') or 0)
    raw_fail = int(blk_st.get('raw_fail_checks') or 0)
    unw_inc = int(blk_st.get('unwaived_inc_root_causes') or 0)
    all_blks = list(blk_st.get('all_blocker_lines') or ())
    new_blks = [b for b in all_blks if b.get('kind') == 'fail' and b.get('scope_tag') == '本版引入']
    old_blks = [b for b in all_blks if b.get('kind') == 'fail' and b.get('scope_tag') == '历史存量']

    formal_bit = ''
    if formal_status_zh and formal_status_zh not in ('未核对', '尚无 Formal 快照'):
        nl_tag = f' ({formal_nl_version})' if formal_nl_version else ''
        formal_bit = f'；Formal{nl_tag} {formal_status_zh}'

    waive_bit = f'（另 {wav_fail} 类经设计确认豁免）' if wav_fail else ''
    if unw_fail > 0:
        src_split = []
        if new_blks:
            src_split.append(f'本版引入 {len(new_blks)} 类')
        if old_blks:
            src_split.append(f'历史存量 {len(old_blks)} 类')
        split_txt = f'（{"、".join(src_split)}）' if src_split else ''
        s2 = f'合成有效版本（{revision}）检出 {unw_fail} 类阻塞{split_txt}，对应 {raw_fail} 条失败规则{waive_bit}{formal_bit}。'
    elif verdict_code == 'FAIL' and wav_fail > 0:
        s2 = f'合成有效版本（{revision}）原始检出 {raw_fail} 条失败规则，其中 {wav_fail} 类根因均已获设计确认豁免{formal_bit}。'
    elif unw_inc > 0:
        s2 = f'合成有效版本（{revision}）0 阻塞，通过 {pass_checks} 项、另有 {unw_inc} 类待复核项{waive_bit}{formal_bit}。'
    else:
        s2 = f'合成有效版本（{revision}）已覆盖规则全部通过（{pass_checks} 项，0 阻塞）{waive_bit}{formal_bit}。'

    # Sentence 3: Honest parse coverage boundary + clear actionable next step
    act_p = int(parse_st.get('active_parseable') or 0)
    parsed_n = int(parse_st.get('parsed') or 0)
    failed_f = int(parse_st.get('failed') or 0)
    excl_n = int(parse_st.get('excluded_total') or 0)
    excl_bd = str(parse_st.get('excluded_breakdown_zh') or '')

    if act_p > 0:
        cov_txt = (
            f'目标文本视图解析 {parsed_n}/{act_p}（{failed_f} 份失败）'
            if failed_f else f'目标文本视图已 100% 解析（{parsed_n}/{act_p}）'
        )
    else:
        cov_txt = '本版无目标文本解析视图'
    if excl_n:
        cov_txt += f'，{excl_n} 份未解析（{excl_bd}）'

    if unw_fail > 0 or failed_f > 0:
        action_parts: list[str] = []
        if any(b.get('label') == '接口未同步' for b in all_blks if b.get('kind') == 'fail'):
            action_parts.append('补齐缺失引脚的 .lib')
        if any(b.get('label') == '交付缺件' for b in all_blks if b.get('kind') == 'fail'):
            action_parts.append('补齐配对 .db')
        if failed_f:
            action_parts.append(f'修复 {failed_f} 份解析异常文件')
        act_str = '、'.join(action_parts) if action_parts else '修复阻塞项'
        s3 = f'{cov_txt}；建议暂不采纳，通知 Vendor {act_str}后重检。'
    elif unw_inc > 0:
        s3 = f'{cov_txt}；请先确认待复核项及覆盖边界后再决定是否采纳。'
    elif is_accepted:
        s3 = f'{cov_txt}；当前版本已完成人工采纳放行。'
    else:
        s3 = f'{cov_txt}；确认未解析视图无异议后可推进人工采纳。'

    narrative = f'{s1}{s2}{s3}'

    # Full copy-ready brief (non-truncated, ready for DingTalk / WeCom / Email / Jira)
    scope_hdr = f'{vendor} / {library}' + (f' :: {business_ip}' if business_ip else '')
    acc_lbl = '已采纳' if is_accepted else '未采纳'
    brief_lines = [
        f'【AI LIB 版本验收简报】{scope_hdr}',
        f'当前版本：{display_version}（{drop_kind_zh} · {compare_ref_zh}）｜合成有效版本：{revision}｜采纳状态：{acc_lbl}',
        f'核心总结：{narrative}',
    ]
    if all_blks:
        brief_lines.append('阻塞/待复核清单：')
        for idx_b, b in enumerate(all_blks, 1):
            st_p = f'[{b["scope_tag"]}] ' if b.get('scope_tag') else ''
            brief_lines.append(f'  {idx_b}. {st_p}{b["text"]}')
    if target_raw_dir:
        brief_lines.append(f'目标 RAW 目录：{target_raw_dir}')
    return narrative, '\n'.join(brief_lines)


def build_formal_narrative_zh(
    report: dict,
    *,
    parse_stats: dict | None = None,
    substantive: dict | None = None,
    blockers: dict | None = None,
    snapshot_delta: dict | None = None,
) -> tuple[str, str]:
    """Build a 3-sentence Chinese engineering narrative + copy-ready Formal (NL) release brief."""
    vendor = str(report.get('vendor') or '')
    library = str(report.get('library') or '')
    business_ip = str(report.get('business_ip') or '')
    nl_ver = str(report.get('nl_version') or '')
    snap_id = str(report.get('snapshot_id') or '')
    base_snap = report.get('baseline_snapshot_id')
    formal_root = str(report.get('formal_root') or '')
    files = list(report.get('files') or ())
    checks = list(report.get('checks') or ())
    fhealth = report.get('formal_health') if isinstance(report.get('formal_health'), dict) else {}

    parse_st = parse_stats if isinstance(parse_stats, dict) else compute_parse_coverage_stats(report)
    sub_st = substantive if isinstance(substantive, dict) else compute_substantive_change_stats(report)
    blk_st = blockers if isinstance(blockers, dict) else summarize_blocker_lines(report)

    raw_vers = sorted({str(f.get('version') or '') for f in files if f.get('version')})
    ver_mix = (
        f'引用 {len(raw_vers)} 个 RAW 版本（{"、".join(raw_vers[:3])}{"等" if len(raw_vers) > 3 else ""}）'
        if len(raw_vers) > 1
        else (f'统一源自 RAW {raw_vers[0]}' if raw_vers else '无 RAW 版本记录')
    )

    # Sentence 1: Snapshot scope + delta vs previous NL snapshot (if baseline exists)
    if base_snap:
        dc = (snapshot_delta or {}).get('counts') if isinstance(snapshot_delta, dict) else {}
        add_n = int((dc or {}).get('added') or 0)
        upd_n = int((dc or {}).get('updated') or 0)
        rem_n = int((dc or {}).get('removed') or 0)
        unch_n = int((dc or {}).get('unchanged') or 0)
        delta_bits = []
        if add_n:
            delta_bits.append(f'新合入 {add_n} 份')
        if upd_n:
            delta_bits.append(f'版本更新 {upd_n} 份')
        if rem_n:
            delta_bits.append(f'移除 {rem_n} 份')
        delta_txt = '、'.join(delta_bits) if delta_bits else '软链清单较上一快照无变化'
        hl_txt = str(sub_st.get('change_prose_zh') or sub_st.get('change_summary_zh') or '')
        diff_n = int(sub_st.get('substantive_diff_files') or 0)
        eng_bit = f'，工程内容变化：{hl_txt}' if (hl_txt and diff_n > 0) else '，已解析视图未检出实质对象变更'
        s1 = (
            f'正式库 {nl_ver}（快照 {snap_id}）含 {len(files)} 份正式文件（{ver_mix}），'
            f'较基线 {base_snap} {delta_txt}（沿用 {unch_n} 份）{eng_bit}。'
        )
    else:
        s1 = (
            f'正式库 {nl_ver}（快照 {snap_id}）共收录 {len(files)} 份正式软链文件（{ver_mix}），'
            f'本次执行单快照静态体检（未选跨快照基线）。'
        )

    # Sentence 2: Quality verdict + deduplicated blockers + link health
    unw_fail = int(blk_st.get('unwaived_fail_root_causes') or 0)
    wav_fail = int(blk_st.get('waived_fail_root_causes') or 0)
    unw_inc = int(blk_st.get('unwaived_inc_root_causes') or 0)
    pass_checks = sum(1 for c in checks if str(c.get('result') or '').upper() == 'PASS')
    raw_fail = sum(1 for c in checks if str(c.get('result') or '').upper() == 'FAIL')
    link_conf = int(fhealth.get('link_conflict_count') or 0)
    unres_cnt = int(fhealth.get('unresolved_count') or 0)
    all_blks = list(blk_st.get('all_blocker_lines') or ())
    top_fail_blks = [b for b in all_blks if b.get('kind') == 'fail']

    health_bits = []
    if link_conf > 0:
        health_bits.append(f'快照内同路径多链冲突 {link_conf} 处')
    if unres_cnt > 0:
        health_bits.append(f'L1 来源待办 {unres_cnt} 条')
    health_tail = f'；另检测到{"、".join(health_bits)}' if health_bits else '；L1 软链健康完整'
    waive_bit = f'（另 {wav_fail} 类已确认豁免）' if wav_fail else ''

    if unw_fail > 0 or (raw_fail > 0 and wav_fail == 0):
        eff_fail_cls = unw_fail or raw_fail
        blk_preview = f'（{top_fail_blks[0]["text"]}）' if top_fail_blks else ''
        s2 = f'正式快照检出 {eff_fail_cls} 类阻塞风险{blk_preview}，对应 {raw_fail} 条失败规则{waive_bit}{health_tail}。'
    elif raw_fail > 0 and wav_fail > 0:
        s2 = f'正式快照原始检出 {raw_fail} 条失败规则，其中 {wav_fail} 类根因均已确认豁免{health_tail}。'
    elif unw_inc > 0:
        s2 = f'正式快照 0 阻塞，通过 {pass_checks} 项、另有 {unw_inc} 类待复核项{waive_bit}{health_tail}。'
    else:
        s2 = f'正式快照已覆盖规则全部通过（{pass_checks} 项，0 阻塞）{waive_bit}{health_tail}。'

    # Sentence 3: Parse coverage boundary + actionable staff guidance
    act_p = int(parse_st.get('active_parseable') or 0)
    parsed_n = int(parse_st.get('parsed') or 0)
    failed_f = int(parse_st.get('failed') or 0)
    excl_n = int(parse_st.get('excluded_total') or 0)
    excl_bd = str(parse_st.get('excluded_breakdown_zh') or '')
    if act_p > 0:
        cov_txt = (
            f'应解析文本视图覆盖 {parsed_n}/{act_p}（{failed_f} 份解析失败）'
            if failed_f else f'应解析文本视图 100% 覆盖（{parsed_n}/{act_p}）'
        )
    else:
        cov_txt = '本快照无目标文本解析视图'
    if excl_n:
        cov_txt += f'，{excl_n} 份未解析（{excl_bd}）'

    if unw_fail > 0 or (raw_fail > 0 and wav_fail == 0) or failed_f > 0 or link_conf > 0:
        s3 = f'{cov_txt}；建议先修复上述正式库阻塞/混链风险后再通知下游全量切换。'
    elif unres_cnt > 0 or unw_inc > 0:
        s3 = f'{cov_txt}；建议复核待确认项与断链清单后面向项目组发布。'
    else:
        s3 = f'{cov_txt}；当前正式库状态健康，可供下游 PD/STA/APR 工程团队直接使用。'

    narrative = f'{s1}{s2}{s3}'
    scope_hdr = f'{vendor} / {library}' + (f' :: {business_ip}' if business_ip else '')
    brief_lines = [
        f'【AI LIB 正式库 (NL) 体检简报】{scope_hdr} · {nl_ver}',
        f'快照：{snap_id}' + (f'（对比基线：{base_snap}）' if base_snap else '（单快照静态体检）'),
        f'核心总结：{narrative}',
    ]
    if all_blks:
        brief_lines.append('阻塞/待复核清单：')
        for idx_b, b in enumerate(all_blks, 1):
            brief_lines.append(f'  {idx_b}. {b["text"]}')
    if formal_root:
        brief_lines.append(f'正式库目录：{formal_root}')
    return narrative, '\n'.join(brief_lines)
