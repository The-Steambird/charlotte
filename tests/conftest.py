import contextlib
import os
import struct
import subprocess
import types

from itertools import pairwise

import pytest

import resources.fonts
import resources.keys
import resources.subtitles
import utils.ffmpeg

from utils.reporter import Reporter, Task


# The tests expect English on any machine. This is set at import and not in a fixture, because
# importing main translates its help texts before any fixture runs.
os.environ["CHARLOTTE_LANG"] = "en-US"


def chunk(
    sig: bytes, payload: bytes, channel: int = 0, data_type: int = 0, frame_time: int = 0
) -> bytes:
    data_size = 0x18 + len(payload)
    header = struct.pack(">4sIxBHB2xBI12x", sig, data_size, 0x18, 0, channel, data_type, frame_time)
    return header + payload


def video_header(nonce: int | None = None) -> bytes:
    """A VIDEO_HDRINFO chunk, carrying the nonce column 7.1 added when one is given."""
    columns = [("width", 0x54, struct.pack(">I", 1920))]
    if nonce is not None:
        columns.append(("nonce", 0x56, struct.pack(">Q", nonce)))

    strings = b"VIDEO_HDRINFO\x00"
    schema = b""
    for name, flags, _ in columns:
        schema += struct.pack(">BI", flags, len(strings))
        strings += name.encode() + b"\x00"
    row = b"".join(value for _, _, value in columns)

    rows_at = 24 + len(schema)
    strings_at = rows_at + len(row)
    table = struct.pack(
        ">HHIIIHHI", 1, rows_at, strings_at, strings_at + len(strings), 0, len(columns),
        len(row), 1,
    ) + schema + row + strings  # fmt: skip
    return chunk(b"@SFV", b"@UTF" + struct.pack(">I", len(table)) + table, data_type=1)


def flag_value(cmd, flag):
    return cmd[cmd.index(flag) + 1]


def input_files(cmd):
    return [value for flag, value in pairwise(cmd) if flag == "-i"]


def forbid_call(*args, **kwargs):
    pytest.fail("Must not be called on this code path")


def require_in_ffmpeg(listing: str, names: tuple[str, ...]) -> None:
    if not utils.ffmpeg.ffmpeg_path().exists():
        pytest.skip("bundled ffmpeg.exe is not present")
    listed = subprocess.run(
        [str(utils.ffmpeg.ffmpeg_path()), "-hide_banner", listing],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for name in names:
        if f" {name} " not in listed:
            pytest.skip(f"bundled ffmpeg was built without {name}")


def require_filters(*names: str) -> None:
    """Skips a test that runs the bundled ffmpeg when it is missing or lacks one of the filters."""
    require_in_ffmpeg("-filters", names)


def require_encoders(*names: str) -> None:
    require_in_ffmpeg("-encoders", names)


@pytest.fixture
def ffmpeg(monkeypatch):
    capture = types.SimpleNamespace(cmd=None, input=None, returncode=0, stderr=b"")

    def communicate(input):
        capture.input = input
        return None, capture.stderr

    def fake_popen(cmd, **kwargs):
        capture.cmd = cmd
        return types.SimpleNamespace(returncode=capture.returncode, communicate=communicate)

    monkeypatch.setattr(utils.ffmpeg.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(utils.ffmpeg, "leave_efficiency_mode", lambda process: None)
    return capture


class FakeReporter(Reporter):
    def __init__(self, answer: bool = False):
        self.answer = answer
        self.logs = []
        self.events = []
        self.prompts = []
        self.tasks = []
        self.progress = []
        self.open_tasks = 0

    def log(self, level, msg):
        self.logs.append((level, msg))

    @contextlib.contextmanager
    def task(self, stage, total, unit):
        self.tasks.append((stage, total, unit))
        self.open_tasks += 1
        try:
            yield Task(self, stage, total)
        finally:
            self.open_tasks -= 1

    def update_task(self, handle, current, total):
        self.progress.append((handle, current))

    def ask(self, prompt, *, default=False):
        self.prompts.append(prompt)
        return self.answer

    def event(self, kind, **data):
        self.events.append((kind, data))


@pytest.fixture
def reporter():
    return FakeReporter()


@pytest.fixture
def out_dir(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    return out


@pytest.fixture(autouse=True)
def tmp_app_root(tmp_path, monkeypatch):
    for module in (resources.keys, resources.subtitles, resources.fonts):
        monkeypatch.setattr(module, "app_root", lambda: tmp_path)
    return tmp_path
