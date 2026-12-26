use axum::Json;
use axum::extract::{Request, State};
use axum::http::{HeaderMap, Method, StatusCode, header};
use axum::middleware::Next;
use axum::response::{IntoResponse, Response};
use serde_json::json;
use std::collections::BTreeSet;
use std::sync::Arc;
use uuid::Uuid;

#[derive(Debug, Clone)]
pub struct SecurityConfig {
    pub allowed_hosts: BTreeSet<String>,
    pub csrf_token: String,
}

impl SecurityConfig {
    pub fn loopback_default(extra_hosts: impl IntoIterator<Item = String>) -> Self {
        let mut allowed = BTreeSet::new();
        allowed.insert("localhost".to_string());
        allowed.insert("127.0.0.1".to_string());
        allowed.insert("::1".to_string());
        for h in extra_hosts {
            let norm = normalize_host(&h);
            if !norm.is_empty() {
                allowed.insert(norm);
            }
        }
        let token = format!("{}{}", Uuid::new_v4().simple(), Uuid::new_v4().simple());
        Self {
            allowed_hosts: allowed,
            csrf_token: token,
        }
    }

    pub fn is_host_allowed(&self, host_header: &str) -> bool {
        let norm = normalize_host(host_header);
        !norm.is_empty() && self.allowed_hosts.contains(&norm)
    }

    pub fn verify_csrf(&self, candidate: &str) -> bool {
        constant_time_eq(self.csrf_token.as_bytes(), candidate.as_bytes())
    }
}

/// Extract bare lowercase hostname without `:port` and without IPv6 brackets.
pub fn normalize_host(raw: &str) -> String {
    let trimmed = raw.trim().to_ascii_lowercase();
    if trimmed.is_empty() {
        return String::new();
    }
    if let Some(rest) = trimmed.strip_prefix('[') {
        if let Some(end) = rest.find(']') {
            return rest[..end].to_string();
        }
        return String::new();
    }
    match trimmed.rsplit_once(':') {
        Some((host, port)) if port.chars().all(|c| c.is_ascii_digit()) => host.to_string(),
        _ => trimmed,
    }
}

fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (x, y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

fn is_mutating_method(m: &Method) -> bool {
    matches!(*m, Method::POST | Method::PUT | Method::PATCH | Method::DELETE)
}

fn extract_host(headers: &HeaderMap) -> Option<&str> {
    headers.get(header::HOST).and_then(|v| v.to_str().ok())
}

/// Parse simple text fields from an RFC 7578 `multipart/form-data; boundary=...` body.
pub fn parse_multipart_form_fields(content_type: &str, body: &[u8]) -> Vec<(String, String)> {
    let mut boundary = None;
    for part in content_type.split(';').skip(1) {
        let p = part.trim();
        if let Some(rest) = p.strip_prefix("boundary=").or_else(|| p.strip_prefix("BOUNDARY=")) {
            let b = rest.trim().trim_matches('"');
            if !b.is_empty() {
                boundary = Some(b.to_string());
                break;
            }
        }
    }
    let Some(boundary) = boundary else {
        return Vec::new();
    };
    let delim = format!("--{boundary}");
    let text = String::from_utf8_lossy(body);
    let mut fields = Vec::new();
    for chunk in text.split(&delim).skip(1) {
        if chunk.starts_with("--") {
            break;
        }
        let chunk = chunk
            .strip_prefix("\r\n")
            .or_else(|| chunk.strip_prefix('\n'))
            .unwrap_or(chunk);
        let Some((hdrs, val_raw)) = chunk
            .split_once("\r\n\r\n")
            .or_else(|| chunk.split_once("\n\n"))
        else {
            continue;
        };
        let val = val_raw
            .strip_suffix("\r\n")
            .or_else(|| val_raw.strip_suffix('\n'))
            .unwrap_or(val_raw);
        let mut field_name = None;
        for line in hdrs.lines() {
            if line.to_ascii_lowercase().starts_with("content-disposition:") {
                if let Some(pos) = line.find("name=\"") {
                    let after = &line[pos + 6..];
                    if let Some(end) = after.find('"') {
                        field_name = Some(after[..end].to_string());
                    }
                }
            }
        }
        if let Some(name) = field_name {
            fields.push((name, val.to_string()));
        }
    }
    fields
}

pub async fn security_middleware(
    State(security): State<Arc<SecurityConfig>>,
    req: Request,
    next: Next,
) -> Response {
    let host_header = extract_host(req.headers()).unwrap_or("");
    if !security.is_host_allowed(host_header) {
        return (
            StatusCode::FORBIDDEN,
            Json(json!({
                "error": format!("Host header '{host_header}' is not in workbench allowlist"),
                "code": "HOST_FORBIDDEN"
            })),
        )
            .into_response();
    }

    if is_mutating_method(req.method()) {
        let header_token = req
            .headers()
            .get("x-csrf-token")
            .or_else(|| req.headers().get("x-csrf"))
            .and_then(|v| v.to_str().ok())
            .unwrap_or("");
        if security.verify_csrf(header_token) {
            return next.run(req).await;
        }
        let ct_raw = req
            .headers()
            .get(header::CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .to_string();
        let ct_low = ct_raw.to_ascii_lowercase();
        let is_urlencoded = ct_low.starts_with("application/x-www-form-urlencoded");
        let is_multipart = ct_low.starts_with("multipart/form-data");
        let is_json = ct_low.starts_with("application/json");
        if is_urlencoded || is_multipart || is_json {
            let (parts, body) = req.into_parts();
            if let Ok(bytes) = axum::body::to_bytes(body, 2 * 1024 * 1024).await {
                let form_csrf: String = if is_multipart {
                    parse_multipart_form_fields(&ct_raw, &bytes)
                        .into_iter()
                        .find(|(k, _)| k == "csrf" || k == "csrf_token")
                        .map(|(_, v)| v.trim().to_string())
                        .unwrap_or_default()
                } else if is_json {
                    serde_json::from_slice::<serde_json::Value>(&bytes)
                        .ok()
                        .and_then(|v| {
                            v.get("csrf")
                                .or_else(|| v.get("csrf_token"))
                                .and_then(serde_json::Value::as_str)
                                .map(|s| s.trim().to_string())
                        })
                        .unwrap_or_default()
                } else {
                    let form_str = String::from_utf8_lossy(&bytes);
                    form_str
                        .split('&')
                        .filter_map(|pair| pair.split_once('='))
                        .find(|(k, _)| *k == "csrf" || *k == "csrf_token")
                        .map(|(_, v)| v.trim().to_string())
                        .unwrap_or_default()
                };
                if security.verify_csrf(&form_csrf) {
                    let rebuilt = Request::from_parts(parts, axum::body::Body::from(bytes));
                    return next.run(rebuilt).await;
                }
            }
        }
        return (
            StatusCode::FORBIDDEN,
            Json(json!({
                "error": "Missing or invalid X-CSRF-Token header",
                "code": "CSRF_FORBIDDEN"
            })),
        )
            .into_response();
    }

    next.run(req).await
}
