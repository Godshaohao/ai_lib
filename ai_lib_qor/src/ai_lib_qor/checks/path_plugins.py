"""Pluggable QoR check plugin registry with metadata for path-based FileFacts & manifests."""
from .plugins import lef_liberty_pin_match, lef_macro_diff
from .plugins._path_context import context_match_score, extract_dir_context_key, matches_any_pattern
from .plugins.lib_db_pairing import run_lib_db_pairing
from .plugins.liberty_corner_coverage import run_liberty_corner_coverage
from .plugins.liberty_interface_diff import run_liberty_interface_diff
from .plugins.pvt_rc_corner_diff import run_pvt_rc_corner_diff


def _target_context_paths(ctx: dict, key: tuple[str, str]) -> list[str]:
    """Return both canonical RAW relative path and optional Formal NL link_path for context matching."""
    paths = [key[1]]
    entry = (ctx.get('target') or {}).get(key)
    if isinstance(entry, dict) and entry.get('link_path'):
        lp = str(entry['link_path'])
        if lp not in paths:
            paths.append(lp)
    return paths


def _check_cross_lef_signal_consistency(candidates: list[tuple], target_cells: set[str]) -> tuple[bool | None, list[str]]:
    """Verify whether competing candidate LEFs define identical signal pins for their shared overlapping macros."""
    extracted = []
    macro_counts: dict[str, int] = {}
    for key, _, leffact in candidates:
        pins_map = lef_liberty_pin_match.extract_signal_pins(leffact)
        if pins_map is None:
            return None, []
        scoped = {m: p for m, p in pins_map.items() if m in target_cells}
        for m in scoped:
            macro_counts[m] = macro_counts.get(m, 0) + 1
        extracted.append((key[1], scoped))
    if len(extracted) < 2:
        return True, []
    shared_macros = sorted(m for m, cnt in macro_counts.items() if cnt >= 2)
    if not shared_macros:
        return True, []
    diffs = []
    for m in shared_macros:
        holders = [(path, smap[m]) for path, smap in extracted if m in smap]
        ref_path, ref_pins = holders[0]
        for other_path, other_pins in holders[1:]:
            if other_pins != ref_pins:
                diffs.append(f'{m} ({ref_path} vs {other_path})')
    return (len(diffs) == 0), diffs


def _group_lefs_by_macro_overlap(
    candidates: list[tuple],
    lef_macros: dict[tuple[str, str], set[str]],
    target_cells: set[str],
) -> list[list[tuple]]:
    """Partition LEF candidates into connected components by shared overlapping Macro names.

    Complementary LEFs with disjoint macros (e.g. `cm.lef` + `txrx.lef` for a multi-cell Liberty)
    stay in separate singleton groups instead of falsely colliding as competing variants.
    """
    n = len(candidates)
    if n <= 1:
        return [candidates] if candidates else []
    ov = [lef_macros[item[0]] & target_cells for item in candidates]
    visited = [False] * n
    groups: list[list[tuple]] = []
    for i in range(n):
        if visited[i]:
            continue
        stack = [i]
        visited[i] = True
        comp_idx = []
        while stack:
            cur = stack.pop()
            comp_idx.append(cur)
            for j in range(n):
                if not visited[j] and (ov[cur] & ov[j]):
                    visited[j] = True
                    stack.append(j)
        comp_idx.sort()
        groups.append([candidates[k] for k in comp_idx])
    return groups


def _match_view_selector(
    selector: dict | None,
    rel_path: str,
    ctx_paths: list[str],
    *,
    allow_all_overlapping: bool = False,
) -> bool:
    if not isinstance(selector, dict):
        return False
    mode = str(selector.get('match_by') or '').strip().lower()
    val = str(selector.get('value') or '').strip().replace('\\', '/')
    if mode == 'all_overlapping':
        return bool(allow_all_overlapping)
    if not val:
        return False
    candidates = [str(p).replace('\\', '/') for p in (ctx_paths or [rel_path]) if str(p).strip()]
    if mode == 'exact':
        return any(cp == val for cp in candidates)
    if mode == 'glob':
        return any(matches_any_pattern(cp, [val]) for cp in candidates)
    if mode == 'dir_context':
        val_low = val.casefold()
        return any('/'.join(extract_dir_context_key(cp)) == val_low for cp in candidates)
    if mode == 'context_basename':
        val_low = val.casefold()
        for cp in candidates:
            base = cp.rsplit('/', 1)[-1].casefold()
            ctx_str = '/'.join(extract_dir_context_key(cp))
            key = f'{ctx_str} :: {base}' if ctx_str else base
            if key == val_low or (not '::' in val_low and base == val_low):
                return True
    return False


