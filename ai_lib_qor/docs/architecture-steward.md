# ai_lib_qor 项目架构与维护基线

更新：2026-12-07。本文按当前本地源码和自动化测试结果整理；本工作区未识别为 Git 工作树，分支、HEAD 与未提交状态为**未知**。本文记录代码事实与工程边界，不是生产验收报告。

RAW 审查与 NL 正式使用的分工、L1–L3 职责和交互审查见 [项目第一性原理](architecture-first-principles.md)。

Rust 工作区的 FULL/PATCH 有效版组建、不可变修订及 RAW/有效版展示边界见 [ADR-0007](decisions/ADR-0007-rust-effective-composition.md)。

## 项目目标与核心数据链

面向 Vendor、来源库与有效版本（含单物理库多业务 IP 分轨），自动或受控地推进三层数据链（L1 来源 → 业务 IP 分轨 → L2 有效版本 → L3 文件索引），按需解析可信 FileFacts，执行可插拔 QoR 检查，并为 CLI、Web 页面、只读 JSON API 与 Excel 报告提供一致的只读查询语义。系统为**文件权威驱动的模块化单体**，可选启用 Python 标准库 `sqlite3` 可重建查询投影层（见 [ADR-0002](decisions/ADR-0002-persistent-projection-choice.md)，无第三方 DB 依赖，可随时删除重建或降级回纯文件读取）。输入/输出契约、Python 3.11.10 红线与防漂移守卫详见 [io-and-architecture-contract.md](io-and-architecture-contract.md)。

```text
L1 来源层（只读扫描外部目录，追加不可变归档；物理层零感知业务 IP）
  RAW 总目录 ──> delivery/delivery_*.json + raw_observations.tsv
  Formal NL ──> formal/formal_*.json + formal_observations.tsv（无变化时仅写 UNCHANGED 心跳行）
                      │
                      ▼
业务 IP 分轨层（可选，仅在 work/path_sources.json 配置 ip_list 时启用；增量保护人工已确认 tracks）
  work/libraries/<vendor>/<library>/ip_partition.json（按双主键隔离，只读兼容旧 work/ip_partition_<lib>.json；tracks + needs_review[conflicts/unassigned] + auto_trace）
                      │
                      ▼
L2 有效版本层（纯基于 L1 自动演进或显式预览发布；计算与采纳指针按轨道独立）
  单轨库：effective/effective_<lib>_NNN.json + latest_effective.json / accepted_effective.json
  多轨库：effective/effective_<lib>__<ip>_NNN.json + latest_effective__<ip>.json / accepted_effective__<ip>.json
                      │
                      ▼
L3 统一索引层（按归档内容 SHA-256 指纹校验；未变库自动跳过重建；多轨视图由 path_query 只读投影）
  file_index.json + .file_index_manifest.json
                      │
                      ▼
QoR 检查与报告层（数据持久化与报表渲染解耦；严格限定在同一业务 IP 轨道内比对）
  按需解析 ──> facts/fact_ca_<VIEW>_<hash16>.json.gz（按物理文件跨轨道/跨版本共享，免重解析）
  插件检查 ──> log/check_<lib>_rev_*_<YYYYMMDD>.json 或 log/check__<ip>__rev_*_<YYYYMMDD>.json（结果一致自动复用，同日变更补 _2）
  按需渲染 ──> 对应 .xlsx（支持 --no-excel / 懒生成 + 原子落盘缓存）
```

## 存储职责分离（权威历史 vs 可重建缓存）

