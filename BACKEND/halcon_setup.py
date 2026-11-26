"""Private HALCON machine setup; never copy or inspect licence contents."""
from __future__ import annotations

import base64
import json
import os
import subprocess
import tempfile
from pathlib import Path

from app.core.runtime_paths import data_directory


def valid_root(path: Path) -> bool:
    return runtime_arch(path) is not None


def configuration_errors(config) -> list[str]:
    """Path validation only; actual licence validity belongs to HALCON health."""
    errors = []
    root = config.halcon_root_path
    if root is None:
        errors.append("HALCON installation path is not set. Select the installed HALCON folder.")
    elif not valid_root(root):
        errors.append(f"HALCON installation is missing or does not contain the required runtime libraries: {root}")
    try:
        licence = config.license_path
    except ValueError as error:
        errors.append(str(error))
    else:
        if licence is None:
            errors.append("HALCON licence file path is not set. Select an authorised .dat or .lic file.")
        elif not licence.is_file():
            errors.append(f"HALCON licence file is missing: {licence}")
    return errors


def setup_message(details: str) -> str:
    if "2042" in details or "expired" in details.lower():
        return "HALCON licence has expired. Select a renewed authorised licence file, then Save and retry.\n" + details
    return details


def runtime_arch(path: Path) -> str | None:
    if all((path / "bin/x64-win64" / name).is_file()
           for name in ("halcon.dll", "halconcpp.dll", "hdevenginecpp.dll")):
        return "x64-win64"
    folder = path / "lib/x64-linux"
    if all(any(p.is_file() for p in folder.glob(name + ".so*"))
           for name in ("libhalcon", "libhalconcpp", "libhdevenginecpp")):
        return "x64-linux"
    return None


def apply_saved_setup() -> None:
    """Keep an explicit local popup selection ahead of inherited SDK defaults.

    This private file is never shipped in an installer. Missing/moved selections
    fall back to the receiving PC environment, without modifying global vars.
    """
    path = data_directory() / "halcon-setup.json"
    try:
        saved = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if not isinstance(saved, dict):
            saved = {}
    except (OSError, ValueError):
        saved = {}
    root = next(
        (value for value in (
            saved.get("halcon_root"), os.environ.get("HALCON_ROOT"), os.environ.get("HALCONROOT")
        ) if isinstance(value, str) and value.strip() and valid_root(Path(value))),
        None,
    )
    if root:
        os.environ.update(
            HALCON_ROOT=root, HALCONROOT=root, HALCONARCH=runtime_arch(Path(root))
        )
    licence = next(
        (value for value in (
            saved.get("halcon_license_file"), os.environ.get("HALCON_LICENSE_FILE")
        ) if isinstance(value, str) and value.strip() and Path(value).is_file()),
        None,
    )
    if licence:
        os.environ["HALCON_LICENSE_FILE"] = licence


def save_setup(root: str, licence: str) -> None:
    runtime = Path(root).expanduser().resolve()
    license_file = Path(licence).expanduser().resolve()
    if not valid_root(runtime):
        raise ValueError("Choose the HALCON installation folder containing its runtime libraries (bin/x64-win64 or lib/x64-linux).")
    if not license_file.is_file():
        raise ValueError("Choose an existing HALCON licence file.")
    target = data_directory() / "halcon-setup.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    values = {"halcon_root": str(runtime), "halcon_license_file": str(license_file)}
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent,
                                     prefix="halcon-setup-", suffix=".tmp", delete=False) as output:
        temporary = Path(output.name)
        json.dump(values, output, indent=2)
    try:
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    os.environ.update(HALCON_ROOT=str(runtime), HALCONROOT=str(runtime),
                      HALCON_LICENSE_FILE=str(license_file), HALCONARCH=runtime_arch(runtime))