def run_lef_liberty_pin_match(ctx):
    """Cross-check LEF Macro signal pins against Liberty Cell pins with cautious directory-aware pairing.

    Design principles:
    - Standard 1 LEF -> many Liberty corners (PVT) is supported naturally.
    - Complementary LEFs with disjoint macros (e.g. `cm.lef` vs `txrx.lef` against a multi-cell `.lib`)
      are partitioned into independent groups rather than falsely marked ambiguous.
    - Competing LEFs sharing the same Macro go through 3-layer disambiguation:
      1. Shared non-view directory context matching (block / metal-stack dir, plus Formal NL `link_path`),
         plus a cross-directory guard refusing to mis-pair when an unparsed LEF sits in a better-matching dir.
      2. Optional `plugin_params['LEF_LIBERTY_PIN_MATCH']`:
         - `lef_include_patterns` / `lef_exclude_patterns`
         - `multi_lef_policy`: `'strict'` (default) | `'check_all_variants'`
      3. Consolidated per-group diagnostic listing competing LEF paths & cross-LEF pin consistency.
    """
    checks = []
    facts = ctx['facts']
    params = (ctx.get('plugin_params') or {}).get('LEF_LIBERTY_PIN_MATCH') or {}
    inc_pats = [str(p) for p in (params.get('lef_include_patterns') or []) if str(p).strip()]
    exc_pats = [str(p) for p in (params.get('lef_exclude_patterns') or []) if str(p).strip()]
    multi_policy = str(params.get('multi_lef_policy') or 'strict').strip().lower()
    if multi_policy not in ('strict', 'check_all_variants'):
        multi_policy = 'strict'

    all_lefs = sorted(
        [(key, p, f) for key, (p, f) in facts.items() if key[0] == 'LEF'],
        key=lambda item: item[0][1],
    )
    libs = sorted(
        [(key, p, f) for key, (p, f) in facts.items() if key[0] == 'LIBERTY'],
        key=lambda item: item[0][1],
    )

    if not all_lefs:
        checks.append({
            'check_id': 'LEF_LIBERTY_PIN_MATCH',
            'scope_file_keys': [],
            'result': 'INCONCLUSIVE',
            'coverage': 'UNKNOWN',
            'facts_refs': [],
            'detail': '未解析到 LEF，接口检查未执行',
        })
        return {'checks': checks}

    lefs = []
    excluded_lefs = []
    for item in all_lefs:
        rel_p = item[0][1]
        ctx_paths = _target_context_paths(ctx, item[0])
        if inc_pats and not any(matches_any_pattern(cp, inc_pats) for cp in ctx_paths):
            excluded_lefs.append(rel_p)
            continue
        if exc_pats and any(matches_any_pattern(cp, exc_pats) for cp in ctx_paths):
            excluded_lefs.append(rel_p)
            continue
        lefs.append(item)

    if not lefs:
        checks.append({
            'check_id': 'LEF_LIBERTY_PIN_MATCH',
            'scope_file_keys': excluded_lefs[:20],
            'result': 'INCONCLUSIVE',
            'coverage': 'UNKNOWN',
            'facts_refs': [],
            'detail': f'全部 {len(excluded_lefs)} 份 LEF 均被 lef_include_patterns / lef_exclude_patterns 过滤，接口检查未执行',
        })
        return {'checks': checks}

    target_all = ctx.get('target') or {}
    unparsed_target_lefs = []
    for k in sorted(target_all):
        if k[0] != 'LEF' or k in facts:
            continue
        ctx_paths = _target_context_paths(ctx, k)
        if inc_pats and not any(matches_any_pattern(cp, inc_pats) for cp in ctx_paths):
            continue
        if exc_pats and any(matches_any_pattern(cp, exc_pats) for cp in ctx_paths):
            continue
        unparsed_target_lefs.append((k[1], ctx_paths))

    lef_macros = {
        key: {x['name'] for x in f['objects']['macros']}
        for key, _, f in lefs
    }
    lef_ctx_paths = {key: _target_context_paths(ctx, key) for key, _, _ in lefs}
    paired_lef_keys: set[tuple[str, str]] = set()

    vp_doc = ctx.get('view_pairing') if isinstance(ctx.get('view_pairing'), dict) else {}
    cur_ip = ctx.get('business_ip')
    vp_confirmed = [
        r for r in (vp_doc.get('confirmed_pairs') or ())
        if isinstance(r, dict)
        and r.get('pair_type') == 'LEF_LIBERTY'
        and (r.get('business_ip') is None or r.get('business_ip') == cur_ip)
    ]
    vp_ignored = [
        r for r in (vp_doc.get('ignored_pairs') or ())
        if isinstance(r, dict)
        and r.get('pair_type') == 'LEF_LIBERTY'
        and (r.get('business_ip') is None or r.get('business_ip') == cur_ip)
    ]

    for libkey, libpath, libfact in libs:
        cells = {x['name'] for x in libfact['objects']['cells']}
        if not cells:
            continue
        lib_paths = _target_context_paths(ctx, libkey)

        # Layer 0a: Explicit ignored_pairs from view_pairing.json
        ignored_lef_keys: set[tuple[str, str]] = set()
        for ig_rule in vp_ignored:
            if not _match_view_selector(ig_rule.get('liberty'), libkey[1], lib_paths, allow_all_overlapping=True):
                continue
            for item in lefs:
                if _match_view_selector(ig_rule.get('lef'), item[0][1], lef_ctx_paths[item[0]]):
                    ignored_lef_keys.add(item[0])
                    paired_lef_keys.add(item[0])

        overlapping = [item for item in lefs if (lef_macros[item[0]] & cells) and item[0] not in ignored_lef_keys]
        if not overlapping:
            continue

        # Layer 0b: Explicit confirmed_pairs from view_pairing.json (highest precedence, explicit errors on conflict/drift)
        handled_macros_l0: set[str] = set()
        if vp_confirmed:
            matched_rules = [
                r for r in vp_confirmed
                if _match_view_selector(r.get('liberty'), libkey[1], lib_paths, allow_all_overlapping=True)
            ]
            if matched_rules:
                resolved_by_rule: list[tuple[dict, tuple]] = []
                macro_to_rule_lefs: dict[str, list[tuple[str, str]]] = {}
                for rule in matched_rules:
                    pid = str(rule.get('pair_id') or 'vp_rule')
                    is_all_ov = str((rule.get('liberty') or {}).get('match_by') or '').strip().lower() == 'all_overlapping'
                    pool = overlapping if is_all_ov else [it for it in lefs if it[0] not in ignored_lef_keys]
                    hit_lefs = [
                        it for it in pool
                        if _match_view_selector(rule.get('lef'), it[0][1], lef_ctx_paths[it[0]])
                    ]
                    if not hit_lefs:
                        if not is_all_ov:
                            checks.append({
                                'check_id': 'LEF_LIBERTY_PIN_MATCH',
                                'scope_file_keys': [libkey[1]],
                                'result': 'INCONCLUSIVE',
                                'severity': 'WARNING',
                                'coverage': 'UNKNOWN',
                                'facts_refs': [libpath.name],
                                'detail': f'view_pairing.json 规则 {pid} 指定的 LEF（{(rule.get("lef") or {}).get("value")}）在当前版本未解析或不存在，请核查配对规则',
                                'findings': [{
                                    'view': 'LEF',
                                    'path': str((rule.get('lef') or {}).get('value') or ''),
                                    'object_type': 'VIEW_PAIRING_RULE',
                                    'object_name': pid,
                                    'diff_type': 'STALE_PAIRING_REF',
                                    'detail': f'规则 {pid} 引用了当前未解析或不存在的 LEF',
                                }],
                            })
                        continue
                    # Multiple LEFs hit by the same rule with overlapping macros => config conflict
                    hit_groups = _group_lefs_by_macro_overlap(hit_lefs, lef_macros, cells)
                    for hg in hit_groups:
                        if len(hg) > 1:
                            hg_paths = [it[0][1] for it in hg]
                            for it in hg:
                                paired_lef_keys.add(it[0])
                                handled_macros_l0.update(lef_macros[it[0]] & cells)
                            checks.append({
                                'check_id': 'LEF_LIBERTY_PIN_MATCH',
                                'scope_file_keys': [*hg_paths, libkey[1]],
                                'result': 'INCONCLUSIVE',
                                'severity': 'WARNING',
                                'coverage': 'UNKNOWN',
                                'facts_refs': [it[1].name for it in hg[:6]] + [libpath.name],
                                'detail': f'view_pairing.json 规则 {pid} 同时命中 {len(hg)} 份存在同名 Macro 的 LEF（{"、".join(hg_paths[:4])}），配对不唯一，已拦截执行',
                                'findings': [{
                                    'view': 'LEF',
                                    'path': p,
                                    'object_type': 'VIEW_PAIRING_RULE',
                                    'object_name': pid,
                                    'diff_type': 'PAIRING_CONFIG_CONFLICT',
                                    'detail': f'规则 {pid} 命中多份冲突 LEF',
                                } for p in hg_paths[:10]],
                            })
                            continue
                        it = hg[0]
                        resolved_by_rule.append((rule, it))
                        for m in (lef_macros[it[0]] & cells):
                            macro_to_rule_lefs.setdefault(m, []).append((pid, it[0][1]))

                # Detect cross-rule conflict on the same macro
                conflicted_macros: set[str] = set()
                for m, pairs_list in sorted(macro_to_rule_lefs.items()):
                    uniq_lefs = sorted({lp for _, lp in pairs_list})
                    if len(uniq_lefs) > 1:
                        conflicted_macros.add(m)
                if conflicted_macros:
                    conf_rules = sorted({pid for m in conflicted_macros for pid, _ in macro_to_rule_lefs[m]})
                    conf_lefs = sorted({lp for m in conflicted_macros for _, lp in macro_to_rule_lefs[m]})
                    handled_macros_l0.update(conflicted_macros)
                    checks.append({
                        'check_id': 'LEF_LIBERTY_PIN_MATCH',
                        'scope_file_keys': [*conf_lefs, libkey[1]],
                        'result': 'INCONCLUSIVE',
                        'severity': 'WARNING',
                        'coverage': 'UNKNOWN',
                        'facts_refs': [libpath.name],
                        'detail': f'view_pairing.json 多条规则（{", ".join(conf_rules)}）对同一 Macro（{", ".join(sorted(conflicted_macros)[:4])}）指向不同 LEF，存在配置冲突，已拦截执行',
                        'findings': [{
                            'view': 'LEF',
                            'path': lp,
                            'object_type': 'VIEW_PAIRING_RULE',
                            'object_name': ','.join(conf_rules),
                            'diff_type': 'PAIRING_CONFIG_CONFLICT',
                            'detail': f'多条显式配对规则对同一 Macro 指向不同 LEF',
                        } for lp in conf_lefs[:10]],
                    })

                seen_l0_pairs: set[tuple[str, str]] = set()
                for rule, (lkey, lpath, lfact) in resolved_by_rule:
                    if lef_macros[lkey] & conflicted_macros:
                        paired_lef_keys.add(lkey)
                        continue
                    if (lkey[1], libkey[1]) in seen_l0_pairs:
                        continue
                    seen_l0_pairs.add((lkey[1], libkey[1]))
                    paired_lef_keys.add(lkey)
                    handled_macros_l0.update(lef_macros[lkey] & cells)
                    pid = str(rule.get('pair_id') or 'vp_rule')
                    exp_macros = rule.get('expected_macros')
                    if isinstance(exp_macros, list) and exp_macros:
                        exp_set = {str(m) for m in exp_macros if str(m)}
                        if exp_set and exp_set != lef_macros[lkey]:
                            checks.append({
                                'check_id': 'LEF_LIBERTY_PIN_MATCH',
                                'scope_file_keys': [lkey[1], libkey[1]],
                                'result': 'INCONCLUSIVE',
                                'severity': 'WARNING',
                                'coverage': 'UNKNOWN',
                                'facts_refs': [lpath.name, libpath.name],
                                'detail': f'view_pairing.json 规则 {pid} 期望 Macro 集合 {sorted(exp_set)} 与当前 LEF 实际 Macro {sorted(lef_macros[lkey])} 发生漂移，请复核配对',
                                'findings': [{
                                    'view': 'LEF',
                                    'path': lkey[1],
                                    'object_type': 'VIEW_PAIRING_RULE',
                                    'object_name': pid,
                                    'diff_type': 'PAIRING_MACRO_DRIFT',
                                    'old_value': ','.join(sorted(exp_set)),
                                    'new_value': ','.join(sorted(lef_macros[lkey])),
                                    'detail': f'规则 {pid} 期望 Macro 集合发生漂移',
                                }],
                            })
                            continue
                    a = {**lfact, 'facts_id': lpath.name}
                    b = {**libfact, 'facts_id': libpath.name}
                    res = lef_liberty_pin_match.compare(a, b, lkey[1], libkey[1])
                    res['detail'] = f"{res['detail']}（按 view_pairing.json 规则 {pid} 显式配对）"
                    checks.append(res)

        remaining_overlapping = []
        for item in overlapping:
            if (lef_macros[item[0]] & cells) <= handled_macros_l0:
                paired_lef_keys.add(item[0])
            else:
                remaining_overlapping.append(item)
        if not remaining_overlapping:
            continue

        macro_groups = _group_lefs_by_macro_overlap(remaining_overlapping, lef_macros, cells)

        for group in macro_groups:
            matched_in_group = [item for item in group if lef_macros[item[0]] and lef_macros[item[0]] <= cells]
            if not matched_in_group:
                continue

            disambig_note = ''
            active_candidates = group

            # Layer 1: Shared directory context disambiguation (only when non-empty context uniquely narrows to 1 LEF)
            if len(group) > 1:
                scored = [
                    (context_match_score(lef_ctx_paths[item[0]], lib_paths), item)
                    for item in group
                ]
                best_rank = max(sc[:3] for sc, _ in scored)
                if best_rank[0] > 0:
                    winners = [(sc, item) for sc, item in scored if sc[:3] == best_rank]
                    active_candidates = [item for _, item in winners]
                    if len(winners) == 1:
                        disambig_note = f'（按共享目录上下文 {winners[0][0][3]} 唯一配对）'

            # Single uniquely resolved LEF -> verify cross-directory caution guard, then run exact pin match
            if len(active_candidates) == 1:
                lkey, lpath, lfact = active_candidates[0]
                if not (lef_macros[lkey] and lef_macros[lkey] <= cells):
                    continue
                cand_sc = context_match_score(lef_ctx_paths[lkey], lib_paths)
                better_unparsed = [
                    upath for upath, uctx in unparsed_target_lefs
                    if (usc := context_match_score(uctx, lib_paths))[0] > 0 and usc[:3] > cand_sc[:3]
                ]
                if better_unparsed:
                    paired_lef_keys.add(lkey)
                    sample_u = '、'.join(better_unparsed[:3]) + (f' 等 {len(better_unparsed)} 份' if len(better_unparsed) > 3 else '')
                    checks.append({
                        'check_id': 'LEF_LIBERTY_PIN_MATCH',
                        'scope_file_keys': [lkey[1], libkey[1], *better_unparsed[:4]],
                        'result': 'INCONCLUSIVE',
                        'severity': 'WARNING',
                        'coverage': 'UNKNOWN',
                        'facts_refs': [lpath.name, libpath.name],
                        'detail': f'当前 Liberty 所在目录上下文存在更匹配但未解析的 LEF（{sample_u}），为避免跨目录误配，未与 {lkey[1]} 配对检查',
                        'findings': [
                            {
                                'view': 'LEF',
                                'path': upath,
                                'object_type': 'LEF_FILE',
                                'object_name': upath.rsplit('/', 1)[-1],
                                'diff_type': 'CROSS_DIR_GUARD',
                                'detail': f'与 Liberty {libkey[1]} 目录上下文更匹配，但未成功解析（已拦截跨目录误配至 {lkey[1]}）',
                            }
                            for upath in better_unparsed[:10]
                        ],
                    })
                    continue
                paired_lef_keys.add(lkey)
                a = {**lfact, 'facts_id': lpath.name}
                b = {**libfact, 'facts_id': libpath.name}
                res = lef_liberty_pin_match.compare(a, b, lkey[1], libkey[1])
                if disambig_note:
                    res['detail'] = f"{res['detail']}{disambig_note}"
                checks.append(res)
                continue

            # Still multiple competing LEFs sharing the same Macro(s) for this Liberty
            for item in active_candidates:
                paired_lef_keys.add(item[0])
            pins_same, lef_pin_diffs = _check_cross_lef_signal_consistency(active_candidates, cells)

            # Layer 2: Explicit check_all_variants mode -> verify cross-LEF consistency + every variant against Liberty
            if multi_policy == 'check_all_variants':
                if pins_same is False:
                    checks.append({
                        'check_id': 'LEF_LIBERTY_PIN_MATCH',
                        'scope_file_keys': [item[0][1] for item in active_candidates] + [libkey[1]],
                        'result': 'FAIL',
                        'severity': 'ERROR',
                        'coverage': 'COMPLETE',
                        'facts_refs': [item[1].name for item in active_candidates[:6]] + [libpath.name],
                        'detail': f'同上下文存在 {len(active_candidates)} 份 LEF 变体且其信号 Pin 定义互相冲突：' + '；'.join(lef_pin_diffs[:6]),
                        'findings': [
                            {
                                'view': 'LEF',
                                'path': item[0][1],
                                'object_type': 'LEF_VARIANT',
                                'object_name': item[0][1].rsplit('/', 1)[-1],
                                'diff_type': 'VARIANT_PIN_CONFLICT',
                                'detail': '多份候选 LEF 之间信号 Pin 定义不一致',
                            }
                            for item in active_candidates[:20]
                        ],
                    })
                    continue
                valid_variants = [item for item in active_candidates if lef_macros[item[0]] and lef_macros[item[0]] <= cells]
                if not valid_variants:
                    continue
                lkey0, lpath0, lfact0 = valid_variants[0]
                a = {**lfact0, 'facts_id': lpath0.name}
                b = {**libfact, 'facts_id': libpath.name}
                res = lef_liberty_pin_match.compare(a, b, lkey0[1], libkey[1])
                res['scope_file_keys'] = [item[0][1] for item in valid_variants] + [libkey[1]]
                res['facts_refs'] = [item[1].name for item in valid_variants[:6]] + [libpath.name]
                res['detail'] = f"{res['detail']}（已按 multi_lef_policy=check_all_variants 核验全部 {len(valid_variants)} 份同上下文 LEF 变体，且各变体信号 Pin 定义一致）"
                checks.append(res)
                continue

            # Layer 3: Strict mode -> ONE consolidated INCONCLUSIVE entry per conflict group listing all competing LEFs
            cand_paths = [item[0][1] for item in active_candidates]
            sample_paths = '、'.join(cand_paths[:4]) + (f' 等共 {len(cand_paths)} 份' if len(cand_paths) > 4 else '')
            if pins_same is True:
                hint = '各候选 LEF 信号 Pin 定义一致；如属合法变体，可在单库配置设置 lef_exclude_patterns 或 multi_lef_policy=check_all_variants'
            elif pins_same is False:
                hint = '注意：各候选 LEF 之间信号 Pin 定义存在差异（' + '；'.join(lef_pin_diffs[:3]) + '），请排查冲突 LEF'
            else:
                hint = '无法确认各候选 LEF 的完整信号 Pin 覆盖，请核查 LEF 清单或配置过滤规则'
            checks.append({
                'check_id': 'LEF_LIBERTY_PIN_MATCH',
                'scope_file_keys': [*cand_paths, libkey[1]],
                'result': 'INCONCLUSIVE',
                'severity': 'WARNING',
                'coverage': 'UNKNOWN',
                'facts_refs': [item[1].name for item in active_candidates[:6]] + [libpath.name],
                'detail': f'同一 Liberty 对应 {len(cand_paths)} 份候选 LEF，配对不唯一，未执行检查（候选：{sample_paths}；{hint}）',
                'findings': [
                    {
                        'view': 'LEF',
                        'path': cp,
                        'object_type': 'CANDIDATE_LEF',
                        'object_name': cp.rsplit('/', 1)[-1],
                        'diff_type': 'PIN_CONSISTENT_VARIANT' if pins_same is True else ('VARIANT_PIN_CONFLICT' if pins_same is False else 'AMBIGUOUS_LEF'),
                        'detail': f'与 Liberty {libkey[1]} 共享 Macro 名称（共 {len(cand_paths)} 份候选）',
                    }
                    for cp in cand_paths[:20]
                ],
            })

    # Report any LEF that never matched any Liberty cell
    unparsed_lib_paths = [
        _target_context_paths(ctx, k)
        for k in target_all
        if k[0] == 'LIBERTY' and k not in facts
    ]
    for lkey, lpath, _ in lefs:
        if lkey not in paired_lef_keys:
            has_unparsed_in_ctx = any(
                context_match_score(lef_ctx_paths[lkey], lp)[0] > 0
                for lp in unparsed_lib_paths
            )
            detail = (
                '同目录上下文下存在未解析的 Liberty 文件（可能受筛选或跳过策略影响），本 LEF 未执行信号 Pin 核验'
                if has_unparsed_in_ctx
                else '未找到可配对的 Liberty Cell；无法检查信号 Pin'
            )
            checks.append({
                'check_id': 'LEF_LIBERTY_PIN_MATCH',
                'scope_file_keys': [lkey[1]],
                'result': 'INCONCLUSIVE',
                'coverage': 'UNKNOWN',
                'facts_refs': [lpath.name],
                'detail': detail,
            })
    return {'checks': checks}


