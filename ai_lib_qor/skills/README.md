# `ai_lib_qor` QoR 审查剧本（Skills）热插拔指南

本目录存放「QoR 质量审查顾问」所使用的领域审查剧本。新增或修改剧本**无需修改任何 Python 或前端 JS 代码**，保存后刷新页面即可自动出现在「QoR 顾问」下拉框与快捷入口中。

---

## 1. 如何零代码添加一个新 Skill？

选择以下任一位置新建文件夹与 `SKILL.md`：
- **仓库内置通用剧本**：`ai_lib_qor/skills/<skill-id>/SKILL.md`
- **工作区/项目私有剧本（推荐，不污染主仓库）**：`<work>/skills/<skill-id>/SKILL.md`（若 `<skill-id>` 与内置同名，优先使用工作区版本）

在 `SKILL.md` 文件顶部写 4 行标准 Frontmatter 元数据，下方写明审查步骤、分级标准与输出格式即可：

```markdown
---
title: 模拟 IP 交付专项核查
order: 50
summary: 针对 PLL/SerDes/ADC 重点复核版图尺寸、CDL 子电路与引脚变更
quick_prompt: 请按模拟 IP 准入清单复核当前版本的 Macro 尺寸、引脚变更与网表差异。
---

# Skill: analog-ip-checklist

## 核查步骤
1. 调用 `get_release_comparison_summary` 检查 `LEF_MACRO_DIFF` 尺寸与引脚变动。
2. 调用 `get_check_diff_detail` 复核 `LEF_LIBERTY_PIN_MATCH` 与 `CDL`/`VERILOG` 差异。

## 判定标准与输出格式
- ...
```

### Frontmatter 字段说明
| 字段 | 必填 | 说明 |
| :--- | :--- | :--- |
| `title` | 是 | 显示在 Web 侧边栏下拉框和快捷按钮上的中文名 |
| `summary` | 否 | 剧本简介（鼠标悬停提示与 API 列表返回） |
| `quick_prompt` | 否 | 填入后自动在侧边栏底部生成对应的快捷审查按钮 |
| `order` | 否 | 排序权重（数字越小越靠前，默认 `100`） |

---

## 2. 剧本中可调用的 11 个零扫描 L1 只读工具

- `query_library_status`：库版本、最新检查结论、工具过期状态、采纳指针与配对摘要
- `get_release_comparison_summary`：来源变化 vs 实质内容变化、解析覆盖盲区、去重聚合后的异常根因桶与对象变更
- `get_check_diff_detail`：指定检查报告的 `FAIL`/`INCONCLUSIVE` 明细、`findings` 与解析失败文件
- `get_pvt_inventory_summary`：按 Process/Voltage/Temp/RC 筛选 `.lib`/`.db` Corner 统计表
- `get_formal_alignment_summary`：Formal (NL) 软链健康度与有效版本对齐差异
- `get_file_index_summary`：分页查询 `file_index.json` 文件清单
- `get_needs_review_items`：待人工复核的 LEF↔Liberty 配对项与多 IP 分轨待审项
- `get_script_template_content`：只读查看内置或 `work/script_templates/` 下的 EDA 脚本模板源码与 CAS 指纹
- `list_library_documents`：列出本版有效成员中可读的 PDF / TXT / MD / README / Release Notes / Errata 文档
- `search_library_documents`：跨本版文档（含 PDF 文本层）按关键词检索命中行与上下文摘录
- `read_library_document`：分段读取指定已索引文档正文（PDF 支持按页码范围提取）

---

## 3. 黄金分界线：何时加 Skill，何时加检查插件？

- **需要解析新文件格式或执行精确数值/引脚比对**（例如 LEF↔Verilog 端口核对、PG Pin 一致性、解析 PrimeTime/Innovus 日志）→ 新增 **确定性检查插件（`checks/` Layer 3）**，保证 0 幻觉、可落盘留痕；
- **需要综合已有检查结果做工程研判、风险分级、团队 Checklist 或生成特定格式报告** → 新增 **`skills/<skill-id>/SKILL.md`（Layer 6）** 即可。
