"""The two problems that stop the memory. They never reach the user: PostgreSQL answers instead."""


class NotForMemory(Exception):
    """The memory cannot answer this question. The message says why."""


class Interrupted(Exception):
    """The table changed so much while we were reading it that the read is useless."""
