# Run through build_portable.py to stage only approved application resources.
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata

backend = Path(SPECPATH).parent
stage = Path(os.environ["LENS_BUILD_STAGE"])
one_directory = os.environ.get("LENS_BUILD_MODE") == "onedir"
node_name = "node.exe" if os.name == "nt" else "node"

datas = [
    (str(stage / "frontend"), "frontend"),
    (str(stage / "resources"), "resources"),
    (str(stage / "build-identity.json"), "."),
]
if (stage / "node" / "LICENSE").is_file():
    datas.append((str(stage / "node" / "LICENSE"), "node"))
datas += collect_data_files("reportlab")
datas += collect_data_files("pypylon")
datas += copy_metadata("pypylon")
camera_binaries = collect_dynamic_libs("pypylon")
hiddenimports = collect_submodules("app") + collect_submodules("uvicorn") + ["pypylon.pylon", "pypylon.genicam", "tkinter", "tkinter.filedialog", "tkinter.messagebox", "tkinter.ttk"]

a = Analysis(
    [str(backend / "portable.py")],
    pathex=[str(backend)],
    binaries=[(str(stage / "node" / node_name), "node")] + camera_binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "IPython", "matplotlib", "pandas"],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)

if one_directory:
    exe = EXE(
        pyz, a.scripts, [],
        exclude_binaries=True,
        name="LensInspection",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=True,
    )
    coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="LensInspection")
else:
    exe = EXE(
        pyz, a.scripts, a.binaries, a.datas, [],
        name="LensInspection",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=True,
    )
