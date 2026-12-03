"""Render high-signal v3 Excel workbooks from saved `formal_check_result.path.v1` reports."""
from pathlib import Path
import xlsxwriter

from ai_lib_qor.checks.path_plugins import PATH_CHECK_PLUGIN_META, evaluate_check_verdict
from .excel_style import (
    build_palette,
    compact_parse_note_excel,
    configure_sheet_print,
    estimate_row_height,
    safe_cell,
    short_rule_title_excel,
    status_tone,
    write_banner,
    write_data_table,
)
from .workbook_diff import evidence_list_label, unpack_plugin_findings

_OBS_STATUS_ZH = {
    'COMPLETE': '完整观察',
    'PARTIAL': '部分断链',
    'NO_OBSERVATION': '暂无观察',
}


def _write_kv(sheet, pal, start_row, pairs, widths):
    r = start_row
    for k1, v1, k2, v2 in pairs:
        s1, s2 = safe_cell(v1), safe_cell(v2)
        sheet.write(r, 0, safe_cell(k1), pal['kv_label'])
        t1 = status_tone(s1) if isinstance(s1, str) else None
        if t1:
            sheet.write(r, 1, s1, pal['tone_left_' + t1])
        elif isinstance(s1, int) and not isinstance(s1, bool):
            sheet.write_number(r, 1, s1, pal['kv_num'])
        else:
            sheet.write(r, 1, '' if s1 is None else s1, pal['kv_value'])

        sheet.write(r, 2, safe_cell(k2), pal['kv_label'])
        t2 = status_tone(s2) if isinstance(s2, str) else None
        if t2:
            sheet.write(r, 3, s2, pal['tone_left_' + t2])
        elif isinstance(s2, int) and not isinstance(s2, bool):
            sheet.write_number(r, 3, s2, pal['kv_num'])
        else:
            sheet.write(r, 3, '' if s2 is None else s2, pal['kv_value'])

        sheet.set_row(r, estimate_row_height([k1, s1, k2, s2], widths, min_h=23.0))
        r += 1
    return r


