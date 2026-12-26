"""Compatibility facade re-exporting modular Layer-5 enrichment helpers (strictly zero Flask imports)."""
from ._enrichment_change_brief import (
    _fmt_change_val,
    _humanize_attr,
    _resolve_fact_payload,
    build_macro_summary_for_check,
    build_version_change_brief,
)
from ._enrichment_labels import (
    _CORNER_NOISE_RE,
    _DOC_NAME_HINTS,
    _DOC_TEXT_EXTS,
    _README_HINTS,
    _match_waiver,
    _normalize_detail_sig,
    build_delivery_delta_summary,
    build_pvt_inventory_for_report,
    build_root_cause_summary,
    check_status_zh,
    extract_readme_digest_for_report,
    parse_status_zh,
)
from ._enrichment_narrative import (
    build_formal_narrative_zh,
    build_version_narrative_zh,
)
from ._enrichment_stats import (
    _VIEW_SHORT_EXT,
    compute_parse_coverage_stats,
    compute_substantive_change_stats,
    summarize_blocker_lines,
)

__all__ = [
    '_CORNER_NOISE_RE',
    '_DOC_NAME_HINTS',
    '_DOC_TEXT_EXTS',
    '_README_HINTS',
    '_VIEW_SHORT_EXT',
    '_fmt_change_val',
    '_humanize_attr',
    '_match_waiver',
    '_normalize_detail_sig',
    '_resolve_fact_payload',
    'build_delivery_delta_summary',
    'build_formal_narrative_zh',
    'build_macro_summary_for_check',
    'build_pvt_inventory_for_report',
    'build_root_cause_summary',
    'build_version_change_brief',
    'build_version_narrative_zh',
    'check_status_zh',
    'compute_parse_coverage_stats',
    'compute_substantive_change_stats',
    'extract_readme_digest_for_report',
    'parse_status_zh',
    'summarize_blocker_lines',
]
