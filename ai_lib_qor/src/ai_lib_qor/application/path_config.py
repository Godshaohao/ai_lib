"""Configuration for the path-based work directory (Schema-validated global & per-library overrides)."""
from copy import deepcopy
import json
import os
from pathlib import Path

from ai_lib_qor.sources.config_reader import formal_exclusion_paths, load_work_config, read_registration_times
from ai_lib_qor.versions.store import locked, validate, write_atomic

DEFAULT_WORKBENCH_MAX_WORKERS = 2
DEFAULT_INDEX_PAGE_SIZE = 80
DEFAULT_JSON_INVENTORY_PAGE_SIZE = 100


def load_path_config(work, *, strict: bool = False):
    return load_work_config(work, strict=strict)


def validate_path_config(config: dict) -> None:
    """Strictly validate a path_sources config dict against schemas/path_sources.schema.json."""
    if not isinstance(config, dict):
        raise ValueError('来源配置必须是 JSON 对象')
    validate(config, 'path_sources')


def save_path_config(work, config: dict, *, already_locked: bool = False) -> Path:
    """Validate `config` against path_sources JSON Schema and persist atomically."""
    if not isinstance(config, dict):
        raise ValueError('来源配置必须是 JSON 对象')
    validate(config, 'path_sources')
    root = Path(work)
    cp = root / 'path_sources.json'
    if cp.is_symlink():
        raise ValueError('来源配置不能为软链接')
    if already_locked:
        write_atomic(cp, config)
    else:
        with locked(root):
            if cp.is_symlink():
                raise ValueError('来源配置不能为软链接')
            write_atomic(cp, config)
    from ._projection_events import notify_config_changed
    notify_config_changed(root)
    return cp


def _stable_policy_digest(payload) -> str | None:
    if not payload:
        return None
    import hashlib
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def config_check_policy_digests(work, vendor: str, library: str, *, ip_type: str | None = None) -> dict[str, str | None]:
    """Compute compact deterministic digests for check-affecting policies (params, corner table, PVT/RC rules)."""
    p_params = effective_plugin_params(work, vendor, library, ip_type=ip_type)
    corner_tbl = None
    custom_table_file = (p_params.get('LIBERTY_CORNER_COVERAGE') or {}).get('table_file')
    if custom_table_file and work is not None:
        try:
            work_root = Path(work).resolve()
            cand = Path(str(custom_table_file))
            cand = cand.resolve() if cand.is_absolute() else (work_root / cand).resolve()
            if cand.is_relative_to(work_root) and cand.is_file() and not cand.is_symlink():
                corner_tbl = json.loads(cand.read_text(encoding='utf-8'))
        except (OSError, ValueError, TypeError):
            corner_tbl = None
    if corner_tbl is None:
        corner_cfg = load_corner_table_config(work)
        corner_tbl = corner_cfg.get('table') if isinstance(corner_cfg, dict) and corner_cfg.get('exists') else None
    pvt_rules = effective_pvt_rc_custom_rules(work, vendor, library)
    return {
        'plugin_params_digest': _stable_policy_digest(p_params) or 'default',
        'corner_acceptance_digest': _stable_policy_digest(corner_tbl),
        'pvt_rc_rules_digest': _stable_policy_digest(pvt_rules),
    }


def _parse_int_range(raw, *, name: str, min_val: int, max_val: int) -> int:
    if isinstance(raw, bool):
        raise ValueError(f'{name} 必须是 {min_val}~{max_val} 之间的整数')
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f'{name} 必须是 {min_val}~{max_val} 之间的整数') from exc
    if not (min_val <= val <= max_val):
        raise ValueError(f'{name} 必须在 {min_val}~{max_val} 之间')
    return val


DEFAULT_DIFF_COMMAND = 'vimdiff'
DIFF_COMMAND_PRESETS: tuple[tuple[str, str], ...] = (
    ('vimdiff', 'vimdiff（终端分屏对比 · 默认）'),
    ('gvim -d', 'gvim -d（图形界面 GVim 对比）'),
    ('gvimdiff', 'gvimdiff（GVim 对比快捷命令）'),
    ('tkdiff', 'tkdiff（图形界面 TkDiff）'),
    ('diff -u', 'diff -u（标准统一文本差异）'),
)


def _normalize_diff_command(val, *, name: str = 'workbench.diff_command') -> str | None:
    if val is None:
        return None
    if not isinstance(val, str):
        raise ValueError(f'{name} 必须为字符串')
    cleaned = ' '.join(val.strip().split())
    if not cleaned:
        return None
    if len(cleaned) > 120:
        raise ValueError(f'{name} 长度不能超过 120 字符')
    if any(ch in cleaned for ch in (';', '|', '&', '`', '$', '\n', '\r', '<', '>')):
        raise ValueError(f'{name} 包含不安全字符，请仅填对比工具命令及参数（如 vimdiff / gvim -d / tkdiff）')
    return cleaned


def effective_diff_command(work) -> str:
    """Return workspace-configured terminal diff command (env > path_sources.json > 'vimdiff')."""
    try:
        return str(workbench_runtime_settings(work).get('diff_command') or DEFAULT_DIFF_COMMAND)
    except (OSError, ValueError):
        return DEFAULT_DIFF_COMMAND


def workbench_runtime_settings(work) -> dict:
    """Resolve workbench runtime parameters: env vars > path_sources.json workbench > defaults."""
    cfg = load_path_config(work)
    wb = cfg.get('workbench') or {}
    if not isinstance(wb, dict):
        raise ValueError('workbench 必须为对象')

    def _resolve(cfg_key: str, env_key: str, default: int, min_v: int, max_v: int) -> tuple[int, str]:
        env_raw = os.environ.get(env_key, '').strip()
        if env_raw:
            return _parse_int_range(env_raw, name=env_key, min_val=min_v, max_val=max_v), 'env'
        if cfg_key in wb and wb[cfg_key] is not None:
            return _parse_int_range(wb[cfg_key], name=f'workbench.{cfg_key}', min_val=min_v, max_val=max_v), 'config'
        return default, 'default'

    max_workers, mw_src = _resolve('max_workers', 'AI_LIB_QOR_MAX_WORKERS', DEFAULT_WORKBENCH_MAX_WORKERS, 1, 32)
    index_ps, idx_src = _resolve('index_page_size', 'AI_LIB_QOR_INDEX_PAGE_SIZE', DEFAULT_INDEX_PAGE_SIZE, 10, 500)
    inv_ps, inv_src = _resolve('json_inventory_page_size', 'AI_LIB_QOR_INVENTORY_PAGE_SIZE', DEFAULT_JSON_INVENTORY_PAGE_SIZE, 10, 500)
    env_diff = os.environ.get('AI_LIB_QOR_DIFF_COMMAND', '').strip()
    if env_diff:
        diff_cmd = _normalize_diff_command(env_diff, name='AI_LIB_QOR_DIFF_COMMAND') or DEFAULT_DIFF_COMMAND
        diff_src = 'env'
    elif 'diff_command' in wb and wb['diff_command'] is not None:
        diff_cmd = _normalize_diff_command(wb['diff_command'], name='workbench.diff_command') or DEFAULT_DIFF_COMMAND
        diff_src = 'config'
    else:
        diff_cmd = DEFAULT_DIFF_COMMAND
        diff_src = 'default'
    return {
        'max_workers': max_workers,
        'index_page_size': index_ps,
        'json_inventory_page_size': inv_ps,
        'diff_command': diff_cmd,
        'diff_command_presets': [{'value': k, 'label': lbl} for k, lbl in DIFF_COMMAND_PRESETS],
        'sources': {
            'max_workers': mw_src,
            'index_page_size': idx_src,
            'json_inventory_page_size': inv_src,
            'diff_command': diff_src,
        },
    }


def _normalize_plugin_policy(raw, *, source_label: str) -> dict | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f'{source_label} 必须是 JSON 对象')
    unknown = sorted(set(raw) - {'enabled', 'disabled'})
    if unknown:
        raise ValueError(f'{source_label} 包含未知字段: {", ".join(unknown)}')
    out = {'enabled': None, 'disabled': []}
    if 'enabled' in raw and raw['enabled'] is not None:
        if not isinstance(raw['enabled'], list) or any(not isinstance(x, str) or not x.strip() for x in raw['enabled']):
            raise ValueError(f'{source_label}.enabled 必须是插件名数组')
        out['enabled'] = list(dict.fromkeys(x.strip() for x in raw['enabled']))
    if 'disabled' in raw and raw['disabled'] is not None:
        if not isinstance(raw['disabled'], list) or any(not isinstance(x, str) or not x.strip() for x in raw['disabled']):
            raise ValueError(f'{source_label}.disabled 必须是插件名数组')
        out['disabled'] = list(dict.fromkeys(x.strip() for x in raw['disabled']))
    return out


def effective_check_plugins(
    work,
    vendor: str | None = None,
    library: str | None = None,
    *,
    ip_type: str | None = None,
    explicit_plugins=None,
) -> list[str] | None:
    """Resolve effective check plugin names from workspace -> ip_type -> per-library policies.

    Returns `None` when no policy restricts plugins (preserve default all-registered behavior).
    If `explicit_plugins` is provided (e.g. CLI --plugins), returns it directly.
    """
    if explicit_plugins is not None:
        return list(explicit_plugins)
    from ai_lib_qor.checks.path_plugins import PATH_CHECK_PLUGINS

    cfg = load_path_config(work)
    registered = list(PATH_CHECK_PLUGINS.keys())
    reg_set = set(registered)

    global_pol = _normalize_plugin_policy(cfg.get('check_plugins'), source_label='check_plugins')

    eff_ip_type = ip_type
    if eff_ip_type is None and vendor and library:
        eff_ip_type = library_ip_config(work, vendor, library).get('ip_type')

    ip_type_pol = None
    by_type = cfg.get('check_plugins_by_ip_type')
    if isinstance(by_type, dict) and eff_ip_type:
        wanted = eff_ip_type.strip().casefold()
        for k, v in by_type.items():
            if isinstance(k, str) and k.strip().casefold() == wanted:
                ip_type_pol = _normalize_plugin_policy(v, source_label=f'check_plugins_by_ip_type.{k}')
                break

    lib_pol = None
    if vendor and library:
        lib_cfg = cfg.get('libraries', {}).get(vendor, {}).get(library, {})
        if isinstance(lib_cfg, dict) and 'check_plugins' in lib_cfg:
            lib_pol = _normalize_plugin_policy(
                lib_cfg.get('check_plugins'),
                source_label=f'libraries.{vendor}.{library}.check_plugins',
            )

    if global_pol is None and ip_type_pol is None and lib_pol is None:
        return None

    selected = list(registered)
    for pol, label in (
        (global_pol, 'check_plugins'),
        (ip_type_pol, f'check_plugins_by_ip_type.{eff_ip_type}'),
        (lib_pol, f'libraries.{vendor}.{library}.check_plugins'),
    ):
        if pol is None:
            continue
        if pol['enabled'] is not None:
            bad = [p for p in pol['enabled'] if p not in reg_set]
            if bad:
                raise ValueError(f'{label}.enabled 包含未注册的检查插件: {", ".join(bad)}')
            selected = [p for p in registered if p in set(pol['enabled'])]
        if pol['disabled']:
            bad = [p for p in pol['disabled'] if p not in reg_set]
            if bad:
                raise ValueError(f'{label}.disabled 包含未注册的检查插件: {", ".join(bad)}')
            dis = set(pol['disabled'])
            selected = [p for p in selected if p not in dis]
    if not selected:
        raise ValueError('检查插件配置生效后为空，请至少保留一个启用的检查插件')
    return selected


