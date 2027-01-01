import io
import os

from pathlib import Path
from types import SimpleNamespace

import orjson
import pytest

from Crypto.Cipher import AES

import pipeline
import resources.keys

from cards.bake import CardJob
from cards.card import CardSound
from conftest import FakeReporter, chunk, flag_value, forbid_call, input_files, video_header
from pipeline import (
    Options,
    crack_all,
    crack_usm,
    probe_usm,
    process_all,
    process_subtitles,
    process_usm,
)
from resources.keys import DecryptionKey, Keys, calculate_key_from_filename
from resources.subtitles import subtitle_path
from stages.crack import Recovery
from utils.errors import Cancelled, CharlotteError, Skipped
from utils.reporter import JsonReporter


KEYS_DATA = {"list": [{"version": "5.3", "videoKey": 111, "videos": ["Cs_A"]}]}
SRT = "1\n00:00:01,000 --> 00:00:02,000\nHi\n"
AES_KEY = bytes(range(16))


def write_subtitle(stem, lang, text=SRT):
    path = subtitle_path(stem, lang)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def make_keys(reporter, monkeypatch, data, upstream=None):
    """A real Keys over `data` on disk, reaching a fake upstream that serves `upstream`."""
    (resources.keys.app_root() / "keys.json").write_bytes(orjson.dumps(data))

    def fetch():
        if upstream is None:
            forbid_call()
        return orjson.dumps(upstream)

    monkeypatch.setattr(resources.keys, "fetch_upstream_keys", fetch)
    return Keys(reporter)


def write_usm(root, stem, chunks=b""):
    path = root / f"{stem}.usm"
    path.write_bytes(chunks)
    return path


def last_event(reporter, kind):
    last_kind, data = reporter.events[-1]
    assert last_kind == kind
    return data


def make_options(tmp_path, **overrides) -> Options:
    (tmp_path / "out").mkdir(exist_ok=True)
    defaults = {
        "output": tmp_path / "out",
        "no_cleanup": False,
        "vapoursynth": False,
        "crf": 0.0,
        "preset": "fast",
        "x265_params": None,
        "fonts": [],
        "default_audio": "ja",
        "default_subtitle": "EN",
        "audio_codec": "flac",
        "skip_existing": False,
        "flat": False,
        "hard_sub": False,
        "effect_cards": False,
        "upscale": None,
    }
    return Options(**defaults | overrides)


def make_run(tmp_path, chunks=None, **overrides):
    if chunks is None:
        chunks = video_header() + chunk(b"@SFV", b"video") + chunk(b"@SFA", b"audio")
    usm_file = write_usm(tmp_path, "Cs_Test", chunks)
    keys = SimpleNamespace(decryption_key=lambda stem: DecryptionKey(0))
    return usm_file, make_options(tmp_path, **overrides), keys


@pytest.fixture
def stub_stages(monkeypatch):
    """Every stage after demux is stubbed. The font subsetting still runs but gets no fonts.
    That leaves one audio track and EN plus JP subtitles on disk. The encode writes its .part
    whether or not it reports `ok`, the way a failing ffmpeg does."""
    calls = SimpleNamespace(
        ok=True, sounds=[], encode=None, spliced_card=None, mux=None, mux_error=None
    )

    def audio(hca_files, audio_files, *args, **kwargs):
        calls.sounds.append(kwargs["sound"])
        for path in audio_files:
            path.write_bytes(b"flac")

    def subtitles(stem, folder):
        folder.mkdir()
        files = [folder / f"{stem}_{lang}.ass" for lang in ("EN", "JP")]
        for path in files:
            path.write_bytes(b"ass")
        return files

    def encode(source, reporter, ffmpeg_args, **kwargs):
        calls.encode = kwargs | {"source": source, "ffmpeg_args": ffmpeg_args}
        Path(ffmpeg_args[-1]).write_bytes(b"hevc" if calls.ok else b"trunc")
        return calls.ok

    def splice_card(video, card, reporter, created):
        calls.spliced_card = card
        return video.with_name("Cs_Test_card.ivf") if calls.ok else None

    def mux(video, output_file, audio_files, subtitle_files, **kwargs):
        calls.mux = kwargs | {"video": video, "subtitle_files": subtitle_files}
        output_file.write_bytes(b"mkv")
        if calls.mux_error:
            raise calls.mux_error

    monkeypatch.setattr(pipeline, "process_audio", audio)
    monkeypatch.setattr(pipeline, "process_subtitles", subtitles)
    monkeypatch.setattr(pipeline, "encode", encode)
    monkeypatch.setattr(pipeline, "splice_card", splice_card)
    monkeypatch.setattr(pipeline, "mux", mux)
    return calls


