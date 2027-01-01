class CharlotteError(Exception):
    """Raised for failures that we expect, such as an invalid key. The batch loops in pipeline.py
    report it for the file and continue with the next one."""


class Cancelled(Exception):
    """Raised to end the run when the frontend cancels it."""


class Skipped(Exception):
    """The frontend asked to drop the current file and carry on with the batch."""
