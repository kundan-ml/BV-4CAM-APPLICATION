//! Fail-closed exit permission from the owned loopback API, not webview state.
use serde::Deserialize;
use std::io::{Read, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpStream};
use std::time::Duration;

#[derive(Deserialize)]
struct Session {
    logged_in: bool,
    role: String,
}

fn administrator_response(response: &[u8]) -> bool {
    let Some(split) = response.windows(4).position(|part| part == b"\r\n\r\n") else {
        return false;
    };
    let header = String::from_utf8_lossy(&response[..split]);
    if !matches!(
        header.lines().next(),
        Some("HTTP/1.1 200 OK" | "HTTP/1.0 200 OK")
    ) {
        return false;
    }
    serde_json::from_slice::<Session>(&response[split + 4..])
        .map(|session| {
            session.logged_in && matches!(session.role.as_str(), "Administrator" | "Superuser")
        })
        .unwrap_or(false)
}

pub fn administrator_signed_in(port: u16, ticket: &str) -> bool {
    if port == 0 {
        return false;
    }
    if ticket.len() < 32
        || ticket.len() > 256
        || !ticket
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || byte == b'-' || byte == b'_')
    {
        return false;
    }
    let address = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
    let Ok(mut stream) = TcpStream::connect_timeout(&address, Duration::from_secs(2)) else {
        return false;
    };
    if stream.set_read_timeout(Some(Duration::from_secs(2))).is_err()
        || stream.set_write_timeout(Some(Duration::from_secs(2))).is_err()
        || stream.write_all(format!("POST /api/v1/auth/desktop-exit/validate HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nAuthorization: Bearer {ticket}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").as_bytes()).is_err()
    {
        return false;
    }
    let mut response = Vec::new();
    if stream.take(8193).read_to_end(&mut response).is_err() || response.len() > 8192 {
        return false;
    }
    administrator_response(&response)
}

pub const SHORTCUT_GUARD: &str = r#"
// Only the application webview is affected: no global keyboard hooks.
window.addEventListener('keydown', (event) => {
  const target = event.target;
  const editable = target instanceof HTMLTextAreaElement ||
    (target instanceof HTMLInputElement && /^(?:text|search|url|password|email|tel|number)$/.test(target.type)) ||
    (target instanceof HTMLElement && target.isContentEditable);
  if (editable && !event.altKey && (event.ctrlKey || event.metaKey) &&
      (!event.shiftKey || /^v$/i.test(event.key)) &&
      /^(?:a|c|v|x)$/i.test(event.key)) return;
  if (event.ctrlKey || event.altKey || event.metaKey || event.key === 'Escape' || /^F(?:[1-9]|1[0-2])$/.test(event.key)) {
    event.preventDefault();
    event.stopImmediatePropagation();
  }
}, true);
window.addEventListener('contextmenu', event => event.preventDefault(), true);
"#;

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    #[test]
    fn exit_permission_is_admin_only_and_fail_closed() {
        for role in ["Operator", "Tester", "Service", "NoUser", "Unknown"] {
            let response =
                format!("HTTP/1.1 200 OK\r\n\r\n{{\"logged_in\":true,\"role\":\"{role}\"}}");
            assert!(!administrator_response(response.as_bytes()));
        }
        for role in ["Administrator", "Superuser"] {
            let response =
                format!("HTTP/1.1 200 OK\r\n\r\n{{\"logged_in\":true,\"role\":\"{role}\"}}");
            assert!(administrator_response(response.as_bytes()));
        }
        for response in [
            "",
            "HTTP/1.1 200 OK\r\n\r\n{}",
            "HTTP/1.1 200 OK\r\n\r\n{\"logged_in\":false,\"role\":\"Administrator\"}",
            "HTTP/1.1 401 Unauthorized\r\n\r\n{\"logged_in\":true,\"role\":\"Administrator\"}",
        ] {
            assert!(!administrator_response(response.as_bytes()));
        }
        assert!(!administrator_signed_in(0, ""));
    }

    #[test]
    fn permission_queries_owned_loopback_service() {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap();
        let port = listener.local_addr().unwrap().port();
        let worker = std::thread::spawn(move || {
            let (mut stream, _) = listener.accept().unwrap();
            stream
                .set_read_timeout(Some(Duration::from_secs(2)))
                .unwrap();
            let mut request = Vec::new();
            while !request.ends_with(b"\r\n\r\n") {
                let mut byte = [0];
                stream.read_exact(&mut byte).unwrap();
                request.push(byte[0]);
                assert!(request.len() < 1024);
            }
            assert!(String::from_utf8_lossy(&request)
                .starts_with("POST /api/v1/auth/desktop-exit/validate HTTP/1.0"));
            assert!(String::from_utf8_lossy(&request)
                .contains("Authorization: Bearer audit_ticket_012345678901234567890123456789"));
            stream.write_all(b"HTTP/1.0 200 OK\r\nConnection: close\r\n\r\n{\"logged_in\":true,\"role\":\"Administrator\"}").unwrap();
        });
        assert!(administrator_signed_in(
            port,
            "audit_ticket_012345678901234567890123456789"
        ));
        worker.join().unwrap();
    }
}