def _merge_plugin_params_layer(target: dict, layer, *, source_label: str) -> None:
    if layer is None:
        return
    if not isinstance(layer, dict):
        raise ValueError(f'{source_label} 必须是 JSON 对象')
    for pname, params in layer.items():
        if not isinstance(pname, str) or not pname.strip():
            raise ValueError(f'{source_label} 存在无效插件名')
        key = pname.strip()
        if params is None:
            target.pop(key, None)
            continue
        if not isinstance(params, dict):
            raise ValueError(f'{source_label}.{key} 必须是 JSON 对象')
        merged = deepcopy(target.get(key) or {})
        merged.update(deepcopy(params))
        target[key] = merged


def effective_plugin_params(
    work,
    vendor: str | None = None,
    library: str | None = None,
    *,
    ip_type: str | None = None,
) -> dict:
    """Resolve 3-tier merged check plugin parameters: workspace -> ip_type -> per-library."""
    cfg = load_path_config(work)
    eff_ip_type = ip_type
    if eff_ip_type is None and vendor and library:
        eff_ip_type = library_ip_config(work, vendor, library).get('ip_type')

    merged: dict = {}
    _merge_plugin_params_layer(merged, cfg.get('check_plugin_params'), source_label='check_plugin_params')

    by_type = cfg.get('check_plugin_params_by_ip_type')
    if isinstance(by_type, dict) and eff_ip_type:
        wanted = eff_ip_type.strip().casefold()
        for k, v in by_type.items():
            if isinstance(k, str) and k.strip().casefold() == wanted:
                _merge_plugin_params_layer(merged, v, source_label=f'check_plugin_params_by_ip_type.{k}')
                break

    if vendor and library:
        lib_cfg = cfg.get('libraries', {}).get(vendor, {}).get(library, {})
        if isinstance(lib_cfg, dict) and 'check_plugin_params' in lib_cfg:
            _merge_plugin_params_layer(
                merged,
                lib_cfg.get('check_plugin_params'),
                source_label=f'libraries.{vendor}.{library}.check_plugin_params',
            )
    return merged


def update_options(config, *, has_nl_root=None, **overrides):
    result = {}
    for name in ('update_raw', 'update_formal', 'update_index', 'auto_effective'):
        value = overrides.get(name)
        if value is None:
            if name == 'update_formal' and 'update_formal' not in config:
                value = bool(config.get('nl_root')) if has_nl_root is None else bool(has_nl_root)
            else:
                value = config.get(name, True)
        if not isinstance(value, bool):
            raise ValueError(name + ' 必须是布尔值')
        result[name] = value
    return result


def registration_times(work, vendor, library):
    return read_registration_times(work, vendor, library)


def library_ip_config(work, vendor, library) -> dict:
    """Read optional per-library multi-track IP config (`ip_type`, `ip_list`); empty `ip_list` means single-track."""
    from ai_lib_qor.sources.layout import SAFE

    libraries = load_path_config(work).get('libraries', {})
    vendor_cfg = libraries.get(vendor, {})
    if not isinstance(vendor_cfg, dict):
        raise ValueError('供应商配置格式无效')
    settings = vendor_cfg.get(library, {})
    if not isinstance(settings, dict):
        raise ValueError('库配置格式无效')

    raw_type = settings.get('ip_type')
    if raw_type is not None:
        if not isinstance(raw_type, str) or not raw_type.strip():
            raise ValueError('ip_type 必须为非空字符串')
        ip_type = raw_type.strip()
    else:
        ip_type = None

    raw_list = settings.get('ip_list')
    if raw_list is None:
        ip_list = []
    else:
        if not isinstance(raw_list, list):
            raise ValueError('ip_list 必须是字符串数组')
        ip_list = []
        seen_folded = set()
        for item in raw_list:
            if not isinstance(item, str) or not item.strip():
                raise ValueError('ip_list 中存在无效的业务 IP 名称')
            token = item.strip()
            if not SAFE.fullmatch(token) or token in ('.', '..') or '__' in token:
                raise ValueError(f'业务 IP 名称不安全（不能包含双下划线或非法路径字符）: {token}')
            folded = token.casefold()
            if folded in seen_folded:
                raise ValueError(f'ip_list 存在重复（忽略大小写）的业务 IP: {token}')
            seen_folded.add(folded)
            ip_list.append(token)

    return {
        'ip_type': ip_type,
        'ip_list': ip_list,
        'is_multi_track': bool(ip_list),
    }


def list_libraries_by_ip_type(work, ip_type: str | None = None) -> list[dict]:
    """Return configured/discovered libraries filtered by optional `ip_type` (case-insensitive)."""
    root = Path(work)
    cfg_libs = load_path_config(work).get('libraries', {})
    keys = set()
    libs_root = root / 'libraries'
    if libs_root.is_dir():
        for folder in sorted(libs_root.glob('*/*')):
            if folder.is_dir() and not folder.is_symlink() and not folder.parent.is_symlink():
                keys.add((folder.parent.name, folder.name))
    if isinstance(cfg_libs, dict):
        for v, v_map in cfg_libs.items():
            if isinstance(v_map, dict):
                for lib in v_map:
                    keys.add((v, lib))
    out = []
    wanted = ip_type.strip().casefold() if isinstance(ip_type, str) and ip_type.strip() else None
    for v, lib in sorted(keys):
        try:
            info = library_ip_config(work, v, lib)
        except ValueError:
            continue
        if wanted is not None:
            cur = (info['ip_type'] or '').casefold()
            if cur != wanted:
                continue
        out.append({'vendor': v, 'library': lib, **info})
    return out


def configured_plugin_modules(work) -> list[str]:
    cfg = load_path_config(work)
    raw = cfg.get('plugin_modules', [])
    if not isinstance(raw, list) or any(not isinstance(x, str) or not x.strip() for x in raw):
        raise ValueError('plugin_modules 配置必须是字符串数组')
    return [x.strip() for x in raw]


DEFAULT_SKIP_PARSE_VIEWS = ('CDL', 'SPICE', 'VERILOG')
DEFAULT_INITIAL_DELIVERY_TAIL = 3
DEFAULT_LIBERTY_PARSE_FILTER = {
    'enabled': True,
    'threshold': 12,
    'keywords': ('tt', 'ss', 'ff'),
    'exclude_keywords': (),
    'max_selected': 6,
    'fallback': 'first_n',
}


EFFECTIVE_INIT_POLICIES: tuple[str, ...] = ('delivery_first', 'formal_seed')
DEFAULT_EFFECTIVE_INIT_POLICY = 'delivery_first'
EFFECTIVE_SCOPES: tuple[str, ...] = ('auto', 'formal_manifest', 'technical_only', 'all_files')
DEFAULT_EFFECTIVE_SCOPE = 'auto'


def _validate_init_policy(raw, field_name: str) -> str:
    if raw is None:
        return DEFAULT_EFFECTIVE_INIT_POLICY
    if not isinstance(raw, str) or raw.strip().lower() not in EFFECTIVE_INIT_POLICIES:
        raise ValueError(f'{field_name} 必须是 delivery_first 或 formal_seed')
    return raw.strip().lower()


def _validate_effective_scope(raw, field_name: str) -> str:
    if raw is None:
        return DEFAULT_EFFECTIVE_SCOPE
    if not isinstance(raw, str) or raw.strip().lower() not in EFFECTIVE_SCOPES:
        raise ValueError(f'{field_name} 必须是 auto、formal_manifest、technical_only 或 all_files')
    return raw.strip().lower()


def _normalize_exclude_patterns(raw, field_name: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f'{field_name} 必须是非空字符串数组')
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f'{field_name} 包含无效的排除模式')
        tok = item.strip()
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def effective_init_policy(work, vendor=None, library=None) -> str:
    """Resolve L2 effective initialization policy (global default: 'delivery_first'; per-library override allowed)."""
    cfg = load_path_config(work)
    if 'effective_init_policy' in cfg and cfg.get('effective_init_policy') is not None:
        policy = _validate_init_policy(cfg.get('effective_init_policy'), 'effective_init_policy')
    else:
        policy = DEFAULT_EFFECTIVE_INIT_POLICY

    if vendor and library:
        lib_cfg = cfg.get('libraries', {}).get(vendor, {}).get(library, {})
        if isinstance(lib_cfg, dict) and 'effective_init_policy' in lib_cfg and lib_cfg.get('effective_init_policy') is not None:
            policy = _validate_init_policy(
                lib_cfg.get('effective_init_policy'),
                f'libraries.{vendor}.{library}.effective_init_policy',
            )
    return policy


