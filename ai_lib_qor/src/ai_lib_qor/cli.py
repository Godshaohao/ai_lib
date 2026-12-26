"""Unified Path-Mode CLI entry points for three-layer refresh, effective versions, checks, acceptance and storage."""
import argparse
import json
import sys
from pathlib import Path


def _fmt_bytes(n: int) -> str:
    val = float(n)
    for unit in ('B', 'KB', 'MB', 'GB'):
        if val < 1024 or unit == 'GB':
            return f'{val:.1f} {unit}' if unit != 'B' else f'{int(val)} B'
        val /= 1024.0
    return f'{n} B'


def format_table(command: str, result: dict) -> str:
    """Human-readable terminal table/summary renderer for primary CLI commands."""
    lines = []
    if command == 'refresh-status':
        t = result.get('totals', {})
        lines.append(
            f"工作目录: {result.get('work')} | 供应商 {t.get('vendors', 0)} · 库 {t.get('libraries', 0)} · "
            f"交付 {t.get('deliveries', 0)} · 有效版本 {t.get('revisions', 0)} · "
            f"索引最新 {t.get('index_fresh', 0)} / 待刷新 {t.get('index_stale_or_unverified', 0)} / 缺失 {t.get('index_missing', 0)}"
        )
        lines.append(f"{'VENDOR':<14} {'LIBRARY':<28} {'DELIV':>5} {'REV':>4} {'LATEST':<10} {'ACCEPTED':<10} {'INDEX':<10}")
        lines.append('-' * 88)
        for lib in result.get('libraries', []):
            lines.append(
                f"{lib['vendor']:<14} {lib['library']:<28} {lib['delivery_count']:>5} {lib['revision_count']:>4} "
                f"{(lib.get('latest_revision') or '—'):<10} {(lib.get('accepted_revision') or '未采纳'):<10} {lib['index_status']:<10}"
            )
            sources = lib.get('source_verifications', {})
            raw_time = sources.get('RAW', {}).get('verified_at') or '—'
            formal_times = ', '.join(
                f"{nl} {evidence.get('verified_at') or '—'}"
                for nl, evidence in sorted(sources.get('FORMAL', {}).items())
            ) or '—'
            lines.append(f'  完整核验 UTC · RAW {raw_time} · Formal {formal_times}')
            attempt = lib.get('index_attempt') or {}
            if attempt.get('status') == 'FAILED':
                lines.append(f"  索引刷新失败 · {attempt['reason']}")
            if lib.get('is_multi_track'):
                t_parts = ', '.join(f"{ip}({cnt})" for ip, cnt in (lib.get('tracks') or {}).items())
                nr = lib.get('needs_review_count', 0)
                lines.append(f"  多轨分流 [{lib.get('ip_type') or '未分类'}] · 轨道: {t_parts or '无'} · 待复核: {nr}")
        return '\n'.join(lines)
    if command == 'partition-ips':
        items = result.get('partitions') if 'partitions' in result else [result]
        for p in items:
            if not p.get('is_multi_track', True):
                lines.append(f"{p.get('vendor')}/{p.get('library')} | 单轨模式（未配置 ip_list）")
                continue
            nr = p.get('needs_review') or {}
            c_list = nr.get('conflicts') or []
            u_list = nr.get('unassigned') or []
            lines.append(
                f"[{p.get('state')}] {p.get('vendor')}/{p.get('library')} (ip_type={p.get('ip_type') or '—'}) | "
                f"新增归类 {len(p.get('newly_assigned') or [])} · 冲突 {len(c_list)} · 未归类 {len(u_list)}"
            )
            for ip, vers in (p.get('tracks') or {}).items():
                lines.append(f"  - 轨道 {ip:<20} ({len(vers)}): {', '.join(vers) if vers else '—'}")
            for c in c_list:
                lines.append(f"  ! 冲突 {c['version']}: 候选 {', '.join(c.get('candidates') or [])} ({c.get('stage')})")
            for u in u_list:
                lines.append(f"  ? 未归类 {u['version']}: {u.get('reason', '')}")
        return '\n'.join(lines) if lines else '无多轨配置库'
    if command == 'path-tracks':
        lines.append(f"工作目录: {result.get('work')} | 轨道总数 {result.get('count', 0)}")
        lines.append(f"{'VENDOR':<12} {'LIBRARY':<22} {'IP_TYPE':<10} {'BUSINESS_IP':<18} {'LATEST':<10} {'ACCEPTED':<10} {'CHECK':<14}")
        lines.append('-' * 102)
        for tr in result.get('tracks', []):
            chk = (tr.get('latest_check') or {}).get('quality_text') or '待检查'
            lines.append(
                f"{tr['vendor']:<12} {tr['library']:<22} {(tr.get('ip_type') or '—'):<10} "
                f"{(tr.get('business_ip') or '(单轨)'):<18} {(tr.get('latest_revision') or '—'):<10} "
                f"{(tr.get('accepted_revision') or '未采纳'):<10} {chk:<14}"
            )
        return '\n'.join(lines)
    if command == 'storage-stats':
        lines.append(
            f"工作目录: {result.get('work')} | 库数 {result.get('library_count', 0)} | "
            f"总计 {_fmt_bytes(result.get('total_bytes', 0))} "
            f"(权威历史 {_fmt_bytes(result.get('authoritative_bytes', 0))} · 可重建缓存 {_fmt_bytes(result.get('rebuildable_cache_bytes', 0))})"
        )
        lines.append(f"{'VENDOR':<14} {'LIBRARY':<28} {'TOTAL':>10} {'AUTH':>10} {'CACHE':>10} {'EXCEL':>10} {'FACTS':>10}")
        lines.append('-' * 98)
        for lib in result.get('libraries', []):
            bk = lib.get('bytes_by_kind', {})
            lines.append(
                f"{lib['vendor']:<14} {lib['library']:<28} {_fmt_bytes(lib['total_bytes']):>10} "
                f"{_fmt_bytes(lib['authoritative_bytes']):>10} {_fmt_bytes(lib['rebuildable_cache_bytes']):>10} "
                f"{_fmt_bytes(bk.get('excel_cache', 0)):>10} {_fmt_bytes(bk.get('facts_pool', 0)):>10}"
            )
        lines.append(
            "说明: log/ 目录包含权威检查结果 (check_*.json / overall_*.json) 与审计日志 (runs.jsonl / *.tsv)，"
            "请勿整目录删除；清理可重建缓存请使用 cache-clean (--excel / --orphan-facts / --catalog)。"
        )
        return '\n'.join(lines)
    if command == 'cache-clean':
        mode = '演练模式 (dry-run，加 --apply 执行)' if result.get('dry_run') else '已执行清理'
        lines.append(f"{mode} | 命中文件 {result.get('removed_count', 0)} 个 | 可释放/已释放 {_fmt_bytes(result.get('freed_bytes', 0))}")
        for item in result.get('removed', [])[:30]:
            lines.append(f"  - [{item['kind']}] {item['vendor']}/{item['library']}/{item['file']} ({_fmt_bytes(item['bytes'])})")
        if len(result.get('removed', [])) > 30:
            lines.append(f"  ... 共 {len(result['removed'])} 项")
        return '\n'.join(lines)
    if command == 'check-pending':
        outdated_n = result.get('outdated_tooling_count', 0)
        outdated_txt = f" · 解析器已升级 {outdated_n}" if outdated_n else ''
        lines.append(
            f"增量批量检查 [{result.get('state')}] | 新检查 {result.get('checked_count', 0)} · "
            f"已检查跳过 {result.get('skipped_already_checked_count', 0)} · 无版本跳过 {result.get('skipped_no_revision_count', 0)}"
            f"{outdated_txt} · 质检失败项 {result.get('failed_checks_total', 0)} · 异常 {result.get('error_count', 0)}"
        )
        for row in result.get('checked', []):
            reason_tag = f" [{row['rerun_reason']}]" if row.get('rerun_reason') else ''
            ip_tag = f"::{row['business_ip']}" if row.get('business_ip') else ''
            lines.append(
                f"  - {row['vendor']}/{row['library']}{ip_tag} {row['revision']} (vs {row.get('baseline') or '无基线'}){reason_tag} "
                f"-> {row['state']} | fail={row['failed_checks']} inconclusive={row['inconclusive_checks']} file_fail={row['failed_files']}"
            )
        for err in result.get('errors', []):
            ip_tag = f"::{err['business_ip']}" if err.get('business_ip') else ''
            lines.append(f"  ! {err['vendor']}/{err['library']}{ip_tag}: {err['error']}")
        return '\n'.join(lines)
    if command in ('accept-revision', 'rollback-acceptance', 'acceptance-status'):
        if command == 'acceptance-status':
            if 'tracks' in result:
                lines.append(
                    f"工作目录: {result.get('work')} | 轨道 {result.get('total_tracks', 0)} · "
                    f"已采纳 {result.get('accepted_tracks', 0)} · 最新即已采纳 {result.get('latest_accepted_tracks', 0)}"
                )
                for tr in result.get('tracks', []):
                    ip_tag = f"::{tr['business_ip']}" if tr.get('business_ip') else ''
                    lines.append(
                        f"  - [{tr.get('ip_type') or '—'}] {tr['vendor']}/{tr['library']}{ip_tag} | "
                        f"最新: {tr.get('latest_revision') or '—'} | 采纳: {tr.get('accepted_revision') or '未采纳'}"
                    )
                return '\n'.join(lines)
            ip_tag = f"::{result['business_ip']}" if result.get('business_ip') else ''
            return (
                f"{result['vendor']}/{result['library']}{ip_tag} | 最新计算: {result.get('latest_revision') or '—'} | "
                f"人工采纳: {result.get('accepted_revision') or '未采纳'} | 一致: {'是' if result.get('is_latest_accepted') else '否'}"
            )
        ip_tag = f"::{result['business_ip']}" if result.get('business_ip') else ''
        return (
            f"[{result['state']}] {result['vendor']}/{result['library']}{ip_tag} -> {result['revision']} "
            f"(原采纳: {result.get('previous_accepted') or '无'})"
        )
    if command == 'audit-hygiene':
        t = result.get('totals', {})
        lines.append(
            f"L 层健康诊断 [{result.get('state')}] | 工作目录: {result.get('work')} | "
            f"轨道 {t.get('tracks_audited', 0)} (健康 {t.get('healthy_tracks', 0)} / 异常 {t.get('tracks_with_issues', 0)}) · "
            f"跨交付重名 {t.get('duplicate_basename_groups', 0)} 组 · 重复 MACRO {t.get('duplicate_lef_macros', 0)} · "
            f"Latest 软链重影 {t.get('latest_symlink_shadow_deliveries', 0)} · 未推进交付 {t.get('unprocessed_deliveries', 0)}"
        )
        for tr in result.get('tracks', []):
            acc = tr.get('accepted_revision') or '未签核'
            rb = '可重建' if tr.get('rebuild_allowed') else '签核受保护'
            lines.append(
                f"  [{tr.get('recommended_strategy')}] {tr.get('track_key')} | "
                f"最新: {tr.get('latest_revision') or '—'} | 签核: {acc} ({rb}) | 问题数: {tr.get('issue_count', 0)}"
            )
            for iss in tr.get('issues', []):
                lines.append(f"    - ({iss.get('severity')}) {iss.get('code')}: {iss.get('detail')}")
            if tr.get('issue_count'):
                lines.append(f"    -> 建议: {tr.get('recommended_strategy_reason')}")
        return '\n'.join(lines)
    if command == 'organize-sequence':
        if result.get('dry_run'):
            lines.append(
                f"[DRY-RUN · {result.get('state')}] {result.get('vendor')}/{result.get('library')} | "
                f"模式: {(result.get('plan') or {}).get('mode')} | 排除: {', '.join(result.get('excluded_after') or []) or '无'} | "
                f"重建轨道: {', '.join(result.get('rebuild_tracks') or []) or '无'}"
            )
            for blk in result.get('accepted_blockers', []):
                lines.append(f"  ! 签核保护拦截: {blk}")
            for step in result.get('cascading_steps', []):
                lines.append(f"  {step}")
            return '\n'.join(lines)
        lines.append(
            f"[{result.get('status')}] {result.get('vendor')}/{result.get('library')} ({result.get('mode')}) | "
            f"归档重建 {len(result.get('archived_tracks') or [])} 轨 · 触碰已演进轨道 {len(result.get('touched_evolved_tracks') or [])}"
        )
        return '\n'.join(lines)
    if command == 'export-portal':
        sc = result.get('search_counts') or {}
        lines.append(
            f"静态质量门户已更新 [{result.get('state')}] | 入口: {result.get('index_html')} | "
            f"轨道 {result.get('tracks_total', 0)} (渲染 {result.get('details_rendered', 0)} / 跳过未变 {result.get('details_skipped', 0)}) · "
            f"补齐报告 {result.get('reports_materialized', 0)} · 检索索引 对象 {sc.get('objects', 0)} / Corner {sc.get('corners', 0)} · "
            f"Formal {'已纳入' if result.get('has_formal') else '无'} · 耗时 {result.get('elapsed_ms', 0)} ms"
        )
        return '\n'.join(lines)
    return json.dumps(result, ensure_ascii=False, indent=2)


