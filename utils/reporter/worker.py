from contextlib import ExitStack, contextmanager
from queue import Empty

from utils.errors import Cancelled, Skipped
from utils.reporter.base import Reporter, Task


class QueueReporter(Reporter):
    """Runs in the VapourSynth worker process and puts its log lines and progress on the queue for
    relay_worker() in the parent to replay. The worker shouldn't write to stdout or stderr itself
    since the parent uses them for its log lines and, in --json mode, for the event stream."""

    def __init__(self, queue):
        self.queue = queue

    def log(self, level, msg):
        self.queue.put(("log", level, msg))

    @contextmanager
    def task(self, stage, total, unit):
        self.queue.put(("task_start", stage, total, unit))
        yield Task(self, stage, total)

    def update_task(self, handle, current, total):
        self.queue.put(("progress", handle, current))


def relay_worker(reporter: Reporter, queue, process, stop):
    """Replays the messages in the worker's queue on `reporter` and returns the worker's result,
    True or False, or None if the worker died without sending one."""
    tasks = {}
    with ExitStack() as stack:

        def relay(msg):
            match msg:
                case ("log", level, text):
                    reporter.log(level, text)
                case ("task_start", stage, total, unit):
                    tasks[stage] = stack.enter_context(reporter.task(stage, total=total, unit=unit))
                case ("progress", stage, current):
                    tasks[stage].set_completed(current)

        try:
            while process.is_alive():
                reporter.checkpoint()
                try:
                    # The timeout is short so that a cancel or skip from the frontend is noticed
                    # quickly.
                    msg = queue.get(timeout=0.2)
                except Empty:
                    continue
                if msg[0] == "result":
                    return msg[1]
                relay(msg)
        except Cancelled, Skipped, KeyboardInterrupt:
            # Sets `stop` to make the worker kill its ffmpeg, which terminate() doesn't do. A worker
            # that is still building the clip has no ffmpeg yet and might take a long time to notice
            # the flag, so it is terminated after 5 seconds. A worker with a running ffmpeg exits
            # within 0.4 seconds (measured 2027-01-01).
            stop.set()
            process.join(5.0)
            if process.is_alive():
                process.terminate()
                process.join()
            raise

        # Messages the worker sent right before it exited can still be waiting in the queue after
        # is_alive() turned false.
        while True:
            try:
                msg = queue.get_nowait()
            except Empty:
                return None
            if msg[0] == "result":
                return msg[1]
            relay(msg)
