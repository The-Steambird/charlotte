<p align="center">
  <img width="35%" height="auto" src="https://raw.githubusercontent.com/The-Steambird/charlotte/master/docs/imgs/logo.png" alt="Charlotte logo" />
</p>

<p align="center">
  <a href="https://github.com/The-Steambird/charlotte/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/The-Steambird/charlotte/ci.yml?branch=master&label=ci&logo=githubactions&logoColor=white" alt="CI" /></a>
  <a href="https://github.com/The-Steambird/charlotte/releases/latest"><img src="https://img.shields.io/github/v/release/The-Steambird/charlotte?label=release" alt="Release" /></a>
  <a href="https://github.com/The-Steambird/charlotte/releases"><img src="https://img.shields.io/github/downloads/The-Steambird/charlotte/total" alt="Downloads" /></a>
  <a href="https://github.com/The-Steambird/charlotte/releases/latest"><img src="https://img.shields.io/badge/platform-Windows-0078D6?logo=windows&logoColor=white" alt="Platform: Windows" /></a>
  <a href="https://crowdin.com/project/charlotte-lang"><img src="https://badges.crowdin.net/charlotte-lang/localized.svg" alt="Crowdin" /></a>
  <a href="https://github.com/The-Steambird/charlotte/blob/master/LICENSE"><img src="https://img.shields.io/github/license/The-Steambird/charlotte" alt="License" /></a>
</p>

# Charlotte

