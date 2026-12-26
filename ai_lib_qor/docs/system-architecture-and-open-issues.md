# `ai_lib_qor` 系统架构全景与待解决问题分析

> **文档日期**：2026-12-01
> **代码事实基线**：`ai_lib_qor/` 本地源码（**42 个测试文件、237 项单元测试全绿**，8 层单向 DAG 守卫 0 违规，0 UTF-8 BOM）
> **核心定位**：面向 IC 设计 / IP 库交付准入的**文件权威型 QoR 质量闸门（Library QoR Gate）**——确定性数据链内核 + 显性决策槽 + 无头热插拔 QoR 质量审查顾问

---

## 一、总体框架：严格 8 层单向 DAG 模块化单体

`ai_lib_qor` 采用**零第三方数据库、零重型 AI 框架、文件权威驱动**的模块化单体架构。全部源码按职责严格划分为 **8 个单向依赖层级（Rank 0 → Rank 7）**，由全 AST 静态守卫（`tests/test_architecture_p0_p2.py` 与 `.agents/skills/ai-lib-check-extender/scripts/verify_extension.py`）强制保障**零向上导入**且 **`agent/` 严禁导入 `flask` 或 `workbench`**。

![ai_lib_qor 8 层单向 DAG 与可信数据链架构图](assets/arch_8layer_dag.jpg)

### 8 层模块职责与核心清单

| 层级 | 包路径 | 核心职责与关键模块 | 关键约束 / 边界 |
| :--- | :--- | :--- | :--- |
| **L0** | `versions/` | 内核态 `fcntl.flock`（运行时锁序校验：先库锁后根锁）、12 份 JSON Schema 校验 + 热点高速校验器（`fast_validate.py`）、运行时取消与进度原语（`runtime.py`） | 最底层基础设施，零上层依赖 |
| **L1** | `sources/` | 只读扫描 RAW 交付目录与 Formal (NL) 软链（`root_inventory.py`）、交付排序与时间溯源（`minimal_delivery.py`）、受控 5 子目录布局（`layout.py`） | **物理层零感知业务 IP**；不读取 `.gds`/`.db` 二进制内容 |
| **L2** | `facts/` | 流式 EDA 接口解析器注册表（`registry.py`）：**LEF 2.6**（支持 `OUTPUT TRISTATE`）、**Liberty `standalone-interface-4`**（支持 `type()`/`bus()`、`bundle()/members()`、`pin(A,B)`、晚声明 `direction`）、**Verilog / CDL / SPICE**（`PARTIAL`） | 物理文件按 SHA-256 共享解析事实，跨轨道/跨版本免重解析 |
| **L3** | `checks/` | 6 个内置可插拔检查插件（`path_plugins.py` + `checks/plugins/`）：`LEF_LIBERTY_PIN_MATCH`、`LEF_MACRO_DIFF`、`VERILOG_PARTIAL_DIFF`、`NETLIST_PARTIAL_DIFF`、`LIB_DB_PAIRING`、`LIBERTY_CORNER_COVERAGE`，以及 0 扫描 PVT/Corner 统计 | 严禁导入 `application/`；部分解析或歧义绝不伪装为 `PASS` |
| **L4** | `application/` | 核心业务编排与权威存储：多业务 IP 文件级混装分轨（`ip_partition.py`，ADR-0005）、L2 有效版本演化与人工采纳分离（`minimal_effective.py`、`path_acceptance.py`）、`view_pairing.json` 显性配对槽（`view_pairing.py`）、SHA-256 共享池（`facts_pool.py`）、10 表可重建 SQLite WAL 读投影（`catalog_projection.py`）、Formal 对账与健康体检（`formal_health.py`、`formal_checks.py`）、统一查询与批量增量检查（`path_query.py`、`path_batch.py`） | 打开页面/只读查询**绝不扫描 RAW**；SQLite 仅作可重建读缓存，JSON 始终为唯一真相源 |
| **L5** | `reporting/` | 数据持久化与报表渲染解耦：单版/多轨/全工作区 Excel（`excel.py`、`overall_excel.py`、`timeline_excel.py`、`work_overview_excel.py`）、自包含离线 HTML（`html_report.py`）、PT / Innovus `.csh` 脚本模板渲染器（`eda_scripts.py`，支持 `work/script_templates/` 热覆盖） | 纯只读消费已保存 JSON 报告 |
| **L6** | `agent/` | 无头 **QoR 质量审查顾问**内核（零 Flask 依赖、零第三方 LLM SDK）：安全配置（`config.py`，`0600`）、热插拔剧本加载器（`playbooks.py`，Frontmatter + `work/skills/`）、8 个零扫描 16 KB 截断 L1 只读工具（`tools.py`）、共享 JSONL 会话与保留淘汰（`sessions.py`）、永久审查纪要（`review_notes.py`）、CAS 两阶段提案引擎（`proposals.py`）、标准库流式 LLM 客户端（`llm_client.py`）与带步数熔断工具循环（`runtime.py`） | 严禁导入 Flask；严禁改 `src/`、不可变历史或 `accepted_effective*`；Web 机不执行外部 EDA 工具 |
| **L7** | `workbench/` | Flask 模块化 Web 工作台（`path_app.py`、`routes_{pages,actions,api,agent}.py`）、子进程后台任务队列（`jobs.py`、`job_worker.py`）、mtime 签名内存读缓存（`read_cache.py`）、可折叠懒挂载 SSE 侧边栏（`agent_sidecar.{js,css}`）与大库服务端分页（HTML `< 350 KB`） | 默认本机回环 + 客户端/Host 白名单 + 强制 CSRF 校验；SSE 独立于 `JobManager` |

