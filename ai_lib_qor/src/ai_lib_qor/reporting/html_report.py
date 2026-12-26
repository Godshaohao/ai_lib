"""Self-contained offline HTML report renderers for single-version CheckResult, Formal NL, and Overall summaries."""
from __future__ import annotations

from collections import OrderedDict
from html import escape
import json

from ._report_enrichment import (
    build_delivery_delta_summary,
    build_pvt_inventory_for_report,
    build_root_cause_summary,
    build_version_change_brief,
    check_status_zh,
    parse_status_zh,
)
from .fragment_env import render_fragment
from .view_trend import render_view_trend_card_html
from .workbook_diff import format_lef_change, unpack_partial_diff

_MAX_INLINE_FILE_ROWS = 500
_MAX_INLINE_CHANGE_ROWS = 500
_MAX_INLINE_PVT_ROWS = 500


def _tag(text: str, cls: str = 'tag-inherited') -> str:
    return f'<span class="tag {escape(cls)}">{escape(text)}</span>'


def _check_status_tag(status: str) -> str:
    zh, cls = check_status_zh(status)
    return _tag(zh, cls)


def _parse_status_tag(status: str) -> str:
    zh, cls = parse_status_zh(status)
    return _tag(zh, cls)


def _prioritize_file_rows(file_rows: list[dict], limit: int) -> tuple[list[dict], bool]:
    if len(file_rows) <= limit:
        return file_rows, False

    def _rank(r: dict) -> tuple[int, int, int, str]:
        p = str(r.get('parse_status') or '').upper()
        c = str(r.get('content_status') or '').upper()
        s = str(r.get('source_status') or '').upper()
        r_fail = 0 if p == 'FAILED' else 1
        r_diff = 0 if c in ('CURRENT_CONTENT_DIFF', 'PARTIAL_DIFF') else 1
        r_chg = 0 if s in ('NEW', 'UPDATED', 'REMOVED') else 1
        return (r_fail, r_diff, r_chg, str(r.get('path') or ''))

    ranked = sorted(file_rows, key=_rank)
    return ranked[:limit], True


def _prioritize_pvt_rows(rows: list[dict], limit: int) -> tuple[list[dict], bool]:
    if len(rows) <= limit:
        return rows, False

    def _rank(r: dict) -> tuple[int, int]:
        unpaired = 0 if r.get('pair_status') != 'BOTH' else 1
        unrec = 0 if ('未识别' in (r.get('process'), r.get('voltage'), r.get('temperature'))) else 1
        return (unpaired, unrec)

    ranked = sorted(rows, key=_rank)
    return ranked[:limit], True


def _render_root_cause_card(rc_items: list[dict] | None) -> str:
    items = list(rc_items or ())
    if not items:
        return ''
    cur_cnt = sum(1 for it in items if not it.get('waived') and it.get('delta_scope') == 'CURRENT_DELTA')
    car_cnt = sum(1 for it in items if not it.get('waived') and it.get('delta_scope') == 'CARRIED_OVER')
    waived_cnt = sum(1 for it in items if it.get('waived'))
    sub_bits = [f'共 {len(items)} 类']
    if cur_cnt:
        sub_bits.append(f'本版变动涉及 {cur_cnt}')
    if car_cnt:
        sub_bits.append(f'存量沿用 {car_cnt}')
    if waived_cnt:
        sub_bits.append(f'设计已确认 {waived_cnt}')
    trs = []
    for it in items[:40]:
        samples = ', '.join(str(x) for x in (it.get('sample_files') or ())[:3])
        detail = str(it.get('sample_detail') or '')
        waive_note = ''
        if it.get('waived'):
            waive_note = (
                f'<div class="sub"><strong>设计已确认（{escape(str(it.get("waived_by") or "designer"))}）：</strong>'
                f'{escape(str(it.get("waived_reason") or "已确认可接受"))}</div>'
            )
        detail_html = escape(detail) + waive_note + (f'<div class="sub mono">示例文件：{escape(samples)}</div>' if samples else '')
        ds = str(it.get('delta_scope') or 'STATIC')
        ds_zh = str(it.get('delta_scope_zh') or '本版')
        ds_cls = 'tag-updated' if ds == 'CURRENT_DELTA' else 'tag-inherited'
        row_style = ' style="opacity:.68"' if it.get('waived') else ''
        trs.append(
            f'<tr{row_style}>'
            f'<td class="mono"><strong>{escape(str(it.get("check_id") or ""))}</strong></td>'
            f'<td class="nowrap">{_tag(ds_zh, ds_cls)}</td>'
            f'<td class="nowrap">{_tag(str(it.get("result_zh") or ""), str(it.get("result_cls") or "tag-partial"))}</td>'
            f'<td class="mono nowrap">{escape(str(it.get("category") or ""))}</td>'
            f'<td class="mono">{escape(str(it.get("object_name") or "—"))}</td>'
            f'<td class="num nowrap"><strong>{int(it.get("occurrences") or 1)}</strong> 次 / {int(it.get("affected_files_count") or 0)} 文件</td>'
            f'<td>{detail_html or "—"}</td>'
            f'</tr>'
        )
    return (
        f'<div class="card" id="sec-root-cause">'
        f'<div class="card-h"><h2><span class="sec-idx">01B</span>需设计确认的风险摘要（按根因去重 · 本版变动优先）</h2>'
        f'<span class="sub num">{" · ".join(sub_bits)}</span></div>'
        f'<table>'
        f'<thead><tr><th style="width:190px">规则标识</th><th style="width:86px">范围</th><th style="width:94px">状态</th>'
        f'<th style="width:115px">问题类别</th><th style="width:150px">对象 / 引脚</th>'
        f'<th style="width:120px">重复与影响面</th><th>代表性说明</th></tr></thead>'
        f'<tbody>{"".join(trs)}</tbody>'
        f'</table>'
        f'</div>'
    )


def _render_doc_digest_card(doc_digest: dict | None) -> str:
    if not isinstance(doc_digest, dict) or not doc_digest.get('total_docs'):
        return ''
    docs = doc_digest.get('docs') or []
    chips = ' '.join(
        f'<span class="chip mono">{escape(str(d.get("kind") or ""))} · {escape(str(d.get("relative_path") or ""))}</span>'
        for d in docs[:8]
    )
    excerpt_html = ''
    if doc_digest.get('readme_excerpt'):
        excerpt_html = (
            f'<div class="note-item" style="margin-top:10px">'
            f'<div class="note-head"><strong>随包说明摘要：{escape(str(doc_digest.get("readme_path") or ""))}</strong>'
            f'<span class="sub">前 600 字预览</span></div>'
            f'<div class="note-body mono" style="font-size:12px">{escape(str(doc_digest["readme_excerpt"]))}</div>'
            f'</div>'
        )
    return (
        f'<div class="card">'
        f'<div class="card-h"><h2>随包交付文档与 README 要点</h2>'
        f'<span class="sub num">共索引 {int(doc_digest.get("total_docs") or 0)} 份文档</span></div>'
        f'<div class="card-b"><div style="display:flex;gap:6px;flex-wrap:wrap">{chips}</div>{excerpt_html}</div>'
        f'</div>'
    )


def _render_grouped_rules_card(checks: list[dict] | None) -> str:
    all_checks = list(checks or ())
    if not all_checks:
        return (
            '<div class="card">'
            '<div class="card-h"><h2>规则检查结论</h2><span class="sub num">共 0 条</span></div>'
            '<div class="card-b"><span class="sub">暂无规则检查记录</span></div>'
            '</div>'
        )
    groups: OrderedDict[str, list[dict]] = OrderedDict()
    for c in all_checks:
        cid = str(c.get('check_id') or 'UNKNOWN_RULE')
        groups.setdefault(cid, []).append(c)

    # Order groups with failures first, then inconclusive, then pass
    def _group_rank(kv):
        _, items = kv
        statuses = {str(x.get('result') or x.get('status') or 'INCONCLUSIVE').upper() for x in items}
        if 'FAIL' in statuses:
            return 0
        if 'INCONCLUSIVE' in statuses:
            return 1
        if 'NOT_EXECUTED' in statuses:
            return 2
        return 3

    ordered_groups = sorted(groups.items(), key=_group_rank)
    group_html = []
    for cid, items in ordered_groups:
        n_fail = sum(1 for x in items if str(x.get('result') or x.get('status') or '').upper() == 'FAIL')
        n_inc = sum(1 for x in items if str(x.get('result') or x.get('status') or '').upper() == 'INCONCLUSIVE')
        n_pass = sum(1 for x in items if str(x.get('result') or x.get('status') or '').upper() == 'PASS')
        n_skip = len(items) - n_fail - n_inc - n_pass
        grp_status = 'FAIL' if n_fail else ('INCONCLUSIVE' if n_inc else ('NOT_EXECUTED' if n_skip and not n_pass else 'PASS'))
        open_attr = ' open' if grp_status != 'PASS' else ''
        badges = []
        if n_fail:
            badges.append(_tag(f'失败 {n_fail}', 'tag-failed'))
        if n_inc:
            badges.append(_tag(f'无法判定 {n_inc}', 'tag-partial'))
        if n_skip:
            badges.append(_tag(f'未执行 {n_skip}', 'tag-inherited'))
        if n_pass:
            badges.append(_tag(f'通过 {n_pass}', 'tag-new'))

        trs = []
        for c in items:
            c_res = str(c.get('result') or c.get('status') or 'INCONCLUSIVE').upper()
            c_detail = str(c.get('detail') or c.get('message') or c.get('summary') or '')
            scope_files = ', '.join(str(x) for x in (c.get('scope_file_keys') or [])[:8])
            findings_list = c.get('findings') or []
            findings_html = ''
            if findings_list:
                f_bits = [
                    f'<li><span class="mono">{escape(str(f.get("object_name") or ""))}</span> '
                    f'({escape(str(f.get("diff_type") or ""))}): {escape(str(f.get("detail") or ""))}</li>'
                    for f in findings_list[:10]
                ]
                more_f = f'<li class="sub">… 其余 {len(findings_list) - 10} 项见同名 Excel / JSON</li>' if len(findings_list) > 10 else ''
                findings_html = f'<ul style="margin:6px 0 0 16px;padding:0;font-size:12px">{"".join(f_bits)}{more_f}</ul>'
            detail_html = escape(c_detail) + findings_html + (f'<div class="sub mono">{escape(scope_files)}</div>' if scope_files else '')
            refs_str = ', '.join(r['name'] for r in (c.get('resolved_refs') or [])) or '—'
            hay = escape(f'{cid} {c_res} {c_detail} {scope_files} {refs_str}'.lower())
            trs.append(
                f'<tr class="rule-row" data-status="{escape(c_res)}" data-q="{hay}">'
                f'<td class="nowrap" style="width:110px">{_check_status_tag(c_res)}</td>'
                f'<td>{detail_html or "—"}</td>'
                f'<td class="mono" style="width:220px">{escape(refs_str)}</td>'
                f'</tr>'
            )
        from ai_lib_qor.checks.path_plugins import canonical_rule_title
        rule_zh = canonical_rule_title(cid)
        title_html = (
            f'<strong>{escape(rule_zh)}</strong><span class="mono sub">{escape(cid)}</span>'
            if rule_zh and rule_zh != cid
            else f'<strong class="mono">{escape(cid)}</strong>'
        )
        group_html.append(
            f'<details class="rule-group" data-group-status="{escape(grp_status)}"{open_attr}>'
            f'<summary>'
            f'<div class="rule-group-meta">{title_html}<span class="sub num">共 {len(items)} 条</span></div>'
            f'<div class="rule-group-meta">{"".join(badges)}</div>'
            f'</summary>'
            f'<table><thead><tr><th style="width:110px">状态</th><th>结论说明与受影响对象</th><th style="width:220px">关联证据</th></tr></thead>'
            f'<tbody>{"".join(trs)}</tbody></table>'
            f'</details>'
        )

    return (
        f'<div class="card">'
        f'<div class="card-h"><h2><span class="sec-idx">02</span>规则检查结论（按规则分组）</h2>'
        f'<span id="r-cnt" class="sub num">共 {len(all_checks)} 条 · {len(ordered_groups)} 项规则</span></div>'
        f'<div class="filter-bar">'
        f'<select id="r-status" onchange="filterRules()">'
        f'<option value="">全部状态</option>'
        f'<option value="FAIL">仅失败</option>'
        f'<option value="INCONCLUSIVE">仅无法判定</option>'
        f'<option value="NOT_EXECUTED">仅未执行</option>'
        f'<option value="PASS">仅通过</option>'
        f'</select>'
        f'<input id="r-q" type="search" placeholder="搜索规则、对象或说明…" oninput="filterRules()">'
        f'</div>'
        f'<div id="r-groups">{"".join(group_html)}</div>'
        f'</div>'
    )


