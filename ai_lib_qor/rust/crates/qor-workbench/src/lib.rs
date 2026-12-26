//! Layer 7 (`qor-workbench`): Axum 0.8 web workbench, `/api/v1/*` endpoints,
//! Host + CSRF security middleware, and persistent disk-backed `JobManager`.

pub mod app;
pub mod deep_views;
pub mod error;
pub mod jobs;
pub mod routes_api;
pub mod routes_compat;
pub mod routes_pages;
pub mod security;
pub mod ssr_views;
pub mod template_engine;
pub mod v2_viewmodels;

pub use app::{AppState, WorkbenchConfig, build_router, serve_workbench};
pub use error::{Result, WorkbenchError};
pub use jobs::{JobManager, JobRecord};
pub use security::{SecurityConfig, normalize_host};
pub use template_engine::{RequestContext, TemplateEngine};

/// Architectural layer index in the strict 8-layer DAG.
pub const LAYER: u8 = 7;

#[cfg(test)]
mod tests {
    use super::*;
    use axum::body::Body;
    use axum::http::{Method, Request, StatusCode, header};
    use http_body_util::BodyExt;
    use serde_json::{Value, json};
    use std::fs;
    use tempfile::tempdir;
    use tower::ServiceExt;

    async fn body_json(resp: axum::response::Response) -> Value {
        let bytes = resp.into_body().collect().await.unwrap().to_bytes();
        serde_json::from_slice(&bytes).unwrap()
    }