---

## 二、端到端可信数据链与存储职责分离

### 1. 数据流转拓扑

```mermaid
flowchart TD
    RAW["外部 RAW 交付目录（只读）"] --> L1["L1 物理归档<br/>delivery/delivery_*.json + raw_observations.tsv"]
    NL["外部 Formal (NL) 软链目录（只读）"] --> L1F["L1 Formal 快照<br/>formal/formal_*.json + formal_observations.tsv"]

    L1 --> IP["业务 IP 分轨槽（可选）<br/>ip_partition.json（支持文件级混装）"]
    IP --> L2["L2 有效版本（单轨/多轨隔离）<br/>effective/effective_*.json"]
    L1F -.->|"初始化参考 / 对账对比"| L2

    L2 --> PTR1["latest_effective*.json（计算最新）"]
    L2 --> PTR2["accepted_effective*.json（人工签核指针）"]
    L2 --> L3["L3 物理索引<br/>file_index.json + .file_index_manifest.json"]

    L3 --> CAT["可重建跨库投影（加速读）<br/>work/.catalog/projection.sqlite (WAL)"]
    L3 --> POOL["按需流式解析 + SHA-256 共享池<br/>facts/fact_ca_*.json.gz"]
    VP["显性配对槽<br/>view_pairing.json"] --> CHK["L3 插件质量检查 + 跨版本 Diff<br/>log/check_*.json (含 view_pairing_digest)"]
    POOL --> CHK

    CHK --> RPT["消费层：Web 看板 / 离线 HTML / Excel / EDA .csh 模板"]
    CHK --> ADV["QoR 审查顾问（L6 无头）<br/>共享会话 agent_sessions/*.jsonl<br/>永久纪要 log/review_notes.jsonl"]
```

### 2. 存储分桶与核心红线（12 份 JSON Schema 守护）

| 存储类别 | 具体目录与文件 | 权威性 | 清理与失效机制 |
| :--- | :--- | :--- | :--- |
| **权威不可变历史** | `delivery/*.json`、`formal/*.json`、`effective/*.json`、`log/check_*.json`、`log/overall_*.json`、`log/formal_check_*.json` | **唯一真相源** | 严禁覆写、严禁 `cache-clean` 删除 |
| **权威工程配置与决策槽** | `work/path_sources.json`、`work/corner_acceptance.json`、`ip_partition.json`、`view_pairing.json`、`work/skills/*/SKILL.md`、`work/script_templates/*.csh.j2` | **人工可控配置** | 增量重跑绝不覆盖人工确认；变更经 CAS 乐观锁与审计留痕 |
| **权威审计与审查纪要** | `log/runs.jsonl`、`log/acceptance_events.jsonl`、`log/decision_events.jsonl`、`log/review_notes.jsonl`、`*.tsv` | **永久审计留痕** | 只追加不删改；**独立于会话淘汰** |
| **可重建派生缓存 / 工作会话** | `file_index.json`、`facts/fact_ca_*.json.gz`、`log/*.xlsx`、`work/.catalog/projection.sqlite`、`agent_sessions/*.jsonl`（默认每库保留 20 条） | **可重建 / 可淘汰** | `agent_sessions` 按 `workbench.agent_session_retention` 滚动淘汰，不触发业务读缓存失效 |
| **敏感运行态配置** | `work/agent_config.json`（强制权限 `0600`、拒绝软链、写入 `.gitignore`） | **本地私有密钥** | 优先环境变量 `api_key_env`，禁止 L1 工具读取与导出 |

