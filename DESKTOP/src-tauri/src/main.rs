#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod development;
mod kiosk;
mod storage_location;
mod viewport;
mod workspace;

use serde::Deserialize;
use std::{
    fs::{self, OpenOptions},
    io::{self, Write},
    net::TcpListener,
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicBool, AtomicU16, AtomicU64, Ordering},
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
    backend_port: AtomicU16,
    exit_pending: AtomicBool,
    folder_picker_open: AtomicBool,
    development: AtomicBool,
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

fn resource_directory(app: &tauri::AppHandle) -> Result<PathBuf, Box<dyn std::error::Error>> {
    let packaged = app.path().resource_dir()?;
    if packaged.join("defaults/config.json").is_file() {
        return Ok(packaged);
    }
    // A portable folder (and a custom CARGO_TARGET_DIR) is not a system DEB
    // installation. Support its explicit adjacent resource trees as well.
    let executable = std::env::current_exe()?;
    let beside = executable.parent().ok_or("Missing executable directory")?;
    if beside.join("defaults/config.json").is_file() && beside.join("native").is_dir() {
        return Ok(beside.to_path_buf());
    }
    Err("Packaged default configuration is missing".into())
}

fn data_directory(app: &tauri::AppHandle) -> Result<PathBuf, Box<dyn std::error::Error>> {
    let executable = std::env::current_exe()?;
    let directory = workspace::deployment_directory(&executable, std::env::var_os("APPIMAGE"))?;
    let beside = directory.join("data");
    let root = match std::env::var_os("LENS_DATA_DIR") {
        Some(value) => {
            let path = PathBuf::from(value);
            if path.is_absolute() {
                path
            } else {
                directory.join(path)
            }
        }
        None if beside.join("config.json").is_file() => beside,
        None => {
            let metadata = app.path().app_local_data_dir()?;
            storage_location::resolve(
                &metadata,
                &metadata.join("data"),
                storage_location::choose_directory,
            )?
        }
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
    let resources = resource_directory(app)?;
    let defaults = resources.join("defaults");
    if !defaults.is_dir() {
        return Err("Packaged default configuration is missing".into());
    }
    copy_missing(&defaults, &root)?;
    // Seed fresh stations only. Preserve existing settings and existing exports.
    let machine_settings = root.join("storage/system_settings.json");
    if !machine_settings.exists() {
        fs::create_dir_all(root.join("storage"))?;
        let contents = serde_json::to_vec_pretty(&serde_json::json!({"output_directory": root}))?;
        let mut file = OpenOptions::new().write(true).create_new(true).open(machine_settings)?;
        file.write_all(&contents)?;
        file.sync_all()?;
    }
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
    // Keep the frontend origin stable across launches so existing browser-local
    // canvas zoom/pan and viewer preferences survive a desktop restart.
    let frontend_socket = workspace::frontend_socket(&root)?;
    let backend_port = backend_socket.local_addr()?.port();
    services.backend_port.store(backend_port, Ordering::Release);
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
        .env(
            "LENS_NATIVE_WORKER_DIR",
            resource_directory(app)?.join("halcon-worker"),
        )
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
    *guard = Some(child);
    drop(guard);
    let mut deadline = Instant::now() + Duration::from_secs(330);
    while Instant::now() < deadline {
        // The owner is choosing runtime/licence paths, not a hung service.
        // Child exit and desktop-close checks below remain active throughout.
        if ready_file
            .with_file_name(format!(
                "{}.setup",
                ready_file.file_name().unwrap().to_string_lossy()
            ))
            .is_file()
        {
            deadline = Instant::now() + Duration::from_secs(330);
        }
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
                // PyInstaller one-file uses a supervisor plus a Python worker;
                // the worker's PID is not Command::spawn's supervisor PID.
                // This private, unique, exclusive-create handshake and the
                // exact owned URL identify our launch; try_wait above also
                // confirms its supervisor is still alive.
                if ready.pid != 0 && ready.url == expected_url {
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

fn request_admin_shutdown(app: tauri::AppHandle, ticket: String) {
    let services = app.state::<Arc<Services>>().inner().clone();
    if services.exit_pending.swap(true, Ordering::AcqRel) {
        return;
    }
    thread::spawn(move || {
        if kiosk::administrator_signed_in(services.backend_port.load(Ordering::Acquire), &ticket) {
            shutdown(app);
        } else {
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.eval("alert('Sign in as an administrator through Switch User before closing the workstation.');");
            }
            services.exit_pending.store(false, Ordering::Release);
        }
    });
}

fn allowed_popup(target: &tauri::Url, origin: &str) -> bool {
    target.origin().ascii_serialization() == origin
        || target.as_str().starts_with(&format!("blob:{origin}/"))
        || target.as_str() == "about:blank"
}

fn desktop_script(main_window: bool) -> String {
    let platform = if cfg!(target_os = "linux") {
        "linux"
    } else {
        "windows"
    };
    let shortcuts = if cfg!(debug_assertions) && std::env::var_os("LENS_DESKTOP_DEV_URL").is_some()
    {
        ""
    } else {
        kiosk::SHORTCUT_GUARD
    };
    let close = if main_window {
        r#"window.close=async()=>{try{const r=await fetch('/api/backend/auth/desktop-exit-ticket',{method:'POST',credentials:'same-origin'});if(!r.ok)throw new Error('Sign in as an administrator through Switch User before closing the workstation.');const value=await r.json();window.location.href='bv4cam-close://window/?ticket='+encodeURIComponent(value.ticket);}catch(error){alert(error.message||'Unable to verify exit permission.');}};"#
    } else {
        "window.close=()=>{window.location.href='bv4cam-close://window/'};"
    };
    format!("Object.defineProperty(window,'__BV4CAM_DESKTOP_PLATFORM__',{{value:'{platform}'}});Object.defineProperty(window,'__BV4CAM_DESKTOP_TOOLS__',{{value:{main_window}}});{close}{shortcuts}")
}

fn close_request(url: &tauri::Url) -> bool {
    url.scheme() == "bv4cam-close" && url.host_str() == Some("window")
}

fn workspace_action(url: &tauri::Url) -> Option<&str> {
    if url.scheme() != "bv4cam-desktop" || url.path() != "/" || url.query().is_some()
        || url.fragment().is_some() || !url.username().is_empty() || url.password().is_some()
        || url.port().is_some()
    {
        return None;
    }
    match url.host_str() {
        Some(action @ ("minimize" | "dataset-folder")) => Some(action),
        _ => None,
    }
}

fn open_dataset_folder(app: tauri::AppHandle) {
    let services = app.state::<Arc<Services>>().inner().clone();
    if services.folder_picker_open.swap(true, Ordering::AcqRel) {
        return;
    }
    thread::spawn(move || {
        let detail = match storage_location::choose_dataset_directory() {
            Ok(path) => serde_json::json!({ "path": path }),
            Err(error) => serde_json::json!({ "error": error.to_string() }),
        };
        services.folder_picker_open.store(false, Ordering::Release);
        if let Some(window) = app.get_webview_window("main") {
            let _ = window.eval(format!(
                "window.dispatchEvent(new CustomEvent('bv4cam-dataset-folder',{{detail:{detail}}}));"
            ));
        }
    });
}

fn record_download(webview: tauri::Webview, event: tauri::webview::DownloadEvent<'_>) -> bool {
    if let tauri::webview::DownloadEvent::Requested { destination, .. } = event {
        let services = webview.app_handle().state::<Arc<Services>>();
        let port = services.backend_port.load(Ordering::Acquire);
        return match workspace::download_destination(port, destination) {
            Ok(Some(path)) => {
                *destination = path;
                true
            }
            Ok(None) => true,
            Err(error) => {
                if let Ok(root) = data_directory(webview.app_handle()) {
                    if let Ok(mut log) = OpenOptions::new()
                        .create(true)
                        .append(true)
                        .open(root.join("logs/desktop.log"))
                    {
                        let _ = writeln!(log, "Download failed: {error}");
                    }
                }
                false
            }
        };
    }
    if let tauri::webview::DownloadEvent::Finished { path, success, .. } = event {
        if let Ok(root) = data_directory(webview.app_handle()) {
            if let Ok(mut log) = OpenOptions::new()
                .create(true)
                .append(true)
                .open(root.join("logs/desktop.log"))
            {
                let _ = writeln!(
                    log,
                    "Download {}: {}",
                    if success { "completed" } else { "failed" },
                    path.as_deref()
                        .map(|p| p.display().to_string())
                        .unwrap_or_else(|| "No file written".into())
                );
            }
        }
    }
    true
}

fn open_popup(
    app: &tauri::AppHandle,
    origin: String,
    target: tauri::Url,
    features: tauri::webview::NewWindowFeatures,
) -> tauri::webview::NewWindowResponse<tauri::Wry> {
    if !allowed_popup(&target, &origin) {
        return tauri::webview::NewWindowResponse::Deny;
    }
    static NEXT_POPUP: AtomicU64 = AtomicU64::new(1);
    let label = format!("popup-{}", NEXT_POPUP.fetch_add(1, Ordering::Relaxed));
    let next_app = app.clone();
    let next_origin = origin.clone();
    let close_app = app.clone();
    let close_label = label.clone();
    // window_features preserves window.opener and the shared WebView2/WebKit
    // environment. UI Studio keeps its own responsive sizing, not the main fit.
    match WebviewWindowBuilder::new(app, label, WebviewUrl::External(target))
        .title("BV 4CAM")
        .inner_size(960.0, 800.0)
        .window_features(features)
        .initialization_script(desktop_script(false))
        .disable_drag_drop_handler()
        .on_navigation(move |url| {
            if close_request(url) {
                if let Some(window) = close_app.get_webview_window(&close_label) {
                    let _ = window.destroy();
                }
                return false;
            }
            allowed_popup(url, &origin)
        })
        .on_new_window(move |url, features| {
            open_popup(&next_app, next_origin.clone(), url, features)
        })
        .on_document_title_changed(|window, title| {
            let _ = window.set_title(&title);
        })
        .on_download(record_download)
        .build()
    {
        Ok(window) => tauri::webview::NewWindowResponse::Create { window },
        Err(error) => {
            show_error(app, &format!("Could not open pop-out window: {error}"));
            tauri::webview::NewWindowResponse::Deny
        }
    }
}

fn open_workspace(app: &tauri::AppHandle, address: &str) -> tauri::Result<()> {
    let development = app
        .state::<Arc<Services>>()
        .development
        .load(Ordering::Acquire);
    let url: tauri::Url = address.parse().expect("Owned loopback URL");
    let origin = url.origin().ascii_serialization();
    let popup_origin = origin.clone();
    let popup_app = app.clone();
    let close_app = app.clone();
    let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::External(url))
        .title(if development {
            "BV 4CAM · Development"
        } else {
            "BV 4CAM · Lens Inspection"
        })
        .inner_size(1536.0, 864.0)
        .min_inner_size(640.0, 360.0)
        .fullscreen(!development)
        .decorations(development)
        .closable(development)
        .minimizable(true)
        .maximizable(development)
        .visible(false)
        .zoom_hotkeys_enabled(false)
        .initialization_script(desktop_script(true))
        .disable_drag_drop_handler()
        .on_navigation(move |target| {
            match workspace_action(target) {
                Some("minimize") => {
                    if let Some(window) = close_app.get_webview_window("main") {
                        let _ = window.minimize();
                    }
                    return false;
                }
                Some("dataset-folder") => {
                    open_dataset_folder(close_app.clone());
                    return false;
                }
                _ => {}
            }
            if close_request(target) {
                if development {
                    shutdown(close_app.clone());
                } else {
                    let ticket = target
                        .query_pairs()
                        .find(|(key, _)| key == "ticket")
                        .map(|(_, value)| value.into_owned())
                        .unwrap_or_default();
                    request_admin_shutdown(close_app.clone(), ticket);
                }
                return false;
            }
            allowed_popup(target, &origin) && target.as_str() != "about:blank"
        })
        .on_new_window(move |target, features| {
            open_popup(&popup_app, popup_origin.clone(), target, features)
        })
        .on_download(record_download)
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
            if let Some((address, backend_port)) = development::configuration().map_err(io_error)? {
                worker.development.store(true, Ordering::Release);
                worker.backend_port.store(backend_port, Ordering::Release);
                open_workspace(&handle, &address)?;
                return Ok(());
            }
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
                    // Startup remains cancellable; the running workspace can
                    // only exit through its explicit, verified admin action.
                    if window.label() == "startup"
                        || window
                            .state::<Arc<Services>>()
                            .development
                            .load(Ordering::Acquire)
                    {
                        shutdown(window.app_handle().clone());
                    }
                }
                tauri::WindowEvent::Destroyed if window.label() == "main" => {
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
                if app.get_webview_window("main").is_none()
                    || app
                        .state::<Arc<Services>>()
                        .development
                        .load(Ordering::Acquire)
                {
                    shutdown(app.clone());
                }
            }
        }
    });
}