def _render_changes_card(changes: list[dict] | None, partial_comps: list[dict] | None, facts_evidence: dict | None = None) -> str:
    chg_list = list(changes or ())
    part_list = list(partial_comps or ())
    if not chg_list and not part_list:
        return ''
    shown = chg_list[:_MAX_INLINE_CHANGE_ROWS]
    cap_banner = (
        f'<div class="cap-banner">共检测到 {len(chg_list)} 条对象与接口差异，当前离线 HTML 展示前 {_MAX_INLINE_CHANGE_ROWS} 条；完整全量明细请查看同名 Excel / JSON。</div>'
        if len(chg_list) > _MAX_INLINE_CHANGE_ROWS else ''
    )
    trs = []
    for ch in shown:
        view = str(ch.get('view') or '')
        path = str(ch.get('path') or '')
        if ch.get('attribute'):
            fmt = format_lef_change(ch, facts_evidence or {})
            obj = fmt.get('object_name') or str(ch.get('object_name') or '—')
            dtype = fmt.get('diff_type') or str(ch.get('attribute') or '变更')
            old_t = str(fmt.get('old_text') or '')
            new_t = str(fmt.get('new_text') or '')
            span = f'{old_t} → {new_t}' if (old_t or new_t) else ''
            note = str(fmt.get('note') or '')
            detail = ' · '.join(x for x in (span, note) if x)
        else:
            obj = str(ch.get('object_name') or ch.get('object') or '—')
            dtype = str(ch.get('diff_type') or ch.get('change_type') or '变更')
            detail = str(ch.get('detail') or '')
        hay = escape(f'{view} {obj} {dtype} {path} {detail}'.lower())
        trs.append(
            f'<tr data-q="{hay}">'
            f'<td class="nowrap"><span class="chip">{escape(view)}</span></td>'
            f'<td class="mono"><strong>{escape(obj)}</strong></td>'
            f'<td class="mono nowrap">{_tag(dtype or "变更", "tag-partial")}</td>'
            f'<td class="mono">{escape(path)}</td>'
            f'<td>{escape(detail) or "—"}</td>'
            f'</tr>'
        )
    # Also unpack structured partial diffs (Liberty / Verilog / CDL / SPICE) into the same diff table
    for pitem in part_list:
        if len(trs) >= _MAX_INLINE_CHANGE_ROWS:
            break
        for row in unpack_partial_diff(pitem, facts_evidence or {}):
            if len(trs) >= _MAX_INLINE_CHANGE_ROWS:
                break
            view = str(row[1] or '')
            path = str(row[2] or '')
            obj = str(row[4] or '—')
            dtype = str(row[5] or '接口变化')
            old_t = str(row[6] or '')
            new_t = str(row[7] or '')
            span = f'{old_t} → {new_t}' if (old_t or new_t) else ''
            note = str(row[8] or '')
            detail = ' · '.join(x for x in (span, note) if x)
            hay = escape(f'{view} {obj} {dtype} {path} {detail}'.lower())
            trs.append(
                f'<tr data-q="{hay}">'
                f'<td class="nowrap"><span class="chip">{escape(view)}</span></td>'
                f'<td class="mono"><strong>{escape(obj)}</strong></td>'
                f'<td class="mono nowrap">{_tag(dtype, "tag-partial")}</td>'
                f'<td class="mono">{escape(path)}</td>'
                f'<td>{escape(detail) or "—"}</td>'
                f'</tr>'
            )
    part_note = ''
    if part_list:
        part_items = ''.join(
            f'<li><span class="chip">{escape(str(p.get("view") or ""))}</span> '
            f'<span class="mono">{escape(str(p.get("path") or ""))}</span> — '
            f'{escape(str(p.get("note") or p.get("summary") or "部分比对完成"))}</li>'
            for p in part_list[:20]
        )
        part_note = f'<div class="card-b" style="border-top:1px solid var(--border)"><div class="sub"><strong>部分覆盖比对提示（{len(part_list)} 项）：</strong></div><ul style="margin:6px 0 0 18px;padding:0;font-size:12px">{part_items}</ul></div>'

    table_html = (
        '<table><thead><tr><th style="width:92px">View</th><th style="width:180px">对象 / 引脚</th>'
        '<th style="width:140px">差异类型</th><th style="width:240px">文件路径</th><th>变更详情</th></tr></thead>'
        f'<tbody id="c-body">{"".join(trs)}</tbody></table>'
        if trs else ''
    )
    filter_html = (
        '<div class="filter-bar"><input id="c-q" type="search" placeholder="搜索对象、引脚、路径或差异类型…" oninput="filterChanges()"></div>'
        if trs else ''
    )
    return (
        f'<div class="card">'
        f'<div class="card-h"><h2>对象与接口差异明细</h2>'
        f'<span id="c-cnt" class="sub num">共 {len(chg_list)} 条差异'
        + (f' · 部分比对 {len(part_list)} 项' if part_list else '')
        + '</span></div>'
        f'{cap_banner}{filter_html}{table_html}{part_note}'
        f'</div>'
    )


def _render_pvt_card(pvt_inventory: dict | None) -> str:
    if not isinstance(pvt_inventory, dict) or not pvt_inventory.get('has_timing_views'):
        return ''
    ps = pvt_inventory.get('summary') or {}
    pf = pvt_inventory.get('facets') or {}
    all_rows = list(pvt_inventory.get('rows') or ())
    show_rows, truncated = _prioritize_pvt_rows(all_rows, _MAX_INLINE_PVT_ROWS)
    show_ctx = len(pf.get('contexts') or ()) > 1

    proc_opts = ''.join(f'<option value="{escape(x["value"])}">{escape(x["value"])} ({x["count"]})</option>' for x in (pf.get('processes') or ()))
    volt_opts = ''.join(f'<option value="{escape(x["value"])}">{escape(x["value"])} ({x["count"]})</option>' for x in (pf.get('voltages') or ()))
    temp_opts = ''.join(f'<option value="{escape(x["value"])}">{escape(x["value"])} ({x["count"]})</option>' for x in (pf.get('temperatures') or ()))
    rc_base_facets = pf.get('rc_bases') if pf.get('rc_bases') is not None else (pf.get('rcs') or ())
    rc_opts = ''.join(f'<option value="{escape(x["value"])}">{escape(x["value"])} ({x["count"]})</option>' for x in rc_base_facets)
    cc_axes_facets = pf.get('cc_axes') or ()
    cc_sel_html = ''
    if ps.get('cc_axis_count'):
        cc_opts = ''.join(f'<option value="{escape(x["value"])}">{escape(x["value"])} ({x["count"]})</option>' for x in cc_axes_facets)
        cc_sel_html = f'<select id="p-cc" onchange="filterPvt()"><option value="">全部耦合轴</option>{cc_opts}</select>'
    tscale_sel_html = ''
    if ps.get('temp_scaled_count'):
        tscale_sel_html = (
            f'<select id="p-tscale" onchange="filterPvt()"><option value="">T 版/非 T 版</option>'
            f'<option value="1">仅 T 版 ({ps.get("temp_scaled_count", 0)})</option>'
            f'<option value="0">非 T 版 ({max(0, int(ps.get("total_corners", len(all_rows))) - int(ps.get("temp_scaled_count", 0)))})</option></select>'
        )

    rows_html = render_fragment(
        'fragments/pvt_inventory_rows.html',
        rows=show_rows,
        show_ctx=show_ctx,
        emit_filter_attrs=True,
        offline_mode=True,
        empty_message='',
    )

    cap_banner = (
        f'<div class="cap-banner">本版共 {len(all_rows)} 个 PVT/RC Corner，当前离线 HTML 展示前 {_MAX_INLINE_PVT_ROWS} 项（优先展示未配对/未识别项）；全量统计请见同名 Excel「08-PVT与RC统计」工作表。</div>'
        if truncated else ''
    )
    ctx_th = '<th style="width:140px">目录上下文</th>' if show_ctx else ''
    rc_summary = f' / {ps.get("rc_base_count", 0)} 类主 RC' if ps.get('rc_base_count') else (f' / {ps.get("rc_count", 0)} 种 RC' if ps.get('rc_count') else '')
    return (
        f'<div class="card">'
        f'<div class="card-h"><h2><span class="sec-idx">04</span>PVT / RC Corner 统计表</h2>'
        f'<span id="p-cnt" class="sub num">共 {ps.get("total_corners", len(all_rows))} 个 Corner · '
        f'.lib {ps.get("lib_files", 0)} · .db {ps.get("db_files", 0)} · '
        f'覆盖 {ps.get("process_count", 0)} 种工艺 / {ps.get("voltage_count", 0)} 种电压 / {ps.get("temperature_count", 0)} 种温度{rc_summary}</span></div>'
        f'{cap_banner}'
        f'<div class="filter-bar">'
        f'<select id="p-proc" onchange="filterPvt()"><option value="">全部 Process</option>{proc_opts}</select>'
        f'<select id="p-volt" onchange="filterPvt()"><option value="">全部 Voltage</option>{volt_opts}</select>'
        f'<select id="p-temp" onchange="filterPvt()"><option value="">全部 Temp</option>{temp_opts}</select>'
        f'<select id="p-rc" onchange="filterPvt()"><option value="">全部主 RC</option>{rc_opts}</select>'
        f'{cc_sel_html}{tscale_sel_html}'
        f'<select id="p-pair" onchange="filterPvt()"><option value="">全部 .lib/.db</option><option value="BOTH">LIB + DB</option><option value="LIB_ONLY">仅 .lib</option><option value="DB_ONLY">仅 .db</option></select>'
        f'<input id="p-q" type="search" placeholder="搜索 Corner、RC 原文或路径…" oninput="filterPvt()">'
        f'</div>'
        f'<table><thead><tr><th style="width:88px">Process</th><th style="width:105px">Voltage</th>'
        f'<th style="width:76px">Temp</th><th style="width:165px">RC Corner (主/CC/T)</th><th style="width:110px">模型 / 类型</th>'
        f'{ctx_th}<th style="width:92px">.lib / .db</th><th class="pvt-col-path">Corner 文件 / 路径</th></tr></thead>'
        f'<tbody id="p-body">{rows_html}</tbody></table>'
        f'</div>'
    )


