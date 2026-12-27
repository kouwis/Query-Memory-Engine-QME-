"""Every number you can change, in one place."""
from dataclasses import dataclass


@dataclass
class Settings:
    memory_file: str = "qme_memory.duckdb"

    # ----- time budget: how much longer may a question take, so that more is remembered?
    extra_time: float = 0.20            # 20% longer
    least_extra_seconds: float = 0.2    # quick questions may always take this much longer
    sample_percent: float = 1           # an extra column is first tried on 1% of the table
    sample_rows: int = 200_000          # and never on more rows than this
    many_values: int = 1000             # a column with more different values is not added
    max_rows: int = None                # a bigger summary is not kept. None: QME decides
    piece_seconds: float = 0.5          # the table is read in pieces of about this long
    times_faster: float = 3             # hard questions: keep a summary only if it is 3 times faster

    # ----- column picker: guess the columns of the next question
    guess: bool = True
    wrong_guesses: int = 3              # stop guessing after 3 wrong guesses in a row

    # ----- cleaner: keep the memory small
    memory_mb: float = None             # None: 30% of the size of the big tables, and at least 200 MB
    clean_at: float = 0.90              # start cleaning when the memory is 90% full
    clean_to: float = 0.70              # and stop when it is back at 70%
    max_age_days: float = 7             # a summary that nobody used for 7 days leaves
    names_leave_with_column: bool = True    # the dictionary forgets a column that left the memory

    # ----- shared reads: many people ask at the same moment
    wait_seconds: float = 0.2           # a slow question waits this long for similar ones

    # ----- the optional AI
    ai_sees_values: bool = False        # may the AI see values from your tables?

    # ----- only when PostgreSQL does not tell QME about changes
    max_minutes_without_log: float = 24 * 60    # then the memory is thrown away after a day