# --- probe ---


def test_probe_reports_available(tmp_app_root, reporter, monkeypatch):
    write_subtitle("Cs_A", "EN")
    write_subtitle("Cs_A", "JP")

    keys = make_keys(reporter, monkeypatch, KEYS_DATA)
    probe_usm(write_usm(tmp_app_root, "Cs_A"), keys, reporter)

    assert last_event(reporter, "probe") == {
        "file": "Cs_A.usm",
        "stem": "Cs_A",
        "key": True,
        "version": "5.3",
        "subtitles": ["EN", "JP"],
        "stream_cipher": False,
    }


def test_probe_reports_missing_when_upstream_has_nothing(tmp_app_root, reporter, monkeypatch):
    keys = make_keys(reporter, monkeypatch, {"list": []}, upstream={"list": []})

    probe_usm(write_usm(tmp_app_root, "Cs_A"), keys, reporter)

    data = last_event(reporter, "probe")
    assert data["key"] is False
    assert data["version"] is None
    assert data["subtitles"] == []
    assert reporter.prompts == []


def test_probe_picks_up_an_accepted_upstream_update(tmp_app_root, reporter, monkeypatch):
    """This is why probe goes through Keys. A stem the local file misses is reported with its
    key and version once the update is accepted, without a second probe run."""
    reporter.answer = True
    keys = make_keys(reporter, monkeypatch, {"list": []}, upstream=KEYS_DATA)

    probe_usm(write_usm(tmp_app_root, "Cs_A"), keys, reporter)

    data = last_event(reporter, "probe")
    assert data["key"] is True
    assert data["version"] == "5.3"
    assert len(reporter.prompts) == 1


@pytest.mark.parametrize(
    "group, key",
    [
        ({"audioKey": 5, "aesKey": AES_KEY.hex()}, True),
        ({"videoKey": 111}, False),
    ],
)
def test_probe_of_the_stream_cipher_needs_its_own_keys(
    tmp_app_root, reporter, monkeypatch, group, key
):
    keys_data = {"list": [{"version": "7.1", "videoGroups": [group | {"videos": ["Cs_A"]}]}]}
    keys = make_keys(reporter, monkeypatch, keys_data, upstream=keys_data)

    probe_usm(write_usm(tmp_app_root, "Cs_A", video_header(nonce=1)), keys, reporter)

    data = last_event(reporter, "probe")
    assert data["key"] is key
    assert data["stream_cipher"] is True
    assert reporter.prompts == []


# --- cancel and key fallback ---


class StopDuringDemux(FakeReporter):
    """Stays quiet through process_usm's two pre-demux checkpoints and raises at the first
    one inside the demux loop."""

    def __init__(self, error):
        super().__init__()
        self.error = error
        self.checks = 0

    def checkpoint(self):
        self.checks += 1
        if self.checks > 2:
            raise self.error


@pytest.mark.parametrize("error", [Cancelled, Skipped, KeyboardInterrupt])
@pytest.mark.parametrize("no_cleanup", [False, True])
def test_stop_mid_demux_cleans_partial_files_unless_nc(tmp_path, error, no_cleanup):
    past_checkpoint = b"".join(chunk(b"@SFA", b"x") for _ in range(150))
    usm_file, opts, keys = make_run(tmp_path, chunks=past_checkpoint, no_cleanup=no_cleanup)

    with pytest.raises(error):
        process_usm(usm_file, opts, keys, StopDuringDemux(error))

    assert (tmp_path / "out" / "Cs_Test" / "Cs_Test_0.hca").exists() is no_cleanup


