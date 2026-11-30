# ADR-0005: 文件级混装交付业务 IP 分轨与统一归属查询

- **状态**：`IMPLEMENTED / VERIFIED`（2026-11-26）
- **决策范围**：`schemas/ip_partition.schema.json`、`schemas/check_result_path.schema.json`、`application/ip_partition.py`、`application/minimal_effective.py`、`application/path_refresh.py`、`application/path_query.py`、`application/minimal_checks.py`、`application/facts_pool.py`、`application/path_batch.py`、`application/sequence_organizer.py`、`application/catalog_projection.py`

## 背景与问题

原有业务 IP 分轨模型（`ip_partition.v1`）假设“一个物理 RAW 交付目录互斥归属单个业务 IP”。在真实多 IP 混装交付中（多个业务 IP 文件同处一个交付目录，靠文件名自带 IP 标识区分），暴露出两个结构性问题：

1. **版本名命中提前短路**：若交付目录名命中某一 IP（如 `20261126_ddr5_phy_r1`），但目录内混放其他 IP 的技术文件（如 `LIB/pcie5_phy_ss.lib`），旧分类器直接整包归入单轨，导致其他 IP 的文件串轨进入 L2 Effective。
2. **整包互斥无法容纳正常混装交付**：如 `20261125_release` 同时包含多个 IP 文件，旧逻辑只能报冲突挂起，无法让同一物理交付同时服务于多条业务 IP 轨道。
3. **查询与检查口径不一致**：`build_track_index_view` 保留了全库 RAW/Formal 行，公开 `PathDataQuery.get_check_context` 与实际 `run_revision` 在 `__prev_file__` 基线范围过滤上存在差异。

## 决策

1. **保留 L1 物理纯净与 L2 有效版本契约不变**
   - L1 `delivery_*.json`、`formal_*.json`、`file_index.json`、`facts/fact_ca_*.json.gz` 以及 `effective_path.schema.json` 零破坏。
   - `effective_<lib>__<ip>_NNN.json` 天然存储 `(view, version, rel_path)` 成员子集，不同轨道合法共享同一物理 `version` 中的不同文件子集。
2. **扩展 `ip_partition.schema.json`（只增不删，兼容 v1）**
   - 新增可选字段：`selections[ip][version] = "ALL" | ["VIEW:rel_path", ...]`、`shared_files[version]`、`multi_track_files[version]`、`ignored_files[version]`。
   - 同一 `version` 仅在所有参与轨道均提供显式文件级 `selections` 列表时允许跨轨道出现；无 `selections` 的旧式整包重复依然被严格拒绝。
3. **文件级分类规则（取消版本名短路）**
   - 版本名仅提出候选 IP，始终对全部文件进行技术文件核对（优先匹配 `basename`，回退匹配 `rel_path`）。
   - 单一 IP 信号：整包归入单轨（`SINGLE`）。
   - 多 IP 信号（混装交付，`MIXED`）：
     - 单文件唯一命中 IP `X`：独占归属 `X`。
     - 单文件不含任何 IP 名（如 `tech.lef`）：默认归为 `SHARED`，进入该交付所有参与轨道。
     - 单文件同时命中多个 IP（文件级无法唯一判断）：同时归入各命中轨道（`MULTI_TRACK`），不报冲突、不显示未完成。
   - 零 IP 信号：维持 `UNASSIGNED` 进入人工复核。
   - 增量重跑严格保留已确认 `tracks` 与 `selections`。
4. **统一归属查询 `resolve_track_membership` / `is_member_allowed`**
   - L2（Formal 初始化、交付折叠初始化、自动演进、手工 `_candidate`）、`unadopted_new_files`、`build_track_index_view`、公开 `CheckContext` 与实际 `run_revision` 统一消费同一份 `TrackMembership`。
   - `CheckResult.report_context` 新增可选 `partition_digest`；新报告按归属投影重放，不含该字段的旧报告按原有全库 RAW 投影兼容重放。
5. **检查组织与存量治理**
   - 保持“按轨道执行检查 + 内容寻址 Facts 共享”；新增只读 `delivery_coverage`（CLI `delivery-coverage`、API `/api/v1/delivery/coverage`）聚合混装交付 100% 文件在各轨道的归属与最新检查结论。
   - `check-pending --delivery <version>` 自动定位并检查该物理交付的所有参与轨道。
   - 新增只读 `partition-audit`（API `/api/v1/partition/audit`），不修改历史记录，列出存量误归轨交付、受污染 Effective Rev 与受影响检查报告，交由人工决定归档重建或发布纠正 Rev。

## 影响与兼容

- 7 层单向 DAG 零反向依赖（全 AST 守护通过）。
- 单轨库与未出现混装的多轨库保持 `ip_partition.v1` 行为与文件命名完全不变。
- `catalog_projection` 的 `deliveries.track_ip` 对混装版本以逗号拼接多轨道名；SQLite 可随时 `catalog-rebuild` 重建。
