# Linux desktop — local build

The Linux app starts the existing frontend and backend together inside a native
Tauri desktop window. Node and Python are bundled; they are not required on the
machine running this build. HALCON is a separate licensed installation.

On startup, missing/invalid HALCON installation or licence paths open the native
**HALCON setup** popup. Select the runtime folder and authorised licence file,
then **Save and retry**. HALCON itself checks licence validity; an expired or
rejected licence returns to the popup for a replacement. Selections are saved
privately in `data/halcon-setup.json`, without overwriting inspection history.
Cancel stops startup. Source-development launchers use this same recovery flow;
only an explicit developer `--ui-only` option allows preview without ready HALCON.

## Run on this PC

From this release folder:

```sh
./Start-Linux.sh
```

This launches `dist/linux/BV-4CAM-Linux/bv-4cam-desktop` and uses this release's
private `data` folder. Keep the portable application's `lens-service`, `defaults`
and `native` directories beside its main executable. Do not copy only the small
desktop executable to another machine.

The local-only `data/config.json` points to the existing HALCON 26.05 Progress
installation and the supplied **evaluation** licence. It expires on **1 November
2026** and is not a production RT licence. This machine-specific configuration
and the licence are excluded from Git and public installer resources. Before
moving to another PC, configure that PC's HALCON installation and authorized
licence. Never distribute this entire private release folder publicly.

## First sign-in

Fresh desktop installations create the explicitly requested factory accounts:
`admin` / `admin123` (Administrator) and `operator` / `operator123` (Operator).
Sign in through **Switch User**. Accounts are seeded atomically only when the
account store is completely empty; existing accounts/passwords are never reset.
New users created through the UI still require strong passwords. These shared
factory passwords are weak; use only on a trusted, access-controlled workstation.
See [KIOSK.md](KIOSK.md) for fullscreen and admin-only exit behavior.

For optional local Superuser provisioning (UI-adjustment access), close the app
and use an interactive terminal:

```sh
./dist/linux/BV-4CAM-Linux/lens-service \
  --data-dir "$PWD/data" \
  --provision-user kundan \
  --provision-role Superuser
```

Enter a new password twice when prompted. It must have at least eight characters,
uppercase and lowercase letters, a number, and a special symbol. No password is
placed in a command or stored in this document. Launch the app and use **Switch
User** to sign in. Use `--provision-role Administrator` for an ordinary admin.
Only **Superuser** can see or use UI adjustment controls. Ordinary admins retain
their other administrative functions.

## Data and shutdown

- `data/storage` holds this release's inspection history and accounts.
- `data/ui-preferences.json` holds the shared saved interface.
- `data/logs` contains desktop, launcher, frontend and backend logs.
- `data/tmp` holds temporary service extraction when using `Start-Linux.sh`.
- `data/desktop-network.json` preserves the local frontend port/browser-storage
  origin between starts. If that port is occupied, the app reports an error; it
  never kills or takes over an unrelated server.

Closing the main application window stops its owned frontend and backend.
Additional pop-out windows do not launch another backend. Back up the whole
private data directory before upgrading. The original source application and its
existing inspection history have not been modified.

## Installable packages and compatibility

Look under `dist/linux` for the completed DEB/AppImage outputs and checksums.
The portable folder works without installation on this PC. A DEB installs the
app into the system and normally uses a separate per-user data directory; set
`LENS_DATA_DIR` explicitly if you intend to share this release's existing data.
Do not run two instances against the same data directory.

This local build was compiled on **Ubuntu 24.04 x64** and requires **glibc 2.39+**
plus compatible GTK 3/WebKitGTK 4.1 runtime libraries. It is not certified for
Ubuntu 22.04 or every Linux distribution. The provided GitHub workflow builds on
Ubuntu 22.04 for a separate older-baseline package. An AppImage does not eliminate
the host's glibc or HALCON requirements.

For an installed app with no explicit `LENS_DATA_DIR`, data defaults to
`~/.local/share/com.emage.bv4cam/data`. An AppImage can use a sibling `data` folder
when that folder contains `config.json`. The exact data path is recorded in the
desktop/service log. Set `LENS_DATA_DIR` to an absolute path for an unambiguous
deployment.

The fitted dashboard keeps the 1536×864 composition of the current 1080p/125%
design across 720p/1080p/1440p and 100/125/150% scale. Automated layout checks are
not a substitute for final physical-monitor/touch-screen acceptance.

See [README_RELEASE.md](README_RELEASE.md) for rebuilding, Windows packaging and
deployment prerequisites, and [VALIDATION.md](VALIDATION.md) for verification.

## AppImage packaging on a machine without HALCON

The bridge is included, but the separately installed HALCON runtime must remain
external. `scripts/build_desktop.py` configures linuxdeploy to exclude only
`libhalcon*.so*` and `libhdevengine*.so*`. This permits CI packaging without a
HALCON installation and prevents accidentally bundling its runtime from a local
development PC. The receiving PC still needs matching HALCON and a valid licence.
Other missing shared libraries still fail packaging rather than being ignored.
Linux packaging uses verbose output so an underlying linuxdeploy error remains
visible in the Actions log. Windows packaging is not changed by these settings.
