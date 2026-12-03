# ADR-0006: `view_pairing.json` 显性配对决策槽与 8 层无头 `agent/` 边界

- **日期**：2026-11-30
- **状态**：已接受并落地
- **关联文档**：[ADR-0004](ADR-0004-dag-boundaries-l2-cursor-and-extensible-contracts.md)、[ADR-0005](ADR-0005-file-level-mixed-delivery-partition.md)、[architecture-steward.md](../architecture-steward.md)

## 1. 背景与动因

1. **多 LEF 歧义配对缺少显性持久化决策槽**：当同一库包含多金属层栈（如 `8M`/`10M`）或互补子块 LEF 时，启发式目录匹配与 `CROSS_DIR_GUARD` 只能将冲突项保持在 `INCONCLUSIVE`，缺少跨版本稳定的显性配对固化机制及配套检查失效链。
2. **智能体接入需要严格隔离 Web 层与写权限边界**：如果在 `workbench/path_app.py` 混入 LLM 调用与工具循环，或允许模型直接落盘/代签验收，将破坏单向 DAG 与 `CheckResult PASS ≠ 人工采纳` 红线；同时 IC 内网环境普遍存在无外网 API Key 的隔离场景，必须优先支持零外部依赖的半离线桥接闭环。

## 2. 架构决策

### 2.1 `view_pairing.json` 权威契约与 6 点失效链

- 单库配置文件固定存放于 `work/libraries/<vendor>/<library>/view_pairing.json`（Schema：`schemas/view_pairing.schema.json`，`view_pairing.v1`），由 `application/view_pairing.py` 读写并归类为 `config` 权威资产（绝不被 `cache-clean` 清理）。
- 选择器仅允许跨版本稳定的逻辑键（`exact` / `glob` / `context_basename` / `dir_context` / `all_overlapping` + 可选 `business_ip`），**禁止写入绝对路径或交付版本号**。
- `confirmed_pairs`（`auto | manual | agent_confirmed`，增量永不覆盖人工确认）与 `ignored_pairs` 参与 `view_pairing_digest` 计算；派生待审队列 `needs_review` **排除在摘要外**。
- `checks/path_plugins.py:run_lef_liberty_pin_match` 实现 4 层严格优先级（Layer 0 显性规则 → Layer 1 目录上下文与 `CROSS_DIR_GUARD` → Layer 2 `plugin_params` → Layer 3 汇总 `INCONCLUSIVE`），冲突/漂移/失效引用显式报告 `PAIRING_CONFIG_CONFLICT` / `PAIRING_MACRO_DRIFT` / `STALE_PAIRING_REF`。
- `minimal_checks.py` 与 `formal_checks.py` 将 `view_pairing_digest` 写入 `tooling`（`check_result_path.schema.json`、`formal_check_result_path.schema.json`、`fast_validate.py` 同步白名单），`path_query.py:check_tooling_status` 对比实时摘要并在变更时标记 `STALE_TOOLING`；`read_cache.py` 与 `catalog_projection.py` 同步监听该文件。

### 2.2 严格 8 层单向 DAG 与无头 `agent/` 层

- 分层演进为严格 8 层单向 DAG（零白名单、零向上依赖）：
  `versions(0) → sources(1) → facts(2) → checks(3) → application(4) → reporting(5) → agent(6) → workbench(7)`
- `tests/test_architecture_p0_p2.py` 与 `verify_extension.py` 全 AST 守卫强制禁止 `src/ai_lib_qor/agent/` 导入 `flask` 或 `workbench`；HTTP/SSE 适配层统一收口于 `src/ai_lib_qor/workbench/routes_agent.py`。
- LLM 客户端（`agent/llm_client.py`）基于 Python 标准库 `urllib.request` 实现 OpenAI 兼容与 Anthropic 协议，**`pyproject.toml` 零新增第三方依赖**；SSE 采用 `POST /api/v1/agent/chat` + `X-CSRF-Token` 且独立于 `JobManager`（不抢占后台任务槽位）。

### 2.3 L1 只读工具与 L2 CAS 提案安全边界

- **L1 只读工具**（`agent/tools.py`）：全部调用已有只读查询与投影，零 RAW 扫描；强制 `page_size <= 50`、`<= 16 KB` 响应截断壳并附 `evidence_refs`。
- **L2 变更提案**（`schemas/decision_proposal.schema.json`，`agent/proposals.py`）：目标白名单严格限定于 `view_pairing` / `library_config`（白名单键）/ `ip_partition` / `corner_acceptance`；**绝对禁止触碰不可变历史与 `accepted_effective*`**；强制 `expected_fingerprint` 乐观锁（冲突返回 HTTP 409）、`proposal_id` 幂等审计（`log/decision_events.jsonl`）及 `preview → confirmed apply` 两阶段人工确认。
- **密钥与离线降级**：`agent/config.py` 优先读取环境变量，落盘 `work/agent_config.json` 强制权限 `0600`、拒绝软链并写入 `.gitignore`；未配置 API 时自动降级为离线快诊 + 上下文包导出/决策 JSON 校验导入闭环。
