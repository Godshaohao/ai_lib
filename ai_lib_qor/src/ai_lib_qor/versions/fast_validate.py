"""Strict fast-path native-Python validators for large hot schemas (100x-300x faster than Draft202012Validator).

Safety invariant:
- Every fast validator is strictly conservative: returning True guarantees full compliance with the
  corresponding JSON Schema (`file_index_path`, `check_result_path`, `delivery_minimal`).
- On ANY mismatch (returning False), `versions.store.validate()` falls back to `Draft202012Validator`
  so error paths and error messages remain 100% identical.
"""
from __future__ import annotations

import re

_RE_REV = re.compile(r'^rev_[0-9]+\Z')
_RE_UTC = re.compile(r'^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z')
_RE_DATE = re.compile(r'^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z')
_RE_VIEW = re.compile(r'^[A-Z][A-Z0-9_]{1,31}\Z')

_FI_TOP_KEYS = frozenset({'vendor', 'library', 'deliveries', 'nl_snapshots', 'revisions', 'views'})
_FI_DELIV_REQ = frozenset({'version', 'version_date', 'root'})
_FI_DELIV_ALL = _FI_DELIV_REQ | frozenset({'strip_prefix'})
_FI_NL_SNAP_REQ = frozenset({'nl_version', 'observed_at', 'root'})
_FI_NL_SNAP_ALL = frozenset({'snapshot_id', 'nl_version', 'observed_at', 'root'})
_FI_ROW_REQ = frozenset({'raw', 'nl', 'effective'})
_FI_ROW_ALL = _FI_ROW_REQ | frozenset({'canonical_path', 'logical_key'})
_FI_RAW_KEYS = frozenset({'version', 'path'})
_FI_EFF_KEYS = frozenset({'revision', 'version', 'path'})
_FI_NL_REQ = frozenset({'version', 'observed_at', 'link_path', 'link_target', 'resolved_path', 'source_match'})
_FI_NL_ALL = frozenset({'snapshot_id', 'version', 'observed_at', 'link_path', 'link_target', 'resolved_path', 'raw_path', 'source_match'})
_FI_NL_MATCH = frozenset({'MATCHED_RAW', 'UNVERIFIED'})

