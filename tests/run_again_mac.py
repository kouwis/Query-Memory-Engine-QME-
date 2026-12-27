"""zsh in a terminal: type the command, and type it again while the script waits in show()."""
import os, pty, select, subprocess, sys, time
keyboard, terminal = pty.openpty()
shell = subprocess.Popen(["zsh", "-i"], stdin=terminal, stdout=terminal, stderr=terminal, start_new_session=True)
seen = ""
time.sleep(2)
for times in (1, 2, 3):
    os.write(keyboard, f"{sys.argv[1]} {sys.argv[2]}\n".encode())
    end = time.time() + 40
    while seen.count("the dashboard stays open") < times and time.time() < end:
        if select.select([keyboard], [], [], 0.2)[0]: seen += os.read(keyboard, 4096).decode(errors="replace")
    print("run", times, "->", seen.count("the dashboard stays open"), "times open, errors:", seen.count("Traceback"), flush=True)
    time.sleep(3)
print(seen[-1200:]); shell.kill()
sys.exit(seen.count("the dashboard stays open") != 3 or "Traceback" in seen)
