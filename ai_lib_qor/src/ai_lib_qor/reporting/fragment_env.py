"""Layer-5 shared Jinja2 fragment environment and web_assets loader (strictly zero Flask/Layer-6 imports)."""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from ai_lib_qor.checks.path_plugins import (
    RULE_CATEGORY_ZH,
    canonical_rule_title,
    diff_type_css_class,
    diff_type_label,
    get_plugin_meta,
)

REPORTING_DIR = Path(__file__).resolve().parent
WEB_ASSETS_DIR = REPORTING_DIR / 'web_assets'
WEB_FRAGMENTS_DIR = REPORTING_DIR / 'web_fragments'


def safe_json_for_script(obj: Any) -> Markup:
    """Serialize JSON safely for embedding inside `<script>` tags (prevents `</script>` breakout)."""
    raw = (
        json.dumps(obj, ensure_ascii=False, separators=(',', ':'))
        .replace('<', '\\u003c')
        .replace('>', '\\u003e')
        .replace('&', '\\u0026')
    )
    return Markup(raw)


@lru_cache(maxsize=16)
def read_web_asset(filename: str) -> str:
    """Read a packaged CSS asset from `reporting/web_assets/` (cached in memory)."""
    target = (WEB_ASSETS_DIR / filename).resolve()
    if WEB_ASSETS_DIR.resolve() not in target.parents or not target.is_file():
        raise FileNotFoundError(f'Unknown shared web asset: {filename}')
    return target.read_text(encoding='utf-8').strip()


def load_shared_css(*filenames: str) -> Markup:
    """Concatenate packaged Layer-5 CSS files for inlining into offline HTML or Static Portal."""
    return Markup('\n'.join(read_web_asset(name) for name in filenames))


@lru_cache(maxsize=1)
def get_fragment_env() -> Environment:
    """Return singleton cached Jinja2 environment over `reporting/web_fragments/`."""
    env = Environment(
        loader=FileSystemLoader(str(WEB_FRAGMENTS_DIR)),
        autoescape=select_autoescape(['html', 'xml']),
    )
    env.filters['safe_json_for_script'] = safe_json_for_script
    env.filters['short_rule_title'] = lambda desc, rule_id='': canonical_rule_title(rule_id, desc)
    env.globals['RULE_CATEGORY_ZH'] = RULE_CATEGORY_ZH
    env.globals['canonical_rule_title'] = canonical_rule_title
    env.globals['diff_type_label'] = diff_type_label
    env.globals['diff_type_css_class'] = diff_type_css_class
    env.globals['get_plugin_meta'] = get_plugin_meta
    env.globals['load_shared_css'] = load_shared_css
    return env


def render_fragment(template_name: str, **context: Any) -> str:
    """Render a Layer-5 Jinja2 fragment or report template to an HTML string."""
    return get_fragment_env().get_template(template_name).render(**context)
