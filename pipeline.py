import shutil

from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
lazy from pathlib import Path

from cards.bake import CardJob
from cards.card import CardSound, find_card
from resources.fonts import game_font
from resources.keys import DecryptionKey, Keys, find_video_version, video_key_from
from resources.subtitles import SubtitleSync, local_subtitle_path
from stages.ass import ASS
from stages.crack import Recovery, crack_key
from stages.encode import encode, encode_args, subtitle_filter
from stages.hca import AUDIO_CODECS, HCA
from stages.mux import mux, mux_args, subset_fonts, track_code
from stages.splice import splice_card
from stages.usm import USM, video_nonce
from utils.errors import Cancelled, CharlotteError, Skipped
from utils.languages import SUBTITLES_LANGUAGES
from utils.logger import SENT_AS_EVENT, log
from utils.strings import translate
lazy from utils.reporter import Reporter


@dataclass(frozen=True)
class Options:
    output: Path
    no_cleanup: bool
    vapoursynth: bool
    crf: float
    preset: str
    x265_params: str | None
    fonts: list[Path]
    default_audio: str
    default_subtitle: str
    audio_codec: str
    skip_existing: bool
    flat: bool
    hard_sub: bool
    effect_cards: bool
    upscale: int | None


def process_audio(
    hca_files: list[Path],
    audio_files: list[Path],
    key: DecryptionKey,
    keep_decrypted: bool,
    codec: str,
    sound: CardSound | None,
) -> None:
    def convert_one(hca_file: Path, audio_file: Path) -> None:
        hca = HCA(hca_file, key)
        hca.decrypt()
        if keep_decrypted:
            hca.save()
        hca.convert(audio_file, codec, sound)

    with ThreadPoolExecutor() as executor:
        list(executor.map(convert_one, hca_files, audio_files))


def process_subtitles(stem: str, folder: Path) -> list[Path]:
    subtitle_files = []
    for lang in SUBTITLES_LANGUAGES:
        sub_file = local_subtitle_path(stem, lang)
        if sub_file is not None:
            subtitle_files.append((sub_file, lang))

    log.info(translate("FOUND_SUBTITLES", count=len(subtitle_files)))

    ass_files = []
    empty_langs = []
    for sub_file, lang in subtitle_files:
        try:
            if sub_file.stat().st_size == 0:
                _, native_name = SUBTITLES_LANGUAGES[lang]
                empty_langs.append(native_name)
                continue
            ass = ASS(sub_file, lang)
            if ass.parse_srt():
                ass_files.append(ass.convert_to_ass(folder))
            else:
                log.warning(translate("SUBTITLE_FORMAT_INVALID", name=sub_file.name))
        except (OSError, UnicodeDecodeError) as e:
            log.error(translate("PROCESS_FAILED", name=sub_file.name, error=e))

    if empty_langs:
        log.info(translate("SUBTITLES_EMPTY", languages=", ".join(empty_langs)))

    return ass_files


def card_job(stem: str, opts: Options, folder: Path) -> CardJob | None:
    """Returns the name card to draw into a cutscene, in the --default-sub language. Returns None if
    the cutscene has no card or the game font is missing. The card needs that font since its text is
    sized and placed for it."""
    card = find_card(stem)
    if card is None:
        return None
    language = opts.default_subtitle
    _, font_file = game_font(language)
    fonts = {font.name: font for font in opts.fonts}
    if font_file not in fonts:
        log.warning(translate("EFFECT_CARD_NO_FONT", stem=stem, font=font_file))
        return None
    log.info(translate("EFFECT_CARD_DRAWING", stem=stem))
    return CardJob(
        stem=stem,
        language=language,
        fonts=fonts[font_file].parent,
        scripts=folder,
        sound=card.sound,
        frames=range(card.first, card.first + len(card.frames)),
    )


