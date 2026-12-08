"""Generic slow batch job. Settings come from the CFG secret; data files are encrypted."""
import json, os, time, urllib.request, urllib.error
from pathlib import Path
from cryptography.fernet import Fernet

D = Path(__file__).parent


def main():
    cfg = json.loads(os.environ["CFG"])
    f = Fernet(cfg["key"].encode())

    def load(name, default):
        p = D / name
        return json.loads(f.decrypt(p.read_bytes())) if p.exists() else default

    def save(name, obj):
        (D / name).write_bytes(f.encrypt(json.dumps(obj).encode()))

    def ask(code, item):
        a, b = item.split("-")
        body = cfg["tpl"].replace("{c}", code).replace("{a}", a).replace("{b}", b)
        req = urllib.request.Request(cfg["url"], data=body.encode(), headers={"Content-Type": "application/json"})
        d = json.loads(urllib.request.urlopen(req, timeout=30).read().decode()).get("data") or {}
        return [d.get(k) for k in cfg["fields"]]

    st = load("s.bin", {"next": 0, "fails": 0, "log": []})
    if time.time() < st["next"]:
        return
    t0, blocked, notes = time.time(), False, []
    for job in cfg["jobs"]:  # one at a time, in order
        items = load(job["in"], [])
        cache = load(job["out"], {})
        todo = [i for i in items if not (cache.get(i) and len(cache[i]) > 2)]
        done = 0
        for it in todo:
            if time.time() - t0 > cfg["minutes"] * 60:
                break
            try:
                cache[it] = ask(job["code"], it)
                done += 1
            except urllib.error.HTTPError as e:
                blocked = e.code == 429
                break
            except Exception:
                break
            time.sleep(cfg["pause"])
        save(job["out"], cache)
        notes.append(f"{job['out']}: +{done}, left {len(todo) - done}")
        if blocked or len(todo) > done:
            break
    st["fails"] = st["fails"] + 1 if blocked else 0
    st["next"] = time.time() + (st["fails"] + 1) * 3600 - 300 if blocked else 0
    line = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()) + " | " + " | ".join(notes)
    if blocked:
        line += f" | 429: wait {st['fails'] + 1} h"
    st["log"] = (st["log"] + [line])[-2000:]
    save("s.bin", st)


if __name__ == "__main__":
    try:
        main()
        print("ok")
    except Exception:
        print("fail")  # nothing else in public logs
        raise SystemExit(1)
