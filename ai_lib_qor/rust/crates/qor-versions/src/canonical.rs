//! Python-exact Canonical JSON serialization & SHA-256 / SHA-1 digest helpers.
//!
//! Guarantees 100% byte-for-byte parity with Python `json.dumps` modes used across `ai_lib_qor`:
//! - `CanonicalMode::CompactUtf8`: `json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(',', ':'))`
//! - `CanonicalMode::CompactAscii`: `json.dumps(v, ensure_ascii=True, sort_keys=True, separators=(',', ':'))`
//! - `CanonicalMode::SpacedUtf8`: `json.dumps(v, ensure_ascii=False, sort_keys=True)`
//! - `CanonicalMode::PrettyUtf8`: `json.dumps(v, ensure_ascii=False, indent=2) + "\n"`

use serde_json::{Number, Value};
use sha2::{Digest, Sha256};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum CanonicalMode {
    /// `json.dumps(v, ensure_ascii=False, sort_keys=True, separators=(',', ':'))`
    CompactUtf8,
    /// `json.dumps(v, ensure_ascii=True, sort_keys=True, separators=(',', ':'))`
    CompactAscii,
    /// `json.dumps(v, ensure_ascii=False, sort_keys=True)` (uses `", "` and `": "`)
    SpacedUtf8,
    /// `json.dumps(v, ensure_ascii=False, indent=2) + "\n"` (matches `versions/store.py:_payload`)
    PrettyUtf8,
}

pub fn to_canonical_json(value: &Value, mode: CanonicalMode) -> String {
    let mut out = String::with_capacity(256);
    match mode {
        CanonicalMode::CompactUtf8 => write_value(value, &mut out, false, false, None, 0, true),
        CanonicalMode::CompactAscii => write_value(value, &mut out, true, false, None, 0, true),
        CanonicalMode::SpacedUtf8 => write_value(value, &mut out, false, true, None, 0, true),
        CanonicalMode::PrettyUtf8 => {
            write_value(value, &mut out, false, true, Some(2), 0, false);
            out.push('\n');
        }
    }
    out
}

pub fn canonical_sha256_hex(value: &Value, mode: CanonicalMode) -> String {
    let text = to_canonical_json(value, mode);
    sha256_hex(text.as_bytes())
}

pub fn sha256_hex(bytes: &[u8]) -> String {
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    bytes_to_lower_hex(&hasher.finalize())
}

/// Pure-Rust RFC 3174 SHA-1 hex digest (used exclusively to match Python `_safe_version_token`
/// when a delivery version token exceeds `max_len`, without pulling an unapproved crate).
pub fn sha1_hex(data: &[u8]) -> String {
    let mut h0: u32 = 0x6745_2301;
    let mut h1: u32 = 0xEFCD_AB89;
    let mut h2: u32 = 0x98BA_DCFE;
    let mut h3: u32 = 0x1032_5476;
    let mut h4: u32 = 0xC3D2_E1F0;

    let bit_len = (data.len() as u64).wrapping_mul(8);
    let mut msg = Vec::with_capacity(data.len() + 72);
    msg.extend_from_slice(data);
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_be_bytes());

    let mut w = [0u32; 80];
    for chunk in msg.chunks_exact(64) {
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                chunk[4 * i],
                chunk[4 * i + 1],
                chunk[4 * i + 2],
                chunk[4 * i + 3],
            ]);
        }
        for i in 16..80 {
            w[i] = (w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]).rotate_left(1);
        }

        let (mut a, mut b, mut c, mut d, mut e) = (h0, h1, h2, h3, h4);
        for (i, &wi) in w.iter().enumerate() {
            let (f, k) = match i {
                0..=19 => ((b & c) | ((!b) & d), 0x5A82_7999u32),
                20..=39 => (b ^ c ^ d, 0x6ED9_EBA1u32),
                40..=59 => ((b & c) | (b & d) | (c & d), 0x8F1B_BCDC),
                _ => (b ^ c ^ d, 0xCA62_C1D6),
            };
            let temp = a
                .rotate_left(5)
                .wrapping_add(f)
                .wrapping_add(e)
                .wrapping_add(k)
                .wrapping_add(wi);
            e = d;
            d = c;
            c = b.rotate_left(30);
            b = a;
            a = temp;
        }
        h0 = h0.wrapping_add(a);
        h1 = h1.wrapping_add(b);
        h2 = h2.wrapping_add(c);
        h3 = h3.wrapping_add(d);
        h4 = h4.wrapping_add(e);
    }

    let mut out = [0u8; 20];
    out[0..4].copy_from_slice(&h0.to_be_bytes());
    out[4..8].copy_from_slice(&h1.to_be_bytes());
    out[8..12].copy_from_slice(&h2.to_be_bytes());
    out[12..16].copy_from_slice(&h3.to_be_bytes());
    out[16..20].copy_from_slice(&h4.to_be_bytes());
    bytes_to_lower_hex(&out)
}

