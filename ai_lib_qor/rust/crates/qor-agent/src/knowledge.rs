//! Dual-Source Knowledge Base Engine (`ip_rag.db` + `projection.sqlite` + `work/knowledge/`).
//!
//! Architecture invariants:
//! - Structured facts (versions, files, PVT corners, check verdicts, Formal alignment) come from
//!   `work/.catalog/projection.sqlite` and saved `work/libraries/` business JSONs.
//! - Document knowledge (Vendor Release Notes, User Guides, Datasheets, READMEs, TXT/MD/PDF,
//!   and team-uploaded internal specs in `work/knowledge/`) is indexed into the rebuildable
//!   SQLite database `work/.catalog/ip_rag.db`.
//! - **Cross-Check Principle (`lib-qa`)**: Structured facts and document evidence validate each
//!   other and NEVER substitute for each other. Every answer explicitly states provenance,
//!   applicable revision, check scope, and missing evidence.

use crate::error::{AgentError, Result};
use crate::tools::{discover_work_libraries, latest_check_report_path, tool_library_status};
use chrono::Utc;
use qor_application::{catalog_db_path, load_deliveries};
use qor_sources::layout::library_folder;
use qor_versions::{is_symlink, read_json_readonly};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::Row;
use sqlx::sqlite::{SqliteConnectOptions, SqliteJournalMode, SqlitePool, SqlitePoolOptions};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::str::FromStr;
use std::time::Duration;

pub const IP_RAG_SCHEMA_VERSION: &str = "ip_rag.v1";

fn sha256_bytes_hex(bytes: &[u8]) -> String {
    let digest = Sha256::digest(bytes);
    let mut out = String::with_capacity(64);
    for b in digest {
        use std::fmt::Write;
        let _ = write!(&mut out, "{b:02x}");
    }
    out
}

pub fn knowledge_db_path(work_root: &Path) -> PathBuf {
    work_root.join(".catalog").join("ip_rag.db")
}

pub fn knowledge_docs_dir(work_root: &Path) -> PathBuf {
    work_root.join("knowledge")
}

fn run_kb_async<F, T>(fut: F) -> Result<T>
where
    F: std::future::Future<Output = Result<T>>,
{
    let rt = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .map_err(|e| AgentError::InvalidArgument(format!("tokio runtime error: {e}")))?;
    rt.block_on(fut)
}

async fn open_rag_pool(db_path: &Path) -> Result<SqlitePool> {
    if let Some(parent) = db_path.parent() {
        fs::create_dir_all(parent)?;
    }
    let url = format!("sqlite://{}", db_path.display());
    let opts = SqliteConnectOptions::from_str(&url)
        .map_err(|e| AgentError::InvalidArgument(e.to_string()))?
        .create_if_missing(true)
        .journal_mode(SqliteJournalMode::Wal)
        .busy_timeout(Duration::from_secs(5));
    let pool = SqlitePoolOptions::new()
        .max_connections(2)
        .connect_with(opts)
        .await
        .map_err(|e| AgentError::InvalidArgument(format!("open ip_rag.db failed: {e}")))?;
    ensure_rag_schema(&pool).await?;
    Ok(pool)
}

async fn ensure_rag_schema(pool: &SqlitePool) -> Result<()> {
    let stmts = [
        "CREATE TABLE IF NOT EXISTS kb_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
        "CREATE TABLE IF NOT EXISTS kb_documents (
            doc_id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            category TEXT NOT NULL,
            source_kind TEXT NOT NULL,
            vendor TEXT NOT NULL DEFAULT '',
            library TEXT NOT NULL DEFAULT '',
            delivery_version TEXT NOT NULL DEFAULT '',
            rel_path TEXT NOT NULL,
            abs_path TEXT NOT NULL,
            file_ext TEXT NOT NULL DEFAULT '',
            size_bytes INTEGER NOT NULL DEFAULT 0,
            chunk_count INTEGER NOT NULL DEFAULT 0,
            content_sha256 TEXT NOT NULL DEFAULT '',
            extract_status TEXT NOT NULL DEFAULT 'INDEXED',
            indexed_at TEXT NOT NULL
        )",
        "CREATE TABLE IF NOT EXISTS kb_chunks (
            chunk_id TEXT PRIMARY KEY,
            doc_id TEXT NOT NULL,
            chunk_index INTEGER NOT NULL,
            heading TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL,
            FOREIGN KEY(doc_id) REFERENCES kb_documents(doc_id) ON DELETE CASCADE
        )",
        "CREATE INDEX IF NOT EXISTS idx_kb_docs_scope ON kb_documents(vendor, library, category)",
        "CREATE INDEX IF NOT EXISTS idx_kb_chunks_doc ON kb_chunks(doc_id, chunk_index)",
    ];
    for sql in stmts {
        sqlx::query(sql)
            .execute(pool)
            .await
            .map_err(|e| AgentError::InvalidArgument(format!("ip_rag.db DDL failed: {e}")))?;
    }
    Ok(())
}

