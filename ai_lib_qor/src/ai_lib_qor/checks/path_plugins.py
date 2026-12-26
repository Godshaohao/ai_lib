"""Pluggable QoR check plugin registry, declarative PLUGIN_SPEC queries, and canonical VerdictVM."""
from .plugins import BUILTIN_PLUGIN_SPECS
from .plugins._shared_params import TONE_TO_CSS_CLASS
from .plugins.lef_liberty_pin_match import run_lef_liberty_pin_match
from .plugins.lef_macro_diff import run_lef_macro_diff
from .plugins.lib_db_pairing import run_lib_db_pairing
from .plugins.liberty_corner_coverage import run_liberty_corner_coverage
from .plugins.liberty_interface_diff import run_liberty_interface_diff
from .plugins.netlist_partial_diff import run_netlist_partial_diff
from .plugins.pvt_rc_corner_diff import run_pvt_rc_corner_diff
from .plugins.verilog_partial_diff import run_verilog_partial_diff

__all__ = [
    'PATH_CHECK_PLUGINS',
    'PATH_CHECK_PLUGIN_META',
    'RULE_CATEGORY_ZH',
    'EXTRA_RULE_TITLES',
    'EXTRA_DIFF_TYPES',
    'PLUGIN_DIFF_TYPE_ZH',
    'TONE_TO_CSS_CLASS',
    'VERDICT_TONE_DEFAULTS',
    'canonical_rule_title',
    'register_path_plugin',
    'build_verdict_vm',
    'evaluate_check_verdict',
    'plugin_versions',
    'list_path_plugins',
    'resolve_path_plugins',
    'describe_check_note',
    'run_path_plugins',
    'get_plugin_meta',
    'diff_type_meta',
    'diff_type_label',
    'diff_type_tone',
    'diff_type_css_class',
    'is_hint_diff_type',
    'featured_timeline_plugins',
    'plugin_for_partial_view',
    'plugins_by_excel_diff_mode',
    'run_plugin_preflights',
    'run_lef_liberty_pin_match',
    'run_lef_macro_diff',
    'run_liberty_interface_diff',
    'run_verilog_partial_diff',
    'run_netlist_partial_diff',
    'run_lib_db_pairing',
    'run_liberty_corner_coverage',
    'run_pvt_rc_corner_diff',
]

RULE_CATEGORY_ZH: dict[str, str] = {
    'MANIFEST': '文件清单检查',
    'FACTS': '内容解析检查',
    'DIFF': '跨版本对比',
}

EXTRA_RULE_TITLES: dict[str, str] = {
    'FORMAL_SNAPSHOT_LINK_CONFLICT': 'Formal 快照软链冲突核验',
}

# Non-plugin diff_type codes (Formal link integrity & generic fallback attributes)
EXTRA_DIFF_TYPES: dict[str, dict] = {
    'VERSION_CONFLICT': {'label_zh': '跨版本软链冲突', 'tone': 'fail', 'is_blocker': True, 'nature': 'defect'},
    'DUPLICATE_ALIAS': {'label_zh': '重复别名链接', 'tone': 'warn', 'is_blocker': False, 'nature': 'defect'},
    'DUPLICATE_TARGET': {'label_zh': '重复链接冲突', 'tone': 'warn', 'is_blocker': False, 'nature': 'defect'},
    'INFO': {'label_zh': '提示', 'tone': 'info', 'is_blocker': False, 'is_hint': True, 'nature': 'info'},
}

# Canonical status/verdict -> (canonical_code, tone, default_label_zh)
# Covers both current check_result.path.v1 verdicts and future Sign-off Checklist states (Section 5).
VERDICT_TONE_DEFAULTS: dict[str, tuple[str, str, str]] = {
    'SCOPE_PASS': ('SCOPE_PASS', 'ok', '已覆盖范围通过'),
    'PASS': ('PASS', 'ok', '通过'),
    'FAIL': ('FAIL', 'fail', '质检失败'),
    'PARTIAL': ('PARTIAL', 'warn', '部分覆盖 / 无结论'),
    'INCONCLUSIVE': ('INCONCLUSIVE', 'warn', '无法判定'),
    'UNCHECKED': ('UNCHECKED', 'muted', '尚未检查'),
    'NOT_CHECKED': ('UNCHECKED', 'muted', '尚未检查'),
    'CORRUPT': ('CORRUPT', 'fail', '报告损坏'),
    # Reserved future checklist / side-evidence / AI-assisted states (zero runtime cost today)
    'NA': ('NA', 'muted', '不适用'),
    'NOT_APPLICABLE': ('NA', 'muted', '不适用'),
    'PENDING_INPUT': ('PENDING_INPUT', 'info', '待人工提供'),
    'PENDING_AI': ('PENDING_AI', 'info', '待 AI 抽取'),
    'AI_UNVERIFIED': ('AI_UNVERIFIED', 'warn', 'AI 已提·待复核'),
    'INFO_EXTRACTED': ('INFO_EXTRACTED', 'info', '已提取属性'),
}

