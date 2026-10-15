#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod viewport;

use serde::Deserialize;
use std::{
    fs::{self, OpenOptions},
    io,
    net::TcpListener,
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex,
    },
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use tauri::{Manager, WebviewUrl, WebviewWindow, WebviewWindowBuilder};

#[derive(Default)]
struct Services {
    child: Mutex<Option<Child>>,
    stopping: AtomicBool,
}

#[derive(Deserialize)]
struct Ready {
    pid: u32,
    url: String,
}

fn io_error(message: impl Into<String>) -> io::Error {
    io::Error::other(message.into())
}

fn copy_missing(source: &Path, destination: &Path) -> io::Result<()> {
    if source.is_symlink() {
        return Err(io_error("Bundle resources must not be symlinks"));
    }
    if source.is_dir() {
        fs::create_dir_all(destination)?;
        for entry in fs::read_dir(source)? {
            let entry = entry?;
            copy_missing(&entry.path(), &destination.join(entry.file_name()))?;
        }
    } else if source.is_file() {
        match OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(destination)
        {
            Ok(mut output) => {
                io::copy(&mut fs::File::open(source)?, &mut output)?;
            }
            Err(error) if error.kind() == io::ErrorKind::AlreadyExists => {}
            Err(error) => return Err(error),
        }
    }
    Ok(())
}

fn data_directory(app: &tauri::AppHandle) -> Result<PathBuf, Box<dyn std::error::Error>> {
    let executable = std::env::current_exe()?;
    let beside = executable
        .parent()
        .ok_or("Missing executable directory")?
        .join("data");
    let root = match std::env::var_os("LENS_DATA_DIR") {
        Some(value) => {
            let path = PathBuf::from(value);
            if path.is_absolute() {
                path
            } else {
                executable.parent().unwrap().join(path)
            }
        }
        None if beside.join("config.json").is_file() => beside,
        None => app.path().app_local_data_dir()?.join("data"),
    };
    let new = !root.exists();
    fs::create_dir_all(&root)?;
    #[cfg(unix)]
    if new {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&root, fs::Permissions::from_mode(0o700))?;
    }
    #[cfg(not(unix))]
    let _ = new;
    let resources = app.path().resource_dir()?;
    let defaults = resources.join("defaults");
    if !defaults.is_dir() {
        return Err("Packaged default configuration is missing".into());
    }
    copy_missing(&defaults, &root)?;
    fs::create_dir_all(root.join("halcon"))?;
    copy_missing(&resources.join("native"), &root.join("halcon"))?;
    fs::create_dir_all(root.join("logs"))?;
    Ok(root)
}

fn service_executable(app: &tauri::AppHandle) -> io::Result<PathBuf> {
    let name = if cfg!(windows) {
        "lens-service.exe"
    } else {
        "lens-service"
    };
    let executable = std::env::current_exe()?;
    let beside = executable
        .parent()
        .ok_or_else(|| io_error("Missing executable directory"))?
        .join(name);
    if beside.is_file() {
        return Ok(beside);
    }
    let resource = app
        .path()
        .resource_dir()
        .map_err(|e| io_error(e.to_string()))?
        .join(name);
    if resource.is_file() {
        return Ok(resource);
    }
    #[cfg(debug_assertions)]
    {
        let triple = if cfg!(windows) {
            "x86_64-pc-windows-msvc.exe"
        } else {
            "x86_64-unknown-linux-gnu"
        };
        let development = Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("binaries")
            .join(format!("lens-service-{triple}"));
        if development.is_file() {
            return Ok(development);
        }
    }
    Err(io_error(
        "Packaged inspection service is missing. Build using scripts/build_desktop.py.",
    ))
}