fn classify_doc_category(path: &str, source_kind: &str) -> &'static str {
    let low = path.to_ascii_lowercase();
    if low.contains("release") || low.contains("changelog") || low.contains("change_log") || low.contains("relnote") {
        "release_note"
    } else if low.contains("user") || low.contains("guide") || low.contains("manual") || low.contains("ug_") {
        "user_guide"
    } else if low.contains("datasheet") || low.contains("databook") || low.contains("spec") {
        "datasheet"
    } else if low.contains("errata") || low.contains("known_issue") || low.contains("limitation") {
        "errata"
    } else if low.contains("readme") {
        "readme"
    } else if source_kind == "team_kb" {
        "internal_kb"
    } else {
        "ip_doc"
    }
}

fn is_candidate_doc_file(view: &str, rel_path: &str) -> bool {
    if view.eq_ignore_ascii_case("DOC") {
        return true;
    }
    let low = rel_path.to_ascii_lowercase();
    let ext_match = low.ends_with(".md")
        || low.ends_with(".txt")
        || low.ends_with(".rst")
        || low.ends_with(".pdf")
        || low.ends_with(".html")
        || low.ends_with(".htm")
        || low.ends_with(".doc")
        || low.ends_with(".docx");
    let name_match = low.contains("readme")
        || low.contains("release")
        || low.contains("guide")
        || low.contains("manual")
        || low.contains("datasheet")
        || low.contains("errata")
        || low.contains("changelog");
    ext_match || name_match
}

fn is_plain_text_doc(path: &Path) -> bool {
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    matches!(
        ext.as_str(),
        "md" | "txt" | "rst" | "json" | "yaml" | "yml" | "csv" | "tsv" | "html" | "htm" | "log" | ""
    )
}

fn chunk_text(text: &str, max_chars: usize, overlap: usize) -> Vec<(String, String)> {
    let cleaned = text.trim();
    if cleaned.is_empty() {
        return Vec::new();
    }
    let chars: Vec<char> = cleaned.chars().collect();
    if chars.len() <= max_chars {
        let heading = cleaned
            .lines()
            .find(|l| !l.trim().is_empty())
            .unwrap_or("")
            .trim()
            .chars()
            .take(80)
            .collect();
        return vec![(heading, cleaned.to_string())];
    }
    let mut chunks = Vec::new();
    let step = max_chars.saturating_sub(overlap).max(200);
    let mut start = 0usize;
    while start < chars.len() {
        let end = (start + max_chars).min(chars.len());
        let slice: String = chars[start..end].iter().collect();
        let heading = slice
            .lines()
            .find(|l| !l.trim().is_empty())
            .unwrap_or("")
            .trim()
            .chars()
            .take(80)
            .collect();
        chunks.push((heading, slice));
        if end >= chars.len() {
            break;
        }
        start += step;
    }
    chunks
}

struct DiscoveredDoc {
    doc_id: String,
    title: String,
    category: String,
    source_kind: String,
    vendor: String,
    library: String,
    delivery_version: String,
    rel_path: String,
    abs_path: PathBuf,
    file_ext: String,
    size_bytes: i64,
    content_sha256: String,
    extract_status: String,
    chunks: Vec<(String, String)>,
}

