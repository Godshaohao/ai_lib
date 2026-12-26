use thiserror::Error;

#[derive(Debug, Error)]
pub enum AgentError {
    #[error("I/O error: {0}")]
    Io(#[from] std::io::Error),
    #[error("JSON error: {0}")]
    Json(#[from] serde_json::Error),
    #[error("HTTP error: {0}")]
    Http(#[from] reqwest::Error),
    #[error("versions error: {0}")]
    Versions(#[from] qor_versions::VersionsError),
    #[error("sources error: {0}")]
    Sources(#[from] qor_sources::SourcesError),
    #[error("application error: {0}")]
    Application(#[from] qor_application::AppError),
    #[error("reporting error: {0}")]
    Reporting(#[from] qor_reporting::ReportingError),
    #[error("invalid argument: {0}")]
    InvalidArgument(String),
    #[error("forbidden target: {0}")]
    ForbiddenTarget(String),
    #[error("CAS conflict: {0}")]
    CasConflict(String),
    #[error("LLM error: {0}")]
    Llm(String),
    #[error("not found: {0}")]
    NotFound(String),
}

pub type Result<T> = std::result::Result<T, AgentError>;
