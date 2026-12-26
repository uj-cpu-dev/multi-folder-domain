"""Native mode: the app run straight on this machine, no container.

The container path is covered by test_runlocal.py against a fake
docker. This one is the real thing — it really makes the virtual
environment, really installs the two dependencies, really starts the
app as a detached process and really signs in to it. That is slow
(the first run installs boto3), and it is the only way to catch the
failures that matter here:

  * the app binding to 0.0.0.0, which on a rented Windows box with a
    public address puts the dashboard on the open internet
  * `stop` killing a process whose pid number has been recycled
  * a stale pid file reading as "running"

    python3 scripts/test_native.py
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SENDER = os.path.dirname(HERE)
SCRIPT = os.path.join(HERE, "run_local.py")
CREDS = os.path.join(SENDER, ".local-credentials.json")
PIDFILE = os.path.join(SENDER, ".local-native.json")
LOG = os.path.join(SENDER, ".local-native.log")
DATA = os.path.join(SENDER, ".local-data")

PASS = FAIL = 0


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  \033[32m\u2713\033[0m %s" % name)
    else:
        FAIL += 1
        print("  \033[31m\u2717 %s\033[0m%s"
              % (name, "  \u2014 %s" % extra if extra else ""))


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _lan_ip():
    """An address of this machine that is not loopback, if it has one."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))          # sets a route, sends nothing
        ip = s.getsockname()[0]
        s.close()
        return "" if ip.startswith("127.") else ip
    except OSError:
        return ""


def _reachable(host, port, timeout=2.0):
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def static_checks():
    """Things that must be true of the source wherever it is read."""
    print("\n\033[1mIT TRAVELS\033[0m")
    src = open(SCRIPT, encoding="utf-8").read()
    ok("nothing goes through a shell, so no platform rewrites a path",
       "shell=True" not in src)
    ok("standard library only — the script itself needs no pip install",
       not re.search(r"^(import|from) (requests|boto3|yaml|click|dns)",
                     src, re.M))
    ok("it knows where Windows puts a venv's python",
       '"Scripts", "python.exe"' in src)
    ok("and where everything else puts it", '"bin", "python"' in src)
    ok("it detaches the process so closing the window does not kill it",
       "CREATE_NEW_PROCESS_GROUP" in src and "start_new_session" in src)
    ok("it stops a Windows process with taskkill, not a POSIX signal",
       "taskkill" in src)
    ok("it pins the same versions the Dockerfile does",
       "boto3>=1.34,<2" in src and "dnspython>=2.6,<3" in src)
    ok("it installs tzdata, without which Windows has no timezones",
       '"tzdata"' in src)
    ok("it forces the app onto loopback", '"BIND": "127.0.0.1"' in src)
    ok("it offers native mode when no runtime can be found",
       "nested virtualisation" in src)
    ok("there is a .cmd wrapper for Windows",
       os.path.isfile(os.path.join(HERE, "run-native.cmd")))
    ok("and a .sh wrapper for everywhere else",
       os.path.isfile(os.path.join(HERE, "run-native.sh")))

    dockerfile_pins = open(os.path.join(SENDER, "Dockerfile"),
                           encoding="utf-8").read()
    ok("those pins really do match the Dockerfile's",
       "boto3>=1.34,<2" in dockerfile_pins
       and "dnspython>=2.6,<3" in dockerfile_pins,
       "native and container must install the same thing")

    app = open(os.path.join(SENDER, "app.py"), encoding="utf-8").read()
    ok("app.py reads BIND", "BIND" in app)
    ok("app.py still defaults to every interface, so the server is "
       "unchanged",
       re.search(r'BIND\s*=\s*os\.environ\.get\(\s*"BIND"\s*,\s*'
                 r'"0\.0\.0\.0"\s*\)', app) is not None)
    ok("app.py binds to whatever BIND says, not a hardcoded address",
       "ThreadingHTTPServer((BIND, PORT)" in app)
    ok("app.py says out loud what it bound to",
       re.search(r'listening on \{BIND\}', app) is not None,
       "the loopback check reads this line back")

    ok("it points the app at sender.json, which otherwise defaults to a "
       "path inside the image",
       '"SENDER_CONFIG": os.path.join(HERE, "sender.json")' in src,
       "without it the app answers 503 and says nothing")
    ok("it reads sender.json before starting, so a bad one says so",
       "CONFIG_PROBE" in src and "will not load" in src, "")
    ok("deleting its own bookkeeping can never crash stop",
       "_forget(" in src and "except OSError" in src, "")

    # Ask git itself rather than string-matching the file: the pattern
    # that was there before, 'sender/.local-credentials', looked right
    # and matched nothing, because the real file ends .json.
    repo = os.path.dirname(SENDER)
    for leak in (".local-credentials.json", ".local-venv/pyvenv.cfg",
                 ".local-data/ledger.db", ".local-native.json",
                 ".local-native.log"):
        rel = "sender/%s" % leak
        done = subprocess.run(["git", "check-ignore", "-q", rel], cwd=repo,
                              capture_output=True)
        ok("git really ignores %s" % rel, done.returncode == 0,
           "ask git, do not trust the pattern")