fn collect_documents_from_work(work_root: &Path) -> Vec<DiscoveredDoc> {
    let mut docs = Vec::new();
    let mut seen_ids = BTreeSet::new();

    // 1. Scan archived delivery JSONs (ZERO live RAW directory crawl; only reads archived delivery manifests & doc files)
    for (vendor, library, _) in discover_work_libraries(work_root).unwrap_or_default() {
        let Ok(folder) = library_folder(work_root, &vendor, &library) else {
            continue;
        };
        let deliveries = load_deliveries(&folder, &vendor, &library).unwrap_or_default();
        for (ver, dval) in deliveries.iter().rev() {
            let root = dval.get("root").and_then(Value::as_str).unwrap_or("");
            if let Some(vs) = dval.get("views").and_then(Value::as_object) {
                for (vw, arr) in vs {
                    for rel in arr.as_array().into_iter().flatten().filter_map(Value::as_str) {
                        if !is_candidate_doc_file(vw, rel) {
                            continue;
                        }
                        let doc_id = format!(
                            "del_{}",
                            &sha256_bytes_hex(
                                format!("{vendor}/{library}/{ver}/{rel}").as_bytes()
                            )[..16]
                        );
                        if !seen_ids.insert(doc_id.clone()) {
                            continue;
                        }
                        let abs = PathBuf::from(root).join(rel);
                        let title = Path::new(rel)
                            .file_name()
                            .map(|n| n.to_string_lossy().to_string())
                            .unwrap_or_else(|| rel.to_string());
                        let ext = Path::new(rel)
                            .extension()
                            .and_then(|e| e.to_str())
                            .unwrap_or("")
                            .to_ascii_lowercase();
                        let category = classify_doc_category(rel, "delivery_doc").to_string();

                        let (size_bytes, content_sha256, extract_status, chunks) =
                            if abs.is_file() && !is_symlink(&abs) {
                                let sz = fs::metadata(&abs).map(|m| m.len() as i64).unwrap_or(0);
                                if is_plain_text_doc(&abs) && sz <= 2 * 1024 * 1024 {
                                    match fs::read(&abs) {
                                        Ok(bytes) => {
                                            let sha = sha256_bytes_hex(&bytes);
                                            let text = String::from_utf8_lossy(&bytes).into_owned();
                                            let cks = chunk_text(&text, 1200, 120);
                                            (sz, sha, "INDEXED_TEXT".to_string(), cks)
                                        }
                                        Err(_) => (sz, String::new(), "UNREADABLE".to_string(), Vec::new()),
                                    }
                                } else {
                                    // PDF / Office / binary doc: index filename + metadata chunk so keyword lookup still surfaces it
                                    let meta_chunk = format!(
                                        "文档文件：{title}\n分类：{category}\n所属库：{vendor}/{library}（交付版本 {ver}）\n路径：{rel}\n说明：二进制/PDF 文档已登记元信息，全文抽取需配置离线 PDF 文本提取器。"
                                    );
                                    (
                                        sz,
                                        String::new(),
                                        "METADATA_ONLY".to_string(),
                                        vec![(title.clone(), meta_chunk)],
                                    )
                                }
                            } else {
                                let meta_chunk = format!(
                                    "归档文档清单记录：{title}\n所属库：{vendor}/{library}（交付版本 {ver}）\n路径：{rel}"
                                );
                                (
                                    0,
                                    String::new(),
                                    "ARCHIVE_REF_ONLY".to_string(),
                                    vec![(title.clone(), meta_chunk)],
                                )
                            };

                        docs.push(DiscoveredDoc {
                            doc_id,
                            title,
                            category,
                            source_kind: "delivery_doc".to_string(),
                            vendor: vendor.clone(),
                            library: library.clone(),
                            delivery_version: ver.clone(),
                            rel_path: rel.to_string(),
                            abs_path: abs,
                            file_ext: ext,
                            size_bytes,
                            content_sha256,
                            extract_status,
                            chunks,
                        });
                    }
                }
            }
        }
    }

    // 2. Scan team knowledge documents under `work/knowledge/` (User Guides, internal specs, FAQs)
    let kb_dir = knowledge_docs_dir(work_root);
    if kb_dir.is_dir() {
        let mut stack = vec![kb_dir.clone()];
        while let Some(dir) = stack.pop() {
            if let Ok(rd) = fs::read_dir(&dir) {
                for ent in rd.flatten() {
                    let p = ent.path();
                    if is_symlink(&p) {
                        continue;
                    }
                    if p.is_dir() {
                        stack.push(p);
                        continue;
                    }
                    let fname = p
                        .file_name()
                        .and_then(|n| n.to_str())
                        .unwrap_or("")
                        .to_string();
                    if fname.ends_with(".meta.json") || fname.starts_with('.') {
                        continue;
                    }
                    let rel = p
                        .strip_prefix(&kb_dir)
                        .unwrap_or(&p)
                        .to_string_lossy()
                        .replace('\\', "/");
                    let doc_id = format!(
                        "kb_{}",
                        &sha256_bytes_hex(format!("team_kb/{rel}").as_bytes())[..16]
                    );
                    if !seen_ids.insert(doc_id.clone()) {
                        continue;
                    }
                    // Optional sidecar `<file>.meta.json`
                    let meta_path = PathBuf::from(format!("{}.meta.json", p.display()));
                    let meta = if meta_path.is_file() {
                        read_json_readonly(&meta_path, None).ok().map(|v| (*v).clone())
                    } else {
                        None
                    };
                    let title = meta
                        .as_ref()
                        .and_then(|m| m.get("title").and_then(Value::as_str))
                        .filter(|s| !s.trim().is_empty())
                        .map(ToString::to_string)
                        .unwrap_or_else(|| fname.clone());
                    let category = meta
                        .as_ref()
                        .and_then(|m| m.get("category").and_then(Value::as_str))
                        .filter(|s| !s.trim().is_empty())
                        .map(ToString::to_string)
                        .unwrap_or_else(|| classify_doc_category(&rel, "team_kb").to_string());
                    let vendor = meta
                        .as_ref()
                        .and_then(|m| m.get("vendor").and_then(Value::as_str))
                        .unwrap_or("")
                        .to_string();
                    let library = meta
                        .as_ref()
                        .and_then(|m| m.get("library").and_then(Value::as_str))
                        .unwrap_or("")
                        .to_string();
                    let ext = p
                        .extension()
                        .and_then(|e| e.to_str())
                        .unwrap_or("")
                        .to_ascii_lowercase();
                    let sz = fs::metadata(&p).map(|m| m.len() as i64).unwrap_or(0);
                    let (sha, status, chunks) = if is_plain_text_doc(&p) && sz <= 4 * 1024 * 1024 {
                        match fs::read(&p) {
                            Ok(bytes) => {
                                let sha = sha256_bytes_hex(&bytes);
                                let text = String::from_utf8_lossy(&bytes).into_owned();
                                (sha, "INDEXED_TEXT".to_string(), chunk_text(&text, 1200, 120))
                            }
                            Err(_) => (String::new(), "UNREADABLE".to_string(), Vec::new()),
                        }
                    } else {
                        let meta_chunk = format!("团队知识文档：{title} ({rel}) · 分类：{category}");
                        (String::new(), "METADATA_ONLY".to_string(), vec![(title.clone(), meta_chunk)])
                    };
                    docs.push(DiscoveredDoc {
                        doc_id,
                        title,
                        category,
                        source_kind: "team_kb".to_string(),
                        vendor,
                        library,
                        delivery_version: "team_kb".to_string(),
                        rel_path: format!("knowledge/{rel}"),
                        abs_path: p,
                        file_ext: ext,
                        size_bytes: sz,
                        content_sha256: sha,
                        extract_status: status,
                        chunks,
                    });
                }
            }
        }
    }

    docs
}

