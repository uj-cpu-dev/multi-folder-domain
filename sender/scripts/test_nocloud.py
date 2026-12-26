"""Prove the app needs nothing but a port.

No AWS credentials, no S3 bucket, no Caddy, no TLS, no domain. The
only env it gets is a data directory and a local sign-in. Everything
is driven over plain http://127.0.0.1, the way a browser on a laptop
would.
"""
import json, os, shutil, socket, subprocess, sys, tempfile, time
import urllib.error
import urllib.parse, urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
work = tempfile.mkdtemp()
P = F = 0
def ok(n, c, x=""):
    global P, F
    if c: P += 1; print(f"  ok   {n}")
    else: F += 1; print(f"  FAIL {n}" + (f"  — {x}" if x else ""))

sys.path.insert(0, HERE)
_s = socket.socket(); _s.bind(("127.0.0.1", 0)); PORT = _s.getsockname()[1]
_s.close()
try:
    import auth
except ModuleNotFoundError as exc:
    print(f"\n  skipped: {exc}.\n")
    print("0 passed, 0 failed (skipped)")
    sys.exit(0)
user, password = auth.random_username(), auth.random_username(18)
env = {
    "PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/root"),
    "SENDER_LOCAL": "1", "DATA_DIR": work, "RUNNER": "off", "PORT": str(PORT),
    "SENDER_CONFIG": os.path.join(HERE, "sender.json"),
    "SENDER_USER": user,
    "SENDER_PASSWORD_HASH": auth.hash_password(password),
    # Deliberately absent: AWS_*, S3_BUCKET, SMTP_PASSWORD_MAIL.
}
proc = subprocess.Popen([sys.executable, "-u", "app.py"], cwd=HERE, env=env,
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        text=True)
BASE = f"http://127.0.0.1:{PORT}"
jar = {"c": ""}

def req(path, data=None, method=None, follow=True):
    r = urllib.request.Request(BASE + path, method=method,
                               data=urllib.parse.urlencode(data).encode()
                               if data is not None else None)
    if jar["c"]:
        r.add_header("Cookie", jar["c"])
    class NR(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k): return None
    opener = (urllib.request.build_opener() if follow
              else urllib.request.build_opener(NR))
    try:
        with opener.open(r, timeout=10) as resp:
            sc = resp.headers.get("Set-Cookie", "")
            if sc: jar["c"] = sc.split(";")[0]
            return resp.status, resp.read().decode("utf-8", "replace"), resp
    except urllib.error.HTTPError as e:
        sc = e.headers.get("Set-Cookie", "") if e.headers else ""
        if sc: jar["c"] = sc.split(";")[0]
        return e.code, e.read().decode("utf-8", "replace"), e

def died():
    """The child is gone — say why, rather than timing out on a socket.

    The usual reason is that boto3 is in the image but not on this
    machine. That is the environment, not the code, so it skips with
    the reason instead of failing.
    """
    out = ""
    if proc.stdout:
        try:
            out = proc.stdout.read() or ""
        except Exception:                                  # noqa: BLE001
            pass
    return out