def tkinter_setup(root: str, licence: str, details: str) -> bool:
    """Bundled cross-platform fallback; no browser, network or backend required."""
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    window = tk.Tk()
    window.title("BV 4CAM | HALCON setup")
    window.geometry("740x520")
    window.minsize(700, 500)
    window.attributes("-topmost", True)
    frame = ttk.Frame(window, padding=24)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(0, weight=1)
    ttk.Label(frame, text="Connect your inspection runtime", font=("Arial", 17, "bold")).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 12))
    ttk.Label(frame, text="Select your HALCON installation and a valid licence for this workstation.", wraplength=600).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 16))
    runtime = tk.StringVar(value=root)
    license_file = tk.StringVar(value=licence)

    def browse(variable, directory=False):
        selected = (filedialog.askdirectory(parent=window, title="HALCON installation") if directory
                    else filedialog.askopenfilename(parent=window, title="Select replacement HALCON licence", filetypes=[("HALCON licence", "*.dat *.lic"), ("All files", "*")]))
        if selected:
            variable.set(selected)

    for row, label, variable, directory in ((2, "HALCON installation folder", runtime, True), (4, "Licence file (or replacement for expired licence)", license_file, False)):
        ttk.Label(frame, text=label).grid(row=row, column=0, columnspan=2, sticky="w", pady=(8, 4))
        ttk.Entry(frame, textvariable=variable).grid(row=row + 1, column=0, sticky="ew", ipady=5)
        ttk.Button(frame, text="Browse…", command=lambda v=variable, d=directory: browse(v, d)).grid(row=row + 1, column=1, padx=(10, 0))
    ttk.Label(frame, text=details[:500], wraplength=600, foreground="#b42318").grid(row=6, column=0, columnspan=2, sticky="w", pady=16)
    accepted = False

    def save():
        nonlocal accepted
        try:
            save_setup(runtime.get(), license_file.get())
        except (ValueError, OSError) as error:
            messagebox.showerror("Check HALCON setup", str(error), parent=window)
            return
        accepted = True
        window.destroy()

    buttons = ttk.Frame(frame)
    buttons.grid(row=7, column=0, columnspan=2, sticky="e")
    ttk.Button(buttons, text="Cancel", command=window.destroy).pack(side="left", padx=8)
    ttk.Button(buttons, text="Save and retry", command=save).pack(side="left")
    window.mainloop()
    return accepted


