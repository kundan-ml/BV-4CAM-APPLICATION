# Dedicated one-directory worker: no one-file extraction or service startup.
from pathlib import Path

backend = Path(SPECPATH).parent
a = Analysis(
    [str(backend / "native_worker.py")],
    pathex=[str(backend)],
    binaries=[],
    datas=[],
    hiddenimports=["app.engines.halcon_worker", "app.engines.native_halcon"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "IPython", "matplotlib", "pandas", "pypylon", "torch", "uvicorn", "reportlab", "tkinter"],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name="halcon-worker",
    debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
    console=True,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="halcon-worker")
