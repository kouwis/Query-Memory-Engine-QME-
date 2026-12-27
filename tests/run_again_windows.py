"""PowerShell in a real Windows terminal: type the command, and type it again while the script waits in show()."""
import sys, time
from winpty import PtyProcess
command = f"& '{sys.argv[1]}' '{sys.argv[2]}'\r\n"
shell = PtyProcess.spawn("powershell.exe -NoLogo", dimensions=(40, 200))
seen = ""
import threading
def read():
    global seen
    while True:
        try: seen += shell.read(1000)
        except EOFError: return
threading.Thread(target=read, daemon=True).start()
time.sleep(4)
for times in (1, 2, 3):
    shell.write(command)
    end = time.time() + 40
    while seen.count("the dashboard stays open") < times and time.time() < end: time.sleep(0.2)
    print("run", times, "->", seen.count("the dashboard stays open"), "times open, errors:", seen.count("Traceback"), flush=True)
    time.sleep(3)
print(seen[-1500:].encode("ascii", "replace").decode())
sys.exit(seen.count("the dashboard stays open") != 3 or "Traceback" in seen)