def _render_macro_summary_card(macro_summary: dict | None, *, sec_num: str = '03') -> str:
    if not isinstance(macro_summary, dict) or not macro_summary.get('has_macros'):
        return ''
    s = macro_summary.get('summary') or {}
    rows = macro_summary.get('rows') or []
    trunc_html = (
        f'<div class="cap-banner">共 {int(s.get("macro_count") or 0)} 个 Macro，离线报告展示前 {len(rows)} 项。</div>'
        if s.get('truncated') else ''
    )
    body_html = render_fragment(
        'fragments/macro_summary_body.html',
        data=macro_summary,
        show_facts_link=False,
    )
    return (
        f'<div class="card" id="sec-macros">'
        f'<div class="card-h"><h2><span class="sec-idx">{escape(sec_num)}</span>Macro 物理与接口速览</h2>'
        f'<span class="sub num">{escape(str(macro_summary.get("source_note") or ""))}</span></div>'
        f'{trunc_html}{body_html}'
        f'</div>'
    )


def _offline_copy_btns(old_abs: str, new_abs: str, diff_command: str = 'vimdiff') -> str:
    btns: list[str] = []
    primary = new_abs or old_abs
    if primary:
        btns.append(
            f'<button type="button" class="cp-btn" data-p="{escape(primary)}" '
            f'title="复制绝对路径：{escape(primary)}" onclick="copyTxt(this,this.dataset.p)">路径</button>'
        )
    if old_abs and new_abs and old_abs != new_abs:
        btns.append(
            f'<button type="button" class="cp-btn" data-o="{escape(old_abs)}" data-n="{escape(new_abs)}" '
            f'title="复制终端对比命令（{escape(diff_command)}）" onclick="copyDiff(this,this.dataset.o,this.dataset.n)">Diff</button>'
        )
    return ' '.join(btns) or '<span class="sub">—</span>'


def _render_summary_deck_html(srs: dict | None) -> str:
    """Render 3D Coverflow version carousel (hero = delivery version, composed = 合成有效版本 <= revision)."""
    if not isinstance(srs, dict):
        return ''
    cards = list(srs.get('up_to_rev_history') or srs.get('revision_cards') or ())
    if not cards:
        return ''
    init_idx = next((i for i, rc in enumerate(cards) if rc.get('is_current')), len(cards) - 1)
    _tone_tag = {'fail': 'tag-failed', 'warn': 'tag-partial', 'ok': 'tag-new', 'muted': 'tag-inherited'}
    cards_html: list[str] = []
    dots_html: list[str] = []
    for idx, rc in enumerate(cards):
        delta = idx - init_idx
        pos = -3 if delta < -2 else (3 if delta > 2 else delta)
        tone = escape(str(rc.get('tone') or 'muted'))
        tag_cls = _tone_tag.get(str(rc.get('tone') or 'muted'), 'tag-inherited')
        rev_s = str(rc.get('revision') or '')
        disp_v = str(rc.get('display_version') or rc.get('source_version') or rev_s)
        tick_lbl = str(rc.get('tick_label') or disp_v)
        drop_k = str(rc.get('drop_kind_zh') or '')
        cmp_ref = str(rc.get('compare_ref_zh') or '')
        kind_bits = ' · '.join(x for x in (drop_k, cmp_ref if cmp_ref != '首版交付' else '') if x)
        kind_html = f'<span class="vdeck-src">{escape(kind_bits)}</span>' if kind_bits else ''
        snap_html = f'<span class="vdeck-rev-tag mono">合成有效版本 {escape(rev_s)}</span>'
        acc_badge = '<span class="vdeck-acc">已采纳</span>' if rc.get('is_accepted') else '<span class="vdeck-unacc">未采纳</span>'
        dec_badge = str(rc.get('decision_badge_zh') or rc.get('verdict_text') or '')
        brief_txt = str(rc.get('brief_copy_text') or '')
        copy_brief_btn = (
            f'<button type="button" class="cp-btn" data-p="{escape(brief_txt)}" '
            f'title="一键复制完整中文版本验收简报" onclick="event.stopPropagation();copyTxt(this,this.dataset.p)">复制简报</button>'
            if brief_txt else ''
        )
        narr_txt = str(rc.get('narrative_zh') or rc.get('headline') or '')
        narr_html = f'<p class="vdeck-narrative tone-{tone}">{escape(narr_txt)}</p>'

        blks = list(rc.get('blocker_lines') or ())
        blk_html = ''
        if blks:
            blk_rows = []
            for i_b, b in enumerate(blks[:2], 1):
                st_lbl = str(b.get('scope_tag') or '')
                st_span = (
                    f'<span class="vdeck-scope-tag {"is-new" if st_lbl == "本版引入" else "is-old"}">{escape(st_lbl)}</span>'
                    if st_lbl else ''
                )
                blk_rows.append(
                    f'<a class="vdeck-blocker is-{escape(str(b.get("kind") or "fail"))}" href="#sec-root-cause" '
                    f'title="{escape(str(b.get("text") or ""))}" onclick="event.stopPropagation()">'
                    f'{st_span}<span class="vdeck-blocker-txt">{i_b}. {escape(str(b.get("text") or ""))}</span></a>'
                )
            blk_html = f'<div class="vdeck-blockers">{"".join(blk_rows)}</div>'

        mem_n = int(rc.get('member_count') or 0)
        drop_n = int(rc.get('this_drop_count') or mem_n)
        inh_n = int(rc.get('inherited_count') or 0)
        act_p = int(rc.get('active_parseable') or 0)
        parsed_n = int(rc.get('parsed_files') or 0)
        excl_bd = str(rc.get('excluded_breakdown_zh') or '')
        chg_zh = str(rc.get('change_summary_zh') or '')

        ledger_bits = [f'实到 {drop_n}' + (f' / 沿用 {inh_n}' if inh_n else '') + f' / 全集 {mem_n}']
        if rc.get('verdict_code') != 'NOT_CHECKED':
            pct = rc.get('active_parse_pct')
            pct_s = f' ({pct:.0f}%)' if pct is not None else ''
            ledger_bits.append(f'应解析 {parsed_n}/{act_p}{pct_s}')
            if chg_zh and chg_zh not in ('首版基线建立', '接口/物理无实质变化'):
                ledger_bits.append(chg_zh)
            if excl_bd:
                ledger_bits.append(f'未解析({excl_bd})')
        else:
            ledger_bits.append('尚未执行检查')
        foot_left = ' · '.join(ledger_bits)
        tab_idx = '0' if pos == 0 else '-1'
        cards_html.append(
            f'<article class="vdeck-card tone-{tone}" data-vdeck-card="{idx}" data-pos="{pos}" '
            f'tabindex="{tab_idx}" onclick="if(this.getAttribute(\'data-pos\')!==\'0\')vdeckGo({idx})">'
            f'<div>'
            f'<div class="vdeck-head">'
            f'<div class="vdeck-title-grp"><span class="vdeck-rev mono">{escape(disp_v)}</span>{kind_html}{snap_html}</div>'
            f'<div style="display:flex;align-items:center;gap:5px">{acc_badge}{_tag(dec_badge, tag_cls)}{copy_brief_btn}</div>'
            f'</div>'
            f'{narr_html}{blk_html}'
            f'</div>'
            f'<div class="vdeck-foot">'
            f'<span class="vdeck-id-line num" title="{escape(foot_left)}">{escape(foot_left)}</span>'
            f'</div>'
            f'</article>'
        )
        active_dot = ' is-active' if idx == init_idx else ''
        dots_html.append(
            f'<button type="button" class="vdeck-dot-btn{active_dot}" data-vdeck-dot="{idx}" title="版本 {escape(disp_v)} · 合成有效版本 {escape(rev_s)}" onclick="vdeckGo({idx})">'
            f'<span class="vdeck-dot tone-{tone}"></span><span class="mono">{escape(tick_lbl)}</span></button>'
        )
    nav_arrows = (
        '<button type="button" class="vdeck-arrow vdeck-arrow-prev" aria-label="上一版本" onclick="vdeckStep(-1)">‹</button>'
        '<button type="button" class="vdeck-arrow vdeck-arrow-next" aria-label="下一版本" onclick="vdeckStep(1)">›</button>'
        if len(cards) > 1 else ''
    )
    rail_html = (
        f'<div class="vdeck-rail" role="tablist" aria-label="版本时间线切换">{"".join(dots_html)}</div>'
        if len(cards) > 1 else ''
    )
    return (
        f'<section class="vdeck-wrap" id="sec-summary-deck" data-vdeck-init="{init_idx}" aria-label="版本摘要轮转舞台">'
        f'<div class="vdeck-viewport">'
        f'{nav_arrows}'
        f'<div class="vdeck-stage">{"".join(cards_html)}</div>'
        f'</div>'
        f'{rail_html}'
        f'</section>'
    )


