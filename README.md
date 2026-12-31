<p align="center">
  <img width="100%" alt="Charlotte, Genshin Impact cutscene decryptor" src="docs/imgs/header.webp" />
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

[<img src="https://raw.githubusercontent.com/The-Steambird/charlotte/master/docs/imgs/download.svg"/>](https://github.com/The-Steambird/charlotte/releases/latest)
> Stable build version: `3.0.2` (Released on: December 30th, 2026).

Who else would record all these cutscenes but Teyvat's beloved paparazzi?~

Charlotte extracts and decrypts Genshin Impact cutscenes, losslessly turning the game's `.usm` files
from versions 1.0 through 7.3 into playable `.mkv` videos, with all 4 language audio tracks and
subtitles in 15 languages styled to match nearly perfectly with official style. Charlotte also
implements packet capturing to get video keys from the game natively.

If you want the cutscenes to look even nicer, there's an optional
[VapourSynth](https://www.vapoursynth.com/about/) filter pass to clean up banding and macroblocking
introduced by Hoyo's incompetent encoding. Charlotte can also draw animated name cards to look
exactly like in-game.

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

## UI Overview

<p align="center">
  <img width="96%" alt="Main window" src="docs/imgs/main-ui.png" />
</p>

<p align="center">
  <img width="47%" alt="Settings" src="docs/imgs/settings-ui.png" />
  &nbsp;&nbsp;
  <img width="47%" alt="Packet capture" src="docs/imgs/capture-ui.png" />
</p>

## Getting started

The recommended way to use Charlotte is via GUI. To do so:

1. [Download](https://github.com/The-Steambird/charlotte/releases) and extract the `.zip`
2. Run `charlotte-gui.exe`

> [!NOTE]
> VapourSynth filters are extremely heavy on CPU and GPU (to a lesser
> degree), so it's recommended to have a powerful machine for optimal performance.
>
> On Windows 10 and below, key capture falls back to a legacy capture method that is untested and
> not guaranteed to work.

To use Charlotte from the command line, see [Command line](docs/cli.md). To build it yourself, see
[Building from source](docs/building.md).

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
