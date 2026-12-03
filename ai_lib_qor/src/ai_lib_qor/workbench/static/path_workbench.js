/* Shared client interactions, accessible keyboard navigation, confirm modal, and async job monitor */

/* Reusable Accessible Confirmation Modal (uses native <dialog> when supported) */
var _confirmResolver = null;
function openConfirmDialog(title, message, confirmLabel, tone) {
  var dlg = document.getElementById('confirm-dialog');
  if (!dlg || typeof dlg.showModal !== 'function') {
    return Promise.resolve(window.confirm(message || title));
  }
  var titleEl = document.getElementById('confirm-title');
  var msgEl = document.getElementById('confirm-message');
  var okBtn = document.getElementById('confirm-ok-btn');
  var cancelBtn = document.getElementById('confirm-cancel-btn');
  if (titleEl) titleEl.textContent = title || '确认操作';
  if (msgEl) msgEl.textContent = message || '';
  if (okBtn) {
    okBtn.textContent = confirmLabel || '确认继续';
    okBtn.className = (tone === 'primary' ? 'btn-sm' : 'danger btn-sm');
  }
  return new Promise(function(resolve) {
    _confirmResolver = resolve;
    function finish(accepted) {
      if (dlg.open) dlg.close();
      var r = _confirmResolver;
      _confirmResolver = null;
      if (r) r(accepted);
    }
    okBtn.onclick = function() { finish(true); };
    cancelBtn.onclick = function() { finish(false); };
    dlg.oncancel = function(ev) { ev.preventDefault(); finish(false); };
    dlg.showModal();
  });
}

/* Form submission interceptor: confirmation modal + progressive-enhancement async job runner */
document.addEventListener('submit', function(e) {
  var form = e.target;
  if (!form || !form.method || form.method.toLowerCase() !== 'post') return;

  var confirmMsg = form.getAttribute('data-confirm');
  if (!confirmMsg && form.getAttribute('data-confirm-action') === 'acceptance') {
    var actSel = form.querySelector('select[name="action"]');
    if (actSel && actSel.value === 'rollback') {
      confirmMsg = '确认回退当前库的采纳版本？该操作会写入审计记录并立即生效。';
    }
  }
  if (confirmMsg && form.getAttribute('data-confirmed') !== '1') {
    e.preventDefault();
    var confirmTitle = form.getAttribute('data-confirm-title') || '确认执行操作';
    var confirmLabel = form.getAttribute('data-confirm-label') || '确认执行';
    var confirmTone = form.getAttribute('data-confirm-tone') || 'danger';
    openConfirmDialog(confirmTitle, confirmMsg, confirmLabel, confirmTone).then(function(ok) {
      if (!ok) return;
      form.setAttribute('data-confirmed', '1');
      if (typeof form.requestSubmit === 'function') form.requestSubmit();
      else form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}));
      setTimeout(function() { form.removeAttribute('data-confirmed'); }, 50);
    });
    return;
  }

  var asyncUrl = form.getAttribute('data-async-url');
  if (asyncUrl && window.fetch && window.FormData) {
    e.preventDefault();
    runAsyncJobForm(form, asyncUrl);
    return;
  }
  var pending = document.getElementById('pending');
  if (pending) pending.hidden = false;
  form.querySelectorAll('button[type="submit"],button:not([type])').forEach(function(b) { b.disabled = true; });
});

/* Live Async Job Monitor with Real-time Progress Bar & Cooperative Cancellation */
var activeJobId = null;
var activeJobTimer = null;
var activeJobButtons = [];

function _csrfToken() {
  var m = document.querySelector('meta[name="csrf-token"]');
  return m ? m.getAttribute('content') : '';
}

function runAsyncJobForm(form, asyncUrl) {
  activeJobButtons = Array.prototype.slice.call(form.querySelectorAll('button[type="submit"],button:not([type])'));
  activeJobButtons.forEach(function(b) { b.disabled = true; });
  showJobPanel({
    label: '正在提交任务…', status: 'QUEUED', stage: 'QUEUED',
    message: '正在提交任务…', elapsed_seconds: 0, percent: null, events: []
  });
  var body = new FormData(form);
  fetch(asyncUrl, {method: 'POST', body: body, credentials: 'same-origin'})
    .then(function(r) { return r.json().then(function(d) { return {ok: r.ok, status: r.status, data: d}; }); })
    .then(function(res) {
      if (res.status === 409 && res.data && res.data.active_job && res.data.active_job.job_id) {
        activeJobId = res.data.active_job.job_id;
        try { sessionStorage.setItem('ai_lib_active_job', activeJobId); } catch (e) {}
        renderJobState(res.data.active_job);
        scheduleJobPoll();
        return;
      }
      if (!res.ok || !res.data.job_id) {
        renderJobState({
          label: '提交失败', status: 'FAILED', message: (res.data && res.data.error) || '未知错误',
          elapsed_seconds: 0, percent: 0, events: []
        });
        activeJobButtons.forEach(function(b) { b.disabled = false; });
        return;
      }
      activeJobId = res.data.job_id;
      try { sessionStorage.setItem('ai_lib_active_job', activeJobId); } catch (e) {}
      renderJobState(res.data);
      scheduleJobPoll();
    })
    .catch(function(err) {
      renderJobState({label: '网络异常', status: 'FAILED', message: String(err), elapsed_seconds: 0, percent: 0, events: []});
      activeJobButtons.forEach(function(b) { b.disabled = false; });
    });
}

function showJobPanel(job) {
  var panel = document.getElementById('async-job-panel');
  var reopen = document.getElementById('job-reopen-btn');
  if (panel) panel.hidden = false;
  if (reopen) reopen.hidden = true;
  renderJobState(job);
}

function minimizeJobPanel() {
  var panel = document.getElementById('async-job-panel');
  var reopen = document.getElementById('job-reopen-btn');
  if (panel) panel.hidden = true;
  if (reopen) reopen.hidden = false;
}

function reopenJobPanel() {
  var panel = document.getElementById('async-job-panel');
  var reopen = document.getElementById('job-reopen-btn');
  if (panel) panel.hidden = false;
  if (reopen) reopen.hidden = true;
}

function closeJobPanel() {
  var panel = document.getElementById('async-job-panel');
  var reopen = document.getElementById('job-reopen-btn');
  if (panel) panel.hidden = true;
  if (reopen) reopen.hidden = true;
  clearTimeout(activeJobTimer);
  activeJobId = null;
  try { sessionStorage.removeItem('ai_lib_active_job'); } catch (e) {}
}

function renderJobState(job) {
  var panel = document.getElementById('async-job-panel');
  if (!panel) return;
  panel.classList.remove('job-ok', 'job-warn', 'job-err');
  var badge = document.getElementById('job-status-badge');
  var title = document.getElementById('job-title');
  var elapsed = document.getElementById('job-elapsed');
  var bar = document.getElementById('job-progress-bar');
  var pct = document.getElementById('job-progress-pct');
  var msg = document.getElementById('job-message');
  var list = document.getElementById('job-events-list');
  var cancelBtn = document.getElementById('job-cancel-btn');
  var reloadBtn = document.getElementById('job-reload-btn');
  var closeBtn = document.getElementById('job-close-btn');
  var reopen = document.getElementById('job-reopen-btn');

  var st = job.status || 'RUNNING';
  var isActive = (st === 'QUEUED' || st === 'RUNNING' || st === 'CANCELLING');
  panel.classList.remove('job-ok', 'job-warn', 'job-err');
  if (title) title.textContent = job.label || '后台任务';
  if (elapsed) elapsed.textContent = (job.elapsed_seconds != null ? job.elapsed_seconds : 0) + 's';
  if (msg) msg.textContent = job.message || '';

  if (badge) {
    badge.className = 'tag ' + (
      st === 'SUCCEEDED' ? 'tag-new' :
      st === 'FAILED' ? 'tag-failed' :
      (st === 'PARTIAL' || st === 'CANCELLED' || st === 'CANCELLING') ? 'tag-partial' : 'tag-updated'
    );
    var labelMap = {QUEUED: '排队中', RUNNING: '运行中', CANCELLING: '正在终止…', CANCELLED: '已安全终止', SUCCEEDED: '已完成', PARTIAL: '部分失败', FAILED: '执行失败'};
    badge.innerHTML = '<span class="dot" aria-hidden="true"></span>' + (labelMap[st] || st);
  }
  if (st === 'SUCCEEDED') panel.classList.add('job-ok');
  else if (st === 'PARTIAL' || st === 'CANCELLED' || st === 'CANCELLING') panel.classList.add('job-warn');
  else if (st === 'FAILED') panel.classList.add('job-err');

  function _jobStageZh(s) {
    var k = String(s || '').trim().toLowerCase();
    var map = {
      l1: '扫描外部来源', l2: '更新有效版本', l3: '更新文件索引',
      scan: '扫描外部来源', effective: '更新有效版本', index: '更新文件索引',
      parse: '解析文件', check: '执行质量检查', render: '生成报告',
      catalog: '更新检索索引', queued: '排队中', running: '执行中'
    };
    return map[k] || s || '执行中';
  }
  if (bar && pct) {
    if (job.percent != null) {
      bar.value = job.percent;
      bar.max = 100;
      pct.textContent = (job.total ? (job.completed + '/' + job.total + ' · ') : '') + job.percent + '%';
    } else if (!isActive) {
      bar.value = st === 'SUCCEEDED' ? 100 : 0;
      bar.max = 100;
      pct.textContent = st === 'SUCCEEDED' ? '100%' : '已停止';
    } else {
      bar.removeAttribute('value');
      pct.textContent = _jobStageZh(job.stage) + '…';
    }
  }

  if (list && Array.isArray(job.events)) {
    var frag = document.createDocumentFragment();
    job.events.forEach(function(ev) {
      var li = document.createElement('li');
      li.textContent = ev;
      frag.appendChild(li);
    });
    if (job.result && job.result.layer === 'ALL') {
      var _layerNameZh = {l1: '扫描外部来源', l2: '更新有效版本', l3: '更新文件索引'};
      ['l1', 'l2', 'l3'].forEach(function(layer) {
        if (job.result[layer].status === 'SKIPPED') {
          var li = document.createElement('li');
          li.textContent = (_layerNameZh[layer] || layer.toUpperCase()) + '已按同步选项跳过';
          frag.appendChild(li);
        }
      });
    }
    var failures = job.result && (job.result.libraries_failed || []);
    if (job.result && job.result.layer === 'L2') {
      failures = failures.concat(job.result.effective_failures || []);
    }
    if (Array.isArray(failures)) {
      failures.forEach(function(row) {
        var li = document.createElement('li');
        li.textContent = (row.layer ? row.layer + ' · ' : '') + row.vendor + '/' + row.library + ' · ' + row.reason;
        frag.appendChild(li);
      });
    }
    list.textContent = '';
    list.appendChild(frag);
    list.scrollTop = list.scrollHeight;
  }

  if (cancelBtn) {
    cancelBtn.hidden = !isActive;
    cancelBtn.disabled = (st === 'CANCELLING');
    cancelBtn.textContent = (st === 'CANCELLING') ? '正在安全停止…' : '终止任务';
  }
  if (reloadBtn) {
    var scope = document.getElementById('check-scope');
    var reportUrl = st === 'SUCCEEDED' && job.result && job.result.report_url;
    var isAllIps = st === 'SUCCEEDED' && scope && job.kind === 'check_pending' && job.scope_key === scope.dataset.libraryCheckKey;
    reloadBtn.hidden = isActive;
    reloadBtn.textContent = reportUrl || isAllIps ? '查看检查报告' : '刷新结果';
    reloadBtn.onclick = function() {
      closeJobPanel();
      if (reportUrl) {
        location.assign(reportUrl);
        return;
      }
      if (isAllIps) history.replaceState(null, '', '#checks-all-ips');
      location.reload();
    };
  }
  if (closeBtn) closeBtn.hidden = isActive;
  if (reopen && !reopen.hidden) {
    reopen.textContent = isActive ? ('查看运行进度 (' + (job.percent != null ? job.percent + '%' : _jobStageZh(job.stage)) + ')') : '查看任务结果';
  }
}