def _render_raw_dir_bar(raw_dir_summary: dict | None, diff_command: str = 'vimdiff', identity_summary: dict | None = None) -> str:
    rds = raw_dir_summary if isinstance(raw_dir_summary, dict) else {}
    t_dir = str(rds.get('target_primary_dir') or '')
    b_dir = str(rds.get('baseline_primary_dir') or '')
    id_sum = identity_summary if isinstance(identity_summary, dict) else None
    has_id = bool(id_sum and (id_sum.get('relocated_total') or id_sum.get('ambiguous_count')))
    if not t_dir and not b_dir and not has_id:
        return ''
    lines: list[str] = []
    if t_dir:
        t_ver = str(rds.get('target_version') or '')
        t_extra = rds.get('target_extra_dirs') or []
        extra_txt = f' <span class="sub">（另沿用 {len(t_extra)} 个历史交付）</span>' if t_extra else ''
        lines.append(
            f'<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">'
            f'<strong>目标 RAW 目录</strong><span class="chip">{escape(t_ver)}</span>'
            f'<code class="mono" style="background:var(--muted);padding:2px 6px;border-radius:4px;word-break:break-all">{escape(t_dir)}</code>'
            f'<button type="button" class="cp-btn" data-p="{escape(t_dir)}" onclick="copyTxt(this,this.dataset.p)">复制目录</button>{extra_txt}</div>'
        )
    if b_dir and b_dir != t_dir:
        b_ver = str(rds.get('baseline_version') or '')
        b_extra = rds.get('baseline_extra_dirs') or []
        extra_txt = f' <span class="sub">（另含 {len(b_extra)} 个历史基线目录）</span>' if b_extra else ''
        lines.append(
            f'<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">'
            f'<strong>基线 RAW 目录</strong><span class="chip">{escape(b_ver)}</span>'
            f'<code class="mono" style="background:var(--muted);padding:2px 6px;border-radius:4px;word-break:break-all">{escape(b_dir)}</code>'
            f'<button type="button" class="cp-btn" data-p="{escape(b_dir)}" onclick="copyTxt(this,this.dataset.p)">复制目录</button>{extra_txt}</div>'
        )
    if has_id and id_sum:
        fp_kb = round(int(id_sum.get('bytes_read') or 0) / 1024.0, 1)
        lines.append(
            f'<div id="check-identity-strip" class="num"><strong>目录迁移与五态复核：</strong>'
            f'迁移未变 <strong>{id_sum.get("relocated_unchanged_count", 0)}</strong> · '
            f'迁移快检一致 <strong>{id_sum.get("relocated_quick_match_count", 0)}</strong> · '
            f'实质变更 <strong>{id_sum.get("modified_count", 0)}</strong> · '
            f'真正新增 <strong>{id_sum.get("truly_new_count", 0)}</strong> · '
            f'待配对冲突 <strong>{id_sum.get("ambiguous_count", 0)}</strong>'
            f'（懒指纹读取 {fp_kb} KB · 缓存命中 {id_sum.get("cache_hits", 0)} · {id_sum.get("elapsed_ms", 0)} ms）</div>'
        )
    summary_dir = t_dir or b_dir
    summary_dir_html = ''
    if summary_dir:
        escaped_dir = escape(summary_dir)
        summary_dir_html = f'<span class="meta-fold-dir" title="{escaped_dir}">{escaped_dir}</span>'
    copy_inline = (
        f'<button type="button" class="cp-btn" data-p="{escape(summary_dir)}" '
        f'onclick="event.preventDefault();event.stopPropagation();copyTxt(this,this.dataset.p)">复制目录</button>'
        if summary_dir else ''
    )
    id_pill = (
        f'<span class="chip num">迁移 {id_sum.get("relocated_total", 0)} · 变更 {id_sum.get("modified_count", 0)}</span>'
        if (has_id and id_sum) else ''
    )
    return (
        f'<details class="meta-fold-bar" id="sec-raw-dirs">'
        f'<summary class="meta-fold-sum">'
        f'<div class="meta-fold-left">'
        f'<strong>RAW 目录与迁移详情</strong>'
        f'{summary_dir_html}'
        f'{copy_inline}{id_pill}'
        f'</div>'
        f'<span class="sub nowrap">终端复核 <code class="mono">{escape(diff_command)}</code> · 展开详情 ▾</span>'
        f'</summary>'
        f'<div class="meta-fold-body">{"".join(lines)}</div>'
        f'</details>'
    )


def _render_version_change_brief_card(cb: dict | None, *, diff_command: str = 'vimdiff') -> str:
    if not isinstance(cb, dict):
        return ''
    c = cb.get('counts') or {}
    cc_rows = cb.get('content_changes') or []
    cf_rows = cb.get('compared_files') or []
    base = cb.get('baseline') or ''
    base_txt = '逐文件对比各自上一交付' if base == '__prev_file__' else (base or '仅单版自检（未设基线）')

    # Content changes table (Macro / Pin / Cell / Corner)
    if cc_rows:
        cc_trs = []
        for item in cc_rows:
            scope_tag = _tag('本版' if item.get('is_current_drop') else '历史', 'tag-updated' if item.get('is_current_drop') else 'tag-inherited')
            bv = item.get('baseline_version') or '无'
            tv = item.get('target_version') or '移除'
            ver_sub = f'<div class="sub mono">{escape(bv)} → {escape(tv)}</div>' if (item.get('baseline_version') or item.get('target_version')) else ''
            old_abs = str(item.get('baseline_raw_path') or '')
            new_abs = str(item.get('target_raw_path') or '')
            tip = f'旧版: {old_abs}&#10;新版: {new_abs}' if (old_abs and new_abs and old_abs != new_abs) else (new_abs or old_abs)
            cc_trs.append(
                f'<tr>'
                f'<td>{scope_tag}</td>'
                f'<td class="mono">{escape(str(item.get("view") or ""))}</td>'
                f'<td><span class="chip">{escape(str(item.get("object_type") or ""))}</span> <strong class="mono">{escape(str(item.get("object_name") or ""))}</strong></td>'
                f'<td>{_tag(str(item.get("change_label") or ""), str(item.get("change_cls") or "tag-updated"))}</td>'
                f'<td class="mono"><span class="sub">{escape(str(item.get("old_text") or "—"))}</span> → <strong>{escape(str(item.get("new_text") or "—"))}</strong></td>'
                f'<td class="mono" title="{escape(tip)}">{escape(str(item.get("path") or "—"))}{ver_sub}</td>'
                f'<td class="nowrap" style="text-align:right">{_offline_copy_btns(old_abs, new_abs, diff_command)}</td>'
                f'</tr>'
            )
        cc_body = (
            '<div style="overflow-x:auto"><table>'
            '<thead><tr><th style="width:68px">归属</th><th style="width:80px">View</th><th>对象与引脚</th>'
            '<th style="width:130px">变化类型</th><th>旧值 → 新值</th><th>涉及文件与对比版本</th><th style="width:110px;text-align:right">复核复制</th></tr></thead>'
            f'<tbody>{"".join(cc_trs)}</tbody></table></div>'
        )
    else:
        empty_msg = (
            '本次已比对的解析文件内，Macro 尺寸、Pin 名称/方向、Liberty Cell/Pin 与 PVT/RC Corner 均未发现变化。'
            if cb.get('has_baseline') else
            '当前为单版自检模式，未设置对比基线。'
        )
        cc_body = f'<div class="card-b"><span class="sub">{escape(empty_msg)}</span></div>'

    # Compared files table
    cf_block = ''
    if cf_rows:
        cf_trs = []
        for cf in cf_rows:
            scope_tag = _tag('本版' if cf.get('is_current_drop') else '历史', 'tag-updated' if cf.get('is_current_drop') else 'tag-inherited')
            bv = cf.get('baseline_version') or '无旧版'
            tv = cf.get('target_version') or '移除'
            old_abs = str(cf.get('baseline_raw_path') or '')
            new_abs = str(cf.get('target_raw_path') or '')
            tip = f'旧版: {old_abs}&#10;新版: {new_abs}' if (old_abs and new_abs and old_abs != new_abs) else (new_abs or old_abs)
            cf_trs.append(
                f'<tr>'
                f'<td>{scope_tag}</td>'
                f'<td class="mono">{escape(str(cf.get("view") or ""))}</td>'
                f'<td class="mono" title="{escape(tip)}"><strong>{escape(str(cf.get("path") or ""))}</strong></td>'
                f'<td class="mono"><span class="sub">{escape(bv)}</span> → <strong>{escape(tv)}</strong></td>'
                f'<td>{_tag(str(cf.get("status_zh") or ""), str(cf.get("status_cls") or "tag-inherited"))}</td>'
                f'<td class="nowrap" style="text-align:right">{_offline_copy_btns(old_abs, new_abs, diff_command)}</td>'
                f'</tr>'
            )
        cf_block = (
            '<div style="padding:9px 16px;background:var(--muted);border-top:1px solid var(--border);border-bottom:1px solid var(--border);font-size:12.5px;font-weight:600">'
            f'B. 对比了之前的哪些文件（基线旧版 → 当前新版，展示 {len(cf_rows)} 份）</div>'
            '<div style="overflow-x:auto"><table>'
            '<thead><tr><th style="width:68px">归属</th><th style="width:80px">View</th><th>文件相对路径</th>'
            '<th>对比版本（旧版 → 新版）</th><th style="width:170px">比对结果</th><th style="width:110px;text-align:right">复核复制</th></tr></thead>'
            f'<tbody>{"".join(cf_trs)}</tbody></table></div>'
        )

    kpi_3q = (
        '<div class="macro-kpis num">'
        f'<span class="macro-kpi-item">① 本版实到 <strong>{int(c.get("this_drop_files") or 0)}</strong> 份（沿用 {int(c.get("inherited_files") or 0)}）</span>'
        f'<span class="macro-kpi-item">② 对比旧文件 <strong>{int(c.get("compared_pairs") or 0)}</strong> 份（有变 {int(c.get("compared_diff") or 0)} / 一致 {int(c.get("compared_match") or 0)}）</span>'
        f'<span class="macro-kpi-item">③ 对象内容变化 <strong>{int(c.get("content_changes_total") or 0)}</strong> 处（Macro {int(c.get("macro_changes") or 0)} · Pin {int(c.get("pin_changes") or 0)} · Cell {int(c.get("cell_changes") or 0)} · Corner {int(c.get("corner_changes") or 0)}）</span>'
        '</div>'
    )
    return (
        '<div class="card" id="sec-change-brief">'
        '<div class="card-h"><h2><span class="sec-idx">01</span>本版变化总览（改了什么 · 对比了哪些文件 · Macro / Pin 哪些内容变了）</h2>'
        f'<span class="sub">对比基准：{escape(base_txt)}</span></div>'
        f'{kpi_3q}'
        '<div style="padding:9px 16px;background:var(--muted);border-bottom:1px solid var(--border);font-size:12.5px;font-weight:600">'
        f'A. 文件内具体内容变化（Macro 尺寸 / Pin 增删改向 / Cell / Corner · 共 {int(c.get("content_changes_total") or 0)} 处）</div>'
        f'{cc_body}{cf_block}'
        '</div>'
    )


