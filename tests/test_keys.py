import orjson
import pytest

import resources.keys

from conftest import forbid_call
from resources.keys import (
    DecryptionKey,
    Keys,
    calculate_key_from_filename,
    find_video_key,
    find_video_version,
)
from utils.errors import CharlotteError


FLAT_KEYS = {"list": [{"version": "2.0", "videoKey": 111, "videos": ["Cs_A", "Cs_B"]}]}
GROUPED_KEYS = {
    "list": [{"version": "5.3", "videoGroups": [{"videoKey": 222, "videos": ["Cs_C"]}]}]
}
UPSTREAM_WITH_NEW_KEY = {
    "list": FLAT_KEYS["list"] + [{"videoKey": 333, "videos": ["Cs_New", "Cs_New2"]}]
}
AES_HEX = "f9e9e1c5cf3a68deffa0a4d3df665836"
# The audioKey is used as it is, because from 7.1 on the file name is no longer part of the key.
STREAM_KEYS_OF_5 = DecryptionKey(5, bytes.fromhex(AES_HEX))
STREAM_KEYS = {
    "list": [
        {
            "version": "7.1",
            "videoGroups": [
                {"audioKey": 5, "aesKey": AES_HEX, "videos": ["Cs_Both"]},
                {"audioKey": 6, "videos": ["Cs_AudioOnly"]},
            ],
        }
    ]
}


def write_keys(root, data):
    path = root / "keys.json"
    path.write_bytes(orjson.dumps(data))
    return path


def read_keys(root):
    return orjson.loads((root / "keys.json").read_bytes())


@pytest.mark.parametrize(
    "stem, key",
    [
        ("Cs_NodKrai_AQ60161901_BSHMO_Boy", 24858672235870171),
        ("MDAQ001_OPNew_Part1", 2180990),
        ("MDAQ001_OPNew_Part2_PlayerGirl", 2180990),
    ],
)
def test_filename_key_of_real_files(stem, key):
    """The expected values come from the videos themselves, so they don't depend on the function we
    test. Each one is the combined key that --crack recovers, minus the videoKey in keys.json."""
    assert calculate_key_from_filename(stem) == key


def test_find_key_in_flat_and_grouped_lists():
    assert find_video_key(FLAT_KEYS, "Cs_B") == 111
    assert find_video_key(GROUPED_KEYS, "Cs_C") == 222
    assert find_video_key(FLAT_KEYS, "Cs_X") is None
    assert find_video_key(GROUPED_KEYS, "Cs_X") is None
    assert find_video_key({}, "Cs_A") is None


def test_find_version_comes_from_the_entry_not_the_group():
    assert find_video_version(FLAT_KEYS, "Cs_B") == "2.0"
    assert find_video_version(GROUPED_KEYS, "Cs_C") == "5.3"
    assert find_video_version(FLAT_KEYS, "Cs_X") is None


def test_local_hit_skips_network(tmp_app_root, reporter, monkeypatch):
    write_keys(tmp_app_root, FLAT_KEYS)
    monkeypatch.setattr(resources.keys, "fetch_upstream_keys", forbid_call)
    assert Keys(reporter).get("Cs_A") == 111
    assert reporter.prompts == []


def test_manual_key_skips_disk_and_network(reporter, monkeypatch):
    monkeypatch.setattr(resources.keys, "fetch_upstream_keys", forbid_call)
    assert Keys(reporter, manual_key="42").get("Cs_Anything") == 42
    stream_keys = Keys(reporter, manual_key=f"5 : {AES_HEX}").stream_keys("Cs_Anything")
    assert stream_keys == STREAM_KEYS_OF_5
    assert reporter.prompts == []


@pytest.mark.parametrize(
    "manual_key, lookup",
    [
        (f"5:{AES_HEX}", "get"),
        ("12345", "stream_keys"),
        ("5:abcd", "stream_keys"),
        (f"-5:{AES_HEX}", "stream_keys"),
    ],
    ids=["stream-keys-for-an-old-file", "video-key-for-a-7.1-file", "short-aes-key", "negative"],
)
def test_malformed_manual_key_fails_the_file(reporter, monkeypatch, manual_key, lookup):
    monkeypatch.setattr(resources.keys, "fetch_upstream_keys", forbid_call)
    keys = Keys(reporter, manual_key=manual_key)
    with pytest.raises(CharlotteError):
        getattr(keys, lookup)("Cs_A")


