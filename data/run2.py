"""Generic slow capture job. Settings come from the CFG secret; data files are encrypted."""
import io, json, os, random, shutil, subprocess, tempfile, time, zipfile
from pathlib import Path
from cryptography.fernet import Fernet
from PIL import Image

D = Path(__file__).parent
OUT = Path("out")
PAUSE = (40, 75)      # seconds between pages (slow on purpose)
MINUTES = 45          # capture time per run
MIN_SIZE = 150000     # smaller images are treated as failures


def main():
    cfg = json.loads(os.environ["CFG"])
    f = Fernet(cfg["key"].encode())

    def load(name, default):
        p = D / name
        return json.loads(f.decrypt(p.read_bytes())) if p.exists() else default

    def save(name, obj):
        (D / name).write_bytes(f.encrypt(json.dumps(obj).encode()))

    items = load("e.bin", [])
    st = load("g.bin", {"done": [], "next": 0, "fails": 0, "n": 0, "log": []})
    if time.time() < st["next"]:
        return
    done = set(st["done"])
    todo = [x for x in items if x[0] not in done]
    if not todo:
        return
    browser = os.environ.get("BROWSER") or shutil.which("google-chrome") or shutil.which("chromium") or "google-chrome"
    prof = tempfile.mkdtemp()
    shot = Path(prof) / "s.png"
    buf = io.BytesIO()
    z = zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED)
    t0, got, bad, blocked = time.time(), 0, 0, False
    for k, url in todo:
        if time.time() - t0 > MINUTES * 60:
            break
        try:
            subprocess.run([browser, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
                            "--lang=es-CL", "--window-size=1280,1000", "--virtual-time-budget=10000",
                            "--user-data-dir=" + prof + "/u", "--screenshot=" + str(shot), url],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
        except Exception:
            pass
        if shot.exists() and shot.stat().st_size > MIN_SIZE:
            b = io.BytesIO()
            Image.open(shot).convert("RGB").save(b, "JPEG", quality=72, optimize=True)
            z.writestr(k + ".jpg", b.getvalue())
            st["done"].append(k)
            got, bad = got + 1, 0
        else:
            bad += 1
            if bad >= 3:
                blocked = True
                break
        if shot.exists():
            shot.unlink()
        time.sleep(random.uniform(*PAUSE))
    z.close()
    shutil.rmtree(prof, ignore_errors=True)
    if got:
        st["n"] += 1
        OUT.mkdir(exist_ok=True)
        (OUT / f"p{st['n']:04d}.bin").write_bytes(f.encrypt(buf.getvalue()))
    st["fails"] = st["fails"] + 1 if blocked else 0
    st["next"] = time.time() + (st["fails"] + 1) * 3600 - 300 if blocked else 0
    left = len(todo) - got
    note = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()) + f" +{got}, left {left}"
    if blocked:
        note += f" | stop: wait {st['fails'] + 1} h"
    st["log"] = (st["log"] + [note])[-2000:]
    save("g.bin", st)


if __name__ == "__main__":
    try:
        main()
        print("ok")
    except Exception:
        print("fail")
        raise SystemExit(1)