| 分类 | 目录 / 文件 | 权威性 | 清理与重建策略 |
|---|---|---|---|
| **权威不可变历史** | `delivery/delivery_*.json`、`formal/formal_*.json`、`effective/effective_<lib>_NNN.json`、`effective/effective_<lib>__<ip>_NNN.json`、`log/formal_check_*.json`、`work/archive/<ts>_轨道重建/`（Policy A 无损轨道重建归档） | 权威业务记录 | 严禁覆写或自动删除 |
| **业务分轨与决策配置** | `work/path_sources.json`、`work/corner_acceptance.json`、`work/libraries/<vendor>/<library>/ip_partition.json`（兼容旧 `work/ip_partition_<lib>.json`）、`work/libraries/<vendor>/<library>/view_pairing.json`、`work/agent_config.json`（0600、不入库） | 人工可编辑权威配置 | 增量匹配严格保留已确认 `tracks` 与 `manual`/`agent_confirmed` 配对；变更写 `log/decision_events.jsonl` 审计并触发 `plugin_params_digest`/`corner_acceptance_digest`/`pvt_rc_rules_digest`/`view_pairing_digest` 失效 |
| **权威检查与审计** | `log/check_*_<YYYYMMDD>.json`、`log/formal_check_*.json`、`log/overall_*.json`、`log/*.tsv`、`log/*.jsonl`（含 `decision_events.jsonl` 与永久 `review_notes.jsonl`）、`work/formal_observations.tsv`、`work/refresh_history.jsonl` | 不可变结论与审计 | 严禁覆写或被缓存清理/会话淘汰删除 |
| **状态指针** | `latest_delivery.json`、`latest_formal_*.json`、`latest_effective[__<ip>].json`、`accepted_effective[__<ip>].json`、`latest_check[__<ip>].{json,xlsx,html}`、`latest_formal_check_[__<ip>__]<nl>.{json,xlsx,html}`、`latest_overall[__<ip>].{xlsx,html}` | 指向权威文件与同名派生报告的相对软链接 | 计算最新与人工采纳按轨道严格分离；离线 `.html` 与 `.xlsx` 同名同目录并排落盘 |
| **可重建派生缓存** | `file_index.json`、`.file_index_manifest.json`、`facts/fact_ca_*.json.gz`、`log/*.{xlsx,html}`、`log/.auto_effective_state[__<ip>].json`、`log/.fingerprint_cache.json`、`work/.formal_link_cache_<nl>.json`、`work/.formal_observation_state.json`、`agent_sessions/*.jsonl`（默认每库保留 20 条，可配 `workbench.agent_session_retention`）、`work/.catalog/projection.sqlite`（v2.3 · 12 表，可由 `AI_LIB_QOR_CATALOG_DB` 重定向至本地 SSD）、`work/.jobs/` | 派生投影/缓存/工作会话 | 可按保留策略滚动淘汰或通过 `storage-stats` / `cache-clean` 管理；`clean_orphan_facts` 同时保护现役 `check_*.json`、`formal_check_*.json` 与 `work/archive/` 归档检查所引用的共享事实 |

## 模块与代码职责（路径式主线）

