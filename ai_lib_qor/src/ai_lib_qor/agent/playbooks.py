"""Zero-code hot-pluggable playbook loader for `skills/*/SKILL.md` and `<work>/skills/*/SKILL.md`.

Parses lightweight YAML-style Frontmatter (`title`, `summary`, `quick_prompt`, `order`) with
Python stdlib only (no PyYAML dependency). Workspace skills under `<work>/skills/<id>/SKILL.md`
automatically extend or override built-in skills without touching any Python/JS code.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

_BUILTIN_SKILLS_ROOT = Path(__file__).resolve().parents[3] / 'skills'


def _parse_frontmatter(raw_text: str) -> tuple[dict[str, str], str]:
    """Extract simple `key: value` frontmatter block delimited by `---`, returning `(meta, body)`."""
    text = raw_text.lstrip('\ufeff')
    if not text.startswith('---'):
        return {}, text
    lines = text.splitlines()
    if not lines or lines[0].strip() != '---':
        return {}, text
    end_idx = None
    for idx in range(1, min(len(lines), 40)):
        if lines[idx].strip() == '---':
            end_idx = idx
            break
    if end_idx is None:
        return {}, text
    meta: dict[str, str] = {}
    for line in lines[1:end_idx]:
        stripped = line.strip()
        if not stripped or stripped.startswith('#') or ':' not in stripped:
            continue
        k, v = stripped.split(':', 1)
        key = k.strip().lower()
        val = v.strip()
        if len(val) >= 2 and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
            val = val[1:-1]
        if key:
            meta[key] = val
    body = '\n'.join(lines[end_idx + 1:]).lstrip('\n')
    return meta, body


def _parse_order(raw_val: str | None) -> int:
    try:
        return int(str(raw_val).strip())
    except (TypeError, ValueError):
        return 100


def _scan_dir(root: Path, source_label: str) -> dict[str, tuple[Path, str]]:
    found: dict[str, tuple[Path, str]] = {}
    if not root.is_dir() or root.is_symlink():
        return found
    for sub in sorted(root.iterdir()):
        if not sub.is_dir() or sub.is_symlink():
            continue
        md = sub / 'SKILL.md'
        if md.is_file() and not md.is_symlink():
            found[sub.name] = (md, source_label)
    return found


def _discover(work: str | Path | None = None) -> dict[str, tuple[Path, str]]:
    found = _scan_dir(_BUILTIN_SKILLS_ROOT, 'builtin')
    if work is not None:
        ws_root = Path(work) / 'skills'
        found.update(_scan_dir(ws_root, 'workspace'))
    return found


def list_playbooks(work: str | Path | None = None) -> list[dict[str, Any]]:
    """Return ordered list of discovered built-in + workspace playbooks with Frontmatter metadata."""
    discovered = _discover(work)
    items: list[dict[str, Any]] = []
    for pid, (md_path, src_label) in discovered.items():
        try:
            raw = md_path.read_text(encoding='utf-8')
        except OSError:
            continue
        meta, _ = _parse_frontmatter(raw)
        items.append({
            'id': pid,
            'title': meta.get('title') or pid,
            'summary': meta.get('summary') or '',
            'quick_prompt': meta.get('quick_prompt') or '',
            'order': _parse_order(meta.get('order')),
            'source': src_label,
            'path': f'work/skills/{pid}/SKILL.md' if src_label == 'workspace' else f'skills/{pid}/SKILL.md',
        })
    items.sort(key=lambda x: (x['order'], x['id']))
    return items


def load_playbook(playbook_id: str, work: str | Path | None = None) -> dict[str, Any]:
    """Load one playbook by id (checking `<work>/skills/` first, then built-in `skills/`)."""
    name = str(playbook_id or '').strip()
    if not name or '/' in name or '\\' in name or '..' in name:
        raise ValueError(f'无效的 playbook 名称: {playbook_id}')
    discovered = _discover(work)
    hit = discovered.get(name)
    if hit is None:
        raise ValueError(f'未找到 playbook: {name}')
    md_path, src_label = hit
    raw = md_path.read_text(encoding='utf-8')
    meta, body = _parse_frontmatter(raw)
    return {
        'id': name,
        'title': meta.get('title') or name,
        'summary': meta.get('summary') or '',
        'quick_prompt': meta.get('quick_prompt') or '',
        'order': _parse_order(meta.get('order')),
        'source': src_label,
        'content': body.strip() or raw.strip(),
    }
