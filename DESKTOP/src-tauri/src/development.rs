//! Debug builds alone may attach to locally managed hot-reload services.

pub fn configuration() -> Result<Option<(String, u16)>, String> {
    #[cfg(not(debug_assertions))]
    {
        Ok(None)
    }
    #[cfg(debug_assertions)]
    {
        let Ok(address) = std::env::var("LENS_DESKTOP_DEV_URL") else {
            return Ok(None);
        };
        let backend = std::env::var("LENS_DESKTOP_DEV_BACKEND_PORT")
            .map_err(|_| "Missing development backend port")?;
        parse(&address, &backend).map(Some)
    }
}

#[cfg(debug_assertions)]
fn parse(address: &str, backend: &str) -> Result<(String, u16), String> {
    let url = tauri::Url::parse(address).map_err(|_| "Invalid development URL")?;
    let port = backend
        .parse::<u16>()
        .map_err(|_| "Invalid development backend port")?;
    if url.scheme() != "http"
        || url.host_str() != Some("127.0.0.1")
        || url.port().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.path() != "/"
        || url.query().is_some()
        || url.fragment().is_some()
        || port == 0
        || url.port() == Some(port)
    {
        return Err(
            "Development preview requires distinct loopback HTTP frontend/backend ports".into(),
        );
    }
    Ok((url.to_string(), port))
}

#[cfg(all(test, debug_assertions))]
mod tests {
    use super::*;

    #[test]
    fn development_preview_is_loopback_only() {
        assert!(parse("http://127.0.0.1:3000", "8000").is_ok());
        for address in [
            "https://example.com",
            "http://localhost:3000",
            "http://127.0.0.1:3000/other",
            "http://user@127.0.0.1:3000",
            "file:///etc/passwd",
            "http://127.0.0.1:3000/?x=1",
        ] {
            assert!(parse(address, "8000").is_err());
        }
        assert!(parse("http://127.0.0.1:3000", "0").is_err());
        assert!(parse("http://127.0.0.1:3000", "3000").is_err());
    }
}