_CR_REQ = frozenset({
    'schema_version', 'run_id', 'vendor', 'library', 'revision', 'baseline',
    'run_at', 'state', 'files', 'checks', 'comparisons', 'changes', 'summary', 'note',
})
_CR_ALL = _CR_REQ | frozenset({
    'business_ip', 'ip_type', 'track_id', 'partial_comparisons',
    'facts_evidence', 'tooling', 'report_context', 'identity_summary',
})
_CR_STATES = frozenset({'SUCCEEDED', 'PARTIAL'})
_CR_FILE_REQ = frozenset({'view', 'path', 'version', 'absolute_path', 'status', 'facts', 'note'})
_CR_FILE_ALL = _CR_FILE_REQ | frozenset({
    'logical_key', 'relocated_from', 'baseline_version', 'identity_state',
    'fingerprint_level', 'delivery_origin', 'not_checked_reason',
})
_CR_FILE_ID_STATES = frozenset({
    'INITIAL', 'UNCHANGED', 'QUICK_MATCH', 'RELOCATED_UNCHANGED',
    'RELOCATED_QUICK_MATCH', 'MODIFIED', 'TRULY_NEW', 'UNPAIRED_AMBIGUOUS',
})
_CR_FILE_ORIGINS = frozenset({'INITIAL_REV', 'INHERITED', 'DELIVERED_NEW', 'DELIVERED_UPDATED'})
_CR_FILE_NC_REASONS = frozenset({'SKIPPED_VIEW', 'LIBERTY_SAMPLED_OUT', 'NON_PARSEABLE', None})
_CR_FILE_STATUS = frozenset({'PARSED', 'NOT_CHECKED', 'FAILED'})
_CR_CHK_REQ = frozenset({'check_id', 'scope_file_keys', 'result', 'coverage', 'facts_refs', 'detail'})
_CR_CHK_ALL = _CR_CHK_REQ | frozenset({'severity', 'findings'})
_CR_CHK_RES = frozenset({'PASS', 'FAIL', 'INCONCLUSIVE'})
_CR_CHK_SEV = frozenset({'ERROR', 'WARNING', 'INFO'})
_CR_FINDING_ALL = frozenset({'view', 'path', 'object_type', 'object_name', 'diff_type', 'old_value', 'new_value', 'detail'})
_CR_FINDING_STR = ('view', 'path', 'object_type', 'object_name', 'diff_type', 'detail')
_CR_COMP_REQ = frozenset({'view', 'path', 'baseline_version', 'version', 'content_status', 'facts_refs'})
_CR_COMP_ALL = _CR_COMP_REQ | frozenset({'baseline_path'})
_CR_COMP_STATUS = frozenset({'CURRENT_CONTENT_MATCH', 'CURRENT_CONTENT_DIFF'})
_CR_CHG_REQ = frozenset({
    'view', 'path', 'baseline_version', 'version', 'object_type',
    'object_name', 'attribute', 'old_value', 'new_value', 'unit', 'facts_refs',
})
_CR_CHG_ALL = _CR_CHG_REQ | frozenset({'baseline_path'})
_CR_SUM_KEYS = frozenset({
    'failed_checks', 'inconclusive_checks', 'failed_files',
    'files_with_new_source', 'files_with_confirmed_content_change',
})
_CR_PCOMP_REQ = frozenset({'view', 'path', 'baseline_version', 'version', 'coverage', 'differences', 'facts_refs', 'note'})
_CR_PCOMP_ALL = _CR_PCOMP_REQ | frozenset({'baseline_path'})
_CR_TOOLING_ALL = frozenset({
    'parser_signatures', 'plugins', 'plugin_versions', 'plugin_coverage',
    'liberty_filter', 'skipped_views', 'view_pairing_digest',
    'plugin_params_digest', 'corner_acceptance_digest', 'pvt_rc_rules_digest',
})
_CR_PCOV = frozenset({'EXECUTED', 'NOT_EXECUTED', 'NOT_APPLICABLE'})
_CR_LF_REQ = frozenset({'applied', 'total_liberty_files', 'selected_count', 'skipped_count'})
_CR_LF_ALL = _CR_LF_REQ | frozenset({'threshold', 'keywords', 'exclude_keywords', 'max_selected', 'fallback', 'fallback_used', 'lef_context_covered', 'lef_context_total'})
_CR_LF_FB = frozenset({'first_n', 'skip'})
_CR_RC_REQ = frozenset({'deliveries', 'revisions', 'nl_observed_cutoff'})
_CR_RC_ALL = _CR_RC_REQ | frozenset({'captured_at', 'formal_snapshots', 'partition_digest'})
_CR_ID_SUM_KEYS = frozenset({
    'initial_count', 'unchanged_count', 'quick_match_count',
    'relocated_unchanged_count', 'relocated_quick_match_count',
    'modified_count', 'truly_new_count', 'ambiguous_count',
    'relocated_total', 'this_drop_count', 'inherited_count',
    'delivered_unchanged_count', 'bytes_read', 'cache_hits', 'elapsed_ms',
})

_DM_BASE = frozenset({'vendor', 'library', 'version', 'version_date', 'root', 'views'})


def _ne_str(v) -> bool:
    return type(v) is str and len(v) > 0


def _opt_str(v) -> bool:
    return v is None or type(v) is str


def _nn_int(v) -> bool:
    return type(v) is int and v >= 0


def _list_of_str(v) -> bool:
    if type(v) is not list:
        return False
    for x in v:
        if type(x) is not str:
            return False
    return True


def _list_of_ne_str(v) -> bool:
    if type(v) is not list:
        return False
    for x in v:
        if type(x) is not str or not x:
            return False
    return True


def _two_ne_str(v) -> bool:
    return (
        type(v) is list
        and len(v) == 2
        and type(v[0]) is str and bool(v[0])
        and type(v[1]) is str and bool(v[1])
    )


