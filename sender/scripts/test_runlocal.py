"""The local-run script, exercised against a stand-in runtime.

There is no docker daemon in most places this repo gets checked out,
and shell is where a script quietly does the wrong thing: a password
with a space in it gets split, a half-written file ends in "unbound
variable", a failed build scrolls past. So a fake docker is put on the
PATH that starts the real app as a process instead of a container, and
the script is run against it — the good path and the bad ones.

    python3 scripts/test_runlocal.py
"""
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SENDER = os.path.dirname(HERE)
SCRIPT = os.path.join(HERE, "run_local.py")
WRAPPER = os.path.join(HERE, "run-local.sh")

FAKE = r"""#!/usr/bin/env bash
STATE=@@STATE@@; mkdir -p "$STATE" @@DATA@@
case "$1" in
  info) [ -f @@STATE@@/BROKEN ] && exit 1; exit 0;;
  build) [ -f @@STATE@@/BUILDFAIL ] && { echo "Step 3/9 : RUN pip install"; echo "ERROR: could not resolve host"; exit 1; }; exit 0;;
  volume) exit 0;;
  rm) [ -f "$STATE/pid" ] && { kill "$(cat "$STATE/pid")" 2>/dev/null; rm -f "$STATE/pid"; }; exit 0;;
  rmi) exit 0;;
  stop) [ -f "$STATE/pid" ] && { kill "$(cat "$STATE/pid")" 2>/dev/null; rm -f "$STATE/pid"; exit 0; }; exit 1;;
  logs) cat "$STATE/log" 2>/dev/null; exit 0;;
  ps) [ -f "$STATE/pid" ] && kill -0 "$(cat "$STATE/pid")" 2>/dev/null && echo sender-local; exit 0;;
  run)
    shift
    # A real runtime cannot have two containers of one name. Kill the
    # last one first, or each start orphans a process still holding
    # the port.
    [ -f "$STATE/pid" ] && { kill "$(cat "$STATE/pid")" 2>/dev/null; rm -f "$STATE/pid"; sleep 0.3; }
    if [ "$1" = "--rm" ]; then   # credential generation inside the image
      [ -f @@STATE@@/GENFAIL ] && { echo "boom" >&2; exit 1; }
      ( cd @@SENDER@@ && @@PYTHON@@ -c "${@: -1}" ); exit $?
    fi
    env=(); hostport=""
    while [ $# -gt 0 ]; do
      case "$1" in
        -e) env+=("$2"); shift 2;;
        -p) hostport="$(echo "$2" | cut -d: -f2)"; shift 2;;
        -d|--name|-v) shift 2;;
        *) shift;;
      esac
    done
    printf '%s\n' "${env[@]}" > "$STATE/env"
    ( cd @@SENDER@@
      for e in "${env[@]}"; do
        case "$e" in DATA_DIR=*) e="DATA_DIR=@@DATA@@";; PORT=*) e="PORT=$hostport";; esac
        export "${e?}"
      done
      export SENDER_CONFIG=@@SENDER@@/sender.json
      exec @@PYTHON@@ -u app.py ) > "$STATE/log" 2>&1 &
    echo $! > "$STATE/pid"; exit 0;;
  *) exit 0;;
esac
"""

def _forget(path):
    """Remove a file we own, and never let that be what fails.

    A folder can be read-only, synced by something holding a lock, or
    on a mount that refuses deletion outright. The suite blew up on
    exactly that once — a traceback instead of a result — so it is the
    same tolerant delete run_local.py uses.
    """
    try:
        if os.path.isfile(path):
            os.remove(path)
        return True
    except OSError:
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{}")
        except OSError:
            pass
        return False


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