> [!IMPORTANT]
> **系统六条不可逾越的状态分离红线**：
> 1. RAW 扫描观察 ≠ 可信交付；Formal 软链存在 ≠ 内容字节一致。
> 2. 交付缺失文件 ≠ 已删除；文件名提示 ≠ 业务身份确权。
> 3. 版本来源变化（`files_with_new_source`）≠ 实质内容变化（`files_with_confirmed_content_change`）。
> 4. 检查运行 `SUCCEEDED` ≠ 质量 `PASS` ≠ 人工采纳签核（`accepted_effective*`）≠ 审查纪要。
> 5. `LEF_LIBERTY_PIN_MATCH` 中 IEEE 1481 `internal` 节点自动跳过；非 `internal` 的 `EXTRA_PIN` 降为 `INCONCLUSIVE`（待复核），`MISSING_CELL` / `MISSING_PIN` / `DIRECTION_MISMATCH` 保持硬 `FAIL`。
> 6. `view_pairing.json` 仅存跨版本稳定逻辑键（禁绝对路径/版本号），其 `view_pairing_digest` 联动 `minimal_checks` / `formal_checks` / `fast_validate` / `check_tooling_status` / `read_cache` / `catalog_projection` 6 处自动失效。

---

## 三、QoR 质量审查顾问与双轨演进治理机制

经过多轮实战校准，我们将“运行态审查操作”与“开发态代码改造”彻底解耦，形成清晰的双泳道闭环：

![ai_lib_qor QoR 顾问运行态治理与双轨演进架构图](assets/arch_agent_governance.jpg)

### 关键运行特征
1. **8 个零扫描 L1 只读工具**（全部强制分页 `<=50`、响应上限 `<=16 KB`、必带不可变 `evidence_refs`）：
   - `query_library_status`、`get_file_index_summary`、`get_check_diff_detail`（支持精确 `check_name`）、`get_pvt_inventory_summary`、`get_needs_review_items`、`get_formal_alignment_summary`、`get_release_comparison_summary`（支持精确 `check_name` 与根因去重桶）、`get_script_template_content`。
2. **4 个核心热插拔 QoR 业务剧本（`skills/*/SKILL.md`）+ `<work>/skills/` 零代码扩展**：
   - `release-signoff-review`（版本签核把关，含 Formal NL 对账）、`qor-diff-impact`（跨版本实质变更风险分级）、`vendor-issue-brief`（跨 Corner 去重供应商缺陷单）、`pvt-corner-audit`（PVT 与 `.lib/.db` 完整性体检）。
   - 标准 Frontmatter（`title` / `order` / `summary` / `quick_prompt`）驱动前端下拉框与快捷入口动态渲染，新增剧本无需改一行 Python/JS 代码。
3. **L2 CAS 两阶段提案白名单（6 类）**：
   - 允许经 Diff 预览 + 人工点击确认落盘：`view_pairing`、`library_config`（白名单键）、`ip_partition`、`corner_acceptance`、`workspace_skill`（写 `work/skills/`）、`script_template`（Jinja2 `StrictUndefined` 语法校验后写 `work/script_templates/`）。
   - 配置/配对类提案确认后支持一键 **「确认落盘并重跑检查」**（走 `JobManager` 异步执行内置 Python 检查，绝不在 Web 机执行外部 EDA 命令）。
4. **共享记忆 vs 永久纪要**：
   - 聊天过程按库持久化至 `agent_sessions/*.jsonl`（刷新自动恢复、同工作区共享、默认保留 20 条滚动淘汰）；
   - 任意关键回复可一键 **「存为本版审查纪要」** 永久落盘 `log/review_notes.jsonl`，并直接展现在单版检查报告页顶部供全团队查阅。

