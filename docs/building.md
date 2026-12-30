# Building from source

- Python 3.15 or higher
- [uv](https://github.com/astral-sh/uv)
- [Rust](https://rustup.rs) with the Visual Studio C++ build tools its installer asks for
- `ffmpeg.exe` (details below)

Install dependencies:

```sh
uv sync
```

Run the project:

```sh
uv run main.py USM/7.1/Cs_ZD_AQ70200801_TFR_Boy.usm -nc
```

For flag options, refer to the [Options](cli.md#options) section.

## Custom FFmpeg Build

The bundled `ffmpeg.exe` is a lightweight custom build. Setting this up takes time (a few hours),
especially on the very first run. If you wish to avoid that, you can get my newest
prebuilt from [here](https://github.com/The-Steambird/charlotte/releases?q=prerelease%3Atrue).

If you're paranoid about running random executables by strangers (me), use the full official build
from [gyan.dev](https://www.gyan.dev/ffmpeg/builds/#release-builds), which is much bigger.

To build your own `ffmpeg.exe`:

1. Set up [media-autobuild_suite](https://github.com/m-ab-s/media-autobuild_suite).
2. Copy `ffmpeg_options.txt` and `vpx_options.txt` from the repo root to `<suite>/build/`.
3. To force a rebuild after changing options, delete `<suite>/local64/bin-video/ffmpeg.exe` before
   running `media-autobuild_suite.bat`. If `vpx_options.txt` changed, delete
   `<suite>/local64/lib/libvpx.a` as well.
4. Copy the resulting `<suite>/local64/bin-video/ffmpeg.exe` to the repo root.

## Build Command

```sh
uv run --no-dev --exact pyinstaller charlotte.spec
```
