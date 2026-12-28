# PyInstaller build spec.  Build with:  pyinstaller DeckManager.spec
#
# uvicorn loads its protocol and lifespan implementations by string name at
# runtime, so PyInstaller's import scanner can't see them. They have to be
# listed explicitly or the frozen app starts and then immediately dies.
#
# This is a one-DIR build (EXE + COLLECT), not one-file, and that is deliberate.
# A one-file build packs everything into the exe and unpacks it into %TEMP% at
# launch to run from there -- which is indistinguishable from a dropper to
# Windows Defender's behavioural classifier, and got v1.5.0 quarantined as
# Trojan:Win32/Wacatac.B!ml (an "!ml" verdict is the ML model's guess, not a
# signature match). One-dir loads its libraries from alongside the exe instead,
# which is ordinary application behaviour. The cost is that the build is a
# folder, so installer.iss wraps it in a single setup exe for release.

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
    [],
    # The libraries live beside the exe rather than inside it -- see the note at
    # the top. COLLECT below gathers them into dist/DeckManager/.
    exclude_binaries=True,
    name="DeckManager",
    icon="static/icon.ico",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX makes antivirus false positives considerably worse, and compressing a
    # folder build buys little anyway. Leave it off.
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

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="DeckManager",
)
