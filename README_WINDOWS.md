# Windows desktop build and setup

## Recommended: build on GitHub

The receiving Windows PC does **not** need Visual Studio, Rust, Node or Python
when installing a completed package. GitHub's Windows runner builds those parts.

1. Open [the repository's Actions page](https://github.com/kundan-ml/BV-4CAM-APPLICATION/actions).
2. Select **Build unsigned desktop applications**.
3. Open the newest run for branch **release/desktop-2026-10-15**. Pushing this
   branch starts the Windows and Linux jobs automatically. Alternatively choose
   **Run workflow**, select that branch, and start it manually.
4. Wait until **windows x64** succeeds. Open the run's **Artifacts** section and
   download **BV-4CAM-windows-x64-unsigned**.
5. Extract the ZIP on the Windows PC. Run the `*-setup.exe` inside it. This is
   the desktop installer, not the HALCON bridge DLL.

The installer is unsigned, so Windows may display a security warning. Verify
the repository/run and only install your own trusted build. A source push or
queued workflow is not proof that a build succeeded: check the actual job.

No passwords, account database, inspection history or HALCON licence are uploaded
to GitHub or included in Actions artifacts. For automatic status/artifact access
from this development PC, authenticate with `gh auth login -h github.com` or
grant the GitHub connection access to this private repository.

## Configure HALCON on the Windows PC

The Windows desktop now checks `HALCON_ROOT` / `HALCONROOT` and
`HALCON_LICENSE_FILE` on startup. If paths are missing or HALCON reports an
unavailable/expired licence, a **HALCON setup** dialog opens. Browse for the
HALCON 26.05 Progress installation folder and authorised licence file, then choose
**Save & retry**. HALCON, not the file name or a guessed date, validates the licence.
If it is still rejected, the dialog reopens with the reported error. Cancel stops
startup. Install HALCON separately; this dialog does not install or licence it.

Selections persist privately in `data/halcon-setup.json` alongside the app's
configuration, without copying the licence file or replacing history/settings.
Valid receiving-PC environment paths take precedence on the next launch; missing
or invalid environment paths fall back to saved setup. The desktop keeps waiting
while you choose paths instead of timing out. Command-line `--check-config` and
backend-only mode remain noninteractive. The manual configuration below remains
available if needed.

1. Install **HALCON 26.05 Progress x64** and the required Microsoft Visual C++
   x64 runtime. Use a licence authorized for that PC. The supplied evaluation
   licence is not production RT entitlement.
2. Install the generated BV 4CAM setup EXE, then start it once and close the
   configuration-error window if the HALCON paths are not configured yet.
3. Open the app's writable configuration from PowerShell:

   ```powershell
   notepad "$env:LOCALAPPDATA\com.emage.bv4cam\data\config.json"
   ```

4. Update these fields, preserving the rest of the generated JSON. Replace the
   HALCON installation directory with the actual path on this PC:

   ```json
   {
     "halcon_root": "D:/KUNDAN/LS3_BV_4CAM/HALCON_SOFT/HALCON-26.05-Progress",
     "halcon_arch": "x64-win64",
     "halcon_bridge_lib": "halcon/lens_halcon_dsm_bridge.dll",
     "halcon_license_file": "halcon/licenses/license.dat",
     "dsm_algo_dir": "halcon/algorithms"
   }
   ```

5. Place the authorized licence at:

   ```text
   %LOCALAPPDATA%\com.emage.bv4cam\data\halcon\licenses\license.dat
   ```

6. Start BV 4CAM from the Start menu. The desktop app starts the local frontend
   and backend together. Closing the main window stops its owned services.

The matching real Windows bridge DLL and HDevelop procedures are already
included. **Do not copy or rename the Linux `.so` as a `.dll`.** Rebuilding the
HALCON bridge is unnecessary unless its C++/HDevelop interface or HALCON version
changes. HALCON itself is not included in the installer.

## Use your existing local accounts on a fresh Windows installation

The current local Linux account database is:

```text
/media/k/ML-PROJECTS/BV-4CAM-APPLICATION/BV-4CAM-Release/data/storage/application.sqlite3
```

It contains the existing admin/operator accounts with their newly requested
passwords, stored as salted hashes. Transfer this file privately, never through
GitHub. On a **fresh installation only**, with the Windows app closed, place it
at:

```text
%LOCALAPPDATA%\com.emage.bv4cam\data\storage\application.sqlite3
```

Create the `storage` directory if necessary. Do not overwrite an existing
deployment's database: back it up and arrange an account migration instead.
Do not copy a live SQLite database; close the application first. Copy the account
database only, not the Linux machine's HALCON configuration, and do not transfer
`-wal`/`-shm` files from a running database.

You can then sign in through **Switch User** with the local accounts. Ordinary
Administrator retains administrative operations; shared UI adjustment is still
Superuser-only. These two explicitly requested simple local passwords do not
relax the signup/password policy for new users. They are weak passwords: use
only on a trusted, access-controlled deployment.

Without a migrated account database, a clean desktop installation creates
`admin` / `admin123` (Administrator) and `operator` / `operator123` (Operator).
No terminal commands are required. Sign in through **Switch User**. Seeding
occurs only for a completely empty account store; existing accounts and passwords
are never replaced. Shared factory passwords are weak: restrict access to the
workstation. New UI-created accounts still require strong passwords. An admin
can create Operator/Tester accounts through **Switch User → Create User**.
See [KIOSK.md](KIOSK.md) for fullscreen and admin-only exit behavior.
Optional Superuser provisioning remains available through the local terminal
for deployments requiring shared UI-adjustment access (see `README_RELEASE.md`).

## Alternative: build directly on a Windows x64 PC

Use this route only if that build PC has enough disk space for the toolchain.

1. Install **Python 3.12 x64**, **Node.js 22+ x64**, **Visual Studio 2022 Build
   Tools** with **Desktop development with C++** and a Windows SDK, and stable
   **Rust MSVC x64**. Install WebView2 if it is not already available.
2. Open a new PowerShell terminal and confirm the tools:

   ```powershell
   py -3.12 --version
   node -p "process.platform + ' ' + process.arch"
   npm --version
   rustc -vV
   ```

   Node must report `win32 x64`; Rust's host must be
   `x86_64-pc-windows-msvc`.
3. Copy/clone this release source so `scripts`, `FRONTEND`, `BACKEND`, `DESKTOP`
   and `NATIVE` are in the same root directory. From that root:

   ```powershell
   cd D:\BV-4CAM-Release
   py -3.12 scripts/build_desktop.py --target windows
   ```

4. Find the completed installer under:

   ```text
   DESKTOP\src-tauri\target\release\bundle\nsis\*-setup.exe
   ```

   The script builds the production frontend, bundles Node/Python and the
   backend, stages the existing Windows HALCON DLL, and compiles the Tauri
   wrapper/installer. A Linux build directory cannot produce a Windows EXE by
   renaming files.
5. Install, configure HALCON and migrate/provision accounts using the sections
   above. Run a known four-illumination reference lens before production use.

For a separately required bridge rebuild, use the CMake instructions in
`HALCON-EXPORT/README.md` with this Windows machine's HALCON SDK and an MSVC
developer shell. The normal desktop packaging command uses the supplied DLL.