def render_formal_excel(report: dict, path) -> None:
    """Render a self-contained Excel workbook for a `formal_check_result.path.v1` report."""
    out = Path(path)
    if out.exists():
        raise FileExistsError(f'报告已存在: {out}')
    if report.get('schema_version') != 'formal_check_result.path.v1':
        raise ValueError('仅支持 formal_check_result.path.v1 报告渲染')

    vendor = report.get('vendor') or ''
    library = report.get('library') or ''
    business_ip = report.get('business_ip') or ''
    ip_type = report.get('ip_type') or ''
    nl_ver = report.get('nl_version') or ''
    snap_id = report.get('snapshot_id') or ''
    base_snap = report.get('baseline_snapshot_id')
    verdict = evaluate_check_verdict(report)
    summ = report.get('summary') or {}
    fhealth = report.get('formal_health') or {}
    files = report.get('files') or []
    checks = report.get('checks') or []
    facts_ev = report.get('facts_evidence') or {}

    parsed_cnt = sum(1 for f in files if f.get('status') == 'PARSED')
    failed_cnt = sum(1 for f in files if f.get('status') == 'FAILED')
    policy_skipped_cnt = sum(
        1 for f in files
        if f.get('status') == 'NOT_CHECKED'
        and ('liberty_parse_filter' in str(f.get('note', '')) or 'skip_parse_views' in str(f.get('note', '')))
    )
    unchecked_cnt = sum(1 for f in files if f.get('status') == 'NOT_CHECKED')
    unsupported_cnt = max(0, unchecked_cnt - policy_skipped_cnt)
    tooling = report.get('tooling') or {}
    lf_info = tooling.get('liberty_filter') if isinstance(tooling.get('liberty_filter'), dict) else None
    skip_views = [str(v) for v in (tooling.get('skipped_views') or tooling.get('skip_parse_views') or ()) if v]
    finding_rows, _ = unpack_plugin_findings(checks, facts_ev)

    title_owner = f'{library} / {business_ip}' if business_ip else library
    ip_sub = f'  |  业务 IP: {business_ip}' + (f' ({ip_type})' if ip_type else '') if business_ip else (f'  |  IP 类型: {ip_type}' if ip_type else '')

    out.parent.mkdir(parents=True, exist_ok=True)
    book = xlsxwriter.Workbook(str(out), {'strings_to_formulas': False, 'strings_to_urls': False})
    book.set_properties({
        'title': f'Formal NL 质量体检报告 · {vendor}/{title_owner} ({nl_ver})',
        'author': 'ai_lib_qor',
        'comments': f'Formal NL Snapshot {snap_id} static QoR report',
    })
    pal = build_palette(book)
    try:
        # Sheet 0: Overview
        s0 = book.add_worksheet('00-NL体检总览')
        widths0 = [24.0, 38.0, 32.0, 52.0]
        for idx, w in enumerate(widths0):
            s0.set_column(idx, idx, w)
        configure_sheet_print(s0, freeze_row=3, tab_color='#0d5659')
        s0.fit_to_pages(1, 1)
        sub_line = (
            f'供应商: {vendor}  |  库: {library}{ip_sub}  |  Formal 阶段: {nl_ver}  |  '
            f'快照: {snap_id}  |  模式: {"单快照静态体检（无跨版 Diff）" if not base_snap else f"对比 {base_snap}"}'
        )
        write_banner(s0, pal, f'Formal NL 快照质量体检报告 · {vendor}/{title_owner} ({nl_ver})', sub_line, 4)

        r = 3
        # Fixed P0 bug: callout palette key is 'callout_fail' (not 'callout_bad')
        tone = 'fail' if verdict['code'] == 'FAIL' else ('ok' if verdict['code'] == 'SCOPE_PASS' else 'warn')
        callout = (
            f"【{verdict['text']}】Formal NL 快照 {snap_id} 共检查 {len(files)} 个文件（已解析 {parsed_cnt} / 失败 {failed_cnt}），"
            f"规则失败 {summ.get('failed_checks', 0)} · 无结论 {summ.get('inconclusive_checks', 0)}。"
            " 本报告面向 Formal 正式快照，独立于有效版本与人工采纳指针。"
        )
        s0.merge_range(r, 0, r, 3, safe_cell(callout), pal.get('callout_' + tone, pal['callout_info']))
        s0.set_row(r, estimate_row_height([callout], [sum(widths0) - 4.0], min_h=30.0))
        r += 2

        s0.set_row(r, 23)
        s0.merge_range(r, 0, r, 3, '一、Formal 快照身份与质量摘要', pal['section'])
        id_pairs = [
            ('Formal 阶段', nl_ver, '目标快照文件', snap_id),
        ]
        if business_ip or ip_type:
            id_pairs.append(('业务 IP 轨道', business_ip or '单轨', 'IP 类型 (ip_type)', ip_type or '未分类'))
        id_pairs.extend([
            ('快照观察时间', report.get('snapshot_observed_at', ''), '对比基线快照', base_snap or '无（单份 NL 默认仅做静态检查）'),
            ('质量结论', verdict['text'], '运行状态 / 批次', f"{report.get('state', '')} · {report.get('run_id', '')}"),
            ('执行时间 (UTC)', report.get('run_at', ''), '正式根目录', report.get('formal_root', '')),
        ])
        if lf_info and lf_info.get('applied'):
            lef_dirs_tot = int(lf_info.get('lef_context_total') or lf_info.get('lef_dirs_total') or 0)
            lef_dirs_cov = int(lf_info.get('lef_context_covered') or lf_info.get('lef_dirs_covered') or 0)
            tot_lib = int(lf_info.get('total_liberty_files') or lf_info.get('total_liberty') or (int(lf_info.get('selected_count') or 0) + int(lf_info.get('skipped_count') or 0)))
            lef_cov_bit = f"（覆盖 {lef_dirs_cov}/{lef_dirs_tot} 个 LEF 目录）" if lef_dirs_tot > 0 else ''
            lf_disp = (
                f"已抽样解析 {lf_info.get('selected_count', 0)} / {tot_lib} 份"
                f"{lef_cov_bit}，其余 {lf_info.get('skipped_count', 0)} 份按配置跳过（预期策略）"
            )
            id_pairs.append(('Liberty 抽样策略', lf_disp, '按配置跳过视图', ', '.join(skip_views) if skip_views else '无'))
        r = _write_kv(s0, pal, r + 1, id_pairs, widths0)

        r += 1
        s0.set_row(r, 23)
        s0.merge_range(r, 0, r, 3, '二、L1 链接健康度与覆盖指标', pal['section'])
        obs_raw = fhealth.get('observation_status', 'NO_OBSERVATION')
        obs_zh = _OBS_STATUS_ZH.get(obs_raw, obs_raw)
        r = _write_kv(s0, pal, r + 1, [
            ('L1 盘点完整度', obs_zh, '全区断链 / 异常数', int(fhealth.get('unresolved_count', 0))),
            ('全区 NL_ONLY 独立条目', int(fhealth.get('nl_only_count', 0)), '快照内同路径多链冲突', int(fhealth.get('link_conflict_count', 0))),
            (
                ('已解析 / 总文件', f'{parsed_cnt} / {len(files)}', '策略跳过 / 暂不支持 / 失败', f'{policy_skipped_cnt} / {unsupported_cnt} / {failed_cnt}')
                if policy_skipped_cnt > 0
                else ('已解析 / 总文件', f'{parsed_cnt} / {len(files)}', '未检查 / 解析失败', f'{unchecked_cnt} / {failed_cnt}')
            ),
            ('规则失败 / 无结论', f"{summ.get('failed_checks', 0)} / {summ.get('inconclusive_checks', 0)}", '结构化异常发现数', len(finding_rows)),
        ], widths0)

        def _f_count(sh_name, col_let, start_row, cnt):
            if cnt <= 0:
                return 0
            return ('formula', f"=COUNTA('{sh_name}'!{col_let}{start_row}:{col_let}{start_row + cnt - 1})", cnt)

        r += 1
        s0.set_row(r, 23)
        s0.merge_range(r, 0, r, 3, '三、工作表目录导航（点击表名直达；记录数为动态公式）', pal['section'])
        dir_rows = [
            [('01-规则与风险清单', '01-规则与风险清单'), _f_count('01-规则与风险清单', 'A', 6, len(checks)),
             f"失败 {summ.get('failed_checks', 0)} · 无结论 {summ.get('inconclusive_checks', 0)} · 发现 {len(finding_rows)} 项",
             '静态规则检查结论汇总与插件结构化异常明细'],
            [('02-NL快照文件清单', '02-NL快照文件清单'), _f_count('02-NL快照文件清单', 'B', 5, len(files)),
             f"已解析 {parsed_cnt} / 总 {len(files)} · 未检查 {unchecked_cnt} · 失败 {failed_cnt}",
             'Formal NL 软链成员、指向 RAW 版本与解析状态'],
            [('03-证据溯源', '03-证据溯源'), _f_count('03-证据溯源', 'A', 5, len(facts_ev)),
             f"共享池 FileFacts 证据 {len(facts_ev)} 份",
             '内容寻址解析事实磁盘溯源清单'],
        ]
        r, _ = write_data_table(
            s0, pal, r + 1,
            ['工作表（点击跳转）', '记录数', '关键指标摘要', '表内核心内容'],
            dir_rows,
            col_specs=[
                {'kind': 'link', 'min_w': 22, 'max_w': 28},
                {'kind': 'int', 'min_w': 10, 'max_w': 12},
                {'kind': 'text', 'min_w': 32, 'max_w': 48},
                {'kind': 'text', 'min_w': 36, 'max_w': 52},
            ],
            autofilter=False,
            set_widths=False,
            existing_widths=widths0,
        )

        r += 1
        s0.set_row(r, 23)
        s0.merge_range(r, 0, r, 3, '四、边界与身份隔离声明', pal['section'])
        r += 1
        span_w = widths0[1] + widths0[2] + widths0[3]
        for label, txt in [
            ('覆盖与健康说明', '；'.join(x for x in (fhealth.get('note', ''), report.get('note', '')) if x)),
            ('身份隔离红线', 'Formal NL 体检面向正式快照，与 EffectiveVersion 检查完全独立，不覆写 latest_check.json，也不参与人工采纳流转。'),
        ]:
            s0.write(r, 0, safe_cell(label), pal['kv_label'])
            s0.merge_range(r, 1, r, 3, safe_cell(txt), pal['note_row'])
            s0.set_row(r, estimate_row_height([label, txt], [widths0[0], span_w], min_h=23.0))
            r += 1

        # Sheet 1: Rules & Findings (aligned banner width + proper min_w/max_w + severity-sorted)
        s1 = book.add_worksheet('01-规则与风险清单')
        s1_ncols = 10 if finding_rows else 6
        configure_sheet_print(s1, header_row=4, freeze_row=5, tab_color='#DC2626' if summ.get('failed_checks', 0) else ('#D97706' if summ.get('inconclusive_checks', 0) else '#16A34A'))
        write_banner(s1, pal, f'01 · Formal NL 规则检查与风险明细 — {title_owner} ({nl_ver})', sub_line, s1_ncols, back_sheet='00-NL体检总览')
        sev_order = {'FAIL': 0, 'INCONCLUSIVE': 1, 'PASS': 2}
        sorted_checks = sorted(checks, key=lambda c: (sev_order.get(c.get('result', 'INCONCLUSIVE'), 1), c.get('check_id', '')))
        rule_rows = []
        for c in sorted_checks:
            cid = c.get('check_id', '')
            meta = PATH_CHECK_PLUGIN_META.get(cid, {})
            rule_rows.append([
                cid,
                short_rule_title_excel(meta.get('description') or cid, cid),
                c.get('result', 'INCONCLUSIVE'),
                c.get('coverage', ''),
                c.get('detail', ''),
                evidence_list_label(c.get('facts_refs') or [], facts_ev),
            ])
        r1 = 3
        s1.set_row(r1, 24)
        s1.merge_range(r1, 0, r1, s1_ncols - 1, '一、规则检查结论汇总（按严重度置顶）', pal['section'])
        r1, w1 = write_data_table(
            s1, pal, r1 + 1,
            ['规则 ID', '规则说明', '结论', '覆盖度', '详细说明', '关联证据'],
            rule_rows,
            col_specs=[
                {'min_w': 22, 'max_w': 30, 'kind': 'text'},
                {'min_w': 22, 'max_w': 34, 'kind': 'text'},
                {'min_w': 14, 'max_w': 18, 'kind': 'status'},
                {'min_w': 12, 'max_w': 16, 'kind': 'center'},
                {'min_w': 36, 'max_w': 60, 'kind': 'text'},
                {'min_w': 22, 'max_w': 40, 'kind': 'text'},
            ],
            empty_message='本次未产出规则结论。',
            autofilter=True,
            set_widths=not finding_rows,
        )
        if finding_rows:
            r1 += 1
            s1.set_row(r1, 24)
            s1.merge_range(r1, 0, r1, 9, '二、插件结构化发现明细', pal['section'])
            write_data_table(
                s1, pal, r1 + 1,
                ['来源', 'View', '文件路径', '对象类型', '对象名称', '异常类别', '原值', '新值', '说明', '关联证据'],
                finding_rows,
                col_specs=[
                    {'min_w': 18, 'max_w': 26, 'kind': 'center'},
                    {'min_w': 10, 'max_w': 14, 'kind': 'center'},
                    {'min_w': 26, 'max_w': 46, 'kind': 'text'},
                    {'min_w': 12, 'max_w': 16, 'kind': 'center'},
                    {'min_w': 18, 'max_w': 32, 'kind': 'text'},
                    {'min_w': 14, 'max_w': 20, 'kind': 'status'},
                    {'min_w': 14, 'max_w': 28, 'kind': 'text'},
                    {'min_w': 14, 'max_w': 28, 'kind': 'text'},
                    {'min_w': 28, 'max_w': 52, 'kind': 'text'},
                    {'min_w': 18, 'max_w': 36, 'kind': 'text'},
                ],
                autofilter=False,
                set_widths=True,
                existing_widths=w1,
            )

        # Sheet 2: Snapshot Files (compact parse note + proper min_w/max_w)
        s2 = book.add_worksheet('02-NL快照文件清单')
        configure_sheet_print(s2, header_row=3, freeze_row=4, tab_color='#1d4ed8')
        write_banner(s2, pal, f'02 · Formal NL 快照成员与解析状态 — {title_owner} ({nl_ver})', sub_line, 7, back_sheet='00-NL体检总览')
        f_rows = [
            [
                f.get('view', ''),
                f.get('path', ''),
                f.get('version', ''),
                f.get('link_path', ''),
                f.get('status', ''),
                compact_parse_note_excel(f.get('note', ''), f.get('status', '')),
                f.get('absolute_path', ''),
            ]
            for f in files
        ]
        write_data_table(
            s2, pal, 3,
            ['View', 'RAW 相对路径', '指向 RAW 版本', 'NL 软链路径', '解析状态', '解析说明', 'RAW 绝对路径'],
            f_rows,
            col_specs=[
                {'min_w': 10, 'max_w': 14, 'kind': 'center'},
                {'min_w': 28, 'max_w': 50, 'kind': 'text'},
                {'min_w': 16, 'max_w': 26, 'kind': 'center'},
                {'min_w': 26, 'max_w': 48, 'kind': 'text'},
                {'min_w': 14, 'max_w': 16, 'kind': 'status'},
                {'min_w': 18, 'max_w': 36, 'kind': 'text'},
                {'min_w': 28, 'max_w': 56, 'kind': 'text'},
            ],
            empty_message='快照内无文件成员。',
            autofilter=True,
        )

        # Sheet 3: Provenance (proper min_w/max_w)
        s3 = book.add_worksheet('03-证据溯源')
        configure_sheet_print(s3, header_row=3, freeze_row=4, tab_color='#475569')
        write_banner(s3, pal, f'03 · 内容寻址 FileFacts 证据溯源 — {title_owner} ({nl_ver})', sub_line, 6, back_sheet='00-NL体检总览')
        prov_rows = []
        for ref_id, ev in sorted(facts_ev.items()):
            if not isinstance(ev, dict):
                continue
            src = ev.get('source') or {}
            prov_rows.append([
                ref_id,
                ev.get('view', ''),
                src.get('version', ''),
                src.get('relative_path', ''),
                ev.get('parse_status', ''),
                ev.get('pool_file', ''),
            ])
        write_data_table(
            s3, pal, 3,
            ['证据键', 'View', '来源版本', '相对路径', '解析覆盖', '共享池文件'],
            prov_rows,
            col_specs=[
                {'min_w': 22, 'max_w': 36, 'kind': 'text'},
                {'min_w': 10, 'max_w': 14, 'kind': 'center'},
                {'min_w': 16, 'max_w': 24, 'kind': 'center'},
                {'min_w': 28, 'max_w': 50, 'kind': 'text'},
                {'min_w': 12, 'max_w': 16, 'kind': 'status'},
                {'min_w': 28, 'max_w': 44, 'kind': 'text'},
            ],
            empty_message='本次检查仅运行清单规则，未产生解析事实证据。',
            autofilter=True,
        )
    finally:
        book.close()
