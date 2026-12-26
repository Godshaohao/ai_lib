# `ai_lib_qor` 输入/输出契约与架构防漂移冻结规范

> **生效日期**：2026-12-07
> **适用范围**：`ai_lib_qor/` 全部源码、Schema、CLI、Web API、报告与测试。
> **核心目标**：在不破坏既有数据、不推倒重写的前提下，**锁死输入/输出膨胀与模块耦合漂移**。

---

## 一、运行环境硬红线（Python 3.11.10）

- 生产与本地统一运行环境为 **Python 3.11.10**（`.python-version`：`3.11.10`；`pyproject.toml`：`requires-python = ">=3.11.10"`；推荐统一通过 `.venv/bin/python` 与 `.venv/bin/ruff` 执行开发与测试）。
- **严禁使用 Python 3.12+ 语法或标准库特性**：
  - 禁止 PEP 701 f-string（表达式 `{...}` 内复用同引号、含反斜杠 `\`、单引号 f-string 内换行或 `#` 注释）；
  - 禁止 PEP 695 `type X = ...` / `def f[T](...)`；
  - 禁止 `itertools.batched`、`Path.walk`、`Path.full_match`、`os.path.isjunction`、`typing.override`、`sqlite3.connect(autocommit=...)`、`shutil.rmtree(onexc=...)`。
- **自动守卫**：`.agents/skills/ai-lib-check-extender/scripts/verify_extension.py` 第 `[1/5]` 步已启用 `ast.parse(..., feature_version=(3, 11))` + PEP 701 Tokenizer 静态扫描，违规直接阻断。

---

## 二、输入规范：三桶分离原则（`path_sources.json` 停止无序增键）

`work/path_sources.json` 顶层已有 25 键、单库 13 键。后续任何新配置项必须明确归属三桶之一，**不得绕过集中摘要与失效链**：

| 配置桶 | 职责 | 现有代表键 | 变更后必须联动的失效点 |
|---|---|---|---|
| **1. 来源边界（Source Scope）** | 外部只读目录、软链白名单、排除规则与视图扩展 | `raw_root`/`raw_roots`、`raw_link_roots`、`nl_root`、`nl_version`、`ignore_patterns`、`formal_excluded_paths`、`view_extensions` | L1 盘点、`formal_observations.tsv`、`_config_sig` |
| **2. 质检策略（Check Policy）** | 解析过滤、检查插件、参数、PVT/RC、路径归一化与豁免 | `skip_parse_views`、`liberty_parse_filter`、`check_plugins*`、`check_plugin_params*`、`pvt_rc_custom_rules`、`path_normalization`、`accepted_findings`（以及独立文件 `corner_acceptance.json`、`L/view_pairing.json`、`L/ip_partition.json`） | 必须纳入 `path_config.config_check_policy_digests()` 或 `minimal_file_index` 摘要，并自动驱动 `check_tooling_status`、`is_formal_snapshot_check_fresh`、`formal_raw_reuse` 与 `report_cache_is_current` |
| **3. 运维运行态（Runtime/Workbench）** | 服务绑定、并发、分页、SQLite 重定向与受控快模式 | `workbench.*`、`trust_raw_stat_for_formal`、`plugin_modules` | 严禁影响业务身份或质量判定语义；`trust_raw_stat_for_formal` 必须默认 `false` 且全程诚实披露 |

- **写入口铁律**：修改 `path_sources.json` 必须走 `update_workspace_config()` / `update_library_config()`（内置 `locked(work)` / `locked(folder) -> locked(work)` 与 `notify_config_changed(work)`），严禁在路由层直接读改写 JSON。

---

## 三、输出与持久化目录契约（`work/` 根目录与库目录）

### 1. 工作区根目录 `work/` 分桶
- **人工可编辑权威配置**：`path_sources.json`、`corner_acceptance.json`、`agent_config.json`（`0600`）、`skills/`、`script_templates/`
- **权威只追加审计与历史归档**：`refresh_history.jsonl`、`formal_observations.tsv`、`decision_events.jsonl`、`archive/<ts>_轨道重建/`
- **权威物理库数据**：`libraries/<vendor>/<library>/`（固定 5 子目录：`delivery/`、`formal/`、`effective/`、`facts/`、`log/`）
- **可重建运行缓存（全量可删可重建）**：`.catalog/projection.sqlite*`、`.jobs/`、`.formal_link_cache_<nl>.json`、`.formal_observation_state.json`、`.view_extensions_state.json`、`.versions.lock`

