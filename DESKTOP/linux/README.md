# BV 4CAM — Linux portable application

This build targets Ubuntu 24.04 x64 / glibc 2.39+ with GTK 3 and WebKitGTK 4.1.
Python and Node are included. Install HALCON 26.05 Progress separately and use a
licence authorized for this machine. No HALCON runtime or licence is included
in this distributable.

1. Extract the entire folder onto a writable drive. Keep all files together.
2. Run `./Start-Linux.sh` once, then close the configuration error window. It
   creates `data/config.json` without overwriting existing configuration.
3. Set `halcon_root` in that JSON to the installed HALCON directory. Put the
   authorized licence at `data/halcon/licenses/license.dat` (or set
   `halcon_license_file` to its actual path). Leave the generated Linux bridge
   and algorithm paths in place.
4. Before signing in, create your initial account in an interactive terminal:

   ```sh
   ./lens-service --data-dir "$PWD/data" --provision-user owner --provision-role Superuser
   ```

   The password is requested securely twice, not supplied in a command. For an
   ordinary administrator use `--provision-role Administrator` instead. Only
   Superuser can adjust the interface; ordinary administrators retain their
   other administrative functions.
5. Start `./Start-Linux.sh` and sign in using **Switch User**.

Closing the main window stops its owned local frontend/backend. History,
accounts, settings and temporary extraction stay in `data`. Back up that
private folder before updating; do not distribute it with this clean package.
Linux manuals and Focus PDF reports download for viewing in your PDF app.
This package does not certify hardware integration or production inference.
