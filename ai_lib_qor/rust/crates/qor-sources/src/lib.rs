//! Layer 1 (`qor-sources`): pure L1 RAW delivery and Formal (NL) symlink inventory,
//! chronological ordering, and immutable archiving.

pub mod config_reader;
pub mod error;
pub mod fnmatch;
pub mod formal_inventory;
pub mod layout;
pub mod minimal_delivery;
pub mod raw_paths;
pub mod root_inventory;
pub mod timestamps;

pub use error::{Result, SourcesError};
pub use minimal_delivery::{
    directory_mtime, is_delivery_minimal, natural_version_key, order_deliveries, version_date,
};
pub use root_inventory::{
    InventoryOptions, VIEW_EXTENSIONS_VERSION, classify_view, default_view_extensions,
    delivery_filename, effective_view_extensions, infer_nl_version, inventory_sources,
    safe_version_token,
};
pub use timestamps::{parse_instant, utc_text};

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::collections::BTreeMap;

    #[test]
    fn ordering_and_same_day_conflict_rejection() {
        let recs = vec![
            json!({"vendor":"v","library":"l","version":"20260102_v1","version_date":"2026-01-02","directory_mtime":"2026-01-02T10:00:00Z","root":"/r/2","views":{}}),
            json!({"vendor":"v","library":"l","version":"20260101_v1","version_date":"2026-01-01","directory_mtime":"2026-01-01T10:00:00Z","root":"/r/1","views":{}}),
        ];
        let ordered = order_deliveries(&recs, &BTreeMap::new()).unwrap();
        assert_eq!(ordered[0]["version"], "20260101_v1");
        assert_eq!(ordered[1]["version"], "20260102_v1");

        // Same day & same second must error
        let conflict = vec![
            json!({"vendor":"v","library":"l","version":"20260101_a","version_date":"2026-01-01","directory_mtime":"2026-01-01T10:00:00Z","root":"/r/a","views":{}}),
            json!({"vendor":"v","library":"l","version":"20260101_b","version_date":"2026-01-01","directory_mtime":"2026-01-01T10:00:00Z","root":"/r/b","views":{}}),
        ];
        assert!(matches!(
            order_deliveries(&conflict, &BTreeMap::new()),
            Err(SourcesError::OrderError(_))
        ));
    }

    #[test]
    fn fnmatch_handles_wildcards_and_brackets() {
        assert!(fnmatch::fnmatch("foo.lib.gz", "*.lib.gz"));
        assert!(fnmatch::fnmatch("a1", "a[0-9]"));
        assert!(!fnmatch::fnmatch("ax", "a[0-9]"));
        assert!(fnmatch::fnmatch("ax", "a[!0-9]"));
    }

    #[test]
    fn safe_version_token_and_nl_version_inference() {
        assert_eq!(infer_nl_version(std::path::Path::new("/proj/NL_2_1")).unwrap(), "NL.2.1");
        assert_eq!(safe_version_token("20260101_v1", 64), "20260101_v1");
        let long = "a".repeat(200);
        let tok = safe_version_token(&long, 32);
        assert!(tok.len() <= 32);
    }
}