def test_a_late_skip_for_the_previous_file_does_not_skip_the_next(tmp_path, monkeypatch):
    read_fd, write_fd = os.pipe()
    os.write(write_fd, b'{"type": "skip", "file": "Cs_Done.usm"}\n')
    os.close(write_fd)
    reporter = JsonReporter(out=io.StringIO(), stdin=os.fdopen(read_fd, "rb"))
    reporter.event("job_start", file="Cs_Done.usm")
    usm_file, opts, keys = make_run(tmp_path)
    monkeypatch.setattr(pipeline, "find_keys", lambda *args: None)

    process_usm(usm_file, opts, keys, reporter)

    events = [orjson.loads(line) for line in reporter.out.getvalue().splitlines()]
    assert events[-1] == {"type": "job_skipped", "file": "Cs_Test.usm", "reason": "no_key"}


def test_missing_key_falls_back_to_cracking(tmp_path, reporter, monkeypatch):
    cracked = []

    def crack(usm_file, reporter):
        cracked.append(usm_file)
        return Recovery(None, "no IVF video stream in this file")

    monkeypatch.setattr(pipeline, "crack_key", crack)
    monkeypatch.setattr(resources.keys, "fetch_upstream_keys", lambda: None)
    usm_file, opts, _ = make_run(tmp_path)

    process_usm(usm_file, opts, Keys(reporter), reporter)  # a real Keys that misses everywhere

    assert cracked == [usm_file]
    assert ("job_skipped", {"file": "Cs_Test.usm", "reason": "no_key"}) in reporter.events


def test_stream_cipher_without_its_keys_is_skipped(tmp_path, reporter):
    chunks = video_header(nonce=1) + chunk(b"@SFV", b"video")
    usm_file, opts, _ = make_run(tmp_path, chunks=chunks)
    keys = SimpleNamespace(stream_keys=lambda stem: None)

    process_usm(usm_file, opts, keys, reporter)

    assert last_event(reporter, "job_skipped") == {"file": "Cs_Test.usm", "reason": "no_key"}
    assert not (tmp_path / "out" / "Cs_Test").exists()


def test_stream_cipher_decrypts_with_the_keys_of_its_group(
    stub_stages, tmp_path, reporter, monkeypatch
):
    """The nonce comes from the video header and the frame time from each chunk header."""
    nonce, frame_time = 0x0102030405060708, 0x21
    audio_key = 5281416956962385
    iv = nonce.to_bytes(8, "big") + frame_time.to_bytes(4, "big") + bytes(4)
    plain = bytes(range(0x80))
    cipher = AES.new(AES_KEY, AES.MODE_CTR, nonce=b"", initial_value=iv)
    encrypted = plain[:0x40] + cipher.encrypt(plain[0x40:])
    chunks = (
        video_header(nonce)
        + chunk(b"@SFV", encrypted, frame_time=frame_time)
        + chunk(b"@SFA", b"audio")
    )
    usm_file, opts, _ = make_run(tmp_path, chunks=chunks, no_cleanup=True)
    audio_keys = []

    def audio(hca_files, audio_files, key, **kwargs):
        audio_keys.append(key.combined)

    monkeypatch.setattr(pipeline, "process_audio", audio)
    keys = SimpleNamespace(stream_keys=lambda stem: DecryptionKey(audio_key, AES_KEY))

    process_usm(usm_file, opts, keys, reporter)

    assert (tmp_path / "out" / "Cs_Test" / "Cs_Test.ivf").read_bytes() == plain
    assert audio_keys == [audio_key]


# --- full run: output layout and cleanup ---


