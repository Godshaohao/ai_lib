---
title: Vendor 缺陷反馈单
order: 30
summary: 按根因去重聚合本版新缺陷与历史存量，剔除设计已确认豁免项，生成可直发 Foundry/IP 团队的反馈单
quick_prompt: 请按根因去重汇总当前版本的异常检查项（区分本版新引入 vs 历史存量，单列设计已确认豁免项与独立 .db 提示），生成可直接发给 Foundry / IP Vendor 的缺陷反馈单。
---

# Skill: vendor-issue-brief（Vendor / IP 缺陷反馈单生成）

## 目标
将 `ai_lib_qor` 检查出的 `FAIL`、`FAILED` 解析错误与关键 `INCONCLUSIVE` 问题，按**根因去重聚合**（绝不把 50 个 PVT/RC Corner 的重复报错贴 50 遍），并区分 **本版新引入（`CURRENT_DELTA`）**、**历史存量遗留（`CARRIED_OVER`）** 与 **设计已确认豁免（`waived`）**，生成可直接发送给 Foundry / IP Vendor / 内部 IP 团队的高信噪比缺陷反馈单。

## 编写原则
1. **按根因聚合**：同一 Macro/Pin 在多个 PVT/RC Corner 下重复出现的缺失或方向冲突，合并为一条 Issue 并注明“影响 N 个 Corner（示例路径 2~3 个）”。
2. **严分新旧与豁免**：
   - 优先突出 **`本版新引入 (CURRENT_DELTA)`** 问题（尤其是增量补丁只改了部分 Corner 导致 LEF 与其余未更新 Corner 的 `.lib` 出现 Pin 不一致）；
   - **`设计已确认豁免 (accepted_findings / waived)`** 项不得混入 P0 必改列表，在文末单列“内部已确认豁免，本次无需反馈”即可。
3. **区分“硬缺陷”与“需确认项”**：
   - `P0 硬缺陷`：`MISSING_CELL`、`MISSING_PIN`、`DIRECTION_MISMATCH`、`MISSING_DB`（非独立目录场景）、`CORNER_REMOVED`、文件语法损坏（`FAILED`）；
   - `P1 待供应商确认`：非 `internal` 的 `EXTRA_PIN`、多份同名 LEF 变体冲突（`VARIANT_PIN_CONFLICT`）、**独立目录 `.db` 无对应 `.lib` 的温和提示**（不得误标 P0）。
4. **每条必须可复现**：包含真实交付版本号、相对路径、对象名（Macro/Cell/Pin/Corner）、旧值/新值或冲突详情、以及明确期望修复动作。

## 分析步骤
1. 调用 `query_library_status` 确认 Vendor、Library、真实交付版本号与最新有效版本。
2. 调用 `get_release_comparison_summary` 获取 `delivery_delta`、`change_brief`、`root_cause_summary`（含 `delta_scope` 与 `waived` 标记）与 `issue_buckets`。
3. 调用 `get_check_diff_detail`（`only_issues=True`）补齐代表性文件样本与精确报错详情；必要时调用 `search_library_documents` 检查 `Errata / Release Notes` 是否已将某问题列为已知限制。

## 固定输出结构
- **反馈单标题 & 交付元数据**（Vendor / Library / Delivery Version / Effective Revision / 全量或增量形态）
- **P0 必改缺陷清单（本版新引入优先）**（编号表格：Issue / 归属(本版或存量) / 影响范围 / 具体文件与对象证据 / 期望修复）
- **P1 需供应商澄清项**（`EXTRA_PIN` 性质、独立 `.db` 说明、变体取舍、与 Errata 核对）
- **已由内部设计确认豁免项（仅供留痕，不发外部）**
- **内部证据索引（`evidence_refs`）**