def encode_video(
    video: Path,
    partial_mkv: Path,
    audio_files: list[Path],
    subtitle_files: list[Path],
    font_subsets: list[Path],
    card: CardJob | None,
    opts: Options,
    reporter: Reporter,
) -> bool | None:
    """Returns whether the encode worked, or None if no option needs the whole video encoded.
    --hard-sub only counts if there is a subtitle to burn in."""
    stem = video.stem
    burned_subtitle = None
    if opts.hard_sub:
        by_language = {track_code(path): path for path in subtitle_files}
        burned_subtitle = by_language.get(opts.default_subtitle)
        if burned_subtitle is None:
            log.warning(translate("HARD_SUB_MISSING", language=opts.default_subtitle, stem=stem))
        else:
            log.info(translate("HARD_SUB_BURNING", name=burned_subtitle.name))

    if not (opts.vapoursynth or opts.upscale or burned_subtitle):
        return None

    video_filter = subtitle_filter(burned_subtitle, opts.fonts) if burned_subtitle else None
    soft_subtitles = [] if burned_subtitle else subtitle_files
    codec_args = encode_args(opts.crf, opts.preset, opts.x265_params, video_filter)
    ffmpeg_args = mux_args(
        partial_mkv,
        codec_args,
        audio_files,
        soft_subtitles,
        fonts=font_subsets,
        default_audio=opts.default_audio,
        default_subtitle=opts.default_subtitle,
    )
    # A card also turns the filter on, since drawing it on the filter's 10-bit clip helps against
    # banding.
    filtered = opts.vapoursynth or card is not None
    if encode(video, reporter, ffmpeg_args, filtered=filtered, upscale=opts.upscale, card=card):
        return True
    if card:
        log.warning(translate("ENCODE_FALLBACK_CARD", stem=stem))
    else:
        log.warning(translate("ENCODE_FALLBACK", stem=stem))
    return False


def find_keys(
    usm_file: Path, nonce: int | None, keys: Keys, reporter: Reporter
) -> DecryptionKey | None:
    stem = usm_file.stem
    if nonce is None:
        return keys.decryption_key(stem) or crack_usm(usm_file, reporter).key
    return keys.stream_keys(stem)


def cleanup_files(created: list[Path], output_path: Path) -> None:
    for file in created:
        try:
            file.unlink(missing_ok=True)
        except OSError as e:
            log.error(translate("DELETE_FAILED", name=file.name, error=e))

    subs_dir = output_path / "subs"
    try:
        if subs_dir.is_dir():
            shutil.rmtree(subs_dir)
    except OSError as e:
        log.error(translate("DELETE_FAILED", name=subs_dir.name, error=e))

    with suppress(OSError):
        output_path.rmdir()