/// Rebuild the derived document knowledge base (`work/.catalog/ip_rag.db`) from archived delivery
/// docs and team knowledge files in `work/knowledge/`.
pub fn rebuild_knowledge_index(work_root: &Path) -> Result<Value> {
    let db_path = knowledge_db_path(work_root);
    let docs = collect_documents_from_work(work_root);
    let now = Utc::now().format("%Y-%m-%dT%H:%M:%SZ").to_string();

    run_kb_async(async move {
        let pool = open_rag_pool(&db_path).await?;
        let mut tx = pool
            .begin()
            .await
            .map_err(|e| AgentError::InvalidArgument(e.to_string()))?;
        sqlx::query("DELETE FROM kb_chunks")
            .execute(&mut *tx)
            .await
            .map_err(|e| AgentError::InvalidArgument(e.to_string()))?;
        sqlx::query("DELETE FROM kb_documents")
            .execute(&mut *tx)
            .await
            .map_err(|e| AgentError::InvalidArgument(e.to_string()))?;

        let mut total_chunks = 0usize;
        let mut by_category: BTreeMap<String, usize> = BTreeMap::new();
        for d in &docs {
            *by_category.entry(d.category.clone()).or_insert(0) += 1;
            sqlx::query(
                "INSERT INTO kb_documents
                (doc_id, title, category, source_kind, vendor, library, delivery_version, rel_path, abs_path, file_ext, size_bytes, chunk_count, content_sha256, extract_status, indexed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            )
            .bind(&d.doc_id)
            .bind(&d.title)
            .bind(&d.category)
            .bind(&d.source_kind)
            .bind(&d.vendor)
            .bind(&d.library)
            .bind(&d.delivery_version)
            .bind(&d.rel_path)
            .bind(d.abs_path.to_string_lossy().to_string())
            .bind(&d.file_ext)
            .bind(d.size_bytes)
            .bind(d.chunks.len() as i64)
            .bind(&d.content_sha256)
            .bind(&d.extract_status)
            .bind(&now)
            .execute(&mut *tx)
            .await
            .map_err(|e| AgentError::InvalidArgument(e.to_string()))?;

            for (idx, (heading, content)) in d.chunks.iter().enumerate() {
                total_chunks += 1;
                let cid = format!("{}_{idx:04}", d.doc_id);
                sqlx::query(
                    "INSERT INTO kb_chunks (chunk_id, doc_id, chunk_index, heading, content)
                    VALUES (?, ?, ?, ?, ?)",
                )
                .bind(&cid)
                .bind(&d.doc_id)
                .bind(idx as i64)
                .bind(heading)
                .bind(content)
                .execute(&mut *tx)
                .await
                .map_err(|e| AgentError::InvalidArgument(e.to_string()))?;
            }
        }
        sqlx::query("INSERT OR REPLACE INTO kb_meta (key, value) VALUES ('schema_version', ?)")
            .bind(IP_RAG_SCHEMA_VERSION)
            .execute(&mut *tx)
            .await
            .map_err(|e| AgentError::InvalidArgument(e.to_string()))?;
        sqlx::query("INSERT OR REPLACE INTO kb_meta (key, value) VALUES ('indexed_at', ?)")
            .bind(&now)
            .execute(&mut *tx)
            .await
            .map_err(|e| AgentError::InvalidArgument(e.to_string()))?;

        tx.commit()
            .await
            .map_err(|e| AgentError::InvalidArgument(e.to_string()))?;
        Ok(json!({
            "ok": true,
            "db_path": db_path.to_string_lossy(),
            "schema_version": IP_RAG_SCHEMA_VERSION,
            "indexed_at": now,
            "documents_indexed": docs.len(),
            "chunks_indexed": total_chunks,
            "by_category": by_category,
        }))
    })
}

/// Ingest a team User Guide, Release Note, Internal Spec, or FAQ document into `work/knowledge/`
/// and immediately refresh `work/.catalog/ip_rag.db`.
pub fn ingest_knowledge_doc(
    work_root: &Path,
    title: &str,
    category: &str,
    vendor: Option<&str>,
    library: Option<&str>,
    filename: Option<&str>,
    content: &str,
) -> Result<Value> {
    if title.trim().is_empty() || content.trim().is_empty() {
        return Err(AgentError::InvalidArgument(
            "文档标题与内容均不能为空".to_string(),
        ));
    }
    let kb_dir = knowledge_docs_dir(work_root);
    fs::create_dir_all(&kb_dir)?;
    let safe_base: String = filename
        .filter(|s| !s.trim().is_empty())
        .unwrap_or(title)
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '_' || c == '-' || c == '.' {
                c
            } else {
                '_'
            }
        })
        .collect();
    let final_name = if safe_base.contains('.') {
        safe_base
    } else {
        format!("{safe_base}.md")
    };
    let doc_path = kb_dir.join(&final_name);
    fs::write(&doc_path, content.as_bytes())?;
    let meta_path = PathBuf::from(format!("{}.meta.json", doc_path.display()));
    let meta = json!({
        "title": title.trim(),
        "category": if category.trim().is_empty() { "user_guide" } else { category.trim() },
        "vendor": vendor.unwrap_or("").trim(),
        "library": library.unwrap_or("").trim(),
        "created_at": Utc::now().format("%Y-%m-%dT%H:%M:%SZ").to_string(),
    });
    fs::write(&meta_path, serde_json::to_vec_pretty(&meta)?)?;
    let idx = rebuild_knowledge_index(work_root)?;
    Ok(json!({
        "ok": true,
        "file": format!("knowledge/{final_name}"),
        "title": title.trim(),
        "category": meta["category"],
        "index": idx,
    }))
}

