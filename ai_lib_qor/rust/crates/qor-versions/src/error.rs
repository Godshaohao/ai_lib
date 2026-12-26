use thiserror::Error;

#[derive(Debug, Error)]
pub enum VersionsError {
    #[error("{0}")]
    InvalidInput(String),

    #[error("{0}")]
    LockViolation(String),

    #[error("{0}")]
    SchemaValidation(String),

    #[error("{0}")]
    Cancelled(String),

    #[error("目标历史文件已存在，拒绝覆写不可变历史: {0}")]
    ImmutableExists(String),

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

pub type Result<T> = std::result::Result<T, VersionsError>;
