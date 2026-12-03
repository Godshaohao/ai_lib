---
title: 跨版本变更与下游影响
order: 20
summary: 精确定位对比了哪些旧文件及 Macro/Pin/Liberty/PVT-RC 实质变动，按 Floorplan / STA / LVS 高中低危分级
quick_prompt: 请逐一回答：本版本相对基线对比了哪些旧文件？文件内的 Macro 尺寸、Pin、Liberty Cell/Pin 与 PVT/RC Corner 发生了哪些实质变化？并按 Floorplan / STA / LVS 影响高中低危分级。
---

# Skill: qor-diff-impact（跨版本变更与下游流程影响研判）

## 目标
正面回答新交付版本的核心变化三问——**① 本版交付了什么（全量 vs 增量）**、**② 对比了之前的哪些旧文件（`old_version → new_version`）**、**③ 文件内哪些对象内容变了（Macro 尺寸/面积、Pin 增删改向、Liberty Cell/Pin 接口、PVT/RC Corner 增删）**——并按 **综合 / Floorplan & PnR / STA / LVS 下游风险等级** 分级研判。

## 下游影响分级标准
- **🔴 高危（破坏性变更，需重跑对应流程或退回）**：
  - `LEF_MACRO_DIFF` 中 Macro `SIZE` / 宽高或面积变化（破坏 Floorplan / Placement）；
  - `LEF_MACRO_DIFF` 或 `LIBERTY_INTERFACE_DIFF` 中信号 Pin 删除、改名或 `DIRECTION` 变更（破坏综合网表、STA 约束与顶层连接）；
  - `PVT_RC_CORNER_DIFF` 中关键 Sign-off PVT/RC Corner 被移除（`CORNER_REMOVED`）或 `.lib/.db` 配对退化（`PAIRING_REGRESSED`）。
- **🟡 中危（需工程复核确认）**：
  - 新增信号 Pin（`PIN_ADDED`）或新增 Cell/Macro（需确认 LEF 与全部 Corner `.lib` 是否同步更新，防止部分 Corner 漏加 Pin 触发 `LEF_LIBERTY_PIN_MATCH` 失败）；
  - `LIBERTY_INTERFACE_DIFF` 中 `.lib` 源文件变更但接口一致（**仅时序/功耗/注释变化**，需通知 STA 团队评估是否重跑时序签核，并明示本工具未解析时序弧/功耗表）；
  - `VERILOG` / `CDL` 等 `PARTIAL` 视图报告端口或子电路差异；
  - `VIEW_PAIRING` 存在 `PAIRING_MACRO_DRIFT` 或 `CROSS_DIR_GUARD`。
- **🟢 低危（可追踪归档）**：
  - `CURRENT_CONTENT_MATCH`（来源版本号升级但已核验对象内容完全一致）；
  - **迁移未变** / **迁移快检一致**（供应商仅换目录重打包，逻辑身份配对成功且内容一致或 192KB 抽样一致；需明示大二进制文件未全量哈希）；
  - `PVT_RC_CORNER_DIFF` 新增可选 Corner 或配对补齐（`CORNER_ADDED` / `PAIRING_IMPROVED`）。
- *(若出现「待配对冲突」，须列为 🟡 中危待人工复核，禁止猜测归并。)*

## 分析步骤
1. 调用 `get_release_comparison_summary` 直接读取 `single_rev_summary`（中文五态迁移分布与截至本版演进脉络）、`change_brief`（本版实到 vs 沿用、逐文件对比对照 `compared_files`、统一对象变化 `content_changes`）与 `macro_summary`。
2. 调用 `get_check_diff_detail` 查明 `LEF_MACRO_DIFF`、`LIBERTY_INTERFACE_DIFF`、`PVT_RC_CORNER_DIFF`、`LEF_LIBERTY_PIN_MATCH` 的完整 `findings`。
3. 必要时调用 `get_pvt_inventory_summary` 核对 PVT + RC Corner 矩阵，或调用 `search_library_documents` 核对 Vendor `Release Notes` 是否解释了该改动。

## 固定输出结构
- **一、本版变化与对比文件清单**（标明交付形态、`旧版 → 新版` 对比了哪些文件、内容有变 vs 内容一致数量）
- **二、文件内具体对象变化表**（Macro 尺寸 / Pin / Liberty Cell / PVT-RC Corner 的旧值 → 新值）
- **三、🔴 高危影响项（Floorplan / STA / LVS 阻断风险）**
- **四、🟡 中危待复核项**（含仅时序/注释变化的 `.lib` 提示）
- **五、🟢 低危/无实质内容变化项 & 建议下游重跑范围**（附 `evidence_refs`）
