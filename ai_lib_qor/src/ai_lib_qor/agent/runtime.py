"""Tool-use loop runtime (`stream_agent_chat`) with step caps, L1 auto-exec, and L2 proposal interception."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Iterator

from .config import load_agent_config
from .llm_client import call_llm
from .playbooks import load_playbook
from .proposals import preview_proposal
from .tools import TOOL_SCHEMAS, run_l1_tool

_PROPOSE_TOOL_SCHEMA: dict[str, Any] = {
    'name': 'propose_decision',
    'level': 'L2_PROPOSAL',
    'description': (
        '生成一份结构化 decision_proposal.v1 变更提案并在前端展示 Diff 确认卡片（绝不静默落盘）。'
        '支持 target_kind：view_pairing / library_config / ip_partition / corner_acceptance / workspace_skill（沉淀 work/skills/ 剧本）/ script_template（微调 work/script_templates/ EDA 导出模板）。'
        '严禁修改 src/ 源码、不可变历史或 accepted_effective。'
    ),
    'parameters': {
        'type': 'object',
        'required': ['proposal'],
        'properties': {
            'proposal': {'type': 'object'},
        },
    },
}


def _build_system_prompt(playbook_content: str, context: dict[str, Any]) -> str:
    ctx_json = json.dumps(context, ensure_ascii=False)
    return (
        '你是 ai_lib_qor IP/库质量工作台的「QoR 质量审查与签核顾问」（LibQoR Advisor）。\n'
        '你必须遵守以下两类边界与硬性原则：\n'
        '1. **运行态能力**：读取已保存检查报告（含当前打开的 check_name）、索引、PVT/RC 与 Formal 对账并附 evidence_refs；'
        '支持通过 `list_library_documents` / `search_library_documents` / `read_library_document` 零扫描查阅当前有效版本随包交付的 PDF、TXT、README、Release Notes、Errata 与 Datasheet 文档并据此作答；'
        '通过 `propose_decision` 提交配置/配对提案、`workspace_skill`（沉淀团队审查经验到 work/skills/）或 `script_template`（微调 work/script_templates/ 导出脚本，不在 Web 机执行外部 EDA 命令）。\n'
        '2. **核心代码改造红线**：若问题需要修改 Python 检查插件/解析器/CLI/Web 界面，**绝不伪装已改源码**，而是输出清晰的「研发修改工单」（涉及文件、复现路径、样本与期望判定）交给开发态 Coding Agent。\n'
        '3. **状态分离铁律**：CheckResult PASS ≠ 人工采纳，严禁尝试修改 accepted_effective 或历史不可变文件；未解析/部分解析盲区必须如实披露。\n'
        '4. 回答使用简洁清晰的中文 Markdown，结论先行，证据可复核。\n\n'
        f'当前页面上下文：{ctx_json}\n\n'
        f'当前领域剧本：\n{playbook_content.strip()}\n'
    )


def _offline_diagnostic_reply(work: Path, context: dict[str, Any], message: str, playbook_id: str) -> Iterator[dict[str, Any]]:
    vendor = str(context.get('vendor') or '').strip()
    library = str(context.get('library') or '').strip()
    business_ip = str(context.get('business_ip') or '').strip() or None
    revision = str(context.get('revision') or '').strip() or None
    check_name = str(context.get('check_name') or '').strip() or None
    evidence: list[str] = []

    if vendor and library:
        try:
            base_args = {'vendor': vendor, 'library': library, 'business_ip': business_ip}
            rev_args = {**base_args, **({'revision': revision} if revision else {})}
            chk_args = {**rev_args, **({'check_name': check_name} if check_name else {})}

            def _call_step(step_no: int, tool_name: str, args: dict[str, Any]):
                yield {'event': 'tool_call', 'step': step_no, 'tool': tool_name, 'args': args}
                res = run_l1_tool(work, tool_name, args)
                evidence.extend(res.get('evidence_refs') or ())
                yield {'event': 'tool_result', 'step': step_no, 'tool': tool_name, 'result': res}
                return res

            st_gen = _call_step(1, 'query_library_status', base_args)
            st = None
            try:
                while True:
                    yield next(st_gen)
            except StopIteration as stop:
                st = stop.value

            rc_gen = _call_step(2, 'get_release_comparison_summary', chk_args)
            rc = None
            try:
                while True:
                    yield next(rc_gen)
            except StopIteration as stop:
                rc = stop.value

            chk = st.get('latest_check') or {}
            summary = rc.get('summary') or {}
            pcov = rc.get('parse_coverage') or {}
            pcounts = pcov.get('counts') or {}
            buckets = rc.get('issue_buckets') or []
            changes = rc.get('content_changes') or []
            pdiffs = rc.get('partial_diffs') or []
            lines: list[str] = []

            msg_low = str(message or '').casefold()
            is_doc_intent = playbook_id == 'doc-qa-assistant' or any(
                kw in msg_low for kw in ('pdf', 'readme', 'txt', 'release note', 'release_note', 'errata', 'datasheet', '文档', '手册', '变更说明', '说明文件', '已知问题')
            )

            if is_doc_intent:
                doc_list_gen = _call_step(3, 'list_library_documents', rev_args)
                doc_list = None
                try:
                    while True:
                        yield next(doc_list_gen)
                except StopIteration as stop:
                    doc_list = stop.value
                docs_found = doc_list.get('documents') or []
                lines.append(f'### 交付文档离线检索与导读（`{vendor} / {library}` · `{doc_list.get("revision") or st.get("latest_revision")}`）')
                if not docs_found:
                    lines.append('- 当前有效版本索引中未发现可读的 PDF / TXT / README / Release Notes 文档。')
                else:
                    lines.append(
                        f'- 共索引可读文档 **{doc_list.get("total_documents", len(docs_found))}** 份'
                        f'（PDF {doc_list.get("pdf_count", 0)} 份 · 文本/README {doc_list.get("text_count", 0)} 份）：'
                    )
                    for d in docs_found[:8]:
                        lines.append(f'  - `{d["relative_path"]}`（`{d["kind"]}` · 版本 `{d.get("version") or "—"}`）')
                    # Extract a targeted search keyword from user message if present
                    import re as _re
                    stop_words = {'pdf', 'readme', 'txt', '文档', '说明', '查看', '读取', '总结', '当前', '版本', '一下', '请问', '有哪些', '什么'}
                    raw_toks = [t for t in _re.findall(r'[A-Za-z0-9_.-]{2,}|[\u4e00-\u9fff]{2,}', message or '') if t.casefold() not in stop_words]
                    if raw_toks:
                        q_str = ' '.join(raw_toks[:4])
                        srch_gen = _call_step(4, 'search_library_documents', {**rev_args, 'query': q_str})
                        srch = None
                        try:
                            while True:
                                yield next(srch_gen)
                        except StopIteration as stop:
                            srch = stop.value
                        if srch.get('matches'):
                            lines.append(f'- **关键词 `{q_str}` 命中摘录（{srch.get("matched_documents", 0)} 份文档）**：')
                            for m in (srch.get('matches') or [])[:4]:
                                lines.append(f'  - **`{m["relative_path"]}`**（`{m.get("version") or "—"}`，共命中 {m.get("total_hits", 0)} 处）：')
                                for h in (m.get('hits') or [])[:2]:
                                    lines.append(f'    > L{h["line_no"]}: {h["excerpt"]}')
                        else:
                            # Fall back to previewing top priority README/PDF
                            top_doc = docs_found[0]
                            rd_gen = _call_step(5, 'read_library_document', {**rev_args, 'relative_path': top_doc['relative_path'], 'max_chars': 1200})
                            rd = None
                            try:
                                while True:
                                    yield next(rd_gen)
                            except StopIteration as stop:
                                rd = stop.value
                            lines.append(f'- 关键词 `{q_str}` 未直接命中；已摘录优先文档 `{top_doc["relative_path"]}` 开头内容：')
                            if rd.get('content'):
                                lines.append(f'```text\n{rd["content"][:900]}\n```')
                            elif rd.get('note'):
                                lines.append(f'  - {rd["note"]}')
                    else:
                        top_doc = docs_found[0]
                        rd_gen = _call_step(4, 'read_library_document', {**rev_args, 'relative_path': top_doc['relative_path'], 'max_chars': 1200})
                        rd = None
                        try:
                            while True:
                                yield next(rd_gen)
                        except StopIteration as stop:
                            rd = stop.value
                        lines.append(f'- **优先文档摘要预览（`{top_doc["relative_path"]}` · `{rd.get("extract_backend")}`）**：')
                        if rd.get('content'):
                            lines.append(f'```text\n{rd["content"][:900]}\n```')
                        elif rd.get('note'):
                            lines.append(f'  - {rd["note"]}')
            elif playbook_id == 'pvt-corner-audit':
                pvt_gen = _call_step(3, 'get_pvt_inventory_summary', rev_args)
                pvt = None
                try:
                    while True:
                        yield next(pvt_gen)
                except StopIteration as stop:
                    pvt = stop.value
                ps = pvt.get('summary') or {}
                facets = pvt.get('facets') or {}
                lines.append(f'### PVT 与 .lib/.db 完整性离线体检（`{vendor} / {library}` · `{pvt.get("revision") or st.get("latest_revision")}`）')
                if not pvt.get('has_timing_views'):
                    lines.append('- 当前有效版本不含 `.lib` 或 `.db` 时序视图，不适用时序 Corner 体检。')
                else:
                    lines.append(f'- 时序文件：`.lib` {ps.get("lib_files", 0)} 份 / `.db` {ps.get("db_files", 0)} 份，共识别 **{ps.get("total_corners", 0)}** 个 Corner（配对完整 {ps.get("paired_corners", 0)} · 仅 `.lib` {ps.get("lib_only_corners", 0)} · 仅 `.db` {ps.get("db_only_corners", 0)}）')
                    lines.append(f'- 维度覆盖：Process={facets.get("processes") or []}；Voltage={facets.get("voltages") or []}；Temp={facets.get("temperatures") or []}；RC={facets.get("rcs") or []}')
            elif playbook_id == 'formal-nl-reconcile':
                fa_gen = _call_step(3, 'get_formal_alignment_summary', rev_args)
                fa = None
                try:
                    while True:
                        yield next(fa_gen)
                except StopIteration as stop:
                    fa = stop.value
                al = fa.get('alignment') or {}
                ac = al.get('counts') or {}
                obs = fa.get('observation') or {}
                lines.append(f'### Formal (NL) 基线对账离线评估（`{vendor} / {library}` · `{fa.get("revision")}`）')
                lines.append(f'- Formal 健康度：**{fa.get("health_text")}**（NL 版本 `{fa.get("active_nl_version") or "无"}` · 全区未解析/异常 {obs.get("workspace_unresolved_count", 0)} 项）')
                lines.append(f'- 与有效版对齐：**{al.get("status_text")}**（对齐 {ac.get("aligned", 0)} · 漂移 {ac.get("drifted", 0)} · NL 缺失 {ac.get("missing_in_nl", 0)} · 未验证 {ac.get("unverified", 0)}）')
            elif playbook_id == 'vendor-issue-brief':
                lines.append(f'### Vendor 缺陷反馈单草稿（`{vendor} / {library}` · `{rc.get("revision")}`）')
                if not buckets and not pcov.get('failed_files'):
                    lines.append('- 当前检查报告无 `FAIL` / `INCONCLUSIVE` 或解析失败文件，暂无需向供应商提单的异常项。')
                else:
                    p0 = [b for b in buckets if b.get('result') == 'FAIL']
                    p1 = [b for b in buckets if b.get('result') == 'INCONCLUSIVE']
                    lines.append(f'- **P0 必改硬缺陷（{len(p0)} 类根因，解析失败 {len(pcov.get("failed_files") or [])} 个文件）**：')
                    for b in p0[:6]:
                        samp = (b.get('samples') or [{}])[0]
                        lines.append(f'  - `{b["check_id"]}` / `{b["diff_type"]}` × {b["count"]} 处（示例：`{samp.get("object_name") or samp.get("path") or ""}` — {samp.get("detail") or ""}）')
                    if p1:
                        lines.append(f'- **P1 待供应商确认项（{len(p1)} 类根因）**：')
                        for b in p1[:6]:
                            samp = (b.get('samples') or [{}])[0]
                            lines.append(f'  - `{b["check_id"]}` / `{b["diff_type"]}` × {b["count"]} 处（示例：`{samp.get("object_name") or samp.get("path") or ""}`）')
            elif playbook_id == 'qor-diff-impact':
                lines.append(f'### 跨版本变更与下游影响离线研判（`{vendor} / {library}` · `{rc.get("revision")}` vs `{rc.get("baseline") or "无基线"}`）')
                lines.append(f'- 来源变动文件：`{summary.get("files_with_new_source", 0)}` 个；**已确认实质内容变化：`{summary.get("files_with_confirmed_content_change", 0)}` 个**；对象级变更记录：`{rc.get("content_changes_count", 0)}` 条；部分解析视图差异：`{rc.get("partial_diff_count", 0)}` 项')
                if changes:
                    lines.append('- 🔴/🟡 实质对象差异样本：')
                    for ch in changes[:6]:
                        lines.append(f'  - `{ch.get("view")}` `{ch.get("object_name")}`.{ch.get("attribute")}: `{ch.get("old_value")}` → `{ch.get("new_value")}`')
                if pdiffs:
                    lines.append('- 🟡 部分解析（Verilog/CDL）差异样本：')
                    for pd in pdiffs[:4]:
                        lines.append(f'  - `{pd.get("view")}` `{pd.get("path")}`（{pd.get("baseline_version")} → {pd.get("version")}）')
            else:
                # Default: release-signoff-review or ops
                fa_gen = _call_step(3, 'get_formal_alignment_summary', rev_args)
                fa = None
                try:
                    while True:
                        yield next(fa_gen)
                except StopIteration as stop:
                    fa = stop.value
                fc = int(summary.get('failed_checks', 0))
                ic = int(summary.get('inconclusive_checks', 0))
                ff = int(summary.get('failed_files', 0))
                stale = bool((chk.get('tooling_status') or {}).get('is_stale'))
                if not rc.get('has_check') or fc > 0 or ff > 0 or stale:
                    verdict = 'HOLD（建议先拦截整改或重跑过期检查）'
                elif ic > 0 or pcounts.get('NOT_CHECKED', 0) > 0:
                    verdict = 'CONDITIONAL（有条件放行，需完成人工复核并确认覆盖盲区）'
                else:
                    verdict = 'GO（检查范围内无阻断项，可交由工程师人工签核）'
                lines.append(f'### 版本签核把关离线评估（`{vendor} / {library}` · `{rc.get("revision") or st.get("latest_revision")}`）')
                lines.append(f'- **综合放行建议**：**{verdict}**（当前已签核：`{rc.get("accepted_revision") or "尚未签核"}`）')
                lines.append(f'- **质量与阻断**：失败 `{fc}` · 无法判定 `{ic}` · 解析失败 `{ff}` · 工具/配对过期：`{"是" if stale else "否"}`')
                lines.append(f'- **实质变更**：来源更新 `{summary.get("files_with_new_source", 0)}` 个，实质内容变化 `{summary.get("files_with_confirmed_content_change", 0)}` 个（对象级变更 `{rc.get("content_changes_count", 0)}` 条）')
                lines.append(f'- **解析覆盖盲区**：已解析 `{pcounts.get("PARSED", 0)}` / 未检查 `{pcounts.get("NOT_CHECKED", 0)}` / 失败 `{pcounts.get("FAILED", 0)}`（未检查视图：{pcov.get("not_checked_views") or "无"}）')
                lines.append(f'- **Formal (NL) 对齐**：{(fa.get("alignment") or {}).get("status_text") or "尚无快照"}（{fa.get("health_text")}）')

            lines.append('')
            lines.append('> 当前为**离线确定性快诊模式**（零外网依赖）；如需按 `skills/*/SKILL.md` 做大模型深度研判，请在上方「模型配置」接入内网 LLM 接口。')
            yield {'event': 'delta', 'text': '\n'.join(lines)}
        except (OSError, ValueError) as exc:
            yield {'event': 'delta', 'text': f'当前处于离线模式；读取当前库 QoR 摘要失败：{exc}。请选择具体 IP 库或在「模型配置」接入内网 LLM。'}
    else:
        yield {
            'event': 'delta',
            'text': (
                '当前为**离线 QoR 审查模式**。\n'
                '- 进入任意具体 IP 库页面后，点击下方快捷入口即可生成 **版本签核把关 / 跨版本影响 / Vendor 缺陷单 / PVT 体检** 离线快诊。\n'
                '- 若内网已部署 OpenAI 兼容或 Anthropic 接口，可在「模型配置」填入地址与模型名开启实时流式深度审查。'
            ),
        }
    yield {'event': 'done', 'mode': 'offline', 'steps': 0, 'evidence_refs': sorted(set(evidence))}


def stream_agent_chat(
    work: str | Path,
    *,
    message: str,
    context: dict[str, Any] | None = None,
    history: list[dict[str, Any]] | None = None,
    playbook: str = 'release-signoff-review',
    llm_caller: Callable[..., dict[str, Any]] | None = None,
) -> Iterator[dict[str, Any]]:
    """Run bounded tool-use agent loop yielding structured SSE event dicts."""
    work_path = Path(work)
    ctx = dict(context or {})
    cfg = load_agent_config(work_path)

    try:
        pb = load_playbook(playbook, work=work_path)
    except ValueError:
        pb = load_playbook('release-signoff-review', work=work_path)

    yield {
        'event': 'meta',
        'mode': cfg['mode'] if llm_caller is None else 'live',
        'provider': cfg['provider'],
        'model': cfg['model'],
        'playbook': pb['id'],
        'max_steps': cfg['max_steps'],
    }

    if llm_caller is None and not cfg['configured']:
        yield from _offline_diagnostic_reply(work_path, ctx, message, pb['id'])
        return

    caller = llm_caller or call_llm
    all_tools = [*TOOL_SCHEMAS, _PROPOSE_TOOL_SCHEMA]
    messages: list[dict[str, Any]] = [
        {'role': 'system', 'content': _build_system_prompt(pb['content'], ctx)},
    ]
    for item in (history or [])[-12:]:
        role = str(item.get('role') or '')
        content = str(item.get('content') or '')
        if role in ('user', 'assistant') and content:
            messages.append({'role': role, 'content': content})
    messages.append({'role': 'user', 'content': message})

    max_steps = int(cfg.get('max_steps') or 8)
    collected_evidence: set[str] = set()
    final_steps = 0

    for step in range(1, max_steps + 1):
        final_steps = step
        buffered_deltas: list[str] = []

        def _on_delta(txt: str) -> None:
            buffered_deltas.append(txt)

        try:
            resp = caller(cfg, messages, all_tools, stream_cb=_on_delta)
        except Exception as exc:
            yield {'event': 'error', 'error': str(exc)}
            return

        for chunk_txt in buffered_deltas:
            yield {'event': 'delta', 'text': chunk_txt}
        if not buffered_deltas and resp.get('content'):
            yield {'event': 'delta', 'text': str(resp['content'])}

        tool_calls = resp.get('tool_calls') or []
        if not tool_calls:
            yield {'event': 'done', 'mode': 'live', 'steps': final_steps, 'evidence_refs': sorted(collected_evidence)}
            return

        messages.append({
            'role': 'assistant',
            'content': resp.get('content') or '',
            'tool_calls': [
                {
                    'id': tc['id'],
                    'type': 'function',
                    'function': {
                        'name': tc['name'],
                        'arguments': json.dumps(tc.get('arguments') or {}, ensure_ascii=False),
                    },
                }
                for tc in tool_calls
            ],
        })

        for tc in tool_calls:
            tname = str(tc.get('name') or '')
            targs = tc.get('arguments') if isinstance(tc.get('arguments'), dict) else {}
            # Fill scope defaults from page context if model omitted vendor/library/check_name
            if tname not in ('propose_decision', 'get_script_template_content'):
                if not targs.get('vendor') and ctx.get('vendor'):
                    targs = {**targs, 'vendor': ctx['vendor']}
                if not targs.get('library') and ctx.get('library'):
                    targs = {**targs, 'library': ctx['library']}
                if not targs.get('business_ip') and ctx.get('business_ip'):
                    targs = {**targs, 'business_ip': ctx['business_ip']}
                if tname in ('get_check_diff_detail', 'get_release_comparison_summary') and not targs.get('check_name') and ctx.get('check_name'):
                    targs = {**targs, 'check_name': ctx['check_name']}

            yield {'event': 'tool_call', 'step': step, 'tool': tname, 'args': targs}

            if tname == 'propose_decision':
                prop_obj = targs.get('proposal') if isinstance(targs.get('proposal'), dict) else targs
                try:
                    prev = preview_proposal(work_path, prop_obj)
                    for ref in prev.get('evidence_refs') or ():
                        collected_evidence.add(str(ref))
                    # L2 interception: NEVER auto-apply; yield proposal card for human confirmation!
                    yield {'event': 'proposal', 'step': step, 'proposal': prop_obj, 'preview': prev}
                    tool_out = {'status': 'AWAITING_HUMAN_CONFIRMATION', 'preview': prev}
                except (OSError, ValueError) as exc:
                    tool_out = {'error': f'提案校验失败: {exc}'}
                yield {'event': 'tool_result', 'step': step, 'tool': tname, 'result': tool_out}
            else:
                try:
                    tool_out = run_l1_tool(work_path, tname, targs)
                    for ref in tool_out.get('evidence_refs') or ():
                        collected_evidence.add(str(ref))
                except (OSError, ValueError) as exc:
                    tool_out = {'error': str(exc)}
                yield {'event': 'tool_result', 'step': step, 'tool': tname, 'result': tool_out}

            messages.append({
                'role': 'tool',
                'tool_call_id': tc['id'],
                'name': tname,
                'content': json.dumps(tool_out, ensure_ascii=False, separators=(',', ':')),
            })

    yield {
        'event': 'delta',
        'text': f'\n\n> 已达到单轮最大工具调用步数上限（{max_steps} 步），已安全熔断停止。',
    }
    yield {'event': 'done', 'mode': 'live', 'steps': final_steps, 'limit_reached': True, 'evidence_refs': sorted(collected_evidence)}
