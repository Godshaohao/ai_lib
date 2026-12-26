"""Incremental Static Portal generator (`<work>/index.html` + per-track `portal_detail.html` + search index)
and debounced background auto-sync controller for Web workbench operations.

Design invariants (strict Layer 5 `reporting/`, 8-layer DAG compliant):
- Strictly read-only over L1/L2/L3 authoritative archives (0 RAW/Formal filesystem scans, 0 re-parsing).
- Auto-materializes missing offline `.html` / `.xlsx` derived caches for already-run `check_*.json` /
  `overall_*.json` / `formal_check_*.json` / `timeline.xlsx` / `overview.xlsx` / `formal_catalog.xlsx`
  so links in the static portal are complete without ever re-running checks or mutating authoritative JSON.
- Incremental per-track fingerprinting in `<work>/.portal_manifest.json`: only dirty tracks re-render.
- Atomic file replacement (`tmp` + `os.replace`) so NFS/browser viewers never observe half-written HTML/JS.
- Supports both in-place zero-copy mode (`<work>/index.html`) and portable bundle mode (`--bundle-out <dir>`).
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import shutil
import threading
import time
from typing import Any
from urllib.parse import quote
import uuid

from ai_lib_qor.application.catalog_projection import query_catalog_corners, query_catalog_objects
from ai_lib_qor.application.facts_pool import resolve_check_file
from ai_lib_qor.application.formal_catalog import build_formal_stage_overview, query_formal_assets
from ai_lib_qor.application.minimal_effective import _flat, _history, _norm_business_ip
from ai_lib_qor.application.path_query import PathDataQuery
from ai_lib_qor.application.path_refresh import refresh_status
from ai_lib_qor.checks.path_plugins import canonical_rule_title, evaluate_check_verdict
from ai_lib_qor.sources.layout import library_folder
from ai_lib_qor.sources.timestamps import utc_text
from ai_lib_qor.versions.store import read_json_readonly, write_atomic

from ._portal_templates import (
    _quality_tag_cls,
    _safe_json_for_script,
    render_portal_detail_html,
    render_portal_index_html,
)
from .check_renderer import (
    render_excel_from_check,
    render_excel_from_formal_check,
    render_html_from_check,
    render_html_from_formal_check,
    render_overall_excel_from_saved,
    render_overall_html_from_saved,
)
from .evolution_matrix import build_evolution_matrix
from .formal_excel import render_formal_stage_catalog_excel
from .timeline_excel import render_timeline_excel_for_scope, timeline_excel_filename
from .work_overview_excel import render_work_overview_excel

_LOG = logging.getLogger(__name__)
_PORTAL_TEMPLATE_VER = 'portal.v1'
_MANIFEST_NAME = '.portal_manifest.json'
_SEARCH_JS_NAME = 'portal_search_index.js'
_MAX_SEARCH_OBJECTS = 12000
_MAX_SEARCH_CORNERS = 12000


def portal_detail_filename(business_ip: str | None = None) -> str:
    ip = _norm_business_ip(business_ip)
    return f'portal_detail__{ip}.html' if ip else 'portal_detail.html'


def _write_text_atomic(target: Path, text: str) -> Path:
    if target.is_symlink():
        raise ValueError(f'静态门户输出路径不能为软链接: {target}')
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f'.{target.name}.{uuid.uuid4().hex}.tmp'
    try:
        tmp.write_text(text, encoding='utf-8')
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return target


def _rel_href(from_dir: Path, target_path: Path | None) -> str | None:
    if target_path is None:
        return None
    try:
        rel = os.path.relpath(str(target_path), str(from_dir)).replace('\\', '/')
    except ValueError:
        return None
    return quote(rel, safe='/:@._-~')


def _latest_matching_file(folder: Path, patterns: tuple[str, ...]) -> Path | None:
    log_dir = folder / 'log'
    matches: list[Path] = []
    if log_dir.is_dir() and not log_dir.is_symlink():
        for pat in patterns:
            matches.extend(p for p in sorted(log_dir.glob(pat)) if p.is_file() and not p.is_symlink())
    if not matches:
        for pat in patterns:
            matches.extend(p for p in sorted(folder.glob(pat)) if p.is_file() and not p.is_symlink())
    if not matches:
        return None
    # Sort by mtime_ns then filename for deterministic newest pick
    matches.sort(key=lambda p: (p.stat().st_mtime_ns, p.name))
    return matches[-1]


def _find_latest_check_json(folder: Path, library: str, revision: str | None, business_ip: str | None) -> Path | None:
    ip = _norm_business_ip(business_ip)
    if revision:
        pats = (
            (f'check__{ip}__{revision}_*.json', f'check__{ip}__{revision}.json')
            if ip
            else (f'check_{library}_{revision}_*.json', f'check_{library}_{revision}.json')
        )
        hit = _latest_matching_file(folder, pats)
        if hit is not None:
            return hit
    # Fallback: newest check json for this track
    pats_any = (f'check__{ip}__*.json',) if ip else (f'check_{library}_*.json',)
    hit = _latest_matching_file(folder, pats_any)
    if hit is not None and ip is None and hit.name.startswith('check__'):
        return None
    return hit


def _find_latest_overall_json(folder: Path, library: str, business_ip: str | None) -> Path | None:
    ip = _norm_business_ip(business_ip)
    pats = (f'overall__{ip}__*.json',) if ip else (f'overall_{library}_*.json', 'overall_run_*.json')
    hit = _latest_matching_file(folder, pats)
    if hit is not None and ip is None and hit.name.startswith('overall__'):
        return None
    return hit


def _companion_path(json_path: Path, folder: Path, suffix: str) -> Path:
    if json_path.parent.name == 'log':
        return json_path.with_suffix(suffix)
    return folder / (json_path.stem + suffix)


def _ensure_track_reports(
    root: Path,
    folder: Path,
    vendor: str,
    library: str,
    *,
    business_ip: str | None,
    latest_rev: str | None,
    ensure_reports: bool,
    materialized: list[str],
) -> dict[str, Path | None]:
    """Ensure missing offline HTML / Excel caches exist for saved check/overall/timeline artifacts."""
    ip = _norm_business_ip(business_ip)
    check_json = _find_latest_check_json(folder, library, latest_rev, ip)
    overall_json = _find_latest_overall_json(folder, library, ip)

    check_html: Path | None = None
    check_xlsx: Path | None = None
    if check_json is not None:
        cand_h = _companion_path(check_json, folder, '.html')
        cand_x = _companion_path(check_json, folder, '.xlsx')
        if ensure_reports and not cand_h.is_file():
            try:
                render_html_from_check(root, vendor, library, check_json.name, html_path=cand_h)
                materialized.append(str(cand_h))
            except Exception as exc:  # noqa: BLE001
                _LOG.warning('Static portal auto-render check HTML failed (%s/%s): %s', vendor, library, exc)
        if ensure_reports and not cand_x.is_file():
            try:
                render_excel_from_check(root, vendor, library, check_json.name, excel_path=cand_x)
                materialized.append(str(cand_x))
            except Exception as exc:  # noqa: BLE001
                _LOG.warning('Static portal auto-render check Excel failed (%s/%s): %s', vendor, library, exc)
        check_html = cand_h if cand_h.is_file() else None
        check_xlsx = cand_x if cand_x.is_file() else None

    overall_html: Path | None = None
    overall_xlsx: Path | None = None
    if overall_json is not None:
        cand_oh = _companion_path(overall_json, folder, '.html')
        cand_ox = _companion_path(overall_json, folder, '.xlsx')
        if ensure_reports and not cand_oh.is_file():
            try:
                render_overall_html_from_saved(root, vendor, library, overall_json.name, html_path=cand_oh)
                materialized.append(str(cand_oh))
            except Exception as exc:  # noqa: BLE001
                _LOG.warning('Static portal auto-render overall HTML failed (%s/%s): %s', vendor, library, exc)
        if ensure_reports and not cand_ox.is_file():
            try:
                render_overall_excel_from_saved(root, vendor, library, overall_json.name, excel_path=cand_ox)
                materialized.append(str(cand_ox))
            except Exception as exc:  # noqa: BLE001
                _LOG.warning('Static portal auto-render overall Excel failed (%s/%s): %s', vendor, library, exc)
        overall_html = cand_oh if cand_oh.is_file() else None
        overall_xlsx = cand_ox if cand_ox.is_file() else None

    timeline_xlsx: Path | None = None
    if latest_rev:
        tl_path = folder / 'log' / timeline_excel_filename(ip)
        idx_path = folder / 'file_index.json'
        src_mtime = max(
            idx_path.stat().st_mtime_ns if idx_path.is_file() else 0,
            check_json.stat().st_mtime_ns if check_json is not None and check_json.is_file() else 0,
        )
        tl_stale = (not tl_path.is_file()) or (src_mtime > 0 and tl_path.stat().st_mtime_ns < src_mtime)
        if ensure_reports and tl_stale and idx_path.is_file():
            try:
                render_timeline_excel_for_scope(root, vendor, library, business_ip=ip, excel_path=tl_path)
                materialized.append(str(tl_path))
            except Exception as exc:  # noqa: BLE001
                _LOG.warning('Static portal auto-render timeline Excel failed (%s/%s): %s', vendor, library, exc)
        timeline_xlsx = tl_path if tl_path.is_file() else None

    return {
        'check_json': check_json,
        'check_html': check_html,
        'check_xlsx': check_xlsx,
        'overall_json': overall_json,
        'overall_html': overall_html,
        'overall_xlsx': overall_xlsx,
        'timeline_xlsx': timeline_xlsx,
    }


def _adapt_evolution_for_portal(matrix: dict[str, Any] | None) -> dict[str, Any]:
    """Convert `build_evolution_matrix` output into compact lazy-tab JSON for `portal_detail.html`."""
    if not matrix or not matrix.get('has_data'):
        return {'revisions': [], 'macros': [], 'cells': [], 'corners': []}
    rev_names = [str(col.get('revision') or '') for col in (matrix.get('revisions') or ()) if col.get('revision')]
    dims = matrix.get('dimensions') or {}

    def _adapt_dim(dim_key: str) -> list[dict[str, Any]]:
        dim = dims.get(dim_key) or {}
        out: list[dict[str, Any]] = []
        for row in dim.get('rows') or ():
            cells_list = row.get('cells') or ()
            by_rev: dict[str, str] = {}
            for idx, rv in enumerate(rev_names):
                if idx < len(cells_list):
                    c = cells_list[idx] or {}
                    pri = str(c.get('primary') or '—')
                    sec = str(c.get('secondary') or '').strip()
                    by_rev[rv] = f'{pri} ({sec})' if sec and pri != '—' else pri
                else:
                    by_rev[rv] = '—'
            has_chg = bool(row.get('has_change'))
            badges = [str(b) for b in (row.get('change_badges') or ()) if b]
            out.append({
                'name': str(row.get('title') or ''),
                'has_change': has_chg,
                'status_label': badges[0] if badges else ('有变化' if has_chg else '跨版稳定'),
                'by_rev': by_rev,
                'change_summary': ' / '.join(badges) if badges else '跨版无变化',
            })
        return out

    return {
        'revisions': rev_names,
        'macros': _adapt_dim('lef_macros'),
        'cells': _adapt_dim('liberty_cells'),
        'corners': _adapt_dim('pvt_corners'),
    }


def _build_track_detail_model(
    root: Path,
    folder: Path,
    vendor: str,
    library: str,
    *,
    business_ip: str | None,
    ip_type: str | None,
    latest_rev: str | None,
    accepted_rev: str | None,
    revision_count: int,
    artifacts: dict[str, Path | None],
    generated_at: str,
    back_index_href: str,
    href_base_dir: Path,
    ensure_reports: bool,
) -> dict[str, Any]:
    ip = _norm_business_ip(business_ip)
    check_json = artifacts.get('check_json')
    q_code = ''
    q_text = '待检查'
    failed_checks = 0
    inconclusive_checks = 0
    summary_line = '当前最新有效版尚未运行检查'
    check_items: list[dict[str, Any]] = []

    if check_json is not None and check_json.is_file():
        try:
            rep = read_json_readonly(check_json, 'check_result_path')
            verdict = evaluate_check_verdict(rep)
            q_code = str(verdict.get('code') or verdict.get('quality_code') or '')
            q_text = str(verdict.get('text') or verdict.get('quality_text') or '已检查')
            failed_checks = int(verdict.get('failed_checks') or 0)
            inconclusive_checks = int(verdict.get('inconclusive_checks') or 0)
            id_counts = rep.get('identity_summary') or rep.get('identity_counts') or {}
            if isinstance(id_counts, dict) and id_counts:
                unchanged_total = (
                    int(id_counts.get('unchanged_count') or 0)
                    + int(id_counts.get('quick_match_count') or 0)
                    + int(id_counts.get('relocated_unchanged_count') or 0)
                    + int(id_counts.get('relocated_quick_match_count') or 0)
                    + int(id_counts.get('inherited_count') or 0)
                    + int(id_counts.get('initial_count') or 0)
                )
                summary_line = (
                    f"实质变更 {int(id_counts.get('modified_count') or 0)} · "
                    f"新增 {int(id_counts.get('truly_new_count') or 0)} · "
                    f"未变化/沿用 {unchanged_total}"
                )
            else:
                summary_line = f'{q_text}（失败 {failed_checks} · 无法判定 {inconclusive_checks}）'
            for chk in rep.get('checks') or ():
                if not isinstance(chk, dict):
                    continue
                cid = str(chk.get('check_id') or '')
                check_items.append({
                    'check_id': cid,
                    'title': canonical_rule_title(cid),
                    'result': str(chk.get('result') or ''),
                    'detail': str(chk.get('detail') or ''),
                })
        except (OSError, ValueError, TypeError):
            pass

    # Effective members (latest rev) & revision history
    hist = _history(folder, library, business_ip=ip)
    members_out: list[dict[str, str]] = []
    if hist:
        latest_views = hist[-1][2].get('views') or {}
        for (v, rel_p), src_ver in sorted(_flat(latest_views).items()):
            members_out.append({'view': v, 'path': rel_p, 'version': src_ver})

    revisions_out: list[dict[str, Any]] = []
    for _, _, row in reversed(hist):
        rev = str(row.get('revision') or '')
        m_cnt = len(_flat(row.get('views') or {}))
        r_chk = _find_latest_check_json(folder, library, rev, ip)
        r_qtext = '待检查'
        r_qcls = 'tag-muted'
        r_h = None
        r_x = None
        if r_chk is not None and r_chk.is_file():
            try:
                r_rep = read_json_readonly(r_chk, 'check_result_path')
                r_vd = evaluate_check_verdict(r_rep)
                r_qtext = str(r_vd.get('text') or r_vd.get('quality_text') or '已检查')
                r_qcls = _quality_tag_cls(r_vd.get('code') or r_vd.get('quality_code'))
            except (OSError, ValueError, TypeError):
                pass
            ch = _companion_path(r_chk, folder, '.html')
            cx = _companion_path(r_chk, folder, '.xlsx')
            r_h = _rel_href(href_base_dir, ch) if ch.is_file() else None
            r_x = _rel_href(href_base_dir, cx) if cx.is_file() else None
        revisions_out.append({
            'revision': rev,
            'member_count': m_cnt,
            'is_accepted': bool(accepted_rev and rev == accepted_rev),
            'quality_text': r_qtext,
            'quality_cls': r_qcls,
            'check_html_href': r_h,
            'check_excel_href': r_x,
        })

    # Cross-revision Evolution Matrix (reads cached facts only, bounded rows for instant browser perf)
    evo_adapted = {'revisions': [], 'macros': [], 'cells': [], 'corners': []}
    if (folder / 'file_index.json').is_file() and hist:
        try:
            raw_matrix = build_evolution_matrix(root, vendor, library, business_ip=ip, max_rows=500)
            evo_adapted = _adapt_evolution_for_portal(raw_matrix)
        except Exception as exc:  # noqa: BLE001
            _LOG.warning('Static portal evolution matrix skipped (%s/%s): %s', vendor, library, exc)

    return {
        'vendor': vendor,
        'library': library,
        'business_ip': ip,
        'ip_type': ip_type,
        'latest_revision': latest_rev,
        'accepted_revision': accepted_rev,
        'revision_count': revision_count,
        'quality_code': q_code,
        'quality_text': q_text,
        'failed_checks': failed_checks,
        'inconclusive_checks': inconclusive_checks,
        'summary_line': summary_line,
        'generated_at': generated_at,
        'back_index_href': back_index_href,
        'check_html_href': _rel_href(href_base_dir, artifacts.get('check_html')),
        'check_excel_href': _rel_href(href_base_dir, artifacts.get('check_xlsx')),
        'overall_html_href': _rel_href(href_base_dir, artifacts.get('overall_html')),
        'overall_excel_href': _rel_href(href_base_dir, artifacts.get('overall_xlsx')),
        'timeline_excel_href': _rel_href(href_base_dir, artifacts.get('timeline_xlsx')),
        'check_items': check_items,
        'evolution': evo_adapted,
        'members': members_out,
        'revisions': revisions_out,
    }


def _track_fingerprint(
    folder: Path,
    latest_rev: str | None,
    accepted_rev: str | None,
    artifacts: dict[str, Path | None],
) -> str:
    idx_p = folder / 'file_index.json'
    parts = [
        _PORTAL_TEMPLATE_VER,
        str(latest_rev or ''),
        str(accepted_rev or ''),
        str(idx_p.stat().st_mtime_ns if idx_p.is_file() else 0),
    ]
    for k in ('check_json', 'check_html', 'check_xlsx', 'overall_json', 'overall_html', 'overall_xlsx', 'timeline_xlsx'):
        p = artifacts.get(k)
        parts.append(f'{p.name}:{p.stat().st_mtime_ns}' if p is not None and p.is_file() else '')
    return '|'.join(parts)


def _load_manifest(root: Path) -> dict[str, Any]:
    mp = root / _MANIFEST_NAME
    if not mp.is_file() or mp.is_symlink():
        return {'template_version': _PORTAL_TEMPLATE_VER, 'tracks': {}}
    try:
        doc = json.loads(mp.read_text(encoding='utf-8'))
        if isinstance(doc, dict) and isinstance(doc.get('tracks'), dict):
            return doc
    except (OSError, ValueError, TypeError):
        pass
    return {'template_version': _PORTAL_TEMPLATE_VER, 'tracks': {}}


def _build_search_index_js(
    root: Path,
    detail_href_by_key: dict[tuple[str, str, str], str],
    generated_at: str,
) -> tuple[str, dict[str, int]]:
    """Build external `portal_search_index.js` from SQLite catalog (0 RAW scans, 100% file:// compatible)."""
    obj_res = query_catalog_objects(root, latest_only=True, limit=_MAX_SEARCH_OBJECTS + 1, offset=0)
    cor_res = query_catalog_corners(root, latest_only=True, limit=_MAX_SEARCH_CORNERS + 1, offset=0)

    obj_items = obj_res.get('items') or []
    cor_items = cor_res.get('items') or []
    obj_trunc = len(obj_items) > _MAX_SEARCH_OBJECTS
    cor_trunc = len(cor_items) > _MAX_SEARCH_CORNERS

    objects_compact = []
    for it in obj_items[:_MAX_SEARCH_OBJECTS]:
        v = str(it.get('vendor') or '')
        lib = str(it.get('library') or '')
        ip = str(it.get('business_ip') or '')
        href = detail_href_by_key.get((v, lib, ip)) or detail_href_by_key.get((v, lib, '')) or ''
        objects_compact.append([
            v,
            lib,
            ip,
            str(it.get('object_type') or ''),
            str(it.get('object_name') or ''),
            str(it.get('view') or ''),
            str(it.get('revision') or ''),
            href,
        ])

    corners_compact = []
    for it in cor_items[:_MAX_SEARCH_CORNERS]:
        v = str(it.get('vendor') or '')
        lib = str(it.get('library') or '')
        ip = str(it.get('business_ip') or '')
        href = detail_href_by_key.get((v, lib, ip)) or detail_href_by_key.get((v, lib, '')) or ''
        pvt_tokens = ' '.join(
            str(x) for x in (it.get('process'), it.get('voltage'), it.get('temperature'), it.get('rc_corner')) if x
        )
        corners_compact.append([
            v,
            lib,
            ip,
            str(it.get('view') or ''),
            pvt_tokens,
            str(it.get('path') or ''),
            str(it.get('revision') or ''),
            href,
        ])

    payload = {
        'generated_at': generated_at,
        'objects': objects_compact,
        'corners': corners_compact,
        'truncated': {'objects': obj_trunc, 'corners': cor_trunc},
    }
    js_text = 'window.__PORTAL_SEARCH_INDEX__=' + _safe_json_for_script(payload) + ';\n'
    return js_text, {'objects': len(objects_compact), 'corners': len(corners_compact)}


def _build_formal_section(
    root: Path,
    detail_href_by_key: dict[tuple[str, str, str], str],
    *,
    ensure_reports: bool,
    materialized: list[str],
    out_root: Path,
    bundle_dir: Path | None = None,
) -> dict[str, Any]:
    """Build read-only Formal (NL) portal data + materialize missing Formal check HTML/Excel & catalog Excel."""
    try:
        ov = build_formal_stage_overview(root)
    except Exception as exc:  # noqa: BLE001
        _LOG.warning('Static portal formal overview skipped: %s', exc)
        return {'has_formal': False}
    if not ov.get('has_formal'):
        return {'has_formal': False}

    # Materialize formal_catalog.xlsx
    cat_xlsx = root / 'formal_catalog.xlsx'
    if ensure_reports:
        try:
            assets = query_formal_assets(root, nl_version=ov.get('nl_version'), include_external=False, limit=None)
            render_formal_stage_catalog_excel(ov, assets, cat_xlsx)
            materialized.append(str(cat_xlsx))
        except Exception as exc:  # noqa: BLE001
            _LOG.warning('Static portal formal_catalog.xlsx skipped: %s', exc)

    target_cat_xlsx = cat_xlsx
    if bundle_dir is not None and cat_xlsx.is_file():
        target_cat_xlsx = bundle_dir / 'formal_catalog.xlsx'
        shutil.copy2(cat_xlsx, target_cat_xlsx)

    libs_out: list[dict[str, Any]] = []
    for row in ov.get('libraries') or ():
        v = str(row.get('vendor') or '')
        lib = str(row.get('library') or '')
        folder = library_folder(root, v, lib)
        chk = row.get('latest_check') or {}
        fc_name = chk.get('check_name')
        fc_html: Path | None = None
        fc_xlsx: Path | None = None
        if fc_name:
            try:
                cp = resolve_check_file(folder, fc_name)
                cand_h = cp.with_suffix('.html')
                cand_x = cp.with_suffix('.xlsx')
                if ensure_reports and not cand_h.is_file():
                    render_html_from_formal_check(root, v, lib, cp.name, html_path=cand_h)
                    materialized.append(str(cand_h))
                if ensure_reports and not cand_x.is_file():
                    render_excel_from_formal_check(root, v, lib, cp.name, excel_path=cand_x)
                    materialized.append(str(cand_x))
                fc_html = cand_h if cand_h.is_file() else None
                fc_xlsx = cand_x if cand_x.is_file() else None
            except Exception as exc:  # noqa: BLE001
                _LOG.warning('Static portal formal report materialize skipped (%s/%s): %s', v, lib, exc)

        if bundle_dir is not None:
            b_sub = bundle_dir / 'libs' / f'{v}__{lib}'
            b_sub.mkdir(parents=True, exist_ok=True)
            if fc_html is not None and fc_html.is_file():
                dst = b_sub / 'formal_check.html'
                shutil.copy2(fc_html, dst)
                fc_html = dst
            if fc_xlsx is not None and fc_xlsx.is_file():
                dst = b_sub / 'formal_check.xlsx'
                shutil.copy2(fc_xlsx, dst)
                fc_xlsx = dst

        promo = row.get('promotion') or {}
        libs_out.append({
            'vendor': v,
            'library': lib,
            'ip_type': row.get('ip_type') or '',
            'latest_snapshot_id': row.get('latest_snapshot_id') or '',
            'snapshot_count': int(row.get('snapshot_count') or 0),
            'file_count': int(row.get('file_count') or 0),
            'quality_code': chk.get('quality_code') or '',
            'quality_text': chk.get('quality_text') or '待体检',
            'promotion_status': promo.get('status') or '',
            'promotion_label': promo.get('label') or '—',
            'formal_html_href': _rel_href(out_root, fc_html),
            'formal_excel_href': _rel_href(out_root, fc_xlsx),
            'raw_detail_href': detail_href_by_key.get((v, lib, '')) or next(
                (href for (dv, dlib, _), href in detail_href_by_key.items() if dv == v and dlib == lib),
                None,
            ),
        })

    return {
        'has_formal': True,
        'nl_version': ov.get('nl_version') or '',
        'totals': ov.get('totals') or {},
        'catalog_excel_href': _rel_href(out_root, target_cat_xlsx) if target_cat_xlsx.is_file() else None,
        'libraries': libs_out,
    }


def build_static_portal(
    work: Path | str,
    *,
    changed_libs: set[tuple[str, str]] | list[tuple[str, str]] | None = None,
    ensure_reports: bool = True,
    bundle_out: Path | str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Incrementally build or update the static HTML portal (`<work>/index.html` or portable `bundle_out`)."""
    t0 = time.perf_counter()
    root = Path(work).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f'工作目录不存在: {root}')

    bundle_dir = Path(bundle_out).expanduser().resolve() if bundle_out else None
    if bundle_dir is not None:
        bundle_dir.mkdir(parents=True, exist_ok=True)
    out_root = bundle_dir if bundle_dir is not None else root

    generated_at = utc_text()
    manifest = _load_manifest(root)
    old_track_fps: dict[str, str] = manifest.get('tracks') or {}
    new_track_fps: dict[str, str] = {}
    dirty_filter = {(str(v), str(lib)) for v, lib in changed_libs} if changed_libs else None

    status = refresh_status(root, limit=1)
    query = PathDataQuery(root)
    tracks_raw = query.list_tracks(include_checks=True).get('tracks') or []
    lib_meta_map = {(it['vendor'], it['library']): it for it in (status.get('libraries') or ())}

    materialized: list[str] = []
    details_rendered = 0
    details_skipped = 0
    tracks_summary: list[dict[str, Any]] = []
    detail_href_by_key: dict[tuple[str, str, str], str] = {}

    for tr in tracks_raw:
        vendor = str(tr.get('vendor') or '')
        library = str(tr.get('library') or '')
        ip = _norm_business_ip(tr.get('business_ip'))
        folder = library_folder(root, vendor, library)
        if not folder.is_dir():
            continue

        tkey = f'{vendor}/{library}::{ip}' if ip else f'{vendor}/{library}'
        latest_rev = tr.get('latest_revision')
        accepted_rev = tr.get('accepted_revision')
        lib_meta = lib_meta_map.get((vendor, library)) or {}
        rev_cnt = int(tr.get('revision_count') or lib_meta.get('revision_count') or 0)
        deliv_cnt = int(lib_meta.get('delivery_count') or 0)
        ip_type = tr.get('ip_type') or lib_meta.get('ip_type') or ''

        # Determine if we should inspect & materialize reports for this track
        in_dirty_scope = force or bundle_dir is not None or dirty_filter is None or (vendor, library) in dirty_filter
        detail_file = folder / portal_detail_filename(ip)
        need_materialize = ensure_reports and (in_dirty_scope or not detail_file.is_file())

        artifacts = _ensure_track_reports(
            root, folder, vendor, library,
            business_ip=ip,
            latest_rev=latest_rev,
            ensure_reports=need_materialize,
            materialized=materialized,
        )
        fp = _track_fingerprint(folder, latest_rev, accepted_rev, artifacts)
        new_track_fps[tkey] = fp

        if bundle_dir is not None:
            slug = f'{vendor}__{library}__{ip}' if ip else f'{vendor}__{library}'
            b_dir = bundle_dir / 'libs' / slug
            b_dir.mkdir(parents=True, exist_ok=True)
            b_arts: dict[str, Path | None] = dict(artifacts)
            for k, dst_name in (
                ('check_html', 'latest_check.html'),
                ('check_xlsx', 'latest_check.xlsx'),
                ('overall_html', 'latest_overall.html'),
                ('overall_xlsx', 'latest_overall.xlsx'),
                ('timeline_xlsx', 'timeline.xlsx'),
            ):
                src_p = artifacts.get(k)
                if src_p is not None and src_p.is_file():
                    dst_p = b_dir / dst_name
                    shutil.copy2(src_p, dst_p)
                    b_arts[k] = dst_p
                else:
                    b_arts[k] = None
            b_detail = b_dir / 'detail.html'
            d_model = _build_track_detail_model(
                root, folder, vendor, library,
                business_ip=ip,
                ip_type=ip_type,
                latest_rev=latest_rev,
                accepted_rev=accepted_rev,
                revision_count=rev_cnt,
                artifacts=b_arts,
                generated_at=generated_at,
                back_index_href='../../index.html',
                href_base_dir=b_dir,
                ensure_reports=False,
            )
            _write_text_atomic(b_detail, render_portal_detail_html(d_model))
            details_rendered += 1
            eff_detail_path = b_detail
            eff_arts = b_arts
        else:
            need_render_detail = force or (not detail_file.is_file()) or (old_track_fps.get(tkey) != fp)
            if need_render_detail:
                d_model = _build_track_detail_model(
                    root, folder, vendor, library,
                    business_ip=ip,
                    ip_type=ip_type,
                    latest_rev=latest_rev,
                    accepted_rev=accepted_rev,
                    revision_count=rev_cnt,
                    artifacts=artifacts,
                    generated_at=generated_at,
                    back_index_href='../../../index.html',
                    href_base_dir=folder,
                    ensure_reports=False,
                )
                _write_text_atomic(detail_file, render_portal_detail_html(d_model))
                details_rendered += 1
            else:
                details_skipped += 1
            eff_detail_path = detail_file
            eff_arts = artifacts

        detail_href = _rel_href(out_root, eff_detail_path) or ''
        detail_href_by_key[(vendor, library, ip or '')] = detail_href

        lchk = tr.get('latest_check') or {}
        q_code = str(lchk.get('quality_code') or '')
        q_text = str(lchk.get('quality_text') or ('待检查' if not q_code else q_code))
        failed_c = int(lchk.get('failed_checks') or 0)
        inc_c = int(lchk.get('inconclusive_checks') or 0)
        upd_at = str(lchk.get('run_at') or lib_meta.get('latest_delivery_at') or '')
        if not upd_at:
            ts_src = artifacts.get('check_json') or (folder / 'file_index.json')
            if ts_src is not None and ts_src.is_file():
                try:
                    upd_at = utc_text(datetime.fromtimestamp(ts_src.stat().st_mtime, tz=timezone.utc))
                except OSError:
                    upd_at = ''

        tracks_summary.append({
            'vendor': vendor,
            'library': library,
            'business_ip': ip or '',
            'ip_type': ip_type,
            'latest_revision': latest_rev or '',
            'accepted_revision': accepted_rev or '',
            'revision_count': rev_cnt,
            'delivery_count': deliv_cnt,
            'quality_code': q_code,
            'quality_text': q_text,
            'failed_checks': failed_c,
            'inconclusive_checks': inc_c,
            'updated_at': upd_at,
            'detail_href': detail_href,
            'check_html_href': _rel_href(out_root, eff_arts.get('check_html')),
            'check_excel_href': _rel_href(out_root, eff_arts.get('check_xlsx')),
            'overall_html_href': _rel_href(out_root, eff_arts.get('overall_html')),
            'timeline_excel_href': _rel_href(out_root, eff_arts.get('timeline_xlsx')),
        })

    # Workspace-level overview.xlsx
    ov_xlsx = root / 'overview.xlsx'
    if ensure_reports and (force or details_rendered > 0 or not ov_xlsx.is_file()):
        try:
            render_work_overview_excel(root, ov_xlsx, overwrite=True)
            materialized.append(str(ov_xlsx))
        except Exception as exc:  # noqa: BLE001
            _LOG.warning('Static portal overview.xlsx skipped: %s', exc)
    target_ov_xlsx = ov_xlsx
    if bundle_dir is not None and ov_xlsx.is_file():
        target_ov_xlsx = bundle_dir / 'overview.xlsx'
        shutil.copy2(ov_xlsx, target_ov_xlsx)

    # External search index JS (`portal_search_index.js`)
    search_js_text, search_counts = _build_search_index_js(root, detail_href_by_key, generated_at)
    search_js_path = out_root / _SEARCH_JS_NAME
    _write_text_atomic(search_js_path, search_js_text)

    # Formal NL section
    formal_data = _build_formal_section(
        root,
        detail_href_by_key,
        ensure_reports=ensure_reports,
        materialized=materialized,
        out_root=out_root,
        bundle_dir=bundle_dir,
    )

    # Aggregate KPIs
    pass_cnt = sum(1 for t in tracks_summary if t['quality_code'] in ('SCOPE_PASS', 'PASS'))
    fail_cnt = sum(1 for t in tracks_summary if t['quality_code'] in ('FAIL', 'CORRUPT'))
    warn_cnt = sum(1 for t in tracks_summary if t['quality_code'] in ('PARTIAL', 'INCONCLUSIVE', 'WARN'))
    unchecked_cnt = sum(1 for t in tracks_summary if not t['quality_code'])
    acc_cnt = sum(1 for t in tracks_summary if t['accepted_revision'])
    latest_acc_cnt = sum(1 for t in tracks_summary if t['accepted_revision'] and t['accepted_revision'] == t['latest_revision'])

    index_model = {
        'work_name': root.name,
        'generated_at': generated_at,
        'overview_excel_href': _rel_href(out_root, target_ov_xlsx) if target_ov_xlsx.is_file() else None,
        'search_index_href': _SEARCH_JS_NAME,
        'vendors': sorted({t['vendor'] for t in tracks_summary if t['vendor']}),
        'ip_types': sorted({t['ip_type'] for t in tracks_summary if t['ip_type']}),
        'totals': {
            'vendors': int((status.get('totals') or {}).get('vendors') or len({t['vendor'] for t in tracks_summary})),
            'libraries': int((status.get('totals') or {}).get('libraries') or len({(t['vendor'], t['library']) for t in tracks_summary})),
            'tracks': len(tracks_summary),
            'revisions': int((status.get('totals') or {}).get('revisions') or 0),
            'pass_tracks': pass_cnt,
            'fail_tracks': fail_cnt,
            'warn_tracks': warn_cnt,
            'unchecked_tracks': unchecked_cnt,
            'accepted_tracks': acc_cnt,
            'latest_accepted_tracks': latest_acc_cnt,
        },
        'tracks': tracks_summary,
        'formal': formal_data,
    }

    index_path = out_root / 'index.html'
    _write_text_atomic(index_path, render_portal_index_html(index_model))

    if bundle_dir is None:
        write_atomic(root / _MANIFEST_NAME, {
            'template_version': _PORTAL_TEMPLATE_VER,
            'generated_at': generated_at,
            'tracks': new_track_fps,
            'search_counts': search_counts,
            'has_formal': bool(formal_data.get('has_formal')),
        })

    elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
    return {
        'state': 'SUCCEEDED',
        'work': str(root),
        'output_root': str(out_root),
        'index_html': str(index_path),
        'search_index_js': str(search_js_path),
        'overview_excel': str(target_ov_xlsx) if target_ov_xlsx.is_file() else None,
        'has_formal': bool(formal_data.get('has_formal')),
        'tracks_total': len(tracks_summary),
        'details_rendered': details_rendered,
        'details_skipped': details_skipped,
        'reports_materialized': len(materialized),
        'search_counts': search_counts,
        'elapsed_ms': elapsed_ms,
        'generated_at': generated_at,
    }


# ---------------------------------------------------------------------------
# Debounced Background Auto-Sync Controller (for Web workbench operations)
# ---------------------------------------------------------------------------

class _PortalAutoSyncCoordinator:
    """Coalescing debounced background worker per work directory (never blocks Web requests)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._enabled_works: set[str] = set()
        self._pending_libs: dict[str, set[tuple[str, str]]] = {}
        self._full_flags: dict[str, bool] = {}
        self._timers: dict[str, threading.Timer] = {}
        self._running: set[str] = set()
        self._done_events: dict[str, threading.Event] = {}
        self._status: dict[str, dict[str, Any]] = {}

    def enable(self, work: Path | str) -> None:
        key = str(Path(work).expanduser().resolve())
        with self._lock:
            self._enabled_works.add(key)

    def disable(self, work: Path | str, *, wait: bool = False) -> None:
        key = str(Path(work).expanduser().resolve())
        with self._lock:
            self._enabled_works.discard(key)
            t = self._timers.pop(key, None)
            if t is not None:
                t.cancel()
            self._pending_libs.pop(key, None)
            self._full_flags.pop(key, None)
            ev = self._done_events.get(key) if key in self._running else None
        if wait and ev is not None:
            ev.wait(timeout=10.0)

    def schedule(
        self,
        work: Path | str,
        vendor: str | None = None,
        library: str | None = None,
        *,
        debounce_sec: float = 2.0,
        only_if_enabled: bool = True,
    ) -> bool:
        key = str(Path(work).expanduser().resolve())
        with self._lock:
            if only_if_enabled and key not in self._enabled_works:
                return False
            if vendor and library:
                self._pending_libs.setdefault(key, set()).add((str(vendor), str(library)))
            else:
                self._full_flags[key] = True
            prev = self._timers.pop(key, None)
            if prev is not None:
                prev.cancel()
            delay = max(0.05, float(debounce_sec))
            timer = threading.Timer(delay, self._run_worker, args=(key,))
            timer.daemon = True
            self._timers[key] = timer
            timer.start()
            return True

    def _run_worker(self, key: str) -> None:
        with self._lock:
            self._timers.pop(key, None)
            if key not in self._enabled_works:
                return
            if key in self._running:
                # Re-schedule shortly so coalesced changes after current run are never lost
                timer = threading.Timer(1.0, self._run_worker, args=(key,))
                timer.daemon = True
                self._timers[key] = timer
                timer.start()
                return
            is_full = self._full_flags.pop(key, False)
            dirty = self._pending_libs.pop(key, set())
            self._running.add(key)
            ev = threading.Event()
            self._done_events[key] = ev
            self._status[key] = {**self._status.get(key, {}), 'in_progress': True}

        try:
            work_path = Path(key)
            if not work_path.is_dir():
                return
            res = build_static_portal(
                work_path,
                changed_libs=None if is_full or not dirty else dirty,
                ensure_reports=True,
            )
            with self._lock:
                self._status[key] = {
                    'in_progress': False,
                    'last_synced_at': res.get('generated_at'),
                    'last_error': None,
                    'elapsed_ms': res.get('elapsed_ms'),
                    'tracks_total': res.get('tracks_total'),
                    'details_rendered': res.get('details_rendered'),
                }
        except Exception as exc:  # noqa: BLE001
            _LOG.warning('Background static portal sync failed for %s: %s', key, exc)
            with self._lock:
                self._status[key] = {
                    **self._status.get(key, {}),
                    'in_progress': False,
                    'last_error': str(exc),
                }
        finally:
            with self._lock:
                self._running.discard(key)
                done_ev = self._done_events.pop(key, None)
                if done_ev is not None:
                    done_ev.set()

    def status(self, work: Path | str) -> dict[str, Any]:
        root = Path(work).expanduser().resolve()
        key = str(root)
        with self._lock:
            st = dict(self._status.get(key) or {})
            st['auto_enabled'] = key in self._enabled_works
            st['pending'] = key in self._timers or bool(self._pending_libs.get(key))
        index_p = root / 'index.html'
        st['index_exists'] = index_p.is_file()
        st['index_path'] = str(index_p)
        if not st.get('last_synced_at'):
            mf = _load_manifest(root)
            if mf.get('generated_at'):
                st['last_synced_at'] = mf['generated_at']
        return st


_AUTO_SYNC = _PortalAutoSyncCoordinator()


def enable_auto_portal_sync(work: Path | str) -> None:
    _AUTO_SYNC.enable(work)


def disable_auto_portal_sync(work: Path | str, *, wait: bool = False) -> None:
    _AUTO_SYNC.disable(work, wait=wait)


def schedule_portal_sync(
    work: Path | str,
    vendor: str | None = None,
    library: str | None = None,
    *,
    debounce_sec: float = 2.0,
    only_if_enabled: bool = True,
) -> bool:
    return _AUTO_SYNC.schedule(
        work,
        vendor,
        library,
        debounce_sec=debounce_sec,
        only_if_enabled=only_if_enabled,
    )


def portal_sync_status(work: Path | str) -> dict[str, Any]:
    return _AUTO_SYNC.status(work)
