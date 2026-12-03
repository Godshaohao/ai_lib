"""Authoritative per-library view pairing decision slot (`view_pairing.json`).

Stores cross-version stable logical selectors (NEVER absolute paths or delivery version numbers)
for explicit `LEF <-> Liberty` pairing confirmation / exclusion, separated from the derived
`needs_review` queue.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from typing import Any

from ai_lib_qor.sources.layout import library_folder, storage_dir
from ai_lib_qor.sources.timestamps import utc_text
from ai_lib_qor.versions.store import locked, read_json_readonly, validate, write_atomic

VIEW_PAIRING_SCHEMA_VERSION = 'view_pairing.v1'
_PROTECTED_SOURCES = frozenset({'manual', 'agent_confirmed'})


class ViewPairingConflictError(ValueError):
    """Raised when optimistic-lock `expected_fingerprint` does not match current `view_pairing.json`."""


def view_pairing_path(work: str | Path, vendor: str, library: str) -> Path:
    return library_folder(Path(work), vendor, library) / 'view_pairing.json'


def empty_view_pairing(vendor: str, library: str) -> dict[str, Any]:
    return {
        'schema_version': VIEW_PAIRING_SCHEMA_VERSION,
        'vendor': vendor,
        'library': library,
        'updated_at': None,
        'updated_by': None,
        'confirmed_pairs': [],
        'ignored_pairs': [],
        'needs_review': [],
    }


def _check_selector_no_abs_path(sel: dict[str, Any], label: str) -> None:
    if not isinstance(sel, dict):
        raise ValueError(f'{label} 选择器必须是对象')
    val = str(sel.get('value') or '')
    if val.startswith('/') or (len(val) >= 2 and val[1] == ':'):
        raise ValueError(f'{label} 选择器禁止写入绝对路径，请使用跨版本稳定的相对路径、通配符或目录上下文: {val}')


def _validate_logical_rules(doc: dict[str, Any]) -> None:
    validate(doc, 'view_pairing')
    seen_confirmed: set[str] = set()
    for row in doc.get('confirmed_pairs') or ():
        pid = row['pair_id']
        if pid in seen_confirmed:
            raise ValueError(f'confirmed_pairs 存在重复 pair_id: {pid}')
        seen_confirmed.add(pid)
        _check_selector_no_abs_path(row['liberty'], f'confirmed_pairs[{pid}].liberty')
        _check_selector_no_abs_path(row['lef'], f'confirmed_pairs[{pid}].lef')
    seen_ignored: set[str] = set()
    for row in doc.get('ignored_pairs') or ():
        pid = row['pair_id']
        if pid in seen_ignored:
            raise ValueError(f'ignored_pairs 存在重复 pair_id: {pid}')
        seen_ignored.add(pid)
        _check_selector_no_abs_path(row['liberty'], f'ignored_pairs[{pid}].liberty')
        _check_selector_no_abs_path(row['lef'], f'ignored_pairs[{pid}].lef')


def load_view_pairing(work: str | Path, vendor: str, library: str) -> dict[str, Any] | None:
    """Load and validate `work/libraries/<vendor>/<library>/view_pairing.json`, or return None if absent."""
    p = view_pairing_path(work, vendor, library)
    if p.is_symlink():
        raise ValueError('view_pairing.json 不能为符号链接')
    if not p.is_file():
        return None
    doc = read_json_readonly(p, 'view_pairing')
    if (doc.get('vendor'), doc.get('library')) != (vendor, library):
        raise ValueError('view_pairing.json 归属库与目录不匹配')
    return deepcopy(doc)


def view_pairing_digest(doc: dict[str, Any] | None) -> str | None:
    """Deterministic SHA-256[:16] over authoritative pairing rules ONLY (excludes `needs_review` & timestamps).

    Returns `None` when no confirmed or ignored rules exist so unconfigured libraries stay 100% unchanged.
    """
    if not isinstance(doc, dict):
        return None
    confirmed = doc.get('confirmed_pairs') or []
    ignored = doc.get('ignored_pairs') or []
    if not confirmed and not ignored:
        return None

    def _norm_confirmed(row: dict[str, Any]) -> dict[str, Any]:
        return {
            'pair_id': row.get('pair_id'),
            'pair_type': row.get('pair_type'),
            'business_ip': row.get('business_ip'),
            'liberty': row.get('liberty'),
            'lef': row.get('lef'),
            'expected_macros': sorted(row.get('expected_macros') or ()),
        }

    def _norm_ignored(row: dict[str, Any]) -> dict[str, Any]:
        return {
            'pair_id': row.get('pair_id'),
            'pair_type': row.get('pair_type'),
            'business_ip': row.get('business_ip'),
            'liberty': row.get('liberty'),
            'lef': row.get('lef'),
        }

    payload = {
        'schema_version': VIEW_PAIRING_SCHEMA_VERSION,
        'confirmed_pairs': sorted((_norm_confirmed(r) for r in confirmed), key=lambda x: str(x.get('pair_id') or '')),
        'ignored_pairs': sorted((_norm_ignored(r) for r in ignored), key=lambda x: str(x.get('pair_id') or '')),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()[:16]


def view_pairing_fingerprint(work: str | Path, vendor: str, library: str) -> str:
    """CAS fingerprint of current `view_pairing.json` (returns `'absent'` if file does not exist)."""
    doc = load_view_pairing(work, vendor, library)
    if doc is None:
        return 'absent'
    raw = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()[:16]


def _append_decision_event(folder: Path, event: dict[str, Any]) -> None:
    log_dir = storage_dir(folder, 'log')
    log_file = log_dir / 'decision_events.jsonl'
    if log_file.is_symlink():
        raise ValueError('decision_events.jsonl 不能为符号链接')
    line = json.dumps(event, ensure_ascii=False, separators=(',', ':')) + '\n'
    with log_file.open('a', encoding='utf-8') as fh:
        fh.write(line)


def save_view_pairing(
    work: str | Path,
    vendor: str,
    library: str,
    doc: dict[str, Any],
    *,
    expected_fingerprint: str | None = None,
    preserve_manual: bool = True,
    actor: str = 'user',
    proposal_id: str | None = None,
    summary: str = 'update_view_pairing',
) -> dict[str, Any]:
    """Atomically validate and persist `view_pairing.json` with optional CAS and manual-entry protection."""
    work_path = Path(work)
    folder = library_folder(work_path, vendor, library)
    if not folder.is_dir():
        raise ValueError(f'库目录不存在: {vendor}/{library}')

    with locked(folder):
        existing = load_view_pairing(work_path, vendor, library)
        current_fp = 'absent' if existing is None else hashlib.sha256(
            json.dumps(existing, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
        ).hexdigest()[:16]
        if expected_fingerprint is not None and expected_fingerprint != current_fp:
            raise ViewPairingConflictError(
                f'view_pairing.json 指纹已漂移（期望 {expected_fingerprint}，当前 {current_fp}），请刷新后重试'
            )

        candidate = deepcopy(doc)
        candidate['schema_version'] = VIEW_PAIRING_SCHEMA_VERSION
        candidate['vendor'] = vendor
        candidate['library'] = library
        now = utc_text()
        candidate['updated_at'] = now
        candidate['updated_by'] = actor or 'user'
        candidate.setdefault('confirmed_pairs', [])
        candidate.setdefault('ignored_pairs', [])
        candidate.setdefault('needs_review', [])

        if preserve_manual and existing is not None:
            new_by_id = {r['pair_id']: r for r in candidate['confirmed_pairs'] if isinstance(r, dict) and r.get('pair_id')}
            merged = list(candidate['confirmed_pairs'])
            for old_row in existing.get('confirmed_pairs') or ():
                if old_row.get('source') not in _PROTECTED_SOURCES:
                    continue
                pid = old_row['pair_id']
                incoming = new_by_id.get(pid)
                if incoming is None:
                    merged.append(deepcopy(old_row))
                elif incoming.get('source') == 'auto':
                    # Auto runs MUST NEVER overwrite manual or agent_confirmed entries.
                    idx = next(i for i, item in enumerate(merged) if item.get('pair_id') == pid)
                    merged[idx] = deepcopy(old_row)
            candidate['confirmed_pairs'] = merged

        _validate_logical_rules(candidate)
        target_path = view_pairing_path(work_path, vendor, library)
        write_atomic(target_path, candidate, immutable=False)

        new_fp = hashlib.sha256(
            json.dumps(candidate, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
        ).hexdigest()[:16]
        _append_decision_event(folder, {
            'event_at': now,
            'event_type': 'VIEW_PAIRING_UPDATED',
            'vendor': vendor,
            'library': library,
            'actor': actor or 'user',
            'proposal_id': proposal_id,
            'summary': summary,
            'before_fingerprint': current_fp,
            'after_fingerprint': new_fp,
            'view_pairing_digest': view_pairing_digest(candidate),
            'confirmed_count': len(candidate['confirmed_pairs']),
            'ignored_count': len(candidate['ignored_pairs']),
            'needs_review_count': len(candidate['needs_review']),
        })
        return {
            'path': str(target_path),
            'document': candidate,
            'fingerprint': new_fp,
            'view_pairing_digest': view_pairing_digest(candidate),
        }


def make_pair_id(pair_type: str, liberty_sel: dict[str, Any], lef_sel: dict[str, Any], business_ip: str | None = None) -> str:
    raw = json.dumps(
        {'t': pair_type, 'ip': business_ip, 'lib': liberty_sel, 'lef': lef_sel},
        ensure_ascii=False, sort_keys=True, separators=(',', ':'),
    ).encode('utf-8')
    return f'vp_{hashlib.sha256(raw).hexdigest()[:12]}'


def upsert_view_pairing_rule(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    action: str,
    liberty_selector: dict[str, Any] | None = None,
    lef_selector: dict[str, Any] | None = None,
    pair_id: str | None = None,
    pair_type: str = 'LEF_LIBERTY',
    business_ip: str | None = None,
    source: str = 'manual',
    reason: str = '',
    expected_macros: list[str] | None = None,
    expected_fingerprint: str | None = None,
    actor: str = 'user',
    proposal_id: str | None = None,
) -> dict[str, Any]:
    """Confirm, ignore, or remove one pairing rule in `view_pairing.json`."""
    act = str(action or '').strip().lower()
    if act not in ('confirm', 'ignore', 'remove'):
        raise ValueError(f'不支持的配对动作: {action}')
    existing = load_view_pairing(work, vendor, library) or empty_view_pairing(vendor, library)
    doc = deepcopy(existing)
    now = utc_text()

    if act == 'remove':
        if not pair_id:
            raise ValueError('删除配对规则必须提供 pair_id')
        doc['confirmed_pairs'] = [r for r in doc['confirmed_pairs'] if r.get('pair_id') != pair_id]
        doc['ignored_pairs'] = [r for r in doc['ignored_pairs'] if r.get('pair_id') != pair_id]
        return save_view_pairing(
            work, vendor, library, doc,
            expected_fingerprint=expected_fingerprint,
            preserve_manual=False,
            actor=actor,
            proposal_id=proposal_id,
            summary=f'remove_pair:{pair_id}',
        )

    if not isinstance(liberty_selector, dict) or not isinstance(lef_selector, dict):
        raise ValueError('confirm / ignore 必须同时提供 liberty 与 lef 选择器')
    pid = pair_id or make_pair_id(pair_type, liberty_selector, lef_selector, business_ip)

    if act == 'confirm':
        entry: dict[str, Any] = {
            'pair_id': pid,
            'pair_type': pair_type,
            'business_ip': business_ip,
            'liberty': {'match_by': str(liberty_selector.get('match_by') or 'exact'), 'value': str(liberty_selector.get('value') or '')},
            'lef': {'match_by': str(lef_selector.get('match_by') or 'exact'), 'value': str(lef_selector.get('value') or '')},
            'source': source if source in ('auto', 'manual', 'agent_confirmed') else 'manual',
            'confirmed_by': actor or 'user',
            'confirmed_at': now,
            'reason': str(reason or ''),
        }
        if expected_macros:
            entry['expected_macros'] = sorted({str(m).strip() for m in expected_macros if str(m).strip()})
        doc['confirmed_pairs'] = [r for r in doc['confirmed_pairs'] if r.get('pair_id') != pid] + [entry]
        doc['ignored_pairs'] = [r for r in doc['ignored_pairs'] if r.get('pair_id') != pid]
        # Clean matching needs_review entry if resolved by exact path
        lib_val = entry['liberty']['value']
        doc['needs_review'] = [
            item for item in doc.get('needs_review') or ()
            if not (item.get('liberty_path') == lib_val and item.get('business_ip') == business_ip)
        ]
    else:
        entry = {
            'pair_id': pid,
            'pair_type': pair_type,
            'business_ip': business_ip,
            'liberty': {'match_by': str(liberty_selector.get('match_by') or 'exact'), 'value': str(liberty_selector.get('value') or '')},
            'lef': {'match_by': str(lef_selector.get('match_by') or 'exact'), 'value': str(lef_selector.get('value') or '')},
            'confirmed_by': actor or 'user',
            'confirmed_at': now,
            'reason': str(reason or ''),
        }
        doc['ignored_pairs'] = [r for r in doc['ignored_pairs'] if r.get('pair_id') != pid] + [entry]
        doc['confirmed_pairs'] = [r for r in doc['confirmed_pairs'] if r.get('pair_id') != pid]

    return save_view_pairing(
        work, vendor, library, doc,
        expected_fingerprint=expected_fingerprint,
        preserve_manual=False if act in ('confirm', 'ignore') and source != 'auto' else True,
        actor=actor,
        proposal_id=proposal_id,
        summary=f'{act}_pair:{pid}',
    )


def analyze_view_pairing(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    revision: str | None = None,
    business_ip: str | None = None,
    save_needs_review: bool = False,
    actor: str = 'system',
) -> dict[str, Any]:
    """Zero-RAW-scan inspection of current pairing state and pending ambiguous `LEF_LIBERTY_PIN_MATCH` items."""
    from .path_query import PathDataQuery, build_track_index_view, find_latest_check

    work_path = Path(work)
    folder = library_folder(work_path, vendor, library)
    existing = load_view_pairing(work_path, vendor, library)
    doc = deepcopy(existing) if existing is not None else empty_view_pairing(vendor, library)
    fp = view_pairing_fingerprint(work_path, vendor, library)

    target_rev = revision
    if not target_rev:
        try:
            idx = PathDataQuery(work_path).index(vendor, library)
            if business_ip:
                idx, _, _ = build_track_index_view(folder, vendor, library, idx, business_ip)
            revs = idx.get('revisions') or []
            target_rev = revs[-1] if revs else None
        except (OSError, ValueError):
            target_rev = None

    latest = (
        find_latest_check(work_path, vendor, library, revision=target_rev, business_ip=business_ip)
        if target_rev else None
    )
    derived_review: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    now = utc_text()

    latest_doc: dict[str, Any] | None = None
    if latest and latest.get('check_path'):
        try:
            latest_doc = read_json_readonly(Path(latest['check_path']), 'check_result_path')
        except (OSError, ValueError):
            latest_doc = None

    if isinstance(latest_doc, dict):
        data = latest_doc
        for chk in data.get('checks') or ():
            if chk.get('check_id') != 'LEF_LIBERTY_PIN_MATCH' or chk.get('result') != 'INCONCLUSIVE':
                continue
            findings = chk.get('findings') or []
            candidate_lefs: list[str] = []
            for fd in findings:
                if fd.get('diff_type') in (
                    'AMBIGUOUS_LEF', 'PIN_CONSISTENT_VARIANT', 'VARIANT_PIN_CONFLICT',
                    'CROSS_DIR_GUARD', 'PAIRING_CONFIG_CONFLICT', 'STALE_PAIRING_REF', 'PAIRING_MACRO_DRIFT',
                ):
                    p = str(fd.get('path') or '').strip()
                    if p and p not in candidate_lefs:
                        candidate_lefs.append(p)
            scope = [str(s) for s in (chk.get('scope_file_keys') or ()) if str(s).strip()]
            lib_candidates = [s for s in scope if s.lower().endswith(('.lib', '.lib.gz'))]
            if not candidate_lefs:
                candidate_lefs = [s for s in scope if s.lower().endswith(('.lef', '.lef.gz'))]
            if not lib_candidates or not candidate_lefs:
                continue
            lib_path = lib_candidates[0]
            item_id = 'nr_' + hashlib.sha256(
                f'{business_ip or ""}|{lib_path}|{"|".join(sorted(candidate_lefs))}'.encode('utf-8')
            ).hexdigest()[:12]
            if item_id in seen_ids:
                continue
            seen_ids.add(item_id)
            derived_review.append({
                'item_id': item_id,
                'pair_type': 'LEF_LIBERTY',
                'business_ip': business_ip,
                'liberty_path': lib_path,
                'candidate_lefs': candidate_lefs,
                'reason': str(chk.get('detail') or '')[:300],
                'observed_at': now,
            })

    saved = False
    if save_needs_review and (existing is not None or derived_review):
        doc['needs_review'] = derived_review
        res = save_view_pairing(
            work_path, vendor, library, doc,
            expected_fingerprint=fp,
            preserve_manual=True,
            actor=actor,
            summary='sync_needs_review',
        )
        doc = res['document']
        fp = res['fingerprint']
        saved = True

    return {
        'vendor': vendor,
        'library': library,
        'business_ip': business_ip,
        'exists': existing is not None or saved,
        'fingerprint': fp,
        'view_pairing_digest': view_pairing_digest(doc),
        'confirmed_pairs': doc.get('confirmed_pairs') or [],
        'ignored_pairs': doc.get('ignored_pairs') or [],
        'needs_review': derived_review if not save_needs_review else (doc.get('needs_review') or []),
        'saved': saved,
        'latest_check_run_id': latest_doc.get('run_id') if isinstance(latest_doc, dict) else None,
    }
