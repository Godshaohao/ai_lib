//! Built-in `pd_lib_agent` primary orchestrator persona & dynamic Skill loader.
//!
//! Mirrors `.opencode/agents/pd_lib_agent.md` and `.agents/skills/*/SKILL.md`:
//! - Always ships with compile-time embedded `pd_lib_agent` + 4 core skills so a
//!   single air-gapped binary works out of the box.
//! - At runtime, dynamically scans `<repo_root>/.agents/skills/*/SKILL.md` and
//!   `<work_root>/.agents/skills/*/SKILL.md` so any newly added review sub-skills
//!   or edits are automatically picked up without recompiling.

use serde::{Deserialize, Serialize};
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

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SkillSpec {
    pub name: String,
    pub description: String,
    pub category: String,
    pub source: String,
    pub path: Option<String>,
    pub references: Vec<String>,
    pub body: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SkillSummary {
    pub name: String,
    pub description: String,
    pub category: String,
    pub source: String,
    pub path: Option<String>,
    pub references: Vec<String>,
    pub body_bytes: usize,
}

impl From<&SkillSpec> for SkillSummary {
    fn from(s: &SkillSpec) -> Self {
        Self {
            name: s.name.clone(),
            description: s.description.clone(),
            category: s.category.clone(),
            source: s.source.clone(),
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
        description = body
            .lines()
            .find(|l| !l.trim().is_empty() && !l.trim().starts_with('#'))
            .unwrap_or("专精审查 Skill")
            .trim()
            .chars()
            .take(160)
            .collect();
    }

    let category = match name.as_str() {
        "ai-lib-qor-reviewer" => "QoR 审查与签核",
        "ai-lib-l-curator" => "L层治理与分轨",
        "ai-lib-ops-publisher" => "刷新与门户运维",
        "ai-lib-check-extender" => "规则与模板扩展",
        _ => "扩展审查子 Skill",
    }
    .to_string();

    SkillSpec {
        name,
        description,
        category,
        source: source.to_string(),
        path,
        references,
        body,
    }
}

/// Discover all available Skills (embedded core + live `.agents/skills/*/SKILL.md` overrides/extensions).
pub fn discover_skills(work_root: &Path) -> Vec<SkillSpec> {
    let mut by_name: BTreeMap<String, SkillSpec> = BTreeMap::new();

    for (name, raw) in EMBEDDED_CORE_SKILLS {
        let spec = parse_skill_markdown(
            name,
            raw,
            "builtin",
            Some(format!(".agents/skills/{name}/SKILL.md")),
            Vec::new(),
        );
        by_name.insert(spec.name.clone(), spec);
    }

    for base in candidate_repo_roots(work_root) {
        let skills_dir = base.join(".agents").join("skills");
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
                    let spec = parse_skill_markdown(
                        &folder_name,
                        &raw,
                        "workspace",
                        Some(skill_md.to_string_lossy().to_string()),
                        refs,
                    );
                    by_name.insert(spec.name.clone(), spec);
                }
            }
        }
    }

    // Order the 4 primary skills first, then any custom skills alphabetically
    let primary = [
        "ai-lib-qor-reviewer",
        "ai-lib-l-curator",
        "ai-lib-ops-publisher",
        "ai-lib-check-extender",
    ];
    let mut out = Vec::new();
    for p in primary {
        if let Some(s) = by_name.remove(p) {
            out.push(s);
        }
    }
    out.extend(by_name.into_values());
    out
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
    let mut scored: Vec<(usize, &SkillSpec)> = Vec::new();
    for s in all_skills {
        let mut score = 0usize;
        if q.contains(&s.name.to_lowercase()) {
            score += 10;
        }
        match s.name.as_str() {
            "ai-lib-qor-reviewer" => {
                for kw in [
                    "fail", "阻断", "无法判定", "inconclusive", "签核", "采纳", "放行", "差异",
                    "变了", "vendor", "反馈", "pvt", "corner", "pin", "macro", "lef", "liberty",
                    "formal", "对齐", "报告", "质量", "qor", "诊断",
                ] {
                    if q.contains(kw) {
                        score += 2;
                    }
                }
            }
            "ai-lib-l-curator" => {
                for kw in [
                    "排序", "顺序", "冲突", "order", "坏包", "排除", "分轨", "业务ip", "业务 ip",
                    "重影", "膨胀", "清理", "归档", "重建", "l1", "l2", "l3", "滞后", "混堆",
                ] {
                    if q.contains(kw) {
                        score += 3;
                    }
                }
            }
            "ai-lib-ops-publisher" => {
                for kw in [
                    "同步", "刷新", "批量", "门户", "portal", "打包", "离线", "磁盘", "缓存",
                    "cache", "发布", "运维", "catalog",
                ] {
                    if q.contains(kw) {
                        score += 3;
                    }
                }
            }
            "ai-lib-check-extender" => {
                for kw in [
                    "插件", "plugin", "脚本", "模板", "csh", "workflow", "扩展", "规则开发",
                    "豁免", "waiver", "新增检查",
                ] {
                    if q.contains(kw) {
                        score += 3;
                    }
                }
            }
            _ => {
                // Dynamic matching for any custom sub-skill added to `.agents/skills/`
                for tok in s.name.split(['-', '_']) {
                    if tok.len() >= 3 && q.contains(&tok.to_lowercase()) {
                        score += 3;
                    }
                }
                if !s.description.is_empty() {
                    for word in q.split_whitespace().filter(|w| w.chars().count() >= 2) {
                        if s.description.to_lowercase().contains(word) {
                            score += 1;
                        }
                    }
                }
            }
        }
        if score > 0 {
            scored.push((score, s));
        }
    }

    scored.sort_by(|a, b| b.0.cmp(&a.0));
    if scored.is_empty() {
        // Default to QoR reviewer when question is general
        if let Some(def) = all_skills.iter().find(|s| s.name == "ai-lib-qor-reviewer") {
            return vec![def.clone()];
        }
        return all_skills.iter().take(1).cloned().collect();
    }
    scored.into_iter().take(2).map(|(_, s)| s.clone()).collect()
}

/// Classify user intent into the 3-tier operation gate from `pd_lib_agent.md` & Word Figure 10.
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
    out.push_str("\n\n---\n## 当前 Web 浮窗上下文\n");
    out.push_str(&format!(
        "- 当前库范围：`{vendor} / {library}`{}\n",
        business_ip
            .filter(|s| !s.is_empty())
            .map(|ip| format!("（业务 IP：`{ip}`）"))
            .unwrap_or_default()
    ));
    out.push_str(&format!("- 当前操作门禁：**{}** — {}\n", gate.label, gate.policy));
    out.push_str("- 可用工具均受 16 KiB 截断与零 RAW 扫描守卫保护；如需其他专精流程，可调用 `list_skills` / `read_skill` 动态加载。\n");

    for s in activated_skills {
        out.push_str(&format!("\n\n---\n## 已激活专精 Skill：`{}`（{}）\n", s.name, s.category));
        // Bound each injected skill to ~4500 bytes so total prompt stays crisp for any LLM context window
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