    #[tokio::test]
    async fn host_allowlist_and_csrf_guard_protect_api() {
        let dir = tempdir().unwrap();
        fs::create_dir_all(dir.path().join("libraries/ACME/stdcell")).unwrap();
        let cfg = WorkbenchConfig::new(dir.path().to_path_buf());
        let (app, state) = build_router(&cfg).unwrap();

        // 1. Disallowed Host header -> 403
        let bad_host = app
            .clone()
            .oneshot(
                Request::builder()
                    .uri("/healthz")
                    .header(header::HOST, "evil.attacker.com:8765")
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(bad_host.status(), StatusCode::FORBIDDEN);

        // 2. Allowed loopback Host header -> 200
        let ok_health = app
            .clone()
            .oneshot(
                Request::builder()
                    .uri("/healthz")
                    .header(header::HOST, "127.0.0.1:8765")
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(ok_health.status(), StatusCode::OK);
        let hjson = body_json(ok_health).await;
        assert_eq!(hjson["engine"], "rust");

        // 3. POST without X-CSRF-Token -> 403
        let no_csrf = app
            .clone()
            .oneshot(
                Request::builder()
                    .method(Method::POST)
                    .uri("/api/v1/agent/offline-pack")
                    .header(header::HOST, "localhost:8765")
                    .header(header::CONTENT_TYPE, "application/json")
                    .body(Body::from(
                        json!({"vendor": "ACME", "library": "stdcell"}).to_string(),
                    ))
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(no_csrf.status(), StatusCode::FORBIDDEN);

        // 4. POST with valid X-CSRF-Token -> 200
        let with_csrf = app
            .clone()
            .oneshot(
                Request::builder()
                    .method(Method::POST)
                    .uri("/api/v1/agent/offline-pack")
                    .header(header::HOST, "localhost:8765")
                    .header(header::CONTENT_TYPE, "application/json")
                    .header("x-csrf-token", &state.security.csrf_token)
                    .body(Body::from(
                        json!({"vendor": "ACME", "library": "stdcell"}).to_string(),
                    ))
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(with_csrf.status(), StatusCode::OK);
        let pack = body_json(with_csrf).await;
        assert_eq!(pack["vendor"], "ACME");
        assert!(pack["prompt_markdown"].as_str().unwrap().contains("ACME / stdcell"));

        // 5. GET /api/v1/libraries -> 200 and lists ACME/stdcell
        let libs = app
            .oneshot(
                Request::builder()
                    .uri("/api/v1/libraries")
                    .header(header::HOST, "127.0.0.1")
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(libs.status(), StatusCode::OK);
        let ljson = body_json(libs).await;
        assert_eq!(ljson["count"], 1);
    }

    #[tokio::test]
    async fn job_manager_enforces_scope_lease_and_persists_state() {
        let dir = tempdir().unwrap();
        let mgr = JobManager::new(dir.path(), 2).unwrap();

        let (tx, rx) = std::sync::mpsc::channel::<()>();
        let job1 = mgr
            .submit_blocking("demo_job", "scope:ACME/lib1", move |cancel| {
                let _ = rx.recv_timeout(std::time::Duration::from_secs(2));
                if cancel.is_cancelled() {
                    return Err("cancelled".to_string());
                }
                Ok(json!({"done": true}))
            })
            .unwrap();

        // Duplicate job on same scope must return 409 Conflict
        let dup = mgr.submit_blocking("demo_job", "scope:ACME/lib1", |_| Ok(json!({})));
        assert!(matches!(dup, Err(WorkbenchError::Conflict { .. })));

        // Release job1 and wait briefly for completion
        let _ = tx.send(());
        for _ in 0..40 {
            if let Some(rec) = mgr.get_job(&job1.job_id).unwrap() {
                if rec.status == "SUCCEEDED" {
                    assert_eq!(rec.result.unwrap()["done"], true);
                    return;
                }
            }
            tokio::time::sleep(std::time::Duration::from_millis(25)).await;
        }
        panic!("job1 did not reach SUCCEEDED state in time");
    }

    #[tokio::test]
    async fn original_jinja2_templates_render_real_work_pages_cleanly() {
        let repo_root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .join("../../../")
            .canonicalize()
            .unwrap();
        let work_dir = repo_root.join("work");
        if !work_dir.is_dir() {
            return;
        }
        let mut cfg = WorkbenchConfig::new(work_dir);
        cfg.static_dir = Some(repo_root.join("src/ai_lib_qor/workbench/static"));
        cfg.templates_dir = Some(repo_root.join("src/ai_lib_qor/workbench/templates"));
        cfg.fragments_dir = Some(repo_root.join("src/ai_lib_qor/reporting/web_fragments"));
        cfg.shared_assets_dir = Some(repo_root.join("src/ai_lib_qor/reporting/web_assets"));

        let (app, _) = build_router(&cfg).unwrap();

        for uri in [
            "/",
            "/?tab=libraries",
            "/?tab=search&q=sg13g2",
            "/agent",
            "/agent?vendor=IHP&library=sg13g2_stdcell",
            "/system",
            "/path/library?vendor=IHP&library=sg13g2_stdcell",
            "/path/check/view?vendor=IHP&library=sg13g2_stdcell&name=check_sg13g2_stdcell_rev_0001_20261126.json",
            "/path/index?vendor=IHP&library=sg13g2_stdcell",
            "/path/formal",
            "/path/formal/library?vendor=IHP&library=RM_IHPSG13_1P_64x16_c2",
            "/path/formal/filelist.txt",
            "/path/formal/catalog.xlsx",
            "/path/help",
            "/api/v1/evolution?vendor=IHP&library=sg13g2_stdcell",
            "/api/v1/organizer?vendor=IHP&library=sg13g2_stdcell",
            "/api/v1/search?q=sg13g2",
            "/api/v1/catalog/4dim",
            "/api/v1/formal/assets",
            "/api/v1/agent/sessions/IHP/sg13g2_stdcell",
            "/shared-assets/tokens.css",
            "/static/path_workbench.css",
        ] {
            let resp = app
                .clone()
                .oneshot(
                    Request::builder()
                        .uri(uri)
                        .header(header::HOST, "127.0.0.1:8765")
                        .body(Body::empty())
                        .unwrap(),
                )
                .await
                .unwrap();
            let status = resp.status();
            let bytes = resp.into_body().collect().await.unwrap().to_bytes();
            let text = String::from_utf8_lossy(&bytes);
            assert_eq!(
                status,
                StatusCode::OK,
                "URI {uri} failed with {status}: {}",
                &text[..text.len().min(1600)]
            );
        }
    }

    #[tokio::test]
    async fn composition_api_and_library_page_keep_raw_and_effective_distinct() {
        let dir = tempdir().unwrap();
        let delivery_dir = dir.path().join("libraries/ACME/core/delivery");
        fs::create_dir_all(&delivery_dir).unwrap();
        let delivery = json!({
            "vendor": "ACME", "library": "core", "version": "20260101_base",
            "version_date": "2026-01-01", "directory_mtime": "2026-01-01T00:00:00Z",
            "root": "/unread/raw/20260101_base", "views": {"LEF": ["a.lef", "b.lef"]},
        });
        fs::write(delivery_dir.join("delivery_20260101_base.json"), delivery.to_string()).unwrap();
        qor_application::auto_evolve_effective(dir.path(), "ACME", "core", None).unwrap();
        let (app, state) = build_router(&WorkbenchConfig::new(dir.path().to_path_buf())).unwrap();
        let route = "/api/v1/libraries/ACME/core/composition";
        let get = app.clone().oneshot(Request::builder().uri(route).header(header::HOST, "localhost").body(Body::empty()).unwrap()).await.unwrap();
        assert_eq!(get.status(), StatusCode::OK);
        assert_eq!(body_json(get).await["rules"], json!({}));
        let files = app.clone().oneshot(Request::builder().uri(format!("{route}/files?version=20260101_base")).header(header::HOST, "localhost").body(Body::empty()).unwrap()).await.unwrap();
        assert_eq!(body_json(files).await["files"].as_array().unwrap().len(), 2);
        let invalid = app.clone().oneshot(Request::builder().method(Method::PUT).uri(route)
            .header(header::HOST, "localhost").header(header::CONTENT_TYPE, "application/json")
            .header("x-csrf-token", &state.security.csrf_token)
            .body(Body::from(json!({"rules": {"unknown": {"kind": "FULL"}}}).to_string())).unwrap()).await.unwrap();
        assert_eq!(invalid.status(), StatusCode::BAD_REQUEST);
        let put = app.clone().oneshot(Request::builder().method(Method::PUT).uri(route)
            .header(header::HOST, "localhost").header(header::CONTENT_TYPE, "application/json")
            .header("x-csrf-token", &state.security.csrf_token)
            .body(Body::from(json!({"rules": {"20260101_base": {"kind": "FULL", "excluded_files": [{"view": "LEF", "path": "b.lef"}], "excluded": false}}}).to_string())).unwrap()).await.unwrap();
        assert_eq!(put.status(), StatusCode::OK);
        assert_eq!(body_json(put).await["saved"], true);
        let page = app.clone().oneshot(Request::builder().uri("/path/library?vendor=ACME&library=core").header(header::HOST, "localhost").body(Body::empty()).unwrap()).await.unwrap();
        let status = page.status();
        let html = String::from_utf8(page.into_body().collect().await.unwrap().to_bytes().to_vec()).unwrap();
        assert_eq!(status, StatusCode::OK, "{html}");
        assert!(html.contains("最新 RAW 交付"));
        assert!(html.contains("有效版组建"));
        assert!(html.contains("comp-files"));
    }
}
