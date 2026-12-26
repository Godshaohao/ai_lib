# AI Lib：资产与质量治理架构演进——Codex 实施及验收规范

> 版本 1.0 · 2026-12-26  
> 仓库：[Godshaohao/ai_lib](https://github.com/Godshaohao/ai_lib) · main  
> 参考基准：[58f2027](https://github.com/Godshaohao/ai_lib/commit/58f2027)  
> 范围：ai_lib_qor/ Rust 工作区，兼容既有 Python、CLI、Web 和历史数据。本文是实施任务及验收契约，不是已完成代码或生产验收。示例接口、路径和参数是目标设计，非现有代码事实。

> 本地实施与验收状态见 [docs/asset-quality-governance-status.md](docs/asset-quality-governance-status.md)。该状态表只记录已执行的测试；未覆盖的 T01–T65 不等同于通过。

## 0. Codex 执行指令

不要另建质量平台。在既有文件权威、模块化单体、RAW-first 架构上，增量贯通「业务资产—规则—执行—质量事实—展示」。

完成以下目标：

1. Business IP、Effective Revision、RAW、Formal、最新计算、人工采纳、检查结论语义严格分离。
2. 旧脚本、Skill、EDA 工具、Rust 原生规则进入共同规则注册和执行体系。
3. 单版本、版本演进、Formal、Dry-Run 复用检查逻辑与公共 Facts，不各建引擎。
4. 统一结果协议支持结论、问题、指标、明细、差异、矩阵、趋势和证据；Web、Excel、HTML、Agent 共享语义。
5. 正式结果追溯输入版本、成员、规则版本、参数、解析器和执行环境，历史可复核。
6. 新增使用既有结果类型的规则，不修改通用 Web、Excel、Agent 及核心 runner。
7. 落地真实可运行代码、测试、夹具、兼容验证、失败注入和验收记录，而非仅设计或演示。

### 0.1 施工纪律

- 先读根目录及 ai_lib_qor/AGENTS.md、适用子目录指令、已有 steward skill（若本地存在）；本地真实 HEAD 优先于本文参考提交。
- 保存基准、复现缺陷、最小实现、编译、测试、记录、独立 commit；未经授权不 push main，不覆盖未提交用户改动。
- 禁止删除/跳过测试、放宽 schema、吞异常、空数组假 PASS、no-op 假 API、硬编码演示数据冒充功能。
- 禁止覆盖生产 RAW/NL、不可变历史、人工采纳；测试使用合成隔离目录。禁止提交 work/、密钥、内部数据、EDA 日志、target/ 和虚拟环境。
- 不擅自引入新 DB、微服务、队列、前端框架、外部依赖；遵守内网 crate 白名单、Rust 1.96、Python 3.11.10。
- 改权威数据、schema、采纳语义时，先写 ADR 和迁移/回滚。若与实际代码冲突，说明文件/符号/测试证据，保留既有业务红线；业务阈值不能猜。
- EDA/内网依赖/真实数据缺失时隔离测试，明确 BLOCKED/NOT_RUN；mock 不等于生产或真实 EDA 验收。

| 阶段 | 交付 | 门禁 |
|---|---|---|
| P0A | 基准核对、已有阻断缺陷修复 | G0A |
| P0B | 领域身份、有效版本和检查上下文 | G0B |
| P1A | Rule Registry、Policy、统一计划及执行 | G1A |
| P1B | 版本化结果、证据、存储和兼容 | G1B |
| P2A | RAW/Formal/Dry-Run 与 Web/CLI/Excel/Agent 贯通 | G2A |
| P2B | 脚本/Skill 接入、代表规则和扩展性实测 | G2B |
| P3 | 性能、并发、恢复、全量验收 | G3 |

当前不强行实现跨物理库 IP 合并、完整 Issue 审批平台、多用户 RBAC、跨主机调度、自动 NL 释放、AI 实时执行任意脚本。预留语义，不大建基础设施。P0–P1 为可信底座，P2–P3 为可用交付。

## 1. 基线事实与施工入口

### 1.1 已核对的参考提交源码路径

以下相对 ai_lib_qor/；crate 简称均在 rust/crates/。在本地核实实际是否一致，不机械创建同名新模块。

| 位置 | 既有职责 |
|---|---|
| AGENTS.md | RAW/可信交付、最新/采纳、来源/内容、权威/缓存分离；页面零扫描；未经授权不增加 DB |
| docs/architecture-steward.md | L1→分轨→L2→L3、权威存储与边界 |
| docs/architecture-first-principles.md | RAW 供审查，NL/Formal 供正式使用 |
| docs/decisions/ADR-0007-rust-effective-composition.md | FULL/PATCH 组建、不可变有效版、采纳分离 |
| docs/io-and-architecture-contract.md | 输入三桶、输出契约、接口冻结 |
| rust/Cargo.toml | Rust 1.96/edition 2024，9 crate 单向 DAG，依赖白名单 |
| qor-versions/src/{store,canonical}.rs | 锁、原子写、schema 校验、指针、canonical digest |
| qor-sources、qor-facts | L1 来源、文件解析与事实 |
| qor-application/src/{ip_partition,minimal_effective,effective_composition,minimal_file_index,file_identity,facts_pool,path_acceptance,path_config}.rs | 分轨、有效版、索引、身份、共享 Facts、采纳及配置 |
| qor-checks/src/types.rs | FileKey、TargetMember、LoadedFact、CheckContext、DataRequirement、PluginMeta、PluginOutput |
| qor-checks/src/lib.rs | builtin_plugins、run_builtin_plugin、run_selected_plugins、summarize_checks |
| qor-checks/src/external_plugin.rs | ExternalPluginSpec、ai_lib_qor_plugin.v1 子进程 JSON |
| qor-application/src/{check_runner,formal_checks}.rs | run_effective_check / run_dry_run_check / run_formal_check、持久化 |
| qor-application/src/catalog_projection.rs | 已有可重建 sqlx SQLite catalog 投影 |
| qor-reporting/src/{viewmodel,excel_report}.rs | ReportViewModel、CheckRowVm、FindingRowVm、Excel |
| qor-workbench/src/{app,routes_api,routes_compat,routes_pages,deep_views,ssr_views,v2_viewmodels,jobs,security}.rs | Axum、SSR、兼容路由、JobManager、Host/CSRF |
| qor-agent/src/{tools,skills,proposals}.rs | 有界只读工具、Skill、CAS 提案 |
| qor-cli/src/main.rs | Rust CLI，bin: ai-lib-qor-rs |
| schemas/check_result_path.schema.json | check_result.path.v1 严格契约，另核对 Formal schema |

同时走读实际 Python 旧路径、tests、setup.csh、CI、templates、docs。不能仅凭入口存在判定功能完成。

### 1.2 优先风险

| ID | 基准观察/待核验风险 | 必须处理 |
|---|---|---|
| B01 | check_runner.rs 的 v1 report 缺 required run_id、note；summarize_checks 返回 pass/fail/inconclusive/total/verdict，而 v1 summary 要求 failed_checks、inconclusive_checks、failed_files、files_with_new_source、files_with_confirmed_content_change 且禁止额外字段 | 真 writer 输出验证 schema，修复语义；Formal 按自身 schema 核对；不要仅 UI 补默认 |
| B02 | effective、dry-run、formal 的 CheckContext 可见 view_pairing_rules: &[]、is_incremental: false | 查实际人工配置与场景，验证配对、增量、基准、状态，不静默丢配置 |
| B03 | 外部 v1 Command + stdin/stdout 不证明已具备完整超时/限额/取消/治理 | 真实子进程故障测试，安全接入 registry |
| B04 | PluginOutput 是 Value 数组，ReportViewModel 固定行 | 真 producer→schema→所有消费者集成 |
| B05 | 核对 L2/L3 分轨、Formal stage、累计演进；同名 rev 跨轨重复 | 两库两 IP 同 rev 多 stage 测试，不串轨 |
| B06 | 核对 Route-A、全局刷新、检查 Job、报告位置、UI 字段 | 路由真实执行，检查文件/Job/结果；不支持明确报错，不能 200/no-op |
| B07 | 已有 Rust sqlx 投影；旧 AGENTS 仍写 SQLite 候选约束 | 查实际 ADR/开关，维持文件权威，不借本轮新建 DB |

B01/B02 是指定提交的具体静态观察，未在编写本规范时运行 Rust 测试。B05/B06 是审计假设，本地证实或给证据排除，不盲修。

### 1.3 基线命令

在真实仓库根执行，避免误操作生产目录。保留用户修改，必要时另建隔离 worktree，禁止擅自 reset/stash。

~~~bash
git rev-parse --show-toplevel
git status --short --branch
git rev-parse HEAD
git log -1 --oneline
git diff --stat
git ls-files '*AGENTS.md' 'ai_lib_qor/rust/Cargo*' 'ai_lib_qor/schemas/*'
git merge-base --is-ancestor 58f2027 HEAD
rustc --version
cargo --version
python3 --version
~~~

记录真实 HEAD、Cargo.lock hash、依赖、CLI help、route/schema/producer/consumer/指针清单和基准 pass/fail/ignored。基准非祖先时重新按真实版本审计，不直接 cherry-pick。

在 ai_lib_qor/rust（依赖齐全时）：

~~~bash
cargo fmt --all -- --check
cargo test --workspace --locked
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo build --workspace --locked --release
cargo run --locked -p qor-cli --bin ai-lib-qor-rs -- --help
~~~

在 ai_lib_qor（现有 Python 3.11.10 环境）：

~~~bash
PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_*.py'
~~~

缓存完备时可加 --offline。不得为通过检查升级依赖。已存在 clippy/test 失败记录基准，变更不引入新失败，核心验收旧缺陷必须解决。测试 tempdir 建 synthetic RAW/NL/work，严禁现网刷新。

## 2. 领域模型：管理对象、底座、核心、变化

### 2.1 三个领域（模块化单体，不是三个服务）

| 域 | 核心对象 | 业务问题 |
|---|---|---|
| Asset | Business IP、Effective Revision、成员与来源 | 有什么库、哪版、实际有效成员是什么 |
| Rule | Rule Definition/Revision、Check Policy | 如何检查、对谁适用 |
| Quality | Check Run、Result、Finding、Evidence | 检查了什么、发现什么、证据是否足够 |

| 层 | 管理策略 |
|---|---|
| 原始事实底座 | Vendor、Source Library、Delivery、Formal Snapshot、原始文件；观察/确认分离，历史不可变 |
| 稳定核心 | Business IP 身份、有效版语义及成员/来源、人工采纳 |
| 计算和查询底座 | FileIndex、FileFacts、共享池、Formal Catalog；按权威数据重建 |
| 演进核心 | Rule、Rule Revision、Policy；持续新增、版本/审核治理 |
| 执行上下文 | Check Target、Check Plan；运行解析固定，不另建资产目录 |
| 质量事实 | Run、Result、Finding、Evidence 不可变，追溯复核 |
| 业务决策 | 人工采纳、Review、Waiver、未来 Issue；追加审计，不改原结果 |
| 输出/消费 | XLSX、HTML、Web ReadModel、SQLite 投影、Agent；派生，不另立事实源 |

核心不等于不变化，稳定的是身份、语义、契约；规则与有效版组建策略正是演进的核心。Rust/SQL/Web/LLM 是实现手段。

~~~mermaid
flowchart TD
  D[Delivery] --> P[业务 IP 分轨]
  P --> B[Business IP]
  B --> E[Effective Revision]
  E --> I[FileIndex / Facts]
  E --> T[Check Target]
  I --> T
  F[Formal Snapshot] --> T
  R[Rule Revision] --> C[Check Plan]
  Q[Policy] --> C
  T --> C
  C --> N[Check Run]
  N --> S[Check Result]
  S --> G[Finding / Dataset / Evidence]
  G --> V[共享 ReadModel]
  V --> W[Web]
  V --> X[Excel / HTML]
  V --> A[Agent]
  E --> U[人工采纳 / 独立审计]
~~~

Formal 成员由自身快照决定；Formal seed 是受控初始化，非 RAW 交付。实际 NL 合入需人工流程，PASS 不自动发布。

### 2.2 身份与不变量

| 对象 | 身份/约束 |
|---|---|
| Source Library | vendor + library，安全规范化 |
| Business IP | vendor + source library + stable track_id，与 business_ip 显示名映射；同名不误合并 |
| Delivery / Formal | 既有 ID + 来源/stage；不靠 mtime 猜真实性 |
| Effective Revision | 资产/track + revision_id；members 全集、changes 父差异 |
| FileRef | view + logical path + scope + 来源/内容身份；同 hash 不等同业务成员 |
| FactsRef | 内容/身份语义 + parser/schema/options；跨规则共享 |
| Rule Revision | 稳定 rule_id（复用 plugin ID）+ version + implementation digest；禁止同版本异内容 |
| Target | 场景 + 角色化输入引用 + manifest digest；latest 字符串不是身份 |
| Run | 唯一 run_id + namespace + 固定 plan；同日同秒不覆盖 |
| RuleResult | run_id + instance_id + scope；同 rule 多实例 |
| Finding | 唯一 finding_id、独立 logical fingerprint；不用 run_id、时间、绝对路径作为跨版本身份 |

若现有 track_id 会随重建变化，先审计映射/归档机制；不盲建全局 ID；旧记录缺 track 标 legacy/unresolved。

### 2.3 有效版维护 ADR-0007，不重写

- RAW-only 初始化；Formal seed 按现行受控策略；scope 与初始化两轴正交，Formal 观察不等于 RAW 水位。
- FULL 清空先前成员及继承链，PATCH 覆盖/新增匹配成员；交付/文件/最终成员排除、顺序按现有配置。默认首次 FULL / 后续 PATCH 是兼容默认，不是自动识别。
- Delivery、Effective Revision 记录不可变；组建规则变更重算发布新 Rev，重复无变化幂等；缺失文件不自动认定删除。
- latest_effective[__<ip>] 是最新计算；accepted_effective[__<ip>] 是已有人工采纳。禁止新增重复 ApprovedEffective 体系，PASS 不自动采纳。
- 同一物理来源库内多 Business IP 独立演进、检查、采纳。共享成员依据已确认分轨，跨物理库聚合另立 ADR。
- 来源变化、内容变化、内容不确认三者区分；报告固定真实版本来源，不随 latest 漂移。
- 查询、配置保存不触发 RAW scan/整库 parse/检查；沿用明确 refresh/check Job。

## 3. Check Target 与计划（P0B）

检查对象不是独立维护的资产目录，而是基于资产解析的固定检查上下文。

| 业务方向 | 实际 target |
|---|---|
| SINGLE | 最新/明确选择的 Effective Rev，默认最新 LEF × 最新 Liberty |
| REV_DIFF | 同轨 latest vs previous（默认）或指定基线；累计演进为有序相邻修订序列，不以首尾 diff 冒充历史 |
| FORMAL_SNAPSHOT | 已登记 Formal snapshot + NL stage，自身检查 |
| FORMAL_ALIGN | 明确 Effective Rev + Formal snapshot/stage，输入角色和配对 |
| DRY_RUN | 临时多文件组或已登记文件，隔离输出，不改正式 latest/accepted/L1–L3/质量统计 |

三主方向为单版本、版本演进、Formal；Formal 自身与对齐不互相覆盖。Dry-Run 是 execution mode，可复用合法场景，不是第四套算法。无次新则不可运行相应比较，不伪造基准。

统一 application resolver + planner（名称按实际代码）：
- CheckScenario: Single/RevDiff/FormalSnapshot/FormalAlign；ExecutionMode: FormalRun/DryRun。
- SubjectRef: asset/track/version/snapshot、role Target/Baseline/Reference、固定 member refs/digest。
- ResolvedTarget: scenario、subjects、配对、排除原因、覆盖范围。
- PlannedRule: instance_id、rule/version/digest、scope、最低 Facts 需求、参数/策略摘要、期望覆盖。
- CheckPlan: run_id、resolved target、planned rules、execution mode、parser/tool versions、actor、plan digest。

复用 CheckContext/FileKey/TargetMember/LoadedFact，校验 track、成员、授权路径/symlink、baseline 同轨、Formal 对齐映射，禁止空默认覆盖人工 view_pairing。未知或不适用规则显式记录，不静默丢弃使结果假 PASS。固定计划；运行时 latest 变化不影响当前；原文件 hash 不符则输入失效并终止/重计划。计划预览只读。

## 4. 规则与执行（P1A）

### 4.1 Rule Registry

将现有 builtin_plugins、PluginMeta、DataRequirement、ExternalPluginSpec 演进成统一可查询、选择、执行的 registry，而非另建框架。保留现有规则 ID/CLI 选择。

| 规则字段 | 要求 |
|---|---|
| rule_id/title/category/description | 稳定唯一 ID |
| version/implementation_digest | 历史逻辑固定，同版本异内容拒绝 |
| applicability | IP 类型/能力、View、场景、scope、基线依赖 |
| data_requirement | ManifestOnly / InterfaceSummary / FullFacts，额外 EDA/document 依赖 |
| params schema/default | 类型、单位、范围、阈值，未知参数拒绝 |
| executor | native / 审核 external / EDA adapter，Web 不可任意指定命令 |
| output_contract | 类型、schema version、允许 block |
| limits | timeout、输出上限、资源组/并发 |
| lifecycle/provenance | 来源摘要、owner、fixture、审核、状态 |

目标示例，实际参数和规则版本必须走读验证，不直接采用示例；可沿用 JSON，禁止只为 YAML 引入未批准依赖。

~~~yaml
schema_version: ai_lib.rule_definition.v1
rule_id: LEF_LIBERTY_PIN_MATCH
version: "1.0.0"
title: LEF 与 Liberty Pin 一致性
category: interface
applicability:
  scenarios: [single]
  required_views: [LEF, LIBERTY]
  scope: cell
data_requirement: interface_summary
executor:
  kind: native
  entry: LEF_LIBERTY_PIN_MATCH
parameters:
  schema:
    type: object
    additionalProperties: false
    properties:
      ignore_power_ground: {type: boolean}
  defaults:
    ignore_power_ground: true
outputs:
  - {id: findings, kind: findings, schema: ai_lib.findings.v1}
  - {id: pin_diff, kind: table, schema: ai_lib.dataset.v1}
lifecycle: tested
~~~

生命周期 DRAFT → TESTED → 人工审核 → ENABLED → DISABLED/DEPRECATED；新逻辑/语义版本化，旧版本和结果保留。初期 Git review/明确动作即可，AI 不可自行批准。现有 plugin_params、corner_acceptance、pvt_rc_rules、view_pairing 复用，不重复权威。

### 4.2 Policy 与 Rule 分离

Rule 定义怎么检查；Policy 规定对谁、何时、哪些规则、参数/阈值、默认严重度和门禁。有效版 composition policy 不等于 check policy。默认 Policy 首先实现现有行为 parity。

优先级建议：内置默认 < 已注册 Policy < 审核的 asset/track override < 当前运行显式白名单 override（正式须记录）。同级冲突拒绝，不能依赖文件遍历顺序；实际合并值摘要固化入 plan。

~~~yaml
schema_version: ai_lib.check_policy.v1
policy_id: default_raw_review
version: "1"
match:
  scenarios: [single, rev_diff]
rules:
  - rule_id: LEF_LIBERTY_PIN_MATCH
    enabled: true
  - rule_id: PVT_RC_CORNER_DIFF
    enabled: true
~~~

示例非实际上线策略。保持配置三桶，不给 path_sources.json 无限增键；匹配、参数与阈值业务语义需确认。

### 4.3 Runner 与外部协议

- qor-checks 负责规则接口、注册、执行算法；qor-application 负责授权、resolve、plan、IO、Facts、编排、持久化。旧插件 adapter 复用原算法，新规则可输出 typed result。
- 按最低 data requirements 加载，复用 Facts pool/lazy baseline loader；不要每条规则重扫 RAW/重解析 Liberty。
- 复用 progress/cancel、JobManager、per-library lock、原子写。HTTP 不阻塞 CPU/EDA；并发限额、任务取消和错误隔离。
- 规则只读输入、隔离 scratch；不写 L1–L3、RAW/NL、他人结果和指针；runner 统一发布。
- 复用 key 包含 asset/track、场景、target/baseline refs、来源/内容、配对、rule/version/digest、params/policy、parser/schema/tool。区分 Facts 与检查结果缓存；非确定性输入禁缓存。
- 失败/取消/缺输入/不适用显示明确状态；零规则不 PASS；保留实例，不因 rule_id 相同覆盖。

外部 v1 协议兼容；v2 明确协商 protocol、run/instance/rule/version、target/baseline refs、允许文件及 Facts、params、scratch/limitation。响应按 schema 提交 blocks/coverage/证据引用；stdout 单 JSON，stderr 有界日志。版本不支持、非零、非法 JSON、超时、取消、超限分别处理。

安全：Command argv 不拼 shell，仅本地审核白名单程序和参数；限制环境秘密、cwd；并发有界读取 stdout/stderr 防死锁；超时/取消回收进程及子进程；输入 canonical root/path/symlink 与权限验证；输出相对路径拒绝逃逸/symlink、核对 digest/size。审核脚本不等于 OS sandbox；没有组织许可的非特权隔离/只读挂载时，不在线运行不可信脚本，仅受控开发测试。

Tcl/EDA 保留 Tcl，Python 保留 3.11.10，Rust 用于公共算法/热点。EDA License 不可用是执行异常，不是库 FAIL。Skill 分析性知识保留 advisory 与人工审核，不在线任意推断合格阈值或自行发布。

## 5. 多样化检查结果（P1B）

### 5.1 统一外层协议 + 类型化明细 + 原始证据

分离 Run、RuleResult、Finding、Dataset、Evidence、Review。所有规则统一外层状态/版本/覆盖/追溯；内部允许多个 block，并复用通用渲染器。不把所有输出挤进 diff 列表，不将数字转为字符串，不允许未验证任意 JSON 作为正式记录。

建议新版本 schema 名 check_run.v2（运行 manifest）、check_rule_result.v2（实例结果）及 dataset/finding/evidence schema；按仓库命名规范确定实际名称。v2 manifest 和不可变引用集合构成一个权威记录，不是多个各自更新的事实源。

| Run manifest 字段 | 含义 |
|---|---|
| schema_version/run_id | 唯一运行与协议 |
| asset_ref/scenario/execution_mode | vendor/library/track、业务场景、正式/临时 |
| target_refs | 已解析角色化版本/快照/成员列表摘要 |
| plan_ref/plan_digest/policy_ref | 固定计划、配置 |
| started_at/finished_at/execution_state | UTC 时间、运行状态 |
| rules | instance_id、rule_id/revision、result_ref、未执行原因 |
| summary | 按状态、规则结论、问题数汇总，由明细计算 |
| provenance | runner commit/version、parser/tool、输入 fingerprint、actor/origin 脱敏 |
| diagnostics/artifacts | 诊断、证据、兼容投影引用 |

每个 RuleResult 至少包含 schema_version、run_id、instance_id、rule_id/version/digest、subject_ref、parameter_digest、execution_state、verdict、coverage、summary、blocks、evidence_refs、diagnostics、时间/执行信息。block_id、kind、schema_version、title、inline 小数据或 artifact_ref（二选一）；校验所有引用，不可只验证外层。

示意样例（合成数据、摘要占位，正式 schema/fixture 应生成真实 digest 和安全路径）：

~~~json
{
  "schema_version": "check_rule_result.v2",
  "run_id": "run_example_001",
  "instance_id": "pin_compare_cell_set",
  "rule_id": "LEF_LIBERTY_PIN_MATCH",
  "rule_version": "1.0.0",
  "rule_digest": "example_implementation_digest",
  "subject_ref": "target_example_ip_rev_3",
  "parameter_digest": "example_parameter_digest",
  "execution_state": "COMPLETED",
  "verdict": "FAIL",
  "coverage": {"unit": "pin", "eligible": 8, "checked": 8, "not_checked": 0, "errors": 0},
  "summary": {"message": "两个 Pin 不一致", "findings_count": 2},
  "blocks": [
    {"block_id": "metrics", "kind": "metrics", "schema_version": "ai_lib.metrics.v1",
     "data": [{"key": "checked_pins", "value": 8, "unit": "count"}]},
    {"block_id": "pin_diff", "kind": "table", "schema_version": "ai_lib.dataset.v1",
     "artifact_ref": "datasets/pin_diff.jsonl"},
    {"block_id": "findings", "kind": "findings", "schema_version": "ai_lib.findings.v1",
     "artifact_ref": "findings.jsonl"}
  ],
  "evidence_refs": ["evidence_lef_liberty_pair"]
}
~~~

### 5.2 状态语义（强制测试）

| 维度 | 目标状态 |
|---|---|
| Run execution | PENDING/RUNNING/COMPLETED/PARTIAL/ERROR/CANCELLED，适配既有 Job 状态 |
| Rule execution | NOT_RUN/SKIPPED/COMPLETED/ERROR/CANCELLED |
| Business verdict | PASS/FAIL/INCONCLUSIVE/NOT_APPLICABLE；未运行按显式诊断及约定 null/INCONCLUSIVE |
| Finding severity | ERROR/WARNING/INFO；若扩展 CRITICAL 必须版本化，不直接改 v1 enum |
| Review | 待审查/确认/豁免/已解决；单独审计，完整 Issue 后续实现 |

- PASS 必须达到规则要求的覆盖、关键输入/证据齐全且无违反；已证实违反为 FAIL，未检查部分仍明确覆盖不足。
- 无已证实 FAIL 但覆盖不足为 INCONCLUSIVE；NOT_APPLICABLE 只能业务不适用，缺输入/权限/工具失败不可用它掩盖。
- 0 eligible 或 unknown 不能自动 PASS，只有规则明确验证“空集合合法”才例外。全跳过/零规则不整体 PASS。
- Coverage 定义 eligible、checked、not_checked、errors、unit、原因；区分 unknown 与 0。规定计数是否互斥、errors 是否 checked 子集并测试守恒。文件、Pin、Corner 等不同单位不相加产生假覆盖率。
- 汇总按 PASS/FAIL/INCONCLUSIVE/N/A/NOT_RUN、执行异常等计数；severity 不替代 verdict，运行成功不等于业务 PASS。
- 人工豁免仅影响后续门禁/处置，不修改原 Finding/Result；本轮不得自动写 accepted 或实际 NL。

### 5.3 最小可复用结果类型和数据模型

| 业务内容 | 底层 | 展示与例子 |
|---|---|---|
| Findings | 类型化问题列表 | Pin missing、异常定位 |
| Metrics | key + typed value + unit | checked_count、Cell count |
| Table | typed columns + rows | Timing Arc 明细 |
| Comparison | Table + baseline/target 角色 | Macro width/area 变化 |
| Matrix | Table + 轴/维度/值映射 | P × V × T × RC × View 覆盖 |
| Series | Table + 有序 version/time | 版本演进曲线 |
| Mapping | Table + entity ref role | LEF→Liberty 对齐 |
| Evidence | 安全 artifact refs | EDA 日志、文档引文、源码位置 |

先实现 findings、metrics、typed table、evidence；comparison/matrix/series/mapping 尽量复用 table + metadata，而不是七套完全不同序列化。Renderer hint 不定义业务事实。未知合法 block 可安全降级摘要/通用表/下载，未知损坏 schema 明确不支持、不能猜 PASS。未来专业图形如 Macro 边界叠加可新增可复用 renderer。

Dataset 声明 dataset_id、schema_version、columns（稳定 ID、name、type、nullable、unit、role/dimension、precision）、rows 或明细 artifact ref、row_count、排序/主键和展示 hints。Typed value 保留数字、布尔、字符串、null；NaN/Inf 不进 JSON，缺失原因明确。单位按规则约定，null 不等于 0；差值/变化率需明确基准和单位，浮点比较使用定义容差。矩阵由长表 pivot，缺失/不适用/未知不能混为零；序列按明确 revision order。

~~~json
{
  "columns": [
    {"id":"macro", "type":"string", "role":"entity"},
    {"id":"old_width", "type":"number", "unit":"um", "role":"baseline"},
    {"id":"new_width", "type":"number", "unit":"um", "role":"target"},
    {"id":"delta_width", "type":"number", "unit":"um", "role":"delta"}
  ],
  "rows": [["MACRO_A", 10.0, 10.2, 0.2]]
}
~~~

小摘要内嵌，大数据 JSONL/已有格式独立存放，分页/流式读取；检查行数、类型、引用、digest、大小。不要每规则新增数据库表，也不要把全部结果塞进无类型 EAV。

### 5.4 Finding、证据与未来 Issue

Finding：finding_id、rule/instance、issue_code、severity、entity_ref（资产 scope、对象类型/逻辑 Cell/Pin/Corner、FileRef）、message、expected/actual typed value（可选）、evidence refs。Fingerprint 基于 rule_id + 语义问题码 + asset/track + 逻辑对象及角色 key + fingerprint 算法版本；不使用运行时间或绝对路径；不以具体数值作为稳定问题身份，除非该规则语义确需。冲突/歧义不错误关联。

Evidence：evidence_id、kind、role（RAW/Formal/derived/tool/doc）、可信 source ref、digest、定位（行号/对象路径/PDF 页/Corner）。生成文件使用受控相对路径、size/hash/mime/producer；原始成员不重复复制。缺证据明示，不编造。EDA 日志及内网文件按权限和脱敏消费，不默认发给外部 LLM。

Finding 是某次不可变事实；Issue 是未来跨运行的问题生命周期，可由 fingerprints 关联新发现/仍存在/已解决。仅在完整且可比的后续运行中才可能判定已修复，未检查不能标修复。本轮先输出稳定 fingerprint 和 review_refs，复用 review_notes/decision_events，不新增 Issue DB。

## 6. 存储、迁移、失效

### 6.1 权威与原子发布

复用现有 vendor/library/track 工作目录及 log/指针。建议新 v2 运行位于既有权威 log 路径下，实际路径由现有 storage helper 确认：

~~~text
work/libraries/<vendor>/<library>/
  delivery/                         # 权威
  formal/
  effective/
  config/                           # 受控配置
  log/
    check_*.json                    # 旧 v1 历史/合法兼容投影
    formal_check_*.json
    check_runs/<run_id>/
      manifest.json                 # v2 权威入口
      plan.json                     # 冻结输入/规则
      results/<safe_instance_id>/
        result.json
        findings.jsonl
        datasets/...
        evidence/...
    decision_events.jsonl
  latest_...                        # 现有语义，按 track/scenario/stage
~~~

JSON/JSONL 权威；Excel/HTML/catalog/SQLite 查询投影派生且可安全重建。Dry-Run 使用显式临时/隔离命名空间，不污染正式历史/指针/统计。

发布步骤：
1. 唯一 staging，写 plan/result/datasets/evidence。
2. 校验 schema + 引用/size/hash + 状态/summary 一致，校验输入与冻结计划。
3. 按现有 per-library lock 原子提交不可变 manifest（同文件系统 rename 或现有原子写），再按语义更新指针。
4. 派生报告可失败/重建，不改变已经发布的质量事实。部分失败只有合法 PARTIAL 记录，不能替换完整成功指针。
5. 运行 ID 防撞；早开始晚完成的旧 rev 不覆盖新 rev 指针。历史以 exact run_id 查询。引用只能安全相对路径，禁止 symlink traversal。
6. 崩溃恢复：未完成 staging 可识别处理；已提交未更新指针用现有审计/2PC 思路确定性恢复，禁止覆盖历史。
7. 新 artifact refs 纳入 storage-stats、cache-clean dry-run 和引用收集。权威证据/结果/审核记录不可被缓存清理删除；Facts 无权威引用且满足既有安全条件才能清理。

### 6.2 v1→v2 迁移（expand/migrate/contract）

check_result.path.v1 的 result enum PASS/FAIL/INCONCLUSIVE、state SUCCEEDED/PARTIAL、summary 严格字段；不能同一 schema_version 私改。Formal 按其真实 schema。

1. 修好 v1 writer，以实际文件验证；建立旧 Python/Rust 合法与损坏 fixture。旧历史保留；兼容 reader 对缺字段只标 legacy/unknown，不能捏造 run/source/coverage。
2. 共用内部 normalized model 读 v1/v2，先升级消费者；未知合法内容显式降级，损坏结构拒绝。
3. v2 通过受控配置试点写入；新运行以 v2 manifest/typed results 为唯一权威。需兼容旧消费者时由同一 v2 运行派生合法 v1 投影，不另跑一次或独立判定。v2-only 信息显示兼容覆盖限制；无法合法转换时不造 PASS，保留显式 v1 工作模式或声明不支持。
4. 保留旧 latest_check 指针格式，若需要则增版本化查询入口关联同一 run；不得两个指针不同运行却显示同一次。消费者（CLI、Web、HTML、Excel、Agent、catalog、storage/clean）均验证后再切换默认。
5. 保留 v1 reader 和历史，不无授权删除旧 writer/API。迁移 ADR 记录 feature/config、pointer、历史 hash。回滚测试：旧二进制可读合法 v1 投影/旧入口；切回模式不删除 v2 或修改旧历史；升级/回滚/重启均演练。

### 6.3 变化与失效矩阵

| 变化 | 影响/失效 | 不变 |
|---|---|---|
| 新可信 RAW 交付 | 对应 L2/L3/相关检查 | 历史、规则、采纳 |
| FULL/PATCH 组建策略 | 生成新 effective、索引、相关检查 | 原始 Delivery |
| 来源变化同 hash | 成员来源/检查溯源；Facts 可复用 | 不误报内容变化 |
| 分轨配置 | 受影响轨道重建/归档、检查 | 无关轨道及人工历史 |
| Parser/options | 对应 Facts 及依赖检查 | 原始文件、历史结果 |
| Rule/version | 相关规则运行 stale | Effective/FileIndex/无关规则 |
| Policy/params/配对 | 相关实例计划和检查 | RAW、旧结果 |
| Formal 新 snapshot | 对应 stage/track 自检与对齐 | RAW effective 不自动改变 |
| 文档/证据变化 | 依赖规则/分析 | 无关检查 |
| Web/Excel/LLM 改动 | 派生展示/分析缓存 | 质量事实、采纳、历史版本 |

待检查判定不能只看 revision/date。可解释 stale 的 rule/policy/parser/配对/输入 fingerprint；历史不删除。Report 匹配 asset/scene/stage/run 等，不能只 match rev。

## 7. Web、CLI、Excel、Agent（P2A）

保留 RAW 审查侧与 Formal 正式侧、现有单库详情、Route-A 兼容路由。以功能模块/tab 演进，不为每个规则新建页面。

| 模块 | 必须真实可用 |
|---|---|
| 库资产 | Vendor、Library、Business IP、Delivery、Effective 成员及来源、latest/accepted、历史演进、Formal NL stage |
| 规则中心 | registry 列表/详情/version、适用范围、输入/输出、来源/状态；Policy 预览，受控启停 |
| 检查工作台 | resolved target、匹配规则及不匹配原因、发起/取消真实 Job、进度、失败/部分、历史 |
| 结果中心 | exact run/instance、Findings、metrics、dataset、evidence 查询/筛选/导出 |
| Dry-Run | 明确多文件组及角色、选规则、临时结果，不默认发布 |
| Agent/报告 | 消费同一 run 与证据，准确说明缺失 |

保持 Axum SSR/minijinja + v2_viewmodels。不引入新前端框架。扩展规则查询、policy/plan preview、run/inspect、dataset 分页、evidence meta/read；实际 API 命名先 inventory 后遵守现有 conventions，保留 /api/v1/* 与兼容 URL。

GET 不扫描 RAW、不解析整库、不跑 check、不改有效版或采纳；允许合法可重建查询缓存。POST/PUT 复用 Host/CSRF 和授权范围校验；Job 实际完成/失败/取消，不返回假成功。

### 7.1 ReadModel 与 renderer

在 ReportViewModel 现有语义基础上增 normalized reader/query。Web、Excel、HTML 和 Agent 不各自读 RAW / 重新判定；shared query 应位于适当 application 层，遵守 crate DAG（不能让 checks 依赖 web/reporting）。核对 agent 现有依赖并复用单一查询 API。

- 共用摘要：asset、target/baseline/scene、run_id、rule_version、selected rules、coverage、verdict、severity、evidence anchors。
- 统一过滤、排序、分页；按 block.kind + schema_version 选择通用 renderer。Metrics、Findings、Table 优先；Comparison/Matrix/Series/Mapping 按 metadata 展示；未知合法类型安全降级，不执行任意 HTML/JS。
- 结果态包括 empty/running/complete/fail/partial/error/unsupported/权限不足；不以空白或 0 代替未知。
- 数值及单位保留；null 明示；矩阵有文本状态，不只颜色；趋势按明确 revision order。安全证据查看；转义名称/日志，防 XSS。
- 大明细分页/流式、摘要优先，有界日志；打开页面不加载全部巨型 Facts/JSONL。

### 7.2 Excel/Offline HTML

保留已有工作表语义；扩展 Summary（运行、结论、覆盖）、Findings、Metrics、按选定 dataset 的 Details、Evidence Index。数值保持 cell 类型/单位/缺失，baseline/target 分离，sheet name ≤31 字符且去冲突；防 Excel 公式注入（用户字符串不当公式执行）、行数超限分表或明确截断并保留完整证据。报告只读生成，不跑检查也不改业务事实；验收打开真实 xlsx 检查数据，不仅检查文件存在。离线 HTML 展示授权摘要和相对证据。

### 7.3 Agent/CLI

Agent 保持已有只读工具、有界输出（实际代码约 16 KiB）、CAS 提案护栏。双源结构化事实（现有投影）与 RAG 文档证据若已启用则明确区分；引用 exact asset/run/rule/version/file，说明缺口、范围和阈值，不自由改规则/采纳/源库，不将内网数据传到外部。接入 Skill 属开发流程，不等于生产 QA 自动执行规则。

CLI 复用 ai-lib-qor-rs 的实际命令/参数，扩展可发现的 rules list/show、policy/plan preview、run/inspect/export 功能（具体名称看现有 help）；Web 与 CLI 共用 plan/run service，使用相同状态及 report path，不独立猜 latest。

## 8. 旧脚本与 Skill 接入（P2B）

在实际 Agent/Skill 目录中扩展已有规则接入 Skill（先检查引用路径存在性，不建立同义 Skill）。要求下列工作流和产物：

| 步骤 | Codex/AI 工作 | 验收证据 |
|---|---|---|
| 导入 | 登记旧脚本/Skill、权限、来源/hash、运行环境 | 清单，不执行未知脚本 |
| 理解 | 提取目的、输入、判定、例外、阈值、覆盖 | 规则草案、不确定项及工程师确认 |
| 适配 | 选择现有 native、外部 wrapper、EDA adapter | 复用 Facts/规则，无重复 ID |
| 实现 | manifest、参数 schema、typed output、代码 | 可运行候选 |
| 测试 | 正常、异常、缺失、不适用、边界、错误、golden 差分 | fixtures、命令、差异与原因 |
| Dry-Run | 隔离实际/脱敏样本，对比历史 | 误报/漏报/覆盖/性能、日志 |
| 审核 | 业务 owner 确认语义、阈值、权限、版本 | 人工审核记录，禁 AI 自批 |
| 发布 | 在批准范围注册、启用、可停用/回退 | 版本和 Policy 记录 |
| 演进 | 问题反馈、业务改变、测试与升级 | 新 revision，保留历史 |

差分比较对象、数值、单位、状态，不只比 report 文本。旧脚本 bug 需复现/审核语义变化/升级版本；无基准标待审核。无法确定性规则化的 Skill 保留专业分析能力，不自动给 PASS。每条候选提供 definition、实现/adapter、测试、README（语义/输入/限制/expected）、审核证据。内网脚本/样本/工具路径只存批准本地配置。

### 8.1 四个代表性规则 + 扩展性规则

1. LEF_LIBERTY_PIN_MATCH：复用 Pin 检查，最新 LEF × 最新 Liberty，集合差；PG/方向/歧义按真实实现确认。Findings + typed table + metrics。
2. LEF_MACRO_DIFF：复用或适配尺寸/属性差异；相邻 effective、数值/单位/baseline/target/delta、明确阈值。不能擅把所有变化当 FAIL。
3. PVT_RC_CORNER_DIFF / Coverage：复用 PVT lexer、corner_acceptance 和自定义规则；若原规则只是 diff，不强行变完整性，新建独立 coverage rule；未配置预期集合为 INCONCLUSIVE。P/V/T/RC/View 长表及矩阵、unknown/N/A/缺失区分。
4. 外部脚本/EDA：无机密 synthetic mock script 真实子进程，验证 v1 adapter/v2 protocol、metrics/evidence/findings、超时/取消/非零/无效输出。已有合法 PrimeTime 环境再真实联调；否则 EDA NOT_RUN，模拟 read_lib 不代表库可读。

第五条扩展验证 DEMO_FILE_MANIFEST_COUNT（synthetic/testing only）：仅新增 rule definition、implementation/adapter、fixture、必要注册配置和 docs；不得修改核心 runner、Effective、通用 Web/Excel/Agent。真实运行自动展示、导出、可查询。生产默认禁用。

## 9. 逐阶段施工与门禁

P0A/G0A：基线报告、逐个核实 B01–B07，先修 v1 writer 和语义错误、真实路由无假成功。输出 schema/route/指针/producer-consumer 表和失败回归；核心阻断不解决不得继续发布。

P0B/G0B：资产/track/reference 强类型或规范化 adapter，统一 resolver/plan；保留 effective_composition/ip_partition/path_acceptance。T01–T10、T21–T23 通过；旧记录摘要一致、跨轨拒绝、latest 变化不污染计划、accepted 不变。

P1A/G1A：扩展 qor-checks registry + application plan/runner/复用/取消/状态；旧默认 Policy parity；T11–T20、T24–T28，通过实际 mock subprocess，旧规则全部可发现执行。

P1B/G1B：v2 schema、typed struct、reader/writer、引用校验、原子发布、v1 adapter、回滚；T29–T40。错误记录不发布，历史不改写；旧读取兼容。

P2A/G2A：reporting/WorkBench/jobs/security/CLI/Agent 贯通；T41–T52；真实 HTTP+DOM 或浏览器、Excel 实际内容、GET 只读、各业务场景与状态。

P2B/G2B：四个代表规则与接入 Skill、第5条扩展验证、人工评审；T53–T57。真实 EDA 缺环境须单列。

P3/G3：性能、并发、恢复、全量 fmt/clippy/test/build/Python compat；T58–T65；全部变更、迁移、限制、验收证据和回滚交付。更新相关架构/ADR，不能只留过期 Python 路径。

## 10. 落地测试设计（必须执行，不能只撰写测试计划）

### 10.1 固定 synthetic fixture

优先扩展已有 fixture builder，而不是引入重型外部数据。每次测试从 tempdir 创建真实可解析最小 LEF、Liberty、Verilog、README/TXT、RAW manifest 与 Formal 软链接/快照；检查实际输出 schema、来源、hash、业务字段。仅 synthetic 样本可进仓库。

建议 fixture A：

| 资产 | 交付/快照 | 成员内容和预期 |
|---|---|---|
| Vendor V / Source L / IP A | D1 FULL | LEF MACRO_A width=10 µm、高=5 µm；Liberty A/Z 两 Pin；2 个合法 Corner |
| 同 A | D2 PATCH | LEF width=10.2，仅覆盖 LEF；继承 D1 Liberty；成员来源 D1+D2；规则阈值在 fixture 显式声明 0.1 µm，故尺寸检查 FAIL |
| 同 A | D3 PATCH | Liberty 缺 Z / 新增 TEST，LEF 继承 D2；Pin 差异为 missing Z、extra TEST；保留完整证据 |
| 同 A | D4 FULL | 只包含新包提供的成员；旧 D1/D2/D3 不自动继承，缺成员明确显示；不自动找历史补齐 |
| 同 L / IP B | D1/D2 可形成同名 rev_0001 / rev_0002 | 用不同 Macro/Pin；A 与 B 路径/结果/采纳独立 |
| 另一 Source L2 / 同名 IP A | 独立版本 | 不自动聚合或串轨 |
| Formal NL stage 1/2 | 已登记快照 | 分别对应某一有证据的 RAW 或不同文件；同名对象可内容变化；保存 snapshot_id + source ref |
| Dry-Run | 两组 LEF/Liberty 临时文件 | 多文件不串组，不污染生产历史 |

D2 不应额外复制 D1 文件到 Delivery 记录，而是 Effective 成员引用 D1；D4 缺失是 FULL 重置后的实际成员，不把普通 PATCH 缺交付文件推断为删除。若实际解析器要求不同正式语法或文件名，应生成能被真实 parser 接受的最小样本；基准配置与期望表同步说明。正式规则是否把 extra/missing Pin 定义为 FAIL 需按业务实现确认；fixture 可专门配置确定性测试规则，不修改生产默认阈值。

再定义 fixture B（成本与故障）：N 个可复用 Liberty/LEF，多个规则共同使用同 Facts；合成 dataset 100k 行（不把巨文件提交，动态生成）；mock subprocess 正常、sleep、非零、无效 JSON、stderr/输出超限、子进程、恶意相对路径；两个同时运行、取消和人为失败点。用注入的固定时钟/ID 生成器验证同秒冲突，不依赖随机睡眠断言。任意注入只能 test feature 或 fixture，不面向生产 API。

### 10.2 最小自动化测试矩阵（65 个验收用例）

每个编号对应可执行测试或注明实际命令/测试函数；一个测试可覆盖多个编号。实际断言应包含真实值、文件内容/数量、状态和副作用，而非仅 HTTP status。

#### 资产与版本：T01–T10

| ID | 输入/动作 | 关键断言 |
|---|---|---|
| T01 | RAW-only D1 | 正确生成成员、业务 IP、源引用，不依赖 Formal |
| T02 | Formal seed + RAW 增量 | 初始化/水位遵循既有配置，Formal 不伪成交付 |
| T03 | D1 FULL→D2 PATCH | 宽变化，Liberty 继承，members 全集、changes 差异正确 |
| T04 | D3 PATCH→D4 FULL | FULL 清空旧继承链，保留历史，来源完整 |
| T05 | 排除 delivery/file/member、重排 | 新 revision 正确，重复同配置无新增，原历史 hash 不变 |
| T06 | 同名 rev 的 A/B IP | 所有 effective/index/check/accepted 分轨隔离 |
| T07 | 同名 IP 跨物理 L/L2 | 不自动合并、不串查 |
| T08 | 新来源同 hash/同路径内容变/未知 | 三种来源内容变化语义分别正确 |
| T09 | PASS/FAIL 分别运行 | accepted 不变；显式采纳/回退沿用原事务及审计 |
| T10 | 多 Formal stage/snapshot | 成员真实、Formal 与 RAW 区分；stage 精确定位 |

#### 规则与计划：T11–T28

| ID | 输入/动作 | 关键断言 |
|---|---|---|
| T11 | 注册所有已有 builtin | 列表、ID、版本、data requirement、实现一一对应，无虚构入口 |
| T12 | duplicate ID/version 异 digest | 拒绝、既有 registry 不变 |
| T13 | 缺参数/未知参数/非法类型 | schema 验证，诊断准确，不执行 |
| T14 | Policy / asset override / run override | 优先级、同级冲突、冻结参数摘要正确 |
| T15 | 默认策略与旧执行 | 代表规则语义 parity，明确经审核的差异 |
| T16 | IP type/view/scene 不适用 | 可解释 NOT_APPLICABLE 或显式 NOT_RUN，不假 PASS |
| T17 | 适用但缺必要文件 | INCONCLUSIVE/error，expected coverage 不造满 |
| T18 | 同一 rule 多 scope 实例 | instance_id/结果分离，不丢 |
| T19 | ManifestOnly 与 InterfaceSummary | 不加载无关完整 Facts，解析计数可观测 |
| T20 | 多规则共享同 Facts | 相同 cache key 只解析一次；新 parser/options 失效 |
| T21 | latest vs previous + 无 previous | 真确定位；无基准不伪造；禁止跨轨 baseline |
| T22 | 累计 D1→D2→D3 | 相邻两对、明确顺序，变化证据完整 |
| T23 | 计划后 latest 改变/输入 hash 漂移 | 固定原 target；内容变化报告失效，不偷换输入 |
| T24 | 人工确认 view_pairing / PVT 配置 | resolver 保留配置，输出符合配对/阈值 |
| T25 | 外部脚本 v1/v2 正常真实进程 | JSON 请求含准确 scope，结果 protocol/schema 可读，artifact 归档 |
| T26 | 非零退出、非法 JSON、未知协议 | 执行 ERROR/诊断，不作库 FAIL/PASS，不污染正式指针 |
| T27 | 超时/取消/stderr 大输出/子进程 | 有界时间和输出、资源回收、正确状态无死锁 |
| T28 | 绝对输出路径、../、symlink、未授权执行/输入 | 拒绝，外部哨兵文件 hash 不变，秘密环境不泄漏 |

#### 结果协议与存储：T29–T40

| ID | 输入/动作 | 关键断言 |
|---|---|---|
| T29 | effective/dry/formal 真实 writer | v1 writer 输出按对应 schema 校验所有 required/summary/enum |
| T30 | v2 run + rule result + typed block | 全部 schema/refs/digest/数量验证，不仅 validate 外层 |
| T31 | 损坏 block/错误引用/hash mismatch | 阻止发布；错误可定位，无误更新 latest |
| T32 | 8 eligible 8 checked 2 findings | FAIL、问题数/coverage/各消费者摘要一致 |
| T33 | 100 eligible 80 checked 0 findings | INCONCLUSIVE；80% 按同单位；未查20明确 |
| T34 | 已证实 FAIL + 部分缺失 | 保留 FAIL + 不足覆盖；执行部分态明确 |
| T35 | 全部不适用、零规则、未执行/error | 不给整体 PASS，区分各状态 |
| T36 | typed number/string/null、单位、delta、NaN | 正确类型/精度/缺失，非法数值或类型拒绝 |
| T37 | matrix 长表 / series | 不重复 pivot，缺失非0，版本顺序不按名字误排 |
| T38 | Finding 在多版本同逻辑问题 | fingerprint 稳定，跨轨/不同问题不碰撞；Finding ID 独立 |
| T39 | 旧 Python/Rust v1、损坏历史、v2-only | 合法兼容，坏结构显式，legacy unknown，不伪造；旧历史 hash 一致 |
| T40 | 迁移试点→切换→回滚 | 唯一权威，v1 投影 schema 合法关联同 run，指针恢复，不删除历史 |

#### 端到端：T41–T52

| ID | 输入/动作 | 关键断言 |
|---|---|---|
| T41 | HTTP 规则页/API | 数据来自 registry，同 ID/version/适用/状态；无模拟条目 |
| T42 | asset detail RAW / Formal | 版本、成员、来源、采纳、stage 对应真实记录 |
| T43 | Web 发 SINGLE、REV_DIFF、累计 | 实际 Job + run + artifact，target 正确，Job 状态可观察 |
| T44 | Formal 自身与对齐 | 不混来源/角色；新旧 stage 结果定位准确 |
| T45 | Dry-Run 多文件/组 | 实际结果且生产 L1–L3/log/latest/accepted hash 不变 |
| T46 | 重开历史报告 | 定位 exact run，不按当前 latest 或仅 revision 匹配 |
| T47 | 渲染 metrics/findings/table/compare/matrix/series/evidence | typed 数据、缺失、错误/partial/N/A/unknown block 可见；无脚本执行 |
| T48 | Excel/HTML 导出同 run | 实际 xlsx 可读，计数/数值 cell/单位/缺失一致，公式注入安全；不触发检查 |
| T49 | CLI 相同计划/检查/inspect | 同应用逻辑，现有 help/兼容命令正常，无重复 latest 推断 |
| T50 | Agent 工具查询 | 真实结构化事实、exact run ID/rule version/evidence，分页有界；不可越权写入 |
| T51 | GET/read/report repeated | 监测 RAW scan/parse/check 调用次数为0、业务记录 hash 不变 |
| T52 | POST 无 CSRF/危险路径、失效 Host、取消 Job | 拒绝或真实状态转换，既有 security 不退化 |

#### 规则接入与可扩展性：T53–T57

| ID | 输入/动作 | 关键断言 |
|---|---|---|
| T53 | D3 Pin 缺失/新增 | missing Z / extra TEST（按 fixture 规则），问题列表、typed diff、覆盖、证据 |
| T54 | D1→D2 Macro width 10→10.2 | delta 0.2 µm，fixture 0.1 容差下 FAIL；保留数值列 |
| T55 | PVT 预期 3、实际 2 / 预期未知 | 缺1可确定、覆盖2/3；预期未知 INCONCLUSIVE；不猜 Corner |
| T56 | mock EDA 日志正常/警告/License 不可用 | 结构化 metrics/finding/evidence，License error 非质量 FAIL；真实 EDA 独立 NOT_RUN/实测 |
| T57 | 新增 DEMO_FILE_MANIFEST_COUNT | 执行、Web 动态展示、Excel、Agent 查询通过；diff 不改通用 runner/renderer/agent/Effective |

#### 系统性与恢复：T58–T65

| ID | 输入/动作 | 关键断言 |
|---|---|---|
| T58 | 多个同日/同秒 run 并发 | run_id/path 不撞，不覆盖历史 |
| T59 | 旧版 Job 后完成，新版先完成 | latest 不倒退，旧版可查询历史 |
| T60 | 注入 staging/commit/pointer 失败并重启 | 无半发布；可确定恢复；已发布不可变 |
| T61 | 投影禁用/删除/损坏（隔离）后重建 | 文件权威不变、查询语义和摘要一致；无新 DB |
| T62 | cache-clean dry-run 与实际隔离清理 | 仅可重建/无引用数据被回收；所有证据和历史可读 |
| T63 | parser/rule/policy/source/renderer 变化 | 失效矩阵命中范围准确，不重算无关资产/规则；统计缓存命中 |
| T64 | 100k rows、N 库多规则、warm/cold、取消并发 | 分页有界、无整库重复解析、记录耗时/内存/IO/产物大小；可解释回归 |
| T65 | Rust fmt/test/clippy/build 和 Python 回归、启动/Route-A smoke | 全量结果/失败明细、生产 RAW/NL 未触碰、git diff 安全；无法运行明确阻断 |

### 10.3 验证方式与证据

- 纯单元：规则匹配/参数/schema/typed data/fingerprint、planner、状态聚合；不得以只 mock application 替代集成。
- 集成：真实 storage、真实 parser、真实 writer、实际 executable 子进程、artifact read；用临时目录。
- HTTP：优先现有 build_router/测试服务；读取实际 body/DOM 及任务状态、触发真实 Job、检查持久化。浏览器实测 RAW、Formal、检查历史、规则页、Dry-Run 和错误/空状态；有条件录截图（只 synthetic）。
- 导出：使用已存在的 xlsx 验证工具/批准依赖，打开文件并读取实际单元格与类型；对照 JSON/ReadModel，校验公式注入。不能只验证 ZIP magic/文件大小。
- Agent：调用实际 read-only tool 或直接契约集成，不依赖在线 LLM；LLM 集成在组织允许的内网环境另测，记录 NOT_RUN。
- 生产联调：获得用户授权、独立只读/沙箱 work，采用脱敏/真实 1–2 IP 与历史报告人工对比，保留证据在内网。真实 EDA License、真实供应商版本、业务阈值属于生产验收，不得用 mock 代替。

性能基准：同一机器、工具链、fixtures、规则集，冷暖各至少 3 次，记录 p50/p95 或各轮值、峰值 RSS（若工具可用）、disk IO/产物量、解析次数/cache hits、HTTP 分页数量、失败率。基准使用原 benchmark 或 synthetic；对于当前未实现操作记 N/A，不凭空填速度。硬门禁：GET 无业务 scan/parse/check；同一 cache key 每轮复用；明细分页上限生效；同秒无覆盖。建议相同工作负载时中位耗时/峰值 RSS 若退化超过 10% 必须调查并反馈，非绝对性能承诺，差异须解释和用户确认。性能不以减少正确性/覆盖换取。

## 11. 交付物、证据模板与提交管理

Codex 应在仓库现有 docs/ 或合适位置保存，测试产物/工作目录不提交私有数据。不要求新建平行架构文档；核心契约改变时更新既有 steward/first-principles/ADR。

| 交付 | 内容 |
|---|---|
| Baseline Report | HEAD、环境、现有模块/规则/接口、已存在问题、复现证据、旧测试 |
| ADR | 资产/规则/质量边界，结果 v2 权威、兼容/回滚，任何偏离的决策与原因 |
| Schema/Contract map | producer、validator、storage、reader、authority、版本、失效、兼容测试 |
| 实际代码 | 最小差异，保留现有 crate DAG；按 P0A–P3 逐阶段提交 |
| 测试夹具/测试 | T01–T65 对应可执行路径、fixtures、golden 或能验证的断言 |
| Rule onboarding 指南/Skill | 旧脚本/Skill 适配流程及第5条扩展试验 |
| Usage | 实际 CLI help/命令、Web 启动、规则测试/启用/停用、检查/报告/迁移/回滚 |
| Validation Report | 实际命令与退出码、各测试/阶段证据、剩余风险和生产验收缺项 |

验收报告逐条采用：

~~~text
阶段/测试ID:
基准/当前 commit:
测试名称及源码路径:
环境和隔离数据路径:
执行命令:
预期:
实际结果:
状态: PASS / FAIL / BLOCKED / NOT_RUN
证据: 测试输出摘要、结果/指针/sha256（敏感信息脱敏）
缺陷编号及修复 commit:
待人工确认:
~~~

不得把计划中的测试数写成通过数。记录实际 pass/fail/ignored/skipped，说明环境阻断。测试越多不是目标，关键是对应真实业务不变量和副作用。需要用户确认的阈值/政策列决策清单。

推荐 commit 顺序（以实际内容命名）：
- fix(qor): validate existing check result and repair confirmed parity defects
- refactor(qor): preserve asset identity and resolve typed check targets
- feat(qor): register versioned checks and policies across executors
- feat(qor): introduce typed result contracts and compatible readers
- feat(workbench): unify report and quality views across consumers
- test(qor): onboard representative rules and prove extension
- test(qor): validate recovery, concurrency and performance

每阶段 git diff --check、git status --short、变更统计、测试和影响范围。不要混进无关格式化、依赖升级、密钥/日志。若第三方脚本来源不明确，仅记录候选，禁止上线。

### 11.1 最终 DoD（必选）

- [ ] 资产、版本、规则、目标、运行、结果、证据语义及身份明确；不破坏 RAW-first / Formal / accepted。
- [ ] 原有 FULL/PATCH、分轨、latest/previous、FileIndex/Facts、人工采纳回归通过。
- [ ] 旧 v1 writer/reader 合法；v2 兼容、唯一权威、原子提交、回滚实测。
- [ ] 三方向检查和 Dry-Run 均真实可运行；不污染正式记录。
- [ ] 四种代表性规则覆盖结构化、多样结果及外部协议。
- [ ] 第5条规则不修改核心 runner、通用 Web/Excel/Agent 即实现端到端。
- [ ] Run/Error/Quality/Review 相互独立；零覆盖、不适用、License 异常不假 PASS。
- [ ] 原始脚本与 Skill 有接入流程、实际 fixture、人工审核门；生产规则不自我发布。
- [ ] Web 和 Excel/CLI/Agent 同 run/同语义，GET 无重任务；安全、分页、取消、并发、恢复通过。
- [ ] 所有 G0A–G3 对应测试有实际证据；缺环境/真实业务验证标记，未验收项不写完成。
- [ ] git diff 无密钥、真实库、工作产物、超限大文件；历史文件摘要不变。
- [ ] 提交分阶段完整，未经授权不推送；列出待确认决策和实际使用命令。

成功定义不是“规则页面出现了几个按钮”，而是可持续增加规则、结果可信、历史可追溯、不同消费端一致，资产和质量事实不被展示或 AI 改写。

## 12. 参考先进开源方法与取舍

参考项目及官方资料（上一轮讨论已查阅公开资料；本任务只借鉴语义，不直接引入这些平台或依赖）：

| 来源 | 可借鉴 | 本项目选择 |
|---|---|---|
| [OpenMetadata Data Quality](https://docs.open-metadata.org/v2.1.x/how-to-guides/data-quality-observability/quality/configure) / [源码](https://github.com/open-metadata/OpenMetadata) | Test Definition/Case/Suite/Result、资产关联 | Rule/Policy/PlannedRule/Result 分离，不建大平台 |
| [Great Expectations](https://docs.greatexpectations.io/docs/core/introduction/gx_overview/) / [源码](https://github.com/great-expectations/great_expectations) | Data Asset、Expectation Suite、Validation Definition、Checkpoint/Result | 规则集与目标解耦，共用计划 |
| [Dagster Asset Checks](https://dagster.io/docs/guides/test/asset-checks) / [源码](https://github.com/dagster-io/dagster) | 资产相关检查、类型化 metadata、可选质量门禁 | 以资产中心、复用现有 Job/Facts；不引入 Dagster |
| [OpenLineage object model](https://openlineage.io/docs/1.47.0/spec/object-model/) / [Facets](https://openlineage.io/docs/spec/facets/) | Dataset/Job/Run、扩展元数据 | 固定输入及版本、运行血缘、扩展结果；不建专有 lineage 服务 |
| [KLayout Marker Browser](https://www.klayout.de/doc/manual/marker_browser.html) / [源码](https://github.com/KLayout/klayout) | Cell/Category/Marker/Report Database | Finding、实体定位和证据浏览 |
| [SARIF 2.1.0](https://docs.oasis-open.org/sarif/sarif/v2.1.0/sarif-v2.1.0-os.pdf) | rule/result/artifact/location/fingerprint | 稳定问题身份、证据引用，不硬套静态分析协议 |
| [IP-XACT IEEE 1685](https://www.accellera.org/activities/working-groups/ip-xact) | Component/Interface/View/FileSet 元数据 | 业务 IP 与文件视图分离，不强制采用 XML 全标准 |
| [Eric Evans DDD](https://hillside.net/plop/plop2002/final/DomainDrivenDesign_Excerpt_PLoP2002.pdf) | 核心领域、通用子域 | 资产有效版、专业规则和质量事实为核心，存储/UI/Agent 为支撑 |

不存在一套单一的“最先进平台”直接解决 AI Lib 的 PD 库组建问题。工程选择是借鉴成熟系统的方法、复用已有 Rust 代码，在稳定契约下演进；不以增加框架数量为成功指标。

## 13. 启动 Codex 的简短提示

将本文件加入 Codex 上下文，指令：

> 按《AI Lib：资产与质量治理架构演进——Codex 实施及验收规范》执行。先核对本地真实 HEAD、AGENTS 与现有代码，完成 P0A 基准及阻断缺陷复现；按 P0B、P1A、P1B、P2A、P2B、P3 逐阶段增量实施和测试，每阶段提供具体变更、命令、测试 ID、证据和未验收项。保留现有 RAW-first、L1–L3、ADR-0007、accepted_effective 及历史数据，不推倒重写、不新增未授权数据库，不修改生产源库。对于需业务确认、真实 EDA 或环境缺失项明确暂停对应门禁并说明；其余不受阻的工作继续。最终以 T01–T65 与 DoD 实证交付，未经授权不 push main。不要仅生成方案，必须实际修改代码、执行测试。

