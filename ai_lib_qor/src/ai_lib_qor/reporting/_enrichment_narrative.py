"""Chinese version & Formal NL review narrative builders."""
from __future__ import annotations

from ._enrichment_stats import (
    _VIEW_SHORT_EXT,
    compute_parse_coverage_stats,
    compute_substantive_change_stats,
    summarize_blocker_lines,
)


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
        s3 = f'{cov_txt}；建议暂不签核，通知 Vendor {act_str}后重检。'
    elif unw_inc > 0:
        s3 = f'{cov_txt}；请先确认无法判定项及覆盖边界后再决定是否签核。'
    elif is_accepted:
        s3 = f'{cov_txt}；当前版本已完成人工签核放行。'
    else:
        s3 = f'{cov_txt}；确认未解析视图无异议后可推进人工签核。'

    narrative = f'{s1}{s2}{s3}'

    # Full copy-ready brief (non-truncated, ready for DingTalk / WeCom / Email / Jira)
    scope_hdr = f'{vendor} / {library}' + (f' :: {business_ip}' if business_ip else '')
    acc_lbl = '已签核' if is_accepted else '待签核'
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