def render_check_html_report(
    data: dict,
    *,
    pvt_inventory: dict | None = None,
    root_cause_summary: list[dict] | None = None,
    delivery_delta: dict | None = None,
    doc_digest: dict | None = None,
    view_trend: dict | None = None,
    macro_summary: dict | None = None,
    diff_command: str = 'vimdiff',
) -> str:
    """Render a self-contained offline HTML report from `build_check_view()` data."""
    report = data['report']
    vendor = data['vendor']
    library = data['library']
    ip = data.get('business_ip')
    scope_label = f'{vendor} / {library}' + (f' :: {ip}' if ip else '')
    rev = report.get('revision') or ''
    base = report.get('baseline')
    title = f'质量检查报告 · {library}' + (f' ({ip})' if ip else '') + f' · {rev}'
    quality = data['quality']
    src_counts = data.get('source_counts') or {}
    parse_counts = data.get('parse_counts') or {}
    all_file_rows = list(data.get('file_rows') or ())
    file_rows, files_truncated = _prioritize_file_rows(all_file_rows, _MAX_INLINE_FILE_ROWS)
    changed_src = src_counts.get('NEW', 0) + src_counts.get('UPDATED', 0) + src_counts.get('REMOVED', 0)
    summ = report.get('summary') or {}

    if delivery_delta is None:
        delivery_delta = data.get('delivery_delta') or build_delivery_delta_summary(all_file_rows, report)
    if pvt_inventory is None:
        pvt_inventory = data.get('pvt_inventory') or build_pvt_inventory_for_report(report)
    if doc_digest is None:
        doc_digest = data.get('doc_digest')
    if root_cause_summary is None:
        root_cause_summary = data.get('root_cause_summary')
        if root_cause_summary is None:
            chg_p = delivery_delta.get('changed_paths') if delivery_delta.get('mode') != 'STATIC' else None
            root_cause_summary = build_root_cause_summary(data.get('checks'), changed_paths=chg_p)

    cov_cards = []
    for vc in data.get('view_coverage') or []:
        fill_cls = 'fail' if vc['failed'] > 0 else ('skip' if vc['is_skipped_policy'] else '')
        pct = vc['parsed_pct']
        note_bits = [f"已解析 {vc['parsed']}/{vc['total']}"]
        if vc['is_skipped_policy']:
            note_bits.append('按策略跳过')
        if vc['failed']:
            note_bits.append(f"失败 {vc['failed']}")
        if vc['diff_count']:
            note_bits.append(f"内容有变 {vc['diff_count']}")
        cov_cards.append(
            f'<div class="cov-card">'
            f'<div class="cov-top"><strong class="mono">{escape(vc["view"])}</strong><span class="num">{pct:.0f}%</span></div>'
            f'<div class="bar"><div class="bar-fill {fill_cls}" style="width:{min(100, max(0, pct))}%"></div></div>'
            f'<div class="sub num">{" · ".join(escape(x) for x in note_bits)}</div>'
            f'</div>'
        )

    file_trs = []
    for r in file_rows:
        src_map = {
            'NEW': ('新增', 'tag-new'),
            'UPDATED': ('来源更新', 'tag-updated'),
            'REMOVED': ('已移除', 'tag-failed'),
            'INHERITED': ('继承', 'tag-inherited'),
        }
        s_txt, s_cls = src_map.get(r['source_status'], ('当前成员', 'tag-inherited'))
        c_map = {
            'CURRENT_CONTENT_DIFF': ('实质变更', 'tag-partial'),
            'CURRENT_CONTENT_MATCH': ('内容一致', 'tag-new'),
            'PARTIAL_DIFF': ('部分差异', 'tag-partial'),
            'PARTIAL_MATCH': ('部分一致', 'tag-inherited'),
            'RELOCATED_UNCHANGED': ('迁移未变', 'tag-new'),
            'RELOCATED_QUICK_MATCH': ('迁移快检一致', 'tag-inherited'),
            'MODIFIED': ('实质变更', 'tag-partial'),
            'UNPAIRED_AMBIGUOUS': ('待配对冲突', 'tag-failed'),
        }
        c_txt, c_cls = c_map.get(r['content_status'], (str(r.get('identity_state_zh') or '未比对'), 'tag-inherited'))
        ver_arrow = f'{r["baseline_version"]} → {r["target_version"] or "移除"}' if r['baseline_version'] else (r['target_version'] or '')
        old_abs = str(r.get('baseline_raw_path') or '')
        new_abs = str(r.get('target_raw_path') or '')
        tip = f'旧版: {old_abs}&#10;新版: {new_abs}' if (old_abs and new_abs and old_abs != new_abs) else (new_abs or old_abs)
        hay = escape(f'{r["view"]} {r["path"]} {r["target_version"]} {r["baseline_version"]}'.lower())
        file_trs.append(
            f'<tr data-view="{escape(r["view"])}" data-src="{escape(r["source_status"])}" data-content="{escape(r["content_status"])}" data-q="{hay}">'
            f'<td><span class="chip">{escape(r["view"])}</span></td>'
            f'<td class="mono" title="{escape(tip)}">{escape(r["path"])}</td>'
            f'<td>{_tag(s_txt, s_cls)}<div class="sub mono">{escape(ver_arrow)}</div></td>'
            f'<td>{_parse_status_tag(r["parse_status"])}<div class="sub">{escape(r.get("parse_note") or "")}</div></td>'
            f'<td>{_tag(c_txt, c_cls)}</td>'
            f'<td class="nowrap" style="text-align:right">{_offline_copy_btns(old_abs, new_abs, diff_command)}</td>'
            f'</tr>'
        )

    files_cap_banner = (
        f'<div class="cap-banner">本版共 {len(all_file_rows)} 个文件，当前离线 HTML 优先内联展示前 {len(file_rows)} 个文件（解析失败 / 内容有变 / 来源变动优先）；全量清单请见同名 Excel / JSON。</div>'
        if files_truncated else ''
    )

    view_opts = ''.join(f'<option value="{escape(v)}">{escape(v)}</option>' for v in (data.get('views_present') or []))
    tooling = report.get('tooling') if isinstance(report.get('tooling'), dict) else {}
    skipped = tooling.get('skipped_views') or []
    lf_info = tooling.get('liberty_filter') if isinstance(tooling.get('liberty_filter'), dict) else None
    policy_notes = [f'<strong>检查范围说明：</strong>{escape(str(report.get("note") or ""))}']
    if lf_info and lf_info.get('applied'):
        lef_cov_bit = (
            f'（覆盖 {lf_info.get("lef_context_covered", 0)}/{lf_info["lef_context_total"]} 个 LEF 目录）'
            if lf_info.get('lef_context_total') else ''
        )
        policy_notes.append(
            f'<strong>Liberty 按策略抽样解析：</strong>已解析 {lf_info.get("selected_count", 0)} / {lf_info.get("total_liberty_files", 0)} 份'
            f'{lef_cov_bit}，其余 {lf_info.get("skipped_count", 0)} 份按配置跳过（属预期抽样策略，非漏查风险）'
        )
    if skipped:
        policy_notes.append(f'<strong>按配置跳过视图：</strong><span class="mono">{escape(", ".join(skipped))}</span>')
    id_sum = report.get('identity_summary') if isinstance(report.get('identity_summary'), dict) else None
    if id_sum and (id_sum.get('relocated_total') or id_sum.get('ambiguous_count')):
        fp_kb = round(int(id_sum.get('bytes_read') or 0) / 1024.0, 1)
        policy_notes.append(
            f'<strong>逻辑身份与目录迁移（五态中文）：</strong>'
            f'迁移未变 <strong>{id_sum.get("relocated_unchanged_count", 0)}</strong> · '
            f'迁移快检一致 <strong>{id_sum.get("relocated_quick_match_count", 0)}</strong> · '
            f'实质变更 <strong>{id_sum.get("modified_count", 0)}</strong> · '
            f'真正新增 <strong>{id_sum.get("truly_new_count", 0)}</strong> · '
            f'待配对冲突 <strong>{id_sum.get("ambiguous_count", 0)}</strong>'
            f'（懒指纹读取 {fp_kb} KB · 缓存命中 {id_sum.get("cache_hits", 0)} · {id_sum.get("elapsed_ms", 0)} ms；大二进制默认 192KB 抽样）'
        )

    fa = data.get('formal_alignment') if isinstance(data.get('formal_alignment'), dict) else None
    formal_align_html = ''
    if fa and fa.get('status') not in (None, 'NO_FORMAL'):
        fc = fa.get('counts') or {}
        align_rows = []
        for item in [*(fa.get('drifted_items') or []), *(fa.get('missing_in_nl_items') or []), *(fa.get('extra_in_nl_items') or []), *(fa.get('unverified_items') or [])][:80]:
            align_rows.append(
                f'<tr>'
                f'<td><span class="chip">{escape(str(item.get("view") or ""))}</span></td>'
                f'<td class="mono">{escape(str(item.get("path") or ""))}</td>'
                f'<td>{_tag(str(item.get("relation") or ""), "tag-partial")}</td>'
                f'<td class="mono">{escape(str(item.get("effective_version") or "—"))}</td>'
                f'<td class="mono">{escape(str(item.get("formal_version") or "—"))}</td>'
                f'</tr>'
            )
        align_table = (
            '<table><thead><tr><th style="width:96px">View</th><th>相对路径</th><th style="width:140px">对齐关系</th><th style="width:160px">有效版来源</th><th style="width:160px">Formal 来源</th></tr></thead>'
            f'<tbody>{"".join(align_rows)}</tbody></table>'
            if align_rows
            else '<div class="card-b"><span class="sub">当前合成有效版本全部成员与 Formal NL 快照完全一致。</span></div>'
        )
        formal_align_html = (
            f'<div class="card">'
            f'<div class="card-h"><h2>Formal NL 对齐核验（独立于文件质量结论）</h2>'
            f'<div>{_tag(str(fa.get("status_text") or ""), str(fa.get("status_cls") or "tag-inherited"))}</div></div>'
            f'<div class="card-b"><div class="sub num">对照阶段 <strong class="mono">{escape(str(fa.get("nl_version") or ""))}</strong>'
            f'（快照 <span class="mono">{escape(str(fa.get("snapshot_id") or ""))}</span>） · '
            f'一致 <strong>{fc.get("aligned", 0)}</strong> · 漂移 <strong>{fc.get("drifted", 0)}</strong> · '
            f'NL 缺链 <strong>{fc.get("missing_in_nl", 0)}</strong> · NL 多出 <strong>{fc.get("extra_in_nl", 0)}</strong>'
            f'<br>{escape(str(fa.get("note") or ""))}</div></div>'
            f'{align_table}'
            f'</div>'
        )

    root_cause_html = _render_root_cause_card(root_cause_summary)
    doc_digest_html = _render_doc_digest_card(doc_digest)
    trend_src = view_trend if view_trend is not None else data.get('view_trend')
    trend_html = render_view_trend_card_html(trend_src, uid='vt-chk', style_mode='offline') if trend_src else ''
    rules_html = _render_grouped_rules_card(data.get('checks'))
    changes_html = _render_changes_card(data.get('changes'), data.get('partial_comparisons'), report.get('facts_evidence'))
    pvt_html = _render_pvt_card(pvt_inventory)
    delta_badge_cls = 'tag-updated' if delivery_delta.get('mode') == 'INCREMENTAL' else 'tag-accent'
    delta_banner_html = (
        f'<div class="card" style="margin-bottom:16px">'
        f'<div class="card-b" style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">'
        f'<div>{_tag(str(delivery_delta.get("mode_zh") or "版本核查"), delta_badge_cls)} '
        f'<strong style="margin-left:6px">{escape(str(delivery_delta.get("headline") or ""))}</strong></div>'
        f'<span class="sub" style="margin:0">Web 默认承接最新合成有效版本；本离线核查单供设计人员确认接收</span>'
        f'</div></div>'
    )

    macro_html = _render_macro_summary_card(macro_summary, sec_num='03')
    src_ver = str(data.get('source_version') or '').strip()
    change_brief = data.get('change_brief') or build_version_change_brief(
        report,
        file_rows=all_file_rows,
        checks=data.get('checks'),
        source_version=src_ver,
    )
    change_brief_html = _render_version_change_brief_card(change_brief, diff_command=diff_command)
    raw_dir_bar_html = _render_raw_dir_bar(data.get('raw_dir_summary'), diff_command=diff_command, identity_summary=id_sum)
    srs_obj = data.get('single_rev_summary')
    if srs_obj is None:
        from .single_rev_summary import build_single_revision_summary
        srs_obj = build_single_revision_summary(
            report,
            formal_alignment=fa,
            pvt_inventory=pvt_inventory,
            macro_summary=macro_summary,
            raw_dir_summary=data.get('raw_dir_summary'),
            source_version=src_ver,
            diff_command=diff_command,
        )
    summary_deck_html = _render_summary_deck_html(srs_obj)
    unadopted_summary = (srs_obj or {}).get('unadopted_summary') if isinstance(srs_obj, dict) else None
    unadopted_html = (
        render_fragment('fragments/unadopted_files_panel.html', unadopted_summary=unadopted_summary)
        if (isinstance(unadopted_summary, dict) and unadopted_summary.get('total_count'))
        else ''
    )
    disp_ver = str((srs_obj or {}).get('display_version') or src_ver or rev)
    cmp_ref_zh = str((srs_obj or {}).get('compare_ref_zh') or (f'较 {base}' if base else '首版自检'))
    rev_heading = (
        f'<span class="mono">{escape(disp_ver)}</span> <span class="chip">合成有效版本 {escape(rev)}</span>'
        f' <span class="sub" style="font-size:15px;font-weight:400">· {escape(cmp_ref_zh)}</span>'
    )
    jump_items = [
        '<a class="sec-jump-link" href="#sec-change-brief"><span class="sec-jump-num">01</span>本版变化</a>',
    ]
    if unadopted_html:
        u_badge = int(unadopted_summary.get('active_tech_count') or unadopted_summary.get('total_count') or 0)
        jump_items.append(f'<a class="sec-jump-link" href="#sec-unadopted-files"><span class="sec-jump-num">01D</span>未纳入({u_badge})</a>')
    jump_items.append('<a class="sec-jump-link" href="#sec-rules"><span class="sec-jump-num">02</span>规则检查</a>')
    if macro_html:
        jump_items.append('<a class="sec-jump-link" href="#sec-macros"><span class="sec-jump-num">03</span>Macro 速览</a>')
    if pvt_html:
        jump_items.append('<a class="sec-jump-link" href="#sec-pvt"><span class="sec-jump-num">04</span>PVT / RC</a>')
    jump_items.append('<a class="sec-jump-link" href="#sec-files"><span class="sec-jump-num">05</span>文件全表</a>')
    if trend_html:
        jump_items.append('<a class="sec-jump-link" href="#vt-chk-section"><span class="sec-jump-num">06</span>演进趋势</a>')
    jump_bar_html = f'<nav class="sec-jump-bar" aria-label="章节快捷跳转">{"".join(jump_items)}</nav>'

    body_html = f"""  <div class="head">
    <div>
      <div class="eyebrow">AI LIB 离线质量检查报告 · {escape(scope_label)}</div>
      <h1>{rev_heading}</h1>
      <p class="sub num">执行时间 {escape(str(report.get('run_at') or '')[:19].replace('T', ' '))} UTC · 批次号 <span class="mono">{escape(str(report.get('run_id') or ''))}</span> · {escape(str(delivery_delta.get('mode_zh') or '版本核查'))} · 来源文件 <span class="mono">{escape(data['check_name'])}</span></p>
    </div>
    <div>{_tag(quality['text'], quality['cls'])}</div>
  </div>

  {summary_deck_html}
  {raw_dir_bar_html}
  {jump_bar_html}

  {change_brief_html}
  {root_cause_html}
  {unadopted_html}
  {doc_digest_html}

  <div class="card">
    <div class="card-h"><h2><span class="sec-idx">01C</span>View 解析覆盖与检查策略</h2></div>
    <div class="card-b">
      <div class="cov-grid">{''.join(cov_cards) or '<span class="sub">无文件记录</span>'}</div>
      <div class="sub" style="margin-top:12px">{'<br>'.join(policy_notes)}</div>
    </div>
  </div>

  <div id="sec-rules">{rules_html}</div>
  {macro_html}
  {changes_html}
  <div id="sec-pvt">{pvt_html}</div>
  {trend_html}
  {formal_align_html}

  <div class="card" id="sec-files">
    <div class="card-h"><h2><span class="sec-idx">05</span>文件变更与内容比对</h2><span id="f-cnt" class="sub num">展示 {len(file_trs)} / 共 {len(all_file_rows)} 个文件</span></div>
    {files_cap_banner}
    <div class="filter-bar">
      <select id="f-view" onchange="filterFiles()"><option value="">全部 View</option>{view_opts}</select>
      <select id="f-mode" onchange="filterFiles()"><option value="all">全部文件</option><option value="changed">仅来源变动</option><option value="diff">仅内容有变</option></select>
      <input id="f-q" type="search" placeholder="搜索路径或版本…" oninput="filterFiles()">
    </div>
    <table>
      <thead><tr><th style="width:96px">View</th><th>相对路径</th><th style="width:180px">来源变动</th><th style="width:170px">解析状态</th><th style="width:120px">内容比对</th><th style="width:110px;text-align:right">复核复制</th></tr></thead>
      <tbody id="f-body">{''.join(file_trs)}</tbody>
    </table>
  </div>

  <div class="foot">AI LIB 库质量工作台 · 自包含离线 HTML 报告（Web 默认承接最新合成有效版本；本离线核查单供设计人员确认接收，基于已归档 JSON 渲染）</div>"""

    script_html = f"""var _DIFF_CMD={json.dumps(diff_command or 'vimdiff', ensure_ascii=False)};
function _shq(p){{return "'"+String(p||'').replace(/'/g,"'\\\\''")+"'";}}
function copyTxt(btn,txt){{
  if(!txt)return;
  var done=function(){{var o=btn.getAttribute('data-o-lbl')||btn.textContent;btn.setAttribute('data-o-lbl',o);btn.textContent='已复制';btn.classList.add('cp-ok');setTimeout(function(){{btn.textContent=o;btn.classList.remove('cp-ok');}},1100);}};
  if(navigator.clipboard&&navigator.clipboard.writeText){{navigator.clipboard.writeText(txt).then(done).catch(function(){{}});}}
  else{{var i=document.createElement('input');i.value=txt;document.body.appendChild(i);i.select();document.execCommand('copy');document.body.removeChild(i);done();}}
}}
function copyDiff(btn,o,n){{if(o&&n)copyTxt(btn,_DIFF_CMD+' '+_shq(o)+' '+_shq(n));}}
var _vdeckIdx=0;
function vdeckGo(idx){{
  var w=document.getElementById('sec-summary-deck');if(!w)return;
  var cs=w.querySelectorAll('[data-vdeck-card]'),ds=w.querySelectorAll('[data-vdeck-dot]'),n=cs.length;if(!n)return;
  _vdeckIdx=((idx%n)+n)%n;
  for(var i=0;i<n;i++){{
    var d=i-_vdeckIdx,pos=d<-2?-3:(d>2?3:d);
    cs[i].setAttribute('data-pos',String(pos));
    cs[i].tabIndex=(pos===0)?0:-1;
    if(ds[i])ds[i].classList.toggle('is-active',i===_vdeckIdx);
  }}
}}
function vdeckStep(d){{vdeckGo(_vdeckIdx+(d||0));}}
(function(){{
  var w=document.getElementById('sec-summary-deck');if(!w)return;
  var init=parseInt(w.getAttribute('data-vdeck-init')||'0',10);
  if(!isNaN(init))vdeckGo(init);
  w.addEventListener('keydown',function(e){{
    if(e.key==='ArrowLeft'){{e.preventDefault();vdeckStep(-1);}}
    else if(e.key==='ArrowRight'){{e.preventDefault();vdeckStep(1);}}
  }});
}})();
function filterRules(){{
  var st=(document.getElementById('r-status')||{{}}).value||'',q=((document.getElementById('r-q')||{{}}).value||'').trim().toLowerCase(),vis=0,tot=0;
  document.querySelectorAll('#r-groups .rule-group').forEach(function(det){{
    var gVis=0;
    det.querySelectorAll('tbody tr.rule-row').forEach(function(tr){{
      tot++;
      var ok=true;
      if(st && tr.getAttribute('data-status')!==st) ok=false;
      if(ok && q && (tr.getAttribute('data-q')||'').indexOf(q)===-1) ok=false;
      tr.style.display=ok?'':'none';
      if(ok){{vis++;gVis++;}}
    }});
    det.style.display=gVis?'':'none';
    if((st||q) && gVis) det.open=true;
  }});
  var cnt=document.getElementById('r-cnt');
  if(cnt) cnt.textContent=(st||q)?('显示 '+vis+' / '+tot+' 条'):('共 '+tot+' 条');
}}
function filterChanges(){{
  var q=((document.getElementById('c-q')||{{}}).value||'').trim().toLowerCase(),vis=0,tot=0;
  document.querySelectorAll('#c-body tr').forEach(function(tr){{
    tot++;
    var ok=!q || (tr.getAttribute('data-q')||'').indexOf(q)!==-1;
    tr.style.display=ok?'':'none';
    if(ok) vis++;
  }});
  var cnt=document.getElementById('c-cnt');
  if(cnt) cnt.textContent=q?('显示 '+vis+' / '+tot+' 条'):('共 '+tot+' 条差异');
}}
function filterPvt(){{
  var pr=(document.getElementById('p-proc')||{{}}).value||'',vl=(document.getElementById('p-volt')||{{}}).value||'',tp=(document.getElementById('p-temp')||{{}}).value||'',rc=(document.getElementById('p-rc')||{{}}).value||'',cc=(document.getElementById('p-cc')||{{}}).value||'',ts=(document.getElementById('p-tscale')||{{}}).value||'',pa=(document.getElementById('p-pair')||{{}}).value||'',q=((document.getElementById('p-q')||{{}}).value||'').trim().toLowerCase(),vis=0,tot=0;
  document.querySelectorAll('#p-body tr').forEach(function(tr){{
    tot++;
    var ok=true;
    if(pr && tr.getAttribute('data-proc')!==pr) ok=false;
    if(ok && vl && tr.getAttribute('data-volt')!==vl) ok=false;
    if(ok && tp && tr.getAttribute('data-temp')!==tp) ok=false;
    if(ok && rc && (tr.getAttribute('data-rc-base')||tr.getAttribute('data-rc'))!==rc) ok=false;
    if(ok && cc){{ var rcc=tr.getAttribute('data-cc')||''; if(cc==='未标注'){{ if(rcc) ok=false; }} else if(rcc!==cc) ok=false; }}
    if(ok && ts && (tr.getAttribute('data-tscale')||'0')!==ts) ok=false;
    if(ok && pa && tr.getAttribute('data-pair')!==pa) ok=false;
    if(ok && q && (tr.getAttribute('data-q')||'').indexOf(q)===-1) ok=false;
    tr.style.display=ok?'':'none';
    if(ok) vis++;
  }});
  var cnt=document.getElementById('p-cnt');
  if(cnt) cnt.textContent=(pr||vl||tp||rc||cc||ts||pa||q)?('显示 '+vis+' / '+tot+' 个 Corner'):('共 '+tot+' 个 Corner');
}}
function filterFiles(){{
  var v=document.getElementById('f-view').value,m=document.getElementById('f-mode').value,q=(document.getElementById('f-q').value||'').trim().toLowerCase(),vis=0;
  document.querySelectorAll('#f-body tr').forEach(function(tr){{
    var ok=true;
    if(v && tr.getAttribute('data-view')!==v) ok=false;
    var s=tr.getAttribute('data-src'),c=tr.getAttribute('data-content');
    if(m==='changed' && !(s==='NEW'||s==='UPDATED'||s==='REMOVED')) ok=false;
    if(m==='diff' && !(c==='CURRENT_CONTENT_DIFF'||c==='PARTIAL_DIFF')) ok=false;
    if(q && (tr.getAttribute('data-q')||'').indexOf(q)===-1) ok=false;
    tr.style.display=ok?'':'none';
    if(ok) vis++;
  }});
  document.getElementById('f-cnt').textContent='显示 '+vis+' / {len(file_trs)} 个文件';
}}"""
    return render_fragment(
        'offline/page_shell.html',
        title=title,
        body_html=body_html,
        script_html=script_html,
        extra_panels=data.get('extra_panels') or (),
    )


