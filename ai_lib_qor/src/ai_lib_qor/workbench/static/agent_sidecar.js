/* Collapsible QoR Quality Review Advisor Sidecar + Shared Sessions + Review Notes + Inline View Pairing */
(function () {
  'use strict';

  var state = {
    domMounted: false,
    status: null,
    retentionLimit: 20,
    playbooks: [],
    sessions: [],
    currentSessionId: null,
    history: [],
    abortCtrl: null,
  };

  function getCsrf() {
    if (window.AiLib && window.AiLib.csrfToken) return window.AiLib.csrfToken();
    var m = document.querySelector('meta[name="csrf-token"]');
    return m ? m.getAttribute('content') || '' : '';
  }

  function getPageCtx() {
    return window.__AI_LIB_CONTEXT__ || {};
  }

  function el(id) {
    return document.getElementById(id);
  }

  function escHtml(str) {
    if (window.AiLib && window.AiLib.escHtml) return window.AiLib.escHtml(str);
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function ensureSidecarDom() {
    if (state.domMounted) return;
    var panel = el('agent-sidecar');
    if (!panel) return;
    panel.innerHTML =
      '<div class="agent-sidecar-head">' +
        '<div class="agent-sidecar-title-wrap">' +
          '<strong class="agent-sidecar-title">QoR 质量审查顾问</strong>' +
          '<span id="agent-mode-pill" class="agent-mode-pill is-offline">离线审查</span>' +
        '</div>' +
        '<div class="agent-head-actions">' +
          '<select id="agent-playbook-select" class="agent-select-xs" aria-label="选择审查剧本" title="从 skills/ 与 work/skills/ 自动加载"></select>' +
          '<button type="button" class="ghost btn-xs" onclick="closeAgentSidecar()" aria-label="收起审查顾问侧边栏">收起</button>' +
        '</div>' +
      '</div>' +
      '<div class="agent-tabs" role="tablist" aria-label="顾问功能切换">' +
        '<button type="button" class="agent-tab is-active" data-agent-tab="chat" role="tab" aria-selected="true" onclick="switchAgentTab(\'chat\')">质量审查</button>' +
        '<button type="button" class="agent-tab" data-agent-tab="config" role="tab" aria-selected="false" onclick="switchAgentTab(\'config\')">模型配置</button>' +
      '</div>' +
      '<div id="agent-ctx-banner" class="agent-ctx-banner" hidden></div>' +
      '<section id="agent-pane-chat" class="agent-pane is-active" role="tabpanel">' +
        '<div class="agent-session-bar">' +
          '<select id="agent-session-select" class="agent-session-select" aria-label="共享历史会话" onchange="selectAgentSession(this.value)">' +
            '<option value="">新建审查会话…</option>' +
          '</select>' +
          '<button type="button" id="agent-new-session-btn" class="secondary btn-xs" onclick="startNewAgentSession()">+ 新对话</button>' +
          '<span id="agent-retention-pill" class="muted text-xs" title="可在工作区 path_sources.json 的 workbench.agent_session_retention 调整">保留 20 条</span>' +
        '</div>' +
        '<div id="agent-messages" class="agent-messages"></div>' +
        '<div id="agent-qor-chips" class="agent-qor-chips" aria-label="QoR 快捷审查入口"></div>' +
        '<form id="agent-chat-form" class="agent-chat-form" style="border-top:none;padding-top:8px" onsubmit="submitAgentChat(event)">' +
          '<textarea id="agent-chat-input" class="agent-textarea" rows="2" placeholder="输入 QoR 质量审查、报告讲解或脚本模板微调问题…"></textarea>' +
          '<div class="agent-chat-actions">' +
            '<span class="muted text-xs">会话按库共享 · 关键结论可存为审查纪要</span>' +
            '<div class="toolbar-group">' +
              '<button type="button" id="agent-stop-btn" class="danger-ghost btn-xs" hidden onclick="abortAgentChat()">停止</button>' +
              '<button type="submit" id="agent-send-btn" class="btn-xs">发送</button>' +
            '</div>' +
          '</div>' +
        '</form>' +
      '</section>' +
      '<section id="agent-pane-config" class="agent-pane" role="tabpanel" hidden>' +
        '<form id="agent-config-form" class="agent-config-form" onsubmit="saveAgentProviderConfig(event)">' +
          '<p class="muted text-xs" style="margin:0 0 10px">配置保存在 <code>work/agent_config.json</code>（权限 0600，已加入 <code>.gitignore</code>）。推荐优先填写环境变量名（<code>api_key_env</code>）避免落盘明文密钥；未配置时自动降级离线确定性快诊。</p>' +
          '<label class="agent-field"><span>协议类型</span><select id="agent-cfg-provider"><option value="openai_compat">OpenAI 兼容（vLLM / Ollama / 内网网关）</option><option value="anthropic">Anthropic Messages API</option></select></label>' +
          '<label class="agent-field"><span>API Base URL</span><input id="agent-cfg-baseurl" type="url" placeholder="http://127.0.0.1:8000/v1"></label>' +
          '<label class="agent-field"><span>模型名（Model）</span><input id="agent-cfg-model" type="text" placeholder="qwen2.5-coder-32b"></label>' +
          '<label class="agent-field"><span>API Key 环境变量名（推荐）</span><input id="agent-cfg-keyenv" type="text" placeholder="例如 INTERNAL_LLM_API_KEY"></label>' +
          '<label class="agent-field"><span>或直接填 API Key（留空保持不变）</span><input id="agent-cfg-apikey" type="password" autocomplete="off" placeholder="留空表示不修改或使用环境变量"></label>' +
          '<label class="agent-check"><input id="agent-cfg-nokey" type="checkbox"><span>允许无 Key 调用（适用于内网免鉴权 vLLM / Ollama）</span></label>' +
          '<div class="agent-row-actions"><button type="submit" class="btn-xs">保存配置</button><span id="agent-cfg-msg" class="muted text-xs"></span></div>' +
        '</form>' +
      '</section>';
    state.domMounted = true;
    resetMessagesWelcome();
  }

  function resetMessagesWelcome() {
    var box = el('agent-messages');
    if (!box) return;
    box.innerHTML =
      '<div class="agent-msg is-system">面向 IP/库准入质量闸门：可讲解当前报告、沉淀团队 Skill（work/skills/）或微调 EDA 脚本模板（work/script_templates/）。Web 机不执行外部 EDA 工具；任何写盘须人工确认且绝不代签。</div>';
  }

  function renderPlaybooksUi(playbooks) {
    state.playbooks = Array.isArray(playbooks) ? playbooks : [];
    var sel = el('agent-playbook-select');
    var chips = el('agent-qor-chips');
    if (sel) {
      var prevVal = sel.value;
      sel.innerHTML = '';
      state.playbooks.forEach(function (pb) {
        var opt = document.createElement('option');
        opt.value = pb.id;
        opt.textContent = (pb.title || pb.id) + (pb.source === 'workspace' ? ' [工作区]' : '');
        if (pb.summary) opt.title = pb.summary;
        sel.appendChild(opt);
      });
      if (prevVal && state.playbooks.some(function (p) { return p.id === prevVal; })) {
        sel.value = prevVal;
      }
    }
    if (chips) {
      chips.innerHTML = '';
      state.playbooks.forEach(function (pb) {
        if (!pb.quick_prompt) return;
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'agent-qor-chip';
        btn.setAttribute('data-qor-playbook', pb.id);
        btn.textContent = pb.title || pb.id;
        if (pb.summary) btn.title = pb.summary;
        btn.addEventListener('click', function () {
          window.runQorAction(pb.id, pb.quick_prompt);
        });
        chips.appendChild(btn);
      });
    }
  }

  function appendMsg(cls, text) {
    var box = el('agent-messages');
    if (!box) return null;
    var div = document.createElement('div');
    div.className = 'agent-msg ' + cls;
    div.textContent = text || '';
    box.appendChild(div);
    box.scrollTop = box.scrollHeight;
    return div;
  }

  function attachSaveNoteAction(assistantDiv, getContentFn, getEvidenceFn) {
    var ctx = getPageCtx();
    if (!assistantDiv || !ctx.vendor || !ctx.library) return;
    var wrap = document.createElement('div');
    wrap.className = 'agent-msg-wrap';
    assistantDiv.parentNode.insertBefore(wrap, assistantDiv);
    wrap.appendChild(assistantDiv);

    var foot = document.createElement('div');
    foot.className = 'agent-msg-foot';
    var saveBtn = document.createElement('button');
    saveBtn.type = 'button';
    saveBtn.className = 'ghost btn-xs js-save-review-note-btn';
    saveBtn.textContent = '存为本版审查纪要';
    var hint = document.createElement('span');
    hint.className = 'muted text-xs';
    foot.appendChild(saveBtn);
    foot.appendChild(hint);
    wrap.appendChild(foot);

    saveBtn.addEventListener('click', function () {
      var existingForm = wrap.querySelector('.agent-note-form');
      if (existingForm) {
        existingForm.remove();
        return;
      }
      var contentText = (getContentFn() || '').trim();
      var defaultTitle = (ctx.revision ? (ctx.revision + ' · ') : '') + (contentText.split('\n')[0].replace(/^#+\s*/, '').slice(0, 40) || 'QoR 审查纪要');
      var form = document.createElement('div');
      form.className = 'agent-note-form';
      form.innerHTML =
        '<div class="agent-note-form-row">' +
          '<input type="text" class="js-rn-title" style="flex:1;min-width:140px" placeholder="纪要标题" value="' + escHtml(defaultTitle) + '">' +
          '<select class="js-rn-tag" aria-label="结论标签">' +
            '<option value="CONDITIONAL">需复核/条件放行</option>' +
            '<option value="GO">建议放行</option>' +
            '<option value="HOLD">建议拦截</option>' +
            '<option value="INFO">审查备忘</option>' +
          '</select>' +
        '</div>' +
        '<div class="agent-note-form-row">' +
          '<input type="text" class="js-rn-author" style="width:120px" placeholder="记录人" value="engineer">' +
          '<button type="button" class="btn-xs js-rn-submit">确认保存纪要</button>' +
          '<button type="button" class="ghost btn-xs js-rn-cancel">取消</button>' +
        '</div>';
      wrap.appendChild(form);
      form.querySelector('.js-rn-cancel').addEventListener('click', function () { form.remove(); });
      form.querySelector('.js-rn-submit').addEventListener('click', function () {
        var subBtn = form.querySelector('.js-rn-submit');
        subBtn.disabled = true;
        fetch('/api/v1/agent/review-notes', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': getCsrf() },
          body: JSON.stringify({
            vendor: ctx.vendor,
            library: ctx.library,
            business_ip: ctx.business_ip || null,
            revision: ctx.revision || null,
            check_name: ctx.check_name || null,
            playbook: el('agent-playbook-select') ? el('agent-playbook-select').value : null,
            verdict_tag: form.querySelector('.js-rn-tag').value,
            title: form.querySelector('.js-rn-title').value.trim(),
            content_md: contentText,
            evidence_refs: getEvidenceFn() || [],
            source_session_id: state.currentSessionId,
            saved_by: form.querySelector('.js-rn-author').value.trim() || 'engineer',
          }),
        })
          .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, data: d }; }); })
          .then(function (res) {
            if (!res.ok) {
              subBtn.disabled = false;
              hint.textContent = '保存失败：' + (res.data.error || '未知错误');
              return;
            }
            form.remove();
            saveBtn.disabled = true;
            saveBtn.textContent = '已存为本版审查纪要';
            hint.textContent = '已写入 log/review_notes.jsonl';
          })
          .catch(function (err) {
            subBtn.disabled = false;
            hint.textContent = '保存异常：' + err;
          });
      });
    });
  }

  function appendToolCard(toolName, argsObj) {
    var box = el('agent-messages');
    if (!box) return null;
    var det = document.createElement('details');
    det.className = 'agent-tool-card';
    var sum = document.createElement('summary');
    sum.textContent = 'Tool: ' + toolName;
    var pre = document.createElement('pre');
    pre.textContent = 'Args: ' + JSON.stringify(argsObj || {}, null, 2);
    det.appendChild(sum);
    det.appendChild(pre);
    box.appendChild(det);
    box.scrollTop = box.scrollHeight;
    return { det: det, pre: pre };
  }

  function renderProposalCard(container, proposal, preview) {
    var conflict = Boolean(preview && preview.fingerprint_conflict);
    var already = Boolean(preview && preview.already_applied);
    var box = document.createElement('div');
    box.className = 'agent-preview-box' + (conflict ? ' is-conflict' : '');
    var itemsHtml = (preview.diff_preview || [])
      .map(function (d) {
        var diffHtml = d.unified_diff ? ('<pre class="agent-diff-pre">' + escHtml(d.unified_diff) + '</pre>') : '';
        return '<li>' + escHtml(d.summary) + (d.reason ? ' — ' + escHtml(d.reason) : '') + diffHtml + '</li>';
      })
      .join('');
    box.innerHTML =
      '<div><strong>提案预览：</strong><code>' + escHtml(preview.proposal_id) + '</code> (' + escHtml(preview.target_kind) + ')</div>' +
      '<div>理由：' + escHtml(preview.rationale) + '</div>' +
      '<ul style="margin:2px 0 4px 16px;padding:0">' + itemsHtml + '</ul>' +
      '<div class="text-xs">CAS 指纹：期望 <code>' + escHtml(preview.expected_fingerprint) + '</code> / 当前 <code>' + escHtml(preview.live_fingerprint) + '</code>' +
      (conflict ? ' <strong style="color:#b91c1c">（已漂移，请刷新）</strong>' : (already ? ' <strong>（已执行过，幂等跳过）</strong>' : ' <strong style="color:#15803d">（匹配，可确认）</strong>')) +
      '</div>';

    if (preview.can_apply) {
      var btnRow = document.createElement('div');
      btnRow.className = 'agent-row-actions';
      var statusSpan = document.createElement('span');
      statusSpan.className = 'muted text-xs';

      function doApply(withRecheck) {
        btnRow.querySelectorAll('button').forEach(function (b) { b.disabled = true; });
        statusSpan.textContent = withRecheck ? '正在落盘并提交内置重查…' : '正在落盘…';
        var ctx = getPageCtx();
        fetch('/api/v1/agent/proposals/apply', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': getCsrf() },
          body: JSON.stringify({
            proposal: proposal,
            confirmed: true,
            run_recheck: Boolean(withRecheck),
            revision: ctx.revision || null,
          }),
        })
          .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, status: r.status, data: d }; }); })
          .then(function (res) {
            if (!res.ok) {
              btnRow.querySelectorAll('button').forEach(function (b) { b.disabled = false; });
              statusSpan.textContent = '失败：' + (res.data.error || ('HTTP ' + res.status));
              return;
            }
            if (res.data.target_kind === 'workspace_skill') {
              loadAgentStatus();
            }
            if (res.data.recheck_job && res.data.recheck_job.job_id) {
              statusSpan.textContent = '已落盘并启动内置重查（' + res.data.recheck_job.revision + '）';
              if (typeof window.openJobPanel === 'function') {
                window.openJobPanel(res.data.recheck_job.job_id);
              }
            } else {
              statusSpan.textContent = '已落盘（' + res.data.status + '）';
            }
          })
          .catch(function (err) {
            btnRow.querySelectorAll('button').forEach(function (b) { b.disabled = false; });
            statusSpan.textContent = '请求异常：' + err;
          });
      }

      var applyBtn = document.createElement('button');
      applyBtn.type = 'button';
      applyBtn.className = 'btn-xs';
      applyBtn.textContent = '确认落盘';
      applyBtn.addEventListener('click', function () { doApply(false); });
      btnRow.appendChild(applyBtn);

      if (preview.supports_recheck) {
        var recheckBtn = document.createElement('button');
        recheckBtn.type = 'button';
        recheckBtn.className = 'secondary btn-xs';
        recheckBtn.textContent = '确认落盘并重跑检查';
        recheckBtn.addEventListener('click', function () { doApply(true); });
        btnRow.appendChild(recheckBtn);
      }

      btnRow.appendChild(statusSpan);
      box.appendChild(btnRow);
    }
    container.appendChild(box);
  }

  function renderSessionSelect() {
    var sel = el('agent-session-select');
    var retPill = el('agent-retention-pill');
    if (retPill) retPill.textContent = '保留 ' + state.retentionLimit + ' 条';
    if (!sel) return;
    sel.innerHTML = '';
    var newOpt = document.createElement('option');
    newOpt.value = '';
    newOpt.textContent = state.sessions.length ? ('+ 新建对话（共享历史 ' + state.sessions.length + ' 条）') : '新建审查会话…';
    sel.appendChild(newOpt);
    state.sessions.forEach(function (s) {
      var opt = document.createElement('option');
      opt.value = s.session_id;
      var ts = (s.updated_at || '').slice(5, 16).replace('T', ' ');
      var rawTitle = s.title || s.session_id;
      var shortTitle = rawTitle.length > 22 ? (rawTitle.slice(0, 22) + '…') : rawTitle;
      opt.textContent = shortTitle + (ts ? (' · ' + ts) : '');
      opt.title = rawTitle;
      sel.appendChild(opt);
    });
    sel.value = state.currentSessionId || '';
  }

  function loadSessionsList(autoOpenLatest) {
    var ctx = getPageCtx();
    var params = [];
    if (ctx.vendor && ctx.library) {
      params.push('vendor=' + encodeURIComponent(ctx.vendor));
      params.push('library=' + encodeURIComponent(ctx.library));
      if (ctx.business_ip) params.push('ip=' + encodeURIComponent(ctx.business_ip));
    }
    var url = '/api/v1/agent/sessions' + (params.length ? ('?' + params.join('&')) : '');
    return fetch(url)
      .then(function (r) { return r.json(); })
      .then(function (data) {
        state.sessions = Array.isArray(data.sessions) ? data.sessions : [];
        if (data.retention_limit) state.retentionLimit = data.retention_limit;
        renderSessionSelect();
        if (autoOpenLatest && !state.currentSessionId && state.sessions.length > 0 && state.history.length === 0) {
          return window.selectAgentSession(state.sessions[0].session_id);
        }
      })
      .catch(function () {});
  }

  window.startNewAgentSession = function () {
    state.currentSessionId = null;
    state.history = [];
    resetMessagesWelcome();
    renderSessionSelect();
  };

  window.selectAgentSession = function (sessionId) {
    if (!sessionId) {
      window.startNewAgentSession();
      return Promise.resolve();
    }
    var ctx = getPageCtx();
    var params = [];
    if (ctx.vendor && ctx.library) {
      params.push('vendor=' + encodeURIComponent(ctx.vendor));
      params.push('library=' + encodeURIComponent(ctx.library));
    }
    var url = '/api/v1/agent/sessions/' + encodeURIComponent(sessionId) + (params.length ? ('?' + params.join('&')) : '');
    return fetch(url)
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data || data.error) return;
        state.currentSessionId = data.session_id;
        state.history = Array.isArray(data.history) ? data.history : [];
        var box = el('agent-messages');
        if (box) box.innerHTML = '';
        (data.turns || []).forEach(function (t) {
          if (t.role === 'user') {
            appendMsg('is-user', t.content);
          } else if (t.role === 'assistant') {
            (t.tool_calls || []).forEach(function (tc) {
              appendToolCard(tc.tool, tc.args);
            });
            var aDiv = appendMsg('is-assistant', t.content);
            attachSaveNoteAction(aDiv, function () { return t.content || ''; }, function () { return t.evidence_refs || []; });
            (t.proposals || []).forEach(function (p) {
              if (p.proposal && p.preview && box) renderProposalCard(box, p.proposal, p.preview);
            });
          }
        });
        renderSessionSelect();
      })
      .catch(function () {});
  };

  function loadAgentStatus() {
    return fetch('/api/v1/agent/status')
      .then(function (r) { return r.json(); })
      .then(function (data) {
        state.status = data.agent || {};
        if (data.retention_limit) state.retentionLimit = data.retention_limit;
        renderPlaybooksUi(data.playbooks || []);
        var pill = el('agent-mode-pill');
        if (pill) {
          var live = state.status.mode === 'live';
          pill.textContent = live ? ('在线 · ' + (state.status.model || 'LLM')) : '离线审查';
          pill.className = 'agent-mode-pill ' + (live ? 'is-live' : 'is-offline');
        }
        if (el('agent-cfg-provider') && state.status.provider) el('agent-cfg-provider').value = state.status.provider;
        if (el('agent-cfg-model') && state.status.model) el('agent-cfg-model').value = state.status.model;
        if (el('agent-cfg-nokey')) el('agent-cfg-nokey').checked = Boolean(state.status.allow_no_key);
      })
      .catch(function () {});
  }

  function renderContextBanner() {
    var ctx = getPageCtx();
    var banner = el('agent-ctx-banner');
    if (!banner) return;
    if (ctx.vendor && ctx.library) {
      banner.hidden = false;
      var parts = [ctx.vendor + ' / ' + ctx.library];
      if (ctx.business_ip) parts.push('IP=' + ctx.business_ip);
      if (ctx.revision) parts.push('Rev=' + ctx.revision);
      if (ctx.check_name) parts.push('报告=' + ctx.check_name);
      banner.textContent = '当前上下文：' + parts.join(' · ');
    } else {
      banner.hidden = true;
    }
  }

  function _syncSidecarExpanded(isOpen) {
    var btn = el('agent-sidecar-toggle-btn');
    if (btn) btn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
  }

  window.toggleAgentSidecar = function () {
    var panel = el('agent-sidecar');
    if (!panel) return;
    if (panel.hidden) {
      ensureSidecarDom();
      panel.hidden = false;
      _syncSidecarExpanded(true);
      renderContextBanner();
      loadAgentStatus();
      loadSessionsList(true);
    } else {
      panel.hidden = true;
      _syncSidecarExpanded(false);
    }
  };

  window.openAdvisorForCurrentReport = function () {
    var panel = el('agent-sidecar');
    if (!panel) return;
    ensureSidecarDom();
    panel.hidden = false;
    _syncSidecarExpanded(true);
    renderContextBanner();
    loadAgentStatus();
    loadSessionsList(false);
    window.runQorAction('release-signoff-review', '请结合当前打开的检查报告，逐项讲解异常原因、实质变更与放行建议。');
  };

  window.closeAgentSidecar = function () {
    var panel = el('agent-sidecar');
    if (panel) panel.hidden = true;
    _syncSidecarExpanded(false);
  };

  window.switchAgentTab = function (tabName) {
    ['chat', 'config'].forEach(function (t) {
      var pane = el('agent-pane-' + t);
      if (pane) pane.hidden = (t !== tabName);
    });
    document.querySelectorAll('.agent-tab').forEach(function (btn) {
      var active = btn.getAttribute('data-agent-tab') === tabName;
      btn.classList.toggle('is-active', active);
      btn.setAttribute('aria-selected', active ? 'true' : 'false');
    });
  };

  window.saveAgentProviderConfig = function (ev) {
    ev.preventDefault();
    var msg = el('agent-cfg-msg');
    if (msg) msg.textContent = '保存中…';
    var payload = {
      provider: el('agent-cfg-provider').value,
      base_url: el('agent-cfg-baseurl').value.trim(),
      model: el('agent-cfg-model').value.trim(),
      api_key_env: el('agent-cfg-keyenv').value.trim(),
      allow_no_key: Boolean(el('agent-cfg-nokey').checked),
    };
    var rawKey = el('agent-cfg-apikey').value.trim();
    if (rawKey) payload.api_key = rawKey;
    fetch('/api/v1/agent/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': getCsrf() },
      body: JSON.stringify(payload),
    })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, data: d }; }); })
      .then(function (res) {
        if (!res.ok) {
          if (msg) msg.textContent = '保存失败：' + (res.data.error || '未知错误');
          return;
        }
        el('agent-cfg-apikey').value = '';
        if (msg) msg.textContent = '已保存（模式：' + (res.data.agent && res.data.agent.mode) + '）';
        loadAgentStatus();
      })
      .catch(function (err) {
        if (msg) msg.textContent = '请求异常：' + err;
      });
  };

  window.runQorAction = function (playbookId, promptText) {
    var sel = el('agent-playbook-select');
    if (sel && playbookId) sel.value = playbookId;
    var inp = el('agent-chat-input');
    if (inp) inp.value = promptText || '请评估当前版本的 QoR 质量。';
    submitAgentChat({ preventDefault: function () {} });
  };

  window.abortAgentChat = function () {
    if (state.abortCtrl) {
      state.abortCtrl.abort();
      state.abortCtrl = null;
    }
  };

  window.submitAgentChat = function (ev) {
    if (ev && ev.preventDefault) ev.preventDefault();
    var inp = el('agent-chat-input');
    var text = (inp ? inp.value : '').trim();
    if (!text) return;
    if (inp) inp.value = '';
    appendMsg('is-user', text);

    var sendBtn = el('agent-send-btn');
    var stopBtn = el('agent-stop-btn');
    if (sendBtn) sendBtn.disabled = true;
    if (stopBtn) stopBtn.hidden = false;

    state.abortCtrl = new AbortController();
    var assistantDiv = null;
    var assistantText = '';
    var evidenceRefs = [];
    var lastToolCard = null;

    fetch('/api/v1/agent/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': getCsrf() },
      signal: state.abortCtrl.signal,
      body: JSON.stringify({
        message: text,
        session_id: state.currentSessionId,
        context: getPageCtx(),
        history: state.history.slice(-10),
        playbook: el('agent-playbook-select') ? el('agent-playbook-select').value : 'release-signoff-review',
      }),
    })
      .then(function (resp) {
        if (!resp.ok) {
          return resp.json().then(function (d) { throw new Error(d.error || ('HTTP ' + resp.status)); });
        }
        var reader = resp.body.getReader();
        var decoder = new TextDecoder('utf-8');
        var buf = '';

        function pump() {
          return reader.read().then(function (chunk) {
            if (chunk.done) return;
            buf += decoder.decode(chunk.value, { stream: true });
            var frames = buf.split('\n\n');
            buf = frames.pop();
            frames.forEach(function (frame) {
              var dataLines = frame.split('\n').filter(function (l) { return l.indexOf('data:') === 0; });
              if (!dataLines.length) return;
              var jsonStr = dataLines.map(function (l) { return l.slice(5).trim(); }).join('\n');
              var obj;
              try { obj = JSON.parse(jsonStr); } catch (e) { return; }
              if (obj.event === 'delta' && obj.text) {
                if (!assistantDiv) assistantDiv = appendMsg('is-assistant', '');
                assistantText += obj.text;
                assistantDiv.textContent = assistantText;
                var box = el('agent-messages');
                if (box) box.scrollTop = box.scrollHeight;
              } else if (obj.event === 'tool_call') {
                lastToolCard = appendToolCard(obj.tool, obj.args);
              } else if (obj.event === 'tool_result' && lastToolCard) {
                lastToolCard.pre.textContent += '\n\nResult: ' + JSON.stringify(obj.result, null, 2);
              } else if (obj.event === 'proposal') {
                var mbox = el('agent-messages');
                if (mbox) renderProposalCard(mbox, obj.proposal, obj.preview);
              } else if (obj.event === 'error') {
                appendMsg('is-error', '错误：' + (obj.error || '未知异常'));
              } else if (obj.event === 'done') {
                if (Array.isArray(obj.evidence_refs)) evidenceRefs = obj.evidence_refs;
                if (obj.session_id) state.currentSessionId = obj.session_id;
                if (obj.retention_limit) state.retentionLimit = obj.retention_limit;
                if (assistantText) {
                  state.history.push({ role: 'user', content: text });
                  state.history.push({ role: 'assistant', content: assistantText });
                  attachSaveNoteAction(assistantDiv, function () { return assistantText; }, function () { return evidenceRefs; });
                }
                loadSessionsList(false);
              }
            });
            return pump();
          });
        }
        return pump();
      })
      .catch(function (err) {
        if (err && err.name === 'AbortError') {
          appendMsg('is-system', '已手动停止生成。');
        } else {
          appendMsg('is-error', '请求失败：' + (err && err.message ? err.message : err));
        }
      })
      .finally(function () {
        state.abortCtrl = null;
        if (sendBtn) sendBtn.disabled = false;
        if (stopBtn) stopBtn.hidden = true;
      });
  };

  /* Inline view_pairing.json confirmation directly inside check_rules.html findings */
  window.confirmInlineViewPairing = function (btn, vendor, library, libertyPath, lefPath) {
    if (!btn || !vendor || !library || !libertyPath || !lefPath) return;
    btn.disabled = true;
    var origText = btn.textContent;
    btn.textContent = '保存配对中…';
    var ctx = getPageCtx();
    fetch('/api/v1/view-pairing', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': getCsrf() },
      body: JSON.stringify({
        vendor: vendor,
        library: library,
        business_ip: ctx.business_ip || null,
        action: 'confirm',
        liberty: { match_by: 'exact', value: libertyPath },
        lef: { match_by: 'exact', value: lefPath },
        reason: '检查结果行内人工确认 LEF↔Liberty 配对',
      }),
    })
      .then(function (r) { return r.json().then(function (d) { return { ok: r.ok, data: d }; }); })
      .then(function (res) {
        if (!res.ok) {
          btn.disabled = false;
          btn.textContent = origText;
          alert('保存配对失败：' + (res.data.error || '未知错误'));
          return;
        }
        btn.textContent = '已固化到 view_pairing.json（重跑检查生效）';
      })
      .catch(function (err) {
        btn.disabled = false;
        btn.textContent = origText;
        alert('保存配对异常：' + err);
      });
  };
})();
