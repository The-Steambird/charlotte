import queue
import threading

import pytest

from conftest import FakeReporter
from utils.errors import Cancelled, Skipped
from utils.reporter.worker import QueueReporter, relay_worker


class CancellingReporter(FakeReporter):
    def cancel_requested(self):
        return True


class SkippingReporter(FakeReporter):
    def skip_requested(self):
        return True


class InterruptedReporter(FakeReporter):
    def checkpoint(self):
        raise KeyboardInterrupt


class FakeProcess:
    def __init__(self, live_polls: int = 10, stubborn: bool = False):
        self.live_polls = live_polls
        self.stubborn = stubborn
        self.terminated = False

    def is_alive(self):
        self.live_polls -= 1
        return self.live_polls >= 0

    def terminate(self):
        self.terminated = True
        self.live_polls = 0

    def join(self, timeout=None):
        if not self.stubborn:
            self.live_polls = 0


def relay(reporter, q, process=None):
    return relay_worker(reporter, q, process or FakeProcess(), threading.Event())


def loaded_queue(*messages):
    q = queue.Queue()
    for message in messages:
        q.put(message)
    return q


# --- QueueReporter (the producer, inside the worker process) ---


def test_queue_reporter_forwards_calls():
    q = queue.Queue()
    reporter = QueueReporter(q)

    reporter.log("warning", "slow")
    with reporter.task("ffmpeg", 10, unit="frame") as task:
        task.advance(3)

    assert list(q.queue) == [
        ("log", "warning", "slow"),
        ("task_start", "ffmpeg", 10, "frame"),
        ("progress", "ffmpeg", 3),
    ]


# --- relay_worker (the consumer, back in the parent) ---


def test_relay_replays_messages_onto_the_reporter(reporter):
    q = loaded_queue(
        ("log", "info", "filtering"),
        ("task_start", "ffmpeg", 100, "frame"),
        ("progress", "ffmpeg", 40),
        ("progress", "ffmpeg", 100),
        ("result", True),
    )

    assert relay(reporter, q) is True
    assert reporter.logs == [("info", "filtering")]
    assert reporter.tasks == [("ffmpeg", 100, "frame")]
    assert reporter.progress == [("ffmpeg", 40), ("ffmpeg", 100)]


def test_relay_drains_a_result_the_dying_worker_left_behind(reporter):
    """is_alive() can go false with the result still in flight, because the queue feeder
    flushes as the process exits."""
    q = loaded_queue(("log", "info", "done"), ("result", True))

    assert relay(reporter, q, FakeProcess(live_polls=0)) is True
    assert reporter.logs == [("info", "done")]


def test_relay_returns_none_when_the_worker_sent_no_result(reporter):
    assert relay(reporter, queue.Queue(), FakeProcess(live_polls=0)) is None


@pytest.mark.parametrize(
    "stopping, error",
    [
        (CancellingReporter, Cancelled),
        (SkippingReporter, Skipped),
        (InterruptedReporter, KeyboardInterrupt),
    ],
    ids=["cancel", "skip", "ctrl-c"],
)
def test_relay_stop_asks_the_worker_to_kill_its_ffmpeg(stopping, error):
    """terminate() would orphan the worker's ffmpeg, which keeps encoding for minutes."""
    process, stop = FakeProcess(), threading.Event()

    with pytest.raises(error):
        relay_worker(stopping(), loaded_queue(("result", True)), process, stop)

    assert stop.is_set()
    assert not process.terminated


def test_relay_terminates_a_worker_that_ignores_the_stop():
    process = FakeProcess(stubborn=True)

    with pytest.raises(Cancelled):
        relay(CancellingReporter(), loaded_queue(), process)

    assert process.terminated


def test_relay_closes_open_tasks_on_cancel():
    """A cancel mid-filter must not strand the progress bar on screen."""

    class CancelAfterStart(FakeReporter):
        def cancel_requested(self):
            return bool(self.tasks)  # quiet until the worker's task is open

    reporter = CancelAfterStart()
    q = loaded_queue(("task_start", "ffmpeg", 100, "frame"), ("result", True))

    with pytest.raises(Cancelled):
        relay(reporter, q)

    assert reporter.tasks == [("ffmpeg", 100, "frame")]
    assert reporter.open_tasks == 0
