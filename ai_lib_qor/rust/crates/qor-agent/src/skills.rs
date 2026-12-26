//! Built-in `pd_lib_agent` primary orchestrator persona & Unified Single-Source Skill Registry.
//!
//! Unifies ALL three surfaces from ONE canonical definition (eliminating manual drift between
//! `.agents/skills`, `.opencode/skills`, and Web `skills/`):
//! - **8 CLI Routing Governance Skills** (`.agents/skills`):
//!   `ai-lib-qor-reviewer`, `ai-lib-l-curator`, `ai-lib-ops-publisher`, `ai-lib-check-extender`,
//!   `ai-lib-path-sources`, `ai-lib-ip-partition-fix`, `ai-lib-partition-audit-round`, `ai-lib-compare`
//! - **6 OpenCode Business Skills** (`.opencode/skills`):
//!   `doc-qa-assistant`, `lib-qa`, `pvt-corner-audit`, `qor-diff-impact`,
//!   `release-signoff-review`, `vendor-issue-brief`
//! - **6 Web Scenario Domains × 10 Skills** (`review`, `diff`, `quality`, `pvt`, `ops`, `docs`)
//!   with `layer`, `parent`, `featured`, `triggers`, and `order` metadata so high-frequency tasks
//!   surface first while domain-grouped skills stay aligned with CLI governance playbooks.
//!
//! At runtime, dynamically merges on-disk `.agents/skills/*/SKILL.md` and
//! `.opencode/skills/*/SKILL.md` overrides and reports `sync_status`.

use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};

pub const EMBEDDED_PD_LIB_AGENT_MD: &str =
    include_str!("../../../../.opencode/agents/pd_lib_agent.md");

const EMBEDDED_CORE_SKILLS: &[(&str, &str)] = &[
    (
        "ai-lib-qor-reviewer",
        include_str!("../../../../.agents/skills/ai-lib-qor-reviewer/SKILL.md"),
    ),
    (
        "ai-lib-l-curator",
        include_str!("../../../../.agents/skills/ai-lib-l-curator/SKILL.md"),
    ),
    (
        "ai-lib-ops-publisher",
        include_str!("../../../../.agents/skills/ai-lib-ops-publisher/SKILL.md"),
    ),
    (
        "ai-lib-check-extender",
        include_str!("../../../../.agents/skills/ai-lib-check-extender/SKILL.md"),
    ),
];

struct CanonicalSkillMeta {
    name: &'static str,
    title: &'static str,
    description: &'static str,
    category: &'static str,
    surfaces: &'static [&'static str],
    web_domain: Option<&'static str>,
    web_domain_label: Option<&'static str>,
    layer: &'static str,
    parent: Option<&'static str>,
    featured: bool,
    order: u16,
    gate_level: &'static str,
    triggers: &'static [&'static str],
    default_playbook: &'static str,
}