pub fn bytes_to_lower_hex(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut s = String::with_capacity(bytes.len() * 2);
    for &b in bytes {
        s.push(HEX[(b >> 4) as usize] as char);
        s.push(HEX[(b & 0x0f) as usize] as char);
    }
    s
}

fn write_value(
    value: &Value,
    out: &mut String,
    ensure_ascii: bool,
    spaced: bool,
    indent: Option<usize>,
    depth: usize,
    sort_keys: bool,
) {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(true) => out.push_str("true"),
        Value::Bool(false) => out.push_str("false"),
        Value::Number(n) => write_python_number(n, out),
        Value::String(s) => write_python_string(s, out, ensure_ascii),
        Value::Array(items) => {
            if items.is_empty() {
                out.push_str("[]");
                return;
            }
            out.push('[');
            for (idx, item) in items.iter().enumerate() {
                if idx > 0 {
                    out.push(',');
                    if indent.is_none() && spaced {
                        out.push(' ');
                    }
                }
                if let Some(step) = indent {
                    out.push('\n');
                    push_spaces(out, (depth + 1) * step);
                }
                write_value(item, out, ensure_ascii, spaced, indent, depth + 1, sort_keys);
            }
            if let Some(step) = indent {
                out.push('\n');
                push_spaces(out, depth * step);
            }
            out.push(']');
        }
        Value::Object(map) => {
            if map.is_empty() {
                out.push_str("{}");
                return;
            }
            out.push('{');
            // serde_json::Map defaults to BTreeMap (lexicographical key order), matching Python sort_keys=True.
            // We sort explicitly when `sort_keys` is true as defense-in-depth if any downstream feature flips map order.
            let mut entries: Vec<(&String, &Value)> = map.iter().collect();
            if sort_keys {
                entries.sort_by(|a, b| a.0.cmp(b.0));
            }
            for (idx, (k, v)) in entries.into_iter().enumerate() {
                if idx > 0 {
                    out.push(',');
                    if indent.is_none() && spaced {
                        out.push(' ');
                    }
                }
                if let Some(step) = indent {
                    out.push('\n');
                    push_spaces(out, (depth + 1) * step);
                }
                write_python_string(k, out, ensure_ascii);
                if spaced {
                    out.push_str(": ");
                } else {
                    out.push(':');
                }
                write_value(v, out, ensure_ascii, spaced, indent, depth + 1, sort_keys);
            }
            if let Some(step) = indent {
                out.push('\n');
                push_spaces(out, depth * step);
            }
            out.push('}');
        }
    }
}

fn push_spaces(out: &mut String, count: usize) {
    for _ in 0..count {
        out.push(' ');
    }
}