/// Inspect health & statistics of BOTH databases:
/// 1) Structured Facts DB (`work/.catalog/projection.sqlite`)
/// 2) Document RAG DB (`work/.catalog/ip_rag.db`)
pub fn knowledge_status(work_root: &Path) -> Result<Value> {
    let proj_path = catalog_db_path(work_root);
    let rag_path = knowledge_db_path(work_root);
    let kb_dir = knowledge_docs_dir(work_root);
    let proj_exists = proj_path.is_file();
    let rag_exists = rag_path.is_file();
    let proj_size = fs::metadata(&proj_path).map(|m| m.len()).unwrap_or(0);
    let rag_size = fs::metadata(&rag_path).map(|m| m.len()).unwrap_or(0);
    let libs_count = discover_work_libraries(work_root).unwrap_or_default().len();

    run_kb_async(async move {
        let mut proj_tables = json!({"libraries": libs_count, "revisions": 0, "checks": 0, "deliveries": 0});
        if proj_exists {
            let url = format!("sqlite://{}", proj_path.display());
            if let Ok(opts) = SqliteConnectOptions::from_str(&url) {
                if let Ok(pool) = SqlitePoolOptions::new().max_connections(1).connect_with(opts).await {
                    let count_tbl = |tbl: &str| {
                        let pool = pool.clone();
                        let sql = format!("SELECT COUNT(*) FROM {tbl}");
                        async move {
                            sqlx::query_scalar::<_, i64>(&sql)
                                .fetch_one(&pool)
                                .await
                                .unwrap_or(0)
                        }
                    };
                    let l = count_tbl("libraries").await;
                    let r = count_tbl("revisions").await;
                    let c = count_tbl("checks").await;
                    let d = count_tbl("deliveries").await;
                    proj_tables = json!({"libraries": l, "revisions": r, "checks": c, "deliveries": d});
                }
            }
        }

        let mut rag_docs = 0i64;
        let mut rag_chunks = 0i64;
        let mut indexed_at = String::new();
        let mut by_category: BTreeMap<String, i64> = BTreeMap::new();
        if rag_exists {
            if let Ok(pool) = open_rag_pool(&rag_path).await {
                rag_docs = sqlx::query_scalar::<_, i64>("SELECT COUNT(*) FROM kb_documents")
                    .fetch_one(&pool)
                    .await
                    .unwrap_or(0);
                rag_chunks = sqlx::query_scalar::<_, i64>("SELECT COUNT(*) FROM kb_chunks")
                    .fetch_one(&pool)
                    .await
                    .unwrap_or(0);
                indexed_at = sqlx::query_scalar::<_, String>(
                    "SELECT value FROM kb_meta WHERE key = 'indexed_at'",
                )
                .fetch_optional(&pool)
                .await
                .ok()
                .flatten()
                .unwrap_or_default();
                if let Ok(rows) = sqlx::query(
                    "SELECT category, COUNT(*) as cnt FROM kb_documents GROUP BY category",
                )
                .fetch_all(&pool)
                .await
                {
                    for row in rows {
                        let cat: String = row.try_get("category").unwrap_or_default();
                        let cnt: i64 = row.try_get("cnt").unwrap_or(0);
                        by_category.insert(cat, cnt);
                    }
                }
            }
        }

        Ok(json!({
            "ok": true,
            "structured_db": {
                "name": "projection.sqlite",
                "path": proj_path.to_string_lossy(),
                "exists": proj_exists,
                "size_bytes": proj_size,
                "counts": proj_tables,
                "role": "结构化事实库（版本、有效成员、PVT/RC Corner、规则结论、Formal 对齐）",
            },
            "document_db": {
                "name": "ip_rag.db",
                "path": rag_path.to_string_lossy(),
                "exists": rag_exists,
                "size_bytes": rag_size,
                "schema_version": IP_RAG_SCHEMA_VERSION,
                "documents": rag_docs,
                "chunks": rag_chunks,
                "indexed_at": indexed_at,
                "by_category": by_category,
                "team_knowledge_dir": kb_dir.to_string_lossy(),
                "role": "交付文档与团队知识库（Release Note、User Guide、Datasheet、README、内部规范）",
            }
        }))
    })
}