def effective_scope_policy(work, vendor=None, library=None) -> str:
    """Resolve orthogonal L2 member scope policy (default 'auto': formal_manifest with Formal NL, else technical_only)."""
    cfg = load_path_config(work)
    if 'effective_scope' in cfg and cfg.get('effective_scope') is not None:
        scope = _validate_effective_scope(cfg.get('effective_scope'), 'effective_scope')
    else:
        scope = DEFAULT_EFFECTIVE_SCOPE

    if vendor and library:
        lib_cfg = cfg.get('libraries', {}).get(vendor, {}).get(library, {})
        if isinstance(lib_cfg, dict) and 'effective_scope' in lib_cfg and lib_cfg.get('effective_scope') is not None:
            scope = _validate_effective_scope(
                lib_cfg.get('effective_scope'),
                f'libraries.{vendor}.{library}.effective_scope',
            )
    return scope


def effective_exclude_patterns(work, vendor=None, library=None) -> list[str]:
    """Return merged global + per-library declarative L2 exclusion glob patterns (never mutating L1)."""
    cfg = load_path_config(work)
    pats = _normalize_exclude_patterns(cfg.get('effective_exclude_patterns'), 'effective_exclude_patterns')
    if vendor and library:
        lib_cfg = cfg.get('libraries', {}).get(vendor, {}).get(library, {})
        if isinstance(lib_cfg, dict) and lib_cfg.get('effective_exclude_patterns') is not None:
            extra = _normalize_exclude_patterns(
                lib_cfg.get('effective_exclude_patterns'),
                f'libraries.{vendor}.{library}.effective_exclude_patterns',
            )
            for tok in extra:
                if tok not in pats:
                    pats.append(tok)
    return pats


def _validate_tail_value(raw, field_name: str) -> int | None:
    if raw is None or raw == 0:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ValueError(f'{field_name} 必须是非负整数（0 或 null 表示不折叠、全历史逐版演进）')
    return raw


def initial_delivery_tail(work, vendor=None, library=None) -> int | None:
    """Resolve A+ initial history tail window for non-Formal delivery initialization.

    - Positive int `k` (default 3): fold earliest `max(1, N - k)` deliveries chronologically into `rev_0001`,
      then let the latest `k` deliveries evolve individually into `rev_0002 .. rev_{k+1}`.
    - `0` or `None`: disable folding (full history evolution starting from the earliest delivery).
    """
    cfg = load_path_config(work)
    if 'initial_delivery_tail' in cfg:
        effective = _validate_tail_value(cfg.get('initial_delivery_tail'), 'initial_delivery_tail')
    else:
        effective = DEFAULT_INITIAL_DELIVERY_TAIL

    if vendor and library:
        lib_cfg = cfg.get('libraries', {}).get(vendor, {}).get(library, {})
        if isinstance(lib_cfg, dict) and 'initial_delivery_tail' in lib_cfg:
            effective = _validate_tail_value(
                lib_cfg.get('initial_delivery_tail'),
                f'libraries.{vendor}.{library}.initial_delivery_tail',
            )
    return effective


def _normalize_view_list(raw, field_name: str) -> list[str]:
    if not isinstance(raw, list):
        raise ValueError(f'{field_name} 必须是 View 字符串数组（例如 ["CDL", "SPICE", "VERILOG"] 或 []）')
    out = []
    seen = set()
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f'{field_name} 中存在无效的 View 名称')
        tok = item.strip().upper()
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
    return sorted(out)


def trust_raw_stat_for_formal(work) -> bool:
    """Return True only when workspace explicitly opted into Layer-3 stat-trusted sha256 reuse for Formal checks."""
    cfg = load_path_config(work)
    return bool(cfg.get('trust_raw_stat_for_formal', False))


def skip_parse_views(work, vendor=None, library=None) -> list[str]:
    """Resolve effective list of views skipped during check parsing (default: CDL, SPICE, VERILOG).

    Workspace `skip_parse_views` overrides the default; per-library `libraries.<v>.<lib>.skip_parse_views`
    overrides workspace default. Set `[]` to enable parsing all supported views.
    """
    cfg = load_path_config(work)
    if 'skip_parse_views' in cfg and cfg['skip_parse_views'] is not None:
        effective = _normalize_view_list(cfg['skip_parse_views'], 'skip_parse_views')
    else:
        effective = sorted(DEFAULT_SKIP_PARSE_VIEWS)

    if vendor and library:
        lib_cfg = cfg.get('libraries', {}).get(vendor, {}).get(library, {})
        if isinstance(lib_cfg, dict) and 'skip_parse_views' in lib_cfg:
            raw_lib = lib_cfg.get('skip_parse_views')
            if raw_lib is None:
                effective = []
            else:
                effective = _normalize_view_list(
                    raw_lib,
                    f'libraries.{vendor}.{library}.skip_parse_views',
                )
    return effective


def _normalize_keyword_list(raw, field_name: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f'{field_name} 必须是字符串数组')
    out = []
    seen = set()
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f'{field_name} 中存在无效关键词')
        tok = item.strip()
        folded = tok.casefold()
        if folded not in seen:
            seen.add(folded)
            out.append(tok)
    return out


def _validate_liberty_filter_dict(raw, *, source_label: str) -> dict:
    if not isinstance(raw, dict):
        raise ValueError(f'{source_label} 必须是 JSON 对象')
    allowed = {'enabled', 'threshold', 'keywords', 'exclude_keywords', 'max_selected', 'fallback', 'ensure_lef_context_coverage'}
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise ValueError(f'{source_label} 包含未知字段: {", ".join(unknown)}')
    out = {}
    if 'enabled' in raw:
        if not isinstance(raw['enabled'], bool):
            raise ValueError(f'{source_label}.enabled 必须是布尔值')
        out['enabled'] = raw['enabled']
    if 'threshold' in raw:
        val = raw['threshold']
        if val is None or val == 0:
            out['threshold'] = None
        elif isinstance(val, bool) or not isinstance(val, int) or val < 1:
            raise ValueError(f'{source_label}.threshold 必须是大于等于 1 的整数（或 0/null 关闭）')
        else:
            out['threshold'] = val
    if 'keywords' in raw:
        out['keywords'] = _normalize_keyword_list(raw['keywords'], f'{source_label}.keywords')
    if 'exclude_keywords' in raw:
        out['exclude_keywords'] = _normalize_keyword_list(raw['exclude_keywords'], f'{source_label}.exclude_keywords')
    if 'max_selected' in raw:
        val = raw['max_selected']
        if val is None or val == 0:
            out['max_selected'] = None
        elif isinstance(val, bool) or not isinstance(val, int) or val < 1:
            raise ValueError(f'{source_label}.max_selected 必须是大于等于 1 的整数（或 null 不限）')
        else:
            out['max_selected'] = val
    if 'fallback' in raw:
        val = raw['fallback']
        if val not in ('first_n', 'skip'):
            raise ValueError(f'{source_label}.fallback 必须是 "first_n" 或 "skip"')
        out['fallback'] = val
    if 'ensure_lef_context_coverage' in raw:
        val = raw['ensure_lef_context_coverage']
        if val is not None and not isinstance(val, bool):
            raise ValueError(f'{source_label}.ensure_lef_context_coverage 必须是布尔值')
        out['ensure_lef_context_coverage'] = True if val is None else val
    return out


def liberty_parse_filter(work, vendor=None, library=None) -> dict:
    """Resolve effective Liberty parse filter policy (built-in default -> workspace -> per-library override)."""
    cfg = load_path_config(work)
    if 'liberty_parse_filter' in cfg:
        merged = {
            'enabled': None,
            'threshold': None,
            'keywords': [],
            'exclude_keywords': [],
            'max_selected': None,
            'fallback': 'first_n',
            'ensure_lef_context_coverage': True,
        }
        raw_global = cfg.get('liberty_parse_filter')
        if raw_global is None:
            merged['enabled'] = False
        else:
            merged.update(_validate_liberty_filter_dict(raw_global, source_label='liberty_parse_filter'))
    else:
        merged = {
            'enabled': DEFAULT_LIBERTY_PARSE_FILTER['enabled'],
            'threshold': DEFAULT_LIBERTY_PARSE_FILTER['threshold'],
            'keywords': list(DEFAULT_LIBERTY_PARSE_FILTER['keywords']),
            'exclude_keywords': list(DEFAULT_LIBERTY_PARSE_FILTER['exclude_keywords']),
            'max_selected': DEFAULT_LIBERTY_PARSE_FILTER['max_selected'],
            'fallback': DEFAULT_LIBERTY_PARSE_FILTER['fallback'],
            'ensure_lef_context_coverage': True,
        }

    if vendor and library:
        lib_cfg = cfg.get('libraries', {}).get(vendor, {}).get(library, {})
        if isinstance(lib_cfg, dict) and 'liberty_parse_filter' in lib_cfg:
            raw_lib = lib_cfg.get('liberty_parse_filter')
            if raw_lib is None:
                merged['enabled'] = False
            else:
                merged.update(
                    _validate_liberty_filter_dict(
                        raw_lib,
                        source_label=f'libraries.{vendor}.{library}.liberty_parse_filter',
                    )
                )

    threshold = merged['threshold']
    if merged['enabled'] is None:
        enabled = threshold is not None
    else:
        enabled = bool(merged['enabled']) and (threshold is not None)

    return {
        'enabled': enabled,
        'threshold': threshold,
        'keywords': list(merged['keywords']),
        'exclude_keywords': list(merged['exclude_keywords']),
        'max_selected': merged['max_selected'],
        'fallback': merged['fallback'],
        'ensure_lef_context_coverage': bool(merged.get('ensure_lef_context_coverage', True)),
    }


def _pick_best_lib_for_context(candidates: list[str], keywords: list[str], already_seen: set[str]) -> str | None:
    """Pick 1 candidate Liberty prioritizing keywords in order (excluding already selected)."""
    avail = [p for p in candidates if p not in already_seen]
    if not avail:
        return None
    for kw in keywords:
        kl = kw.casefold()
        for p in avail:
            if kl in p.casefold():
                return p
    return avail[0]


