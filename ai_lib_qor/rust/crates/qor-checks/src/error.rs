use thiserror::Error;

#[derive(Debug, Error)]
pub enum ChecksError {
    #[error("{0}")]
    Invalid(String),

    #[error("外部检查插件执行失败 ({plugin}): {detail}")]
    ExternalPlugin { plugin: String, detail: String },

    #[error(transparent)]
    Facts(#[from] qor_facts::FactsError),

    #[error(transparent)]
    Sources(#[from] qor_sources::SourcesError),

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

pub type Result<T> = std::result::Result<T, ChecksError>;