/// List indexed documents from `ip_rag.db` (automatically builds index on first run if missing).
pub fn list_knowledge_docs(
    work_root: &Path,
    vendor: Option<&str>,
    library: Option<&str>,
    category: Option<&str>,
    q: Option<&str>,
    limit: usize,
) -> Result<Value> {
    let db_path = knowledge_db_path(work_root);
    if !db_path.is_file() {
        let _ = rebuild_knowledge_index(work_root);
    }
    let v_f = vendor.unwrap_or("").trim().to_ascii_lowercase();
    let l_f = library.unwrap_or("").trim().to_ascii_lowercase();
    let c_f = category.unwrap_or("").trim().to_ascii_lowercase();
    let q_f = q.unwrap_or("").trim().to_ascii_lowercase();
    let cap = limit.clamp(1, 500);

    run_kb_async(async move {
        let pool = open_rag_pool(&db_path).await?;
        let rows = sqlx::query(
            "SELECT doc_id, title, category, source_kind, vendor, library, delivery_version, rel_path, file_ext, size_bytes, chunk_count, extract_status, indexed_at
             FROM kb_documents ORDER BY source_kind DESC, indexed_at DESC, vendor, library, title",
        )
        .fetch_all(&pool)
        .await
        .map_err(|e| AgentError::InvalidArgument(e.to_string()))?;

        let mut items = Vec::new();
        for r in rows {
            let v: String = r.try_get("vendor").unwrap_or_default();
            let l: String = r.try_get("library").unwrap_or_default();
            let cat: String = r.try_get("category").unwrap_or_default();
            let title: String = r.try_get("title").unwrap_or_default();
            let rel: String = r.try_get("rel_path").unwrap_or_default();
            if !v_f.is_empty() && v.to_ascii_lowercase() != v_f {
                continue;
            }
            if !l_f.is_empty() && l.to_ascii_lowercase() != l_f {
                continue;
            }
            if !c_f.is_empty() && cat.to_ascii_lowercase() != c_f {
                continue;
            }
            if !q_f.is_empty()
                && !title.to_ascii_lowercase().contains(&q_f)
                && !rel.to_ascii_lowercase().contains(&q_f)
                && !v.to_ascii_lowercase().contains(&q_f)
                && !l.to_ascii_lowercase().contains(&q_f)
            {
                continue;
            }
            items.push(json!({
                "doc_id": r.try_get::<String, _>("doc_id").unwrap_or_default(),
                "title": title,
                "category": cat,
                "source_kind": r.try_get::<String, _>("source_kind").unwrap_or_default(),
                "vendor": v,
                "library": l,
                "delivery_version": r.try_get::<String, _>("delivery_version").unwrap_or_default(),
                "rel_path": rel,
                "file_ext": r.try_get::<String, _>("file_ext").unwrap_or_default(),
                "size_bytes": r.try_get::<i64, _>("size_bytes").unwrap_or(0),
                "chunk_count": r.try_get::<i64, _>("chunk_count").unwrap_or(0),
                "extract_status": r.try_get::<String, _>("extract_status").unwrap_or_default(),
                "indexed_at": r.try_get::<String, _>("indexed_at").unwrap_or_default(),
            }));
            if items.len() >= cap {
                break;
            }
        }
        Ok(json!({
            "ok": true,
            "total": items.len(),
            "items": items,
        }))
    })
}

