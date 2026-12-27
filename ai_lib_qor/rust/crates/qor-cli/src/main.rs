use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};

use anyhow::{Context, Result};
use clap::{Parser, Subcommand, ValueEnum};
use qor_agent::{
    LlmClient, agent_config_status, append_review_note, build_offline_review_pack,
    classify_gate_level, discover_skills, discover_work_libraries, dual_source_lib_qa,
    execute_tool, ingest_knowledge_doc, knowledge_status, latest_check_report_path,
    list_knowledge_docs, list_review_notes, load_agent_config,
    rebuild_knowledge_index, route_skills_for_query, save_agent_config, search_knowledge_docs,
    serve_mcp_stdio, skill_sync_report, tool_library_status, web_skill_domains,
};
use qor_application::{
    CheckRunOptions, FormalCheckOptions, PathNormPolicy, accept_revision, acceptance_status,
    analyze_delivery_identities, auto_evolve_effective, build_index, delivery_views_from_value,
    identity_semantics_sha256, partition_library, query_libraries, rebuild_catalog, refresh_index,
    rollback_acceptance, run_effective_check, run_formal_check,
};
use qor_checks::{builtin_plugins, parse_pvt_from_path, pvt_parsed_to_json};
use qor_facts::{
    LibertyOptions, current_parser_info, liberty::parse_liberty_file, parse_file_payload,
    parser_signature, supported_views,
};
use qor_reporting::{
    build_report_viewmodel, render_eda_script, write_check_excel_atomic,
    write_offline_html_atomic, write_overview_excel_atomic,
};
use qor_sources::{
    InventoryOptions,
    config_reader::{load_work_config, raw_root_values, read_registration_times},
    inventory_sources,
    layout::{archive_files, library_folder},
    minimal_delivery::is_delivery_minimal,
    order_deliveries,
};
use qor_versions::{
    CanonicalMode, canonical_sha256_hex, read_json_readonly, to_canonical_json, validate_schema,
    write_bytes_atomic,
};
use qor_workbench::{
    WorkbenchConfig,
    deep_views::{build_formal_library_workspace, render_formal_filelist},
    serve_workbench,
};
use serde_json::{Value, json};

#[derive(Parser)]
#[command(
    name = "ai-lib-qor-rs",
    version,
    about = "AI LIB 库质量工作台与命令行工具（面向芯片库交付审查、签核与 Formal 资产管理）"
)]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Clone, Copy, ValueEnum)]
enum DigestModeArg {
    CompactUtf8,
    CompactAscii,
    SpacedUtf8,
    PrettyUtf8,
}

impl From<DigestModeArg> for CanonicalMode {
    fn from(value: DigestModeArg) -> Self {
        match value {
            DigestModeArg::CompactUtf8 => CanonicalMode::CompactUtf8,
            DigestModeArg::CompactAscii => CanonicalMode::CompactAscii,
            DigestModeArg::SpacedUtf8 => CanonicalMode::SpacedUtf8,
            DigestModeArg::PrettyUtf8 => CanonicalMode::PrettyUtf8,
        }
    }
}

#[derive(Subcommand)]
enum Commands {
    // -----------------------------------------------------------------------
    // Tier 1: 6 daily workflow commands shown cleanly in top-level `--help`
    // -----------------------------------------------------------------------
    /// 一键增量同步 RAW/Formal 最新交付，并更新有效版本、文件目录与查询缓存
    Sync {
        #[arg(long = "work", alias = "output")]
        work: PathBuf,
        #[arg(long = "raw-root")]
        raw_roots: Vec<PathBuf>,
        #[arg(long = "nl-root")]
        nl_root: Option<PathBuf>,
        #[arg(long = "nl-version")]
        nl_version: Option<String>,
        #[arg(long = "vendor")]
        vendor: Option<String>,
        #[arg(long = "library")]
        library: Option<String>,
        #[arg(long = "no-raw")]
        no_raw: bool,
        #[arg(long = "no-formal")]
        no_formal: bool,
    },
    /// 查看工作区或指定库的分诊摘要（阻断、无法判定、待签核与 Formal 状态）
    Status {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: Option<String>,
        #[arg(long = "library")]
        library: Option<String>,
    },
    /// 对指定库版本执行 QoR 质量检查并生成报告（支持 --dry-run + --file 任意多文件试检，覆盖固定报告）
    Check {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "revision")]
        revision: Option<String>,
        #[arg(long = "baseline")]
        baseline: Option<String>,
        #[arg(long = "ip")]
        business_ip: Option<String>,
        #[arg(long = "plugins")]
        plugins: Vec<String>,
        #[arg(long = "workers", default_value_t = 0)]
        workers: usize,
        #[arg(long = "no-allow-pg")]
        no_allow_pg: bool,
        /// 启用 Dry-Run 试检：按 --file 多选任意文件执行检查，固定覆盖 log/dry_run_check.{json,html}，不改有效版与历史
        #[arg(long = "dry-run")]
        dry_run: bool,
        /// Dry-Run 待检文件（可重复传多次）：格式 `VIEW:VERSION:REL_PATH` 或本地文件路径
        #[arg(long = "file")]
        files: Vec<String>,
    },
    /// 人工采纳或回退指定有效版本（独立于检查结论，记录签核审计）
    Accept {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "revision")]
        revision: String,
        #[arg(long = "actor", default_value = "local")]
        actor: String,
        #[arg(long = "reason")]
        reason: String,
        #[arg(long = "ip")]
        business_ip: Option<String>,
        #[arg(long = "rollback")]
        rollback: bool,
    },
    /// 统一导出检查报告、工作区总览 Excel、EDA 脚本、Formal 清单或离线审查包
    Export {
        #[command(subcommand)]
        action: ExportCmd,
    },
    /// 启动 Web 库质量工作台服务
    Serve {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "host", default_value = "127.0.0.1")]
        host: String,
        #[arg(long = "port", default_value_t = 8765)]
        port: u16,
        #[arg(long = "workers", default_value_t = 2)]
        workers: usize,
        #[arg(long = "allowed-host")]
        allowed_hosts: Vec<String>,
        #[arg(long = "static-dir")]
        static_dir: Option<PathBuf>,
    },

    /// Dry-Run 任意多文件/跨版本智能对比（自动识别 LEF↔LEF、LEF↔LIB、LIB↔LIB、Verilog↔Verilog、CDL↔CDL、LIB↔DB 规则）
    Compare {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        /// 目标待检文件（可重复传多次）：`VIEW:VERSION:REL_PATH` 或本地路径
        #[arg(long = "file", required = true)]
        files: Vec<String>,
        /// 可选显式基线组 A 文件（A vs B 精准对照，可重复传多次）
        #[arg(long = "baseline-file")]
        baseline_files: Vec<String>,
        /// 可选对比历史有效版（如 rev_0004）
        #[arg(long = "baseline")]
        baseline: Option<String>,
        #[arg(long = "ip")]
        business_ip: Option<String>,
        /// 仅自动推演适用规则清单，不执行实际解析检查
        #[arg(long = "infer-only")]
        infer_only: bool,
        #[arg(long = "workers", default_value_t = 0)]
        workers: usize,
        #[arg(long = "no-allow-pg")]
        no_allow_pg: bool,
    },
    /// 启动标准 stdio JSON-RPC 2.0 MCP Server（供 OpenCode / Claude / Cursor / Codex 接入）
    Mcp {
        #[arg(long = "work")]
        work: PathBuf,
    },
    /// AI 质量顾问命令行入口（pd_lib_agent 对话、统一 Skill 清单、工具调用与 MCP 配置生成）
    Agent {
        #[command(subcommand)]
        action: AgentCmd,
    },
    /// 知识库与双源数据中心（projection.sqlite + ip_rag.db 文档索引、User Guide 导入与 lib-qa 双源问答）
    Kb {
        #[command(subcommand)]
        action: KbCmd,
    },

    // -----------------------------------------------------------------------
    // Tier 2: 3 domain governance & operations namespaces
    // -----------------------------------------------------------------------
    /// Formal 正式区 (NL) 资产查询、快照体检与文件清单导出
    Formal {
        #[command(subcommand)]
        action: FormalCmd,
    },
    /// 多业务 IP 分轨与交付顺序编排治理
    Track {
        #[command(subcommand)]
        action: TrackCmd,
    },
    /// 本地查询缓存维护、存储状态与无头 AI Advisor 配置检查
    Ops {
        #[command(subcommand)]
        action: OpsCmd,
    },

    // -----------------------------------------------------------------------
    // Tier 3: Low-level pipeline & protocol diagnostics
    // -----------------------------------------------------------------------
    /// 单层受控流水线操作（面向 CI 脚本与精准排障）
    Plumbing {
        #[command(subcommand)]
        action: PlumbingCmd,
    },
    /// 底层解析器、PVT 词法、路径归属与规范摘要诊断工具
    Debug {
        #[command(subcommand)]
        action: DebugCmd,
    },

    // -----------------------------------------------------------------------
    // Hidden backward-compatible legacy flat aliases (zero breaking changes)
    // -----------------------------------------------------------------------
    #[command(hide = true)]
    InventorySources {
        #[arg(long = "raw-root")]
        raw_roots: Vec<PathBuf>,
        #[arg(long = "nl-root")]
        nl_root: Option<PathBuf>,
        #[arg(long = "work", alias = "output")]
        work: PathBuf,
        #[arg(long = "nl-version")]
        nl_version: Option<String>,
        #[arg(long = "no-raw")]
        no_raw: bool,
        #[arg(long = "no-formal")]
        no_formal: bool,
        #[arg(long = "vendor")]
        vendor: Option<String>,
        #[arg(long = "library")]
        library: Option<String>,
        #[arg(long = "no-verify-raw")]
        no_verify_raw: bool,
    },
    #[command(hide = true)]
    ParseFact {
        #[arg(long = "view")]
        view: String,
        #[arg(long = "allow-pg")]
        allow_pg: bool,
        #[arg(long = "include-lut-values")]
        include_lut_values: bool,
        #[arg(long = "allow-multi-library")]
        allow_multi_library: bool,
        file: PathBuf,
    },
    #[command(hide = true)]
    ParserInfo {
        #[arg(long = "allow-pg")]
        allow_pg: bool,
    },
    #[command(hide = true)]
    ValidateSchema {
        #[arg(long = "schema")]
        schema: String,
        file: PathBuf,
    },
    #[command(hide = true)]
    CanonicalDigest {
        #[arg(long = "mode", value_enum, default_value = "compact-utf8")]
        mode: DigestModeArg,
        file: String,
    },
    #[command(hide = true)]
    OrderDeliveries {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
    },
    #[command(hide = true)]
    ParsePvt {
        #[arg(long = "rules-json")]
        rules_json: Option<String>,
        paths: Vec<String>,
    },
    #[command(hide = true)]
    AnalyzeIdentities {
        #[arg(long = "policy-json")]
        policy_json: Option<String>,
        file: String,
    },
    #[command(hide = true)]
    RefreshEffective {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "ip")]
        business_ip: Option<String>,
    },
    #[command(hide = true)]
    RefreshIndex {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "force")]
        force: bool,
        #[arg(long = "print-index")]
        print_index: bool,
    },
    #[command(hide = true)]
    RunCheck {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "revision")]
        revision: Option<String>,
        #[arg(long = "baseline")]
        baseline: Option<String>,
        #[arg(long = "ip")]
        business_ip: Option<String>,
        #[arg(long = "plugins")]
        plugins: Vec<String>,
        #[arg(long = "workers", default_value_t = 0)]
        workers: usize,
        #[arg(long = "no-allow-pg")]
        no_allow_pg: bool,
    },
    #[command(hide = true)]
    ListPlugins,
    #[command(hide = true)]
    AcceptRevision {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "revision")]
        revision: String,
        #[arg(long = "actor", default_value = "local")]
        actor: String,
        #[arg(long = "reason")]
        reason: String,
        #[arg(long = "ip")]
        business_ip: Option<String>,
    },
    #[command(hide = true)]
    RollbackAcceptance {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "revision")]
        revision: String,
        #[arg(long = "actor", default_value = "local")]
        actor: String,
        #[arg(long = "reason")]
        reason: String,
        #[arg(long = "ip")]
        business_ip: Option<String>,
    },
    #[command(hide = true)]
    AcceptanceStatus {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "ip")]
        business_ip: Option<String>,
    },
    #[command(hide = true)]
    PartitionIps {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "ip-type")]
        ip_type: Option<String>,
        #[arg(long = "ip", required = true)]
        ips: Vec<String>,
    },
    #[command(hide = true)]
    CheckFormal {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "nl-version")]
        nl_version: String,
        #[arg(long = "snapshot-id")]
        snapshot_id: Option<String>,
        #[arg(long = "plugins")]
        plugins: Vec<String>,
        #[arg(long = "workers", default_value_t = 0)]
        workers: usize,
        #[arg(long = "no-allow-pg")]
        no_allow_pg: bool,
    },
    #[command(hide = true)]
    CatalogRebuild {
        #[arg(long = "work")]
        work: PathBuf,
    },
    #[command(hide = true)]
    CatalogQuery {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: Option<String>,
        #[arg(long = "ip-type")]
        ip_type: Option<String>,
    },
    #[command(hide = true)]
    RenderReport {
        #[arg(long = "report")]
        report: PathBuf,
        #[arg(long = "html")]
        html: Option<PathBuf>,
        #[arg(long = "excel")]
        excel: Option<PathBuf>,
        #[arg(long = "accepted-rev")]
        accepted_rev: Option<String>,
    },
    #[command(hide = true)]
    ExportOverviewExcel {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "output")]
        output: PathBuf,
        #[arg(long = "vendor")]
        vendor: Option<String>,
        #[arg(long = "ip-type")]
        ip_type: Option<String>,
    },
    #[command(hide = true)]
    ExportScript {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "revision")]
        revision: Option<String>,
        #[arg(long = "template", default_value = "pt_check")]
        template: String,
        #[arg(long = "output-dir", default_value = "./qor_eda_out")]
        output_dir: String,
        #[arg(long = "output")]
        output: Option<PathBuf>,
        #[arg(long = "ip")]
        business_ip: Option<String>,
    },
    #[command(hide = true)]
    AgentStatus {
        #[arg(long = "work")]
        work: PathBuf,
    },
    #[command(hide = true)]
    AgentOfflinePack {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "markdown-only")]
        markdown_only: bool,
    },
}