const CANONICAL_SKILLS: &[CanonicalSkillMeta] = &[
    // --- 8 CLI Governance Routing Skills (Table 2: .agents/skills) ---
    CanonicalSkillMeta {
        name: "ai-lib-qor-reviewer",
        title: "QoR 跨版本深度审查",
        description: "跨版本 QoR 深度审查；FAIL / INCONCLUSIVE 排查、Formal 对齐与放行建议。",
        category: "QoR 审查与签核",
        surfaces: &["cli", "opencode"],
        web_domain: None,
        web_domain_label: None,
        layer: "governance",
        parent: None,
        featured: true,
        order: 10,
        gate_level: "L0",
        triggers: &["fail", "阻断", "无法判定", "inconclusive", "签核", "放行", "qor", "审查", "formal", "对齐"],
        default_playbook: "使用只读事实与检查报告核查 FAIL/INCONCLUSIVE 根因与 Formal 对齐状态，给出 GO/CONDITIONAL/HOLD 建议。",
    },
    CanonicalSkillMeta {
        name: "ai-lib-l-curator",
        title: "L1–L3 受控治理与纠偏",
        description: "L1–L3 受控治理：顺序异常、同名多代混堆、Latest 软链、分轨、Policy-A 重建与水位线。",
        category: "L层治理与分轨",
        surfaces: &["cli", "opencode"],
        web_domain: None,
        web_domain_label: None,
        layer: "governance",
        parent: None,
        featured: true,
        order: 20,
        gate_level: "L2",
        triggers: &["排序", "顺序", "冲突", "order_error", "坏包", "混堆", "重影", "policy-a", "水位线", "l1", "l2", "l3"],
        default_playbook: "严格遵循『只读诊断 → Dry-Run 提案等人工确认 → 受控执行 → 复验』四步闭环，严禁直接修改 RAW 与历史快照。",
    },
    CanonicalSkillMeta {
        name: "ai-lib-ops-publisher",
        title: "三层刷新与静态门户发布",
        description: "三层刷新、批量质检、静态门户打包，以及磁盘统计和缓存清理。",
        category: "刷新与门户运维",
        surfaces: &["cli", "opencode"],
        web_domain: None,
        web_domain_label: None,
        layer: "governance",
        parent: None,
        featured: true,
        order: 30,
        gate_level: "L1",
        triggers: &["同步", "刷新", "批量", "门户", "portal", "打包", "离线", "磁盘", "缓存", "cache", "catalog"],
        default_playbook: "执行增量三层刷新、批量待检库体检、静态门户导出及先 Dry-Run 后确认的可重建缓存清理。",
    },
    CanonicalSkillMeta {
        name: "ai-lib-check-extender",
        title: "规则插件与模板扩展",
        description: "接入检查插件、Corner 验收表、PVT/RC 命名及豁免、报告和 EDA 脚本模板。",
        category: "规则与模板扩展",
        surfaces: &["cli", "opencode"],
        web_domain: None,
        web_domain_label: None,
        layer: "governance",
        parent: None,
        featured: false,
        order: 40,
        gate_level: "L2",
        triggers: &["插件", "plugin", "脚本", "模板", "csh", "workflow", "扩展", "豁免", "waiver", "corner表"],
        default_playbook: "将检查脚本与规则规范化接入可插拔 PLUGIN_SPEC 契约、Corner 验收表与 EDA .csh.j2 模板。",
    },
    CanonicalSkillMeta {
        name: "ai-lib-path-sources",
        title: "来源路径配置治理",
        description: "创建、维护或受控修改 path_sources.json 来源配置。",
        category: "L层治理与分轨",
        surfaces: &["cli", "opencode"],
        web_domain: None,
        web_domain_label: None,
        layer: "governance",
        parent: Some("ai-lib-l-curator"),
        featured: false,
        order: 50,
        gate_level: "L2",
        triggers: &["path_sources", "来源配置", "raw_root", "nl_root", "目录配置", "数据源"],
        default_playbook: "# ai-lib-path-sources\n\n## 目标\n安全创建、核验或受控修改 `work/path_sources.json`（L2 门禁）。\n\n## 闭环步骤\n1. 只读检查现有 `path_sources.json` / `work_config.json` 与目录可读性。\n2. 生成 `decision_proposal.v1` 预览 diff 与 CAS SHA-256 指纹。\n3. 人工确认后再落盘并通过 Schema 校验，不自动扫描外部 RAW。",
    },
    CanonicalSkillMeta {
        name: "ai-lib-ip-partition-fix",
        title: "未归类交付分轨修复",
        description: "诊断并处理未归类交付（needs_review.unassigned）与多 IP 归属冲突。",
        category: "L层治理与分轨",
        surfaces: &["cli", "opencode"],
        web_domain: None,
        web_domain_label: None,
        layer: "governance",
        parent: Some("ai-lib-l-curator"),
        featured: false,
        order: 60,
        gate_level: "L2",
        triggers: &["unassigned", "未归类", "未分配", "分轨修复", "ip归属", "needs_review", "多ip"],
        default_playbook: "# ai-lib-ip-partition-fix\n\n## 目标\n定位 `ip_partition.json` 中 `needs_review.unassigned` 与 `conflicts` 交付包。\n\n## 闭环步骤\n1. 列出未归类交付的文件特征与候选业务 IP。\n2. 生成分轨规则提案预览（`delivery_organizer.json` / `ip_partition.json`）。\n3. 经人工确认后应用并重算各业务 IP 有效版本与索引。",
    },
    CanonicalSkillMeta {
        name: "ai-lib-partition-audit-round",
        title: "业务 IP 分轨端到端核查",
        description: "端到端组织一轮业务 IP 分轨与有效版本核查。",
        category: "L层治理与分轨",
        surfaces: &["cli"],
        web_domain: None,
        web_domain_label: None,
        layer: "governance",
        parent: Some("ai-lib-l-curator"),
        featured: false,
        order: 70,
        gate_level: "L0",
        triggers: &["分轨核查", "partition audit", "轨道巡检", "全轨核查", "业务ip核查"],
        default_playbook: "# ai-lib-partition-audit-round\n\n## 目标\n对多业务 IP 库执行一轮完整只读巡检：交付排序 → IP 分轨覆盖 → 各轨有效版成员 → 签核状态汇总。\n\n## 交付物\n输出按业务 IP 分轨的健康矩阵、未分配/冲突清单及建议修复顺序。",
    },
    CanonicalSkillMeta {
        name: "ai-lib-compare",
        title: "库内文件盘点与精准对比",
        description: "库内文件盘点，按指定对象比较版本或文件（LEF↔LEF、LEF↔LIB、LIB↔LIB、Verilog↔Verilog）。",
        category: "版本与文件对比",
        surfaces: &["cli"],
        web_domain: None,
        web_domain_label: None,
        layer: "governance",
        parent: Some("ai-lib-qor-reviewer"),
        featured: true,
        order: 80,
        gate_level: "L0",
        triggers: &["compare", "对比", "比较", "dry-run", "lef对比", "lib对比", "verilog对比", "文件比较"],
        default_playbook: "# ai-lib-compare\n\n## 目标\n支持跨版本或任意多文件（Dry-Run）精准对比，自动识别 LEF↔LEF、LEF↔Liberty、Liberty↔Liberty、Verilog↔Verilog、CDL↔CDL、LIB↔DB 规则。\n\n## 命令\n- CLI: `ai-lib-qor-rs compare --work <W> --vendor <V> --library <L> --file <V:VER:PATH> ...`\n- Web: 打开 `/path/dry-run` 独立对比工作台。",
    },

    // --- 6 OpenCode Business Skills & 6 Web Scenario Domains × 10 Skills (Tables 3 & 4) ---
    CanonicalSkillMeta {
        name: "release-signoff-review",
        title: "版本签核把关",
        description: "版本签核把关，综合质量检查、覆盖边界与文档证据，形成 GO / CONDITIONAL / HOLD 建议。",
        category: "版本审查",
        surfaces: &["opencode", "web"],
        web_domain: Some("review"),
        web_domain_label: Some("版本审查"),
        layer: "scenario",
        parent: Some("ai-lib-qor-reviewer"),
        featured: true,
        order: 100,
        gate_level: "L0",
        triggers: &["能不能引入", "签核", "把关", "signoff", "go", "hold", "放行", "准入"],
        default_playbook: "# release-signoff-review\n\n## 任务\n综合结构化检查结果（FAIL/INCONCLUSIVE/解析覆盖）、Formal 对齐与交付文档说明，输出明确的 **GO / CONDITIONAL / HOLD** 建议。\n\n## 硬约束\n- 明确标注数据来源、适用版本、检查范围和缺失证据。\n- 最终放行建议仅供工程决策，**不等于**下游项目实际签核。",
    },
    CanonicalSkillMeta {
        name: "library-health-check",
        title: "库健康体检",
        description: "一键盘点当前库有效版本、交付排序、多 IP 分轨、索引水位线与最近质检健康度。",
        category: "版本审查",
        surfaces: &["web"],
        web_domain: Some("review"),
        web_domain_label: Some("版本审查"),
        layer: "scenario",
        parent: Some("ai-lib-qor-reviewer"),
        featured: true,
        order: 110,
        gate_level: "L0",
        triggers: &["健康", "体检", "health", "状态", "概览", "巡检"],
        default_playbook: "# library-health-check\n\n只读汇总库版本链、索引新鲜度、最新检查结论与 Formal 健康状态，快速识别待处理阻塞点。",
    },
    CanonicalSkillMeta {
        name: "version-evolution",
        title: "版本与交付历史",
        description: "梳理 FULL/PATCH 组建链条、历次 RAW 交付演进、新增/替换/移除文件脉络。",
        category: "版本审查",
        surfaces: &["web"],
        web_domain: Some("review"),
        web_domain_label: Some("版本审查"),
        layer: "scenario",
        parent: Some("ai-lib-qor-reviewer"),
        featured: false,
        order: 120,
        gate_level: "L0",
        triggers: &["历史", "演进", "evolution", "full", "patch", "交付记录", "版本链"],
        default_playbook: "# version-evolution\n\n基于 `effective/` 与 `delivery/` 归档还原每一版 `rev_0001..rev_000N` 的来源交付、FULL/PATCH 继承链与关键变化。",
    },
    CanonicalSkillMeta {
        name: "qor-diff-impact",
        title: "变更影响分级",
        description: "跨版本变更与下游影响分级（Pin/Macro/Cell/Corner 变化对综合、PR、STA 的影响）。",
        category: "版本与文件",
        surfaces: &["opencode", "web"],
        web_domain: Some("diff"),
        web_domain_label: Some("版本与文件"),
        layer: "scenario",
        parent: Some("ai-lib-qor-reviewer"),
        featured: true,
        order: 200,
        gate_level: "L0",
        triggers: &["变了什么", "差异", "影响", "impact", "pin", "macro", "cell", "sta", "pr"],
        default_playbook: "# qor-diff-impact\n\n按 P0（接口/Pin/Macro 尺寸破坏性变化）、P1（Corner/工作条件增减）、P2（文档/元信息变更）对跨版本差异进行下游影响分级。",
    },
    CanonicalSkillMeta {
        name: "file-inventory",
        title: "文件盘点与 View 构成",
        description: "盘点有效版成员与 RAW 交付的 View 构成、来源分布与未纳入文件。",
        category: "版本与文件",
        surfaces: &["web"],
        web_domain: Some("diff"),
        web_domain_label: Some("版本与文件"),
        layer: "scenario",
        parent: Some("ai-lib-compare"),
        featured: false,
        order: 210,
        gate_level: "L0",
        triggers: &["盘点", "inventory", "view", "成员", "清单", "来自哪次交付", "文件列表"],
        default_playbook: "# file-inventory\n\n查询结构化有效版成员与 `file_index.json`，回答文件 View 分布、来源交付追溯与未纳入清单。",
    },
    CanonicalSkillMeta {
        name: "formal-nl-status",
        title: "正式 NL 状态与对齐",
        description: "核查 Formal (NL) 正式库软链快照、与已签核有效版的差异及来源待办。",
        category: "版本与文件",
        surfaces: &["web"],
        web_domain: Some("diff"),
        web_domain_label: Some("版本与文件"),
        layer: "scenario",
        parent: Some("ai-lib-qor-reviewer"),
        featured: false,
        order: 220,
        gate_level: "L0",
        triggers: &["formal", "nl", "正式库", "软链", "晋升", "对账"],
        default_playbook: "# formal-nl-status\n\n核对 Formal (NL) 快照指向的 RAW 交付版本、与已采纳有效版的偏差以及失效软链/跨版本冲突。",
    },
    CanonicalSkillMeta {
        name: "vendor-issue-brief",
        title: "Vendor 缺陷反馈单",
        description: "整理面向 Vendor 的缺陷反馈单（按根因去重、附文件路径、Pin/Cell 证据与期望修复项）。",
        category: "质量反馈",
        surfaces: &["opencode", "web"],
        web_domain: Some("quality"),
        web_domain_label: Some("质量反馈"),
        layer: "scenario",
        parent: Some("ai-lib-qor-reviewer"),
        featured: true,
        order: 300,
        gate_level: "L0",
        triggers: &["vendor", "反馈", "issue", "缺陷", "提单", "邮件", "供应商"],
        default_playbook: "# vendor-issue-brief\n\n将 FAIL 与关键 INCONCLUSIVE 结论按根因聚合，生成可直接发给 Vendor 的中/英文结构化问题反馈单（含精确文件名、对象名与复现证据）。",
    },
    CanonicalSkillMeta {
        name: "pvt-corner-audit",
        title: "PVT/RC 与 LIB/DB 体检",
        description: "PVT/RC Corner 与 .lib/.db 完整性体检，核查缺失 Corner、命名异常与 LIB/DB 配对缺口。",
        category: "Corner 体检",
        surfaces: &["opencode", "web"],
        web_domain: Some("pvt"),
        web_domain_label: Some("Corner 体检"),
        layer: "scenario",
        parent: Some("ai-lib-qor-reviewer"),
        featured: true,
        order: 400,
        gate_level: "L0",
        triggers: &["pvt", "corner", "rc", "db", "配对", "缺失corner", "电压", "温度"],
        default_playbook: "# pvt-corner-audit\n\n查询结构化 PVT/RC 清单与 Corner 验收表，定位缺失 Corner、未配对 `.lib/.db` 及双轨电压/温度命名异常。",
    },
    CanonicalSkillMeta {
        name: "ops-refresh-publish",
        title: "刷新运维与门户发布",
        description: "指导或协调三层增量刷新、待检库批量质检、离线静态门户发布与安全缓存清理。",
        category: "日常运维",
        surfaces: &["web"],
        web_domain: Some("ops"),
        web_domain_label: Some("日常运维"),
        layer: "scenario",
        parent: Some("ai-lib-ops-publisher"),
        featured: false,
        order: 500,
        gate_level: "L1",
        triggers: &["运维", "发布", "刷新", "门户", "缓存", "磁盘"],
        default_playbook: "# ops-refresh-publish\n\n复用 `ai-lib-ops-publisher` 契约，执行 L1 门禁下的三层增量刷新、离线静态门户更新与可重建缓存统计。",
    },
    CanonicalSkillMeta {
        name: "doc-qa-assistant",
        title: "交付文档问答",
        description: "交付文档问答与变更交叉核验（检索 PDF、README、Release Note、User Guide、TXT 证据）。",
        category: "文档问答",
        surfaces: &["opencode", "web"],
        web_domain: Some("docs"),
        web_domain_label: Some("文档问答"),
        layer: "scenario",
        parent: Some("lib-qa"),
        featured: true,
        order: 600,
        gate_level: "L0",
        triggers: &["文档", "doc", "pdf", "readme", "release note", "userguide", "user guide", "限制", "说明", "知识库"],
        default_playbook: "# doc-qa-assistant\n\n调用 `query_knowledge_docs` 与 `dual_source_lib_qa` 检索 `ip_rag.db` 中的 Release Note、User Guide 与团队知识文档，并严格标明文档路径与适用版本。",
    },
    CanonicalSkillMeta {
        name: "lib-qa",
        title: "双源库问答编排",
        description: "结构化数据（projection.sqlite）与文档检索（ip_rag.db）的双源问答编排与交叉核验。",
        category: "文档问答",
        surfaces: &["opencode"],
        web_domain: None,
        web_domain_label: None,
        layer: "orchestrator",
        parent: None,
        featured: true,
        order: 610,
        gate_level: "L0",
        triggers: &["lib-qa", "双源", "交叉核验", "数据库", "知识库", "问答", "最新", "限制"],
        default_playbook: "# lib-qa\n\n## 双源编排原则\n1. 结构化问题（最新版本、Corner 缺失、文件来源、规则结论）优先查 `projection.sqlite` 与已保存业务 JSON。\n2. 文档性问题（使用限制、Release Note 变更说明、User Guide 约束）查询 `ip_rag.db`。\n3. **两路互相校验、绝不相互替代**：程序发现 Pin 变化 ≠ 文档已解释；文档声称修复 ≠ 已通过检查验证。回答必须标明来源、适用版本、检查范围和缺失证据。",
    },
];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SkillSpec {
    pub name: String,
    pub title: String,
    pub description: String,
    pub category: String,
    pub source: String,
    pub sync_status: String,
    pub surfaces: Vec<String>,
    pub web_domain: Option<String>,
    pub web_domain_label: Option<String>,
    pub layer: String,
    pub parent: Option<String>,
    pub featured: bool,
    pub order: u16,
    pub gate_level: String,
    pub triggers: Vec<String>,
    pub path: Option<String>,
    pub references: Vec<String>,
    pub body: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SkillSummary {
    pub name: String,
    pub title: String,
    pub description: String,
    pub category: String,
    pub source: String,
    pub sync_status: String,
    pub surfaces: Vec<String>,
    pub web_domain: Option<String>,
    pub web_domain_label: Option<String>,
    pub layer: String,
    pub parent: Option<String>,
    pub featured: bool,
    pub order: u16,
    pub gate_level: String,
    pub triggers: Vec<String>,
    pub path: Option<String>,
    pub references: Vec<String>,
    pub body_bytes: usize,
}

impl From<&SkillSpec> for SkillSummary {
    fn from(s: &SkillSpec) -> Self {
        Self {
            name: s.name.clone(),
            title: s.title.clone(),
            description: s.description.clone(),
            category: s.category.clone(),
            source: s.source.clone(),
            sync_status: s.sync_status.clone(),
            surfaces: s.surfaces.clone(),
            web_domain: s.web_domain.clone(),
            web_domain_label: s.web_domain_label.clone(),
            layer: s.layer.clone(),
            parent: s.parent.clone(),
            featured: s.featured,
            order: s.order,
            gate_level: s.gate_level.clone(),
            triggers: s.triggers.clone(),
            path: s.path.clone(),
            references: s.references.clone(),
            body_bytes: s.body.len(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct GateDecision {
    pub level: String,
    pub label: String,
    pub policy: String,
}

fn candidate_repo_roots(work_root: &Path) -> Vec<PathBuf> {
    let mut roots = Vec::new();
    roots.push(work_root.to_path_buf());
    if let Some(p) = work_root.parent() {
        roots.push(p.to_path_buf());
    }
    if let Ok(cwd) = std::env::current_dir() {
        roots.push(cwd.clone());
        if let Some(p) = cwd.parent() {
            roots.push(p.to_path_buf());
        }
    }
    roots
}

/// Load the `pd_lib_agent` primary system prompt (disk live copy preferred, embedded fallback).
pub fn load_pd_lib_agent_prompt(work_root: &Path) -> (String, String) {
    for base in candidate_repo_roots(work_root) {
        let p = base.join(".opencode").join("agents").join("pd_lib_agent.md");
        if p.is_file() {
            if let Ok(raw) = fs::read_to_string(&p) {
                return (raw, p.to_string_lossy().to_string());
            }
        }
    }
    (
        EMBEDDED_PD_LIB_AGENT_MD.to_string(),
        "embedded://.opencode/agents/pd_lib_agent.md".to_string(),
    )
}

fn parse_skill_markdown(
    fallback_name: &str,
    raw: &str,
    source: &str,
    path: Option<String>,
    references: Vec<String>,
    canonical: Option<&CanonicalSkillMeta>,
) -> SkillSpec {
    let mut name = fallback_name.to_string();
    let mut description = String::new();
    let mut body = raw.to_string();

    if let Some(rest) = raw.strip_prefix("---\n").or_else(|| raw.strip_prefix("---\r\n")) {
        if let Some(end_idx) = rest.find("\n---") {
            let fm = &rest[..end_idx];
            body = rest[end_idx + 4..].trim_start().to_string();
            let mut in_desc_block = false;
            for line in fm.lines() {
                let trimmed = line.trim();
                if in_desc_block {
                    if line.starts_with(' ') || line.starts_with('\t') {
                        if !description.is_empty() {
                            description.push(' ');
                        }
                        description.push_str(trimmed);
                        continue;
                    } else {
                        in_desc_block = false;
                    }
                }
                if let Some(v) = trimmed.strip_prefix("name:") {
                    let cleaned = v.trim().trim_matches('"').trim_matches('\'');
                    if !cleaned.is_empty() {
                        name = cleaned.to_string();
                    }
                } else if let Some(v) = trimmed.strip_prefix("description:") {
                    let cleaned = v.trim();
                    if cleaned == ">" || cleaned == ">-" || cleaned == "|" || cleaned == "|-" {
                        in_desc_block = true;
                    } else {
                        description = cleaned.trim_matches('"').trim_matches('\'').to_string();
                    }
                }
            }
        }
    }

    if description.is_empty() {
        description = canonical
            .map(|c| c.description.to_string())
            .unwrap_or_else(|| {
                body.lines()
                    .find(|l| !l.trim().is_empty() && !l.trim().starts_with('#'))
                    .unwrap_or("专精审查 Skill")
                    .trim()
                    .chars()
                    .take(160)
                    .collect()
            });
    }

    let sync_status = if source == "workspace" {
        if canonical.is_some() {
            "synced_workspace".to_string()
        } else {
            "workspace_custom".to_string()
        }
    } else {
        "canonical_builtin".to_string()
    };

    if let Some(c) = canonical {
        SkillSpec {
            name,
            title: c.title.to_string(),
            description,
            category: c.category.to_string(),
            source: source.to_string(),
            sync_status,
            surfaces: c.surfaces.iter().map(|s| s.to_string()).collect(),
            web_domain: c.web_domain.map(ToString::to_string),
            web_domain_label: c.web_domain_label.map(ToString::to_string),
            layer: c.layer.to_string(),
            parent: c.parent.map(ToString::to_string),
            featured: c.featured,
            order: c.order,
            gate_level: c.gate_level.to_string(),
            triggers: c.triggers.iter().map(|s| s.to_string()).collect(),
            path,
            references,
            body,
        }
    } else {
        SkillSpec {
            name: name.clone(),
            title: name,
            description,
            category: "扩展审查子 Skill".to_string(),
            source: source.to_string(),
            sync_status,
            surfaces: vec!["cli".to_string(), "web".to_string()],
            web_domain: Some("review".to_string()),
            web_domain_label: Some("版本审查".to_string()),
            layer: "extension".to_string(),
            parent: None,
            featured: false,
            order: 900,
            gate_level: "L0".to_string(),
            triggers: Vec::new(),
            path,
            references,
            body,
        }
    }
}

/// Discover ALL unified Skills from a single canonical catalog (8 CLI governance +
/// 6 OpenCode business + 6 Web scenario domains × 10 skills) merged with live
/// `.agents/skills/*/SKILL.md` and `.opencode/skills/*/SKILL.md` disk overrides.
pub fn discover_skills(work_root: &Path) -> Vec<SkillSpec> {
    let mut by_name: BTreeMap<String, SkillSpec> = BTreeMap::new();
    let canonical_by_name: BTreeMap<&str, &CanonicalSkillMeta> = CANONICAL_SKILLS
        .iter()
        .map(|c| (c.name, c))
        .collect();
    let embedded_by_name: BTreeMap<&str, &str> = EMBEDDED_CORE_SKILLS.iter().copied().collect();

    // 1. Seed from single canonical source of truth
    for c in CANONICAL_SKILLS {
        let raw = embedded_by_name
            .get(c.name)
            .copied()
            .unwrap_or(c.default_playbook);
        let default_path = if c.surfaces.contains(&"cli") {
            format!(".agents/skills/{}/SKILL.md", c.name)
        } else if c.surfaces.contains(&"opencode") {
            format!(".opencode/skills/{}/SKILL.md", c.name)
        } else {
            format!("skills/{}/SKILL.md", c.name)
        };
        let spec = parse_skill_markdown(
            c.name,
            raw,
            "builtin",
            Some(default_path),
            Vec::new(),
            Some(c),
        );
        by_name.insert(spec.name.clone(), spec);
    }

    // 2. Overlay live workspace skills from `.agents/skills` and `.opencode/skills`
    for base in candidate_repo_roots(work_root) {
        for rel_root in [".agents/skills", ".opencode/skills", "skills"] {
            let skills_dir = base.join(rel_root);
            if !skills_dir.is_dir() {
                continue;
            }
            if let Ok(entries) = fs::read_dir(&skills_dir) {
                for ent in entries.flatten() {
                    let dir = ent.path();
                    if !dir.is_dir() {
                        continue;
                    }
                    let skill_md = dir.join("SKILL.md");
                    if !skill_md.is_file() {
                        continue;
                    }
                    let folder_name = ent.file_name().to_string_lossy().to_string();
                    if let Ok(raw) = fs::read_to_string(&skill_md) {
                        let mut refs = Vec::new();
                        let ref_dir = dir.join("references");
                        if ref_dir.is_dir() {
                            if let Ok(rd) = fs::read_dir(&ref_dir) {
                                for r in rd.flatten() {
                                    if r.path().is_file() {
                                        refs.push(r.file_name().to_string_lossy().to_string());
                                    }
                                }
                                refs.sort();
                            }
                        }
                        let canon = canonical_by_name.get(folder_name.as_str()).copied();
                        let spec = parse_skill_markdown(
                            &folder_name,
                            &raw,
                            "workspace",
                            Some(skill_md.to_string_lossy().to_string()),
                            refs,
                            canon,
                        );
                        by_name.insert(spec.name.clone(), spec);
                    }
                }
            }
        }
    }

    let mut out: Vec<SkillSpec> = by_name.into_values().collect();
    out.sort_by(|a, b| a.order.cmp(&b.order).then_with(|| a.name.cmp(&b.name)));
    out
}

/// Group Web-surface skills into the 6 scenario domains (`review`, `diff`, `quality`, `pvt`, `ops`, `docs`)
/// ordered by `order` with featured skills highlighted first.
pub fn web_skill_domains(work_root: &Path) -> Vec<Value> {
    let all = discover_skills(work_root);
    let domains = [
        ("review", "版本审查", "签核把关、库健康体检与版本演进"),
        ("diff", "版本与文件", "变更影响分级、文件盘点与 Formal 对齐"),
        ("quality", "质量反馈", "面向 Vendor 的缺陷反馈单与证据整理"),
        ("pvt", "Corner 体检", "PVT/RC Corner 与 LIB/DB 完整性核查"),
        ("ops", "日常运维", "三层刷新、批量质检与静态门户发布"),
        ("docs", "文档问答", "PDF/README/User Guide 交付文档与双源核验"),
    ];
    domains
        .iter()
        .map(|(id, label, subtitle)| {
            let mut items: Vec<SkillSummary> = all
                .iter()
                .filter(|s| s.web_domain.as_deref() == Some(*id))
                .map(SkillSummary::from)
                .collect();
            items.sort_by(|a, b| {
                b.featured
                    .cmp(&a.featured)
                    .then_with(|| a.order.cmp(&b.order))
            });
            json!({
                "id": id,
                "label": label,
                "subtitle": subtitle,
                "count": items.len(),
                "skills": items,
            })
        })
        .collect()
}

/// Produce a single-source alignment summary across CLI (8), OpenCode (12), and Web (10) surfaces.
pub fn skill_sync_report(work_root: &Path) -> Value {
    let all = discover_skills(work_root);
    let cli_count = all.iter().filter(|s| s.surfaces.iter().any(|x| x == "cli")).count();
    let opencode_count = all.iter().filter(|s| s.surfaces.iter().any(|x| x == "opencode")).count();
    let web_count = all.iter().filter(|s| s.surfaces.iter().any(|x| x == "web")).count();
    let workspace_synced = all.iter().filter(|s| s.source == "workspace").count();
    json!({
        "single_source_of_truth": true,
        "total_skills": all.len(),
        "cli_routing_skills": cli_count,
        "opencode_skills": opencode_count,
        "web_scenario_skills": web_count,
        "workspace_override_count": workspace_synced,
    })
}

pub fn get_skill_by_name(work_root: &Path, name: &str) -> Option<SkillSpec> {
    discover_skills(work_root)
        .into_iter()
        .find(|s| s.name.eq_ignore_ascii_case(name.trim()))
}

/// Automatically route 1-2 most relevant Skills based on user query (or honor explicit user selection).
pub fn route_skills_for_query(
    query: &str,
    all_skills: &[SkillSpec],
    explicit_skills: &[String],
) -> Vec<SkillSpec> {
    if !explicit_skills.is_empty() {
        let mut chosen = Vec::new();
        for req in explicit_skills {
            if let Some(s) = all_skills.iter().find(|x| x.name.eq_ignore_ascii_case(req.trim())) {
                chosen.push(s.clone());
            }
        }
        if !chosen.is_empty() {
            return chosen;
        }
    }

    let q = query.to_lowercase();
    let mut scored: Vec<(usize, u16, &SkillSpec)> = Vec::new();
    for s in all_skills {
        let mut score = 0usize;
        if q.contains(&s.name.to_lowercase()) {
            score += 12;
        }
        for kw in &s.triggers {
            if !kw.is_empty() && q.contains(&kw.to_lowercase()) {
                score += 3;
            }
        }
        if score == 0 {
            for tok in s.name.split(['-', '_']) {
                if tok.len() >= 3 && q.contains(&tok.to_lowercase()) {
                    score += 2;
                }
            }
        }
        if score > 0 {
            if s.featured {
                score += 1;
            }
            scored.push((score, s.order, s));
        }
    }

    scored.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| a.1.cmp(&b.1)));
    if scored.is_empty() {
        if let Some(def) = all_skills.iter().find(|s| s.name == "ai-lib-qor-reviewer") {
            return vec![def.clone()];
        }
        return all_skills.iter().take(1).cloned().collect();
    }
    scored.into_iter().take(2).map(|(_, _, s)| s.clone()).collect()
}

/// Classify user intent into the 3-tier operation gate from `pd_lib_agent.md` & Harness contract.
pub fn classify_gate_level(query: &str) -> GateDecision {
    let q = query.to_lowercase();
    for kw in [
        "签核", "采纳", "回退", "accept", "rollback", "排除", "修改配置", "重建", "删除",
        "归档", "排序保存", "apply", "覆盖", "分轨落盘",
    ] {
        if q.contains(kw) {
            return GateDecision {
                level: "L2".to_string(),
                label: "L2 · 权威变更门禁（须先 Dry-Run 预览并经人工确认）".to_string(),
                policy: "仅生成变更影响对照与提案草案，严禁自动修改有效版本、配置或代签核。".to_string(),
            };
        }
    }
    for kw in ["重跑检查", "刷新", "同步", "重建缓存", "导出门户", "批量检查"] {
        if q.contains(kw) {
            return GateDecision {
                level: "L1".to_string(),
                label: "L1 · 派生更新门禁（说明范围后可执行）".to_string(),
                policy: "仅涉及派生索引、检查报告或门户刷新，不改动权威历史。".to_string(),
            };
        }
    }
    GateDecision {
        level: "L0".to_string(),
        label: "L0 · 只读诊断与双路取证（直接放行）".to_string(),
        policy: "零写入、零扫描外部 RAW，仅读取已归档事实与文档。".to_string(),
    }
}

/// Assemble the full `pd_lib_agent` system prompt injecting activated Skill playbooks (size-bounded).
pub fn compose_pd_lib_agent_system_prompt(
    work_root: &Path,
    vendor: &str,
    library: &str,
    business_ip: Option<&str>,
    activated_skills: &[SkillSpec],
    gate: &GateDecision,
) -> String {
    let (base_prompt, _) = load_pd_lib_agent_prompt(work_root);
    let mut out = String::new();
    out.push_str(&base_prompt);
    out.push_str("\n\n---\n## 当前会话上下文与 Harness 约束\n");
    out.push_str(&format!(
        "- 当前库范围：`{vendor} / {library}`{}\n",
        business_ip
            .filter(|s| !s.is_empty())
            .map(|ip| format!("（业务 IP：`{ip}`）"))
            .unwrap_or_default()
    ));
    out.push_str(&format!("- 当前操作门禁：**{}** — {}\n", gate.label, gate.policy));
    out.push_str("- 双源取证约束：结构化事实（`projection.sqlite` / `work/`）与交付文档（`ip_rag.db`）互相校验、不能相互替代；回答须标明来源、适用版本、检查范围与缺失证据；签核建议（`GO`/`CONDITIONAL`/`HOLD`）不等于实际人工签核。\n");

    for s in activated_skills {
        out.push_str(&format!("\n\n---\n## 已激活专精 Skill：`{}`（{} · {}）\n", s.name, s.title, s.category));
        let mut end = s.body.len().min(4500);
        while end > 0 && !s.body.is_char_boundary(end) {
            end -= 1;
        }
        out.push_str(&s.body[..end]);
        if end < s.body.len() {
            out.push_str("\n...[已摘要截断，完整内容可调用 read_skill 工具读取]");
        }
    }
    out
}