# Built-in Windows Forms avoids introducing Tk or another GUI dependency into
# the frozen service. User paths travel as JSON stdin, never interpolated code.
WINDOWS_DIALOG = r'''
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$inputData = [Console]::In.ReadToEnd() | ConvertFrom-Json
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()
$form = New-Object System.Windows.Forms.Form
$form.Text = 'BV 4CAM | HALCON setup'
$form.ClientSize = New-Object System.Drawing.Size(660,390)
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.MinimizeBox = $false
$form.TopMost = $true
$form.BackColor = [System.Drawing.ColorTranslator]::FromHtml('#171b22')
$form.ForeColor = [System.Drawing.Color]::WhiteSmoke
$form.Font = New-Object System.Drawing.Font('Segoe UI',10)
function Label($text,$x,$y,$w,$h) {
    $control = New-Object System.Windows.Forms.Label
    $control.Text=$text; $control.SetBounds($x,$y,$w,$h)
    $form.Controls.Add($control)
}
Label 'Connect your inspection runtime' 24 20 610 32
Label 'Select HALCON 26.05 Progress x64 and an authorised licence for this PC.' 24 56 610 42
Label 'HALCON installation folder' 24 110 590 25
$root = New-Object System.Windows.Forms.TextBox
$root.SetBounds(24,140,500,30); $root.Text=$inputData.root; $form.Controls.Add($root)
$browseRoot = New-Object System.Windows.Forms.Button
$browseRoot.Text='Browse'; $browseRoot.SetBounds(538,138,96,32)
$browseRoot.Add_Click({
    $picker=New-Object System.Windows.Forms.FolderBrowserDialog
    $picker.Description='Select HALCON installation folder'; $picker.SelectedPath=$root.Text
    if($picker.ShowDialog($form) -eq 'OK'){$root.Text=$picker.SelectedPath}
    $picker.Dispose()
}); $form.Controls.Add($browseRoot)
Label 'HALCON licence file' 24 184 590 25
$licence = New-Object System.Windows.Forms.TextBox
$licence.SetBounds(24,214,500,30); $licence.Text=$inputData.licence; $form.Controls.Add($licence)
$browseLicence=New-Object System.Windows.Forms.Button
$browseLicence.Text='Browse'; $browseLicence.SetBounds(538,212,96,32)
$browseLicence.Add_Click({
    $picker=New-Object System.Windows.Forms.OpenFileDialog
    $picker.Title='Select authorised HALCON licence'; $picker.Filter='HALCON licence (*.dat;*.lic)|*.dat;*.lic|All files (*.*)|*.*'
    if($picker.ShowDialog($form) -eq 'OK'){$licence.Text=$picker.FileName}
    $picker.Dispose()
}); $form.Controls.Add($browseLicence)
Label $inputData.details 24 262 610 62
$cancel=New-Object System.Windows.Forms.Button
$cancel.Text='Cancel'; $cancel.SetBounds(398,338,100,34)
$cancel.DialogResult=[System.Windows.Forms.DialogResult]::Cancel; $form.Controls.Add($cancel)
$save=New-Object System.Windows.Forms.Button
$save.Text='Save && retry'; $save.SetBounds(510,338,124,34)
$save.Add_Click({
    $dlls=@('halcon.dll','halconcpp.dll','hdevenginecpp.dll')
    foreach($dll in $dlls){
        if(!(Test-Path -LiteralPath (Join-Path $root.Text ('bin\x64-win64\'+$dll)) -PathType Leaf)){
            [System.Windows.Forms.MessageBox]::Show($form,'Select a valid HALCON x64 installation folder.','Check installation') | Out-Null; return
        }
    }
    if(!(Test-Path -LiteralPath $licence.Text -PathType Leaf)){
        [System.Windows.Forms.MessageBox]::Show($form,'Select an existing licence file.','Check licence') | Out-Null; return
    }
    $form.DialogResult=[System.Windows.Forms.DialogResult]::OK; $form.Close()
}); $form.Controls.Add($save)
$form.AcceptButton=$save; $form.CancelButton=$cancel
if($form.ShowDialog() -eq 'OK'){
    @{root=$root.Text;licence=$licence.Text} | ConvertTo-Json -Compress
}
$form.Dispose()
'''


def request_setup(config, details: str) -> bool:
    """Cancel is terminal; licence validity is checked by HALCON on fresh retry."""
    details = setup_message(details)
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    marker = Path(os.environ["LENS_DESKTOP_READY_FILE"] + ".setup") if os.environ.get("LENS_DESKTOP_READY_FILE") else None
    if marker:
        marker.write_text("HALCON setup in progress", encoding="utf-8")
    try:
        root = str(config.halcon_root_path or "")
        try:
            licence = str(config.license_path or "")
        except ValueError:
            licence = ""
        if os.name != "nt":
            return tkinter_setup(root, licence, details)
        try:
            result = subprocess.run(
            [str(powershell), "-NoProfile", "-STA", "-EncodedCommand",
             base64.b64encode(WINDOWS_DIALOG.encode("utf-16le")).decode("ascii")],
            input=json.dumps({"root": root, "licence": licence, "details": details[:280]}),
            capture_output=True, text=True, encoding="utf-8", check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            return tkinter_setup(root, licence, details)
        if not result.stdout.strip():
            return False
        chosen = json.loads(result.stdout.lstrip("\ufeff"))
        save_setup(chosen["root"], chosen["licence"])
        return True
    finally:
        if marker:
            marker.unlink(missing_ok=True)