PASS = FAIL = 0


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  \033[32m\u2713\033[0m {name}")
    else:
        FAIL += 1
        print(f"  \033[31m\u2717 {name}\033[0m" + (f"  \u2014 {extra}" if extra else ""))


def main() -> int:
    if not shutil.which("bash") or not shutil.which("curl"):
        print("\n  skipped: needs bash and curl.\n")
        print("0 passed, 0 failed (skipped)")
        return 0
    try:
        sys.path.insert(0, SENDER)
        import app                                            # noqa: F401
    except ModuleNotFoundError as exc:
        print(f"\n  skipped: the app will not import here \u2014 {exc}.")
        print("  pip install boto3 dnspython\n")
        print("0 passed, 0 failed (skipped)")
        return 0

    box = tempfile.mkdtemp()
    data = os.path.join(box, "data")
    os.makedirs(data, exist_ok=True)
    fake_dir = os.path.join(box, "bin")
    os.makedirs(fake_dir, exist_ok=True)
    fake = os.path.join(fake_dir, "docker")
    with open(fake, "w", encoding="utf-8") as fh:
        fh.write(FAKE.replace("@@STATE@@", box).replace("@@DATA@@", data)
                 .replace("@@SENDER@@", SENDER)
                 .replace("@@PYTHON@@", sys.executable))
    os.chmod(fake, 0o755)

    creds = os.path.join(SENDER, ".local-credentials.json")
    saved = None
    if os.path.exists(creds):
        saved = open(creds, encoding="utf-8").read()
        _forget(creds)

    env = dict(os.environ, PATH=fake_dir + os.pathsep + os.environ["PATH"],
               PORT=str(_free_port()))
    env.pop("SMTP_PASSWORD_MAIL", None)

    def run(*args, extra_env=None):
        e = dict(env)
        if extra_env:
            e.update(extra_env)
        p = subprocess.run([sys.executable, SCRIPT, *args], env=e,
                           text=True,
                           capture_output=True, timeout=180)
        return p.stdout + p.stderr

    try:
        print("\n\033[1mTHE GOOD PATH, ALL THE WAY THROUGH\033[0m")
        out = run()
        ok("it starts and every check passes", "All checks passed" in out,
           out[-400:])
        ok("it signs in for real, not just pings a port",
           "signing in is accepted" in out
           and "the browser was given a session cookie" in out, "")
        ok("it proves the dashboard loads once signed in",
           "and the dashboard loads while signed in" in out, "")
        ok("it checks nothing leaks before sign-in",
           "nothing leaks before you sign in" in out, "")
        ok("it checks the S3 gate is skipped, not failing",
           "it is not asking for an S3 bucket" in out, "")
        ok("it checks the copy says it is local",
           "it says it is the local copy" in out, "")
        ok("it prints the sign-in details", "User name" in out
           and "Password" in out, "")

        print("\n\033[1mTHE OTHER SUBCOMMANDS\033[0m")
        ok("status sees it running", "running" in run("status"))
        ok("verify re-checks without restarting",
           "All checks passed" in run("verify"))
        ok("stop stops it", "stopped" in run("stop"))
        ok("verify refuses when it is down", "not running" in run("verify"))
        ok("an unknown word is refused",
           "is not something this does" in run("wibble"))
        ok("help explains itself", "run_local.py" in run("--help"))

        print("\n\033[1mIT TRAVELS\033[0m")
        src = open(SCRIPT, encoding="utf-8").read()
        ok("nothing goes through a shell, so no platform rewrites a path",
           "shell=True" not in src)
        ok("no unix-only tool is called",
           not re.search(r'"(lsof|netstat|ss)"', src))
        ok("the port is tested by binding a socket",
           's.bind(("127.0.0.1", port))' in src,
           "a bind is the same answer on every platform; lsof is not")
        ok("standard library only — nothing to pip install",
           not re.search(r"^(import|from) (requests|boto3|yaml|click)",
                         src, re.M))
        ok("it tells a Windows user how to install a runtime",
           "winget install" in src)
        ok("the old bash command still works as a wrapper",
           os.path.isfile(WRAPPER)
           and "run_local.py" in open(WRAPPER, encoding="utf-8").read())
        ok("and there is a .cmd for Windows",
           os.path.isfile(os.path.join(HERE, "run-local.cmd")))
        ok("the stand-in runs the same interpreter this test checked",
           "@@PYTHON@@" in FAKE and "python3" not in FAKE,
           "a bare python3 may be a different one with no boto3")

        print("\n\033[1mWHEN SOMETHING IS WRONG\033[0m")
        open(os.path.join(box, "BROKEN"), "w").close()
        out = run()
        ok("a runtime that is installed but stopped says how to start it",
           "Docker Desktop" in out, out[-200:])
        os.remove(os.path.join(box, "BROKEN"))

        open(os.path.join(box, "BUILDFAIL"), "w").close()
        out = run()
        ok("a failed build shows what the build said",
           "could not resolve" in out, out[-300:])
        ok("the build output is not swallowed",
           "Step 3/9" in out or "could not resolve" in out, out[-200:])
        os.remove(os.path.join(box, "BUILDFAIL"))

        with open(creds, "w", encoding="utf-8") as fh:
            fh.write('{"user": "abc"}')
        out = run()
        ok("a half-written sign-in file is replaced, not fatal",
           "incomplete" in out and "All checks passed" in out, out[-300:])
        run("stop")

        print("\n\033[1mWHAT IT HANDS THE CONTAINER\033[0m")
        _forget(creds)
        nasty = "pw with spaces * and $signs and 'quotes'"
        run(extra_env={"SMTP_PASSWORD_MAIL": nasty})
        passed = open(os.path.join(box, "env"), encoding="utf-8").read()
        ok("an awkward password arrives exactly as written",
           f"SMTP_PASSWORD_MAIL={nasty}" in passed.splitlines(),
           [ln for ln in passed.splitlines() if "SMTP" in ln])
        ok("SENDER_LOCAL is set", "SENDER_LOCAL=1" in passed.splitlines())
        ok("the background sender is off unless asked for",
           "RUNNER=off" in passed.splitlines(),
           "a local copy must not start sending on its own")
        run("stop")
    finally:
        try:
            run("stop")
        except Exception:                                      # noqa: BLE001
            pass
        _forget(creds)
        if saved is not None:
            with open(creds, "w", encoding="utf-8") as fh:
                fh.write(saved)
        shutil.rmtree(box, ignore_errors=True)

    print(f"\n\033[1m{PASS} passed, {FAIL} failed\033[0m")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
