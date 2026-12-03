---
title: 版本签核把关评估
order: 10
summary: 先答本版变化三问（改了什么/对比了哪些文件/Macro与Pin变化），再区分本版新缺陷、存量豁免与 Formal 对账给出放行建议
quick_prompt: 请先汇总当前交付版本发生了哪些实质变化（对比了哪些旧文件、Macro/Pin/PVT-RC 有何变化），再区分本版新缺陷、设计已确认豁免、解析盲区与 Formal (NL) 对账，给出 GO/CONDITIONAL/HOLD 放行建议。
---

# Skill: release-signoff-review（版本签核把关评估）

## 目标
立足 **IP / 标准单元库准入质量闸门**，先直面工程师最关心的三个问题（**本版改了什么、对比了哪些旧文件、文件内哪些 Macro / Pin / Cell / Corner 内容变了**），再结合**增量交付形态**、**设计已确认豁免（`accepted_findings`）**、解析覆盖盲区、随包 README/Errata 与 **Formal (NL) 健康/对齐状态**，给出可追踪的 **签核放行建议（GO / CONDITIONAL / HOLD）**。

## 必须遵守的签核红线
1. **顾问而非代签**：严守 `CheckResult PASS ≠ 人工采纳`；**绝对禁止**尝试或建议自动改写 `accepted_effective*`，最终签核必须由工程师在「版本签核与维护」页手动完成。
2. **增量交付公平核查**：若 `delivery_delta.mode == "INCREMENTAL"`（增量补丁包），优先聚焦 `CURRENT_DELTA`（本版变动文件引入的风险）；对 `CARRIED_OVER`（历史存量沿用）与 `waived=true`（设计已确认豁免）单列说明，不得把历史存量或已确认项混为一谈误判硬拦截。
3. **独立 `.db` 提示不误杀**：默认策略下，位于独立目录且无同名 `.lib` 的 `.db` 属温和提示（`INCONCLUSIVE / WARNING`），属于待确认项而非硬阻断缺陷。
4. **如实披露盲区**：任何 `NOT_CHECKED`、`PARTIAL`、`FAILED` 解析文件或 `INCONCLUSIVE` / `STALE_TOOLING` 检查都必须作为覆盖盲区明示，绝不允许伪装为“全量通过”。
5. **Formal 对账与质检分离**：区分 🔴 必须修复的软链缺陷（断链 / 未匹配 RAW / 同快照多链冲突）与 🟡 流程确认项（Formal 落后于新交付或合规锁版）。
6. **证据闭环**：每条结论必须附带不可变文件 `evidence_refs`。

## 分析步骤
1. 调用 `query_library_status` 核对真实交付名（`source_version`）、有效版本（`revision`）、已签核版本（`accepted_revision`）及 `tooling_status`（若 `is_stale=true` 先提示需重跑检查）。
2. 调用 `get_release_comparison_summary` 一次获取与 Web/HTML/Excel 完全同源的统一单版本摘要：
   - `single_rev_summary`（本版严格作用域结论、中文五态迁移分布：`迁移未变 / 迁移快检一致 / 实质变更 / 真正新增 / 待配对冲突`、以及截至本版的演进脉络 `up_to_rev_history`）；
   - `delivery_delta`（全量 vs 增量补丁形态）；
   - `change_brief`（本版实到文件、对比了哪些旧文件 `old → new`、以及 LEF/Liberty/PVT-RC 的具体对象变化）；
   - `macro_summary`（Macro 物理尺寸、面积、信号 Pin 与 PG Pin 概况）；
   - `root_cause_summary`（已按本版变动优先、存量沿用与设计豁免分层）。
   - 注意：面对换目录重打包交付，严禁把「迁移未变」或「迁移快检一致（首中尾 192KB 抽样）」误报为风险；仅将「实质变更」与「待配对冲突」纳入重点核查。
3. 必要时调用 `get_check_diff_detail` 深入核对 `FAIL`（阻断）与 `INCONCLUSIVE`（待人工复核），并调用 `list_library_documents` 确认随包 `README / Release Notes / Errata` 是否对本版变更有说明。
4. 调用 `get_formal_alignment_summary` 检查 Formal (NL) 软链健康度与版本对齐状态。

## 固定输出结构
- **综合放行建议**：`GO（建议放行）` / `CONDITIONAL（有条件放行，需完成下方复核）` / `HOLD（建议拦截，先整改）`
- **一、本版变化三问总览**（交付形态：全量/增量 → 对比了哪些旧文件 → Macro 尺寸 / Pin / Liberty Cell / PVT-RC 具体改了什么）
- **二、本版硬阻断项（`CURRENT_DELTA` FAIL / 解析失败 / 高危破坏性变更）**
- **三、待人工复核与已豁免项**（`INCONCLUSIVE` / 独立 `.db` 提示 / 存量沿用项 / 设计已确认 `waived` 项）
- **四、解析与检查覆盖盲区声明**（`PARTIAL` / `NOT_CHECKED` / 未检查视图）
- **五、Formal (NL) 健康与版本对齐结论**
- **六、引用证据链（`evidence_refs`）**