def main() -> int:
    if os.environ.get("SKIP_NATIVE"):
        print("\n  skipped: SKIP_NATIVE is set.\n")
        print("0 passed, 0 failed (skipped)")
        return 0

    static_checks()

    port = _free_port()
    env = dict(os.environ, PORT=str(port))
    env.pop("SMTP_PASSWORD_MAIL", None)
    env.pop("SENDER_NATIVE", None)
    base = "http://127.0.0.1:%d" % port

    def run(*args, timeout=900, stdin_tty=False):
        p = subprocess.run([sys.executable, SCRIPT, "native", *args],
                           env=env, text=True, capture_output=True,
                           timeout=timeout,
                           stdin=subprocess.DEVNULL if not stdin_tty else None)
        return p.stdout + p.stderr

    saved = None
    if os.path.exists(CREDS):
        saved = open(CREDS, encoding="utf-8").read()
        os.remove(CREDS)

    try:
        print("\n\033[1mTHE GOOD PATH, ALL THE WAY THROUGH\033[0m")
        print("  (first run installs boto3 — this takes a minute)")
        out = run()
        ok("it starts and every check passes", "All checks passed" in out,
           out[-600:])
        ok("it made its own virtual environment",
           os.path.isdir(os.path.join(SENDER, ".local-venv")), "")
        ok("it signs in for real, not just pings a port",
           "signing in is accepted" in out
           and "the browser was given a session cookie" in out, "")
        ok("it proves the dashboard loads once signed in",
           "and the dashboard loads while signed in" in out, "")
        ok("it says plainly that no container is involved",
           "no container" in out, "")
        ok("it prints the sign-in details",
           "User name" in out and "Password" in out, "")
        ok("it tells you to open a browser on that machine",
           "browser" in out.lower(), "")

        print("\n\033[1mIT IS NOT ON THE NETWORK\033[0m")
        ok("it confirms the loopback bind from the app's own log",
           "bound to 127.0.0.1 only" in out, out[-400:])
        ok("the log really does say 127.0.0.1",
           "listening on 127.0.0.1" in open(LOG, encoding="utf-8").read(),
           "")
        ok("loopback answers", _reachable("127.0.0.1", port), "")
        lan = _lan_ip()
        if lan:
            ok("this machine's own network address does NOT answer",
               not _reachable(lan, port),
               "%s:%d answered — the dashboard is exposed" % (lan, port))
        else:
            ok("this machine's own network address does NOT answer",
               True, "")
            print("     (no non-loopback address here, so nothing to test)")

        print("\n\033[1mTHE OTHER SUBCOMMANDS\033[0m")
        ok("status sees it running and for how long",
           "running as process" in run("status"), "")
        ok("verify re-checks without restarting",
           "All checks passed" in run("verify"), "")
        ok("the data folder is a folder you can actually open",
           os.path.isdir(DATA), DATA)
        ok("the background sender stays off unless asked for",
           "RUNNER=off" in out, "a local copy must not start sending")
        ok("clean refuses to run where it cannot ask you to confirm",
           "run this one in a terminal" in run("clean"), "")
        ok("the venv survived that refusal",
           os.path.isdir(os.path.join(SENDER, ".local-venv")), "")

        print("\n\033[1mSTOPPING, AND STOPPING AGAIN\033[0m")
        pid = json.load(open(PIDFILE, encoding="utf-8"))["pid"]
        ok("stop stops it", "stopped" in run("stop"), "")
        ok("the process really is gone",
           not _reachable("127.0.0.1", port, timeout=1.0), "")
        ok("the pid file is cleared", not os.path.exists(PIDFILE), "")
        ok("stopping twice is not an error",
           "was not running" in run("stop"), "")
        ok("verify refuses when it is down", "not running" in run("verify"),
           "")
        ok("status says it is down", "not started yet" in run("status")
           or "not running" in run("status"), "")
        ok("logs still reads back after it stopped",
           "listening on" in run("logs", timeout=60), "")

        print("\n\033[1mWHEN THE PID FILE LIES\033[0m")
        with open(PIDFILE, "w", encoding="utf-8") as fh:
            json.dump({"pid": 999999, "port": port, "started": time.time()},
                      fh)
        out = run("status")
        ok("a pid that no longer exists does not read as running",
           "not running" in out, out[-200:])
        ok("and stop clears it instead of failing",
           "stale" in run("stop").lower()
           or "was not running" in run("stop"), "")

        # The dangerous one: the number is alive, but it is somebody
        # else's. Nothing should be signalled.
        victim = subprocess.Popen(
            ["sleep", "30"] if os.name != "nt" else ["timeout", "/T", "30"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            with open(PIDFILE, "w", encoding="utf-8") as fh:
                json.dump({"pid": victim.pid, "port": port,
                           "started": time.time()}, fh)
            out = run("stop")
            ok("a recycled pid is left alone, not killed",
               victim.poll() is None, "it killed an unrelated process")
            ok("and it says why", "reused" in out or "no longer the app"
               in out, out[-200:])
        finally:
            victim.kill()
            victim.wait(timeout=10)

        print("\n\033[1mSTARTING AGAIN AFTERWARDS\033[0m")
        out = run()
        ok("a second start works, and reuses the same sign-in",
           "All checks passed" in out and "reusing the details" in out,
           out[-400:])
        ok("the second start is quick because the venv is already there",
           "already there" in out, "")
        run("stop")

        print("\n\033[1mBROKEN SIGN-IN FILE\033[0m")
        with open(CREDS, "w", encoding="utf-8") as fh:
            fh.write('{"user": "abc"}')
        out = run()
        ok("a half-written sign-in file is replaced, not fatal",
           "incomplete" in out and "All checks passed" in out, out[-400:])
        run("stop")
    finally:
        try:
            subprocess.run([sys.executable, SCRIPT, "native", "stop"],
                           env=env, capture_output=True, timeout=120)
        except Exception:                                      # noqa: BLE001
            pass
        for path in (PIDFILE, LOG):
            try:
                os.path.isfile(path) and os.remove(path)
            except OSError:
                pass
        shutil.rmtree(DATA, ignore_errors=True)
        if os.path.exists(CREDS):
            os.remove(CREDS)
        if saved is not None:
            with open(CREDS, "w", encoding="utf-8") as fh:
                fh.write(saved)

    print("\n\033[1m%d passed, %d failed\033[0m" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
