"""Zero-RAW-scan file-type count evolution model & self-contained SVG line-chart renderer.

X-axis: RAW Delivery Time & Version (`YYYY-MM-DD · <raw_delivery_version>`).
Y-axis: Actual delivered file count per View in each RAW package (`LIBERTY`, `DB`, `LEF`, `GDS`, `VERILOG`, `CDL`, `DOC`, ...).
Strictly Layer 5 (`reporting/`): zero external JS/CDN dependencies, works identically online and offline.
"""
from __future__ import annotations

from collections import Counter
from html import escape
import math
import re

_DATE8_RE = re.compile(r'(20\d{2})[-_./]?(0[1-9]|1[0-2])[-_./]?(0[1-9]|[12]\d|3[01])')

_VIEW_COLORS = (
    '#0d5659',  # deep teal
    '#2563eb',  # royal blue
    '#d97706',  # amber
    '#dc2626',  # crimson
    '#7c3aed',  # violet
    '#059669',  # emerald
    '#0891b2',  # cyan
    '#db2777',  # magenta
    '#475569',  # slate
    '#65a30d',  # lime
)


def _extract_date_from_version(ver: str) -> str:
    m = _DATE8_RE.search(str(ver or ''))
    if m:
        return f'{m.group(1)}-{m.group(2)}-{m.group(3)}'
    return ''


def _short_x_ver(ver: str, limit: int = 18) -> str:
    s = str(ver or '')
    if len(s) <= limit:
        return s
    return s[: limit - 1] + '…'


def build_view_count_trend(index: dict | None) -> dict:
    """Compute per-RAW-delivery file counts & deltas by View purely from saved `file_index.json`."""
    if not isinstance(index, dict):
        return {'has_data': False, 'basis': 'RAW', 'views': [], 'view_colors': {}, 'points': []}

    views_map = index.get('views') or {}
    if not isinstance(views_map, dict):
        return {'has_data': False, 'basis': 'RAW', 'views': [], 'view_colors': {}, 'points': []}

    # Build ordered list of RAW deliveries from `index['deliveries']`
    deliveries_ordered: list[str] = []
    deliv_date: dict[str, str] = {}
    for d in index.get('deliveries') or ():
        if isinstance(d, dict):
            ver = str(d.get('version') or '')
            if not ver:
                continue
            if ver not in deliv_date:
                deliveries_ordered.append(ver)
            d_str = (
                str(d.get('version_date') or '')[:10]
                or _extract_date_from_version(ver)
                or str(d.get('observed_at') or d.get('registered_at') or '')[:10]
            )
            deliv_date[ver] = d_str
        elif isinstance(d, str) and d:
            if d not in deliv_date:
                deliveries_ordered.append(d)
                deliv_date[d] = _extract_date_from_version(d)

    # Count actual files delivered in each RAW version via `views[view][path]['raw']`
    raw_counts: dict[str, Counter] = {v: Counter() for v in deliveries_ordered}
    # Optional best-effort mapping from RAW delivery version -> earliest effective revision mentioning it
    ver_to_rev: dict[str, str] = {}
    for view_name, group in views_map.items():
        if not isinstance(group, dict):
            continue
        v_up = str(view_name).upper()
        for row in group.values():
            if not isinstance(row, dict):
                continue
            for entry in row.get('raw') or ():
                if not isinstance(entry, dict):
                    continue
                ver = str(entry.get('version') or '')
                if not ver:
                    continue
                if ver not in raw_counts:
                    raw_counts[ver] = Counter()
                    deliveries_ordered.append(ver)
                    deliv_date.setdefault(ver, _extract_date_from_version(ver))
                raw_counts[ver][v_up] += 1
            for eff in row.get('effective') or ():
                if isinstance(eff, dict):
                    ev = str(eff.get('version') or '')
                    er = str(eff.get('revision') or '')
                    if ev and er and ev not in ver_to_rev:
                        ver_to_rev[ev] = er

    # Filter out deliveries with zero raw files only if we have other deliveries with data, otherwise keep order
    active_deliveries = [ver for ver in deliveries_ordered if sum(raw_counts[ver].values()) > 0]
    if not active_deliveries:
        return {'has_data': False, 'basis': 'RAW', 'views': [], 'view_colors': {}, 'points': []}

    all_views = sorted(
        {v for ver in active_deliveries for v in raw_counts[ver]},
        key=lambda v: (-max((raw_counts[ver].get(v, 0) for ver in active_deliveries), default=0), v),
    )
    if not all_views:
        return {'has_data': False, 'basis': 'RAW', 'views': [], 'view_colors': {}, 'points': []}

    view_colors = {v: _VIEW_COLORS[i % len(_VIEW_COLORS)] for i, v in enumerate(all_views)}

    points: list[dict] = []
    prev_counts: Counter | None = None
    prev_total: int | None = None
    for ver in active_deliveries:
        cnt = raw_counts[ver]
        time_lbl = deliv_date.get(ver) or _extract_date_from_version(ver) or ''
        x_label = f'{time_lbl} · {ver}' if time_lbl else ver
        counts_dict = {v: int(cnt.get(v, 0)) for v in all_views}
        total = sum(counts_dict.values())
        if prev_counts is None:
            deltas_dict = {v: None for v in all_views}
            total_delta = None
        else:
            deltas_dict = {v: counts_dict[v] - int(prev_counts.get(v, 0)) for v in all_views}
            total_delta = total - (prev_total or 0)
        points.append({
            'version': ver,
            'revision': ver,  # alias for display templates reading `revision`
            'source_version': ver,
            'mapped_revision': ver_to_rev.get(ver, ''),
            'time_label': time_lbl,
            'x_label': x_label,
            'counts': counts_dict,
            'deltas': deltas_dict,
            'total': total,
            'total_delta': total_delta,
        })
        prev_counts = cnt
        prev_total = total

    return {
        'has_data': True,
        'basis': 'RAW',
        'views': all_views,
        'view_colors': view_colors,
        'points': points,
    }


