/* ============================================================================
 * PVT / Corner Inventory Table Filter Controller (DOM + bounded server paging)
 * ============================================================================ */
(function() {
  var _pvt = { proc: '', temp: '', page: 1, seq: 0, timer: null };

  function _escPvt(s) {
    if (window.AiLib && window.AiLib.escHtml) return window.AiLib.escHtml(s);
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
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

  window.guardFormalSubmit = function(form, busyLabel) {
    if (!form || form.dataset.submitting === '1') return false;
    form.dataset.submitting = '1';
    var btn = form.querySelector('button[type="submit"]');
    if (btn) {
      btn.disabled = true;
      btn.setAttribute('aria-busy', 'true');
      btn.textContent = busyLabel || '体检中…';
    }
    return true;
  };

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
