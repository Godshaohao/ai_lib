use thiserror::Error;

#[derive(Debug, Error)]
pub enum FactsError {
    #[error("{0}")]
    UnsupportedView(String),

    #[error("{0}")]
    Utf8Invalid(String),

    #[error("{0}")]
    Parse(String),

    #[error("I/O 错误 ({context}): {source}")]
    Io {
        context: String,
        #[source]
        source: std::io::Error,
    },
}

pub type Result<T> = std::result::Result<T, FactsError>;
