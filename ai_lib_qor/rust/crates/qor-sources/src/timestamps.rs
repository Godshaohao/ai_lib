//! UTC interchange for instants; supplier version dates remain date-only values.

use chrono::{DateTime, SecondsFormat, Utc};

use crate::error::{Result, SourcesError};

/// Parse an ISO-8601 timestamp string that MUST include a timezone (`Z` or `+HH:MM`/`-HH:MM`).
pub fn parse_instant(value: &str) -> Result<DateTime<Utc>> {
    let trimmed = value.trim();
    let normalized = if let Some(prefix) = trimmed.strip_suffix('Z') {
        format!("{prefix}+00:00")
    } else {
        trimmed.to_string()
    };
    DateTime::parse_from_rfc3339(&normalized)
        .map(|dt| dt.with_timezone(&Utc))
        .map_err(|_| SourcesError::Invalid(format!("时间必须带有时区: {value}")))
}

/// Format an instant (or current UTC time) as `YYYY-MM-DDTHH:MM:SSZ`, matching `timestamps.py:utc_text`.
pub fn utc_text(value: Option<DateTime<Utc>>) -> String {
    let dt = value.unwrap_or_else(Utc::now);
    dt.to_rfc3339_opts(SecondsFormat::Secs, true)
}

pub fn utc_text_from_str(value: &str) -> Result<String> {
    Ok(utc_text(Some(parse_instant(value)?)))
}
