use thiserror::Error;

#[derive(Debug, Error)]
pub enum SourcesError {
    #[error("{0}")]
    Invalid(String),

    #[error("版本顺序未确认：{0}")]
    OrderError(String),

    #[error(transparent)]
    Versions(#[from] qor_versions::VersionsError),

    #[error("I/O 错误 ({context}): {source}")]
    Io {
        context: String,
        #[source]
        source: std::io::Error,
    },

    #[error("JSON 错误 ({context}): {source}")]
    Json {
        context: String,
        #[source]
        source: serde_json::Error,
    },
}

pub type Result<T> = std::result::Result<T, SourcesError>;