| 位置 | 当前职责 | 边界与说明 |
|---|---|---|
| `pyproject.toml`、`.github/workflows/ci.yml`、`docs/schema-compatibility.md` | 标准 PEP 621 打包配置（`ai-lib-qor` 入口与 `schemas` 数据文件）、CI 测试流水线与 Schema 兼容演进规范 | 支持 `pip install -e .` 与 `PYTHONPATH=src` 双模式；`effective_path` 与 `check_result_path` 已按只增不删原则扩展可选 `business_ip` / `ip_type` / `track_id`。 |
| `versions/runtime.py`、`versions/store.py` | 零依赖运行时进度/取消原语（`JobCancelledError`/`check_cancel`/`emit_progress`）、组合根依赖注入 Hook 注册表（`register_hook`/`get_hook`）、本机内核态 `fcntl.flock`（含运行时锁序强制校验：先库锁后根锁、禁止同线程重入与同级逆序，不做超时抢锁）及带 `lru_cache` 缓存的 Schema 校验（含 `path_sources.schema.json` 与 `ip_partition.schema.json`） | 最底层基础设施，不依赖任何上层业务或 UI 模块；跨主机 NFS 分布式锁留待真实部署环境专项验证。 |
| `cli.py` | 统一 CLI 入口（自动装载 `plugin_modules`；支持 `--format json\|table`、`partition-ips`、`path-tracks`、`--ip` / `--ip-type`、`check-pending --include-outdated`、检查 `--plugins` 与 `path-unadopted-ignore/unignore`） | 主线涵盖 `refresh*`、`partition-ips`、`path-tracks`、`check-pending`、`minimal-check-*`、`export-overview-excel`、`accept-revision`、`storage-stats`、`cache-clean`。 |
| `sources/root_inventory.py`、`sources/config_reader.py`、`sources/minimal_delivery.py`、`sources/layout.py` | 纯 L1 盘点 `inventory_sources`（单库 L1+Formal 精准作用域、新交付按 `delivery_<lib>__<version>.json` 命名且无 `_001` 仅碰撞时补序、记录 `directory_mtime`、可扩展 `VIEW_EXTENSIONS`（含 `.oas`/`.oasis` → `OASIS`）与 `.view_extensions_state.json` 映射漂移告警、版本内目录软链三段式真实可达性证明跳过与显式告警）、单一来源配置读取 `read_registration_times`、纯交付排序 `order_deliveries`（优先目录日期 `version_date`，无日期或同日依次回退 `version_registration_times` → `directory_mtime`，同秒冲突拒绝猜测）、受控 5 子目录布局与 `formal_observations.tsv` 去重 | 物理事实层严禁感知业务 IP；绝不读取 `.gds`/`.db` 等原始文件内容；`build_from_roots` 仅作兼容薄封装，L2/L3 编排统一归口 `application/path_refresh.py`。 |
| `application/ip_partition.py`、`application/path_config.py` | 单物理库多业务 IP 文件级与版本级分轨引擎（见 [ADR-0005](decisions/ADR-0005-file-level-mixed-delivery-partition.md)：版本名仅提候选并始终核对技术文件，支持同目录多 IP 混装按文件拆轨、无 IP 名文件默认 `SHARED` 进参与轨道、文件级多命中可分别归属多轨道）、统一只读 `resolve_track_membership`/`is_member_allowed`、只读存量串轨审计 `audit_library_partition`、`work/libraries/<vendor>/<library>/ip_partition.json` 增量读写（严格保留人工已确认 `tracks` 与 `selections`）、`ip_type`/`ip_list`、`effective_init_policy`（全局默认 `delivery_first`，按库可覆写 `formal_seed`）、`skip_parse_views` 与 `liberty_parse_filter` 策略 | 未配置 `ip_list` 的库 100% 保持单轨行为；同一版本仅在所有参与轨道具备显式文件级 `selections` 时允许跨轨道共享；`skip_parse_views` 与 `liberty_parse_filter` 跳过文件零磁盘读取并标为 `NOT_CHECKED`。 |
| `application/minimal_effective.py`、`application/path_acceptance.py` | L2 有效版本初始化/演化/预览/恢复：成员作用域（Axis A：`effective_scope = auto\|formal_manifest\|technical_only\|all_files` + `effective_exclude_patterns`）与版本追新（Axis B：`effective_init_policy = delivery_first\|formal_seed`）严格正交解耦；`effective_operations[__<ip>].tsv` 显式 `watermark=[...]` 为 L2 水位唯一权威源（`INITIALIZE` Formal 种子不构成交付完成水位，`.auto_effective_state[__<ip>].json` 降级为纯缓存，滞后追平折叠为单次 `AUTO_UPDATE` 且 `formal_manifest`/`formal_seed` 演化期守界 `include_new=False`）；支持按 `(library, business_ip)` 隔离多份 Effective 历史、指针、审计日志与水位，禁止跨轨道手工引用；独立人工采纳/回退及按 `ip_type` 聚合汇总 | `CheckResult PASS` 绝不自动改写采纳指针；手工 `restore_revision`/`apply_update` 写入不可变 `INTENT`/`PUBLISHED`/`RECOVERED` 水印，即使删除缓存或崩溃恢复亦严格保活。 |
| `application/minimal_file_index.py`、`application/path_query.py`、`application/path_refresh.py`、`application/catalog_projection.py`、`application/plugin_loader.py` | L3 物理 FileIndex 与 `file_index_manifest.v2`（同时将 `registration_times_sha256`、`path_normalization_sha256` 与 `file_identity.identity_semantics_sha256()` 纳入 `fast_stat` / `archive_fingerprint` 失效键，老 v1 manifest 自动一次性重建）、只读多轨投影 `build_track_index_view` 与 `PathDataQuery.list_tracks()`、统一只读检查查询 `find_latest_check`（按 `(revision, baseline, plugins, business_ip)` 精确匹配 + `runs.jsonl` 64KB tail-seek O(1)）、`catalog_projection.py`（Python 标准库 `sqlite3` 两层 10 表可重建投影：第一层运营目录 + 第二层 `check_items`/`object_change_events`/`effective_views`/`effective_objects` 摘要，单库写穿增量同步、外部变更 `folder_sig` 自愈、原子全量重建与跨库检索）、`check_tooling_status` 与 `plugin_modules` 装载器 | `minimal_file_index.py` 保持物理层纯净，多轨视图完全通过 `path_query.py` 只读投影；SQLite 仅为可重建查询缓存（`AI_LIB_QOR_CATALOG_SQLITE=0` 可一键回退纯文件查询），海量 Pin 级 `FileFacts` 明细仍保留在 `facts/fact_ca_*.json.gz`；打开页面/只读查询不扫描 RAW、不重跑分轨、未变库跳过重建。 |
| `facts/registry.py`、`facts/parsers.py`、`facts/_compat/` | 可插拔 View → Parser 注册表、签名（`parser_signature`）与 `current_parser_info` | 物理文件共享解析事实，不感知业务 IP；`file_facts_path.schema.json` 支持扩展 View（`^[A-Z][A-Z0-9_]{1,31}$`）并保留 5 类内置严格校验；LEF（2.6，支持 `OUTPUT TRISTATE`）、Liberty（`standalone-interface-4`，支持 `type()`+`bus()`、`bundle()/members()`、`pin(A,B)` 与晚声明 `direction`）、Verilog/CDL/SPICE（`PARTIAL`）。 |
| `checks/path_plugins.py`、`application/view_pairing.py`、`application/facts_pool.py`、`application/minimal_checks.py`、`application/path_batch.py` | 带版本号与元数据的可插拔检查插件（含 `LEF_LIBERTY_PIN_MATCH` 4 层配对与总线 `<> ↔ []` 归一、`LIB_DB_PAIRING` `ccs/nldm` 修饰符保留、零扫描 `pvt_inventory`）、`view_pairing.json` 决策槽与 6 点失效链（`view_pairing_digest`）、轨道严格隔离检查与 Diff、原子共享池+检查结果同锁发布边界、增量批量检查 `check_pending` | `CheckResult` 记录 `tooling`（含 `view_pairing_digest`）、`report_context` 及可选 `business_ip`/`ip_type`/`track_id`；`LEF_LIBERTY_PIN_MATCH` 跳过 `internal` Pin 并将仅 `EXTRA_PIN` 降为 `INCONCLUSIVE`（待人工复核）；共享池存放于库下第 5 受控子目录 `facts/`（见 [ADR-0004](decisions/ADR-0004-dag-boundaries-l2-cursor-and-extensible-contracts.md) 与 [ADR-0006](decisions/ADR-0006-view-pairing-slot-and-headless-agent-layer.md)）。 |
| `application/path_storage.py` | 只读磁盘占用统计（区分权威历史与可重建缓存，涵盖多轨 Effective/Check/Overall/State）与安全缓存清理 | Web 总览与存储 API 共用按库缓存。命中时仅检查目录和追加日志的元数据，发生变化时盘点对应库。其他外部原地改写在 60 秒后由首次查询重新盘点，CLI `storage-stats` 始终实时盘点。`clean_cache` 默认 `dry_run=True`，清理有完好 JSON 支撑的 Excel 缓存或无引用的共享事实。 |
| `reporting/check_renderer.py`、`reporting/qor_views.py`、`reporting/workbook_diff.py`、`reporting/path_workbook_model.py`、`reporting/work_overview_excel.py`、`reporting/excel.py`、`reporting/overall_excel.py` | 报告层 Excel 渲染编排（单版/库级/多轨渲染与只读重渲染）、可插拔 FileFacts 视图适配器、服务端分页/筛选、差异解包与多 Corner Pin 去重、v3 全工作区总览 Excel（支持多轨逐轨道展开、`P2 · 分轨` 待办及按 `ip_type` 生成 `02-IP类型汇总`） | 严格只读已保存结果；无 `ip_type`/多轨库的工作区维持原 2-Sheet 与前 16 列索引 100% 兼容。 |
| `agent/{config,playbooks,sessions,review_notes,tools,proposals,llm_client,runtime}.py`、`skills/*/SKILL.md` | 无头 QoR 质量审查顾问内核（Layer 6，零 Flask 依赖）：安全密钥加载（`0600` + 环境变量）、8 个零扫描 16 KB 截断 L1 只读工具（含精确 `check_name` 报告读取与脚本模板读取）、4 个核心 QoR 业务剧本并支持 Frontmatter 与 `<work>/skills/` 热插拔、共享 JSONL 会话持久化（可配 `workbench.agent_session_retention`，默认每库 20 条）与永久 `log/review_notes.jsonl` 审查纪要、CAS 保护的 `decision_proposal.v1` 两阶段提案引擎（支持 `view_pairing`/`library_config`/`ip_partition`/`corner_acceptance`/`workspace_skill`/`script_template`，严禁改 `src/` 源码或 `accepted_effective*`）、标准库流式 LLM 客户端与带步数熔断的工具调用循环 | Web 机不执行外部 EDA 工具；内置配置提案支持人工确认后经 `JobManager` 触发内置检查重跑；详见 [ADR-0006](decisions/ADR-0006-view-pairing-slot-and-headless-agent-layer.md) 与 `skills/README.md`。 |
| `workbench/path_app.py`、`workbench/routes_{pages,actions,api,agent}.py`、`workbench/refresh_forms.py`、`workbench/jobs.py`、`workbench/templates/path_*.html`、`workbench/static/` | 启动自动装载 `plugin_modules`、支持配置/环境变量控制 `max_workers` 与分页大小、薄页面适配层 + 完备无状态 `/api/v1/*` 读写 API（含 `view-pairing`、`pvt-inventory` 与 `agent/{status,config,offline-pack,proposals/{preview,apply},chat}`）、默认折叠伴随式 AI 侧边栏、单库配置抽屉与本机持久化作业管理 | 默认监听本机回环地址，支持客户端/Host 白名单与强制 CSRF 校验；全 AST 守护测试零白名单强制保障 **8 层严格单向 DAG**（`versions → sources → facts → checks → application → reporting → agent → workbench`）且 `agent/` 禁引 Flask。 |
| 旧代模块与 Schema 归档 | 已全部无损归档至 `archive/20261122_旧代源码与Schema归档/` | 源码包收口为纯路径式主线并符合 [ADR-0004](decisions/ADR-0004-dag-boundaries-l2-cursor-and-extensible-contracts.md) 分层 DAG 约束。 |