function scheduleJobPoll() {
  if (activeJobTimer) clearTimeout(activeJobTimer);
  if (!activeJobId) return;
  activeJobTimer = setTimeout(function() {
    var jid = activeJobId;
    fetch('/api/v1/jobs/' + encodeURIComponent(jid), {credentials: 'same-origin'})
      .then(function(r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(function(job) {
        if (jid !== activeJobId) return;
        renderJobState(job);
        if (job.status === 'QUEUED' || job.status === 'RUNNING' || job.status === 'CANCELLING') {
          scheduleJobPoll();
        } else {
          activeJobButtons.forEach(function(b) { b.disabled = false; });
          if (!job.result || (!job.result.report_url && job.kind !== 'check_pending')) {
            try { sessionStorage.removeItem('ai_lib_active_job'); } catch (e) {}
          }
        }
      })
      .catch(function() {
        activeJobButtons.forEach(function(b) { b.disabled = false; });
      });
  }, 500);
}

function requestCancelActiveJob() {
  if (!activeJobId) return;
  openConfirmDialog(
    '终止后台任务',
    '将在当前步骤完成后安全停止任务，不影响已归档数据。确认终止？',
    '确认终止',
    'danger'
  ).then(function(ok) {
    if (ok) cancelActiveJob();
  });
}

function cancelActiveJob() {
  if (!activeJobId) return;
  var cancelBtn = document.getElementById('job-cancel-btn');
  if (cancelBtn) { cancelBtn.disabled = true; cancelBtn.textContent = '正在发送终止指令…'; }
  fetch('/api/v1/jobs/' + encodeURIComponent(activeJobId) + '/cancel', {
    method: 'POST',
    headers: {'X-CSRF-Token': _csrfToken()},
    credentials: 'same-origin'
  })
    .then(function(r) { return r.json(); })
    .then(function(job) { renderJobState(job); })
    .catch(function() { if (cancelBtn) cancelBtn.disabled = false; });
}

/* Reconnect to an in-flight background job across page reloads */
(function reconnectActiveJob() {
  var saved = null;
  try { saved = sessionStorage.getItem('ai_lib_active_job'); } catch (e) {}
  if (!saved) return;
  fetch('/api/v1/jobs/' + encodeURIComponent(saved), {credentials: 'same-origin'})
    .then(function(r) { if (!r.ok) throw new Error('missing'); return r.json(); })
    .then(function(job) {
      activeJobId = job.job_id;
      showJobPanel(job);
      if (job.status === 'QUEUED' || job.status === 'RUNNING' || job.status === 'CANCELLING') {
        scheduleJobPoll();
      } else if (!job.result || (!job.result.report_url && job.kind !== 'check_pending')) {
        try { sessionStorage.removeItem('ai_lib_active_job'); } catch (e) {}
      }
    })
    .catch(function() { try { sessionStorage.removeItem('ai_lib_active_job'); } catch (e) {} });
})();

function switchGlobalLibrary(val) {
  if (!val) return;
  var p = val.split('|');
  var target = window.location.pathname.indexOf('/path/index') !== -1 ? '/path/index' : '/path/library';
  window.location.href = target + '?vendor=' + encodeURIComponent(p[0]) + '&library=' + encodeURIComponent(p[1]);
}

function _setSegPressed(btn) {
  if (!btn || !btn.parentNode) return;
  btn.parentNode.querySelectorAll('button').forEach(function(b) {
    b.classList.remove('active');
    b.setAttribute('aria-pressed', 'false');
  });
  btn.classList.add('active');
  btn.setAttribute('aria-pressed', 'true');
}

function _syncFilterFeedback(countEl, resetBtn, visible, total, isFiltered, unit) {
  var u = unit || '项';
  if (typeof countEl === 'string') countEl = document.getElementById(countEl);
  if (typeof resetBtn === 'string') resetBtn = document.getElementById(resetBtn);
  if (countEl) {
    countEl.textContent = isFiltered ? ('显示 ' + visible + ' / ' + total + ' ' + u) : ('共 ' + total + ' ' + u);
  }
  if (resetBtn) {
    resetBtn.hidden = !isFiltered;
  }
}

function _toggleEmptyRow(tableSelector, visibleCount, colSpan, message, resetFn) {
  var tbody = document.querySelector(tableSelector + ' tbody');
  if (!tbody) return;
  var emptyRow = tbody.querySelector('tr.filter-empty-row');
  if (visibleCount === 0) {
    if (!emptyRow) {
      emptyRow = document.createElement('tr');
      emptyRow.className = 'filter-empty-row';
      var td = document.createElement('td');
      td.colSpan = colSpan;
      var span = document.createElement('span');
      span.textContent = message;
      td.appendChild(span);
      if (typeof resetFn === 'function') {
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'ghost btn-xs ml-xs';
        btn.textContent = '重置筛选';
        btn.onclick = resetFn;
        td.appendChild(btn);
      }
      emptyRow.appendChild(td);
      tbody.appendChild(emptyRow);
    }
    emptyRow.style.display = '';
  } else if (emptyRow) {
    emptyRow.style.display = 'none';
  }
}

function resetLibFilters() {
  libState = {status: 'all', vendor: '', ipType: '', trait: ''};
  ['#lib-status-seg button:first-of-type', '#lib-vendor-chips button:first-of-type', '#lib-iptype-chips button:first-of-type', '#lib-trait-chips button:first-of-type'].forEach(function(sel) {
    var b = document.querySelector(sel);
    if (b) _setSegPressed(b);
  });
  var vSel = document.getElementById('lib-vendor-select');
  if (vSel) vSel.value = '';
  var iSel = document.getElementById('lib-iptype-select');
  if (iSel) iSel.value = '';
  var inp = document.getElementById('lib-search-input');
  if (inp) inp.value = '';
  applyLibFilters();
}

/* Level 1 Multi-dimensional Library Filters */
var libState = {status: 'all', vendor: '', ipType: '', trait: ''};
function setLibFilter(key, val, btn) {
  if (btn && btn.classList.contains('filter-chip') && val && libState[key] === val) {
    libState[key] = '';
    var resetChip = btn.parentNode && btn.parentNode.querySelector('button[data-val=""],button:first-of-type');
    _setSegPressed(resetChip || btn);
  } else {
    libState[key] = val;
    if (btn) _setSegPressed(btn);
  }
  applyLibFilters();
}
function applyLibFilters() {
  var q = ((document.getElementById('lib-search-input') || {}).value || '').trim().toLowerCase();
  var rows = document.querySelectorAll('#libraries-table tbody tr:not(.filter-empty-row)');
  var total = rows.length, visible = 0;
  rows.forEach(function(tr) {
    var v = tr.getAttribute('data-vendor') || '', lib = tr.getAttribute('data-library') || '';
    var ipType = tr.getAttribute('data-ip-type') || '';
    var searchHay = tr.getAttribute('data-search') || (v.toLowerCase() + ' ' + lib);
    var hasRev = tr.getAttribute('data-has-rev') === '1', issue = tr.getAttribute('data-issue') === '1';
    var isMulti = tr.getAttribute('data-multi') === '1', isAcc = tr.getAttribute('data-accepted') === '1';
    var ok = true;
    if (libState.vendor && v !== libState.vendor) ok = false;
    if (libState.ipType && ipType !== libState.ipType) ok = false;
    if (libState.status === 'has_rev' && !hasRev) ok = false;
    if (libState.status === 'no_rev' && hasRev) ok = false;
    if (libState.status === 'issue' && !issue) ok = false;
    if (libState.trait === 'multi' && !isMulti) ok = false;
    if (libState.trait === 'accepted' && !isAcc) ok = false;
    if (libState.trait === 'unaccepted' && isAcc) ok = false;
    if (q && searchHay.indexOf(q) === -1) ok = false;
    tr.style.display = ok ? '' : 'none';
    if (ok) visible++;
  });
  var isFiltered = !!(libState.status !== 'all' || libState.vendor || libState.ipType || libState.trait || q);
  _syncFilterFeedback('lib-visible-count', 'lib-filter-reset', visible, total, isFiltered, '个库');
  _toggleEmptyRow('#libraries-table', visible, 6, '当前筛选条件下没有匹配的来源库。', resetLibFilters);
}

/* Level 2 Accessible Workspace Object Tabs (ARIA + Keyboard Arrow/Home/End) */
function switchLibTab(name, btn, moveFocus, updateHistory) {
  var panel = document.getElementById('tab-' + name);
  if (!panel) return;
  document.querySelectorAll('.tabs-bar .tab-btn').forEach(function(b) {
    b.classList.remove('active');
    b.setAttribute('aria-selected', 'false');
    b.setAttribute('tabindex', '-1');
  });
  document.querySelectorAll('.tab-panel').forEach(function(p) {
    p.classList.remove('active');
    p.hidden = true;
  });
  var activeBtn = btn || document.querySelector('.tabs-bar .tab-btn[data-tab="' + name + '"]');
  if (activeBtn) {
    activeBtn.classList.add('active');
    activeBtn.setAttribute('aria-selected', 'true');
    activeBtn.setAttribute('tabindex', '0');
    if (moveFocus) activeBtn.focus();
  }
  panel.classList.add('active');
  panel.hidden = false;
  document.documentElement.dataset.libraryTab = name;
  document.querySelectorAll('#app-sidebar [data-lib-nav]').forEach(function(el) {
    var active = el.getAttribute('data-lib-nav') === name;
    el.classList.toggle('active', active);
    if (active) el.setAttribute('aria-current', 'page');
    else {
      el.removeAttribute('aria-current');
      if (document.activeElement === el && typeof el.blur === 'function') el.blur();
    }
  });
  if (updateHistory !== false) {
    if (name === 'checks') switchCheckSubTab('single', false);
    setLibraryHash(name);
  }
  if (name === 'checks' && typeof window.initMacroSummaryCards === 'function') {
    window.initMacroSummaryCards();
  }
  if (window.innerWidth < 1080) {
    toggleSidebar(false);
  }
}

function setLibraryHash(name) {
  if (location.hash !== '#' + name) history.pushState(null, '', '#' + name);
}

function navigateLibWithHash(targetUrl) {
  if (!targetUrl) return;
  var hash = location.hash || '';
  if (hash && targetUrl.indexOf('#') === -1) {
    location.href = targetUrl + hash;
  } else {
    location.href = targetUrl;
  }
}

function navigateLibLinkWithHash(ev, anchor) {
  if (!anchor || !anchor.href) return true;
  if (ev && (ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey || ev.button !== 0)) return true;
  var hash = location.hash || '';
  if (hash && anchor.getAttribute('href') && anchor.getAttribute('href').indexOf('#') === -1) {
    if (ev) ev.preventDefault();
    location.href = anchor.getAttribute('href') + hash;
    return false;
  }
  return true;
}

function switchCheckSubTab(name, updateHistory, moveFocus) {
  var panel = document.getElementById('check-pane-' + name);
  if (!panel) return;
  switchLibTab('checks', null, false, false);
  document.querySelectorAll('.check-subtab').forEach(function(btn) {
    var active = btn.dataset.checkSubtab === name;
    btn.classList.toggle('active', active);
    btn.setAttribute('aria-selected', String(active));
    btn.tabIndex = active ? 0 : -1;
    if (active && moveFocus) btn.focus();
  });
  document.querySelectorAll('.check-subpane').forEach(function(pane) {
    pane.classList.toggle('active', pane === panel);
    pane.hidden = pane !== panel;
  });
  // Context-aware check console & history panel: only visible in Mode 01 (Single/Delivery Check)
  var scopeCard = document.getElementById('check-scope');
  if (scopeCard) scopeCard.hidden = (name !== 'single');
  var histPanel = document.getElementById('lib-check-history');
  if (histPanel) histPanel.hidden = (name !== 'single');
  // Keep QoR Advisor context synced to the currently visible check report
  var checksTab = document.getElementById('tab-checks');
  if (checksTab && window.__AI_LIB_CONTEXT__) {
    if (name === 'formal') {
      window.__AI_LIB_CONTEXT__.check_name = checksTab.getAttribute('data-formal-check') || '';
    } else if (name === 'single') {
      window.__AI_LIB_CONTEXT__.check_name = checksTab.getAttribute('data-single-check') || '';
    }
  }
  if (updateHistory !== false) setLibraryHash(name === 'single' ? 'checks' : 'checks-' + name);
  if (name === 'single' && typeof window.initMacroSummaryCards === 'function') {
    window.initMacroSummaryCards();
  }
}

function bindArrowTabs(bar, selector, activate) {
  bar.addEventListener('keydown', function(e) {
    var tabs = Array.from(bar.querySelectorAll(selector));
    var idx = tabs.indexOf(document.activeElement);
    if (idx === -1) return;
    var next = null;
    if (e.key === 'ArrowRight') next = (idx + 1) % tabs.length;
    else if (e.key === 'ArrowLeft') next = (idx - 1 + tabs.length) % tabs.length;
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = tabs.length - 1;
    if (next !== null) {
      e.preventDefault();
      activate(tabs[next]);
    }
  });
}

(function initTabs() {
  var bar = document.querySelector('.tabs-bar[role="tablist"]');
  if (!bar) return;
  bindArrowTabs(bar, '.tab-btn', function(btn) { switchLibTab(btn.dataset.tab, btn, true); });
  var subBar = document.querySelector('.check-subtabs[role="tablist"]');
  if (subBar) bindArrowTabs(subBar, '.check-subtab', function(btn) { switchCheckSubTab(btn.dataset.checkSubtab, true, true); });

  function restoreTab() {
    var hash = location.hash.slice(1);
    if (hash === 'checks' || hash === 'check-scope' || hash === 'pvt-inventory-section' || hash === 'macro-summary-section') {
      switchCheckSubTab('single', false);
      if (hash === 'pvt-inventory-section' || hash === 'macro-summary-section') {
        var anchorEl = document.getElementById(hash);
        if (anchorEl && anchorEl.scrollIntoView) anchorEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }
    }
    else if (hash === 'checks-overall') switchCheckSubTab('overall', false);
    else if (hash === 'checks-formal' && document.getElementById('check-pane-formal')) switchCheckSubTab('formal', false);
    else if (hash === 'formal' && document.getElementById('tab-formal')) switchLibTab('formal', null, false, false);
    else if ((hash === 'all-ips' || hash === 'checks-all-ips') && document.getElementById('tab-all-ips')) switchLibTab('all-ips', null, false, false);
    else if (hash === 'acceptance') switchLibTab('ops', null, false, false);
    else if (hash === 'checks-all-ips' || hash === 'checks-formal') switchCheckSubTab('single', false);
    else switchLibTab(['members', 'deliveries', 'ops', 'formal', 'all-ips'].includes(hash) ? hash : 'members', null, false, false);
  }
  window.addEventListener('hashchange', restoreTab);
  window.addEventListener('popstate', restoreTab);
  restoreTab();
})();

function _escHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function submitMemberRemove(btn) {
  var tr = btn && btn.closest ? btn.closest('tr') : null;
  var form = document.getElementById('member-remove-form');
  if (!tr || !form) return;
  var vInp = document.getElementById('mrf-view');
  var pInp = document.getElementById('mrf-path');
  if (vInp) vInp.value = tr.getAttribute('data-view') || '';
  if (pInp) pInp.value = tr.getAttribute('data-path') || '';
  form.submit();
}

/* Level 2 Member Filters (Instant Local for <=100, Live AJAX Server-Paged for >100) */
var memState = {diff: 'all', view: '', content: '', page: 1};
var _memFetchTimer = null;
var _memFetchSeq = 0;

function _isMemberServerPaged() {
  var tbl = document.getElementById('members-table');
  return !!(tbl && tbl.getAttribute('data-server-paged') === '1');
}

function resetMemberFilters() {
  memState = {diff: 'all', view: '', content: '', page: 1};
  ['#member-diff-seg button:first-of-type', '#member-view-chips button:first-of-type', '#member-content-chips button:first-of-type'].forEach(function(sel) {
    var b = document.querySelector(sel);
    if (b) _setSegPressed(b);
  });
  var vSel = document.getElementById('member-view-select');
  if (vSel) vSel.value = '';
  var inp = document.getElementById('member-search-input');
  if (inp) inp.value = '';
  applyMemberFilters(true);
}
function setMemberFilter(key, val, btn) {
  memState[key] = (btn && btn.classList.contains('filter-chip') && val && memState[key] === val) ? '' : val;
  memState.page = 1;
  if (btn) {
    var targetBtn = (memState[key] === '' && btn.parentNode) ? btn.parentNode.querySelector('button[data-val=""],button:first-of-type') : btn;
    _setSegPressed(targetBtn || btn);
  }
  applyMemberFilters(true);
}
function stepMemberPage(delta) {
  var tbl = document.getElementById('members-table');
  if (!tbl) return;
  var cur = parseInt(tbl.getAttribute('data-page') || '1', 10) || 1;
  var pages = parseInt(tbl.getAttribute('data-pages') || '1', 10) || 1;
  var next = Math.max(1, Math.min(pages, cur + delta));
  if (next === cur) return;
  memState.page = next;
  _fetchMemberPage();
}
function _renderMemberRowHtml(m, isLatest, baseLabel, revLabel, hasBaseline) {
  var copySvg = '<svg class="ico ico-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
  if (m.is_removed) {
    return '<tr class="row-removed" data-view="' + _escHtml(m.view) + '" data-diff="REMOVED" data-content="REMOVED">'
      + (hasBaseline ? '<td><span class="tag tag-failed tag-sm"><span class="dot" aria-hidden="true"></span>已移除</span></td>' : '')
      + '<td class="mono text-xs muted" translate="no">' + _escHtml(m.view) + '</td>'
      + '<td><div class="path-cell"><span class="mono path-main" title="基线 ' + _escHtml(baseLabel) + ' 中存在，当前 ' + _escHtml(revLabel) + ' 已移除" translate="no">' + _escHtml(m.relative_path) + '</span></div></td>'
      + '<td class="mono text-xs muted" translate="no">' + _escHtml(m.version) + '</td>'
      + '<td><span class="muted text-xs">—</span></td>'
      + (isLatest ? '<td class="align-right"><span class="muted text-xs">—</span></td>' : '') + '</tr>';
  }
  var statusTag = '<span class="state-quiet">继承</span>';
  if (m.diff_status === 'CURRENT') statusTag = '<span class="state-quiet">当前</span>';
  else if (m.diff_status === 'NEW') statusTag = '<span class="tag tag-new tag-sm"><span class="dot" aria-hidden="true"></span>新增</span>';
  else if (m.diff_status === 'UPDATED') statusTag = '<span class="tag tag-updated tag-sm"><span class="dot" aria-hidden="true"></span>更新</span>';

  var contentHtml = '<span class="state-quiet">未解析</span>';
  if (m.content_status === 'CURRENT_CONTENT_DIFF') contentHtml = '<span class="tag tag-partial tag-sm"><span class="dot" aria-hidden="true"></span>有变</span>';
  else if (m.content_status === 'CURRENT_CONTENT_MATCH') contentHtml = '<span class="state-ok-quiet"><span class="dot" aria-hidden="true"></span>一致</span>';
  else if (m.parse_status === 'PARSED') contentHtml = '<span class="state-ok-quiet"><span class="dot" aria-hidden="true"></span>已解析</span>';

  var linksHtml = '';
  if (m.facts_url) {
    linksHtml += '<a class="cell-link-muted" href="' + _escHtml(m.facts_url) + '">明细</a>';
    if (m.compare_url && !m.compare_same) linksHtml += '<a class="cell-link-muted" href="' + _escHtml(m.compare_url) + '">差异</a>';
  }
  var physJson = JSON.stringify(m.path || '').replace(/"/g, '&quot;');
  return '<tr data-view="' + _escHtml(m.view) + '" data-path="' + _escHtml(m.relative_path) + '" data-diff="' + _escHtml(m.diff_status) + '" data-content="' + _escHtml(m.content_code) + '">'
    + (hasBaseline ? '<td class="nowrap">' + statusTag + '</td>' : '')
    + '<td class="nowrap mono text-xs muted" translate="no">' + _escHtml(m.view) + '</td>'
    + '<td><div class="path-cell"><strong class="mono path-main" title="' + _escHtml(m.path) + '" translate="no">' + _escHtml(m.relative_path) + '</strong>'
    + '<button type="button" class="copy-icon-btn" aria-label="复制物理路径" title="复制物理路径" onclick="copyPath(this,' + physJson + ')">' + copySvg + '</button></div></td>'
    + '<td class="mono text-xs muted nowrap" translate="no">' + _escHtml(m.version) + '</td>'
    + '<td class="nowrap"><span class="inline-cell-row">' + contentHtml + linksHtml + '</span></td>'
    + (isLatest ? '<td class="align-right"><button type="button" class="row-remove-btn btn-xs" onclick="submitMemberRemove(this)">移除</button></td>' : '') + '</tr>';
}
function _fetchMemberPage() {
  var tbl = document.getElementById('members-table');
  var tbody = tbl && tbl.querySelector('tbody');
  if (!tbl || !tbody) return;
  var q = ((document.getElementById('member-search-input') || {}).value || '').trim();
  var params = new URLSearchParams();
  params.set('vendor', tbl.getAttribute('data-vendor') || '');
  params.set('library', tbl.getAttribute('data-library') || '');
  if (tbl.getAttribute('data-ip')) params.set('ip', tbl.getAttribute('data-ip'));
  if (tbl.getAttribute('data-revision')) params.set('revision', tbl.getAttribute('data-revision'));
  if (tbl.getAttribute('data-baseline')) params.set('baseline', tbl.getAttribute('data-baseline'));
  params.set('diff', memState.diff || 'all');
  if (memState.view) params.set('view', memState.view);
  if (memState.content) params.set('content', memState.content);
  if (q) params.set('q', q);
  params.set('page', String(memState.page || 1));
  params.set('page_size', tbl.getAttribute('data-page-size') || '100');

  var seq = ++_memFetchSeq;
  var countEl = document.getElementById('member-filter-count');
  if (countEl) countEl.textContent = '加载中…';
  var hasBaseline = tbl.getAttribute('data-has-baseline') === '1';
  var colSpan = tbl.querySelectorAll('thead th').length || 6;
  fetch((tbl.getAttribute('data-api-url') || '/api/v1/library/members') + '?' + params.toString(), {credentials: 'same-origin'})
    .then(function(r) { return r.json(); })
    .then(function(data) {
      if (seq !== _memFetchSeq || !data || data.error) return;
      var rows = data.rows || [];
      var isLatest = tbl.getAttribute('data-is-latest') === '1';
      var baseLabel = data.baseline_rev || tbl.getAttribute('data-baseline-label') || '';
      var revLabel = data.revision || tbl.getAttribute('data-revision') || '';
      if (!rows.length) {
        tbody.innerHTML = '<tr class="filter-empty-row"><td colspan="' + colSpan + '"><span>当前筛选条件下没有匹配的有效版本成员。</span>'
          + '<button type="button" class="ghost btn-xs ml-xs" onclick="resetMemberFilters()">重置筛选</button></td></tr>';
      } else {
        tbody.innerHTML = rows.map(function(r) { return _renderMemberRowHtml(r, isLatest, baseLabel, revLabel, hasBaseline); }).join('');
      }
      tbl.setAttribute('data-page', String(data.page || 1));
      tbl.setAttribute('data-pages', String(data.pages || 1));
      tbl.setAttribute('data-matched', String(data.matched || 0));
      var isFiltered = !!(memState.diff !== 'all' || memState.view || memState.content || q);
      if (countEl) {
        countEl.textContent = (data.pages > 1 ? ('第 ' + data.page + '/' + data.pages + ' 页 · ') : '')
          + (isFiltered ? ('匹配 ' + data.matched + ' / ' + data.total + ' 项') : ('共 ' + data.total + ' 项'));
      }
      var rst = document.getElementById('member-filter-reset');
      if (rst) rst.hidden = !isFiltered;
      var pager = document.getElementById('members-pager');
      var info = document.getElementById('members-pager-info');
      var prev = document.getElementById('members-prev-btn');
      var next = document.getElementById('members-next-btn');
      if (pager) pager.hidden = (data.pages <= 1);
      if (info) info.textContent = '显示第 ' + data.page + ' / ' + data.pages + ' 页 · 每页 ' + data.page_size + ' 项（匹配 ' + data.matched + ' / 共 ' + data.total + ' 项）';
      if (prev) prev.disabled = (data.page <= 1);
      if (next) next.disabled = (data.page >= data.pages);
    })
    .catch(function() {
      if (seq === _memFetchSeq && countEl) countEl.textContent = '加载失败';
    });
}
function applyMemberFilters(immediate) {
  if (_isMemberServerPaged()) {
    if (_memFetchTimer) clearTimeout(_memFetchTimer);
    if (immediate === true) {
      _fetchMemberPage();
    } else {
      memState.page = 1;
      _memFetchTimer = setTimeout(_fetchMemberPage, 180);
    }
    return;
  }
  var tbl = document.getElementById('members-table');
  var colSpan = (tbl && tbl.querySelectorAll('thead th').length) || 6;
  var q = ((document.getElementById('member-search-input') || {}).value || '').trim().toLowerCase();
  var rows = document.querySelectorAll('#members-table tbody tr:not(.filter-empty-row)');
  var total = rows.length, visible = 0;
  rows.forEach(function(tr) {
    var v = tr.getAttribute('data-view'), d = tr.getAttribute('data-diff'), c = tr.getAttribute('data-content') || '', txt = tr.getAttribute('data-text') || '';
    var ok = true;
    if (memState.view && v !== memState.view) ok = false;
    if (memState.content && c !== memState.content) ok = false;
    if (memState.diff === 'changed' && !(d === 'NEW' || d === 'UPDATED' || d === 'REMOVED')) ok = false;
    else if (memState.diff !== 'all' && memState.diff !== 'changed' && d !== memState.diff) ok = false;
    if (q && txt.indexOf(q) === -1) ok = false;
    tr.style.display = ok ? '' : 'none';
    if (ok) visible++;
  });
  var isFiltered = !!(memState.diff !== 'all' || memState.view || memState.content || q);
  _syncFilterFeedback('member-filter-count', 'member-filter-reset', visible, total, isFiltered, '项');
  _toggleEmptyRow('#members-table', visible, colSpan, '当前筛选条件下没有匹配的有效版本成员。', resetMemberFilters);
}

/* Inline Focus Files Filter (Library Tab 2) */
var focusFileState = {kind: 'all', view: ''};
function resetFocusFileFilters() {
  focusFileState = {kind: 'all', view: ''};
  ['#focus-kind-seg button:first-of-type', '#focus-view-chips button:first-of-type'].forEach(function(sel) {
    var b = document.querySelector(sel);
    if (b) _setSegPressed(b);
  });
  applyFocusFileFilters();
}
function setFocusFileFilter(key, val, btn) {
  focusFileState[key] = (key === 'view' && val && focusFileState.view === val) ? '' : val;
  if (btn) {
    var targetBtn = (key === 'view' && !focusFileState.view && btn.parentNode) ? btn.parentNode.querySelector('button[data-val=""],button:first-of-type') : btn;
    _setSegPressed(targetBtn || btn);
  }
  applyFocusFileFilters();
}
function applyFocusFileFilters() {
  var rows = document.querySelectorAll('#focus-files-table tbody tr:not(.filter-empty-row)');
  var total = rows.length, visible = 0;
  rows.forEach(function(tr) {
    var v = tr.getAttribute('data-view') || '', k = tr.getAttribute('data-kind') || '';
    var ok = (focusFileState.kind === 'all' || k === focusFileState.kind) && (!focusFileState.view || v === focusFileState.view);
    tr.style.display = ok ? '' : 'none';
    if (ok) visible++;
  });
  var isFiltered = !!(focusFileState.kind !== 'all' || focusFileState.view);
  var rst = document.getElementById('focus-files-reset');
  if (rst) rst.hidden = !isFiltered;
  _toggleEmptyRow('#focus-files-table', visible, 3, '当前筛选条件下没有匹配的焦点文件。', resetFocusFileFilters);
}

/* Level 2 Artifact Filters */
var artState = {kind: 'all', quality: ''};
function resetArtFilters() {
  artState = {kind: 'all', quality: ''};
  ['#art-kind-seg button:first-of-type', '#art-quality-seg button:first-of-type'].forEach(function(sel) {
    var b = document.querySelector(sel);
    if (b) _setSegPressed(b);
  });
  var cb = document.getElementById('filter-current-rev-only');
  if (cb) cb.checked = false;
  var inp = document.getElementById('art-search-input');
  if (inp) inp.value = '';
  applyArtFilters();
}
function setArtFilter(key, val, btn) {
  artState[key] = val;
  if (btn) _setSegPressed(btn);
  applyArtFilters();
}
function applyArtFilters() {
  var onlyCurr = !!(document.getElementById('filter-current-rev-only') || {}).checked;
  var q = ((document.getElementById('art-search-input') || {}).value || '').trim().toLowerCase();
  var rows = document.querySelectorAll('#artifacts-table tbody tr:not(.filter-empty-row)');
  var total = rows.length, visible = 0;
  rows.forEach(function(tr) {
    var k = tr.getAttribute('data-kind'), qual = tr.getAttribute('data-quality'), curr = tr.getAttribute('data-current') === '1';
    var hay = tr.getAttribute('data-search') || '';
    var ok = true;
    if (artState.kind !== 'all' && k !== artState.kind) ok = false;
    if (artState.quality && qual !== artState.quality) ok = false;
    if (onlyCurr && !curr) ok = false;
    if (q && hay.indexOf(q) === -1) ok = false;
    tr.style.display = ok ? '' : 'none';
    if (ok) visible++;
  });
  var isFiltered = !!(artState.kind !== 'all' || artState.quality || onlyCurr || q);
  _syncFilterFeedback('art-filter-count', 'art-filter-reset', visible, total, isFiltered, '份');
  _toggleEmptyRow('#artifacts-table', visible, 4, '当前筛选条件下没有匹配的检查报告。', resetArtFilters);
}

/* Check View Filter (Instant Local for <=100, Live AJAX Server-Paged for >100) */
var cvState = {src: 'all', view: '', page: 1};
var _cvFetchTimer = null;
var _cvFetchSeq = 0;

function _isCvServerPaged() {
  var tbl = document.getElementById('cv-files-table');
  return !!(tbl && tbl.getAttribute('data-server-paged') === '1');
}
function _syncCvViewUI() {
  var vSel = document.getElementById('cv-view-sel');
  if (vSel) vSel.value = cvState.view || '';
  document.querySelectorAll('#cv-view-chips button[data-val]').forEach(function(b) {
    var on = (b.getAttribute('data-val') || '') === (cvState.view || '');
    b.classList.toggle('active', on);
    b.setAttribute('aria-pressed', on ? 'true' : 'false');
  });
  document.querySelectorAll('#cv-view-cov-grid [data-cov-view]').forEach(function(card) {
    var cv = card.getAttribute('data-cov-view') || '';
    var on = cv ? (cv === cvState.view) : !cvState.view;
    card.classList.toggle('is-selected', on);
    card.setAttribute('aria-pressed', on ? 'true' : 'false');
  });
}
function toggleCvViewCard(viewName) {
  cvState.view = (viewName && cvState.view === viewName) ? '' : (viewName || '');
  cvState.page = 1;
  _syncCvViewUI();
  applyCvFilters(true);
  var tbl = document.getElementById('cv-files-table');
  if (cvState.view && tbl && tbl.scrollIntoView) {
    var rect = tbl.getBoundingClientRect();
    if (rect.top > window.innerHeight - 60) tbl.scrollIntoView({behavior: 'smooth', block: 'nearest'});
  }
}
function resetCvFilters() {
  cvState = {src: 'all', view: '', page: 1};
  var firstBtn = document.querySelector('#cv-src-seg button:first-of-type');
  if (firstBtn) _setSegPressed(firstBtn);
  var inp = document.getElementById('cv-q');
  if (inp) inp.value = '';
  _syncCvViewUI();
  applyCvFilters(true);
}
function setCvFilter(key, val, btn) {
  if (key === 'view' && btn && btn.classList.contains('filter-chip') && val && cvState.view === val) {
    cvState.view = '';
  } else {
    cvState[key] = val;
  }
  cvState.page = 1;
  if (key === 'src' && btn) _setSegPressed(btn);
  if (key === 'view') _syncCvViewUI();
  applyCvFilters(true);
}
function stepCvPage(delta) {
  var tbl = document.getElementById('cv-files-table');
  if (!tbl) return;
  var cur = parseInt(tbl.getAttribute('data-page') || '1', 10) || 1;
  var pages = parseInt(tbl.getAttribute('data-pages') || '1', 10) || 1;
  var next = Math.max(1, Math.min(pages, cur + delta));
  if (next === cur) return;
  cvState.page = next;
  _fetchCvFilesPage();
}
function _parseStatusLabel(s) {
  var map = {PARSED: '已解析', COMPLETE: '完整解析', PARTIAL: '部分解析', FAILED: '解析失败', NOT_CHECKED: '未解析', UNSUPPORTED: '暂不支持', SKIPPED: '已跳过'};
  return map[s] || s || '未解析';
}
function _compactParseNoteJs(note, status) {
  var text = String(note || '').trim();
  if (!text) return '';
  var st = String(status || '').toUpperCase();
  if (st === 'PARSED') {
    if (text.indexOf('部分') !== -1 || text.indexOf('PARTIAL') !== -1) return '部分解析';
    return '';
  }
  if (st === 'NOT_CHECKED' || st === 'SKIPPED' || st === 'UNSUPPORTED') {
    if (text.indexOf('抽样') !== -1 || text.indexOf('过滤') !== -1) return '未入选';
    if (text.indexOf('跳过') !== -1 || text.indexOf('策略') !== -1) return '按策略跳过';
    if (text.indexOf('不支持') !== -1) return '暂不支持';
  }
  return text.length > 26 ? (text.slice(0, 24) + '…') : text;
}
function _renderCvFileRowHtml(r, hasBaseline) {
  var srcTag = '';
  if (r.source_status === 'NEW') srcTag = '<span class="tag tag-new tag-sm">新增</span>';
  else if (r.source_status === 'UPDATED') srcTag = '<span class="tag tag-updated tag-sm">更新</span>';
  else if (r.source_status === 'REMOVED') srcTag = '<span class="tag tag-failed tag-sm">移除</span>';
  var verTitle = (r.baseline_version ? (r.baseline_version + ' → ') : '') + (r.target_version || '移除');
  var verMuted = (r.source_status === 'INHERITED' || r.source_status === 'CURRENT') ? ' muted' : '';

  var pTag = '<span class="state-skip-quiet"><span class="dot" aria-hidden="true"></span>' + _escHtml(_parseStatusLabel(r.parse_status)) + '</span>';
  if (r.parse_status === 'PARSED') pTag = '<span class="state-ok-quiet"><span class="dot" aria-hidden="true"></span>已解析</span>';
  else if (r.parse_status === 'FAILED') pTag = '<span class="tag tag-failed tag-sm">解析失败</span>';
  var cNote = _compactParseNoteJs(r.parse_note, r.parse_status);
  var pNote = cNote ? '<span class="muted text-xs">' + _escHtml(cNote) + '</span>' : '';

  var cTag = '<span class="state-quiet">' + _escHtml(r.identity_state_zh || '—') + '</span>';
  if (r.content_status === 'CURRENT_CONTENT_DIFF' || r.content_status === 'MODIFIED') cTag = '<span class="tag tag-partial tag-sm"><span class="dot" aria-hidden="true"></span>实质变更</span>';
  else if (r.content_status === 'CURRENT_CONTENT_MATCH') cTag = '<span class="state-ok-quiet"><span class="dot" aria-hidden="true"></span>一致</span>';
  else if (r.content_status === 'PARTIAL_DIFF') cTag = '<span class="tag tag-partial tag-sm"><span class="dot" aria-hidden="true"></span>部分差异</span>';
  else if (r.content_status === 'PARTIAL_MATCH') cTag = '<span class="state-quiet">部分一致</span>';
  else if (r.content_status === 'RELOCATED_UNCHANGED') cTag = '<span class="state-ok-quiet"><span class="dot" aria-hidden="true"></span>迁移未变</span>';
  else if (r.content_status === 'RELOCATED_QUICK_MATCH') cTag = '<span class="tag tag-inherited tag-sm" title="首中尾 192KB 抽样一致（未全量哈希）">迁移快检一致</span>';
  else if (r.content_status === 'UNPAIRED_AMBIGUOUS') cTag = '<span class="tag tag-failed tag-sm">待配对冲突</span>';

  var act = '';
  var absNew = r.target_raw_path || '';
  var absOld = r.baseline_raw_path || '';
  var pathTip = absOld && absNew && absOld !== absNew
    ? ('旧版: ' + absOld + '\n新版: ' + absNew)
    : (absNew || absOld || r.path || '');
  if (absNew || absOld) {
    act += '<button type="button" class="copy-mini-btn" data-p="' + _escHtml(absNew || absOld) + '" title="复制绝对路径：' + _escHtml(absNew || absOld) + '" onclick="copyPath(this,this.dataset.p)">路径</button>';
  }
  if (absOld && absNew && absOld !== absNew) {
    act += '<button type="button" class="copy-mini-btn" data-o="' + _escHtml(absOld) + '" data-n="' + _escHtml(absNew) + '" title="复制终端对比命令（' + _escHtml(getDiffCommand()) + '）" onclick="copyDiffCmd(this,this.dataset.o,this.dataset.n)">Diff</button>';
  }
  if (r.facts_url) act += '<a class="cell-link-muted" href="' + _escHtml(r.facts_url) + '">明细</a>';
  if (r.compare_url && !r.compare_same) act += '<a class="btn secondary btn-xs" href="' + _escHtml(r.compare_url) + '">差异</a>';

  return '<tr><td class="mono text-xs muted" translate="no">' + _escHtml(r.view) + '</td>'
    + '<td class="mono col-path" translate="no" title="' + _escHtml(pathTip) + '">' + _escHtml(r.path) + '</td>'
    + '<td class="nowrap" title="' + _escHtml(verTitle) + '"><span class="inline-cell-row">' + srcTag + '<span class="mono text-xs' + verMuted + '" translate="no">' + _escHtml(r.target_version || '移除') + '</span></span></td>'
    + '<td class="nowrap" title="' + _escHtml(r.parse_note || r.parse_status) + '"><span class="inline-cell-row">' + pTag + pNote + '</span></td>'
    + (hasBaseline ? ('<td class="nowrap">' + cTag + '</td>') : '')
    + '<td class="align-right nowrap"><span class="inline-cell-row" style="justify-content:flex-end">' + act + '</span></td></tr>';
}
function _fetchCvFilesPage() {
  var tbl = document.getElementById('cv-files-table');
  var tbody = tbl && tbl.querySelector('tbody');
  if (!tbl || !tbody) return;
  var q = ((document.getElementById('cv-q') || {}).value || '').trim();
  var params = new URLSearchParams();
  params.set('vendor', tbl.getAttribute('data-vendor') || '');
  params.set('library', tbl.getAttribute('data-library') || '');
  params.set('name', tbl.getAttribute('data-check-name') || '');
  params.set('src', cvState.src || 'all');
  if (cvState.view) params.set('view', cvState.view);
  if (q) params.set('q', q);
  params.set('page', String(cvState.page || 1));
  params.set('page_size', tbl.getAttribute('data-page-size') || '100');

  var seq = ++_cvFetchSeq;
  var countEl = document.getElementById('cv-filter-count');
  if (countEl) countEl.textContent = '加载中…';
  var hasBaseline = tbl.getAttribute('data-has-baseline') !== '0';
  var colSpan = tbl.querySelectorAll('thead th').length || 6;
  fetch((tbl.getAttribute('data-api-url') || '/api/v1/check/files') + '?' + params.toString(), {credentials: 'same-origin'})
    .then(function(r) { return r.json(); })
    .then(function(data) {
      if (seq !== _cvFetchSeq || !data || data.error) return;
      var rows = data.rows || [];
      if (!rows.length) {
        tbody.innerHTML = '<tr class="filter-empty-row"><td colspan="' + colSpan + '"><span>当前筛选条件下没有匹配的文件记录。</span>'
          + '<button type="button" class="ghost btn-xs ml-xs" onclick="resetCvFilters()">重置筛选</button></td></tr>';
      } else {
        tbody.innerHTML = rows.map(function(r) { return _renderCvFileRowHtml(r, hasBaseline); }).join('');
      }
      tbl.setAttribute('data-page', String(data.page || 1));
      tbl.setAttribute('data-pages', String(data.pages || 1));
      var isFiltered = !!(cvState.src !== 'all' || cvState.view || q);
      if (countEl) {
        countEl.textContent = (data.pages > 1 ? ('第 ' + data.page + '/' + data.pages + ' 页 · ') : '')
          + (isFiltered ? ('匹配 ' + data.matched + ' / ' + data.total + ' 项') : ('共 ' + data.total + ' 项'));
      }
      var rst = document.getElementById('cv-filter-reset');
      if (rst) rst.hidden = !isFiltered;
      var pager = document.getElementById('cv-files-pager');
      var info = document.getElementById('cv-files-pager-info');
      var prev = document.getElementById('cv-files-prev-btn');
      var next = document.getElementById('cv-files-next-btn');
      if (pager) pager.hidden = (data.pages <= 1);
      if (info) info.textContent = '显示第 ' + data.page + ' / ' + data.pages + ' 页 · 每页 ' + data.page_size + ' 项（匹配 ' + data.matched + ' / 共 ' + data.total + ' 项）';
      if (prev) prev.disabled = (data.page <= 1);
      if (next) next.disabled = (data.page >= data.pages);
    })
    .catch(function() { if (seq === _cvFetchSeq && countEl) countEl.textContent = '加载失败'; });
}
function applyCvFilters(immediate) {
  if (_isCvServerPaged()) {
    if (_cvFetchTimer) clearTimeout(_cvFetchTimer);
    if (immediate === true) {
      _fetchCvFilesPage();
    } else {
      cvState.page = 1;
      _cvFetchTimer = setTimeout(_fetchCvFilesPage, 180);
    }
    return;
  }
  var tbl = document.getElementById('cv-files-table');
  var colSpan = (tbl && tbl.querySelectorAll('thead th').length) || 6;
  var q = ((document.getElementById('cv-q') || {}).value || '').trim().toLowerCase();
  var rows = document.querySelectorAll('#cv-files-table tbody tr:not(.filter-empty-row)');
  var total = rows.length, visible = 0;
  rows.forEach(function(tr) {
    var v = tr.getAttribute('data-view'), s = tr.getAttribute('data-src'), p = tr.getAttribute('data-parse') || '', c = tr.getAttribute('data-content'), txt = tr.getAttribute('data-text') || '';
    var ok = true;
    if (cvState.view && v !== cvState.view) ok = false;
    if (cvState.src === 'changed' && !(s === 'NEW' || s === 'UPDATED' || s === 'REMOVED')) ok = false;
    if (cvState.src === 'diff' && !(c === 'CURRENT_CONTENT_DIFF' || c === 'PARTIAL_DIFF')) ok = false;
    if (cvState.src === 'failed' && p !== 'FAILED') ok = false;
    if (cvState.src === 'unchecked' && p !== 'NOT_CHECKED') ok = false;
    if (q && txt.indexOf(q) === -1) ok = false;
    tr.style.display = ok ? '' : 'none';
    if (ok) visible++;
  });
  var isFiltered = !!(cvState.src !== 'all' || cvState.view || q);
  _syncFilterFeedback('cv-filter-count', 'cv-filter-reset', visible, total, isFiltered, '项');
  _toggleEmptyRow('#cv-files-table', visible, colSpan, '当前筛选条件下没有匹配的文件记录。', resetCvFilters);
}

/* Check View Object-Level Changes Filter (Instant Local for <=100, Live AJAX Server-Paged for >100) */
var cvChState = {attr: '', view: '', page: 1};
var _cvChFetchTimer = null;
var _cvChFetchSeq = 0;

function _isCvChServerPaged() {
  var tbl = document.getElementById('cv-changes-table');
  return !!(tbl && tbl.getAttribute('data-server-paged') === '1');
}
function resetCvChangeFilters() {
  cvChState = {attr: '', view: '', page: 1};
  ['#cv-ch-attr-seg button:first-of-type', '#cv-ch-view-chips button:first-of-type'].forEach(function(sel) {
    var b = document.querySelector(sel);
    if (b) _setSegPressed(b);
  });
  var aSel = document.getElementById('cv-ch-attr-sel');
  if (aSel) aSel.value = '';
  var inp = document.getElementById('cv-ch-q');
  if (inp) inp.value = '';
  applyCvChangeFilters(true);
}
function setCvChangeFilter(key, val, btn) {
  cvChState[key] = (btn && btn.classList.contains('filter-chip') && val && cvChState[key] === val) ? '' : val;
  cvChState.page = 1;
  if (btn) {
    var targetBtn = (cvChState[key] === '' && btn.parentNode) ? btn.parentNode.querySelector('button[data-val=""],button:first-of-type') : btn;
    _setSegPressed(targetBtn || btn);
  }
  applyCvChangeFilters(true);
}
function stepCvChangePage(delta) {
  var tbl = document.getElementById('cv-changes-table');
  if (!tbl) return;
  var cur = parseInt(tbl.getAttribute('data-page') || '1', 10) || 1;
  var pages = parseInt(tbl.getAttribute('data-pages') || '1', 10) || 1;
  var next = Math.max(1, Math.min(pages, cur + delta));
  if (next === cur) return;
  cvChState.page = next;
  _fetchCvChangesPage();
}
function _fetchCvChangesPage() {
  var tbl = document.getElementById('cv-changes-table');
  var tbody = tbl && tbl.querySelector('tbody');
  if (!tbl || !tbody) return;
  var q = ((document.getElementById('cv-ch-q') || {}).value || '').trim();
  var params = new URLSearchParams();
  params.set('vendor', tbl.getAttribute('data-vendor') || '');
  params.set('library', tbl.getAttribute('data-library') || '');
  params.set('name', tbl.getAttribute('data-check-name') || '');
  if (cvChState.attr) params.set('attr', cvChState.attr);
  if (cvChState.view) params.set('view', cvChState.view);
  if (q) params.set('q', q);
  params.set('page', String(cvChState.page || 1));
  params.set('page_size', tbl.getAttribute('data-page-size') || '100');

  var seq = ++_cvChFetchSeq;
  var countEl = document.getElementById('cv-ch-count');
  if (countEl) countEl.textContent = '加载中…';
  fetch((tbl.getAttribute('data-api-url') || '/api/v1/check/changes') + '?' + params.toString(), {credentials: 'same-origin'})
    .then(function(r) { return r.json(); })
    .then(function(data) {
      if (seq !== _cvChFetchSeq || !data || data.error) return;
      var rows = data.rows || [];
      if (!rows.length) {
        tbody.innerHTML = '<tr class="filter-empty-row"><td colspan="6"><span>当前筛选条件下没有匹配的对象变更明细。</span>'
          + '<button type="button" class="ghost btn-xs ml-xs" onclick="resetCvChangeFilters()">重置筛选</button></td></tr>';
      } else {
        tbody.innerHTML = rows.map(function(row) {
          if (row.row_kind === 'partial') {
            return '<tr><td><span class="tag tag-partial" translate="no">' + _escHtml(row.view) + ' PARTIAL</span> <span class="mono ml-xs" translate="no">' + _escHtml(row.path) + '</span></td>'
              + '<td>接口摘要</td><td>差异内容</td><td colspan="3" class="mono" translate="no">' + _escHtml(row.differences || '无接口变化（部分解析）') + '</td></tr>';
          }
          var oldV = (typeof row.old_value === 'object' && row.old_value !== null) ? JSON.stringify(row.old_value) : row.old_value;
          var newV = (typeof row.new_value === 'object' && row.new_value !== null) ? JSON.stringify(row.new_value) : row.new_value;
          return '<tr><td><div class="cv-ch-file-cell"><span class="chip" translate="no">' + _escHtml(row.view) + '</span><span class="mono" translate="no">' + _escHtml(row.path) + '</span></div></td>'
            + '<td><strong translate="no">' + _escHtml(row.object_type) + '</strong> · <span class="mono" translate="no">' + _escHtml(row.object_name) + '</span></td>'
            + '<td class="mono nowrap" translate="no">' + _escHtml(row.attribute) + '</td>'
            + '<td class="mono muted nowrap" translate="no">' + _escHtml(oldV) + '</td>'
            + '<td class="mono nowrap" translate="no"><strong>' + _escHtml(newV) + '</strong></td>'
            + '<td class="muted nowrap" translate="no">' + _escHtml(row.unit || '—') + '</td></tr>';
        }).join('');
      }
      tbl.setAttribute('data-page', String(data.page || 1));
      tbl.setAttribute('data-pages', String(data.pages || 1));
      var isFiltered = !!(cvChState.attr || cvChState.view || q);
      if (countEl) {
        countEl.textContent = (data.pages > 1 ? ('第 ' + data.page + '/' + data.pages + ' 页 · ') : '')
          + (isFiltered ? ('匹配 ' + data.matched + ' / ' + data.total + ' 条') : ('共 ' + data.total + ' 条'));
      }
      var rst = document.getElementById('cv-ch-reset');
      if (rst) rst.hidden = !isFiltered;
      var pager = document.getElementById('cv-ch-pager');
      var info = document.getElementById('cv-ch-pager-info');
      var prev = document.getElementById('cv-ch-prev-btn');
      var next = document.getElementById('cv-ch-next-btn');
      if (pager) pager.hidden = (data.pages <= 1);
      if (info) info.textContent = '显示第 ' + data.page + ' / ' + data.pages + ' 页 · 每页 ' + data.page_size + ' 条（匹配 ' + data.matched + ' / 共 ' + data.total + ' 条）';
      if (prev) prev.disabled = (data.page <= 1);
      if (next) next.disabled = (data.page >= data.pages);
    })
    .catch(function() { if (seq === _cvChFetchSeq && countEl) countEl.textContent = '加载失败'; });
}
function applyCvChangeFilters(immediate) {
  if (_isCvChServerPaged()) {
    if (_cvChFetchTimer) clearTimeout(_cvChFetchTimer);
    if (immediate === true) {
      _fetchCvChangesPage();
    } else {
      cvChState.page = 1;
      _cvChFetchTimer = setTimeout(_fetchCvChangesPage, 180);
    }
    return;
  }
  var q = ((document.getElementById('cv-ch-q') || {}).value || '').trim().toLowerCase();
  var rows = document.querySelectorAll('#cv-changes-table tbody tr:not(.filter-empty-row)');
  var total = rows.length, visible = 0;
  rows.forEach(function(tr) {
    var v = tr.getAttribute('data-view') || '', a = tr.getAttribute('data-attr') || '', hay = tr.getAttribute('data-search') || '';
    var ok = (!cvChState.view || v === cvChState.view) && (!cvChState.attr || a === cvChState.attr) && (!q || hay.indexOf(q) !== -1);
    tr.style.display = ok ? '' : 'none';
    if (ok) visible++;
  });
  var isFiltered = !!(cvChState.attr || cvChState.view || q);
  _syncFilterFeedback('cv-ch-count', 'cv-ch-reset', visible, total, isFiltered, '条');
  _toggleEmptyRow('#cv-changes-table', visible, 6, '当前筛选条件下没有匹配的对象变更明细。', resetCvChangeFilters);
}

/* Collapsible Left Navigation Sidebar (persisted, keyboard '[' shortcut, mobile drawer) */
function _syncSidebarAria() {
  var collapsed = document.documentElement.getAttribute('data-sidebar') === 'collapsed';
  var btn = document.getElementById('sidebar-toggle-btn');
  if (btn) {
    btn.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
    btn.setAttribute('aria-label', collapsed ? '展开左侧导航栏' : '收起左侧导航栏');
    btn.setAttribute('title', (collapsed ? '展开左侧导航栏' : '收起左侧导航栏') + ' ([)');
  }
}

function toggleSidebar(forceOpen) {
  var curCollapsed = document.documentElement.getAttribute('data-sidebar') === 'collapsed';
  var nextCollapsed = (typeof forceOpen === 'boolean') ? !forceOpen : !curCollapsed;
  if (nextCollapsed) {
    document.documentElement.setAttribute('data-sidebar', 'collapsed');
  } else {
    document.documentElement.removeAttribute('data-sidebar');
  }
  try { localStorage.setItem('ai_lib_sidebar_collapsed', nextCollapsed ? '1' : '0'); } catch (e) {}
  _syncSidebarAria();
}

var _sidebarSearchTimer = null;
var _sidebarReqSeq = 0;

function selectSidebarVendor(vendor) {
  var vSel = document.getElementById('sidebar-vendor-select');
  if (vSel) vSel.value = vendor || '';
  applySidebarLibraryFilters();
}

function resetSidebarLibFilters() {
  var inp = document.getElementById('sidebar-lib-filter');
  var vSel = document.getElementById('sidebar-vendor-select');
  var iSel = document.getElementById('sidebar-iptype-select');
  if (inp) inp.value = '';
  if (vSel) vSel.value = '';
  if (iSel) iSel.value = '';
  applySidebarLibraryFilters();
}

function applySidebarLibraryFilters() {
  var sec = document.getElementById('sidebar-libs-section');
  var inp = document.getElementById('sidebar-lib-filter');
  var vSel = document.getElementById('sidebar-vendor-select');
  var iSel = document.getElementById('sidebar-iptype-select');
  var resetBtn = document.getElementById('sidebar-filter-reset');
  var metaEl = document.getElementById('sidebar-filter-meta');
  var vendorDir = document.getElementById('sidebar-vendor-dir');
  var listEl = document.getElementById('sidebar-lib-list');
  var groupedEl = document.getElementById('sidebar-grouped-list');
  var viewAllLink = document.getElementById('sidebar-view-all-link');

  var q = inp ? (inp.value || '').trim() : '';
  var vendor = vSel ? (vSel.value || '').trim() : '';
  var ipType = iSel ? (iSel.value || '').trim() : '';
  var isFiltered = !!(q || vendor || ipType);
  if (resetBtn) resetBtn.hidden = !isFiltered;

  var isRemote = !!(sec && sec.getAttribute('data-remote-search') === '1');
  if (isRemote) {
    if (viewAllLink) {
      var u = '/?view=libraries';
      if (vendor) u += '&lib_vendor=' + encodeURIComponent(vendor);
      if (ipType) u += '&lib_iptype=' + encodeURIComponent(ipType);
      if (q) u += '&lib_q=' + encodeURIComponent(q);
      viewAllLink.href = u;
    }
    if (!isFiltered) {
      if (_sidebarSearchTimer) clearTimeout(_sidebarSearchTimer);
      if (vendorDir) vendorDir.hidden = false;
      if (listEl) { listEl.hidden = true; listEl.innerHTML = ''; }
      if (metaEl) { metaEl.hidden = true; metaEl.textContent = ''; }
      return;
    }
    if (vendorDir) vendorDir.hidden = true;
    if (listEl) listEl.hidden = false;
    if (metaEl) { metaEl.hidden = false; metaEl.textContent = '筛选中…'; }

    if (_sidebarSearchTimer) clearTimeout(_sidebarSearchTimer);
    var seq = ++_sidebarReqSeq;
    _sidebarSearchTimer = setTimeout(function() {
      var params = new URLSearchParams();
      params.set('limit', '40');
      if (q) params.set('q', q);
      if (vendor) params.set('vendor', vendor);
      if (ipType) params.set('ip_type', ipType);
      fetch('/api/v1/libraries?' + params.toString(), { credentials: 'same-origin' })
        .then(function(r) { return r.ok ? r.json() : null; })
        .then(function(data) {
          if (seq !== _sidebarReqSeq || !data || !Array.isArray(data.items) || !listEl) return;
          listEl.innerHTML = '';
          if (data.items.length === 0) {
            var emptyLi = document.createElement('li');
            emptyLi.className = 'sidebar-empty-hint';
            emptyLi.textContent = '无匹配来源库';
            listEl.appendChild(emptyLi);
          } else {
            data.items.forEach(function(item) {
              var li = document.createElement('li');
              var a = document.createElement('a');
              a.className = 'sidebar-lib-item';
              a.href = '/path/library?vendor=' + encodeURIComponent(item.vendor) + '&library=' + encodeURIComponent(item.library);
              a.title = item.vendor + ' / ' + item.library + (item.ip_type ? (' · ' + item.ip_type) : '');
              var s1 = document.createElement('span');
              s1.className = 'sidebar-lib-name';
              s1.setAttribute('translate', 'no');
              s1.textContent = item.library;
              var s2 = document.createElement('span');
              s2.className = 'sidebar-lib-vendor';
              s2.setAttribute('translate', 'no');
              s2.textContent = vendor ? (item.ip_type || item.vendor) : item.vendor;
              a.appendChild(s1);
              a.appendChild(s2);
              li.appendChild(a);
              listEl.appendChild(li);
            });
          }
          if (metaEl) {
            var shown = data.items.length;
            var matched = Number(data.matched || shown);
            metaEl.textContent = (matched > shown)
              ? ('展示前 ' + shown + ' / 共 ' + matched + ' 个匹配库')
              : ('匹配 ' + matched + ' / ' + Number(data.total || matched) + ' 库');
            metaEl.hidden = false;
          }
        })
        .catch(function() {
          if (seq === _sidebarReqSeq && metaEl) metaEl.textContent = '筛选请求失败';
        });
    }, 150);
    return;
  }

  var ql = q.toLowerCase();
  var visible = 0;
  var total = 0;

  if (groupedEl) {
    groupedEl.querySelectorAll('details.sidebar-vendor-folder').forEach(function(folder) {
      var fv = folder.getAttribute('data-vendor') || '';
      var folderMatches = 0;
      folder.querySelectorAll('li[data-vendor]').forEach(function(li) {
        total++;
        var v = li.getAttribute('data-vendor') || '';
        var it = li.getAttribute('data-iptype') || '';
        var hay = li.getAttribute('data-search') || '';
        var ok = (!vendor || v === vendor) && (!ipType || it === ipType) && (!ql || hay.indexOf(ql) !== -1);
        li.style.display = ok ? '' : 'none';
        if (ok) { visible++; folderMatches++; }
      });
      folder.hidden = isFiltered && folderMatches === 0;
      if (isFiltered && folderMatches > 0) folder.open = true;
    });
  } else if (listEl) {
    listEl.querySelectorAll('li[data-vendor]').forEach(function(li) {
      total++;
      var v = li.getAttribute('data-vendor') || '';
      var it = li.getAttribute('data-iptype') || '';
      var hay = li.getAttribute('data-search') || '';
      var ok = (!vendor || v === vendor) && (!ipType || it === ipType) && (!ql || hay.indexOf(ql) !== -1);
      li.style.display = ok ? '' : 'none';
      if (ok) visible++;
    });
  }

  if (metaEl) {
    if (isFiltered) {
      metaEl.textContent = '匹配 ' + visible + ' / ' + total + ' 库';
      metaEl.hidden = false;
    } else {
      metaEl.hidden = true;
    }
  }
}

function filterSidebarLibraries(q) {
  var inp = document.getElementById('sidebar-lib-filter');
  if (inp && typeof q === 'string' && inp.value !== q) inp.value = q;
  applySidebarLibraryFilters();
}

(function initSidebar() {
  _syncSidebarAria();
  document.addEventListener('keydown', function(e) {
    var tag = (e.target && e.target.tagName) ? e.target.tagName.toLowerCase() : '';
    var editable = tag === 'input' || tag === 'textarea' || tag === 'select' || (e.target && e.target.isContentEditable);
    if (e.key === '[' && !e.ctrlKey && !e.metaKey && !e.altKey && !editable) {
      e.preventDefault();
      toggleSidebar();
    } else if (e.key === 'Escape' && window.innerWidth < 1080) {
      if (document.documentElement.getAttribute('data-sidebar') !== 'collapsed') {
        toggleSidebar(false);
      }
    }
  });
})();

/* Overview Focused View Switcher (Left Sidebar + Collapsed Fallback Bar + URL Sync) */
var _OVERVIEW_META = {
  activity: ['工作台总览', '核查外部来源是否就绪，集中查看近期新增库、RAW 交付与 Formal (NL) 快照变动。'],
  layers:   ['同步状态与 Formal (NL) 健康', '按外部来源归档、有效版本与文件索引逐项核对同步规模，并按需分步更新。'],
  json:     ['数据归档文件明细', '切换下方筛选项自动生效，快速定位各归档文件的状态与更新时间。'],
  history:  ['同步日志', '按时间倒序留存每次同步批次的变更记录与异常明细。'],
  config:   ['工作区设置', '修改后可「仅保存配置」即时生效，或选择「保存并立即同步」执行同步。']
};
var _currentPipelineTab = 'layers';

function switchActivityTab(tabName, btn) {
  var target = (tabName === 'nl') ? 'nl' : 'raw';
  ['raw', 'nl'].forEach(function(k) {
    var pane = document.getElementById('act-pane-' + k);
    if (pane) pane.hidden = (k !== target);
    var tabBtn = document.getElementById('act-tab-' + k);
    if (tabBtn) {
      var active = (k === target);
      tabBtn.classList.toggle('active', active);
      tabBtn.setAttribute('aria-selected', active ? 'true' : 'false');
    }
  });
}

function switchPipelineTab(tabName, btn, moveFocus) {
  if (tabName === 'config') {
    switchOverviewView('config', btn, moveFocus);
    return;
  }
  if (tabName !== 'layers' && tabName !== 'json' && tabName !== 'history') tabName = 'layers';
  var targetPane = document.getElementById('sync-pane-' + tabName);
  if (targetPane && targetPane.getAttribute('data-lazy-url')) {
    window.location.href = targetPane.getAttribute('data-lazy-url');
    return;
  }
  _currentPipelineTab = tabName;
  ['activity', 'libraries', 'catalog', 'pipeline', 'config'].forEach(function(d) {
    var h = document.getElementById('domain-head-' + d);
    if (h) h.hidden = (d !== 'pipeline');
  });
  document.querySelectorAll('.sync-pane').forEach(function(pane) {
    pane.hidden = (pane.id !== 'sync-pane-' + tabName);
  });
  var meta = _OVERVIEW_META[tabName];
  if (meta) {
    var titleEl = document.getElementById('sync-center-title');
    var descEl = document.getElementById('sync-center-desc');
    if (titleEl) titleEl.textContent = meta[0];
    if (descEl) descEl.textContent = meta[1];
  }
  var seg = document.getElementById('pipeline-sub-seg');
  if (seg) {
    seg.querySelectorAll('button[data-pipe-tab]').forEach(function(b) {
      var active = b.getAttribute('data-pipe-tab') === tabName;
      b.classList.toggle('active', active);
      b.setAttribute('aria-selected', active ? 'true' : 'false');
      b.setAttribute('tabindex', active ? '0' : '-1');
      if (active && moveFocus && b === btn) b.focus();
    });
  }
  try {
    var url = new URL(window.location.href);
    url.searchParams.set('view', tabName);
    history.replaceState(null, '', url.pathname + url.search);
  } catch (e) {}
  var crumbEl = document.getElementById('topbar-crumb-curr');
  if (crumbEl) crumbEl.textContent = '同步与系统运维';
}

function switchOverviewView(name, btn, moveFocus) {
  var syncSec = document.getElementById('sync-center-section');
  var libSec = document.getElementById('libraries-section');
  if (!syncSec && !libSec) return;

  var domain = name;
  var pipeTab = null;
  if (name === 'layers' || name === 'json' || name === 'history') {
    domain = 'pipeline';
    pipeTab = name;
  } else if (name === 'pipeline') {
    domain = 'pipeline';
    pipeTab = _currentPipelineTab || 'layers';
  }
  if (domain === 'libraries' && libSec && libSec.getAttribute('data-lazy-url')) {
    window.location.href = libSec.getAttribute('data-lazy-url');
    return;
  }
  if (domain === 'activity') {
    var actPane = document.getElementById('sync-pane-activity');
    if (actPane && actPane.getAttribute('data-lazy-url')) {
      window.location.href = actPane.getAttribute('data-lazy-url');
      return;
    }
  }
  if (domain === 'pipeline' && pipeTab === 'json') {
    var jsonPane = document.getElementById('sync-pane-json');
    if (jsonPane && jsonPane.getAttribute('data-lazy-url')) {
      window.location.href = jsonPane.getAttribute('data-lazy-url');
      return;
    }
  }

  // Switch domain-scoped page heads & readiness strip
  ['activity', 'libraries', 'catalog', 'pipeline', 'config'].forEach(function(d) {
    var h = document.getElementById('domain-head-' + d);
    if (h) h.hidden = (d !== domain);
  });
  var rdStrip = document.getElementById('activity-readiness-strip');
  if (rdStrip) rdStrip.hidden = (domain !== 'activity');
  var syncHead = document.getElementById('sync-center-head');
  if (syncHead) syncHead.hidden = (domain === 'activity');

  var catSec = document.getElementById('catalog-section');
  var isLibs = (domain === 'libraries');
  var isCat = (domain === 'catalog');
  if (syncSec) syncSec.hidden = (isLibs || isCat);
  if (libSec) libSec.hidden = !isLibs;
  if (catSec) catSec.hidden = !isCat;
  if (isCat && typeof window.initCatalogSearchPanel === 'function') {
    window.initCatalogSearchPanel();
  }

  var pipeSeg = document.getElementById('pipeline-sub-seg');
  if (pipeSeg) {
    pipeSeg.hidden = (domain !== 'pipeline' && domain !== 'config');
    if (domain === 'config') {
      pipeSeg.querySelectorAll('button[data-pipe-tab]').forEach(function(b) {
        var active = b.getAttribute('data-pipe-tab') === 'config';
        b.classList.toggle('active', active);
        b.setAttribute('aria-selected', active ? 'true' : 'false');
        b.setAttribute('tabindex', active ? '0' : '-1');
      });
    }
  }
  var toLibsBtn = document.getElementById('overview-to-libs-btn');
  if (toLibsBtn) toLibsBtn.hidden = true;

  if (!isLibs && !isCat) {
    var paneName = (domain === 'pipeline') ? pipeTab : domain;
    if (domain === 'pipeline') {
      switchPipelineTab(pipeTab);
    } else {
      document.querySelectorAll('.sync-pane').forEach(function(pane) {
        pane.hidden = (pane.id !== 'sync-pane-' + paneName);
      });
      var meta = _OVERVIEW_META[paneName];
      if (meta) {
        var titleEl = document.getElementById('sync-center-title');
        var descEl = document.getElementById('sync-center-desc');
        if (titleEl) titleEl.textContent = meta[0];
        if (descEl) descEl.textContent = meta[1];
      }
    }
  }

  if (domain === 'config' && typeof window.initWorkspaceConfigCenter === 'function') {
    window.initWorkspaceConfigCenter();
  }

  var navHighlight = (domain === 'config') ? 'pipeline' : domain;
  document.querySelectorAll('[data-overview-nav]').forEach(function(el) {
    var active = el.getAttribute('data-overview-nav') === navHighlight;
    el.classList.toggle('active', active);
    if (el.getAttribute('role') === 'tab') {
      el.setAttribute('aria-selected', active ? 'true' : 'false');
      el.setAttribute('tabindex', active ? '0' : '-1');
    } else {
      el.setAttribute('aria-current', active ? 'page' : 'false');
    }
    if (active && moveFocus && el === btn) el.focus();
  });

  try {
    var url = new URL(window.location.href);
    if (domain === 'activity') url.searchParams.delete('view');
    else if (domain === 'pipeline') url.searchParams.set('view', pipeTab);
    else url.searchParams.set('view', domain);
    history.replaceState(null, '', url.pathname + url.search);
  } catch (e) {}
  var crumbEl = document.getElementById('topbar-crumb-curr');
  if (crumbEl) {
    var _crumbMap = {activity: '工作台总览', libraries: 'IP 库清单', catalog: '跨库检索', pipeline: '同步与系统设置', config: '同步与系统设置 · 工作区设置'};
    if (_crumbMap[domain]) crumbEl.textContent = _crumbMap[domain];
  }

  if (window.innerWidth < 1080) {
    toggleSidebar(false);
  }
}

function switchSyncTab(name, btn, moveFocus) {
  switchOverviewView(name, btn, moveFocus);
}

function jumpToIssueLibraries() {
  switchOverviewView('libraries');
  var issueBtn = document.querySelector('#lib-status-seg button[data-status="issue"]');
  if (issueBtn) issueBtn.click();
  var sec = document.getElementById('libraries-section');
  if (sec && typeof sec.scrollIntoView === 'function') {
    sec.scrollIntoView({behavior: 'smooth', block: 'start'});
  }
}

(function initOverviewCollapsedTabs() {
  var seg = document.getElementById('overview-collapsed-seg');
  if (!seg) return;
  seg.addEventListener('keydown', function(e) {
    var tabs = Array.prototype.slice.call(seg.querySelectorAll('button[role="tab"]'));
    var idx = tabs.indexOf(document.activeElement);
    if (idx === -1) return;
    var next = null;
    if (e.key === 'ArrowRight') next = (idx + 1) % tabs.length;
    else if (e.key === 'ArrowLeft') next = (idx - 1 + tabs.length) % tabs.length;
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = tabs.length - 1;
    if (next !== null) {
      e.preventDefault();
      var target = tabs[next];
      switchOverviewView(target.getAttribute('data-overview-nav'), target, true);
    }
  });
})();

/* Overview Activity Tables: Instant Zero-Click Filters (#recent-raw-table & #recent-nl-table) */
function formatLocalUtcString(raw, fmt, prefix) {
  if (!raw) return '';
  var norm = String(raw).trim();
  if (/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}(:\d{2})?$/.test(norm)) {
    norm = norm.replace(' ', 'T') + 'Z';
  }
  if (norm.indexOf('T') === -1) return '';
  var d = new Date(norm);
  if (isNaN(d.getTime())) return '';
  function pad2(n) { return n < 10 ? ('0' + n) : String(n); }
  function tzLabel(dt) {
    var offMin = -dt.getTimezoneOffset();
    var sign = offMin >= 0 ? '+' : '-';
    var absMin = Math.abs(offMin);
    var hh = Math.floor(absMin / 60);
    var mm = absMin % 60;
    return 'UTC' + sign + hh + (mm ? (':' + pad2(mm)) : '');
  }
  var pfx = prefix || '';
  if (fmt === 'full') {
    return pfx + d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate())
      + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ' (' + tzLabel(d) + ')';
  }
  if (fmt === 'datetime-sec') {
    return pfx + d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate())
      + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }
  if (fmt === 'datetime') {
    return pfx + d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate())
      + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }
  return pfx + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate())
    + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
}
(function hydrateLocalTimestamps() {
  var nodes = document.querySelectorAll('.js-local-ts[data-utc-iso]');
  if (!nodes.length) return;
  nodes.forEach(function(el) {
    var raw = el.getAttribute('data-utc-iso') || '';
    var fmt = el.getAttribute('data-fmt') || 'short';
    var prefix = el.getAttribute('data-prefix') || '';
    var out = formatLocalUtcString(raw, fmt, prefix);
    if (!out) return;
    el.textContent = out;
    if (!el.getAttribute('title')) {
      el.setAttribute('title', 'UTC: ' + raw);
    }
  });
})();

