use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};

use anyhow::{Context, Result};
use clap::{Parser, Subcommand, ValueEnum};
use qor_agent::{
    agent_config_status, build_offline_review_pack, discover_work_libraries,
    latest_check_report_path, tool_library_status,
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
        #[arg(long = "workers", default_value_t = 4)]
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
        #[arg(long = "workers", default_value_t = 4)]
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
        #[arg(long = "workers", default_value_t = 4)]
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
        #[arg(long = "workers", default_value_t = 4)]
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
