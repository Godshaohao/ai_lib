//! Pure-Rust implementation of Python `fnmatch.fnmatchcase` / `fnmatch.fnmatch` (POSIX).
//! Supports `*`, `?`, `[seq]`, `[!seq]`, ranges `[a-z]`.

pub fn fnmatch(name: &str, pattern: &str) -> bool {
    let n: Vec<char> = name.chars().collect();
    let p: Vec<char> = pattern.chars().collect();
    fnmatch_slice(&n, &p)
}

fn fnmatch_slice(name: &[char], pat: &[char]) -> bool {
    let (mut ni, mut pi) = (0usize, 0usize);
    let mut star_pi: Option<usize> = None;
    let mut star_ni: usize = 0;

    while ni < name.len() {
        if pi < pat.len() {
            match pat[pi] {
                '*' => {
                    star_pi = Some(pi);
                    pi += 1;
                    star_ni = ni;
                    continue;
                }
                '?' => {
                    pi += 1;
                    ni += 1;
                    continue;
                }
                '[' => {
                    if let Some((matched, next_pi)) = match_bracket(name[ni], &pat[pi + 1..]) {
                        if matched {
                            pi += 1 + next_pi;
                            ni += 1;
                            continue;
                        }
                    } else if name[ni] == '[' {
                        // Unclosed `[` is matched literally in Python fnmatch.
                        pi += 1;
                        ni += 1;
                        continue;
                    }
                }
                c if c == name[ni] => {
                    pi += 1;
                    ni += 1;
                    continue;
                }
                _ => {}
            }
        }
        if let Some(sp) = star_pi {
            pi = sp + 1;
            star_ni += 1;
            ni = star_ni;
        } else {
            return false;
        }
    }

    while pi < pat.len() && pat[pi] == '*' {
        pi += 1;
    }
    pi == pat.len()
}

/// Parse `[...]` after the opening `[`. Returns `Some((matched, consumed_after_open_bracket))`
/// or `None` if no closing `]` exists.
fn match_bracket(ch: char, rest: &[char]) -> Option<(bool, usize)> {
    let mut idx = 0usize;
    let mut negated = false;
    if idx < rest.len() && rest[idx] == '!' {
        negated = true;
        idx += 1;
    }
    if idx < rest.len() && rest[idx] == ']' {
        // Leading `]` is literal inside bracket expression.
        idx += 1;
    }
    let close = (idx..rest.len()).find(|&i| rest[i] == ']')?;
    let body_start = if negated { 1 } else { 0 };
    let body = &rest[body_start..close];
    let mut found = false;
    let mut i = 0usize;
    while i < body.len() {
        if i + 2 < body.len() && body[i + 1] == '-' {
            if body[i] <= ch && ch <= body[i + 2] {
                found = true;
            }
            i += 3;
        } else {
            if body[i] == ch {
                found = true;
            }
            i += 1;
        }
    }
    Some((if negated { !found } else { found }, close + 1))
}