var rawActState = {kind: 'all', eff: ''};
function setRawActFilter(key, val, btn) {
  if (typeof val === 'object' && val !== null && !btn) {
    btn = val; val = key; key = 'kind';
  }
  if (btn && btn.classList.contains('filter-chip') && val && rawActState[key] === val) {
    rawActState[key] = '';
    var resetChip = btn.parentNode && btn.parentNode.querySelector('button[data-val=""],button:first-of-type');
    _setSegPressed(resetChip || btn);
  } else {
    rawActState[key] = val;
    if (btn) _setSegPressed(btn);
  }
  applyRawActFilters();
}
function resetRawActFilters() {
  rawActState = {kind: 'all', eff: ''};
  ['#raw-act-seg button:first-of-type', '#raw-act-state-chips button:first-of-type'].forEach(function(sel) {
    var b = document.querySelector(sel);
    if (b) _setSegPressed(b);
  });
  var inp = document.getElementById('raw-act-search');
  if (inp) inp.value = '';
  applyRawActFilters();
}
function applyRawActFilters() {
  var q = ((document.getElementById('raw-act-search') || {}).value || '').trim().toLowerCase();
  var rows = document.querySelectorAll('#recent-raw-table tbody tr:not(.filter-empty-row)');
  var total = rows.length, visible = 0;
  rows.forEach(function(tr) {
    var k = tr.getAttribute('data-kind') || '';
    var eff = tr.getAttribute('data-eff-state') || '';
    var mixed = tr.getAttribute('data-mixed') === '1';
    var hay = tr.getAttribute('data-search') || '';
    var ok = true;
    if (rawActState.kind !== 'all' && k !== rawActState.kind) ok = false;
    if (rawActState.eff === 'MIXED' && !mixed) ok = false;
    else if (rawActState.eff && rawActState.eff !== 'MIXED' && eff !== rawActState.eff) ok = false;
    if (q && hay.indexOf(q) === -1) ok = false;
    tr.style.display = ok ? '' : 'none';
    if (ok) visible++;
  });
  var isFiltered = !!(rawActState.kind !== 'all' || rawActState.eff || q);
  _syncFilterFeedback('raw-act-count', 'raw-act-reset', visible, total, isFiltered, '条');
  _toggleEmptyRow('#recent-raw-table', visible, 6, '当前筛选条件下没有匹配的 RAW 交付变动。', resetRawActFilters);
}

