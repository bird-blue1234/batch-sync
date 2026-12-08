"""Generic slow page-to-pdf job. Settings come from the CFG secret; data files are encrypted."""
import base64, io, json, os, random, shutil, subprocess, tempfile, time, urllib.request, zipfile
from pathlib import Path
from cryptography.fernet import Fernet
import websocket

D = Path(__file__).parent
OUT = Path("out")
PAUSE = (30, 45)      # seconds between pages (slow on purpose)
MINUTES = 45          # work time per run
PORT = 9333


class Tab:
    def __init__(self):
        t = json.load(urllib.request.urlopen(urllib.request.Request(
            f"http://127.0.0.1:{PORT}/json/new?about:blank", method="PUT"), timeout=10))
        self.ws = websocket.create_connection(t["webSocketDebuggerUrl"], suppress_origin=True)
        self.ws.settimeout(120)
        self.n = 0
        self.call("Page.enable")

    def call(self, method, **params):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            m = json.loads(self.ws.recv())
            if m.get("id") == self.n:
                if "error" in m:
                    raise RuntimeError("cdp")
                return m.get("result", {})

    def js(self, expr):
        r = self.call("Runtime.evaluate", expression=expr, returnByValue=True)
        return r.get("result", {}).get("value")

    def wait(self, expr, secs):
        t0 = time.time()
        while time.time() - t0 < secs:
            try:
                if self.js(expr):
                    return True
            except Exception:
                pass
            time.sleep(1)
        return False


def main():
    cfg = json.loads(os.environ["CFG"])
    f = Fernet(cfg["key"].encode())

    def load(name, default):
        p = D / name
        return json.loads(f.decrypt(p.read_bytes())) if p.exists() else default

    def save(name, obj):
        (D / name).write_bytes(f.encrypt(json.dumps(obj).encode()))

    job = load("f.bin", {})
    st = load("h.bin", {"done": [], "next": 0, "fails": 0, "n": 0, "log": []})
    if st.get("v") != 2:                 # new rules: start clean once
        st.update(v=2, next=0, fails=0)
    if time.time() < st["next"]:
        return
    done = set(st["done"])
    miss = st.setdefault("miss", {})     # pages that loaded without the wanted section (max 3 tries each)
    skip = st.setdefault("skip", [])     # pages that ask for a manual check: listed, never retried
    gone = set(skip)
    key = lambda x: "_".join(map(str, x))
    todo = [x for x in job.get("items", []) if key(x) not in done and key(x) not in gone and miss.get(key(x), 0) < 3]
    todo.reverse()
    todo.sort(key=lambda x: miss.get(key(x), 0))
    if not todo:
        return
    ok = " || ".join(f"document.body.innerText.includes({json.dumps(s)})" for s in job["ok"])
    ok = f"document.body && ({ok})"
    browser = os.environ.get("BROWSER") or shutil.which("google-chrome") or shutil.which("chromium") or "google-chrome"
    prof = tempfile.mkdtemp()
    proc = subprocess.Popen([browser, f"--user-data-dir={prof}", f"--remote-debugging-port={PORT}", "--no-first-run",
                             "--no-default-browser-check", "--no-sandbox", "--lang=es-CL", "--window-size=1280,900",
                             *os.environ.get("XFLAGS", "").split(), "about:blank"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(30):
        time.sleep(1)
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=3)
            break
        except Exception:
            pass
    tab = Tab()
    buf = io.BytesIO()
    z = zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED)
    t0, got, bad, run, blocked, missed = time.time(), 0, 0, 0, False, []
    for it in todo:
        if time.time() - t0 > MINUTES * 60:
            break
        k = key(it)
        good = False
        try:
            tab.call("Page.navigate", url=job["u"].format(*it))
            good = tab.wait(ok, 40)
            if not good and job["wait"] in (tab.js("document.body ? document.body.innerText.slice(0,400) : ''") or ""):
                good = tab.wait(ok, 45) or "skip"
            elif not good:
                good = None                      # loaded without the wanted section: retried later,
            last = good is None and miss.get(k, 0) >= 2   # and kept marked «_x» on its third visit
            if good is True or last:
                time.sleep(1.5)
                tab.js("document.querySelectorAll('details').forEach(d=>d.open=true); 1")
                tab.js("window.scrollTo(0,document.body.scrollHeight); 1")
                time.sleep(1)
                tab.js("window.scrollTo(0,0); 1")
                time.sleep(3)
                r = tab.call("Page.printToPDF", printBackground=True, displayHeaderFooter=True, scale=0.5,
                             paperWidth=8.5, paperHeight=11, marginTop=0.4, marginBottom=0.4,
                             marginLeft=0.4, marginRight=0.4)
                pdf = base64.b64decode(r["data"])
                if len(pdf) > 20000:
                    z.writestr(k + ("_x" if last else "") + ".pdf", pdf)
                    st["done"].append(k)
                    got, bad, run, good = got + 1, 0, 0, True
                else:
                    good = False
        except Exception:
            good = False
            try:
                tab = Tab()
            except Exception:
                pass
        if good == "skip":                       # set aside; many in a row means stopped
            skip.append(k)
            run += 1
            if run >= 15:
                blocked = True
                break
        elif good is None:                       # the page did load: not a sign of being stopped
            missed.append(k)
            bad = run = 0
        elif not good:
            bad += 1
            if bad >= 3:
                blocked = True
                break
        time.sleep(random.uniform(*PAUSE))
    if not blocked:                              # a blocked run says nothing about the pages themselves
        for k in missed:
            miss[k] = miss.get(k, 0) + 1
    z.close()
    proc.kill()
    shutil.rmtree(prof, ignore_errors=True)
    if got:
        st["n"] += 1
        OUT.mkdir(exist_ok=True)
        (OUT / f"q{st['n']:04d}.bin").write_bytes(f.encrypt(buf.getvalue()))
    st["fails"] = st["fails"] + 1 if blocked else 0
    st["next"] = time.time() + (st["fails"] + 1) * 3600 - 300 if blocked else 0
    note = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()) + f" +{got}, left {len(todo) - got}, set aside {len(skip)}"
    if blocked:
        note += f" | stop: wait {st['fails'] + 1} h"
    st["log"] = (st["log"] + [note])[-2000:]
    save("h.bin", st)


if __name__ == "__main__":
    try:
        main()
        print("ok")
    except Exception:
        print("fail")
        raise SystemExit(1)
