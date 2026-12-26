/* Core Workbench Shell: Confirm Modal, Async Job Monitor, Shared Helpers, Timeline/Copy & Help Filters */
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
  activeJobButtons.forEach(function(b) { b.disabled = false; });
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


function _escHtml(s) {
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}


/* Intranet-safe shared utilities namespace (single source for escHtml, csrfToken, copyText) */
var _copyToastTimer = null;
var _COPY_OK_SVG = '<svg class="ico ico-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>';

function _showCopyToast(msg) {
  var el = document.getElementById('copy-toast');
  if (!el) return;
  el.textContent = msg || '已复制到剪贴板';
  el.hidden = false;
  if (_copyToastTimer) clearTimeout(_copyToastTimer);
  _copyToastTimer = setTimeout(function() { el.hidden = true; }, 1800);
}

function _fallbackCopyText(text) {
  var ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.position = 'fixed';
  ta.style.left = '-9999px';
  document.body.appendChild(ta);
  ta.select();
  var ok = false;
  try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
  document.body.removeChild(ta);
  return ok;
}

function _copyTextShared(text, btn, toastMsg) {
  var str = String(text || '');
  if (!str) return;
  var done = function(ok) {
    if (!ok) { _showCopyToast('复制受浏览器限制，请手动选中复制'); return; }
    if (toastMsg !== false) _showCopyToast(toastMsg || '已复制路径到剪贴板');
    if (btn) {
      if (btn.classList && btn.classList.contains('copy-icon-btn')) {
        var origHtml = btn.getAttribute('data-orig-html') || btn._origHtml || btn.innerHTML;
        btn.setAttribute('data-orig-html', origHtml);
        btn._origHtml = origHtml;
        btn.innerHTML = _COPY_OK_SVG;
        btn.classList.add('copied', 'is-copied');
        setTimeout(function() {
          btn.innerHTML = origHtml;
          btn.classList.remove('copied', 'is-copied');
        }, 1250);
      } else {
        var orig = btn.getAttribute('data-orig-label') || btn.textContent;
        btn.setAttribute('data-orig-label', orig);
        btn.textContent = '已复制';
        btn.classList.add('copied');
        setTimeout(function() {
          btn.textContent = orig;
          btn.classList.remove('copied');
        }, 1250);
      }
    }
  };
  if (navigator.clipboard && navigator.clipboard.writeText && window.isSecureContext) {
    navigator.clipboard.writeText(str).then(function() { done(true); }, function() { done(_fallbackCopyText(str)); });
  } else {
    done(_fallbackCopyText(str));
  }
}

window.AiLib = {
  escHtml: _escHtml,
  csrfToken: function() {
    return _csrfToken() || ((document.getElementById('sync-pane-config') || {}).getAttribute && document.getElementById('sync-pane-config').getAttribute('data-csrf')) || '';
  },
  copyText: _copyTextShared
};
window.aiLibCopy = _copyTextShared;


/* Level 3 Timeline Toggle & Copy */
function toggleTimeline(id, btn) {
  var row = document.getElementById(id);
  if (!row) return;
  var show = (row.style.display === 'none' || !row.style.display);
  row.style.display = show ? 'table-row' : 'none';
  btn.setAttribute('aria-expanded', show ? 'true' : 'false');
  btn.textContent = show ? '收起' : '展开';
}

function copyPath(btn, text) {
  _copyTextShared(text, btn, false);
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

/* Backward-compatible auto-loader for sibling workbench modules when an older cached template only includes path_workbench.js */
(function ensureSplitWorkbenchModules() {
  var siblings = [
    'workbench_nav.js',
    'workbench_library.js',
    'workbench_config.js',
    'workbench_checks.js',
    'workbench_catalog.js',
    'workbench_pvtrc_macro.js'
  ];
  var cur = document.currentScript || document.querySelector('script[src*="path_workbench.js"]');
  var rawSrc = (cur && cur.getAttribute('src')) || '/static/path_workbench.js';
  var qIdx = rawSrc.indexOf('?');
  var query = qIdx >= 0 ? rawSrc.slice(qIdx) : '';
  var pathOnly = qIdx >= 0 ? rawSrc.slice(0, qIdx) : rawSrc;
  var baseDir = pathOnly.slice(0, pathOnly.lastIndexOf('/') + 1) || '/static/';
  siblings.forEach(function(file) {
    if (document.querySelector('script[src*="' + file + '"]')) return;
    var s = document.createElement('script');
    s.src = baseDir + file + query;
    s.async = false;
    (document.body || document.head || document.documentElement).appendChild(s);
  });
})();

