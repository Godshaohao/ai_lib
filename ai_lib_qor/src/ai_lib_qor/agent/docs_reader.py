"""Read-only, zero-RAW-scan document discovery, text extraction, and search for Agent Q&A.

Supports library delivery documentation already indexed in `file_index.json`:
- Plain-text documents: `.txt`, `.md`, `.markdown`, `.rst`, `.readme`, `.log`, `.csv`, `.tsv`,
  `.note`, `.notes`, `.release_notes`, `.errata`, and extensionless `README` / `RELEASE_NOTES` / `CHANGELOG`.
- PDF documents (`.pdf`):
  1. Primary: system `pdftotext -layout` (Poppler CLI, `shell=False`, strict timeout).
  2. Secondary: installed Python PDF library (`pypdf` / `PyPDF2` / `fitz`), if available.
  3. Built-in stdlib fallback: lightweight FlateDecode + `Tj`/`TJ` stream extractor (zero third-party deps).

Security & Architecture invariants:
- Strictly Layer 6 (`agent/`): zero Flask imports, zero `os.walk`, zero mutation of RAW/Formal/Work files.
- Only reads files registered in the saved `file_index.json` effective revision for `(vendor, library)`.
"""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
from typing import Any
import zlib

from ai_lib_qor.application.path_query import PathDataQuery, build_track_index_view
from ai_lib_qor.sources.layout import library_folder

_MAX_TEXT_BYTES = 10 * 1024 * 1024   # 10 MB cap for plain text docs
_MAX_PDF_BYTES = 50 * 1024 * 1024    # 50 MB cap for PDF docs
_PDF_TIMEOUT_SEC = 15

_TEXT_EXTS = frozenset({
    '.txt', '.md', '.markdown', '.rst', '.readme', '.log', '.csv', '.tsv',
    '.note', '.notes', '.release_notes', '.errata', '.rpt', '.sum', '.info',
})
_BINARY_BLOCK_EXTS = frozenset({
    '.xlsx', '.xls', '.doc', '.docx', '.ppt', '.pptx',
    '.gds', '.gds2', '.oas', '.db', '.zip', '.tar', '.gz', '.tgz', '.bz2', '.xz',
    '.png', '.jpg', '.jpeg', '.gif', '.svg', '.so', '.bin', '.exe',
})
_DOC_NAME_HINTS = (
    'readme', 'release_note', 'release-note', 'releasenote', 'release',
    'changelog', 'change_log', 'changes', 'history', 'errata', 'known_issue',
    'datasheet', 'user_guide', 'userguide', 'app_note', 'appnote', 'manual',
    'guide', 'notice', 'license', 'faq', 'spec',
)
_PRIORITY_HINTS = ('readme', 'release', 'errata', 'changelog', 'known_issue', 'datasheet')


def _classify_doc_member(view: str, rel_path: str) -> str | None:
    """Return `'PDF'`, `'TEXT'`, or `None` (not a readable text/PDF doc)."""
    v = str(view or '').upper()
    if v not in ('DOC', 'OTHER'):
        return None
    p = Path(str(rel_path).replace('\\', '/'))
    ext = p.suffix.lower()
    name_low = p.name.lower()
    if ext == '.pdf':
        return 'PDF'
    if ext in _BINARY_BLOCK_EXTS:
        return None
    if ext in _TEXT_EXTS:
        return 'TEXT'
    if not ext or ext == '.1st':
        if any(tok in name_low for tok in _DOC_NAME_HINTS):
            return 'TEXT'
    if v == 'DOC' and ext == '':
        return 'TEXT'
    return None


def _is_priority_doc(rel_path: str) -> bool:
    low = Path(str(rel_path).replace('\\', '/')).name.lower()
    return any(tok in low for tok in _PRIORITY_HINTS)


