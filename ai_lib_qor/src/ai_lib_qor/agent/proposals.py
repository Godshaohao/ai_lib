"""L2 CAS-protected two-phase decision proposal engine (`preview -> confirmed apply`).

Hard invariants:
- Strict target allowlist:
  - Per-library / config targets: `view_pairing`, `library_config` (allowlisted keys), `ip_partition`, `corner_acceptance`
  - Workspace customization targets: `workspace_skill` (`work/skills/<id>/SKILL.md`), `script_template` (`work/script_templates/<name>.csh.j2`)
- FORBIDS touching `src/` source code, immutable history (`delivery_*`, `effective_*`, `check_*`, `facts/*`), and `accepted_effective*`.
- Enforces optimistic lock (`expected_fingerprint`) and `proposal_id` idempotency via `decision_events.jsonl`.
- NEVER writes without explicit `confirmed=True`.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
from pathlib import Path
import re
from typing import Any

from jinja2 import StrictUndefined, TemplateSyntaxError, nodes as jinja_nodes
from jinja2.sandbox import SandboxedEnvironment

from ai_lib_qor.application.path_config import (
    get_library_config_view,
    load_corner_table_config,
    save_corner_table_config,
    update_library_config,
)
from ai_lib_qor.application.view_pairing import (
    ViewPairingConflictError,
    upsert_view_pairing_rule,
    view_pairing_fingerprint,
)
from ai_lib_qor.sources.layout import library_folder, storage_dir
from ai_lib_qor.sources.timestamps import utc_text
from ai_lib_qor.versions.store import locked, validate

ALLOWED_LIBRARY_CONFIG_KEYS = frozenset({
    'check_plugins',
    'check_plugin_params',
    'skip_parse_views',
    'liberty_parse_filter',
    'ip_type',
})

_SAFE_SKILL_ID_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{1,48}\Z')
_SAFE_TEMPLATE_NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z')
_WORKSPACE_SCOPED_KINDS = frozenset({'workspace_skill', 'script_template', 'corner_acceptance'})


class ProposalConflictError(ValueError):
    """Raised when `expected_fingerprint` mismatches live state (HTTP 409)."""


def _stable_hash(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()[:16]


def _file_fingerprint(path: Path) -> str:
    if path.is_symlink():
        raise ValueError(f'目标文件不能为符号链接: {path.name}')
    if not path.is_file():
        return 'absent'
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def _workspace_skill_path(work: Path, skill_id: str) -> Path:
    sid = str(skill_id or '').strip()
    if not _SAFE_SKILL_ID_RE.match(sid):
        raise ValueError(f'无效的 skill_id（仅允许小写字母/数字/-/_，2~49字符）: {skill_id}')
    root = work / 'skills'
    if root.is_symlink():
        raise ValueError('work/skills 不能为符号链接')
    sub = root / sid
    if sub.is_symlink():
        raise ValueError(f'work/skills/{sid} 不能为符号链接')
    return sub / 'SKILL.md'


def _workspace_template_path(work: Path, template_name: str) -> Path:
    name = str(template_name or '').strip()
    if name.endswith('.csh.j2'):
        name = name[:-7]
    elif name.endswith('.j2'):
        name = name[:-3]
    if not _SAFE_TEMPLATE_NAME_RE.match(name):
        raise ValueError(f'无效的 template_name: {template_name}')
    root = work / 'script_templates'
    if root.is_symlink():
        raise ValueError('work/script_templates 不能为符号链接')
    return root / f'{name}.csh.j2'


def _unified_diff_text(old_text: str, new_text: str, label: str, *, max_lines: int = 80) -> str:
    diff_lines = list(difflib.unified_diff(
        old_text.splitlines(),
        new_text.splitlines(),
        fromfile=f'a/{label}',
        tofile=f'b/{label}',
        lineterm='',
        n=2,
    ))
    if not diff_lines:
        return '(无内容变化)'
    if len(diff_lines) > max_lines:
        return '\n'.join(diff_lines[:max_lines]) + f'\n... (其余 {len(diff_lines) - max_lines} 行省略)'
    return '\n'.join(diff_lines)


def _target_fingerprint(
    work: Path,
    target_kind: str,
    vendor: str,
    library: str,
    operations: list[dict[str, Any]] | None = None,
) -> str:
    if target_kind == 'view_pairing':
        return view_pairing_fingerprint(work, vendor, library)
    if target_kind == 'library_config':
        cfg_view = get_library_config_view(work, vendor, library)
        eff_map = cfg_view.get('effective') if isinstance(cfg_view.get('effective'), dict) else {}
        ov_map = cfg_view.get('overrides') if isinstance(cfg_view.get('overrides'), dict) else {}
        subset = {
            'ip_type': cfg_view.get('ip_type'),
            'effective': {k: eff_map.get(k) for k in sorted(ALLOWED_LIBRARY_CONFIG_KEYS) if k != 'ip_type'},
            'overrides': {k: ov_map.get(k) for k in sorted(ALLOWED_LIBRARY_CONFIG_KEYS) if k != 'ip_type'},
        }
        return _stable_hash(subset)
    if target_kind == 'corner_acceptance':
        return _stable_hash(load_corner_table_config(work))
    if target_kind == 'ip_partition':
        p = library_folder(work, vendor, library) / 'ip_partition.json'
        if not p.is_file():
            return 'absent'
        return _stable_hash(json.loads(p.read_text(encoding='utf-8')))
    if target_kind == 'workspace_skill':
        ops = operations or []
        fps = {str(op.get('skill_id') or ''): _file_fingerprint(_workspace_skill_path(work, str(op.get('skill_id') or ''))) for op in ops}
        return next(iter(fps.values())) if len(fps) == 1 else _stable_hash(fps)
    if target_kind == 'script_template':
        ops = operations or []
        fps = {str(op.get('template_name') or ''): _file_fingerprint(_workspace_template_path(work, str(op.get('template_name') or ''))) for op in ops}
        return next(iter(fps.values())) if len(fps) == 1 else _stable_hash(fps)
    raise ValueError(f'不允许的提案目标类型: {target_kind}')


def _audit_log_file(work: Path, target_kind: str, vendor: str, library: str) -> Path:
    if target_kind in _WORKSPACE_SCOPED_KINDS:
        return work / 'decision_events.jsonl'
    folder = library_folder(work, vendor, library)
    return storage_dir(folder, 'log') / 'decision_events.jsonl'


def _find_applied_proposal(log_file: Path, proposal_id: str) -> dict[str, Any] | None:
    if not log_file.is_file() or log_file.is_symlink():
        return None
    try:
        for line in log_file.read_text(encoding='utf-8').splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if isinstance(row, dict) and row.get('proposal_id') == proposal_id:
                return row
    except (OSError, ValueError):
        return None
    return None


def _append_proposal_event(log_file: Path, event: dict[str, Any]) -> None:
    if log_file.is_symlink():
        raise ValueError('decision_events.jsonl 不能为符号链接')
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open('a', encoding='utf-8') as fh:
        fh.write(json.dumps(event, ensure_ascii=False, separators=(',', ':')) + '\n')


def _write_text_atomic(path: Path, content: str) -> None:
    import tempfile
    if path.is_symlink():
        raise ValueError(f'目标文件不能为符号链接: {path.name}')
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _validate_operations(work: Path, proposal: dict[str, Any]) -> list[dict[str, Any]]:
    target_kind = proposal['target_kind']
    ops = proposal['operations']
    diffs: list[dict[str, Any]] = []

    if target_kind == 'view_pairing':
        for idx, op in enumerate(ops):
            act = str(op.get('op') or '').strip().lower()
            if act not in ('confirm', 'ignore', 'remove'):
                raise ValueError(f'operations[{idx}].op 无效（view_pairing 仅支持 confirm/ignore/remove）: {act}')
            if act == 'remove':
                if not op.get('pair_id'):
                    raise ValueError(f'operations[{idx}] remove 必须提供 pair_id')
                diffs.append({'index': idx, 'op': 'remove', 'summary': f'移除配对规则 {op["pair_id"]}'})
            else:
                lib_sel = op.get('liberty')
                lef_sel = op.get('lef')
                if not isinstance(lib_sel, dict) or not isinstance(lef_sel, dict):
                    raise ValueError(f'operations[{idx}] {act} 必须提供 liberty 与 lef 选择器对象')
                for name, sel in (('liberty', lib_sel), ('lef', lef_sel)):
                    val = str(sel.get('value') or '')
                    if val.startswith('/') or (len(val) >= 2 and val[1] == ':'):
                        raise ValueError(f'operations[{idx}].{name} 禁止绝对路径: {val}')
                verb = '显式确认配对' if act == 'confirm' else '显式忽略配对'
                diffs.append({
                    'index': idx,
                    'op': act,
                    'summary': f'{verb}: Liberty({lib_sel.get("match_by")}={lib_sel.get("value")}) ↔ LEF({lef_sel.get("match_by")}={lef_sel.get("value")})',
                    'reason': str(op.get('reason') or ''),
                })
        return diffs

    if target_kind == 'library_config':
        for idx, op in enumerate(ops):
            act = str(op.get('op') or '').strip().lower()
            key = str(op.get('key') or '').strip()
            if act != 'set' or key not in ALLOWED_LIBRARY_CONFIG_KEYS:
                raise ValueError(
                    f'operations[{idx}] library_config 仅允许 op=set 且 key 在白名单 {sorted(ALLOWED_LIBRARY_CONFIG_KEYS)} 内'
                )
            diffs.append({
                'index': idx,
                'op': 'set',
                'key': key,
                'new_value': op.get('value'),
                'summary': f'更新单库配置 {key}',
            })
        return diffs

    if target_kind == 'corner_acceptance':
        for idx, op in enumerate(ops):
            act = str(op.get('op') or '').strip().lower()
            if act not in ('upsert_group', 'set_ip_groups'):
                raise ValueError(f'operations[{idx}] corner_acceptance 仅支持 upsert_group / set_ip_groups')
            diffs.append({'index': idx, 'op': act, 'summary': f'更新 Corner 验收表 ({act}: {op.get("key") or op.get("group") or ""})'})
        return diffs

    if target_kind == 'ip_partition':
        for idx, op in enumerate(ops):
            act = str(op.get('op') or '').strip().lower()
            if act != 'assign_version':
                raise ValueError(f'operations[{idx}] ip_partition 提案当前仅支持 assign_version（绝不删除历史轨道）')
            if not op.get('version') or not op.get('business_ip'):
                raise ValueError(f'operations[{idx}] assign_version 必须提供 version 与 business_ip')
            diffs.append({
                'index': idx,
                'op': act,
                'summary': f'将物理版本 {op["version"]} 归属确认至业务 IP {op["business_ip"]}',
            })
        return diffs

    if target_kind == 'workspace_skill':
        for idx, op in enumerate(ops):
            act = str(op.get('op') or '').strip().lower()
            if act != 'upsert_skill':
                raise ValueError(f'operations[{idx}] workspace_skill 仅支持 op=upsert_skill')
            sid = str(op.get('skill_id') or '').strip()
            content = str(op.get('content') or '')
            if not content.strip():
                raise ValueError(f'operations[{idx}] content 不能为空')
            target_path = _workspace_skill_path(work, sid)
            old_text = target_path.read_text(encoding='utf-8') if target_path.is_file() else ''
            diffs.append({
                'index': idx,
                'op': 'upsert_skill',
                'skill_id': sid,
                'target_path': f'work/skills/{sid}/SKILL.md',
                'summary': f'{"更新" if old_text else "新增"}工作区剧本 work/skills/{sid}/SKILL.md',
                'unified_diff': _unified_diff_text(old_text, content, f'work/skills/{sid}/SKILL.md'),
            })
        return diffs

    if target_kind == 'script_template':
        env = SandboxedEnvironment(undefined=StrictUndefined)
        for idx, op in enumerate(ops):
            act = str(op.get('op') or '').strip().lower()
            if act != 'upsert_template':
                raise ValueError(f'operations[{idx}] script_template 仅支持 op=upsert_template')
            tname = str(op.get('template_name') or '').strip()
            content = str(op.get('content') or '')
            if not content.strip():
                raise ValueError(f'operations[{idx}] content 不能为空')
            try:
                parsed = env.parse(content)
            except TemplateSyntaxError as exc:
                raise ValueError(f'operations[{idx}] Jinja2 模板语法错误（第 {exc.lineno} 行）: {exc.message}') from exc
            for node in parsed.find_all((jinja_nodes.Include, jinja_nodes.Extends, jinja_nodes.Import, jinja_nodes.FromImport)):
                raise ValueError(f'operations[{idx}] 安全限制：EDA 脚本模板禁止使用 {type(node).__name__} 外部引用指令')
            for attr_node in parsed.find_all(jinja_nodes.Getattr):
                if str(getattr(attr_node, 'attr', '') or '').startswith('_'):
                    raise ValueError(f'operations[{idx}] 安全限制：EDA 脚本模板禁止访问私有/魔术属性 {attr_node.attr}')
            target_path = _workspace_template_path(work, tname)
            old_text = target_path.read_text(encoding='utf-8') if target_path.is_file() else ''
            diffs.append({
                'index': idx,
                'op': 'upsert_template',
                'template_name': target_path.stem[:-4] if target_path.name.endswith('.csh.j2') else target_path.stem,
                'target_path': f'work/script_templates/{target_path.name}',
                'summary': f'{"更新" if old_text else "新增"}工作区 EDA 脚本模板 work/script_templates/{target_path.name}',
                'unified_diff': _unified_diff_text(old_text, content, f'work/script_templates/{target_path.name}'),
            })
        return diffs

    raise ValueError(f'不支持的 target_kind: {target_kind}')


def preview_proposal(work: str | Path, proposal_doc: dict[str, Any]) -> dict[str, Any]:
    """Validate proposal schema, check CAS fingerprint & idempotency, and return structured Diff without writing."""
    if not isinstance(proposal_doc, dict):
        raise ValueError('提案必须是 JSON 对象')
    validate(proposal_doc, 'decision_proposal')
    work_path = Path(work)
    diffs = _validate_operations(work_path, proposal_doc)

    vendor = proposal_doc['vendor']
    library = proposal_doc['library']
    target_kind = proposal_doc['target_kind']

    if target_kind not in _WORKSPACE_SCOPED_KINDS:
        folder = library_folder(work_path, vendor, library)
        if not folder.is_dir():
            raise ValueError(f'目标库不存在: {vendor}/{library}')

    live_fp = _target_fingerprint(work_path, target_kind, vendor, library, proposal_doc['operations'])
    exp_fp = proposal_doc['expected_fingerprint']
    conflict = live_fp != exp_fp
    log_file = _audit_log_file(work_path, target_kind, vendor, library)
    existing_event = _find_applied_proposal(log_file, proposal_doc['proposal_id'])

    return {
        'valid': True,
        'proposal_id': proposal_doc['proposal_id'],
        'target_kind': target_kind,
        'vendor': vendor,
        'library': library,
        'business_ip': proposal_doc.get('business_ip'),
        'expected_fingerprint': exp_fp,
        'live_fingerprint': live_fp,
        'fingerprint_conflict': conflict,
        'already_applied': existing_event is not None,
        'applied_event': existing_event,
        'can_apply': (not conflict) and (existing_event is None),
        'rationale': proposal_doc['rationale'],
        'evidence_refs': proposal_doc['evidence_refs'],
        'diff_preview': diffs,
        'trigger_recheck': bool(proposal_doc.get('trigger_recheck', False)),
        'supports_recheck': target_kind in ('view_pairing', 'library_config', 'corner_acceptance'),
    }


def apply_proposal(
    work: str | Path,
    proposal_doc: dict[str, Any],
    *,
    actor: str = 'web_user',
    confirmed: bool = False,
) -> dict[str, Any]:
    """Apply a validated proposal ONLY after explicit human confirmation (`confirmed=True`) and CAS check."""
    if not confirmed:
        raise ValueError('L2 安全护栏拦截：必须经人工确认（confirmed=True）后才可落盘执行提案')

    work_path = Path(work).resolve()
    # Lock order invariant: '.agent_proposals' < '.catalog' < 'libraries' < parent(work_path)
    lock_dir = work_path / '.agent_proposals'
    lock_dir.mkdir(parents=True, exist_ok=True)
    with locked(lock_dir):
        return _apply_proposal_locked(work_path, proposal_doc, actor=actor)


def _apply_proposal_locked(
    work_path: Path,
    proposal_doc: dict[str, Any],
    *,
    actor: str = 'web_user',
) -> dict[str, Any]:
    preview = preview_proposal(work_path, proposal_doc)
    if preview['already_applied']:
        return {
            'status': 'ALREADY_APPLIED',
            'idempotent': True,
            'proposal_id': proposal_doc['proposal_id'],
            'applied_event': preview['applied_event'],
            'live_fingerprint': preview['live_fingerprint'],
        }
    if preview['fingerprint_conflict']:
        raise ProposalConflictError(
            f'目标配置指纹已变化（期望 {preview["expected_fingerprint"]}，当前 {preview["live_fingerprint"]}），请刷新后再试'
        )

    vendor = proposal_doc['vendor']
    library = proposal_doc['library']
    target_kind = proposal_doc['target_kind']
    proposal_id = proposal_doc['proposal_id']
    business_ip = proposal_doc.get('business_ip')
    before_fp = preview['live_fingerprint']

    applied_results = []
    if target_kind == 'view_pairing':
        cur_fp = before_fp
        for op in proposal_doc['operations']:
            act = str(op['op']).strip().lower()
            try:
                res = upsert_view_pairing_rule(
                    work_path, vendor, library,
                    action=act,
                    liberty_selector=op.get('liberty'),
                    lef_selector=op.get('lef'),
                    pair_id=op.get('pair_id'),
                    business_ip=business_ip,
                    source='agent_confirmed',
                    reason=str(op.get('reason') or proposal_doc['rationale']),
                    expected_macros=op.get('expected_macros'),
                    expected_fingerprint=cur_fp,
                    actor=actor,
                    proposal_id=proposal_id,
                )
            except ViewPairingConflictError as exc:
                raise ProposalConflictError(str(exc)) from exc
            cur_fp = res['fingerprint']
            applied_results.append({'op': act, 'fingerprint': cur_fp, 'view_pairing_digest': res['view_pairing_digest']})
    elif target_kind == 'library_config':
        updates = {str(op['key']): op.get('value') for op in proposal_doc['operations']}
        update_library_config(work_path, vendor, library, updates)
        applied_results.append({'updated_keys': sorted(updates.keys())})
    elif target_kind == 'corner_acceptance':
        from copy import deepcopy
        cfg_wrap = load_corner_table_config(work_path)
        raw_table = cfg_wrap.get('table') if isinstance(cfg_wrap, dict) and isinstance(cfg_wrap.get('table'), dict) else None
        table = deepcopy(raw_table) if raw_table is not None else {
            'schema_version': 'corner_acceptance.v1',
            'groups': {},
            'ip_groups': {},
        }
        table.setdefault('schema_version', 'corner_acceptance.v1')
        for op in proposal_doc['operations']:
            if op['op'] == 'upsert_group':
                gname = str(op.get('key') or op.get('group') or '').strip()
                if not gname:
                    raise ValueError('upsert_group 缺少 key/group')
                table.setdefault('groups', {})[gname] = op.get('value') or []
            elif op['op'] == 'set_ip_groups':
                ipk = str(op.get('key') or '').strip()
                if not ipk:
                    raise ValueError('set_ip_groups 缺少 key')
                table.setdefault('ip_groups', {})[ipk] = op.get('value') or []
        save_corner_table_config(work_path, table)
        applied_results.append({'corner_table_updated': True})
    elif target_kind == 'ip_partition':
        from ai_lib_qor.application.ip_partition import apply_manual_partition_override
        for op in proposal_doc['operations']:
            apply_manual_partition_override(
                work_path, vendor, library,
                version=str(op['version']),
                business_ip=str(op['business_ip']),
                actor=actor,
            )
            applied_results.append({'version': op['version'], 'business_ip': op['business_ip']})
    elif target_kind == 'workspace_skill':
        for op in proposal_doc['operations']:
            sid = str(op['skill_id']).strip()
            target_path = _workspace_skill_path(work_path, sid)
            _write_text_atomic(target_path, str(op['content']))
            applied_results.append({'skill_id': sid, 'path': f'work/skills/{sid}/SKILL.md'})
    elif target_kind == 'script_template':
        for op in proposal_doc['operations']:
            tname = str(op['template_name']).strip()
            target_path = _workspace_template_path(work_path, tname)
            _write_text_atomic(target_path, str(op['content']))
            applied_results.append({'template_name': tname, 'path': f'work/script_templates/{target_path.name}'})

    after_fp = _target_fingerprint(work_path, target_kind, vendor, library, proposal_doc['operations'])
    if target_kind != 'view_pairing':
        log_file = _audit_log_file(work_path, target_kind, vendor, library)
        _append_proposal_event(log_file, {
            'event_at': utc_text(),
            'event_type': 'DECISION_PROPOSAL_APPLIED',
            'vendor': vendor,
            'library': library,
            'target_kind': target_kind,
            'actor': actor,
            'proposal_id': proposal_id,
            'rationale': proposal_doc['rationale'],
            'before_fingerprint': before_fp,
            'after_fingerprint': after_fp,
        })

    return {
        'status': 'APPLIED',
        'idempotent': False,
        'proposal_id': proposal_id,
        'target_kind': target_kind,
        'vendor': vendor,
        'library': library,
        'before_fingerprint': before_fp,
        'after_fingerprint': after_fp,
        'results': applied_results,
        'recheck_recommended': bool(proposal_doc.get('trigger_recheck', target_kind in ('view_pairing', 'library_config', 'corner_acceptance'))),
    }