def render_overall_html_report(data: dict) -> str:
    """Render a self-contained offline HTML report from `build_overall_view()` data."""
    vendor = data['vendor']
    library = data['library']
    ip = data.get('business_ip')
    scope_label = f'{vendor} / {library}' + (f' :: {ip}' if ip else '')

    versions_vm = []
    for row in data.get('versions') or []:
        rules_summary = []
        for c in row.get('checks') or []:
            c_res = c.get('result') or c.get('status') or 'INCONCLUSIVE'
            zh, _ = check_status_zh(c_res)
            rules_summary.append(f'{c.get("check_id")}: {c_res}（{zh}）')
        versions_vm.append({
            **row,
            'base_label': f'基线 {row["baseline"]}' if row.get('baseline') else '无基线',
            'run_at_short': str(row.get('run_at') or '')[:19].replace('T', ' '),
            'rules_summary': rules_summary,
        })

    view_trend_html = render_view_trend_card_html(data.get('view_trend'), uid='vt-ov', style_mode='offline') if data.get('view_trend') else ''
    return render_fragment(
        'offline/overall_report.html',
        scope_label=scope_label,
        library=library,
        business_ip=ip,
        overall_name=data['overall_name'],
        accepted_revision=data.get('accepted_revision'),
        totals=data['totals'],
        view_trend_html=view_trend_html,
        versions=versions_vm,
    )


