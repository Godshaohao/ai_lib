#!/usr/bin/env python3
"""Pack incremental updates into ONE single JSON file segmented into clipboard-safe blocks (<= 220,000 chars/block).

Why single-JSON multi-block:
- On the target machine you only create ONE `.json` file (plus ONE tiny `restore_*.py` script),
  instead of juggling 10+ separate part files.
- Inside that single `.json`, `"blocks": [ ... ]` places each block on its own line with explicit
  visual markers (`"__BLOCK_START__":"===== BLOCK 02/11 ====="` ... `"__BLOCK_END__":"===== END 02/11 ====="`)
  and strict character cap (`<= 220,000` chars per copy-paste segment, safely under 250,000).
- Large/binary files are compressed with stdlib `gzip -9` (or optional `lzma`) before base64 chunking.
- The generated restore script validates every block's `block_sha256`, every file chunk's `chunk_sha256`,
  and the global `bundle_manifest_sha256` before writing a single byte to the repo — and if a paste
  corrupts JSON syntax or drops/truncates a block, its line-level scanner pinpoints the EXACT block
  number (`01/11`..`11/11`) to re-paste!
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import gzip
import hashlib
import json
import lzma
from pathlib import Path
from typing import Any

BLOCKED_FORMAT = 'engineering_agent_kernel_blocked_bundle'
BLOCKED_VERSION = 2
DEFAULT_MAX_CHARS = 220_000
_BLOCK_OVERHEAD_RESERVE = 4_000


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def _encode_payload(raw: bytes, codec: str) -> tuple[str, str, str, int]:
    if codec == 'gzip':
        comp = gzip.compress(raw, compresslevel=9, mtime=0)
        return 'gzip+base64', base64.b64encode(comp).decode('ascii'), _sha256_bytes(comp), len(comp)
    if codec == 'lzma':
        comp = lzma.compress(raw, preset=9)
        return 'lzma+base64', base64.b64encode(comp).decode('ascii'), _sha256_bytes(comp), len(comp)
    if codec == 'none':
        return 'base64', base64.b64encode(raw).decode('ascii'), _sha256_bytes(raw), len(raw)
    raise ValueError(f'Unsupported codec: {codec}')


def _render_restore_script(bundle_id: str, prev_hint: str, max_chars: int) -> str:
    return f'''#!/usr/bin/env python3
"""Verify and restore single-JSON multi-block incremental bundle `{bundle_id}` (<= {max_chars:,} chars/block).

Usage:
  # 1. Verify all blocks inside the single JSON before touching repo:
  python3 restore_{bundle_id}.py --verify-only

  # 2. Restore into ai_lib checkout (parent directory containing ai_lib_qor/):
  python3 restore_{bundle_id}.py /path/to/ai_lib