fn start_services(
    app: &tauri::AppHandle,
    services: &Arc<Services>,
) -> Result<String, Box<dyn std::error::Error>> {
    let root = data_directory(app)?;
    // Desktop instances own private loopback ports; never stop a service occupying a user's configured port.
    let backend_socket = TcpListener::bind(("127.0.0.1", 0))?;
    let frontend_socket = TcpListener::bind(("127.0.0.1", 0))?;
    let backend_port = backend_socket.local_addr()?.port();
    let frontend_port = frontend_socket.local_addr()?.port();
    let expected_url = format!("http://127.0.0.1:{frontend_port}");
    let nonce = SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos();
    let ready_file = root
        .join("logs")
        .join(format!("desktop-ready-{}-{nonce}.json", std::process::id()));
    let log = OpenOptions::new()
        .create(true)
        .append(true)
        .open(root.join("logs/desktop.log"))?;
    let mut command = Command::new(service_executable(app)?);
    command
        .args(["--no-browser", "--desktop-managed", "--data-dir"])
        .arg(&root)
        .arg("--ready-file")
        .arg(&ready_file)
        .env("APP_HOST", "127.0.0.1")
        .env("FRONTEND_HOST", "127.0.0.1")
        .env("APP_PORT", backend_port.to_string())
        .env("FRONTEND_PORT", frontend_port.to_string())
        .env("FRONTEND_ENABLED", "true")
        .env("FRONTEND_OPEN_BROWSER", "false")
        .env("CORS_ORIGINS", &expected_url)
        .stdin(Stdio::piped())
        .stdout(log.try_clone()?)
        .stderr(log)
        .current_dir(&root);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000); // CREATE_NO_WINDOW; provisioning uses the separate console service.
    }
    drop(backend_socket);
    drop(frontend_socket);
    let mut guard = services
        .child
        .lock()
        .map_err(|_| io_error("Service lock poisoned"))?;
    if services.stopping.load(Ordering::Acquire) {
        return Err("Desktop closed during startup".into());
    }
    let child = command.spawn()?;
    let child_pid = child.id();
    *guard = Some(child);
    drop(guard);
    let deadline = Instant::now() + Duration::from_secs(330);
    while Instant::now() < deadline {
        if services.stopping.load(Ordering::Acquire) {
            return Err("Desktop closed during startup".into());
        }
        let mut guard = services
            .child
            .lock()
            .map_err(|_| io_error("Service lock poisoned"))?;
        if let Some(child) = guard.as_mut() {
            if let Some(status) = child.try_wait()? {
                return Err(format!(
                    "Inspection service stopped ({status}). Check {}",
                    root.join("logs").display()
                )
                .into());
            }
        }
        drop(guard);
        if let Ok(bytes) = fs::read(&ready_file) {
            if let Ok(ready) = serde_json::from_slice::<Ready>(&bytes) {
                if ready.pid == child_pid && ready.url == expected_url {
                    fs::remove_file(&ready_file)?;
                    return Ok(expected_url);
                }
            }
        }
        thread::sleep(Duration::from_millis(120));
    }
    Err(format!("Startup timed out. Check {}", root.join("logs").display()).into())
}

fn fit(window: &WebviewWindow) {
    if let (Ok(size), Ok(dpi)) = (window.inner_size(), window.scale_factor()) {
        if let Some(zoom) = viewport::fit_zoom(size.width, size.height, dpi) {
            let _ = window.set_zoom(zoom);
        }
    }
}

fn stop_services(services: &Services) {
    // Closing the pipe runs the launcher's normal cross-platform cleanup, including Node and API children.
    let mut child = services
        .child
        .lock()
        .ok()
        .and_then(|mut guard| guard.take());
    if let Some(child) = child.as_mut() {
        drop(child.stdin.take());
        let deadline = Instant::now() + Duration::from_secs(40);
        while Instant::now() < deadline {
            if child.try_wait().ok().flatten().is_some() {
                return;
            }
            thread::sleep(Duration::from_millis(100));
        }
        let _ = child.kill();
        let _ = child.wait();
    }
}

fn shutdown(app: tauri::AppHandle) {
    let services = app.state::<Arc<Services>>().inner().clone();
    if services.stopping.swap(true, Ordering::AcqRel) {
        return;
    }
    thread::spawn(move || {
        stop_services(&services);
        app.exit(0);
    });
}