---

## 四、当前还有哪些问题待解决？（诚实盘点与优先级分级）

尽管核心底座、检查链与 QoR 审查顾问已通过 237 项自动化测试与本地沙箱双视口实测，但对照**真实 IC 量产级库准入流程**，以下 **11 项问题**仍待分阶段攻克：

### 🔴 P0：直接决定 QoR 质量上限与生产可用性

| 编号 | 待解决问题 | 当前现状与具体缺口 | 建议解法 |
| :--- | :--- | :--- | :--- |
| **P0-1** | **跨视图与深度语义检查盲区** | 目前完成了 `LEF ↔ Liberty` 信号 Pin 核对与 `LEF` 跨版本 Diff；**尚未实现**：① `LEF ↔ Verilog / CDL` 跨视图端口一致性核对；② `LEF PG Pin (POWER/GROUND)` 与 `Liberty pg_pin` 一致性核对；③ Liberty 文件头 PVT 属性与文件名的真值一致性校验（目前 PVT 统计基于路径/文件名解析） | 在 Layer 3 按插件化方式陆续补齐 `LEF_VERILOG_PIN_MATCH`、`LEF_PG_LIBERTY_MATCH` 及 Liberty 头 PVT 抽取（严格保持流式低内存解析） |
| **P0-2** | **外部权威 EDA 检查日志尚未回灌闭环** | Web 机不跑 PT/Innovus/Calibre 是正确安全边界，但工程师在计算节点跑完 `.csh` 后，生成的 `pt_check.log` / `innovus.log` / `calibre.rpt` 尚无法**导入/归档**回 `ai_lib_qor`，导致 Web 报告与 QoR 顾问看不到权威 EDA 工具结论 | 新增受控只读归档目录 `work/libraries/<v>/<l>/eda_runs/<run_id>/`（支持 CLI/Web 上传或登记计算节点 log 摘要）+ L1 只读工具 `read_eda_run_summary`，实现“导出脚本 → 节点运行 → 日志回灌讲解与归档” |
| **P0-3** | **真实生产全量 Foundry PDK 与内网 LLM 联调尚未验收** | 当前验证基于 237 项单测、Mock LLM 与开源/合成沙箱；真实工艺库（多金属层栈 SerDes/HBM/SRAM、复杂 Liberty 宏语法、大目录数万文件）以及真实内网 vLLM/OpenAI-compat/Anthropic 网关的工具调用稳定性尚未实测 | 选 2~3 个代表性真实 IP 库（1 个标准单元大库 + 1 个多金属层栈 SerDes/SRAM 库）做灰度实测，记录误报/漏报样本并接入真实内网 LLM 验证 Tool-Calling 与流式稳定性 |

### 🟡 P1：影响团队规模化协作与日常操作体验

| 编号 | 待解决问题 | 当前现状与具体缺口 | 建议解法 |
| :--- | :--- | :--- | :--- |
| **P1-1** | **跨主机 NFS / 多实例并发写锁风险** | `versions/store.py` 依赖本机内核态 `fcntl.flock` 与 `/proc/<pid>/stat` 孤儿回收，**单机多进程已稳固**，但若多台服务器同时挂载同一 NFS `work/` 并并发写同一库，尚未做跨主机锁压测 | 生产部署初期强制采用**单 Web 实例 + 单定时同步节点**写同一 `work/`；未来如确需多主机并发写再专项评估 NFSv4 锁或独立写队列服务 |
| **P1-2** | **缺少 `view_pairing.json` 可视化规则管理抽屉** | 检查报错行内已支持 1 键「固定配对到此 LEF」，但**查看已固化全部配对规则、编辑通配符/目录规则、删除旧规则或配置 `ignored_pairs`** 目前只能通过 API 或 CLI `pair-views` 完成 | 在库详情「检查策略」抽屉新增一个轻量「视图配对规则」子区，复用 `GET/POST /api/v1/view-pairing` |
| **P1-3** | **多人协作缺少轻量用户身份标识** | 审查纪要的记录人（`saved_by`）和版本签核操作人默认 `engineer` 或手工输入，团队多人共用时容易出现署名不统一 | 支持读取内网反代注入的 HTTP 头（如 `X-Remote-User` / `REMOTE_USER`）并在浏览器 `localStorage` 记住上次署名，零重型鉴权负担 |
| **P1-4** | **跨多个独立物理来源库组装同一 Business IP** | ADR-0005 已解决**单物理来源库内**混装多业务 IP 的文件级分轨；但如果某业务 IP 的前端视图和后端视图分别落在两个独立物理来源库，目前无法跨库聚合检查 | 待业务明确出现跨物理库交付场景后，再通过独立虚拟聚合视图（不破坏物理库归档独立性）专项设计 |

