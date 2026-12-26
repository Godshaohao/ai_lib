use thiserror::Error;

#[derive(Debug, Error)]
pub enum ReportingError {
    #[error("{0}")]
    Invalid(String),

    #[error("模板渲染失败: {0}")]
    Template(#[from] minijinja::Error),

    #[error("Excel 生成失败: {0}")]
    Excel(#[from] rust_xlsxwriter::XlsxError),

    #[error(transparent)]
    Application(#[from] qor_application::AppError),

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
}

pub type Result<T> = std::result::Result<T, ReportingError>;