def run_lef_macro_diff(ctx):
    """Compare target LEF macros & pins against baseline revision LEF facts."""
    checks, comparisons, changes = [], [], []
    facts = ctx['facts']
    target = ctx['target']
    baseline = ctx['baseline']
    obtain = ctx['obtain']
    for key, (lefpath, leffact) in facts.items():
        if key[0] != 'LEF':
            continue
        previous = baseline.get(key)
        if not previous:
            continue
        try:
            old_rel = previous.get('rel_path') or key[1]
            oldpath, oldfact = obtain('LEF', old_rel, previous)
            old = {**oldfact, 'facts_id': oldpath.name}
            new = {**leffact, 'facts_id': lefpath.name}
            diff = lef_macro_diff.compare(old, new)
            if diff is None:
                raise ValueError('LEF 对比覆盖不足')
            comp_item = {
                'view': 'LEF',
                'path': key[1],
                'baseline_version': previous['version'],
                'version': target[key]['version'],
                'content_status': 'CURRENT_CONTENT_DIFF' if diff else 'CURRENT_CONTENT_MATCH',
                'facts_refs': [oldpath.name, lefpath.name],
            }
            if old_rel != key[1]:
                comp_item['baseline_path'] = old_rel
            comparisons.append(comp_item)
            for item in diff:
                chg_item = {
                    'view': 'LEF',
                    'path': key[1],
                    'baseline_version': previous['version'],
                    'version': target[key]['version'],
                    **item,
                }
                if old_rel != key[1]:
                    chg_item['baseline_path'] = old_rel
                changes.append(chg_item)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            checks.append({
                'check_id': 'LEF_MACRO_DIFF',
                'scope_file_keys': [key[1]],
                'result': 'INCONCLUSIVE',
                'coverage': 'UNKNOWN',
                'facts_refs': [lefpath.name],
                'detail': f'基线解析或比较失败: {exc}',
            })
    if comparisons:
        diff_files = sum(1 for c in comparisons if c.get('content_status') == 'CURRENT_CONTENT_DIFF')
        same_files = len(comparisons) - diff_files
        seen_refs: set[str] = set()
        summary_refs: list[str] = []
        for c in comparisons:
            for ref in c.get('facts_refs') or ():
                if ref and ref not in seen_refs:
                    seen_refs.add(ref)
                    summary_refs.append(ref)
                    if len(summary_refs) >= 20:
                        break
            if len(summary_refs) >= 20:
                break
        detail = (
            f'已完成 {len(comparisons)} 份 LEF 跨版本 Macro/Pin 对比：'
            f'{diff_files} 份存在变化（共 {len(changes)} 项对象/Pin 差异），{same_files} 份内容一致；详见对象与接口差异'
            if diff_files
            else f'已完成 {len(comparisons)} 份 LEF 跨版本 Macro/Pin 对比：全部内容一致，无对象或 Pin 变化'
        )
        def _fmt_num(x):
            return f'{x:g}' if isinstance(x, (int, float)) and not isinstance(x, bool) else str(x)

        def _fmt_diff_val(val, unit=None):
            if isinstance(val, bool):
                return '存在' if val else '无'
            if isinstance(val, (list, tuple)) and len(val) == 2:
                u = f' {unit}' if unit else ''
                return f'{_fmt_num(val[0])}×{_fmt_num(val[1])}{u}'
            return '' if val is None else (f'{_fmt_num(val)} {unit}' if unit else _fmt_num(val))

        diff_findings = []
        for ch in changes[:40]:
            otype = str(ch.get('object_type') or 'MACRO').upper()
            attr = str(ch.get('attribute') or 'CHANGED').upper()
            old_raw = ch.get('old_value')
            new_raw = ch.get('new_value')
            unit = ch.get('unit')
            if attr == 'PRESENCE':
                ch_kind = (f'{otype}_ADDED' if new_raw and not old_raw else f'{otype}_REMOVED')
            elif attr == 'SIZE':
                ch_kind = 'SIZE_CHANGED'
            elif attr == 'DIRECTION':
                ch_kind = 'PIN_DIRECTION_CHANGED'
            else:
                ch_kind = attr
            diff_findings.append({
                'view': 'LEF',
                'path': str(ch.get('path') or ''),
                'object_type': otype,
                'object_name': str(ch.get('object_name') or '—'),
                'diff_type': ch_kind,
                'old_value': _fmt_diff_val(old_raw, unit),
                'new_value': _fmt_diff_val(new_raw, unit),
                'detail': f"{ch.get('baseline_version') or '基线'} → {ch.get('version') or '当前'}：{ch.get('path') or ''}",
            })
        summary_chk = {
            'check_id': 'LEF_MACRO_DIFF',
            'scope_file_keys': [c['path'] for c in comparisons],
            'result': 'PASS',
            'severity': 'INFO',
            'coverage': 'COMPLETE',
            'facts_refs': summary_refs,
            'detail': detail,
        }
        if diff_findings:
            summary_chk['findings'] = diff_findings
        checks.append(summary_chk)
    return {'checks': checks, 'comparisons': comparisons, 'changes': changes}