#[derive(Subcommand)]
enum ExportCmd {
    /// 从已保存检查报告导出离线 HTML 和/或 Excel
    Report {
        #[arg(long = "report")]
        report: PathBuf,
        #[arg(long = "html")]
        html: Option<PathBuf>,
        #[arg(long = "excel")]
        excel: Option<PathBuf>,
        #[arg(long = "accepted-rev")]
        accepted_rev: Option<String>,
    },
    /// 导出工作区总览 Excel
    Overview {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "output")]
        output: PathBuf,
        #[arg(long = "vendor")]
        vendor: Option<String>,
        #[arg(long = "ip-type")]
        ip_type: Option<String>,
    },
    /// 导出 PrimeTime / Innovus EDA 检查脚本
    Script {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "revision")]
        revision: Option<String>,
        #[arg(long = "template", default_value = "pt_check")]
        template: String,
        #[arg(long = "output-dir", default_value = "./qor_eda_out")]
        output_dir: String,
        #[arg(long = "output")]
        output: Option<PathBuf>,
        #[arg(long = "ip")]
        business_ip: Option<String>,
    },
    /// 导出 Formal 正式区 (NL) 文件清单
    FormalFilelist {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "nl-version")]
        nl_version: Option<String>,
        #[arg(long = "output")]
        output: Option<PathBuf>,
    },
    /// 导出零联网 AI 离线审查包
    OfflinePack {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "markdown-only")]
        markdown_only: bool,
    },
}

#[derive(Subcommand)]
enum FormalCmd {
    /// 查看单库 Formal 正式区 (NL) 快照与来源核验
    Status {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "nl-version")]
        nl_version: Option<String>,
    },
    /// 对 Formal 正式区 (NL) 快照运行质量检查
    Check {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "nl-version")]
        nl_version: String,
        #[arg(long = "snapshot-id")]
        snapshot_id: Option<String>,
        #[arg(long = "plugins")]
        plugins: Vec<String>,
        #[arg(long = "workers", default_value_t = 0)]
        workers: usize,
        #[arg(long = "no-allow-pg")]
        no_allow_pg: bool,
    },
}

#[derive(Subcommand)]
enum TrackCmd {
    /// 按多业务 IP 对物理库进行增量分轨
    Partition {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "ip-type")]
        ip_type: Option<String>,
        #[arg(long = "ip", required = true)]
        ips: Vec<String>,
    },
    /// 查看按时间归序后的交付包序列
    Order {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
    },
}

#[derive(Subcommand)]
enum OpsCmd {
    /// 重建本地查询缓存（仅加速检索，不影响交付与检查记录）
    CatalogRebuild {
        #[arg(long = "work")]
        work: PathBuf,
    },
    /// 从本地查询缓存检索库清单
    CatalogQuery {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: Option<String>,
        #[arg(long = "ip-type")]
        ip_type: Option<String>,
    },
    /// 查看无头 AI Advisor 配置状态（脱敏输出，不泄露密钥）
    AgentStatus {
        #[arg(long = "work")]
        work: PathBuf,
    },
    /// 增量批量检查全部待检库（跳过已检最新版，除非 --rerun）
    CheckPending {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "rerun")]
        rerun: bool,
        #[arg(long = "workers", default_value_t = 0)]
        workers: usize,
    },
    /// 审计全工作区交付排序冲突、多业务 IP 未分配/冲突与索引水位线
    Hygiene {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: Option<String>,
        #[arg(long = "library")]
        library: Option<String>,
    },
    /// 统计权威历史 vs 可重建缓存磁盘占用
    StorageStats {
        #[arg(long = "work")]
        work: PathBuf,
    },
    /// 安全清理可重建缓存（默认 dry-run；加 --apply 才执行，绝不删权威历史）
    CacheClean {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "apply")]
        apply: bool,
    },
    /// 查看或 Schema 校验后更新 Corner 验收表（work/corner_acceptance.json）
    Corner {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "set")]
        set_file: Option<PathBuf>,
    },
    /// 导出离线只读静态门户（work/portal/index.html + 每库详情 + 离线报告）
    PortalSync {
        #[arg(long = "work")]
        work: PathBuf,
    },
}

