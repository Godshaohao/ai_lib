# ai_lib_qor 第一性原理

架构审查稿 · 2026-12-07

**RAW 服务于交付审查，NL 服务于正式使用。** 审查人员用 RAW 判断供应商交了什么、有效文件怎么组成、哪些变化需要处理。选定的文件在签核后实际合入 NL。下游工作人员从 NL 查正式路径、规格、版本变化和检查结果，并取得可供工具使用的文件清单。

## 1. L1–L3 文件数据机制

L1 记录来源事实，L2 确定版本成员，L3 建立可重建的查询索引。两侧复用这些职责，版本单位分别是 Effective Rev 和 Formal 快照。

| 职责 | RAW 审查侧 | NL 正式侧 |
| --- | --- | --- |
| **L1 采集和归档** | 按 Vendor、来源库、交付版本保存 Delivery，记录文件及 View。 | 盘点阶段根下 `IP/` 的展平目录，展开能追溯到 RAW 交付的目录软链，按 NL 阶段、Vendor、来源库归档 Formal 快照。保留 `IP/...` 正式路径及真实来源。 |
| **L2 确定成员** | 按业务 IP 轨道和交付顺序生成 Effective Rev，记录继承、更新和来源。 | 所选快照的实际文件集合直接确定正式成员。这里是职责对应，现有 `refresh_l2` 专管 Effective 演化。 |
| **L3 索引和查询** | FileIndex 关联交付、有效成员和正式来源，用于定位及选择检查基线。 | Formal Catalog 从快照组织正式目录，供工作人员按库、View、Corner、Macro 查找，查看快照差异及导出清单。 |