def select_liberty_files(
    paths: list[str],
    policy: dict,
    *,
    lef_paths: list[str] | None = None,
) -> dict:
    """Deterministically select a representative subset of LIBERTY relative paths when count > threshold.

    Two-stage directory-stratified sampling:
      - Stage 1 (LEF directory context guarantee): when `lef_paths` is provided and
        `ensure_lef_context_coverage` is enabled (default True), guarantees at least 1 Liberty
        per distinct LEF directory context (using `_path_context.extract_dir_context_key` /
        `context_match_score`, auto-expanding beyond `max_selected` up to a safety cap of 24
        contexts so multi-directory/multi-BEOL LEFs never go unchecked).
      - Stage 2 (cross-directory × keyword round-robin): fills remaining slots up to `max_selected`
        by rotating across both keywords and Liberty directory contexts so picks never bunch up
        in the alphabetically first subdirectory.
    """
    from ai_lib_qor.checks.plugins._path_context import context_match_score, extract_dir_context_key

    ordered = sorted(paths)
    total = len(ordered)
    threshold = policy.get('threshold')
    keywords = list(policy.get('keywords') or [])
    exclude_keywords = list(policy.get('exclude_keywords') or [])
    max_selected = policy.get('max_selected')
    fallback = policy.get('fallback') or 'first_n'
    ensure_lef_cov = bool(policy.get('ensure_lef_context_coverage', True))

    if not policy.get('enabled') or threshold is None or total <= threshold:
        return {
            'applied': False,
            'selected': ordered,
            'skipped': [],
            'total_liberty_files': total,
            'selected_count': total,
            'skipped_count': 0,
            'threshold': threshold,
            'keywords': keywords,
            'exclude_keywords': exclude_keywords,
            'max_selected': max_selected,
            'fallback': fallback,
            'fallback_used': False,
            'lef_context_covered': 0,
            'lef_context_total': 0,
        }

    pool = ordered
    if exclude_keywords:
        excl_folded = [k.casefold() for k in exclude_keywords]
        filtered_pool = [p for p in ordered if not any(ek in p.casefold() for ek in excl_folded)]
        if filtered_pool:
            pool = filtered_pool

    fallback_used = False
    selected_list: list[str] = []
    seen: set[str] = set()
    lef_ctx_total = 0
    lef_ctx_covered = 0

    # Stage 1: Guarantee at least 1 Liberty per distinct LEF directory context (capped at 24 for safety)
    clean_lefs = sorted(set(str(lp) for lp in (lef_paths or ()) if str(lp).strip()))
    if ensure_lef_cov and clean_lefs and pool:
        lef_groups: dict[tuple[str, ...], list[str]] = {}
        for lp in clean_lefs:
            ckey = extract_dir_context_key(lp)
            # Keep distinct raw parent dirs (e.g. `synopsys/a.lef` vs `lef/b.lef`) separated when context is empty
            gkey = ckey if ckey else ('__parent__', Path(lp.replace('\\', '/')).parent.as_posix().casefold())
            lef_groups.setdefault(gkey, []).append(lp)
        lef_ctx_total = len(lef_groups)
        max_lef_cov_slots = 24
        for gkey in sorted(lef_groups):
            if len(selected_list) >= max_lef_cov_slots and (max_selected is not None and len(selected_list) >= max_selected):
                break
            sample_lefs = lef_groups[gkey]
            # Score every candidate Liberty in pool against this LEF directory group
            best_score = (0, 0, 0)
            best_cands: list[str] = []
            lef_raw_parts = [
                seg.casefold() for seg in Path(sample_lefs[0].replace('\\', '/')).parent.parts
                if seg and seg not in ('.', '..')
            ]
            lef_raw_set = set(lef_raw_parts)
            for lib_p in pool:
                sc = context_match_score(sample_lefs, [lib_p])[:3]
                if sc == (0, 0, 0) and gkey[0] == '__parent__':
                    # Fallback when directory names happen to be in _VIEW_DIR_TOKENS (e.g. `synopsys/lef/` <-> `synopsys/timing/`)
                    lib_raw_parts = [
                        seg.casefold() for seg in Path(lib_p.replace('\\', '/')).parent.parts
                        if seg and seg not in ('.', '..')
                    ]
                    if Path(lib_p.replace('\\', '/')).parent.as_posix().casefold() == gkey[1]:
                        sc = (2, max(1, len(lib_raw_parts)), 0)
                    elif lef_raw_set:
                        shared_raw = [seg for seg in lef_raw_parts if seg in set(lib_raw_parts)]
                        if shared_raw:
                            sc = (1, len(shared_raw), -len(lef_raw_set ^ set(lib_raw_parts)))
                if sc[0] > 0:
                    if sc > best_score:
                        best_score = sc
                        best_cands = [lib_p]
                    elif sc == best_score:
                        best_cands.append(lib_p)
            if not best_cands:
                # Root-level LEF (e.g. `lef/top.lef` <-> `lib/top_tt.lib`) with no non-view context: match root-level libs
                if gkey[0] == '__parent__':
                    root_libs = [lp for lp in pool if not extract_dir_context_key(lp)]
                    best_cands = root_libs or list(pool)
                else:
                    continue
            # Check if an already-selected Liberty already belongs to this best-matched candidate set
            if any(c in seen for c in best_cands):
                lef_ctx_covered += 1
                continue
            # Rotate keywords by least-picked count so Stage 1 balances tt/ss/ff across LEF subdirs too
            if keywords:
                kw_order = sorted(
                    keywords,
                    key=lambda kw: (
                        sum(1 for sp in selected_list if kw.casefold() in sp.casefold()),
                        keywords.index(kw),
                    ),
                )
            else:
                kw_order = []
            pick = _pick_best_lib_for_context(best_cands, kw_order, seen)
            if pick:
                seen.add(pick)
                selected_list.append(pick)
                lef_ctx_covered += 1

    # Stage 2: Fill remaining slots up to cap via cross-directory × keyword round-robin (least-picked keyword first)
    cap = max_selected if max_selected is not None else len(pool)
    if len(selected_list) < cap:
        if keywords:
            ordered_kws = sorted(
                keywords,
                key=lambda kw: (
                    sum(1 for sp in selected_list if kw.casefold() in sp.casefold()),
                    keywords.index(kw),
                ),
            )
            # Group each keyword's candidates by directory context so round-robin spreads evenly across subdirs
            kw_ctx_queues: list[list[list[str]]] = []
            for kw in ordered_kws:
                kl = kw.casefold()
                by_ctx: dict[tuple[str, ...], list[str]] = {}
                for p in pool:
                    if p in seen:
                        continue
                    if kl in p.casefold():
                        ck = extract_dir_context_key(p)
                        by_ctx.setdefault(ck, []).append(p)
                kw_ctx_queues.append([by_ctx[k] for k in sorted(by_ctx)])

            ctx_cursors = [0] * len(kw_ctx_queues)
            progress = True
            while progress and len(selected_list) < cap:
                progress = False
                for ki, qlist in enumerate(kw_ctx_queues):
                    if not qlist or len(selected_list) >= cap:
                        continue
                    picked_for_kw = False
                    for _ in range(len(qlist)):
                        idx = ctx_cursors[ki] % len(qlist)
                        ctx_cursors[ki] += 1
                        bucket = qlist[idx]
                        while bucket and bucket[0] in seen:
                            bucket.pop(0)
                        if bucket:
                            pick = bucket.pop(0)
                            seen.add(pick)
                            selected_list.append(pick)
                            picked_for_kw = True
                            progress = True
                            break
                    if not picked_for_kw:
                        qlist[:] = [b for b in qlist if b]
            if not selected_list:
                if fallback == 'first_n':
                    fcap = max_selected if max_selected is not None else threshold
                    selected_list = pool[:fcap]
                    fallback_used = True
                else:
                    selected_list = []
        else:
            fcap = max_selected if max_selected is not None else threshold
            # Spread across directory contexts when no keywords are given
            by_ctx2: dict[tuple[str, ...], list[str]] = {}
            for p in pool:
                if p not in seen:
                    by_ctx2.setdefault(extract_dir_context_key(p), []).append(p)
            queues = [by_ctx2[k] for k in sorted(by_ctx2)]
            while len(selected_list) < fcap and any(queues):
                for q in queues:
                    if q and len(selected_list) < fcap:
                        pick = q.pop(0)
                        seen.add(pick)
                        selected_list.append(pick)

    selected_set = set(selected_list)
    selected_ordered = [p for p in ordered if p in selected_set]
    skipped_ordered = [p for p in ordered if p not in selected_set]
    return {
        'applied': True,
        'selected': selected_ordered,
        'skipped': skipped_ordered,
        'total_liberty_files': total,
        'selected_count': len(selected_ordered),
        'skipped_count': len(skipped_ordered),
        'threshold': threshold,
        'keywords': keywords,
        'exclude_keywords': exclude_keywords,
        'max_selected': max_selected,
        'fallback': fallback,
        'fallback_used': fallback_used,
        'lef_context_covered': lef_ctx_covered,
        'lef_context_total': lef_ctx_total,
    }


def liberty_filter_evidence(selection):
    """Return the applied sampling policy and counts persisted in CheckResult."""
    if not selection['applied']:
        return None
    out = {key: selection[key] for key in (
        'applied', 'total_liberty_files', 'selected_count', 'skipped_count',
        'threshold', 'keywords', 'exclude_keywords', 'max_selected', 'fallback', 'fallback_used',
    )}
    if selection.get('lef_context_total'):
        out['lef_context_covered'] = int(selection.get('lef_context_covered') or 0)
        out['lef_context_total'] = int(selection['lef_context_total'])
    return out


def excluded_versions(work, vendor, library):
    data = load_path_config(work).get('libraries', {}).get(vendor, {}).get(library, {}).get('excluded_versions', [])
    if not isinstance(data, list) or any(not isinstance(x, str) for x in data) or len(set(data)) != len(data):
        raise ValueError('排除版本配置无效')
    return set(data)


def set_version_excluded(work, vendor, library, version, excluded):
    from ai_lib_qor.sources.layout import library_folder
    from ai_lib_qor.versions.store import locked, write_atomic
    from ._archive_readers import _deliveries, _flat, _history
    folder = library_folder(work, vendor, library)
    with locked(folder):
        if version not in _deliveries(folder, vendor, library):
            raise ValueError('来源版本不存在')
        history = _history(folder, library)
        used = bool(history and version in _flat(history[-1][2]['views']).values())
        with locked(work):
            config = deepcopy(load_path_config(work))
            item = config.setdefault('libraries', {}).setdefault(vendor, {}).setdefault(library, {})
            values = excluded_versions(work, vendor, library)
            if excluded:
                values.add(version)
            else:
                values.discard(version)
            item['excluded_versions'] = sorted(values)
            save_path_config(work, config, already_locked=True)
    return {'version': version, 'excluded': excluded, 'currently_used': used}


