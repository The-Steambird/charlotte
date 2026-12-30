# Command line

## Usage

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

## Options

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

## Encoding defaults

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
