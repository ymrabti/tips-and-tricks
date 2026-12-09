# -*- mode: python ; coding: utf-8 -*-
# PyInstaller build for merchich_to_mercator.py
#   uv run python -m PyInstaller --clean --noconfirm merwgs.spec
# MERWGS_BUILD (the N of tag merwgsN) sets the exe version to 1.0.N.0.
import os

from PyInstaller.utils.hooks import collect_data_files
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

NAME = "MerchichToWGS84"
BUILD = int(os.environ.get("MERWGS_BUILD") or 0)
VERSION = (1, 0, BUILD, 0)
VERSION_STR = ".".join(map(str, VERSION))
HERE = SPECPATH  # noqa: F821 (injected by PyInstaller)


def here(*parts):
    return os.path.join(HERE, *parts)


version_info = VSVersionInfo(
    ffi=FixedFileInfo(
        filevers=VERSION,
        prodvers=VERSION,
        mask=0x3F,
        flags=0x0,
        OS=0x40004,  # VOS_NT_WINDOWS32
        fileType=0x1,  # VFT_APP
        subtype=0x0,
        date=(0, 0),
    ),
    kids=[
        StringFileInfo([
            StringTable("040904B0", [  # en-US, Unicode
                StringStruct("CompanyName", "Younes M'RABTI"),
                StringStruct("FileDescription", "Merchich → WGS 84"),
                StringStruct("FileVersion", VERSION_STR),
                StringStruct("InternalName", NAME),
                StringStruct("LegalCopyright", "© 2026 Younes M'RABTI"),
                StringStruct("OriginalFilename", f"{NAME}.exe"),
                StringStruct("ProductName", "Merchich → WGS 84 Converter"),
                StringStruct("ProductVersion", VERSION_STR),
                StringStruct("Comments", "EPSG:26191 to GeoJSON (EPSG:4326) with live map. "
                                         "https://github.com/ymrabti/tips-and-tricks"),
            ])
        ]),
        VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
    ],
)

a = Analysis(
    [here("merchich_to_mercator.py")],
    pathex=[HERE],
    binaries=[],
    datas=[
        (here("assets", "merwgs.png"), "assets"),  # window icon + web map favicon
        (here("assets", "merwgs.ico"), "assets"),  # crisp title-bar icon
        *collect_data_files("pyproj"),  # proj.db and grids
        *collect_data_files("tkintermapview"),
    ],
    hiddenimports=["pyproj", "tkintermapview"],  # both are imported lazily inside functions
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Installed in the uv env for other scripts, never imported by this app.
    excludes=["geopandas", "pandas", "shapely", "openpyxl", "xlrd", "matplotlib", "IPython"],
    noarchive=False,
    optimize=0,  # >0 strips asserts, which would make --selftest a no-op
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=NAME,
    icon=[here("assets", "merwgs.ico")],
    version=version_info,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,  # UPX-packed exes trigger antivirus false positives
    upx_exclude=[],
    runtime_tmpdir=None,  # default %TEMP% extraction
    console=False,  # windowed GUI app
    disable_windowed_traceback=False,
    hide_console=None,
    uac_admin=False,
    uac_uiaccess=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