def fast_validate_file_index_path(data) -> bool:
    if type(data) is not dict or data.keys() != _FI_TOP_KEYS:
        return False
    if not (_ne_str(data['vendor']) and _ne_str(data['library'])):
        return False

    delivs = data['deliveries']
    if type(delivs) is not list:
        return False
    for d in delivs:
        if type(d) is not dict or not (_FI_DELIV_REQ <= d.keys() <= _FI_DELIV_ALL):
            return False
        if type(d['version']) is not str or not _opt_str(d['version_date']) or type(d['root']) is not str:
            return False
        if 'strip_prefix' in d and type(d['strip_prefix']) is not str:
            return False

    snaps = data['nl_snapshots']
    if type(snaps) is not list:
        return False
    for s in snaps:
        if type(s) is not dict:
            return False
        sk = s.keys()
        if not (_FI_NL_SNAP_REQ <= sk <= _FI_NL_SNAP_ALL):
            return False
        if type(s['nl_version']) is not str or type(s['observed_at']) is not str or type(s['root']) is not str:
            return False
        if 'snapshot_id' in s and not _ne_str(s['snapshot_id']):
            return False

    revs = data['revisions']
    if not _list_of_str(revs) or len(set(revs)) != len(revs):
        return False

    views = data['views']
    if type(views) is not dict:
        return False
    for vk, group in views.items():
        if type(vk) is not str or type(group) is not dict:
            return False
        for pk, row in group.items():
            if type(pk) is not str or type(row) is not dict or not (_FI_ROW_REQ <= row.keys() <= _FI_ROW_ALL):
                return False
            if 'canonical_path' in row and not _ne_str(row['canonical_path']):
                return False
            if 'logical_key' in row and not _ne_str(row['logical_key']):
                return False
            raws = row['raw']
            if type(raws) is not list:
                return False
            for r in raws:
                if type(r) is not dict or r.keys() != _FI_RAW_KEYS:
                    return False
                if not (_ne_str(r['version']) and _ne_str(r['path'])):
                    return False
            effs = row['effective']
            if type(effs) is not list:
                return False
            for e in effs:
                if type(e) is not dict or e.keys() != _FI_EFF_KEYS:
                    return False
                if not (_ne_str(e['revision']) and _ne_str(e['version']) and _ne_str(e['path'])):
                    return False
            nls = row['nl']
            if type(nls) is not list:
                return False
            for n in nls:
                if type(n) is not dict:
                    return False
                nk = n.keys()
                if not (_FI_NL_REQ <= nk <= _FI_NL_ALL):
                    return False
                if n['source_match'] not in _FI_NL_MATCH:
                    return False
                for fld in nk:
                    if fld != 'source_match' and not _ne_str(n[fld]):
                        return False
    return True