def run_verilog_partial_diff(ctx):
    """Compare lightweight Verilog module/port observations against baseline."""
    from ai_lib_qor.facts._compat.verilog import diff_verilog_summary
    checks, partial = [], []
    for key, (newpath, newfact) in ctx['facts'].items():
        view, path = key
        previous = ctx['baseline'].get(key)
        if view != 'VERILOG' or not previous:
            continue
        try:
            old_rel = previous.get('rel_path') or path
            oldpath, oldfact = ctx['obtain'](view, old_rel, previous)
            convert = lambda f: {'modules': {x['name']: x for x in f['objects']['modules']}}
            delta = diff_verilog_summary(convert(oldfact), convert(newfact))['module_changes']
            differences = {k: v for k, v in delta.items() if v}
            p_item = {
                'view': view,
                'path': path,
                'baseline_version': previous['version'],
                'version': ctx['target'][key]['version'],
                'coverage': 'PARTIAL',
                'differences': differences,
                'facts_refs': [oldpath.name, newpath.name],
                'note': '仅比较轻量解析到的模块端口或子电路引脚；不代表完整网表一致',
            }
            if old_rel != path:
                p_item['baseline_path'] = old_rel
            partial.append(p_item)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            checks.append({
                'check_id': 'VERILOG_PARTIAL_DIFF',
                'scope_file_keys': [path],
                'result': 'INCONCLUSIVE',
                'coverage': 'UNKNOWN',
                'facts_refs': [newpath.name],
                'detail': f'基线解析或比较失败: {exc}',
            })
    return {'checks': checks, 'partial_comparisons': partial}


