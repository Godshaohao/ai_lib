//! Layer 0 (`qor-versions`): lowest-level runtime, locking, atomic persistence,
//! JSON Schema validation, and Python-exact canonical JSON digest primitives.

pub mod canonical;
pub mod error;
pub mod runtime;
pub mod store;

pub use canonical::{CanonicalMode, canonical_sha256_hex, sha1_hex, sha256_hex, to_canonical_json};
pub use error::{Result, VersionsError};
pub use runtime::{CancelToken, ProgressSink, check_cancel, emit_progress};
pub use store::{
    DirLock, is_symlink, lock_dir, now_iso_utc, now_utc_z, pid_alive, pid_start_ticks, read_json,
    read_json_readonly, resolve_schema_path, update_pointer, validate_schema, write_bytes_atomic,
    write_json_atomic, write_json_atomic_with_mode,
};

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::os::unix::fs::PermissionsExt;

    #[test]
    fn canonical_json_matches_python_modes() {
        let v = json!({
            "b": "中文",
            "a": [1, 1.0, 0.00001, 1e16, -0.0],
            "c": {"z": true, "m": null}
        });
        let compact_utf8 = to_canonical_json(&v, CanonicalMode::CompactUtf8);
        assert_eq!(
            compact_utf8,
            r#"{"a":[1,1.0,1e-05,1e+16,-0.0],"b":"中文","c":{"m":null,"z":true}}"#
        );

        let compact_ascii = to_canonical_json(&v, CanonicalMode::CompactAscii);
        assert_eq!(
            compact_ascii,
            r#"{"a":[1,1.0,1e-05,1e+16,-0.0],"b":"\u4e2d\u6587","c":{"m":null,"z":true}}"#
        );

        let spaced = to_canonical_json(&v, CanonicalMode::SpacedUtf8);
        assert_eq!(
            spaced,
            r#"{"a": [1, 1.0, 1e-05, 1e+16, -0.0], "b": "中文", "c": {"m": null, "z": true}}"#
        );
    }

    #[test]
    fn sha1_matches_rfc3174() {
        assert_eq!(sha1_hex(b""), "da39a3ee5e6b4b0d3255bfef95601890afd80709");
        assert_eq!(
            sha1_hex(b"abc"),
            "a9993e364706816aba3e25717850c26c9cd0d89d"
        );
    }

    #[test]
    fn lock_order_enforces_library_before_root_and_non_reentrant() {
        let tmp = tempfile::tempdir().unwrap();
        let root = tmp.path();
        let lib_a = root.join("libraries/v/a");
        let lib_b = root.join("libraries/v/b");

        // Correct order: lib_a -> lib_b -> root
        {
            let _la = lock_dir(&lib_a).unwrap();
            let _lb = lock_dir(&lib_b).unwrap();
            let _lr = lock_dir(root).unwrap();
        }

        // Reentrant fails
        {
            let _la = lock_dir(&lib_a).unwrap();
            let err = lock_dir(&lib_a).err().expect("reentrant must fail");
            assert!(matches!(err, VersionsError::LockViolation(_)));
        }

        // Outer before inner fails
        {
            let _lr = lock_dir(root).unwrap();
            let err = lock_dir(&lib_a).err().expect("outer before inner must fail");
            assert!(matches!(err, VersionsError::LockViolation(_)));
        }

        // Reverse sibling order fails
        {
            let _lb = lock_dir(&lib_b).unwrap();
            let err = lock_dir(&lib_a).err().expect("reverse sibling order must fail");
            assert!(matches!(err, VersionsError::LockViolation(_)));
        }
    }

    #[test]
    fn atomic_write_permissions_and_immutable_guard() {
        let tmp = tempfile::tempdir().unwrap();
        let p = tmp.path().join("delivery_demo.json");
        write_json_atomic(&p, &json!({"ok": true}), true).unwrap();
        let mode = std::fs::metadata(&p).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o644);

        let err = write_json_atomic(&p, &json!({"ok": false}), true).unwrap_err();
        assert!(matches!(err, VersionsError::ImmutableExists(_)));

        let secret = tmp.path().join("agent_config.json");
        write_json_atomic_with_mode(&secret, &json!({"key": "x"}), false, 0o600).unwrap();
        let smode = std::fs::metadata(&secret).unwrap().permissions().mode() & 0o777;
        assert_eq!(smode, 0o600);
    }

    #[test]
    fn schema_validation_uses_repo_schemas() {
        let valid = json!({
            "vendor": "tsmc",
            "library": "stdcell",
            "version": "20260101_v1",
            "version_date": "2026-01-01",
            "directory_mtime": "2026-01-01T00:00:00Z",
            "root": "/raw/tsmc/stdcell/20260101_v1",
            "views": {"LEF": ["lef/a.lef"]}
        });
        validate_schema(&valid, "delivery_minimal").unwrap();

        let invalid = json!({"vendor": "tsmc"});
        assert!(validate_schema(&invalid, "delivery_minimal").is_err());
    }
}
