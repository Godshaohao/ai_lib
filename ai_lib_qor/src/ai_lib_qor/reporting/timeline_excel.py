"""Excel workbook renderer for the incremental column-appending effective-version timeline."""
import os
from pathlib import Path
import time
import uuid

import xlsxwriter

from ai_lib_qor.application.minimal_effective import _norm_business_ip
from ai_lib_qor.sources.layout import library_folder, storage_dir
from .excel_style import (
    build_palette,
    configure_sheet_print,
    write_banner,
    write_data_table,
)
from .timeline_model import (  # noqa: F401 (re-exported for compatibility)
    _RUN_STATE_ZH,
    baseline_display_label,
    build_timeline_model,
    timeline_excel_filename,
)


def render_timeline_excel(model: dict, output, *, evolution_matrix: dict | None = None) -> Path:
    """Write the 4-sheet column-appending timeline workbook atomically."""
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)

    cols = model['columns']
    rev_headers = [c['header'] for c in cols]
    title_scope = (
        f"{model['vendor']} / {model['library']} / {model['business_ip']}"
        if model.get('business_ip')
        else f"{model['vendor']} / {model['library']}"
    )
    title = f'有效版本演进时间线总表 · {title_scope}'
    subtitle = (
        f"共 {len(cols)} 个有效版本（按时间自左向右每版一列，增量更新不重跑历史）  |  "
        f"当前已采纳: {model.get('accepted_revision') or '尚未人工采纳'}  |  "
        f"最新有效版: {model.get('latest_revision') or '无'}"
    )

    book = xlsxwriter.Workbook(str(path), {'strings_to_formulas': False, 'strings_to_urls': False})
    book.set_properties({'title': title, 'subject': '有效版本横向演进时间线（增量加列）'})
    pal = build_palette(book)
    try:
        # Sheet 00: Version Timeline Matrix (semantic status coloring on revision columns!)
        sh0 = book.add_worksheet('00-版本演进时间线')
        headers0 = ['演进指标', *rev_headers]
        specs0 = [{'kind': 'text', 'min_w': 22, 'max_w': 26}] + [
            {'kind': 'status', 'min_w': 20, 'max_w': 28} for _ in rev_headers
        ]
        rows0 = [[m['label'], *m['values']] for m in model['metric_rows']]
        configure_sheet_print(sh0, header_row=3, tab_color='#1B365D')
        sh0.freeze_panes(4, 1)
        write_banner(sh0, pal, title, subtitle, max(2, len(headers0)))
        next_r, _ = write_data_table(
            sh0, pal, 3, headers0, rows0,
            col_specs=specs0,
            empty_message='当前尚无有效版本。',
            autofilter=False, set_widths=True,
        )

        # File-type count matrix + native Excel line chart (X-axis: Time · Revision)
        vt = model.get('view_trend') or {}
        if vt.get('has_data') and vt.get('points') and vt.get('views'):
            vt_pts = vt['points']
            vt_views = vt['views']
            vt_colors = vt.get('view_colors') or {}
            sec_r = next_r + 1
            sh0.set_row(sec_r, 23)
            ncols_vt = max(2, 1 + len(vt_pts))
            sh0.merge_range(sec_r, 0, sec_r, ncols_vt - 1, '各 RAW 原始交付文件类型数量变化表与折线图（横坐标：时间与 RAW 版本）', pal['section'])
            vt_header_r = sec_r + 1
            vt_headers = ['文件类型 (View)', *[p['x_label'] for p in vt_pts]]
            vt_rows = [
                [v, *[int(p['counts'].get(v, 0)) for p in vt_pts]]
                for v in vt_views
            ]
            vt_rows.append(['文件总数', *[int(p['total']) for p in vt_pts]])
            vt_specs = [{'kind': 'text', 'min_w': 22, 'max_w': 26}] + [
                {'kind': 'int', 'min_w': 18, 'max_w': 24} for _ in vt_pts
            ]
            after_vt_r, _ = write_data_table(
                sh0, pal, vt_header_r, vt_headers, vt_rows,
                col_specs=vt_specs,
                autofilter=False, set_widths=False,
            )
            chart = book.add_chart({'type': 'line'})
            last_col = len(vt_pts)
            for idx_v, v in enumerate(vt_views):
                data_r = vt_header_r + 1 + idx_v
                col_hex = vt_colors.get(v, '#0d5659')
                chart.add_series({
                    'name': ['00-版本演进时间线', data_r, 0],
                    'categories': ['00-版本演进时间线', vt_header_r, 1, vt_header_r, last_col],
                    'values': ['00-版本演进时间线', data_r, 1, data_r, last_col],
                    'line': {'color': col_hex, 'width': 2.25},
                    'marker': {'type': 'circle', 'size': 5, 'border': {'color': col_hex}, 'fill': {'color': '#FFFFFF'}},
                })
            chart.set_title({'name': 'RAW 原始交付文件类型数量变化趋势（时间 × 版本）'})
            chart.set_x_axis({'name': '时间 · RAW 交付版本'})
            chart.set_y_axis({'name': '文件数量', 'major_gridlines': {'visible': True}})
            chart.set_legend({'position': 'bottom'})
            chart.set_size({'width': 780, 'height': 320})
            sh0.insert_chart(after_vt_r + 1, 0, chart)

        # Sheet 01: File Evolution Timeline Matrix (files as rows, revisions as columns)
        sh1 = book.add_worksheet('01-文件演进时间线')
        headers1 = ['View', '相对路径', *rev_headers]
        specs1 = [
            {'kind': 'center', 'min_w': 10, 'max_w': 14},
            {'kind': 'text', 'min_w': 32, 'max_w': 52},
            *({'kind': 'text', 'min_w': 22, 'max_w': 32} for _ in rev_headers),
        ]
        configure_sheet_print(sh1, header_row=3, tab_color='#0EA5E9')
        sh1.freeze_panes(4, 2)
        write_banner(
            sh1, pal, f'01 · 文件演进时间线 — {title_scope}',
            subtitle, max(3, len(headers1)), back_sheet='00-版本演进时间线',
        )
        write_data_table(
            sh1, pal, 3, headers1, model['file_timeline_rows'],
            col_specs=specs1,
            empty_message='当前有效版本中暂无文件记录。',
            autofilter=True, set_widths=True,
        )

        # Sheet 02: Rule & Exception Log across revisions (severity-sorted + Chinese rule title)
        sh2 = book.add_worksheet('02-规则与异常流水')
        headers2 = ['有效版本', '最新来源交付', '检查项 ID', '结果', '覆盖度', '涉及文件', '说明', '规则名称']
        specs2 = [
            {'kind': 'center', 'min_w': 12, 'max_w': 14},
            {'kind': 'text', 'min_w': 20, 'max_w': 28},
            {'kind': 'text', 'min_w': 24, 'max_w': 30},
            {'kind': 'status', 'min_w': 14, 'max_w': 16},
            {'kind': 'center', 'min_w': 12, 'max_w': 14},
            {'kind': 'text', 'min_w': 30, 'max_w': 48},
            {'kind': 'text', 'min_w': 36, 'max_w': 58},
            {'kind': 'text', 'min_w': 20, 'max_w': 30},
        ]
        any_fail = any(r[3] == 'FAIL' for r in model['check_rows'])
        configure_sheet_print(sh2, header_row=3, freeze_row=4, tab_color='#DC2626' if any_fail else '#16A34A')
        write_banner(
            sh2, pal, f'02 · 历次有效版本规则流水 — {title_scope}',
            subtitle, len(headers2), back_sheet='00-版本演进时间线',
        )
        write_data_table(
            sh2, pal, 3, headers2, model['check_rows'],
            col_specs=specs2,
            empty_message='当前尚无已保存的检查规则记录。',
            autofilter=True, set_widths=True,
        )

        # Sheet 03: Cross-Revision LEF Macro / Liberty Cell / PVT-RC Corner Evolution Matrix
        evo = evolution_matrix if evolution_matrix is not None else model.get('evolution_matrix')
        if evo is not None:
            from .evolution_matrix import evolution_matrix_excel_rows
            evo_rows = evolution_matrix_excel_rows(evo)
            sh3 = book.add_worksheet('03-Macro与Corner演进')
            headers3 = ['维度', '对象名称', '上下文 / 路径', '跨版变化摘要', *rev_headers]
            specs3 = [
                {'kind': 'center', 'min_w': 14, 'max_w': 18},
                {'kind': 'text', 'min_w': 26, 'max_w': 40},
                {'kind': 'text', 'min_w': 24, 'max_w': 44},
                {'kind': 'text', 'min_w': 18, 'max_w': 30},
                *({'kind': 'text', 'min_w': 22, 'max_w': 30} for _ in rev_headers),
            ]
            configure_sheet_print(sh3, header_row=3, tab_color='#7C3AED')
            sh3.freeze_panes(4, 2)
            write_banner(
                sh3, pal, f'03 · LEF Macro / Liberty Cell / PVT-RC Corner 跨版演进 — {title_scope}',
                subtitle, max(4, len(headers3)), back_sheet='00-版本演进时间线',
            )
            write_data_table(
                sh3, pal, 3, headers3, evo_rows,
                col_specs=specs3,
                empty_message='当前尚无已保存的 Macro / Liberty Cell / Corner 演进事实。',
                autofilter=True, set_widths=True,
            )
    finally:
        book.close()
    return path


def render_timeline_excel_for_scope(work, vendor: str, library: str, *, business_ip=None, excel_path=None) -> str:
    """Incrementally rebuild & atomically update `log/timeline[__<ip>].xlsx` (zero re-running of old checks)."""
    folder = library_folder(work, vendor, library)
    ip = _norm_business_ip(business_ip)
    if excel_path is None:
        target = storage_dir(folder, 'log') / timeline_excel_filename(ip)
    else:
        target = Path(excel_path)
    if target.is_symlink():
        raise ValueError('时间线 Excel 输出路径不能为软链接')
    target.parent.mkdir(parents=True, exist_ok=True)
    model = build_timeline_model(work, vendor, library, business_ip=ip)
    from .evolution_matrix import build_evolution_matrix
    evo = build_evolution_matrix(work, vendor, library, business_ip=ip, timeline_model=model, max_rows=500)
    tmp = target.parent / f'.{target.stem}.{uuid.uuid4().hex}.tmp.xlsx'
    rendered_at = time.time_ns()
    try:
        render_timeline_excel(model, tmp, evolution_matrix=evo)
        os.utime(tmp, ns=(rendered_at, rendered_at))
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return str(target)