def run_netlist_partial_diff(ctx):
    """Compare lightweight CDL/SPICE subcircuit observations against baseline."""
    from ai_lib_qor.facts._compat.cdl import diff_cdl_summary
    checks, partial = [], []
    for key, (newpath, newfact) in ctx['facts'].items():
        view, path = key
        previous = ctx['baseline'].get(key)
        if view not in ('CDL', 'SPICE') or not previous:
            continue
        try:
            old_rel = previous.get('rel_path') or path
            oldpath, oldfact = ctx['obtain'](view, old_rel, previous)
            convert = lambda f: {'subckts': {x['name']: x for x in f['objects']['subcircuits']}}
            delta = diff_cdl_summary(convert(oldfact), convert(newfact))['subckt_changes']
            differences = {k: v for k, v in delta.items() if v}
            p_item = {
                'view': view,
                'path': path,
                'baseline_version': previous['version'],
                'version': ctx['target'][key]['version'],
                'coverage': 'PARTIAL',
                'differences': differences,
                'facts_refs': [oldpath.name, newpath.name],
                'note': '仅比较轻量解析到的模块端口或子电路引脚；不代表完整网表一致',
            }
            if old_rel != path:
                p_item['baseline_path'] = old_rel
            partial.append(p_item)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            checks.append({
                'check_id': view + '_PARTIAL_DIFF',
                'scope_file_keys': [path],
                'result': 'INCONCLUSIVE',
                'coverage': 'UNKNOWN',
                'facts_refs': [newpath.name],
                'detail': f'基线解析或比较失败: {exc}',
            })
    return {'checks': checks, 'partial_comparisons': partial}