def _unadopted_key(view: str, rel_path: str) -> str:
    if not isinstance(view, str) or not view.strip() or ':' in view:
        raise ValueError('View 名称无效')
    if not isinstance(rel_path, str) or not rel_path.strip() or rel_path.startswith('/') or '\\' in rel_path:
        raise ValueError('相对路径无效')
    return f'{view.strip().upper()}:{rel_path.strip()}'


def ignored_unadopted_files(work, vendor, library) -> set[tuple[str, str]]:
    """Return {(view, relative_path)} explicitly acknowledged/ignored from unadopted-file notices."""
    data = load_path_config(work).get('libraries', {}).get(vendor, {}).get(library, {}).get('ignored_unadopted_files', [])
    if not isinstance(data, list) or any(not isinstance(x, str) or ':' not in x for x in data):
        raise ValueError('ignored_unadopted_files 配置格式无效（应为 VIEW:relative_path 列表）')
    out = set()
    for token in data:
        v, rel = token.split(':', 1)
        out.add((v.strip().upper(), rel.strip()))
    return out


def set_unadopted_ignored(work, vendor, library, view: str, rel_path: str, ignored: bool = True) -> dict:
    """Explicitly ignore or un-ignore a delivery file from unadopted-new-file reminders (never alters Effective)."""
    from ai_lib_qor.sources.layout import library_folder
    from ai_lib_qor.versions.store import locked, write_atomic
    key_str = _unadopted_key(view, rel_path)
    folder = library_folder(work, vendor, library)
    if not folder.is_dir():
        raise ValueError('库目录不存在')
    with locked(folder):
        with locked(work):
            config = deepcopy(load_path_config(work))
            item = config.setdefault('libraries', {}).setdefault(vendor, {}).setdefault(library, {})
            existing = set(item.get('ignored_unadopted_files') or [])
            if ignored:
                existing.add(key_str)
            else:
                existing.discard(key_str)
            item['ignored_unadopted_files'] = sorted(existing)
            save_path_config(work, config, already_locked=True)
    return {'vendor': vendor, 'library': library, 'view': view.strip().upper(), 'path': rel_path.strip(), 'ignored': ignored}


def _clean_ip_list_input(raw_list) -> list[str]:
    from ai_lib_qor.sources.layout import SAFE
    if raw_list is None:
        return []
    if not isinstance(raw_list, list):
        raise ValueError('ip_list 必须是字符串数组')
    out = []
    seen = set()
    for item in raw_list:
        if not isinstance(item, str) or not item.strip():
            raise ValueError('ip_list 中存在无效的业务 IP 名称')
        token = item.strip()
        if not SAFE.fullmatch(token) or token in ('.', '..') or '__' in token:
            raise ValueError(f'业务 IP 名称不安全（不能包含双下划线或非法路径字符）: {token}')
        folded = token.casefold()
        if folded in seen:
            raise ValueError(f'ip_list 存在重复（忽略大小写）的业务 IP: {token}')
        seen.add(folded)
        out.append(token)
    return out


def _find_ip_type_entry(mapping, ip_type: str | None):
    if not isinstance(mapping, dict) or not ip_type:
        return None, None
    wanted = ip_type.strip().casefold()
    for k, v in mapping.items():
        if isinstance(k, str) and k.strip().casefold() == wanted:
            return k, v
    return None, None


def _default_corner_table() -> dict:
    return {
        'schema_version': 'corner_acceptance.v1',
        '_note': '每项 Corner 支持两个符号: + 表示同时包含(AND), | 表示任选其一(OR); ip_groups 支持业务 IP 名或 * 通配符。',
        'groups': {},
        'ip_groups': {},
    }


def load_corner_table_config(work) -> dict:
    """Read-only loader & Schema validator for `work/corner_acceptance.json` (zero RAW scan)."""
    root = Path(work).resolve()
    cp = root / 'corner_acceptance.json'
    if cp.is_symlink():
        return {
            'exists': False,
            'path': 'corner_acceptance.json',
            'table': _default_corner_table(),
            'summary': {'group_count': 0, 'ip_mapping_count': 0},
            'error': 'corner_acceptance.json 不能为软链接',
        }
    if not cp.is_file():
        return {
            'exists': False,
            'path': 'corner_acceptance.json',
            'table': _default_corner_table(),
            'summary': {'group_count': 0, 'ip_mapping_count': 0},
            'error': None,
        }
    try:
        raw = json.loads(cp.read_text(encoding='utf-8'))
        validate(raw, 'corner_acceptance')
    except (OSError, ValueError, TypeError) as exc:
        return {
            'exists': True,
            'path': 'corner_acceptance.json',
            'table': _default_corner_table(),
            'summary': {'group_count': 0, 'ip_mapping_count': 0},
            'error': str(exc),
        }
    groups = raw.get('groups') if isinstance(raw.get('groups'), dict) else {}
    ip_groups = raw.get('ip_groups') if isinstance(raw.get('ip_groups'), dict) else {}
    ip_rules = raw.get('ip_rules') if isinstance(raw.get('ip_rules'), list) else []
    return {
        'exists': True,
        'path': 'corner_acceptance.json',
        'table': raw,
        'summary': {
            'group_count': len(groups),
            'ip_mapping_count': len(ip_groups) + len(ip_rules),
            'groups': sorted(groups.keys()),
        },
        'error': None,
    }


def save_corner_table_config(work, table: dict) -> dict:
    """Validate against corner_acceptance Schema and atomically write `work/corner_acceptance.json`."""
    if not isinstance(table, dict):
        raise ValueError('Corner 验收表必须是 JSON 对象')
    doc = deepcopy(table)
    doc.setdefault('schema_version', 'corner_acceptance.v1')
    if 'groups' not in doc or not isinstance(doc['groups'], dict):
        raise ValueError('Corner 验收表必须包含 groups 对象')
    if 'ip_groups' not in doc and 'ip_rules' not in doc:
        doc['ip_groups'] = {}
    # Verify group references exist before saving
    known_groups = set(doc['groups'].keys())
    ip_groups = doc.get('ip_groups')
    if isinstance(ip_groups, dict):
        for ip_pat, gval in ip_groups.items():
            glist = [gval] if isinstance(gval, str) else (list(gval) if isinstance(gval, list) else [])
            missing = [g for g in glist if g not in known_groups]
            if missing:
                raise ValueError(f'ip_groups["{ip_pat}"] 引用了未定义的分组: {", ".join(missing)}')
    validate(doc, 'corner_acceptance')
    root = Path(work).resolve()
    cp = root / 'corner_acceptance.json'
    with locked(root):
        if cp.is_symlink():
            raise ValueError('corner_acceptance.json 不能为软链接')
        write_atomic(cp, doc)
    from ._projection_events import notify_config_changed
    notify_config_changed(root)
    return load_corner_table_config(root)


def get_workspace_config_view(work) -> dict:
    """Read-only structured view of workspace configuration, runtime settings, and plugin catalog."""
    from ai_lib_qor.checks.path_plugins import PATH_CHECK_PLUGINS, list_path_plugins
    from ai_lib_qor.facts.parsers import supported_views
    from ai_lib_qor.sources.config_reader import raw_root_values

    cfg = load_path_config(work)
    raw_paths = raw_root_values(cfg)
    raw_roots = [raw_paths] if isinstance(raw_paths, str) and raw_paths else (list(raw_paths) if isinstance(raw_paths, list) else [])
    plugins_catalog = list_path_plugins()
    eff_plugins = effective_check_plugins(work)
    schema_error = None
    try:
        validate_path_config(cfg)
    except ValueError as exc:
        schema_error = str(exc)

    ip_types = set()
    for v_map in (cfg.get('libraries') or {}).values():
        if isinstance(v_map, dict):
            for l_cfg in v_map.values():
                if isinstance(l_cfg, dict) and isinstance(l_cfg.get('ip_type'), str) and l_cfg['ip_type'].strip():
                    ip_types.add(l_cfg['ip_type'].strip())
    for k in (cfg.get('check_plugins_by_ip_type') or {}):
        if isinstance(k, str) and k.strip():
            ip_types.add(k.strip())
    for k in (cfg.get('check_plugin_params_by_ip_type') or {}):
        if isinstance(k, str) and k.strip():
            ip_types.add(k.strip())

    from ai_lib_qor.checks.plugins.pvt_inventory import DEFAULT_VT_PREFIXES
    corner_info = load_corner_table_config(work)
    ws_pvt_rc = _normalize_pvt_rc_custom_rules(cfg.get('pvt_rc_custom_rules'))
    return {
        'work': str(Path(work).resolve()),
        'schema_valid': schema_error is None,
        'schema_error': schema_error,
        'raw_roots': raw_roots,
        'nl_root': cfg.get('nl_root') or '',
        'nl_version': cfg.get('nl_version') or '',
        'update_options': update_options(cfg),
        'skip_parse_views': skip_parse_views(work),
        'initial_delivery_tail': initial_delivery_tail(work),
        'liberty_parse_filter': liberty_parse_filter(work),
        'plugin_modules': configured_plugin_modules(work),
        'check_plugins': cfg.get('check_plugins'),
        'check_plugins_by_ip_type': cfg.get('check_plugins_by_ip_type') or {},
        'check_plugin_params': cfg.get('check_plugin_params') or {},
        'pvt_rc_custom_rules': ws_pvt_rc,
        'pvt_rc_defaults': {
            'vt_prefixes': list(DEFAULT_VT_PREFIXES),
            'enable_typical_rc': True,
        },
        'check_plugin_params_by_ip_type': cfg.get('check_plugin_params_by_ip_type') or {},
        'effective_check_plugins': eff_plugins if eff_plugins is not None else list(PATH_CHECK_PLUGINS.keys()),
        'effective_plugin_params': effective_plugin_params(work),
        'known_ip_types': sorted(ip_types),
        'corner_table_summary': {
            'exists': corner_info['exists'],
            'path': corner_info['path'],
            'error': corner_info['error'],
            **(corner_info['summary'] or {}),
        },
        'workbench': workbench_runtime_settings(work),
        'available_plugins': plugins_catalog,
        'supported_views': sorted(supported_views()),
        'config': cfg,
    }


