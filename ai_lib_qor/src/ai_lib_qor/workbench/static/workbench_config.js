/* ============================================================================
 * Shared Config Policy Helpers, Workspace 3-Tab Config Center & Split Library Drawer
 * ============================================================================ */
(function() {
  var CAT_ORDER = ['MANIFEST', 'FACTS', 'DIFF'];
  var CAT_META = {
    MANIFEST: { label: '文件清单检查', desc: '免解析，仅核验文件清单与命名规范' },
    FACTS: { label: '内容解析检查', desc: '基于已解析的 LEF / Liberty / 网表接口信息' },
    DIFF: { label: '跨版本对比', desc: '基于对比基线与文件解析明细核查对象变化' }
  };

  function esc(s) {
    return window.AiLib && window.AiLib.escHtml
      ? window.AiLib.escHtml(s)
      : String(s == null ? '' : s)
          .replace(/&/g, '&amp;')
          .replace(/</g, '&lt;')
          .replace(/>/g, '&gt;')
          .replace(/"/g, '&quot;')
          .replace(/'/g, '&#39;');
  }

  function parseTokens(text) {
    return String(text || '').split(/[\r\n,，;]+/).map(function(s) { return s.trim(); }).filter(Boolean);
  }

  function deepClone(obj) {
    return JSON.parse(JSON.stringify(obj == null ? null : obj));
  }

  function deepEqual(a, b) {
    return JSON.stringify(a == null ? null : a) === JSON.stringify(b == null ? null : b);
  }

  function sourceBadge(src, ipType) {
    if (src === 'library') return '<span class="tag tag-accent tag-sm">本库自定义</span>';
    if (src === 'ip_type') return '<span class="tag tag-updated tag-sm">使用 ' + esc(ipType || 'IP 类型') + ' 模板</span>';
    if (src === 'workspace') return '<span class="tag tag-inherited tag-sm">使用全局默认</span>';
    return '<span class="tag tag-inherited tag-sm">内置默认</span>';
  }

  function groupPlugins(list) {
    var map = { MANIFEST: [], FACTS: [], DIFF: [] };
    var extraCats = [];
    (list || []).forEach(function(p) {
      var c = String(p.category || 'FACTS').toUpperCase();
      if (!map[c]) {
        map[c] = [];
        if (CAT_ORDER.indexOf(c) < 0) extraCats.push(c);
      }
      map[c].push(p);
    });
    return CAT_ORDER.concat(extraCats).filter(function(k) { return map[k] && map[k].length; }).map(function(k) {
      return { key: k, meta: CAT_META[k] || { label: k + ' 扩展检查', desc: '外部扩展或自定义分类检查规则' }, plugins: map[k] };
    });
  }

  function skippedViewsWarning(plugin, skipSet) {
    if (!plugin || !plugin.needs_facts) return '';
    var req = plugin.required_views || [];
    var blocked = req.filter(function(v) { return skipSet.has(v); });
    if (!blocked.length) return '';
    return '<span class="tag tag-partial tag-sm" title="该规则依赖已跳过的视图，检查时将不产生有效结论">依赖 ' + esc(blocked.join('/')) + ' 已跳过</span>';
  }

  function hasNonDefaultParams(plugin, params) {
    var p = params || {};
    var schema = plugin.param_schema || [];
    if (!schema.length) return Object.keys(p).length > 0;
    return schema.some(function(f) {
      if (!(f.key in p)) return false;
      return !deepEqual(p[f.key], f.default);
    });
  }

  function renderParamFieldsHtml(plugin, params, idPrefix) {
    var schema = plugin.param_schema || [];
    var p = params || {};
    if (!schema.length) return '';
    return '<div class="cfg-param-grid" data-param-plugin="' + esc(plugin.name) + '">' + schema.map(function(f) {
      var fid = idPrefix + '__' + plugin.name + '__' + f.key;
      var val = (f.key in p && p[f.key] !== undefined && p[f.key] !== null) ? p[f.key] : f.default;
      var helpHtml = f.help ? '<span class="muted text-xs">' + esc(f.help) + '</span>' : '';
      if (f.type === 'select') {
        var opts = (f.options || []).map(function(o) {
          return '<option value="' + esc(o.value) + '" ' + (String(val) === String(o.value) ? 'selected' : '') + '>' + esc(o.label) + '</option>';
        }).join('');
        return '<div class="field cfg-param-field"><label for="' + esc(fid) + '">' + esc(f.label) + '</label>'
          + '<select id="' + esc(fid) + '" class="ctrl-sm" data-pkey="' + esc(f.key) + '" data-ptype="select">' + opts + '</select>'
          + helpHtml + '</div>';
      }
      if (f.type === 'bool') {
        return '<div class="field cfg-param-field cfg-param-bool">'
          + '<label class="check-inline"><input id="' + esc(fid) + '" type="checkbox" data-pkey="' + esc(f.key) + '" data-ptype="bool" ' + (val ? 'checked' : '') + '> <span>' + esc(f.label) + '</span></label>'
          + helpHtml + '</div>';
      }
      if (f.type === 'string_list') {
        var txt = Array.isArray(val) ? val.join(', ') : String(val || '');
        return '<div class="field cfg-param-field"><label for="' + esc(fid) + '">' + esc(f.label) + '</label>'
          + '<input id="' + esc(fid) + '" type="text" class="ctrl-sm mono" data-pkey="' + esc(f.key) + '" data-ptype="string_list" value="' + esc(txt) + '" placeholder="' + esc(f.placeholder || '') + '" autocomplete="off" spellcheck="false">'
          + helpHtml + '</div>';
      }
      if (f.type === 'int' || f.type === 'number') {
        var stepAttr = f.type === 'int' ? ' step="1"' : ' step="any"';
        var minAttr = f.min !== undefined ? (' min="' + esc(f.min) + '"') : '';
        var maxAttr = f.max !== undefined ? (' max="' + esc(f.max) + '"') : '';
        return '<div class="field cfg-param-field"><label for="' + esc(fid) + '">' + esc(f.label) + '</label>'
          + '<input id="' + esc(fid) + '" type="number" class="ctrl-sm mono" data-pkey="' + esc(f.key) + '" data-ptype="' + esc(f.type) + '" value="' + esc(val == null ? '' : val) + '"' + stepAttr + minAttr + maxAttr + ' placeholder="' + esc(f.placeholder || '') + '" autocomplete="off">'
          + helpHtml + '</div>';
      }
      return '<div class="field cfg-param-field"><label for="' + esc(fid) + '">' + esc(f.label) + '</label>'
        + '<input id="' + esc(fid) + '" type="text" class="ctrl-sm mono" data-pkey="' + esc(f.key) + '" data-ptype="string" value="' + esc(val == null ? '' : val) + '" placeholder="' + esc(f.placeholder || '') + '" autocomplete="off" spellcheck="false">'
        + helpHtml + '</div>';
    }).join('') + '</div>';
  }

  function collectParamFields(plugin, rootEl, existingParams) {
    var grid = rootEl && rootEl.querySelector('.cfg-param-grid[data-param-plugin="' + plugin.name + '"]');
    if (!grid) return existingParams && Object.keys(existingParams).length ? deepClone(existingParams) : null;
    var schema = plugin.param_schema || [];
    var schemaKeys = {};
    schema.forEach(function(f) { schemaKeys[f.key] = true; });
    var out = {};
    // Preserve any hand-authored keys outside param_schema (e.g. inline corner groups)
    if (existingParams && typeof existingParams === 'object') {
      Object.keys(existingParams).forEach(function(k) {
        if (!schemaKeys[k]) out[k] = deepClone(existingParams[k]);
      });
    }
    schema.forEach(function(f) {
      var el = grid.querySelector('[data-pkey="' + f.key + '"]');
      if (!el) return;
      var val;
      if (f.type === 'bool') {
        val = !!el.checked;
      } else if (f.type === 'string_list') {
        val = parseTokens(el.value);
      } else if (f.type === 'int') {
        var rawI = String(el.value || '').trim();
        var parsedI = rawI === '' ? f.default : parseInt(rawI, 10);
        val = (typeof parsedI === 'number' && !isNaN(parsedI)) ? parsedI : f.default;
      } else if (f.type === 'number') {
        var rawN = String(el.value || '').trim();
        var parsedN = rawN === '' ? f.default : parseFloat(rawN);
        val = (typeof parsedN === 'number' && !isNaN(parsedN)) ? parsedN : f.default;
      } else {
        val = String(el.value || '').trim();
        if (!val && f.default !== undefined) val = f.default;
      }
      if (!deepEqual(val, f.default)) {
        out[f.key] = val;
      }
    });
    return out;
  }

  /* --------------------------------------------------------------------------
   * PART 1: Workspace 3-Tab Config Center (?view=config)
   * -------------------------------------------------------------------------- */
  var _ws = {
    loaded: false,
    loading: false,
    cfg: null,
    corner: null,
    scope: 'global', // 'global' or ip_type string
    cornerMode: 'visual', // 'visual' | 'json'
    cornerDraft: null
  };

  function _wsCsrf() {
    if (window.AiLib && window.AiLib.csrfToken) return window.AiLib.csrfToken();
    var pane = document.getElementById('sync-pane-config');
    return (pane && pane.getAttribute('data-csrf')) || '';
  }

  window.switchConfigSubTab = function(tabName, btn) {
    if (['sources', 'policy', 'runtime'].indexOf(tabName) < 0) tabName = 'sources';
    document.querySelectorAll('.cfg-subtab').forEach(function(b) {
      var active = b.getAttribute('data-cfg-tab') === tabName;
      b.classList.toggle('active', active);
      b.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    ['sources', 'policy', 'runtime'].forEach(function(k) {
      var p = document.getElementById('cfg-pane-' + k);
      if (p) p.hidden = (k !== tabName);
    });
    try {
      var url = new URL(window.location.href);
      url.searchParams.set('view', 'config');
      if (tabName === 'sources') url.searchParams.delete('cfg_tab');
      else url.searchParams.set('cfg_tab', tabName);
      history.replaceState(null, '', url.pathname + url.search + url.hash);
    } catch (e) {}
    if (tabName === 'policy') {
      loadWorkspacePolicyCenter(false);
    }
  };

  window.initWorkspaceConfigCenter = function() {
    var pane = document.getElementById('sync-pane-config');
    if (!pane || pane.hidden) return;
    var urlTab = '';
    try { urlTab = new URLSearchParams(window.location.search).get('cfg_tab') || ''; } catch (e) {}
    var targetTab = urlTab || pane.getAttribute('data-initial-cfg-tab') || 'sources';
    if (window.location.hash === '#corner-editor' || window.location.hash === '#pvt-rc-global-config') targetTab = 'policy';
    if (window.location.hash === '#ws-diff-cmd-cfg') targetTab = 'runtime';
    window.switchConfigSubTab(targetTab);
    if (window.location.hash === '#ws-diff-cmd-cfg') {
      var dc = document.getElementById('ws-diff-cmd-cfg');
      if (dc && dc.scrollIntoView) dc.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  };

  function loadWorkspacePolicyCenter(force) {
    var root = document.getElementById('ws-policy-root');
    if (!root) return;
    if (_ws.loaded && !force) {
      renderWorkspacePolicyCenter();
      return;
    }
    if (_ws.loading) return;
    _ws.loading = true;
    root.innerHTML = '<p class="muted text-xs">正在加载全局检查策略与 Corner 验收表…</p>';
    Promise.all([
      fetch('/api/v1/config', { credentials: 'same-origin' }).then(function(r) { return r.json().then(function(j) { return { ok: r.ok, data: j }; }); }),
      fetch('/api/v1/corner-table', { credentials: 'same-origin' }).then(function(r) { return r.json().then(function(j) { return { ok: r.ok, data: j }; }); })
    ]).then(function(results) {
      _ws.loading = false;
      if (!results[0].ok) {
        root.innerHTML = '<div class="notice bad"><strong>加载工作区策略失败</strong><span>' + esc(results[0].data && results[0].data.error || '未知错误') + '</span></div>';
        return;
      }
      _ws.cfg = results[0].data;
      _ws.corner = results[1].ok ? results[1].data : { exists: false, table: { schema_version: 'corner_acceptance.v1', groups: {}, ip_groups: {} }, error: results[1].data && results[1].data.error };
      _ws.cornerDraft = deepClone(_ws.corner.table || { schema_version: 'corner_acceptance.v1', groups: {}, ip_groups: {} });
      if (!_ws.cornerDraft.groups) _ws.cornerDraft.groups = {};
      if (!_ws.cornerDraft.ip_groups) _ws.cornerDraft.ip_groups = {};
      _ws.loaded = true;
      renderWorkspacePolicyCenter();
      if (window.location.hash === '#corner-editor' || window.location.hash === '#pvt-rc-global-config') {
        var ce = document.getElementById(window.location.hash.slice(1));
        if (ce && ce.scrollIntoView) ce.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    }).catch(function(err) {
      _ws.loading = false;
      root.innerHTML = '<div class="notice bad"><strong>网络错误</strong><span>' + esc(err.message || err) + '</span></div>';
    });
  }

  function _resolveScopePlugins(cfg, scope) {
    var allNames = (cfg.available_plugins || []).map(function(p) { return p.name; });
    var globalEnabled = new Set(cfg.effective_check_plugins || allNames);
    if (scope === 'global') return globalEnabled;
    var byType = cfg.check_plugins_by_ip_type || {};
    var pol = byType[scope];
    if (!pol) return new Set(globalEnabled);
    var res = new Set(pol.enabled ? pol.enabled : allNames);
    (pol.disabled || []).forEach(function(d) { res.delete(d); });
    return res;
  }

  function _resolveScopeParams(cfg, scope) {
    var base = deepClone(cfg.check_plugin_params || {});
    if (scope === 'global') return base;
    var byType = (cfg.check_plugin_params_by_ip_type || {})[scope] || {};
    Object.keys(byType).forEach(function(k) {
      base[k] = Object.assign({}, base[k] || {}, byType[k] || {});
    });
    return base;
  }

  function renderWorkspacePolicyCenter() {
    var root = document.getElementById('ws-policy-root');
    var cfg = _ws.cfg;
    if (!root || !cfg) return;

    var ipTypes = cfg.known_ip_types || [];
    if (_ws.scope !== 'global' && ipTypes.indexOf(_ws.scope) < 0) {
      ipTypes = ipTypes.concat([_ws.scope]);
    }
    var skipSet = new Set(cfg.skip_parse_views || []);
    var scopePlugins = _resolveScopePlugins(cfg, _ws.scope);
    var scopeParams = _resolveScopeParams(cfg, _ws.scope);
    var hasIpTypeOverride = _ws.scope !== 'global' && (
      !!(cfg.check_plugins_by_ip_type && cfg.check_plugins_by_ip_type[_ws.scope]) ||
      !!(cfg.check_plugin_params_by_ip_type && cfg.check_plugin_params_by_ip_type[_ws.scope])
    );

    // Scope switcher bar
    var scopePills = '<button type="button" class="' + (_ws.scope === 'global' ? 'active' : '') + '" onclick="wsSelectPolicyScope(\'global\')">工作区全局默认</button>'
      + ipTypes.map(function(t) {
          var hasCustom = !!((cfg.check_plugins_by_ip_type && cfg.check_plugins_by_ip_type[t]) || (cfg.check_plugin_params_by_ip_type && cfg.check_plugin_params_by_ip_type[t]));
          return '<button type="button" class="' + (_ws.scope === t ? 'active' : '') + '" onclick="wsSelectPolicyScope(' + esc(JSON.stringify(t)) + ')" translate="no">'
            + esc(t) + (hasCustom ? ' · 自定义' : '') + '</button>';
        }).join('');

    // Grouped rules
    var groupsHtml = groupPlugins(cfg.available_plugins).map(function(grp) {
      var rows = grp.plugins.map(function(p) {
        var checked = scopePlugins.has(p.name);
        var pParams = scopeParams[p.name] || {};
        var hasSchema = (p.param_schema || []).length > 0;
        var nonDef = hasNonDefaultParams(p, pParams);
        var warnTag = skippedViewsWarning(p, skipSet);
        var paramHtml = '';
        if (hasSchema) {
          paramHtml = '<details class="cfg-param-box" ' + (nonDef ? 'open' : '') + '>'
            + '<summary>规则参数' + (nonDef ? ' <span class="tag tag-accent tag-sm">已定制</span>' : ' <span class="muted">（默认）</span>') + '</summary>'
            + renderParamFieldsHtml(p, pParams, 'ws-pp')
            + '</details>';
        }
        return '<div class="cfg-rule-item">'
          + '<label class="cfg-rule-head">'
          + '  <input type="checkbox" name="ws_plugin" value="' + esc(p.name) + '" ' + (checked ? 'checked' : '') + '>'
          + '  <div class="cfg-rule-main">'
          + '    <div class="cfg-rule-title-line">'
          + '      <strong>' + esc(p.title || p.name) + '</strong>'
          + '      <code class="mono text-xs muted" translate="no">' + esc(p.name) + '</code>'
          + '      <span class="muted text-xs">v' + esc(p.version) + '</span>'
          + (p.requires_baseline ? '<span class="chip">需基线</span>' : '')
          + warnTag
          + '    </div>'
          + '    <div class="muted text-xs">' + esc(p.description || '') + '</div>'
          + '  </div>'
          + '</label>'
          + paramHtml
          + '</div>';
      }).join('');
      return '<div class="cfg-cat-group">'
        + '<div class="cfg-cat-head"><strong>' + esc(grp.meta.label) + '</strong><span class="muted text-xs">' + esc(grp.meta.desc) + '</span></div>'
        + '<div class="cfg-rule-list">' + rows + '</div>'
        + '</div>';
    }).join('');

    // Global Parse Views & Liberty Sampling
    var viewChoices = ['CDL', 'SPICE', 'VERILOG', 'LEF', 'LIBERTY'];
    (cfg.supported_views || []).forEach(function(v) { if (viewChoices.indexOf(v) < 0) viewChoices.push(v); });
    var spvHtml = viewChoices.map(function(v) {
      return '<label class="check-inline"><input type="checkbox" name="ws_spv" value="' + esc(v) + '" ' + (skipSet.has(v) ? 'checked' : '') + '> 跳过 ' + esc(v) + '</label>';
    }).join('');
    var lf = cfg.liberty_parse_filter || {};
    var lfEnabled = !!lf.enabled;

    root.innerHTML = ''
      // Card 1: Check Rules & Structured Params
      + '<div class="cfg-section" id="ws-rules-card">'
      + '  <div class="cfg-section-head">'
      + '    <div>'
      + '      <h3>1. 检查规则与结构化参数</h3>'
      + '      <p class="muted text-xs">按三层继承生效：工作区全局默认 → 按 IP 类型模板 → 本库自定义。直接修改参数表单，无需手写 JSON。</p>'
      + '    </div>'
      + '    <div class="toolbar-group">'
      + '      <div class="seg seg-compact" role="tablist" aria-label="规则作用域切换">' + scopePills + '</div>'
      + '      <button type="button" class="ghost btn-xs" onclick="wsAddIpTypeTemplate()">+ 新增 IP 类型模板</button>'
      + '    </div>'
      + '  </div>'
      + (_ws.scope !== 'global'
          ? '<div class="cfg-scope-banner"><span>当前编辑作用域：<strong>IP 类型模板 <code translate="no">' + esc(_ws.scope) + '</code></strong>' + (hasIpTypeOverride ? '（已自定义）' : '（当前与工作区全局默认一致）') + '</span>'
            + (hasIpTypeOverride ? '<button type="button" class="ghost btn-xs" onclick="wsResetIpTypeScope()">移除此模板（恢复默认）</button>' : '')
            + '</div>'
          : '')
      + '  <div id="ws-rules-form">' + groupsHtml + '</div>'
      + '  <div class="action-bar mt-sm">'
      + '    <button type="button" class="btn-sm" id="ws-rules-save-btn" onclick="saveWorkspaceRulesPolicy()">保存当前范围规则与参数</button>'
      + '    <span id="ws-rules-status" class="text-xs muted" aria-live="polite">保存后立即写入 path_sources.json，不触发扫描。</span>'
      + '  </div>'
      + '</div>'
      // Card 2: Global Parse Views & Liberty Sampling
      + '<div class="cfg-section" id="ws-parse-card">'
      + '  <div class="cfg-section-head">'
      + '    <div>'
      + '      <h3>2. 全局解析视图与 Liberty 筛选保护</h3>'
      + '      <p class="muted text-xs">跳过的视图仍保留在文件清单与索引中（标为「未解析」，不读磁盘）；Liberty 筛选仅影响内容解析，不影响文件清单级的 Corner 覆盖检查。</p>'
      + '    </div>'
      + '  </div>'
      + '  <div class="mb-sm"><div class="field-label-sm mb-xs">默认跳过解析的视图</div><div class="toolbar-group" id="ws-spv-box">' + spvHtml + '</div></div>'
      + '  <div class="form-grid-4">'
      + '    <div class="field"><label for="ws-lf-threshold">Liberty 筛选阈值（填 0 关闭）</label><input id="ws-lf-threshold" type="number" min="0" step="1" class="ctrl-sm" value="' + esc(lfEnabled && lf.threshold ? lf.threshold : 0) + '" placeholder="默认 12"></div>'
      + '    <div class="field"><label for="ws-lf-kw">优先关键词（逗号分隔）</label><input id="ws-lf-kw" type="text" class="ctrl-sm" value="' + esc((lf.keywords || []).join(', ')) + '" placeholder="tt, ss, ff" autocomplete="off"></div>'
      + '    <div class="field"><label for="ws-lf-excl">排除关键词（可选）</label><input id="ws-lf-excl" type="text" class="ctrl-sm" value="' + esc((lf.exclude_keywords || []).join(', ')) + '" placeholder="ccs, ecsm, lvf" autocomplete="off"></div>'
      + '    <div class="field"><label for="ws-lf-max">最多解析数（可选）</label><input id="ws-lf-max" type="number" min="0" step="1" class="ctrl-sm" value="' + esc(lf.max_selected || '') + '" placeholder="默认 6"></div>'
      + '  </div>'
      + '  <div class="form-grid-4 mt-xs">'
      + '    <div class="field"><label for="ws-lf-fb">关键词未命中回退策略</label><select id="ws-lf-fb" class="ctrl-sm"><option value="first_n" ' + ((lf.fallback || 'first_n') === 'first_n' ? 'selected' : '') + '>按顺序取前 N 个 .lib</option><option value="skip" ' + (lf.fallback === 'skip' ? 'selected' : '') + '>跳过全部 .lib 解析</option></select></div>'
      + '  </div>'
      + '  <div class="action-bar mt-sm">'
      + '    <button type="button" class="btn-sm" id="ws-parse-save-btn" onclick="saveWorkspaceParsePolicy()">保存解析与筛选策略</button>'
      + '    <span id="ws-parse-status" class="text-xs muted" aria-live="polite">单库可在各自的「检查策略」抽屉中单独自定义。</span>'
      + '  </div>'
      + '</div>'
      // Card 3: Global PVT & 3-Axis RC Corner Recognition Rules (stored in work/path_sources.json)
      + '<div class="cfg-section scroll-anchor" id="pvt-rc-global-config">'
      + renderWorkspacePvtRcCardHtml(cfg)
      + '</div>'
      // Card 4: Corner Acceptance Table Editor
      + '<div class="cfg-section scroll-anchor" id="corner-editor">'
      + renderCornerEditorHtml()
      + '</div>';
  }

  function _dictToKvLines(obj) {
    if (!obj || typeof obj !== 'object') return '';
    return Object.keys(obj).sort().map(function(k) { return k + '=' + obj[k]; }).join('\n');
  }

  function _kvLinesToDict(text) {
    var out = {};
    String(text || '').split(/\r?\n/).forEach(function(line) {
      var s = line.trim();
      if (!s || s.charAt(0) === '#') return;
      var idx = s.indexOf('=');
      if (idx === -1) idx = s.indexOf(':');
      if (idx <= 0) return;
      var k = s.slice(0, idx).trim();
      var v = s.slice(idx + 1).trim();
      if (k && v) out[k] = v;
    });
    return out;
  }

  function _readWorkspacePvtRcDraft() {
    var vtRaw = ((document.getElementById('ws-pvtrc-vt') || {}).value || '').trim();
    var vtList = vtRaw
      ? vtRaw.split(/[,\s]+/).map(function(x) { return x.trim().toLowerCase(); }).filter(Boolean)
      : null;
    var enTypEl = document.getElementById('ws-pvtrc-enable-typ');
    var enTyp = enTypEl ? !!enTypEl.checked : true;
    var procAliases = _kvLinesToDict((document.getElementById('ws-pvtrc-proc-aliases') || {}).value);
    var rcBaseAliases = _kvLinesToDict((document.getElementById('ws-pvtrc-rcbase-aliases') || {}).value);
    var ccAliases = _kvLinesToDict((document.getElementById('ws-pvtrc-cc-aliases') || {}).value);
    var semRaw = ((document.getElementById('ws-pvtrc-sem-map') || {}).value || '').trim();
    var semMap = {};
    if (semRaw) {
      try {
        var parsed = JSON.parse(semRaw);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          throw new Error('rc_semantic_map 必须是 JSON 对象');
        }
        semMap = parsed;
      } catch (err) {
        throw new Error('业务语义映射 JSON 格式错误：' + err.message);
      }
    }
    var existingRcAliases = (_ws.cfg && _ws.cfg.pvt_rc_custom_rules && _ws.cfg.pvt_rc_custom_rules.rc_aliases)
      ? deepClone(_ws.cfg.pvt_rc_custom_rules.rc_aliases)
      : {};
    var draft = {
      vt_prefixes: vtList,
      enable_typical_rc: enTyp,
      process_aliases: procAliases,
      rc_base_aliases: rcBaseAliases,
      cc_axis_aliases: ccAliases,
      rc_semantic_map: semMap
    };
    if (Object.keys(existingRcAliases).length) {
      draft.rc_aliases = existingRcAliases;
    }
    return draft;
  }

  function renderWorkspacePvtRcCardHtml(cfg) {
    var pr = (cfg && cfg.pvt_rc_custom_rules) || {};
    var defs = (cfg && cfg.pvt_rc_defaults) || { vt_prefixes: ['ulvt', 'lvt', 'slvt', 'svt', 'hvt', 'rvt', 'ehvt'], enable_typical_rc: true };
    var vtVal = Array.isArray(pr.vt_prefixes) ? pr.vt_prefixes.join(', ') : (defs.vt_prefixes || []).join(', ');
    var enTyp = (pr.enable_typical_rc !== false);
    var semJson = (pr.rc_semantic_map && Object.keys(pr.rc_semantic_map).length)
      ? JSON.stringify(pr.rc_semantic_map, null, 2)
      : '';
    return ''
      + '<div class="cfg-section-head">'
      + '  <div>'
      + '    <h3>全局 PVT &amp; RC Corner 识别规则（三正交维度 · 全局生效）</h3>'
      + '    <p class="muted text-xs">保存于 <code>work/path_sources.json → pvt_rc_custom_rules</code>。Process 剥离 VT 前缀后按原文保留（如 <code>lvtffgnp→FFGNP</code>、<code>sspg→SSPG</code>）；RC 拆分为 <code>rc_base</code>（主偏置）× <code>cc_axis</code>（耦合轴）× <code>temp_scaled</code>（T 版）+ <code>rc_raw</code>（原文）。</p>'
      + '  </div>'
      + '  <span class="tag tag-accent tag-sm">全局配置</span>'
      + '</div>'
      + '<div class="form-grid-2">'
      + '  <div class="field">'
      + '    <label for="ws-pvtrc-vt">Process VT 前缀剥离表（逗号分隔）</label>'
      + '    <input id="ws-pvtrc-vt" type="text" class="ctrl-sm mono" value="' + esc(vtVal) + '" placeholder="ulvt, lvt, slvt, svt, hvt, rvt, ehvt" autocomplete="off" spellcheck="false">'
      + '    <span class="muted text-xs">自动从 <code>lvtffgnp</code> / <code>lvttt</code> 等前缀中剥离，还原 <code>FFGNP</code> / <code>TT</code>。</span>'
      + '  </div>'
      + '  <div class="field">'
      + '    <label>低优先级 <code>typical / typ</code> RC 识别</label>'
      + '    <label class="check-inline mt-2xs"><input id="ws-pvtrc-enable-typ" type="checkbox" ' + (enTyp ? 'checked' : '') + '> 仅在已提取明确 PVT 后启用 <code>typical / typ</code>（防模块名 <code>_typ_</code> 误判）</label>'
      + '  </div>'
      + '</div>'
      + '<div class="form-grid-3 mt-sm">'
      + '  <div class="field">'
      + '    <label for="ws-pvtrc-proc-aliases">Process 扩展别名（每行 <code>原文=规范名</code>）</label>'
      + '    <textarea id="ws-pvtrc-proc-aliases" rows="3" class="mono text-xs" placeholder="slow_hv=SSGNP&#10;fast_lv=FFGNP" spellcheck="false">' + esc(_dictToKvLines(pr.process_aliases)) + '</textarea>'
      + '  </div>'
      + '  <div class="field">'
      + '    <label for="ws-pvtrc-rcbase-aliases">RC 主偏置 <code>rc_base</code> 别名（每行 <code>原文=规范值</code>）</label>'
      + '    <textarea id="ws-pvtrc-rcbase-aliases" rows="3" class="mono text-xs" placeholder="sigrcmax=rcworst&#10;sigrcmin=rcbest" spellcheck="false">' + esc(_dictToKvLines(pr.rc_base_aliases)) + '</textarea>'
      + '  </div>'
      + '  <div class="field">'
      + '    <label for="ws-pvtrc-cc-aliases">耦合轴 <code>cc_axis</code> 别名（每行 <code>原文=CCworst/CCbest</code>）</label>'
      + '    <textarea id="ws-pvtrc-cc-aliases" rows="3" class="mono text-xs" placeholder="ccmax=CCworst&#10;ccmin=CCbest" spellcheck="false">' + esc(_dictToKvLines(pr.cc_axis_aliases)) + '</textarea>'
      + '  </div>'
      + '</div>'
      + '<div class="field mt-sm">'
      + '  <label for="ws-pvtrc-sem-map">可选：业务层 RC 语义映射 JSON（<code>rc_semantic_map</code>，解析层绝不脑补缺失轴，如需如 <code>cmaxt → cworst_CCworst_T</code> 请在此显式配置）</label>'
      + '  <textarea id="ws-pvtrc-sem-map" rows="3" class="mono text-xs" placeholder=\'{"cmaxt": {"rc_base": "cworst", "cc_axis": "CCworst", "temp_scaled": true}}\' spellcheck="false">' + esc(semJson) + '</textarea>'
      + '</div>'
      + '<div class="action-bar mt-sm">'
      + '  <button type="button" class="btn-sm" id="ws-pvtrc-save-btn" onclick="saveWorkspacePvtRcConfig()">保存全局 PVT / RC 规则</button>'
      + '  <span id="ws-pvtrc-status" class="text-xs muted" aria-live="polite">修改后对全工作区 PVT/RC 看板、跨版 Corner Diff 与离线报告立即生效。</span>'
      + '</div>'
      + '<details class="scope-note-details mt-sm">'
      + '  <summary>在线文件名实时试测（使用上方当前草稿规则，无需先保存）</summary>'
      + '  <div class="mt-xs">'
      + '    <textarea id="ws-pvtrc-test-input" rows="3" class="mono text-xs" style="width:100%;box-sizing:border-box" spellcheck="false" placeholder="每行粘贴一个 .lib 或 .db 文件名，例如：&#10;ma_tcbn07_bwp240h11p57pd_mbl_lvtffgnp_0p715v_0c_cbest_CCbest_T_lvf_ccs.lib&#10;SE04LPPV12_DDC_sf_0p675v_m40c_cmaxt_h.lib&#10;aks_pcie5_pma_x4_ns_ffgnp0p99v0c_0p715v_CMAX_CCworst.lib.gz"></textarea>'
      + '    <div class="action-bar mt-xs">'
      + '      <button type="button" class="secondary btn-xs" onclick="testWorkspacePvtRcRules()">立即试测解析结果</button>'
      + '      <span id="ws-pvtrc-test-status" class="text-xs muted" aria-live="polite"></span>'
      + '    </div>'
      + '    <div id="ws-pvtrc-test-out" class="mt-xs"></div>'
      + '  </div>'
      + '</details>';
  }

  window.saveWorkspacePvtRcConfig = function() {
    var statusEl = document.getElementById('ws-pvtrc-status');
    var draft;
    try {
      draft = _readWorkspacePvtRcDraft();
    } catch (err) {
      if (statusEl) { statusEl.textContent = err.message; statusEl.className = 'text-xs text-danger'; }
      return;
    }
    _postWorkspaceUpdates({ pvt_rc_custom_rules: draft }, 'ws-pvtrc-status', 'ws-pvtrc-save-btn', '全局 PVT / RC 识别规则已保存到 work/path_sources.json。');
  };

  window.testWorkspacePvtRcRules = function() {
    var inp = document.getElementById('ws-pvtrc-test-input');
    var outEl = document.getElementById('ws-pvtrc-test-out');
    var stEl = document.getElementById('ws-pvtrc-test-status');
    if (!inp || !outEl) return;
    var text = (inp.value || '').trim();
    if (!text) {
      if (stEl) stEl.textContent = '请先粘贴至少 1 个文件名。';
      return;
    }
    var draft;
    try {
      draft = _readWorkspacePvtRcDraft();
    } catch (err) {
      if (stEl) { stEl.textContent = err.message; stEl.className = 'text-xs text-danger'; }
      return;
    }
    if (stEl) { stEl.textContent = '正在试测…'; stEl.className = 'text-xs muted'; }
    fetch('/api/v1/pvt-rc/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': _csrfToken() },
      body: JSON.stringify({ filenames: text, rules: draft })
    })
      .then(function(r) { return r.json().then(function(d) { return { ok: r.ok, d: d }; }); })
      .then(function(res) {
        if (!res.ok) throw new Error((res.d && res.d.error) || '试测失败');
        var rows = (res.d && res.d.results) || [];
        if (stEl) { stEl.textContent = '已解析 ' + rows.length + ' 项'; stEl.className = 'text-xs stat-ok'; }
        outEl.innerHTML = '<div class="table-wrap"><table class="table-dense"><thead><tr>'
          + '<th>文件名</th><th>Process</th><th>Voltage</th><th>Temp</th><th>rc_base</th><th>cc_axis</th><th>T 版</th><th>rc_raw</th>'
          + '</tr></thead><tbody>'
          + rows.map(function(r) {
              return '<tr>'
                + '<td class="mono text-xs" style="word-break:break-all;max-width:260px" translate="no">' + esc(r.filename) + '</td>'
                + '<td class="mono text-xs" translate="no"><strong>' + esc(r.process) + '</strong></td>'
                + '<td class="mono text-xs num" translate="no">' + esc(r.voltage) + '</td>'
                + '<td class="mono text-xs num" translate="no">' + esc(r.temperature) + '</td>'
                + '<td class="mono text-xs" translate="no">' + (r.rc_base ? '<span class="chip">' + esc(r.rc_base) + '</span>' : '<span class="muted">—</span>') + '</td>'
                + '<td class="mono text-xs" translate="no">' + (r.cc_axis ? '<span class="chip">' + esc(r.cc_axis) + '</span>' : '<span class="muted">—</span>') + '</td>'
                + '<td class="nowrap">' + (r.temp_scaled ? '<span class="tag tag-updated tag-sm">T</span>' : '<span class="muted text-xs">否</span>') + '</td>'
                + '<td class="mono text-xs muted" translate="no">' + esc(r.rc_raw || '—') + '</td>'
                + '</tr>';
            }).join('')
          + '</tbody></table></div>';
      })
      .catch(function(err) {
        if (stEl) { stEl.textContent = err.message; stEl.className = 'text-xs text-danger'; }
      });
  };

  function _normalizeCornerTokens(gval) {
    if (Array.isArray(gval)) {
      return gval.map(function(item) {
        if (typeof item === 'string') return item;
        if (item && typeof item === 'object') {
          if (item.keywords && item.keywords.length) return item.keywords.join('+');
          if (item.any_keywords && item.any_keywords.length) return item.any_keywords.join('|');
          return item.id || '';
        }
        return '';
      }).filter(Boolean);
    }
    if (gval && typeof gval === 'object' && Array.isArray(gval.corners)) {
      return _normalizeCornerTokens(gval.corners);
    }
    return [];
  }

  function renderCornerEditorHtml() {
    var draft = _ws.cornerDraft || { schema_version: 'corner_acceptance.v1', groups: {}, ip_groups: {} };
    var groups = draft.groups || {};
    var ipGroups = draft.ip_groups || {};
    var groupNames = Object.keys(groups);
    var ipKeys = Object.keys(ipGroups);
    var statusTag = (_ws.corner && _ws.corner.exists)
      ? '<span class="tag tag-new tag-sm">已启用 · ' + groupNames.length + ' 分组 / ' + ipKeys.length + ' 映射</span>'
      : '<span class="tag tag-inherited tag-sm">尚未创建 corner_acceptance.json</span>';
    var errBanner = (_ws.corner && _ws.corner.error)
      ? '<div class="notice bad mb-sm"><strong>当前文件存在校验错误</strong><span>' + esc(_ws.corner.error) + '</span></div>'
      : '';

    var bodyHtml = '';
    if (_ws.cornerMode === 'json') {
      bodyHtml = '<div class="field">'
        + '<label for="ws-corner-json">work/corner_acceptance.json 原始 JSON（保存前自动校验格式）</label>'
        + '<textarea id="ws-corner-json" rows="14" class="mono text-xs" spellcheck="false">' + esc(JSON.stringify(draft, null, 2)) + '</textarea>'
        + '</div>';
    } else {
      var groupsList = groupNames.length
        ? groupNames.map(function(gname) {
            var tokens = _normalizeCornerTokens(groups[gname]);
            var chips = tokens.length
              ? tokens.map(function(tok, idx) {
                  return '<span class="corner-tok-pill"><code translate="no">' + esc(tok) + '</code>'
                    + '<button type="button" class="corner-tok-del" aria-label="删除 ' + esc(tok) + '" onclick="wsCornerRemoveToken(' + esc(JSON.stringify(gname)) + ',' + idx + ')">×</button></span>';
                }).join('')
              : '<span class="muted text-xs">暂无 Corner 项</span>';
            return '<div class="corner-group-card">'
              + '<div class="corner-group-head">'
              + '  <strong class="mono text-xs" translate="no">' + esc(gname) + '</strong>'
              + '  <button type="button" class="ghost btn-xs" onclick="wsCornerDeleteGroup(' + esc(JSON.stringify(gname)) + ')">删除分组</button>'
              + '</div>'
              + '<div class="corner-tok-list">' + chips + '</div>'
              + '<div class="corner-add-row">'
              + '  <input type="text" class="ctrl-sm mono" data-add-tok-group="' + esc(gname) + '" placeholder="如 ss+125c 或 tt|typ+25c" autocomplete="off" spellcheck="false" onkeydown="if(event.key===\'Enter\'){event.preventDefault();wsCornerAddToken(' + esc(JSON.stringify(gname)) + ');}">'
              + '  <button type="button" class="secondary btn-xs" onclick="wsCornerAddToken(' + esc(JSON.stringify(gname)) + ')">+ 添加</button>'
              + '</div>'
              + '</div>';
          }).join('')
        : '<div class="muted text-xs">尚未定义 Corner 分组。先在下方创建一个分组（如 <code>PHY_STD</code> 或 <code>SRAM_4C</code>）。</div>';

      var ipRows = ipKeys.length
        ? ipKeys.map(function(ipPat) {
            var gval = ipGroups[ipPat];
            var assigned = new Set(Array.isArray(gval) ? gval : (gval ? [gval] : []));
            var checks = groupNames.length
              ? groupNames.map(function(gn) {
                  return '<label class="check-inline text-xs"><input type="checkbox" ' + (assigned.has(gn) ? 'checked' : '') + ' onchange="wsCornerToggleIpGroup(' + esc(JSON.stringify(ipPat)) + ',' + esc(JSON.stringify(gn)) + ',this.checked)"> <span class="mono" translate="no">' + esc(gn) + '</span></label>';
                }).join('')
              : '<span class="muted text-xs">请先在左侧添加分组</span>';
            return '<div class="corner-ip-row">'
              + '<div class="corner-ip-top">'
              + '  <strong class="mono text-xs" translate="no">' + esc(ipPat) + '</strong>'
              + '  <button type="button" class="ghost btn-xs" onclick="wsCornerDeleteIp(' + esc(JSON.stringify(ipPat)) + ')">移除</button>'
              + '</div>'
              + '<div class="toolbar-group">' + checks + '</div>'
              + '</div>';
          }).join('')
        : '<div class="muted text-xs">尚未配置业务 IP 映射。支持精确业务 IP 名、单轨库名或 <code>*</code> 通配符（如 <code>DDR5_*</code>）。</div>';

      var defGroups = Array.isArray(draft.default_groups) ? draft.default_groups : [];
      var defSet = new Set(defGroups);
      var defChecks = groupNames.length
        ? groupNames.map(function(gn) {
            return '<label class="check-inline text-xs"><input type="checkbox" ' + (defSet.has(gn) ? 'checked' : '') + ' onchange="wsCornerToggleDefaultGroup(' + esc(JSON.stringify(gn)) + ',this.checked)"> <span class="mono" translate="no">' + esc(gn) + '</span></label>';
          }).join('')
        : '<span class="muted text-xs">请先在左侧创建分组</span>';
      var defBarHtml = '<div class="corner-default-bar" id="ws-corner-default-bar">'
        + '  <div>'
        + '    <strong class="text-xs">全局默认兜底分组（<code>default_groups</code>）</strong>'
        + '    <div class="muted text-xs">勾选后，工作区内所有含 <code>.lib</code> 但未单配规则的库将自动按此分组执行 Corner 验收（不再报未映射）。</div>'
        + '  </div>'
        + '  <div class="toolbar-group">' + defChecks + '</div>'
        + '</div>';
      var ipRulesList = Array.isArray(draft.ip_rules) ? draft.ip_rules : [];
      var ipRulesNote = ipRulesList.length
        ? '<div class="muted text-xs mt-xs">当前另含 <strong>' + ipRulesList.length + '</strong> 条高级 <code>ip_rules</code>（支持 <code>match_vendor</code> / <code>match_library</code> / <code>match_ip</code> / <code>match_ip_type</code>），可切换右上角「JSON 源码」直接增改。</div>'
        : '<div class="muted text-xs mt-xs">提示：如需按供应商 / 库名 / <code>ip_type</code>（如 <code>PHY</code>/<code>PCIE</code>）通配，可切换「JSON 源码」使用 <code>ip_rules</code> 的 <code>match_ip_type</code>。</div>';

      bodyHtml = defBarHtml
        + '<div class="corner-editor-grid">'
        + '<div class="corner-col">'
        + '  <div class="corner-col-head"><strong>左侧：Corner 分组定义（groups）</strong><span class="muted text-xs">语法：<code>+</code>=同时包含(AND)，<code>|</code>=任选其一(OR)</span></div>'
        + '  <div class="corner-list">' + groupsList + '</div>'
        + '  <div class="corner-add-row mt-xs">'
        + '    <input id="ws-corner-new-group" type="text" class="ctrl-sm mono" placeholder="新分组名，如 PHY_SIGN_OFF" autocomplete="off" spellcheck="false" onkeydown="if(event.key===\'Enter\'){event.preventDefault();wsCornerAddGroup();}">'
        + '    <button type="button" class="secondary btn-xs" onclick="wsCornerAddGroup()">+ 新建分组</button>'
        + '  </div>'
        + '</div>'
        + '<div class="corner-col">'
        + '  <div class="corner-col-head"><strong>右侧：业务 IP → 分组映射（ip_groups）</strong><span class="muted text-xs">支持业务 IP 名、库名或 <code>*</code> 通配符</span></div>'
        + '  <div class="corner-list">' + ipRows + '</div>'
        + '  <div class="corner-add-row mt-xs">'
        + '    <input id="ws-corner-new-ip" type="text" class="ctrl-sm mono" placeholder="业务 IP / 库名 / 通配符，如 PCIE 或 DDR5_*" autocomplete="off" spellcheck="false" onkeydown="if(event.key===\'Enter\'){event.preventDefault();wsCornerAddIp();}">'
        + '    <button type="button" class="secondary btn-xs" onclick="wsCornerAddIp()">+ 添加映射</button>'
        + '  </div>'
        + '</div>'
        + '</div>'
        + ipRulesNote;
    }

    return '<div class="cfg-section-head">'
      + '  <div>'
      + '    <h3>3. Liberty Corner 验收清单编辑器 <span class="mono text-xs muted" translate="no">work/corner_acceptance.json</span></h3>'
      + '    <p class="muted text-xs">供 <code>LIBERTY_CORNER_COVERAGE</code> 规则使用；免解析、仅按 .lib 文件名关键词核验必选 Corner 是否齐全。</p>'
      + '  </div>'
      + '  <div class="toolbar-group">'
      + statusTag
      + '    <div class="seg seg-compact" role="group" aria-label="Corner 编辑器模式">'
      + '      <button type="button" class="' + (_ws.cornerMode === 'visual' ? 'active' : '') + '" onclick="wsSetCornerMode(\'visual\')">可视化双栏</button>'
      + '      <button type="button" class="' + (_ws.cornerMode === 'json' ? 'active' : '') + '" onclick="wsSetCornerMode(\'json\')">高级 JSON</button>'
      + '    </div>'
      + '  </div>'
      + '</div>'
      + errBanner
      + bodyHtml
      + '<div class="action-bar mt-sm">'
      + '  <button type="button" class="btn-sm" id="ws-corner-save-btn" onclick="saveWorkspaceCornerTable()">保存 Corner 验收表</button>'
      + '  <span id="ws-corner-status" class="text-xs muted" aria-live="polite">保存至 work/corner_acceptance.json（保存前自动校验格式）。</span>'
      + '</div>';
  }

  function _rerenderCornerOnly() {
    var box = document.getElementById('corner-editor');
    if (box) box.innerHTML = renderCornerEditorHtml();
  }

  window.wsSelectPolicyScope = function(scope) {
    _ws.scope = scope || 'global';
    renderWorkspacePolicyCenter();
  };

  window.wsAddIpTypeTemplate = function() {
    var raw = window.prompt('请输入要配置模板的 IP 类型名称（如 PHY / SRAM / STDCELL / IO）：');
    if (!raw) return;
    var name = raw.trim();
    if (!name) return;
    if (_ws.cfg && _ws.cfg.known_ip_types && _ws.cfg.known_ip_types.indexOf(name) < 0) {
      _ws.cfg.known_ip_types.push(name);
    }
    _ws.scope = name;
    renderWorkspacePolicyCenter();
  };

  window.wsResetIpTypeScope = function() {
    if (_ws.scope === 'global' || !_ws.cfg) return;
    var byPlg = deepClone(_ws.cfg.check_plugins_by_ip_type || {});
    var byPar = deepClone(_ws.cfg.check_plugin_params_by_ip_type || {});
    delete byPlg[_ws.scope];
    delete byPar[_ws.scope];
    _postWorkspaceUpdates({ check_plugins_by_ip_type: byPlg, check_plugin_params_by_ip_type: byPar }, 'ws-rules-status', 'ws-rules-save-btn', '已移除 IP 类型模板并恢复默认');
  };

  function _postWorkspaceUpdates(updates, statusId, btnId, okMsg) {
    var st = document.getElementById(statusId);
    var btn = document.getElementById(btnId);
    if (btn) btn.disabled = true;
    if (st) { st.textContent = '正在校验并保存…'; st.className = 'text-xs muted'; }
    fetch('/api/v1/config', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': _wsCsrf() },
      body: JSON.stringify({ updates: updates })
    })
      .then(function(r) { return r.json().then(function(j) { return { ok: r.ok, data: j }; }); })
      .then(function(res) {
        if (btn) btn.disabled = false;
        if (!res.ok) {
          if (st) { st.textContent = '保存失败：' + (res.data && res.data.error || '校验未通过'); st.className = 'text-xs bad-text'; }
          return;
        }
        _ws.cfg = res.data;
        if (statusId !== 'ws-runtime-status') renderWorkspacePolicyCenter();
        var st2 = document.getElementById(statusId);
        if (st2) { st2.textContent = okMsg || '已保存并生效。'; st2.className = 'text-xs ok-text'; }
      })
      .catch(function(err) {
        if (btn) btn.disabled = false;
        if (st) { st.textContent = '网络错误：' + (err.message || err); st.className = 'text-xs bad-text'; }
      });
  }

  window.saveWorkspaceRulesPolicy = function() {
    if (!_ws.cfg) return;
    var root = document.getElementById('ws-rules-form');
    var allNames = (_ws.cfg.available_plugins || []).map(function(p) { return p.name; });
    var checked = Array.prototype.slice.call(root.querySelectorAll('input[name="ws_plugin"]:checked')).map(function(el) { return el.value; });
    if (!checked.length) {
      var st = document.getElementById('ws-rules-status');
      if (st) { st.textContent = '请至少保留一个启用的检查规则。'; st.className = 'text-xs bad-text'; }
      return;
    }
    var disabled = allNames.filter(function(n) { return checked.indexOf(n) < 0; });
    var existingScopeParams = _resolveScopeParams(_ws.cfg, _ws.scope) || {};
    var paramsMap = {};
    (_ws.cfg.available_plugins || []).forEach(function(p) {
      var prevP = existingScopeParams[p.name] || {};
      if ((p.param_schema || []).length) {
        var collected = collectParamFields(p, root, prevP);
        if (collected && Object.keys(collected).length) paramsMap[p.name] = collected;
      } else if (Object.keys(prevP).length) {
        paramsMap[p.name] = deepClone(prevP);
      }
    });

    if (_ws.scope === 'global') {
      var pol = disabled.length ? { enabled: null, disabled: disabled } : null;
      _postWorkspaceUpdates({ check_plugins: pol, check_plugin_params: paramsMap }, 'ws-rules-status', 'ws-rules-save-btn', '工作区全局检查规则与参数已保存。');
    } else {
      var byPlg = deepClone(_ws.cfg.check_plugins_by_ip_type || {});
      var byPar = deepClone(_ws.cfg.check_plugin_params_by_ip_type || {});
      var globalSet = _resolveScopePlugins(_ws.cfg, 'global');
      var sameAsGlobal = checked.length === globalSet.size && checked.every(function(n) { return globalSet.has(n); });
      if (sameAsGlobal) delete byPlg[_ws.scope];
      else byPlg[_ws.scope] = { enabled: checked, disabled: [] };
      var globalParams = _ws.cfg.check_plugin_params || {};
      var deltaParams = {};
      Object.keys(paramsMap).forEach(function(k) {
        if (!deepEqual(paramsMap[k], globalParams[k] || {})) deltaParams[k] = paramsMap[k];
      });
      if (Object.keys(deltaParams).length) byPar[_ws.scope] = deltaParams;
      else delete byPar[_ws.scope];
      _postWorkspaceUpdates(
        { check_plugins_by_ip_type: byPlg, check_plugin_params_by_ip_type: byPar },
        'ws-rules-status',
        'ws-rules-save-btn',
        'IP 类型模板 [' + _ws.scope + '] 已保存。'
      );
    }
  };

  window.saveWorkspaceParsePolicy = function() {
    var spv = Array.prototype.slice.call(document.querySelectorAll('#ws-spv-box input[name="ws_spv"]:checked')).map(function(el) { return el.value; });
    var thRaw = ((document.getElementById('ws-lf-threshold') || {}).value || '').trim();
    var mxRaw = ((document.getElementById('ws-lf-max') || {}).value || '').trim();
    var thVal = thRaw === '' ? 0 : parseInt(thRaw, 10);
    var lfObj = (thVal > 0) ? {
      enabled: true,
      threshold: thVal,
      keywords: parseTokens((document.getElementById('ws-lf-kw') || {}).value),
      exclude_keywords: parseTokens((document.getElementById('ws-lf-excl') || {}).value),
      max_selected: mxRaw ? parseInt(mxRaw, 10) : null,
      fallback: (document.getElementById('ws-lf-fb') || {}).value || 'first_n'
    } : null;
    _postWorkspaceUpdates({ skip_parse_views: spv, liberty_parse_filter: lfObj }, 'ws-parse-status', 'ws-parse-save-btn', '全局解析视图与 Liberty 抽样策略已保存。');
  };

  window.onDiffCmdPresetChange = function(val) {
    var inp = document.getElementById('cfg-wb-diff-cmd');
    if (!inp) return;
    if (val && val !== '__custom__') {
      inp.value = val;
    } else if (val === '__custom__') {
      inp.focus();
      inp.select();
    }
    window.syncDiffCmdPreview();
  };

  window.syncDiffCmdPreview = function() {
    var inp = document.getElementById('cfg-wb-diff-cmd');
    var prev = document.getElementById('cfg-wb-diff-preview');
    var sel = document.getElementById('cfg-wb-diff-preset');
    var cmd = ((inp && inp.value) || '').trim() || 'vimdiff';
    if (prev) prev.textContent = "示例：" + cmd + " '/raw/.../v1/a.lef' '/raw/.../v2/a.lef'";
    if (sel) {
      var presets = ['vimdiff', 'gvim -d', 'gvimdiff', 'tkdiff', 'diff -u'];
      sel.value = presets.indexOf(cmd) !== -1 ? cmd : '__custom__';
    }
  };

  window.saveWorkspaceRuntimeConfig = function() {
    function optInt(id) {
      var raw = ((document.getElementById(id) || {}).value || '').trim();
      return raw === '' ? null : parseInt(raw, 10);
    }
    var diffCmd = ((document.getElementById('cfg-wb-diff-cmd') || {}).value || '').trim();
    var wb = {
      max_workers: optInt('cfg-wb-workers'),
      index_page_size: optInt('cfg-wb-idx-ps'),
      json_inventory_page_size: optInt('cfg-wb-inv-ps'),
      diff_command: diffCmd || null
    };
    _postWorkspaceUpdates({ workbench: wb }, 'ws-runtime-status', 'ws-runtime-save-btn', '工作台运行参数与终端对比命令已保存（对比命令与分页立即生效，并发数需重启生效）。');
  };

  window.wsSetCornerMode = function(mode) {
    if (_ws.cornerMode === 'json' && mode === 'visual') {
      var ta = document.getElementById('ws-corner-json');
      if (ta) {
        try {
          var parsed = JSON.parse(ta.value);
          if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('必须为 JSON 对象');
          _ws.cornerDraft = parsed;
          if (!_ws.cornerDraft.groups) _ws.cornerDraft.groups = {};
          if (!_ws.cornerDraft.ip_groups) _ws.cornerDraft.ip_groups = {};
        } catch (err) {
          var st = document.getElementById('ws-corner-status');
          if (st) { st.textContent = 'JSON 解析失败，无法切回可视化模式：' + (err.message || err); st.className = 'text-xs bad-text'; }
          return;
        }
      }
    }
    _ws.cornerMode = mode;
    _rerenderCornerOnly();
  };

  window.wsCornerAddGroup = function() {
    var inp = document.getElementById('ws-corner-new-group');
    var name = ((inp && inp.value) || '').trim();
    if (!name) return;
    if (!_ws.cornerDraft.groups[name]) _ws.cornerDraft.groups[name] = [];
    _rerenderCornerOnly();
  };

  window.wsCornerDeleteGroup = function(gname) {
    delete _ws.cornerDraft.groups[gname];
    if (Array.isArray(_ws.cornerDraft.default_groups)) {
      _ws.cornerDraft.default_groups = _ws.cornerDraft.default_groups.filter(function(x) { return x !== gname; });
      if (!_ws.cornerDraft.default_groups.length) delete _ws.cornerDraft.default_groups;
    }
    Object.keys(_ws.cornerDraft.ip_groups || {}).forEach(function(ip) {
      var v = _ws.cornerDraft.ip_groups[ip];
      if (v === gname) delete _ws.cornerDraft.ip_groups[ip];
      else if (Array.isArray(v)) {
        var rem = v.filter(function(x) { return x !== gname; });
        if (rem.length) _ws.cornerDraft.ip_groups[ip] = rem.length === 1 ? rem[0] : rem;
        else delete _ws.cornerDraft.ip_groups[ip];
      }
    });
    _rerenderCornerOnly();
  };

  window.wsCornerToggleDefaultGroup = function(gname, checked) {
    var arr = Array.isArray(_ws.cornerDraft.default_groups) ? _ws.cornerDraft.default_groups.slice() : [];
    if (checked && arr.indexOf(gname) < 0) arr.push(gname);
    if (!checked) arr = arr.filter(function(x) { return x !== gname; });
    if (arr.length) _ws.cornerDraft.default_groups = arr;
    else delete _ws.cornerDraft.default_groups;
  };

  window.wsCornerAddToken = function(gname) {
    var inp = document.querySelector('[data-add-tok-group="' + gname.replace(/"/g, '\\"') + '"]');
    var raw = ((inp && inp.value) || '').trim();
    if (!raw) return;
    var list = _normalizeCornerTokens(_ws.cornerDraft.groups[gname]);
    parseTokens(raw).forEach(function(t) { if (list.indexOf(t) < 0) list.push(t); });
    _ws.cornerDraft.groups[gname] = list;
    _rerenderCornerOnly();
  };

  window.wsCornerRemoveToken = function(gname, idx) {
    var list = _normalizeCornerTokens(_ws.cornerDraft.groups[gname]);
    list.splice(idx, 1);
    _ws.cornerDraft.groups[gname] = list;
    _rerenderCornerOnly();
  };

  window.wsCornerAddIp = function() {
    var inp = document.getElementById('ws-corner-new-ip');
    var name = ((inp && inp.value) || '').trim();
    if (!name) return;
    var gnames = Object.keys(_ws.cornerDraft.groups || {});
    if (!_ws.cornerDraft.ip_groups[name]) {
      _ws.cornerDraft.ip_groups[name] = gnames.length ? gnames[0] : [];
    }
    _rerenderCornerOnly();
  };

  window.wsCornerDeleteIp = function(ipPat) {
    delete _ws.cornerDraft.ip_groups[ipPat];
    _rerenderCornerOnly();
  };

  window.wsCornerToggleIpGroup = function(ipPat, gname, checked) {
    var cur = _ws.cornerDraft.ip_groups[ipPat];
    var arr = Array.isArray(cur) ? cur.slice() : (cur ? [cur] : []);
    if (checked && arr.indexOf(gname) < 0) arr.push(gname);
    if (!checked) arr = arr.filter(function(x) { return x !== gname; });
    _ws.cornerDraft.ip_groups[ipPat] = arr.length === 1 ? arr[0] : arr;
  };

  window.saveWorkspaceCornerTable = function() {
    var st = document.getElementById('ws-corner-status');
    var btn = document.getElementById('ws-corner-save-btn');
    var payloadTable = _ws.cornerDraft;
    if (_ws.cornerMode === 'json') {
      var ta = document.getElementById('ws-corner-json');
      try {
        payloadTable = JSON.parse((ta && ta.value) || '{}');
      } catch (err) {
        if (st) { st.textContent = 'JSON 格式错误：' + (err.message || err); st.className = 'text-xs bad-text'; }
        return;
      }
    }
    if (btn) btn.disabled = true;
    if (st) { st.textContent = '正在校验 Schema 并保存…'; st.className = 'text-xs muted'; }
    fetch('/api/v1/corner-table', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': _wsCsrf() },
      body: JSON.stringify({ table: payloadTable })
    })
      .then(function(r) { return r.json().then(function(j) { return { ok: r.ok, data: j }; }); })
      .then(function(res) {
        if (btn) btn.disabled = false;
        if (!res.ok) {
          if (st) { st.textContent = '保存失败：' + (res.data && res.data.error || '格式校验未通过'); st.className = 'text-xs bad-text'; }
          return;
        }
        _ws.corner = res.data;
        _ws.cornerDraft = deepClone(res.data.table);
        _rerenderCornerOnly();
        var st2 = document.getElementById('ws-corner-status');
        if (st2) { st2.textContent = 'Corner 验收表已通过格式校验并保存到 work/corner_acceptance.json。'; st2.className = 'text-xs ok-text'; }
      })
      .catch(function(err) {
        if (btn) btn.disabled = false;
        if (st) { st.textContent = '网络错误：' + (err.message || err); st.className = 'text-xs bad-text'; }
      });
  };

  document.addEventListener('DOMContentLoaded', function() {
    window.initWorkspaceConfigCenter();
  });

  /* --------------------------------------------------------------------------
   * PART 2: Per-Library Split Effective-First Drawer (policy | identity)
   * -------------------------------------------------------------------------- */
  var _lib = { data: null, tab: 'policy', saving: false, opener: null, pendingScroll: null };

  function _globalPolicyUrl() {
    var drawer = document.getElementById('lib-config-drawer');
    return (drawer && drawer.getAttribute('data-global-policy-url')) || '/?view=config&cfg_tab=policy';
  }

  function renderPolicyTab(d) {
    var ov = d.overrides || {};
    var eff = d.effective || {};
    var inh = d.inherited || d.workspace_defaults || {};
    var src = d.sources || {};
    var pSrc = d.plugin_param_sources || {};
    var skipSet = new Set(eff.skip_parse_views || []);
    var effPlugins = new Set(eff.check_plugins || []);
    var effParams = eff.plugin_params || {};

    var groupsHtml = groupPlugins(d.available_plugins).map(function(grp) {
      var rows = grp.plugins.map(function(p) {
        var checked = effPlugins.has(p.name);
        var curP = effParams[p.name] || {};
        var hasSchema = (p.param_schema || []).length > 0;
        var paramOrigin = pSrc[p.name] || 'default';
        var nonDef = hasNonDefaultParams(p, curP);
        var warnTag = skippedViewsWarning(p, skipSet);
        var paramHtml = '';
        if (hasSchema) {
          paramHtml = '<details class="cfg-param-box" ' + (paramOrigin === 'library' || nonDef ? 'open' : '') + '>'
            + '<summary>规则参数 ' + sourceBadge(paramOrigin, d.ip_type) + '</summary>'
            + renderParamFieldsHtml(p, curP, 'lcfg-pp')
            + '</details>';
        }
        return '<div class="cfg-rule-item">'
          + '<label class="cfg-rule-head">'
          + '  <input type="checkbox" name="cfg_plugin" value="' + esc(p.name) + '" ' + (checked ? 'checked' : '') + '>'
          + '  <div class="cfg-rule-main">'
          + '    <div class="cfg-rule-title-line">'
          + '      <strong>' + esc(p.title || p.name) + '</strong>'
          + '      <code class="mono text-xs muted" translate="no">' + esc(p.name) + '</code>'
          + (p.requires_baseline ? '<span class="chip">需基线</span>' : '')
          + warnTag
          + '    </div>'
          + '    <div class="muted text-xs">' + esc(p.description || '') + '</div>'
          + '  </div>'
          + '</label>'
          + paramHtml
          + '</div>';
      }).join('');
      return '<div class="cfg-cat-group">'
        + '<div class="cfg-cat-head"><strong>' + esc(grp.meta.label) + '</strong><span class="muted text-xs">' + esc(grp.meta.desc) + '</span></div>'
        + '<div class="cfg-rule-list">' + rows + '</div>'
        + '</div>';
    }).join('');

    var viewChoices = ['CDL', 'SPICE', 'VERILOG', 'LEF', 'LIBERTY'];
    (d.supported_views || []).forEach(function(v) { if (viewChoices.indexOf(v) < 0) viewChoices.push(v); });
    var spvHtml = viewChoices.map(function(v) {
      return '<label class="check-inline"><input type="checkbox" name="cfg_spv" value="' + esc(v) + '" ' + (skipSet.has(v) ? 'checked' : '') + '> 跳过 ' + esc(v) + '</label>';
    }).join('');

    var lfMode = 'inherit';
    if (ov.has_liberty_parse_filter) {
      lfMode = ov.liberty_parse_filter === null ? 'disable' : 'override';
    }
    var lfEff = eff.liberty_parse_filter || {};
    var lfInh = inh.liberty_parse_filter || {};
    var lfInhDesc = lfInh.enabled
      ? ('超过 ' + lfInh.threshold + ' 个筛选解析 · 优先 ' + ((lfInh.keywords || []).join(', ') || '无') + (lfInh.max_selected ? (' · 上限 ' + lfInh.max_selected) : ''))
      : '全局关闭筛选（全量解析）';

    var cpv = d.corner_preview;
    var cornerCardHtml = '';
    if (!cpv || cpv.status === 'UNCONFIGURED') {
      cornerCardHtml = '<p class="muted text-xs">工作区尚未配置 <code>corner_acceptance.json</code>。</p>';
    } else if (cpv.status === 'ERROR') {
      cornerCardHtml = '<p class="text-xs bad-text">验收表校验异常：' + esc(cpv.error) + '</p>';
    } else if (cpv.status === 'UNMAPPED') {
      cornerCardHtml = '<p class="muted text-xs">已加载 <code>' + esc(cpv.source_label) + '</code>，但本库/业务 IP 尚未映射 Corner 分组。</p>';
    } else {
      cornerCardHtml = '<p class="text-xs">命中分组：<strong class="mono" translate="no">' + esc((cpv.matched_groups || []).join('、')) + '</strong> · 验收表 <code>' + esc(cpv.source_label || 'corner_acceptance.json') + '</code></p>';
    }

    return '<form id="lib-cfg-form" onsubmit="event.preventDefault(); saveLibraryConfigDrawer();">'
      + '<div class="org-drawer-section" id="lcfg-plugins-section">'
      + '  <div class="lib-cfg-sec-head">'
      + '    <div class="toolbar-group"><span class="org-drawer-sec-title">1. 检查规则与参数</span>' + sourceBadge(src.check_plugins, d.ip_type) + '</div>'
      + ((ov.has_check_plugins || ov.has_check_plugin_params)
          ? '<button type="button" class="ghost btn-xs" onclick="resetLibraryFieldOverride(\'plugins\')">恢复默认</button>'
          : '<span class="muted text-xs">直接修改即生效为本库自定义</span>')
      + '  </div>'
      + '  <div id="lcfg-plg-box">' + groupsHtml + '</div>'
      + '</div>'
      + '<div class="org-drawer-section" id="lcfg-liberty-card">'
      + '  <div class="lib-cfg-sec-head">'
      + '    <div class="toolbar-group"><span class="org-drawer-sec-title">2. 解析视图跳过策略</span>' + sourceBadge(src.skip_parse_views, d.ip_type) + '</div>'
      + (ov.has_skip_parse_views ? '<button type="button" class="ghost btn-xs" onclick="resetLibraryFieldOverride(\'skip_parse_views\')">恢复默认</button>' : '')
      + '  </div>'
      + '  <div id="lcfg-spv-box" class="toolbar-group mb-md">' + spvHtml + '</div>'
      + '  <div class="lib-cfg-sec-head">'
      + '    <div class="toolbar-group"><span class="org-drawer-sec-title">3. Liberty (.lib) 筛选保护</span>' + sourceBadge(src.liberty_parse_filter, d.ip_type) + '</div>'
      + (ov.has_liberty_parse_filter ? '<button type="button" class="ghost btn-xs" onclick="resetLibraryFieldOverride(\'liberty_parse_filter\')">恢复默认</button>' : '')
      + '  </div>'
      + '  <div class="field mb-xs">'
      + '    <label for="lcfg-lf-mode">生效模式（当前全局默认：' + esc(lfInhDesc) + '）</label>'
      + '    <select id="lcfg-lf-mode" class="ctrl-sm" onchange="document.getElementById(\'lcfg-lf-box\').hidden = (this.value !== \'override\')">'
      + '      <option value="inherit" ' + (lfMode === 'inherit' ? 'selected' : '') + '>使用全局默认</option>'
      + '      <option value="override" ' + (lfMode === 'override' ? 'selected' : '') + '>本库自定义筛选规则</option>'
      + '      <option value="disable" ' + (lfMode === 'disable' ? 'selected' : '') + '>本库关闭筛选（全量解析 .lib）</option>'
      + '    </select>'
      + '  </div>'
      + '  <div id="lcfg-lf-box" class="cfg-subbox" ' + (lfMode !== 'override' ? 'hidden' : '') + '>'
      + '    <div class="form-grid-2">'
      + '      <div class="field"><label for="lcfg-lf-threshold">触发阈值（超过多少个 .lib）</label><input id="lcfg-lf-threshold" type="number" min="0" step="1" class="ctrl-sm" value="' + esc(lfEff.threshold || 12) + '"></div>'
      + '      <div class="field"><label for="lcfg-lf-max">最多解析数</label><input id="lcfg-lf-max" type="number" min="0" step="1" class="ctrl-sm" value="' + esc(lfEff.max_selected || '') + '" placeholder="留空不限"></div>'
      + '    </div>'
      + '    <div class="form-grid-2 mt-xs">'
      + '      <div class="field"><label for="lcfg-lf-kw">优先关键词（逗号分隔）</label><input id="lcfg-lf-kw" type="text" class="ctrl-sm" value="' + esc((lfEff.keywords || []).join(', ')) + '" placeholder="tt, ss, ff"></div>'
      + '      <div class="field"><label for="lcfg-lf-excl">排除关键词（逗号分隔）</label><input id="lcfg-lf-excl" type="text" class="ctrl-sm" value="' + esc((lfEff.exclude_keywords || []).join(', ')) + '" placeholder="ccs, lvf"></div>'
      + '    </div>'
      + '    <div class="field mt-xs"><label for="lcfg-lf-fb">未命中回退</label><select id="lcfg-lf-fb" class="ctrl-sm"><option value="first_n" ' + ((lfEff.fallback || 'first_n') === 'first_n' ? 'selected' : '') + '>按顺序取前 N 个 .lib</option><option value="skip" ' + (lfEff.fallback === 'skip' ? 'selected' : '') + '>跳过全部 .lib 解析</option></select></div>'
      + '  </div>'
      + '</div>'
      + '<div class="org-drawer-section">'
      + '  <div class="lib-cfg-sec-head">'
      + '    <span class="org-drawer-sec-title">4. Corner 验收清单状态</span>'
      + '    <a class="btn ghost btn-xs" href="' + esc(_globalPolicyUrl()) + '#corner-editor">维护全局 Corner 表 →</a>'
      + '  </div>'
      + cornerCardHtml
      + '</div>'
      + '</form>';
  }

  function renderIdentityTab(d) {
    var ov = d.overrides || {};
    var eff = d.effective || {};
    var src = d.sources || {};
    var excl = ov.excluded_versions || [];
    var ign = ov.ignored_unadopted_files || [];
    var tailVal = eff.initial_delivery_tail == null ? 0 : eff.initial_delivery_tail;

    var exHtml = '';
    if (!excl.length && !ign.length) {
      exHtml = '<p class="muted text-xs">当前无人工排除的 RAW 交付或忽略的新文件记录。</p>';
    } else {
      exHtml = '<div class="lib-cfg-kv"><span>已排除的 RAW 交付（' + excl.length + '）</span><div class="lib-cfg-chips">'
        + (excl.length ? excl.map(function(v) { return '<span class="chip" translate="no">' + esc(v) + '</span>'; }).join('') : '<span class="muted text-xs">无</span>')
        + '</div></div>'
        + '<div class="lib-cfg-kv"><span>已忽略的新增文件（' + ign.length + '）</span><span class="num text-xs">' + ign.length + ' 项</span></div>';
    }

    return '<form id="lib-cfg-form" onsubmit="event.preventDefault(); saveLibraryConfigDrawer();">'
      + '<div class="org-drawer-section">'
      + '  <div class="lib-cfg-sec-head">'
      + '    <span class="org-drawer-sec-title">1. 业务身份与多 IP 分组</span>'
      + (d.ip_type ? '<a class="btn ghost btn-xs" href="' + esc(_globalPolicyUrl()) + '">查看 ' + esc(d.ip_type) + ' 模板 →</a>' : '')
      + '  </div>'
      + '  <div class="field mb-sm">'
      + '    <label for="lcfg-ip-type">IP 类型（用于跨库筛选与按类型使用检查模板，如 PHY / SRAM / STDCELL）</label>'
      + '    <input id="lcfg-ip-type" type="text" class="ctrl-sm" value="' + esc(d.ip_type || '') + '" placeholder="留空表示未分类" autocomplete="off">'
      + '  </div>'
      + '  <div class="field">'
      + '    <label for="lcfg-ip-list">多业务 IP 列表（每行或逗号分隔；留空为单 IP 库）</label>'
      + '    <textarea id="lcfg-ip-list" rows="4" placeholder="例如：&#10;sram22_256x16m8w8&#10;sram22_512x32m4w8" spellcheck="false">' + esc((d.ip_list || []).join('\n')) + '</textarea>'
      + '    <span class="muted text-xs">修改 IP 列表后，请在库页执行「重新匹配业务 IP」使新轨道生效。</span>'
      + '  </div>'
      + '</div>'
      + '<div class="org-drawer-section">'
      + '  <div class="lib-cfg-sec-head">'
      + '    <div class="toolbar-group"><span class="org-drawer-sec-title">2. 首次建版保留最近演进版数</span>' + sourceBadge(src.initial_delivery_tail, d.ip_type) + '</div>'
      + (ov.has_initial_delivery_tail ? '<button type="button" class="ghost btn-xs" onclick="resetLibraryFieldOverride(\'initial_delivery_tail\')">恢复默认</button>' : '')
      + '  </div>'
      + '  <div class="field">'
      + '    <label for="lcfg-tail-val">无 Formal (NL) 的库首次建版保留最近 N 版逐版演进（0 为不折叠全历史）</label>'
      + '    <input id="lcfg-tail-val" type="number" min="0" step="1" class="ctrl-sm" value="' + esc(tailVal) + '">'
      + '  </div>'
      + '</div>'
      + '<div class="org-drawer-section">'
      + '  <div class="lib-cfg-sec-head"><span class="org-drawer-sec-title">3. 人工例外记录（只读汇总）</span></div>'
      + exHtml
      + '</div>'
      + '</form>';
  }

  function renderDrawer() {
    var body = document.getElementById('lib-cfg-body');
    var title = document.getElementById('lib-cfg-title');
    var footer = document.getElementById('lib-cfg-footer');
    if (!body || !_lib.data) return;
    document.querySelectorAll('#lib-cfg-tab-seg button[data-lcfg-tab]').forEach(function(b) {
      var active = b.getAttribute('data-lcfg-tab') === _lib.tab;
      b.classList.toggle('active', active);
      b.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    if (_lib.tab === 'identity') {
      if (title) title.textContent = '库属性与分轨';
      body.innerHTML = renderIdentityTab(_lib.data);
    } else {
      if (title) title.textContent = '检查策略与参数';
      body.innerHTML = renderPolicyTab(_lib.data);
    }
    if (footer) footer.hidden = false;
  }

  window.switchLibraryConfigTab = function(tab) {
    _lib.tab = (tab === 'identity') ? 'identity' : 'policy';
    var status = document.getElementById('lib-cfg-status');
    if (status) { status.textContent = ''; status.className = 'text-xs muted'; }
    renderDrawer();
  };

  window.openLibraryConfigDrawer = function(vendor, library, section) {
    var drawer = document.getElementById('lib-config-drawer');
    var body = document.getElementById('lib-cfg-body');
    var status = document.getElementById('lib-cfg-status');
    if (!drawer || drawer.open) return;
    _lib.opener = document.activeElement;
    _lib.data = null;
    _lib.tab = (section === 'identity') ? 'identity' : 'policy';
    _lib.pendingScroll = (section === 'liberty') ? 'lcfg-liberty-card' : null;
    if (status) { status.textContent = ''; status.className = 'text-xs muted'; }
    body.innerHTML = '<p class="muted text-xs">正在加载单库配置…</p>';
    drawer.showModal();
    fetch('/api/v1/config?vendor=' + encodeURIComponent(vendor) + '&library=' + encodeURIComponent(library), { credentials: 'same-origin' })
      .then(function(r) { return r.json().then(function(j) { return { ok: r.ok, data: j }; }); })
      .then(function(res) {
        if (!res.ok) {
          body.innerHTML = '<div class="notice bad"><strong>加载失败</strong><span>' + esc(res.data && res.data.error || '未知错误') + '</span></div>';
          return;
        }
        _lib.data = res.data;
        renderDrawer();
        if (_lib.pendingScroll && drawer.open) {
          var target = document.getElementById(_lib.pendingScroll);
          if (target && target.scrollIntoView) target.scrollIntoView({ behavior: 'smooth', block: 'start' });
          _lib.pendingScroll = null;
        }
      })
      .catch(function(err) {
        body.innerHTML = '<div class="notice bad"><strong>网络错误</strong><span>' + esc(err.message || err) + '</span></div>';
      });
  };

  window.closeLibraryConfigDrawer = function() {
    var drawer = document.getElementById('lib-config-drawer');
    if (drawer && drawer.open) drawer.close();
  };

  window.resetLibraryFieldOverride = function(field) {
    if (!_lib.data || _lib.saving) return;
    var updates = {};
    if (field === 'plugins') {
      updates.inherit_check_plugins = true;
      updates.inherit_check_plugin_params = true;
    } else if (field === 'skip_parse_views') {
      updates.inherit_skip_parse_views = true;
    } else if (field === 'liberty_parse_filter') {
      updates.inherit_liberty_parse_filter = true;
    } else if (field === 'initial_delivery_tail') {
      updates.inherit_initial_delivery_tail = true;
    }
    _submitLibraryConfigUpdates(updates, '已恢复默认策略。');
  };

  function _submitLibraryConfigUpdates(updates, customBanner) {
    var drawer = document.getElementById('lib-config-drawer');
    var status = document.getElementById('lib-cfg-status');
    var saveBtn = document.getElementById('lib-cfg-save-btn');
    var vendor = drawer.getAttribute('data-vendor');
    var library = drawer.getAttribute('data-library');
    var csrf = drawer.getAttribute('data-csrf');

    _lib.saving = true;
    if (saveBtn) saveBtn.disabled = true;
    if (status) { status.textContent = '正在校验并保存…'; status.className = 'text-xs muted'; }

    fetch('/api/v1/config', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: JSON.stringify({ vendor: vendor, library: library, updates: updates })
    })
      .then(function(r) { return r.json().then(function(j) { return { ok: r.ok, data: j }; }); })
      .then(function(res) {
        _lib.saving = false;
        if (saveBtn) saveBtn.disabled = false;
        if (!res.ok) {
          if (status) { status.textContent = '保存失败：' + (res.data && res.data.error || '校验未通过'); status.className = 'text-xs bad-text'; }
          return;
        }
        var ipChanged = (JSON.stringify(_lib.data.ip_list) !== JSON.stringify(res.data.ip_list))
          || (_lib.data.ip_type !== res.data.ip_type);
        var before = _lib.data.effective || {};
        var after = res.data.effective || {};
        var previewChanged = !deepEqual(before.liberty_parse_filter, after.liberty_parse_filter)
          || !deepEqual(before.skip_parse_views, after.skip_parse_views)
          || !deepEqual(before.check_plugins, after.check_plugins)
          || !deepEqual(before.plugin_params, after.plugin_params);
        _lib.data = res.data;
        renderDrawer();
        if (status) {
          status.textContent = customBanner || '单库配置已保存并生效。';
          status.className = 'text-xs ok-text';
        }
        if (ipChanged || previewChanged) {
          setTimeout(function() { location.reload(); }, 700);
        }
      })
      .catch(function(err) {
        _lib.saving = false;
        if (saveBtn) saveBtn.disabled = false;
        if (status) { status.textContent = '网络错误：' + (err.message || err); status.className = 'text-xs bad-text'; }
      });
  }

  window.saveLibraryConfigDrawer = function() {
    if (_lib.saving || !_lib.data) return;
    var d = _lib.data;
    var inh = d.inherited || d.workspace_defaults || {};
    var status = document.getElementById('lib-cfg-status');
    var updates = {};

    if (_lib.tab === 'identity') {
      updates.ip_type = (document.getElementById('lcfg-ip-type').value || '').trim() || null;
      updates.ip_list = parseTokens(document.getElementById('lcfg-ip-list').value);
      var tRaw = (document.getElementById('lcfg-tail-val').value || '').trim();
      var tVal = tRaw === '' ? 0 : parseInt(tRaw, 10);
      var inhTail = inh.initial_delivery_tail == null ? 0 : inh.initial_delivery_tail;
      if (tVal === inhTail && !(d.overrides && d.overrides.has_initial_delivery_tail)) {
        // unchanged inherited value — leave untouched
      } else if (tVal === inhTail) {
        updates.inherit_initial_delivery_tail = true;
      } else {
        updates.initial_delivery_tail = tVal;
      }
    } else {
      // Tab: policy
      var formEl = document.getElementById('lib-cfg-form');
      var checkedPlugins = Array.prototype.slice.call(formEl.querySelectorAll('input[name="cfg_plugin"]:checked')).map(function(el) { return el.value; });
      if (!checkedPlugins.length) {
        if (status) { status.textContent = '请至少保留一个启用的检查规则。'; status.className = 'text-xs bad-text'; }
        return;
      }
      var inhPlugins = inh.check_plugins || [];
      var inhSet = new Set(inhPlugins);
      var chkSet = new Set(checkedPlugins);
      var samePlugins = checkedPlugins.length === inhPlugins.length && checkedPlugins.every(function(p) { return inhSet.has(p); });
      if (samePlugins) {
        if (d.overrides && d.overrides.has_check_plugins) updates.inherit_check_plugins = true;
      } else {
        var addedRelativeToInh = checkedPlugins.filter(function(p) { return !inhSet.has(p); });
        var removedRelativeToInh = inhPlugins.filter(function(p) { return !chkSet.has(p); });
        if (!addedRelativeToInh.length && removedRelativeToInh.length) {
          updates.check_plugins = { enabled: null, disabled: removedRelativeToInh };
        } else {
          updates.check_plugins = { enabled: checkedPlugins, disabled: [] };
        }
      }

      // Structured plugin params delta relative to inherited (preserving non-schema custom keys)
      var inhParams = inh.plugin_params || {};
      var effParams = (d.effective && d.effective.plugin_params) || {};
      var overrideParams = {};
      (d.available_plugins || []).forEach(function(p) {
        var parentP = inhParams[p.name] || {};
        var curP = effParams[p.name] || {};
        if ((p.param_schema || []).length) {
          var col = collectParamFields(p, formEl, curP) || {};
          if (!deepEqual(col, parentP)) {
            overrideParams[p.name] = col;
          }
        } else if (!deepEqual(curP, parentP)) {
          overrideParams[p.name] = deepClone(curP);
        }
      });
      if (!Object.keys(overrideParams).length) {
        if (d.overrides && d.overrides.has_check_plugin_params) updates.inherit_check_plugin_params = true;
      } else {
        updates.check_plugin_params = overrideParams;
      }

      // Skip parse views
      var spv = Array.prototype.slice.call(formEl.querySelectorAll('#lcfg-spv-box input[name="cfg_spv"]:checked')).map(function(el) { return el.value; }).sort();
      var inhSpv = (inh.skip_parse_views || []).slice().sort();
      if (deepEqual(spv, inhSpv)) {
        if (d.overrides && d.overrides.has_skip_parse_views) updates.inherit_skip_parse_views = true;
      } else {
        updates.skip_parse_views = spv;
      }

      // Liberty sampling
      var lfMode = (document.getElementById('lcfg-lf-mode') || {}).value || 'inherit';
      if (lfMode === 'inherit') {
        if (d.overrides && d.overrides.has_liberty_parse_filter) updates.inherit_liberty_parse_filter = true;
      } else if (lfMode === 'disable') {
        updates.liberty_parse_filter = null;
      } else {
        var thRaw = (document.getElementById('lcfg-lf-threshold').value || '').trim();
        var mxRaw = (document.getElementById('lcfg-lf-max').value || '').trim();
        var thVal = thRaw ? parseInt(thRaw, 10) : null;
        updates.liberty_parse_filter = {
          enabled: thVal !== null && thVal > 0,
          threshold: thVal,
          keywords: parseTokens(document.getElementById('lcfg-lf-kw').value),
          exclude_keywords: parseTokens(document.getElementById('lcfg-lf-excl').value),
          max_selected: mxRaw ? parseInt(mxRaw, 10) : null,
          fallback: document.getElementById('lcfg-lf-fb').value || 'first_n'
        };
      }
    }

    if (!Object.keys(updates).length) {
      if (status) { status.textContent = '当前配置未发生变更。'; status.className = 'text-xs muted'; }
      return;
    }
    _submitLibraryConfigUpdates(updates);
  };

  var configDrawer = document.getElementById('lib-config-drawer');
  if (configDrawer) {
    configDrawer.addEventListener('close', function() {
      if (_lib.opener) _lib.opener.focus();
    });
    configDrawer.addEventListener('click', function(e) {
      if (e.target === configDrawer && e.clientX < configDrawer.getBoundingClientRect().left) configDrawer.close();
    });
    configDrawer.addEventListener('keydown', function(e) {
      if (e.key !== 'Tab') return;
      var controls = Array.from(configDrawer.querySelectorAll('button, select, input, textarea, a[href]'))
        .filter(function(el) { return !el.disabled && el.tabIndex >= 0 && el.getClientRects().length; });
      var first = controls[0], last = controls[controls.length - 1];
      if (e.shiftKey ? document.activeElement === first : document.activeElement === last) {
        e.preventDefault();
        (e.shiftKey ? last : first).focus();
      }
    });
  }
})();

