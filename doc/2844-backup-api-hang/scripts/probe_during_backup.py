import subprocess, time, sys

JWT = open("/tmp/ynh.jwt").read().strip()
BASE = "https://10.76.173.230"

def probe(path, maxt):
    r = subprocess.run(["curl", "-sk", "-m", str(maxt), "-H", f"Cookie: yunohost.admin={JWT}",
                        "-o", "/dev/null", "-w", "%{http_code}", BASE + path],
                       capture_output=True, text=True)
    return r.stdout.strip() or "TIMEOUT"

print("POST /api/backups (5GB) ...", flush=True)
t0 = time.time()
p = subprocess.Popen(["curl", "-sk", "-m", "1800", "-H", f"Cookie: yunohost.admin={JWT}",
                      "-H", "X-Requested-With: XMLHttpRequest",
                      "-X", "POST", BASE + "/yunohost/api/backups", "-d", "name=guihang2844",
                      "-o", "/dev/null"])
try:
    while p.poll() is None and time.time() - t0 < 900:
        time.sleep(12)
        t = time.time() - t0
        if t < 240:  # window for GUI capture handled by caller via file marker
            open("/tmp/backup_running", "w").write(str(t))
        row = [f"t+{t:3.0f}s"]
        for ep in ["/installed", "/apps", "/domains"]:
            t1 = time.time()
            code = probe("/yunohost/api" + ep, 20)
            row.append(f"{ep}={code}({time.time()-t1:.1f}s)")
        print(" | ".join(row), flush=True)
finally:
    try:
        open("/tmp/backup_running", "w").write("done")
    except Exception:
        pass
print("backup POST finished rc=", p.poll(), flush=True)