def get_library_config_view(work, vendor: str, library: str) -> dict:
    """Read-only structured view of per-library overrides + effective inherited values + provenance."""
    from ai_lib_qor.checks.path_plugins import PATH_CHECK_PLUGINS, list_path_plugins
    from ai_lib_qor.checks.plugins.liberty_corner_coverage import preview_corner_acceptance
    from ai_lib_qor.facts.parsers import supported_views

    cfg = load_path_config(work)
    lib_raw = deepcopy(cfg.get('libraries', {}).get(vendor, {}).get(library, {}) or {})
    ip_cfg = library_ip_config(work, vendor, library)
    ip_type = ip_cfg['ip_type']
    eff_skip = skip_parse_views(work, vendor, library)
    ws_skip = skip_parse_views(work)
    eff_tail = initial_delivery_tail(work, vendor, library)
    ws_tail = initial_delivery_tail(work)
    eff_lf = liberty_parse_filter(work, vendor, library)
    ws_lf = liberty_parse_filter(work)
    eff_plugins = effective_check_plugins(work, vendor, library, ip_type=ip_type)
    ws_plugins = effective_check_plugins(work, ip_type=ip_type)
    eff_params = effective_plugin_params(work, vendor, library, ip_type=ip_type)
    inherited_params = effective_plugin_params(work, ip_type=ip_type)
    all_plugins = list(PATH_CHECK_PLUGINS.keys())
    plugins_catalog = list_path_plugins()

    _, ip_type_pol = _find_ip_type_entry(cfg.get('check_plugins_by_ip_type'), ip_type)
    _, ip_type_params = _find_ip_type_entry(cfg.get('check_plugin_params_by_ip_type'), ip_type)

    # Provenance ('library' | 'ip_type' | 'workspace' | 'default')
    sources = {
        'skip_parse_views': (
            'library' if 'skip_parse_views' in lib_raw
            else ('workspace' if 'skip_parse_views' in cfg else 'default')
        ),
        'initial_delivery_tail': (
            'library' if 'initial_delivery_tail' in lib_raw
            else ('workspace' if 'initial_delivery_tail' in cfg else 'default')
        ),
        'liberty_parse_filter': (
            'library' if 'liberty_parse_filter' in lib_raw
            else ('workspace' if 'liberty_parse_filter' in cfg else 'default')
        ),
        'check_plugins': (
            'library' if 'check_plugins' in lib_raw
            else ('ip_type' if ip_type_pol is not None else ('workspace' if cfg.get('check_plugins') is not None else 'default'))
        ),
        'check_plugin_params': (
            'library' if ('check_plugin_params' in lib_raw and bool(lib_raw.get('check_plugin_params')))
            else ('ip_type' if (isinstance(ip_type_params, dict) and bool(ip_type_params))
                  else ('workspace' if bool(cfg.get('check_plugin_params')) else 'default'))
        ),
    }

    ws_params = cfg.get('check_plugin_params') if isinstance(cfg.get('check_plugin_params'), dict) else {}
    lib_params = lib_raw.get('check_plugin_params') if isinstance(lib_raw.get('check_plugin_params'), dict) else {}
    plugin_param_sources = {}
    for pname in all_plugins:
        if pname in lib_params and lib_params[pname]:
            plugin_param_sources[pname] = 'library'
        elif isinstance(ip_type_params, dict) and pname in ip_type_params and ip_type_params[pname]:
            plugin_param_sources[pname] = 'ip_type'
        elif pname in ws_params and ws_params[pname]:
            plugin_param_sources[pname] = 'workspace'
        else:
            plugin_param_sources[pname] = 'default'

    corner_preview = None
    try:
        corner_preview = preview_corner_acceptance(
            work,
            vendor,
            library,
            (ip_cfg['ip_list'][0] if len(ip_cfg['ip_list']) == 1 else None),
            [],
            ip_type=ip_type,
            params=eff_params.get('LIBERTY_CORNER_COVERAGE') if isinstance(eff_params, dict) else None,
        )
    except (OSError, ValueError, TypeError):
        corner_preview = None

    return {
        'vendor': vendor,
        'library': library,
        'ip_type': ip_type,
        'ip_list': ip_cfg['ip_list'],
        'is_multi_track': ip_cfg['is_multi_track'],
        'sources': sources,
        'plugin_param_sources': plugin_param_sources,
        'overrides': {
            'has_skip_parse_views': 'skip_parse_views' in lib_raw,
            'skip_parse_views': lib_raw.get('skip_parse_views'),
            'has_initial_delivery_tail': 'initial_delivery_tail' in lib_raw,
            'initial_delivery_tail': lib_raw.get('initial_delivery_tail'),
            'has_liberty_parse_filter': 'liberty_parse_filter' in lib_raw,
            'liberty_parse_filter': lib_raw.get('liberty_parse_filter'),
            'has_check_plugins': 'check_plugins' in lib_raw,
            'check_plugins': lib_raw.get('check_plugins'),
            'has_check_plugin_params': 'check_plugin_params' in lib_raw,
            'check_plugin_params': lib_raw.get('check_plugin_params'),
            'excluded_versions': list(lib_raw.get('excluded_versions') or []),
            'ignored_unadopted_files': list(lib_raw.get('ignored_unadopted_files') or []),
        },
        'effective': {
            'skip_parse_views': eff_skip,
            'initial_delivery_tail': eff_tail,
            'liberty_parse_filter': eff_lf,
            'check_plugins': eff_plugins if eff_plugins is not None else all_plugins,
            'plugin_params': eff_params,
        },
        'inherited': {
            'skip_parse_views': ws_skip,
            'initial_delivery_tail': ws_tail,
            'liberty_parse_filter': ws_lf,
            'check_plugins': ws_plugins if ws_plugins is not None else all_plugins,
            'plugin_params': inherited_params,
        },
        'workspace_defaults': {
            'skip_parse_views': ws_skip,
            'initial_delivery_tail': ws_tail,
            'liberty_parse_filter': ws_lf,
            'check_plugins': ws_plugins if ws_plugins is not None else all_plugins,
        },
        'corner_preview': corner_preview,
        'available_plugins': plugins_catalog,
        'supported_views': sorted(supported_views()),
    }


def _normalize_pvt_rc_custom_rules(raw, *, source_label: str = 'pvt_rc_custom_rules') -> dict:
    empty: dict = {
        'vt_prefixes': None,
        'enable_typical_rc': True,
        'process_aliases': {},
        'rc_base_aliases': {},
        'cc_axis_aliases': {},
        'rc_aliases': {},
        'rc_semantic_map': {},
    }
    if raw is None:
        return empty
    if not isinstance(raw, dict):
        raise ValueError(f'{source_label} 必须是 JSON 对象')
    allowed = {
        'vt_prefixes', 'enable_typical_rc',
        'process_aliases', 'rc_base_aliases', 'cc_axis_aliases', 'rc_aliases',
        'rc_semantic_map',
    }
    unknown = sorted(set(raw) - allowed)
    if unknown:
        raise ValueError(f'{source_label} 包含未知字段: {", ".join(unknown)}')
    out = dict(empty)
    out['process_aliases'] = {}
    out['rc_base_aliases'] = {}
    out['cc_axis_aliases'] = {}
    out['rc_aliases'] = {}
    out['rc_semantic_map'] = {}

    if 'vt_prefixes' in raw and raw['vt_prefixes'] is not None:
        vtp = raw['vt_prefixes']
        if not isinstance(vtp, list):
            raise ValueError(f'{source_label}.vt_prefixes 必须是字符串数组')
        cleaned = []
        for item in vtp:
            s = str(item or '').strip().lower()
            if s and s not in cleaned:
                cleaned.append(s)
        out['vt_prefixes'] = cleaned

    if 'enable_typical_rc' in raw and raw['enable_typical_rc'] is not None:
        if not isinstance(raw['enable_typical_rc'], bool):
            raise ValueError(f'{source_label}.enable_typical_rc 必须是布尔值')
        out['enable_typical_rc'] = raw['enable_typical_rc']

    for key in ('process_aliases', 'rc_base_aliases', 'cc_axis_aliases', 'rc_aliases'):
        val = raw.get(key)
        if val is None:
            continue
        if not isinstance(val, dict):
            raise ValueError(f'{source_label}.{key} 必须是键值映射对象')
        for k, v in val.items():
            ks, vs = str(k or '').strip(), str(v or '').strip()
            if ks and vs:
                out[key][ks] = vs

    sem_raw = raw.get('rc_semantic_map')
    if sem_raw is not None:
        if not isinstance(sem_raw, dict):
            raise ValueError(f'{source_label}.rc_semantic_map 必须是映射对象')
        for k, spec in sem_raw.items():
            ks = str(k or '').strip()
            if not ks:
                continue
            if not isinstance(spec, dict):
                raise ValueError(f'{source_label}.rc_semantic_map.{ks} 必须是对象')
            bad = sorted(set(spec) - {'rc_base', 'cc_axis', 'temp_scaled'})
            if bad:
                raise ValueError(f'{source_label}.rc_semantic_map.{ks} 包含未知字段: {", ".join(bad)}')
            entry = {}
            if spec.get('rc_base') is not None:
                entry['rc_base'] = str(spec['rc_base']).strip() or None
            if 'cc_axis' in spec:
                entry['cc_axis'] = (str(spec['cc_axis']).strip() or None) if spec['cc_axis'] is not None else None
            if 'temp_scaled' in spec and spec['temp_scaled'] is not None:
                if not isinstance(spec['temp_scaled'], bool):
                    raise ValueError(f'{source_label}.rc_semantic_map.{ks}.temp_scaled 必须是布尔值')
                entry['temp_scaled'] = spec['temp_scaled']
            if entry:
                out['rc_semantic_map'][ks] = entry
    return out


def _compact_pvt_rc_for_storage(norm: dict) -> dict:
    """Strip empty default keys before persisting into path_sources.json so config stays clean."""
    stored: dict = {}
    if norm.get('vt_prefixes') is not None:
        stored['vt_prefixes'] = list(norm['vt_prefixes'])
    if norm.get('enable_typical_rc') is False:
        stored['enable_typical_rc'] = False
    for key in ('process_aliases', 'rc_base_aliases', 'cc_axis_aliases', 'rc_aliases', 'rc_semantic_map'):
        if norm.get(key):
            stored[key] = dict(norm[key])
    return stored


