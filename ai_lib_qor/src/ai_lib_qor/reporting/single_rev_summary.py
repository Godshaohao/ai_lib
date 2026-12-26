"""Unified single-revision decision summary ReadModel shared by Web, Offline HTML, Excel, and Agent.

Design invariants:
- Strict single-revision scope: counts ONLY members of target `revision` (plus baseline removals), never
  leaking unrelated historical RAW files or future revisions (`> revision`).
- Single source of truth for Chinese 5-state identity labels, verdict, sampling boundary, Formal alignment,
  and up-to-revision evolution (`rev_0001 .. revision`).
- Pure read-only over saved `work/` artifacts; zero RAW/Formal disk scanning.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
import re
from typing import Any

from ai_lib_qor.application.formal_comparison import compare_formal_member, latest_formal_snapshot
from ai_lib_qor.application.path_query import find_latest_check
from ai_lib_qor.checks.path_plugins import evaluate_check_verdict
from ai_lib_qor.sources.layout import library_folder
from ai_lib_qor.versions.store import read_json_readonly

from ._report_enrichment import (
    build_version_narrative_zh,
    compute_parse_coverage_stats,
    compute_substantive_change_stats,
    summarize_blocker_lines,
)

_WM_RE = re.compile(r'watermark=(\[[^\]]*\])')

IDENTITY_STATE_ZH: dict[str, str] = {
    'INITIAL': '首版纳入',
    'UNCHANGED': '未变化',
    'QUICK_MATCH': '快检一致',
    'RELOCATED_UNCHANGED': '迁移未变',
    'RELOCATED_QUICK_MATCH': '迁移快检一致',
    'MODIFIED': '实质变更',
    'TRULY_NEW': '真正新增',
    'UNPAIRED_AMBIGUOUS': '待配对冲突',
}

IDENTITY_STATE_TONE: dict[str, str] = {
    'INITIAL': 'info',
    'UNCHANGED': 'muted',
    'QUICK_MATCH': 'info',
    'RELOCATED_UNCHANGED': 'ok',
    'RELOCATED_QUICK_MATCH': 'info',
    'MODIFIED': 'warn',
    'TRULY_NEW': 'info',
    'UNPAIRED_AMBIGUOUS': 'fail',
}

IDENTITY_STATE_DESC_ZH: dict[str, str] = {
    'INITIAL': '无对比基线，首版建立纳入',
    'UNCHANGED': '同路径且来源/内容一致',
    'QUICK_MATCH': '同路径，首中尾 192KB 采样一致（未全量哈希）',
    'RELOCATED_UNCHANGED': '换目录搬家，内容完全一致',
    'RELOCATED_QUICK_MATCH': '换目录搬家，首中尾 192KB 采样一致（未全量哈希）',
    'MODIFIED': '文件内容或对象/接口确有变化',
    'TRULY_NEW': '相对基线真正新增的逻辑文件',
    'UNPAIRED_AMBIGUOUS': '多候选逻辑键冲突，待人工核对配对',
}


def identity_state_label(code: str | None) -> str:
    """Return canonical Chinese display label for an identity_state code."""
    if not code:
        return ''
    return IDENTITY_STATE_ZH.get(str(code).upper(), str(code))


def identity_state_tone(code: str | None) -> str:
    if not code:
        return 'muted'
    return IDENTITY_STATE_TONE.get(str(code).upper(), 'muted')


def format_identity_summary_zh(id_sum: dict | None) -> str:
    """Render concise Chinese summary of identity states (strictly Chinese labels, zero English enum leakage)."""
    if not isinstance(id_sum, dict):
        return ''
    init_n = int(id_sum.get('initial_count') or 0)
    unch_n = int(id_sum.get('unchanged_count') or 0) + int(id_sum.get('quick_match_count') or 0)
    rel_u = int(id_sum.get('relocated_unchanged_count') or 0)
    rel_q = int(id_sum.get('relocated_quick_match_count') or 0)
    mod_n = int(id_sum.get('modified_count') or 0)
    new_n = int(id_sum.get('truly_new_count') or 0)
    amb_n = int(id_sum.get('ambiguous_count') or 0)
    inh_n = int(id_sum.get('inherited_count') or 0)
    drop_n = int(id_sum.get('this_drop_count') or 0)
    deliv_unch = int(id_sum.get('delivered_unchanged_count') or 0)
    if init_n > 0 and not (unch_n or rel_u or rel_q or mod_n or new_n or amb_n):
        return f'首版全量纳入 {init_n}'
    if rel_u or rel_q:
        parts = [
            f'迁移未变 {rel_u}',
            f'迁移快检一致 {rel_q}',
            f'实质变更 {mod_n}',
            f'真正新增 {new_n}',
            f'待配对冲突 {amb_n}',
        ]
        if inh_n > 0:
            parts.append(f'沿用上版 {inh_n}')
        return ' · '.join(parts)
    if inh_n > 0:
        inner = []
        if mod_n:
            inner.append(f'实质变更 {mod_n}')
        if new_n:
            inner.append(f'新增 {new_n}')
        if deliv_unch:
            inner.append(f'内容未变 {deliv_unch}')
        if amb_n:
            inner.append(f'待配对冲突 {amb_n}')
        inner_txt = f'（{" · ".join(inner)}）' if inner else ''
        return f'本版实到 {drop_n}{inner_txt} · 沿用上版 {inh_n}'
    parts = []
    if unch_n:
        parts.append(f'未变化 {unch_n}')
    parts.append(f'实质变更 {mod_n}')
    parts.append(f'真正新增 {new_n}')
    if amb_n:
        parts.append(f'待配对冲突 {amb_n}')
    return ' · '.join(parts)


def _read_effective_origin_map(work, vendor: str, library: str, business_ip: str | None = None) -> dict[str, dict]:
    """Read-only lookup of how each synthetic effective revision was created (from log/effective_operations.tsv)."""
    if work is None:
        return {}
    try:
        folder = library_folder(work, vendor, library)
    except (ValueError, TypeError):
        return {}
    fname = f'effective_operations__{business_ip}.tsv' if business_ip else 'effective_operations.tsv'
    tsv = folder / 'log' / fname
    if tsv.is_symlink() or not tsv.is_file():
        return {}
    out: dict[str, dict] = {}
    try:
        with tsv.open('r', encoding='utf-8', newline='') as fh:
            reader = csv.DictReader(fh, delimiter='\t')
            for row in reader:
                st_val = str(row.get('status') or row.get('result') or '').strip().upper()
                if st_val not in ('PUBLISHED', 'PUBLISHED_INDEX_STALE', 'RECOVERED', 'APPLIED', 'INITIALIZED', 'SUCCEEDED', 'OK'):
                    continue
                after_rev = str(row.get('revision') or row.get('after_revision') or '').strip()
                if not after_rev:
                    continue
                note = str(row.get('detail') or row.get('note') or '')
                wm: list[str] = []
                m = _WM_RE.search(note)
                if m:
                    try:
                        parsed_wm = json.loads(m.group(1))
                        if isinstance(parsed_wm, list):
                            wm = [str(x) for x in parsed_wm if x]
                    except ValueError:
                        pass
                out[after_rev] = {
                    'action': str(row.get('action') or '').strip().upper(),
                    'before': str(row.get('parent') or row.get('before_revision') or '').strip(),
                    'watermark': wm,
                    'note': note,
                }
    except OSError:
        return {}
    return out


def _format_rev_display_identity(
    rev: str,
    latest_src: str,
    op_meta: dict | None,
    *,
    is_first: bool,
    this_drop_count: int,
    inherited_count: int,
    relocated_total: int,
    modified_count: int,
) -> tuple[str, str, str]:
    """Derive `(display_version, origin_kind, drop_kind_zh)` without guessing over folded/restored revisions."""
    action = (op_meta or {}).get('action') or ''
    wm = (op_meta or {}).get('watermark') or []
    base_ver = latest_src or rev
    if action == 'INITIALIZE_DELIVERY' and len(wm) >= 2:
        return f'{wm[0]} ～ {wm[-1]}', 'FOLDED', f'{len(wm)} 版折叠基线'
    if action in ('INITIALIZE', 'INITIALIZE_FORMAL'):
        lbl = f'Formal 基线 ({base_ver})' if latest_src else 'Formal 基线'
        return lbl, 'FORMAL_INIT', 'Formal 基线'
    if action == 'RESTORE' or action.startswith('RESTORE:'):
        return f'{base_ver}（回滚）', 'RESTORE', '历史回滚'
    if action == 'UPDATE':
        return f'{base_ver}（人工调整）', 'MANUAL_UPDATE', '人工调整'

    if is_first:
        drop_kind = '首版全量'
    elif relocated_total > 0 and modified_count == 0 and inherited_count == 0:
        drop_kind = '重打包搬家'
    elif inherited_count > 0 and this_drop_count > 0:
        drop_kind = '增量补丁'
    elif inherited_count > 0 and this_drop_count == 0:
        drop_kind = '无新增沿用'
    else:
        drop_kind = '全量更新'
    return base_ver, 'DELIVERY', drop_kind


def _build_revision_card_payload(
    *,
    vendor: str = '',
    library: str = '',
    business_ip: str | None = None,
    rev: str,
    prev_rev_id: str = '',
    prev_rev_display: str,
    ref_label_by_rev: dict[str, str] | None = None,
    source_version: str,
    display_version: str,
    origin_kind: str,
    drop_kind_zh: str,
    is_current: bool,
    is_accepted: bool,
    check_name: str | None,
    doc: dict | None,
    mem_cnt: int,
    idx_this_drop: int,
    idx_inherited: int,
    idx_added: int,
    idx_updated: int,
    waivers: list[dict] | None = None,
    formal_status_zh: str = '',
    formal_nl_version: str = '',
    target_raw_dir: str = '',
) -> dict[str, Any]:
    """Build one unified version card combining Layer 1 (Delivery Delta) and Layer 2 (Composed Effective Check)."""
    if isinstance(doc, dict):
        vd = evaluate_check_verdict(doc)
        sm = doc.get('summary') or {}
        v_code = vd['code']
        v_text = vd['text']
        checks_list = doc.get('checks') or ()
        pc = sum(1 for c in checks_list if isinstance(c, dict) and c.get('result') == 'PASS')
        files_list = list(doc.get('files') or ())
        total_f = len(files_list) or mem_cnt

        parse_st = compute_parse_coverage_stats(doc)
        chg_st = compute_substantive_change_stats(doc)

        id_sum = doc.get('identity_summary') if isinstance(doc.get('identity_summary'), dict) else None
        reloc_n = int((id_sum or {}).get('relocated_total') or 0)
        amb_n = int((id_sum or {}).get('ambiguous_count') or 0)
        mod_n = int((id_sum or {}).get('modified_count') or 0)
        new_n = int((id_sum or {}).get('truly_new_count') or 0)

        # Delivery-origin counts: prefer saved delivery_origin on files, fall back to index delta
        has_origins = any(isinstance(f, dict) and f.get('delivery_origin') for f in files_list)
        drop_view_counts: dict[str, int] = {}
        if has_origins:
            this_drop_n = sum(1 for f in files_list if isinstance(f, dict) and f.get('delivery_origin') != 'INHERITED')
            inherited_n = sum(1 for f in files_list if isinstance(f, dict) and f.get('delivery_origin') == 'INHERITED')
            drop_added = sum(1 for f in files_list if isinstance(f, dict) and f.get('delivery_origin') == 'DELIVERED_NEW')
            drop_updated = sum(1 for f in files_list if isinstance(f, dict) and f.get('delivery_origin') == 'DELIVERED_UPDATED')
            this_drop_paths = {str(f.get('path') or '') for f in files_list if isinstance(f, dict) and f.get('delivery_origin') != 'INHERITED' and f.get('path')}
            for f in files_list:
                if isinstance(f, dict) and f.get('delivery_origin') != 'INHERITED':
                    vw = str(f.get('view') or 'OTHER').upper()
                    drop_view_counts[vw] = drop_view_counts.get(vw, 0) + 1
        else:
            this_drop_n = idx_this_drop if (idx_this_drop or idx_inherited) else total_f
            inherited_n = idx_inherited if (idx_this_drop or idx_inherited) else 0
            drop_added = idx_added
            drop_updated = idx_updated
            this_drop_paths = {
                str(f.get('path') or '') for f in files_list
                if isinstance(f, dict) and source_version and str(f.get('version') or '') == source_version and f.get('path')
            } or None
            for f in files_list:
                if isinstance(f, dict) and (not source_version or str(f.get('version') or '') == source_version):
                    vw = str(f.get('view') or 'OTHER').upper()
                    drop_view_counts[vw] = drop_view_counts.get(vw, 0) + 1

        blk = summarize_blocker_lines(
            doc,
            this_drop_paths=this_drop_paths,
            this_drop_ver=source_version,
            waivers=waivers,
            max_lines=2,
        )
        fc_rc = blk['unwaived_fail_root_causes']
        fc_waived = blk['waived_fail_root_causes']
        ic_rc = blk['unwaived_inc_root_causes']
        fc_raw = blk['raw_fail_checks']
        ic_raw = blk['raw_inc_checks']

        if fc_rc > 0 or parse_st['failed'] > 0:
            tone = 'fail'
            decision_badge = f'质检失败 · {fc_rc} 类阻塞' if fc_rc else f'质检失败 · {parse_st["failed"]} 解析失败'
        elif v_code == 'FAIL' and fc_waived > 0:
            tone = 'warn'
            decision_badge = f'已豁免 {fc_waived} 类 · 待确认'
        elif v_code == 'FAIL':
            tone = 'fail'
            decision_badge = f'质检失败 · {fc_raw} 项失败'
        elif v_code == 'SCOPE_PASS' and is_accepted:
            tone = 'ok'
            decision_badge = '范围通过 · 已签核'
        elif v_code == 'SCOPE_PASS':
            tone = 'ok'
            decision_badge = '范围通过 · 可签核'
        else:
            tone = 'warn'
            decision_badge = f'无法判定 · {ic_rc or ic_raw} 项待复核' if (ic_rc or ic_raw) else '部分覆盖 / 无法判定'

        # Reconcile drop_kind_zh with actual drop vs inherited counts when normal delivery
        if origin_kind == 'DELIVERY':
            if not prev_rev_display:
                drop_kind_zh = '首版全量'
            elif reloc_n > 0 and mod_n == 0 and inherited_n == 0:
                drop_kind_zh = '重打包搬家'
            elif inherited_n > 0 and this_drop_n > 0:
                drop_kind_zh = '增量补丁'
            elif inherited_n > 0 and this_drop_n == 0:
                drop_kind_zh = '沿用未增'
            else:
                drop_kind_zh = '全量更新'

        # Concise Layer-1 delivery delta text
        if not prev_rev_display:
            delivery_delta_zh = f'首版全量 {total_f} 份'
        elif reloc_n > 0 and inherited_n == 0:
            delivery_delta_zh = f'实到 {this_drop_n} 份（搬家 {reloc_n} · 实质变更 {mod_n}）'
        elif inherited_n > 0:
            bits = []
            if drop_updated:
                bits.append(f'更新 {drop_updated}')
            if drop_added:
                bits.append(f'新增 {drop_added}')
            if not bits and this_drop_n:
                bits.append(f'变动 {this_drop_n}')
            delivery_delta_zh = f'实到 {this_drop_n} 份' + (f'（{" · ".join(bits)}）' if bits else '')
        else:
            bits = []
            if drop_updated:
                bits.append(f'更新 {drop_updated}')
            if drop_added:
                bits.append(f'新增 {drop_added}')
            delivery_delta_zh = f'全量实到 {this_drop_n} 份' + (f'（{" · ".join(bits)}）' if bits else '')

        # Layer-1 concise engineering change line
        if chg_st['change_summary_zh']:
            change_line = chg_st['change_summary_zh']
            change_sub = chg_st['change_detail_zh'] or f"{chg_st['substantive_diff_files']} 文件 · {chg_st['substantive_object_changes']} 处变化"
        elif reloc_n > 0 and mod_n == 0:
            change_line = '目录搬家 · 零实质内容变化'
            change_sub = f'迁移未变/快检一致 {reloc_n} 份'
        elif not prev_rev_display:
            change_line = '首版基线建立'
            change_sub = f'已解析 {parse_st["parsed"]} 份核心视图'
        elif mod_n > 0:
            change_line = f'{mod_n} 份文件字节变动'
            change_sub = '文本接口未见差异（或为二进制更新）'
        else:
            change_line = '接口/物理无实质变化'
            change_sub = '已比对视图内容一致'

        def _disambiguate_ref(ref_rev: str, ref_disp: str) -> str:
            lbl = (ref_label_by_rev or {}).get(ref_rev) or ref_disp or ref_rev
            if lbl == display_version and ref_rev and ref_rev != lbl:
                return f'{ref_rev}({lbl})'
            return lbl

        base_raw = doc.get('baseline')
        if not base_raw:
            compare_ref_zh = '首版自检'
            base_disp = '首版自检'
        elif base_raw == '__prev_file__':
            if prev_rev_display or prev_rev_id:
                compare_ref_zh = f'较 {_disambiguate_ref(prev_rev_id, prev_rev_display)}'
            else:
                compare_ref_zh = '按文件上一交付'
            base_disp = '按文件上一交付'
        else:
            base_s = str(base_raw)
            if ref_label_by_rev and base_s in ref_label_by_rev:
                compare_ref_zh = f'较 {_disambiguate_ref(base_s, ref_label_by_rev[base_s])}'
            elif base_s == prev_rev_id:
                compare_ref_zh = f'较 {_disambiguate_ref(prev_rev_id, prev_rev_display)}'
            else:
                compare_ref_zh = f'较 {base_s}'
            base_disp = base_s

        # Headline falls back cleanly when no blocker lines exist
        if blk['blocker_lines']:
            headline = blk['blocker_lines'][0]['text']
        elif v_code == 'SCOPE_PASS' and is_accepted:
            headline = f'合成有效版本已覆盖范围全通过（{pc} 项），已完成人工签核放行。'
        elif v_code == 'SCOPE_PASS':
            headline = f'合成有效版本已覆盖范围全通过（{pc} 项），无阻塞问题，可推进签核。'
        else:
            headline = f'通过 {pc} 项，另有 {ic_rc or ic_raw} 项无法判定，请确认覆盖边界。'

        narrative_zh, brief_copy_text = build_version_narrative_zh(
            vendor=vendor or str(doc.get('vendor') or ''),
            library=library or str(doc.get('library') or ''),
            business_ip=business_ip if business_ip is not None else doc.get('business_ip'),
            display_version=display_version,
            revision=rev,
            drop_kind_zh=drop_kind_zh,
            compare_ref_zh=compare_ref_zh,
            is_accepted=is_accepted,
            verdict_code=v_code,
            pass_checks=pc,
            this_drop_count=this_drop_n,
            inherited_count=inherited_n,
            member_count=total_f,
            drop_view_counts=drop_view_counts,
            relocated_total=reloc_n,
            modified_count=mod_n,
            chg_st=chg_st,
            parse_st=parse_st,
            blk_st=blk,
            formal_status_zh=formal_status_zh,
            formal_nl_version=formal_nl_version,
            target_raw_dir=target_raw_dir,
        )

        id_zh = format_identity_summary_zh(id_sum) if id_sum else (
            f'本版实到 {this_drop_n} 份 · 沿用上版 {inherited_n} 份' if inherited_n else f'合成全集 {total_f} 份'
        )
        run_at = str(doc.get('run_at') or '')[:16].replace('T', ' ')
        return {
            'revision': rev,
            'source_version': source_version or '—',
            'display_version': display_version,
            'origin_kind': origin_kind,
            'drop_kind_zh': drop_kind_zh,
            'compare_ref_zh': compare_ref_zh,
            'snapshot_label': f'合成有效版本 {rev}',
            'is_current': is_current,
            'is_accepted': is_accepted,
            'check_name': check_name,
            'baseline_display': base_disp,
            'run_at': run_at,
            'member_count': total_f,
            'this_drop_count': this_drop_n,
            'inherited_count': inherited_n,
            'drop_added_count': drop_added,
            'drop_updated_count': drop_updated,
            'delivery_delta_zh': delivery_delta_zh,
            'change_summary_zh': change_line,
            'change_detail_zh': change_sub,
            'change_prose_zh': chg_st.get('change_prose_zh') or '',
            'parsed_files': parse_st['parsed'],
            'failed_files': parse_st['failed'],
            'active_parseable': parse_st['active_parseable'],
            'active_parse_pct': parse_st['active_parse_pct'],
            'excluded_total': parse_st['excluded_total'],
            'excluded_breakdown_zh': parse_st['excluded_breakdown_zh'],
            'verdict_code': v_code,
            'verdict_text': v_text,
            'decision_badge_zh': decision_badge,
            'tone': tone,
            'headline': headline,
            'narrative_zh': narrative_zh,
            'brief_copy_text': brief_copy_text,
            'blocker_lines': blk['blocker_lines'],
            'all_blocker_lines': blk['all_blocker_lines'],
            'fail_root_causes': fc_rc,
            'waived_fail_root_causes': fc_waived,
            'inc_root_causes': ic_rc,
            'fail_checks': fc_raw,
            'inc_checks': ic_raw,
            'pass_checks': pc,
            'diff_files': chg_st['substantive_diff_files'],
            'obj_changes': chg_st['substantive_object_changes'],
            'relocated_total': reloc_n,
            'ambiguous_count': amb_n,
            'formal_status_zh': formal_status_zh,
            'formal_nl_version': formal_nl_version,
            'identity_summary_zh': id_zh,
        }

    # Unchecked version card
    delivery_delta_zh = (
        f'实到 {idx_this_drop} 份（沿用 {idx_inherited}）'
        if idx_inherited > 0 else f'合成全集 {mem_cnt} 份'
    )
    unchk_narr = (
        f'本版（{display_version}）实到 {idx_this_drop} 份、沿用 {idx_inherited} 份，共组成 {mem_cnt} 份合成有效版本（{rev}）。'
        f'当前尚未执行质量检查，暂无法判断跨视图一致性与放行结论，可前往库页一键运行检查。'
        if idx_inherited > 0 else
        f'本版（{display_version}）共 {mem_cnt} 份文件（合成有效版本 {rev}），当前尚未执行质量检查，可前往库页触发检查。'
    )
    unchk_ref = (
        f'{prev_rev_id}({prev_rev_display})'
        if (prev_rev_display and prev_rev_display == display_version and prev_rev_id)
        else ((ref_label_by_rev or {}).get(prev_rev_id) or prev_rev_display)
    )
    return {
        'revision': rev,
        'source_version': source_version or '—',
        'display_version': display_version,
        'origin_kind': origin_kind,
        'drop_kind_zh': drop_kind_zh,
        'compare_ref_zh': f'较 {unchk_ref}' if unchk_ref else '首版交付',
        'snapshot_label': f'合成有效版本 {rev}',
        'is_current': is_current,
        'is_accepted': is_accepted,
        'check_name': None,
        'baseline_display': '尚未检查',
        'run_at': '',
        'member_count': mem_cnt,
        'this_drop_count': idx_this_drop,
        'inherited_count': idx_inherited,
        'drop_added_count': idx_added,
        'drop_updated_count': idx_updated,
        'delivery_delta_zh': delivery_delta_zh,
        'change_summary_zh': '待运行检查',
        'change_detail_zh': f'合成全集 {mem_cnt} 份文件',
        'change_prose_zh': '',
        'parsed_files': 0,
        'failed_files': 0,
        'active_parseable': 0,
        'active_parse_pct': None,
        'excluded_total': 0,
        'excluded_breakdown_zh': '',
        'verdict_code': 'NOT_CHECKED',
        'verdict_text': '尚未检查',
        'decision_badge_zh': '尚未检查',
        'tone': 'muted',
        'headline': unchk_narr,
        'narrative_zh': unchk_narr,
        'brief_copy_text': f'【AI LIB 版本状态】{display_version}（合成有效版本 {rev}）：{unchk_narr}',
        'blocker_lines': [],
        'all_blocker_lines': [],
        'fail_root_causes': 0,
        'waived_fail_root_causes': 0,
        'inc_root_causes': 0,
        'fail_checks': 0,
        'inc_checks': 0,
        'pass_checks': 0,
        'diff_files': 0,
        'obj_changes': 0,
        'relocated_total': 0,
        'ambiguous_count': 0,
        'formal_status_zh': '',
        'formal_nl_version': '',
        'identity_summary_zh': f'合成有效版本共 {mem_cnt} 份 · 尚未执行检查',
    }


def build_up_to_revision_history(
    work,
    vendor: str,
    library: str,
    index: dict | None,
    revision: str,
    *,
    business_ip: str | None = None,
    acceptance: dict | None = None,
    current_report: dict | None = None,
    current_check_name: str | None = None,
    include_future: bool = False,
    max_revs: int = 12,
    waivers: list[dict] | None = None,
    formal_status_zh: str = '',
    formal_nl_version: str = '',
    target_raw_dir: str = '',
) -> list[dict[str, Any]]:
    """Build per-version summary cards (hero = delivery version, composed snapshot = 合成有效版本 rev_XXXX)."""
    if not isinstance(index, dict):
        return []
    if waivers is None and work is not None:
        try:
            from ai_lib_qor.application.path_config import effective_accepted_findings
            waivers = effective_accepted_findings(work, vendor, library)
        except (OSError, ValueError, TypeError, KeyError):
            waivers = None
    revs_all = list(index.get('revisions') or [])
    if revision not in revs_all:
        return []
    cur_pos = revs_all.index(revision)
    if include_future:
        scoped_revs = list(revs_all)
        if max_revs > 0 and len(scoped_revs) > max_revs:
            half = max_revs // 2
            start = max(0, min(cur_pos - half, len(scoped_revs) - max_revs))
            scoped_revs = scoped_revs[start:start + max_revs]
    else:
        scoped_revs = revs_all[:cur_pos + 1]
        if max_revs > 0 and len(scoped_revs) > max_revs:
            scoped_revs = scoped_revs[-max_revs:]

    deliv_order = {
        (d.get('version') if isinstance(d, dict) else d): i
        for i, d in enumerate(index.get('deliveries') or ())
    }
    rev_members: dict[str, dict[tuple[str, str], tuple[str, str]]] = {r: {} for r in revs_all}
    rev_latest_src: dict[str, tuple[int, str]] = {}
    revs_set = set(revs_all)
    for view, group in (index.get('views') or {}).items():
        for path, hist in group.items():
            canon = str(hist.get('canonical_path') or path)
            for eff in hist.get('effective') or ():
                r = eff.get('revision')
                if r not in revs_set:
                    continue
                sv = str(eff.get('version') or '')
                rev_members[r][(view, path)] = (sv, canon)
                ord_i = deliv_order.get(sv, -1)
                prev_best = rev_latest_src.get(r)
                if prev_best is None or ord_i >= prev_best[0]:
                    rev_latest_src[r] = (ord_i, sv)

    origin_map = _read_effective_origin_map(work, vendor, library, business_ip=business_ip)
    acc_rev = acceptance.get('accepted_revision') if isinstance(acceptance, dict) else None

    # Pre-compute display version for every revision so `compare_ref_zh` uses human version names
    display_by_rev: dict[str, tuple[str, str, str]] = {}
    for idx_i, r in enumerate(revs_all):
        cur_m = rev_members.get(r) or {}
        prev_m = rev_members.get(revs_all[idx_i - 1]) if idx_i > 0 else None
        inh = 0
        if prev_m is not None:
            inh = sum(1 for k, (sv, _) in cur_m.items() if prev_m.get(k, (None, None))[0] == sv)
        drop_n = len(cur_m) - inh
        latest_sv = (rev_latest_src.get(r) or (-1, ''))[1]
        display_by_rev[r] = _format_rev_display_identity(
            r, latest_sv, origin_map.get(r),
            is_first=(idx_i == 0),
            this_drop_count=drop_n,
            inherited_count=inh,
            relocated_total=0,
            modified_count=0,
        )

    # Pre-compute disambiguated labels BEFORE building cards so `compare_ref_zh` never reads like "20261204 较 20261204"
    disp_freq: dict[str, int] = {}
    for _, (dv, _, _) in display_by_rev.items():
        disp_freq[dv] = disp_freq.get(dv, 0) + 1
    ref_label_by_rev: dict[str, str] = {
        r: (f'{r}({dv})' if disp_freq.get(dv, 0) > 1 and dv != r else dv)
        for r, (dv, _, _) in display_by_rev.items()
    }

    rows: list[dict[str, Any]] = []
    for r in scoped_revs:
        idx_i = revs_all.index(r)
        prev_r = revs_all[idx_i - 1] if idx_i > 0 else None
        prev_disp = display_by_rev[prev_r][0] if prev_r else ''
        cur_m = rev_members.get(r) or {}
        prev_m = rev_members.get(prev_r) if prev_r else None
        prev_canons = {(v, cn) for (v, _), (_, cn) in (prev_m or {}).items()}
        idx_inh = idx_add = idx_upd = 0
        if prev_m is not None:
            for (v, p), (sv, cn) in cur_m.items():
                pm = prev_m.get((v, p))
                if pm is not None and pm[0] == sv:
                    idx_inh += 1
                elif pm is not None or (v, cn) in prev_canons:
                    idx_upd += 1
                else:
                    idx_add += 1
            idx_drop = len(cur_m) - idx_inh
        else:
            idx_drop = len(cur_m)

        doc = None
        chk_name = None
        if r == revision and isinstance(current_report, dict):
            doc = current_report
            chk_name = current_check_name
        elif work is not None:
            try:
                hit = find_latest_check(work, vendor, library, revision=r, business_ip=business_ip)
                if hit and hit.get('check_path'):
                    cp = Path(hit['check_path'])
                    if cp.is_file() and not cp.is_symlink():
                        doc = read_json_readonly(cp, 'check_result_path')
                        chk_name = cp.name
            except (OSError, ValueError, TypeError, KeyError):
                doc = None
                chk_name = None

        disp_v, orig_k, drop_k = display_by_rev[r]
        latest_sv = (rev_latest_src.get(r) or (-1, ''))[1]
        rows.append(_build_revision_card_payload(
            vendor=vendor,
            library=library,
            business_ip=business_ip,
            rev=r,
            prev_rev_id=prev_r or '',
            prev_rev_display=prev_disp,
            ref_label_by_rev=ref_label_by_rev,
            source_version=latest_sv,
            display_version=disp_v,
            origin_kind=orig_k,
            drop_kind_zh=drop_k,
            is_current=(r == revision),
            is_accepted=bool(acc_rev and r == acc_rev),
            check_name=chk_name,
            doc=doc,
            mem_cnt=len(cur_m),
            idx_this_drop=idx_drop,
            idx_inherited=idx_inh,
            idx_added=idx_add,
            idx_updated=idx_upd,
            waivers=waivers,
            formal_status_zh=formal_status_zh if r == revision else '',
            formal_nl_version=formal_nl_version if r == revision else '',
            target_raw_dir=target_raw_dir if r == revision else '',
        ))

    # Disambiguate if two cards in the carousel share the exact same display_version
    seen_disp: dict[str, int] = {}
    for row in rows:
        dv = row['display_version']
        seen_disp[dv] = seen_disp.get(dv, 0) + 1
    for row in rows:
        if seen_disp.get(row['display_version'], 0) > 1:
            row['tick_label'] = f"{row['display_version']} ({row['revision']})"
        else:
            row['tick_label'] = row['display_version']
    return rows


def build_single_revision_summary(
    report: dict,
    index: dict | None = None,
    *,
    work=None,
    acceptance: dict | None = None,
    formal_alignment: dict | None = None,
    pvt_inventory: dict | None = None,
    macro_summary: dict | None = None,
    raw_dir_summary: dict | None = None,
    source_version: str = '',
    up_to_rev_history: list[dict] | None = None,
    current_check_name: str | None = None,
    include_future_revisions: bool = False,
    waivers: list[dict] | None = None,
    diff_command: str = 'vimdiff',
) -> dict[str, Any]:
    """Build the single authoritative decision summary & 1+5 Summary Card Deck for one revision."""
    vendor = str(report.get('vendor') or '')
    library = str(report.get('library') or '')
    business_ip = report.get('business_ip')
    ip_type = report.get('ip_type')
    revision = str(report.get('revision') or '')
    baseline = report.get('baseline')
    baseline_display = '按文件上一交付' if baseline == '__prev_file__' else (str(baseline) if baseline else '无基线（首版自检）')

    verdict = evaluate_check_verdict(report)
    files = list(report.get('files') or ())
    checks = list(report.get('checks') or ())
    changes = list(report.get('changes') or ())
    comparisons = list(report.get('comparisons') or ())
    partial_comparisons = list(report.get('partial_comparisons') or ())
    summary = report.get('summary') or {}
    tooling = report.get('tooling') if isinstance(report.get('tooling'), dict) else {}
    lf = tooling.get('liberty_filter') if isinstance(tooling.get('liberty_filter'), dict) else None
    skipped_views = [str(v) for v in (tooling.get('skipped_views') or ()) if v]

    # Strict current-revision member parse counts
    curr_total = len(files)
    parsed_cnt = sum(1 for f in files if f.get('status') == 'PARSED')
    failed_files = sum(1 for f in files if f.get('status') == 'FAILED')
    policy_skipped = 0
    unsupported = 0
    for f in files:
        if f.get('status') == 'NOT_CHECKED':
            note_s = str(f.get('note') or '')
            if 'liberty_parse_filter' in note_s or 'skip_parse_views' in note_s:
                policy_skipped += 1
            else:
                unsupported += 1

    pass_checks = sum(1 for c in checks if c.get('result') == 'PASS')
    fail_checks = int(summary.get('failed_checks') or sum(1 for c in checks if c.get('result') == 'FAIL'))
    inc_checks = int(summary.get('inconclusive_checks') or sum(1 for c in checks if c.get('result') == 'INCONCLUSIVE'))
    confirmed_diff_files = int(summary.get('files_with_confirmed_content_change') or 0)
    partial_diff_files = sum(1 for pc in partial_comparisons if pc.get('differences'))

    # Identity 5-state counts (fallback gracefully on legacy CheckResult JSON without identity_summary)
    raw_id_sum = report.get('identity_summary') if isinstance(report.get('identity_summary'), dict) else None
    if raw_id_sum is not None:
        id_counts = {
            'initial_count': int(raw_id_sum.get('initial_count') or 0),
            'unchanged_count': int(raw_id_sum.get('unchanged_count') or 0),
            'quick_match_count': int(raw_id_sum.get('quick_match_count') or 0),
            'relocated_unchanged_count': int(raw_id_sum.get('relocated_unchanged_count') or 0),
            'relocated_quick_match_count': int(raw_id_sum.get('relocated_quick_match_count') or 0),
            'modified_count': int(raw_id_sum.get('modified_count') or 0),
            'truly_new_count': int(raw_id_sum.get('truly_new_count') or 0),
            'ambiguous_count': int(raw_id_sum.get('ambiguous_count') or 0),
            'relocated_total': int(raw_id_sum.get('relocated_total') or 0),
            'bytes_read': int(raw_id_sum.get('bytes_read') or 0),
            'cache_hits': int(raw_id_sum.get('cache_hits') or 0),
            'elapsed_ms': int(raw_id_sum.get('elapsed_ms') or 0),
        }
    else:
        id_counts = {
            'initial_count': curr_total if not baseline else 0,
            'unchanged_count': curr_total - confirmed_diff_files - partial_diff_files if baseline else 0,
            'quick_match_count': 0,
            'relocated_unchanged_count': 0,
            'relocated_quick_match_count': 0,
            'modified_count': confirmed_diff_files + partial_diff_files if baseline else 0,
            'truly_new_count': 0,
            'ambiguous_count': 0,
            'relocated_total': 0,
            'bytes_read': 0,
            'cache_hits': 0,
            'elapsed_ms': 0,
        }

    # Formal NL alignment strictly for current revision members
    if isinstance(formal_alignment, dict) and formal_alignment.get('counts'):
        fc = formal_alignment['counts']
        nl_aligned = int(fc.get('aligned') or 0)
        nl_drifted = int(fc.get('drifted') or 0)
        nl_missing = int(fc.get('missing_in_nl') or 0)
        nl_extra = int(fc.get('extra_in_nl') or 0)
        nl_status_zh = str(formal_alignment.get('status_text') or 'Formal 已核对')
        nl_ver = str(formal_alignment.get('nl_version') or '')
    elif isinstance(index, dict):
        latest_nl = latest_formal_snapshot(index)
        nl_aligned = nl_drifted = nl_missing = nl_extra = 0
        nl_ver = str((latest_nl or {}).get('nl_version') or '')
        for group in (index.get('views') or {}).values():
            for hist in group.values():
                curr = next((x for x in (hist.get('effective') or ()) if x.get('revision') == revision), None)
                if curr is None:
                    continue
                _, lbl = compare_formal_member(latest_nl, hist.get('nl') or [], curr)
                if lbl == '来源相同':
                    nl_aligned += 1
                elif lbl == '来源不同':
                    nl_drifted += 1
                elif latest_nl is not None:
                    nl_missing += 1
        if latest_nl is None:
            nl_status_zh = '尚无 Formal 快照'
        elif nl_drifted > 0:
            nl_status_zh = f'存在漂移 ({nl_drifted})'
        elif nl_missing > 0:
            nl_status_zh = f'部分未链入 ({nl_missing})'
        else:
            nl_status_zh = '与 Formal 一致'
    else:
        nl_aligned = nl_drifted = nl_missing = nl_extra = 0
        nl_status_zh = '未核对'
        nl_ver = ''

    # Acceptance status
    acc_rev = acceptance.get('accepted_revision') if isinstance(acceptance, dict) else None
    if acc_rev is None:
        acc_text = '尚未人工采纳'
    elif acc_rev == revision:
        acc_text = '当前版本已采纳'
    else:
        acc_text = f'已采纳 {acc_rev}（非本版）'

    if waivers is None and work is not None:
        try:
            from ai_lib_qor.application.path_config import effective_accepted_findings
            waivers = effective_accepted_findings(work, vendor, library)
        except (OSError, ValueError, TypeError, KeyError):
            waivers = None
    _t_raw_dir = str((raw_dir_summary or {}).get('target_primary_dir') or '') if isinstance(raw_dir_summary, dict) else ''

    # Up-to-revision lightweight evolution (strictly <= revision) + Coverflow revision cards (1 card = 1 version)
    if up_to_rev_history is None and index is not None:
        up_to_rev_history = build_up_to_revision_history(
            work, vendor, library, index, revision,
            business_ip=business_ip, acceptance=acceptance,
            current_report=report, current_check_name=current_check_name,
            include_future=False,
            waivers=waivers,
            formal_status_zh=nl_status_zh,
            formal_nl_version=nl_ver,
            target_raw_dir=_t_raw_dir,
        )
    up_to_rev_history = list(up_to_rev_history or ())

    if include_future_revisions and index is not None:
        revision_cards = build_up_to_revision_history(
            work, vendor, library, index, revision,
            business_ip=business_ip, acceptance=acceptance,
            current_report=report, current_check_name=current_check_name,
            include_future=True,
            waivers=waivers,
            formal_status_zh=nl_status_zh,
            formal_nl_version=nl_ver,
            target_raw_dir=_t_raw_dir,
        )
    else:
        revision_cards = list(up_to_rev_history)

    if not revision_cards:
        disp_v = source_version or revision
        fallback_card = _build_revision_card_payload(
            vendor=vendor,
            library=library,
            business_ip=business_ip,
            rev=revision,
            prev_rev_display=str(baseline) if (baseline and baseline != '__prev_file__') else '',
            source_version=source_version or revision,
            display_version=disp_v,
            origin_kind='DELIVERY',
            drop_kind_zh='当前版本' if baseline else '首版全量',
            is_current=True,
            is_accepted=bool(acc_rev and acc_rev == revision),
            check_name=current_check_name,
            doc=report,
            mem_cnt=curr_total,
            idx_this_drop=curr_total,
            idx_inherited=0,
            idx_added=0,
            idx_updated=0,
            waivers=waivers,
            formal_status_zh=nl_status_zh,
            formal_nl_version=nl_ver,
            target_raw_dir=_t_raw_dir,
        )
        fallback_card['tick_label'] = disp_v
        revision_cards = [fallback_card]
    active_rev_idx = next((i for i, rc in enumerate(revision_cards) if rc.get('is_current')), len(revision_cards) - 1)
    current_card = revision_cards[active_rev_idx] if revision_cards else {}

    # Macro & PVT summary metrics
    ms = (macro_summary or {}).get('summary') if isinstance(macro_summary, dict) else None
    macro_count = int((ms or {}).get('macro_count') or 0)
    macro_area = (ms or {}).get('total_area_um2')
    ps = (pvt_inventory or {}).get('summary') if isinstance(pvt_inventory, dict) else None
    pvt_corners = int((ps or {}).get('total_corners') or 0)
    pvt_lib = int((ps or {}).get('lib_files') or 0)
    pvt_db = int((ps or {}).get('db_files') or 0)
    pvt_rc_bases = int((ps or {}).get('rc_base_count') or (ps or {}).get('rc_count') or 0)

    # Source-delivery vs effective unadopted diff (strictly scoped to current revision's source deliveries + latest delivery if latest rev)
    from ai_lib_qor.application._unadopted import revision_unadopted_source_files
    from ai_lib_qor.application.path_config import (
        effective_exclude_patterns,
        effective_scope_policy,
        ignored_unadopted_files,
    )
    _ign_unad: set[tuple[str, str]] = set()
    _excl_pats: list[str] = []
    _eff_scope: str | None = None
    if work is not None and vendor and library:
        try:
            _ign_unad = ignored_unadopted_files(work, vendor, library)
            _excl_pats = effective_exclude_patterns(work, vendor, library)
            _eff_scope = effective_scope_policy(work, vendor, library)
        except (OSError, ValueError, TypeError):
            _ign_unad = set()
            _excl_pats = []
            _eff_scope = None
    unadopted_summary = revision_unadopted_source_files(
        index,
        revision,
        ignored=_ign_unad,
        exclude_patterns=_excl_pats,
        scope_mode=_eff_scope,
    )
    u_tech = int((unadopted_summary or {}).get('active_tech_count') or 0)
    u_active = int((unadopted_summary or {}).get('active_count') or 0)

    # Compute tones & concise headlines for the 1 + 5 Summary Card Deck
    verdict_tone = 'fail' if verdict['code'] == 'FAIL' else ('ok' if verdict['code'] == 'SCOPE_PASS' else 'warn')
    if u_tech > 0 and verdict_tone == 'ok' and acc_rev != revision:
        verdict_tone = 'warn'
    changes_tone = (
        'fail' if id_counts['ambiguous_count'] > 0
        else ('warn' if (id_counts['modified_count'] > 0 or confirmed_diff_files > 0 or partial_diff_files > 0)
              else ('ok' if id_counts['relocated_total'] > 0 else 'info'))
    )
    rules_tone = 'fail' if (fail_checks > 0 or failed_files > 0) else ('warn' if inc_checks > 0 else 'ok')
    design_tone = 'ok' if (macro_count > 0 or pvt_corners > 0) else 'info'
    trace_tone = 'fail' if nl_drifted > 0 else ('warn' if nl_missing > 0 else 'ok')

    id_zh_line = format_identity_summary_zh(id_counts)
    fp_kb = round(id_counts['bytes_read'] / 1024.0, 1)

    if verdict['code'] == 'FAIL':
        action_hint = f'存在 {fail_checks} 项质检失败、{failed_files} 个解析失败，建议先定位修复并重检后再人工采纳。'
    elif verdict['code'] == 'SCOPE_PASS' and acc_rev == revision:
        action_hint = f'已覆盖范围全部通过（{pass_checks} 项）且已完成人工采纳放行。'
    elif verdict['code'] == 'SCOPE_PASS' and u_tech > 0:
        sample_paths = '、'.join(it['path'] for it in (unadopted_summary or {}).get('items', [])[:2] if not it.get('ignored'))
        sample_bit = f'（如 {sample_paths}）' if sample_paths else ''
        action_hint = f'已覆盖范围全部通过（{pass_checks} 项），但关联源交付存在 {u_tech} 份技术视图未纳入当前有效集{sample_bit}，请先核对是否漏纳再推进人工采纳。'
    elif verdict['code'] == 'SCOPE_PASS':
        action_hint = f'已覆盖范围全部通过（{pass_checks} 项），确认边界与 Formal 对齐无异议后可推进人工采纳。'
    else:
        action_hint = f'存在 {inc_checks} 项待判定或部分覆盖视图，请核对覆盖边界与待确认项后再决策。'

    if u_tech > 0 and isinstance(current_card, dict) and current_card.get('tone') == 'ok' and acc_rev != revision:
        current_card['tone'] = 'warn'
        current_card['decision_badge_zh'] = f'通过 · {u_tech} 份源交付未纳入'
        base_narr = str(current_card.get('narrative_zh') or '')
        if '未纳入' not in base_narr:
            current_card['narrative_zh'] = (base_narr + ' ' if base_narr else '') + f'注意：关联源交付仍有 {u_tech} 份技术视图未纳入当前有效集，请核对后再采纳。'

    lf_line = (
        f"Liberty 抽样解析 {lf.get('selected_count', 0)}/{lf.get('total_liberty_files', 0)} 份"
        + (f"（覆盖 {lf.get('lef_context_covered', 0)}/{lf.get('lef_context_total', 0)} 个 LEF 目录）" if lf.get('lef_context_total') else '')
        + ' · 预期策略'
        if (lf and lf.get('applied'))
        else ('Liberty 全量解析' if pvt_lib > 0 else '无 Liberty 抽样过滤')
    )

    rds = raw_dir_summary if isinstance(raw_dir_summary, dict) else {}
    t_dir = str(rds.get('target_primary_dir') or '')
    b_dir = str(rds.get('baseline_primary_dir') or '')
    evo_trail = ' → '.join(
        f"{r['revision']}({r['verdict_text']})"
        for r in up_to_rev_history[-4:]
    ) if up_to_rev_history else revision

    # 1 (All-in-One Executive Summary Card) + 5 (Focused Dimension Cards)
    deck_cards = [
        {
            'id': 'all',
            'index': 0,
            'title': '本版全部总结',
            'short_title': '全部总结',
            'tone': verdict_tone,
            'badge': verdict['text'],
            'headline': action_hint,
            'jump_href': '#sec-change-brief',
            'jump_label': '查看本版变化 ↓',
            'pillars': [
                {
                    'label': '放行与规则',
                    'value': f"{verdict['text']} · 失败 {fail_checks} / 待判定 {inc_checks} / 通过 {pass_checks}",
                    'sub': f"采纳状态：{acc_text}",
                    'tone': rules_tone,
                    'target_card': 1,
                },
                {
                    'label': '变动与五态迁移',
                    'value': id_zh_line or f"本版有效成员 {curr_total} 个",
                    'sub': f"对象变化 {len(changes)} 条 · 接口差异 {partial_diff_files} 份" + (f" · 搬家 {id_counts['relocated_total']} 项" if id_counts['relocated_total'] else ''),
                    'tone': changes_tone,
                    'target_card': 2,
                },
                {
                    'label': '解析覆盖与抽样',
                    'value': f"已解析 {parsed_cnt} / {curr_total} 份",
                    'sub': f"{lf_line}" + (f" · 跳过视图 {'/'.join(skipped_views)}" if skipped_views else ''),
                    'tone': 'fail' if failed_files else 'info',
                    'target_card': 3,
                },
                {
                    'label': 'Macro 与 PVT/RC',
                    'value': (f"{macro_count} Macro" if macro_count else 'Macro 待懒加载') + (f" · {pvt_corners} Corner" if pvt_corners else ''),
                    'sub': f".lib {pvt_lib} / .db {pvt_db}" + (f" · {pvt_rc_bases} 类主 RC" if pvt_rc_bases else '') + (f" · 总面积 {macro_area:,.1f} um²" if macro_area else ''),
                    'tone': design_tone,
                    'target_card': 4,
                },
                {
                    'label': 'Formal 与截至本版演进',
                    'value': f"{nl_status_zh}" + (f"（{nl_ver}）" if nl_ver else ''),
                    'sub': f"演进脉络（共 {len(up_to_rev_history)} 版）：{evo_trail}",
                    'tone': trace_tone,
                    'target_card': 5,
                },
            ],
        },
        {
            'id': 'verdict',
            'index': 1,
            'title': '放行结论与待处理风险',
            'short_title': '放行与风险',
            'tone': verdict_tone,
            'badge': f'失败 {fail_checks}' if fail_checks else (f'待判定 {inc_checks}' if inc_checks else '无阻塞'),
            'headline': action_hint,
            'jump_href': '#check-rules',
            'jump_label': '跳转规则检查 ↓',
            'metrics': [
                {'label': '质量结论', 'value': verdict['text'], 'tone': verdict_tone},
                {'label': '失败检查 / 失败文件', 'value': f'{fail_checks} / {failed_files}', 'tone': 'fail' if (fail_checks or failed_files) else 'ok'},
                {'label': '待判定检查', 'value': f'{inc_checks} 项', 'tone': 'warn' if inc_checks else 'ok'},
                {'label': '人工采纳状态', 'value': acc_text, 'tone': 'ok' if acc_rev == revision else 'info'},
            ],
            'highlights': [
                f"本版范围：{source_version or revision}（{revision}）对比 {baseline_display}",
                f"检查规则统计：通过 {pass_checks} · 失败 {fail_checks} · 待判定 {inc_checks}（共 {len(checks)} 条）",
                '红线说明：已覆盖规则通过不等于整库通过（未解析 GDS/DB/时序弧），也不自动推进人工采纳。',
            ],
        },
        {
            'id': 'changes',
            'index': 2,
            'title': '本版变动与五态迁移',
            'short_title': '变动与五态',
            'tone': changes_tone,
            'badge': f"冲突 {id_counts['ambiguous_count']}" if id_counts['ambiguous_count'] else (
                f"实质变更 {id_counts['modified_count']}" if id_counts['modified_count'] else (
                    f"迁移 {id_counts['relocated_total']}" if id_counts['relocated_total'] else f'首版 {curr_total}'
                )
            ),
            'headline': f'五态分布：{id_zh_line}' if id_zh_line else f'本版包含 {curr_total} 个有效成员。',
            'jump_href': '#sec-change-brief',
            'jump_label': '跳转本版变化 ↓',
            'metrics': [
                {'label': '迁移未变 / 迁移快检一致', 'value': f"{id_counts['relocated_unchanged_count']} / {id_counts['relocated_quick_match_count']}", 'tone': 'ok' if id_counts['relocated_total'] else 'muted'},
                {'label': '实质变更 / 真正新增', 'value': f"{id_counts['modified_count']} / {id_counts['truly_new_count']}", 'tone': 'warn' if id_counts['modified_count'] else 'info'},
                {'label': '待配对冲突', 'value': f"{id_counts['ambiguous_count']} 项", 'tone': 'fail' if id_counts['ambiguous_count'] else 'ok'},
                {'label': '对象与接口差异', 'value': f'LEF {len(changes)} 条 · 网表/Lib {partial_diff_files} 份', 'tone': 'warn' if (changes or partial_diff_files) else 'ok'},
            ],
            'highlights': [
                f"未变化：{id_counts['unchanged_count'] + id_counts['quick_match_count']} 个 · 首版纳入：{id_counts['initial_count']} 个 · 跨目录搬家总数：{id_counts['relocated_total']} 个",
                f"四级懒指纹校验：读取 {fp_kb} KB · 缓存命中 {id_counts['cache_hits']} 次 · 耗时 {id_counts['elapsed_ms']} ms（大二进制默认首中尾 192KB 采样，标为「迁移快检一致」）",
            ],
        },
        {
            'id': 'rules',
            'index': 3,
            'title': '规则检查与覆盖边界',
            'short_title': '规则与覆盖',
            'tone': rules_tone,
            'badge': f'{parsed_cnt}/{curr_total} 已解析',
            'headline': lf_line,
            'jump_href': '#cv-files-section',
            'jump_label': '跳转文件全表 ↓',
            'metrics': [
                {'label': '本版有效文件', 'value': f'{curr_total} 份', 'tone': 'info'},
                {'label': '已解析 / 解析失败', 'value': f'{parsed_cnt} / {failed_files}', 'tone': 'fail' if failed_files else 'ok'},
                {'label': '策略跳过（预期）', 'value': f'{policy_skipped} 份', 'tone': 'info'},
                {'label': '暂不支持解析', 'value': f'{unsupported} 份', 'tone': 'muted'},
            ],
            'highlights': [
                f"按配置跳过视图：{', '.join(skipped_views)}" if skipped_views else '无整类跳过视图（skip_parse_views 为空）',
                f"已执行检查规则数：{len(checks)} 条（通过 {pass_checks} · 失败 {fail_checks} · 待判定 {inc_checks}）",
            ],
        },
        {
            'id': 'design',
            'index': 4,
            'title': 'Macro 与 PVT/RC 速览',
            'short_title': 'Macro·PVT',
            'tone': design_tone,
            'badge': f'{pvt_corners} Corner' if pvt_corners else f'{macro_count} Macro',
            'headline': (
                f'共识别 {pvt_corners} 个时序 Corner（.lib {pvt_lib} / .db {pvt_db}），主 RC 偏置 {pvt_rc_bases} 类。'
                if pvt_corners else '本版暂未检测到 .lib/.db 时序 Corner 视图。'
            ),
            'jump_href': '#pvt-inventory-section' if pvt_corners else '#sec-macros',
            'jump_label': '跳转 PVT / Macro ↓',
            'metrics': [
                {'label': '顶层 Macro 数', 'value': f'{macro_count} 个' if macro_count else '见下方速览', 'tone': 'info'},
                {'label': '总面积 (um²)', 'value': f'{macro_area:,.2f}' if macro_area else '—', 'tone': 'info'},
                {'label': 'PVT Corner 组合', 'value': f'{pvt_corners} 个', 'tone': 'ok' if pvt_corners else 'muted'},
                {'label': '.lib / .db 文件', 'value': f'{pvt_lib} / {pvt_db}', 'tone': 'ok' if (pvt_lib and pvt_lib == pvt_db) else 'info'},
            ],
            'highlights': [
                'LEF/Liberty 信号 Pin 核对已按规范剔除 Liberty direction:internal 内部节点，Web、HTML、Excel 口径 100% 一致。',
                'RC 角点按三正交维度（rc_base / cc_axis / T 版）归一化并保留原文。',
            ],
        },
        {
            'id': 'trace',
            'index': 5,
            'title': 'Formal 对齐、RAW 路径与截至本版演进',
            'short_title': 'Formal·演进',
            'tone': trace_tone,
            'badge': f'漂移 {nl_drifted}' if nl_drifted else (f'{len(up_to_rev_history)} 版演进' if up_to_rev_history else nl_status_zh),
            'headline': f'Formal NL 状态：{nl_status_zh}（仅统计本版有效成员）；已收敛截至 {revision} 的 {len(up_to_rev_history)} 个版本演进。',
            'jump_href': '#check-raw-dir-bar',
            'jump_label': '查看 RAW 目录与复核 ↓',
            'metrics': [
                {'label': 'Formal 一致 / 漂移', 'value': f'{nl_aligned} / {nl_drifted}', 'tone': 'fail' if nl_drifted else 'ok'},
                {'label': 'Formal 缺链 / 多出', 'value': f'{nl_missing} / {nl_extra}', 'tone': 'warn' if (nl_missing or nl_extra) else 'ok'},
                {'label': '截至本版演进数', 'value': f'{len(up_to_rev_history)} 版 (≤ {revision})', 'tone': 'info'},
                {'label': '终端复核命令', 'value': diff_command or 'vimdiff', 'tone': 'info'},
            ],
            'highlights': [
                f"目标 RAW 主目录：{t_dir or '见文件全表'}",
                f"基线 RAW 主目录：{b_dir or '无基线'}",
                f"演进脉络（不含未来版本）：{evo_trail}",
            ],
        },
    ]

    return {
        'vendor': vendor,
        'library': library,
        'business_ip': business_ip,
        'ip_type': ip_type,
        'revision': revision,
        'source_version': source_version,
        'display_version': current_card.get('display_version') or source_version or revision,
        'snapshot_label': f'合成有效版本 {revision}',
        'baseline': baseline,
        'baseline_display': baseline_display,
        'compare_ref_zh': current_card.get('compare_ref_zh') or baseline_display,
        'verdict': verdict,
        'decision_badge_zh': current_card.get('decision_badge_zh') or verdict['text'],
        'narrative_zh': current_card.get('narrative_zh') or '',
        'brief_copy_text': current_card.get('brief_copy_text') or '',
        'blocker_lines': current_card.get('blocker_lines') or [],
        'all_blocker_lines': current_card.get('all_blocker_lines') or [],
        'fail_root_causes': int(current_card.get('fail_root_causes') or 0),
        'waived_fail_root_causes': int(current_card.get('waived_fail_root_causes') or 0),
        'inc_root_causes': int(current_card.get('inc_root_causes') or 0),
        'active_parseable': int(current_card.get('active_parseable') or (parsed_cnt + failed_files)),
        'active_parse_pct': current_card.get('active_parse_pct'),
        'excluded_breakdown_zh': current_card.get('excluded_breakdown_zh') or '',
        'acceptance_text': acc_text,
        'accepted_revision': acc_rev,
        'identity_counts': id_counts,
        'identity_summary_zh': id_zh_line,
        'scope_counts': {
            'current_total': curr_total,
            'this_drop_count': int(current_card.get('this_drop_count') or curr_total),
            'inherited_count': int(current_card.get('inherited_count') or 0),
            'parsed': parsed_cnt,
            'failed_files': failed_files,
            'active_parseable': int(current_card.get('active_parseable') or (parsed_cnt + failed_files)),
            'policy_skipped': policy_skipped,
            'unsupported': unsupported,
            'pass_checks': pass_checks,
            'fail_checks': fail_checks,
            'fail_root_causes': int(current_card.get('fail_root_causes') or 0),
            'inc_checks': inc_checks,
            'confirmed_diff_files': int(current_card.get('diff_files') or confirmed_diff_files),
            'partial_diff_files': partial_diff_files,
            'lef_changes': len(changes),
            'substantive_object_changes': int(current_card.get('obj_changes') or len(changes)),
            'formal_aligned': nl_aligned,
            'formal_drifted': nl_drifted,
            'formal_missing_in_nl': nl_missing,
            'formal_extra_in_nl': nl_extra,
            'unadopted_active': u_active,
            'unadopted_tech': u_tech,
        },
        'unadopted_summary': unadopted_summary,
        'formal_status_zh': nl_status_zh,
        'formal_nl_version': nl_ver,
        'current_card': current_card,
        'up_to_rev_history': up_to_rev_history,
        'revision_cards': revision_cards,
        'active_revision_index': active_rev_idx,
        'deck_cards': deck_cards,
    }