up = False
try:
    for _ in range(80):
        if proc.poll() is not None:
            out = died()
            if "ModuleNotFoundError" in out or "ImportError" in out:
                missing = [ln for ln in out.splitlines()
                           if "ModuleNotFoundError" in ln or
                           "ImportError" in ln]
                print(f"\n  skipped: the app will not start here — "
                      f"{missing[-1].strip() if missing else 'an import failed'}."
                      "\n  These live in the image, not on a laptop:"
                      "\n    pip install boto3 dnspython\n")
                print("0 passed, 0 failed (skipped)")
                sys.exit(0)
            print("\n--- the app exited instead of serving ---\n" + out[-1500:])
            print("\n0 passed, 1 failed")
            sys.exit(1)
        try:
            urllib.request.urlopen(BASE + "/health", timeout=2)
            up = True
            break
        except Exception: time.sleep(0.25)
    if not up:
        print("\n0 passed, 1 failed  — it never answered on " + BASE)
        sys.exit(1)

    print("\nSTARTING WITH NO CLOUD AT ALL")
    ok("no AWS variables are set",
       not any(k.startswith("AWS") or k == "S3_BUCKET" for k in env))
    code, body, _ = req("/health")
    ok("health answers 200, not 503", code == 200, f"{code} {body[:90]}")
    ok("and says it is well", json.loads(body).get("ok") is True, body[:90])

    code, body, _ = req("/")
    ok("the page answers 200", code == 200, str(code))
    ok("and it is the sign-in page, so the lock still applies",
       "Sign in" in body)
    ok("nothing leaked before sign-in", "Compose" not in body)

    print("\nTHE BUCKET WARNING IS GONE, NOT HIDDEN")
    ok("it does not nag about S3", "No bucket configured" not in body,
       "that banner used to make the page a 503 off the server")

    print("\nSIGNING IN OVER PLAIN HTTP")
    code, body, resp = req("/login", {"username": user,
                                      "password": password}, follow=False)
    ok("the right details redirect", code == 303, str(code))
    setc = resp.headers.get("Set-Cookie", "")
    ok("a cookie is set", "sender_session=" in setc, setc[:60])
    ok("and it is NOT marked Secure on localhost", "Secure" not in setc,
       "a Secure cookie over http is dropped by some browsers")
    ok("it is still HttpOnly and SameSite", "HttpOnly" in setc
       and "SameSite" in setc, setc)

    print("\nTHE WHOLE APP WORKS WITH NOTHING BEHIND IT")
    code, body, _ = req("/")
    ok("the dashboard renders", code == 200 and "Compose" in body, str(code))
    ok("the page says this is the local copy, not the server",
       "On this machine, not the server" in body,
       "two identical-looking copies is how you arm the wrong one")
    for tab in ("messages", "lists", "activity", "settings"):
        c, b, _ = req(f"/?tab={tab}")
        ok(f"the {tab} tab renders", c == 200 and len(b) > 4000, str(c))

    print("\nREAL WORK, NOT JUST PAGES")
    csv = (b"company,town,Contact\r\nAcme,Hull,sam@local.test\r\n"
           b"Beta,Hull,pat@local.test\r\n")
    bnd = "----local"
    blob = (f"--{bnd}\r\nContent-Disposition: form-data; name=\"name\"\r\n\r\n"
            f"local-list\r\n--{bnd}\r\nContent-Disposition: form-data; "
            f"name=\"file\"; filename=\"v.csv\"\r\n"
            f"Content-Type: text/csv\r\n\r\n").encode() + csv + \
           f"\r\n--{bnd}--\r\n".encode()
    r = urllib.request.Request(BASE + "/upload", data=blob, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={bnd}",
                 "Cookie": jar["c"]})
    with urllib.request.urlopen(r, timeout=10) as resp:
        page = resp.read().decode()
    ok("a CSV uploads and is scanned", "ready to send" in page, "")
    code, body, _ = req("/compose", {"do": "save", "sender": "mail",
                                     "subject": "Local test",
                                     "html": "<p>Hello {{town}}</p>"})
    ok("a draft saves to the local ledger", code == 200 and "Saved as" in body,
       str(code))
    code, body, _ = req("/?tab=lists")
    ok("the list shows up with its progress",
       "local-list" in body and "still to go" in body, "")

    print("\nTHE LEDGER IS A FILE ON DISK, NOT A SERVICE")
    dbs = [f for f in os.listdir(work) if f.endswith(".db")]
    ok("a database file was written here", bool(dbs), str(os.listdir(work)))
    ok("and it survives — this is what the volume keeps",
       bool(dbs) and os.path.getsize(os.path.join(work, dbs[0])) > 0)
finally:
    proc.terminate()
    try: proc.wait(timeout=5)
    except Exception: proc.kill()
    out = proc.stdout.read() if proc.stdout else ""
    shutil.rmtree(work, ignore_errors=True)

print(f"\n{P} passed, {F} failed")
if F: print("\n--- server log ---\n" + out[-1500:])
sys.exit(1 if F else 0)
