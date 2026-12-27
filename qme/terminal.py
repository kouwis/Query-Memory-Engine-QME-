"""Did somebody type a line in the terminal while the program was waiting?

We only look, we do not read it. So when you press Run in VS Code while a script waits in show(), the script ends,
and the terminal gets your command and starts the new run.
"""
import sys

try:
    import msvcrt  # only Windows has it
except ImportError:
    msvcrt = None
    import select


def something_typed():
    if sys.stdin is None or not sys.stdin.isatty():
        return False                    # no keyboard: a pipe, or a program without a window
    if msvcrt:
        return bool(msvcrt.kbhit())
    return bool(select.select([sys.stdin], [], [], 0)[0])
