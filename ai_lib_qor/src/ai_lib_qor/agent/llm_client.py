"""Zero-dependency stdlib HTTP streaming client for OpenAI-compatible and Anthropic LLM endpoints.

Uses Python standard library (`urllib.request`) exclusively so `pyproject.toml` adds ZERO third-party dependencies.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable


def _openai_tools_payload(tool_schemas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            'type': 'function',
            'function': {
                'name': t['name'],
                'description': t['description'],
                'parameters': t['parameters'],
            },
        }
        for t in tool_schemas
    ]


def _anthropic_tools_payload(tool_schemas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            'name': t['name'],
            'description': t['description'],
            'input_schema': t['parameters'],
        }
        for t in tool_schemas
    ]


def _call_openai_compat(
    cfg: dict[str, Any],
    messages: list[dict[str, Any]],
    tool_schemas: list[dict[str, Any]],
    *,
    stream_cb: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    url = cfg['base_url'].rstrip('/') + '/chat/completions'
    body: dict[str, Any] = {
        'model': cfg['model'],
        'messages': messages,
        'stream': True,
        'temperature': 0.2,
    }
    if tool_schemas:
        body['tools'] = _openai_tools_payload(tool_schemas)
        body['tool_choice'] = 'auto'

    headers = {
        'Content-Type': 'application/json',
        'Accept': 'text/event-stream, application/json',
    }
    if cfg.get('api_key'):
        headers['Authorization'] = f'Bearer {cfg["api_key"]}'

    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
        headers=headers,
        method='POST',
    )

    content_parts: list[str] = []
    tool_acc: dict[int, dict[str, Any]] = {}

    try:
        with urllib.request.urlopen(req, timeout=cfg.get('timeout_s', 60)) as resp:
            ctype = (resp.headers.get('Content-Type') or '').lower()
            if 'text/event-stream' not in ctype:
                raw_json = json.loads(resp.read().decode('utf-8', errors='replace'))
                msg = ((raw_json.get('choices') or [{}])[0]).get('message') or {}
                txt = str(msg.get('content') or '')
                if txt and stream_cb:
                    stream_cb(txt)
                tcalls = []
                for tc in msg.get('tool_calls') or ():
                    fn = tc.get('function') or {}
                    try:
                        parsed_args = json.loads(fn.get('arguments') or '{}')
                    except ValueError:
                        parsed_args = {}
                    tcalls.append({
                        'id': str(tc.get('id') or f'call_{len(tcalls)}'),
                        'name': str(fn.get('name') or ''),
                        'arguments': parsed_args if isinstance(parsed_args, dict) else {},
                    })
                return {'content': txt, 'tool_calls': tcalls}

            for raw_line in resp:
                line = raw_line.decode('utf-8', errors='replace').strip()
                if not line or not line.startswith('data:'):
                    continue
                payload = line[5:].strip()
                if payload == '[DONE]':
                    break
                try:
                    chunk = json.loads(payload)
                except ValueError:
                    continue
                choices = chunk.get('choices') or []
                if not choices:
                    continue
                delta = choices[0].get('delta') or {}
                txt = delta.get('content')
                if txt:
                    content_parts.append(str(txt))
                    if stream_cb:
                        stream_cb(str(txt))
                for tc in delta.get('tool_calls') or ():
                    idx = int(tc.get('index', 0))
                    slot = tool_acc.setdefault(idx, {'id': '', 'name': '', 'arguments': []})
                    if tc.get('id'):
                        slot['id'] = str(tc['id'])
                    fn = tc.get('function') or {}
                    if fn.get('name'):
                        slot['name'] += str(fn['name'])
                    if fn.get('arguments'):
                        slot['arguments'].append(str(fn['arguments']))
    except urllib.error.HTTPError as exc:
        err_body = exc.read(500).decode('utf-8', errors='replace') if exc.fp else ''
        raise RuntimeError(f'LLM 接口返回 HTTP {exc.code}: {err_body[:240]}') from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f'无法连接内网 LLM 接口: {exc.reason}') from exc

    tool_calls = []
    for idx in sorted(tool_acc):
        slot = tool_acc[idx]
        raw_args = ''.join(slot['arguments']).strip() or '{}'
        try:
            parsed_args = json.loads(raw_args)
        except ValueError:
            parsed_args = {}
        tool_calls.append({
            'id': slot['id'] or f'call_{idx}',
            'name': slot['name'],
            'arguments': parsed_args if isinstance(parsed_args, dict) else {},
        })

    return {'content': ''.join(content_parts), 'tool_calls': tool_calls}


def _call_anthropic(
    cfg: dict[str, Any],
    messages: list[dict[str, Any]],
    tool_schemas: list[dict[str, Any]],
    *,
    stream_cb: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    base = cfg['base_url'].rstrip('/')
    url = base + ('/messages' if base.endswith('/v1') else '/v1/messages')
    system_parts = [m['content'] for m in messages if m.get('role') == 'system' and m.get('content')]
    conv_msgs = []
    for m in messages:
        role = m.get('role')
        if role == 'system':
            continue
        if role == 'tool':
            conv_msgs.append({
                'role': 'user',
                'content': [{
                    'type': 'tool_result',
                    'tool_use_id': m.get('tool_call_id') or 'call_0',
                    'content': str(m.get('content') or ''),
                }],
            })
        elif role == 'assistant' and m.get('tool_calls'):
            blocks = []
            if m.get('content'):
                blocks.append({'type': 'text', 'text': str(m['content'])})
            for tc in m['tool_calls']:
                fn = tc.get('function') or {}
                try:
                    inp = json.loads(fn.get('arguments') or '{}')
                except ValueError:
                    inp = {}
                blocks.append({
                    'type': 'tool_use',
                    'id': tc.get('id') or 'call_0',
                    'name': fn.get('name') or '',
                    'input': inp if isinstance(inp, dict) else {},
                })
            conv_msgs.append({'role': 'assistant', 'content': blocks})
        else:
            conv_msgs.append({'role': role, 'content': str(m.get('content') or '')})

    body: dict[str, Any] = {
        'model': cfg['model'],
        'max_tokens': 2048,
        'messages': conv_msgs,
    }
    if system_parts:
        body['system'] = '\n\n'.join(system_parts)
    if tool_schemas:
        body['tools'] = _anthropic_tools_payload(tool_schemas)

    headers = {
        'Content-Type': 'application/json',
        'anthropic-version': '2023-06-01',
    }
    if cfg.get('api_key'):
        headers['x-api-key'] = cfg['api_key']

    req = urllib.request.Request(
        url,
        data=json.dumps(body, ensure_ascii=False).encode('utf-8'),
        headers=headers,
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=cfg.get('timeout_s', 60)) as resp:
            data = json.loads(resp.read().decode('utf-8', errors='replace'))
    except urllib.error.HTTPError as exc:
        err_body = exc.read(500).decode('utf-8', errors='replace') if exc.fp else ''
        raise RuntimeError(f'Anthropic 接口返回 HTTP {exc.code}: {err_body[:240]}') from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f'无法连接内网 LLM 接口: {exc.reason}') from exc

    text_parts = []
    tool_calls = []
    for blk in data.get('content') or ():
        if blk.get('type') == 'text' and blk.get('text'):
            t = str(blk['text'])
            text_parts.append(t)
            if stream_cb:
                stream_cb(t)
        elif blk.get('type') == 'tool_use':
            tool_calls.append({
                'id': str(blk.get('id') or f'call_{len(tool_calls)}'),
                'name': str(blk.get('name') or ''),
                'arguments': blk.get('input') if isinstance(blk.get('input'), dict) else {},
            })
    return {'content': ''.join(text_parts), 'tool_calls': tool_calls}


def call_llm(
    cfg: dict[str, Any],
    messages: list[dict[str, Any]],
    tool_schemas: list[dict[str, Any]],
    *,
    stream_cb: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    provider = str(cfg.get('provider') or 'openai_compat').strip().lower()
    if provider == 'anthropic':
        return _call_anthropic(cfg, messages, tool_schemas, stream_cb=stream_cb)
    return _call_openai_compat(cfg, messages, tool_schemas, stream_cb=stream_cb)