fn write_python_string(s: &str, out: &mut String, ensure_ascii: bool) {
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\u{08}' => out.push_str("\\b"),
            '\u{0C}' => out.push_str("\\f"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                use std::fmt::Write as _;
                let _ = write!(out, "\\u{:04x}", c as u32);
            }
            c if ensure_ascii && (c as u32) > 0x7F => {
                use std::fmt::Write as _;
                let code = c as u32;
                if code <= 0xFFFF {
                    let _ = write!(out, "\\u{:04x}", code);
                } else {
                    let adj = code - 0x1_0000;
                    let high = 0xD800 + (adj >> 10);
                    let low = 0xDC00 + (adj & 0x3FF);
                    let _ = write!(out, "\\u{:04x}\\u{:04x}", high, low);
                }
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

/// Format JSON number identically to CPython `json.dumps`:
/// - Integers stay decimal integers
/// - Floats match Python `repr(float)` scientific thresholds (`< 1e-4` or `>= 1e16`),
///   explicit sign + at least 2 exponent digits (`1e-05`, `1e+16`), and trailing `.0` for integral floats.
fn write_python_number(n: &Number, out: &mut String) {
    if let Some(i) = n.as_i64() {
        out.push_str(&i.to_string());
        return;
    }
    if let Some(u) = n.as_u64() {
        out.push_str(&u.to_string());
        return;
    }
    if let Some(f) = n.as_f64() {
        out.push_str(&format_python_float(f));
        return;
    }
    out.push_str(&n.to_string());
}

pub fn format_python_float(f: f64) -> String {
    if f == 0.0 {
        return if f.is_sign_negative() {
            "-0.0".to_string()
        } else {
            "0.0".to_string()
        };
    }
    let abs = f.abs();
    // Use Rust shortest representation from serde_json/ryu via Debug/Display, then align sci notation to CPython.
    let neg = f.is_sign_negative();
    // Obtain shortest significant digits via scientific representation from serde_json / std.
    let raw = serde_json::to_string(&Number::from_f64(abs).expect("finite float")).unwrap();
    // Extract mantissa digits and base-10 exponent from `raw`.
    let (digits, exp) = parse_decimal_sci(&raw);

    let mut result = String::new();
    if neg {
        result.push('-');
    }

    // CPython uses scientific notation when exp < -4 or exp >= 16 (where value = d0.d1... * 10^exp).
    if !(-4..16).contains(&exp) {
        result.push(digits.as_bytes()[0] as char);
        if digits.len() > 1 {
            result.push('.');
            result.push_str(&digits[1..]);
        }
        result.push('e');
        if exp >= 0 {
            result.push('+');
            result.push_str(&format!("{:02}", exp));
        } else {
            result.push('-');
            result.push_str(&format!("{:02}", -exp));
        }
    } else if exp >= 0 {
        let int_digits = (exp as usize) + 1;
        if int_digits >= digits.len() {
            result.push_str(&digits);
            for _ in 0..(int_digits - digits.len()) {
                result.push('0');
            }
            result.push_str(".0");
        } else {
            result.push_str(&digits[..int_digits]);
            result.push('.');
            result.push_str(&digits[int_digits..]);
        }
    } else {
        result.push_str("0.");
        for _ in 0..((-exp - 1) as usize) {
            result.push('0');
        }
        result.push_str(&digits);
    }
    result
}

fn parse_decimal_sci(s: &str) -> (String, i32) {
    let (mantissa, exp_part) = match s.find(['e', 'E']) {
        Some(idx) => (&s[..idx], s[idx + 1..].parse::<i32>().unwrap_or(0)),
        None => (s, 0),
    };
    let (digits_raw, dot_shift) = match mantissa.find('.') {
        Some(idx) => {
            let mut d = String::with_capacity(mantissa.len() - 1);
            d.push_str(&mantissa[..idx]);
            d.push_str(&mantissa[idx + 1..]);
            (d, idx as i32 - 1)
        }
        None => (mantissa.to_string(), mantissa.len() as i32 - 1),
    };
    let leading_zeros = digits_raw.bytes().take_while(|&b| b == b'0').count();
    let trimmed_leading = &digits_raw[leading_zeros..];
    let trimmed = trimmed_leading.trim_end_matches('0');
    if trimmed.is_empty() {
        return ("0".to_string(), 0);
    }
    let exp = exp_part + dot_shift - (leading_zeros as i32);
    (trimmed.to_string(), exp)
}
