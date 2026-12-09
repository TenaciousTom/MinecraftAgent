# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path


ROOT = Path(SPECPATH)
datas = [
    (str(ROOT / "minecraft_agent" / "server_adapter.ps1"), "minecraft_agent"),
    (str(ROOT / "minecraft_agent" / "rcon.psm1"), "minecraft_agent"),
    (str(ROOT / "minecraft_agent" / "ftb_deploy_remote.sh"), "minecraft_agent"),
]
for data_directory in ("knowledge", "playbooks", "references"):
    source = ROOT / data_directory
    datas.extend(
        (str(path), data_directory)
        for path in sorted(source.glob("*.md"))
    )

a = Analysis(
    [str(ROOT / "run_agent.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="MinecraftAgent",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
)