def test_run_writes_mkv_and_clears_intermediates(stub_stages, tmp_path, reporter):
    usm_file, opts, keys = make_run(tmp_path)

    process_usm(usm_file, opts, keys, reporter)

    work_dir = tmp_path / "out" / "Cs_Test"
    assert [path.name for path in work_dir.iterdir()] == ["Cs_Test.mkv"]
    assert ("result", {
        "file": "Cs_Test.usm",
        "stem": "Cs_Test",
        "output": str(work_dir / "Cs_Test.mkv"),
        "status": "ok",
    }) in reporter.events  # fmt: skip


@pytest.mark.parametrize("error", [CharlotteError("Muxing failed"), OSError("disk full")])
def test_failure_leaves_no_mkv_and_clears_intermediates(stub_stages, tmp_path, reporter, error):
    """A mux that dies mid-write leaves a truncated file behind, and it must not land where
    --skip-existing would take it for a finished one."""
    stub_stages.mux_error = error
    usm_file, opts, keys = make_run(tmp_path)

    with pytest.raises(type(error)):
        process_usm(usm_file, opts, keys, reporter)

    assert not (tmp_path / "out" / "Cs_Test").exists()


def test_finished_video_survives_when_the_old_one_is_open(stub_stages, tmp_path, reporter):
    usm_file, opts, keys = make_run(tmp_path)
    work_dir = tmp_path / "out" / "Cs_Test"
    work_dir.mkdir()
    old_mkv = work_dir / "Cs_Test.mkv"
    old_mkv.write_bytes(b"old")

    # Windows refuses to replace a file that a player has open.
    with open(old_mkv, "rb"), pytest.raises(CharlotteError, match=r"Cs_Test\.mkv\.part"):
        process_usm(usm_file, opts, keys, reporter)

    left = {path.name: path.read_bytes() for path in work_dir.iterdir()}
    assert left == {"Cs_Test.mkv": b"old", "Cs_Test.mkv.part": b"mkv"}


@pytest.mark.parametrize("flat", [False, True])
def test_no_cleanup_keeps_intermediates(stub_stages, tmp_path, reporter, flat):
    usm_file, opts, keys = make_run(tmp_path, no_cleanup=True, flat=flat)

    process_usm(usm_file, opts, keys, reporter)

    work_dir = tmp_path / "out" / "Cs_Test"
    assert (work_dir / "Cs_Test.ivf").is_file()
    assert (work_dir / "Cs_Test_0.hca").is_file()


def test_flat_lifts_the_mkv_and_drops_the_work_dir(stub_stages, tmp_path, reporter):
    usm_file, opts, keys = make_run(tmp_path, flat=True)

    process_usm(usm_file, opts, keys, reporter)

    assert (tmp_path / "out" / "Cs_Test.mkv").is_file()
    assert not (tmp_path / "out" / "Cs_Test").exists()


@pytest.mark.parametrize(
    "flat, existing",
    [(False, "Cs_Test/Cs_Test.mkv"), (True, "Cs_Test.mkv")],
    ids=["nested", "flat"],
)
def test_skip_existing_stops_before_the_key_lookup(tmp_path, reporter, flat, existing):
    """-se is a resume switch, and a missing key must not turn a skip into a failure."""
    usm_file, opts, _ = make_run(tmp_path, skip_existing=True, flat=flat)
    existing = tmp_path / "out" / existing
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_bytes(b"already here")

    process_usm(usm_file, opts, SimpleNamespace(decryption_key=forbid_call), reporter)

    assert ("job_skipped", {"file": "Cs_Test.usm", "reason": "exists"}) in reporter.events
    assert existing.read_bytes() == b"already here"


# --- hard-sub ---


def test_hard_sub_burns_the_default_language_with_no_soft_tracks(stub_stages, tmp_path, reporter):
    """The encode's ffmpeg gets the audio but no subtitle inputs and writes a .part that
    becomes the final .mkv, with no second mux."""
    usm_file, opts, keys = make_run(tmp_path, hard_sub=True, default_subtitle="JP")

    process_usm(usm_file, opts, keys, reporter)

    work_dir = tmp_path / "out" / "Cs_Test"
    ffmpeg_args = stub_stages.encode["ffmpeg_args"]
    assert stub_stages.encode["source"] == work_dir / "Cs_Test.ivf"
    assert stub_stages.encode["filtered"] is False
    assert "Cs_Test_JP.ass" in flag_value(ffmpeg_args, "-vf")
    assert input_files(ffmpeg_args) == [str(work_dir / "Cs_Test_0.flac")]
    assert ffmpeg_args[-1] == str(work_dir / "Cs_Test.mkv.part")
    assert (work_dir / "Cs_Test.mkv").read_bytes() == b"hevc"
    assert not (work_dir / "Cs_Test.mkv.part").exists()
    assert stub_stages.mux is None


