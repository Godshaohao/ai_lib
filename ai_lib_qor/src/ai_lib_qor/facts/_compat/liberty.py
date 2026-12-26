"""Cross-check one LEF review target against a Liberty file."""

from __future__ import annotations

import argparse
import gzip
import json
from pathlib import Path
import re
import sys

SCHEMA_VERSION = 'lef_liberty_check.v1'
OUTPUT_JSON = 'lef_liberty_check.json'
OUTPUT_MD = 'lef_liberty_check.md'
LIBERTY_PARSER_VERSION = 'standalone-interface-4'
_POWER_TYPES = {'primary_power', 'backup_power', 'internal_power'}
_GROUND_TYPES = {'primary_ground', 'backup_ground', 'internal_ground'}
_PROCESS_CORNER_RE = re.compile(r'(?:^|[_.-])(SSG|FFG|TTG|FFPG|SSPG|TTNOMINAL|FAST|SLOW|TYP|TT|SS|FF|SF|FS)(?=$|[_.-])', re.IGNORECASE)
_RC_CORNER_RE = re.compile(r'(?:^|[_.-])(SIGRCMIN|SIGRCMAX)(?=$|[_.-])', re.IGNORECASE)
_RE_ATTR = re.compile(r'^\s*([A-Za-z_][\w]*)\s*:\s*([^;]+)\s*;')
_RE_MEMBERS = re.compile(r'^\s*members\s*\((.+)\)\s*$', re.I | re.S)
_STREAM_MARKER = re.compile(r'[{};"/\\*\n]')
_RE_GROUP = re.compile(r'^([A-Za-z_]\w*)\s*\((.*?)\)\s*$', re.S)


def _clean_name(value: str) -> str:
    return value.strip().strip('"').strip("'")


def _clean_attr_value(value: str):
    cleaned = _clean_name(value)
    if cleaned.lower() in {'true', 'false'}:
        return cleaned.lower() == 'true'
    return cleaned