"""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
from typing import Any

BUNDLE_ID = {bundle_id!r}
EXPECTED_FORMAT = {BLOCKED_FORMAT!r}
EXPECTED_VERSION = {BLOCKED_VERSION}


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _decode_bytes(encoding: str, b64_text: str, expected_comp_sha: str | None = None) -> bytes:
    blob = base64.b64decode(b64_text.encode("ascii"), validate=True)
    if expected_comp_sha and _sha256_bytes(blob) != expected_comp_sha:
        raise ValueError("compressed payload SHA-256 mismatch")
    if encoding == "base64":
        return blob
    if encoding == "gzip+base64":
        return gzip.decompress(blob)
    if encoding == "lzma+base64":
        import lzma
        return lzma.decompress(blob)
    raise ValueError(f"Unsupported encoding: {{encoding}}")


def _safe_rel(path_str: str) -> PurePosixPath:
    rel = PurePosixPath(path_str)
    if rel.is_absolute() or ".." in rel.parts or rel.parts[:1] != ("ai_lib_qor",):
        raise ValueError(f"Invalid relative path in bundle: {{path_str}}")
    return rel


def _diagnose_broken_json_lines(raw_text: str, json_err: Exception) -> str:
    """When whole-file JSON parsing fails after copy-paste, pinpoint the exact broken/missing block line."""
    lines = raw_text.splitlines()
    found_blocks: dict[int, int] = {{}}
    issues: list[str] = [f"整文件 JSON 解析失败: {{json_err}}"]
    expected_total: int | None = None

    m_tot = re.search(r'"block_total"\\s*:\\s*(\\d+)', raw_text)
    if m_tot:
        expected_total = int(m_tot.group(1))

    for lineno, line in enumerate(lines, start=1):
        stripped = line.strip()
        if '"__BLOCK_START__"' not in stripped:
            continue
        m_lbl = re.search(r'===== BLOCK (\\d+)/(\\d+) =====', stripped)
        lbl = f"{{m_lbl.group(1)}}/{{m_lbl.group(2)}}" if m_lbl else f"line {{lineno}}"
        b_idx = int(m_lbl.group(1)) if m_lbl else None
        if m_lbl and expected_total is None:
            expected_total = int(m_lbl.group(2))

        candidate = stripped[:-1] if stripped.endswith(",") else stripped
        try:
            bdoc = json.loads(candidate)
        except Exception as exc:
            issues.append(f"  - [板块截断/语法损坏] BLOCK {{lbl}} (第 {{lineno}} 行): {{exc}} — 请重新复制该板块")
            continue

        payload_sha = _sha256_text(_canonical_json({{
            "files": bdoc.get("files") or [],
            "file_chunks": bdoc.get("file_chunks") or [],
        }}))
        if payload_sha != bdoc.get("block_sha256"):
            issues.append(f"  - [板块哈希不匹配] BLOCK {{lbl}} (第 {{lineno}} 行) 内容被改动 — 请重新复制该板块")
        elif b_idx is not None:
            if b_idx in found_blocks:
                issues.append(f"  - [重复粘贴] BLOCK {{lbl}} 重复出现在第 {{found_blocks[b_idx]}} 行与第 {{lineno}} 行")
            else:
                found_blocks[b_idx] = lineno

    if expected_total is not None:
        missing = [i for i in range(1, expected_total + 1) if i not in found_blocks]
        if missing:
            miss_txt = ", ".join(f"BLOCK {{i:02d}}/{{expected_total:02d}}" for i in missing)
            issues.append(f"  - [缺少或未通过校验的板块] {{miss_txt}}")
    return "\\n".join(issues)


def _load_and_verify_bundle(bundle_path: Path) -> tuple[dict[str, tuple[bytes, str]], list[dict[str, Any]], dict[str, Any]]:
    if not bundle_path.is_file():
        raise ValueError(f"未找到增量包文件: {{bundle_path}}")

    raw_text = bundle_path.read_text(encoding="utf-8")
    try:
        doc = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ValueError(_diagnose_broken_json_lines(raw_text, exc)) from exc

    if doc.get("format") != EXPECTED_FORMAT or doc.get("version") != EXPECTED_VERSION:
        raise ValueError(f"不支持的增量包格式: format={{doc.get('format')}} version={{doc.get('version')}}")
    if doc.get("bundle_id") != BUNDLE_ID:
        raise ValueError(f"bundle_id 不匹配: {{doc.get('bundle_id')}} (期望 {{BUNDLE_ID}})")

    expected_total = doc.get("block_total")
    expected_manifest_sha = doc.get("bundle_manifest_sha256")
    removed_paths = list(doc.get("removed_paths") or [])
    blocks = doc.get("blocks")
    if not isinstance(expected_total, int) or expected_total < 1 or not isinstance(blocks, list):
        raise ValueError("增量包缺少有效的 block_total 或 blocks 数组")

    parsed_blocks: dict[int, dict[str, Any]] = {{}}
    errors: list[str] = []

    for pos, blk in enumerate(blocks, start=1):
        if not isinstance(blk, dict):
            errors.append(f"[格式错误] blocks[{{pos - 1}}] 不是对象")
            continue
        idx = blk.get("block_index")
        tot = blk.get("block_total")
        lbl = blk.get("block_label") or f"{{idx}}/{{tot}}"
        if not isinstance(idx, int) or tot != expected_total or idx < 1 or idx > expected_total:
            errors.append(f"[板块编号无效] block_index={{idx}}, block_total={{tot}} (期望总块数 {{expected_total}})")
            continue
        payload_sha = _sha256_text(_canonical_json({{
            "files": blk.get("files") or [],
            "file_chunks": blk.get("file_chunks") or [],
        }}))
        if payload_sha != blk.get("block_sha256"):
            errors.append(f"[板块哈希不匹配] BLOCK {{lbl}} 内容损坏或截断 — 请重新复制该板块")
            continue
        if idx in parsed_blocks:
            errors.append(f"[重复板块] BLOCK {{lbl}} 被粘贴了多次")
            continue
        parsed_blocks[idx] = blk

    if errors:
        raise ValueError("板块校验失败:\\n  - " + "\\n  - ".join(errors))

    missing = [i for i in range(1, expected_total + 1) if i not in parsed_blocks]
    if missing:
        miss_txt = ", ".join(f"BLOCK {{i:02d}}/{{expected_total:02d}}" for i in missing)
        raise ValueError(f"缺少板块 ({{len(missing)}}/{{expected_total}}): {{miss_txt}}")

    # Reconstruct all files in memory before touching target repo
    reconstructed: dict[str, tuple[bytes, str]] = {{}}
    chunk_groups: dict[str, dict[int, dict[str, Any]]] = {{}}
    chunk_meta: dict[str, dict[str, Any]] = {{}}

    for idx in range(1, expected_total + 1):
        blk = parsed_blocks[idx]
        lbl = blk.get("block_label") or f"{{idx:02d}}/{{expected_total:02d}}"
        for item in blk.get("files") or []:
            rel = str(_safe_rel(item["path"]))
            raw = _decode_bytes(item["encoding"], item["content"], item.get("compressed_sha256"))
            if len(raw) != item["size"] or _sha256_bytes(raw) != item["sha256"]:
                raise ValueError(f"[文件哈希失败] {{rel}} (位于 BLOCK {{lbl}}) — 请重新复制 BLOCK {{lbl}}")
            reconstructed[rel] = (raw, str(item.get("mode", "0644")))

        for ch in blk.get("file_chunks") or []:
            rel = str(_safe_rel(ch["path"]))
            c_idx = ch["chunk_index"]
            c_tot = ch["chunk_total"]
            if _sha256_text(ch["data"]) != ch["chunk_sha256"]:
                raise ValueError(
                    f"[切片哈希失败] {{rel}} chunk {{c_idx}}/{{c_tot}} (位于 BLOCK {{lbl}}) — 请重新复制 BLOCK {{lbl}}"
                )
            chunk_groups.setdefault(rel, {{}})[c_idx] = ch
            chunk_meta.setdefault(rel, {{
                "chunk_total": c_tot,
                "encoding": ch["encoding"],
                "file_sha256": ch["file_sha256"],
                "file_size": ch["file_size"],
                "compressed_sha256": ch.get("compressed_sha256"),
                "mode": str(ch.get("mode", "0644")),
            }})

    for rel, parts_map in sorted(chunk_groups.items()):
        meta = chunk_meta[rel]
        c_tot = meta["chunk_total"]
        missing_chunks = [i for i in range(1, c_tot + 1) if i not in parts_map]
        if missing_chunks:
            raise ValueError(f"[大文件缺片] {{rel}} 缺少 chunk {{missing_chunks}}")
        joined_b64 = "".join(parts_map[i]["data"] for i in range(1, c_tot + 1))
        raw = _decode_bytes(meta["encoding"], joined_b64, meta.get("compressed_sha256"))
        if len(raw) != meta["file_size"] or _sha256_bytes(raw) != meta["file_sha256"]:
            raise ValueError(f"[大文件重组哈希失败] {{rel}} 重组后 SHA-256 或大小不匹配")
        reconstructed[rel] = (raw, meta["mode"])

    manifest_summary = [
        {{
            "path": rel,
            "sha256": _sha256_bytes(raw),
            "size": len(raw),
            "mode": mode,
        }}
        for rel, (raw, mode) in sorted(reconstructed.items())
    ]
    got_manifest_sha = _sha256_text(_canonical_json({{
        "files": manifest_summary,
        "removed_paths": removed_paths,
    }}))
    if got_manifest_sha != expected_manifest_sha:
        raise ValueError("全局清单 SHA-256 校验失败，请检查所有板块是否完整")

    info = {{
        "blocks_verified": expected_total,
        "file_count": len(reconstructed),
        "manifest_sha256": got_manifest_sha,
    }}
    return reconstructed, removed_paths, info


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "repo",
        nargs="?",
        type=Path,
        help="ai_lib root already restored through {prev_hint} (omit when using --verify-only)",
    )
    parser.add_argument(
        "--bundle",
        type=Path,
        default=Path(__file__).with_name(f"{{BUNDLE_ID}}.json"),
        help="Path to single multi-block JSON file (default: sibling {{BUNDLE_ID}}.json)",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Only verify all blocks and reconstructed file hashes without writing to repo",
    )
    args = parser.parse_args()

    try:
        reconstructed, removed_paths, info = _load_and_verify_bundle(args.bundle.resolve())
        print(
            f"[OK] Verified {{info['blocks_verified']}} blocks in 1 JSON -> {{info['file_count']}} files "
            f"(manifest_sha256={{info['manifest_sha256'][:16]}}...)"
        )
        if args.verify_only:
            for rel, (raw, mode) in sorted(reconstructed.items()):
                print(f"  - {{rel}} ({{len(raw):,}} B, mode={{mode}}, sha256={{_sha256_bytes(raw)[:12]}}...)")
            return 0

        if args.repo is None:
            raise ValueError("请指定目标仓库父目录（包含 ai_lib_qor/ 的目录），或传入 --verify-only")

        root = args.repo.resolve()
        if not (root / "ai_lib_qor/pyproject.toml").is_file():
            raise ValueError(f"Expected an existing ai_lib checkout containing ai_lib_qor/pyproject.toml: {{root}}")

        obsolete_targets: list[Path] = []
        updates = set(reconstructed.keys())
        for entry in removed_paths:
            rel = _safe_rel(entry["path"])
            if str(rel) in updates:
                raise ValueError(f"Invalid obsolete path also in updates: {{rel}}")
            target = root / rel
            if target.resolve() != target:
                raise ValueError(f"Obsolete path uses symlink: {{target}}")
            if target.exists():
                known_hashes = entry["previous_sha256"]
                if not target.is_file() or _sha256_bytes(target.read_bytes()) not in known_hashes:
                    raise ValueError(f"Obsolete file differs from baseline: {{target}}")
                obsolete_targets.append(target)

        for rel, (raw, mode) in sorted(reconstructed.items()):
            target = (root / rel).resolve()
            if root not in target.parents:
                raise ValueError(f"Target escapes root: {{target}}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            try:
                os.chmod(target, int(mode, 8))
            except OSError:
                pass

        for target in obsolete_targets:
            target.unlink()

        print(f"Restored {{len(reconstructed)}} files into {{root}} (removed {{len(obsolete_targets)}} obsolete files).")
        return 0
    except (OSError, ValueError, KeyError) as exc:
        print(f"ERROR: {{exc}}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
'''


def pack_blocked_bundle(
    *,
    parent_root: Path,
    rel_paths: list[str],
    out_dir: Path,
    bundle_id: str,
    prev_bundle: Path | None,
    max_chars: int = DEFAULT_MAX_CHARS,
    codec: str = 'gzip',
    removed_paths: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if max_chars < 20_000:
        raise ValueError(f'max_chars too small: {max_chars}')

    removed = list(removed_paths or [])
    out_dir.mkdir(parents=True, exist_ok=True)
    # Clean up any legacy split part files if present
    for old in out_dir.glob(f'{bundle_id}.part*.json'):
        old.unlink()

    inc_base = None
    prev_hint = 'the previous bundle'
    if prev_bundle is not None and prev_bundle.is_file():
        inc_base = {
            'bundle': prev_bundle.name,
            'sha256': _sha256_bytes(prev_bundle.read_bytes()),
        }
        prev_hint = prev_bundle.name

    manifest_summary = []
    small_entries: list[dict[str, Any]] = []
    chunk_entries: list[dict[str, Any]] = []

    max_block_budget = max_chars - _BLOCK_OVERHEAD_RESERVE
    chunk_data_budget = max_block_budget - 1_500

    for rel in sorted(set(rel_paths)):
        full_rel = rel if rel.startswith('ai_lib_qor/') else f'ai_lib_qor/{rel}'
        fp = (parent_root / full_rel).resolve()
        if not fp.is_file():
            raise FileNotFoundError(f'Missing source file: {fp}')
        raw = fp.read_bytes()
        file_sha = _sha256_bytes(raw)
        mode = format(fp.stat().st_mode & 0o777, '04o')
        manifest_summary.append({
            'path': full_rel,
            'sha256': file_sha,
            'size': len(raw),
            'mode': mode,
        })

        plain_b64 = base64.b64encode(raw).decode('ascii')
        use_codec = codec if (len(plain_b64) > 30_000 or b'\x00' in raw) else 'none'
        enc_name, b64_str, comp_sha, comp_size = _encode_payload(raw, use_codec)

        whole_candidate: dict[str, Any] = {
            'path': full_rel,
            'encoding': enc_name,
            'sha256': file_sha,
            'size': len(raw),
            'mode': mode,
            'content': b64_str,
        }
        if use_codec != 'none':
            whole_candidate['compressed_sha256'] = comp_sha
            whole_candidate['compressed_size'] = comp_size

        if len(_canonical_json(whole_candidate)) <= max_block_budget:
            small_entries.append(whole_candidate)
        else:
            slices = [
                b64_str[i : i + chunk_data_budget]
                for i in range(0, len(b64_str), chunk_data_budget)
            ]
            total_chunks = len(slices)
            for c_idx, chunk_text in enumerate(slices, start=1):
                ch_obj: dict[str, Any] = {
                    'path': full_rel,
                    'encoding': enc_name,
                    'chunk_index': c_idx,
                    'chunk_total': total_chunks,
                    'chunk_sha256': _sha256_text(chunk_text),
                    'file_sha256': file_sha,
                    'file_size': len(raw),
                    'mode': mode,
                    'data': chunk_text,
                }
                if use_codec != 'none':
                    ch_obj['compressed_sha256'] = comp_sha
                    ch_obj['compressed_size'] = comp_size
                chunk_entries.append(ch_obj)

    manifest_summary.sort(key=lambda x: x['path'])
    bundle_manifest_sha = _sha256_text(_canonical_json({
        'files': manifest_summary,
        'removed_paths': removed,
    }))

    blocks_raw: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []
    cur_files: list[dict[str, Any]] = []
    cur_chunks: list[dict[str, Any]] = []

    def _cur_size(files_list: list[dict[str, Any]], chunks_list: list[dict[str, Any]]) -> int:
        return len(_canonical_json({'files': files_list, 'file_chunks': chunks_list}))

    for item in small_entries:
        if cur_files or cur_chunks:
            if _cur_size(cur_files + [item], cur_chunks) > max_block_budget:
                blocks_raw.append((cur_files, cur_chunks))
                cur_files, cur_chunks = [], []
        cur_files.append(item)

    for ch in chunk_entries:
        if cur_files or cur_chunks:
            if _cur_size(cur_files, cur_chunks + [ch]) > max_block_budget:
                blocks_raw.append((cur_files, cur_chunks))
                cur_files, cur_chunks = [], []
        cur_chunks.append(ch)

    if cur_files or cur_chunks:
        blocks_raw.append((cur_files, cur_chunks))

    block_total = len(blocks_raw)
    created_at = datetime.now(timezone.utc).isoformat()
    width = max(2, len(str(block_total)))

    # Build top-level header lines (exact valid JSON, each block on its own clearly marked line!)
    header_lines = [
        '{',
        f'"format":{json.dumps(BLOCKED_FORMAT)},',
        f'"version":{BLOCKED_VERSION},',
        f'"bundle_id":{json.dumps(bundle_id)},',
        f'"max_block_chars":{max_chars},',
        f'"block_total":{block_total},',
        f'"file_count":{len(manifest_summary)},',
        f'"created_at":{json.dumps(created_at)},',
        f'"bundle_manifest_sha256":{json.dumps(bundle_manifest_sha)},',
        f'"incremental_base":{json.dumps(inc_base, ensure_ascii=False, separators=(",", ":"))},',
        f'"removed_paths":{json.dumps(removed, ensure_ascii=False, separators=(",", ":"))},',
        '"blocks":[',
    ]

    block_lines: list[str] = []
    block_reports: list[dict[str, Any]] = []
    first_block_line_no = len(header_lines) + 1

    for b_idx, (b_files, b_chunks) in enumerate(blocks_raw, start=1):
        label = f'{b_idx:0{width}d}/{block_total:0{width}d}'
        b_sha = _sha256_text(_canonical_json({
            'files': b_files,
            'file_chunks': b_chunks,
        }))
        # Preserve key insertion order so __BLOCK_START__ is first and __BLOCK_END__ is last
        blk_obj = {
            '__BLOCK_START__': f'===== BLOCK {label} =====',
            'block_index': b_idx,
            'block_total': block_total,
            'block_label': label,
            'block_sha256': b_sha,
            'files': b_files,
            'file_chunks': b_chunks,
            '__BLOCK_END__': f'===== END {label} =====',
        }
        line = json.dumps(blk_obj, ensure_ascii=False, separators=(',', ':'))
        if b_idx < block_total:
            line += ','
        block_lines.append(line)

        lineno = first_block_line_no + (b_idx - 1)
        copy_start_line = 1 if b_idx == 1 else lineno
        copy_end_line = (first_block_line_no + block_total + 1) if b_idx == block_total else lineno
        # Measure exact copy-paste character count including header (for block 1) / footer (for last block)
        if b_idx == 1 and block_total == 1:
            copy_chars = len('\n'.join(header_lines + [line, ']', '}']) + '\n')
        elif b_idx == 1:
            copy_chars = len('\n'.join(header_lines + [line]) + '\n')
        elif b_idx == block_total:
            copy_chars = len('\n'.join([line, ']', '}']) + '\n')
        else:
            copy_chars = len(line) + 1

        if copy_chars > max_chars:
            raise RuntimeError(
                f'Block {label} copy-paste segment exceeded max_chars ({copy_chars} > {max_chars})'
            )

        block_reports.append({
            'block_label': label,
            'json_line': lineno,
            'copy_line_range': f'{copy_start_line}-{copy_end_line}' if copy_start_line != copy_end_line else f'{lineno}',
            'copy_chars': copy_chars,
            'block_sha256': b_sha,
            'whole_files': [f['path'] for f in b_files],
            'chunks': [f"{c['path']}#{c['chunk_index']}/{c['chunk_total']}" for c in b_chunks],
        })

    full_json_text = '\n'.join(header_lines + block_lines + [']', '}']) + '\n'
    # Sanity-check whole file parses as valid JSON!
    json.loads(full_json_text)

    bundle_path = out_dir / f'{bundle_id}.json'
    bundle_path.write_text(full_json_text, encoding='utf-8')
    bundle_sha = _sha256_bytes(bundle_path.read_bytes())

    restore_path = out_dir / f'restore_{bundle_id}.py'
    restore_text = _render_restore_script(bundle_id, prev_hint, max_chars)
    restore_path.write_text(restore_text, encoding='utf-8')
    restore_path.chmod(0o755)

    return {
        'bundle_id': bundle_id,
        'bundle_file': str(bundle_path),
        'bundle_sha256': bundle_sha,
        'bundle_total_chars': len(full_json_text),
        'bundle_total_lines': full_json_text.count('\n'),
        'max_block_chars': max_chars,
        'codec': codec,
        'block_total': block_total,
        'file_count': len(manifest_summary),
        'bundle_manifest_sha256': bundle_manifest_sha,
        'restore_script': str(restore_path),
        'restore_script_chars': len(restore_text),
        'blocks': block_reports,
    }


def main() -> int:
    ap = argparse.ArgumentParser(
        description='Pack incremental updates into ONE single JSON file segmented into <=220K-char blocks.'
    )
    ap.add_argument('--parent-root', type=Path, required=True, help='Parent dir containing ai_lib_qor/')
    ap.add_argument('--out-dir', type=Path, required=True, help='Output bundle directory')
    ap.add_argument('--bundle-id', required=True, help='Bundle identifier')
    ap.add_argument('--prev-bundle', type=Path, default=None, help='Previous incremental bundle path (optional)')
    ap.add_argument('--max-chars', type=int, default=DEFAULT_MAX_CHARS, help='Max characters per copy block (default: 220000)')
    ap.add_argument('--codec', choices=('gzip', 'lzma', 'none'), default='gzip', help='Compression codec for large/binary files')
    ap.add_argument('files', nargs='+', help='Relative paths under ai_lib_qor/ to include')
    args = ap.parse_args()

    summary = pack_blocked_bundle(
        parent_root=args.parent_root.resolve(),
        rel_paths=args.files,
        out_dir=args.out_dir.resolve(),
        bundle_id=args.bundle_id,
        prev_bundle=args.prev_bundle.resolve() if args.prev_bundle else None,
        max_chars=args.max_chars,
        codec=args.codec,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
