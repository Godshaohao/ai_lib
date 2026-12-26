"""Thin Layer-5 view-model wrapper delegating Static Portal HTML rendering to `reporting/web_fragments/portal/`.

Performance & compatibility invariants (preserved inside `portal/*.html`):
- 100% `file://` compatible (zero `fetch()` calls; cross-library search via `<script defer src="portal_search_index.js">`).
- Lazy tab hydration + 50-row windowed pagination + 120ms input debounce.
- Unified deep engineering teal palette from `reporting/web_assets/tokens.css` + `portal_shell.css`.
"""
from __future__ import annotations

from typing import Any

from .fragment_env import render_fragment, safe_json_for_script


def _safe_json_for_script(obj: Any) -> str:
    """Backward-compatible helper delegating to Layer-5 `fragment_env.safe_json_for_script`."""
    return str(safe_json_for_script(obj))


def _quality_tag_cls(code: str | None) -> str:
    c = str(code or '').upper()
    if c in ('SCOPE_PASS', 'PASS', 'SUCCEEDED'):
        return 'tag-ok'
    if c in ('FAIL', 'CORRUPT', 'ERROR'):
        return 'tag-fail'
    if c in ('PARTIAL', 'INCONCLUSIVE', 'WARN', 'WARNING', 'ISSUES_FOUND'):
        return 'tag-warn'
    return 'tag-muted'


def render_portal_index_html(model: dict[str, Any]) -> str:
    """Render top-level static `<work>/index.html` from Layer-5 `portal/portal_index.html`."""
    formal = model.get('formal') or {'has_formal': False}
    has_formal = bool(formal.get('has_formal'))
    inline_payload = {
        'generated_at': model.get('generated_at'),
        'tracks': model.get('tracks') or [],
        'ip_types': model.get('ip_types') or [],
        'vendors': model.get('vendors') or [],
        'formal': formal,
    }
    return render_fragment(
        'portal/portal_index.html',
        generated_at=str(model.get('generated_at') or ''),
        work_label=str(model.get('work_name') or 'ai_lib_qor'),
        totals=model.get('totals') or {},
        formal=formal,
        has_formal=has_formal,
        overview_excel_href=model.get('overview_excel_href'),
        formal_excel_href=formal.get('catalog_excel_href') if has_formal else None,
        search_js=model.get('search_index_href') or 'portal_search_index.js',
        inline_payload=inline_payload,
    )


def render_portal_detail_html(model: dict[str, Any]) -> str:
    """Render per-library/per-track static `portal_detail[__<IP>].html` from Layer-5 `portal/portal_detail.html`."""
    vendor = str(model.get('vendor') or '')
    library = str(model.get('library') or '')
    business_ip = model.get('business_ip')
    title_label = f'{vendor} / {library}' + (f' · {business_ip}' if business_ip else '')

    download_buttons = [
        {'href': model.get(key), 'label': label, 'primary': primary}
        for key, label, primary in (
            ('check_html_href', '最新检查离线 HTML', True),
            ('check_excel_href', '单版检查 Excel', False),
            ('timeline_excel_href', '跨版演进 Excel', False),
            ('overall_html_href', '整库演进 HTML', False),
            ('overall_excel_href', '整库演进 Excel', False),
        )
    ]

    checks = model.get('check_items') or []
    result_zh = {'PASS': '通过', 'FAIL': '失败', 'INCONCLUSIVE': '无法判定', 'NOT_APPLICABLE': '不适用'}

    def _rule_vm(item: dict[str, Any]) -> dict[str, str]:
        res = str(item.get('result') or '').upper()
        return {
            'title': str(item.get('title') or item.get('check_id') or ''),
            'check_id': str(item.get('check_id') or ''),
            'detail': str(item.get('detail') or ''),
            'row_cls': 'is-fail' if res == 'FAIL' else ('is-warn' if res == 'INCONCLUSIVE' else ''),
            'tag_cls': _quality_tag_cls(res),
            'result_label': result_zh.get(res, res or '—'),
        }

    attention_rules = [_rule_vm(c) for c in checks if str(c.get('result') or '').upper() not in ('PASS', 'NOT_APPLICABLE')]
    passed_rules = [_rule_vm(c) for c in checks if str(c.get('result') or '').upper() in ('PASS', 'NOT_APPLICABLE')]

    evo_payload = model.get('evolution') or {'revisions': [], 'macros': [], 'cells': [], 'corners': []}
    member_payload = {
        'views': sorted({m.get('view', '') for m in (model.get('members') or []) if m.get('view')}),
        'members': model.get('members') or [],
        'revisions': model.get('revisions') or [],
    }
    evo_count = (
        len(evo_payload.get('macros') or [])
        + len(evo_payload.get('cells') or [])
        + len(evo_payload.get('corners') or [])
    )

    return render_fragment(
        'portal/portal_detail.html',
        title_label=title_label,
        ip_type=str(model.get('ip_type') or '未分类'),
        back_href=str(model.get('back_index_href') or '../../../index.html'),
        generated_at=str(model.get('generated_at') or ''),
        latest_rev=str(model.get('latest_revision') or '—'),
        accepted_rev=model.get('accepted_revision'),
        revision_count=int(model.get('revision_count') or 0),
        quality_tag_cls=_quality_tag_cls(model.get('quality_code')),
        quality_text=str(model.get('quality_text') or '待检查'),
        failed_cnt=int(model.get('failed_checks') or 0),
        inc_cnt=int(model.get('inconclusive_checks') or 0),
        summary_line=str(model.get('summary_line') or '暂无检查摘要'),
        download_buttons=download_buttons,
        check_html_href=model.get('check_html_href'),
        checks_count=len(checks),
        attention_rules=attention_rules,
        passed_rules=passed_rules,
        evo_count=evo_count,
        mem_count=len(member_payload['members']),
        evo_payload=evo_payload,
        member_payload=member_payload,
    )
