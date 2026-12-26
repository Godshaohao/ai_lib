# 资产与质量治理实施状态

对照项目根目录的《AI_LIB_Codex_资产与质量治理_实施及验收规范》。本页记录 2026-12-26 本地代码与可复现实验，不是生产验收。当前目录没有 `.git`，无法核对 HEAD、执行逐阶段 commit 或证明与参考提交的祖先关系。

## 已落实的边界

| 规范点 | 代码位置 | 验证 | 状态 |
|---|---|---|---|
| B01 正式 v1 writer 字段、摘要和写前校验 | `rust/crates/qor-application/src/check_report_contract.rs`、`check_runner.rs`、`qor-reporting/src/viewmodel.rs`、`qor-workbench/src/{ssr_views,v2_viewmodels,routes_compat,routes_pages}.rs` | 合成与真实库副本 E2E 校验通过；下游消费者统一兼容 v1 `status`/`facts`/`note` 与历史 `parse_status`；`__prev_file__`/`__none__` 基线模式闭环 | D2 合成 + 全量 E2E 通过 |
| B01 Formal v1 writer | `formal_checks.rs` | 合成快照输出按 Formal schema 校验；CLI 外层保留衍生 `verdict` 摘要且不污染归档 JSON | D2 合成 + E2E 通过；Formal L1 现场健康信息尚未读取 |
| B01 Dry-Run 不能冒用正式 v1 | `check_runner.rs`、`schemas/dry_run_check_result_path.schema.json`、`path_dry_run.html`、ADR-0008 | 合成 LIB/DB 与真实库副本试检校验；独立 `/path/dry-run` 与 `/path/dry-run/report` 对齐 `dry_run_check_result.path.v1` 字段且未创建正式指针 | D2 合成 + E2E 通过 |
| B02 人工 confirmed 配对 | `path_config.rs`、`qor-checks/src/lef_liberty.rs`，三种检查上下文 | schema/归属/业务 IP 隔离；失效配对规则返回 `INCONCLUSIVE`，不回退启发式配对 | D2 合成通过；`ignored_pairs` 在 Rust 中显式拒绝，不静默丢弃 |
| B02 增量语义 | `check_runner.rs::effective_delta_context` | 继承+变化才是增量；完整替换不算增量 | D2 合成通过 |
| T59 旧报告不倒退最新指针 | `check_runner.rs`、`formal_checks.rs` | 顺序双版本/双快照测试 | D2 顺序场景通过；并发竞态未验收 |
| Formal 快照路径与归属 | `formal_checks.rs` | 非法快照 ID 拒绝、归属检查 | D2 合成通过 |

## 尚未完成，不得算作通过

| 规范点 | 现状/下一步 |
|---|---|
| B03、T25–T28 外部脚本 | 当前 `qor-checks/src/external_plugin.rs` 有 v1 stdin/stdout，但没有可证实的超时、有界 stdout/stderr、取消及执行准入；应先补 mock 故障和资源测试，再扩注册能力。 |
| B04、T30–T40 类型化 v2 结果及迁移 | 仍使用现有 `Value`/v1；未建立 v2 的块引用、原子发布、迁移或回滚演练。 |
| B05、T06–T10、T21–T23 | 只验证了已有有效版 FULL/PATCH 合成测试和局部上下文；跨库/跨 IP 同名修订、多 Formal stage、计划冻结尚未完整验收。 |
| B06、T41–T52 Web/CLI/Excel/Agent | 现有回归覆盖部分入口；本轮没有完成新规范要求的端到端 job、typed 展示、只读 GET 与真实浏览器验收。 |
| B07 投影 | 已有 SQLite 可重建投影，未新增数据库；尚未跑删除投影后重建的 T61。 |
| T53–T57 脚本与代表规则 | 未实施；真实 EDA 环境未验证。 |
| T58、T60、T62–T64 | 并发、失败注入、缓存清理和规模性能未运行。 |
| T65 完整门禁 | Rust 1.96 与默认 1.97.1 测试、Python 回归通过；默认 1.97.1 release build 通过。全仓 fmt/clippy 仍有存量问题；Rust 1.96 release build、实际生产 RAW/NL 验收未运行。 |

`ignored_pairs` 需要 Rust 与 Python 一致的跳过语义才能启用；在此之前，明确拒绝比忽略人工排除而给出错误 PASS 更安全。Formal `NO_OBSERVATION` 表示 Rust 未载入 L1 观察，健康计数中的 0 不代表现场不存在问题。

## 验证命令与结果

在 `rust/` 执行 `cargo test --workspace --offline` 与 `cargo +1.96.0 test --workspace --offline`：均通过（本轮新增 writer、基线、配对、增量和指针回归）。默认 `rustc` 为 1.97.1；`cargo build --workspace --release --offline` 在该默认工具链通过。项目根执行 `PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_*.py'`：337 项通过；存在测试结束时的未关闭文件 ResourceWarning。

`cargo fmt --all -- --check`：未通过，检查输出约 9,297 行存量格式差异；未为了本功能格式化无关模块。`cargo clippy --workspace --all-targets --offline -- -D warnings`：未通过，当前首先阻断于 `qor-sources` 的 `type_complexity` 和 `manual_pattern_char_comparison`；本轮已明确取消哨兵文件的非截断写法。不得把这些门禁写成通过。

## 架构取舍

按 architecture-grill 核对：本轮主判断是“检查事实是否可信、是否会把试检或旧报告冒充当前结果”。保留现有文件权威和单体 crate 边界，缩小改动到 writer、配置读取、指针与合成回归；不为解决 v1 契约引入新 DB、服务、队列或第二套规则引擎。规范要求的注册、类型化 v2、多消费者联动仍需分阶段实现和实测，不能以 ADR 或页面设计代替。