def _effective_doc_entries(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    revision: str | None = None,
    business_ip: str | None = None,
) -> tuple[Path, str | None, list[dict[str, Any]]]:
    work_path = Path(work)
    folder = library_folder(work_path, vendor, library)
    if not folder.is_dir():
        raise ValueError(f'库目录不存在: {vendor}/{library}')
    raw_idx = PathDataQuery(work_path).index(vendor, library)
    ip = str(business_ip or '').strip() or None
    if ip:
        idx, _, _ = build_track_index_view(folder, vendor, library, raw_idx, ip)
    else:
        idx = raw_idx
    revs = idx.get('revisions') or []
    target_rev = revision if (revision and revision in revs) else (revs[-1] if revs else None)
    docs: list[dict[str, Any]] = []
    if not target_rev:
        return folder, target_rev, docs

    for view, group in (idx.get('views') or {}).items():
        if str(view).upper() not in ('DOC', 'OTHER'):
            continue
        for rel_path, row in (group or {}).items():
            kind = _classify_doc_member(view, rel_path)
            if not kind:
                continue
            for entry in row.get('effective') or ():
                if entry.get('revision') == target_rev:
                    abs_path = str(entry.get('path') or '')
                    exists = False
                    size_bytes: int | None = None
                    if abs_path:
                        try:
                            st = Path(abs_path).stat()
                            exists = Path(abs_path).is_file()
                            size_bytes = st.st_size
                        except OSError:
                            exists = False
                    docs.append({
                        'relative_path': rel_path,
                        'view': str(view).upper(),
                        'kind': kind,
                        'version': str(entry.get('version') or ''),
                        'absolute_path': abs_path,
                        'exists': exists,
                        'size_bytes': size_bytes,
                        'is_priority': _is_priority_doc(rel_path),
                    })
                    break

    docs.sort(key=lambda d: (0 if d['is_priority'] else 1, 0 if d['kind'] == 'TEXT' else 1, d['relative_path'].casefold()))
    return folder, target_rev, docs


def _decode_text_bytes(raw: bytes) -> str:
    for enc in ('utf-8-sig', 'utf-8', 'gb18030', 'latin-1'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', errors='replace')


def _unescape_pdf_literal(raw: bytes) -> str:
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == 0x5C and i + 1 < n:  # backslash
            nxt = raw[i + 1]
            esc_map = {
                ord('n'): 0x0A, ord('r'): 0x0D, ord('t'): 0x09,
                ord('b'): 0x08, ord('f'): 0x0C,
                ord('('): ord('('), ord(')'): ord(')'), ord('\\'): ord('\\'),
            }
            if nxt in esc_map:
                out.append(esc_map[nxt])
                i += 2
                continue
            if 0x30 <= nxt <= 0x37:  # octal \ddd
                oct_digits = bytes([nxt])
                j = i + 2
                while j < min(n, i + 4) and 0x30 <= raw[j] <= 0x37:
                    oct_digits += bytes([raw[j]])
                    j += 1
                out.append(int(oct_digits, 8) & 0xFF)
                i = j
                continue
            if nxt in (0x0A, 0x0D):
                i += 2
                continue
        out.append(ch)
        i += 1
    return out.decode('utf-8', errors='replace')


def _extract_pdf_text_stdlib(pdf_path: Path) -> str:
    """Zero-dependency fallback extractor for uncompressed or FlateDecode text-layer PDFs."""
    data = pdf_path.read_bytes()
    streams: list[bytes] = []
    for m in re.finditer(rb'stream\r?\n(.*?)\r?\nendstream', data, flags=re.DOTALL):
        blob = m.group(1)
        try:
            streams.append(zlib.decompress(blob))
        except zlib.error:
            streams.append(blob)
    if not streams:
        streams.append(data)

    chunks: list[str] = []
    lit_re = re.compile(rb'\((?:\\.|[^\\()])*\)')
    tj_re = re.compile(rb'(\((?:\\.|[^\\()])*\))\s*Tj|\[(.*?)\]\s*TJ', flags=re.DOTALL)
    for st in streams:
        part: list[str] = []
        for m in tj_re.finditer(st):
            if m.group(1) is not None:
                txt = _unescape_pdf_literal(m.group(1)[1:-1])
                if txt:
                    part.append(txt)
            elif m.group(2) is not None:
                sub = ''.join(_unescape_pdf_literal(sm.group(0)[1:-1]) for sm in lit_re.finditer(m.group(2)))
                if sub:
                    part.append(sub)
        if part:
            chunks.append('\n'.join(part))
    return '\n\n'.join(chunks).strip()


def extract_document_text(
    abs_path: Path,
    kind: str,
    *,
    page_start: int | None = None,
    page_end: int | None = None,
) -> tuple[str, str, str]:
    """Return `(text, backend_name, extract_status)` for a TEXT or PDF file."""
    if not abs_path.is_file():
        raise FileNotFoundError(f'源文件不存在或不可读: {abs_path.name}')
    size = abs_path.stat().st_size
    if kind == 'TEXT':
        if size > _MAX_TEXT_BYTES:
            raise ValueError(f'文本文档过大（{size / (1024 * 1024):.1f} MB > 10 MB 上限）')
        text = _decode_text_bytes(abs_path.read_bytes())
        return text, 'text', ('OK' if text.strip() else 'EMPTY')

    if kind == 'PDF':
        if size > _MAX_PDF_BYTES:
            raise ValueError(f'PDF 文档过大（{size / (1024 * 1024):.1f} MB > 50 MB 上限）')

        # 1) Primary: poppler pdftotext
        pdftotext_bin = shutil.which('pdftotext')
        if pdftotext_bin:
            cmd = [pdftotext_bin, '-layout']
            if page_start is not None and int(page_start) >= 1:
                cmd.extend(['-f', str(int(page_start))])
            if page_end is not None and int(page_end) >= 1:
                cmd.extend(['-l', str(int(page_end))])
            cmd.extend([str(abs_path), '-'])
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    timeout=_PDF_TIMEOUT_SEC,
                    check=False,
                )
                if proc.returncode == 0:
                    text = _decode_text_bytes(proc.stdout)
                    if text.strip():
                        return text, 'pdftotext', 'OK'
            except (OSError, subprocess.TimeoutExpired):
                pass

        # 2) Secondary: optional Python PDF libs (pypdf / PyPDF2 / fitz)
        for mod_name in ('pypdf', 'PyPDF2'):
            try:
                mod = __import__(mod_name)
                reader = mod.PdfReader(str(abs_path))
                total_p = len(reader.pages)
                p0 = max(1, int(page_start or 1)) - 1
                p1 = min(total_p, int(page_end or total_p))
                pages_txt = [reader.pages[i].extract_text() or '' for i in range(p0, p1)]
                text = '\n\n'.join(pages_txt).strip()
                if text:
                    return text, mod_name, 'OK'
            except Exception:
                continue

        # 3) Built-in stdlib fallback (zero third-party deps)
        text = _extract_pdf_text_stdlib(abs_path)
        if text.strip():
            return text, 'stdlib_pdf', 'OK'
        return '', 'pdf_none', 'NO_TEXT_LAYER'

    raise ValueError(f'暂不支持的文档类型: {kind}')