#[derive(Subcommand)]
enum AgentCmd {
    /// 与 pd_lib_agent 对话（自动路由 Skill、门禁分级与双源取证；未配置在线 LLM 时返回结构化诊断）
    Chat {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "ip")]
        business_ip: Option<String>,
        #[arg(long = "skill")]
        skills: Vec<String>,
        #[arg(long = "message")]
        message: String,
    },
    /// 查看统一同源 Skill 清单（8 CLI 治理 + 12 OpenCode + 6 场景域 10 Web Skill）
    Skills {
        #[arg(long = "work")]
        work: PathBuf,
        /// 过滤视角：all / cli / opencode / web / domains
        #[arg(long = "surface", default_value = "all")]
        surface: String,
    },
    /// 列出全部只读顾问与 MCP 工具
    Tools,
    /// 直接从 CLI 调用任意顾问工具（用于脚本化取证与排障）
    ToolCall {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "name")]
        name: String,
        #[arg(long = "args", default_value = "{}")]
        args_json: String,
    },
    /// 打印可直接粘贴到 OpenCode / Claude / Cursor 的 MCP Server JSON 配置
    McpConfig {
        #[arg(long = "work")]
        work: PathBuf,
    },
    /// 查看或更新 LLM 连接配置（0600 落盘，输出脱敏）
    Config {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "base-url")]
        base_url: Option<String>,
        #[arg(long = "model")]
        model: Option<String>,
        #[arg(long = "api-key")]
        api_key: Option<String>,
        #[arg(long = "ca-cert")]
        ca_cert_pem: Option<String>,
        #[arg(long = "enable")]
        enable: bool,
        #[arg(long = "disable")]
        disable: bool,
    },
    /// 导出零联网离线审查 Prompt 包
    OfflinePack {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "markdown-only")]
        markdown_only: bool,
    },
    /// 查看或追加永久审查备忘（log/review_notes.jsonl）
    ReviewNote {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "add")]
        add: Option<String>,
        #[arg(long = "author", default_value = "cli")]
        author: String,
    },
}

#[derive(Subcommand)]
enum KbCmd {
    /// 查看双源数据库状态（projection.sqlite 结构化事实库 + ip_rag.db 文档知识库）
    Status {
        #[arg(long = "work")]
        work: PathBuf,
    },
    /// 扫描归档交付文档与 work/knowledge/，重建 ip_rag.db 文档知识索引
    Index {
        #[arg(long = "work")]
        work: PathBuf,
    },
    /// 列出已索引的 IP 文档与团队 User Guide
    Docs {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: Option<String>,
        #[arg(long = "library")]
        library: Option<String>,
        #[arg(long = "category")]
        category: Option<String>,
        #[arg(long = "query")]
        query: Option<String>,
        #[arg(long = "limit", default_value_t = 50)]
        limit: usize,
    },
    /// 在 ip_rag.db 文档库中全文检索证据片段
    Search {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "query")]
        query: String,
        #[arg(long = "vendor")]
        vendor: Option<String>,
        #[arg(long = "library")]
        library: Option<String>,
        #[arg(long = "category")]
        category: Option<String>,
        #[arg(long = "limit", default_value_t = 10)]
        limit: usize,
    },
    /// 导入团队 User Guide / Release Note / 内部规范文档到 work/knowledge/ 并立即索引
    Ingest {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "title")]
        title: String,
        #[arg(long = "category", default_value = "user_guide")]
        category: String,
        #[arg(long = "vendor")]
        vendor: Option<String>,
        #[arg(long = "library")]
        library: Option<String>,
        #[arg(long = "file")]
        file: PathBuf,
    },
    /// 执行 lib-qa 双源交叉核验问答（结构化事实 + ip_rag.db 文档证据 + GO/CONDITIONAL/HOLD）
    Qa {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "ip")]
        business_ip: Option<String>,
        #[arg(long = "query")]
        query: String,
    },
}

#[derive(Subcommand)]
enum PlumbingCmd {
    /// 仅扫描并归档 RAW / Formal 交付快照
    InventorySources {
        #[arg(long = "raw-root")]
        raw_roots: Vec<PathBuf>,
        #[arg(long = "nl-root")]
        nl_root: Option<PathBuf>,
        #[arg(long = "work", alias = "output")]
        work: PathBuf,
        #[arg(long = "nl-version")]
        nl_version: Option<String>,
        #[arg(long = "no-raw")]
        no_raw: bool,
        #[arg(long = "no-formal")]
        no_formal: bool,
        #[arg(long = "vendor")]
        vendor: Option<String>,
        #[arg(long = "library")]
        library: Option<String>,
        #[arg(long = "no-verify-raw")]
        no_verify_raw: bool,
    },
    /// 仅按交付顺序推进有效版本
    RefreshEffective {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "ip")]
        business_ip: Option<String>,
    },
    /// 仅重建单库文件目录缓存
    RefreshIndex {
        #[arg(long = "work")]
        work: PathBuf,
        #[arg(long = "vendor")]
        vendor: String,
        #[arg(long = "library")]
        library: String,
        #[arg(long = "force")]
        force: bool,
        #[arg(long = "print-index")]
        print_index: bool,
    },
}

#[derive(Subcommand)]
enum DebugCmd {
    /// 解析单个 EDA 文件并输出结构化对象
    ParseFact {
        #[arg(long = "view")]
        view: String,
        #[arg(long = "allow-pg")]
        allow_pg: bool,
        #[arg(long = "include-lut-values")]
        include_lut_values: bool,
        #[arg(long = "allow-multi-library")]
        allow_multi_library: bool,
        file: PathBuf,
    },
    /// 输出各视图解析器版本与缓存签名
    ParserInfo {
        #[arg(long = "allow-pg")]
        allow_pg: bool,
    },
    /// 校验 JSON 文件是否符合指定 Schema
    ValidateSchema {
        #[arg(long = "schema")]
        schema: String,
        file: PathBuf,
    },
    /// 计算规范化 JSON 与 SHA-256 摘要
    CanonicalDigest {
        #[arg(long = "mode", value_enum, default_value = "compact-utf8")]
        mode: DigestModeArg,
        file: String,
    },
    /// 测试路径 PVT / RC 词法识别
    ParsePvt {
        #[arg(long = "rules-json")]
        rules_json: Option<String>,
        paths: Vec<String>,
    },
    /// 分析交付目录中文件的逻辑身份归并结果
    AnalyzeIdentities {
        #[arg(long = "policy-json")]
        policy_json: Option<String>,
        file: String,
    },
    /// 列出全部内置质量检查规则插件
    ListPlugins,
}

fn read_file_or_stdin(file: &str) -> Result<String> {
    if file == "-" {
        let mut buf = String::new();
        std::io::stdin().read_to_string(&mut buf)?;
        Ok(buf)
    } else {
        fs::read_to_string(file).with_context(|| format!("读取文件失败: {file}"))
    }
}

fn handle_inventory(
    raw_roots: Vec<PathBuf>,
    nl_root: Option<PathBuf>,
    work: PathBuf,
    nl_version: Option<String>,
    no_raw: bool,
    no_formal: bool,
    vendor: Option<String>,
    library: Option<String>,
    no_verify_raw: bool,
) -> Result<Value> {
    let opts = InventoryOptions {
        raw_roots,
        nl_root: nl_root.clone(),
        output: work,
        nl_version,
        update_raw: !no_raw,
        update_formal: !no_formal && nl_root.is_some(),
        vendor,
        library,
        verify_raw: !no_verify_raw,
        ignore_patterns: None,
        extra_extensions: None,
    };
    Ok(inventory_sources(&opts, None, None)?)
}

fn handle_sync(
    work: PathBuf,
    mut raw_roots: Vec<PathBuf>,
    mut nl_root: Option<PathBuf>,
    mut nl_version: Option<String>,
    vendor: Option<String>,
    library: Option<String>,
    no_raw: bool,
    no_formal: bool,
) -> Result<Value> {
    if let Ok(cfg) = load_work_config(&work, false) {
        if raw_roots.is_empty() {
            raw_roots = raw_root_values(&cfg);
        }
        if nl_root.is_none() {
            nl_root = cfg
                .get("formal_root")
                .or_else(|| cfg.get("nl_root"))
                .and_then(Value::as_str)
                .filter(|s| !s.is_empty())
                .map(PathBuf::from);
        }
        if nl_version.is_none() {
            nl_version = cfg
                .get("nl_version")
                .or_else(|| cfg.get("formal_version"))
                .and_then(Value::as_str)
                .map(ToString::to_string);
        }
    }

    let inv = if !raw_roots.is_empty() || nl_root.is_some() {
        Some(handle_inventory(
            raw_roots,
            nl_root,
            work.clone(),
            nl_version,
            no_raw,
            no_formal,
            vendor.clone(),
            library.clone(),
            false,
        )?)
    } else {
        None
    };

    let libs = discover_work_libraries(&work)?;
    let mut synced = Vec::new();
    for (v, l, _) in libs {
        if let Some(ref vf) = vendor {
            if vf != &v {
                continue;
            }
        }
        if let Some(ref lf) = library {
            if lf != &l {
                continue;
            }
        }
        let eff = auto_evolve_effective(&work, &v, &l, None).ok();
        let idx = refresh_index(&work, &v, &l, false).ok();
        synced.push(json!({
            "vendor": v,
            "library": l,
            "effective_updated": eff.is_some(),
            "index_updated": idx.and_then(|x| x.get("updated").cloned()).unwrap_or(json!(false)),
        }));
    }
    let cat = rebuild_catalog(&work).ok();
    Ok(json!({
        "inventory": inv,
        "libraries_synced": synced.len(),
        "libraries": synced,
        "catalog_rebuilt": cat.is_some(),
    }))
}