def effective_path_normalization(work, vendor: str | None = None, library: str | None = None) -> dict:
    """Return effective path normalization policy (global workspace default + optional per-library override)."""
    from .file_identity import normalize_path_policy
    cfg = load_path_config(work) if work is not None else {}
    base = normalize_path_policy(cfg.get('path_normalization'))
    if vendor and library:
        lib_raw = ((cfg.get('libraries') or {}).get(vendor) or {}).get(library)
        if isinstance(lib_raw, dict) and isinstance(lib_raw.get('path_normalization'), dict):
            lib_pol = normalize_path_policy(lib_raw.get('path_normalization'))
            if 'enabled' in lib_raw['path_normalization']:
                base['enabled'] = lib_pol['enabled']
            for pfx in lib_pol['strip_prefixes']:
                if pfx not in base['strip_prefixes']:
                    base['strip_prefixes'].append(pfx)
            for pat in lib_pol['strip_patterns']:
                if pat not in base['strip_patterns']:
                    base['strip_patterns'].append(pat)
    return base


def effective_pvt_rc_custom_rules(work, vendor: str | None = None, library: str | None = None) -> dict:
    """Return global workspace PVT/RC recognition rules (with optional per-library extension merge)."""
    cfg = load_path_config(work)
    ws = _normalize_pvt_rc_custom_rules(cfg.get('pvt_rc_custom_rules'))
    merged = {
        'vt_prefixes': list(ws['vt_prefixes']) if ws['vt_prefixes'] is not None else None,
        'enable_typical_rc': ws['enable_typical_rc'],
        'process_aliases': dict(ws['process_aliases']),
        'rc_base_aliases': dict(ws['rc_base_aliases']),
        'cc_axis_aliases': dict(ws['cc_axis_aliases']),
        'rc_aliases': dict(ws['rc_aliases']),
        'rc_semantic_map': dict(ws['rc_semantic_map']),
    }
    if vendor and library:
        lib_raw = ((cfg.get('libraries') or {}).get(vendor) or {}).get(library)
        if isinstance(lib_raw, dict) and lib_raw.get('pvt_rc_custom_rules'):
            lib_r = _normalize_pvt_rc_custom_rules(lib_raw.get('pvt_rc_custom_rules'))
            if lib_r['vt_prefixes'] is not None:
                merged['vt_prefixes'] = list(lib_r['vt_prefixes'])
            if 'enable_typical_rc' in lib_raw.get('pvt_rc_custom_rules', {}):
                merged['enable_typical_rc'] = lib_r['enable_typical_rc']
            for key in ('process_aliases', 'rc_base_aliases', 'cc_axis_aliases', 'rc_aliases', 'rc_semantic_map'):
                merged[key].update(lib_r[key])
    return merged


def _normalize_accepted_findings(raw, *, source_label: str = 'accepted_findings') -> list[dict]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f'{source_label} 必须是列表')
    out: list[dict] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f'{source_label}[{idx}] 必须是对象')
        cid = str(item.get('check_id') or '').strip()
        obj = str(item.get('object_name') or '').strip()
        if not cid or not obj:
            raise ValueError(f'{source_label}[{idx}] 必须包含非空 check_id 和 object_name')
        entry = {
            'check_id': cid,
            'object_name': obj,
            'reason': str(item.get('reason') or '设计已确认可接受').strip()[:300],
            'confirmed_by': str(item.get('confirmed_by') or 'designer').strip()[:80],
        }
        if item.get('category'):
            entry['category'] = str(item['category']).strip()
        if item.get('confirmed_at'):
            entry['confirmed_at'] = str(item['confirmed_at']).strip()
        out.append(entry)
    return out


def effective_accepted_findings(work, vendor: str | None = None, library: str | None = None) -> list[dict]:
    """Return per-library designer-confirmed acceptable finding waivers (read-only)."""
    if not (vendor and library):
        return []
    cfg = load_path_config(work)
    lib_raw = ((cfg.get('libraries') or {}).get(vendor) or {}).get(library)
    if isinstance(lib_raw, dict) and lib_raw.get('accepted_findings'):
        return _normalize_accepted_findings(lib_raw.get('accepted_findings'))
    return []


def update_workspace_config(work, updates: dict) -> dict:
    """Validate and atomically update workspace-level fields in `path_sources.json`."""
    if not isinstance(updates, dict):
        raise ValueError('配置更新内容必须是 JSON 对象')
    allowed_keys = {
        'raw_root', 'raw_roots', 'raw_link_roots', 'nl_root', 'nl_version',
        'update_raw', 'update_formal', 'update_index', 'auto_effective',
        'skip_parse_views', 'effective_init_policy', 'effective_scope', 'effective_exclude_patterns',
        'initial_delivery_tail', 'liberty_parse_filter',
        'plugin_modules', 'check_plugins', 'check_plugins_by_ip_type',
        'check_plugin_params', 'check_plugin_params_by_ip_type',
        'pvt_rc_custom_rules', 'path_normalization', 'trust_raw_stat_for_formal',
        'ignore_patterns', 'formal_excluded_paths', 'view_extensions', 'workbench',
    }
    unknown = sorted(set(updates) - allowed_keys)
    if unknown:
        raise ValueError(f'工作区配置包含未知字段: {", ".join(unknown)}')

    root = Path(work)
    with locked(root):
        cfg = deepcopy(load_path_config(root))
        for k, v in updates.items():
            if k == 'workbench':
                if not isinstance(v, dict):
                    raise ValueError('workbench 必须为对象')
                merged_wb = {**(cfg.get('workbench') or {}), **v}
                for wk in ('max_workers', 'index_page_size', 'json_inventory_page_size'):
                    if wk in merged_wb and merged_wb[wk] is None:
                        merged_wb.pop(wk, None)
                if 'diff_command' in merged_wb:
                    norm_dc = _normalize_diff_command(merged_wb['diff_command'])
                    if norm_dc is None:
                        merged_wb.pop('diff_command', None)
                    else:
                        merged_wb['diff_command'] = norm_dc
                cfg['workbench'] = merged_wb
            elif k == 'formal_excluded_paths':
                cfg[k] = formal_exclusion_paths(v)
            elif k == 'skip_parse_views':
                cfg['skip_parse_views'] = [] if v is None else _normalize_view_list(v, 'skip_parse_views')
            elif k == 'effective_init_policy':
                if v is None:
                    cfg.pop('effective_init_policy', None)
                else:
                    cfg['effective_init_policy'] = _validate_init_policy(v, 'effective_init_policy')
            elif k == 'effective_scope':
                if v is None:
                    cfg.pop('effective_scope', None)
                else:
                    cfg['effective_scope'] = _validate_effective_scope(v, 'effective_scope')
            elif k == 'effective_exclude_patterns':
                if v is None:
                    cfg.pop('effective_exclude_patterns', None)
                else:
                    cfg['effective_exclude_patterns'] = _normalize_exclude_patterns(v, 'effective_exclude_patterns')
            elif k == 'initial_delivery_tail':
                cfg['initial_delivery_tail'] = 0 if (v is None or v == 0) else _validate_tail_value(v, 'initial_delivery_tail')
            elif k == 'liberty_parse_filter':
                if v is None:
                    cfg['liberty_parse_filter'] = None
                else:
                    cfg['liberty_parse_filter'] = _validate_liberty_filter_dict(v, source_label='liberty_parse_filter')
            elif k == 'check_plugins':
                if v is None:
                    cfg.pop('check_plugins', None)
                else:
                    cfg['check_plugins'] = _normalize_plugin_policy(v, source_label='check_plugins')
            elif k == 'check_plugins_by_ip_type':
                if v is None:
                    cfg.pop('check_plugins_by_ip_type', None)
                elif not isinstance(v, dict):
                    raise ValueError('check_plugins_by_ip_type 必须是对象')
                else:
                    clean_map = {}
                    for ip_t, pol in v.items():
                        if not isinstance(ip_t, str) or not ip_t.strip():
                            raise ValueError('check_plugins_by_ip_type 存在无效 IP 类型名')
                        if pol is not None:
                            clean_map[ip_t.strip()] = _normalize_plugin_policy(pol, source_label=f'check_plugins_by_ip_type.{ip_t}')
                    cfg['check_plugins_by_ip_type'] = clean_map
            elif k == 'check_plugin_params':
                if v is None:
                    cfg.pop('check_plugin_params', None)
                elif isinstance(v, dict):
                    clean_pp = {}
                    for pname, pval in v.items():
                        if not isinstance(pname, str) or not pname.strip():
                            raise ValueError('check_plugin_params 存在无效插件名')
                        if pval is not None:
                            if not isinstance(pval, dict):
                                raise ValueError(f'check_plugin_params.{pname} 必须是 JSON 对象')
                            if pval:
                                clean_pp[pname.strip()] = deepcopy(pval)
                    cfg['check_plugin_params'] = clean_pp
                else:
                    raise ValueError('check_plugin_params 必须是 JSON 对象或 null')
            elif k == 'check_plugin_params_by_ip_type':
                if v is None:
                    cfg.pop('check_plugin_params_by_ip_type', None)
                elif isinstance(v, dict):
                    clean_map = {}
                    for ip_t, pmap in v.items():
                        if not isinstance(ip_t, str) or not ip_t.strip():
                            raise ValueError('check_plugin_params_by_ip_type 存在无效 IP 类型名')
                        if pmap is not None:
                            if not isinstance(pmap, dict):
                                raise ValueError(f'check_plugin_params_by_ip_type.{ip_t} 必须是 JSON 对象')
                            sub = {}
                            for pname, pval in pmap.items():
                                if pval is not None:
                                    if not isinstance(pval, dict):
                                        raise ValueError(f'check_plugin_params_by_ip_type.{ip_t}.{pname} 必须是 JSON 对象')
                                    if pval:
                                        sub[pname.strip()] = deepcopy(pval)
                            if sub:
                                clean_map[ip_t.strip()] = sub
                    cfg['check_plugin_params_by_ip_type'] = clean_map
                else:
                    raise ValueError('check_plugin_params_by_ip_type 必须是 JSON 对象或 null')
            elif k == 'pvt_rc_custom_rules':
                if v is None:
                    cfg.pop('pvt_rc_custom_rules', None)
                else:
                    compact_pr = _compact_pvt_rc_for_storage(_normalize_pvt_rc_custom_rules(v))
                    if compact_pr:
                        cfg['pvt_rc_custom_rules'] = compact_pr
                    else:
                        cfg.pop('pvt_rc_custom_rules', None)
            elif k == 'raw_roots':
                if v is None:
                    cfg['raw_roots'] = []
                elif isinstance(v, list) and all(isinstance(x, str) for x in v):
                    cfg['raw_roots'] = [x.strip() for x in v if x.strip()]
                else:
                    raise ValueError('raw_roots 必须是字符串数组')
            else:
                cfg[k] = v
        # Validate check plugin references before persisting
        if 'check_plugins' in updates or 'check_plugins_by_ip_type' in updates:
            from ai_lib_qor.checks.path_plugins import PATH_CHECK_PLUGINS
            reg = set(PATH_CHECK_PLUGINS.keys())
            for pol_label, pol in [
                ('check_plugins', cfg.get('check_plugins')),
                *((f'check_plugins_by_ip_type.{t}', p) for t, p in (cfg.get('check_plugins_by_ip_type') or {}).items()),
            ]:
                if isinstance(pol, dict):
                    for fld in ('enabled', 'disabled'):
                        bad = [p for p in (pol.get(fld) or []) if p not in reg]
                        if bad:
                            raise ValueError(f'{pol_label}.{fld} 包含未注册的检查插件: {", ".join(bad)}')
        save_path_config(root, cfg, already_locked=True)
    return get_workspace_config_view(root)


