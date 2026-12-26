//! Offline self-contained HTML QoR report renderer powered by `minijinja 2` (`AutoEscape::Html`).

use std::path::Path;

use minijinja::{AutoEscape, Environment};
use qor_versions::write_bytes_atomic;

use crate::error::Result;
use crate::viewmodel::ReportViewModel;

const OFFLINE_REPORT_TEMPLATE: &str = r#"<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AI LIB QoR · {{ vendor }}/{{ library }} {{ revision }}</title>
<style>
  :root { --bg:#f7f8fa; --card:#fff; --ink:#1f2937; --muted:#6b7280; --ok:#15803d; --warn:#b45309; --fail:#b91c1c; --bd:#e5e7eb; }
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background:var(--bg); color:var(--ink); margin:0; padding:24px; line-height:1.5; }
  .wrap { max-width:1280px; margin:0 auto; }
  .card { background:var(--card); border:1px solid var(--bd); border-radius:10px; padding:18px 20px; margin-bottom:16px; }
  h1 { margin:0 0 8px 0; font-size:20px; }
  h2 { margin:0 0 12px 0; font-size:15px; border-bottom:1px solid var(--bd); padding-bottom:6px; }
  .meta { color:var(--muted); font-size:13px; }
  .badge { display:inline-block; padding:2px 10px; border-radius:999px; font-weight:600; font-size:12px; color:#fff; }
  .badge-PASS { background:var(--ok); }
  .badge-FAIL { background:var(--fail); }
  .badge-PARTIAL, .badge-INCONCLUSIVE { background:var(--warn); }
  .kpis { display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:10px; margin-top:12px; }
  .kpi { background:#f9fafb; border:1px solid var(--bd); border-radius:8px; padding:10px 12px; }
  .kpi .v { font-size:20px; font-weight:700; }
  .kpi .l { font-size:12px; color:var(--muted); }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th, td { text-align:left; padding:7px 10px; border-bottom:1px solid var(--bd); vertical-align:top; word-break:break-word; }
  th { background:#f3f4f6; font-weight:600; }
  code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size:12px; }
</style>
</head>
<body>
<div class="wrap">
  <div class="card">
    <h1>{{ vendor }} / {{ library }}{% if business_ip %} :: {{ business_ip }}{% endif %} · {{ revision }}
      <span class="badge badge-{{ verdict }}">{{ verdict }}</span>
    </h1>
    <div class="meta">
      基线：{{ baseline or '无基线' }} ｜ 已采纳版本：{{ accepted_revision or '未采纳' }} ｜ 检查时间：{{ run_at }} ｜ 运行态：{{ state }}
    </div>
    <div class="kpis">
      <div class="kpi"><div class="v">{{ total_files }}</div><div class="l">总文件数</div></div>
      <div class="kpi"><div class="v">{{ parsed_complete }}</div><div class="l">完整解析</div></div>
      <div class="kpi"><div class="v">{{ parsed_partial }}</div><div class="l">部分解析</div></div>
      <div class="kpi"><div class="v">{{ pass_checks }}</div><div class="l">规则通过</div></div>
      <div class="kpi"><div class="v">{{ fail_checks }}</div><div class="l">规则失败</div></div>
      <div class="kpi"><div class="v">{{ inconclusive_checks }}</div><div class="l">无法判定</div></div>
    </div>
  </div>

  <div class="card">
    <h2>规则检查汇总 ({{ checks | length }})</h2>
    <table>
      <thead><tr><th>规则 ID</th><th>结论</th><th>覆盖度</th><th>文件数</th><th>差异项</th><th>说明</th></tr></thead>
      <tbody>
      {% for c in checks %}
        <tr>
          <td><code>{{ c.check_id }}</code></td>
          <td><span class="badge badge-{{ c.result }}">{{ c.result }}</span></td>
          <td>{{ c.coverage }}</td>
          <td>{{ c.scope_count }}</td>
          <td>{{ c.findings_count }}</td>
          <td>{{ c.detail }}</td>
        </tr>
      {% endfor %}
      </tbody>
    </table>
  </div>

  {% if findings %}
  <div class="card">
    <h2>差异与异常明细 ({{ findings | length }})</h2>
    <table>
      <thead><tr><th>规则</th><th>视图</th><th>对象</th><th>类型</th><th>旧值</th><th>新值</th><th>说明</th></tr></thead>
      <tbody>
      {% for f in findings %}
        <tr>
          <td><code>{{ f.check_id }}</code></td>
          <td>{{ f.view }}</td>
          <td><code>{{ f.object_name }}</code></td>
          <td><code>{{ f.diff_type }}</code></td>
          <td>{{ f.old_value }}</td>
          <td>{{ f.new_value }}</td>
          <td>{{ f.detail }}</td>
        </tr>
      {% endfor %}
      </tbody>
    </table>
  </div>
  {% endif %}

  <div class="card">
    <h2>文件与 PVT / RC 清单 ({{ files | length }})</h2>
    <table>
      <thead><tr><th>视图</th><th>相对路径</th><th>交付版本</th><th>解析状态</th><th>Process</th><th>Voltage</th><th>Temp</th><th>RC</th></tr></thead>
      <tbody>
      {% for f in files %}
        <tr>
          <td>{{ f.view }}</td>
          <td><code>{{ f.path }}</code></td>
          <td>{{ f.version }}</td>
          <td>{{ f.parse_status }}</td>
          <td>{{ f.process }}</td>
          <td>{{ f.voltage }}</td>
          <td>{{ f.temperature }}</td>
          <td>{{ f.rc }}</td>
        </tr>
      {% endfor %}
      </tbody>
    </table>
  </div>
</div>
</body>
</html>
"#;

pub fn render_offline_html(vm: &ReportViewModel) -> Result<String> {
    let mut env = Environment::new();
    env.set_auto_escape_callback(|_| AutoEscape::Html);
    env.add_template("offline_report.html", OFFLINE_REPORT_TEMPLATE)?;
    let tmpl = env.get_template("offline_report.html")?;
    Ok(tmpl.render(vm)?)
}

pub fn write_offline_html_atomic(vm: &ReportViewModel, output_path: &Path) -> Result<()> {
    let html = render_offline_html(vm)?;
    write_bytes_atomic(output_path, html.as_bytes(), false, None)?;
    Ok(())
}