def parser():
    epilog = (
        '主线命令分组：\n'
        '  1. 三层刷新:     refresh | refresh-sources | refresh-effective | refresh-index | refresh-status\n'
        '  2. 检查与报告:   check-pending | minimal-check-revision | minimal-check-library | minimal-render-excel | export-overview-excel | export-portal | minimal-facts\n'
        '  3. 版本与采纳:   accept-revision | rollback-acceptance | acceptance-status | path-effective-preview/apply/restore | organize-sequence\n'
        '  4. 存储与运维:   audit-hygiene | storage-stats | cache-clean | catalog-rebuild | path-migrate-layout | path-check-context'
    )
    p = argparse.ArgumentParser(
        description='ai_lib_qor: IP 库来源、有效版本、FileFacts 与 QoR 检查工具',
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument('--format', dest='output_format', choices=['json', 'table'], default='json', help='输出格式（默认 json，可选 table）')
    fmt_parent = argparse.ArgumentParser(add_help=False)
    fmt_parent.add_argument('--format', dest='sub_format', choices=['json', 'table'], default=None, help='输出格式（json 或 table）')
    sub = p.add_subparsers(dest='command', required=True, metavar='COMMAND')

    init_work = sub.add_parser('init-work', parents=[fmt_parent], help='初始化独立工作目录及来源配置')
    init_work.add_argument('--work', required=True, help='工作目录')
    init_work.add_argument('--config', help='可选的现有 JSON 配置文件，用于初始化')

    # --- 1. Three-Layer Refresh ---
    ref_all = sub.add_parser('refresh', parents=[fmt_parent], help='一键三层自动刷新：L1(RAW/NL) → L2(有效版本/多轨) → L3(FileIndex)')
    ref_all.add_argument('--work', required=True); ref_all.add_argument('--raw-root', action='append', help='RAW 根目录，可重复指定'); ref_all.add_argument('--nl-root'); ref_all.add_argument('--nl-version')
    ref_all.add_argument('--raw', action=argparse.BooleanOptionalAction, help='覆盖配置中的 RAW 同步选项')
    ref_all.add_argument('--formal', action=argparse.BooleanOptionalAction, help='覆盖配置中的 Formal 同步选项')
    ref_all.add_argument('--index', dest='update_index', action=argparse.BooleanOptionalAction, help='覆盖配置中的 FileIndex 刷新选项')
    ref_all.add_argument('--auto-effective', action=argparse.BooleanOptionalAction, help='覆盖配置中的有效版本自动推进选项')
    ref_all.add_argument('--no-auto-init', dest='auto_init_from_formal', action='store_false', default=True,
                         help='跳过尚无有效版本的库或轨道；已有版本仍可自动演进')
    ref_all.add_argument('--verify', dest='force_verify', action='store_true', default=False, help='强制校验 L3 索引内容')
    ref_all.add_argument('--verify-raw', dest='verify_raw', action='store_true', default=False, help='强制重扫已归档历史 RAW 版本目录核查原地篡改')
    ref_all.add_argument('--vendor'); ref_all.add_argument('--library')
    ref_all.add_argument('--ip', dest='business_ip', help='可选：仅推进多轨库中指定的业务 IP 轨道')
    ref_all.add_argument('--strict-partition', action='store_true', default=False, help='若分轨存在 conflicts/unassigned 则暂停该库 L2 推进')

    ref_l1 = sub.add_parser('refresh-sources', parents=[fmt_parent], help='仅执行 L1 刷新：盘点 RAW 交付与 Formal NL 快照')
    ref_l1.add_argument('--work', required=True); ref_l1.add_argument('--raw-root', action='append', help='RAW 根目录，可重复指定'); ref_l1.add_argument('--nl-root'); ref_l1.add_argument('--nl-version')
    ref_l1.add_argument('--raw', action=argparse.BooleanOptionalAction)
    ref_l1.add_argument('--formal', action=argparse.BooleanOptionalAction)
    ref_l1.add_argument('--verify-raw', dest='verify_raw', action='store_true', default=False, help='强制重扫已归档历史 RAW 版本目录')
    ref_l1.add_argument('--vendor'); ref_l1.add_argument('--library')

    ref_l2 = sub.add_parser('refresh-effective', parents=[fmt_parent], help='仅执行 L2 推进：从已归档 L1 自动初始化与演化有效版本（支持多轨 IP）')
    ref_l2.add_argument('--work', required=True)
    ref_l2.add_argument('--no-auto-init', dest='auto_init_from_formal', action='store_false', default=True,
                        help='跳过尚无有效版本的库或轨道；已有版本仍可自动演进')
    ref_l2.add_argument('--vendor'); ref_l2.add_argument('--library')
    ref_l2.add_argument('--ip', dest='business_ip', help='可选：仅推进多轨库中指定的业务 IP 轨道')
    ref_l2.add_argument('--strict-partition', action='store_true', default=False, help='若分轨存在 conflicts/unassigned 则暂停该库 L2 推进')

    ref_l3 = sub.add_parser('refresh-index', parents=[fmt_parent], help='仅执行 L3 刷新：按归档指纹更新有变化的库 FileIndex')
    ref_l3.add_argument('--work', required=True)
    ref_l3.add_argument('--verify', dest='force_verify', action='store_true', default=False,
                        help='从归档重新校验索引，保留无法解析的旧索引并恢复')
    ref_l3.add_argument('--vendor'); ref_l3.add_argument('--library')

    part_cmd = sub.add_parser('partition-ips', parents=[fmt_parent], help='执行业务 IP 自动分轨（支持同目录混装文件级分轨，增量保留人工确认）')
    part_cmd.add_argument('--work', required=True)
    part_cmd.add_argument('--vendor'); part_cmd.add_argument('--library')
    part_cmd.add_argument('--refresh-index', action='store_true', default=False, help='分轨前先按需刷新 L3 file_index.json')
    part_cmd.add_argument('--dry-run', action='store_true', default=False, help='仅预览分轨结果，不写入 libraries/<vendor>/<library>/ip_partition.json')

    audit_cmd = sub.add_parser('partition-audit', parents=[fmt_parent], help='只读审计存量分轨与历史有效版本中是否存在跨 IP 混装串轨')
    audit_cmd.add_argument('--work', required=True)
    audit_cmd.add_argument('--vendor'); audit_cmd.add_argument('--library')

    vp_cmd = sub.add_parser('pair-views', parents=[fmt_parent], help='查看或维护单库 LEF↔Liberty 显性配对决策槽（view_pairing.json）')
    vp_cmd.add_argument('--work', required=True)
    vp_cmd.add_argument('--vendor', required=True)
    vp_cmd.add_argument('--library', required=True)
    vp_cmd.add_argument('--ip', dest='business_ip', default=None)
    vp_cmd.add_argument('--sync-review', action='store_true', default=False, help='从最新检查结果同步待审配对队列（不覆盖人工确认规则）')
    vp_cmd.add_argument('--confirm', action='store_true', default=False, help='新增或更新一条显式确认配对规则')
    vp_cmd.add_argument('--ignore', action='store_true', default=False, help='新增一条显式忽略配对规则')
    vp_cmd.add_argument('--remove', dest='remove_pair_id', default=None, help='按 pair_id 删除一条规则')
    vp_cmd.add_argument('--liberty-match', default='exact', choices=['exact', 'glob', 'context_basename', 'dir_context', 'all_overlapping'])
    vp_cmd.add_argument('--liberty', dest='liberty_value', default='')
    vp_cmd.add_argument('--lef-match', default='exact', choices=['exact', 'glob', 'context_basename', 'dir_context'])
    vp_cmd.add_argument('--lef', dest='lef_value', default='')
    vp_cmd.add_argument('--reason', default='')
    vp_cmd.add_argument('--expected-fingerprint', default=None)

    cov_cmd = sub.add_parser('delivery-coverage', parents=[fmt_parent], help='只读查看指定物理交付版本在各业务 IP 轨道中的文件归属与检查覆盖情况')
    cov_cmd.add_argument('--work', required=True)
    cov_cmd.add_argument('--vendor', required=True)
    cov_cmd.add_argument('--library', required=True)
    cov_cmd.add_argument('--version', required=True)

    tracks_cmd = sub.add_parser('path-tracks', parents=[fmt_parent], help='只读查询各库/多轨业务 IP 轨道状态（支持按 --ip / --ip-type 过滤与聚合）')
    tracks_cmd.add_argument('--work', required=True)
    tracks_cmd.add_argument('--vendor'); tracks_cmd.add_argument('--library')
    tracks_cmd.add_argument('--ip', dest='business_ip'); tracks_cmd.add_argument('--ip-type')

    ref_st = sub.add_parser('refresh-status', parents=[fmt_parent], help='只读查看 L1/L2/L3 状态、采纳状态与最近刷新明细')
    ref_st.add_argument('--work', required=True); ref_st.add_argument('--limit', type=int, default=10)

    # --- 2. QoR Checks & Reports ---
    cpend = sub.add_parser('check-pending', parents=[fmt_parent], help='增量批量检查：仅对最新有效版本尚未检查的库/轨道执行检查（默认懒 Excel）')
    cpend.add_argument('--work', required=True); cpend.add_argument('--vendor'); cpend.add_argument('--library')
    cpend.add_argument('--ip', dest='business_ip', help='可选：仅检查指定业务 IP 轨道')
    cpend.add_argument('--ip-type', help='可选：仅检查指定 ip_type 类型的库/轨道')
    cpend.add_argument('--delivery', help='可选：仅检查包含指定物理交付版本的全部参与轨道（支持混装交付）')
    cpend.add_argument('--excel', action='store_true', help='同时立即渲染 Excel（默认仅保存 JSON + 共享事实池）')
    cpend.add_argument('--rerun', action='store_true', help='忽略已有结果，强制重新检查全部库最新版本')
    cpend.add_argument('--include-outdated', action='store_true', help='对解析器版本已升级（STALE_TOOLING）的库同时触发重检')
    cpend.add_argument('--plugins', help='逗号分隔的检查插件名称列表（省略则执行全部已注册插件）')
    cpend.add_argument('--limit', type=int, help='单次最多检查库数量')

    for command in ('minimal-check-revision', 'minimal-check-library'):
        check_new = sub.add_parser(command, parents=[fmt_parent], help='执行单版本或单库有效版本检查（支持内容寻址共享池、多轨 --ip 与懒 Excel）')
        for name in ('work', 'vendor', 'library'): check_new.add_argument('--' + name, required=True)
        check_new.add_argument('--ip', dest='business_ip', help='多轨库必填：指定业务 IP 轨道（禁止跨 IP 对比）')
        check_new.add_argument('--revision', action='append', required=command == 'minimal-check-revision')
        check_new.add_argument('--plugins', help='逗号分隔的检查插件名称列表（省略则执行全部已注册插件）')
        if command == 'minimal-check-revision':
            check_new.add_argument('--baseline', help='指定较早 Effective 版本；__none__ 表示无基线')
            check_new.add_argument('--no-excel', action='store_true', help='仅保存检查结果 JSON 与内容寻址事实，不立即渲染 Excel')
            check_new.add_argument('--verify-full-hash', action='store_true', help='强制对大二进制文件执行全量哈希复核（默认使用 L1 首中尾 192KB 懒指纹）')
        else:
            check_new.add_argument('--rerun', action='store_true', help='显式重新检查各版本；默认汇总已保存结果')
            check_new.add_argument('--no-single-excel', action='store_true', help='重跑时不预渲染单版本 Excel，仅生成整体汇总 Excel')

    render_xlsx = sub.add_parser('minimal-render-excel', parents=[fmt_parent], help='从已保存的单版本或 Formal NL 检查 JSON 按需渲染 Excel 报告')
    for name in ('work', 'vendor', 'library', 'check'): render_xlsx.add_argument('--' + name, required=True)
    render_xlsx.add_argument('--out', help='可选：自定义 Excel 输出路径')

    fhealth = sub.add_parser('formal-health', parents=[fmt_parent], help='只读查看 Formal NL 链接健康度（C）与有效版本对齐核验（A，不重扫磁盘）')
    fhealth.add_argument('--work', required=True)
    fhealth.add_argument('--vendor', help='可选：指定供应商（需与 --library 同时指定以查看单库健康与对齐）')
    fhealth.add_argument('--library', help='可选：指定库名')
    fhealth.add_argument('--revision', help='可选：单库模式下指定对照的有效版本（默认取最新有效版）')
    fhealth.add_argument('--nl-version', help='可选：限定指定 NL 阶段（如 NL2.5.3）')
    fhealth.add_argument('--issue', help='打开 issue_groups 中的某组证据，需同时指定 --nl-version')
    fhealth.add_argument('--page', type=int, default=1, help='证据页码，默认 1')

    fcheck = sub.add_parser('check-formal', parents=[fmt_parent], help='直接对 Formal NL 快照执行静态或跨快照增量质量体检（独立于合成有效版本与签核）')
    fcheck.add_argument('--work', required=True)
    fcheck.add_argument('--vendor', help='单库模式下必填：供应商名称')
    fcheck.add_argument('--library', help='单库模式下必填：库名称')
    fcheck.add_argument('--all-libraries', action='store_true', help='对整个 NL 阶段下正式库批量执行体检（默认增量跳过已检未变快照）')
    fcheck.add_argument('--force-all', action='store_true', help='配合 --all-libraries 使用：强制重检该阶段全部正式库，不跳过已检快照')
    fcheck.add_argument('--ip', dest='business_ip', help='多轨库可选：仅检查指定业务 IP 轨道对应的 Formal 成员')
    fcheck.add_argument('--nl-version', help='可选：指定 NL 阶段（默认最新归档快照）')
    fcheck.add_argument('--snapshot', dest='snapshot_id', help='可选：指定具体 formal_*.json 文件名')
    fcheck.add_argument('--baseline-snapshot', dest='baseline_snapshot_id', help='可选：传 auto 自动对比同阶段上一快照，或指定具体 formal_*.json 文件名（默认单快照静检）')
    fcheck.add_argument('--plugins', help='逗号分隔的检查插件名称列表（省略时单快照仅运行静态规则）')
    fcheck.add_argument('--no-reuse-raw', dest='reuse_raw', action='store_false', default=True, help='禁用 RAW 检查结论复用，强制全部规则独立重算')
    fcheck.add_argument('--trust-raw-stat', dest='trust_raw_stat', action='store_true', default=None, help='开启只读 RAW 快模式：当文件 size+mtime 与已归档观测一致且缓存命中时，免重读字节计算 sha256（报告将诚实标注 STAT_TRUSTED）')
    fcheck.add_argument('--no-excel', action='store_true', help='仅保存 Formal 检查 JSON 与共享事实池，不立即渲染 Excel')

    fcatalog = sub.add_parser('formal-catalog', parents=[fmt_parent], help='面向下游工作人员查询正式库 (NL) 阶段台账、检索正式路径/规格或导出台账 Excel/Filelist')
    fcatalog.add_argument('--work', required=True)
    fcatalog.add_argument('--nl-version', help='可选：指定 NL 阶段（默认最新阶段）')
    fcatalog.add_argument('--q', default='', help='关键字搜索（Macro/Pin/文件名/路径/Corner）')
    fcatalog.add_argument('--vendor', default='', help='筛选供应商')
    fcatalog.add_argument('--library', default='', help='筛选库名')
    fcatalog.add_argument('--view', default='', help='筛选 View（如 LEF/LIBERTY/DB）')
    fcatalog.add_argument('--corner', default='', help='筛选 PVT/Corner')
    fcatalog.add_argument('--macro', default='', help='筛选 Macro/Cell 名')
    fcatalog.add_argument('--excel', dest='excel_out', help='可选：导出该阶段多 Sheet 正式库总台账 Excel')
    fcatalog.add_argument('--filelist', dest='filelist_out', help='可选：导出筛选后的正式 NL 绝对路径清单 (.txt)')

    ov_xlsx = sub.add_parser('export-overview-excel', parents=[fmt_parent], help='只读导出全工作区跨库总览与待处理清单 Excel')
    ov_xlsx.add_argument('--work', required=True)
    ov_xlsx.add_argument('--out', required=True, help='输出 .xlsx 文件路径')
    ov_xlsx.add_argument('--overwrite', action='store_true', help='允许覆盖已有目标文件')

    scr = sub.add_parser('export-script', parents=[fmt_parent], help='按有效版本成员只读生成 PT / Innovus 检查脚本（.csh，支持工作区自定义模板）')
    scr.add_argument('--work', required=True)
    scr.add_argument('--vendor')
    scr.add_argument('--library')
    scr.add_argument('--revision', help='可选：目标有效版本（默认取最新有效版）')
    scr.add_argument('--ip', dest='business_ip', help='多轨库可选：指定业务 IP 轨道')
    scr.add_argument('--template', default='pt_check', help='模板名称（默认 pt_check；内置 pt_check / innovus_check，可放 work/script_templates/ 覆写）')
    scr.add_argument('--output-dir', help='脚本内部运行输出目录（可选）')
    scr.add_argument('--out', help='输出 .csh 文件路径（省略时以 JSON 返回脚本内容）')
    scr.add_argument('--overwrite', action='store_true', default=False)
    scr.add_argument('--list-templates', action='store_true', default=False, help='仅列出可用脚本模板')

    path_facts = sub.add_parser('minimal-facts', parents=[fmt_parent], help='使用路径式 file_index 为指定文件构建 FileFacts')
    for name in ('work', 'vendor', 'library', 'view', 'path'): path_facts.add_argument('--' + name, required=True)
    select = path_facts.add_mutually_exclusive_group(required=True)
    select.add_argument('--version', help='精确交付版本')
    select.add_argument('--revision', help='有效版本')

    # --- 3. Effective Versions & Acceptance ---
    for acc_cmd, acc_help in (
        ('accept-revision', '显式人工采纳指定有效版本（更新 accepted_effective.json，与最新计算版本分离）'),
        ('rollback-acceptance', '显式将人工采纳指针回退到历史有效版本（不改写任何有效版本历史）'),
    ):
        acc = sub.add_parser(acc_cmd, parents=[fmt_parent], help=acc_help)
        for name in ('work', 'vendor', 'library', 'revision', 'reason'): acc.add_argument('--' + name, required=True)
        acc.add_argument('--ip', dest='business_ip', help='多轨库可选：指定业务 IP 轨道')
        acc.add_argument('--actor', default='cli')
    acc_st = sub.add_parser('acceptance-status', parents=[fmt_parent], help='只读查看库/轨道的最新计算版本与人工采纳版本状态（支持 --ip / --ip-type）')
    acc_st.add_argument('--work', required=True)
    acc_st.add_argument('--vendor'); acc_st.add_argument('--library')
    acc_st.add_argument('--ip', dest='business_ip', help='可选：指定业务 IP 轨道')
    acc_st.add_argument('--ip-type', help='可选：按 ip_type 聚合查看全部匹配轨道的采纳状态')

    for command in ('path-effective-preview', 'path-effective-apply'):
        operation = sub.add_parser(command, parents=[fmt_parent], help='预览或发布路径式有效版本变更')
        for name in ('work', 'vendor', 'library', 'operations'): operation.add_argument('--' + name, required=True)
        operation.add_argument('--ip', dest='business_ip')
        if command.endswith('apply'): operation.add_argument('--expected-parent', required=True)
    restore = sub.add_parser('path-effective-restore', parents=[fmt_parent], help='将历史成员组合恢复为新版本')
    for name in ('work', 'vendor', 'library', 'revision', 'expected-parent'): restore.add_argument('--' + name, required=True)
    restore.add_argument('--ip', dest='business_ip')
    context = sub.add_parser('path-check-context', parents=[fmt_parent], help='查询检查的有效成员与基线')
    for name in ('work', 'vendor', 'library', 'revision'): context.add_argument('--' + name, required=True)
    context.add_argument('--baseline')
    context.add_argument('--ip', dest='business_ip')
    preview_delivery = sub.add_parser('path-delivery-preview', parents=[fmt_parent], help='预览交付对当前有效成员的更新')
    for name in ('work', 'vendor', 'library', 'version'): preview_delivery.add_argument('--' + name, required=True)
    preview_delivery.add_argument('--ip', dest='business_ip')
    for command in ('path-delivery-exclude', 'path-delivery-include'):
        policy = sub.add_parser(command, parents=[fmt_parent], help='设置路径式交付是否参与后续有效版本更新')
        for name in ('work', 'vendor', 'library', 'version'): policy.add_argument('--' + name, required=True)
    for command, help_txt in (
        ('path-unadopted-ignore', '确认忽略最新交付中指定未纳入新文件的提醒（不改写 Effective）'),
        ('path-unadopted-unignore', '取消对指定未纳入新文件的忽略提醒'),
    ):
        uign = sub.add_parser(command, parents=[fmt_parent], help=help_txt)
        for name in ('work', 'vendor', 'library', 'view', 'path'): uign.add_argument('--' + name, required=True)

    # --- 4. Storage & Maintenance ---
    sstat = sub.add_parser('storage-stats', parents=[fmt_parent], help='只读统计 work 目录磁盘占用（区分权威历史与可重建缓存）')
    sstat.add_argument('--work', required=True); sstat.add_argument('--vendor'); sstat.add_argument('--library')
    cclean = sub.add_parser('cache-clean', parents=[fmt_parent], help='安全清理可重建缓存（默认 dry-run 演练，加 --apply 生效；绝不删除权威历史）')
    cclean.add_argument('--work', required=True); cclean.add_argument('--vendor'); cclean.add_argument('--library')
    cclean.add_argument('--no-excel', dest='clean_excel', action='store_false', default=True, help='保留已缓存单版本 Excel')
    cclean.add_argument('--orphan-facts', dest='clean_orphan_facts', action='store_true', default=False, help='同时清理孤儿共享事实池文件')
    cclean.add_argument('--clean-catalog', action='store_true', help='清理可重建的 SQLite 投影缓存（.catalog/projection.sqlite）')
    cclean.add_argument('--apply', action='store_true', help='确认执行清理（省略时仅演练预览）')
    crebuild = sub.add_parser('catalog-rebuild', parents=[fmt_parent], help='从不可变归档原子重建 SQLite 查询投影库（ADR-0002）')
    crebuild.add_argument('--work', required=True)
    crebuild.add_argument('--db', help='可选：覆盖 SQLite 投影库输出路径（NFS 环境可指向本机 SSD）')
    cquery = sub.add_parser('catalog-query', parents=[fmt_parent], help='通过 SQLite 查询投影快速检索全工作区大盘、检查规则、对象变更、Cell/Macro 或 Corner')
    cquery.add_argument('--work', required=True)
    cquery.add_argument('--summary', action='store_true', help='输出工作区按 IP 类型与规则维度的质量汇总')
    cquery.add_argument('--check-items', dest='check_items', action='store_true', help='按规则项（check_id / result）跨库筛选检查结果')
    cquery.add_argument('--changes', action='store_true', help='跨库查询跨版本对象变更 Delta（面积/Pin/模块变化）')
    cquery.add_argument('--objects', action='store_true', help='全局检索最新/已采纳有效版中的去重 Cell/Macro/Module/Subckt')
    cquery.add_argument('--corners', action='store_true', help='全局检索最新/已采纳有效版中的 View/Corner 文件（支持 ss+125c 组合词）')
    cquery.add_argument('--vendor')
    cquery.add_argument('--library')
    cquery.add_argument('--ip', dest='business_ip')
    cquery.add_argument('--ip-type', dest='ip_type')
    cquery.add_argument('--quality', help='按质检结论过滤（SCOPE_PASS / FAIL / PARTIAL / CORRUPT）')
    cquery.add_argument('--check-id', dest='check_id', help='配合 --check-items：按规则 ID 过滤（如 LEF_LIBERTY_PIN_MATCH）')
    cquery.add_argument('--result', help='配合 --check-items：按规则结论过滤（PASS / FAIL / INCONCLUSIVE）')
    cquery.add_argument('--object-name', dest='object_name', help='配合 --changes：按对象名模糊过滤')
    cquery.add_argument('--change-kind', dest='change_kind', help='配合 --changes：按变更类型过滤（如 size_um / PIN_ADDED）')
    cquery.add_argument('--object-type', dest='object_type', help='配合 --objects：按对象类型过滤（MACRO / CELL / MODULE / SUBCKT）')
    cquery.add_argument('--view', help='配合 --changes / --objects / --corners：按 View 过滤（LEF / LIBERTY / DB / VERILOG 等）')
    cquery.add_argument('--all-revisions', dest='all_revisions', action='store_true', help='包含非最新有效版或历史重复运行（默认仅最新）')
    cquery.add_argument('--q', help='模糊搜索关键词')
    cquery.add_argument('--limit', type=int, default=100)
    cquery.add_argument('--offset', type=int, default=0)
    layout_migration = sub.add_parser('path-migrate-layout', parents=[fmt_parent], help='安全迁移本库路径式归档至规范子目录')
    for name in ('work', 'vendor', 'library'): layout_migration.add_argument('--' + name, required=True)

    eport = sub.add_parser('export-portal', parents=[fmt_parent], help='增量生成静态总览门户（<work>/index.html + 各库详情HTML + 跨库检索 + Formal正式区，自动补齐缺失离线报告与Excel）')
    eport.add_argument('--work', required=True)
    eport.add_argument('--bundle-out', dest='bundle_out', help='可选：导出为独立可打包分发的静态目录（省略时默认就地更新 <work>/index.html）')
    eport.add_argument('--no-ensure-reports', dest='ensure_reports', action='store_false', default=True, help='仅链接已存在的离线 HTML/Excel，不自动补齐缺失报告')
    eport.add_argument('--force', action='store_true', default=False, help='忽略指纹缓存，强制全量重渲染全部轨道静态页')

    hygiene = sub.add_parser('audit-hygiene', parents=[fmt_parent], help='只读诊断 L1/L2/L3 健康状态（跨交付重名文件、重复 LEF MACRO、Latest 重影、排序冲突与水位线滞后）')
    hygiene.add_argument('--work', required=True)
    hygiene.add_argument('--vendor')
    hygiene.add_argument('--library')
    hygiene.add_argument('--ip', dest='business_ip', help='可选：仅诊断指定业务 IP 轨道（需配合 --vendor --library）')

    org_seq = sub.add_parser('organize-sequence', parents=[fmt_parent], help='受控调整交付顺序、排除交付、业务 IP 分轨或 Policy-A 无损归档重建（支持 --dry-run 影响预览）')
    for name in ('work', 'vendor', 'library'):
        org_seq.add_argument('--' + name, required=True)
    org_seq.add_argument('--order', help='逗号分隔的交付版本顺序列表（从旧到新，须遵守目录日期优先规则）')
    org_seq.add_argument('--excluded', help='逗号分隔的排除交付版本列表（留空字符串 "" 表示清空排除列表）')
    org_seq.add_argument('--ip-list', dest='ip_list', help='可选：逗号分隔的业务 IP 清单（传 "" 可退回单轨）')
    org_seq.add_argument('--tracks-json', dest='tracks_json', help='多轨模式轨道分配 JSON 字符串或 JSON 文件路径（{"IP1": ["v1", "v2"]}）')
    org_seq.add_argument('--allow-whole-package-multi-ip', dest='allow_whole_package_multi_ip', action='store_true', default=False, help='允许整包交付同时归属多个业务 IP')
    org_seq.add_argument('--rebuild-tracks', dest='rebuild_tracks', help='逗号分隔的待 Policy-A 无损归档重建轨道（单轨用 __single__；已签核轨道自动拦截）')
    org_seq.add_argument('--no-refresh', dest='refresh', action='store_false', default=True, help='仅更新配置与归档，暂不立即执行 L2+L3 级联刷新')
    org_seq.add_argument('--dry-run', dest='dry_run', action='store_true', default=False, help='只读演练与影响预览，不写入任何文件')
    org_seq.add_argument('--actor', default='cli')

    # Low-level path-mode helpers kept callable without cluttering main help
    inventory = sub.add_parser('inventory-roots')
    inventory.add_argument('--raw-root', action='append', help='RAW 根目录，可重复指定'); inventory.add_argument('--nl-root'); inventory.add_argument('--output', required=True)
    inventory.add_argument('--nl-version')
    for name in ('raw', 'formal', 'index'):
        group = inventory.add_mutually_exclusive_group()
        group.add_argument('--' + name, dest='update_' + name, action='store_true', default=None)
        group.add_argument('--no-' + name, '--skip-' + name, dest='update_' + name, action='store_false')
    auto = inventory.add_mutually_exclusive_group()
    auto.add_argument('--auto-effective', dest='auto_effective', action='store_true', default=None)
    auto.add_argument('--no-auto-effective', dest='auto_effective', action='store_false')
    inventory.add_argument('--vendor'); inventory.add_argument('--library')
    init = sub.add_parser('minimal-effective-init')
    for name in ('work', 'vendor', 'library', 'formal'): init.add_argument('--' + name, required=True)
    init.add_argument('--include', action='append')
    update = sub.add_parser('minimal-effective-update')
    for name in ('work', 'vendor', 'library', 'operations'): update.add_argument('--' + name, required=True)
    simple_index = sub.add_parser('minimal-index-refresh')
    for name in ('work', 'vendor', 'library'): simple_index.add_argument('--' + name, required=True)
    simple_query = sub.add_parser('minimal-index-query')
    for name in ('work', 'vendor', 'library', 'view', 'path'): simple_query.add_argument('--' + name, required=True)
    simple_query.add_argument('--revision'); simple_query.add_argument('--version')
    return p


def _parse_plugins_arg(raw):
    if raw is None:
        return None
    items = [x.strip() for x in raw.split(',') if x.strip()]
    if not items:
        raise ValueError('--plugins 不能为空')
    return items


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def _initialize_work(work, config_path=None):
    from ai_lib_qor.versions.store import locked, write_atomic

    root = Path(work).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    destination = root / 'path_sources.json'
    with locked(root):
        if destination.is_symlink() or (destination.exists() and not destination.is_file()):
            raise ValueError('path_sources.json 必须是普通文件')
        created = not destination.exists()
        if created:
            config = read(Path(config_path).expanduser()) if config_path else {
                'raw_roots': [],
                'nl_root': '',
                'nl_version': '',
                'workbench': {'host': '127.0.0.1', 'port': 5050},
            }
            if not isinstance(config, dict) or not isinstance(config.get('libraries', {}), dict):
                raise ValueError('来源配置必须是 JSON 对象，libraries 必须是对象')
            from ai_lib_qor.versions.store import validate
            validate(config, 'path_sources')
            write_atomic(destination, config, immutable=True)
    return {'state': 'CREATED' if created else 'UNCHANGED', 'work': str(root), 'config': str(destination)}


def run(a):
    if a.command == 'init-work':
        return _initialize_work(a.work, a.config)
    work_dir = getattr(a, 'work', None) or getattr(a, 'output', None)
    if work_dir:
        from ai_lib_qor.application.plugin_loader import load_configured_plugins
        load_configured_plugins(work_dir)
    if a.command == 'refresh':
        from ai_lib_qor.application.path_refresh import refresh_all
        return refresh_all(
            a.work, a.raw_root, a.nl_root, nl_version=a.nl_version, raw=a.raw, formal=a.formal,
            auto_effective=a.auto_effective, update_index=a.update_index,
            auto_init_from_formal=a.auto_init_from_formal, force_verify=a.force_verify,
            verify_raw=a.verify_raw, vendor=a.vendor, library=a.library,
            business_ip=a.business_ip, strict_partition=a.strict_partition, actor='cli',
        )
    if a.command == 'refresh-sources':
        from ai_lib_qor.application.path_refresh import refresh_l1
        return refresh_l1(
            a.work, a.raw_root, a.nl_root, nl_version=a.nl_version, raw=a.raw, formal=a.formal,
            verify_raw=a.verify_raw, vendor=a.vendor, library=a.library, actor='cli',
        )
    if a.command == 'refresh-effective':
        from ai_lib_qor.application.path_refresh import refresh_l2
        return refresh_l2(
            a.work,
            auto_init_from_formal=a.auto_init_from_formal,
            vendor=a.vendor,
            library=a.library,
            business_ip=a.business_ip,
            strict_partition=a.strict_partition,
            actor='cli',
        )
    if a.command == 'refresh-index':
        from ai_lib_qor.application.path_refresh import refresh_l3
        return refresh_l3(a.work, force_verify=a.force_verify, vendor=a.vendor, library=a.library, actor='cli')
    if a.command == 'partition-ips':
        from ai_lib_qor.application.ip_partition import partition_library_ips
        from ai_lib_qor.application.minimal_file_index import index_manifest_matches, refresh_index
        from ai_lib_qor.application.path_refresh import _target_libraries
        if bool(a.vendor) != bool(a.library):
            raise ValueError('供应商和库必须同时指定或同时省略')
        if a.vendor:
            if a.refresh_index:
                matched, _ = index_manifest_matches(a.work, a.vendor, a.library, fast=False)
                if not matched:
                    refresh_index(a.work, a.vendor, a.library)
            return partition_library_ips(a.work, a.vendor, a.library, dry_run=a.dry_run)
        results = []
        for v, lib, _ in _target_libraries(a.work):
            if a.refresh_index:
                matched, _ = index_manifest_matches(a.work, v, lib, fast=False)
                if not matched:
                    refresh_index(a.work, v, lib)
            res = partition_library_ips(a.work, v, lib, dry_run=a.dry_run)
            if res['is_multi_track']:
                results.append(res)
        return {
            'work': str(Path(a.work).resolve()),
            'state': 'NEEDS_REVIEW' if any(r['state'] == 'NEEDS_REVIEW' for r in results) else 'SUCCEEDED',
            'count': len(results),
            'partitions': results,
        }
    if a.command == 'partition-audit':
        from ai_lib_qor.application.ip_partition import audit_library_partition
        from ai_lib_qor.application.path_refresh import _target_libraries
        if bool(a.vendor) != bool(a.library):
            raise ValueError('供应商和库必须同时指定或同时省略')
        if a.vendor:
            return audit_library_partition(a.work, a.vendor, a.library)
        audits = []
        for v, lib, _ in _target_libraries(a.work):
            res = audit_library_partition(a.work, v, lib)
            if res['is_multi_track']:
                audits.append(res)
        return {
            'work': str(Path(a.work).resolve()),
            'count': len(audits),
            'has_issues': any(r['has_issues'] for r in audits),
            'audits': audits,
        }
    if a.command == 'delivery-coverage':
        from ai_lib_qor.application.path_query import delivery_coverage
        return delivery_coverage(a.work, a.vendor, a.library, a.version)
    if a.command == 'pair-views':
        from ai_lib_qor.application.view_pairing import analyze_view_pairing, upsert_view_pairing_rule
        if a.remove_pair_id:
            return upsert_view_pairing_rule(
                a.work, a.vendor, a.library,
                action='remove',
                pair_id=a.remove_pair_id,
                expected_fingerprint=a.expected_fingerprint,
                actor='cli',
            )
        if a.confirm or a.ignore:
            return upsert_view_pairing_rule(
                a.work, a.vendor, a.library,
                action='confirm' if a.confirm else 'ignore',
                liberty_selector={'match_by': a.liberty_match, 'value': a.liberty_value},
                lef_selector={'match_by': a.lef_match, 'value': a.lef_value},
                business_ip=a.business_ip,
                source='manual',
                reason=a.reason,
                expected_fingerprint=a.expected_fingerprint,
                actor='cli',
            )
        return analyze_view_pairing(
            a.work, a.vendor, a.library,
            business_ip=a.business_ip,
            save_needs_review=bool(a.sync_review),
            actor='cli',
        )
    if a.command == 'path-tracks':
        from ai_lib_qor.application.path_query import PathDataQuery
        return PathDataQuery(a.work).list_tracks(
            vendor=a.vendor,
            library=a.library,
            ip_type=a.ip_type,
            business_ip=a.business_ip,
        )
    if a.command == 'refresh-status':
        from ai_lib_qor.application.path_refresh import refresh_status
        return refresh_status(a.work, limit=a.limit)
    if a.command == 'check-pending':
        from ai_lib_qor.application.path_batch import check_pending
        return check_pending(
            a.work,
            vendor=a.vendor,
            library=a.library,
            business_ip=a.business_ip,
            ip_type=a.ip_type,
            delivery=a.delivery,
            render_excel=a.excel,
            rerun=a.rerun,
            include_outdated=a.include_outdated,
            plugins=_parse_plugins_arg(a.plugins),
            limit=a.limit,
        )
    if a.command in ('accept-revision', 'rollback-acceptance', 'acceptance-status'):
        from ai_lib_qor.application.path_acceptance import accept_revision, acceptance_status, acceptance_summary_by_ip_type, rollback_acceptance
        if a.command == 'acceptance-status':
            if a.ip_type or not (a.vendor and a.library):
                if bool(a.vendor) != bool(a.library):
                    raise ValueError('供应商和库必须同时指定或同时省略')
                return acceptance_summary_by_ip_type(
                    a.work,
                    ip_type=a.ip_type,
                    vendor=a.vendor,
                    library=a.library,
                    business_ip=a.business_ip,
                )
            return acceptance_status(a.work, a.vendor, a.library, business_ip=a.business_ip)
        if a.command == 'accept-revision':
            return accept_revision(a.work, a.vendor, a.library, a.revision, actor=a.actor, reason=a.reason, business_ip=a.business_ip)
        return rollback_acceptance(a.work, a.vendor, a.library, a.revision, actor=a.actor, reason=a.reason, business_ip=a.business_ip)
    if a.command == 'storage-stats':
        from ai_lib_qor.application.path_storage import storage_stats
        return storage_stats(a.work, vendor=a.vendor, library=a.library)
    if a.command == 'cache-clean':
        from ai_lib_qor.application.path_storage import clean_cache
        return clean_cache(
            a.work,
            clean_excel=a.clean_excel,
            clean_orphan_facts=a.clean_orphan_facts,
            clean_catalog=a.clean_catalog,
            dry_run=not a.apply,
            vendor=a.vendor,
            library=a.library,
        )
    if a.command == 'catalog-rebuild':
        from ai_lib_qor.application.catalog_projection import rebuild_catalog
        return rebuild_catalog(a.work, db_path=Path(a.db) if a.db else None)
    if a.command == 'catalog-query':
        from ai_lib_qor.application.catalog_projection import (
            query_catalog_check_items,
            query_catalog_checks,
            query_catalog_corners,
            query_catalog_object_changes,
            query_catalog_objects,
            query_catalog_summary,
        )
        latest_only = not bool(getattr(a, 'all_revisions', False))
        if a.summary:
            return query_catalog_summary(a.work)
        if getattr(a, 'check_items', False):
            return query_catalog_check_items(
                a.work,
                check_id=a.check_id,
                result=a.result,
                vendor=a.vendor,
                library=a.library,
                business_ip=a.business_ip,
                latest_only=latest_only,
                q=a.q,
                limit=a.limit,
                offset=a.offset,
            )
        if getattr(a, 'changes', False):
            return query_catalog_object_changes(
                a.work,
                object_name=a.object_name or a.q,
                change_kind=a.change_kind,
                view=a.view,
                vendor=a.vendor,
                library=a.library,
                business_ip=a.business_ip,
                latest_only=latest_only,
                limit=a.limit,
                offset=a.offset,
            )
        if getattr(a, 'objects', False):
            return query_catalog_objects(
                a.work,
                q=a.q or a.object_name,
                object_type=a.object_type,
                view=a.view,
                vendor=a.vendor,
                library=a.library,
                business_ip=a.business_ip,
                latest_only=latest_only,
                limit=a.limit,
                offset=a.offset,
            )
        if getattr(a, 'corners', False):
            return query_catalog_corners(
                a.work,
                q=a.q,
                view=a.view,
                vendor=a.vendor,
                library=a.library,
                business_ip=a.business_ip,
                latest_only=latest_only,
                limit=a.limit,
                offset=a.offset,
            )
        return query_catalog_checks(
            a.work,
            vendor=a.vendor,
            library=a.library,
            business_ip=a.business_ip,
            quality=a.quality,
            ip_type=a.ip_type,
            q=a.q,
            limit=a.limit,
            offset=a.offset,
        )
    if a.command == 'path-delivery-preview':
        from ai_lib_qor.application.minimal_effective import preview_delivery
        return preview_delivery(a.work, a.vendor, a.library, a.version, business_ip=a.business_ip)
    if a.command in ('path-delivery-exclude', 'path-delivery-include'):
        from ai_lib_qor.application.path_config import set_version_excluded
        return set_version_excluded(a.work, a.vendor, a.library, a.version, a.command == 'path-delivery-exclude')
    if a.command in ('path-unadopted-ignore', 'path-unadopted-unignore'):
        from ai_lib_qor.application.path_config import set_unadopted_ignored
        return set_unadopted_ignored(a.work, a.vendor, a.library, a.view, a.path, a.command == 'path-unadopted-ignore')
    if a.command == 'path-migrate-layout':
        from ai_lib_qor.application.library_layout_migration import migrate_library_layout
        return migrate_library_layout(a.work, a.vendor, a.library)
    if a.command == 'export-portal':
        from ai_lib_qor.reporting.static_portal import build_static_portal
        return build_static_portal(
            a.work,
            ensure_reports=bool(a.ensure_reports),
            bundle_out=a.bundle_out,
            force=bool(a.force),
        )
    if a.command == 'audit-hygiene':
        from ai_lib_qor.application.l_hygiene import audit_effective_hygiene
        return audit_effective_hygiene(a.work, vendor=a.vendor, library=a.library, business_ip=a.business_ip)
    if a.command == 'organize-sequence':
        from ai_lib_qor.application.l_hygiene import preview_sequence_plan
        from ai_lib_qor.application.sequence_organizer import apply_sequence_plan

        def _csv_list(raw):
            if raw is None:
                return None
            return [x.strip() for x in raw.split(',') if x.strip()]

        tracks_obj = None
        if a.tracks_json:
            cand_p = Path(a.tracks_json)
            if cand_p.is_file():
                tracks_obj = json.loads(cand_p.read_text(encoding='utf-8'))
            else:
                tracks_obj = json.loads(a.tracks_json)
        order_list = _csv_list(a.order)
        excluded_list = _csv_list(a.excluded)
        ip_list_val = _csv_list(a.ip_list)
        rebuild_list = _csv_list(a.rebuild_tracks)
        if a.dry_run:
            return preview_sequence_plan(
                a.work,
                a.vendor,
                a.library,
                order=order_list,
                tracks=tracks_obj,
                ip_list=ip_list_val,
                excluded=excluded_list,
                rebuild_tracks=rebuild_list,
                allow_whole_package_multi_ip=bool(a.allow_whole_package_multi_ip),
            )
        return apply_sequence_plan(
            a.work,
            a.vendor,
            a.library,
            order=order_list,
            tracks=tracks_obj,
            ip_list=ip_list_val,
            excluded=excluded_list,
            rebuild_tracks=rebuild_list,
            allow_whole_package_multi_ip=bool(a.allow_whole_package_multi_ip),
            refresh=bool(a.refresh),
            actor=a.actor,
        )
    if a.command == 'path-check-context':
        from ai_lib_qor.application.path_query import PathDataQuery
        result = PathDataQuery(a.work).get_check_context(a.vendor, a.library, a.revision, baseline=a.baseline, business_ip=a.business_ip)
        return {key: value for key, value in result.items() if key != 'index'}
    if a.command in ('path-effective-preview', 'path-effective-apply', 'path-effective-restore'):
        from ai_lib_qor.application.minimal_effective import apply_update, preview_update, restore_revision
        args = (a.work, a.vendor, a.library)
        if a.command == 'path-effective-preview':
            return preview_update(*args, read(a.operations), business_ip=a.business_ip)
        if a.command == 'path-effective-apply':
            return apply_update(*args, read(a.operations), expected_parent=a.expected_parent, actor='cli', business_ip=a.business_ip)
        return restore_revision(*args, a.revision, expected_parent=a.expected_parent, actor='cli', business_ip=a.business_ip)
    if a.command in ('minimal-check-revision', 'minimal-check-library'):
        from ai_lib_qor.application.minimal_checks import run_library, run_revision
        from ai_lib_qor.reporting.check_renderer import render_excel_from_check, render_overall_excel_rows
        plugins = _parse_plugins_arg(a.plugins)
        if a.command == 'minimal-check-revision':
            if len(a.revision) != 1:
                raise ValueError('单版本检查必须恰好指定一个版本')
            return run_revision(
                a.work, a.vendor, a.library, a.revision[0],
                baseline=a.baseline, business_ip=a.business_ip, plugins=plugins, render=not a.no_excel,
                single_renderer=render_excel_from_check,
                verify_full_hash=bool(getattr(a, 'verify_full_hash', False)),
            )
        return run_library(
            a.work, a.vendor, a.library,
            revisions=a.revision, business_ip=a.business_ip, rerun=a.rerun, plugins=plugins,
            render_single_excel=not a.no_single_excel,
            single_renderer=render_excel_from_check,
            overall_renderer=render_overall_excel_rows,
        )
    if a.command == 'minimal-render-excel':
        from ai_lib_qor.reporting.check_renderer import render_excel_from_check, render_excel_from_formal_check
        fn = render_excel_from_formal_check if str(a.check).startswith('formal_check_') else render_excel_from_check
        return {'state': 'SUCCEEDED', 'excel': fn(a.work, a.vendor, a.library, a.check, a.out)}
    if a.command == 'formal-health':
        from ai_lib_qor.application.formal_health import evaluate_library_formal_health, read_formal_issue_page, summarize_workspace_formal_health
        from ai_lib_qor.application.path_query import PathDataQuery
        if a.issue:
            if not a.nl_version or a.vendor or a.library:
                raise ValueError('待办证据需要 --nl-version，库范围由 --issue 指定')
            return read_formal_issue_page(a.work, a.nl_version, a.issue, a.page)
        if bool(a.vendor) != bool(a.library):
            raise ValueError('--vendor 和 --library 必须同时指定或同时省略')
        if a.vendor:
            try:
                idx = PathDataQuery(a.work).index(a.vendor, a.library)
            except (OSError, ValueError):
                idx = None
            rev = a.revision or ((idx.get('revisions') or [None])[-1] if isinstance(idx, dict) else None)
            return evaluate_library_formal_health(
                a.work, a.vendor, a.library, index=idx, revision=rev, nl_version=a.nl_version,
            )
        return summarize_workspace_formal_health(a.work, nl_version=a.nl_version)
    if a.command == 'check-formal':
        from ai_lib_qor.application.formal_checks import run_formal_check, run_formal_stage_checks
        from ai_lib_qor.reporting.check_renderer import render_excel_from_formal_check
        plugins = _parse_plugins_arg(a.plugins)
        if a.all_libraries:
            bmode = 'auto' if (a.baseline_snapshot_id in (None, 'auto', '__prev_snapshot__')) else 'none'
            return run_formal_stage_checks(
                a.work,
                nl_version=a.nl_version,
                baseline_mode=bmode,
                only_pending=not bool(a.force_all),
                plugins=plugins,
                reuse_raw=bool(a.reuse_raw),
                trust_raw_stat=a.trust_raw_stat,
                render=not a.no_excel,
                single_renderer=render_excel_from_formal_check,
            )
        if not a.vendor or not a.library:
            raise ValueError('单库 check-formal 必须指定 --vendor 和 --library（或使用 --all-libraries 批量体检整阶段）')
        return run_formal_check(
            a.work,
            a.vendor,
            a.library,
            nl_version=a.nl_version,
            snapshot_id=a.snapshot_id,
            baseline_snapshot_id=a.baseline_snapshot_id,
            business_ip=a.business_ip,
            plugins=plugins,
            reuse_raw=bool(a.reuse_raw),
            trust_raw_stat=a.trust_raw_stat,
            render=not a.no_excel,
            single_renderer=render_excel_from_formal_check,
        )
    if a.command == 'formal-catalog':
        from ai_lib_qor.application.formal_catalog import (
            build_formal_filelist,
            build_formal_stage_overview,
            query_formal_assets,
        )
        from ai_lib_qor.reporting.formal_excel import render_formal_stage_catalog_excel
        if a.excel_out:
            ov = build_formal_stage_overview(a.work, nl_version=a.nl_version)
            assets = query_formal_assets(a.work, nl_version=ov.get('nl_version'), include_external=False, limit=None)
            render_formal_stage_catalog_excel(ov, assets, a.excel_out)
            return {
                'nl_version': ov.get('nl_version'),
                'excel': str(Path(a.excel_out).resolve()),
                'libraries': ov['totals']['libraries'],
                'files': assets['matched_count'],
            }
        if a.filelist_out:
            txt, res = build_formal_filelist(
                a.work,
                nl_version=a.nl_version,
                q=a.q,
                vendor=a.vendor,
                library=a.library,
                view=a.view,
                corner=a.corner,
                macro=a.macro,
            )
            out_p = Path(a.filelist_out)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(txt, encoding='utf-8')
            return {
                'nl_version': res.get('nl_version'),
                'filelist': str(out_p.resolve()),
                'matched_count': res['matched_count'],
            }
        if any((a.q, a.vendor, a.library, a.view, a.corner, a.macro)):
            return query_formal_assets(
                a.work,
                nl_version=a.nl_version,
                q=a.q,
                vendor=a.vendor,
                library=a.library,
                view=a.view,
                corner=a.corner,
                macro=a.macro,
            )
        return build_formal_stage_overview(a.work, nl_version=a.nl_version)
    if a.command == 'export-overview-excel':
        from ai_lib_qor.reporting.work_overview_excel import render_work_overview_excel
        return render_work_overview_excel(a.work, a.out, overwrite=a.overwrite)
    if a.command == 'export-script':
        from ai_lib_qor.reporting.eda_scripts import export_eda_script, list_script_templates, render_eda_script
        if a.list_templates:
            return {'work': str(Path(a.work).resolve()), 'templates': list_script_templates(a.work)}
        if not a.vendor or not a.library:
            raise ValueError('导出脚本必须指定 --vendor 和 --library（或传 --list-templates）')
        if a.out:
            return export_eda_script(
                a.work,
                a.vendor,
                a.library,
                a.revision,
                a.out,
                template=a.template,
                business_ip=a.business_ip,
                output_dir=a.output_dir,
                overwrite=a.overwrite,
            )
        return render_eda_script(
            a.work,
            a.vendor,
            a.library,
            a.revision,
            template=a.template,
            business_ip=a.business_ip,
            output_dir=a.output_dir,
        )
    if a.command == 'minimal-facts':
        from ai_lib_qor.application.minimal_facts import build_facts
        return build_facts(a.work, a.vendor, a.library, a.view, a.path, version=a.version, revision=a.revision)
    if a.command in ('minimal-index-refresh', 'minimal-index-query'):
        from ai_lib_qor.application.minimal_file_index import query_path, refresh_index
        if a.command == 'minimal-index-refresh':
            return refresh_index(a.work, a.vendor, a.library)
        return query_path(a.work, a.vendor, a.library, a.view, a.path, revision=a.revision, version=a.version)
    if a.command in ('minimal-effective-init', 'minimal-effective-update'):
        from ai_lib_qor.application.minimal_effective import initialize_from_formal, update_effective
        if a.command == 'minimal-effective-init':
            include = None
            if a.include is not None:
                if any('=' not in x for x in a.include):
                    raise ValueError('成员选择格式应为 VIEW=相对路径')
                include = [tuple(x.split('=', 1)) for x in a.include]
            return initialize_from_formal(a.work, a.vendor, a.library, a.formal, include=include, actor='cli')
        return update_effective(a.work, a.vendor, a.library, read(a.operations), actor='cli')
    if a.command == 'inventory-roots':
        from ai_lib_qor.sources.config_reader import raw_root_values
        from ai_lib_qor.application.path_config import load_path_config, update_options
        from ai_lib_qor.application.path_refresh import _complete_legacy_build
        from ai_lib_qor.sources.root_inventory import build_from_roots
        config = load_path_config(a.output)
        options = update_options(config, **{key: getattr(a, key) for key in ('update_raw', 'update_formal', 'update_index', 'auto_effective')})
        return build_from_roots(
            a.raw_root if a.raw_root is not None else raw_root_values(config),
            a.nl_root or config.get('nl_root'),
            a.output,
            nl_version=a.nl_version or config.get('nl_version'),
            vendor=a.vendor,
            library=a.library,
            post_inventory_hook=_complete_legacy_build,
            **options,
        )
    raise ValueError(f'不支持的命令: {a.command}')


def main():
    try:
        args = parser().parse_args()
        result = run(args)
        fmt = getattr(args, 'sub_format', None) or getattr(args, 'output_format', 'json')
        print(format_table(args.command, result) if fmt == 'table' else json.dumps(result, ensure_ascii=False, indent=2))
        if args.command == 'check-pending':
            if result.get('error_count', 0):
                return 1
            if result.get('failed_checks_total', 0):
                return 2
            return 0
        if args.command in ('refresh', 'refresh-index', 'refresh-effective', 'inventory-roots') and (
            result.get('indexes_failed', 0) or result.get('effective_failed', 0)
        ):
            return 1
        if args.command == 'inventory-roots' and result.get('effective_pending', 0) and any('自动发布' in x for x in result.get('warnings', [])):
            return 1
        if result.get('state') in ('FAILED', 'PARTIAL'):
            return 1
    except (OSError, ValueError, KeyError, ImportError) as e:
        print(f'错误: {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