/// Full-text keyword search over `ip_rag.db` document chunks with source provenance.
pub fn search_knowledge_docs(
    work_root: &Path,
    query: &str,
    vendor: Option<&str>,
    library: Option<&str>,
    category: Option<&str>,
    limit: usize,
) -> Result<Value> {
    let db_path = knowledge_db_path(work_root);
    if !db_path.is_file() {
        let _ = rebuild_knowledge_index(work_root);
    }
    let q_clean = query.trim().to_string();
    let tokens: Vec<String> = q_clean
        .to_lowercase()
        .split(|c: char| c.is_whitespace() || matches!(c, '，' | '。' | '？' | '?' | ',' | ';' | '：' | ':'))
        .filter(|t| t.chars().count() >= 2)
        .map(ToString::to_string)
        .collect();
    let v_f = vendor.unwrap_or("").trim().to_ascii_lowercase();
    let l_f = library.unwrap_or("").trim().to_ascii_lowercase();
    let c_f = category.unwrap_or("").trim().to_ascii_lowercase();
    let cap = limit.clamp(1, 50);

    run_kb_async(async move {
        let pool = open_rag_pool(&db_path).await?;
        let rows = sqlx::query(
            "SELECT c.chunk_id, c.chunk_index, c.heading, c.content,
                    d.doc_id, d.title, d.category, d.source_kind, d.vendor, d.library, d.delivery_version, d.rel_path, d.extract_status
             FROM kb_chunks c
             JOIN kb_documents d ON d.doc_id = c.doc_id",
        )
        .fetch_all(&pool)
        .await
        .map_err(|e| AgentError::InvalidArgument(e.to_string()))?;

        let mut scored: Vec<(usize, Value)> = Vec::new();
        for r in rows {
            let v: String = r.try_get("vendor").unwrap_or_default();
            let l: String = r.try_get("library").unwrap_or_default();
            let cat: String = r.try_get("category").unwrap_or_default();
            if !v_f.is_empty() && !v.is_empty() && v.to_ascii_lowercase() != v_f {
                continue;
            }
            if !l_f.is_empty() && !l.is_empty() && l.to_ascii_lowercase() != l_f {
                continue;
            }
            if !c_f.is_empty() && cat.to_ascii_lowercase() != c_f {
                continue;
            }
            let title: String = r.try_get("title").unwrap_or_default();
            let rel: String = r.try_get("rel_path").unwrap_or_default();
            let content: String = r.try_get("content").unwrap_or_default();
            let hay = format!("{} {} {}", title, rel, content).to_lowercase();

            let mut score = 0usize;
            if !q_clean.is_empty() && hay.contains(&q_clean.to_lowercase()) {
                score += 10;
            }
            for tk in &tokens {
                if hay.contains(tk) {
                    score += 3;
                }
            }
            // If exact library matched, give small relevance boost
            if !l_f.is_empty() && l.to_ascii_lowercase() == l_f {
                score += 1;
            }
            if score == 0 && !tokens.is_empty() {
                continue;
            }
            let snippet: String = content.chars().take(360).collect();
            scored.push((
                score,
                json!({
                    "score": score,
                    "chunk_id": r.try_get::<String, _>("chunk_id").unwrap_or_default(),
                    "doc_id": r.try_get::<String, _>("doc_id").unwrap_or_default(),
                    "title": title,
                    "category": cat,
                    "source_kind": r.try_get::<String, _>("source_kind").unwrap_or_default(),
                    "vendor": v,
                    "library": l,
                    "delivery_version": r.try_get::<String, _>("delivery_version").unwrap_or_default(),
                    "rel_path": rel,
                    "extract_status": r.try_get::<String, _>("extract_status").unwrap_or_default(),
                    "heading": r.try_get::<String, _>("heading").unwrap_or_default(),
                    "snippet": snippet,
                }),
            ));
        }
        scored.sort_by(|a, b| b.0.cmp(&a.0));
        let hits: Vec<Value> = scored.into_iter().take(cap).map(|(_, v)| v).collect();
        Ok(json!({
            "ok": true,
            "query": q_clean,
            "source_db": "ip_rag.db",
            "hit_count": hits.len(),
            "hits": hits,
        }))
    })
}

