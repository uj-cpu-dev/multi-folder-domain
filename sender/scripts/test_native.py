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

if os.name == "nt":
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                      # noqa: BLE001
            pass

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
    ok("a new sign-in is shown in a box, not one line among many",
       "_banner(" in src and "SAVE THESE NOW" in src, "")
    ok("the box is drawn with plain ASCII an old console can print",
       '"+" + "-"' in src and "\u250c" not in src, "")
    ok("it waits for you to save a new sign-in",
       "_confirm_saved" in src and "Press Enter once you have saved" in src,
       "")
    ok("but it does not hang where nothing can press Enter",
       "sys.stdin.isatty()" in src, "a redirected run must not block")
    ok("there is a command to show the sign-in again",
       "def show_signin" in src and '"signin"' in src, "")
    ok("status names the user but never prints the password",
       "_say_who" in src
       and "password: %s signin" in src, "")
    ok("stdout is made UTF-8 on Windows so a redirect cannot crash it",
       "reconfigure(encoding=" in src,
       "a tick character raises UnicodeEncodeError on the legacy code page")
    ok("help lists the signin command",
       "signin     show the sign-in again" in src, "")

    login = open(os.path.join(SENDER, "composeui.py"),
                 encoding="utf-8").read()
    ok("the local sign-in page says it has its own sign-in",
       "its own sign-in" in login, "this is how tonight happened")
    ok("verify hands back the attempt its wrong-password check spends",
       "clear_lockout(quiet=True)" in src,
       "otherwise five verifies lock you out of your own copy")
    ok("there is a way out of a lockout that keeps the password",
       "def clear_lockout" in src and '"unlock"' in src, "")
    ok("unlock only deletes failed attempts, nothing else",
       "delete from logins where ok = 0" in src, "")
    ok("it asks the port over HTTP, not with lsof or netstat",
       "def _probe" in src and "/health" in src, "")
    ok("it never actually runs lsof, netstat or ss",
       not re.search(r'subprocess\.run\(\[\s*"(lsof|netstat|ss)"', src)
       and not re.search(r'"(lsof|netstat|ss)"\s*,', src),
       "they are printed for the user to run, never called")
    ok("a port you named is never silently swapped",
       "PORT_NAMED" in src and "you asked for port" in src, "")
    ok("read-only commands follow the port the app actually took",
       "def adopt_recorded_port" in src
       and 'if what in ("signin", "status", "logs", "verify", "stop")' in src,
       "")
    ok("starting on another port does not kill the first one",
       "No stop_native() here" in src,
       "claim_port already cleared the port being taken")
    ok("a port you name is not overridden by the pid file",
       "that is the copy you mean" in src, "")
    ok("stop can find a copy by asking the port, not just the pid file",
       "def stop_one" in src and "_probe(port)" in src, "")
    ok("there is one command to stop every copy",
       "def stop_all" in src and '"stopall"' in src, "")
    ok("stop and the port claim kill the same way",
       "def _terminate" in src and src.count("taskkill") == 2,
       "two code paths that kill differently is one too many")

    eg_path = os.path.join(HERE, "check_egress.py")
    ok("there is a script that proves where mail goes out from",
       os.path.isfile(eg_path), "")
    eg = open(eg_path, encoding="utf-8").read() if os.path.isfile(eg_path) \
        else ""
    ok("it sends nothing — no login, no message",
       "sendmail" not in eg and "send_message" not in eg
       and "login(" not in eg,
       "it must be safe to run against the live box")
    ok("it reads the mail server from sender.json, never a default",
       "no default" in eg.lower() and "smtp_target" in eg, "")
    ok("it checks the same blocklists, from the sending box",
       "zen.spamhaus.org" in eg, "")
    ok("it warns that public resolvers make Spamhaus look clean",
       "8.8.8.8" in eg, "silence reads exactly like clean")
    ok("it says plainly the browser is not in the path",
       "does NOT come from your browser" in eg, "")

    app2 = open(os.path.join(SENDER, "app.py"), encoding="utf-8").read()
    ok("a local copy reports its pid so the port can be identified",
       'plain["pid"] = os.getpid()' in app2, "")
    ok("but only when it is a local copy, never on the server",
       re.search(r'if LOCAL:\s*\n(\s*#.*\n)*\s*plain\["pid"\]', app2)
       is not None,
       "the deployed box must keep answering {\"ok\": ...} and nothing else")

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

    shutil.rmtree(DATA, ignore_errors=True)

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

        print("\n\033[1mTHE FIRST RUN HANDS YOU THE SIGN-IN\033[0m")
        ok("a fresh sign-in is shown in a box",
           "SAVE THESE NOW" in out and "+---" in out, out[-500:])
        ok("the box names the file it is kept in",
           ".local-credentials.json" in out, "")
        ok("it says the sign-in is local-only, not the server's",
           "not the sign-in the server uses" in out, "")
        ok("it did not hang waiting for Enter with no terminal",
           "not pausing" in out, "a redirected or scheduled run must finish")

        saved_now = json.load(open(CREDS, encoding="utf-8"))
        ok("the user name in the box is the one that was saved",
           saved_now["user"] in out, "")
        ok("and the password too, so it can actually be written down",
           saved_now["password"] in out, "")

        ok("it says the test attempt was taken back",
           "taken back" in out, out[-400:])

        signin = run("signin")
        ok("signin shows it again without restarting anything",
           saved_now["user"] in signin and saved_now["password"] in signin,
           signin[-300:])
        ok("signin says where to go with it", "127.0.0.1" in signin, "")
        status = run("status")
        ok("status names the user", saved_now["user"] in status, "")
        ok("but status never prints the password",
           saved_now["password"] not in status,
           "status gets run in front of other people")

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

        print("\n\033[1mWHEN THE PORT IS TAKEN\033[0m")
        # Case: our own copy is on it. It should be stopped and the
        # same port taken back, not moved away from.
        run()
        held = json.load(open(PIDFILE, encoding="utf-8"))
        out = run()
        now = json.load(open(PIDFILE, encoding="utf-8"))
        ok("a re-run stops the copy already there",
           "stopping it to take the port back" in out, out[-400:])
        ok("and keeps the same port", now["port"] == held["port"],
           "%s -> %s" % (held["port"], now["port"]))
        ok("it really is a new process", now["pid"] != held["pid"], "")
        ok("and it still works afterwards", "All checks passed" in out, "")
        run("stop")

        # Case: a stranger is on it. The decision logic is tested
        # directly rather than through the command line, so it never
        # has to occupy port 3000 on a machine that may be using it.
        import importlib.util
        spec = importlib.util.spec_from_file_location("runlocal", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        taken = _free_port()
        stranger = subprocess.Popen(
            [sys.executable, "-c",
             "import http.server as h, socketserver as s;"
             "s.TCPServer.allow_reuse_address=True;"
             "H=type('H',(h.BaseHTTPRequestHandler,),"
             "{'do_GET':lambda x:(x.send_response(200),x.end_headers(),"
             "x.wfile.write(b'{}')),'log_message':lambda *a: None});"
             "s.TCPServer(('127.0.0.1',%d),H).serve_forever()" % taken],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            time.sleep(2)
            state, pid = mod._port_state(taken)
            ok("a stranger on the port is recognised as not ours",
               state == "other" and pid is None, "%s %s" % (state, pid))
            ok("an answering stranger is not mistaken for this app",
               mod._probe(taken) is None,
               "it replies 200 with JSON, just without a pid")

            mod.PORT, mod.PORT_NAMED = taken, False
            mod.claim_port()
            ok("with no port named it moves past the stranger",
               mod.PORT == taken + 1, "landed on %s" % mod.PORT)
            ok("and the URL moves with it",
               mod.BASE.endswith(":%d" % (taken + 1)), mod.BASE)

            mod.PORT, mod.PORT_NAMED = taken, True
            try:
                mod.claim_port()
                said = ""
            except mod.Stop as exc:
                said = str(exc)
            ok("a port you named is refused, not swapped",
               "you asked for port %d" % taken in said, said[:200])
            ok("and it says what it found", "not this app" in said, "")
            ok("and how to find out what is there",
               "lsof" in said or "netstat" in said, "")
            ok("and offers to choose one for you",
               "let it choose a free one" in said, "")
            ok("the stranger was left completely alone",
               stranger.poll() is None, "it killed something of yours")

            free_one = _free_port()
            mod.PORT, mod.PORT_NAMED = free_one, True
            mod.claim_port()
            ok("a free port you named is used as asked",
               mod.PORT == free_one, mod.PORT)
        finally:
            stranger.kill()
            stranger.wait(timeout=10)
        run("stop")

        print("\n\033[1mSEVERAL COPIES AT ONCE\033[0m")
        ports = [_free_port()]
        while len(ports) < 3:
            nxt = _free_port()
            if nxt not in ports:
                ports.append(nxt)
        decoy = _free_port()
        while decoy in ports:
            decoy = _free_port()
        stranger2 = subprocess.Popen(
            [sys.executable, "-c",
             "import http.server as h, socketserver as s;"
             "s.TCPServer.allow_reuse_address=True;"
             "H=type('H',(h.BaseHTTPRequestHandler,),"
             "{'do_GET':lambda x:(x.send_response(200),x.end_headers(),"
             "x.wfile.write(b'{}')),'log_message':lambda *a: None});"
             "s.TCPServer(('127.0.0.1',%d),H).serve_forever()" % decoy],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            time.sleep(2)
            for prt in ports:
                subprocess.run([sys.executable, SCRIPT, "native"],
                               env=dict(env, PORT=str(prt)), text=True,
                               capture_output=True, timeout=900,
                               stdin=subprocess.DEVNULL)
            live = [prt for prt in ports if _reachable("127.0.0.1", prt)]
            ok("three copies run side by side on three ports",
               len(live) == 3, "only %s answered" % live)

            # Each is its own process: separate copies, not threads of one.
            import importlib.util
            spec = importlib.util.spec_from_file_location("rl2", SCRIPT)
            m2 = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m2)
            pids = {m2._probe(prt) for prt in ports}
            ok("each one is a separate process", len(pids) == 3 and
               None not in pids, pids)

            out = subprocess.run(
                [sys.executable, SCRIPT, "native", "stop"],
                env=dict(env, PORT=str(ports[1])), text=True,
                capture_output=True, timeout=180,
                stdin=subprocess.DEVNULL)
            out = out.stdout + out.stderr
            ok("naming a port stops only that one",
               "port %d" % ports[1] in out, out[-300:])
            still = [prt for prt in ports if _reachable("127.0.0.1", prt)]
            ok("the other two keep running",
               ports[0] in still and ports[2] in still and
               ports[1] not in still, still)

            out = subprocess.run(
                [sys.executable, SCRIPT, "native", "stopall"],
                env=dict(env, PORT=str(ports[0])), text=True,
                capture_output=True, timeout=300,
                stdin=subprocess.DEVNULL)
            out = out.stdout + out.stderr
            ok("stopall stops the rest", "stopped" in out, out[-300:])
            ok("and nothing of ours is left",
               not [prt for prt in ports
                    if _reachable("127.0.0.1", prt, timeout=1.0)], "")
            ok("stopall never touches a stranger",
               stranger2.poll() is None, "it killed something of yours")
            ok("the stranger is still answering",
               _reachable("127.0.0.1", decoy), "")
            out = subprocess.run(
                [sys.executable, SCRIPT, "native", "stopall"],
                env=env, text=True, capture_output=True, timeout=300,
                stdin=subprocess.DEVNULL)
            ok("stopall on an empty machine is not an error",
               "nothing of ours" in (out.stdout + out.stderr),
               (out.stdout + out.stderr)[-200:])
        finally:
            stranger2.kill()
            stranger2.wait(timeout=10)

        print("\n\033[1mLOCKING YOURSELF OUT, AND GETTING BACK IN\033[0m")
        import sqlite3
        db = os.path.join(DATA, "sendbudget.db")
        con = sqlite3.connect(db)
        now = int(time.time())
        for _ in range(6):
            con.execute("insert into logins (ip, at, ok) values (?,?,0)",
                        ("127.0.0.1", now))
        con.commit()
        locked = con.execute(
            "select count(*) from logins where ok = 0").fetchone()[0]
        con.close()
        ok("six failed attempts are on record", locked >= 6, locked)
        out = run("unlock")
        ok("unlock says how many it forgot", "forgot" in out, out[-300:])
        con = sqlite3.connect(db)
        left = con.execute(
            "select count(*) from logins where ok = 0").fetchone()[0]
        good_left = con.execute(
            "select count(*) from logins where ok = 1").fetchone()[0]
        con.close()
        ok("the failed attempts are gone", left == 0, left)
        ok("but the successful sign-ins are left alone", good_left >= 1,
           good_left)
        ok("and it reminds you the password has not changed",
           "unchanged" in out, "")
        ok("unlock is refused for the container copy",
           "only applies to the copy running straight" in subprocess.run(
               [sys.executable, SCRIPT, "unlock"], env=env, text=True,
               capture_output=True, timeout=120,
               stdin=subprocess.DEVNULL).stderr, "")

        print("\n\033[1mWHEN THE SIGN-IN IS NOT THERE\033[0m")
        os.path.exists(CREDS) and os.remove(CREDS)
        out = run("signin")
        ok("signin says plainly that nothing is saved yet",
           "not saved anywhere" in out, out[-300:])
        ok("and tells you the command that makes one",
           "run_local.py" in out, "")
        ok("status copes with no sign-in at all",
           "no sign-in saved yet" in run("status"), "")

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
