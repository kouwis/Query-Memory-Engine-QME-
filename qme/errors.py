"""The problems that stop the memory. While you ask, they never reach you: PostgreSQL answers instead."""


class NotForMemory(Exception):
    """The memory cannot answer this question. The message says why."""


class Interrupted(Exception):
    """The table changed so much while we were reading it that the read is useless."""


class Busy(RuntimeError):
    """Somebody writes into a table for a long time, and we need it for a moment."""
