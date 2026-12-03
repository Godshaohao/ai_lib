"""Authoritative per-library Review Notes (`log/review_notes.jsonl`) pinned from QoR Advisor sessions.

Invariants:
- Stored under `work/libraries/<vendor>/<library>/log/review_notes.jsonl` (classified as `audit`,
  NEVER pruned by session retention or `cache-clean`).
- Shared across all users of the workspace so check report pages surface team review conclusions.
- Strictly separate from `accepted_effective*` (`审查纪要 ≠ 自动签核`).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
import uuid

from ai_lib_qor.sources.layout import library_folder, storage_dir
from ai_lib_qor.sources.timestamps import utc_text
from ai_lib_qor.versions.store import locked

ALLOWED_VERDICT_TAGS = frozenset({'GO', 'CONDITIONAL', 'HOLD', 'INFO'})

VERDICT_TAG_LABELS = {
    'GO': '建议放行',
    'CONDITIONAL': '需复核/条件放行',
    'HOLD': '建议拦截',
    'INFO': '审查备忘',
}


def review_notes_path(work: str | Path, vendor: str, library: str) -> Path:
    folder = library_folder(Path(work), vendor, library)
    return folder / 'log' / 'review_notes.jsonl'


def save_review_note(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    title: str,
    content_md: str,
    revision: str | None = None,
    check_name: str | None = None,
    business_ip: str | None = None,
    playbook: str | None = None,
    verdict_tag: str = 'INFO',
    evidence_refs: list[str] | None = None,
    source_session_id: str | None = None,
    saved_by: str = 'engineer',
) -> dict[str, Any]:
    """Append one permanent review note to `log/review_notes.jsonl` under the library lock."""
    work_path = Path(work)
    folder = library_folder(work_path, vendor, library)
    if not folder.is_dir():
        raise ValueError(f'库目录不存在: {vendor}/{library}')

    clean_title = str(title or '').strip()
    clean_body = str(content_md or '').strip()
    if not clean_title:
        raise ValueError('审查纪要标题不能为空')
    if not clean_body:
        raise ValueError('审查纪要正文不能为空')
    tag = str(verdict_tag or 'INFO').strip().upper()
    if tag not in ALLOWED_VERDICT_TAGS:
        raise ValueError(f'无效的结论标签: {verdict_tag}（仅支持 GO/CONDITIONAL/HOLD/INFO）')

    now = utc_text()
    note = {
        'schema_version': 'review_note.v1',
        'note_id': f'note_{now[:10].replace("-", "")}_{uuid.uuid4().hex[:8]}',
        'saved_at': now,
        'saved_by': str(saved_by or 'engineer').strip() or 'engineer',
        'vendor': vendor,
        'library': library,
        'business_ip': str(business_ip or '').strip() or None,
        'revision': str(revision or '').strip() or None,
        'check_name': str(check_name or '').strip() or None,
        'playbook': str(playbook or '').strip() or None,
        'verdict_tag': tag,
        'verdict_label': VERDICT_TAG_LABELS[tag],
        'title': clean_title[:160],
        'content_md': clean_body[:20000],
        'evidence_refs': sorted({str(r).strip() for r in (evidence_refs or ()) if str(r).strip()})[:40],
        'source_session_id': str(source_session_id or '').strip() or None,
    }

    with locked(folder):
        log_dir = storage_dir(folder, 'log')
        path = log_dir / 'review_notes.jsonl'
        if path.is_symlink():
            raise ValueError('review_notes.jsonl 不能为符号链接')
        with path.open('a', encoding='utf-8') as fh:
            fh.write(json.dumps(note, ensure_ascii=False, separators=(',', ':')) + '\n')

    return note


def list_review_notes(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    revision: str | None = None,
    check_name: str | None = None,
    business_ip: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Read saved authoritative review notes for a library (newest first), optionally filtered by revision/check_name."""
    path = review_notes_path(work, vendor, library)
    if path.is_symlink() or not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding='utf-8').splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict):
                continue
            if business_ip and row.get('business_ip') and row.get('business_ip') != business_ip:
                continue
            if check_name and row.get('check_name'):
                if row.get('check_name') != check_name:
                    continue
            elif revision and row.get('revision') and row.get('revision') != revision:
                continue
            out.append(row)
    except (OSError, ValueError):
        return []
    out.reverse()
    return out[: max(1, int(limit))]