fn handle_status(work: &Path, vendor: Option<&str>, library: Option<&str>) -> Result<Value> {
    if let (Some(v), Some(l)) = (vendor, library) {
        return Ok(tool_library_status(work, v, l)?);
    }
    let libs = discover_work_libraries(work)?;
    let mut rows = Vec::new();
    let mut fail_n = 0usize;
    let mut inc_n = 0usize;
    let mut unchecked_n = 0usize;
    let mut accepted_n = 0usize;
    for (v, l, folder) in libs {
        if let Some(vf) = vendor {
            if vf != v {
                continue;
            }
        }
        let st = tool_library_status(work, &v, &l)?;
        let latest_rev = st.get("latest_effective_revision").and_then(Value::as_str);
        let acc_rev = st
            .get("acceptance")
            .and_then(|a| a.get("accepted_revision"))
            .and_then(Value::as_str);
        if latest_rev.is_some() && latest_rev == acc_rev {
            accepted_n += 1;
        }
        let verdict = st
            .get("latest_check")
            .and_then(|c| c.get("verdict"))
            .and_then(Value::as_str)
            .unwrap_or("UNCHECKED");
        match verdict {
            "FAIL" => fail_n += 1,
            "PARTIAL" | "INCONCLUSIVE" => inc_n += 1,
            "UNCHECKED" => unchecked_n += 1,
            _ => {}
        }
        rows.push(json!({
            "vendor": v,
            "library": l,
            "latest_revision": latest_rev,
            "accepted_revision": acc_rev,
            "verdict": verdict,
            "has_check": latest_check_report_path(&folder).is_some(),
        }));
    }
    Ok(json!({
        "work": work,
        "summary": {
            "total": rows.len(),
            "fail": fail_n,
            "inconclusive": inc_n,
            "unchecked": unchecked_n,
            "accepted": accepted_n,
        },
        "libraries": rows,
    }))
}

fn handle_order_deliveries(work: &Path, vendor: &str, library: &str) -> Result<Value> {
    let folder = library_folder(work, vendor, library)?;
    let mut records = Vec::new();
    for p in archive_files(&folder, "delivery", "delivery_*.json")? {
        let val = read_json_readonly(&p, None)?;
        if is_delivery_minimal(&val) {
            records.push((*val).clone());
        }
    }
    let times = read_registration_times(work, vendor, library)?;
    let ordered = order_deliveries(&records, &times)?;
    let versions: Vec<&str> = ordered
        .iter()
        .filter_map(|v| v.get("version").and_then(Value::as_str))
        .collect();
    Ok(json!({
        "vendor": vendor,
        "library": library,
        "ordered_versions": versions,
        "deliveries": ordered,
    }))
}

fn handle_parse_fact(
    view: String,
    allow_pg: bool,
    include_lut_values: bool,
    allow_multi_library: bool,
    file: PathBuf,
) -> Result<Value> {
    let norm = view.to_uppercase();
    let (raw_sha256, facts) =
        if norm == "LIBERTY" && (include_lut_values || allow_multi_library) {
            parse_liberty_file(
                &file,
                LibertyOptions {
                    allow_pg,
                    include_lut_values,
                    allow_multi_library,
                    skip_lut_summaries: false,
                },
            )?
        } else {
            let parsed = parse_file_payload(&file, &norm, allow_pg)?;
            (parsed.raw_sha256, parsed.facts)
        };
    let sig = parser_signature(&norm, allow_pg)?;
    Ok(json!({
        "raw_sha256": raw_sha256,
        "parser_signature": sig,
        "facts": facts,
    }))
}

fn handle_render_report(
    report: PathBuf,
    html: Option<PathBuf>,
    excel: Option<PathBuf>,
    accepted_rev: Option<String>,
) -> Result<Value> {
    let raw = fs::read_to_string(&report)
        .with_context(|| format!("读取检查报告失败: {}", report.display()))?;
    let val: Value = serde_json::from_str(&raw)?;
    let vm = build_report_viewmodel(&val, accepted_rev.as_deref());
    if let Some(html_path) = &html {
        write_offline_html_atomic(&vm, html_path)?;
    }
    if let Some(xlsx_path) = &excel {
        write_check_excel_atomic(&vm, xlsx_path)?;
    }
    Ok(json!({
        "verdict": vm.verdict,
        "total_files": vm.total_files,
        "total_checks": vm.checks.len(),
        "total_findings": vm.findings.len(),
        "html": html,
        "excel": excel,
    }))
}

fn handle_export_script(
    work: PathBuf,
    vendor: String,
    library: String,
    revision: Option<String>,
    template: String,
    output_dir: String,
    output: Option<PathBuf>,
    business_ip: Option<String>,
) -> Result<()> {
    let script = render_eda_script(
        &work,
        &vendor,
        &library,
        revision.as_deref(),
        &template,
        &output_dir,
        business_ip.as_deref(),
    )?;
    if let Some(out_path) = &output {
        write_bytes_atomic(out_path, script.as_bytes(), false, Some(0o755))?;
        println!(
            "{}",
            serde_json::to_string_pretty(&json!({
                "template": template,
                "output": out_path,
                "bytes": script.len(),
            }))?
        );
    } else {
        print!("{script}");
    }
    Ok(())
}

fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(tracing_subscriber::EnvFilter::from_default_env())
        .with_writer(std::io::stderr)
        .init();

    let cli = Cli::parse();
    match cli.command {
        // --- Tier 1: Daily Workflow ---
        Commands::Sync {
            work,
            raw_roots,
            nl_root,
            nl_version,
            vendor,
            library,
            no_raw,
            no_formal,
        } => {
            let res = handle_sync(
                work, raw_roots, nl_root, nl_version, vendor, library, no_raw, no_formal,
            )?;
            println!("{}", serde_json::to_string_pretty(&res)?);
        }
        Commands::Status {
            work,
            vendor,
            library,
        } => {
            let res = handle_status(&work, vendor.as_deref(), library.as_deref())?;
            println!("{}", serde_json::to_string_pretty(&res)?);
        }
        Commands::Check {
            work,
            vendor,
            library,
            revision,
            baseline,
            business_ip,
            plugins,
            workers,
            no_allow_pg,
            dry_run,
            files,
        } => {
            if dry_run || !files.is_empty() {
                let choices: Vec<qor_application::DryRunFileChoice> = files
                    .iter()
                    .map(|spec| {
                        let parts: Vec<&str> = spec.splitn(3, ':').collect();
                        if parts.len() == 3 {
                            qor_application::DryRunFileChoice {
                                view: parts[0].to_string(),
                                version: parts[1].to_string(),
                                path: parts[2].to_string(),
                            }
                        } else {
                            qor_application::DryRunFileChoice {
                                view: String::new(),
                                version: "adhoc".to_string(),
                                path: spec.clone(),
                            }
                        }
                    })
                    .collect();
                let mut res = qor_application::run_dry_run_check(&qor_application::DryRunCheckOptions {
                    work: work.clone(),
                    vendor: vendor.clone(),
                    library: library.clone(),
                    files: choices,
                    baseline_files: Vec::new(),
                    baseline,
                    business_ip,
                    plugins,
                    external_plugins: Vec::new(),
                    max_workers: workers,
                    allow_pg: !no_allow_pg,
                })?;
                // Also render fixed offline HTML report (default overwrite)
                let vm = qor_reporting::build_report_viewmodel(&res["report"], None);
                if let Ok(html) = qor_reporting::render_offline_html(&vm) {
                    if let Ok(folder) = qor_sources::layout::library_folder(&work, &vendor, &library) {
                        let html_path = folder.join("log").join(qor_application::DRY_RUN_REPORT_HTML);
                        let _ = fs::write(&html_path, html);
                        if let Some(obj) = res.as_object_mut() {
                            obj.insert(
                                "html_path".into(),
                                json!(format!("log/{}", qor_application::DRY_RUN_REPORT_HTML)),
                            );
                        }
                    }
                }
                println!("{}", serde_json::to_string_pretty(&res)?);
                return Ok(());
            }
            let res = run_effective_check(&CheckRunOptions {
                work,
                vendor,
                library,
                revision,
                baseline,
                business_ip,
                plugins,
                external_plugins: Vec::new(),
                max_workers: workers,
                allow_pg: !no_allow_pg,
            })?;
            println!("{}", serde_json::to_string_pretty(&res)?);
        }
        Commands::RunCheck {
            work,
            vendor,
            library,
            revision,
            baseline,
            business_ip,
            plugins,
            workers,
            no_allow_pg,
        } => {
            let res = run_effective_check(&CheckRunOptions {
                work,
                vendor,
                library,
                revision,
                baseline,
                business_ip,
                plugins,
                external_plugins: Vec::new(),
                max_workers: workers,
                allow_pg: !no_allow_pg,
            })?;
            println!("{}", serde_json::to_string_pretty(&res)?);
        }
        Commands::Accept {
            work,
            vendor,
            library,
            revision,
            actor,
            reason,
            business_ip,
            rollback,
        } => {
            let res = if rollback {
                rollback_acceptance(
                    &work,
                    &vendor,
                    &library,
                    &revision,
                    &actor,
                    &reason,
                    business_ip.as_deref(),
                )?
            } else {
                accept_revision(
                    &work,
                    &vendor,
                    &library,
                    &revision,
                    &actor,
                    &reason,
                    business_ip.as_deref(),
                )?
            };
            println!("{}", serde_json::to_string_pretty(&res)?);
        }
        Commands::Export { action } => match action {
            ExportCmd::Report {
                report,
                html,
                excel,
                accepted_rev,
            } => {
                let res = handle_render_report(report, html, excel, accepted_rev)?;
                println!("{}", serde_json::to_string_pretty(&res)?);
            }
            ExportCmd::Overview {
                work,
                output,
                vendor,
                ip_type,
            } => {
                let rows = query_libraries(&work, vendor.as_deref(), ip_type.as_deref())?;
                write_overview_excel_atomic(&rows, &output)?;
                println!(
                    "{}",
                    serde_json::to_string_pretty(&json!({
                        "libraries_exported": rows.len(),
                        "output": output,
                    }))?
                );
            }
            ExportCmd::Script {
                work,
                vendor,
                library,
                revision,
                template,
                output_dir,
                output,
                business_ip,
            } => {
                handle_export_script(
                    work,
                    vendor,
                    library,
                    revision,
                    template,
                    output_dir,
                    output,
                    business_ip,
                )?;
            }
            ExportCmd::FormalFilelist {
                work,
                nl_version,
                output,
            } => {
                let txt = render_formal_filelist(&work, nl_version.as_deref())?;
                if let Some(p) = output {
                    write_bytes_atomic(&p, txt.as_bytes(), false, Some(0o644))?;
                    println!(
                        "{}",
                        serde_json::to_string_pretty(&json!({"output": p, "bytes": txt.len()}))?
                    );
                } else {
                    print!("{txt}");
                }
            }
            ExportCmd::OfflinePack {
                work,
                vendor,
                library,
                markdown_only,
            } => {
                let pack = build_offline_review_pack(&work, &vendor, &library)?;
                if markdown_only {
                    print!("{}", pack.prompt_markdown);
                } else {
                    println!("{}", serde_json::to_string_pretty(&pack)?);
                }
            }
        },
        Commands::Serve {
            work,
            host,
            port,
            workers,
            allowed_hosts,
            static_dir,
        } => {
            let cfg = WorkbenchConfig {
                work_root: work,
                host,
                port,
                max_workers: workers,
                allowed_hosts,
                static_dir,
                templates_dir: None,
                fragments_dir: None,
                shared_assets_dir: None,
            };
            let rt = tokio::runtime::Builder::new_multi_thread()
                .enable_all()
                .build()?;
            rt.block_on(serve_workbench(cfg))?;
        }

        // --- Tier 2: Governance & Ops ---
        Commands::Formal { action } => match action {
            FormalCmd::Status {
                work,
                vendor,
                library,
                nl_version,
            } => {
                let ws =
                    build_formal_library_workspace(&work, &vendor, &library, nl_version.as_deref())?;
                println!("{}", serde_json::to_string_pretty(&ws)?);
            }
            FormalCmd::Check {
                work,
                vendor,
                library,
                nl_version,
                snapshot_id,
                plugins,
                workers,
                no_allow_pg,
            } => {
                let res = run_formal_check(&FormalCheckOptions {
                    work,
                    vendor,
                    library,
                    nl_version,
                    snapshot_id,
                    plugins,
                    max_workers: workers,
                    allow_pg: !no_allow_pg,
                })?;
                println!("{}", serde_json::to_string_pretty(&res)?);
            }
        },
        Commands::Track { action } => match action {
            TrackCmd::Partition {
                work,
                vendor,
                library,
                ip_type,
                ips,
            } => {
                let res = partition_library(&work, &vendor, &library, &ips, ip_type.as_deref())?;
                println!("{}", serde_json::to_string_pretty(&res)?);
            }
            TrackCmd::Order {
                work,
                vendor,
                library,
            } => {
                let res = handle_order_deliveries(&work, &vendor, &library)?;
                println!("{}", serde_json::to_string_pretty(&res)?);
            }
        },
        Commands::Ops { action } => match action {
            OpsCmd::CatalogRebuild { work } => {
                let res = rebuild_catalog(&work)?;
                println!("{}", serde_json::to_string_pretty(&res)?);
            }
            OpsCmd::CatalogQuery {
                work,
                vendor,
                ip_type,
            } => {
                let rows = query_libraries(&work, vendor.as_deref(), ip_type.as_deref())?;
                println!("{}", serde_json::to_string_pretty(&rows)?);
            }
            OpsCmd::AgentStatus { work } => {
                let st = agent_config_status(&work)?;
                println!("{}", serde_json::to_string_pretty(&st)?);
            }
            OpsCmd::CheckPending {
                work,
                rerun,
                workers,
            } => {
                let libs = discover_work_libraries(&work).unwrap_or_default();
                let mut checked = 0usize;
                let mut skipped = 0usize;
                let mut results = Vec::new();
                for (v, l, _) in libs {
                    let Ok(folder) = library_folder(&work, &v, &l) else { continue };
                    let hist = qor_application::load_effective_history(&folder, &l, None).unwrap_or_default();
                    let Some((_, _, last_ev)) = hist.last() else {
                        skipped += 1;
                        continue;
                    };
                    let lrev = last_ev.get("revision").and_then(Value::as_str).unwrap_or("").to_string();
                    let already = !rerun
                        && latest_check_report_path(&folder)
                            .and_then(|p| read_json_readonly(&p, None).ok())
                            .and_then(|d| d.get("revision").and_then(Value::as_str).map(|r| r == lrev))
                            .unwrap_or(false);
                    if already {
                        skipped += 1;
                        continue;
                    }
                    match run_effective_check(&CheckRunOptions {
                        work: work.clone(),
                        vendor: v.clone(),
                        library: l.clone(),
                        revision: Some(lrev.clone()),
                        baseline: None,
                        business_ip: None,
                        plugins: Vec::new(),
                        external_plugins: Vec::new(),
                        max_workers: workers,
                        allow_pg: true,
                    }) {
                        Ok(r) => {
                            checked += 1;
                            results.push(json!({"vendor": v, "library": l, "revision": lrev, "summary": r["summary"]}));
                        }
                        Err(e) => {
                            results.push(json!({"vendor": v, "library": l, "revision": lrev, "error": e.to_string()}));
                        }
                    }
                }
                println!(
                    "{}",
                    serde_json::to_string_pretty(&json!({
                        "ok": true,
                        "checked": checked,
                        "skipped": skipped,
                        "results": results,
                    }))?
                );
            }
            OpsCmd::Hygiene {
                work,
                vendor,
                library,
            } => {
                let libs = discover_work_libraries(&work).unwrap_or_default();
                let mut findings = Vec::new();
                for (v, l, _) in libs {
                    if vendor.as_deref().map(|x| x != v).unwrap_or(false) {
                        continue;
                    }
                    if library.as_deref().map(|x| x != l).unwrap_or(false) {
                        continue;
                    }
                    let Ok(folder) = library_folder(&work, &v, &l) else { continue };
                    let mut issues = Vec::new();
                    if let Err(e) = handle_order_deliveries(&work, &v, &l) {
                        issues.push(format!("order_error: {e}"));
                    }
                    let ip_p = folder.join("ip_partition.json");
                    if ip_p.is_file()
                        && let Ok(doc) = read_json_readonly(&ip_p, None)
                    {
                        let un = doc["needs_review"]["unassigned"].as_array().map(Vec::len).unwrap_or(0);
                        let cf = doc["needs_review"]["conflicts"].as_array().map(Vec::len).unwrap_or(0);
                        if un > 0 {
                            issues.push(format!("needs_review.unassigned: {un}"));
                        }
                        if cf > 0 {
                            issues.push(format!("needs_review.conflicts: {cf}"));
                        }
                    }
                    if !folder.join("file_index.json").is_file() {
                        issues.push("file_index_missing".to_string());
                    }
                    findings.push(json!({"vendor": v, "library": l, "healthy": issues.is_empty(), "issues": issues}));
                }
                let issue_libs = findings.iter().filter(|f| f["healthy"] != true).count();
                println!(
                    "{}",
                    serde_json::to_string_pretty(&json!({
                        "ok": true,
                        "libraries_audited": findings.len(),
                        "libraries_with_issues": issue_libs,
                        "items": findings,
                    }))?
                );
            }
            OpsCmd::StorageStats { work } => {
                fn dir_bytes(p: &Path) -> u64 {
                    if !p.exists() || p.is_symlink() {
                        return 0;
                    }
                    if p.is_file() {
                        return fs::metadata(p).map(|m| m.len()).unwrap_or(0);
                    }
                    fs::read_dir(p)
                        .ok()
                        .into_iter()
                        .flatten()
                        .flatten()
                        .map(|e| dir_bytes(&e.path()))
                        .sum()
                }
                let total = dir_bytes(&work);
                let catalog = dir_bytes(&work.join(".catalog"));
                let portal = dir_bytes(&work.join("portal"));
                let mut facts_total = 0u64;
                for (v, l, _) in discover_work_libraries(&work).unwrap_or_default() {
                    if let Ok(folder) = library_folder(&work, &v, &l) {
                        facts_total += dir_bytes(&folder.join("facts"));
                    }
                }
                let cache = catalog + portal + facts_total;
                println!(
                    "{}",
                    serde_json::to_string_pretty(&json!({
                        "ok": true,
                        "work": work,
                        "total_bytes": total,
                        "authoritative_bytes": total.saturating_sub(cache),
                        "rebuildable_cache_bytes": cache,
                        "breakdown": {
                            "catalog_bytes": catalog,
                            "portal_bytes": portal,
                            "facts_cache_bytes": facts_total,
                        }
                    }))?
                );
            }
            OpsCmd::CacheClean { work, apply } => {
                let mut candidates: Vec<PathBuf> = Vec::new();
                for rel in [".catalog/projection.sqlite", ".catalog/ip_rag.db"] {
                    let p = work.join(rel);
                    if p.is_file() {
                        candidates.push(p);
                    }
                }
                for (v, l, _) in discover_work_libraries(&work).unwrap_or_default() {
                    if let Ok(folder) = library_folder(&work, &v, &l) {
                        let log_dir = folder.join("log");
                        if log_dir.is_dir() {
                            for ent in fs::read_dir(&log_dir).into_iter().flatten().flatten() {
                                let p = ent.path();
                                let n = p.file_name().and_then(|s| s.to_str()).unwrap_or("");
                                if (n.ends_with(".xlsx") || n.ends_with(".html")) && !n.starts_with("dry_run_") {
                                    candidates.push(p);
                                }
                            }
                        }
                    }
                }
                let reclaimable: u64 = candidates
                    .iter()
                    .map(|p| fs::metadata(p).map(|m| m.len()).unwrap_or(0))
                    .sum();
                let mut removed = 0usize;
                if apply {
                    for p in &candidates {
                        if fs::remove_file(p).is_ok() {
                            removed += 1;
                        }
                    }
                }
                println!(
                    "{}",
                    serde_json::to_string_pretty(&json!({
                        "ok": true,
                        "dry_run": !apply,
                        "candidate_files": candidates.len(),
                        "removed_files": removed,
                        "reclaimable_bytes": reclaimable,
                        "note": if apply { "仅清理了可重建派生缓存，未触碰任何 L1/L2/L3 权威历史" } else { "演练模式（dry-run），加 --apply 执行安全清理" },
                    }))?
                );
            }
            OpsCmd::Corner { work, set_file } => {
                let target = work.join("corner_acceptance.json");
                if let Some(src) = set_file {
                    let raw = fs::read_to_string(&src)?;
                    let val: Value = serde_json::from_str(&raw)?;
                    validate_schema(&val, "corner_acceptance")?;
                    qor_versions::write_json_atomic(&target, &val, false)?;
                    println!("{}", serde_json::to_string_pretty(&json!({"ok": true, "saved": target}))?);
                } else if target.is_file() {
                    let doc = read_json_readonly(&target, None)?;
                    println!("{}", serde_json::to_string_pretty(&*doc)?);
                } else {
                    println!("{}", serde_json::to_string_pretty(&json!({"ok": true, "exists": false, "path": target}))?);
                }
            }
            OpsCmd::PortalSync { work } => {
                let portal_dir = work.join("portal");
                fs::create_dir_all(&portal_dir)?;
                let libs = discover_work_libraries(&work).unwrap_or_default();
                let mut rows = String::new();
                let mut reports = 0usize;
                for (v, l, _) in &libs {
                    let Ok(folder) = library_folder(&work, v, l) else { continue };
                    let hist = qor_application::load_effective_history(&folder, l, None).unwrap_or_default();
                    let lrev = hist.last().and_then(|(_, _, e)| e["revision"].as_str()).unwrap_or("—");
                    if let Some(cp) = latest_check_report_path(&folder)
                        && let Ok(doc) = read_json_readonly(&cp, None)
                    {
                        let vm = build_report_viewmodel(&doc, doc["baseline"].as_str());
                        if let Ok(html) = qor_reporting::render_offline_html(&vm) {
                            let rdir = portal_dir.join("reports").join(v).join(l);
                            fs::create_dir_all(&rdir)?;
                            let stem = cp.file_stem().and_then(|s| s.to_str()).unwrap_or("check");
                            fs::write(rdir.join(format!("{stem}.html")), html)?;
                            reports += 1;
                        }
                    }
                    rows.push_str(&format!("<tr><td>{v}</td><td>{l}</td><td><code>{lrev}</code></td></tr>"));
                }
                let index_html = format!(
                    "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\"><title>AI LIB 静态门户</title></head><body><h1>AI LIB 静态门户</h1><p>共 {} 库 · 离线报告 {} 份</p><table><thead><tr><th>Vendor</th><th>Library</th><th>最新有效版</th></tr></thead><tbody>{rows}</tbody></table></body></html>",
                    libs.len(),
                    reports
                );
                fs::write(portal_dir.join("index.html"), index_html)?;
                println!(
                    "{}",
                    serde_json::to_string_pretty(&json!({
                        "ok": true,
                        "portal_index": portal_dir.join("index.html"),
                        "libraries": libs.len(),
                        "reports_materialized": reports,
                    }))?
                );
            }
        },

        Commands::Compare {
            work,
            vendor,
            library,
            files,
            baseline_files,
            baseline,
            business_ip,
            infer_only,
            workers,
            no_allow_pg,
        } => {
            let parse_choices = |list: &[String]| -> Vec<qor_application::DryRunFileChoice> {
                list.iter()
                    .map(|spec| {
                        let parts: Vec<&str> = spec.splitn(3, ':').collect();
                        if parts.len() == 3 {
                            qor_application::DryRunFileChoice {
                                view: parts[0].to_string(),
                                version: parts[1].to_string(),
                                path: parts[2].to_string(),
                            }
                        } else if parts.len() == 2 && !Path::new(spec).exists() {
                            qor_application::DryRunFileChoice {
                                view: String::new(),
                                version: parts[0].to_string(),
                                path: parts[1].to_string(),
                            }
                        } else {
                            qor_application::DryRunFileChoice {
                                view: String::new(),
                                version: "adhoc".to_string(),
                                path: spec.clone(),
                            }
                        }
                    })
                    .collect()
            };
            let t_choices = parse_choices(&files);
            let b_choices = parse_choices(&baseline_files);
            if infer_only {
                let inferred = qor_application::infer_dry_run_rules(
                    &t_choices,
                    &b_choices,
                    baseline.as_deref(),
                );
                println!("{}", serde_json::to_string_pretty(&inferred)?);
                return Ok(());
            }
            let mut res = qor_application::run_dry_run_check(&qor_application::DryRunCheckOptions {
                work: work.clone(),
                vendor: vendor.clone(),
                library: library.clone(),
                files: t_choices,
                baseline_files: b_choices,
                baseline,
                business_ip,
                plugins: Vec::new(),
                external_plugins: Vec::new(),
                max_workers: workers,
                allow_pg: !no_allow_pg,
            })?;
            let vm = build_report_viewmodel(&res["report"], None);
            if let Ok(html) = qor_reporting::render_offline_html(&vm)
                && let Ok(folder) = library_folder(&work, &vendor, &library)
            {
                let html_path = folder.join("log").join(qor_application::DRY_RUN_REPORT_HTML);
                let _ = fs::write(&html_path, html);
                if let Some(obj) = res.as_object_mut() {
                    obj.insert(
                        "html_path".into(),
                        json!(format!("log/{}", qor_application::DRY_RUN_REPORT_HTML)),
                    );
                }
            }
            println!("{}", serde_json::to_string_pretty(&res)?);
        }

        Commands::Mcp { work } => {
            serve_mcp_stdio(&work)?;
        }

        Commands::Agent { action } => match action {
            AgentCmd::Chat {
                work,
                vendor,
                library,
                business_ip,
                skills,
                message,
            } => {
                let all_skills = discover_skills(&work);
                let activated = route_skills_for_query(&message, &all_skills, &skills);
                let gate = classify_gate_level(&message);
                let st = agent_config_status(&work)?;
                if st.ready_for_online_chat {
                    let cfg = load_agent_config(&work)?;
                    let client = LlmClient::from_config(cfg)?;
                    let rt = tokio::runtime::Builder::new_current_thread()
                        .enable_all()
                        .build()?;
                    let resp = rt.block_on(client.chat_with_skills(
                        &work,
                        &vendor,
                        &library,
                        business_ip.as_deref(),
                        &message,
                        &skills,
                    ))?;
                    println!(
                        "{}",
                        serde_json::to_string_pretty(&json!({
                            "mode": "online_llm",
                            "gate": gate,
                            "activated_skills": activated.iter().map(|s| &s.name).collect::<Vec<_>>(),
                            "reply": resp.reply,
                            "tool_trace": resp.tool_trace,
                            "rounds_used": resp.rounds_used,
                        }))?
                    );
                } else {
                    let qa = dual_source_lib_qa(
                        &work,
                        &vendor,
                        &library,
                        business_ip.as_deref(),
                        &message,
                    )?;
                    println!(
                        "{}",
                        serde_json::to_string_pretty(&json!({
                            "mode": "offline_dual_source_advisor",
                            "gate": gate,
                            "activated_skills": activated.iter().map(|s| &s.name).collect::<Vec<_>>(),
                            "dual_source_qa": qa,
                        }))?
                    );
                }
            }
            AgentCmd::Skills { work, surface } => {
                let sync = skill_sync_report(&work);
                let out = if surface.eq_ignore_ascii_case("domains") {
                    json!({"sync": sync, "domains": web_skill_domains(&work)})
                } else {
                    let all = discover_skills(&work);
                    let filtered: Vec<_> = all
                        .into_iter()
                        .filter(|s| {
                            surface.eq_ignore_ascii_case("all")
                                || s.surfaces.iter().any(|x| x.eq_ignore_ascii_case(&surface))
                        })
                        .map(|s| qor_agent::SkillSummary::from(&s))
                        .collect();
                    json!({"sync": sync, "surface": surface, "count": filtered.len(), "skills": filtered})
                };
                println!("{}", serde_json::to_string_pretty(&out)?);
            }
            AgentCmd::Tools => {
                println!("{}", serde_json::to_string_pretty(&qor_agent::mcp_tool_definitions())?);
            }
            AgentCmd::ToolCall {
                work,
                name,
                args_json,
            } => {
                let args: Value = serde_json::from_str(&args_json)?;
                let res = execute_tool(&work, &name, &args)?;
                println!("{}", serde_json::to_string_pretty(&res)?);
            }
            AgentCmd::McpConfig { work } => {
                let exe = std::env::current_exe()
                    .map(|p| p.to_string_lossy().to_string())
                    .unwrap_or_else(|_| "ai-lib-qor-rs".to_string());
                let abs_work = fs::canonicalize(&work).unwrap_or(work);
                println!(
                    "{}",
                    serde_json::to_string_pretty(&json!({
                        "mcpServers": {
                            "ai-lib-qor": {
                                "command": exe,
                                "args": ["mcp", "--work", abs_work.to_string_lossy()],
                                "transport": "stdio"
                            }
                        }
                    }))?
                );
            }
            AgentCmd::Config {
                work,
                base_url,
                model,
                api_key,
                ca_cert_pem,
                enable,
                disable,
            } => {
                if base_url.is_some()
                    || model.is_some()
                    || api_key.is_some()
                    || ca_cert_pem.is_some()
                    || enable
                    || disable
                {
                    let mut cfg = load_agent_config(&work).unwrap_or_default();
                    if let Some(u) = base_url {
                        cfg.base_url = u;
                    }
                    if let Some(m) = model {
                        cfg.model = m;
                    }
                    if let Some(k) = api_key {
                        cfg.api_key = k;
                    }
                    if let Some(ca) = ca_cert_pem {
                        cfg.ca_cert_pem = Some(ca);
                    }
                    if enable {
                        cfg.enabled = true;
                    }
                    if disable {
                        cfg.enabled = false;
                    }
                    save_agent_config(&work, &cfg)?;
                }
                let st = agent_config_status(&work)?;
                println!("{}", serde_json::to_string_pretty(&st)?);
            }
            AgentCmd::OfflinePack {
                work,
                vendor,
                library,
                markdown_only,
            } => {
                let pack = build_offline_review_pack(&work, &vendor, &library)?;
                if markdown_only {
                    print!("{}", pack.prompt_markdown);
                } else {
                    println!("{}", serde_json::to_string_pretty(&pack)?);
                }
            }
            AgentCmd::ReviewNote {
                work,
                vendor,
                library,
                add,
                author,
            } => {
                if let Some(body) = add {
                    let summary = body.lines().next().unwrap_or(&body).chars().take(120).collect::<String>();
                    let note = append_review_note(&work, &vendor, &library, &author, None, "cli_review", &summary, &body, Vec::new())?;
                    println!("{}", serde_json::to_string_pretty(&note)?);
                } else {
                    let notes = list_review_notes(&work, &vendor, &library, 50)?;
                    println!("{}", serde_json::to_string_pretty(&notes)?);
                }
            }
        },

        Commands::Kb { action } => match action {
            KbCmd::Status { work } => {
                let st = knowledge_status(&work)?;
                println!("{}", serde_json::to_string_pretty(&st)?);
            }
            KbCmd::Index { work } => {
                let res = rebuild_knowledge_index(&work)?;
                println!("{}", serde_json::to_string_pretty(&res)?);
            }
            KbCmd::Docs {
                work,
                vendor,
                library,
                category,
                query,
                limit,
            } => {
                let res = list_knowledge_docs(
                    &work,
                    vendor.as_deref(),
                    library.as_deref(),
                    category.as_deref(),
                    query.as_deref(),
                    limit,
                )?;
                println!("{}", serde_json::to_string_pretty(&res)?);
            }
            KbCmd::Search {
                work,
                query,
                vendor,
                library,
                category,
                limit,
            } => {
                let res = search_knowledge_docs(
                    &work,
                    &query,
                    vendor.as_deref(),
                    library.as_deref(),
                    category.as_deref(),
                    limit,
                )?;
                println!("{}", serde_json::to_string_pretty(&res)?);
            }
            KbCmd::Ingest {
                work,
                title,
                category,
                vendor,
                library,
                file,
            } => {
                let content = fs::read_to_string(&file)?;
                let fname = file.file_name().and_then(|n| n.to_str());
                let res = ingest_knowledge_doc(
                    &work,
                    &title,
                    &category,
                    vendor.as_deref(),
                    library.as_deref(),
                    fname,
                    &content,
                )?;
                println!("{}", serde_json::to_string_pretty(&res)?);
            }
            KbCmd::Qa {
                work,
                vendor,
                library,
                business_ip,
                query,
            } => {
                let res = dual_source_lib_qa(
                    &work,
                    &vendor,
                    &library,
                    business_ip.as_deref(),
                    &query,
                )?;
                println!("{}", serde_json::to_string_pretty(&res)?);
            }
        },

        // --- Tier 3: Plumbing & Debug ---
        Commands::Plumbing { action } => match action {
            PlumbingCmd::InventorySources {
                raw_roots,
                nl_root,
                work,
                nl_version,
                no_raw,
                no_formal,
                vendor,
                library,
                no_verify_raw,
            } => {
                let res = handle_inventory(
                    raw_roots,
                    nl_root,
                    work,
                    nl_version,
                    no_raw,
                    no_formal,
                    vendor,
                    library,
                    no_verify_raw,
                )?;
                println!("{}", serde_json::to_string_pretty(&res)?);
            }
            PlumbingCmd::RefreshEffective {
                work,
                vendor,
                library,
                business_ip,
            } => {
                let res = auto_evolve_effective(&work, &vendor, &library, business_ip.as_deref())?;
                println!("{}", serde_json::to_string_pretty(&res)?);
            }
            PlumbingCmd::RefreshIndex {
                work,
                vendor,
                library,
                force,
                print_index,
            } => {
                let res = if print_index {
                    build_index(&work, &vendor, &library)?
                } else {
                    refresh_index(&work, &vendor, &library, force)?
                };
                println!("{}", serde_json::to_string_pretty(&res)?);
            }
        },
        Commands::Debug { action } => match action {
            DebugCmd::ParseFact {
                view,
                allow_pg,
                include_lut_values,
                allow_multi_library,
                file,
            } => {
                let res = handle_parse_fact(
                    view,
                    allow_pg,
                    include_lut_values,
                    allow_multi_library,
                    file,
                )?;
                println!("{}", serde_json::to_string(&res)?);
            }
            DebugCmd::ParserInfo { allow_pg } => {
                let infos: Vec<_> = supported_views()
                    .iter()
                    .filter_map(|v| current_parser_info(v, allow_pg))
                    .collect();
                println!("{}", serde_json::to_string_pretty(&infos)?);
            }
            DebugCmd::ValidateSchema { schema, file } => {
                let raw = fs::read_to_string(&file)
                    .with_context(|| format!("读取文件失败: {}", file.display()))?;
                let val: Value = serde_json::from_str(&raw)?;
                validate_schema(&val, &schema)?;
                println!("{}", json!({"valid": true, "schema": schema, "file": file}));
            }
            DebugCmd::CanonicalDigest { mode, file } => {
                let raw = read_file_or_stdin(&file)?;
                let val: Value = serde_json::from_str(&raw)?;
                let m: CanonicalMode = mode.into();
                println!(
                    "{}",
                    serde_json::to_string(&json!({
                        "canonical": to_canonical_json(&val, m),
                        "sha256": canonical_sha256_hex(&val, m),
                    }))?
                );
            }
            DebugCmd::ParsePvt { rules_json, paths } => {
                let rules: Option<Value> = match rules_json {
                    Some(s) => Some(serde_json::from_str(&s)?),
                    None => None,
                };
                let rows: Vec<Value> = paths
                    .iter()
                    .map(|p| {
                        let parsed = parse_pvt_from_path(p, rules.as_ref());
                        json!({"path": p, "parsed": pvt_parsed_to_json(&parsed)})
                    })
                    .collect();
                println!("{}", serde_json::to_string(&rows)?);
            }
            DebugCmd::AnalyzeIdentities { policy_json, file } => {
                let raw = read_file_or_stdin(&file)?;
                let views_val: Value = serde_json::from_str(&raw)?;
                let pol_val: Option<Value> = match policy_json {
                    Some(s) => Some(serde_json::from_str(&s)?),
                    None => None,
                };
                let pol = PathNormPolicy::from_value(pol_val.as_ref());
                let views = delivery_views_from_value(&views_val);
                let info = analyze_delivery_identities(&views, &pol);
                let by_rel_str: serde_json::Map<String, Value> = info
                    .by_rel
                    .into_iter()
                    .map(|((v, r), c)| (format!("{v}:{r}"), json!(c)))
                    .collect();
                println!(
                    "{}",
                    serde_json::to_string(&json!({
                        "identity_semantics_sha256": identity_semantics_sha256(),
                        "detected_strip_prefix": info.detected_strip_prefix,
                        "by_rel": Value::Object(by_rel_str),
                    }))?
                );
            }
            DebugCmd::ListPlugins => {
                println!("{}", serde_json::to_string_pretty(&builtin_plugins())?);
            }
        },

        // --- Hidden legacy aliases ---
        Commands::InventorySources {
            raw_roots,
            nl_root,
            work,
            nl_version,
            no_raw,
            no_formal,
            vendor,
            library,
            no_verify_raw,
        } => {
            let res = handle_inventory(
                raw_roots,
                nl_root,
                work,
                nl_version,
                no_raw,
                no_formal,
                vendor,
                library,
                no_verify_raw,
            )?;
            println!("{}", serde_json::to_string_pretty(&res)?);
        }
        Commands::ParseFact {
            view,
            allow_pg,
            include_lut_values,
            allow_multi_library,
            file,
        } => {
            let res = handle_parse_fact(
                view,
                allow_pg,
                include_lut_values,
                allow_multi_library,
                file,
            )?;
            println!("{}", serde_json::to_string(&res)?);
        }
        Commands::ParserInfo { allow_pg } => {
            let infos: Vec<_> = supported_views()
                .iter()
                .filter_map(|v| current_parser_info(v, allow_pg))
                .collect();
            println!("{}", serde_json::to_string_pretty(&infos)?);
        }
        Commands::ValidateSchema { schema, file } => {
            let raw = fs::read_to_string(&file)?;
            let val: Value = serde_json::from_str(&raw)?;
            validate_schema(&val, &schema)?;
            println!("{}", json!({"valid": true, "schema": schema, "file": file}));
        }
        Commands::CanonicalDigest { mode, file } => {
            let raw = read_file_or_stdin(&file)?;
            let val: Value = serde_json::from_str(&raw)?;
            let m: CanonicalMode = mode.into();
            println!(
                "{}",
                serde_json::to_string(&json!({
                    "canonical": to_canonical_json(&val, m),
                    "sha256": canonical_sha256_hex(&val, m),
                }))?
            );
        }
        Commands::OrderDeliveries {
            work,
            vendor,
            library,
        } => {
            let res = handle_order_deliveries(&work, &vendor, &library)?;
            println!("{}", serde_json::to_string_pretty(&res)?);
        }
        Commands::ParsePvt { rules_json, paths } => {
            let rules: Option<Value> = match rules_json {
                Some(s) => Some(serde_json::from_str(&s)?),
                None => None,
            };
            let rows: Vec<Value> = paths
                .iter()
                .map(|p| {
                    let parsed = parse_pvt_from_path(p, rules.as_ref());
                    json!({"path": p, "parsed": pvt_parsed_to_json(&parsed)})
                })
                .collect();
            println!("{}", serde_json::to_string(&rows)?);
        }
        Commands::AnalyzeIdentities { policy_json, file } => {
            let raw = read_file_or_stdin(&file)?;
            let views_val: Value = serde_json::from_str(&raw)?;
            let pol_val: Option<Value> = match policy_json {
                Some(s) => Some(serde_json::from_str(&s)?),
                None => None,
            };
            let pol = PathNormPolicy::from_value(pol_val.as_ref());
            let views = delivery_views_from_value(&views_val);
            let info = analyze_delivery_identities(&views, &pol);
            let by_rel_str: serde_json::Map<String, Value> = info
                .by_rel
                .into_iter()
                .map(|((v, r), c)| (format!("{v}:{r}"), json!(c)))
                .collect();
            println!(
                "{}",
                serde_json::to_string(&json!({
                    "identity_semantics_sha256": identity_semantics_sha256(),
                    "detected_strip_prefix": info.detected_strip_prefix,
                    "by_rel": Value::Object(by_rel_str),
                }))?
            );
        }
        Commands::RefreshEffective {
            work,
            vendor,
            library,
            business_ip,
        } => {
            let res = auto_evolve_effective(&work, &vendor, &library, business_ip.as_deref())?;
            println!("{}", serde_json::to_string_pretty(&res)?);
        }
        Commands::RefreshIndex {
            work,
            vendor,
            library,
            force,
            print_index,
        } => {
            let res = if print_index {
                build_index(&work, &vendor, &library)?
            } else {
                refresh_index(&work, &vendor, &library, force)?
            };
            println!("{}", serde_json::to_string_pretty(&res)?);
        }
        Commands::ListPlugins => {
            println!("{}", serde_json::to_string_pretty(&builtin_plugins())?);
        }
        Commands::AcceptRevision {
            work,
            vendor,
            library,
            revision,
            actor,
            reason,
            business_ip,
        } => {
            let res = accept_revision(
                &work,
                &vendor,
                &library,
                &revision,
                &actor,
                &reason,
                business_ip.as_deref(),
            )?;
            println!("{}", serde_json::to_string_pretty(&res)?);
        }
        Commands::RollbackAcceptance {
            work,
            vendor,
            library,
            revision,
            actor,
            reason,
            business_ip,
        } => {
            let res = rollback_acceptance(
                &work,
                &vendor,
                &library,
                &revision,
                &actor,
                &reason,
                business_ip.as_deref(),
            )?;
            println!("{}", serde_json::to_string_pretty(&res)?);
        }
        Commands::AcceptanceStatus {
            work,
            vendor,
            library,
            business_ip,
        } => {
            let res = acceptance_status(&work, &vendor, &library, 20, business_ip.as_deref())?;
            println!("{}", serde_json::to_string_pretty(&res)?);
        }
        Commands::PartitionIps {
            work,
            vendor,
            library,
            ip_type,
            ips,
        } => {
            let res = partition_library(&work, &vendor, &library, &ips, ip_type.as_deref())?;
            println!("{}", serde_json::to_string_pretty(&res)?);
        }
        Commands::CheckFormal {
            work,
            vendor,
            library,
            nl_version,
            snapshot_id,
            plugins,
            workers,
            no_allow_pg,
        } => {
            let res = run_formal_check(&FormalCheckOptions {
                work,
                vendor,
                library,
                nl_version,
                snapshot_id,
                plugins,
                max_workers: workers,
                allow_pg: !no_allow_pg,
            })?;
            println!("{}", serde_json::to_string_pretty(&res)?);
        }
        Commands::CatalogRebuild { work } => {
            let res = rebuild_catalog(&work)?;
            println!("{}", serde_json::to_string_pretty(&res)?);
        }
        Commands::CatalogQuery {
            work,
            vendor,
            ip_type,
        } => {
            let rows = query_libraries(&work, vendor.as_deref(), ip_type.as_deref())?;
            println!("{}", serde_json::to_string_pretty(&rows)?);
        }
        Commands::RenderReport {
            report,
            html,
            excel,
            accepted_rev,
        } => {
            let res = handle_render_report(report, html, excel, accepted_rev)?;
            println!("{}", serde_json::to_string_pretty(&res)?);
        }
        Commands::ExportOverviewExcel {
            work,
            output,
            vendor,
            ip_type,
        } => {
            let rows = query_libraries(&work, vendor.as_deref(), ip_type.as_deref())?;
            write_overview_excel_atomic(&rows, &output)?;
            println!(
                "{}",
                serde_json::to_string_pretty(&json!({
                    "libraries_exported": rows.len(),
                    "output": output,
                }))?
            );
        }
        Commands::ExportScript {
            work,
            vendor,
            library,
            revision,
            template,
            output_dir,
            output,
            business_ip,
        } => {
            handle_export_script(
                work,
                vendor,
                library,
                revision,
                template,
                output_dir,
                output,
                business_ip,
            )?;
        }
        Commands::AgentStatus { work } => {
            let st = agent_config_status(&work)?;
            println!("{}", serde_json::to_string_pretty(&st)?);
        }
        Commands::AgentOfflinePack {
            work,
            vendor,
            library,
            markdown_only,
        } => {
            let pack = build_offline_review_pack(&work, &vendor, &library)?;
            if markdown_only {
                print!("{}", pack.prompt_markdown);
            } else {
                println!("{}", serde_json::to_string_pretty(&pack)?);
            }
        }
    }
    Ok(())
}