def update_library_config(work, vendor: str, library: str, updates: dict) -> dict:
    """Validate and atomically update per-library overrides in `path_sources.json`.

    Passing `None` for override fields (`skip_parse_views`, `initial_delivery_tail`,
    `liberty_parse_filter`, `check_plugins`) with `inherit_<field>: True` (or `None` when reset)
    removes the per-library override so it inherits workspace defaults cleanly.
    """
    from ai_lib_qor.sources.layout import SAFE, library_folder

    if not SAFE.fullmatch(vendor or '') or not SAFE.fullmatch(library or ''):
        raise ValueError('供应商或库名无效')
    if not isinstance(updates, dict):
        raise ValueError('单库配置更新内容必须是 JSON 对象')
    allowed_keys = {
        'ip_type', 'ip_list',
        'skip_parse_views', 'inherit_skip_parse_views',
        'effective_init_policy', 'inherit_effective_init_policy',
        'effective_scope', 'inherit_effective_scope',
        'effective_exclude_patterns', 'inherit_effective_exclude_patterns',
        'initial_delivery_tail', 'inherit_initial_delivery_tail',
        'liberty_parse_filter', 'inherit_liberty_parse_filter',
        'check_plugins', 'inherit_check_plugins',
        'check_plugin_params', 'inherit_check_plugin_params',
        'pvt_rc_custom_rules', 'inherit_pvt_rc_custom_rules',
        'accepted_findings', 'inherit_accepted_findings',
        'path_normalization', 'inherit_path_normalization',
    }
    unknown = sorted(set(updates) - allowed_keys)
    if unknown:
        raise ValueError(f'单库配置包含未知字段: {", ".join(unknown)}')

    root = Path(work)
    folder = library_folder(root, vendor, library)
    if not folder.is_dir():
        raise ValueError(f'库目录不存在: {vendor}/{library}')

    with locked(folder):
        with locked(root):
            cfg = deepcopy(load_path_config(root))
            lib_item = cfg.setdefault('libraries', {}).setdefault(vendor, {}).setdefault(library, {})

            if 'ip_type' in updates:
                raw_t = updates['ip_type']
                if raw_t is None or (isinstance(raw_t, str) and not raw_t.strip()):
                    lib_item.pop('ip_type', None)
                elif isinstance(raw_t, str):
                    lib_item['ip_type'] = raw_t.strip()
                else:
                    raise ValueError('ip_type 必须为字符串或 null')

            if 'ip_list' in updates:
                cleaned_ips = _clean_ip_list_input(updates['ip_list'])
                if cleaned_ips:
                    lib_item['ip_list'] = cleaned_ips
                else:
                    lib_item.pop('ip_list', None)

            if updates.get('inherit_skip_parse_views'):
                lib_item.pop('skip_parse_views', None)
            elif 'skip_parse_views' in updates:
                v = updates['skip_parse_views']
                lib_item['skip_parse_views'] = [] if v is None else _normalize_view_list(
                    v, f'libraries.{vendor}.{library}.skip_parse_views'
                )

            if updates.get('inherit_effective_init_policy'):
                lib_item.pop('effective_init_policy', None)
            elif 'effective_init_policy' in updates:
                v = updates['effective_init_policy']
                if v is None:
                    lib_item.pop('effective_init_policy', None)
                else:
                    lib_item['effective_init_policy'] = _validate_init_policy(
                        v, f'libraries.{vendor}.{library}.effective_init_policy'
                    )

            if updates.get('inherit_effective_scope'):
                lib_item.pop('effective_scope', None)
            elif 'effective_scope' in updates:
                v = updates['effective_scope']
                if v is None:
                    lib_item.pop('effective_scope', None)
                else:
                    lib_item['effective_scope'] = _validate_effective_scope(
                        v, f'libraries.{vendor}.{library}.effective_scope'
                    )

            if updates.get('inherit_effective_exclude_patterns'):
                lib_item.pop('effective_exclude_patterns', None)
            elif 'effective_exclude_patterns' in updates:
                v = updates['effective_exclude_patterns']
                if v is None:
                    lib_item.pop('effective_exclude_patterns', None)
                else:
                    lib_item['effective_exclude_patterns'] = _normalize_exclude_patterns(
                        v, f'libraries.{vendor}.{library}.effective_exclude_patterns'
                    )

            if updates.get('inherit_initial_delivery_tail'):
                lib_item.pop('initial_delivery_tail', None)
            elif 'initial_delivery_tail' in updates:
                v = updates['initial_delivery_tail']
                lib_item['initial_delivery_tail'] = 0 if (v is None or v == 0) else _validate_tail_value(
                    v, f'libraries.{vendor}.{library}.initial_delivery_tail'
                )

            if updates.get('inherit_liberty_parse_filter'):
                lib_item.pop('liberty_parse_filter', None)
            elif 'liberty_parse_filter' in updates:
                v = updates['liberty_parse_filter']
                if v is None:
                    lib_item['liberty_parse_filter'] = None
                else:
                    lib_item['liberty_parse_filter'] = _validate_liberty_filter_dict(
                        v, source_label=f'libraries.{vendor}.{library}.liberty_parse_filter'
                    )

            if updates.get('inherit_check_plugins'):
                lib_item.pop('check_plugins', None)
            elif 'check_plugins' in updates:
                v = updates['check_plugins']
                if v is None:
                    lib_item.pop('check_plugins', None)
                else:
                    pol = _normalize_plugin_policy(v, source_label=f'libraries.{vendor}.{library}.check_plugins')
                    from ai_lib_qor.checks.path_plugins import PATH_CHECK_PLUGINS
                    reg = set(PATH_CHECK_PLUGINS.keys())
                    for fld in ('enabled', 'disabled'):
                        bad = [p for p in (pol.get(fld) or []) if p not in reg]
                        if bad:
                            raise ValueError(f'libraries.{vendor}.{library}.check_plugins.{fld} 包含未注册的检查插件: {", ".join(bad)}')
                    # Ensure effective plugin set is non-empty
                    test_enabled = pol['enabled'] if pol['enabled'] is not None else list(PATH_CHECK_PLUGINS.keys())
                    rem = [p for p in test_enabled if p not in set(pol['disabled'] or [])]
                    if not rem:
                        raise ValueError('单库检查插件配置生效后为空，请至少保留一个启用的检查插件')
                    lib_item['check_plugins'] = pol

            if updates.get('inherit_check_plugin_params'):
                lib_item.pop('check_plugin_params', None)
            elif 'check_plugin_params' in updates:
                v = updates['check_plugin_params']
                if v is None:
                    lib_item.pop('check_plugin_params', None)
                elif isinstance(v, dict):
                    lib_item['check_plugin_params'] = deepcopy(v)
                else:
                    raise ValueError('check_plugin_params 必须是 JSON 对象或 null')

            if updates.get('inherit_pvt_rc_custom_rules'):
                lib_item.pop('pvt_rc_custom_rules', None)
            elif 'pvt_rc_custom_rules' in updates:
                v = updates['pvt_rc_custom_rules']
                if v is None:
                    lib_item.pop('pvt_rc_custom_rules', None)
                else:
                    compact_pr = _compact_pvt_rc_for_storage(_normalize_pvt_rc_custom_rules(
                        v, source_label=f'libraries.{vendor}.{library}.pvt_rc_custom_rules',
                    ))
                    if compact_pr:
                        lib_item['pvt_rc_custom_rules'] = compact_pr
                    else:
                        lib_item.pop('pvt_rc_custom_rules', None)

            if updates.get('inherit_accepted_findings'):
                lib_item.pop('accepted_findings', None)
            elif 'accepted_findings' in updates:
                v = updates['accepted_findings']
                if v is None or v == []:
                    lib_item.pop('accepted_findings', None)
                else:
                    lib_item['accepted_findings'] = _normalize_accepted_findings(
                        v, source_label=f'libraries.{vendor}.{library}.accepted_findings',
                    )

            if updates.get('inherit_path_normalization'):
                lib_item.pop('path_normalization', None)
            elif 'path_normalization' in updates:
                v = updates['path_normalization']
                if v is None:
                    lib_item.pop('path_normalization', None)
                elif isinstance(v, dict):
                    from .file_identity import normalize_path_policy
                    pol = normalize_path_policy(v)
                    stored_pn: dict = {}
                    if 'enabled' in v:
                        stored_pn['enabled'] = pol['enabled']
                    if pol['strip_prefixes']:
                        stored_pn['strip_prefixes'] = pol['strip_prefixes']
                    if pol['strip_patterns']:
                        stored_pn['strip_patterns'] = pol['strip_patterns']
                    if stored_pn:
                        lib_item['path_normalization'] = stored_pn
                    else:
                        lib_item.pop('path_normalization', None)
                else:
                    raise ValueError('path_normalization 必须是 JSON 对象或 null')

            save_path_config(root, cfg, already_locked=True)
    return get_library_config_view(root, vendor, library)
