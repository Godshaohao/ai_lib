/* Check Console, Rule Widget, Liberty Preview & Interactive EDA Script File Picker */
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
    setTimeout(window.initCheckWidgets, 0);
  }
})();

