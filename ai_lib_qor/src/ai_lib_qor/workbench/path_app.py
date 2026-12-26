"""Local three-level workbench app factory assembling modular page, action, and API routes."""
import gzip
import hmac
import ipaddress
import os
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, abort, g, has_request_context, request, send_from_directory, session
from jinja2 import ChoiceLoader, FileSystemLoader

from ai_lib_qor.application.path_storage import StorageStatsCache
from ai_lib_qor.sources.layout import library_folder
from ai_lib_qor.sources.config_reader import load_work_config, raw_root_values
from .jobs import JobManager
from .read_cache import WorkbenchReadCache
from .routes_actions import register_action_routes
from .routes_api import register_api_routes
from .routes_pages import register_page_routes


def create_path_app(work_root, *, subprocess_jobs: bool | None = None):
    work = Path(work_root).resolve(strict=True)
    if not work.is_dir():
        raise ValueError('工作目录不存在')
    from ai_lib_qor.application.plugin_loader import load_configured_plugins
    from ai_lib_qor.reporting.fragment_env import WEB_ASSETS_DIR, WEB_FRAGMENTS_DIR
    from ai_lib_qor.reporting.static_portal import disable_auto_portal_sync, enable_auto_portal_sync
    load_configured_plugins(work)
    enable_auto_portal_sync(work)
    app = Flask(__name__)
    app.jinja_loader = ChoiceLoader([app.jinja_loader, FileSystemLoader(str(WEB_FRAGMENTS_DIR))])
    app.secret_key = os.urandom(32)

    @app.get('/shared-assets/<path:filename>')
    def shared_assets(filename: str):
        return send_from_directory(str(WEB_ASSETS_DIR), filename)
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Strict')
    settings = load_work_config(work).get('workbench', {})
    if not isinstance(settings, dict):
        raise ValueError('workbench 必须为对象')
    host, port = settings.get('host', '127.0.0.1'), settings.get('port', 5050)
    if not isinstance(host, str) or not host.strip() or type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('workbench.host 或 workbench.port 无效')
    clients = settings.get('allowed_clients', [])
    hosts = settings.get('allowed_hosts', [])
    if any(not isinstance(values, list) or any(not isinstance(value, str) or not value.strip() for value in values)
           for values in (clients, hosts)):
        raise ValueError('workbench.allowed_clients 和 allowed_hosts 必须为字符串数组')
    networks = tuple(ipaddress.ip_network(value) for value in ['127.0.0.0/8', '::1/128', *clients])
    allowed_hosts = {'localhost', '127.0.0.1', '::1', *(value.lower().strip('[]') for value in hosts)}
    from ai_lib_qor.application.path_config import workbench_runtime_settings
    runtime_cfg = workbench_runtime_settings(work)
    app.config.update(
        QOR_BIND_HOST=host,
        QOR_BIND_PORT=port,
        QOR_MAX_WORKERS=runtime_cfg['max_workers'],
        QOR_INDEX_PAGE_SIZE=runtime_cfg['index_page_size'],
        QOR_JSON_INVENTORY_PAGE_SIZE=runtime_cfg['json_inventory_page_size'],
    )
    env_sub = os.environ.get('AI_LIB_QOR_SUBPROCESS_JOBS')
    if subprocess_jobs is not None:
        use_subprocess = bool(subprocess_jobs)
    elif env_sub is not None and env_sub.strip() != '':
        use_subprocess = env_sub.strip().lower() in ('1', 'true', 'yes', 'on')
    else:
        use_subprocess = bool(settings.get('subprocess_jobs', False))
    jobs = JobManager(max_workers=runtime_cfg['max_workers'], work_root=work, subprocess_jobs=use_subprocess)
    jobs.add_shutdown_hook(lambda wait=True: disable_auto_portal_sync(work, wait=wait))
    read_cache = WorkbenchReadCache(work)
    app.extensions['jobs'] = jobs
    app.extensions['read_cache'] = read_cache

    @app.before_request
    def security():
        try:
            addr = ipaddress.ip_address(request.remote_addr)
            request_host = urlsplit('//' + request.host).hostname
        except ValueError:
            abort(403)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        if request_host not in allowed_hosts or not any(addr in network for network in networks):
            abort(403)
        if 'csrf' not in session:
            session['csrf'] = os.urandom(32).hex()
        token = request.form.get('csrf') or request.headers.get('X-CSRF-Token', '')
        if request.method == 'POST' and not hmac.compare_digest(session['csrf'], token):
            abort(403)

    def scope():
        vendor = request.values.get('vendor', '')
        library = request.values.get('library', '')
        try:
            folder = library_folder(work, vendor, library)
        except ValueError:
            abort(400)
        if not folder.is_dir():
            abort(404)
        return vendor, library, folder

    def index_state(vendor, library, folder):
        try:
            from ai_lib_qor.application.path_query import PathDataQuery
            return PathDataQuery(work).index(vendor, library), None
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return None, str(exc)

    def source_config():
        from ai_lib_qor.application.path_config import load_path_config, update_options
        value = load_path_config(work)
        raw_paths = raw_root_values(value)
        return {**value, **update_options(value),
                'raw_roots': [raw_paths] if isinstance(raw_paths, str) else raw_paths or []}

    @app.template_filter('clean_warning')
    def _clean_warning_filter(text):
        s = str(text or '')
        prefix = str(work.resolve()) + '/libraries/'
        alt_prefix = str(work) + '/libraries/'
        for p in (prefix, alt_prefix):
            if s.startswith(p):
                s = s[len(p):]
                break
            elif p in s:
                s = s.replace(p, '')
        return s

    @app.template_filter('actor_label')
    def _actor_label_filter(actor):
        mapping = {
            'web': '页面操作',
            'web-async': '页面触发',
            'web-auto': '自动推进',
            'web-manual': '手工操作',
            'automatic': '自动推进',
            'local': '本地执行',
            'cli': '命令行',
        }
        key = str(actor or '').strip()
        return mapping.get(key, key or '系统')

    @app.template_filter('run_state_label')
    def _run_state_label_filter(state):
        mapping = {
            'SUCCEEDED': '已完成',
            'PARTIAL': '部分完成',
            'FAILED': '执行失败',
            'RUNNING': '运行中',
            'NOT_CHECKED': '尚未检查',
        }
        key = str(state or '').strip()
        return mapping.get(key, key or '未知')

    @app.template_filter('baseline_label')
    def _baseline_label_filter(baseline):
        if baseline == '__prev_file__':
            return '按文件上一交付'
        if baseline in (None, '', '__none__'):
            return '仅单版自检'
        return str(baseline)

    @app.template_filter('parse_status_label')
    def _parse_status_label_filter(state):
        mapping = {
            'PARSED': '已解析',
            'COMPLETE': '完整解析',
            'PARTIAL': '部分解析',
            'FAILED': '解析失败',
            'NOT_CHECKED': '未解析',
            'UNSUPPORTED': '暂不支持',
            'SKIPPED': '已跳过',
        }
        key = str(state or '').strip()
        return mapping.get(key, key or '未解析')

    @app.template_filter('acceptance_action_label')
    def _acceptance_action_label_filter(action):
        mapping = {
            'ACCEPT': '确认签核',
            'ROLLBACK': '签核回退',
        }
        key = str(action or '').strip()
        return mapping.get(key, key or '签核变更')

    @app.template_filter('web_quality_label')
    def _web_quality_label_filter(text):
        s = str(text or '').strip()
        if not s:
            return '尚未检查'
        exact = {
            '已覆盖范围通过': '范围通过',
            '未检查': '尚未检查',
            '记录损坏（Schema 无效）': '报告格式损坏',
        }
        if s in exact:
            return exact[s]
        return s.replace('无结论', '无法判定')

    @app.template_filter('source_match_label')
    def _source_match_label_filter(match_code):
        mapping = {
            'MATCHED_RAW': '已匹配 RAW',
            'UNVERIFIED': '未核验',
            'UNRESOLVED': '未解析',
            'BROKEN': '软链失效',
        }
        key = str(match_code or '').strip()
        return mapping.get(key, key or '未核验')

    @app.template_filter('historical_content_label')
    def _historical_content_label_filter(status):
        mapping = {
            'UNVERIFIED': '未核验历史快照',
            'VERIFIED': '已核验一致',
            'MATCH': '历史内容一致',
            'CHANGED': '历史内容已变更',
            'MISMATCH': '历史内容已变更',
        }
        key = str(status or '').strip()
        return mapping.get(key, key or '未核验历史快照')

    @app.template_filter('compact_parse_note')
    def _compact_parse_note_filter(note, status=''):
        txt = str(note or '').strip()
        st = str(status or '').strip().upper()
        if not txt:
            return ''
        if st == 'FAILED':
            return txt
        if st == 'PARSED':
            if '部分解析' in txt or 'PARTIAL' in txt.upper():
                return '部分解析'
            if txt.startswith('仅覆盖'):
                return ''
            return ''
        if 'liberty_parse_filter' in txt or '抽样' in txt:
            return '未入选'
        if 'skip_parse_views' in txt or '跳过' in txt:
            return '按策略跳过'
        if '暂不支持' in txt or '不支持' in txt or st == 'UNSUPPORTED':
            return '暂不支持'
        return txt[:28] + ('…' if len(txt) > 28 else '')

    from ai_lib_qor.checks.path_plugins import (
        PLUGIN_DIFF_TYPE_ZH as _PLUGIN_DIFF_TYPE_ZH,
        RULE_CATEGORY_ZH as _RULE_CATEGORY_ZH,
        canonical_rule_title as _canonical_rule_title,
        diff_type_css_class as _diff_type_css_class,
        diff_type_label as _diff_type_label,
        get_plugin_meta as _get_plugin_meta,
    )
    app.jinja_env.globals['PLUGIN_DIFF_TYPE_ZH'] = _PLUGIN_DIFF_TYPE_ZH
    app.jinja_env.globals['RULE_CATEGORY_ZH'] = _RULE_CATEGORY_ZH
    app.jinja_env.globals['diff_type_label'] = _diff_type_label
    app.jinja_env.globals['diff_type_css_class'] = _diff_type_css_class
    app.jinja_env.globals['get_plugin_meta'] = _get_plugin_meta

    @app.template_filter('rule_category_label')
    def _rule_category_label_filter(cat):
        key = str(cat or '').strip().upper()
        return _RULE_CATEGORY_ZH.get(key, key or '内容解析检查')

    @app.template_filter('short_rule_title')
    def _short_rule_title_filter(desc, rule_id=''):
        return _canonical_rule_title(rule_id, desc)

    def request_signature():
        if has_request_context():
            sig = getattr(g, '_work_signature', None)
            if sig is None:
                sig = read_cache.signature()
                g._work_signature = sig
            return sig
        return read_cache.signature()

    def sidebar_signature():
        if has_request_context():
            sig = getattr(g, '_sidebar_signature', None)
            if sig is None:
                sig = read_cache.sidebar_signature()
                g._sidebar_signature = sig
            return sig
        return read_cache.sidebar_signature()

    def library_signature(vendor: str, library: str):
        if has_request_context():
            cache_map = getattr(g, '_library_signatures', None)
            if cache_map is None:
                cache_map = {}
                g._library_signatures = cache_map
            key = (vendor, library)
            if key not in cache_map:
                cache_map[key] = read_cache.library_signature(vendor, library)
            return cache_map[key]
        return read_cache.library_signature(vendor, library)

    _COMPRESSIBLE_TYPES = frozenset({
        'text/html',
        'application/json',
        'text/css',
        'application/javascript',
        'text/javascript',
        'image/svg+xml',
    })
    _static_gz_cache: dict[tuple[str, int, int], bytes] = {}

    def _set_vary_accept_encoding(response):
        vary = response.headers.get('Vary')
        if not vary:
            response.headers['Vary'] = 'Accept-Encoding'
        elif 'accept-encoding' not in vary.lower():
            response.headers['Vary'] = vary + ', Accept-Encoding'

    @app.after_request
    def _invalidate_cache_after_write(response):
        if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            read_cache.invalidate()
            if has_request_context():
                g._work_signature = None
                g._sidebar_signature = None
                g._library_signatures = None
        if (
            response.status_code == 200
            and 'Content-Encoding' not in response.headers
            and response.mimetype in _COMPRESSIBLE_TYPES
            and 'gzip' in (request.headers.get('Accept-Encoding') or '').lower()
        ):
            if response.direct_passthrough:
                if request.endpoint == 'static' and app.static_folder:
                    rel_fn = (request.view_args or {}).get('filename') or ''
                    try:
                        sf = (Path(app.static_folder) / rel_fn).resolve()
                        if sf.is_file() and sf.is_relative_to(Path(app.static_folder).resolve()):
                            st = sf.stat()
                            if st.st_size >= 1024:
                                skey = (str(sf), st.st_mtime_ns, st.st_size)
                                gz_body = _static_gz_cache.get(skey)
                                if gz_body is None:
                                    gz_body = gzip.compress(sf.read_bytes(), compresslevel=6)
                                    if len(_static_gz_cache) > 64:
                                        _static_gz_cache.clear()
                                    _static_gz_cache[skey] = gz_body
                                if len(gz_body) < st.st_size:
                                    response.close()
                                    response.direct_passthrough = False
                                    response.set_data(gz_body)
                                    response.headers['Content-Encoding'] = 'gzip'
                                    response.headers['Content-Length'] = str(len(gz_body))
                                    _set_vary_accept_encoding(response)
                    except OSError:
                        pass
            else:
                raw_body = response.get_data()
                if len(raw_body) >= 1024:
                    gz_body = gzip.compress(raw_body, compresslevel=5)
                    if len(gz_body) < len(raw_body):
                        response.set_data(gz_body)
                        response.headers['Content-Encoding'] = 'gzip'
                        response.headers['Content-Length'] = str(len(gz_body))
                        _set_vary_accept_encoding(response)
        return response

    def _static_asset_version() -> str:
        if not app.static_folder:
            return '1'
        static_root = Path(app.static_folder)
        mtimes = []
        for pattern in ('*.css', '*.js'):
            for fp in static_root.glob(pattern):
                try:
                    mtimes.append(int(fp.stat().st_mtime))
                except OSError:
                    pass
        for fp in WEB_ASSETS_DIR.glob('*.css'):
            try:
                mtimes.append(int(fp.stat().st_mtime))
            except OSError:
                pass
        return str(max(mtimes)) if mtimes else '1'

    _asset_version = _static_asset_version()

    def load_libraries():
        cfg = source_config() or {}
        libs_cfg = cfg.get('libraries') if isinstance(cfg.get('libraries'), dict) else {}
        out = []
        try:
            for f in sorted((work / 'libraries').glob('*/*')):
                if f.is_dir() and not f.is_symlink() and not f.parent.is_symlink():
                    vname, lname = f.parent.name, f.name
                    v_cfg = libs_cfg.get(vname) if isinstance(libs_cfg.get(vname), dict) else {}
                    l_cfg = v_cfg.get(lname) if isinstance(v_cfg.get(lname), dict) else {}
                    ip_type = str(l_cfg.get('ip_type') or '').strip()
                    out.append({'vendor': vname, 'library': lname, 'ip_type': ip_type})
        except OSError:
            pass
        return out

    @app.context_processor
    def common():
        lib_list = read_cache.get_or_compute('sidebar_all_libraries', load_libraries, sig=sidebar_signature())
        total_libs = len(lib_list)
        vendor_counts = {}
        iptype_counts = {}
        for item in lib_list:
            vendor_counts[item['vendor']] = vendor_counts.get(item['vendor'], 0) + 1
            if item.get('ip_type'):
                iptype_counts[item['ip_type']] = iptype_counts.get(item['ip_type'], 0) + 1
        sidebar_vendors = sorted(vendor_counts.items())
        sidebar_ip_types = sorted(iptype_counts.items())
        sidebar_compact = total_libs > 50
        sidebar_grouped = (not sidebar_compact) and total_libs > 8 and len(sidebar_vendors) > 1
        if sidebar_compact:
            cur_v = request.args.get('vendor') or ''
            cur_l = request.args.get('library') or ''
            compact_list = [x for x in lib_list if x['vendor'] == cur_v and x['library'] == cur_l]
            for item in lib_list:
                if len(compact_list) >= 24:
                    break
                if item not in compact_list:
                    compact_list.append(item)
            sidebar_libs = compact_list
        else:
            sidebar_libs = lib_list
        from ai_lib_qor.application.path_config import effective_diff_command
        return {
            'csrf': session.get('csrf'),
            'work_root': str(work),
            'diff_command': effective_diff_command(work),
            'notice': session.pop('path_notice', None),
            'all_libraries': sidebar_libs,
            'all_libraries_total': total_libs,
            'sidebar_compact': sidebar_compact,
            'sidebar_grouped': sidebar_grouped,
            'sidebar_vendors': sidebar_vendors,
            'sidebar_ip_types': sidebar_ip_types,
            'asset_version': _asset_version,
        }

    ctx = {
        'work': work,
        'jobs': jobs,
        'read_cache': read_cache,
        'request_signature': request_signature,
        'sidebar_signature': sidebar_signature,
        'library_signature': library_signature,
        'storage_cache': StorageStatsCache(),
        'scope': scope,
        'index_state': index_state,
        'source_config': source_config,
        'load_libraries': load_libraries,
    }
    register_page_routes(app, ctx)
    register_action_routes(app, ctx)
    register_api_routes(app, ctx)
    return app
