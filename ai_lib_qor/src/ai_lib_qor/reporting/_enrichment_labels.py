"""Status labels, delivery delta classification, root-cause grouping, PVT inventory & README digest."""
from __future__ import annotations

from collections import OrderedDict
import fnmatch
import re
from pathlib import Path

from ai_lib_qor.checks.path_plugins import TONE_TO_CSS_CLASS, VERDICT_TONE_DEFAULTS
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
    """Return `(chinese_label, css_class)` for a check rule or checklist status."""
    s = str(status or '').strip().upper()
    if s == 'NOT_EXECUTED':
        return '未执行', 'tag-inherited'
    if s in VERDICT_TONE_DEFAULTS:
        _, tone, label = VERDICT_TONE_DEFAULTS[s]
        if s == 'FAIL':
            label = '失败'
        return label, TONE_TO_CSS_CLASS.get(tone, 'tag-inherited')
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
