# -*- mode: python ; coding: utf-8 -*-

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[('vendor/steam_api64.dll', '.')],
    datas=[('steam_appid.txt', '.'), ('README.md', '.'), ('build/sidelane.ico', '.')],
    hiddenimports=['pystray', 'pystray._win32', 'pystray._util.win32', 'PIL.Image', 'PIL.ImageDraw'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['pytest', 'pydoc', 'unittest', 'test', 'tests', 'setuptools', 'pip'],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='Sidelane',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='build/sidelane.ico',
    version='build/version_info.txt',
)