PATH_CHECK_PLUGINS = {
    'LEF_LIBERTY_PIN_MATCH': run_lef_liberty_pin_match,
    'LEF_MACRO_DIFF': run_lef_macro_diff,
    'LIBERTY_INTERFACE_DIFF': run_liberty_interface_diff,
    'VERILOG_PARTIAL_DIFF': run_verilog_partial_diff,
    'NETLIST_PARTIAL_DIFF': run_netlist_partial_diff,
    'LIB_DB_PAIRING': run_lib_db_pairing,
    'LIBERTY_CORNER_COVERAGE': run_liberty_corner_coverage,
    'PVT_RC_CORNER_DIFF': run_pvt_rc_corner_diff,
}

PATH_CHECK_PLUGIN_META = {
    'LEF_LIBERTY_PIN_MATCH': {
        'version': '1.1',
        'title': 'LEF / Liberty 信号 Pin 一致性',
        'description': 'LEF/Liberty 信号 Pin 一致性核验（支持同金属层栈目录消歧与多变体策略）',
        'required_views': ('LEF', 'LIBERTY'),
        'requires_baseline': False,
        'needs_facts': True,
        'category': 'FACTS',
        'param_schema': [
            {
                'key': 'multi_lef_policy',
                'label': '同目录多 LEF 变体策略',
                'type': 'select',
                'default': 'strict',
                'options': [
                    {'value': 'strict', 'label': '严格模式 (strict)：无法唯一配对时判无法判定'},
                    {'value': 'check_all_variants', 'label': '逐变体核验 (check_all_variants)：逐个 LEF 分别比对'},
                ],
                'help': '当同一金属层栈目录下存在多个候选 LEF 文件时的处理方式。',
            },
            {
                'key': 'lef_include_patterns',
                'label': '仅纳入匹配的 LEF（逗号或换行分隔 glob）',
                'type': 'string_list',
                'default': [],
                'placeholder': '如 *main*.lef, *phy*.lef',
                'help': '留空表示不限制；填写后仅对匹配路径的 LEF 执行配对。',
            },
            {
                'key': 'lef_exclude_patterns',
                'label': '排除匹配的 LEF（逗号或换行分隔 glob）',
                'type': 'string_list',
                'default': [],
                'placeholder': '如 *antenna*, *dummy*, *tech*',
                'help': '常用于排除天线/辅助 LEF 变体，消除无法判定干扰。',
            },
        ],
    },
    'LEF_MACRO_DIFF': {
        'version': '1.0',
        'title': 'LEF Macro 跨版本对比',
        'description': 'LEF Macro SIZE 与 Pin 跨版本对比',
        'required_views': ('LEF',),
        'requires_baseline': True,
        'needs_facts': True,
        'category': 'DIFF',
        'param_schema': [],
    },
    'LIBERTY_INTERFACE_DIFF': {
        'version': '1.0',
        'title': 'Liberty 跨版本接口对比',
        'description': '跨版本 .lib Cell/Pin 接口对比（区分接口变化与仅时序/功耗/注释变化；PARTIAL）',
        'required_views': ('LIBERTY',),
        'requires_baseline': True,
        'needs_facts': True,
        'category': 'DIFF',
        'param_schema': [],
    },
    'VERILOG_PARTIAL_DIFF': {
        'version': '1.0',
        'title': 'Verilog 模块端口对比',
        'description': 'Verilog 轻量模块端口对比（PARTIAL）',
        'required_views': ('VERILOG',),
        'requires_baseline': True,
        'needs_facts': True,
        'category': 'DIFF',
        'param_schema': [],
    },
    'NETLIST_PARTIAL_DIFF': {
        'version': '1.0',
        'title': 'CDL / SPICE 子电路对比',
        'description': 'CDL/SPICE 轻量子电路引脚对比（PARTIAL）',
        'required_views': ('CDL', 'SPICE'),
        'requires_baseline': True,
        'needs_facts': True,
        'category': 'DIFF',
        'param_schema': [],
    },
    'LIB_DB_PAIRING': {
        'version': '1.1',
        'title': '.lib 与 .db 双向配对核验',
        'description': '有效版本 / NL 快照 .lib 与 .db 双向对应核验（清单级，支持多金属层栈自动上下文配对）',
        'required_views': ('LIBERTY', 'DB'),
        'requires_baseline': False,
        'needs_facts': False,
        'category': 'MANIFEST',
        'param_schema': [
            {
                'key': 'match_scope',
                'label': '配对键范围',
                'type': 'select',
                'default': 'auto',
                'options': [
                    {'value': 'auto', 'label': '自动 (auto)：多目录自动按同金属层栈上下文配对'},
                    {'value': 'context_basename', 'label': '同层栈上下文 + 文件名 (context_basename)'},
                    {'value': 'basename', 'label': '仅按文件名 (basename)'},
                    {'value': 'relative_path', 'label': '严格相对路径 (relative_path)'},
                ],
                'help': '零读取 .db 二进制内容，仅基于清单路径核验一一对应。',
            },
            {
                'key': 'require_db',
                'label': '无 .db 文件时强制报错',
                'type': 'bool',
                'default': False,
                'help': '开启后，存在 .lib 但完全缺少 .db 文件时判失败。',
            },
            {
                'key': 'strict_orphan_db',
                'label': '存在独立 .db（无对应 .lib）时判失败',
                'type': 'bool',
                'default': False,
                'help': '默认关闭（仅做提示供设计确认，因为部分目录的 .db 天然无对应 .lib）；开启后才判失败。',
            },
            {
                'key': 'case_sensitive',
                'label': '文件名区分大小写',
                'type': 'bool',
                'default': False,
                'help': '默认忽略文件名大小写进行配对。',
            },
            {
                'key': 'ignore_patterns',
                'label': '忽略配对的文件 glob',
                'type': 'string_list',
                'default': [],
                'placeholder': '如 *test*.lib, *dummy*.db',
                'help': '匹配这些模式的文件不参与 .lib/.db 配对检查。',
            },
            {
                'key': 'strip_suffixes',
                'label': '剥离压缩/公共后缀',
                'type': 'string_list',
                'default': ['.gz'],
                'placeholder': '如 .gz, .bz2',
                'help': '配对前先剥离的公共扩展后缀（默认 .gz）。',
            },
            {
                'key': 'lib_suffix_trim',
                'label': '.lib 名称尾缀裁剪',
                'type': 'string_list',
                'default': [],
                'placeholder': '如 _ccs, _nldm',
                'help': '配对时从 .lib 主干末尾裁剪的可选后缀列表。',
            },
            {
                'key': 'db_suffix_trim',
                'label': '.db 名称尾缀裁剪',
                'type': 'string_list',
                'default': [],
                'placeholder': '如 _ccs, _nldm',
                'help': '配对时从 .db 主干末尾裁剪的可选后缀列表。',
            },
            {
                'key': 'incremental_partial_as_review',
                'label': '增量部分交付降级为待复核',
                'type': 'bool',
                'default': True,
                'help': '增量版本中仅交付部分 .lib/.db 时，将缺失对端记为提示/复核而非硬失败。',
            },
        ],
    },
    'LIBERTY_CORNER_COVERAGE': {
        'version': '1.0',
        'title': 'Liberty Corner 完备性验收',
        'description': 'Liberty Corner 完备性验收（按 IP → Group → Corner 关键词表核验）',
        'required_views': ('LIBERTY',),
        'requires_baseline': False,
        'needs_facts': False,
        'category': 'MANIFEST',
        'param_schema': [
            {
                'key': 'table_file',
                'label': '验收表路径（相对工作目录）',
                'type': 'string',
                'default': 'corner_acceptance.json',
                'placeholder': 'corner_acceptance.json',
                'help': '默认读取工作目录下的 corner_acceptance.json，可直接在「全局检查策略」中可视化维护。',
            },
            {
                'key': 'fail_on_unmapped_ip',
                'label': '未在验收表中映射的 IP 判失败',
                'type': 'bool',
                'default': False,
                'help': '默认未映射 IP 判无法判定；开启后直接判失败。',
            },
        ],
    },
    'PVT_RC_CORNER_DIFF': {
        'version': '1.0',
        'title': 'PVT / RC Corner 跨版本增删对比',
        'description': '跨版本 .lib/.db PVT 与 RC Corner 集合增删与配对退化核验（清单级，零磁盘读取）',
        'required_views': ('LIBERTY', 'DB'),
        'requires_baseline': True,
        'needs_facts': False,
        'category': 'MANIFEST',
        'param_schema': [
            {
                'key': 'fail_on_removed_corner',
                'label': '相对基线缺失 Corner 时判失败',
                'type': 'bool',
                'default': True,
                'help': '开启后，本版相比基线少交付任何 PVT/RC Corner 直接判失败；关闭则判无法判定。',
            },
            {
                'key': 'fail_on_pairing_regression',
                'label': 'LIB+DB 配对退化时判失败',
                'type': 'bool',
                'default': True,
                'help': '开启后，基线 LIB+DB 齐全但本版退化为仅 .lib 或仅 .db 时判失败。',
            },
        ],
    },
}