def _nice_y_max(max_val: int) -> tuple[int, int]:
    """Return `(y_max, tick_count)` with crisp integer grid steps."""
    if max_val <= 4:
        return max(4, max_val), max(4, max_val)
    raw_step = max_val / 4.0
    mag = 10 ** math.floor(math.log10(raw_step))
    norm = raw_step / mag
    if norm <= 1.0:
        step = 1 * mag
    elif norm <= 2.0:
        step = 2 * mag
    elif norm <= 2.5:
        step = int(2.5 * mag) if mag >= 10 else 3 * mag
    elif norm <= 5.0:
        step = 5 * mag
    else:
        step = 10 * mag
    step = max(1, int(step))
    ticks = max(2, int(math.ceil(max_val / step)))
    return step * ticks, ticks


def render_view_trend_svg(trend: dict, *, svg_id: str = 'vt-svg') -> str:
    """Render a self-contained responsive SVG line chart (X: Time & Revision, Y: File Count per View)."""
    if not isinstance(trend, dict) or not trend.get('has_data'):
        return ''
    points = trend.get('points') or []
    views = trend.get('views') or []
    colors = trend.get('view_colors') or {}
    if not points or not views:
        return ''

    w, h = 920, 275
    pad_l, pad_r, pad_t, pad_b = 72, 72, 18, 56
    plot_w = w - pad_l - pad_r
    plot_h = h - pad_t - pad_b

    max_v = max((p['counts'].get(v, 0) for p in points for v in views), default=0)
    y_max, n_ticks = _nice_y_max(max_v)

    n_pts = len(points)
    if n_pts == 1:
        xs = [pad_l + plot_w / 2.0]
    else:
        step_x = plot_w / float(n_pts - 1)
        xs = [pad_l + i * step_x for i in range(n_pts)]

    def _y(val: int) -> float:
        return pad_t + plot_h - (float(val) / float(y_max)) * plot_h

    svg_parts: list[str] = [
        f'<svg id="{escape(svg_id)}" viewBox="0 0 {w} {h}" role="img" '
        f'aria-label="各文件类型数量随时间与版本变化折线图" '
        f'style="width:100%;height:auto;display:block;max-height:300px;background:#fff">',
    ]

    # Horizontal grid + Y labels
    for i in range(n_ticks + 1):
        val = int(round(y_max * i / n_ticks))
        yy = _y(val)
        stroke = '#cbd5e1' if i == 0 else '#eef2f6'
        svg_parts.append(f'<line x1="{pad_l}" y1="{yy:.1f}" x2="{w - pad_r}" y2="{yy:.1f}" stroke="{stroke}" stroke-width="1"/>')
        svg_parts.append(
            f'<text x="{pad_l - 8}" y="{yy + 4:.1f}" text-anchor="end" '
            f'fill="#64748b" font-size="11" font-family="ui-monospace,Menlo,Consolas,monospace">{val}</text>'
        )

    # Vertical guides & X-axis labels (Time + Revision stacked; smart thinning for dense timelines)
    label_stride = max(1, int(math.ceil(n_pts / 10.0)))
    for i, pt in enumerate(points):
        xx = xs[i]
        svg_parts.append(f'<line x1="{xx:.1f}" y1="{pad_t}" x2="{xx:.1f}" y2="{pad_t + plot_h}" stroke="#f3f4f6" stroke-width="1"/>')
        if i % label_stride == 0 or i == n_pts - 1:
            t_lbl = pt.get('time_label') or ''
            ver_full = pt.get('version') or pt.get('revision') or ''
            ver_lbl = _short_x_ver(ver_full, 18)
            if t_lbl:
                svg_parts.append(
                    f'<text x="{xx:.1f}" y="{pad_t + plot_h + 18}" text-anchor="middle" fill="#475569" font-size="10.5" '
                    f'font-family="ui-monospace,Menlo,Consolas,monospace">'
                    f'<title>{escape(pt.get("x_label") or ver_full)}</title>'
                    f'<tspan x="{xx:.1f}" dy="0">{escape(t_lbl)}</tspan>'
                    f'<tspan x="{xx:.1f}" dy="14" font-weight="600" fill="#111827">{escape(ver_lbl)}</tspan>'
                    f'</text>'
                )
            else:
                svg_parts.append(
                    f'<text x="{xx:.1f}" y="{pad_t + plot_h + 22}" text-anchor="middle" fill="#111827" font-size="11" font-weight="600" '
                    f'font-family="ui-monospace,Menlo,Consolas,monospace"><title>{escape(ver_full)}</title>{escape(ver_lbl)}</text>'
                )

    # Series polylines & data points
    for v in views:
        col = colors.get(v, '#0d5659')
        coords = [(xs[i], _y(pt['counts'].get(v, 0))) for i, pt in enumerate(points)]
        pts_attr = ' '.join(f'{x:.1f},{y:.1f}' for x, y in coords)
        group_bits = [f'<g class="vt-series" data-view="{escape(v)}">']
        if len(coords) >= 2:
            group_bits.append(
                f'<polyline fill="none" stroke="{col}" stroke-width="2.2" '
                f'stroke-linejoin="round" stroke-linecap="round" points="{pts_attr}"/>'
            )
        for i, (cx, cy) in enumerate(coords):
            pt = points[i]
            val = pt['counts'].get(v, 0)
            dv = pt['deltas'].get(v)
            d_txt = '' if dv is None else (f' ({dv:+d})' if dv != 0 else ' (±0)')
            tip = f'{pt["x_label"]} | {v}: {val} 份{d_txt}'
            group_bits.append(
                f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="3.8" fill="#fff" stroke="{col}" stroke-width="2">'
                f'<title>{escape(tip)}</title></circle>'
            )
        group_bits.append('</g>')
        svg_parts.append(''.join(group_bits))

    svg_parts.append('</svg>')
    return '\n'.join(svg_parts)