var nlActState = {kind: 'all', stage: ''};
function setNlActFilter(key, val, btn) {
  if (typeof val === 'object' && val !== null && !btn) {
    btn = val; val = key; key = 'kind';
  }
  if (btn && btn.classList.contains('filter-chip') && val && nlActState[key] === val) {
    nlActState[key] = '';
    var resetChip = btn.parentNode && btn.parentNode.querySelector('button[data-val=""],button:first-of-type');
    _setSegPressed(resetChip || btn);
  } else {
    nlActState[key] = val;
    if (btn) _setSegPressed(btn);
  }
  applyNlActFilters();
}
function resetNlActFilters() {
  nlActState = {kind: 'all', stage: ''};
  ['#nl-act-seg button:first-of-type', '#nl-act-stage-chips button:first-of-type'].forEach(function(sel) {
    var b = document.querySelector(sel);
    if (b) _setSegPressed(b);
  });
  var inp = document.getElementById('nl-act-search');
  if (inp) inp.value = '';
  applyNlActFilters();
}
function applyNlActFilters() {
  var q = ((document.getElementById('nl-act-search') || {}).value || '').trim().toLowerCase();
  var rows = document.querySelectorAll('#recent-nl-table tbody tr:not(.filter-empty-row)');
  var total = rows.length, visible = 0;
  rows.forEach(function(tr) {
    var k = tr.getAttribute('data-kind') || '';
    var stg = tr.getAttribute('data-stage') || '';
    var hay = tr.getAttribute('data-search') || '';
    var ok = true;
    if (nlActState.kind !== 'all' && k !== nlActState.kind) ok = false;
    if (nlActState.stage && stg !== nlActState.stage) ok = false;
    if (q && hay.indexOf(q) === -1) ok = false;
    tr.style.display = ok ? '' : 'none';
    if (ok) visible++;
  });
  var isFiltered = !!(nlActState.kind !== 'all' || nlActState.stage || q);
  _syncFilterFeedback('nl-act-count', 'nl-act-reset', visible, total, isFiltered, '条');
  _toggleEmptyRow('#recent-nl-table', visible, 5, '当前筛选条件下没有匹配的 Formal (NL) 快照变动。', resetNlActFilters);
}

/* Pipeline Sync Runs History Filter */
var syncRunsState = {layer: 'all', status: ''};
function resetSyncRunsFilters() {
  syncRunsState = {layer: 'all', status: ''};
  ['#sync-runs-layer-seg button:first-of-type', '#sync-runs-status-chips button:first-of-type'].forEach(function(sel) {
    var b = document.querySelector(sel);
    if (b) _setSegPressed(b);
  });
  var inp = document.getElementById('sync-runs-search');
  if (inp) inp.value = '';
  applySyncRunsFilters();
}
function setSyncRunsFilter(key, val, btn) {
  if (btn && btn.classList.contains('filter-chip') && val && syncRunsState[key] === val) {
    syncRunsState[key] = '';
    var resetChip = btn.parentNode && btn.parentNode.querySelector('button[data-val=""],button:first-of-type');
    _setSegPressed(resetChip || btn);
  } else {
    syncRunsState[key] = val;
    if (btn) _setSegPressed(btn);
  }
  applySyncRunsFilters();
}
function applySyncRunsFilters() {
  var q = ((document.getElementById('sync-runs-search') || {}).value || '').trim().toLowerCase();
  var rows = document.querySelectorAll('#recent-sync-runs-table tbody tr:not(.filter-empty-row)');
  var total = rows.length, visible = 0;
  rows.forEach(function(tr) {
    var lyr = tr.getAttribute('data-layer') || '';
    var st = tr.getAttribute('data-status') || '';
    var hay = tr.getAttribute('data-search') || '';
    var ok = (syncRunsState.layer === 'all' || lyr === syncRunsState.layer)
      && (!syncRunsState.status || st === syncRunsState.status)
      && (!q || hay.indexOf(q) !== -1);
    tr.style.display = ok ? '' : 'none';
    if (ok) visible++;
  });
  var isFiltered = !!(syncRunsState.layer !== 'all' || syncRunsState.status || q);
  _syncFilterFeedback('sync-runs-count', 'sync-runs-reset', visible, total, isFiltered, '条');
  _toggleEmptyRow('#recent-sync-runs-table', visible, 5, '当前筛选条件下没有匹配的同步批次记录。', resetSyncRunsFilters);
}

/* Declarative Zero-Click Auto-Filter Engine for GET Server Tables (IME-safe debounce + focus restore) */
(function initAutoFilterForms() {
  try {
    var refocusName = sessionStorage.getItem('ai_lib_refocus_search');
    if (refocusName) {
      sessionStorage.removeItem('ai_lib_refocus_search');
      var targetInput = document.querySelector('form[data-auto-filter="1"] input[type="search"][name="' + refocusName + '"]');
      if (targetInput && !targetInput.closest('[hidden]')) {
        targetInput.focus();
        var len = targetInput.value.length;
        try { targetInput.setSelectionRange(len, len); } catch (e) {}
      }
    }
  } catch (e) {}

  document.querySelectorAll('form[data-auto-filter="1"]').forEach(function(form) {
    var submitNow = function(rememberSearchName) {
      if (rememberSearchName) {
        try { sessionStorage.setItem('ai_lib_refocus_search', rememberSearchName); } catch (e) {}
      }
      var pageInputs = form.querySelectorAll('input[name="page"], input[name="json_page"]');
      pageInputs.forEach(function(pi) { pi.value = '1'; });
      form.submit();
    };

    form.querySelectorAll('select, input[type="checkbox"], input[type="radio"]').forEach(function(ctrl) {
      ctrl.addEventListener('change', function() { submitNow(null); });
    });

    form.querySelectorAll('input[type="search"]').forEach(function(inp) {
      var timer = null;
      var composing = false;
      var lastVal = inp.value;
      inp.addEventListener('compositionstart', function() { composing = true; });
      inp.addEventListener('compositionend', function() {
        composing = false;
        if (inp.value !== lastVal) {
          clearTimeout(timer);
          timer = setTimeout(function() {
            if (inp.value !== lastVal) submitNow(inp.name);
          }, 320);
        }
      });
      inp.addEventListener('input', function() {
        if (composing) return;
        clearTimeout(timer);
        timer = setTimeout(function() {
          if (inp.value !== lastVal) submitNow(inp.name);
        }, 320);
      });
      inp.addEventListener('search', function() {
        clearTimeout(timer);
        if (inp.value !== lastVal) submitNow(inp.name);
      });
    });
  });
})();

