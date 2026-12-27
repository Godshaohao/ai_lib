use crate::app::AppState;
use crate::error::{Result, WorkbenchError};
use axum::Json;
use axum::extract::{Path as AxumPath, Query, State};
use axum::response::Html;
use minijinja::{AutoEscape, Environment};
use qor_agent::{
    AgentConfig, DecisionProposal, LlmClient, SkillSummary, agent_config_status,
    append_review_note, apply_proposal, build_offline_review_pack, classify_gate_level,
    discover_skills, discover_work_libraries, get_skill_by_name, latest_check_report_path,
    list_advisor_tools, list_review_notes, load_agent_config, load_pd_lib_agent_prompt,
    preview_proposal, read_session_turns, route_skills_for_query, save_agent_config,
    tool_library_status,
};
use qor_application::{
    CheckRunOptions, CompositionPlan, accept_revision, acceptance_status, auto_evolve_effective,
    load_composition_plan, load_deliveries, load_effective_history, preview_composition_plan,
    rebuild_catalog_async, refresh_index, run_effective_check, save_composition_plan,
};
use qor_reporting::{build_report_viewmodel, render_eda_script, render_offline_html};
use qor_sources::layout::library_folder;
use qor_versions::read_json_readonly;
use serde::Deserialize;
use serde_json::{Value, json};
use std::fs;
use std::sync::Arc;

