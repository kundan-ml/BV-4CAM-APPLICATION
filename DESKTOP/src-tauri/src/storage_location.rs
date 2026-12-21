//! Only a small locator lives in OS app-data; workstation data lives in the chosen root.
use std::{
    fs,
    io::{self, Write},
    path::{Path, PathBuf},
    process::Command,
};

pub fn read_location(path: &Path) -> io::Result<PathBuf> {
    let bytes = fs::read(path)?;
    let text = if bytes.starts_with(&[0xff, 0xfe]) {
        if bytes.len() % 2 != 0 {
            return Err(io::Error::other("Invalid storage locator encoding"));
        }
        let units: Vec<u16> = bytes[2..]
            .chunks_exact(2)
            .map(|pair| u16::from_le_bytes([pair[0], pair[1]]))
            .collect();
        String::from_utf16(&units).map_err(io::Error::other)?
    } else {
        String::from_utf8(bytes).map_err(io::Error::other)?
    };
    let root = PathBuf::from(text.trim());
    if !root.is_absolute() {
        return Err(io::Error::other(
            "The saved storage location must be absolute",
        ));
    }
    // Never silently fall back to another drive if the configured one is offline.
    if !root.is_dir() {
        return Err(io::Error::other(format!(
            "Storage folder is unavailable: {}. Reconnect its drive before starting.",
            root.display()
        )));
    }
    Ok(root)
}

pub fn resolve(
    metadata: &Path,
    legacy: &Path,
    choose: impl FnOnce() -> io::Result<PathBuf>,
) -> io::Result<PathBuf> {
    let locator = metadata.join("storage-location.txt");
    match read_location(&locator) {
        Ok(root) => return Ok(root),
        Err(error) if error.kind() == io::ErrorKind::NotFound && !locator.exists() => {}
        Err(error) => return Err(error),
    }
    let root = if legacy.join("config.json").is_file() {
        legacy.to_path_buf()
    } else {
        choose()?
    };
    if !root.is_absolute() {
        return Err(io::Error::other(
            "Choose an absolute workstation data folder",
        ));
    }
    let fresh = !root.exists();
    fs::create_dir_all(&root)?;
    #[cfg(unix)]
    if fresh {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&root, fs::Permissions::from_mode(0o700))?;
    }
    #[cfg(not(unix))]
    let _ = fresh;
    fs::create_dir_all(metadata)?;
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(locator)?;
    file.write_all(&[0xff, 0xfe])?;
    for unit in root.to_string_lossy().encode_utf16() {
        file.write_all(&unit.to_le_bytes())?;
    }
    file.sync_all()?;
    Ok(root)
}

pub fn choose_directory() -> io::Result<PathBuf> {
    choose_folder("BV 4CAM — Choose workstation data storage")?.ok_or_else(|| {
        io::Error::other("Storage selection cancelled. No workstation services started.")
    })
}

pub fn choose_dataset_directory() -> io::Result<Option<PathBuf>> {
    choose_folder("BV 4CAM — Choose an inspection image folder")
}

fn choose_folder(title: &str) -> io::Result<Option<PathBuf>> {
    #[cfg(windows)]
    let output = {
        use std::os::windows::process::CommandExt;
        Command::new("powershell.exe").args(["-NoProfile", "-STA", "-Command",
            "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[System.Text.UTF8Encoding]::new(); Add-Type -AssemblyName System.Windows.Forms; $dialog=New-Object System.Windows.Forms.FolderBrowserDialog; $dialog.Description=$env:BV4CAM_FOLDER_TITLE; $dialog.RootFolder=[Environment+SpecialFolder]::MyComputer; if($dialog.ShowDialog() -ne [System.Windows.Forms.DialogResult]::OK){exit 2}; [Console]::Write($dialog.SelectedPath)"])
            .env("BV4CAM_FOLDER_TITLE", title)
            .creation_flags(0x08000000).output()?
    };
    #[cfg(not(windows))]
    let output = Command::new("zenity")
        .args([
            "--file-selection",
            "--directory",
        ])
        .arg(format!("--title={title}"))
        .output()
        .map_err(|error| {
            io::Error::other(format!(
                "Cannot open the storage picker. Install zenity or set LENS_DATA_DIR: {error}"
            ))
        })?;
    if output.status.code() == Some(if cfg!(windows) { 2 } else { 1 }) {
        return Ok(None);
    }
    if !output.status.success() {
        return Err(io::Error::other("Could not open the native folder picker"));
    }
    Ok(Some(PathBuf::from(
        String::from_utf8(output.stdout)
            .map_err(io::Error::other)?
            .trim(),
    )))
}

#[cfg(test)]
mod tests {
    use super::*;
    fn temporary() -> PathBuf {
        static NEXT: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
        let root = std::env::temp_dir().join(format!(
            "bv4cam-storage-{}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos(),
            NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        root
    }
    #[test]
    fn selection_is_persisted_and_never_requested_again() {
        let base = temporary();
        let metadata = base.join("metadata");
        let root = base.join("chosen");
        assert_eq!(
            resolve(&metadata, &base.join("legacy"), || Ok(root.clone())).unwrap(),
            root
        );
        assert_eq!(
            resolve(&metadata, &base.join("legacy"), || panic!(
                "Do not ask again"
            ))
            .unwrap(),
            root
        );
        fs::remove_dir(&root).unwrap();
        assert!(resolve(&metadata, &base.join("legacy"), || panic!(
            "Do not change drive"
        ))
        .is_err());
        fs::remove_dir_all(base).unwrap();
    }
    #[test]
    fn existing_legacy_data_is_preserved() {
        let base = temporary();
        let legacy = base.join("data");
        fs::create_dir(&legacy).unwrap();
        fs::write(legacy.join("config.json"), b"{}").unwrap();
        assert_eq!(
            resolve(&base.join("metadata"), &legacy, || panic!(
                "Keep legacy data"
            ))
            .unwrap(),
            legacy
        );
        fs::remove_dir_all(base).unwrap();
    }
    #[test]
    fn relative_or_malformed_locator_fails_closed() {
        let base = temporary();
        let locator = base.join("storage-location.txt");
        fs::write(&locator, b"relative/path").unwrap();
        assert!(read_location(&locator).is_err());
        fs::write(&locator, [0xff, 0xfe, 0x11]).unwrap();
        assert!(read_location(&locator).is_err());
        fs::remove_dir_all(base).unwrap();
    }
}
