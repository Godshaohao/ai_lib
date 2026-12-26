use crate::error::{Result, WorkbenchError};
use crate::jobs::JobManager;
use crate::routes_api;
use crate::routes_compat;
use crate::routes_pages;
use crate::security::{SecurityConfig, security_middleware};
use crate::template_engine::TemplateEngine;
use axum::Router;
use axum::middleware;
use axum::routing::{get, post};
use qor_sources::config_reader::load_work_config;
use serde_json::Value;
use std::net::SocketAddr;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use tokio::net::TcpListener;
use tower_http::limit::RequestBodyLimitLayer;
use tower_http::services::ServeDir;
use tower_http::trace::TraceLayer;

pub const MAX_BODY_BYTES: usize = 8 * 1024 * 1024;

#[derive(Debug, Clone)]
pub struct WorkbenchConfig {
    pub work_root: PathBuf,
    pub host: String,
    pub port: u16,
    pub max_workers: usize,
    pub allowed_hosts: Vec<String>,
    pub static_dir: Option<PathBuf>,
    pub templates_dir: Option<PathBuf>,
    pub fragments_dir: Option<PathBuf>,
    pub shared_assets_dir: Option<PathBuf>,
}

impl WorkbenchConfig {
    pub fn new(work_root: PathBuf) -> Self {
        Self {
            work_root,
            host: "127.0.0.1".to_string(),
            port: 8765,
            max_workers: 2,
            allowed_hosts: Vec::new(),
            static_dir: None,
            templates_dir: None,
            fragments_dir: None,
            shared_assets_dir: None,
        }
    }
}

pub struct AppState {
    pub work_root: PathBuf,
    pub jobs: Arc<JobManager>,
    pub security: Arc<SecurityConfig>,
    pub templates: Arc<TemplateEngine>,
}