## 核心状态分离红线

- RAW 扫描观察 ≠ 可信交付；Formal 链接记录 ≠ 内容字节一致。
- 物理库交付归档 ≠ 业务 IP 轨道切分；自动匹配结果 ≠ 人工已确认 `tracks`（增量重跑禁止覆盖人工确认项）。
- 版本来源变化 ≠ 内容变化；运行 `SUCCEEDED` ≠ 质检 `PASS` ≠ 人工采纳（`accepted_effective[__<ip>].json`）。
- 未解析/部分解析（`NOT_CHECKED` / `PARTIAL` / `INCONCLUSIVE`）不得伪装为通过。

## 已知边界与后续待决项

1. **跨多物理库 Business IP 聚合检查**：当前已完成**单物理来源库内**的多业务 IP 分轨有效版本、独立检查、采纳与按 `ip_type` 汇总；若需跨多个独立物理来源库组装同一个 Business IP，仍待后续专项定义与实现。
2. **旧代 v1/v2/v3 模块收口**：现有测试仍覆盖旧代模块，在确认生产历史数据全部迁至路径式结构后，可规划分批归档下线。
3. **锁与分布式存储**：`versions/store.py` 聚焦本机内核态 `fcntl.flock` 并强制运行时锁序（先库锁后工作区根锁，禁止同线程重入与同级逆序），`JobManager` 仅依据本机 OS PID 与 `/proc/<pid>/stat` 启动 tick 回收已退出进程孤儿，绝不按超时强杀活进程；跨主机 NFS/HPC 高并发写入留待真实目标环境专项设计与压测，不以未验证的超时抢锁替代。
4. **Parser 深度**：Liberty 尚未覆盖 PVT Corner、PG Pin 与时序/功耗表；GDS/SPEF/UPF 等尚未纳入解析。
5. **生产验收边界**：开源 PDK 沙箱压测与单元测试不替代真实生产全量工艺库、大并发与故障恢复验收。