def test_hard_sub_with_vapoursynth_encodes_once(stub_stages, tmp_path, reporter):
    usm_file, opts, keys = make_run(tmp_path, hard_sub=True, vapoursynth=True)

    process_usm(usm_file, opts, keys, reporter)

    assert stub_stages.encode["filtered"] is True
    assert "Cs_Test_EN.ass" in flag_value(stub_stages.encode["ffmpeg_args"], "-vf")
    assert stub_stages.mux is None


def test_hard_sub_without_the_default_language_skips_the_encode(
    stub_stages, tmp_path, reporter, monkeypatch, caplog
):
    monkeypatch.setattr(pipeline, "encode", forbid_call)
    usm_file, opts, keys = make_run(tmp_path, hard_sub=True, default_subtitle="DE")

    process_usm(usm_file, opts, keys, reporter)

    assert "No DE subtitle" in caplog.text
    assert stub_stages.mux is not None


# --- upscale ---


def test_upscale_alone_encodes_without_the_filter(stub_stages, tmp_path, reporter):
    usm_file, opts, keys = make_run(tmp_path, upscale=2160)

    process_usm(usm_file, opts, keys, reporter)

    assert stub_stages.encode["upscale"] == 2160
    assert stub_stages.encode["filtered"] is False
    assert stub_stages.mux is None


# --- effect cards ---


@pytest.fixture
def effect_card(monkeypatch):
    """The subsetter cannot open these fonts, because they are names only."""
    sound = CardSound(Path("Sound.flac"), 110.129, 0.74)
    card = SimpleNamespace(first=20, frames=[[]] * 10, sound=sound)
    monkeypatch.setattr(pipeline, "find_card", lambda stem: card if stem == "Cs_Test" else None)
    monkeypatch.setattr(pipeline, "subset_fonts", lambda *args: [])
    return card


def test_a_card_alone_is_spliced_into_the_lossless_video(
    stub_stages, effect_card, tmp_path, reporter
):
    font = tmp_path / "font" / "zh-cn.ttf"
    usm_file, opts, keys = make_run(tmp_path, effect_cards=True, fonts=[font])

    process_usm(usm_file, opts, keys, reporter)

    subs = tmp_path / "out" / "Cs_Test" / "subs"
    expected = CardJob("Cs_Test", "EN", font.parent, subs, effect_card.sound, range(20, 30))
    assert stub_stages.spliced_card == expected
    assert stub_stages.sounds == [effect_card.sound]
    assert stub_stages.encode is None
    assert stub_stages.mux["video"].name == "Cs_Test_card.ivf"
    assert last_event(reporter, "result")["status"] == "ok"


def test_effect_cards_and_hard_sub_share_one_encode(stub_stages, effect_card, tmp_path, reporter):
    font = tmp_path / "font" / "zh-cn.ttf"
    usm_file, opts, keys = make_run(tmp_path, effect_cards=True, hard_sub=True, fonts=[font])

    process_usm(usm_file, opts, keys, reporter)

    assert stub_stages.encode["card"].language == "EN"
    assert stub_stages.encode["filtered"] is True
    assert "Cs_Test_EN.ass" in flag_value(stub_stages.encode["ffmpeg_args"], "-vf")
    assert stub_stages.spliced_card is None
    assert stub_stages.mux is None


