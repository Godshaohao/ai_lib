/* Overview & Navigation Shell: Level 1 Filters, Collapsible Sidebar, Overview Views, Activity/Sync Tables & Auto-Filter */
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

