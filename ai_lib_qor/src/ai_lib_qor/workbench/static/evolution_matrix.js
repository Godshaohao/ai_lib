/* Cross-Revision Evolution Matrix Renderer (Inline Expandable Diff + Change Summary Strip) */
(function initEvolutionMatrix() {
  var root = document.getElementById('inline-evolution-matrix');
  var dataEl = document.getElementById('evo-matrix-data');
  var host = document.getElementById('evo-matrix-host');
  if (!root || !dataEl || !host) return;
  var payload = null;
  try { payload = JSON.parse(dataEl.textContent || '{}'); } catch (e) { return; }
  if (!payload || !payload.dims) return;

  var dimSeg = document.getElementById('evo-dim-seg');
  var chgSeg = document.getElementById('evo-change-seg');
  var searchInp = document.getElementById('evo-search-input');
  var countEl = document.getElementById('evo-count-label');
  var summaryStrip = document.getElementById('evo-summary-strip');

  // Auto-prefer first dimension with actual changes if default_dim has 0 changes
  var activeDim = payload.default_dim || 'lef_macros';
  if (payload.dims[activeDim] && !payload.dims[activeDim].chg) {
    ['lef_macros', 'liberty_cells', 'pvt_corners'].some(function(k) {
      if (payload.dims[k] && payload.dims[k].chg > 0) { activeDim = k; return true; }
      return false;
    });
  }
  var userToggledFilter = false;
  var filterMode = (payload.dims[activeDim] && payload.dims[activeDim].defChg) ? 'changed' : 'all';
  var openDiffKey = null; // "ridx:cidx"

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }
  function badgeCls(b) {
    if (b === '已移除' || b === '缺失' || b === '配对退化' || b.charAt(0) === '-') return 'is-danger';
    if (b === '新增' || b === '重新出现' || b === '恢复' || b === '配对补齐' || b.charAt(0) === '+') return 'is-ok';
    return 'is-warn';
  }
  function statusCls(st) {
    if (st === 'ADDED') return 'evo-cell-added';
    if (st === 'CHANGED') return 'evo-cell-changed';
    if (st === 'REMOVED') return 'evo-cell-removed';
    if (st === 'UNCHECKED') return 'evo-cell-unchecked';
    return 'evo-cell-quiet';
  }

  function syncControls() {
    if (dimSeg) {
      dimSeg.querySelectorAll('button[data-evo-dim]').forEach(function(b) {
        var on = b.getAttribute('data-evo-dim') === activeDim;
        b.classList.toggle('active', on);
        b.setAttribute('aria-selected', on ? 'true' : 'false');
      });
    }
    if (chgSeg) {
      chgSeg.querySelectorAll('button[data-evo-filter]').forEach(function(b) {
        var on = b.getAttribute('data-evo-filter') === filterMode;
        b.classList.toggle('active', on);
        b.setAttribute('aria-pressed', on ? 'true' : 'false');
      });
    }
  }

  function renderSummaryStrip(dim) {
    if (!summaryStrip) return;
    if (!dim || !dim.rows || !dim.rows.length) {
      summaryStrip.hidden = true;
      return;
    }
    var badgeCounts = {};
    var order = [];
    dim.rows.forEach(function(r) {
      (r[3] || []).forEach(function(b) {
        if (!badgeCounts[b]) { badgeCounts[b] = 0; order.push(b); }
        badgeCounts[b]++;
      });
    });
    if (!order.length) {
      var hasUnchk = dim.rows.some(function(r) {
        return (r[4] || []).some(function(c) { return c[0] === 'UNCHECKED'; });
      });
      summaryStrip.hidden = false;
      summaryStrip.innerHTML = hasUnchk
        ? '<span class="muted text-xs">已检版本间暂未发现对象变化；部分历史版本标记为「○ 未检查」，可在检查控制台使用「增量补检」补齐多版对比。</span>'
        : '<span class="state-ok-quiet"><span class="dot" aria-hidden="true"></span>全部 ' + dim.tot + ' 项跨版保持一致，无增删或属性变化。</span>';
      return;
    }
    var html = ['<span class="muted text-xs">本维度跨版变动：</span>'];
    order.forEach(function(b) {
      html.push('<button type="button" class="evo-sum-pill ', badgeCls(b), '" data-evo-q="', esc(b), '" title="点击按「', esc(b), '」筛选">',
        esc(b), ' <span class="num">', badgeCounts[b], '</span></button>');
    });
    html.push('<span class="muted text-xs evo-sum-hint">点击任意高亮格可在行下展开明细</span>');
    summaryStrip.hidden = false;
    summaryStrip.innerHTML = html.join('');
  }

  function renderActive() {
    syncControls();
    var dim = payload.dims[activeDim];
    var revs = payload.revs || [];
    renderSummaryStrip(dim);
    if (!dim || !dim.rows || !dim.rows.length) {
      host.innerHTML = '<div class="empty-state"><p class="empty-state-title">当前维度暂无已保存的 ' + esc(dim ? dim.label : '') + ' 事实</p><p class="empty-state-desc">' + (dim && !dim.hasChk ? '执行至少一次有效版本质量检查后，将自动汇总该维度的跨版本演进矩阵。' : '已检查的有效版本中暂未解析到该类对象（可能不包含对应视图或已配置跳过解析）。') + '</p></div>';
      if (countEl) countEl.textContent = '0 项';
      return;
    }
    var q = searchInp ? (searchInp.value || '').trim().toLowerCase() : '';
    var filtered = [];
    for (var i = 0; i < dim.rows.length; i++) {
      var r = dim.rows[i];
      if (filterMode === 'changed' && !r[2]) continue;
      if (q) {
        var hay = (r[0] + ' ' + r[1] + ' ' + (r[3] || []).join(' ')).toLowerCase();
        if (hay.indexOf(q) === -1) continue;
      }
      filtered.push({idx: i, row: r});
    }
    if (countEl) countEl.textContent = '显示 ' + filtered.length + ' / ' + dim.rows.length + ' 项';

    if (!filtered.length) {
      host.innerHTML = '<div class="empty-state"><p class="empty-state-title">当前筛选条件下无匹配项</p><p class="empty-state-desc">可切换至「全部」或清空搜索关键字。</p></div>';
      return;
    }

    var totalCols = 1 + revs.length;
    var h = ['<div class="table-wrap evo-table-wrap"><table class="evo-matrix-table"><thead><tr><th scope="col" class="evo-sticky-col">', esc(dim.label), '</th>'];
    revs.forEach(function(col) {
      h.push('<th scope="col" class="evo-rev-col"><div><strong translate="no">', esc(col.s), '</strong>',
        col.a ? '<span class="state-ok-quiet ml-xs"><span class="dot" aria-hidden="true"></span>已签核</span>' : '',
        '</div><span class="sub-text mono" translate="no">', esc(col.r), '</span></th>');
    });
    h.push('</tr></thead><tbody>');

    filtered.forEach(function(item) {
      var r = item.row;
      var activeCellForRow = null;
      h.push('<tr class="evo-row', r[2] ? ' is-changed' : '', '"><th scope="row" class="evo-sticky-col"><div class="evo-obj-name mono" translate="no">', esc(r[0]), '</div>');
      if (r[1]) h.push('<div class="evo-obj-sub mono" title="', esc(r[1]), '" translate="no">', esc(r[1]), '</div>');
      if (r[3] && r[3].length) {
        h.push('<div class="evo-row-badges">');
        r[3].slice(0, 3).forEach(function(b) { h.push('<span class="evo-micro-badge ', badgeCls(b), '">', esc(b), '</span>'); });
        h.push('</div>');
      }
      h.push('</th>');
      var cells = r[4] || [];
      for (var ci = 0; ci < cells.length; ci++) {
        var c = cells[ci];
        var hasDet = c[4] && c[4].length > 0;
        var cellKey = item.idx + ':' + ci;
        var isOpen = hasDet && openDiffKey === cellKey;
        if (isOpen) activeCellForRow = {ci: ci, cell: c, col: revs[ci]};
        var primHtml = (c[0] === 'UNCHECKED')
          ? '<span class="dot-hollow" aria-hidden="true"></span>' + esc(c[1])
          : esc(c[1]);
        h.push('<td class="evo-cell ', statusCls(c[0]), hasDet ? ' is-clickable' : '', isOpen ? ' is-active-cell' : '', '"',
          hasDet ? (' tabindex="0" role="button" aria-expanded="' + (isOpen ? 'true' : 'false') + '" data-ridx="' + item.idx + '" data-cidx="' + ci + '" title="点击在行下展开/收起明细"') : '',
          '><div class="evo-cell-primary num" translate="no">', primHtml, '</div>');
        if (c[2]) h.push('<div class="evo-cell-sec num" translate="no">', esc(c[2]), '</div>');
        if (c[3] && c[3].length) {
          h.push('<div class="evo-cell-badges">');
          c[3].slice(0, 2).forEach(function(b) { h.push('<span class="evo-micro-badge ', badgeCls(b), '">', esc(b), '</span>'); });
          h.push('</div>');
        }
        h.push('</td>');
      }
      h.push('</tr>');

      // Inline expandable diff drawer right underneath the clicked row (zero eye-jump!)
      if (activeCellForRow) {
        var ac = activeCellForRow;
        h.push('<tr class="evo-diff-row"><td colspan="', totalCols, '"><div class="evo-diff-panel">');
        h.push('<div class="evo-detail-head"><div class="toolbar-group"><strong class="mono" translate="no">', esc(r[0]), '</strong><span class="chip num" translate="no">', esc(ac.col.r + ' · ' + ac.col.s), '</span></div><div class="toolbar-group">');
        if (ac.col.u) h.push('<a class="btn ghost btn-xs" href="', esc(ac.col.u), '">打开该版检查报告 →</a>');
        h.push('<button type="button" class="ghost btn-xs" data-evo-close-inline="1" aria-label="收起明细">收起 ✕</button></div></div>');
        h.push('<ul class="evo-detail-lines">');
        ac.cell[4].forEach(function(line) { h.push('<li>', esc(line), '</li>'); });
        h.push('</ul></div></td></tr>');
      }
    });
    h.push('</tbody></table></div>');
    if (dim.trunc > 0) {
      h.push('<div class="evo-foot-note muted text-xs">已优先展示全部 ', dim.chg, ' 项跨版有变化条目及前 ', dim.disp, ' 项（尚有 ', dim.trunc, ' 项未变化条目未展开；可导出演进时间线 Excel 查看）。</div>');
    }
    host.innerHTML = h.join('');
  }

  function toggleInlineDetail(td) {
    var ridx = td.getAttribute('data-ridx');
    var cidx = td.getAttribute('data-cidx');
    if (ridx == null || cidx == null) return;
    var key = ridx + ':' + cidx;
    openDiffKey = (openDiffKey === key) ? null : key;
    renderActive();
  }

  if (dimSeg) {
    dimSeg.querySelectorAll('button[data-evo-dim]').forEach(function(btn) {
      btn.addEventListener('click', function() {
        activeDim = btn.getAttribute('data-evo-dim') || activeDim;
        openDiffKey = null;
        if (!userToggledFilter) {
          filterMode = (payload.dims[activeDim] && payload.dims[activeDim].defChg) ? 'changed' : 'all';
        }
        renderActive();
      });
    });
  }
  if (chgSeg) {
    chgSeg.querySelectorAll('button[data-evo-filter]').forEach(function(btn) {
      btn.addEventListener('click', function() {
        userToggledFilter = true;
        filterMode = btn.getAttribute('data-evo-filter') || 'all';
        openDiffKey = null;
        renderActive();
      });
    });
  }
  if (summaryStrip) {
    summaryStrip.addEventListener('click', function(ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest('button[data-evo-q]') : null;
      if (!btn || !searchInp) return;
      var q = btn.getAttribute('data-evo-q') || '';
      searchInp.value = (searchInp.value === q) ? '' : q;
      openDiffKey = null;
      renderActive();
    });
  }
  if (searchInp) {
    searchInp.addEventListener('input', function() { openDiffKey = null; renderActive(); });
  }
  host.addEventListener('click', function(ev) {
    if (ev.target && ev.target.closest && ev.target.closest('[data-evo-close-inline]')) {
      openDiffKey = null;
      renderActive();
      return;
    }
    var td = ev.target && ev.target.closest ? ev.target.closest('td.evo-cell.is-clickable') : null;
    if (td) toggleInlineDetail(td);
  });
  host.addEventListener('keydown', function(ev) {
    if (ev.key === 'Escape' && openDiffKey) {
      openDiffKey = null;
      renderActive();
      return;
    }
    if (ev.key === 'Enter' || ev.key === ' ') {
      var td = ev.target && ev.target.closest ? ev.target.closest('td.evo-cell.is-clickable') : null;
      if (td) { ev.preventDefault(); toggleInlineDetail(td); }
    }
  });

  renderActive();
})();