def parse_liberty_interface_data_file(
    path: str | Path,
    *,
    chunk_size: int = 1024 * 1024,
    errors: str = 'replace',
    stream_override=None,
) -> dict:
    """Standalone streaming extraction of scalar cell, pin, PG pin and PVT facts."""
    source = Path(path)
    opener = gzip.open if source.name.lower().endswith('.gz') else open
    result = {'source': str(source), 'libraries': {}, 'library_order': [], 'stats': {}}
    stack: list[tuple[str, dict | None]] = []
    limitations: list[dict] = []
    complete = True
    line_no = 1
    statement_start = 1
    statement: list[str] = []
    quote = escape = line_comment = block_comment = False
    pending_slash = pending_star = escape_next = False

    def note(reason: str, text: str = '') -> None:
        if len(limitations) < 100:
            limitations.append({'line': statement_start, 'reason': reason, 'statement': text[:160]})

    def accept_statement(delimiter: str) -> None:
        nonlocal complete, statement, statement_start
        raw = ''.join(statement)
        leading = raw[:len(raw) - len(raw.lstrip())]
        event_line = statement_start + leading.count('\n')
        text = raw.strip()
        statement = []
        parent, record = stack[-1] if stack else ('', None)
        if delimiter == '{':
            match = _RE_GROUP.fullmatch(text)
            kind, name = (match.group(1).lower(), _clean_name(match.group(2))) if match else ('unknown', '')
            value = None
            if match is None and parent in {'', 'library', 'cell'}:
                complete = False
                note('malformed_group_header', text)
            if kind == 'library' and not stack:
                if not name or name in result['libraries']:
                    complete = False
                value = {'name': name, 'line_start': event_line, 'cells': {}, 'cell_order': [],
                         'operating_conditions': {}, 'nom': {}, 'bus_types': {}}
                result['libraries'][name] = value
                result['library_order'].append(name)
            elif kind == 'type' and parent == 'library' and record is not None:
                value = {'name': name, 'bit_from': None, 'bit_to': None, 'bit_width': None, 'downto': None}
                if name:
                    record['bus_types'][name] = value
            elif kind == 'cell' and parent == 'library' and record is not None:
                if not name or name in record['cells']:
                    complete = False
                value = {'name': name, 'line_start': event_line, 'area': None, 'is_macro': None,
                         'is_pad': None, 'attrs': {}, 'attr_lines': {}, 'pins': {}, 'pin_order': [], 'pg_pins': {},
                         '_library': record}
                record['cells'][name] = value
                record['cell_order'].append(name)
            elif kind in {'pin', 'pg_pin'} and parent in {'cell', 'bus', 'bundle'} and record is not None:
                group = 'pins' if kind == 'pin' else 'pg_pins'
                cell = record if parent == 'cell' else record.get('cell')
                if cell is None:
                    complete = False
                    note('bus_pin_without_parent_cell', text)
                    cell = {'pins': {}, 'pg_pins': {}, 'pin_order': []}
                raw_arg = match.group(2) if match else ''
                pin_names = [_clean_name(part) for part in raw_arg.split(',')] if ',' in raw_arg else [name]
                created_pins = []
                if not pin_names or any(not pn for pn in pin_names) or len(pin_names) != len(set(pin_names)):
                    complete = False
                for pn in pin_names:
                    if not pn:
                        continue
                    if pn in cell[group]:
                        complete = False
                    p_rec = {'name': pn, 'line_start': event_line}
                    p_rec.update({'direction': None, 'capacitance': None, 'function': None} if kind == 'pin'
                                 else {'pg_type': None, 'voltage_name': None})
                    if parent in {'bus', 'bundle'} and kind == 'pin' and p_rec['direction'] is None:
                        p_rec['direction'] = record.get('direction')
                    cell[group][pn] = p_rec
                    if kind == 'pin':
                        cell['pin_order'].append(pn)
                        if parent in {'bus', 'bundle'}:
                            record['explicit_pin_count'] += 1
                            record['explicit_pins'].append(p_rec)
                    created_pins.append(p_rec)
                if len(created_pins) == 1:
                    value = created_pins[0]
                elif created_pins:
                    value = {'_multi': created_pins}
                else:
                    value = None
            elif kind == 'operating_conditions' and parent == 'library' and record is not None:
                value = {'name': name}
                record['operating_conditions'][name] = value
            elif kind in {'bus', 'bundle'} and parent == 'cell' and record is not None:
                value = {
                    'name': name,
                    'cell': record,
                    'direction': None,
                    'bus_type': None,
                    'explicit_pin_count': 0,
                    'explicit_pins': [],
                    'members': [],
                    'line_start': event_line,
                }
            stack.append((kind, value))
        elif delimiter == '}':
            if text or not stack:
                complete = False
                note('unbalanced_group_close', text)
            else:
                closed_kind, closed_record = stack.pop()
                if closed_kind == 'cell' and isinstance(closed_record, dict):
                    closed_record.pop('_library', None)
                elif closed_kind in {'bus', 'bundle'} and isinstance(closed_record, dict):
                    parent_dir = closed_record.get('direction')
                    if parent_dir:
                        for p_rec in closed_record.get('explicit_pins') or ():
                            if p_rec.get('direction') is None:
                                p_rec['direction'] = parent_dir
                    cell = closed_record.get('cell')
                    expanded = False
                    if closed_kind == 'bundle' and closed_record.get('members') and isinstance(cell, dict):
                        missing_dir = False
                        for member_name in closed_record['members']:
                            existing = cell['pins'].get(member_name)
                            if existing is not None:
                                if existing.get('direction') is None and parent_dir:
                                    existing['direction'] = parent_dir
                            elif parent_dir:
                                cell['pins'][member_name] = {
                                    'name': member_name,
                                    'line_start': closed_record.get('line_start', event_line),
                                    'direction': parent_dir,
                                    'capacitance': None,
                                    'function': None,
                                }
                                cell['pin_order'].append(member_name)
                            else:
                                missing_dir = True
                        if not missing_dir:
                            expanded = True
                    if closed_record.get('explicit_pin_count', 0) == 0 and not expanded:
                        if closed_kind == 'bus' and closed_record.get('bus_type') and parent_dir and isinstance(cell, dict):
                            lib_rec = cell.get('_library')
                            btype = (lib_rec or {}).get('bus_types', {}).get(closed_record['bus_type'])
                            if btype and btype.get('bit_from') is not None and btype.get('bit_to') is not None:
                                try:
                                    b_from = int(btype['bit_from'])
                                    b_to = int(btype['bit_to'])
                                    count = abs(b_from - b_to) + 1
                                    if 1 <= count <= 4096:
                                        step = -1 if b_from >= b_to else 1
                                        for bit in range(b_from, b_to + step, step):
                                            member_name = f"{closed_record['name']}[{bit}]"
                                            if member_name in cell['pins']:
                                                complete = False
                                            cell['pins'][member_name] = {
                                                'name': member_name,
                                                'line_start': closed_record.get('line_start', event_line),
                                                'direction': parent_dir,
                                                'capacitance': None,
                                                'function': None,
                                            }
                                            cell['pin_order'].append(member_name)
                                        expanded = True
                                except (TypeError, ValueError):
                                    expanded = False
                        if not expanded:
                            complete = False
                            note('bus_without_explicit_member_pins', closed_record.get('name', ''))
        elif delimiter == ';':
            if re.match(r'^(pin|pg_pin|bus|bundle|cell|library)\s*\(', text, re.I):
                complete = False
                note('incomplete_object_group', text)
            if parent == 'bundle' and record is not None:
                m_mem = _RE_MEMBERS.match(text)
                if m_mem:
                    members = [_clean_name(part) for part in m_mem.group(1).split(',') if _clean_name(part)]
                    if members:
                        record['members'].extend(members)
                    statement_start = line_no
                    return
            match = _RE_ATTR.match(text + ';')
            if match and record is not None:
                key, value = match.group(1), _clean_attr_value(match.group(2))
                if parent == 'library' and key in {'nom_process', 'nom_voltage', 'nom_temperature', 'default_operating_conditions'}:
                    record.setdefault('nom', {})[key] = value
                elif parent == 'cell':
                    if key == 'area':
                        try:
                            value = float(value)
                        except (TypeError, ValueError):
                            pass
                    if key in {'area', 'is_macro', 'is_pad', 'cell_footprint'}:
                        record[key] = value
                    record['attrs'][key] = value
                    record['attr_lines'][key] = event_line
                elif parent == 'pin' and key in {'direction', 'capacitance', 'function', 'related_power_pin', 'related_ground_pin'}:
                    if '_multi' in record:
                        for p_rec in record['_multi']:
                            p_rec[key] = value
                    else:
                        record[key] = value
                elif parent in {'bus', 'bundle'} and key in {'direction', 'bus_type'}:
                    record[key] = value
                    if key == 'direction' and value:
                        for p_rec in record.get('explicit_pins') or ():
                            if p_rec.get('direction') is None:
                                p_rec['direction'] = value
                elif parent == 'type' and key in {'bit_from', 'bit_to', 'bit_width', 'downto'}:
                    record[key] = value
                elif parent == 'pg_pin' and key in {'pg_type', 'voltage_name'}:
                    if '_multi' in record:
                        for p_rec in record['_multi']:
                            p_rec[key] = value
                    else:
                        record[key] = value
                elif parent == 'operating_conditions':
                    record[key] = value
        statement_start = line_no

    def should_capture() -> bool:
        return not stack or stack[-1][0] in {'library', 'type', 'cell', 'pin', 'pg_pin', 'bus', 'bundle', 'operating_conditions'}

    def _consume_stream(stream) -> None:
        nonlocal line_no, quote, escape, line_comment, block_comment, pending_slash, pending_star, escape_next, complete
        while True:
            chunk = stream.read(chunk_size)
            if not chunk:
                break
            position = 0
            for marker in _STREAM_MARKER.finditer(chunk):
                segment = chunk[position:marker.start()]
                char = marker.group()
                if line_comment:
                    line_no += segment.count('\n')
                    if char == '\n':
                        line_comment = False
                        line_no += 1
                        if should_capture():
                            statement.append('\n')
                    position = marker.end()
                    continue
                if block_comment:
                    line_no += segment.count('\n')
                    if should_capture() and segment.count('\n'):
                        statement.append('\n' * segment.count('\n'))
                    if segment:
                        pending_star = False
                    if pending_star and char == '/':
                        block_comment = pending_star = False
                        position = marker.end()
                        continue
                    pending_star = char == '*'
                    line_no += char.count('\n')
                    position = marker.end()
                    continue
                if quote:
                    line_no += segment.count('\n') + char.count('\n')
                    if should_capture():
                        statement.extend((segment, char))
                    if segment:
                        escape_next = False
                    if char == '\\':
                        escape_next = not escape_next
                    elif char == '"':
                        if not escape_next:
                            quote = False
                        escape_next = False
                    position = marker.end()
                    continue
                if pending_slash:
                    if segment:
                        if should_capture():
                            statement.extend(('/', segment))
                        pending_slash = False
                    elif char == '/':
                        line_comment = True
                        pending_slash = False
                        position = marker.end()
                        continue
                    elif char == '*':
                        block_comment = True
                        pending_slash = False
                        if should_capture():
                            statement.append(' ')
                        position = marker.end()
                        continue
                    else:
                        if should_capture():
                            statement.append('/')
                        pending_slash = False
                elif segment and should_capture():
                    statement.append(segment)
                line_no += segment.count('\n')
                if char == '/':
                    pending_slash = True
                elif char == '"':
                    quote = True
                    escape_next = False
                    if should_capture():
                        statement.append(char)
                elif char in '{};':
                    accept_statement(char)
                elif char == '*' and should_capture():
                    statement.append(char)
                if char == '\n':
                    if should_capture():
                        statement.append(char)
                    line_no += 1
                position = marker.end()
            tail = chunk[position:]
            if line_comment or block_comment:
                line_no += tail.count('\n')
            elif quote:
                line_no += tail.count('\n')
                if should_capture():
                    statement.append(tail)
            elif pending_slash:
                if should_capture():
                    statement.extend(('/', tail))
                pending_slash = False
            elif should_capture():
                statement.append(tail)
        if pending_slash:
            statement.append('/')
        if quote or block_comment or stack or ''.join(statement).strip():
            complete = False
            note('truncated_or_unbalanced_input', ''.join(statement))

    try:
        if stream_override is not None:
            _consume_stream(stream_override)
        else:
            with opener(source, 'rt', encoding='utf-8', errors=errors, newline='') as stream:
                _consume_stream(stream)
    except (OSError, EOFError) as exc:
        raise ValueError(f'无法读取 Liberty 文件 {source}: {exc}') from exc

    result['stats'] = {
        'library_count': len(result['libraries']),
        'cell_count': sum(len(lib['cells']) for lib in result['libraries'].values()),
        'pin_count': sum(len(cell['pins']) for lib in result['libraries'].values() for cell in lib['cells'].values()),
        'pg_pin_count': sum(len(cell['pg_pins']) for lib in result['libraries'].values() for cell in lib['cells'].values()),
    }
    has_supported_interface_facts = (
        result['stats']['library_count'] > 0
        and result['stats']['cell_count'] > 0
        and result['stats']['pin_count'] + result['stats']['pg_pin_count'] > 0
    )
    interface_extraction_available = complete and has_supported_interface_facts
    result['semantic_coverage'] = {
        'schema_version': 'semantic_parser_coverage.v1',
        'validated': interface_extraction_available,
        'validation_scope': 'supported_interface_extraction_only',
        'basis': '抽取器支持范围内的接口事实已读取；不代表完整 Liberty 语法或全部语义验证',
        'validation_note': (
            '已识别 Library、Cell 与至少一个 Pin/PG Pin；时序表格等未纳入本核查。'
            if interface_extraction_available else
            '未能确认有效的 Library/Cell/Pin 接口事实，或输入结构不完整；不可据此认定 Pin 集合完整。'
        ),
        'port_set': 'PRESENT' if interface_extraction_available else 'NOT_EXTRACTED',
        'pg_port_set': 'PRESENT' if interface_extraction_available else 'NOT_EXTRACTED',
    }
    result['parse_limitations'] = limitations
    result['unparsed_features'] = limitations
    return result
