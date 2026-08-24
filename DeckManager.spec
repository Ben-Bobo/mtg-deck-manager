# PyInstaller build spec.  Build with:  pyinstaller DeckManager.spec
#
# uvicorn loads its protocol and lifespan implementations by string name at
# runtime, so PyInstaller's import scanner can't see them. They have to be
# listed explicitly or the frozen app starts and then immediately dies.

block_cipher = None

hidden = [
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "uvicorn.lifespan.off",
    "anyio._backends._asyncio",
]

a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[],
    # The web UI ships inside the exe and is unpacked at runtime.
    datas=[("static", "static")],
    hiddenimports=hidden,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "PIL", "pytest"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="DeckManager",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    # Windowed: no terminal alongside the browser. The app is only worth having
    # a window for while a page is open, and it now ends itself a few seconds
    # after the last one closes (see watch_for_empty in main.py), so there is
    # nothing left running for a console to babysit.
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
