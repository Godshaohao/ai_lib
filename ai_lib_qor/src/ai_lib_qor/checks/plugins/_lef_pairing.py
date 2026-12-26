"""Directory-context and explicit-rule pairing helpers for LEF <-> Liberty pin matching."""
from ._path_context import context_match_score, extract_dir_context_key, matches_any_pattern


def target_context_paths(ctx: dict, key: tuple[str, str]) -> list[str]:
    """Return both canonical RAW relative path and optional Formal NL link_path for context matching."""
    paths = [key[1]]
    entry = (ctx.get('target') or {}).get(key)
    if isinstance(entry, dict) and entry.get('link_path'):
        lp = str(entry['link_path'])
        if lp not in paths:
            paths.append(lp)
    return paths


def check_cross_lef_signal_consistency(
    candidates: list[tuple],
    target_cells: set[str],
    extract_signal_pins_fn,
) -> tuple[bool | None, list[str]]:
    """Verify whether competing candidate LEFs define identical signal pins for their shared overlapping macros."""
    extracted = []
    macro_counts: dict[str, int] = {}
    for key, _, leffact in candidates:
        pins_map = extract_signal_pins_fn(leffact)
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


def group_lefs_by_macro_overlap(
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


def match_view_selector(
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
            if key == val_low or ('::' not in val_low and base == val_low):
                return True
    return False


def run_lef_liberty_pin_match(ctx, *, compare_fn, extract_signal_pins_fn):
    """Cross-check LEF Macro signal pins against Liberty Cell pins with cautious directory-aware pairing."""
    checks = []
    facts = ctx['facts']
    params = (ctx.get('plugin_params') or {}).get('LEF_LIBERTY_PIN_MATCH') or {}
    inc_pats = [str(p) for p in (params.get('lef_include_patterns') or []) if str(p).strip()]
    exc_pats = [str(p) for p in (params.get('lef_exclude_patterns') or []) if str(p).strip()]
    multi_policy = str(params.get('multi_lef_policy') or 'strict').strip().lower()
    if multi_policy not in ('strict', 'check_all_variants'):
        multi_policy = 'strict'
    check_pg_pins = bool(params.get('check_pg_pins', False))
    lib_filter = ctx.get('liberty_filter') if isinstance(ctx.get('liberty_filter'), dict) else {}
    _sk = lib_filter.get('skipped')
    sampled_out_libs = (len(_sk) if isinstance(_sk, (list, tuple, set)) else int(_sk or 0)) if lib_filter.get('applied') else 0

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
        ctx_paths = target_context_paths(ctx, item[0])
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
        ctx_paths = target_context_paths(ctx, k)
        if inc_pats and not any(matches_any_pattern(cp, inc_pats) for cp in ctx_paths):
            continue
        if exc_pats and any(matches_any_pattern(cp, exc_pats) for cp in ctx_paths):
            continue
        unparsed_target_lefs.append((k[1], ctx_paths))

    lef_macros = {
        key: {x['name'] for x in f['objects']['macros']}
        for key, _, f in lefs
    }
    lef_ctx_paths = {key: target_context_paths(ctx, key) for key, _, _ in lefs}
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
        lib_paths = target_context_paths(ctx, libkey)

        ignored_lef_keys: set[tuple[str, str]] = set()
        for ig_rule in vp_ignored:
            if not match_view_selector(ig_rule.get('liberty'), libkey[1], lib_paths, allow_all_overlapping=True):
                continue
            for item in lefs:
                if match_view_selector(ig_rule.get('lef'), item[0][1], lef_ctx_paths[item[0]]):
                    ignored_lef_keys.add(item[0])
                    paired_lef_keys.add(item[0])

        overlapping = [item for item in lefs if (lef_macros[item[0]] & cells) and item[0] not in ignored_lef_keys]
        if not overlapping:
            continue

        handled_macros_l0: set[str] = set()
        if vp_confirmed:
            matched_rules = [
                r for r in vp_confirmed
                if match_view_selector(r.get('liberty'), libkey[1], lib_paths, allow_all_overlapping=True)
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
                        if match_view_selector(rule.get('lef'), it[0][1], lef_ctx_paths[it[0]])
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
                    hit_groups = group_lefs_by_macro_overlap(hit_lefs, lef_macros, cells)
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
                            'detail': '多条显式配对规则对同一 Macro 指向不同 LEF',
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
                    res = compare_fn(a, b, lkey[1], libkey[1], check_pg_pins=check_pg_pins, sampled_out_libs=sampled_out_libs)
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

        macro_groups = group_lefs_by_macro_overlap(remaining_overlapping, lef_macros, cells)

        for group in macro_groups:
            matched_in_group = [item for item in group if lef_macros[item[0]] and lef_macros[item[0]] <= cells]
            if not matched_in_group:
                continue

            disambig_note = ''
            active_candidates = group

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
                res = compare_fn(a, b, lkey[1], libkey[1], check_pg_pins=check_pg_pins, sampled_out_libs=sampled_out_libs)
                if disambig_note:
                    res['detail'] = f"{res['detail']}{disambig_note}"
                checks.append(res)
                continue

            for item in active_candidates:
                paired_lef_keys.add(item[0])
            pins_same, lef_pin_diffs = check_cross_lef_signal_consistency(active_candidates, cells, extract_signal_pins_fn)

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
                res = compare_fn(a, b, lkey0[1], libkey[1], check_pg_pins=check_pg_pins, sampled_out_libs=sampled_out_libs)
                res['scope_file_keys'] = [item[0][1] for item in valid_variants] + [libkey[1]]
                res['facts_refs'] = [item[1].name for item in valid_variants[:6]] + [libpath.name]
                res['detail'] = f"{res['detail']}（已按 multi_lef_policy=check_all_variants 核验全部 {len(valid_variants)} 份同上下文 LEF 变体，且各变体信号 Pin 定义一致）"
                checks.append(res)
                continue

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

    unparsed_lib_paths = [
        target_context_paths(ctx, k)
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