const INDEX_HTML_TEMPLATE: &str = r#"<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="csrf-token" content="{{ csrf_token }}">
<title>AI LIB QoR Workbench · Rust (Axum 0.8)</title>
<style>
  :root {
    --bg: #f4f6f9; --surface: #ffffff; --ink: #111827; --muted: #6b7280;
    --border: #e5e7eb; --accent: #1d4ed8; --accent-soft: #eff6ff;
    --pass: #15803d; --pass-bg: #dcfce7;
    --fail: #b91c1c; --fail-bg: #fee2e2;
    --warn: #b45309; --warn-bg: #fef3c7;
  }
  * { box-sizing: border-box; }
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", sans-serif; margin: 0; background: var(--bg); color: var(--ink); font-size: 14px; line-height: 1.5; }
  header { background: #0f172a; color: #f8fafc; padding: 14px 24px; display: flex; align-items: center; justify-content: space-between; gap: 16px; border-bottom: 1px solid #1e293b; }
  header h1 { margin: 0; font-size: 17px; font-weight: 600; display: flex; align-items: center; gap: 10px; }
  .pill { display: inline-block; font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: 999px; background: #1e40af; color: #dbeafe; }
  .meta-line { font-size: 12px; color: #94a3b8; }
  .shell { display: grid; grid-template-columns: 330px 1fr; gap: 16px; max-width: 1480px; margin: 16px auto; padding: 0 16px 32px; align-items: start; }
  @media (max-width: 960px) { .shell { grid-template-columns: 1fr; } }
  .card { background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 16px; margin-bottom: 14px; box-shadow: 0 1px 2px rgba(15,23,42,.04); }
  .card h2 { margin: 0 0 10px 0; font-size: 14px; font-weight: 600; color: #1f2937; display: flex; align-items: center; justify-content: space-between; }
  .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(135px, 1fr)); gap: 10px; margin-bottom: 14px; }
  .kpi { background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px; }
  .kpi .v { font-size: 22px; font-weight: 700; color: #0f172a; }
  .kpi .l { font-size: 12px; color: var(--muted); }
  .lib-item { padding: 10px 12px; border: 1px solid var(--border); border-radius: 8px; margin-bottom: 8px; cursor: pointer; transition: all .12s; background: #fff; }
  .lib-item:hover { border-color: #93c5fd; background: var(--accent-soft); }
  .lib-item.active { border-color: var(--accent); background: var(--accent-soft); box-shadow: 0 0 0 1px var(--accent); }
  .lib-title { font-weight: 600; font-size: 13px; color: #0f172a; word-break: break-all; }
  .lib-sub { font-size: 11px; color: var(--muted); margin-top: 3px; display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
  .badge { display: inline-block; padding: 1px 7px; border-radius: 999px; font-size: 11px; font-weight: 600; }
  .b-PASS { background: var(--pass-bg); color: var(--pass); }
  .b-FAIL { background: var(--fail-bg); color: var(--fail); }
  .b-PARTIAL, .b-INCONCLUSIVE { background: var(--warn-bg); color: var(--warn); }
  .b-NEUTRAL { background: #f3f4f6; color: #4b5563; }
  .tabs { display: flex; gap: 6px; border-bottom: 1px solid var(--border); margin-bottom: 14px; flex-wrap: wrap; }
  .tab { background: none; border: none; border-bottom: 2px solid transparent; padding: 7px 12px; cursor: pointer; font-size: 13px; font-weight: 600; color: var(--muted); }
  .tab.active { color: var(--accent); border-bottom-color: var(--accent); }
  .btn { background: #fff; border: 1px solid #d1d5db; color: #1f2937; padding: 6px 12px; border-radius: 7px; cursor: pointer; font-size: 12px; font-weight: 600; }
  .btn:hover { background: #f9fafb; border-color: #9ca3af; }
  .btn-primary { background: var(--accent); border-color: var(--accent); color: #fff; }
  .btn-primary:hover { background: #1e40af; }
  .toolbar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; margin-bottom: 12px; }
  table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  th, td { text-align: left; padding: 7px 8px; border-bottom: 1px solid var(--border); vertical-align: top; word-break: break-word; }
  th { background: #f8fafc; font-weight: 600; color: #374151; }
  code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; background: #f1f5f9; padding: 1px 4px; border-radius: 4px; }
  pre { background: #0f172a; color: #e2e8f0; padding: 12px; border-radius: 8px; overflow: auto; font-size: 12px; max-height: 440px; white-space: pre-wrap; }
  .empty { color: var(--muted); font-size: 13px; padding: 18px 0; text-align: center; }
  .toast { position: fixed; right: 18px; bottom: 18px; background: #0f172a; color: #fff; padding: 10px 14px; border-radius: 8px; font-size: 12.5px; box-shadow: 0 6px 20px rgba(0,0,0,.22); display: none; z-index: 99; }
  .note-form { display: grid; gap: 8px; margin-bottom: 12px; }
  .note-form input, .note-form textarea { width: 100%; padding: 7px 9px; border: 1px solid #d1d5db; border-radius: 6px; font-family: inherit; font-size: 13px; }
</style>
</head>
<body>
<header>
  <div>
    <h1>AI LIB QoR Workbench <span class="pill">Rust · Axum 0.8</span> <span class="pill" style="background:#065f46;color:#d1fae5">零 RAW 扫描只读视图</span></h1>
    <div class="meta-line">Work Root: {{ work_root }}</div>
  </div>
  <div style="display:flex;gap:8px;align-items:center">
    <button class="btn" onclick="triggerCatalogRebuild()">重建 SQLite Catalog</button>
    <button class="btn" onclick="refreshAll()">刷新视图</button>
  </div>
</header>

<div class="shell">
  <aside>
    <div class="card">
      <h2>已归档库 ({{ library_count }})</h2>
      <div id="lib-list">
      {% for lib in libraries %}
        <div class="lib-item" data-vendor="{{ lib.vendor }}" data-library="{{ lib.library }}" onclick="selectLib('{{ lib.vendor }}','{{ lib.library }}', this)">
          <div class="lib-title">{{ lib.vendor }} / {{ lib.library }}</div>
          <div class="lib-sub">
            {% if lib.has_effective %}<span class="badge b-PASS">L2 Effective</span>{% else %}<span class="badge b-NEUTRAL">无 L2</span>{% endif %}
            {% if lib.has_index %}<span class="badge b-PASS">L3 Index</span>{% endif %}
            {% if lib.has_checks %}<span class="badge b-PARTIAL">有质检报告</span>{% endif %}
          </div>
        </div>
      {% else %}
        <div class="empty">当前 work 目录暂无已归档库</div>
      {% endfor %}
      </div>
    </div>

    <div class="card">
      <h2>后台作业队列 (JobManager)</h2>
      <div id="jobs-box" class="empty">加载中...</div>
    </div>

    <div class="card">
      <h2>无头 AI Advisor 状态</h2>
      <div id="agent-box" class="empty">加载中...</div>
    </div>
  </aside>

  <main>
    <div class="kpis" id="top-kpis">
      <div class="kpi"><div class="v">{{ library_count }}</div><div class="l">已归档库总数</div></div>
      <div class="kpi"><div class="v">{{ effective_count }}</div><div class="l">已生成 L2 有效版本</div></div>
      <div class="kpi"><div class="v">{{ checks_count }}</div><div class="l">已有质检报告</div></div>
      <div class="kpi"><div class="v" id="kpi-jobs">{{ job_count }}</div><div class="l">近期作业记录</div></div>
    </div>

    <div class="card" id="detail-card">
      <div class="empty" id="detail-placeholder">← 请在左侧点击任意库查看 L2/L3 状态、人工采纳指针、ReportViewModel 质检明细、EDA 脚本与审查备注</div>
      <div id="detail-content" style="display:none">
        <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap;margin-bottom:10px">
          <div>
            <h2 id="detail-title" style="font-size:17px;margin-bottom:4px"></h2>
            <div id="detail-meta" style="font-size:12.5px;color:var(--muted)"></div>
          </div>
          <div class="toolbar" style="margin:0">
            <button class="btn btn-primary" onclick="runLibraryCheck()">触发并行质检</button>
            <button class="btn" onclick="openOfflineHtml()">打开离线 HTML 报告</button>
            <button class="btn" onclick="loadEdaScript('pt_check')">PT 脚本</button>
            <button class="btn" onclick="loadEdaScript('innovus_check')">Innovus 脚本</button>
          </div>
        </div>

        <div class="tabs">
          <button class="tab active" onclick="switchTab('overview', this)">规则与差异明细</button>
          <button class="tab" onclick="switchTab('files', this)">文件与 PVT/RC 清单</button>
          <button class="tab" onclick="switchTab('notes', this)">工程师审查备注</button>
          <button class="tab" onclick="switchTab('offline-pack', this)">AI 离线审查包</button>
          <button class="tab" onclick="switchTab('script', this)">EDA 脚本预览</button>
        </div>

        <div id="tab-overview"></div>
        <div id="tab-files" style="display:none"></div>
        <div id="tab-notes" style="display:none"></div>
        <div id="tab-offline-pack" style="display:none"></div>
        <div id="tab-script" style="display:none"></div>
      </div>
    </div>
  </main>
</div>

<div class="toast" id="toast"></div>

<script>
const CSRF = document.querySelector('meta[name="csrf-token"]').content;
let CUR = null;

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.style.display = 'block';
  clearTimeout(window.__tt);
  window.__tt = setTimeout(() => el.style.display = 'none', 3200);
}
async function api(url, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  if (opts.method && opts.method !== 'GET') {
    headers['X-CSRF-Token'] = CSRF;
    if (!headers['Content-Type']) headers['Content-Type'] = 'application/json';
  }
  const r = await fetch(url, Object.assign({}, opts, { headers }));
  const text = await r.text();
  let data = null;
  try { data = JSON.parse(text); } catch { data = text; }
  if (!r.ok) throw new Error((data && data.error) || ('HTTP ' + r.status));
  return data;
}
function switchTab(name, btn) {
  for (const id of ['overview','files','notes','offline-pack','script']) {
    document.getElementById('tab-' + id).style.display = (id === name ? 'block' : 'none');
  }
  document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
  if (btn) btn.classList.add('active');
}
async function loadJobs() {
  try {
    const d = await api('/api/v1/jobs?limit=8');
    document.getElementById('kpi-jobs').textContent = d.count;
    const box = document.getElementById('jobs-box');
    if (!d.jobs.length) { box.innerHTML = '<div class="empty">暂无后台作业</div>'; return; }
    box.innerHTML = d.jobs.map(j => `
      <div style="padding:7px 0;border-bottom:1px solid var(--border);font-size:12px">
        <div style="display:flex;justify-content:space-between;gap:6px">
          <code>${esc(j.kind)}</code>
          <span class="badge ${j.status==='SUCCEEDED'?'b-PASS':j.status==='FAILED'?'b-FAIL':'b-PARTIAL'}">${esc(j.status)}</span>
        </div>
        <div style="color:var(--muted);margin-top:2px">${esc(j.scope_key)}</div>
      </div>`).join('');
  } catch (e) { document.getElementById('jobs-box').textContent = e.message; }
}
async function loadAgentStatus() {
  try {
    const s = await api('/api/v1/agent/status');
    document.getElementById('agent-box').innerHTML = `
      <div style="font-size:12px;display:grid;gap:4px">
        <div>在线对话：<b>${s.ready_for_online_chat ? '已就绪' : '离线模式（可用离线审查包）'}</b></div>
        <div>模型：<code>${esc(s.model)}</code></div>
        <div>API Key：${s.api_key_configured ? '<code>' + esc(s.api_key_hint) + '</code>' : '<span style="color:var(--muted)">未配置</span>'}</div>
      </div>`;
  } catch (e) { document.getElementById('agent-box').textContent = e.message; }
}
async function selectLib(vendor, library, el) {
  CUR = { vendor, library };
  document.querySelectorAll('.lib-item').forEach(i => i.classList.remove('active'));
  if (el) el.classList.add('active');
  document.getElementById('detail-placeholder').style.display = 'none';
  document.getElementById('detail-content').style.display = 'block';
  document.getElementById('detail-title').textContent = `${vendor} / ${library}`;
  document.getElementById('detail-meta').textContent = '加载中...';

  const [status, acc] = await Promise.all([
    api(`/api/v1/libraries/${encodeURIComponent(vendor)}/${encodeURIComponent(library)}/status`),
    api(`/api/v1/libraries/${encodeURIComponent(vendor)}/${encodeURIComponent(library)}/acceptance`).catch(() => ({}))
  ]);
  const rev = status.latest_effective_revision || '无';
  const accepted = acc.accepted_revision || '未人工采纳';
  const verdict = status.latest_check ? status.latest_check.verdict : '未检查';
  document.getElementById('detail-meta').innerHTML =
    `最新计算版本：<code>${esc(rev)}</code> ｜ 人工采纳版本：<code>${esc(accepted)}</code> ｜ 成员数：<b>${status.member_count ?? 0}</b> ｜ 最新结论：<span class="badge b-${esc(verdict)}">${esc(verdict)}</span>`;

  try {
    const vm = await api(`/api/v1/libraries/${encodeURIComponent(vendor)}/${encodeURIComponent(library)}/report`);
    renderReportTabs(vm);
  } catch (e) {
    document.getElementById('tab-overview').innerHTML = `<div class="empty">该库暂无已保存的质检报告（${esc(e.message)}），可点击右上角「触发并行质检」。</div>`;
    document.getElementById('tab-files').innerHTML = `<div class="empty">暂无文件清单</div>`;
  }
  await loadNotes(vendor, library);
  await loadOfflinePack(vendor, library);
}
function renderReportTabs(vm) {
  const checksRows = (vm.checks || []).map(c => `
    <tr>
      <td><code>${esc(c.check_id)}</code></td>
      <td><span class="badge b-${esc(c.result)}">${esc(c.result)}</span></td>
      <td>${esc(c.coverage)}</td>
      <td>${c.scope_count}</td>
      <td>${c.findings_count}</td>
      <td>${esc(c.detail)}</td>
    </tr>`).join('');
  const findingsRows = (vm.findings || []).slice(0, 80).map(f => `
    <tr>
      <td><code>${esc(f.check_id)}</code></td>
      <td>${esc(f.view)}</td>
      <td><code>${esc(f.object_name)}</code></td>
      <td><code>${esc(f.diff_type)}</code></td>
      <td>${esc(f.old_value)}</td>
      <td>${esc(f.new_value)}</td>
      <td>${esc(f.detail)}</td>
    </tr>`).join('');
  document.getElementById('tab-overview').innerHTML = `
    <div style="margin-bottom:10px;font-size:12.5px;color:var(--muted)">
      基线：<code>${esc(vm.baseline || '无基线')}</code> ｜ 文件总数：<b>${vm.total_files}</b>（完整 ${vm.parsed_complete} / 部分 ${vm.parsed_partial} / 失败 ${vm.parsed_failed}）｜ 规则：通过 ${vm.pass_checks} / 失败 ${vm.fail_checks} / 无法判定 ${vm.inconclusive_checks}
    </div>
    <table><thead><tr><th>规则 ID</th><th>结论</th><th>覆盖度</th><th>文件数</th><th>差异数</th><th>说明</th></tr></thead><tbody>${checksRows || '<tr><td colspan="6" class="empty">无规则记录</td></tr>'}</tbody></table>
    ${findingsRows ? `<h2 style="margin-top:16px">结构化差异明细 (${vm.findings.length})</h2><table><thead><tr><th>规则</th><th>视图</th><th>对象</th><th>类型</th><th>旧值</th><th>新值</th><th>说明</th></tr></thead><tbody>${findingsRows}</tbody></table>` : ''}`;

  const fileRows = (vm.files || []).slice(0, 200).map(f => `
    <tr>
      <td>${esc(f.view)}</td>
      <td><code>${esc(f.path)}</code></td>
      <td>${esc(f.version)}</td>
      <td>${esc(f.parse_status)}</td>
      <td>${esc(f.process)}</td>
      <td>${esc(f.voltage)}</td>
      <td>${esc(f.temperature)}</td>
      <td>${esc(f.rc)}</td>
    </tr>`).join('');
  document.getElementById('tab-files').innerHTML = `
    <table><thead><tr><th>视图</th><th>相对路径</th><th>交付版本</th><th>解析状态</th><th>Process</th><th>Voltage</th><th>Temp</th><th>RC</th></tr></thead><tbody>${fileRows || '<tr><td colspan="8" class="empty">无文件记录</td></tr>'}</tbody></table>`;
}
async function loadNotes(vendor, library) {
  const d = await api(`/api/v1/agent/review-notes/${encodeURIComponent(vendor)}/${encodeURIComponent(library)}`);
  const list = (d.notes || []).map(n => `
    <div style="padding:8px 10px;border:1px solid var(--border);border-radius:8px;margin-bottom:8px">
      <div style="font-size:12px;color:var(--muted)">[${esc(n.created_at)}] <b>${esc(n.author)}</b> · <code>${esc(n.category)}</code></div>
      <div style="font-weight:600;margin-top:2px">${esc(n.summary)}</div>
      <div style="font-size:12.5px;margin-top:2px">${esc(n.details)}</div>
    </div>`).join('');
  document.getElementById('tab-notes').innerHTML = `
    <form class="note-form" onsubmit="submitNote(event)">
      <input id="note-summary" placeholder="输入审查结论/豁免摘要（将持久化写入 log/review_notes.jsonl）" required>
      <textarea id="note-details" rows="2" placeholder="补充说明、Vendor 回复单号或签核依据..."></textarea>
      <div><button class="btn btn-primary" type="submit">保存审查备注 (CSRF 保护)</button></div>
    </form>
    ${list || '<div class="empty">暂无历史审查备注</div>'}`;
}
async function submitNote(ev) {
  ev.preventDefault();
  if (!CUR) return;
  const summary = document.getElementById('note-summary').value;
  const details = document.getElementById('note-details').value;
  try {
    await api(`/api/v1/agent/review-notes/${encodeURIComponent(CUR.vendor)}/${encodeURIComponent(CUR.library)}`, {
      method: 'POST',
      body: JSON.stringify({ author: 'engineer', category: 'review', summary, details })
    });
    toast('已写入 log/review_notes.jsonl');
    await loadNotes(CUR.vendor, CUR.library);
  } catch (e) { toast('保存失败: ' + e.message); }
}
async function loadOfflinePack(vendor, library) {
  try {
    const pack = await api('/api/v1/agent/offline-pack', {
      method: 'POST',
      body: JSON.stringify({ vendor, library })
    });
    document.getElementById('tab-offline-pack').innerHTML = `<pre>${esc(pack.prompt_markdown)}</pre>`;
  } catch (e) {
    document.getElementById('tab-offline-pack').innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}
async function loadEdaScript(tpl) {
  if (!CUR) return;
  switchTab('script', document.querySelectorAll('.tab')[4]);
  document.getElementById('tab-script').innerHTML = '<div class="empty">生成中...</div>';
  try {
    const d = await api(`/api/v1/libraries/${encodeURIComponent(CUR.vendor)}/${encodeURIComponent(CUR.library)}/script?template=${encodeURIComponent(tpl)}`);
    document.getElementById('tab-script').innerHTML = `<div style="margin-bottom:8px;font-size:12px;color:var(--muted)">模板：<code>${esc(d.template)}</code>（MiniJinja AutoEscape::None 原生输出）</div><pre>${esc(d.script)}</pre>`;
  } catch (e) {
    document.getElementById('tab-script').innerHTML = `<div class="empty">${esc(e.message)}</div>`;
  }
}
function openOfflineHtml() {
  if (!CUR) return;
  window.open(`/api/v1/libraries/${encodeURIComponent(CUR.vendor)}/${encodeURIComponent(CUR.library)}/report.html`, '_blank');
}
async function runLibraryCheck() {
  if (!CUR) return;
  try {
    const j = await api(`/api/v1/libraries/${encodeURIComponent(CUR.vendor)}/${encodeURIComponent(CUR.library)}/check`, { method: 'POST', body: '{}' });
    toast(`已提交并行质检作业 ${j.job_id}`);
    await loadJobs();
  } catch (e) { toast('提交失败: ' + e.message); }
}
async function triggerCatalogRebuild() {
  try {
    const r = await api('/api/v1/catalog/rebuild', { method: 'POST', body: '{}' });
    toast(`SQLite Catalog 重建完成 (${r.libraries ?? 0} 个库)`);
  } catch (e) { toast('重建失败: ' + e.message); }
}
function refreshAll() {
  loadJobs();
  loadAgentStatus();
  if (CUR) selectLib(CUR.vendor, CUR.library, document.querySelector('.lib-item.active'));
}
loadJobs();
loadAgentStatus();
const first = document.querySelector('.lib-item');
if (first) first.click();
</script>
</body>
</html>
"#;

pub async fn healthz() -> Json<Value> {
    Json(json!({
        "status": "ok",
        "engine": "rust",
        "layer": 7
    }))
}

pub async fn index_page(State(state): State<Arc<AppState>>) -> Result<Html<String>> {
    let work = state.work_root.clone();
    let jobs_mgr = Arc::clone(&state.jobs);
    let (libs, jobs) = tokio::task::spawn_blocking(move || {
        let libs = discover_work_libraries(&work).unwrap_or_default();
        let jobs = jobs_mgr.list_jobs(20).unwrap_or_default();
        (libs, jobs)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))?;

    let mut effective_count = 0usize;
    let mut checks_count = 0usize;
    let lib_rows: Vec<Value> = libs
        .into_iter()
        .map(|(v, l, folder)| {
            let has_effective = folder.join("latest_effective.json").exists();
            let has_index = folder.join("file_index.json").is_file();
            let has_checks = latest_check_report_path(&folder).is_some();
            if has_effective {
                effective_count += 1;
            }
            if has_checks {
                checks_count += 1;
            }
            json!({
                "vendor": v,
                "library": l,
                "has_effective": has_effective,
                "has_index": has_index,
                "has_checks": has_checks,
            })
        })
        .collect();

    let mut env = Environment::new();
    env.set_auto_escape_callback(|_| AutoEscape::Html);
    env.add_template("index.html", INDEX_HTML_TEMPLATE)
        .map_err(|e| WorkbenchError::Internal(e.to_string()))?;
    let tmpl = env
        .get_template("index.html")
        .map_err(|e| WorkbenchError::Internal(e.to_string()))?;
    let rendered = tmpl
        .render(json!({
            "csrf_token": state.security.csrf_token,
            "work_root": state.work_root.to_string_lossy(),
            "library_count": lib_rows.len(),
            "effective_count": effective_count,
            "checks_count": checks_count,
            "job_count": jobs.len(),
            "libraries": lib_rows,
        }))
        .map_err(|e| WorkbenchError::Internal(e.to_string()))?;
    Ok(Html(rendered))
}

pub async fn get_csrf_token(State(state): State<Arc<AppState>>) -> Json<Value> {
    Json(json!({
        "csrf_token": state.security.csrf_token
    }))
}

pub async fn list_libraries(State(state): State<Arc<AppState>>) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let libs = discover_work_libraries(&work)?;
        let items: Vec<Value> = libs
            .into_iter()
            .map(|(vendor, library, folder)| {
                json!({
                    "vendor": vendor,
                    "library": library,
                    "has_effective": folder.join("latest_effective.json").exists(),
                    "has_index": folder.join("file_index.json").is_file(),
                    "has_checks": latest_check_report_path(&folder).is_some(),
                })
            })
            .collect();
        Ok(json!({"count": items.len(), "libraries": items}))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn get_library_status(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || tool_library_status(&work, &vendor, &library))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn get_library_acceptance(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || {
        acceptance_status(&work, &vendor, &library, 20, None)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn get_library_latest_report(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let folder = library_folder(&work, &vendor, &library)?;
        let rpt_path = latest_check_report_path(&folder).ok_or_else(|| {
            WorkbenchError::NotFound(format!("no check report for {vendor}/{library}"))
        })?;
        let raw = fs::read_to_string(&rpt_path)?;
        let report: Value = serde_json::from_str(&raw)?;
        let accepted = acceptance_status(&work, &vendor, &library, 1, None)
            .ok()
            .and_then(|v| {
                v.get("accepted_revision")
                    .and_then(Value::as_str)
                    .map(ToString::to_string)
            });
        let vm = build_report_viewmodel(&report, accepted.as_deref());
        Ok(serde_json::to_value(vm)?)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn get_library_latest_report_html(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
) -> Result<Html<String>> {
    let work = state.work_root.clone();
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let folder = library_folder(&work, &vendor, &library)?;
        let rpt_path = latest_check_report_path(&folder).ok_or_else(|| {
            WorkbenchError::NotFound(format!("no check report for {vendor}/{library}"))
        })?;
        let raw = fs::read_to_string(&rpt_path)?;
        let report: Value = serde_json::from_str(&raw)?;
        let accepted = acceptance_status(&work, &vendor, &library, 1, None)
            .ok()
            .and_then(|v| {
                v.get("accepted_revision")
                    .and_then(Value::as_str)
                    .map(ToString::to_string)
            });
        let vm = build_report_viewmodel(&report, accepted.as_deref());
        Ok(render_offline_html(&vm)?)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

#[derive(Debug, Default, Deserialize)]
pub struct ScriptQuery {
    pub template: Option<String>,
    pub revision: Option<String>,
}

pub async fn get_library_script(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
    Query(q): Query<ScriptQuery>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let tpl = q.template.unwrap_or_else(|| "pt_check".to_string());
    let rev = q.revision;
    let val = tokio::task::spawn_blocking(move || -> Result<Value> {
        let script = render_eda_script(
            &work,
            &vendor,
            &library,
            rev.as_deref(),
            &tpl,
            "./qor_eda_out",
            None,
        )?;
        Ok(json!({
            "vendor": vendor,
            "library": library,
            "template": tpl,
            "script": script,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

#[derive(Debug, Default, Deserialize)]
pub struct RefreshEffectiveBody {
    pub business_ip: Option<String>,
}

pub async fn post_refresh_effective(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
    body: Option<Json<RefreshEffectiveBody>>,
) -> Result<Json<Value>> {
    let payload = body.map(|b| b.0).unwrap_or_default();
    let work = state.work_root.clone();
    let scope = format!("effective:{vendor}/{library}");
    let rec = state.jobs.submit_blocking("refresh_effective", &scope, move |_cancel| {
        auto_evolve_effective(&work, &vendor, &library, payload.business_ip.as_deref())
            .map_err(|e| e.to_string())
    })?;
    Ok(Json(serde_json::to_value(rec)?))
}

pub async fn get_composition_plan(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let value = tokio::task::spawn_blocking(move || -> Result<Value> {
        let plan = load_composition_plan(&work, &vendor, &library)?.unwrap_or_default();
        Ok(serde_json::to_value(plan)?)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(value))
}

#[derive(Debug, Deserialize)]
pub struct CompositionFilesQuery {
    pub version: String,
}

pub async fn get_composition_files(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
    Query(query): Query<CompositionFilesQuery>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let rows = tokio::task::spawn_blocking(move || -> Result<Value> {
        let folder = library_folder(&work, &vendor, &library)?;
        let deliveries = load_deliveries(&folder, &vendor, &library)?;
        let delivery = deliveries.get(&query.version)
            .ok_or_else(|| WorkbenchError::BadRequest("未知交付版本".into()))?;
        let mut files = Vec::new();
        if let Some(views) = delivery["views"].as_object() {
            for (view, paths) in views {
                for path in paths.as_array().into_iter().flatten().filter_map(Value::as_str) {
                    files.push(json!({"view": view, "path": path}));
                }
            }
        }
        Ok(json!({"version": query.version, "files": files}))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(rows))
}

#[derive(Debug, Default, Deserialize)]
pub struct CompositionMembersQuery {
    pub business_ip: Option<String>,
}

pub async fn get_composition_members(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
    Query(query): Query<CompositionMembersQuery>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let rows = tokio::task::spawn_blocking(move || -> Result<Value> {
        let folder = library_folder(&work, &vendor, &library)?;
        let history = load_effective_history(&folder, &library, query.business_ip.as_deref())?;
        let mut members = Vec::new();
        if let Some((_, _, last)) = history.last()
            && let Some(views) = last["views"].as_object()
        {
            for (view, versions) in views {
                for (version, paths) in versions.as_object().into_iter().flatten() {
                    for path in paths.as_array().into_iter().flatten().filter_map(Value::as_str) {
                        members.push(json!({"view": view, "path": path, "version": version}));
                    }
                }
            }
        }
        Ok(json!({"members": members, "revision": history.last().map(|(_, _, d)| &d["revision"])}))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(rows))
}

#[derive(Debug, Default, Deserialize)]
pub struct CompositionActionQuery {
    #[serde(default, alias = "ip")]
    pub business_ip: Option<String>,
    #[serde(default)]
    pub recompute: Option<String>,
    #[serde(default)]
    pub run_check: Option<String>,
}

fn parse_bool_flag(raw: Option<&str>, default: bool) -> bool {
    match raw.map(|s| s.trim().to_ascii_lowercase()).as_deref() {
        Some("1" | "true" | "yes" | "on") => true,
        Some("0" | "false" | "no" | "off") => false,
        _ => default,
    }
}

pub async fn post_composition_preview(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
    Query(query): Query<CompositionActionQuery>,
    Json(plan): Json<CompositionPlan>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let ip = query
        .business_ip
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());
    let val = tokio::task::spawn_blocking(move || {
        preview_composition_plan(&work, &vendor, &library, ip.as_deref(), &plan)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))?
    .map_err(|e| match e {
        qor_application::AppError::Invalid(message) => WorkbenchError::BadRequest(message),
        other => WorkbenchError::Application(other),
    })?;
    Ok(Json(val))
}

pub async fn put_composition_plan(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
    Query(query): Query<CompositionActionQuery>,
    Json(plan): Json<CompositionPlan>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let do_recompute = parse_bool_flag(query.recompute.as_deref(), true);
    let do_check = parse_bool_flag(query.run_check.as_deref(), false);
    let active_ip = query
        .business_ip
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty());

    let out = tokio::task::spawn_blocking(move || -> std::result::Result<Value, qor_application::AppError> {
        save_composition_plan(&work, &vendor, &library, &plan)?;
        if !do_recompute {
            return Ok(json!({"saved": true, "recomputed": false, "refresh_required": true}));
        }
        let evolved_main = auto_evolve_effective(&work, &vendor, &library, None)?;
        let mut tracks_evolved = serde_json::Map::new();
        if let Ok(folder) = library_folder(&work, &vendor, &library) {
            let ip_p = folder.join("ip_partition.json");
            if ip_p.is_file() {
                if let Ok(doc) = read_json_readonly(&ip_p, None) {
                    if let Some(tmap) = doc.get("tracks").and_then(Value::as_object) {
                        for track_ip in tmap.keys() {
                            let ev = auto_evolve_effective(&work, &vendor, &library, Some(track_ip))
                                .unwrap_or_else(|e| json!({"published": false, "error": e.to_string()}));
                            tracks_evolved.insert(track_ip.clone(), ev);
                        }
                    }
                }
            }
        }
        let idx_res = refresh_index(&work, &vendor, &library, false).ok();
        let check_res = if do_check {
            run_effective_check(&CheckRunOptions {
                work: work.clone(),
                vendor: vendor.clone(),
                library: library.clone(),
                revision: None,
                baseline: None,
                business_ip: active_ip.clone(),
                plugins: Vec::new(),
                external_plugins: Vec::new(),
                max_workers: qor_application::default_compute_workers(),
                allow_pg: true,
            })
            .ok()
        } else {
            None
        };
        Ok(json!({
            "saved": true,
            "recomputed": true,
            "refresh_required": false,
            "evolved": evolved_main,
            "tracks_evolved": Value::Object(tracks_evolved),
            "indexed": idx_res.is_some(),
            "check": check_res,
        }))
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))?
    .map_err(|e| match e {
        qor_application::AppError::Invalid(message) => WorkbenchError::BadRequest(message),
        other => WorkbenchError::Application(other),
    })?;
    Ok(Json(out))
}

#[derive(Debug, Default, Deserialize)]
pub struct RefreshIndexBody {
    #[serde(default)]
    pub force: bool,
}

pub async fn post_refresh_index(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
    body: Option<Json<RefreshIndexBody>>,
) -> Result<Json<Value>> {
    let force = body.map(|b| b.0.force).unwrap_or(false);
    let work = state.work_root.clone();
    let scope = format!("index:{vendor}/{library}");
    let rec = state.jobs.submit_blocking("refresh_index", &scope, move |_cancel| {
        refresh_index(&work, &vendor, &library, force).map_err(|e| e.to_string())
    })?;
    Ok(Json(serde_json::to_value(rec)?))
}

#[derive(Debug, Default, Deserialize)]
pub struct RunCheckBody {
    pub revision: Option<String>,
    pub baseline: Option<String>,
    pub business_ip: Option<String>,
    #[serde(default)]
    pub plugins: Vec<String>,
    pub workers: Option<usize>,
    pub allow_pg: Option<bool>,
}

pub async fn post_run_check(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
    body: Option<Json<RunCheckBody>>,
) -> Result<Json<Value>> {
    let payload = body.map(|b| b.0).unwrap_or_default();
    let work = state.work_root.clone();
    let scope = format!("check:{vendor}/{library}");
    let rec = state.jobs.submit_blocking("run_check", &scope, move |_cancel| {
        run_effective_check(&CheckRunOptions {
            work,
            vendor,
            library,
            revision: payload.revision,
            baseline: payload.baseline,
            business_ip: payload.business_ip,
            plugins: payload.plugins,
            external_plugins: Vec::new(),
            max_workers: payload
                .workers
                .unwrap_or_else(qor_application::default_compute_workers),
            allow_pg: payload.allow_pg.unwrap_or(true),
        })
        .map_err(|e| e.to_string())
    })?;
    Ok(Json(serde_json::to_value(rec)?))
}

#[derive(Debug, Deserialize)]
pub struct AcceptRevisionBody {
    pub revision: String,
    #[serde(default = "default_actor")]
    pub actor: String,
    pub reason: String,
    pub business_ip: Option<String>,
}

fn default_actor() -> String {
    "local".to_string()
}

pub async fn post_accept_revision(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
    Json(body): Json<AcceptRevisionBody>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let res = tokio::task::spawn_blocking(move || {
        accept_revision(
            &work,
            &vendor,
            &library,
            &body.revision,
            &body.actor,
            &body.reason,
            body.business_ip.as_deref(),
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(res))
}

pub async fn post_catalog_rebuild(State(state): State<Arc<AppState>>) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let res = rebuild_catalog_async(&work).await?;
    Ok(Json(res))
}

#[derive(Debug, Default, Deserialize)]
pub struct JobsQuery {
    pub limit: Option<usize>,
}

pub async fn list_jobs(
    State(state): State<Arc<AppState>>,
    Query(q): Query<JobsQuery>,
) -> Result<Json<Value>> {
    let jobs_mgr = Arc::clone(&state.jobs);
    let limit = q.limit.unwrap_or(50);
    let items = tokio::task::spawn_blocking(move || jobs_mgr.list_jobs(limit))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(json!({"count": items.len(), "jobs": items})))
}

pub async fn get_job(
    State(state): State<Arc<AppState>>,
    AxumPath(job_id): AxumPath<String>,
) -> Result<Json<Value>> {
    let jobs_mgr = Arc::clone(&state.jobs);
    let item = tokio::task::spawn_blocking(move || jobs_mgr.get_job(&job_id))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??
        .ok_or_else(|| WorkbenchError::NotFound("job not found".to_string()))?;
    Ok(Json(serde_json::to_value(item)?))
}

pub async fn post_cancel_job(
    State(state): State<Arc<AppState>>,
    AxumPath(job_id): AxumPath<String>,
) -> Result<Json<Value>> {
    let jobs_mgr = Arc::clone(&state.jobs);
    let item = tokio::task::spawn_blocking(move || jobs_mgr.cancel_job(&job_id))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(serde_json::to_value(item)?))
}

// --- Agent endpoints (delegating cleanly to headless Layer 6 `qor-agent`) ---

pub async fn get_agent_status(State(state): State<Arc<AppState>>) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let st = tokio::task::spawn_blocking(move || agent_config_status(&work))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(serde_json::to_value(st)?))
}

pub async fn get_agent_tools() -> Json<Value> {
    let tools = list_advisor_tools();
    Json(json!({"count": tools.len(), "tools": tools}))
}

#[derive(Debug, Deserialize)]
pub struct OfflinePackBody {
    pub vendor: String,
    pub library: String,
}

pub async fn post_agent_offline_pack(
    State(state): State<Arc<AppState>>,
    Json(body): Json<OfflinePackBody>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let pack = tokio::task::spawn_blocking(move || {
        build_offline_review_pack(&work, &body.vendor, &body.library)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(serde_json::to_value(pack)?))
}

pub async fn get_review_notes(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let notes = tokio::task::spawn_blocking(move || list_review_notes(&work, &vendor, &library, 50))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(json!({"count": notes.len(), "notes": notes})))
}

#[derive(Debug, Deserialize)]
pub struct CreateReviewNoteBody {
    #[serde(default)]
    pub author: String,
    pub revision_id: Option<String>,
    #[serde(default)]
    pub category: String,
    pub summary: String,
    #[serde(default)]
    pub details: String,
    #[serde(default)]
    pub tags: Vec<String>,
}

pub async fn post_review_note(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
    Json(body): Json<CreateReviewNoteBody>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let note = tokio::task::spawn_blocking(move || {
        append_review_note(
            &work,
            &vendor,
            &library,
            &body.author,
            body.revision_id.as_deref(),
            &body.category,
            &body.summary,
            &body.details,
            body.tags,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(serde_json::to_value(note)?))
}

pub async fn post_proposal_preview(
    State(state): State<Arc<AppState>>,
    Json(proposal): Json<DecisionProposal>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let prev = tokio::task::spawn_blocking(move || preview_proposal(&work, &proposal))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(serde_json::to_value(prev)?))
}

#[derive(Debug, Deserialize)]
pub struct ApplyProposalBody {
    pub proposal: DecisionProposal,
    pub approved_by: String,
}

pub async fn post_proposal_apply(
    State(state): State<Arc<AppState>>,
    Json(body): Json<ApplyProposalBody>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let applied = tokio::task::spawn_blocking(move || {
        apply_proposal(&work, &body.proposal, &body.approved_by)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(serde_json::to_value(applied)?))
}

#[derive(Debug, Deserialize)]
pub struct UpdateAgentConfigBody {
    pub enabled: Option<bool>,
    pub base_url: Option<String>,
    pub api_key: Option<String>,
    #[serde(default)]
    pub clear_api_key: bool,
    pub model: Option<String>,
    pub ca_cert_pem: Option<String>,
    pub timeout_secs: Option<u64>,
    pub max_tool_rounds: Option<usize>,
    pub session_retention: Option<usize>,
}

/// Update `work/agent_config.json` with strict `0o600` permissions; preserves existing API key
/// when `api_key` is omitted/blank unless `clear_api_key` is true.
pub async fn post_agent_config(
    State(state): State<Arc<AppState>>,
    Json(body): Json<UpdateAgentConfigBody>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let status = tokio::task::spawn_blocking(move || -> Result<Value> {
        let mut cfg: AgentConfig = load_agent_config(&work).unwrap_or_default();
        if let Some(en) = body.enabled {
            cfg.enabled = en;
        }
        if let Some(url) = body.base_url {
            cfg.base_url = url.trim().to_string();
        }
        if body.clear_api_key {
            cfg.api_key.clear();
        } else if let Some(key) = body.api_key {
            let trimmed = key.trim();
            if !trimmed.is_empty() {
                cfg.api_key = trimmed.to_string();
            }
        }
        if let Some(m) = body.model {
            let trimmed = m.trim();
            if !trimmed.is_empty() {
                cfg.model = trimmed.to_string();
            }
        }
        if let Some(ca) = body.ca_cert_pem {
            let trimmed = ca.trim();
            cfg.ca_cert_pem = if trimmed.is_empty() {
                None
            } else {
                Some(trimmed.to_string())
            };
        }
        if let Some(t) = body.timeout_secs {
            cfg.timeout_secs = t;
        }
        if let Some(r) = body.max_tool_rounds {
            cfg.max_tool_rounds = r;
        }
        if let Some(ret) = body.session_retention {
            cfg.session_retention = ret.clamp(1, 200);
        }
        save_agent_config(&work, &cfg)?;
        let st = agent_config_status(&work)?;
        Ok(serde_json::to_value(st)?)
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(status))
}

#[derive(Debug, Deserialize)]
pub struct AgentChatBody {
    pub vendor: String,
    pub library: String,
    #[serde(default)]
    pub business_ip: Option<String>,
    pub message: String,
    #[serde(default)]
    pub skills: Vec<String>,
}

/// List `pd_lib_agent` persona, unified single-source Skills (8 CLI + 12 OpenCode + 6 Web Domains),
/// sync status, and ready-to-paste CLI/MCP config.
pub async fn get_agent_skills(State(state): State<Arc<AppState>>) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || -> Value {
        let (_, persona_source) = load_pd_lib_agent_prompt(&work);
        let skills: Vec<SkillSummary> = discover_skills(&work)
            .iter()
            .map(SkillSummary::from)
            .collect();
        let sync = qor_agent::skill_sync_report(&work);
        let domains = qor_agent::web_skill_domains(&work);
        let exe = std::env::current_exe()
            .map(|p| p.to_string_lossy().to_string())
            .unwrap_or_else(|_| "ai-lib-qor-rs".to_string());
        let mcp_config = json!({
            "mcpServers": {
                "ai-lib-qor": {
                    "command": exe,
                    "args": ["mcp", "--work", work.to_string_lossy()],
                    "transport": "stdio"
                }
            }
        });
        json!({
            "agent": "pd_lib_agent",
            "persona_source": persona_source,
            "count": skills.len(),
            "sync": sync,
            "domains": domains,
            "mcp_config": mcp_config,
            "skills": skills,
        })
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))?;
    Ok(Json(val))
}

pub async fn get_agent_skill_detail(
    State(state): State<Arc<AppState>>,
    AxumPath(name): AxumPath<String>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let spec = tokio::task::spawn_blocking(move || get_skill_by_name(&work, &name))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))?
        .ok_or_else(|| WorkbenchError::NotFound("skill not found".to_string()))?;
    Ok(Json(serde_json::to_value(spec)?))
}

/// Interactive online/offline `pd_lib_agent` chat (independent of `JobManager`).
pub async fn post_agent_chat(
    State(state): State<Arc<AppState>>,
    Json(body): Json<AgentChatBody>,
) -> Result<Json<Value>> {
    if body.message.trim().is_empty() {
        return Err(WorkbenchError::BadRequest("问题内容不能为空".to_string()));
    }
    let work = state.work_root.clone();
    let (cfg, activated_names, gate) = tokio::task::spawn_blocking({
        let w = work.clone();
        let msg = body.message.clone();
        let req_skills = body.skills.clone();
        move || -> Result<_> {
            let cfg = load_agent_config(&w)?;
            let all = discover_skills(&w);
            let routed = route_skills_for_query(&msg, &all, &req_skills);
            let names: Vec<String> = routed.into_iter().map(|s| s.name).collect();
            let gate = classify_gate_level(&msg);
            Ok((cfg, names, gate))
        }
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;

    // Graceful air-gapped fallback when LLM is disabled or API key/base_url is not configured
    if !cfg.enabled || cfg.base_url.trim().is_empty() || cfg.api_key.trim().is_empty() {
        let vendor = body.vendor.clone();
        let library = body.library.clone();
        let pack = tokio::task::spawn_blocking(move || {
            build_offline_review_pack(&work, &vendor, &library)
        })
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
        return Ok(Json(json!({
            "agent": "pd_lib_agent",
            "mode": "offline_fallback",
            "activated_skills": activated_names,
            "gate": gate,
            "reply": format!(
                "[pd_lib_agent · {} | 已路由 Skill: {}]\n\n当前未启用在线 LLM（点击浮窗右上角「⚙ LLM 配置」填入内网 Base URL / Model / API Key 即可开启多轮工具对话），已自动生成零联网离线快诊包：\n\n{}",
                gate.label,
                activated_names.join(", "),
                pack.prompt_markdown
            ),
            "rounds_used": 0,
            "tool_trace": [],
        })));
    }

    let client = LlmClient::from_config(cfg)?;
    let resp = client
        .chat_with_skills(
            &work,
            &body.vendor,
            &body.library,
            body.business_ip.as_deref(),
            &body.message,
            &body.skills,
        )
        .await?;
    Ok(Json(json!({
        "agent": resp.agent,
        "mode": "online_llm",
        "activated_skills": resp.activated_skills,
        "gate": resp.gate,
        "reply": resp.reply,
        "rounds_used": resp.rounds_used,
        "tool_trace": resp.tool_trace,
    })))
}

pub async fn get_agent_sessions(
    State(state): State<Arc<AppState>>,
    AxumPath((vendor, library)): AxumPath<(String, String)>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let turns = tokio::task::spawn_blocking(move || read_session_turns(&work, &vendor, &library))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(json!({"count": turns.len(), "turns": turns})))
}

// =========================================================================
// Dual-Source Knowledge Base & Data Center (`/path/knowledge` + `/api/v1/knowledge/*`)
// =========================================================================

pub async fn knowledge_base_page(
    State(state): State<Arc<AppState>>,
    Query(params): Query<std::collections::BTreeMap<String, String>>,
) -> Result<Html<String>> {
    let work = state.work_root.clone();
    let csrf = state.security.csrf_token.clone();
    let templates = Arc::clone(&state.templates);
    let html = tokio::task::spawn_blocking(move || -> Result<String> {
        let vendor = params.get("vendor").cloned().unwrap_or_default();
        let library = params.get("library").cloned().unwrap_or_default();
        let mut ctx = crate::ssr_views::common_context(&work, &csrf, &vendor, &library)?;
        let kb_status = qor_agent::knowledge_status(&work)
            .unwrap_or_else(|e| json!({"ok": false, "error": e.to_string()}));
        let skill_sync = qor_agent::skill_sync_report(&work);
        let domains = qor_agent::web_skill_domains(&work);
        ctx.insert("vendor".into(), json!(vendor));
        ctx.insert("library".into(), json!(library));
        ctx.insert("kb_status".into(), kb_status);
        ctx.insert("skill_sync".into(), skill_sync);
        ctx.insert("web_skill_domains".into(), Value::Array(domains));
        templates.render(
            "path_knowledge.html",
            crate::template_engine::RequestContext {
                endpoint: "knowledge_base_page".to_string(),
                args: params,
            },
            ctx,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Html(html))
}

pub async fn api_knowledge_status_get(State(state): State<Arc<AppState>>) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || qor_agent::knowledge_status(&work))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_knowledge_index_post(State(state): State<Arc<AppState>>) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || qor_agent::rebuild_knowledge_index(&work))
        .await
        .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_knowledge_docs_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<std::collections::BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let vendor = params.get("vendor").filter(|s| !s.trim().is_empty()).cloned();
    let library = params.get("library").filter(|s| !s.trim().is_empty()).cloned();
    let category = params.get("category").filter(|s| !s.trim().is_empty()).cloned();
    let q = params.get("q").filter(|s| !s.trim().is_empty()).cloned();
    let limit = params
        .get("limit")
        .and_then(|s| s.parse().ok())
        .unwrap_or(100);
    let val = tokio::task::spawn_blocking(move || {
        qor_agent::list_knowledge_docs(
            &work,
            vendor.as_deref(),
            library.as_deref(),
            category.as_deref(),
            q.as_deref(),
            limit,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

pub async fn api_knowledge_search_get(
    State(state): State<Arc<AppState>>,
    Query(params): Query<std::collections::BTreeMap<String, String>>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let q = params
        .get("q")
        .or_else(|| params.get("query"))
        .cloned()
        .unwrap_or_default();
    let vendor = params.get("vendor").filter(|s| !s.trim().is_empty()).cloned();
    let library = params.get("library").filter(|s| !s.trim().is_empty()).cloned();
    let category = params.get("category").filter(|s| !s.trim().is_empty()).cloned();
    let limit = params
        .get("limit")
        .and_then(|s| s.parse().ok())
        .unwrap_or(20);
    let val = tokio::task::spawn_blocking(move || {
        qor_agent::search_knowledge_docs(
            &work,
            &q,
            vendor.as_deref(),
            library.as_deref(),
            category.as_deref(),
            limit,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

#[derive(Debug, Default, Deserialize)]
pub struct KnowledgeIngestBody {
    pub title: String,
    #[serde(default)]
    pub category: String,
    #[serde(default)]
    pub vendor: Option<String>,
    #[serde(default)]
    pub library: Option<String>,
    #[serde(default)]
    pub filename: Option<String>,
    pub content: String,
}

pub async fn api_knowledge_ingest_post(
    State(state): State<Arc<AppState>>,
    Json(body): Json<KnowledgeIngestBody>,
) -> Result<Json<Value>> {
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || {
        qor_agent::ingest_knowledge_doc(
            &work,
            &body.title,
            &body.category,
            body.vendor.as_deref(),
            body.library.as_deref(),
            body.filename.as_deref(),
            &body.content,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}

#[derive(Debug, Default, Deserialize)]
pub struct KnowledgeQaBody {
    pub vendor: String,
    pub library: String,
    #[serde(default, alias = "ip")]
    pub business_ip: Option<String>,
    #[serde(alias = "question")]
    pub query: String,
}

pub async fn api_knowledge_qa_post(
    State(state): State<Arc<AppState>>,
    Json(body): Json<KnowledgeQaBody>,
) -> Result<Json<Value>> {
    if body.vendor.trim().is_empty() || body.library.trim().is_empty() || body.query.trim().is_empty() {
        return Err(WorkbenchError::BadRequest(
            "vendor、library 与 query 均为必填项".to_string(),
        ));
    }
    let work = state.work_root.clone();
    let val = tokio::task::spawn_blocking(move || {
        qor_agent::dual_source_lib_qa(
            &work,
            &body.vendor,
            &body.library,
            body.business_ip.as_deref(),
            &body.query,
        )
    })
    .await
    .map_err(|e| WorkbenchError::Internal(e.to_string()))??;
    Ok(Json(val))
}
