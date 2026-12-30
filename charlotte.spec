import shutil

from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files


a = Analysis(
    ["main.py"],
    pathex=[],
    binaries=[
        ("ffmpeg.exe", "."),
    ],
    datas=[
        ("pyproject.toml", "."),  # utils/version.py reads __version__ out of it at runtime
        ("vs/*.py", "vs"),
        ("vs/ArtCNN*", "vs"),
        ("locales/*.json", "locales"),
        ("cards/data/*.json", "cards/data"),
        ("cards/data/textures/*.npz", "cards/data/textures"),
        ("cards/data/sounds/*.flac", "cards/data/sounds"),
        ("capture/secrets/*", "capture/secrets"),
        *collect_data_files(
            "vapoursynth",
            excludes=[
                "**/*.pdb",
                "**/*.pyi",
                "include",
                "pkgconfig",
                "vspipe.exe",
                "vsvfw.dll",
                "plugins/avscompat.dll",
                # VapourSynth loads the plain build of a plugin when its CPU variants are missing.
                "plugins/vszip/vszip.*.dll",
                "plugins/zsmooth/zsmooth.*.dll",
                "plugins/vszip/nnedi3_weights.bin",
            ],
        ),
    ],
    hiddenimports=[
        "vsdeband",
        "vsdenoise",
        "vsjetpack",
        "vssource",
        "vstools",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=["runtime_hook.py"],
    excludes=["vsview", "PIL"],
    noarchive=False,
    optimize=2,
)
pyz = PYZ(a.pure)

# Remove the duplicate libvapoursynth.dll from the root
a.binaries = [x for x in a.binaries if not x[0].lower().startswith("libvapoursynth.dll")]

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="charlotte-cli",
    contents_directory="bin",  # utils/update.py cleans this folder by name
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="docs/icon/icon.ico",
)
collected = COLLECT(exe, a.binaries, a.zipfiles, a.datas, name="charlotte-cli")

# COLLECT wipes dist/charlotte-cli/ on every build. The .exe and bin/ are moved into dist/ to keep
# keys.json, Subtitle/ and output/ beside the .exe so that a rebuild wouldn't delete them.
dist = Path(DISTPATH)
built = Path(collected.name)
if (dist / "bin").exists():
    shutil.rmtree(dist / "bin")
(built / "bin").rename(dist / "bin")
(built / "charlotte-cli.exe").replace(dist / "charlotte-cli.exe")
built.rmdir()
