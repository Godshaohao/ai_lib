//! Single-pass raw-file SHA-256 + magic-byte gzip decompression + strict UTF-8 decoding.

use std::fs;
use std::io::Read;
use std::path::Path;

use flate2::read::MultiGzDecoder;
use qor_versions::sha256_hex;

use crate::error::{FactsError, Result};

/// Read raw bytes once, compute raw-file SHA-256, transparently decompress gzip (by magic bytes `0x1f 0x8b`),
/// and validate strict UTF-8 without lossy replacement.
pub fn read_strict_utf8_with_sha256(path: &Path) -> Result<(String, String, u64)> {
    let raw = fs::read(path).map_err(|e| FactsError::Io {
        context: format!("读取文件 {}", path.display()),
        source: e,
    })?;
    let raw_size = raw.len() as u64;
    let raw_sha256 = sha256_hex(&raw);

    let plain = if raw.len() >= 2 && raw[0] == 0x1f && raw[1] == 0x8b {
        let mut decoder = MultiGzDecoder::new(&raw[..]);
        let mut out = Vec::with_capacity(raw.len().saturating_mul(4));
        decoder
            .read_to_end(&mut out)
            .map_err(|e| FactsError::Parse(format!("[GZIP_INVALID] 解压 gzip {} 失败: {e}", path.display())))?;
        out
    } else {
        raw
    };

    let text = String::from_utf8(plain).map_err(|e| {
        let valid_up_to = e.utf8_error().valid_up_to();
        FactsError::Utf8Invalid(format!(
            "[UTF8_INVALID] Non-UTF-8 byte sequence at byte offset {valid_up_to}: {}",
            e.utf8_error()
        ))
    })?;

    Ok((raw_sha256, text, raw_size))
}