def render_view_trend_card_html(trend: dict, *, uid: str = 'vt1', style_mode: str = 'offline') -> str:
    """Render complete card with interactive legend, SVG line chart, and View × (Time·Rev) table.

    `style_mode`: `'offline'` (uses offline report CSS) or `'web'` (uses workbench CSS).
    """
    if not isinstance(trend, dict) or not trend.get('has_data'):
        return ''
    points = trend.get('points') or []
    views = trend.get('views') or []
    colors = trend.get('view_colors') or {}
    svg_id = f'{uid}-svg'
    svg_html = render_view_trend_svg(trend, svg_id=svg_id)

    # Clickable legend chips (compact inline delegation without duplicating JS per button)
    legend_bits = []
    for v in views:
        col = colors.get(v, '#0d5659')
        latest_val = points[-1]['counts'].get(v, 0)
        legend_bits.append(
            f'<button type="button" data-vt-on="1" onclick="var p=this.getAttribute(\'data-vt-on\')===\'1\';'
            f'this.setAttribute(\'data-vt-on\',p?\'0\':\'1\');this.style.opacity=p?\'0.38\':\'1\';'
            f'var g=document.querySelector(\'#{escape(svg_id)} [data-view=\\\'{escape(v)}\\\']\');if(g)g.style.display=p?\'none\':\'\'" '
            f'style="display:inline-flex;align-items:center;gap:6px;padding:3px 9px;border-radius:999px;'
            f'border:1px solid #d5dde7;background:#fff;font-size:12px;cursor:pointer;color:#111827">'
            f'<span style="width:10px;height:10px;border-radius:99px;background:{col};display:inline-block"></span>'
            f'<span class="mono" translate="no"><strong>{escape(v)}</strong></span>'
            f'<span class="num" style="color:#64748b">{latest_val}</span></button>'
        )
    legend_html = '<div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px">' + ''.join(legend_bits) + '</div>'

    # Table headers & rows (cap visible columns to last 14 RAW deliveries for crisp readability if giant)
    tbl_pts = points[-14:]
    col_th_parts = []
    for p in tbl_pts:
        ver_str = str(p.get('version') or p.get('revision') or '')
        mrev = str(p.get('mapped_revision') or '')
        mrev_sfx = f' · {escape(mrev)}' if mrev else ''
        col_th_parts.append(
            f'<th scope="col" class="num" style="min-width:124px">'
            f'<div class="mono" translate="no">{escape(ver_str)}</div>'
            f'<div style="font-weight:400;font-size:11px;color:#64748b">{escape(p["time_label"] or "—")}{mrev_sfx}</div></th>'
        )
    col_ths = ''.join(col_th_parts)
    body_trs = []
    for v in views:
        col = colors.get(v, '#0d5659')
        tds = []
        for p in tbl_pts:
            val = p['counts'].get(v, 0)
            dv = p['deltas'].get(v)
            if dv is None or dv == 0:
                d_html = ''
            elif dv > 0:
                d_html = f' <span style="color:#136935;font-size:11px;font-weight:600">+{dv}</span>'
            else:
                d_html = f' <span style="color:#b42318;font-size:11px;font-weight:600">{dv}</span>'
            tds.append(f'<td class="num">{val}{d_html}</td>')
        body_trs.append(
            f'<tr><td class="nowrap"><span style="display:inline-block;width:8px;height:8px;border-radius:99px;'
            f'background:{col};margin-right:6px"></span><strong class="mono" translate="no">{escape(v)}</strong></td>'
            f'{"".join(tds)}</tr>'
        )
    tot_tds = []
    for p in tbl_pts:
        dv = p.get('total_delta')
        if dv is None or dv == 0:
            d_html = ''
        elif dv > 0:
            d_html = f' <span style="color:#136935;font-size:11px;font-weight:600">+{dv}</span>'
        else:
            d_html = f' <span style="color:#b42318;font-size:11px;font-weight:600">{dv}</span>'
        tot_tds.append(f'<td class="num"><strong>{p["total"]}</strong>{d_html}</td>')
    body_trs.append(f'<tr style="background:#fafbfc"><td><strong>文件总数</strong></td>{"".join(tot_tds)}</tr>')

    cap_note = f'（表展示最近 {len(tbl_pts)} / 共 {len(points)} 次 RAW 交付）' if len(points) > len(tbl_pts) else f'（共 {len(points)} 次 RAW 原始交付）'
    if style_mode == 'web':
        return (
            f'<section class="card" id="{escape(uid)}-section" aria-label="RAW 原始交付文件类型数量变化折线表">'
            f'<div class="card-head"><div><h2><span class="sec-idx">01</span>文件类型数量变化趋势（RAW 原始交付 · 时间 × 版本）</h2>'
            f'<p class="num">横坐标为 RAW 交付时间与原始版本号 · 纵坐标为每次 RAW 交付实到各文件类型数量{escape(cap_note)} · 点击图例可显隐对应折线</p></div>'
            f'<span class="muted text-xs">纯索引统计 · 不扫 RAW</span></div>'
            f'<div style="padding:14px 16px">{legend_html}'
            f'<div style="border:1px solid var(--border,#e3e7ee);border-radius:8px;padding:8px;background:#fff;overflow-x:auto">{svg_html}</div></div>'
            f'<div class="table-wrap scroll-box"><table class="table-dense" aria-label="各次 RAW 交付文件类型数量明细表">'
            f'<thead><tr><th scope="col" class="w-120">文件类型</th>{col_ths}</tr></thead>'
            f'<tbody>{"".join(body_trs)}</tbody></table></div>'
            f'</section>'
        )

    return (
        f'<div class="card" id="{escape(uid)}-section">'
        f'<div class="card-h"><h2><span class="sec-idx">06</span>文件类型数量变化趋势（RAW 原始交付 · 时间 × 版本）</h2>'
        f'<span class="sub num">横坐标：RAW 交付时间与原始版本 · 纵坐标：各次实到文件数 · 点击图例可显隐折线{escape(cap_note)}</span></div>'
        f'<div class="card-b">{legend_html}'
        f'<div style="border:1px solid var(--border);border-radius:8px;padding:8px;background:#fff;overflow-x:auto">{svg_html}</div></div>'
        f'<div style="overflow-x:auto"><table>'
        f'<thead><tr><th style="width:120px">文件类型</th>{col_ths}</tr></thead>'
        f'<tbody>{"".join(body_trs)}</tbody></table></div>'
        f'</div>'
    )