[<img src="https://raw.githubusercontent.com/The-Steambird/charlotte/master/docs/imgs/download.svg"/>](https://github.com/The-Steambird/charlotte/releases/download/2.0.4/charlotte-2.0.4.zip)
> Stable build version: `2.0.4` (Released on: November 3rd, 2026).

Why Charlotte, you ask? Who else would record all these cutscenes but Teyvat's beloved paparazzi?~

Charlotte is a Genshin Impact utility that losslessly decrypts `.usm` cutscene files into playable
`.mkv` videos, covering all known cutscenes from versions 1.0 through 7.3. Each video contains all 4
language audio tracks, subtitles in 15 languages styled to match nearly perfectly with official
style. Charlotte also allows packet capturing to get video keys from the game natively. There's
also an optional [VapourSynth](https://www.vapoursynth.com/about/) filter pass to clean up banding
and macroblocking introduced by Hoyo's incompetent encoding. If you're a fan of high quality
picture, rejoice.

<p align="center">
   <img width="49%" alt="main UI" src="docs/imgs/main-ui.png" />
   <img width="49%" alt="settings UI" src="docs/imgs/settings-ui.png" />
</p>

## Comparisons

Check out comparison links below for Charlotte's subtitle styling versus in-game, and how
VapourSynth filtering improves picture quality:

| Comparison                       | Cutscene                                                                                                                                                                               |
|----------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| Subtitle styling vs. in-game     | [Cs_Mengde_AQ60215_ABDDL_Boy](https://slow.pics/s/Ud6OKHDR)                                                                                                                            |
| VapourSynth filtering vs. source | [Cs_EQHDJ005_HaiDengJie_Boy](https://slow.pics/s/aY3i6u4r)<br>[Cs_FD_EQ402461001_BB_Boy](https://slow.pics/s/RBzUaPaZ)<br>[Cs_NodKrai_AQ601205_ZSSN_Boy](https://slow.pics/s/G3A993c5) |

## Features

**Video**

- Losslessly decrypt `.usm` into `.mkv` video
- Animated name cards recreated from the game for the cutscenes that have one
- Optional VapourSynth filtering, and upscaling to 1440p or 4K with ArtCNN

**Audio and subtitles**

- EN, CN, JP, KR audio tracks + softsub in 15 languages
- Near perfect official subtitle styling, embedding only the font characters each file needs (a few
  hundred KBs)

**Keys**

- Automatically fetches new video keys
- Gets missing keys by cracking the USM file (up to 7.0) or capturing the game's network packets

**App**

- Graphical User Interface in 8 languages with a built-in updater
- Automatically fetches subtitles from Dimbreath and fonts from the game directory

## Getting started

The recommended way to use Charlotte is via GUI. To do so:

1. [Download](https://github.com/The-Steambird/charlotte/releases) and extract the `.zip`
2. Run `charlotte-gui.exe`

## Command line

### Usage

```sh
charlotte-cli [PATHS...] [OPTIONS]
```

`PATHS` is one or more `.usm` files and/or directories containing `.usm` files.

Example:

```sh
charlotte-cli "USM\7.1\Cs_ZD_AQ70200801_TFR_Boy.usm" -vs -nc
```

This decrypts the cutscene, applies the VapourSynth filter script, and writes to
`output/Cs_ZD_AQ70200801_TFR_Boy/Cs_ZD_AQ70200801_TFR_Boy.mkv` without deleting intermediate
files.

> [!NOTE]
> VapourSynth filters are extremely heavy on CPU and GPU (to a lesser
> degree), so it's recommended to have a powerful machine for optimal performance.

Process several files and/or directories at once:

```sh
charlotte-cli "USM\6.3\Cs_NodKrai_AQ60161901_BSHMO_Boy.usm" "USM\7.1\Cs_ZD_AQ70190901_HE.usm" "USM\7.1\Cs_ZD_AQ70200801_TFR_Boy.usm" -o batch
```

To check what is available for your files (decryption key, local subtitles) without processing
anything:

```sh
charlotte-cli "USM\7.1\Cs_ZD_AQ70190901_HE.usm" --probe
```

To recover keys straight from the USM file and report them without demuxing or converting:

```sh
charlotte-cli "USM\6.3\Cs_NodKrai_AQ60161901_BSHMO_Boy.usm" --crack
```

To check for a newer release, and install it in place after confirmation:

```sh
charlotte-cli --update
```

To capture keys from the game's network traffic, run this before clicking on the door (admin
permission required):

```sh
charlotte-cli --capture
```

**Note**: On Windows 10 and below it falls back to a legacy capture method that is untested and not
guaranteed to work.

For help:

```sh
charlotte-cli --help
```

### Options

| Type     | Flag                     | Alias     | Description                                                                                                                    |
|----------|--------------------------|-----------|--------------------------------------------------------------------------------------------------------------------------------|
| Argument | `PATHS...`               | `-`       | One or more `.usm` files and/or directories containing `.usm` files.                                                           |
| Option   | `--output [DIR]`         | `-o`      | Output directory (default: `output`).                                                                                          |
| Option   | `--flat`                 | `-f`      | Write `{name}.mkv` directly into the output directory instead of a per-cutscene subfolder.                                     |
| Option   | `--skip-existing`        | `-se`     | Skip any file whose output `.mkv` already exists.                                                                              |
| Option   | `--no-cleanup`           | `-nc`     | Keep intermediate files (`.ivf`, `.hca`, `.ass`, etc.).                                                                        |
| Option   | `--audio-codec [CODEC]`  | `-ac`     | Audio codec for muxed tracks: `flac` (default, lossless) or `opus` for smaller size.                                           |
| Option   | `--default-audio [LANG]` | `-da`     | Select default audio language: `zh`, `en`, `ja` (default), `ko`.                                                               |
| Option   | `--default-sub [CODE]`   | `-ds`     | Select default subtitle: `chs`, `cht`, `de`, `en` (default), `es`, `fr`, `id`, `it`, `jp`, `kr`, `pt`, `ru`, `th`, `tr`, `vi`. |
| Option   | `--key [KEY]`            | `-k`      | Decryption key for a single file. Use `audioKey:aesKey` format for a 7.1+ file.                                                |
| Option   | `--vapoursynth`          | `-vs`     | Apply the VapourSynth filter preset in `vs/default.py`.                                                                        |
| Option   | `--hard-sub`             | `-hs`     | Burn the default subtitle language into the video with x265 and skip softsub muxing.                                           |
| Option   | `--effect-cards`         | `-ec`     | Draw the animated name card into the cutscenes that have one, in the default subtitle language. Re-encodes only that part.     |
| Option   | `--upscale [HEIGHT]`     | `-up`     | Upscale the video to `1440` or `2160` with ArtCNN R8F64 and re-encode it with x265. Needs a GPU with DirectX 12 support.                     |
| Option   | `--crf [VALUE]`          | `-crf`    | x265 CRF value for re-encoded output, i.e. `-vs`, `-hs` or `-up` (default: `13`).                                              |
| Option   | `--preset [PRESET]`      | `-preset` | x265 preset for re-encoded output, i.e. `-vs`, `-hs` or `-up` (default: `slow`).                                               |
| Option   | `--x265-params [PARAMS]` | `-x265`   | Custom x265 params (colon-separated). Overrides the built-in defaults below.                                                   |
| Option   | `--probe`                | `-p`      | Only report what is available for each file (decryption key, local subtitles).                                                 |
| Option   | `--crack`                | `-c`      | Recover key from USM file and report it, without demuxing or converting.                                                       |
| Option   | `--json`                 | `-json`   | Emit newline-delimited JSON events on stdout for a GUI/automation frontend.                                                    |
| Option   | `--update`               | `-u`      | Check GitHub for a newer release and update.                                                                                   |
| Option   | `--capture`              | `-cap`    | Capture keys from the game's login traffic and print them as `keys.json` groups. Requires admin permission.                    |
| Option   | `--version`              | `-v`      | Print the Charlotte version and exit.                                                                                          |

### Encoding defaults

When `-vs`, `-hs` or `-up` is used, the following x265 params are applied automatically
unless `--x265-params` is set:

```
keyint=300:min-keyint=30:no-open-gop=1:aq-mode=3:aq-strength=1.0:qcomp=0.6:cbqpoffs=-2:crqpoffs=-2:no-cutree=1:psy-rd=2.0:psy-rdoq=1.7:no-strong-intra-smoothing=1:deblock=-2,-2:no-sao=1
```

With `--preset slow` (default), `slower`, `veryslow` or `placebo`, these will be applied
additionally:

```
ctu=32:ref=5:bframes=8:b-pyramid=1:no-mcstf=1:lookahead-slices=0:rd=4:max-merge=5:rskip=0:b-intra=1:subme=4:no-limit-modes=1:tu-intra-depth=2:tu-inter-depth=2
```

These options are highly optimized for video quality, I do not recommend changing them unless you
have strong video encoding knowledge.

## Building from source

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

For flag options, refer to the [Options](#options) section.

### Custom FFmpeg Build

The bundled `ffmpeg.exe` is a lightweight custom build. Setting this up takes time (a few hours),
especially on the very first run. If you wish to avoid that, you can get my prebuilt
from [here](https://github.com/The-Steambird/charlotte/releases/tag/tools).

If you're paranoid about running random executables by strangers (me), use the full official build
from [gyan.dev](https://www.gyan.dev/ffmpeg/builds/#release-builds), which is much bigger.

To build your own `ffmpeg.exe`:

1. Set up [media-autobuild_suite](https://github.com/m-ab-s/media-autobuild_suite).
2. Copy `ffmpeg_options.txt` and `vpx_options.txt` from the repo root to `<suite>/build/`.
3. To force a rebuild after changing options, delete `<suite>/local64/bin-video/ffmpeg.exe` before
   running `media-autobuild_suite.bat`. If `vpx_options.txt` changed, delete
   `<suite>/local64/lib/libvpx.a` as well.
4. Copy the resulting `<suite>/local64/bin-video/ffmpeg.exe` to the repo root.

### Build Command

```sh
uv run --no-dev --exact pyinstaller charlotte.spec
```

## Credits

- [GI-cutscenes](https://github.com/ToaHartor/GI-cutscenes) for the original decryption
  implementation Charlotte is based on
- [irminsul](https://github.com/konkers/irminsul) for how to interpret Genshin network packets
- [UsmDiviner](https://github.com/Senkin219/UsmDiviner) for inspiring me with the key guessing
  algorithm
- [Dimbreath](https://gitlab.com/Dimbreath/animegamedata2) for subtitles
- [ArtCNN](https://github.com/Artoriuz/ArtCNN) for the upscaling model

## Contributing

Help with translation improvements is much
appreciated: [Crowdin](https://crowdin.com/project/charlotte-lang)

If you have missing video keys, pull requests are welcome.

## ❤️ Support

If you enjoyed using Charlotte, your support would mean so much to me. It keeps me motivated to
invest more time into the project and keep it alive for as long as I can.

<a href="https://ko-fi.com/lunarmint"><img height="30" src="https://ko-fi.com/img/githubbutton_sm.svg" alt="Support me on Ko-fi" /></a>
<a href="https://github.com/sponsors/lunarmint"><img height="30" src="https://img.shields.io/badge/Sponsor_on_GitHub-30363D?style=for-the-badge&logo=githubsponsors&logoColor=EA4AAA" alt="Sponsor on GitHub" /></a>

## Disclaimer

This tool is purely for educational purposes and aims to archive already released game
content.