def test_effect_card_is_not_drawn_without_its_font(
    stub_stages, effect_card, tmp_path, reporter, monkeypatch, caplog
):
    """With nothing else asking for an encode, the cutscene stays lossless and its
    dubs do not get the card's sound."""
    monkeypatch.setattr(pipeline, "encode", forbid_call)
    monkeypatch.setattr(pipeline, "splice_card", forbid_call)
    usm_file, opts, keys = make_run(tmp_path, effect_cards=True, fonts=[tmp_path / "ja-jp.ttf"])

    process_usm(usm_file, opts, keys, reporter)

    assert "zh-cn.ttf was not found" in caplog.text
    assert stub_stages.sounds == [None]
    assert stub_stages.mux is not None


def test_failed_card_splice_takes_the_card_sound_out_again(
    stub_stages, effect_card, tmp_path, reporter
):
    """The lossless copy shows no card, and the dubs already hold its sound by then."""
    stub_stages.ok = False
    font = tmp_path / "font" / "zh-cn.ttf"
    usm_file, opts, keys = make_run(tmp_path, effect_cards=True, fonts=[font])

    process_usm(usm_file, opts, keys, reporter)

    assert stub_stages.sounds == [effect_card.sound, None]
    assert stub_stages.mux["video"].name == "Cs_Test.ivf"
    assert last_event(reporter, "result")["status"] == "encode_failed"


def test_failed_encode_of_a_card_names_each_fallback(
    stub_stages, effect_card, tmp_path, reporter, caplog
):
    """The splice still runs after a failed encode, and the video only goes lossless when that
    fails too."""
    stub_stages.ok = False
    font = tmp_path / "font" / "zh-cn.ttf"
    usm_file, opts, keys = make_run(tmp_path, effect_cards=True, vapoursynth=True, fonts=[font])

    process_usm(usm_file, opts, keys, reporter)

    warnings = [record.getMessage() for record in caplog.records if record.levelname == "WARNING"]
    assert warnings == [
        "Encode failed, re-encoding only the name card instead: Cs_Test",
        "Encode failed, falling back to a lossless mux: Cs_Test",
    ]


def test_failed_encode_falls_back_to_soft_subtitles(stub_stages, tmp_path, reporter):
    """The lossless copy with every language as a soft track is still a usable output. The
    fallback mux therefore runs like any other run and leaves no .part behind."""
    stub_stages.ok = False
    usm_file, opts, keys = make_run(tmp_path, hard_sub=True)

    process_usm(usm_file, opts, keys, reporter)

    work_dir = tmp_path / "out" / "Cs_Test"
    soft_subtitles = [path.name for path in stub_stages.mux["subtitle_files"]]
    assert soft_subtitles == ["Cs_Test_EN.ass", "Cs_Test_JP.ass"]
    assert (work_dir / "Cs_Test.mkv").read_bytes() == b"mkv"
    assert not (work_dir / "Cs_Test.mkv.part").exists()


def test_batch_names_the_files_whose_encode_failed(stub_stages, tmp_path, reporter, caplog):
    """The .mkv exists either way, and an overnight batch would otherwise look like it worked."""
    stub_stages.ok = False
    usm_file, opts, keys = make_run(tmp_path, vapoursynth=True)

    assert process_all([usm_file], opts, keys, reporter) == 0

    assert last_event(reporter, "result")["status"] == "encode_failed"
    summary = [record.getMessage() for record in caplog.records][-2:]
    assert summary == [
        "1 file(s) failed to encode and were saved without it:",
        "  Cs_Test.usm",
    ]


# --- subtitles ---


def test_empty_subtitle_named_not_converted(tmp_app_root, out_dir, caplog):
    """Upstream ships zero-byte .srt files for languages a cutscene was never localized into.
    Naming them keeps the run from looking like it lost a track."""
    write_subtitle("Cs_A", "DE")
    write_subtitle("Cs_A", "EN", text="")

    ass_files = process_subtitles("Cs_A", out_dir)

    assert [path.name for path in ass_files] == ["Cs_A_DE.ass"]
    assert "Skipping empty subtitles: English" in caplog.text


