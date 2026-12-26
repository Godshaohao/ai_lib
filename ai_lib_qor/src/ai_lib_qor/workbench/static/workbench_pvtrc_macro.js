/* ============================================================================
 * PVT / Corner Inventory Table Filter Controller (DOM + Layer-5 SSR paging)
 * ============================================================================ */
(function() {
  var _pvt = { proc: '', temp: '', page: 1, seq: 0, timer: null };

  function _syncPvtChipGroup(groupId, activeVal) {
    var box = document.getElementById(groupId);
    if (!box) return;
    box.querySelectorAll('button[data-val]').forEach(function(b) {
      var on = (b.getAttribute('data-val') || '') === activeVal;
      b.classList.toggle('active', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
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
    params.set('show_ctx', showCtx ? '1' : '0');
    params.set('include_html', '1');

    var dirty = !!(_pvt.proc || _pvt.temp || volt || rcBase || ccAxis || tScale || model || ctx || pair || q);
    var resetBtn = document.getElementById('pvt-filter-reset');
    if (resetBtn) resetBtn.hidden = !dirty;

    var seq = ++_pvt.seq;
    fetch(apiUrl + '?' + params.toString(), { credentials: 'same-origin' })
      .then(function(r) { return r.json(); })
      .then(function(d) {
        if (seq !== _pvt.seq || !d || !Array.isArray(d.rows)) return;
        var tbody = tbl.querySelector('tbody');
        if (tbody && typeof d.rows_html === 'string') {
          tbody.innerHTML = d.rows_html;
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
   Macro Physical & Interface Summary Lazy Hydration (Layer-5 SSR) + Jump Bar
   ========================================================================== */
(function() {
  function _renderMacroCard(card, data) {
    var body = card.querySelector('[data-macro-body]');
    var statusEl = card.querySelector('[data-macro-status]');
    var subEl = card.querySelector('[data-macro-subtitle]');
    if (!body) return;
    if (!data || !data.has_macros || !Array.isArray(data.rows) || !data.rows.length) {
      if (statusEl) statusEl.textContent = '无 Macro 缓存';
      body.innerHTML = (data && typeof data.body_html === 'string')
        ? data.body_html
        : '<div class="card-body muted text-xs">当前检查范围内暂未解析到 LEF Macro 或 Liberty Cell 明细。</div>';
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
    if (typeof data.body_html === 'string') {
      body.innerHTML = data.body_html;
    }
  }

  function _loadMacroCard(card) {
    if (!card || card.dataset.macroLoaded === '1' || card.dataset.macroLoading === '1') return;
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
      + '&kind=' + encodeURIComponent(kind)
      + '&include_html=1';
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