def fast_validate_check_result_path(data) -> bool:
    if type(data) is not dict:
        return False
    dk = data.keys()
    if not (_CR_REQ <= dk <= _CR_ALL):
        return False
    if data['schema_version'] != 'check_result.path.v1':
        return False
    if not (_ne_str(data['run_id']) and _ne_str(data['vendor']) and _ne_str(data['library'])):
        return False
    if 'business_ip' in data and not _ne_str(data['business_ip']):
        return False
    if 'ip_type' in data and not _opt_str(data['ip_type']):
        return False
    if 'track_id' in data and not _ne_str(data['track_id']):
        return False
    rev = data['revision']
    if type(rev) is not str or not _RE_REV.match(rev):
        return False
    if not _opt_str(data['baseline']):
        return False
    ra = data['run_at']
    if type(ra) is not str or not _RE_UTC.match(ra):
        return False
    if data['state'] not in _CR_STATES:
        return False
    if type(data['note']) is not str:
        return False

    files = data['files']
    if type(files) is not list:
        return False
    for f in files:
        if type(f) is not dict or not (_CR_FILE_REQ <= f.keys() <= _CR_FILE_ALL):
            return False
        if (
            type(f['view']) is not str
            or type(f['path']) is not str
            or type(f['version']) is not str
            or type(f['absolute_path']) is not str
            or f['status'] not in _CR_FILE_STATUS
            or not _opt_str(f['facts'])
            or type(f['note']) is not str
        ):
            return False
        if 'logical_key' in f and not _ne_str(f['logical_key']):
            return False
        if 'relocated_from' in f and not _opt_str(f['relocated_from']):
            return False
        if 'baseline_version' in f and not _opt_str(f['baseline_version']):
            return False
        if 'identity_state' in f and f['identity_state'] not in _CR_FILE_ID_STATES:
            return False
        if 'fingerprint_level' in f and not _opt_str(f['fingerprint_level']):
            return False
        if 'delivery_origin' in f and f['delivery_origin'] not in _CR_FILE_ORIGINS:
            return False
        if 'not_checked_reason' in f and f['not_checked_reason'] not in _CR_FILE_NC_REASONS:
            return False

    checks = data['checks']
    if type(checks) is not list:
        return False
    for c in checks:
        if type(c) is not dict:
            return False
        ck = c.keys()
        if not (_CR_CHK_REQ <= ck <= _CR_CHK_ALL):
            return False
        if (
            type(c['check_id']) is not str
            or not _list_of_str(c['scope_file_keys'])
            or c['result'] not in _CR_CHK_RES
            or type(c['coverage']) is not str
            or not _list_of_str(c['facts_refs'])
            or type(c['detail']) is not str
        ):
            return False
        if 'severity' in c and c['severity'] not in _CR_CHK_SEV:
            return False
        if 'findings' in c:
            fnds = c['findings']
            if type(fnds) is not list:
                return False
            for fd in fnds:
                if type(fd) is not dict or not (fd.keys() <= _CR_FINDING_ALL):
                    return False
                for sf in _CR_FINDING_STR:
                    if sf in fd and type(fd[sf]) is not str:
                        return False

    comps = data['comparisons']
    if type(comps) is not list:
        return False
    for cp in comps:
        if type(cp) is not dict or not (_CR_COMP_REQ <= cp.keys() <= _CR_COMP_ALL):
            return False
        if 'baseline_path' in cp and not _ne_str(cp['baseline_path']):
            return False
        if not (
            _ne_str(cp['view'])
            and _ne_str(cp['path'])
            and _ne_str(cp['baseline_version'])
            and _ne_str(cp['version'])
            and cp['content_status'] in _CR_COMP_STATUS
            and _two_ne_str(cp['facts_refs'])
        ):
            return False

    chgs = data['changes']
    if type(chgs) is not list:
        return False
    for ch in chgs:
        if type(ch) is not dict or not (_CR_CHG_REQ <= ch.keys() <= _CR_CHG_ALL):
            return False
        if 'baseline_path' in ch and not _ne_str(ch['baseline_path']):
            return False
        if not (
            _ne_str(ch['view'])
            and _ne_str(ch['path'])
            and _ne_str(ch['baseline_version'])
            and _ne_str(ch['version'])
            and _ne_str(ch['object_type'])
            and _ne_str(ch['object_name'])
            and _ne_str(ch['attribute'])
            and _opt_str(ch['unit'])
            and _two_ne_str(ch['facts_refs'])
        ):
            return False

    sm = data['summary']
    if type(sm) is not dict or sm.keys() != _CR_SUM_KEYS:
        return False
    for k in _CR_SUM_KEYS:
        if not _nn_int(sm[k]):
            return False

    if 'partial_comparisons' in data:
        pcomps = data['partial_comparisons']
        if type(pcomps) is not list:
            return False
        for pc in pcomps:
            if type(pc) is not dict or not (_CR_PCOMP_REQ <= pc.keys() <= _CR_PCOMP_ALL):
                return False
            if 'baseline_path' in pc and not _ne_str(pc['baseline_path']):
                return False
            pv = pc['view']
            if (
                type(pv) is not str or not _RE_VIEW.match(pv)
                or not _ne_str(pc['path'])
                or not _ne_str(pc['baseline_version'])
                or not _ne_str(pc['version'])
                or pc['coverage'] != 'PARTIAL'
                or type(pc['differences']) is not dict
                or not _two_ne_str(pc['facts_refs'])
                or not _ne_str(pc['note'])
            ):
                return False

    if 'facts_evidence' in data:
        fe = data['facts_evidence']
        if type(fe) is not dict:
            return False
        for k, v in fe.items():
            if type(k) is not str or type(v) is not dict:
                return False

    if 'tooling' in data:
        tl = data['tooling']
        if type(tl) is not dict or not (tl.keys() <= _CR_TOOLING_ALL):
            return False
        if 'parser_signatures' in tl:
            ps = tl['parser_signatures']
            if type(ps) is not dict or any(type(k) is not str or not _ne_str(v) for k, v in ps.items()):
                return False
        if 'plugins' in tl and not _list_of_ne_str(tl['plugins']):
            return False
        if 'plugin_versions' in tl:
            pv = tl['plugin_versions']
            if type(pv) is not dict or any(type(k) is not str or not _ne_str(v) for k, v in pv.items()):
                return False
        if 'plugin_coverage' in tl:
            pcov = tl['plugin_coverage']
            if type(pcov) is not dict or any(type(k) is not str or v not in _CR_PCOV for k, v in pcov.items()):
                return False
        if 'skipped_views' in tl and not _list_of_ne_str(tl['skipped_views']):
            return False
        if 'view_pairing_digest' in tl and not _opt_str(tl['view_pairing_digest']):
            return False
        if 'plugin_params_digest' in tl and not _opt_str(tl['plugin_params_digest']):
            return False
        if 'corner_acceptance_digest' in tl and not _opt_str(tl['corner_acceptance_digest']):
            return False
        if 'pvt_rc_rules_digest' in tl and not _opt_str(tl['pvt_rc_rules_digest']):
            return False
        if 'liberty_filter' in tl:
            lf = tl['liberty_filter']
            if type(lf) is not dict or not (_CR_LF_REQ <= lf.keys() <= _CR_LF_ALL):
                return False
            if (
                type(lf['applied']) is not bool
                or not _nn_int(lf['total_liberty_files'])
                or not _nn_int(lf['selected_count'])
                or not _nn_int(lf['skipped_count'])
            ):
                return False
            if 'threshold' in lf and lf['threshold'] is not None and type(lf['threshold']) is not int:
                return False
            if 'max_selected' in lf and lf['max_selected'] is not None and type(lf['max_selected']) is not int:
                return False
            if 'keywords' in lf and not _list_of_str(lf['keywords']):
                return False
            if 'exclude_keywords' in lf and not _list_of_str(lf['exclude_keywords']):
                return False
            if 'fallback' in lf and lf['fallback'] not in _CR_LF_FB:
                return False
            if 'fallback_used' in lf and type(lf['fallback_used']) is not bool:
                return False
            if 'lef_context_covered' in lf and not _nn_int(lf['lef_context_covered']):
                return False
            if 'lef_context_total' in lf and not _nn_int(lf['lef_context_total']):
                return False

    if 'identity_summary' in data:
        ids = data['identity_summary']
        if type(ids) is not dict or not (ids.keys() <= _CR_ID_SUM_KEYS):
            return False
        for v in ids.values():
            if not _nn_int(v):
                return False

    if 'report_context' in data:
        rc = data['report_context']
        if type(rc) is not dict or not (_CR_RC_REQ <= rc.keys() <= _CR_RC_ALL):
            return False
        if 'captured_at' in rc and not _ne_str(rc['captured_at']):
            return False
        if not (_list_of_ne_str(rc['deliveries']) and _list_of_ne_str(rc['revisions'])):
            return False
        if not _opt_str(rc['nl_observed_cutoff']):
            return False
        if 'formal_snapshots' in rc and not _list_of_ne_str(rc['formal_snapshots']):
            return False
        if 'partition_digest' in rc and not _opt_str(rc['partition_digest']):
            return False

    return True


def fast_validate_delivery_minimal(data) -> bool:
    if type(data) is not dict:
        return False
    dk = data.keys()
    has_mtime = 'directory_mtime' in dk
    has_ctime = 'directory_created_at' in dk
    if has_mtime == has_ctime:
        return False
    expected = _DM_BASE | ({'directory_mtime'} if has_mtime else {'directory_created_at'})
    if dk != expected:
        return False
    if not (_ne_str(data['vendor']) and _ne_str(data['library']) and _ne_str(data['version']) and _ne_str(data['root'])):
        return False
    vd = data['version_date']
    if vd is not None and (type(vd) is not str or not _RE_DATE.match(vd)):
        return False
    ts_val = data['directory_mtime'] if has_mtime else data['directory_created_at']
    if not _opt_str(ts_val):
        return False
    views = data['views']
    if type(views) is not dict:
        return False
    for vk, arr in views.items():
        if type(vk) is not str or not _list_of_ne_str(arr) or len(set(arr)) != len(arr):
            return False
    return True


FAST_VALIDATORS = {
    'file_index_path': fast_validate_file_index_path,
    'check_result_path': fast_validate_check_result_path,
    'delivery_minimal': fast_validate_delivery_minimal,
}