#[cfg(test)]
mod navigation_tests {
    use super::*;

    #[test]
    fn popouts_preserve_local_blank_and_blob_workflows_without_external_navigation() {
        let origin = "http://127.0.0.1:43210";
        for url in [
            "about:blank",
            "http://127.0.0.1:43210/ui-studio",
            "blob:http://127.0.0.1:43210/test-id",
        ] {
            assert!(allowed_popup(&url.parse().unwrap(), origin));
        }
        for url in [
            "https://example.com",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "http://127.0.0.1:43211",
            "blob:https://example.com/id",
        ] {
            assert!(!allowed_popup(&url.parse().unwrap(), origin));
        }
    }

    #[test]
    fn native_close_bridge_accepts_only_the_dedicated_window_action() {
        assert!(close_request(&"bv4cam-close://window/".parse().unwrap()));
        assert!(!close_request(&"https://window/".parse().unwrap()));
        assert!(!close_request(&"bv4cam-close://other/".parse().unwrap()));
    }

    #[test]
    fn workspace_actions_accept_only_named_native_controls() {
        for action in ["minimize", "dataset-folder"] {
            let url = format!("bv4cam-desktop://{action}/").parse().unwrap();
            assert_eq!(workspace_action(&url), Some(action));
        }
        for url in ["https://minimize/", "bv4cam-desktop://unknown/", "bv4cam-desktop://dataset-folder/C:", "bv4cam-desktop://minimize/?redirect=1"] {
            assert_eq!(workspace_action(&url.parse().unwrap()), None);
        }
    }
}