def test_unparseable_subtitle_warned_apart_from_empty_ones(tmp_app_root, out_dir, caplog):
    """A non-empty file that yields no dialogue gets its own warning, because listing it
    alongside the untranslated ones would mislead."""
    write_subtitle("Cs_A", "EN", text="nothing that parses")

    assert process_subtitles("Cs_A", out_dir) == []
    assert "Could not parse subtitle: Cs_A_EN.srt" in caplog.text
    assert "empty subtitles" not in caplog.text


def test_one_bad_subtitle_does_not_sink_the_rest(tmp_app_root, out_dir, monkeypatch, caplog):
    write_subtitle("Cs_A", "DE")
    write_subtitle("Cs_A", "EN")
    real_ass = pipeline.ASS

    def flaky(sub_file, lang):
        if lang == "DE":
            raise OSError("locked")
        return real_ass(sub_file, lang)

    monkeypatch.setattr(pipeline, "ASS", flaky)

    ass_files = process_subtitles("Cs_A", out_dir)

    assert [path.name for path in ass_files] == ["Cs_A_EN.ass"]
    assert "Failed to process Cs_A_DE.srt: locked" in caplog.text


# --- key recovery ---


def test_crack_reports_key_and_video_key(tmp_app_root, reporter, monkeypatch):
    """videoKey is the keys.json half, the combined key minus the filename hash."""
    combined = (calculate_key_from_filename("Cs_A") + 777) & 0xFFFFFFFFFFFFFF
    monkeypatch.setattr(pipeline, "crack_key", lambda f, r: Recovery(DecryptionKey(combined), ""))

    crack_usm(tmp_app_root / "Cs_A.usm", reporter)

    assert last_event(reporter, "crack") == {
        "file": "Cs_A.usm",
        "stem": "Cs_A",
        "key": combined,
        "video_key": 777,
        "reason": "",
    }


def test_crack_failure_keeps_the_same_event_shape(tmp_app_root, reporter, monkeypatch):
    monkeypatch.setattr(pipeline, "crack_key", lambda f, r: Recovery(None, "no IVF video stream"))

    crack_usm(tmp_app_root / "Cs_A.usm", reporter)

    assert last_event(reporter, "crack") == {
        "file": "Cs_A.usm",
        "stem": "Cs_A",
        "key": None,
        "video_key": None,
        "reason": "no IVF video stream",
    }


@pytest.mark.parametrize(
    "error, event",
    [
        (
            CharlotteError("Corrupt USM chunk"),
            ("error", {"file": "Cs_Bad.usm", "message": "Corrupt USM chunk"}),
        ),
        (Skipped(), ("job_skipped", {"file": "Cs_Bad.usm", "reason": "requested"})),
    ],
    ids=["unreadable", "skipped"],
)
def test_crack_batch_carries_on_past_a_failed_file(
    tmp_app_root, reporter, monkeypatch, error, event
):
    def crack(usm_file, reporter):
        if usm_file.name == "Cs_Bad.usm":
            raise error
        return Recovery(DecryptionKey(0), "")

    monkeypatch.setattr(pipeline, "crack_key", crack)

    crack_all([tmp_app_root / "Cs_Bad.usm", tmp_app_root / "Cs_A.usm"], reporter)

    # crack_all opens a job_start per file like process_usm does, because the GUI attaches
    # progress to the last one.
    assert [kind for kind, _ in reporter.events] == [
        "job_start",
        event[0],
        "job_start",
        "crack",
        "crack_summary",
    ]
    assert reporter.events[1] == event
    assert reporter.events[-1][1] == {"recovered": 1, "unrecovered": 1}


def test_crack_batch_stops_cleanly_on_cancel(tmp_app_root, reporter, monkeypatch):
    def crack(usm_file, reporter):
        raise Cancelled

    monkeypatch.setattr(pipeline, "crack_key", crack)

    crack_all([tmp_app_root / "Cs_A.usm", tmp_app_root / "Cs_B.usm"], reporter)

    assert reporter.events == [
        ("job_start", {"file": "Cs_A.usm", "stem": "Cs_A"}),
        ("cancelled", {"file": "Cs_A.usm"}),
    ]