fn auto_detect_repo_ui_dir(work_root: &Path, static_override: Option<&Path>, rel: &str) -> Option<PathBuf> {
    let mut bases = Vec::new();
    if let Some(sd) = static_override {
        if let Some(p) = sd.ancestors().nth(4) {
            bases.push(p.to_path_buf());
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        bases.push(cwd.clone());
        if let Some(parent) = cwd.parent() {
            bases.push(parent.to_path_buf());
        }
    }
    if let Some(parent) = work_root.parent() {
        bases.push(parent.to_path_buf());
    }
    for base in bases {
        let cand = base.join(rel);
        if cand.is_dir() {
            return Some(cand);
        }
    }
    None
}

pub fn build_router(cfg: &WorkbenchConfig) -> Result<(Router, Arc<AppState>)> {
    if !cfg.work_root.is_dir() {
        return Err(WorkbenchError::BadRequest(format!(
            "work_root does not exist or is not a directory: {}",
            cfg.work_root.display()
        )));
    }
    let work_root = std::fs::canonicalize(&cfg.work_root)?;

    // Merge optional `workbench.allowed_hosts` from `work_config.json`
    let mut extra_hosts = cfg.allowed_hosts.clone();
    if let Ok(wc) = load_work_config(&work_root, false) {
        if let Some(arr) = wc
            .get("workbench")
            .and_then(|w| w.get("allowed_hosts"))
            .and_then(Value::as_array)
        {
            for item in arr {
                if let Some(s) = item.as_str() {
                    extra_hosts.push(s.to_string());
                }
            }
        }
    }
    if !cfg.host.is_empty() && cfg.host != "0.0.0.0" {
        extra_hosts.push(cfg.host.clone());
    }

    let static_dir = cfg.static_dir.clone().or_else(|| {
        auto_detect_repo_ui_dir(&work_root, None, "src/ai_lib_qor/workbench/static")
    });
    let templates_dir = cfg.templates_dir.clone().or_else(|| {
        auto_detect_repo_ui_dir(
            &work_root,
            static_dir.as_deref(),
            "src/ai_lib_qor/workbench/templates",
        )
    });
    let fragments_dir = cfg.fragments_dir.clone().or_else(|| {
        auto_detect_repo_ui_dir(
            &work_root,
            static_dir.as_deref(),
            "src/ai_lib_qor/reporting/web_fragments",
        )
    });
    let shared_assets_dir = cfg.shared_assets_dir.clone().or_else(|| {
        auto_detect_repo_ui_dir(
            &work_root,
            static_dir.as_deref(),
            "src/ai_lib_qor/reporting/web_assets",
        )
    });

    let security = Arc::new(SecurityConfig::loopback_default(extra_hosts));
    let jobs = JobManager::new(&work_root, cfg.max_workers)?;
    let templates = Arc::new(TemplateEngine::discover(
        work_root.clone(),
        templates_dir,
        fragments_dir,
        static_dir.as_deref(),
        shared_assets_dir.as_deref(),
    ));
    let state = Arc::new(AppState {
        work_root,
        jobs,
        security: Arc::clone(&security),
        templates,
    });

    let mut router = Router::new()
        .route("/healthz", get(routes_api::healthz))
        // Clean IA multi-page workbench routes
        .route("/", get(routes_pages::overview_page))
        .route("/agent", get(routes_pages::agent_page))
        .route("/system", get(routes_pages::system_ops_page))
        .route("/rust-dashboard", get(routes_api::index_page))
        .route("/path/library", get(routes_pages::library_page))
        .route("/path/check/view", get(routes_pages::check_view_page))
        .route(
            "/path/check/export.html",
            get(routes_pages::check_export_html_page),
        )
        .route("/path/facts/view", get(routes_pages::facts_view_page))
        .route("/path/facts/compare", get(routes_pages::facts_compare_page))
        .route(
            "/path/overview/export.xlsx",
            get(routes_pages::overview_export_excel),
        )
        .route("/path/index", get(routes_pages::index_browser_page))
        .route("/path/formal", get(routes_pages::formal_portal_page))
        .route(
            "/path/formal/library",
            get(routes_pages::formal_library_page),
        )
        .route(
            "/path/formal/filelist.txt",
            get(routes_pages::formal_filelist_download),
        )
        .route(
            "/path/formal/catalog.xlsx",
            get(routes_pages::formal_catalog_excel_download),
        )
        .route("/path/help", get(routes_pages::help_page))
        .route("/path/artifact", get(routes_pages::artifact_download))
        // Form action routes (CSRF protected via header or form `csrf`)
        .route("/path/refresh", post(routes_pages::action_refresh_form))
        .route("/path/check", post(routes_pages::action_check_form))
        .route(
            "/path/acceptance",
            post(routes_pages::action_acceptance_form),
        )
        .route(
            "/path/partition",
            post(routes_pages::action_partition_form),
        )
        // Deep & Legacy JS compatibility APIs
        .route("/api/v1/config", get(routes_pages::api_config_get).post(routes_pages::api_config_post))
        .route(
            "/api/v1/corner-table",
            get(routes_pages::api_corner_table_get).post(routes_pages::api_corner_table_post),
        )
        .route("/api/v1/evolution", get(routes_pages::api_evolution))
        .route("/api/v1/organizer", get(routes_pages::api_organizer_get))
        .route(
            "/api/v1/organizer/apply",
            post(routes_pages::api_organizer_apply),
        )
        .route("/api/v1/partition", post(routes_pages::api_partition_run))
        .route("/api/v1/facts", get(routes_pages::api_facts_get))
        .route(
            "/api/v1/formal/library",
            get(routes_pages::api_formal_library_get),
        )
        .route("/api/v1/search", get(routes_pages::api_search))
        .route("/api/v1/catalog/4dim", get(routes_pages::api_catalog_4dim))
        .route("/api/v1/formal/assets", get(routes_pages::api_formal_assets_get))
        .route("/api/v1/overview", get(routes_pages::api_overview_compat))
        .route(
            "/api/v1/catalog/summary",
            get(routes_pages::api_catalog_summary_compat),
        )
        .route(
            "/api/v1/catalog/check-items",
            get(routes_pages::api_catalog_check_items_compat),
        )
        .route(
            "/api/v1/catalog/changes",
            get(routes_pages::api_catalog_changes_compat),
        )
        .route(
            "/api/v1/catalog/objects",
            get(routes_pages::api_catalog_objects_compat),
        )
        .route(
            "/api/v1/catalog/corners",
            get(routes_pages::api_catalog_corners_compat),
        )
        .route(
            "/api/v1/check/macros",
            get(routes_pages::api_check_macros_compat),
        )
        .route(
            "/api/v1/portal/status",
            get(routes_pages::api_portal_status_compat),
        )
        .route(
            "/api/v1/pvt-inventory",
            get(routes_pages::api_pvt_inventory_compat),
        )
        .route(
            "/api/v1/scripts/files",
            get(routes_pages::api_script_files_compat),
        )
        .route(
            "/api/v1/scripts/export",
            get(routes_pages::api_script_export_compat),
        )
        .route("/api/v1/jobs/check", post(routes_pages::api_job_check_compat))
        .route(
            "/api/v1/jobs/refresh",
            post(routes_pages::api_job_refresh_compat),
        )
        // Complete Python-compat pages, actions, static portal & JS APIs
        .route("/path/overall/view", get(routes_compat::overall_view_page))
        .route(
            "/path/overall/export.html",
            get(routes_compat::overall_export_html_page),
        )
        .route(
            "/path/formal/check/view",
            get(routes_compat::formal_check_view_page),
        )
        .route(
            "/path/formal/check/export.html",
            get(routes_compat::formal_check_export_html_page),
        )
        .route(
            "/path/facts/download",
            get(routes_compat::facts_download_page),
        )
        .route("/portal", get(routes_compat::static_portal_index))
        .route("/portal/", get(routes_compat::static_portal_index))
        .route("/portal/{*rel_path}", get(routes_compat::static_portal_serve))
        .route(
            "/path/formal/check/stage",
            post(routes_compat::action_formal_stage_check),
        )
        .route("/path/facts", post(routes_compat::action_facts_run))
        .route(
            "/path/unadopted/ignore",
            post(routes_compat::action_unadopted_ignore),
        )
        .route("/path/update", post(routes_pages::action_refresh_form))
        .route(
            "/path/effective/preview",
            get(routes_compat::action_effective_compat_redirect)
                .post(routes_compat::action_effective_preview),
        )
        .route(
            "/path/effective/apply",
            post(routes_compat::action_effective_apply),
        )
        .route("/api/v1/check/files", get(routes_compat::api_check_files_get))
        .route(
            "/api/v1/check/changes",
            get(routes_compat::api_check_changes_get),
        )
        .route(
            "/api/v1/library/members",
            get(routes_compat::api_library_members_get),
        )
        .route(
            "/api/v1/delivery/coverage",
            get(routes_compat::api_delivery_coverage_get),
        )
        .route("/api/v1/pvt-rc/test", post(routes_compat::api_pvt_rc_test_post))
        .route("/api/v1/portal/sync", post(routes_compat::api_portal_sync_post))
        .route("/api/v1/storage", get(routes_compat::api_storage_get))
        .route("/api/v1/activity", get(routes_compat::api_activity_get))
        .route("/api/v1/view-pairing", get(routes_compat::api_view_pairing_get))
        .route(
            "/api/v1/scripts/templates",
            get(routes_compat::api_scripts_templates_get),
        )
        .route("/api/v1/overall", get(routes_compat::api_overall_get))
        .route(
            "/api/v1/formal/checks",
            get(routes_compat::api_formal_checks_get),
        )
        .route(
            "/api/v1/formal/health",
            get(routes_compat::api_formal_health_get),
        )
        .route(
            "/api/v1/formal/overview",
            get(routes_compat::api_formal_overview_get),
        )
        .route(
            "/api/v1/formal/settings",
            get(routes_compat::api_formal_settings_get)
                .post(routes_compat::api_formal_settings_post),
        )
        .route("/api/v1/library", get(routes_compat::api_library_legacy_get))
        .route("/api/v1/tracks", get(routes_compat::api_tracks_get))
        .route(
            "/api/v1/acceptance",
            get(routes_compat::api_acceptance_legacy_get),
        )
        .route("/api/v1/index", get(routes_compat::api_index_legacy_get))
        .route("/api/v1/inventory", get(routes_compat::api_inventory_legacy_get))
        .route("/api/v1/check", get(routes_compat::api_check_legacy_get))
        .route(
            "/api/v1/partition/audit",
            get(routes_compat::api_partition_audit_get),
        )
        .route(
            "/api/v1/catalog/checks",
            get(routes_compat::api_catalog_checks_legacy_get),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/rebuild-cumulative",
            post(routes_compat::api_rebuild_cumulative_post),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/dry-run/files",
            get(routes_compat::api_dry_run_files_get),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/dry-run/check",
            post(routes_compat::api_dry_run_check_post),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/dry-run/report",
            get(routes_compat::api_dry_run_report_json_get),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/dry-run/report.html",
            get(routes_compat::api_dry_run_report_html_get),
        )
        // Core Rust /api/v1/* endpoints
        .route("/api/v1/csrf-token", get(routes_api::get_csrf_token))
        .route("/api/v1/libraries", get(routes_api::list_libraries))
        .route(
            "/api/v1/libraries/{vendor}/{library}/status",
            get(routes_api::get_library_status),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/acceptance",
            get(routes_api::get_library_acceptance),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/report",
            get(routes_api::get_library_latest_report),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/report.html",
            get(routes_api::get_library_latest_report_html),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/script",
            get(routes_api::get_library_script),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/refresh-effective",
            post(routes_api::post_refresh_effective),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/composition",
            get(routes_api::get_composition_plan).put(routes_api::put_composition_plan),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/composition/preview",
            post(routes_api::post_composition_preview),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/composition/files",
            get(routes_api::get_composition_files),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/composition/members",
            get(routes_api::get_composition_members),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/refresh-index",
            post(routes_api::post_refresh_index),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/check",
            post(routes_api::post_run_check),
        )
        .route(
            "/api/v1/libraries/{vendor}/{library}/accept",
            post(routes_api::post_accept_revision),
        )
        .route(
            "/api/v1/catalog/rebuild",
            post(routes_api::post_catalog_rebuild),
        )
        .route("/api/v1/jobs", get(routes_api::list_jobs))
        .route("/api/v1/jobs/{job_id}", get(routes_api::get_job))
        .route(
            "/api/v1/jobs/{job_id}/cancel",
            post(routes_api::post_cancel_job),
        )
        .route("/api/v1/agent/status", get(routes_api::get_agent_status))
        .route("/api/v1/agent/skills", get(routes_api::get_agent_skills))
        .route(
            "/api/v1/agent/skills/{name}",
            get(routes_api::get_agent_skill_detail),
        )
        .route("/api/v1/agent/config", post(routes_api::post_agent_config))
        .route("/api/v1/agent/chat", post(routes_api::post_agent_chat))
        .route(
            "/api/v1/agent/sessions/{vendor}/{library}",
            get(routes_api::get_agent_sessions),
        )
        .route("/api/v1/agent/tools", get(routes_api::get_agent_tools))
        .route(
            "/api/v1/agent/offline-pack",
            post(routes_api::post_agent_offline_pack),
        )
        .route(
            "/api/v1/agent/review-notes/{vendor}/{library}",
            get(routes_api::get_review_notes).post(routes_api::post_review_note),
        )
        .route(
            "/api/v1/agent/proposals/preview",
            post(routes_api::post_proposal_preview),
        )
        .route("/path/dry-run", get(routes_compat::dry_run_workbench_page))
        .route("/path/dry-run/report", get(routes_compat::dry_run_report_page))
        .route("/path/knowledge", get(routes_api::knowledge_base_page))
        .route(
            "/api/v1/libraries/{vendor}/{library}/dry-run/infer",
            post(routes_compat::api_dry_run_infer_post),
        )
        .route(
            "/api/v1/knowledge/status",
            get(routes_api::api_knowledge_status_get),
        )
        .route(
            "/api/v1/knowledge/index",
            post(routes_api::api_knowledge_index_post),
        )
        .route(
            "/api/v1/knowledge/docs",
            get(routes_api::api_knowledge_docs_get),
        )
        .route(
            "/api/v1/knowledge/search",
            get(routes_api::api_knowledge_search_get),
        )
        .route(
            "/api/v1/knowledge/ingest",
            post(routes_api::api_knowledge_ingest_post),
        )
        .route(
            "/api/v1/knowledge/qa",
            post(routes_api::api_knowledge_qa_post),
        )
        .route(
            "/api/v1/agent/proposals/apply",
            post(routes_api::post_proposal_apply),
        );

    if let Some(dir) = &static_dir {
        if dir.is_dir() {
            router = router.nest_service("/static", ServeDir::new(dir));
        }
    }
    if let Some(dir) = &shared_assets_dir {
        if dir.is_dir() {
            router = router.nest_service("/shared-assets", ServeDir::new(dir));
        }
    }

    let app = router
        .with_state(Arc::clone(&state))
        .layer(middleware::from_fn_with_state(security, security_middleware))
        .layer(RequestBodyLimitLayer::new(MAX_BODY_BYTES))
        .layer(TraceLayer::new_for_http());

    Ok((app, state))
}

pub async fn serve_workbench(cfg: WorkbenchConfig) -> Result<()> {
    let (app, _) = build_router(&cfg)?;
    let addr: SocketAddr = format!("{}:{}", cfg.host, cfg.port)
        .parse()
        .map_err(|e| WorkbenchError::BadRequest(format!("invalid bind address: {e}")))?;
    let listener = TcpListener::bind(addr).await?;
    let bound = listener.local_addr()?;
    tracing::info!(
        "ai_lib_qor Rust workbench listening on http://{bound} (work_root={})",
        cfg.work_root.display()
    );
    axum::serve(listener, app)
        .with_graceful_shutdown(shutdown_signal())
        .await?;
    Ok(())
}

async fn shutdown_signal() {
    let _ = tokio::signal::ctrl_c().await;
}
