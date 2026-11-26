use serde::{Deserialize, Serialize};
use std::{
    ffi::OsString,
    fs, io,
    net::TcpListener,
    path::{Path, PathBuf},
};

#[derive(Deserialize, Serialize)]
struct Network {
    frontend_port: u16,
}

pub fn deployment_directory(executable: &Path, appimage: Option<OsString>) -> io::Result<PathBuf> {
    let deployment = appimage
        .map(PathBuf::from)
        .filter(|path| path.is_absolute())
        .unwrap_or_else(|| executable.to_path_buf());
    deployment
        .parent()
        .map(Path::to_path_buf)
        .ok_or_else(|| io::Error::other("Missing executable directory"))
}

pub fn frontend_socket(root: &Path) -> io::Result<TcpListener> {
    let state = root.join("desktop-network.json");
    let port = match fs::read(&state) {
        Ok(bytes) => {
            let saved: Network = serde_json::from_slice(&bytes).map_err(|error| {
                io::Error::new(
                    io::ErrorKind::InvalidData,
                    format!("Invalid {}: {error}", state.display()),
                )
            })?;
            if saved.frontend_port == 0 {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    "Saved desktop frontend port must not be zero",
                ));
            }
            saved.frontend_port
        }
        Err(error) if error.kind() == io::ErrorKind::NotFound => 0,
        Err(error) => return Err(error),
    };
    let socket = socket2::Socket::new(
        socket2::Domain::IPV4,
        socket2::Type::STREAM,
        Some(socket2::Protocol::TCP),
    )?;
    // Like Node/the launcher, allow quick restart after closed connections on
    // Unix. Do not enable SO_REUSEPORT or share a live listener with any process.
    #[cfg(unix)]
    socket.set_reuse_address(true)?;
    socket.bind(&std::net::SocketAddr::from(([127, 0, 0, 1], port)).into()).map_err(|error|
        io::Error::new(error.kind(), format!("Desktop frontend port {port} is unavailable: {error}. Close the application already using it; no existing process was stopped.")))?;
    socket.listen(1)?;
    let socket: TcpListener = socket.into();
    if port == 0 {
        let bytes = serde_json::to_vec_pretty(&Network {
            frontend_port: socket.local_addr()?.port(),
        })?;
        // Only a newly created data directory's state is initialized. Never
        // overwrite user settings or silently change the browser-storage origin.
        use std::io::Write;
        let mut file = fs::OpenOptions::new()
            .create_new(true)
            .write(true)
            .open(state)?;
        file.write_all(&bytes)?;
    }
    Ok(socket)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        collections::HashSet,
        ops::Deref,
        sync::atomic::{AtomicU64, Ordering},
        time::{SystemTime, UNIX_EPOCH},
    };

    static NEXT_DIRECTORY: AtomicU64 = AtomicU64::new(0);

    struct TestDirectory(PathBuf);

    impl Deref for TestDirectory {
        type Target = Path;

        fn deref(&self) -> &Path {
            &self.0
        }
    }

    impl Drop for TestDirectory {
        fn drop(&mut self) {
            // All callers own a newly created directory, never an existing one.
            if let Err(error) = fs::remove_dir_all(&self.0) {
                eprintln!(
                    "Could not remove test directory {}: {error}",
                    self.0.display()
                );
            }
        }
    }

    fn reserve_directory(mut candidate: impl FnMut() -> PathBuf) -> io::Result<TestDirectory> {
        for _ in 0..128 {
            let root = candidate();
            // create_dir_all accepts an existing directory. That let parallel
            // tests share state when Windows returned the same clock tick.
            match fs::create_dir(&root) {
                Ok(()) => return Ok(TestDirectory(root)),
                Err(error) if error.kind() == io::ErrorKind::AlreadyExists => continue,
                Err(error) => return Err(error),
            }
        }
        Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            "Could not allocate a unique test directory",
        ))
    }

    fn temporary_at(timestamp: u128) -> TestDirectory {
        reserve_directory(|| {
            std::env::temp_dir().join(format!(
                "bv4cam-network-{}-{timestamp}-{}",
                std::process::id(),
                NEXT_DIRECTORY.fetch_add(1, Ordering::Relaxed)
            ))
        })
        .expect("Create an exclusively owned temporary test directory")
    }

    fn temporary() -> TestDirectory {
        temporary_at(
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
        )
    }

    #[test]
    fn parallel_test_directories_are_unique_even_with_the_same_clock_tick() {
        let directories: Vec<_> = (0..32)
            .map(|_| std::thread::spawn(|| temporary_at(0)))
            .collect::<Vec<_>>()
            .into_iter()
            .map(|thread| thread.join().unwrap())
            .collect();
        // Keep every directory alive until after the uniqueness assertion.
        let paths: HashSet<_> = directories.iter().map(|root| root.to_path_buf()).collect();
        assert_eq!(paths.len(), directories.len());
        for (index, root) in directories.iter().enumerate() {
            fs::write(root.join("desktop-network.json"), index.to_string()).unwrap();
        }
        for (index, root) in directories.iter().enumerate() {
            assert_eq!(
                fs::read_to_string(root.join("desktop-network.json")).unwrap(),
                index.to_string()
            );
        }
    }

    #[test]
    fn existing_temporary_candidates_are_never_reused_or_modified() {
        let parent = temporary();
        let occupied = parent.join("occupied");
        fs::create_dir(&occupied).unwrap();
        let state = occupied.join("desktop-network.json");
        fs::write(&state, b"preserve existing state").unwrap();
        let fresh = parent.join("fresh");
        let mut attempts = 0;
        let reserved = reserve_directory(|| {
            attempts += 1;
            if attempts == 1 {
                occupied.clone()
            } else {
                fresh.clone()
            }
        })
        .unwrap();
        assert_eq!(attempts, 2);
        assert_eq!(reserved.to_path_buf(), fresh);
        assert_eq!(fs::read(state).unwrap(), b"preserve existing state");
        assert!(!reserved.join("desktop-network.json").exists());
    }

    #[test]
    #[cfg(unix)]
    fn appimage_uses_external_deployment_directory() {
        assert_eq!(
            deployment_directory(
                Path::new("/mount/usr/bin/bv4cam"),
                Some("/release/BV4CAM.AppImage".into())
            )
            .unwrap(),
            PathBuf::from("/release")
        );
        assert_eq!(
            deployment_directory(Path::new("/release/bv4cam"), None).unwrap(),
            PathBuf::from("/release")
        );
    }

    #[test]
    fn frontend_origin_is_stable_and_busy_ports_are_not_taken_over() {
        let root = temporary();
        let first = frontend_socket(&root).unwrap();
        let port = first.local_addr().unwrap().port();
        assert!(frontend_socket(&root).is_err());
        drop(first);
        let second = frontend_socket(&root).unwrap();
        assert_eq!(second.local_addr().unwrap().port(), port);
        drop(second);
    }

    #[test]
    fn invalid_saved_settings_are_not_replaced() {
        let root = temporary();
        fs::write(root.join("desktop-network.json"), b"{\"frontend_port\":0}").unwrap();
        assert!(frontend_socket(&root).is_err());
        assert_eq!(
            fs::read(root.join("desktop-network.json")).unwrap(),
            b"{\"frontend_port\":0}"
        );
    }
}
