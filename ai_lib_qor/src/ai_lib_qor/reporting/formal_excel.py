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
from ._report_enrichment import (
    build_formal_narrative_zh,
    compute_parse_coverage_stats,
    compute_substantive_change_stats,
    summarize_blocker_lines,
)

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


def render_formal_excel(report: dict, path, *, waivers: list[dict] | None = None) -> None:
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
        parse_cov = compute_parse_coverage_stats(report)
        sub_st = compute_substantive_change_stats(report)
        blk_st = summarize_blocker_lines(report, waivers=waivers)
        narrative_zh, _ = build_formal_narrative_zh(
            report, parse_stats=parse_cov, substantive=sub_st, blockers=blk_st,
        )
        callout = f"【{verdict['text']}】{narrative_zh}"
        s0.merge_range(r, 0, r, 3, safe_cell(callout), pal.get('callout_' + tone, pal['callout_info']))
        s0.set_row(r, estimate_row_height([callout], [sum(widths0) - 4.0], min_h=36.0))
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
        raw_reuse = tooling.get('raw_reuse') if isinstance(tooling.get('raw_reuse'), dict) else None
        sha_mode = str(tooling.get('sha256_mode') or 'STRICT_SHA256')
        if raw_reuse or sha_mode == 'STAT_TRUSTED':
            rr_cnt = int((raw_reuse or {}).get('reused_check_count') or 0)
            rr_mode = (raw_reuse or {}).get('mode') or 'NONE'
            rr_srcs = ', '.join(((raw_reuse or {}).get('source_checks') or ())[:2])
            rr_txt = (
                f"{'全集等价' if rr_mode == 'EXACT_SET' else '细粒度指纹'}复用 {rr_cnt} 条（{rr_srcs}）"
                if rr_cnt > 0 else '未复用（全量现算）'
            )
            sha_txt = (
                f"STAT_TRUSTED（{int(tooling.get('stat_trusted_files') or 0)} 份按已归档 stat 沿用指纹）"
                if sha_mode == 'STAT_TRUSTED' else 'STRICT_SHA256（逐文件严格核验）'
            )
            id_pairs.append(('RAW 结论复用', rr_txt, '内容指纹核验模式', sha_txt))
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
        changes_list = list(report.get('changes') or ())
        has_diff_sheet = bool(base_snap)
        dir_rows = [
            [('01-规则与风险清单', '01-规则与风险清单'), _f_count('01-规则与风险清单', 'A', 6, len(checks)),
             f"失败 {summ.get('failed_checks', 0)} · 无结论 {summ.get('inconclusive_checks', 0)} · 发现 {len(finding_rows)} 项",
             '规则检查结论汇总与插件结构化异常明细'],
            [('02-NL快照文件清单', '02-NL快照文件清单'), _f_count('02-NL快照文件清单', 'B', 5, len(files)),
             f"应解析 {parse_cov.get('parsed', parsed_cnt)}/{parse_cov.get('active_parseable', len(files))} · 总 {len(files)} 份正式文件",
             'Formal NL 软链成员、正式 NL 绝对路径、指向 RAW 版本与解析状态'],
            [('03-证据溯源', '03-证据溯源'), _f_count('03-证据溯源', 'A', 5, len(facts_ev)),
             f"共享池 FileFacts 证据 {len(facts_ev)} 份",
             '内容寻址解析事实磁盘溯源清单'],
        ]
        if has_diff_sheet:
            dir_rows.append([
                ('04-跨快照变更明细', '04-跨快照变更明细'),
                _f_count('04-跨快照变更明细', 'A', 5, len(changes_list)),
                f"对象变更 {len(changes_list)} 项 · 实质差异文件 {int(sub_st.get('substantive_diff_files') or 0)} 份",
                f'较基线快照 {base_snap} 的跨快照工程变更明细',
            ])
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
            ('身份隔离红线', 'Formal NL 体检面向正式快照，与合成有效版本检查完全独立，不覆写 latest_check.json，也不参与人工采纳流转。'),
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

        # Sheet 2: Snapshot Files (compact parse note + full copyable NL path)
        s2 = book.add_worksheet('02-NL快照文件清单')
        configure_sheet_print(s2, header_row=3, freeze_row=4, tab_color='#1d4ed8')
        write_banner(s2, pal, f'02 · Formal NL 快照成员与正式路径 — {title_owner} ({nl_ver})', sub_line, 8, back_sheet='00-NL体检总览')
        froot_s = str(report.get('formal_root') or '').rstrip('/')
        f_rows = [
            [
                f.get('view', ''),
                f.get('path', ''),
                f.get('version', ''),
                f.get('link_path', ''),
                f'{froot_s}/{str(f.get("link_path") or "").lstrip("/")}' if (froot_s and f.get('link_path')) else (f.get('link_path') or ''),
                f.get('status', ''),
                compact_parse_note_excel(f.get('note', ''), f.get('status', '')),
                f.get('absolute_path', ''),
            ]
            for f in files
        ]
        write_data_table(
            s2, pal, 3,
            ['View', 'RAW 相对路径', '指向 RAW 版本', 'NL 相对软链', '正式 NL 完整路径', '解析状态', '解析说明', 'RAW 绝对路径'],
            f_rows,
            col_specs=[
                {'min_w': 10, 'max_w': 14, 'kind': 'center'},
                {'min_w': 26, 'max_w': 46, 'kind': 'text'},
                {'min_w': 16, 'max_w': 26, 'kind': 'center'},
                {'min_w': 24, 'max_w': 42, 'kind': 'text'},
                {'min_w': 32, 'max_w': 60, 'kind': 'text'},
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

        # Optional Sheet 4: Cross-Snapshot Diff Details (only when baseline_snapshot_id is set)
        if has_diff_sheet:
            s4 = book.add_worksheet('04-跨快照变更明细')
            configure_sheet_print(s4, header_row=3, freeze_row=4, tab_color='#7c3aed')
            write_banner(s4, pal, f'04 · Formal NL 跨快照变更明细（{snap_id} vs {base_snap}）', sub_line, 8, back_sheet='00-NL体检总览')
            chg_rows = [
                [
                    ch.get('view', ''),
                    ch.get('path', ''),
                    ch.get('object_type', ''),
                    ch.get('object_name', ''),
                    ch.get('attribute', ''),
                    str(ch.get('old_value', '')),
                    str(ch.get('new_value', '')),
                    f"{ch.get('baseline_version', '')} -> {ch.get('version', '')}",
                ]
                for ch in changes_list
            ]
            write_data_table(
                s4, pal, 3,
                ['View', '文件路径', '对象类型', '对象名称', '变更属性', '旧值', '新值', '来源版本变化'],
                chg_rows,
                col_specs=[
                    {'min_w': 10, 'max_w': 14, 'kind': 'center'},
                    {'min_w': 26, 'max_w': 46, 'kind': 'text'},
                    {'min_w': 12, 'max_w': 18, 'kind': 'center'},
                    {'min_w': 20, 'max_w': 36, 'kind': 'text'},
                    {'min_w': 14, 'max_w': 24, 'kind': 'center'},
                    {'min_w': 14, 'max_w': 28, 'kind': 'text'},
                    {'min_w': 14, 'max_w': 28, 'kind': 'text'},
                    {'min_w': 22, 'max_w': 36, 'kind': 'text'},
                ],
                empty_message='较基线快照未检出已解析视图的对象级实质变更。',
                autofilter=True,
            )
    finally:
        book.close()


def render_formal_stage_catalog_excel(stage_overview: dict, assets_result: dict, dest) -> None:
    """Render a multi-sheet Official Formal (NL) Stage Asset Ledger Excel for downstream staff.

    `dest` may be a file `Path`/str or an in-memory `io.BytesIO` buffer.
    """
    is_stream = hasattr(dest, 'write')
    if not is_stream:
        out = Path(dest)
        out.parent.mkdir(parents=True, exist_ok=True)
        book_target = str(out)
        opts = {'strings_to_formulas': False, 'strings_to_urls': False}
    else:
        book_target = dest
        opts = {'in_memory': True, 'strings_to_formulas': False, 'strings_to_urls': False}

    nl_ver = str(stage_overview.get('nl_version') or 'NL')
    active_stage = stage_overview.get('active_stage') or {}
    totals = stage_overview.get('totals') or {}
    libs = list(stage_overview.get('libraries') or ())
    asset_items = list((assets_result or {}).get('items') or ())
    ext_links = list(stage_overview.get('external_links') or ())
    standalone = list(stage_overview.get('standalone_files') or ())
    unresolved = list(stage_overview.get('unresolved_items') or ())

    book = xlsxwriter.Workbook(book_target, opts)
    book.set_properties({
        'title': f'AI LIB 正式库 (NL) 资产总台账 · {nl_ver}',
        'author': 'ai_lib_qor',
        'comments': f'Official Formal (NL) stage {nl_ver} asset catalog for engineering teams',
    })
    pal = build_palette(book)
    sub_line = (
        f"Formal 阶段: {nl_ver}  |  正式库: {totals.get('libraries', 0)} 个  |  "
        f"正式文件: {totals.get('files', 0)} 份  |  外部引用软链: {totals.get('external_links', 0)} 项  |  "
        f"根目录: {active_stage.get('formal_root', '')}"
    )
    try:
        # Sheet 0: Stage Overview
        s0 = book.add_worksheet('00-NL阶段总览')
        widths0 = [26.0, 34.0, 28.0, 50.0]
        for idx, w in enumerate(widths0):
            s0.set_column(idx, idx, w)
        configure_sheet_print(s0, freeze_row=3, tab_color='#0d5659')
        s0.fit_to_pages(1, 1)
        write_banner(s0, pal, f'AI LIB 正式库 (NL) 阶段资产总台账 · {nl_ver}', sub_line, 4)

        r = 3
        tone = 'fail' if (totals.get('fail_libraries', 0) or totals.get('unresolved', 0)) else ('ok' if totals.get('libraries', 0) else 'info')
        callout = (
            f"本台账面向下游 PD/STA/APR/FE/验证工程团队，汇总正式发布阶段 {nl_ver} 的全部反展平正式库清单、"
            f"可直接使用的正式 NL 绝对路径、已解析 Macro/PVT 规格及体检状态（仅含正式资产，不含 RAW 审查草稿）。"
        )
        s0.merge_range(r, 0, r, 3, safe_cell(callout), pal.get('callout_' + tone, pal['callout_info']))
        s0.set_row(r, estimate_row_height([callout], [sum(widths0) - 4.0], min_h=30.0))
        r += 2

        s0.set_row(r, 23)
        s0.merge_range(r, 0, r, 3, '一、阶段正式资产核心指标', pal['section'])
        r = _write_kv(s0, pal, r + 1, [
            ('Formal (NL) 阶段', nl_ver, '正式根目录', active_stage.get('formal_root', '')),
            ('正式库数量', int(totals.get('libraries', 0)), '正式文件总数', int(totals.get('files', 0))),
            ('体检通过 / 失败 / 未检', f"{totals.get('pass_libraries', 0)} / {totals.get('fail_libraries', 0)} / {totals.get('unchecked_libraries', 0)}", '已签核 RAW 待合入库', int(totals.get('pending_promotion_libraries', 0))),
            ('外部引用软链（非本 RAW）', int(totals.get('external_links', 0)), 'L1 断链 / 异常数', int(totals.get('unresolved', 0))),
        ], widths0)

        r += 1
        s0.set_row(r, 23)
        s0.merge_range(r, 0, r, 3, '二、工作表目录导航（点击直达）', pal['section'])
        dir_rows = [
            [('01-正式库台账', '01-正式库台账'), len(libs),
             f"共 {len(libs)} 个正式库 · 覆盖 {len(stage_overview.get('view_totals') or {})} 类 View",
             '按 Vendor / Library 反展平汇总各正式库快照、来源版本、最近变化与体检结论'],
            [('02-正式文件与路径清单', '02-正式文件与路径清单'), len(asset_items),
             f"共 {len(asset_items)} 份可直接引用的正式 NL 文件",
             '面向工作人员的正式 NL 绝对路径、来源 RAW 版本、Macro 摘要与 PVT/Corner 清单'],
            [('03-外部引用与异常链接', '03-外部引用与异常链接'), len(ext_links) + len(standalone) + len(unresolved),
             f"外部引用 {len(ext_links)} · 独立文件 {len(standalone)} · 断链异常 {len(unresolved)}",
             '指向其他非本 RAW 库的软链接及 L1 断链明细，确保展平目录 100% 可追踪'],
        ]
        write_data_table(
            s0, pal, r + 1,
            ['工作表（点击跳转）', '记录数', '摘要', '核心用途'],
            dir_rows,
            col_specs=[
                {'kind': 'link', 'min_w': 24, 'max_w': 28},
                {'kind': 'int', 'min_w': 10, 'max_w': 12},
                {'kind': 'text', 'min_w': 28, 'max_w': 44},
                {'kind': 'text', 'min_w': 36, 'max_w': 56},
            ],
            autofilter=False,
            set_widths=False,
            existing_widths=widths0,
        )

        # Sheet 1: Formal Libraries Ledger
        s1 = book.add_worksheet('01-正式库台账')
        configure_sheet_print(s1, header_row=3, freeze_row=4, tab_color='#1d4ed8')
        write_banner(s1, pal, f'01 · 正式库 (NL) 反展平台账 — {nl_ver}', sub_line, 11, back_sheet='00-NL阶段总览')
        lib_table = []
        for lib in libs:
            chk = lib.get('latest_check') or {}
            promo = lib.get('promotion') or {}
            vc_txt = ' · '.join(f'{k}:{v}' for k, v in sorted((lib.get('view_counts') or {}).items()))
            lib_table.append([
                lib.get('vendor', ''),
                lib.get('library', ''),
                lib.get('ip_type', '') or '—',
                int(lib.get('file_count', 0)),
                vc_txt,
                ', '.join(lib.get('raw_versions') or ()),
                int(lib.get('snapshot_count', 0)),
                lib.get('delta_text', ''),
                str(lib.get('observed_at') or '')[:19].replace('T', ' '),
                '当前快照待检' if chk.get('is_stale_snapshot') else (chk.get('quality_text') or '未体检'),
                promo.get('status_text') or '—',
            ])
        write_data_table(
            s1, pal, 3,
            ['供应商', '库名', 'IP 类型', '正式文件数', 'View 分布', '引用 RAW 版本', '阶段快照数', '较上次合入变化', '最近更新 (UTC)', '正式体检结论', '与签核 RAW 同步'],
            lib_table,
            col_specs=[
                {'min_w': 14, 'max_w': 22, 'kind': 'center'},
                {'min_w': 18, 'max_w': 28, 'kind': 'text'},
                {'min_w': 10, 'max_w': 16, 'kind': 'center'},
                {'min_w': 10, 'max_w': 14, 'kind': 'int'},
                {'min_w': 22, 'max_w': 38, 'kind': 'text'},
                {'min_w': 18, 'max_w': 36, 'kind': 'text'},
                {'min_w': 10, 'max_w': 12, 'kind': 'int'},
                {'min_w': 20, 'max_w': 34, 'kind': 'text'},
                {'min_w': 18, 'max_w': 22, 'kind': 'center'},
                {'min_w': 14, 'max_w': 22, 'kind': 'status'},
                {'min_w': 20, 'max_w': 32, 'kind': 'text'},
            ],
            empty_message='当前阶段暂无已归档正式库。',
            autofilter=True,
        )

        # Sheet 2: Un-flattened Official Files & Specs
        s2 = book.add_worksheet('02-正式文件与路径清单')
        configure_sheet_print(s2, header_row=3, freeze_row=4, tab_color='#0f766e')
        write_banner(s2, pal, f'02 · 正式 NL 文件路径与技术规格清单 — {nl_ver}', sub_line, 10, back_sheet='00-NL阶段总览')
        asset_table = []
        for a in asset_items:
            macros_txt = ', '.join((a.get('macros') or [])[:6])
            if a.get('macro_count', 0) > 6:
                macros_txt += f" 等共{a['macro_count']}个"
            sizes_txt = '; '.join((a.get('macro_sizes') or [])[:3])
            asset_table.append([
                a.get('vendor', ''),
                a.get('library', ''),
                a.get('view', ''),
                a.get('filename', ''),
                a.get('full_nl_path', ''),
                a.get('raw_version', ''),
                a.get('corner', '') or '—',
                macros_txt or '—',
                sizes_txt or (f"{a['pin_count']} pins" if a.get('pin_count') else '—'),
                a.get('check_quality', '未体检'),
            ])
        write_data_table(
            s2, pal, 3,
            ['供应商', '库名', 'View', '文件名', '正式 NL 完整路径', '来源 RAW 版本', 'PVT / Corner', 'Macro / Cell', '尺寸 / Pin 摘要', '库体检状态'],
            asset_table,
            col_specs=[
                {'min_w': 14, 'max_w': 20, 'kind': 'center'},
                {'min_w': 18, 'max_w': 26, 'kind': 'text'},
                {'min_w': 10, 'max_w': 14, 'kind': 'center'},
                {'min_w': 22, 'max_w': 40, 'kind': 'text'},
                {'min_w': 36, 'max_w': 68, 'kind': 'text'},
                {'min_w': 16, 'max_w': 26, 'kind': 'center'},
                {'min_w': 16, 'max_w': 28, 'kind': 'text'},
                {'min_w': 18, 'max_w': 36, 'kind': 'text'},
                {'min_w': 16, 'max_w': 30, 'kind': 'text'},
                {'min_w': 14, 'max_w': 20, 'kind': 'status'},
            ],
            empty_message='当前阶段暂无正式文件记录。',
            autofilter=True,
        )

        # Sheet 3: External Symlinks & Unresolved Links
        s3 = book.add_worksheet('03-外部引用与异常链接')
        configure_sheet_print(s3, header_row=3, freeze_row=4, tab_color='#b45309')
        write_banner(s3, pal, f'03 · 外部库软链接（非本 RAW）与 L1 异常链接 — {nl_ver}', sub_line, 5, back_sheet='00-NL阶段总览')
        ext_rows = []
        for u in unresolved:
            ext_rows.append([
                '断链 / 归属异常',
                u.get('reason', 'UNRESOLVED'),
                u.get('path', ''),
                u.get('target', '') or '—',
                u.get('resolved', '') or '无法解析',
            ])
        for x in ext_links:
            ext_rows.append([
                '外部库软链接',
                x.get('kind', 'NL_ONLY:LINK'),
                x.get('path', ''),
                x.get('target', '') or '—',
                x.get('resolved', '') or '—',
            ])
        for x in standalone:
            ext_rows.append([
                'NL 独立实体文件',
                x.get('kind', 'NL_ONLY:FILE'),
                x.get('path', ''),
                '—',
                x.get('resolved', '') or '—',
            ])
        write_data_table(
            s3, pal, 3,
            ['分类', '原因 / 类型', 'NL 相对路径', '软链目标 (target)', '解析目标路径 (resolved)'],
            ext_rows,
            col_specs=[
                {'min_w': 16, 'max_w': 20, 'kind': 'status'},
                {'min_w': 18, 'max_w': 26, 'kind': 'center'},
                {'min_w': 28, 'max_w': 52, 'kind': 'text'},
                {'min_w': 28, 'max_w': 52, 'kind': 'text'},
                {'min_w': 32, 'max_w': 60, 'kind': 'text'},
            ],
            empty_message='本阶段无外部引用或断链异常，全部条目均归属本区 RAW。',
            autofilter=True,
        )
    finally:
        book.close()