[刷新编排](../src/ai_lib_qor/application/path_refresh.py#L1044) · [NL 盘点与分库](../src/ai_lib_qor/sources/root_inventory.py#L401) · [FileIndex](../src/ai_lib_qor/application/minimal_file_index.py#L37) · [正式目录查询](../src/ai_lib_qor/application/formal_catalog.py#L1085)

### 从签核到正式使用

图中的实线表示数据加工或消费，虚线表示签核后的实际合入动作。

```mermaid
flowchart LR
    subgraph RAW["RAW 交付审查"]
        R["供应商交付"] -->|归档| D["L1 Delivery"]
        D -->|按轨组装| E["L2 Effective Rev"]
        E -->|索引成员及来源| I["L3 FileIndex"]
        I -->|确定目标与基线| Q["RAW 检查报告"]
        Q -->|工程师参考报告签核| A["采纳记录"]
    end
    subgraph NL["NL 正式文件管理"]
        N["NL/IP/ 展平的正式目录"] -->|再盘点和分库| S["L1 Formal 快照"]
        S -->|索引正式成员| C["L3 Formal Catalog"]
        S -->|确定快照与基线| F["Formal 检查报告"]
        C -->|提供正式路径与清单| U["下游工作人员"]
        F -->|提供正式质量证据| U
    end
    A -.->|选定文件实际合入| N
```

签核记录指向一个 Effective Rev。当前签核入口写采纳记录和指针，实际合入在 NL 目录上发生。重新盘点后，Formal 对照比较已采纳成员与实测快照，报告待合入、漂移或已对齐。Formal 检查可以独立针对实际快照运行。图中合入边表达业务交互，自动写入 NL 的集成留待验证。 [签核入口](../src/ai_lib_qor/application/path_acceptance.py#L186) · [合入核验](../src/ai_lib_qor/application/formal_catalog.py#L655) · [Formal 检查入口](../src/ai_lib_qor/application/formal_checks.py#L402)

## 2. 长期固定的对象关系和执行边界

| 关系 | 架构约束 |
| --- | --- |
| **来源库 → Delivery → 文件实例** | 以 Vendor 和来源库区分物理交付。路径规范化和业务 IP 归属负责识别可比较的成员，保留实际来源。部分交付中的缺项需要明确删除依据。 [文件身份](../src/ai_lib_qor/application/file_identity.py#L116) · [分轨归属](../src/ai_lib_qor/application/ip_partition.py#L760) |
| **Effective Rev → 文件来源；采纳记录 → Rev** | Rev 保存完整成员集合，每个成员可以追溯到具体交付文件。签核与回退更新采纳状态，已归档的 Rev 可继续查阅。 [有效版本发布](../src/ai_lib_qor/application/minimal_effective.py#L413) · [采纳和回退](../src/ai_lib_qor/application/path_acceptance.py#L186) |
| **RAW Rev 或 Formal 快照 → 检查结果 → 报告** | 固定目标、适用基线和检查范围。共用 Parser、FileFacts 和规则插件，各自保存检查结果。跨侧复用要求输入及适用规则匹配。证据不足时保留未检查或无法判断状态。 [RAW 检查上下文](../src/ai_lib_qor/application/path_query.py#L651) · [Formal 复用判定](../src/ai_lib_qor/application/formal_raw_reuse.py#L212) |
| **归档 → 查询投影 → 使用入口** | JSON/JSONL 保留历史、结果与操作证据。FileIndex、Catalog 和报告视图从存量记录派生，可刷新或重建。CLI、Web、Excel、Agent 共用查询语义。代码依赖保持单向，界面操作通过应用入口执行。 [Catalog 决策](decisions/ADR-0002-persistent-projection-choice.md) · [分层依赖测试](../tests/test_architecture_p0_p2.py#L49) |

**走读示例。** RAW 新交付只替换一个 Liberty 文件时，Effective Rev 可以沿用原 LEF。工程师审查并签核后，即使 NL 仍指向旧 Liberty，正式目录依然展示它的实际成员。待新 Liberty 真正合入并再次盘点，工作人员才能从新快照导出更新后的正式路径。

## 3. 架构审查结论

L1–L3 的职责、两侧版本单位和检查证据链继续成立。修复集中在应用编排、查询投影和使用入口。

| 发现 | 已修正的行为 | 架构约束 |
| --- | --- | --- |
| **Formal 阶段子进程报 `'vendor'`** | 全阶段任务只需阶段和检查选项，单库、单版任务校验 Vendor 与库。指定阶段不存在时返回错误。 | 任务入口按作用域派发，共用应用检查逻辑。 [子进程派发](../src/ai_lib_qor/workbench/job_worker.py#L81) · [阶段体检](../src/ai_lib_qor/application/formal_checks.py#L1424) |
| **正式清单受浏览条数限制** | TXT 和 Web、CLI 的 Excel 目录导出覆盖全部匹配文件。合成 1,001 条正式路径全部导出，浏览查询继续限量。 | 展示上限属于浏览行为，导出承诺所选范围内的完整清单。 [查询与导出](../src/ai_lib_qor/application/formal_catalog.py#L1081) |
| **工作区误用其他快照** | 明确指定的快照须存在且与所选阶段一致。定位失败时 Web 和 API 返回 404。检查简报与资产状态绑定所选快照，历史报告单独标注。 | 快照 ID 决定资产和检查证据的归属。部分覆盖沿用检查结果的无结论状态。 [库工作区](../src/ai_lib_qor/application/formal_catalog.py#L956) |
| **Formal 投影失败时错误处理再次报错** | 失败时记录原因并将投影标为过期，读取可回到归档，恢复后可重建。 | 投影的发布状态与权威归档独立。 [投影失败路径](../src/ai_lib_qor/application/catalog_projection.py#L1238) |
| **Formal 目录软链阻止发布** | L1 展开 RAW 目录软链并核验逐文件归属。确有异常时按受影响库保留历史，无法判断范围时保留该阶段的已有快照。 | L1 负责观察与归档，L2 和 L3 消费归档的成员与正式路径。 [NL 盘点与发布规则](RAW与NL总目录盘点.md) |

**覆盖边界。** 当前正式目录的按库清单以已归属快照为主。独立于 RAW 的 NL 文件和链接另记入观察结果，常规 filelist 排除外部条目。将这类文件纳入同一套正式检查，需要先定义来源归属与检查范围。 [独立文件观察](RAW与NL总目录盘点.md#formal-nl-快照与独立条目) · [正式清单范围](../src/ai_lib_qor/application/formal_catalog.py#L1228)

新增 Vendor、Corner 规则、检查插件和报表视图通常是局部演进。改变文件身份、版本成员、正式发布状态或结果权威的更新，需要重新审查这些关系。

**验证范围。** 以 Python 3.11.10 验证源码编译及测试，检查清单完整性、实际子进程派发、快照绑定、投影失效和历史保留。真实 NL2.5.3 在独立工作目录生成 5 份快照，逐个核验 39 条正式路径。NL2.5.6 布局用 52 个模拟库覆盖，注入断链和目录读取失败后 51 个库仍可发布。
