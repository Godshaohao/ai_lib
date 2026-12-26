"""ai_lib_qor: artifact-oriented library quality tools (package composition root)."""
from ai_lib_qor.versions.runtime import register_hook


def _wire_default_hooks() -> None:
    """Register lazy default hooks at package composition root so lower layers stay strict DAG."""

    def _legacy_post_inventory(work, result, **kwargs):
        from ai_lib_qor.application.path_refresh import _complete_legacy_build
        return _complete_legacy_build(work, result, **kwargs)

    def _render_excel_from_check(work, vendor, library, check_filename, excel_path=None):
        from ai_lib_qor.reporting.check_renderer import render_excel_from_check
        return render_excel_from_check(work, vendor, library, check_filename, excel_path=excel_path)

    def _render_html_from_check(work, vendor, library, check_filename, html_path=None):
        from ai_lib_qor.reporting.check_renderer import render_html_from_check
        return render_html_from_check(work, vendor, library, check_filename, html_path=html_path)

    def _render_excel_from_formal_check(work, vendor, library, check_filename, excel_path=None):
        from ai_lib_qor.reporting.check_renderer import render_excel_from_formal_check
        return render_excel_from_formal_check(work, vendor, library, check_filename, excel_path=excel_path)

    def _render_html_from_formal_check(work, vendor, library, check_filename, html_path=None):
        from ai_lib_qor.reporting.check_renderer import render_html_from_formal_check
        return render_html_from_formal_check(work, vendor, library, check_filename, html_path=html_path)

    def _render_overall_excel_from_saved(work, vendor, library, overall_filename, excel_path=None):
        from ai_lib_qor.reporting.check_renderer import render_overall_excel_from_saved
        return render_overall_excel_from_saved(work, vendor, library, overall_filename, excel_path=excel_path)

    def _render_overall_html_from_saved(work, vendor, library, overall_filename, html_path=None, *, live_index=None):
        from ai_lib_qor.reporting.check_renderer import render_overall_html_from_saved
        return render_overall_html_from_saved(
            work, vendor, library, overall_filename, html_path=html_path, live_index=live_index,
        )

    def _render_overall_excel_rows(work, vendor, library, rows, excel_path, *, business_ip=None, ip_type=None):
        from ai_lib_qor.reporting.check_renderer import render_overall_excel_rows
        return render_overall_excel_rows(
            work,
            vendor,
            library,
            rows,
            excel_path,
            business_ip=business_ip,
            ip_type=ip_type,
        )

    def _catalog_sync_library(work, vendor, library, *, best_effort=True):
        from ai_lib_qor.application.catalog_projection import sync_library_projection
        return sync_library_projection(work, vendor, library, best_effort=best_effort)

    def _catalog_invalidate_freshness(work):
        from ai_lib_qor.application.catalog_projection import invalidate_projection_freshness_cache
        return invalidate_projection_freshness_cache(work)

    def _read_projected_activity(work, **kwargs):
        from ai_lib_qor.application.catalog_projection import is_projection_fresh_readonly, query_catalog_activity_deliveries
        if is_projection_fresh_readonly(work):
            return query_catalog_activity_deliveries(work, ensure_fresh=False, **kwargs)
        return None

    def _read_projected_inventory(work, **kwargs):
        from ai_lib_qor.application.catalog_projection import is_projection_fresh_readonly, query_catalog_json_inventory
        if is_projection_fresh_readonly(work):
            return query_catalog_json_inventory(work, ensure_fresh=False, **kwargs)
        return None

    def _query_refresh_status(work, *, limit):
        from ai_lib_qor.application.path_refresh import refresh_status
        return refresh_status(work, limit=limit)

    def _query_file(work, vendor, library, view, path, *, revision=None, version=None):
        from ai_lib_qor.application.path_query import PathDataQuery
        return PathDataQuery(work).file(vendor, library, view, path, revision=revision, version=version)

    def _portal_schedule_sync(work, vendor=None, library=None):
        from ai_lib_qor.reporting.static_portal import schedule_portal_sync
        return schedule_portal_sync(work, vendor, library, only_if_enabled=True)

    register_hook('sources.post_inventory', _legacy_post_inventory)
    register_hook('catalog.sync_library', _catalog_sync_library)
    register_hook('catalog.invalidate_freshness', _catalog_invalidate_freshness)
    register_hook('catalog.read_activity', _read_projected_activity)
    register_hook('catalog.read_inventory', _read_projected_inventory)
    register_hook('query.refresh_status', _query_refresh_status)
    register_hook('query.file', _query_file)
    register_hook('reporting.render_excel_from_check', _render_excel_from_check)
    register_hook('reporting.render_html_from_check', _render_html_from_check)
    register_hook('reporting.render_excel_from_formal_check', _render_excel_from_formal_check)
    register_hook('reporting.render_html_from_formal_check', _render_html_from_formal_check)
    register_hook('reporting.render_overall_excel_from_saved', _render_overall_excel_from_saved)
    register_hook('reporting.render_overall_html_from_saved', _render_overall_html_from_saved)
    register_hook('reporting.render_overall_excel_rows', _render_overall_excel_rows)
    register_hook('portal.schedule_sync', _portal_schedule_sync)


_wire_default_hooks()
