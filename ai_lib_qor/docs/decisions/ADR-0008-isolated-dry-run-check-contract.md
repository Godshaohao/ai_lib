# ADR-0008: 将独立试检与正式检查结果分契约

- 日期：2026-12-26
- 状态：已在 Rust writer 落地；生产迁移未验收
- 范围：Rust 有效版检查、Formal 检查、Dry-Run 试检

## 问题

Rust 三种 writer 曾把不符合严格 schema 的 JSON 写入日志。尤其 Dry-Run 写入 `check_result.path.v1`，却使用 `revision=dry_run` 并带有该契约禁止的 `selected_files`、`inferred_rules` 等字段。只修改页面默认值会掩盖坏记录。

## 决策

1. 正式有效版结果继续使用 `check_result.path.v1`，Formal 继续使用 `formal_check_result.path.v1`；写入前校验，空规则结论不发布。旧文件不改写。
2. Dry-Run 使用 `dry_run_check_result.path.v1` 和独立的 `schemas/dry_run_check_result_path.schema.json`。它保留现有页面需要的文件选择和规则推断字段，但不伪装成有效版修订，也不更新正式 `latest_check`、`effective` 或人工采纳指针。
3. 三种 writer 使用同一个文件行和摘要转换函数。部分解析不标为已完整解析，缺失证据不记作通过。
4. 重跑历史有效版或旧 Formal 快照可以生成历史报告，但不能使最新检查指针倒退。人工 `accepted_effective` 完全不受检查结果自动影响。

## 兼容与回滚

- 旧 Dry-Run JSON 仍可由现有页面按字段读取，但不再被当作有效的 `check_result.path.v1`。正式 v1 读取器不应读取 Dry-Run 固定文件。
- 回滚代码时不删除或改写已产生的独立试检文件；旧版本可能无法按新 schema 校验，应明确提示协议不兼容，而不是把它并入正式历史。
- 如果要迁移历史错误报告，需另立迁移方案、记录原文件摘要并保持原件只读；本次不执行迁移。

## 验证

- 合成目录验证三个 writer 均按对应 schema 写出；LEF 真实解析和变化行通过严格校验。
- 独立试检不建立正式检查指针；旧版有效版与旧 Formal 快照不替换最新指针。
- 未完成生产库写入验证，不能据此声称线上历史报告已修复。