def process_usm(
    usm_file: Path, opts: Options, subtitle_sync: SubtitleSync, keys: Keys, reporter: Reporter
) -> str | None:
    """Returns the status for the `result` event, or None if the file was skipped."""
    stem = usm_file.stem
    log.info(translate("PROCESSING", name=usm_file.name))
    # The checkpoint comes after job_start, which tells the reporter which file is running. A late
    # skip for the previous file doesn't match the new one and gets dropped.
    reporter.event("job_start", file=usm_file.name, stem=stem)
    reporter.checkpoint()

    output_path = opts.output / stem
    mkv_folder = opts.output if opts.flat else output_path
    final_mkv = mkv_folder / f"{stem}.mkv"
    if opts.skip_existing and final_mkv.exists():
        log.info(translate("SKIP_EXISTING_OUTPUT", name=usm_file.name))
        reporter.event("job_skipped", file=usm_file.name, reason="exists")
        return None

    nonce = video_nonce(usm_file)
    key = find_keys(usm_file, nonce, keys, reporter)
    if key is None:
        log.warning(translate("NO_KEYS_SKIPPING", name=usm_file.name), extra=SENT_AS_EVENT)
        reporter.event("job_skipped", file=usm_file.name, reason="no_key")
        return None
    reporter.checkpoint()

    usm = USM(usm_file, key, nonce)
    output_path.mkdir(exist_ok=True)
    # The video gets its final name once it's finished, so that --skip-existing ignores a broken
    # file left behind by a killed ffmpeg.
    partial_mkv = output_path / f"{stem}.mkv.part"
    created = [partial_mkv]
    try:
        video, hca_files = usm.demux(output_path=output_path, reporter=reporter, created=created)
        reporter.checkpoint()

        extension, _ = AUDIO_CODECS[opts.audio_codec]
        audio_files = [hca_file.with_suffix(extension) for hca_file in hca_files]
        created += audio_files
        subs_folder = output_path / "subs"
        card = card_job(stem, opts, subs_folder) if opts.effect_cards else None
        sound = card.sound if card else None
        convert_audio = partial(
            process_audio,
            hca_files,
            audio_files,
            key,
            keep_decrypted=opts.no_cleanup,
            codec=opts.audio_codec,
        )
        convert_audio(sound=sound)
        subtitle_sync.finish()
        subtitle_files = process_subtitles(stem, subs_folder)
        font_subsets = []
        if subtitle_files:
            font_subsets = subset_fonts(opts.fonts, subtitle_files, subs_folder)
        reporter.checkpoint()

        encoded = encode_video(
            video, partial_mkv, audio_files, subtitle_files, font_subsets, card, opts, reporter
        )
        status = "encode_failed" if encoded is False else "ok"
        if not encoded:
            spliced = splice_card(video, card, reporter, created) if card else None
            if card and spliced is None:
                log.warning(translate("ENCODE_FALLBACK", stem=stem))
                status = "encode_failed"
                if sound:
                    # The card couldn't be added, so the dubs are converted again without its sound.
                    convert_audio(sound=None)
            mux(
                spliced or video,
                partial_mkv,
                audio_files,
                subtitle_files,
                fonts=font_subsets,
                default_audio=opts.default_audio,
                default_subtitle=opts.default_subtitle,
            )
        reporter.checkpoint()
    # Catches BaseException to also clean up after Ctrl+C, which is how a console run is stopped.
    except BaseException:
        if not opts.no_cleanup:
            cleanup_files(created, output_path)
        raise

    # Takes the finished video off the cleanup list so that it isn't deleted when the rename fails.
    created.remove(partial_mkv)
    try:
        partial_mkv.replace(final_mkv)
    except OSError as e:
        message = translate(
            "OUTPUT_SAVE_FAILED", name=final_mkv.name, error=e.strerror, path=partial_mkv
        )
        raise CharlotteError(message) from e
    finally:
        if not opts.no_cleanup:
            cleanup_files(created, output_path)

    log.info(translate("CREATED", path=final_mkv))
    reporter.event(
        "result",
        file=usm_file.name,
        stem=stem,
        output=str(final_mkv),
        status=status,
    )
    return status


def process_all(
    usm_files: list[Path],
    opts: Options,
    subtitle_sync: SubtitleSync,
    keys: Keys,
    reporter: Reporter,
) -> int:
    failures = 0
    not_encoded = []
    for usm_file in usm_files:
        try:
            status = process_usm(usm_file, opts, subtitle_sync, keys, reporter)
            if status == "encode_failed":
                not_encoded.append(usm_file.name)
        except Cancelled:
            log.info(translate("CANCELLED_DURING", name=usm_file.name))
            reporter.event("cancelled", file=usm_file.name)
            break
        except Skipped:
            log.info(translate("SKIPPED_ON_REQUEST", name=usm_file.name))
            reporter.event("job_skipped", file=usm_file.name, reason="requested")
        except (CharlotteError, OSError) as e:
            log.error(translate("PROCESS_FAILED", name=usm_file.name, error=e), extra=SENT_AS_EVENT)
            reporter.event("error", file=usm_file.name, message=str(e))
            failures += 1

    if not_encoded:
        log.warning(translate("FILES_NOT_ENCODED", count=len(not_encoded)), extra=SENT_AS_EVENT)
        for name in not_encoded:
            log.warning(f"  {name}", extra=SENT_AS_EVENT)
    return failures


