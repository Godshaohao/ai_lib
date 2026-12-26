/* Interactive Draft-First Sequence & Business-IP Track Organizer (Inline + Drag & Drop + Batch + Row Context Menu) */
(function initSequenceOrganizer() {
  var dataEl = document.getElementById('organizer-initial-data');
  var boardEl = document.getElementById('org-board');
  if (!dataEl || !boardEl) return;

  var initial = null;
  try { initial = JSON.parse(dataEl.textContent || '{}'); } catch (e) { return; }
  if (!initial || !initial.mode) return;

  var savedIpList = Array.isArray(initial.ip_list) ? initial.ip_list.slice() : [];
  var ipList = savedIpList.slice();
  function isMultiMode() { return ipList.length > 0; }
  var viewMode = 'timeline'; // 'timeline' (default unified timeline with multi-IP pills) | 'tracks' (per-IP grouped)
  var trackStatuses = initial.track_statuses || {};

  // Master metadata maps: per-(group, version) preserves per-track status for mixed deliveries
  var metaByVer = {};
  var metaByGroupVer = {};
  function _gvKey(g, v) { return String(g || '') + '\0' + String(v || ''); }
  function _registerItems(groupKey, list) {
    (list || []).forEach(function(item) {
      if (item && item.version) {
        if (!metaByVer[item.version]) metaByVer[item.version] = item;
        metaByGroupVer[_gvKey(groupKey, item.version)] = item;
      }
    });
  }
  function _itemMeta(groupKey, ver) {
    return metaByGroupVer[_gvKey(groupKey, ver)] || metaByVer[ver] || {version: ver, file_count: 0, view_counts: {}};
  }
  if (initial.mode === 'multi_track') {
    Object.keys(initial.tracks || {}).forEach(function(ip) { _registerItems(ip, initial.tracks[ip]); });
    _registerItems('__review__', initial.needs_review);
    _registerItems('__excluded__', initial.excluded);
  } else {
    _registerItems('__active__', initial.order);
    _registerItems('__excluded__', initial.excluded);
  }
  (initial.timeline_items || []).forEach(function(item) {
    if (!item || !item.version) return;
    var base = metaByVer[item.version] || {version: item.version, file_count: 0, view_counts: {}};
    var merged = Object.assign({}, base, item);
    metaByGroupVer[_gvKey('__timeline__', item.version)] = merged;
    if (!metaByVer[item.version]) metaByVer[item.version] = merged;
  });

  function _cloneSavedTimelineOrder() {
    var exclSet = {};
    (initial.excluded || []).forEach(function(x) { if (x && x.version) exclSet[x.version] = true; });
    if (Array.isArray(initial.timeline_items) && initial.timeline_items.length > 0) {
      return initial.timeline_items
        .map(function(x) { return x.version; })
        .filter(function(v) { return v && !exclSet[v]; });
    }
    if (initial.mode !== 'multi_track') {
      return (initial.order || []).map(function(x) { return x.version; });
    }
    var seen = {};
    var seq = [];
    savedIpList.forEach(function(ip) {
      ((initial.tracks || {})[ip] || []).forEach(function(x) {
        if (x && x.version && !seen[x.version] && !exclSet[x.version]) {
          seen[x.version] = true;
          seq.push(x.version);
        }
      });
    });
    (initial.needs_review || []).forEach(function(x) {
      if (x && x.version && !seen[x.version] && !exclSet[x.version]) {
        seen[x.version] = true;
        seq.push(x.version);
      }
    });
    return seq;
  }

  function _cloneSavedGroups() {
    var g = {};
    var tl = _cloneSavedTimelineOrder();
    g.__active__ = tl.slice();
    g.__excluded__ = (initial.excluded || []).map(function(x) { return x.version; });
    if (savedIpList.length > 0) {
      g.__review__ = (initial.needs_review || []).map(function(x) { return x.version; });
      savedIpList.forEach(function(ip) {
        g[ip] = ((initial.tracks || {})[ip] || []).map(function(x) { return x.version; });
      });
    } else {
      g.__review__ = [];
    }
    return g;
  }

  var savedTimelineOrder = _cloneSavedTimelineOrder();
  var draftTimelineOrder = savedTimelineOrder.slice();
  var savedGroups = _cloneSavedGroups();
  var draftGroups = _cloneSavedGroups();
  var selectedSet = {};
  var searchQuery = '';
  var scopeFilter = 'all'; // 'all' | '__review__' | '__mixed__' | '__excluded__' | '__active__' | '__undated__' | <ip>
  var viewFilter = '';     // '' or View name like 'LEF', 'LIBERTY'
  var dragState = null; // {ver, fromGroup}
  var ctxTarget = null; // {ver, group}

  var ipChipListEl = document.getElementById('org-ip-chip-list');
  var newIpInputEl = document.getElementById('org-new-ip-input');
  var addIpBtnEl = document.getElementById('org-add-ip-btn');
  var viewModeWrapEl = document.getElementById('org-view-mode-wrap');
  var viewModeSegEl = document.getElementById('org-view-mode-seg');
  var toastEl = document.getElementById('org-inline-toast');
  var scopeSegEl = document.getElementById('org-scope-seg');
  var viewChipsEl = document.getElementById('org-view-chips');
  var filterCountEl = document.getElementById('org-filter-count');
  var filterResetBtn = document.getElementById('org-filter-reset');
  var batchBar = document.getElementById('org-batch-bar');
  var batchCountEl = document.getElementById('org-batch-count');
  var batchTargetSel = document.getElementById('org-batch-target');
  var draftBar = document.getElementById('org-draft-bar');
  var draftSummaryEl = document.getElementById('org-draft-summary');
  var draftImpactEl = document.getElementById('org-draft-impact');
  var rebuildWrapEl = document.getElementById('org-rebuild-wrap');
  var rebuildCheckEl = document.getElementById('org-rebuild-checkbox');
  var rebuildLabelEl = document.getElementById('org-rebuild-label');
  var applyBtn = document.getElementById('org-apply-btn');
  var ctxMenu = document.getElementById('org-context-menu');

  var toastTimer = null;
  function showToast(msg, tone) {
    if (!toastEl) return;
    toastEl.textContent = msg;
    toastEl.className = 'org-toast ' + (tone === 'bad' ? 'org-toast-bad' : (tone === 'ok' ? 'org-toast-ok' : 'org-toast-warn'));
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function() { toastEl.hidden = true; }, 4800);
  }

  function _csrf() {
    if (window.AiLib && window.AiLib.csrfToken) return window.AiLib.csrfToken();
    var m = document.querySelector('meta[name="csrf-token"]');
    return m ? m.getAttribute('content') : '';
  }

  function _esc(s) {
    if (window.AiLib && window.AiLib.escHtml) return window.AiLib.escHtml(s);
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function _validateSingleTrackOrder(orderList) {
    var lastDay = null, lastVer = null;
    for (var i = 0; i < orderList.length; i++) {
      var v = orderList[i];
      var vd = (metaByVer[v] || {}).version_date;
      if (vd) {
        if (lastDay && vd < lastDay) {
          return '目录日期优先规则不允许跨日期倒排：' + v + ' (' + vd + ') 不能排在 ' + lastVer + ' (' + lastDay + ') 之后；如需停用请标记排除。';
        }
        lastDay = vd;
        lastVer = v;
      }
    }
    return null;
  }

  function _assignedIpsOf(ver) {
    return ipList.filter(function(ip) {
      return (draftGroups[ip] || []).indexOf(ver) !== -1;
    });
  }

  function _syncTracksToTimelineOrder() {
    var rank = {};
    draftTimelineOrder.forEach(function(v, i) { rank[v] = i; });
    draftGroups.__active__ = draftTimelineOrder.slice();
    ipList.forEach(function(ip) {
      var list = (draftGroups[ip] || []).filter(function(v) { return rank[v] !== undefined; });
      list.sort(function(a, b) { return rank[a] - rank[b]; });
      draftGroups[ip] = list;
    });
    if (isMultiMode()) {
      draftGroups.__review__ = draftTimelineOrder.filter(function(v) {
        return _assignedIpsOf(v).length === 0;
      });
    } else {
      draftGroups.__review__ = [];
    }
  }

  function _toggleVersionIp(ver, ip) {
    if (!draftGroups[ip]) draftGroups[ip] = [];
    var idx = draftGroups[ip].indexOf(ver);
    if (idx !== -1) {
      draftGroups[ip] = draftGroups[ip].filter(function(x) { return x !== ver; });
    } else {
      draftGroups[ip] = draftGroups[ip].concat([ver]);
    }
    _syncTracksToTimelineOrder();
    return true;
  }

  function _assignAllActiveToIp(ip) {
    if (!draftGroups[ip]) draftGroups[ip] = [];
    draftGroups[ip] = draftTimelineOrder.slice();
    _syncTracksToTimelineOrder();
    showToast('已将当前全部 ' + draftTimelineOrder.length + ' 个有效交付暂存归入业务 IP「' + ip + '」。', 'ok');
    render();
  }

  function _addBusinessIp(rawName) {
    var name = String(rawName || '').trim();
    if (!name) {
      showToast('请输入业务 IP 名称（例如 PCIE_PHY、DDR_PHY）。', 'warn');
      return false;
    }
    if (!/^[A-Za-z0-9._-]+$/.test(name) || name.indexOf('__') !== -1 || name === '.' || name === '..') {
      showToast('业务 IP 名称仅允许字母、数字、点、连字符和单下划线，且不能包含双下划线。', 'bad');
      return false;
    }
    var low = name.toLowerCase();
    if (ipList.some(function(x) { return x.toLowerCase() === low; })) {
      showToast('业务 IP「' + name + '」已存在。', 'warn');
      return false;
    }
    ipList.push(name);
    draftGroups[name] = [];
    _syncTracksToTimelineOrder();
    if (newIpInputEl) newIpInputEl.value = '';
    showToast('已添加业务 IP「' + name + '」（草稿）：请在下方交付行勾选对应标签，保存后生效。', 'ok');
    render();
    return true;
  }

  function _removeBusinessIp(ip) {
    var st = trackStatuses[ip];
    if (st && st.is_accepted) {
      showToast('业务 IP「' + ip + '」已有人工签核版本 ' + st.accepted_revision + '，受保护禁止移除。', 'bad');
      return false;
    }
    ipList = ipList.filter(function(x) { return x !== ip; });
    delete draftGroups[ip];
    if (scopeFilter === ip) scopeFilter = 'all';
    if (!isMultiMode()) viewMode = 'timeline';
    _syncTracksToTimelineOrder();
    showToast('已从草稿移除业务 IP「' + ip + '」。', 'ok');
    render();
    return true;
  }

  function _findAllGroups(ver) {
    var out = [];
    Object.keys(draftGroups).forEach(function(k) {
      if (k === '__active__' && isMultiMode()) return;
      if ((draftGroups[k] || []).indexOf(ver) !== -1) out.push(k);
    });
    return out;
  }

  function _findGroup(ver) {
    var all = _findAllGroups(ver);
    return all.length ? all[0] : null;
  }

  function _moveVersion(ver, fromGroup, toGroup, targetIndex) {
    // Timeline unified reordering / exclude / restore
    if (fromGroup === '__timeline__' && toGroup === '__timeline__') {
      var nextTl = draftTimelineOrder.filter(function(x) { return x !== ver; });
      var tlIdx = (typeof targetIndex === 'number' && targetIndex >= 0 && targetIndex <= nextTl.length) ? targetIndex : nextTl.length;
      nextTl.splice(tlIdx, 0, ver);
      var errTl = _validateSingleTrackOrder(nextTl);
      if (errTl) {
        showToast(errTl, 'bad');
        return false;
      }
      draftTimelineOrder = nextTl;
      _syncTracksToTimelineOrder();
      return true;
    }
    if (toGroup === '__timeline__' && fromGroup === '__excluded__') {
      var nextRestored = draftTimelineOrder.filter(function(x) { return x !== ver; });
      var rPos = (typeof targetIndex === 'number' && targetIndex >= 0 && targetIndex <= nextRestored.length) ? targetIndex : nextRestored.length;
      nextRestored.splice(rPos, 0, ver);
      var errRes = _validateSingleTrackOrder(nextRestored);
      if (errRes) {
        // Fallback: insert at chronological position if appending violates date order
        var vd = (metaByVer[ver] || {}).version_date || '';
        var insertPos = nextRestored.length;
        if (vd) {
          for (var ri = 0; ri < nextRestored.length; ri++) {
            var rvd = (metaByVer[nextRestored[ri]] || {}).version_date || '';
            if (rvd && rvd > vd) { insertPos = ri; break; }
          }
        }
        nextRestored = draftTimelineOrder.filter(function(x) { return x !== ver; });
        nextRestored.splice(insertPos, 0, ver);
      }
      draftGroups.__excluded__ = (draftGroups.__excluded__ || []).filter(function(x) { return x !== ver; });
      draftTimelineOrder = nextRestored;
      _syncTracksToTimelineOrder();
      return true;
    }

    var srcGroup = (fromGroup && fromGroup !== '__timeline__' && draftGroups[fromGroup] && draftGroups[fromGroup].indexOf(ver) !== -1)
      ? fromGroup
      : _findGroup(ver);
    if (toGroup === '__excluded__') {
      draftTimelineOrder = draftTimelineOrder.filter(function(x) { return x !== ver; });
      Object.keys(draftGroups).forEach(function(k) {
        if (k !== '__excluded__') {
          draftGroups[k] = (draftGroups[k] || []).filter(function(x) { return x !== ver; });
        }
      });
      var nextExcl = (draftGroups.__excluded__ || []).filter(function(x) { return x !== ver; });
      var exIdx = (typeof targetIndex === 'number' && targetIndex >= 0 && targetIndex <= nextExcl.length) ? targetIndex : nextExcl.length;
      nextExcl.splice(exIdx, 0, ver);
      draftGroups.__excluded__ = nextExcl;
      return true;
    }

    if (!srcGroup || !draftGroups[toGroup]) return false;

    // 1. Reorder within the exact same group (never touches other tracks of a mixed delivery)
    if (srcGroup === toGroup) {
      var nextSame = draftGroups[srcGroup].filter(function(x) { return x !== ver; });
      var sameIdx = (typeof targetIndex === 'number' && targetIndex >= 0 && targetIndex <= nextSame.length) ? targetIndex : nextSame.length;
      nextSame.splice(sameIdx, 0, ver);
      if (!isMultiMode() && toGroup === '__active__') {
        var errSame = _validateSingleTrackOrder(nextSame);
        if (errSame) {
          showToast(errSame, 'bad');
          return false;
        }
        draftTimelineOrder = nextSame.slice();
      }
      draftGroups[srcGroup] = nextSame;
      return true;
    }

    // 3. Moving a mixed delivery into a target track that already contains it: reject cleanly
    if (toGroup !== '__review__' && (draftGroups[toGroup] || []).indexOf(ver) !== -1) {
      showToast('交付 ' + ver + ' 已存在于轨道「' + _groupTitle(toGroup) + '」；如需调序请在该轨道或总时间轴内拖动或使用 ↑/↓。', 'warn');
      return false;
    }

    var nextFrom = draftGroups[srcGroup].filter(function(x) { return x !== ver; });

    // 4. Moving to __review__: if this mixed version still remains on other tracks, only remove from srcGroup
    if (toGroup === '__review__') {
      draftGroups[srcGroup] = nextFrom;
      if (srcGroup === '__excluded__' && draftTimelineOrder.indexOf(ver) === -1) {
        draftTimelineOrder.push(ver);
      }
      var remainingTracks = ipList.filter(function(ip) { return (draftGroups[ip] || []).indexOf(ver) !== -1; });
      if (remainingTracks.length === 0 && (draftGroups.__review__ || []).indexOf(ver) === -1) {
        var nextRev = (draftGroups.__review__ || []).slice();
        var rIdx = (typeof targetIndex === 'number' && targetIndex >= 0 && targetIndex <= nextRev.length) ? targetIndex : nextRev.length;
        nextRev.splice(rIdx, 0, ver);
        draftGroups.__review__ = nextRev;
      } else if (remainingTracks.length > 0) {
        showToast('已从轨道「' + _groupTitle(srcGroup) + '」移出 ' + ver + '（仍保留在：' + remainingTracks.join(' / ') + '）。', 'ok');
      }
      return true;
    }

    // 5. Standard move between two distinct groups
    var nextTo = draftGroups[toGroup].slice();
    var idx = (typeof targetIndex === 'number' && targetIndex >= 0 && targetIndex <= nextTo.length) ? targetIndex : nextTo.length;
    nextTo.splice(idx, 0, ver);

    if (!isMultiMode() && toGroup === '__active__') {
      var err = _validateSingleTrackOrder(nextTo);
      if (err) {
        showToast(err, 'bad');
        return false;
      }
      draftTimelineOrder = nextTo.slice();
    } else if (srcGroup === '__excluded__' && draftTimelineOrder.indexOf(ver) === -1) {
      draftTimelineOrder.push(ver);
    }

    draftGroups[srcGroup] = nextFrom;
    draftGroups[toGroup] = nextTo;
    return true;
  }

  function _stepVersion(ver, groupKey, delta) {
    if (groupKey === '__timeline__') {
      var ti = draftTimelineOrder.indexOf(ver);
      if (ti === -1) return;
      var tNext = ti + delta;
      if (tNext < 0 || tNext >= draftTimelineOrder.length) return;
      if (_moveVersion(ver, '__timeline__', '__timeline__', tNext)) render();
      return;
    }
    var g = groupKey || _findGroup(ver);
    if (!g || !draftGroups[g]) return;
    var arr = draftGroups[g];
    var idx = arr.indexOf(ver);
    if (idx === -1) return;
    var nextIdx = idx + delta;
    if (nextIdx < 0 || nextIdx >= arr.length) return;
    if (_moveVersion(ver, g, g, nextIdx)) {
      render();
    }
  }

  function _computeDiffAndImpact() {
    var addedNonExcl = 0;
    var removedNonExcl = 0;
    var excludedChanges = 0;
    var reorderedGroups = [];
    var touchedEvolved = [];
    var rebuildable = [];
    var protectedTracks = [];

    var ipListChanged = (savedIpList.length !== ipList.length) || savedIpList.some(function(v, i) { return v !== ipList[i]; });
    var timelineChanged = (savedTimelineOrder.length !== draftTimelineOrder.length) ||
      savedTimelineOrder.some(function(v, i) { return v !== draftTimelineOrder[i]; });

    var allGroupKeys = {};
    Object.keys(savedGroups).forEach(function(k) { allGroupKeys[k] = true; });
    Object.keys(draftGroups).forEach(function(k) { allGroupKeys[k] = true; });
    Object.keys(allGroupKeys).forEach(function(g) {
      if (g === '__active__' && isMultiMode()) return;
      var oldArr = savedGroups[g] || [];
      var newArr = draftGroups[g] || [];
      var oldSet = {};
      var newSet = {};
      oldArr.forEach(function(v) { oldSet[v] = true; });
      newArr.forEach(function(v) { newSet[v] = true; });
      var added = newArr.filter(function(v) { return !oldSet[v]; }).length;
      var removed = oldArr.filter(function(v) { return !newSet[v]; }).length;
      if (g === '__excluded__') {
        excludedChanges += added + removed;
      } else {
        addedNonExcl += added;
        removedNonExcl += removed;
      }
    });
    var assignedChanges = Math.max(addedNonExcl, removedNonExcl);

    var checkKeys = isMultiMode() ? ipList : ['__active__'];
    checkKeys.forEach(function(key) {
      var oldArr = savedGroups[key] || [];
      var newArr = draftGroups[key] || [];
      var same = (oldArr.length === newArr.length) && oldArr.every(function(v, i) { return v === newArr[i]; });
      if (!same) {
        var newSet = {};
        newArr.forEach(function(v) { newSet[v] = true; });
        var oldCommon = oldArr.filter(function(v) { return newSet[v]; });
        var oldSet = {};
        oldArr.forEach(function(v) { oldSet[v] = true; });
        var newCommon = newArr.filter(function(v) { return oldSet[v]; });
        if (oldCommon.length > 1 && oldCommon.some(function(v, i) { return v !== newCommon[i]; })) {
          reorderedGroups.push(key);
        }
      }
      var stKey = isMultiMode() ? key : '__single__';
      var st = trackStatuses[stKey];
      if (!st || !st.has_history) return;
      var evolvedSet = {};
      (st.processed_versions || []).forEach(function(v) { evolvedSet[v] = true; });
      var oldEv = oldArr.filter(function(v) { return evolvedSet[v]; });
      var newEv = newArr.filter(function(v) { return evolvedSet[v]; });
      var historyChanged = (oldEv.length !== newEv.length) || oldEv.some(function(v, i) { return v !== newEv[i]; });
      if (!historyChanged && oldEv.length > 0) {
        var lastIdx = -1;
        oldEv.forEach(function(v) {
          var pos = newArr.indexOf(v);
          if (pos > lastIdx) lastIdx = pos;
        });
        for (var p = 0; p < lastIdx; p++) {
          if (!evolvedSet[newArr[p]]) { historyChanged = true; break; }
        }
      }
      if (historyChanged) {
        touchedEvolved.push(stKey);
        if (st.is_accepted) protectedTracks.push({key: stKey, label: isMultiMode() ? key : initial.library, rev: st.accepted_revision});
        else rebuildable.push({key: stKey, label: isMultiMode() ? key : initial.library});
      }
    });

    var hasAnyChange = ipListChanged || timelineChanged || assignedChanges > 0 || excludedChanges > 0 || reorderedGroups.length > 0;
    if (!hasAnyChange) {
      hasAnyChange = Object.keys(allGroupKeys).some(function(k) {
        if (k === '__active__' && isMultiMode()) return false;
        var a = savedGroups[k] || [], b = draftGroups[k] || [];
        return a.length !== b.length || a.some(function(v, i) { return v !== b[i]; });
      });
    }
    return {
      hasAnyChange: hasAnyChange,
      ipListChanged: ipListChanged,
      timelineChanged: timelineChanged,
      assignedChanges: assignedChanges,
      excludedChanges: excludedChanges,
      reorderedCount: reorderedGroups.length + (timelineChanged && reorderedGroups.length === 0 ? 1 : 0),
      touchedEvolved: touchedEvolved,
      rebuildable: rebuildable,
      protectedTracks: protectedTracks
    };
  }

  function _groupTitle(gKey) {
    if (gKey === '__timeline__') return isMultiMode() ? '总交付时间轴（按演进先后 · 每行可多选业务 IP）' : '总交付时间轴（按演进先后排列）';
    if (gKey === '__review__') return '待复核队列（冲突 / 未归类）';
    if (gKey === '__active__') return '正常纳入版本（按演进先后排列）';
    if (gKey === '__excluded__') return '已排除版本（不参与演进）';
    return gKey;
  }

  function _targetOptions() {
    var opts = [];
    if (isMultiMode()) {
      ipList.forEach(function(ip) { opts.push({value: ip, label: '归入 IP: ' + ip}); });
      opts.push({value: '__review__', label: '清空 IP 归属（待复核）'});
      opts.push({value: '__excluded__', label: '排除此版本'});
    } else {
      opts.push({value: '__active__', label: '正常纳入'});
      opts.push({value: '__excluded__', label: '排除此版本'});
    }
    return opts;
  }

  function _indexUrl(ver, groupKey) {
    var base = '/path/index?vendor=' + encodeURIComponent(initial.vendor) +
      '&library=' + encodeURIComponent(initial.library) +
      '&delivery=' + encodeURIComponent(ver);
    if (isMultiMode() && groupKey && groupKey !== '__review__' && groupKey !== '__excluded__' && groupKey !== '__timeline__' && groupKey !== '__active__') {
      base += '&ip=' + encodeURIComponent(groupKey);
    }
    return base;
  }

  function _isMixedVer(ver) {
    if (!isMultiMode()) return false;
    var activeTracks = _assignedIpsOf(ver).length;
    if (activeTracks > 1) return true;
    var m = metaByVer[ver];
    return !!(m && Array.isArray(m.shared_tracks) && m.shared_tracks.length > 1);
  }

  function _rowMatchesFilters(ver, groupKey) {
    var m = _itemMeta(groupKey, ver);
    var ips = _assignedIpsOf(ver);
    if (scopeFilter === '__mixed__' && !_isMixedVer(ver)) return false;
    if (scopeFilter === '__undated__' && m.version_date) return false;
    if (scopeFilter === '__review__') {
      if (groupKey === '__timeline__') {
        if (ips.length > 0) return false;
      } else if (groupKey !== '__review__') {
        return false;
      }
    } else if (scopeFilter === '__excluded__') {
      if (groupKey !== '__excluded__') return false;
    } else if (scopeFilter === '__active__') {
      if (groupKey === '__excluded__') return false;
    } else if (scopeFilter !== 'all' && scopeFilter !== '__mixed__' && scopeFilter !== '__undated__') {
      if (groupKey === '__timeline__') {
        if (ips.indexOf(scopeFilter) === -1) return false;
      } else if (groupKey !== scopeFilter) {
        return false;
      }
    }
    if (viewFilter && !(m.view_counts && m.view_counts[viewFilter] > 0)) return false;
    var q = searchQuery;
    if (q) {
      var hay = (ver + ' ' + groupKey + ' ' + ips.join(' ') + ' ' + (m.version_date || '') + ' ' + Object.keys(m.view_counts || {}).join(' ') + ' ' + (m.reason || '') + ' ' + ((m.shared_tracks || []).join(' '))).toLowerCase();
      if (hay.indexOf(q) === -1) return false;
    }
    return true;
  }

  function _buildRow(ver, groupKey, idx, total) {
    var m = _itemMeta(groupKey, ver);
    var selKey = _gvKey(groupKey, ver);
    var matchesSearch = _rowMatchesFilters(ver, groupKey);
    var isTimeline = (groupKey === '__timeline__');
    var assignedIps = _assignedIpsOf(ver);

    var row = document.createElement('div');
    row.className = 'org-row' + (selectedSet[selKey] ? ' is-selected' : '');
    if (!matchesSearch) row.hidden = true;
    row.setAttribute('draggable', 'true');
    row.setAttribute('data-ver', ver);
    row.setAttribute('data-group', groupKey);

    var isChanged = false;
    if (isTimeline) {
      var savedTlIdx = savedTimelineOrder.indexOf(ver);
      if (savedTlIdx !== idx) {
        isChanged = true;
      } else if (isMultiMode()) {
        var savedIpsForVer = savedIpList.filter(function(ip) { return (savedGroups[ip] || []).indexOf(ver) !== -1; });
        if (savedIpsForVer.length !== assignedIps.length || savedIpsForVer.some(function(x, i) { return x !== assignedIps[i]; })) {
          isChanged = true;
        }
      }
    } else {
      isChanged = (savedGroups[groupKey] || []).indexOf(ver) !== idx;
    }
    if (isChanged) row.classList.add('is-dirty');

    // Drag events
    row.addEventListener('dragstart', function(e) {
      dragState = {ver: ver, fromGroup: groupKey};
      row.classList.add('is-dragging');
      try { e.dataTransfer.setData('text/plain', ver); e.dataTransfer.effectAllowed = 'move'; } catch (err) {}
    });
    row.addEventListener('dragend', function() {
      dragState = null;
      row.classList.remove('is-dragging');
      boardEl.querySelectorAll('.drop-before,.drop-after,.drop-group-over').forEach(function(el) {
        el.classList.remove('drop-before', 'drop-after', 'drop-group-over');
      });
    });
    row.addEventListener('dragover', function(e) {
      if (!dragState || (dragState.ver === ver && dragState.fromGroup === groupKey)) return;
      e.preventDefault();
      var rect = row.getBoundingClientRect();
      var before = (e.clientY - rect.top) < (rect.height / 2);
      row.classList.toggle('drop-before', before);
      row.classList.toggle('drop-after', !before);
    });
    row.addEventListener('dragleave', function() {
      row.classList.remove('drop-before', 'drop-after');
    });
    row.addEventListener('drop', function(e) {
      if (!dragState || (dragState.ver === ver && dragState.fromGroup === groupKey)) return;
      e.preventDefault();
      e.stopPropagation();
      var rect = row.getBoundingClientRect();
      var before = (e.clientY - rect.top) < (rect.height / 2);
      row.classList.remove('drop-before', 'drop-after');
      var list = isTimeline ? draftTimelineOrder : (draftGroups[groupKey] || []);
      var targetIdx = list.indexOf(ver);
      if (targetIdx < 0) return;
      var srcIdx = (dragState.fromGroup === groupKey) ? list.indexOf(dragState.ver) : -1;
      var insertAt = before ? targetIdx : targetIdx + 1;
      if (srcIdx !== -1 && srcIdx < insertAt) insertAt--;
      if (_moveVersion(dragState.ver, dragState.fromGroup, groupKey, insertAt)) {
        render();
      }
    });

    // Right-click smart context menu (only when no text selected)
    row.addEventListener('contextmenu', function(e) {
      var selText = window.getSelection ? String(window.getSelection()) : '';
      if (selText && selText.trim()) return;
      e.preventDefault();
      openContextMenu(e.clientX, e.clientY, ver, groupKey, idx, total);
    });

    // 1. Checkbox + Drag Handle + Order Index
    var lead = document.createElement('div');
    lead.className = 'org-row-lead';
    var cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.className = 'org-row-cb';
    cb.checked = !!selectedSet[selKey];
    cb.setAttribute('aria-label', '选择版本 ' + ver);
    cb.addEventListener('change', function() {
      if (cb.checked) selectedSet[selKey] = {group: groupKey, ver: ver};
      else delete selectedSet[selKey];
      row.classList.toggle('is-selected', cb.checked);
      updateBatchBar();
    });
    lead.appendChild(cb);

    var grip = document.createElement('span');
    grip.className = 'org-grip';
    grip.setAttribute('aria-hidden', 'true');
    grip.title = '按住拖动可调序或跨轨道移动';
    grip.textContent = '⋮⋮';
    lead.appendChild(grip);

    var seq = document.createElement('span');
    seq.className = 'org-seq num';
    seq.textContent = (groupKey === '__review__' || groupKey === '__excluded__') ? '—' : ('#' + (idx + 1));
    lead.appendChild(seq);
    row.appendChild(lead);

    // 2. Main Info (Version, Date/mtime, Status Tags, Multi-IP Pills)
    var main = document.createElement('div');
    main.className = 'org-row-main';

    var topLine = document.createElement('div');
    topLine.className = 'org-row-head';
    var verEl = document.createElement('strong');
    verEl.className = 'mono org-ver';
    verEl.setAttribute('translate', 'no');
    verEl.textContent = ver;
    topLine.appendChild(verEl);

    if (m.in_revisions && m.in_revisions.length > 0) {
      var revTag = document.createElement('span');
      revTag.className = 'state-ok-quiet';
      revTag.setAttribute('translate', 'no');
      var firstRev = m.in_revisions[0];
      var lastRev = m.in_revisions[m.in_revisions.length - 1];
      revTag.innerHTML = '<span class="dot" aria-hidden="true"></span>' + _esc(firstRev === lastRev ? ('已入 ' + firstRev) : ('首入 ' + firstRev));
      revTag.title = '纳入有效版本：' + m.in_revisions.join(', ');
      topLine.appendChild(revTag);
    } else if (m.is_evolved) {
      var procTag = document.createElement('span');
      procTag.className = 'tag tag-inherited tag-sm';
      procTag.textContent = '已入有效版';
      topLine.appendChild(procTag);
    } else if (groupKey === '__review__' || (isTimeline && isMultiMode() && assignedIps.length === 0)) {
      var rvTag = document.createElement('span');
      rvTag.className = 'tag tag-partial tag-sm';
      rvTag.textContent = (m.review_kind === 'CONFLICT') ? '多命中冲突' : '待勾选 IP';
      topLine.appendChild(rvTag);
    } else if (groupKey !== '__excluded__') {
      var pendTag = document.createElement('span');
      pendTag.className = 'tag tag-updated tag-sm';
      pendTag.textContent = '未纳入有效版';
      topLine.appendChild(pendTag);
    }

    if (m.is_file_split || m.is_mixed) {
      var mixTag = document.createElement('span');
      mixTag.className = 'tag tag-accent tag-sm';
      if (isTimeline && m.is_file_split) {
        mixTag.textContent = '已按文件拆分';
        mixTag.title = '该交付包存在按文件/子目录拆分到不同 IP 的明细（勾选或保留 IP 将继续保留文件拆分规则）';
      } else {
        var selCnt = (typeof m.selected_file_count === 'number') ? m.selected_file_count : (m.file_count || 0);
        mixTag.textContent = '混装 · 本轨 ' + selCnt + '/' + (m.file_count || 0) + ' 文件';
        mixTag.title = '同目录多 IP 混装交付，按文件归属拆轨（共用轨道：' + ((m.shared_tracks || []).join(' / ')) + '）';
      }
      topLine.appendChild(mixTag);
    } else if (isTimeline && isMultiMode() && assignedIps.length > 1) {
      var multiWholeTag = document.createElement('span');
      multiWholeTag.className = 'tag tag-accent tag-sm';
      multiWholeTag.textContent = '整包多 IP (' + assignedIps.length + ')';
      multiWholeTag.title = '整包同时归属多个业务 IP：' + assignedIps.join(' / ');
      topLine.appendChild(multiWholeTag);
    }

    if (isChanged) {
      var dirtyTag = document.createElement('span');
      dirtyTag.className = 'tag tag-accent tag-sm';
      dirtyTag.textContent = '待保存';
      topLine.appendChild(dirtyTag);
    }
    main.appendChild(topLine);

    // Sub-meta: date, mtime, views
    var sub = document.createElement('div');
    sub.className = 'org-row-sub num';
    var parts = [];
    parts.push(m.version_date ? ('目录日期 ' + m.version_date) : '无日期目录');
    if (m.registration_time) parts.push('登记 ' + m.registration_time.slice(0, 16).replace('T', ' '));
    else if (m.directory_mtime) parts.push('修改时间 ' + m.directory_mtime.slice(0, 10));
    var viewText = Object.keys(m.view_counts || {}).sort().map(function(k) { return k + ' ' + m.view_counts[k]; }).join(' · ');
    parts.push((m.file_count || 0) + ' 文件' + (viewText ? ' (' + viewText + ')' : ''));
    if (!isTimeline && m.is_mixed && Array.isArray(m.shared_tracks) && m.shared_tracks.length > 1) {
      parts.push('参与轨道 ' + m.shared_tracks.join(' / '));
    }
    sub.textContent = parts.join(' · ');
    main.appendChild(sub);

    // Unified timeline multi-IP checkbox pills (整包多选勾选业务 IP)
    if (isTimeline && isMultiMode()) {
      var pillsWrap = document.createElement('div');
      pillsWrap.className = 'org-ip-pills';
      pillsWrap.setAttribute('role', 'group');
      pillsWrap.setAttribute('aria-label', '选择版本 ' + ver + ' 所属业务 IP');
      ipList.forEach(function(ip) {
        var checked = assignedIps.indexOf(ip) !== -1;
        var pill = document.createElement('button');
        pill.type = 'button';
        pill.className = 'org-ip-pill' + (checked ? ' is-checked' : '');
        pill.setAttribute('aria-pressed', checked ? 'true' : 'false');
        pill.setAttribute('translate', 'no');
        pill.setAttribute('data-ip-pill', ip);
        pill.innerHTML = '<span class="org-ip-pill-box" aria-hidden="true">' + (checked ? '✓' : '') + '</span><span>' + _esc(ip) + '</span>';
        pill.title = checked ? ('点击取消归属业务 IP ' + ip) : ('点击整包归入业务 IP ' + ip);
        pill.addEventListener('click', function(ev) {
          ev.stopPropagation();
          _toggleVersionIp(ver, ip);
          render();
        });
        pillsWrap.appendChild(pill);
      });
      main.appendChild(pillsWrap);
    }

    // Conflict / unassigned quick-assign candidates (tracks mode)
    if (groupKey === '__review__' && (m.reason || (m.candidates && m.candidates.length))) {
      var rvMeta = document.createElement('div');
      rvMeta.className = 'org-review-line';
      if (m.candidates && m.candidates.length) {
        var lbl = document.createElement('span');
        lbl.className = 'muted text-xs';
        lbl.textContent = '快捷归入：';
        rvMeta.appendChild(lbl);
        m.candidates.forEach(function(candIp) {
          if (!draftGroups[candIp]) return;
          var qBtn = document.createElement('button');
          qBtn.type = 'button';
          qBtn.className = 'secondary btn-xs';
          qBtn.setAttribute('translate', 'no');
          qBtn.textContent = '→ ' + candIp;
          qBtn.addEventListener('click', function() {
            if (_moveVersion(ver, groupKey, candIp)) render();
          });
          rvMeta.appendChild(qBtn);
        });
      } else if (m.reason) {
        var rSpan = document.createElement('span');
        rSpan.className = 'muted text-xs';
        rSpan.textContent = m.reason;
        rvMeta.appendChild(rSpan);
      }
      main.appendChild(rvMeta);
    }
    row.appendChild(main);

    // 3. Explicit Inline Controls
    var actions = document.createElement('div');
    actions.className = 'org-row-actions';

    if (isTimeline) {
      var exclBtn = document.createElement('button');
      exclBtn.type = 'button';
      exclBtn.className = 'ghost btn-xs';
      exclBtn.textContent = '排除';
      exclBtn.title = '将该交付包标记为排除（不参与有效版本演进）';
      exclBtn.addEventListener('click', function() {
        if (_moveVersion(ver, '__timeline__', '__excluded__')) render();
      });
      actions.appendChild(exclBtn);
    } else if (viewMode === 'timeline' && groupKey === '__excluded__') {
      var restBtn = document.createElement('button');
      restBtn.type = 'button';
      restBtn.className = 'secondary btn-xs';
      restBtn.textContent = '恢复纳入';
      restBtn.addEventListener('click', function() {
        if (_moveVersion(ver, '__excluded__', '__timeline__')) render();
      });
      actions.appendChild(restBtn);
    } else {
      var sel = document.createElement('select');
      sel.className = 'ctrl-sm org-track-select';
      sel.setAttribute('aria-label', '调整版本 ' + ver + ' 的归属');
      var inMultiDraft = isMultiMode() && _assignedIpsOf(ver).length > 1;
      _targetOptions().forEach(function(opt) {
        var o = document.createElement('option');
        o.value = opt.value;
        o.textContent = (opt.value === '__review__' && inMultiDraft) ? '从本轨移出' : opt.label;
        if (opt.value === groupKey) o.selected = true;
        sel.appendChild(o);
      });
      sel.addEventListener('change', function() {
        if (_moveVersion(ver, groupKey, sel.value)) {
          render();
        } else {
          sel.value = groupKey;
        }
      });
      actions.appendChild(sel);
    }

    if (groupKey !== '__review__' && groupKey !== '__excluded__') {
      var upBtn = document.createElement('button');
      upBtn.type = 'button';
      upBtn.className = 'ghost btn-xs org-step-btn';
      upBtn.setAttribute('aria-label', '上移版本 ' + ver);
      upBtn.title = '上移一位';
      upBtn.textContent = '↑';
      upBtn.disabled = (idx === 0);
      upBtn.addEventListener('click', function() { _stepVersion(ver, groupKey, -1); });
      actions.appendChild(upBtn);

      var dnBtn = document.createElement('button');
      dnBtn.type = 'button';
      dnBtn.className = 'ghost btn-xs org-step-btn';
      dnBtn.setAttribute('aria-label', '下移版本 ' + ver);
      dnBtn.title = '下移一位';
      dnBtn.textContent = '↓';
      dnBtn.disabled = (idx === total - 1);
      dnBtn.addEventListener('click', function() { _stepVersion(ver, groupKey, 1); });
      actions.appendChild(dnBtn);
    }

    var inspectBtn = document.createElement('button');
    inspectBtn.type = 'button';
    inspectBtn.className = 'ghost btn-xs org-inspect-btn';
    inspectBtn.textContent = (groupKey === '__review__') ? '看证据' : ((m.is_mixed || m.is_file_split) ? '文件归属' : '文件');
    inspectBtn.title = '原地预览该版本文件清单、轨道归属与检查覆盖（不打断当前草稿）';
    inspectBtn.addEventListener('click', function() { openInspector(ver, groupKey); });
    actions.appendChild(inspectBtn);

    row.appendChild(actions);
    return row;
  }

  function _buildGroupCard(gKey) {
    var list = (gKey === '__timeline__') ? draftTimelineOrder : (draftGroups[gKey] || []);
    var card = document.createElement('div');
    card.className = 'org-group' + (gKey === '__review__' && list.length ? ' org-group-warn' : '') + (gKey === '__excluded__' ? ' org-group-muted' : '');
    card.setAttribute('data-group-card', gKey);

    // Group drop target (for dropping into empty group or appending to end)
    card.addEventListener('dragover', function(e) {
      if (!dragState) return;
      e.preventDefault();
      card.classList.add('drop-group-over');
    });
    card.addEventListener('dragleave', function(e) {
      if (!card.contains(e.relatedTarget)) card.classList.remove('drop-group-over');
    });
    card.addEventListener('drop', function(e) {
      if (!dragState) return;
      e.preventDefault();
      card.classList.remove('drop-group-over');
      if (_moveVersion(dragState.ver, dragState.fromGroup, gKey)) {
        render();
      }
    });

    var head = document.createElement('div');
    head.className = 'org-group-head';
    var left = document.createElement('div');
    left.className = 'toolbar-group';

    var h3 = document.createElement('h3');
    h3.className = 'org-group-title';
    if (gKey !== '__review__' && gKey !== '__active__' && gKey !== '__excluded__' && gKey !== '__timeline__') {
      h3.setAttribute('translate', 'no');
    }
    h3.textContent = _groupTitle(gKey);
    left.appendChild(h3);

    var cnt = document.createElement('span');
    cnt.className = 'chip num';
    cnt.textContent = list.length + ' 个交付';
    left.appendChild(cnt);

    // Runtime track status badge (Policy A visibility!)
    var stKey = (isMultiMode() && gKey !== '__review__' && gKey !== '__excluded__' && gKey !== '__timeline__' && gKey !== '__active__')
      ? gKey
      : ((!isMultiMode() && (gKey === '__active__' || gKey === '__timeline__')) ? '__single__' : null);
    if (stKey && trackStatuses[stKey]) {
      var st = trackStatuses[stKey];
      var stTag = document.createElement('span');
      if (st.is_accepted) {
        stTag.className = 'tag tag-new tag-sm';
        stTag.textContent = '已签核 ' + st.accepted_revision + ' · 受保护';
      } else if (st.has_history) {
        stTag.className = 'tag tag-updated tag-sm';
        stTag.textContent = '已建 ' + st.revision_count + ' 个有效版 · 可归档重建';
      } else {
        stTag.className = 'tag tag-inherited tag-sm';
        stTag.textContent = '未建有效版';
      }
      left.appendChild(stTag);
    }
    head.appendChild(left);

    var rightHint = document.createElement('span');
    rightHint.className = 'muted text-xs';
    rightHint.textContent = (gKey === '__review__')
      ? '拖出或快捷归入目标轨道'
      : (gKey === '__excluded__' ? '拖入此处可排除' : (gKey === '__timeline__' && isMultiMode() ? '拖拽 / ↑↓ 统一调序 · 点击标签多选 IP' : '可拖拽 / ↑↓ 调整先后顺序'));
    head.appendChild(rightHint);
    card.appendChild(head);

    var body = document.createElement('div');
    body.className = 'org-group-list';
    if (list.length === 0) {
      var empty = document.createElement('div');
      empty.className = 'org-group-empty';
      empty.textContent = (gKey === '__review__') ? '无待复核项，所有版本均已归类。' : '暂无版本（可拖拽版本行至此区域）。';
      body.appendChild(empty);
    } else {
      list.forEach(function(ver, idx) {
        body.appendChild(_buildRow(ver, gKey, idx, list.length));
      });
    }
    card.appendChild(body);
    return card;
  }

  function updateBatchBar() {
    var picked = Object.keys(selectedSet);
    if (!batchBar) return;
    if (picked.length === 0) {
      batchBar.hidden = true;
      return;
    }
    batchBar.hidden = false;
    if (batchCountEl) batchCountEl.textContent = '已选 ' + picked.length + ' 个交付';
    if (batchTargetSel) {
      var prevVal = batchTargetSel.value;
      batchTargetSel.innerHTML = '';
      _targetOptions().forEach(function(opt) {
        var o = document.createElement('option');
        o.value = opt.value;
        o.textContent = opt.label;
        if (opt.value === prevVal) o.selected = true;
        batchTargetSel.appendChild(o);
      });
    }
  }

  function updateDraftBar() {
    if (!draftBar) return;
    var diff = _computeDiffAndImpact();
    if (!diff.hasAnyChange) {
      draftBar.hidden = true;
      return;
    }
    draftBar.hidden = false;

    var parts = [];
    if (diff.assignedChanges) parts.push('归属变动 ' + diff.assignedChanges + ' 项');
    if (diff.reorderedCount) parts.push('顺序调整 ' + diff.reorderedCount + ' 组');
    if (diff.excludedChanges) parts.push('排除状态 ' + diff.excludedChanges + ' 项');
    if (!parts.length) parts.push('顺序或分组已调整');
    if (draftSummaryEl) draftSummaryEl.textContent = '待保存草稿：' + parts.join(' · ');

    if (draftImpactEl) {
      if (diff.protectedTracks.length > 0) {
        draftImpactEl.className = 'org-draft-impact impact-bad';
        draftImpactEl.textContent = '受保护提醒：' + diff.protectedTracks.map(function(x) { return x.label + ' (已签核 ' + x.rev + ')'; }).join('、') + ' 禁止归档重建；如需重算请先执行签核回退。';
      } else if (diff.rebuildable.length > 0) {
        draftImpactEl.className = 'org-draft-impact impact-warn';
        draftImpactEl.textContent = '触及已建有效版但未签核轨道：' + diff.rebuildable.map(function(x) { return x.label; }).join('、') + '。可勾选下方「无损归档旧版并重建」以按新顺序重算有效版本与文件索引。';
      } else {
        draftImpactEl.className = 'org-draft-impact impact-ok';
        draftImpactEl.textContent = '仅涉及未纳入有效版或新增归属项，保存后自动安全增量更新有效版本与文件索引。';
      }
    }

    if (rebuildWrapEl && rebuildCheckEl) {
      if (diff.rebuildable.length > 0) {
        rebuildWrapEl.hidden = false;
        if (rebuildLabelEl) {
          rebuildLabelEl.textContent = '无损归档旧版并按新顺序重建有效版与索引（旧版保留在归档目录：' + diff.rebuildable.map(function(x) { return x.label; }).join('、') + '）';
        }
      } else {
        rebuildWrapEl.hidden = true;
        rebuildCheckEl.checked = false;
      }
    }
  }

  function closeContextMenu() {
    if (ctxMenu) ctxMenu.hidden = true;
    ctxTarget = null;
  }

  function openContextMenu(x, y, ver, groupKey, idx, total) {
    if (!ctxMenu) return;
    ctxTarget = {ver: ver, group: groupKey};
    ctxMenu.innerHTML = '';

    var title = document.createElement('div');
    title.className = 'org-ctx-head mono';
    title.setAttribute('translate', 'no');
    title.textContent = ver;
    ctxMenu.appendChild(title);

    _targetOptions().forEach(function(opt) {
      if (opt.value === groupKey) return;
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'org-ctx-item';
      btn.setAttribute('role', 'menuitem');
      btn.textContent = '移动到 → ' + opt.label;
      btn.addEventListener('click', function() {
        closeContextMenu();
        if (_moveVersion(ver, groupKey, opt.value)) render();
      });
      ctxMenu.appendChild(btn);
    });

    if (groupKey !== '__review__' && groupKey !== '__excluded__') {
      var sep = document.createElement('div');
      sep.className = 'org-ctx-sep';
      ctxMenu.appendChild(sep);

      var up = document.createElement('button');
      up.type = 'button';
      up.className = 'org-ctx-item';
      up.setAttribute('role', 'menuitem');
      up.textContent = '上移一位 ↑';
      up.disabled = (idx === 0);
      up.addEventListener('click', function() { closeContextMenu(); _stepVersion(ver, groupKey, -1); });
      ctxMenu.appendChild(up);

      var dn = document.createElement('button');
      dn.type = 'button';
      dn.className = 'org-ctx-item';
      dn.setAttribute('role', 'menuitem');
      dn.textContent = '下移一位 ↓';
      dn.disabled = (idx === total - 1);
      dn.addEventListener('click', function() { closeContextMenu(); _stepVersion(ver, groupKey, 1); });
      ctxMenu.appendChild(dn);
    }

    var sep2 = document.createElement('div');
    sep2.className = 'org-ctx-sep';
    ctxMenu.appendChild(sep2);

    var prevBtn = document.createElement('button');
    prevBtn.type = 'button';
    prevBtn.className = 'org-ctx-item';
    prevBtn.setAttribute('role', 'menuitem');
    prevBtn.textContent = '原地预览文件归属与覆盖';
    prevBtn.addEventListener('click', function() { closeContextMenu(); openInspector(ver, groupKey); });
    ctxMenu.appendChild(prevBtn);

    var link = document.createElement('a');
    link.className = 'org-ctx-item';
    link.setAttribute('role', 'menuitem');
    link.href = _indexUrl(ver, groupKey);
    link.textContent = '在新页打开文件索引 →';
    ctxMenu.appendChild(link);

    ctxMenu.hidden = false;
    var vw = window.innerWidth, vh = window.innerHeight;
    var mw = ctxMenu.offsetWidth || 220, mh = ctxMenu.offsetHeight || 220;
    ctxMenu.style.left = Math.max(8, Math.min(x, vw - mw - 12)) + 'px';
    ctxMenu.style.top = Math.max(8, Math.min(y, vh - mh - 12)) + 'px';
  }

  /* In-Place Slide-Over Evidence Inspector Drawer (Zero page reload, keeps draft alive!) */
  var drawerEl = document.getElementById('org-inspector-drawer');
  var drawerBackdrop = document.getElementById('org-inspector-backdrop');
  var drawerTitle = document.getElementById('org-drawer-title');
  var drawerBody = document.getElementById('org-drawer-body');
  var drawerCloseBtn = document.getElementById('org-drawer-close');
  var activeInspectorVer = null;

  function closeInspector() {
    if (drawerEl) drawerEl.hidden = true;
    if (drawerBackdrop) drawerBackdrop.hidden = true;
    activeInspectorVer = null;
  }

  var filesCacheLoaded = false;
  var filesCacheLoading = null;
  var coverageCache = {};

  function _ensureFilesLoaded() {
    if (filesCacheLoaded) return Promise.resolve();
    if (filesCacheLoading) return filesCacheLoading;
    var url = '/api/v1/organizer?vendor=' + encodeURIComponent(initial.vendor) +
      '&library=' + encodeURIComponent(initial.library) + '&include_files=1';
    filesCacheLoading = fetch(url, {credentials: 'same-origin'})
      .then(function(r) { return r.ok ? r.json() : null; })
      .then(function(d) {
        if (!d) return;
        function _merge(groupKey, list) {
          (list || []).forEach(function(item) {
            if (!item || !item.version) return;
            [metaByVer[item.version], metaByGroupVer[_gvKey(groupKey, item.version)]].forEach(function(target) {
              if (!target) return;
              target.files_by_view = item.files_by_view || {};
              target.files_truncated = item.files_truncated || 0;
              if (item.evidence) target.evidence = item.evidence;
              if (item.trace) target.trace = item.trace;
            });
          });
        }
        if (d.mode === 'multi_track') {
          Object.keys(d.tracks || {}).forEach(function(ip) { _merge(ip, d.tracks[ip]); });
          _merge('__review__', d.needs_review);
          _merge('__excluded__', d.excluded);
        } else {
          _merge('__active__', d.order);
          _merge('__excluded__', d.excluded);
        }
        filesCacheLoaded = true;
      })
      .catch(function() {})
      .finally(function() { filesCacheLoading = null; });
    return filesCacheLoading;
  }

  function _fetchDeliveryCoverage(ver) {
    if (coverageCache[ver] !== undefined) return Promise.resolve(coverageCache[ver]);
    var url = '/api/v1/delivery/coverage?vendor=' + encodeURIComponent(initial.vendor) +
      '&library=' + encodeURIComponent(initial.library) + '&version=' + encodeURIComponent(ver);
    return fetch(url, {credentials: 'same-origin'})
      .then(function(r) { return r.ok ? r.json() : null; })
      .then(function(d) { coverageCache[ver] = d || null; return coverageCache[ver]; })
      .catch(function() { coverageCache[ver] = null; return null; });
  }

  function _kindLabel(kind) {
    if (kind === 'SHARED') return '多 IP 共用';
    if (kind === 'MULTI_TRACK') return '多轨共用';
    if (kind === 'IGNORED') return '已忽略';
    if (kind === 'UNASSIGNED') return '未归类';
    return '独占';
  }

  function _fileStatusLabel(st) {
    if (st === 'PARSED') return '已解析';
    if (st === 'NOT_CHECKED') return '未解析';
    if (st === 'FAILED') return '解析失败';
    return '未解析';
  }

  function openInspector(ver, groupKey) {
    if (!drawerEl || !drawerBody) return;
    activeInspectorVer = ver;
    var activeGroup = groupKey || _findGroup(ver) || '';
    if (!filesCacheLoaded || coverageCache[ver] === undefined) {
      if (drawerTitle) drawerTitle.textContent = ver;
      drawerBody.innerHTML = '<div class="muted text-xs">正在加载交付文件归属与各轨检查覆盖…</div>';
      drawerEl.hidden = false;
      if (drawerBackdrop) drawerBackdrop.hidden = false;
      Promise.all([_ensureFilesLoaded(), _fetchDeliveryCoverage(ver)]).then(function() {
        if (activeInspectorVer === ver) openInspector(ver, activeGroup);
      });
      return;
    }
    var m = _itemMeta(activeGroup, ver);
    var allGroups = _findAllGroups(ver);
    var curGroup = (activeGroup && allGroups.indexOf(activeGroup) !== -1) ? activeGroup : (allGroups[0] || '');
    var cov = coverageCache[ver];
    if (drawerTitle) drawerTitle.textContent = ver;
    drawerBody.innerHTML = '';

    // 1. Status & Quick Assign Section
    var metaCard = document.createElement('div');
    metaCard.className = 'org-drawer-section';
    var metaLine = document.createElement('div');
    metaLine.className = 'toolbar-group';
    var gChip = document.createElement('span');
    gChip.className = 'chip chip-accent';
    gChip.textContent = '当前草稿分组：' + (allGroups.length ? allGroups.map(_groupTitle).join(' · ') : '—');
    metaLine.appendChild(gChip);
    if (cov && cov.is_mixed) {
      var mxChip = document.createElement('span');
      mxChip.className = 'tag tag-accent tag-sm';
      mxChip.textContent = '文件级混装交付';
      metaLine.appendChild(mxChip);
    }
    if (m.version_date) {
      var dChip = document.createElement('span');
      dChip.className = 'chip num';
      dChip.textContent = '目录日期 ' + m.version_date;
      metaLine.appendChild(dChip);
    }
    metaCard.appendChild(metaLine);

    if (m.root) {
      var pathWrap = document.createElement('div');
      pathWrap.className = 'org-drawer-path-row';
      var pathRow = document.createElement('div');
      pathRow.className = 'org-drawer-path mono';
      pathRow.setAttribute('translate', 'no');
      pathRow.title = m.root;
      pathRow.textContent = m.root;
      pathWrap.appendChild(pathRow);
      var copyBtn = document.createElement('button');
      copyBtn.type = 'button';
      copyBtn.className = 'ghost btn-xs org-drawer-copy-btn';
      copyBtn.textContent = '复制路径';
      copyBtn.title = '复制完整物理路径';
      copyBtn.addEventListener('click', function() {
        if (typeof window.copyPath === 'function') {
          window.copyPath(copyBtn, m.root);
        } else if (navigator && navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(m.root).then(function() {
            copyBtn.textContent = '已复制';
            setTimeout(function() { copyBtn.textContent = '复制路径'; }, 1400);
          }).catch(function() {});
        }
      });
      pathWrap.appendChild(copyBtn);
      metaCard.appendChild(pathWrap);
    }

    var quickRow = document.createElement('div');
    quickRow.className = 'org-drawer-actions';
    var qLabel = document.createElement('span');
    qLabel.className = 'muted text-xs';
    qLabel.textContent = '快捷归入草稿：';
    quickRow.appendChild(qLabel);
    var inMultiDrawer = isMultiMode() && allGroups.filter(function(g) { return g !== '__review__' && g !== '__excluded__'; }).length > 1;
    _targetOptions().forEach(function(opt) {
      var b = document.createElement('button');
      b.type = 'button';
      var isInTarget = allGroups.indexOf(opt.value) !== -1;
      b.className = isInTarget ? 'ghost btn-xs org-drawer-btn-current' : 'secondary btn-xs';
      b.textContent = isInTarget
        ? ('✓ 已在 ' + opt.label)
        : ((opt.value === '__review__' && inMultiDrawer && curGroup) ? ('从 ' + curGroup + ' 移出') : opt.label);
      b.disabled = isInTarget;
      b.addEventListener('click', function() {
        if (_moveVersion(ver, curGroup, opt.value)) {
          render();
          openInspector(ver, opt.value);
        }
      });
      quickRow.appendChild(b);
    });
    metaCard.appendChild(quickRow);
    drawerBody.appendChild(metaCard);

    // 1.5 Delivery File-Level Coverage Summary (per-track & per-file breakdown)
    if (cov && cov.summary) {
      var covSec = document.createElement('div');
      covSec.className = 'org-drawer-section';
      var covHead = document.createElement('div');
      covHead.className = 'org-drawer-sec-title num';
      var s = cov.summary;
      var sumParts = ['共 ' + s.total_files + ' 文件'];
      if (s.exclusive_files) sumParts.push('独占 ' + s.exclusive_files);
      if (s.shared_files) sumParts.push('多 IP 共用 ' + s.shared_files);
      if (s.multi_track_files) sumParts.push('多轨共用 ' + s.multi_track_files);
      if (s.ignored_files) sumParts.push('忽略 ' + s.ignored_files);
      covHead.textContent = '文件归属与各轨检查覆盖（' + sumParts.join(' · ') + '）';
      covSec.appendChild(covHead);

      if (Array.isArray(cov.tracks) && cov.tracks.length && Array.isArray(cov.files) && cov.files.length) {
        var covKindFilter = 'all';
        var covTrackFilter = '';
        var covFilterBar = document.createElement('div');
        covFilterBar.className = 'org-drawer-filter-bar mt-xs';

        var trRow = document.createElement('div');
        trRow.className = 'org-drawer-filter-row';
        var trAllBtn = document.createElement('button');
        trAllBtn.type = 'button';
        trAllBtn.className = 'filter-chip active';
        trAllBtn.setAttribute('aria-pressed', 'true');
        trAllBtn.innerHTML = '全部轨道 <span class="num">' + cov.files.length + '</span>';
        trAllBtn.addEventListener('click', function() {
          covTrackFilter = '';
          syncCovControls();
          renderCovFiles();
        });
        trRow.appendChild(trAllBtn);

        var trBtns = [];
        cov.tracks.forEach(function(t) {
          var tName = t.business_ip || '单轨';
          var revTxt = t.latest_revision_for_delivery || '未纳入有效版';
          var chkTxt = t.checked ? (t.failed_checks > 0 ? ('失败 ' + t.failed_checks) : '已检') : '未检';
          var btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'filter-chip';
          btn.setAttribute('aria-pressed', 'false');
          btn.setAttribute('translate', 'no');
          btn.title = tName + ' · ' + revTxt + ' (' + chkTxt + ')';
          btn.innerHTML = _esc(tName) + ' <span class="num">' + t.file_count + ' · ' + _esc(chkTxt) + '</span>';
          btn.addEventListener('click', function() {
            covTrackFilter = (covTrackFilter === tName) ? '' : tName;
            syncCovControls();
            renderCovFiles();
          });
          trBtns.push({name: tName, el: btn});
          trRow.appendChild(btn);
        });
        covFilterBar.appendChild(trRow);

        var kindCounts = {EXCLUSIVE: 0, SHARED: 0, MULTI_TRACK: 0, IGNORED: 0, UNASSIGNED: 0};
        cov.files.forEach(function(cf) {
          if (kindCounts[cf.assignment_kind] !== undefined) kindCounts[cf.assignment_kind]++;
        });
        var presentKinds = Object.keys(kindCounts).filter(function(k) { return kindCounts[k] > 0; });
        var kindBtns = [];
        if (presentKinds.length > 1) {
          var kRow = document.createElement('div');
          kRow.className = 'seg seg-compact';
          kRow.setAttribute('role', 'group');
          kRow.setAttribute('aria-label', '按归属类别筛选');
          var kAll = document.createElement('button');
          kAll.type = 'button';
          kAll.className = 'active';
          kAll.setAttribute('aria-pressed', 'true');
          kAll.innerHTML = '全部归属 <span class="seg-cnt num">' + cov.files.length + '</span>';
          kAll.addEventListener('click', function() { covKindFilter = 'all'; syncCovControls(); renderCovFiles(); });
          kRow.appendChild(kAll);
          kindBtns.push({kind: 'all', el: kAll});
          presentKinds.forEach(function(k) {
            var kb = document.createElement('button');
            kb.type = 'button';
            kb.setAttribute('aria-pressed', 'false');
            kb.innerHTML = _kindLabel(k) + ' <span class="seg-cnt num">' + kindCounts[k] + '</span>';
            kb.addEventListener('click', function() { covKindFilter = k; syncCovControls(); renderCovFiles(); });
            kRow.appendChild(kb);
            kindBtns.push({kind: k, el: kb});
          });
          covFilterBar.appendChild(kRow);
        }
        covSec.appendChild(covFilterBar);

        var fCovWrap = document.createElement('div');
        fCovWrap.className = 'org-cov-list mt-xs';
        covSec.appendChild(fCovWrap);
        var moreCov = document.createElement('div');
        moreCov.className = 'muted text-xs mt-xs';
        moreCov.hidden = true;
        covSec.appendChild(moreCov);

        function syncCovControls() {
          trAllBtn.classList.toggle('active', !covTrackFilter);
          trAllBtn.setAttribute('aria-pressed', !covTrackFilter ? 'true' : 'false');
          trBtns.forEach(function(b) {
            var on = covTrackFilter === b.name;
            b.el.classList.toggle('active', on);
            b.el.setAttribute('aria-pressed', on ? 'true' : 'false');
          });
          kindBtns.forEach(function(b) {
            var on = covKindFilter === b.kind;
            b.el.classList.toggle('active', on);
            b.el.setAttribute('aria-pressed', on ? 'true' : 'false');
          });
        }

        function renderCovFiles() {
          fCovWrap.innerHTML = '';
          var filtered = cov.files.filter(function(cf) {
            if (covKindFilter !== 'all' && cf.assignment_kind !== covKindFilter) return false;
            if (covTrackFilter) {
              var hit = Array.isArray(cf.tracks) && cf.tracks.some(function(t) { return (t.business_ip || '单轨') === covTrackFilter; });
              if (!hit) return false;
            }
            return true;
          });
          if (!filtered.length) {
            var em = document.createElement('div');
            em.className = 'muted text-xs';
            em.textContent = '当前归属/轨道筛选下无匹配文件。';
            fCovWrap.appendChild(em);
            moreCov.hidden = true;
            return;
          }
          filtered.slice(0, 80).forEach(function(cf) {
            var item = document.createElement('div');
            item.className = 'org-cov-item';

            var top = document.createElement('div');
            top.className = 'org-cov-item-head';
            var kindTag = document.createElement('span');
            kindTag.className = 'tag tag-sm ' + (
              cf.assignment_kind === 'SHARED' ? 'tag-updated' :
              (cf.assignment_kind === 'MULTI_TRACK' ? 'tag-accent' :
              (cf.assignment_kind === 'IGNORED' ? 'tag-inherited' : 'tag-new'))
            );
            kindTag.textContent = _kindLabel(cf.assignment_kind);
            top.appendChild(kindTag);

            var fPath = document.createElement('span');
            fPath.className = 'mono org-cov-path';
            fPath.setAttribute('translate', 'no');
            fPath.textContent = cf.view + ':' + cf.path;
            top.appendChild(fPath);
            item.appendChild(top);

            if (Array.isArray(cf.tracks) && cf.tracks.length) {
              var tracksBar = document.createElement('div');
              tracksBar.className = 'org-cov-tracks';
              cf.tracks.forEach(function(t) {
                var pill = document.createElement('span');
                pill.className = 'org-cov-track-pill mono';
                pill.setAttribute('translate', 'no');
                var n = t.business_ip || '单轨';
                pill.textContent = n + ' · ' + (t.revision || '待纳入') + ' · ' + _fileStatusLabel(t.file_status);
                tracksBar.appendChild(pill);
              });
              item.appendChild(tracksBar);
            }
            fCovWrap.appendChild(item);
          });
          if (filtered.length > 80) {
            moreCov.textContent = '仅展示前 80 条文件覆盖记录（共 ' + filtered.length + ' 条）。';
            moreCov.hidden = false;
          } else {
            moreCov.hidden = true;
          }
        }
        renderCovFiles();
      } else if (Array.isArray(cov.tracks) && cov.tracks.length) {
        var trRowOnly = document.createElement('div');
        trRowOnly.className = 'toolbar-group mt-xs';
        cov.tracks.forEach(function(t) {
          var chip = document.createElement('span');
          chip.className = 'chip num';
          chip.setAttribute('translate', 'no');
          var tName = t.business_ip || '单轨';
          var revTxt = t.latest_revision_for_delivery || '未纳入有效版';
          var chkTxt = t.checked ? (t.failed_checks > 0 ? ('失败 ' + t.failed_checks) : '已检') : '未检';
          chip.textContent = tName + ' · ' + t.file_count + ' 文件 · ' + revTxt + ' (' + chkTxt + ')';
          trRowOnly.appendChild(chip);
        });
        covSec.appendChild(trRowOnly);
      }
      drawerBody.appendChild(covSec);
    }

    // 2. Conflict / Auto-Trace Evidence Section
    if (m.reason || m.evidence || m.trace) {
      var evSec = document.createElement('div');
      evSec.className = 'org-drawer-section org-drawer-evidence';
      var evHead = document.createElement('div');
      evHead.className = 'org-drawer-sec-title';
      evHead.textContent = (m.review_kind === 'CONFLICT') ? '多命中冲突依据' : (m.trace ? '自动匹配依据' : '待复核说明');
      evSec.appendChild(evHead);

      if (m.reason) {
        var rP = document.createElement('p');
        rP.className = 'text-xs';
        rP.textContent = m.reason;
        evSec.appendChild(rP);
      }
      if (m.evidence && typeof m.evidence === 'object' && !Array.isArray(m.evidence)) {
        Object.keys(m.evidence).forEach(function(hitIp) {
          var box = document.createElement('div');
          box.className = 'org-ev-group';
          var strong = document.createElement('strong');
          strong.className = 'mono text-xs';
          strong.setAttribute('translate', 'no');
          strong.textContent = '命中 ' + hitIp + '：';
          box.appendChild(strong);
          var ul = document.createElement('ul');
          ul.className = 'org-ev-list mono';
          (m.evidence[hitIp] || []).forEach(function(fp) {
            var li = document.createElement('li');
            li.setAttribute('translate', 'no');
            li.textContent = fp;
            ul.appendChild(li);
          });
          box.appendChild(ul);
          evSec.appendChild(box);
        });
      } else if (m.trace && Array.isArray(m.trace.matched_by) && m.trace.matched_by.length) {
        var tUl = document.createElement('ul');
        tUl.className = 'org-ev-list mono';
        m.trace.matched_by.forEach(function(fp) {
          var li = document.createElement('li');
          li.setAttribute('translate', 'no');
          li.textContent = fp;
          tUl.appendChild(li);
        });
        evSec.appendChild(tUl);
      }
      drawerBody.appendChild(evSec);
    }

    // 3. View-Grouped File List with Instant Search
    var fileSec = document.createElement('div');
    fileSec.className = 'org-drawer-section';
    var fHead = document.createElement('div');
    fHead.className = 'org-drawer-file-head';
    var fTitle = document.createElement('span');
    fTitle.className = 'org-drawer-sec-title num';
    fTitle.textContent = '交付文件清单（共 ' + (m.file_count || 0) + ' 个）';
    fHead.appendChild(fTitle);
    var fullLink = document.createElement('a');
    fullLink.className = 'text-xs';
    fullLink.href = _indexUrl(ver, curGroup);
    fullLink.textContent = '完整索引页 →';
    fHead.appendChild(fullLink);
    fileSec.appendChild(fHead);

    var fSearch = document.createElement('input');
    fSearch.type = 'search';
    fSearch.className = 'ctrl-sm org-drawer-search';
    fSearch.placeholder = '过滤此版本内的文件名…';
    fSearch.setAttribute('aria-label', '过滤版本内文件');
    fileSec.appendChild(fSearch);

    var fListWrap = document.createElement('div');
    fListWrap.className = 'org-drawer-files';
    var fbv = m.files_by_view || {};
    var viewKeys = Object.keys(fbv);
    var drawerViewFilter = '';

    var fViewBar = null;
    var fViewBtns = [];
    if (viewKeys.length > 1) {
      fViewBar = document.createElement('div');
      fViewBar.className = 'org-drawer-filter-row mb-xs';
      var totalFilesLoaded = viewKeys.reduce(function(acc, vk) { return acc + (fbv[vk] || []).length; }, 0);
      var vAllBtn = document.createElement('button');
      vAllBtn.type = 'button';
      vAllBtn.className = 'filter-chip active';
      vAllBtn.setAttribute('aria-pressed', 'true');
      vAllBtn.innerHTML = '全部 View <span class="num">' + totalFilesLoaded + '</span>';
      vAllBtn.addEventListener('click', function() {
        drawerViewFilter = '';
        syncDrawerViewChips();
        renderFiles(fSearch.value);
      });
      fViewBar.appendChild(vAllBtn);
      fViewBtns.push({vk: '', el: vAllBtn});
      viewKeys.forEach(function(vk) {
        var vb = document.createElement('button');
        vb.type = 'button';
        vb.className = 'filter-chip';
        vb.setAttribute('aria-pressed', 'false');
        vb.setAttribute('translate', 'no');
        vb.innerHTML = _esc(vk) + ' <span class="num">' + (fbv[vk] || []).length + '</span>';
        vb.addEventListener('click', function() {
          drawerViewFilter = (drawerViewFilter === vk) ? '' : vk;
          syncDrawerViewChips();
          renderFiles(fSearch.value);
        });
        fViewBar.appendChild(vb);
        fViewBtns.push({vk: vk, el: vb});
      });
      fileSec.insertBefore(fViewBar, fSearch);
    }

    function syncDrawerViewChips() {
      fViewBtns.forEach(function(b) {
        var on = drawerViewFilter === b.vk;
        b.el.classList.toggle('active', on);
        b.el.setAttribute('aria-pressed', on ? 'true' : 'false');
      });
    }

    function renderFiles(qText) {
      fListWrap.innerHTML = '';
      var q = (qText || '').trim().toLowerCase();
      var shown = 0;
      viewKeys.forEach(function(vk) {
        if (drawerViewFilter && vk !== drawerViewFilter) return;
        var matches = (fbv[vk] || []).filter(function(fp) {
          return !q || fp.toLowerCase().indexOf(q) !== -1 || vk.toLowerCase().indexOf(q) !== -1;
        });
        if (!matches.length) return;
        shown += matches.length;
        var grp = document.createElement('div');
        grp.className = 'org-drawer-view-group';
        var vh = document.createElement('div');
        vh.className = 'org-drawer-view-head';
        vh.innerHTML = '<span class="chip" translate="no">' + _esc(vk) + '</span><span class="muted text-xs num">' + matches.length + ' 项</span>';
        grp.appendChild(vh);
        var ul = document.createElement('ul');
        ul.className = 'org-ev-list mono';
        matches.forEach(function(fp) {
          var li = document.createElement('li');
          li.setAttribute('translate', 'no');
          li.textContent = fp;
          ul.appendChild(li);
        });
        grp.appendChild(ul);
        fListWrap.appendChild(grp);
      });
      if (shown === 0) {
        var empty = document.createElement('div');
        empty.className = 'muted text-xs';
        empty.textContent = '没有匹配的文件。';
        fListWrap.appendChild(empty);
      } else if (m.files_truncated > 0 && !q && !drawerViewFilter) {
        var more = document.createElement('div');
        more.className = 'muted text-xs mt-xs';
        more.textContent = '另有 ' + m.files_truncated + ' 个文件未完全展开，可点击右上角「完整索引页」查看全部。';
        fListWrap.appendChild(more);
      }
    }
    fSearch.addEventListener('input', function() { renderFiles(fSearch.value); });
    renderFiles('');
    fileSec.appendChild(fListWrap);
    drawerBody.appendChild(fileSec);

    drawerEl.hidden = false;
    if (drawerBackdrop) drawerBackdrop.hidden = false;
  }

  if (drawerCloseBtn) drawerCloseBtn.addEventListener('click', closeInspector);
  if (drawerBackdrop) drawerBackdrop.addEventListener('click', closeInspector);

  document.addEventListener('click', function(e) {
    if (ctxMenu && !ctxMenu.hidden && !ctxMenu.contains(e.target)) closeContextMenu();
  });
  document.addEventListener('keydown', function(e) {
    if (e.key === 'Escape') {
      closeContextMenu();
      closeInspector();
    }
  });
  window.addEventListener('scroll', closeContextMenu, true);

  function _resetOrgFilters() {
    scopeFilter = 'all';
    viewFilter = '';
    searchQuery = '';
    if (searchInp) searchInp.value = '';
    render();
  }

  function _renderIpManager() {
    if (ipChipListEl) {
      ipChipListEl.innerHTML = '';
      if (ipList.length === 0) {
        var emptyHint = document.createElement('span');
        emptyHint.className = 'muted text-xs';
        emptyHint.textContent = '当前为单轨模式；添加业务 IP 后可在每条交付行上整包多选勾选归属。';
        ipChipListEl.appendChild(emptyHint);
      } else {
        ipList.forEach(function(ip) {
          var st = trackStatuses[ip];
          var chip = document.createElement('span');
          chip.className = 'org-ip-chip';
          var nameSpan = document.createElement('span');
          nameSpan.className = 'mono';
          nameSpan.setAttribute('translate', 'no');
          nameSpan.textContent = ip;
          chip.appendChild(nameSpan);

          var cntSpan = document.createElement('span');
          cntSpan.className = 'org-ip-chip-cnt num';
          cntSpan.textContent = String((draftGroups[ip] || []).length);
          chip.appendChild(cntSpan);

          var allBtn = document.createElement('button');
          allBtn.type = 'button';
          allBtn.className = 'org-ip-chip-act';
          allBtn.title = '一键将当前全部未排除交付勾选归入 ' + ip;
          allBtn.textContent = '全选';
          allBtn.addEventListener('click', function() { _assignAllActiveToIp(ip); });
          chip.appendChild(allBtn);

          var rmBtn = document.createElement('button');
          rmBtn.type = 'button';
          rmBtn.className = 'org-ip-chip-rm';
          rmBtn.setAttribute('aria-label', '移除业务 IP ' + ip);
          rmBtn.textContent = '×';
          if (st && st.is_accepted) {
            rmBtn.disabled = true;
            rmBtn.title = '该轨道已有签核版本 ' + st.accepted_revision + '，受保护禁止移除';
          } else {
            rmBtn.title = '从草稿移除业务 IP ' + ip;
            rmBtn.addEventListener('click', function() { _removeBusinessIp(ip); });
          }
          chip.appendChild(rmBtn);
          ipChipListEl.appendChild(chip);
        });
      }
    }
    if (viewModeWrapEl) {
      viewModeWrapEl.hidden = !isMultiMode();
    }
    if (viewModeSegEl) {
      viewModeSegEl.querySelectorAll('button[data-org-view]').forEach(function(btn) {
        var on = btn.getAttribute('data-org-view') === viewMode;
        btn.classList.toggle('active', on);
        btn.setAttribute('aria-pressed', on ? 'true' : 'false');
      });
    }
  }

  function _renderFilterBar() {
    var multi = isMultiMode();
    var useTimeline = (viewMode === 'timeline');
    var allKeys = useTimeline
      ? ['__timeline__', '__excluded__']
      : (multi ? ['__review__'].concat(ipList, ['__excluded__']) : ['__active__', '__excluded__']);
    var totalRows = 0;
    var mixedCount = 0;
    var undatedCount = 0;
    var viewCountsAll = {};
    var mixedSeen = {};

    allKeys.forEach(function(k) {
      var list = (k === '__timeline__') ? draftTimelineOrder : (draftGroups[k] || []);
      list.forEach(function(ver) {
        totalRows++;
        var m = _itemMeta(k, ver);
        if (multi && _isMixedVer(ver) && !mixedSeen[ver]) {
          mixedSeen[ver] = true;
          mixedCount++;
        }
        if (!m.version_date) undatedCount++;
        Object.keys(m.view_counts || {}).forEach(function(vk) {
          if (m.view_counts[vk] > 0) viewCountsAll[vk] = (viewCountsAll[vk] || 0) + 1;
        });
      });
    });

    // 1. Scope segmented controls
    if (scopeSegEl) {
      scopeSegEl.innerHTML = '';
      var opts = [{val: 'all', label: '全部', count: totalRows}];
      if (multi) {
        var revCnt = (draftGroups.__review__ || []).length;
        if (revCnt > 0 || scopeFilter === '__review__') {
          opts.push({val: '__review__', label: '待勾选 IP', count: revCnt});
        }
        if (mixedCount > 0 || scopeFilter === '__mixed__') {
          opts.push({val: '__mixed__', label: '多 IP 交付', count: mixedCount});
        }
        if (ipList.length <= 5) {
          ipList.forEach(function(ip) {
            opts.push({val: ip, label: ip, count: (draftGroups[ip] || []).length, mono: true});
          });
        }
        if (undatedCount > 0 || scopeFilter === '__undated__') {
          opts.push({val: '__undated__', label: '无日期', count: undatedCount});
        }
        var exCnt = (draftGroups.__excluded__ || []).length;
        if (exCnt > 0 || scopeFilter === '__excluded__') {
          opts.push({val: '__excluded__', label: '已排除', count: exCnt});
        }
      } else {
        opts.push({val: '__active__', label: '正常纳入', count: draftTimelineOrder.length});
        if (undatedCount > 0 || scopeFilter === '__undated__') {
          opts.push({val: '__undated__', label: '无日期', count: undatedCount});
        }
        var exCntS = (draftGroups.__excluded__ || []).length;
        if (exCntS > 0 || scopeFilter === '__excluded__') {
          opts.push({val: '__excluded__', label: '已排除', count: exCntS});
        }
      }

      opts.forEach(function(o) {
        var b = document.createElement('button');
        b.type = 'button';
        var on = scopeFilter === o.val;
        b.className = on ? 'active' : '';
        b.setAttribute('aria-pressed', on ? 'true' : 'false');
        if (o.mono) b.setAttribute('translate', 'no');
        b.innerHTML = _esc(o.label) + ' <span class="seg-cnt num">' + o.count + '</span>';
        b.addEventListener('click', function() {
          scopeFilter = o.val;
          render();
        });
        scopeSegEl.appendChild(b);
      });

      // If >5 tracks in multi-track mode, offer a compact track <select> right after the seg
      var existingTrackSel = document.getElementById('org-track-select');
      if (multi && ipList.length > 5) {
        var tSel = existingTrackSel || document.createElement('select');
        tSel.id = 'org-track-select';
        tSel.className = 'ctrl-sm';
        tSel.setAttribute('aria-label', '按业务 IP 轨道筛选');
        tSel.innerHTML = '<option value="">全部 IP (' + ipList.length + ')</option>';
        ipList.forEach(function(ip) {
          var opt = document.createElement('option');
          opt.value = ip;
          opt.textContent = ip + ' (' + (draftGroups[ip] || []).length + ')';
          if (scopeFilter === ip) opt.selected = true;
          tSel.appendChild(opt);
        });
        tSel.onchange = function() {
          scopeFilter = tSel.value || 'all';
          render();
        };
        if (!existingTrackSel && scopeSegEl.parentNode) {
          scopeSegEl.parentNode.insertBefore(tSel, scopeSegEl.nextSibling);
        }
      } else if (existingTrackSel) {
        existingTrackSel.remove();
      }
    }

    // 2. View quick-filter chips (<=6 views as chips, >6 as select)
    if (viewChipsEl) {
      viewChipsEl.innerHTML = '';
      var views = Object.keys(viewCountsAll).sort();
      if (views.length > 1) {
        if (views.length <= 6) {
          var lbl = document.createElement('span');
          lbl.className = 'filter-chip-label';
          lbl.textContent = 'View:';
          viewChipsEl.appendChild(lbl);
          views.forEach(function(vk) {
            var cb = document.createElement('button');
            cb.type = 'button';
            var on = viewFilter === vk;
            cb.className = 'filter-chip' + (on ? ' active' : '');
            cb.setAttribute('aria-pressed', on ? 'true' : 'false');
            cb.setAttribute('translate', 'no');
            cb.innerHTML = _esc(vk) + ' <span class="num">' + viewCountsAll[vk] + '</span>';
            cb.addEventListener('click', function() {
              viewFilter = (viewFilter === vk) ? '' : vk;
              render();
            });
            viewChipsEl.appendChild(cb);
          });
        } else {
          var vSel = document.createElement('select');
          vSel.className = 'ctrl-sm';
          vSel.setAttribute('aria-label', '按 View 筛选');
          vSel.innerHTML = '<option value="">全部 View (' + views.length + ')</option>';
          views.forEach(function(vk) {
            var opt = document.createElement('option');
            opt.value = vk;
            opt.textContent = vk + ' (' + viewCountsAll[vk] + ')';
            if (viewFilter === vk) opt.selected = true;
            vSel.appendChild(opt);
          });
          vSel.onchange = function() {
            viewFilter = vSel.value || '';
            render();
          };
          viewChipsEl.appendChild(vSel);
        }
      }
    }
  }

  function render() {
    _renderIpManager();
    _renderFilterBar();
    boardEl.innerHTML = '';
    var multi = isMultiMode();
    var useTimeline = (viewMode === 'timeline');
    var keys = useTimeline
      ? ['__timeline__', '__excluded__']
      : (multi ? ['__review__'].concat(ipList, ['__excluded__']) : ['__active__', '__excluded__']);
    var isFiltered = (scopeFilter !== 'all' || !!viewFilter || !!searchQuery);
    var totalRows = 0;
    var visibleRows = 0;

    keys.forEach(function(k) {
      var list = (k === '__timeline__') ? draftTimelineOrder : (draftGroups[k] || []);
      totalRows += list.length;
      if (k === '__review__' && list.length === 0 && (savedGroups.__review__ || []).length === 0) {
        return;
      }
      if (k === '__excluded__' && list.length === 0 && (savedGroups.__excluded__ || []).length === 0 && !isFiltered) {
        // Still render empty excluded dropzone in tracks mode, or collapse subtly in timeline mode
      }
      if (isFiltered) {
        if (!useTimeline && scopeFilter !== 'all' && scopeFilter !== '__mixed__' && scopeFilter !== '__undated__' && k !== scopeFilter) {
          return;
        }
        var matchedInGroup = list.filter(function(ver) { return _rowMatchesFilters(ver, k); }).length;
        if (matchedInGroup === 0 && scopeFilter !== k) {
          return;
        }
        visibleRows += matchedInGroup;
      } else {
        visibleRows += list.length;
      }
      boardEl.appendChild(_buildGroupCard(k));
    });

    if (isFiltered && visibleRows === 0) {
      var emptyBox = document.createElement('div');
      emptyBox.className = 'empty-state';
      var p = document.createElement('p');
      p.className = 'empty-state-title';
      p.textContent = '当前筛选条件下没有匹配的交付版本';
      emptyBox.appendChild(p);
      var act = document.createElement('div');
      act.className = 'empty-state-action';
      var rb = document.createElement('button');
      rb.type = 'button';
      rb.className = 'secondary btn-xs';
      rb.textContent = '重置筛选';
      rb.addEventListener('click', _resetOrgFilters);
      act.appendChild(rb);
      emptyBox.appendChild(act);
      boardEl.appendChild(emptyBox);
    }

    if (filterCountEl) {
      filterCountEl.textContent = isFiltered ? ('显示 ' + visibleRows + ' / ' + totalRows + ' 项') : ('共 ' + totalRows + ' 项');
    }
    if (filterResetBtn) {
      filterResetBtn.hidden = !isFiltered;
    }

    updateBatchBar();
    updateDraftBar();
  }

  // Bind IP manager & view mode controls
  if (addIpBtnEl && newIpInputEl) {
    addIpBtnEl.addEventListener('click', function() {
      _addBusinessIp(newIpInputEl.value);
    });
    newIpInputEl.addEventListener('keydown', function(ev) {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        _addBusinessIp(newIpInputEl.value);
      }
    });
  }
  if (viewModeSegEl) {
    viewModeSegEl.querySelectorAll('button[data-org-view]').forEach(function(btn) {
      btn.addEventListener('click', function() {
        var nextMode = btn.getAttribute('data-org-view');
        if (nextMode && nextMode !== viewMode) {
          viewMode = nextMode;
          selectedSet = {};
          render();
        }
      });
    });
  }

  // Bind toolbar controls
  var searchInp = document.getElementById('org-search-input');
  if (searchInp) {
    searchInp.addEventListener('input', function() {
      searchQuery = (searchInp.value || '').trim().toLowerCase();
      render();
    });
  }
  if (filterResetBtn) {
    filterResetBtn.addEventListener('click', _resetOrgFilters);
  }

  var batchApplyBtn = document.getElementById('org-batch-apply');
  if (batchApplyBtn) {
    batchApplyBtn.addEventListener('click', function() {
      var target = batchTargetSel ? batchTargetSel.value : '';
      if (!target) return;
      var moved = 0;
      Object.keys(selectedSet).forEach(function(sk) {
        var entry = selectedSet[sk];
        if (!entry) return;
        if (entry.group === '__timeline__' && ipList.indexOf(target) !== -1) {
          if ((draftGroups[target] || []).indexOf(entry.ver) === -1) {
            _toggleVersionIp(entry.ver, target);
            moved++;
          }
        } else if (entry.group === '__timeline__' && target === '__review__') {
          ipList.forEach(function(ip) {
            draftGroups[ip] = (draftGroups[ip] || []).filter(function(x) { return x !== entry.ver; });
          });
          _syncTracksToTimelineOrder();
          moved++;
        } else if (entry.group === '__excluded__' && target === '__active__') {
          if (_moveVersion(entry.ver, '__excluded__', '__timeline__')) moved++;
        } else if (_moveVersion(entry.ver, entry.group, target)) {
          moved++;
        }
      });
      selectedSet = {};
      if (moved > 0) showToast('已将 ' + moved + ' 个版本应用到草稿「' + _groupTitle(target) + '」。', 'ok');
      render();
    });
  }

  var batchClearBtn = document.getElementById('org-batch-clear');
  if (batchClearBtn) {
    batchClearBtn.addEventListener('click', function() {
      selectedSet = {};
      render();
    });
  }

  var resetBtn = document.getElementById('org-reset-btn');
  if (resetBtn) {
    resetBtn.addEventListener('click', function() {
      ipList = savedIpList.slice();
      draftTimelineOrder = savedTimelineOrder.slice();
      draftGroups = _cloneSavedGroups();
      selectedSet = {};
      if (!isMultiMode()) viewMode = 'timeline';
      if (rebuildCheckEl) rebuildCheckEl.checked = false;
      render();
      showToast('已撤销全部未保存草稿。', 'ok');
    });
  }

  if (applyBtn) {
    applyBtn.addEventListener('click', function() {
      var diff = _computeDiffAndImpact();
      if (!diff.hasAnyChange) return;
      var rebuildList = [];
      if (rebuildCheckEl && rebuildCheckEl.checked && diff.rebuildable.length > 0) {
        rebuildList = diff.rebuildable.map(function(x) { return x.key; });
      }
      var body = {
        vendor: initial.vendor,
        library: initial.library,
        excluded: draftGroups.__excluded__ || [],
        rebuild_tracks: rebuildList,
        allow_whole_package_multi_ip: true,
        refresh: true
      };
      if (isMultiMode()) {
        var tracksMap = {};
        ipList.forEach(function(ip) { tracksMap[ip] = draftGroups[ip] || []; });
        body.ip_list = ipList.slice();
        body.tracks = tracksMap;
        if (viewMode === 'timeline' || diff.timelineChanged) {
          body.order = draftTimelineOrder.slice();
        }
      } else {
        if (diff.ipListChanged) body.ip_list = [];
        body.order = draftTimelineOrder.slice();
      }

      applyBtn.disabled = true;
      var origLabel = applyBtn.textContent;
      applyBtn.textContent = '正在保存并更新有效版与索引…';

      fetch('/api/v1/organizer/apply', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': _csrf()
        },
        credentials: 'same-origin',
        body: JSON.stringify(body)
      })
        .then(function(r) { return r.json().then(function(d) { return {ok: r.ok, data: d}; }); })
        .then(function(res) {
          if (!res.ok) {
            applyBtn.disabled = false;
            applyBtn.textContent = origLabel;
            showToast((res.data && res.data.error) || '保存失败，请检查配置', 'bad');
            return;
          }
          var archCount = (res.data && res.data.archived_tracks) ? res.data.archived_tracks.length : 0;
          var msg = '已保存交付顺序与多业务 IP 归属并完成有效版本与索引更新' + (archCount ? ('（已无损归档重建 ' + archCount + ' 条轨道）') : '') + '，正在更新视图…';
          showToast(msg, 'ok');
          setTimeout(function() {
            window.location.hash = '#deliveries';
            window.location.reload();
          }, 550);
        })
        .catch(function(err) {
          applyBtn.disabled = false;
          applyBtn.textContent = origLabel;
          showToast('网络请求异常：' + String(err), 'bad');
        });
    });
  }

  render();
})();