签核提交使用库内 `log/.acceptance_pending.json` 记录中间状态，以 `log/acceptance_events.jsonl` 中的事件确认提交。程序读取采纳状态时会核对待提交记录，再决定采用旧指针或新指针。下一次签核写入会先恢复中断的事务。

当 `file_index.json` 无法解析时，`refresh-index --verify` 先校验归档，再保存旧文件到库内 `log/file_index_corrupt_<id>.json` 并刷新索引和指纹清单。可解析的索引继续核对库身份和历史顺序。Catalog 缓存清理仅匹配配置的 SQLite 文件和 `-wal`、`-shm`、`-journal` 附属文件。

### 2. 报表输出单一 ViewModel 原则
- Web 页面、离线 HTML（`html_report.py`）、Excel（`excel.py` / `formal_excel.py`）三端消费同一套检查核心统计（`compute_parse_coverage_stats`、`compute_substantive_change_stats`、`summarize_blocker_lines(..., waivers=...)`、`build_formal_narrative_zh`）。
- 凡涉及豁免（`accepted_findings`）、自定义 PVT/RC 规则、RAW 复用溯源与 `STAT_TRUSTED` 披露，三端必须同步一致，禁止只在 Web 生效。

---

## 四、对外接口冻结原则（CLI & HTTP）

1. **CLI 主线 vs 兼容旧命令**：
   - 主线命令：`init-work`、`refresh`、`refresh-sources`、`refresh-effective`、`refresh-index`、`refresh-status`、`partition-ips`、`partition-audit`、`pair-views`、`check-pending`、`check-formal`、`formal-health`、`formal-catalog`、`acceptance-status`、`export-overview-excel`、`export-script`、`storage-stats`、`cache-clean`、`catalog-rebuild`、`catalog-query`。
   - 兼容旧别名（`inventory-roots`、`minimal-effective-init`、`minimal-effective-update`、`minimal-index-refresh`、`minimal-index-query`、`minimal-render-excel`）保留兼容不破坏存量脚本，但 `--help` 中统一标注 `[兼容旧命令]`，不再新增 `minimal-*` 命名。
2. **HTTP 写接口收口**：
   - 新增读写能力一律走无状态 `/api/v1/*` 按领域分文件注册（`routes_api.py` + `routes_api_{catalog,formal,config,jobs}.py` + `routes_agent.py`）。
   - `routes_actions.py` 仅作既有传统 HTML 表单兼容层，**不再新增重复写路由**；共用预览/写逻辑统一收口至 `application/`（如 `minimal_effective.preview_restore`）。

---

## 五、模块边界与架构守卫（防再次退化）

1. **严格 8 层单向 DAG**：`versions → sources → facts → checks → application → reporting → agent → workbench`（0 违规，且 `agent/` 禁引 Flask）。
2. **RAW 与 Formal 共享检查原语**：公共语义签名、文件抽样/跳过、池提交与策略 `tooling` 组装统一归口 `application/_check_pipeline.py`，禁止在 `minimal_checks.py` 与 `formal_checks.py` 间复制粘贴。
3. **L1 盘点拆分**：RAW 盘点与总门面保留在 `sources/root_inventory.py`，Formal 软链树/缓存/问题作用域逻辑独立在 `sources/formal_inventory.py`。
4. **`application/` 内部零循环依赖门禁（0-Cycle Gate）**：
   - 共享读取函数放在 `_archive_readers.py`、`_unadopted.py` 和 `_refresh_log.py`。查询层通过组合根接入 SQLite 只读投影，写入后的投影通知通过 `_projection_events.py` 派发。
   - `verify_extension.py` 将直接导入、相对导入和函数内导入纳入依赖图，并用拓扑检查拒绝任意长度的静态循环。
5. **Workbench 前端 JS 按领域模块化（无构建器零依赖）**：
   - 核心壳层 `path_workbench.js`（确认弹窗、异步任务条、共享工具、时间线/复制与帮助筛选）按顺序配合 `workbench_nav.js`、`workbench_library.js`、`workbench_config.js`、`workbench_checks.js`、`workbench_catalog.js`、`workbench_pvtrc_macro.js` 与 `agent_sidecar.js` 加载；
   - `path_app.py:_static_asset_version()` 自动扫描 `static/*.{css,js}` 计算 `?v=` 缓存版本号；禁止再次把全站交互堆回单个 5000+ 行 JS 文件。