def register_path_plugin(
    name,
    handler,
    *,
    version='1.0',
    title='',
    description='',
    required_views=(),
    requires_baseline=False,
    needs_facts=True,
    category='FACTS',
    param_schema=None,
    registry=PATH_CHECK_PLUGINS,
):
    if not isinstance(name, str) or not name.strip():
        raise ValueError('检查插件名称无效')
    if not callable(handler):
        raise ValueError('检查插件必须可调用')
    if not isinstance(version, str) or not version.strip():
        raise ValueError('检查插件版本号无效')
    registry[name] = handler
    if registry is PATH_CHECK_PLUGINS:
        PATH_CHECK_PLUGIN_META[name] = {
            'version': version.strip(),
            'title': (title or description or name).strip(),
            'description': description or name,
            'required_views': tuple(str(v).upper() for v in required_views),
            'requires_baseline': bool(requires_baseline),
            'needs_facts': bool(needs_facts),
            'category': str(category or 'FACTS').upper(),
            'param_schema': list(param_schema) if isinstance(param_schema, (list, tuple)) else [],
        }


def evaluate_check_verdict(report: dict) -> dict:
    """Single canonical quality verdict for CheckResult across check list, detail page/API, and Excel."""
    if not isinstance(report, dict):
        return {
            'code': 'PARTIAL',
            'cls': 'tag-partial',
            'text': '未执行有效检查 / 无结论',
            'failed_checks': 0,
            'inconclusive_checks': 0,
            'failed_files': 0,
        }
    summary = report.get('summary') or {}
    checks = report.get('checks') or []
    comparisons = report.get('comparisons') or []
    partial_comparisons = report.get('partial_comparisons') or []
    comparison_count = int(report.get('comparison_count', 0) or 0)

    fc = max(
        int(summary.get('failed_checks', 0) or 0),
        sum(1 for c in checks if isinstance(c, dict) and c.get('result') == 'FAIL'),
    )
    ic = max(
        int(summary.get('inconclusive_checks', 0) or 0),
        sum(1 for c in checks if isinstance(c, dict) and c.get('result') == 'INCONCLUSIVE'),
    )
    ff = int(summary.get('failed_files', 0) or 0)
    run_state = report.get('state', 'UNKNOWN')

    has_executed_rules = bool(checks or comparisons or partial_comparisons or comparison_count > 0)
    tooling = report.get('tooling') or {}
    plugin_cov = tooling.get('plugin_coverage') if isinstance(tooling, dict) else None
    has_not_executed_plugin = isinstance(plugin_cov, dict) and any(v == 'NOT_EXECUTED' for v in plugin_cov.values())

    if fc > 0 or ff > 0 or run_state == 'FAILED':
        code, cls, text = 'FAIL', 'tag-failed', '质检失败'
    elif not has_executed_rules:
        code, cls, text = 'PARTIAL', 'tag-partial', '未执行有效检查 / 无结论'
    elif run_state != 'SUCCEEDED' or ic > 0 or has_not_executed_plugin:
        code, cls, text = 'PARTIAL', 'tag-partial', '部分覆盖 / 无结论'
    else:
        code, cls, text = 'SCOPE_PASS', 'tag-new', '已覆盖范围通过'

    return {
        'code': code,
        'cls': cls,
        'text': text,
        'failed_checks': fc,
        'inconclusive_checks': ic,
        'failed_files': ff,
    }


