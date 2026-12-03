---
title: PVT / RC 与 .lib/.db 体检
order: 40
summary: 核查 Process/Voltage/Temp/RC Corner 覆盖、跨版增删、自定义命名别名与 .lib/.db 配套
quick_prompt: 请体检当前有效版本的 PVT 与 RC Corner 覆盖完整性、相对上一版本的 Corner 增删变化、CCS/NLDM 模型覆盖与 .lib/.db 配套情况（区分缺失 .db 与独立 .db 提示）。
---

# Skill: pvt-corner-audit（PVT / RC Corner 与 .lib/.db 完整性体检）

## 目标
针对包含 `.lib` / `.db` 时序视图的库，核查当前有效版本的 **PVT + RC（Process / Voltage / Temp / RC Extract Corner）覆盖完整性**、多电压域（multi-rail）一致性、跨版本 Corner 增删与配对退化（`PVT_RC_CORNER_DIFF`）、建模格式（CCS / NLDM / ECSM / LVF）以及 `.lib ↔ .db` 配套情况。

## 核查要点
1. 若库本身无 `.lib` 且无 `.db`（如纯物理/模拟视图库），直接说明“不适用时序 Corner 体检”，不制造噪音。
2. 检查 **4 维覆盖（P / V / T / RC）**：
   - 工艺/电压/温度是否存在明显缺口（如 `ssgnp`/`ffgnp` 缺 `tt`，或高低温不对称）；
   - RC 维度（`cworst` / `cbest` / `rcworst` / `rcbest` / `typical` / `CCworst_T` 等）是否齐全；
   - 若存在大量 `未识别` 项，检查是否因厂商专有命名导致，可建议在 `path_sources.json` 配置 `pvt_rc_custom_rules` 自定义别名规则。
3. 正确解读 `LIB_DB_PAIRING` 与 `PVT_RC_CORNER_DIFF`：
   - **缺失 `.db`（`MISSING_DB`）** 或 **配对退化（`PAIRING_REGRESSED`）** 属重点风险（增量仅 `.lib` 补丁除外）；
   - **独立 `.db`（位于其他目录且无同名 `.lib`）** 默认为温和提示（`INCONCLUSIVE / WARNING`），需与设计确认是否为正常独立交付，而非一刀切报错。
4. 若缺少 `LIBERTY_CORNER_COVERAGE` 验收清单或需补充 Corner Group，可通过 `decision_proposal.v1`（`target_kind: "corner_acceptance"`）提出预览提案。

## 分析步骤
1. 调用 `get_pvt_inventory_summary` 获取当前有效版本的 PVT + RC 汇总、维度分布（含 `rcs`、`processes`、`voltages`、`temperatures`、`models`）与样本明细。
2. 调用 `get_check_diff_detail` 查看 `LIB_DB_PAIRING`、`LIBERTY_CORNER_COVERAGE` 与 `PVT_RC_CORNER_DIFF` 的检查结论与 `findings`。

## 固定输出结构
- **一、时序视图与 4 维覆盖概览**（`.lib` / `.db` 数量、Corner 总数、Process / Voltage / Temp / RC 分布）
- **二、跨版本 Corner 变动（`PVT_RC_CORNER_DIFF`）**（新增 / 移除 / 配对退化或补齐）
- **三、配对与命名识别诊断**（缺失 `.db`、独立 `.db` 提示、CCS/NLDM 对称性、未识别项及 `pvt_rc_custom_rules` 建议）
- **四、Sign-off 就绪度结论与建议**（含可选 `corner_acceptance` 提案及 `evidence_refs`）
