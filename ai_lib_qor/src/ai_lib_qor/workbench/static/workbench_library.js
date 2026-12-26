/* Library Detail & Check View: Accessible Tabs/Hash Sync, Member/Focus/Artifact Filters & Check View Paging */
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
  var evoTopBtn = document.getElementById('tab-btn-evolution');
  var chkTopBtn = document.getElementById('tab-btn-checks');
  if (evoTopBtn && chkTopBtn) {
    var isEvo = (name === 'overall');
    evoTopBtn.classList.toggle('active', isEvo);
    evoTopBtn.setAttribute('aria-selected', String(isEvo));
    chkTopBtn.classList.toggle('active', !isEvo);
    chkTopBtn.setAttribute('aria-selected', String(!isEvo));
  }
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
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', restoreTab);
  } else {
    setTimeout(restoreTab, 0);
  }
})();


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
function _renderPathStackHtml(relPath, titleAttr, isRemoved) {
  var rp = String(relPath || '');
  var slash = rp.lastIndexOf('/');
  var fname = slash >= 0 ? rp.slice(slash + 1) : rp;
  var dir = slash >= 0 ? rp.slice(0, slash + 1) : '';
  var fileCls = isRemoved ? 'path-file path-main' : 'path-file';
  return '<div class="path-stack" title="' + _escHtml(titleAttr || rp) + '" translate="no">'
    + '<span class="' + fileCls + '">' + _escHtml(fname) + '</span>'
    + (dir ? '<span class="path-dir">' + _escHtml(dir) + '</span>' : '')
    + '</div>';
}
function _renderMemberRowHtml(m, isLatest, baseLabel, revLabel, hasBaseline) {
  var copySvg = '<svg class="ico ico-sm" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
  if (m.is_removed) {
    return '<tr class="row-removed" data-view="' + _escHtml(m.view) + '" data-diff="REMOVED" data-content="REMOVED">'
      + (hasBaseline ? '<td><span class="tag tag-failed tag-sm"><span class="dot" aria-hidden="true"></span>已移除</span></td>' : '')
      + '<td class="mono text-xs muted" translate="no">' + _escHtml(m.view) + '</td>'
      + '<td><div class="path-cell">' + _renderPathStackHtml(m.relative_path, '基线 ' + baseLabel + ' 中存在，当前 ' + revLabel + ' 已移除', true) + '</div></td>'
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
    + '<td><div class="path-cell">' + _renderPathStackHtml(m.relative_path, m.path || m.relative_path, false)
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


function filterSizeDiffs(mode, btn) {
  if (btn) _setSegPressed(btn);
  document.querySelectorAll('#size-diffs-table tbody tr').forEach(function(tr) {
    var st = tr.getAttribute('data-status') || '';
    tr.style.display = (mode === 'changed' && st === 'UNCHANGED') ? 'none' : '';
  });
}