def plugin_versions(names=None, *, registry=PATH_CHECK_PLUGINS):
    """Return {plugin_name: version} for tooling freshness tracking."""
    target = list(registry.keys()) if names is None else list(names)
    out = {}
    for name in target:
        if name not in registry:
            continue
        meta = PATH_CHECK_PLUGIN_META.get(name, {}) if registry is PATH_CHECK_PLUGINS else {}
        ver = meta.get('version') or getattr(registry[name], 'plugin_version', None) or '1.0'
        out[name] = str(ver)
    return out


def list_path_plugins(*, registry=PATH_CHECK_PLUGINS):
    out = []
    for name in registry:
        meta = PATH_CHECK_PLUGIN_META.get(name, {}) if registry is PATH_CHECK_PLUGINS else {}
        out.append({
            'name': name,
            'version': meta.get('version') or '1.0',
            'title': meta.get('title') or meta.get('description') or name,
            'description': meta.get('description') or name,
            'required_views': list(meta.get('required_views') or ()),
            'requires_baseline': bool(meta.get('requires_baseline', False)),
            'needs_facts': bool(meta.get('needs_facts', True)),
            'category': meta.get('category') or 'FACTS',
            'param_schema': list(meta.get('param_schema') or ()),
        })
    return out


def resolve_path_plugins(names=None, *, registry=PATH_CHECK_PLUGINS):
    if names is None:
        return list(registry.items())
    if not isinstance(names, (list, tuple)) or not names:
        raise ValueError('插件列表不能为空')
    if len(names) != len(set(names)):
        raise ValueError('检查插件名称重复')
    unknown = [n for n in names if n not in registry]
    if unknown:
        raise ValueError('未注册的路径式检查插件: ' + ', '.join(unknown))
    return [(n, registry[n]) for n in names]


def describe_check_note(
    plugin_names,
    *,
    parsed_views=(),
    partial_views=(),
    not_checked_views=(),
    plugin_coverage=None,
    registry=PATH_CHECK_PLUGINS,
):
    """Build a truthful coverage boundary note dynamically from active plugins, actual coverage, and parsed views."""
    def _desc(name):
        meta = PATH_CHECK_PLUGIN_META.get(name, {}) if registry is PATH_CHECK_PLUGINS else {}
        return meta.get('description') or name

    if isinstance(plugin_coverage, dict):
        executed = [_desc(n) for n in plugin_names if plugin_coverage.get(n) == 'EXECUTED']
        not_executed = [_desc(n) for n in plugin_names if plugin_coverage.get(n) == 'NOT_EXECUTED']
    else:
        executed = [_desc(n) for n in plugin_names]
        not_executed = []

    parts = [f"已执行检查插件：{'、'.join(executed) if executed else '无'}"]
    if not_executed:
        parts.append(f"未执行检查插件：{'、'.join(not_executed)}")
    if partial_views:
        parts.append(f"{'/'.join(sorted(partial_views))} 仅轻量部分解析（PARTIAL）")
    if not_checked_views:
        parts.append(f"{'/'.join(sorted(not_checked_views))} 等视图暂未检查（NOT_CHECKED）")
    elif not parsed_views:
        parts.append('本次未解析到受支持视图')
    parts.append('当前来源对比不证明历史交付字节一致，检查通过不代表整库全量通过或人工采纳。')
    return '；'.join(parts)


def run_path_plugins(ctx, plugins=None, *, registry=PATH_CHECK_PLUGINS):
    resolved = resolve_path_plugins(plugins, registry=registry)
    executed_names = [name for name, _ in resolved]
    merged = {
        'checks': [],
        'comparisons': [],
        'partial_comparisons': [],
        'changes': [],
        'plugins_executed': executed_names,
        'plugin_versions': plugin_versions(executed_names, registry=registry),
        'plugin_produced': {},
    }
    for name, fn in resolved:
        out = fn(ctx) or {}
        produced = False
        for key in ('checks', 'comparisons', 'partial_comparisons', 'changes'):
            items = out.get(key)
            if items:
                merged[key].extend(items)
                if key in ('checks', 'comparisons', 'partial_comparisons'):
                    produced = True
        merged['plugin_produced'][name] = produced
    return merged
