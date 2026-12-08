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
    return window.AiLib && window.AiLib.escHtml
      ? window.AiLib.escHtml(s)
      : String(s == null ? '' : s)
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

  function checkViewHref(vendor, library, checkName, hash) {
    var sec = secEl();
    var base = (sec && sec.getAttribute('data-check-view-url')) || '/path/check/view';
    var q = new URLSearchParams();
    q.set('vendor', vendor || '');
    q.set('library', library || '');
    q.set('name', checkName || '');
    return base + '?' + q.toString() + (hash || '#check-rules');
  }

  function indexHref(vendor, library, businessIp, revision, view, query) {
    var sec = secEl();
    var base = (sec && sec.getAttribute('data-index-url')) || '/path/index';
    var q = new URLSearchParams();
    q.set('vendor', vendor || '');
    q.set('library', library || '');
    if (businessIp) q.set('ip', businessIp);
    if (revision) q.set('revision', revision);
    if (view) q.set('view', view);
    if (query) q.set('q', query);
    return base + '?' + q.toString();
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
        var subChk = document.getElementById('cat-sub-check-items');
        if (subChk) {
          subChk.textContent = failTotal > 0 ? ('当前最新存在 ' + failTotal + ' 项失败') : '跨库排查失败与风险规则';
          subChk.classList.toggle('is-danger', failTotal > 0);
        }

        var metaEl = document.getElementById('catalog-meta-line');
        if (metaEl) {
          var rebuilt = data.last_rebuild_at
            ? (formatLocalUtcString(data.last_rebuild_at, 'short') || data.last_rebuild_at.slice(5, 16).replace('T', ' '))
            : '—';
          metaEl.textContent = Number(tot.libraries || 0) + ' 库 / ' + Number(tot.revisions || 0) + ' 有效版 · 更新于 ' + rebuilt;
          metaEl.title = '投影结构 v' + (data.projection_version || '2.3') + '（只读派生缓存，不扫 RAW）';
        }
        var pillEl = document.getElementById('catalog-index-pill');
        if (pillEl) {
          pillEl.textContent = '已索引 ' + Number(tot.libraries || 0) + ' 库 ▾';
        }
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
            b.classList.toggle('is-fail-seg', v === 'FAIL' && cnt > 0);
          });
        }
        return data;
      })
      .catch(function(err) {
        showNotice('加载跨库检索汇总失败：' + (err && err.message ? err.message : '网络异常'));
        return null;
      });
  }

  function syncObjectTypeSegCounts(countsByType) {
    var seg = document.getElementById('cat-object-type-seg');
    if (!seg || !countsByType) return;
    var allCnt = 0;
    Object.keys(countsByType).forEach(function(k) { allCnt += Number(countsByType[k] || 0); });
    var labels = { '': '全部类型', MACRO: 'MACRO', CELL: 'CELL', MODULE: 'MODULE', SUBCKT: 'SUBCKT' };
    seg.querySelectorAll('button[data-val]').forEach(function(b) {
      var v = b.getAttribute('data-val') || '';
      var cnt = v ? Number(countsByType[v] || 0) : allCnt;
      b.innerHTML = (labels[v] || v) + ' <span class="seg-cnt num">' + cnt + '</span>';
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
          + (Number(r.pass_count) > 0 ? '<span class="state-ok-quiet text-xs num">通过 ' + Number(r.pass_count) + '</span>' : '')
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
        var chgHref = r.check_name
          ? checkViewHref(r.vendor, r.library, r.check_name, '#cv-changes-section')
          : indexHref(r.vendor, r.library, r.business_ip, r.revision, r.view, r.file_path || '');
        var objLink = '<a href="' + esc(chgHref) + '" class="mono" translate="no"><strong>' + esc(r.object_name) + '</strong></a>';
        var pathCell = r.file_path
          ? '<a class="cell-link-muted mono text-xs" href="' + esc(indexHref(r.vendor, r.library, r.business_ip, r.revision, r.view, r.file_path)) + '" title="在文件索引中定位此文件" translate="no">' + esc(r.file_path) + '</a>'
          : '—';
        return '<tr>'
          + '<td>' + objLink
          + '<div class="sub-text"><span class="chip mono">' + esc(r.object_type) + '</span> <span class="muted">' + esc(r.view) + '</span></div></td>'
          + '<td>' + renderLibLink(r, '#checks') + '<div class="sub-text mono" translate="no">' + revPair + '</div></td>'
          + '<td class="nowrap"><span class="tag tag-partial tag-sm">' + esc(changeKindLabel(r.change_kind)) + '</span></td>'
          + '<td>' + deltaHtml + '</td>'
          + '<td class="catalog-path-cell">' + pathCell + '</td>'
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
        var objHref = libHref(r.vendor, r.library, r.business_ip, r.revision, '#checks');
        var viewFilesHref = indexHref(r.vendor, r.library, r.business_ip, r.revision, r.view, '');
        return '<tr>'
          + '<td class="mono" translate="no"><a href="' + esc(objHref) + '" title="查看该库检查与 Macro 速览"><strong>' + esc(r.object_name) + '</strong></a>'
          + '<div class="sub-text"><span class="chip mono">' + esc(r.object_type) + '</span> <span class="muted mono">' + esc(r.view) + '</span></div></td>'
          + '<td>' + renderLibLink(r, '#members') + '</td>'
          + '<td class="num">' + Number(r.pin_count || 0) + '</td>'
          + '<td class="mono num text-xs">' + dimText + '</td>'
          + '<td class="num"><a class="cell-link-muted" href="' + esc(viewFilesHref) + '" title="在文件索引中按该 View 查看相关文件">' + Number(r.corner_file_count || 1) + ' 份</a></td>'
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
        var fileJump = indexHref(r.vendor, r.library, r.business_ip, r.revision, r.view, r.filename || r.file_path || '');
        var fp = String(r.file_path || '');
        var slash = fp.lastIndexOf('/');
        var dirPart = slash >= 0 ? fp.slice(0, slash + 1) : '';
        return '<tr>'
          + '<td><span class="chip mono">' + esc(r.view) + '</span></td>'
          + '<td class="catalog-path-cell"><div class="path-stack" title="' + esc(fp) + '" translate="no">'
          + '<a class="path-file" href="' + esc(fileJump) + '" title="在文件索引中直接定位此文件">' + esc(r.filename || fp) + '</a>'
          + (dirPart ? '<span class="path-dir">' + esc(dirPart) + '</span>' : '')
          + '</div></td>'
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
      matchEl.textContent = '命中 ' + Number(total || 0) + ' 条';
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
        if (tab === 'objects') syncObjectTypeSegCounts(data.counts_by_type || {});
        // Keep active tab KPI card count aligned with default unfiltered view (no count contradiction)
        var hasSubFilter = !!(((document.getElementById('cat-q') || {}).value || '').trim()
          || ((document.getElementById('cat-vendor') || {}).value || '').trim()
          || ((document.getElementById('cat-result') || {}).value || '').trim()
          || ((document.getElementById('cat-check-id') || {}).value || '').trim()
          || ((document.getElementById('cat-view') || {}).value || '').trim()
          || ((document.getElementById('cat-object-type') || {}).value || '').trim()
          || ((document.getElementById('cat-change-kind') || {}).value || '').trim());
        if (!hasSubFilter) {
          var cardIdMap = {
            'check-items': 'cat-count-check-items',
            'changes': 'cat-count-changes',
            'objects': 'cat-count-objects',
            'corners': 'cat-count-corners'
          };
          var cardEl = document.getElementById(cardIdMap[tab]);
          if (cardEl) cardEl.textContent = String(_state.total);
        }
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

