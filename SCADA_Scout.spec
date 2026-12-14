# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path


root = Path(SPECPATH)
native_dll_names = (
    "iec61850.dll",
    "hal-shared.dll",
    "msvcp140.dll",
    "msvcp140_1.dll",
    "msvcp140_2.dll",
    "vcruntime140.dll",
    "vcruntime140_1.dll",
)

datas = [
    (str(root / "examples" / "default_user_scripts.json"), "examples"),
    (str(root / "src" / "ui" / "icons"), "src/ui/icons"),
    (str(root / "docs"), "docs"),
]
binaries = [
    (str(root / "lib" / name), "lib")
    for name in native_dll_names
    if (root / "lib" / name).is_file()
]

a = Analysis(
    [str(root / "src" / "main.py")],
    pathex=[str(root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="SCADA_Scout",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)
