#![forbid(unsafe_code)]

use std::env;
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};

pub fn discount_rate(tier: &str) -> f64 {
    match tier.to_ascii_lowercase().as_str() {
        "gold" => 0.15,
        "silver" => 0.10,
        _ => 0.0,
    }
}

pub fn round2(v: f64) -> f64 {
    (v * 100.0).round() / 100.0
}

pub fn quote_json(amount: f64, tier: &str) -> String {
    let normalized = tier.to_ascii_lowercase();
    let discount = round2(amount * discount_rate(&normalized));
    let total = round2(amount - discount);
    format!(
        "{{\"amount\":{:.2},\"tier\":\"{}\",\"discount\":{:.2},\"total\":{:.2},\"runtime\":\"rust-static\"}}",
        amount, normalized, discount, total
    )
}

fn parse_query(query: &str, key: &str) -> Option<String> {
    for pair in query.split('&') {
        if let Some((k, v)) = pair.split_once('=') {
            if k == key {
                return Some(v.to_string());
            }
        }
    }
    None
}

fn write_json(stream: &mut TcpStream, status: &str, body: &str) {
    let resp = format!(
        "HTTP/1.1 {}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
        status,
        body.len(),
        body
    );
    let _ = stream.write_all(resp.as_bytes());
}

fn handle_client(mut stream: TcpStream) {
    let mut buf = [0u8; 4096];
    let n = match stream.read(&mut buf) {
        Ok(n) if n > 0 => n,
        _ => return,
    };
    let req = String::from_utf8_lossy(&buf[..n]);
    let first_line = req.lines().next().unwrap_or("");
    let target = first_line.split_whitespace().nth(1).unwrap_or("/");
    let (path, query) = target.split_once('?').unwrap_or((target, ""));

    match path {
        "/health" => write_json(&mut stream, "200 OK", "{\"status\":\"ok\",\"runtime\":\"rust-static\"}"),
        "/api/v1/quote" => {
            let amount: f64 = parse_query(query, "amount")
                .and_then(|s| s.parse().ok())
                .unwrap_or(0.0);
            if amount < 0.0 {
                write_json(&mut stream, "400 Bad Request", "{\"error\":\"amount must be >= 0\"}");
                return;
            }
            let tier = parse_query(query, "tier").unwrap_or_else(|| "standard".to_string());
            write_json(&mut stream, "200 OK", &quote_json(amount, &tier));
        }
        _ => write_json(&mut stream, "404 Not Found", "{\"error\":\"not found\"}"),
    }
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() >= 4 && args[1] == "--quote" {
        let amount: f64 = args[2].parse().expect("valid numeric amount");
        println!("{}", quote_json(amount, &args[3]));
        return;
    }

    let port = env::var("PORT").unwrap_or_else(|_| "8080".to_string());
    let addr = format!("0.0.0.0:{}", port);
    let listener = TcpListener::bind(&addr).expect("bind failed");
    println!("rust-quote-app (static Rust, no VM runtime) listening on {}", addr);
    for stream in listener.incoming().flatten() {
        handle_client(stream);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn gold_discount_matches_legacy() {
        assert_eq!(
            quote_json(100.0, "gold"),
            "{\"amount\":100.00,\"tier\":\"gold\",\"discount\":15.00,\"total\":85.00,\"runtime\":\"rust-static\"}"
        );
    }

    #[test]
    fn silver_discount_matches_legacy() {
        assert_eq!(
            quote_json(200.0, "silver"),
            "{\"amount\":200.00,\"tier\":\"silver\",\"discount\":20.00,\"total\":180.00,\"runtime\":\"rust-static\"}"
        );
    }

    #[test]
    fn standard_has_no_discount() {
        assert_eq!(
            quote_json(50.0, "standard"),
            "{\"amount\":50.00,\"tier\":\"standard\",\"discount\":0.00,\"total\":50.00,\"runtime\":\"rust-static\"}"
        );
    }
}
