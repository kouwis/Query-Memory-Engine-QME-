"""A real browser: the page goes to the background, the program restarts 3 times. Who opens a new tab?"""
import os, subprocess, sys, time
from playwright.sync_api import sync_playwright
PY, SCRIPT = sys.argv[1], sys.argv[2]
LOG = os.path.abspath("opened.txt")
open(LOG, "w").close()
wrap = f"import webbrowser,runpy; webbrowser.open=lambda u: open({LOG!r},'a').write(u+chr(10)); runpy.run_path({SCRIPT!r}, run_name='__main__')"
def run(seconds):
    p = subprocess.Popen([PY, "-u", "-c", wrap], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    time.sleep(seconds); return p
with sync_playwright() as pw:
    import tempfile
    b = c = pw.chromium.launch_persistent_context(tempfile.mkdtemp(), headless=False, **({"channel": sys.argv[3]} if len(sys.argv) > 3 else {}),
        ignore_default_args=["--disable-background-timer-throttling", "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding"],
        args=["--enable-features=IntensiveWakeUpThrottling:grace_period_seconds/5"])
    page = c.pages[0]; c.new_cdp_session(page).send("Emulation.setFocusEmulationEnabled", {"enabled": False})
    p = run(8); page.goto("http://localhost:7777"); page.wait_for_timeout(3000)
    front = b.contexts[0].new_page() if False else c.new_page(); front.goto("about:blank"); front.bring_to_front()
    print("opened after the first run:", len(open(LOG).readlines()))
    for wait in (3, 25, 70):
        p.kill(); p.wait(); time.sleep(wait)
        t = time.time(); p = run(8)
        print(f"closed for {wait} s, then run again: opened", len(open(LOG).readlines()), "| page ended:", page.evaluate("!document.getElementById('ended').hidden"), "| hidden:", page.evaluate("document.visibilityState"))
    page.bring_to_front(); print(page.inner_text("#page")[:160].replace("\n", " | "))
    p.kill(); print(p.stdout.read()[-330:]); b.close()