def crack_usm(usm_file: Path, reporter: Reporter) -> Recovery:
    stem = usm_file.stem
    recovery = crack_key(usm_file, reporter)

    combined = video_key = None
    if recovery.key is not None:
        combined = recovery.key.combined
        video_key = video_key_from(combined, stem)
        log.info(f"{usm_file.name}: videoKey={video_key}")

    reporter.event(
        "crack",
        file=usm_file.name,
        stem=stem,
        key=combined,
        video_key=video_key,
        reason=recovery.reason,
    )
    return recovery


def crack_all(usm_files: list[Path], reporter: Reporter) -> None:
    failures: dict[str, str] = {}
    for usm_file in usm_files:
        reporter.event("job_start", file=usm_file.name, stem=usm_file.stem)
        try:
            recovery = crack_usm(usm_file, reporter)
        except Cancelled:
            log.info(translate("CANCELLED_DURING", name=usm_file.name))
            reporter.event("cancelled", file=usm_file.name)
            return
        except Skipped:
            log.info(translate("SKIPPED_ON_REQUEST", name=usm_file.name))
            reporter.event("job_skipped", file=usm_file.name, reason="requested")
            failures[usm_file.name] = translate("CRACK_SKIPPED")
            continue
        except (CharlotteError, OSError) as e:
            log.error(translate("READ_FAILED", name=usm_file.name, error=e), extra=SENT_AS_EVENT)
            reporter.event("error", file=usm_file.name, message=str(e))
            failures[usm_file.name] = str(e)
            continue

        if recovery.key is None:
            failures[usm_file.name] = recovery.reason

    recovered = len(usm_files) - len(failures)
    log.info(translate("CRACK_RECOVERED_COUNT", recovered=recovered, total=len(usm_files)))
    if failures:
        log.warning(translate("CRACK_NEED_OTHER_SOURCE", count=len(failures)), extra=SENT_AS_EVENT)
        for name, reason in failures.items():
            log.warning(f"  {name}: {reason}", extra=SENT_AS_EVENT)

    reporter.event("crack_summary", recovered=recovered, unrecovered=len(failures))


def probe_usm(usm_file: Path, keys: Keys, reporter: Reporter) -> None:
    stem = usm_file.stem
    stream_cipher = video_nonce(usm_file) is not None
    lookup = keys.stream_keys if stream_cipher else keys.get
    has_key = lookup(stem) is not None
    version = find_video_version(keys.data, stem)
    subtitles = [
        lang for lang in SUBTITLES_LANGUAGES if local_subtitle_path(stem, lang) is not None
    ]

    key_text = translate("PROBE_KEY_FOUND") if has_key else translate("PROBE_KEY_MISSING")
    subtitle_text = ",".join(subtitles) or translate("PROBE_NONE")
    message = translate("PROBE_RESULT", name=usm_file.name, key=key_text, subtitles=subtitle_text)
    if has_key:
        log.info(message)
    else:
        log.warning(message, extra=SENT_AS_EVENT)
    reporter.event(
        "probe",
        file=usm_file.name,
        stem=stem,
        key=has_key,
        version=version,
        subtitles=subtitles,
        stream_cipher=stream_cipher,
    )


def probe_all(usm_files: list[Path], keys: Keys, reporter: Reporter) -> None:
    for usm_file in usm_files:
        try:
            probe_usm(usm_file, keys, reporter)
        except (CharlotteError, OSError) as e:
            log.error(translate("READ_FAILED", name=usm_file.name, error=e), extra=SENT_AS_EVENT)
            reporter.event("error", file=usm_file.name, message=str(e))