def list_library_documents(
    work: str | Path,
    vendor: str,
    library: str,
    *,
    revision: str | None = None,
    business_ip: str | None = None,
    query: str | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    folder, target_rev, docs = _effective_doc_entries(
        work, vendor, library, revision=revision, business_ip=business_ip,
    )
    q = str(query or '').strip().casefold()
    if q:
        docs = [d for d in docs if q in d['relative_path'].casefold() or q in d['kind'].casefold()]
    lim = max(1, min(100, int(limit or 50)))
    items = [
        {
            'relative_path': d['relative_path'],
            'view': d['view'],
            'kind': d['kind'],
            'version': d['version'],
            'size_bytes': d['size_bytes'],
            'exists': d['exists'],
            'is_priority': d['is_priority'],
        }
        for d in docs[:lim]
    ]
    return {
        'vendor': vendor,
        'library': library,
        'business_ip': business_ip,
        'revision': target_rev,
        'total_documents': len(docs),
        'pdf_count': sum(1 for d in docs if d['kind'] == 'PDF'),
        'text_count': sum(1 for d in docs if d['kind'] == 'TEXT'),
        'documents': items,
        'truncated': len(docs) > lim,
        'folder': str(folder),
    }


def read_library_document(
    work: str | Path,
    vendor: str,
    library: str,
    relative_path: str,
    *,
    revision: str | None = None,
    business_ip: str | None = None,
    offset_chars: int = 0,
    max_chars: int = 6000,
    page_start: int | None = None,
    page_end: int | None = None,
) -> dict[str, Any]:
    folder, target_rev, docs = _effective_doc_entries(
        work, vendor, library, revision=revision, business_ip=business_ip,
    )
    req = str(relative_path or '').strip().replace('\\', '/')
    if not req:
        raise ValueError('relative_path 不能为空')
    matched = next((d for d in docs if d['relative_path'] == req), None)
    if matched is None:
        # Allow case-insensitive basename fallback when unambiguous
        cands = [d for d in docs if d['relative_path'].casefold() == req.casefold() or Path(d['relative_path']).name.casefold() == req.casefold()]
        if len(cands) == 1:
            matched = cands[0]
        elif len(cands) > 1:
            raise ValueError(f'文档名不唯一，请指定完整相对路径：{[c["relative_path"] for c in cands[:5]]}')
        else:
            raise ValueError(f'在有效版本 {target_rev or "无"} 中未找到可读文档: {req}')

    abs_p = Path(matched['absolute_path'])
    text, backend, status = extract_document_text(abs_p, matched['kind'], page_start=page_start, page_end=page_end)
    off = max(0, int(offset_chars or 0))
    cap = max(500, min(9000, int(max_chars or 6000)))
    snippet = text[off: off + cap]
    has_more = (off + cap) < len(text)
    note = ''
    if status == 'NO_TEXT_LAYER':
        note = '未能从该 PDF 提取到文本层（可能为扫描图片型 PDF 或加密 PDF），请直接人工查阅原文件。'
    elif status == 'EMPTY':
        note = '该文本文档为空。'
    return {
        'vendor': vendor,
        'library': library,
        'business_ip': business_ip,
        'revision': target_rev,
        'relative_path': matched['relative_path'],
        'version': matched['version'],
        'kind': matched['kind'],
        'extract_backend': backend,
        'extract_status': status,
        'total_chars': len(text),
        'offset_chars': off,
        'returned_chars': len(snippet),
        'has_more': has_more,
        'next_offset': (off + cap) if has_more else None,
        'content': snippet,
        'note': note,
        'folder': str(folder),
    }


def search_library_documents(
    work: str | Path,
    vendor: str,
    library: str,
    query: str,
    *,
    revision: str | None = None,
    business_ip: str | None = None,
    max_files: int = 15,
    max_hits_per_file: int = 4,
) -> dict[str, Any]:
    folder, target_rev, docs = _effective_doc_entries(
        work, vendor, library, revision=revision, business_ip=business_ip,
    )
    raw_q = str(query or '').strip()
    if not raw_q:
        raise ValueError('搜索关键词 query 不能为空')
    tokens = [t.casefold() for t in re.split(r'[\s,，;；|]+', raw_q) if t.strip()]
    if not tokens:
        raise ValueError('搜索关键词 query 不能为空')

    lim_files = max(1, min(30, int(max_files or 15)))
    lim_hits = max(1, min(10, int(max_hits_per_file or 4)))

    matches: list[dict[str, Any]] = []
    scanned_files = 0
    unreadable_files: list[dict[str, str]] = []

    for d in docs[:lim_files]:
        if not d['exists']:
            unreadable_files.append({'relative_path': d['relative_path'], 'reason': '源文件不存在'})
            continue
        scanned_files += 1
        try:
            text, backend, status = extract_document_text(Path(d['absolute_path']), d['kind'])
        except (OSError, ValueError) as exc:
            unreadable_files.append({'relative_path': d['relative_path'], 'reason': str(exc)})
            continue
        if status != 'OK' or not text:
            if status == 'NO_TEXT_LAYER':
                unreadable_files.append({'relative_path': d['relative_path'], 'reason': 'PDF 无文本层'})
            continue

        lines = text.splitlines()
        hits: list[dict[str, Any]] = []
        for idx, line in enumerate(lines):
            low = line.casefold()
            # Match if ANY token hits (rank lines matching ALL tokens higher)
            hit_cnt = sum(1 for tok in tokens if tok in low)
            if hit_cnt == 0:
                continue
            ctx_start = max(0, idx - 1)
            ctx_end = min(len(lines), idx + 2)
            excerpt = '\n'.join(l.strip() for l in lines[ctx_start:ctx_end] if l.strip())[:360]
            hits.append({
                'line_no': idx + 1,
                'score': hit_cnt,
                'excerpt': excerpt,
            })
        if hits:
            hits.sort(key=lambda h: (-h['score'], h['line_no']))
            matches.append({
                'relative_path': d['relative_path'],
                'version': d['version'],
                'kind': d['kind'],
                'extract_backend': backend,
                'total_hits': len(hits),
                'hits': [
                    {'line_no': h['line_no'], 'excerpt': h['excerpt']}
                    for h in hits[:lim_hits]
                ],
            })

    return {
        'vendor': vendor,
        'library': library,
        'business_ip': business_ip,
        'revision': target_rev,
        'query': raw_q,
        'total_documents': len(docs),
        'scanned_documents': scanned_files,
        'matched_documents': len(matches),
        'matches': matches,
        'unreadable_documents': unreadable_files[:10],
        'folder': str(folder),
    }
