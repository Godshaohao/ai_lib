use axum::Json;
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use serde_json::{Value, json};
use thiserror::Error;

#[derive(Debug, Error)]
pub enum WorkbenchError {
    #[error("I/O error: {0}")]
    Io(#[from] std::io::Error),
    #[error("JSON error: {0}")]
    Json(#[from] serde_json::Error),
    #[error("versions error: {0}")]
    Versions(#[from] qor_versions::VersionsError),
    #[error("sources error: {0}")]
    Sources(#[from] qor_sources::SourcesError),
    #[error("application error: {0}")]
    Application(#[from] qor_application::AppError),
    #[error("reporting error: {0}")]
    Reporting(#[from] qor_reporting::ReportingError),
    #[error("agent error: {0}")]
    Agent(#[from] qor_agent::AgentError),
    #[error("bad request: {0}")]
    BadRequest(String),
    #[error("forbidden: {0}")]
    Forbidden(String),
    #[error("not found: {0}")]
    NotFound(String),
    #[error("conflict: {message}")]
    Conflict {
        message: String,
        active_job: Option<Value>,
    },
    #[error("internal error: {0}")]
    Internal(String),
}

pub type Result<T> = std::result::Result<T, WorkbenchError>;

impl IntoResponse for WorkbenchError {
    fn into_response(self) -> Response {
        let (status, code, detail, extra) = match &self {
            WorkbenchError::BadRequest(m) => (StatusCode::BAD_REQUEST, "BAD_REQUEST", m.clone(), None),
            WorkbenchError::Forbidden(m) => (StatusCode::FORBIDDEN, "FORBIDDEN", m.clone(), None),
            WorkbenchError::NotFound(m) => (StatusCode::NOT_FOUND, "NOT_FOUND", m.clone(), None),
            WorkbenchError::Conflict { message, active_job } => (
                StatusCode::CONFLICT,
                "JOB_CONFLICT",
                message.clone(),
                active_job.clone(),
            ),
            WorkbenchError::Agent(qor_agent::AgentError::ForbiddenTarget(m)) => {
                (StatusCode::FORBIDDEN, "FORBIDDEN_TARGET", m.clone(), None)
            }
            WorkbenchError::Agent(qor_agent::AgentError::CasConflict(m)) => {
                (StatusCode::CONFLICT, "CAS_CONFLICT", m.clone(), None)
            }
            WorkbenchError::Agent(qor_agent::AgentError::NotFound(m)) => {
                (StatusCode::NOT_FOUND, "NOT_FOUND", m.clone(), None)
            }
            WorkbenchError::Agent(qor_agent::AgentError::InvalidArgument(m)) => {
                (StatusCode::BAD_REQUEST, "BAD_REQUEST", m.clone(), None)
            }
            other => (
                StatusCode::INTERNAL_SERVER_ERROR,
                "INTERNAL_ERROR",
                other.to_string(),
                None,
            ),
        };
        let mut body = json!({
            "error": detail,
            "code": code,
        });
        if let Some(active) = extra {
            body["active_job"] = active;
        }
        (status, Json(body)).into_response()
    }
}
