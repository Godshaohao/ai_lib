//! Single-pass raw-file SHA-256 + magic-byte gzip decompression + strict UTF-8 decoding.

use std::fs;
use std::io::Read;
use std::path::Path;

use flate2::read::MultiGzDecoder;
use qor_versions::sha256_hex;

use crate::error::{FactsError, Result};

/// Read raw file bytes once and compute their full 64-hex SHA-256 digest.
pub fn read_raw_with_sha256(path: &Path) -> Result<(Vec<u8>, String, u64)> {
    let raw = fs::read(path).map_err(|e| FactsError::Io {
        context: format!("读取文件 {}", path.display()),
        source: e,
    })?;
    let raw_size = raw.len() as u64;
    let raw_sha256 = sha256_hex(&raw);
    Ok((raw, raw_sha256, raw_size))
}

/// Transparently decompress gzip (by magic bytes `0x1f 0x8b`) and validate strict UTF-8
/// without lossy replacement from an already-read byte buffer (eliminating double disk reads).
pub fn decode_strict_utf8_bytes(raw: &[u8], label: &str) -> Result<String> {
    if raw.len() >= 2 && raw[0] == 0x1f && raw[1] == 0x8b {
        let mut decoder = MultiGzDecoder::new(raw);
        let mut out = Vec::with_capacity(raw.len().saturating_mul(4));
        decoder
            .read_to_end(&mut out)
            .map_err(|e| FactsError::Parse(format!("[GZIP_INVALID] 解压 gzip {label} 失败: {e}")))?;
        String::from_utf8(out).map_err(|e| {
            let valid_up_to = e.utf8_error().valid_up_to();
            FactsError::Utf8Invalid(format!(
                "[UTF8_INVALID] Non-UTF-8 byte sequence at byte offset {valid_up_to}: {}",
                e.utf8_error()
            ))
        })
    } else {
        std::str::from_utf8(raw)
            .map(ToOwned::to_owned)
            .map_err(|e| {
                FactsError::Utf8Invalid(format!(
                    "[UTF8_INVALID] Non-UTF-8 byte sequence at byte offset {}: {e}",
                    e.valid_up_to()
                ))
            })
    }
}

/// Read raw bytes once, compute raw-file SHA-256, transparently decompress gzip (by magic bytes `0x1f 0x8b`),
/// and validate strict UTF-8 without lossy replacement.
pub fn read_strict_utf8_with_sha256(path: &Path) -> Result<(String, String, u64)> {
    let (raw, raw_sha256, raw_size) = read_raw_with_sha256(path)?;
    let text = decode_strict_utf8_bytes(&raw, &path.display().to_string())?;
    Ok((raw_sha256, text, raw_size))
}