PATH_CHECK_PLUGINS: dict = {}
PATH_CHECK_PLUGIN_META: dict[str, dict] = {}
PLUGIN_DIFF_TYPE_ZH: dict[str, str] = {}


def _normalize_diff_types(raw_diff_types: dict | None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not isinstance(raw_diff_types, dict):
        return out
    for code, spec in raw_diff_types.items():
        key = str(code or '').strip().upper()
        if not key:
            continue
        if isinstance(spec, str):
            out[key] = {'label_zh': spec, 'tone': 'warn', 'is_blocker': False, 'is_hint': False, 'nature': 'defect'}
        elif isinstance(spec, dict):
            tone = str(spec.get('tone') or 'warn').strip().lower()
            if tone not in TONE_TO_CSS_CLASS:
                tone = 'warn'
            out[key] = {
                'label_zh': str(spec.get('label_zh') or key),
                'tone': tone,
                'is_blocker': bool(spec.get('is_blocker', tone == 'fail')),
                'is_hint': bool(spec.get('is_hint', False)),
                'nature': str(spec.get('nature') or 'defect'),
            }
    return out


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
    diff_types=None,
    timeline_featured=False,
    timeline_priority=100,
    timeline_key='',
    surface_in_change_brief=False,
    change_brief_default_view='',
    change_brief_always_current=False,
    partial_diff_views=(),
    excel_diff_mode='findings',
    blocker_group=None,
    scope_display=None,
    ui_hints=None,
    preflight_hook=None,
    preflight_slot='',
    execution_mode='deterministic',
    side_artifact_slots=(),
    applicability=None,
    output_kind='gate',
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
        norm_dt = _normalize_diff_types(diff_types)
        PATH_CHECK_PLUGIN_META[name] = {
            'version': version.strip(),
            'title': (title or description or name).strip(),
            'description': description or name,
            'required_views': tuple(str(v).upper() for v in required_views),
            'requires_baseline': bool(requires_baseline),
            'needs_facts': bool(needs_facts),
            'category': str(category or 'FACTS').upper(),
            'param_schema': list(param_schema) if isinstance(param_schema, (list, tuple)) else [],
            'diff_types': norm_dt,
            'timeline_featured': bool(timeline_featured),
            'timeline_priority': int(timeline_priority),
            'timeline_key': str(timeline_key or ''),
            'surface_in_change_brief': bool(surface_in_change_brief),
            'change_brief_default_view': str(change_brief_default_view or '').upper(),
            'change_brief_always_current': bool(change_brief_always_current),
            'partial_diff_views': tuple(str(v).upper() for v in (partial_diff_views or ())),
            'excel_diff_mode': str(excel_diff_mode or 'findings'),
            'blocker_group': dict(blocker_group) if isinstance(blocker_group, dict) else {},
            'scope_display': dict(scope_display) if isinstance(scope_display, dict) else {},
            'ui_hints': dict(ui_hints) if isinstance(ui_hints, dict) else {},
            'preflight_hook': preflight_hook if callable(preflight_hook) else None,
            'preflight_slot': str(preflight_slot or ''),
            'execution_mode': str(execution_mode or 'deterministic'),
            'side_artifact_slots': tuple(str(s) for s in (side_artifact_slots or ())),
            'applicability': dict(applicability) if isinstance(applicability, dict) else {},
            'output_kind': str(output_kind or 'gate'),
        }
        for dt_code, dt_info in norm_dt.items():
            PLUGIN_DIFF_TYPE_ZH.setdefault(dt_code, dt_info['label_zh'])


def _bootstrap_builtin_plugins() -> None:
    for spec in BUILTIN_PLUGIN_SPECS:
        kw = {k: v for k, v in spec.items() if k not in ('name', 'handler')}
        register_path_plugin(spec['name'], spec['handler'], **kw)
    for dt_code, dt_info in EXTRA_DIFF_TYPES.items():
        PLUGIN_DIFF_TYPE_ZH.setdefault(dt_code, dt_info['label_zh'])


_bootstrap_builtin_plugins()


def get_plugin_meta(rule_id: str) -> dict:
    """Return full declarative metadata dict for a registered plugin (or empty dict)."""
    return PATH_CHECK_PLUGIN_META.get(str(rule_id or '').strip(), {})


def diff_type_meta(diff_type: str, *, rule_id: str = '') -> dict:
    """Resolve declarative diff_type metadata from active plugin specs first, then EXTRA_DIFF_TYPES."""
    code = str(diff_type or '').strip().upper()
    if not code:
        return {'label_zh': '异常项', 'tone': 'warn', 'is_blocker': False, 'is_hint': False, 'nature': 'defect'}
    if rule_id:
        pmeta = PATH_CHECK_PLUGIN_META.get(rule_id) or {}
        dt_map = pmeta.get('diff_types') or {}
        if code in dt_map:
            return dt_map[code]
    for pmeta in PATH_CHECK_PLUGIN_META.values():
        dt_map = pmeta.get('diff_types') or {}
        if code in dt_map:
            return dt_map[code]
    if code in EXTRA_DIFF_TYPES:
        return EXTRA_DIFF_TYPES[code]
    lbl = PLUGIN_DIFF_TYPE_ZH.get(code) or code
    return {'label_zh': lbl, 'tone': 'warn', 'is_blocker': False, 'is_hint': False, 'nature': 'defect'}


def diff_type_label(diff_type: str, fallback: str = '异常项', *, rule_id: str = '') -> str:
    code = str(diff_type or '').strip().upper()
    if not code:
        return fallback
    return str(diff_type_meta(code, rule_id=rule_id).get('label_zh') or fallback)


def diff_type_tone(diff_type: str, *, rule_id: str = '') -> str:
    return str(diff_type_meta(diff_type, rule_id=rule_id).get('tone') or 'warn')


def diff_type_css_class(diff_type: str, *, rule_id: str = '') -> str:
    tone = diff_type_tone(diff_type, rule_id=rule_id)
    return TONE_TO_CSS_CLASS.get(tone, 'tag-partial')


def is_hint_diff_type(diff_type: str, *, rule_id: str = '') -> bool:
    return bool(diff_type_meta(diff_type, rule_id=rule_id).get('is_hint', False))


def featured_timeline_plugins() -> list[dict]:
    """Return plugins declared as `timeline_featured=True`, sorted by `timeline_priority`."""
    items = []
    for name, meta in PATH_CHECK_PLUGIN_META.items():
        if meta.get('timeline_featured'):
            items.append({
                'name': name,
                'priority': int(meta.get('timeline_priority', 100)),
                'timeline_key': str(meta.get('timeline_key') or f'rule__{name}'),
                'title': meta.get('title') or name,
                'description': meta.get('description') or name,
            })
    items.sort(key=lambda x: (x['priority'], x['name']))
    return items


def plugin_for_partial_view(view: str) -> str:
    """Resolve owning check_id for a `partial_comparisons` view via declarative `partial_diff_views`."""
    v_up = str(view or '').strip().upper()
    for name, meta in PATH_CHECK_PLUGIN_META.items():
        if v_up in (meta.get('partial_diff_views') or ()):
            return name
    return f'{v_up}_PARTIAL_DIFF' if v_up else 'PARTIAL_DIFF'


def plugins_by_excel_diff_mode(mode: str) -> set[str]:
    """Return registered plugin names declaring a given `excel_diff_mode`."""
    target = str(mode or '').strip()
    return {
        name for name, meta in PATH_CHECK_PLUGIN_META.items()
        if str(meta.get('excel_diff_mode') or 'findings') == target
    }


def run_plugin_preflights(
    work,
    vendor: str,
    library: str,
    business_ip: str | None,
    members: list[dict],
    *,
    ip_type: str | None = None,
    enabled_set: set[str] | None = None,
    plugin_params: dict | None = None,
) -> dict[str, dict]:
    """Execute registered plugin `preflight_hook`s declaratively (zero check_id coupling in routes)."""
    out: dict[str, dict] = {}
    params_all = plugin_params if isinstance(plugin_params, dict) else {}
    for name, meta in PATH_CHECK_PLUGIN_META.items():
        hook = meta.get('preflight_hook')
        if not callable(hook):
            continue
        slot = str(meta.get('preflight_slot') or name.lower())
        result = hook(
            work,
            vendor,
            library,
            business_ip,
            members,
            ip_type=ip_type,
            params=params_all.get(name),
        )
        out[slot] = {
            'check_id': name,
            'title': meta.get('title') or name,
            'enabled': (enabled_set is None) or (name in enabled_set),
            'data': result,
        }
    return out


def canonical_rule_title(rule_id: str = '', fallback_desc: str = '') -> str:
    """Single canonical Chinese rule title shared across Web UI, offline HTML, Timeline, and Excel."""
    rid = str(rule_id or '').strip()
    if rid:
        meta = PATH_CHECK_PLUGIN_META.get(rid)
        if isinstance(meta, dict) and meta.get('title'):
            return str(meta['title']).strip()
        if rid in EXTRA_RULE_TITLES:
            return EXTRA_RULE_TITLES[rid]
    desc = str(fallback_desc or '').strip()
    if desc in PATH_CHECK_PLUGIN_META and PATH_CHECK_PLUGIN_META[desc].get('title'):
        return str(PATH_CHECK_PLUGIN_META[desc]['title']).strip()
    if desc in EXTRA_RULE_TITLES:
        return EXTRA_RULE_TITLES[desc]
    text = desc or rid
    for sep in ('（支持', '（清单级', '（按 ', '（仅', '（多 Corner', '（输出汇总'):
        idx = text.find(sep)
        if idx > 4:
            text = text[:idx].strip()
    return text or rid


def build_verdict_vm(
    code: str,
    *,
    text: str = '',
    failed_checks: int = 0,
    inconclusive_checks: int = 0,
    failed_files: int = 0,
) -> dict:
    """Build a canonical VerdictVM dict (semantic `tone` + legacy `cls` + canonical `code`/`text`)."""
    raw = str(code or '').strip().upper() or 'UNCHECKED'
    canon_code, tone, default_label = VERDICT_TONE_DEFAULTS.get(raw, (raw, 'muted', raw or '尚未检查'))
    label = str(text or default_label)
    return {
        'code': canon_code,
        'tone': tone,
        'cls': TONE_TO_CSS_CLASS.get(tone, 'tag-inherited'),
        'text': label,
        'label_zh': label,
        'failed_checks': int(failed_checks or 0),
        'inconclusive_checks': int(inconclusive_checks or 0),
        'failed_files': int(failed_files or 0),
    }


def evaluate_check_verdict(report: dict) -> dict:
    """Single canonical quality verdict for CheckResult across check list, detail page/API, Portal, and Excel."""
    if not isinstance(report, dict):
        return build_verdict_vm('PARTIAL', text='未执行有效检查 / 无结论')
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
        return build_verdict_vm('FAIL', text='质检失败', failed_checks=fc, inconclusive_checks=ic, failed_files=ff)
    if not has_executed_rules:
        return build_verdict_vm('PARTIAL', text='未执行有效检查 / 无结论', failed_checks=fc, inconclusive_checks=ic, failed_files=ff)
    if run_state != 'SUCCEEDED' or ic > 0 or has_not_executed_plugin:
        return build_verdict_vm('PARTIAL', text='部分覆盖 / 无结论', failed_checks=fc, inconclusive_checks=ic, failed_files=ff)
    return build_verdict_vm('SCOPE_PASS', text='已覆盖范围通过', failed_checks=fc, inconclusive_checks=ic, failed_files=ff)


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
            'execution_mode': meta.get('execution_mode') or 'deterministic',
            'side_artifact_slots': list(meta.get('side_artifact_slots') or ()),
            'applicability': dict(meta.get('applicability') or {}),
            'output_kind': meta.get('output_kind') or 'gate',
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
    run_ctx = dict(ctx) if isinstance(ctx, dict) else {}
    run_ctx.setdefault('side_evidence', {})
    run_ctx.setdefault('ip_profile', {})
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
        out = fn(run_ctx) or {}
        produced = False
        for key in ('checks', 'comparisons', 'partial_comparisons', 'changes'):
            items = out.get(key)
            if items:
                merged[key].extend(items)
                if key in ('checks', 'comparisons', 'partial_comparisons'):
                    produced = True
        merged['plugin_produced'][name] = produced
    return merged
