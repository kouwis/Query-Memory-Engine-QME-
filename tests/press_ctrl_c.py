"""Run a program for some seconds and then press Ctrl+C:  python tests/press_ctrl_c.py 60 examples/demo.py ..."""
import os
import signal
import subprocess
import sys
import time


def run_and_press(seconds, program):
    child = subprocess.Popen([sys.executable, *program], stderr=subprocess.STDOUT)
    signal.signal(signal.SIGINT, signal.SIG_IGN)            # the key is for the program, not for us
    time.sleep(seconds)
    print("pressing Ctrl+C, still running:", child.poll() is None, flush=True)
    if os.name == "nt":
        os.kill(0, signal.CTRL_C_EVENT)                     # everybody in this window gets it
    else:
        child.send_signal(signal.SIGINT)
    print("it ended with", child.wait(90), flush=True)


if __name__ == "__main__":
    if os.name == "nt" and sys.argv[1] != "inside":         # a window of its own, so that nobody else gets the key
        with open("ctrl_c.txt", "w") as out:
            subprocess.run([sys.executable, __file__, "inside", *sys.argv[1:]], stdout=out, stderr=out,
                           creationflags=subprocess.CREATE_NEW_CONSOLE)
        print(open("ctrl_c.txt", encoding="utf-8", errors="replace").read())
    else:
        words = [word for word in sys.argv[1:] if word != "inside"]
        run_and_press(float(words[0]), words[1:])