fn show_error(app: &tauri::AppHandle, error: &str) {
    if let Some(window) = app.get_webview_window("startup") {
        let safe = serde_json::to_string(error).unwrap_or_else(|_| "\"Startup failed\"".into());
        let _ = window.eval(format!("window.__startupError={safe};if(window.showStartupError)window.showStartupError(window.__startupError)").as_str());
    }
}

fn open_workspace(app: &tauri::AppHandle, address: &str) -> tauri::Result<()> {
    let url: tauri::Url = address.parse().expect("Owned loopback URL");
    let origin = url.origin();
    let popup_origin = origin.clone();
    let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::External(url))
        .title("BV 4CAM · Lens Inspection")
        .inner_size(1536.0, 864.0)
        .min_inner_size(640.0, 360.0)
        .maximized(true)
        .visible(false)
        .zoom_hotkeys_enabled(false)
        .disable_drag_drop_handler()
        .on_navigation(move |target| target.origin() == origin || target.scheme() == "blob")
        .on_new_window(move |target, _features| {
            if target.origin() == popup_origin || target.scheme() == "blob" {
                tauri::webview::NewWindowResponse::Allow
            } else {
                tauri::webview::NewWindowResponse::Deny
            }
        })
        .on_page_load(|window, payload| {
            if matches!(payload.event(), tauri::webview::PageLoadEvent::Finished) {
                fit(&window);
                let _ = window.show();
                if let Some(startup) = window.app_handle().get_webview_window("startup") {
                    let _ = startup.destroy();
                }
            }
        })
        .build()?;
    fit(&window);
    Ok(())
}

fn main() {
    let services = Arc::new(Services::default());
    let state = services.clone();
    let application = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            if let Some(window) = app
                .get_webview_window("main")
                .or_else(|| app.get_webview_window("startup"))
            {
                let _ = window.unminimize();
                let _ = window.show();
                let _ = window.set_focus();
            }
        }))
        .manage(state)
        .setup(move |app| {
            let handle = app.handle().clone();
            let worker = services.clone();
            thread::spawn(move || {
                match start_services(&handle, &worker) {
                    Ok(address) => {
                        if let Err(error) = open_workspace(&handle, &address) {
                            show_error(&handle, &error.to_string());
                            stop_services(&worker);
                        }
                    }
                    Err(error) => {
                        show_error(&handle, &error.to_string());
                        stop_services(&worker);
                    }
                }
                while !worker.stopping.load(Ordering::Acquire) {
                    thread::sleep(Duration::from_millis(500));
                    let exited = worker
                        .child
                        .lock()
                        .ok()
                        .and_then(|mut guard| {
                            guard
                                .as_mut()
                                .and_then(|child| child.try_wait().ok().flatten())
                        })
                        .is_some();
                    if exited {
                        shutdown(handle.clone());
                        break;
                    }
                }
            });
            Ok(())
        })
        .on_window_event(|window, event| {
            let primary = window.label() == "main" || window.label() == "startup";
            match event {
                tauri::WindowEvent::CloseRequested { api, .. } if primary => {
                    api.prevent_close();
                    shutdown(window.app_handle().clone());
                }
                tauri::WindowEvent::Resized(_) | tauri::WindowEvent::ScaleFactorChanged { .. }
                    if window.label() == "main" =>
                {
                    if let Some(webview) = window.app_handle().get_webview_window("main") {
                        fit(&webview);
                    }
                }
                _ => {}
            }
        })
        .build(tauri::generate_context!())
        .expect("Unable to initialize BV 4CAM desktop");
    application.run(|app, event| {
        if let tauri::RunEvent::ExitRequested { api, .. } = event {
            if !app
                .state::<Arc<Services>>()
                .stopping
                .load(Ordering::Acquire)
            {
                api.prevent_exit();
                shutdown(app.clone());
            }
        }
    });
}
