//! Seven-field on-disk delivery schema helpers (`directory_mtime`), natural version keys,
//! and strict chronological delivery ordering (`order_deliveries`).

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fs;
use std::os::unix::fs::MetadataExt;
use std::path::Path;

use chrono::{DateTime, NaiveDate, TimeZone, Utc};
use once_cell::sync::Lazy;
use regex::Regex;
use serde_json::Value;

use crate::error::{Result, SourcesError};
use crate::timestamps::{parse_instant, utc_text};

static VERSION_DATE_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"^(\d{8})(?:$|[_-])").unwrap());
static NAT_SPLIT_RE: Lazy<Regex> = Lazy::new(|| Regex::new(r"(\d+)").unwrap());

const DELIVERY_BASE_FIELDS: [&str; 6] =
    ["vendor", "library", "version", "version_date", "root", "views"];

pub fn is_delivery_minimal(data: &Value) -> bool {
    let Some(obj) = data.as_object() else {
        return false;
    };
    if obj.len() != 7 {
        return false;
    }
    for key in DELIVERY_BASE_FIELDS {
        if !obj.contains_key(key) {
            return false;
        }
    }
    obj.contains_key("directory_mtime") ^ obj.contains_key("directory_created_at")
}

pub fn version_date(version: &str) -> Option<String> {
    let caps = VERSION_DATE_RE.captures(version)?;
    let raw = &caps[1];
    let y: i32 = raw[0..4].parse().ok()?;
    let m: u32 = raw[4..6].parse().ok()?;
    let d: u32 = raw[6..8].parse().ok()?;
    let dt = NaiveDate::from_ymd_opt(y, m, d)?;
    Some(dt.format("%Y-%m-%d").to_string())
}

#[derive(Clone, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub enum NatPart {
    Num(u128),
    Text(String),
}

/// Deterministic natural version display order matching Python `source_discovery.py:natural_version_key`.
pub fn natural_version_key(version: &str) -> Vec<NatPart> {
    let mut parts = Vec::new();
    let mut last = 0usize;
    for m in NAT_SPLIT_RE.find_iter(version) {
        let prefix = &version[last..m.start()];
        parts.push(NatPart::Text(prefix.to_lowercase()));
        if let Ok(num) = m.as_str().parse::<u128>() {
            parts.push(NatPart::Num(num));
        } else {
            parts.push(NatPart::Text(m.as_str().to_lowercase()));
        }
        last = m.end();
    }
    parts.push(NatPart::Text(version[last..].to_lowercase()));
    parts
}

/// Return directory modification time (`st_mtime`) in UTC ISO-8601 seconds, matching Python `directory_mtime`.
pub fn directory_mtime(path: &Path) -> Option<String> {
    let meta = fs::metadata(path).ok()?;
    let secs = meta.mtime();
    let dt = Utc.timestamp_opt(secs, 0).single()?;
    Some(utc_text(Some(dt)))
}

/// Order deliveries by `(version_date, registration_time/directory_mtime, natural_version_key, version)`.
/// Rejects same-day records with missing or colliding timestamps rather than guessing.
pub fn order_deliveries(
    records: &[Value],
    times: &BTreeMap<String, String>,
) -> Result<Vec<Value>> {
    let min_date = NaiveDate::from_ymd_opt(1, 1, 1).unwrap();
    let min_dt = Utc.with_ymd_and_hms(1, 1, 1, 0, 0, 0).unwrap();

    let mut dated_days: HashMap<NaiveDate, BTreeSet<Option<DateTime<Utc>>>> = HashMap::new();
    let mut rows: Vec<(NaiveDate, DateTime<Utc>, Vec<NatPart>, String, Value)> =
        Vec::with_capacity(records.len());

    for item in records {
        let version = item
            .get("version")
            .and_then(Value::as_str)
            .ok_or_else(|| SourcesError::Invalid("交付记录缺少 version".into()))?
            .to_string();
        let value = item.get("version_date").and_then(Value::as_str);

        let when = if let Some(reg) = times.get(&version) {
            Some(parse_instant(reg)?)
        } else if let Some(dm) = item.get("directory_mtime").and_then(Value::as_str) {
            if dm.is_empty() {
                None
            } else {
                Some(parse_instant(dm)?)
            }
        } else {
            None
        };

        let day = if let Some(vstr) = value {
            let parsed_day = NaiveDate::parse_from_str(vstr, "%Y-%m-%d")
                .map_err(|_| SourcesError::Invalid("版本顺序日期无效".into()))?;
            if parsed_day.format("%Y-%m-%d").to_string() != vstr
                || version_date(&version).as_deref() != Some(vstr)
            {
                return Err(SourcesError::Invalid("版本顺序日期与版本名不一致".into()));
            }
            let known = dated_days.entry(parsed_day).or_default();
            if !known.is_empty() && (when.is_none() || known.contains(&None) || known.contains(&when))
            {
                return Err(SourcesError::OrderError("同日记录无法比较".into()));
            }
            known.insert(when);
            parsed_day
        } else if let Some(w) = when {
            w.date_naive()
        } else {
            min_date
        };

        rows.push((
            day,
            when.unwrap_or(min_dt),
            natural_version_key(&version),
            version,
            item.clone(),
        ));
    }

    rows.sort_by(|a, b| {
        a.0.cmp(&b.0)
            .then_with(|| a.1.cmp(&b.1))
            .then_with(|| a.2.cmp(&b.2))
            .then_with(|| a.3.cmp(&b.3))
    });

    Ok(rows.into_iter().map(|r| r.4).collect())
}
