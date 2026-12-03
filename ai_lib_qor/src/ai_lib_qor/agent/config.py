"""Secure LLM provider configuration loader for `ai_lib_qor.agent`.

Priority:
1. Environment variables (`AI_LIB_LLM_PROVIDER`, `AI_LIB_LLM_BASE_URL`, `AI_LIB_LLM_MODEL`,
   `AI_LIB_LLM_API_KEY`, `AI_LIB_LLM_API_KEY_ENV`, `AI_LIB_LLM_TIMEOUT`).
2. `work/agent_config.json` (gitignored, symlink-rejected, written with chmod 0600).

When no endpoint/key is configured, the agent automatically degrades cleanly to `offline` mode
(half-offline context pack export + validated decision JSON import).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

_ALLOWED_PROVIDERS = frozenset({'openai_compat', 'anthropic'})
_DEFAULT_TIMEOUT = 60
_DEFAULT_MAX_STEPS = 8


def agent_config_path(work: str | Path) -> Path:
    return Path(work) / 'agent_config.json'


def _read_config_file(work: str | Path) -> dict[str, Any]:
    path = agent_config_path(work)
    if path.is_symlink():
        raise ValueError('agent_config.json 不能为符号链接')
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'无法解析 agent_config.json: {exc}') from exc
    if not isinstance(raw, dict):
        raise ValueError('agent_config.json 顶层必须为 JSON 对象')
    return raw


def load_agent_config(work: str | Path) -> dict[str, Any]:
    """Load effective LLM runtime configuration (env overrides file). Contains resolved `api_key` in memory only."""
    file_cfg = _read_config_file(work)

    provider = str(
        os.environ.get('AI_LIB_LLM_PROVIDER')
        or file_cfg.get('provider')
        or 'openai_compat'
    ).strip().lower()
    if provider not in _ALLOWED_PROVIDERS:
        provider = 'openai_compat'

    base_url = str(
        os.environ.get('AI_LIB_LLM_BASE_URL')
        or file_cfg.get('base_url')
        or ''
    ).strip().rstrip('/')

    model = str(
        os.environ.get('AI_LIB_LLM_MODEL')
        or file_cfg.get('model')
        or ''
    ).strip()

    api_key_env = str(
        os.environ.get('AI_LIB_LLM_API_KEY_ENV')
        or file_cfg.get('api_key_env')
        or ''
    ).strip()

    api_key = str(os.environ.get('AI_LIB_LLM_API_KEY') or '').strip()
    key_source = 'env:AI_LIB_LLM_API_KEY' if api_key else None
    if not api_key and api_key_env:
        api_key = str(os.environ.get(api_key_env) or '').strip()
        if api_key:
            key_source = f'env:{api_key_env}'
    if not api_key and file_cfg.get('api_key'):
        api_key = str(file_cfg.get('api_key') or '').strip()
        if api_key:
            key_source = 'file:agent_config.json'

    try:
        timeout = int(os.environ.get('AI_LIB_LLM_TIMEOUT') or file_cfg.get('timeout_s') or _DEFAULT_TIMEOUT)
    except (TypeError, ValueError):
        timeout = _DEFAULT_TIMEOUT
    timeout = max(5, min(300, timeout))

    try:
        max_steps = int(os.environ.get('AI_LIB_LLM_MAX_STEPS') or file_cfg.get('max_steps') or _DEFAULT_MAX_STEPS)
    except (TypeError, ValueError):
        max_steps = _DEFAULT_MAX_STEPS
    max_steps = max(1, min(12, max_steps))

    # Local intranet vLLM/Ollama OpenAI-compatible servers may omit api_key if allow_no_key=True
    allow_no_key = bool(file_cfg.get('allow_no_key', False)) or (
        str(os.environ.get('AI_LIB_LLM_ALLOW_NO_KEY') or '').strip().lower() in ('1', 'true', 'yes')
    )
    configured = bool(base_url and model and (api_key or allow_no_key))

    return {
        'provider': provider,
        'base_url': base_url,
        'model': model,
        'api_key': api_key,
        'api_key_env': api_key_env,
        'allow_no_key': allow_no_key,
        'key_source': key_source,
        'timeout_s': timeout,
        'max_steps': max_steps,
        'configured': configured,
        'mode': 'live' if configured else 'offline',
    }


def agent_status(work: str | Path) -> dict[str, Any]:
    """Safe public status payload (NEVER includes raw `api_key`)."""
    try:
        cfg = load_agent_config(work)
    except ValueError as exc:
        return {
            'configured': False,
            'mode': 'offline',
            'error': str(exc),
            'provider': 'openai_compat',
            'model': '',
            'base_url_host': '',
            'max_steps': _DEFAULT_MAX_STEPS,
        }
    parsed = urlparse(cfg['base_url']) if cfg['base_url'] else None
    host = parsed.netloc if parsed and parsed.netloc else ''
    return {
        'configured': cfg['configured'],
        'mode': cfg['mode'],
        'provider': cfg['provider'],
        'model': cfg['model'],
        'base_url_host': host,
        'key_source': cfg['key_source'],
        'has_api_key': bool(cfg['api_key']),
        'allow_no_key': cfg['allow_no_key'],
        'max_steps': cfg['max_steps'],
        'timeout_s': cfg['timeout_s'],
    }


def save_agent_config(work: str | Path, payload: dict[str, Any]) -> dict[str, Any]:
    """Persist `work/agent_config.json` atomically with strict 0600 permissions (no symlinks)."""
    work_path = Path(work)
    work_path.mkdir(parents=True, exist_ok=True)
    target = agent_config_path(work_path)
    if target.is_symlink():
        raise ValueError('agent_config.json 不能为符号链接')

    provider = str(payload.get('provider') or 'openai_compat').strip().lower()
    if provider not in _ALLOWED_PROVIDERS:
        raise ValueError(f'不支持的 provider: {provider}（仅支持 openai_compat / anthropic）')
    base_url = str(payload.get('base_url') or '').strip().rstrip('/')
    if base_url and not (base_url.startswith('http://') or base_url.startswith('https://')):
        raise ValueError('base_url 必须以 http:// 或 https:// 开头')
    model = str(payload.get('model') or '').strip()

    existing = _read_config_file(work_path) if target.is_file() else {}
    out: dict[str, Any] = {
        'provider': provider,
        'base_url': base_url,
        'model': model,
        'allow_no_key': bool(payload.get('allow_no_key', existing.get('allow_no_key', False))),
        'timeout_s': max(5, min(300, int(payload.get('timeout_s') or existing.get('timeout_s') or _DEFAULT_TIMEOUT))),
        'max_steps': max(1, min(12, int(payload.get('max_steps') or existing.get('max_steps') or _DEFAULT_MAX_STEPS))),
    }
    if payload.get('api_key_env') is not None:
        out['api_key_env'] = str(payload.get('api_key_env') or '').strip()
    elif existing.get('api_key_env'):
        out['api_key_env'] = existing['api_key_env']

    if 'api_key' in payload:
        new_key = str(payload.get('api_key') or '').strip()
        if new_key:
            out['api_key'] = new_key
    elif existing.get('api_key'):
        out['api_key'] = existing['api_key']

    tmp = work_path / '.agent_config.json.tmp'
    if tmp.is_symlink():
        raise ValueError('临时配置文件路径不能为符号链接')
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.chmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            fh.write(json.dumps(out, ensure_ascii=False, indent=2) + '\n')
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    os.replace(tmp, target)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return agent_status(work_path)