def render_formal_check_html_report(
    data: dict,
    *,
    macro_summary: dict | None = None,
    diff_command: str = 'vimdiff',
    custom_rules: dict | None = None,
) -> str:
    """Render a self-contained offline HTML report from `build_formal_check_view()` data."""
    report = data['report']
    vendor = data['vendor']
    library = data['library']
    nl_ver = report.get('nl_version') or ''
    snap_id = report.get('snapshot_id') or ''
    base_snap = report.get('baseline_snapshot_id')
    quality = data['quality']
    fhealth = data.get('formal_health') or {}
    parse_counts = data.get('parse_counts') or {}
    all_file_rows = list(data.get('file_rows') or ())
    file_rows, files_truncated = _prioritize_file_rows(all_file_rows, _MAX_INLINE_FILE_ROWS)
    summ = report.get('summary') or {}
    parse_cov = data.get('parse_coverage') or {}
    narrative_zh = str(data.get('formal_narrative_zh') or '')
    copyable_brief = str(data.get('copyable_brief') or narrative_zh)
    snap_delta = data.get('snapshot_delta') if isinstance(data.get('snapshot_delta'), dict) else None
    root_cause_html = _render_root_cause_card(
        build_root_cause_summary(data.get('checks'), waivers=data.get('accepted_findings'))
    )
    rules_html = _render_grouped_rules_card(data.get('checks'))
    macro_html = _render_macro_summary_card(macro_summary, sec_num='03')
    pvt_inv = data.get('pvt_inventory') or build_pvt_inventory_for_report(report, custom_rules=custom_rules)
    pvt_html = _render_pvt_card(pvt_inv)

    narrative_card_html = ''
    if narrative_zh:
        narrative_card_html = (
            '<div class="card">'
            '<div class="card-h"><h2><span class="sec-idx">00</span>正式快照核验简报</h2>'
            '<button type="button" class="btn-copy" onclick="(function(b){'
            'var t=b.getAttribute(\'data-brief\')||\'\';'
            'if(navigator.clipboard){navigator.clipboard.writeText(t).then(function(){var o=b.textContent;b.textContent=\'已复制\';setTimeout(function(){b.textContent=o;},1400);});}'
            '})(this)" data-brief="' + escape(copyable_brief, quote=True) + '">复制简报</button></div>'
            '<div class="card-b"><p style="margin:0;line-height:1.65;color:#111827">' + escape(narrative_zh) + '</p></div>'
            '</div>'
        )

    delta_card_html = ''
    if base_snap:
        dc = (snap_delta or {}).get('counts') or {}
        changes_items = list(data.get('changes') or ())
        chg_trs = []
        for ch in changes_items[:80]:
            chg_trs.append(
                f'<tr><td><span class="chip">{escape(str(ch.get("view") or ""))}</span></td>'
                f'<td class="mono">{escape(str(ch.get("object_name") or ch.get("path") or ""))}</td>'
                f'<td>{escape(str(ch.get("attribute") or ""))}</td>'
                f'<td class="mono">{escape(str(ch.get("old_value") or "—"))} → {escape(str(ch.get("new_value") or "—"))}</td></tr>'
            )
        delta_card_html = (
            '<div class="card">'
            f'<div class="card-h"><h2><span class="sec-idx">01B</span>跨快照变更摘要（对比 {escape(str(base_snap))}）</h2>'
            f'<span class="sub num">新合入 {int(dc.get("added", 0))} · 更新 {int(dc.get("updated", 0))} · 移除 {int(dc.get("removed", 0))} · 对象变更 {len(changes_items)}</span></div>'
            + (
                '<table><thead><tr><th style="width:90px">View</th><th>对象 / 文件</th><th style="width:140px">属性</th><th>变化详情</th></tr></thead>'
                f'<tbody>{"".join(chg_trs)}</tbody></table>'
                if chg_trs else '<div class="card-b"><div class="sub">较基线快照未检出已解析视图的对象级实质变更。</div></div>'
            )
            + '</div>'
        )

    file_trs = []
    for r in file_rows:
        nl_disp = r.get('full_nl_path') or r.get('link_path') or '—'
        file_trs.append(
            f'<tr>'
            f'<td><span class="chip">{escape(r["view"])}</span></td>'
            f'<td class="mono">{escape(r["path"])}<div class="sub mono">NL: {escape(nl_disp)}</div></td>'
            f'<td class="mono">{escape(r.get("target_version") or "—")}</td>'
            f'<td>{_parse_status_tag(r["parse_status"])}<div class="sub">{escape(r.get("parse_note") or "")}</div></td>'
            f'</tr>'
        )
    files_cap_banner = (
        f'<div class="cap-banner">共 {len(all_file_rows)} 个成员，当前离线 HTML 展示前 {len(file_rows)} 项；全量清单请见同名 Excel / JSON。</div>'
        if files_truncated else ''
    )

    obs_st = str(fhealth.get('observation_status') or 'NO_OBSERVATION')
    obs_cls = 'tag-failed' if obs_st == 'PARTIAL' else ('tag-new' if obs_st == 'COMPLETE' else 'tag-inherited')
    act_parseable = int(parse_cov.get('active_parseable') or len(all_file_rows))
    parsed_n = int(parse_cov.get('parsed') if 'parsed' in parse_cov else parse_counts.get('PARSED', 0))
    excl_n = int(parse_cov.get('excluded_total') or 0)
    tooling_r = report.get('tooling') if isinstance(report.get('tooling'), dict) else {}
    raw_reuse_r = tooling_r.get('raw_reuse') if isinstance(tooling_r.get('raw_reuse'), dict) else None
    reuse_html_line = ''
    if raw_reuse_r and int(raw_reuse_r.get('reused_check_count') or 0) > 0:
        r_mode_zh = '全集等价直出' if raw_reuse_r.get('mode') == 'EXACT_SET' else '细粒度指纹复用'
        r_srcs = '、'.join(str(x) for x in (raw_reuse_r.get('source_checks') or ()))
        reuse_html_line = (
            f'<br><strong>RAW 检查复用：</strong>{r_mode_zh} {int(raw_reuse_r.get("reused_check_count") or 0)} 条'
            f'（另现算 {int(raw_reuse_r.get("recomputed_check_count") or 0)} 条；来源：<span class="mono">{escape(r_srcs)}</span>）'
        )
    if tooling_r.get('sha256_mode') == 'STAT_TRUSTED':
        reuse_html_line += (
            f'<br><strong>指纹核验模式：</strong>STAT_TRUSTED（{int(tooling_r.get("stat_trusted_files") or 0)} 份按已归档 size+mtime 沿用内容指纹，未重读字节计算 sha256）'
        )
    body_html = f"""  <div class="head">
    <div>
      <div class="eyebrow">AI LIB Formal NL 快照离线体检报告 · {escape(vendor)} / {escape(library)}</div>
      <h1><span class="mono">{escape(nl_ver)}</span> <span class="sub">({escape(f'对比 {base_snap}' if base_snap else '单快照静态体检 · 无跨版 Diff')})</span></h1>
      <p class="sub num">快照 <span class="mono">{escape(snap_id)}</span> · 执行时间 {escape(str(report.get('run_at') or '')[:19].replace('T', ' '))} UTC · 批次号 <span class="mono">{escape(str(report.get('run_id') or ''))}</span></p>
    </div>
    <div>{_tag(quality['text'], quality['cls'])}</div>
  </div>

  {narrative_card_html}

  <div class="kpis num">
    <div class="kpi"><div class="kpi-lbl">L1 链接观察完整度</div><div class="kpi-val">{_tag(obs_st, obs_cls)}</div><div class="kpi-sub">全区异常 {int(fhealth.get('unresolved_count', 0))} · 外部/独立 {int(fhealth.get('nl_only_count', 0))}</div></div>
    <div class="kpi"><div class="kpi-lbl">应解析视图覆盖</div><div class="kpi-val">{parsed_n} / {act_parseable}</div><div class="kpi-sub">失败 {parse_counts.get('FAILED', 0)} · {excl_n} 份非解析/跳过（总 {len(all_file_rows)}）</div></div>
    <div class="kpi"><div class="kpi-lbl">快照内多链冲突</div><div class="kpi-val">{int(fhealth.get('link_conflict_count', 0))}</div><div class="kpi-sub">同逻辑路径冲突数</div></div>
    <div class="kpi"><div class="kpi-lbl">规则检查结论</div><div class="kpi-val">{summ.get('failed_checks', 0)} 失败 · {summ.get('inconclusive_checks', 0)} 无法判定</div><div class="kpi-sub">共 {len(data.get('checks') or [])} 条规则结论</div></div>
  </div>

  {root_cause_html}
  {delta_card_html}

  <div class="card">
    <div class="card-h"><h2>健康度与边界声明</h2></div>
    <div class="card-b">
      <div class="sub"><strong>Formal 健康度：</strong>{escape(str(fhealth.get('note') or ''))}<br>
      <strong>检查范围：</strong>{escape(str(report.get('note') or ''))}{reuse_html_line}</div>
    </div>
  </div>

  {rules_html}
  {macro_html}
  {pvt_html}

  <div class="card">
    <div class="card-h"><h2><span class="sec-idx">05</span>Formal NL 快照成员清单</h2><span class="sub num">展示 {len(file_trs)} / 共 {len(all_file_rows)} 个文件</span></div>
    {files_cap_banner}
    <table>
      <thead><tr><th style="width:96px">View</th><th>RAW 相对路径 / NL 软链路径</th><th style="width:180px">指向 RAW 版本</th><th style="width:220px">解析状态</th></tr></thead>
      <tbody>{''.join(file_trs)}</tbody>
    </table>
  </div>

  <div class="foot">AI LIB 库质量工作台 · Formal NL 离线体检报告（独立于合成有效版本与人工采纳）</div>"""

    script_html = f"""var _DIFF_CMD={json.dumps(diff_command or 'vimdiff', ensure_ascii=False)};
function _shq(p){{return "'"+String(p||'').replace(/'/g,"'\\\\''")+"'";}}
function copyTxt(btn,txt){{
  if(!txt)return;
  var done=function(){{var o=btn.getAttribute('data-o-lbl')||btn.textContent;btn.setAttribute('data-o-lbl',o);btn.textContent='已复制';btn.classList.add('cp-ok');setTimeout(function(){{btn.textContent=o;btn.classList.remove('cp-ok');}},1100);}};
  if(navigator.clipboard&&navigator.clipboard.writeText){{navigator.clipboard.writeText(txt).then(done).catch(function(){{}});}}
  else{{var i=document.createElement('input');i.value=txt;document.body.appendChild(i);i.select();document.execCommand('copy');document.body.removeChild(i);done();}}
}}
function copyDiff(btn,o,n){{if(o&&n)copyTxt(btn,_DIFF_CMD+' '+_shq(o)+' '+_shq(n));}}
var _sdeckIdx=0;
function sdeckGo(idx){{
  var w=document.getElementById('sec-summary-deck');if(!w)return;
  var cs=w.querySelectorAll('[data-sdeck-card]'),ts=w.querySelectorAll('[data-sdeck-idx]'),n=cs.length;if(!n)return;
  _sdeckIdx=((idx%n)+n)%n;
  for(var i=0;i<n;i++){{cs[i].classList.toggle('is-active',i===_sdeckIdx);if(ts[i])ts[i].classList.toggle('is-active',i===_sdeckIdx);}}
  var p=document.getElementById('sdeck-pos');if(p)p.textContent=(_sdeckIdx+1)+' / '+n;
}}
function sdeckStep(d){{sdeckGo(_sdeckIdx+(d||0));}}
function filterRules(){{
  var st=(document.getElementById('r-status')||{{}}).value||'',q=((document.getElementById('r-q')||{{}}).value||'').trim().toLowerCase(),vis=0,tot=0;
  document.querySelectorAll('#r-groups .rule-group').forEach(function(det){{
    var gVis=0;
    det.querySelectorAll('tbody tr.rule-row').forEach(function(tr){{
      tot++;
      var ok=true;
      if(st && tr.getAttribute('data-status')!==st) ok=false;
      if(ok && q && (tr.getAttribute('data-q')||'').indexOf(q)===-1) ok=false;
      tr.style.display=ok?'':'none';
      if(ok){{vis++;gVis++;}}
    }});
    det.style.display=gVis?'':'none';
    if((st||q) && gVis) det.open=true;
  }});
  var cnt=document.getElementById('r-cnt');
  if(cnt) cnt.textContent=(st||q)?('显示 '+vis+' / '+tot+' 条'):('共 '+tot+' 条');
}}
function filterPvt(){{
  var pr=(document.getElementById('p-proc')||{{}}).value||'',vl=(document.getElementById('p-volt')||{{}}).value||'',tp=(document.getElementById('p-temp')||{{}}).value||'',rc=(document.getElementById('p-rc')||{{}}).value||'',cc=(document.getElementById('p-cc')||{{}}).value||'',ts=(document.getElementById('p-tscale')||{{}}).value||'',pa=(document.getElementById('p-pair')||{{}}).value||'',q=((document.getElementById('p-q')||{{}}).value||'').trim().toLowerCase(),vis=0,tot=0;
  document.querySelectorAll('#p-body tr').forEach(function(tr){{
    tot++;
    var ok=true;
    if(pr && tr.getAttribute('data-proc')!==pr) ok=false;
    if(ok && vl && tr.getAttribute('data-volt')!==vl) ok=false;
    if(ok && tp && tr.getAttribute('data-temp')!==tp) ok=false;
    if(ok && rc && (tr.getAttribute('data-rc-base')||tr.getAttribute('data-rc'))!==rc) ok=false;
    if(ok && cc){{ var rcc=tr.getAttribute('data-cc')||''; if(cc==='未标注'){{ if(rcc) ok=false; }} else if(rcc!==cc) ok=false; }}
    if(ok && ts && (tr.getAttribute('data-tscale')||'0')!==ts) ok=false;
    if(ok && pa && tr.getAttribute('data-pair')!==pa) ok=false;
    if(ok && q && (tr.getAttribute('data-q')||'').indexOf(q)===-1) ok=false;
    tr.style.display=ok?'':'none';
    if(ok) vis++;
  }});
  var cnt=document.getElementById('p-cnt');
  if(cnt) cnt.textContent=(pr||vl||tp||rc||cc||ts||pa||q)?('显示 '+vis+' / '+tot+' 个 Corner'):('共 '+tot+' 个 Corner');
}}"""
    return render_fragment(
        'offline/page_shell.html',
        title=f'Formal NL 质量体检报告 · {library} · {nl_ver}',
        body_html=body_html,
        script_html=script_html,
        extra_panels=data.get('extra_panels') or (),
    )