/// Dual-Source `lib-qa` Orchestration:
/// Combines Source 1 (Structured Facts from `projection.sqlite` + saved `work/` artifacts)
/// with Source 2 (Document Evidence from `ip_rag.db`), explicitly cross-checking both without
/// ever substituting one for the other, and outputting `GO / CONDITIONAL / HOLD` advisory verdict.
pub fn dual_source_lib_qa(
    work_root: &Path,
    vendor: &str,
    library: &str,
    business_ip: Option<&str>,
    query: &str,
) -> Result<Value> {
    // Source 1: Structured facts
    let lib_status = tool_library_status(work_root, vendor, library).unwrap_or_else(|e| {
        json!({"error": e.to_string()})
    });
    let latest_check_path = library_folder(work_root, vendor, library)
        .ok()
        .and_then(|folder| latest_check_report_path(&folder));
    let mut check_summary = json!({"exists": false});
    let mut fail_checks = 0usize;
    let mut inc_checks = 0usize;
    let mut pass_checks = 0usize;
    let mut fail_rules: Vec<String> = Vec::new();
    let mut check_rev = String::new();
    let mut check_baseline = Value::Null;
    if let Some(cp) = latest_check_path {
        if let Ok(doc) = read_json_readonly(&cp, None) {
            check_rev = doc.get("revision").and_then(Value::as_str).unwrap_or("").to_string();
            check_baseline = doc.get("baseline").cloned().unwrap_or(Value::Null);
            if let Some(arr) = doc.get("checks").and_then(Value::as_array) {
                for c in arr {
                    match c.get("result").and_then(Value::as_str).unwrap_or("") {
                        "FAIL" => {
                            fail_checks += 1;
                            if let Some(cid) = c.get("check_id").and_then(Value::as_str) {
                                if !fail_rules.iter().any(|x| x == cid) {
                                    fail_rules.push(cid.to_string());
                                }
                            }
                        }
                        "PASS" => pass_checks += 1,
                        _ => inc_checks += 1,
                    }
                }
            }
            check_summary = json!({
                "exists": true,
                "report_file": cp.file_name().map(|n| n.to_string_lossy().to_string()),
                "revision": check_rev,
                "baseline": check_baseline,
                "run_at": doc.get("run_at").cloned().unwrap_or(Value::Null),
                "failed_checks": fail_checks,
                "inconclusive_checks": inc_checks,
                "pass_checks": pass_checks,
                "failed_rules": fail_rules,
            });
        }
    }

    // Source 2: Document RAG evidence (`ip_rag.db`)
    let doc_search = search_knowledge_docs(work_root, query, Some(vendor), Some(library), None, 6)?;
    let doc_hits = doc_search["hits"].as_array().cloned().unwrap_or_default();

    // Cross-check notes (never substitute docs for checks, nor checks for docs!)
    let mut cross_check_notes: Vec<String> = Vec::new();
    let mut missing_evidence: Vec<String> = Vec::new();

    if check_summary["exists"] != true {
        missing_evidence.push("结构化质检证据缺失：该库尚未生成有效版质量检查报告，无法仅凭文档判定质量通过。".to_string());
    } else if fail_checks > 0 {
        cross_check_notes.push(format!(
            "结构化检查检出 {fail_checks} 条失败（{}）；即便 Release Note 声称已修复，也必须以实测检查通过为准。",
            fail_rules.join("、")
        ));
    } else if inc_checks > 0 {
        cross_check_notes.push(format!(
            "结构化检查 0 阻塞失败，但存在 {inc_checks} 条无法判定（缺基线或跳过视图），请核对覆盖边界。"
        ));
    } else {
        cross_check_notes.push(format!(
            "结构化检查已覆盖规则全部通过（{pass_checks} 条 PASS，0 FAIL）。"
        ));
    }

    if doc_hits.is_empty() {
        missing_evidence.push(
            "文档知识库证据缺失：ip_rag.db 中未命中与本问题相关的 Release Note / User Guide / 内部规范片段，无法确认供应商声明的限制或变更原因。"
                .to_string(),
        );
    } else {
        cross_check_notes.push(format!(
            "文档知识库（ip_rag.db）命中 {} 条相关证据，请与上方结构化检查结果交叉核验。",
            doc_hits.len()
        ));
    }

    let (signoff_verdict, verdict_reason) = if check_summary["exists"] != true {
        ("HOLD", "缺少结构化检查报告证据，建议先运行检查再评估引入。")
    } else if fail_checks > 0 {
        ("HOLD", "存在阻塞性 FAIL 检查项，建议暂缓引入并整理 Vendor 缺陷反馈单。")
    } else if inc_checks > 0 || doc_hits.is_empty() {
        ("CONDITIONAL", "无阻断 FAIL，但存在无法判定项或缺少对应文档说明，建议条件放行并人工复核缺失证据。")
    } else {
        ("GO", "结构化检查覆盖范围内全部通过且已关联文档证据，可推进人工签核评审（本建议不代替实际签核）。")
    };

    Ok(json!({
        "ok": true,
        "skill": "lib-qa",
        "query": query,
        "scope": {
            "vendor": vendor,
            "library": library,
            "business_ip": business_ip,
            "applicable_revision": if check_rev.is_empty() { lib_status["latest_revision"].clone() } else { json!(check_rev) },
            "baseline": check_baseline,
        },
        "signoff_verdict": signoff_verdict,
        "verdict_reason": verdict_reason,
        "advisory_disclaimer": "最终放行建议（GO / CONDITIONAL / HOLD）仅供工程决策参考，不等于下游项目实际人工签核。",
        "structured_evidence": {
            "source": "projection.sqlite + work/libraries",
            "library_status": lib_status,
            "latest_check": check_summary,
        },
        "document_evidence": {
            "source": "ip_rag.db",
            "hit_count": doc_hits.len(),
            "hits": doc_hits,
        },
        "cross_check_notes": cross_check_notes,
        "missing_evidence": missing_evidence,
    }))
}
