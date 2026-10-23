# Desktop workstation mode

Applies to rebuilt Windows and Linux Tauri desktop packages, not a browser tab.

## Initial accounts

On the first desktop launch, an empty SQLite account store receives these
deployment-owner-requested accounts in one transaction:

| Username | Initial password | Role |
| --- | --- | --- |
| admin | admin123 | Administrator |
| operator | operator123 | Operator |

Passwords are stored as independently salted PBKDF2 hashes. No private development
database or inspection history is included in the installer. Existing stores,
even ones with only disabled accounts, are never backfilled, reset or promoted.
The factory credential exception is limited to desktop initialization: ordinary
signup and local account provisioning still enforce the existing password policy.
These are weak shared credentials, explicitly requested for this deployment;
restrict physical and network access. They are not suitable for a public service.

## Startup and exit

The loading/recovery window stays cancellable before successful startup. The
running workspace opens fullscreen without title-bar close/minimize/maximize
controls. A new desktop launch starts logged out; a persisted admin session does
not silently grant exit permission after restart.

Operator, Tester, Service and signed-out users cannot activate Exit or Close
Application. Use Switch User to sign in as Administrator (or Superuser), then
choose Exit/Close Application and confirm. The native shell independently checks
the current session with its own loopback backend before stopping its owned
services. A missing, unavailable or malformed permission response denies exit.
The application does not trust a role string supplied by webview JavaScript.
Closing a secondary pop-out only closes that pop-out, not the workstation.

## Keyboard boundary — important

Within application webviews, Ctrl/Alt/Meta shortcut combinations, Escape, F1–F12
and the context menu are suppressed. Native main-window close requests (including
Alt+F4 where delivered by the OS) do not close the workstation. Shift remains
available for typing uppercase/symbols and normal form navigation.

This is **application-level kiosk behavior**, not an OS security boundary. It
does not globally disable Windows/Super keys, Alt+Tab, secure attention sequences,
task managers, window-manager shortcuts, process termination, session logout or
power controls. A webview cannot reliably block those across Windows, X11 and
Wayland. No system-wide keyboard hook or machine policy is installed. For a
dedicated locked-down terminal, a machine administrator must configure a supported
OS kiosk session and retain a separate maintenance/recovery method. Test the
physical monitor, keyboard and touch input on each target workstation.
