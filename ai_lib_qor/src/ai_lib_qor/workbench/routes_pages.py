"""Page route coordinator delegating to modular overview, library, formal, and report route modules."""
from ai_lib_qor.application.path_query import collect_json_inventory as _collect_json_inventory  # noqa: F401
from .routes_pages_formal import register_formal_routes
from .routes_pages_helpers import (  # noqa: F401
    _SAFE_DL_SEG,
    _clean_dl_token,
    _friendly_export_name,
    _resolve_library_track,
)
from .routes_pages_library import register_library_routes
from .routes_pages_overview import register_overview_routes
from .routes_pages_reports import register_report_routes


def register_page_routes(app, ctx):
    register_overview_routes(app, ctx)
    register_library_routes(app, ctx)
    register_formal_routes(app, ctx)
    register_report_routes(app, ctx)