/* Level 3 Timeline Toggle & Copy */
function toggleTimeline(id, btn) {
  var row = document.getElementById(id);
  if (!row) return;
  var show = (row.style.display === 'none' || !row.style.display);
  row.style.display = show ? 'table-row' : 'none';
  btn.setAttribute('aria-expanded', show ? 'true' : 'false');
  btn.textContent = show ? '收起' : '展开';
}

var _COPY_OK_SVG = '<svg class="ico ico-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>';

function copyPath(btn, text) {
  var done = function() {
    if (btn.classList.contains('copy-icon-btn')) {
      var origHtml = btn.getAttribute('data-orig-html') || btn.innerHTML;
      btn.setAttribute('data-orig-html', origHtml);
      btn.innerHTML = _COPY_OK_SVG;
      btn.classList.add('copied');
      setTimeout(function() {
        btn.innerHTML = origHtml;
        btn.classList.remove('copied');
      }, 1200);
      return;
    }
    var orig = btn.getAttribute('data-orig-label') || btn.textContent;
    btn.setAttribute('data-orig-label', orig);
    btn.textContent = '已复制';
    btn.classList.add('copied');
    setTimeout(function() {
      btn.textContent = orig;
      btn.classList.remove('copied');
    }, 1200);
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done).catch(function() {});
  } else {
    var i = document.createElement('input');
    i.value = text;
    document.body.appendChild(i);
    i.select();
    document.execCommand('copy');
    document.body.removeChild(i);
    done();
  }
}