### 🟢 P2：长期质量沉淀与工程治理收口

| 编号 | 待解决问题 | 当前现状与具体缺口 | 建议解法 |
| :--- | :--- | :--- | :--- |
| **P2-1** | **结构化 Waiver（豁免复核）跨版本继承** | 目前 `EXTRA_PIN` 降为 `INCONCLUSIVE` 且可存为审查纪要，但下一版来临时仍会反复标黄提醒，尚无结构化豁免清单 | 设计轻量 `work/libraries/<v>/<l>/waivers.json`（仅允许豁免 `INCONCLUSIVE` 级告警如已知 DFT `EXTRA_PIN`，**绝不允许绕过硬 `FAIL`**，且绑定到期版本/复审原因） |
| **P2-2** | **Git 远端同步与 CI 自动化落位** | 本地工作区非 Git 仓，近期 Plan 1 + Phase 1~3 + QoR 顾问/会话/纪要全部本地改动尚未推送至 `Godshaohao/ai_lib` `main` 分支 | 统一核对清理后推送至远端 `main`，确保 `.github/workflows/ci.yml` 自动跑通全部 237 项单测与 `verify_extension.py` 8 层 DAG 守卫 |
| **P2-3** | **QoR 顾问离线评测集（Golden Eval）** | 接入真实内网 LLM 后，修改 `SKILL.md` 或切换模型权重时缺少客观回归标尺 | 沉淀 15~20 个脱敏真实踩坑样本（含真 `FAIL`、`EXTRA_PIN`、多 LEF 冲突、Corner 缺口），建立自动化评测脚本检验“结论准确率 + 证据引用率 + 零越权写盘率” |
| **P2-4** | **工作区设置 UI 与缓存清理补全** | `workbench.agent_session_retention` 目前通过 `path_sources.json` / 环境变量配置；`cache-clean` 尚未增加清理过期会话选项 | 在「工作区设置」页增加“会话保留条数”输入框，并在 `cache-clean` 增加可选 `--clean-sessions` 开关 |

---

## 五、推荐的下一阶段演进路线

```mermaid
flowchart LR
    S0["阶段 0（立即）<br/>推送当前成果至 GitHub<br/>+ 选 2 个真实 IP 库灰度实测"] --> S1["阶段 1（高 ROI QoR 升级）<br/>补 LEF↔Verilog/CDL & PG Pin 插件<br/>+ 外部 EDA Log 回灌归档与讲解"]
    S1 --> S2["阶段 2（团队协作打磨）<br/>view_pairing 管理抽屉<br/>+ 轻量用户署名 + 保留条数 UI"]
    S2 --> S3["阶段 3（长期复利）<br/>INCONCLUSIVE 结构化 Waiver<br/>+ 15~20 例 LLM Golden 回归评测集"]
```

| 阶段 | 核心目标 | 交付验证标准 |
| :--- | :--- | :--- |
| **阶段 0** | 同步 GitHub + 真实生产库与内网 LLM 灰度实测 | 远端 CI 237+ 单测全绿；至少 1 个 Stdcell 库与 1 个 SerDes/SRAM 库零误报跑通 |
| **阶段 1** | 补齐跨视图确定性检查与 EDA 工具结果回灌 | `LEF_VERILOG_PIN_MATCH` / `PG_PIN_MATCH` 上线；PT/Innovus log 可导入并在报告页与顾问中联动展示 |
| **阶段 2** | 提升团队多人日常协作顺滑度 | 配对规则可视化增删改查、自动带出操作人署名、工作区设置页直接调会话保留条数 |
| **阶段 3** | 经验复利与模型评测闭环 | `waivers.json` 仅豁免可解释 `INCONCLUSIVE`（不遮蔽硬 `FAIL`）；Golden Eval 保障换模型质量不退化 |