def test_stream_keys_need_both_fields_of_the_group(tmp_app_root, reporter, monkeypatch):
    write_keys(tmp_app_root, STREAM_KEYS)
    monkeypatch.setattr(resources.keys, "fetch_upstream_keys", lambda: None)

    keys = Keys(reporter)

    assert keys.stream_keys("Cs_Both") == STREAM_KEYS_OF_5
    assert keys.stream_keys("Cs_AudioOnly") is None


def test_missing_file_and_no_upstream_is_not_fatal(reporter, monkeypatch):
    """The run goes on with an empty key set. For cutscenes from before 7.1, the key can still be
    recovered from the video."""
    monkeypatch.setattr(resources.keys, "fetch_upstream_keys", lambda: None)
    assert Keys(reporter).get("Cs_A") is None


def test_missing_file_fetched_and_saved(tmp_app_root, reporter, monkeypatch):
    monkeypatch.setattr(resources.keys, "fetch_upstream_keys", lambda: orjson.dumps(FLAT_KEYS))
    assert Keys(reporter).get("Cs_A") == 111
    assert read_keys(tmp_app_root) == FLAT_KEYS


def test_broken_upstream_file_reads_as_no_key(tmp_app_root, reporter, monkeypatch):
    """An outside PR can break the file upstream, because CI doesn't check keys.json. It is then
    read as having no key, and the batch goes on."""
    write_keys(tmp_app_root, FLAT_KEYS)
    monkeypatch.setattr(resources.keys, "fetch_upstream_keys", lambda: b"{not json")
    assert Keys(reporter).get("Cs_X") is None
    assert reporter.prompts == []


def test_a_broken_local_file_is_left_for_the_user_to_fix(tmp_app_root, reporter, monkeypatch):
    """Users paste captured keys into keys.json by hand. To keep those keys, no update is offered
    when the file has a typo in it."""
    broken = b'{"list": [{"videoKey": 111, "videos": ["Cs_A"]},]}'
    (tmp_app_root / "keys.json").write_bytes(broken)
    monkeypatch.setattr(resources.keys, "fetch_upstream_keys", forbid_call)

    assert Keys(reporter).get("Cs_A") is None
    assert (tmp_app_root / "keys.json").read_bytes() == broken


def test_new_upstream_key_accepted_once_for_the_run(tmp_app_root, reporter, monkeypatch):
    write_keys(tmp_app_root, FLAT_KEYS)
    monkeypatch.setattr(
        resources.keys, "fetch_upstream_keys", lambda: orjson.dumps(UPSTREAM_WITH_NEW_KEY)
    )
    reporter.answer = True

    keys = Keys(reporter)
    assert keys.get("Cs_New") == 333
    assert keys.get("Cs_New2") == 333
    assert len(reporter.prompts) == 1
    assert read_keys(tmp_app_root) == UPSTREAM_WITH_NEW_KEY


def test_new_upstream_key_declined(tmp_app_root, reporter, monkeypatch):
    write_keys(tmp_app_root, FLAT_KEYS)
    monkeypatch.setattr(
        resources.keys, "fetch_upstream_keys", lambda: orjson.dumps(UPSTREAM_WITH_NEW_KEY)
    )
    reporter.answer = False

    keys = Keys(reporter)
    assert keys.get("Cs_New") is None
    assert read_keys(tmp_app_root) == FLAT_KEYS
    assert keys.get("Cs_New") is None
    assert len(reporter.prompts) == 1


def test_decryption_key_adds_the_filename_key(tmp_app_root, reporter, monkeypatch):
    write_keys(tmp_app_root, FLAT_KEYS)
    monkeypatch.setattr(resources.keys, "fetch_upstream_keys", forbid_call)

    key = Keys(reporter).decryption_key("Cs_A")

    combined = (calculate_key_from_filename("Cs_A") + 111) & 0xFFFFFFFFFFFFFF
    assert key == DecryptionKey(combined)