function _shellQuote(p) {
  return "'" + String(p || '').replace(/'/g, "'\\''") + "'";
}

function getDiffCommand() {
  return (document.documentElement.getAttribute('data-diff-cmd') || 'vimdiff').trim() || 'vimdiff';
}

function copyDiffCmd(btn, oldPath, newPath) {
  if (!oldPath || !newPath) return;
  copyPath(btn, getDiffCommand() + ' ' + _shellQuote(oldPath) + ' ' + _shellQuote(newPath));
}

function _resolveRowPaths(tr) {
  if (!tr) return { op: '', np: '' };
  var tbl = tr.closest ? tr.closest('table') : null;
  var relEl = tr.querySelector ? tr.querySelector('.col-path') : null;
  var rel = relEl ? (relEl.textContent || '').trim() : '';
  var troot = tbl ? (tbl.dataset.troot || '') : '';
  var broot = tbl ? (tbl.dataset.broot || '') : '';
  var np = tr.dataset.np || (tr.dataset.nt && troot && rel ? (troot + '/' + rel) : '');
  var op = tr.dataset.op || (tr.dataset.bo && broot && rel ? (broot + '/' + rel) : '');
  return { op: op, np: np };
}

function copyRowPath(btn) {
  var tr = btn && btn.closest && btn.closest('tr');
  var rp = _resolveRowPaths(tr);
  var p = rp.np || rp.op;
  if (p) copyPath(btn, p);
}

function copyRowDiff(btn) {
  var tr = btn && btn.closest && btn.closest('tr');
  var rp = _resolveRowPaths(tr);
  if (rp.op && rp.np) copyDiffCmd(btn, rp.op, rp.np);
}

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
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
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
    (list || []).forEach(function(p) {
      var c = String(p.category || 'FACTS').toUpperCase();
      if (!map[c]) map[c] = [];
      map[c].push(p);
    });
    return CAT_ORDER.filter(function(k) { return map[k] && map[k].length; }).map(function(k) {
      return { key: k, meta: CAT_META[k] || { label: k, desc: '' }, plugins: map[k] };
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
      return '<div class="field cfg-param-field"><label for="' + esc(fid) + '">' + esc(f.label) + '</label>'
        + '<input id="' + esc(fid) + '" type="text" class="ctrl-sm mono" data-pkey="' + esc(f.key) + '" data-ptype="string" value="' + esc(val == null ? '' : val) + '" placeholder="' + esc(f.placeholder || '') + '" autocomplete="off" spellcheck="false">'
        + helpHtml + '</div>';
    }).join('') + '</div>';
  }

  function collectParamFields(plugin, rootEl) {
    var grid = rootEl && rootEl.querySelector('.cfg-param-grid[data-param-plugin="' + plugin.name + '"]');
    if (!grid) return null;
    var schema = plugin.param_schema || [];
    var out = {};
    schema.forEach(function(f) {
      var el = grid.querySelector('[data-pkey="' + f.key + '"]');
      if (!el) return;
      var val;
      if (f.type === 'bool') {
        val = !!el.checked;
      } else if (f.type === 'string_list') {
        val = parseTokens(el.value);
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
    return {
      vt_prefixes: vtList,
      enable_typical_rc: enTyp,
      process_aliases: procAliases,
      rc_base_aliases: rcBaseAliases,
      cc_axis_aliases: ccAliases,
      rc_semantic_map: semMap
    };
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
    var paramsMap = {};
    (_ws.cfg.available_plugins || []).forEach(function(p) {
      if ((p.param_schema || []).length) {
        var collected = collectParamFields(p, root);
        if (collected && Object.keys(collected).length) paramsMap[p.name] = collected;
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

      // Structured plugin params delta relative to inherited
      var inhParams = inh.plugin_params || {};
      var overrideParams = {};
      (d.available_plugins || []).forEach(function(p) {
        if ((p.param_schema || []).length) {
          var col = collectParamFields(p, formEl) || {};
          var parentP = inhParams[p.name] || {};
          if (!deepEqual(col, parentP)) {
            overrideParams[p.name] = col;
          }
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

/* Check Console: Corner Scope Jump & Interactive EDA Script File Picker (.db / .lef / .lib) */
window.openCornerScopePreview = function() {
  var det = document.getElementById('liberty-check-preview');
  if (!det) return;
  det.open = true;
  var blk = document.getElementById('scope-corner-block') || det;
  if (blk && blk.scrollIntoView) blk.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
};

(function initScriptExportModal() {
  var _seMeta = null;
  var _seLoaded = false;
  var _seLoading = false;

  function getMeta() {
    if (_seMeta) return _seMeta;
    var el = document.getElementById('script-export-data');
    if (!el) return null;
    try { _seMeta = JSON.parse(el.textContent || '{}'); } catch (e) { _seMeta = null; }
    return _seMeta;
  }

  function closeMenus() {
    document.querySelectorAll('details.action-menu[open]').forEach(function(d) { d.open = false; });
  }

  function _populateFileList(kind, files, emptyMsg) {
    var list = document.getElementById('se-list-' + kind);
    if (!list) return;
    if (!files || !files.length) {
      list.innerHTML = '<p class="muted text-xs">' + _escHtml(emptyMsg) + '</p>';
      return;
    }
    var html = files.map(function(f) {
      var p = f.path || '';
      return '<label class="script-file-item" data-search="' + _escHtml(p.toLowerCase()) + '">'
        + '<input type="checkbox" name="se_' + kind + '" value="' + _escHtml(p) + '" checked onchange="updateScriptSelectedCounts()">'
        + '<span class="mono text-xs" translate="no">' + _escHtml(p) + '</span></label>';
    }).join('');
    list.innerHTML = html;
  }

  function _ensureScriptFilesLoaded() {
    if (_seLoaded || _seLoading) return;
    var meta = getMeta();
    if (!meta || !meta.files_url) return;
    if (!meta.db_count && !meta.lef_count && !meta.lib_count) {
      _seLoaded = true;
      return;
    }
    _seLoading = true;
    var st = document.getElementById('se-status');
    if (st) st.textContent = '正在加载本版本文件清单…';
    var params = new URLSearchParams();
    params.set('vendor', meta.vendor || '');
    params.set('library', meta.library || '');
    params.set('revision', meta.revision || '');
    if (meta.business_ip) params.set('ip', meta.business_ip);
    fetch(meta.files_url + '?' + params.toString(), { credentials: 'same-origin' })
      .then(function(r) { return r.json(); })
      .then(function(data) {
        _seLoading = false;
        if (!data || data.error) {
          if (st) st.textContent = '加载文件清单失败：' + (data && data.error || '未知错误');
          return;
        }
        _seLoaded = true;
        _populateFileList('db', data.db_files || [], '当前有效版无 .db 文件（若用 PT 检查，可在下方勾选 .lib 或补充 .db 交付）。');
        _populateFileList('lef', data.lef_files || [], '当前有效版无 .lef 文件。');
        _populateFileList('lib', data.lib_files || [], '当前有效版无 .lib 文件。');
        window.updateScriptSelectedCounts();
        if (st) st.textContent = '将直接按当前勾选的有效版成员路径生成 .csh';
      })
      .catch(function(err) {
        _seLoading = false;
        if (st) st.textContent = '加载文件清单失败：' + (err && err.message ? err.message : err);
      });
  }

  window.openScriptExportModal = function(defaultTpl) {
    closeMenus();
    var dlg = document.getElementById('script-export-modal');
    if (!dlg) return;
    var tplSel = document.getElementById('se-template');
    if (tplSel && defaultTpl) {
      for (var i = 0; i < tplSel.options.length; i++) {
        if (tplSel.options[i].value === defaultTpl) { tplSel.value = defaultTpl; break; }
      }
    }
    var warnBox = document.getElementById('se-warnings');
    if (warnBox) { warnBox.hidden = true; warnBox.textContent = ''; }
    var prevWrap = document.getElementById('se-preview-wrap');
    if (prevWrap) prevWrap.hidden = true;
    window.onScriptTemplateChange();
    if (_seLoaded) window.updateScriptSelectedCounts();
    if (!dlg.open) dlg.showModal();
    _ensureScriptFilesLoaded();
  };

  window.closeScriptExportModal = function() {
    var dlg = document.getElementById('script-export-modal');
    if (dlg && dlg.open) dlg.close();
  };

  window.onScriptTemplateChange = function() {
    var tplSel = document.getElementById('se-template');
    var outInp = document.getElementById('se-output-dir');
    var meta = getMeta();
    if (!tplSel || !meta) return;
    var tpl = tplSel.value || 'pt_check';
    var ipPart = meta.business_ip ? ('__' + meta.business_ip) : '';
    if (outInp) outInp.placeholder = './run_' + tpl + '_' + meta.library + ipPart + '_' + meta.revision;
  };

  window.toggleScriptFileGroup = function(kind, checked) {
    var list = document.getElementById('se-list-' + kind);
    if (!list) return;
    list.querySelectorAll('label.script-file-item').forEach(function(lbl) {
      if (lbl.hidden) return;
      var cb = lbl.querySelector('input[type="checkbox"]');
      if (cb) cb.checked = !!checked;
    });
    window.updateScriptSelectedCounts();
  };

  var _seFilterState = {
    db: { mode: 'all', corner: '' },
    lef: { mode: 'all', corner: '' },
    lib: { mode: 'all', corner: '' }
  };

  window.setScriptSelMode = function(kind, mode, btn) {
    if (!_seFilterState[kind]) return;
    _seFilterState[kind].mode = mode || 'all';
    if (btn) _setSegPressed(btn);
    window.applyScriptFileFilter(kind);
  };

  window.toggleScriptCorner = function(kind, corner, btn) {
    if (!_seFilterState[kind]) return;
    var next = (_seFilterState[kind].corner === corner) ? '' : corner;
    _seFilterState[kind].corner = next;
    if (btn && btn.parentNode) {
      btn.parentNode.querySelectorAll('button[data-corner]').forEach(function(b) {
        var on = !!next && b.getAttribute('data-corner') === next;
        b.classList.toggle('active', on);
        b.setAttribute('aria-pressed', on ? 'true' : 'false');
      });
    }
    window.applyScriptFileFilter(kind);
  };

  window.applyScriptFileFilter = function(kind) {
    var list = document.getElementById('se-list-' + kind);
    if (!list) return;
    var st = _seFilterState[kind] || { mode: 'all', corner: '' };
    var qEl = document.getElementById('se-q-' + kind);
    var needle = String(qEl ? qEl.value : '').trim().toLowerCase();
    var corner = String(st.corner || '').toLowerCase();
    list.querySelectorAll('label.script-file-item').forEach(function(lbl) {
      var hay = lbl.getAttribute('data-search') || '';
      var cb = lbl.querySelector('input[type="checkbox"]');
      var checked = !!(cb && cb.checked);
      var ok = true;
      if (st.mode === 'checked' && !checked) ok = false;
      if (st.mode === 'unchecked' && checked) ok = false;
      if (corner && hay.indexOf(corner) === -1) ok = false;
      if (needle && hay.indexOf(needle) === -1) ok = false;
      lbl.hidden = !ok;
    });
  };

  window.filterScriptFiles = function(kind, q) {
    var qEl = document.getElementById('se-q-' + kind);
    if (qEl && typeof q === 'string' && qEl.value !== q) qEl.value = q;
    window.applyScriptFileFilter(kind);
  };

  window.updateScriptSelectedCounts = function() {
    ['db', 'lef', 'lib'].forEach(function(kind) {
      var list = document.getElementById('se-list-' + kind);
      var cntEl = document.getElementById('se-' + kind + '-count');
      if (!list || !cntEl) return;
      var all = list.querySelectorAll('input[type="checkbox"]');
      var checked = list.querySelectorAll('input[type="checkbox"]:checked');
      cntEl.textContent = checked.length + ' / ' + all.length;
      if (_seFilterState[kind] && _seFilterState[kind].mode !== 'all') {
        window.applyScriptFileFilter(kind);
      }
    });
  };

  function buildScriptExportUrl(download) {
    var meta = getMeta();
    if (!meta) return '';
    var params = new URLSearchParams();
    params.set('vendor', meta.vendor);
    params.set('library', meta.library);
    params.set('revision', meta.revision);
    if (meta.business_ip) params.set('ip', meta.business_ip);
    var tplSel = document.getElementById('se-template');
    params.set('template', (tplSel && tplSel.value) || 'pt_check');
    var outDir = ((document.getElementById('se-output-dir') || {}).value || '').trim();
    if (outDir) params.set('output_dir', outDir);
    if (download) params.set('download', '1');

    ['db', 'lef', 'lib'].forEach(function(kind) {
      var list = document.getElementById('se-list-' + kind);
      if (!list) return;
      var all = list.querySelectorAll('input[type="checkbox"]');
      if (!all.length) return;
      params.set('filter_' + kind, '1');
      list.querySelectorAll('input[type="checkbox"]:checked').forEach(function(cb) {
        params.append(kind, cb.value);
      });
    });
    return meta.export_url + '?' + params.toString();
  }

  window.previewEdaScript = function() {
    var url = buildScriptExportUrl(false);
    if (!url) return;
    var st = document.getElementById('se-status');
    var warnBox = document.getElementById('se-warnings');
    var prevWrap = document.getElementById('se-preview-wrap');
    var prevCode = document.getElementById('se-preview-code');
    if (st) st.textContent = '正在渲染脚本预览…';
    fetch(url, { credentials: 'same-origin' })
      .then(function(r) { return r.json().then(function(j) { return { ok: r.ok, data: j }; }); })
      .then(function(res) {
        if (!res.ok) {
          if (st) st.textContent = '渲染失败：' + (res.data && res.data.error || '未知错误');
          return;
        }
        var d = res.data || {};
        if (warnBox) {
          var ws = d.warnings || [];
          if (ws.length) {
            warnBox.innerHTML = '<strong>提示</strong><span>' + ws.map(function(w) { return String(w).replace(/</g, '&lt;'); }).join('；') + '</span>';
            warnBox.hidden = false;
          } else {
            warnBox.hidden = true;
          }
        }
        if (prevCode) prevCode.textContent = d.content || '';
        if (prevWrap) prevWrap.hidden = false;
        if (st) st.textContent = '已生成 ' + (d.filename || '') + '（DB ' + (d.counts ? d.counts.DB : 0) + ' · LEF ' + (d.counts ? d.counts.LEF : 0) + ' · LIB ' + (d.counts ? d.counts.LIBERTY : 0) + '）';
      })
      .catch(function(err) {
        if (st) st.textContent = '网络错误：' + (err && err.message ? err.message : err);
      });
  };

  window.downloadEdaScript = function() {
    var url = buildScriptExportUrl(true);
    if (!url) return;
    window.location.assign(url);
  };

  window.copyScriptPreview = function(btn) {
    var prevCode = document.getElementById('se-preview-code');
    if (!prevCode || !navigator.clipboard) return;
    navigator.clipboard.writeText(prevCode.textContent || '').then(function() {
      var orig = btn.textContent;
      btn.textContent = '已复制';
      setTimeout(function() { btn.textContent = orig; }, 1200);
    });
  };
})();

function filterSizeDiffs(mode, btn) {
  if (btn) _setSegPressed(btn);
  document.querySelectorAll('#size-diffs-table tbody tr').forEach(function(tr) {
    var st = tr.getAttribute('data-status') || '';
    tr.style.display = (mode === 'changed' && st === 'UNCHANGED') ? 'none' : '';
  });
}

/* Help Page (/path/help) Glossary & Operation Guide Filters */
var helpGlossaryState = {cat: 'all'};
function setHelpGlossaryCat(cat, btn) {
  helpGlossaryState.cat = cat || 'all';
  if (btn) _setSegPressed(btn);
  applyHelpGlossaryFilter();
}
function resetHelpGlossaryFilter() {
  helpGlossaryState.cat = 'all';
  var fb = document.querySelector('#help-glossary-seg button:first-of-type');
  if (fb) _setSegPressed(fb);
  var inp = document.getElementById('help-glossary-search');
  if (inp) inp.value = '';
  applyHelpGlossaryFilter();
}
function applyHelpGlossaryFilter() {
  var q = ((document.getElementById('help-glossary-search') || {}).value || '').trim().toLowerCase();
  var rows = document.querySelectorAll('#help-glossary-table tbody tr:not(.filter-empty-row)');
  var total = rows.length, visible = 0;
  rows.forEach(function(tr) {
    var c = tr.getAttribute('data-cat') || '';
    var hay = tr.getAttribute('data-search') || '';
    var ok = (helpGlossaryState.cat === 'all' || c === helpGlossaryState.cat) && (!q || hay.indexOf(q) !== -1);
    tr.style.display = ok ? '' : 'none';
    if (ok) visible++;
  });
  var isFiltered = !!(helpGlossaryState.cat !== 'all' || q);
  _syncFilterFeedback('help-glossary-count', 'help-glossary-reset', visible, total, isFiltered, '条');
  _toggleEmptyRow('#help-glossary-table', visible, 4, '当前筛选条件下没有匹配的术语说明。', resetHelpGlossaryFilter);
}

var helpActionState = {page: 'all', level: ''};
function setHelpActionFilter(key, val, btn) {
  if (key === 'level' && val && helpActionState.level === val) {
    helpActionState.level = '';
    var resetBtn = btn && btn.parentNode && btn.parentNode.querySelector('button[data-val=""],button:first-of-type');
    if (resetBtn) _setSegPressed(resetBtn);
  } else {
    helpActionState[key] = val;
    if (btn) _setSegPressed(btn);
  }
  applyHelpActionFilter();
}
function resetHelpActionFilter() {
  helpActionState = {page: 'all', level: ''};
  ['#help-act-page-seg button:first-of-type', '#help-act-level-chips button:first-of-type'].forEach(function(sel) {
    var b = document.querySelector(sel);
    if (b) _setSegPressed(b);
  });
  var inp = document.getElementById('help-act-search');
  if (inp) inp.value = '';
  applyHelpActionFilter();
}
function applyHelpActionFilter() {
  var q = ((document.getElementById('help-act-search') || {}).value || '').trim().toLowerCase();
  var rows = document.querySelectorAll('#help-actions-table tbody tr:not(.filter-empty-row)');
  var total = rows.length, visible = 0;
  rows.forEach(function(tr) {
    var pg = tr.getAttribute('data-page') || '';
    var lv = tr.getAttribute('data-level') || '';
    var hay = tr.getAttribute('data-search') || '';
    var ok = (helpActionState.page === 'all' || pg === helpActionState.page)
      && (!helpActionState.level || lv === helpActionState.level)
      && (!q || hay.indexOf(q) !== -1);
    tr.style.display = ok ? '' : 'none';
    if (ok) visible++;
  });
  var isFiltered = !!(helpActionState.page !== 'all' || helpActionState.level || q);
  _syncFilterFeedback('help-act-count', 'help-act-reset', visible, total, isFiltered, '项');
  _toggleEmptyRow('#help-actions-table', visible, 5, '当前筛选条件下没有匹配的操作按钮说明。', resetHelpActionFilter);
}

/* ============================================================================
 * Check Rules Filter / Search / Collapse & Candidate .lib Preview Widget
 * ============================================================================ */
(function() {
  function initRuleWidget(widget) {
    if (!widget || widget.dataset.bound === '1') return;
    widget.dataset.bound = '1';
    var activeCat = 'all';
    var activeStatus = 'all';
    var totalRules = parseInt(widget.getAttribute('data-total-rules') || '0', 10);
    var totalEntries = parseInt(widget.getAttribute('data-total-entries') || '0', 10);
    var summaryEl = widget.querySelector('[data-rule-summary]');
    var emptyEl = widget.querySelector('[data-rule-empty]');
    var rules = Array.prototype.slice.call(widget.querySelectorAll('.check-rule'));

    function applyRuleInner(ruleEl) {
      var listEl = ruleEl.querySelector('.check-rule-evidence');
      if (!listEl) return { matched: 0, shown: 0 };
      var limit = parseInt(listEl.getAttribute('data-page-limit') || '20', 10);
      var searchInput = ruleEl.querySelector('[data-rule-inner-search]');
      var q = searchInput ? (searchInput.value || '').trim().toLowerCase() : '';
      var innerFilter = ruleEl.dataset.innerFilter || 'all';
      var toggleBtn = ruleEl.querySelector('[data-rule-toggle-more]');
      var moreBar = ruleEl.querySelector('[data-rule-more-bar]');
      var countEl = ruleEl.querySelector('[data-rule-inner-count]');
      var innerEmpty = ruleEl.querySelector('[data-rule-inner-empty]');
      var expanded = toggleBtn && toggleBtn.getAttribute('data-expanded') === '1';
      var bypassCap = expanded || q !== '' || activeStatus !== 'all' || innerFilter !== 'all';

      var items = Array.prototype.slice.call(listEl.children);
      var matched = 0;
      var shown = 0;
      items.forEach(function(li) {
        var res = li.getAttribute('data-result') || '';
        var hasRef = li.getAttribute('data-has-ref') === '1';
        var hay = li.getAttribute('data-search') || '';
        var statusOk = (activeStatus === 'all' || res === activeStatus);
        var innerOk = true;
        if (innerFilter === 'has_ref' && !hasRef) innerOk = false;
        else if (innerFilter.indexOf('res:') === 0 && res !== innerFilter.slice(4)) innerOk = false;
        var queryOk = (!q || hay.indexOf(q) !== -1);
        if (statusOk && innerOk && queryOk) {
          matched += 1;
          if (bypassCap || shown < limit) {
            li.hidden = false;
            shown += 1;
          } else {
            li.hidden = true;
          }
        } else {
          li.hidden = true;
        }
      });

      if (moreBar && toggleBtn) {
        if (!q && activeStatus === 'all' && innerFilter === 'all' && matched > limit) {
          moreBar.hidden = false;
          toggleBtn.textContent = expanded
            ? ('收起至前 ' + limit + ' 条')
            : ('展开其余 ' + (matched - limit) + ' 条结论');
        } else {
          moreBar.hidden = true;
        }
      }
      if (countEl) {
        if (q || activeStatus !== 'all' || innerFilter !== 'all') {
          countEl.textContent = '匹配 ' + matched + ' / ' + items.length + ' 条';
        } else if (!expanded && matched > limit) {
          countEl.textContent = '显示前 ' + limit + ' / ' + matched + ' 条';
        } else {
          countEl.textContent = '共 ' + matched + ' 条';
        }
      }
      if (innerEmpty) {
        innerEmpty.hidden = !((q || innerFilter !== 'all') && matched === 0);
      }
      return { matched: matched, shown: shown };
    }

    function applyAll() {
      var visibleRules = 0;
      var visibleEntries = 0;
      rules.forEach(function(ruleEl) {
        var cat = ruleEl.getAttribute('data-rule-cat') || 'FACTS';
        var catOk = (activeCat === 'all' || cat === activeCat);
        if (!catOk) {
          ruleEl.hidden = true;
          return;
        }
        var stat = applyRuleInner(ruleEl);
        var searchInput = ruleEl.querySelector('[data-rule-inner-search]');
        var hasInnerQ = searchInput && (searchInput.value || '').trim() !== '';
        // Hide rules with 0 entries matching top-level status filter (unless user only typed inner search)
        if (activeStatus !== 'all' && stat.matched === 0 && !hasInnerQ) {
          ruleEl.hidden = true;
          return;
        }
        ruleEl.hidden = false;
        visibleRules += 1;
        visibleEntries += stat.matched;
      });
      if (summaryEl) {
        if (activeCat === 'all' && activeStatus === 'all') {
          summaryEl.textContent = '共 ' + totalRules + ' 项规则 · ' + totalEntries + ' 条结论';
        } else {
          summaryEl.textContent = '匹配 ' + visibleRules + ' / ' + totalRules + ' 项规则 · ' + visibleEntries + ' / ' + totalEntries + ' 条结论';
        }
      }
      if (emptyEl) {
        emptyEl.hidden = visibleRules > 0;
      }
    }

    var catSeg = widget.querySelector('[data-rule-cat-seg]');
    if (catSeg) {
      catSeg.addEventListener('click', function(e) {
        var btn = e.target.closest('button[data-cat]');
        if (!btn) return;
        activeCat = btn.getAttribute('data-cat') || 'all';
        catSeg.querySelectorAll('button[data-cat]').forEach(function(b) {
          var on = b === btn;
          b.classList.toggle('active', on);
          b.setAttribute('aria-pressed', on ? 'true' : 'false');
        });
        applyAll();
      });
    }

    var statusSeg = widget.querySelector('[data-rule-status-seg]');
    if (statusSeg) {
      statusSeg.addEventListener('click', function(e) {
        var btn = e.target.closest('button[data-status]');
        if (!btn) return;
        activeStatus = btn.getAttribute('data-status') || 'all';
        statusSeg.querySelectorAll('button[data-status]').forEach(function(b) {
          var on = b === btn;
          b.classList.toggle('active', on);
          b.setAttribute('aria-pressed', on ? 'true' : 'false');
        });
        applyAll();
      });
    }

    rules.forEach(function(ruleEl) {
      var innerChips = ruleEl.querySelector('[data-rule-inner-chips]');
      if (innerChips) {
        innerChips.addEventListener('click', function(e) {
          var btn = e.target.closest('button[data-inner-filter]');
          if (!btn) return;
          var val = btn.getAttribute('data-inner-filter') || 'all';
          var next = (val !== 'all' && ruleEl.dataset.innerFilter === val) ? 'all' : val;
          ruleEl.dataset.innerFilter = next;
          innerChips.querySelectorAll('button[data-inner-filter]').forEach(function(b) {
            var on = (b.getAttribute('data-inner-filter') || 'all') === next;
            b.classList.toggle('active', on);
            b.setAttribute('aria-pressed', on ? 'true' : 'false');
          });
          applyRuleInner(ruleEl);
        });
      }
      var searchInput = ruleEl.querySelector('[data-rule-inner-search]');
      if (searchInput) {
        searchInput.addEventListener('input', function() { applyRuleInner(ruleEl); });
      }
      var toggleBtn = ruleEl.querySelector('[data-rule-toggle-more]');
      if (toggleBtn) {
        toggleBtn.addEventListener('click', function() {
          var cur = toggleBtn.getAttribute('data-expanded') === '1';
          toggleBtn.setAttribute('data-expanded', cur ? '0' : '1');
          applyRuleInner(ruleEl);
        });
      }
    });

    var resetBtn = widget.querySelector('[data-rule-reset]');
    if (resetBtn) {
      resetBtn.addEventListener('click', function() {
        activeCat = 'all';
        activeStatus = 'all';
        rules.forEach(function(rEl) {
          rEl.dataset.innerFilter = 'all';
          var ic = rEl.querySelector('[data-rule-inner-chips]');
          if (ic) {
            ic.querySelectorAll('button[data-inner-filter]').forEach(function(b) {
              var on = (b.getAttribute('data-inner-filter') || 'all') === 'all';
              b.classList.toggle('active', on);
              b.setAttribute('aria-pressed', on ? 'true' : 'false');
            });
          }
        });
        if (catSeg) {
          catSeg.querySelectorAll('button[data-cat]').forEach(function(b) {
            var on = b.getAttribute('data-cat') === 'all';
            b.classList.toggle('active', on);
            b.setAttribute('aria-pressed', on ? 'true' : 'false');
          });
        }
        if (statusSeg) {
          statusSeg.querySelectorAll('button[data-status]').forEach(function(b) {
            var on = b.getAttribute('data-status') === 'all';
            b.classList.toggle('active', on);
            b.setAttribute('aria-pressed', on ? 'true' : 'false');
          });
        }
        rules.forEach(function(r) {
          var inp = r.querySelector('[data-rule-inner-search]');
          if (inp) inp.value = '';
        });
        applyAll();
      });
    }
  }

  function initLibertyPreview(widget) {
    if (!widget || widget.dataset.bound === '1') return;
    widget.dataset.bound = '1';
    var listEl = widget.querySelector('[data-lib-preview-list]');
    if (!listEl) return;
    var limit = parseInt(listEl.getAttribute('data-page-limit') || '20', 10);
    var searchInput = widget.querySelector('[data-lib-preview-search]');
    var countEl = widget.querySelector('[data-lib-preview-count]');
    var moreWrap = widget.querySelector('[data-lib-preview-more]');
    var toggleBtn = widget.querySelector('[data-lib-preview-toggle]');
    var emptyEl = widget.querySelector('[data-lib-preview-empty]');
    var items = Array.prototype.slice.call(listEl.children);
    var activeCorner = '';
    var toolbar = widget.querySelector('.liberty-preview-toolbar');
    if (toolbar && items.length > 1) {
      var cornerTokens = ['ss', 'tt', 'ff'];
      var cornerHits = {};
      cornerTokens.forEach(function(tk) {
        var cnt = items.filter(function(li) {
          var h = li.getAttribute('data-search') || '';
          return new RegExp('(?:^|[^a-z0-9])' + tk + '(?:[^a-z0-9]|$)').test(h) || h.indexOf('_' + tk) !== -1;
        }).length;
        if (cnt > 0) cornerHits[tk] = cnt;
      });
      var hitKeys = Object.keys(cornerHits);
      if (hitKeys.length > 1) {
        var chipBar = document.createElement('div');
        chipBar.className = 'filter-chip-group';
        chipBar.setAttribute('role', 'group');
        chipBar.setAttribute('aria-label', '按常见 PVT Corner 快捷筛选');
        var allBtn = document.createElement('button');
        allBtn.type = 'button';
        allBtn.className = 'filter-chip active';
        allBtn.setAttribute('aria-pressed', 'true');
        allBtn.setAttribute('data-lp-corner', '');
        allBtn.textContent = '全部';
        chipBar.appendChild(allBtn);
        hitKeys.forEach(function(tk) {
          var b = document.createElement('button');
          b.type = 'button';
          b.className = 'filter-chip';
          b.setAttribute('aria-pressed', 'false');
          b.setAttribute('data-lp-corner', tk);
          b.setAttribute('translate', 'no');
          b.innerHTML = tk + ' <span class="num">' + cornerHits[tk] + '</span>';
          chipBar.appendChild(b);
        });
        chipBar.addEventListener('click', function(e) {
          var btn = e.target.closest('button[data-lp-corner]');
          if (!btn) return;
          var val = btn.getAttribute('data-lp-corner') || '';
          activeCorner = (val && activeCorner === val) ? '' : val;
          chipBar.querySelectorAll('button[data-lp-corner]').forEach(function(b) {
            var on = (b.getAttribute('data-lp-corner') || '') === activeCorner;
            b.classList.toggle('active', on);
            b.setAttribute('aria-pressed', on ? 'true' : 'false');
          });
          applyPreview();
        });
        toolbar.insertBefore(chipBar, toolbar.firstChild);
      }
    }

    function applyPreview() {
      var q = searchInput ? (searchInput.value || '').trim().toLowerCase() : '';
      var expanded = toggleBtn && toggleBtn.getAttribute('data-expanded') === '1';
      var bypassCap = expanded || q !== '' || activeCorner !== '';
      var matched = 0;
      var shown = 0;
      items.forEach(function(li) {
        var hay = li.getAttribute('data-search') || '';
        var cornerOk = !activeCorner
          || new RegExp('(?:^|[^a-z0-9])' + activeCorner + '(?:[^a-z0-9]|$)').test(hay)
          || hay.indexOf('_' + activeCorner) !== -1;
        if (cornerOk && (!q || hay.indexOf(q) !== -1)) {
          matched += 1;
          if (bypassCap || shown < limit) {
            li.hidden = false;
            shown += 1;
          } else {
            li.hidden = true;
          }
        } else {
          li.hidden = true;
        }
      });
      if (moreWrap && toggleBtn) {
        if (!q && !activeCorner && matched > limit) {
          moreWrap.hidden = false;
          toggleBtn.textContent = expanded
            ? ('收起至前 ' + limit + ' 个')
            : ('展开其余 ' + (matched - limit) + ' 个 .lib');
        } else {
          moreWrap.hidden = true;
        }
      }
      if (countEl) {
        if (q || activeCorner) {
          countEl.textContent = '匹配 ' + matched + ' / ' + items.length + ' 个';
        } else if (!expanded && matched > limit) {
          countEl.textContent = '显示前 ' + limit + ' / ' + matched + ' 个';
        } else {
          countEl.textContent = '共 ' + matched + ' 个';
        }
      }
      if (emptyEl) {
        emptyEl.hidden = matched > 0;
      }
    }

    if (searchInput) {
      searchInput.addEventListener('input', applyPreview);
    }
    if (toggleBtn) {
      toggleBtn.addEventListener('click', function() {
        var cur = toggleBtn.getAttribute('data-expanded') === '1';
        toggleBtn.setAttribute('data-expanded', cur ? '0' : '1');
        applyPreview();
      });
    }
  }

  function initCheckConsole() {
    var scope = document.getElementById('check-scope');
    var targetSel = document.getElementById('check-target-rev');
    var baseSel = document.getElementById('check-baseline-rev');
    if (scope && targetSel && baseSel && scope.dataset.consoleBound !== '1') {
      scope.dataset.consoleBound = '1';
      var revisions = JSON.parse(scope.dataset.revisions);
      var preview = document.getElementById('liberty-check-preview');
      var previewKey = 'ai_lib_open_liberty_preview';
      try {
        if (sessionStorage.getItem(previewKey) === location.pathname + location.search) {
          sessionStorage.removeItem(previewKey);
          preview.open = true;
        }
      } catch (e) {}

      function navigateCheckScope() {
        var revision = targetSel.value;
        var baseline = baseSel.value;
        var baselineIndex = revisions.indexOf(baseline);
        if (baselineIndex >= revisions.indexOf(revision)) baseline = '__prev_file__';
        var url = new URL(location.href);
        url.searchParams.set('revision', revision);
        url.searchParams.set('baseline', baseline);
        url.hash = 'checks';
        if (preview.open) {
          try { sessionStorage.setItem(previewKey, url.pathname + url.search); } catch (e) {}
        }
        document.getElementById('check-single-submit-btn').disabled = true;
        location.assign(url);
      }

      targetSel.addEventListener('change', navigateCheckScope);
      baseSel.addEventListener('change', navigateCheckScope);
      window.addEventListener('pageshow', function(event) {
        if (!event.persisted) return;
        [targetSel, baseSel].forEach(function(select) {
          var initialOption = select.querySelector('option[selected]');
          if (initialOption) select.value = initialOption.value;
        });
        document.getElementById('check-single-submit-btn').disabled = false;
      });
    }

    // All-IP matrix filters (multi-track libraries)
    var ipSeg = document.getElementById('all-ips-status-seg');
    var ipAccChips = document.getElementById('all-ips-acc-chips');
    var ipSearch = document.getElementById('all-ips-search');
    var ipReset = document.getElementById('all-ips-reset');
    var ipTable = document.getElementById('all-ips-matrix-table');
    if (ipTable && ipTable.dataset.bound !== '1') {
      ipTable.dataset.bound = '1';
      var activeIpStatus = 'all';
      var activeIpAcc = 'all';
      function resetIpMatrixFilter() {
        activeIpStatus = 'all';
        activeIpAcc = 'all';
        if (ipSearch) ipSearch.value = '';
        if (ipSeg) {
          var fb = ipSeg.querySelector('button[data-ip-status="all"]');
          if (fb) _setSegPressed(fb);
        }
        if (ipAccChips) {
          var ab = ipAccChips.querySelector('button[data-ip-acc="all"]');
          if (ab) _setSegPressed(ab);
        }
        applyIpMatrixFilter();
      }
      function applyIpMatrixFilter() {
        var q = ipSearch ? (ipSearch.value || '').trim().toLowerCase() : '';
        var rows = ipTable.querySelectorAll('tbody tr:not(.filter-empty-row)');
        var total = rows.length, visible = 0;
        rows.forEach(function(tr) {
          var st = tr.getAttribute('data-ip-status') || '';
          var acc = tr.getAttribute('data-ip-acc') || '';
          var hay = tr.getAttribute('data-search') || '';
          var ok = (activeIpStatus === 'all' || st === activeIpStatus)
            && (activeIpAcc === 'all' || acc === activeIpAcc)
            && (!q || hay.indexOf(q) !== -1);
          tr.style.display = ok ? '' : 'none';
          if (ok) visible++;
        });
        var isFiltered = !!(activeIpStatus !== 'all' || activeIpAcc !== 'all' || q);
        _syncFilterFeedback('all-ips-count', 'all-ips-reset', visible, total, isFiltered, '个 IP');
        _toggleEmptyRow('#all-ips-matrix-table', visible, 5, '当前筛选条件下没有匹配的业务 IP。', resetIpMatrixFilter);
      }
      if (ipSeg) {
        ipSeg.addEventListener('click', function(e) {
          var btn = e.target.closest('button[data-ip-status]');
          if (!btn) return;
          activeIpStatus = btn.getAttribute('data-ip-status') || 'all';
          _setSegPressed(btn);
          applyIpMatrixFilter();
        });
      }
      if (ipAccChips) {
        ipAccChips.addEventListener('click', function(e) {
          var btn = e.target.closest('button[data-ip-acc]');
          if (!btn) return;
          var nextAcc = btn.getAttribute('data-ip-acc') || 'all';
          activeIpAcc = (nextAcc !== 'all' && activeIpAcc === nextAcc) ? 'all' : nextAcc;
          var targetBtn = ipAccChips.querySelector('button[data-ip-acc="' + activeIpAcc + '"]');
          if (targetBtn) _setSegPressed(targetBtn);
          applyIpMatrixFilter();
        });
      }
      if (ipSearch) ipSearch.addEventListener('input', applyIpMatrixFilter);
      if (ipReset) ipReset.addEventListener('click', resetIpMatrixFilter);
    }
  }

  window.initCheckWidgets = function() {
    document.querySelectorAll('[data-check-rules-widget]').forEach(initRuleWidget);
    document.querySelectorAll('[data-liberty-preview-widget]').forEach(initLibertyPreview);
    initCheckConsole();
    var catSec = document.getElementById('catalog-section');
    if (catSec && !catSec.hidden && typeof window.initCatalogSearchPanel === 'function') {
      window.initCatalogSearchPanel();
    }
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', window.initCheckWidgets);
  } else {
    window.initCheckWidgets();
  }
})();

/* ============================================================================
 * Cross-Library SQL Catalog Search Panel (Layer-1 + Layer-2 SQLite Projection)
 * ========================================================================== */
(function() {
  var _state = {
    initialized: false,
    tab: 'check-items',
    offset: 0,
    limit: 50,
    total: 0,
    timer: null,
    reqSeq: 0,
    summary: null
  };

  var _PLACEHOLDERS = {
    'check-items': '规则 ID / 库名 / 摘要…',
    'changes': '对象名（Cell / Macro）…',
    'objects': 'Cell / Macro / 库名…',
    'corners': 'Corner 词（如 slow+125c）'
  };

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function secEl() {
    return document.getElementById('catalog-section');
  }

  function libHref(vendor, library, businessIp, revision, hash) {
    var sec = secEl();
    var base = (sec && sec.getAttribute('data-library-url')) || '/path/library';
    var q = new URLSearchParams();
    q.set('vendor', vendor || '');
    q.set('library', library || '');
    if (businessIp) q.set('ip', businessIp);
    if (revision) q.set('revision', revision);
    return base + '?' + q.toString() + (hash || '');
  }

  function checkViewHref(vendor, library, checkName) {
    var sec = secEl();
    var base = (sec && sec.getAttribute('data-check-view-url')) || '/path/check/view';
    var q = new URLSearchParams();
    q.set('vendor', vendor || '');
    q.set('library', library || '');
    q.set('name', checkName || '');
    return base + '?' + q.toString() + '#check-rules';
  }

  function renderLibLink(r, hash) {
    var href = libHref(r.vendor, r.library, r.business_ip, r.revision, hash || '');
    var label = esc(r.vendor) + ' / <strong>' + esc(r.library) + '</strong>';
    var ipPill = r.business_ip ? ' <span class="chip mono" translate="no">' + esc(r.business_ip) + '</span>' : '';
    var typeSub = r.ip_type ? '<div class="sub-text">' + esc(r.ip_type) + '</div>' : '';
    return '<a href="' + esc(href) + '" translate="no">' + label + '</a>' + ipPill + typeSub;
  }

  function resultBadge(res) {
    var u = String(res || '').toUpperCase();
    if (u === 'FAIL') return '<span class="tag tag-failed tag-sm"><span class="dot" aria-hidden="true"></span>失败</span>';
    if (u === 'PASS') return '<span class="tag tag-new tag-sm"><span class="dot" aria-hidden="true"></span>通过</span>';
    return '<span class="tag tag-partial tag-sm"><span class="dot" aria-hidden="true"></span>无法判定</span>';
  }
  function coverageLabel(cov) {
    var u = String(cov || '').toUpperCase();
    var map = { FULL: '全量覆盖', PARTIAL: '部分覆盖', SKIPPED: '已跳过', MANIFEST_ONLY: '仅清单核验', NONE: '未覆盖', UNKNOWN: '覆盖未知' };
    return map[u] || cov || '—';
  }
  function changeKindLabel(k) {
    var u = String(k || '').toUpperCase();
    var map = {
      ADDED: '新增', REMOVED: '移除', CHANGED: '变化',
      PIN_ADDED: '新增 Pin', PIN_REMOVED: '移除 Pin',
      PIN_DIRECTION_CHANGED: 'Pin 方向变化', PIN_USE_CHANGED: 'Pin 用途变化',
      DIMENSION_CHANGED: '尺寸变化', AREA_CHANGED: '面积变化',
      MACRO_ADDED: '新增 Macro', MACRO_REMOVED: '移除 Macro',
      CELL_ADDED: '新增 Cell', CELL_REMOVED: '移除 Cell'
    };
    return map[u] || k || '—';
  }

  function showNotice(msg) {
    var el = document.getElementById('catalog-notice');
    if (!el) return;
    if (!msg) {
      el.hidden = true;
      el.textContent = '';
    } else {
      el.hidden = false;
      el.textContent = msg;
    }
  }

  function updateFilterVisibility(tab) {
    document.querySelectorAll('[data-cat-filter]').forEach(function(el) {
      var list = (el.getAttribute('data-cat-filter') || '').split(',');
      el.hidden = list.indexOf(tab) === -1;
    });
    var qEl = document.getElementById('cat-q');
    if (qEl) qEl.placeholder = _PLACEHOLDERS[tab] || '输入关键词搜索…';
    var latestLbl = document.querySelector('.catalog-latest-toggle span');
    if (latestLbl) {
      latestLbl.textContent = (tab === 'changes') ? '仅每次版本最新检查' : '仅最新有效版';
    }
  }

  function syncChangeKindSelect(countsByKind) {
    var sel = document.getElementById('cat-change-kind');
    if (!sel || sel.tagName !== 'SELECT' || !countsByKind) return;
    var cur = sel.value;
    var keys = Object.keys(countsByKind).sort();
    var opts = '<option value="">全部变更类型</option>';
    keys.forEach(function(k) {
      opts += '<option value="' + esc(k) + '"' + (k === cur ? ' selected' : '') + '>'
        + esc(changeKindLabel(k)) + ' (' + Number(countsByKind[k] || 0) + ')</option>';
    });
    if (cur && keys.indexOf(cur) === -1) {
      opts += '<option value="' + esc(cur) + '" selected>' + esc(cur) + '</option>';
    }
    sel.innerHTML = opts;
  }

  function syncCatalogSegButtons() {
    var pairs = [
      ['cat-result-seg', 'cat-result'],
      ['cat-object-type-seg', 'cat-object-type'],
      ['cat-vendor-chips', 'cat-vendor']
    ];
    pairs.forEach(function(pair) {
      var group = document.getElementById(pair[0]);
      var inp = document.getElementById(pair[1]);
      if (!group || !inp) return;
      var cur = (inp.value || '').trim();
      group.querySelectorAll('button[data-val]').forEach(function(b) {
        var on = (b.getAttribute('data-val') || '') === cur;
        b.classList.toggle('active', on);
        b.setAttribute('aria-pressed', on ? 'true' : 'false');
      });
    });
  }

  function syncCatalogResetButton() {
    var btn = document.getElementById('cat-reset-btn');
    if (!btn) return;
    var lo = document.getElementById('cat-latest-only');
    var dirty = ['cat-q', 'cat-result', 'cat-check-id', 'cat-view', 'cat-object-type', 'cat-change-kind', 'cat-vendor'].some(function(id) {
      var el = document.getElementById(id);
      return !!(el && (el.value || '').trim());
    }) || !!(lo && !lo.checked);
    btn.hidden = !dirty;
  }

  function syncCheckIdSelect(byCheckId) {
    var sel = document.getElementById('cat-check-id');
    if (!sel || !Array.isArray(byCheckId)) return;
    var cur = sel.value;
    var seen = {};
    var opts = '<option value="">全部规则 ID</option>';
    byCheckId.forEach(function(row) {
      var cid = row.check_id || '';
      if (!cid || seen[cid]) return;
      seen[cid] = true;
      opts += '<option value="' + esc(cid) + '"' + (cid === cur ? ' selected' : '') + '>'
        + esc(cid) + ' (失败 ' + Number(row.fail_count || 0) + ' / 总 ' + Number(row.total || 0) + ')</option>';
    });
    sel.innerHTML = opts;
    if (cur && !seen[cur]) sel.value = '';
  }

  function loadCatalogSummary() {
    var sec = secEl();
    if (!sec) return Promise.resolve(null);
    var url = sec.getAttribute('data-api-summary');
    return fetch(url, { credentials: 'same-origin' })
      .then(function(r) { return r.json(); })
      .then(function(data) {
        _state.summary = data;
        if (!data || data.backend === 'disabled') {
          showNotice('当前工作区已关闭跨库检索索引（AI_LIB_QOR_CATALOG_SQLITE=0），跨库检索不可用；原有数据视图不受影响。');
          return data;
        }
        showNotice('');
        var tot = data.totals || {};
        var setTxt = function(id, v) {
          var e = document.getElementById(id);
          if (e) e.textContent = v;
        };
        setTxt('cat-count-check-items', Number(tot.check_items || 0));
        setTxt('cat-count-changes', Number(tot.object_change_events || 0));
        setTxt('cat-count-objects', Number(tot.effective_objects || 0));
        setTxt('cat-count-corners', Number(tot.effective_views || 0));

        var failTotal = 0;
        (data.by_check_id || []).forEach(function(x) { failTotal += Number(x.fail_count || 0); });
        setTxt('cat-sub-check-items', failTotal > 0 ? ('当前最新存在 ' + failTotal + ' 项失败') : '按规则 ID 聚合最新结果');

        var metaEl = document.getElementById('catalog-meta-line');
        if (metaEl) {
          var ver = data.projection_version ? ('v' + data.projection_version) : 'v2';
          var rebuilt = data.last_rebuild_at
            ? (formatLocalUtcString(data.last_rebuild_at, 'full') || (data.last_rebuild_at.slice(0, 19).replace('T', ' ') + ' UTC'))
            : '—';
          metaEl.textContent = '跨库检索索引 ' + ver + ' · 覆盖 ' + Number(tot.libraries || 0) + ' 库 / '
            + Number(tot.revisions || 0) + ' 有效版 · 最近全量重建 ' + rebuilt + '（只读查询，不扫 RAW）';
        }
        syncCheckIdSelect(data.by_check_id || []);
        var rSeg = document.getElementById('cat-result-seg');
        if (rSeg && Array.isArray(data.by_check_id)) {
          var rc = { all: 0, FAIL: 0, INCONCLUSIVE: 0, PASS: 0 };
          data.by_check_id.forEach(function(x) {
            rc.all += Number(x.total || 0);
            rc.FAIL += Number(x.fail_count || 0);
            rc.INCONCLUSIVE += Number(x.inconclusive_count || 0);
            rc.PASS += Number(x.pass_count || 0);
          });
          var labels = { '': '全部', FAIL: '失败', INCONCLUSIVE: '无法判定', PASS: '通过' };
          rSeg.querySelectorAll('button[data-val]').forEach(function(b) {
            var v = b.getAttribute('data-val') || '';
            var cnt = v ? rc[v] : rc.all;
            b.innerHTML = labels[v] + ' <span class="seg-cnt num">' + cnt + '</span>';
          });
        }
        return data;
      })
      .catch(function(err) {
        showNotice('加载跨库检索汇总失败：' + (err && err.message ? err.message : '网络异常'));
        return null;
      });
  }

  function renderSummaryStrip(tab, data) {
    var strip = document.getElementById('catalog-summary-strip');
    if (!strip) return;
    var html = '';
    if (tab === 'check-items') {
      var curCid = (document.getElementById('cat-check-id') || {}).value || '';
      var rows = data.by_check_id || [];
      rows.forEach(function(r) {
        var active = curCid === r.check_id;
        html += '<button type="button" class="catalog-rule-card' + (active ? ' active' : '') + '" '
          + 'onclick="toggleCatalogQuickFilter(\'check-id\',\'' + esc(r.check_id) + '\')">'
          + '<span class="mono">' + esc(r.check_id) + '</span>'
          + (Number(r.fail_count) > 0 ? '<span class="tag tag-failed tag-sm num">失败 ' + Number(r.fail_count) + '</span>' : '')
          + (Number(r.inconclusive_count) > 0 ? '<span class="tag tag-partial tag-sm num">无法判定 ' + Number(r.inconclusive_count) + '</span>' : '')
          + (Number(r.pass_count) > 0 ? '<span class="tag tag-new tag-sm num">通过 ' + Number(r.pass_count) + '</span>' : '')
          + '</button>';
      });
    } else if (tab === 'changes') {
      var curKind = ((document.getElementById('cat-change-kind') || {}).value || '').trim().toUpperCase();
      var byKind = data.counts_by_kind || {};
      Object.keys(byKind).sort().forEach(function(k) {
        var active = curKind === k.toUpperCase();
        html += '<button type="button" class="catalog-rule-card' + (active ? ' active' : '') + '" '
          + 'onclick="toggleCatalogQuickFilter(\'change-kind\',\'' + esc(k) + '\')">'
          + '<span>' + esc(changeKindLabel(k)) + '</span>'
          + '<span class="chip num">' + Number(byKind[k]) + '</span>'
          + '</button>';
      });
    } else if (tab === 'objects') {
      var curType = ((document.getElementById('cat-object-type') || {}).value || '').trim().toUpperCase();
      var byType = data.counts_by_type || {};
      Object.keys(byType).sort().forEach(function(t) {
        var active = curType === t.toUpperCase();
        html += '<button type="button" class="catalog-rule-card' + (active ? ' active' : '') + '" '
          + 'onclick="toggleCatalogQuickFilter(\'object-type\',\'' + esc(t) + '\')">'
          + '<span class="mono">' + esc(t) + '</span>'
          + '<span class="chip num">' + Number(byType[t]) + '</span>'
          + '</button>';
      });
    } else if (tab === 'corners') {
      var curView = ((document.getElementById('cat-view') || {}).value || '').trim().toUpperCase();
      var byView = data.counts_by_view || {};
      Object.keys(byView).sort().forEach(function(v) {
        var active = curView === v.toUpperCase();
        html += '<button type="button" class="catalog-rule-card' + (active ? ' active' : '') + '" '
          + 'onclick="toggleCatalogQuickFilter(\'view\',\'' + esc(v) + '\')">'
          + '<span class="mono">' + esc(v) + '</span>'
          + '<span class="chip num">' + Number(byView[v]) + '</span>'
          + '</button>';
      });
    }
    strip.innerHTML = html;
  }

  function renderTable(tab, data) {
    var thead = document.getElementById('catalog-thead');
    var tbody = document.getElementById('catalog-tbody');
    if (!thead || !tbody) return;
    var items = data.items || [];

    if (tab === 'check-items') {
      thead.innerHTML = '<tr><th>规则 ID</th><th>来源库 / 轨道</th><th>版本</th><th>结论 / 覆盖</th><th>发现</th><th>摘要说明</th></tr>';
      if (!items.length) {
        tbody.innerHTML = '<tr><td colspan="6" class="muted">当前筛选条件下暂无匹配的规则检查项。</td></tr>';
        return;
      }
      tbody.innerHTML = items.map(function(r) {
        var detailRaw = r.detail || '—';
        var findTxt = Number(r.findings_count || 0) > 0 ? String(Number(r.findings_count)) : '—';
        var scopeCnt = Number(r.scope_files_count || 0);
        var scopeSub = scopeCnt > 0 ? '<span class="sub-text num">涉及 ' + scopeCnt + ' 文件</span>' : '';
        var ruleHtml = r.check_name
          ? '<a href="' + esc(checkViewHref(r.vendor, r.library, r.check_name)) + '" class="mono" translate="no"><strong>' + esc(r.check_id) + '</strong></a>'
          : '<strong class="mono" translate="no">' + esc(r.check_id) + '</strong>';
        return '<tr>'
          + '<td>' + ruleHtml + scopeSub + '</td>'
          + '<td>' + renderLibLink(r, '#checks') + '</td>'
          + '<td class="mono nowrap" translate="no">' + esc(r.revision || '—') + '</td>'
          + '<td class="nowrap">' + resultBadge(r.result)
          + '<div class="sub-text">' + esc(coverageLabel(r.coverage)) + '</div></td>'
          + '<td class="num muted">' + esc(findTxt) + '</td>'
          + '<td class="catalog-detail-cell" title="' + esc(detailRaw) + '"><div class="catalog-detail-clamp">' + esc(detailRaw) + '</div></td>'
          + '</tr>';
      }).join('');
    } else if (tab === 'changes') {
      thead.innerHTML = '<tr><th>对象名称</th><th>来源库 / 版本对比</th><th>变更类型</th><th>变化值（旧 → 新）</th><th>文件路径</th></tr>';
      if (!items.length) {
        tbody.innerHTML = '<tr><td colspan="5" class="muted">当前筛选条件下暂无跨版本对象变更记录。</td></tr>';
        return;
      }
      tbody.innerHTML = items.map(function(r) {
        var deltaHtml = '<span class="catalog-delta-val">';
        if (r.old_value) deltaHtml += '<span class="catalog-delta-old">' + esc(r.old_value) + '</span><span>→</span>';
        deltaHtml += '<span class="catalog-delta-new">' + esc(r.new_value || '—') + '</span>';
        if (r.unit) deltaHtml += '<span class="muted">' + esc(r.unit) + '</span>';
        deltaHtml += '</span>';
        var revPair = (r.baseline ? (esc(r.baseline) + ' → ') : '') + esc(r.revision || '—');
        return '<tr>'
          + '<td class="mono" translate="no"><strong>' + esc(r.object_name) + '</strong>'
          + '<div class="sub-text"><span class="chip mono">' + esc(r.object_type) + '</span> <span class="muted">' + esc(r.view) + '</span></div></td>'
          + '<td>' + renderLibLink(r, '#checks') + '<div class="sub-text mono" translate="no">' + revPair + '</div></td>'
          + '<td class="nowrap"><span class="tag tag-partial tag-sm">' + esc(changeKindLabel(r.change_kind)) + '</span></td>'
          + '<td>' + deltaHtml + '</td>'
          + '<td class="mono text-xs catalog-path-cell" translate="no">' + esc(r.file_path || '—') + '</td>'
          + '</tr>';
      }).join('');
    } else if (tab === 'objects') {
      thead.innerHTML = '<tr><th>对象名称 / 类型</th><th>IP 库 / 轨道</th><th>Pin 数</th><th>尺寸 / 面积 (um / um²)</th><th>覆盖文件</th><th>版本状态</th></tr>';
      if (!items.length) {
        tbody.innerHTML = '<tr><td colspan="6" class="muted">当前筛选条件下暂无去重对象目录（需先对库执行质量检查以生成文件解析缓存）。</td></tr>';
        return;
      }
      tbody.innerHTML = items.map(function(r) {
        var dimText = '—';
        if (r.width_um != null && r.height_um != null) {
          dimText = esc(r.width_um) + ' × ' + esc(r.height_um);
          if (r.area_um2 != null) dimText += ' (' + esc(r.area_um2) + ')';
        }
        var revMeta = [];
        if (r.is_latest) revMeta.push('最新');
        if (r.is_accepted) revMeta.push('已签核');
        var revSub = revMeta.length ? ' <span class="muted text-xs">· ' + esc(revMeta.join(' / ')) + '</span>' : '';
        return '<tr>'
          + '<td class="mono" translate="no"><strong>' + esc(r.object_name) + '</strong>'
          + '<div class="sub-text"><span class="chip mono">' + esc(r.object_type) + '</span> <span class="muted mono">' + esc(r.view) + '</span></div></td>'
          + '<td>' + renderLibLink(r, '#members') + '</td>'
          + '<td class="num">' + Number(r.pin_count || 0) + '</td>'
          + '<td class="mono num text-xs">' + dimText + '</td>'
          + '<td class="num">' + Number(r.corner_file_count || 1) + '</td>'
          + '<td class="nowrap"><span class="mono text-xs" translate="no">' + esc(r.revision) + '</span>' + revSub + '</td>'
          + '</tr>';
      }).join('');
    } else {
      thead.innerHTML = '<tr><th>View</th><th>Corner 提示 / 路径</th><th>IP 库 / 轨道</th><th>来源交付包</th><th>版本状态</th></tr>';
      if (!items.length) {
        tbody.innerHTML = '<tr><td colspan="5" class="muted">当前筛选条件下暂无匹配的 Corner / View 文件。</td></tr>';
        return;
      }
      tbody.innerHTML = items.map(function(r) {
        var badges = '';
        if (r.is_latest) badges += '<span class="chip">最新</span> ';
        if (r.is_accepted) badges += '<span class="tag tag-new tag-sm">已签核</span>';
        return '<tr>'
          + '<td><span class="chip mono">' + esc(r.view) + '</span></td>'
          + '<td class="mono catalog-path-cell" translate="no"><strong>' + esc(r.filename) + '</strong>'
          + '<div class="sub-text mono">' + esc(r.file_path) + '</div></td>'
          + '<td>' + renderLibLink(r, '#members') + '</td>'
          + '<td class="mono text-xs nowrap" translate="no">' + esc(r.source_version || '—') + '</td>'
          + '<td class="nowrap"><span class="mono text-xs" translate="no">' + esc(r.revision) + '</span> ' + badges + '</td>'
          + '</tr>';
      }).join('');
    }
  }

  function updatePager(total, offset, limit) {
    var pager = document.getElementById('catalog-pager');
    var info = document.getElementById('catalog-page-info');
    var prev = document.getElementById('cat-prev-btn');
    var next = document.getElementById('cat-next-btn');
    var matchEl = document.getElementById('catalog-match-count');
    if (matchEl) {
      var extraNote = '';
      var lo = document.getElementById('cat-latest-only');
      var sumTot = _state.summary && _state.summary.totals ? Number(_state.summary.totals.effective_objects || 0) : 0;
      if (_state.tab === 'objects' && lo && lo.checked && sumTot > Number(total || 0) && !((document.getElementById('cat-q') || {}).value || '').trim()) {
        extraNote = '（仅最新 · 含已签核共 ' + sumTot + '）';
      }
      matchEl.textContent = '命中 ' + Number(total || 0) + ' 条' + extraNote;
    }
    if (!pager) return;
    if (total <= limit) {
      pager.hidden = true;
      return;
    }
    pager.hidden = false;
    var curPage = Math.floor(offset / limit) + 1;
    var pages = Math.max(1, Math.ceil(total / limit));
    if (info) info.textContent = '第 ' + curPage + ' / ' + pages + ' 页 · 共 ' + total + ' 条';
    if (prev) prev.disabled = (offset <= 0);
    if (next) next.disabled = (offset + limit >= total);
  }

  window.runCatalogQuery = function(newOffset) {
    var sec = secEl();
    if (!sec) return;
    if (typeof newOffset === 'number') _state.offset = Math.max(0, newOffset);
    var tab = _state.tab;
    var attrMap = {
      'check-items': 'data-api-check-items',
      'changes': 'data-api-changes',
      'objects': 'data-api-objects',
      'corners': 'data-api-corners'
    };
    var baseUrl = sec.getAttribute(attrMap[tab]);
    if (!baseUrl) return;

    var params = new URLSearchParams();
    params.set('limit', String(_state.limit));
    params.set('offset', String(_state.offset));
    var latestOnly = document.getElementById('cat-latest-only');
    params.set('latest_only', (latestOnly && !latestOnly.checked) ? '0' : '1');

    var q = ((document.getElementById('cat-q') || {}).value || '').trim();
    var vendor = ((document.getElementById('cat-vendor') || {}).value || '').trim();
    if (vendor) params.set('vendor', vendor);
    if (tab === 'check-items') {
      if (q) params.set('q', q);
      var res = ((document.getElementById('cat-result') || {}).value || '').trim();
      var cid = ((document.getElementById('cat-check-id') || {}).value || '').trim();
      if (res) params.set('result', res);
      if (cid) params.set('check_id', cid);
    } else if (tab === 'changes') {
      if (q) params.set('object_name', q);
      var ck = ((document.getElementById('cat-change-kind') || {}).value || '').trim();
      var vw = ((document.getElementById('cat-view') || {}).value || '').trim();
      if (ck) params.set('change_kind', ck);
      if (vw) params.set('view', vw);
    } else if (tab === 'objects') {
      if (q) params.set('q', q);
      var ot = ((document.getElementById('cat-object-type') || {}).value || '').trim();
      var vw2 = ((document.getElementById('cat-view') || {}).value || '').trim();
      if (ot) params.set('object_type', ot);
      if (vw2) params.set('view', vw2);
    } else if (tab === 'corners') {
      if (q) params.set('q', q);
      var vw3 = ((document.getElementById('cat-view') || {}).value || '').trim();
      if (vw3) params.set('view', vw3);
    }

    var seq = ++_state.reqSeq;
    var t0 = performance.now();
    var badge = document.getElementById('catalog-timing-badge');
    if (badge) badge.textContent = '查询中…';

    fetch(baseUrl + '?' + params.toString(), { credentials: 'same-origin' })
      .then(function(r) { return r.json(); })
      .then(function(data) {
        if (seq !== _state.reqSeq) return;
        var dt = Math.max(0.1, performance.now() - t0);
        if (badge) badge.textContent = '耗时 ' + dt.toFixed(1) + ' ms';
        if (data.backend === 'disabled') {
          showNotice('当前工作区已关闭跨库检索索引（AI_LIB_QOR_CATALOG_SQLITE=0），无法执行跨库检索。');
        }
        _state.total = Number(data.total || 0);
        if (tab === 'changes') syncChangeKindSelect(data.counts_by_kind || {});
        syncCatalogSegButtons();
        syncCatalogResetButton();
        renderSummaryStrip(tab, data);
        renderTable(tab, data);
        updatePager(_state.total, _state.offset, _state.limit);
      })
      .catch(function(err) {
        if (seq !== _state.reqSeq) return;
        if (badge) badge.textContent = '查询失败';
        showNotice('跨库查询失败：' + (err && err.message ? err.message : '网络异常'));
      });
  };

  window.scheduleCatalogQuery = function() {
    if (_state.timer) clearTimeout(_state.timer);
    _state.timer = setTimeout(function() { window.runCatalogQuery(0); }, 200);
  };

  window.switchCatalogTab = function(tab, btn) {
    if (['check-items', 'changes', 'objects', 'corners'].indexOf(tab) === -1) tab = 'check-items';
    _state.tab = tab;
    _state.offset = 0;
    document.querySelectorAll('.catalog-kpi-btn[data-cat-tab]').forEach(function(b) {
      var active = b.getAttribute('data-cat-tab') === tab;
      b.classList.toggle('active', active);
      b.setAttribute('aria-selected', active ? 'true' : 'false');
      b.setAttribute('tabindex', active ? '0' : '-1');
    });
    updateFilterVisibility(tab);
    window.runCatalogQuery(0);
  };

  window.setCatalogSegFilter = function(kind, val, btn) {
    var map = {
      'result': 'cat-result',
      'object-type': 'cat-object-type',
      'vendor': 'cat-vendor'
    };
    var el = document.getElementById(map[kind]);
    if (!el) return;
    el.value = val || '';
    syncCatalogSegButtons();
    syncCatalogResetButton();
    window.runCatalogQuery(0);
  };

  window.toggleCatalogQuickFilter = function(kind, val) {
    var map = {
      'check-id': 'cat-check-id',
      'change-kind': 'cat-change-kind',
      'object-type': 'cat-object-type',
      'view': 'cat-view'
    };
    var el = document.getElementById(map[kind]);
    if (!el) return;
    el.value = (el.value === val) ? '' : val;
    syncCatalogSegButtons();
    syncCatalogResetButton();
    window.runCatalogQuery(0);
  };

  window.resetCatalogFilters = function() {
    if (_state.timer) {
      clearTimeout(_state.timer);
      _state.timer = null;
    }
    ['cat-q', 'cat-result', 'cat-check-id', 'cat-view', 'cat-object-type', 'cat-change-kind', 'cat-vendor'].forEach(function(id) {
      var el = document.getElementById(id);
      if (el) el.value = '';
    });
    var lo = document.getElementById('cat-latest-only');
    if (lo) lo.checked = true;
    _state.offset = 0;
    syncCatalogSegButtons();
    syncCatalogResetButton();
    window.runCatalogQuery(0);
  };

  window.stepCatalogPage = function(dir) {
    var nextOffset = _state.offset + (dir * _state.limit);
    if (nextOffset < 0 || nextOffset >= _state.total) return;
    window.runCatalogQuery(nextOffset);
  };

  window.rebuildCatalogProjection = function(btn) {
    var sec = secEl();
    if (!sec) return;
    var url = sec.getAttribute('data-api-rebuild');
    var csrf = sec.getAttribute('data-csrf') || '';
    if (btn) {
      btn.disabled = true;
      btn.setAttribute('data-orig-text', btn.textContent);
      btn.textContent = '重建中…';
    }
    var fd = new FormData();
    fd.append('csrf', csrf);
    fetch(url, { method: 'POST', body: fd, credentials: 'same-origin' })
      .then(function(r) { return r.json().then(function(j) { return { ok: r.ok, body: j }; }); })
      .then(function(res) {
        if (!res.ok) throw new Error((res.body && res.body.error) || '重建失败');
        return loadCatalogSummary().then(function() { window.runCatalogQuery(0); });
      })
      .catch(function(err) {
        showNotice('重建检索索引失败：' + (err && err.message ? err.message : '未知错误'));
      })
      .finally(function() {
        if (btn) {
          btn.disabled = false;
          btn.textContent = btn.getAttribute('data-orig-text') || '重建检索索引';
        }
      });
  };

  window.initCatalogSearchPanel = function() {
    if (_state.initialized) return;
    _state.initialized = true;
    updateFilterVisibility(_state.tab);
    loadCatalogSummary().then(function() {
      window.runCatalogQuery(0);
    });
  };
})();

/* ============================================================================
 * PVT / Corner Inventory Table Filter Controller (DOM + bounded server paging)
 * ============================================================================ */
(function() {
  var _pvt = { proc: '', temp: '', page: 1, seq: 0, timer: null };

  function _escPvt(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function _syncPvtChipGroup(groupId, activeVal) {
    var box = document.getElementById(groupId);
    if (!box) return;
    box.querySelectorAll('button[data-val]').forEach(function(b) {
      var on = (b.getAttribute('data-val') || '') === activeVal;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
  }

  function _renderPvtRowHtml(r, showCtx) {
    var pHtml = (r.process && r.process !== '未识别')
      ? '<span class="chip mono" translate="no">' + _escPvt(r.process) + '</span>'
      : '<span class="muted text-xs">未识别</span>';
    var rcHtml = '<span class="muted text-xs">—</span>';
    if (r.rc_base || r.cc_axis) {
      var rawTip = _escPvt(r.rc_raw || r.rc || '');
      rcHtml = '<span class="chip mono" translate="no" title="原文: ' + rawTip + '">' + _escPvt(r.rc_base || '—') + '</span>';
      if (r.cc_axis) rcHtml += ' <span class="chip mono" translate="no">' + _escPvt(r.cc_axis) + '</span>';
      if (r.temp_scaled) rcHtml += ' <span class="tag tag-accent tag-sm" translate="no" title="温度缩放 T 版">T</span>';
    } else if (r.rc && r.rc !== '未识别') {
      rcHtml = '<span class="chip mono" translate="no">' + _escPvt(r.rc) + '</span>';
    }
    var mHtml = (r.models && r.models.length)
      ? r.models.map(function(m) { return '<span class="chip mono" translate="no">' + _escPvt(m) + '</span>'; }).join(' ')
      : '<span class="muted text-xs">—</span>';
    var ctxTd = showCtx
      ? '<td class="mono text-xs muted nowrap" translate="no" title="' + _escPvt(r.context) + '">' + _escPvt(r.context) + '</td>'
      : '';
    var pairHtml = r.pair_status === 'BOTH'
      ? '<span class="state-ok-quiet"><span class="dot" aria-hidden="true"></span>LIB + DB</span>'
      : (r.pair_status === 'LIB_ONLY'
        ? '<span class="state-quiet">仅 .lib</span>'
        : '<span class="tag tag-partial tag-sm">仅 .db</span>');
    var subPaths = '';
    if (r.lib_path) subPaths += '<div class="sub-text mono">' + _escPvt(r.lib_path) + '</div>';
    if (r.db_path && r.db_path !== r.lib_path) subPaths += '<div class="sub-text mono">' + _escPvt(r.db_path) + '</div>';
    return '<tr>'
      + '<td class="nowrap">' + pHtml + '</td>'
      + '<td class="mono num nowrap" translate="no">' + _escPvt(r.voltage || '未识别') + '</td>'
      + '<td class="mono num nowrap" translate="no">' + _escPvt(r.temperature || '未识别') + '</td>'
      + '<td class="nowrap">' + rcHtml + '</td>'
      + '<td class="nowrap">' + mHtml + '</td>'
      + ctxTd
      + '<td class="nowrap">' + pairHtml + '</td>'
      + '<td class="mono col-path" translate="no" title="' + _escPvt(r.lib_path || r.db_path || '') + '"><strong>' + _escPvt(r.stem || '') + '</strong>' + subPaths + '</td>'
      + '</tr>';
  }

  function _fetchPvtPage(tbl) {
    var apiUrl = tbl.getAttribute('data-api-url');
    if (!apiUrl) return;
    var volt = ((document.getElementById('pvt-volt-sel') || {}).value || '').trim();
    var rcBase = ((document.getElementById('pvt-rc-sel') || {}).value || '').trim();
    var ccAxis = ((document.getElementById('pvt-cc-sel') || {}).value || '').trim();
    var tScale = ((document.getElementById('pvt-tscale-sel') || {}).value || '').trim();
    var model = ((document.getElementById('pvt-model-sel') || {}).value || '').trim();
    var ctx = ((document.getElementById('pvt-ctx-sel') || {}).value || '').trim();
    var pair = ((document.getElementById('pvt-pair-sel') || {}).value || '').trim();
    var q = ((document.getElementById('pvt-search') || {}).value || '').trim();
    var ps = parseInt(tbl.getAttribute('data-page-size') || '60', 10) || 60;
    var showCtx = tbl.getAttribute('data-show-ctx') === '1';

    var params = new URLSearchParams();
    params.set('vendor', tbl.getAttribute('data-vendor') || '');
    params.set('library', tbl.getAttribute('data-library') || '');
    if (tbl.getAttribute('data-ip')) params.set('ip', tbl.getAttribute('data-ip'));
    if (tbl.getAttribute('data-revision')) params.set('revision', tbl.getAttribute('data-revision'));
    if (_pvt.proc) params.set('proc', _pvt.proc);
    if (_pvt.temp) params.set('temp', _pvt.temp);
    if (volt) params.set('volt', volt);
    if (rcBase) params.set('rc_base', rcBase);
    if (ccAxis) params.set('cc_axis', ccAxis);
    if (tScale) params.set('temp_scaled', tScale);
    if (model) params.set('model', model);
    if (ctx) params.set('ctx', ctx);
    if (pair) params.set('pair', pair);
    if (q) params.set('q', q);
    params.set('page', String(_pvt.page));
    params.set('page_size', String(ps));

    var dirty = !!(_pvt.proc || _pvt.temp || volt || rcBase || ccAxis || tScale || model || ctx || pair || q);
    var resetBtn = document.getElementById('pvt-filter-reset');
    if (resetBtn) resetBtn.hidden = !dirty;

    var seq = ++_pvt.seq;
    fetch(apiUrl + '?' + params.toString(), { credentials: 'same-origin' })
      .then(function(r) { return r.json(); })
      .then(function(d) {
        if (seq !== _pvt.seq || !d || !Array.isArray(d.rows)) return;
        var tbody = tbl.querySelector('tbody');
        if (tbody) {
          var cols = showCtx ? 8 : 7;
          tbody.innerHTML = d.rows.length
            ? d.rows.map(function(r) { return _renderPvtRowHtml(r, showCtx); }).join('')
            : '<tr><td colspan="' + cols + '" class="muted">当前筛选条件下无匹配 Corner。</td></tr>';
        }
        var pg = Number(d.page || 1);
        var pgs = Number(d.pages || 1);
        var matched = Number(d.matched || 0);
        var tot = Number(d.total || matched);
        tbl.setAttribute('data-page', String(pg));
        tbl.setAttribute('data-pages', String(pgs));
        var cntEl = document.getElementById('pvt-filter-count');
        if (cntEl) cntEl.textContent = '第 ' + pg + '/' + pgs + ' 页 · ' + (dirty ? ('匹配 ' + matched + ' / 共 ' + tot + ' 项') : ('共 ' + tot + ' 项'));
        var pager = document.getElementById('pvt-inventory-pager');
        if (pager) pager.hidden = (pgs <= 1);
        var info = document.getElementById('pvt-pager-info');
        if (info) info.textContent = '第 ' + pg + ' / ' + pgs + ' 页 · 每页 ' + ps + ' 项（匹配 ' + matched + ' / 共 ' + tot + ' 项）';
        var prev = document.getElementById('pvt-prev-btn');
        var next = document.getElementById('pvt-next-btn');
        if (prev) prev.disabled = (pg <= 1);
        if (next) next.disabled = (pg >= pgs);
      })
      .catch(function() {});
  }

  window.setPvtChipFilter = function(kind, val) {
    if (kind === 'proc') {
      _pvt.proc = (_pvt.proc === val && val !== '') ? '' : (val || '');
      _syncPvtChipGroup('pvt-proc-chips', _pvt.proc);
    } else if (kind === 'temp') {
      _pvt.temp = (_pvt.temp === val && val !== '') ? '' : (val || '');
      _syncPvtChipGroup('pvt-temp-chips', _pvt.temp);
    }
    _pvt.page = 1;
    window.applyPvtFilters();
  };

  window.stepPvtPage = function(delta) {
    var tbl = document.getElementById('pvt-inventory-table');
    if (!tbl || tbl.getAttribute('data-server-paged') !== '1') return;
    var cur = parseInt(tbl.getAttribute('data-page') || '1', 10) || 1;
    var pgs = parseInt(tbl.getAttribute('data-pages') || '1', 10) || 1;
    var next = Math.max(1, Math.min(pgs, cur + delta));
    if (next === cur) return;
    _pvt.page = next;
    _fetchPvtPage(tbl);
  };

  window.applyPvtFilters = function() {
    var tbl = document.getElementById('pvt-inventory-table');
    if (!tbl) return;
    if (tbl.getAttribute('data-server-paged') === '1') {
      _pvt.page = 1;
      if (_pvt.timer) clearTimeout(_pvt.timer);
      _pvt.timer = setTimeout(function() { _fetchPvtPage(tbl); }, 120);
      return;
    }
    var volt = ((document.getElementById('pvt-volt-sel') || {}).value || '').trim();
    var rcBase = ((document.getElementById('pvt-rc-sel') || {}).value || '').trim();
    var ccAxis = ((document.getElementById('pvt-cc-sel') || {}).value || '').trim();
    var tScale = ((document.getElementById('pvt-tscale-sel') || {}).value || '').trim();
    var model = ((document.getElementById('pvt-model-sel') || {}).value || '').trim();
    var ctx = ((document.getElementById('pvt-ctx-sel') || {}).value || '').trim();
    var pair = ((document.getElementById('pvt-pair-sel') || {}).value || '').trim();
    var q = ((document.getElementById('pvt-search') || {}).value || '').trim().toLowerCase();

    var rows = tbl.querySelectorAll('tbody tr');
    var shown = 0;
    rows.forEach(function(tr) {
      var ok = true;
      if (_pvt.proc && tr.getAttribute('data-proc') !== _pvt.proc) ok = false;
      if (ok && _pvt.temp && tr.getAttribute('data-temp') !== _pvt.temp) ok = false;
      if (ok && volt && tr.getAttribute('data-volt') !== volt) ok = false;
      if (ok && rcBase && (tr.getAttribute('data-rc-base') || tr.getAttribute('data-rc')) !== rcBase) ok = false;
      if (ok && ccAxis) {
        var rcc = tr.getAttribute('data-cc') || '';
        if (ccAxis === '未标注') {
          if (rcc) ok = false;
        } else if (rcc !== ccAxis) {
          ok = false;
        }
      }
      if (ok && tScale && (tr.getAttribute('data-tscale') || '0') !== tScale) ok = false;
      if (ok && ctx && tr.getAttribute('data-ctx') !== ctx) ok = false;
      if (ok && pair && tr.getAttribute('data-pair') !== pair) ok = false;
      if (ok && model) {
        var ms = (tr.getAttribute('data-models') || '').split(',');
        if (ms.indexOf(model) === -1) ok = false;
      }
      if (ok && q && (tr.getAttribute('data-text') || '').indexOf(q) === -1) ok = false;
      tr.hidden = !ok;
      if (ok) shown++;
    });

    var dirty = !!(_pvt.proc || _pvt.temp || volt || rcBase || ccAxis || tScale || model || ctx || pair || q);
    var cntEl = document.getElementById('pvt-filter-count');
    if (cntEl) cntEl.textContent = dirty ? ('显示 ' + shown + ' / 共 ' + rows.length + ' 项') : ('共 ' + rows.length + ' 项');
    var resetBtn = document.getElementById('pvt-filter-reset');
    if (resetBtn) resetBtn.hidden = !dirty;
  };

  window.resetPvtFilters = function() {
    _pvt.proc = '';
    _pvt.temp = '';
    _pvt.page = 1;
    _syncPvtChipGroup('pvt-proc-chips', '');
    _syncPvtChipGroup('pvt-temp-chips', '');
    ['pvt-volt-sel', 'pvt-rc-sel', 'pvt-cc-sel', 'pvt-tscale-sel', 'pvt-model-sel', 'pvt-ctx-sel', 'pvt-pair-sel', 'pvt-search'].forEach(function(id) {
      var el = document.getElementById(id);
      if (el) el.value = '';
    });
    window.applyPvtFilters();
  };
})();

/* ==========================================================================
   Macro Physical & Interface Summary Lazy Hydration + Sticky Jump Bar
   ========================================================================== */
(function() {
  function _renderMacroCard(card, data) {
    var body = card.querySelector('[data-macro-body]');
    var statusEl = card.querySelector('[data-macro-status]');
    var subEl = card.querySelector('[data-macro-subtitle]');
    if (!body) return;
    if (!data || !data.has_macros || !Array.isArray(data.rows) || !data.rows.length) {
      if (statusEl) statusEl.textContent = '无 Macro 缓存';
      body.innerHTML = '<div class="card-body muted text-xs">当前检查范围内暂未解析到 LEF Macro 或 Liberty Cell 明细。</div>';
      return;
    }
    var s = data.summary || {};
    if (statusEl) {
      statusEl.textContent = s.truncated
        ? ('展示前 ' + s.shown_count + ' / 共 ' + s.macro_count + ' 项')
        : ('共 ' + s.macro_count + ' 个 Macro');
    }
    if (subEl && data.source_note) {
      subEl.textContent = data.source_note + '（LEF ' + (s.lef_files_parsed || 0) + ' 份 · Liberty ' + (s.lib_files_parsed || 0) + ' 份）';
    }
    var totArea = (s.total_area_um2 != null) ? (String(s.total_area_um2) + ' µm²') : '—';
    var kpiHtml = '<div class="macro-kpi-strip">'
      + '<span class="macro-kpi-item">Macro 总数<strong>' + _escHtml(s.macro_count || 0) + '</strong></span>'
      + '<span class="macro-kpi-item">已获物理尺寸<strong>' + _escHtml(s.with_lef_count || 0) + '</strong></span>'
      + '<span class="macro-kpi-item">总面积<strong>' + _escHtml(totArea) + '</strong></span>'
      + '<span class="macro-kpi-item">Liberty 配对<strong>' + _escHtml(s.lib_matched_count || 0) + '</strong></span>'
      + (s.missing_phys_count ? '<span class="macro-kpi-item is-warn">缺物理尺寸<strong>' + _escHtml(s.missing_phys_count) + '</strong></span>' : '')
      + '</div>';

    var trs = data.rows.map(function(r) {
      var wh = (r.width_um != null && r.height_um != null) ? (r.width_um + ' × ' + r.height_um) : '—';
      var area = (r.area_um2 != null) ? String(r.area_um2) : '—';
      var pins = [];
      if (r.sig_in) pins.push('<span class="tag tag-dir-in tag-sm num">IN ' + r.sig_in + '</span>');
      if (r.sig_out) pins.push('<span class="tag tag-dir-out tag-sm num">OUT ' + r.sig_out + '</span>');
      if (r.sig_inout) pins.push('<span class="tag tag-dir-inout tag-sm num">IO ' + r.sig_inout + '</span>');
      if (r.sig_other) pins.push('<span class="tag tag-inherited tag-sm num">其他 ' + r.sig_other + '</span>');
      var pinHtml = '<span class="macro-pin-row"><strong class="num mono" style="margin-right:4px">' + (r.sig_total || 0) + '</strong>'
        + (pins.length ? pins.join('') : '<span class="muted text-xs">—</span>') + '</span>';

      var pgList = Array.isArray(r.pg_pins) ? r.pg_pins : [];
      var pgHtml = pgList.length
        ? '<span class="macro-pg-wrap">' + pgList.slice(0, 5).map(function(p) {
            return '<span class="chip mono" translate="no">' + _escHtml(p) + '</span>';
          }).join('') + (pgList.length > 5 ? '<span class="muted text-xs num">+' + (pgList.length - 5) + '</span>' : '') + '</span>'
        : '<span class="muted text-xs">—</span>';

      var viewsHtml = (Array.isArray(r.views) ? r.views : []).map(function(v) {
        return '<span class="chip mono" translate="no">' + _escHtml(v) + '</span>';
      }).join(' ');
      if (r.lib_matched === false) {
        viewsHtml += ' <span class="tag tag-partial tag-sm">缺 Lib</span>';
      }

      var linkHtml = r.facts_url
        ? '<a class="cell-link-muted" href="' + _escHtml(r.facts_url) + '">明细 →</a>'
        : '<span class="muted text-xs">—</span>';

      return '<tr>'
        + '<td><strong class="mono" translate="no">' + _escHtml(r.name) + '</strong>'
        + (r.lef_path ? '<div class="sub-text mono" translate="no">' + _escHtml(r.lef_path) + '</div>' : '') + '</td>'
        + '<td class="macro-num-cell">' + _escHtml(wh) + '</td>'
        + '<td class="macro-num-cell">' + _escHtml(area) + '</td>'
        + '<td class="nowrap">' + pinHtml + '</td>'
        + '<td>' + pgHtml + '</td>'
        + '<td class="nowrap">' + (viewsHtml || '<span class="muted text-xs">—</span>') + '</td>'
        + '<td class="align-right nowrap">' + linkHtml + '</td>'
        + '</tr>';
    }).join('');

    body.innerHTML = kpiHtml
      + '<div class="table-wrap scroll-box-sm"><table class="table-dense" aria-label="Macro 物理与接口速览明细表">'
      + '<thead><tr>'
      + '<th scope="col">Macro 名称</th>'
      + '<th scope="col" class="w-130 align-right">尺寸 W×H (µm)</th>'
      + '<th scope="col" class="w-100 align-right">面积 (µm²)</th>'
      + '<th scope="col">信号 Pin</th>'
      + '<th scope="col" class="w-160">PG Pin</th>'
      + '<th scope="col" class="w-140">来源 View</th>'
      + '<th scope="col" class="w-80 align-right">解析</th>'
      + '</tr></thead><tbody>' + trs + '</tbody></table></div>';
  }

  function _loadMacroCard(card) {
    if (!card || card.dataset.macroLoaded === '1' || card.dataset.macroLoading === '1') return;
    // Defer cards inside hidden tabs until visible
    if (card.closest && card.closest('[hidden]')) return;
    var baseUrl = card.getAttribute('data-macros-url');
    var vendor = card.getAttribute('data-vendor') || '';
    var library = card.getAttribute('data-library') || '';
    var name = card.getAttribute('data-check-name') || '';
    var kind = card.getAttribute('data-kind') || 'effective';
    if (!baseUrl || !vendor || !library || !name) return;
    card.dataset.macroLoading = '1';
    var url = baseUrl + '?vendor=' + encodeURIComponent(vendor)
      + '&library=' + encodeURIComponent(library)
      + '&name=' + encodeURIComponent(name)
      + '&kind=' + encodeURIComponent(kind);
    fetch(url, {credentials: 'same-origin'})
      .then(function(r) { return r.ok ? r.json() : Promise.reject(new Error('HTTP ' + r.status)); })
      .then(function(data) {
        card.dataset.macroLoaded = '1';
        card.dataset.macroLoading = '0';
        _renderMacroCard(card, data);
      })
      .catch(function() {
        card.dataset.macroLoading = '0';
        var statusEl = card.querySelector('[data-macro-status]');
        var body = card.querySelector('[data-macro-body]');
        if (statusEl) statusEl.textContent = '加载失败';
        if (body) body.innerHTML = '<div class="card-body muted text-xs">暂无法读取 Macro 缓存，可点击各文件「明细」查看。</div>';
      });
  }

  window.initMacroSummaryCards = function() {
    document.querySelectorAll('[data-macros-url]').forEach(_loadMacroCard);
  };

  function _initSectionJumpBar() {
    var nav = document.querySelector('[data-sec-jump-bar]');
    if (!nav) return;
    var links = Array.prototype.slice.call(nav.querySelectorAll('.sec-jump-link[href^="#"]'));
    if (!links.length) return;

    function _setActive(id) {
      links.forEach(function(a) {
        var on = a.getAttribute('href') === '#' + id;
        a.classList.toggle('is-active', on);
      });
    }
    links.forEach(function(a) {
      a.addEventListener('click', function() {
        var id = (a.getAttribute('href') || '').slice(1);
        if (id) _setActive(id);
      });
    });

    if (typeof window.IntersectionObserver === 'function') {
      var targets = links.map(function(a) {
        return document.getElementById((a.getAttribute('href') || '').slice(1));
      }).filter(Boolean);
      if (!targets.length) return;
      var obs = new IntersectionObserver(function(entries) {
        var topVis = null;
        entries.forEach(function(ent) {
          if (ent.isIntersecting) {
            if (!topVis || ent.boundingClientRect.top < topVis.boundingClientRect.top) topVis = ent;
          }
        });
        if (topVis && topVis.target && topVis.target.id) _setActive(topVis.target.id);
      }, {rootMargin: '-110px 0px -65% 0px', threshold: 0.01});
      targets.forEach(function(el) { obs.observe(el); });
    }
  }

  /* 3D Coverflow / Kaleidoscope Version Carousel controller (1 card = 1 version, no auto-play) */
  var _vdeckIdx = 0;
  window.vdeckGo = function(idx) {
    var wrap = document.getElementById('sec-summary-deck');
    if (!wrap) return;
    var cards = wrap.querySelectorAll('[data-vdeck-card]');
    var dots = wrap.querySelectorAll('[data-vdeck-dot]');
    var n = cards.length;
    if (!n) return;
    _vdeckIdx = ((idx % n) + n) % n;
    wrap.setAttribute('data-vdeck-active', String(_vdeckIdx));
    cards.forEach(function(el, i) {
      var rel = i - _vdeckIdx;
      var clamped = rel < -2 ? -3 : (rel > 2 ? 3 : rel);
      el.setAttribute('data-pos', String(clamped));
      el.setAttribute('aria-hidden', rel === 0 ? 'false' : 'true');
      var links = el.querySelectorAll('a, button');
      links.forEach(function(ctl) {
        ctl.tabIndex = (rel === 0) ? 0 : -1;
      });
    });
    dots.forEach(function(btn, i) {
      var on = (i === _vdeckIdx);
      btn.classList.toggle('is-active', on);
      btn.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    var posEl = document.getElementById('vdeck-pos');
    if (posEl) posEl.textContent = (_vdeckIdx + 1) + ' / ' + n;
  };
  window.vdeckStep = function(delta) {
    window.vdeckGo(_vdeckIdx + (delta || 0));
  };
  function _initVersionCarousel() {
    var wrap = document.getElementById('sec-summary-deck');
    if (!wrap) return;
    var initIdx = parseInt(wrap.getAttribute('data-vdeck-active') || '0', 10);
    if (isNaN(initIdx)) initIdx = 0;
    window.vdeckGo(initIdx);
    wrap.addEventListener('keydown', function(ev) {
      if (ev.key === 'ArrowRight') { ev.preventDefault(); window.vdeckStep(1); }
      else if (ev.key === 'ArrowLeft') { ev.preventDefault(); window.vdeckStep(-1); }
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function() {
      window.initMacroSummaryCards();
      _initSectionJumpBar();
      _initVersionCarousel();
    });
  } else {
    window.initMacroSummaryCards();
    _initSectionJumpBar();
    _initVersionCarousel();
  }
})();
